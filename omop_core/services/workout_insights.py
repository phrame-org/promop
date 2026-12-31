"""Tips at the top of the Workouts tab, written from the sessions themselves.

The 30-day sections each have a note about their figures
(``wearable_section_summary``). The workouts are the specific things a person
did to earn those figures, so their note is about the doing: the pattern of the
last 30 days, what happened in the last three, and typed tips (do more of
this, ease off that, keep this up, and what else is worth knowing).

Only for a patient who has turned it on (``patient_portal.ai_consent``).

What leaves this deployment is counts, minutes, distances, active energy,
heart rates, the part of the day of each recent session and the names of
activity kinds: no name, no identifier, no date (a session is "2 days ago"),
no device, and no workout title, which is the person's own text. The recovery
figures (resting heart rate, HRV, sleep) come from the approved record only.
The text is cached per person under a digest of the workouts sent, so a new
session or a new day writes it again and an unchanged list does not.
"""
import hashlib
import json
import logging
import secrets
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.db.models import Min
from django.utils import timezone

from omop_core.services import open_wearables
from omop_core.services import wearable_metric_series as metric_series
from omop_core.services import wearable_section_summary as section_summary
from omop_core.services import workouts as workout_service

logger = logging.getLogger(__name__)

WINDOW_DAYS = 30
#: Today and the two days before it: each session of these is sent one by one.
RECENT_DAYS = 3
WEEKS = 4
MAX_RECENT_SESSIONS = 12
MAX_ACTIVITIES = 8
MAX_TIPS = 4
#: An activity kind longer than these is not a kind any device names: a phone's sync sets the
#: text, so anything longer is sent as "Other" rather than as words of somebody's choosing.
MAX_KIND_CHARS = 40
MAX_KIND_WORDS = 5
#: How long the web request waits for the answer (about 5 seconds as measured); one that takes
#: longer is ``pending`` and the page asks again, so the request does not hold a worker for it.
DEADLINE_SECONDS = 12
TIP_KINDS = ('do_more', 'ease_off', 'keep_up', 'insight')
#: The approved 30-day figures that say how the body is taking the load.
RECOVERY_FIELDS = ('resting_heart_rate_avg_30d', 'hrv_rmssd_avg_30d', 'sleep_duration_hours_avg_30d')
#: What was sent changes with every new day, so a note is not read for long.
CACHE_SECONDS = 2 * 24 * 3600
#: While one request is writing, another does not start a second.
WRITING_SECONDS = section_summary.TIMEOUT_SECONDS + 10
#: The most notes written for one person in a day. What is sent depends on the reader's zone
#: (their "today"), which the reader names, so without a limit a reader could ask for a new note
#: under every zone there is. A day needs two or three: a new day, a workout or two. A request
#: Claude refused or failed counts: it was asked.
MAX_WRITES_PER_DAY = 12

# Named by days_ago, the way the sessions are: 0 is today.
_WEEK_LABELS = ('days_ago 0 to 6', 'days_ago 7 to 13', 'days_ago 14 to 20', 'days_ago 21 to 27')

_SYSTEM = """You write the tips shown at the top of the Workouts tab of a person's wearable-device \
page in a personal health record. Many of its users are living with cancer or are in treatment, so \
some will be fatigued, anaemic or on medicines that change heart rate; for them a short walk is a \
real workout and rest is part of the plan.

You are given the workouts their devices recorded: totals for the last 30 days, each of the last \
four weeks, each kind of activity, and the sessions of the last three days, the 12 newest at most \
(days_ago 0 is today, 1 is yesterday). days_of_workout_history says how many of the 30 days the \
devices have been recording workouts: when it is under 30, the days before are unknown, not rest, \
so never call the start of recording an increase. A week with days_known is a part week, only that \
many of its days recorded: never set its total against a full week's. recovery, when present, is \
their 30-day resting heart rate, heart rate variability and sleep, with the last 7 days against \
the days before.

Write:

- summary: one or two plain sentences, 45 words at most, on the 30-day pattern: how often and how \
long they train, which activities carry it, and how the weeks compare. Quote the figures that matter.
- recent: one sentence, 35 words at most, on the last three days: what they did and how it sits \
against their usual week (more, less, harder, a rest). With no session in those days, say how many \
days it has been since the last one and whether that reads as recovery or as a gap.
- tips: two to four, most important first. Each has a kind and a text: one sentence of 30 words \
at most that starts with a verb, names the activity, and says how much and when, using a number \
taken from these figures.
  - do_more: something missing or too rare. For example no strength or resistance work, no easy \
movement between hard days, an activity they did weekly that has stopped, or a weekly total well \
under about 150 minutes of moderate activity when their sessions show they can do more. Good: "Add \
two 15-minute strength sessions on the days between your runs; all 9 of your sessions this month \
were cardio."
  - ease_off: something overdone. Look for many days in a row with no rest day; a last-7-days \
total about half again or more above their earlier weeks; hard sessions (average heart rate close \
to their highest) on back-to-back days; one activity carrying nearly all the load; or load going \
up while resting heart rate rises, heart rate variability falls or sleep shrinks. Say what to cut \
or swap and for how long. Good: "Take tomorrow as a rest day or an easy 20-minute walk; you have \
trained 6 days in a row and your last 7 days total 310 minutes against 190 before."
  - keep_up: a habit that is working and worth protecting.
  - insight: something else worth knowing, such as a time-of-day pattern, late-evening sessions \
beside short sleep, heart rate for the same activity drifting, or a long gap.
Give an ease_off tip only when the figures show it and a do_more tip only when something is \
really missing: never invent a problem to fill a kind. When there is a session in the last three \
days, at least one tip is about it or about what to do next because of it.

Write to the person as "you". Keep every step gentle and achievable for someone who may be \
tired: small steps, not training plans, and rest counts. Do not diagnose, name a disease, or \
suggest starting, stopping or changing a medicine or a supplement. Do not tell someone in \
treatment to push through fatigue. Devices list only what was recorded, so say "recorded" rather \
than assume nothing else was done, and treat heart rates as estimates. No headings, lists inside \
sentences, emoji or exclamation marks."""

_SCHEMA = {
    'type': 'object',
    'properties': {
        'summary': {'type': 'string'},
        'recent': {'type': 'string'},
        'tips': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'kind': {'type': 'string', 'enum': list(TIP_KINDS)},
                    'text': {'type': 'string'},
                },
                'required': ['kind', 'text'],
                'additionalProperties': False,
            },
        },
    },
    'required': ['summary', 'recent', 'tips'],
    'additionalProperties': False,
}


def zone_for(name) -> ZoneInfo | None:
    """The IANA zone a reader named, or None when it is not one."""
    name = open_wearables.clean_time_zone(name)
    return ZoneInfo(name) if name else None


def _kind(name) -> str:
    """The activity kind as it is sent: a device's own short name, or "Other"."""
    if not isinstance(name, str) or not name.strip():
        return 'Other'
    name = name.strip()
    return name if len(name) <= MAX_KIND_CHARS and len(name.split()) <= MAX_KIND_WORDS else 'Other'


def _part_of_day(hour: int) -> str:
    if 5 <= hour < 12:
        return 'morning'
    if 12 <= hour < 17:
        return 'afternoon'
    if 17 <= hour < 22:
        return 'evening'
    return 'night'


def _rounded(value, digits=0):
    if value is None:
        return None
    return round(value) if digits == 0 else round(value, digits)


def _longest_run(days_ago: set[int]) -> int:
    """The most days in a row that each had a workout."""
    best = run = 0
    for day in range(max(days_ago, default=-1) + 1):
        run = run + 1 if day in days_ago else 0
        best = max(best, run)
    return best


def _run_to_now(days_ago: set[int]) -> int:
    """Days in a row with a workout up to today, or to yesterday when today has none yet."""
    day = 0 if 0 in days_ago else 1
    run = 0
    while day in days_ago:
        run, day = run + 1, day + 1
    return run


def evidence(workouts, now: datetime, zone, first: datetime | None = None) -> dict | None:
    """What the model is shown of the listed sessions, or None when the window holds none.

    *workouts* is ``workouts.listing``'s merged list, so a session two devices
    recorded counts once. Days are the reader's own (*zone*), as the tab groups
    them, and are sent as how long ago, never as dates. *first* is when the
    person's earliest stored workout began, which the 90-day list cannot say
    for somebody back after a long gap.
    """
    today = now.astimezone(zone).date()
    sessions = []
    oldest = max(0, (today - first.astimezone(zone).date()).days) if first is not None else 0
    for item in workouts:
        try:
            start = datetime.fromisoformat(str(item['start']).replace('Z', '+00:00')).astimezone(zone)
            minutes = float(item['duration_minutes'])
        except (KeyError, TypeError, ValueError):
            continue
        if start > now + timedelta(days=1):
            # A clock that was wrong, not a session: it would be "today" on every day until its date.
            continue
        days_ago = max(0, (today - start.date()).days)
        oldest = max(oldest, days_ago)
        if days_ago >= WINDOW_DAYS:
            continue
        sessions.append({
            'days_ago': days_ago, 'hour': start.hour, 'minutes': minutes,
            'activity': _kind(item.get('activity_label')),
            'distance_km': item.get('distance_km'), 'kcal': item.get('active_energy_kcal'),
            'avg_hr': item.get('avg_heart_rate'), 'max_hr': item.get('max_heart_rate'),
            'order': start,
        })
    if not sessions:
        return None
    # Workouts are listed only from the day a device first sent one: the days before are unknown.
    history = min(WINDOW_DAYS, oldest + 1)
    days = {s['days_ago'] for s in sessions}
    minutes = sum(s['minutes'] for s in sessions)
    peaks = [s['max_hr'] for s in sessions if s['max_hr'] is not None]
    totals = {
        'sessions': len(sessions),
        'minutes': _rounded(minutes),
        'days_with_a_workout': len(days),
        'most_days_in_a_row': _longest_run(days),
        'days_in_a_row_up_to_now': _run_to_now(days),
        'days_since_last_workout': min(days),
    }
    if history >= 7:
        # Under a week of history is no weekly rate: the days known say what there is to say.
        totals['minutes_per_week'] = _rounded(minutes * 7 / history)
    if peaks:
        totals['highest_heart_rate'] = _rounded(max(peaks))

    weeks = []
    for index, name in enumerate(_WEEK_LABELS[:WEEKS]):
        if index * 7 >= history:
            break
        inside = [s for s in sessions if index * 7 <= s['days_ago'] < (index + 1) * 7]
        week = {'week': name, 'sessions': len(inside),
                'minutes': _rounded(sum(s['minutes'] for s in inside)),
                'days_with_a_workout': len({s['days_ago'] for s in inside})}
        if history < (index + 1) * 7:
            # The week recording began in: only this many of its days are known.
            week['days_known'] = history - index * 7
        weeks.append(week)

    kinds = defaultdict(list)
    for s in sessions:
        kinds[s['activity']].append(s)
    by_activity = []
    for name, group in kinds.items():
        total = sum(s['minutes'] for s in group)
        entry = {'activity': name, 'sessions': len(group), 'minutes': _rounded(total),
                 'average_minutes': _rounded(total / len(group)),
                 'sessions_last_7_days': sum(1 for s in group if s['days_ago'] < 7),
                 'days_since_last': min(s['days_ago'] for s in group)}
        km = [s['distance_km'] for s in group if s['distance_km'] is not None]
        if km:
            entry['distance_km'] = _rounded(sum(km), 1)
        rates = [s['avg_hr'] for s in group if s['avg_hr'] is not None]
        if rates:
            entry['average_heart_rate'] = _rounded(sum(rates) / len(rates))
        by_activity.append(entry)
    by_activity.sort(key=lambda e: (-e['minutes'], e['activity']))

    recent = []
    newest_first = sorted(sessions, key=lambda s: s['order'], reverse=True)
    for s in [s for s in newest_first if s['days_ago'] < RECENT_DAYS][:MAX_RECENT_SESSIONS]:
        entry = {'days_ago': s['days_ago'], 'part_of_day': _part_of_day(s['hour']),
                 'activity': s['activity'], 'minutes': _rounded(s['minutes'])}
        for key, name, digits in (('distance_km', 'distance_km', 1), ('avg_hr', 'average_heart_rate', 0),
                                  ('max_hr', 'max_heart_rate', 0), ('kcal', 'active_energy_kcal', 0)):
            if s[key] is not None:
                entry[name] = _rounded(s[key], digits)
        recent.append(entry)

    return {
        'window_days': WINDOW_DAYS,
        'days_of_workout_history': history,
        'totals': totals,
        'weeks': weeks,
        'by_activity': by_activity[:MAX_ACTIVITIES],
        'last_three_days': recent,
    }


def _recovery(person, record, anchor) -> list:
    """The approved record's resting heart rate, HRV and sleep, each with its recent change."""
    metrics = []
    for name in RECOVERY_FIELDS:
        value = section_summary._plain(getattr(record, name, None))
        if value is None:
            continue
        metric = {'metric': metric_series.FIELD_METRICS[name][1], '30_day_value': value}
        change = section_summary._recent_change(person, name, anchor) or {}
        # The section notes' day-by-day figures count days by the server's clock, not the
        # reader's as the sessions here do: only the week against the weeks before is sent.
        change.pop('newest_days', None)
        metric.update(change)
        metrics.append(metric)
    return metrics


def cache_key(person_id, digest: str = '') -> str:
    """Where a note is kept: per person and per what was sent, so asking again under another
    time zone (another "today") finds its own note instead of writing over this one."""
    return f'workout-insights:{person_id}:{digest[:32]}' if digest else f'workout-insights:{person_id}'


def _digest(sent: dict) -> str:
    text = json.dumps(sent, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(f'{section_summary.MODEL}\n{_SYSTEM}\n{text}'.encode()).hexdigest()


def _writes_counter(person_id, now) -> str:
    return f'{cache_key(person_id)}:writes:{now.astimezone(dt_timezone.utc).date().isoformat()}'


def _may_write(person_id, now) -> bool:
    """Whether another note may be written for this person today (``MAX_WRITES_PER_DAY``)."""
    written = cache.get(_writes_counter(person_id, now))
    return not isinstance(written, int) or written < MAX_WRITES_PER_DAY


def _count_write(person_id, now) -> None:
    """One more request to Claude for this person today. Counted when it is sent, not before."""
    counter = _writes_counter(person_id, now)
    cache.add(counter, 0, 2 * 24 * 3600)
    try:
        cache.incr(counter)
    except ValueError:      # the counter lapsed between the two calls
        pass


def _shape(answer) -> dict | None:
    """Claude's answer as the tab shows it, or None when it holds nothing to show."""
    summary = str(answer['summary']).strip()
    if not summary:
        return None
    tips = []
    for tip in answer['tips']:
        kind, text = tip.get('kind'), str(tip.get('text') or '').strip()
        if kind in TIP_KINDS and text:
            tips.append({'kind': kind, 'text': text})
    return {'summary': summary, 'recent': str(answer['recent']).strip(), 'tips': tips[:MAX_TIPS]}


def _write(client, sent: dict) -> dict | None:
    """Ask Claude for the tips. None when it cannot be asked or does not answer usably."""
    try:
        answer, stop_reason = section_summary.ask(client, _SYSTEM, _SCHEMA, sent)
        if answer is None:
            logger.warning('workout_insights_unusable stop_reason=%s', stop_reason)
            return None
        return _shape(answer)
    except Exception as exc:  # noqa: BLE001 - the tab shows no panel; never the sessions or the reply
        logger.warning('workout_insights_failed kind=%s status=%s',
                       type(exc).__name__, getattr(exc, 'status_code', None))
        return None


def insights(person, record=None, anchor=None, zone=None, now=None) -> dict:
    """``{available, pending, insights}`` for *person*'s workouts of the last 30 days.

    ``insights`` is ``{summary, recent, tips: [{kind, text}]}``, or None when
    there is nothing to show: no workout in the window, a failure (not asked
    again for two minutes), the day's limit of notes reached, or an answer still
    being written, which ``pending`` says so the page can ask again. ``available`` is false only where this
    deployment cannot write them, or the person
    has not turned them on (``patient_portal.ai_consent``).
    """
    from patient_portal import ai_consent

    # Without the patient's permission nothing is read, sent or served from the cache.
    if not section_summary.configured() or not ai_consent.granted(person):
        return {'available': False, 'pending': False, 'insights': None}
    now = now or timezone.now()
    zone = zone or timezone.get_current_timezone()
    from omop_core.models import WearableWorkout

    first = WearableWorkout.objects.filter(person=person).aggregate(first=Min('start'))['first']
    sent = evidence(workout_service.listing(person, now)['workouts'], now, zone, first)
    if sent is None:
        return {'available': True, 'pending': False, 'insights': None}
    key = cache_key(person.person_id, _digest(sent))
    entry = cache.get(key)
    if isinstance(entry, dict):
        # A note, or the mark a failure left: not asked for again until it lapses.
        return {'available': True, 'pending': False, 'insights': entry.get('note')}
    marker, mine = f'{cache_key(person.person_id)}:writing', secrets.token_hex(8)
    if not cache.add(marker, mine, WRITING_SECONDS):
        return {'available': True, 'pending': True, 'insights': None}

    def release():
        # Only the marker this request set: one that outlived it belongs to a later request.
        if cache.get(marker) == mine:
            cache.delete(marker)

    def write(client, asked):
        try:
            note = _write(client, asked)
            try:
                cache.set(key, {'note': note}, CACHE_SECONDS if note else section_summary.RETRY_SECONDS)
            except Exception as exc:  # noqa: BLE001 - the note is still this request's answer
                logger.warning('workout_insights_not_kept kind=%s', type(exc).__name__)
            return note
        finally:
            release()

    try:
        # The request that held the marker a moment ago may just have kept this very note.
        entry = cache.get(key)
        limited = not isinstance(entry, dict) and not _may_write(person.person_id, now)
        if limited:
            logger.info('workout_insights_day_limit')
        if isinstance(entry, dict) or limited:
            release()
            return {'available': True, 'pending': False,
                    'insights': entry.get('note') if isinstance(entry, dict) else None}
        # The rows are read here; only the request to Claude leaves this thread.
        recovery = _recovery(person, record, anchor) if record is not None else []
        client = section_summary._client()
        pool = ThreadPoolExecutor(max_workers=1)
        _count_write(person.person_id, now)
        future = pool.submit(write, client, {**sent, 'recovery': recovery} if recovery else sent)
    except Exception:
        release()
        raise
    # A late answer finishes behind this one and is cached for the next read.
    pool.shutdown(wait=False)
    wait([future], timeout=DEADLINE_SECONDS)
    if not future.done():
        return {'available': True, 'pending': True, 'insights': None}
    try:
        note = future.result()
    except Exception as exc:  # noqa: BLE001 - the cache refused the note: no panel, and no 500
        logger.warning('workout_insights_not_kept kind=%s', type(exc).__name__)
        note = None
    return {'available': True, 'pending': False, 'insights': note}
