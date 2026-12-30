"""The WHOOP record reader: every metric, which day a record belongs to, and
what is skipped. Pure functions; no test needs a database."""
from datetime import date, timedelta

import pytest

from omop_core.services.whoop_parser import (
    BASELINE_DAYS, MIN_BASELINE_NIGHTS, samples_from_records, skin_temperature_deviations,
)

HOUR = 3_600_000
# What a scored night also carries: efficiency, consistency and the debt it started with.
NIGHT = {'sleep_efficiency_percentage': 91.5, 'sleep_consistency_percentage': 80,
         'sleep_needed': {'need_from_sleep_debt_milli': HOUR // 2}}


def by_metric(samples):
    return {(s.metric_key, s.date.isoformat()): s.value for s in samples}


def cycle(cycle_id=1, start='2026-11-02T03:30:00.000Z', end='2026-11-03T03:10:00.000Z', offset='-05:00',
          state='SCORED', **score):
    return {'id': cycle_id, 'start': start, 'end': end, 'timezone_offset': offset, 'score_state': state,
            'score': {'strain': 9.1, 'kilojoule': 8000, 'average_heart_rate': 68, 'max_heart_rate': 151,
                      **score}}


def recovery(cycle_id=1, state='SCORED', created='2026-11-02T12:00:00.000Z', **score):
    return {'cycle_id': cycle_id, 'sleep_id': 'abc', 'created_at': created, 'score_state': state,
            'score': {'user_calibrating': False, 'recovery_score': 61, 'resting_heart_rate': 52,
                      'hrv_rmssd_milli': 48.25, 'spo2_percentage': 96.5, 'skin_temp_celsius': 33.7,
                      **score}}


def sleep(end='2026-11-02T11:30:00.000Z', start='2026-11-02T03:30:00.000Z', offset='-05:00', nap=False,
          state='SCORED', breath=15.2, light=4, deep=1.5, rem=2, awake=0.5, in_bed=8, extra=None):
    return {'id': 'x', 'start': start, 'end': end, 'timezone_offset': offset, 'nap': nap,
            'score_state': state,
            'score': {'respiratory_rate': breath, 'sleep_performance_percentage': 90,
                      **(extra or {}),
                      'stage_summary': {
                          'total_in_bed_time_milli': in_bed * HOUR, 'total_awake_time_milli': awake * HOUR,
                          'total_light_sleep_time_milli': light * HOUR,
                          'total_slow_wave_sleep_time_milli': deep * HOUR,
                          'total_rem_sleep_time_milli': rem * HOUR}}}


def workout(start='2026-11-02T22:00:00.000Z', end='2026-11-02T22:45:00.000Z', offset='-05:00', **over):
    return {'start': start, 'end': end, 'timezone_offset': offset, 'sport_name': 'running',
            'score_state': 'PENDING_SCORE', **over}


# ── Every metric ────────────────────────────────────────────────────────────

def test_every_metric_of_a_day_is_read_and_no_proprietary_score():
    got = by_metric(samples_from_records({
        'cycle': [cycle()], 'recovery': [recovery()], 'sleep': [sleep(extra=NIGHT)], 'workout': [workout()]}))
    assert got == {
        ('hr_24h_mean', '2026-11-02'): 68, ('hr_24h_max', '2026-11-02'): 151,
        ('resting_hr', '2026-11-02'): 52, ('hrv_rmssd', '2026-11-02'): 48.25, ('spo2', '2026-11-02'): 96.5,
        ('sleep_duration', '2026-11-02'): 7.5, ('sleep_light_duration', '2026-11-02'): 4,
        ('sleep_deep_duration', '2026-11-02'): 1.5, ('sleep_rem_duration', '2026-11-02'): 2,
        ('sleep_awake', '2026-11-02'): 0.5, ('sleep_time_in_bed', '2026-11-02'): 8,
        ('respiratory_rate', '2026-11-02'): 15.2,
        ('workout_minutes', '2026-11-02'): 45,
        ('total_energy', '2026-11-02'): 1912.05, ('skin_temperature', '2026-11-02'): 33.7,
        ('sleep_efficiency', '2026-11-02'): 91.5, ('sleep_consistency', '2026-11-02'): 80,
        ('sleep_debt', '2026-11-02'): 0.5,
    }


def test_values_are_rounded_to_two_places():
    got = by_metric(samples_from_records({'sleep': [sleep(light=1 / 3, deep=0, rem=0, awake=0, in_bed=0)]}))
    assert got == {('sleep_duration', '2026-11-02'): 0.33, ('sleep_light_duration', '2026-11-02'): 0.33,
                   ('respiratory_rate', '2026-11-02'): 15.2}


# ── Exercise minutes ────────────────────────────────────────────────────────

def zoned(z3=0, z4=0, z5=0, **over):
    zones = {'zone_zero_milli': 5 * 60_000, 'zone_one_milli': 10 * 60_000, 'zone_two_milli': 15 * 60_000,
             'zone_three_milli': z3 * 60_000, 'zone_four_milli': z4 * 60_000, 'zone_five_milli': z5 * 60_000}
    return workout(score_state='SCORED', score={'strain': 8, 'zone_durations': zones}, **over)


def test_a_scored_workouts_minutes_in_zones_three_to_five_are_exercise_minutes():
    got = by_metric(samples_from_records({'workout': [zoned(z3=10, z4=6, z5=2)]}))
    assert got[('active_minutes', '2026-11-02')] == 18
    assert got[('workout_minutes', '2026-11-02')] == 45


def test_exercise_minutes_of_a_days_workouts_are_added_and_never_exceed_the_workout():
    got = by_metric(samples_from_records({'workout': [
        zoned(z3=10), zoned(z3=5, start='2026-11-02T23:00:00.000Z', end='2026-11-02T23:30:00.000Z'),
        zoned(z5=90, start='2026-11-02T10:00:00.000Z', end='2026-11-02T10:20:00.000Z')]}))
    assert got[('active_minutes', '2026-11-02')] == 10 + 5 + 20


def test_a_workout_without_a_score_or_zones_gives_no_exercise_minutes():
    for item in (workout(), zoned(), workout(score_state='SCORED', score={'strain': 8}),
                 workout(score_state='SCORED', score={'zone_durations': 'x'})):
        got = by_metric(samples_from_records({'workout': [item]}))
        assert not any(metric == 'active_minutes' for metric, _ in got)


# ── Steps ───────────────────────────────────────────────────────────────────

def test_a_cycles_step_count_is_the_days_steps_scored_or_not_and_open_or_not():
    done = {**cycle(), 'step_count': 8123}
    today = {**cycle(2, start='2026-11-03T12:00:00.000Z', end=None, state='PENDING_SCORE'), 'step_count': 2400}
    got = by_metric(samples_from_records({'cycle': [done, today]}))
    assert got[('steps', '2026-11-02')] == 8123
    assert got[('steps', '2026-11-03')] == 2400
    assert ('hr_24h_mean', '2026-11-03') not in got


@pytest.mark.parametrize('count', [None, 0, -5, True, 'many'])
def test_a_missing_zero_or_unreadable_step_count_is_no_figure(count):
    got = by_metric(samples_from_records({'cycle': [{**cycle(), 'step_count': count}]}))
    assert not any(metric == 'steps' for metric, _ in got)


def test_of_two_cycles_on_one_day_the_larger_step_count_stands():
    short = {**cycle(1, start='2026-11-02T12:00:00.000Z', end='2026-11-02T14:00:00.000Z'), 'step_count': 9000}
    long_ = {**cycle(2, start='2026-11-02T13:00:00.000Z', end='2026-11-03T13:00:00.000Z'), 'step_count': 4000}
    got = by_metric(samples_from_records({'cycle': [short, long_]}))
    assert got[('steps', '2026-11-02')] == 9000


# ── Which day ───────────────────────────────────────────────────────────────

def test_a_cycles_day_is_the_local_date_twelve_hours_after_it_began():
    # Asleep at 22:30 local on the 1st: the cycle describes the 2nd.
    assert ('hr_24h_mean', '2026-11-02') in by_metric(samples_from_records({'cycle': [cycle()]}))
    # Asleep after midnight, at 01:00 local on the 2nd: still the 2nd.
    late = cycle(start='2026-11-02T06:00:00.000Z', end='2026-11-03T04:00:00.000Z')
    assert ('hr_24h_mean', '2026-11-02') in by_metric(samples_from_records({'cycle': [late]}))
    # The same instant east of Greenwich is another day.
    east = cycle(start='2026-11-02T03:30:00.000Z', end='2026-11-03T03:10:00.000Z', offset='+09:00')
    assert ('hr_24h_mean', '2026-11-03') in by_metric(samples_from_records({'cycle': [east]}))


def test_an_open_cycle_gives_no_heart_rate_but_still_dates_its_recovery():
    # Today's cycle has not ended; its recovery was scored this morning.
    got = by_metric(samples_from_records({'cycle': [cycle(end=None, state='PENDING_SCORE')],
                                          'recovery': [recovery()]}))
    assert set(got) == {('resting_hr', '2026-11-02'), ('hrv_rmssd', '2026-11-02'), ('spo2', '2026-11-02'),
                        ('skin_temperature', '2026-11-02')}


def test_a_recovery_whose_cycle_was_not_read_is_dated_by_its_creation_in_utc():
    got = by_metric(samples_from_records({'recovery': [recovery(cycle_id=99, created='2026-11-04T01:00:00.000Z')]}))
    assert ('resting_hr', '2026-11-04') in got
    # With neither a cycle nor a date it is skipped.
    assert samples_from_records({'recovery': [recovery(cycle_id=99, created=None)]}) == []


def test_a_sleep_belongs_to_the_local_day_it_ended_on():
    # Ends 23:30 UTC on the 2nd: the 2nd in New York, the 3rd in Tokyo.
    assert ('sleep_duration', '2026-11-02') in by_metric(samples_from_records(
        {'sleep': [sleep(end='2026-11-02T23:30:00.000Z', offset='-05:00')]}))
    assert ('sleep_duration', '2026-11-03') in by_metric(samples_from_records(
        {'sleep': [sleep(end='2026-11-02T23:30:00.000Z', offset='+09:00')]}))
    # 02:00 UTC is still the evening before, west of Greenwich.
    assert ('sleep_duration', '2026-11-01') in by_metric(samples_from_records(
        {'sleep': [sleep(end='2026-11-02T02:00:00.000Z', offset='-05:00')]}))


@pytest.mark.parametrize('offset', [None, '', 'EST', 5, '+25:00', '-05:99', '05:00'])
def test_an_offset_that_cannot_be_read_is_utc(offset):
    got = by_metric(samples_from_records({'sleep': [sleep(end='2026-11-02T02:00:00.000Z', offset=offset)]}))
    assert ('sleep_duration', '2026-11-02') in got


def test_an_offset_without_a_colon_and_an_instant_with_its_own_zone_are_read():
    got = by_metric(samples_from_records({'sleep': [sleep(end='2026-11-02T04:00:00+02:00', offset='-0500')]}))
    # 02:00 UTC, 21:00 the evening before in the record's zone.
    assert ('sleep_duration', '2026-11-01') in got


def test_a_workout_belongs_to_the_local_day_it_began_on_and_the_days_are_added():
    got = by_metric(samples_from_records({'workout': [
        workout(),                                                            # 17:00 local, 45 min
        workout(start='2026-11-03T03:00:00.000Z', end='2026-11-03T03:30:00.000Z'),  # 22:00 local on the 2nd
        workout(start='2026-11-03T15:00:00.000Z', end='2026-11-03T15:20:00.000Z'),
    ]}))
    assert got == {('workout_minutes', '2026-11-02'): 75, ('workout_minutes', '2026-11-03'): 20}


# ── Sleep: naps, sums and the main sleep ────────────────────────────────────

def test_a_days_sleeps_are_added_naps_included_and_the_breathing_rate_is_the_longest_nights():
    got = by_metric(samples_from_records({'sleep': [
        sleep(light=3, deep=1, rem=1, awake=0.5, in_bed=5.5, breath=14.0),
        sleep(end='2026-11-02T20:00:00.000Z', nap=True, light=1, deep=0, rem=0, awake=0.25, in_bed=1.25,
              breath=18.0),
        # A second, shorter night-time sleep the same day.
        sleep(end='2026-11-02T08:00:00.000Z', light=1, deep=0.5, rem=0.5, awake=0, in_bed=2, breath=16.0),
    ]}))
    assert got == {
        ('sleep_duration', '2026-11-02'): 8, ('sleep_light_duration', '2026-11-02'): 5,
        ('sleep_deep_duration', '2026-11-02'): 1.5, ('sleep_rem_duration', '2026-11-02'): 1.5,
        ('sleep_awake', '2026-11-02'): 0.75, ('sleep_time_in_bed', '2026-11-02'): 8.75,
        ('respiratory_rate', '2026-11-02'): 14.0,
    }


def test_a_day_of_naps_alone_has_sleep_and_no_breathing_rate():
    got = by_metric(samples_from_records({'sleep': [sleep(nap=True, light=1, deep=0, rem=0, awake=0, in_bed=1)]}))
    assert got == {('sleep_duration', '2026-11-02'): 1, ('sleep_light_duration', '2026-11-02'): 1,
                   ('sleep_time_in_bed', '2026-11-02'): 1}


# ── What is not read ────────────────────────────────────────────────────────

@pytest.mark.parametrize('state', ['PENDING_SCORE', 'UNSCORABLE', None, 'scored'])
def test_records_whoop_has_not_scored_are_not_read(state):
    assert samples_from_records({
        'cycle': [cycle(state=state)], 'recovery': [recovery(state=state)], 'sleep': [sleep(state=state)],
    }) == []


def test_a_workout_needs_only_its_start_and_end():
    assert by_metric(samples_from_records({'workout': [workout(score_state='UNSCORABLE')]})) == {
        ('workout_minutes', '2026-11-02'): 45}


def test_zero_and_missing_figures_are_no_figure():
    got = by_metric(samples_from_records({
        'cycle': [cycle(average_heart_rate=0, max_heart_rate=None)],
        'recovery': [recovery(resting_heart_rate=0, spo2_percentage=None, hrv_rmssd_milli=41)],
        'sleep': [sleep(breath=0, awake=0, in_bed=0, deep=0)],
    }))
    assert got == {('hrv_rmssd', '2026-11-02'): 41, ('sleep_duration', '2026-11-02'): 6,
                   ('sleep_light_duration', '2026-11-02'): 4, ('sleep_rem_duration', '2026-11-02'): 2,
                   ('skin_temperature', '2026-11-02'): 33.7, ('total_energy', '2026-11-02'): 1912.05}
    # A sleep with no time asleep is no sleep.
    assert samples_from_records({'sleep': [sleep(light=0, deep=0, rem=0)]}) == []


def test_a_workout_nobody_ended_or_that_runs_backwards_is_skipped():
    assert samples_from_records({'workout': [
        workout(end='2026-11-03T10:00:01.000Z'),                 # just over twelve hours
        workout(end='2026-11-02T21:00:00.000Z'),                 # ends before it starts
        workout(end=None), workout(start='yesterday'),
    ]}) == []
    assert by_metric(samples_from_records({'workout': [workout(end='2026-11-03T10:00:00.000Z')]})) == {
        ('workout_minutes', '2026-11-02'): 720}


def test_two_cycles_on_one_day_are_the_longer_ones_figures():
    short = cycle(cycle_id=2, start='2026-11-02T14:00:00.000Z', end='2026-11-02T16:00:00.000Z',
                  average_heart_rate=99, max_heart_rate=120)
    for order in ([cycle(), short], [short, cycle()]):
        assert by_metric(samples_from_records({'cycle': order})) == {
            ('hr_24h_mean', '2026-11-02'): 68, ('hr_24h_max', '2026-11-02'): 151,
            ('total_energy', '2026-11-02'): 1912.05}


def test_a_nap_gives_no_efficiency_consistency_or_debt():
    got = by_metric(samples_from_records({'sleep': [sleep(nap=True, extra=NIGHT)]}))
    assert not {key for key in got if key[0] in ('sleep_efficiency', 'sleep_consistency', 'sleep_debt')}


def test_a_night_with_no_debt_is_a_zero_debt_but_a_missing_figure_is_none():
    owed = lambda **score: by_metric(samples_from_records({'sleep': [sleep(extra=score)]}))
    assert owed(sleep_needed={'need_from_sleep_debt_milli': 0})[('sleep_debt', '2026-11-02')] == 0
    assert ('sleep_debt', '2026-11-02') not in owed(sleep_needed={})
    assert ('sleep_debt', '2026-11-02') not in owed(sleep_needed={'need_from_sleep_debt_milli': -5})


def test_the_energy_of_a_cycle_is_its_kilojoules_in_kcal():
    got = by_metric(samples_from_records({'cycle': [cycle(kilojoule=4184)]}))
    assert got[('total_energy', '2026-11-02')] == 1000
    assert ('total_energy', '2026-11-02') not in by_metric(samples_from_records({'cycle': [cycle(kilojoule=0)]}))


MALFORMED = [
    None, 'junk', 5, [], {}, {'score_state': 'SCORED'}, {'score_state': 'SCORED', 'score': 'high'},
    {'score_state': 'SCORED', 'score': {}, 'start': 5, 'end': [], 'timezone_offset': {}},
    {'id': {'a': 1}, 'cycle_id': ['x'], 'score_state': 'SCORED', 'score': {'stage_summary': 'none'},
     'start': '2026-13-45T99:00:00Z', 'end': 'never', 'created_at': 12},
    {'id': True, 'cycle_id': True, 'score_state': 'SCORED', 'start': '0001-01-01T00:00:00Z',
     'end': '0001-01-01T05:00:00Z', 'timezone_offset': '-14:00', 'created_at': '0001-01-01T00:00:00Z',
     'score': {'average_heart_rate': 'fast', 'max_heart_rate': True, 'resting_heart_rate': [],
               'hrv_rmssd_milli': float('nan'), 'spo2_percentage': float('inf'),
               'respiratory_rate': {}, 'stage_summary': {'total_light_sleep_time_milli': 'long'}}},
]


@pytest.mark.parametrize('kind', ['cycle', 'recovery', 'sleep', 'workout'])
def test_malformed_records_are_skipped_never_raised(kind):
    assert samples_from_records({kind: MALFORMED}) == []


@pytest.mark.parametrize('records', [None, [], 'x', {'cycle': None}, {'sleep': 'x', 'recovery': 5},
                                     {'stress': [{'a': 1}]}])
def test_an_answer_that_is_not_records_gives_nothing(records):
    assert samples_from_records(records) == []


def test_a_bad_record_beside_good_ones_costs_only_itself():
    got = by_metric(samples_from_records({'sleep': [None, {'score_state': 'SCORED'}, sleep()],
                                          'recovery': ['x', recovery()], 'cycle': [cycle(), 7]}))
    assert ('sleep_duration', '2026-11-02') in got and ('resting_hr', '2026-11-02') in got
    assert {s.date for s in samples_from_records({'sleep': [sleep()]})} == {date(2026, 11, 2)}


def test_a_recovery_without_its_cycle_is_filed_on_its_sleeps_day():
    """Cycles left unticked: the recovery goes on the day its sleep ended, not the UTC day it was made."""
    from omop_core.services.whoop_parser import samples_from_records
    records = {
        'sleep': [{'id': 's1', 'start': '2026-11-30T12:00:00.000Z', 'end': '2026-11-30T20:00:00.000Z',
                   'timezone_offset': '+11:00', 'nap': False, 'score_state': 'SCORED',
                   'score': {'stage_summary': {'total_light_sleep_time_milli': 4 * 3600000,
                                               'total_slow_wave_sleep_time_milli': 3600000,
                                               'total_rem_sleep_time_milli': 3600000}}}],
        'recovery': [{'cycle_id': 99, 'sleep_id': 's1', 'created_at': '2026-11-30T20:05:00.000Z',
                      'score_state': 'SCORED', 'score': {'resting_heart_rate': 52}}],
    }
    found = {(s.metric_key, s.date.isoformat()): s.value for s in samples_from_records(records)}
    assert found[('resting_hr', '2026-12-01')] == 52


# ── Skin temperature against the wearer's own baseline (#3375) ───────────────

def _nights(last, temperatures):
    """day -> temperature for the nights ending on *last*, oldest first."""
    return {last - timedelta(days=back): value for back, value in enumerate(reversed(temperatures))}


def _deviations(nights, since):
    return {s.date: s.value for s in skin_temperature_deviations(nights, since)}


def test_a_night_is_measured_against_the_mean_of_the_wearers_earlier_nights():
    last = date(2026, 11, 20)
    nights = _nights(last, [33.0] * 7 + [33.4] * 7 + [33.9])
    samples = skin_temperature_deviations(nights, last)
    # 14 earlier nights at a mean of 33.2; the night itself is no part of its baseline.
    assert [(s.metric_key, s.date, s.value) for s in samples] == [
        ('skin_temperature_deviation', last, 0.7)]


def test_a_night_cooler_than_usual_is_below_zero_and_one_on_the_baseline_is_zero():
    last = date(2026, 11, 20)
    assert _deviations(_nights(last, [33.5] * 14 + [33.1]), last) == {last: -0.4}
    assert _deviations(_nights(last, [33.5] * 15), last) == {last: 0.0}


def test_too_few_earlier_nights_are_no_baseline():
    last = date(2026, 11, 20)
    assert MIN_BASELINE_NIGHTS == 14
    assert _deviations(_nights(last, [33.0] * 13 + [34.0]), last) == {}
    assert _deviations({}, last) == {}


def test_a_later_night_never_moves_an_earlier_nights_figure():
    last = date(2026, 11, 20)
    nights = _nights(last, [33.0] * 14 + [33.3])
    before = _deviations(nights, last)
    nights[last + timedelta(days=1)] = 36.0
    assert _deviations(nights, last)[last] == before[last] == 0.3


def test_nights_older_than_the_baseline_span_do_not_count():
    last = date(2026, 11, 20)
    # Fourteen nights, all more than 90 days back: no baseline for the night.
    old = {last - timedelta(days=BASELINE_DAYS + 1 + back): 31.0 for back in range(14)}
    assert _deviations({**old, last: 33.0}, last) == {}
    # The night exactly 90 days back is still within it.
    edge = {last - timedelta(days=BASELINE_DAYS - back): 33.0 for back in range(14)}
    assert _deviations({**edge, last: 33.5}, last) == {last: 0.5}


def test_only_nights_on_or_after_the_first_day_wanted_get_a_figure():
    last = date(2026, 11, 20)
    nights = _nights(last, [33.0] * 20)
    since = last - timedelta(days=2)
    assert sorted(_deviations(nights, since)) == [since, since + timedelta(days=1), last]


def test_gaps_between_nights_are_not_filled():
    # A band worn every other night: a baseline of the nights there are.
    last = date(2026, 11, 20)
    nights = {last - timedelta(days=2 * back): 33.0 for back in range(1, 15)}
    nights[last] = 33.25
    assert _deviations(nights, last) == {last: 0.25}
