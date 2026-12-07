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
answers are not touched here. The migration saves historical models, so the
runtime approval signal does not fire and a pending edit is not projected; new
saves project normally, and a pre-existing pending answer stays on the record
until the field is saved again or an operator runs
``omop_core.project_field_to_omop`` on the approved mapping (there is no
management command for it today). The old concepts are left loaded, and facts
already stored under them are preserved.

The concepts are resolved by natural key ``(vocabulary_id, concept_code)``; on
an instance whose vocabulary is not loaded yet the row keeps the corrected text
and a NULL concept, which ``load_athena_vocabularies`` /
``manage.py resolve_field_concept_mappings`` fills in later. A row a curator has
already re-pointed to another concept, or rejected, is left alone and logged:
this migration corrects the stale seed, not a local clinical decision. A field
with no row at all gets the corrected one, since 0240 is one-shot and predates
these fixture rows on older instances. There is no reverse: restoring the wrong
concepts would only re-point the recipe at a meaning the SME rejected.
"""
import logging

from django.db import migrations

logger = logging.getLogger(__name__)

FIELD_MAPPINGS = {
    'pulmonary_function_test_result': {
        # The seeded proposal this migration corrects. A row at any other
        # concept is a local curation decision and is left alone.
        'old_vocabulary_id': 'LOINC',
        'old_concept_code': '19858-0',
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
        'provenance': 'migration 0394 (#3126)',
        'notes': (
            'Corrected per SME review (#3126, CancerBot #5927): SNOMED '
            '165016006 "Lung function testing done" replaces LOINC 19858-0 '
            '"Total lung capacity by Helium single breath". The field asks '
            'whether a pulmonary function test was done, irrespective of the '
            'result.'
        ),
    },
    'spleen_size': {
        'old_vocabulary_id': 'SNOMED',
        'old_concept_code': '16294009',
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
        'provenance': 'migration 0394 (#3126)',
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
        if (concept is None
                and Concept.objects.filter(vocabulary_id=spec['vocabulary_id']).exists()):
            # A fresh install has no vocabulary yet, which is expected. A
            # loaded vocabulary that lacks the reviewed code leaves an approved
            # but inert row until that code is loaded, and the operator should
            # see why.
            logger.warning(
                'field mapping %s: %s:%s is not in the loaded %s vocabulary; '
                'the row is approved but inert until the concept is loaded',
                field_name, spec['vocabulary_id'], spec['concept_code'],
                spec['vocabulary_id'],
            )
        mapping = FieldConceptMapping.objects.filter(field_name=field_name).first()
        if mapping is None:
            # 0240 is one-shot and these fixture rows were added after it first
            # shipped, so an older instance may simply never have seeded them.
            # Create the corrected row (nothing is overridden); a curator's
            # explicit rejection below is still honoured.
            FieldConceptMapping.objects.create(
                field_name=field_name,
                concept=concept,
                vocabulary_id=spec['vocabulary_id'],
                concept_code=spec['concept_code'],
                unit=spec['unit'],
                omop_table=spec['omop_table'],
                source_value=spec['source_value'],
                value_kind=spec['value_kind'],
                type_concept_id=spec['type_concept_id'],
                value_vocabulary=spec['value_vocabulary'],
                multiple=spec['multiple'],
                status=spec['status'],
                provenance=spec['provenance'],
                notes=spec['notes'],
            )
            continue
        if mapping.status == 'rejected':
            # A site's explicit "do not write this field" is not the stale seed.
            logger.warning(
                'field mapping %s is rejected; the #3126 correction left it alone',
                field_name,
            )
            continue
        old_pair = (spec['old_vocabulary_id'], spec['old_concept_code'])
        new_pair = (spec['vocabulary_id'], spec['concept_code'])
        text_pair = (mapping.vocabulary_id, mapping.concept_code)
        # The FK is authoritative: a curator may PATCH `concept` without the
        # text pair, and 0240 resolves a stored pair that can differ from it.
        fk_pair = (
            (mapping.concept.vocabulary_id, mapping.concept.concept_code)
            if mapping.concept_id and mapping.concept is not None else None
        )
        if text_pair not in {old_pair, new_pair}:
            # A curator replaced the seeded proposal with another concept.
            # That is a local clinical decision, not the stale seed this
            # migration corrects; surface it instead of overwriting it.
            logger.warning(
                'field mapping %s names %s:%s, which is neither the stale '
                'proposal nor the #3126 target; left unchanged',
                field_name, *text_pair,
            )
            continue
        if fk_pair is not None and fk_pair not in {old_pair, new_pair}:
            logger.warning(
                'field mapping %s points at %s:%s, which is neither the stale '
                'proposal nor the #3126 target; left unchanged',
                field_name, *fk_pair,
            )
            continue

        already_target = new_pair in {text_pair, fk_pair}
        mapping.concept = concept
        mapping.vocabulary_id = spec['vocabulary_id']
        mapping.concept_code = spec['concept_code']
        mapping.unit = spec['unit']
        mapping.omop_table = spec['omop_table']
        mapping.value_kind = spec['value_kind']
        mapping.type_concept_id = spec['type_concept_id']
        mapping.value_vocabulary = spec['value_vocabulary']
        mapping.multiple = spec['multiple']
        if already_target:
            # A row already at the corrected concept keeps the curator's source
            # key, note, status and review attribution; only the recipe shape
            # is ours. A rejection of this very concept is a decision too.
            if mapping.status != 'rejected':
                mapping.status = spec['status']
            if not mapping.notes:
                mapping.notes = spec['notes']
            if not mapping.provenance:
                mapping.provenance = spec['provenance']
        else:
            mapping.status = spec['status']
            mapping.source_value = spec['source_value']
            mapping.provenance = spec['provenance']
            mapping.notes = spec['notes']
            # The reviewer named on the old, rejected concept did not approve
            # this one; the migration supplies the recipe.
            mapping.reviewer = None
            mapping.reviewed_at = None
        mapping.save()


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
