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

#: The reviewed dx-* target code each of those names resolves to. It is their
#: own diagnosis code, never the parent's catalog code (C3242 / C3209).
OWN_CODES = {
    'Smoldering Multiple Myeloma': 'C7149',
    'Follicular Large B-Cell Lymphoma': 'C7192',
    'Plasma Cell Leukemia': 'C3180',
}

NEEDS_REVIEW = (
    'Diffuse large B-cell lymphoma.activated B-cell subtype [Likelihood] in Tissue',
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
    # A parent FL catalog so an FLBCL query can prove it does not inherit it.
    fl = Disease.objects.create(code='C3209', title='Follicular Lymphoma')
    fl_regimen = TherapyRegimen.objects.create(code='rchop', title='R-CHOP')
    DiseaseTherapyRegimen.objects.create(
        disease=fl, round=round_obj, regimen=fl_regimen)
    fl_outcome = TherapyOutcome.objects.create(
        code='PR-FL', title='Partial Response (FL)',
        value='Partial Response')
    fl_outcome.diseases.set([fl])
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


@pytest.fixture
def staff_api():
    """A credential that may read relevance and write a signal."""
    identity = Identity.objects.create_user(
        email='disease-catalog-staff@example.test', is_staff=True)
    client = APIClient()
    client.force_authenticate(identity)
    return client


@pytest.mark.parametrize('value', UNSUPPORTED)
def test_a_subtype_is_not_resolved_to_its_parent(value):
    assert disease_code(value) == OWN_CODES[value]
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
    assert disease_code('Smoldering Multiple Myeloma') == 'C7149'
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


def test_fl_parent_keeps_its_catalog_while_flbcl_does_not(catalog):
    from omop_core.api.regimens import regimen_list_payload

    assert [
        row['code'] for row in regimen_list_payload({
            'disease': 'Follicular Lymphoma', 'round': 'first_line_therapy'})
    ] == ['rchop']
    assert regimen_list_payload({
        'disease': 'Follicular Large B-Cell Lymphoma',
        'round': 'first_line_therapy'}) == []
    assert 'PR-FL' in {
        row['code'] for row in outcomes_for_disease('Follicular Lymphoma')}
    assert outcomes_for_disease('Follicular Large B-Cell Lymphoma') == []


def test_outcomes_follow_the_exact_disease(catalog):
    assert 'VGPR' in {
        row['code'] for row in outcomes_for_disease('Multiple Myeloma')}
    assert outcomes_for_disease('Smoldering Multiple Myeloma') == []
    codes = {row['code'] for row in outcomes_for_disease('Breast Cancer')}
    assert 'VGPR' not in codes and 'PR' in codes


def test_other_and_an_absent_disease_keep_the_default_outcomes():
    """The sentinel and "no diagnosis yet" are not an unsupported diagnosis."""
    all_codes = {'CR', 'sCR', 'VGPR', 'PR', 'SD', 'PD'}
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
    record = PatientRecordFactory(disease='Smoldering Multiple Myeloma')
    monkeypatch.setattr(disease_relevance, 'diseases', lambda: ('MM', 'FL'))

    assert disease_relevance.patient_diseases(record.person) == []


@pytest.mark.parametrize('value', UNSUPPORTED)
def test_product_api_serves_no_catalog_for_an_unsupported_diagnosis(api, catalog, value):
    regimens = api.get('/api/v1/therapy-regimens/', {
        'disease': value,
        'round': 'first_line_therapy',
    })
    assert regimens.status_code == 200
    assert regimens.data == []

    outcomes = api.get('/api/v1/therapy-outcomes/', {
        'disease': value})
    assert outcomes.status_code == 200
    assert outcomes.data == []


@override_settings(**PACKAGED)
@pytest.mark.parametrize('value', UNSUPPORTED)
def test_packaged_api_serves_no_catalog_for_an_unsupported_diagnosis(api, catalog, value):
    regimens = api.get('/federation/v1/therapy-regimens/', {
        'disease': value,
        'round': 'first_line_therapy',
    })
    assert regimens.status_code == 200
    assert regimens.data == []

    outcomes = api.get('/federation/v1/therapy-outcomes/', {
        'disease': value})
    assert outcomes.status_code == 200
    assert outcomes.data == []


def test_product_api_keeps_the_fl_parent_catalog(api, catalog):
    response = api.get('/api/v1/therapy-regimens/', {
        'disease': 'Follicular Lymphoma', 'round': 'first_line_therapy'})
    assert response.status_code == 200
    assert [row['code'] for row in response.data] == ['rchop']


@override_settings(**PACKAGED)
def test_packaged_api_keeps_the_fl_parent_catalog(api, catalog):
    response = api.get('/federation/v1/therapy-regimens/', {
        'disease': 'Follicular Lymphoma', 'round': 'first_line_therapy'})
    assert response.status_code == 200
    assert [row['code'] for row in response.data] == ['rchop']


@pytest.mark.parametrize('value', UNSUPPORTED)
def test_relevance_explicit_subtype_is_a_400(staff_api, catalog, value):
    response = staff_api.get('/api/v1/relevance/', {'disease': value})
    assert response.status_code == 400
    assert isinstance(response.data['disease'], str)
    assert response.data['disease'].startswith(f"Unsupported disease '{value}'.")


def test_relevance_by_patient_carries_person_id_and_an_empty_set(staff_api, catalog):
    record = PatientRecordFactory(disease='Smoldering Multiple Myeloma')
    response = staff_api.get('/api/v1/relevance/', {
        'person_id': record.person_id})
    assert response.status_code == 200
    assert 'version' in response.data
    assert response.data['person_id'] == record.person_id
    assert response.data['diseases'] == []
    assert response.data['concepts'] == []
    assert response.data['unmapped_fields'] == {}


def test_genomics_disease_code_hides_unpublished_taxonomy_categories():
    from omop_core.models import DiseaseCategoryChoice
    from omop_core.services import disease_taxonomy

    disease_taxonomy.seed()
    assert relevance_code('Smoldering Multiple Myeloma') is None
    DiseaseCategoryChoice.objects.filter(code='PCD').update(published=True)
    assert relevance_code('Smoldering Multiple Myeloma') == 'PCD'


def test_relevance_keeps_an_installation_category(staff_api):
    from omop_core.models import DiseaseCategoryChoice

    DiseaseCategoryChoice.objects.create(code='PC', label='Prostate Cancer')
    DiseaseCategoryMapping.objects.create(
        disease_name='Prostate Cancer', category='PC')

    relevance = staff_api.get('/api/v1/relevance/', {
        'disease': 'Prostate Cancer'})
    assert relevance.status_code == 200
    assert relevance.data['diseases'] == ['PC']

    regimens = staff_api.get('/api/v1/therapy-regimens/', {
        'disease': 'Prostate Cancer'})
    assert regimens.status_code == 200
    assert regimens.data == []


def test_writable_fields_explicit_subtype_is_a_400(staff_api, catalog):
    response = staff_api.get('/api/v1/patient-records/writable-fields/', {
        'disease': 'Smoldering Multiple Myeloma'})
    assert response.status_code == 400
    assert isinstance(response.data['detail'], str)
    assert response.data['detail'].startswith(
        "Unknown disease 'Smoldering Multiple Myeloma'.")


def test_relevance_signal_write_is_index_keyed(staff_api, catalog):
    from omop_core.models import RelevanceSignal
    response = staff_api.post('/api/v1/relevance/signals/', [
        {'disease': 'Multiple Myeloma', 'concept_id': 1,
         'document_count': 1, 'period': '2026-12'},
        {'disease': 'Smoldering Multiple Myeloma', 'concept_id': 1,
         'document_count': 1, 'period': '2026-12'},
    ], format='json')
    assert response.status_code == 400
    body = response.json()
    assert set(body) == {'1'}
    assert body['1']['disease'][0].startswith(
        "Unsupported disease 'Smoldering Multiple Myeloma'.")
    assert RelevanceSignal.objects.count() == 0


def test_the_per_name_targets_match_the_reviewed_crosswalk():
    """The in-code targets are exactly the reviewed Phase 1 dispositions."""
    import csv
    from pathlib import Path

    from omop_core.services.disease_taxonomy import (
        DIAGNOSIS_TARGETS, INSTALLATION_CATEGORY_TARGETS,
        TAXONOMY_CATEGORY_TARGETS, TAXONOMY_DISEASE_CODES, normalise_name,
    )

    rows = list(csv.DictReader(
        (Path(__file__).resolve().parent.parent / 'docs/disease_taxonomy_crosswalk.csv')
        .open()))
    diagnosis = {
        normalise_name(row['source']): row['target_code']
        for row in rows if row['disposition'] == 'diagnosis'
    }
    assert sum(1 for row in rows if row['disposition'] == 'diagnosis') == 132
    assert len(diagnosis) == 127  # the five case-only pairs fold together
    assert set(diagnosis) <= set(DIAGNOSIS_TARGETS)
    assert {normalise_name(row['target_disease']) for row in rows
            if row['disposition'] == 'diagnosis'} <= set(DIAGNOSIS_TARGETS)
    install = {
        normalise_name(row['source']): row['installation_category']
        for row in rows if row['installation_category']
    }
    assert INSTALLATION_CATEGORY_TARGETS == install
    for row in rows:
        name = normalise_name(row['source'])
        if row['disposition'] == 'diagnosis':
            assert DIAGNOSIS_TARGETS[name] == row['target_code']
            assert row['target_code'] in TAXONOMY_DISEASE_CODES
            assert row['target_code'] in TAXONOMY_CATEGORY_TARGETS
        elif not row['installation_category']:
            # Context-only history/risk, other and needs_review have no target.
            assert name not in DIAGNOSIS_TARGETS
            assert name not in INSTALLATION_CATEGORY_TARGETS


def test_the_141_seeded_names_cover_the_136_normalized_spellings():
    import csv
    from pathlib import Path

    import importlib
    seed = importlib.import_module(
        'omop_core.migrations.0318_seed_disease_category_mappings')
    from omop_core.services.disease_taxonomy import normalise_name

    seeded = {normalise_name(name) for name, _ in seed._SEED}
    assert len(seed._SEED) == 141
    assert len(seeded) == 136
    crosswalk = {
        normalise_name(row['source']) for row in csv.DictReader(
            (Path(__file__).resolve().parent.parent
             / 'docs/disease_taxonomy_crosswalk.csv').open())
    }
    assert seeded <= crosswalk


@pytest.mark.parametrize('value,code,category,regimen', (
    ('Multiple myeloma in remission', 'C3242', 'MM', 'vrd'),
    ('Relapse multiple myeloma', 'C3242', 'MM', 'vrd'),
    ('Chronic lymphoid leukemia in remission', 'C2987', 'CLL', None),
    ('Follicular lymphoma grade 3a', 'C3209', 'FL', 'rchop'),
))
def test_a_reviewed_parent_alias_is_promoted_by_name(
        catalog, value, code, category, regimen):
    """A reviewed per-name target still resolves to the parent, unlike a subtype."""
    from omop_core.api.regimens import regimen_list_payload
    from omop_core.services.genomics_catalog import disease_code as relevance_code

    assert disease_code(value) == code
    assert catalog_supported(value) is True
    assert outcomes_for_disease(value)
    rows = regimen_list_payload({
        'disease': value, 'round': 'first_line_therapy'})
    assert [row['code'] for row in rows] == ([regimen] if regimen else [])
    assert relevance_code(value) == category


def test_a_context_only_history_name_is_not_promoted(catalog, staff_api):
    """Family history is context, not a diagnosis or a relevance set."""
    DiseaseCategoryMapping.objects.create(
        disease_name='Family history of breast cancer', category='BC')
    assert disease_code('Family history of breast cancer') == (
        'Family history of breast cancer')
    assert catalog_supported('Family history of breast cancer') is False
    assert outcomes_for_disease('Family history of breast cancer') == []
    assert relevance_code('Family history of breast cancer') is None
    response = staff_api.get('/api/v1/relevance/', {
        'disease': 'Family history of breast cancer'})
    assert response.status_code == 400
    writable = staff_api.get('/api/v1/patient-records/writable-fields/', {
        'disease': 'Family history of breast cancer'})
    assert writable.status_code == 400


def test_an_unreviewed_spelling_is_not_promoted(catalog):
    """A curator-added mapping row is not a per-name target."""
    DiseaseCategoryMapping.objects.create(
        disease_name='Unreviewed breast spelling', category='BC')
    assert disease_code('Unreviewed breast spelling') == 'Unreviewed breast spelling'
    assert catalog_supported('Unreviewed breast spelling') is False
    assert relevance_code('Unreviewed breast spelling') is None
    assert relevance_code('lymphoma') is None


def test_dlbcl_resolves_by_exact_reviewed_spelling_only():
    """DLBCL's category no longer promotes a non-exact name (#3098)."""
    from omop_core.api.regimens import regimen_list_payload

    round_obj = TherapyRound.objects.create(
        code='first_line_therapy', title='First Line Therapy')
    dlbcl = Disease.objects.create(
        code='DLBCL', title='Diffuse Large B-Cell Lymphoma')
    regimen = TherapyRegimen.objects.create(code='rchop', title='R-CHOP')
    DiseaseTherapyRegimen.objects.create(
        disease=dlbcl, round=round_obj, regimen=regimen)
    DiseaseCategoryMapping.objects.create(
        disease_name='Diffuse large B-cell lymphoma', category='DLBCL')
    DiseaseCategoryMapping.objects.create(
        disease_name='Diffuse large B-cell lymphoma activated B-cell subtype',
        category='DLBCL')

    assert disease_code('Diffuse large B-cell lymphoma') == 'DLBCL'
    assert [row['code'] for row in regimen_list_payload({
        'disease': 'Diffuse large B-cell lymphoma', 'round': 'first_line_therapy'})
    ] == ['rchop']
    assert relevance_code('Diffuse large B-cell lymphoma') == 'DLBCL'

    nonexact = 'Diffuse large B-cell lymphoma activated B-cell subtype'
    assert disease_code(nonexact) == nonexact
    assert catalog_supported(nonexact) is False
    assert regimen_list_payload({
        'disease': nonexact, 'round': 'first_line_therapy'}) == []
    assert relevance_code(nonexact) is None


def test_fl_grade_3b_is_approved_as_flbcl(catalog):
    value = 'Follicular lymphoma grade 3b'
    assert disease_code(value) == 'C7192'
    assert catalog_supported(value) is False
    assert outcomes_for_disease(value) == []


@pytest.mark.parametrize('value', NEEDS_REVIEW)
def test_needs_review_names_stay_unsupported(catalog, value, staff_api):
    DiseaseCategoryMapping.objects.create(
        disease_name=value,
        category='DLBCL' if 'activated' in value else 'FL')
    assert disease_code(value) == value
    assert catalog_supported(value) is False
    assert outcomes_for_disease(value) == []
    assert relevance_code(value) is None
    response = staff_api.get('/api/v1/relevance/', {'disease': value})
    assert response.status_code == 400


def test_patient_relevance_pcl_only_and_pcl_plus_mm(staff_api):
    from tests.factories import ConditionOccurrenceFactory, ConceptFactory

    def pcl(name='Plasma cell leukemia'):
        record = PatientRecordFactory(disease=name)
        return record

    only = pcl()
    ConditionOccurrenceFactory(
        person=only.person,
        condition_concept=ConceptFactory(
            concept_name='Plasma cell leukemia', concept_code='PCL-ONLY'),
        condition_source_value='Plasma cell leukemia',
    )
    ok = staff_api.get('/api/v1/relevance/', {'person_id': only.person_id})
    assert ok.status_code == 200
    assert ok.data['diseases'] == [] and ok.data['concepts'] == []

    both = pcl()
    ConditionOccurrenceFactory(
        person=both.person,
        condition_concept=ConceptFactory(
            concept_name='Plasma cell leukemia', concept_code='PCL-BOTH'),
        condition_source_value='Plasma cell leukemia',
    )
    ConditionOccurrenceFactory(
        person=both.person,
        condition_concept=ConceptFactory(
            concept_name='Multiple Myeloma', concept_code='MM-BOTH'),
        condition_source_value='Multiple Myeloma',
    )
    ok = staff_api.get('/api/v1/relevance/', {'person_id': both.person_id})
    assert ok.status_code == 200
    assert ok.data['diseases'] == ['MM']


def test_supportive_therapy_write_refuses_an_unsupported_diagnosis(staff_api, catalog):
    from omop_core.models import SupportiveTherapyCourse

    record = PatientRecordFactory(disease='Smoldering Multiple Myeloma')
    round_obj = TherapyRound.objects.get(code='first_line_therapy')
    supportive_round, _ = TherapyRound.objects.get_or_create(
        code='supportive_therapy', defaults={'title': 'Supportive Therapy'})
    regimen = TherapyRegimen.objects.create(code='zoledronic', title='Zoledronic acid')
    DiseaseTherapyRegimen.objects.create(
        disease=Disease.objects.get(code='C3242'),
        round=supportive_round, regimen=regimen)
    response = staff_api.post('/api/v1/supportive-therapies/', {
        'person': record.person_id, 'regimen_code': 'zoledronic',
        'start_date': '2025-01-01', 'intent': 'Supportive',
    }, format='json')
    assert response.status_code == 400
    assert response.json()['regimen_code'] == [
        'Select an available supportive therapy for this disease.']
    assert SupportiveTherapyCourse.objects.count() == 0


def test_the_patient_read_caches_disease_catalog_code_by_distinct_text():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from omop_core.models import PatientRecord
    from patient_portal.api.serializers import PatientRecordSerializer

    DiseaseCategoryMapping.objects.create(
        disease_name='Diffuse large B-cell lymphoma activated b-cell subtype',
        category='DLBCL')
    text = 'Diffuse large B-cell lymphoma activated B-cell subtype'
    records = [PatientRecordFactory(disease=text) for _ in range(6)]

    def catalog_queries_for(rows):
        with CaptureQueriesContext(connection) as queries:
            data = PatientRecordSerializer(rows, many=True).data
        assert [row['disease_catalog_code'] for row in data] == [None] * len(rows)
        return sum('vocabulary_disease' in q['sql'] for q in queries)

    one = PatientRecord.objects.filter(pk=records[0].pk).select_related('person')
    many = PatientRecord.objects.filter(pk__in=[r.pk for r in records]).select_related('person')
    one_count = catalog_queries_for(one)
    assert one_count > 0
    assert catalog_queries_for(many) == one_count


@pytest.mark.parametrize('slug,code,category', (
    ('multiple-myeloma', 'C3242', 'MM'),
    ('follicular-lymphoma', 'C3209', 'FL'),
    ('breast-cancer', 'C9335', 'BC'),
    ('chronic-lymphocytic-leukemia', 'C2987', 'CLL'),
    ('mantle-cell-lymphoma', 'MCL', 'MCL'),
    ('diffuse-large-b-cell-lymphoma', 'DLBCL', 'DLBCL'),
))
def test_the_canonical_disease_slugs_keep_their_catalog(catalog, slug, code, category):
    """An ETL names the primary cancer by its derived slug (#3098)."""
    assert disease_code(slug) == code
    assert catalog_supported(slug) is True
    assert outcomes_for_disease(slug)
    assert relevance_code(slug) == category


def test_an_installation_category_keeps_its_stored_case():
    from omop_core.models import DiseaseCategoryChoice
    from omop_core.services import disease_profiles

    DiseaseCategoryChoice.objects.create(code='pc', label='Prostate Cancer')
    assert relevance_code('Prostate Cancer') == 'pc'
    assert disease_profiles.resolver()('Prostate Cancer') == 'pc'
