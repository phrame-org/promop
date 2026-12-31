"""More than one concept per field mapping (#3008)."""
from datetime import date
from types import SimpleNamespace

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from omop_core.models import FieldConceptMapping, FieldConceptMappingConcept, GroupAccess
from omop_core.services import field_curation_transfer
from omop_core.services.omop_projection import curated_values_from_snapshot
from omop_core.signals import suppress_patient_record_refresh
from patient_portal.models import Identity
from tests.factories import ConceptFactory, ObservationFactory, OrganizationFactory, PatientRecordFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def mapping():
    primary = ConceptFactory(concept_code='primary-note')
    return FieldConceptMapping.objects.create(
        field_name='supportive_therapies', concept=primary, omop_table='observation',
        source_value='', value_kind='string', status='approved',
    )


def _row(person, concept, code, value, day):
    with suppress_patient_record_refresh():
        return ObservationFactory(
            person=person, observation_concept=concept, observation_source_value=code,
            value_as_string=value, value_as_number=None, observation_date=day,
        )


def _read(*rows):
    return curated_values_from_snapshot(SimpleNamespace(measurements=[], observations=list(rows)))


def test_an_approved_additional_concept_feeds_the_field(mapping):
    person = PatientRecordFactory().person
    other = ConceptFactory(concept_code='other-note')
    FieldConceptMappingConcept.objects.create(mapping=mapping, concept=other, status='approved')
    row = _row(person, other, 'other-note', 'From the other code', date(2026, 1, 1))
    assert _read(row) == {'supportive_therapies': 'From the other code'}


def test_the_latest_fact_across_the_concepts_wins(mapping):
    person = PatientRecordFactory().person
    other = ConceptFactory(concept_code='other-note')
    FieldConceptMappingConcept.objects.create(mapping=mapping, concept=other, status='approved')
    old = _row(person, mapping.concept, 'primary-note', 'Older primary', date(2026, 1, 1))
    new = _row(person, other, 'other-note', 'Newer other', date(2026, 2, 1))
    assert _read(old, new) == {'supportive_therapies': 'Newer other'}
    newer_primary = _row(person, mapping.concept, 'primary-note', 'Newest primary', date(2026, 3, 1))
    assert _read(newer_primary, new, old) == {'supportive_therapies': 'Newest primary'}


@pytest.mark.parametrize('status', ['proposed', 'rejected'])
def test_an_unapproved_additional_concept_is_not_read(mapping, status):
    person = PatientRecordFactory().person
    other = ConceptFactory(concept_code='other-note')
    FieldConceptMappingConcept.objects.create(mapping=mapping, concept=other, status=status)
    assert _read(_row(person, other, 'other-note', 'Unapproved', date(2026, 1, 1))) == {}


def test_reading_additional_concepts_costs_no_extra_query(mapping):
    person = PatientRecordFactory().person
    for n in range(3):
        FieldConceptMappingConcept.objects.create(
            mapping=mapping, concept=ConceptFactory(concept_code=f'x-{n}'), status='approved')
    row = _row(person, mapping.concept, 'primary-note', 'Primary', date(2026, 1, 1))
    with CaptureQueriesContext(connection) as queries:
        _read(row)
    assert len(queries) == 1


# ── API ─────────────────────────────────────────────────────────────────

def _client(**identity):
    client = APIClient()
    client.force_authenticate(Identity.objects.create_user(email='x@example.test', **identity))
    return client


def _role_client(role):
    identity = Identity.objects.create_user(email=f'{role}@example.test')
    GroupAccess.objects.create(identity=identity, org=OrganizationFactory(), role=role)
    client = APIClient()
    client.force_authenticate(identity)
    return client


def _url(mapping, extra=None):
    base = f'/api/v1/field-mappings/{mapping.pk}/additional-concepts/'
    return base if extra is None else f'{base}{extra}/'


def test_staff_adds_approved_and_it_is_listed_and_on_the_mapping(mapping):
    client = _client(is_staff=True)
    other = ConceptFactory(concept_code='other-note')
    response = client.post(_url(mapping), {'concept_id': other.concept_id, 'status': 'approved'}, format='json')
    assert response.status_code == 201, response.data
    assert response.data['status'] == 'approved'
    assert [e['concept_id'] for e in client.get(_url(mapping)).data] == [other.concept_id]
    detail = client.get(f'/api/v1/field-mappings/{mapping.pk}/').data
    assert [e['concept_code'] for e in detail['additional_concepts']] == ['other-note']


def test_an_analyst_proposes_but_cannot_approve(mapping):
    client = _role_client('analyst')
    other = ConceptFactory(concept_code='other-note')
    assert client.post(_url(mapping), {'concept_id': other.concept_id, 'status': 'approved'},
                       format='json').status_code == 403
    created = client.post(_url(mapping), {'concept_id': other.concept_id}, format='json')
    assert created.status_code == 201 and created.data['status'] == 'proposed'
    extra_id = created.data['id']
    assert client.patch(_url(mapping, extra_id), {'status': 'approved'}, format='json').status_code == 403
    assert client.delete(_url(mapping, extra_id)).status_code == 204


def test_a_doctor_reads_but_cannot_write(mapping):
    client = _role_client('doctor')
    assert client.get(_url(mapping)).status_code == 200
    other = ConceptFactory(concept_code='other-note')
    assert client.post(_url(mapping), {'concept_id': other.concept_id}, format='json').status_code == 403


def test_a_patient_and_the_signed_out_are_refused(mapping):
    assert _role_client('patient').get(_url(mapping)).status_code == 403
    assert APIClient().get(_url(mapping)).status_code in (401, 403)


def test_refusals_are_400s_naming_a_code(mapping):
    client = _client(is_staff=True)
    other = ConceptFactory(concept_code='other-note')
    body = {'concept_id': other.concept_id}
    assert client.post(_url(mapping), body, format='json').status_code == 201
    assert client.post(_url(mapping), body, format='json').data['code'] == 'duplicate'
    assert client.post(_url(mapping), {'concept_id': mapping.concept_id}, format='json').data['code'] == 'primary'
    assert client.post(_url(mapping), {'concept_id': 987654}, format='json').data['code'] == 'unknown_concept'
    assert client.post(_url(mapping), {}, format='json').status_code == 400


def test_a_key_another_field_uses_cannot_be_approved(mapping):
    client = _client(is_staff=True)
    taken = ConceptFactory(concept_code='taken')
    FieldConceptMapping.objects.create(
        field_name='other_field', concept=taken, omop_table='observation',
        source_value='taken', status='approved')
    response = client.post(_url(mapping), {'concept_id': taken.concept_id, 'status': 'approved'}, format='json')
    assert response.status_code == 400 and response.data['code'] == 'key_in_use'


def test_unknown_mapping_is_404():
    assert _client(is_staff=True).get('/api/v1/field-mappings/999999/additional-concepts/').status_code == 404


def test_deleting_the_mapping_removes_them(mapping):
    FieldConceptMappingConcept.objects.create(
        mapping=mapping, concept=ConceptFactory(concept_code='o'), status='approved')
    mapping.delete()
    assert not FieldConceptMappingConcept.objects.exists()


# ── Curation transfer ───────────────────────────────────────────────────

def test_additional_concepts_travel_with_the_curation_payload(mapping):
    other = ConceptFactory(concept_code='other-note', vocabulary_id='LOINC')
    FieldConceptMappingConcept.objects.create(mapping=mapping, concept=other, status='approved')
    payload = field_curation_transfer.read_payload('default', tables=('mappings',))
    row = next(r for r in payload['mappings'] if r['field_name'] == 'supportive_therapies')
    assert row['additional_concepts'] == [
        {'vocabulary_id': 'LOINC', 'concept_code': 'other-note', 'source_value': '', 'status': 'approved'}]
    FieldConceptMappingConcept.objects.all().delete()
    field_curation_transfer.apply_payload(payload, tables=('mappings',))
    restored = FieldConceptMappingConcept.objects.get()
    assert restored.concept_id == other.concept_id and restored.status == 'approved'
    # A payload with no key leaves them alone.
    del row['additional_concepts']
    field_curation_transfer.apply_payload(payload, tables=('mappings',))
    assert FieldConceptMappingConcept.objects.count() == 1


def test_a_payload_without_any_stays_unchanged(mapping):
    payload = field_curation_transfer.read_payload('default', tables=('mappings',))
    assert all('additional_concepts' not in r for r in payload['mappings'])


@pytest.mark.parametrize('answer,stored', [(1, False), (0, True)])
def test_an_additional_concept_answers_in_its_own_sense(answer, stored):
    """"Substance abuse: yes" is "no substance use: no", whatever the primary concept is."""
    primary = ConceptFactory(concept_code='no-substance-use')
    abuse = ConceptFactory(concept_code='424848002')
    field_mapping, _ = FieldConceptMapping.objects.update_or_create(
        field_name='no_substance_use_status', defaults=dict(
            concept=primary, omop_table='observation', source_value='',
            value_kind='boolean', status='approved'))
    FieldConceptMappingConcept.objects.create(
        mapping=field_mapping, concept=abuse, source_value='abuse-local', status='approved')
    person = PatientRecordFactory().person
    with suppress_patient_record_refresh():
        row = ObservationFactory(
            person=person, observation_concept=abuse, observation_source_value='abuse-local',
            value_as_number=answer, value_as_string=None, observation_date=date(2026, 1, 1))
        own = ObservationFactory(
            person=person, observation_concept=primary, observation_source_value='no-substance-use',
            value_as_number=answer, value_as_string=None, observation_date=date(2025, 1, 1))
    assert _read(row)['no_substance_use_status'] is stored
    assert _read(row, own)['no_substance_use_status'] is stored
    # The primary concept keeps its own sense.
    assert _read(own)['no_substance_use_status'] is not stored
