"""Pregnancy and breastfeeding attributes for #3065.

The record now holds two independent self-assessments:

* ``pregnancy_status`` -- LOINC 82810-3 "Pregnancy status";
* ``breastfeeding_status`` -- LOINC 63895-7 "Breastfeeding status".

Their answers are LOINC "Meas Value" concepts written as the observation's
``value_as_concept_id``. The stable code is the LOINC answer code; the concept
id is what the loaded vocabulary resolves it to:

| Answer                      | OMOP concept | LOINC code |
| --------------------------- | ------------ | ---------- |
| Not pregnant                | 42530854     | LA26683-5  |
| Pregnant                    | 45881770     | LA15173-0  |
| Unknown                     | 45877986     | LA4489-6   |
| Currently breastfeeding     | 36309502     | LA29252-6  |
| Not currently breastfeeding | 36308795     | LA29253-4  |

``pregnancy_test_result`` (the "Negative Pregnancy Test Result" boolean) moves
from LOINC 2106-3, which collided with the free-text result, to SNOMED
250425007 / OMOP 4094448 "Pregnancy test negative" (Observation). The free-text
"Pregnancy Test Result" (``pregnancy_test_result_value``) stops being a
configurable attribute: its write mapping is retired. Its column, its LOINC
2106-3 derivation and every stored fact stay -- nothing clinical is deleted.

The seed is additive and only re-points rows that still carry the shipped seed
identity and shape. A curator's re-point, label, unit or answer decision is
local review state and is left alone and logged; the old LOINC 2106-3 seed shape
itself is superseded even when a curator had approved it, because that approval
is the collision this ticket removes. The inactive formula row and the combined
answer stay as they are: ``no_pregnancy_or_lactation_status`` is computed from
the two answers from this release on, and its old stored value is kept for
records whose new answers are still empty.

A pending ``user_edited_fields`` marker on the combined answer is dropped: the
field is computed now, and a pin would keep the old answer over the two new
facts for ever. The value itself is kept.

Deploy runs migrations but no backfill. Existing records pick up facts already
stored under 82810-3 / 63895-7 and recompute the combined answer only through a
derivation pass, so run ``manage.py backfill_patient_records`` after deploying;
nothing rewrites an OMOP fact.
"""
import logging

from django.db import migrations

logger = logging.getLogger(__name__)

COMBINED_FIELD = 'no_pregnancy_or_lactation_status'
TEST_RESULT_FIELD = 'pregnancy_test_result'
TEST_RESULT_VALUE_FIELD = 'pregnancy_test_result_value'

SEED_NOTE = 'Auto-proposed from field suggestion.'

#: field -> (stable choice code, display, sort order, LOINC answer code)
FIELD_CHOICES = {
    'pregnancy_status': (
        ('not_pregnant', 'Not pregnant', 0, 'LA26683-5'),
        ('pregnant', 'Pregnant', 1, 'LA15173-0'),
        ('unknown', 'Unknown', 2, 'LA4489-6'),
    ),
    'breastfeeding_status': (
        ('currently_breastfeeding', 'Currently breastfeeding', 0, 'LA29252-6'),
        ('not_currently_breastfeeding', 'Not currently breastfeeding', 1, 'LA29253-4'),
    ),
}

#: field -> (question vocabulary, question code, note)
FIELDS = {
    'pregnancy_status': (
        'LOINC', '82810-3',
        '#3065: LOINC 82810-3 "Pregnancy status" (Observation). The answer is '
        "the observation's value_as_concept_id.",
    ),
    'breastfeeding_status': (
        'LOINC', '63895-7',
        '#3065: LOINC 63895-7 "Breastfeeding status" (Observation). The answer '
        "is the observation's value_as_concept_id.",
    ),
}

#: The shipped seed identities a re-point may safely replace.
TEST_RESULT_SEED = ('LOINC', '2106-3')
TEST_RESULT_VALUE_SEED = ('LOINC', '2106-3')
TEST_RESULT_NOTE = (
    '#3065: SNOMED 250425007 / OMOP 4094448 "Pregnancy test negative" '
    '(Observation). The concept is not restricted to a specimen, so it covers '
    'serum and urine tests.'
)
TEST_RESULT_VALUE_NOTE = (
    'Retired in #3065: the free-text "Pregnancy Test Result" is no longer a '
    'configurable attribute. The column and its LOINC 2106-3 facts stay; only '
    'the editable mapping is withdrawn.'
)


def _concept(apps, vocabulary_id, concept_code):
    Concept = apps.get_model('omop_core', 'Concept')
    return Concept.objects.filter(
        vocabulary_id=vocabulary_id, concept_code=concept_code,
    ).first()


def _seed_choices(apps, schema_editor):
    alias = schema_editor.connection.alias
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')
    FieldChoiceCode = apps.get_model('omop_core', 'FieldChoiceCode')

    for field_name, answers in sorted(FIELD_CHOICES.items()):
        for code, display, order, concept_code in answers:
            choice, _ = FieldChoice.objects.using(alias).get_or_create(
                field_name=field_name, context_key='', code=code,
                defaults={'display': display, 'sort_order': order},
            )
            # A stable stored value survives a later label rename; the
            # combined answer compares what a save stored.
            if not choice.value:
                choice.value = display
                choice.save(update_fields=['value'])
            # A curator may have relabelled the answer; the stable code is the
            # identity, and the concept behind it is this attribute's answer.
            if not FieldChoiceCode.objects.using(alias).filter(
                    choice=choice, vocabulary_id='LOINC', code=concept_code).exists():
                FieldChoiceCode.objects.using(alias).create(
                    choice=choice, vocabulary_id='LOINC', code=concept_code,
                    display=choice.display, is_primary=True,
                )


def _seed_mappings(apps, schema_editor):
    alias = schema_editor.connection.alias
    Mapping = apps.get_model('omop_core', 'FieldConceptMapping')

    for field_name, (vocabulary_id, concept_code, note) in sorted(FIELDS.items()):
        if Mapping.objects.using(alias).filter(field_name=field_name).exists():
            continue
        concept = _concept(apps, vocabulary_id, concept_code)
        Mapping.objects.using(alias).create(
            field_name=field_name,
            vocabulary_id=vocabulary_id,
            concept_code=concept_code,
            concept=concept,
            omop_table='Observation',
            source_value='',
            value_kind='concept',
            multiple=False,
            status='approved',
            provenance='system_generated',
            notes=note,
        )


def _repoint_test_result(apps, schema_editor):
    alias = schema_editor.connection.alias
    Mapping = apps.get_model('omop_core', 'FieldConceptMapping')

    for mapping in Mapping.objects.using(alias).filter(field_name=TEST_RESULT_FIELD):
        if (mapping.vocabulary_id, mapping.concept_code) == ('SNOMED', '250425007'):
            continue
        if (mapping.vocabulary_id, mapping.concept_code) != TEST_RESULT_SEED:
            logger.warning(
                'field mapping %s names %s:%s; the #3065 re-point left it alone',
                TEST_RESULT_FIELD, mapping.vocabulary_id, mapping.concept_code,
            )
            continue
        if (mapping.status == 'rejected'
                or mapping.omop_table not in ('', 'Observation')
                or mapping.source_value not in ('', '2106-3')
                or mapping.value_kind not in ('', 'boolean')):
            logger.warning(
                'field mapping %s carries curator state (status=%r, '
                'omop_table=%r, source_value=%r, value_kind=%r); the #3065 '
                're-point left it alone',
                TEST_RESULT_FIELD, mapping.status, mapping.omop_table,
                mapping.source_value, mapping.value_kind,
            )
            continue
        if mapping.provenance not in ('', 'system_generated'):
            logger.info(
                'field mapping %s was approved by %r at the old LOINC 2106-3 '
                'concept; #3065 re-points the seed-shaped row to SNOMED '
                '250425007', TEST_RESULT_FIELD, mapping.provenance,
            )
        previous_note = (mapping.notes or '').strip()
        mapping.vocabulary_id = 'SNOMED'
        mapping.concept_code = '250425007'
        mapping.concept = _concept(apps, 'SNOMED', '250425007')
        mapping.omop_table = 'Observation'
        mapping.value_kind = ''
        mapping.status = 'approved'
        if previous_note in ('', SEED_NOTE):
            mapping.notes = TEST_RESULT_NOTE
        mapping.reviewer = None
        mapping.reviewed_at = None
        mapping.save(update_fields=[
            'vocabulary_id', 'concept_code', 'concept', 'omop_table',
            'value_kind', 'status', 'notes', 'reviewer', 'reviewed_at',
        ])


def _retire_test_result_value(apps, schema_editor):
    alias = schema_editor.connection.alias
    Mapping = apps.get_model('omop_core', 'FieldConceptMapping')

    for mapping in Mapping.objects.using(alias).filter(field_name=TEST_RESULT_VALUE_FIELD):
        if (mapping.vocabulary_id, mapping.concept_code) != TEST_RESULT_VALUE_SEED:
            logger.warning(
                'field mapping %s names %s:%s; the #3065 retirement left it alone',
                TEST_RESULT_VALUE_FIELD, mapping.vocabulary_id, mapping.concept_code,
            )
            continue
        if mapping.status == 'rejected' and not mapping.omop_table:
            # Already retired by the fixture on a fresh install, or by an
            # earlier run; nothing to do and nothing to warn about.
            continue
        if (mapping.status == 'rejected'
                or mapping.omop_table not in ('', 'observation')
                or mapping.source_value not in ('', '2106-3')
                or mapping.value_kind not in ('', 'string')):
            logger.warning(
                'field mapping %s carries curator state (status=%r, '
                'omop_table=%r, source_value=%r, value_kind=%r); the #3065 '
                'retirement left it alone',
                TEST_RESULT_VALUE_FIELD, mapping.status, mapping.omop_table,
                mapping.source_value, mapping.value_kind,
            )
            continue
        mapping.status = 'rejected'
        mapping.omop_table = ''
        if (mapping.notes or '').strip() in ('', SEED_NOTE):
            mapping.notes = TEST_RESULT_VALUE_NOTE
        mapping.reviewer = None
        mapping.reviewed_at = None
        mapping.save(update_fields=[
            'status', 'omop_table', 'notes', 'reviewer', 'reviewed_at',
        ])


def _unpin_combined(apps, schema_editor):
    """The combined answer is computed; a pending marker would pin the old one."""
    alias = schema_editor.connection.alias
    Record = apps.get_model('omop_core', 'PatientRecord')
    unpinned = 0
    for record in (
        Record.objects.using(alias)
        .only('id', 'user_edited_fields')
        .iterator(chunk_size=500)
    ):
        pending = list(record.user_edited_fields or ())
        if COMBINED_FIELD not in pending:
            continue
        Record.objects.using(alias).filter(pk=record.pk).update(
            user_edited_fields=[name for name in pending if name != COMBINED_FIELD],
        )
        unpinned += 1
    if unpinned:
        logger.info(
            '%d pinned %s answer(s) unpinned; the answer is computed from '
            'pregnancy_status and breastfeeding_status from #3065 on.',
            unpinned, COMBINED_FIELD,
        )


def seed(apps, schema_editor):
    _seed_choices(apps, schema_editor)
    _seed_mappings(apps, schema_editor)
    _repoint_test_result(apps, schema_editor)
    _retire_test_result_value(apps, schema_editor)
    _unpin_combined(apps, schema_editor)

    Record = apps.get_model('omop_core', 'PatientRecord')
    stale = Record.objects.using(schema_editor.connection.alias).filter(
        derivation_version__lt=47,
    ).count()
    if stale:
        logger.warning(
            '%d PatientRecord row(s) predate derivation 47; run '
            '`manage.py backfill_patient_records` after deploying so the two '
            'answers and the computed combined value are re-derived (#3065).',
            stale,
        )


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0400_patientrecord_breastfeeding_status_and_more'),
    ]

    operations = [
        # Reversing would restore a retired attribute and an ambiguous
        # concept. The answer decisions are review state and stay; a rollback
        # needs a curator, not a migration.
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
