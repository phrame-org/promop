"""Deleting a patient must not re-derive the record once per deleted row (#3284)."""
from datetime import date
from unittest import mock

import pytest

from omop_core.models import Measurement, Observation, PatientRecord, Person
from omop_core.services.patient_cleanup import delete_omop_clinical_rows

pytestmark = pytest.mark.django_db


def test_delete_clinical_rows_never_derives_the_record():
    person = Person.objects.create(person_id=991101, gender_concept_id=0, year_of_birth=1970,
                                   race_concept_id=0, ethnicity_concept_id=0)
    PatientRecord.objects.create(person=person)
    other = Person.objects.create(person_id=991102, gender_concept_id=0, year_of_birth=1970,
                                  race_concept_id=0, ethnicity_concept_id=0)
    next_id = 9_911_000
    for owner, n in ((person, 25), (other, 3)):
        for i in range(n):
            next_id += 1
            Measurement.objects.create(measurement_id=next_id, person=owner, measurement_concept_id=0, measurement_date=date(2026, 1, 1),
                                       measurement_type_concept_id=0, value_as_number=i)
        next_id += 1
        Observation.objects.create(observation_id=next_id, person=owner, observation_concept_id=0, observation_date=date(2026, 1, 1),
                                   observation_type_concept_id=0)

    with mock.patch('omop_core.services.patient_record_service.refresh_patient_record') as refresh:
        delete_omop_clinical_rows(person)

    assert refresh.call_count == 0
    assert not Measurement.objects.filter(person=person).exists()
    assert not Observation.objects.filter(person=person).exists()
    assert Measurement.objects.filter(person=other).count() == 3
    assert Observation.objects.filter(person=other).count() == 1
