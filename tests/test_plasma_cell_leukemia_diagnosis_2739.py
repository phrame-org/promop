"""plasma_cell_leukemia is derived from the diagnosis (#2739).

The SME decision on phrame-org/promop#2739: PCL in remission and a secondary
PCL both set the flag; another recorded cancer with no PCL diagnosis answers
No; no recorded cancer leaves it Unknown. LOINC 47082-2 is a marrow
plasma-cell count and never answers it.
"""
import pytest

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


def _diagnosis(person, *, concept_name=None, source_value=''):
    """One recorded condition, mapped or a source-only free-text row."""
    if concept_name:
        return ConditionOccurrenceFactory(
            person=person,
            condition_concept=ConceptFactory(concept_name=concept_name),
            condition_source_value=source_value,
            condition_start_date='2023-01-01',
        )
    return ConditionOccurrenceFactory(
        person=person,
        condition_concept_id=0,
        condition_source_value=source_value,
        condition_start_date='2023-01-01',
    )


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
    # The British spelling some imported source text uses: `_is_oncologic`
    # does not know it, so the PCL match must not depend on that keyword.
    'Plasma cell leukaemia',
])
def test_a_pcl_diagnosis_sets_the_flag(name):
    record = _record({'concept_name': name})

    assert record.plasma_cell_leukemia is True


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


def test_another_cancer_without_pcl_answers_no():
    record = _record({'concept_name': MYELOMA})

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
    'History of plasma cell leukemia',
    'Suspected plasma cell leukemia',
])
def test_a_historical_or_suspected_name_is_not_a_diagnosis(name):
    record = _record({'concept_name': name})

    assert record.plasma_cell_leukemia is None


def test_the_field_is_computed_and_not_writable():
    entry = build_writable_field_descriptor()['plasma_cell_leukemia']

    assert entry['kind'] == KIND_COMPUTED
    assert entry['writable'] is False
    assert entry['inputs'] == []
