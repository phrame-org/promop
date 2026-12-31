"""The note beside each Wearables section, written by Claude from its 30-day values.

``GET /api/v1/patient-records/<id>/wearable-summaries/`` sends the approved
values of each section, under their labels and nothing that says whose they
are, and caches what comes back under a digest of what was sent.
"""
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.cache import cache

from omop_core.models import PatientRecord
from omop_core.services import wearable_metric_series
from omop_core.services import wearable_section_summary as summary
from rest_framework.test import APIClient

from tests.test_omop_rows_by_concept import client_as as token_client, world  # noqa: F401  (world is a fixture)

pytestmark = pytest.mark.django_db

TAB = Path(__file__).resolve().parents[1] / 'frontend/src/components/PatientInfo/tabs/WearableTab.tsx'


def client_as(identity):
    """Signed in at the page: the endpoint is not for a delegated token."""
    client = APIClient()
    client.force_login(identity)
    return client


def url(w):
    return f"/api/v1/patient-records/{w['person'].person_id}/wearable-summaries/"


def reply(summary='Resting rate is 58.', recommendations=('Keep walking daily.', 'x', 'y', 'z'),
          stop_reason='end_turn'):
    return SimpleNamespace(stop_reason=stop_reason, content=[
        SimpleNamespace(type='thinking', thinking=''),
        SimpleNamespace(type='text', text=json.dumps(
            {'summary': summary, 'recommendations': list(recommendations)})),
    ])


@pytest.fixture
def claude(monkeypatch, settings):
    """A stand-in for the Anthropic client that records what it was sent."""
    settings.ANTHROPIC_API_KEY = 'test-key'
    cache.clear()
    calls = []
    box = {'reply': reply()}

    class Messages:
        def create(self, **kwargs):
            calls.append(kwargs)
            if box.get('by_request'):
                return box['by_request'](**kwargs)
            if isinstance(box['reply'], Exception):
                raise box['reply']
            return box['reply']

    class Client:
        messages = Messages()

        def with_options(self, **kwargs):
            assert kwargs['max_retries'] == 0 and kwargs['timeout'].read == summary.TIMEOUT_SECONDS
            return self

    monkeypatch.setattr('omop_core.mapping.anthropic_client.anthropic_client', lambda: Client())
    return SimpleNamespace(calls=calls, box=box)


@pytest.fixture(autouse=True)
def permitted(monkeypatch):
    """These are about what is written once the patient has turned it on; tests/test_ai_consent.py
    is about the permission itself."""
    monkeypatch.setattr('patient_portal.ai_consent.granted', lambda person: True)


def set_values(w, **values):
    PatientRecord.objects.filter(person=w['person']).update(**values)


def test_sections_match_the_tab():
    """Every field of a section on the tab is in SECTIONS, in the tab's order."""
    source = TAB.read_text()
    blocks = re.findall(r'<SortableMetricGrid section="([^"]+)"[^>]*>(.*?)</SortableMetricGrid>', source, re.S)
    on_tab = {key: tuple(re.findall(r'\bname="([a-z0-9_]+)"', body)) for key, body in blocks}
    assert on_tab == {key: fields for key, (_title, fields) in summary.SECTIONS.items()}
    for _title, fields in summary.SECTIONS.values():
        assert set(fields) <= set(wearable_metric_series.FIELD_METRICS)


def test_writes_caches_and_sends_no_identity(world, claude, monkeypatch):  # noqa: F811
    set_values(world, resting_heart_rate_avg_30d=58, sleep_duration_hours_avg_30d=7.2)
    response = client_as(world['org_admin']).get(url(world))
    assert response.status_code == 200
    assert response['Cache-Control'] == 'no-store'
    note = {'summary': 'Resting rate is 58.', 'recommendations': ['Keep walking daily.', 'x', 'y']}
    assert response.json() == {'available': True, 'sections': {'cardiovascular': note, 'sleep': note}}

    # One request per section, each with that section alone.
    bodies = sorted((json.loads(call['messages'][0]['content']) for call in claude.calls),
                    key=lambda body: body['section'])
    assert [body['section'] for body in bodies] == ['Heart & Breathing', 'Sleep']
    assert bodies[0]['metrics'] == [
        {'metric': wearable_metric_series.FIELD_METRICS['resting_heart_rate_avg_30d'][1], '30_day_value': 58}]
    sent = claude.calls[0]
    assert sent['model'] == 'claude-opus-5-5'
    # Labels and numbers only: nothing that says whose they are, and no dates.
    assert set(sent) == {'model', 'max_tokens', 'system', 'output_config', 'messages'}
    for section in bodies:
        assert set(section) == {'section', 'metrics'}
        for metric in section['metrics']:
            assert set(metric) <= {'metric', '30_day_value', 'last_7_days_mean',
                                   'earlier_days_mean', 'days_with_data', 'newest_days'}
            # How recent a day is, never when.
            for day in metric.get('newest_days', ()):
                assert set(day) == {'days_ago', 'value'}

    # The same values are not written again; a changed one is.
    client_as(world['org_admin']).get(url(world))
    assert len(claude.calls) == 2
    # A value that moves within twelve hours of the note is not a reason to write again.
    set_values(world, resting_heart_rate_avg_30d=61)
    client_as(world['org_admin']).get(url(world))
    assert len(claude.calls) == 2
    # After that, only the section whose value changed is written.
    monkeypatch.setattr(summary, 'MIN_REWRITE_SECONDS', 0)
    client_as(world['org_admin']).get(url(world))
    assert len(claude.calls) == 3
    assert json.loads(claude.calls[2]['messages'][0]['content'])['section'] == 'Heart & Breathing'


def test_no_values_asks_nobody(world, claude):  # noqa: F811
    assert client_as(world['org_admin']).get(url(world)).json() == {'available': True, 'sections': {}}
    assert claude.calls == []


def test_no_key_is_unavailable(world, claude, settings):  # noqa: F811
    settings.ANTHROPIC_API_KEY = ''
    set_values(world, resting_heart_rate_avg_30d=58)
    assert client_as(world['org_admin']).get(url(world)).json() == {'available': False, 'sections': {}}
    assert claude.calls == []


@pytest.mark.parametrize('bad', [
    RuntimeError('boom'),
    reply(stop_reason='refusal'),
    reply(summary='  '),
])
def test_a_failure_shows_nothing_and_waits_before_asking_again(world, claude, bad, monkeypatch):  # noqa: F811
    set_values(world, resting_heart_rate_avg_30d=58)
    claude.box['reply'] = bad
    assert client_as(world['org_admin']).get(url(world)).json() == {'available': False, 'sections': {}}
    assert client_as(world['org_admin']).get(url(world)).json() == {'available': False, 'sections': {}}
    assert len(claude.calls) == 1
    # Once the wait is over it is asked again, and a note then shows.
    monkeypatch.setattr(summary, 'RETRY_SECONDS', 0)
    claude.box['reply'] = reply()
    assert client_as(world['org_admin']).get(url(world)).json()['available'] is True
    assert len(claude.calls) == 2


def test_one_section_failing_leaves_the_others(world, claude):  # noqa: F811
    set_values(world, resting_heart_rate_avg_30d=58, sleep_duration_hours_avg_30d=7.2)
    good = claude.box['reply']

    class Sometimes:
        def __call__(self, **kwargs):
            if json.loads(kwargs['messages'][0]['content'])['section'] == 'Sleep':
                raise RuntimeError('boom')
            return good
    claude.box['by_request'] = Sometimes()
    body = client_as(world['org_admin']).get(url(world)).json()
    assert list(body['sections']) == ['cardiovascular']


def test_the_last_week_is_calendar_days(monkeypatch):
    """Ten readings spread over the window: the last seven days, not the last seven readings."""
    from datetime import date, timedelta
    end = date(2026, 11, 30)
    days = [{'date': (end - timedelta(days=offset)).isoformat(), 'value': float(offset),
             'counted': True, 'status': 'accepted'} for offset in (0, 2, 4, 9, 12, 15, 18, 21, 24, 27)]
    days.append({'date': (end - timedelta(days=1)).isoformat(), 'value': 500.0,
                 'counted': True, 'status': 'provisional'})
    monkeypatch.setattr(summary.metric_series, 'series', lambda *a, **k: {
        'window': {'start': (end - timedelta(days=29)).isoformat(), 'end': end.isoformat()},
        'days': sorted(days, key=lambda day: day['date'])})
    monkeypatch.setattr(summary, 'date', type('D', (date,), {'today': staticmethod(lambda: end + timedelta(days=1))}))
    change = summary._recent_change(None, 'body_mass_avg_30d', end)
    assert {k: v for k, v in change.items() if k != 'newest_days'} == {
        'last_7_days_mean': 2.0, 'earlier_days_mean': 18.0, 'days_with_data': 10}
    # The three newest accepted days, newest first: the provisional one is left out.
    assert change['newest_days'] == [{'days_ago': 1, 'value': 0.0}, {'days_ago': 3, 'value': 2.0},
                                     {'days_ago': 5, 'value': 4.0}]


def test_a_metric_with_too_few_days_to_compare_still_shows_its_newest(monkeypatch):
    from datetime import date, timedelta
    end = date(2026, 11, 30)
    monkeypatch.setattr(summary.metric_series, 'series', lambda *a, **k: {
        'window': {'start': (end - timedelta(days=29)).isoformat(), 'end': end.isoformat()},
        'days': [{'date': end.isoformat(), 'value': 3200.0, 'counted': True, 'status': 'accepted'}]})
    monkeypatch.setattr(summary, 'date', type('D', (date,), {'today': staticmethod(lambda: end)}))
    assert summary._recent_change(None, 'median_daily_steps_30d', end) == {
        'newest_days': [{'days_ago': 0, 'value': 3200.0, 'so_far': True}]}


def test_who_may_read(world, claude):  # noqa: F811
    set_values(world, resting_heart_rate_avg_30d=58)
    for who in ('analyst', 'outsider'):
        assert client_as(world[who]).get(url(world)).status_code in (403, 404)
    assert claude.calls == []
    assert client_as(world['patient']).get(url(world)).status_code == 200
    assert client_as(world['doctor']).get(url(world)).status_code == 200
    # A credential that can be presented without the person is refused.
    assert token_client(world['org_admin']).get(url(world)).status_code == 403
    assert len(claude.calls) == 1


def _series_with(monkeypatch, end, rows):
    from datetime import timedelta
    days = [{'date': day.isoformat(), 'value': value, 'counted': True, 'status': 'accepted'}
            for day, value in rows]
    monkeypatch.setattr(summary.metric_series, 'series', lambda *a, **k: {
        'window': {'start': (end - timedelta(days=29)).isoformat(), 'end': end.isoformat()},
        'days': sorted(days, key=lambda day: day['date'])})


def _today_is(monkeypatch, day):
    from datetime import date
    monkeypatch.setattr(summary, 'date', type('D', (date,), {'today': staticmethod(lambda: day)}))


def test_days_ago_is_never_negative_when_the_wearer_is_ahead_of_the_server(monkeypatch):
    """A wearer ahead of UTC has a day dated after the server's date: it is today, not tomorrow."""
    from datetime import date, timedelta
    end = date(2026, 11, 30)
    _series_with(monkeypatch, end, [(end + timedelta(days=1), 9000.0), (end, 4000.0)])
    _today_is(monkeypatch, end)
    days = summary._recent_change(None, 'median_daily_steps_30d', end)['newest_days']
    assert [day['days_ago'] for day in days] == [0, 0]


def test_the_newest_day_of_a_running_total_is_marked_so_far(monkeypatch):
    """A wearer behind UTC at 6pm has a running day the server dates yesterday: still marked, not "yesterday"."""
    from datetime import date, timedelta
    end = date(2026, 11, 30)
    _series_with(monkeypatch, end, [(end - timedelta(days=2), 5000.0), (end - timedelta(days=1), 6000.0),
                                    (end, 1200.0)])
    for server_today in (end, end + timedelta(days=1)):
        _today_is(monkeypatch, server_today)
        days = summary._recent_change(None, 'median_daily_steps_30d', end)['newest_days']
        assert days[0].get('so_far') is True, server_today
        assert 'so_far' not in days[1] and 'so_far' not in days[2]
    # A newest day that is two days old is complete: not a running day.
    _today_is(monkeypatch, end + timedelta(days=2))
    assert 'so_far' not in summary._recent_change(None, 'median_daily_steps_30d', end)['newest_days'][0]


@pytest.mark.parametrize('field', ['sleep_duration_hours_avg_30d', 'resting_heart_rate_avg_30d',
                                   'time_in_bed_hours_avg_30d'])
def test_a_night_and_a_mean_are_never_marked_so_far(monkeypatch, field):
    from datetime import date
    end = date(2026, 11, 30)
    _series_with(monkeypatch, end, [(end, 6.0)])
    _today_is(monkeypatch, end)
    assert summary._recent_change(None, field, end)['newest_days'] == [{'days_ago': 0, 'value': 6.0}]


@pytest.mark.parametrize('field', ['median_daily_steps_30d', 'distance_km_per_day_30d',
                                   'total_energy_per_day_30d', 'workout_minutes_per_day_30d'])
def test_every_total_that_grows_through_the_day_is_a_running_total(field):
    if field in wearable_metric_series.FIELD_METRICS:
        assert wearable_metric_series.FIELD_METRICS[field][0] in wearable_metric_series.RUNNING_DAY_METRICS


def test_sleep_sums_are_not_running_totals():
    assert {'sleep_duration', 'sleep_awake', 'sleep_time_in_bed'}.isdisjoint(
        wearable_metric_series.RUNNING_DAY_METRICS)
    assert {'steps', 'distance', 'flights_climbed', 'active_energy', 'total_energy', 'sedentary_time',
            'workout_minutes'} <= wearable_metric_series.RUNNING_DAY_METRICS


def test_the_prompt_says_what_a_running_gap_or_stale_day_means():
    system = summary._SYSTEM
    for phrase in ('so_far true', 'never call it low', "server's clock", 'never "last night"',
                   'not always consecutive', 'never blame or alarm'):
        assert phrase in system, phrase
    assert 'too little' not in system and 'no movement yesterday' not in system


def test_a_note_written_on_an_earlier_day_is_not_served_the_next_day(world, claude, monkeypatch):  # noqa: F811
    """Its 30-day figures are unchanged, so the digest matches: the day it names does not."""
    from datetime import date, timedelta
    set_values(world, resting_heart_rate_avg_30d=58)
    client_as(world['org_admin']).get(url(world))
    client_as(world['org_admin']).get(url(world))
    assert len(claude.calls) == 1
    tomorrow = date.today() + timedelta(days=1)
    monkeypatch.setattr(summary, 'date', type('D', (date,), {'today': staticmethod(lambda: tomorrow)}))
    client_as(world['org_admin']).get(url(world))
    assert len(claude.calls) == 2


def test_the_payload_carries_so_far_and_days_ago_only(world, claude, monkeypatch):  # noqa: F811
    """End to end: the newest days reach the model as days_ago, value and the so_far mark, nothing else."""
    from datetime import date
    set_values(world, median_daily_steps_30d=4000)
    today = date.today()
    _series_with(monkeypatch, today, [(today, 800.0)])
    client_as(world['org_admin']).get(url(world))
    body = json.loads(claude.calls[0]['messages'][0]['content'])
    metric = body['metrics'][0]
    assert metric['newest_days'] == [{'days_ago': 0, 'value': 800.0, 'so_far': True}]


def test_a_newly_synced_night_rewrites_the_sleep_note_at_once(world, claude, monkeypatch):  # noqa: F811
    """Written before last night arrived, the note names an older night: the 30-day figures and
    the twelve hours do not keep it once the night is in."""
    from datetime import date, timedelta
    set_values(world, sleep_duration_hours_avg_30d=7.2, resting_heart_rate_avg_30d=58)
    today = date.today()
    nights = [(today - timedelta(days=1), 4.5)]
    _series_with(monkeypatch, today, nights)
    client_as(world['org_admin']).get(url(world))
    client_as(world['org_admin']).get(url(world))
    assert len(claude.calls) == 2

    _series_with(monkeypatch, today, nights + [(today, 8.0)])
    client_as(world['org_admin']).get(url(world))
    # Only the sleep note: another section's newest days wait as before.
    assert len(claude.calls) == 3
    body = json.loads(claude.calls[2]['messages'][0]['content'])
    assert body['section'] == 'Sleep'
    assert body['metrics'][0]['newest_days'][0] == {'days_ago': 0, 'value': 8.0}
    client_as(world['org_admin']).get(url(world))
    assert len(claude.calls) == 3


def test_a_corrected_night_rewrites_the_sleep_note(world, claude, monkeypatch):  # noqa: F811
    """Half a night synced, then the whole of it: the same date with another figure."""
    from datetime import date
    set_values(world, sleep_duration_hours_avg_30d=7.2)
    today = date.today()
    for hours, asked in ((4.5, 1), (8.0, 2)):
        _series_with(monkeypatch, today, [(today, hours)])
        client_as(world['org_admin']).get(url(world))
        assert len(claude.calls) == asked
