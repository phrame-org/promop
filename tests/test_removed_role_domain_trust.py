"""Removing an account's only role must not make it an admin through a domain trust."""
import importlib
from datetime import timedelta

import pytest
from django.apps import apps
from django.utils import timezone
from rest_framework.test import APIClient

from omop_core.models import GroupAccess, OrgInvitation, OrgTrust, PatientGroup
from omop_core.services.access import get_admin_orgs
from patient_portal.models import Identity
from tests.factories import OrganizationFactory

pytestmark = pytest.mark.django_db


def account(email='person@example.test', **kwargs):
    return Identity.objects.create_user(email=email, password=None, email_verified_at=timezone.now(), **kwargs)


@pytest.fixture
def trusting():
    org = OrganizationFactory()
    OrgTrust.objects.create(granting_org=org, trusted_domain='example.test')
    return org


@pytest.mark.parametrize('role', ['patient', 'analyst', 'doctor', 'org_admin'])
def test_removing_the_only_role_gives_nothing(trusting, role):
    actor, org = account(), OrganizationFactory()
    grant = GroupAccess.objects.create(identity=actor, org=org, role=role)
    staff = APIClient()
    staff.force_authenticate(user=account('staff@elsewhere.test', is_staff=True))
    assert staff.delete(f'/api/orgs/{org.slug}/access/{grant.pk}/').status_code == 204
    # The stale copy and a fresh one agree.
    assert not get_admin_orgs(actor).exists()
    actor = Identity.objects.get(pk=actor.pk)
    assert not get_admin_orgs(actor).exists()
    client = APIClient()
    client.force_authenticate(user=actor)
    assert client.get(f'/api/orgs/{trusting.slug}/').status_code in {403, 404}


def test_a_group_role_and_a_deleted_organization_count(trusting):
    actor, org = account(), OrganizationFactory()
    group = PatientGroup.objects.create(name='Study', organization=org)
    GroupAccess.objects.create(identity=actor, group=group, role='doctor').delete()
    assert not get_admin_orgs(actor).exists()
    other = account('other@example.test')
    GroupAccess.objects.create(identity=other, org=org, role='patient')
    org.delete()
    assert not get_admin_orgs(other).exists()


def test_a_grant_the_save_signal_missed_is_recorded_when_it_is_removed(trusting):
    actor = account()
    GroupAccess.objects.bulk_create([GroupAccess(identity=actor, org=OrganizationFactory(), role='patient')])
    GroupAccess.objects.filter(identity=actor).delete()
    assert not get_admin_orgs(actor).exists()


def test_an_account_that_never_held_a_role_keeps_the_trust(trusting):
    assert set(get_admin_orgs(account())) == {trusting}


def test_a_professional_role_given_later_works_as_before(trusting):
    actor, org = account(), OrganizationFactory()
    GroupAccess.objects.create(identity=actor, org=org, role='patient').delete()
    GroupAccess.objects.create(identity=actor, org=org, role='doctor')
    assert set(get_admin_orgs(actor)) == {trusting}


@pytest.mark.parametrize('body', [
    {'email': 'new@example.test', 'password': 'Str0ng-Passphrase-77'},
    {'email': 'new@example.test', 'actor_iss': 'https://idp.example.test', 'actor_sub': 'abc'},
])
def test_a_trusted_app_patient_sign_up_is_never_an_admin(trusting, body):
    staff = APIClient()
    staff.force_authenticate(user=account('staff@elsewhere.test', is_staff=True))
    response = staff.post('/api/v1/patients/signup/', {'org': OrganizationFactory().slug, **body}, format='json')
    assert response.status_code in {200, 201}, response.data
    actor = Identity.objects.get(email='new@example.test')
    actor.mark_email_verified()
    assert not get_admin_orgs(actor).exists()


def test_the_migration_marks_grant_holders_and_accepted_invitations():
    holder, invited, pending, none = (account(f'{n}@example.test') for n in ('a', 'b', 'c', 'd'))
    org, now = OrganizationFactory(), timezone.now()
    GroupAccess.objects.bulk_create([GroupAccess(identity=holder, org=org, role='patient')])
    OrgInvitation.objects.create(org=org, email='B@example.test', token='t1', confirmed_at=now, expires_at=now)
    OrgInvitation.objects.create(org=org, email='c@example.test', token='t2', expires_at=now + timedelta(days=1))
    Identity.objects.update(has_held_role=False)
    migration = importlib.import_module('patient_portal.migrations.0035_identity_has_held_role')
    migration.mark_accounts_that_held_a_role(apps, None)
    assert set(Identity.objects.filter(has_held_role=True)) == {holder, invited}
