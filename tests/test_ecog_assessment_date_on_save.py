"""ECOG Assessment Date follows a direct edit of the ECOG score (#2988).

Derivation reads ``ecog_assessment_date`` from the fact behind the score. A
direct save projects the score as a fact dated ``as_of``, a dated result or
today and does not derive it back, so the save itself gives the record that
fact's date. A date typed by hand does not date the fact; it gives way and
stays in the history.

This is the cb-v2 back-merge of the fix merged on ``dev`` as #2995. The lane's
dated-result envelope makes an unchanged value an edit, so a repeated envelope
is an echo and writes no fact (#2995 review).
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
    ConceptFactory, MeasurementFactory, ObservationFactory, PatientRecordFactory,
    VocabularyFactory,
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
    response = client.patch(
        f'/api/v1/patient-records/{record.person_id}/', body, format='json')
    assert response.status_code == 200, response.data
    return response


def _form_patch(record, staff, body):
    client = APIClient()
    client.force_authenticate(staff)
    response = client.patch(
        f'/api/v1/patient-records/{record.person_id}/', body, format='json',
        HTTP_X_PATIENT_FORM='1')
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


def test_the_shared_form_dates_the_score_it_saves(scored_record, staff):
    """The federated editor writes through the shared-form PATCH."""
    response = _form_patch(scored_record, staff, {'ecog_performance_status': 1})

    today = timezone.localdate()
    assert _saved(scored_record) == (1, today)
    assert response.data['patient_info']['ecog_assessment_date'] == today.isoformat()


def test_the_shared_form_treats_a_repeated_dated_score_as_an_echo(
        scored_record, staff, monkeypatch):
    calls = []
    import omop_core.services.omop_projection as projection
    monkeypatch.setattr(projection, 'project_single_value',
                        lambda *args, **kwargs: calls.append(args) or True)

    _form_patch(scored_record, staff, {
        'ecog_performance_status': {'value': 3, 'date': '2026-01-01'}})

    assert _saved(scored_record) == (3, date(2026, 1, 1))
    assert calls == []
    record = PatientRecord.objects.get(pk=scored_record.pk)
    assert not ({'ecog_performance_status', 'ecog_assessment_date'}
                & set(record.user_edited_fields or ()))


def test_the_shared_form_records_the_ecog_date_it_sets(scored_record, staff):
    _form_patch(scored_record, staff, {'ecog_performance_status': 2})

    today = timezone.localdate()
    revision = RecordRevision.objects.get(
        patient_record=scored_record, field='ecog_assessment_date')
    assert (revision.old_value, revision.new_value) == ('2026-01-01', today.isoformat())


def test_a_repeated_dated_envelope_does_not_copy_an_imported_observation(
        ecog_concept, staff):
    """The day the editor shows can come from an Observation, not a Measurement."""
    record = PatientRecordFactory()
    ObservationFactory(
        person=record.person, observation_concept=ecog_concept,
        observation_date=date(2026, 1, 1), value_as_number=3,
        observation_source_value=ECOG_LOINC)
    record = refresh_patient_record(record.person)

    _form_patch(record, staff, {
        'ecog_performance_status': {'value': 3, 'date': '2026-01-01'}})

    assert _saved(record) == (3, date(2026, 1, 1))
    assert not Measurement.objects.filter(person=record.person).exists()


def test_the_shared_form_retries_a_pending_score_as_todays_reading(
        scored_record, staff, monkeypatch):
    calls = []
    import omop_core.services.omop_projection as projection
    monkeypatch.setattr(projection, 'project_single_value',
                        lambda *args, **kwargs: calls.append(args) or True)
    scored_record.user_edited_fields = [
        'ecog_performance_status', 'ecog_assessment_date']
    scored_record.save(update_fields=['user_edited_fields'])

    _form_patch(scored_record, staff, {'ecog_performance_status': 3})

    assert calls
    assert calls[0][1] == 'ecog_performance_status'
    assert _saved(scored_record) == (3, timezone.localdate())


def test_a_repeat_assessment_with_the_same_score_keeps_both_days(
        scored_record, staff):
    """A second assessment with the same score is not a date correction."""
    today = timezone.localdate()
    _form_patch(scored_record, staff, {'ecog_performance_status': 2})
    _form_patch(scored_record, staff, {
        'ecog_performance_status': {'value': 2, 'date': '2026-06-01'}})

    dates = set(Measurement.objects.filter(
        person=scored_record.person, value_as_number=2, is_erroneous=False,
    ).values_list('measurement_date', flat=True))
    assert dates == {today, date(2026, 6, 1)}
    assert _saved(scored_record) == (2, date(2026, 6, 1))


def test_the_shared_form_clears_the_day_with_the_score(scored_record, staff):
    _form_patch(scored_record, staff, {'ecog_performance_status': None})

    assert _saved(scored_record) == (None, None)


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


def test_a_repeated_dated_envelope_writes_no_fact(scored_record, staff, monkeypatch):
    """The editor autosaves the score and the day the record already shows."""
    calls = []
    import omop_core.services.omop_projection as projection
    monkeypatch.setattr(projection, 'project_single_value',
                        lambda *args, **kwargs: calls.append(args) or True)

    _patch(scored_record, staff, {
        'ecog_performance_status': {'value': 3, 'date': '2026-01-01'}})

    assert _saved(scored_record) == (3, date(2026, 1, 1))
    assert calls == []
    record = PatientRecord.objects.get(pk=scored_record.pk)
    assert not ({'ecog_performance_status', 'ecog_assessment_date'}
                & set(record.user_edited_fields or ()))
    assert not RecordRevision.objects.filter(
        patient_record=scored_record, field='ecog_assessment_date').exists()


def test_a_pending_day_alone_does_not_project_a_score_echo(
        scored_record, staff, monkeypatch):
    """A date-only edit is pending; an autosave of the score is still an echo."""
    calls = []
    import omop_core.services.omop_projection as projection
    monkeypatch.setattr(projection, 'project_single_value',
                        lambda *args, **kwargs: calls.append(args) or True)
    scored_record.user_edited_fields = ['ecog_assessment_date']
    scored_record.save(update_fields=['user_edited_fields'])

    _patch(scored_record, staff, {
        'ecog_performance_status': {'value': 3, 'date': '2026-01-01'}})

    assert calls == []
    assert _saved(scored_record) == (3, date(2026, 1, 1))


def test_a_pending_score_is_retried_not_treated_as_an_echo(
        scored_record, staff, monkeypatch):
    """A failed projection must be tried again, even with the same envelope."""
    calls = []
    import omop_core.services.omop_projection as projection
    monkeypatch.setattr(projection, 'project_single_value',
                        lambda *args, **kwargs: calls.append(args) or True)
    scored_record.user_edited_fields = ['ecog_performance_status']
    scored_record.save(update_fields=['user_edited_fields'])

    _patch(scored_record, staff, {
        'ecog_performance_status': {'value': 3, 'date': '2026-01-01'}})

    assert calls
    assert _saved(scored_record) == (3, date(2026, 1, 1))


def test_a_named_correction_is_not_treated_as_an_echo(scored_record, staff):
    """A fact_id names a specific result, so its ownership is still checked."""
    fact = Measurement.objects.get(
        person=scored_record.person, measurement_date=date(2026, 1, 1))
    client = APIClient()
    client.force_authenticate(staff)

    response = client.patch(
        f'/api/v1/patient-records/{scored_record.person_id}/',
        {'ecog_performance_status': {
            'value': 3, 'date': '2026-01-01', 'fact_id': fact.pk}},
        format='json')

    assert response.status_code == 400
    assert 'cannot be corrected' in str(response.data)


def test_a_new_result_date_moves_the_result(scored_record, staff):
    """A changed day is a date-only correction, not an echo."""
    _patch(scored_record, staff, {
        'ecog_performance_status': {'value': 3, 'date': '2026-02-01'}})

    assert _saved(scored_record) == (3, date(2026, 2, 1))
    assert Measurement.objects.filter(
        person=scored_record.person, measurement_date=date(2026, 2, 1),
        value_as_number=3).exists()


def test_a_dated_confirmation_takes_its_own_date(ecog_concept, staff):
    record = PatientRecordFactory()

    apply_patient_record_patch(
        record.person, record, {'ecog_performance_status': 1},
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

    apply_patient_record_patch(
        record.person, record, {'ecog_performance_status': 2},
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
    revisions = RecordRevision.objects.filter(
        patient_record=scored_record, field='ecog_assessment_date')
    assert revisions.count() == 1
    assert (revisions.get().old_value, revisions.get().new_value) == (
        '2026-01-01', today.isoformat())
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
                        staticmethod(lambda *args, **kwargs: (set(), {})))

    _patch(scored_record, staff, {'ecog_performance_status': 1})

    assert _saved(scored_record) == (1, date(2026, 1, 1))
