"""
Tests for benchmark_trial_eligibility management command.

Covers:
  - Runs end-to-end against a small fixture cohort.
  - Uses the organization-slug cohort selection path.
  - Writes an output JSON file when requested.
  - Both paths return the same fields, in an interleaved order, with a
    per-field agreement report and the environment of the run.
"""
import json
from datetime import date
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from omop_core.management.commands import benchmark_trial_eligibility as bench
from omop_core.models import ConditionOccurrence, Organization, PatientRecord
from omop_core.services.patient_record_service import R_ISS_STAGE_CODE, _get_staging_data
from tests.factories import (
    ConditionOccurrenceFactory,
    ConceptFactory,
    MeasurementFactory,
    ObservationFactory,
    PatientRecordFactory,
    PersonFactory,
)


pytestmark = pytest.mark.django_db


def _seed_trial_eligibility_patient(org):
    person = PersonFactory(year_of_birth=1960)
    patient = PatientRecordFactory(
        person=person,
        organization=org,
        patient_age=65,
        gender='M',
        disease='multiple myeloma',
        stage='Stage II',
        ecog_performance_status=1,
        karnofsky_performance_score=90,
        hemoglobin_g_dl=12.4,
        platelet_count_thousand_per_ul=180.0,
        anc_thousand_per_ul=2.1,
        wbc_count_thousand_per_ul=6.3,
        serum_creatinine_mg_dl=1.0,
        creatinine_clearance_ml_min=75.0,
        serum_calcium_mg_dl=9.2,
        bilirubin_total_mg_dl=0.6,
        ast_u_l=18,
        alt_u_l=21,
        albumin_g_dl=4.0,
        her2_status='Negative',
        estrogen_receptor_status='Positive',
        progesterone_receptor_status='Positive',
    )

    ConditionOccurrenceFactory(
        person=person,
        condition_concept=ConceptFactory(
            concept_name='Multiple myeloma',
            concept_code='MM-1',
        ),
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='Cancer stage', concept_code='21908-9'),
        measurement_source_value='21908-9',
        value_as_string='Stage II',
    )
    ObservationFactory(
        person=person,
        observation_concept=ConceptFactory(concept_name='ECOG performance status', concept_code='ECOG-1'),
        value_as_number=1,
    )
    ObservationFactory(
        person=person,
        observation_concept=ConceptFactory(concept_name='Karnofsky performance score', concept_code='KPS-1'),
        value_as_number=90,
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='Hemoglobin', concept_code='718-7'),
        measurement_source_value='718-7',
        value_as_number=12.4,
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='Platelet count', concept_code='777-3'),
        measurement_source_value='777-3',
        value_as_number=180.0,
        unit_source_value='10*3/uL',
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='Absolute neutrophil count', concept_code='751-8'),
        measurement_source_value='751-8',
        value_as_number=2.1,
        unit_source_value='10*3/uL',
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='White blood cell count', concept_code='6690-2'),
        measurement_source_value='6690-2',
        value_as_number=6.3,
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='Serum creatinine', concept_code='2160-0'),
        measurement_source_value='2160-0',
        value_as_number=1.0,
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='Creatinine clearance', concept_code='2164-2'),
        measurement_source_value='2164-2',
        value_as_number=75.0,
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='Serum calcium', concept_code='17861-6'),
        measurement_source_value='17861-6',
        value_as_number=9.2,
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='Total bilirubin', concept_code='1975-2'),
        measurement_source_value='1975-2',
        value_as_number=0.6,
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='AST', concept_code='1920-8'),
        measurement_source_value='1920-8',
        value_as_number=18,
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='ALT', concept_code='1742-6'),
        measurement_source_value='1742-6',
        value_as_number=21,
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='Albumin', concept_code='1751-7'),
        measurement_source_value='1751-7',
        value_as_number=4.0,
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='HER2', concept_code='48676-1'),
        measurement_source_value='48676-1',
        value_as_string='Negative',
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='Estrogen receptor', concept_code='16112-5'),
        measurement_source_value='16112-5',
        value_as_string='Positive',
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='Progesterone receptor', concept_code='16113-3'),
        measurement_source_value='16113-3',
        value_as_string='Positive',
    )

    return person, patient


class TestBenchmarkTrialEligibility:

    def test_runs_for_org_slug(self, capsys):
        org = Organization.objects.create(name='SYNTHEA-MM', slug='synthea-mm')
        _seed_trial_eligibility_patient(org)

        call_command('benchmark_trial_eligibility', org_slugs='synthea-mm')

        out = capsys.readouterr().out
        assert 'patient_record pull:' in out
        assert 'OMOP pull:' in out
        assert '20' in out

    def test_output_file_written(self, tmp_path):
        org = Organization.objects.create(name='SYNTHEA-MM', slug='synthea-mm')
        _seed_trial_eligibility_patient(org)
        output_path = tmp_path / 'results.json'

        call_command(
            'benchmark_trial_eligibility',
            org_slugs='synthea-mm',
            output=str(output_path),
        )

        assert output_path.exists()

    def test_empty_cohort_raises_command_error(self):
        with pytest.raises(CommandError):
            call_command('benchmark_trial_eligibility', person_ids='999999999')

    def test_output_reports_fields_passes_and_environment(self, tmp_path):
        org = Organization.objects.create(name='SYNTHEA-MM', slug='synthea-mm')
        _seed_trial_eligibility_patient(org)
        output_path = tmp_path / 'results.json'

        call_command('benchmark_trial_eligibility', org_slugs='synthea-mm', repeat=3, seed=7,
                     output=str(output_path))

        result = json.loads(output_path.read_text())
        assert result['order'] == 'interleaved' and result['seed'] == 7 and result['repeat'] == 3
        assert len(result['passes']) == 3
        assert set(result['fields']) == set(bench.TRIAL_ELIGIBILITY_FIELDS)
        for key in ('commit', 'postgresql', 'python', 'django', 'cpu', 'memory_gb', 'debug', 'run_at'):
            assert key in result['environment']
        for key in ('mean_ms', 'median_ms', 'p95_ms'):
            assert key in result['patient_record'] and key in result['omop']
        hemoglobin = result['fields']['hemoglobin_g_dl']
        assert hemoglobin['projection_returned'] == 1 and hemoglobin['raw_returned'] == 1
        assert hemoglobin['equal'] == 1
        # Values only: an output file can be shared, a person id in it could not.
        assert 'person_id' not in json.dumps(result['fields'])

    def test_sequential_order_is_still_available(self, capsys):
        org = Organization.objects.create(name='SYNTHEA-MM', slug='synthea-mm')
        _seed_trial_eligibility_patient(org)
        call_command('benchmark_trial_eligibility', org_slugs='synthea-mm', order='sequential')
        assert 'sequential' in capsys.readouterr().out

    def test_both_paths_read_a_disease_filed_at_concept_zero(self):
        """An import without a vocabulary leaves the name in the source value."""
        org = Organization.objects.create(name='SYNTHEA-BC', slug='synthea-bc')
        person, _record = _seed_trial_eligibility_patient(org)
        ConditionOccurrence.objects.filter(person=person).delete()
        ConditionOccurrenceFactory(
            person=person,
            condition_concept=ConceptFactory(concept_id=0, concept_name='No matching concept', concept_code='0'),
            condition_source_value='Malignant neoplasm of breast',
        )
        row = bench._fetch_omop_trial_row(person.pk)
        assert row['disease'] and 'breast' in row['disease'].lower()

    def test_raw_stage_is_the_overall_stage_group_without_an_r_iss(self):
        org = Organization.objects.create(name='SYNTHEA-BC', slug='synthea-bc')
        person, _record = _seed_trial_eligibility_patient(org)
        assert bench._fetch_omop_trial_row(person.pk)['stage'] == 'Stage II'

    def test_raw_stage_prefers_r_iss_as_the_derivation_does(self):
        """A myeloma patient has both an ISS and an R-ISS stage; the projection holds the R-ISS."""
        org = Organization.objects.create(name='SYNTHEA-MM', slug='synthea-mm')
        person, _record = _seed_trial_eligibility_patient(org)
        ObservationFactory(
            person=person,
            observation_concept=ConceptFactory(concept_name='R-ISS stage', concept_code=R_ISS_STAGE_CODE),
            observation_source_value=R_ISS_STAGE_CODE,
            value_as_string='R-ISS III',
        )
        assert bench._fetch_omop_trial_row(person.pk)['stage'] == 'R-ISS III'
        assert _get_staging_data(person)['stage'] == 'R-ISS III'

    def test_raw_r_iss_is_read_from_measurement_before_observation(self):
        org = Organization.objects.create(name='SYNTHEA-MM', slug='synthea-mm')
        person, _record = _seed_trial_eligibility_patient(org)
        ObservationFactory(
            person=person,
            observation_concept=ConceptFactory(concept_name='R-ISS stage', concept_code='obs-r-iss'),
            observation_source_value=R_ISS_STAGE_CODE,
            value_as_string='R-ISS III',
        )
        MeasurementFactory(
            person=person,
            measurement_concept=ConceptFactory(concept_name='R-ISS stage', concept_code='meas-r-iss'),
            measurement_source_value=R_ISS_STAGE_CODE,
            value_as_string='R-ISS I',
        )
        assert bench._fetch_omop_trial_row(person.pk)['stage'] == 'R-ISS I'
        assert _get_staging_data(person)['stage'] == 'R-ISS I'

    def test_r_iss_code_is_the_derivations(self):
        assert bench._R_ISS_STAGE == R_ISS_STAGE_CODE


class TestAgreement:

    @pytest.mark.parametrize('field, stored, raw, outcome', [
        ('hemoglobin_g_dl', Decimal('12.4'), Decimal('12.40000'), 'equal'),
        ('bilirubin_total_mg_dl', Decimal('0.6'), Decimal('0.55'), 'equal_at_stored_precision'),
        ('albumin_g_dl', Decimal('3.5'), Decimal('3.46'), 'equal_at_stored_precision'),
        ('ast_u_l', 59, Decimal('59.9'), 'equal_truncated'),
        ('ast_u_l', 59, Decimal('61.2'), 'different'),
        ('stage', 'Stage II', 'Stage II', 'equal'),
        ('stage', 'Stage II', 'Stage III', 'different'),
        ('disease', 'breast cancer', None, 'projection_only'),
        ('wbc_count_thousand_per_ul', None, Decimal('6.3'), 'raw_only'),
        ('ecog_performance_status', None, None, 'both_empty'),
    ])
    def test_compare_values(self, field, stored, raw, outcome):
        assert bench.compare_values(field, stored, raw) == outcome

    def test_age_is_completed_years_not_a_year_difference(self):
        today = date(2026, 12, 8)
        assert bench._age(1960, 12, 9, today) == 65
        assert bench._age(1960, 12, 8, today) == 66
        assert bench._age(1960, None, None, today) == 66
