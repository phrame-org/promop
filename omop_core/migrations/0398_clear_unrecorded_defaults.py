"""Clear the stored defaults that 0397 stopped handing out (JAMIO-2026-0459).

0397 made eight PatientRecord columns null by default. The rows written before
it still hold the old defaults, and a stored "no concomitant medication" that
nobody recorded reads exactly like one somebody did. This clears a value that
is still the old default and that nothing ever wrote:

* a field named in ``user_edited_fields``, or with any ``RecordRevision`` row,
  is left alone, so a value somebody entered is kept even when it equals the
  old default;
* a value named in ``legacy_preserved_fields`` is left alone: 0412 carried it
  over as an answer that may be a person's own;
* a boolean with an approved field mapping that names a concept is left alone
  on every record: derivation can have stored it from an OMOP fact, a derived
  ``False`` is an answer, and no row says which values those are.

How much that clears depends on when it runs. On a dev database it ran before
the cb-v2 merge, with the four mappings still ``proposed``, and cleared them all.
On a database that reaches it after the merge, 0396, 0401, 0403 and 0410 have
approved those mappings and 0412 has marked the unbacked "no concomitant
medication" answers. Where the vocabulary holds the concepts, only the Karnofsky
default is cleared here. The next refresh then resets ``bone_imaging_result`` and
an unmarked ``no_concomitant_medication_status`` that no fact backs, but
``pregnancy_test_result``, ``pulmonary_function_test_result`` and a marked
``no_concomitant_medication_status`` keep the former default (#2759).

Four answers are not cleared here: no_pregnancy_or_lactation_status,
no_tobacco_use_status, preexisting_conditions and no_pre_existing_conditions. A
dev database cleared them when it ran this migration before the cb-v2 merge. A
database that runs it after the merge has cb-v2's columns and tables, where one of
these can be a person's own answer with no revision and no pending marker: "no
pre-existing conditions" is confirmed in its own attestation table, and
0401_pregnancy_breastfeeding_3065 took the marker off the combined pregnancy answer
while keeping its value. Clearing it would lose it for good. The former defaults
among them are found by the reviewed, guarded commands
repair_legacy_pregnancy_tobacco and repair_pre_existing_conditions.

Nothing here can be reversed: no row recorded that it held a default.
"""
import logging

from django.db import migrations
from django.db.models import Exists, OuterRef

logger = logging.getLogger(__name__)

# Frozen here: the model no longer carries these defaults.
_OLD_BOOLEAN_DEFAULTS = {
    'no_concomitant_medication_status': True,
    'pregnancy_test_result': False,
    'bone_imaging_result': False,
    'pulmonary_function_test_result': False,
}


def clear_unrecorded_defaults(apps, schema_editor):
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    RecordRevision = apps.get_model('omop_core', 'RecordRevision')

    def never_written(field):
        """Rows where nothing recorded a write of ``field``."""
        revised = RecordRevision.objects.filter(patient_record=OuterRef('pk'), field=field)
        rows = (PatientRecord.objects
                .exclude(user_edited_fields__contains=[field])
                .filter(~Exists(revised)))
        # cb-v2's 0412 marks an old answer it carried over; the column may not be
        # there yet when this runs.
        if any(f.name == 'legacy_preserved_fields' for f in PatientRecord._meta.get_fields()):
            rows = rows.exclude(legacy_preserved_fields__contains=[field])
        return rows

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
