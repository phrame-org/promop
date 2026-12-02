"""The Apple Watch types the phone sync stores (#2963).

Reading (unit conversion, derived metrics, workouts), the day totals (a heart
rate day's lowest and highest), the registry's consistency with the seeds and
the migration, and the administrators' read of what a phone sends that is not read.
"""
from datetime import date

import pytest

from omop_core.models import OpenWearablesConnection, OpenWearablesDay
from omop_core.services import open_wearables as ow
from omop_core.services.mappings import (
    WEARABLE_ARTIFACT_BOUNDS, WEARABLE_CONCEPT_CODE, WEARABLE_METRIC_FIELDS,
    WEARABLE_PHONE_METRICS, WEARABLE_PHONE_UNITS,
)
from omop_core.services.source_vocabularies import (
    WEARABLE_MEASURE_CLASSES, WEARABLE_METRIC_CATEGORIES,
)
from omop_core.services.wearable_parsers import _APPLE_TYPE_MAP, apple_metric_codes
from tests.factories import PersonFactory
from tests.test_open_wearables import read, record, values

HK = 'HKQuantityTypeIdentifier'


def test_every_new_metric_has_a_code_unit_and_bounds_and_few_have_a_30_day_field():
    assert not set(WEARABLE_PHONE_METRICS) & set(WEARABLE_CONCEPT_CODE)
    # The sleep stages, height and workout time are also read from Oura or Garmin,
    # and share one 30-day field each.
    assert set(WEARABLE_PHONE_METRICS) & set(WEARABLE_METRIC_FIELDS) == {
        'sleep_deep_duration', 'sleep_light_duration', 'sleep_rem_duration', 'height', 'workout_minutes'}
    for key, row in WEARABLE_PHONE_METRICS.items():
        assert WEARABLE_ARTIFACT_BOUNDS[key] == row['bounds'], key
        assert WEARABLE_PHONE_UNITS[key] == row['unit'], key
        assert row['category'] in WEARABLE_METRIC_CATEGORIES, key
        assert row['measure_class'] in WEARABLE_MEASURE_CLASSES, key
        assert row['vocab'] in ('LOINC', 'phrame-wearable'), key
        assert (row['vocab'] == 'phrame-wearable') == row['code'].startswith('phrame-wear-'), key


def test_every_new_metric_is_filed_under_a_distinct_apple_code():
    codes = apple_metric_codes()
    assert set(WEARABLE_PHONE_METRICS) <= set(codes)
    assert len(set(codes.values())) == len(codes)
    # A clinical row keeps 50 characters of its code (a device's cut code still matches).
    assert all(len(code) <= 100 for code in codes.values())
    assert len({code[:50] for code in codes.values()}) == len(codes)


def test_the_export_parser_still_reads_only_what_it_always_did():
    assert not set(WEARABLE_PHONE_METRICS) & set(_APPLE_TYPE_MAP.values())


@pytest.mark.parametrize('kind, value, unit, metric, stored', [
    (HK + 'DistanceCycling', 12.5, 'km', 'distance_cycling', 12500.0),
    (HK + 'DistanceCycling', 800, 'm', 'distance_cycling', 800.0),
    (HK + 'SixMinuteWalkTestDistance', 420, 'm', 'six_minute_walk_test_distance', 420.0),
    (HK + 'BodyTemperature', 36.8, 'degC', 'body_temperature', 36.8),
    (HK + 'AppleSleepingWristTemperature', 35.1, 'degC', 'apple_sleeping_wrist_temperature', 35.1),
    (HK + 'RunningPower', 230, 'W', 'running_power', 230.0),
    (HK + 'RunningVerticalOscillation', 8.4, 'cm', 'running_vertical_oscillation', 8.4),
    (HK + 'RunningGroundContactTime', 245, 'ms', 'running_ground_contact_time', 245.0),
    (HK + 'CyclingPower', 150, 'W', 'cycling_power', 150.0),
    (HK + 'CyclingCadence', 85, 'count/min', 'cycling_cadence', 85.0),
    (HK + 'CyclingSpeed', 10, 'm/s', 'cycling_speed', 36.0),
    (HK + 'HeartRateRecoveryOneMinute', 28, 'bpm', 'heart_rate_recovery_one_minute', 28.0),
    (HK + 'WalkingAsymmetryPercentage', 0.04, '%', 'walking_asymmetry_percentage', 4.0),
    (HK + 'WalkingAsymmetryPercentage', 4, '%', 'walking_asymmetry_percentage', 4.0),
])
def test_a_watch_type_is_read_in_the_unit_its_metric_is_stored_in(kind, value, unit, metric, stored):
    batch = read([record(kind, value, unit=unit)])
    assert [(r.metric_key, r.value) for r in batch.readings] == [(metric, pytest.approx(stored))]
    assert batch.unrecognized == [] and batch.rejected == 0


def test_a_unit_the_metric_does_not_know_is_refused_not_guessed():
    batch = read([record(HK + 'BodyTemperature', 98.6, unit='degF')])
    assert batch.readings == [] and batch.rejected == 1


def test_a_heart_rate_outside_what_a_person_can_have_is_an_artifact_not_a_reading():
    batch = read([record(HK + 'HeartRate', 72, unit='bpm', id='a'),
                  record(HK + 'HeartRate', 400, unit='bpm', id='b'),
                  record(HK + 'HeartRate', 5, unit='bpm', id='c')])
    assert values(batch) == [('heart_rate', '2026-11-20', 72.0)]
    assert batch.rejected == 2


def test_a_mindful_session_is_its_length_in_minutes():
    batch = read([record('HKCategoryTypeIdentifierMindfulSession', 0, unit=None,
                         start='2026-11-20T07:00:00Z', end='2026-11-20T07:12:30Z')])
    assert values(batch) == [('mindful_minutes', '2026-11-20', 12.5)]


@pytest.mark.parametrize('end', ['2026-11-20T07:00:00Z', '2026-11-20T06:00:00Z', '2026-11-22T07:00:00Z', None])
def test_a_mindful_session_with_no_believable_length_is_rejected(end):
    batch = read([record('HKCategoryTypeIdentifierMindfulSession', 0, unit=None,
                         start='2026-11-20T07:00:00Z', end=end)])
    assert batch.readings == [] and batch.rejected == 1


def workout(start='2026-11-20T08:00:00Z', end='2026-11-20T08:45:00Z', sid='w1'):
    return {'id': sid, 'type': 'running', 'startDate': start, 'endDate': end,
            'values': [{'type': 'duration', 'value': 2700, 'unit': 's'}], 'route': [{'latitude': 1}]}


def test_a_workout_is_a_days_minutes_and_one_session_and_nothing_else():
    batch = read(workouts=[workout(), workout(sid='w2', start='2026-11-20T17:00:00Z', end='2026-11-20T17:30:00Z')])
    assert sorted(values(batch)) == [
        ('workout_count', '2026-11-20', 1.0), ('workout_count', '2026-11-20', 1.0),
        ('workout_minutes', '2026-11-20', 30.0), ('workout_minutes', '2026-11-20', 45.0)]
    assert batch.rejected == 0


@pytest.mark.parametrize('bad', [None, 'x', {'startDate': 'no', 'endDate': 'no'},
                                 workout(end='2026-11-20T08:00:00Z'), workout(end='2026-11-23T08:00:00Z')])
def test_a_workout_that_cannot_be_read_is_rejected_and_the_rest_kept(bad):
    batch = read(workouts=[bad, workout(sid='ok')])
    assert len(batch.readings) == 2 and batch.rejected == 1


# ── Day totals ──────────────────────────────────────────────────────────────

@pytest.fixture
def connection(db):
    return OpenWearablesConnection.objects.create(person=PersonFactory(), user_id='11111111-1111-1111-1111-111111111111')


def hr(value, key):
    return ow.Reading('heart_rate', date(2026, 11, 20), key, float(value))


def by_metric(applied):
    return {s.metric_key: s.value for s in applied.samples}


def test_a_heart_rate_day_is_its_mean_its_lowest_and_its_highest(connection):
    applied = ow.apply_readings(connection, ow.APPLE, [hr(60, 'a'), hr(100, 'b'), hr(80, 'c')])
    assert by_metric(applied) == {'heart_rate': 80.0, 'heart_rate_min': 60.0, 'heart_rate_max': 100.0}


def test_a_later_batch_moves_the_extremes_only_when_it_beats_them(connection):
    ow.apply_readings(connection, ow.APPLE, [hr(60, 'a'), hr(100, 'b')])
    applied = ow.apply_readings(connection, ow.APPLE, [hr(70, 'c'), hr(120, 'd')])
    assert by_metric(applied) == {'heart_rate': 87.5, 'heart_rate_max': 120.0}
    again = ow.apply_readings(connection, ow.APPLE, [hr(70, 'c'), hr(120, 'd'), hr(55, 'e')])
    assert by_metric(again) == {'heart_rate': pytest.approx(81.0), 'heart_rate_min': 55.0}


def test_a_batch_sent_again_changes_nothing_not_even_the_extremes(connection):
    batch = [hr(60, 'a'), hr(100, 'b')]
    ow.apply_readings(connection, ow.APPLE, batch)
    assert ow.apply_readings(connection, ow.APPLE, batch).samples == []


def test_a_closed_days_extremes_are_left_alone(connection):
    ow.apply_readings(connection, ow.APPLE, [hr(60, 'a'), hr(100, 'b')])
    OpenWearablesDay.objects.update(closed=True)
    assert ow.apply_readings(connection, ow.APPLE, [hr(40, 'z'), hr(150, 'y')]).samples == []
    assert OpenWearablesDay.objects.get(metric_key='heart_rate_min').total == 60


def test_the_extremes_are_kept_when_the_means_record_keys_are_full(connection, monkeypatch):
    monkeypatch.setattr(ow, 'MAX_SEEN_PER_DAY', 2)
    applied = ow.apply_readings(connection, ow.APPLE, [hr(70, 'a'), hr(71, 'b'), hr(180, 'c')])
    assert applied.late == 1
    assert by_metric(applied)['heart_rate_max'] == 180.0


def test_the_cumulative_new_metrics_are_summed(connection):
    day = date(2026, 11, 20)
    applied = ow.apply_readings(connection, ow.APPLE, [
        ow.Reading('workout_minutes', day, 'a', 30.0), ow.Reading('workout_minutes', day, 'b', 45.0),
        ow.Reading('workout_count', day, 'a', 1.0), ow.Reading('workout_count', day, 'b', 1.0)])
    assert by_metric(applied) == {'workout_minutes': 75.0, 'workout_count': 2.0}


def test_unrecognized_counts_accumulate_without_values_and_are_capped():
    from django.utils import timezone
    now = timezone.now()
    held = ow.merge_unrecognized({}, {'A': 2}, now)
    held = ow.merge_unrecognized(held, {'A': 3, 'B': 1}, now)
    assert held['A']['records'] == 5 and held['B']['records'] == 1
    assert set(held['A']) == {'records', 'first_seen', 'last_seen'}
    full = {f't{i}': {'records': 1, 'first_seen': 'x', 'last_seen': 'x'} for i in range(ow.MAX_UNRECOGNIZED_TYPES)}
    assert 'new' not in ow.merge_unrecognized(full, {'new': 1}, now)


# ── Seeds and the minted concepts ───────────────────────────────────────────

def _concepts_for_registry():
    from tests.factories import ConceptFactory, DomainFactory, VocabularyFactory
    made = {}
    for key, row in WEARABLE_PHONE_METRICS.items():
        domain = 'Observation' if row.get('observation') else 'Measurement'
        made[key] = ConceptFactory(
            vocabulary=VocabularyFactory(vocabulary_id=row['vocab']), concept_code=row['code'],
            domain=DomainFactory(domain_id=domain),
            standard_concept=None if row['vocab'] == 'phrame-wearable' else 'S')
    return made


@pytest.mark.django_db
def test_the_seed_proposes_every_watch_metric_with_its_category_class_and_key():
    from django.core.management import call_command
    from omop_core.models import SourceCodeConceptMapping

    concepts = _concepts_for_registry()
    call_command('seed_wearable_device_mappings')
    codes = apple_metric_codes()
    for key, row in WEARABLE_PHONE_METRICS.items():
        sccm = SourceCodeConceptMapping.objects.get(
            source_vocabulary_id='Apple', source_code=codes[key], organization__isnull=True)
        assert sccm.status == ('approved' if row.get('approved') else 'proposed'), key
        assert sccm.target_concept_id == concepts[key].pk, key
        assert (sccm.metric_key, sccm.category, sccm.measure_class) == (
            key, row['category'], row['measure_class']), key
        assert sccm.omop_table == ('observation' if row.get('observation') else 'measurement'), key


@pytest.mark.django_db
def test_the_seed_fills_a_queued_row_with_no_destination_and_keeps_one_a_curator_chose():
    from django.core.management import call_command
    from omop_core.models import SourceCodeConceptMapping
    from tests.factories import ConceptFactory

    concepts = _concepts_for_registry()
    codes = apple_metric_codes()
    SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='Apple', source_code=codes['running_power'], status='proposed',
        omop_table='measurement')
    chosen = ConceptFactory()
    SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='Apple', source_code=codes['cycling_power'], status='proposed',
        omop_table='measurement', target_concept=chosen)
    call_command('seed_wearable_device_mappings')
    get = lambda key: SourceCodeConceptMapping.objects.get(
        source_vocabulary_id='Apple', source_code=codes[key], organization__isnull=True)
    assert get('running_power').target_concept_id == concepts['running_power'].pk
    assert get('cycling_power').target_concept_id == chosen.pk


def test_the_registry_and_the_minting_migration_and_fixtures_name_the_same_concepts():
    from importlib import import_module
    from omop_core.concept_fixtures import _CONCEPTS

    migration = import_module('omop_core.migrations.0383_mint_phone_sync_local_concepts')
    # Migration 0383 mints them under the old names; 0388 renames them.
    minted = {'phrame-' + row['concept_code'][3:].lower(): row for row in migration._HK_WEARABLE_CONCEPTS}
    wanted = {row['code'] for row in WEARABLE_PHONE_METRICS.values() if row['vocab'] == 'phrame-wearable'}
    # Heart rate min and max were minted here before standard LOINC codes were chosen for
    # them (#2970), and workout time before LOINC 101691-4 was (#3048); the concepts stay
    # (migrations are not rewritten) but no metric uses them.
    assert set(minted) - wanted == {'phrame-wear-hr-min', 'phrame-wear-hr-max', 'phrame-wear-workout-min'}
    assert wanted <= set(minted)
    fixtures = {c['concept_code']: c for c in _CONCEPTS if c['vocabulary_id'] == 'phrame-wearable'}
    for code, row in minted.items():
        assert code in fixtures, code
        assert fixtures[code]['concept_id'] == row['concept_id']
        assert fixtures[code]['concept_name'] == row['concept_name']


def test_ios_27_hrv_rmssd_is_read_as_the_metric_garmin_and_oura_feed():
    # #3032: the same hrv_rmssd key (and its 30-day field), a day's mean.
    batch = read([record(HK + 'HeartRateVariabilityRMSSD', 40, unit='ms', id='a'),
                  record(HK + 'HeartRateVariabilityRMSSD', 50, unit='ms', id='b')])
    assert values(batch) == [('hrv_rmssd', '2026-11-20', 40.0), ('hrv_rmssd', '2026-11-20', 50.0)]
    assert batch.unrecognized == [] and batch.rejected == 0
    assert 'hrv_rmssd' in WEARABLE_METRIC_FIELDS and 'hrv_rmssd' not in WEARABLE_PHONE_METRICS
    assert apple_metric_codes()['hrv_rmssd'] == HK + 'HeartRateVariabilityRMSSD'


def test_exercise_time_sent_by_a_direct_healthkit_sender_is_read_as_active_minutes():
    # #3032: PromopSync sends it in the SDK's record shape; the SDK itself cannot.
    batch = read([record(HK + 'AppleExerciseTime', 12, unit='min', id='a'),
                  record(HK + 'AppleExerciseTime', 8, unit='min', id='b')])
    assert values(batch) == [('active_minutes', '2026-11-20', 12.0), ('active_minutes', '2026-11-20', 8.0)]
    assert batch.unrecognized == [] and batch.rejected == 0


@pytest.mark.django_db
def test_the_seed_proposes_apple_rmssd_at_the_concept_garmin_and_oura_use():
    from django.core.management import call_command
    from omop_core.models import SourceCodeConceptMapping
    from tests.factories import ConceptFactory, DomainFactory, VocabularyFactory

    concept = ConceptFactory(
        vocabulary=VocabularyFactory(vocabulary_id='phrame-wearable'),
        concept_code='phrame-wear-hrv-rmssd', domain=DomainFactory(domain_id='Measurement'),
        standard_concept=None)
    call_command('seed_wearable_device_mappings')
    sccm = SourceCodeConceptMapping.objects.get(
        source_vocabulary_id='Apple', source_code=HK + 'HeartRateVariabilityRMSSD',
        organization__isnull=True)
    assert (sccm.status, sccm.target_concept_id, sccm.metric_key, sccm.omop_table) == (
        'proposed', concept.pk, 'hrv_rmssd', 'measurement')
    assert sccm.category == 'Heart & Cardiovascular'
