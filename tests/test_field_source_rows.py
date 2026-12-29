"""A PatientRecord value traced to the OMOP rows behind it (#3081)."""
from datetime import date, datetime, timezone

import pytest
from rest_framework.test import APIClient

from omop_core.models import FieldConceptMapping, FieldFormula, PatientRecord, ProcedureOccurrence
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.provenance_service import (
    MAX_ROWS, get_field_provenance, traceable_fields,
)
from omop_core.signals import suppress_patient_record_refresh
from patient_portal.api.views import PatientRecordViewSet
from patient_portal.models import Identity
from tests.factories import (
    ConceptFactory, ConditionOccurrenceFactory, DrugExposureFactory, MeasurementFactory,
    ObservationFactory, PatientRecordFactory,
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


# ── Composites mark inputs only when the composite itself is confirmed ───────


@pytest.fixture()
def receptors(person):
    er = ConceptFactory(concept_code='16112-5')
    pr = ConceptFactory(concept_code='16113-3')
    rows = {}
    with suppress_patient_record_refresh():
        for name, concept, answer in (('er', er, 'Positive'), ('pr', pr, 'Negative')):
            rows[name] = MeasurementFactory(
                person=person, measurement_concept=concept, measurement_source_value=concept.concept_code,
                value_as_number=None, value_as_string=answer, measurement_date=date(2025, 1, 1))
    refresh_patient_record(person)
    return rows


def test_hr_positive_marks_only_the_positive_receptor(person, receptors):
    provenance = get_field_provenance(person, 'hr_status')
    assert provenance['current_value'] == 'HR+'
    assert selected(provenance) == [receptors['er'].pk]


@pytest.mark.parametrize('change', [
    {'user_edited_fields': ['hr_status']},   # a pending edit that happens to agree
    {'hr_status': 'HR-'},                    # not what the receptors give
])
def test_unconfirmed_composite_marks_no_input(person, receptors, change):
    PatientRecord.objects.filter(person=person).update(**change)
    provenance = get_field_provenance(person, 'hr_status')
    assert selected(provenance) == []
    assert len(provenance['source_rows']) == 2


def test_formula_overridden_composite_marks_no_input(person, receptors):
    FieldFormula.objects.update_or_create(
        field_name='hr_status', defaults={'formula': '"HR+"', 'is_active': True})
    assert selected(get_field_provenance(person, 'hr_status')) == []


def test_stale_bmi_marks_no_input(person):
    result(person, ConceptFactory(concept_code='29463-7'), 70, date(2025, 1, 1), unit_source_value='kg')
    result(person, ConceptFactory(concept_code='8302-2'), 175, date(2025, 1, 1), unit_source_value='cm')
    refresh_patient_record(person)
    PatientRecord.objects.filter(person=person).update(bmi=40)
    assert selected(get_field_provenance(person, 'bmi')) == []


@pytest.mark.parametrize('with_egfr', [True, False])
def test_renal_adequacy_uses_creatinine_only_without_egfr(person, with_egfr):
    creatinine = result(person, ConceptFactory(concept_code='2160-0'), 1.0, date(2025, 1, 1),
                        unit_source_value='mg/dL')
    egfr = None
    if with_egfr:
        egfr = result(person, ConceptFactory(concept_code='62238-1'), 80, date(2025, 1, 1),
                      unit_source_value='mL/min/1.73m2')
    refresh_patient_record(person)

    provenance = get_field_provenance(person, 'renal_adequacy_status')

    assert selected(provenance) == [(egfr or creatinine).pk]


# ── The existing endpoints keep their keys ───────────────────────────────────


@pytest.mark.parametrize('prefix', ['/api/v1/patient-records', '/api/patient-info'])
def test_drug_rows_keep_start_date(person, prefix):
    with suppress_patient_record_refresh():
        DrugExposureFactory(person=person)
    client = APIClient()
    client.force_authenticate(user=Identity.objects.create_user(
        email='staff@example.test', password='pw', is_staff=True))

    response = client.get(f'{prefix}/{person.pk}/field-provenance/first_line_therapy/')

    [row] = response.data['source_rows']
    assert row['start_date'] == row['date'] == '2023-01-01'
    assert row['end_date'] == '2023-06-30'


# ── The cap follows the selection rule ───────────────────────────────────────


def drugs(person, count):
    with suppress_patient_record_refresh():
        return [DrugExposureFactory(person=person, drug_exposure_start_date=date(2020, 1, day))
                for day in range(1, count + 1)]


@pytest.mark.parametrize('field,kept,first_day', [
    ('first_line_therapy', 'oldest', 1),
    ('later_therapy', 'newest', MAX_ROWS + 5),
])
def test_cut_list_keeps_the_end_the_rule_reads(person, field, kept, first_day):
    drugs(person, MAX_ROWS + 5)

    provenance = get_field_provenance(person, field)

    assert (provenance['truncated'], provenance['truncated_keeps']) == (True, kept)
    assert provenance['total_rows'] == MAX_ROWS + 5
    assert len(provenance['source_rows']) == MAX_ROWS
    assert provenance['source_rows'][0]['date'] == f'2020-01-{first_day:02d}'


def test_short_list_is_not_truncated(person):
    drugs(person, 2)
    provenance = get_field_provenance(person, 'first_line_therapy')
    assert (provenance['truncated'], provenance['truncated_keeps']) == (False, None)


def test_earliest_rule_keeps_the_diagnosis_and_the_traced_condition(person):
    with suppress_patient_record_refresh():
        conditions = [ConditionOccurrenceFactory(person=person, condition_start_date=date(2020, 1, day))
                      for day in range(1, MAX_ROWS + 5)]
    refresh_patient_record(person)

    provenance = get_field_provenance(person, 'diagnosis_date')

    listed = [row['id'] for row in provenance['source_rows']]
    assert conditions[0].pk in listed
    assert selected(provenance) == [conditions[0].pk]
    assert provenance['truncated_keeps'] == 'oldest'


def test_every_traced_row_is_kept_even_past_the_cap(person):
    type_concept = ConceptFactory(concept_code='TYPE-PROC')
    with suppress_patient_record_refresh():
        for number in range(1, MAX_ROWS + 4):
            ProcedureOccurrence.objects.create(
                procedure_occurrence_id=number, person=person, procedure_concept=type_concept,
                procedure_date=date(2020, 1, number), procedure_type_concept=type_concept)
    refresh_patient_record(person)

    provenance = get_field_provenance(person, 'prior_procedures')

    assert len(selected(provenance)) == MAX_ROWS + 3
    assert provenance['truncated'] is False


def test_an_older_mapped_ecog_does_not_take_the_mark_from_the_score_in_use(person):
    mapped = ConceptFactory(concept_code='ecog-local')
    FieldConceptMapping.objects.update_or_create(
        field_name='ecog_performance_status', defaults=dict(
            status='approved', concept=mapped, concept_code=mapped.concept_code,
            omop_table='measurement', source_value='ecog-local', value_kind='number'))
    result(person, mapped, 3, date(2025, 1, 1), unit_source_value=None)
    newest = result(person, ConceptFactory(concept_code='89247-1'), 1, date(2025, 6, 1),
                    unit_source_value=None)
    record = refresh_patient_record(person)
    assert (record.ecog_performance_status, record.ecog_assessment_date) == (1, date(2025, 6, 1))

    for field in ('ecog_performance_status', 'ecog_assessment_date'):
        assert selected(get_field_provenance(person, field)) == [newest.pk], field


def test_an_older_mapped_pdl1_assay_does_not_take_the_mark_from_the_assay_in_use(person):
    recipe = ConceptFactory(concept_code='curator-assay')
    FieldConceptMapping.objects.update_or_create(
        field_name='pd_l1_assay', defaults=dict(
            status='approved', concept=recipe, concept_code=recipe.concept_code,
            omop_table='observation', source_value='curator-assay', value_kind='string'))
    clone = ConceptFactory(concept_code='85147-7')
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=person, observation_concept=recipe, observation_source_value='curator-assay',
            value_as_string='SP142', value_as_number=None, observation_date=date(2025, 1, 1))
        newest = MeasurementFactory(
            person=person, measurement_concept=clone, measurement_source_value='85147-7',
            value_as_number=None, value_as_string='Positive', measurement_date=date(2025, 6, 1))
    record = refresh_patient_record(person)
    assert record.pd_l1_assay == '22C3'

    assert selected(get_field_provenance(person, 'pd_l1_assay')) == [newest.pk]
