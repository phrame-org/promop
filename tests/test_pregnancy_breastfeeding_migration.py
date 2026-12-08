"""Migration 0401 seeds the two answers and retires the old attribute (#3065)."""
import importlib

import pytest

from omop_core.models import (
    FieldChoice, FieldChoiceCode, FieldConceptMapping, PatientRecord,
)
from tests.factories import PatientRecordFactory
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db

MIGRATION = importlib.import_module('omop_core.migrations.0401_pregnancy_breastfeeding_3065')
SEED = ('0401_pregnancy_breastfeeding_3065', 'seed')


def _mapping(field, vocabulary, code, **kwargs):
    defaults = {
        'vocabulary_id': vocabulary, 'concept_code': code,
        'provenance': 'system_generated',
    }
    defaults.update(kwargs)
    return FieldConceptMapping.objects.create(field_name=field, **defaults)


def test_the_seed_adds_the_answers_and_their_concepts():
    run_data_migration(*SEED)

    for field_name, rows in MIGRATION.FIELD_CHOICES.items():
        for code, display, order, concept_code in rows:
            choice = FieldChoice.objects.get(field_name=field_name, code=code)
            assert choice.display == display
            assert choice.sort_order == order
            assert FieldChoiceCode.objects.get(choice=choice).code == concept_code

    pregnancy = FieldConceptMapping.objects.get(field_name='pregnancy_status')
    assert (pregnancy.vocabulary_id, pregnancy.concept_code) == ('LOINC', '82810-3')
    assert pregnancy.omop_table == 'Observation'
    assert pregnancy.value_kind == 'concept'
    assert pregnancy.status == 'approved'
    breastfeeding = FieldConceptMapping.objects.get(field_name='breastfeeding_status')
    assert (breastfeeding.vocabulary_id, breastfeeding.concept_code) == ('LOINC', '63895-7')


def test_replaying_the_seed_adds_nothing():
    run_data_migration(*SEED)
    choices = FieldChoice.objects.count()
    mappings = FieldConceptMapping.objects.count()

    run_data_migration(*SEED)

    assert FieldChoice.objects.count() == choices
    assert FieldConceptMapping.objects.count() == mappings


def test_the_boolean_moves_to_the_snomed_concept():
    _mapping('pregnancy_test_result', 'LOINC', '2106-3',
             omop_table='Observation', status='proposed')

    run_data_migration(*SEED)

    mapping = FieldConceptMapping.objects.get(field_name='pregnancy_test_result')
    assert (mapping.vocabulary_id, mapping.concept_code) == ('SNOMED', '250425007')
    assert mapping.omop_table == 'Observation'
    assert mapping.status == 'approved'


def test_a_curators_boolean_mapping_is_left_alone():
    _mapping('pregnancy_test_result', 'SNOMED', '95210003',
             omop_table='Observation', status='rejected')

    run_data_migration(*SEED)

    mapping = FieldConceptMapping.objects.get(field_name='pregnancy_test_result')
    assert (mapping.vocabulary_id, mapping.concept_code) == ('SNOMED', '95210003')
    assert mapping.status == 'rejected'


def test_the_free_text_mapping_is_retired_while_it_is_the_seed():
    seed = _mapping(
        'pregnancy_test_result_value', 'LOINC', '2106-3',
        omop_table='observation', source_value='2106-3', value_kind='string',
        status='approved',
    )

    run_data_migration(*SEED)

    seed.refresh_from_db()
    assert (seed.status, seed.omop_table) == ('rejected', '')


def test_a_curators_free_text_mapping_is_left_alone():
    curator = _mapping(
        'pregnancy_test_result_value', 'LOINC', '9999-9',
        omop_table='observation', status='approved',
    )

    run_data_migration(*SEED)

    curator.refresh_from_db()
    assert (curator.status, curator.omop_table) == ('approved', 'observation')


def test_a_pending_combined_answer_is_unpinned_and_kept():
    record = PatientRecordFactory(
        no_pregnancy_or_lactation_status=True,
        user_edited_fields=['no_pregnancy_or_lactation_status'],
    )

    run_data_migration(*SEED)

    record.refresh_from_db()
    assert record.no_pregnancy_or_lactation_status is True
    assert 'no_pregnancy_or_lactation_status' not in record.user_edited_fields
