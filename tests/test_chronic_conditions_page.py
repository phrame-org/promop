"""The Chronic Conditions page: AHRQ's indicator list and how often patients carry each code."""
from datetime import date

import pytest
from rest_framework.test import APIClient

from omop_core.models import ChronicConditionIndicator, ChronicConditionOverride, Organization
from omop_core.services.chronic_conditions import condition_frequency, verdict
from patient_portal.models import Identity
from tests.factories import ConceptFactory, PatientRecordFactory
from tests.test_phr_read_model import condition, icd10

pytestmark = pytest.mark.django_db

LIST = '/api/v1/chronic-conditions/'
FREQ = '/api/v1/chronic-conditions/frequency/'


@pytest.fixture(autouse=True)
def _inline_derivation(settings):
    settings.CELERY_BROKER_URL = ''


@pytest.fixture
def staff():
    Organization.objects.get_or_create(slug='test-org', defaults={'name': 'Test Org'})
    client = APIClient()
    client.force_authenticate(Identity.objects.create_user(email='ccp-staff@example.test', is_staff=True))
    return client


@pytest.fixture
def indicators():
    for code, value, text in (('E03.9', 1, 'Hypothyroidism'), ('M85.80', 0, 'Bone density disorder'), ('Z94.81', 9, 'BMT status')):
        ChronicConditionIndicator.objects.create(code=code, indicator=value, description=text, release='v2027.1')


def test_verdict_prefers_the_override_then_the_indicator():
    assert verdict('M85.80', 0, {'M85.8': True}) == (True, 'override')
    assert verdict('E03.9', 1, {}) == (True, 'ahrq')
    assert verdict('Z94.81', 9, {}) == (False, 'ahrq')


def test_list_shows_the_indicator_with_overrides_laid_over_it(staff, indicators):
    ChronicConditionOverride.objects.create(code='M85.8', is_chronic=True)
    data = staff.get(LIST).data
    assert data['count'] == 3 and data['release'] == 'v2027.1'
    rows = {r['code']: r for r in data['results']}
    assert rows['M85.80']['indicator'] == 0 and rows['M85.80']['chronic'] is True
    assert rows['M85.80']['decided_by'] == 'override'
    assert rows['E03.9']['decided_by'] == 'ahrq'


def test_list_filters_by_indicator_and_search_and_pages(staff, indicators):
    assert [r['code'] for r in staff.get(LIST, {'indicator': '1'}).data['results']] == ['E03.9']
    assert [r['code'] for r in staff.get(LIST, {'search': 'bone'}).data['results']] == ['M85.80']
    page = staff.get(LIST, {'page_size': 2, 'page': 2}).data
    assert page['count'] == 3 and len(page['results']) == 1
    assert staff.get(LIST, {'indicator': '5'}).status_code == 400
    assert staff.get(LIST, {'page': 'x'}).status_code == 400


def test_a_patient_account_and_anonymous_get_nothing(indicators):
    assert APIClient().get(LIST).status_code in (401, 403)
    assert APIClient().get(FREQ).status_code in (401, 403)
    record = PatientRecordFactory()
    client = APIClient()
    client.force_authenticate(Identity.objects.create_user(email='ccp-pt@example.test'))
    assert client.get(LIST).status_code == 403
    assert client.get(FREQ).status_code == 403
    assert record


def test_frequency_counts_patients_per_code(staff, indicators):
    hypo = icd10('E03.9', 'Hypothyroidism')
    for _ in range(2):
        condition(PatientRecordFactory(), hypo, date(2020, 1, 1))
    condition(PatientRecordFactory(), icd10('M85.80', 'Bone density'), date(2020, 1, 1))
    condition(PatientRecordFactory(), icd10('E03.9', 'Hypothyroidism'), date(2020, 1, 1))  # same code, second concept row
    data = staff.get(FREQ).data
    by_code = {r['code']: r for r in data['results']}
    assert by_code['E03.9']['patients'] == 3 and by_code['E03.9']['chronic'] is True
    assert by_code['M85.80']['patients'] == 1 and by_code['M85.80']['chronic'] is False
    assert data['results'][0]['code'] == 'E03.9'  # most common first


def test_frequency_leaves_out_entered_in_error_and_filters(staff, indicators):
    concept = icd10('E03.9', 'Hypothyroidism')
    condition(PatientRecordFactory(), concept, date(2020, 1, 1), is_erroneous=True)
    assert staff.get(FREQ).data['results'] == []
    condition(PatientRecordFactory(), concept, date(2020, 1, 1))
    condition(PatientRecordFactory(), icd10('M85.80', 'Bone density'), date(2020, 1, 1))
    assert [r['code'] for r in staff.get(FREQ, {'chronic': 'true'}).data['results']] == ['E03.9']
    assert [r['code'] for r in staff.get(FREQ, {'chronic': 'false'}).data['results']] == ['M85.80']
    assert [r['code'] for r in staff.get(FREQ, {'search': 'e03'}).data['results']] == ['E03.9']
    assert staff.get(FREQ, {'chronic': 'maybe'}).status_code == 400


def test_a_condition_with_no_code_counts_as_uncoded(staff, indicators):
    condition(PatientRecordFactory(), ConceptFactory(), date(2020, 1, 1), condition_source_value='free text')
    rows, uncoded = condition_frequency()
    assert rows == [] and uncoded == 1
