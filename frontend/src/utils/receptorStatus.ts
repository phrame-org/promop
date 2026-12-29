/**
 * Receptor answers and the HR/TNBC derivations shared with PROMOP (#2864).
 *
 * ER/PR keep the expression tier as part of the selectable value, and
 * HER2-low is distinct from Equivocal. These rules mirror
 * `omop_core/services/receptor_status.py`. Normalization is the safe fallback
 * to an exact closed vocabulary (promop#3340): only canonical/legacy labels,
 * explicit receptor-scoped aliases, explicit postfix labels and exact
 * separator-dash uncertainty forms normalize; everything else is preserved
 * title-cased instead of guessed.
 */
export const RECEPTOR_POSITIVE = 'Positive';
export const RECEPTOR_POSITIVE_LOW = 'Positive with low expression';
export const RECEPTOR_POSITIVE_HIGH = 'Positive with high expression';
export const RECEPTOR_NEGATIVE = 'Negative';
export const RECEPTOR_EQUIVOCAL = 'Equivocal';
export const RECEPTOR_UNKNOWN = 'Unknown';
export const HER2_LOW = 'HER2-low';

type ReceptorKind = 'er' | 'pr' | 'her2';

const E_R = 'er';
const P_R = 'pr';
const H_E_R_2 = 'her2';

const ER_PR_POSITIVE = new Set([
  RECEPTOR_POSITIVE,
  RECEPTOR_POSITIVE_LOW,
  RECEPTOR_POSITIVE_HIGH,
]);
const ER_PR_CHOICES = new Set([
  ...ER_PR_POSITIVE,
  RECEPTOR_NEGATIVE,
  RECEPTOR_EQUIVOCAL,
  RECEPTOR_UNKNOWN,
]);
const HER2_CHOICES = new Set([
  RECEPTOR_POSITIVE,
  RECEPTOR_NEGATIVE,
  HER2_LOW,
  RECEPTOR_EQUIVOCAL,
  RECEPTOR_UNKNOWN,
]);

const NEUTRAL_ANSWERS: Record<string, string> = {
  positive: RECEPTOR_POSITIVE,
  negative: RECEPTOR_NEGATIVE,
  equivocal: RECEPTOR_EQUIVOCAL,
  indeterminate: RECEPTOR_EQUIVOCAL,
  unknown: RECEPTOR_UNKNOWN,
  'low positive': RECEPTOR_POSITIVE_LOW,
  'high positive': RECEPTOR_POSITIVE_HIGH,
  'positive with low expression': RECEPTOR_POSITIVE_LOW,
  'positive with low exp': RECEPTOR_POSITIVE_LOW,
  'positive low expression': RECEPTOR_POSITIVE_LOW,
  'positive low': RECEPTOR_POSITIVE_LOW,
  'positive with high expression': RECEPTOR_POSITIVE_HIGH,
  'positive with hi expression': RECEPTOR_POSITIVE_HIGH,
  'positive high expression': RECEPTOR_POSITIVE_HIGH,
  'positive high': RECEPTOR_POSITIVE_HIGH,
};

const ALIASES = new Map<string, { answer: string; axis: ReceptorKind | null }>();

for (const [key, answer] of Object.entries(NEUTRAL_ANSWERS)) {
  ALIASES.set(key, { answer, axis: null });
}
for (const axis of [E_R, P_R] as const) {
  const scoped: Array<[string, string]> = [
    [`${axis}+`, RECEPTOR_POSITIVE],
    [`${axis} plus`, RECEPTOR_POSITIVE],
    [`${axis} positive`, RECEPTOR_POSITIVE],
    [`${axis}-`, RECEPTOR_NEGATIVE],
    [`${axis} minus`, RECEPTOR_NEGATIVE],
    [`${axis} negative`, RECEPTOR_NEGATIVE],
    [`${axis} low positive`, RECEPTOR_POSITIVE_LOW],
    [`${axis} high positive`, RECEPTOR_POSITIVE_HIGH],
    [`${axis}+ with low expression`, RECEPTOR_POSITIVE_LOW],
    [`${axis}+ with low exp`, RECEPTOR_POSITIVE_LOW],
    [`${axis}+ low expression`, RECEPTOR_POSITIVE_LOW],
    [`${axis}+ low`, RECEPTOR_POSITIVE_LOW],
    [`${axis} plus with low expression`, RECEPTOR_POSITIVE_LOW],
    [`${axis} plus with low exp`, RECEPTOR_POSITIVE_LOW],
    [`${axis} plus low expression`, RECEPTOR_POSITIVE_LOW],
    [`${axis} plus low exp`, RECEPTOR_POSITIVE_LOW],
    [`${axis}+ with high expression`, RECEPTOR_POSITIVE_HIGH],
    [`${axis}+ with high exp`, RECEPTOR_POSITIVE_HIGH],
    [`${axis}+ with hi expression`, RECEPTOR_POSITIVE_HIGH],
    [`${axis}+ with hi exp`, RECEPTOR_POSITIVE_HIGH],
    [`${axis}+ high expression`, RECEPTOR_POSITIVE_HIGH],
    [`${axis}+ high`, RECEPTOR_POSITIVE_HIGH],
    [`${axis} plus with high expression`, RECEPTOR_POSITIVE_HIGH],
    [`${axis} plus with high exp`, RECEPTOR_POSITIVE_HIGH],
    [`${axis} plus with hi expression`, RECEPTOR_POSITIVE_HIGH],
    [`${axis} plus with hi exp`, RECEPTOR_POSITIVE_HIGH],
    [`${axis} plus high expression`, RECEPTOR_POSITIVE_HIGH],
    [`${axis} plus high`, RECEPTOR_POSITIVE_HIGH],
    [`${axis} positive with low expression`, RECEPTOR_POSITIVE_LOW],
    [`${axis} positive with high expression`, RECEPTOR_POSITIVE_HIGH],
    [`${axis} positive low expression`, RECEPTOR_POSITIVE_LOW],
    [`${axis} positive high expression`, RECEPTOR_POSITIVE_HIGH],
  ];
  for (const [key, answer] of scoped) {
    ALIASES.set(key, { answer, axis });
  }
}
for (const [key, answer] of [
  ['her2+', RECEPTOR_POSITIVE],
  ['her2 plus', RECEPTOR_POSITIVE],
  ['her2 positive', RECEPTOR_POSITIVE],
  ['her2-', RECEPTOR_NEGATIVE],
  ['her2 minus', RECEPTOR_NEGATIVE],
  ['her2 negative', RECEPTOR_NEGATIVE],
  ['her2 low', HER2_LOW],
  ['her2 low expression', HER2_LOW],
  ['her2 (low)', HER2_LOW],
  ['her2: low', HER2_LOW],
] as Array<[string, string]>) {
  ALIASES.set(key, { answer, axis: H_E_R_2 });
}
for (const axis of [E_R, P_R, H_E_R_2] as const) {
  for (const [label, answer] of [
    ['unknown', RECEPTOR_UNKNOWN],
    ['equivocal', RECEPTOR_EQUIVOCAL],
    ['indeterminate', RECEPTOR_EQUIVOCAL],
  ] as Array<[string, string]>) {
    ALIASES.set(`${axis} ${label}`, { answer, axis });
    // A dash before an uncertainty label is a separator, not a negative sign.
    ALIASES.set(`${axis}- ${label}`, { answer, axis });
  }
}

// Python str.title() titlecase mappings that differ from Unicode uppercase
// (generated from Python 3.12), so preserved labels match the backend.
const TITLECASE_EXCEPTIONS = new Map<number, string>([
  [0xDF, '\u{0053}\u{0073}'],
  [0x1C4, '\u{01C5}'],
  [0x1C5, '\u{01C5}'],
  [0x1C6, '\u{01C5}'],
  [0x1C7, '\u{01C8}'],
  [0x1C8, '\u{01C8}'],
  [0x1C9, '\u{01C8}'],
  [0x1CA, '\u{01CB}'],
  [0x1CB, '\u{01CB}'],
  [0x1CC, '\u{01CB}'],
  [0x1F1, '\u{01F2}'],
  [0x1F2, '\u{01F2}'],
  [0x1F3, '\u{01F2}'],
  [0x587, '\u{0535}\u{0582}'],
  [0x10D0, '\u{10D0}'],
  [0x10D1, '\u{10D1}'],
  [0x10D2, '\u{10D2}'],
  [0x10D3, '\u{10D3}'],
  [0x10D4, '\u{10D4}'],
  [0x10D5, '\u{10D5}'],
  [0x10D6, '\u{10D6}'],
  [0x10D7, '\u{10D7}'],
  [0x10D8, '\u{10D8}'],
  [0x10D9, '\u{10D9}'],
  [0x10DA, '\u{10DA}'],
  [0x10DB, '\u{10DB}'],
  [0x10DC, '\u{10DC}'],
  [0x10DD, '\u{10DD}'],
  [0x10DE, '\u{10DE}'],
  [0x10DF, '\u{10DF}'],
  [0x10E0, '\u{10E0}'],
  [0x10E1, '\u{10E1}'],
  [0x10E2, '\u{10E2}'],
  [0x10E3, '\u{10E3}'],
  [0x10E4, '\u{10E4}'],
  [0x10E5, '\u{10E5}'],
  [0x10E6, '\u{10E6}'],
  [0x10E7, '\u{10E7}'],
  [0x10E8, '\u{10E8}'],
  [0x10E9, '\u{10E9}'],
  [0x10EA, '\u{10EA}'],
  [0x10EB, '\u{10EB}'],
  [0x10EC, '\u{10EC}'],
  [0x10ED, '\u{10ED}'],
  [0x10EE, '\u{10EE}'],
  [0x10EF, '\u{10EF}'],
  [0x10F0, '\u{10F0}'],
  [0x10F1, '\u{10F1}'],
  [0x10F2, '\u{10F2}'],
  [0x10F3, '\u{10F3}'],
  [0x10F4, '\u{10F4}'],
  [0x10F5, '\u{10F5}'],
  [0x10F6, '\u{10F6}'],
  [0x10F7, '\u{10F7}'],
  [0x10F8, '\u{10F8}'],
  [0x10F9, '\u{10F9}'],
  [0x10FA, '\u{10FA}'],
  [0x10FD, '\u{10FD}'],
  [0x10FE, '\u{10FE}'],
  [0x10FF, '\u{10FF}'],
  [0x1F80, '\u{1F88}'],
  [0x1F81, '\u{1F89}'],
  [0x1F82, '\u{1F8A}'],
  [0x1F83, '\u{1F8B}'],
  [0x1F84, '\u{1F8C}'],
  [0x1F85, '\u{1F8D}'],
  [0x1F86, '\u{1F8E}'],
  [0x1F87, '\u{1F8F}'],
  [0x1F88, '\u{1F88}'],
  [0x1F89, '\u{1F89}'],
  [0x1F8A, '\u{1F8A}'],
  [0x1F8B, '\u{1F8B}'],
  [0x1F8C, '\u{1F8C}'],
  [0x1F8D, '\u{1F8D}'],
  [0x1F8E, '\u{1F8E}'],
  [0x1F8F, '\u{1F8F}'],
  [0x1F90, '\u{1F98}'],
  [0x1F91, '\u{1F99}'],
  [0x1F92, '\u{1F9A}'],
  [0x1F93, '\u{1F9B}'],
  [0x1F94, '\u{1F9C}'],
  [0x1F95, '\u{1F9D}'],
  [0x1F96, '\u{1F9E}'],
  [0x1F97, '\u{1F9F}'],
  [0x1F98, '\u{1F98}'],
  [0x1F99, '\u{1F99}'],
  [0x1F9A, '\u{1F9A}'],
  [0x1F9B, '\u{1F9B}'],
  [0x1F9C, '\u{1F9C}'],
  [0x1F9D, '\u{1F9D}'],
  [0x1F9E, '\u{1F9E}'],
  [0x1F9F, '\u{1F9F}'],
  [0x1FA0, '\u{1FA8}'],
  [0x1FA1, '\u{1FA9}'],
  [0x1FA2, '\u{1FAA}'],
  [0x1FA3, '\u{1FAB}'],
  [0x1FA4, '\u{1FAC}'],
  [0x1FA5, '\u{1FAD}'],
  [0x1FA6, '\u{1FAE}'],
  [0x1FA7, '\u{1FAF}'],
  [0x1FA8, '\u{1FA8}'],
  [0x1FA9, '\u{1FA9}'],
  [0x1FAA, '\u{1FAA}'],
  [0x1FAB, '\u{1FAB}'],
  [0x1FAC, '\u{1FAC}'],
  [0x1FAD, '\u{1FAD}'],
  [0x1FAE, '\u{1FAE}'],
  [0x1FAF, '\u{1FAF}'],
  [0x1FB2, '\u{1FBA}\u{0345}'],
  [0x1FB3, '\u{1FBC}'],
  [0x1FB4, '\u{0386}\u{0345}'],
  [0x1FB7, '\u{0391}\u{0342}\u{0345}'],
  [0x1FBC, '\u{1FBC}'],
  [0x1FC2, '\u{1FCA}\u{0345}'],
  [0x1FC3, '\u{1FCC}'],
  [0x1FC4, '\u{0389}\u{0345}'],
  [0x1FC7, '\u{0397}\u{0342}\u{0345}'],
  [0x1FCC, '\u{1FCC}'],
  [0x1FF2, '\u{1FFA}\u{0345}'],
  [0x1FF3, '\u{1FFC}'],
  [0x1FF4, '\u{038F}\u{0345}'],
  [0x1FF7, '\u{03A9}\u{0342}\u{0345}'],
  [0x1FFC, '\u{1FFC}'],
  [0xFB00, '\u{0046}\u{0066}'],
  [0xFB01, '\u{0046}\u{0069}'],
  [0xFB02, '\u{0046}\u{006C}'],
  [0xFB03, '\u{0046}\u{0066}\u{0069}'],
  [0xFB04, '\u{0046}\u{0066}\u{006C}'],
  [0xFB05, '\u{0053}\u{0074}'],
  [0xFB06, '\u{0053}\u{0074}'],
  [0xFB13, '\u{0544}\u{0576}'],
  [0xFB14, '\u{0544}\u{0565}'],
  [0xFB15, '\u{0544}\u{056B}'],
  [0xFB16, '\u{054E}\u{0576}'],
  [0xFB17, '\u{0544}\u{056D}'],
]);

const TERMINAL_PUNCT = /[.!?]+$/;
const DASHES = /[\u2010-\u2015\u2212\uFE58\uFE63\uFF0D]/g;
const POSTFIX = /^(.+?) (?:for|in) (?:the )?(er|pr|her2)(?: receptor)?$/;
const MORPH_HYPHEN = /^[a-z0-9]+(?:-[a-z0-9]+)+$/;

function isAxis(token: string): token is ReceptorKind {
  return token === E_R || token === P_R || token === H_E_R_2;
}

function fold(value: unknown): string {
  return String(value).trim().toLowerCase()
    .replace(/[\s_]+/g, ' ')
    .replace(DASHES, '-')
    .replace(/\b(?:her[\s-]?2(?:[\s/-]*neu)?|erbb2)\b/g, H_E_R_2)
    .replace(/\bpgr\b/g, P_R)
    .replace(/\besr1\b/g, E_R)
    .replace(/\b(?:estrogen|oestrogen)\s+receptor\b/g, E_R)
    .replace(/\bprogesterone\s+receptor\b/g, P_R)
    .replace(/\bhuman\s+epidermal\s+growth\s+factor(?:\s+receptor)?\s+2\b/g, H_E_R_2)
    .trim();
}

function stripOuterParens(value: string): string {
  let result = value.trim();
  while (result.startsWith('(') && result.endsWith(')')) {
    let depth = 0;
    let wrapsAll = true;
    for (let index = 0; index < result.length; index += 1) {
      const char = result[index];
      if (char === '(') depth += 1;
      if (char === ')') {
        depth -= 1;
        if (depth === 0 && index !== result.length - 1) {
          wrapsAll = false;
          break;
        }
      }
    }
    if (!wrapsAll || depth !== 0) break;
    result = result.slice(1, -1).trim();
  }
  return result;
}

function labelKey(folded: string): string {
  const tokens = stripOuterParens(folded).split(/\s+/).filter(Boolean);
  const normalized: string[] = [];
  for (let index = 0; index < tokens.length; index += 1) {
    const token = tokens[index];
    const previous = normalized[normalized.length - 1];
    if ((token === '+' || token === '-') && previous !== undefined && isAxis(previous)) {
      normalized[normalized.length - 1] = previous + token;
    } else if (
      isAxis(token)
      && index + 1 < tokens.length
      && (tokens[index + 1] === '+' || tokens[index + 1] === '-')
    ) {
      normalized.push(token + tokens[index + 1]);
      index += 1;
    } else if (token === 'er-' || token === 'pr-' || token === 'her2-') {
      normalized.push(token);
    } else if (MORPH_HYPHEN.test(token)) {
      normalized.push(...token.split('-'));
    } else {
      normalized.push(token);
    }
  }
  return normalized.join(' ');
}

function allowedForKind(answer: string, kind: ReceptorKind): boolean {
  if (kind === H_E_R_2) return HER2_CHOICES.has(answer);
  return ER_PR_CHOICES.has(answer);
}

function answerForKey(key: string, kind: ReceptorKind): string | null {
  const alias = ALIASES.get(key);
  if (alias !== undefined) {
    if (alias.axis !== null && alias.axis !== kind) return null;
    if (!allowedForKind(alias.answer, kind)) return null;
    return alias.answer;
  }
  const postfix = POSTFIX.exec(key);
  if (postfix !== null) {
    const axis = postfix[2] as ReceptorKind;
    if (axis !== kind) return null;
    const answer = NEUTRAL_ANSWERS[postfix[1].trim()];
    if (answer !== undefined && allowedForKind(answer, kind)) return answer;
  }
  return null;
}

function titleCaseChar(ch: string): string {
  const cp = ch.codePointAt(0)!;
  return TITLECASE_EXCEPTIONS.get(cp) ?? ch.toUpperCase();
}

function titleCase(text: string): string {
  // Mirror Python's str.title(): start a new word after every non-cased
  // character (including underscores, digits and punctuation).
  let result = '';
  let previousCased = false;
  for (const ch of text.toLowerCase()) {
    const isCased = ch.toLowerCase() !== ch.toUpperCase();
    const isMark = /\p{M}/u.test(ch);
    if (isCased && !previousCased) result += titleCaseChar(ch);
    else result += ch;
    if (isCased) previousCased = true;
    else if (!isMark) previousCased = false;
  }
  return result;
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
  if (text.includes('?')) {
    // A question mark states uncertainty; do not normalize a guessed answer.
    return titleCase(text);
  }
  const folded = fold(text).replace(TERMINAL_PUNCT, '').trim();
  const answer = answerForKey(labelKey(folded), kind);
  return answer ?? titleCase(text);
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
