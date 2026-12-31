"""A same-day record edit keeps the reference range in the unit of the number (#3443).

The edit reuses the imported row. It changed the number and its unit and left
the range as imported, so 12.5 g/dL was compared with an LLN of 120 g/L and a
normal hemoglobin was reported as anemia.
"""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from omop_core.models import Concept, Measurement
from omop_core.services.omop_projection import project_single_value
from omop_core.services.patient_record_service import refresh_patient_record
from tests.factories import (
    ConceptFactory, MeasurementFactory, PersonFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db

HEMOGLOBIN, CALCIUM = 'hemoglobin_g_dl', 'serum_calcium_mg_dl'
PLATELETS = 'platelet_count_thousand_per_ul'
CODES = {HEMOGLOBIN: ('718-7', 'g/dL'), CALCIUM: ('17861-6', 'mg/dL'),
         PLATELETS: ('777-3', '10*3/uL'),
         'ldh_u_l': ('2532-0', 'U/L'),
         'serum_creatinine_mg_dl': ('2160-0', 'mg/dL'),
         'bilirubin_total_mg_dl': ('1975-2', 'mg/dL')}
#: The rest of a negative CRAB work-up.
NORMAL = {
    HEMOGLOBIN: ('718-7', 13.0, 'g/dL'), CALCIUM: ('17861-6', 9.4, 'mg/dL'),
    'renal': ('62238-1', 80, 'mL/min/1.73m2'),
    'bone': ('hko:number-of-bone-lesions', 0, ''),
}


def _ucum(code):
    return ConceptFactory(
        concept_code=code, vocabulary=VocabularyFactory(vocabulary_id='UCUM'))


def _import(field, value, unit, low=None, high=None, **extra):
    """A person with a negative work-up whose *field* was imported today."""
    person, today = PersonFactory(), timezone.localdate()
    for name, (code, number, number_unit) in NORMAL.items():
        if name != field:
            MeasurementFactory(
                person=person, measurement_source_value=code, value_as_number=number,
                unit_source_value=number_unit, measurement_date=today - timedelta(days=1))
    code = CODES[field][0]
    concept = (Concept.objects.filter(concept_code=code, vocabulary_id='LOINC').first()
               or ConceptFactory(concept_code=code,
                                 vocabulary=VocabularyFactory(vocabulary_id='LOINC')))
    row = MeasurementFactory(
        person=person, measurement_concept=concept, measurement_source_value=code,
        measurement_date=today, value_as_number=value, unit_source_value=unit,
        range_low=low, range_high=high, **extra)
    row.refresh_from_db()
    return row


def _edit(row, field, value, unit=None):
    if not Concept.objects.filter(pk=32817).exists():
        ConceptFactory(concept_id=32817)
    code, default = CODES[field]
    assert project_single_value(row.person, field, value, {
        'omop_table': 'measurement', 'source_value': code, 'unit': unit or default,
        'value_kind': 'number', 'type_concept_id': 32817,
        'concept_id': row.measurement_concept_id, 'concept_code': code})
    assert Measurement.objects.get(
        person=row.person, measurement_source_value=code).pk == row.pk
    row.refresh_from_db()
    return row.range_low, row.range_high


def _crab(row):
    record = refresh_patient_record(row.person)
    record.refresh_from_db()
    return record.meets_crab


def test_a_normal_hemoglobin_edited_in_another_unit_is_not_anemia():
    row = _import(HEMOGLOBIN, 130, 'g/L', low=120, high=160)
    assert _crab(row) is False
    assert _edit(row, HEMOGLOBIN, 12.5) == (12, 16)
    assert _crab(row) is False


def test_a_normal_calcium_edited_in_another_unit_is_not_hypercalcaemia():
    row = _import(CALCIUM, 2.4, 'mmol/L', low=2.1, high=2.6)
    assert _crab(row) is False
    low, high = _edit(row, CALCIUM, 9.5)
    assert (round(low, 2), round(high, 2)) == (Decimal('8.42'), Decimal('10.42'))
    assert _crab(row) is False


@pytest.mark.parametrize('field, value, unit, low, high, edited', [
    # 2 g/dL below 15, and above the fixed 10.
    (HEMOGLOBIN, 150, 'g/L', 150, 180, 12.5),
    # 1 mg/dL above 2.4 mmol/L (9.6 mg/dL), and below the fixed 11.
    (CALCIUM, 2.3, 'mmol/L', 2.1, 2.4, 10.8),
])
def test_the_relative_arm_still_answers_after_the_edit(field, value, unit, low, high, edited):
    """Dropping the range instead of converting it would lose these."""
    row = _import(field, value, unit, low, high)
    assert _crab(row) is False
    _edit(row, field, edited)
    assert _crab(row) is True


def test_a_range_in_the_same_unit_is_left_alone():
    row = _import(HEMOGLOBIN, 13, 'gm/dL', low=0, high=16)
    assert _edit(row, HEMOGLOBIN, 12.5) == (0, 16)


def test_a_row_converted_on_write_holds_its_range_in_the_concepts_unit():
    row = _import(HEMOGLOBIN, 13, 'g/L', low=12, high=16,
                  unit_concept=_ucum('g/dL'), value_source_value='130')
    assert _edit(row, HEMOGLOBIN, 12.5) == (12, 16)
    assert _crab(row) is False


@pytest.mark.parametrize('extra', [
    # Neither 130 nor its conversion: nothing shows the unit of the number.
    dict(unit='g/L', unit_concept='g/dL', value_source_value='7'),
    dict(unit='furlongs'),
    # mmol/L text, g/dL concept and no number as sent (#3423).
    dict(unit='mmol/L', unit_concept='g/dL'),
])
def test_a_range_whose_unit_cannot_be_shown_is_dropped(extra):
    extra = dict(extra)
    if 'unit_concept' in extra:
        extra['unit_concept'] = _ucum(extra['unit_concept'])
    row = _import(HEMOGLOBIN, 13, extra.pop('unit'), low=120, high=160, **extra)
    assert _edit(row, HEMOGLOBIN, 12.5) == (None, None)
    assert _crab(row) is False


def test_a_row_with_no_unit_is_in_the_unit_its_reader_assumes():
    row = _import(HEMOGLOBIN, 13, '', low=12, high=16)
    assert _edit(row, HEMOGLOBIN, 12.5) == (12, 16)


def test_the_range_moves_into_whatever_unit_the_mapping_writes():
    row = _import(HEMOGLOBIN, 13, 'g/dL', low=12, high=16)
    assert _edit(row, HEMOGLOBIN, 125, unit='g/L') == (120, 160)


def test_another_lab_converts_its_range_between_related_units():
    row = _import(PLATELETS, 200000, '/uL', low=150000, high=400000)
    assert _edit(row, PLATELETS, 210) == (150, 400)


@pytest.mark.parametrize('field, unit', [
    (PLATELETS, 'x10E3/uL'), (PLATELETS, 'K/cu mm'), (PLATELETS, ''), ('ldh_u_l', 'IU/L'),
])
def test_another_lab_keeps_a_range_whose_unit_is_only_spelled_differently(field, unit):
    """Nothing shows these units differ, and dropping a right range loses data."""
    row = _import(field, 200, unit, low=150, high=400)
    assert _edit(row, field, 210) == (150, 400)


@pytest.mark.parametrize('field, value, low, high, edited', [
    ('serum_creatinine_mg_dl', 80, 60, 110, 1.0),
    ('bilirubin_total_mg_dl', 10, 3, 21, 3.0),
])
def test_another_lab_drops_a_range_in_a_unit_known_to_differ(field, value, low, high, edited):
    """3.0 mg/dL bilirubin is not within 3-21 umol/L."""
    row = _import(field, value, 'umol/L', low, high)
    assert _edit(row, field, edited) == (None, None)


def test_another_lab_drops_a_range_whose_unit_was_never_shown():
    row = _import(PLATELETS, 200, '/uL', low=150000, high=400000, unit_concept=_ucum('10*3/uL'))
    assert _edit(row, PLATELETS, 210) == (None, None)


def test_a_calcium_converted_on_write_keeps_its_proven_range():
    """95 mg/L stored as 9.5 mg/dL: the CRAB reader does not read mg/L."""
    row = _import(CALCIUM, 9.5, 'mg/L', low=8.4, high=9.6,
                  unit_concept=_ucum('mg/dL'), value_source_value='95')
    assert _edit(row, CALCIUM, 10.8) == (Decimal('8.4'), Decimal('9.6'))
    assert _crab(row) is True


def test_a_placeholder_limit_that_does_not_fit_does_not_stop_the_edit():
    row = _import(PLATELETS, 200, '10*3/uL', low=150, high=Decimal('99999999'))
    assert _edit(row, PLATELETS, 210000, unit='/uL') == (150000, None)
    assert row.value_as_number == 210000
