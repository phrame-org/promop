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
const CLAUSE_SPLIT = /[/,;]+|\band\b/;
const TRAILING_PAREN = /\s*\([^()]*\)\s*$/;
const PAREN_GLOBAL = /\(([^()]*)\)/g;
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

function clauses(text: string): string[] {
  const merged: string[] = [];
  for (const raw of text.split(CLAUSE_SPLIT)) {
    const part = raw.trim();
    if (!part) continue;
    if (merged.length > 0 && !/\b(?:er|pr|her2)\b/.test(part)) {
      merged[merged.length - 1] += ` ${part}`;
    } else {
      merged.push(part);
    }
  }
  return merged;
}

function hasAnswerToken(folded: string): boolean {
  if (isHer2Low(folded)) return true;
  if (/\b(?:positive|negative|equivocal|unknown|low|high|plus|minus|expression|exp)\b/.test(folded)) {
    return true;
  }
  return /\b(?:er|pr|her2)\s*[+-]/.test(folded);
}

function resolveParentheticals(folded: string): string {
  const resolved = folded.replace(PAREN_GLOBAL, (_match, content: string) => {
    const cleaned = content.split(/\s+/).filter(Boolean).join(' ');
    if (!cleaned || !hasAnswerToken(cleaned)) return ' ';
    if (/\b(?:er|pr|her2)\b/.test(cleaned)) return ` , ${cleaned} `;
    return ` ${cleaned} `;
  });
  return stripTerminal(resolved.replace(/\s+/g, ' ').trim());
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
  if (kind === 'her2' && isHer2Low(folded)) return HER2_LOW;
  const resolved = resolveParentheticals(folded);
  const axisMentions = new Set(resolved.match(AXIS_WORD) ?? []);
  if (axisMentions.size > 0 && !axisMentions.has(kind)) {
    // The result clause names only another receptor; incidental mentions
    // of other receptors in a note were removed above.
    return titleCase(text);
  }
  let scope = resolved;
  if (axisMentions.has(kind)) {
    const allClauses = clauses(resolved);
    const targetParts = allClauses
      .filter((part) => new RegExp(`\\b${kind}\\b`).test(part));
    if (targetParts.length > 0) {
      scope = targetParts.join(' ').trim();
      if (!hasAnswerToken(scope)) scope = allClauses.join(' ').trim();
    }
  }
  if (kind === 'her2' && isHer2Low(scope)) return HER2_LOW;
  const phraseFolded = fold(scope, /[\s_-]+/g);
  if (kind !== 'her2') {
    const positive = /\bpositive\b/.test(scope) || /\bplus\b/.test(scope)
      || (kind === 'er' && scope.startsWith('er+'))
      || (kind === 'pr' && scope.startsWith('pr+'));
    if (aliasIn(scope, LOW_ALIASES, kind) || aliasIn(phraseFolded, LOW_ALIASES, kind)
      || (LOW_PHRASE.test(phraseFolded) && positive)) return RECEPTOR_POSITIVE_LOW;
    if (aliasIn(scope, HIGH_ALIASES, kind) || aliasIn(phraseFolded, HIGH_ALIASES, kind)
      || (HIGH_PHRASE.test(phraseFolded) && positive)) return RECEPTOR_POSITIVE_HIGH;
  }
  if (aliasIn(scope, POSITIVE_ALIASES, kind) || /\bpositive\b/.test(scope)) return RECEPTOR_POSITIVE;
  if (aliasIn(scope, NEGATIVE_ALIASES, kind) || /\bnegative\b/.test(scope)) return RECEPTOR_NEGATIVE;
  if (EQUIVOCAL_ALIASES.has(scope) || /\bequivocal\b/.test(scope)) return RECEPTOR_EQUIVOCAL;
  if (/\bunknown\b/.test(scope)) return RECEPTOR_UNKNOWN;
  return titleCase(text);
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
