"""The mappings #3048 seeds: approved rows for the Oura sleep timings, workouts and
height, the Garmin scale, activities and health snapshot, and the Apple workout
row's move to its LOINC code."""
import pytest
from django.core.management import call_command

from omop_core.models import Concept, SourceCodeConceptMapping as SCCM
from tests.factories import ConceptFactory, VocabularyFactory

pytestmark = pytest.mark.django_db

LOINC = {'55423-8': 'Measurement', '55411-3': 'Measurement', '103212-7': 'Measurement', '103213-5': 'Measurement', '101684-9': 'Measurement',
         '73964-9': 'Measurement', '101685-6': 'Measurement', '101691-4': 'Measurement',
         '8302-2': 'Measurement', '80404-7': 'Measurement'}

EXPECTED = {
    ('Oura', 'oura_sleep_latency'): ('103212-7', 'observation'),
    ('Oura', 'oura_sleep_time_in_bed'): ('103213-5', 'measurement'),
    ('Oura', 'oura_workout_minutes'): ('101691-4', 'measurement'),
    ('Oura', 'oura_height'): ('8302-2', 'measurement'),
    ('Garmin', 'body_water_pct'): ('101684-9', 'measurement'),
    ('Garmin', 'body_muscle_mass'): ('73964-9', 'measurement'),
    ('Garmin', 'body_bone_mass'): ('101685-6', 'measurement'),
    ('Garmin', 'workout_minutes'): ('101691-4', 'measurement'),
    ('Garmin', 'hrv_sdnn'): ('80404-7', 'measurement'),
    ('Apple', 'HKWorkoutType#minutes'): ('101691-4', 'measurement'),
}
ACTIVITY = 'phrame-wear-activity-time'


@pytest.fixture
def concepts():
    for code, domain in LOINC.items():
        if not Concept.objects.filter(vocabulary_id='LOINC', concept_code=code).exists():
            ConceptFactory(vocabulary_id='LOINC', concept_code=code, concept_name=code,
                           domain_id=domain, standard_concept='S')
    ConceptFactory(vocabulary=VocabularyFactory(vocabulary_id='phrame-wearable'), concept_code=ACTIVITY,
                   concept_name='Activity time', domain_id='Measurement', standard_concept=None)


def row(vocabulary, code):
    return SCCM.objects.select_related('target_concept').get(
        organization=None, source_vocabulary_id=vocabulary, source_code=code)


def test_the_new_rows_are_seeded_approved_at_their_loinc_codes(concepts):
    call_command('seed_wearable_device_mappings', verbosity=0)
    for (vocabulary, code), (loinc, table) in EXPECTED.items():
        mapping = row(vocabulary, code)
        assert mapping.status == 'approved', code
        assert (mapping.target_concept.vocabulary_id, mapping.target_concept.concept_code) == ('LOINC', loinc), code
        assert mapping.omop_table == table, code
        assert mapping.metric_key and mapping.category and mapping.measure_class, code
    # The rest of Oura's rows stay proposals.
    assert row('Oura', 'oura_steps').status == 'proposed'


def test_an_untouched_apple_workout_row_moves_to_loinc_and_a_curators_stays(concepts):
    old = ConceptFactory(vocabulary_id='phrame-wearable', concept_code='phrame-wear-workout-min',
                         concept_name='Workout time', domain_id='Measurement', standard_concept=None)
    seeded = SCCM.objects.create(
        organization=None, source_vocabulary_id='Apple', source_code='HKWorkoutType#minutes',
        status='proposed', domain_id='Measurement', omop_table='measurement', target_concept=old)
    call_command('seed_wearable_device_mappings', verbosity=0)
    seeded.refresh_from_db()
    assert seeded.status == 'approved' and seeded.target_concept.concept_code == '101691-4'

    # A row somebody re-pointed is theirs: not moved, not approved.
    other = ConceptFactory(vocabulary_id='LOINC', concept_code='0000-0', concept_name='other',
                           domain_id='Measurement', standard_concept='S')
    SCCM.objects.filter(pk=seeded.pk).update(status='proposed', target_concept=other)
    call_command('seed_wearable_device_mappings', verbosity=0)
    seeded.refresh_from_db()
    assert seeded.status == 'proposed' and seeded.target_concept_id == other.pk


def test_a_code_a_sync_queued_first_is_approved_by_the_seed(concepts):
    queued = SCCM.objects.create(
        organization=None, source_vocabulary_id='Oura', source_code='oura_sleep_latency',
        status='proposed', origin_system='wearable-import')
    call_command('seed_wearable_device_mappings', verbosity=0)
    queued.refresh_from_db()
    assert queued.status == 'approved' and queued.target_concept.concept_code == '103212-7'


def test_a_garmin_code_a_push_queued_first_is_approved_by_the_seed(concepts):
    # A webhook can arrive between the deploy and the seed.
    queued = SCCM.objects.create(
        organization=None, source_vocabulary_id='Garmin', source_code='body_water_pct',
        status='proposed', origin_system='wearable-import')
    call_command('seed_wearable_device_mappings', verbosity=0)
    queued.refresh_from_db()
    assert queued.status == 'approved' and queued.target_concept.concept_code == '101684-9'


def test_ouras_activity_time_has_a_concept_of_its_own_apart_from_intensity_minutes(concepts):
    call_command('seed_wearable_device_mappings', verbosity=0)
    oura, garmin = row('Oura', 'oura_active_minutes'), row('Garmin', 'active_minutes')
    assert (oura.status, oura.target_concept.concept_code, oura.metric_key) == ('approved', ACTIVITY, 'activity_time')
    # In the table its stored rows are in, so a re-point finds them.
    assert oura.omop_table == 'observation'
    assert (garmin.target_concept.concept_code, garmin.metric_key) == ('55411-3', 'active_minutes')


def test_an_untouched_oura_row_at_the_intensity_code_is_moved_and_its_rows_queued_to_follow(concepts):
    intensity = Concept.objects.get(vocabulary_id='LOINC', concept_code='55411-3')
    seeded = SCCM.objects.create(
        organization=None, source_vocabulary_id='Oura', source_code='oura_active_minutes',
        status='proposed', domain_id='Observation', omop_table='observation', target_concept=intensity,
        metric_key='active_minutes')
    call_command('seed_wearable_device_mappings', verbosity=0)
    seeded.refresh_from_db()
    assert (seeded.status, seeded.target_concept.concept_code, seeded.metric_key) == (
        'approved', ACTIVITY, 'activity_time')
    # Stored rows at the old concept, and unresolved ones, are queued to move.
    assert set(seeded.deferred_repoint_concept_ids) == {0, intensity.pk}


def test_health_connects_sleep_stages_and_workouts_are_seeded_proposed_under_their_own_codes(concepts):
    """An Android phone's derived metrics (#3057): a code of their own, never
    Garmin's bare key, at the concept the other devices' rows use."""
    for code in ('93829-0', '93831-6', '93830-8'):
        ConceptFactory(vocabulary_id='LOINC', concept_code=code, concept_name=code,
                       domain_id='Measurement', standard_concept='S')
    ConceptFactory(vocabulary_id='phrame-wearable', concept_code='phrame-wear-workout-count',
                   concept_name='Workout sessions', domain_id='Measurement', standard_concept=None)
    call_command('seed_wearable_device_mappings', verbosity=0)
    expected = {
        'SleepSessionRecord#rem': ('93829-0', 'sleep_rem_duration', 'observation'),
        'SleepSessionRecord#deep': ('93831-6', 'sleep_deep_duration', 'observation'),
        'SleepSessionRecord#light': ('93830-8', 'sleep_light_duration', 'observation'),
        'ExerciseSessionRecord#minutes': ('101691-4', 'workout_minutes', 'measurement'),
        'ExerciseSessionRecord#count': ('phrame-wear-workout-count', 'workout_count', 'measurement'),
    }
    for code, (target, metric, table) in expected.items():
        mapping = row('HealthConnect', code)
        assert mapping.status == 'proposed', code
        assert mapping.target_concept.concept_code == target, code
        assert (mapping.metric_key, mapping.omop_table) == (metric, table), code
        assert mapping.category and mapping.measure_class, code
    assert not SCCM.objects.filter(
        source_vocabulary_id='HealthConnect',
        source_code__in=[metric for _target, metric, _table in expected.values()]).exists()
