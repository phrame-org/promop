"""Keep bone-lesion presence after the count move (#3076).

0391 turns ``bone_lesions`` into a count bucket. The presence answer it used to
hold is still CRAB evidence: a fully assessed, negative work-up must answer
"not met", not "unknown". This migration adds the derived
``bone_lesion_presence`` column, copies the meaning of the answers still on the
record into it, and only then clears the answers that are not counts.

Order matters: 0391 normalises the recognised count spellings first, so this
migration sees canonical buckets. A presence answer becomes the boolean, and
``bone_lesions`` keeps only ``1`` / ``2`` / ``more than 2``. Anything else
(``Unknown``, free text) leaves presence unset and clears the count field, as
before.

Neither reverse restores data: the schema reverse drops the column, and the
data reverse is a no-op. The mapping and concepts stay on rollback.

An instance that already ran the **original** 0391 (the version that cleared
the answers instead of normalising them) lost them before this migration can
read them; recovering those needs RecordRevision or OMOP history, so this
migration does not invent a value. No deploy environment runs `cb-v2`
(staging deploys `dev`, production `main`), so the amended 0391 is the one
CancerBot applies.
"""
from django.db import migrations, models

COUNTS = frozenset({'1', '2', 'more than 2'})
PRESENCE_POSITIVE = frozenset({'present', 'yes', 'true'})
PRESENCE_NEGATIVE = frozenset({'absent', 'no', 'false', '0', 'none', 'negative'})


def backfill_presence(apps, schema_editor):
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    for record in PatientRecord.objects.exclude(
            bone_lesions__isnull=True).exclude(bone_lesions='').iterator():
        text = str(record.bone_lesions).strip().casefold()
        update = {}
        if text in COUNTS:
            # A count is itself evidence that a lesion is present.
            update['bone_lesion_presence'] = True
        elif text in PRESENCE_POSITIVE:
            update['bone_lesion_presence'] = True
            update['bone_lesions'] = None
        elif text in PRESENCE_NEGATIVE:
            update['bone_lesion_presence'] = False
            update['bone_lesions'] = None
        else:
            update['bone_lesions'] = None
        edited = set(record.user_edited_fields or ())
        if 'bone_lesions' in edited and 'bone_lesions' in update:
            if 'bone_lesion_presence' in update:
                # The answer moved to the presence column: move its pending
                # marker with it, or the next refresh clears the derived value
                # and puts an empty count back, losing a record-first edit.
                edited.discard('bone_lesions')
                edited.add('bone_lesion_presence')
            # Otherwise the patient's answer was Unknown or a clear: keeping
            # the count marker keeps that pending clear against an older fact.
            update['user_edited_fields'] = sorted(edited)
        if update:
            PatientRecord.objects.filter(pk=record.pk).update(**update)



class Migration(migrations.Migration):

    dependencies = [
        ("omop_core", "0392_propose_breast_tumor_mappings"),
    ]

    operations = [
        migrations.AddField(
            model_name="patientrecord",
            name="bone_lesion_presence",
            field=models.BooleanField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="patientrecordconfidence",
            name="bone_lesion_presence",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="patientrecordprovisional",
            name="bone_lesion_presence",
            field=models.BooleanField(blank=True, null=True),
        ),
        migrations.RunPython(backfill_presence, migrations.RunPython.noop),
    ]
