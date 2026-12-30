"""Attach the molar LOINC concepts of the CRAB lab fields (#3423, #2538).

Total calcium also arrives as LOINC 2000-8, creatinine as 14682-9 and
hemoglobin as 59260-0 (all Moles/volume). Each becomes an approved additional
concept (#3008) of the field its mass/volume counterpart feeds, so derivation
reads it and the stored row keeps its own code.

Not a SourceCodeConceptMapping alias, as 0285 and 0423 seed: an alias also
rewrites the concept of incoming rows to the mass one. The FHIR sync keeps no
code beside it, so a result with no unit would then be read in mg/dL.

A mapping that is still proposed gets its concept too: routing reads it once
the mapping is approved.

On a fresh install the vocabulary loads after the migrations; there
``resolve_field_concept_mappings`` attaches them from the curation fixture.
"""
from django.db import migrations

MOLAR_CONCEPTS = {
    'serum_calcium_mg_dl': ('17861-6', '2000-8'),
    'serum_creatinine_mg_dl': ('2160-0', '14682-9'),
    'hemoglobin_g_dl': ('718-7', '59260-0'),
}


def attach_molar_concepts(apps, schema_editor):
    Mapping = apps.get_model('omop_core', 'FieldConceptMapping')
    Extra = apps.get_model('omop_core', 'FieldConceptMappingConcept')
    Concept = apps.get_model('omop_core', 'Concept')
    db = schema_editor.connection.alias
    for field, (mass_code, molar_code) in MOLAR_CONCEPTS.items():
        mapping = Mapping.objects.using(db).filter(
            field_name=field, omop_table__iexact='measurement',
            concept__vocabulary_id='LOINC', concept__concept_code=mass_code,
        ).exclude(status='rejected').first()
        concept = Concept.objects.using(db).filter(
            vocabulary_id='LOINC', concept_code=molar_code).first()
        if mapping is None or concept is None:
            continue
        # An existing row is a curator's decision, whatever its status or the
        # source spelling it is keyed by.
        if not Extra.objects.using(db).filter(mapping=mapping, concept=concept).exists():
            Extra.objects.using(db).create(
                mapping=mapping, concept=concept, status='approved')


class Migration(migrations.Migration):
    dependencies = [('omop_core', '0431_nullable_answer_help_text_after_merge')]
    operations = [
        migrations.RunPython(attach_molar_concepts, migrations.RunPython.noop),
    ]
