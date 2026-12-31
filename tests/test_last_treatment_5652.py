"""cb#5652: confirmed latest-line end date for washout calculation."""
from datetime import date

import pytest

from omop_core.models import Concept, PatientRecord
from omop_core.services.patient_record_service import (
    _compute_derived_fields,
    _get_treatment_data,
)
from omop_oncology.models import Episode, EpisodeEvent
from tests.factories import (
    ConceptFactory,
    DrugExposureFactory,
    PatientRecordFactory,
    PersonFactory,
    VocabularyFactory,
)

pytestmark = pytest.mark.django_db


def _record(**kwargs):
    record = PatientRecordFactory(**kwargs)
    _compute_derived_fields(record, apply_formulas=False)
    return record


def test_all_completed_lines_use_latest_confirmed_end_date():
    record = _record(
        first_line_therapy='VRd',
        first_line_start_date=date(2024, 1, 1),
        first_line_end_date=date(2024, 2, 1),
        second_line_therapy='KRd',
        second_line_start_date=date(2024, 3, 1),
        second_line_end_date=date(2024, 5, 1),
        later_therapy='Pomalidomide',
        later_start_date=date(2024, 6, 1),
        later_end_date=date(2024, 7, 1),
        later_therapies=[
            {
                'lineNumber': 3, 'therapy': 'Pomalidomide',
                'startDate': '2024-06-01', 'endDate': '2024-07-01',
            },
            {
                'lineNumber': 4, 'therapy': 'Carfilzomib',
                'startDate': '2024-08-01', 'endDate': '2024-08-15',
            },
        ],
    )

    # Later 3L+ lines come from the structured list, not only flat later_*.
    assert record.last_treatment == date(2024, 8, 15)


def test_latest_ongoing_line_is_unknown_without_earlier_fallback():
    record = PatientRecordFactory(
        first_line_therapy='VRd',
        first_line_start_date=date(2024, 1, 1),
        first_line_end_date=date(2024, 3, 1),
        second_line_therapy='KRd',
        second_line_start_date=date(2024, 6, 1),
        second_line_end_date=None,
        last_treatment=date(2020, 1, 1),  # stale direct-call value must clear
    )

    _compute_derived_fields(record, apply_formulas=False)

    assert record.last_treatment is None


def test_latest_line_without_end_date_is_unknown_even_with_previous_end():
    record = _record(
        first_line_therapy='VRd',
        first_line_start_date=date(2024, 1, 1),
        first_line_end_date=date(2024, 3, 1),
        later_therapies=[
            {'lineNumber': 3, 'therapy': 'Dara-Rd', 'startDate': '2024-06-01', 'endDate': None},
        ],
    )

    assert record.last_treatment is None


def test_latest_line_with_no_dates_is_unknown_not_previous_end():
    record = _record(
        first_line_therapy='VRd',
        first_line_start_date=date(2024, 1, 1),
        first_line_end_date=date(2024, 3, 1),
        second_line_therapy='KRd',
    )

    assert record.last_treatment is None


def test_start_dates_are_never_substituted_for_missing_ends():
    record = _record(
        first_line_therapy='VRd',
        first_line_start_date=date(2024, 1, 1),
        second_line_therapy='KRd',
        second_line_start_date=date(2024, 6, 1),
    )

    assert record.last_treatment is None


@pytest.mark.parametrize('kwargs', [
    # End before start.
    {
        'first_line_start_date': date(2024, 6, 1),
        'first_line_end_date': date(2024, 1, 1),
    },
    # Later line's end conflicts with the earlier line's later end.
    {
        'first_line_start_date': date(2024, 1, 1),
        'first_line_end_date': date(2024, 12, 1),
        'second_line_start_date': date(2024, 10, 1),
        'second_line_end_date': date(2024, 11, 1),
    },
])
def test_conflicting_dates_are_unknown(kwargs):
    record = PatientRecordFactory(**kwargs)

    _compute_derived_fields(record, apply_formulas=False)

    assert record.last_treatment is None


def test_malformed_date_is_unknown():
    record = PatientRecordFactory(first_line_start_date=date(2024, 1, 1))
    record.first_line_end_date = 'not-a-date'

    _compute_derived_fields(record, apply_formulas=False)

    assert record.last_treatment is None


def test_non_monotonic_line_ends_are_unknown():
    record = _record(
        first_line_end_date=date(2024, 6, 1),
        second_line_end_date=date(2024, 3, 1),
        later_therapies=[
            {'lineNumber': 3, 'startDate': '2024-05-01', 'endDate': '2024-07-01'},
        ],
    )

    assert record.last_treatment is None


def test_earlier_open_line_starting_after_latest_end_is_unknown():
    record = _record(
        first_line_start_date=date(2025, 1, 1),
        later_therapies=[
            {'lineNumber': 3, 'startDate': '2024-05-01', 'endDate': '2024-07-01'},
        ],
    )

    assert record.last_treatment is None


def test_retracted_line_metadata_does_not_create_a_latest_line():
    # Intent/discontinuation metadata can survive a retracted Episode for audit.
    record = _record(
        first_line_start_date=date(2024, 1, 1),
        first_line_end_date=date(2024, 3, 1),
        second_line_intent='Salvage',
    )

    assert record.last_treatment == date(2024, 3, 1)


def test_earlier_missing_end_keeps_confirmed_latest_end():
    record = _record(
        first_line_start_date=date(2024, 1, 1),
        second_line_start_date=date(2024, 6, 1),
        second_line_end_date=date(2024, 9, 1),
    )

    assert record.last_treatment == date(2024, 9, 1)


def test_overlapping_completed_lines_use_latest_end():
    record = _record(
        first_line_start_date=date(2024, 1, 1),
        first_line_end_date=date(2024, 5, 1),
        second_line_start_date=date(2024, 4, 1),
        second_line_end_date=date(2024, 9, 1),
    )

    assert record.last_treatment == date(2024, 9, 1)


def test_duplicate_structured_line_with_conflicting_end_is_unknown():
    record = _record(
        first_line_end_date=date(2024, 1, 1),
        later_therapies=[
            {'lineNumber': 3, 'startDate': '2024-05-01', 'endDate': '2024-05-15'},
            {'lineNumber': 3, 'startDate': '2024-05-01', 'endDate': '2024-06-15'},
        ],
    )

    assert record.last_treatment is None


def test_malformed_later_therapies_is_unknown():
    record = _record(
        first_line_end_date=date(2024, 1, 1),
        later_therapies='not-a-list',
    )

    assert record.last_treatment is None


def test_structured_ongoing_later_line_wins_over_flat_end_date():
    record = _record(
        first_line_end_date=date(2024, 3, 1),
        later_end_date=date(2024, 7, 1),
        later_therapies=[
            {'lineNumber': 3, 'startDate': '2024-06-01', 'endDate': None},
        ],
    )

    assert record.last_treatment is None


def _drug_event_field():
    return Concept.objects.filter(pk=1147094).first() or ConceptFactory(
        concept_id=1147094, concept_name='drug_exposure.drug_exposure_id')


def _therapy_episode(person, episode_id, line, start, end, drugs):
    vocab = VocabularyFactory(vocabulary_id='HemOnc', vocabulary_name='HemOnc')
    regimen = ConceptFactory(
        concept_id=35804232 + episode_id,
        concept_name=f'Regimen {line}', vocabulary=vocab,
    )
    episode = Episode.objects.create(
        episode_id=episode_id, person=person,
        episode_concept=ConceptFactory(concept_name='Treatment Regimen', vocabulary=vocab),
        episode_start_date=start, episode_end_date=end, episode_number=line,
        episode_object_concept=ConceptFactory(concept_name='Disease Episode', vocabulary=vocab),
        episode_type_concept=ConceptFactory(concept_name='Derived Episode', vocabulary=vocab),
        episode_source_concept=regimen,
    )
    for name, drug_start, drug_end in drugs:
        exposure = DrugExposureFactory(
            person=person,
            drug_concept=ConceptFactory(concept_name=name, vocabulary=vocab),
            drug_exposure_start_date=drug_start,
            drug_exposure_end_date=drug_end,
        )
        EpisodeEvent.objects.create(
            episode_id=episode.episode_id, event_id=exposure.drug_exposure_id,
            episode_event_field_concept=_drug_event_field(),
        )
    return episode


def _record_from_treatment_data(person):
    record = PatientRecord.objects.filter(person=person).first()
    if record is None:
        record = PatientRecordFactory(person=person)
    data = _get_treatment_data(person)
    for field in (
        'first_line_start_date', 'first_line_end_date', 'first_line_date',
        'second_line_start_date', 'second_line_end_date', 'second_line_date',
        'later_therapies', 'later_start_date', 'later_end_date', 'later_date',
    ):
        if field in data:
            setattr(record, field, data[field])
    _compute_derived_fields(record, apply_formulas=False)
    return record, data


def test_combination_therapy_components_are_one_completed_line():
    person = PersonFactory()
    _therapy_episode(
        person, 9501, 1, date(2024, 1, 1), date(2024, 3, 1),
        [('Bortezomib', date(2024, 1, 1), date(2024, 3, 1))],
    )
    _therapy_episode(
        person, 9502, 2, date(2024, 6, 1), date(2024, 9, 15),
        [
            ('Lenalidomide', date(2024, 6, 1), date(2024, 8, 1)),
            ('Dexamethasone', date(2024, 6, 1), date(2024, 9, 15)),
        ],
    )

    record, data = _record_from_treatment_data(person)

    assert data['therapy_lines_count'] == 2
    assert record.last_treatment == date(2024, 9, 15)


def test_ongoing_combination_line_is_unknown_not_a_component_end():
    person = PersonFactory()
    _therapy_episode(
        person, 9511, 1, date(2024, 1, 1), date(2024, 3, 1),
        [('Bortezomib', date(2024, 1, 1), date(2024, 3, 1))],
    )
    _therapy_episode(
        person, 9512, 2, date(2024, 6, 1), None,
        [
            ('Lenalidomide', date(2024, 6, 1), date(2024, 7, 1)),
            ('Dexamethasone', date(2024, 6, 1), None),
        ],
    )

    record, data = _record_from_treatment_data(person)

    assert data['therapy_lines_count'] == 2
    assert record.last_treatment is None
