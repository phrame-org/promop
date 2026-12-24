import { act, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import WorkoutInsights, { PENDING_RETRIES, PENDING_RETRY_MS } from './WorkoutInsights';
import WearableWorkouts from './WearableWorkouts';

const get = vi.fn();
vi.mock('@/api/clinicalTransport', () => ({
  clinicalClient: () => ({ get }),
  clinicalUrl: (path: string) => path,
}));

const insights = {
  summary: 'You recorded 9 sessions, about 150 minutes a week.',
  recent: 'Yesterday you ran 45 minutes, your longest this week.',
  tips: [
    { kind: 'ease_off', text: 'Take tomorrow as an easy day.' },
    { kind: 'do_more', text: 'Add two 15-minute strength sessions.' },
    { kind: 'keep_up', text: 'Keep the morning walks.' },
    { kind: 'insight', text: 'Most sessions are before noon.' },
    { kind: 'scold', text: 'Not a kind this page knows.' },
  ],
};

describe('the tips above the workout list', () => {
  beforeEach(() => { get.mockReset(); });
  afterEach(() => { vi.useRealTimers(); });

  it('shows the 30-day pattern, the last few days and each tip under its kind', async () => {
    get.mockResolvedValue({ data: { available: true, pending: false, insights } });
    render(<WorkoutInsights personId={7} />);
    expect(await screen.findByText(insights.summary)).toBeInTheDocument();
    expect(screen.getByText(insights.recent)).toBeInTheDocument();
    expect(screen.getByText('Last 30 days:')).toBeInTheDocument();
    expect(screen.getByText('Last few days:')).toBeInTheDocument();
    const items = screen.getAllByRole('listitem').map((li) => li.textContent);
    expect(items).toEqual([
      'Ease offTake tomorrow as an easy day.',
      'Do moreAdd two 15-minute strength sessions.',
      'Keep upKeep the morning walks.',
      'InsightMost sessions are before noon.',
    ]);
    expect(screen.getByText(/Written by AI/)).toBeInTheDocument();
    // Asked once, with the reader's own time zone so "today" is theirs.
    expect(get).toHaveBeenCalledTimes(1);
    const [url, config] = get.mock.calls[0];
    expect(url).toBe('/v1/patient-records/7/workout-insights/');
    expect(config.params.tz).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone);
  });

  it('shows nothing when there are none, the deployment writes none, or the read fails', async () => {
    // A panel is on screen first, so "nothing" is what the answer did, not the state before it.
    const shown = { data: { available: true, pending: false, insights } };
    const cases: (() => Promise<unknown>)[] = [
      () => Promise.resolve({ data: { available: true, pending: false, insights: null } }),
      () => Promise.resolve({ data: { available: false, pending: false, insights: null } }),
      () => Promise.resolve({ data: { workouts: [] } }),
      () => Promise.resolve({ data: { available: true, insights: { summary: '', recent: 'x', tips: [] } } }),
      () => Promise.reject({ response: { status: 500 } }),
    ];
    get.mockResolvedValue(shown);
    const view = render(<WorkoutInsights personId={7} refreshKey="0" />);
    for (const [index, answer] of cases.entries()) {
      get.mockResolvedValue(shown);
      view.rerender(<WorkoutInsights personId={7} refreshKey={`shown-${index}`} />);
      await screen.findByTestId('workout-insights');
      get.mockImplementation(answer);
      view.rerender(<WorkoutInsights personId={7} refreshKey={`case-${index}`} />);
      await waitFor(() => expect(screen.queryByTestId('workout-insights')).toBeNull());
    }
  });

  it('drops a tip of a kind it does not know, a prototype key included', async () => {
    get.mockResolvedValue({ data: { available: true, pending: false, insights: {
      ...insights, tips: [{ kind: 'constructor', text: 'No.' }, { kind: 'toString', text: 'No.' }, insights.tips[0]],
    } } });
    render(<WorkoutInsights personId={7} />);
    await screen.findByText(insights.summary);
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(['Ease offTake tomorrow as an easy day.']);
  });

  it('asks again for tips that were still being written, a few times and no more', async () => {
    vi.useFakeTimers();
    get.mockResolvedValueOnce({ data: { available: true, pending: true, insights: null } })
      .mockResolvedValueOnce({ data: { available: true, pending: false, insights } });
    const view = render(<WorkoutInsights personId={7} refreshKey="a" />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(get).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('workout-insights')).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(PENDING_RETRY_MS); });
    expect(get).toHaveBeenCalledTimes(2);
    expect(screen.getByText(insights.summary)).toBeInTheDocument();

    // Still pending every time after a sync: it stops asking, and the tips on the page stay.
    get.mockReset();
    get.mockResolvedValue({ data: { available: true, pending: true, insights: null } });
    view.rerender(<WorkoutInsights personId={7} refreshKey="b" />);
    await act(async () => { await vi.advanceTimersByTimeAsync(PENDING_RETRY_MS * (PENDING_RETRIES + 3)); });
    expect(get).toHaveBeenCalledTimes(1 + PENDING_RETRIES);
    expect(screen.getByText(insights.summary)).toBeInTheDocument();
  });

  it('ignores an answer to an earlier read, and stops asking once the page has moved on', async () => {
    vi.useFakeTimers();
    let answerOld: (value: unknown) => void = () => {};
    get.mockReturnValueOnce(new Promise((resolve) => { answerOld = resolve; }))
      .mockResolvedValueOnce({ data: { available: true, pending: false, insights } });
    const view = render(<WorkoutInsights personId={7} refreshKey="a" />);
    view.rerender(<WorkoutInsights personId={7} refreshKey="b" />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(screen.getByText(insights.summary)).toBeInTheDocument();
    await act(async () => {
      answerOld({ data: { available: true, pending: false, insights: null } });
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByText(insights.summary)).toBeInTheDocument();   // the late "a" answer changed nothing

    get.mockReset();
    get.mockResolvedValue({ data: { available: true, pending: true, insights: null } });
    view.rerender(<WorkoutInsights personId={7} refreshKey="c" />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    view.unmount();
    await act(async () => { await vi.advanceTimersByTimeAsync(PENDING_RETRY_MS * 2); });
    expect(get).toHaveBeenCalledTimes(1);                              // no retry after unmount
  });

  it('does not show one person\'s tips on another\'s page, and reads again after a sync', async () => {
    get.mockResolvedValue({ data: { available: true, pending: false, insights } });
    const view = render(<WorkoutInsights personId={7} refreshKey="a" />);
    await screen.findByText(insights.summary);
    get.mockResolvedValue({ data: { available: true, pending: false, insights: null } });
    view.rerender(<WorkoutInsights personId={8} refreshKey="a" />);
    expect(screen.queryByTestId('workout-insights')).toBeNull();
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    view.rerender(<WorkoutInsights personId={8} refreshKey="b" />);
    await waitFor(() => expect(get).toHaveBeenCalledTimes(3));
  });

  it('sits above the list on the Workouts tab, and is not asked for when there are no workouts', async () => {
    const workout = {
      id: 1, source: 'Garmin', source_label: 'Garmin', activity_type: 'running', activity_label: 'Running',
      title: 'Morning run', start: '2026-12-18T07:00:00Z', end: '2026-12-18T07:45:00Z', duration_minutes: 45,
      distance_km: 7.5, active_energy_kcal: 480, avg_heart_rate: 150, max_heart_rate: 172,
    };
    get.mockImplementation((url: string) => Promise.resolve(url.endsWith('/workout-insights/')
      ? { data: { available: true, pending: false, insights } }
      : { data: { workouts: [workout] } }));
    const view = render(<WearableWorkouts personId={7} />);
    await screen.findByText(insights.summary);
    const text = screen.getByTestId('wearable-workouts').textContent ?? '';
    // Above the heading and its Device filter, which govern only the list.
    expect(text.indexOf(insights.summary)).toBeLessThan(text.indexOf('Workouts (last 90 days)'));
    expect(text.indexOf('Workouts (last 90 days)')).toBeLessThan(text.indexOf('Morning run'));
    view.unmount();

    get.mockReset();
    get.mockResolvedValue({ data: { workouts: [] } });
    render(<WearableWorkouts personId={7} />);
    await screen.findByText(/No workouts recorded/);
    await act(async () => { await Promise.resolve(); });
    expect(get.mock.calls.map(([url]) => url)).toEqual(['/v1/patient-records/7/workouts/']);
  });
});
