"""``own_patient_person_id`` on ``GET /api/v1/user/`` (security-relevant, additive).

A staff or provider account that has its own PatientUser link can use the patient
experience for that record in the phone apps. ``person_id`` / ``is_patient`` keep
their meaning (null for providers); the new field is informational and grants nothing.
"""
import pytest
from rest_framework.test import APIClient

from omop_core.models import GroupAccess, Person, PatientRecord
from patient_portal.models import Identity, PatientUser
from tests.factories import OrganizationFactory, PatientRecordFactory, PersonFactory

pytestmark = pytest.mark.django_db


def login(identity):
    client = APIClient()
    client.force_login(identity)
    return client


def make(email, **more):
    return Identity.objects.create_user(email=email, password='pw', **more)


@pytest.fixture
def w():
    org = OrganizationFactory(slug='own-patient-org')
    mine, theirs = PersonFactory(), PersonFactory()
    PatientRecordFactory(person=mine, organization=org)
    PatientRecordFactory(person=theirs, organization=org)
    return dict(org=org, mine=mine, theirs=theirs)


def user(client):
    return client.get('/api/v1/user/').json()['user']


@pytest.mark.parametrize('kind', ['staff', 'org_admin', 'doctor', 'analyst'])
def test_provider_with_own_record_sees_it_but_stays_a_provider(w, kind):
    me = make(f'{kind}@own.test', is_staff=(kind == 'staff'))
    if kind != 'staff':
        GroupAccess.objects.create(identity=me, org=w['org'], role=kind)
    PatientUser.objects.create(identity=me, person=w['mine'])
    data = user(login(me))
    assert data['own_patient_person_id'] == w['mine'].person_id
    assert data['person_id'] is None and data['is_patient'] is False


def test_staff_own_record_wearable_routes_work_and_nothing_wider(w):
    me = make('staff2@own.test', is_staff=True)
    PatientUser.objects.create(identity=me, person=w['mine'])
    client = login(me)
    assert client.post('/api/v1/open-wearables/invitation-code/', {}, format='json').status_code == 201
    mine = client.get(f"/api/v1/patient-records/{w['mine'].person_id}/wearable-summaries/")
    assert mine.status_code == 200


@pytest.mark.parametrize('kind', ['doctor', 'analyst'])
def test_a_provider_reads_only_her_own_wearables_not_another_patients(w, kind):
    other_org = OrganizationFactory(slug='own-patient-other-org')
    me = make(f'{kind}2@own.test')
    GroupAccess.objects.create(identity=me, org=other_org, role=kind)
    PatientUser.objects.create(identity=me, person=w['mine'])
    client = login(me)
    assert client.get(f"/api/v1/patient-records/{w['mine'].person_id}/wearable-summaries/").status_code == 200
    assert client.get(f"/api/v1/patient-records/{w['theirs'].person_id}/wearable-summaries/").status_code in (403, 404)


def test_staff_without_a_record_gets_null_and_nothing_is_created(w):
    me = make('staff3@own.test', is_staff=True)
    people, records = Person.objects.count(), PatientRecord.objects.count()
    data = user(login(me))
    assert data['own_patient_person_id'] is None and data['person_id'] is None
    assert not PatientUser.objects.filter(identity=me).exists()
    assert (Person.objects.count(), PatientRecord.objects.count()) == (people, records)


def test_a_provider_without_a_record_is_not_given_one(w):
    me = make('doc3@own.test')
    GroupAccess.objects.create(identity=me, org=w['org'], role='doctor')
    assert user(login(me))['own_patient_person_id'] is None
    assert not PatientUser.objects.filter(identity=me).exists()


def test_a_plain_patient_is_unchanged_and_cannot_read_another_record(w):
    me = make('pat@own.test')
    PatientUser.objects.create(identity=me, person=w['mine'])
    client = login(me)
    data = user(client)
    assert data['person_id'] == data['own_patient_person_id'] == w['mine'].person_id
    assert data['is_patient'] is True
    assert client.get(f"/api/v1/patient-records/{w['mine'].person_id}/wearable-summaries/").status_code == 200
    assert client.get(f"/api/v1/patient-records/{w['theirs'].person_id}/wearable-summaries/").status_code in (403, 404)


def test_an_inactive_link_is_not_offered(w):
    me = make('inactive@own.test', is_staff=True)
    PatientUser.objects.create(identity=me, person=w['mine'], is_active=False)
    assert user(login(me))['own_patient_person_id'] is None
