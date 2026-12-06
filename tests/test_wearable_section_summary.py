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
from tests.test_omop_rows_by_concept import client_as, world  # noqa: F401  (world is a fixture)

pytestmark = pytest.mark.django_db

TAB = Path(__file__).resolve().parents[1] / 'frontend/src/components/PatientInfo/tabs/WearableTab.tsx'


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
            if isinstance(box['reply'], Exception):
                raise box['reply']
            return box['reply']

    class Client:
        messages = Messages()

        def with_options(self, **_kwargs):
            return self

    monkeypatch.setattr('omop_core.mapping.anthropic_client.anthropic_client', lambda: Client())
    return SimpleNamespace(calls=calls, box=box)


def set_values(w, **values):
    PatientRecord.objects.filter(person=w['person']).update(**values)


def test_sections_match_the_tab():
    """Every field of a section on the tab is in SECTIONS, in the tab's order."""
    source = TAB.read_text()
    blocks = re.findall(r'<SortableMetricGrid section="([^"]+)">(.*?)</SortableMetricGrid>', source, re.S)
    on_tab = {key: tuple(re.findall(r'\bname="([a-z0-9_]+)"', body)) for key, body in blocks}
    assert on_tab == {key: fields for key, (_title, fields) in summary.SECTIONS.items()}
    for _title, fields in summary.SECTIONS.values():
        assert set(fields) <= set(wearable_metric_series.FIELD_METRICS)


def test_writes_caches_and_sends_no_identity(world, claude):  # noqa: F811
    set_values(world, resting_heart_rate_avg_30d=58, sleep_duration_hours_avg_30d=7.2)
    response = client_as(world['org_admin']).get(url(world))
    assert response.status_code == 200
    assert response['Cache-Control'] == 'no-store'
    note = {'summary': 'Resting rate is 58.', 'recommendations': ['Keep walking daily.', 'x', 'y']}
    assert response.json() == {'available': True, 'sections': {'cardiovascular': note, 'sleep': note}}

    # One request per section, each with that section alone.
    bodies = sorted((json.loads(call['messages'][0]['content']) for call in claude.calls),
                    key=lambda body: body['section'])
    assert [body['section'] for body in bodies] == ['Cardiovascular', 'Sleep']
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
                                   'earlier_days_mean', 'days_with_data'}

    # The same values are not written again; a changed one is.
    client_as(world['org_admin']).get(url(world))
    assert len(claude.calls) == 2
    # Only the section whose value changed.
    set_values(world, resting_heart_rate_avg_30d=61)
    client_as(world['org_admin']).get(url(world))
    assert len(claude.calls) == 3
    assert json.loads(claude.calls[2]['messages'][0]['content'])['section'] == 'Cardiovascular'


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
def test_a_failure_shows_nothing_and_is_not_cached(world, claude, bad):  # noqa: F811
    set_values(world, resting_heart_rate_avg_30d=58)
    claude.box['reply'] = bad
    assert client_as(world['org_admin']).get(url(world)).json() == {'available': False, 'sections': {}}
    client_as(world['org_admin']).get(url(world))
    assert len(claude.calls) == 2


def test_who_may_read(world, claude):  # noqa: F811
    set_values(world, resting_heart_rate_avg_30d=58)
    assert client_as(world['analyst']).get(url(world)).status_code in (403, 404)
    assert claude.calls == []
