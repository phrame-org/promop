"""The OMOP rows behind a 30-day wearable metric, and its daily values over time (#2887).

Each 30-day aggregate on the Wearables tab is computed by
``patient_record_service._get_wearable_data`` from a patient's measurement and
observation rows. This module reads those same rows back, so the tab can

* show the day-by-day values the aggregate was taken over, as a chart, with the
  30-day window marked, and
* name the concept groups the rows sit in, which is what the OMOP tab opens.

The match mirrors the derivation: a row belongs to a metric when its concept's
code is the metric's wearable code, or, for a row whose concept is not any
wearable code, when its source value is. Entered-in-error rows and readings
outside the metric's artifact bounds are left out, as there. The derivation
also proves a measurement's unit against its source value and drops cleared
history; this does not, since a wearable's row is stored in the unit its
importer wrote.

A day takes its value from its accepted rows, which are what the stored
aggregate is computed from, and only a day with no accepted row takes the
provisional rows' value (marked ``provisional``). A provisional row beside an
accepted one on the same day is counted in ``provisional_rows_excluded``, not
added to the value, so the plotted days reproduce the aggregate.

Total energy has days with no row of its own: the derivation counts a day on
which one device has active and basal energy, and no total was reported, as
that device's sum (#3353, #3365), and so does this (``_with_derived``), as a
source of its own beside the devices that report a total.

Nothing here decides who may read a patient; the caller does. A value is never
logged.
"""
from __future__ import annotations

from datetime import date, timedelta

from django.db.models import BooleanField, Case, Count, Min, Q, Sum, Value, When
from django.utils import timezone

from omop_core.services import omop_row_pages
from omop_core.models import PatientSourceCode
from omop_core.services.source_vocabularies import WEARABLE_DEVICE_VOCABULARIES
from omop_core.services.mappings import (
    WEARABLE_ARTIFACT_BOUNDS, WEARABLE_FIELD_CODES, WEARABLE_METRIC_FIELDS, WEARABLE_TYPE_CONCEPT_ID,
)

# The newest days returned. A wearable adds a row per metric per day, so a
# multi-year history stays a few hundred points; this bounds it regardless.
MAX_DAYS = 365
WINDOW_DAYS = 30

# A day's sum for a metric that accumulates through the day, as the derivation
# totals them before averaging; a mean for the rest.
_SUMMED = frozenset({
    'steps', 'active_minutes', 'sleep_duration', 'distance', 'flights_climbed',
    'active_energy', 'basal_energy',
    'sleep_awake', 'sedentary_time', 'sleep_time_in_bed', 'workout_minutes', 'total_energy',
})

# The sums that grow through the day, for a reader that must not call a day in progress low:
# every summed metric but the sleep ones, which are a night's and complete once it is over.
RUNNING_DAY_METRICS = frozenset(metric for metric in _SUMMED if not metric.startswith('sleep'))

# A day's rows are kept in two parts: the stored aggregate reads the accepted
# ones alone.
_SIDES = ('accepted', 'provisional')

# What each field's number is, in words, for the chart's caption.
AGGREGATES = {
    'median_daily_steps_30d': 'Median of the days\' step totals',
    'activity_trend_30d': 'Compares the mean daily steps of the window\'s first and second halves',
    'oxygen_saturation_min_30d': 'The lowest single reading in the window',
    'total_energy_per_day_30d': (
        'Mean of the days\' totals; a day with no reported total is one device\'s active plus basal energy'),
}


def _statistic(field: str, metric: str) -> str:
    if field == 'oxygen_saturation_min_30d':
        return 'min'
    return 'sum' if metric in _SUMMED else 'mean'


def _aggregate(field: str, metric: str, label: str) -> str:
    if field in AGGREGATES:
        return AGGREGATES[field]
    if _statistic(field, metric) == 'sum':
        return f'Mean of the days\' totals ({label})'
    return f'Mean of the days\' averages ({label})'


def _build_fields() -> dict:
    fields = {}
    for metric, entries in WEARABLE_METRIC_FIELDS.items():
        for name, label in entries:
            fields[name] = (metric, label)
    return fields


# field name -> (metric key, the label the tab gives it)
FIELD_METRICS = _build_fields()

_ALL_CODES = frozenset(WEARABLE_FIELD_CODES.values())

# Per table: the concept's code column and the source value a row is matched by.
_TABLES = {
    'measurements': ('measurement_concept__concept_code', 'measurement_source_value'),
    'observations': ('observation_concept__concept_code', 'observation_source_value'),
}


def _rows(person, table: str, metric: str):
    """The patient's rows of one metric in one table: the derivation's own match."""
    spec = omop_row_pages.SPECS[table]
    code_col, source_col = _TABLES[table]
    code = WEARABLE_FIELD_CODES[metric]
    lo, hi = WEARABLE_ARTIFACT_BOUNDS[metric]
    # A row keys on its concept's code when that is a wearable code, else on its
    # source value, so a present-but-unrelated concept does not shadow the
    # source value.
    by_concept = Q(**{code_col: code})
    by_source = Q(**{source_col: code}) & (
        Q(**{f'{code_col}__isnull': True}) | ~Q(**{f'{code_col}__in': _ALL_CODES}))
    return spec, spec.model.objects.filter(
        by_concept | by_source, person=person, is_erroneous=False,
        value_as_number__isnull=False, value_as_number__gte=lo, value_as_number__lte=hi)


def _merge_days(by_source: dict, summed: bool = False) -> dict:
    """``{day: {'accepted': {...}, 'provisional': {...}}}``: every device's days as one.

    For a metric a day adds up (``summed``), devices are not added together:
    the device with the larger total for a side stands for the day, as the
    stored aggregate counts it.

    Each side is ``{'total', 'n', 'low'}``; the two are kept apart because the
    stored aggregate is computed from the accepted rows alone.
    """
    merged: dict[date, dict] = {}
    for daily in by_source.values():
        for day, entry in daily.items():
            into = merged.setdefault(day, {
                side: {'total': 0.0, 'n': 0, 'low': None} for side in _SIDES})
            for side in _SIDES:
                part, add = into[side], entry[side]
                if summed:
                    # On rows, not on the total alone: a device's day of 0 is a day.
                    if add['n'] and (not part['n'] or add['total'] > part['total']):
                        part.update(add)
                    continue
                part['total'] += add['total']
                part['n'] += add['n']
                if add['low'] is not None:
                    part['low'] = add['low'] if part['low'] is None else min(part['low'], add['low'])
    return merged


# What the tab calls each device a reading can come from.
SOURCE_LABELS = {
    'Apple': 'Apple Health',
    'HealthConnect': 'Health Connect',
    'Garmin': 'Garmin',
    'Oura': 'Oura Ring',
    'Whoop': 'WHOOP',
    'derived': 'Active + basal',
}
OTHER_SOURCE = 'other'
# The days a metric has no reading for and the derivation works out from other
# metrics' readings: a source of its own, since no one device reported them.
DERIVED_SOURCE = 'derived'
# metric -> the metrics a day's value is the sum of when the day has every one
# of them and no reading of the metric itself (``_get_wearable_data``, #3353).
_DERIVED_FROM = {'total_energy': ('active_energy', 'basal_energy')}


def source_devices(person) -> dict:
    """``{(table key, source value as a row stores it): device vocabulary}`` from the patient's inventory."""
    owner = {}
    for table, vocabulary, value in PatientSourceCode.objects.filter(
            person=person, source_vocabulary_id__in=WEARABLE_DEVICE_VOCABULARIES,
            omop_table__in=('measurement', 'observation'),
    ).values_list('omop_table', 'source_vocabulary_id', 'source_value'):
        key = f'{table}s'
        spec = omop_row_pages.SPECS[key]
        cut = spec.model._meta.get_field(spec.source).max_length or 50
        owner[(key, value[:cut])] = vocabulary
    return owner


def _daily_by_source(person, metric: str, owner: dict | None = None) -> dict:
    """``{device: {day: {'accepted': {...}, 'provisional': {...}}}}``: one metric's rows
    split by the device whose code each is filed under.

    A row belongs to the device that holds its source value in the patient's
    inventory, so two devices' rows at one concept are two series, and only an
    importer's row (wearable type concept) can be a device's: a hospital row
    that spells a code like a device's (``spo2``) is not. A row no device
    claims is ``other``.
    """
    owner = source_devices(person) if owner is None else owner
    by_source: dict[str, dict] = {}
    for table in _TABLES:
        spec, qs = _rows(person, table, metric)
        for kind, rows in (('accepted', qs.filter(confidence__isnull=True)),
                           ('provisional', qs.filter(confidence__isnull=False))):
            for row in (rows.values(spec.date, spec.source, spec.type)
                        .annotate(total=Sum('value_as_number'), n=Count(spec.pk),
                                  low=Min('value_as_number'))
                        .order_by()):
                device = (owner.get((table, row[spec.source] or ''), OTHER_SOURCE)
                          if row[spec.type] == WEARABLE_TYPE_CONCEPT_ID else OTHER_SOURCE)
                days = by_source.setdefault(device, {})
                day = days.setdefault(row[spec.date], {
                    side: {'total': 0.0, 'n': 0, 'low': None} for side in _SIDES})
                side = day[kind]
                side['total'] += float(row['total'])
                side['n'] += row['n']
                low = float(row['low'])
                side['low'] = low if side['low'] is None else min(side['low'], low)
    return by_source


def _with_derived(person, metric: str, by_source: dict, owner: dict) -> dict:
    """*by_source* with the days the derivation works out for *metric*, as ``DERIVED_SOURCE``.

    The stored total energy counts a day on which one device has both active
    and basal energy, and no total was reported, as that device's sum; where
    several devices have both, the one with the larger sum stands, and the two
    halves are never taken from two devices. A device's newest day with either
    half is not a day yet: it was synced part way through and is whole only
    once the device has sent a later one (#3365). The same here, for the
    accepted rows and the provisional ones apart, since the stored aggregate
    and the provisional one are each computed from their own rows: an accepted
    half and a provisional half are never added together, and each side has
    its own newest day. A provisional sum is a day only where no total was
    reported at all; beside an accepted total it would only be counted as rows
    left out of the day, and they are not rows of this metric. A derived day's
    ``n`` is the number of rows it was added up from. Only a metric a day adds
    up belongs in ``_DERIVED_FROM``.

    Which device a row is, is one rule here and there: the patient's inventory
    (``source_devices``) and the wearable type concept. Rows no device holds
    are one source in both; here they are added together, where the derivation
    takes the larger writer's, so the two can differ for a day two unheld
    writers both reported.
    """
    parts = _DERIVED_FROM.get(metric)
    if not parts:
        return by_source
    reported = _merge_days(by_source, summed=True)
    halves = [_daily_by_source(person, part, owner) for part in parts]
    # Per side, each day's largest one-device sum.
    paired: dict[str, dict] = {side: {} for side in _SIDES}
    for device in sorted(set.intersection(*(set(half) for half in halves))):
        days = [half[device] for half in halves]
        newest = {side: max((day for daily in days for day, entry in daily.items() if entry[side]['n']),
                            default=None)
                  for side in _SIDES}
        for day in set.intersection(*(set(daily) for daily in days)):
            for side in _SIDES:
                found = [daily[day][side] for daily in days]
                if day == newest[side] or not all(part['n'] for part in found):
                    continue
                total = sum(part['total'] for part in found)
                best = paired[side].get(day)
                if best is None or total > best['total']:
                    paired[side][day] = {
                        'total': total, 'n': sum(part['n'] for part in found), 'low': total}
    derived: dict[date, dict] = {}
    for side in _SIDES:
        for day, entry in paired[side].items():
            if day in reported and (reported[day][side]['n'] or reported[day]['accepted']['n']):
                continue
            derived.setdefault(day, {
                each: {'total': 0.0, 'n': 0, 'low': None} for each in _SIDES})[side] = entry
    return {**by_source, DERIVED_SOURCE: derived} if derived else by_source


def _metric_days(person, metric: str) -> dict:
    """``_daily_by_source`` for *metric*, with its derived days where it has any."""
    owner = source_devices(person)
    return _with_derived(person, metric, _daily_by_source(person, metric, owner), owner)


def _day_list(daily: dict, statistic: str, start, end, cutoff) -> list[dict]:
    """The chart's days for one series: value, status, and whether the aggregate counts the day."""
    ordered = sorted(day for day, entry in daily.items()
                     if entry['accepted']['n'] or entry['provisional']['n'])[-MAX_DAYS:]
    in_window_days = [d for d in ordered if start and start <= d <= end]
    accepted_in_window = any(daily[d]['accepted']['n'] for d in in_window_days)
    days = []
    for day in ordered:
        entry = daily[day]
        accepted = entry['accepted']['n'] > 0
        side = entry['accepted'] if accepted else entry['provisional']
        value = {'sum': side['total'], 'mean': side['total'] / side['n'], 'min': side['low']}[statistic]
        days.append({
            'date': day.isoformat(),
            # Never -0.0: skin temperature against baseline can round to nought from below.
            'value': round(value, 2) or 0.0,
            'rows': side['n'],
            'status': 'accepted' if accepted else 'provisional',
            # Provisional rows beside accepted ones are not part of the value.
            'provisional_rows_excluded': entry['provisional']['n'] if accepted else 0,
            'in_window': bool(start and start <= day <= end),
            # Whether the stored aggregate counts this day.
            'counted': bool(start and start <= day <= end
                            and (cutoff is None or day >= cutoff)
                            and (accepted or not accepted_in_window)),
        })
    return days


def _aggregate_value(field: str, statistic: str, days: list[dict]):
    """One series' 30-day number: the stored field's own aggregate, over its counted days."""
    values = sorted(d['value'] for d in days if d['counted'])
    if not values:
        return None
    if field == 'median_daily_steps_30d':
        mid = len(values) // 2
        number = values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2
    elif statistic == 'min':
        number = values[0]
    else:
        number = sum(values) / len(values)
    return round(number, 2) or 0.0


def _window(by_source: dict, anchor):
    """The 30-day window over every device's days, as ``series`` uses for the one."""
    days = sorted({day for daily in by_source.values() for day, entry in daily.items()
                   if entry['accepted']['n'] or entry['provisional']['n']})
    end = anchor if anchor is not None else (days[-1] if days else None)
    return (end - timedelta(days=WINDOW_DAYS - 1) if end else None), end


def sources(person, field: str, anchor, *, by_source=None, cutoff=None) -> list[dict]:
    """One series per device that holds rows of the field's metric; ``[]`` when no device does.

    Two devices whose codes map to one concept (Garmin's ``steps`` and Oura's
    ``oura_steps``) feed one stored 30-day value. This is each one's own. A
    metric's derived days (``_with_derived``) are a series too, after the
    devices', and are listed even when no device holds a row of the metric.
    """
    metric, _label = FIELD_METRICS[field]
    statistic = _statistic(field, metric)
    by_source = by_source if by_source is not None else _metric_days(person, metric)
    # One device is still named, so a value fed by a single device says whose
    # it is; rows no device holds, alone, are not a source to name.
    if not set(by_source) - {OTHER_SOURCE}:
        return []
    start, end = _window(by_source, anchor)
    cutoff = cutoff if cutoff is not None else _recency_cutoff(person)
    result = []
    for device in sorted(by_source, key=lambda d: (d == OTHER_SOURCE, d == DERIVED_SOURCE, d)):
        days = _day_list(by_source[device], statistic, start, end, cutoff)
        result.append({
            'source': device,
            'label': SOURCE_LABELS.get(device, 'Other sources'),
            'value': _aggregate_value(field, statistic, days),
            'days': days,
        })
    return result


def _groups(person, *metrics: str) -> list[dict]:
    """The concept groups holding the metrics' rows, the largest first.

    A group is what the OMOP tab lists: a concept, or at concept 0 one source
    value. The same keys that tab opens a group by. Several metrics are read
    for a metric with derived days, whose rows are those of the metrics it is
    added up from; the inventory and the concept names are read once for all.
    """
    held = omop_row_pages.device_codes_held(person)
    groups = []
    for table, metric in ((table, metric) for table in _TABLES for metric in metrics):
        spec, qs = _rows(person, table, metric)
        device = omop_row_pages.is_device_row(spec, held[table])
        for row in (qs.annotate(is_device=Case(When(device, then=Value(True)), default=Value(False),
                                                output_field=BooleanField()))
                    .values(spec.concept, spec.source, 'is_device')
                    .annotate(rows=Count(spec.pk))
                    .order_by()):
            unresolved = row[spec.concept] == omop_row_pages.NO_MATCHING_CONCEPT_ID
            groups.append({
                'table': table, 'concept_id': row[spec.concept],
                'source_value': (row[spec.source] or '') if unresolved else None,
                'rows': row['rows'], 'wearable': row['is_device'],
            })
    # Several source values of one concept are one group on the OMOP tab. At
    # concept 0 a device's rows and a hospital's of one spelling (``spo2``) are
    # two, as that tab lists them, so the mark is part of the key there.
    merged: dict = {}
    for group in groups:
        unresolved = group['concept_id'] == omop_row_pages.NO_MATCHING_CONCEPT_ID
        key = (group['table'], group['concept_id'], group['source_value'],
               group['wearable'] if unresolved else None)
        into = merged.setdefault(key, {**group, 'rows': 0, 'wearable': False})
        into['rows'] += group['rows']
        into['wearable'] = into['wearable'] or group['wearable']
    result = sorted(merged.values(), key=lambda g: -g['rows'])
    omop_row_pages.name_groups([{'groups': result}])
    return result


# The derivation reads only the last 90 days of readings when any wearable row
# is that recent, and every row when none is.
RECENCY_DAYS = 90


def _recency_cutoff(person) -> date | None:
    """The day the derivation drops older readings before, or ``None`` when it keeps them all.

    ``_get_wearable_data`` drops every wearable row older than 90 days whenever
    *any* wearable row, of any metric, is newer; with none newer it reads all.
    """
    cutoff = timezone.now().date() - timedelta(days=RECENCY_DAYS)
    for table, (code_col, source_col) in _TABLES.items():
        spec = omop_row_pages.SPECS[table]
        if spec.model.objects.filter(
                Q(**{f'{code_col}__in': _ALL_CODES}) | Q(**{f'{source_col}__in': _ALL_CODES}),
                person=person, is_erroneous=False, value_as_number__isnull=False,
                **{f'{spec.date}__gte': cutoff}).exists():
            return cutoff
    return None


def series(person, field: str, anchor: date | None, include_groups: bool) -> dict:
    """The daily values behind *field*, and (for an admin) the groups holding the rows.

    *anchor* is the last day of the 30-day window the stored aggregate covers
    (the record's ``wearable_last_sync_at``); without one the newest day is used.
    """
    metric, label = FIELD_METRICS[field]
    statistic = _statistic(field, metric)
    by_source = _metric_days(person, metric)
    daily = _merge_days(by_source, summed=metric in _SUMMED)
    ordered = sorted(day for day, entry in daily.items()
                     if entry['accepted']['n'] or entry['provisional']['n'])
    truncated = len(ordered) > MAX_DAYS
    ordered = ordered[-MAX_DAYS:]
    end = anchor if anchor is not None else (ordered[-1] if ordered else None)
    start = end - timedelta(days=WINDOW_DAYS - 1) if end else None

    # Which days the stored aggregate counts (see ``_day_list``): the derivation
    # drops readings older than its recency cutoff, and, when the metric has
    # accepted readings in the window, reads those alone.
    cutoff = _recency_cutoff(person)
    days = _day_list({d: daily[d] for d in ordered}, statistic, start, end, cutoff)
    return {
        'field': field,
        'label': label,
        'metric': metric,
        'statistic': statistic,
        'aggregate': _aggregate(field, metric, label),
        'window': {'start': start.isoformat(), 'end': end.isoformat()} if end else None,
        'days': days,
        # One series per device that feeds this metric, and one for its derived
        # days; empty when there is neither.
        'sources': sources(person, field, anchor, by_source=by_source, cutoff=cutoff),
        'recency_cutoff': cutoff.isoformat() if cutoff else None,
        'truncated': truncated,
        # A derived day's rows are those of the metrics it was added up from.
        'groups': (_groups(person, metric, *(_DERIVED_FROM[metric] if DERIVED_SOURCE in by_source else ()))
                   if include_groups else None),
    }
