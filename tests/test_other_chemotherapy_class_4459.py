"""#4459: local phrame-drug class concept for CancerBot's Other Chemotherapy bucket."""
import importlib

import pytest
from django.apps import apps as django_apps

from omop_core.concept_fixtures import _CONCEPTS
from omop_core.models import Concept
from tests.factories import (
    ConceptClassFactory, DomainFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db

migration = importlib.import_module(
    'omop_core.migrations.0428_mint_other_chemotherapy_4459')


def _seed():
    migration.mint_other_chemotherapy(django_apps, None)


def _concept():
    return Concept.objects.get(
        vocabulary_id=migration.VOCABULARY_ID,
        concept_code=migration.CONCEPT_CODE,
    )


def test_migration_mints_the_reserved_local_concept():
    _seed()

    concept = _concept()
    assert concept.concept_id == migration.CONCEPT_ID == 2_100_010_000
    assert concept.concept_name == 'Other Chemotherapy'
    assert concept.domain_id == 'Drug'
    assert concept.vocabulary_id == 'phrame-drug'
    assert concept.concept_class_id == 'Component Class'
    assert concept.standard_concept is None
    assert concept.source == 'HealthKey'
    _seed()
    assert Concept.objects.filter(concept_code=migration.CONCEPT_CODE).count() == 1


def test_fixture_copy_matches_the_migration():
    rows = [
        row for row in _CONCEPTS
        if (row['vocabulary_id'], row['concept_code'])
        == (migration.VOCABULARY_ID, migration.CONCEPT_CODE)
    ]
    assert len(rows) == 1
    row = rows[0]
    assert row['concept_id'] == migration.CONCEPT_ID
    assert row['concept_name'] == migration.CONCEPT_NAME
    assert row['domain_id'] == migration.DOMAIN_ID
    assert row['concept_class_id'] == migration.CONCEPT_CLASS_ID
    assert row['standard_concept'] is None
    assert row['source'] == 'HealthKey'


def test_a_different_occupant_at_the_reserved_id_fails_loudly():
    VocabularyFactory(
        vocabulary_id='phrame-drug',
        vocabulary_name='HealthKey local drug quarantine',
    )
    DomainFactory(domain_id='Drug', domain_name='Drug')
    ConceptClassFactory(
        concept_class_id='Component Class',
        concept_class_name='Component Class',
    )
    Concept.objects.create(
        concept_id=migration.CONCEPT_ID,
        concept_name='Something else',
        domain_id='Drug',
        vocabulary_id='phrame-drug',
        concept_class_id='Component Class',
        concept_code='hkd:something-else',
        standard_concept=None,
        source='HealthKey',
        valid_start_date='1970-01-01',
        valid_end_date='2099-12-31',
    )
    with pytest.raises(RuntimeError, match='reserved'):
        _seed()


def test_an_incompatible_existing_concept_at_the_reserved_code_fails_loudly():
    VocabularyFactory(
        vocabulary_id='phrame-drug',
        vocabulary_name='HealthKey local drug quarantine',
    )
    DomainFactory(domain_id='Drug', domain_name='Drug')
    ConceptClassFactory(concept_class_id='Drug', concept_class_name='Drug')
    ConceptClassFactory(
        concept_class_id='Component Class',
        concept_class_name='Component Class',
    )
    existing = Concept.objects.create(
        concept_id=migration.CONCEPT_ID,
        concept_name=migration.CONCEPT_NAME,
        domain_id='Drug',
        vocabulary_id='phrame-drug',
        concept_class_id='Drug',
        concept_code=migration.CONCEPT_CODE,
        standard_concept=None,
        source='HealthKey',
        valid_start_date='1970-01-01',
        valid_end_date='2099-12-31',
    )
    with pytest.raises(RuntimeError, match='incompatible'):
        _seed()
    existing.refresh_from_db()
    assert existing.concept_class_id == 'Drug'


def test_the_same_code_under_another_id_fails_loudly():
    VocabularyFactory(
        vocabulary_id='phrame-drug',
        vocabulary_name='HealthKey local drug quarantine',
    )
    DomainFactory(domain_id='Drug', domain_name='Drug')
    ConceptClassFactory(
        concept_class_id='Component Class',
        concept_class_name='Component Class',
    )
    Concept.objects.create(
        concept_id=migration.CONCEPT_ID + 5,
        concept_name=migration.CONCEPT_NAME,
        domain_id='Drug',
        vocabulary_id='phrame-drug',
        concept_class_id='Component Class',
        concept_code=migration.CONCEPT_CODE,
        standard_concept=None,
        source='HealthKey',
        valid_start_date='1970-01-01',
        valid_end_date='2099-12-31',
    )
    with pytest.raises(RuntimeError, match='not the reserved'):
        _seed()
    assert not Concept.objects.filter(pk=migration.CONCEPT_ID).exists()


def test_existing_matching_concept_gets_its_source_stamped():
    VocabularyFactory(
        vocabulary_id='phrame-drug',
        vocabulary_name='HealthKey local drug quarantine',
    )
    DomainFactory(domain_id='Drug', domain_name='Drug')
    ConceptClassFactory(
        concept_class_id='Component Class',
        concept_class_name='Component Class',
    )
    existing = Concept.objects.create(
        concept_id=migration.CONCEPT_ID,
        concept_name=migration.CONCEPT_NAME,
        domain_id='Drug',
        vocabulary_id='phrame-drug',
        concept_class_id='Component Class',
        concept_code=migration.CONCEPT_CODE,
        standard_concept=None,
        source=None,
        valid_start_date='1970-01-01',
        valid_end_date='2099-12-31',
    )
    _seed()
    existing.refresh_from_db()
    assert existing.source == 'HealthKey'
