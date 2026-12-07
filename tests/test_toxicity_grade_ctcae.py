"""Treatment-related toxicity grade names the CTCAE grade finding (#3104).

The field used to be mapped to SNOMED 246112005 "Severity" (OMOP 4077563), a
non-standard Observation attribute that says nothing about what is graded. The
CTCAE parent finding is SNOMED 446401000124104 / OMOP 763789. Answers stay the
numeric grades 0-4 in ``value_as_number``, and a patient's answer keeps type
concept 32865 (patient self-report).

Migration 0395 re-points a **proposed** mapping only. An approved mapping keys
its projected answers and clears to the old concept, so it is left for a
curator who can review that transition; no clinical fact is relabelled.

Whether an answer means the highest historical grade or the current unresolved
one is CancerBot #6126, not this mapping: the reader still takes the latest
answer and never the highest.
"""
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from rest_framework.test import APIClient

from omop_core.models import FieldConceptMapping, Observation, PatientRecord
from omop_core.services.field_concept_resolution import resolve_field_concept_mappings
from omop_core.services.mappings import SUGGESTED_FIELD_CODES
from omop_core.services.patient_form import apply_patient_form_patch
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.write_descriptor import build_writable_field_descriptor
from patient_portal.models import Identity, PatientUser
from tests.factories import (
    ConceptFactory,
    DomainFactory,
    ObservationFactory,
    PatientRecordFactory,
    PersonFactory,
    VocabularyFactory,
)
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db

NEW_ID = 763789
NEW_CODE = '446401000124104'
NEW_NAME = (
    'National Cancer Institute common terminology criteria for adverse event '
    'grade finding'
)
OLD_ID = 4077563
OLD_CODE = '246112005'
FIXTURE = (
    Path(__file__).resolve().parents[1] / 'omop_core' / 'data' / 'field_curation_v1.json'
)
MIGRATION = '0395_toxicity_grade_ctcae'


def _snomed():
    return VocabularyFactory(vocabulary_id='SNOMED', vocabulary_name='SNOMED')


def _new_concept(*, standard_concept='S', domain_id='Observation'):
    return ConceptFactory(
        concept_id=NEW_ID, concept_code=NEW_CODE, concept_name=NEW_NAME,
        vocabulary=_snomed(), standard_concept=standard_concept,
        domain=DomainFactory(domain_id=domain_id, domain_name=domain_id),
    )


def _old_concept():
    return ConceptFactory(
        concept_id=OLD_ID, concept_code=OLD_CODE, concept_name='Severity',
        vocabulary=_snomed(), standard_concept=None,
        domain=DomainFactory(domain_id='Observation', domain_name='Observation'),
    )


def _type_concept(concept_id, name):
    return ConceptFactory(
        concept_id=concept_id, concept_code=f'TYPE-{concept_id}', concept_name=name,
        vocabulary=VocabularyFactory(
            vocabulary_id='Type Concept', vocabulary_name='Type Concept'),
    )


def _types():
    """The recipe's EHR type and the patient self-report type both exist."""
    return (
        _type_concept(32817, 'EHR'),
        _type_concept(32865, 'Patient self-report'),
    )


def _mapping(*, status='proposed', concept=None, concept_code=NEW_CODE,
             source_value='', value_kind='number', provenance=''):
    return FieldConceptMapping.objects.create(
        field_name='toxicity_grade', concept=concept, provenance=provenance,
        vocabulary_id='SNOMED', concept_code=concept_code,
        omop_table='Observation', value_kind=value_kind, status=status,
        source_value=source_value,
    )


def test_the_fixture_names_the_ctcae_parent_and_a_numeric_answer():
    data = json.loads(FIXTURE.read_text())
    row = next(r for r in data['mappings'] if r['field_name'] == 'toxicity_grade')

    assert (row['concept_vocabulary_id'], row['concept_code_resolved'], row['concept_id']) == (
        'SNOMED', NEW_CODE, NEW_ID)
    assert (row['vocabulary_id'], row['concept_code']) == ('SNOMED', NEW_CODE)
    assert row['omop_table'].lower() == 'observation'
    assert row['value_kind'] == 'number'
    assert row['multiple'] is False
    # The editor's suggestion must agree with the recorded mapping, or it
    # shows a proposed code that disagrees with the row forever.
    assert SUGGESTED_FIELD_CODES['toxicity_grade'] == (NEW_CODE, 'SNOMED')


def test_the_natural_key_resolves_to_the_loaded_concept():
    _new_concept()
    mapping = _mapping(concept=None)

    result = resolve_field_concept_mappings()

    mapping.refresh_from_db()
    assert result.resolved == 1
    assert mapping.concept_id == NEW_ID


def test_the_migration_repoints_a_proposed_mapping():
    _old_concept()
    _new_concept()
    mapping = _mapping(concept=_old_concept(), concept_code=OLD_CODE, value_kind='')

    run_data_migration(MIGRATION, 'repair')

    mapping.refresh_from_db()
    assert (mapping.vocabulary_id, mapping.concept_code) == ('SNOMED', NEW_CODE)
    assert mapping.concept_id == NEW_ID
    assert mapping.value_kind == 'number'
    assert mapping.source_value == ''
    assert mapping.status == 'proposed'
    assert not Observation.objects.exists()


def test_the_migration_preserves_a_curators_source_key():
    _old_concept()
    _new_concept()
    mapping = _mapping(
        concept=_old_concept(), concept_code=OLD_CODE,
        source_value='patient-record:toxicity_grade', value_kind='',
    )

    run_data_migration(MIGRATION, 'repair')

    mapping.refresh_from_db()
    assert mapping.concept_code == NEW_CODE
    assert mapping.source_value == 'patient-record:toxicity_grade'


def test_the_migration_leaves_an_approved_mapping_for_a_curator():
    old = _old_concept()
    _new_concept()
    mapping = _mapping(status='approved', concept=old, concept_code=OLD_CODE)

    run_data_migration(MIGRATION, 'repair')

    mapping.refresh_from_db()
    # Its projected answers and clears are keyed to the old concept; changing
    # the recipe here would orphan acknowledged answers on the next refresh.
    assert (mapping.vocabulary_id, mapping.concept_code, mapping.concept_id) == (
        'SNOMED', OLD_CODE, OLD_ID)
    assert mapping.status == 'approved'


def test_the_migration_leaves_a_curators_proposal_for_its_author():
    _old_concept()
    _new_concept()
    mapping = _mapping(
        concept=_old_concept(), concept_code=OLD_CODE, provenance='curator')

    run_data_migration(MIGRATION, 'repair')

    mapping.refresh_from_db()
    # A hand-authored proposal is not this migration's to rewrite.
    assert mapping.concept_code == OLD_CODE
    assert mapping.provenance == 'curator'


def test_the_migration_leaves_conflicting_identifiers_for_review():
    _old_concept()
    third = ConceptFactory(
        concept_id=302226006, concept_code='302226006',
        concept_name='Peripheral sensory neuropathy grade NCICTC',
        vocabulary=_snomed(),
        domain=DomainFactory(domain_id='Observation', domain_name='Observation'),
    )
    _new_concept()
    mapping = _mapping(concept=third, concept_code=OLD_CODE, value_kind='')

    run_data_migration(MIGRATION, 'repair')

    mapping.refresh_from_db()
    # Text says Severity, the resolved concept is another; a partial curator
    # update is theirs to resolve.
    assert mapping.concept_id == third.concept_id
    assert mapping.concept_code == OLD_CODE


def test_the_migration_leaves_the_mapping_for_a_later_vocabulary_load():
    _old_concept()
    mapping = _mapping(concept=None, concept_code=OLD_CODE, value_kind='')

    run_data_migration(MIGRATION, 'repair')

    mapping.refresh_from_db()
    # The text names the new pair; the concept is resolved once it is loaded.
    assert mapping.concept_code == NEW_CODE
    assert mapping.concept_id is None

    _new_concept()
    resolve_field_concept_mappings()
    mapping.refresh_from_db()
    assert mapping.concept_id == NEW_ID


def test_the_descriptor_projects_a_number_at_the_ctcae_concept():
    _mapping(status='approved', concept=_new_concept())
    _types()

    entry = build_writable_field_descriptor()['toxicity_grade']

    assert entry['writable'] is True
    assert entry['value_kind'] == 'number'
    projection = entry['projection']
    assert projection['concept_id'] == NEW_ID
    assert projection['source_value'] == NEW_CODE
    assert projection['omop_table'] == 'observation'


def test_a_patients_patch_writes_a_patient_reported_answer():
    _mapping(status='approved', concept=_new_concept())
    _types()
    record = PatientRecordFactory()
    identity = Identity.objects.create_user(email='toxicity-patient@example.test')
    PatientUser.objects.create(identity=identity, person=record.person)
    client = APIClient()
    client.force_authenticate(identity)

    response = client.patch(
        f'/api/v1/patient-records/{record.person_id}/',
        {'toxicity_grade': 2}, format='json',
    )

    assert response.status_code == 200, response.data
    record.refresh_from_db()
    assert record.toxicity_grade == 2
    row = Observation.objects.get(
        person=record.person, observation_concept_id=NEW_ID,
        observation_source_value=NEW_CODE,
    )
    assert row.value_as_number == Decimal('2.00000')
    assert row.value_as_string is None
    assert row.observation_type_concept_id == 32865


def test_the_shared_form_writes_both_a_clinical_and_a_patient_answer():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)

    _saved, result = apply_patient_form_patch(person, {'toxicity_grade': 3})

    assert 'toxicity_grade' in result.applied
    clinical = Observation.objects.get(
        person=person, observation_concept_id=NEW_ID,
        observation_type_concept_id=32817,
    )
    assert clinical.observation_source_value == NEW_CODE
    assert clinical.value_as_number == Decimal('3.00000')

    _saved, result = apply_patient_form_patch(
        person, {'toxicity_grade': 1},
        authorship={'type_concept_id': 32865}, patient_author=True,
    )

    assert 'toxicity_grade' in result.applied
    reported = Observation.objects.get(
        person=person, observation_concept_id=NEW_ID,
        observation_type_concept_id=32865,
    )
    assert reported.value_as_number == Decimal('1.00000')


def test_derivation_keeps_a_newer_imported_ctcae_answer():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32865,
        observation_date=date(2026, 1, 1), value_as_number=4,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value='HOSPITAL-CTCAE', observation_type_concept_id=32817,
        observation_date=date(2026, 2, 1), value_as_number=1,
    )

    # The mapping's exact key holds the older answer; the newest CTCAE row is
    # an imported one under another key and must not be overwritten.
    assert refresh_patient_record(person).toxicity_grade == 1


def test_a_newer_mapping_edit_beats_an_older_ctcae_answer():
    _types()
    person = PersonFactory()
    _mapping(status='approved', concept=_old_concept(), concept_code=OLD_CODE)
    ObservationFactory(
        person=person, observation_concept_id=OLD_ID,
        observation_source_value=OLD_CODE,
        observation_date=date(2026, 2, 1), value_as_number=4,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32817,
        observation_date=date(2026, 1, 1), value_as_number=1,
    )

    # A newer edit through the mapping must not disappear on refresh.
    assert refresh_patient_record(person).toxicity_grade == 4


def test_a_same_day_mapping_correction_beats_an_imported_row():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    # The projector updates its own row in place, so its id stays lower than a
    # hospital row imported later that day.
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32865,
        observation_date=date(2026, 1, 1), value_as_number=5,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value='HOSPITAL-CTCAE', observation_type_concept_id=32817,
        observation_date=date(2026, 1, 1), value_as_number=2,
    )

    # A same-day correction through the mapping must survive the refresh.
    assert refresh_patient_record(person).toxicity_grade == 5


def test_a_newer_empty_ctcae_row_beats_an_older_mapping_answer():
    _types()
    person = PersonFactory()
    _mapping(status='approved', concept=_old_concept(), concept_code=OLD_CODE)
    ObservationFactory(
        person=person, observation_concept_id=OLD_ID,
        observation_source_value=OLD_CODE,
        observation_date=date(2026, 1, 1), value_as_number=4,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value='HOSPITAL-CTCAE', observation_type_concept_id=32817,
        observation_date=date(2026, 2, 1),
    )

    # The latest answer is empty; an older mapped grade must not resurrect it.
    assert refresh_patient_record(person).toxicity_grade is None


def test_derivation_reads_the_latest_answer_not_the_highest():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32865,
        observation_date=date(2026, 1, 1), value_as_number=3,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32865,
        observation_date=date(2026, 2, 1), value_as_number=1,
    )

    record = refresh_patient_record(person)

    # Latest wins even though an older answer was higher. Reading the highest
    # historical grade instead is CancerBot #6126.
    assert record.toxicity_grade == 1


def test_a_newer_answer_with_no_grade_does_not_resurrect_the_highest():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32865,
        observation_date=date(2026, 1, 1), value_as_number=4,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32865,
        observation_date=date(2026, 2, 1),
    )

    record = refresh_patient_record(person)

    # The latest answer is the answer. It is not replaced by an older, higher
    # one, and it is not interpreted as "current unresolved" here either.
    assert record.toxicity_grade is None
