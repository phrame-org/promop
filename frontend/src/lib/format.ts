/**
 * A measurement as a reader should see it (#2612).
 *
 * Two decimals for an ordinary value. When rounding there would erase a
 * nonzero measurement — the free-light-chain ratio 0.004 is a real result —
 * the value keeps up to the five decimals a fact column stores
 * (`Decimal(15, 5)`), so it never reads as zero.
 */
export function fmtNum(n: number | string): string {
  const value = Number(n);
  if (!Number.isFinite(value)) return String(n);
  const rounded = Number(value.toFixed(2));
  if (rounded !== 0 || value === 0) return String(rounded);
  const atStoredPrecision = Number(value.toFixed(5));
  return String(atStoredPrecision !== 0 ? atStoredPrecision : value);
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
