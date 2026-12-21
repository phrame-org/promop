"""Approve the SI LOINC aliases for the calcium fields added in #6282.

Ionized calcium also arrives as LOINC 1995-0 (Moles/volume) and corrected
calcium as 29265-6; both feed the same canonical mass/volume fields as their
17863-2 / 46099-8 counterparts. They are seeded as approved aliases only while
the approved mapping still names that canonical code, and curator decisions on
the source code are never replaced. Mirrors 0285's machine-row upgrade rules.
"""
from django.db import migrations

ALIASES = {
    '1995-0': ('ionized_calcium_mg_dl', '17863-2', 3027694),
    '29265-6': ('albumin_corrected_serum_calcium_mg_dl', '46099-8', 3047107),
}


def approve_calcium_aliases(apps, schema_editor):
    Mapping = apps.get_model('omop_core', 'FieldConceptMapping')
    Source = apps.get_model('omop_core', 'SourceCodeConceptMapping')
    Concept = apps.get_model('omop_core', 'Concept')
    db = schema_editor.connection.alias
    for code, (field, canonical_code, target_id) in ALIASES.items():
        mapping = Mapping.objects.using(db).filter(field_name=field).first()
        if (mapping is None or mapping.status != 'approved'
                or mapping.vocabulary_id != 'LOINC'
                or mapping.concept_code != canonical_code
                or mapping.omop_table.lower() != 'measurement'
                or mapping.concept_id not in (None, target_id)):
            continue
        source_id = Concept.objects.using(db).filter(
            vocabulary_id='LOINC', concept_code=code,
        ).values_list('concept_id', flat=True).first()
        existing = Source.objects.using(db).filter(
            organization_id=None, source_vocabulary_id='LOINC', source_code=code,
        ).first()
        if existing is not None:
            machine_identity = (
                existing.origin_system == 'athena-direct'
                and existing.origin == 'import' and existing.source == 'Athena'
                and existing.status == 'approved' and existing.reviewer_id is None
                and existing.target_concept_id == existing.source_concept_id
            )
            untouched_gap = (
                existing.status == 'proposed' and existing.origin == 'import'
                and existing.target_concept_id is None
                and existing.reviewer_id is None
                and existing.suggested_target_concept_id is None
                and not existing.suggestion_model_version
                and not existing.suggest_strategy
                and not existing.suggested_action
                and existing.suggestion_confidence is None
            )
            if machine_identity or untouched_gap:
                updates = {
                    'source_concept_id': existing.source_concept_id or source_id,
                    'target_concept_id': target_id,
                    'destination_vocabulary_id': 'LOINC',
                    'domain_id': 'Measurement', 'omop_table': 'measurement',
                    'status': 'approved',
                    'origin_system': 'lab-extractor-alias-v1', 'source': 'HealthKey',
                }
                if existing.curator_note_at is None:
                    updates['notes'] = (
                        f'Unambiguous extractor alias for approved PatientRecord '
                        f'field {field}.'
                    )
                Source.objects.using(db).filter(pk=existing.pk).update(**updates)
            continue
        Source.objects.using(db).create(
            organization_id=None, source_vocabulary_id='LOINC', source_code=code,
            source_concept_id=source_id, target_concept_id=target_id,
            domain_id='Measurement', destination_vocabulary_id='LOINC',
            omop_table='measurement', status='approved', origin='import',
            origin_system='lab-extractor-alias-v1', source='HealthKey',
            notes=f'Unambiguous extractor alias for approved PatientRecord field {field}.',
        )


class Migration(migrations.Migration):
    dependencies = [('omop_core', '0422_calcium_field_mappings')]
    operations = [
        migrations.RunPython(approve_calcium_aliases, migrations.RunPython.noop),
    ]
