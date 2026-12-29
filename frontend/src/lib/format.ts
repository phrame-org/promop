/**
 * A measurement as a reader should see it (#2612).
 *
 * Two decimals for an ordinary value. When rounding there would erase a
 * nonzero measurement — the free-light-chain ratio 0.004 is a real result —
 * the value keeps up to the five decimals a fact column stores
 * (`Decimal(15, 5)`), so it never reads as zero.
 *
 * A tie at the third decimal follows the stored binary value
 * (`52.385` → `52.38`, `67.385` → `67.39`), which is how every Labs surface
 * has always rounded; the tests pin both sides so the policy is visible.
 */
export function fmtNum(n: number | string): string {
  if (typeof n === 'string' && n.trim() === '') return '';
  const value = Number(n);
  if (!Number.isFinite(value)) return String(n);
  const rounded = Number(value.toFixed(2));
  if (rounded !== 0 || value === 0) return String(rounded);
  const atStoredPrecision = Number(value.toFixed(5));
  return String(atStoredPrecision !== 0 ? atStoredPrecision : value);
}

/**
 * Whether a wire value names a number.
 *
 * DRF serialises a `DecimalField` as a string and a null one as `""`, so
 * `!= null` is not enough: an empty string would otherwise read as 0 (#2612).
 */
export function hasNumericValue(value: unknown): boolean {
  if (value === null || value === undefined) return false;
  if (typeof value === 'string' && value.trim() === '') return false;
  return Number.isFinite(Number(value));
}

/**
 * A lab or observation value as a reader sees it (#2612).
 *
 * One function for the History tables and the Labs cards/list, so the same
 * measurement cannot read differently on two screens. A reviewed string answer
 * wins when there is no number; absence is an em dash.
 */
export function labValueText(value: unknown, valueString?: unknown): string {
  if (hasNumericValue(value)) return fmtNum(value as number | string);
  const text = typeof valueString === 'string' ? valueString.trim() : '';
  return text || '\u2014';
}

/**
 * A chart axis tick without binary noise (#2612).
 *
 * Recharts computes its own ticks; on a tight domain they can print
 * `96.71499999999999`. Six decimal places are enough to tell adjacent ticks
 * apart at the five decimals a fact column stores, while cutting the noise.
 */
export function formatAxisTick(value: number): string {
  if (!Number.isFinite(value)) return '';
  return String(Number(value.toFixed(6)));
}

export function formatShortDate(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    timeZone: "UTC",
  });
}
