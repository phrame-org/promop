"""The AI-written Wearables notes and workout tips are off until the patient turns them on.

``patient_portal.ai_consent``: without a grant nothing about the patient goes to
Anthropic, from the phone or the page, and a cached note is not served.
"""
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from omop_core.models import PatientRecord, WearableWorkout
from patient_portal import ai_consent
from patient_portal.models import ConsentEvent, ConsentLedgerEntry, ConsentPurpose

from tests.test_omop_rows_by_concept import client_as as token_client, world  # noqa: F401
from tests.test_wearable_section_summary import claude as section_claude  # noqa: F401
from tests.test_workout_insights import reply as workout_reply

pytestmark = pytest.mark.django_db

OFF_SECTIONS = {'available': False, 'sections': {}}
OFF_WORKOUTS = {'available': False, 'pending': False, 'insights': None}
OWN = '/api/v1/ai-consent/'


def signed_in(identity):
    client = APIClient()
    client.force_login(identity)
    return client


@pytest.fixture
def claude(section_claude, monkeypatch):  # noqa: F811
    """The recording stand-in; any client built is a request that could have been sent."""
    built = []
    from omop_core.mapping import anthropic_client as module
    real = module.anthropic_client
    monkeypatch.setattr(module, 'anthropic_client', lambda: built.append(1) or real())
    section_claude.built = built
    return section_claude


@pytest.fixture
def record(world):  # noqa: F811
    person = world['person']
    PatientRecord.objects.filter(person=person).update(resting_heart_rate_avg_30d=58)
    start = timezone.now() - timedelta(days=1)
    WearableWorkout.objects.create(
        person=person, source='Garmin', external_id='w1', activity_type='running', title='Loop',
        start=start, end=start + timedelta(minutes=30), duration_minutes=30)
    return person


def page_urls(person):
    base = f'/api/v1/patient-records/{person.person_id}'
    return f'{base}/wearable-summaries/', f'{base}/workout-insights/'


def test_off_by_default_and_nothing_is_sent(world, record, claude):  # noqa: F811
    notes, tips = page_urls(record)
    for who in ('patient', 'org_admin', 'staff'):
        client = signed_in(world[who])
        assert client.get(notes).json() == OFF_SECTIONS
        assert client.get(tips).json() == OFF_WORKOUTS
    assert claude.calls == [] and claude.built == []
    assert signed_in(world['patient']).get(OWN).json() == {'available': True, 'granted': False}
    assert not ConsentPurpose.objects.filter(key=ai_consent.PURPOSE_KEY).exists()


def test_the_patient_turns_it_on_and_off(world, record, claude):  # noqa: F811
    notes, tips = page_urls(record)
    client = signed_in(world['patient'])
    assert client.post(OWN, {'granted': True}, format='json').json() == {'available': True, 'granted': True}
    client.post(OWN, {'granted': True}, format='json')   # repeating writes nothing
    assert client.get(notes).json()['sections']['cardiovascular']['summary']
    claude.box['reply'] = workout_reply()
    assert client.get(tips).json()['insights']['summary']
    sent = len(claude.calls)
    assert sent == 2

    assert client.post(OWN, {'granted': False}, format='json').json() == {'available': True, 'granted': False}
    # Cached notes exist, and are not served.
    assert client.get(notes).json() == OFF_SECTIONS
    assert client.get(tips).json() == OFF_WORKOUTS
    assert signed_in(world['org_admin']).get(notes).json() == OFF_SECTIONS
    assert len(claude.calls) == sent

    assert list(ConsentEvent.objects.filter(person=record).order_by('id').values_list('decision', flat=True)) == [
        'granted', 'withdrawn']
    assert ConsentLedgerEntry.objects.filter(key=ai_consent.PURPOSE_KEY).count() == 2


def test_only_the_patient_signed_in_can_answer(world, record):  # noqa: F811
    for who in ('org_admin', 'staff', 'doctor', 'outsider'):
        assert signed_in(world[who]).post(OWN, {'granted': True}, format='json').status_code == 403
    # A token delegated to an application is not the person.
    assert token_client(world['patient'], token=object()).post(
        OWN, {'granted': True}, format='json').status_code == 403
    assert APIClient().get(OWN).status_code in (401, 403)
    client = signed_in(world['patient'])
    for body in ({}, {'granted': 'true'}, {'granted': 1}):
        assert client.post(OWN, body, format='json').status_code == 400
    assert not ConsentEvent.objects.exists()


def test_availability_follows_the_deployment(world, record, claude, settings):  # noqa: F811
    client = signed_in(world['patient'])
    client.post(OWN, {'granted': True}, format='json')
    settings.ANTHROPIC_API_KEY = ''
    assert client.get(OWN).json() == {'available': False, 'granted': True}
    settings.ANTHROPIC_API_KEY = 'test-key'
    ConsentPurpose.objects.filter(key=ai_consent.PURPOSE_KEY).update(is_active=False)
    assert client.get(OWN).json() == {'available': False, 'granted': False}
    assert client.get(page_urls(record)[0]).json() == OFF_SECTIONS
    assert client.post(OWN, {'granted': False}, format='json').status_code == 200
    assert claude.calls == []
