"""Retire the plasma_cell_leukemia write mapping (#2739).

The field is now a diagnosis-derived flag: `_get_disease_data` sets it from a
recorded plasma cell leukemia condition (SNOMED 95210003), including PCL in
remission and a secondary PCL. It is no longer written as an OMOP fact, and
the seeded row was never writable anyway -- it named
``omop_table='Measurement,Observation'``, a value ``mapping_target_for``
rejects.

The row stays in the table as a rejected decision, as 0321 retires the fields
it removes: a fresh install reads the same state from
``field_curation_v1.json``, and the curation UI can show that the field was
considered and deliberately left unmapped. A row a curator has re-pointed to
another concept or another destination is a local decision and is left alone
and logged; this migration retires the stale seed, not a local clinical
decision. A curator's note is preserved; only the system-generated seed note is
replaced.

**The column needs re-deriving.** The retired reader turned any positive
``47082-2`` (marrow plasma cells/100 cells) into ``plasma_cell_leukemia=True``,
and the field is now computed, so a stale True cannot be cleared from the UI.
Migrations run on deploy and nothing refreshes the whole table, so this
migration logs a warning naming ``backfill_patient_records --all``: that command
re-derives every record from the recorded diagnoses after deploy, as 0380 does
for its changed rows.

There is no reverse: restoring the write path would let a checkbox create a
diagnosis.
"""
import logging

from django.db import migrations

logger = logging.getLogger(__name__)

FIELD = 'plasma_cell_leukemia'
# The seeded concept and destinations the field was proposed with. A row at any
# other concept or a writable destination is a curator's decision.
SEEDED_CONCEPT_CODE = '95210003'
SEEDED_DESTINATIONS = ('', 'Measurement,Observation')
SEED_NOTE = 'Auto-proposed from field suggestion.'
NOTE = (
    'Retired in #2739: plasma_cell_leukemia is derived from a recorded plasma '
    'cell leukemia diagnosis (ConditionOccurrence, SNOMED 95210003), not '
    'written as a fact. The seeded omop_table "Measurement,Observation" was '
    'not writable.'
)


def retire(apps, schema_editor):
    alias = schema_editor.connection.alias
    Mapping = apps.get_model('omop_core', 'FieldConceptMapping')
    for mapping in Mapping.objects.using(alias).select_related('concept').filter(
            field_name=FIELD):
        concept_code = (
            mapping.concept.concept_code
            if mapping.concept_id and mapping.concept is not None
            else mapping.concept_code
        )
        if (concept_code and concept_code != SEEDED_CONCEPT_CODE) or \
                mapping.omop_table not in SEEDED_DESTINATIONS:
            logger.warning(
                'field mapping %s names %s:%s on %r; the #2739 retirement left '
                'it alone (the field is now derived from a diagnosis and the '
                'approved row is not read)',
                FIELD, mapping.vocabulary_id, concept_code, mapping.omop_table,
            )
            continue
        if mapping.status == 'rejected' and mapping.omop_table == '':
            continue
        previous = (mapping.notes or '').strip()
        mapping.status = 'rejected'
        mapping.omop_table = ''
        # Keep a curator's rationale; replace only the system-generated seed
        # note (or an empty one). A fresh install seeds NOTE from the fixture,
        # so re-running the migration leaves it as it is.
        if previous in ('', SEED_NOTE):
            mapping.notes = NOTE
        # The approver did not review this retirement; do not leave their name
        # on a rejected row (0396 clears the same pair when it changes status).
        mapping.reviewer = None
        mapping.reviewed_at = None
        mapping.save(update_fields=[
            'status', 'omop_table', 'notes', 'reviewer', 'reviewed_at'])

    # A clinician could type an answer while the field was still a direct column.
    # That value is pinned in `user_edited_fields`, and derivation restores a pin
    # verbatim, so a field with no projection can never acknowledge it: the pin
    # would win over the diagnosis for ever, and the field is now read-only, so
    # nobody can clear it. Drop the pin, keep the old answer in field history,
    # and let derivation own the value from here on.
    Record = apps.get_model('omop_core', 'PatientRecord')
    Revision = apps.get_model('omop_core', 'RecordRevision')
    unpinned = 0
    for record in (
        Record.objects.using(alias)
        .only('id', 'plasma_cell_leukemia', 'user_edited_fields')
        .iterator(chunk_size=500)
    ):
        pending = list(record.user_edited_fields or ())
        if FIELD not in pending:
            continue
        Revision.objects.using(alias).create(
            patient_record_id=record.pk, field=FIELD, changed_by='system',
            old_value=(None if record.plasma_cell_leukemia is None
                       else str(record.plasma_cell_leukemia)),
            new_value=None,
        )
        Record.objects.using(alias).filter(pk=record.pk).update(
            plasma_cell_leukemia=None,
            user_edited_fields=[name for name in pending if name != FIELD],
        )
        unpinned += 1
    if unpinned:
        logger.warning(
            '%d pinned plasma_cell_leukemia answer(s) cleared; the field is '
            'derived from the recorded diagnosis from #2739 on.',
            unpinned,
        )

    # The retired reader's answers are still on the table and the field is now
    # unwritable, so a deploy alone cannot correct them. Deploy runs migrations
    # but no backfill; name the command that re-derives every record.
    stale = Record.objects.using(alias).exclude(plasma_cell_leukemia=None).count()
    if stale:
        logger.warning(
            '%d PatientRecord row(s) still hold a plasma_cell_leukemia value '
            'written by the retired LOINC 47082-2 reader; run '
            '`manage.py backfill_patient_records --all` after deploying so the '
            'field is re-derived from the recorded diagnosis (#2739).',
            stale,
        )


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0398_crab_reference_bounds_3101'),
    ]

    operations = [
        migrations.RunPython(retire, migrations.RunPython.noop),
    ]
