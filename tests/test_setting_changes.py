"""The log of changes to organization settings and access (#3489)."""
import json

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command
from django.db import DatabaseError, OperationalError, connection, transaction
from django.test import Client, RequestFactory
from django.urls import reverse
from rest_framework.test import APIClient

from omop_core.models import GroupAccess, Organization, OrgTrust
from patient_portal import setting_changes
from patient_portal.models import Identity, SettingChange

pytestmark = pytest.mark.django_db


@pytest.fixture
def org():
    return Organization.objects.create(name='Clinic', slug='clinic')


@pytest.fixture
def staff():
    return Identity.objects.create_user('staff@example.org', 'a-long-password-1', is_staff=True)


@pytest.fixture
def mark():
    """The changes logged since the test's own setup."""
    last = SettingChange.objects.order_by('-id').values_list('id', flat=True).first() or 0
    return lambda: list(SettingChange.objects.filter(id__gt=last).order_by('id'))


def raw(sql, params=None):
    """Runs SQL as somebody at a database prompt would: promop adds nothing."""
    connection.ensure_connection()
    with connection.connection.cursor() as cursor:
        cursor.execute("SELECT set_config('promop.change_context', '', true)")
        cursor.execute(sql, params)


def test_an_api_change_says_what_changed_and_who_did_it(org, staff, mark):
    client = APIClient(REMOTE_ADDR='203.0.113.9')
    client.force_login(staff)
    url = f'/api/v1/orgs/{org.slug}/'
    assert client.patch(url, {'allows_patient_signup': True, 'name': 'Clinic'}, format='json').status_code == 200
    [change] = mark()
    assert (change.action, change.table_name) == ('changed', 'organization')
    assert (change.organization_id, change.organization_slug) == (org.pk, 'clinic')
    assert change.old_values == {'allows_patient_signup': False}
    assert change.new_values == {'allows_patient_signup': True}
    assert (change.actor_id, change.actor_email) == (str(staff.pk), 'staff@example.org')
    assert (change.source, change.ip_address) == (f'PATCH {url}', '203.0.113.9')
    # Turning it off is a change too; saving the same value again is not.
    client.patch(url, {'allows_patient_signup': False}, format='json')
    client.patch(url, {'allows_patient_signup': False}, format='json')
    assert [c.new_values for c in mark()[1:]] == [{'allows_patient_signup': False}]


def test_an_account_known_only_to_the_view_is_named(org, staff, mark):
    """A token is authenticated inside the view, after every middleware."""
    client = APIClient()
    client.force_authenticate(user=staff)
    client.patch(f'/api/v1/orgs/{org.slug}/', {'is_active': False}, format='json')
    assert [(c.actor_email, c.new_values) for c in mark()] == [('staff@example.org', {'is_active': False})]


def test_trusts(org, staff, mark):
    client = APIClient()
    client.force_login(staff)
    other = Organization.objects.create(name='Lab', slug='lab')
    made = client.post(f'/api/v1/orgs/{org.slug}/trusts/', {'trusted_domain': 'example.org'}, format='json')
    client.delete(f'/api/v1/orgs/{org.slug}/trusts/{made.data["id"]}/')
    OrgTrust.objects.create(granting_org=org, trusted_org=other)
    added, removed, by_org = mark()[1:]
    assert (added.action, added.organization_slug) == ('added', 'clinic')
    assert added.new_values['trusted_domain'] == 'example.org'
    assert (removed.action, removed.old_values['trusted_domain']) == ('removed', 'example.org')
    assert by_org.new_values['trusted_org_id'] == other.pk


def test_professional_grants_are_logged_and_patient_grants_are_not(org, mark):
    person = Identity.objects.create_user('someone@example.org')
    GroupAccess.objects.create(identity=person, org=org, role='patient')
    assert mark() == []
    grant = GroupAccess.objects.create(identity=person, org=org, role='doctor')
    grant.role = 'org_admin'
    grant.save()
    person.delete()
    added, changed, removed = mark()
    assert (added.account_email, added.new_values['role']) == ('someone@example.org', 'doctor')
    assert (changed.old_values['role'], changed.new_values['role']) == ('doctor', 'org_admin')
    assert (removed.action, removed.old_values['role'], removed.account_id) == ('removed', 'org_admin', added.account_id)


def test_a_patient_grant_made_professional_is_logged(org, mark):
    person = Identity.objects.create_user('someone@example.org')
    GroupAccess.objects.create(identity=person, org=org, role='patient')
    GroupAccess.objects.filter(identity=person).update(role='doctor')
    assert [(c.old_values['role'], c.new_values['role']) for c in mark()] == [('patient', 'doctor')]


def test_staff_accounts(mark):
    member = Identity.objects.create_user('member@example.org')
    member.name = 'New name'
    member.save()
    assert mark() == []
    member.is_staff = True
    member.set_password('another-long-password')
    member.save()
    member.name = 'Newer name'
    member.save()
    [change] = mark()
    assert (change.account_email, change.new_values) == ('member@example.org', {'is_staff': True})
    assert 'password' not in json.dumps([change.old_values, change.new_values])


def test_a_command_is_named_without_its_arguments(org, mark, monkeypatch, settings):
    monkeypatch.setattr('sys.argv', ['manage.py', 'ensure_signup_orgs', '--token=secret'])
    settings.FAMILY_AUTH_SIGNUP_ORGS = ['clinic:Clinic']
    settings.FAMILY_AUTH_APP_URLS = {}
    call_command('ensure_signup_orgs')
    [change] = mark()
    assert change.new_values == {'allows_patient_signup': True}
    assert (change.source, change.actor_id) == ('manage.py ensure_signup_orgs', None)


def test_bulk_writes_are_logged(org, mark):
    Organization.objects.bulk_create([Organization(name='A', slug='a'), Organization(name='B', slug='b')])
    Organization.objects.filter(slug__in=['a', 'b']).update(allows_public_aggregated_data=True)
    assert [(c.organization_slug, c.action) for c in mark()] == [
        ('a', 'added'), ('b', 'added'), ('a', 'changed'), ('b', 'changed')]


def test_a_direct_database_change_is_logged_as_one(org, mark):
    raw('UPDATE organization SET allows_patient_signup = true WHERE id = %s', [org.pk])
    [change] = mark()
    assert change.new_values == {'allows_patient_signup': True}
    assert (change.source, change.actor_id) == (None, None)
    assert change.database_user == connection.settings_dict['USER']


def test_replica_mode_does_not_silence_the_log(org, mark):
    raw("SET LOCAL session_replication_role = 'replica'")
    raw('UPDATE organization SET is_active = false WHERE id = %s', [org.pk])
    raw("SET LOCAL session_replication_role = 'origin'")
    assert len(mark()) == 1


def test_a_login_with_no_right_on_the_log_is_still_logged(org, mark):
    raw('CREATE ROLE setting_change_other_app')
    raw('GRANT SELECT, UPDATE ON organization TO setting_change_other_app')
    raw('SET LOCAL ROLE setting_change_other_app')
    raw('UPDATE organization SET is_active = false WHERE id = %s', [org.pk])
    raw('RESET ROLE')
    assert len(mark()) == 1


@pytest.mark.parametrize('edit', [
    lambda rows: rows.update(actor_email='someone-else@example.org'),
    lambda rows: rows.delete(),
])
def test_the_log_cannot_be_edited(org, edit):
    rows = SettingChange.objects.filter(organization_id=org.pk)
    with pytest.raises(DatabaseError, match='append-only'), transaction.atomic():
        edit(rows)
    assert rows.count() == 1


def test_emptying_a_table_is_logged(mark):
    raw('TRUNCATE setting_change')
    assert [(c.action, c.table_name) for c in SettingChange.objects.all()] == [('emptied', 'setting_change')]


def test_a_change_that_is_rolled_back_is_not_logged(org, mark):
    with pytest.raises(RuntimeError), transaction.atomic():
        Organization.objects.filter(pk=org.pk).update(is_active=False)
        raise RuntimeError
    assert mark() == []


def test_a_dropped_or_disabled_trigger_is_put_back_and_said(org, mark):
    assert setting_changes.install() == []
    raw('SET CONSTRAINTS ALL IMMEDIATE')  # the setup's own pending checks block ALTER TABLE
    raw('ALTER TABLE organization DISABLE TRIGGER setting_change_row')
    raw('DROP TRIGGER setting_change_row ON org_trust')
    assert setting_changes.install() == [
        'trigger setting_change_row on organization', 'trigger setting_change_row on org_trust']
    Organization.objects.filter(pk=org.pk).update(is_active=False)
    OrgTrust.objects.create(granting_org=org, trusted_domain='example.org')
    assert [c.action for c in mark()] == ['logging_repaired', 'changed', 'added']
    assert setting_changes.problems(connection) == []


def test_the_caller_sees_no_extra_query(org, django_assert_num_queries):
    with django_assert_num_queries(1):
        Organization.objects.filter(pk=org.pk).update(is_active=False)


@pytest.mark.django_db(transaction=True)
def test_an_account_does_not_outlive_its_change_on_the_connection(staff):
    """Outside a transaction too, where a plain setting would stay on the connection."""
    org = Organization.objects.create(name='Clinic', slug='clinic')
    request = RequestFactory().patch('/api/v1/orgs/clinic/')
    request.user = staff
    token = setting_changes.current_request.set(request)
    try:
        Organization.objects.filter(pk=org.pk).update(is_active=False)
    finally:
        setting_changes.current_request.reset(token)
    with connection.connection.cursor() as cursor:
        cursor.execute('UPDATE organization SET is_active = true WHERE id = %s', [org.pk])
    by_staff, direct = SettingChange.objects.filter(
        organization_id=org.pk, action='changed').order_by('id')
    assert by_staff.actor_email == 'staff@example.org'
    assert (direct.actor_email, direct.source) == (None, None)


def test_an_anonymous_request_names_no_account(org, mark):
    request = RequestFactory().post('/api/v1/orgs/confirm-invitation/')
    request.user = AnonymousUser()
    token = setting_changes.current_request.set(request)
    try:
        Organization.objects.filter(pk=org.pk).update(is_active=False)
    finally:
        setting_changes.current_request.reset(token)
    [change] = mark()
    assert (change.actor_id, change.source) == (None, 'POST /api/v1/orgs/confirm-invitation/')


def test_the_admin_shows_the_log_and_edits_nothing(org):
    client = Client()
    client.force_login(Identity.objects.create_superuser('root@example.org', 'a-long-password-1'))
    page = client.get(reverse('admin:patient_portal_settingchange_changelist'), {'q': 'clinic'})
    assert page.status_code == 200 and b'clinic' in page.content
    change = SettingChange.objects.filter(organization_id=org.pk).get()
    url = reverse('admin:patient_portal_settingchange_change', args=[change.pk])
    assert client.get(url).status_code == 200
    assert client.post(url, {'actor_email': 'x'}).status_code == 403
    assert client.get(reverse('admin:patient_portal_settingchange_add')).status_code == 403


def test_every_address_is_kept_since_the_first_can_be_forged(org, staff, mark):
    client = APIClient(REMOTE_ADDR='10.0.0.1', HTTP_X_FORWARDED_FOR='6.6.6.6, 203.0.113.9')
    client.force_login(staff)
    client.patch(f'/api/v1/orgs/{org.slug}/', {'is_active': False}, format='json')
    assert [c.ip_address for c in mark()] == ['6.6.6.6, 203.0.113.9, 10.0.0.1']


@pytest.mark.parametrize('sent, kept', [(r'\u0000', r'\u0000'), ('a\0b', 'ab'), ('a\ud800b', 'a?b')])
def test_text_json_cannot_hold_does_not_refuse_the_change(org, staff, mark, sent, kept):
    client = APIClient(REMOTE_ADDR='', HTTP_X_FORWARDED_FOR=sent)
    client.force_login(staff)
    url = f'/api/v1/orgs/{org.slug}/'
    assert client.patch(url, {'is_active': False}, format='json').status_code == 200
    assert [c.ip_address for c in mark()] == [kept]


def test_a_failure_to_say_who_is_djangos_own_error(org):
    with pytest.raises(DatabaseError), transaction.atomic():
        raw_cursor = connection.connection.cursor()
        try:
            raw_cursor.execute('SELECT 1/0')
        except Exception:
            pass
        Organization.objects.filter(pk=org.pk).update(name='Other')
    with transaction.atomic():
        transaction.set_rollback(True)
        with pytest.raises(transaction.TransactionManagementError):
            Organization.objects.filter(pk=org.pk).update(name='Other')


def test_installing_does_not_wait_long_behind_an_open_transaction(monkeypatch):
    connection.ensure_connection()
    found = ['trigger setting_change_row on org_trust']
    monkeypatch.setattr(setting_changes, 'problems', lambda _connection: found)
    monkeypatch.setattr(setting_changes, 'INSTALL_LOCK_TIMEOUT', '50ms')
    monkeypatch.setattr(setting_changes, 'INSTALL_ATTEMPTS', 2)
    other = connection.copy()
    try:
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute('LOCK TABLE org_trust IN ROW EXCLUSIVE MODE')
        monkeypatch.setattr(setting_changes.time, 'sleep', lambda _seconds: None)
        with pytest.raises(OperationalError):
            setting_changes.install()
        # The transaction in the way ends between two attempts.
        monkeypatch.setattr(setting_changes.time, 'sleep', lambda _seconds: other.rollback())
        assert setting_changes.install() == found
    finally:
        other.close()
