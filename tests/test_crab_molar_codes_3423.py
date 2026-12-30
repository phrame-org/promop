"""Molar lab codes and mL/s clearance reach the columns CRAB reads (#3423, #2538).

``meets_crab`` follows the record's canonical columns. Nothing filled them from
hemoglobin 59260-0, calcium 2000-8 or creatinine 14682-9, and a clearance was
copied whatever its unit, so an older mass result kept deciding the verdict and
a normal 1.5 mL/s read as renal failure.
"""
from datetime import date
from decimal import Decimal

import pytest

from omop_core.services import clearance_units, hemoglobin_units
from omop_core.services.patient_record_service import (
    refresh_patient_record,
    selected_lab_measurements,
)
from tests.factories import (
    ConceptFactory, MeasurementFactory, PersonFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db

OLD, NEW = date(2020, 1, 1), date(2026, 10, 1)

#: A full negative CRAB work-up, one row per arm.
NORMAL = {
    'anemia': ('718-7', 13.0, 'g/dL'),
    'calcium': ('17861-6', 9.4, 'mg/dL'),
    'renal': ('62238-1', 80, 'mL/min/1.73m2'),
    'bone': ('hko:number-of-bone-lesions', 0, ''),
}


@pytest.fixture(params=['checked-in table', 'curated aliases'])
def routing(request):
    """Both sources of the lab routing answer the same way."""
    if request.param == 'curated aliases':
        request.getfixturevalue('lab_field_mappings')


def _measure(person, code, value, unit='', day=NEW, **extra):
    return MeasurementFactory(
        person=person, measurement_source_value=code, measurement_date=day,
        value_as_number=value, unit_source_value=unit, **extra)


def _ucum(code):
    return ConceptFactory(
        concept_code=code, vocabulary=VocabularyFactory(vocabulary_id='UCUM'))


def _work_up(person, *without):
    for arm, (code, value, unit) in NORMAL.items():
        if arm not in without:
            _measure(person, code, value, unit)


def _refresh(person):
    record = refresh_patient_record(person)
    record.refresh_from_db()
    return record


def test_the_normal_work_up_is_negative(routing):
    person = PersonFactory()
    _work_up(person)
    assert _refresh(person).meets_crab is False


@pytest.mark.parametrize('arm, rows, expected', [
    # The issue's table.
    ('', [('14682-9', 300, 'umol/L', NEW)], True),
    ('calcium', [('17861-6', 9.4, 'mg/dL', OLD), ('2000-8', 3.2, 'mmol/L', NEW)], True),
    ('anemia', [('718-7', 8.0, 'g/dL', OLD), ('59260-0', 8.5, 'mmol/L', NEW)], False),
    ('renal', [('2164-2', 1.5, 'mL/s', NEW)], False),
    # The other side of each threshold.
    ('', [('14682-9', 177, 'umol/L', NEW)], True),    # 2.002 mg/dL
    ('', [('14682-9', 176, 'umol/L', NEW)], False),   # 1.991 mg/dL
    ('calcium', [('2000-8', 2.75, 'mmol/L', NEW)], True),   # 11.02 mg/dL
    ('calcium', [('2000-8', 2.74, 'mmol/L', NEW)], False),  # 10.98 mg/dL
    ('anemia', [('59260-0', 6.2, 'mmol/L', NEW)], True),    # 9.99 g/dL
    ('anemia', [('59260-0', 6.3, 'mmol/L', NEW)], False),   # 10.15 g/dL
    ('renal', [('2164-2', 0.5, 'mL/s', NEW)], True),
    # A mass result filed under a molar code is read in the unit it states.
    ('anemia', [('59260-0', 8.5, 'g/dL', NEW)], True),
    ('calcium', [('2000-8', 9.4, 'mg/dL', NEW)], False),
    ('', [('14682-9', 0.9, 'mg/dL', NEW)], False),
    # An older molar result does not outlive a newer mass one.
    ('anemia', [('59260-0', 5.0, 'mmol/L', OLD), ('718-7', 13.0, 'g/dL', NEW)], False),
])
def test_a_molar_result_competes_by_date(routing, arm, rows, expected):
    person = PersonFactory()
    _work_up(person, arm)
    for code, value, unit, day in rows:
        _measure(person, code, value, unit, day)
    assert _refresh(person).meets_crab is expected


@pytest.mark.parametrize('arm, field, old, newer', [
    ('anemia', 'hemoglobin_g_dl', ('718-7', 8.0, 'g/dL'), ('59260-0', 8.5, '')),
    ('calcium', 'serum_calcium_mg_dl', ('17861-6', 12.0, 'mg/dL'), ('2000-8', 2.3, '')),
    ('', 'serum_creatinine_mg_dl', ('2160-0', 3.0, 'mg/dL'), ('14682-9', 80, '')),
    ('renal', 'creatinine_clearance_ml_min', ('2164-2', 20, 'mL/min'), ('2164-2', 90, 'units-unknown')),
    ('renal', 'creatinine_clearance_ml_min', ('2164-2', 20, 'mL/min'), ('2164-2', 90, 'mL/min/1.73m2')),
])
def test_a_newer_unreadable_result_leaves_the_field_unknown(
        routing, arm, field, old, newer):
    """It says a newer answer exists, so the older one is no longer current;
    it does not say what the answer is."""
    person = PersonFactory()
    _work_up(person, arm)
    _measure(person, *old, day=OLD)
    _measure(person, *newer, day=NEW)

    record = _refresh(person)

    assert getattr(record, field) is None
    # Creatinine alone cannot clear or fail the renal arm; eGFR 80 does.
    assert record.meets_crab is (False if field == 'serum_creatinine_mg_dl' else None)


@pytest.mark.parametrize('field, readable, unitless', [
    ('hemoglobin_g_dl', ('718-7', 8.0, 'g/dL'), ('59260-0', 5.0, '')),
    ('serum_calcium_mg_dl', ('17861-6', 12.0, 'mg/dL'), ('2000-8', 3.0, '')),
    ('serum_creatinine_mg_dl', ('2160-0', 3.0, 'mg/dL'), ('14682-9', 265, '')),
])
def test_a_unitless_molar_row_does_not_hide_a_readable_one_of_its_day(
        routing, field, readable, unitless):
    person = PersonFactory()
    kept = _measure(person, *readable)
    assert _measure(person, *unitless).measurement_id > kept.measurement_id

    assert float(getattr(_refresh(person), field)) == readable[1]
    # The date witness names the row the reader took.
    assert selected_lab_measurements(person, [field])[field] == kept


@pytest.mark.parametrize('mass_code, molar_code, value, field', [
    ('2160-0', '14682-9', 80, 'serum_creatinine_mg_dl'),
    ('17861-6', '2000-8', 2.3, 'serum_calcium_mg_dl'),
    ('718-7', '59260-0', 8.5, 'hemoglobin_g_dl'),
])
def test_a_resolved_alias_keeps_its_molar_code_unit_rule(
        routing, mass_code, molar_code, value, field):
    """An import that resolves the approved alias stores the mass concept and
    the lab's code as the source value: 80 with no unit is still not mg/dL."""
    from omop_core.models import Concept

    person = PersonFactory()
    concept = (Concept.objects.filter(concept_code=mass_code).first()
               or ConceptFactory(concept_code=mass_code,
                                 vocabulary=VocabularyFactory(vocabulary_id='LOINC')))
    _measure(person, molar_code, value, measurement_concept=concept)

    record = _refresh(person)

    assert getattr(record, field) is None
    assert record.meets_crab is None


def test_the_unit_concept_names_a_molar_unit():
    person = PersonFactory()
    _measure(person, '59260-0', 6.0, unit_concept=_ucum('mmol/L'))
    record = _refresh(person)
    assert record.hemoglobin_g_dl == Decimal('9.7')
    assert record.meets_crab is True


def test_a_molar_hemoglobin_is_kept_as_g_per_dl():
    """The pair cannot store mmol/L, and the trial matcher takes the number of
    a unit it does not know as it stands: 8.5 would be severe anaemia."""
    person = PersonFactory()
    _measure(person, '59260-0', 8.5, 'mmol/L')

    record = _refresh(person)

    assert record.hemoglobin_g_dl == Decimal('13.7')
    assert record.hemoglobin_level == Decimal('13.69690')
    assert record.hemoglobin_level_units == 'G/DL'


@pytest.mark.parametrize('code, value, unit, pair, stored', [
    ('2000-8', 2.3, 'mmol/L', 'serum_calcium_level', ('2.3', 'MMOL/L')),
    ('14682-9', 80, 'umol/L', 'serum_creatinine_level', ('80', 'UMOL/L')),
])
def test_calcium_and_creatinine_pairs_keep_the_reported_unit(
        code, value, unit, pair, stored):
    person = PersonFactory()
    _measure(person, code, value, unit)
    record = _refresh(person)
    assert (getattr(record, pair), getattr(record, f'{pair}_units')) == (
        Decimal(stored[0]), stored[1])


@pytest.mark.parametrize('value, expected', [(7.0, True), (7.1, None)])
def test_a_molar_reference_range_is_read_in_the_values_own_unit(value, expected):
    """LLN 8.3 mmol/L is 13.37 g/dL; 7.0 is 2.09 below it, 7.1 is 1.93."""
    person = PersonFactory()
    _measure(person, '59260-0', value, 'mmol/L', range_low=8.3, range_high=10.5)
    assert _refresh(person).meets_crab is expected


def test_a_display_name_clearance_is_converted_too():
    person = PersonFactory()
    _measure(person, 'Creatinine Clearance', 1.5, 'mL/s')
    assert _refresh(person).creatinine_clearance_ml_min == Decimal('90.0')


@pytest.mark.parametrize('unit, expected', [
    (None, 'mL/min'), ('', 'mL/min'), ('mL/min', 'mL/min'), ('ML / MIN', 'mL/min'),
    ('mL/minute', 'mL/min'), ('ml/sec', 'mL/s'), ('mL/s', 'mL/s'),
    ('mL/min/1.73m2', None), ('L/h', None),
])
def test_clearance_units(unit, expected):
    recognised, canonical = clearance_units.canonical_from_source(2, unit)
    factor = {'mL/min': 1, 'mL/s': 60}.get(expected)
    assert recognised is (expected is not None)
    assert canonical == (None if factor is None else Decimal(2 * factor))


def test_a_clearance_the_column_cannot_hold_is_not_a_number():
    assert clearance_units.canonical_from_source(99999.9, 'mL/min') == (True, Decimal('99999.9'))
    assert clearance_units.canonical_from_source(99999.9, 'mL/s') == (False, None)


def test_an_edit_still_cannot_state_mmol_per_litre():
    """The factor is for reading an import; the pair stores g/dL and g/L."""
    assert hemoglobin_units.normalize_unit('mmol/L') is None
    assert hemoglobin_units.canonical_from_pair(8.5, 'mmol/L') == (False, None)
