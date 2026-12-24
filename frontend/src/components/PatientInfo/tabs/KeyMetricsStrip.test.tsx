import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import KeyMetricsStrip, { KeyMetricsProvider } from './KeyMetricsStrip';
import SortableMetricGrid from './SortableMetricGrid';
import { METRIC_MIME } from './keyMetrics';

vi.mock('./WearableMetricTools', () => ({
  MetricThumbnail: ({ field, value, children }: { field: string; value: unknown; children: (label: string) => unknown }) => (
    <div>{field}: {String(value)}{children(field) as never}</div>
  ),
}));

const Field = ({ name }: { name: string; label: string }) => <div>{name}</div>;
const FIELDS = [
  'median_daily_steps_30d', 'resting_heart_rate_avg_30d', 'sleep_duration_hours_avg_30d',
  'body_mass_avg_30d', 'vo2_max_avg_30d', 'hrv_rmssd_avg_30d',
];

const renderTab = () => render(
  <KeyMetricsProvider>
    <KeyMetricsStrip values={{ median_daily_steps_30d: 5400 }} />
    <SortableMetricGrid section="all">
      {FIELDS.map((name) => <Field key={name} name={name} label={name} />)}
    </SortableMetricGrid>
  </KeyMetricsProvider>,
);

const pinned = () => Array.from(document.querySelectorAll('[data-key-metric]'))
  .map((node) => node.getAttribute('data-key-metric'));
const strip = () => document.querySelector('[data-key-metrics]') as HTMLElement;
const carrying = (name: string) => ({
  dataTransfer: { types: [METRIC_MIME, 'text/plain'], getData: (type: string) => (type === METRIC_MIME ? name : ''), setData: () => {}, dropEffect: '' },
});
const handle = (name: string) => screen.getByRole('button', { name: `Move ${name}` });

describe('the Key Health Metrics strip', () => {
  beforeEach(() => { localStorage.clear(); });

  it('takes a chart dropped on it, shows its value, and keeps it in this browser', () => {
    const first = renderTab();
    expect(pinned()).toEqual([]);
    fireEvent.dragOver(strip(), carrying('median_daily_steps_30d'));
    fireEvent.drop(strip(), carrying('median_daily_steps_30d'));
    expect(pinned()).toEqual(['median_daily_steps_30d']);
    expect(screen.getByText(/median_daily_steps_30d: 5400/)).toBeInTheDocument();
    // The same chart dropped again is still one thumbnail.
    fireEvent.drop(strip(), carrying('median_daily_steps_30d'));
    expect(pinned()).toEqual(['median_daily_steps_30d']);
    first.unmount();
    renderTab();
    expect(pinned()).toEqual(['median_daily_steps_30d']);
  });

  it('holds five and refuses a sixth, saying so', () => {
    renderTab();
    FIELDS.forEach((name) => fireEvent.drop(strip(), carrying(name)));
    expect(pinned()).toEqual(FIELDS.slice(0, 5));
    expect(screen.getByText(/Holds 5/)).toBeInTheDocument();
    expect(screen.getAllByRole('status').some((node) => /holds 5/.test(node.textContent ?? ''))).toBe(true);
  });

  it('ignores a drag that is not a chart, and a name that is no metric', () => {
    renderTab();
    fireEvent.drop(strip(), { dataTransfer: { types: ['text/plain'], getData: () => 'median_daily_steps_30d' } });
    fireEvent.drop(strip(), carrying('family_name'));
    expect(pinned()).toEqual([]);
  });

  it('adds and removes with Enter on a chart handle, and removes with the thumbnail button', () => {
    renderTab();
    fireEvent.keyDown(handle('body_mass_avg_30d'), { key: 'Enter' });
    expect(pinned()).toEqual(['body_mass_avg_30d']);
    fireEvent.keyDown(handle('body_mass_avg_30d'), { key: 'Enter' });
    expect(pinned()).toEqual([]);
    fireEvent.keyDown(handle('vo2_max_avg_30d'), { key: 'Enter' });
    fireEvent.click(screen.getByRole('button', { name: 'Remove vo2_max_avg_30d from Key Health Metrics' }));
    expect(pinned()).toEqual([]);
  });

  it('drops a saved name that is not a metric, and anything past five', () => {
    localStorage.setItem('promop-wearable-key-metrics', JSON.stringify(['nope', ...FIELDS, 7]));
    renderTab();
    expect(pinned()).toEqual(FIELDS.slice(0, 5));
  });
});
