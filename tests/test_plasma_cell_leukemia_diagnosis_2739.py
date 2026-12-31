"""plasma_cell_leukemia is derived from the diagnosis (#2739).

The SME decision on phrame-org/promop#2739: PCL in remission and a secondary
PCL both set the flag; another recorded cancer with no PCL diagnosis answers
No; no recorded cancer leaves it Unknown. LOINC 47082-2 is a marrow
plasma-cell count and never answers it.
"""
import importlib
from types import SimpleNamespace

import pytest
from django.apps import apps
from django.db import connection

from omop_core.models import PatientRecord, RecordRevision
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.write_descriptor import (
    KIND_COMPUTED,
    build_writable_field_descriptor,
)
from omop_core.signals import suppress_patient_record_refresh
from tests.factories import (
    ConceptFactory,
    ConditionOccurrenceFactory,
    MeasurementFactory,
    PatientRecordFactory,
    PersonFactory,
)

pytestmark = pytest.mark.django_db

MYELOMA = 'Multiple myeloma'


def _diagnosis(person, *, concept_name=None, source_value='', status=None,
               start='2023-01-01', **extra):
    """One recorded condition, mapped or a source-only free-text row."""
    kwargs = {
        'person': person,
        'condition_source_value': source_value,
        'condition_start_date': start,
        'condition_status_source_value': status,
        **extra,
    }
    if concept_name:
        return ConditionOccurrenceFactory(
            condition_concept=ConceptFactory(concept_name=concept_name), **kwargs)
    return ConditionOccurrenceFactory(condition_concept_id=0, **kwargs)


def _record(*diagnoses, measurements=()):
    person = PersonFactory()
    with suppress_patient_record_refresh():
        PatientRecordFactory(person=person)
        for diagnosis in diagnoses:
            _diagnosis(person, **diagnosis)
        for kwargs in measurements:
            MeasurementFactory(person=person, **kwargs)
    return refresh_patient_record(person)


@pytest.mark.parametrize('name', [
    'Plasma cell leukemia',
    'Plasma cell leukemia in remission',
    # The British spelling some imported source text uses.
    'Plasma cell leukaemia',
    'Plasma cell leukaemia in remission',
    # Real-world spellings of the same diagnosis.
    'Plasma-cell leukemia',
    'Plasmacytic leukemia',
    # Trials exclude any history of PCL, so a recorded history is still PCL.
    'History of plasma cell leukemia',
])
def test_a_pcl_diagnosis_sets_the_flag(name):
    record = _record({'concept_name': name})

    assert record.plasma_cell_leukemia is True


def test_a_secondary_pcl_name_is_a_pcl_diagnosis():
    """The SME decision counts secondary PCL; "secondary to" must not exclude it."""
    record = _record(
        {'concept_name': MYELOMA},
        {'concept_name': 'Plasma cell leukemia secondary to multiple myeloma'},
    )

    assert record.plasma_cell_leukemia is True


@pytest.mark.parametrize('code', ['C90.10', 'C9010', 'c90.11'])
def test_a_pcl_row_known_only_by_its_icd_code_is_a_pcl_diagnosis(code):
    record = _record({'source_value': code})

    assert record.plasma_cell_leukemia is True


def test_a_secondary_pcl_is_the_primary_cancer_when_it_is_the_only_row():
    """`_is_oncologic` rejects "secondary to", so the disease needs a fallback."""
    record = _record(
        {'concept_name': 'Plasma cell leukemia secondary to multiple myeloma'})

    assert record.plasma_cell_leukemia is True
    assert record.disease == 'Multiple Myeloma'


def test_a_history_only_pcl_sets_the_flag_but_not_the_primary_cancer():
    """The flag counts a past PCL; the record's current cancer does not."""
    record = _record({'concept_name': 'History of plasma cell leukemia'})

    assert record.plasma_cell_leukemia is True
    # The record's disease is not the history phrase. (diagnosis_date keeps its
    # pre-existing "earliest dated condition" fallback, which any row feeds.)
    assert not record.disease


def test_a_pcl_diagnosis_recorded_as_an_additional_diagnosis_sets_the_flag():
    """Secondary PCL developed from myeloma is still PCL."""
    record = _record(
        {'concept_name': MYELOMA, 'source_value': 'multiple myeloma'},
        {'concept_name': 'Plasma cell leukemia'},
    )

    assert record.plasma_cell_leukemia is True


def test_an_unmapped_british_source_value_is_still_a_pcl_diagnosis():
    record = _record({'source_value': 'Plasma cell leukaemia'})

    assert record.plasma_cell_leukemia is True


def test_a_row_known_only_by_its_snomed_code_is_a_pcl_diagnosis():
    """An unresolved import keeps the code and leaves the concept at 0."""
    record = _record({'source_value': '95210003'})

    assert record.plasma_cell_leukemia is True


def test_another_cancer_without_pcl_answers_no():
    record = _record({'concept_name': MYELOMA})

    assert record.plasma_cell_leukemia is False


def test_a_british_non_pcl_cancer_still_answers_no():
    """The False branch has to read the same spellings as the True branch."""
    record = _record({'source_value': 'Chronic lymphocytic leukaemia'})

    assert record.plasma_cell_leukemia is False


def test_no_recorded_cancer_leaves_the_flag_unknown():
    record = _record()

    assert record.plasma_cell_leukemia is None


@pytest.mark.parametrize('diagnoses', [
    (),
    ({'concept_name': MYELOMA},),
])
def test_a_marrow_plasma_cell_count_does_not_answer_the_flag(diagnoses):
    """LOINC 47082-2 is plasma cells/100 marrow cells, not a leukemia status."""
    record = _record(
        *diagnoses,
        measurements=({
            'measurement_source_value': '47082-2',
            'value_as_number': 40,
        },),
    )

    assert record.plasma_cell_leukemia is (False if diagnoses else None)


@pytest.mark.parametrize('name', [
    'Suspected plasma cell leukemia',
    'Family history of plasma cell leukemia',
    'Screening for plasma cell leukemia',
])
def test_a_suspected_or_screened_name_is_not_a_diagnosis(name):
    record = _record({'concept_name': name})

    assert record.plasma_cell_leukemia is None


@pytest.mark.parametrize('status', ['rule out', 'ruled out', 'refuted', 'differential'])
def test_a_ruled_out_pcl_is_not_a_diagnosis(status):
    record = _record({'concept_name': 'Plasma cell leukemia', 'status': status})

    assert record.plasma_cell_leukemia is False


@pytest.mark.parametrize('column', ['condition_verification_status',
                                    'condition_clinical_status'])
def test_a_fhir_synced_refuted_status_is_not_a_diagnosis(column):
    """The FHIR sync keeps verificationStatus on its own column."""
    record = _record({
        'concept_name': 'Plasma cell leukemia',
        column: 'refuted',
    })

    assert record.plasma_cell_leukemia is False


def test_an_older_pcl_beside_a_newer_cancer_is_still_pcl():
    record = _record(
        {'concept_name': 'Plasma cell leukemia', 'start': '2020-01-01'},
        {'concept_name': MYELOMA, 'start': '2023-01-01'},
    )

    assert record.plasma_cell_leukemia is True


def test_a_ruled_out_pcl_name_is_not_a_diagnosis():
    record = _record({'concept_name': 'Plasma cell leukemia ruled out'})

    assert record.plasma_cell_leukemia is False


def test_an_erroneous_pcl_row_is_not_a_diagnosis():
    person = PersonFactory()
    with suppress_patient_record_refresh():
        PatientRecordFactory(person=person)
        ConditionOccurrenceFactory(
            person=person, condition_concept=ConceptFactory(
                concept_name='Plasma cell leukemia'),
            condition_source_value='', condition_start_date='2023-01-01',
            is_erroneous=True,
        )
    record = refresh_patient_record(person)

    assert record.plasma_cell_leukemia is None


def test_a_pinned_current_state_answer_is_not_a_diagnosis():
    """A checkbox answer is not a recorded diagnosis, even under a PCL concept."""
    from omop_core.services.write_descriptor import pinned_projection_source_value

    person = PersonFactory()
    with suppress_patient_record_refresh():
        PatientRecordFactory(person=person)
        ConditionOccurrenceFactory(
            person=person, condition_concept=ConceptFactory(
                concept_name='Plasma cell leukemia'),
            condition_source_value=pinned_projection_source_value('mgus'),
            condition_start_date='2023-01-01',
        )
    record = refresh_patient_record(person)

    assert record.plasma_cell_leukemia is None


def test_pcl_in_remission_does_not_become_the_primary_cancer():
    """A synthetic secondary PCL must not turn an MM record into a PCL one."""
    record = _record(
        {'concept_name': MYELOMA, 'status': 'active', 'start': '2023-01-01'},
        {'concept_name': 'Plasma cell leukemia', 'status': 'remission',
         'start': '2024-06-01'},
    )

    assert record.plasma_cell_leukemia is True
    assert record.disease == 'Multiple Myeloma'
    assert str(record.diagnosis_date) == '2023-01-01'


def test_the_retirement_migration_clears_a_pinned_answer():
    """A typed answer was pinned in `user_edited_fields` and cannot be corrected.

    The field is now computed with no projection, so the pin would override the
    diagnosis for ever while the UI shows it read-only. 0399 has to drop it and
    keep the old answer in field history.
    """
    person = PersonFactory()
    with suppress_patient_record_refresh():
        PatientRecordFactory(
            person=person, plasma_cell_leukemia=True,
            user_edited_fields=['plasma_cell_leukemia'],
        )
        _diagnosis(person, concept_name=MYELOMA)
    record = PatientRecord.objects.get(person=person)

    migration = importlib.import_module(
        'omop_core.migrations.0399_retire_plasma_cell_leukemia_mapping')
    migration.retire(apps, SimpleNamespace(connection=connection))

    record.refresh_from_db()
    assert record.plasma_cell_leukemia is None
    assert 'plasma_cell_leukemia' not in (record.user_edited_fields or [])
    revision = RecordRevision.objects.get(
        patient_record_id=record.pk, field='plasma_cell_leukemia')
    assert revision.old_value == 'True'
    assert revision.new_value is None


def test_the_generated_pcl_condition_matches_its_remission_status():
    """The synthetic diagnosis must not outrank the myeloma as the primary."""
    from datetime import date

    from omop_core.management.commands._mm_generator import Command

    resource = Command()._pcl_condition_resource({'id': 'p1'}, date(2024, 1, 1))

    assert resource['clinicalStatus']['coding'][0]['code'] == 'remission'
    codes = {coding['code'] for coding in resource['code']['coding']}
    assert {'95210003', 'C90.11'} <= codes


def test_the_field_is_computed_and_not_writable():
    entry = build_writable_field_descriptor()['plasma_cell_leukemia']

    assert entry['kind'] == KIND_COMPUTED
    assert entry['writable'] is False
    assert entry['inputs'] == []
    # No recorded cancer is Unknown, not No, so the read-only surface keeps
    # the third state.
    assert entry['tri_state'] is True
    assert entry['patient_copy'] == {
        'known': 'Based on your diagnosis record. This is not edited here.',
        'unknown': 'Not recorded in your diagnosis yet',
    }
