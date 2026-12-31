"""meets_crab has one rule: a full refresh and an edit agree (#2480, #2482, #2485).

The refresh used to compute its own CRAB fallback from fixed LOINCs, while an
edit to any CRAB input re-derived it with ``derive_meets_crab`` from the
record's canonical fields. The two disagreed: an approved calcium alias set
``serum_calcium_mg_dl`` but not CRAB until some later, unrelated edit; an old
clearance counted forever; eGFR stood in for clearance on one path only.

The rule is IMWG 2014, chosen by the clinical owner over cb-v2's narrower
wording (#3101): hemoglobin < 10 g/dL, calcium > 11 mg/dL, and a renal OR —
CrCl < 40 mL/min, else eGFR < 40 when no clearance is recorded, or creatinine
> 2 mg/dL however normal the filtration is. "Not enough data" is Unknown. IMWG's
relative arms read the winning result's own LLN/ULN; without a usable bound
they stay unknown, never negative.
"""
from datetime import date

import pytest

from omop_core.services.patient_record_service import (
    derive_meets_crab,
    refresh_patient_record,
)
from tests.factories import (
    ConceptFactory, MeasurementFactory, PatientRecordFactory, PersonFactory,
    VocabularyFactory,
)

pytestmark = pytest.mark.django_db

OLD, NEW = date(2020, 1, 1), date(2026, 10, 1)


def _measure(person, code, value, unit='', day=NEW, **extra):
    return MeasurementFactory(
        person=person, measurement_source_value=code, measurement_date=day,
        value_as_number=value, unit_source_value=unit, **extra)


def _coded(person, loinc, display, value, unit='', day=NEW):
    """An EHR row: the LOINC on the concept, a display name as source value."""
    concept = ConceptFactory(concept_code=loinc, concept_name=display)
    return MeasurementFactory(
        person=person, measurement_concept=concept, measurement_source_value=display,
        measurement_date=day, value_as_number=value, unit_source_value=unit)


# Each scenario builds facts for one person; the expected value is the SME rule.
SCENARIOS = {
    'calcium alias 49765-1 above 11': (
        lambda p: _measure(p, '49765-1', 12.0, 'mg/dL'), True),
    'low hemoglobin': (
        lambda p: _measure(p, '718-7', 9.0, 'g/dL'), True),
    'normal SI hemoglobin': (
        lambda p: _measure(p, '718-7', 8.1, 'mmol/L'), None),
    'SI creatinine above 2 mg/dL': (
        lambda p: _measure(p, '2160-0', 221, 'umol/L'), True),
    'old low clearance, newer normal one': (
        lambda p: (_measure(p, '2164-2', 35, 'mL/min', day=OLD),
                   _measure(p, '2164-2', 90, 'mL/min')), None),
    'coded EHR clearance below 40': (
        lambda p: _coded(p, '2164-2', 'Creatinine clearance', 30, 'mL/min'), True),
    'eGFR below 40 is a renal criterion without a clearance': (
        lambda p: _measure(p, '33914-3', 30, 'mL/min/1.73m2'), True),
    'a recorded clearance decides, not eGFR': (
        lambda p: (_measure(p, '2164-2', 80, 'mL/min'),
                   _measure(p, '33914-3', 30, 'mL/min/1.73m2')), None),
    'a normal clearance does not cancel a creatinine above 2': (
        lambda p: (_measure(p, '2164-2', 80, 'mL/min'),
                   _measure(p, '2160-0', 3.0, 'mg/dL')), True),
    'a normal eGFR does not cancel a creatinine above 2': (
        lambda p: (_measure(p, '33914-3', 90, 'mL/min/1.73m2'),
                   _measure(p, '2160-0', 3.0, 'mg/dL')), True),
    'negative clearance is not evidence': (
        lambda p: _measure(p, '2164-2', -5, 'mL/min'), None),
    'zero clearance is a placeholder': (
        lambda p: _measure(p, '2164-2', 0, 'mL/min'), None),
    'zero clearance defers to a normal creatinine, bone not assessed': (
        lambda p: (_measure(p, '718-7', 13.0, 'g/dL'),
                   _measure(p, '17861-6', 9.5, 'mg/dL'),
                   _measure(p, '2164-2', 0, 'mL/min'),
                   _measure(p, '2160-0', 1.0, 'mg/dL')), None),
    'zero clearance defers to eGFR': (
        lambda p: (_measure(p, '2164-2', 0, 'mL/min'),
                   _measure(p, '33914-3', 30, 'mL/min/1.73m2')), True),
    'a normal creatinine alone leaves the renal arm unassessed': (
        lambda p: (_measure(p, '718-7', 13.0, 'g/dL'),
                   _measure(p, '17861-6', 9.5, 'mg/dL'),
                   _measure(p, '2160-0', 1.0, 'mg/dL'),
                   _measure(p, 'hko:number-of-bone-lesions', 0)), None),
    'creatinine exactly 2 is not above the threshold': (
        lambda p: (_measure(p, '718-7', 13.0, 'g/dL'),
                   _measure(p, '17861-6', 9.5, 'mg/dL'),
                   _measure(p, '2160-0', 2.0, 'mg/dL'),
                   _measure(p, 'hko:number-of-bone-lesions', 0)), None),
    'clearance exactly 40 is not renal': (
        lambda p: (_measure(p, '718-7', 13.0, 'g/dL', range_low=14.0),
                   _measure(p, '17861-6', 9.5, 'mg/dL', range_high=9.5),
                   _measure(p, '2164-2', 40, 'mL/min'),
                   _measure(p, 'hko:number-of-bone-lesions', 0)), False),
    'eGFR exactly 40 is not renal': (
        lambda p: (_measure(p, '718-7', 13.0, 'g/dL', range_low=14.0),
                   _measure(p, '17861-6', 9.5, 'mg/dL', range_high=9.5),
                   _measure(p, '33914-3', 40, 'mL/min/1.73m2'),
                   _measure(p, 'hko:number-of-bone-lesions', 0)), False),
    'a clearance stated as an upper bound stays unknown': (
        lambda p: (_measure(p, '718-7', 13.0, 'g/dL', range_low=14.0),
                   _measure(p, '17861-6', 9.5, 'mg/dL', range_high=9.5),
                   _measure(p, '2164-2', 40, 'mL/min',
                            operator_concept=ConceptFactory(concept_code='<')),
                   _measure(p, 'hko:number-of-bone-lesions', 0)), None),
    'a hemoglobin stated as a lower bound stays unknown': (
        lambda p: _measure(p, '718-7', 9.0, 'g/dL',
                           operator_concept=ConceptFactory(concept_code='>')),
        None),
    'a hemoglobin stated as an upper bound stays unknown': (
        lambda p: _measure(p, '718-7', 11.0, 'g/dL',
                           operator_concept=ConceptFactory(concept_code='<')),
        None),
    'a negative work-up without ranges is not met': (
        lambda p: (_measure(p, '718-7', 13.0, 'g/dL'),
                   _measure(p, '17861-6', 9.5, 'mg/dL'),
                   _measure(p, '2164-2', 80, 'mL/min'),
                   _measure(p, 'hko:number-of-bone-lesions', 0)), False),
    'three assessed and negative, bone not assessed': (
        lambda p: (_measure(p, '718-7', 13.0, 'g/dL'),
                   _measure(p, '17861-6', 9.5, 'mg/dL'),
                   _measure(p, '2164-2', 80, 'mL/min')), None),
    'bone lesions present': (
        lambda p: _measure(p, 'hko:number-of-bone-lesions', 1), True),
}


@pytest.mark.parametrize('name', SCENARIOS)
def test_refresh_gives_the_sme_verdict(name):
    build, expected = SCENARIOS[name]
    person = PersonFactory()
    build(person)
    assert refresh_patient_record(person).meets_crab is expected


@pytest.mark.parametrize('name', SCENARIOS)
def test_refresh_and_edit_agree(name):
    """The invariant behind #2480: re-deriving from the stored inputs and the
    results they came from, as any edit to one of them does, never moves the
    verdict a refresh stored."""
    from omop_core.services.patient_record_service import _crab_bounds_from_record
    build, _expected = SCENARIOS[name]
    person = PersonFactory()
    build(person)
    record = refresh_patient_record(person)
    assert record.meets_crab is derive_meets_crab(
        record, _crab_bounds_from_record(record))


def test_a_hemoglobin_more_than_two_below_its_own_lln_is_anemia():
    """IMWG's relative arm: 11.0 is not below the fixed 10 g/dL, but it is
    more than 2 g/dL below the result's own LLN (#3101)."""
    person = PersonFactory()
    _measure(person, '718-7', 11.0, 'g/dL', range_low=14.0)

    assert refresh_patient_record(person).meets_crab is True


def test_a_calcium_more_than_one_above_its_own_uln_is_hypercalcaemia():
    person = PersonFactory()
    _measure(person, '17861-6', 11.0, 'mg/dL', range_high=9.5)

    assert refresh_patient_record(person).meets_crab is True


def test_si_calcium_above_eleven_uses_its_unrounded_conversion():
    """2.745 mmol/L is 11.002 mg/dL: the 11.0 display column is not above 11,
    the converted result is (#2430)."""
    from decimal import Decimal
    from omop_core.services.patient_record_service import (
        _crab_bounds_from_record, recompute_patient_record_fields,
    )
    person = PersonFactory()
    _measure(person, '17861-6', Decimal('2.745'), 'mmol/L')

    record = refresh_patient_record(person)
    record.refresh_from_db()

    assert record.serum_calcium_mg_dl == Decimal('11.0')
    assert record.meets_crab is True

    # The exact conversion is kept as the winning result's bound value, so a
    # later edit reproduces the verdict without reading OMOP history.
    exact = _crab_bounds_from_record(record)['serum_calcium_mg_dl'][0]
    assert Decimal('11.002') < exact < Decimal('11.003')
    record.serum_creatinine_mg_dl = Decimal('1.0')
    recompute_patient_record_fields(
        record, changed_fields={'serum_creatinine_mg_dl'})
    record.refresh_from_db()
    assert record.meets_crab is True


def test_a_si_hemoglobin_below_ten_after_conversion_is_anemia():
    """99.99 g/L is 9.999 g/dL: the 10.0 display column does not erase the
    anemia threshold (#2430)."""
    from decimal import Decimal
    person = PersonFactory()
    _measure(person, '718-7', Decimal('99.99'), 'g/L')

    record = refresh_patient_record(person)
    record.refresh_from_db()

    assert record.hemoglobin_g_dl == Decimal('10.0')
    assert record.meets_crab is True


def test_a_shared_form_echo_keeps_the_exact_hemoglobin_evidence():
    """A full-form echo of the rounded pair beside another edit is not new
    hemoglobin evidence and must not discard the 9.999 g/dL bound (#2430)."""
    from decimal import Decimal
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )
    person = PersonFactory()
    _measure(person, '718-7', Decimal('99.99'), 'g/L')
    record = refresh_patient_record(person)
    record.refresh_from_db()
    assert record.meets_crab is True

    recompute_patient_record_fields(
        record,
        changed_fields={
            'hemoglobin_level', 'hemoglobin_level_units', 'hemoglobin_g_dl',
            'bone_lesions',
        },
        crab_trigger_fields={'bone_lesions'},
    )
    record.refresh_from_db()

    assert record.meets_crab is True


def test_a_shared_form_unit_spelling_echo_keeps_the_exact_evidence():
    """The shared form treats `g/dl` and `g/dL` as the same unit; that echo
    must not count as a CRAB edit and drop the 9.999 g/dL bound (#2430)."""
    from decimal import Decimal
    from omop_core.services.patient_form import apply_patient_form_patch
    person = PersonFactory()
    _measure(person, '718-7', Decimal('99.99'), 'g/L')
    record = refresh_patient_record(person)
    record.refresh_from_db()
    record.hemoglobin_level_units = 'g/l'
    record.save(update_fields=['hemoglobin_level_units'])
    assert record.meets_crab is True

    saved, _result = apply_patient_form_patch(person, {
        'hemoglobin_level': record.hemoglobin_level,
        'hemoglobin_level_units': 'g/L',
    })
    saved.refresh_from_db()

    assert saved.hemoglobin_level_units == 'G/L'
    assert saved.meets_crab is True


def test_a_dated_correction_echo_keeps_the_exact_hemoglobin_evidence():
    """Correcting only the date of an imported result is not new value
    evidence and must not discard the 9.999 g/dL bound (#2430)."""
    from decimal import Decimal
    from omop_core.services.patient_form import apply_patient_form_patch
    person = PersonFactory()
    PatientRecordFactory(person=person)
    ConceptFactory(
        concept_code='718-7', concept_name='Hemoglobin [Mass/volume] in Blood')
    ConceptFactory(
        concept_id=32865, concept_code='PT-SELF-REPORT',
        concept_name='Patient self-report',
        vocabulary=VocabularyFactory(
            vocabulary_id='Type Concept', vocabulary_name='Type Concept'),
    )
    _measure(person, '718-7', Decimal('99.999'), 'g/L', day=OLD)
    record = refresh_patient_record(person)
    record.refresh_from_db()
    assert record.hemoglobin_level == Decimal('99.999')
    assert record.hemoglobin_g_dl == Decimal('10.0')
    assert record.meets_crab is True

    saved, _result = apply_patient_form_patch(person, {
        'hemoglobin_level': {
            'value': record.hemoglobin_level, 'date': NEW.isoformat(),
        },
        'hemoglobin_level_units': record.hemoglobin_level_units,
    })
    saved.refresh_from_db()

    assert saved.hemoglobin_level == Decimal('99.999')
    assert saved.hemoglobin_g_dl == Decimal('10.0')
    assert saved.meets_crab is True
    assert refresh_patient_record(person).meets_crab is True


def test_a_changed_pair_projects_its_unrounded_value_through_refresh():
    """A pair correction from 100 to 99.999 g/L both rounds to 10.0 g/dL, but
    the projected fact must keep 9.9999 so the refresh keeps CRAB positive."""
    from decimal import Decimal
    from omop_core.services.patient_form import apply_patient_form_patch
    person = PersonFactory()
    PatientRecordFactory(person=person)
    ConceptFactory(
        concept_code='718-7', concept_name='Hemoglobin [Mass/volume] in Blood')
    ConceptFactory(
        concept_id=32865, concept_code='PT-SELF-REPORT',
        concept_name='Patient self-report',
        vocabulary=VocabularyFactory(
            vocabulary_id='Type Concept', vocabulary_name='Type Concept'),
    )
    _measure(person, '718-7', Decimal('100'), 'g/L', day=OLD)
    record = refresh_patient_record(person)
    record.refresh_from_db()
    assert record.meets_crab is None

    saved, _result = apply_patient_form_patch(person, {
        'hemoglobin_level': Decimal('99.999'),
        'hemoglobin_level_units': 'g/L',
    })
    saved.refresh_from_db()

    assert saved.hemoglobin_g_dl == Decimal('10.0')
    assert saved.meets_crab is True
    assert refresh_patient_record(person).meets_crab is True


def test_a_real_pair_change_with_the_same_canonical_projects_the_new_value():
    """99.99 → 100.00 g/L both round to 10.0 g/dL: the corrected result must
    not project the old 9.999 g/dL bound (#2430)."""
    from decimal import Decimal
    from omop_core.models import Measurement
    from omop_core.services.patient_form import apply_patient_form_patch
    person = PersonFactory()
    PatientRecordFactory(person=person)
    ConceptFactory(
        concept_code='718-7', concept_name='Hemoglobin [Mass/volume] in Blood')
    ConceptFactory(
        concept_id=32865, concept_code='PT-SELF-REPORT',
        concept_name='Patient self-report',
        vocabulary=VocabularyFactory(
            vocabulary_id='Type Concept', vocabulary_name='Type Concept'),
    )
    _measure(person, '718-7', Decimal('99.99'), 'g/L', day=OLD)
    record = refresh_patient_record(person)
    record.refresh_from_db()
    assert record.meets_crab is True

    saved, _result = apply_patient_form_patch(person, {
        'hemoglobin_level': Decimal('100.00'),
        'hemoglobin_level_units': 'g/L',
    })
    saved.refresh_from_db()

    assert saved.hemoglobin_g_dl == Decimal('10.0')
    assert saved.meets_crab is None
    projected = Measurement.objects.filter(
        person=person, measurement_type_concept_id=32865,
    ).latest('measurement_date')
    assert projected.value_as_number == Decimal('10.0')


def test_a_pair_echo_that_moves_the_canonical_still_rederives_crab():
    """A stale pair 12 g/dL echoed over a canonical of 9 g/dL still writes 12
    to the canonical, so the anemia verdict must follow the value shown (#2430)."""
    from decimal import Decimal
    from omop_core.services.patient_form import apply_patient_form_patch
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, hemoglobin_level=Decimal('12'),
        hemoglobin_level_units='G/DL', hemoglobin_g_dl=Decimal('9.0'),
        meets_crab=True,
    )

    saved, _result = apply_patient_form_patch(person, {
        'hemoglobin_level': '12',
        'hemoglobin_level_units': 'g/dL',
    })
    saved.refresh_from_db()

    assert saved.hemoglobin_g_dl == Decimal('12.0')
    assert saved.meets_crab is None


def test_a_relative_arm_survives_an_edit_to_another_crab_input():
    """The bound is read again by the edit path, so a refresh's relative-arm
    verdict is not lost when another CRAB input is typed (#3101)."""
    from decimal import Decimal
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )
    person = PersonFactory()
    _measure(person, '718-7', 11.0, 'g/dL', range_low=14.0)
    record = refresh_patient_record(person)
    assert record.meets_crab is True

    record.serum_creatinine_mg_dl = Decimal('1.0')
    record.save(update_fields=['serum_creatinine_mg_dl'])
    recompute_patient_record_fields(
        record, changed_fields={'serum_creatinine_mg_dl'})
    record.refresh_from_db()

    assert record.meets_crab is True


def test_a_newer_result_without_a_range_supersedes_an_older_ranged_one():
    person = PersonFactory()
    _measure(person, '718-7', 11.0, 'g/dL', day=OLD, range_low=14.0)
    _measure(person, '718-7', 11.5, 'g/dL', day=NEW)

    assert refresh_patient_record(person).meets_crab is None


def test_a_creatinine_upper_bound_is_not_an_exact_result():
    """`<3 mg/dL` read as 3 beside a normal clearance would establish the renal
    OR on a value the row does not state (#3101 review)."""
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value='2164-2',
        value_as_number=90, unit_source_value='mL/min')
    MeasurementFactory(
        person=person, measurement_source_value='2160-0',
        value_as_number=3.0, unit_source_value='mg/dL',
        operator_concept=ConceptFactory(concept_code='<'))

    record = refresh_patient_record(person)
    assert record.serum_creatinine_mg_dl is None
    assert record.meets_crab is None


def test_a_zero_reference_bound_is_not_a_bound():
    """A 0 is a "not given" placeholder in OMOP loads; as a ULN it would make
    every calcium result hypercalcaemic (#3101 review)."""
    person = PersonFactory()
    _measure(person, '718-7', 13.0, 'g/dL')
    _measure(person, '2164-2', 80, 'mL/min')
    _measure(person, 'hko:number-of-bone-lesions', 0)
    _measure(person, '17861-6', 9.5, 'mg/dL', range_high=0)

    assert refresh_patient_record(person).meets_crab is False


def test_a_zero_calcium_is_a_placeholder_not_a_normal_result():
    person = PersonFactory()
    _measure(person, '17861-6', 0, 'mg/dL')

    assert refresh_patient_record(person).meets_crab is None


def test_a_calcium_lower_bound_is_not_an_exact_result():
    """`>11 mg/dL` read as 11 is not hypercalcaemia by the fixed threshold,
    though the row admits a value that is (#3101 review)."""
    person = PersonFactory()
    _measure(person, '718-7', 13.0, 'g/dL', range_low=14.0)
    _measure(person, '2164-2', 80, 'mL/min')
    _measure(person, 'hko:number-of-bone-lesions', 0)
    _measure(person, '17861-6', 11.0, 'mg/dL',
             operator_concept=ConceptFactory(concept_code='>'))

    record = refresh_patient_record(person)
    assert record.serum_calcium_mg_dl is None
    assert record.meets_crab is None


def test_a_reference_bound_keeps_more_precision_than_the_value_column():
    """11.0 is more than 2 below an LLN of 13.04; the value column's one
    decimal would round the bound to 13.0 and lose the arm (#3101 review)."""
    from decimal import Decimal
    person = PersonFactory()
    _measure(person, '718-7', 11.0, 'g/dL', range_low=Decimal('13.04'))

    assert refresh_patient_record(person).meets_crab is True


def test_a_bound_does_not_describe_a_value_from_another_fact():
    """A curated mapping can replace the number after the lab pass; the bound
    stored with the older result must not be paired with it (#3101)."""
    from decimal import Decimal
    from omop_core.models import PatientRecord
    person = PersonFactory()
    PatientRecord.objects.update_or_create(
        person=person, defaults={'hemoglobin_g_dl': Decimal('12.0')})
    record = PatientRecord.objects.get(person=person)

    assert derive_meets_crab(
        record,
        {'hemoglobin_g_dl': (Decimal('11.0'), Decimal('14.0'), None)},
    ) is None


def test_a_pending_hemoglobin_edit_drops_the_stored_bound():
    """A typed value has no reference range, so the old result's stored bound
    is dropped and cannot decide a later edit (#3101)."""
    from decimal import Decimal
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )
    person = PersonFactory()
    _measure(person, '718-7', 11.0, 'g/dL', range_low=14.0)
    record = refresh_patient_record(person)
    assert record.meets_crab is True
    record.user_edited_fields = ['hemoglobin_g_dl']
    record.hemoglobin_g_dl = Decimal('11.0')
    record.save(update_fields=['user_edited_fields', 'hemoglobin_g_dl'])

    recompute_patient_record_fields(record, changed_fields={'hemoglobin_g_dl'})
    record.refresh_from_db()

    assert 'hemoglobin_g_dl' not in (record.crab_reference_bounds or {})
    assert record.meets_crab is None


def test_the_alias_calcium_sets_the_input_and_the_verdict_together():
    """#2480's case: before, the refresh stored the calcium and left CRAB unset."""
    person = PersonFactory()
    _measure(person, '49765-1', 12.0, 'mg/dL')
    record = refresh_patient_record(person)
    assert float(record.serum_calcium_mg_dl) == 12.0
    assert record.meets_crab is True


def test_a_same_day_unitless_molar_row_does_not_hide_a_readable_hemoglobin():
    """#2482: a unitless 59260-0 row with the higher id, on the same day as a
    readable 8.0 g/dL 718-7 result, no longer hides the anaemia."""
    person = PersonFactory()
    readable = _measure(person, '718-7', 8.0, 'g/dL')
    molar = _measure(person, '59260-0', 8.0, '')
    assert molar.measurement_id > readable.measurement_id
    assert refresh_patient_record(person).meets_crab is True


def test_a_stated_crab_fact_wins_over_the_inputs():
    """An explicit hko:meets-crab-criteria result is the source's own verdict and stands."""
    person = PersonFactory()
    _measure(person, '718-7', 8.0, 'g/dL')
    _measure(person, 'hko:meets-crab-criteria', 0)
    assert refresh_patient_record(person).meets_crab is False


@pytest.mark.parametrize('answer', [
    'Unknown', 'unknown', 'Not assessed', 'Indeterminate', 'Not detected', 'No lesions',
])
def test_an_unrecognised_bone_lesion_answer_is_not_a_lesion(answer):
    """'Unknown' is a curated bone_lesions choice. Read as a lesion, it and any
    other unrecognised text set CRAB with no evidence; they are unknown."""
    from omop_core.models import PatientRecord
    person = PersonFactory()
    PatientRecord.objects.update_or_create(
        person=person, defaults={'bone_lesions': answer, 'user_edited_fields': ['bone_lesions']})

    record = refresh_patient_record(person)

    assert record.bone_lesions == answer
    assert record.meets_crab is None


def test_an_unknown_bone_lesion_answer_leaves_a_negative_work_up_unknown():
    from omop_core.models import PatientRecord
    person = PersonFactory()
    _measure(person, '718-7', 13.0, 'g/dL')
    _measure(person, '17861-6', 9.5, 'mg/dL')
    _measure(person, '2164-2', 80, 'mL/min')
    PatientRecord.objects.update_or_create(
        person=person, defaults={'bone_lesions': 'Unknown', 'user_edited_fields': ['bone_lesions']})

    assert refresh_patient_record(person).meets_crab is None


@pytest.mark.parametrize('answer, expected', [
    ('Yes', True), ('Present', True), ('1', True), ('2', True),
    ('>2', True), ('more than 2', True),
    ('No', None), ('Absent', None),
])
def test_recognised_bone_lesion_answers(answer, expected):
    """A positive answer alone meets CRAB; a negative alone leaves it unknown
    until the other three components are assessed."""
    from omop_core.models import PatientRecord
    person = PersonFactory()
    PatientRecord.objects.update_or_create(
        person=person, defaults={'bone_lesions': answer, 'user_edited_fields': ['bone_lesions']})

    assert refresh_patient_record(person).meets_crab is expected
