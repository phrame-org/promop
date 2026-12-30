/** How a unit is shown to a reader (#2610). */

/** Heart-rate concepts: their per-minute unit means beats, so it reads bpm.
 *
 * The seeds file breaths/min, steps/min and beats/min under one `/min` code
 * (`seed_openwearables_mappings.py`), so the code alone cannot say bpm (#3140).
 * LOINC 8867-4 heart rate, 40443-4 heart rate --resting, and the wearable's
 * own walking-heart-rate code.
 */
const HEART_RATE_CONCEPTS = new Set(['8867-4', '40443-4', 'phrame-wear-walk-hr']);

/** A stored UCUM code is not reader-facing wording (#2610). */
const UNIT_DISPLAY: Record<string, string> = {
  'mm[Hg]': 'mmHg',
  'bpm': 'bpm',
  // The patient-form heart rate writes this non-UCUM spelling (#3140).
  '{beats}/min': 'bpm',
  '10*3/uL': '10³/µL',
  '10*6/uL': '10⁶/µL',
  '10*9/L': '10⁹/L',
  '10*12/L': '10¹²/L',
  'mL/min/1.73m2': 'mL/min/1.73m²',
  'mm/h': 'mm/hr',
};

/** Long spellings a reviewed label may use for a symbol unit. */
const UNIT_WORDS: Record<string, string[]> = {
  h: ['h', 'hr', 'hrs', 'hour', 'hours'],
  s: ['s', 'sec', 'secs', 'second', 'seconds'],
  mo: ['mo', 'month', 'months'],
  // The per-minute code's reader-facing spellings, one per quantity the seeds
  // file under it; a reviewed heart-rate label says "bpm" (#3140).
  '/min': ['/min', 'bpm', 'beats/min', 'breaths/min', 'steps/min', 'rpm', 'per minute'],
};

/** Whether a concept is a heart rate, and so spells its `/min` as bpm (#3140). */
export function isHeartRateConcept(code?: string | null): boolean {
  return !!code && HEART_RATE_CONCEPTS.has(code.trim());
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/** The unit to show, or null when there is nothing a reader should see.
 *
 * `conceptCode` names what the row measures, and decides only whether a
 * `/min` is self-identifying: a heart rate reads bpm, every other per-minute
 * quantity stays the neutral `/min` (#3140).
 */
export function displayUnitLabel(
  unit?: string | null,
  conceptCode?: string | null,
): string | null {
  const raw = unit?.trim();
  if (!raw || /^\{.*\}$/.test(raw)) return null;
  if (raw === '/min' && isHeartRateConcept(conceptCode)) return 'bpm';
  return UNIT_DISPLAY[raw] ?? raw;
}

/** Whether the row's label already names its unit, so the unit is said once.
 *
 * A tab's reviewed label ("Systolic Blood Pressure (mmHg)", "Resting Heart
 * Rate (bpm)") is the source of truth; comparing the descriptor's code as well
 * as its display spelling keeps the rule working for either (#2610).
 */
export function labelNamesUnit(label: string, unit?: string | null): boolean {
  const raw = unit?.trim();
  if (!raw) return false;
  const haystack = label.toLowerCase();
  const candidates = new Set<string>([
    raw.toLowerCase(),
    (UNIT_DISPLAY[raw] ?? '').toLowerCase(),
    ...(UNIT_WORDS[raw.toLowerCase()] ?? []),
  ]);
  for (const candidate of candidates) {
    if (!candidate) continue;
    if (candidate.length <= 2 || !/[a-z0-9]/.test(candidate)) {
      // A one-character or symbol unit needs a boundary: `h` must not match
      // "hours" as a substring, and `%` must be its own token.
      if (new RegExp(`(^|[^a-z0-9])${escapeRegExp(candidate)}([^a-z0-9]|$)`).test(haystack)) {
        return true;
      }
    } else if (haystack.includes(candidate)) {
      return true;
    }
  }
  return false;
}

