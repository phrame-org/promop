/**
 * Receptor answers and the HR/TNBC derivations shared with PROMOP (#2864).
 *
 * ER/PR keep the expression tier as part of the selectable value, and
 * HER2-low is distinct from Equivocal. These rules mirror
 * `omop_core/services/receptor_status.py`.
 */
export const RECEPTOR_POSITIVE = 'Positive';
export const RECEPTOR_POSITIVE_LOW = 'Positive with low expression';
export const RECEPTOR_POSITIVE_HIGH = 'Positive with high expression';
export const RECEPTOR_NEGATIVE = 'Negative';
export const RECEPTOR_EQUIVOCAL = 'Equivocal';
export const RECEPTOR_UNKNOWN = 'Unknown';
export const HER2_LOW = 'HER2-low';

const ER_PR_POSITIVE = new Set([
  RECEPTOR_POSITIVE,
  RECEPTOR_POSITIVE_LOW,
  RECEPTOR_POSITIVE_HIGH,
]);

function canonical(value: unknown): string | null {
  if (value === undefined || value === null) return null;
  const text = String(value).trim();
  return text ? text : null;
}

export function deriveHrStatus(
  erValue: unknown,
  prValue: unknown,
): string | null {
  const er = canonical(erValue);
  const pr = canonical(prValue);
  if (er === null && pr === null) return null;
  const values = [er, pr];
  if (values.includes(RECEPTOR_POSITIVE_HIGH)) return 'HR+ with high expression';
  if (
    (er === RECEPTOR_POSITIVE_LOW && (pr === RECEPTOR_NEGATIVE || pr === RECEPTOR_POSITIVE_LOW))
    || (pr === RECEPTOR_POSITIVE_LOW && (er === RECEPTOR_NEGATIVE || er === RECEPTOR_POSITIVE_LOW))
  ) {
    return 'HR+ with low expression';
  }
  if (values.some((value) => value !== null && ER_PR_POSITIVE.has(value))) return 'HR+';
  if (er === RECEPTOR_NEGATIVE && pr === RECEPTOR_NEGATIVE) return 'HR-';
  if (values.some((value) => value === RECEPTOR_UNKNOWN || value === RECEPTOR_EQUIVOCAL)) {
    return RECEPTOR_UNKNOWN;
  }
  return null;
}

export function deriveTnbcStatus(
  erValue: unknown,
  prValue: unknown,
  her2Value: unknown,
): boolean | null {
  const er = canonical(erValue);
  const pr = canonical(prValue);
  const her2 = canonical(her2Value);
  if (
    (er !== null && ER_PR_POSITIVE.has(er))
    || (pr !== null && ER_PR_POSITIVE.has(pr))
    || her2 === RECEPTOR_POSITIVE
  ) {
    return false;
  }
  if (
    er === RECEPTOR_NEGATIVE
    && pr === RECEPTOR_NEGATIVE
    && (her2 === RECEPTOR_NEGATIVE || her2 === HER2_LOW)
  ) {
    return true;
  }
  return null;
}
