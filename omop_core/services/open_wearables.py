"""Speak the Open Wearables mobile SDK's protocol, without its server (#2810).

Apple HealthKit and Google Health Connect have no cloud API: only an app on
the phone can read them. Open Wearables (github.com/the-momentum/open-wearables)
ships SDKs that do, and they post what they read to fixed paths under
``{host}/api/v1/``. This deployment serves those paths itself, so an app built
on the SDK is pointed at this site and nothing else has to be run.

What the SDK calls, and what answers here (``patient_portal/api/open_wearables.py``):

==============================================  ==================================
``POST /sdk/users/{user_id}/sync``              a batch of records, sleep, workouts
``GET  /sdk/users/{user_id}/sync/status``       where the server says a sync stands
``POST /sdk/users/{user_id}/logs``              the SDK's own diagnostics (dropped)
``POST /token/refresh``                         a new access token
``DELETE /users/{user_id}/connections/{p}``     the user signed out in the app
``POST /invitation-code/redeem``                the app's exchange of a code for tokens
==============================================  ==================================

This module holds the rules, none of the HTTP: the credentials, the reading of
a sync body into per-day readings, and the running day totals.

**Raw records in, day values out.** The SDK sends every HealthKit sample: a
day's steps are hundreds of records in several batches, and a retry or a
re-export sends some twice. The patient's record wants one value per metric
per day, the same one the ``export.zip`` parser computes (a sum for the
cumulative metrics, a mean otherwise: ``CUMULATIVE_METRICS``). So each record
is counted once into ``OpenWearablesDay`` (by a short key of its id, kept
with its value while the day is open) and the day's value is recomputed and
written whenever it changes. A record's key and value are kept only until the
day is closed.

**One source cannot count the same moment twice** (#3394). An app that writes
into HealthKit may delete its samples and write them again as its device syncs:
new ids for the same time ranges. The SDK is told of the deleted samples and
does not send them on, so by id alone each rewrite is a new record and a day
grows to several times what was recorded. For a summed metric the records of a
named source are therefore also kept with their start and end, and of two that
overlap in time the one that arrived later stands (``apply_readings``). The
times sit beside the values, under one key of their own, so that the release
before this one still reads the day.

**A night of sleep is attributed to its wake date** (``NIGHT_START_SHIFT``):
time asleep, the stages, time awake, time in bed and efficiency all of one
night are on one day, whichever side of midnight each record started. Records of
nights a connection had already counted by the day they started keep that day
(``date_as_counted``).

**Nights are also counted differently** (#3309): time awake, time in bed and
sleep efficiency are not sums of records but the union of the night's sleep
spans, so those rows keep each span's start, end and source while the night is
open (``apply_nights``).

**Nothing here guesses.** A record type or unit this module does not know is
counted and reported, never stored under a nearby meaning.

Not verified against a live phone: the shapes are read from the SDK's and the
server's source (``open_wearables_ios_sdk``, ``backend/app/schemas/providers/
mobile_sdk``), not from a captured request.
"""
from __future__ import annotations

import bisect
import hashlib
import math
import re
import secrets
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone as dt_timezone
from typing import NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.core import signing
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from omop_core.services import workouts
from omop_core.services.mappings import APPLE_WATCH_METRICS
from omop_core.services.wearable_parsers import (
    CUMULATIVE_METRICS, WearableSample, _APPLE_PHONE_DURATION_TYPES, _APPLE_PHONE_TYPE_MAP,
    _APPLE_TYPE_MAP,
)

# ── Limits ──────────────────────────────────────────────────────────────────

#: One sync body, read from the stream (not the form limit). The SDK pages by
#: record and Android sends a heart-rate record as one item per sample, so a
#: page is large; and the SDK sends a refused page again unchanged, for ever,
#: so this has to be above any page it builds.
MAX_SYNC_BYTES = 32 * 1024 * 1024
#: Readings kept from one body. Only what is read counts: the heart-rate
#: samples and workouts that are skipped cost nothing and are not limited. No
#: page an SDK builds reaches it (a page is a few thousand records).
MAX_ITEMS = 50000
#: Record keys kept for one metric on one day. A day of steps is hundreds of
#: records, of active energy a couple of thousand.
MAX_SEEN_PER_DAY = 6000
#: A day nothing has arrived for in this long is closed (``close_idle_days``).
CLOSE_AFTER = timedelta(days=45)
#: ... and sooner for a day already this far in the past: a backfill sends an
#: old day's records together, so its keys are not kept for weeks.
SETTLED_AFTER = timedelta(days=7)
CLOSE_SETTLED_AFTER = timedelta(days=1)
#: HealthKit arrived with iOS 8 in 2014; nothing real is older.
EARLIEST_DAY = date(2014, 1, 1)

ACCESS_TOKEN_SECONDS = 60 * 60
REFRESH_TOKEN_LIFETIME = timedelta(days=180)
CODE_LIFETIME = timedelta(minutes=15)
CODE_LENGTH = 8
#: Open Wearables' own alphabet: no 0 or O, no 1 or I.
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
MAX_DEVICES = 5

_ACCESS_SALT = 'open-wearables-access'
_CODE_SALT = 'open-wearables-code'
_REFRESH_PREFIX = 'owr_'
_CODE_RE = re.compile(rf'[{CODE_ALPHABET}]{{{CODE_LENGTH}}}')
_REFRESH_RE = re.compile(r'owr_[A-Za-z0-9_-]{40,128}')
_ACCESS_RE = re.compile(r'[\x21-\x7e]{20,1024}')

# ── Providers and record types ──────────────────────────────────────────────

APPLE, ANDROID = 'apple', 'android'
#: An Apple Watch, as the wearable writer's device type (#3390). Not a provider:
#: its records arrive in an iPhone's sync, and the ones the watch itself wrote
#: are counted a second time into days of their own (``watch_part``).
WATCH = 'watch'

#: The SDK's ``provider`` -> the wearable writer's device type. ``google`` is
#: what Health Connect was called before Open Wearables split the provider, and
#: deployed apps still send it. The Android SDK reads one store, never both,
#: and on a Galaxy phone that is Samsung Health unless the app chose Health
#: Connect: same record names, same units, so it is read the same way.
PROVIDER_DEVICE = {'apple': APPLE, 'health_connect': ANDROID, 'google': ANDROID, 'samsung': ANDROID}
PROVIDER_SLUGS = {'apple': 'apple', 'health_connect': 'health_connect',
                  'google': 'health_connect', 'samsung': 'samsung'}

#: History rows of an unattended sync are named ``<label> <YYYY-MM>``.
HISTORY_LABELS = {APPLE: 'Open Wearables sync (iPhone)', ANDROID: 'Open Wearables sync (Android)',
                  WATCH: 'Open Wearables sync (Apple Watch)'}

# Health Connect record types as the Android SDK names them -> metric key.
# HEART_RATE_VARIABILITY is RMSSD in Health Connect, never SDNN (#438).
# DISTANCE is left out: a Health Connect distance is walking, running and
# cycling together, which is not the walking-and-running metric.
_ANDROID_TYPE_MAP = {
    'STEP_COUNT': 'steps',
    'RESTING_HEART_RATE': 'resting_hr',
    'HEART_RATE_VARIABILITY': 'hrv_rmssd',
    'OXYGEN_SATURATION': 'spo2',
    'RESPIRATORY_RATE': 'respiratory_rate',
    'VO2_MAX': 'vo2_max',
    'FLOORS_CLIMBED': 'flights_climbed',
    'ACTIVE_CALORIES_BURNED': 'active_energy',
    'WEIGHT': 'body_mass',
}

_TYPE_MAPS = {APPLE: {**_APPLE_TYPE_MAP, **_APPLE_PHONE_TYPE_MAP}, ANDROID: _ANDROID_TYPE_MAP}

#: Sleep stages that are time asleep (Open Wearables' ``ASLEEP_STAGES``).
ASLEEP_STAGES = frozenset({'sleeping', 'light', 'deep', 'rem'})
#: The stages the SDK names, and the metric each is the time in (#2963). 'sleeping'
#: is asleep with no stage (an older watch, a phone): it is in the total only.
#: 'awake' and 'in_bed' are not part of that total (in bed is not sleep): they are
#: read as intervals into ``SleepSpan`` for the night's time awake, time in bed and
#: efficiency (#3309, ``apply_nights``).
SLEEP_STAGE_METRICS = {'light': 'sleep_light_duration', 'deep': 'sleep_deep_duration',
                       'rem': 'sleep_rem_duration'}
#: Metrics the night's intervals give (#3309), each stored with its spans on the
#: day the night is attributed to (``NIGHT_START_SHIFT``). ``sleep_night_asleep`` is
#: internal (never written): the night's time asleep as the union of its spans.
NIGHT_ASLEEP, NIGHT_AWAKE, NIGHT_IN_BED = 'sleep_night_asleep', 'sleep_awake', 'sleep_time_in_bed'
NIGHT_SPAN_KINDS = {'asleep': NIGHT_ASLEEP, 'awake': NIGHT_AWAKE, 'in_bed': NIGHT_IN_BED}
#: A span belongs to the night whose wake date is the local date of its start plus
#: this: a span from noon to noon the next day is one night, so 23:00 and 01:00 are
#: the same night and an afternoon nap goes with the night after it.
NIGHT_START_SHIFT = timedelta(hours=12)
#: Spans kept from one body, separately from ``MAX_ITEMS``.
MAX_SPANS = 50000
#: Metrics derived from a heart rate record's day: the lowest and highest
#: reading. An extremum needs no record keys (taking one again changes
#: nothing), so a day's keys can run out and the extremes stay right.
EXTREMA = {'heart_rate_min': ('heart_rate', min), 'heart_rate_max': ('heart_rate', max)}
#: A single record outside these is a sensor artifact, not a reading: it would
#: set the day's highest or lowest. Counted as rejected.
RECORD_BOUNDS = {'heart_rate': (20.0, 250.0)}
#: The longest a workout or mindful session can be taken to last.
MAX_SESSION = timedelta(days=1)
#: ... and the longest time any one record is taken to cover (``_Reader._covers``).
_MAX_COVERED_SECONDS = int(MAX_SESSION.total_seconds())
#: Sources kept for one metric on one day (``by_source``). A phone holds a
#: handful: itself, a watch, the apps that write into its health store.
MAX_SOURCES_PER_DAY = 50

# Units, as factors to the unit the stored row is in (the writer's unit_map).
# Only metrics that arrive in more than one unit are listed: for those an
# unknown unit is refused, because a mile stored as a kilometre is a wrong
# fact. Compared as sent: "Cal" is the kilocalorie HealthKit reports and "cal"
# is a thousandth of it.
_UNIT_FACTORS = {
    'distance': {'km': 1.0, 'm': 0.001, 'mi': 1.609344},
    'walking_speed': {'km/hr': 1.0, 'km/h': 1.0, 'm/s': 3.6, 'mi/hr': 1.609344, 'mph': 1.609344},
    'walking_step_length': {'cm': 1.0, 'm': 100.0, 'in': 2.54},
    'active_energy': {'kcal': 1.0, 'Cal': 1.0, 'kJ': 1 / 4.184},
    'basal_energy': {'kcal': 1.0, 'Cal': 1.0, 'kJ': 1 / 4.184},
    'body_mass': {'kg': 1.0, 'g': 0.001, 'lb': 0.45359237, 'lbs': 0.45359237},
    'active_minutes': {'min': 1.0, 'h': 60.0, 'hr': 60.0, 's': 1 / 60},
    # The phone sync's own (#2963). The SDK sends m, degC, W, cm, ms, count/min, m/s.
    'distance_cycling': {'m': 1.0, 'km': 1000.0, 'mi': 1609.344},
    'six_minute_walk_test_distance': {'m': 1.0, 'km': 1000.0, 'mi': 1609.344, 'ft': 0.3048},
    'body_temperature': {'degC': 1.0, '\u00b0C': 1.0, 'C': 1.0},
    'apple_sleeping_wrist_temperature': {'degC': 1.0, '\u00b0C': 1.0, 'C': 1.0},
    'running_power': {'W': 1.0},
    'cycling_power': {'W': 1.0},
    'running_vertical_oscillation': {'cm': 1.0, 'm': 100.0, 'mm': 0.1},
    'running_ground_contact_time': {'ms': 1.0, 's': 1000.0},
    'cycling_cadence': {'count/min': 1.0, 'rpm': 1.0},
    'cycling_speed': {'m/s': 3.6, 'km/hr': 1.0, 'km/h': 1.0, 'mph': 1.609344, 'mi/hr': 1.609344},
    'heart_rate': {'bpm': 1.0, 'count/min': 1.0},
    'heart_rate_recovery_one_minute': {'bpm': 1.0, 'count/min': 1.0},
    'body_mass_index': {'count': 1.0, 'kg/m2': 1.0, 'kg/m\u00b2': 1.0},
    'body_fat_percentage': {'%': 1.0, 'percent': 1.0},
    'height': {'cm': 1.0, 'm': 100.0, 'in': 2.54, 'ft': 30.48},
    'waist_circumference': {'cm': 1.0, 'm': 100.0, 'in': 2.54, 'ft': 30.48},
    'blood_pressure_systolic': {'mmHg': 1.0, 'mm[Hg]': 1.0},
    'blood_pressure_diastolic': {'mmHg': 1.0, 'mm[Hg]': 1.0},
}
# The SDK sends "%" on a 0-100 scale; a 0-1 fraction is HealthKit's own.
_PERCENT_METRICS = frozenset({'spo2', 'walking_double_support_pct', 'walking_asymmetry_percentage',
                              'body_fat_percentage'})

_OFFSET_RE = re.compile(r'([+-])(\d{2}):?(\d{2})')
_MAX_NAMES = 20
_MAX_SOURCE_CHARS = 120
_MAX_NAME_CHARS = 64


def enabled():
    """Whether this deployment answers the SDK at all."""
    return bool(getattr(settings, 'OPEN_WEARABLES_SYNC_ENABLED', True))


# ── Credentials ─────────────────────────────────────────────────────────────

def _digest(salt, value):
    """A keyed digest: a database dump holds nothing that can be presented."""
    return salted_hmac(salt, value, algorithm='sha256').hexdigest()


def new_code():
    """A connection code, as the patient reads it and as it is stored."""
    code = ''.join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    return code, _digest(_CODE_SALT, code)


def code_digest(code):
    """The stored form of what an app sent as a code, or None when it cannot be one."""
    if not isinstance(code, str):
        return None
    code = code.strip().upper()
    return _digest(_CODE_SALT, code) if _CODE_RE.fullmatch(code) else None


def new_refresh_token():
    """A refresh token, as the phone holds it and as it is stored."""
    token = _REFRESH_PREFIX + secrets.token_urlsafe(48)
    return token, refresh_digest(token)


def refresh_digest(token):
    if not isinstance(token, str) or not _REFRESH_RE.fullmatch(token):
        return None
    return hashlib.sha256(token.encode()).hexdigest()


def access_token(device):
    """A short-lived token naming one signed-in phone. Good only on the SDK routes."""
    return signing.dumps({'u': str(device.connection.user_id), 'd': device.pk}, salt=_ACCESS_SALT)


def read_access_token(token):
    """``(user_id, device_id)`` of a token this deployment issued and that has
    not expired, else None."""
    if not isinstance(token, str) or not _ACCESS_RE.fullmatch(token):
        return None
    try:
        claims = signing.loads(token, salt=_ACCESS_SALT, max_age=ACCESS_TOKEN_SECONDS)
        return uuid.UUID(claims['u']), int(claims['d'])
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        return None


def same_user(user_id, path_user_id):
    return constant_time_compare(str(user_id), str(path_user_id))


def clean_time_zone(name):
    """An IANA zone name the patient's browser reported, or ''."""
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_+\-/]{1,64}', name):
        return ''
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ''
    return name


# ── Reading a sync body ─────────────────────────────────────────────────────

class Reading(NamedTuple):
    metric_key: str
    day: date
    key: str        # short digest of the record's identity
    value: float
    #: Who wrote the record (HealthKit: app and device); '' when the phone does not say.
    source: str = ''
    #: Whether an Apple Watch itself wrote it (``_from_watch``).
    watch: bool = False
    #: The time the record covers, in epoch seconds (#3394); 0 when not known. A
    #: record with no length (a point) has ``end == start``. Passed by keyword.
    start: int = 0
    end: int = 0
    #: A sleep reading's local start date, where ``day`` is its night's wake date
    #: (``date_as_counted``); None for everything else.
    started: date | None = None


class Batch(NamedTuple):
    readings: list
    #: Record types this module does not read, as the phone sent them.
    unrecognized: list
    #: How many records of each of those arrived in this body (no values).
    unrecognized_counts: dict
    #: Records dropped: no usable time or value, or a unit that cannot be converted.
    rejected: int
    #: The newest instant any record in the body ends at, or None.
    newest: datetime | None
    #: The sessions behind the day totals, for ``workouts.store``.
    workouts: tuple = ()
    #: Sleep intervals (asleep, awake, in bed) for ``apply_nights`` (#3309).
    spans: tuple = ()


class SleepSpan(NamedTuple):
    kind: str           # 'asleep' | 'awake' | 'in_bed'
    night: date         # the night's wake date (``NIGHT_START_SHIFT``)
    key: str            # short digest of the record's identity
    start: int          # epoch seconds
    end: int
    source: str = ''
    watch: bool = False


class SyncError(Exception):
    """A body that cannot be read at all. ``message`` is fixed wording."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _instant(value):
    """An aware datetime from the SDK's ISO 8601 text, or None."""
    if not isinstance(value, str) or not 10 <= len(value) <= 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=dt_timezone.utc)


def _offset(value):
    """A ``+01:00`` offset as a timedelta, or None."""
    if isinstance(value, str) and value.strip().upper() == 'Z':
        return timedelta(0)         # how Android writes UTC
    match = _OFFSET_RE.fullmatch(value.strip()) if isinstance(value, str) else None
    if match is None:
        return None
    hours, minutes = int(match.group(2)), int(match.group(3))
    if hours > 14 or minutes > 59:
        return None
    delta = timedelta(hours=hours, minutes=minutes)
    return -delta if match.group(1) == '-' else delta


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value or len(value) > 32:
            return None
    elif not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _name(value):
    if not isinstance(value, str) or not value.strip():
        return '(no type)'
    return ''.join(ch for ch in value if ch.isprintable())[:_MAX_NAME_CHARS]


def _source(record):
    """Who wrote a record: its ``source`` app and device, or '' when it names none.

    HealthKit keeps a person's steps from their iPhone, their watch and any app
    that writes into Health (a ring) side by side, and the same steps are
    often in more than one of them. Health's own totals merge those; a plain
    sum counts them twice or more.
    """
    source = record.get('source')
    if not isinstance(source, dict):
        return ''
    parts = [_storable(str(source.get(k) or '')).strip() for k in ('appId', 'name')]
    return '|'.join(p for p in parts if p)[:_MAX_SOURCE_CHARS]


def _storable(text):
    """*text* without what a JSON column cannot hold: NUL and lone surrogates.

    A source is a key of ``by_source``; one such character from a JSON escape
    would fail the whole batch, which the SDK then sends again for ever.
    Nothing else is dropped: the name is how a source is known from one batch
    to the next.
    """
    return ''.join(ch for ch in text if ch != '\x00' and not '\ud800' <= ch <= '\udfff')


def _from_watch(record) -> bool:
    """Whether an Apple Watch itself wrote a record (#3390).

    The SDK names the hardware a HealthKit sample came from: ``deviceType``
    (``watch`` or ``phone``, which it works out from the product type) and
    ``deviceModel`` (``Watch7,3``). Only the watch's own recording counts,
    Apple's source on watch hardware (``com.apple.health...``): an app that
    runs on the watch and writes its own samples is that app's, and what the
    Oura app or Garmin Connect writes comes from the phone. A watch's name is
    its wearer's to choose, so it is not read.
    """
    source = record.get('source')
    if not isinstance(source, dict):
        return False
    app = source.get('appId')
    if not isinstance(app, str) or not app.strip().lower().startswith('com.apple.'):
        return False
    return _on_watch_hardware(record)


def _on_watch_hardware(record) -> bool:
    """Whether a record names watch hardware, whichever app wrote it.

    Enough for a workout: one recorded on the watch is the watch's session
    whichever app ran it, and an app that copies a workout into Health from
    its own cloud does so from the phone. Not enough for a sample: an app on
    the watch writes its own count of the same steps.
    """
    source = record.get('source')
    if not isinstance(source, dict):
        return False
    kind, model = source.get('deviceType'), source.get('deviceModel')
    return ((isinstance(kind, str) and kind.strip().lower() == 'watch')
            or (isinstance(model, str) and model.strip().lower().startswith('watch')))


def _who(record):
    """``(source, watch)``: the last two fields of a reading or a sleep span."""
    return _source(record), _from_watch(record)


class _Reader:
    def __init__(self, device_type, zone, today):
        self.types = _TYPE_MAPS[device_type]
        self.device_type = device_type
        self.zone = zone
        # A day ahead of the server's date: the phone may be in a later zone.
        self.last_day = today + timedelta(days=1)
        # Instants outside these cannot belong to a day that is kept, and
        # arithmetic on the far ones (year 1, year 9999) overflows.
        self.earliest = datetime.combine(EARLIEST_DAY - timedelta(days=1), datetime.min.time(), dt_timezone.utc)
        self.latest = datetime.combine(self.last_day + timedelta(days=1), datetime.min.time(), dt_timezone.utc)
        self.readings = []
        self.spans = []
        self.workouts = []
        self.unrecognized = {}
        self.rejected = 0
        self.newest = None

    def _keep(self, reading):
        if len(self.readings) >= MAX_ITEMS:
            raise SyncError(f'Too many records in one request. The limit is {MAX_ITEMS}.', status=413)
        self.readings.append(reading)

    def _day(self, start, record):
        """The calendar day a record belongs to, where the person was.

        The record's own offset when HealthKit kept one (it rarely does), else
        the zone the patient's browser reported when the phone was connected,
        else UTC.
        """
        local = self._local(start, record)
        if local is None:
            return None
        day = local.date()
        return day if EARLIEST_DAY <= day <= self.last_day else None

    def _local(self, start, record):
        if not self.earliest <= start <= self.latest:
            return None
        offset = _offset(record.get('zoneOffset'))
        if offset is not None:
            return start.astimezone(dt_timezone(offset))
        if self.zone is not None:
            return start.astimezone(self.zone)
        return start.astimezone(dt_timezone.utc)

    def _night(self, start, record):
        """The wake date of the night a span starting at ``start`` is part of."""
        local = self._local(start, record)
        if local is None:
            return None
        day = (local.replace(tzinfo=None) + NIGHT_START_SHIFT).date()
        return day if EARLIEST_DAY <= day <= self.last_day else None

    def _key(self, record, kind, start, end, value):
        """What makes a record the same record when it is sent again."""
        identity = record.get('id')
        if not isinstance(identity, str) or not identity.strip():
            identity = f'{kind}|{start.isoformat()}|{end.isoformat() if end else ""}|{value!r}'
        # surrogatepass: a lone surrogate from a JSON escape is still an id.
        return hashlib.sha256(identity.strip().encode('utf-8', 'surrogatepass')).hexdigest()[:16]

    @staticmethod
    def _covers(start, end):
        """``{'start': ..., 'end': ...}`` of a reading: the whole seconds it covers.

        The SDK sends whole seconds, and cutting to them keeps order: records
        that follow one another still do. No end, or one before the start, is a
        point.
        """
        first = int(start.timestamp())
        last = int(end.timestamp()) if end is not None else first
        # Never longer than a day: an end in HealthKit's "distant future" would
        # cover, and so replace, everything its source wrote after it.
        return {'start': first, 'end': min(max(first, last), first + _MAX_COVERED_SECONDS)}

    def _seen_time(self, moment):
        # Bounded like the day: HealthKit's "distant future" as an end date
        # would otherwise tell every phone it is synced until the year 4001.
        if moment is None or not self.earliest <= moment <= self.latest:
            return
        if self.newest is None or moment > self.newest:
            self.newest = moment

    def read(self, read_one, item):
        """One item, whatever is wrong with it: a record that cannot be read
        is counted and the rest of the batch is kept. An item that raised
        would fail the request, and the SDK sends a failed batch again."""
        try:
            read_one(item)
        except SyncError:
            raise
        except Exception:       # noqa: BLE001 - any one record, never the batch
            self.rejected += 1

    def record(self, record):
        if not isinstance(record, dict):
            self.rejected += 1
            return
        kind = record.get('type')
        metric_key = self.types.get(kind) if isinstance(kind, str) else None
        if metric_key is None:
            if kind in _APPLE_PHONE_DURATION_TYPES and self.device_type == APPLE:
                self._duration(record, kind)
                return
            name = _name(kind)
            self.unrecognized[name] = self.unrecognized.get(name, 0) + 1
            return
        start, end = _instant(record.get('startDate')), _instant(record.get('endDate'))
        if start is None:
            self.rejected += 1
            return
        if not self.earliest <= start <= self.latest:
            self.rejected += 1
            return
        number = _number(record.get('value'))
        bounds = RECORD_BOUNDS.get(metric_key)
        factors = _UNIT_FACTORS.get(metric_key)
        if number is not None and factors is not None:
            unit = record.get('unit')
            factor = factors.get(unit.strip()) if isinstance(unit, str) else None
            number = None if factor is None else number * factor
        if number is None:
            self.rejected += 1
            return
        if metric_key in _PERCENT_METRICS and 0 < number <= 1.0:
            number *= 100.0
        if bounds is not None and not bounds[0] <= number <= bounds[1]:
            self.rejected += 1
            return
        day = self._day(start, record)
        if day is None:
            self.rejected += 1
            return
        self._seen_time(end or start)
        self._keep(Reading(metric_key, day, self._key(record, kind, start, end, number), number,
                           *_who(record), **self._covers(start, end)))

    def _duration(self, record, kind):
        """A category record whose value is how long it lasted (a mindful session)."""
        start, end = _instant(record.get('startDate')), _instant(record.get('endDate'))
        if (start is None or end is None or not self.earliest <= start <= self.latest
                or not start < end <= start + MAX_SESSION):
            self.rejected += 1
            return
        day = self._day(start, record)
        if day is None:
            self.rejected += 1
            return
        minutes = (end - start).total_seconds() / 60.0
        self._seen_time(end)
        self._keep(Reading(_APPLE_PHONE_DURATION_TYPES[kind], day,
                           self._key(record, kind, start, end, minutes), minutes, *_who(record),
                           **self._covers(start, end)))

    def workout(self, record):
        """A workout is a day's minutes and one more session, not a row of its own.

        What happened in it (its steps, energy, heart rate) is in the day's
        records already. The session itself (type, times, distance, energy, heart
        rate) is also kept, as a ``WearableWorkout``; its route and laps are not.
        """
        if not isinstance(record, dict):
            self.rejected += 1
            return
        start, end = _instant(record.get('startDate')), _instant(record.get('endDate'))
        if (start is None or end is None or not self.earliest <= start <= self.latest
                or not start < end <= start + MAX_SESSION):
            self.rejected += 1
            return
        day = self._day(start, record)
        if day is None:
            self.rejected += 1
            return
        minutes = (end - start).total_seconds() / 60.0
        self._seen_time(end)
        key = self._key(record, 'workout', start, end, minutes)
        who = _source(record), _on_watch_hardware(record)
        covers = self._covers(start, end)
        self._keep(Reading('workout_minutes', day, key, minutes, *who, **covers))
        self._keep(Reading('workout_count', day, key, 1.0, *who, **covers))
        draft = workouts.from_phone(record, self.device_type)
        if draft is not None:
            self.workouts.append(draft)

    def _span(self, kind, record, start, end):
        night = self._night(start, record)
        if night is None:
            return
        if len(self.spans) >= MAX_SPANS:
            raise SyncError(f'Too many sleep spans in one request. The limit is {MAX_SPANS}.', status=413)
        self.spans.append(SleepSpan(
            kind, night, self._key(record, 'night:' + kind, start, end, ''),
            int(start.timestamp()), int(end.timestamp()), *_who(record)))

    def sleep(self, record):
        if not isinstance(record, dict):
            self.rejected += 1
            return
        stage = record.get('stage')
        name = stage.strip().lower() if isinstance(stage, str) else ''
        if name not in ASLEEP_STAGES and name not in ('awake', 'in_bed'):
            return
        start, end = _instant(record.get('startDate')), _instant(record.get('endDate'))
        if (start is None or end is None or not self.earliest <= start <= self.latest
                or not start < end <= start + timedelta(days=1)):
            self.rejected += 1
            return
        if name not in ASLEEP_STAGES:
            self._span(name, record, start, end)
            self._seen_time(end)
            return
        started = self._day(start, record)
        if started is None:
            self.rejected += 1
            return
        # A nap on the last day taken has a wake date past it: it keeps its own day.
        night = self._night(start, record) or started
        hours = (end - start).total_seconds() / 3600.0
        self._seen_time(end)
        self._span('asleep', record, start, end)
        covers = self._covers(start, end)
        self._keep(Reading('sleep_duration', night, self._key(record, 'sleep', start, end, hours), hours,
                           *_who(record), **covers, started=started))
        stage_metric = SLEEP_STAGE_METRICS.get(stage.strip().lower())
        if stage_metric is not None:
            self._keep(Reading(stage_metric, night,
                               self._key(record, 'sleep:' + stage_metric, start, end, hours), hours,
                               *_who(record), **covers, started=started))


def read_sync(body, device_type, *, time_zone='', today=None):
    """Turn a sync body into per-day readings.

    ``body`` is the SDK's ``SyncRequest`` as parsed JSON. Workouts are read
    as a day's minutes and sessions (``_Reader.workout``); their steps and
    energy are in the day's records already. Raises ``SyncError`` for a body
    with no ``data`` object, or one that holds more readings than ``MAX_ITEMS``.
    """
    data = body.get('data') if isinstance(body, dict) else None
    if not isinstance(data, dict):
        raise SyncError('Send a JSON object with "provider" and "data".')
    try:
        zone = ZoneInfo(time_zone) if time_zone else None
    except (ZoneInfoNotFoundError, ValueError, OSError):
        zone = None
    reader = _Reader(device_type, zone, today or timezone.now().date())
    for name, read in (('records', reader.record), ('sleep', reader.sleep),
                       ('workouts', reader.workout)):
        items = data.get(name)
        if items is None:
            continue
        if not isinstance(items, list):
            raise SyncError(f'"data.{name}" must be a list.')
        for item in items:
            reader.read(read, item)
    return Batch(
        readings=reader.readings,
        unrecognized=sorted(reader.unrecognized)[:_MAX_NAMES],
        unrecognized_counts=dict(sorted(reader.unrecognized.items())[:_MAX_NAMES]),
        rejected=reader.rejected,
        newest=reader.newest,
        workouts=tuple(reader.workouts),
        spans=tuple(reader.spans),
    )


def watch_part(batch):
    """``(readings, spans)``: what an Apple Watch itself wrote in *batch* (#3390).

    A watch reaches the server only inside an iPhone's sync, where its records
    sit beside the phone's own and beside what other apps wrote into Health.
    The day the phone's sync stores is the whole store's, one source's total,
    and is not read on a day a connected device reported (#3388). So the
    watch's own records are counted a second time, into days of their own
    (device ``WATCH``), by the rules every other day follows, and written as a
    device's rows. Only the metrics a watch records (``APPLE_WATCH_METRICS``).
    """
    readings = [reading for reading in batch.readings
                if reading.watch and reading.metric_key in APPLE_WATCH_METRICS]
    return readings, tuple(span for span in batch.spans if span.watch)


def watch_days_to_count(connection, readings, spans):
    """*readings* and *spans* (``watch_part``) less the days the watch cannot begin (#3390).

    The watch's day for a metric has to hold every record the watch wrote
    that day, or it is a part of the day that reads as the whole of it: Apple
    Health gives way to the watch (#3388). A day the phone's own count
    already holds records of this watch's for, and the watch has no day for,
    was begun before the watch's records were told apart (the deploy day, a
    backfilled day, a record that arrives after its day was closed): the
    watch's day would start from this batch alone. Such a day is left to
    Apple Health. A day both begin in one batch, or one the phone began from
    other sources, is the watch's from its first record.

    Call before the phone's own ``apply_readings`` for the batch, which adds
    these same records to the phone's days, inside its transaction.
    """
    from omop_core.models import OpenWearablesDay

    wanted = defaultdict(set)       # (metric key, day) -> the sources that sent it
    for reading in readings:
        wanted[reading.metric_key, reading.day].add(reading.source)
    for span in spans:
        wanted[NIGHT_SPAN_KINDS[span.kind], span.night].add(span.source)
    if not wanted:
        return readings, spans
    has_watch_day, phone_days = set(), {}
    for device_type, metric_key, day, closed, count, by_source in OpenWearablesDay.objects.filter(
            connection=connection, device_type__in=(APPLE, WATCH),
            metric_key__in={metric for metric, _day in wanted}, day__in={day for _metric, day in wanted},
    ).values_list('device_type', 'metric_key', 'day', 'closed', 'count', 'by_source'):
        if device_type == WATCH:
            has_watch_day.add((metric_key, day))
        else:
            phone_days[metric_key, day] = (closed, count, by_source if isinstance(by_source, dict) else {})

    def begun_without_the_watch(key):
        if key in has_watch_day or key not in phone_days:
            return False
        closed, count, by_source = phone_days[key]
        if closed or (count and not by_source):     # closed, or counted before sources were kept
            return True
        return any((by_source.get(source) or [0, 0])[1] for source in wanted[key])

    left = {key for key in wanted if begun_without_the_watch(key)}
    if not left:
        return readings, spans
    return ([reading for reading in readings if (reading.metric_key, reading.day) not in left],
            tuple(span for span in spans if (NIGHT_SPAN_KINDS[span.kind], span.night) not in left))


# ── Sleep counted before it was dated by night ──────────────────────────────

def last_start_dated_night(connection):
    """The last night ``connection`` may hold records of under the day they started.

    Sleep and its stages were once filed under the day each record started, which
    split a night across midnight. Those days cannot be re-dated: a closed day
    has dropped its record keys, and the writer never lowers a summed day. So
    the nights already begun keep the old rule, and a record of one that is sent
    again meets the key it was counted under instead of being counted a second
    time under the wake date.

    Read once per connection (``sleep_dated_by_night_after``), before anything
    is counted by night.
    """
    from django.db.models import Max, Q

    from omop_core.models import OpenWearablesDay

    last = OpenWearablesDay.objects.filter(connection=connection).aggregate(
        started=Max('day', filter=Q(metric_key__in=('sleep_duration', *SLEEP_STAGE_METRICS.values()))),
        night=Max('day', filter=Q(metric_key=NIGHT_ASLEEP)),
    )
    started, night = last['started'], last['night']
    if started is None:
        return EARLIEST_DAY - timedelta(days=1)
    # Night rows have been dated by wake date all along: none later than this
    # means no record of a later night has arrived.
    if night is not None and night >= started:
        return night
    # No night rows to go by: what started on the last day may be the next night's.
    return started + timedelta(days=1)


def date_as_counted(readings, last_start_dated):
    """*readings* with the sleep of nights up to ``last_start_dated`` on the day it
    started (``last_start_dated_night``)."""
    return [reading._replace(day=reading.started)
            if reading.started is not None and reading.day <= last_start_dated else reading
            for reading in readings]


#: Record types kept per connection in ``unrecognized_types``.
MAX_UNRECOGNIZED_TYPES = 100


def merge_unrecognized(held, counts, now):
    """``held`` plus this body's ``{type: records}``, as the connection stores it.

    ``{type: {"records": n, "first_seen": ISO, "last_seen": ISO}}``: how many
    records of a type the phone has sent that this module does not read, and
    when. Counts and dates, never a value. Once ``MAX_UNRECOGNIZED_TYPES`` are
    held a further new type is not added (a phone cannot grow the row).
    """
    held = dict(held) if isinstance(held, dict) else {}
    stamp = now.isoformat()
    for name, count in counts.items():
        entry = held.get(name)
        if not isinstance(entry, dict):
            if len(held) >= MAX_UNRECOGNIZED_TYPES:
                continue
            entry = {'records': 0, 'first_seen': stamp}
        held[name] = {'records': int(entry.get('records') or 0) + int(count),
                      'first_seen': entry.get('first_seen') or stamp, 'last_seen': stamp}
    return held


# ── Day totals ──────────────────────────────────────────────────────────────

class Applied(NamedTuple):
    #: The day values that changed, for the wearable writer.
    samples: list
    counted: int        # records counted for the first time, or again at a new value
    repeated: int       # records already counted: a retry or a re-export
    late: int           # records for a day that is closed, or already full


def day_value(metric_key, row):
    """What a stored day stands for: one source's total, or the mean of its records.

    A day's total (steps, sleep, energy...) is what ONE source recorded: the
    largest, when the phone holds several (iPhone, watch, a ring writing into
    Health) that overlap. Summing them counts the same steps twice. A mean
    (heart rate, SpO2) takes every record, as before.
    """
    if metric_key not in CUMULATIVE_METRICS:
        return row.total / row.count
    totals = [t for t, _n in (row.by_source or {}).values()]
    return max(totals) if totals else row.total


# What a day keeps of each record counted (``OpenWearablesDay.seen``):
#
#   {key: value, ...}           every record, by its key: counted by its id
#   'times': {key: ...}         beside it, for the records of a named source of a
#                               summed metric (#3394):
#       [start, end, tag]           the seconds it covers and a short tag of its
#                                   source: it counts, and can be replaced
#       [tag]                       a later record of its source replaced it: it
#                                   no longer counts
#
# A record's value stays a plain number under its key, as it was before times
# were kept, so the release before this one still reads a day this one wrote
# (a rollback, or two releases serving side by side during a deploy): it knows
# every record again and never looks under ``times``, which no key can be (a
# key is sixteen hex digits). Night rows keep ``[start, end, source]``
# (``apply_nights``); they are never read here.

_TIMES = 'times'


def _source_tag(source):
    """A short stand-in for a source's name in a day's kept records."""
    return hashlib.sha256(source.encode('utf-8', 'replace')).hexdigest()[:8]


def _same_time(a_start, a_end, b_start, b_end):
    """Whether two records of one source cover the same time.

    Half open, so a record that ends when the next begins does not overlap it.
    A record with no length (a point: times arrive in whole seconds, and a
    sample shorter than one has none) is the same time as another point at that
    second, or as a record it falls strictly inside: a point at a record's
    first second may be the short sample just before it.
    """
    a_point, b_point = a_start == a_end, b_start == b_end
    if a_point and b_point:
        return a_start == b_start
    if a_point:
        return b_start < a_start < b_end
    if b_point:
        return a_start < b_start < a_end
    return a_start < b_end and b_start < a_end


class _Timeline:
    """One source's records that count towards a day, in time order.

    No two of them cover the same time (``put`` sees to it), so the records a
    new one overlaps sit together around where it belongs.
    """

    def __init__(self, items):
        self.items = sorted(items)      # (start, end, key)

    def remove(self, start, end, key):
        at = bisect.bisect_left(self.items, (start, end, key))
        if at < len(self.items) and self.items[at] == (start, end, key):
            del self.items[at]

    def put(self, start, end, key):
        """Add a record; the keys of the ones it takes the place of."""
        items = self.items
        at = bisect.bisect_left(items, (start,))
        hit = []
        before = at - 1
        while before >= 0 and _same_time(start, end, items[before][0], items[before][1]):
            hit.append(before)
            before -= 1
        after = at
        while after < len(items) and items[after][0] <= end:
            if _same_time(start, end, items[after][0], items[after][1]):
                hit.append(after)
            after += 1
        replaced = [items[index][2] for index in hit]
        for index in sorted(hit, reverse=True):
            del items[index]
        bisect.insort(items, (start, end, key))
        return replaced


_COUNTED, _REPEATED, _LATE = 'counted', 'repeated', 'late'


class _OpenDay:
    """One open day's kept records while a batch is counted into it."""

    def __init__(self, row, summed):
        self.row = row
        self.summed = summed
        self.seen = dict(row.seen) if isinstance(row.seen, dict) else {}
        times = self.seen.pop(_TIMES, None)
        # ``{key: [start, end, tag]}`` for a record that counts, ``{key: [tag]}``
        # for one that was replaced.
        self.times = ({key: when for key, when in times.items() if isinstance(when, list) and len(when) in (1, 3)}
                      if isinstance(times, dict) else {})
        self.by_source = dict(row.by_source) if isinstance(row.by_source, dict) else {}
        if not self.by_source and row.count:
            # A day counted before sources were kept: all of it is one unnamed source.
            self.by_source[''] = [row.total, row.count]
        self.tags = {_source_tag(source): source for source in self.by_source if source}
        self.timelines = {}
        self.replaced = None        # keys of the replaced records, listed when first needed

    def kept(self):
        """What the row stores: every record's value, and the times beside them."""
        return {**self.seen, _TIMES: self.times} if self.times else self.seen

    def _timeline(self, tag):
        if tag not in self.timelines:
            self.timelines[tag] = _Timeline(
                (when[0], when[1], key) for key, when in self.times.items()
                if len(when) == 3 and when[2] == tag and key in self.seen)
        return self.timelines[tag]

    def _take_out(self, value, tag):
        """A record stops counting: off the day and off its source."""
        row = self.row
        row.total = round(row.total - value, 4)
        row.count = max(0, row.count - 1)
        held = self.by_source.get(self.tags.get(tag))
        if held is not None:
            held[0] = round(held[0] - value, 4)
            held[1] = max(0, held[1] - 1)

    def _make_room(self):
        """At the limit, forget the records that were replaced.

        They are kept so that one sent again (a batch that arrives out of
        turn) is known and changes nothing. Forgotten, such a record would
        take back the place of the one that replaced it: the same time counted
        once, at its older value. So this costs exactness, never a second count.
        """
        if self.replaced is None:
            self.replaced = [key for key, when in self.times.items() if len(when) == 1]
        # Each key is looked at once, however often the day fills up again.
        for key in self.replaced:
            if len(self.times.get(key, ())) == 1:
                del self.times[key]
                self.seen.pop(key, None)
        self.replaced = []
        return len(self.seen) < MAX_SEEN_PER_DAY

    def _source(self, name):
        """``[total, count]`` of a source, or None when the day holds too many to add one."""
        held = self.by_source.get(name)
        if held is None:
            if len(self.by_source) >= MAX_SOURCES_PER_DAY:
                return None
            held = self.by_source[name] = [0.0, 0]
        return held

    def count(self, reading):
        row, seen, times = self.row, self.seen, self.times
        key = reading.key
        value = round(reading.value, 4)
        before = seen.get(key)          # its value when it was last sent, or None
        when = times.get(key) if before is not None else None
        if before is not None and before == value:
            return _REPEATED
        # By time as well as by id: a summed metric, a source that is named
        # (records that name none are every app's together, and those overlap
        # honestly), and a record whose time is known.
        timed = self.summed and bool(reading.source) and reading.start > 0
        # A full day takes one more record only in place of another.
        full = before is None and len(seen) >= MAX_SEEN_PER_DAY and not self._make_room()
        if full and not timed:
            return _LATE
        if when is not None and len(when) == 1 and not timed:
            # A replaced record sent again with no time to place it by: its
            # kept value moves and it still does not count.
            seen[key] = value
            return _REPEATED
        if when is not None and not timed:
            # Kept with its time, sent again without one (its source is no
            # longer named): the value moves and the time it had stands.
            theirs = self.by_source.get(self.tags.get(when[2]))
            row.total += value - before
            if theirs is not None:
                theirs[0] += value - before
            seen[key] = value
            return _COUNTED
        held = self._source(reading.source)
        if held is None:
            return _LATE
        if timed and (before is None or when is not None):
            tag = _source_tag(reading.source)
            self.tags[tag] = reading.source
            if when is not None and len(when) == 3:
                # The same record at another value: it arrives again, as the
                # newest of its source.
                self._take_out(before, when[2])
                self._timeline(when[2]).remove(when[0], when[1], key)
            replaced = self._timeline(tag).put(reading.start, reading.end, key)
            if full and not replaced:
                self._timeline(tag).remove(reading.start, reading.end, key)
                return _LATE
            for other in replaced:
                # An earlier record of this source for the same time: the
                # source deleted it and wrote this one, and nobody said so.
                self._take_out(seen[other], tag)
                if full:
                    del seen[other], times[other]       # no room to remember it by
                    continue
                times[other] = [tag]
                if self.replaced is not None:
                    self.replaced.append(other)
            row.total += value
            row.count += 1
            held[0] += value
            held[1] += 1
            seen[key] = value
            times[key] = [reading.start, reading.end, tag]
            return _COUNTED
        if before is None:
            row.total += value
            row.count += 1
            held[0] += value
            held[1] += 1
        else:
            # The same record at another value: Health Connect lets a writer
            # update a record in place (a steps bucket that grows, a night
            # re-staged once the watch has synced). The day moves by the
            # difference. HealthKit samples never change.
            row.total += value - before
            held[0] += value - before
        seen[key] = value
        return _COUNTED


def apply_readings(connection, device_type, readings, now=None):
    """Count each reading once into its day and return the days that changed.

    A record is known again by its key (its id), so one sent twice counts once.
    For a summed metric that is not enough (#3394): an app may delete its
    HealthKit samples and write them again under new ids, and the phone does
    not pass the deletions on. So the records of one named source are also kept
    with the time each covers, and **one source cannot count the same moment
    twice**: of two of its records that overlap in time, the one that arrived
    later stands and the earlier stops counting (``_same_time``). Another
    source's records for that time are untouched (``day_value`` picks between
    sources), as are averaged metrics and records that name no source.

    Call inside a transaction holding the patient's lock: two batches for one
    day would otherwise each read the old total.
    """
    from omop_core.models import OpenWearablesDay

    now = now or timezone.now()
    grouped = defaultdict(list)
    for reading in readings:
        grouped[reading.metric_key, reading.day].append(reading)
    if not grouped:
        return Applied([], 0, 0, 0)

    # A heart rate day also has its lowest and highest reading (``EXTREMA``).
    derived = {(extreme, day): [(fn, source)] for extreme, (source, fn) in EXTREMA.items()
               for (metric, day) in grouped if metric == source}
    stored = {
        (row.metric_key, row.day): row
        for row in OpenWearablesDay.objects.filter(
            connection=connection, device_type=device_type,
            metric_key__in={metric for metric, _day in grouped} | {m for m, _d in derived},
            day__in={day for _metric, day in grouped},
        )
    }
    created, updated, samples = [], [], []
    counted = repeated = late = 0
    for (metric_key, day), items in grouped.items():
        row = stored.get((metric_key, day))
        if row is None:
            row = OpenWearablesDay(connection=connection, device_type=device_type,
                                   metric_key=metric_key, day=day, seen={})
            is_new = True
        else:
            is_new = False
        if row.closed:
            late += len(items)
            continue
        stood = (None if is_new or not row.count else
                 (round(day_value(metric_key, row), 2), round(row.total, 4), row.count))
        open_day = _OpenDay(row, metric_key in CUMULATIVE_METRICS)
        added = 0
        for reading in items:
            outcome = open_day.count(reading)
            if outcome == _REPEATED:
                repeated += 1
            elif outcome == _LATE:
                late += 1
            else:
                added += 1
        if not added:
            continue
        counted += added
        row.seen = open_day.kept()
        row.by_source = open_day.by_source
        row.updated_at = now
        (created if is_new else updated).append(row)
        value = round(day_value(metric_key, row), 2)
        if (value, round(row.total, 4), row.count) != stood:
            # A day that stands exactly as it stood is not written again:
            # samples a source wrote again as they were are counted and kept,
            # and change nothing (an Oura day is rewritten at every sync).
            samples.append(WearableSample(metric_key=metric_key, date=day, value=value))
    for (extreme, day), ((fn, source),) in sorted(derived.items(), key=lambda kv: kv[0]):
        values = [round(r.value, 4) for r in grouped[source, day]]
        row = stored.get((extreme, day))
        if row is None:
            row = OpenWearablesDay(connection=connection, device_type=device_type,
                                   metric_key=extreme, day=day, seen={}, count=1,
                                   total=fn(values))
            is_new = True
        elif row.closed or fn(values + [row.total]) == row.total:
            continue                # nothing new for this day's extreme
        else:
            row.total = fn(values + [row.total])
            is_new = False
        row.updated_at = now
        (created if is_new else updated).append(row)
        samples.append(WearableSample(metric_key=extreme, date=day, value=round(row.total, 2)))
    if created:
        OpenWearablesDay.objects.bulk_create(created)
    if updated:
        OpenWearablesDay.objects.bulk_update(updated, ['total', 'count', 'seen', 'by_source', 'updated_at'])
    samples.sort(key=lambda sample: (sample.metric_key, sample.date))
    return Applied(samples, counted, repeated, late)


# ── Nights: time awake, time in bed, efficiency (#3309) ─────────────────────

def _union_hours(intervals):
    """Hours covered by ``[(start, end), ...]`` (epoch seconds): overlaps count once."""
    covered = 0
    top = None
    for start, end in sorted(intervals):
        if top is None or start > top:
            covered += end - start
            top = end
        elif end > top:
            covered += end - top
            top = end
    return covered / 3600.0


def night_efficiency(asleep, in_bed, awake):
    """Percent of the night spent asleep, or None when it cannot be said.

    ``asleep``, ``in_bed`` and ``awake`` are hours (None or 0 for unknown). Time in
    bed is the in-bed spans when they cover the time asleep; else, when the source
    gave time awake, time asleep plus time awake. In-bed spans that do not even
    cover the sleep (another source's, a partial night) are not a time in bed. Never
    above 100, and never a figure by default: no sleep, or no time in bed, is None.
    """
    if not asleep or asleep <= 0:
        return None
    if in_bed and in_bed >= asleep:
        bed = in_bed
    elif awake and awake > 0:
        bed = asleep + awake
    else:
        return None
    return round(min(100.0, asleep / bed * 100.0), 1)


def apply_nights(connection, device_type, spans, now=None):
    """Count each sleep span once into its night and return the values that changed.

    A night's time asleep, time awake and time in bed are the union of that
    source's spans (spans of one source that overlap count once, the same span
    sent twice counts once, a span re-sent with other times replaces it); the
    night's value is the largest source's, as ``day_value`` takes it for a
    cumulative metric, so two devices that watched one night are not added. The
    night is the wake date (``NIGHT_START_SHIFT``), the same for all three, so
    efficiency is not computed from a night's sleep and another day's bed.

    Efficiency is written whenever one of the three moves and both asleep and
    in-bed time are known (``night_efficiency``), from the source with the most
    sleep. Call inside the transaction ``apply_readings`` is in.
    """
    from omop_core.models import OpenWearablesDay

    now = now or timezone.now()
    grouped = defaultdict(list)
    for span in spans:
        grouped[NIGHT_SPAN_KINDS[span.kind], span.night].append(span)
    if not grouped:
        return Applied([], 0, 0, 0)
    nights = {night for _metric, night in grouped}
    rows = {(row.metric_key, row.day): row for row in OpenWearablesDay.objects.filter(
        connection=connection, device_type=device_type,
        metric_key__in=set(NIGHT_SPAN_KINDS.values()), day__in=nights)}
    created, updated, samples, touched = [], [], [], set()
    counted = repeated = late = 0
    for (metric_key, night), items in sorted(grouped.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        row = rows.get((metric_key, night))
        is_new = row is None
        if is_new:
            row = OpenWearablesDay(connection=connection, device_type=device_type,
                                   metric_key=metric_key, day=night, seen={}, by_source={})
        if row.closed:
            late += len(items)
            continue
        seen = dict(row.seen) if isinstance(row.seen, dict) else {}
        added = 0
        for span in items:
            held = [span.start, span.end, span.source]
            if seen.get(span.key) == held:
                repeated += 1
                continue
            if span.key not in seen and len(seen) >= MAX_SEEN_PER_DAY:
                late += 1
                continue
            seen[span.key] = held
            added += 1
        if not added:
            continue
        counted += added
        by_source = {}
        for start, end, source in seen.values():
            by_source.setdefault(source, []).append((start, end))
        row.seen = seen
        row.by_source = {source: [_union_hours(parts), len(parts)] for source, parts in by_source.items()}
        row.count = len(seen)
        row.total = max((total for total, _n in row.by_source.values()), default=0.0)
        row.updated_at = now
        rows[metric_key, night] = row
        (created if is_new else updated).append(row)
        touched.add(night)
        if metric_key != NIGHT_ASLEEP:
            samples.append(WearableSample(metric_key=metric_key, date=night, value=round(row.total, 2)))
    for night in sorted(touched):
        asleep_row = rows.get((NIGHT_ASLEEP, night))
        asleep_sources = asleep_row.by_source if asleep_row is not None and not asleep_row.closed else {}
        if not asleep_sources:
            continue
        # The source with the most sleep (ties: by name, so it is stable).
        best = min(asleep_sources, key=lambda source: (-asleep_sources[source][0], source))
        bed_row, awake_row = rows.get((NIGHT_IN_BED, night)), rows.get((NIGHT_AWAKE, night))
        efficiency = night_efficiency(
            asleep_sources[best][0],
            bed_row.total if bed_row is not None else None,
            (awake_row.by_source.get(best) or [None])[0] if awake_row is not None else None)
        if efficiency is not None:
            samples.append(WearableSample(metric_key='sleep_efficiency', date=night, value=efficiency))
    if created:
        OpenWearablesDay.objects.bulk_create(created)
    if updated:
        OpenWearablesDay.objects.bulk_update(updated, ['total', 'count', 'seen', 'by_source', 'updated_at'])
    samples.sort(key=lambda sample: (sample.metric_key, sample.date))
    return Applied(samples, counted, repeated, late)


def close_idle_days(connection=None, now=None):
    """Drop the record keys of days nothing more is expected for.

    A day nothing has arrived for in ``CLOSE_AFTER``, or, for a day already
    ``SETTLED_AFTER`` in the past, in ``CLOSE_SETTLED_AFTER``: a backfill sends
    an old day's records together. A closed day keeps its total and ignores
    later records: without the keys a record could not be told from one
    already counted. A larger figure for such a day can still arrive in a
    file (the writer keeps the larger of the two for a summed metric).

    Call it after ``apply_readings``, never before: a day this batch has just
    added to is then not idle. With no ``connection``, every connection's
    (``manage.py close_open_wearables_days``, for phones that never sync again).
    """
    from django.db.models import Q

    from omop_core.models import OpenWearablesDay

    now = now or timezone.now()
    days = OpenWearablesDay.objects.filter(closed=False)
    if connection is not None:
        days = days.filter(connection=connection)
    return days.filter(
        Q(updated_at__lt=now - CLOSE_AFTER)
        | Q(day__lt=now.date() - SETTLED_AFTER, updated_at__lt=now - CLOSE_SETTLED_AFTER)
    ).update(closed=True, seen={})
