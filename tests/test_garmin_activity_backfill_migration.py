"""Migration 0433: the missed Garmin activities are asked for once, per account."""
import importlib
from datetime import datetime, timedelta, timezone as dt_timezone
from types import SimpleNamespace
from unittest import mock

import pytest
from django.apps import apps
from django.db import connection

from omop_core.models import GarminConnection, Person

migration = importlib.import_module('omop_core.migrations.0433_request_missed_garmin_activities')
NOW = datetime(2026, 12, 31, 12, tzinfo=dt_timezone.utc)
QUEUE = 'patient_portal.tasks.garmin_backfill_type_task.apply_async'
DAY = 86400


@pytest.mark.parametrize('connected_days_ago, expected_days', [(0, 7), (40, 41), (200, 85)])
def test_spans_reach_back_to_the_connection_within_the_limits(connected_days_ago, expected_days):
    spans = list(migration.spans(NOW - timedelta(days=connected_days_ago), NOW))
    assert spans[0][1] == int(NOW.timestamp()) - 60          # newest first
    assert all(end - start <= 30 * DAY for start, end in spans)
    assert all(older[1] == newer[0] for newer, older in zip(spans, spans[1:]))
    assert spans[0][1] - spans[-1][0] == pytest.approx(expected_days * DAY, abs=60)


def _connect(person_id, permissions):
    person = Person.objects.create(person_id=person_id)
    GarminConnection.objects.create(person=person, garmin_user_id=f'u{person_id}', permissions=permissions)
    return person


def _run(django_capture_on_commit_callbacks):
    with mock.patch(QUEUE) as queue, django_capture_on_commit_callbacks(execute=True):
        migration.request_missed_activities(apps, SimpleNamespace(connection=connection))
    return queue


@pytest.mark.django_db
def test_only_accounts_sharing_activities_are_asked(settings, django_capture_on_commit_callbacks):
    settings.CELERY_BROKER_URL = 'redis://broker'
    shared = _connect(5001, ['ACTIVITY_EXPORT', 'HEALTH_EXPORT'])
    _connect(5002, ['HEALTH_EXPORT'])

    queue = _run(django_capture_on_commit_callbacks)

    args = [call.kwargs['args'] for call in queue.call_args_list]
    assert [(person_id, kind) for person_id, kind, _, _ in args] == [(shared.person_id, 'activities')]
    assert queue.call_args.kwargs['countdown'] == 0


@pytest.mark.django_db
def test_nothing_is_queued_without_a_broker(settings, django_capture_on_commit_callbacks):
    settings.CELERY_BROKER_URL = ''
    _connect(5003, ['ACTIVITY_EXPORT'])
    assert not _run(django_capture_on_commit_callbacks).called
