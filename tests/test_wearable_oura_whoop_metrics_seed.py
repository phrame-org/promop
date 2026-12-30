"""The mappings that carry what Oura and WHOOP report beyond the shared metrics: sleep
efficiency and total energy (read by both, each with a 30-day field), the nightly skin
temperature (WHOOP's, LOINC 39106-0), its deviation from baseline (a concept of its own, fed
by Oura, Garmin and a WHOOP sync's own arithmetic, with a 30-day field: #3375), and the
metrics only one of the two reports. All seeded *approved*."""
import pytest
from django.core.management import call_command

from omop_core.models import Concept, SourceCodeConceptMapping as SCCM
from omop_core.services.mappings import (
    WEARABLE_ARTIFACT_BOUNDS, WEARABLE_CONCEPT_CODE, WEARABLE_DEVICE_ONLY_METRICS,
    WEARABLE_DEVICE_ONLY_UNITS, WEARABLE_METRIC_FIELDS,
)
from tests.factories import ConceptFactory, VocabularyFactory

pytestmark = pytest.mark.django_db

LOINC = {'39106-0': 'Measurement', '41979-6': 'Measurement'}
LOCAL = ('phrame-wear-sleep-efficiency', 'phrame-wear-skin-temp-deviation',
         'phrame-wear-breathing-disturbance', 'phrame-wear-sleep-debt', 'phrame-wear-sleep-consistency')

EXPECTED = {
    ('Oura', 'oura_sleep_efficiency'): ('phrame-wearable', 'phrame-wear-sleep-efficiency', 'sleep_efficiency'),
    ('Whoop', 'whoop_sleep_efficiency'): ('phrame-wearable', 'phrame-wear-sleep-efficiency', 'sleep_efficiency'),
    ('Oura', 'oura_total_energy'): ('LOINC', '41979-6', 'total_energy'),
    ('Whoop', 'whoop_total_energy'): ('LOINC', '41979-6', 'total_energy'),
    ('Whoop', 'whoop_skin_temperature'): ('LOINC', '39106-0', 'skin_temperature'),
    ('Oura', 'oura_skin_temperature_deviation'):
        ('phrame-wearable', 'phrame-wear-skin-temp-deviation', 'skin_temperature_deviation'),
    ('Garmin', 'skin_temperature_deviation'):
        ('phrame-wearable', 'phrame-wear-skin-temp-deviation', 'skin_temperature_deviation'),
    ('Whoop', 'whoop_skin_temperature_deviation'):
        ('phrame-wearable', 'phrame-wear-skin-temp-deviation', 'skin_temperature_deviation'),
    ('Oura', 'oura_breathing_disturbance_index'):
        ('phrame-wearable', 'phrame-wear-breathing-disturbance', 'breathing_disturbance_index'),
    ('Whoop', 'whoop_sleep_debt'): ('phrame-wearable', 'phrame-wear-sleep-debt', 'sleep_debt'),
    ('Whoop', 'whoop_sleep_consistency'): ('phrame-wearable', 'phrame-wear-sleep-consistency', 'sleep_consistency'),
}


@pytest.fixture
def concepts():
    for code, domain in LOINC.items():
        if not Concept.objects.filter(vocabulary_id='LOINC', concept_code=code).exists():
            ConceptFactory(vocabulary_id='LOINC', concept_code=code, concept_name=code,
                           domain_id=domain, standard_concept='S')
    vocabulary = VocabularyFactory(vocabulary_id='phrame-wearable')
    for code in LOCAL:
        if not Concept.objects.filter(vocabulary_id='phrame-wearable', concept_code=code).exists():
            ConceptFactory(vocabulary=vocabulary, concept_code=code, concept_name=code,
                           domain_id='Measurement', standard_concept=None)


def test_each_device_code_is_seeded_approved_at_its_concept(concepts):
    call_command('seed_wearable_device_mappings', verbosity=0)
    for (vocabulary, code), (target_vocab, target_code, metric) in EXPECTED.items():
        mapping = SCCM.objects.select_related('target_concept').get(
            organization=None, source_vocabulary_id=vocabulary, source_code=code)
        assert mapping.status == 'approved', code
        assert (mapping.target_concept.vocabulary_id, mapping.target_concept.concept_code) == (
            target_vocab, target_code), code
        assert mapping.metric_key == metric and mapping.category and mapping.measure_class, code
        assert mapping.omop_table == 'measurement', code


def test_seeding_twice_adds_nothing(concepts):
    call_command('seed_wearable_device_mappings', verbosity=0)
    before = SCCM.objects.count()
    call_command('seed_wearable_device_mappings', verbosity=0)
    assert SCCM.objects.count() == before


def test_temperature_and_its_deviation_are_two_metrics_and_the_deviation_has_the_field():
    # The temperature itself is WHOOP's alone: stored, no field.
    assert 'skin_temperature' in WEARABLE_DEVICE_ONLY_METRICS
    assert 'skin_temperature' not in WEARABLE_METRIC_FIELDS
    assert WEARABLE_DEVICE_ONLY_METRICS['skin_temperature']['code'] == '39106-0'
    assert WEARABLE_DEVICE_ONLY_METRICS['skin_temperature']['devices'] == ('whoop',)
    # Its difference from the wearer's baseline is what three devices feed (#3375). A
    # difference is not a temperature of the skin, so it never shares LOINC 39106-0.
    assert 'skin_temperature_deviation' not in WEARABLE_DEVICE_ONLY_METRICS
    assert WEARABLE_CONCEPT_CODE['skin_temperature_deviation'] == 'phrame-wear-skin-temp-deviation'
    assert WEARABLE_METRIC_FIELDS['skin_temperature_deviation'][0][0] == 'skin_temp_deviation_avg_30d'
    # Below the baseline is as ordinary as above it.
    assert tuple(WEARABLE_ARTIFACT_BOUNDS['skin_temperature_deviation']) == (-10.0, 10.0)


def test_the_two_shared_metrics_have_fields_and_codes():
    assert WEARABLE_CONCEPT_CODE['total_energy'] == '41979-6'
    assert WEARABLE_CONCEPT_CODE['sleep_efficiency'] == 'phrame-wear-sleep-efficiency'
    assert WEARABLE_METRIC_FIELDS['sleep_efficiency'][0][0] == 'sleep_efficiency_pct_avg_30d'
    assert WEARABLE_METRIC_FIELDS['total_energy'][0][0] == 'total_energy_per_day_30d'


# Literal expectations, not read back from the dict under test: a wrong unit or bound fails here.
STORED_ONLY = {
    'skin_temperature': ('Cel', (25.0, 42.0)),
    'breathing_disturbance_index': ('{events}/h', (0.0, 200.0)),
    'sleep_debt': ('h', (0.0, 24.0)),
    'sleep_consistency': ('%', (0.0, 100.0)),
}


def test_every_stored_only_metric_has_a_unit_and_bounds():
    # Intended: adding a stored-only metric fails this equality until its expected unit and
    # bounds are written into STORED_ONLY above, so a new metric cannot skip the check.
    assert set(WEARABLE_DEVICE_ONLY_METRICS) == set(STORED_ONLY)
    for key, (unit, bounds) in STORED_ONLY.items():
        assert WEARABLE_DEVICE_ONLY_UNITS[key] == unit, key
        assert tuple(WEARABLE_ARTIFACT_BOUNDS[key]) == bounds, key


def test_a_row_that_already_has_a_destination_keeps_its_status(concepts):
    """Seeding never changes a row it did not create: one with a destination stays as it is."""
    target = Concept.objects.get(vocabulary_id='phrame-wearable', concept_code='phrame-wear-sleep-debt')
    SCCM.objects.create(organization=None, source_vocabulary_id='Whoop', source_code='whoop_sleep_debt',
                        source_code_description='x', status='proposed', origin='import',
                        domain_id='Measurement', target_concept=target)
    call_command('seed_wearable_device_mappings', verbosity=0)
    assert SCCM.objects.get(organization=None, source_code='whoop_sleep_debt').status == 'proposed'
    assert SCCM.objects.get(organization=None, source_code='whoop_sleep_efficiency').status == 'approved'


def test_a_code_queued_without_a_destination_is_given_one_and_approved(concepts):
    SCCM.objects.create(organization=None, source_vocabulary_id='Oura', source_code='oura_total_energy',
                        source_code_description='', status='proposed', origin='import',
                        domain_id='Measurement')
    call_command('seed_wearable_device_mappings', verbosity=0)
    row = SCCM.objects.get(organization=None, source_code='oura_total_energy')
    assert row.status == 'approved' and row.target_concept.concept_code == '41979-6'
