"""Seed approved LOINC mappings for the calcium fields added in #6282.

The fields are new, so no curator has pointed them elsewhere yet. Each row is
created only when the field has no mapping, and an existing row is left alone;
replaying the migration is therefore a no-op.
"""
from django.db import migrations

MAPPINGS = {
    'ionized_calcium_mg_dl': ('17863-2', 'mg/dL'),
    'albumin_corrected_serum_calcium_mg_dl': ('46099-8', 'mg/dL'),
}


def seed_mappings(apps, schema_editor):
    Mapping = apps.get_model('omop_core', 'FieldConceptMapping')
    Concept = apps.get_model('omop_core', 'Concept')
    db = schema_editor.connection.alias
    for field, (code, unit) in MAPPINGS.items():
        if Mapping.objects.using(db).filter(field_name=field).exists():
            continue
        concept = Concept.objects.using(db).filter(
            vocabulary_id='LOINC', concept_code=code,
        ).first()
        Mapping.objects.using(db).create(
            field_name=field,
            concept=concept,
            vocabulary_id='LOINC',
            concept_code=code,
            unit=unit,
            omop_table='measurement',
            source_value=code,
            value_kind='number',
            status='approved',
            provenance='lab-extractor-table-v1',
            notes='Approved lab extractor mapping for #6282.',
        )


class Migration(migrations.Migration):

    dependencies = [('omop_core', '0421_calcium_fields')]

    operations = [
        migrations.RunPython(seed_mappings, migrations.RunPython.noop),
    ]
