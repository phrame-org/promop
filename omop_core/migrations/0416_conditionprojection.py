import django.db.models.deletion
from django.db import migrations, models


def backfill_from_codings(apps, schema_editor):
    """Give existing code-owned occurrences their durable field bindings."""
    alias = schema_editor.connection.alias
    Coding = apps.get_model('omop_core', 'ConditionOccurrenceCoding')
    Projection = apps.get_model('omop_core', 'ConditionProjection')
    mappings = {
        'ICD10': 'condition_code_icd_10',
        'ICD10CM': 'condition_code_icd_10',
        'SNOMED': 'condition_code_snomed_ct',
    }
    rows = (
        Coding.objects.using(alias)
        .filter(
            condition__is_erroneous=False,
            condition__confidence__isnull=True,
        )
        .select_related('condition')
        .order_by(
            'condition__condition_start_date',
            'condition__condition_occurrence_id',
            'pk',
        )
    )
    for coding in rows.iterator():
        field_name = mappings.get(coding.source_vocabulary_id)
        if not field_name:
            continue
        condition = coding.condition
        Projection.objects.using(alias).get_or_create(
            person_id=condition.person_id,
            field_name=field_name,
            type_concept_id=condition.condition_type_concept_id,
            defaults={
                'condition_id': condition.condition_occurrence_id,
                'projected_value': coding.source_code,
                'source_vocabulary_id': coding.source_vocabulary_id,
            },
        )


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0415_retire_condition_code_observation_mapping'),
    ]

    operations = [
        migrations.CreateModel(
            name='ConditionProjection',
            fields=[
                (
                    'id',
                    models.BigAutoField(
                        auto_created=True, primary_key=True,
                        serialize=False, verbose_name='ID',
                    ),
                ),
                ('field_name', models.CharField(max_length=64)),
                ('projected_value', models.TextField(blank=True, null=True)),
                (
                    'source_vocabulary_id',
                    models.CharField(blank=True, default='', max_length=50),
                ),
                (
                    'condition',
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name='projections',
                        to='omop_core.conditionoccurrence',
                    ),
                ),
                (
                    'person',
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name='condition_projections',
                        to='omop_core.person',
                    ),
                ),
                (
                    'type_concept',
                    models.ForeignKey(
                        db_column='type_concept_id',
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name='condition_projections',
                        to='omop_core.concept',
                    ),
                ),
            ],
            options={
                'db_table': 'condition_projection',
                'constraints': [
                    models.UniqueConstraint(
                        fields=('person', 'field_name', 'type_concept'),
                        name='uq_condition_projection_person_field_type',
                    ),
                ],
                'indexes': [
                    models.Index(
                        fields=['person', 'type_concept', 'field_name'],
                        name='ix_cond_proj_person_type_field',
                    ),
                    models.Index(
                        fields=['condition'], name='ix_cond_proj_condition',
                    ),
                ],
            },
        ),
        migrations.RunPython(backfill_from_codings, migrations.RunPython.noop),
    ]
