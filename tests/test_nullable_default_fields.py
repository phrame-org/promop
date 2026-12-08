"""PatientRecord defaults that stood in for an answer are null (migration 0397).

A null field means "unknown"; a new record must not claim "no concomitant
medication" or "pregnancy test negative" for a patient nothing is known about.
"""
import pytest

from omop_core.models import PatientRecord, RecordRevision
from omop_core.services import field_appendix
from tests.factories import PatientRecordFactory, PersonFactory
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db

NULL_BY_DEFAULT = (
    'no_concomitant_medication_status', 'no_pregnancy_or_lactation_status', 'no_tobacco_use_status',
    'pregnancy_test_result', 'bone_imaging_result', 'pulmonary_function_test_result',
    'karnofsky_performance_score', 'preexisting_conditions',
)


def test_a_new_record_holds_null_not_an_answer():
    record = PatientRecord.objects.create(person=PersonFactory())
    record.refresh_from_db()
    for name in NULL_BY_DEFAULT:
        assert getattr(record, name) is None, name
    assert record.no_pre_existing_conditions is None


def test_no_boolean_or_score_column_defaults_to_a_value():
    """The appendix prints every non-null default; none of them may be an answer."""
    defaults = {entry.name: entry.default for entry in field_appendix.build_entries() if entry.default}
    for name in NULL_BY_DEFAULT:
        assert name not in defaults
    answers = {name: value for name, value in defaults.items() if value in ('true', 'false')}
    # Bookkeeping, not clinical answers.
    assert set(answers) <= {'suppress_demographics_for_others'}, answers


def test_migration_clears_a_default_nobody_wrote_and_keeps_an_entered_value():
    untouched = PatientRecordFactory(
        no_concomitant_medication_status=True, pregnancy_test_result=False,
        bone_imaging_result=False, pulmonary_function_test_result=False,
        no_pregnancy_or_lactation_status=True, no_tobacco_use_status=True,
        preexisting_conditions=[], no_pre_existing_conditions=True,
        karnofsky_performance_score=100, derived_at=None,
    )
    edited = PatientRecordFactory(
        no_concomitant_medication_status=True, pregnancy_test_result=False,
        user_edited_fields=['pregnancy_test_result'],
    )
    RecordRevision.objects.create(
        patient_record=edited, field='no_concomitant_medication_status', old_value=None, new_value='True',
    )

    run_data_migration('0397_nullable_default_fields', 'clear_unrecorded_defaults')

    untouched.refresh_from_db()
    for name in NULL_BY_DEFAULT:
        assert getattr(untouched, name) is None, name
    assert untouched.no_pre_existing_conditions is None
    edited.refresh_from_db()
    assert edited.pregnancy_test_result is False
    assert edited.no_concomitant_medication_status is True


def test_migration_keeps_a_derived_never_smoker():
    record = PatientRecordFactory(no_tobacco_use_status=True, tobacco_use_details='Never smoker')
    run_data_migration('0397_nullable_default_fields', 'clear_unrecorded_defaults')
    record.refresh_from_db()
    assert record.no_tobacco_use_status is True
