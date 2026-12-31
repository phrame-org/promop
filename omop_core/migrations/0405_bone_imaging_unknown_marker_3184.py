"""An Unknown bone-imaging answer stops pinning the field (#3184).

Before the #3184 fix an explicit Unknown kept its pending marker on
``bone_imaging_result``, and a refresh keeps a pending marker whose value a
derived answer does not match. A recorded bone-imaging procedure therefore
stayed hidden behind "I don't know" on every refresh, and no backfill could
release it. Unknown now means "no evidence": the pending marker is dropped for
every record storing it, and the record is marked stale
(``derivation_version`` 0) so the documented backfill re-derives it even when it
was refreshed after the deploy. A pending No is kept: an occurrence cannot
say No.

The procedure rows are left untouched on purpose. An old marker cannot tell a
patient's Unknown answer (which withdraws the answer's Yes) from a marker added
without an answer (an echo of an unchanged Unknown), so retracting here could
mark a valid Yes entered in error. A new Unknown answer does withdraw the
answer's own rows; this migration only stops the marker from hiding evidence.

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
            .only('pk', 'derivation_version', 'user_edited_fields'))
    for record in rows.iterator(chunk_size=500):
        record.user_edited_fields = [
            name for name in record.user_edited_fields or [] if name != FIELD]
        # The stored value stays unknown until the record is re-derived; a
        # record refreshed after the deploy would otherwise be skipped by the
        # backfill's default cohort.
        record.derivation_version = 0
        # Historical models: no save() override, no refresh signal.
        record.save(update_fields=['user_edited_fields', 'derivation_version'])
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
