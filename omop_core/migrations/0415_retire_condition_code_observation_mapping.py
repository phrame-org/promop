"""Retire the LOINC 29308-4 mapping for disease and condition codes (#3216).

`disease`, `condition_code_icd_10` and `condition_code_snomed_ct` are
projected through the condition write path as ConditionOccurrence rows, not
Observation facts under the generic LOINC "Diagnosis" question. The seeded
rows named the wrong table and collided with each other (#5927).

Follows 0399's retirement shape: a fresh install seeds the rejected state from
``field_curation_v1.json``, while an existing instance is moved off the seeded
mapping here. A row a curator re-pointed to another concept or a writable
destination is a local decision and is left alone and logged. A curator note
is preserved; only the system-generated seed note is replaced.
"""
import logging

from django.db import migrations

logger = logging.getLogger(__name__)

FIELDS = ('disease', 'condition_code_icd_10', 'condition_code_snomed_ct')
SEEDED_CONCEPT_CODE = '29308-4'
SEEDED_DESTINATIONS = ('', 'Observation', 'observation', 'ConditionOccurrence', 'condition_occurrence')
SEED_NOTE = 'Auto-proposed from field suggestion.'
NOTES = {
    field: (
        f'Retired in #3216: {field} is written through the condition '
        'write path as a ConditionOccurrence, not as a LOINC 29308-4 '
        'Observation fact.'
    )
    for field in FIELDS
}


def retire(apps, schema_editor):
    alias = schema_editor.connection.alias
    Mapping = apps.get_model('omop_core', 'FieldConceptMapping')
    for mapping in Mapping.objects.using(alias).select_related('concept').filter(
            field_name__in=FIELDS):
        concept_code = (
            mapping.concept.concept_code
            if mapping.concept_id and mapping.concept is not None
            else mapping.concept_code
        )
        concept_vocabulary = (
            mapping.concept.vocabulary_id
            if mapping.concept_id and mapping.concept is not None
            else mapping.vocabulary_id
        )
        if not concept_code or concept_vocabulary != 'LOINC' or \
                concept_code != SEEDED_CONCEPT_CODE or \
                mapping.omop_table not in SEEDED_DESTINATIONS:
            logger.warning(
                'field mapping %s names %s:%s on %r; the #3216 retirement '
                'left it alone (the field is a condition recipe and the '
                'approved row is not read)',
                mapping.field_name, concept_vocabulary, concept_code,
                mapping.omop_table,
            )
            continue
        if mapping.status == 'rejected' and mapping.omop_table == '':
            continue
        previous = (mapping.notes or '').strip()
        mapping.status = 'rejected'
        mapping.omop_table = ''
        if previous in ('', SEED_NOTE):
            mapping.notes = NOTES[mapping.field_name]
        mapping.reviewer = None
        mapping.reviewed_at = None
        mapping.save(update_fields=[
            'status', 'omop_table', 'notes', 'reviewer', 'reviewed_at'])


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0414_conditionoccurrence_condition_role_and_more'),
    ]

    operations = [
        migrations.RunPython(retire, migrations.RunPython.noop),
    ]
