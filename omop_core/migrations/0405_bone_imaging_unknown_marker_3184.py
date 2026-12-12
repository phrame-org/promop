"""An Unknown bone-imaging answer stops pinning the field (#3184).

Before the #3184 fix an explicit Unknown kept its pending marker on
``bone_imaging_result``, and a refresh keeps a pending marker whose value a
derived answer does not match. A recorded bone-imaging procedure therefore
stayed hidden behind "I don't know" on every refresh, and no backfill could
release it. Unknown now means "no evidence": the marker is dropped where the
stored answer is unknown, so the next derivation (or the documented backfill)
shows the procedure. A pending No is kept: an occurrence cannot say No.

There is no reverse: a restored marker would only re-hide the evidence, and the
dropped ones cannot be told apart from markers never written.
"""
import logging

from django.db import migrations

logger = logging.getLogger(__name__)

FIELD = 'bone_imaging_result'


def release_unknown_markers(apps, schema_editor):
    alias = schema_editor.connection.alias
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')

    released = 0
    # Locked: the pending list is rewritten whole, so a concurrent PATCH that
    # adds another field's marker between the read and the save must wait.
    rows = (PatientRecord.objects.using(alias).select_for_update()
            .filter(**{f'{FIELD}__isnull': True}, user_edited_fields__contains=[FIELD])
            .only('pk', 'user_edited_fields'))
    for record in rows.iterator(chunk_size=500):
        record.user_edited_fields = [
            name for name in record.user_edited_fields or [] if name != FIELD]
        # Historical models: no save() override, no refresh signal.
        record.save(update_fields=['user_edited_fields'])
        released += 1
    if released:
        logger.info('%s: released %d Unknown answer marker(s) (#3184)', FIELD, released)


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0404_affirmative_answer_retraction_3030'),
    ]

    operations = [
        migrations.RunPython(release_unknown_markers, migrations.RunPython.noop),
    ]
