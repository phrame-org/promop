"""FLIPI computed from its five individual inputs (#3124)."""
from datetime import date

import pytest

from omop_core.services.flipi import assess_from_record
from omop_core.services.patient_record_service import recompute_patient_record_fields
from tests.factories import PatientRecordFactory

pytestmark = pytest.mark.django_db


def _record(**overrides):
    values = dict(
        disease='Follicular Lymphoma',
        date_of_birth=date(1950, 1, 1),
        diagnosis_date=date(2024, 1, 1),
        stage='Stage III',
        hemoglobin_g_dl=11.5,
        number_of_nodal_sites=5,
        ldh_u_l=300,
        ldh_upper_limit_normal=250,
    )
    values.update(overrides)
    return PatientRecordFactory(**values)


def test_all_five_inputs_decide_the_score():
    record = _record()

    assert assess_from_record(record) == (5, 'High')

    record = _record(
        date_of_birth=date(1980, 1, 1), diagnosis_date=date(2024, 1, 1),
        stage='Stage II', hemoglobin_g_dl=13,
        number_of_nodal_sites=2, ldh_u_l=200,
        ldh_upper_limit_normal=250,
    )
    assert assess_from_record(record) == (0, 'Low')


def _born_years_ago(years):
    today = date.today()
    try:
        return today.replace(year=today.year - years)
    except ValueError:  # 29 February
        return today.replace(year=today.year - years, day=28)


def test_age_is_the_current_age_not_age_at_diagnosis():
    """cancerbot-org/cancerbot#6097 (2026-12-08): the most recent values, age included."""
    # 58 at diagnosis, now over 60: the factor counts.
    record = _record(
        date_of_birth=_born_years_ago(66), diagnosis_date=_born_years_ago(8),
        stage='Stage II', hemoglobin_g_dl=13, number_of_nodal_sites=1, ldh_u_l=200,
    )
    assert assess_from_record(record) == (1, 'Low')

    # Over 60 at diagnosis long ago is irrelevant to a patient who is 50 now.
    record = _record(
        date_of_birth=_born_years_ago(50), diagnosis_date=date(2000, 1, 1),
        stage='Stage II', hemoglobin_g_dl=13, number_of_nodal_sites=1, ldh_u_l=200,
    )
    assert assess_from_record(record) == (0, 'Low')


def test_patient_age_is_read_only_without_a_date_of_birth():
    # save() derives patient_age from Person, so set the in-memory value.
    record = _record(date_of_birth=None)
    record.patient_age = 70
    assert assess_from_record(record) == (5, 'High')

    record.patient_age = None
    assert assess_from_record(record) is None


@pytest.mark.parametrize('stage,expected', [
    ('Stage IV', 1), ('STAGE IIIA', 1), ('III', 1), ('Stage 3', 1),
    ('Stage II', 0), ('IIA', 0), ('', None), ('Unknown', None), ('ISS II', None),
])
def test_stage_is_normalized_and_unknown_is_not_a_factor(stage, expected):
    record = _record(stage=stage)
    result = assess_from_record(record)
    if expected is None:
        assert result is None
    else:
        assert result[0] == 4 + expected


def test_missing_input_is_unknown_not_an_absent_factor():
    record = _record(stage=None, flipi_score_options=None, flipi_score=None)
    assert assess_from_record(record) is None

    recompute_patient_record_fields(record)
    record.refresh_from_db()
    assert record.flipi_score is None
    assert record.flipi_risk_category is None


def test_incomplete_inputs_keep_the_stored_checklist_as_history():
    record = _record(
        hemoglobin_g_dl=None, flipi_score_options='age,stage',
        flipi_score=None, flipi_risk_category=None,
    )

    recompute_patient_record_fields(record)

    record.refresh_from_db()
    assert record.flipi_score == 2
    assert record.flipi_risk_category == 'Intermediate'


def test_all_five_inputs_override_a_stale_checklist():
    record = _record(flipi_score_options='age')

    recompute_patient_record_fields(record)

    record.refresh_from_db()
    assert record.flipi_score == 5
    assert record.flipi_risk_category == 'High'


def test_ldh_falls_back_to_the_legacy_column_and_needs_a_positive_uln():
    record = _record(lactate_dehydrogenase_level=300, ldh_u_l=None)
    assert assess_from_record(record) == (5, 'High')

    record = _record(ldh_upper_limit_normal=0)
    assert assess_from_record(record) is None


def test_unrelated_edit_keeps_a_historical_score_without_factors():
    record = PatientRecordFactory(
        flipi_score=3, flipi_score_options=None, stage=None,
        hemoglobin_g_dl=None, number_of_nodal_sites=None,
        lactate_dehydrogenase_level=None, ldh_upper_limit_normal=None,
    )

    recompute_patient_record_fields(
        record, changed_fields={'ecog_performance_status'})

    record.refresh_from_db()
    assert record.flipi_score == 3


def test_explicit_legacy_clear_removes_the_assessment():
    record = PatientRecordFactory(
        flipi_score=3, flipi_score_options=None, stage=None,
        hemoglobin_g_dl=None, number_of_nodal_sites=None,
        lactate_dehydrogenase_level=None, ldh_upper_limit_normal=None,
    )

    recompute_patient_record_fields(
        record, changed_fields={'flipi_score_options'})

    record.refresh_from_db()
    assert record.flipi_score is None
    assert record.flipi_risk_category is None


def test_flipi_is_not_scored_for_another_disease():
    record = _record(disease='Breast Cancer', disease_slug='breast-cancer')

    assert assess_from_record(record) is None


def test_no_diagnosis_date_still_scores():
    record = _record(diagnosis_date=None, flipi_score_options=None, flipi_score=None)

    assert assess_from_record(record) == (5, 'High')


def test_without_a_diagnosis_date_the_computed_score_replaces_a_checklist():
    """The main version-49 rollout effect, and it can lower the stored score."""
    record = _record(
        date_of_birth=_born_years_ago(50), diagnosis_date=None,
        stage='Stage II', hemoglobin_g_dl=13, number_of_nodal_sites=2,
        ldh_u_l=200, ldh_upper_limit_normal=250,
        flipi_score_options='age,stage,ldh', flipi_score=3, flipi_risk_category='High',
    )

    recompute_patient_record_fields(record)

    record.refresh_from_db()
    assert (record.flipi_score, record.flipi_risk_category) == (0, 'Low')


def test_diagnosis_date_is_not_a_flipi_input():
    from omop_core.services.flipi import FLIPI_INPUT_FIELDS
    from omop_core.services.write_descriptor import FLIPI_INPUTS

    assert 'diagnosis_date' not in FLIPI_INPUT_FIELDS
    assert 'diagnosis_date' not in FLIPI_INPUTS


def test_clearing_a_required_input_clears_a_computed_score():
    record = _record(flipi_score_options=None)
    recompute_patient_record_fields(record)
    record.refresh_from_db()
    assert record.flipi_score == 5

    record.number_of_nodal_sites = None
    recompute_patient_record_fields(record, changed_fields={'number_of_nodal_sites'})
    record.refresh_from_db()
    assert record.flipi_score is None
    assert record.flipi_risk_category is None


def test_graded_follicular_lymphoma_is_scored():
    record = _record(
        disease='Follicular lymphoma grade 3B',
        disease_slug='follicular-lymphoma-grade-3b',
    )

    assert assess_from_record(record) == (5, 'High')


@pytest.mark.parametrize('overrides', [
    {'date_of_birth': _born_years_ago(60)},
    {'hemoglobin_g_dl': 12.0},
    {'number_of_nodal_sites': 4},
    {'ldh_u_l': 250},
])
def test_boundary_values_do_not_add_a_factor(overrides):
    record = _record(**overrides)

    assert assess_from_record(record)[0] == 4
