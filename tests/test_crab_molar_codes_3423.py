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


@pytest.fixture(params=['checked-in table', 'curated mappings'])
def routing(request):
    """Both sources of the lab routing answer the same way."""
    if request.param == 'curated mappings':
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
@pytest.mark.parametrize('as_text', [False, True])
def test_a_unitless_molar_row_does_not_hide_a_readable_one_of_its_day(
        routing, field, readable, unitless, as_text):
    person = PersonFactory()
    kept = _measure(person, *readable)
    code, value, unit = unitless
    later = (_measure(person, code, None, unit, value_as_string=str(value))
             if as_text else _measure(person, code, value, unit))
    assert later.measurement_id > kept.measurement_id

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
    """Where a curator aliases the code, a row carries the mass concept and the
    lab's code as its source value: 80 with no unit is still not mg/dL."""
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
    ('milliliters per minute', 'mL/min'), ('Milliliter/Second', 'mL/s'),
    ('mL/min/1.73m2', None), ('mL/min/{1.73_m2}', None), ('L/h', None),
])
def test_clearance_units(unit, expected):
    recognised, canonical = clearance_units.canonical_from_source(2, unit)
    factor = clearance_units.UNIT_FACTORS.get(expected)
    assert recognised is (expected is not None)
    assert canonical == (None if factor is None else Decimal(2 * factor))


def test_a_clearance_the_column_cannot_hold_is_not_a_number():
    assert clearance_units.canonical_from_source(99999.9, 'mL/min') == (True, Decimal('99999.9'))
    assert clearance_units.canonical_from_source(99999.9, 'mL/s') == (False, None)


@pytest.mark.parametrize('old, new, expected', [
    (('2164-2', 90, 'mL/min/1.73m2'), ('Creatinine Clearance', 25, 'mL/min'), 25),
    (('Creatinine Clearance', 25, 'mL/min'), ('2164-2', 90, 'mL/min/1.73m2'), None),
    (('2164-2', 25, 'mL/min'), ('Creatinine Clearance', 90, 'units-unknown'), None),
])
def test_the_newest_clearance_decides_whatever_names_it(old, new, expected):
    person = PersonFactory()
    _measure(person, *old, day=OLD)
    newest = _measure(person, *new, day=NEW)
    value = _refresh(person).creatinine_clearance_ml_min
    assert value == (None if expected is None else Decimal(expected))
    field = 'creatinine_clearance_ml_min'
    assert selected_lab_measurements(person, [field])[field] == newest


@pytest.mark.parametrize('value, unit, operator, kept', [
    (30, 'mL/min/1.73m2', None, True),
    (15, 'mL/min', '<', False),   # a bound is evidence; 90 does not cancel it
])
def test_the_second_clearance_of_a_day(value, unit, operator, kept):
    person = PersonFactory()
    first = _measure(person, '2164-2', 90, 'mL/min')
    second = _measure(person, '2164-2', value, unit, operator_concept=(
        ConceptFactory(concept_code=operator) if operator else None))
    field = 'creatinine_clearance_ml_min'
    assert getattr(_refresh(person), field) == (Decimal('90.0') if kept else None)
    assert selected_lab_measurements(person, [field])[field] == (first if kept else second)


@pytest.mark.parametrize('stored, text, concept, sent, expected', [
    (0.5, 'mL/s', 'mL/min', '0.5', 30),    # the number as sent
    (30, 'mL/s', 'mL/min', '0.5', None),   # converted on load, text kept
    (30, 'mL/s', 'mL/min', '', None),      # neither can be shown
    (30, 'mL/min/1.73m2', 'mL/min', '30', None),  # the text says indexed
    (30, 'mL/minute', 'mL/min', '', 30),   # one unit spelled two ways
])
def test_a_clearance_with_two_units_needs_the_number_as_sent(
        stored, text, concept, sent, expected):
    person = PersonFactory()
    _measure(person, '2164-2', stored, text, unit_concept=_ucum(concept),
             value_source_value=sent)
    value = _refresh(person).creatinine_clearance_ml_min
    assert value == (None if expected is None else Decimal(expected))


@pytest.mark.parametrize('field, code, stored, text, concept, sent, expected', [
    # A load that converted 5.0 mmol/L to 8.1 g/dL and kept the text must not
    # be converted again into a normal 13.1.
    ('hemoglobin_g_dl', '718-7', 8.1, 'mmol/L', 'g/dL', '5.0', None),
    ('hemoglobin_g_dl', '718-7', 8.1, 'mmol/L', 'g/dL', '', None),
    ('hemoglobin_g_dl', '718-7', 8.1, 'mmol/L', 'g/dL', '8.1', '13.1'),
    ('hemoglobin_g_dl', '59260-0', 8.5, 'g/dL', 'mmol/L', '13.7', None),
    ('serum_creatinine_mg_dl', '14682-9', 3.39, 'umol/L', 'mg/dL', '300', None),
    ('serum_creatinine_mg_dl', '14682-9', 300, 'umol/L', 'mg/dL', '300', '3.39'),
    ('serum_creatinine_mg_dl', '14682-9', 80, 'mg/dL', 'umol/L', '0.9', None),
    ('serum_calcium_mg_dl', '2000-8', 3.2, 'mg/dL', 'mmol/L', '12.8', None),
    ('serum_calcium_mg_dl', '2000-8', 12.8, 'mmol/L', 'mg/dL', '3.2', None),
    # The concept may name a unit the field does not convert.
    ('serum_calcium_mg_dl', '2000-8', 92.18, 'mmol/L', 'mg/L', '2.3', None),
    ('serum_calcium_mg_dl', '2000-8', 2.3, 'mmol/L', 'mg/L', '2.3', '9.2'),
    # A text promop cannot read: the concept is not its unit.
    ('serum_calcium_mg_dl', '2000-8', 4.6, 'mEq/L', 'mmol/L', '4.6', None),
])
def test_text_and_concept_in_two_units_need_the_number_as_sent(
        routing, field, code, stored, text, concept, sent, expected):
    person = PersonFactory()
    _measure(person, code, stored, text, unit_concept=_ucum(concept),
             value_source_value=sent)
    assert getattr(_refresh(person), field) == (expected and Decimal(expected))


@pytest.mark.parametrize('field, code, text', [
    ('serum_creatinine_mg_dl', '14682-9', '80'),
    ('hemoglobin_g_dl', '59260-0', '8.5'),
    ('serum_calcium_mg_dl', '2000-8', '3.2'),
])
def test_a_text_only_molar_result_is_not_stored_as_mass(
        lab_field_mappings, field, code, text):
    """The generic curated reader matches the row's concept, not only its code."""
    from omop_core.models import Concept

    person = PersonFactory()
    _measure(person, code, None, 'mmol/L', value_as_string=text,
             measurement_concept=Concept.objects.get(concept_code=code))
    record = _refresh(person)
    assert getattr(record, field) is None
    assert record.meets_crab is None


@pytest.mark.parametrize('arm, field, old, newer', [
    ('anemia', 'hemoglobin_g_dl', ('718-7', 8.0, 'g/dL'),
     dict(code='59260-0', value=None, unit='mmol/L', value_as_string='>8')),
    ('calcium', 'serum_calcium_mg_dl', ('17861-6', 9.4, 'mg/dL'),
     dict(code='2000-8', value=3200, unit='mmol/L', concept='umol/L')),
    ('renal', 'creatinine_clearance_ml_min', ('2164-2', 90, 'mL/min'),
     dict(code='Creatinine Clearance', value=None, unit='mL/min', value_as_string='< 15')),
    ('renal', 'creatinine_clearance_ml_min', ('2164-2', 90, 'mL/min'),
     dict(code='2164-2', value=None, unit='mL/s', value_as_string='=<.5')),
    ('anemia', 'hemoglobin_g_dl', ('718-7', 8.0, 'g/dL'),
     dict(code='59260-0', value=None, unit='mmol/L', value_as_string='8.5')),
])
def test_a_newest_result_with_no_number_stops_the_fields_other_codes(
        routing, arm, field, old, newer):
    """A bound or a molar number kept as text, and an unproven unit."""
    person = PersonFactory()
    _work_up(person, arm)
    _measure(person, *old, day=OLD)
    newer = dict(newer)
    if concept := newer.pop('concept', None):
        newer['unit_concept'] = _ucum(concept)
    newest = _measure(person, newer.pop('code'), newer.pop('value'), **newer)

    record = _refresh(person)

    assert getattr(record, field) is None
    assert record.meets_crab is None
    assert selected_lab_measurements(person, [field])[field] == newest


@pytest.mark.parametrize('comment', ['hemolyzed, see comment', '2nd sample hemolyzed'])
def test_a_comment_is_not_a_result(comment):
    person = PersonFactory()
    _measure(person, '718-7', 8.0, 'g/dL', day=OLD)
    _measure(person, '59260-0', None, value_as_string=comment)
    assert _refresh(person).hemoglobin_g_dl == Decimal('8.0')


@pytest.mark.parametrize('clearance, day, expected', [
    ((25, 'mL/min/1.73m2', None), NEW, None),
    ((25, 'furlongs', None), NEW, None),
    ((15, 'mL/min', '<'), NEW, None),
    ((60, 'mL/min', '>'), NEW, False),              # rules out a low value
    ((1, 'mL/s', '>='), NEW, False),
    ((0.5, 'mL/s', '>'), NEW, None),                # above 30 may be below 40
    ((39.98, 'mL/min', '>'), NEW, None),
    ((60, 'mL/min/1.73m2', '>'), NEW, None),
    ((25, 'milliliters per minute', None), NEW, True),
    ((25, 'mL/min/1.73m2', None), OLD, False),      # the eGFR is newer
])
def test_an_unreadable_clearance_is_not_answered_by_an_older_egfr(clearance, day, expected):
    person = PersonFactory()
    _work_up(person)
    value, unit, operator = clearance
    _measure(person, '2164-2', value, unit, day=day, operator_concept=(
        ConceptFactory(concept_code=operator) if operator else None))
    assert _refresh(person).meets_crab is expected


def test_an_entered_egfr_answers_from_the_refresh_that_dates_it():
    """An edit does not know the day of the eGFR it carries (it can be entered
    for an earlier one). While it is pending the arm stays unknown; the refresh
    that reads its projected fact compares the days."""
    from omop_core.services.patient_record_service import recompute_patient_record_fields

    person = PersonFactory()
    _work_up(person)
    _measure(person, '2164-2', 25, 'mL/min/1.73m2')
    record = _refresh(person)
    assert record.meets_crab is None

    record.egfr_ml_min_173m2 = Decimal('70')
    recompute_patient_record_fields(record, changed_fields={'egfr_ml_min_173m2'})
    assert record.meets_crab is None
    assert _refresh(person).meets_crab is None

    _measure(person, '62238-1', 70, 'mL/min/1.73m2', day=date(2026, 10, 2))
    assert _refresh(person).meets_crab is False


@pytest.mark.parametrize('extra_code, vocabulary', [
    ('271026005', 'SNOMED'), ('20509-6', 'LOINC')])
def test_another_additional_concept_is_still_read(
        lab_field_mappings, extra_code, vocabulary):
    """Lab routing takes LOINC ones; the generic reader keeps the rest."""
    from omop_core.models import FieldConceptMapping, FieldConceptMappingConcept

    concept = ConceptFactory(concept_code=extra_code,
                             vocabulary=VocabularyFactory(vocabulary_id=vocabulary))
    FieldConceptMappingConcept.objects.create(
        mapping=FieldConceptMapping.objects.get(field_name='hemoglobin_g_dl'),
        concept=concept, status='approved')
    person = PersonFactory()
    _measure(person, extra_code, 8.0, 'g/dL', measurement_concept=concept)
    assert _refresh(person).meets_crab is True


def test_a_text_bound_is_read_through_the_curated_routing(lab_field_mappings):
    """Also when the person has no numeric LOINC row at all: the older result
    has a local concept. The checked-in table does not list this code."""
    from omop_core.models import FieldConceptMapping, FieldConceptMappingConcept

    mapping = FieldConceptMapping.objects.get(field_name='hemoglobin_g_dl')
    concept = ConceptFactory(concept_code='30313-1',
                             vocabulary=VocabularyFactory(vocabulary_id='LOINC'))
    FieldConceptMappingConcept.objects.create(
        mapping=mapping, concept=concept, status='approved')
    person = PersonFactory()
    _measure(person, 'Hemoglobin [Mass/volume] in Blood', 8.0, 'g/dL', day=OLD,
             measurement_concept=ConceptFactory(
                 vocabulary=VocabularyFactory(vocabulary_id='LOCAL')))
    newest = _measure(person, '30313-1', None, 'g/dL', value_as_string='>8',
                      measurement_concept=concept)
    assert _refresh(person).hemoglobin_g_dl is None
    assert selected_lab_measurements(
        person, ['hemoglobin_g_dl'])['hemoglobin_g_dl'] == newest


MOLAR_LABS = [
    ('14682-9', 'Creatinine [Moles/volume] in Serum or Plasma', 80, 'serum_creatinine_mg_dl'),
    ('2000-8', 'Calcium [Moles/volume] in Serum or Plasma', 2.3, 'serum_calcium_mg_dl'),
    ('59260-0', 'Hemoglobin [Moles/volume] in Blood', 8.5, 'hemoglobin_g_dl'),
]


def _observation(code, display, quantity):
    return {
        'resourceType': 'Observation', 'status': 'final',
        'effectiveDateTime': '2026-10-01',
        'code': {'coding': [{'system': 'http://loinc.org', 'code': code,
                             'display': display}]},
        'valueQuantity': quantity,
    }


@pytest.mark.parametrize('code, display, value, field', MOLAR_LABS)
def test_a_fhir_sync_without_a_unit_is_no_evidence(
        lab_field_mappings, code, display, value, field):
    """The sync stores the display text, not the code, as the source value, so
    the row's own concept is all that says the result is molar."""
    from omop_core.models import Measurement
    from patient_portal.api.fhir.sync import FhirSyncView

    person = PersonFactory()
    observations = [_observation(code, display, {'value': value})]
    view = FhirSyncView()
    for _ in range(2):  # a repeated sync adds nothing
        cache = view._preload_concepts(observations)
        view._ingest_observations(
            person, observations, ConceptFactory(), cache, 'tester', None, {})

    row = Measurement.objects.get(person=person)
    assert row.measurement_concept.concept_code == code
    assert row.measurement_source_value == display
    record = _refresh(person)
    assert getattr(record, field) is None
    assert record.meets_crab is None


def _bulk_import(tmp_path, monkeypatch, *observations):
    import json
    from io import StringIO

    from django.core.management import call_command
    from django.db import connection

    from omop_core.models import Measurement
    from patient_portal.models import Identity

    # The command reconnects between batches, which would end the transaction.
    monkeypatch.setattr(connection, 'close', lambda: None)
    Identity.objects.create_user(email='importer@example.test', is_staff=True)
    path = tmp_path / 'bundle.json'
    path.write_text(json.dumps({'resourceType': 'Bundle', 'entry': [
        {'fullUrl': 'urn:uuid:p1', 'resource': {
            'resourceType': 'Patient', 'id': 'p1', 'gender': 'female',
            'birthDate': '1960-01-01',
            'name': [{'family': 'Molar', 'given': ['Lab']}]}},
        *({'resource': {**observation, 'subject': {'reference': 'Patient/p1'}}}
          for observation in observations),
    ]}))
    call_command('bulk_import_fhir_bundle', file=str(path), org_slug='molar-labs',
                 skip_refresh=True, stdout=StringIO(), stderr=StringIO())
    return Measurement.objects.get()


def test_the_bulk_importer_reads_a_coded_unit(tmp_path, monkeypatch):
    """FHIR's display unit is optional; without the coded one the result would
    be unitless and no evidence."""
    row = _bulk_import(tmp_path, monkeypatch, _observation(
        '59260-0', 'Hemoglobin', {'value': 5.0, 'code': 'mmol/L',
                                  'system': 'http://unitsofmeasure.org'}))
    assert row.unit_source_value == 'mmol/L'
    assert _refresh(row.person).meets_crab is True


@pytest.mark.parametrize('operator_loaded', [True, False])
def test_the_bulk_importer_keeps_a_comparator(tmp_path, monkeypatch, operator_loaded):
    """`>5 mmol/L` is a bound: read as 5 it would be anemia."""
    if operator_loaded:
        ConceptFactory(concept_id=4172704, concept_code='>')
    row = _bulk_import(tmp_path, monkeypatch, _observation(
        '59260-0', 'Hemoglobin', {'value': 5, 'comparator': '>', 'unit': 'mmol/L'}))
    assert (row.value_as_string, row.value_as_number, row.operator_concept_id) == (
        '>5', Decimal('5'), 4172704 if operator_loaded else None)
    assert _refresh(row.person).meets_crab is None


def test_an_edit_still_cannot_state_mmol_per_litre():
    """The factor is for reading an import; the pair stores g/dL and g/L."""
    assert hemoglobin_units.normalize_unit('mmol/L') is None
    assert hemoglobin_units.canonical_from_pair(8.5, 'mmol/L') == (False, None)


def _upload(observation):
    import json

    from django.core.files.uploadedfile import SimpleUploadedFile
    from rest_framework.test import APIClient

    from omop_core.models import Measurement
    from patient_portal.models import Identity

    client = APIClient()
    client.force_authenticate(
        Identity.objects.filter(email='uploader@example.test').first()
        or Identity.objects.create_user(
            email='uploader@example.test', is_staff=True, is_superuser=True))
    bundle = {'resourceType': 'Bundle', 'type': 'collection', 'entry': [
        {'fullUrl': 'urn:uuid:p1', 'resource': {
            'resourceType': 'Patient', 'id': 'p1', 'gender': 'female',
            'birthDate': '1960-01-01',
            'name': [{'family': 'Bound', 'given': ['Lab']}]}},
        {'resource': {**observation, 'subject': {'reference': 'Patient/p1'}}},
    ]}
    response = client.post('/api/v1/patient-records/upload_fhir/', {
        'file': SimpleUploadedFile('b.json', json.dumps(bundle).encode(),
                                   content_type='application/json')},
        format='multipart')
    assert response.status_code < 300, response.content
    return Measurement.objects.get()


@pytest.mark.parametrize('operator_loaded', [True, False])
def test_a_fhir_upload_keeps_a_comparator(operator_loaded):
    if operator_loaded:
        ConceptFactory(concept_id=4172704, concept_code='>')

    row = _upload(_observation('59260-0', 'Hemoglobin', {
        'value': 5, 'comparator': '>', 'unit': 'mmol/L'}))
    assert (row.value_as_string, row.value_as_number, row.operator_concept_id) == (
        '>5', Decimal('5'), 4172704 if operator_loaded else None)
    assert _refresh(row.person).hemoglobin_g_dl is None

    # A corrected, exact result clears the bound.
    row = _upload(_observation('59260-0', 'Hemoglobin', {'value': 5, 'unit': 'mmol/L'}))
    assert (row.value_as_number, row.operator_concept_id) == (Decimal('5'), None)
    assert _refresh(row.person).meets_crab is True


@pytest.mark.parametrize('code, quantity', [
    ({'text': 'Hemoglobin [Moles/volume] in Blood'}, (5, '>', 'mmol/L')),
    ({'text': 'Creatinine [Moles/volume] in Serum or Plasma'}, (200, '<', 'umol/L')),
    ({'text': 'creatinine'}, (3, '<', 'mg/dL')),
])
def test_an_uploaded_bound_is_one_whatever_names_the_lab(code, quantity):
    """No operator concept is loaded and no LOINC code is sent; the name finds
    the concept, or is itself the historical one."""
    for molar, display, _value, _field in MOLAR_LABS:
        ConceptFactory(concept_code=molar, concept_name=display,
                       vocabulary=VocabularyFactory(vocabulary_id='LOINC'))
    ConceptFactory(concept_code='LOCAL-CREA', concept_name='creatinine',
                   vocabulary=VocabularyFactory(vocabulary_id='LOCAL'))
    value, comparator, unit = quantity
    row = _upload({**_observation('', '', {
        'value': value, 'comparator': comparator, 'unit': unit}), 'code': code})
    assert row.value_as_number == value
    record = _refresh(row.person)
    assert (record.hemoglobin_g_dl, record.serum_creatinine_mg_dl) == (None, None)
    assert record.meets_crab is None


def test_a_worded_bound_is_not_an_exact_light_chain():
    """`<100 mg/L` beside a lambda of 1 is not a ratio of 100."""
    person = PersonFactory()
    _measure(person, '36916-5', 100, 'mg/L', value_as_string='<100')
    _measure(person, '33944-0', 1, 'mg/L')
    assert _refresh(person).meets_slim is not True


def test_the_local_code_of_a_mapped_lab_keeps_its_bound(lab_field_mappings):
    """Whatever code came in, the row's own wording says it is a bound."""
    from omop_core.models import Concept

    person = PersonFactory()
    _measure(person, 'HGB', 5, 'g/dL', value_as_string='>5',
             measurement_concept=Concept.objects.get(concept_code='718-7'))
    assert _refresh(person).hemoglobin_g_dl is None


@pytest.mark.parametrize('importer', ['upload', 'bulk'])
def test_another_labs_bound_does_not_revive_an_older_result(
        importer, tmp_path, monkeypatch):
    """No operator concept is loaded, and ALT's reader skips a row without a
    number: an import that dropped it would make the 400 current again."""
    observation = _observation('1742-6', 'ALT', {
        'value': 5, 'comparator': '<', 'unit': 'U/L'})
    row = (_upload(observation) if importer == 'upload'
           else _bulk_import(tmp_path, monkeypatch, observation))
    _measure(row.person, '1742-6', 400, 'U/L', day=OLD)
    assert row.value_as_string == '<5'
    assert _refresh(row.person).alt_u_l == 5


# --- Replacing the number of a bounded row replaces the bound -----------------

def _bounded(person, value, text, *, operator, **extra):
    """A result worded as a bound, as an import stores it."""
    if operator:
        extra['operator_concept'] = ConceptFactory(
            concept_id=4172704, concept_code='>', standard_concept='S')
    return _measure(person, '718-7', value, 'g/dL', value_as_string=text, **extra)


def _patch_url(url, payload):
    from rest_framework.test import APIClient

    from patient_portal.models import Identity
    client = APIClient()
    client.force_authenticate(Identity.objects.create_user(
        email=f'lab-editor-{Identity.objects.count()}@example.test',
        is_staff=True, is_superuser=True))
    response = client.patch(url, payload, format='json')
    assert response.status_code == 200, response.data


def _patch_result(row, payload):
    _patch_url(f'/api/lab-results/measurements/{row.measurement_id}/', payload)
    row.refresh_from_db()


@pytest.mark.parametrize('operator', [False, True])
def test_a_corrected_number_is_not_the_old_bound(operator):
    """The lab dialog shows the number only and sends the stored text back."""
    person = PersonFactory()
    row = _bounded(person, 5, '>5', operator=operator)
    assert _refresh(person).hemoglobin_g_dl is None
    _patch_result(row, {'value': 12.5, 'value_string': '>5', 'measured_at': str(NEW),
                        'range_low': None, 'range_high': None})
    assert (row.value_as_string, row.operator_concept_id) == (None, None)
    assert _refresh(person).hemoglobin_g_dl == Decimal('12.5')


def test_a_padded_stored_text_sent_back_is_not_a_new_one():
    person = PersonFactory()
    row = _bounded(person, 5, '  >5 ', operator=False)
    _patch_result(row, {'value': 12.5, 'value_string': '  >5 '})
    assert row.value_as_string is None
    assert _refresh(person).hemoglobin_g_dl == Decimal('12.5')


@pytest.mark.parametrize('operator', [False, True])
@pytest.mark.parametrize('bulk', [False, True])
def test_the_measurement_api_replaces_the_bound_with_the_number(bulk, operator):
    person = PersonFactory()
    row = _bounded(person, 5, '>5', operator=operator)
    if bulk:
        _patch_url('/api/v1/measurements/bulk_update/',
                   [{'measurement_id': row.pk, 'value_as_number': 12.5}])
    else:
        _patch_url(f'/api/v1/measurements/{row.pk}/', {'value_as_number': 12.5})
    row.refresh_from_db()
    assert (row.value_as_string, row.operator_concept_id) == (None, None)
    assert _refresh(person).hemoglobin_g_dl == Decimal('12.5')


def test_the_measurement_api_keeps_an_operator_the_caller_sent():
    person = PersonFactory()
    row = _bounded(person, 5, '>5', operator=True)
    _patch_url(f'/api/v1/measurements/{row.pk}/',
               {'value_as_number': 6, 'operator_concept': 4172704})
    row.refresh_from_db()
    assert row.operator_concept_id == 4172704
    assert _refresh(person).hemoglobin_g_dl is None


def test_a_lab_edit_that_keeps_the_number_keeps_the_bound():
    person = PersonFactory()
    row = _bounded(person, 5, '>5', operator=True)
    _patch_result(row, {'value': 5, 'value_string': '>5', 'measured_at': str(OLD)})
    assert (row.value_as_string, row.operator_concept_id) == ('>5', 4172704)
    assert _refresh(person).hemoglobin_g_dl is None


def test_a_lab_edit_can_state_a_new_bound_and_keeps_other_text():
    person = PersonFactory()
    row = _bounded(person, 5, '>5', operator=True)
    _patch_result(row, {'value': 6, 'value_string': '>6'})
    assert (row.value_as_string, row.operator_concept_id) == ('>6', 4172704)
    assert _refresh(person).hemoglobin_g_dl is None
    # `<=` names a concept this database does not hold: the wording says it.
    _patch_result(row, {'value': 6, 'value_string': '<=6'})
    assert (row.value_as_string, row.operator_concept_id) == ('<=6', None)
    assert _refresh(person).hemoglobin_g_dl is None
    ConceptFactory(concept_id=4171755, concept_code='>=', standard_concept='S')
    for text in ('>=7', '\u22657'):
        _patch_result(row, {'value': 7, 'value_string': text})
        assert (row.value_as_string, row.operator_concept_id) == (text, 4171755)
    noted = _measure(PersonFactory(), '718-7', 5, 'g/dL', value_as_string='hemolyzed')
    _patch_result(noted, {'value': 6, 'value_string': 'hemolyzed'})
    assert noted.value_as_string == 'hemolyzed'


@pytest.mark.parametrize('operator', [False, True])
@pytest.mark.parametrize('writer', ['projection', 'write service'])
def test_a_same_day_record_edit_replaces_the_bound(lab_field_mappings, writer, operator):
    from django.utils import timezone

    from omop_core.models import Concept, Measurement
    person, today = PersonFactory(), timezone.localdate()
    concept = Concept.objects.get(concept_code='718-7', vocabulary_id='LOINC')
    row = _bounded(person, 5, '>5', operator=operator, day=today, measurement_concept=concept)
    if writer == 'projection':
        from omop_core.services.omop_projection import project_single_value
        ConceptFactory(concept_id=32817)
        assert project_single_value(person, 'hemoglobin_g_dl', 12.5, {
            'omop_table': 'measurement', 'source_value': '718-7', 'unit': 'g/dL',
            'value_kind': 'number', 'type_concept_id': 32817,
            'concept_id': concept.concept_id, 'concept_code': '718-7'})
    else:
        from omop_core.services.omop_write_service import _sync_measurement
        _sync_measurement(person, 'hemoglobin_g_dl', Decimal('12.5'), today)
    assert Measurement.objects.get(person=person).pk == row.pk
    assert _refresh(person).hemoglobin_g_dl == Decimal('12.5')


def test_an_unchanged_result_with_an_equals_operator_is_not_rewritten(lab_field_mappings):
    from omop_core.models import Concept, Measurement
    from omop_core.services.omop_projection import project_single_value
    person, day = PersonFactory(), date(2026, 9, 1)
    ConceptFactory(concept_id=32817)
    concept = Concept.objects.get(concept_code='718-7', vocabulary_id='LOINC')
    row = _measure(person, '718-7', 12.5, 'g/dL', day=day, measurement_concept=concept,
                   operator_concept=ConceptFactory(concept_id=4172703, concept_code='='))
    project_single_value(person, 'hemoglobin_g_dl', 12.5, {
        'omop_table': 'measurement', 'source_value': '718-7', 'unit': 'g/dL',
        'value_kind': 'number', 'type_concept_id': 32817,
        'concept_id': concept.concept_id, 'concept_code': '718-7'}, fact_date=day)
    assert Measurement.objects.get(person=person).pk == row.pk
    row.refresh_from_db()
    assert (row.operator_concept_id, row.is_erroneous) == (4172703, False)


@pytest.mark.parametrize('unit', ['mcmol/L', 'umoles/L', 'umol/L'])
def test_a_lab_spelling_of_the_molar_unit_is_read(unit):
    person = PersonFactory()
    _measure(person, '14682-9', 300, unit, unit_concept=_ucum('umol/L'))
    assert _refresh(person).serum_creatinine_mg_dl == Decimal('3.39')


@pytest.mark.parametrize('text', ['=6.2', '6.2e0', '6,2', ' 6.2 '])
def test_a_newer_molar_number_kept_as_text_hides_the_older_one(text):
    person = PersonFactory()
    _measure(person, '718-7', 8, 'g/dL', day=OLD)
    _measure(person, '59260-0', None, 'mmol/L', value_as_string=text)
    assert _refresh(person).hemoglobin_g_dl is None
