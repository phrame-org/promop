"""Genomics UI/API → OMOP → projection; isolation and lossless round trips."""
import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from omop_core.models import Concept, Measurement, Note, Observation
from omop_core.services.genomics import FIELDS, list_variants, replace_variants, save_variant
from omop_core.services.patient_record_service import refresh_patient_record
from patient_portal.api.views import PatientRecordViewSet
from patient_portal.models import Identity, PatientUser
from tests.factories import ConceptFactory, MeasurementFactory, ObservationFactory, PatientRecordFactory, PersonFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup():
    person = PersonFactory()
    record = PatientRecordFactory(person=person)
    ConceptFactory(
        vocabulary__vocabulary_id='CDM',
        concept_code='CDM126',
        concept_name='measurement.measurement_id',
    )
    for field, (code, domain) in FIELDS.items():
        if not code.startswith('genomics:'):
            ConceptFactory(concept_code=code, domain__domain_id=domain)
    ConceptFactory(concept_code='81252-9')
    from django.core.management import call_command
    call_command('seed_genomics_catalog')
    staff = Identity.objects.create_user(email='genomics@example.test', password='pw', is_staff=True)
    return person, record, staff


def call(person, user, method, payload=None, variant_id=None):
    name = 'genomics' if variant_id is None else 'genomic_variant'
    request = getattr(APIRequestFactory(), method)(f'/api/v1/patient-records/{person.pk}/genomics/', payload, format='json')
    force_authenticate(request, user=user)
    kwargs = {'pk': str(person.pk)}
    if variant_id is not None:
        kwargs['variant_id'] = str(variant_id)
    return PatientRecordViewSet.as_view({method: name}, **getattr(PatientRecordViewSet, name).kwargs)(request, **kwargs)


def test_full_crud_preserves_all_fields_and_unrelated_facts(setup):
    person, record, staff = setup
    payload = {
        'gene': 'BRCA1', 'variant': 'NM_007294.4:c.68_69delAG',
        'variant_name': '185delAG', 'variant_description': 'Original laboratory narrative. ' * 20,
        'origin': 'germline', 'interpretation': 'Likely pathogenic',
        'test_date': '2026-09-01', 'genome_assembly': 'GRCh38',
        'transcript_reference_sequence_id': 'NM_007294.4',
        'amino_acid_change': 'p.Glu23ValfsTer17', 'variant_category': 'Simple variant',
        'variant_analysis_method_type': 'NGS', 'genomic_source_class': 'Germline',
        'chromosome': '17', 'cytogenetic_location': '17q21.31',
        'genomic_dna_change': 'NC_000017.11:g.43124027_43124028del',
        'allelic_frequency': 43.25, 'allelic_frequency_unit': '%',
    }
    unrelated = MeasurementFactory(person=person, value_as_string='Unrelated lab')
    response = call(person, staff, 'post', payload)
    assert response.status_code == 201, response.data
    variant_id = response.data['id']
    assert {k: response.data[k] for k in payload} == payload
    parent = Measurement.objects.get(pk=variant_id)
    assert parent.measurement_source_value == 'genomics:brca1'
    obs = Observation.objects.get(person=person, observation_source_value='genomics:variant_description')
    # Long text overflows to a linked NOTE; the component holds a truncation marker.
    if len(payload['variant_description']) > 60:
        assert '[note:' in obs.value_as_string
        note = Note.objects.get(pk=int(obs.value_as_string.split('[note:')[1].rstrip(']')))
        assert note.note_text == payload['variant_description']
    else:
        assert obs.value_as_string == payload['variant_description']
    frequency = Measurement.objects.get(person=person, measurement_source_value='81258-6')
    assert float(frequency.value_as_number) == 43.25
    assert frequency.unit_source_value == '%'
    assert frequency.measurement_event_id == variant_id
    refresh_patient_record(person)
    record.refresh_from_db()
    assert record.genetic_mutations == [response.data]
    assert call(person, staff, 'get').data == [response.data]
    assert call(person, staff, 'get', variant_id=variant_id).data == response.data

    second = call(person, staff, 'post', {**payload, 'allelic_frequency': 0})
    assert second.status_code == 201
    assert second.data['id'] != variant_id  # repeat gene / variant is a distinct test
    edited = call(person, staff, 'patch', {'amino_acid_change': '', 'allelic_frequency': 0.5, 'allelic_frequency_unit': '1'}, variant_id)
    assert edited.status_code == 200, edited.data
    assert edited.data['id'] == variant_id
    assert edited.data.get('amino_acid_change') in ('', None)
    assert edited.data['variant_description'] == payload['variant_description']
    assert edited.data['allelic_frequency'] == 0.5
    assert call(person, staff, 'delete', variant_id=variant_id).status_code == 204
    assert [v['id'] for v in list_variants(person)] == [second.data['id']]
    assert Measurement.objects.get(pk=variant_id).is_erroneous
    assert not Measurement.objects.get(pk=unrelated.pk).is_erroneous
    assert not Measurement.objects.filter(person=person, measurement_event_id=variant_id, is_erroneous=False).exists()
    assert not Observation.objects.filter(person=person, observation_event_id=variant_id, is_erroneous=False).exists()
    assert call(person, staff, 'get', variant_id=variant_id).status_code == 404


def test_cross_patient_variant_ids_are_rejected(setup):
    person, _, staff = setup
    other = PersonFactory()
    PatientRecordFactory(person=other)
    variant = save_variant(other, {'gene': 'TP53'})
    for method in ('get', 'patch', 'delete'):
        response = call(person, staff, method, {'gene': 'BRCA1'}, variant['id'])
        assert response.status_code == 404
    assert len(list_variants(other)) == 1


def test_unrelated_user_cannot_read_or_write(setup):
    person, _, _ = setup
    outsider = Identity.objects.create_user(email='outsider@example.test', password='pw')
    for method in ('get', 'post'):
        assert call(person, outsider, method, {'gene': 'TP53'}).status_code == 404


def test_patient_can_crud_own_record(setup):
    person, _, _ = setup
    patient = Identity.objects.create_user(email='self@example.test', password='pw')
    PatientUser.objects.create(identity=patient, person=person)
    ConceptFactory(concept_id=32865)
    response = call(person, patient, 'post', {'gene': 'TP53'})
    assert response.status_code == 201, response.data
    assert Measurement.objects.get(pk=response.data['id']).measurement_type_concept_id == 32865
    assert call(person, patient, 'delete', variant_id=response.data['id']).status_code == 204


def test_analyst_cannot_mutate_visible_patient(setup, monkeypatch):
    person, _, _ = setup
    analyst = Identity.objects.create_user(email='analyst@example.test', password='pw')
    monkeypatch.setattr('omop_core.authorization.can_access_patient', lambda *_: True)
    monkeypatch.setattr('omop_core.authorization.can_write_patient', lambda *_: False)
    variant = save_variant(person, {'gene': 'TP53'})
    assert call(person, analyst, 'get').status_code == 200
    for method in ('post', 'patch', 'delete'):
        response = call(person, analyst, method, {'gene': 'BRCA1'}, None if method == 'post' else variant['id'])
        assert response.status_code == 403
    assert list_variants(person) == [variant]


# --- Finding status (§2) ---


def test_status_defaults_to_present_on_new_write(setup):
    """A finding written without explicit status defaults to present."""
    person, _, _ = setup
    variant = save_variant(person, {'gene': 'TP53'})
    assert variant['status'] == 'present'
    # Status component is stored in OMOP (table depends on LOINC domain).
    assert (
        Measurement.objects.filter(
            person=person, measurement_event_id=variant['id'],
            measurement_source_value='genomics:status',
        ).exists()
        or Observation.objects.filter(
            person=person, observation_event_id=variant['id'],
            observation_source_value='genomics:status',
        ).exists()
    )


def test_status_rejects_invalid_values(setup):
    """Only present, absent and indeterminate are accepted."""
    person, _, _ = setup
    from rest_framework.exceptions import ValidationError
    with pytest.raises(ValidationError, match='status'):
        save_variant(person, {'gene': 'TP53', 'status': 'unknown'})
    with pytest.raises(ValidationError, match='status'):
        save_variant(person, {'gene': 'TP53', 'status': 'not_tested'})
    assert not Measurement.objects.filter(person=person).exists()


def test_absent_finding_writes_parent_and_contextual_components(setup):
    """An absent finding writes the parent and contextual components."""
    person, _, _ = setup
    payload = {
        'gene': 'TP53', 'status': 'absent',
        'variant_analysis_method_type': 'FISH',
        'specimen_type': 'blood', 'laboratory': 'MGH',
    }
    variant = save_variant(person, payload)
    assert variant['status'] == 'absent'
    assert variant['variant_analysis_method_type'] == 'FISH'
    assert variant['specimen_type'] == 'blood'
    assert variant['laboratory'] == 'MGH'
    parent = Measurement.objects.get(pk=variant['id'])
    assert not parent.is_erroneous


def test_empty_list_writes_no_omop_facts(setup):
    """An empty genomics list leaves the marker unknown; no OMOP facts written."""
    person, record, staff = setup
    request = APIRequestFactory().patch(
        f'/api/v1/patient-records/{person.pk}/',
        {'genomics_tp53': []}, format='json',
    )
    force_authenticate(request, user=staff)
    response = PatientRecordViewSet.as_view({'patch': 'partial_update'})(request, pk=person.person_id)
    assert response.status_code == 200
    assert response.data['genomics_tp53'] == []
    assert not Measurement.objects.filter(person=person).exists()


# --- Clone fraction (§5) ---


def test_clone_fraction_preserves_zero(setup):
    """Zero clone fraction is meaningful and not treated as missing."""
    person, _, _ = setup
    variant = save_variant(person, {
        'gene': 'TP53', 'clone_fraction': 0, 'clone_fraction_unit': '%',
    })
    assert variant['clone_fraction'] == 0.0
    row = Measurement.objects.get(person=person, measurement_source_value='genomics:clone_fraction')
    assert float(row.value_as_number) == 0.0


# --- BIDMC component alignment (§7) ---


def test_long_text_lands_in_note_and_round_trips(setup):
    """Text exceeding CDM column width is stored in a NOTE row and round-trips."""
    person, _, _ = setup
    long_text = 'A' * 200  # Well beyond the 60-char CDM limit.
    variant = save_variant(person, {
        'gene': 'TP53', 'variant_description': long_text,
    })
    assert variant['variant_description'] == long_text
    obs = Observation.objects.get(person=person, observation_source_value='genomics:variant_description')
    assert '[note:' in obs.value_as_string
    note_pk = int(obs.value_as_string.split('[note:')[1].rstrip(']'))
    note = Note.objects.get(pk=note_pk)
    assert note.note_text == long_text
    assert note.person == person


# --- Observed vs derived markers (§4) ---


def test_asserted_finding_wins_over_derived(setup):
    """When an asserted finding exists, derived is not computed."""
    person, record, staff = setup
    request = APIRequestFactory().patch(
        f'/api/v1/patient-records/{person.pk}/',
        {'genomics_complex_karyotype': [{'variant': '5 abnormalities'}]},
        format='json',
    )
    force_authenticate(request, user=staff)
    response = PatientRecordViewSet.as_view({'patch': 'partial_update'})(request, pk=person.person_id)
    assert response.status_code == 200
    entries = response.data['genomics_complex_karyotype']
    assert len(entries) == 1
    assert entries[0]['provenance'] == 'asserted'
    # No derived entry alongside the asserted one.
    assert all(e['provenance'] == 'asserted' for e in entries)


def test_a_mapping_without_a_source_value_claims_no_linked_facts(setup):
    """A genetic_mutations.* row with no source_value names no component code.

    Readers take every such mapping regardless of status, so a proposed row
    saved before its recipe was complete put '' into the code set: an edit then
    superseded every linked fact with a blank source value.
    """
    from omop_core.models import FieldConceptMapping

    person, _, _ = setup
    FieldConceptMapping.objects.create(
        field_name='genetic_mutations.not_yet_curated', status='proposed',
        omop_table='measurement', source_value='',
    )
    saved = save_variant(person, {'gene': 'TP53', 'laboratory': 'Correct laboratory'})
    link = Concept.objects.get(vocabulary_id='CDM', concept_name='measurement.measurement_id')
    blank = MeasurementFactory(
        person=person, measurement_event_id=saved['id'], meas_event_field_concept=link,
        measurement_source_value='', value_as_string='Linked fact without a code',
    )

    assert 'not_yet_curated' not in list_variants(person)[0]
    save_variant(person, {'laboratory': 'Updated laboratory'}, saved['id'])

    blank.refresh_from_db()
    assert not blank.is_erroneous
