"""A coded observation under a hospital's own code system keeps its code (#3044).

The uploader used to replace such a code with the display name at the generic
concept: nothing then held the code, so the Source Codes tab (which lists the
patient's inventory) never showed it and nobody could map it.
"""
import io
import json

import pytest
from rest_framework.test import APIClient

from omop_core.models import (
    Measurement, PatientRecord, PatientSourceCode, Person, SourceCodeConceptMapping,
)
from patient_portal.models import Identity
from tests.factories import ConceptFactory

pytestmark = pytest.mark.django_db

@pytest.fixture(autouse=True)
def _fresh_concept_cache():
    """The uploader reads its type concepts through a process-level cache.

    A concept another test's transaction created and rolled back is still in
    it, and a row written with that concept fails its foreign key at teardown.
    """
    from omop_core.services.concept_cache import concept_cache_clear
    concept_cache_clear()
    yield
    concept_cache_clear()


SYSTEM_A = 'https://hospital-a.example.test/lab'
SYSTEM_B = 'https://hospital-b.example.test/lab'


def _psa(code, system, value, text):
    return {
        'resourceType': 'Observation', 'status': 'final',
        'code': {'text': text, 'coding': [{'system': system, 'code': code, 'display': text}]},
        'subject': {'reference': 'Patient/walter'},
        'effectiveDateTime': '2026-10-01',
        'valueQuantity': {'value': value, 'unit': 'ng/mL'},
    }


def _bundle():
    patient = {'resourceType': 'Patient', 'id': 'walter',
               'name': [{'family': 'DemoProstate', 'given': ['Walter']}],
               'gender': 'male', 'birthDate': '1955-03-02'}
    resources = (patient,
                 _psa('PSA-TOT-A', SYSTEM_A, 4.2, 'PSA total'),
                 _psa('B-7731', SYSTEM_B, 3.9, 'Prostate specific Ag'))
    return {'resourceType': 'Bundle', 'type': 'collection',
            'entry': [{'resource': r} for r in resources]}


def _client():
    user = Identity.objects.filter(email='local-codes@example.test').first() \
        or Identity.objects.create_superuser(email='local-codes@example.test', password='test')
    client = APIClient()
    client.force_authenticate(user)
    return client


def _upload(client):
    payload = io.BytesIO(json.dumps(_bundle()).encode())
    payload.name = 'psa.json'
    response = client.post('/api/patient-info/upload_fhir/', {'file': payload}, format='multipart')
    assert response.status_code in (200, 201), response.data
    return Person.objects.get(family_name='DemoProstate')


def test_local_codes_reach_the_source_codes_tab_of_a_patient_who_has_inventory():
    client = _client()
    person = _upload(client)
    # The patient already holds another code, as Walter does: the tab then reads
    # the inventory only and ignores the clinical rows.
    PatientSourceCode.objects.create(
        person=person, source_value='OLD-1', source_vocabulary_id='LOINC', omop_table='measurement')
    person = _upload(client)

    held = {(r.source_vocabulary_id, r.source_value): r
            for r in PatientSourceCode.objects.filter(person=person)}
    assert (SYSTEM_A, 'PSA-TOT-A') in held and (SYSTEM_B, 'B-7731') in held
    assert held[(SYSTEM_A, 'PSA-TOT-A')].source_unit == 'ng/mL'
    assert held[(SYSTEM_A, 'PSA-TOT-A')].example_quantity == '4.2'
    assert held[(SYSTEM_A, 'PSA-TOT-A')].occurrence_count == 1  # a re-upload does not stack

    response = client.get(f'/api/v1/patient-records/{person.person_id}/source-codes/')
    assert response.status_code == 200, response.data
    listed = {(e['source_vocabulary_id'], e['source_value']) for e in response.json()['source_codes']}
    assert {(SYSTEM_A, 'PSA-TOT-A'), (SYSTEM_B, 'B-7731')} <= listed


def test_the_row_keeps_the_code_and_the_code_is_queued_for_mapping():
    person = _upload(_client())
    assert set(Measurement.objects.filter(person=person).values_list('measurement_source_value', flat=True)) \
        == {'PSA-TOT-A', 'B-7731'}
    for vocabulary, code in ((SYSTEM_A, 'PSA-TOT-A'), (SYSTEM_B, 'B-7731')):
        queued = SourceCodeConceptMapping.objects.get(
            source_vocabulary_id=vocabulary, source_code=code, organization=None)
        assert queued.status == 'proposed'
        assert queued.omop_table == 'measurement'


def test_an_approved_mapping_resolves_the_upload():
    psa = ConceptFactory(concept_code='2857-1', vocabulary_id='LOINC', domain_id='Measurement',
                         standard_concept='S')
    SourceCodeConceptMapping.objects.create(
        source_vocabulary_id=SYSTEM_A, source_code='PSA-TOT-A', omop_table='measurement',
        status='approved', target_concept=psa, source_code_description='PSA total')
    person = _upload(_client())
    row = Measurement.objects.get(person=person, measurement_source_value='PSA-TOT-A')
    assert row.measurement_concept_id == psa.concept_id
