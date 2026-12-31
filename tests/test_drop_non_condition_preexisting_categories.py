"""Migration 0388: Performance Status and Pregnancy leave the category list.

Neither is a pre-existing condition. The migration removes both codes from stored
lists, moves pregnancy to the Behavior tab's own field (never overwriting a
real answer or a deliberate clear), asks again when it removes the last
category of a legacy "conditions reported" answer, and retires the field
choices the mapping editor offered.
"""
import pytest

from omop_core.models import (
    FieldChoice, PreExistingConditionCategory, RecordRevision,
)
from omop_core.services.pre_existing_conditions import REMOVED_CATEGORY_CODES
from tests.factories import PatientRecordFactory
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db

MIGRATION = '0388_drop_non_condition_preexisting_categories'


def _choices():
    return [
        FieldChoice.objects.create(
            field_name='preexisting_conditions', display=title, code=code)
        for code, title in (
            ('performance_status', 'Performance Status'),
            ('pregnancy_or_breastfeeding', 'Pregnancy or Breastfeeding'),
        )
    ]


def test_removed_codes_match_the_service_constant():
    import importlib
    mig = importlib.import_module(f'omop_core.migrations.{MIGRATION}')
    assert {code for code, _title in mig.REMOVED} == set(REMOVED_CATEGORY_CODES)


def test_forwards_moves_and_clears_the_two_categories():
    for code, title in (
        ('pregnancyOrBreastfeeding', 'Pregnancy or Breastfeeding'),
        ('performanceStatus', 'Performance Status'),
    ):
        PreExistingConditionCategory.objects.create(code=code, title=title)
    choices = _choices()

    both = PatientRecordFactory(
        preexisting_conditions=['pregnancyOrBreastfeeding', 'performanceStatus', 'infections'],
        no_pregnancy_or_lactation_status=None,
    )
    cleared = PatientRecordFactory(
        preexisting_conditions=['pregnancyOrBreastfeeding'],
        no_pregnancy_or_lactation_status=None,
        user_edited_fields=['no_pregnancy_or_lactation_status'],
    )
    answered = PatientRecordFactory(
        preexisting_conditions=['pregnancyOrBreastfeeding'],
        no_pregnancy_or_lactation_status=True,
    )
    malformed = PatientRecordFactory(
        preexisting_conditions='pregnancyOrBreastfeeding',
        no_pregnancy_or_lactation_status=None,
    )

    run_data_migration(MIGRATION, 'forwards')

    both.refresh_from_db()
    cleared.refresh_from_db()
    answered.refresh_from_db()
    malformed.refresh_from_db()
    assert both.preexisting_conditions == ['infections']
    assert both.no_pregnancy_or_lactation_status is False
    assert 'no_pregnancy_or_lactation_status' in both.user_edited_fields
    assert cleared.preexisting_conditions == []
    assert cleared.no_pregnancy_or_lactation_status is None, 'a deliberate clear is kept'
    assert answered.preexisting_conditions == []
    assert answered.no_pregnancy_or_lactation_status is True
    assert malformed.preexisting_conditions == 'pregnancyOrBreastfeeding'
    assert malformed.no_pregnancy_or_lactation_status is None

    assert not PreExistingConditionCategory.objects.filter(
        code__in=REMOVED_CATEGORY_CODES).exists()
    for choice in choices:
        choice.refresh_from_db()
        assert choice.retired_at is not None

    actor = RecordRevision.objects.filter(
        patient_record=both, changed_by='migration:0388')
    assert actor.filter(field='preexisting_conditions').exists()
    assert actor.filter(field='no_pregnancy_or_lactation_status').exists()


def test_a_reported_but_uncategorized_answer_becomes_unanswered():
    PreExistingConditionCategory.objects.create(
        code='performanceStatus', title='Performance Status')
    record = PatientRecordFactory(
        preexisting_conditions=['performanceStatus'], no_pre_existing_conditions=False)

    run_data_migration(MIGRATION, 'forwards')

    record.refresh_from_db()
    assert record.preexisting_conditions == []
    assert record.no_pre_existing_conditions is None
    assert RecordRevision.objects.filter(
        patient_record=record, changed_by='migration:0388',
        field='no_pre_existing_conditions').exists()


def test_a_curator_retirement_is_not_reset_on_rollback():
    import importlib
    from django.utils import timezone
    already_retired = FieldChoice.objects.create(
        field_name='preexisting_conditions', display='Performance Status',
        code='performance_status', retired_at=timezone.now())
    stamp = already_retired.retired_at

    run_data_migration(MIGRATION, 'backwards')

    already_retired.refresh_from_db()
    assert already_retired.retired_at == stamp


def test_a_second_forward_run_changes_nothing():
    PreExistingConditionCategory.objects.create(
        code='pregnancyOrBreastfeeding', title='Pregnancy or Breastfeeding')
    record = PatientRecordFactory(
        preexisting_conditions=['pregnancyOrBreastfeeding'],
        no_pregnancy_or_lactation_status=None)
    run_data_migration(MIGRATION, 'forwards')
    revisions = RecordRevision.objects.filter(patient_record=record).count()

    run_data_migration(MIGRATION, 'forwards')

    assert RecordRevision.objects.filter(patient_record=record).count() == revisions
