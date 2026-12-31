"""Minimal Response (MR) is an MM-only therapy outcome (CancerBot #6150, #6284)."""
import pytest
from rest_framework.test import APIClient

from omop_core.models import Disease, TherapyOutcome
from omop_core.services.treatment_catalog import OUTCOMES, outcomes_for_disease
from patient_portal.models import Identity
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db

MR_ITEM = {
    'code': 'MR',
    'value': 'Minimal Response',
    'label': 'Minimal Response (MR)',
}
BASE_CODES = {'CR', 'sCR', 'VGPR', 'PR', 'SD', 'PD'}
MM_CODES = BASE_CODES | {'MR'}
BC_CODES = {'CR', 'PR', 'SD', 'PD'}

SCOPED_DISEASES = [
    ('C3242', MM_CODES),
    ('Multiple Myeloma', MM_CODES),
    ('multiple myeloma', MM_CODES),
    ('MM', MM_CODES),
    ('multiple-myeloma', MM_CODES),
    ('C3209', BASE_CODES),
    ('Follicular Lymphoma', BASE_CODES),
    ('follicular-lymphoma', BASE_CODES),
    ('C2987', BASE_CODES),
    ('Chronic Lymphocytic Leukemia', BASE_CODES),
    ('chronic-lymphocytic-leukemia', BASE_CODES),
    ('MCL', BASE_CODES),
    ('Mantle Cell Lymphoma', BASE_CODES),
    ('mantle-cell-lymphoma', BASE_CODES),
    ('DLBCL', BASE_CODES),
    ('Diffuse Large B-Cell Lymphoma', BASE_CODES),
    ('diffuse-large-b-cell-lymphoma', BASE_CODES),
    ('C9335', BC_CODES),
    ('Breast Cancer', BC_CODES),
    ('breast-cancer', BC_CODES),
    ('', BASE_CODES),
    (None, BASE_CODES),
    ('Unknown Disease', BASE_CODES),
]


def _seed_catalogs():
    run_data_migration('0221_seed_treatment_editor_catalogs', 'seed')
    run_data_migration('0424_seed_mm_minimal_response_outcome', 'seed')


def _codes(rows):
    return {row['code'] for row in rows}


@pytest.fixture
def api_client():
    identity = Identity.objects.create_user(email='outcome-catalog@example.test')
    client = APIClient()
    client.force_authenticate(identity)
    return client


def test_outcomes_constant_places_mr_after_pr_and_has_no_mrd():
    codes = [code for code, _value, _label in OUTCOMES]
    assert codes == ['CR', 'sCR', 'VGPR', 'PR', 'MR', 'SD', 'PD']
    assert 'MRD' not in codes
    assert ('MR', 'Minimal Response', 'Minimal Response (MR)') in OUTCOMES


@pytest.mark.parametrize('disease,expected', SCOPED_DISEASES)
def test_fallback_catalog_scopes_mr_to_mm(disease, expected):
    rows = outcomes_for_disease(disease)

    assert _codes(rows) == expected
    if expected == MM_CODES:
        assert MR_ITEM in rows
    else:
        assert 'MR' not in _codes(rows)


@pytest.mark.parametrize('disease,expected', SCOPED_DISEASES)
def test_seeded_catalog_scopes_mr_to_mm(disease, expected):
    _seed_catalogs()

    rows = outcomes_for_disease(disease)

    assert _codes(rows) == expected
    if expected == MM_CODES:
        assert MR_ITEM in rows
    else:
        assert 'MR' not in _codes(rows)


def test_seeded_mm_catalog_orders_mr_after_pr_and_has_no_mrd():
    _seed_catalogs()

    assert [row['code'] for row in outcomes_for_disease('C3242')] == [
        'CR', 'sCR', 'VGPR', 'PR', 'MR', 'SD', 'PD',
    ]
    assert [row['code'] for row in outcomes_for_disease('C3209')] == [
        'CR', 'sCR', 'VGPR', 'PR', 'SD', 'PD',
    ]


def test_migration_alone_seeds_the_full_catalog():
    run_data_migration('0424_seed_mm_minimal_response_outcome', 'seed')

    assert TherapyOutcome.objects.count() == 7
    assert _codes(outcomes_for_disease('C3242')) == MM_CODES
    assert _codes(outcomes_for_disease('C3209')) == BASE_CODES
    assert _codes(outcomes_for_disease('C9335')) == BC_CODES
    assert list(
        TherapyOutcome.objects.get(code='MR').diseases.values_list('code', flat=True)
    ) == ['C3242']
    assert not TherapyOutcome.objects.filter(code='MRD').exists()


def test_migration_seeds_mr_only_for_mm_and_is_idempotent():
    run_data_migration('0221_seed_treatment_editor_catalogs', 'seed')
    assert not TherapyOutcome.objects.filter(code='MR').exists()

    run_data_migration('0424_seed_mm_minimal_response_outcome', 'seed')
    run_data_migration('0424_seed_mm_minimal_response_outcome', 'seed')

    assert TherapyOutcome.objects.count() == 7
    outcome = TherapyOutcome.objects.get(code='MR')
    assert outcome.value == 'Minimal Response'
    assert outcome.title == 'Minimal Response (MR)'
    assert list(outcome.diseases.values_list('code', flat=True)) == ['C3242']
    assert list(outcome.diseases.values_list('title', flat=True)) == ['Multiple Myeloma']


def test_migration_repairs_existing_mr_row():
    run_data_migration('0221_seed_treatment_editor_catalogs', 'seed')
    outcome = TherapyOutcome.objects.create(
        code='MR', value='Minor Response', title='Minor Response (MR)', sort_order=99)
    outcome.diseases.set(Disease.objects.filter(code__in=['C3209', 'C9335']))

    run_data_migration('0424_seed_mm_minimal_response_outcome', 'seed')

    outcome.refresh_from_db()
    assert TherapyOutcome.objects.filter(code='MR').count() == 1
    assert outcome.value == 'Minimal Response'
    assert outcome.title == 'Minimal Response (MR)'
    assert outcome.sort_order == 4
    assert list(outcome.diseases.values_list('code', flat=True)) == ['C3242']
    assert [row['code'] for row in outcomes_for_disease('C3242')] == [
        'CR', 'sCR', 'VGPR', 'PR', 'MR', 'SD', 'PD',
    ]


def test_migration_reuses_legacy_mm_disease_code():
    Disease.objects.create(code='MM', title='Multiple Myeloma')

    _seed_catalogs()

    outcome = TherapyOutcome.objects.get(code='MR')
    assert list(outcome.diseases.values_list('code', flat=True)) == ['MM']
    assert 'MR' in _codes(outcomes_for_disease('C3242'))


def test_product_endpoint_lists_mr_only_for_mm(api_client):
    _seed_catalogs()

    mm = api_client.get('/api/v1/therapy-outcomes/', {'disease': 'Multiple Myeloma'})
    assert mm.status_code == 200
    assert MR_ITEM in mm.data
    for disease in ('Follicular Lymphoma', 'Chronic Lymphocytic Leukemia',
                    'Mantle Cell Lymphoma', 'Breast Cancer', 'DLBCL',
                    'Unknown Disease', ''):
        response = api_client.get('/api/v1/therapy-outcomes/', {'disease': disease})
        assert response.status_code == 200, disease
        assert 'MR' not in {item['code'] for item in response.data}, disease
