"""benchmark_projection_costs: re-derivation, the materialized-view alternative, break-even."""
import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from omop_core.management.commands import benchmark_projection_costs as costs
from omop_core.models import Organization
from tests.test_benchmark_trial_eligibility import _seed_trial_eligibility_patient

pytestmark = pytest.mark.django_db


def _view_exists():
    with connection.cursor() as cursor:
        cursor.execute('SELECT to_regclass(%s) IS NOT NULL', [costs.VIEW_NAME])
        return cursor.fetchone()[0]


def test_reports_every_cost_and_drops_its_view(tmp_path):
    org = Organization.objects.create(name='SYNTHEA-BC', slug='synthea-bc')
    _seed_trial_eligibility_patient(org)
    output = tmp_path / 'costs.json'

    call_command('benchmark_projection_costs', org_slugs='synthea-bc', repeat=2, seed=3, output=str(output))

    result = json.loads(output.read_text())
    assert result['patients'] == 1 and result['seed'] == 3
    assert result['rederivation']['median_ms'] > 0
    assert result['materialized_view']['refreshes'] == 2
    assert set(result['reads']) == {'projection_orm', 'projection_sql', 'materialized_view_sql', 'raw_omop_orm'}
    assert result['storage_bytes']['patient_record'] > 0
    assert set(result['break_even']) >= {'mean_ms', 'median_ms'}
    assert not _view_exists()


def test_skip_rederive_writes_no_record_and_reports_no_break_even(tmp_path):
    org = Organization.objects.create(name='SYNTHEA-BC', slug='synthea-bc')
    _person, record = _seed_trial_eligibility_patient(org)
    record.refresh_from_db()    # the seeded OMOP rows derived the record once already
    before = record.updated_at
    output = tmp_path / 'costs.json'

    call_command('benchmark_projection_costs', org_slugs='synthea-bc', repeat=1, skip_rederive=True,
                 output=str(output))

    record.refresh_from_db()
    assert record.updated_at == before
    result = json.loads(output.read_text())
    assert 'rederivation' not in result
    assert result['break_even']['median_ms']['reads_to_break_even'] is None


def test_refuses_a_database_on_another_host(monkeypatch):
    monkeypatch.setattr(costs, '_is_local_database', lambda: False)
    with pytest.raises(CommandError):
        call_command('benchmark_projection_costs', org_slugs='synthea-bc')


def test_empty_cohort_raises():
    with pytest.raises(CommandError):
        call_command('benchmark_projection_costs', person_ids='999999999')
