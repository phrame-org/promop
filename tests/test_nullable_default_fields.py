"""PatientRecord defaults that stood in for an answer are null (migrations 0397 and 0398).

A null field means "unknown"; a new record must not claim "no concomitant
medication" or "pregnancy test negative" for a patient nothing is known about.
"""
import pytest

from omop_core.api.preexisting_conditions import store_answer
from omop_core.models import FieldConceptMapping, PatientRecord, RecordRevision
from omop_core.services import field_appendix
from tests.factories import ConceptFactory, PatientRecordFactory, PersonFactory
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db

NULL_BY_DEFAULT = (
    'no_concomitant_medication_status', 'no_pregnancy_or_lactation_status', 'no_tobacco_use_status',
    'pregnancy_test_result', 'bone_imaging_result', 'pulmonary_function_test_result',
    'karnofsky_performance_score', 'preexisting_conditions',
)


# 0398 cannot tell these from a person's answer; guarded commands repair them.
LEFT_TO_THEIR_REPAIR = {
    'no_pregnancy_or_lactation_status', 'no_tobacco_use_status', 'preexisting_conditions',
}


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

    run_data_migration('0398_clear_unrecorded_defaults', 'clear_unrecorded_defaults')

    untouched.refresh_from_db()
    for name in set(NULL_BY_DEFAULT) - LEFT_TO_THEIR_REPAIR:
        assert getattr(untouched, name) is None, name
    edited.refresh_from_db()
    assert edited.pregnancy_test_result is False
    assert edited.no_concomitant_medication_status is True


def test_migration_keeps_an_answer_carried_over_by_0412():
    record = PatientRecordFactory(
        no_concomitant_medication_status=True,
        legacy_preserved_fields=['no_concomitant_medication_status'])
    run_data_migration('0398_clear_unrecorded_defaults', 'clear_unrecorded_defaults')
    record.refresh_from_db()
    assert record.no_concomitant_medication_status is True


def test_after_the_merge_an_unbacked_medication_answer_is_marked_and_kept():
    """0412 runs before 0398 there, and marks the former default with the answers."""
    record = PatientRecordFactory(no_concomitant_medication_status=True)
    run_data_migration('0412_preserve_legacy_concomitant_answer_3070', 'mark_legacy_cohort')
    run_data_migration('0398_clear_unrecorded_defaults', 'clear_unrecorded_defaults')
    record.refresh_from_db()
    assert record.legacy_preserved_fields == ['no_concomitant_medication_status']
    assert record.no_concomitant_medication_status is True


def test_migration_keeps_answers_it_cannot_tell_from_defaults():
    """A confirmation of a value already stored leaves no revision; the reviewed
    repair commands clear the former defaults, not this migration."""
    record = PatientRecordFactory(
        no_concomitant_medication_status=True, no_pregnancy_or_lactation_status=True,
        no_tobacco_use_status=True, tobacco_use_details=None,
        no_pre_existing_conditions=True, preexisting_conditions=[],
    )
    store_answer(record, action='confirm_none', source='patient')
    assert not RecordRevision.objects.filter(patient_record=record).exists()

    run_data_migration('0398_clear_unrecorded_defaults', 'clear_unrecorded_defaults')

    record.refresh_from_db()
    assert record.no_pre_existing_conditions is True
    assert record.preexisting_conditions == []
    assert record.no_pregnancy_or_lactation_status is True
    assert record.no_tobacco_use_status is True
    assert record.no_concomitant_medication_status is None


def test_migration_leaves_a_boolean_that_an_approved_mapping_derives():
    """A derived False is an answer; only a re-derivation can tell it from the default."""
    FieldConceptMapping.objects.create(
        field_name='bone_imaging_result', concept=ConceptFactory(), status='approved',
        omop_table='observation', source_value='bone-imaging', value_kind='boolean',
    )
    FieldConceptMapping.objects.create(field_name='pulmonary_function_test_result', status='proposed')
    record = PatientRecordFactory(bone_imaging_result=False, pulmonary_function_test_result=False)

    run_data_migration('0398_clear_unrecorded_defaults', 'clear_unrecorded_defaults')

    record.refresh_from_db()
    assert record.bone_imaging_result is False
    assert record.pulmonary_function_test_result is None
