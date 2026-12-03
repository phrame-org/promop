"""Pre-existing conditions: drop Performance Status and Pregnancy (#2719).

Neither is a pre-existing condition, and both are captured in their own field:
performance status by ``ecog_performance_status`` / Karnofsky, and
pregnancy/breastfeeding by ``no_pregnancy_or_lactation_status`` on the Behavior
tab.

Existing answers are moved before the category rows go, so a stored code still
resolves while it is in a list: the pregnancy category writes
``no_pregnancy_or_lactation_status = False`` (the "Pregnant or lactating"
answer) when that field is empty, and is then removed, as is Performance
Status. The field choices the field-mapping editor offers are retired rather
than deleted, so a stored value keeps resolving.

The reverse restores the vocabulary only. The removed list entries and the
written pregnancy answer are patient data and cannot be reconstructed.
"""
import logging
from itertools import batched

from django.db import migrations
from django.utils import timezone

logger = logging.getLogger(__name__)

REMOVED = (
    ('performanceStatus', 'Performance Status'),
    ('pregnancyOrBreastfeeding', 'Pregnancy or Breastfeeding'),
)
PREGNANCY_CODE = 'pregnancyOrBreastfeeding'
BATCH_SIZE = 500


def _records_with(PatientRecord, code):
    """Ids of records whose category list holds ``code`` (one query per batch)."""
    return PatientRecord.objects.filter(
        preexisting_conditions__contains=[code],
    ).values_list('pk', flat=True)


def forwards(apps, schema_editor):
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    Category = apps.get_model('omop_core', 'PreExistingConditionCategory')
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')

    changed = 0
    pregnancy_answers = 0
    for code, _title in REMOVED:
        ids = list(_records_with(PatientRecord, code))
        for batch in batched(ids, BATCH_SIZE):
            for record in PatientRecord.objects.filter(pk__in=batch):
                categories = [
                    value for value in (record.preexisting_conditions or [])
                    if value != code
                ]
                update_fields = ['preexisting_conditions']
                record.preexisting_conditions = categories
                # The category said "pregnancy or breastfeeding"; the Behaviour
                # tab asks the opposite ("Not pregnant or lactating"), so the
                # answer is False. An existing answer is never overwritten.
                if (code == PREGNANCY_CODE
                        and record.no_pregnancy_or_lactation_status is None):
                    record.no_pregnancy_or_lactation_status = False
                    update_fields.append('no_pregnancy_or_lactation_status')
                    pregnancy_answers += 1
                record.save(update_fields=update_fields)
                changed += 1
        logger.info('Removed %s from %s pre-existing condition list(s)', code, len(ids))

    Category.objects.filter(code__in=[code for code, _title in REMOVED]).delete()
    FieldChoice.objects.filter(
        field_name='preexisting_conditions',
        display__in=[title for _code, title in REMOVED],
    ).update(retired_at=timezone.now())
    logger.info(
        'Pre-existing conditions: %s list(s) changed, %s pregnancy answer(s) written',
        changed, pregnancy_answers,
    )


def backwards(apps, schema_editor):
    Category = apps.get_model('omop_core', 'PreExistingConditionCategory')
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')
    for code, title in REMOVED:
        Category.objects.get_or_create(code=code, defaults={'title': title})
    FieldChoice.objects.filter(
        field_name='preexisting_conditions',
        display__in=[title for _code, title in REMOVED],
    ).update(retired_at=None)


class Migration(migrations.Migration):

    dependencies = [('omop_core', '0387_alter_record_revision_source_help')]

    operations = [migrations.RunPython(forwards, backwards)]
