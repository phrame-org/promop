"""ECOG Assessment Date follows a direct edit of the ECOG score (#2988).

Derivation reads ``ecog_assessment_date`` from the fact behind the score. A
direct save projects the score as a fact dated ``as_of`` or today and does not
derive it back, so the save itself gives the record that fact's date. A date
typed by hand does not date the fact; it gives way and stays in the history.
"""
from datetime import date

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from omop_core.models import Measurement, PatientRecord, RecordRevision
from omop_core.services.patient_record_service import refresh_patient_record
from patient_portal.api.views import apply_patient_record_patch
from patient_portal.models import Identity
from tests.factories import (
    ConceptFactory, MeasurementFactory, PatientRecordFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db

ECOG_LOINC = '89247-1'


@pytest.fixture
def ecog_concept():
    # The type the projected fact is written with.
    ConceptFactory(concept_id=32865, concept_code='32865',
                   vocabulary=VocabularyFactory(vocabulary_id='Type Concept'))
    return ConceptFactory(concept_code=ECOG_LOINC, vocabulary_id='LOINC',
                          concept_name='ECOG Performance Status score')


@pytest.fixture
def staff():
    return Identity.objects.create_user(email='ecog-staff@example.test', is_staff=True)


@pytest.fixture
def scored_record(ecog_concept):
    """A record whose ECOG 3 came from a fact of 2026-01-01."""
    record = PatientRecordFactory()
    MeasurementFactory(person=record.person, measurement_concept=ecog_concept,
                       measurement_date=date(2026, 1, 1), value_as_number=3,
                       measurement_source_value=ECOG_LOINC)
    record = refresh_patient_record(record.person)
    assert _pair(record) == (3, date(2026, 1, 1))
    return record


def _pair(record):
    return record.ecog_performance_status, record.ecog_assessment_date


def _saved(record):
    return _pair(PatientRecord.objects.get(pk=record.pk))


def _patch(record, staff, body):
    client = APIClient()
    client.force_authenticate(staff)
    response = client.patch(f'/api/patient-info/{record.person_id}/', body, format='json')
    assert response.status_code == 200, response.data
    return response


def test_a_score_edit_is_dated_the_day_of_its_fact(scored_record, staff):
    response = _patch(scored_record, staff, {'ecog_performance_status': 1})

    today = timezone.localdate()
    assert Measurement.objects.filter(person=scored_record.person, measurement_date=today,
                                      value_as_number=1).exists()
    assert response.data['ecog_assessment_date'] == today.isoformat()
    assert _saved(scored_record) == (1, today)
    # The fact written carries the same day, so derivation agrees.
    assert _pair(refresh_patient_record(scored_record.person)) == (1, today)


def test_the_date_change_is_in_the_revision_history(scored_record, staff):
    _patch(scored_record, staff, {'ecog_performance_status': 1})

    revision = RecordRevision.objects.get(patient_record=scored_record,
                                          field='ecog_assessment_date')
    assert (revision.old_value, revision.new_value) == (
        '2026-01-01', timezone.localdate().isoformat())


def test_an_unchanged_echo_of_the_old_date_does_not_keep_it(scored_record, staff):
    """A client that echoes the shown date sends no new answer."""
    _patch(scored_record, staff, {'ecog_performance_status': 1,
                                  'ecog_assessment_date': '2026-01-01'})

    assert _saved(scored_record) == (1, timezone.localdate())


def test_an_echoed_unchanged_score_writes_no_fact_and_keeps_its_date(scored_record, staff):
    """The editor auto-saves the whole record, so the score rides back as shown.

    Only a field whose value moved is projected, so an echo writes no fact: the
    date stays the one paired with the score's existing fact instead of jumping
    to today on any save that happens to carry the score.
    """
    from patient_portal.api.serializers import PatientRecordSerializer

    shown = PatientRecordSerializer(scored_record).data
    assert (shown['ecog_performance_status'], shown['ecog_assessment_date']) == (
        3, '2026-01-01')
    facts = list(Measurement.objects.filter(person=scored_record.person).values_list(
        'measurement_date', 'value_as_number').order_by('measurement_date'))

    _patch(scored_record, staff, {
        'ecog_performance_status': shown['ecog_performance_status'],
        'ecog_assessment_date': shown['ecog_assessment_date'],
    })

    assert list(Measurement.objects.filter(person=scored_record.person).values_list(
        'measurement_date', 'value_as_number').order_by('measurement_date')) == facts
    assert _saved(scored_record) == (3, date(2026, 1, 1))
    assert _pair(refresh_patient_record(scored_record.person)) == (3, date(2026, 1, 1))


def test_a_dated_confirmation_takes_its_own_date(ecog_concept, staff):
    record = PatientRecordFactory()

    apply_patient_record_patch(record.person, record, {'ecog_performance_status': 1},
                               actor=staff, as_of={'ecog_performance_status': (date(2026, 10, 15), None)})

    assert _saved(record) == (1, date(2026, 10, 15))
    assert _pair(refresh_patient_record(record.person)) == (1, date(2026, 10, 15))


def test_a_score_older_than_the_newest_fact_keeps_its_own_date(ecog_concept, staff):
    """Score and date come from the same edit, never one from another fact."""
    record = PatientRecordFactory()
    MeasurementFactory(person=record.person, measurement_concept=ecog_concept,
                       measurement_date=date(2026, 11, 1), value_as_number=0,
                       measurement_source_value=ECOG_LOINC)
    record = refresh_patient_record(record.person)

    apply_patient_record_patch(record.person, record, {'ecog_performance_status': 2},
                               actor=staff, as_of={'ecog_performance_status': (date(2026, 10, 15), None)})

    assert _saved(record) == (2, date(2026, 10, 15))


def test_clearing_the_score_clears_its_date(scored_record, staff):
    _patch(scored_record, staff, {'ecog_performance_status': None})

    assert _saved(scored_record) == (None, None)


def test_a_date_typed_with_the_score_gives_way_to_its_fact(scored_record, staff):
    """A typed date does not date the fact, so it cannot stand beside it."""
    _patch(scored_record, staff, {'ecog_performance_status': 2,
                                  'ecog_assessment_date': '2026-09-01'})

    today = timezone.localdate()
    assert _saved(scored_record) == (2, today)
    assert not Measurement.objects.filter(person=scored_record.person,
                                          measurement_date=date(2026, 9, 1)).exists()
    record = PatientRecord.objects.get(pk=scored_record.pk)
    assert 'ecog_assessment_date' not in (record.user_edited_fields or [])
    assert RecordRevision.objects.filter(
        patient_record=scored_record, field='ecog_assessment_date',
        old_value='2026-09-01', new_value=today.isoformat()).exists()
    assert _pair(refresh_patient_record(scored_record.person)) == (2, today)


def test_a_date_typed_for_an_earlier_score_gives_way_to_the_new_one(scored_record, staff):
    """A typed date belongs to the score it was typed for; history keeps it."""
    _patch(scored_record, staff, {'ecog_assessment_date': '2026-09-01'})
    _patch(scored_record, staff, {'ecog_performance_status': 2})

    today = timezone.localdate()
    assert _saved(scored_record) == (2, today)
    record = PatientRecord.objects.get(pk=scored_record.pk)
    assert 'ecog_assessment_date' not in (record.user_edited_fields or [])
    assert RecordRevision.objects.filter(
        patient_record=scored_record, field='ecog_assessment_date',
        old_value='2026-09-01', new_value=today.isoformat()).exists()


def test_clearing_the_score_clears_a_typed_date_too(scored_record, staff):
    _patch(scored_record, staff, {'ecog_assessment_date': '2026-09-01'})
    _patch(scored_record, staff, {'ecog_performance_status': None})

    assert _saved(scored_record) == (None, None)


def test_a_score_whose_fact_was_not_written_leaves_the_date(scored_record, staff, monkeypatch):
    from patient_portal.api.views import PatientRecordViewSet
    monkeypatch.setattr(PatientRecordViewSet, '_project_mapped_fields',
                        staticmethod(lambda *args, **kwargs: set()))

    _patch(scored_record, staff, {'ecog_performance_status': 1})

    assert _saved(scored_record) == (1, date(2026, 1, 1))
