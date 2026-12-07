"""Pulmonary function test and spleen size map to the SME-reviewed concepts (#3126).

The two fields used to propose a concept that described something else: a
single quantitative lung-volume test for a Yes/No "was a PFT done", and the
disorder "splenomegaly" for a length in cm. These tests hold the fixture, the
data migration and the two write paths to the corrected recipes:

* ``pulmonary_function_test_result`` -> SNOMED 165016006 "Lung function testing
  done" (Observation, non-standard in Athena, which the projection accepts) as
  an ordinary boolean observation;
* ``spleen_size`` -> LOINC 32489-7 "Spleen tip distance below costal margin"
  (Measurement) as a number stored in cm.
"""
import importlib
import json
from types import SimpleNamespace

import pytest
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from omop_core.models import (
    Concept, FieldConceptMapping, Measurement, Observation, PatientRecord,
)
from omop_core.services.field_concept_resolution import resolve_field_concept_mappings
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.write_descriptor import build_writable_field_descriptor
from patient_portal.models import Identity
from tests.conftest import FIELD_CURATION_FIXTURE
from tests.factories import (
    ConceptFactory, DomainFactory, MeasurementFactory, PatientRecordFactory,
    PersonFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db

MIGRATION = '0394_correct_pft_spleen_mappings'
FUNCTION = 'correct_mappings'

PFT_FIELD = 'pulmonary_function_test_result'
PFT_CODE = '165016006'
PFT_CONCEPT_ID = 4064479
PFT_OLD_CODE = '19858-0'
PFT_OLD_CONCEPT_ID = 3023499

SPLEEN_FIELD = 'spleen_size'
SPLEEN_CODE = '32489-7'
SPLEEN_CONCEPT_ID = 3012340
SPLEEN_OLD_CODE = '16294009'
SPLEEN_OLD_CONCEPT_ID = 200527

EHR_TYPE = 32817
CM_CONCEPT_ID = 8582


@pytest.fixture()
def concepts():
    """The corrected concepts, the old ones, and what a write needs."""
    _ensure_concept(EHR_TYPE, str(EHR_TYPE), 'Type Concept', 'EHR',
                    domain_id='Type Concept')
    _ensure_concept(CM_CONCEPT_ID, 'cm', 'UCUM', 'centimeter', domain_id='Unit')

    old_loinc = _ensure_concept(
        PFT_OLD_CONCEPT_ID, PFT_OLD_CODE, 'LOINC',
        'Total lung capacity by Helium single breath', domain_id='Measurement',
    )
    old_snomed = _ensure_concept(
        SPLEEN_OLD_CONCEPT_ID, SPLEEN_OLD_CODE, 'SNOMED', 'Splenomegaly',
        domain_id='Condition',
    )
    pft = _ensure_concept(
        PFT_CONCEPT_ID, PFT_CODE, 'SNOMED', 'Lung function testing done',
        domain_id='Observation', standard_concept=None,
    )
    spleen = _ensure_concept(
        SPLEEN_CONCEPT_ID, SPLEEN_CODE, 'LOINC',
        'Spleen tip distance below costal margin', domain_id='Measurement',
        standard_concept='S',
    )
    return {
        'pft': pft, 'spleen': spleen,
        'old_loinc': old_loinc, 'old_snomed': old_snomed,
    }


def _ensure_concept(concept_id, concept_code, vocabulary_id, concept_name,
                    domain_id, standard_concept='S'):
    existing = Concept.objects.filter(pk=concept_id).first()
    if existing is not None:
        return existing
    vocabulary = VocabularyFactory(vocabulary_id=vocabulary_id)
    domain = DomainFactory(domain_id=domain_id, domain_name=domain_id)
    return ConceptFactory(
        concept_id=concept_id, concept_code=concept_code,
        vocabulary=vocabulary, domain=domain, concept_name=concept_name,
        standard_concept=standard_concept,
    )


def _stale_mappings(concepts):
    """The rows as the fixture seeded them before the correction."""
    FieldConceptMapping.objects.create(
        field_name=PFT_FIELD,
        concept=concepts['old_loinc'],
        vocabulary_id='LOINC', concept_code=PFT_OLD_CODE,
        unit='', omop_table='Observation', source_value='', value_kind='',
        status='proposed', provenance='system_generated',
        notes='Auto-proposed from field suggestion.',
    )
    FieldConceptMapping.objects.create(
        field_name=SPLEEN_FIELD,
        concept=concepts['old_snomed'],
        vocabulary_id='SNOMED', concept_code=SPLEEN_OLD_CODE,
        unit='cm', omop_table='Observation', source_value='', value_kind='',
        status='proposed', provenance='system_generated',
        notes='Auto-proposed from field suggestion.',
    )


def _run_migration():
    """Run the RunPython as ``migrate`` does: against historical models.

    The live model registry would fire the approval signal and project pending
    edits, which production's ``migrate`` never does. Historical apps keep the
    test honest about what the migration itself touches.
    """
    with override_settings(MIGRATION_MODULES={}):
        state = MigrationLoader(connection).project_state(
            [('omop_core', MIGRATION)])
    module = importlib.import_module(f'omop_core.migrations.{MIGRATION}')
    getattr(module, FUNCTION)(state.apps, SimpleNamespace(connection=connection))


def _correct(concepts, *, settings=None):
    if settings is not None:
        settings.CELERY_BROKER_URL = ''
    _stale_mappings(concepts)
    _run_migration()


def _staff_client():
    client = APIClient()
    client.force_authenticate(
        Identity.objects.create_user(email='pft-spleen-staff@example.test', is_staff=True)
    )
    return client


def _patch(client, record, payload, *, shared_form=False):
    return client.patch(
        f'/api/v1/patient-records/{record.person_id}/', payload,
        format='json', **({'HTTP_X_PATIENT_FORM': '1'} if shared_form else {}),
    )


# ── The recipe ─────────────────────────────────────────────────────────────


def test_migration_repoints_both_fields_by_natural_key(concepts, settings):
    _correct(concepts, settings=settings)

    pft = FieldConceptMapping.objects.get(field_name=PFT_FIELD)
    assert (pft.concept_id, pft.vocabulary_id, pft.concept_code) == (
        PFT_CONCEPT_ID, 'SNOMED', PFT_CODE)
    assert (pft.omop_table, pft.unit, pft.value_kind) == ('Observation', '', 'boolean')
    assert (pft.status, pft.provenance) == ('approved', 'migration 0394')
    assert '#3126' in pft.notes

    spleen = FieldConceptMapping.objects.get(field_name=SPLEEN_FIELD)
    assert (spleen.concept_id, spleen.vocabulary_id, spleen.concept_code) == (
        SPLEEN_CONCEPT_ID, 'LOINC', SPLEEN_CODE)
    assert (spleen.omop_table, spleen.unit, spleen.value_kind) == ('Measurement', 'cm', 'number')
    assert (spleen.status, spleen.provenance) == ('approved', 'migration 0394')
    assert '#3126' in spleen.notes

    # The old concepts stay loaded: facts already written under them are not
    # moved or hidden by the correction.
    assert Concept.objects.filter(pk=PFT_OLD_CONCEPT_ID).exists()
    assert Concept.objects.filter(pk=SPLEEN_OLD_CONCEPT_ID).exists()


def test_migration_is_idempotent(concepts, settings):
    _correct(concepts, settings=settings)

    _run_migration()

    assert FieldConceptMapping.objects.filter(field_name__in=[PFT_FIELD, SPLEEN_FIELD]).count() == 2
    assert FieldConceptMapping.objects.get(field_name=SPLEEN_FIELD).concept_id == SPLEEN_CONCEPT_ID


def test_migration_leaves_a_divergent_curator_mapping_alone(concepts, settings):
    """A local concept decision is not the stale seed this migration corrects."""
    settings.CELERY_BROKER_URL = ''
    other = _ensure_concept(
        999999, '999999', 'SNOMED', 'Another spleen measurement',
        domain_id='Measurement',
    )
    # Text and FK agree on the curator's concept.
    FieldConceptMapping.objects.create(
        field_name=SPLEEN_FIELD, concept=other,
        vocabulary_id='SNOMED', concept_code='999999',
        unit='cm', omop_table='Measurement', value_kind='number',
        status='approved', provenance='curator', notes='Local clinical decision.',
    )
    FieldConceptMapping.objects.create(
        field_name=PFT_FIELD, concept=concepts['old_loinc'],
        vocabulary_id='LOINC', concept_code=PFT_OLD_CODE,
        unit='', omop_table='Observation', source_value='', value_kind='',
        status='proposed', provenance='system_generated',
    )

    _run_migration()

    spleen = FieldConceptMapping.objects.get(field_name=SPLEEN_FIELD)
    assert (spleen.concept_id, spleen.concept_code, spleen.notes) == (
        999999, '999999', 'Local clinical decision.')
    assert FieldConceptMapping.objects.get(field_name=PFT_FIELD).concept_id == PFT_CONCEPT_ID


def test_migration_checks_the_concept_fk_not_only_the_stale_text(concepts, settings):
    """A curator can PATCH the FK while the text pair keeps the old code."""
    settings.CELERY_BROKER_URL = ''
    other = _ensure_concept(
        999998, '999998', 'SNOMED', 'A curator replacement',
        domain_id='Measurement',
    )
    FieldConceptMapping.objects.create(
        field_name=SPLEEN_FIELD, concept=other,
        vocabulary_id='SNOMED', concept_code=SPLEEN_OLD_CODE,
        unit='cm', omop_table='Measurement', value_kind='number',
        status='approved', provenance='curator', notes='Local decision.',
    )
    FieldConceptMapping.objects.create(
        field_name=PFT_FIELD, concept=None,
        vocabulary_id='LOINC', concept_code=PFT_OLD_CODE,
        unit='', omop_table='Observation', source_value='', value_kind='',
        status='proposed', provenance='system_generated',
    )

    _run_migration()

    spleen = FieldConceptMapping.objects.get(field_name=SPLEEN_FIELD)
    assert (spleen.concept_id, spleen.concept_code, spleen.notes) == (
        999998, SPLEEN_OLD_CODE, 'Local decision.')


def test_migration_creates_a_row_an_older_instance_never_seeded(concepts, settings):
    """0240 is one-shot and these fixture rows were added after it shipped."""
    settings.CELERY_BROKER_URL = ''

    _run_migration()

    pft = FieldConceptMapping.objects.get(field_name=PFT_FIELD)
    spleen = FieldConceptMapping.objects.get(field_name=SPLEEN_FIELD)
    assert (pft.concept_id, pft.concept_code, pft.status) == (
        PFT_CONCEPT_ID, PFT_CODE, 'approved')
    assert (spleen.concept_id, spleen.concept_code, spleen.unit, spleen.status) == (
        SPLEEN_CONCEPT_ID, SPLEEN_CODE, 'cm', 'approved')


def test_a_rejected_stale_row_is_not_corrected(concepts, settings):
    settings.CELERY_BROKER_URL = ''
    FieldConceptMapping.objects.create(
        field_name=PFT_FIELD, concept=concepts['old_loinc'],
        vocabulary_id='LOINC', concept_code=PFT_OLD_CODE,
        unit='', omop_table='Observation', source_value='', value_kind='',
        status='rejected', provenance='curator', notes='Do not write this field.',
    )

    _run_migration()

    pft = FieldConceptMapping.objects.get(field_name=PFT_FIELD)
    assert (pft.status, pft.vocabulary_id, pft.concept_code, pft.notes) == (
        'rejected', 'LOINC', PFT_OLD_CODE, 'Do not write this field.')


def test_a_rejected_target_is_not_re_approved(concepts, settings):
    """A curator's rejection of the reviewed concept is a decision, not a seed."""
    settings.CELERY_BROKER_URL = ''
    FieldConceptMapping.objects.create(
        field_name=SPLEEN_FIELD, concept=concepts['spleen'],
        vocabulary_id='LOINC', concept_code=SPLEEN_CODE,
        unit='cm', omop_table='Measurement', value_kind='number',
        status='rejected', provenance='curator', notes='Not for this cohort.',
    )
    FieldConceptMapping.objects.create(
        field_name=PFT_FIELD, concept=None,
        vocabulary_id='LOINC', concept_code=PFT_OLD_CODE,
        unit='', omop_table='Observation', source_value='', value_kind='',
        status='proposed', provenance='system_generated',
    )

    _run_migration()

    spleen = FieldConceptMapping.objects.get(field_name=SPLEEN_FIELD)
    assert (spleen.status, spleen.notes) == ('rejected', 'Not for this cohort.')


def test_an_already_target_row_keeps_its_source_key_and_note(concepts, settings):
    settings.CELERY_BROKER_URL = ''
    FieldConceptMapping.objects.create(
        field_name=SPLEEN_FIELD, concept=concepts['spleen'],
        vocabulary_id='LOINC', concept_code=SPLEEN_CODE,
        unit='mm', omop_table='Observation', source_value='HOSP-SPLEEN',
        value_kind='string', status='approved', provenance='curator',
        notes='Curator note.',
    )
    FieldConceptMapping.objects.create(
        field_name=PFT_FIELD, concept=None,
        vocabulary_id='LOINC', concept_code=PFT_OLD_CODE,
        unit='', omop_table='Observation', source_value='', value_kind='',
        status='proposed', provenance='system_generated',
    )

    _run_migration()

    spleen = FieldConceptMapping.objects.get(field_name=SPLEEN_FIELD)
    assert (spleen.source_value, spleen.notes, spleen.provenance) == (
        'HOSP-SPLEEN', 'Curator note.', 'curator')
    assert (spleen.unit, spleen.omop_table, spleen.value_kind) == (
        'cm', 'Measurement', 'number')


def test_migration_keeps_the_text_and_resolves_when_the_vocabulary_loads(settings):
    """A fresh instance runs the migration before Athena is loaded."""
    settings.CELERY_BROKER_URL = ''
    _stale_mappings({
        'old_loinc': _ensure_concept(
            PFT_OLD_CONCEPT_ID, PFT_OLD_CODE, 'LOINC',
            'Total lung capacity by Helium single breath', domain_id='Measurement'),
        'old_snomed': _ensure_concept(
            SPLEEN_OLD_CONCEPT_ID, SPLEEN_OLD_CODE, 'SNOMED', 'Splenomegaly',
            domain_id='Condition'),
    })
    _run_migration()

    pft = FieldConceptMapping.objects.get(field_name=PFT_FIELD)
    assert (pft.vocabulary_id, pft.concept_code, pft.concept_id) == (
        'SNOMED', PFT_CODE, None)
    assert pft.status == 'approved'

    _ensure_concept(PFT_CONCEPT_ID, PFT_CODE, 'SNOMED', 'Lung function testing done',
                    domain_id='Observation', standard_concept=None)
    _ensure_concept(SPLEEN_CONCEPT_ID, SPLEEN_CODE, 'LOINC',
                    'Spleen tip distance below costal margin', domain_id='Measurement')

    result = resolve_field_concept_mappings()

    assert result.resolved >= 2
    assert FieldConceptMapping.objects.get(field_name=PFT_FIELD).concept_id == PFT_CONCEPT_ID
    assert FieldConceptMapping.objects.get(field_name=SPLEEN_FIELD).concept_id == SPLEEN_CONCEPT_ID


def test_fixture_names_the_same_recipes_as_the_migration():
    migration = importlib.import_module(f'omop_core.migrations.{MIGRATION}')
    fixture = {
        row['field_name']: row
        for row in json.loads(FIELD_CURATION_FIXTURE.read_text())['mappings']
        if row['field_name'] in (PFT_FIELD, SPLEEN_FIELD)
    }

    concept_ids = {PFT_FIELD: PFT_CONCEPT_ID, SPLEEN_FIELD: SPLEEN_CONCEPT_ID}
    for field_name, spec in migration.FIELD_MAPPINGS.items():
        row = fixture[field_name]
        assert row['concept_id'] == concept_ids[field_name]
        assert (row['concept_vocabulary_id'], row['concept_code_resolved']) == (
            spec['vocabulary_id'], spec['concept_code'])
        assert row['vocabulary_id'] == spec['vocabulary_id']
        assert row['concept_code'] == spec['concept_code']
        assert row['omop_table'] == spec['omop_table']
        assert row['unit'] == spec['unit']
        assert row['value_kind'] == spec['value_kind']
        assert row['status'] == spec['status']
        assert row['provenance'] == spec['provenance']


def test_descriptor_builds_the_reviewed_projections(concepts, settings):
    _correct(concepts, settings=settings)

    descriptor = build_writable_field_descriptor()

    pft = descriptor[PFT_FIELD]
    assert pft['writable'] is True
    assert pft['value_kind'] == 'boolean'
    assert pft['tri_state'] is True
    assert pft['projection']['omop_table'] == 'observation'
    assert pft['projection']['concept_id'] == PFT_CONCEPT_ID
    assert pft['projection']['source_value'] == PFT_CODE

    spleen = descriptor[SPLEEN_FIELD]
    assert spleen['writable'] is True
    assert spleen['value_kind'] == 'number'
    assert spleen['unit'] == 'cm'
    assert spleen['projection']['omop_table'] == 'measurement'
    assert spleen['projection']['concept_id'] == SPLEEN_CONCEPT_ID
    assert spleen['projection']['unit'] == 'cm'
    assert spleen['projection']['unit_concept_id'] == CM_CONCEPT_ID

    # A re-proposal from the curation page must offer the reviewed table and
    # unit, not the Observation/None default.
    from omop_core.services.field_descriptor import get_all_field_descriptors
    curation = {row['field_name']: row for row in get_all_field_descriptors()}
    pft_suggestion = curation[PFT_FIELD]['suggestion']
    assert (pft_suggestion['concept_code'], pft_suggestion['vocabulary_id']) == (
        PFT_CODE, 'SNOMED')
    assert (pft_suggestion['omop_table'], pft_suggestion['unit']) == ('Observation', None)
    spleen_suggestion = curation[SPLEEN_FIELD]['suggestion']
    assert (spleen_suggestion['concept_code'], spleen_suggestion['vocabulary_id']) == (
        SPLEEN_CODE, 'LOINC')
    assert (spleen_suggestion['omop_table'], spleen_suggestion['unit']) == (
        'Measurement', 'cm')

    # Shared-form clients get the same reviewed questions, not a generic
    # "result" or "size" label.
    from omop_core.services.patient_form import patient_form_descriptors
    shared = patient_form_descriptors(descriptor)
    assert shared[PFT_FIELD]['label'] == 'Pulmonary function test done'
    assert shared[SPLEEN_FIELD]['label'] == 'Spleen tip distance'
    assert shared[SPLEEN_FIELD]['unit'] == 'cm'

    # The mapping API must agree with the descriptor: the blank source value
    # falls back to the code, so these rows do make their fields writable.
    from patient_portal.api.serializers import FieldConceptMappingSerializer
    for field_name in (PFT_FIELD, SPLEEN_FIELD):
        row = FieldConceptMapping.objects.get(field_name=field_name)
        assert FieldConceptMappingSerializer(row).data['makes_field_writable'] is True
    # A computed field stays read-only however complete its mapping looks.
    computed = FieldConceptMapping.objects.create(
        field_name='tnbc_status', concept=concepts['pft'],
        vocabulary_id='SNOMED', concept_code=PFT_CODE,
        omop_table='Observation', source_value=PFT_CODE, status='approved',
    )
    assert FieldConceptMappingSerializer(computed).data['makes_field_writable'] is False
    # An FK-only mapping falls back to the linked concept's code, as the
    # descriptor does, even when the text columns are blank.
    fk_only = FieldConceptMapping.objects.create(
        field_name='bone_imaging_result', concept=concepts['pft'],
        vocabulary_id='', concept_code='', omop_table='Observation',
        source_value='', status='approved',
    )
    assert FieldConceptMappingSerializer(fk_only).data['makes_field_writable'] is True


# ── Both write paths ───────────────────────────────────────────────────────


@pytest.mark.parametrize('shared_form', [False, True], ids=['native', 'shared-form'])
def test_a_yes_projects_a_boolean_observation(concepts, settings, shared_form):
    _correct(concepts, settings=settings)
    record = PatientRecordFactory()

    response = _patch(_staff_client(), record, {PFT_FIELD: True}, shared_form=shared_form)

    assert response.status_code == 200, response.data
    record.refresh_from_db()
    assert record.pulmonary_function_test_result is True
    fact = Observation.objects.get(
        person=record.person, observation_concept_id=PFT_CONCEPT_ID)
    assert fact.observation_source_value == PFT_CODE
    assert fact.observation_type_concept_id == EHR_TYPE
    assert fact.value_as_number == 1.0
    # The projection is the receipt: the edit is no longer pending.
    assert PFT_FIELD not in (record.user_edited_fields or [])


@pytest.mark.parametrize('shared_form', [False, True], ids=['native', 'shared-form'])
def test_a_no_projects_zero_not_an_absent_fact(concepts, settings, shared_form):
    _correct(concepts, settings=settings)
    record = PatientRecordFactory()

    response = _patch(_staff_client(), record, {PFT_FIELD: False}, shared_form=shared_form)

    assert response.status_code == 200, response.data
    record.refresh_from_db()
    assert record.pulmonary_function_test_result is False
    fact = Observation.objects.get(
        person=record.person, observation_concept_id=PFT_CONCEPT_ID)
    assert fact.value_as_number == 0.0


@pytest.mark.parametrize('shared_form', [False, True], ids=['native', 'shared-form'])
def test_spleen_size_projects_a_measurement_in_cm(concepts, settings, shared_form):
    _correct(concepts, settings=settings)
    record = PatientRecordFactory()

    response = _patch(_staff_client(), record, {SPLEEN_FIELD: 14.5}, shared_form=shared_form)

    assert response.status_code == 200, response.data
    record.refresh_from_db()
    assert record.spleen_size == 14.5
    fact = Measurement.objects.get(
        person=record.person, measurement_concept_id=SPLEEN_CONCEPT_ID)
    assert fact.measurement_source_value == SPLEEN_CODE
    assert fact.measurement_type_concept_id == EHR_TYPE
    assert float(fact.value_as_number) == 14.5
    assert fact.unit_source_value == 'cm'
    assert fact.unit_concept_id == CM_CONCEPT_ID
    assert SPLEEN_FIELD not in (record.user_edited_fields or [])


# ── Read back from OMOP ────────────────────────────────────────────────────


def test_the_projected_values_read_back_into_the_record(concepts, settings):
    _correct(concepts, settings=settings)
    record = PatientRecordFactory()

    response = _patch(_staff_client(), record, {PFT_FIELD: True, SPLEEN_FIELD: 14.5})
    assert response.status_code == 200, response.data

    # Clear the columns without leaving a pending edit, so only the OMOP facts
    # can answer them, and let the ordinary full refresh derive.
    PatientRecord.objects.filter(pk=record.pk).update(
        pulmonary_function_test_result=None, spleen_size=None)
    refreshed = refresh_patient_record(record.person)

    assert refreshed.pulmonary_function_test_result is True
    assert refreshed.spleen_size == 14.5


def test_a_no_reads_back_as_false(concepts, settings):
    """0.0 is a real answer, not an absent fact, and must not read as NULL."""
    _correct(concepts, settings=settings)
    record = PatientRecordFactory()

    response = _patch(_staff_client(), record, {PFT_FIELD: False})
    assert response.status_code == 200, response.data

    PatientRecord.objects.filter(pk=record.pk).update(pulmonary_function_test_result=None)
    refreshed = refresh_patient_record(record.person)

    assert refreshed.pulmonary_function_test_result is False


def test_an_imported_fact_with_a_local_source_code_is_read(concepts, settings):
    """The reviewed concept answers the field whatever the hospital's code is."""
    _correct(concepts, settings=settings)
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=concepts['spleen'],
        measurement_date=timezone.localdate(),
        measurement_source_value='HOSP-SPLEEN', value_as_number=10.0,
        unit_source_value='cm', unit_concept=Concept.objects.get(pk=CM_CONCEPT_ID),
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.spleen_size == 10.0


def test_a_numeric_string_is_not_a_proven_length(concepts, settings):
    """A string result cannot bypass the unit proof and become centimetres."""
    _correct(concepts, settings=settings)
    millimetre = _ensure_concept(8588, 'mm', 'UCUM', 'millimeter', domain_id='Unit')
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=concepts['spleen'],
        measurement_date=timezone.localdate(), measurement_source_value=SPLEEN_CODE,
        value_as_string='30', unit_source_value='mm', unit_concept=millimetre,
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.spleen_size is None


def test_a_non_ucum_unit_concept_does_not_prove_a_unit(concepts, settings):
    _correct(concepts, settings=settings)
    local = _ensure_concept(9997, 'mm', 'LOCAL', 'local millimeter',
                            domain_id='Unit')
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=concepts['spleen'],
        measurement_date=timezone.localdate(), measurement_source_value=SPLEEN_CODE,
        value_as_number=30, unit_source_value='millimeters', unit_concept=local,
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.spleen_size is None


def test_an_unproven_unit_is_not_shown(concepts, settings):
    """Neither the spelling nor the UCUM concept can prove a length unit."""
    _correct(concepts, settings=settings)
    bogus = _ensure_concept(9999, 'bogus', 'UCUM', 'unrecognised unit',
                            domain_id='Unit')
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=concepts['spleen'],
        measurement_date=timezone.localdate(), measurement_source_value=SPLEEN_CODE,
        value_as_number=14.5, unit_source_value='bogus', unit_concept=bogus,
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.spleen_size is None


def test_an_unrecognised_spelling_uses_the_ucum_concept(concepts, settings):
    """A hospital's 'millimeters' text is proven by the row's mm concept."""
    _correct(concepts, settings=settings)
    millimetre = _ensure_concept(8588, 'mm', 'UCUM', 'millimeter', domain_id='Unit')
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=concepts['spleen'],
        measurement_date=timezone.localdate(), measurement_source_value=SPLEEN_CODE,
        value_as_number=30, unit_source_value='millimeters', unit_concept=millimetre,
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.spleen_size == 3.0


def test_an_unconvertible_unit_is_not_shown(concepts, settings):
    _correct(concepts, settings=settings)
    kilogram = _ensure_concept(9529, 'kg', 'UCUM', 'kilogram', domain_id='Unit')
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=concepts['spleen'],
        measurement_date=timezone.localdate(), measurement_source_value=SPLEEN_CODE,
        value_as_number=14.5, unit_source_value='kg', unit_concept=kilogram,
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.spleen_size is None


def test_an_imported_millimetre_result_reads_as_centimetres(concepts, settings):
    """The mapping's unit is the field's; an imported row is in its own unit."""
    _correct(concepts, settings=settings)
    millimetre = _ensure_concept(8588, 'mm', 'UCUM', 'millimeter', domain_id='Unit')
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=concepts['spleen'],
        measurement_date=timezone.localdate(), measurement_source_value=SPLEEN_CODE,
        value_as_number=30, unit_source_value='mm', unit_concept=millimetre,
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.spleen_size == 3.0


def _diameter_measurement(person, value=14.5):
    """A legacy LOINC 44996-6 ultrasound diameter, not the reviewed field."""
    diameter = _ensure_concept(
        449966, '44996-6', 'LOINC', 'Spleen diameter by US',
        domain_id='Measurement',
    )
    return MeasurementFactory(
        person=person, measurement_concept=diameter,
        measurement_date=timezone.localdate(), measurement_source_value='44996-6',
        value_as_number=value, unit_source_value='cm',
        unit_concept=Concept.objects.get(pk=CM_CONCEPT_ID),
    )


def test_a_legacy_diameter_does_not_answer_the_tip_distance_field(concepts, settings):
    """44996-6 is an ultrasound diameter; the field means 32489-7 tip distance."""
    _correct(concepts, settings=settings)
    person = PersonFactory()
    _diameter_measurement(person)

    refreshed = refresh_patient_record(person)

    assert refreshed.spleen_size is None


def test_a_refresh_clears_a_value_derived_from_the_legacy_diameter(concepts, settings):
    """The field is derived now, so a stale diameter-derived value is cleared."""
    _correct(concepts, settings=settings)
    record = PatientRecordFactory(spleen_size=14.5)
    _diameter_measurement(record.person)

    refreshed = refresh_patient_record(record.person)

    assert refreshed.spleen_size is None


def test_clearing_the_tip_distance_does_not_resurrect_the_legacy_diameter(concepts, settings):
    _correct(concepts, settings=settings)
    record = PatientRecordFactory(spleen_size=10.0)
    _diameter_measurement(record.person)

    response = _patch(_staff_client(), record, {SPLEEN_FIELD: None})
    assert response.status_code == 200, response.data
    refreshed = refresh_patient_record(record.person)

    assert refreshed.spleen_size is None


def test_a_user_entered_spleen_value_survives_the_clear_and_refresh(concepts, settings):
    """The field is derived, but a pending user answer is not a derived value."""
    _correct(concepts, settings=settings)
    record = PatientRecordFactory(
        spleen_size=12.0, user_edited_fields=[SPLEEN_FIELD])
    _diameter_measurement(record.person)

    refreshed = refresh_patient_record(record.person)

    assert refreshed.spleen_size == 12.0
    assert SPLEEN_FIELD in (refreshed.user_edited_fields or [])


def test_an_existing_answer_is_not_rewritten_by_the_correction(concepts, settings):
    settings.CELERY_BROKER_URL = ''
    record = PatientRecordFactory(
        pulmonary_function_test_result=True, spleen_size=12.0,
        user_edited_fields=[PFT_FIELD, SPLEEN_FIELD],
    )
    _stale_mappings(concepts)

    _run_migration()

    record.refresh_from_db()
    assert record.pulmonary_function_test_result is True
    assert record.spleen_size == 12.0
    # Historical-model saves fire no approval signal: neither answer is
    # projected, and the record keeps its pending markers.
    assert set(record.user_edited_fields or []) == {PFT_FIELD, SPLEEN_FIELD}
    assert not Observation.objects.filter(
        observation_concept_id=PFT_CONCEPT_ID).exists()
    assert not Measurement.objects.filter(
        measurement_concept_id=SPLEEN_CONCEPT_ID).exists()


# ── Migration graph ────────────────────────────────────────────────────────


def test_the_migration_reaches_the_single_cb_v2_leaf():
    with override_settings(MIGRATION_MODULES={}):
        graph = MigrationLoader(None).graph
    leaf, = graph.leaf_nodes('omop_core')
    assert ('omop_core', MIGRATION) in graph.forwards_plan(leaf)
