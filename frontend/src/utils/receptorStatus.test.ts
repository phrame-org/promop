import { describe, expect, it } from 'vitest';
import {
  HER2_LOW, RECEPTOR_EQUIVOCAL, RECEPTOR_NEGATIVE, RECEPTOR_POSITIVE,
  RECEPTOR_POSITIVE_HIGH, RECEPTOR_POSITIVE_LOW, RECEPTOR_UNKNOWN,
  deriveHrStatus, deriveTnbcStatus, normalizeReceptorStatus,
} from './receptorStatus';

const titleCase = (value: string) => value.toLowerCase().replace(/\b\w/g, (ch) => ch.toUpperCase());

describe('normalizeReceptorStatus', () => {
  it.each([
    ['ER+ with low expression', 'er', RECEPTOR_POSITIVE_LOW],
    ['er_plus_with_hi_exp', 'er', RECEPTOR_POSITIVE_HIGH],
    ['PR+ low expression', 'pr', RECEPTOR_POSITIVE_LOW],
    ['HER2 low', 'her2', HER2_LOW],
    ['HER2-low', 'her2', HER2_LOW],
    ['(HER2-low)', 'her2', HER2_LOW],
    ['HER2-low (IHC 1+)', 'her2', HER2_LOW],
    ['HER2-low (IHC 1+).', 'her2', HER2_LOW],
    ['HER2-low.', 'her2', HER2_LOW],
    ['HER2 low (1+)', 'her2', HER2_LOW],
    ['HER2\u2011low', 'her2', HER2_LOW],
    ['HER2\u2013low', 'her2', HER2_LOW],
    ['ER positive, low expression', 'er', RECEPTOR_POSITIVE_LOW],
    ['ER-positive', 'er', RECEPTOR_POSITIVE],
    ['PR-positive', 'pr', RECEPTOR_POSITIVE],
    ['HER2-positive', 'her2', RECEPTOR_POSITIVE],
    ['ER positive (IHC 90%, +/- background staining)', 'er', RECEPTOR_POSITIVE],
    ['HER2/neu \u2014 positive (IHC 3+)', 'her2', RECEPTOR_POSITIVE],
    ['ER negative', 'er', RECEPTOR_NEGATIVE],
    ['HER2/neu negative', 'her2', RECEPTOR_NEGATIVE],
    ['HER2 (low)', 'her2', HER2_LOW],
    ['ER low positive', 'er', RECEPTOR_POSITIVE_LOW],
    ['PR+ with high-expression', 'pr', RECEPTOR_POSITIVE_HIGH],
    ['HER2 positive (see below)', 'her2', RECEPTOR_POSITIVE],
    ['HER2 positive (low confidence)', 'her2', RECEPTOR_POSITIVE],
    ['HER2 (low-grade tumor) positive', 'her2', RECEPTOR_POSITIVE],
    ['HER2 positive, low grade tumor', 'her2', RECEPTOR_POSITIVE],
    ['HER2 low-grade tumor positive', 'her2', RECEPTOR_POSITIVE],
    ['ER positive, low-grade tumor', 'er', RECEPTOR_POSITIVE],
    ['ER positive low grade tumor', 'er', RECEPTOR_POSITIVE],
    ['ER positive high grade tumor', 'er', RECEPTOR_POSITIVE],
    ['Positive with low expression (IHC 10%)', 'er', RECEPTOR_POSITIVE_LOW],
    ['Positive with high expression', 'er', RECEPTOR_POSITIVE_HIGH],
    ['Indeterminate', 'her2', RECEPTOR_EQUIVOCAL],
  ] as const)('normalizes %s for %s', (value, kind, expected) => {
    expect(normalizeReceptorStatus(value, kind)).toBe(expected);
  });

  it.each([
    ['HER2 ultra-low', 'her2'],
    ['er_plus', 'her2'],
    ['PR+ with high expression', 'er'],
    ['her2_low', 'er'],
    ['HER2-', 'er'],
    ['ER, HER2 positive', 'er'],
    ['ER, HER2 negative', 'er'],
    ['PR, HER2 positive', 'pr'],
    ['ER/PR negative', 'er'],
    ['ER/PR negative', 'pr'],
    ['ER/PR negative, HER2 positive', 'er'],
    ['ER/PR/HER2 negative', 'er'],
    ['ER, PR and HER2 negative', 'er'],
    ['ER negative; PR/HER2 positive', 'pr'],
    ['ER/PR-, HER2 negative', 'er'],
    ['ER/PR+, HER2 positive', 'er'],
    ['ER positive, PR negative', 'er'],
    ['HER2 positive, ER negative', 'er'],
    ['HER2-low (2+) / ER negative', 'her2'],
    ['Positive (ER/PR not reported)', 'her2'],
    ['ER not tested; PR-; HER2-', 'er'],
    ['HER2/ER/PR positive with low expression', 'er'],
    ['ER/PR/HER2 low', 'er'],
    ['Positive, HER2 negative', 'er'],
    ['Positive for malignancy; HER2 negative', 'er'],
  ] as const)('does not convert ambiguous/mixed/cross-axis %s for %s', (value, kind) => {
    expect(normalizeReceptorStatus(value, kind)).not.toBe(HER2_LOW);
    expect(normalizeReceptorStatus(value, kind)).not.toBe(RECEPTOR_POSITIVE);
    expect(normalizeReceptorStatus(value, kind)).not.toBe(RECEPTOR_NEGATIVE);
    expect(normalizeReceptorStatus(value, kind)).not.toBe(RECEPTOR_POSITIVE_LOW);
    expect(normalizeReceptorStatus(value, kind)).not.toBe(RECEPTOR_POSITIVE_HIGH);
  });

  it.each([
    ['No positive staining for ER', 'er'],
    ['Not positive for ER', 'er'],
    ['ER: No positive staining for ER', 'er'],
    ['ER- / ER+ with high expression', 'er'],
    ['ER unknown, HER-2 negative', 'er'],
    ['ER negative, PgR positive', 'er'],
    ['ER- (positive control present)', 'er'],
    ['ER +/\u2212 (low expression)', 'er'],
    ['HER2/neu+ negative', 'her2'],
    ['HER2/neu- positive', 'her2'],
  ] as const)('preserves negated/repeated/mixed/signed report %s for %s exactly', (value, kind) => {
    expect(normalizeReceptorStatus(value, kind)).toBe(titleCase(value));
  });
});

describe('deriveHrStatus', () => {
  it.each([
    [RECEPTOR_POSITIVE, RECEPTOR_NEGATIVE, 'HR+'],
    [RECEPTOR_POSITIVE, RECEPTOR_EQUIVOCAL, 'HR+'],
    [RECEPTOR_POSITIVE_LOW, RECEPTOR_NEGATIVE, 'HR+ with low expression'],
    [RECEPTOR_POSITIVE_LOW, RECEPTOR_POSITIVE_LOW, 'HR+ with low expression'],
    [RECEPTOR_POSITIVE_HIGH, RECEPTOR_POSITIVE_LOW, 'HR+ with high expression'],
    [RECEPTOR_POSITIVE_HIGH, RECEPTOR_UNKNOWN, 'HR+ with high expression'],
    [RECEPTOR_POSITIVE_LOW, RECEPTOR_POSITIVE, 'HR+'],
    [RECEPTOR_POSITIVE_LOW, null, 'HR+'],
    [RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, 'HR-'],
    [RECEPTOR_UNKNOWN, RECEPTOR_NEGATIVE, RECEPTOR_UNKNOWN],
    [RECEPTOR_EQUIVOCAL, RECEPTOR_NEGATIVE, RECEPTOR_UNKNOWN],
    [null, null, null],
  ])('derives %s / %s -> %s', (er, pr, expected) => {
    expect(deriveHrStatus(er, pr)).toBe(expected);
  });
});

describe('deriveTnbcStatus', () => {
  it.each([
    [RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, true],
    [RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, HER2_LOW, true],
    [RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, RECEPTOR_POSITIVE, false],
    [RECEPTOR_POSITIVE_LOW, RECEPTOR_NEGATIVE, HER2_LOW, false],
    [RECEPTOR_NEGATIVE, RECEPTOR_POSITIVE_HIGH, RECEPTOR_NEGATIVE, false],
    [RECEPTOR_POSITIVE, null, null, false],
    [RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, RECEPTOR_EQUIVOCAL, null],
    [RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, RECEPTOR_UNKNOWN, null],
    [RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, null, null],
    [RECEPTOR_EQUIVOCAL, RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, null],
    [null, null, HER2_LOW, null],
  ])('derives %s / %s / %s -> %s', (er, pr, her2, expected) => {
    expect(deriveTnbcStatus(er, pr, her2)).toBe(expected);
  });
});
