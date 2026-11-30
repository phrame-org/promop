"""Migration 0388: the project's own HK- identifiers begin phrame- (#2978)."""
import importlib

import pytest

from omop_core.models import (
    Concept, FieldConceptMapping, SourceCodeConceptMapping, Vocabulary,
)
from tests.factories import ConceptFactory, VocabularyFactory
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db

MIGRATION = '0388_rename_hk_identifiers_to_phrame'
mig = importlib.import_module(f'omop_core.migrations.{MIGRATION}')


def _seed():
    vocab = VocabularyFactory(vocabulary_id='HK-Wearable', vocabulary_name='HealthKey wearables')
    concept = ConceptFactory(vocabulary=vocab, concept_code='HK-WEAR-RUNNING-POWER', source='HealthKey')
    mapping = SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='Apple', source_code='HKQuantityTypeIdentifierRunningPower',
        target_concept=concept, destination_vocabulary_id='HK-Wearable',
        origin_system='hk-wearables-apple', status='approved', omop_table='measurement',
    )
    labs = SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='', source_code='wbc', origin_system='HK-Labs',
        source='HK-LABS', status='proposed', omop_table='measurement',
    )
    return concept, mapping, labs


def test_forwards_renames_vocabulary_codes_and_stamps():
    concept, mapping, labs = _seed()
    run_data_migration(MIGRATION, 'forwards')
    concept.refresh_from_db(); mapping.refresh_from_db(); labs.refresh_from_db()
    assert concept.vocabulary_id == 'phrame-wearable'
    assert concept.concept_code == 'phrame-wear-running-power'
    assert Vocabulary.objects.filter(pk='phrame-wearable', vocabulary_name='HealthKey wearables').exists()
    assert not Vocabulary.objects.filter(pk='HK-Wearable').exists()
    assert mapping.destination_vocabulary_id == 'phrame-wearable'
    assert mapping.origin_system == 'phrame-wearables-apple'
    assert mapping.source_vocabulary_id == 'Apple'
    assert (labs.origin_system, labs.source) == ('phrame-labs', 'phrame-labs')


def test_forwards_is_idempotent_and_leaves_other_vocabularies_alone():
    concept, _, _ = _seed()
    other = ConceptFactory(vocabulary=VocabularyFactory(vocabulary_id='LOINC'), concept_code='2345-7')
    run_data_migration(MIGRATION, 'forwards')
    run_data_migration(MIGRATION, 'forwards')
    concept.refresh_from_db(); other.refresh_from_db()
    assert concept.concept_code == 'phrame-wear-running-power'
    assert (other.vocabulary_id, other.concept_code) == ('LOINC', '2345-7')


def test_text_pairs_follow_the_concept():
    _seed()
    FieldConceptMapping.objects.create(
        field_name='x_field', vocabulary_id='HK-Wearable', concept_code='HK-WEAR-WALK-HR',
    )
    run_data_migration(MIGRATION, 'forwards')
    row = FieldConceptMapping.objects.get(field_name='x_field')
    assert (row.vocabulary_id, row.concept_code) == ('phrame-wearable', 'phrame-wear-walk-hr')


def test_a_taken_new_code_keeps_the_old_one():
    vocab = VocabularyFactory(vocabulary_id='phrame-wearable')
    ConceptFactory(vocabulary=vocab, concept_code='phrame-wear-hr-min')
    old = ConceptFactory(vocabulary=VocabularyFactory(vocabulary_id='HK-Wearable'), concept_code='HK-WEAR-HR-MIN')
    run_data_migration(MIGRATION, 'forwards')
    old.refresh_from_db()
    assert old.vocabulary_id == 'phrame-wearable'
    assert old.concept_code == 'HK-WEAR-HR-MIN'


def test_backwards_restores_the_old_names():
    concept, mapping, labs = _seed()
    run_data_migration(MIGRATION, 'forwards')
    run_data_migration(MIGRATION, 'backwards')
    concept.refresh_from_db(); mapping.refresh_from_db(); labs.refresh_from_db()
    assert (concept.vocabulary_id, concept.concept_code) == ('HK-Wearable', 'HK-WEAR-RUNNING-POWER')
    assert mapping.origin_system == 'hk-wearables-apple'
    assert labs.origin_system == 'HK-Labs'
