"""A role in one organization opens nothing in another.

Access is computed from the account's own grants, trusts and patient link; a
request never chooses an organization. The first half asks every readable API
route for another organization's patient, so a route added later is covered
without being listed here. The second half is the writes that name a patient
in the request body.
"""
import datetime
import re

import pytest
from django.core.cache import cache
from django.urls import URLResolver, get_resolver
from django.utils import timezone
from rest_framework.test import APIClient

from omop_core.models import (
    GroupAccess, Organization, OrgInvitation, OrgTrust, PatientDocument, PatientRecord, PatientTrialEnrollment,
    Person, SourceCodeResolveRun,
)
from omop_oncology.models import Episode, EpisodeEvent
from patient_portal.models import Identity, PatientInvitation, PatientMessage, PatientUser
from tests.factories import (
    ConceptFactory, ConditionOccurrenceFactory, DrugExposureFactory, MeasurementFactory, ObservationFactory,
    OrganizationFactory, PatientRecordFactory,
)

pytestmark = pytest.mark.django_db

MARK = 'zzforeign'
V1 = '/api/v1'


def _client(identity):
    client = APIClient(raise_request_exception=False)
    client.force_authenticate(identity)
    return client


def _account(name, *grants):
    identity = Identity.objects.create_user(email=f'{name}@home.test', name=name)
    for org, role in grants:
        GroupAccess.objects.create(identity=identity, org=org, role=role)
    return identity


class World:
    """``home`` and ``demo``, where the callers have roles, and ``away``, where they have none."""

    def __init__(self):
        self.home = OrganizationFactory(name='Home', slug='home')
        self.demo = OrganizationFactory(name='Demo', slug='demo-org', allows_patient_signup=True)
        self.away = OrganizationFactory(name='Away', slug='away')
        self.own = PatientRecordFactory(organization=self.home)
        self.record = PatientRecordFactory(organization=self.away)
        self.person = self.record.person
        Person.objects.filter(pk=self.person.pk).update(
            given_name=f'{MARK}-given', family_name=f'{MARK}-family', email=f'{MARK}@away.test')
        self.account = Identity.objects.create_user(email=f'{MARK}@away.test', name=f'{MARK}-account')
        self.link = PatientUser.objects.create(identity=self.account, person=self.person)
        self.message = PatientMessage.objects.create(
            patient_user=self.link, sender=self.account, sender_is_patient=True,
            subject=f'{MARK}-subject', message=f'{MARK}-message')

    def actor(self, name):
        if name == 'demo doctor':
            return _account('demo-doctor', (self.demo, 'doctor'))
        if name == 'no role':
            return _account('no-role')
        if name == 'patient':
            identity = _account('patient', (self.home, 'patient'))
            PatientUser.objects.create(identity=identity, person=self.own.person)
            return identity
        return _account(name, (self.home, name))


@pytest.fixture
def world():
    return World()


ACTORS = ['demo doctor', 'doctor', 'org_admin', 'analyst', 'patient', 'no role']


def _routes(resolver=None, prefix=''):
    for pattern in (resolver or get_resolver()).url_patterns:
        route = prefix + str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            yield from _routes(pattern, route)
        else:
            yield route


def _urls(world, rows):
    """Every /api/ route, with the other organization's ids in its placeholders."""
    def value(name, route):
        if 'slug' in name:
            return world.away.slug
        if 'person' in name:
            return str(world.person.pk)
        if name in ('pk', 'id'):
            return str(next((pk for part, pk in rows.items() if f'/{part}/' in route), world.person.pk))
        return '1'

    urls = set()
    for route in _routes():
        route = re.sub(r'\\Z|[\^$]', '', route).replace('\\.', '.')
        if not route.startswith('api/') or 'format' in route:
            continue
        url = re.sub(r'\(\?P<(\w+)>(?:[^()]|\([^()]*\))*\)|<(?:\w+:)?(\w+)>',
                     lambda m: value(m.group(1) or m.group(2), route), route)
        urls.add('/' + url.replace('/?', '/').replace('\\', '').replace('?', ''))
    return sorted(urls)


@pytest.mark.parametrize('name', ACTORS)
def test_no_route_reads_another_organizations_patient(world, name):
    person = world.person
    concept = ConceptFactory()
    Episode.objects.create(
        episode_id=991, person=person, episode_concept=concept, episode_object_concept=concept,
        episode_type_concept=concept, episode_start_date=datetime.date(2024, 1, 1),
        episode_source_value=f'{MARK}-episode')
    PatientInvitation.objects.create(
        person=person, email=f'{MARK}@away.test', token='a' * 64, invited_by=world.account,
        expires_at=timezone.now() + timezone.timedelta(days=3))
    rows = {
        'measurements': MeasurementFactory(person=person, measurement_source_value=f'{MARK}-m').pk,
        'observations': ObservationFactory(person=person, observation_source_value=f'{MARK}-o').pk,
        'conditions': ConditionOccurrenceFactory(person=person, condition_source_value=f'{MARK}-c').pk,
        'drug-exposures': DrugExposureFactory(person=person, drug_source_value=f'{MARK}-d').pk,
        'documents': PatientDocument.objects.create(person=person, title=f'{MARK}-document').pk,
        'trial-enrollments': PatientTrialEnrollment.objects.create(person=person, trial_id=f'{MARK}-trial').pk,
        'messages': world.message.pk,
        'episodes': 991,
    }
    urls = _urls(world, rows)
    assert f'{V1}/messages/{world.message.pk}/' in urls and f'{V1}/patient-records/{person.pk}/' in urls

    client = _client(world.actor(name))
    found = []
    for url in urls:
        response = client.get(url, {'person_id': person.pk})
        cache.clear()  # no throttle, and no answer kept for the next route
        body = b''.join(response.streaming_content) if response.streaming else response.content
        if response.status_code < 400 and MARK in body.decode('utf-8', 'replace').lower():
            found.append(url)
    assert found == []


def test_the_sweep_sees_what_a_reader_of_the_patient_sees(world):
    """The marker is in the answers, so an empty sweep means refused, not unmarked."""
    client = _client(_account('away-doctor', (world.away, 'doctor')))
    for url in (f'{V1}/messages/', f'{V1}/patient-records/{world.person.pk}/'):
        assert MARK in client.get(url).content.decode().lower(), url


# -- messages ---------------------------------------------------------------

@pytest.mark.parametrize('name', ACTORS)
def test_messages_are_read_and_marked_only_by_someone_who_reaches_the_patient(world, name):
    client = _client(world.actor(name))
    assert client.get(f'{V1}/messages/').data['results'] == []
    assert client.get(f'{V1}/messages/{world.message.pk}/').status_code == 404
    assert client.patch(f'{V1}/messages/{world.message.pk}/mark-read/').status_code == 404
    world.message.refresh_from_db()
    assert world.message.read_at is None


def test_messages_of_an_own_patient_are_still_read(world):
    for role in ('doctor', 'org_admin'):
        client = _client(_account(f'away-{role}', (world.away, role)))
        assert [m['id'] for m in client.get(f'{V1}/messages/').data['results']] == [world.message.pk]
        assert client.get(f'{V1}/messages/{world.message.pk}/').status_code == 200


def test_a_trust_admin_and_staff_read_the_messages(world):
    OrgTrust.objects.create(granting_org=world.away, trusted_org=world.home)
    staff = Identity.objects.create_user(email='staff@home.test', is_staff=True)
    for identity in (world.actor('doctor'), staff):
        assert len(_client(identity).get(f'{V1}/messages/').data['results']) == 1


def test_an_analyst_of_the_same_organization_reads_no_message(world):
    client = _client(_account('away-analyst', (world.away, 'analyst')))
    assert client.get(f'{V1}/messages/').data['results'] == []


def test_no_message_to_a_patient_in_no_organization(world):
    PatientRecord.objects.filter(pk=world.record.pk).update(organization=None)
    body = {'patient_user': world.link.pk, 'subject': 's', 'message': 'm'}
    for name in ('org_admin', 'doctor', 'no role'):
        assert _client(world.actor(name)).post(f'{V1}/messages/', body, format='json').status_code == 403
    assert PatientMessage.objects.count() == 1


# -- documents and trial enrollments ------------------------------------------

DOCUMENT = {'doc_type': 'OTHER', 'title': 't'}


@pytest.mark.parametrize('path,body,model', [
    ('documents', DOCUMENT, PatientDocument),
    ('trial-enrollments', {'trial_id': 'T1'}, PatientTrialEnrollment),
])
def test_a_row_is_filed_only_on_a_patient_the_caller_may_write(world, path, body, model):
    client = _client(world.actor('org_admin'))
    refused = client.post(f'{V1}/{path}/', {**body, 'person': world.person.pk}, format='json')
    assert refused.status_code == 403, refused.content
    assert not model.objects.exists()
    made = client.post(f'{V1}/{path}/', {**body, 'person': world.own.person.pk}, format='json')
    assert made.status_code == 201, made.content


def test_a_document_cannot_be_moved_to_another_patient(world):
    document = PatientDocument.objects.create(person=world.own.person, title='mine')
    client = _client(world.actor('patient'))
    url = f'{V1}/documents/{document.pk}/'
    assert client.patch(url, {'person': world.person.pk}, format='json').status_code == 400
    assert client.patch(url, {'person': world.own.person.pk, 'title': 'renamed'}, format='json').status_code == 200
    document.refresh_from_db()
    assert (document.person_id, document.title) == (world.own.person.pk, 'renamed')


# -- episode events -----------------------------------------------------------

def test_an_episode_event_cannot_be_moved_to_another_patients_episode(world):
    concept = ConceptFactory()
    for episode_id, person in ((1, world.own.person), (2, world.person)):
        Episode.objects.create(
            episode_id=episode_id, person=person, episode_concept=concept, episode_object_concept=concept,
            episode_type_concept=concept, episode_start_date=datetime.date(2024, 1, 1))
    event = EpisodeEvent.objects.create(episode_id=1, event_id=5, episode_event_field_concept=concept)
    response = _client(world.actor('patient')).patch(
        f'{V1}/episode-events/{event.pk}/', {'episode_id': 2}, format='json')
    assert response.status_code == 403, response.content
    event.refresh_from_db()
    assert event.episode_id == 1


# -- source-code resolution -----------------------------------------------------

def test_bulk_resolve_takes_only_reachable_patients(world):
    client = _client(world.actor('org_admin'))
    url = f'{V1}/patient-records/bulk-resolve-source-codes/'
    for ids in ([world.person.pk], [world.own.person.pk, world.person.pk], [987654321]):
        assert client.post(url, {'person_ids': ids}, format='json').status_code == 403
    assert not SourceCodeResolveRun.objects.exists()
    assert client.post(url, {'person_ids': [world.own.person.pk]}, format='json').status_code == 202


# -- invitations ----------------------------------------------------------------

def _invite(client, org, person):
    return client.post(f'{V1}/orgs/{org.slug}/invite/', {
        'email': 'invitee@home.test', 'role': 'patient', 'person_id': person.pk}, format='json')


def test_an_invitation_cannot_link_another_organizations_patient(world):
    PatientUser.objects.all().delete()
    client = _client(world.actor('org_admin'))
    refused, unknown = _invite(client, world.home, world.person), client.post(
        f'{V1}/orgs/home/invite/', {'email': 'x@home.test', 'role': 'patient', 'person_id': 987654321}, format='json')
    assert refused.status_code == unknown.status_code == 404
    assert not OrgInvitation.objects.exists()
    assert _invite(client, world.home, world.own.person).status_code == 201


def test_an_invitation_already_sent_is_checked_when_accepted(world):
    PatientUser.objects.all().delete()
    invitation = OrgInvitation.objects.create(
        org=world.home, email='invitee@home.test', role='patient', token='b' * 64, person=world.person,
        invited_by=world.actor('org_admin'), expires_at=timezone.now() + timezone.timedelta(days=3))

    def accept():
        return APIClient().post(f'{V1}/orgs/confirm-invitation/', {
            'token': invitation.token, 'password': 'Long-Enough-92!x'}, format='json')

    assert accept().status_code == 400
    assert not PatientUser.objects.exists()
    invitation.person = world.own.person
    invitation.save()
    assert accept().status_code == 200
    assert PatientUser.objects.get().person_id == world.own.person.pk


# -- assigning an organization ----------------------------------------------------

def test_a_record_is_not_moved_to_an_organization_that_only_shares_counts(world):
    Organization.objects.filter(pk=world.away.pk).update(allows_public_aggregated_data=True)
    OrgTrust.objects.create(granting_org=world.away, trusted_org=world.demo)
    demo_patient = PatientRecordFactory(organization=world.demo)
    for name, record, slug in (('doctor', world.own, 'home'), ('demo doctor', demo_patient, 'demo-org')):
        client = APIClient()
        client.force_login(world.actor(name))  # the action wants a signed-in session
        url = f'{V1}/patient-records/{record.person_id}/organization/'
        assert [o['slug'] for o in client.get(url).data['options']] == [slug]
        assert client.patch(url, {'organization': 'away'}, format='json').status_code == 403
        record.refresh_from_db()
        assert record.organization.slug == slug
