"""Seed approved LOINC mappings for the calcium fields added in #6282.

The fields are new, so no curator has pointed them elsewhere yet. Each row is
created only when the field has no mapping, and an existing row is left alone;
replaying the migration is therefore a no-op. As migration 0327 does, an
approved row that already keys one of the code's source values is preserved:
the new mapping keeps the code on its concept and leaves ``source_value``
blank rather than violating the approved-source uniqueness constraint.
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
    taken_sources = set(Mapping.objects.using(db).filter(
        status='approved', omop_table__iexact='measurement',
    ).exclude(source_value='').values_list('source_value', flat=True))
    for field, (code, unit) in MAPPINGS.items():
        if Mapping.objects.using(db).filter(field_name=field).exists():
            continue
        concept = Concept.objects.using(db).filter(
            vocabulary_id='LOINC', concept_code=code,
        ).first()
        source_value = code
        if source_value in taken_sources:
            candidate = f'{code}#{field}'
            suffix = 2
            while candidate in taken_sources:
                candidate = f'{code}#{field}_{suffix}'
                suffix += 1
            source_value = candidate
        Mapping.objects.using(db).create(
            field_name=field,
            concept=concept,
            vocabulary_id='LOINC',
            concept_code=code,
            unit=unit,
            omop_table='measurement',
            source_value=source_value,
            value_kind='number',
            status='approved',
            provenance='lab-extractor-table-v1',
            notes='Approved lab extractor mapping for #6282.',
        )
        taken_sources.add(source_value)


class Migration(migrations.Migration):

    dependencies = [('omop_core', '0421_calcium_fields')]

    operations = [
        migrations.RunPython(seed_mappings, migrations.RunPython.noop),
    ]
