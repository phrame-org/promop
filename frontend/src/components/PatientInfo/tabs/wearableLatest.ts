/**
 * The newest day's number beside each 30-day value, with which way it went from
 * the earlier days' average and whether that is good news. The same rules as the
 * phone apps' tiles (WearableApp).
 */

export interface LatestDay {
  date: string;
  value: number;
  in_window: boolean;
}

export type Movement = 'up' | 'down' | 'flat';
export type Trend = 'good' | 'bad' | 'neutral';

export interface Latest {
  day: LatestDay;
  /** Null when there is nothing to compare: under 3 earlier days, or a day still filling up. */
  movement: Movement | null;
  trend: Trend;
}

/**
 * The metrics where one direction is plainly better. The others (weight and body
 * composition, light sleep, time in bed, basal energy, daily heart rate, skin
 * temperature) stay neutral.
 */
const HIGHER_IS_BETTER: Record<string, boolean> = {
  median_daily_steps_30d: true, workout_minutes_per_day_30d: true,
  distance_km_per_day_30d: true, flights_climbed_per_day_30d: true,
  active_energy_per_day_30d: true, total_energy_per_day_30d: true,
  sedentary_hours_per_day_30d: false,
  sleep_duration_hours_avg_30d: true, deep_sleep_hours_avg_30d: true,
  rem_sleep_hours_avg_30d: true, sleep_efficiency_pct_avg_30d: true, awake_hours_avg_30d: false,
  resting_heart_rate_avg_30d: false, systolic_bp_avg_30d: false, diastolic_bp_avg_30d: false,
  hrv_rmssd_avg_30d: true, hrv_sdnn_avg_30d: true,
  oxygen_saturation_min_30d: true, oxygen_saturation_avg_30d: true,
  respiratory_rate_avg_30d: false, vo2_max_avg_30d: true,
  walking_speed_avg_30d: true, walking_step_length_avg_30d: true,
  walking_double_support_pct_avg_30d: false, walking_hr_avg_30d: false,
};

const WEIGH_IN = new Set([
  'body_mass_avg_30d', 'body_bmi_avg_30d', 'body_fat_pct_avg_30d',
  'body_water_pct_avg_30d', 'muscle_mass_kg_avg_30d', 'bone_mass_kg_avg_30d',
]);

/**
 * Today's figure is already final: a night's (sleep is dated by the day you
 * wake) or a weigh-in's. Every other day total is still filling up.
 */
const wholeToday = (field: string) =>
  field.includes('sleep') || field === 'awake_hours_avg_30d' || field === 'time_in_bed_hours_avg_30d' || WEIGH_IN.has(field);

/** The viewer's own calendar date, written as the server writes a day. */
export function localDay(now: Date = new Date()): string {
  const two = (n: number) => String(n).padStart(2, '0');
  return `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`;
}

export function latestOf(field: string, days: LatestDay[], today: string = localDay()): Latest | null {
  const dated = [...days].sort((a, b) => a.date.localeCompare(b.date));
  const final = (d: LatestDay) => d.date < today || (wholeToday(field) && d.date === today);
  const done = dated.filter(final);
  const pool = done.length ? done : dated;
  const day = [...pool].reverse().find((d) => d.in_window) ?? pool[pool.length - 1];
  if (!day) return null;

  const none: Latest = { day, movement: null, trend: 'neutral' };
  const before = dated.filter((d) => d.in_window && d.date < day.date);
  if (!final(day) || before.length < 3) return none;
  const average = before.reduce((sum, d) => sum + d.value, 0) / before.length;
  let change = day.value - average;
  let limit = 0.2; // Skin temperature averages near zero, so it is compared in degrees.
  if (field !== 'skin_temp_deviation_avg_30d') {
    if (average === 0) return none;
    change /= Math.abs(average);
    limit = 0.1;
  }
  const movement: Movement = Math.abs(change) <= limit ? 'flat' : change > 0 ? 'up' : 'down';
  const better = HIGHER_IS_BETTER[field];
  const trend: Trend = movement === 'flat' || better === undefined
    ? 'neutral'
    : (movement === 'up') === better ? 'good' : 'bad';
  return { day, movement, trend };
}

/** "Today", "Yesterday", or the date. */
export function latestDayLabel(date: string, today: string = localDay()): string {
  if (date === today) return 'Today';
  const at = (iso: string) => new Date(`${iso}T00:00:00Z`);
  if (at(today).getTime() - at(date).getTime() === 86_400_000) return 'Yesterday';
  return at(date).toLocaleDateString(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' });
}
