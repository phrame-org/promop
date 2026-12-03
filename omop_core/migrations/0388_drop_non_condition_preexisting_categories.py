"""Pre-existing conditions: drop Performance Status and Pregnancy (#2719).

Neither is a pre-existing condition, and both are captured in their own field:
performance status by ``ecog_performance_status`` / Karnofsky, and
pregnancy/breastfeeding by ``no_pregnancy_or_lactation_status`` on the Behavior
tab.

Existing answers are moved before the category rows go, so a stored code still
resolves while it is in a list: the pregnancy category writes
``no_pregnancy_or_lactation_status = False`` (the "Pregnant or lactating"
answer) when that field is empty *and* no one has deliberately cleared it, and
is then removed, as is Performance Status. Every change is written to
``RecordRevision`` with a migration actor, so it is distinguishable from a
patient's own edit.

The field choices the field-mapping editor offers are retired (never deleted),
so a stored value keeps resolving. A choice an administrator had already retired
keeps its own date; the reverse does not reactivate one, because a later
retirement may be theirs.

The reverse restores the vocabulary only. The removed list entries and the
written pregnancy answer are patient data and cannot be reconstructed.
"""
import logging

from django.db import migrations, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

REMOVED = (
    ('performanceStatus', 'Performance Status'),
    ('pregnancyOrBreastfeeding', 'Pregnancy or Breastfeeding'),
)
#: Seeded by 0186 from the display text (`next_code`); a curator's later rename
#: does not change it, which is why the retirement targets the code.
SEEDED_CHOICE_CODES = ('performance_status', 'pregnancy_or_breastfeeding')
PREGNANCY_CODE = 'pregnancyOrBreastfeeding'
PREGNANCY_FIELD = 'no_pregnancy_or_lactation_status'
BATCH_SIZE = 500
ACTOR = 'migration:0388'


def _changed(apps, code, *, alias, known_categories, counters):
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    RecordRevision = apps.get_model('omop_core', 'RecordRevision')

    last_pk = 0
    while True:
        batch = list(
            PatientRecord.objects.using(alias)
            .filter(preexisting_conditions__contains=[code], pk__gt=last_pk)
            .order_by('pk')
            .values_list('pk', flat=True)[:BATCH_SIZE]
        )
        if not batch:
            break
        last_pk = batch[-1]
        # The rows are locked and re-read: a list can change between the id
        # query and this batch, and a later edit must not be overwritten.
        with transaction.atomic(using=alias):
            records = list(
                PatientRecord.objects.using(alias)
                .select_for_update()
                .filter(pk__in=batch)
            )
            updates, revisions = [], []
            now = timezone.now()
            for record in records:
                categories = record.preexisting_conditions
                if not isinstance(categories, list) or code not in categories:
                    continue
                new_categories = [value for value in categories if value != code]
                if any(value not in known_categories for value in new_categories
                       if isinstance(value, str)):
                    counters['unknown'] += 1
                updates.append(record)
                revisions.append(RecordRevision(
                    patient_record_id=record.pk,
                    changed_by=ACTOR,
                    field='preexisting_conditions',
                    old_value=str(categories),
                    new_value=str(new_categories),
                ))
                record.preexisting_conditions = new_categories
                # A "conditions were reported" answer with nothing left to name
                # is no longer supported by the record; ask again rather than
                # keep a claim this migration just invalidated.
                if not new_categories and record.no_pre_existing_conditions is False:
                    revisions.append(RecordRevision(
                        patient_record_id=record.pk,
                        changed_by=ACTOR,
                        field='no_pre_existing_conditions',
                        old_value='False',
                        new_value=str(None),
                    ))
                    record.no_pre_existing_conditions = None
                # The category said "pregnancy or breastfeeding"; the Behaviour
                # tab asks the opposite ("Not pregnant or lactating"), so the
                # answer is False. An existing answer, and a field the patient
                # deliberately cleared, are never overwritten.
                if (code == PREGNANCY_CODE
                        and record.no_pregnancy_or_lactation_status is None
                        and PREGNANCY_FIELD not in (record.user_edited_fields or [])):
                    revisions.append(RecordRevision(
                        patient_record_id=record.pk,
                        changed_by=ACTOR,
                        field=PREGNANCY_FIELD,
                        old_value=str(None),
                        new_value='False',
                    ))
                    record.no_pregnancy_or_lactation_status = False
                    # The answer has no OMOP backing here; mark it a pending
                    # edit so a later derivation cannot replace it.
                    record.user_edited_fields = sorted(
                        set(record.user_edited_fields or []) | {PREGNANCY_FIELD})
                    counters['pregnancy'] += 1
                # `bulk_update` skips `auto_now`: stamp the change so the
                # patient list's updated-at filter sees it.
                record.updated_at = now
            if updates:
                PatientRecord.objects.using(alias).bulk_update(
                    updates,
                    ['preexisting_conditions', 'no_pregnancy_or_lactation_status',
                     'no_pre_existing_conditions', 'user_edited_fields', 'updated_at'],
                )
                RecordRevision.objects.using(alias).bulk_create(revisions)
                counters['changed'] += len(updates)
        logger.info('Removed %s from %s pre-existing condition list(s)', code, len(batch))


def forwards(apps, schema_editor):
    Category = apps.get_model('omop_core', 'PreExistingConditionCategory')
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')
    alias = schema_editor.connection.alias

    counters = {'changed': 0, 'pregnancy': 0, 'unknown': 0}
    known_categories = set(
        Category.objects.using(alias).values_list('code', flat=True))
    for code, _title in REMOVED:
        _changed(apps, code, alias=alias, known_categories=known_categories,
                 counters=counters)

    Category.objects.using(alias).filter(
        code__in=[code for code, _title in REMOVED]).delete()
    FieldChoice.objects.using(alias).filter(
        field_name='preexisting_conditions',
        context_key='',
        code__in=SEEDED_CHOICE_CODES,
        retired_at__isnull=True,
    ).update(retired_at=timezone.now())
    if counters['unknown']:
        logger.warning(
            '%s pre-existing condition list(s) keep a code this vocabulary does not '
            'carry; they need review', counters['unknown'])
    logger.info(
        'Pre-existing conditions: %s list(s) changed, %s pregnancy answer(s) written',
        counters['changed'], counters['pregnancy'],
    )


def backwards(apps, schema_editor):
    Category = apps.get_model('omop_core', 'PreExistingConditionCategory')
    alias = schema_editor.connection.alias
    for code, title in REMOVED:
        Category.objects.using(alias).get_or_create(
            code=code, defaults={'title': title})
    # The field choices are left retired: an administrator may have retired one
    # before this release, and reactivating every match would overrule them.
    logger.info('Pre-existing conditions: categories restored; choices stay retired')


class Migration(migrations.Migration):

    # The migration is a series of idempotent batches, each in its own
    # transaction: `atomic = False` keeps its row locks per batch instead of
    # holding them for the whole `migrate` (a patient PATCH or derivation would
    # otherwise wait behind it), and a failed batch can be resumed.
    atomic = False

    dependencies = [('omop_core', '0387_alter_record_revision_source_help')]

    operations = [migrations.RunPython(forwards, backwards)]
