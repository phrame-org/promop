"""Carry pre-existing unbacked ``no_concomitant_medication_status`` answers (#3070).

Migration 0410 and derivation version 55 made the field derived, so the first
refresh after the pin bump resets any value that has no OMOP fact behind it.
Only rows that already existed when this migration ran, hold a non-null value,
and have no pending edit marker are marked in ``legacy_preserved_fields``. The
marker is not ``user_edited_fields``: the carried value is not a patient edit,
is not projected by the pending-edit backfill, and is superseded by any derived
fact, explicit clear or authored edit. Rows with an existing reviewed
``hko:concomitant-medication`` fact are excluded because derivation already
answers them.

The reverse drops the marker column; the answers themselves are untouched.
"""
from django.db import migrations, models
from django.db.models import Q


FIELD = 'no_concomitant_medication_status'
CODE = 'hko:concomitant-medication'


def mark_legacy_cohort(apps, schema_editor):
    alias = schema_editor.connection.alias
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    Concept = apps.get_model('omop_core', 'Concept')
    Observation = apps.get_model('omop_core', 'Observation')
    Measurement = apps.get_model('omop_core', 'Measurement')

    concept_ids = list(
        Concept.objects.using(alias).filter(concept_code=CODE)
        .values_list('concept_id', flat=True)
    )
    backed_person_ids = set()
    for model, concept_field, source_field in (
        (Observation, 'observation_concept_id', 'observation_source_value'),
        (Measurement, 'measurement_concept_id', 'measurement_source_value'),
    ):
        query = Q(**{source_field: CODE})
        if concept_ids:
            query |= Q(**{f'{concept_field}__in': concept_ids})
        backed_person_ids.update(
            model.objects.using(alias).filter(
                query, is_erroneous=False, confidence__isnull=True)
            .exclude(**{f'{source_field}__startswith': 'custom:'})
            .exclude(**{f'{source_field}__startswith': 'patient-record:'})
            .values_list('person_id', flat=True)
        )

    cohort_ids = []
    rows = (
        PatientRecord.objects.using(alias)
        .filter(**{f'{FIELD}__isnull': False})
        .exclude(person_id__in=backed_person_ids)
        .only('pk', 'user_edited_fields', FIELD)
        .iterator(chunk_size=500)
    )
    for record in rows:
        if FIELD in (record.user_edited_fields or []):
            continue
        cohort_ids.append(record.pk)
    if cohort_ids:
        PatientRecord.objects.using(alias).filter(pk__in=cohort_ids).update(
            legacy_preserved_fields=[FIELD],
        )


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0411_patientrecordconfidence_no_concomitant_medication_status_3070'),
    ]

    operations = [
        migrations.AddField(
            model_name='patientrecord',
            name='legacy_preserved_fields',
            field=models.JSONField(
                blank=True, default=list, null=True,
                help_text=(
                    'Server-managed: fields whose pre-derivation value is carried over '
                    'until an OMOP fact, clear or authored edit supersedes it (#3070). '
                    'Separate from user_edited_fields; never written by clients.'
                ),
            ),
        ),
        migrations.RunPython(mark_legacy_cohort, migrations.RunPython.noop),
    ]
