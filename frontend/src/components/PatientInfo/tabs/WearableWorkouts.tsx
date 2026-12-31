import { useEffect, useMemo, useState } from 'react';
import { clinicalClient, clinicalUrl } from '@/api/clinicalTransport';
import { sourceColor } from './wearableDevices';
import WorkoutInsights from './WorkoutInsights';

export interface Workout {
  id: string | number;
  source: string;
  source_label: string;
  /** Every device that recorded it, the longest recording first. Older servers send none. */
  sources?: { source: string; source_label: string }[];
  activity_type: string;
  activity_label: string;
  title: string | null;
  start: string;
  end: string;
  duration_minutes: number;
  distance_km: number | null;
  active_energy_kcal: number | null;
  avg_heart_rate: number | null;
  max_heart_rate: number | null;
}

/** Every device that recorded a workout. */
function devicesOf(w: Workout): { source: string; source_label: string }[] {
  return w.sources && w.sources.length > 0 ? w.sources : [{ source: w.source, source_label: w.source_label }];
}

/** "Whoop", "whoop" and "WHOOP" are one device for colouring. */
function colorFor(source: string, index: number) {
  const key = source.charAt(0).toUpperCase() + source.slice(1).toLowerCase();
  return sourceColor(key, index);
}

function duration(minutes: number): string {
  const m = Math.round(minutes);
  return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')} min` : `${m} min`;
}

/** A start the server gave that is not a date counts as 0, so it sorts last and never throws. */
function when(iso: string): number {
  const t = Date.parse(iso);
  return Number.isNaN(t) ? 0 : t;
}

function dayLabel(iso: string): string {
  return new Date(when(iso)).toLocaleDateString(undefined, { weekday: 'long', month: 'short', day: 'numeric' });
}

function dayKey(iso: string): string {
  const d = new Date(when(iso));
  return `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`;
}

/**
 * The Workouts section: each recorded activity, newest first, grouped by day. Render it with
 * ``key={personId}`` so another patient starts from nothing, never the last one's list.
 */
export default function WearableWorkouts({ personId, refreshKey, consentKey, insightsOff }: {
  personId?: number; refreshKey?: string; consentKey?: string; insightsOff?: boolean;
}) {
  const [workouts, setWorkouts] = useState<Workout[] | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [failed, setFailed] = useState(false);
  const [device, setDevice] = useState('all');

  useEffect(() => {
    if (personId == null) return undefined;
    let current = true;
    (async () => {
      try {
        const res = await clinicalClient().get(clinicalUrl(`/v1/patient-records/${personId}/workouts/`));
        if (!current) return;
        setWorkouts(Array.isArray(res.data?.workouts) ? res.data.workouts : []);
        setUnavailable(false); setFailed(false);
      } catch (error) {
        if (!current) return;
        // A server without the route (404) has no activities to show; any other failure is a
        // failure. A failed refresh keeps the list already on screen and says so above it.
        const status = (error as { response?: { status?: number } })?.response?.status;
        if (status === 404) { setUnavailable(true); setWorkouts([]); } else { setFailed(true); setWorkouts((held) => held ?? []); }
      }
    })();
    return () => { current = false; };
  }, [personId, refreshKey]);

  const devices = useMemo(() => {
    const seen = new Map<string, string>();
    (workouts ?? []).forEach((w) => devicesOf(w).forEach((d) => { if (!seen.has(d.source)) seen.set(d.source, d.source_label); }));
    return [...seen.entries()];
  }, [workouts]);
  // A device the refreshed list no longer has is forgotten, so it does not filter again if it returns.
  if (device !== 'all' && workouts !== null && !devices.some(([key]) => key === device)) setDevice('all');
  const chosen = device;
  const days = useMemo(() => {
    const groups: { key: string; label: string; items: Workout[] }[] = [];
    // Newest first whatever order the server answered in, so a day is never split in two.
    const seenIds = new Set<string>();
    const ordered = [...(workouts ?? [])]
      .filter((w) => { const id = `${w.source}-${w.id}`; if (seenIds.has(id)) return false; seenIds.add(id); return true; })
      .sort((a, b) => when(b.start) - when(a.start));
    ordered.filter((w) => chosen === 'all' || devicesOf(w).some((d) => d.source === chosen)).forEach((w) => {
      const key = dayKey(w.start);
      const last = groups[groups.length - 1];
      if (last && last.key === key) last.items.push(w);
      else groups.push({ key, label: dayLabel(w.start), items: [w] });
    });
    return groups;
  }, [workouts, chosen]);

  if (workouts === null) return <p className="text-sm text-gray-500">Loading workouts…</p>;

  return (
    <div data-testid="wearable-workouts">
      {/* Above the heading: the tips are about every device, whatever the Device filter below shows. */}
      {workouts.length > 0 && <WorkoutInsights personId={personId} refreshKey={refreshKey} consentKey={consentKey} off={insightsOff} />}
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-lg font-semibold text-portal-text-primary">Workouts (last 90 days)</h3>
        {devices.length > 1 && (
          <label className="flex items-center gap-2 text-sm text-gray-600">
            Device
            <select
              value={chosen}
              onChange={(e) => setDevice(e.target.value)}
              className="rounded-md border border-gray-300 px-2 py-1 text-sm"
            >
              <option value="all">All devices</option>
              {devices.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select>
          </label>
        )}
      </div>
      {failed && <p className="mb-3 text-sm text-red-600">Could not load workouts. Try again later.</p>}
      {!failed && days.length === 0 && (
        <p className="text-sm italic text-gray-500">
          {unavailable
            ? 'This server does not list workouts yet.'
            : 'No workouts recorded in the last 90 days. Workouts your devices record appear here after a sync.'}
        </p>
      )}
      {days.map((day) => (
        <section key={day.key} className="mb-5" aria-label={day.label}>
          <h4 className="mb-1 text-sm font-semibold text-portal-text-secondary">{day.label}</h4>
          <ul className="divide-y divide-gray-200 rounded-md border border-gray-200">
            {day.items.map((w) => {
              const index = devices.findIndex(([key]) => key === w.source);
              const stats = [
                duration(w.duration_minutes),
                w.distance_km != null ? `${w.distance_km.toFixed(2)} km` : null,
                w.active_energy_kcal != null ? `${Math.round(w.active_energy_kcal)} kcal` : null,
                w.avg_heart_rate != null ? `avg ${Math.round(w.avg_heart_rate)} bpm` : null,
                w.max_heart_rate != null ? `max ${Math.round(w.max_heart_rate)} bpm` : null,
              ].filter(Boolean);
              return (
                <li key={`${w.source}-${w.id}`} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-3 py-2 text-sm">
                  <span className="flex min-w-[8rem] items-center gap-2 text-gray-600">
                    <span className="inline-block h-2.5 w-2.5 rounded-full" aria-hidden="true"
                      style={{ background: colorFor(w.source, Math.max(index, 0)) }} />
                    {devicesOf(w).map((d) => d.source_label).join(' + ')}
                  </span>
                  <span className="min-w-[10rem] font-medium text-portal-text-primary">
                    {w.title || w.activity_label}
                    {w.title && w.title !== w.activity_label && (
                      <span className="ml-1 font-normal text-gray-500">({w.activity_label})</span>
                    )}
                  </span>
                  <span className="text-gray-600">
                    {new Date(when(w.start)).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })}
                  </span>
                  <span className="text-gray-700">{stats.join(' · ')}</span>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </div>
  );
}
