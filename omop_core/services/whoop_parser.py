"""Day values from what WHOOP's API returns (``whoop_oauth.fetch_days``).

Pure functions over the JSON records of four collections, named as WHOOP's
developer documentation names them (API v2). They have **not been checked
against a live account**, so a record or a field that is not there, or is not
in the shape expected, is skipped, never guessed at, and never an error.

What is read, onto the metric keys the other devices use:

* ``recovery``: resting heart rate, HRV (RMSSD, in milliseconds, stored as such
  and never as SDNN) and SpO2, on the day of the recovery's cycle;
* ``cycle``, once it has ended: the mean and the highest heart rate of the day;
* ``sleep``: time asleep and in each stage, time awake and time in bed, added
  over the sleeps that ended on a day (naps included), and the breathing rate
  of the day's longest sleep that is not a nap;
* ``cycle`` also gives its whole energy (``kilojoule``, stored as ``total_energy`` in kcal);
  ``recovery`` the night's skin temperature (``skin_temperature``); and the longest sleep that
  is not a nap its efficiency, consistency and the sleep debt it carried (``sleep_efficiency``,
  ``sleep_consistency``, ``sleep_debt``);
* ``cycle`` also gives ``steps``: its ``step_count``, from waking to the next
  waking, so it can differ from a midnight-to-midnight count.
* ``workout``: the minutes from start to end, added over the day they began on,
  and, for a scored one, the minutes in heart-rate zones 3 to 5 as ``active_minutes``.

Only records WHOOP has scored (``score_state`` ``SCORED``) are read; a workout
needs only its start and end. A 0 or a missing figure is no figure.

A day is a local day: the record's instant moved by its ``timezone_offset``
(UTC when there is none that can be read). A cycle runs from one sleep onset
to the next, so it begins the evening before the day it describes: its day is
the local date twelve hours after its start.

WHOOP gives the night's skin temperature itself, where Oura and Garmin give its difference
from the wearer's baseline. :func:`skin_temperature_deviations` works that difference out
from the wearer's own earlier nights, so the three feed one metric
(``skin_temperature_deviation``); the temperature is stored as it arrives as well.

Not read: WHOOP's own scores (recovery, strain, sleep performance), workout energy and distance, and the body measurements and profile. Blood pressure is not
in WHOOP's API at all.
"""
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from omop_core.services.oura_parser import MAX_WORKOUT_MINUTES, _moment, _number
from omop_core.services.wearable_parsers import CUMULATIVE_METRICS, WearableSample

SCORED = 'SCORED'
# A cycle's day is the local date this long after it began.
CYCLE_DAY_SHIFT = timedelta(hours=12)
_OFFSET = re.compile(r'([+-])(\d{2}):?(\d{2})')
_MS_PER_HOUR = 3_600_000.0
KILOJOULES_PER_KCAL = 4.184

# stage_summary field -> the metric its hours are stored as.
_STAGES = (
    ('total_light_sleep_time_milli', 'sleep_light_duration'),
    ('total_slow_wave_sleep_time_milli', 'sleep_deep_duration'),
    ('total_rem_sleep_time_milli', 'sleep_rem_duration'),
    ('total_awake_time_milli', 'sleep_awake'),
    ('total_in_bed_time_milli', 'sleep_time_in_bed'),
)
_ASLEEP = ('total_light_sleep_time_milli', 'total_slow_wave_sleep_time_milli', 'total_rem_sleep_time_milli')


def _figure(raw) -> float | None:
    """A positive number, else None: WHOOP's 0 and a missing field are no figure."""
    if isinstance(raw, bool):
        return None
    number = _number(raw)
    return number if number is not None and number > 0 else None


def _offset(raw) -> timedelta:
    """``-05:00`` as a timedelta; UTC for anything else."""
    match = _OFFSET.fullmatch(raw.strip()) if isinstance(raw, str) else None
    if match is None:
        return timedelta(0)
    hours, minutes = int(match.group(2)), int(match.group(3))
    if hours > 14 or minutes > 59:
        return timedelta(0)
    delta = timedelta(hours=hours, minutes=minutes)
    return -delta if match.group(1) == '-' else delta


def _instant(raw) -> datetime | None:
    """An ISO 8601 instant in UTC (one with no zone is read as UTC)."""
    moment = _moment(raw)
    if moment is None:
        return None
    try:
        return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def _local_day(instant: datetime, offset: timedelta, shift: timedelta = timedelta(0)) -> date | None:
    try:
        return (instant + offset + shift).date()
    except OverflowError:
        return None


def _score(record) -> dict | None:
    """The score of a record WHOOP has scored, else None."""
    score = record.get('score')
    return score if record.get('score_state') == SCORED and isinstance(score, dict) else None


def _cycle_days(cycles) -> dict:
    """``{cycle id: its day}`` for every cycle with a start, open ones included:
    today's recovery belongs to a cycle that has not ended."""
    days = {}
    for cycle in cycles:
        start = _instant(cycle.get('start'))
        day = _local_day(start, _offset(cycle.get('timezone_offset')), CYCLE_DAY_SHIFT) if start else None
        cycle_id = cycle.get('id')
        if day is not None and isinstance(cycle_id, (int, str)) and not isinstance(cycle_id, bool):
            days[str(cycle_id)] = day
    return days


def _collect_cycles(cycles, daily) -> None:
    """Mean and highest heart rate of each completed, scored cycle. Two cycles
    on one day (a short one beside the day's own) are the longer one's."""
    longest: dict[date, timedelta] = {}
    for cycle in cycles:
        score, start, end = _score(cycle), _instant(cycle.get('start')), _instant(cycle.get('end'))
        if score is None or start is None or end is None or end <= start:
            continue
        day = _local_day(start, _offset(cycle.get('timezone_offset')), CYCLE_DAY_SHIFT)
        if day is None or (day in longest and longest[day] >= end - start):
            continue
        kilojoule = _figure(score.get('kilojoule'))
        figures = {'hr_24h_mean': _figure(score.get('average_heart_rate')),
                   'hr_24h_max': _figure(score.get('max_heart_rate')),
                   # The cycle's whole expenditure, resting and active, in kcal.
                   'total_energy': kilojoule / KILOJOULES_PER_KCAL if kilojoule else None}
        if not any(figures.values()):
            continue
        longest[day] = end - start
        for metric, value in figures.items():
            daily[metric].pop(day, None)
            if value is not None:
                daily[metric][day] = [value]


def _collect_steps(cycles, daily) -> None:
    """A cycle's ``step_count`` (WHOOP added it to the cycle on 2026-09-23, under
    the ``read:cycles`` scope). It counts from waking to the next waking, so it
    is filed on the cycle's day like the heart rate, and it needs neither a score
    nor an end: today's cycle holds the steps so far, which the next sync
    replaces. Null (the strap was not worn) and 0 are no figure. Of two cycles
    on one day the larger count stands."""
    for cycle in cycles:
        steps, start = _figure(cycle.get('step_count')), _instant(cycle.get('start'))
        day = _local_day(start, _offset(cycle.get('timezone_offset')), CYCLE_DAY_SHIFT) if start else None
        if steps is None or day is None:
            continue
        if not daily['steps'][day] or daily['steps'][day][0] < steps:
            daily['steps'][day] = [steps]


def _collect_recoveries(recoveries, cycle_days, sleep_days, daily) -> None:
    for recovery in recoveries:
        score = _score(recovery)
        if score is None:
            continue
        cycle_id = recovery.get('cycle_id')
        day = cycle_days.get(str(cycle_id)) if cycle_id is not None and not isinstance(cycle_id, bool) else None
        if day is None:
            # Its cycle was not read (the patient left cycles unticked): the
            # day of the sleep it scores, as the sleep itself is filed.
            day = sleep_days.get(str(recovery.get('sleep_id')))
        if day is None:
            # Neither was read: the UTC day the recovery was made on.
            created = _instant(recovery.get('created_at'))
            day = created.date() if created else None
        if day is None:
            continue
        for metric, key in (('resting_hr', 'resting_heart_rate'), ('hrv_rmssd', 'hrv_rmssd_milli'),
                            ('spo2', 'spo2_percentage'), ('skin_temperature', 'skin_temp_celsius')):
            value = _figure(score.get(key))
            if value is not None:
                # One recovery per cycle: a repeated day is the later record.
                daily[metric][day] = [value]


def _sleep_days(sleeps) -> dict:
    """sleep id -> the local day it ended on, for a recovery whose cycle was not read."""
    days = {}
    for sleep in sleeps:
        end = _instant(sleep.get('end'))
        if end is not None and sleep.get('id') is not None:
            days[str(sleep['id'])] = _local_day(end, _offset(sleep.get('timezone_offset')))
    return days


def _collect_sleeps(sleeps, daily) -> None:
    by_day: dict[date, list[dict]] = defaultdict(list)
    for sleep in sleeps:
        score, end = _score(sleep), _instant(sleep.get('end'))
        stages = score.get('stage_summary') if score else None
        if end is None or not isinstance(stages, dict):
            continue
        day = _local_day(end, _offset(sleep.get('timezone_offset')))
        asleep = sum(_figure(stages.get(key)) or 0.0 for key in _ASLEEP)
        if day is None or asleep <= 0:
            continue
        needed = score.get('sleep_needed')
        debt = needed.get('need_from_sleep_debt_milli') if isinstance(needed, dict) else None
        by_day[day].append({'asleep': asleep, 'stages': stages, 'nap': sleep.get('nap') is True,
                            'breath': _figure(score.get('respiratory_rate')),
                            'efficiency': _figure(score.get('sleep_efficiency_percentage')),
                            'consistency': _figure(score.get('sleep_consistency_percentage')),
                            # 0 is a figure here: a night with no debt to make up.
                            'debt': _number(debt) / _MS_PER_HOUR if _number(debt) is not None and _number(debt) >= 0 else None})
    for day, sessions in by_day.items():
        daily['sleep_duration'][day].append(sum(s['asleep'] for s in sessions) / _MS_PER_HOUR)
        for key, metric in _STAGES:
            millis = sum(_figure(s['stages'].get(key)) or 0.0 for s in sessions)
            if millis > 0:
                daily[metric][day].append(millis / _MS_PER_HOUR)
        nights = [s for s in sessions if not s['nap']]
        if nights:
            main = max(nights, key=lambda s: s['asleep'])
            if main['breath'] is not None:
                daily['respiratory_rate'][day].append(main['breath'])
            for metric, key in (('sleep_efficiency', 'efficiency'), ('sleep_consistency', 'consistency'),
                                ('sleep_debt', 'debt')):
                if main[key] is not None:
                    daily[metric][day].append(main[key])


# WHOOP's heart-rate zones of a workout (``zone_durations``): zone 3 begins at
# 70% of the member's maximum heart rate, where moderate effort ends and brisk
# begins. Time in zones 3 to 5 is what Garmin and Apple call exercise minutes.
_EXERCISE_ZONES = ('zone_three_milli', 'zone_four_milli', 'zone_five_milli')
_MS_PER_MINUTE = 60_000.0


def _exercise_minutes(workout) -> float | None:
    """Minutes spent in zones 3 to 5 of a scored workout, else None."""
    score = _score(workout)
    zones = score.get('zone_durations') if score else None
    if not isinstance(zones, dict):
        return None
    millis = sum(_figure(zones.get(key)) or 0.0 for key in _EXERCISE_ZONES)
    return millis / _MS_PER_MINUTE if millis > 0 else None


def _collect_workouts(workouts, daily) -> None:
    for workout in workouts:
        start, end = _instant(workout.get('start')), _instant(workout.get('end'))
        if start is None or end is None:
            continue
        day = _local_day(start, _offset(workout.get('timezone_offset')))
        minutes = (end - start).total_seconds() / 60.0
        if day is not None and 0 < minutes <= MAX_WORKOUT_MINUTES:
            daily['workout_minutes'][day].append(minutes)
            exercise = _exercise_minutes(workout)
            if exercise is not None:
                # Never more than the workout lasted.
                daily['active_minutes'][day].append(min(exercise, minutes))


def _records(records, kind) -> list:
    items = records.get(kind) if isinstance(records, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, (list, tuple)) else []


def samples_from_records(records: dict[str, list]) -> list[WearableSample]:
    """Daily samples from what WHOOP's API returned, by kind (``cycle``,
    ``recovery``, ``sleep``, ``workout``). Anything that is not a record in the
    documented shape is skipped."""
    daily: dict[str, dict[date, list[float]]] = defaultdict(lambda: defaultdict(list))
    cycles = _records(records, 'cycle')
    _collect_cycles(cycles, daily)
    _collect_steps(cycles, daily)
    sleeps = _records(records, 'sleep')
    _collect_recoveries(_records(records, 'recovery'), _cycle_days(cycles), _sleep_days(sleeps), daily)
    _collect_sleeps(sleeps, daily)
    _collect_workouts(_records(records, 'workout'), daily)
    return [
        WearableSample(metric_key=metric, date=day,
                       value=round(sum(values) if metric in CUMULATIVE_METRICS
                                   else sum(values) / len(values), 2))
        for metric, by_day in daily.items() for day, values in by_day.items() if values
    ]


#: The nights before a night that are its baseline: the wearer's own, as WHOOP's app takes them.
BASELINE_DAYS = 90
#: A night with fewer earlier nights than this has no baseline, and so no deviation.
MIN_BASELINE_NIGHTS = 14


def skin_temperature_deviations(nights: dict[date, float], since: date) -> list[WearableSample]:
    """Each night's skin temperature less the wearer's baseline, in degrees Celsius.

    *nights* is every night known for the wearer, stored or just read: day ->
    temperature. A night's baseline is the mean of the nights in the
    :data:`BASELINE_DAYS` before it, and never the night itself or a later one,
    so a night's figure does not move as later nights arrive. A night on or
    after *since* with at least :data:`MIN_BASELINE_NIGHTS` such nights gets a
    sample; the others get none: a few nights are not a baseline.

    This is this server's arithmetic, not a figure WHOOP reports: WHOOP's API
    gives only the temperature.
    """
    days = sorted(nights)
    samples = []
    for day in days:
        if day < since:
            continue
        earlier = [nights[d] for d in days if day - timedelta(days=BASELINE_DAYS) <= d < day]
        if len(earlier) >= MIN_BASELINE_NIGHTS:
            samples.append(WearableSample(
                metric_key='skin_temperature_deviation', date=day,
                value=round(nights[day] - sum(earlier) / len(earlier), 2)))
    return samples
