"""An Unknown bone-imaging answer stops pinning the field (#3184).

Before the #3184 fix an explicit Unknown kept its pending marker on
``bone_imaging_result``, and a refresh keeps a pending marker whose value a
derived answer does not match. A recorded bone-imaging procedure therefore
stayed hidden behind "I don't know" on every refresh, and no backfill could
release it. Unknown now means "no evidence": for every record storing it:

* the live procedure carrying the answer's fixed source value is marked entered
  in error, as a new Unknown answer does. The old writer could save Unknown
  while leaving that row live, and releasing the marker alone would restore a
  Yes the patient withdrew. Imported procedures carry another source value and
  are untouched.
* the pending marker is dropped, and the record is marked stale
  (``derivation_version`` 0) so the documented backfill re-derives it even when
  it was refreshed after the deploy. A pending No is kept: an occurrence cannot
  say No.

There is no reverse: a restored marker would only re-hide the evidence, and the
dropped ones cannot be told apart from markers never written.
"""
import logging

from django.db import migrations

logger = logging.getLogger(__name__)

FIELD = 'bone_imaging_result'
ANSWER_KEY = 'patient-record:bone_imaging_result'
RETRACTION_REASON = 'retracted by an explicit Unknown answer (#3184)'


def release_unknown_markers(apps, schema_editor):
    alias = schema_editor.connection.alias
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    ProcedureOccurrence = apps.get_model('omop_core', 'ProcedureOccurrence')

    released = withdrawn = 0
    # Locked: the pending list is rewritten whole, so a concurrent PATCH that
    # adds another field's marker between the read and the save must wait.
    rows = (PatientRecord.objects.using(alias).select_for_update()
            .filter(**{f'{FIELD}__isnull': True}, user_edited_fields__contains=[FIELD])
            .only('pk', 'person_id', 'derivation_version', 'user_edited_fields'))
    for record in rows.iterator(chunk_size=500):
        withdrawn += ProcedureOccurrence.objects.using(alias).filter(
            person_id=record.person_id, is_erroneous=False,
            procedure_source_value=ANSWER_KEY,
        ).update(is_erroneous=True, erroneous_reason=RETRACTION_REASON)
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
        logger.info(
            '%s: released %d Unknown answer marker(s), withdrew %d answer '
            'procedure(s) (#3184)', FIELD, released, withdrawn)


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0404_affirmative_answer_retraction_3030'),
    ]

    operations = [
        migrations.RunPython(release_unknown_markers, migrations.RunPython.noop),
    ]
