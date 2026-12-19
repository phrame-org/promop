"""A written summary of each Wearables section, with recommendations.

The Wearables tab shows a text bubble beside each section's name. Its words
are written by Claude from the section's 30-day values and how the last week
compares with the weeks before it.

What leaves this deployment is numbers under their field labels: no name, no
identifier, no date, no diagnosis. Only approved values are sent, never a
provisional one. The text is cached under a digest of exactly what was sent,
so it is written again only when a value changes.
"""
import hashlib
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, timedelta

from django.conf import settings
from django.core.cache import cache

from omop_core.services import wearable_metric_series as metric_series

logger = logging.getLogger(__name__)

MODEL = 'claude-opus-5-5'
CACHE_SECONDS = 7 * 24 * 3600
# Each section is its own request, all at once, started inside the web request
# that asked: one request for every section took 20 seconds, too near the web
# server's 30. The request to Claude may run on past DEADLINE_SECONDS (a long
# section, such as Heart & Breathing, can take longer than the web request will
# wait): it is cached when it ends and the next read has it. A 15-second limit
# on the request itself meant those sections never finished at all.
TIMEOUT_SECONDS = 60
CONNECT_SECONDS = 3
# How long the web request waits for the sections in all; one still unwritten
# then is left out of this answer.
DEADLINE_SECONDS = 18
# A note is kept this long after it was written even though a value moved:
# the 30-day figures shift a little with every sync.
MIN_REWRITE_SECONDS = 12 * 3600
# A section that could not be written is not asked for again for this long.
RETRY_SECONDS = 2 * 60
RECENT_DAYS = 7
# How many of the newest days the model is shown by name, so a note can speak of today or last night.
NEWEST_DAYS = 3
# Fewer days than this on either side is no comparison.
MIN_DAYS_TO_COMPARE = 3

# section key -> (title, fields). The fields are the tab's, in its order;
# tests/test_wearable_section_summary.py holds this to WearableTab.tsx.
SECTIONS = {
    'activity': ('Activity & Energy', (
        'median_daily_steps_30d', 'active_minutes_per_day_30d',
        'workout_minutes_per_day_30d', 'activity_trend_30d', 'distance_km_per_day_30d',
        'flights_climbed_per_day_30d', 'active_energy_per_day_30d', 'basal_energy_per_day_30d',
        'total_energy_per_day_30d', 'sedentary_hours_per_day_30d',
    )),
    'sleep': ('Sleep', (
        'sleep_duration_hours_avg_30d', 'deep_sleep_hours_avg_30d', 'light_sleep_hours_avg_30d',
        'rem_sleep_hours_avg_30d', 'awake_hours_avg_30d',
        'time_in_bed_hours_avg_30d', 'sleep_efficiency_pct_avg_30d',
    )),
    'body': ('Body', (
        'body_mass_avg_30d', 'body_bmi_avg_30d', 'body_fat_pct_avg_30d',
        'body_water_pct_avg_30d', 'muscle_mass_kg_avg_30d', 'bone_mass_kg_avg_30d',
    )),
    'cardiovascular': ('Heart & Breathing', (
        'resting_heart_rate_avg_30d', 'heart_rate_max_avg_30d', 'heart_rate_min_avg_30d',
        'heart_rate_mean_avg_30d', 'systolic_bp_avg_30d', 'diastolic_bp_avg_30d',
        'hrv_rmssd_avg_30d', 'hrv_sdnn_avg_30d', 'oxygen_saturation_min_30d',
        'oxygen_saturation_avg_30d', 'respiratory_rate_avg_30d', 'vo2_max_avg_30d',
    )),
    'gait-mobility': ('Gait & Mobility', (
        'walking_speed_avg_30d', 'walking_step_length_avg_30d',
        'walking_double_support_pct_avg_30d', 'walking_hr_avg_30d',
    )),
}

_SYSTEM = """You write the short notes shown beside each section of a person's wearable-device \
page in a personal health record. Many of its users are living with cancer or are in treatment, \
so some will be fatigued, anaemic or on medicines that change heart rate, sleep and weight.

You are given, per section, each metric's 30-day figure, the figures of its newest days \
(newest first) and, where there are enough days, the mean of the last 7 days against the mean of \
the days before. For the section write:

- summary: one plain sentence, 35 words at most, on what the numbers show: where they sit against typical \
adult ranges and what has changed lately. Quote the figures that matter. When the newest days say something \
useful, mention them by name ("today", "yesterday", "last night"): sleep or activity well under or \
over the 30-day figure or a healthy range, such as too little sleep last night or no movement \
yesterday, or an unusually hard day to rest after. Skip them when they only match the average. \
Say nothing about a metric that has no figure.
- recommendations: two or three things the person can do this week, most important first. The \
first is their one thing to focus on: the metric furthest from a healthy range or moving the \
wrong way. Each is one sentence of 30 words at most that starts with a verb and says what to do, \
how much, when and why it helps, using a number taken from these figures. Good: "Add a ten-minute \
walk after lunch and dinner to lift your 3,200 daily steps toward 4,500; it eases stiffness and \
lifts energy." Good: "Go to bed 30 minutes earlier at a set time to close the gap from 5.8 hours \
of sleep; a steady schedule deepens sleep." Not enough: "Stay active", "Get more rest", "Keep \
monitoring". Name a concrete habit (a walk, a bedtime, a stretch, slow breathing, water, a \
protein-rich snack, standing up each hour), never a generic goal. When the figures are already \
healthy, say what to keep doing and the one small step to build on it. When a figure is \
somewhere a clinician would want to know about (for example resting blood pressure at or above \
140/90, oxygen saturation dipping below 90%, a resting heart rate that has climbed by ten beats, \
weight that has moved by several percent in a month), make the first recommendation to raise it \
with the care team and put the lifestyle steps after it.

A newest day with days_ago 0 is today and is still running: its steps, minutes and energy are a \
part of the day, so never call them low and never compare them with a full day. Its sleep is last \
night's and is complete. days_ago 1 is yesterday. When the newest day is older than that, the \
device has not synced lately: say "your latest day", not "today".

Write to the person as "you". Keep every step gentle and achievable for someone who may be \
tired: small steps, not training plans, and rest counts. Do not diagnose, name a disease, or \
suggest starting, stopping or changing a medicine or a supplement. Do not tell someone in \
treatment to push through fatigue. A wearable's figures are estimates: do not treat one as a \
clinical measurement. No headings, lists inside sentences, emoji or exclamation marks."""

_SCHEMA = {
    'type': 'object',
    'properties': {
        'summary': {'type': 'string'},
        'recommendations': {'type': 'array', 'items': {'type': 'string'}},
    },
    'required': ['summary', 'recommendations'],
    'additionalProperties': False,
}


def configured() -> bool:
    return bool(getattr(settings, 'ANTHROPIC_API_KEY', ''))


def _plain(value):
    """A stored figure as JSON can carry it: a Decimal becomes a float."""
    if value is None or value == '':
        return None
    if isinstance(value, (int, float, str)):
        return value
    return float(value)


def stored_values(record) -> dict:
    """section -> {field: value} for the fields the approved record has a figure for."""
    out = {}
    for key, (_title, fields) in SECTIONS.items():
        values = {name: _plain(getattr(record, name, None)) for name in fields}
        values = {name: value for name, value in values.items() if value is not None}
        if values:
            out[key] = values
    return out


def _digest(payload) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(f'{MODEL}\n{_SYSTEM}\n{text}'.encode()).hexdigest()


def cache_key(person_id, section: str) -> str:
    return f'wearable-section-summary:{person_id}:{section}'


def _usable(entry, digest: str, now: float):
    """What a cached entry says: a note, ``False`` for "do not ask yet", or None for "write it"."""
    if not isinstance(entry, dict):
        return None
    age = now - entry.get('at', 0)
    if entry.get('note') is None:
        return False if age < RETRY_SECONDS else None
    if entry.get('digest') == digest or age < MIN_REWRITE_SECONDS:
        return entry['note']
    return None


def _recent_change(person, field: str, anchor):
    """The newest days' figures, and the last seven days' mean against the mean of the window's
    earlier days (accepted days only), as far as there are days for each."""
    found = metric_series.series(person, field, anchor, include_groups=False)
    if not found['window']:
        return None
    result = {}
    today = date.today()
    window_start = found['window']['start']
    newest = [day for day in found['days']
              if day['status'] == 'accepted' and day['date'] >= window_start][-NEWEST_DAYS:]
    if newest:
        # Days ago, not dates: the model is told how recent a day is, never when.
        result['newest_days'] = [
            {'days_ago': (today - date.fromisoformat(day['date'])).days, 'value': day['value']}
            for day in reversed(newest)]
    week_start = date.fromisoformat(found['window']['end']) - timedelta(days=RECENT_DAYS - 1)
    days = [day for day in found['days'] if day['counted'] and day['status'] == 'accepted']
    recent = [day for day in days if date.fromisoformat(day['date']) >= week_start]
    earlier = [day for day in days if date.fromisoformat(day['date']) < week_start]
    if len(recent) < MIN_DAYS_TO_COMPARE or len(earlier) < MIN_DAYS_TO_COMPARE:
        return result or None
    mean = lambda rows: round(sum(row['value'] for row in rows) / len(rows), 2)  # noqa: E731
    result.update({'last_7_days_mean': mean(recent), 'earlier_days_mean': mean(earlier),
                   'days_with_data': len(days)})
    return result


def _evidence(person, key: str, fields: dict, anchor) -> dict:
    """What the model is shown of one section: labels and numbers, nothing that says whose."""
    metrics = []
    for name, value in fields.items():
        metric = {'metric': metric_series.FIELD_METRICS[name][1], '30_day_value': value}
        if name != 'activity_trend_30d':
            change = _recent_change(person, name, anchor)
            if change:
                metric.update(change)
        metrics.append(metric)
    return {'section': SECTIONS[key][0], 'metrics': metrics}


def _write(client, evidence: dict) -> dict | None:
    """Ask Claude for one section's note. None when it cannot be asked or does not answer usably."""
    try:
        response = client.messages.create(
            model=MODEL,
            max_tokens=2000,
            system=_SYSTEM,
            output_config={
                'effort': 'low',
                'format': {'type': 'json_schema', 'schema': _SCHEMA},
            },
            messages=[{'role': 'user', 'content': json.dumps(evidence)}],
        )
        if response.stop_reason != 'end_turn':
            logger.warning('wearable_section_summary_unusable stop_reason=%s section=%s',
                           response.stop_reason, evidence.get('section'))
            return None
        text = next((block.text for block in response.content if block.type == 'text'), '')
        answer = json.loads(text)
        summary = str(answer['summary']).strip()
        if not summary:
            return None
        return {
            'summary': summary,
            'recommendations': [str(item).strip() for item in answer['recommendations']
                                if str(item).strip()][:3],
        }
    except Exception as exc:  # noqa: BLE001 - the tab shows no bubble; never the values or the reply
        logger.warning('wearable_section_summary_failed kind=%s status=%s section=%s',
                       type(exc).__name__, getattr(exc, 'status_code', None), evidence.get('section'))
        return None


def _client():
    import anthropic

    from omop_core.mapping.anthropic_client import anthropic_client
    return anthropic_client().with_options(
        timeout=anthropic.Timeout(TIMEOUT_SECONDS, connect=CONNECT_SECONDS), max_retries=0)


def summaries(person, record, anchor) -> dict:
    """``{available, sections: {key: {summary, recommendations}}}`` for *record*'s approved values.

    A section's note comes from the cache while its values are what it was
    written from, or it is under twelve hours old. The others are written at
    once, each by its own request, and kept as each arrives. One that fails or
    is not back by the deadline is left out; a failure is not tried again for
    two minutes.
    """
    if not configured():
        return {'available': False, 'sections': {}}
    values = stored_values(record)
    now = time.time()
    keys = {section: cache_key(person.person_id, section) for section in values}
    digests = {section: _digest(fields) for section, fields in values.items()}
    cached = cache.get_many(list(keys.values()))
    found = {section: _usable(cached.get(key), digests[section], now) for section, key in keys.items()}
    sections = {section: note for section, note in found.items() if note}
    missing = [section for section, note in found.items() if note is None]
    if missing:
        # The rows are read here; only the requests to Claude leave this thread.
        evidence = {section: _evidence(person, section, values[section], anchor) for section in missing}
        client = _client()

        def write(section):
            note = _write(client, evidence[section])
            cache.set(keys[section], {'digest': digests[section], 'note': note, 'at': time.time()},
                      CACHE_SECONDS)
            return note

        pool = ThreadPoolExecutor(max_workers=len(missing))
        futures = {pool.submit(write, section): section for section in missing}
        done, _late = wait(futures, timeout=DEADLINE_SECONDS)
        # A late section finishes behind the answer and is cached for the next read.
        pool.shutdown(wait=False)
        for future in done:
            note = future.result()
            if note:
                sections[futures[future]] = note
    if values and not sections:
        return {'available': False, 'sections': {}}
    return {'available': True, 'sections': {key: sections[key] for key in values if key in sections}}
