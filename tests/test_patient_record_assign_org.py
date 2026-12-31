"""Assigning a patient record to an organization (GET/POST patient-records/<id>/organization/)."""
import pytest
from rest_framework.test import APIClient

from omop_core.models import GroupAccess
from patient_portal.models import Identity, PatientUser
from tests.factories import OrganizationFactory, PatientRecordFactory

pytestmark = pytest.mark.django_db


def _client(identity):
    c = APIClient()
    c.force_login(identity)
    return c


def _url(record):
    return f'/api/v1/patient-records/{record.person_id}/organization/'


def test_doctor_assigns_to_a_visible_org():
    a, b = OrganizationFactory(), OrganizationFactory()
    record = PatientRecordFactory(organization=a)
    doc = Identity.objects.create_user(email='doc@example.test')
    GroupAccess.objects.create(identity=doc, org=a, role='doctor')
    GroupAccess.objects.create(identity=doc, org=b, role='doctor')
    c = _client(doc)
    got = c.get(_url(record))
    assert got.status_code == 200
    assert got.data['organization']['slug'] == a.slug
    assert {o['slug'] for o in got.data['options']} >= {a.slug, b.slug}
    r = c.patch(_url(record), {'organization': b.slug}, format='json')
    assert r.status_code == 200, r.content
    record.refresh_from_db()
    assert record.organization_id == b.pk


def test_cannot_assign_to_an_org_the_caller_cannot_see():
    a, other = OrganizationFactory(), OrganizationFactory()
    record = PatientRecordFactory(organization=a)
    doc = Identity.objects.create_user(email='doc2@example.test')
    GroupAccess.objects.create(identity=doc, org=a, role='doctor')
    r = _client(doc).patch(_url(record), {'organization': other.slug}, format='json')
    assert r.status_code == 403
    record.refresh_from_db()
    assert record.organization_id == a.pk


def test_staff_may_assign_anywhere_and_bad_body_is_400():
    a, b = OrganizationFactory(), OrganizationFactory()
    record = PatientRecordFactory(organization=a)
    staff = Identity.objects.create_user(email='s@example.test', is_staff=True)
    c = _client(staff)
    assert c.patch(_url(record), {}, format='json').status_code == 400
    assert c.patch(_url(record), {'organization': b.slug}, format='json').status_code == 200


def test_patient_cannot_assign_own_record():
    a, b = OrganizationFactory(), OrganizationFactory()
    record = PatientRecordFactory(organization=a)
    me = Identity.objects.create_user(email='me@example.test')
    PatientUser.objects.create(identity=me, person=record.person)
    GroupAccess.objects.create(identity=me, org=b, role='doctor')
    r = _client(me).patch(_url(record), {'organization': b.slug}, format='json')
    assert r.status_code == 403
