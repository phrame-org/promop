"""The Oura Ring export parser (#2889): file names, columns, aggregation, limits."""
import io
import zipfile
from datetime import date, datetime, timezone

import pytest

from omop_core.services import oura_parser
from omop_core.services.oura_parser import file_kind, parse_oura_export

ACTIVITY = (
    'id;day;steps;high_activity_time;medium_activity_time;active_calories\n'
    'a;2024-07-01;8200;600;1800;410\n'
    'b;2024-07-02;;;;\n'
    'c;not-a-day;5;1;1;1\n')

SLEEP = (
    'id;day;type;total_sleep_duration;average_hrv;lowest_heart_rate;average_breath\n'
    'long;2024-07-01;long_sleep;27000;52;51;14.5\n'
    'nap;2024-07-01;late_nap;1800;80;70;16\n'
    'gone;2024-07-01;deleted;40000;99;30;9\n'
    'nofigures;2024-07-02;long_sleep;25200;0;0;0\n')


def zip_of(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, text in members.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def by_metric(samples):
    return {(s.metric_key, s.date): s.value for s in samples}


@pytest.mark.parametrize('name, kind', [
    ('dailyactivity.csv', 'activity'), ('App Data/DailyActivity.csv', 'activity'),
    ('dailyactivity (1).csv', 'activity'), ('daily_activity.csv', 'activity'), ('sleepmodel.csv', 'sleep'), ('sleep.csv', 'sleep_alt'), ('dailyspo2.csv', 'spo2'),
    ('vo2max.csv', 'vo2'), ('heartrate.csv', None), ('dailyactivity.json', None),
    ('__MACOSX/._dailyactivity.csv', None),
])
def test_file_kind(name, kind):
    assert file_kind(name) == kind


def test_activity_columns_become_daily_metrics():
    values = by_metric(parse_oura_export(ACTIVITY.encode(), 'dailyactivity.csv'))
    assert values == {
        ('steps', date(2024, 7, 1)): 8200.0,
        ('active_energy', date(2024, 7, 1)): 410.0,
    }


def test_sleep_adds_the_days_sessions_and_reads_the_longest_one():
    values = by_metric(parse_oura_export(zip_of({'App Data/sleepmodel.csv': SLEEP}), 'oura.zip'))
    # 27000 s + 1800 s of sleep; the deleted session is not sleep.
    assert values[('sleep_duration', date(2024, 7, 1))] == 8.0
    assert values[('hrv_rmssd', date(2024, 7, 1))] == 52.0
    assert values[('resting_hr', date(2024, 7, 1))] == 51.0
    assert values[('respiratory_rate', date(2024, 7, 1))] == 14.5
    # Oura writes 0 where it has no figure: the night is stored, the zeros are not.
    assert values[('sleep_duration', date(2024, 7, 2))] == 7.0
    assert ('hrv_rmssd', date(2024, 7, 2)) not in values
    assert ('resting_hr', date(2024, 7, 2)) not in values


def test_hrv_is_never_filed_as_sdnn():
    metrics = {s.metric_key for s in parse_oura_export(SLEEP.encode(), 'sleepmodel.csv')}
    assert 'hrv_sdnn' not in metrics and 'hrv_rmssd' in metrics


def test_spo2_reads_a_number_or_the_nested_average():
    plain = 'day,spo2_percentage\n2024-07-01,97.4\n'
    nested = "day;spo2_percentage\n2024-07-01;{'average': 96.5}\n"
    assert by_metric(parse_oura_export(plain.encode(), 'dailyspo2.csv')) == {
        ('spo2', date(2024, 7, 1)): 97.4}
    assert by_metric(parse_oura_export(nested.encode(), 'dailyspo2.csv')) == {
        ('spo2', date(2024, 7, 1)): 96.5}


def test_vo2_max_and_a_comma_separated_file_with_a_byte_order_mark():
    text = '﻿day,vo2_max\n2024-07-03,41.2\n'
    assert by_metric(parse_oura_export(text.encode(), 'vo2max.csv')) == {
        ('vo2_max', date(2024, 7, 3)): 41.2}


def test_a_column_that_is_not_there_is_skipped_not_guessed():
    samples = parse_oura_export(b'day;steps\n2024-07-01;100\n', 'dailyactivity.csv')
    assert {s.metric_key for s in samples} == {'steps'}


def test_files_the_parser_does_not_read_are_ignored_but_a_zip_of_nothing_is_refused():
    archive = zip_of({'App Data/dailyactivity.csv': ACTIVITY, 'App Data/heartrate.csv': 'x;y\n1;2\n'})
    assert parse_oura_export(archive, 'oura.zip')
    with pytest.raises(ValueError, match='No Oura export files'):
        parse_oura_export(zip_of({'notes.txt': 'hello'}), 'oura.zip')


def test_not_a_zip_is_refused():
    with pytest.raises(ValueError, match='not a valid ZIP'):
        parse_oura_export(b'plain text', 'oura.zip')


def test_an_oversized_member_is_refused_before_it_is_read(monkeypatch):
    monkeypatch.setattr(oura_parser, 'MAX_MEMBER_BYTES', 10)
    with pytest.raises(ValueError, match='too large'):
        parse_oura_export(zip_of({'dailyactivity.csv': ACTIVITY}), 'oura.zip')


def test_too_many_files_are_refused(monkeypatch):
    monkeypatch.setattr(oura_parser, 'MAX_MEMBERS', 1)
    with pytest.raises(ValueError, match='too many'):
        parse_oura_export(zip_of({'a.csv': 'x', 'b.csv': 'y'}), 'oura.zip')


def test_a_day_with_nothing_in_it_is_no_reading():
    text = 'day;steps;high_activity_time;medium_activity_time;active_calories\n2024-07-01;0;0;0;0\n2024-07-02;;;;\n'
    assert parse_oura_export(text.encode(), 'dailyactivity.csv') == []


def test_a_repeated_day_is_the_later_row_not_a_second_total():
    text = 'day;steps\n2024-07-01;100\n2024-07-01;250\n'
    assert by_metric(parse_oura_export(text.encode(), 'dailyactivity.csv')) == {
        ('steps', date(2024, 7, 1)): 250.0}


def test_a_plain_sleep_file_is_not_added_to_sleepmodel():
    archive = zip_of({'sleepmodel.csv': SLEEP, 'sleep.csv': SLEEP})
    values = by_metric(parse_oura_export(archive, 'oura.zip'))
    assert values[('sleep_duration', date(2024, 7, 1))] == 8.0
    alone = by_metric(parse_oura_export(zip_of({'sleep.csv': SLEEP}), 'oura.zip'))
    assert alone[('sleep_duration', date(2024, 7, 1))] == 8.0


def test_sleep_stages_and_sedentary_time_are_hours_per_day():
    values = by_metric(oura_parser.samples_from_documents({
        'activity': [{'day': '2026-11-20', 'steps': 5000, 'sedentary_time': 36000}],
        'sleep': [
            {'day': '2026-11-20', 'type': 'long_sleep', 'total_sleep_duration': 27000,
             'deep_sleep_duration': 5400, 'light_sleep_duration': 14400,
             'rem_sleep_duration': 5400, 'awake_time': 1800},
            {'day': '2026-11-20', 'type': 'late_nap', 'total_sleep_duration': 1800,
             'light_sleep_duration': 1800, 'awake_time': 0},
        ],
    }))
    day = date(2026, 11, 20)
    assert values[('sedentary_time', day)] == 10.0
    assert values[('sleep_deep_duration', day)] == 1.5
    assert values[('sleep_light_duration', day)] == 4.5      # the nap's 30 min added
    assert values[('sleep_rem_duration', day)] == 1.5
    assert values[('sleep_awake', day)] == 0.5


def _beats(day, count, low=50, high=130):
    return [{'bpm': low + (high - low) * i // (count - 1), 'source': 'awake',
             'timestamp': f'{day}T{i * 24 // count:02d}:00:00+00:00'} for i in range(count)]


def test_a_complete_days_heart_rate_gives_its_mean_lowest_and_highest():
    values = by_metric(oura_parser.samples_from_documents(
        {'heartrate': _beats('2026-11-20', 200)}, today=date(2026, 11, 21)))
    day = date(2026, 11, 20)
    assert values[('hr_24h_min', day)] == 50.0 and values[('hr_24h_max', day)] == 130.0
    assert 85 < values[('hr_24h_mean', day)] < 95


def test_a_short_part_of_a_day_or_a_day_after_today_has_no_heart_rate_range():
    docs = {'heartrate': _beats('2026-11-20', 20) + _beats('2026-11-22', 200)}
    assert by_metric(oura_parser.samples_from_documents(docs, today=date(2026, 11, 21))) == {}


def test_today_has_a_heart_rate_range_once_it_has_enough_samples():
    docs = {'heartrate': _beats('2026-11-21', 120)}
    values = by_metric(oura_parser.samples_from_documents(docs, today=date(2026, 11, 21)))
    day = date(2026, 11, 21)
    assert values[('hr_24h_min', day)] == 50.0 and values[('hr_24h_max', day)] == 130.0


def test_basal_energy_is_total_less_active_calories():
    rows = ('day;steps;high_activity_time;medium_activity_time;active_calories;total_calories\n'
            '2024-07-01;8200;600;1800;410;2310\n'
            '2024-07-02;5000;0;600;300;0\n')
    values = by_metric(parse_oura_export(rows.encode(), 'dailyactivity.csv'))
    assert values[('basal_energy', date(2024, 7, 1))] == 1900
    # No total (0 is Oura's "no figure"), no basal reading.
    assert ('basal_energy', date(2024, 7, 2)) not in values


def test_equivalent_walking_distance_is_stored_in_km():
    rows = ('day;steps;high_activity_time;medium_activity_time;active_calories;equivalent_walking_distance\n'
            '2024-07-01;8200;600;1800;410;6500\n'
            '2024-07-02;5000;0;600;300;0\n')
    values = by_metric(parse_oura_export(rows.encode(), 'dailyactivity.csv'))
    assert values[('distance', date(2024, 7, 1))] == 6.5
    assert ('distance', date(2024, 7, 2)) not in values


def test_efficiency_energy_temperature_and_breathing_are_read_once_a_day():
    day = date(2026, 11, 20)
    values = by_metric(oura_parser.samples_from_documents({
        'activity': [{'day': '2026-11-20', 'steps': 5000, 'active_calories': 400, 'total_calories': 2500}],
        'sleep': [
            {'day': '2026-11-20', 'type': 'long_sleep', 'total_sleep_duration': 27000, 'efficiency': 88},
            {'day': '2026-11-20', 'type': 'late_nap', 'total_sleep_duration': 1800, 'efficiency': 60},
        ],
        'readiness': [{'day': '2026-11-20', 'temperature_deviation': -0.35, 'score': 80}],
        'spo2': [{'day': '2026-11-20', 'spo2_percentage': {'average': 97.1}, 'breathing_disturbance_index': 0}],
    }))
    assert values[('total_energy', day)] == 2500.0
    # The longest session's own, not the nap's and not an average of the two.
    assert values[('sleep_efficiency', day)] == 88.0
    assert values[('skin_temperature_deviation', day)] == -0.35
    # A quiet night is a 0, not a missing figure.
    assert values[('breathing_disturbance_index', day)] == 0.0
    assert ('skin_temperature', day) not in values


def test_a_readiness_row_without_a_temperature_gives_none():
    assert by_metric(oura_parser.samples_from_documents(
        {'readiness': [{'day': '2026-11-20', 'score': 80, 'temperature_deviation': None}]})) == {}


def _activity(day, total, stamp=None):
    row = {'day': day, 'steps': 5000, 'active_calories': 300, 'total_calories': total}
    if stamp:
        row['timestamp'] = stamp
    return row


def _energy(docs, **kw):
    out = {}
    for sample in oura_parser.samples_from_documents(docs, **kw):
        if sample.metric_key in ('total_energy', 'basal_energy'):
            out.setdefault(sample.metric_key, set()).add(sample.date)
    return out


def test_the_open_day_holds_back_total_and_basal_energy_but_not_activity():
    docs = {'activity': [_activity('2026-12-18', 2400, '2026-12-18T00:00:00+00:00'),
                         _activity('2026-12-19', 800, '2026-12-19T00:00:00+00:00')]}
    now = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)
    got = _energy(docs, today=date(2026, 12, 19), now=now)
    assert got == {'total_energy': {date(2026, 12, 18)}, 'basal_energy': {date(2026, 12, 18)}}
    steps = {s.date for s in oura_parser.samples_from_documents(docs, today=date(2026, 12, 19), now=now)
             if s.metric_key == 'steps'}
    assert date(2026, 12, 19) in steps


def test_the_wearers_zone_decides_which_day_is_open_not_the_servers_utc_date():
    # 22:00 on 18 Dec in California is 06:00 UTC on the 19th: the open day is the 18th.
    docs = {'activity': [_activity('2026-12-17', 2300, '2026-12-17T00:00:00-08:00'),
                         _activity('2026-12-18', 900, '2026-12-18T00:00:00-08:00')]}
    now = datetime(2026, 12, 19, 6, 0, tzinfo=timezone.utc)
    got = _energy(docs, today=date(2026, 12, 19), now=now)
    assert got['total_energy'] == {date(2026, 12, 17)}
    # 08:00 on the 19th in Sydney is 21:00 UTC on the 18th: the open day is the 19th.
    docs = {'activity': [_activity('2026-12-18', 2500, '2026-12-18T00:00:00+11:00'),
                         _activity('2026-12-19', 700, '2026-12-19T00:00:00+11:00')]}
    now = datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc)
    got = _energy(docs, today=date(2026, 12, 18), now=now)
    assert got['total_energy'] == {date(2026, 12, 18)}


def test_without_a_zone_only_the_newest_day_near_today_is_held_back():
    docs = {'activity': [_activity('2026-12-17', 2300), _activity('2026-12-18', 2400),
                         _activity('2026-12-19', 800)]}
    assert _energy(docs, today=date(2026, 12, 19))['total_energy'] == {date(2026, 12, 17), date(2026, 12, 18)}
    # Newest day far from today (a backfill): nothing is open.
    old = {'activity': [_activity('2026-11-01', 2300), _activity('2026-11-02', 2400)]}
    assert _energy(old, today=date(2026, 12, 19))['total_energy'] == {date(2026, 11, 1), date(2026, 11, 2)}


def test_a_file_import_without_today_keeps_every_day():
    docs = {'activity': [_activity('2026-12-19', 800, '2026-12-19T00:00:00+00:00')]}
    assert _energy(docs) == {'total_energy': {date(2026, 12, 19)}, 'basal_energy': {date(2026, 12, 19)}}


def test_a_day_after_today_is_held_back_too():
    docs = {'activity': [_activity('2026-12-18', 2400, '2026-12-18T00:00:00+00:00'),
                         _activity('2026-12-20', 300, '2026-12-20T00:00:00+00:00')]}
    now = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)
    assert _energy(docs, today=date(2026, 12, 19), now=now)['total_energy'] == {date(2026, 12, 18)}
