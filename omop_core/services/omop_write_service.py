# omop_core/services/omop_write_service.py
import logging
from dataclasses import dataclass
from datetime import date, datetime as dt

from django.db import transaction
from django.db.models import Q

from omop_core.models import (
    Concept, Measurement, ConditionOccurrence, ConditionOccurrenceCoding,
    ConditionProjection, DrugExposure, Observation, ProcedureOccurrence,
)
from omop_core.services.pk import next_pk
from omop_core.services.episode_service import upsert_therapy_line_episode
from omop_core.services.condition_codes import (
    ICD10_FIELD, SNOMED_FIELD, UnresolvedConditionCode,
    forget_condition_onsets, matching_retry_condition_onset,
    resolve_condition_code,
)
from omop_oncology.models import Episode, EpisodeEvent
from omop_core.services.mappings import (
    LAB_FIELD_TO_LOINC,
    LAB_FIELD_ALIAS_TO_CANONICAL,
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
    condition_changed = changed_fields & set(_CONDITION_WRITER_FIELDS)
    if condition_changed:
        _sync_condition(
            person, patient_info, today, changed_data,
            write_fields=condition_changed,
        )
    if changed_fields & DEMOGRAPHIC_FIELDS:
        _sync_demographics(person, patient_info, changed_data)
    for line_number, prefix in THERAPY_LINE_PREFIXES.items():
        line_fields = {
            f'{prefix}_{s}' for s in (
                'therapy', 'start_date', 'end_date', 'outcome', 'mrd_status',
                'intent', 'discontinuation_reason',
            )
        }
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
        from omop_core.services.patient_record_service import replaced_result_columns
        for column, stated in replaced_result_columns(
                existing, {'value_as_number': value}).items():
            setattr(existing, column, stated)
        existing._skip_patient_record_refresh = True
        existing.save(update_fields=['value_as_number', 'value_as_string', 'operator_concept'])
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


_CONDITION_WRITER_FIELDS = ('disease', ICD10_FIELD, SNOMED_FIELD)
CONDITION_PROJECTION_FAILED_REASON = 'condition projection failed'


def _normalize_code(value) -> str:
    return str(value or '').strip()


def _condition_field_priority(field_name: str) -> int:
    return 0 if field_name == ICD10_FIELD else 1


def _default_code_vocabulary(field_name: str) -> str:
    return ICD10_FIELD == field_name and 'ICD10CM' or 'SNOMED'


def _condition_is_current(condition, today: date) -> bool:
    if condition.condition_start_date and condition.condition_start_date > today:
        return False
    if condition.condition_end_date and condition.condition_end_date < today:
        return False
    return True


def _upgrade_legacy_sentinel(person, type_concept, field_name, resolved, today):
    """Bind the old writer's sentinel row when the current code matches it.

    Only an active, unclaimed EHR-sentinel code row with the exact code is
    upgraded. Title-sourced sentinels and ended rows are left untouched.
    """
    from omop_core.services.write_descriptor import PINNED_PROJECTION_SOURCE_VALUES

    rows = (
        ConditionOccurrence.objects.filter(
            person=person,
            confidence__isnull=True,
            is_erroneous=False,
            condition_type_concept_id=type_concept.pk,
            condition_concept_id=CONCEPT_EHR_TYPE,
            condition_source_value__iexact=resolved.source_code,
            projections__isnull=True,
            codings__isnull=True,
        )
        .exclude(condition_source_value__in=PINNED_PROJECTION_SOURCE_VALUES)
        .filter(Q(condition_end_date__isnull=True) | Q(condition_end_date__gte=today))
        .order_by('condition_start_date', 'condition_occurrence_id')
    )
    if type_concept.pk != CONCEPT_PATIENT_REPORTED_TYPE:
        rows = rows.exclude(condition_type_concept_id=CONCEPT_PATIENT_REPORTED_TYPE)
    matches = list(rows[:2])
    if len(matches) != 1:
        return None
    condition = matches[0]
    if not _condition_is_current(condition, today):
        return None
    condition.condition_concept = resolved.concept
    condition._skip_patient_record_refresh = True
    condition.save(update_fields=['condition_concept'])
    del condition._skip_patient_record_refresh
    ConditionProjection.objects.create(
        person=person,
        field_name=field_name,
        type_concept_id=type_concept.pk,
        condition=condition,
        projected_value=resolved.source_code,
        source_vocabulary_id=resolved.source_vocabulary_id,
    )
    return condition


def _retire_legacy_sentinel_rows(person, type_concept, sources, today):
    sources = {
        _normalize_code(value).casefold()
        for value in sources if _normalize_code(value)
    }
    if not sources:
        return
    rows = ConditionOccurrence.objects.filter(
        person=person,
        confidence__isnull=True,
        is_erroneous=False,
        condition_type_concept_id=type_concept.pk,
        condition_concept_id=CONCEPT_EHR_TYPE,
        projections__isnull=True,
        codings__isnull=True,
    ).filter(Q(condition_end_date__isnull=True) | Q(condition_end_date__gte=today))
    if type_concept.pk != CONCEPT_PATIENT_REPORTED_TYPE:
        rows = rows.exclude(condition_type_concept_id=CONCEPT_PATIENT_REPORTED_TYPE)
    for condition in rows.distinct():
        source = _normalize_code(condition.condition_source_value).casefold()
        if source not in sources:
            continue
        condition.is_erroneous = True
        condition.erroneous_reason = 'Condition code replaced or cleared'
        condition._skip_patient_record_refresh = True
        condition.save(update_fields=['is_erroneous', 'erroneous_reason'])
        del condition._skip_patient_record_refresh


def _sync_condition_occurrence_from_bindings(condition, bindings) -> None:
    """Rebuild one occurrence's codings and primary source from its bindings."""
    code_bindings = sorted(
        (
            binding for binding in bindings
            if binding.field_name in (ICD10_FIELD, SNOMED_FIELD)
            and _normalize_code(binding.projected_value)
        ),
        key=lambda binding: (
            _condition_field_priority(binding.field_name), binding.pk or 0,
        ),
    )
    desired = {}
    primary_key = None
    for binding in code_bindings:
        code = _normalize_code(binding.projected_value)
        vocabulary = (
            _normalize_code(binding.source_vocabulary_id)
            or _default_code_vocabulary(binding.field_name)
        )
        key = (vocabulary, code.casefold())
        desired[key] = (binding, code, vocabulary)
        if primary_key is None:
            primary_key = key

    stored = list(condition.codings.all())
    for row in stored:
        key = (row.source_vocabulary_id, row.source_code.casefold())
        if key not in desired:
            row.delete()
    for key, (binding, code, vocabulary) in desired.items():
        is_primary = key == primary_key
        row = ConditionOccurrenceCoding.objects.filter(
            condition=condition,
            source_vocabulary_id=vocabulary,
            source_code__iexact=code,
        ).first()
        if row is None:
            ConditionOccurrenceCoding.objects.create(
                condition=condition,
                source_vocabulary_id=vocabulary,
                source_code=code,
                is_primary=is_primary,
            )
            continue
        update_fields = []
        if row.source_code != code:
            row.source_code = code
            update_fields.append('source_code')
        if row.is_primary != is_primary:
            row.is_primary = is_primary
            update_fields.append('is_primary')
        if update_fields:
            row.save(update_fields=update_fields)

    if code_bindings:
        primary_binding, primary_code, _vocabulary = desired[primary_key]
        source_value = primary_code[:50]
        resolved, _failed = resolve_condition_code(
            primary_binding.field_name, primary_code)
        if resolved is not None:
            source_concept = resolved.source_concept
        elif (condition.condition_source_value or '').strip().casefold() == primary_code.casefold():
            source_concept = condition.condition_source_concept
        else:
            source_concept = None
    else:
        disease_bindings = sorted(
            (b for b in bindings if b.field_name == 'disease'),
            key=lambda binding: binding.pk or 0,
        )
        if disease_bindings:
            source_value = _normalize_code(disease_bindings[0].projected_value)[:50]
        else:
            source_value = condition.condition_source_value or ''
        source_concept = None

    update_fields = []
    if condition.condition_source_value != source_value:
        condition.condition_source_value = source_value
        update_fields.append('condition_source_value')
    source_concept_id = source_concept.pk if source_concept is not None else None
    if condition.condition_source_concept_id != source_concept_id:
        condition.condition_source_concept = source_concept
        update_fields.append('condition_source_concept')
    if update_fields:
        condition._skip_patient_record_refresh = True
        condition.save(update_fields=update_fields)
        del condition._skip_patient_record_refresh


def _condition_probe_is_cancer(concept, source_value) -> bool:
    from omop_core.services.patient_record_service import _is_oncologic

    probe = ConditionOccurrence(
        condition_concept=concept,
        condition_concept_id=concept.pk if concept is not None else 0,
        condition_source_value=source_value or '',
        is_erroneous=False,
        condition_role='main',
    )
    return _is_oncologic(probe)


def _sync_condition(person, patient_info, today: date, changed_data: dict = None, *,
                    type_concept_id=None, patient_user_id=None, write_fields=None,
                    previous_values=None, withdraw_disease=False,
                    preserve_onset=True):
    """Project the patient's diagnosis fields from durable field bindings.

    Each successfully projected field (disease title, ICD-10, SNOMED) owns a
    ConditionProjection row keyed by person, field and author type. A row is
    reused only through those bindings, so imported title rows are never
    adopted, title-only rows keep their ownership, cleared fields withdraw
    only their own binding, and an unresolved replacement preserves both its
    previous binding and coding. ``withdraw_disease`` removes the title-only
    binding while keeping the supplied disease value as role context only.
    Code fields resolve through approved SCCM rows (#3216), a second coding is
    stored in ConditionOccurrenceCoding, roles follow the shared oncologic
    predicate, and onset dates never move. Writes and retirements share one
    savepoint.
    """
    if changed_data is None:
        changed_data = {}
    if write_fields is None:
        authored_fields = None
    else:
        authored_fields = set(write_fields) & set(_CONDITION_WRITER_FIELDS)
    disease = str(_condition_input(patient_info, changed_data, 'disease') or '').strip()
    icd10 = _condition_input(patient_info, changed_data, ICD10_FIELD)
    snomed = _condition_input(patient_info, changed_data, SNOMED_FIELD)

    type_concept = Concept.objects.filter(
        concept_id=type_concept_id or CONCEPT_EHR_TYPE).first()
    if type_concept is None:
        return []

    field_states = {
        ICD10_FIELD: {
            'raw': _normalize_code(icd10), 'resolved': None,
            'resolved_obj': None, 'vocabulary_id': 'ICD10CM',
        },
        SNOMED_FIELD: {
            'raw': _normalize_code(snomed), 'resolved': None,
            'resolved_obj': None, 'vocabulary_id': 'SNOMED',
        },
    }
    unresolved = []
    for field in (ICD10_FIELD, SNOMED_FIELD):
        code = field_states[field]['raw']
        if not code:
            continue
        resolved, failed = resolve_condition_code(field, code)
        authored = authored_fields is None or field in authored_fields
        if resolved is None:
            if authored:
                unresolved.append(failed)
                ops_logger.warning(
                    'Condition code not written: field=%s reason=%s',
                    field, failed.reason,
                )
            continue
        field_states[field]['resolved'] = resolved.concept.pk
        field_states[field]['resolved_obj'] = resolved
        field_states[field]['vocabulary_id'] = resolved.source_vocabulary_id

    if authored_fields is None:
        failed_fields = [
            field for field in _CONDITION_WRITER_FIELDS
            if (field == 'disease' and disease)
            or (field != 'disease' and field_states[field]['raw'])
        ]
    else:
        failed_fields = [
            field for field in _CONDITION_WRITER_FIELDS
            if field in authored_fields
        ]

    try:
        with transaction.atomic():
            projections = list(
                ConditionProjection.objects.filter(
                    person=person, type_concept_id=type_concept.pk,
                ).select_related('condition')
            )
            existing = {}
            previously_owned = set()
            for projection in projections:
                condition = projection.condition
                if (condition.is_erroneous
                        or condition.condition_type_concept_id != type_concept.pk
                        or condition.confidence is not None
                        or projection.field_name not in _CONDITION_WRITER_FIELDS):
                    projection.delete()
                    continue
                existing[projection.field_name] = projection
                previously_owned.add(condition.pk)

            # Strict legacy upgrade for a resolved code whose old sentinel row
            # matches the code being written and has no conflicting ownership.
            for field in (ICD10_FIELD, SNOMED_FIELD):
                if field in existing:
                    continue
                if authored_fields is not None and field not in authored_fields:
                    continue
                resolved = field_states[field]['resolved_obj']
                if resolved is None:
                    continue
                upgraded = _upgrade_legacy_sentinel(
                    person, type_concept, field, resolved, today)
                if upgraded is not None:
                    projection = ConditionProjection.objects.get(
                        person=person, field_name=field,
                        type_concept_id=type_concept.pk)
                    existing[field] = projection
                    previously_owned.add(upgraded.pk)

            pre_edit_condition_ids = {
                projection.condition_id for projection in existing.values()
            }
            pre_edit_owned_by_concept = {}
            if pre_edit_condition_ids:
                for condition in ConditionOccurrence.objects.filter(
                    pk__in=pre_edit_condition_ids,
                    is_erroneous=False,
                    confidence__isnull=True,
                    condition_type_concept_id=type_concept.pk,
                ).select_related('condition_concept'):
                    pre_edit_owned_by_concept.setdefault(
                        condition.condition_concept_id, []).append(condition)

            # Build the authored transitions.
            targets = {}
            removals = set()
            for field in _CONDITION_WRITER_FIELDS:
                authored = authored_fields is None or field in authored_fields
                if not authored:
                    continue
                if field == 'disease':
                    if withdraw_disease or not disease:
                        removals.add(field)
                        continue
                    concept = _resolve_disease_concept(disease, type_concept)
                    resolved_condition = _condition_is_resolved(concept)
                    key = (
                        ('concept', concept.pk) if resolved_condition
                        else ('source', concept.pk, disease[:50].casefold())
                    )
                    targets[field] = {
                        'key': key, 'concept': concept,
                        'source_value': disease[:50],
                        'projected_value': disease,
                        'source_vocabulary_id': '',
                        'is_code': False,
                    }
                    continue
                state = field_states[field]
                if not state['raw']:
                    removals.add(field)
                    continue
                if state['resolved'] is None:
                    # Non-empty unresolved replacement: leave the old binding
                    # and coding in place so the pending edit cannot withdraw
                    # the diagnosis the reader already had.
                    continue
                resolved = state['resolved_obj']
                targets[field] = {
                    'key': ('concept', resolved.concept.pk),
                    'concept': resolved.concept,
                    'source_value': resolved.source_code[:50],
                    'projected_value': resolved.source_code,
                    'source_vocabulary_id': resolved.source_vocabulary_id,
                    'is_code': True,
                }

            for field in removals:
                projection = existing.pop(field, None)
                if projection is not None:
                    previously_owned.add(projection.condition_id)
                    projection.delete()

            created_condition_ids = set()
            authored_condition_ids = set()
            # Resolve target occurrences grouped by concept/title key.
            grouped_targets = {}
            for field, target in targets.items():
                grouped_targets.setdefault(target['key'], {})[field] = target
            for key, field_targets in grouped_targets.items():
                target0 = next(iter(field_targets.values()))
                concept = target0['concept']
                active_projections = list(
                    ConditionProjection.objects.filter(
                        person=person,
                        type_concept_id=type_concept.pk,
                        condition__is_erroneous=False,
                        condition__condition_type_concept_id=type_concept.pk,
                        condition__confidence__isnull=True,
                    ).select_related('condition')
                )
                candidate_map = {
                    condition.pk: condition
                    for condition in pre_edit_owned_by_concept.get(concept.pk, [])
                }
                for projection in active_projections:
                    condition = projection.condition
                    candidate_map[condition.pk] = condition
                candidates = []
                for condition in candidate_map.values():
                    if condition.condition_concept_id != concept.pk:
                        continue
                    if (condition.condition_type_concept_id != type_concept.pk
                            or condition.is_erroneous
                            or condition.confidence is not None):
                        continue
                    if key[0] == 'source' and (
                            (condition.condition_source_value or '').strip().casefold()
                            != target0['source_value'].casefold()):
                        continue
                    candidates.append(condition)
                if candidates:
                    condition = min(
                        candidates,
                        key=lambda row: (row.condition_start_date, row.condition_occurrence_id),
                    )
                else:
                    new_id = next_pk(ConditionOccurrence, 'condition_occurrence_id')
                    primary_field = min(
                        field_targets,
                        key=lambda field: (
                            0 if field_targets[field]['is_code'] else 1,
                            _condition_field_priority(field),
                        ),
                    )
                    primary_target = field_targets[primary_field]
                    source_concept = None
                    if primary_target['is_code']:
                        primary_resolved = field_states[primary_field]['resolved_obj']
                        source_concept = primary_resolved.source_concept
                    start_date = today
                    code_targets = [
                        (target_field, target['projected_value'])
                        for target_field, target in field_targets.items()
                        if target['is_code']
                    ]
                    if code_targets and preserve_onset:
                        try:
                            with transaction.atomic():
                                preserved = matching_retry_condition_onset(
                                    person,
                                    type_concept_id=type_concept.pk,
                                    concept_id=concept.pk,
                                    code_targets=code_targets,
                                )
                        except Exception as exc:
                            ops_logger.warning(
                                'Condition onset lookup failed: person_id=%s fields=%s error=%s',
                                getattr(person, 'pk', None),
                                sorted(field for field, _code in code_targets),
                                type(exc).__name__)
                            preserved = None
                        if preserved is not None:
                            start_date = preserved
                    condition = ConditionOccurrence(
                        condition_occurrence_id=new_id,
                        person=person,
                        condition_concept=concept,
                        condition_start_date=start_date,
                        condition_type_concept=type_concept,
                        condition_source_value=primary_target['source_value'][:50],
                        condition_source_concept=source_concept,
                        condition_role='main',
                    )
                    condition._skip_patient_record_refresh = True
                    condition.save()
                    del condition._skip_patient_record_refresh
                    created_condition_ids.add(condition.pk)

                for field, target in field_targets.items():
                    projection = existing.get(field)
                    if projection is not None:
                        update_fields = []
                        if projection.condition_id != condition.pk:
                            previously_owned.add(projection.condition_id)
                            projection.condition = condition
                            update_fields.append('condition')
                        if projection.projected_value != target['projected_value']:
                            projection.projected_value = target['projected_value']
                            update_fields.append('projected_value')
                        if projection.source_vocabulary_id != target['source_vocabulary_id']:
                            projection.source_vocabulary_id = target['source_vocabulary_id']
                            update_fields.append('source_vocabulary_id')
                        if update_fields:
                            projection.save(update_fields=update_fields)
                    else:
                        projection = ConditionProjection.objects.create(
                            person=person,
                            field_name=field,
                            type_concept_id=type_concept.pk,
                            condition=condition,
                            projected_value=target['projected_value'],
                            source_vocabulary_id=target['source_vocabulary_id'],
                        )
                        existing[field] = projection
                    authored_condition_ids.add(condition.pk)

            # Reload bindings for active conditions of this author type.
            active_projections = list(
                ConditionProjection.objects.filter(
                    person=person,
                    type_concept_id=type_concept.pk,
                    condition__is_erroneous=False,
                    condition__condition_type_concept_id=type_concept.pk,
                    condition__confidence__isnull=True,
                ).select_related('condition')
            )
            bindings_by_condition = {}
            for projection in active_projections:
                bindings_by_condition.setdefault(projection.condition_id, []).append(projection)

            retire_ids = previously_owned - set(bindings_by_condition)
            if retire_ids:
                for condition in ConditionOccurrence.objects.filter(
                    person=person,
                    condition_occurrence_id__in=retire_ids,
                    condition_type_concept_id=type_concept.pk,
                    confidence__isnull=True,
                    is_erroneous=False,
                ):
                    if condition.pk in bindings_by_condition:
                        continue
                    condition.is_erroneous = True
                    condition.erroneous_reason = 'Condition code replaced or cleared'
                    condition._skip_patient_record_refresh = True
                    condition.save(update_fields=['is_erroneous', 'erroneous_reason'])
                    del condition._skip_patient_record_refresh

            bound_conditions = list(
                ConditionOccurrence.objects.filter(
                    person=person,
                    condition_occurrence_id__in=bindings_by_condition.keys(),
                    condition_type_concept_id=type_concept.pk,
                    confidence__isnull=True,
                    is_erroneous=False,
                ).select_related('condition_concept')
            )
            for condition in bound_conditions:
                _sync_condition_occurrence_from_bindings(
                    condition, bindings_by_condition[condition.pk])

            # Recompute roles over the resulting writer-owned picture plus
            # valid context from fields this save did not author.
            context_probes = []
            if (authored_fields is None or 'disease' not in authored_fields
                    or withdraw_disease) and disease:
                context_probes.append((
                    _resolve_disease_concept(disease, type_concept), disease[:50]))
            for field in (ICD10_FIELD, SNOMED_FIELD):
                if authored_fields is not None and field in authored_fields:
                    continue
                state = field_states[field]
                if not state['raw']:
                    continue
                if state['resolved_obj'] is not None:
                    context_probes.append((
                        state['resolved_obj'].concept,
                        state['resolved_obj'].source_code[:50]))
                else:
                    context_probes.append((type_concept, state['raw'][:50]))
            condition_is_cancer = {
                condition.pk: _condition_probe_is_cancer(
                    condition.condition_concept, condition.condition_source_value)
                for condition in bound_conditions
            }
            any_cancer = any(condition_is_cancer.values()) or any(
                _condition_probe_is_cancer(concept, source)
                for concept, source in context_probes
            )
            for condition in bound_conditions:
                if any_cancer:
                    role = 'main' if condition_is_cancer[condition.pk] else 'preexisting'
                else:
                    role = 'secondary'
                if condition.condition_role != role:
                    condition.condition_role = role
                    condition._skip_patient_record_refresh = True
                    condition.save(update_fields=['condition_role'])
                    del condition._skip_patient_record_refresh

            # Record patient provenance only for occurrences that received an
            # authored field in this save, never for context-only reconciles.
            if patient_user_id:
                from omop_core.services.omop_projection import _record_patient_provenance

                for condition in bound_conditions:
                    if condition.pk not in authored_condition_ids:
                        continue
                    _record_patient_provenance(
                        condition, patient_user_id,
                        owned=condition.pk in created_condition_ids,
                    )

            # Legacy sentinel rows are retired only with explicit previous
            # code-field evidence from this save (clear or resolved replace).
            legacy_sources = []
            if previous_values is not None:
                for field in (ICD10_FIELD, SNOMED_FIELD):
                    if authored_fields is not None and field not in authored_fields:
                        continue
                    old = _normalize_code(previous_values.get(field))
                    state = field_states[field]
                    if not old or old.casefold() == state['raw'].casefold():
                        continue
                    if state['raw'] and state['resolved'] is None:
                        continue
                    legacy_sources.append(old)
            _retire_legacy_sentinel_rows(
                person, type_concept, legacy_sources, today)
            resolved_fields = {
                field for field in (ICD10_FIELD, SNOMED_FIELD)
                if (authored_fields is None or field in authored_fields)
                and (not field_states[field]['raw']
                     or field_states[field]['resolved'] is not None)
            }
            if resolved_fields:
                try:
                    with transaction.atomic():
                        forget_condition_onsets(person, resolved_fields)
                except Exception as exc:
                    ops_logger.warning(
                        'Condition onset metadata cleanup failed: person_id=%s fields=%s error=%s',
                        getattr(person, 'pk', None), sorted(resolved_fields),
                        type(exc).__name__)
    except Exception:
        ops_logger.warning(
            'Condition projection failed: fields=%s', sorted(failed_fields),
        )
        already = {item.field for item in unresolved}
        for field in failed_fields:
            if field in already:
                continue
            state = field_states.get(field)
            if state is None:
                vocabulary, raw = '', disease[:50]
            else:
                vocabulary, raw = state['vocabulary_id'], state['raw']
            unresolved.append(UnresolvedConditionCode(
                field, vocabulary, raw, CONDITION_PROJECTION_FAILED_REASON))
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
    mrd_status = getattr(patient_info, f'{prefix}_mrd_status', None)
    from omop_core.services.mrd_status import (
        is_legacy_mrd_outcome, normalize_mrd_status,
    )
    from omop_core.services.therapy_errors import TherapyLineValidationError
    try:
        mrd_status = normalize_mrd_status(mrd_status)
    except ValueError as exc:
        raise TherapyLineValidationError('mrd_status_invalid') from exc
    legacy_mrd_outcome = bool(outcome and is_legacy_mrd_outcome(outcome))
    if legacy_mrd_outcome:
        outcome = None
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

    # The primary cancer's line, as the writer below picks it (#1739).
    from omop_core.services.disease_episodes import primary_lines
    existing_episode = primary_lines(person).filter(episode_number=line_number).order_by('episode_id').first()
    ep_start = (existing_episode.known_start_date if existing_episode else None) or start_date
    ep_end = (existing_episode.episode_end_date if existing_episode else None) or end_date

    # With no known start there is no window: everything the person took before
    # the line ended would become part of it (#2866).
    drug_qs = (DrugExposure.objects.filter(person=person, drug_exposure_start_date__gte=ep_start)
               if ep_start else DrugExposure.objects.none())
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

    if legacy_mrd_outcome:
        # Do not overwrite this line's own status fact (including a
        # migration-preserved conflict or an invalid legacy value). Another
        # line's or a provisional observation is not this line's status.
        status_rows = Observation.objects.filter(
            person=person, is_erroneous=False, confidence__isnull=True,
            observation_source_value=f'LOT-{line_number}-mrd-status',
        )
        if existing_episode is not None:
            own = status_rows.filter(
                observation_event_id=existing_episode.episode_id)
            has_status = own.exists() or status_rows.filter(
                observation_event_id__isnull=True).exists()
        else:
            has_status = status_rows.filter(
                observation_event_id__isnull=True).exists()
        if has_status:
            mrd_status = None
        elif not mrd_status:
            mrd_status = 'negative'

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
        mrd_status=mrd_status,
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
