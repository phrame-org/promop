"""#5986: qualitative hepatic/haematological adequacy answers on PatientRecord.

The patient's answer is a stored fact, not an OMOP derivation. It is editable
through the normal PatientRecord PATCH (KIND_DIRECT, no projection), survives a
refresh, and is offered as a tri-state control (Yes / No / Unknown).
"""
import pytest
from rest_framework.test import APIClient

from omop_core.models import FieldConceptMapping, PatientRecord
from omop_core.services.patient_record_service import (
    PATIENT_RECORD_OMOP_MAPPED_FIELDS,
    _OMOP_DERIVED_FIELDS,
    refresh_patient_record,
)
from omop_core.services.write_descriptor import (
    KIND_DIRECT,
    build_writable_field_descriptor,
)
from patient_portal.models import Identity
from tests.factories import (
    ConceptFactory, ObservationFactory, PatientRecordFactory, PersonFactory,
)

pytestmark = pytest.mark.django_db

FIELDS = ('hepatic_adequacy_status', 'haematological_adequacy_status')


def test_the_answers_are_nullable_and_default_to_unknown():
    record = PatientRecordFactory()

    for field in FIELDS:
        assert getattr(record, field) is None


def test_answers_round_trip_through_the_patient_record_api():
    admin = Identity.objects.create_superuser(
        email='adequacy-admin@test.com', password='testpass')
    client = APIClient()
    client.force_authenticate(user=admin)
    person = PersonFactory()
    PatientRecordFactory(person=person)
    url = f'/api/v1/patient-records/{person.person_id}/'

    response = client.patch(url, {
        'hepatic_adequacy_status': False,
        'haematological_adequacy_status': True,
    }, format='json')
    assert response.status_code == 200

    record = PatientRecord.objects.get(person=person)
    assert record.hepatic_adequacy_status is False
    assert record.haematological_adequacy_status is True

    # Unknown is expressible, and only the named answer changes.
    response = client.patch(url, {'hepatic_adequacy_status': None}, format='json')
    assert response.status_code == 200
    record.refresh_from_db()
    assert record.hepatic_adequacy_status is None
    assert record.haematological_adequacy_status is True


def test_the_descriptor_offers_both_answers_as_tri_state_direct_fields():
    descriptor = build_writable_field_descriptor()

    for field in FIELDS:
        entry = descriptor[field]
        assert entry['kind'] == KIND_DIRECT
        assert entry['writable'] is True
        assert entry['target'] == 'patient_record'
        assert entry['value_kind'] == 'boolean'
        assert entry['tri_state'] is True
        assert 'projection' not in entry
        assert field in PATIENT_RECORD_OMOP_MAPPED_FIELDS
        assert field not in _OMOP_DERIVED_FIELDS


def test_a_refresh_does_not_clear_the_answers():
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person,
        hepatic_adequacy_status=False,
        haematological_adequacy_status=True,
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.hepatic_adequacy_status is False
    assert refreshed.haematological_adequacy_status is True


def test_an_approved_mapping_cannot_turn_the_answer_into_a_projection():
    """The answer stays a record fact even if a curator maps a concept."""
    FieldConceptMapping.objects.create(
        field_name='hepatic_adequacy_status',
        concept=ConceptFactory(),
        vocabulary_id='SNOMED',
        concept_code='TEST-ADEQUACY',
        omop_table='observation',
        status='approved',
    )

    entry = build_writable_field_descriptor()['hepatic_adequacy_status']

    assert entry['kind'] == KIND_DIRECT
    assert entry['writable'] is True
    assert 'projection' not in entry


def test_refresh_cannot_populate_the_answer_from_an_approved_observation():
    person = PersonFactory()
    PatientRecordFactory(person=person, hepatic_adequacy_status=None)
    concept = ConceptFactory()
    FieldConceptMapping.objects.create(
        field_name='hepatic_adequacy_status',
        concept=concept,
        vocabulary_id='SNOMED',
        concept_code='OBS-ADEQUACY',
        source_value='OBS-ADEQUACY',
        omop_table='observation',
        status='approved',
    )
    ObservationFactory(
        person=person,
        observation_concept=concept,
        observation_source_value='OBS-ADEQUACY',
        value_as_number=1,
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.hepatic_adequacy_status is None
