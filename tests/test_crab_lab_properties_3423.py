"""Generated histories of the five labs CRAB reads (#3423).

Whatever the rows of a lab look like, the derived number is one the lab stated
on the newest day it stated anything, and the lab witness names its row. The
seeds are fixed, so a failure reproduces.
"""
import random
from datetime import date, timedelta

import pytest

from omop_core.services.patient_record_service import (
    _get_laboratory_data, selected_lab_measurements,
)
from omop_core.signals import suppress_patient_record_refresh
from tests.factories import (
    ConceptFactory, MeasurementFactory, PersonFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db

MOLAR = {'59260-0', '2000-8', '14682-9'}
#: field -> codes and names, plausible values, factor from the canonical unit
#: into each unit (canonical first), units it does not convert, decimals.
LABS = {
    'hemoglobin_g_dl': (
        ['718-7', '59260-0', 'Hemoglobin [Mass/volume] in Blood'], (6, 16),
        {'g/dL': 1, 'g/L': 10, 'mmol/L': 1 / 1.6114}, {'mg/dL': 1000}, 1),
    'serum_calcium_mg_dl': (
        ['17861-6', '49765-1', '2000-8'], (7, 14),
        {'mg/dL': 1, 'mmol/L': 0.2495}, {'mg/L': 10, 'umol/L': 249.5}, 1),
    'serum_creatinine_mg_dl': (
        ['2160-0', '38483-4', '14682-9'], (0.5, 5),
        {'mg/dL': 1, 'umol/L': 88.42}, {'mg/L': 10, 'mmol/L': 0.08842}, 2),
    'creatinine_clearance_ml_min': (
        ['2164-2', 'Creatinine Clearance'], (10, 120),
        {'mL/min': 1, 'mL/s': 1 / 60}, {'L/h': 0.06}, 1),
    'egfr_ml_min_173m2': (
        ['62238-1', '33914-3'], (10, 120), {'mL/min/1.73m2': 1}, {}, 1),
}
KINDS = ['plain', 'plain', 'concept', 'converted', 'converted', 'no unit',
         'unknown unit', 'operator', 'text bound', 'text number', 'comment']


def _row(rnd, field, code, ucum, operators):
    """``(columns, true value, readable)``: readable is None for "may be either"
    and ``'nothing'`` when the row states no result."""
    _codes, (low, high), units, others, _places = LABS[field]
    true = rnd.uniform(low, high)
    unit = rnd.choice(list(units))
    sent = round(true * units[unit], 3)
    row = dict(value_as_number=sent, unit_source_value=unit,
               value_source_value=str(sent))
    kind = rnd.choice(KINDS)
    if kind == 'concept':
        row.update(unit_source_value='', unit_concept=ucum[unit])
        return row, true, True
    if kind == 'converted':
        stored = rnd.choice(list(units) + list(others))
        proof = (code in MOLAR or field == 'creatinine_clearance_ml_min'
                 or (field == 'hemoglobin_g_dl' and unit == 'mmol/L'))
        if not proof and {'mol' in stored, 'mol' in unit} == {True, False}:
            stored = unit  # a mass code is read by its text, unproven, as before
        factor = {**units, **others}[stored]
        row.update(value_as_number=round(true * factor, 5), unit_concept=ucum[stored],
                   value_source_value=rnd.choice([str(sent), '']))
        return row, true, None
    if kind == 'no unit':
        if code not in MOLAR:
            row['value_as_number'] = round(true, 3)
        row['unit_source_value'] = ''
        return row, true, code not in MOLAR
    if kind == 'unknown unit':
        row['unit_source_value'] = 'furlongs'
        return row, true, False
    if kind == 'operator':
        row['operator_concept'] = operators[rnd.choice('<>')]
        return row, true, False
    if kind == 'text bound' or (kind == 'text number' and code in MOLAR):
        comparator = rnd.choice(['<', '>', '<= ']) if kind == 'text bound' else ''
        row.update(value_as_number=None, value_as_string=f'{comparator}{sent}')
        return row, true, False
    if kind == 'comment':
        row.update(value_as_number=None, value_as_string='see note')
        return row, true, 'nothing'
    return row, true, True


@pytest.mark.parametrize('seed', range(6))
def test_a_derived_crab_lab_is_a_result_of_its_newest_day(seed, lab_field_mappings):
    rnd = random.Random(f'crab-{seed}')
    ucum = {unit: ConceptFactory(concept_code=unit, vocabulary=VocabularyFactory(vocabulary_id='UCUM'))
            for lab in LABS.values() for unit in {**lab[2], **lab[3]}}
    loinc = {code: ConceptFactory(concept_code=code, vocabulary=VocabularyFactory(vocabulary_id='LOINC'))
             for lab in LABS.values() for code in lab[0] if code[0].isdigit()}
    operators = {symbol: ConceptFactory(concept_code=symbol) for symbol in '<>'}
    numbers = 0
    for _ in range(50):
        field = rnd.choice(list(LABS))
        rows = {}
        with suppress_patient_record_refresh():
            person = PersonFactory()
            for _row_number in range(rnd.randint(1, 4)):
                code = rnd.choice(LABS[field][0])
                day = date(2026, 1, 1) + timedelta(days=rnd.randint(0, 2))
                columns, true, readable = _row(rnd, field, code, ucum, operators)
                if code in loinc and rnd.random() < 0.6:
                    columns['measurement_concept'] = loinc[code]
                stored = MeasurementFactory(
                    person=person, measurement_source_value=code,
                    measurement_date=day, **columns)
                rows[stored.pk] = (day, true, readable, columns)

        data = _get_laboratory_data(person)
        value = data.get(field)
        witness = selected_lab_measurements(person, [field]).get(field)

        stated = [row for row in rows.values() if row[2] != 'nothing']
        newest = [row for row in stated if row[0] == max(r[0] for r in stated)]
        detail = (field, value, witness and witness.pk, rows)
        tolerance = 0.06 if LABS[field][4] == 1 else 0.02

        def states(row):
            return row[2] is not False and (
                abs(float(value) - row[1]) <= tolerance + 0.004 * row[1])

        if value is None:
            assert not newest or not all(row[2] is True for row in newest), detail
            assert (witness is not None) is (field in data), detail
        else:
            numbers += 1
            assert any(states(row) for row in newest), detail
            assert witness is not None and states(rows[witness.pk]), detail
    assert numbers > 10  # the generator still produces readable histories
