"""Ionized and albumin-corrected calcium derivation (#6282)."""
from datetime import date
from decimal import Decimal

import pytest

from omop_core.models import Measurement
from omop_core.services.patient_record_service import refresh_patient_record
from tests.factories import ConceptFactory, MeasurementFactory, PersonFactory

pytestmark = pytest.mark.django_db

DAY1 = date(2026, 1, 1)
DAY2 = date(2026, 1, 2)


def _measure(person, code, value, unit, day=DAY1):
    return MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_code=code),
        measurement_source_value=code,
        measurement_date=day,
        value_as_number=value,
        unit_source_value=unit,
    )


def test_ionized_calcium_converts_a_coded_mmol_result():
    person = PersonFactory()
    _measure(person, '17863-2', 1.25, 'mmol/L')

    record = refresh_patient_record(person)

    assert record.ionized_calcium_mg_dl == Decimal('5.0')


def test_ionized_calcium_legacy_pair_keeps_reported_unit_and_canonical():
    person = PersonFactory()
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_name='ionized calcium'),
        measurement_date=DAY1,
        value_as_number=1.25,
        unit_source_value='mmol/L',
    )

    record = refresh_patient_record(person)

    assert record.ionized_calcium_level == Decimal('1.25')
    assert record.ionized_calcium_level_units == 'MMOL/L'
    assert record.ionized_calcium_mg_dl == Decimal('5.0')


def test_reported_corrected_calcium_wins_over_calculation():
    person = PersonFactory()
    _measure(person, '17861-6', 8.0, 'mg/dL', DAY1)
    _measure(person, '1751-7', 3.0, 'g/dL', DAY1)
    _measure(person, '46099-8', 13.5, 'mg/dL', DAY2)

    record = refresh_patient_record(person)

    assert record.albumin_corrected_serum_calcium_mg_dl == Decimal('13.5')
    assert record.serum_calcium_mg_dl == Decimal('8.0')


def test_corrected_calcium_is_calculated_from_same_collection_day():
    person = PersonFactory()
    _measure(person, '17861-6', 9.0, 'mg/dL', DAY1)
    _measure(person, '1751-7', 3.0, 'g/dL', DAY1)

    record = refresh_patient_record(person)

    # 9.0 + 0.8 * (4 - 3.0) = 9.8
    assert record.albumin_corrected_serum_calcium_mg_dl == Decimal('9.8')
    # The calculated value is not falsely recorded as a reported lab pair.
    assert record.albumin_corrected_serum_calcium_level is None
    assert record.albumin_corrected_serum_calcium_level_units is None


def test_corrected_calcium_uses_albumin_in_g_per_litre():
    person = PersonFactory()
    _measure(person, '17861-6', 9.0, 'mg/dL', DAY1)
    _measure(person, '1751-7', 30, 'g/L', DAY1)

    record = refresh_patient_record(person)

    assert record.albumin_g_dl == Decimal('3.0')
    assert record.albumin_corrected_serum_calcium_mg_dl == Decimal('9.8')


def test_missing_albumin_leaves_corrected_calcium_unknown_without_total_fallback():
    person = PersonFactory()
    _measure(person, '17861-6', 9.0, 'mg/dL', DAY1)

    record = refresh_patient_record(person)

    assert record.serum_calcium_mg_dl == Decimal('9.0')
    assert record.albumin_corrected_serum_calcium_mg_dl is None


def test_missing_total_leaves_corrected_calcium_unknown():
    person = PersonFactory()
    _measure(person, '1751-7', 3.0, 'g/dL', DAY1)

    record = refresh_patient_record(person)

    assert record.albumin_corrected_serum_calcium_mg_dl is None


def test_corrected_calcium_requires_the_same_collection_day():
    person = PersonFactory()
    _measure(person, '17861-6', 9.0, 'mg/dL', DAY1)
    _measure(person, '1751-7', 3.0, 'g/dL', DAY2)

    record = refresh_patient_record(person)

    assert record.serum_calcium_mg_dl == Decimal('9.0')
    assert record.albumin_g_dl == Decimal('3.0')
    assert record.albumin_corrected_serum_calcium_mg_dl is None


def test_a_newer_unpaired_total_does_not_pair_with_an_older_albumin():
    person = PersonFactory()
    _measure(person, '17861-6', 9.0, 'mg/dL', DAY1)
    _measure(person, '1751-7', 3.0, 'g/dL', DAY1)
    _measure(person, '17861-6', 10.0, 'mg/dL', DAY2)

    record = refresh_patient_record(person)

    assert record.serum_calcium_mg_dl == Decimal('10.0')
    assert record.albumin_g_dl == Decimal('3.0')
    assert record.albumin_corrected_serum_calcium_mg_dl is None


def test_record_clear_removes_derived_calcium_fields():
    person = PersonFactory()
    _measure(person, '17863-2', 5.0, 'mg/dL', DAY1)
    _measure(person, '46099-8', 10.0, 'mg/dL', DAY1)
    refresh_patient_record(person)

    Measurement.objects.filter(person=person).delete()
    record = refresh_patient_record(person)

    assert record.ionized_calcium_mg_dl is None
    assert record.albumin_corrected_serum_calcium_mg_dl is None


def test_direct_edit_recomputes_corrected_from_same_day_pair_edit():
    from omop_core.models import PatientRecord
    from omop_core.services.patient_record_service import recompute_patient_record_fields
    from tests.factories import PatientRecordFactory

    record = PatientRecordFactory(
        serum_calcium_level=9,
        serum_calcium_level_units='MG/DL',
        albumin_level=3,
        albumin_level_units='G/DL',
        user_edited_fields=[
            'serum_calcium_level', 'serum_calcium_level_units',
            'albumin_level', 'albumin_level_units',
        ],
        pending_source_pair_dates={
            'serum_calcium_level': DAY1.isoformat(),
            'albumin_level': DAY1.isoformat(),
        },
    )
    recompute_patient_record_fields(
        record,
        changed_fields={'serum_calcium_level', 'albumin_level'},
    )
    record.refresh_from_db()
    assert record.albumin_corrected_serum_calcium_mg_dl == Decimal('9.8')
    assert record.albumin_corrected_serum_calcium_level is None


def test_direct_edit_does_not_pair_results_from_different_days():
    from omop_core.services.patient_record_service import recompute_patient_record_fields
    from tests.factories import PatientRecordFactory

    record = PatientRecordFactory(
        serum_calcium_level=9,
        serum_calcium_level_units='MG/DL',
        albumin_level=3,
        albumin_level_units='G/DL',
        user_edited_fields=[
            'serum_calcium_level', 'serum_calcium_level_units',
            'albumin_level', 'albumin_level_units',
        ],
        pending_source_pair_dates={
            'serum_calcium_level': DAY1.isoformat(),
            'albumin_level': DAY2.isoformat(),
        },
    )
    recompute_patient_record_fields(
        record,
        changed_fields={'serum_calcium_level', 'albumin_level'},
    )
    record.refresh_from_db()
    assert record.albumin_corrected_serum_calcium_mg_dl is None


def test_unrelated_edit_does_not_fabricate_corrected_from_unpaired_imports():
    from omop_core.services.patient_record_service import recompute_patient_record_fields
    from tests.factories import PatientRecordFactory

    record = PatientRecordFactory(
        serum_calcium_mg_dl=Decimal('9.0'),
        albumin_g_dl=Decimal('3.0'),
        albumin_corrected_serum_calcium_mg_dl=None,
    )
    recompute_patient_record_fields(record, changed_fields={'disease'})
    record.refresh_from_db()
    assert record.albumin_corrected_serum_calcium_mg_dl is None


def test_explicit_canonical_corrected_write_is_preserved_and_recorded_as_reported():
    from omop_core.services.patient_record_service import recompute_patient_record_fields
    from tests.factories import PatientRecordFactory

    record = PatientRecordFactory(
        serum_calcium_mg_dl=Decimal('9.0'),
        albumin_g_dl=Decimal('3.0'),
        albumin_corrected_serum_calcium_mg_dl=Decimal('12.0'),
    )
    recompute_patient_record_fields(
        record,
        changed_fields={'albumin_corrected_serum_calcium_mg_dl'},
    )
    record.refresh_from_db()
    assert record.albumin_corrected_serum_calcium_mg_dl == Decimal('12.0')
    assert record.albumin_corrected_serum_calcium_level == Decimal('12.00')
    assert record.albumin_corrected_serum_calcium_level_units == 'MG/DL'


def test_refresh_reconciles_a_pending_albumin_clear_against_the_formula():
    from omop_core.models import PatientRecord
    from omop_core.services.patient_record_service import recompute_patient_record_fields
    from tests.factories import PatientRecordFactory

    person = PersonFactory()
    _measure(person, '17861-6', 9.0, 'mg/dL', DAY1)
    _measure(person, '1751-7', 3.0, 'g/dL', DAY1)
    record = refresh_patient_record(person)
    assert record.albumin_corrected_serum_calcium_mg_dl == Decimal('9.8')

    PatientRecord.objects.filter(pk=record.pk).update(
        user_edited_fields=['albumin_level', 'albumin_level_units'],
        pending_source_pair_dates={'albumin_level': DAY2.isoformat()},
        albumin_level=None,
        albumin_level_units=None,
    )
    record = refresh_patient_record(person)
    assert record.albumin_level is None
    assert record.albumin_g_dl is None
    assert record.albumin_corrected_serum_calcium_mg_dl is None


def test_bounded_albumin_is_not_a_correction_input():
    person = PersonFactory()
    _measure(person, '17861-6', 9.0, 'mg/dL', DAY1)
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_code='1751-7'),
        measurement_source_value='1751-7',
        measurement_date=DAY1,
        value_as_number=2.0,
        unit_source_value='g/dL',
        operator_concept=ConceptFactory(concept_code='<'),
    )
    record = refresh_patient_record(person)
    assert record.albumin_g_dl is None
    assert record.albumin_corrected_serum_calcium_mg_dl is None


def test_refresh_preserves_a_pending_canonical_corrected_edit():
    from omop_core.models import PatientRecord
    person = PersonFactory()
    _measure(person, '17861-6', 9.0, 'mg/dL', DAY1)
    _measure(person, '1751-7', 3.0, 'g/dL', DAY1)
    record = refresh_patient_record(person)
    assert record.albumin_corrected_serum_calcium_mg_dl == Decimal('9.8')
    PatientRecord.objects.filter(pk=record.pk).update(
        user_edited_fields=['albumin_corrected_serum_calcium_mg_dl'],
        albumin_corrected_serum_calcium_mg_dl=Decimal('12.0'),
    )
    record = refresh_patient_record(person)
    assert record.albumin_corrected_serum_calcium_mg_dl == Decimal('12.0')
    assert 'albumin_corrected_serum_calcium_mg_dl' in (
        record.user_edited_fields or [])


def test_refresh_pairs_a_pending_albumin_with_an_imported_total_from_the_same_day():
    from omop_core.models import PatientRecord
    person = PersonFactory()
    _measure(person, '17861-6', 9.0, 'mg/dL', DAY1)
    record = refresh_patient_record(person)
    PatientRecord.objects.filter(pk=record.pk).update(
        user_edited_fields=['albumin_level', 'albumin_level_units'],
        pending_source_pair_dates={'albumin_level': DAY1.isoformat()},
        albumin_level=3,
        albumin_level_units='G/DL',
        albumin_g_dl=None,
    )
    record = refresh_patient_record(person)
    assert record.albumin_g_dl == Decimal('3.0')
    assert record.albumin_corrected_serum_calcium_mg_dl == Decimal('9.8')


def test_unitless_molar_loinc_aliases_default_to_mmol_per_litre():
    person = PersonFactory()
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_code='1995-0'),
        measurement_source_value='1995-0',
        measurement_date=DAY1,
        value_as_number=1.25,
    )
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_code='46099-8'),
        measurement_source_value='29265-6',
        measurement_date=DAY1,
        value_as_number=2.5,
    )
    record = refresh_patient_record(person)
    assert record.ionized_calcium_mg_dl == Decimal('5.0')
    assert record.albumin_corrected_serum_calcium_mg_dl == Decimal('10.0')


def test_a_full_record_echo_does_not_pair_calcium_results_from_days_apart():
    from omop_core.services.patient_form import apply_patient_form_patch
    person = PersonFactory()
    _measure(person, '17861-6', 9.0, 'mg/dL', DAY1)
    _measure(person, '1751-7', 3.0, 'g/dL', DAY2)
    record = refresh_patient_record(person)
    assert record.albumin_corrected_serum_calcium_mg_dl is None

    saved, _result = apply_patient_form_patch(person, {
        'weight': '71',
        'serum_calcium_level': '9.00',
        'serum_calcium_level_units': 'MG/DL',
        'albumin_level': '3.00',
        'albumin_level_units': 'G/DL',
    })
    saved.refresh_from_db()
    assert saved.albumin_corrected_serum_calcium_mg_dl is None


def test_reported_corrected_unusable_is_not_replaced_by_a_formula():
    from omop_core.models import PatientRecord
    person = PersonFactory()
    _measure(person, '17861-6', 9.0, 'mg/dL', DAY1)
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(concept_code='46099-8'),
        measurement_source_value='46099-8',
        measurement_date=DAY2,
        value_as_number=10.0,
        unit_source_value='mg/dL',
        operator_concept=ConceptFactory(concept_code='<'),
    )
    record = refresh_patient_record(person)
    assert record.albumin_corrected_serum_calcium_mg_dl is None
    PatientRecord.objects.filter(pk=record.pk).update(
        user_edited_fields=['albumin_level', 'albumin_level_units'],
        pending_source_pair_dates={'albumin_level': DAY1.isoformat()},
        albumin_level=3,
        albumin_level_units='G/DL',
        albumin_g_dl=None,
    )
    record = refresh_patient_record(person)
    assert record.albumin_g_dl == Decimal('3.0')
    assert record.albumin_corrected_serum_calcium_mg_dl is None


def test_a_canonical_import_does_not_reuse_an_old_pending_pair_date():
    from omop_core.services.patient_record_service import recompute_patient_record_fields
    from tests.factories import PatientRecordFactory
    record = PatientRecordFactory(
        serum_calcium_level=9,
        serum_calcium_level_units='MG/DL',
        albumin_level=3,
        albumin_level_units='G/DL',
        serum_calcium_mg_dl=9,
        user_edited_fields=[
            'serum_calcium_level', 'serum_calcium_level_units',
            'albumin_level', 'albumin_level_units', 'serum_calcium_mg_dl',
        ],
        pending_source_pair_dates={
            'serum_calcium_level': DAY1.isoformat(),
            'albumin_level': DAY1.isoformat(),
        },
    )
    record.serum_calcium_mg_dl = Decimal('10.0')
    recompute_patient_record_fields(
        record, changed_fields={'serum_calcium_mg_dl'})
    record.refresh_from_db()
    assert record.serum_calcium_mg_dl == Decimal('10.0')
    assert record.albumin_corrected_serum_calcium_mg_dl is None


def test_same_save_undated_correction_survives_an_unrelated_form_save():
    from omop_core.services.patient_form import apply_patient_form_patch
    person = PersonFactory()
    record = refresh_patient_record(person)
    saved, _ = apply_patient_form_patch(person, {
        'serum_calcium_level': '9',
        'serum_calcium_level_units': 'MG/DL',
        'albumin_level': '3',
        'albumin_level_units': 'G/DL',
    })
    saved.refresh_from_db()
    assert saved.albumin_corrected_serum_calcium_mg_dl == Decimal('9.8')
    saved, _ = apply_patient_form_patch(person, {'weight': '70'})
    saved.refresh_from_db()
    assert saved.albumin_corrected_serum_calcium_mg_dl == Decimal('9.8')


def test_echoed_empty_reported_corrected_pair_does_not_erase_imported_correction():
    from omop_core.services.patient_form import apply_patient_form_patch
    person = PersonFactory()
    _measure(person, '17861-6', 9.0, 'mg/dL', DAY1)
    _measure(person, '1751-7', 3.0, 'g/dL', DAY1)
    record = refresh_patient_record(person)
    assert record.albumin_corrected_serum_calcium_mg_dl == Decimal('9.8')
    saved, _ = apply_patient_form_patch(person, {
        'serum_calcium_level': '9.00',
        'serum_calcium_level_units': 'MG/DL',
        'albumin_level': '3.00',
        'albumin_level_units': 'G/DL',
        'albumin_corrected_serum_calcium_level': None,
        'albumin_corrected_serum_calcium_level_units': 'MG/DL',
    })
    saved.refresh_from_db()
    assert saved.albumin_corrected_serum_calcium_mg_dl == Decimal('9.8')
