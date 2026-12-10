"""The FHIR upload keeps the time of day of an assessment Observation (#3167).

The assessment path (ECOG, Karnofsky, clinical TNM, sleep, smoking status,
RECIST response) parsed only the first ten characters of `effectiveDateTime`,
so every row sat at midnight. The questionnaire guard (#3012) orders a
same-day fact against an answer's submission moment, so a fabricated midnight
made an import measured after the answer lose to it.
"""
import datetime as dt
import json
from io import BytesIO

import pytest
from django.utils import timezone

from omop_core.models import Observation, PatientRecord
from tests.factories import ConceptFactory, DomainFactory, VocabularyFactory

pytestmark = pytest.mark.django_db

ECOG = '89247-1'


def _upload(request, *observations, family='EcogTime', code=ECOG):
    from rest_framework.test import APIClient

    from omop_core.services.concept_cache import concept_cache_clear
    from patient_portal.models import Identity
    from patient_portal.tests import _make_vocab_fixtures

    concept_cache_clear()
    request.addfinalizer(concept_cache_clear)
    if not ConceptFactory._meta.model.objects.filter(concept_code=ECOG).exists():
        _make_vocab_fixtures()
        ConceptFactory(concept_code=ECOG, concept_name='ECOG Performance Status score',
                       vocabulary=VocabularyFactory(vocabulary_id='LOINC', vocabulary_name='LOINC'),
                       domain=DomainFactory(domain_id='Observation', domain_name='Observation'))
    client = APIClient()
    client.force_authenticate(Identity.objects.get_or_create(
        email='ecog-time@example.test', defaults={'is_staff': True, 'is_superuser': True})[0])
    patient = {'resourceType': 'Patient', 'id': f'{family}-test',
               'name': [{'family': family, 'given': ['Test']}],
               'gender': 'female', 'birthDate': '1975-01-01'}
    entries = [{'resource': patient}]
    for index, (when, score) in enumerate(observations):
        resource = {'resourceType': 'Observation', 'id': f'obs-ecog-{index}', 'status': 'final',
                    'subject': {'reference': f'Patient/{family}-test'},
                    'code': {'coding': [{'system': 'http://loinc.org', 'code': code}],
                             'text': 'ECOG Performance Status' if code == ECOG else code},
                    **when}
        if isinstance(score, dict):
            resource.update(score)
        elif score is None:
            resource['dataAbsentReason'] = {'coding': [{
                'system': 'http://terminology.hl7.org/CodeSystem/data-absent-reason',
                'code': 'asked-unknown'}]}
        else:
            resource['valueInteger'] = score
        entries.append({'resource': resource})
    payload = BytesIO(json.dumps(
        {'resourceType': 'Bundle', 'type': 'collection', 'entry': entries}).encode())
    payload.name = 'ecog-time.json'
    response = client.post('/api/v1/patient-records/upload_fhir/', {'file': payload},
                           format='multipart')
    assert response.status_code in (200, 201), response.data
    person = PatientRecord.objects.get(person__family_name=family).person
    return list(Observation.objects.filter(person=person, observation_source_value=code))


@pytest.mark.parametrize('when', [
    {'effectiveDateTime': '2024-01-15T15:30:00+00:00'},
    {'effectivePeriod': {'start': '2024-01-15T15:30:00Z', 'end': '2024-01-15T16:00:00Z'}},
], ids=['effectiveDateTime', 'effectivePeriod'])
def test_a_full_timestamp_keeps_its_time_of_day(request, when):
    row, = _upload(request, (when, 2))

    assert row.observation_date == dt.date(2024, 1, 15)
    assert row.observation_datetime == dt.datetime(2024, 1, 15, 15, 30, tzinfo=dt.timezone.utc)


def test_an_offset_timestamp_is_dated_by_its_own_day(request):
    """The day is the one the resource states, as `[:10]` read it before."""
    row, = _upload(request, ({'effectiveDateTime': '2024-01-15T23:30:00-05:00'}, 1))

    assert row.observation_date == dt.date(2024, 1, 15)
    assert row.observation_datetime == dt.datetime(2024, 1, 16, 4, 30, tzinfo=dt.timezone.utc)


@pytest.mark.parametrize('value', ['2024-01-15', '20240115'], ids=['extended', 'compact'])
def test_a_date_only_value_is_midnight_of_its_day(request, value):
    row, = _upload(request, ({'effectiveDateTime': value}, 1))

    assert row.observation_date == dt.date(2024, 1, 15)
    assert row.observation_datetime == timezone.make_aware(dt.datetime(2024, 1, 15))


@pytest.mark.parametrize('value', ['2024-01-15 15:30', '2024-01-15T25:99:00'])
def test_a_time_that_cannot_be_read_keeps_the_day_as_before(request, value):
    row, = _upload(request, ({'effectiveDateTime': value}, 1))

    assert row.observation_date == dt.date(2024, 1, 15)
    assert row.observation_datetime == timezone.make_aware(dt.datetime(2024, 1, 15))


def test_an_assessment_measured_after_a_same_day_answer_holds_it_back(request):
    """The point of the moment (#3012): an answer given at 10:00 does not
    override an assessment measured at 15:00 that day. `effectivePeriod` is
    read only by this loop, so its Observation is the one fact the witness
    sees; at a fabricated midnight the answer won."""
    from omop_core.services.omop_projection import projection_for_descriptor
    from omop_core.services.write_descriptor import build_writable_field_descriptor
    from patient_portal import survey_record_mapping as srm

    _upload(request, ({'effectivePeriod': {'start': '2024-01-15T15:00:00Z'}}, 2))
    record = PatientRecord.objects.get(person__family_name='EcogTime')
    field = 'ecog_performance_status'
    projection = projection_for_descriptor(build_writable_field_descriptor()[field])
    answered = dt.datetime(2024, 1, 15, 10, 0, tzinfo=dt.timezone.utc)

    held_back = srm._newer_fields(
        {field: 1}, {field: projection}, srm._answer_groups({'record': []}),
        record.person, record, answered.date(), answered)

    assert field in held_back


@pytest.mark.parametrize('period', [None, '2024-01-15'], ids=['null', 'string'])
def test_a_malformed_period_skips_its_resource_not_the_patient(request, period):
    """`effectivePeriod` is upload input: a null or a string in place of the
    object skips that one assessment; the patient's other rows are written."""
    rows = _upload(request, ({'effectivePeriod': period}, 4),
                   ({'effectiveDateTime': '2024-01-16T08:00:00+00:00'}, 1))

    row, = rows
    assert (row.observation_date, row.value_as_number) == (dt.date(2024, 1, 16), 1)


@pytest.mark.parametrize('later_first', [True, False])
def test_the_first_assessment_of_a_day_in_a_bundle_still_stands(request, later_first):
    """De-duplication is unchanged: one row per concept, source and day, the
    bundle's first, whatever its time."""
    later = ({'effectiveDateTime': '2024-01-15T16:00:00+00:00'}, 3)
    earlier = ({'effectiveDateTime': '2024-01-15T09:00:00+00:00'}, 1)
    first, second = (later, earlier) if later_first else (earlier, later)

    row, = _upload(request, first, second)

    assert row.value_as_number == first[1]


def test_a_row_stored_at_midnight_stands_on_a_timed_reupload(request):
    """A row stored for the day by an earlier upload stands, with its midnight."""
    _upload(request, ({'effectiveDateTime': '2024-01-15'}, 1))

    row, = _upload(request, ({'effectiveDateTime': '2024-01-15T15:00:00+00:00'}, 4))

    assert row.value_as_number == 1
    assert row.observation_datetime == timezone.make_aware(dt.datetime(2024, 1, 15))
