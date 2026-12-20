"""Migration 0406 seeds the Oura and WHOOP sleep, energy and temperature mappings, so a deploy
needs no manual seed run; the seed command then adds nothing it already made."""
from importlib import import_module

import pytest
from django.apps import apps
from django.core.management import call_command

from omop_core.models import Concept, SourceCodeConceptMapping as SCCM
from tests.factories import ConceptFactory, VocabularyFactory

pytestmark = pytest.mark.django_db

migration = import_module('omop_core.migrations.0406_seed_oura_whoop_sleep_energy_temperature_mappings')
LOINC = {'39106-0': 'Temperature of Skin', '41979-6': 'Calories burned in 24 hour Calculated'}


@pytest.fixture
def loinc():
    for code, name in LOINC.items():
        if not Concept.objects.filter(vocabulary_id='LOINC', concept_code=code).exists():
            ConceptFactory(vocabulary_id='LOINC', concept_code=code, concept_name=name,
                           domain_id='Measurement', standard_concept='S')
    vocabulary = VocabularyFactory(vocabulary_id='phrame-wearable')
    for row in migration.ROWS:
        if row[3] == 'phrame-wearable' and not Concept.objects.filter(
                vocabulary_id='phrame-wearable', concept_code=row[4]).exists():
            ConceptFactory(vocabulary=vocabulary, concept_code=row[4], concept_name=row[4],
                           domain_id='Measurement', standard_concept=None)


def rows():
    return SCCM.objects.filter(organization=None, source_code__in=[r[1] for r in migration.ROWS])


def test_the_rows_are_seeded_proposed_at_their_concepts(loinc):
    migration.seed(apps, None)
    assert rows().count() == len(migration.ROWS) == 9
    for vocabulary, code, _d, target_vocab, target_code, metric, *_rest in migration.ROWS:
        row = rows().select_related('target_concept').get(source_code=code)
        assert row.source_vocabulary_id == vocabulary and row.status == 'proposed', code
        assert (row.target_concept.vocabulary_id, row.target_concept.concept_code) == (target_vocab, target_code)
        assert row.metric_key == metric and row.omop_table == 'measurement'


def test_running_it_twice_and_then_the_seed_command_adds_nothing(loinc):
    migration.seed(apps, None)
    migration.seed(apps, None)
    before = rows().count()
    call_command('seed_wearable_device_mappings', verbosity=0)
    assert rows().count() == before == 9


def test_a_code_queued_without_a_destination_is_given_one_and_stays_proposed(loinc):
    SCCM.objects.create(organization=None, source_vocabulary_id='Whoop', source_code='whoop_skin_temperature',
                        status='proposed', origin='import', domain_id='Measurement')
    migration.seed(apps, None)
    row = SCCM.objects.get(organization=None, source_vocabulary_id='Whoop', source_code='whoop_skin_temperature')
    assert row.status == 'proposed' and row.target_concept.concept_code == '39106-0'


def test_a_row_whose_concept_is_missing_is_skipped_not_failed():
    Concept.objects.filter(vocabulary_id='LOINC', concept_code__in=list(LOINC)).delete()
    migration.seed(apps, None)
    assert not rows().filter(source_code__in=['whoop_skin_temperature', 'oura_total_energy']).exists()
