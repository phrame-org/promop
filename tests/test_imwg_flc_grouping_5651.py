"""IMWG component grouping and iwCLL semantics (cancerbot-org/cancerbot#5651).

Clinical owner decision (Samar Elkassas, 2026-12-16):
- kappa and lambda FLC form a pair only from the same serum specimen / lab
  event; values from different events are never combined;
- one missing value leaves the FLC component unknown unless the same
  laboratory report itself establishes whether the FLC criterion is met;
- the overall IMWG result keeps the OR rule: yes if any component meets, no
  only when all three applicable components are evaluated and negative, and
  unknown otherwise (a missing component never becomes a false no);
- iwCLL is a user-entered cancerbot answer, not an automatic derivation.
"""
from decimal import Decimal

import pytest

from omop_core.models import FieldConceptMapping, PatientRecord
from omop_core.services.patient_record_service import (
    RECORD_ONLY_ANSWER_FIELDS,
    _compute_derived_fields,
    _get_laboratory_data,
    refresh_patient_record,
)
from omop_core.services.write_descriptor import KIND_DIRECT, build_writable_field_descriptor
from tests.factories import (
    ConceptFactory,
    MeasurementFactory,
    ObservationFactory,
    PatientRecordFactory,
    PersonFactory,
)

pytestmark = pytest.mark.django_db

SERUM_MP = '33358-3'
URINE_MP = '32730-5'
KAPPA = '36916-5'
LAMBDA = '33944-0'
RATIO = '48378-4'


def _measure(
    person,
    code,
    value,
    *,
    date='2024-06-01',
    at=None,
    unit='mg/L',
    visit=None,
    event=None,
    event_field=None,
    operator=None,
):
    from tests.test_mm_lab_loinc_mapping import _loinc

    kwargs = {}
    if operator is not None:
        kwargs['operator_concept'] = ConceptFactory(concept_code=operator)
    return MeasurementFactory(
        person=person,
        measurement_concept=_loinc(code),
        measurement_source_value=f'Lab {code}',
        measurement_date=date,
        measurement_datetime=at,
        value_as_number=Decimal(str(value)),
        unit_source_value=unit,
        visit_occurrence_id=visit,
        measurement_event_id=event,
        meas_event_field_concept_id=event_field,
        **kwargs,
    )


def _refresh(person, **record_values):
    record, _ = PatientRecord.objects.get_or_create(person=person)
    for name, value in record_values.items():
        setattr(record, name, value)
    record.save()
    return refresh_patient_record(person)


def _imwg(person, *, serum=None, urine=None, kappa=None, lambda_flc=None,
          kappa_date='2024-06-01', lambda_date='2024-06-01',
          ratio=None, ratio_date='2024-06-01', **record_values):
    """Persist lab measurements and return (lab_data, refreshed record)."""
    PatientRecord.objects.get_or_create(person=person)
    if serum is not None:
        _measure(person, SERUM_MP, serum, unit='g/dL')
    if urine is not None:
        _measure(person, URINE_MP, urine, unit='mg/24h')
    if kappa is not None:
        _measure(person, KAPPA, kappa, date=kappa_date, unit='mg/L')
    if lambda_flc is not None:
        _measure(person, LAMBDA, lambda_flc, date=lambda_date, unit='mg/L')
    if ratio is not None:
        _measure(person, RATIO, ratio, date=ratio_date, unit=None)
    return _get_laboratory_data(person), _refresh(person, **record_values)


# ---------------------------------------------------------------------------
# The eight decision-table rows
# ---------------------------------------------------------------------------

def test_same_event_flc_pair_is_evaluated_against_existing_criteria():
    person = PersonFactory()
    data, record = _imwg(person, kappa=150, lambda_flc=75)
    assert data['_flc_pair'] == (Decimal('150'), Decimal('75'))
    assert data['_flc_component'] is True
    assert record.measurable_disease_imwg is True

    negative_person = PersonFactory()
    data, record = _imwg(
        negative_person, serum=0.1, urine=50, kappa=10, lambda_flc=10)
    assert data['_flc_component'] is False
    assert record.measurable_disease_imwg is False


def test_flc_values_from_different_events_leave_flc_unknown():
    person = PersonFactory()
    data, record = _imwg(
        person, serum=0.1, urine=50,
        kappa=150, lambda_flc=75,
        kappa_date='2023-01-01', lambda_date='2024-06-01')
    assert data['_flc_pair'] is None
    assert data['_flc_component'] is None
    assert record.measurable_disease_imwg is None


def test_one_missing_flc_value_with_insufficient_information_is_unknown():
    person = PersonFactory()
    data, record = _imwg(person, serum=0.1, urine=50, kappa=150)
    assert data['_flc_pair'] is None
    assert data['_flc_component'] is None
    assert record.measurable_disease_imwg is None


@pytest.mark.parametrize('serum,urine', [(0.6, None), (0.1, 250)])
def test_positive_serum_or_urine_component_with_unknown_flc_is_yes(serum, urine):
    person = PersonFactory()
    # The two FLC chains are on different dates, so FLC is unknown.
    _, record = _imwg(
        person, serum=serum, urine=urine,
        kappa=150, lambda_flc=75,
        kappa_date='2023-01-01', lambda_date='2024-06-01')
    assert record.measurable_disease_imwg is True


@pytest.mark.parametrize('serum,urine', [(0.1, 50), (None, None)])
def test_positive_flc_component_with_negative_or_unknown_serum_urine_is_yes(serum, urine):
    person = PersonFactory()
    _, record = _imwg(person, serum=serum, urine=urine, kappa=150, lambda_flc=75)
    assert record.measurable_disease_imwg is True


def test_all_three_components_negative_is_no():
    person = PersonFactory()
    _, record = _imwg(
        person, serum=0.1, urine=50, kappa=10, lambda_flc=10)
    assert record.measurable_disease_imwg is False


def test_available_components_negative_but_one_unknown_is_unknown_not_no():
    person = PersonFactory()
    # Serum and urine are negative; the only FLC value is unpaired.
    _, record = _imwg(
        person, serum=0.1, urine=50,
        kappa=150, lambda_flc=75,
        kappa_date='2023-01-01', lambda_date='2024-06-01')
    assert record.measurable_disease_imwg is None

    # Serum and FLC are negative; urine is missing.
    person = PersonFactory()
    _, record = _imwg(person, serum=0.1, kappa=10, lambda_flc=10)
    assert record.measurable_disease_imwg is None


def test_no_component_can_be_evaluated_is_unknown():
    person = PersonFactory()
    _, record = _imwg(person)
    assert record.measurable_disease_imwg is None


# ---------------------------------------------------------------------------
# Extra cases: dates, missing values, partial same-report confirmation
# ---------------------------------------------------------------------------

def test_same_day_collection_time_and_event_identity_group_the_pair():
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)
    _measure(person, KAPPA, 150, at='2024-06-01T08:00:00+00:00')
    _measure(person, LAMBDA, 75, at='2024-06-01T08:00:00+00:00')
    _measure(person, KAPPA, 10, at='2024-06-01T20:00:00+00:00')
    _measure(person, LAMBDA, 10, at='2024-06-01T20:00:00+00:00')
    data = _get_laboratory_data(person)
    # The evening draw is newer and is normal; it must win over the morning one.
    assert data['_flc_pair'] == (Decimal('10'), Decimal('10'))
    assert data['_flc_component'] is False

    event_field = ConceptFactory().concept_id
    other = PersonFactory()
    PatientRecord.objects.get_or_create(person=other)
    _measure(other, KAPPA, 150, event=11, event_field=event_field)
    _measure(other, LAMBDA, 75, event=12, event_field=event_field)
    assert _get_laboratory_data(other)['_flc_component'] is None

    same_event = PersonFactory()
    PatientRecord.objects.get_or_create(person=same_event)
    _measure(same_event, KAPPA, 150, event=11, event_field=event_field)
    _measure(same_event, LAMBDA, 75, event=11, event_field=event_field)
    data = _get_laboratory_data(same_event)
    assert data['_flc_pair'] == (Decimal('150'), Decimal('75'))
    assert data['_flc_component'] is True


def test_partial_report_with_normal_ratio_settles_flc_as_not_met():
    person = PersonFactory()
    data, record = _imwg(
        person, serum=0.1, urine=50, kappa=150, ratio=1.0)
    assert data['_flc_pair'] is None
    assert data['_flc_component'] is False
    assert record.measurable_disease_imwg is False


def test_partial_report_with_abnormal_ratio_and_involved_chain_meets_criterion():
    person = PersonFactory()
    data, record = _imwg(
        person, serum=0.1, urine=50, kappa=150, ratio=2.0)
    assert data['_flc_pair'] is None
    assert data['_flc_component'] is True
    assert record.measurable_disease_imwg is True

    lam_person = PersonFactory()
    data, record = _imwg(
        lam_person, serum=0.1, urine=50, lambda_flc=150, ratio=0.1)
    assert data['_flc_component'] is True
    assert record.measurable_disease_imwg is True


def test_partial_report_with_abnormal_ratio_and_low_involved_chain_is_not_met():
    person = PersonFactory()
    data, record = _imwg(
        person, serum=0.1, urine=50, kappa=50, ratio=2.0)
    assert data['_flc_component'] is False
    assert record.measurable_disease_imwg is False

    lam_person = PersonFactory()
    data, record = _imwg(
        lam_person, serum=0.1, urine=50, lambda_flc=50, ratio=0.1)
    assert data['_flc_component'] is False
    assert record.measurable_disease_imwg is False


@pytest.mark.parametrize('kappa,lambda_flc,ratio', [
    (None, None, 2.0),
    (None, 50, 2.0),
    (10, None, 0.1),
    (None, 10, 2.0),
])
def test_partial_report_without_enough_same_report_evidence_stays_unknown(
        kappa, lambda_flc, ratio):
    person = PersonFactory()
    data, record = _imwg(
        person, serum=0.1, urine=50,
        kappa=kappa, lambda_flc=lambda_flc, ratio=ratio)
    assert data['_flc_component'] is None
    assert record.measurable_disease_imwg is None


def test_bounded_partial_results_do_not_establish_a_definitive_verdict():
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)
    _measure(person, SERUM_MP, 0.1, unit='g/dL')
    _measure(person, URINE_MP, 50, unit='mg/24h')
    _measure(person, KAPPA, 150, unit='mg/L')
    # A reported ratio <1.0 is a bound, not an exact normal ratio.
    _measure(person, RATIO, 1.0, unit=None, operator='<')
    assert refresh_patient_record(person).measurable_disease_imwg is None

    # Similarly, kappa <100 with an abnormal ratio cannot prove >=100 mg/L.
    other = PersonFactory()
    PatientRecord.objects.get_or_create(person=other)
    _measure(other, SERUM_MP, 0.1, unit='g/dL')
    _measure(other, URINE_MP, 50, unit='mg/24h')
    _measure(other, KAPPA, 100, unit='mg/L', operator='<')
    _measure(other, RATIO, 2.0, unit=None)
    assert refresh_patient_record(other).measurable_disease_imwg is None


def test_same_report_verdict_survives_an_unrelated_direct_edit():
    from omop_core.services.patient_form import apply_patient_form_patch
    person = PersonFactory()
    _measure(person, KAPPA, 150)
    _measure(person, RATIO, 2.0, unit=None)
    refresh_patient_record(person)
    # A later shared-form edit loads a fresh record without the transient pair.
    _saved, result = apply_patient_form_patch(person, {'weight': 80})
    assert result.applied == ['weight']
    assert PatientRecord.objects.get(person=person).measurable_disease_imwg is True


def test_direct_iwmg_edit_scan_uses_same_event_evidence_not_cross_event_columns():
    from omop_core.services.patient_record_service import (
        IMWG_INPUT_FIELDS, _FLC_COMPONENT_UNSET,
        imwg_flc_component_for_edit, recompute_patient_record_fields,
    )
    person = PersonFactory()
    _measure(person, KAPPA, 150, date='2023-01-01')
    _measure(person, LAMBDA, 75, date='2024-06-01')
    assert refresh_patient_record(person).measurable_disease_imwg is None
    loaded = PatientRecord.objects.get(person=person)
    component = imwg_flc_component_for_edit(
        person, trigger_fields={'monoclonal_protein_serum'})
    assert component is None
    recompute_patient_record_fields(
        loaded, changed_fields={'monoclonal_protein_serum'},
        imwg_flc_component=component,
        imwg_trigger_fields=IMWG_INPUT_FIELDS & {'monoclonal_protein_serum'},
    )
    assert loaded.measurable_disease_imwg is None

    same_event = PersonFactory()
    _measure(same_event, KAPPA, 150)
    _measure(same_event, LAMBDA, 75)
    assert imwg_flc_component_for_edit(
        same_event, trigger_fields={'kappa_lambda_ratio'}) is True
    assert imwg_flc_component_for_edit(
        same_event, trigger_fields={'weight'}) is _FLC_COMPONENT_UNSET


def test_conclusive_same_report_evidence_survives_a_bounded_other_chain():
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)
    _measure(person, SERUM_MP, 0.1, unit='g/dL')
    _measure(person, URINE_MP, 50, unit='mg/24h')
    _measure(person, KAPPA, 150)
    _measure(person, RATIO, 2.1, unit=None)
    _measure(person, LAMBDA, 75, operator='<')
    assert refresh_patient_record(person).measurable_disease_imwg is True


def test_inconclusive_newer_two_chain_report_does_not_revive_an_older_positive():
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)
    _measure(person, SERUM_MP, 0.1, unit='g/dL')
    _measure(person, URINE_MP, 50, unit='mg/24h')
    _measure(person, KAPPA, 150, date='2023-01-01')
    _measure(person, LAMBDA, 75, date='2023-01-01')
    _measure(person, KAPPA, 40, date='2024-06-01', operator='<')
    _measure(person, LAMBDA, 30, date='2024-06-01')
    assert refresh_patient_record(person).measurable_disease_imwg is None


def test_bounded_reported_ratio_keeps_the_same_draw_pair_for_display():
    from omop_core.services.patient_record_service import _get_laboratory_data
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)
    _measure(person, KAPPA, 120, date='2024-06-01')
    _measure(person, LAMBDA, 1, date='2024-06-01')
    _measure(person, RATIO, 99, date='2024-06-01', unit=None, operator='<')
    # A later draw with only kappa must not replace the newest complete pair.
    _measure(person, KAPPA, 20, date='2025-01-01')
    data = _get_laboratory_data(person)
    assert data['_flc_pair'] == (Decimal('120'), Decimal('1'))


def test_bounded_reported_ratio_cannot_make_slim_positive():
    from omop_core.services.patient_record_service import _get_mm_specific_data
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)
    _measure(person, KAPPA, 120)
    _measure(person, LAMBDA, 1)
    _measure(person, RATIO, 99, unit=None, operator='<')
    assert _get_mm_specific_data(person)['meets_slim'] is None


def test_unknown_does_not_become_no_even_when_other_components_are_negative():
    for flc in (
        dict(kappa=150),                 # other chain missing
        dict(kappa=150, lambda_flc=75, kappa_date='2023-01-01'),
    ):
        person = PersonFactory()
        _, record = _imwg(person, serum=0.1, urine=50, **flc)
        assert record.measurable_disease_imwg is None
        assert record.measurable_disease_imwg is not False


# ---------------------------------------------------------------------------
# iwCLL is a user-entered answer, not a calculation
# ---------------------------------------------------------------------------

def test_iwcll_is_not_calculated_from_cll_inputs():
    record = PatientRecordFactory.build(
        alc_thousand_per_ul=Decimal('8.0'),
        largest_lymph_node_size=3.0,
        splenomegaly=True,
        hepatomegaly=True,
        measurable_disease_iwcll=None,
    )
    _compute_derived_fields(record)
    assert record.measurable_disease_iwcll is None


@pytest.mark.parametrize('stored', [True, False, None])
def test_refresh_preserves_the_user_entered_iwcll_answer(stored):
    person = PersonFactory()
    PatientRecord.objects.create(
        person=person, alc_thousand_per_ul=Decimal('8.0'),
        largest_lymph_node_size=3.0, splenomegaly=True,
        measurable_disease_iwcll=stored,
    )
    record = refresh_patient_record(person)
    assert record.measurable_disease_iwcll is stored


def test_shared_form_answer_survives_refresh():
    from omop_core.services.patient_form import apply_patient_form_patch
    person = PersonFactory()
    PatientRecord.objects.create(person=person)
    for value in (False, True, None):
        saved, result = apply_patient_form_patch(
            person, {'measurable_disease_iwcll': value})
        assert result.applied == ['measurable_disease_iwcll']
        assert saved.measurable_disease_iwcll is value
        assert refresh_patient_record(person).measurable_disease_iwcll is value


def test_iwcll_is_a_direct_tri_state_answer_not_a_computed_field():
    entry = build_writable_field_descriptor()['measurable_disease_iwcll']
    assert entry['kind'] == KIND_DIRECT
    assert entry['writable'] is True
    assert entry['target'] == 'patient_record'
    assert entry['value_kind'] == 'boolean'
    assert entry['tri_state'] is True
    assert 'projection' not in entry
    assert 'measurable_disease_iwcll' in RECORD_ONLY_ANSWER_FIELDS


def test_approved_mapping_cannot_calculate_or_recreate_iwcll():
    person = PersonFactory()
    PatientRecord.objects.create(person=person, measurable_disease_iwcll=None)
    concept = ConceptFactory()
    FieldConceptMapping.objects.create(
        field_name='measurable_disease_iwcll',
        concept=concept,
        vocabulary_id='SNOMED',
        concept_code='TEST-IWCLL',
        source_value='TEST-IWCLL',
        omop_table='observation',
        status='approved',
    )
    ObservationFactory(
        person=person,
        observation_concept=concept,
        observation_source_value='TEST-IWCLL',
        value_as_number=1,
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.measurable_disease_iwcll is None
