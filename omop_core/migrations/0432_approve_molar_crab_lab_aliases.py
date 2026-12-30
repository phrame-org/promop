"""Approve the molar LOINC aliases of the CRAB lab fields (#3423, #2538).

Total calcium also arrives as LOINC 2000-8, creatinine as 14682-9 and
hemoglobin as 59260-0 (all Moles/volume). Each feeds the same canonical mass
field as its mass/volume counterpart. They are seeded as approved aliases only
while the approved mapping still names that canonical code, and curator
decisions on the source code are never replaced.

Follows 0423, with one more row it may take over: the HT-FHIR crossmap import
files 2000-8 and 14682-9 as unreviewed proposals that point at the code's own
concept. Nobody decided those, and left alone they would keep the code out of
the field.
"""
from django.db import migrations

ALIASES = {
    '2000-8': ('serum_calcium_mg_dl', '17861-6', 3006906),
    '14682-9': ('serum_creatinine_mg_dl', '2160-0', 3016723),
    '59260-0': ('hemoglobin_g_dl', '718-7', 3000963),
}


def _may_take_over(row, own_concept_id):
    """Whether *row* is a machine's own entry that no curator has touched."""
    if row.origin != 'import' or row.reviewer_id is not None:
        return False
    if row.status == 'approved':
        return (row.origin_system == 'athena-direct' and row.source == 'Athena'
                and row.target_concept_id == row.source_concept_id)
    if (row.status != 'proposed' or row.suggested_target_concept_id is not None
            or row.suggestion_model_version or row.suggest_strategy
            or row.suggested_action or row.suggestion_confidence is not None):
        return False
    if row.target_concept_id is None:
        return True
    return row.origin_system == 'HT-FHIR' and row.target_concept_id == own_concept_id


def approve_molar_aliases(apps, schema_editor):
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
        note = (f'Unambiguous extractor alias for approved PatientRecord '
                f'field {field}.')
        existing = Source.objects.using(db).filter(
            organization_id=None, source_vocabulary_id='LOINC', source_code=code,
        ).first()
        if existing is None:
            Source.objects.using(db).create(
                organization_id=None, source_vocabulary_id='LOINC', source_code=code,
                source_concept_id=source_id, target_concept_id=target_id,
                domain_id='Measurement', destination_vocabulary_id='LOINC',
                omop_table='measurement', status='approved', origin='import',
                origin_system='lab-extractor-alias-v1', source='HealthKey',
                notes=note,
            )
            continue
        if not _may_take_over(existing, source_id):
            continue
        updates = {
            'source_concept_id': existing.source_concept_id or source_id,
            'target_concept_id': target_id,
            'destination_vocabulary_id': 'LOINC',
            'domain_id': 'Measurement', 'omop_table': 'measurement',
            'status': 'approved',
            'origin_system': 'lab-extractor-alias-v1', 'source': 'HealthKey',
        }
        if existing.curator_note_at is None:
            updates['notes'] = note
        Source.objects.using(db).filter(pk=existing.pk).update(**updates)


class Migration(migrations.Migration):
    dependencies = [('omop_core', '0431_nullable_answer_help_text_after_merge')]
    operations = [
        migrations.RunPython(approve_molar_aliases, migrations.RunPython.noop),
    ]
