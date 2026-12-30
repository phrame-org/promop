import { describe, expect, it } from 'vitest';
import { latestDayLabel, latestOf } from './wearableLatest';

const TODAY = '2026-12-14';
const days = (...values: number[]) =>
  values.map((value, i) => ({ date: `2026-12-${10 + i}`, value, in_window: true }));
const of = (field: string, ...values: number[]) => latestOf(field, days(...values), TODAY);

describe('the latest value beside a 30-day value', () => {
  it('colours a change of more than 10% by whether it is good news', () => {
    expect(of('median_daily_steps_30d', 100, 100, 100, 150)).toMatchObject({ movement: 'up', trend: 'good' });
    expect(of('resting_heart_rate_avg_30d', 60, 60, 60, 70)).toMatchObject({ movement: 'up', trend: 'bad' });
    expect(of('median_daily_steps_30d', 100, 100, 100, 110)).toMatchObject({ movement: 'flat', trend: 'neutral' });
  });

  it('gives an arrow but no verdict where neither direction is better', () => {
    expect(of('body_mass_avg_30d', 70, 70, 70, 90)).toMatchObject({ movement: 'up', trend: 'neutral' });
    expect(of('skin_temp_deviation_avg_30d', 0, 0, 0, 0.1)?.movement).toBe('flat');
  });

  it('has no arrow with under three earlier days', () => {
    expect(of('median_daily_steps_30d', 100, 100, 150)?.movement).toBeNull();
  });

  it('leaves out today for a total, and uses it for sleep and a weigh-in', () => {
    expect(of('median_daily_steps_30d', 100, 100, 100, 150, 5)?.day.value).toBe(150);
    expect(of('deep_sleep_hours_avg_30d', 2, 2, 2, 2, 1)).toMatchObject({ day: { value: 1 }, trend: 'bad' });
    expect(of('body_mass_avg_30d', 70, 70, 70, 70, 90)?.day.value).toBe(90);
  });

  it('names the day', () => {
    expect(latestDayLabel(TODAY, TODAY)).toBe('Today');
    expect(latestDayLabel('2026-12-13', TODAY)).toBe('Yesterday');
  });
});
