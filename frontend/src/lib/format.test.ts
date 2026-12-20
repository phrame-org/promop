import { describe, expect, it } from 'vitest';
import { fmtNum, formatAxisTick, hasNumericValue, labValueText } from './format';

describe('fmtNum', () => {
  it('rounds an ordinary measurement to two decimals', () => {
    expect(fmtNum(96.71499999999999)).toBe('96.71');
    expect(fmtNum(14)).toBe('14');
    expect(fmtNum(13.5)).toBe('13.5');
    expect(fmtNum(0)).toBe('0');
  });

  it('rounds a tie by the stored binary value, on both sides', () => {
    // Every Labs surface has rounded this way; the pair keeps the asymmetry
    // visible instead of hiding it behind one example (#2612 review).
    expect(fmtNum('52.385')).toBe('52.38');
    expect(fmtNum('67.385')).toBe('67.39');
  });

  it('keeps a small nonzero measurement visible instead of printing zero', () => {
    // A free-light-chain ratio of 0.004 is a result, not an absence (#2612);
    // facts store Decimal(15, 5), so the value is shown at that precision.
    expect(fmtNum(0.004)).toBe('0.004');
    expect(fmtNum(-0.004)).toBe('-0.004');
    expect(fmtNum(0.0004)).toBe('0.0004');
    expect(fmtNum('0.00400')).toBe('0.004');
  });

  it('leaves a non-numeric value as it came', () => {
    expect(fmtNum('n/a')).toBe('n/a');
    expect(fmtNum('')).toBe('');
  });
});

describe('labValueText', () => {
  it('formats the wire shapes DRF sends', () => {
    expect(labValueText('96.71500', null)).toBe('96.72');
    expect(labValueText('0.00400', null)).toBe('0.004');
    expect(labValueText(96.71499999999999, null)).toBe('96.71');
  });

  it('does not turn a blank decimal into zero', () => {
    // A null Decimal arrives as ""; it must not beat a textual answer.
    expect(labValueText('', 'Never smoker')).toBe('Never smoker');
    expect(labValueText(null, 'positive')).toBe('positive');
    expect(labValueText('', null)).toBe('\u2014');
  });
});

describe('hasNumericValue', () => {
  it('treats null, blank and non-numbers as absent', () => {
    expect(hasNumericValue(null)).toBe(false);
    expect(hasNumericValue('')).toBe(false);
    expect(hasNumericValue('  ')).toBe(false);
    expect(hasNumericValue('n/a')).toBe(false);
    expect(hasNumericValue('0')).toBe(true);
    expect(hasNumericValue(0)).toBe(true);
  });
});

describe('formatAxisTick', () => {
  it('removes binary noise from a tight axis without merging ticks', () => {
    expect(formatAxisTick(96.71499999999999)).toBe('96.715');
    expect(formatAxisTick(96.7148)).toBe('96.7148');
    // Adjacent ticks at the stored five-decimal precision stay distinct.
    expect(formatAxisTick(96.71482)).toBe('96.71482');
    expect(formatAxisTick(10)).toBe('10');
    expect(formatAxisTick(Number.NaN)).toBe('');
  });
});
