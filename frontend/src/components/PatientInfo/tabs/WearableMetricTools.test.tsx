import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { cloneElement } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { MetricField, MetricThumbnail } from './WearableMetricTools';
import { WearableMetricProvider } from './wearableMetricContext';
import { resetClinicalTransport, setClinicalTransport } from '@/api/clinicalTransport';

const mockGet = vi.fn();
vi.mock('@/api/axios', () => ({ default: { get: (...args: unknown[]) => mockGet(...args) } }));

// recharts measures its container, which jsdom cannot: the chart's numbers are
// read from the table that stands beside it.
vi.mock('recharts', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('recharts');
  return {
    ...actual,
    // A size of its own, so that the chart draws what it is given.
    ResponsiveContainer: ({ children }: { children: React.ReactElement<{ width?: number; height?: number }> }) => (
      <div>{cloneElement(children, { width: 400, height: 200 })}</div>
    ),
    // The zero line of a metric that can fall below nought, as a mark a test can find.
    ReferenceLine: ({ y }: { y?: number }) => <g data-testid={`reference-line-${y}`} />,
  };
});

const series = (overrides: Record<string, unknown> = {}) => ({
  field: 'median_daily_steps_30d',
  label: 'Median Daily Steps',
  statistic: 'sum',
  aggregate: "Median of the days' step totals",
  window: { start: '2026-10-22', end: '2026-11-20' },
  truncated: false,
  recency_cutoff: '2026-08-27',
  days: [
    { date: '2026-11-19', value: 4000, rows: 1, provisional_rows_excluded: 0, status: 'accepted', in_window: true, counted: true },
    { date: '2026-11-20', value: 5500, rows: 2, provisional_rows_excluded: 0, status: 'provisional', in_window: true, counted: false },
  ],
  groups: [{
    table: 'observations', concept_id: 3, concept_name: 'Steps', concept_code: '55423-8',
    vocabulary_id: 'LOINC', source_value: null, wearable: true, rows: 3,
  }],
  ...overrides,
});

function renderField(
  value: unknown, onOpenOmopRows?: (focus: unknown) => void, personId: number | undefined = 7,
  canOpenMappings = false, name = 'median_daily_steps_30d',
) {
  return render(
    <WearableMetricProvider value={{ personId, onOpenOmopRows, canOpenMappings }}>
      <MetricField
        label="Median Daily Steps"
        name={name}
        type="number"
        value={value}
        onChange={() => {}}
      />
    </WearableMetricProvider>,
  );
}

describe('30-day metric tools', () => {
  beforeEach(() => mockGet.mockReset());

  it('offers neither tool for a metric with no value', () => {
    renderField(undefined, vi.fn());
    expect(screen.queryByRole('button', { name: /chart/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /omop rows/i })).toBeNull();
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('links a value to its metric\'s code mappings only for a reader of the mapping pages', () => {
    const { unmount } = renderField(5500, vi.fn(), 7, false);
    expect(screen.queryByRole('link', { name: /code mappings/i })).toBeNull();
    unmount();

    renderField(5500, vi.fn(), 7, true);
    const link = screen.getByRole('link', { name: 'Open the code mappings for Median Daily Steps' });
    expect(link).toHaveAttribute('href', '/code-mappings?direction=forward&metric=steps');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'));
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('names the metric each field belongs to, and links no field it does not know', () => {
    const { unmount } = renderField(52, undefined, 7, true, 'hrv_rmssd_avg_30d');
    expect(screen.getByRole('link', { name: /code mappings/i }))
      .toHaveAttribute('href', '/code-mappings?direction=forward&metric=hrv_rmssd');
    unmount();
    renderField(1, undefined, 7, true, 'not_a_wearable_field');
    expect(screen.queryByRole('link', { name: /code mappings/i })).toBeNull();
  });

  it('reads nothing until a tool is used', () => {
    renderField(5500, vi.fn());
    expect(screen.getByRole('button', { name: 'Chart Median Daily Steps over time' })).toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('charts the daily values in a popup, each with its status', async () => {
    mockGet.mockResolvedValue({ data: series() });
    renderField(5500);
    await userEvent.click(screen.getByRole('button', { name: 'Chart Median Daily Steps over time' }));
    const dialog = await screen.findByRole('dialog');
    expect(mockGet).toHaveBeenCalledWith('/v1/patient-records/7/wearable-metric/', {
      params: { field: 'median_daily_steps_30d' },
    });
    expect(within(dialog).getByText("Median of the days' step totals")).toBeInTheDocument();
    const table = await within(dialog).findByRole('table');
    expect(within(table).getByText('5500')).toBeInTheDocument();
    expect(within(table).getByText('Provisional')).toBeInTheDocument();
    expect(within(table).getByText('Accepted')).toBeInTheDocument();
    // Whether the stored aggregate counts a day is said, not only drawn.
    expect(within(table).getByText('Counted')).toBeInTheDocument();
    expect(within(table).getByText('Not counted')).toBeInTheDocument();
    expect(within(dialog).getByText(/not counted in the aggregate/i)).toBeInTheDocument();
  });

  it('says so when no reading is stored', async () => {
    mockGet.mockResolvedValue({ data: series({ days: [], window: null, groups: [] }) });
    renderField(5500);
    await userEvent.click(screen.getByRole('button', { name: /chart/i }));
    expect(await screen.findByText(/no readings are stored/i)).toBeInTheDocument();
  });

  it('says so when the values cannot be loaded', async () => {
    // Only the series read fails: other readers of the mocked client (the field's own) must not.
    mockGet.mockImplementation((url: string) => (
      String(url).includes('wearable-metric') ? Promise.reject(new Error('boom')) : Promise.resolve({ data: {} })
    ));
    renderField(5500);
    await userEvent.click(screen.getByRole('button', { name: /chart/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not be loaded/i);
  });

  it('has no icon for the rows beside the value: they are reached from the chart', async () => {
    mockGet.mockResolvedValue({ data: series() });
    renderField(5500, vi.fn());
    expect(screen.queryByRole('button', { name: /omop rows/i })).toBeNull();
  });

  it('lists no rows in the chart where the OMOP tab is not offered', async () => {
    mockGet.mockResolvedValue({ data: series() });
    renderField(5500, undefined);
    await userEvent.click(screen.getByRole('button', { name: /chart/i }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByRole('table');
    expect(within(dialog).queryByText(/omop rows behind it/i)).toBeNull();
  });

  it('opens a group of rows from the chart', async () => {
    const groups = [
      { table: 'observations', concept_id: 3, concept_name: 'Steps', source_value: null, wearable: true, rows: 3 },
      { table: 'measurements', concept_id: 4, concept_name: 'Step count', source_value: null, wearable: false, rows: 1 },
    ];
    mockGet.mockResolvedValue({ data: series({ groups }) });
    const open = vi.fn();
    renderField(5500, open);
    await userEvent.click(screen.getByRole('button', { name: /chart/i }));
    const dialog = await screen.findByRole('dialog');
    expect(open).not.toHaveBeenCalled();
    await userEvent.click(await within(dialog).findByRole('button', { name: /Step count/ }));
    expect(open).toHaveBeenCalledWith(expect.objectContaining({ table: 'measurements', concept_id: 4 }));
  });

  it('lists no rows in the chart when none are found', async () => {
    mockGet.mockResolvedValue({ data: series({ groups: [] }) });
    renderField(5500, vi.fn());
    await userEvent.click(screen.getByRole('button', { name: /chart/i }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByRole('table');
    expect(within(dialog).queryByText(/omop rows behind it/i)).toBeNull();
  });
});

const twoDevices = () => series({
  sources: [
    {
      source: 'Garmin', label: 'Garmin', value: 8500,
      days: [{ date: '2026-11-20', value: 9000, rows: 1, provisional_rows_excluded: 0, status: 'accepted', in_window: true, counted: true }],
    },
    {
      source: 'Oura', label: 'Oura Ring', value: 7300,
      days: [{ date: '2026-11-20', value: 7600, rows: 1, provisional_rows_excluded: 0, status: 'provisional', in_window: true, counted: true }],
    },
  ],
});

function renderInline() {
  return render(
    <WearableMetricProvider value={{ personId: 7, inlineCharts: true }}>
      <MetricField label="Median Daily Steps" name="median_daily_steps_30d" type="number" value={8000} onChange={() => {}} />
    </WearableMetricProvider>,
  );
}

describe('a chart for every metric, with the value over it', () => {
  beforeEach(() => mockGet.mockReset());

  it('draws the chart in place, without a click, with the 30-day value over it', async () => {
    mockGet.mockResolvedValue({ data: series() });
    renderInline();
    const chart = await screen.findByRole('group', { name: 'Median Daily Steps over time' });
    expect(within(chart).getByText('8000')).toBeInTheDocument();
    expect(mockGet).toHaveBeenCalledWith(
      '/v1/patient-records/7/wearable-metric/', { params: { field: 'median_daily_steps_30d' } });
  });

  it('draws the line at nought for skin temperature against baseline even when every night is above it', async () => {
    const day = (date: string, value: number) => (
      { date, value, rows: 1, provisional_rows_excluded: 0, status: 'accepted', in_window: true, counted: true });
    mockGet.mockResolvedValue({ data: series({
      field: 'skin_temp_deviation_avg_30d', label: 'Skin Temp. vs Baseline (\u00b0C)', statistic: 'mean',
      days: [day('2026-11-19', 0.4), day('2026-11-20', 0.3)],
    }) });
    render(
      <WearableMetricProvider value={{ personId: 7, inlineCharts: true }}>
        <MetricField label="Skin Temp. vs Baseline" name="skin_temp_deviation_avg_30d" type="number" value={0.35} onChange={() => {}} />
      </WearableMetricProvider>,
    );
    await screen.findByRole('group', { name: 'Skin Temp. vs Baseline over time' });
    await waitFor(() => expect(screen.getByTestId('reference-line-0')).toBeInTheDocument());
  });

  it('draws a line at nought for a metric with days below it, and none for one that never is', async () => {
    const day = (date: string, value: number) => (
      { date, value, rows: 1, provisional_rows_excluded: 0, status: 'accepted', in_window: true, counted: true });
    mockGet.mockResolvedValue({ data: series({
      field: 'skin_temp_deviation_avg_30d', label: 'Skin Temp. vs Baseline (\u00b0C)', statistic: 'mean',
      days: [day('2026-11-19', -0.4), day('2026-11-20', 0.3)],
    }) });
    const { unmount } = render(
      <WearableMetricProvider value={{ personId: 7, inlineCharts: true }}>
        <MetricField label="Skin Temp. vs Baseline" name="skin_temp_deviation_avg_30d" type="number" value={-0.05} onChange={() => {}} />
      </WearableMetricProvider>,
    );
    const chart = await screen.findByRole('group', { name: 'Skin Temp. vs Baseline over time' });
    expect(within(chart).getByText('-0.05')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('reference-line-0')).toBeInTheDocument());
    unmount();

    mockGet.mockResolvedValue({ data: series() });
    renderInline();
    await screen.findByRole('group', { name: 'Median Daily Steps over time' });
    expect(screen.queryByTestId('reference-line-0')).not.toBeInTheDocument();
  });

  it('shows each device\'s own value over the chart when two or more feed the metric', async () => {
    mockGet.mockResolvedValue({ data: twoDevices() });
    renderInline();
    const chart = await screen.findByRole('group', { name: 'Median Daily Steps over time' });
    expect(within(chart).getByText('Garmin')).toBeInTheDocument();
    expect(within(chart).getByText('8,500')).toBeInTheDocument();
    expect(within(chart).getByText('Oura Ring')).toBeInTheDocument();
    expect(within(chart).getByText('7,300')).toBeInTheDocument();
  });

  it('does not clip the hover tooltip: a day with three devices is taller than the small chart', async () => {
    const third = {
      source: 'Whoop', label: 'WHOOP', value: 6900,
      days: [{ date: '2026-11-20', value: 7000, rows: 1, provisional_rows_excluded: 0, status: 'accepted', in_window: true, counted: true }],
    };
    mockGet.mockResolvedValue({ data: series({ sources: [...twoDevices().sources!, third] }) });
    renderInline();
    const chart = await screen.findByRole('group', { name: 'Median Daily Steps over time' });
    // The tooltip is drawn inside this box and runs past the 112 px chart.
    expect(chart.className).not.toMatch(/overflow-(hidden|clip)/);
    // All three devices feed the chart, so the tooltip has three lines to show.
    expect(within(chart).getAllByRole('listitem')).toHaveLength(3);
  });

  it('names the device over the chart when only one feeds the metric', async () => {
    mockGet.mockResolvedValue({ data: series({ sources: [twoDevices().sources![1]] }) });
    renderInline();
    const chart = await screen.findByRole('group', { name: 'Median Daily Steps over time' });
    expect(within(chart).getByText('Oura Ring')).toBeInTheDocument();
    // Its value is the number over the chart, not shown a second time.
    expect(within(chart).queryByText('7,300')).toBeNull();
  });

  it('gives a device the same colour alone or beside another: Garmin green, Oura purple', async () => {
    const dot = (chart: HTMLElement, name: string) =>
      (within(chart).getByText(name).closest('li')!.querySelector('span[aria-hidden]') as HTMLElement).style.background;
    mockGet.mockResolvedValue({ data: series({ sources: [twoDevices().sources![1]] }) });
    const alone = renderInline();
    expect(dot(await screen.findByRole('group', { name: 'Median Daily Steps over time' }), 'Oura Ring'))
      .toBe('rgb(124, 58, 237)');
    alone.unmount();
    mockGet.mockResolvedValue({ data: twoDevices() });
    renderInline();
    const both = await screen.findByRole('group', { name: 'Median Daily Steps over time' });
    expect(dot(both, 'Garmin')).toBe('rgb(15, 118, 110)');
    expect(dot(both, 'Oura Ring')).toBe('rgb(124, 58, 237)');
  });

  it('draws nothing for a metric with no value, and waits for no request', () => {
    render(
      <WearableMetricProvider value={{ personId: 7, inlineCharts: true }}>
        <MetricField label="Median Daily Steps" name="median_daily_steps_30d" type="number" value={undefined} onChange={() => {}} />
      </WearableMetricProvider>,
    );
    expect(screen.queryByRole('group')).toBeNull();
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('draws no chart in place where the context does not ask for it', () => {
    mockGet.mockResolvedValue({ data: series() });
    renderField(8000, vi.fn());
    expect(screen.queryByRole('group', { name: /over time/ })).toBeNull();
  });

  it('reads the chart again when the record\'s readings change', async () => {
    mockGet.mockResolvedValue({ data: series() });
    const { rerender } = render(
      <WearableMetricProvider value={{ personId: 7, inlineCharts: true, refreshKey: '2026-11-20T10:00:00Z' }}>
        <MetricField label="Median Daily Steps" name="median_daily_steps_30d" type="number" value={8000} onChange={() => {}} />
      </WearableMetricProvider>,
    );
    await screen.findByRole('group', { name: 'Median Daily Steps over time' });
    expect(mockGet).toHaveBeenCalledTimes(1);

    rerender(
      <WearableMetricProvider value={{ personId: 7, inlineCharts: true, refreshKey: '2026-11-21T10:00:00Z' }}>
        <MetricField label="Median Daily Steps" name="median_daily_steps_30d" type="number" value={8100} onChange={() => {}} />
      </WearableMetricProvider>,
    );
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2));
  });

  it('reads through the clinical transport, which a federation host replaces', async () => {
    const hostGet = vi.fn().mockResolvedValue({ data: series() });
    setClinicalTransport({ get: hostGet } as never, '/host/api');
    try {
      renderInline();
      await screen.findByRole('group', { name: 'Median Daily Steps over time' });
      expect(hostGet).toHaveBeenCalledWith(
        '/host/api/v1/patient-records/7/wearable-metric/', { params: { field: 'median_daily_steps_30d' } });
      expect(mockGet).not.toHaveBeenCalled();
    } finally {
      resetClinicalTransport();
    }
  });

  it('opens the chart dialog with one line per device and each device\'s value', async () => {
    mockGet.mockResolvedValue({ data: twoDevices() });
    renderField(8000, vi.fn());
    await userEvent.click(screen.getByRole('button', { name: 'Chart Median Daily Steps over time' }));
    const list = await screen.findByRole('list', { name: 'Median Daily Steps by device' });
    expect(list).toHaveTextContent('Garmin');
    expect(list).toHaveTextContent('8,500');
    expect(list).toHaveTextContent('Oura Ring');
    expect(await screen.findByRole('table', { name: /by day and device/ })).toBeInTheDocument();
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
  });

  it('says how many of a device\'s days were worked out from active + basal energy', async () => {
    const day = (date: string, value: number) => (
      { date, value, rows: 1, provisional_rows_excluded: 0, status: 'accepted', in_window: true, counted: true });
    mockGet.mockResolvedValue({
      data: series({
        sources: [
          // Every day is a sum: the server says so in the label, and nothing is added.
          { source: 'Garmin', label: 'Garmin (active + basal)', value: 2200, derived_days: 2,
            days: [day('2026-11-19', 2200), day('2026-11-20', 2200)] },
          // One reported total and one sum.
          { source: 'Oura', label: 'Oura Ring', value: 2400, derived_days: 1,
            days: [day('2026-11-19', 2300), day('2026-11-20', 2500)] },
          { source: 'Whoop', label: 'WHOOP', value: 2900, derived_days: 0, days: [day('2026-11-20', 2900)] },
        ],
      }),
    });
    renderField(8000, vi.fn());
    await userEvent.click(screen.getByRole('button', { name: 'Chart Median Daily Steps over time' }));
    const list = await screen.findByRole('list', { name: 'Median Daily Steps by device' });
    const [garmin, oura, whoop] = within(list).getAllByRole('listitem');
    expect(garmin).toHaveTextContent('Garmin (active + basal)');
    expect(garmin).not.toHaveTextContent(/days? from/);
    expect(oura).toHaveTextContent('(1 day from active + basal)');
    expect(whoop).not.toHaveTextContent(/from active/);
  });

  it('says how many of a health store\'s days were left out for a connected device\'s', async () => {
    mockGet.mockResolvedValue({
      data: { ...twoDevices(), superseded: [{ source: 'Apple', label: 'Apple Health', days: 20 }] },
    });
    renderField(8000, vi.fn());
    await userEvent.click(screen.getByRole('button', { name: 'Chart Median Daily Steps over time' }));
    const notes = await screen.findAllByRole('note');
    expect(notes.map((note) => note.textContent).join(' ')).toMatch(
      /Apple Health’s figures are left out on 20 days a connected device reported/);
  });

  it('says nothing of a health store when none of its days were left out', async () => {
    mockGet.mockResolvedValue({ data: { ...twoDevices(), superseded: [] } });
    renderField(8000, vi.fn());
    await userEvent.click(screen.getByRole('button', { name: 'Chart Median Daily Steps over time' }));
    await screen.findByRole('list', { name: 'Median Daily Steps by device' });
    expect(screen.queryByText(/left out/)).not.toBeInTheDocument();
  });
});

describe('a Key Health Metrics thumbnail', () => {
  beforeEach(() => { mockGet.mockReset(); });

  it('shares one request with the chart of the same field and shows no legend', async () => {
    mockGet.mockResolvedValue({ data: series({ label: 'Steps (server)' }) });
    render(
      <WearableMetricProvider value={{ personId: 7, inlineCharts: true }}>
        <MetricThumbnail field="median_daily_steps_30d" value={5400} label="Median Daily Steps" />
        <MetricField label="Median Daily Steps" name="median_daily_steps_30d" type="number"
          value={5400} onChange={() => {}} />
      </WearableMetricProvider>,
    );
    const tile = await screen.findByRole('group', { name: 'Median Daily Steps' });
    await waitFor(() => expect(screen.getByRole('group', { name: /over time/ })).toBeInTheDocument());
    expect(mockGet).toHaveBeenCalledTimes(1);
    expect(within(tile).getByText('5400')).toBeInTheDocument();
    expect(within(tile).queryByText(/Provisional \(no approved/)).toBeNull();
  });

  it('says so when the metric has no value, and names it by the series when the tab gave no label', async () => {
    mockGet.mockResolvedValue({ data: series() });
    render(
      <WearableMetricProvider value={{ personId: 7 }}>
        <MetricThumbnail field="median_daily_steps_30d" value={null} />
      </WearableMetricProvider>,
    );
    const tile = await screen.findByRole('group', { name: 'Median Daily Steps' });
    expect(within(tile).getByText('No value')).toBeInTheDocument();
  });

  it('opens the metric\'s chart when the thumbnail is clicked', async () => {
    mockGet.mockResolvedValue({ data: series() });
    render(
      <WearableMetricProvider value={{ personId: 7 }}>
        <MetricThumbnail field="median_daily_steps_30d" value={5400} label="Median Daily Steps" />
      </WearableMetricProvider>,
    );
    // The label carries the value, since the button's name replaces its content for a screen reader.
    await userEvent.click(screen.getByRole('button', { name: 'Chart Median Daily Steps, 5400, over time' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('Median Daily Steps');
  });

  it('names a thumbnail without a value as having none', () => {
    mockGet.mockResolvedValue({ data: series() });
    render(
      <WearableMetricProvider value={{ personId: 7 }}>
        <MetricThumbnail field="median_daily_steps_30d" value={null} label="Median Daily Steps" />
      </WearableMetricProvider>,
    );
    expect(screen.getByRole('button', { name: 'Chart Median Daily Steps, no value, over time' })).toBeInTheDocument();
  });

  it('reads the open chart again when the record\'s readings change', async () => {
    mockGet.mockResolvedValue({ data: series() });
    const view = (key: string) => (
      <WearableMetricProvider value={{ personId: 7, refreshKey: key }}>
        <MetricThumbnail field="median_daily_steps_30d" value={5400} label="Median Daily Steps" />
      </WearableMetricProvider>
    );
    const { rerender } = render(view('a'));
    await userEvent.click(screen.getByRole('button', { name: /Chart Median Daily Steps/ }));
    await screen.findByRole('dialog');
    const before = mockGet.mock.calls.length;
    rerender(view('b'));
    await waitFor(() => expect(mockGet.mock.calls.length).toBeGreaterThan(before));
  });

  it('keeps the remove button apart from the thumbnail\'s own button', async () => {
    mockGet.mockResolvedValue({ data: series() });
    const onRemove = vi.fn();
    render(
      <WearableMetricProvider value={{ personId: 7 }}>
        <MetricThumbnail field="median_daily_steps_30d" value={5400} label="Median Daily Steps">
          {(label) => <button type="button" onClick={onRemove}>Remove {label}</button>}
        </MetricThumbnail>
      </WearableMetricProvider>,
    );
    await userEvent.click(screen.getByRole('button', { name: 'Remove Median Daily Steps' }));
    expect(onRemove).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
