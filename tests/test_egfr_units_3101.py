"""eGFR is a threshold input, so its unit and its operator must be read (#3101).

``egfr_ml_min_173m2`` feeds CRAB's 40 mL/min and renal adequacy's 30. The
generic LOINC projection used to copy ``value_as_number`` whatever its unit, so
1 mL/s/1.73 m2 (60 mL/min/1.73 m2) read as severe renal failure, and a stated
``>30`` read as exactly 30. Both now leave the field as the lab's number in the
threshold's unit, or unknown when the row cannot state one.
"""
import pytest

from omop_core.services.patient_record_service import (
    derive_meets_crab, refresh_patient_record,
)
from tests.factories import ConceptFactory, MeasurementFactory, PersonFactory

pytestmark = pytest.mark.django_db


def _egfr(person, value, unit='', **extra):
    MeasurementFactory(
        person=person, measurement_source_value='33914-3',
        value_as_number=value, unit_source_value=unit, **extra)


def _record(person):
    return refresh_patient_record(person)


@pytest.mark.parametrize('value, unit, stored, crab', [
    ('30', 'mL/min/1.73m2', '30.0', True),
    ('30', '', '30.0', True),                 # no unit is the canonical one
    ('1', 'mL/s/1.73m2', '60.0', None),       # 60 mL/min, not renal failure
    ('0.5', 'mL/s/1.73m2', '30.0', True),
    # Lab spellings of the indexed unit (case, spaces, superscript, caret).
    ('30', 'mL/min/1.73 m²', '30.0', True),
    ('30', 'mL/min/1.73m^2', '30.0', True),
    ('30', 'ml/min/1.73sqm', '30.0', True),
    ('30', 'mL/min/{1.73_m2}', '30.0', True),
])
def test_an_egfr_is_read_in_the_thresholds_unit(value, unit, stored, crab):
    from decimal import Decimal
    person = PersonFactory()
    _egfr(person, Decimal(value), unit)

    record = _record(person)
    assert record.egfr_ml_min_173m2 == Decimal(stored)
    assert record.meets_crab is crab


def test_an_egfr_in_an_unreadable_unit_is_unknown():
    person = PersonFactory()
    _egfr(person, 30, 'mL/min/BSA-unknown')

    record = _record(person)
    assert record.egfr_ml_min_173m2 is None
    assert record.meets_crab is None


@pytest.mark.parametrize('operator, number', [('>', 30), ('<', 40)])
def test_an_egfr_stated_as_a_bound_is_not_an_exact_number(operator, number):
    """``>30`` may be above 40 and ``<40`` may be below it: the threshold is
    not settled by the row, so the field stays unknown (#3101 review)."""
    person = PersonFactory()
    _egfr(person, number, 'mL/min/1.73m2',
          operator_concept=ConceptFactory(concept_code=operator))

    record = _record(person)
    assert record.egfr_ml_min_173m2 is None
    assert record.meets_crab is None


def test_an_egfr_edit_re_derives_the_verdict():
    """`egfr_ml_min_173m2` is a member of the verdict's inputs, so a PATCH of
    it must move `meets_crab` in the same request (#3101 review)."""
    from decimal import Decimal
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )
    person = PersonFactory()
    _egfr(person, Decimal('30'), 'mL/min/1.73m2')
    record = _record(person)
    assert record.meets_crab is True

    record.egfr_ml_min_173m2 = Decimal('60.0')
    record.save(update_fields=['egfr_ml_min_173m2'])
    recompute_patient_record_fields(record, changed_fields={'egfr_ml_min_173m2'})
    record.refresh_from_db()

    assert record.meets_crab is None


def test_an_egfr_edit_keeps_a_stated_crab_fact_when_clearance_decides():
    """With a recorded clearance the renal arm ignores eGFR, so an eGFR edit
    must not overwrite the source's own hko:meets-crab-criteria verdict (#3101 review)."""
    from decimal import Decimal
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )
    person = PersonFactory()
    _egfr(person, Decimal('30'), 'mL/min/1.73m2')
    MeasurementFactory(
        person=person, measurement_source_value='2164-2',
        value_as_number=90, unit_source_value='mL/min')
    MeasurementFactory(
        person=person, measurement_source_value='hko:meets-crab-criteria',
        value_as_number=1)
    record = _record(person)
    assert record.meets_crab is True

    record.egfr_ml_min_173m2 = Decimal('60.0')
    record.save(update_fields=['egfr_ml_min_173m2'])
    recompute_patient_record_fields(record, changed_fields={'egfr_ml_min_173m2'})
    record.refresh_from_db()

    assert record.meets_crab is True


def test_a_newest_unreadable_egfr_does_not_resurrect_an_older_one():
    person = PersonFactory()
    _egfr(person, 30, 'mL/min/1.73m2', measurement_date='2020-01-01')
    _egfr(person, 30, 'mL/min/BSA-unknown', measurement_date='2026-10-01')

    assert _record(person).egfr_ml_min_173m2 is None


def test_an_older_unreadable_egfr_does_not_erase_the_newest_one():
    from decimal import Decimal
    person = PersonFactory()
    _egfr(person, 30, 'mL/min/1.73m2', measurement_date='2026-10-01')
    _egfr(person, 30, 'mL/min/BSA-unknown', measurement_date='2020-01-01')

    record = _record(person)
    assert record.egfr_ml_min_173m2 == Decimal('30.0')
    assert record.meets_crab is True


def test_an_egfr_edit_after_a_zero_clearance_re_derives_the_verdict():
    """A 0 clearance is a placeholder the rule falls back from, so it must not
    suppress the eGFR trigger (#3101 review)."""
    from decimal import Decimal
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value='2164-2',
        value_as_number=0, unit_source_value='mL/min')
    _egfr(person, Decimal('60'), 'mL/min/1.73m2')
    record = _record(person)
    assert record.meets_crab is None

    record.egfr_ml_min_173m2 = Decimal('30.0')
    recompute_patient_record_fields(record, changed_fields={'egfr_ml_min_173m2'})
    record.refresh_from_db()

    assert record.meets_crab is True


def test_an_exact_equality_operator_is_still_a_number():
    from decimal import Decimal
    person = PersonFactory()
    _egfr(person, 30, 'mL/min/1.73m2',
          operator_concept=ConceptFactory(concept_code='='))

    record = _record(person)
    assert record.egfr_ml_min_173m2 == Decimal('30.0')
    assert record.meets_crab is True


def test_an_unchanged_egfr_echo_does_not_replace_a_stated_verdict():
    """The shared form sends every value it echoes; an unchanged eGFR beside
    an unrelated edit must not re-derive a stated hko:meets-crab-criteria fact (#3101 review)."""
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )
    person = PersonFactory()
    _egfr(person, 30, 'mL/min/1.73m2')
    MeasurementFactory(
        person=person, measurement_source_value='hko:meets-crab-criteria', value_as_number=1)
    record = _record(person)
    assert record.meets_crab is True

    recompute_patient_record_fields(
        record,
        changed_fields={'egfr_ml_min_173m2', 'weight'},
        crab_trigger_fields=set(),
    )
    record.refresh_from_db()

    assert record.meets_crab is True


def test_the_verdict_uses_the_stored_precision():
    """39.99 is stored as 40.0 (one decimal). Reading the unrounded refresh
    value made the verdict move on the next edit with no new evidence."""
    from decimal import Decimal
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )
    person = PersonFactory()
    _egfr(person, Decimal('39.99'), 'mL/min/1.73m2')

    record = _record(person)
    assert record.egfr_ml_min_173m2 == Decimal('40.0')
    assert record.meets_crab is None
    assert derive_meets_crab(record) is None

    record.serum_creatinine_mg_dl = Decimal('1.0')
    recompute_patient_record_fields(record, changed_fields={'serum_creatinine_mg_dl'})
    record.refresh_from_db()
    assert record.meets_crab is None


def test_a_converted_row_restores_its_bounds_with_the_value():
    """A row write-converted to g/dL keeps its bounds there; the reader must
    restore both to the source unit, not convert the bound twice (#3101)."""
    from decimal import Decimal
    from tests.factories import ConceptFactory, VocabularyFactory

    unit = ConceptFactory(
        concept_code='g/dL', concept_name='gram per deciliter',
        vocabulary=VocabularyFactory(
            vocabulary_id='UCUM', vocabulary_name='UCUM'))
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value='718-7',
        value_as_number=Decimal('11.0'), value_source_value='110',
        unit_source_value='g/L', unit_concept=unit,
        range_low=Decimal('14.0'), range_high=Decimal('18.0'),
    )

    assert refresh_patient_record(person).meets_crab is True


def test_an_egfr_without_the_bsa_term_is_unknown():
    """mL/min is not mL/min/1.73 m2; the two scales differ, so the row states
    no value for a threshold written in the latter (#3101 review)."""
    person = PersonFactory()
    _egfr(person, 30, 'mL/min')

    record = _record(person)
    assert record.egfr_ml_min_173m2 is None
    assert record.meets_crab is None


def test_a_newer_unusable_display_name_egfr_blocks_an_older_coded_one():
    from decimal import Decimal
    person = PersonFactory()
    _egfr(person, Decimal('30'), 'mL/min/1.73m2',
          measurement_date='2020-01-01')
    MeasurementFactory(
        person=person, measurement_source_value='GFR/BSA pred CKD-EPI ArA',
        measurement_date='2026-10-01', value_as_number=Decimal('30'),
        unit_source_value='mL/min/BSA-unknown')

    assert _record(person).egfr_ml_min_173m2 is None


def test_an_unchanged_egfr_named_in_as_of_keeps_a_stated_verdict():
    """A field named in ``as_of`` is projected even when unchanged (a
    confirmed proposal), so it reaches the recompute; the writer's trigger set
    must not re-derive a stated hko:meets-crab-criteria verdict (#3101 review)."""
    from datetime import date
    from decimal import Decimal
    from omop_core.models import PatientRecord
    from patient_portal.api.views import apply_patient_record_patch
    from patient_portal.models import Identity
    person = PersonFactory()
    record = PatientRecord.objects.get_or_create(person=person)[0]
    record.meets_crab = True
    record.egfr_ml_min_173m2 = Decimal('60.0')
    record.save(update_fields=['meets_crab', 'egfr_ml_min_173m2'])
    actor = Identity.objects.create_user(
        email='egfr-echo@example.test', is_staff=True)

    apply_patient_record_patch(
        person, record, {'egfr_ml_min_173m2': 60.0}, actor=actor,
        as_of={'egfr_ml_min_173m2': (date(2026, 10, 1), None)},
    )

    record.refresh_from_db()
    assert record.meets_crab is True
