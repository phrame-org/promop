"""A PatientRecord value traced to the OMOP rows behind it (#3081)."""
from datetime import date, datetime, timezone

import pytest
from rest_framework.test import APIClient

from omop_core.models import FieldConceptMapping, PatientRecord
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.provenance_service import (
    MAX_ROWS, get_field_provenance, traceable_fields,
)
from omop_core.signals import suppress_patient_record_refresh
from patient_portal.api.views import PatientRecordViewSet
from patient_portal.models import Identity
from tests.factories import (
    ConceptFactory, ConditionOccurrenceFactory, MeasurementFactory, ObservationFactory,
    PatientRecordFactory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture()
def person():
    return PatientRecordFactory().person


@pytest.fixture()
def hemoglobin():
    return ConceptFactory(concept_code='718-7', concept_name='Hemoglobin')


def result(person, concept, value, day, **extra):
    extra.setdefault('unit_source_value', 'g/dL')
    with suppress_patient_record_refresh():
        return MeasurementFactory(
            person=person, measurement_concept=concept, measurement_source_value=concept.concept_code,
            value_as_number=value, measurement_date=day, **extra)


def selected(provenance):
    return [row['id'] for row in provenance['source_rows'] if row['selected']]


def test_rows_carry_value_unit_date_datetime_and_the_omop_tab_group(person, hemoglobin):
    moment = datetime(2025, 3, 2, 8, 30, tzinfo=timezone.utc)
    row = result(person, hemoglobin, 12.5, date(2025, 3, 2), measurement_datetime=moment)
    refresh_patient_record(person)

    provenance = get_field_provenance(person, 'hemoglobin_g_dl')

    assert provenance['selection_status'] == 'identified'
    [found] = provenance['source_rows']
    assert found['id'] == row.pk
    assert (found['value'], found['unit'], found['date']) == (12.5, 'g/dL', '2025-03-02')
    assert found['datetime'].startswith('2025-03-02T08:30')
    assert found['concept_code'] == '718-7'
    assert found['focus'] == {
        'table': 'measurements', 'concept_id': hemoglobin.concept_id,
        'source_value': '718-7', 'wearable': False,
    }


def test_entered_in_error_rows_are_never_listed(person, hemoglobin):
    kept = result(person, hemoglobin, 12.5, date(2025, 1, 1))
    result(person, hemoglobin, 3.0, date(2025, 6, 1), is_erroneous=True)
    refresh_patient_record(person)

    provenance = get_field_provenance(person, 'hemoglobin_g_dl')

    assert [row['id'] for row in provenance['source_rows']] == [kept.pk]
    assert selected(provenance) == [kept.pk]


def test_entered_in_error_conditions_are_never_listed(person):
    with suppress_patient_record_refresh():
        kept = ConditionOccurrenceFactory(person=person, condition_start_date=date(2020, 1, 1))
        ConditionOccurrenceFactory(person=person, condition_start_date=date(2024, 1, 1),
                                   is_erroneous=True)

    rows = get_field_provenance(person, 'diagnosis_date')['source_rows']

    assert [row['id'] for row in rows] == [kept.pk]


def test_the_marked_row_is_the_one_derivation_used_not_the_newest(person):
    """WBC takes the newest row with a readable unit-bearing value; vitals skip a
    newer row without a number. The mark follows the extractor, not recency."""
    weight = ConceptFactory(concept_code='29463-7', concept_name='Body weight')
    used = result(person, weight, 70, date(2025, 1, 1), unit_source_value='kg')
    newer = result(person, weight, None, date(2025, 5, 1), unit_source_value='kg')
    refresh_patient_record(person)

    provenance = get_field_provenance(person, 'weight')

    assert [row['id'] for row in provenance['source_rows']] == [newer.pk, used.pk]
    assert selected(provenance) == [used.pk]


def test_a_value_the_rows_do_not_give_marks_nothing(person, hemoglobin):
    result(person, hemoglobin, 12.5, date(2025, 1, 1))
    refresh_patient_record(person)
    PatientRecord.objects.filter(person=person).update(
        hemoglobin_g_dl=9.9, user_edited_fields=['hemoglobin_g_dl'])

    provenance = get_field_provenance(person, 'hemoglobin_g_dl')

    assert provenance['selection_status'] == 'pending_edit'
    assert selected(provenance) == []
    assert len(provenance['source_rows']) == 1


def test_stale_record_lists_candidates_without_a_mark(person, hemoglobin):
    result(person, hemoglobin, 12.5, date(2025, 1, 1))
    PatientRecord.objects.filter(person=person).update(hemoglobin_g_dl=9.9)

    provenance = get_field_provenance(person, 'hemoglobin_g_dl')

    assert provenance['selection_status'] == 'candidates'
    assert selected(provenance) == []


def test_a_field_with_no_rows_says_so(person):
    provenance = get_field_provenance(person, 'hemoglobin_g_dl')
    assert provenance['selection_status'] == 'no_rows'
    assert provenance['source_rows'] == []


def test_observation_rows_of_a_two_table_field_are_found(person):
    with suppress_patient_record_refresh():
        row = ObservationFactory(person=person, observation_source_value='21905-5',
                                 value_as_string='T2', value_as_number=None)
    refresh_patient_record(person)

    provenance = get_field_provenance(person, 'tumor_stage')

    assert selected(provenance) == [row.pk]
    assert provenance['source_rows'][0]['value'] == 'T2'


def test_approved_mapping_gives_a_field_its_rows(person):
    concept = ConceptFactory(concept_code='smk-local')
    FieldConceptMapping.objects.update_or_create(
        field_name='pulmonary_function_test_result', defaults=dict(
            status='approved', concept=concept, concept_code=concept.concept_code,
            omop_table='measurement', source_value='local:pft', value_kind='boolean'))
    with suppress_patient_record_refresh():
        row = MeasurementFactory(person=person, measurement_concept=concept,
                                 measurement_source_value='local:pft', value_as_number=1)
    refresh_patient_record(person)

    assert 'pulmonary_function_test_result' in traceable_fields()
    provenance = get_field_provenance(person, 'pulmonary_function_test_result')
    assert [found['id'] for found in provenance['source_rows']] == [row.pk]
    assert selected(provenance) == [row.pk]


def test_composite_marks_the_inputs_it_is_computed_from(person):
    weight = ConceptFactory(concept_code='29463-7')
    height = ConceptFactory(concept_code='8302-2')
    rows = [result(person, weight, 70, date(2025, 1, 1), unit_source_value='kg'),
            result(person, height, 175, date(2025, 1, 1), unit_source_value='cm')]
    refresh_patient_record(person)

    provenance = get_field_provenance(person, 'bmi')

    assert sorted(selected(provenance)) == sorted(row.pk for row in rows)
    assert {row['constituent_field'] for row in provenance['source_rows']} == {'weight', 'height'}


def test_the_list_is_capped_and_keeps_the_marked_row(person):
    weight = ConceptFactory(concept_code='29463-7')
    used = result(person, weight, 70, date(2000, 1, 1), unit_source_value='kg')
    for day in range(1, MAX_ROWS + 5):
        result(person, weight, None, date(2025, 1, day), unit_source_value='kg')
    refresh_patient_record(person)

    provenance = get_field_provenance(person, 'weight')

    assert provenance['total_rows'] == MAX_ROWS + 5
    assert len(provenance['source_rows']) == MAX_ROWS
    assert selected(provenance) == [used.pk]


def test_looking_up_writes_nothing(person, hemoglobin):
    result(person, hemoglobin, 12.5, date(2025, 1, 1))
    refresh_patient_record(person)
    before = PatientRecord.objects.filter(person=person).values().get()

    get_field_provenance(person, 'hemoglobin_g_dl')

    assert PatientRecord.objects.filter(person=person).values().get() == before


def test_field_list_leaves_out_fields_with_no_omop_source():
    fields = traceable_fields()
    assert {'hemoglobin_g_dl', 'weight', 'disease', 'smoking_status'} <= set(fields)
    assert 'facility_name' not in fields
    assert 'date_of_birth' not in fields


def test_field_list_endpoint_keeps_patient_authorization(person):
    url = f'/api/v1/patient-records/{person.pk}/source-row-fields/'
    assert APIClient().get(url).status_code in (401, 403)

    stranger = Identity.objects.create_user(email='stranger@example.test', password='pw')
    client = APIClient()
    client.force_authenticate(user=stranger)
    assert client.get(url).status_code in (403, 404)

    staff = Identity.objects.create_user(email='staff@example.test', password='pw', is_staff=True)
    client.force_authenticate(user=staff)
    response = client.get(url)
    assert response.status_code == 200
    assert 'hemoglobin_g_dl' in response.data['fields']
    # The frozen legacy prefix gains no new action.
    assert not hasattr(PatientRecordViewSet, 'source_row_fields')
