"""#3068: ``bone_only_metastasis_status`` has its own concept.

Neither LOINC LA4202-3 (a recurrence in bone only) nor LOINC 44667-4 with the
answer Bone (bone metastases are present) says that bone is the *only* site.
The field gets a local Observation concept with a Yes / No answer, read back
as a curated assertion. Bone metastases recorded any other way leave it
unknown.
"""
import importlib
import json
from datetime import date
from io import BytesIO

import pytest
from django.apps import apps as django_apps

from omop_core.models import (
    Concept, FieldConceptMapping, Observation, PatientRecord,
)
from omop_core.services.omop_projection import (
    project_single_value, projection_for_descriptor,
)
from omop_core.services.patient_record_service import (
    _get_assertion_data, _get_biomarker_data, refresh_patient_record,
)
from omop_core.services.write_descriptor import build_writable_field_descriptor
from tests.factories import (
    ConceptFactory, DomainFactory, MeasurementFactory, ObservationFactory,
    PersonFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db

migration = importlib.import_module(
    'omop_core.migrations.0402_bone_only_metastasis_concept_3068')
FIELD = 'bone_only_metastasis_status'
CODE = 'hko:bone-only-metastasis'
SITE_OF_DISTANT_METASTASIS = '44667-4'


def _seed():
    migration.seed_bone_only_metastasis(django_apps, None)
    return Concept.objects.get(vocabulary_id='phrame-observation', concept_code=CODE)


def _answer(person, concept, value, on, table='observation'):
    if table == 'observation':
        return ObservationFactory(
            person=person, observation_concept=concept,
            observation_source_value=CODE, observation_date=on, **value)
    return MeasurementFactory(
        person=person, measurement_concept=concept,
        measurement_source_value=CODE, measurement_date=on, **value)


# --- migration ----------------------------------------------------------------

def test_migration_mints_the_concept_and_maps_the_field_to_it():
    concept = _seed()

    assert concept.concept_id == migration.CONCEPT_ID
    assert concept.concept_name == 'Bone-only metastasis'
    assert concept.domain_id == 'Observation'
    assert concept.standard_concept is None
    assert concept.source == 'HealthKey'

    mapping = FieldConceptMapping.objects.get(field_name=FIELD)
    assert mapping.concept_id == concept.concept_id
    assert (mapping.status, mapping.omop_table, mapping.value_kind) == (
        'approved', 'observation', 'boolean')
    assert mapping.source_value == CODE
    assert mapping.provenance == 'curator'


def test_migration_replaces_the_la4202_mapping_without_inheriting_its_shape():
    la4202 = ConceptFactory(concept_code='LA4202-3', concept_name='Distant recurrence in bone only')
    FieldConceptMapping.objects.create(
        field_name=FIELD, concept=la4202, vocabulary_id='LOINC',
        concept_code='LA4202-3', omop_table='Measurement', source_value='',
        value_kind='', unit='mg', value_vocabulary='LOINC', multiple=True,
        status='approved', provenance='system_generated',
    )

    concept = _seed()

    mapping = FieldConceptMapping.objects.get(field_name=FIELD)
    assert mapping.concept_id == concept.concept_id
    assert mapping.concept_code == CODE
    assert (mapping.unit, mapping.value_vocabulary, mapping.multiple) == ('', '', False)
    assert FieldConceptMapping.objects.filter(field_name=FIELD).count() == 1


def test_migration_is_idempotent():
    first = _seed()
    second = _seed()

    assert first.pk == second.pk
    assert Concept.objects.filter(concept_code=CODE).count() == 1


def test_migration_mints_above_the_highest_id_when_its_id_is_taken():
    VocabularyFactory(vocabulary_id='HK-Other')
    ConceptFactory(concept_id=migration.CONCEPT_ID, concept_code='hko:other',
                   vocabulary_id='HK-Other')
    ConceptFactory(concept_id=2_100_009_000, concept_code='hko:higher',
                   vocabulary_id='HK-Other')

    concept = _seed()

    assert concept.concept_id == 2_100_009_001
    assert FieldConceptMapping.objects.get(field_name=FIELD).concept_id == 2_100_009_001


def test_the_fixture_copy_matches_the_migration():
    from omop_core.concept_fixtures import _CONCEPTS

    rows = [r for r in _CONCEPTS
            if (r['vocabulary_id'], r['concept_code']) == ('phrame-observation', CODE)]
    assert len(rows) == 1
    row = rows[0]
    assert row['concept_id'] == migration.CONCEPT_ID
    assert row['concept_name'] == migration.CONCEPT_NAME
    assert row['domain_id'] == 'Observation'
    assert row['source'] == 'HealthKey'
    assert row['standard_concept'] is None


def test_the_curation_fixture_matches_the_migration():
    from pathlib import Path

    import omop_core

    path = Path(omop_core.__file__).parent / 'data' / 'field_curation_v1.json'
    data = json.loads(path.read_text())
    rows = data['mappings'] if isinstance(data, dict) else data
    rows = [r for r in rows if r.get('field_name') == FIELD]
    assert len(rows) == 1
    row = rows[0]
    assert (row['vocabulary_id'], row['concept_code'], row['concept_id']) == (
        'phrame-observation', CODE, migration.CONCEPT_ID)
    assert (row['omop_table'], row['value_kind'], row['source_value'], row['status']) == (
        'observation', 'boolean', CODE, 'approved')


# --- descriptor and write round-trip -----------------------------------------

def test_the_field_is_writable_with_a_projection_to_the_local_concept():
    concept = _seed()

    entry = build_writable_field_descriptor()[FIELD]

    assert entry['writable'] is True
    assert 'OMOP recipe issue' not in (entry.get('reason') or '')
    projection = projection_for_descriptor(entry)
    assert projection['concept_id'] == concept.concept_id
    assert projection['omop_table'] == 'observation'
    assert projection['source_value'] == CODE


@pytest.mark.parametrize('answer', [True, False])
def test_a_written_answer_is_read_back(answer):
    concept = _seed()
    person = PersonFactory()
    projection = projection_for_descriptor(build_writable_field_descriptor()[FIELD])

    assert project_single_value(person, FIELD, answer, projection)

    row = Observation.objects.get(person=person, observation_concept_id=concept.concept_id)
    assert row.observation_source_value == CODE
    assert refresh_patient_record(person).bone_only_metastasis_status is answer


# --- reader --------------------------------------------------------------------

@pytest.mark.parametrize('table,value,expected', [
    ('observation', {'value_as_string': 'Yes'}, True),
    ('observation', {'value_as_string': 'No'}, False),
    # The FHIR importer writes valueBoolean as 1/0 into a Measurement.
    ('measurement', {'value_as_number': 1}, True),
    ('measurement', {'value_as_number': 0}, False),
])
def test_an_answer_in_either_table_is_read(table, value, expected):
    concept = _seed()
    person = PersonFactory()
    _answer(person, concept, value, date(2026, 1, 1), table=table)

    assert refresh_patient_record(person).bone_only_metastasis_status is expected


@pytest.mark.parametrize('value', [{'value_as_string': 'Bone'}, {'value_as_number': 2}])
def test_an_unusable_answer_leaves_it_unknown(value):
    concept = _seed()
    person = PersonFactory()
    _answer(person, concept, value, date(2026, 1, 1))

    assert FIELD not in _get_assertion_data(person)


def test_the_newest_answer_wins():
    concept = _seed()
    person = PersonFactory()
    _answer(person, concept, {'value_as_string': 'Yes'}, date(2025, 1, 1))
    _answer(person, concept, {'value_as_string': 'No'}, date(2026, 1, 1))

    assert refresh_patient_record(person).bone_only_metastasis_status is False


def _site_of_distant_metastasis(person, value):
    concept = ConceptFactory(
        concept_code=SITE_OF_DISTANT_METASTASIS,
        concept_name='Site of distant metastasis in Breast tumor',
        domain=DomainFactory(domain_id='Observation', domain_name='Observation'),
    )
    return ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value=SITE_OF_DISTANT_METASTASIS,
        observation_date=date(2026, 1, 1), **value)


@pytest.mark.parametrize('value', [
    {'value_as_number': 1}, {'value_as_string': 'Bone'}, {'value_as_string': 'yes'},
])
def test_a_site_of_distant_metastasis_record_does_not_populate_it(value):
    person = PersonFactory()
    _site_of_distant_metastasis(person, value)

    assert FIELD not in _get_biomarker_data(person)
    assert FIELD not in _get_assertion_data(person)
    assert refresh_patient_record(person).bone_only_metastasis_status is None


def test_a_concept_named_bone_only_metastasis_does_not_populate_it():
    """Only the reviewed code answers; a name match is not an assertion."""
    person = PersonFactory()
    concept = ConceptFactory(
        concept_code='local-bom', concept_name='Bone only metastasis',
        domain=DomainFactory(domain_id='Observation', domain_name='Observation'),
    )
    ObservationFactory(person=person, observation_concept=concept,
                       observation_source_value='local-bom',
                       observation_date=date(2026, 1, 1), value_as_string='yes')

    assert refresh_patient_record(person).bone_only_metastasis_status is None


def test_a_value_derived_from_44667_4_is_cleared_but_a_pending_edit_is_kept():
    derived, edited = PersonFactory(), PersonFactory()
    for person in (derived, edited):
        _site_of_distant_metastasis(person, {'value_as_number': 1})
    PatientRecord.objects.filter(person=derived).update(**{FIELD: True})
    PatientRecord.objects.filter(person=edited).update(
        **{FIELD: True, 'user_edited_fields': [FIELD]})

    assert refresh_patient_record(derived).bone_only_metastasis_status is None
    assert refresh_patient_record(edited).bone_only_metastasis_status is True


# --- FHIR upload ----------------------------------------------------------------

def _upload(request, observation):
    from rest_framework.test import APIClient

    from omop_core.services.concept_cache import concept_cache_clear
    from patient_portal.models import Identity
    from patient_portal.tests import _make_vocab_fixtures

    concept_cache_clear()
    request.addfinalizer(concept_cache_clear)
    _make_vocab_fixtures()
    client = APIClient()
    client.force_authenticate(
        Identity.objects.create_superuser(email='bone-only@example.test', password='test'))
    patient = {'resourceType': 'Patient', 'id': 'bone-only-test',
               'name': [{'family': 'BoneOnly', 'given': ['Test']}],
               'gender': 'female', 'birthDate': '1975-01-01'}
    observation = {'resourceType': 'Observation', 'id': 'obs-bone-only',
                   'status': 'final', 'subject': {'reference': 'Patient/bone-only-test'},
                   'effectiveDateTime': '2024-01-15', **observation}
    bundle = {'resourceType': 'Bundle', 'type': 'collection',
              'entry': [{'resource': patient}, {'resource': observation}]}
    payload = BytesIO(json.dumps(bundle).encode())
    payload.name = 'bone-only.json'
    response = client.post('/api/v1/patient-records/upload_fhir/', {'file': payload},
                           format='multipart')
    assert response.status_code in (200, 201), response.data
    return PatientRecord.objects.get(person__family_name='BoneOnly')


def test_an_imported_site_of_distant_metastasis_does_not_populate_it(request):
    # Regression guard: the upload's 44667-4 branch never reached the record
    # before #3068 either (its patch dict was never applied); this pins that
    # an import still does not answer the field now the branch is gone.
    record = _upload(request, {
        'code': {'coding': [{'system': 'http://loinc.org', 'code': SITE_OF_DISTANT_METASTASIS,
                             'display': 'Bone only metastasis'}],
                 'text': 'Bone only metastasis'},
        'valueBoolean': True,
    })

    assert record.bone_only_metastasis_status is None
    # Control: the import did store the fact; it just does not answer the field.
    from omop_core.models import Measurement
    assert Measurement.objects.filter(
        person=record.person, measurement_source_value=SITE_OF_DISTANT_METASTASIS).exists()


@pytest.mark.parametrize('answer', [True, False])
def test_an_imported_local_answer_populates_it(request, answer):
    from omop_core.services.local_code_system import LOCAL_CODE_SYSTEM

    _seed()
    record = _upload(request, {
        'code': {'coding': [{'system': LOCAL_CODE_SYSTEM, 'code': CODE,
                             'display': 'Bone-only metastasis'}],
                 'text': 'Bone-only metastasis'},
        'valueBoolean': answer,
    })

    assert record.bone_only_metastasis_status is answer
