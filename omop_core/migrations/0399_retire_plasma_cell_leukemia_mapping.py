"""Retire the plasma_cell_leukemia write mapping (#2739).

The field is now a diagnosis-derived flag: `_get_disease_data` sets it from a
recorded plasma cell leukemia condition (SNOMED 95210003), including PCL in
remission and a secondary PCL. It is no longer written as an OMOP fact, and
the seeded row was never writable anyway -- it named
``omop_table='Measurement,Observation'``, a value ``mapping_target_for``
rejects.

The row stays in the table as a rejected decision, as 0321 retires the fields
it removes: a fresh install reads the same state from
``field_curation_v1.json``, and the curation UI can show that the field was
considered and deliberately left unmapped. A row a curator has re-pointed to
another concept is a local decision and is left alone and logged; this
migration retires the stale seed, not a local clinical decision. There is no
reverse: restoring the write path would let a checkbox create a diagnosis.
"""
import logging

from django.db import migrations

logger = logging.getLogger(__name__)

FIELD = 'plasma_cell_leukemia'
# The seeded concept the field was proposed with. A row at any other concept is
# a curator's decision.
SEEDED_CONCEPT_CODE = '95210003'
NOTE = (
    'Retired in #2739: plasma_cell_leukemia is derived from a recorded plasma '
    'cell leukemia diagnosis (ConditionOccurrence, SNOMED 95210003), not '
    'written as a fact. The seeded omop_table "Measurement,Observation" was '
    'not writable.'
)


def retire(apps, schema_editor):
    Mapping = apps.get_model('omop_core', 'FieldConceptMapping')
    for mapping in Mapping.objects.using(schema_editor.connection.alias).filter(
            field_name=FIELD):
        concept_code = (
            mapping.concept.concept_code
            if mapping.concept_id and mapping.concept is not None
            else mapping.concept_code
        )
        if concept_code and concept_code != SEEDED_CONCEPT_CODE:
            logger.warning(
                'field mapping %s names %s:%s, not the seeded SNOMED %s; '
                'the #2739 retirement left it alone',
                FIELD, mapping.vocabulary_id, concept_code, SEEDED_CONCEPT_CODE,
            )
            continue
        if mapping.status == 'rejected' and mapping.omop_table == '':
            continue
        mapping.status = 'rejected'
        mapping.omop_table = ''
        mapping.notes = NOTE
        mapping.save(update_fields=['status', 'omop_table', 'notes'])


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0398_crab_reference_bounds_3101'),
    ]

    operations = [
        migrations.RunPython(retire, migrations.RunPython.noop),
    ]
