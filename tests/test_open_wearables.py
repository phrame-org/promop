"""The Open Wearables SDK protocol, served without its server (#2810).

The credentials, the reading of a sync body and the running day totals. The
routes and what a sync writes to a patient's record are in
``patient_portal.tests.OpenWearablesEndpointTest``.
"""
import uuid
from datetime import date, datetime, timedelta, timezone as dt_timezone
from types import SimpleNamespace

import pytest
from django.utils import timezone

from omop_core.models import OpenWearablesConnection, OpenWearablesDay
from omop_core.services import open_wearables as ow
from omop_core.services.wearable_parsers import WearableSample
from tests.factories import PersonFactory

TODAY = date(2026, 11, 23)
STEPS = 'HKQuantityTypeIdentifierStepCount'


def record(kind=STEPS, value=100, start='2026-11-20T18:00:00Z', unit='count', **more):
    return {'id': more.pop('id', f'{kind}-{start}-{value}'), 'type': kind, 'startDate': start,
            'endDate': more.pop('end', start), 'value': value, 'unit': unit, **more}


def read(records=(), sleep=(), device=ow.APPLE, zone='', workouts=()):
    return ow.read_sync({'provider': 'apple', 'data': {
        'records': list(records), 'sleep': list(sleep), 'workouts': list(workouts)}},
        device, time_zone=zone, today=TODAY)


def values(batch):
    return [(r.metric_key, r.day.isoformat(), r.value) for r in batch.readings]


# ── Credentials ─────────────────────────────────────────────────────────────


def test_a_code_is_eight_unambiguous_characters_and_its_digest_is_not_the_code():
    code, digest = ow.new_code()
    assert len(code) == 8 and set(code) <= set(ow.CODE_ALPHABET)
    assert not set('01OI') & set(ow.CODE_ALPHABET)
    assert digest != code and len(digest) == 64
    assert ow.code_digest(code) == digest == ow.code_digest(f'  {code.lower()} ')


@pytest.mark.parametrize('value', ['', 'ABC', 'ABCDEFG0', 'ABCDEFGHJ', 'ABCD EFG', None, 12345678, ['A' * 8]])
def test_what_cannot_be_a_code_has_no_digest(value):
    assert ow.code_digest(value) is None


def test_a_codes_digest_needs_this_deployments_key(settings):
    code, digest = ow.new_code()
    settings.SECRET_KEY = 'another-deployment'
    assert ow.code_digest(code) != digest


def test_a_refresh_token_is_stored_as_a_digest_and_only_its_own_shape_has_one():
    token, digest = ow.new_refresh_token()
    assert token.startswith('owr_') and digest not in token and len(digest) == 64
    assert ow.refresh_digest(token) == digest
    for other in ('', 'owr_short', token[4:], None, 7, token + '\n'):
        assert ow.refresh_digest(other) is None


def device(user_id=None, pk=7):
    return SimpleNamespace(pk=pk, connection=SimpleNamespace(user_id=user_id or uuid.uuid4()))


def test_an_access_token_names_its_phone_and_user_and_nothing_else_reads_as_one(settings):
    phone = device()
    token = ow.access_token(phone)
    assert ow.read_access_token(token) == (phone.connection.user_id, 7)
    for other in ('', 'x' * 30, token[:-2], token + 'A', None, 5):
        assert ow.read_access_token(other) is None
    settings.SECRET_KEY = 'another-deployment'
    assert ow.read_access_token(token) is None


def test_an_access_token_stops_working_after_an_hour(monkeypatch):
    token = ow.access_token(device())
    assert ow.ACCESS_TOKEN_SECONDS == 3600
    monkeypatch.setattr(ow, 'ACCESS_TOKEN_SECONDS', -1)
    assert ow.read_access_token(token) is None


@pytest.mark.parametrize('name, kept', [
    ('America/Denver', 'America/Denver'), ('UTC', 'UTC'), ('Mars/Olympus', ''),
    ('../../etc/passwd', ''), ('', ''), (None, ''), (5, ''), ('A' * 65, ''),
])
def test_a_time_zone_is_kept_only_when_it_is_one(name, kept):
    assert ow.clean_time_zone(name) == kept


def test_it_is_on_unless_the_deployment_switches_it_off(settings):
    assert ow.enabled()
    settings.OPEN_WEARABLES_SYNC_ENABLED = False
    assert not ow.enabled()


# ── Reading a sync body ─────────────────────────────────────────────────────


def test_healthkit_records_are_read_by_their_identifier():
    batch = read([
        record(STEPS, 1200),
        record('HKQuantityTypeIdentifierRestingHeartRate', 58, unit='bpm'),
        record('HKQuantityTypeIdentifierHeartRateVariabilitySDNN', 44, unit='ms'),
        record('HKQuantityTypeIdentifierVO2Max', 41.5, unit='mL/kg/min'),
    ])
    assert values(batch) == [
        ('steps', '2026-11-20', 1200.0), ('resting_hr', '2026-11-20', 58.0),
        ('hrv_sdnn', '2026-11-20', 44.0), ('vo2_max', '2026-11-20', 41.5),
    ]
    assert batch.rejected == 0 and batch.unrecognized == []
    assert batch.newest == datetime(2026, 11, 20, 18, 0, tzinfo=dt_timezone.utc)


def test_health_connect_records_are_read_by_the_android_sdks_names():
    batch = read([
        record('STEP_COUNT', 900),
        record('HEART_RATE_VARIABILITY', 38, unit='ms'),
        record('WEIGHT', 70.5, unit='kg'),
        record('ACTIVE_CALORIES_BURNED', 410, unit='kcal'),
        record(STEPS, 5),                       # an iPhone's name means nothing here
        # Walking, running and cycling together: not the walking-and-running metric.
        record('DISTANCE', 2500, unit='m'),
    ], device=ow.ANDROID)
    assert values(batch) == [
        ('steps', '2026-11-20', 900.0),
        # Health Connect's HRV is RMSSD, never SDNN (#438).
        ('hrv_rmssd', '2026-11-20', 38.0),
        ('body_mass', '2026-11-20', 70.5),
        ('active_energy', '2026-11-20', 410.0),
    ]
    assert batch.unrecognized == ['DISTANCE', STEPS]


@pytest.mark.parametrize('start, end', [
    ('0001-01-01T00:00:00Z', '0001-01-01T00:00:00Z'),      # HealthKit's distant past
    ('9999-12-31T23:59:59Z', '9999-12-31T23:59:59Z'),
    ('4001-01-01T00:00:00Z', '4001-01-01T00:00:00Z'),      # ... and distant future
])
def test_a_date_no_calendar_can_hold_rejects_its_record_and_not_the_batch(start, end):
    for zone in ('', 'America/New_York', 'Asia/Tokyo'):
        batch = read([record(start=start, end=end), record(STEPS, 7, id='fine')],
                     sleep=[stage('deep', start, end, sid='s')], zone=zone)
        assert [r.value for r in batch.readings] == [7.0], zone
        assert batch.rejected == 2, zone


def test_an_end_date_in_the_distant_future_does_not_become_how_far_the_sync_has_got():
    batch = read([record(STEPS, 5, start='2026-11-20T18:00:00Z', end='4001-01-01T00:00:00Z')])
    assert [r.value for r in batch.readings] == [5.0]
    assert batch.newest is None
    both = read([record(STEPS, 5, start='2026-11-20T18:00:00Z', end='4001-01-01T00:00:00Z', id='far'),
                 record(STEPS, 6, start='2026-11-21T09:00:00Z', id='near')])
    assert both.newest == datetime(2026, 11, 21, 9, 0, tzinfo=dt_timezone.utc)


def test_an_id_that_is_not_valid_unicode_is_still_an_id():
    batch = read([record(STEPS, 5, id='\ud83d'), record(STEPS, 6, id='\ud83d')])
    assert len(batch.readings) == 2 and batch.readings[0].key == batch.readings[1].key
    assert batch.rejected == 0


def test_something_unforeseen_in_one_record_costs_that_record_only(monkeypatch):
    real = ow._Reader._key

    def explode(self, record, *args):
        if record.get('id') == 'boom':
            raise RuntimeError('unforeseen')
        return real(self, record, *args)

    monkeypatch.setattr(ow._Reader, '_key', explode)
    batch = read([record(STEPS, 1, id='a'), record(STEPS, 2, id='boom'), record(STEPS, 3, id='c')])
    assert [r.value for r in batch.readings] == [1.0, 3.0] and batch.rejected == 1


@pytest.mark.parametrize('kind, value, unit, stored', [
    ('HKQuantityTypeIdentifierDistanceWalkingRunning', 1500, 'm', 1.5),
    ('HKQuantityTypeIdentifierDistanceWalkingRunning', 2, 'mi', 3.218688),
    ('HKQuantityTypeIdentifierWalkingSpeed', 1.2, 'm/s', 4.32),
    ('HKQuantityTypeIdentifierWalkingStepLength', 0.7, 'm', 70.0),
    ('HKQuantityTypeIdentifierActiveEnergyBurned', 300, 'Cal', 300.0),
    ('HKQuantityTypeIdentifierActiveEnergyBurned', 300, 'kcal', 300.0),
    ('HKQuantityTypeIdentifierBodyMass', 154, 'lb', 69.85322498),
    ('HKQuantityTypeIdentifierAppleExerciseTime', 1800, 's', 30.0),
])
def test_a_metric_with_more_than_one_unit_is_converted(kind, value, unit, stored):
    [reading] = read([record(kind, value, unit=unit)]).readings
    assert reading.value == pytest.approx(stored)


@pytest.mark.parametrize('unit', ['furlong', 'cal', 'KM', '', None, 5])
def test_an_unknown_unit_is_refused_not_guessed(unit):
    batch = read([record('HKQuantityTypeIdentifierDistanceWalkingRunning', 3, unit=unit)])
    assert batch.readings == [] and batch.rejected == 1


def test_a_fraction_is_a_percentage_and_a_percentage_stays_one():
    batch = read([
        record('HKQuantityTypeIdentifierOxygenSaturation', 0.97, unit='%', id='a'),
        record('HKQuantityTypeIdentifierOxygenSaturation', 96, unit='%', id='b'),
        record('HKQuantityTypeIdentifierWalkingDoubleSupportPercentage', 0.28, unit='%', id='c'),
    ])
    assert [r.value for r in batch.readings] == pytest.approx([97.0, 96.0, 28.0])


def test_unread_types_are_named_and_counted_and_not_stored():
    batch = read([
        record('HKQuantityTypeIdentifierBloodGlucose', 99, unit='mg/dL'),
        record('HKQuantityTypeIdentifierBloodGlucose', 101, unit='mg/dL', id='g2'),
        record(None, 1), record('', 1), record(7, 1), record('odd\x00type\n' + 'x' * 200, 1),
    ])
    assert batch.readings == []
    assert '(no type)' in batch.unrecognized
    assert batch.unrecognized_counts['HKQuantityTypeIdentifierBloodGlucose'] == 2
    assert batch.unrecognized_counts['(no type)'] == 3
    assert all(len(name) <= 64 and name.isprintable() for name in batch.unrecognized)
    assert batch.rejected == 0


@pytest.mark.parametrize('change', [
    {'value': 'many'}, {'value': None}, {'value': True}, {'value': float('inf')}, {'value': [1]},
    {'start': 'yesterday'}, {'start': None}, {'start': 20261120},
    {'start': '2013-12-31T12:00:00Z'},         # before HealthKit existed
    {'start': '2026-11-26T12:00:00Z'},         # further ahead than any zone
])
def test_a_record_without_a_usable_value_or_time_is_rejected(change):
    fields = {'kind': STEPS, 'value': 100, 'start': '2026-11-20T18:00:00Z', **change}
    batch = read([record(**fields)])
    assert batch.readings == [] and batch.rejected == 1


def test_things_that_are_not_records_are_rejected_and_the_rest_is_read():
    batch = read([record(STEPS, 10), 'text', 5, None, [], record(STEPS, 20, id='second')])
    assert [r.value for r in batch.readings] == [10.0, 20.0] and batch.rejected == 4


def test_the_day_is_where_the_person_was():
    late = '2026-11-21T05:30:00Z'       # 22:30 on the 20th in Denver
    assert values(read([record(start=late)])) == [('steps', '2026-11-21', 100.0)]
    assert values(read([record(start=late)], zone='America/Denver')) == [('steps', '2026-11-20', 100.0)]
    # The record's own offset, when HealthKit kept one, wins over the zone.
    assert values(read([record(start=late, zoneOffset='+09:00')], zone='America/Denver')) == [
        ('steps', '2026-11-21', 100.0)]
    assert values(read([record(start=late, zoneOffset='-0700')])) == [('steps', '2026-11-20', 100.0)]
    # Android writes UTC as "Z": an offset, not the absence of one.
    assert values(read([record(start=late, zoneOffset='Z')], zone='America/Denver')) == [
        ('steps', '2026-11-21', 100.0)]
    # An offset that is not one is no offset.
    assert values(read([record(start=late, zoneOffset='+25:00')], zone='America/Denver')) == [
        ('steps', '2026-11-20', 100.0)]
    assert values(read([record(start=late)], zone='Not/AZone')) == [('steps', '2026-11-21', 100.0)]


def test_tomorrow_in_a_later_zone_is_a_day_and_the_day_after_is_not():
    assert len(read([record(start='2026-11-24T02:00:00Z')]).readings) == 1
    assert read([record(start='2026-11-25T02:00:00Z')]).rejected == 1


def test_the_same_record_has_the_same_key_however_it_is_sent_again():
    one = read([record(STEPS, 100, id='HK-UUID-1')]).readings[0]
    again = read([record(STEPS, 100, id=' HK-UUID-1 ')]).readings[0]
    other = read([record(STEPS, 100, id='HK-UUID-2')]).readings[0]
    assert one.key == again.key != other.key and len(one.key) == 16
    # No id: the type, the times and the value stand in for it.
    plain = dict(kind=STEPS, value=100, start='2026-11-20T18:00:00Z')
    first = read([{**record(**plain), 'id': None}]).readings[0]
    same = read([{**record(**plain), 'id': ''}]).readings[0]
    later = read([{**record(**{**plain, 'start': '2026-11-20T18:05:00Z'}), 'id': None}]).readings[0]
    assert first.key == same.key != later.key


def stage(name, start, end, sid=None):
    return {'id': sid or f'{name}-{start}', 'stage': name, 'startDate': start, 'endDate': end}


def test_sleep_is_the_stages_asleep():
    batch = read(sleep=[
        stage('in_bed', '2026-11-20T04:00:00Z', '2026-11-20T12:00:00Z'),
        stage('sleeping', '2026-11-20T04:30:00Z', '2026-11-20T06:00:00Z'),
        stage('LIGHT', '2026-11-20T06:00:00Z', '2026-11-20T08:00:00Z'),
        stage('awake', '2026-11-20T08:00:00Z', '2026-11-20T08:20:00Z'),
        stage('deep', '2026-11-20T08:20:00Z', '2026-11-20T09:20:00Z'),
        stage('rem', '2026-11-20T09:20:00Z', '2026-11-20T10:05:00Z'),
        stage('unknown', '2026-11-20T10:05:00Z', '2026-11-20T10:30:00Z'),
    ])
    totals = [r for r in batch.readings if r.metric_key == 'sleep_duration']
    assert len(totals) == 4
    assert sum(r.value for r in totals) == pytest.approx(5.25)
    stages = {r.metric_key: r.value for r in batch.readings if r.metric_key != 'sleep_duration'}
    assert stages == pytest.approx({'sleep_light_duration': 2.0, 'sleep_deep_duration': 1.0,
                                    'sleep_rem_duration': 0.75})
    assert batch.rejected == 0


@pytest.mark.parametrize('start, end', [
    ('2026-11-20T08:00:00Z', '2026-11-20T08:00:00Z'), ('2026-11-20T08:00:00Z', '2026-11-20T07:00:00Z'),
    ('2026-11-20T08:00:00Z', '2026-11-22T08:00:00Z'), ('2026-11-20T08:00:00Z', None), (None, None),
])
def test_a_sleep_stage_with_no_believable_length_is_rejected(start, end):
    batch = read(sleep=[stage('deep', start, end, sid='s')])
    assert batch.readings == [] and batch.rejected == 1


def test_only_what_is_read_counts_towards_the_limit(monkeypatch):
    """The SDK sends a refused batch again unchanged, so nothing it skips may refuse one."""
    monkeypatch.setattr(ow, 'MAX_ITEMS', 2)
    skipped = [record('HKQuantityTypeIdentifierBloodGlucose', 70 + i, unit='mg/dL', id=f'hr{i}') for i in range(50)]
    batch = read([record(STEPS, 1, id='a'), *skipped, record(STEPS, 2, id='b')],
                 sleep=[stage('awake', '2026-11-20T08:00:00Z', '2026-11-20T08:20:00Z')] * 20,
                 workouts=[{'type': 'RUNNING'}] * 20)
    assert [r.value for r in batch.readings] == [1.0, 2.0]
    with pytest.raises(ow.SyncError) as error:
        read([record(STEPS, i, id=f's{i}') for i in range(3)])
    assert error.value.status == 413


@pytest.mark.parametrize('body', [None, [], 'text', {}, {'data': None}, {'data': []}, {'provider': 'apple'}])
def test_a_body_with_no_data_object_is_refused(body):
    with pytest.raises(ow.SyncError) as error:
        ow.read_sync(body, ow.APPLE, today=TODAY)
    assert error.value.status == 400


@pytest.mark.parametrize('name', ['records', 'sleep'])
def test_a_data_field_that_is_not_a_list_is_refused(name):
    with pytest.raises(ow.SyncError):
        ow.read_sync({'data': {name: {'not': 'a list'}}}, ow.APPLE, today=TODAY)


def test_an_empty_sync_reads_as_nothing():
    batch = read()
    assert batch.readings == [] and batch.newest is None


def test_every_provider_the_sdk_names_is_read():
    # The Android SDK reads one store, and on a Galaxy phone that is Samsung
    # Health unless the app chose otherwise: discarding it would look connected
    # and store nothing.
    assert ow.PROVIDER_DEVICE == {'apple': 'apple', 'health_connect': 'android', 'google': 'android',
                                  'samsung': 'android'}
    assert ow.PROVIDER_SLUGS['google'] == 'health_connect'
    assert set(ow.PROVIDER_SLUGS) == set(ow.PROVIDER_DEVICE)
    assert all(len(device) <= 10 for device in ow.PROVIDER_DEVICE.values())    # WearableUpload.device_type


# ── Day totals ──────────────────────────────────────────────────────────────


@pytest.fixture
def connection(db):
    return OpenWearablesConnection.objects.create(person=PersonFactory(), user_id=uuid.uuid4())


def reading(metric='steps', day=date(2026, 11, 20), key='a', value=100.0, source=''):
    return ow.Reading(metric, day, key, value, source)


def test_a_days_readings_are_summed_or_averaged_as_the_export_parser_does(connection):
    applied = ow.apply_readings(connection, ow.APPLE, [
        reading(key='a', value=3000), reading(key='b', value=2500),
        reading('resting_hr', key='c', value=58), reading('resting_hr', key='d', value=61),
    ])
    assert applied.samples == [
        WearableSample('resting_hr', date(2026, 11, 20), 59.5),
        WearableSample('steps', date(2026, 11, 20), 5500.0),
    ]
    assert (applied.counted, applied.repeated, applied.late) == (4, 0, 0)


def test_the_same_steps_from_two_sources_are_one_days_steps_not_two(connection):
    """An iPhone, a watch and a ring writing into Health hold overlapping steps."""
    applied = ow.apply_readings(connection, ow.APPLE, [
        reading(key='w1', value=4000, source='watch'), reading(key='w2', value=6000, source='watch'),
        reading(key='p1', value=7000, source='phone'),
        reading(key='o1', value=9000, source='ring'), reading(key='o2', value=3000, source='ring')])
    # The largest single source stands: the watch's 10,000, the ring's 12,000 is larger.
    assert applied.samples == [WearableSample('steps', date(2026, 11, 20), 12000.0)]
    row = OpenWearablesDay.objects.get()
    assert row.by_source == {'watch': [10000.0, 2], 'phone': [7000.0, 1], 'ring': [12000.0, 2]}
    assert (row.total, row.count) == (29000.0, 5)       # everything counted, as before
    # Later records add to their own source only.
    later = ow.apply_readings(connection, ow.APPLE, [reading(key='w3', value=5000, source='watch')])
    assert later.samples == [WearableSample('steps', date(2026, 11, 20), 15000.0)]


def test_records_with_no_source_still_add_up(connection):
    ow.apply_readings(connection, ow.ANDROID, [reading(key='a', value=100), reading(key='b', value=50)])
    again = ow.apply_readings(connection, ow.ANDROID, [reading(key='c', value=25, source='')])
    assert again.samples[0].value == 175.0


def test_a_mean_still_takes_every_source(connection):
    applied = ow.apply_readings(connection, ow.APPLE, [
        reading('resting_hr', key='a', value=50, source='watch'),
        reading('resting_hr', key='b', value=60, source='ring')])
    assert applied.samples == [WearableSample('resting_hr', date(2026, 11, 20), 55.0)]


def test_a_day_counted_before_sources_were_kept_keeps_its_total(connection):
    OpenWearablesDay.objects.create(connection=connection, device_type=ow.APPLE, metric_key='steps',
                                    day=date(2026, 11, 20), total=9000.0, count=3, seen={'a': 9000.0})
    # Its records are repeats; a new source smaller than that total does not lower the day.
    applied = ow.apply_readings(connection, ow.APPLE, [reading(key='n', value=2000, source='watch')])
    assert applied.samples == [WearableSample('steps', date(2026, 11, 20), 9000.0)]
    assert OpenWearablesDay.objects.get().by_source == {'': [9000.0, 3], 'watch': [2000.0, 1]}


def test_the_record_says_who_wrote_it():
    batch = read([record(value=500, source={'appId': 'com.apple.health.ABC', 'name': "Lisa's Apple Watch"}),
                  record(value=700, id='b', start='2026-11-20T19:00:00Z'),
                  record(value=900, id='c', start='2026-11-20T20:00:00Z', source='not a dict')])
    assert [r.source for r in batch.readings] == ["com.apple.health.ABC|Lisa's Apple Watch", '', '']


def test_a_reading_is_counted_once_across_batches_and_within_one(connection):
    ow.apply_readings(connection, ow.APPLE, [reading(key='a', value=3000)])
    applied = ow.apply_readings(connection, ow.APPLE, [
        reading(key='a', value=3000), reading(key='b', value=500), reading(key='b', value=500)])
    assert applied.samples == [WearableSample('steps', date(2026, 11, 20), 3500.0)]
    assert (applied.counted, applied.repeated) == (1, 2)
    row = OpenWearablesDay.objects.get()
    assert (row.total, row.count, row.seen) == (3500.0, 2, {'a': 3000.0, 'b': 500.0})


def test_a_record_updated_in_place_moves_the_day_by_the_difference(connection):
    """Health Connect lets a writer update a record: the same id, a new value."""
    ow.apply_readings(connection, ow.ANDROID, [reading(key='bucket', value=1200), reading(key='other', value=300)])
    applied = ow.apply_readings(connection, ow.ANDROID, [reading(key='bucket', value=4100)])
    assert applied.samples == [WearableSample('steps', date(2026, 11, 20), 4400.0)]
    assert (applied.counted, applied.repeated) == (1, 0)
    row = OpenWearablesDay.objects.get()
    assert (row.total, row.count) == (4400.0, 2)
    # And for an averaged metric the count does not grow.
    ow.apply_readings(connection, ow.ANDROID, [reading('resting_hr', key='r', value=60)])
    mean = ow.apply_readings(connection, ow.ANDROID, [reading('resting_hr', key='r', value=64)])
    assert mean.samples == [WearableSample('resting_hr', date(2026, 11, 20), 64.0)]


def test_a_batch_of_nothing_new_changes_nothing(connection):
    ow.apply_readings(connection, ow.APPLE, [reading(key='a')])
    before = OpenWearablesDay.objects.get().updated_at
    applied = ow.apply_readings(connection, ow.APPLE, [reading(key='a')])
    assert applied.samples == [] and applied.repeated == 1
    assert OpenWearablesDay.objects.get().updated_at == before
    assert ow.apply_readings(connection, ow.APPLE, []).samples == []


def test_each_device_and_each_connection_keeps_its_own_days(connection, db):
    other = OpenWearablesConnection.objects.create(person=PersonFactory(), user_id=uuid.uuid4())
    ow.apply_readings(connection, ow.APPLE, [reading(key='a', value=100)])
    android = ow.apply_readings(connection, ow.ANDROID, [reading(key='a', value=40)])
    theirs = ow.apply_readings(other, ow.APPLE, [reading(key='a', value=7)])
    assert android.samples[0].value == 40.0 and theirs.samples[0].value == 7.0
    assert OpenWearablesDay.objects.count() == 3


def test_a_day_holds_only_so_many_records(connection, monkeypatch):
    monkeypatch.setattr(ow, 'MAX_SEEN_PER_DAY', 2)
    applied = ow.apply_readings(connection, ow.APPLE, [
        reading(key='a', value=1), reading(key='b', value=2), reading(key='c', value=4)])
    assert applied.samples[0].value == 3.0 and applied.late == 1


def test_a_day_nothing_arrives_for_is_closed_and_then_ignores_records(connection):
    now = timezone.now()
    ow.apply_readings(connection, ow.APPLE, [reading(key='a', value=3000)], now - ow.CLOSE_AFTER - timedelta(days=1))
    ow.apply_readings(connection, ow.APPLE, [reading(day=date(2026, 11, 22), key='z', value=10)], now)
    assert ow.close_idle_days(connection, now) == 1
    old = OpenWearablesDay.objects.get(day=date(2026, 11, 20))
    assert (old.closed, old.seen, old.total) == (True, {}, 3000.0)
    assert not OpenWearablesDay.objects.get(day=date(2026, 11, 22)).closed
    # A re-export after the keys are gone cannot be told from new data, so it is not counted.
    applied = ow.apply_readings(connection, ow.APPLE, [reading(key='a', value=3000), reading(key='n', value=5)], now)
    assert applied.samples == [] and applied.late == 2
    assert OpenWearablesDay.objects.get(day=date(2026, 11, 20)).total == 3000.0


def test_a_day_well_in_the_past_is_closed_a_day_after_its_records_stop(connection):
    """A backfill sends an old day together, so its keys are not kept for weeks."""
    now = timezone.now()
    today = now.date()
    for day, age in ((today - timedelta(days=30), timedelta(hours=30)),      # old and quiet: closed
                     (today - timedelta(days=30, hours=24), timedelta(hours=2)),   # old, still arriving
                     (today - timedelta(days=2), timedelta(hours=30))):      # recent: may still grow
        ow.apply_readings(connection, ow.APPLE, [reading(day=day, key=f'k{day}', value=1)], now - age)
    assert ow.close_idle_days(connection, now) == 1
    assert list(OpenWearablesDay.objects.filter(closed=True).values_list('day', flat=True)) == [
        today - timedelta(days=30)]
    # With no connection named, every connection's: the command for phones that never sync again.
    assert ow.close_idle_days(now=now + timedelta(days=60)) == 2


def test_the_query_count_does_not_grow_with_the_readings(connection, django_assert_max_num_queries):
    many = [reading(key=f'k{i}', day=date(2026, 11, 1) + timedelta(days=i % 20), value=1) for i in range(400)]
    with django_assert_max_num_queries(3):
        ow.apply_readings(connection, ow.APPLE, many)
    more = [reading(key=f'm{i}', day=date(2026, 11, 1) + timedelta(days=i % 20), value=1) for i in range(400)]
    with django_assert_max_num_queries(3):
        ow.apply_readings(connection, ow.APPLE, more)


def test_a_connection_re_pointed_during_the_read_writes_to_nobody(db, monkeypatch):
    """#3027: the person is read unlocked, so the connection is re-checked under its lock.

    The lock is taken after an unlocked person lookup; a re-point in between
    would otherwise write one patient's readings onto another patient's record.
    """
    from omop_core.models import OpenWearablesDevice
    from patient_portal.api import open_wearables as api_ow
    from patient_portal import locks

    owner = PersonFactory()
    other = PersonFactory()
    connection = OpenWearablesConnection.objects.create(person=owner, user_id=uuid.uuid4())
    device = OpenWearablesDevice.objects.create(
        connection=connection, refresh_hash='x' * 64,
        expires_at=timezone.now() + timedelta(days=1))
    batch = read(records=[record(value=100)], device=ow.APPLE)
    real_lock = locks.lock_patient_rows

    def re_point_then_lock(person):
        OpenWearablesConnection.objects.filter(pk=connection.pk).update(person=other)
        return real_lock(person)

    monkeypatch.setattr(locks, 'lock_patient_rows', re_point_then_lock)

    assert api_ow._ingest(device, 'apple', ow.APPLE, batch) == (None, None)
    assert not OpenWearablesDay.objects.exists()


# ── One source cannot count the same moment twice (#3394) ───────────────────

RING = 'com.example.ring|Ring'
T0 = 1795197600      # 2026-11-20T18:00:00Z


def timed(key, value, start=0, minutes=1, source=RING, metric='steps', day=date(2026, 11, 20)):
    """A record of *source* covering *minutes* from *start* minutes after ``T0``."""
    begin = T0 + int(start * 60)
    return ow.Reading(metric, day, key, float(value), source, start=begin, end=begin + int(minutes * 60))


def steps_of(applied):
    return [sample.value for sample in applied.samples if sample.metric_key == 'steps']


def kept(row):
    """The keys of the records a day keeps."""
    return sorted(key for key in row.seen if key != 'times')


def counting(row):
    """``{key: [start, end, tag]}`` of the records kept with their time, which count."""
    return {key: when for key, when in row.seen.get('times', {}).items() if len(when) == 3}


def replaced(row):
    """``{key: [tag]}`` of the records a later one of their source replaced."""
    return {key: when for key, when in row.seen.get('times', {}).items() if len(when) == 1}


def test_a_reading_carries_the_seconds_its_record_covers():
    batch = read(
        [record(value=40, start='2026-11-20T18:00:00Z', end='2026-11-20T18:01:00Z'),
         record(value=7, id='point', start='2026-11-20T18:05:00Z'),
         {**record(value=9, id='no-end', start='2026-11-20T18:06:00Z'), 'endDate': None},
         record(value=3, id='backwards', start='2026-11-20T18:07:00Z', end='2026-11-20T18:00:00Z')],
        sleep=[stage('deep', '2026-11-20T01:00:00Z', '2026-11-20T02:00:00Z')],
        workouts=[{'id': 'w', 'type': 'running', 'startDate': '2026-11-20T10:00:00Z',
                   'endDate': '2026-11-20T10:30:00Z'}])
    covered = {(r.metric_key, r.value): (r.start - T0, r.end - T0) for r in batch.readings}
    assert covered[('steps', 40.0)] == (0, 60)
    # No length, no end, or an end before the start: a point.
    assert covered[('steps', 7.0)] == (300, 300)
    assert covered[('steps', 9.0)] == (360, 360)
    assert covered[('steps', 3.0)] == (420, 420)
    night = T0 - 17 * 3600
    assert {(r.metric_key, r.start, r.end) for r in batch.readings if r.metric_key.startswith('sleep')} == {
        ('sleep_duration', night, night + 3600), ('sleep_deep_duration', night, night + 3600)}
    assert {(r.metric_key, r.end - r.start) for r in batch.readings if r.metric_key.startswith('workout')} == {
        ('workout_minutes', 1800), ('workout_count', 1800)}


def test_samples_a_source_deleted_and_wrote_again_are_counted_once(connection):
    """A ring's app rewrites its HealthKit samples as the ring syncs: new ids, the same minutes."""
    first = ow.apply_readings(connection, ow.APPLE, [timed('a1', 30, 0), timed('a2', 50, 1), timed('a3', 20, 2)])
    assert steps_of(first) == [100.0]
    again = ow.apply_readings(connection, ow.APPLE, [timed('b1', 30, 0), timed('b2', 50, 1), timed('b3', 20, 2)])
    assert (again.counted, again.repeated, again.late) == (3, 0, 0)
    # The day stands as it stood, so there is nothing to write again.
    assert again.samples == []
    row = OpenWearablesDay.objects.get()
    # What counts is what the source holds now: three records, a hundred steps.
    assert (row.total, row.count, row.by_source) == (100.0, 3, {RING: [100.0, 3]})
    tag = ow._source_tag(RING)
    assert counting(row) == {'b1': [T0, T0 + 60, tag], 'b2': [T0 + 60, T0 + 120, tag], 'b3': [T0 + 120, T0 + 180, tag]}
    # The replaced ones are kept, with whose they were, so that one sent again is known.
    assert replaced(row) == {'a1': [tag], 'a2': [tag], 'a3': [tag]}
    assert {key: row.seen[key] for key in kept(row)} == {
        'a1': 30.0, 'a2': 50.0, 'a3': 20.0, 'b1': 30.0, 'b2': 50.0, 'b3': 20.0}


def test_a_day_written_here_is_one_the_release_before_can_read(connection):
    """A rollback, or two releases serving during a deploy: a record's value is a plain number under its key."""
    ow.apply_readings(connection, ow.APPLE, [timed('a', 30, 0), timed('b', 5, 4), timed('w', 9, 0, source='watch')])
    ow.apply_readings(connection, ow.APPLE, [timed('c', 31, 0)])
    row = OpenWearablesDay.objects.get()
    assert {key: row.seen[key] for key in kept(row)} == {'a': 30.0, 'b': 5.0, 'c': 31.0, 'w': 9.0}
    assert set(row.seen) - set(kept(row)) == {'times'}
    # ``times`` is no record's key: a key is sixteen hex digits.
    assert len(read([record(value=1)]).readings[0].key) == 16

    # What that release does with a batch: known by key, added or moved by the difference, the rest kept.
    seen = dict(row.seen)
    for key, value in (('a', 30.0), ('c', 31.0), ('d', 7.0)):
        before = seen.get(key)
        assert before is None or isinstance(before, float)
        if before is None:
            row.total, row.count = row.total + value, row.count + 1
            row.by_source[RING] = [row.by_source[RING][0] + value, row.by_source[RING][1] + 1]
        seen[key] = value
    row.seen = seen
    row.save()
    # And this one reads the day on: 'd' has no time and counts by its id, as a day begun before times were kept.
    after = ow.apply_readings(connection, ow.APPLE, [timed('a', 30, 0), timed('d', 7, 9), timed('e', 2, 10)])
    assert (after.counted, after.repeated) == (1, 2) and steps_of(after) == [45.0]
    row = OpenWearablesDay.objects.get()
    assert (row.total, row.count, row.by_source[RING]) == (54.0, 5, [45.0, 4])
    assert sorted(counting(row)) == ['b', 'c', 'e', 'w'] and sorted(replaced(row)) == ['a']


def test_a_day_that_stands_as_it_stood_is_not_written_again(connection):
    ow.apply_readings(connection, ow.APPLE, [timed('a', 30, 0), timed('w', 40, 0, source='watch')])
    # Written again as it was: counted, kept, and nothing to store.
    same = ow.apply_readings(connection, ow.APPLE, [timed('b', 30, 0)])
    assert (same.counted, same.samples) == (1, [])
    assert sorted(replaced(OpenWearablesDay.objects.get())) == ['a']
    # A smaller source that grows leaves the day's value where it was, and is still passed on, as before.
    more = ow.apply_readings(connection, ow.APPLE, [timed('c', 5, 1)])
    assert steps_of(more) == [40.0]
    # A rewrite at another value moves the source and so the day.
    other = ow.apply_readings(connection, ow.APPLE, [timed('d', 50, 0)])
    assert steps_of(other) == [55.0]


def test_a_day_rewritten_at_every_sync_is_the_days_own_total(connection):
    """What was seen: a trailing window written again each time, the day five times over by id."""
    minutes = {minute: 10 + minute % 7 for minute in range(120)}
    for sync, upto in enumerate((30, 60, 90, 120)):
        # Each sync writes the last forty minutes again and the new ones for the first time.
        window = [timed(f's{sync}-{minute}', minutes[minute], minute) for minute in range(max(0, upto - 40), upto)]
        applied = ow.apply_readings(connection, ow.APPLE, window)
        assert steps_of(applied) == [float(sum(minutes[m] for m in range(upto)))]
    row = OpenWearablesDay.objects.get()
    assert (row.count, row.by_source[RING]) == (120, [float(sum(minutes.values())), 120])


def test_a_rewrite_at_other_values_or_other_bounds_stands(connection):
    ow.apply_readings(connection, ow.APPLE, [timed('a', 40, 0, minutes=3), timed('b', 25, 3)])
    # The first three minutes again, now as five: the newer record stands and takes both.
    grown = ow.apply_readings(connection, ow.APPLE, [timed('c', 90, 0, minutes=5)])
    assert steps_of(grown) == [90.0]
    # And cut into single minutes: the first piece takes the long record's place, the rest add.
    pieces = ow.apply_readings(connection, ow.APPLE, [timed(f'p{m}', 20, m) for m in range(5)])
    assert steps_of(pieces) == [100.0]
    assert OpenWearablesDay.objects.get().count == 5


def test_records_that_follow_one_another_all_count(connection):
    applied = ow.apply_readings(connection, ow.APPLE, [
        timed('a', 10, 0), timed('b', 20, 1), timed('c', 30, 2),            # each ends as the next begins
        timed('point', 5, 3, minutes=0), timed('d', 40, 3),                 # a point at a record's first second
        timed('later', 7, 9, minutes=0)])
    assert steps_of(applied) == [112.0]
    # The same point again under a new id replaces it; a point inside a record replaces the record.
    again = ow.apply_readings(connection, ow.APPLE, [timed('point2', 6, 3, minutes=0)])
    assert steps_of(again) == [113.0]
    inside = ow.apply_readings(connection, ow.APPLE, [timed('mid', 1, 3.5, minutes=0)])
    assert steps_of(inside) == [74.0]


def test_only_the_same_source_is_replaced(connection):
    """The iPhone and the watch hold the same minutes; ``day_value`` picks between them."""
    applied = ow.apply_readings(connection, ow.APPLE, [
        timed('r', 30, 0), timed('w', 28, 0, source='watch'), timed('p', 25, 0, source='phone')])
    assert steps_of(applied) == [30.0]
    assert OpenWearablesDay.objects.get().by_source == {RING: [30.0, 1], 'watch': [28.0, 1], 'phone': [25.0, 1]}
    again = ow.apply_readings(connection, ow.APPLE, [timed('w2', 35, 0, source='watch')])
    assert steps_of(again) == [35.0]
    row = OpenWearablesDay.objects.get()
    assert row.by_source == {RING: [30.0, 1], 'watch': [35.0, 1], 'phone': [25.0, 1]}
    assert (row.total, row.count) == (90.0, 3)


def test_records_that_name_no_source_overlap_and_still_add_up(connection):
    """Health Connect records with no writer are every app's together: nothing says which replaced which."""
    applied = ow.apply_readings(connection, ow.ANDROID, [
        timed('a', 100, 0, minutes=15, source=''), timed('b', 20, 5, source=''), timed('c', 100, 0, minutes=15, source='')])
    assert steps_of(applied) == [220.0]
    assert OpenWearablesDay.objects.get().seen == {'a': 100.0, 'b': 20.0, 'c': 100.0}


def test_an_averaged_metric_takes_every_record_whatever_time_it_covers(connection):
    applied = ow.apply_readings(connection, ow.APPLE, [
        timed('a', 50, 0, metric='resting_hr'), timed('b', 60, 0, metric='resting_hr')])
    assert applied.samples == [WearableSample('resting_hr', date(2026, 11, 20), 55.0)]
    assert OpenWearablesDay.objects.get().seen == {'a': 50.0, 'b': 60.0}


def test_a_replaced_record_sent_again_changes_nothing(connection):
    """A batch that arrives out of turn, after the one that replaced its records."""
    ow.apply_readings(connection, ow.APPLE, [timed('old', 30, 0), timed('kept', 5, 4)])
    ow.apply_readings(connection, ow.APPLE, [timed('new', 32, 0)])
    before = OpenWearablesDay.objects.get().updated_at
    applied = ow.apply_readings(connection, ow.APPLE, [timed('old', 30, 0), timed('kept', 5, 4), timed('new', 32, 0)])
    assert applied.samples == [] and (applied.counted, applied.repeated) == (0, 3)
    row = OpenWearablesDay.objects.get()
    assert (row.total, row.count, row.updated_at) == (37.0, 2, before)


def test_a_timed_record_updated_in_place_moves_the_day_by_the_difference(connection):
    """Health Connect: the same id, a bucket that grew."""
    ow.apply_readings(connection, ow.ANDROID, [timed('bucket', 1200, 0, minutes=5), timed('other', 300, 10)])
    applied = ow.apply_readings(connection, ow.ANDROID, [timed('bucket', 4100, 0, minutes=8)])
    assert steps_of(applied) == [4400.0]
    assert (applied.counted, applied.repeated) == (1, 0)
    row = OpenWearablesDay.objects.get()
    assert (row.total, row.count, row.by_source) == (4400.0, 2, {RING: [4400.0, 2]})
    # Grown over the record after it, it takes that one's place as any newer record would.
    over = ow.apply_readings(connection, ow.ANDROID, [timed('bucket', 4500, 0, minutes=12)])
    assert steps_of(over) == [4500.0]


def test_a_day_begun_before_times_were_kept_keeps_what_it_counted(connection):
    """Its records hold no time, so they cannot be replaced; newer ones are, among themselves."""
    OpenWearablesDay.objects.create(
        connection=connection, device_type=ow.APPLE, metric_key='steps', day=date(2026, 11, 20),
        total=60.0, count=2, seen={'x': 30.0, 'y': 30.0}, by_source={RING: [60.0, 2]})
    assert ow.apply_readings(connection, ow.APPLE, [timed('x', 30, 0)]).repeated == 1
    first = ow.apply_readings(connection, ow.APPLE, [timed('z1', 30, 0)])
    assert steps_of(first) == [90.0]
    again = ow.apply_readings(connection, ow.APPLE, [timed('z2', 30, 0)])
    assert (again.counted, again.samples) == (1, [])
    row = OpenWearablesDay.objects.get()
    assert row.by_source == {RING: [90.0, 3]}
    assert (sorted(counting(row)), sorted(replaced(row))) == (['z2'], ['z1'])


def test_at_the_limit_replaced_records_are_forgotten_to_make_room(connection, monkeypatch):
    monkeypatch.setattr(ow, 'MAX_SEEN_PER_DAY', 4)
    ow.apply_readings(connection, ow.APPLE, [timed('a1', 10, 0), timed('a2', 10, 1)])
    ow.apply_readings(connection, ow.APPLE, [timed('b1', 10, 0), timed('b2', 10, 1)])
    assert kept(OpenWearablesDay.objects.get()) == ['a1', 'a2', 'b1', 'b2']
    applied = ow.apply_readings(connection, ow.APPLE, [timed('c', 5, 2), timed('d', 5, 3), timed('e', 5, 4)])
    assert steps_of(applied) == [30.0] and (applied.counted, applied.late) == (2, 1)
    row = OpenWearablesDay.objects.get()
    assert kept(row) == ['b1', 'b2', 'c', 'd'] and replaced(row) == {}
    # The day is full: a forgotten record sent again takes its minute back, in place
    # of the one that replaced it. The same time once, never twice.
    back = ow.apply_readings(connection, ow.APPLE, [timed('a1', 10, 0)])
    row = OpenWearablesDay.objects.get()
    assert (back.counted, back.late, row.total, row.count) == (1, 0, 30.0, 4)
    assert kept(row) == sorted(counting(row)) == ['a1', 'b2', 'c', 'd']


def test_a_forgotten_record_sent_again_takes_its_time_back_and_is_not_added(connection, monkeypatch):
    monkeypatch.setattr(ow, 'MAX_SEEN_PER_DAY', 3)
    ow.apply_readings(connection, ow.APPLE, [timed('old', 30, 0)])
    ow.apply_readings(connection, ow.APPLE, [timed('new', 32, 0), timed('b', 1, 1)])
    ow.apply_readings(connection, ow.APPLE, [timed('c', 1, 2)])         # room made: 'old' is forgotten
    monkeypatch.setattr(ow, 'MAX_SEEN_PER_DAY', 10)
    back = ow.apply_readings(connection, ow.APPLE, [timed('old', 30, 0)])
    assert steps_of(back) == [32.0]
    row = OpenWearablesDay.objects.get()
    assert (row.total, row.count) == (32.0, 3)
    assert sorted(replaced(row)) == ['new']


def test_a_closed_day_ignores_a_rewrite(connection):
    now = timezone.now()
    ow.apply_readings(connection, ow.APPLE, [timed('a', 30, 0)], now - ow.CLOSE_AFTER - timedelta(days=1))
    assert ow.close_idle_days(connection, now) == 1
    applied = ow.apply_readings(connection, ow.APPLE, [timed('b', 99, 0)], now)
    assert applied.samples == [] and applied.late == 1
    assert OpenWearablesDay.objects.get().total == 30.0


def test_sleep_and_workouts_a_source_wrote_again_are_one_night_and_one_session(connection):
    night = [stage('deep', '2026-11-20T01:00:00Z', '2026-11-20T02:00:00Z'),
             stage('light', '2026-11-20T02:00:00Z', '2026-11-20T04:30:00Z')]
    run = {'type': 'running', 'startDate': '2026-11-20T10:00:00Z', 'endDate': '2026-11-20T10:30:00Z'}
    source = {'appId': 'com.example.ring', 'name': 'Ring'}

    def body(version):
        return read(sleep=[{**part, 'id': f'{version}-{index}', 'source': source} for index, part in enumerate(night)],
                    workouts=[{**run, 'id': f'{version}-run', 'source': source}])

    first = ow.apply_readings(connection, ow.APPLE, body('first').readings)
    values = {'sleep_duration': 3.5, 'sleep_deep_duration': 1.0, 'sleep_light_duration': 2.5,
              'workout_minutes': 30.0, 'workout_count': 1.0}
    assert {sample.metric_key: sample.value for sample in first.samples} == values
    again = ow.apply_readings(connection, ow.APPLE, body('second').readings)
    assert (again.counted, again.samples) == (6, [])
    assert {row.metric_key: round(ow.day_value(row.metric_key, row), 2)
            for row in OpenWearablesDay.objects.all()} == values


def test_an_end_in_the_distant_future_covers_a_day_and_no_more():
    """Unbounded, it would cover and so replace everything its source wrote after it."""
    forever = read([record(value=1, start='2026-11-20T18:00:00Z', end='4001-01-01T00:00:00Z')]).readings[0]
    assert (forever.start, forever.end) == (T0, T0 + 86400)


def test_a_source_name_keeps_nothing_a_json_column_cannot_hold(connection):
    batch = read([record(value=5, end='2026-11-20T18:01:00Z',
                         source={'appId': 'com.example\x00.ring', 'name': 'Ring\ud800 One'})])
    assert batch.readings[0].source == 'com.example.ring|Ring One'
    assert ow.apply_readings(connection, ow.APPLE, batch.readings).counted == 1
    # Anything else stays: the name is how a source is known from one batch to the next.
    spaced = read([record(value=5, source={'appId': 'a', 'name': 'Lisa\u2019s Apple\u00a0Watch'})])
    assert spaced.readings[0].source == 'a|Lisa\u2019s Apple\u00a0Watch'


def test_a_day_holds_only_so_many_sources(connection, monkeypatch):
    monkeypatch.setattr(ow, 'MAX_SOURCES_PER_DAY', 2)
    applied = ow.apply_readings(connection, ow.APPLE, [
        timed('a', 10, 0, source='one'), timed('b', 20, 0, source='two'), timed('c', 30, 0, source='three'),
        timed('d', 5, 1, source='one')])
    assert steps_of(applied) == [20.0] and (applied.counted, applied.late) == (3, 1)
    assert OpenWearablesDay.objects.get().by_source == {'one': [15.0, 2], 'two': [20.0, 1]}
    # A record that is not counted names no source for the day.
    ow.apply_readings(connection, ow.ANDROID, [timed('a', 10, 0, source='one')])
    again = ow.apply_readings(connection, ow.ANDROID, [timed('a', 10, 0, source='other'), timed('z', 1, 5, source='one')])
    assert again.repeated == 1 and OpenWearablesDay.objects.get(device_type=ow.ANDROID).by_source == {'one': [11.0, 2]}


def test_a_replaced_record_that_changes_is_the_newest_again(connection):
    """Health Connect: a record another replaced is updated in place, so it is still there."""
    ow.apply_readings(connection, ow.ANDROID, [timed('first', 30, 0, minutes=5)])
    ow.apply_readings(connection, ow.ANDROID, [timed('second', 40, 0, minutes=5)])
    back = ow.apply_readings(connection, ow.ANDROID, [timed('first', 55, 0, minutes=5)])
    assert steps_of(back) == [55.0]
    row = OpenWearablesDay.objects.get()
    assert (row.total, row.count, row.by_source) == (55.0, 1, {RING: [55.0, 1]})
    assert (sorted(counting(row)), sorted(replaced(row))) == (['first'], ['second'])
    assert (row.seen['first'], row.seen['second']) == (55.0, 40.0)


def test_a_record_kept_with_its_time_and_sent_again_without_one_moves_by_the_difference(connection):
    ow.apply_readings(connection, ow.ANDROID, [timed('kept', 30, 0), timed('old', 9, 5)])
    ow.apply_readings(connection, ow.ANDROID, [timed('new', 10, 5)])
    untimed = ow.Reading('steps', date(2026, 11, 20), 'kept', 45.0, '')
    applied = ow.apply_readings(connection, ow.ANDROID, [untimed])
    assert steps_of(applied) == [55.0] and applied.counted == 1
    row = OpenWearablesDay.objects.get()
    assert (row.total, row.count, row.by_source) == (55.0, 2, {RING: [55.0, 2]})
    assert row.seen['kept'] == 45.0 and counting(row)['kept'][:2] == [T0, T0 + 60]
    # A replaced one sent that way keeps not counting.
    before = row.updated_at
    gone = ow.apply_readings(connection, ow.ANDROID, [ow.Reading('steps', date(2026, 11, 20), 'old', 99.0, '')])
    assert gone.samples == [] and (gone.counted, gone.repeated) == (0, 1)
    row = OpenWearablesDay.objects.get()
    assert (row.total, row.updated_at) == (55.0, before)


def test_the_same_record_under_another_source_moves_to_it(connection):
    ow.apply_readings(connection, ow.APPLE, [timed('k', 30, 0, source='one'), timed('other', 4, 0, source='two')])
    moved = ow.apply_readings(connection, ow.APPLE, [timed('k', 31, 0, source='two')])
    assert steps_of(moved) == [31.0]
    row = OpenWearablesDay.objects.get()
    assert (row.total, row.count, row.by_source) == (31.0, 1, {'one': [0.0, 0], 'two': [31.0, 1]})


def test_two_points_of_one_source_at_one_second_are_one_record_written_twice(connection):
    applied = ow.apply_readings(connection, ow.APPLE, [
        timed('a', 12, 0, minutes=0), timed('b', 15, 0, minutes=0), timed('c', 3, 1, minutes=0)])
    assert steps_of(applied) == [18.0] and applied.counted == 3
    assert OpenWearablesDay.objects.get().count == 2


def test_whatever_arrives_no_source_holds_two_records_for_one_time_and_the_totals_are_theirs(connection):
    """Random batches: records and points, ids used again, three sources, a small limit."""
    import random
    rng = random.Random(3394)
    for _batch in range(40):
        batch = []
        for _record in range(rng.randint(1, 25)):
            length = rng.choice((0, 0, 1, 1, 1, 2, 5, 30))
            batch.append(timed(f'k{rng.randint(0, 160)}', rng.randint(1, 90), rng.randint(0, 60), minutes=length,
                               source=rng.choice(('one', 'two', 'three'))))
        ow.apply_readings(connection, ow.APPLE, batch)
        row = OpenWearablesDay.objects.get()
        assert all(isinstance(row.seen[key], float) for key in kept(row))
        assert set(row.seen['times']) <= set(kept(row))
        counted = [(row.seen[key], *when) for key, when in counting(row).items()]
        by_tag = {}
        for value, start, end, tag in counted:
            assert not any(ow._same_time(start, end, *other) for other in by_tag.get(tag, ())), 'one time twice'
            by_tag.setdefault(tag, []).append((start, end))
        assert (round(row.total, 4), row.count) == (round(sum(entry[0] for entry in counted), 4), len(counted))
        totals = {tag: [0.0, 0] for tag in map(ow._source_tag, ('one', 'two', 'three'))}
        for value, _start, _end, tag in counted:
            totals[tag][0] += value
            totals[tag][1] += 1
        assert {ow._source_tag(source): [round(total, 4), count] for source, (total, count) in row.by_source.items()
                } == {tag: [round(total, 4), count] for tag, (total, count) in totals.items()
                      if any(ow._source_tag(source) == tag for source in row.by_source)}


def test_a_full_day_takes_a_record_in_place_of_another_and_does_not_search_itself_each_time(connection, monkeypatch):
    monkeypatch.setattr(ow, 'MAX_SEEN_PER_DAY', 50)
    ow.apply_readings(connection, ow.APPLE, [timed(f'a{m}', 10, m) for m in range(50)])
    looked = []

    class Times(dict):
        def items(self):
            looked.append(1)
            return super().items()

    begin = ow._OpenDay.__init__

    def counting_looks(self, row, summed):
        begin(self, row, summed)
        self.times = Times(self.times)

    monkeypatch.setattr(ow._OpenDay, '__init__', counting_looks)
    # A full day still takes a record in place of another: every one of these replaces one.
    applied = ow.apply_readings(connection, ow.APPLE, [timed(f'b{m}', 11, m) for m in range(50)]
                                + [timed('new', 5, 99)])
    assert (applied.counted, applied.late) == (50, 1) and steps_of(applied) == [550.0]
    row = OpenWearablesDay.objects.get()
    assert (len(kept(row)), row.count) == (50, 50)
    # Gone through to make room, to lay out the source's records and to store them: not again for each record.
    assert len(looked) <= 3


def test_replacing_does_not_add_queries(connection, django_assert_max_num_queries):
    ow.apply_readings(connection, ow.APPLE, [timed(f'a{m}', 10, m, day=date(2026, 11, 1) + timedelta(days=m % 5))
                                             for m in range(300)])
    with django_assert_max_num_queries(2):
        ow.apply_readings(connection, ow.APPLE, [timed(f'b{m}', 10, m, day=date(2026, 11, 1) + timedelta(days=m % 5))
                                                 for m in range(300)])
    assert sum(row.count for row in OpenWearablesDay.objects.all()) == 300


# ── Nights: time awake, time in bed, efficiency (#3309) ─────────────────────


def night(sleep, source=None, zone='', device=ow.APPLE):
    """The batch of one body's sleep spans, as ``read`` gives it."""
    if source:
        sleep = [{**span, 'source': {'name': source}} for span in sleep]
    return read(sleep=sleep, zone=zone, device=device)


def apply_night(connection, sleep, device=ow.APPLE, **kwargs):
    return ow.apply_nights(connection, device, night(sleep, device=device, **kwargs).spans)


def values_of(applied):
    return {(s.metric_key, s.date.isoformat()): s.value for s in applied.samples}


NIGHT = [
    stage('in_bed', '2026-11-19T22:00:00Z', '2026-11-20T06:00:00Z'),
    stage('light', '2026-11-19T22:30:00Z', '2026-11-20T01:30:00Z'),
    stage('awake', '2026-11-20T01:30:00Z', '2026-11-20T02:00:00Z'),
    stage('deep', '2026-11-20T02:00:00Z', '2026-11-20T05:00:00Z'),
    stage('rem', '2026-11-20T05:00:00Z', '2026-11-20T05:30:00Z'),
]


def test_the_existing_sleep_readings_do_not_change_when_awake_and_in_bed_are_read():
    batch = read(sleep=NIGHT)
    assert {r.metric_key for r in batch.readings} == {
        'sleep_duration', 'sleep_light_duration', 'sleep_deep_duration', 'sleep_rem_duration'}
    # One night, on its wake date, whichever side of midnight a stage started.
    assert {r.day.isoformat() for r in batch.readings} == {'2026-11-20'}
    assert {span.kind for span in batch.spans} == {'asleep', 'awake', 'in_bed'}


def test_a_night_crossing_midnight_is_one_night_on_its_wake_date(connection):
    applied = apply_night(connection, NIGHT)
    # In bed 8 h, asleep 3 + 3 + 0.5 = 6.5 h, awake 0.5 h; 23:00 and 01:00 stages are one night.
    assert values_of(applied) == pytest.approx({
        ('sleep_awake', '2026-11-20'): 0.5, ('sleep_time_in_bed', '2026-11-20'): 8.0,
        ('sleep_efficiency', '2026-11-20'): 81.2})
    assert not {s.date for s in applied.samples} - {date(2026, 11, 20)}
    asleep = OpenWearablesDay.objects.get(metric_key='sleep_night_asleep')
    assert asleep.day == date(2026, 11, 20) and asleep.total == pytest.approx(6.5)


def test_the_night_follows_the_patients_time_zone():
    batch = night(NIGHT, zone='America/Los_Angeles')       # 14:00 on the 19th to 22:00 local
    assert {span.night for span in batch.spans} == {date(2026, 11, 20)}
    late = night([stage('in_bed', '2026-11-20T08:00:00Z', '2026-11-20T09:00:00Z')], zone='America/Los_Angeles')
    assert late.spans[0].night == date(2026, 11, 20)       # 00:00 local on the 20th, noon is the cut
    after = night([stage('in_bed', '2026-11-20T20:00:00Z', '2026-11-20T21:00:00Z')], zone='America/Los_Angeles')
    assert after.spans[0].night == date(2026, 11, 21)      # 12:00 local on the 20th: the next night


def test_without_in_bed_time_awake_makes_the_time_in_bed(connection):
    applied = apply_night(connection, [s for s in NIGHT if s['stage'] != 'in_bed'])
    assert values_of(applied) == pytest.approx({
        ('sleep_awake', '2026-11-20'): 0.5, ('sleep_efficiency', '2026-11-20'): 92.9})   # 6.5 / 7


def test_in_bed_alone_without_sleep_gives_no_efficiency(connection):
    applied = apply_night(connection, [stage('in_bed', '2026-11-19T22:00:00Z', '2026-11-20T06:00:00Z')])
    assert values_of(applied) == {('sleep_time_in_bed', '2026-11-20'): 8.0}


def test_sleep_without_awake_or_in_bed_gives_no_efficiency_not_a_hundred(connection):
    applied = apply_night(connection, [s for s in NIGHT if s['stage'] in ('light', 'deep', 'rem')])
    assert applied.samples == []
    assert not OpenWearablesDay.objects.filter(metric_key='sleep_efficiency').exists()


def test_awake_alone_gives_no_efficiency(connection):
    applied = apply_night(connection, [stage('awake', '2026-11-20T01:30:00Z', '2026-11-20T02:00:00Z')])
    assert values_of(applied) == {('sleep_awake', '2026-11-20'): 0.5}


def test_overlapping_spans_of_one_source_count_once(connection):
    applied = apply_night(connection, [
        stage('in_bed', '2026-11-19T22:00:00Z', '2026-11-20T04:00:00Z', sid='a'),
        stage('in_bed', '2026-11-20T02:00:00Z', '2026-11-20T06:00:00Z', sid='b'),     # overlaps a by 2 h
        stage('in_bed', '2026-11-20T03:00:00Z', '2026-11-20T04:00:00Z', sid='c'),     # inside both
        stage('awake', '2026-11-20T01:00:00Z', '2026-11-20T01:30:00Z', sid='d'),
        stage('awake', '2026-11-20T01:15:00Z', '2026-11-20T01:45:00Z', sid='e'),
        stage('deep', '2026-11-19T23:00:00Z', '2026-11-20T01:00:00Z', sid='f'),
        stage('sleeping', '2026-11-19T23:00:00Z', '2026-11-20T01:00:00Z', sid='g'),   # the same two hours
    ])
    got = values_of(applied)
    assert got[('sleep_time_in_bed', '2026-11-20')] == 8.0
    assert got[('sleep_awake', '2026-11-20')] == 0.75
    assert got[('sleep_efficiency', '2026-11-20')] == 25.0         # asleep 2 h of 8


def test_two_devices_are_not_added_and_the_larger_one_stands(connection):
    both = (night([s for s in NIGHT if s['stage'] != 'in_bed'], source='watch').spans
            + night([stage('in_bed', '2026-11-19T22:00:00Z', '2026-11-20T06:00:00Z'),
                     stage('light', '2026-11-19T23:00:00Z', '2026-11-20T04:00:00Z'),
                     stage('awake', '2026-11-20T04:00:00Z', '2026-11-20T04:20:00Z')], source='ring').spans)
    applied = ow.apply_nights(connection, ow.APPLE, both)
    got = values_of(applied)
    # Awake: the watch's 0.5 h, not 0.5 + 1/3; the ring's in-bed time is the only one.
    assert got[('sleep_awake', '2026-11-20')] == 0.5
    assert got[('sleep_time_in_bed', '2026-11-20')] == 8.0
    # Efficiency from the source with the most sleep (the watch, 6.5 h) over the 8 h in bed.
    assert got[('sleep_efficiency', '2026-11-20')] == 81.2


def test_another_sources_in_bed_that_does_not_cover_the_sleep_is_not_the_time_in_bed(connection):
    applied = ow.apply_nights(connection, ow.APPLE, night(
        [stage('light', '2026-11-19T22:00:00Z', '2026-11-20T06:00:00Z'),
         stage('awake', '2026-11-20T06:00:00Z', '2026-11-20T06:30:00Z')], source='watch').spans
        + night([stage('in_bed', '2026-11-19T23:00:00Z', '2026-11-20T01:00:00Z')], source='phone').spans)
    assert values_of(applied)[('sleep_efficiency', '2026-11-20')] == 94.1       # 8 / 8.5, never above 100


def test_efficiency_is_never_above_a_hundred(connection):
    applied = apply_night(connection, [
        stage('in_bed', '2026-11-20T00:00:00Z', '2026-11-20T08:00:00Z'),
        stage('light', '2026-11-20T00:00:00Z', '2026-11-20T08:00:00Z')])
    assert values_of(applied)[('sleep_efficiency', '2026-11-20')] == 100.0
    assert ow.night_efficiency(9.0, 8.0, None) is None
    assert ow.night_efficiency(8.0, 8.0, None) == 100.0
    assert ow.night_efficiency(0, 8.0, 1.0) is None and ow.night_efficiency(None, 8.0, 1.0) is None
    assert ow.night_efficiency(6.0, None, 0) is None


def test_the_same_body_twice_gives_the_same_values(connection):
    first = apply_night(connection, NIGHT)
    stored = {(r.metric_key, r.day): (r.total, r.count, r.by_source)
              for r in OpenWearablesDay.objects.filter(connection=connection)}
    again = apply_night(connection, NIGHT)
    assert (again.counted, again.repeated, again.late) == (0, len(NIGHT), 0)
    assert again.samples == []                  # nothing changed: nothing to write
    assert stored == {(r.metric_key, r.day): (r.total, r.count, r.by_source)
                      for r in OpenWearablesDay.objects.filter(connection=connection)}
    assert first.counted == len(NIGHT)


def test_a_night_arriving_in_pieces_is_the_same_as_in_one(connection):
    one = OpenWearablesConnection.objects.create(person=PersonFactory(), user_id=uuid.uuid4())
    apply_night(one, NIGHT)
    apply_night(connection, NIGHT[2:])
    last_part = apply_night(connection, NIGHT[:2])           # out of order
    assert values_of(last_part)[('sleep_efficiency', '2026-11-20')] == 81.2
    apply_night(connection, NIGHT[2:3])                      # one part again
    last = apply_night(connection, NIGHT[:1])
    assert last.samples == []
    mine = {(r.metric_key, r.day): r.total for r in OpenWearablesDay.objects.filter(connection=connection)}
    theirs = {(r.metric_key, r.day): r.total for r in OpenWearablesDay.objects.filter(connection=one)}
    assert mine == pytest.approx(theirs)


def test_a_span_resent_with_other_times_replaces_the_old_one(connection):
    apply_night(connection, [stage('in_bed', '2026-11-19T22:00:00Z', '2026-11-20T02:00:00Z', sid='bed'),
                             stage('light', '2026-11-19T22:00:00Z', '2026-11-20T01:00:00Z', sid='l')])
    later = apply_night(connection, [stage('in_bed', '2026-11-19T22:00:00Z', '2026-11-20T06:00:00Z', sid='bed')])
    assert values_of(later) == pytest.approx({
        ('sleep_time_in_bed', '2026-11-20'): 8.0, ('sleep_efficiency', '2026-11-20'): 37.5})


def test_a_closed_night_ignores_more_spans(connection):
    apply_night(connection, NIGHT)
    OpenWearablesDay.objects.update(closed=True, seen={})
    applied = apply_night(connection, [stage('awake', '2026-11-20T03:00:00Z', '2026-11-20T04:00:00Z', sid='x')])
    assert (applied.samples, applied.counted, applied.late) == ([], 0, 1)


def test_no_spans_is_nothing(connection):
    assert ow.apply_nights(connection, ow.APPLE, ()).samples == []
    assert ow.apply_nights(connection, ow.APPLE, night([]).spans).samples == []


def test_android_nights_are_kept_apart_from_the_iphones(connection):
    apply_night(connection, NIGHT)
    android = apply_night(connection, NIGHT, device=ow.ANDROID)
    assert android.counted == len(NIGHT)
    assert OpenWearablesDay.objects.filter(device_type=ow.ANDROID, metric_key='sleep_time_in_bed').count() == 1


def test_a_span_with_no_believable_length_is_rejected_and_other_stages_are_not_spans():
    batch = read(sleep=[stage('in_bed', '2026-11-20T08:00:00Z', '2026-11-22T08:00:00Z', sid='long'),
                        stage('awake', None, None, sid='none'),
                        stage('out_of_bed', '2026-11-20T08:00:00Z', '2026-11-20T09:00:00Z', sid='out')])
    assert batch.spans == () and batch.rejected == 2


def test_spans_have_their_own_limit(monkeypatch):
    monkeypatch.setattr(ow, 'MAX_SPANS', 1)
    with pytest.raises(ow.SyncError) as error:
        read(sleep=[stage('awake', '2026-11-20T08:00:00Z', '2026-11-20T08:20:00Z', sid='a'),
                    stage('awake', '2026-11-20T09:00:00Z', '2026-11-20T09:20:00Z', sid='b')])
    assert error.value.status == 413


def test_a_night_whose_sleep_is_closed_is_not_given_an_efficiency_again(connection):
    """Deleting a night's synced figures closes its rows (``_close_synced_days``): a
    later span for the night must not write the efficiency back."""
    apply_night(connection, NIGHT)
    OpenWearablesDay.objects.filter(metric_key='sleep_night_asleep').update(closed=True, seen={})
    applied = apply_night(connection, [stage('awake', '2026-11-20T03:00:00Z', '2026-11-20T03:10:00Z', sid='x')])
    assert 'sleep_efficiency' not in {s.metric_key for s in applied.samples}


# ── Sleep and its stages are filed under the night's wake date ──────────────

#: 23:00 to 07:00, the night of the 19th into the 20th.
LATE_NIGHT = [
    stage('light', '2026-11-19T23:00:00Z', '2026-11-20T01:00:00Z'),
    stage('deep', '2026-11-20T01:00:00Z', '2026-11-20T04:00:00Z'),
    stage('rem', '2026-11-20T04:00:00Z', '2026-11-20T07:00:00Z'),
]
EVE, WAKE = date(2026, 11, 19), date(2026, 11, 20)


def slept(applied):
    return {(s.metric_key, s.date): s.value for s in applied.samples}


def test_a_night_from_23_to_7_is_one_days_sleep_and_stages(connection):
    batch = read(sleep=LATE_NIGHT)
    assert slept(ow.apply_readings(connection, ow.APPLE, batch.readings)) == {
        ('sleep_duration', WAKE): 8.0, ('sleep_light_duration', WAKE): 2.0,
        ('sleep_deep_duration', WAKE): 3.0, ('sleep_rem_duration', WAKE): 3.0}
    assert {span.night for span in batch.spans} == {WAKE}
    again = ow.apply_readings(connection, ow.APPLE, batch.readings)
    assert (again.samples, again.counted) == ([], 0)


def as_counted_by_start(connection, sleep):
    """Count *sleep* as it was before: each record on the day it started."""
    batch = read(sleep=sleep)
    ow.apply_readings(connection, ow.APPLE, [r._replace(day=r.started) for r in batch.readings])
    ow.apply_nights(connection, ow.APPLE, batch.spans)


def stored_sleep(connection):
    return {row.day: row.total for row in OpenWearablesDay.objects.filter(
        connection=connection, metric_key='sleep_duration')}


@pytest.mark.parametrize('closed', [False, True])
def test_old_records_sent_again_are_not_counted_a_second_time(connection, closed):
    as_counted_by_start(connection, LATE_NIGHT)
    assert stored_sleep(connection) == {EVE: 2.0, WAKE: 6.0}
    if closed:
        OpenWearablesDay.objects.update(closed=True, seen={})
    boundary = ow.last_start_dated_night(connection)
    assert boundary == WAKE
    again = ow.apply_readings(connection, ow.APPLE,
                              ow.date_as_counted(read(sleep=LATE_NIGHT).readings, boundary))
    assert (again.samples, again.counted) == ([], 0)
    assert stored_sleep(connection) == {EVE: 2.0, WAKE: 6.0}
    # The next night is past the boundary: whole, on its wake date.
    following = [stage('deep', '2026-11-20T23:00:00Z', '2026-11-21T07:00:00Z')]
    applied = ow.apply_readings(connection, ow.APPLE,
                                ow.date_as_counted(read(sleep=following).readings, boundary))
    assert slept(applied)['sleep_duration', date(2026, 11, 21)] == 8.0
    assert stored_sleep(connection)[WAKE] == 6.0


def test_an_old_evening_record_with_no_later_day_stays_where_it_was(connection):
    # Ended before midnight: nothing is stored under the wake date to know it by.
    evening = [stage('light', '2026-11-19T22:00:00Z', '2026-11-19T23:00:00Z')]
    as_counted_by_start(connection, evening)
    boundary = ow.last_start_dated_night(connection)
    again = ow.apply_readings(connection, ow.APPLE,
                              ow.date_as_counted(read(sleep=evening).readings, boundary))
    assert again.counted == 0
    assert stored_sleep(connection) == {EVE: 1.0}


def test_where_the_old_rule_ends(connection, db):
    assert ow.last_start_dated_night(connection) < ow.EARLIEST_DAY
    # No night rows: what started on the last day may be the next night's.
    ow.apply_readings(connection, ow.APPLE, [reading(metric='sleep_duration', day=WAKE, value=1.0)])
    assert ow.last_start_dated_night(connection) == date(2026, 11, 21)
    # Steps have nothing to do with it.
    ow.apply_readings(connection, ow.APPLE, [reading(day=date(2026, 12, 1))])
    assert ow.last_start_dated_night(connection) == date(2026, 11, 21)


def test_a_nap_on_the_last_day_taken_is_kept_on_that_day():
    # Its wake date would be past the last day a phone may send.
    batch = ow.read_sync({'data': {'sleep': [stage('light', '2026-11-21T14:00:00Z', '2026-11-21T15:00:00Z')]}},
                         ow.APPLE, today=date(2026, 11, 20))
    assert batch.rejected == 0
    assert {r.day for r in batch.readings} == {date(2026, 11, 21)}
