"""Entered-in-error rows must not reach the derived read model.

PHR-S FM keeps an erroneous row rather than deleting it, so the only thing that
stops it counting is the flag. The API read layer honoured it; derivation did not
— 15 of its 21 Measurement/Observation queries omitted the filter — so a result a
clinician had marked as entered in error still drove PatientRecord, which is what
trial matching and eligibility screening read.

Found by running the app: correcting a lab left the corrected value in place.
"""
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from omop_core.models import Measurement, PatientRecord, ProcedureOccurrence
from omop_core.services.patient_record_service import (
    _build_snapshot, refresh_patient_record,
)
from tests.factories import (
    ConceptFactory, ConditionOccurrenceFactory, MeasurementFactory,
    OrganizationFactory, PatientRecordFactory, PersonFactory,
)

pytestmark = pytest.mark.django_db

SERVICE = Path(__file__).resolve().parents[1] / 'omop_core/services/patient_record_service.py'


def _hgb(person, value, date, erroneous=False):
    return MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(
            concept_code='718-7', concept_name='Hemoglobin [Mass/volume] in Blood',
        ),
        measurement_source_value='718-7',
        measurement_date=date,
        value_as_number=value,
        is_erroneous=erroneous,
    )


@pytest.fixture
def patient():
    person = PersonFactory()
    PatientRecordFactory(person=person, organization=OrganizationFactory())
    return person


class TestLabProjection:
    def test_an_erroneous_result_does_not_project(self, patient):
        _hgb(patient, 13.4, '2026-08-21', erroneous=True)
        _hgb(patient, 11.8, '2026-08-21')

        refresh_patient_record(patient)

        assert PatientRecord.objects.get(person=patient).hemoglobin_g_dl == Decimal('11.8')

    def test_a_newer_erroneous_result_does_not_win(self, patient):
        """The failure seen in the app: the corrected value stayed visible."""
        _hgb(patient, 11.8, '2026-08-21')
        _hgb(patient, 12.5, '2026-08-22', erroneous=True)

        refresh_patient_record(patient)

        assert PatientRecord.objects.get(person=patient).hemoglobin_g_dl == Decimal('11.8')

    def test_all_results_erroneous_clears_the_field(self, patient):
        """No usable fact means no value — never a stale one left behind."""
        _hgb(patient, 13.4, '2026-08-21', erroneous=True)

        refresh_patient_record(patient)

        assert PatientRecord.objects.get(person=patient).hemoglobin_g_dl is None

    def test_flagging_the_latest_falls_back_to_the_previous(self, patient):
        _hgb(patient, 11.8, '2026-08-21')
        latest = _hgb(patient, 12.5, '2026-08-22')
        refresh_patient_record(patient)
        assert PatientRecord.objects.get(person=patient).hemoglobin_g_dl == Decimal('12.5')

        latest.is_erroneous = True
        latest.save(update_fields=['is_erroneous'])
        refresh_patient_record(patient)

        assert PatientRecord.objects.get(person=patient).hemoglobin_g_dl == Decimal('11.8')

    def test_the_row_is_retained_not_deleted(self, patient):
        """PHR-S FM keeps the record; only its visibility changes."""
        _hgb(patient, 13.4, '2026-08-21', erroneous=True)
        _hgb(patient, 11.8, '2026-08-21')

        refresh_patient_record(patient)

        assert Measurement.objects.filter(person=patient).count() == 2


def test_every_derivation_query_filters_entered_in_error():
    """Structural guard: a new extractor must not reintroduce the omission.

    Fifteen queries were missing it, across labs, biomarkers, staging, genetics
    and wearables. Nothing failed loudly, which is why it survived.
    """
    text = SERVICE.read_text()
    lines = text.splitlines()
    # \s* so a query split over lines, as in _build_snapshot, is checked too.
    queries = re.finditer(
        r'\b(Measurement|Observation|ConditionOccurrence|ProcedureOccurrence)'
        r'\s*\.objects\s*\.filter\(', text)
    starts = [text.count('\n', 0, match.start()) for match in queries]
    unfiltered = [
        (i + 1, lines[i].strip()[:70])
        for i in starts
        if 'is_erroneous' not in '\n'.join(lines[i:i + 5])
    ]
    assert not unfiltered, f'derivation queries missing is_erroneous: {unfiltered}'


def _condition(person, name, on='2026-03-01', erroneous=False, **extra):
    return ConditionOccurrenceFactory(
        person=person, condition_concept=ConceptFactory(concept_name=name),
        condition_source_value=name, condition_start_date=on,
        is_erroneous=erroneous, **extra,
    )


def _procedure(person, pk, name, on='2026-03-01', erroneous=False, confidence=None):
    return ProcedureOccurrence.objects.create(
        procedure_occurrence_id=pk, person=person,
        procedure_concept=ConceptFactory(concept_name=name), procedure_date=on,
        procedure_type_concept=ConceptFactory(concept_name='Procedure type'),
        is_erroneous=erroneous, confidence=confidence,
    )


def _derived(person):
    refresh_patient_record(person)
    return PatientRecord.objects.get(person=person)


class TestConditionProjection:
    def test_an_erroneous_cancer_gives_no_disease_facts(self, patient):
        _condition(patient, 'Multiple myeloma', erroneous=True,
                   condition_status_source_value='remission')

        record = _derived(patient)

        assert not record.disease
        assert record.diagnosis_date is None
        assert not record.condition_clinical_status
        assert not record.disease_slugs

    def test_an_erroneous_condition_does_not_date_the_diagnosis(self, patient):
        """With no cancer, the date and status fall back to any condition."""
        _condition(patient, 'Essential hypertension', on='2020-01-05')
        _condition(patient, 'Asthma', on='2010-01-05', erroneous=True)
        _condition(patient, 'Eczema', on='2026-01-05', erroneous=True,
                   condition_status_source_value='resolved')

        record = _derived(patient)

        assert record.diagnosis_date == date(2020, 1, 5)
        assert not record.condition_clinical_status

    @pytest.mark.parametrize('erroneous, expected', [(False, True), (True, None)])
    def test_condition_findings(self, patient, erroneous, expected):
        _condition(patient, 'Splenomegaly', erroneous=erroneous)

        assert _derived(patient).splenomegaly is expected

    @pytest.mark.parametrize('erroneous, expected', [(False, True), (True, False)])
    def test_dlbcl_transformation(self, patient, erroneous, expected):
        _condition(patient, 'Follicular lymphoma', on='2020-01-05')
        _condition(patient, 'Diffuse large B-cell lymphoma', erroneous=erroneous)

        record = _derived(patient)

        assert record.transformed_to_dlbcl is expected
        assert (record.dlbcl_transformation_date is not None) is expected

    def test_flagging_the_condition_clears_the_disease(self, patient):
        condition = _condition(patient, 'Multiple myeloma')
        assert _derived(patient).disease

        condition.is_erroneous = True
        condition.save(update_fields=['is_erroneous'])

        record = _derived(patient)
        assert not record.disease
        assert record.diagnosis_date is None


class TestProcedureProjection:
    def test_only_the_real_procedure_is_listed(self, patient):
        _procedure(patient, 1, 'Appendectomy')
        _procedure(patient, 2, 'Splenectomy', erroneous=True)

        items = _derived(patient).prior_procedures

        assert [item['procedure'] for item in items] == ['Appendectomy']

    def test_flagging_the_only_procedure_clears_the_list(self, patient):
        procedure = _procedure(patient, 1, 'Appendectomy')
        assert _derived(patient).prior_procedures

        procedure.is_erroneous = True
        procedure.save(update_fields=['is_erroneous'])

        assert not _derived(patient).prior_procedures


def test_the_snapshot_holds_no_erroneous_condition_or_procedure(patient):
    """Custom fields and the provisional readers see only what the snapshot holds."""
    for pk, confidence in ((1, None), (2, 80)):
        _condition(patient, f'Asthma {pk}', erroneous=True, confidence=confidence)
        _procedure(patient, pk, f'Splenectomy {pk}', erroneous=True, confidence=confidence)

    snapshot = _build_snapshot(patient)

    assert not snapshot.conditions and not snapshot.provisional_conditions
    assert not snapshot.procedures and not snapshot.provisional_procedures
