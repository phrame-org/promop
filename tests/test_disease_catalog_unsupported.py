"""#3098: a diagnosis with no catalog is not served its parent's.

``Smoldering Multiple Myeloma``, ``Follicular Large B-Cell Lymphoma`` and
``Plasma Cell Leukemia`` are separate diagnoses in the 25-disease list. The
legacy ``DiseaseCategoryMapping`` still maps them to ``MM``/``FL``; the catalog,
outcome, relevance and regimen consumers must not follow that mapping.
"""
import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from omop_core.models import (
    Disease, DiseaseCategoryMapping, DiseaseTherapyRegimen, TherapyOutcome,
    TherapyRegimen, TherapyRound,
)
from omop_core.services import disease_relevance
from omop_core.services.genomics_catalog import disease_code as relevance_code
from omop_core.services.treatment_catalog import (
    catalog_supported, disease_code, outcomes_for_disease,
)
from patient_portal.models import Identity
from tests.factories import PatientRecordFactory

pytestmark = pytest.mark.django_db

UNSUPPORTED = (
    'Smoldering Multiple Myeloma',
    'Follicular Large B-Cell Lymphoma',
    'Plasma Cell Leukemia',
)

PACKAGED = dict(ROOT_URLCONF='tests.urls_packaged_api')


@pytest.fixture
def catalog():
    """The MM catalog the three subtypes used to inherit."""
    mm = Disease.objects.create(code='C3242', title='Multiple Myeloma')
    round_obj = TherapyRound.objects.create(
        code='first_line_therapy', title='First Line Therapy')
    regimen = TherapyRegimen.objects.create(code='vrd', title='VRd')
    DiseaseTherapyRegimen.objects.create(
        disease=mm, round=round_obj, regimen=regimen)
    outcome = TherapyOutcome.objects.create(
        code='VGPR', title='Very Good Partial Response',
        value='Very Good Partial Response')
    outcome.diseases.set([mm])
    for name, category in (
        ('Smoldering Multiple Myeloma', 'MM'),
        ('Plasma Cell Leukemia', 'MM'),
        ('Follicular Large B-Cell Lymphoma', 'FL'),
    ):
        DiseaseCategoryMapping.objects.create(
            disease_name=name, category=category)
    return regimen


@pytest.fixture
def api():
    identity = Identity.objects.create_user(
        email='disease-catalog@example.test')
    client = APIClient()
    client.force_authenticate(identity)
    return client


@pytest.mark.parametrize('value', UNSUPPORTED)
def test_a_subtype_is_not_resolved_to_its_parent(value):
    assert disease_code(value) == value
    assert catalog_supported(value) is False
    assert outcomes_for_disease(value) == []
    assert relevance_code(value) is None


def test_a_legacy_breast_spelling_keeps_the_breast_catalog():
    """BC is not split by the 25-disease list; its legacy names still resolve."""
    DiseaseCategoryMapping.objects.create(
        disease_name='Carcinoma of breast', category='BC')
    assert disease_code('Carcinoma of breast') == 'C9335'
    assert catalog_supported('Carcinoma of breast') is True
    codes = {
        row['code'] for row in outcomes_for_disease('Carcinoma of breast')}
    assert 'PR' in codes and 'VGPR' not in codes


def test_the_legacy_category_row_does_not_promote_a_subtype(catalog):
    assert disease_code('Smoldering Multiple Myeloma') == (
        'Smoldering Multiple Myeloma')
    assert outcomes_for_disease('Smoldering Multiple Myeloma') == []


def test_a_legacy_breast_spelling_keeps_its_regimens():
    from omop_core.api.regimens import regimen_list_payload
    bc = Disease.objects.create(code='C9335', title='Breast Cancer')
    round_obj = TherapyRound.objects.create(
        code='first_line_therapy', title='First Line Therapy')
    regimen = TherapyRegimen.objects.create(code='ac', title='AC')
    DiseaseTherapyRegimen.objects.create(
        disease=bc, round=round_obj, regimen=regimen)
    DiseaseCategoryMapping.objects.create(
        disease_name='Carcinoma of breast', category='BC')

    assert [
        row['code'] for row in regimen_list_payload({
            'disease': 'Carcinoma of breast', 'round': 'first_line_therapy'})
    ] == ['ac']


def test_regimens_are_empty_for_an_unsupported_diagnosis(catalog):
    from omop_core.api.regimens import regimen_list_payload
    query = {
        'disease': 'Smoldering Multiple Myeloma',
        'round': 'first_line_therapy',
    }
    assert regimen_list_payload(query) == []
    supported = regimen_list_payload({
        'disease': 'Multiple Myeloma', 'round': 'first_line_therapy'})
    assert [row['code'] for row in supported] == ['vrd']


def test_outcomes_follow_the_exact_disease(catalog):
    assert 'VGPR' in {
        row['code'] for row in outcomes_for_disease('Multiple Myeloma')}
    assert outcomes_for_disease('Smoldering Multiple Myeloma') == []
    codes = {row['code'] for row in outcomes_for_disease('Breast Cancer')}
    assert 'VGPR' not in codes and 'PR' in codes


def test_other_and_an_absent_disease_keep_the_default_outcomes():
    """The sentinel and "no diagnosis yet" are not an unsupported diagnosis."""
    all_codes = {'CR', 'sCR', 'VGPR', 'PR', 'MRD', 'SD', 'PD'}
    assert {row['code'] for row in outcomes_for_disease('Other')} == all_codes
    assert {row['code'] for row in outcomes_for_disease(None)} == all_codes


def test_an_outcome_only_catalog_counts_as_supported():
    """A Phase 2 row may ship outcomes before its regimens."""
    from omop_core.services.treatment_catalog import catalog_code
    smm = Disease.objects.create(code='C7149', title='Smoldering Multiple Myeloma')
    outcome = TherapyOutcome.objects.create(
        code='PR', title='Partial Response', value='Partial Response')
    outcome.diseases.add(smm)

    assert catalog_code('Smoldering Multiple Myeloma') == 'C7149'
    assert 'PR' in {
        row['code'] for row in outcomes_for_disease('Smoldering Multiple Myeloma')}


def test_relevance_does_not_readd_the_parent_from_a_flattened_condition(monkeypatch):
    from tests.factories import ConditionOccurrenceFactory, ConceptFactory
    record = PatientRecordFactory(disease='Plasma Cell Leukemia')
    DiseaseCategoryMapping.objects.create(
        disease_name='Plasma cell leukemia', category='MM')
    ConditionOccurrenceFactory(
        person=record.person,
        condition_concept=ConceptFactory(
            concept_name='Plasma cell leukemia', concept_code='PCL-TEST'),
        condition_source_value='Plasma cell leukemia',
    )
    # The condition's signal derives the record; put the subtype back as the
    # primary a curator typed, without a second refresh.
    record.__class__.objects.filter(pk=record.pk).update(
        disease='Plasma Cell Leukemia')
    record.refresh_from_db()
    monkeypatch.setattr(disease_relevance, 'diseases', lambda: ('MM', 'BC'))

    assert disease_relevance.patient_diseases(record.person) == []


def test_the_patient_read_serves_the_server_resolved_catalog_code():
    from patient_portal.api.serializers import PatientRecordSerializer
    DiseaseCategoryMapping.objects.create(
        disease_name='Carcinoma of breast', category='BC')

    bc = PatientRecordFactory(disease='Carcinoma of breast')
    data = PatientRecordSerializer(bc).data
    assert data['disease_catalog_code'] == 'C9335'
    assert data['disease_catalog_for'] == 'Carcinoma of breast'
    smm = PatientRecordFactory(disease='Smoldering Multiple Myeloma')
    assert PatientRecordSerializer(smm).data['disease_catalog_code'] is None
    skipped = PatientRecordSerializer(
        bc, context={'skip_disease_catalog': True}).data
    assert 'disease_catalog_code' not in skipped
    assert 'disease_catalog_for' not in skipped


def test_relevance_does_not_promote_a_subtype(monkeypatch):
    import omop_core.services.disease_episodes as episodes
    record = PatientRecordFactory(disease='Smoldering Multiple Myeloma')
    monkeypatch.setattr(disease_relevance, 'diseases', lambda: ('MM', 'FL'))
    monkeypatch.setattr(
        episodes, 'disease_keys_on_record', lambda person: ())

    assert disease_relevance.patient_diseases(record.person) == []


def test_product_api_serves_no_catalog_for_an_unsupported_diagnosis(api, catalog):
    regimens = api.get('/api/v1/therapy-regimens/', {
        'disease': 'Smoldering Multiple Myeloma',
        'round': 'first_line_therapy',
    })
    assert regimens.status_code == 200
    assert regimens.data == []

    outcomes = api.get('/api/v1/therapy-outcomes/', {
        'disease': 'Smoldering Multiple Myeloma'})
    assert outcomes.status_code == 200
    assert outcomes.data == []


@override_settings(**PACKAGED)
def test_packaged_api_serves_no_catalog_for_an_unsupported_diagnosis(api, catalog):
    regimens = api.get('/federation/v1/therapy-regimens/', {
        'disease': 'Smoldering Multiple Myeloma',
        'round': 'first_line_therapy',
    })
    assert regimens.status_code == 200
    assert regimens.data == []

    outcomes = api.get('/federation/v1/therapy-outcomes/', {
        'disease': 'Smoldering Multiple Myeloma'})
    assert outcomes.status_code == 200
    assert outcomes.data == []
