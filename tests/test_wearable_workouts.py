"""The readers that turn each provider's activities into ``WorkoutDraft`` rows, and the store."""
from datetime import datetime, timezone as tz

import pytest

from omop_core.models import Person, WearableWorkout
from omop_core.services import workouts


def test_activity_names_become_snake_case_slugs():
    assert workouts.slug('HKWorkoutActivityTypeRunning') == 'running'
    assert workouts.slug('Trail Running') == 'trail_running'
    assert workouts.slug('strengthTraining') == 'strength_training'
    assert workouts.slug(None) == 'other'
    assert workouts.label('strength_training') == 'Strength Training'
    assert workouts.label('hiit') == 'HIIT'


def test_the_iphone_sdks_workout_is_read_with_its_values():
    draft = workouts.from_phone({
        'id': 'U-1', 'type': 'cycling', 'startDate': '2026-12-01T10:00:00Z', 'endDate': '2026-12-01T11:30:00Z',
        'values': [{'type': 'distance', 'value': 30000, 'unit': 'm'},
                   {'type': 'activeEnergyBurned', 'value': 700, 'unit': 'kcal'}]}, 'apple')
    assert (draft.source, draft.activity_type, draft.distance_km, draft.active_energy_kcal) == (
        'Apple', 'cycling', 30.0, 700.0)


def test_the_android_apps_flat_fields_are_read_too():
    draft = workouts.from_phone({
        'id': 'hc-1', 'activityType': 'EXERCISE_TYPE_WALKING', 'startDate': '2026-12-01T10:00:00Z',
        'endDate': '2026-12-01T10:30:00Z', 'distanceMeters': 2500, 'activeEnergyKcal': 120,
        'averageHeartRate': 100, 'maxHeartRate': 120}, 'android')
    assert (draft.source, draft.activity_type, draft.distance_km, draft.avg_heart_rate) == (
        'HealthConnect', 'walking', 2.5, 100.0)


@pytest.mark.parametrize('item', [None, 'x', {}, {'id': 'a', 'startDate': '2026-12-01T10:00:00Z',
                                                  'endDate': '2026-12-01T10:00:00Z'},
                                  {'id': 'a', 'startDate': '2026-12-01T00:00:00Z',
                                   'endDate': '2026-12-03T00:00:00Z'}])
def test_something_that_is_not_a_session_is_skipped(item):
    assert workouts.from_phone(item, 'apple') is None


def test_oura_whoop_and_garmin_activities_are_read():
    [oura] = workouts.from_oura([{'id': 'o1', 'activity': 'cycling', 'label': 'Commute', 'calories': 150.0,
                                  'distance': 8000.0, 'start_datetime': '2026-12-01T07:00:00+00:00',
                                  'end_datetime': '2026-12-01T07:30:00+00:00'}])
    assert (oura.source, oura.title, oura.distance_km, oura.active_energy_kcal) == ('Oura', 'Commute', 8.0, 150.0)
    [whoop] = workouts.from_whoop([{'id': 'w1', 'sport_name': 'running', 'start': '2026-12-01T07:00:00.000Z',
                                    'end': '2026-12-01T08:00:00.000Z',
                                    'score': {'average_heart_rate': 150, 'max_heart_rate': 180,
                                              'kilojoule': 2092, 'distance_meter': 10000}}])
    assert (whoop.source, whoop.max_heart_rate, whoop.distance_km, round(whoop.active_energy_kcal)) == (
        'Whoop', 180.0, 10.0, 500)
    [garmin] = workouts.from_garmin([{'activityId': 99, 'activityName': 'Morning Run',
                                      'activityType': {'typeKey': 'running'},
                                      'startTimeGMT': '2026-12-01 07:00:00', 'duration': 1800.0,
                                      'distance': 5000.0, 'calories': 300, 'averageHR': 140, 'maxHR': 165}])
    assert (garmin.source, garmin.external_id, garmin.title, garmin.end) == (
        'Garmin', '99', 'Morning Run', datetime(2026, 12, 1, 7, 30, tzinfo=tz.utc))


@pytest.mark.django_db
def test_storing_twice_updates_the_row_and_adds_none():
    person = Person.objects.create(person_id=4242)
    [draft] = workouts.from_oura([{'id': 'o1', 'activity': 'walking', 'start_datetime': '2026-12-01T07:00:00Z',
                                   'end_datetime': '2026-12-01T07:30:00Z'}])
    assert workouts.store(person, [draft]) == 1
    assert workouts.store(person, [draft]) == 0
    assert workouts.store(person, [draft._replace(distance_km=2.0)]) == 1
    assert WearableWorkout.objects.filter(person=person).count() == 1


@pytest.mark.django_db
def test_an_update_moves_updated_at():
    person = Person.objects.create(person_id=4243)
    [draft] = workouts.from_oura([{'id': 'o2', 'activity': 'walking', 'start_datetime': '2026-12-01T07:00:00Z',
                                   'end_datetime': '2026-12-01T07:30:00Z'}])
    workouts.store(person, [draft])
    first = WearableWorkout.objects.get(person=person).updated_at
    workouts.store(person, [draft._replace(distance_km=3.0)])
    assert WearableWorkout.objects.get(person=person).updated_at > first


def test_both_models_print_their_own_fields():
    from omop_core.models import OpenWearablesDay
    workout = WearableWorkout(person_id=1, source='Oura', external_id='x', activity_type='walking',
                              start=datetime(2026, 12, 1, 7, 0, tzinfo=tz.utc))
    assert 'Oura walking 2026-12-01 07:00' in str(workout)
    assert 'object' not in str(OpenWearablesDay(device_type='apple', metric_key='steps', day='2026-12-01', connection_id=3))


def test_garmin_without_a_gmt_start_uses_the_local_one():
    [draft] = workouts.from_garmin([{'activityId': 5, 'activityType': {'typeKey': 'running'},
                                     'startTimeLocal': '2026-12-01 07:00:00', 'duration': 1800}])
    assert draft.start == datetime(2026, 12, 1, 7, 0, tzinfo=tz.utc)


def test_idless_phone_workouts_with_equal_times_stay_apart():
    base = {'startDate': '2026-12-01T07:00:00Z', 'endDate': '2026-12-01T07:30:00Z'}
    a = workouts.from_phone({**base, 'type': 'running', 'source': {'appId': 'a'}}, 'android')
    b = workouts.from_phone({**base, 'type': 'cycling', 'source': {'appId': 'b'}}, 'android')
    assert a.external_id != b.external_id


def test_an_idless_phone_workout_keeps_one_identity_across_syncs():
    item = {'startDate': '2026-12-01T07:00:00Z', 'endDate': '2026-12-01T07:30:00Z', 'type': 'Running',
            'source': {'name': 'Watch', 'appId': 'a', 'version': '1'}}
    other = {**item, 'source': {'appId': 'a', 'version': '2', 'name': 'Watch'}}
    assert workouts.from_phone(item, 'android').external_id == workouts.from_phone(other, 'android').external_id
    bare = {'startDate': item['startDate'], 'endDate': item['endDate']}
    assert workouts.from_phone(bare, 'android').external_id == workouts.from_phone(bare, 'android').external_id


def test_garmin_gmt_start_wins_over_the_local_one():
    [draft] = workouts.from_garmin([{'activityId': 6, 'activityType': {'typeKey': 'running'},
                                     'startTimeGMT': '2026-12-01 12:00:00', 'startTimeLocal': '2026-12-01 07:00:00',
                                     'duration': 1800}])
    assert draft.start == datetime(2026, 12, 1, 12, 0, tzinfo=tz.utc)


def _row(source, ext, activity, start, end, **figures):
    minutes = (end - start).total_seconds() / 60.0
    return WearableWorkout(person_id=1, source=source, external_id=ext, activity_type=activity,
                           start=start, end=end, duration_minutes=minutes, **figures)


def test_weightlifting_and_strength_training_that_overlap_are_one_workout():
    # 16 Dec, 11:11am: Whoop calls it Weightlifting, Oura Strength Training.
    at = lambda h, m: datetime(2026, 12, 16, h, m, tzinfo=tz.utc)  # noqa: E731
    whoop = _row('Whoop', 'w', 'weightlifting', at(11, 11), at(12, 6), active_energy_kcal=310.0,
                 avg_heart_rate=118.0, max_heart_rate=151.0)
    oura = _row('Oura', 'o', 'strength_training', at(11, 12), at(12, 4), active_energy_kcal=290.0)
    [group] = workouts._group([oura, whoop])
    merged = workouts._merged(group)
    assert [s['source'] for s in merged['sources']] == ['Whoop', 'Oura']
    assert merged['activity_type'] == 'weightlifting'      # Whoop has the most figures
    assert merged['activity_label'] == 'Weightlifting'
    # And the other way round: the name follows the figures, not the device.
    oura.avg_heart_rate, oura.max_heart_rate, oura.distance_km = 120.0, 150.0, 0.1
    assert workouts._merged(workouts._group([oura, whoop])[0])['activity_type'] == 'strength_training'


def test_equal_figures_are_named_by_the_longest_recording():
    at = lambda h, m: datetime(2026, 12, 16, h, m, tzinfo=tz.utc)  # noqa: E731
    a = _row('Whoop', 'w', 'weightlifting', at(11, 0), at(12, 0), avg_heart_rate=110.0)
    b = _row('Oura', 'o', 'strength_training', at(11, 5), at(11, 50), avg_heart_rate=112.0)
    assert workouts._merged(workouts._group([a, b])[0])['activity_type'] == 'weightlifting'


def test_other_activity_name_is_not_chosen_over_a_specific_one():
    at = lambda h, m: datetime(2026, 12, 16, h, m, tzinfo=tz.utc)  # noqa: E731
    a = _row('Whoop', 'w', 'other', at(11, 0), at(12, 0), avg_heart_rate=110.0, max_heart_rate=140.0)
    b = _row('Oura', 'o', 'strength_training', at(11, 5), at(11, 50))
    assert workouts._merged(workouts._group([a, b])[0])['activity_type'] == 'strength_training'


def test_sessions_that_do_not_overlap_or_share_a_device_stay_apart():
    at = lambda h, m: datetime(2026, 12, 16, h, m, tzinfo=tz.utc)  # noqa: E731
    morning = _row('Whoop', 'w', 'weightlifting', at(7, 0), at(8, 0))
    later = _row('Oura', 'o', 'strength_training', at(11, 0), at(12, 0))
    assert len(workouts._group([morning, later])) == 2
    # Same device, overlapping: two sessions, never one.
    twin = _row('Whoop', 'w2', 'running', at(7, 10), at(7, 50))
    assert len(workouts._group([morning, twin])) == 2


def _at(h, m):
    return datetime(2026, 12, 16, h, m, tzinfo=tz.utc)


def test_a_device_that_recorded_a_session_in_pieces_is_merged_whole():
    rows = [
        _row('Oura', 'o', 'padel', _at(10, 0), _at(11, 30)),
        _row('Whoop', 'w1', 'paddle_tennis', _at(10, 0), _at(10, 35)),
        _row('Whoop', 'w2', 'padel', _at(11, 0), _at(11, 20)),
        _row('Garmin', 'g', 'paddelball', _at(11, 0), _at(11, 20), active_energy_kcal=100.0),
    ]
    [group] = workouts._group(rows)
    merged = workouts._merged(group)
    # Garmin recorded only a part, so the longest recording still gives the times.
    assert (merged['source'], merged['duration_minutes']) == ('Oura', 90.0)
    assert sorted(s['source'] for s in merged['sources']) == ['Garmin', 'Oura', 'Whoop']


def test_garmin_takes_precedence_over_a_shorter_recording():
    garmin = _row('Garmin', 'g', 'paddelball', _at(10, 0), _at(11, 30), title='Padel',
                  active_energy_kcal=400.0, max_heart_rate=140.0)
    whoop = _row('Whoop', 'w', 'padel', _at(10, 20), _at(11, 0), active_energy_kcal=500.0,
                 avg_heart_rate=110.0, max_heart_rate=160.0)
    [group] = workouts._group([whoop, garmin])
    merged = workouts._merged(group)
    assert (merged['source'], merged['activity_type'], merged['duration_minutes']) == ('Garmin', 'paddelball', 90.0)
    assert (merged['active_energy_kcal'], merged['max_heart_rate']) == (400.0, 140.0)
    assert merged['avg_heart_rate'] == 110.0          # Garmin had none


def test_garmin_takes_precedence_over_a_somewhat_longer_recording():
    garmin = _row('Garmin', 'g', 'padel', _at(10, 5), _at(11, 0), active_energy_kcal=300.0)
    oura = _row('Oura', 'o', 'tennis', _at(10, 0), _at(11, 10), active_energy_kcal=450.0)
    merged = workouts._merged(workouts._group([oura, garmin])[0])
    assert (merged['source'], merged['activity_type'], merged['active_energy_kcal']) == ('Garmin', 'padel', 300.0)
    assert merged['start'] == '2026-12-16T10:05:00Z'


def test_overlapping_recordings_of_one_device_stay_apart_under_a_longer_one():
    rows = [
        _row('Oura', 'o', 'padel', _at(10, 0), _at(12, 0)),
        _row('Whoop', 'w1', 'padel', _at(10, 0), _at(11, 0)),
        _row('Whoop', 'w2', 'running', _at(10, 30), _at(11, 30)),
    ]
    assert sorted(len(g) for g in workouts._group(rows)) == [1, 2]


def test_garmins_pieces_of_a_session_are_added_up():
    rows = [
        _row('Whoop', 'w', 'padel', _at(10, 0), _at(11, 30), active_energy_kcal=600.0),
        _row('Garmin', 'g1', 'padel', _at(10, 0), _at(10, 44), active_energy_kcal=300.0,
             avg_heart_rate=100.0, max_heart_rate=140.0),
        _row('Garmin', 'g2', 'padel', _at(10, 46), _at(11, 30), active_energy_kcal=260.0,
             avg_heart_rate=120.0, max_heart_rate=150.0),
    ]
    [group] = workouts._group(rows)
    merged = workouts._merged(group)
    assert (merged['id'], merged['duration_minutes']) == ('Garmin:g1', 88.0)
    assert (merged['start'], merged['end']) == ('2026-12-16T10:00:00Z', '2026-12-16T11:30:00Z')
    assert (merged['active_energy_kcal'], merged['avg_heart_rate'], merged['max_heart_rate']) == (560.0, 110.0, 150.0)


def test_two_different_garmin_activities_under_one_long_session_both_stay():
    rows = [
        _row('Oura', 'o', 'walking', _at(10, 0), _at(13, 0)),
        _row('Garmin', 'g1', 'running', _at(10, 0), _at(11, 35), active_energy_kcal=800.0),
        _row('Garmin', 'g2', 'strength_training', _at(12, 0), _at(12, 45), active_energy_kcal=300.0),
    ]
    assert sorted(len(g) for g in workouts._group(rows)) == [1, 2]


def test_a_short_piece_does_not_name_the_session():
    rows = [
        _row('Oura', 'o', 'padel', _at(10, 0), _at(11, 30), active_energy_kcal=600.0),
        _row('Whoop', 'w', 'running', _at(10, 0), _at(10, 10), active_energy_kcal=50.0, avg_heart_rate=100.0),
    ]
    assert workouts._merged(workouts._group(rows)[0])['activity_type'] == 'padel'


@pytest.mark.django_db
def test_a_workout_saved_to_the_health_store_twice_is_listed_once():
    person = Person.objects.create(person_id=990_042)
    start, end = (datetime(2026, 12, 29, h, m, tzinfo=tz.utc) for h, m in ((12, 43), (13, 30)))
    for source, ext in (('Apple', 'first-save'), ('Oura', 'ring'), ('Apple', 'second-save')):
        workouts.store(person, [workouts.WorkoutDraft(source, ext, 'walking', start, end, distance_km=3.2)])

    [listed] = workouts.listing(person, now=end)['workouts']

    assert [s['source'] for s in listed['sources']] == ['Apple', 'Oura']
    assert listed['distance_km'] == 3.2
    assert WearableWorkout.objects.filter(person=person).count() == 3  # nothing is deleted


def test_the_copy_with_the_most_figures_stands_and_different_recordings_stay():
    bare = _row('Apple', 'a', 'walking', _at(12, 0), _at(13, 0))
    full = _row('Apple', 'b', 'walking', _at(12, 0), _at(13, 0), avg_heart_rate=100.0)
    other_activity = _row('Apple', 'c', 'running', _at(12, 0), _at(13, 0))
    later_end = _row('Apple', 'd', 'walking', _at(12, 0), _at(13, 1))
    kept = workouts._without_copies([full, bare, other_activity, later_end])
    assert [w.external_id for w in kept] == ['b', 'c', 'd']
