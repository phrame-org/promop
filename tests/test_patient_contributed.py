"""The "P" mark: which values are the patient's own entry (#3009)."""
import pytest
from rest_framework.test import APIClient

from omop_core.models import RecordRevision
from omop_core.services.patient_contributed import patient_contributed_fields
from patient_portal.models import Identity, PatientUser
from tests.factories import ConceptFactory, PatientRecordFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(settings):
    settings.CELERY_BROKER_URL = ''
    ConceptFactory(concept_id=32865, concept_code='patient-report-type')
    record = PatientRecordFactory()
    patient = Identity.objects.create_user(email='p@example.test')
    PatientUser.objects.create(identity=patient, person=record.person)
    clinician = Identity.objects.create_user(email='c@example.test', is_staff=True)
    return record, patient, clinician


def _client(identity):
    client = APIClient()
    client.force_authenticate(identity)
    return client


def _rev(record, identity, field, new, old=None, source='', pk=None):
    return RecordRevision.objects.create(
        patient_record=record, changed_by=str(identity.pk) if identity else 'system',
        field=field, old_value=old, new_value=new, source=source)


def test_the_patients_edit_is_flagged(world):
    record, patient, _ = world
    record.refresh_from_db()
    _rev(record, patient, 'city', 'Springfield')
    record.city = 'Springfield'
    record.save(update_fields=['city'])
    assert patient_contributed_fields(record) == ['city']


def test_a_later_clinician_edit_clears_the_mark(world):
    record, patient, clinician = world
    record.city = 'Shelbyville'
    record.save(update_fields=['city'])
    _rev(record, patient, 'city', 'Springfield')
    _rev(record, clinician, 'city', 'Shelbyville')
    assert patient_contributed_fields(record) == []


def test_a_source_derived_value_that_replaced_it_clears_the_mark(world):
    record, patient, _ = world
    _rev(record, patient, 'city', 'Springfield')
    record.city = 'Capital City'      # derivation rewrote it; no revision
    record.save(update_fields=['city'])
    assert patient_contributed_fields(record) == []


def test_a_professional_confirming_a_proposal_is_not_the_patients(world):
    record, patient, _ = world
    record.city = 'Springfield'
    record.save(update_fields=['city'])
    _rev(record, patient, 'city', 'Springfield', source=RecordRevision.SOURCE_CONFIRMED_FROM_PROPOSAL)
    assert patient_contributed_fields(record) == []


def test_a_cleared_value_and_system_revisions_are_not_flagged(world):
    record, patient, _ = world
    _rev(record, patient, 'city', None)
    _rev(record, None, 'region', 'X')
    record.region = 'X'
    record.save(update_fields=['region'])
    assert patient_contributed_fields(record) == []


def test_numbers_compare_numerically(world):
    record, patient, _ = world
    record.weight = 70
    record.save(update_fields=['weight'])
    _rev(record, patient, 'weight', '70.0')
    assert patient_contributed_fields(record) == ['weight']


def test_a_created_field_is_named_with_its_prefix(world):
    record, patient, _ = world
    record.custom_fields = {'mood': 'good'}
    record.save(update_fields=['custom_fields'])
    _rev(record, patient, 'custom_fields.mood', 'good')
    assert patient_contributed_fields(record) == ['custom_fields.mood']


def test_a_record_with_no_linked_account_has_none():
    record = PatientRecordFactory()
    assert patient_contributed_fields(record) == []


def test_it_costs_two_queries(world):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    record, patient, _ = world
    for n in range(5):
        _rev(record, patient, f'f{n}', 'x')
    with CaptureQueriesContext(connection) as queries:
        patient_contributed_fields(record)
    assert len(queries) == 2


def test_the_record_read_carries_it_after_the_patient_saves(world):
    record, patient, clinician = world
    client = _client(patient)
    response = client.patch('/api/patient-info/me/', {'city': 'Springfield'}, format='json')
    assert response.status_code == 200, response.data
    assert 'city' in client.get('/api/patient-info/me/').data['patient_info']['patient_contributed_fields']
    # A clinician reading it sees the same names, and a clinician's own edit takes it off.
    staff = _client(clinician)
    assert 'city' in staff.get(f'/api/v1/patient-records/{record.person_id}/').data['patient_info']['patient_contributed_fields']
    assert staff.patch(f'/api/v1/patient-records/{record.person_id}/', {'city': 'Ogdenville'},
                       format='json').status_code == 200
    assert 'city' not in staff.get(f'/api/v1/patient-records/{record.person_id}/').data['patient_info']['patient_contributed_fields']
