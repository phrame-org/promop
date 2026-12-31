import { useCallback, useContext, useMemo, useState, type DragEvent, type ReactNode } from 'react';
import { X } from 'lucide-react';
import { KeyMetricsContext, MAX_KEY_METRICS, METRIC_LABEL_MIME, METRIC_MIME } from './keyMetrics';
import { MetricThumbnail } from './WearableMetricTools';
import metricKeys from './wearableMetricKeys.json';

const STORAGE_KEY = 'promop-wearable-key-metrics';
const KNOWN = new Set(Object.keys(metricKeys));

interface Pin { name: string; label?: string }

/** Saved as `{name, label}`; a bare name, which an earlier build wrote, is read too. */
function readPinned(): Pin[] {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]');
    if (!Array.isArray(saved)) return [];
    const pins: Pin[] = [];
    for (const entry of saved) {
      const name = typeof entry === 'string' ? entry : entry?.name;
      if (typeof name !== 'string' || !KNOWN.has(name) || pins.some((pin) => pin.name === name)) continue;
      pins.push({ name, label: typeof entry?.label === 'string' ? entry.label : undefined });
    }
    return pins.slice(0, MAX_KEY_METRICS);
  } catch {
    return [];
  }
}

/** Holds which metrics the reader keeps at the top of the tab, in this browser. */
export function KeyMetricsProvider({ children }: { children: ReactNode }) {
  const [pins, setPins] = useState<Pin[]>(readPinned);
  const [said, setSaid] = useState('');

  const toggle = useCallback((name: string, label?: string) => {
    if (!KNOWN.has(name)) return false;
    const shown = label ?? name;
    const has = pins.some((pin) => pin.name === name);
    if (!has && pins.length >= MAX_KEY_METRICS) {
      setSaid(`Key Health Metrics holds ${MAX_KEY_METRICS}. Remove one to add ${shown}.`);
      return false;
    }
    const next = has ? pins.filter((pin) => pin.name !== name) : [...pins, { name, label }];
    setPins(next);
    setSaid(has ? `${shown} removed from Key Health Metrics` : `${shown} added to Key Health Metrics`);
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    } catch {
      // Storage that is full or switched off costs the choice, not the page.
    }
    return true;
  }, [pins]);

  const value = useMemo(() => ({
    pinned: pins.map((pin) => pin.name),
    labels: Object.fromEntries(pins.flatMap((pin) => (pin.label ? [[pin.name, pin.label]] : []))),
    toggle,
  }), [pins, toggle]);
  return (
    <KeyMetricsContext.Provider value={value}>
      {children}
      <span role="status" className="sr-only">{said}</span>
    </KeyMetricsContext.Provider>
  );
}

/**
 * The strip at the top of the Wearables tab: up to five metrics the reader
 * chose, as thumbnails. A chart's handle is dragged here to add it (or Enter
 * is pressed on the handle); each thumbnail has a button that takes it off.
 */
export default function KeyMetricsStrip({ values }: { values?: Record<string, unknown> | null }) {
  const keyMetrics = useContext(KeyMetricsContext);
  const [over, setOver] = useState(false);
  if (!keyMetrics) return null;
  const { pinned, labels, toggle } = keyMetrics;
  const full = pinned.length >= MAX_KEY_METRICS;

  const carriesMetric = (event: DragEvent) => Array.from(event.dataTransfer.types).includes(METRIC_MIME);
  const onDrop = (event: DragEvent) => {
    if (!carriesMetric(event)) return;
    event.preventDefault();
    setOver(false);
    const name = event.dataTransfer.getData(METRIC_MIME);
    if (name && !pinned.includes(name)) toggle(name, event.dataTransfer.getData(METRIC_LABEL_MIME) || undefined);
  };

  return (
    <section
      aria-label="Key Health Metrics"
      data-key-metrics
      onDragOver={(event) => {
        if (!carriesMetric(event)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = full ? 'none' : 'copy';
        if (!over) setOver(true);
      }}
      // Crossing onto a thumbnail inside the strip is not leaving it.
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOver(false);
      }}
      onDrop={onDrop}
      className={[
        'mb-6 rounded-lg border p-3',
        over && !full ? 'border-teal-600 bg-teal-50' : 'border-portal-border bg-muted/20',
      ].join(' ')}
    >
      <div className="mb-2 flex flex-wrap items-baseline gap-x-3">
        <h3 className="text-base font-semibold text-portal-text-primary">Key Health Metrics</h3>
        <p className="text-xs text-portal-text-secondary">
          {full
            ? `Holds ${MAX_KEY_METRICS}. Remove one to add another.`
            : `Drag a chart here by its handle, up to ${MAX_KEY_METRICS}.`}
        </p>
      </div>
      <ul className="grid grid-cols-2 gap-2 sm:grid-cols-5">
        {pinned.map((name) => (
          <li key={name} data-key-metric={name} className="relative min-w-0 rounded-md border border-border bg-background p-2">
            <MetricThumbnail field={name} value={values?.[name]} label={labels[name]}>
              {(label) => (
                <button
                  type="button"
                  aria-label={`Remove ${label} from Key Health Metrics`}
                  onClick={() => toggle(name, label)}
                  className="absolute right-1 top-1 rounded p-0.5 text-muted-foreground hover:bg-muted focus-visible:outline focus-visible:outline-2"
                >
                  <X aria-hidden="true" size={12} />
                </button>
              )}
            </MetricThumbnail>
          </li>
        ))}
        {Array.from({ length: MAX_KEY_METRICS - pinned.length }, (_, index) => (
          <li key={`empty-${index}`} aria-hidden="true"
            className="h-24 rounded-md border border-dashed border-border" />
        ))}
      </ul>
    </section>
  );
}
