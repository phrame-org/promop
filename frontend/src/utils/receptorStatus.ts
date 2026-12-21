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
const HER2_LOW_ALIASES = new Set(['her2 low', 'her2 low expression']);
const NEGATIVE_ALIASES = new Set([
  'negative', 'er-', 'pr-', 'her2-', 'er minus', 'pr minus', 'her2 minus',
]);
const POSITIVE_ALIASES = new Set([
  'positive', 'er+', 'pr+', 'her2+', 'er plus', 'pr plus', 'her2 plus',
]);
const EQUIVOCAL_ALIASES = new Set(['equivocal', 'indeterminate']);
const LOW_PHRASE = /\b(?:low\s+(?:expression|exp|positive))\b/;
const HIGH_PHRASE = /\b(?:high\s+(?:expression|exp|positive))\b/;
const AXIS_PREFIX = /^(er|pr|her2)\b/;
const AXIS_WORD = /\b(?:er|pr|her2)\b/g;
const AXIS_MENTION = /\b(?:her[\s-]?2(?:[\s/-]*neu)?|erbb2|pgr|esr1|er|pr)\b/g;
const RECEPTOR_AXIS_PATTERN = 'her[\\s-]?2(?:[\\s/-]*neu)?|erbb2|pgr|esr1|er|pr';
const SIGNED_POSITIVE = new RegExp(`\\b(?:${RECEPTOR_AXIS_PATTERN})\\s*\\+`);
const SIGNED_NEGATIVE = new RegExp(`\\b(?:${RECEPTOR_AXIS_PATTERN})-(?!\\w)`);
const MIXED_SIGN = /\+\s*\/\s*-|-\s*\/\s*\+/;
const RESULT_WORD = /\b(?:positive|negative|equivocal|unknown|low|high)\b/;
const TRAILING_PAREN = /\s*\([^()]*\)\s*$/;
const TERMINAL_PUNCT = /[.!?]+$/;
const DASHES = /[\u2010-\u2015\u2212\uFE58\uFE63\uFF0D]/g;

type ReceptorKind = 'er' | 'pr' | 'her2';

function fold(value: unknown, separators = /[\s_]+/g): string {
  return String(value).trim().toLowerCase()
    .replace(DASHES, '-').replace(separators, ' ').trim();
}

function stripTerminal(value: string): string {
  return value.replace(TERMINAL_PUNCT, '').trim();
}

function her2LowKey(folded: string): string {
  return folded.replace(/-/g, ' ').replace(/[():]/g, ' ').replace(/\s+/g, ' ').trim();
}

function isHer2Low(folded: string): boolean {
  return [folded, folded.replace(TRAILING_PAREN, '')].some((candidate) => (
    HER2_LOW_ALIASES.has(her2LowKey(stripTerminal(candidate)))
  ));
}

function stripQualifier(folded: string): string {
  return stripTerminal(folded.replace(TRAILING_PAREN, '').trim());
}

function canonicalFromAxisText(scope: string, kind: ReceptorKind): string | null {
  if (kind === 'her2' && isHer2Low(scope)) return HER2_LOW;
  const mixedSign = MIXED_SIGN.exec(scope);
  if (mixedSign && !RESULT_WORD.test(scope.slice(0, mixedSign.index))) {
    // The +/- pair is the receptor result itself, not a later assay note.
    return null;
  }
  const phraseFolded = fold(scope, /[\s_-]+/g);
  const positivePresent = /\bpositive\b/.test(scope) || /\bplus\b/.test(scope)
    || scope.startsWith('er+') || scope.startsWith('pr+') || SIGNED_POSITIVE.test(scope);
  const negativePresent = /\bnegative\b/.test(scope) || /\bminus\b/.test(scope)
    || SIGNED_NEGATIVE.test(scope);
  if (positivePresent && negativePresent) return null;
  if (kind !== 'her2') {
    if (aliasIn(scope, LOW_ALIASES, kind) || aliasIn(phraseFolded, LOW_ALIASES, kind)
      || (LOW_PHRASE.test(phraseFolded) && positivePresent)) return RECEPTOR_POSITIVE_LOW;
    if (aliasIn(scope, HIGH_ALIASES, kind) || aliasIn(phraseFolded, HIGH_ALIASES, kind)
      || (HIGH_PHRASE.test(phraseFolded) && positivePresent)) return RECEPTOR_POSITIVE_HIGH;
  }
  if (aliasIn(scope, POSITIVE_ALIASES, kind) || /\bpositive\b/.test(scope)) return RECEPTOR_POSITIVE;
  if (aliasIn(scope, NEGATIVE_ALIASES, kind) || /\bnegative\b/.test(scope)) return RECEPTOR_NEGATIVE;
  if (EQUIVOCAL_ALIASES.has(scope) || /\bequivocal\b/.test(scope)) return RECEPTOR_EQUIVOCAL;
  if (/\bunknown\b/.test(scope)) return RECEPTOR_UNKNOWN;
  return null;
}

function canonicalFromUnlabelled(folded: string, kind: ReceptorKind): string | null {
  const clean = stripQualifier(folded);
  const phraseFolded = fold(clean, /[\s_-]+/g);
  if (kind === 'her2' && isHer2Low(clean)) return HER2_LOW;
  if (kind !== 'her2') {
    if (aliasIn(clean, LOW_ALIASES, kind) || aliasIn(phraseFolded, LOW_ALIASES, kind)) {
      return RECEPTOR_POSITIVE_LOW;
    }
    if (aliasIn(clean, HIGH_ALIASES, kind) || aliasIn(phraseFolded, HIGH_ALIASES, kind)) {
      return RECEPTOR_POSITIVE_HIGH;
    }
  }
  if (aliasIn(clean, POSITIVE_ALIASES, kind)) return RECEPTOR_POSITIVE;
  if (aliasIn(clean, NEGATIVE_ALIASES, kind)) return RECEPTOR_NEGATIVE;
  if (EQUIVOCAL_ALIASES.has(clean)) return RECEPTOR_EQUIVOCAL;
  if (clean === 'unknown') return RECEPTOR_UNKNOWN;
  return null;
}

function aliasIn(value: string, aliases: Set<string>, kind: ReceptorKind): boolean {
  if (!aliases.has(value)) return false;
  const axis = AXIS_PREFIX.exec(value)?.[1];
  return axis === undefined || axis === kind;
}

function titleCase(text: string): string {
  return text.toLowerCase().replace(/\b\w/g, (ch) => ch.toUpperCase());
}

export function legacyDeriveHrStatus(erValue: unknown, prValue: unknown): string | null {
  if (erValue == null && prValue == null) return null;
  const er = erValue == null ? '' : String(erValue).toLowerCase();
  const pr = prValue == null ? '' : String(prValue).toLowerCase();
  if (er.includes('positive') || pr.includes('positive')) return 'HR+';
  if (erValue === RECEPTOR_NEGATIVE && prValue === RECEPTOR_NEGATIVE) return 'HR-';
  return null;
}

export function normalizeReceptorStatus(
  value: unknown,
  kind: ReceptorKind,
): string | null {
  if (value === undefined || value === null) return null;
  const text = String(value).trim();
  if (!text) return null;
  const folded = stripTerminal(fold(text));
  if (folded.includes(';')) return titleCase(text);
  if ((folded.match(AXIS_MENTION) ?? []).length > 1) return titleCase(text);
  const axes = new Set(folded.match(AXIS_WORD) ?? []);
  if (axes.size > 1) return titleCase(text);
  if (axes.size === 1) {
    const axis = [...axes][0];
    if (axis !== kind) return titleCase(text);
    const match = new RegExp(`\\b${kind}\\b`).exec(folded);
    const scope = match ? folded.slice(match.index) : folded;
    return canonicalFromAxisText(scope, kind) ?? titleCase(text);
  }
  return canonicalFromUnlabelled(folded, kind) ?? titleCase(text);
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
