import { sourceColor } from './wearableDevices';
import { useContext, useEffect, useState, type ComponentProps, type ReactNode } from 'react';
import { ChartLine, ListTree } from 'lucide-react';
import {
  CartesianGrid, Line, LineChart, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts';
import { clinicalClient, clinicalUrl } from '@/api/clinicalTransport';
import ClinicalField from '../ClinicalField';
import ProvisionalBadge from '../ProvisionalBadge';
import type { OmopFocus } from '@/components/Patient/omopRows';
import { MetricContext } from './wearableMetricContext';
import { latestDayLabel, latestOf } from './wearableLatest';
import metricKeys from './wearableMetricKeys.json';
import { wearableMetricMappingsUrl } from '@/components/CodeMappings/mappingLinks';
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle,
} from '@/components/ui-labs/dialog';

/**
 * What sits to the right of each 30-day aggregate on the Wearables tab (#2887):
 * a link to the OMOP rows it was computed from, and a chart of its daily values
 * over time with the 30-day window marked.
 */

interface MetricDay {
  date: string;
  value: number;
  rows: number;
  status: 'accepted' | 'provisional';
  /** Provisional rows beside accepted ones on this day: not part of `value`. */
  provisional_rows_excluded: number;
  in_window: boolean;
  /** Whether the stored aggregate counts this day (in the window, recent enough, and accepted where it needs to be). */
  counted: boolean;
}

/** One device's own series of a metric two or more devices feed. */
interface SourceSeries {
  source: string;
  label: string;
  /** The device's own 30-day number, computed as the stored field is. */
  value: number | null;
  /**
   * How many of the days are the device's own sum of other metrics (total
   * energy from its active and basal energy), for a day it reported no reading.
   */
  derived_days?: number;
  days: MetricDay[];
}

/** What to say of a line that is partly worked out; one made of nothing else says so in its label. */
function derivedNote(s: SourceSeries): string | null {
  const n = s.derived_days ?? 0;
  if (!n || n >= s.days.length) return null;
  return `${n} ${n === 1 ? 'day' : 'days'} from active + basal`;
}

interface MetricGroup extends OmopFocus {
  rows: number;
  concept_name?: string | null;
  concept_code?: string | null;
  vocabulary_id?: string | null;
}

interface MetricSeries {
  field: string;
  label: string;
  statistic: 'sum' | 'mean' | 'min';
  aggregate: string;
  window: { start: string; end: string } | null;
  days: MetricDay[];
  /** One series per device that feeds this metric; empty when no device does. */
  sources?: SourceSeries[];
  /**
   * The phone's health stores (Apple Health, Health Connect) whose days are not
   * read because a connected device reported them, with how many (#3388).
   */
  superseded?: { source: string; label: string; days: number }[];
  /** The derivation reads no reading older than this day, when any wearable reading is newer. */
  recency_cutoff: string | null;
  truncated: boolean;
  /** Null for a reader who does not see the OMOP tab. */
  groups: MetricGroup[] | null;
}


const STATUS_COLOR = { accepted: '#0f766e', provisional: '#b45309' } as const;

const STATUS_LABEL = { accepted: 'Accepted', provisional: 'Provisional' } as const;

function groupName(group: MetricGroup) {
  return group.concept_id === 0
    ? (group.source_value || '(no source value)')
    : (group.concept_name || `Concept ${group.concept_id}`);
}

// A field's chart and its Key Health Metrics thumbnail ask for the same series
// in the same render; they share the one request while it is in flight.
const inFlight = new Map<string, Promise<MetricSeries>>();

function fetchSeries(personId: number, field: string, refreshKey?: string): Promise<MetricSeries> {
  const key = `${personId}|${field}|${refreshKey ?? ''}`;
  let pending = inFlight.get(key);
  if (!pending) {
    pending = clinicalClient()
      .get(clinicalUrl(`/v1/patient-records/${personId}/wearable-metric/`), { params: { field } })
      .then((res: { data: MetricSeries }) => res.data)
      .finally(() => { inFlight.delete(key); });
    inFlight.set(key, pending);
  }
  return pending;
}

function useMetricSeries(personId: number | undefined, field: string, enabled: boolean, refreshKey?: string) {
  const [series, setSeries] = useState<MetricSeries | null>(null);
  const [state, setState] = useState<'idle' | 'loading' | 'error'>('idle');
  useEffect(() => {
    if (!enabled || personId == null) return undefined;
    let cancelled = false;
    (async () => {
      setState('loading');
      try {
        const data = await fetchSeries(personId, field, refreshKey);
        if (!cancelled) {
          setSeries(data);
          setState('idle');
        }
      } catch {
        if (!cancelled) setState('error');
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [enabled, personId, field, refreshKey]);
  return { series, state };
}

/**
 * A chart's tooltip is taller than the small charts it sits on (a 3-device day
 * is a heading and three lines, in a 112 px or 48 px chart), so it is allowed
 * out of the chart's box and drawn above what is around it. The container does
 * not clip it either (see InlineChart); it never takes the pointer.
 */
const TOOLTIP_FRAME = {
  allowEscapeViewBox: { x: true, y: true },
  wrapperStyle: { zIndex: 50, pointerEvents: 'none' as const },
};

const DAY_MS = 86_400_000;

/**
 * The line at zero on the chart of a difference (skin temperature against the
 * wearer's baseline). Zero is what its days are read against, above it warmer
 * than usual and below it cooler, so it is drawn whether or not a day falls
 * below it; any other chart with a day below zero gets it too.
 */
const ZERO_LINE = (
  <ReferenceLine y={0} stroke="#94a3b8" strokeDasharray="4 2" ifOverflow="extendDomain" />
);
const AGAINST_BASELINE = new Set(['skin_temp_deviation_avg_30d']);
const hasZeroLine = (field: string, days: { value: number }[]) => (
  AGAINST_BASELINE.has(field) || days.some((d) => d.value < 0));
const toTime = (iso: string) => new Date(`${iso}T00:00:00Z`).getTime();

function dayLabel(iso: string) {
  const parsed = new Date(`${iso}T00:00:00Z`);
  return Number.isNaN(parsed.getTime())
    ? iso
    : parsed.toLocaleDateString(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' });
}

function Chart({ series, compact = false, bare = false, lineColor = '#64748b' }: {
  series: MetricSeries; compact?: boolean; bare?: boolean; lineColor?: string;
}) {
  const { days, window } = series;
  // A time axis, so a gap in syncing is a gap on the chart and the 30-day band is 30 days wide.
  const points = days.map((d) => ({ ...d, time: toTime(d.date) }));
  const uncounted = days.filter((d) => d.in_window && !d.counted).length;
  const low = Math.min(points[0].time, window ? toTime(window.start) : Infinity);
  const high = Math.max(points[points.length - 1].time, window ? toTime(window.end) : -Infinity);
  return (
    <div>
      {/* A chart is a picture of numbers; the same numbers as a table are what a
          screen reader (and a test) can read. */}
      {!compact && (
      <table className="sr-only">
        <caption>{series.label} by day</caption>
        <thead><tr><th>Date</th><th>Value</th><th>Rows</th><th>Status</th><th>In the aggregate</th></tr></thead>
        <tbody>
          {days.map((d) => (
            <tr key={d.date}>
              <td>{d.date}</td><td>{d.value}</td><td>{d.rows}</td><td>{STATUS_LABEL[d.status]}</td>
              <td>{d.counted ? 'Counted' : 'Not counted'}</td>
            </tr>
          ))}
        </tbody>
      </table>
      )}
      <div className={bare ? 'h-12 w-full' : compact ? 'h-28 w-full' : 'h-64 w-full'} aria-hidden="true">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={points} margin={{ top: 8, right: 12, bottom: 4, left: 0 }}>
            <CartesianGrid strokeDasharray="3 3" vertical={false} />
            <XAxis
              dataKey="time"
              type="number"
              scale="time"
              domain={[low - DAY_MS, high + DAY_MS]}
              tickFormatter={(time) => dayLabel(new Date(Number(time)).toISOString().slice(0, 10))}
              tick={{ fontSize: 11 }}
              minTickGap={24}
              hide={compact}
            />
            <YAxis tick={{ fontSize: 11 }} width={48} domain={['auto', 'auto']} hide={compact} />
            {hasZeroLine(series.field, days) && ZERO_LINE}
            {window && (
              <ReferenceArea
                x1={toTime(window.start)}
                x2={toTime(window.end)}
                fill="#0f766e"
                fillOpacity={0.08}
                ifOverflow="extendDomain"
              />
            )}
            <Tooltip
              {...TOOLTIP_FRAME}
              labelFormatter={(time) => dayLabel(new Date(Number(time)).toISOString().slice(0, 10))}
              formatter={(value) => [String(value), series.label]}
            />
            <Line
              type="linear"
              dataKey="value"
              stroke={lineColor}
              strokeWidth={1.5}
              isAnimationActive={false}
              dot={(props: { cx?: number; cy?: number; payload?: MetricDay; index?: number }) => {
                const { cx, cy, payload, index } = props;
                if (cx == null || cy == null || !payload) return <g key={index} />;
                const color = STATUS_COLOR[payload.status];
                // A day in the window the aggregate does not count is drawn hollow.
                const hollow = payload.in_window && !payload.counted;
                return (
                  <circle
                    key={payload.date}
                    cx={cx}
                    cy={cy}
                    r={3.5}
                    fill={hollow ? '#fff' : color}
                    stroke={color}
                    strokeWidth={hollow ? 1.5 : 1}
                  />
                );
              }}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
      {!bare && (
      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
        <span className="inline-flex items-center gap-1">
          <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: STATUS_COLOR.accepted }} />
          Accepted
        </span>
        <span className="inline-flex items-center gap-1">
          <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: STATUS_COLOR.provisional }} />
          Provisional (no approved metric to OMOP mapping)
        </span>
        {uncounted > 0 && (
          <span className="inline-flex items-center gap-1">
            <span className="inline-block h-2.5 w-2.5 rounded-full border-2 border-slate-500 bg-white" />
            In the window but not counted in the aggregate ({uncounted})
          </span>
        )}
        {window && (
          <span className="inline-flex items-center gap-1">
            <span className="inline-block h-2.5 w-4 rounded-sm bg-teal-700/10" />
            The 30 days the aggregate covers: {dayLabel(window.start)} to {dayLabel(window.end)}
          </span>
        )}
      </div>
      )}
      {!bare && uncounted > 0 && (
        <p role="note" className="mt-1 text-xs text-muted-foreground">
          {series.recency_cutoff && `Readings before ${dayLabel(series.recency_cutoff)} are not read while newer ones exist. `}
          A day that has only provisional readings is not in the value while accepted readings are.
        </p>
      )}
    </div>
  );
}

function formatValue(value: number | null) {
  return value == null ? 'no value' : value.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

const TREND_COLOR = { good: '#2e7d32', bad: '#c62828', neutral: '#1565c0' } as const;
const TREND_SPOKEN = { good: ', better than your average', bad: ', worse than your average', neutral: '' } as const;
const ARROW = { up: '\u2191', down: '\u2193', flat: '\u2014' } as const;
const MOVEMENT_SPOKEN = { up: ', up', down: ', down', flat: ', about the same' } as const;

/** The newest day's number at the right of the 30-day value, coloured, with its arrow. */
function LatestValue({ field, days }: { field: string; days: MetricDay[] }) {
  const latest = latestOf(field, days);
  if (!latest) return null;
  const { day, movement, trend } = latest;
  const signed = AGAINST_BASELINE.has(field) && day.value > 0 ? '+' : '';
  const shown = `${signed}${formatValue(day.value)}`;
  const when = latestDayLabel(day.date);
  const spoken = `${when}: ${shown}${movement ? MOVEMENT_SPOKEN[movement] : ''}${TREND_SPOKEN[trend]}`;
  return (
    <div className="shrink-0 text-right" role="img" aria-label={spoken}>
      <div className="text-xl font-semibold leading-none" style={{ color: TREND_COLOR[trend] }}>
        {movement && <span className="mr-1">{ARROW[movement]}</span>}
        {shown}
      </div>
      <div className="mt-1 text-[11px] text-muted-foreground">{when}</div>
    </div>
  );
}

/** Every device's days on one chart: a line each, so the devices can be read against each other. */
function MultiChart({ series, sources, compact = false, bare = false }: {
  series: MetricSeries; sources: SourceSeries[]; compact?: boolean; bare?: boolean;
}) {
  const { window } = series;
  const times = [...new Set(sources.flatMap((s) => s.days.map((d) => toTime(d.date))))].sort((a, b) => a - b);
  const points = times.map((time) => {
    const point: Record<string, number> = { time };
    sources.forEach((s, i) => {
      const day = s.days.find((d) => toTime(d.date) === time);
      if (day) point[`v${i}`] = day.value;
    });
    return point;
  });
  const low = Math.min(times[0], window ? toTime(window.start) : Infinity);
  const high = Math.max(times[times.length - 1], window ? toTime(window.end) : -Infinity);
  return (
    <div>
      {!compact && (
      <ul aria-label={`${series.label} by device`} className="mb-2 flex flex-wrap gap-x-5 gap-y-1 text-sm">
        {sources.map((s, i) => (
          <li key={s.source} className="inline-flex items-center gap-1.5">
            <span className="inline-block h-2.5 w-2.5 rounded-full"
              style={{ background: sourceColor(s.source, i) }} aria-hidden="true" />
            <span className="font-medium">{s.label}</span>
            <span className="text-muted-foreground">{formatValue(s.value)}</span>
            {derivedNote(s) && <span className="text-xs text-muted-foreground">({derivedNote(s)})</span>}
          </li>
        ))}
      </ul>
      )}
      {!compact && (
      <table className="sr-only">
        <caption>{series.label} by day and device</caption>
        <thead>
          <tr><th>Date</th>{sources.map((s) => <th key={s.source}>{s.label}</th>)}</tr>
        </thead>
        <tbody>
          {times.map((time) => {
            const iso = new Date(time).toISOString().slice(0, 10);
            return (
              <tr key={time}>
                <td>{iso}</td>
                {sources.map((s) => {
                  const day = s.days.find((d) => d.date === iso);
                  return <td key={s.source}>{day ? `${day.value} (${STATUS_LABEL[day.status]})` : ''}</td>;
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
      )}
      <div className={bare ? 'h-12 w-full' : compact ? 'h-28 w-full' : 'h-64 w-full'} aria-hidden="true">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={points} margin={{ top: 8, right: 12, bottom: 4, left: 0 }}>
            <CartesianGrid strokeDasharray="3 3" vertical={false} />
            <XAxis
              dataKey="time"
              type="number"
              scale="time"
              domain={[low - DAY_MS, high + DAY_MS]}
              tickFormatter={(time) => dayLabel(new Date(Number(time)).toISOString().slice(0, 10))}
              tick={{ fontSize: 11 }}
              minTickGap={24}
              hide={compact}
            />
            <YAxis tick={{ fontSize: 11 }} width={48} domain={['auto', 'auto']} hide={compact} />
            {hasZeroLine(series.field, sources.flatMap((s) => s.days)) && ZERO_LINE}
            {window && (
              <ReferenceArea x1={toTime(window.start)} x2={toTime(window.end)}
                fill="#0f766e" fillOpacity={0.08} ifOverflow="extendDomain" />
            )}
            <Tooltip
              {...TOOLTIP_FRAME}
              labelFormatter={(time) => dayLabel(new Date(Number(time)).toISOString().slice(0, 10))}
              formatter={(value, name) => [String(value), String(name)]}
            />
            {sources.map((s, i) => {
              const color = sourceColor(s.source, i);
              return (
                <Line
                  key={s.source}
                  name={s.label}
                  type="linear"
                  dataKey={`v${i}`}
                  stroke={color}
                  strokeWidth={1.75}
                  connectNulls
                  isAnimationActive={false}
                  dot={{ r: 3, fill: color, stroke: color }}
                />
              );
            })}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}

/**
 * A metric's chart, shown with the value rather than behind a button: the
 * 30-day number sits over the top-left of the chart, and each device that
 * feeds it sits under it with its own value, in its line's colour. One device
 * is named too, so a value says whose it is.
 */
function InlineChart({ personId, field, label, value, refreshKey }: {
  personId: number; field: string; label: string; value: ComponentProps<typeof ClinicalField>['value'];
  refreshKey?: string;
}) {
  const { series } = useMetricSeries(personId, field, true, refreshKey);
  if (!series?.days?.length) return null;
  // Every device that feeds the metric is a line in its own colour with its
  // name beside it, one device included; only several show their own values.
  const named = series.sources ?? [];
  const several = named.length > 1;
  return (
    <div className="relative mt-2 rounded-md border border-border bg-muted/20"
      role="group" aria-label={`${label} over time`}>
      {/* The numbers stand over the chart, not on it: the newest days are at its right. */}
      <div className="flex items-start justify-between gap-3 px-3 pt-2">
      <div className="min-w-0">
        <div className="text-2xl font-semibold leading-none text-foreground/80">{String(value)}</div>
        {named.length > 0 && (
          <ul className="mt-1 space-y-0.5 text-[11px]">
            {named.map((s, i) => (
              <li key={s.source} className="flex items-center gap-1">
                <span className="inline-block h-2 w-2 rounded-full"
                  style={{ background: sourceColor(s.source, i) }} aria-hidden="true" />
                <span className="text-muted-foreground">{s.label}</span>
                {/* One device's value is the number above it; only several are told apart. */}
                {several && <span className="font-medium">{formatValue(s.value)}</span>}
              </li>
            ))}
          </ul>
        )}
      </div>
      <LatestValue field={field} days={series.days} />
      </div>
      {named.length > 0
        ? <MultiChart series={series} sources={named} compact />
        : <Chart series={series} compact />}
    </div>
  );
}

/**
 * A metric small enough for the Key Health Metrics strip: its label, its
 * 30-day value and its chart without axes. *children* is given the label, for
 * the button that takes the thumbnail off.
 */
export function MetricThumbnail({ field, value, label: given, children }: {
  field: string; value: unknown; label?: string; children?: (label: string) => ReactNode;
}) {
  const { personId, refreshKey, onOpenOmopRows } = useContext(MetricContext);
  const { series } = useMetricSeries(personId, field, true, refreshKey);
  const [chartOpen, setChartOpen] = useState(false);
  // The tab's own label where the strip knows it, so a metric has one name.
  const label = given ?? series?.label ?? field.replace(/_/g, ' ');
  const hasValue = value !== undefined && value !== null && value !== '';
  // One formatting of the value, for the eye and for the button's spoken name.
  const shownValue = hasValue ? String(value) : 'No value';
  const named = series?.sources ?? [];
  const body = (
    <>
      <p className="truncate pr-4 text-[11px] text-muted-foreground" title={label}>{label}</p>
      <p className="flex items-center gap-1 text-lg font-semibold leading-tight text-foreground/80">
        {shownValue}
        <ProvisionalBadge name={field} fromDevice />
      </p>
      {series && series.days.length > 0 && (
        named.length > 0
          ? <MultiChart series={series} sources={named} compact bare />
          : <Chart series={series} compact bare />
      )}
    </>
  );
  return (
    <div role="group" aria-label={label}>
      {/* The thumbnail is small, so all of it opens the metric's chart, as the chart button does below. */}
      {personId != null ? (
        <button
          type="button"
          onClick={() => setChartOpen(true)}
          aria-label={`Chart ${label}, ${hasValue ? shownValue : 'no value'}, over time`}
          title="Chart this value over time"
          className="block w-full cursor-pointer rounded text-left hover:bg-muted/40 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1"
        >
          {body}
        </button>
      ) : body}
      {children?.(label)}
      {chartOpen && personId != null && (
        <ChartDialog
          open={chartOpen}
          onOpenChange={setChartOpen}
          label={label}
          personId={personId}
          field={field}
          refreshKey={refreshKey}
          onOpenOmopRows={onOpenOmopRows}
        />
      )}
    </div>
  );
}

function ChartDialog({
  open, onOpenChange, label, personId, field, refreshKey, onOpenOmopRows,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  label: string;
  personId: number | undefined;
  field: string;
  refreshKey?: string;
  onOpenOmopRows?: (focus: OmopFocus) => void;
}) {
  const { series, state } = useMetricSeries(personId, field, open, refreshKey);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-[44rem]">
        <DialogHeader>
          <DialogTitle>{label}</DialogTitle>
          <DialogDescription>
            {series?.aggregate ?? 'Daily values over time'}
          </DialogDescription>
        </DialogHeader>
        {state === 'loading' && !series && (
          <p role="status" className="text-sm text-muted-foreground">Loading the daily values…</p>
        )}
        {state === 'error' && (
          <p role="alert" className="text-sm text-red-700">The daily values could not be loaded.</p>
        )}
        {series && series.days.length === 0 && (
          <p className="text-sm text-muted-foreground">No readings are stored for this metric yet.</p>
        )}
        {series && series.days.length > 0 && series.sources?.length === 1 && (
          <p className="flex items-center gap-1.5 text-sm" aria-label={`${label} by device`}>
            <span className="inline-block h-2.5 w-2.5 rounded-full"
              style={{ background: sourceColor(series.sources[0].source, 0) }} aria-hidden="true" />
            <span className="font-medium">{series.sources[0].label}</span>
            {derivedNote(series.sources[0]) && (
              <span className="text-xs text-muted-foreground">({derivedNote(series.sources[0])})</span>
            )}
          </p>
        )}
        {series && series.days.length > 0 && (series.sources && series.sources.length > 1
          ? <MultiChart series={series} sources={series.sources} />
          : <Chart series={series}
              lineColor={series.sources?.length === 1 ? sourceColor(series.sources[0].source, 0) : undefined} />)}
        {series?.superseded?.map((store) => (
          <p key={store.source} role="note" className="text-xs text-muted-foreground">
            {store.label}&rsquo;s figures are left out on {store.days} {store.days === 1 ? 'day' : 'days'} a
            connected device reported: {store.label} holds a copy of what other devices record.
          </p>
        ))}
        {series?.truncated && (
          <p role="note" className="text-xs text-muted-foreground">Only the 365 most recent days with readings are shown.</p>
        )}
        {series?.groups && series.groups.length > 0 && onOpenOmopRows && (
          <div>
            <h4 className="mb-1 text-xs font-semibold uppercase text-slate-500">OMOP rows behind it</h4>
            <ul className="divide-y divide-border rounded-md border border-border text-sm">
              {series.groups.map((group) => (
                <li key={`${group.table}-${group.concept_id}-${group.source_value}`}>
                  <button
                    type="button"
                    onClick={() => {
                      onOpenChange(false);
                      onOpenOmopRows(group);
                    }}
                    className="flex w-full items-center justify-between gap-3 px-3 py-2 text-left hover:bg-muted/40"
                  >
                    <span>
                      {groupName(group)}
                      <span className="ml-2 text-xs text-muted-foreground">{group.table}</span>
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {group.rows} {group.rows === 1 ? 'row' : 'rows'} counted
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** The buttons beside a 30-day value. The OMOP rows behind it are reached from the chart dialog. */
function MetricTools({ field, label, hasValue }: { field: string; label: string; hasValue: boolean }) {
  const { personId, refreshKey, onOpenOmopRows, canOpenMappings } = useContext(MetricContext);
  const metricKey = (metricKeys as Record<string, string>)[field];
  const [chartOpen, setChartOpen] = useState(false);
  if (!hasValue || personId == null) return null;

  return (
    <div className="flex shrink-0 items-center gap-1 pt-7">
      {canOpenMappings && metricKey && (
        <a
          href={wearableMetricMappingsUrl(metricKey)}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`Open the code mappings for ${label}`}
          title="Open the code mappings for this metric's source codes (opens in a new tab)"
          className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1"
        >
          <ListTree aria-hidden="true" size={16} />
        </a>
      )}
      <button
        type="button"
        onClick={() => setChartOpen(true)}
        aria-label={`Chart ${label} over time`}
        title="Chart this value over time"
        className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1"
      >
        <ChartLine aria-hidden="true" size={16} />
      </button>
      {chartOpen && (
        <ChartDialog
          open={chartOpen}
          onOpenChange={setChartOpen}
          label={label}
          personId={personId}
          field={field}
          refreshKey={refreshKey}
          onOpenOmopRows={onOpenOmopRows}
        />
      )}
    </div>
  );
}

type ClinicalFieldProps = ComponentProps<typeof ClinicalField>;

/** A 30-day field with its tools to the right; props are ClinicalField's. */
export function MetricField(props: ClinicalFieldProps) {
  const { value } = props;
  const hasValue = value !== undefined && value !== null && value !== '';
  const { personId, inlineCharts, refreshKey } = useContext(MetricContext);
  return (
    <div className="flex items-start gap-1">
      <div className="min-w-0 flex-1">
        <ClinicalField {...props} />
        {inlineCharts && hasValue && personId != null && (
          <InlineChart personId={personId} field={props.name} label={props.label} value={value} refreshKey={refreshKey} />
        )}
      </div>
      <MetricTools field={props.name} label={props.label} hasValue={hasValue} />
    </div>
  );
}
