import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import WearableWorkouts from './WearableWorkouts';

const get = vi.fn();
vi.mock('@/api/clinicalTransport', () => ({
  clinicalClient: () => ({ get }),
  clinicalUrl: (path: string) => path,
}));

const w = (id: number, source: string, label: string, start: string, extra = {}) => ({
  id, source, source_label: label, activity_type: 'running', activity_label: 'Running', title: null,
  start, end: start, duration_minutes: 45, distance_km: 7.5, active_energy_kcal: 480,
  avg_heart_rate: 150, max_heart_rate: 172, ...extra,
});

describe('the Workouts section', () => {
  beforeEach(() => { get.mockReset(); });

  it('lists each activity with its device and figures, and filters by device', async () => {
    get.mockResolvedValue({ data: { workouts: [
      w(1, 'Garmin', 'Garmin', '2026-12-18T07:00:00Z', { title: 'Morning run' }),
      w(2, 'Oura', 'Oura', '2026-12-18T17:00:00Z', { activity_label: 'Cycling', distance_km: null }),
    ] } });
    render(<WearableWorkouts personId={7} />);
    expect(await screen.findByText('Morning run')).toBeInTheDocument();
    expect(screen.getByText('Cycling')).toBeInTheDocument();
    expect(screen.getAllByText(/45 min/).length).toBe(2);
    expect(get).toHaveBeenCalledWith('/v1/patient-records/7/workouts/');
    fireEvent.change(screen.getByLabelText('Device'), { target: { value: 'Oura' } });
    expect(screen.queryByText('Morning run')).toBeNull();
    expect(screen.getByText('Cycling')).toBeInTheDocument();
  });

  it('says so when there are none, and when the server has no route', async () => {
    get.mockResolvedValue({ data: { workouts: [] } });
    const first = render(<WearableWorkouts personId={7} />);
    expect(await screen.findByText(/No workouts recorded/)).toBeInTheDocument();
    first.unmount();
    get.mockRejectedValue({ response: { status: 404 } });
    render(<WearableWorkouts personId={7} />);
    await waitFor(() => expect(screen.getByText(/does not list workouts yet/)).toBeInTheDocument());
  });
});
