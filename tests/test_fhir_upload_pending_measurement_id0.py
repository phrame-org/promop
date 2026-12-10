"""A same-day duplicate of a lab result pending in the same upload.

The lab loop keeps its rows pending under placeholder id 0 until one bulk
insert. A second same-day result with the same key updated the pending row
with ``save()``, which inserted it as id 0: an extra row for that patient,
and on the next patient's duplicate an UPDATE of row 0, moving it to them.
"""
import json
from io import BytesIO

import pytest

from omop_core.models import Measurement, PatientRecord

pytestmark = pytest.mark.django_db

HEMOGLOBIN = '718-7'


def _upload(request, family, *results):
    from rest_framework.test import APIClient

    from omop_core.services.concept_cache import concept_cache_clear
    from patient_portal.models import Identity
    from patient_portal.tests import _make_vocab_fixtures

    concept_cache_clear()
    request.addfinalizer(concept_cache_clear)
    if not Identity.objects.filter(email='id0@example.test').exists():
        _make_vocab_fixtures()
    client = APIClient()
    client.force_authenticate(Identity.objects.get_or_create(
        email='id0@example.test', defaults={'is_staff': True, 'is_superuser': True})[0])
    entries = [{'resource': {'resourceType': 'Patient', 'id': f'{family}-test',
                             'name': [{'family': family, 'given': ['Test']}],
                             'gender': 'female', 'birthDate': '1975-01-01'}}]
    for index, (when, value) in enumerate(results):
        entries.append({'resource': {
            'resourceType': 'Observation', 'id': f'{family}-hb-{index}', 'status': 'final',
            'subject': {'reference': f'Patient/{family}-test'},
            'code': {'coding': [{'system': 'http://loinc.org', 'code': HEMOGLOBIN}],
                     'text': 'Hemoglobin'},
            'effectiveDateTime': when,
            'valueQuantity': {'value': value, 'unit': 'g/dL'}}})
    payload = BytesIO(json.dumps(
        {'resourceType': 'Bundle', 'type': 'collection', 'entry': entries}).encode())
    payload.name = f'{family}.json'
    response = client.post('/api/v1/patient-records/upload_fhir/', {'file': payload},
                           format='multipart')
    assert response.status_code in (200, 201), response.data
    return PatientRecord.objects.get(person__family_name=family).person


def test_a_same_day_duplicate_stays_with_its_own_patient(request):
    morning, evening = '2024-01-15T09:00:00+00:00', '2024-01-15T16:00:00+00:00'
    alpha = _upload(request, 'Alpha', (morning, 11.0), (evening, 12.0))
    beta = _upload(request, 'Beta', (morning, 13.0), (evening, 14.0))

    rows = {(m.person_id, float(m.value_as_number))
            for m in Measurement.objects.filter(measurement_source_value=HEMOGLOBIN)}
    # One row per patient and day, carrying the bundle's last value, as before.
    assert rows == {(alpha.person_id, 12.0), (beta.person_id, 14.0)}
    assert Measurement.objects.filter(measurement_source_value=HEMOGLOBIN).count() == 2
    assert not Measurement.objects.filter(measurement_id=0).exists()
