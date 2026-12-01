"""Additional concepts of a field mapping (#3008).

A ``FieldConceptMapping`` names the one concept an edit of its field is written
under. Sources often code the same fact under another concept (a LOINC and a
SNOMED for one finding), so a curator may attach more: an **approved** one is
read by derivation as the primary is (``omop_projection.curated_values_from_snapshot``)
and the latest fact across them is the field's value. Edits are never written
under an additional concept.

The routes are in ``patient_portal.api.views``; the rules are here.
"""
from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from omop_core.models import Concept, FieldConceptMapping, FieldConceptMappingConcept


class AdditionalConceptError(ValueError):
    """A refusal with a message safe to show the curator."""

    def __init__(self, message: str, code: str = 'invalid'):
        super().__init__(message)
        self.message = message
        self.code = code


def serialize(extra: FieldConceptMappingConcept) -> dict:
    concept = extra.concept
    return {
        'id': extra.pk,
        'concept_id': extra.concept_id,
        'concept_name': concept.concept_name,
        'vocabulary_id': concept.vocabulary_id,
        'concept_code': concept.concept_code,
        'source_value': extra.source_value or concept.concept_code,
        'status': extra.status,
        'reviewed_at': extra.reviewed_at,
    }


def listing(mapping: FieldConceptMapping) -> list[dict]:
    return [serialize(e) for e in mapping.additional_concepts.select_related('concept')]


def _key_taken(mapping, concept, source_value: str):
    """A fact is keyed by (table, source value); two approved fields cannot share a key."""
    table = mapping.omop_table
    if not table:
        return None
    key = source_value or concept.concept_code
    clash = FieldConceptMapping.objects.filter(
        status='approved', omop_table=table,
    ).exclude(pk=mapping.pk).exclude(source_value='').filter(source_value=key).first()
    if clash is not None:
        return clash.field_name
    other = FieldConceptMappingConcept.objects.filter(
        status='approved', mapping__omop_table=table, concept=concept,
    ).exclude(mapping=mapping).select_related('mapping').first()
    if other is not None and (other.source_value or concept.concept_code) == key:
        return other.mapping.field_name
    return None


def add(mapping: FieldConceptMapping, *, concept_id=None, vocabulary_id: str = '',
        concept_code: str = '', source_value: str = '', approve: bool = False,
        user=None) -> FieldConceptMappingConcept:
    """Attach a concept to ``mapping``; proposed unless ``approve`` (an approver's call)."""
    if concept_id is not None:
        concept = Concept.objects.filter(pk=concept_id).first()
    elif vocabulary_id and concept_code:
        concept = Concept.objects.filter(
            vocabulary_id=vocabulary_id, concept_code=concept_code).first()
    else:
        raise AdditionalConceptError('Name the concept by concept_id, or by vocabulary_id and concept_code.')
    if concept is None:
        raise AdditionalConceptError('No such concept.', 'unknown_concept')
    if concept.pk == mapping.concept_id and not source_value:
        raise AdditionalConceptError('That is already this field\'s concept.', 'primary')
    source_value = (source_value or '').strip()[:100]
    if mapping.status == 'rejected':
        raise AdditionalConceptError('The field mapping is rejected.', 'rejected')
    taken = _key_taken(mapping, concept, source_value) if approve else None
    if taken:
        raise AdditionalConceptError(
            f"That concept and source value already feed the field '{taken}'.", 'key_in_use')
    with transaction.atomic():
        extra, created = FieldConceptMappingConcept.objects.get_or_create(
            mapping=mapping, concept=concept, source_value=source_value,
            defaults={'status': 'approved' if approve else 'proposed',
                      'reviewer': user if approve else None,
                      'reviewed_at': timezone.now() if approve else None},
        )
        if not created:
            raise AdditionalConceptError('That concept is already attached.', 'duplicate')
    return extra


def set_status(extra: FieldConceptMappingConcept, status: str, user=None) -> FieldConceptMappingConcept:
    if status not in ('proposed', 'approved', 'rejected'):
        raise AdditionalConceptError('Status must be proposed, approved or rejected.')
    if status == 'approved':
        taken = _key_taken(extra.mapping, extra.concept, extra.source_value)
        if taken:
            raise AdditionalConceptError(
                f"That concept and source value already feed the field '{taken}'.", 'key_in_use')
    extra.status = status
    extra.reviewer = user if status != 'proposed' else None
    extra.reviewed_at = timezone.now() if status != 'proposed' else None
    extra.save(update_fields=['status', 'reviewer', 'reviewed_at', 'updated_at'])
    return extra
