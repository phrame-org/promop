"""Individual workouts: read from each provider, stored once, listed newest first.

The day totals (``workout_minutes``, ``workout_count``) stay what they were.
This keeps the sessions behind them (``WearableWorkout``) so the Wearables
"Workouts" tab can show each one with the device that recorded it.

Every reader here is a pure function from what a provider sent to
``WorkoutDraft`` rows; ``store`` writes them, idempotently.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone as dt_timezone
from types import SimpleNamespace
from typing import NamedTuple

from django.utils import timezone

from omop_core.services.wearable_metric_series import SOURCE_LABELS

#: The newest days and most sessions an endpoint answers with.
WINDOW_DAYS = 90
MAX_LISTED = 300
#: A session longer than this is a clock that was never stopped.
MAX_MINUTES = 12 * 60.0

APPLE, HEALTH_CONNECT, GARMIN, OURA, WHOOP = 'Apple', 'HealthConnect', 'Garmin', 'Oura', 'Whoop'
#: The sync's device types, as the source a workout is filed under.
PHONE_SOURCE = {'apple': APPLE, 'android': HEALTH_CONNECT}


class WorkoutDraft(NamedTuple):
    source: str
    external_id: str
    activity_type: str
    start: datetime
    end: datetime
    title: str = ''
    distance_km: float | None = None
    active_energy_kcal: float | None = None
    avg_heart_rate: float | None = None
    max_heart_rate: float | None = None


def slug(raw) -> str:
    """``HKWorkoutActivityTypeRunning``, ``Trail Running``, ``strengthTraining`` -> snake_case."""
    if not isinstance(raw, str):
        return 'other'
    text = re.sub(r'^(HKWorkoutActivityType|EXERCISE_TYPE_)', '', raw.strip())
    text = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', text)
    text = re.sub(r'[^A-Za-z0-9]+', '_', text).strip('_').lower()
    return text[:64] or 'other'


def label(activity_type: str) -> str:
    return activity_type.replace('_', ' ').title() if activity_type != 'hiit' else 'HIIT'


def _num(value, *, low=0.0, high=None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:     # a JSON integer hundreds of digits long
        return None
    if value != value or value <= low or (high is not None and value > high):
        return None
    return value


def _instant(raw) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        moment = datetime.fromisoformat(raw.strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment.astimezone(dt_timezone.utc) if moment.tzinfo else moment.replace(tzinfo=dt_timezone.utc)


def _clean(text: str) -> str:
    """Less what PostgreSQL will not store: a NUL, or half a surrogate pair."""
    return text.replace('\x00', '').encode('utf-8', 'ignore').decode('utf-8')


def _text(raw, limit=200) -> str:
    return _clean(raw).strip()[:limit] if isinstance(raw, str) else ''


def _draft(source, external_id, activity, start, end, **extra) -> WorkoutDraft | None:
    """A draft when the times make a session of a plausible length."""
    if start is None or end is None or not str(external_id).strip():
        return None
    minutes = (end - start).total_seconds() / 60.0
    if not 0 < minutes <= MAX_MINUTES:
        return None
    km = _num(extra.pop('distance_m', None), high=5_000_000)
    return WorkoutDraft(
        source=source, external_id=_clean(str(external_id)).strip()[:128], activity_type=slug(activity),
        start=start, end=end, title=_text(extra.pop('title', '')),
        distance_km=None if km is None else round(km / 1000.0, 3),
        active_energy_kcal=_num(extra.pop('kcal', None), high=50_000),
        avg_heart_rate=_num(extra.pop('avg_hr', None), high=300),
        max_heart_rate=_num(extra.pop('max_hr', None), high=300),
    )


# ── Readers ─────────────────────────────────────────────────────────────────

def from_phone(item, device_type: str) -> WorkoutDraft | None:
    """One ``workouts`` item of the SDK's sync body.

    The iPhone SDK sends ``type`` (a slug), ``title`` and ``values``:
    ``[{"type": "activeEnergyBurned", "value": 210, "unit": "kcal"}, ...]``
    with ``distance`` in metres. Flat fields of the same names (what the
    Android app sends) are read too.
    """
    if not isinstance(item, dict):
        return None
    start, end = _instant(item.get('startDate')), _instant(item.get('endDate'))
    figures = {}
    values = item.get('values')
    for entry in values if isinstance(values, list) else ():
        if isinstance(entry, dict) and isinstance(entry.get('type'), str):
            figures[entry['type']] = entry.get('value')
    pick = lambda *names: next((v for n in names for v in (figures.get(n), item.get(n)) if v is not None), None)  # noqa: E731
    identity = item.get('id')
    if not isinstance(identity, str) or not identity.strip():
        kind = slug(item.get('type') or item.get('activityType'))
        src = item.get('source') if isinstance(item.get('source'), dict) else {}
        # Only stable text goes into the identity: never a dict's repr (key order, extra keys).
        app = '|'.join(str(src.get(k) or '').strip() for k in ('appId', 'name'))
        identity = hashlib.sha256(f'{start}|{end}|{kind}|{app}'.encode()).hexdigest()[:32]
    return _draft(
        PHONE_SOURCE.get(device_type, HEALTH_CONNECT), identity,
        item.get('type') or item.get('activityType'), start, end,
        title=item.get('title') or item.get('name'),
        distance_m=pick('distance', 'distanceMeters'),
        kcal=pick('activeEnergyBurned', 'activeEnergyKcal', 'energy'),
        avg_hr=pick('averageHeartRate'), max_hr=pick('maxHeartRate'),
    )


def from_oura(items) -> list[WorkoutDraft]:
    """Oura's ``workout`` documents: ``activity``, ``label``, ``calories``, ``distance`` (m)."""
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        draft = _draft(OURA, item.get('id') or '', item.get('activity'),
                       _instant(item.get('start_datetime')), _instant(item.get('end_datetime')),
                       title=item.get('label'), distance_m=item.get('distance'), kcal=item.get('calories'))
        if draft is not None:
            out.append(draft)
    return out


def from_whoop(records) -> list[WorkoutDraft]:
    """WHOOP's scored ``workout`` records: ``sport_name`` and a ``score`` with heart rate, kilojoules, metres."""
    out = []
    for item in records:
        if not isinstance(item, dict):
            continue
        score = item.get('score') if isinstance(item.get('score'), dict) else {}
        kj = _num(score.get('kilojoule'))
        draft = _draft(WHOOP, item.get('id') or '', item.get('sport_name'),
                       _instant(item.get('start')), _instant(item.get('end')),
                       distance_m=score.get('distance_meter'),
                       kcal=None if kj is None else kj / 4.184,
                       avg_hr=score.get('average_heart_rate'), max_hr=score.get('max_heart_rate'))
        if draft is not None:
            out.append(draft)
    return out


def from_garmin(activities) -> list[WorkoutDraft]:
    """Garmin Connect's activity search: ``activityId``, ``activityName``, ``activityType.typeKey``,
    ``startTimeGMT`` (else ``startTimeLocal``, read as UTC), ``duration`` (s), ``distance`` (m), ``calories``, ``averageHR``, ``maxHR``."""
    out = []
    for item in activities if isinstance(activities, list) else ():
        if not isinstance(item, dict):
            continue
        kind = item.get('activityType')
        # GMT when Garmin sends it; else the local time, read as UTC (the existing day reader
        # uses ``startTimeLocal``, and the real shape is not verified), so a session still lists.
        started = item.get('startTimeGMT') or item.get('startTimeLocal')
        start = _instant(started.replace(' ', 'T') if isinstance(started, str) else None)
        seconds = _num(item.get('duration'))
        draft = _draft(GARMIN, item.get('activityId') or '',
                       kind.get('typeKey') if isinstance(kind, dict) else None, start,
                       None if start is None or seconds is None else start + timedelta(seconds=seconds),
                       title=item.get('activityName'), distance_m=item.get('distance'),
                       kcal=item.get('calories'), avg_hr=item.get('averageHR'), max_hr=item.get('maxHR'))
        if draft is not None:
            out.append(draft)
    return out


def from_garmin_push(entry) -> WorkoutDraft | None:
    """One ``activities`` summary of Garmin's push (the Health API).

    ``activityId`` is the number the activity search gives (:func:`from_garmin`), so an
    activity read both ways is one row. A multisport activity's legs (each names its
    ``parentSummaryId``) are left out: the parent is the session, and listing both
    would count it twice.
    """
    if entry.get('parentSummaryId'):
        return None
    start = _num(entry.get('startTimeInSeconds'), high=4102444800)   # before 2100
    seconds = _num(entry.get('durationInSeconds'), high=MAX_MINUTES * 60)
    if start is None or seconds is None:
        return None
    began = datetime.fromtimestamp(start, tz=dt_timezone.utc)
    return _draft(GARMIN, entry.get('activityId') or '', entry.get('activityType'),
                  began, began + timedelta(seconds=seconds),
                  title=entry.get('activityName'), distance_m=entry.get('distanceInMeters'),
                  kcal=entry.get('activeKilocalories'),
                  avg_hr=entry.get('averageHeartRateInBeatsPerMinute'),
                  max_hr=entry.get('maxHeartRateInBeatsPerMinute'))


# ── Store and list ──────────────────────────────────────────────────────────

def store(person, drafts) -> int:
    """Write the sessions, updating one already held; returns how many rows were written.

    Call inside the transaction that holds the patient's lock, as the day
    totals are written.
    """
    from omop_core.models import WearableWorkout

    unique = {(d.source, d.external_id): d for d in drafts}
    if not unique:
        return 0
    held = {(w.source, w.external_id): w
            for w in WearableWorkout.objects.filter(person=person, source__in={s for s, _ in unique},
                                                    external_id__in={e for _, e in unique})}
    new, changed = [], []
    for key, d in unique.items():
        values = {
            'activity_type': d.activity_type, 'title': d.title, 'start': d.start, 'end': d.end,
            'duration_minutes': round((d.end - d.start).total_seconds() / 60.0, 2),
            'distance_km': d.distance_km, 'active_energy_kcal': d.active_energy_kcal,
            'avg_heart_rate': d.avg_heart_rate, 'max_heart_rate': d.max_heart_rate,
        }
        row = held.get(key)
        if row is None:
            new.append(WearableWorkout(person=person, source=d.source, external_id=d.external_id, **values))
            continue
        if d.source == GARMIN:
            # Garmin is read two ways (the push and the key sync), and one may lack a
            # figure the other gave: nothing does not replace something.
            values = {name: value for name, value in values.items() if value not in (None, '')}
        if any(getattr(row, name) != value for name, value in values.items()):
            for name, value in values.items():
                setattr(row, name, value)
            row.updated_at = timezone.now()     # bulk_update does not run auto_now
            changed.append(row)
    WearableWorkout.objects.bulk_create(new, ignore_conflicts=True)
    if changed:
        WearableWorkout.objects.bulk_update(changed, [
            'activity_type', 'title', 'start', 'end', 'duration_minutes', 'distance_km',
            'active_energy_kcal', 'avg_heart_rate', 'max_heart_rate', 'updated_at'])
    return len(new) + len(changed)


#: How much of the shorter session the other must cover to be the same workout.
MERGE_OVERLAP = 0.5


def _same_workout(longest, row) -> bool:
    """Whether ``row`` is the session ``longest`` (a group's longest member) recorded by another device.

    Only the overlap in time says so: devices name one activity differently
    (Whoop's Weightlifting is Oura's Strength Training).
    """
    covered = (min(longest.end, row.end) - max(longest.start, row.start)).total_seconds() / 60.0
    return covered > 0 and covered >= MERGE_OVERLAP * min(longest.duration_minutes, row.duration_minutes)


def _overlaps(a, b) -> bool:
    return min(a.end, b.end) > max(a.start, b.start)


def _covered_minutes(longest, row) -> float:
    return (min(longest.end, row.end) - max(longest.start, row.start)).total_seconds() / 60.0


def _without_copies(rows) -> list:
    """Rows with one source's copies of a recording counted once.

    An app that saves a workout to a health store again gives it a new id, so
    the same session arrives as a second row: same source, activity, start and
    end. The copy with the most figures stands, the newest among equals.
    """
    kept = {}
    for row in rows:
        key = (row.source, row.activity_type, row.start, row.end)
        held = kept.get(key)
        if held is None or (_metric_count(row), row.pk or 0) > (_metric_count(held), held.pk or 0):
            kept[key] = row
    return list(kept.values())


def _group(rows) -> list[list]:
    """Rows grouped so one session recorded by several devices is one group.

    The longest recordings are placed first, and each other one joins the
    group whose longest member covers most of it. A device that recorded a
    session in pieces has every piece in that group. Recordings of one device
    that overlap each other are never one workout, nor is one of the same
    device as the group's longest (two runs back to back). Garmin names each
    activity deliberately, so its pieces join one group only when they are the
    same activity: a run and a strength session stay two.
    """
    groups: list[list] = []
    for row in sorted(rows, key=lambda w: (-w.duration_minutes, w.source != GARMIN, w.start, w.pk)):
        fits = [g for g in groups
                if g[0].source != row.source and _same_workout(g[0], row)
                and not any(m.source == row.source and (
                    _overlaps(m, row) or (row.source == GARMIN and m.activity_type != row.activity_type))
                    for m in g)]
        if fits:
            max(fits, key=lambda g: _covered_minutes(g[0], row)).append(row)
        else:
            groups.append([row])
    return groups


#: How much of a group's longest recording another must be to speak for the session.
SPEAKS_FOR_SESSION = 0.5


def _joined(pieces):
    """One recording from a device's pieces of a session: totals added, the rest as recorded."""
    if len(pieces) == 1:
        return pieces[0]
    first_piece = min(pieces, key=lambda w: (w.start, w.pk or 0))

    def total(name):
        values = [getattr(w, name) for w in pieces if getattr(w, name) is not None]
        return round(sum(values), 3) if values else None

    rated = [w for w in pieces if w.avg_heart_rate is not None]
    peaks = [w.max_heart_rate for w in pieces if w.max_heart_rate is not None]
    return SimpleNamespace(
        source=first_piece.source, external_id=first_piece.external_id, pk=first_piece.pk,
        activity_type=first_piece.activity_type,
        title=next((w.title for w in sorted(pieces, key=lambda w: w.start) if w.title), ''),
        start=first_piece.start, end=max(w.end for w in pieces),
        duration_minutes=total('duration_minutes'),
        distance_km=total('distance_km'), active_energy_kcal=total('active_energy_kcal'),
        avg_heart_rate=(round(sum(w.avg_heart_rate * w.duration_minutes for w in rated)
                              / sum(w.duration_minutes for w in rated), 1) if rated else None),
        max_heart_rate=max(peaks) if peaks else None,
    )


def _metric_count(w) -> int:
    """How many of the figures a recording carries."""
    return sum(getattr(w, name) is not None
               for name in ('distance_km', 'active_energy_kcal', 'avg_heart_rate', 'max_heart_rate'))


def _merged(group) -> dict:
    """One workout from a group: every device, the superset of the figures.

    Where Garmin recorded the session (not just a part of it, its pieces
    counted together) its times, name and figures stand, and other devices fill only what it lacks. Otherwise the
    longest recording gives the times, the highest figure wins, and the
    activity is named by the recording with the most figures.
    """
    ordered = sorted(group, key=lambda w: (-w.duration_minutes, w.source, w.pk))
    enough = SPEAKS_FOR_SESSION * ordered[0].duration_minutes
    pieces = [w for w in ordered if w.source == GARMIN]
    garmin = None
    if pieces and sum(w.duration_minutes for w in pieces) >= enough:
        garmin = _joined(pieces)
        ordered = [garmin] + [w for w in ordered if w.source != GARMIN]
    lead = ordered[0]

    def first(name):
        return next((getattr(w, name) for w in ordered if getattr(w, name) not in (None, '')), None)

    def highest(name):
        if garmin is not None and getattr(garmin, name) is not None:
            return getattr(garmin, name)
        values = [getattr(w, name) for w in ordered if getattr(w, name) is not None]
        return max(values) if values else None

    # A short piece never names the session. Stable: the longest first among equals.
    richest = sorted(ordered, key=lambda w: (w is not garmin, w.duration_minutes < enough, -_metric_count(w)))
    kind = next((w.activity_type for w in richest if w.activity_type != 'other'), 'other')
    sources = []
    for w in ordered:
        if all(w.source != s['source'] for s in sources):
            sources.append({'source': w.source, 'source_label': SOURCE_LABELS.get(w.source, 'Other sources')})
    return {
        'id': f'{lead.source}:{lead.external_id}',
        'source': lead.source,
        'source_label': sources[0]['source_label'],
        'sources': sources,
        'activity_type': kind,
        'activity_label': label(kind),
        'title': first('title') or None,
        'start': lead.start.astimezone(dt_timezone.utc).isoformat().replace('+00:00', 'Z'),
        'end': lead.end.astimezone(dt_timezone.utc).isoformat().replace('+00:00', 'Z'),
        'duration_minutes': lead.duration_minutes,
        'distance_km': highest('distance_km'),
        'active_energy_kcal': highest('active_energy_kcal'),
        'avg_heart_rate': first('avg_heart_rate'),
        'max_heart_rate': highest('max_heart_rate'),
    }


def listing(person, now=None) -> dict:
    """``{"workouts": [...]}``: the person's sessions of the last 90 days, newest first.

    A session more than one device recorded is one entry (``sources`` names
    every device; ``source`` is Garmin where it recorded the session, else the
    one with the longest recording). The
    stored rows stay one per device, so a sync read again changes nothing here.
    """
    from omop_core.models import WearableWorkout

    now = now or timezone.now()
    rows = list(WearableWorkout.objects.filter(person=person, start__gte=now - timedelta(days=WINDOW_DAYS))
                .order_by('-start', '-pk')[:MAX_LISTED])
    merged = [_merged(group) for group in _group(_without_copies(rows))]
    merged.sort(key=lambda w: (w['start'], w['id']), reverse=True)
    return {'workouts': merged}
