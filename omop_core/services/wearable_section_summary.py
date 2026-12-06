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

from django.conf import settings
from django.core.cache import cache

from omop_core.services import wearable_metric_series as metric_series

logger = logging.getLogger(__name__)

MODEL = 'claude-opus-5-5'
CACHE_SECONDS = 7 * 24 * 3600
# One request writes every section, inside the web request that asked for it.
TIMEOUT_SECONDS = 25
RECENT_DAYS = 7
# Fewer days than this on either side is no comparison.
MIN_DAYS_TO_COMPARE = 3

# section key -> (title, fields). The fields are the tab's, in its order;
# tests/test_wearable_section_summary.py holds this to WearableTab.tsx.
SECTIONS = {
    'cardiovascular': ('Cardiovascular', (
        'resting_heart_rate_avg_30d', 'heart_rate_max_avg_30d', 'heart_rate_min_avg_30d',
        'heart_rate_mean_avg_30d', 'systolic_bp_avg_30d', 'diastolic_bp_avg_30d',
        'hrv_sdnn_avg_30d', 'hrv_rmssd_avg_30d',
    )),
    'sleep': ('Sleep', (
        'sleep_duration_hours_avg_30d', 'deep_sleep_hours_avg_30d', 'light_sleep_hours_avg_30d',
        'rem_sleep_hours_avg_30d', 'awake_hours_avg_30d', 'sleep_latency_min_avg_30d',
        'time_in_bed_hours_avg_30d',
    )),
    'respiratory': ('Respiratory', (
        'oxygen_saturation_min_30d', 'oxygen_saturation_avg_30d', 'respiratory_rate_avg_30d',
    )),
    'body': ('Body', (
        'body_mass_avg_30d', 'body_height_cm_avg_30d', 'body_bmi_avg_30d', 'body_fat_pct_avg_30d',
        'body_water_pct_avg_30d', 'muscle_mass_kg_avg_30d', 'bone_mass_kg_avg_30d',
    )),
    'activity': ('Activity', (
        'median_daily_steps_30d', 'active_minutes_per_day_30d', 'activity_minutes_per_day_30d',
        'workout_minutes_per_day_30d', 'activity_trend_30d', 'distance_km_per_day_30d',
        'flights_climbed_per_day_30d',
    )),
    'energy': ('Energy', (
        'active_energy_per_day_30d', 'basal_energy_per_day_30d', 'sedentary_hours_per_day_30d',
        'vo2_max_avg_30d',
    )),
    'gait-mobility': ('Gait & Mobility', (
        'walking_speed_avg_30d', 'walking_step_length_avg_30d',
        'walking_double_support_pct_avg_30d', 'walking_hr_avg_30d',
    )),
}

_SYSTEM = """You write the short notes shown beside each section of a person's wearable-device \
page in a personal health record. Many of its users are living with cancer or are in treatment, \
so some will be fatigued, anaemic or on medicines that change heart rate, sleep and weight.

You are given, per section, each metric's 30-day figure and, where there are enough days, the \
mean of the last 7 days against the mean of the days before. For each section write:

- summary: one or two plain sentences on what the numbers show: where they sit against typical \
adult ranges and what has changed lately. Quote the figures that matter. Say nothing about a \
metric that has no figure.
- recommendations: one to three things the person can do, each a single sentence that starts \
with a verb and is specific to these numbers. When a figure is somewhere a clinician would \
want to know about (for example resting blood pressure at or above 140/90, oxygen saturation \
dipping below 90%, a resting heart rate that has climbed by ten beats, weight that has moved \
by several percent in a month), make the first recommendation to raise it with the care team.

Write to the person as "you". Do not diagnose, name a disease, or suggest starting, stopping \
or changing a medicine. Do not tell someone in treatment to push through fatigue. A wearable's \
figures are estimates: do not treat one as a clinical measurement. No headings, lists inside \
sentences, emoji or exclamation marks. Return only sections you were given."""

_SCHEMA = {
    'type': 'object',
    'properties': {
        'sections': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'section': {'type': 'string'},
                    'summary': {'type': 'string'},
                    'recommendations': {'type': 'array', 'items': {'type': 'string'}},
                },
                'required': ['section', 'summary', 'recommendations'],
                'additionalProperties': False,
            },
        },
    },
    'required': ['sections'],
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


def cache_key(person_id, values: dict) -> str:
    return f'wearable-section-summary:{person_id}:{_digest(values)}'


def _recent_change(person, field: str, anchor):
    """The last week's mean against the mean of the window's earlier days, accepted days only."""
    days = [day for day in metric_series.series(person, field, anchor, include_groups=False)['days']
            if day['counted'] and day['status'] == 'accepted']
    recent, earlier = days[-RECENT_DAYS:], days[:-RECENT_DAYS]
    if len(recent) < MIN_DAYS_TO_COMPARE or len(earlier) < MIN_DAYS_TO_COMPARE:
        return None
    mean = lambda rows: round(sum(row['value'] for row in rows) / len(rows), 2)  # noqa: E731
    return {'last_7_days_mean': mean(recent), 'earlier_days_mean': mean(earlier),
            'days_with_data': len(days)}


def _evidence(person, values: dict, anchor) -> list[dict]:
    """What the model is shown: labels and numbers, nothing that says whose they are."""
    sections = []
    for key, fields in values.items():
        metrics = []
        for name, value in fields.items():
            metric = {'metric': metric_series.FIELD_METRICS[name][1], '30_day_value': value}
            if name != 'activity_trend_30d':
                change = _recent_change(person, name, anchor)
                if change:
                    metric.update(change)
            metrics.append(metric)
        sections.append({'section': key, 'title': SECTIONS[key][0], 'metrics': metrics})
    return sections


def _write(evidence: list[dict]) -> dict | None:
    """Ask Claude for the notes. None when it cannot be asked or does not answer usably."""
    try:
        from omop_core.mapping.anthropic_client import anthropic_client
        response = anthropic_client().with_options(timeout=TIMEOUT_SECONDS, max_retries=0).messages.create(
            model=MODEL,
            max_tokens=8000,
            system=_SYSTEM,
            output_config={
                'effort': 'low',
                'format': {'type': 'json_schema', 'schema': _SCHEMA},
            },
            messages=[{'role': 'user', 'content': json.dumps({'sections': evidence})}],
        )
        if response.stop_reason != 'end_turn':
            logger.warning('wearable_section_summary_unusable stop_reason=%s', response.stop_reason)
            return None
        text = next((block.text for block in response.content if block.type == 'text'), '')
        answered = json.loads(text)['sections']
    except Exception as exc:  # noqa: BLE001 - the tab shows no bubble; never the values or the reply
        logger.warning('wearable_section_summary_failed kind=%s status=%s',
                       type(exc).__name__, getattr(exc, 'status_code', None))
        return None
    asked = {section['section'] for section in evidence}
    out = {}
    for entry in answered:
        summary = str(entry.get('summary', '')).strip()
        if entry.get('section') in asked and summary:
            out[entry['section']] = {
                'summary': summary,
                'recommendations': [str(item).strip() for item in entry.get('recommendations', [])
                                    if str(item).strip()][:3],
            }
    return out or None


def summaries(person, record, anchor) -> dict:
    """``{available, sections: {key: {summary, recommendations}}}`` for *record*'s approved values."""
    if not configured():
        return {'available': False, 'sections': {}}
    values = stored_values(record)
    if not values:
        return {'available': True, 'sections': {}}
    key = cache_key(person.person_id, values)
    sections = cache.get(key)
    if sections is None:
        sections = _write(_evidence(person, values, anchor))
        if sections is None:
            return {'available': False, 'sections': {}}
        cache.set(key, sections, CACHE_SECONDS)
    return {'available': True, 'sections': sections}
