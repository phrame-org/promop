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

const LOW_ALIASES = new Set([
  'positive with low expression',
  'positive low expression',
  'positive low',
  'er+ with low expression',
  'pr+ with low expression',
  'er+ low expression',
  'pr+ low expression',
  'er plus with low expression',
  'pr plus with low expression',
  'er plus with low exp',
  'pr plus with low exp',
  'er plus low expression',
  'pr plus low expression',
  'er+ low',
  'pr+ low',
]);
const HIGH_ALIASES = new Set([
  'positive with high expression',
  'positive with hi expression',
  'positive high expression',
  'positive high',
  'er+ with high expression',
  'pr+ with high expression',
  'er+ with hi expression',
  'pr+ with hi expression',
  'er+ high expression',
  'pr+ high expression',
  'er plus with high expression',
  'pr plus with high expression',
  'er plus with hi expression',
  'pr plus with hi expression',
  'er plus with hi exp',
  'pr plus with hi exp',
  'er plus high expression',
  'pr plus high expression',
  'er+ high',
  'pr+ high',
]);
const HER2_LOW_ALIASES = new Set(['her2 low', 'her2-low', 'her2 low expression']);
const NEGATIVE_ALIASES = new Set([
  'negative', 'er-', 'pr-', 'her2-', 'er minus', 'pr minus', 'her2 minus',
]);
const POSITIVE_ALIASES = new Set([
  'positive', 'er+', 'pr+', 'her2+', 'er plus', 'pr plus', 'her2 plus',
]);
const EQUIVOCAL_ALIASES = new Set(['equivocal', 'indeterminate']);
const LOW_PHRASE = /\b(?:low\s+(?:expression|exp|positive))\b/;
const HIGH_PHRASE = /\b(?:high\s+(?:expression|exp|positive))\b/;
const LOW_QUALIFIED = /\blow\b[-\s]*(?:grade|risk)\b/;

function fold(value: unknown, separators = /[\s_]+/g): string {
  return String(value).trim().toLowerCase().replace(separators, ' ').trim();
}

export function normalizeReceptorStatus(
  value: unknown,
  kind: 'er' | 'pr' | 'her2',
): string | null {
  if (value === undefined || value === null) return null;
  const text = String(value).trim();
  if (!text) return null;
  const folded = fold(text);
  const phraseFolded = fold(text.toLowerCase(), /[\s_-]+/g);
  if (kind === 'her2') {
    if (HER2_LOW_ALIASES.has(folded) || HER2_LOW_ALIASES.has(phraseFolded)) return HER2_LOW;
    if (/\bher2\b/.test(folded) && /\blow\b/.test(folded) && !LOW_QUALIFIED.test(folded)) {
      return HER2_LOW;
    }
  } else {
    const otherAxis = kind === 'er'
      ? folded.startsWith('pr+') || folded.startsWith('pr plus')
      : folded.startsWith('er+') || folded.startsWith('er plus');
    if (!otherAxis) {
      const positive = /\bpositive\b/.test(folded) || /\bplus\b/.test(folded)
        || folded.startsWith('er+') || folded.startsWith('pr+');
      if (LOW_ALIASES.has(folded) || LOW_ALIASES.has(phraseFolded)
        || (LOW_PHRASE.test(phraseFolded) && positive)) return RECEPTOR_POSITIVE_LOW;
      if (HIGH_ALIASES.has(folded) || HIGH_ALIASES.has(phraseFolded)
        || (HIGH_PHRASE.test(phraseFolded) && positive)) return RECEPTOR_POSITIVE_HIGH;
    }
  }
  if (POSITIVE_ALIASES.has(folded) || /\bpositive\b/.test(folded)) return RECEPTOR_POSITIVE;
  if (NEGATIVE_ALIASES.has(folded) || /\bnegative\b/.test(folded)) return RECEPTOR_NEGATIVE;
  if (EQUIVOCAL_ALIASES.has(folded) || /\bequivocal\b/.test(folded)) return RECEPTOR_EQUIVOCAL;
  if (/\bunknown\b/.test(folded)) return RECEPTOR_UNKNOWN;
  return text.toLowerCase().replace(/\b\w/g, (ch) => ch.toUpperCase());
}

export function deriveHrStatus(
  erValue: unknown,
  prValue: unknown,
): string | null {
  const er = normalizeReceptorStatus(erValue, 'er');
  const pr = normalizeReceptorStatus(prValue, 'pr');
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
  const er = normalizeReceptorStatus(erValue, 'er');
  const pr = normalizeReceptorStatus(prValue, 'pr');
  const her2 = normalizeReceptorStatus(her2Value, 'her2');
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
