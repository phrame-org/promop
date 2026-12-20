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


def _person(pid):
    return Person.objects.create(person_id=pid, gender_concept_id=0, year_of_birth=1970,
                                 race_concept_id=0, ethnicity_concept_id=0)


def test_the_helper_alone_never_derives_when_collector_deleted_rows_go():
    """Condition, drug and procedure rows are deleted through the collector, so their post_delete
    receivers fire unless the helper itself suppresses the refresh (no outer suppression here)."""
    from omop_core.models import ConditionOccurrence, DrugExposure, ProcedureOccurrence
    from tests.factories import ConceptFactory, ConditionOccurrenceFactory, DrugExposureFactory

    person = _person(991210)
    PatientRecord.objects.create(person=person)
    ConditionOccurrenceFactory.create_batch(3, person=person)
    DrugExposureFactory.create_batch(3, person=person)
    kind = ConceptFactory(concept_name='Procedure type', concept_code='TYPE-PROC')
    for n in range(3):
        ProcedureOccurrence.objects.create(
            procedure_occurrence_id=9_912_100 + n, person=person, procedure_concept=ConceptFactory(),
            procedure_date=date(2026, 1, 1), procedure_type_concept=kind)

    with mock.patch('omop_core.services.patient_record_service.refresh_patient_record') as refresh:
        delete_omop_clinical_rows(person)

    assert refresh.call_count == 0
    assert not ConditionOccurrence.objects.filter(person=person).exists()
    assert not DrugExposure.objects.filter(person=person).exists()
    assert not ProcedureOccurrence.objects.filter(person=person).exists()


def test_nothing_hangs_off_the_rows_that_are_deleted_without_the_collector():
    """``_raw_delete`` skips cascades and signals, so Measurement and Observation must have no
    dependents. This sees model relations (including from other apps); a bare-id column or a
    GenericForeignKey reference, such as MeasurementOwnership or ProvenanceRecord, is not covered
    and is deleted explicitly in ``delete_unkeyed_rows`` / ``delete_provenance``."""
    from django.apps import apps

    for model in (Measurement, Observation):
        assert not model._meta.related_objects, model._meta.related_objects
        dependents = [(m._meta.label, f.name) for m in apps.get_models() for f in m._meta.get_fields()
                      if f.is_relation and f.related_model is model and f.concrete]
        assert dependents == [], f'{model._meta.label} gained a dependent: {dependents}'


def test_the_per_person_delete_removes_measurement_ownership_rows():
    from omop_core.models import MeasurementOwnership

    person = _person(991201)
    Measurement.objects.create(measurement_id=9_912_001, person=person, measurement_concept_id=0,
                               measurement_date=date(2026, 1, 1), measurement_type_concept_id=0)
    MeasurementOwnership.objects.create(measurement_id=9_912_001, visit_occurrence_id=77)
    delete_omop_clinical_rows(person)
    assert not MeasurementOwnership.objects.filter(measurement_id=9_912_001).exists()


def test_the_flag_is_on_inside_the_helper_and_restored_after_a_failed_delete():
    from omop_core import signals

    person = _person(991202)
    seen = []

    def fail(*args, **kwargs):
        seen.append(getattr(signals._suppress, 'active', False))
        raise RuntimeError('boom')

    with mock.patch('omop_core.services.patient_cleanup.Episode.objects') as episodes:
        episodes.filter.side_effect = fail
        with pytest.raises(RuntimeError):
            delete_omop_clinical_rows(person)
    assert seen == [True]
    assert getattr(signals._suppress, 'active', False) is False


def _staff_client():
    from rest_framework.test import APIClient
    from patient_portal.models import Identity

    user = Identity.objects.create_user(email='delete-hardening@example.test', is_staff=True)
    client = APIClient()
    client.force_authenticate(user)
    return client


def _refresh_fires_again():
    """A post_delete receiver runs the refresh once suppression is over: proves the flag was restored."""
    from tests.factories import ConditionOccurrenceFactory

    row = ConditionOccurrenceFactory(person=_person(991299))
    with mock.patch('omop_core.services.patient_record_service.refresh_patient_record') as refresh:
        row.delete()
    return refresh.call_count > 0


def test_bulk_delete_removes_the_person_and_record_and_restores_the_refresh():
    from tests.factories import MeasurementFactory, ObservationFactory, PatientRecordFactory

    record = PatientRecordFactory()
    person_id = record.person_id
    MeasurementFactory(person=record.person, value_as_number=1)
    ObservationFactory(person=record.person)
    response = _staff_client().delete('/api/patient-info/bulk_delete/', {'person_ids': [person_id]}, format='json')
    assert response.status_code == 200, response.data
    assert response.data['deleted_count'] == 1 and response.data['errors'] == []
    assert not PatientRecord.objects.filter(person_id=person_id).exists()
    assert not Person.objects.filter(person_id=person_id).exists()
    assert not Measurement.objects.filter(person_id=person_id).exists()
    assert not Observation.objects.filter(person_id=person_id).exists()
    assert _refresh_fires_again()


def test_bulk_delete_filtered_deletes_only_the_filtered_person_and_their_rows():
    """Filtered by ``disease``, a parameter ``_apply_patient_list_filters`` reads."""
    from tests.factories import MeasurementFactory, ObservationFactory, PatientRecordFactory

    keep = PatientRecordFactory()
    remove = PatientRecordFactory()
    removed_person = remove.person_id
    MeasurementFactory(person=remove.person, value_as_number=1)
    ObservationFactory(person=remove.person)
    kept_measurement = MeasurementFactory(person=keep.person, value_as_number=2)
    # Set after the rows exist: creating them re-derives the record and would reset ``disease``.
    PatientRecord.objects.filter(pk=keep.pk).update(disease='chronic lymphocytic leukemia')
    PatientRecord.objects.filter(pk=remove.pk).update(disease='mantle cell lymphoma')
    response = _staff_client().delete('/api/patient-info/bulk_delete_filtered/?disease=mantle%20cell%20lymphoma')
    assert response.status_code == 200, response.data
    assert response.data['deleted_count'] == 1 and response.data['errors'] == []
    assert PatientRecord.objects.filter(pk=keep.pk).exists()
    assert Measurement.objects.filter(pk=kept_measurement.pk).exists()
    assert not PatientRecord.objects.filter(person_id=removed_person).exists()
    assert not Person.objects.filter(person_id=removed_person).exists()
    assert not Measurement.objects.filter(person_id=removed_person).exists()
    assert not Observation.objects.filter(person_id=removed_person).exists()
    assert _refresh_fires_again()
