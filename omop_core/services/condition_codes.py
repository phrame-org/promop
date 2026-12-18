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

from django.db.models import Q

from omop_core.models import Concept, SourceCodeConceptMapping

ICD10_FIELD = 'condition_code_icd_10'
SNOMED_FIELD = 'condition_code_snomed_ct'
CONDITION_CODE_FIELDS = frozenset({ICD10_FIELD, SNOMED_FIELD})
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


def project_condition_codes(person, edits, *, fact_date=None, dates=None,
                            authorship=None, include_disease=False,
                            previous_values=None, patient_author=False):
    """Write changed condition-code fields through the condition writer.

    Both code fields and an independently recorded disease are sent together
    so dedupe and the main/pre-existing role see the whole diagnosis picture.
    A disease label derived from a code-only condition is not reasserted as
    its own diagnosis. Returns the edited fields that resolved and were
    written (unresolved codes stay unacknowledged, so their PatientRecord
    edits remain pending).
    """
    edits = {
        field: value for field, value in edits.items()
        if field in (ICD10_FIELD, SNOMED_FIELD)
    }
    if not edits:
        return set()
    from types import SimpleNamespace

    from django.utils import timezone

    from omop_core.models import (
        Concept, ConditionOccurrence, PatientRecord, RecordRevision,
    )
    from omop_core.services.omop_write_service import _sync_condition

    authorship = authorship or {}
    requested_type = authorship.get('type_concept_id')
    if patient_author and not requested_type:
        ops_logger.warning(
            'Condition code projection skipped: patient self-report type not loaded')
        return set()
    from omop_core.services.mappings import CONCEPT_EHR_TYPE

    effective_type = requested_type or CONCEPT_EHR_TYPE
    if not Concept.objects.filter(pk=effective_type).exists():
        ops_logger.warning(
            'Condition code projection skipped: type concept %s not loaded',
            effective_type)
        return set()

    record_row = (
        PatientRecord.objects.filter(person=person)
        .only('id', 'disease', ICD10_FIELD, SNOMED_FIELD, 'user_edited_fields')
        .first()
    )
    current = {
        'disease': getattr(record_row, 'disease', None),
        ICD10_FIELD: getattr(record_row, ICD10_FIELD, None),
        SNOMED_FIELD: getattr(record_row, SNOMED_FIELD, None),
    }
    disease = current.get('disease')
    disease_recorded = False
    if disease and not include_disease:
        source_text = str(disease).strip()
        recorded_title = bool(
            record_row is not None and RecordRevision.objects.filter(
                patient_record_id=record_row.pk, field='disease',
                new_value__iexact=source_text,
            ).exists()
        )
        recorded_occurrence = ConditionOccurrence.objects.filter(
            person=person, confidence__isnull=True, is_erroneous=False,
            condition_source_value=source_text[:50],
        ).exists()
        if not (recorded_occurrence or recorded_title):
            disease = None
        else:
            disease_recorded = recorded_title
    values = {
        'disease': disease,
        ICD10_FIELD: current.get(ICD10_FIELD),
        SNOMED_FIELD: current.get(SNOMED_FIELD),
    }
    values.update(edits)
    if fact_date is None and dates:
        present = [dates[field] for field in edits if dates.get(field)]
        fact_date = min(present) if present else None
    # A recorded disease title is grouping context, never authorship: the
    # current request's author only writes fields this save actually edited.
    write_fields = set(edits)
    if include_disease:
        write_fields.add('disease')
    try:
        unresolved = _sync_condition(
            person,
            SimpleNamespace(person=person, **values),
            fact_date or timezone.localdate(),
            type_concept_id=requested_type,
            patient_user_id=authorship.get('patient_user_id'),
            write_fields=write_fields,
            previous_values=previous_values,
            disease_recorded=disease_recorded,
        ) or []
    except Exception:
        ops_logger.warning(
            'Condition projection failed: fields=%s', sorted(edits))
        return set()
    failed = {item.field for item in unresolved}
    return set(edits) - failed
