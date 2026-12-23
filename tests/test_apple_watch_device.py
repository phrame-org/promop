"""The Apple Watch as a device of its own (#3390).

A watch reaches the server only inside an iPhone's sync, and Apple Health is a
store that gives way to a connected device (#3388). The records the watch
itself wrote are told apart here, counted for the watch and filed under its
own codes. What a sync then writes, and to whom, is in
``patient_portal.tests.OpenWearablesEndpointTest``.
"""
import pytest

from omop_core.management.commands import seed_wearable_device_mappings as seed
from omop_core.services import open_wearables as ow, wearable_rows
from omop_core.services.mappings import APPLE_WATCH_METRICS
from omop_core.services.source_vocabularies import (
    WEARABLE_DEVICE_VOCABULARIES, WEARABLE_DIRECT_DEVICE_VOCABULARIES, WEARABLE_SOURCE_VOCABULARIES,
)
from omop_core.services.wearable_parsers import apple_metric_codes
from tests.test_open_wearables import read, record

HK = 'HKQuantityTypeIdentifier'
WATCH = {'appId': 'com.apple.health.5F1E', 'name': "Pat's Apple Watch", 'deviceModel': 'Watch7,3',
         'deviceType': 'watch'}


@pytest.mark.parametrize('source, watch', [
    (WATCH, True),
    # Either of the two things the SDK says about the hardware is enough.
    ({'appId': 'com.apple.health.5F1E', 'deviceType': 'watch'}, True),
    ({'appId': 'com.apple.health.5F1E', 'deviceModel': 'Watch6,18', 'deviceType': None}, True),
    ({'appId': ' COM.APPLE.Health ', 'deviceType': ' Watch '}, True),
    # The phone, and what other apps wrote, on whatever hardware.
    ({'appId': 'com.apple.health.9C2A', 'name': "Pat's iPhone", 'deviceModel': 'iPhone16,1',
      'deviceType': 'phone'}, False),
    ({'appId': 'com.ouraring.oura', 'name': 'Oura', 'deviceType': 'phone'}, False),
    ({**WATCH, 'appId': 'com.example.runner'}, False),
    # A name is the wearer's to choose: it is never what says "watch".
    ({'appId': 'com.apple.health.5F1E', 'name': "Pat's Apple Watch"}, False),
    ({'name': 'Apple Watch', 'deviceType': 'watch'}, False),
    ({'appId': 7, 'deviceType': 'watch'}, False),
    ({'appId': 'com.apple.health', 'deviceType': 7, 'deviceModel': ['Watch7,3']}, False),
    ('Apple Watch', False),
    (None, False),
])
def test_a_record_is_the_watchs_when_apples_own_source_names_watch_hardware(source, watch):
    more = {} if source is None else {'source': source}
    batch = read([record(value=500, **more)])
    assert [r.watch for r in batch.readings] == [watch]


def test_the_watchs_part_of_a_batch_is_its_own_records_of_what_a_watch_measures():
    phone = {'appId': 'com.apple.health.9C2A', 'deviceType': 'phone'}
    batch = read([
        record(value=1500, id='w1', source=WATCH),
        record(value=6000, id='p1', source=phone),
        record(HK + 'RestingHeartRate', 54, unit='bpm', id='w2', source=WATCH),
        # Weight and walking speed come from a scale and the phone, whatever the record names.
        record(HK + 'BodyMass', 70, unit='kg', id='w3', source=WATCH),
        record(HK + 'WalkingSpeed', 1.2, unit='m/s', id='w4', source=WATCH),
    ])
    assert len(batch.readings) == 5
    readings, spans = ow.watch_part(batch)
    assert sorted((r.metric_key, r.value) for r in readings) == [('resting_hr', 54.0), ('steps', 1500.0)]
    assert spans == ()


def test_a_workout_recorded_on_the_watch_is_the_watchs_whichever_app_ran_it():
    def workout(sid, start, end, source):
        return {'id': sid, 'type': 'running', 'startDate': start, 'endDate': end, 'source': source,
                'values': [{'type': 'duration', 'value': 60, 'unit': 's'}]}
    batch = read(workouts=[
        workout('a', '2026-11-20T08:00:00Z', '2026-11-20T08:20:00Z', WATCH),
        # An app on the watch: its samples are its own, its session is the watch's.
        workout('b', '2026-11-20T17:00:00Z', '2026-11-20T18:00:00Z',
                {'appId': 'com.example.runner', 'deviceModel': 'Watch7,3', 'deviceType': 'watch'}),
        # Copied into Health from an app's own cloud, by the phone.
        workout('c', '2026-11-20T12:00:00Z', '2026-11-20T12:30:00Z',
                {'appId': 'com.example.runner', 'deviceModel': 'iPhone16,1', 'deviceType': 'phone'}),
    ])
    readings, _spans = ow.watch_part(batch)
    assert sorted((r.metric_key, r.value) for r in readings) == [
        ('workout_count', 1.0), ('workout_count', 1.0), ('workout_minutes', 20.0), ('workout_minutes', 60.0)]
    # A step sample from that app on the watch is still the app's.
    steps = read([record(value=900, source={'appId': 'com.example.runner', 'deviceType': 'watch'})])
    assert ow.watch_part(steps)[0] == []


def test_a_watch_code_names_its_metric_on_the_source_codes_tab():
    assert wearable_rows._metric_of('AppleWatch', 'watch_steps', {}, {}, {}) == 'steps'
    assert wearable_rows._metric_of('AppleWatch', 'watch_sleep_rem_duration', {}, {}, {}) == 'sleep_rem_duration'


def test_walking_heart_rate_is_not_the_watchs_because_no_sync_sends_it():
    assert 'walking_hr_avg' not in APPLE_WATCH_METRICS
    assert 'watch_walking_hr_avg' not in {metric[0] for metric in seed.WATCH_METRICS}


def test_a_nights_sleep_is_the_watchs_when_the_watch_recorded_it():
    def stage(name, start, end, source):
        return {'id': f'{name}-{start}', 'stage': name, 'startDate': start, 'endDate': end, 'source': source}
    batch = read(sleep=[
        stage('in_bed', '2026-11-19T22:00:00Z', '2026-11-20T06:00:00Z', {'appId': 'com.apple.health.9C2A',
                                                                         'deviceType': 'phone'}),
        stage('deep', '2026-11-19T23:00:00Z', '2026-11-20T02:00:00Z', WATCH),
        stage('awake', '2026-11-20T02:00:00Z', '2026-11-20T02:30:00Z', WATCH),
    ])
    readings, spans = ow.watch_part(batch)
    assert {r.metric_key for r in readings} <= APPLE_WATCH_METRICS and readings
    assert all(r.watch for r in readings)
    assert {span.kind for span in spans} == {'asleep', 'awake'}      # the phone's in-bed span is the phone's


def test_the_watch_is_a_connected_device_with_a_code_for_each_of_its_metrics():
    assert 'AppleWatch' in WEARABLE_SOURCE_VOCABULARIES
    assert 'AppleWatch' in WEARABLE_DEVICE_VOCABULARIES
    # Not a health store: Apple Health gives way to it (#3388).
    assert 'AppleWatch' in WEARABLE_DIRECT_DEVICE_VOCABULARIES
    assert wearable_rows.DEVICE_VOCABULARY[ow.WATCH] == 'AppleWatch'
    assert ow.WATCH in ow.HISTORY_LABELS
    # Every metric the watch is counted for is one the Apple reader can produce.
    assert APPLE_WATCH_METRICS <= set(apple_metric_codes())


def test_each_watch_code_is_seeded_as_the_twin_of_the_apple_row_for_its_metric():
    apple = {}
    for vocabulary, metrics, _origin, categories, classes, _keys, status in seed.device_seed_sets():
        if vocabulary == 'Apple':
            for metric in metrics:
                apple[metric[6]] = (metric[2:6], categories[metric[0]], classes[metric[0]],
                                    seed.seeded_status('Apple', metric[0], status))
    seeded = {}
    for vocabulary, metrics, origin, categories, classes, keys, status in seed.device_seed_sets():
        if vocabulary == 'AppleWatch':
            assert origin == 'phrame-wearables-watch'
            for metric in metrics:
                code, key = metric[0], metric[6]
                assert code == wearable_rows.WATCH_CODE_PREFIX + key == 'watch_' + key
                assert keys[code] == key and code not in seeded
                seeded[code] = key
                # The same destination, unit and domain, category, measure class and status.
                assert (metric[2:6], categories[code], classes[code],
                        seed.seeded_status('AppleWatch', code, status)) == apple[key], code
    assert set(seeded.values()) == APPLE_WATCH_METRICS
    # Steps and the rest of the proven Apple rows are approved; what nobody has reviewed is not.
    statuses = {metric[0]: status for vocabulary, metrics, *_rest, status in seed.device_seed_sets()
                if vocabulary == 'AppleWatch' for metric in metrics}
    assert statuses['watch_steps'] == 'approved' and statuses['watch_hrv_rmssd'] == 'proposed'
    # A clinical row keeps 50 characters of its code.
    assert all(len(code) <= 50 for code in seeded)


@pytest.mark.django_db
def test_the_watchs_codes_resolve_like_any_devices():
    codes = wearable_rows.device_codes(ow.WATCH, ['steps', 'resting_hr', 'body_mass'])
    assert {key: code.source_code for key, code in codes.items()} == {
        'steps': 'watch_steps', 'resting_hr': 'watch_resting_hr', 'body_mass': 'watch_body_mass'}
    assert {code.vocabulary for code in codes.values()} == {'AppleWatch'}
