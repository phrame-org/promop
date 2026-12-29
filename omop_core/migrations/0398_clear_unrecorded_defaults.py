"""Clear the stored defaults that 0397 stopped handing out (JAMIO-2026-0459).

0397 made eight PatientRecord columns null by default. The rows written before
it still hold the old defaults, and a stored "no concomitant medication" that
nobody recorded reads exactly like one somebody did. This clears a value that
is still the old default and that nothing ever wrote:

* a field named in ``user_edited_fields``, or with any ``RecordRevision`` row,
  is left alone, so a value somebody entered is kept even when it equals the
  old default;
* a boolean with an approved field mapping that names a concept is left alone
  on every record: derivation can have stored it from an OMOP fact, a derived
  ``False`` is an answer, and no row says which values those are. Derivation
  sets such a field only for a patient who has the fact and never resets it,
  so a record without one keeps the old default, and re-deriving does not
  change that. The four mappings are seeded ``proposed``; an instance where a
  curator approved one has to clear those records by its own review.

On a database whose cb-v2 migrations ran first, "nobody recorded it" is not
readable from the revisions alone, and four answers are left as they are: see
``_cb_v2_migrations_ran_first``.

Nothing here can be reversed: no row recorded that it held a default.
"""
import logging

from django.db import migrations
from django.db.models import Exists, OuterRef, Q

logger = logging.getLogger(__name__)

# Frozen here: the model no longer carries these defaults.
_OLD_BOOLEAN_DEFAULTS = {
    'no_concomitant_medication_status': True,
    'pregnancy_test_result': False,
    'bone_imaging_result': False,
    'pulmonary_function_test_result': False,
}


def _cb_v2_migrations_ran_first(apps):
    """Whether the state this migration sees already holds cb-v2's tables.

    On such a database the pregnancy/lactation, tobacco and pre-existing-conditions
    answers can be a person's own with no revision and no pending marker: "no
    pre-existing conditions" is confirmed in its own attestation table, and
    0401_pregnancy_breastfeeding_3065 took the marker off the combined pregnancy
    answer while keeping its value. Clearing one would lose it for good. cb-v2 finds
    the former defaults among them with reviewed, guarded commands instead
    (repair_legacy_pregnancy_tobacco, repair_pre_existing_conditions).
    """
    try:
        apps.get_model('omop_core', 'PreexistingConditionsAttestation')
    except LookupError:
        return False
    return True


def clear_unrecorded_defaults(apps, schema_editor):
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    RecordRevision = apps.get_model('omop_core', 'RecordRevision')

    def never_written(field):
        """Rows where nothing recorded a write of ``field``."""
        revised = RecordRevision.objects.filter(patient_record=OuterRef('pk'), field=field)
        return (PatientRecord.objects
                .exclude(user_edited_fields__contains=[field])
                .filter(~Exists(revised)))

    FieldConceptMapping = apps.get_model('omop_core', 'FieldConceptMapping')
    derived = set(FieldConceptMapping.objects
                  .filter(field_name__in=_OLD_BOOLEAN_DEFAULTS, status='approved', concept__isnull=False)
                  .values_list('field_name', flat=True))

    cleared = {}
    for field, default in _OLD_BOOLEAN_DEFAULTS.items():
        if field in derived:
            logger.warning('0398: %s has an approved field mapping, so a stored value may be derived; '
                           'none was cleared, and a record with no fact for it keeps the former default',
                           field)
            continue
        cleared[field] = never_written(field).filter(**{field: default}).update(**{field: None})

    # Every refresh clears the score before deriving it, so only a record that
    # was never derived can still hold the default.
    cleared['karnofsky_performance_score'] = (
        never_written('karnofsky_performance_score')
        .filter(karnofsky_performance_score=100, derived_at__isnull=True)
        .update(karnofsky_performance_score=None))

    if not _cb_v2_migrations_ran_first(apps):
        # Formula output (@not(pregnancy_test_result)): unknown wherever its input is.
        cleared['no_pregnancy_or_lactation_status'] = (
            never_written('no_pregnancy_or_lactation_status')
            .filter(no_pregnancy_or_lactation_status=True, pregnancy_test_result__isnull=True)
            .update(no_pregnancy_or_lactation_status=None))

        # Derivation writes the status together with tobacco_use_details, so a True
        # with no details is the default, never a derived "never smoker".
        cleared['no_tobacco_use_status'] = (
            never_written('no_tobacco_use_status')
            .filter(no_tobacco_use_status=True)
            .filter(Q(tobacco_use_details__isnull=True) | Q(tobacco_use_details=''))
            .update(no_tobacco_use_status=None))

        cleared['preexisting_conditions'] = (
            never_written('preexisting_conditions')
            .filter(preexisting_conditions=[])
            .update(preexisting_conditions=None))
        # Formula output (@count(preexisting_conditions) == 0): unknown for an unknown list.
        cleared['no_pre_existing_conditions'] = (
            never_written('no_pre_existing_conditions')
            .filter(no_pre_existing_conditions=True, preexisting_conditions__isnull=True)
            .update(no_pre_existing_conditions=None))

    for field, count in cleared.items():
        if count:
            logger.warning('0398: cleared the former default of %s on %d patient record(s)', field, count)


def keep_cleared_values(apps, schema_editor):
    # The cleared values were defaults nobody recorded; there is nothing to put
    # back. Reversing 0397 refills the NOT NULL columns.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("omop_core", "0397_nullable_default_fields"),
    ]

    operations = [
        migrations.RunPython(clear_unrecorded_defaults, keep_cleared_values),
    ]
