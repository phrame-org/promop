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

  it('names every device that recorded a workout and finds it under each one', async () => {
    get.mockResolvedValue({ data: { workouts: [
      w(1, 'Garmin', 'Garmin', '2026-12-18T07:00:00Z', {
        title: 'Morning run',
        sources: [{ source: 'Garmin', source_label: 'Garmin' }, { source: 'Apple', source_label: 'Apple Health' }],
      }),
    ] } });
    render(<WearableWorkouts personId={7} />);
    expect(await screen.findByText('Garmin + Apple Health')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Device'), { target: { value: 'Apple' } });
    expect(screen.getByText('Morning run')).toBeInTheDocument();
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

  it('sorts newest first whatever order the server sends, so a day is one group', async () => {
    get.mockResolvedValue({ data: { workouts: [
      w(1, 'Garmin', 'Garmin', '2026-12-18T07:00:00Z', { title: 'Early' }),
      w(2, 'Garmin', 'Garmin', '2026-12-17T07:00:00Z', { title: 'Day before' }),
      w(3, 'Garmin', 'Garmin', '2026-12-18T17:00:00Z', { title: 'Late' }),
    ] } });
    render(<WearableWorkouts personId={7} />);
    await screen.findByText('Late');
    expect(screen.getAllByRole('heading', { level: 4 })).toHaveLength(2);
    const text = screen.getByTestId('wearable-workouts').textContent ?? '';
    expect(text.indexOf('Late')).toBeLessThan(text.indexOf('Early'));
    expect(text.indexOf('Early')).toBeLessThan(text.indexOf('Day before'));
  });

  it('drops a device filter the refreshed list no longer has, rather than showing nothing', async () => {
    get.mockResolvedValue({ data: { workouts: [
      w(1, 'Garmin', 'Garmin', '2026-12-18T07:00:00Z', { title: 'Morning run' }),
      w(2, 'Oura', 'Oura', '2026-12-18T17:00:00Z', { activity_label: 'Cycling' }),
    ] } });
    const { rerender } = render(<WearableWorkouts personId={7} refreshKey="a" />);
    await screen.findByText('Morning run');
    fireEvent.change(screen.getByLabelText('Device'), { target: { value: 'Oura' } });
    get.mockResolvedValue({ data: { workouts: [w(3, 'Garmin', 'Garmin', '2026-12-19T07:00:00Z', { title: 'Next run' })] } });
    rerender(<WearableWorkouts personId={7} refreshKey="b" />);
    expect(await screen.findByText('Next run')).toBeInTheDocument();
    expect(screen.queryByText(/No workouts recorded/)).toBeNull();
  });

  it('keeps the list it has when a refresh fails, and says so above it', async () => {
    get.mockResolvedValue({ data: { workouts: [w(1, 'Garmin', 'Garmin', '2026-12-18T07:00:00Z', { title: 'Morning run' })] } });
    const { rerender } = render(<WearableWorkouts personId={7} refreshKey="a" />);
    await screen.findByText('Morning run');
    get.mockRejectedValue({ response: { status: 500 } });
    rerender(<WearableWorkouts personId={7} refreshKey="b" />);
    expect(await screen.findByText(/Could not load workouts/)).toBeInTheDocument();
    expect(screen.getByText('Morning run')).toBeInTheDocument();
  });

  it('shows nothing of the last patient while another one loads', async () => {
    get.mockResolvedValueOnce({ data: { workouts: [w(1, 'Garmin', 'Garmin', '2026-12-18T07:00:00Z', { title: 'First patient run' })] } });
    const { rerender } = render(<WearableWorkouts key={7} personId={7} />);
    await screen.findByText('First patient run');
    get.mockReturnValueOnce(new Promise(() => {}));
    rerender(<WearableWorkouts key={8} personId={8} />);
    expect(screen.queryByText('First patient run')).toBeNull();
    expect(screen.getByText(/Loading workouts/)).toBeInTheDocument();
  });

  it('forgets a device that left, so it does not filter again when it returns', async () => {
    const two = { data: { workouts: [
      w(1, 'Garmin', 'Garmin', '2026-12-18T07:00:00Z', { title: 'Morning run' }),
      w(2, 'Oura', 'Oura', '2026-12-18T17:00:00Z', { activity_label: 'Cycling' }),
    ] } };
    get.mockResolvedValue(two);
    const { rerender } = render(<WearableWorkouts personId={7} refreshKey="a" />);
    await screen.findByText('Morning run');
    fireEvent.change(screen.getByLabelText('Device'), { target: { value: 'Oura' } });
    get.mockResolvedValue({ data: { workouts: [w(3, 'Garmin', 'Garmin', '2026-12-19T07:00:00Z', { title: 'Next run' })] } });
    rerender(<WearableWorkouts personId={7} refreshKey="b" />);
    await screen.findByText('Next run');
    get.mockResolvedValue(two);
    rerender(<WearableWorkouts personId={7} refreshKey="c" />);
    expect(await screen.findByText('Morning run')).toBeInTheDocument();
    expect(screen.getByText('Cycling')).toBeInTheDocument();
  });

  it('survives a start that is not a date, and one workout sent twice', async () => {
    get.mockResolvedValue({ data: { workouts: [
      w(1, 'Garmin', 'Garmin', 'not a date', { title: 'Odd one' }),
      w(2, 'Garmin', 'Garmin', '2026-12-18T07:00:00Z', { title: 'Twice' }),
      w(2, 'Garmin', 'Garmin', '2026-12-18T07:00:00Z', { title: 'Twice' }),
    ] } });
    render(<WearableWorkouts personId={7} />);
    expect(await screen.findByText('Odd one')).toBeInTheDocument();
    expect(screen.getAllByText('Twice')).toHaveLength(1);
  });
});
