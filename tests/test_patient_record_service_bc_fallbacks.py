from datetime import date, timedelta

import pytest

from omop_core.services.patient_record_service import (
    _get_biomarker_data,
    _get_genetic_mutations,
    _get_genomics_pathology_data,
    _get_mm_specific_data,
    _get_treatment_data,
    _get_wearable_data,
    refresh_patient_record,
)
from tests.factories import (
    ConceptFactory,
    DrugExposureFactory,
    MeasurementFactory,
    ObservationFactory,
    PatientRecordFactory,
    PersonFactory,
)

pytestmark = pytest.mark.django_db


def test_histologic_type_uses_measurement_source_value_fallback():
    person = PersonFactory()

    MeasurementFactory(
        person=person,
        measurement_source_value='59847-4',
        value_as_string='Invasive ductal carcinoma of breast',
    )

    data = _get_biomarker_data(person)

    assert data['histologic_type'] == 'Invasive ductal carcinoma of breast'


def test_genetic_mutations_use_measurement_source_value_fallback():
    person = PersonFactory()

    measurement = MeasurementFactory(
        person=person,
        measurement_date=date(2024, 5, 1),
        measurement_source_value='21636-6',
        value_as_string='BRCA1 pathogenic variant',
    )

    data = _get_genetic_mutations(person)

    assert data['genetic_mutations'] == [
        {
            'id': measurement.pk,
            'gene': 'brca1', 'genomic_feature': 'BRCA1', 'feature_type': 'Gene',
            'variant': 'BRCA1 pathogenic variant',
            'test_date': '2024-05-01',
            'status': 'present',
            'provenance': 'asserted',
        },
    ]


def test_generic_gene_mutation_loinc_round_trips_gene_from_qualifier():
    """The #905 LOINC question preserves a UI-selected gene and its variant."""
    person = PersonFactory()

    measurement = MeasurementFactory(
        person=person,
        measurement_source_value='36908-2',
        qualifier_source_value='BRCA1',
        value_as_string='c.68_69delAG',
    )

    assert _get_genetic_mutations(person)['genetic_mutations'] == [{
        'id': measurement.pk,
        'gene': 'brca1', 'genomic_feature': 'BRCA1', 'feature_type': 'Gene',
        'variant': 'c.68_69delAG',
        'test_date': '2024-01-15',
        'status': 'present',
        'provenance': 'asserted',
    }]


def test_genomics_pathology_fields_use_dated_loinc_measurements():
    person = PersonFactory()
    result = ConceptFactory(concept_name='Positive')

    # The newest code-specific result wins.  These fixtures intentionally use
    # source values so the contract does not depend on an installed Athena DB.
    MeasurementFactory(
        person=person, measurement_date=date(2024, 5, 1),
        measurement_concept_id=0, measurement_source_value='85069-3', value_as_string='NGS', value_as_number=17,
    )
    MeasurementFactory(
        person=person, measurement_date=date(2024, 5, 2),
        measurement_source_value='31208-2', value_as_string='Primary biopsy',
    )
    MeasurementFactory(
        person=person, measurement_date=date(2024, 5, 3),
        measurement_source_value='69548-6', value_as_string='Indeterminate',
    )
    MeasurementFactory(
        person=person, measurement_date=date(2024, 5, 4),
        measurement_source_value='82185-1', value_as_concept=result,
    )
    MeasurementFactory(
        person=person, measurement_date=date(2024, 5, 5),
        measurement_source_value='92837-4', value_as_concept=result,
    )
    MeasurementFactory(
        person=person, measurement_date=date(2024, 5, 6),
        measurement_source_value='21907-1', value_as_string='Negative',
    )
    MeasurementFactory(
        person=person, measurement_date=date(2024, 5, 7),
        measurement_source_value='44648-4', value_as_number=2,
    )

    data = _get_genomics_pathology_data(person)

    assert data == {
        'test_methodology': 'NGS',
        'test_date': date(2024, 5, 3),
        'test_specimen_type': 'Primary biopsy',
        'report_interpretation': 'Indeterminate',
        'androgen_receptor_status': 'Positive',
        'metastasis_status': 'Negative',
        'biopsy_grade_depr': '2',
    }


def test_mrd_requires_a_vocabulary_backed_concept():
    person = PersonFactory()
    mrd = ConceptFactory(
        vocabulary__vocabulary_id='NCIt',
        concept_name='Minimal residual disease status',
    )
    ObservationFactory(
        person=person, observation_date=date(2024, 5, 1),
        observation_concept=mrd, value_as_string='Negative',
    )
    # A similarly named LOCAL concept must not become a clinical mapping.
    local_mrd = ConceptFactory(
        vocabulary__vocabulary_id='LOCAL',
        concept_name='Minimal residual disease status',
    )
    ObservationFactory(
        person=person, observation_date=date(2025, 5, 1),
        observation_concept=local_mrd, value_as_string='Positive',
    )

    assert _get_genomics_pathology_data(person)['mrd_status'] == 'Negative'


def test_refresh_clears_removed_genomics_pathology_facts():
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person,
        test_methodology='legacy patch',
        oncotype_dx_score=99,
        mrd_status='Positive',
    )
    measurement = MeasurementFactory(
        person=person, measurement_concept_id=0, measurement_source_value='85069-3',
        value_as_string='IHC', value_as_number=12,
    )

    refreshed = refresh_patient_record(person)
    assert refreshed.test_methodology == 'IHC'
    assert refreshed.oncotype_dx_score is None

    measurement.delete()
    refreshed = refresh_patient_record(person)
    record.refresh_from_db()
    assert refreshed.pk == record.pk
    assert record.test_methodology is None
    assert record.oncotype_dx_score is None
    assert record.mrd_status is None


def test_wearable_metrics_use_measurement_source_value_fallbacks():
    person = PersonFactory()
    anchor = date(2024, 1, 30)

    for day_offset in range(7):
        sample_date = anchor - timedelta(days=day_offset)
        MeasurementFactory(
            person=person,
            measurement_date=sample_date,
            measurement_source_value='55423-8',
            value_as_number=7000 + day_offset * 100,
        )
        MeasurementFactory(
            person=person,
            measurement_date=sample_date,
            measurement_source_value='93832-4',
            value_as_number=7.0 + day_offset * 0.1,
        )

    data = _get_wearable_data(person)

    assert data['wearable_coverage_ratio_30d'] == pytest.approx(0.23)
    assert data['median_daily_steps_30d'] == 7300
    assert data['sleep_duration_hours_avg_30d'] == pytest.approx(7.3)


def test_treatment_without_persisted_episode_does_not_project_a_line():
    person = PersonFactory()

    # Drug exposure import precedes ARTEMIS episode generation.  Refresh must
    # not run an in-memory ARTEMIS-lite grouping: only persisted Episode +
    # EpisodeEvent records can populate the treatment-line projection.
    DrugExposureFactory(
        person=person,
        drug_concept=ConceptFactory(concept_name='docetaxel 20 MG/ML Injection [DOCETAXEL EG]'),
        drug_exposure_start_date=date(2024, 1, 1),
        drug_exposure_end_date=date(2024, 1, 21),
    )
    DrugExposureFactory(
        person=person,
        drug_concept=ConceptFactory(concept_name='cyclophosphamide 500 MG Injection'),
        drug_exposure_start_date=date(2024, 1, 1),
        drug_exposure_end_date=date(2024, 1, 21),
    )

    data = _get_treatment_data(person)

    assert 'first_line_therapy' not in data
    assert 'first_line_therapy_id' not in data
    assert 'therapy_lines_count' not in data


def test_mm_specific_data_merges_measurement_and_observation_sources():
    person = PersonFactory()

    MeasurementFactory(
        person=person,
        measurement_source_value='hko:bone-lesions',
        value_as_number=1,
    )
    ObservationFactory(
        person=person,
        observation_source_value='95210003',
        value_as_number=1,
    )

    data = _get_mm_specific_data(person)

    assert data['bone_lesions'] == 'Present'
    assert data['plasma_cell_leukemia'] is True


def _energy_rows(person, day, code, value):
    MeasurementFactory(person=person, measurement_date=day,
                       measurement_source_value=code, value_as_number=value)


def test_total_energy_falls_back_to_active_plus_basal():
    """Apple, Garmin and phone syncs report no total; a day with both is their sum."""
    person = PersonFactory()
    anchor = date(2024, 1, 30)
    for offset in range(3):
        day = anchor - timedelta(days=offset)
        _energy_rows(person, day, '93819-1', 500)
        _energy_rows(person, day, 'phrame-wear-basal-energy', 1700)

    data = _get_wearable_data(person)

    assert float(data['total_energy_per_day_30d']) == 2200


def test_reported_total_energy_beats_the_sum():
    person = PersonFactory()
    day = date(2024, 1, 30)
    _energy_rows(person, day, '93819-1', 500)
    _energy_rows(person, day, 'phrame-wear-basal-energy', 1700)
    _energy_rows(person, day, '41979-6', 2500)

    assert float(_get_wearable_data(person)['total_energy_per_day_30d']) == 2500


def test_total_energy_needs_both_active_and_basal():
    person = PersonFactory()
    _energy_rows(person, date(2024, 1, 30), '93819-1', 500)

    assert 'total_energy_per_day_30d' not in _get_wearable_data(person)


def test_total_energy_leaves_out_the_newest_day():
    """A device's newest day was synced part way through: its energy so far is not a day's (#3365)."""
    person = PersonFactory()
    newest = date(2024, 1, 30)
    _energy_rows(person, newest, '93819-1', 100)
    _energy_rows(person, newest, 'phrame-wear-basal-energy', 600)
    for offset in (1, 2):
        _energy_rows(person, newest - timedelta(days=offset), '93819-1', 500)
        _energy_rows(person, newest - timedelta(days=offset), 'phrame-wear-basal-energy', 1700)

    assert float(_get_wearable_data(person)['total_energy_per_day_30d']) == 2200


def test_total_energy_has_no_day_until_a_later_one_arrives():
    person = PersonFactory()
    day = date(2024, 1, 30)
    _energy_rows(person, day, '93819-1', 500)
    _energy_rows(person, day, 'phrame-wear-basal-energy', 1700)
    assert 'total_energy_per_day_30d' not in _get_wearable_data(person)

    _energy_rows(person, day + timedelta(days=1), 'phrame-wear-basal-energy', 600)
    assert float(_get_wearable_data(person)['total_energy_per_day_30d']) == 2200


def test_a_days_energy_is_paired_by_the_device_that_reports_it():
    from omop_core.services.patient_record_service import _energy_device
    pairs = {
        'apple': ('HKQuantityTypeIdentifierActiveEnergyBurned', 'HKQuantityTypeIdentifierBasalEnergyBurned'),
        'android': ('ActiveCaloriesBurnedRecord', 'BasalMetabolicRateRecord'),
        'garmin': ('active_energy', 'basal_energy'),
        'oura': ('oura_active_energy', 'oura_basal_energy'),
        'whoop': ('whoop_active_energy', 'whoop_basal_energy'),
        # rows no device can be named for: a concept's own code, a hospital's, none
        'other': ('93819-1', 'phrame-wear-basal-energy', 'hospital-kcal', '', None),
    }
    for device, codes in pairs.items():
        assert {_energy_device(code) for code in codes} == {device}
