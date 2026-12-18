"""Resolve CB condition-code fields to standard Condition concepts (#3216).

`condition_code_icd_10` and `condition_code_snomed_ct` are source codes, not
observations of LOINC 29308-4. Resolution is governed by the approved
SourceCodeConceptMapping row (SCCM); the one-to-many
`icd10_snomed_mappings.json` file is never used to pick a target by ordering.

ICD-10 resolves through an approved SCCM row only. SNOMED also accepts its own
standard Condition concept when no approved SCCM row exists (a SNOMED code is
its own concept; there is no crosswalk guess). Anything else is unresolved and
must not become a sentinel ConditionOccurrence.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Q

from omop_core.models import Concept, SourceCodeConceptMapping

ICD10_FIELD = 'condition_code_icd_10'
SNOMED_FIELD = 'condition_code_snomed_ct'
CONDITION_CODE_FIELDS = frozenset({ICD10_FIELD, SNOMED_FIELD})
CONDITION_WRITER_FIELDS = frozenset({'disease', ICD10_FIELD, SNOMED_FIELD})
ops_logger = logging.getLogger('omop.ops')
ICD10_VOCABULARIES = ('ICD10CM', 'ICD10')
SNOMED_VOCABULARY = 'SNOMED'


@dataclass(frozen=True)
class ResolvedConditionCode:
    field: str
    source_vocabulary_id: str
    source_code: str
    concept: Concept
    source_concept: Concept | None = None


@dataclass(frozen=True)
class UnresolvedConditionCode:
    field: str
    source_vocabulary_id: str
    source_code: str
    reason: str


def _is_standard_condition(concept: Concept | None) -> bool:
    return (
        concept is not None
        and concept.standard_concept == 'S'
        and not concept.invalid_reason
        and concept.domain_id == 'Condition'
    )


def _approved_targets(vocabularies, source_code):
    """Approved SCCM rows for the code, resolved to their target concepts."""
    return list(
        SourceCodeConceptMapping.objects.filter(
            organization__isnull=True,
            status='approved',
            source_vocabulary_id__in=vocabularies,
            source_code__iexact=source_code,
        ).order_by('pk').select_related('target_concept', 'source_concept')
    )


def resolve_condition_code(field: str, raw_code: str):
    """Return ``(ResolvedConditionCode | None, UnresolvedConditionCode | None)``."""
    code = str(raw_code or '').strip()
    vocabularies = ICD10_VOCABULARIES if field == ICD10_FIELD else (SNOMED_VOCABULARY,)
    default_vocab = vocabularies[0]
    if not code:
        return None, UnresolvedConditionCode(field, default_vocab, '', 'empty code')

    rows = _approved_targets(vocabularies, code)
    if rows:
        accepted_by_target = {}
        for row in rows:
            target = row.target_concept
            if _is_standard_condition(target):
                accepted_by_target.setdefault(target.concept_id, row)
        if len(accepted_by_target) == 1:
            accepted = next(iter(accepted_by_target.values()))
            target = accepted.target_concept
            return ResolvedConditionCode(
                field=field,
                source_vocabulary_id=accepted.source_vocabulary_id,
                source_code=code,
                concept=target,
                source_concept=accepted.source_concept,
            ), None
        if len(accepted_by_target) > 1:
            reason = 'approved mappings resolve to different Condition concepts'
        else:
            reason = 'approved mapping target is not a standard Condition concept'
        return None, UnresolvedConditionCode(
            field, rows[0].source_vocabulary_id, code, reason)

    if field == SNOMED_FIELD:
        concepts = list(
            Concept.objects.filter(
                vocabulary_id=SNOMED_VOCABULARY,
                concept_code__iexact=code,
                domain_id='Condition',
                standard_concept='S',
            ).filter(
                Q(invalid_reason__isnull=True) | Q(invalid_reason='')
            )[:2]
        )
        if len(concepts) == 1:
            concept = concepts[0]
            return ResolvedConditionCode(
                field=field,
                source_vocabulary_id=SNOMED_VOCABULARY,
                source_code=code,
                concept=concept,
                source_concept=concept,
            ), None
        if len(concepts) > 1:
            reason = 'multiple standard SNOMED Condition concepts carry this code'
        else:
            reason = 'no approved mapping or standard SNOMED Condition concept'
        return None, UnresolvedConditionCode(
            field, SNOMED_VOCABULARY, code, reason)

    return None, UnresolvedConditionCode(
        field, default_vocab, code, 'no approved mapping to a standard Condition concept')


def _same_recorded_disease_title(revision_value, disease) -> bool:
    """Whether a revision value and the current title are the same disease.

    Canonical synonyms compare equal (``Carcinoma of breast`` and
    ``Breast Cancer``), so an equivalent pending title still classifies a
    code-only write; stripped casefold covers spacing and casing as before.
    """
    from omop_core.services.patient_record_service import _canonicalize_disease

    recorded = _canonicalize_disease(str(revision_value or '').strip())
    current = _canonicalize_disease(str(disease or '').strip())
    return recorded.strip().casefold() == current.strip().casefold()


def _withdraw_title_after_failed_projection(person, *, disease, context_codes,
                                            authorship, patient_author):
    """Persist the title withdrawal after a combined write rolled back.

    Runs in its own savepoint and catches its own failures so a failed
    compensation cannot invalidate the outer PatientRecord transaction or
    trigger a rollback of the saved edit. If role context cannot be resolved,
    retries with less context so the binding withdrawal still commits.
    """
    attempts = (
        (disease, context_codes),
        (None, context_codes),
        (None, {}),
    )
    for context_disease, codes in attempts:
        try:
            with transaction.atomic():
                withdraw_disease_projection(
                    person, authorship=authorship, patient_author=patient_author,
                    context_disease=context_disease, context_codes=codes,
                    raise_on_error=True)
            return
        except Exception:
            continue
    ops_logger.warning('Disease projection withdrawal failed')


def project_condition_codes(person, edits, *, fact_date=None, dates=None,
                            authorship=None, previous_values=None,
                            patient_author=False, withdraw_title=False):
    """Write changed condition fields through the condition writer.

    Code fields are sent together with the current recorded disease title as
    role context, sharing any existing durable bindings for the same concept.
    ``withdraw_title`` withdraws the existing title-only binding in the same
    save while keeping a replacement title as context only, so a combined
    title edit plus code edit keeps the occurrence, its onset and its role
    context instead of retiring and re-dating it. Returns the code fields
    that wrote successfully; unresolved codes stay unacknowledged so their
    PatientRecord edits remain pending.
    """
    edits = {
        field: value for field, value in edits.items()
        if field in CONDITION_CODE_FIELDS
    }
    if not edits and not withdraw_title:
        return set()
    from types import SimpleNamespace

    from django.utils import timezone

    from omop_core.models import (
        Concept, PatientRecord, RecordRevision,
    )
    from omop_core.services.omop_write_service import (
        CONDITION_PROJECTION_FAILED_REASON, _sync_condition,
    )

    authorship = authorship or {}
    requested_type = authorship.get('type_concept_id')
    if patient_author and not requested_type:
        if edits:
            ops_logger.warning(
                'Condition code projection skipped: patient self-report type not loaded')
        return set()
    from omop_core.services.mappings import CONCEPT_EHR_TYPE

    effective_type = requested_type or CONCEPT_EHR_TYPE
    if not Concept.objects.filter(pk=effective_type).exists():
        if edits:
            ops_logger.warning(
                'Condition code projection skipped: type concept %s not loaded',
                effective_type)
        return set()

    record_row = (
        PatientRecord.objects.filter(person=person)
        .only('id', 'disease', ICD10_FIELD, SNOMED_FIELD)
        .first()
    )
    current = {
        'disease': getattr(record_row, 'disease', None),
        ICD10_FIELD: getattr(record_row, ICD10_FIELD, None),
        SNOMED_FIELD: getattr(record_row, SNOMED_FIELD, None),
    }
    disease = current.get('disease')
    if disease and 'disease' not in edits:
        latest = (
            RecordRevision.objects.filter(
                patient_record_id=record_row.pk, field='disease',
            ).order_by('-changed_at', '-pk').first()
            if record_row is not None else None
        )
        recorded_title = bool(
            latest is not None
            and _same_recorded_disease_title(latest.new_value, disease)
        )
        if not recorded_title:
            disease = None
    values = {
        'disease': disease,
        ICD10_FIELD: current.get(ICD10_FIELD),
        SNOMED_FIELD: current.get(SNOMED_FIELD),
    }
    values.update(edits)
    if fact_date is None and dates:
        present = [dates[field] for field in edits if dates.get(field)]
        fact_date = min(present) if present else None
    write_fields = set(edits)
    if withdraw_title:
        write_fields.add('disease')
    context_codes = {
        field: current.get(field)
        for field in (ICD10_FIELD, SNOMED_FIELD)
        if field not in edits
    }
    try:
        with transaction.atomic():
            unresolved = _sync_condition(
                person,
                SimpleNamespace(person=person, **values),
                fact_date or timezone.localdate(),
                type_concept_id=requested_type,
                patient_user_id=authorship.get('patient_user_id'),
                write_fields=write_fields,
                previous_values=previous_values,
                withdraw_disease=withdraw_title,
            ) or []
    except Exception:
        ops_logger.warning(
            'Condition projection failed: fields=%s', sorted(edits))
        if withdraw_title:
            _withdraw_title_after_failed_projection(
                person, disease=disease, context_codes=context_codes,
                authorship=authorship, patient_author=patient_author)
        return set()
    failed = {item.field for item in unresolved}
    if withdraw_title and any(
        item.field == 'disease'
        and item.reason == CONDITION_PROJECTION_FAILED_REASON
        for item in unresolved
    ):
        # The writer rolled back its savepoint, including the title withdrawal;
        # persist the withdrawal independently so a retry of the code (whose
        # title is now an echo) still clears the old binding.
        _withdraw_title_after_failed_projection(
            person, disease=disease, context_codes=context_codes,
            authorship=authorship, patient_author=patient_author)
    return set(edits) - failed


def withdraw_disease_projection(person, *, authorship=None, patient_author=False,
                                context_disease=None, context_codes=None,
                                raise_on_error=False):
    """Withdraw any existing title-only binding when the record's title is edited.

    New title edits remain record-only; an older binding created before that
    rule must still be removed so its diagnosis does not outlive the edit.
    The same author type is scoped, so a patient edit never withdraws an EHR
    clinician's title. ``context_disease`` and ``context_codes`` keep saved
    replacement title and unchanged code context for surviving condition
    bindings.
    """
    authorship = authorship or {}
    requested_type = authorship.get('type_concept_id')
    if patient_author and not requested_type:
        return
    from types import SimpleNamespace

    from django.utils import timezone

    from omop_core.models import Concept
    from omop_core.services.mappings import CONCEPT_EHR_TYPE
    from omop_core.services.omop_write_service import _sync_condition

    effective_type = requested_type or CONCEPT_EHR_TYPE
    if not Concept.objects.filter(pk=effective_type).exists():
        if raise_on_error:
            raise RuntimeError('condition type concept unavailable')
        return
    context_codes = context_codes or {}
    try:
        unresolved = _sync_condition(
            person,
            SimpleNamespace(
                person=person,
                disease=str(context_disease or '').strip(),
                condition_code_icd_10=str(context_codes.get(ICD10_FIELD) or '').strip(),
                condition_code_snomed_ct=str(context_codes.get(SNOMED_FIELD) or '').strip(),
            ),
            timezone.localdate(),
            type_concept_id=requested_type,
            write_fields={'disease'},
            withdraw_disease=True,
        ) or []
        if raise_on_error and any(item.field == 'disease' for item in unresolved):
            raise RuntimeError('disease projection withdrawal failed')
    except Exception:
        if raise_on_error:
            raise
        ops_logger.warning('Disease projection withdrawal failed')
