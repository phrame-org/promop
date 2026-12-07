"""Correct the pulmonary function test and spleen size field mappings (#3126).

The SME review in CancerBot #5927 found that the seeded proposals did not match
their fields' clinical meaning:

* ``pulmonary_function_test_result`` asked whether a pulmonary function test
  was done, but was mapped to LOINC 19858-0 "Total lung capacity by Helium
  single breath", one specific quantitative result. It is a Yes/No answer, now
  SNOMED 165016006 "Lung function testing done", an Observation-domain
  concept. Athena records it with ``standard_concept`` NULL, which the
  projection accepts: ``FieldConceptMapping`` may point at a concept the
  vocabulary does not mark standard, and the writer stores the fact as any
  other proxy concept (the local HK-* concepts are non-standard too).
* ``spleen_size`` was mapped to SNOMED 16294009 "Splenomegaly", a disorder,
  while the field is a length in cm. It is now LOINC 32489-7 "Spleen tip
  distance below costal margin", Measurement-domain and standard. The
  concept's LOINC example unit is ``cm``, which is the mapping's unit.

Both rows become approved, as the CB PatientInfo migration writes their
answers through the write path and needs the OMOP projection. Existing patient
answers are not touched here: this migration only re-points the recipes, and
the projection of a pending edit remains the per-record job it was. The old
concepts are left loaded, and facts already stored under them are preserved.

The concepts are resolved by natural key ``(vocabulary_id, concept_code)``; on
an instance whose vocabulary is not loaded yet the row keeps the corrected text
and a NULL concept, which ``load_athena_vocabularies`` /
``manage.py resolve_field_concept_mappings`` fills in later. There is no
reverse: restoring the wrong concepts would only re-point the recipe at a
meaning the SME rejected.
"""
from django.db import migrations

FIELD_MAPPINGS = {
    'pulmonary_function_test_result': {
        'vocabulary_id': 'SNOMED',
        'concept_code': '165016006',
        'omop_table': 'Observation',
        'unit': '',
        'value_kind': 'boolean',
        'source_value': '',
        'type_concept_id': None,
        'value_vocabulary': '',
        'multiple': False,
        'status': 'approved',
        'provenance': 'curator',
        'notes': (
            'Corrected per SME review (#3126, CancerBot #5927): SNOMED '
            '165016006 "Lung function testing done" replaces LOINC 19858-0 '
            '"Total lung capacity by Helium single breath". The field asks '
            'whether a pulmonary function test was done, irrespective of the '
            'result.'
        ),
    },
    'spleen_size': {
        'vocabulary_id': 'LOINC',
        'concept_code': '32489-7',
        'omop_table': 'Measurement',
        'unit': 'cm',
        'value_kind': 'number',
        'source_value': '',
        'type_concept_id': None,
        'value_vocabulary': '',
        'multiple': False,
        'status': 'approved',
        'provenance': 'curator',
        'notes': (
            'Corrected per SME review (#3126, CancerBot #5927): LOINC 32489-7 '
            '"Spleen tip distance below costal margin" (Measurement, cm) '
            'replaces SNOMED 16294009 "Splenomegaly". The field is a length, '
            'not a disorder.'
        ),
    },
}


def correct_mappings(apps, schema_editor):
    Concept = apps.get_model('omop_core', 'Concept')
    FieldConceptMapping = apps.get_model('omop_core', 'FieldConceptMapping')

    for field_name, spec in FIELD_MAPPINGS.items():
        concept = Concept.objects.filter(
            vocabulary_id=spec['vocabulary_id'],
            concept_code=spec['concept_code'],
        ).order_by('concept_id').first()
        FieldConceptMapping.objects.update_or_create(
            field_name=field_name,
            defaults={
                'concept': concept,
                'vocabulary_id': spec['vocabulary_id'],
                'concept_code': spec['concept_code'],
                'unit': spec['unit'],
                'omop_table': spec['omop_table'],
                'source_value': spec['source_value'],
                'value_kind': spec['value_kind'],
                'type_concept_id': spec['type_concept_id'],
                'value_vocabulary': spec['value_vocabulary'],
                'multiple': spec['multiple'],
                'status': spec['status'],
                'provenance': spec['provenance'],
                'notes': spec['notes'],
                # The reviewer named on the old, rejected concept did not
                # approve this one; the migration supplies the recipe.
                'reviewer': None,
                'reviewed_at': None,
            },
        )


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0393_bone_lesion_presence_3076'),
    ]

    operations = [
        # The corrected recipe stays on rollback: the old concepts were wrong
        # for these fields, and facts already stored under them are untouched
        # either way.
        migrations.RunPython(correct_mappings, migrations.RunPython.noop),
    ]
