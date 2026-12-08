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

This migration is the schema step: the six booleans become nullable with no
default and the other two defaults go (the same change on
``patient_record_provisional``, which is generated from this model).
``patient_record.preexisting_conditions`` also carries a default in the
database itself, ``'[]'::jsonb``, which no model change removes; it is dropped
here, or a row inserted outside the ORM would still start as an empty list.

The stored values are cleared by 0398, a migration of its own so that the
table lock these ALTERs take is released before any row is rewritten.

Reversing restores the NOT NULL columns (Django fills nulls with the old
default as it does so). The database default is not put back: the model's own
default supplies ``[]`` again.
"""
from django.db import migrations, models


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
        migrations.RunSQL(
            sql='ALTER TABLE patient_record ALTER COLUMN preexisting_conditions DROP DEFAULT',
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
