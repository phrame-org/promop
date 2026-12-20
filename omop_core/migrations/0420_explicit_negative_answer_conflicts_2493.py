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
    confirmations = (
        ExplicitNegativeAnswer.objects.filter(answer=True)
        .values_list('person_id', 'field')
        .order_by('person_id', 'field')
    )
    now = timezone.now()
    for person_id, field in confirmations.iterator():
        if field not in ('no_active_infection_status', 'no_other_active_malignancies'):
            continue
        record = (
            PatientRecord.objects.filter(person_id=person_id)
            .only('pk', 'active_infection_status', 'active_malignancies',
                  'no_active_infection_status', 'no_other_active_malignancies')
            .first()
        )
        if record is None:
            continue
        if field == 'no_active_infection_status':
            if record.active_infection_status is not True:
                continue
            if record.no_active_infection_status is None:
                continue
            PatientRecord.objects.filter(pk=record.pk).update(
                no_active_infection_status=None, updated_at=now,
            )
        else:
            if len(record.active_malignancies or []) <= 1:
                continue
            if record.no_other_active_malignancies is None:
                continue
            PatientRecord.objects.filter(pk=record.pk).update(
                no_other_active_malignancies=None, updated_at=now,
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
