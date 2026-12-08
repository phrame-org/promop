"""Stop PatientRecord defaults from standing in for an answer (JAMIO-2026-0459).

A null PatientRecord field means "unknown". Seven columns broke that rule by
defaulting to a definite value, so a patient with no data read as an answer:

    no_concomitant_medication_status   default True
    no_pregnancy_or_lactation_status   default True
    no_tobacco_use_status              default True
    pregnancy_test_result              default False
    bone_imaging_result                default False
    pulmonary_function_test_result     default False
    karnofsky_performance_score        nullable, default 100

and ``preexisting_conditions`` defaulted to ``[]``, which the active formula
``@count(preexisting_conditions) == 0`` turned into
``no_pre_existing_conditions = True`` for every patient.

The schema step makes the six booleans nullable with no default and drops the
other two defaults (the same change on ``patient_record_provisional``, which
is generated from this model). The data step then clears stored values that
are still the old default and that nothing ever wrote: a field named in
``user_edited_fields`` or with any ``RecordRevision`` row is left alone, so a
value somebody entered is kept even when it equals the old default.

Reversing restores the NOT NULL columns (Django fills nulls with the old
default as it does so). The cleared Karnofsky scores and condition lists are
not restored: nothing recorded which rows held them.
"""
import logging

from django.db import migrations, models
from django.db.models import Exists, OuterRef, Q

logger = logging.getLogger(__name__)

# Frozen here: the model no longer carries these defaults.
_OLD_BOOLEAN_DEFAULTS = {
    'no_concomitant_medication_status': True,
    'pregnancy_test_result': False,
    'bone_imaging_result': False,
    'pulmonary_function_test_result': False,
}


def clear_unrecorded_defaults(apps, schema_editor):
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    RecordRevision = apps.get_model('omop_core', 'RecordRevision')

    def never_written(field):
        """Rows where nothing recorded a write of ``field``."""
        revised = RecordRevision.objects.filter(patient_record=OuterRef('pk'), field=field)
        return (PatientRecord.objects
                .exclude(user_edited_fields__contains=[field])
                .filter(~Exists(revised)))

    cleared = {}
    for field, default in _OLD_BOOLEAN_DEFAULTS.items():
        cleared[field] = never_written(field).filter(**{field: default}).update(**{field: None})

    # Formula output (@not(pregnancy_test_result)): unknown wherever its input is.
    cleared['no_pregnancy_or_lactation_status'] = (
        never_written('no_pregnancy_or_lactation_status')
        .filter(no_pregnancy_or_lactation_status=True, pregnancy_test_result__isnull=True)
        .update(no_pregnancy_or_lactation_status=None))

    # Derivation writes the status together with tobacco_use_details, so a True
    # with no details is the default, never a derived "never smoker".
    cleared['no_tobacco_use_status'] = (
        never_written('no_tobacco_use_status')
        .filter(no_tobacco_use_status=True)
        .filter(Q(tobacco_use_details__isnull=True) | Q(tobacco_use_details=''))
        .update(no_tobacco_use_status=None))

    # Every refresh clears the score before deriving it, so only a record that
    # was never derived can still hold the default.
    cleared['karnofsky_performance_score'] = (
        never_written('karnofsky_performance_score')
        .filter(karnofsky_performance_score=100, derived_at__isnull=True)
        .update(karnofsky_performance_score=None))

    cleared['preexisting_conditions'] = (
        never_written('preexisting_conditions')
        .filter(preexisting_conditions=[])
        .update(preexisting_conditions=None))
    # Formula output (@count(preexisting_conditions) == 0): unknown for an unknown list.
    cleared['no_pre_existing_conditions'] = (
        never_written('no_pre_existing_conditions')
        .filter(no_pre_existing_conditions=True, preexisting_conditions__isnull=True)
        .update(no_pre_existing_conditions=None))

    for field, count in cleared.items():
        if count:
            logger.warning('0397: cleared the former default of %s on %d patient record(s)', field, count)


def keep_cleared_values(apps, schema_editor):
    # The cleared values were defaults nobody recorded; there is nothing to put
    # back. Reversing the schema step refills the NOT NULL columns.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("omop_core", "0394_whoop_connection"),
    ]

    operations = [
        migrations.AlterField(
            model_name="patientrecord",
            name="bone_imaging_result",
            field=models.BooleanField(blank=True, default=None, null=True),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="karnofsky_performance_score",
            field=models.IntegerField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="no_concomitant_medication_status",
            field=models.BooleanField(
                blank=True,
                default=None,
                help_text="Does the patient have concomitant medication?",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="no_pregnancy_or_lactation_status",
            field=models.BooleanField(
                blank=True,
                default=None,
                help_text="Does the patient self assess as not pregnant or lactating?",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="no_tobacco_use_status",
            field=models.BooleanField(
                blank=True,
                default=None,
                help_text="Does the patient use tobacco?",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="preexisting_conditions",
            field=models.JSONField(
                blank=True,
                default=None,
                help_text="List of pre-existing condition categories from PreExistingConditionCategory vocabulary",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="pregnancy_test_result",
            field=models.BooleanField(
                blank=True,
                default=None,
                help_text="Does the female patient of childbearing age have a negative test result for pregnancy?",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="pulmonary_function_test_result",
            field=models.BooleanField(blank=True, default=None, null=True),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="bone_imaging_result",
            field=models.BooleanField(blank=True, default=None, null=True),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="karnofsky_performance_score",
            field=models.IntegerField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="no_concomitant_medication_status",
            field=models.BooleanField(
                blank=True,
                default=None,
                help_text="Does the patient have concomitant medication?",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="no_pregnancy_or_lactation_status",
            field=models.BooleanField(
                blank=True,
                default=None,
                help_text="Does the patient self assess as not pregnant or lactating?",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="no_tobacco_use_status",
            field=models.BooleanField(
                blank=True,
                default=None,
                help_text="Does the patient use tobacco?",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="preexisting_conditions",
            field=models.JSONField(
                blank=True,
                default=None,
                help_text="List of pre-existing condition categories from PreExistingConditionCategory vocabulary",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="pregnancy_test_result",
            field=models.BooleanField(
                blank=True,
                default=None,
                help_text="Does the female patient of childbearing age have a negative test result for pregnancy?",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="pulmonary_function_test_result",
            field=models.BooleanField(blank=True, default=None, null=True),
        ),
        migrations.RunPython(clear_unrecorded_defaults, keep_cleared_values),
    ]
