"""Parser for an Oura Ring data export (#2889).

Oura's Membership Hub exports a member's data as a zip of CSV files that
follow the Oura API V2 data models, durations in seconds. The file names and
the columns read here are the API V2 ones. They have **not been checked
against a real export**, so a file or column that is not there is skipped,
never guessed at.

What is read:

* ``dailyactivity``: steps, active energy (``active_calories``) and basal energy (``total_calories``
  less ``active_calories``) and distance (``equivalent_walking_distance``, an
  estimate);
* ``sleepmodel``: sleep duration (the day's sessions added) and, from the
  day's longest session, average HRV (RMSSD, stored as such and never as
  SDNN), lowest heart rate (the resting heart rate Oura reports) and average
  breathing rate;
* ``dailyspo2``: average SpO2 and the breathing disturbance index; ``vo2max``: VO2 max;
  ``dailyreadiness``: the skin temperature deviation. The day's longest sleep also gives its
  efficiency, and ``dailyactivity`` the day's total energy (``total_calories``).

Not read: Oura's scores (sleep, readiness), stress, resilience and the
heart-rate series. Its "equivalent walking distance" is an estimate from
activity, not a distance walked: it is stored as ``distance`` (km) under
Oura's own code, whose mapping is classed an algorithmic estimate.
"""
import csv
import io
import logging
import re
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone as dt_timezone

from omop_core.services.wearable_parsers import CUMULATIVE_METRICS, WearableSample

logger = logging.getLogger(__name__)

# A real export is a few MB; the whole archive is read into memory in a request.
MAX_MEMBER_BYTES = 50 * 1024 * 1024    # one CSV, uncompressed
MAX_TOTAL_BYTES = 150 * 1024 * 1024    # every CSV of one upload
MAX_MEMBERS = 200
# Sleep sessions Oura marks as removed or as rest are not sleep.
NOT_SLEEP = frozenset({'deleted', 'rest'})

# What the parser refuses, by reason. The text shown to a patient is looked up
# here and never taken from an exception, so nothing an exception carries (a
# file name, a stack) can reach a response.
REFUSALS = {
    'not_zip': 'Uploaded file is not a valid ZIP archive.',
    'too_many': 'The archive holds too many files.',
    'too_large': 'The archive is too large once unpacked.',
    'member_too_large': 'A file in the archive is too large once unpacked.',
    'no_files': 'No Oura export files found (dailyactivity, sleepmodel, dailyspo2 or vo2max).',
}


class OuraExportRefused(ValueError):
    """The upload is not an Oura export this parser can read; ``reason`` is a key of ``REFUSALS``."""

    def __init__(self, reason: str):
        super().__init__(REFUSALS[reason])
        self.reason = reason


_KINDS = {
    'dailyactivity': 'activity', 'sleepmodel': 'sleep', 'sleep': 'sleep_alt',
    'dailyspo2': 'spo2', 'vo2max': 'vo2', 'dailyreadiness': 'readiness',
}


def file_kind(filename: str) -> str | None:
    """Which Oura document a file holds, from its name: ``dailyactivity.csv``,
    ``daily_activity.csv`` and ``DailyActivity.csv`` are one kind."""
    base = filename.replace('\\', '/').rsplit('/', 1)[-1].lower()
    if not base.endswith('.csv') or base.startswith('.'):
        return None
    stem = re.sub(r'\s*\(\d+\)$', '', base[:-4])      # "dailyactivity (1)"
    return _KINDS.get(''.join(ch for ch in stem if ch.isalnum()))


def _rows(text: str):
    """The rows of one CSV as dicts keyed by lower-cased header. Oura's export
    separates with ``;``; a comma file is read as well."""
    text = text.lstrip('﻿')
    first = text.split('\n', 1)[0]
    delimiter = ';' if first.count(';') > first.count(',') else ','
    for row in csv.DictReader(io.StringIO(text), delimiter=delimiter):
        yield {(key or '').strip().lower(): value.strip()
               for key, value in row.items() if isinstance(value, str)}


def _number(raw) -> float | None:
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float('inf') else None


def _day(raw) -> date | None:
    if not isinstance(raw, str):
        return None
    try:
        return datetime.strptime(raw[:10], '%Y-%m-%d').date()
    except ValueError:
        return None


def _spo2(raw) -> float | None:
    """A day's average SpO2: a plain number, or the ``average`` of the object
    API V2 nests it in (``spo2_percentage``), as JSON from the API or as text
    in a CSV cell."""
    if isinstance(raw, dict):
        raw = raw.get('average')
    if isinstance(raw, bool):
        return None
    number = _number(raw)
    if number is not None:
        return number
    if not isinstance(raw, str):
        return None
    match = re.search(r'average["\']?\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)', raw or '')
    return float(match.group(1)) if match else None


def _collect(kind: str, rows, daily, sleep_sessions, open_day=None) -> None:
    for row in rows:
        day = _day(row.get('day'))
        if day is None:
            continue
        if kind == 'activity':
            steps = _number(row.get('steps'))
            calories = _number(row.get('active_calories'))
            # A day with nothing in it (the ring not worn, today not yet synced)
            # is no reading: stored as 0 it would pull every average down.
            if not any(value for value in (steps, calories)):
                continue
            # Oura's total_calories is the day's whole expenditure, active
            # energy included, so what is left is the basal part.
            total = _number(row.get('total_calories'))
            # The open day's total is a partial day (800 kcal at 9 am): it would pull the 30-day
            # means down, so total and basal energy wait for the next sync, as WHOOP's open
            # cycle does. ``open_day`` is the wearer's local today (see ``_open_day``).
            if total and (open_day is None or day < open_day):
                daily['total_energy'][day] = [total]
                if calories is not None and total > calories:
                    daily['basal_energy'][day] = [total - calories]
            meters = _number(row.get('equivalent_walking_distance'))
            if meters:
                daily['distance'][day] = [meters / 1000.0]
            sedentary = _number(row.get('sedentary_time'))
            if sedentary:
                daily['sedentary_time'][day] = [sedentary / 3600.0]
            # One row per day: a repeated day is the later row, not a second total.
            for metric, value in (('steps', steps), ('active_energy', calories)):
                if value is not None:
                    daily[metric][day] = [value]
        elif kind == 'sleep':
            if str(row.get('type') or '').lower() in NOT_SLEEP:
                continue
            sleep_sessions[day].append({
                'seconds': _number(row.get('total_sleep_duration')),
                'hrv': _number(row.get('average_hrv')),
                'heart_rate': _number(row.get('lowest_heart_rate')),
                'breath': _number(row.get('average_breath')),
                'deep': _number(row.get('deep_sleep_duration')),
                'light': _number(row.get('light_sleep_duration')),
                'rem': _number(row.get('rem_sleep_duration')),
                'awake': _number(row.get('awake_time')),
                'latency': _number(row.get('latency')),
                'in_bed': _number(row.get('time_in_bed')),
                'efficiency': _number(row.get('efficiency')),
            })
        elif kind == 'spo2':
            value = _spo2(row.get('spo2_percentage') or row.get('spo2_percentage.average'))
            if value is not None:
                daily['spo2'][day] = [value]
            # Disturbances per hour of the night; 0 is a figure (a quiet night).
            disturbances = _number(row.get('breathing_disturbance_index'))
            if disturbances is not None:
                daily['breathing_disturbance_index'][day] = [disturbances]
        elif kind == 'readiness':
            # The night's skin temperature against the person's own baseline, in degrees.
            deviation = _number(row.get('temperature_deviation'))
            if deviation is not None:
                daily['skin_temperature_deviation'][day] = [deviation]
        elif kind == 'vo2':
            value = _number(row.get('vo2_max'))
            if value is not None:
                daily['vo2_max'][day] = [value]


# A day's heart-rate series must have at least this many 5-minute samples to
# stand for the day (a full day is about 288): a short part of a day has no
# honest mean, lowest or highest. Today counts once it has that many, as a
# Garmin daily does; the next sync reads the day again (oura_oauth's
# ``synced_through``) and replaces it with its fuller figures. Days are UTC days.
MIN_HEARTRATE_SAMPLES = 100


def _collect_heartrate(items, today, daily) -> None:
    """Daily mean, lowest and highest heart rate from API samples
    (``{"bpm", "timestamp"}``). Only days up to ``today`` with enough samples."""
    by_day: dict[date, list[float]] = defaultdict(list)
    for item in items:
        bpm, day = _number(item.get('bpm')), _day(item.get('timestamp'))
        if bpm and bpm > 0 and day is not None and (today is None or day <= today):
            by_day[day].append(bpm)
    for day, values in by_day.items():
        if len(values) >= MIN_HEARTRATE_SAMPLES:
            daily['hr_24h_mean'][day] = [sum(values) / len(values)]
            daily['hr_24h_min'][day] = [min(values)]
            daily['hr_24h_max'][day] = [max(values)]


def _moment(raw) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace('Z', '+00:00'))
    except ValueError:
        return None


# A workout longer than this is a session nobody ended, not exercise.
MAX_WORKOUT_MINUTES = 12 * 60.0


def _collect_workouts(items, daily) -> None:
    """A day's workout minutes from the API's ``workout`` documents: each one's
    ``start_datetime`` to ``end_datetime``, added over the day it is filed on."""
    for item in items:
        day = _day(item.get('day'))
        start, end = _moment(item.get('start_datetime')), _moment(item.get('end_datetime'))
        if day is None or start is None or end is None or (start.tzinfo is None) != (end.tzinfo is None):
            continue
        minutes = (end - start).total_seconds() / 60.0
        if 0 < minutes <= MAX_WORKOUT_MINUTES:
            daily['workout_minutes'][day].append(minutes)


def _members(file_bytes: bytes, filename: str) -> list[tuple[str, bytes]]:
    """The CSV files of the upload: the file itself, or those in the zip."""
    if filename.lower().endswith('.csv'):
        return [(filename, file_bytes)]
    try:
        archive = zipfile.ZipFile(io.BytesIO(file_bytes))
    except zipfile.BadZipFile:
        raise OuraExportRefused('not_zip')
    infos = [info for info in archive.infolist() if not info.is_dir()]
    if len(infos) > MAX_MEMBERS:
        raise OuraExportRefused('too_many')
    wanted = [info for info in infos if file_kind(info.filename)]
    # Zip bomb protection, on what the archive says and on what is read.
    if sum(info.file_size for info in wanted) > MAX_TOTAL_BYTES:
        raise OuraExportRefused('too_large')
    members = []
    for info in wanted:
        if info.file_size > MAX_MEMBER_BYTES:
            raise OuraExportRefused('member_too_large')
        with archive.open(info) as handle:
            data = handle.read(MAX_MEMBER_BYTES + 1)
        if len(data) > MAX_MEMBER_BYTES:
            raise OuraExportRefused('member_too_large')
        members.append((info.filename, data))
    return members


def _samples(daily, sleep_sessions) -> list[WearableSample]:
    """The day values of what :func:`_collect` gathered: the sleep sessions of a
    day added up, the HRV, resting heart rate and breathing rate of its longest,
    and every other metric as one value per day. Shared by the export and the
    API, so a day reads the same whichever way it arrived."""
    for day, sessions in sleep_sessions.items():
        timed = [s for s in sessions if s['seconds'] and s['seconds'] > 0]
        if not timed:
            continue
        daily['sleep_duration'][day].append(sum(s['seconds'] for s in timed) / 3600.0)
        # Time in each stage, added over the day's sessions like the duration.
        for metric, key in (('sleep_deep_duration', 'deep'), ('sleep_light_duration', 'light'),
                            ('sleep_rem_duration', 'rem'), ('sleep_awake', 'awake')):
            seconds = sum(s[key] for s in timed if s.get(key))
            if seconds > 0:
                daily[metric][day].append(seconds / 3600.0)
        in_bed = sum(s['in_bed'] for s in timed if s.get('in_bed'))
        if in_bed > 0:
            daily['sleep_time_in_bed'][day].append(in_bed / 3600.0)
        main = max(timed, key=lambda s: s['seconds'])
        # Oura writes 0 where it has no figure.
        for metric, key in (('hrv_rmssd', 'hrv'), ('resting_hr', 'heart_rate'),
                            ('respiratory_rate', 'breath'), ('sleep_efficiency', 'efficiency')):
            if main[key]:
                daily[metric][day].append(main[key])
    return [
        WearableSample(metric_key=metric, date=d,
                       value=round(sum(values) if metric in CUMULATIVE_METRICS
                                   else sum(values) / len(values), 2))
        for metric, by_day in daily.items() for d, values in by_day.items()
    ]


def _open_day(activity, today, now=None) -> date | None:
    """The day still being lived, in the wearer's own zone, or None when nothing is open.

    Oura's ``day`` is the wearer's local date, so the server's UTC date is the wrong
    "today" for a user in the evening in the Americas or the morning east of UTC. The
    zone comes from the offset on the activity documents' own ``timestamp``; without
    one, only the newest fetched day is held back, and only when it is within a day of
    the server's date (so it could be today). ``today`` None (a file import) holds
    nothing back.
    """
    if today is None:
        return None
    offset = None
    newest = None
    for row in activity:
        day = _day(row.get('day'))
        if day is None:
            continue
        stamp = row.get('timestamp')
        try:
            moment = datetime.fromisoformat(stamp.replace('Z', '+00:00')) if isinstance(stamp, str) else None
        except ValueError:
            moment = None
        if newest is None or day >= newest:
            newest = day
            offset = moment.utcoffset() if moment is not None and moment.tzinfo else offset
    if offset is not None:
        return ((now or datetime.now(dt_timezone.utc)) + offset).date()
    if newest is not None and newest >= today - timedelta(days=1):
        return newest
    return None


def samples_from_documents(documents: dict[str, list], today: date | None = None,
                           now: datetime | None = None) -> list[WearableSample]:
    """Daily samples from what Oura's API returned, by document kind
    (``activity``, ``sleep``, ``spo2``, ``vo2``, ``readiness``): the JSON objects of
    ``daily_activity``, ``sleep``, ``daily_spo2``, ``vO2_max`` and ``daily_readiness``. They are
    read as the export's rows are, since the export follows the same data
    models. A document that is not an object is skipped."""
    daily: dict[str, dict[date, list[float]]] = defaultdict(lambda: defaultdict(list))
    sleep_sessions: dict[date, list[dict]] = defaultdict(list)
    open_day = _open_day([i for i in documents.get('activity') or () if isinstance(i, dict)], today, now)
    for kind, items in documents.items():
        if kind in ('activity', 'sleep', 'spo2', 'vo2', 'readiness'):
            _collect(kind, (item for item in items if isinstance(item, dict)), daily, sleep_sessions, open_day)
    _collect_heartrate([i for i in documents.get('heartrate') or () if isinstance(i, dict)], today, daily)
    _collect_workouts([i for i in documents.get('workout') or () if isinstance(i, dict)], daily)
    return _samples(daily, sleep_sessions)


def parse_oura_export(file_bytes: bytes, filename: str = '') -> list[WearableSample]:
    """Daily samples from an Oura export: the zip, or one of its CSV files.

    Raises ``OuraExportRefused`` (a ``ValueError``) for a zip that is not one, or holds none of the
    files read.
    """
    daily: dict[str, dict[date, list[float]]] = defaultdict(lambda: defaultdict(list))
    sleep_sessions: dict[date, list[dict]] = defaultdict(list)
    members = [(name, data) for name, data in _members(file_bytes, filename) if file_kind(name)]
    # ``sleepmodel`` is the sleep file; a plain ``sleep`` file is read only when
    # it is the only one, never added to it.
    if any(file_kind(name) == 'sleep' for name, _data in members):
        members = [(name, data) for name, data in members if file_kind(name) != 'sleep_alt']
    found = 0
    for name, data in members:
        kind = file_kind(name)
        if kind == 'sleep_alt':
            kind = 'sleep'
        found += 1
        _collect(kind, _rows(data.decode('utf-8', errors='replace')), daily, sleep_sessions)
    if not found:
        raise OuraExportRefused('no_files')

    samples = _samples(daily, sleep_sessions)
    logger.info('oura_parsed samples=%d metrics=%s', len(samples), sorted(daily))
    return samples
