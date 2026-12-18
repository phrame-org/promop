# omop_core/services/omop_write_service.py
import logging
from dataclasses import dataclass
from datetime import date, datetime as dt

from django.db import transaction
from django.db.models import Q

from omop_core.models import (
    Concept, Measurement, ConditionOccurrence, ConditionOccurrenceCoding,
    DrugExposure, ProcedureOccurrence,
)
from omop_core.services.pk import next_pk
from omop_core.services.episode_service import upsert_therapy_line_episode
from omop_core.services.condition_codes import (
    ICD10_FIELD, SNOMED_FIELD, UnresolvedConditionCode, resolve_condition_code,
)
from omop_oncology.models import Episode, EpisodeEvent
from omop_core.services.mappings import (
    LAB_FIELD_TO_LOINC,
    LAB_FIELD_ALIAS_TO_CANONICAL,
    CONDITION_FIELDS,
    DEMOGRAPHIC_FIELDS,
    THERAPY_LINE_FIELDS,
    THERAPY_LINE_PREFIXES,
    STAGING_MEAS_FIELDS,
    CONCEPT_GENERIC_LAB,
    CONCEPT_LAB_TYPE,
    CONCEPT_EHR_TYPE,
    CONCEPT_TREATMENT_REGIMEN,
    CONCEPT_DRUG_EXPOSURE_FIELD,
    CONCEPT_PATIENT_REPORTED_TYPE,
    get_gender_concept,
)

logger = logging.getLogger('audit')
ops_logger = logging.getLogger('omop.ops')


def _today():
    return date.today()


def sync_to_omop(patient_info, changed_fields: set, today: date = None, changed_data: dict = None) -> None:
    """
    Write PatientRecord changes through to OMOP tables.

    Raises on failure — callers must wrap in transaction.atomic() so that a
    failed OMOP write rolls back the PatientRecord save and the read-model never
    diverges from the OMOP source of truth.

    changed_data: the raw request.data dict, used for fields that may be read-only
    on the serializer (e.g. gender, which is a SerializerMethodField).
    """
    if today is None:
        today = _today()
    if changed_data is None:
        changed_data = {}
    person = patient_info.person
    for field in changed_fields:
        value = getattr(patient_info, field, None)
        if value is None:
            value = changed_data.get(field)
        # Normalize legacy lab field names to their canonical key. dev's #471 dedup moved the
        # legacy aliases (ldh/egfr/creatinine_mg_dl/…) OUT of LAB_FIELD_TO_LOINC into
        # LAB_FIELD_ALIAS_TO_CANONICAL; without this, the (cb-retained) write path would silently
        # skip a PATCH to a legacy name after the dev back-merge. Non-aliases pass through unchanged.
        lab_field = LAB_FIELD_ALIAS_TO_CANONICAL.get(field, field)
        if lab_field in LAB_FIELD_TO_LOINC and value is not None:
            _sync_measurement(person, lab_field, value, today)
    if changed_fields & CONDITION_FIELDS:
        _sync_condition(
            person, patient_info, today, changed_data,
            write_fields=changed_fields & CONDITION_FIELDS,
        )
    if changed_fields & DEMOGRAPHIC_FIELDS:
        _sync_demographics(person, patient_info, changed_data)
    for line_number, prefix in THERAPY_LINE_PREFIXES.items():
        line_fields = {f'{prefix}_{s}' for s in ('therapy', 'start_date', 'end_date', 'outcome', 'intent', 'discontinuation_reason')}
        if changed_fields & line_fields:
            _sync_therapy_line(person, patient_info, line_number, prefix, today)
    for field in changed_fields & set(STAGING_MEAS_FIELDS):
        value = getattr(patient_info, field, None)
        if value is None:
            value = changed_data.get(field)
        # Staging codes pass through verbatim — the reader returns value_as_string as-is.
        _sync_string_measurement(person, STAGING_MEAS_FIELDS[field], value, today)


def _sync_measurement(person, field_name: str, value, today: date) -> None:
    loinc_code, unit, display = LAB_FIELD_TO_LOINC[field_name]
    concept = (
        Concept.objects.filter(concept_code=loinc_code, vocabulary_id='LOINC').first()
        or Concept.objects.filter(concept_id=CONCEPT_GENERIC_LAB).first()
    )
    if concept is None:
        return
    type_concept = Concept.objects.filter(concept_id=CONCEPT_LAB_TYPE).first() or concept
    # measurement_source_value is part of the KEY, not just a stored field (#4889): when several lab LOINC
    # concepts are missing from a partially-loaded vocab they all resolve to the generic sentinel
    # (CONCEPT_GENERIC_LAB), so without the source in the key two same-day fields would share one row and
    # the second would overwrite the first's value while keeping the first's source. For a real (resolved)
    # LOINC concept the source_value is 1:1 with the concept, so this narrows nothing. The create branch
    # has always stored measurement_source_value=loinc_code, so this matches every row it ever wrote —
    # re-edits still update in place, no data migration needed.
    #
    # NOTE this key is narrower than before but still LOOSER than the staging string path
    # (_sync_string_measurement), which additionally scopes by measurement_type_concept + is_erroneous.
    # The numeric path stamps CONCEPT_LAB_TYPE (not the patient-reported type) and does not type-scope, so
    # a same-day IMPORTED LOINC-coded lab is still overwritten in place — a pre-existing provenance gap
    # this fix neither introduces nor closes (tracked as a follow-up for the numeric path).
    existing = Measurement.objects.filter(
        person=person,
        measurement_concept=concept,
        measurement_date=today,
        measurement_source_value=loinc_code,
    ).first()
    if existing:
        existing.value_as_number = value
        existing._skip_patient_record_refresh = True
        existing.save(update_fields=['value_as_number'])
        del existing._skip_patient_record_refresh
    else:
        new_id = next_pk(Measurement, 'measurement_id')
        m = Measurement(
            measurement_id=new_id,
            person=person,
            measurement_concept=concept,
            measurement_date=today,
            measurement_type_concept=type_concept,
            value_as_number=value,
            measurement_source_value=loinc_code,
            unit_source_value=unit,
        )
        m._skip_patient_record_refresh = True
        m.save()
        del m._skip_patient_record_refresh


def _patient_reported_type():
    """The 'Patient self-report' type concept (32865, vocab 'Type Concept') that patient-authored facts
    carry. Fail closed if it (or a look-alike in another vocab) is not the genuine row — the type is a
    scoping KEY, so a wrong concept here would let a CB edit clobber an imported clinical fact."""
    tc = Concept.objects.filter(
        concept_id=CONCEPT_PATIENT_REPORTED_TYPE, vocabulary_id='Type Concept').first()
    if tc is None:
        raise ValueError(
            f"type concept {CONCEPT_PATIENT_REPORTED_TYPE} (Patient self-report, vocab 'Type Concept') "
            "is not loaded")
    return tc


def _sync_string_measurement(person, loinc_code: str, value, today: date) -> None:
    """Upsert a patient-authored *string*-valued Measurement (a staging code or a normalised receptor
    status) keyed by the LOINC the derivation reads. The value lands in value_as_string (value_as_number
    is cleared, so the staging/receptor readers pick the string). The upsert key is scoped to the
    'Patient self-report' type, so a same-day IMPORTED Lab/EHR fact for the same concept is never
    clobbered (it carries a different type). Mirrors field_write_service's measurement upsert; a
    None/blank value is a no-op (a clear does not retract the prior fact — documented, same as labs)."""
    if value is None or value == '':
        return
    concept = (
        Concept.objects.filter(concept_code=loinc_code, vocabulary_id='LOINC').order_by('concept_id').first()
        or Concept.objects.filter(concept_id=CONCEPT_GENERIC_LAB).first()
    )
    if concept is None:
        return
    type_concept = _patient_reported_type()
    value_str = str(value)[:60]        # Measurement.value_as_string is 60 chars
    source_value = loinc_code[:50]     # measurement_source_value is 50 chars
    # measurement_source_value is part of the KEY, not just a stored field: when several staging LOINC
    # concepts are missing from a partially-loaded vocab they all resolve to the generic sentinel (0),
    # so without the source in the key stage/T/N/M would share one row and overwrite each other. The
    # reader matches on source_value too, so this keeps each field on its own row even in that fallback.
    keys = dict(person=person, measurement_concept=concept, measurement_date=today,
                is_erroneous=False, measurement_type_concept=type_concept,
                measurement_source_value=source_value)
    existing = Measurement.objects.filter(**keys).order_by('measurement_id').first()
    if existing is not None:
        existing.value_as_string = value_str
        existing.value_as_number = None
        existing._skip_patient_record_refresh = True
        existing.save(update_fields=['value_as_string', 'value_as_number'])
        del existing._skip_patient_record_refresh
        return
    m = Measurement(
        measurement_id=next_pk(Measurement, 'measurement_id'),
        value_as_string=value_str,
        **keys,
    )
    m._skip_patient_record_refresh = True
    m.save()
    del m._skip_patient_record_refresh


@dataclass(frozen=True)
class _ConditionCandidate:
    field: str
    source_value: str
    concept: Concept
    source_vocabulary_id: str = ''
    source_code: str = ''
    source_concept: Concept | None = None

    @property
    def is_code(self) -> bool:
        return bool(self.source_code)


def _condition_input(patient_info, changed_data: dict, name: str):
    value = getattr(patient_info, name, None)
    if value is None:
        value = changed_data.get(name)
    return value


def _resolve_disease_concept(disease: str, type_concept: Concept) -> Concept:
    """Resolve a CB disease title deterministically (exact before substring)."""
    _cond = Concept.objects.filter(domain_id='Condition')
    return (
        _cond.filter(concept_name__iexact=disease[:50], standard_concept='S')
        .order_by('concept_id').first()
        or _cond.filter(concept_name__iexact=disease[:50])
        .order_by('concept_id').first()
        or _cond.filter(concept_name__icontains=disease[:50])
        .order_by('concept_id').first()
        or type_concept
    )


def _condition_is_resolved(concept: Concept | None) -> bool:
    return (
        concept is not None
        and concept.standard_concept == 'S'
        and not concept.invalid_reason
        and concept.domain_id == 'Condition'
    )


_CODE_VOCABULARIES = frozenset({'ICD10CM', 'ICD10', 'SNOMED'})


def _find_condition_for_candidates(person, concept, today, candidates, type_concept_id,
                                     *, owned_only=False):
    """Find the code-owned occurrence a condition edit belongs to.

    Provenance in ``ConditionOccurrenceCoding`` is the positive evidence that
    a row was written by this condition writer; an unproven title-sourced
    imported row is never adopted by a code group or have its source
    rewritten. A legacy sentinel row is upgraded only when its source is the
    same code currently being written, preserving its onset date. A title-only
    group may reuse an exact title row, and concept-and-date matching only
    covers an otherwise unclaimed row. Pinned answers are never adopted.
    """
    from omop_core.services.write_descriptor import PINNED_PROJECTION_SOURCE_VALUES

    base = (
        ConditionOccurrence.objects
        .filter(
            person=person, confidence__isnull=True, is_erroneous=False,
            condition_type_concept_id=type_concept_id,
        )
        .exclude(condition_source_value__in=PINNED_PROJECTION_SOURCE_VALUES)
    )
    if type_concept_id != CONCEPT_PATIENT_REPORTED_TYPE:
        base = base.exclude(condition_type_concept_id=CONCEPT_PATIENT_REPORTED_TYPE)
    for candidate in candidates:
        if not candidate.is_code:
            continue
        coding_qs = ConditionOccurrenceCoding.objects.filter(
            condition__person=person,
            condition__condition_concept=concept,
            condition__confidence__isnull=True,
            condition__is_erroneous=False,
            condition__condition_type_concept_id=type_concept_id,
            source_vocabulary_id=candidate.source_vocabulary_id,
            source_code__iexact=candidate.source_code,
        ).exclude(
            condition__condition_source_value__in=PINNED_PROJECTION_SOURCE_VALUES)
        if type_concept_id != CONCEPT_PATIENT_REPORTED_TYPE:
            coding_qs = coding_qs.exclude(
                condition__condition_type_concept_id=CONCEPT_PATIENT_REPORTED_TYPE)
        coding = (
            coding_qs.select_related('condition')
            .order_by('condition__condition_start_date', 'condition__condition_occurrence_id')
            .first()
        )
        if coding is not None:
            return coding.condition

    if not owned_only:
        # A code-only row from the old writer carries the EHR sentinel concept
        # and must be upgraded rather than duplicated on its first edit. Match
        # a code candidate only: a title-sourced sentinel is a separate fact.
        for candidate in candidates:
            if not candidate.is_code:
                continue
            legacy = (
                base.filter(
                    condition_concept_id=CONCEPT_EHR_TYPE,
                    condition_source_value__iexact=candidate.source_code,
                ).order_by('condition_start_date', 'condition_occurrence_id').first()
            )
            if legacy is not None:
                return legacy
        # A title-only group may reuse its exact title row; code groups never
        # adopt an unproven imported title-sourced diagnosis.
        if not any(candidate.is_code for candidate in candidates):
            sources = {c.source_value for c in candidates if c.source_value}
            if sources:
                titled = (
                    base.filter(
                        condition_concept=concept,
                        condition_source_value__in=sources,
                    ).order_by('condition_start_date', 'condition_occurrence_id').first()
                )
                if titled is not None:
                    return titled

    if not _condition_is_resolved(concept):
        return None
    owned = (
        base.filter(
            condition_concept=concept,
            codings__source_vocabulary_id__in=_CODE_VOCABULARIES,
        ).distinct()
        .order_by('condition_start_date', 'condition_occurrence_id').first()
    )
    if owned is not None:
        return owned
    if owned_only:
        return None
    # Only an otherwise unclaimed row with this exact concept and date may be
    # reused; do not take over an imported row or overwrite its source value.
    return (
        base.filter(
            condition_concept=concept,
            condition_start_date=today,
            codings__isnull=True,
        ).filter(
            Q(condition_source_value__isnull=True) | Q(condition_source_value='')
        ).order_by('condition_occurrence_id').first()
    )


def _sync_condition_codings(condition, candidates, primary, *,
                            preserved_vocabularies=frozenset(),
                            primary_key_override=None) -> None:
    """Make the condition's source codings match the current fields.

    Codings of an unresolved replacement field stay as they were until the
    field is cleared or resolves; a preserved primary keeps the row's source
    value and primary coding.
    """
    code_candidates = [c for c in candidates if c.is_code]
    desired = {
        (candidate.source_vocabulary_id, candidate.source_code.casefold()): candidate
        for candidate in code_candidates
    }
    stored = list(ConditionOccurrenceCoding.objects.filter(condition=condition))
    preserved = {}
    for row in stored:
        key = (row.source_vocabulary_id, row.source_code.casefold())
        if key in desired:
            continue
        if row.source_vocabulary_id in preserved_vocabularies:
            preserved[key] = row
        else:
            row.delete()
    primary_key = primary_key_override or (
        (primary.source_vocabulary_id, primary.source_code.casefold())
        if primary.is_code else None
    )
    for candidate in code_candidates:
        key = (candidate.source_vocabulary_id, candidate.source_code.casefold())
        is_primary = primary_key is not None and key == primary_key
        row = ConditionOccurrenceCoding.objects.filter(
            condition=condition,
            source_vocabulary_id=candidate.source_vocabulary_id,
            source_code__iexact=candidate.source_code,
        ).first()
        if row is None:
            ConditionOccurrenceCoding.objects.create(
                condition=condition,
                source_vocabulary_id=candidate.source_vocabulary_id,
                source_code=candidate.source_code,
                is_primary=is_primary,
            )
            continue
        update_fields = []
        if row.source_code != candidate.source_code:
            row.source_code = candidate.source_code
            update_fields.append('source_code')
        if row.is_primary != is_primary:
            row.is_primary = is_primary
            update_fields.append('is_primary')
        if update_fields:
            row.save(update_fields=update_fields)
    for key, row in preserved.items():
        is_primary = primary_key is not None and key == primary_key
        if row.is_primary != is_primary:
            row.is_primary = is_primary
            row.save(update_fields=['is_primary'])


def _normalize_code(value) -> str:
    return str(value or '').strip()


def _previous_code_values(person, field_states, previous_values, authored_fields):
    """Old code-field values changed by this write, for legacy-row proof.

    Explicit previous values come from the PATCH/shared-form save. A retry of
    a pending edit repeats the current value as both old and new, so the
    latest revision whose new value is stored recovers the original old code.
    """
    fields = set(field_states)
    if authored_fields is not None:
        fields &= set(authored_fields)
    previous = {}
    explicit = previous_values if previous_values is not None else {}
    for field in fields:
        state = field_states[field]
        old = _normalize_code(explicit.get(field))
        if old and old.casefold() != state['raw'].casefold():
            previous[field] = old
            continue
        from omop_core.models import PatientRecord, RecordRevision

        record_id = (
            PatientRecord.objects.filter(person=person)
            .values_list('pk', flat=True).first()
        )
        if not record_id:
            continue
        revision = (
            RecordRevision.objects.filter(patient_record_id=record_id, field=field)
            .order_by('-changed_at', '-pk').first()
        )
        if revision is None:
            continue
        revised_old = _normalize_code(revision.old_value)
        if (revised_old
                and revised_old.casefold() != state['raw'].casefold()
                and _normalize_code(revision.new_value) == state['raw']):
            previous[field] = revised_old
    return previous


def _legacy_code_sources(field_states, previous):
    """Legacy sentinel sources proven to belong to a code field being changed.

    A clear or a successful resolution replacement retires the old code row;
    a non-empty unresolved replacement leaves the old diagnosis in place.
    """
    sources = []
    for field, state in field_states.items():
        old = _normalize_code(previous.get(field))
        if not old or old.casefold() == state['raw'].casefold():
            continue
        if state['raw'] and state['resolved'] is None:
            continue
        sources.append(old)
    return sources


def _retire_stale_code_conditions(person, field_states, type_concept_id,
                                  legacy_sources=()) -> None:
    """Retire diagnoses whose code is cleared or successfully replaced.

    A non-empty code that no longer resolves is an unresolved edit, not a
    request to withdraw the previously recorded diagnosis; its row stays.
    Rows are scoped to the writer's fact type so a patient edit never retires
    or hides an imported clinical diagnosis. A code-owned row is identified
    by its provenance rows; a legacy sentinel row only when its source is a
    verified previous value of the code field being cleared or replaced.
    """
    rows = ConditionOccurrence.objects.filter(
        person=person, confidence__isnull=True, is_erroneous=False,
        condition_type_concept_id=type_concept_id,
    ).filter(
        Q(codings__isnull=False) | Q(condition_concept_id=CONCEPT_EHR_TYPE)
    )
    if type_concept_id != CONCEPT_PATIENT_REPORTED_TYPE:
        rows = rows.exclude(condition_type_concept_id=CONCEPT_PATIENT_REPORTED_TYPE)
    legacy_sources = {
        _normalize_code(value).casefold()
        for value in legacy_sources if _normalize_code(value)
    }
    for condition in rows.distinct():
        codings = list(condition.codings.all())
        if not codings:
            source = _normalize_code(condition.condition_source_value).casefold()
            if not source or source not in legacy_sources:
                continue
            keep = False
        else:
            keep = False
            for coding in codings:
                if coding.source_vocabulary_id in ('ICD10CM', 'ICD10'):
                    state = field_states.get(ICD10_FIELD)
                elif coding.source_vocabulary_id == 'SNOMED':
                    state = field_states.get(SNOMED_FIELD)
                else:
                    keep = True
                    break
                if state is None:
                    continue
                if not state['raw']:
                    continue
                if state['resolved'] is None:
                    keep = True
                    break
                if state['resolved'] == condition.condition_concept_id:
                    keep = True
                    break
        if keep:
            continue
        condition.is_erroneous = True
        condition.erroneous_reason = 'Condition code replaced or cleared'
        condition._skip_patient_record_refresh = True
        condition.save(update_fields=['is_erroneous', 'erroneous_reason'])
        del condition._skip_patient_record_refresh


def _write_condition_group(person, candidates_for_group, role, today, type_concept,
                           patient_user_id, *, create=True, preserved_vocabularies=()):
    concept = candidates_for_group[0].concept
    primary = next(
        (candidate for candidate in candidates_for_group if candidate.is_code),
        candidates_for_group[0],
    )
    existing = _find_condition_for_candidates(
        person, concept, today, candidates_for_group, type_concept.pk,
        owned_only=not create,
    )
    if existing is None and not create:
        return False
    created = existing is None
    if existing is not None:
        stored_primary = existing.codings.filter(is_primary=True).first()
        preserve_primary_key = None
        if (stored_primary is not None
                and stored_primary.source_vocabulary_id in preserved_vocabularies):
            preserve_primary_key = (
                stored_primary.source_vocabulary_id,
                stored_primary.source_code.casefold(),
            )
        update_fields = []
        if (existing.condition_concept_id != concept.pk
                and _condition_is_resolved(concept)):
            existing.condition_concept = concept
            update_fields.append('condition_concept')
        if existing.condition_role != role:
            existing.condition_role = role
            update_fields.append('condition_role')
        if preserve_primary_key is None:
            desired_source_value = primary.source_value[:50]
            if existing.condition_source_value != desired_source_value:
                existing.condition_source_value = desired_source_value
                update_fields.append('condition_source_value')
            desired_source_concept = (
                primary.source_concept if primary.is_code else None
            )
            if existing.condition_source_concept_id != (
                    desired_source_concept.pk if desired_source_concept else None):
                existing.condition_source_concept = desired_source_concept
                update_fields.append('condition_source_concept')
        if update_fields:
            existing._skip_patient_record_refresh = True
            existing.save(update_fields=update_fields)
            del existing._skip_patient_record_refresh
        condition_row = existing
    else:
        preserve_primary_key = None
        new_id = next_pk(ConditionOccurrence, 'condition_occurrence_id')
        condition_row = ConditionOccurrence(
            condition_occurrence_id=new_id,
            person=person,
            condition_concept=concept,
            condition_start_date=today,
            condition_type_concept=type_concept,
            condition_source_value=primary.source_value[:50],
            condition_source_concept=(
                primary.source_concept if primary.is_code else None),
            condition_role=role,
        )
        # Skip the post_save signal that calls refresh_patient_record — the
        # PatientRecord fields were already saved by the serializer; deriving
        # now would overwrite the selection with a concept name.
        condition_row._skip_patient_record_refresh = True
        condition_row.save()
        del condition_row._skip_patient_record_refresh
    _sync_condition_codings(
        condition_row, candidates_for_group, primary,
        preserved_vocabularies=preserved_vocabularies,
        primary_key_override=preserve_primary_key,
    )
    if patient_user_id:
        from omop_core.services.omop_projection import _record_patient_provenance
        _record_patient_provenance(
            condition_row, patient_user_id, owned=created)
    return True


def _sync_condition(person, patient_info, today: date, changed_data: dict = None, *,
                    type_concept_id=None, patient_user_id=None, write_fields=None,
                    previous_values=None, disease_recorded=False):
    """Project the patient's diagnosis fields as resolved ConditionOccurrences.

    Source codes resolve through approved SCCM rows (#3216); two codings of
    one concept collapse into one row with the second code in provenance. The
    role follows the oncologic predicate: one cancer keeps the main role and
    demotes a non-cancer diagnosis to pre-existing; two cancers stay main; no
    cancer leaves all as secondary. The onset date is set once and never moved
    by a later edit of the other coding. ``write_fields`` limits authorship to
    the edited fields; other current values are context for dedupe and roles,
    and existing rows are reconciled without creating facts from context only.
    Writes and stale retirements share one savepoint so a failed replacement
    cannot withdraw the diagnosis it was meant to replace.
    """
    if changed_data is None:
        changed_data = {}
    authored_fields = None if write_fields is None else set(write_fields)
    disease = str(_condition_input(patient_info, changed_data, 'disease') or '').strip()
    icd10 = _condition_input(patient_info, changed_data, ICD10_FIELD)
    snomed = _condition_input(patient_info, changed_data, SNOMED_FIELD)

    type_concept = Concept.objects.filter(
        concept_id=type_concept_id or CONCEPT_EHR_TYPE).first()
    if type_concept is None:
        return []

    candidates = []
    if disease:
        candidates.append(_ConditionCandidate(
            field='disease',
            source_value=disease[:50],
            concept=_resolve_disease_concept(disease, type_concept),
        ))

    field_states = {
        ICD10_FIELD: {
            'raw': _normalize_code(icd10), 'resolved': None,
            'vocabulary_id': 'ICD10CM',
        },
        SNOMED_FIELD: {
            'raw': _normalize_code(snomed), 'resolved': None,
            'vocabulary_id': 'SNOMED',
        },
    }
    unresolved = []
    for field, raw in ((ICD10_FIELD, icd10), (SNOMED_FIELD, snomed)):
        code = _normalize_code(raw)
        if not code:
            continue
        resolved, failed = resolve_condition_code(field, code)
        if resolved is None:
            if authored_fields is not None and field not in authored_fields:
                continue
            unresolved.append(failed)
            ops_logger.warning(
                'Condition code not written: field=%s reason=%s',
                field, failed.reason,
            )
            continue
        field_states[field]['resolved'] = resolved.concept.pk
        field_states[field]['vocabulary_id'] = resolved.source_vocabulary_id
        candidates.append(_ConditionCandidate(
            field=field,
            source_value=resolved.source_code[:50],
            concept=resolved.concept,
            source_vocabulary_id=resolved.source_vocabulary_id,
            source_code=resolved.source_code,
            source_concept=resolved.source_concept,
        ))

    # One diagnosis per resolved standard concept; an unresolved title keeps
    # its source text as identity rather than collapsing onto the shared EHR
    # sentinel. A code is primary when present and every code is provenance.
    grouped = {}
    for candidate in candidates:
        if _condition_is_resolved(candidate.concept):
            key = ('concept', candidate.concept.pk)
        else:
            key = ('source', candidate.field, candidate.source_value.casefold())
        grouped.setdefault(key, []).append(candidate)

    from omop_core.services.patient_record_service import _is_oncologic

    groups = []
    for group_candidates in grouped.values():
        primary = next(
            (candidate for candidate in group_candidates if candidate.is_code),
            group_candidates[0],
        )
        probe = ConditionOccurrence(
            condition_concept=primary.concept,
            condition_concept_id=primary.concept.pk,
            condition_source_value=primary.source_value,
            is_erroneous=False,
        )
        groups.append({
            'candidates': group_candidates,
            'is_cancer': _is_oncologic(probe),
        })

    any_cancer = any(group['is_cancer'] for group in groups)
    preserved_vocabularies = set()
    for field, state in field_states.items():
        if state['raw'] and state['resolved'] is None:
            if field == ICD10_FIELD:
                preserved_vocabularies.update(('ICD10CM', 'ICD10'))
            else:
                preserved_vocabularies.add('SNOMED')
    writes = []
    for group in groups:
        if any_cancer:
            role = 'main' if group['is_cancer'] else 'preexisting'
        else:
            role = 'secondary'
        group_candidates = group['candidates']
        if authored_fields is not None:
            authored = [
                candidate for candidate in group_candidates
                if candidate.field in authored_fields
            ]
            if not authored:
                # Context-only values reconcile an existing code-owned row
                # (cleared second coding, role change) but never create one.
                has_code = any(candidate.is_code for candidate in group_candidates)
                has_recorded_title = (
                    disease_recorded
                    and any(candidate.field == 'disease'
                            for candidate in group_candidates)
                )
                if not (has_code or has_recorded_title):
                    continue
                create = False
                authored_group = False
            else:
                create = True
                authored_group = True
        else:
            create = True
            authored_group = True
        writes.append((group_candidates, role, create, authored_group))

    previous = _previous_code_values(
        person, field_states, previous_values, authored_fields)
    legacy_sources = _legacy_code_sources(field_states, previous)
    if authored_fields is None:
        failed_fields = [
            field for field in (ICD10_FIELD, SNOMED_FIELD)
            if field_states[field]['raw']
        ]
    else:
        failed_fields = [
            field for field in (ICD10_FIELD, SNOMED_FIELD)
            if field in authored_fields
        ]
    try:
        with transaction.atomic():
            for group_candidates, role, create, authored_group in writes:
                _write_condition_group(
                    person, group_candidates, role, today, type_concept,
                    patient_user_id if authored_group else None,
                    create=create,
                    preserved_vocabularies=preserved_vocabularies,
                )
            _retire_stale_code_conditions(
                person, field_states, type_concept.pk,
                legacy_sources=legacy_sources,
            )
    except Exception:
        ops_logger.warning(
            'Condition projection failed: fields=%s', sorted(failed_fields),
        )
        already = {item.field for item in unresolved}
        for field in failed_fields:
            if field in already:
                continue
            state = field_states[field]
            unresolved.append(UnresolvedConditionCode(
                field, state['vocabulary_id'], state['raw'],
                'condition projection failed'))
    return unresolved

def _sync_demographics(person, patient_info, changed_data: dict = None) -> None:
    if changed_data is None:
        changed_data = {}
    update_fields = []

    # 'gender' on PatientRecord is a read-only SerializerMethodField so it may not be
    # updated on the model instance after save; fall back to the raw request value.
    gender_str = getattr(patient_info, 'gender', None) or changed_data.get('gender')
    if gender_str:
        concept = get_gender_concept(gender_str)
        if concept:
            person.gender_concept = concept
            person.gender_source_value = gender_str
            update_fields += ['gender_concept', 'gender_source_value']

    dob = getattr(patient_info, 'date_of_birth', None) or changed_data.get('date_of_birth')
    if dob:
        if isinstance(dob, str):
            try:
                dob = dt.strptime(dob, '%Y-%m-%d').date()
            except ValueError:
                dob = None
    if dob:
        pr_precision = getattr(patient_info, 'date_of_birth_precision', None)
        precision = pr_precision if pr_precision is not None else (
            changed_data.get('date_of_birth_precision') if changed_data else None
        )
        person.year_of_birth = dob.year
        if precision == 'year':
            person.month_of_birth = None
            person.day_of_birth = None
        elif precision == 'month':
            person.month_of_birth = dob.month
            person.day_of_birth = None
        else:  # 'day' or unset — preserve full date
            person.month_of_birth = dob.month
            person.day_of_birth = dob.day
        update_fields += ['year_of_birth', 'month_of_birth', 'day_of_birth']

    if update_fields:
        person.save(update_fields=update_fields)


def _sync_therapy_line(person, patient_info, line_number: int, prefix: str, today: date) -> None:
    therapy_name = getattr(patient_info, f'{prefix}_therapy', None)
    start_date = getattr(patient_info, f'{prefix}_start_date', None)
    end_date = getattr(patient_info, f'{prefix}_end_date', None)
    outcome = getattr(patient_info, f'{prefix}_outcome', None)
    # The caller (CB reverse-sync) may resolve the therapy slug to an OMOP concept via its own
    # taxonomy crosswalk and pass it as `{prefix}_therapy_concept_id`. Without it the episode's
    # object/source concept stays "no match" (0) and the derivation reads back therapy_id=None /
    # name="Unknown"; with it the resolved regimen concept flows into episode_object_concept and
    # episode_source_concept, so PatientRecord.{prefix}_therapy_id resolves and drug-specific
    # matching sees the regimen. A None/absent id keeps the prior name-only round-trip.
    therapy_concept_id = getattr(patient_info, f'{prefix}_therapy_concept_id', None)
    # The caller sets `{prefix}_therapy_replaced` only when the line's stored therapy differs from the new
    # one. The line is re-sent whole on every edit, so neither changed_fields nor a name comparison here
    # can tell (an imported line stores its own label, e.g. 'LOT-1'). Absent means "not replaced" (#2763).
    therapy_replaced = getattr(patient_info, f'{prefix}_therapy_replaced', None) is True

    if not therapy_name:
        return

    if Concept.objects.filter(concept_id=CONCEPT_TREATMENT_REGIMEN).first() is None:
        return

    regimen_concept = (
        Concept.objects.filter(concept_id=therapy_concept_id).first()
        if therapy_concept_id else None
    )
    if therapy_concept_id and regimen_concept is None:
        # The caller resolved the slug to a concept its own taxonomy knows, but that concept row is absent
        # from the package Concept table (vocab/crosswalk skew). Fall through to the name-only episode, but
        # say so — otherwise the regimen silently reads back as "Unknown" despite the caller resolving it.
        # Not the line or the concept: they say what this patient was given (#2954).
        logger.warning('{"event": "therapy_concept_not_in_vocab"}')

    # Normalise start_date to a date object
    if start_date and isinstance(start_date, str):
        try:
            start_date = dt.strptime(start_date, '%Y-%m-%d').date()
        except ValueError:
            start_date = None

    # This reverse-sync path resolves drug links by date window rather than an
    # explicit id list, so it selects the DrugExposure ids here and hands them
    # to the shared Episode writer.
    field_concept = Concept.objects.filter(concept_id=CONCEPT_DRUG_EXPOSURE_FIELD).first()
    if field_concept is None:
        return

    existing_episode = Episode.objects.filter(person=person, episode_number=line_number).first()
    ep_start = (existing_episode.episode_start_date if existing_episode else None) or start_date
    ep_end = (existing_episode.episode_end_date if existing_episode else None) or end_date

    drug_qs = DrugExposure.objects.filter(person=person)
    if ep_start:
        drug_qs = drug_qs.filter(drug_exposure_start_date__gte=ep_start)
    if ep_end:
        drug_qs = drug_qs.filter(drug_exposure_start_date__lte=ep_end)

    # Exclude drugs already linked to a *different* episode to prevent
    # cross-episode contamination when end_date is absent.
    other_person_episode_ids = list(
        Episode.objects.filter(person=person)
        .exclude(episode_number=line_number)
        .values_list('episode_id', flat=True)
    )
    if other_person_episode_ids:
        other_episode_drug_ids = set(
            EpisodeEvent.objects.filter(
                episode_id__in=other_person_episode_ids,
                episode_event_field_concept=field_concept,
            ).values_list('event_id', flat=True)
        )
        drug_qs = drug_qs.exclude(drug_exposure_id__in=other_episode_drug_ids)

    drug_exposure_ids = list(drug_qs.values_list('drug_exposure_id', flat=True))

    # This path stores the human therapy name in episode_source_value rather
    # than the 'LOT-{n}' mirror, and persists the edited outcome to OMOP as a
    # LOT-{n}-outcome Observation.
    upsert_therapy_line_episode(
        person,
        line_number=line_number,
        # Both slots get the CB-resolved regimen concept: object_concept is the standard concept the
        # episode is about, source_concept is the (patient-asserted) source concept the derivation reads
        # first — a HemOnc Regimen there is reported 'asserted', anything else 'inferred'. None leaves the
        # historical no-match fallback untouched.
        regimen_concept=regimen_concept,
        regimen_source_concept=regimen_concept,
        start_date=start_date,
        end_date=end_date,
        drug_exposure_ids=drug_exposure_ids,
        outcome=outcome,
        source_value=therapy_name,
        today=today,
        # CB has no therapy end_date field, so a None here is "omitted", never "clear the end date".
        preserve_end_date_when_none=True,
        # CB is authoritative for its patients' therapy lines: a re-resolved regimen must replace an
        # existing source concept (else an A→B edit keeps deriving A). A null concept (unmapped slug on the
        # whole-line re-send) leaves any imported concept intact, unless the caller says the therapy was
        # replaced: then the old concept no longer describes the line (#2763).
        overwrite_source_concept=True,
        therapy_replaced=therapy_replaced,
    )
