import { describe, expect, it } from 'vitest';
import {
  HER2_LOW, RECEPTOR_EQUIVOCAL, RECEPTOR_NEGATIVE, RECEPTOR_POSITIVE,
  RECEPTOR_POSITIVE_HIGH, RECEPTOR_POSITIVE_LOW, RECEPTOR_UNKNOWN,
  deriveHrStatus, deriveTnbcStatus, normalizeReceptorStatus,
} from './receptorStatus';
import { legacyPreContractHrStatus } from './receptorStatusLegacy';

function expectedTitleCase(text: string): string {
  // Reference for Python's str.title(): case starts after every non-cased
  // character, including underscores, digits and punctuation.
  let result = '';
  let previousCased = false;
  for (const ch of text.toLowerCase()) {
    const isCased = ch.toLowerCase() !== ch.toUpperCase();
    result += isCased && !previousCased ? ch.toUpperCase() : ch;
    previousCased = isCased;
  }
  return result;
}

describe('normalizeReceptorStatus', () => {
  it.each([
    ['ER+', 'er', RECEPTOR_POSITIVE],
    ['ER-', 'er', RECEPTOR_NEGATIVE],
    ['ER+ with low expression', 'er', RECEPTOR_POSITIVE_LOW],
    ['er_plus_with_hi_exp', 'er', RECEPTOR_POSITIVE_HIGH],
    ['PR+ low expression', 'pr', RECEPTOR_POSITIVE_LOW],
    ['HER2 low', 'her2', HER2_LOW],
    ['HER2-low', 'her2', HER2_LOW],
    ['(HER2-low)', 'her2', HER2_LOW],
    ['HER2-low.', 'her2', HER2_LOW],
    ['HER2\u2011low', 'her2', HER2_LOW],
    ['HER2\u2013low', 'her2', HER2_LOW],
    ['HER-2 positive', 'her2', RECEPTOR_POSITIVE],
    ['HER2/neu negative', 'her2', RECEPTOR_NEGATIVE],
    ['PgR positive', 'pr', RECEPTOR_POSITIVE],
    ['Low positive', 'er', RECEPTOR_POSITIVE_LOW],
    ['Low positive', 'pr', RECEPTOR_POSITIVE_LOW],
    ['High positive', 'er', RECEPTOR_POSITIVE_HIGH],
    ['Negative for ER', 'er', RECEPTOR_NEGATIVE],
    ['Positive for ER', 'er', RECEPTOR_POSITIVE],
    ['Low positive for PR', 'pr', RECEPTOR_POSITIVE_LOW],
    ['Positive with low expression for ER', 'er', RECEPTOR_POSITIVE_LOW],
    ['Positive with high expression for PR', 'pr', RECEPTOR_POSITIVE_HIGH],
    ['Indeterminate for HER2', 'her2', RECEPTOR_EQUIVOCAL],
    ['Negative for HER2', 'her2', RECEPTOR_NEGATIVE],
    ['ER-positive', 'er', RECEPTOR_POSITIVE],
    ['PR-positive', 'pr', RECEPTOR_POSITIVE],
    ['HER2-positive', 'her2', RECEPTOR_POSITIVE],
    ['ER negative', 'er', RECEPTOR_NEGATIVE],
    ['ER positive', 'er', RECEPTOR_POSITIVE],
    ['PR positive', 'pr', RECEPTOR_POSITIVE],
    ['PR negative', 'pr', RECEPTOR_NEGATIVE],
    ['HER2 positive', 'her2', RECEPTOR_POSITIVE],
    ['ER +', 'er', RECEPTOR_POSITIVE],
    ['ER + with low expression', 'er', RECEPTOR_POSITIVE_LOW],
    ['ER  +  low expression', 'er', RECEPTOR_POSITIVE_LOW],
    ['ER - unknown', 'er', RECEPTOR_UNKNOWN],
    ['ER- unknown', 'er', RECEPTOR_UNKNOWN],
    ['HER2 - equivocal', 'her2', RECEPTOR_EQUIVOCAL],
    ['HER2- equivocal', 'her2', RECEPTOR_EQUIVOCAL],
    ['Estrogen receptor positive', 'er', RECEPTOR_POSITIVE],
    ['Estrogen receptor negative', 'er', RECEPTOR_NEGATIVE],
    ['Progesterone receptor positive', 'pr', RECEPTOR_POSITIVE],
    ['Human epidermal growth factor 2 positive', 'her2', RECEPTOR_POSITIVE],
    ['HER2 (low)', 'her2', HER2_LOW],
    ['HER2: low', 'her2', HER2_LOW],
    ['ER low positive', 'er', RECEPTOR_POSITIVE_LOW],
    ['PR+ with high-expression', 'pr', RECEPTOR_POSITIVE_HIGH],
    ['Positive with high expression', 'er', RECEPTOR_POSITIVE_HIGH],
    ['Indeterminate', 'her2', RECEPTOR_EQUIVOCAL],
  ] as const)('normalizes closed-vocabulary %s for %s', (value, kind, expected) => {
    expect(normalizeReceptorStatus(value, kind)).toBe(expected);
  });

  it.each([
    // Free-text prose from the issue body.
    ['Estrogen receptor positive tumor', 'er'],
    ['Estrogen receptor negative neoplasm', 'er'],
    ['Progesterone receptor positive tumor', 'pr'],
    ['Progesterone receptor negative neoplasm', 'pr'],
    ['Human epidermal growth factor 2 positive carcinoma of breast', 'her2'],
    ['Estrogen_receptor_positive_tumor', 'er'],
    ['ER+ (5%) with low expression', 'er'],
    ['ER (IHC) low positive', 'er'],
    ['ER positive with low expression (H-score 200)', 'er'],
    ['ER positive, low expression (SP1)', 'er'],
    ['ER positive with low expression seen in tumor', 'er'],
    ['ER-low positive (5% of nuclei)', 'er'],
    ['ER weakly positive', 'er'],
    ['ER report positive', 'er'],
    ['ER (SP1) positive', 'er'],
    ['Estrogen receptor positive tumor with low expression', 'er'],
    ['ER positive invasive carcinoma with high expression', 'er'],
    ['ER+, Ki-67 high expression', 'er'],
    ['Positive for ER, PD-L1 negative', 'er'],
    ['Low positive for PR, Ki-67 high expression', 'pr'],
    ['PD-L1 negative, equivocal for estrogen receptor', 'er'],
    // Foreign-biomarker qualifiers and clauses.
    ['ER positive, Ki-67 high expression', 'er'],
    ['ER positive, high expression of Ki-67', 'er'],
    ['ER positive, Ki-67 positive and high expression', 'er'],
    ['ER+ with low expression of Ki-67', 'er'],
    ['ER+ with low-expression of Ki-67', 'er'],
    ['ER positive, Ki-67 +/-', 'er'],
    ['ER positive, PD-L1 +/-', 'er'],
    ['ER negative, TTF-1 positive', 'er'],
    ['ER positive, TTF-1 negative', 'er'],
    ['ER negative, PAX-8 positive', 'er'],
    ['ER negative, GCDFP-15 positive', 'er'],
    ['ER negative, CA-125 positive', 'er'],
    // Not tested, conflicting and mixed-sign reports.
    ['Estrogen receptor not tested, PD-L1 negative', 'er'],
    ['Estrogen receptor not tested, PD-L1: TPS 10%, positive', 'er'],
    ['ER not tested with positive staining for PD-L1', 'er'],
    ['ER positive in primary, negative in metastasis', 'er'],
    ['ER negative vs. positive', 'er'],
    ['ER +/-', 'er'],
    ['ER+/-', 'er'],
    ['ER+-', 'er'],
    ['ER+ -', 'er'],
    ['HER2+-', 'her2'],
    ['ER--positive', 'er'],
    ['ER -- positive', 'er'],
    ['HER2- -', 'her2'],
    ['Node-positive breast cancer (ER unknown)', 'er'],
    ['Negative margins (ER not tested)', 'er'],
    ['ER clone SP1 positive', 'er'],
    ['ER positive in block A1, negative in block B1', 'er'],
    ['ER + in primary, negative in metastasis', 'er'],
    ['ER (IHC, SP1) positive', 'er'],
    ['ER (SP1/SP2) positive', 'er'],
    // Mutation/fusion statements.
    ['ESR1 mutation positive', 'er'],
    ['ESR1 mutant positive', 'er'],
    ['ERBB2 mutation negative', 'her2'],
    ['ERBB2 fused positive', 'her2'],
    // Negated / absent staining reports.
    ['No positive staining for ER', 'er'],
    ['Not positive for ER', 'er'],
    ['ER not positive', 'er'],
    ['ER (not positive)', 'er'],
    ['ER: (no positive staining)', 'er'],
    ['ER no positive staining', 'er'],
    ['ER positive staining absent', 'er'],
    ['ER positive staining is absent', 'er'],
    ['ER positive staining not detected', 'er'],
    ['Absent positive staining for ER', 'er'],
    ['Positive control only, no staining for ER', 'er'],
    // Confirming qualifier prose.
    ['PR negative (no nuclear staining)', 'pr'],
    ['PR negative, no nuclear staining', 'pr'],
    ['ER negative with no staining', 'er'],
    ['ER positive, no stromal staining', 'er'],
    ['Negative (no staining) for ER', 'er'],
    // Unrelated negations in the report.
    ['No lymphovascular invasion ER positive', 'er'],
    ['No lymphovascular invasion, ER positive', 'er'],
    ['Invasive carcinoma of no special type ER positive', 'er'],
    ['No residual disease ER positive', 'er'],
    // Assay controls / pending reports.
    ['Negative control for HER2', 'her2'],
    ['HER2 amplification pending (negative control passed)', 'her2'],
    ['Strongly positive (control only) for ER', 'er'],
    // Free-text or qualifier-bearing variants outside the exact vocabulary.
    ['HER2 positive (see below)', 'her2'],
    ['HER2 positive, low grade tumor', 'her2'],
    ['HER2 (low-grade tumor) positive', 'her2'],
    ['HER2 positive (low confidence)', 'her2'],
    ['HER2 low-grade tumor positive', 'her2'],
    ['HER2 low (1+)', 'her2'],
    ['HER2-low (IHC 1+)', 'her2'],
    ['ER positive, low-grade tumor', 'er'],
    ['ER positive low grade tumor', 'er'],
    ['ER positive high grade tumor', 'er'],
    ['Positive with low expression (IHC 10%)', 'er'],
    ['ER positive, low expression', 'er'],
    ['ER positive (IHC 90%, +/- background staining)', 'er'],
    ['HER2/neu \u2014 positive (IHC 3+)', 'her2'],
    ['ER: No positive staining for ER', 'er'],
    ['ER- / ER+ with high expression', 'er'],
    ['ER unknown, HER-2 negative', 'er'],
    ['ER negative, PgR positive', 'er'],
    ['ER- (positive control present)', 'er'],
    ['ER +\u2212 (low expression)', 'er'],
    ['HER2/neu+ negative', 'her2'],
    ['HER2/neu- positive', 'her2'],
    // Question-marked results state uncertainty instead of a definite answer.
    ['Estrogen receptor negative?', 'er'],
    ['ER -?', 'er'],
    ['HER2 -?', 'her2'],
    ['ER positive?', 'er'],
    ['ER positive?!', 'er'],
    ['ER positive?.', 'er'],
    ['(ER positive)?!', 'er'],
  ] as const)('preserves out-of-vocabulary %s for %s title-cased', (value, kind) => {
    const actual = normalizeReceptorStatus(value, kind);
    expect(actual).toBe(expectedTitleCase(value));
    if (value === 'Estrogen_receptor_positive_tumor') {
      expect(actual).toBe('Estrogen_Receptor_Positive_Tumor');
    }
    if (value === 'ER positive in block A1, negative in block B1') {
      expect(actual).toBe('Er Positive In Block A1, Negative In Block B1');
    }
    expect(actual).not.toBe(RECEPTOR_POSITIVE);
    expect(actual).not.toBe(RECEPTOR_NEGATIVE);
    expect(actual).not.toBe(RECEPTOR_POSITIVE_LOW);
    expect(actual).not.toBe(RECEPTOR_POSITIVE_HIGH);
    expect(actual).not.toBe(HER2_LOW);
    expect(actual).not.toBe(RECEPTOR_EQUIVOCAL);
    expect(actual).not.toBe(RECEPTOR_UNKNOWN);
  });

  it('mirrors Python str.title() for preserved boundaries and Unicode', () => {
    expect(normalizeReceptorStatus('Estrogen_receptor_positive_tumor', 'er'))
      .toBe('Estrogen_Receptor_Positive_Tumor');
    expect(normalizeReceptorStatus('ER2positive', 'er')).toBe('Er2Positive');
    expect(normalizeReceptorStatus('ß-test', 'er')).toBe('Ss-Test');
    expect(normalizeReceptorStatus('ǳabc', 'er')).toBe('ǲabc');
    expect(normalizeReceptorStatus('ER: დადებითი', 'er')).toBe('Er: დადებითი');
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
    ['ER+ with low expression / ER-', 'er'],
    ['ER- positive', 'er'],
    ['ER- / ER+ with high expression', 'er'],
    ['ER unknown, HER-2 negative', 'er'],
    ['ER negative, PgR positive', 'er'],
    ['ER positive, HER2/neu negative', 'pr'],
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
});

describe('legacyPreContractHrStatus', () => {
  it.each([
    ['ER positive?', RECEPTOR_NEGATIVE, 'HR+'],
    ['Estrogen receptor positive tumor', RECEPTOR_NEGATIVE, null],
    ['ER positive with low expression seen in tumor', RECEPTOR_NEGATIVE,
      'HR+ with low expression'],
  ] as const)('derives pre-contract %s / %s -> %s', (er, pr, expected) => {
    expect(legacyPreContractHrStatus(er, pr)).toBe(expected);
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
    ['No positive staining for ER', RECEPTOR_NEGATIVE, null],
    ['ER+-', RECEPTOR_NEGATIVE, null],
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
    ['ESR1 mutation positive', RECEPTOR_NEGATIVE, 'ERBB2 mutation negative', null],
    ['No positive staining for ER', 'No positive staining for PR',
      'Negative control for HER2', null],
    ['ER+-', RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, null],
    [RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, 'HER2+-', null],
    ['ER -?', RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, null],
    [RECEPTOR_NEGATIVE, RECEPTOR_NEGATIVE, 'HER2 -?', null],
  ])('derives %s / %s / %s -> %s', (er, pr, her2, expected) => {
    expect(deriveTnbcStatus(er, pr, her2)).toBe(expected);
  });
});
