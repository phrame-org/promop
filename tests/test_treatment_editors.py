from datetime import date, timedelta
from importlib import import_module

import pytest
from django.apps import apps
from django.utils import timezone
from rest_framework.test import APIClient

from omop_core.models import (
    Death,
    DiseaseTherapyRegimen,
    Observation,
    PatientRecord,
    SupportiveTherapyCourse,
    TherapyOutcome,
    TherapyRegimen,
)
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.write_descriptor import build_writable_field_descriptor
from patient_portal.models import Identity, PatientUser
from tests.factories import ConceptFactory, PatientRecordFactory
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db


@pytest.fixture
def editor(settings):
    settings.CELERY_BROKER_URL = ''
    record = PatientRecordFactory(disease='Multiple Myeloma')
    identity = Identity.objects.create_user(email='treatment-editor@example.test')
    PatientUser.objects.create(identity=identity, person=record.person)
    client = APIClient()
    client.force_authenticate(identity)
    return record, client


@pytest.fixture
def catalog():
    migration = import_module('omop_core.migrations.0221_seed_treatment_editor_catalogs')
    migration.seed(apps, None)
    run_data_migration('0424_seed_mm_minimal_response_outcome', 'seed')
    return migration


def patch_record(editor, payload):
    record, client = editor
    response = client.patch(f'/api/patient-info/{record.person_id}/', payload, format='json')
    assert response.status_code == 200, response.data
    record.refresh_from_db()
    return response


@pytest.mark.parametrize('field,value', [('relapse_count', 5), ('relapse_count', 0),
                                        ('refractory_status', 'Secondary Refractory')])
def test_override_survives_derivation_and_other_saves(editor, field, value):
    record, _ = editor
    patch_record(editor, {field: value})
    canonical = 'treatment_refractory_status' if field == 'refractory_status' else field
    assert getattr(record, canonical) == value
    assert record.therapy_overrides[canonical] == value
    record.save()
    assert getattr(refresh_patient_record(record.person), canonical) == value
    row = Observation.objects.get(person=record.person, observation_source_value='patient-record:' + canonical)
    assert row.observation_date == timezone.localdate()
    assert (row.value_as_number if field == 'relapse_count' else row.value_as_string) == value


def test_clear_overrides_restores_inference(editor):
    record, _ = editor
    patch_record(editor, {'relapse_count': 5, 'refractory_status': 'Secondary Refractory'})
    response = patch_record(editor, {'relapse_count': None, 'refractory_status': None})
    assert record.therapy_overrides == {}
    assert response.data['relapse_count'] == 0
    assert response.data['refractory_status'] == 'Unknown'
    assert refresh_patient_record(record.person).relapse_count == 0


def test_retired_multi_refractory_is_rejected_for_new_writes(editor):
    record, client = editor
    for field in ('refractory_status', 'treatment_refractory_status'):
        response = client.patch(
            f'/api/patient-info/{record.person_id}/',
            {field: 'Multi-Refractory'}, format='json')
        assert response.status_code == 400, response.data
    record.refresh_from_db()
    assert record.treatment_refractory_status != 'Multi-Refractory'
    assert 'Multi-Refractory' not in (record.therapy_overrides or {}).values()


def test_legacy_multi_refractory_override_reads_roundtrips_and_can_be_replaced(editor):
    record, client = editor
    PatientRecord.objects.filter(pk=record.pk).update(
        treatment_refractory_status='Multi-Refractory',
        therapy_overrides={'treatment_refractory_status': 'Multi-Refractory'},
    )
    record.refresh_from_db()

    response = client.get(f'/api/patient-info/{record.person_id}/')
    assert response.status_code == 200
    assert response.data['patient_info']['treatment_refractory_status'] == 'Multi-Refractory'

    response = patch_record(editor, {'refractory_status': 'Multi-Refractory'})
    assert response.data['refractory_status'] == 'Multi-Refractory'
    record.refresh_from_db()
    assert record.treatment_refractory_status == 'Multi-Refractory'
    assert record.therapy_overrides['treatment_refractory_status'] == 'Multi-Refractory'
    assert not Observation.objects.filter(
        person=record.person,
        observation_source_value='patient-record:treatment_refractory_status').exists()

    response = patch_record(editor, {'treatment_refractory_status': 'Multi-Refractory'})
    assert response.data['treatment_refractory_status'] == 'Multi-Refractory'

    patch_record(editor, {'refractory_status': 'Primary Refractory'})
    record.refresh_from_db()
    assert record.treatment_refractory_status == 'Primary Refractory'
    assert record.therapy_overrides['treatment_refractory_status'] == 'Primary Refractory'

    response = client.patch(
        f'/api/patient-info/{record.person_id}/',
        {'refractory_status': 'Multi-Refractory'}, format='json')
    assert response.status_code == 400
    record.refresh_from_db()
    assert record.treatment_refractory_status == 'Primary Refractory'


def test_echoing_a_derived_legacy_display_creates_no_override_or_observation(editor):
    record, _ = editor
    PatientRecord.objects.filter(pk=record.pk).update(
        first_line_therapy='VRd', first_line_outcome='SD',
        second_line_therapy='KRd', second_line_outcome='PD',
        later_therapy='DRd', later_outcome='PD',
        treatment_refractory_status='Multi-Refractory',
        therapy_overrides={},
        derivation_version=71,
    )
    record.refresh_from_db()

    response = patch_record(editor, {'refractory_status': 'Multi-Refractory'})
    assert response.data['refractory_status'] == 'Multi-Refractory'
    record.refresh_from_db()
    assert record.therapy_overrides == {}
    assert record.treatment_refractory_status == 'Multi-Refractory'
    assert not Observation.objects.filter(
        person=record.person,
        observation_source_value='patient-record:treatment_refractory_status').exists()
    assert 'treatment_refractory_status' not in (record.user_edited_fields or [])


def test_unrelated_native_edit_keeps_legacy_derived_display_without_override(editor):
    record, _ = editor
    PatientRecord.objects.filter(pk=record.pk).update(
        first_line_therapy='VRd', first_line_outcome='SD',
        second_line_therapy='KRd', second_line_outcome='PD',
        later_therapy='DRd', later_outcome='PD',
        treatment_refractory_status='Multi-Refractory',
        therapy_overrides={},
        derivation_version=71,
    )
    record.refresh_from_db()

    response = patch_record(editor, {'weight': 70, 'refractory_status': 'Multi-Refractory'})

    assert response.data['refractory_status'] == 'Multi-Refractory'
    record.refresh_from_db()
    assert record.treatment_refractory_status == 'Multi-Refractory'
    assert record.therapy_overrides == {}
    assert 'treatment_refractory_status' not in (record.user_edited_fields or [])
    assert not Observation.objects.filter(
        person=record.person,
        observation_source_value='patient-record:treatment_refractory_status').exists()


def test_profile_only_native_patch_still_advances_updated_at(editor):
    record, _ = editor
    PatientRecord.objects.filter(pk=record.pk).update(
        updated_at=timezone.now() - timedelta(days=1),
    )
    record.refresh_from_db()
    previous_updated_at = record.updated_at

    response = patch_record(editor, {'patient_name': 'Renamed Patient'})

    assert response.status_code == 200
    record.refresh_from_db()
    assert record.updated_at > previous_updated_at


def test_profile_only_native_patch_does_not_overwrite_an_active_formula(editor):
    from omop_core.models import FieldFormula

    record, _ = editor
    FieldFormula.objects.create(field_name='bmi', formula='42', is_active=True)
    PatientRecord.objects.filter(pk=record.pk).update(
        weight=80, height=200, bmi=42,
    )
    record.refresh_from_db()

    patch_record(editor, {'patient_name': 'Formula-Safe Rename'})

    record.refresh_from_db()
    assert float(record.bmi) == 42


def test_demographic_only_native_patch_still_advances_updated_at(editor):
    record, _ = editor
    PatientRecord.objects.filter(pk=record.pk).update(
        updated_at=timezone.now() - timedelta(days=1),
    )
    record.refresh_from_db()
    previous_updated_at = record.updated_at

    response = patch_record(editor, {'race': 'White'})

    assert response.status_code == 200
    record.refresh_from_db()
    assert record.updated_at > previous_updated_at


def test_changed_line_with_retired_echo_recalculates_status(editor):
    from omop_core.services.episode_service import upsert_therapy_line_episode
    from tests.test_episode_service import _seed_episode_writer_concepts

    record, _ = editor
    _seed_episode_writer_concepts()
    for n, outcome in ((1, 'Stable Disease'), (2, 'Progressive Disease'), (3, 'Progressive Disease')):
        upsert_therapy_line_episode(
            record.person, line_number=n, start_date=date(2024, 1, n),
            source_value=f'line {n}', outcome=outcome,
        )
    record = refresh_patient_record(record.person)
    PatientRecord.objects.filter(pk=record.pk).update(
        treatment_refractory_status='Multi-Refractory', derivation_version=71,
    )
    record.refresh_from_db()

    response = patch_record(editor, {
        'first_line_outcome': 'Complete Response',
        'refractory_status': 'Multi-Refractory',
    })

    assert response.data['refractory_status'] == 'Secondary Refractory'
    record.refresh_from_db()
    assert record.treatment_refractory_status == 'Secondary Refractory'
    assert record.therapy_overrides == {}


def test_override_validation_and_internal_state_protection(editor):
    record, client = editor
    for payload in ({'relapse_count': -1}, {'refractory_status': 'anything'}):
        assert client.patch(f'/api/patient-info/{record.person_id}/', payload, format='json').status_code == 400
    patch_record(editor, {'therapy_overrides': {'relapse_count': -100}})
    assert record.therapy_overrides == {}


def test_death_date_roundtrip_correction_and_clear(editor):
    record, client = editor
    response = patch_record(editor, {'death_date': '2025-02-01'})
    assert response.data['death_date'] == '2025-02-01'
    assert Observation.objects.get(person=record.person, observation_source_value='patient-record:death_date').value_as_string == '2025-02-01'
    assert refresh_patient_record(record.person).death_date == date(2025, 2, 1)
    patch_record(editor, {'death_date': '2025-02-02'})
    assert Observation.objects.filter(person=record.person, observation_source_value='patient-record:death_date').count() == 1
    assert record.revisions.filter(field='death_date', old_value='2025-02-01', new_value='2025-02-02').exists()
    patch_record(editor, {'death_date': None})
    assert not Death.objects.filter(person=record.person).exists()
    assert refresh_patient_record(record.person).death_date is None
    response = client.patch(f'/api/patient-info/{record.person_id}/', {
        'death_date': (timezone.localdate() + timedelta(days=1)).isoformat()}, format='json')
    assert response.status_code == 400


def test_descriptor_exposes_overrides_and_death_date(editor):
    from omop_core.services.treatment_catalog import REFRACTORY_STATUSES

    descriptors = build_writable_field_descriptor()
    for field in ('relapse_count', 'refractory_status', 'treatment_refractory_status', 'death_date'):
        assert descriptors[field]['writable'] is True
    for field in ('refractory_status', 'treatment_refractory_status'):
        assert [o['value'] for o in descriptors[field]['options']] == REFRACTORY_STATUSES
        assert 'Multi-Refractory' not in [o['value'] for o in descriptors[field]['options']]


def test_descriptor_describes_the_legacy_cytogenic_spelling(editor):
    descriptors = build_writable_field_descriptor()
    assert descriptors['cytogenic_markers']['kind'] == 'alias'
    assert descriptors['cytogenic_markers']['canonical'] == 'cytogenetic_markers'
    assert descriptors['cytogenetic_markers']['writable'] is False


def test_descriptor_carries_the_toxicity_scale_and_overridable_flags(editor):
    descriptors = build_writable_field_descriptor()
    assert [option['value'] for option in descriptors['toxicity_grade']['options']] == [
        0, 1, 2, 3, 4,
    ]
    for field in ('treatment_refractory_status', 'progression', 'stem_cell_transplant_history', 'sct_date'):
        assert descriptors[field]['writable'] is True
        assert descriptors[field]['overridable'] is True


def test_catalog_is_idempotent_and_has_disease_specific_outcomes(editor, catalog):
    _, client = editor
    before = TherapyOutcome.objects.count()
    catalog.seed(apps, None)
    run_data_migration('0424_seed_mm_minimal_response_outcome', 'seed')
    assert TherapyOutcome.objects.count() == before == 7
    bc = client.get('/api/v1/therapy-outcomes/', {'disease': 'C9335'})
    mm = client.get('/api/v1/therapy-outcomes/', {'disease': 'C3242'})
    fl = client.get('/api/v1/therapy-outcomes/', {'disease': 'C3209'})
    cll = client.get('/api/v1/therapy-outcomes/', {'disease': 'C2987'})
    mcl = client.get('/api/v1/therapy-outcomes/', {'disease': 'MCL'})
    unknown = client.get('/api/v1/therapy-outcomes/', {'disease': 'Unknown Disease'})
    assert {o['code'] for o in bc.data} == {'CR', 'PR', 'SD', 'PD'}
    assert {o['code'] for o in mm.data} == {'CR', 'sCR', 'VGPR', 'PR', 'MR', 'SD', 'PD'}
    assert 'MRD' not in {o['code'] for o in mm.data}
    assert next(o for o in mm.data if o['code'] == 'MR') == {
        'code': 'MR', 'value': 'Minimal Response', 'label': 'Minimal Response (MR)'}
    for response in (fl, cll, mcl):
        assert {o['code'] for o in response.data} == {
            'CR', 'sCR', 'VGPR', 'PR', 'SD', 'PD'}
    assert unknown.data == []
    supportive = client.get('/api/v1/therapy-regimens/', {'disease': 'C3242', 'round': 'supportive_therapy'})
    assert supportive.status_code == 200
    assert any(r['code'] == 'ivig' for r in supportive.data)


def test_supportive_courses_create_edit_and_do_not_count_as_lines(editor, catalog):
    record, client = editor
    response = client.post('/api/v1/supportive-therapies/', {
        'person': record.person_id, 'regimen_code': 'ivig',
        'start_date': '2025-01-01', 'end_date': '2025-04-01',
        'intent': 'Supportive', 'discontinuation_reason': 'Toxicity'}, format='json')
    assert response.status_code == 201, response.data
    course = response.data['course']
    # Supportive care does not establish whether anticancer lines were received.
    assert response.data['patient_info']['therapy_lines_count'] is None
    assert response.data['patient_info']['prior_therapy'] is None
    assert response.data['patient_info']['supportive_therapy_courses'][0]['id'] == course['id']
    response = client.patch(f"/api/v1/supportive-therapies/{course['id']}/", {
        'end_date': None, 'intent': 'Palliative', 'discontinuation_reason': ''}, format='json')
    assert response.status_code == 200, response.data
    assert response.data['course']['end_date'] is None
    assert response.data['course']['intent'] == 'Palliative'
    assert response.data['course']['discontinuation_reason'] == ''
    assert refresh_patient_record(record.person).therapy_lines_count is None
    assert Observation.objects.filter(person=record.person, observation_source_value__startswith=f"supportive:{course['id']}:").count() == 5


def test_supportive_courses_validate_dates_and_patient_scope(editor, catalog):
    record, client = editor
    response = client.post('/api/v1/supportive-therapies/', {'person': record.person_id,
        'regimen_code': 'ivig', 'start_date': '2025-03-01', 'end_date': '2025-01-01'}, format='json')
    assert response.status_code == 400
    other = PatientRecordFactory()
    response = client.post('/api/v1/supportive-therapies/', {'person': other.person_id,
        'regimen_code': 'ivig', 'start_date': '2025-01-01'}, format='json')
    assert response.status_code in (403, 404)
    from omop_core.models import TherapyRegimen
    course = SupportiveTherapyCourse.objects.create(person=other.person, regimen=TherapyRegimen.objects.get(code='ivig'))
    response = client.patch(f'/api/v1/supportive-therapies/{course.pk}/', {'intent': 'Palliative'}, format='json')
    assert response.status_code in (403, 404)
    assert not SupportiveTherapyCourse.objects.filter(person=record.person).exists()


def test_manual_override_wins_over_active_formula(editor):
    from omop_core.models import FieldFormula
    record, _ = editor
    FieldFormula.objects.create(field_name='relapse_count', formula='99', is_active=True)
    patch_record(editor, {'relapse_count': 2})
    assert refresh_patient_record(record.person).relapse_count == 2
    record.refresh_from_db()
    assert record.relapse_count == 2


def test_supportive_course_preserves_prior_day_facts_and_replaces_legacy_summary(editor, catalog):
    record, client = editor
    record.supportive_therapies = 'Old free text'
    record.user_edited_fields = ['supportive_therapies']
    record.save()
    response = client.post('/api/v1/supportive-therapies/', {
        'person': record.person_id, 'regimen_code': 'ivig', 'start_date': '2025-01-01',
        'intent': 'Supportive'}, format='json')
    assert response.status_code == 201, response.data
    course = response.data['course']
    assert response.data['patient_info']['supportive_therapies'] == course['regimen_title']
    rows = Observation.objects.filter(person=record.person,
        observation_source_value__startswith=f"supportive:{course['id']}:")
    yesterday = timezone.localdate() - timedelta(days=1)
    rows.update(observation_date=yesterday)
    old_ids = list(rows.values_list('pk', flat=True))
    response = client.patch(f"/api/v1/supportive-therapies/{course['id']}/", {
        'intent': 'Palliative'}, format='json')
    assert response.status_code == 200, response.data
    assert rows.count() == 10
    assert rows.filter(pk__in=old_ids, observation_date=yesterday).count() == 5
    assert rows.get(pk__in=old_ids, observation_source_value__endswith=':intent').value_as_string == 'Supportive'
    assert rows.get(observation_date=timezone.localdate(), observation_source_value__endswith=':intent').value_as_string == 'Palliative'


def test_cyclophosphamide_palliative_catalog_gap_is_closed(editor, catalog):
    from tests.migration_utils import run_data_migration
    run_data_migration('0408_seed_cyclophosphamide_palliative', 'seed')
    run_data_migration('0408_seed_cyclophosphamide_palliative', 'seed')
    regimen = TherapyRegimen.objects.get(code='cyclophosphamide_palliative')
    assert regimen.title == 'Cyclophosphamide palliative/salvage'
    assert regimen.concept is None
    assert DiseaseTherapyRegimen.objects.filter(
        disease__code='C3242', round__code='supportive_therapy', regimen=regimen,
    ).count() == 1
    record, client = editor
    options = client.get('/api/v1/therapy-regimens/', {
        'disease': 'C3242', 'round': 'supportive_therapy'})
    assert options.status_code == 200
    assert any(r['code'] == 'cyclophosphamide_palliative' for r in options.data)
    response = client.post('/api/v1/supportive-therapies/', {
        'person': record.person_id,
        'regimen_code': 'cyclophosphamide_palliative',
        'start_date': '2025-01-01'}, format='json')
    assert response.status_code == 201, response.data
    assert response.data['course']['regimen_code'] == 'cyclophosphamide_palliative'


def test_cyclophosphamide_palliative_seed_refuses_a_title_collision(editor, catalog):
    from tests.migration_utils import run_data_migration
    TherapyRegimen.objects.create(
        code='legacy_cyclophosphamide', title='Cyclophosphamide palliative/salvage')
    with pytest.raises(RuntimeError, match='legacy_cyclophosphamide'):
        run_data_migration('0408_seed_cyclophosphamide_palliative', 'seed')
    assert not TherapyRegimen.objects.filter(code='cyclophosphamide_palliative').exists()
    assert not DiseaseTherapyRegimen.objects.filter(
        regimen__code='legacy_cyclophosphamide', round__code='supportive_therapy').exists()


def test_supportive_catalog_reuses_legacy_disease_codes(editor):
    from omop_core.models import Disease
    Disease.objects.create(code='MM', title='Multiple Myeloma')
    import_module('omop_core.migrations.0221_seed_treatment_editor_catalogs').seed(apps, None)
    record, client = editor
    response = client.get('/api/v1/therapy-regimens/', {'disease': 'C3242', 'round': 'supportive_therapy'})
    assert any(r['code'] == 'ivig' for r in response.data)
    response = client.post('/api/v1/supportive-therapies/', {
        'person': record.person_id, 'regimen_code': 'ivig'}, format='json')
    assert response.status_code == 201, response.data



def test_death_correction_preserves_imported_death_and_prior_day_assertions(editor):
    record, _ = editor
    Death.objects.create(person=record.person, death_date=date(2025, 1, 1), death_type_concept_id=0)
    patch_record(editor, {'death_date': '2025-02-01'})
    row = Observation.objects.get(person=record.person, observation_source_value='patient-record:death_date')
    row.observation_date = timezone.localdate() - timedelta(days=1)
    row.save()
    patch_record(editor, {'death_date': '2025-02-02'})
    assert Death.objects.get(person=record.person).death_date == date(2025, 1, 1)
    row.refresh_from_db()
    assert row.value_as_string == '2025-02-01'
    assert Observation.objects.filter(person=record.person, observation_source_value='patient-record:death_date').count() == 2
    patch_record(editor, {'death_date': None})
    assert refresh_patient_record(record.person).death_date is None
    assert Death.objects.get(person=record.person).death_date == date(2025, 1, 1)


@pytest.mark.parametrize('disease,outcome,valid,normalized', [
    ('Breast Cancer', 'VGPR', False, None),
    ('Breast Cancer', 'PR', True, 'Partial Response'),
    ('Multiple Myeloma', 'VGPR', True, 'Very Good Partial Response'),
    ('Multiple Myeloma', 'MR', True, 'Minimal Response'),
    ('Multiple Myeloma', 'Minimal Response (MR)', True, 'Minimal Response'),
    ('Follicular Lymphoma', 'MR', False, None),
    ('Chronic Lymphocytic Leukemia', 'MR', False, None),
    ('Mantle Cell Lymphoma', 'MR', False, None),
    ('Breast Cancer', 'MR', False, None),
    ('Diffuse Large B-Cell Lymphoma', 'MR', False, None),
    ('Unknown Disease', 'MR', False, None),
])
def test_line_outcome_is_validated_for_patient_disease(editor, catalog, disease, outcome, valid, normalized):
    from patient_portal.api.serializers import TherapyLineWriteSerializer
    record, _ = editor
    record.disease = disease
    record.save()
    serializer = TherapyLineWriteSerializer(data={'person': record.person_id,
        'line_number': 1, 'drugs': [{'concept_id': ConceptFactory().pk}], 'outcome': outcome})
    assert serializer.is_valid() is valid
    if valid:
        assert serializer.validated_data['outcome'] == normalized
    else:
        assert 'outcome' in serializer.errors
