"""The meets_crab fallback evaluates IMWG 2014 CRAB (#3079)."""

import pytest

from omop_core.services.patient_record_service import (
    _get_mm_specific_data,
    refresh_patient_record,
)
from tests.factories import (
    ConceptFactory,
    MeasurementFactory,
    ObservationFactory,
    PatientRecordFactory,
    PersonFactory,
    VocabularyFactory,
)

pytestmark = pytest.mark.django_db


def _concept(code, vocabulary='LOINC'):
    return ConceptFactory(
        concept_code=code, concept_name=f'Test {code}',
        vocabulary=VocabularyFactory(vocabulary_id=vocabulary),
    )


def _lab(person, code, value, unit=None, date='2024-01-15', **extra):
    """A row coded as an EHR export codes it: LOINC on the concept only."""
    extra.setdefault('measurement_source_value', f'Lab {code}')
    extra.setdefault('measurement_concept', _concept(code))
    return MeasurementFactory(
        person=person, measurement_date=date, value_as_number=value,
        unit_source_value=unit, **extra,
    )


def _crab(person):
    return _get_mm_specific_data(person).get('meets_crab')


@pytest.mark.parametrize('code,value,unit,expected', [
    # Hemoglobin, mass: < 10 g/dL (100 g/L)
    ('718-7', 9.9, 'g/dL', True),
    ('718-7', 10, 'g/dL', None),
    ('718-7', 99, 'g/L', True),
    ('718-7', 120, 'g/L', None),
    ('718-7', 9.5, None, True),
    # Hemoglobin, molar: a normal 8.5 mmol/L is 13.7 g/dL
    ('59260-0', 8.5, 'mmol/L', None),
    ('59260-0', 6.0, 'mmol/L', True),
    ('59260-0', 6.0, None, None),
    # Calcium, mass: > 11 mg/dL
    ('17861-6', 11.1, 'mg/dL', True),
    ('17861-6', 11, 'mg/dL', None),
    ('49765-1', 11.5, None, True),
    # Calcium, molar: > 2.75 mmol/L; mEq/L is half
    ('2000-8', 2.76, 'mmol/L', True),
    ('2000-8', 2.75, 'mmol/L', None),
    ('2000-8', 5.6, 'meq/L', True),
    ('2000-8', 4.8, 'mEq/L', None),
    ('2000-8', 12, None, None),
    # 2000-0 is not a LOINC code
    ('2000-0', 12, 'mg/dL', None),
    # Serum creatinine: > 2 mg/dL (177 umol/L)
    ('2160-0', 2.1, 'mg/dL', True),
    ('2160-0', 2.0, 'mg/dL', None),
    ('38483-4', 2.5, None, True),
    ('2160-0', 80, 'umol/L', None),
    ('2160-0', 178, 'µmol/L', True),
    ('14682-9', 177, 'umol/L', None),
    ('14682-9', 200, 'umol/L', True),
    ('14682-9', 200, None, None),
    # Creatinine clearance and eGFR: < 40 mL/min
    ('2164-2', 39, 'mL/min', True),
    ('2164-2', 40, 'mL/min', None),
    ('2164-2', 1.5, 'mL/s', None),
    ('2164-2', 0.5, 'mL/s', True),
    ('33914-3', 35, 'mL/min/1.73m2', True),
    ('62238-1', 35, 'mL/min/1.73 sq M', True),
    ('98979-8', 35, 'mL/min/{1.73_m2}', True),
    ('62238-1', 75, 'mL/min/1.73m2', None),
    # No evidence: placeholders, negatives and units nobody can read
    ('718-7', 0, 'g/dL', None),
    ('2164-2', -1, 'mL/min', None),
    ('718-7', 6, 'banana', None),
    ('718-7', 6, 'mg/L', None),
])
def test_thresholds_and_units(code, value, unit, expected):
    person = PersonFactory()
    _lab(person, code, value, unit)
    assert _crab(person) is expected


def test_unit_concept_names_the_unit_when_there_is_no_text():
    person = PersonFactory()
    _lab(person, '59260-0', 6.0, unit_concept=_concept('mmol/L', 'UCUM'))
    assert _crab(person) is True


@pytest.mark.parametrize('code,value,unit,low,high,expected', [
    ('718-7', 10.5, 'g/dL', 13.0, 17.0, True),
    ('718-7', 11.0, 'g/dL', 13.0, 17.0, None),
    ('718-7', 105, 'g/L', 130, 170, True),
    ('17861-6', 10.8, 'mg/dL', 8.5, 9.5, True),
    ('17861-6', 10.5, 'mg/dL', 8.5, 9.5, None),
    ('2000-8', 2.70, 'mmol/L', 2.15, 2.40, True),
    ('2000-8', 2.65, 'mmol/L', 2.15, 2.40, None),
])
def test_limits_of_normal(code, value, unit, low, high, expected):
    person = PersonFactory()
    _lab(person, code, value, unit, range_low=low, range_high=high)
    assert _crab(person) is expected


@pytest.mark.parametrize('stored,low,expected', [(10.5, 13.0, True), (11.5, 13.0, None)])
def test_range_of_a_row_converted_on_write_is_read_in_its_stored_unit(stored, low, expected):
    """Value and range are stored in g/dL; the source text still says g/L."""
    person = PersonFactory()
    _lab(person, '718-7', stored, 'g/L', unit_concept=_concept('g/dL', 'UCUM'),
         value_source_value=str(int(stored * 10)), range_low=low)
    assert _crab(person) is expected


@pytest.mark.parametrize('source_value', ['718-7', 'Hemoglobin [Mass/volume] in Blood'])
def test_rows_without_a_loinc_concept_match_on_source_value(source_value):
    person = PersonFactory()
    _lab(person, '0', 8.0, 'g/dL', measurement_source_value=source_value,
         measurement_concept=_concept('0', 'None'))
    assert _crab(person) is True


def test_a_display_name_does_not_override_another_loinc():
    person = PersonFactory()
    _lab(person, '17862-4', 25, 'mg/dL', measurement_source_value='Calcium')
    assert _crab(person) is None


@pytest.mark.parametrize('older,newer,expected', [(8.0, 13.0, None), (13.0, 8.0, True)])
def test_only_the_newest_date_of_a_criterion_counts(older, newer, expected):
    person = PersonFactory()
    _lab(person, '718-7', older, 'g/dL', date='2020-01-01')
    _lab(person, '718-7', newer, 'g/dL', date='2024-01-01')
    assert _crab(person) is expected


def test_newest_result_is_chosen_across_mass_and_molar_codes():
    person = PersonFactory()
    _lab(person, '718-7', 8.0, 'g/dL', date='2020-01-01')
    _lab(person, '59260-0', 8.5, 'mmol/L', date='2024-01-01')
    assert _crab(person) is None


def test_an_unreadable_newest_result_does_not_resurrect_an_older_one():
    person = PersonFactory()
    _lab(person, '718-7', 8.0, 'g/dL', date='2020-01-01')
    _lab(person, '59260-0', 6.0, None, date='2024-01-01')
    assert _crab(person) is None


def test_an_unreadable_row_does_not_hide_a_readable_one_of_the_same_date():
    person = PersonFactory()
    _lab(person, '718-7', 8.0, 'g/dL')
    _lab(person, '59260-0', 6.0, None)
    assert _crab(person) is True


def test_a_newer_normal_filtration_result_retires_an_old_high_creatinine():
    person = PersonFactory()
    _lab(person, '2160-0', 3.5, 'mg/dL', date='2020-01-01')
    _lab(person, '62238-1', 80, 'mL/min/1.73m2', date='2024-01-01')
    assert _crab(person) is None


def test_creatinine_is_evaluated_beside_a_normal_clearance():
    person = PersonFactory()
    _lab(person, '2164-2', 60, 'mL/min')
    _lab(person, '2160-0', 2.4, 'mg/dL')
    assert _crab(person) is True


def test_a_measured_clearance_stands_before_an_estimate_of_the_same_date():
    person = PersonFactory()
    _lab(person, '2164-2', 60, 'mL/min')
    _lab(person, '62238-1', 35, 'mL/min/1.73m2')
    assert _crab(person) is None


def _stated(person, key, value):
    ObservationFactory(
        person=person, observation_concept=_concept(key, 'phrame-observation'),
        observation_source_value=key, observation_date='2024-01-15',
        value_as_string=value,
    )


def test_recorded_bone_lesions_establish_crab():
    person = PersonFactory()
    _stated(person, 'hko:bone-lesions', 'true')
    assert _crab(person) is True


def test_a_stated_answer_wins_over_the_labs():
    person = PersonFactory()
    _stated(person, 'hko:meets-crab-criteria', 'false')
    _lab(person, '718-7', 8.0, 'g/dL')
    assert _crab(person) is False


def test_refresh_stores_the_verdict():
    person = PersonFactory()
    PatientRecordFactory(person=person)
    _lab(person, '2160-0', 3.0, 'mg/dL')
    assert refresh_patient_record(person).meets_crab is True


def _negative_workup(person, skip=(), bone='false'):
    labs = {'anemia': ('718-7', 13.0, 'g/dL'), 'calcium': ('17861-6', 9.4, 'mg/dL'),
            'renal': ('2160-0', 0.9, 'mg/dL')}
    for name, lab in labs.items():
        if name not in skip:
            _lab(person, *lab)
    if bone is not None:
        _stated(person, 'hko:bone-lesions', bone)


def test_false_when_every_criterion_is_assessed_and_unmet():
    person = PersonFactory()
    _negative_workup(person)
    assert _crab(person) is False


@pytest.mark.parametrize('skip,bone', [
    (('anemia',), 'false'), (('calcium',), 'false'), (('renal',), 'false'),
    ((), None), ((), 'unknown'),
])
def test_unknown_when_any_criterion_is_unassessed(skip, bone):
    person = PersonFactory()
    _negative_workup(person, skip=skip, bone=bone)
    assert _crab(person) is None


@pytest.mark.parametrize('skip,code,value,unit', [
    ('anemia', '59260-0', 8.5, None),
    ('anemia', '718-7', 0, 'g/dL'),
    ('calcium', '2000-8', 2.3, None),
    ('calcium', '17861-6', 9.4, 'banana'),
    ('renal', '14682-9', 80, None),
    ('renal', '62238-1', -1, 'mL/min/1.73m2'),
])
def test_an_unreadable_result_is_no_evidence_of_absence(skip, code, value, unit):
    person = PersonFactory()
    _negative_workup(person, skip=(skip,))
    _lab(person, code, value, unit)
    assert _crab(person) is None


@pytest.mark.parametrize('code,value,unit', [
    ('2164-2', 90, 'mL/min'), ('62238-1', 90, 'mL/min/1.73m2'), ('14682-9', 80, 'umol/L'),
])
def test_any_one_readable_renal_result_assesses_the_renal_criterion(code, value, unit):
    person = PersonFactory()
    _negative_workup(person, skip=('renal',))
    _lab(person, code, value, unit)
    assert _crab(person) is False


def test_one_met_criterion_outweighs_the_rest():
    person = PersonFactory()
    _negative_workup(person, skip=('calcium',))
    _lab(person, '17861-6', 12.0, 'mg/dL')
    assert _crab(person) is True


def test_a_newest_result_in_an_unproven_unit_does_not_fall_back_to_another_code():
    """Stored in neither its source unit nor a conversion of it (#2249)."""
    person = PersonFactory()
    _negative_workup(person, skip=('anemia',))
    _lab(person, '59260-0', 8.5, 'mmol/L', date='2020-01-01')
    _lab(person, '718-7', 55, 'g/L', unit_concept=_concept('g/dL', 'UCUM'),
         value_source_value='130', date='2024-01-15')
    assert _crab(person) is None


def test_refresh_stores_a_negative_verdict():
    person = PersonFactory()
    PatientRecordFactory(person=person)
    _negative_workup(person)
    assert refresh_patient_record(person).meets_crab is False
