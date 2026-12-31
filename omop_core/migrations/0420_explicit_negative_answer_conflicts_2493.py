"""Leave conflicted explicit negative answers unknown in stored PatientRecords.

An `ExplicitNegativeAnswer` attestation whose recorded source fact contradicts
it previously kept its derived negative column True, beside the contradicting
active-infection / second-malignancy fact (#2493). The attestation row and the
source fact are both kept for audit; only the derived negative column is set
to NULL (unknown), so a stale negative cannot confirm eligibility until the
conflict is reconciled.

The derivation has the same rule from `DERIVATION_VERSION` 69 onward, and a
later refresh restores True if the source fact is corrected or withdraws the
answer if the attestation is removed. No attestation or clinical source fact is
changed here. Reverse is a no-op: the previous True values were the conflict
and cannot be reconstructed without re-introducing it.
"""
from django.db import migrations
from django.utils import timezone


def clear_conflicted_negative_answers(apps, schema_editor):
    ExplicitNegativeAnswer = apps.get_model('omop_core', 'ExplicitNegativeAnswer')
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    person_ids = list(
        ExplicitNegativeAnswer.objects.filter(answer=True)
        .values_list('person_id', flat=True)
        .distinct()
        .order_by('person_id')
    )
    if not person_ids:
        return
    # Lock the records first (the same order the answer endpoints take), then
    # re-read both assertions under the lock so a concurrent withdrawal or
    # source correction cannot be overwritten with NULL.
    records = list(
        PatientRecord.objects.select_for_update()
        .filter(person_id__in=person_ids)
        .order_by('pk')
        .only('pk', 'person_id', 'active_infection_status', 'active_malignancies',
              'no_active_infection_status', 'no_other_active_malignancies')
    )
    if not records:
        return
    confirmations = list(
        ExplicitNegativeAnswer.objects.select_for_update()
        .filter(answer=True, person_id__in=[record.person_id for record in records])
        .values_list('person_id', 'field')
    )
    infection_people = {
        person_id for person_id, field in confirmations
        if field == 'no_active_infection_status'
    }
    malignancy_people = {
        person_id for person_id, field in confirmations
        if field == 'no_other_active_malignancies'
    }
    now = timezone.now()
    updated = []
    for record in records:
        changed = False
        if (record.person_id in infection_people
                and record.active_infection_status is True
                and record.no_active_infection_status is not None):
            record.no_active_infection_status = None
            changed = True
        malignancies = record.active_malignancies
        if (record.person_id in malignancy_people
                and malignancies is not None
                and (not isinstance(malignancies, (list, tuple))
                     or len(malignancies) > 1)
                and record.no_other_active_malignancies is not None):
            record.no_other_active_malignancies = None
            changed = True
        if changed:
            record.updated_at = now
            updated.append(record)
    if updated:
        PatientRecord.objects.bulk_update(
            updated,
            ['no_active_infection_status', 'no_other_active_malignancies', 'updated_at'],
            batch_size=500,
        )


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0419_race_other_detail_3327'),
    ]

    operations = [
        migrations.RunPython(
            clear_conflicted_negative_answers,
            migrations.RunPython.noop,
        ),
    ]
