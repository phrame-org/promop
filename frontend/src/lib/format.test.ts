import { describe, expect, it } from 'vitest';
import { fmtNum } from './format';

describe('fmtNum', () => {
  it('rounds an ordinary measurement to two decimals', () => {
    expect(fmtNum(96.71499999999999)).toBe('96.71');
    expect(fmtNum(14)).toBe('14');
    expect(fmtNum(13.5)).toBe('13.5');
    expect(fmtNum('52.385')).toBe('52.38');
    expect(fmtNum(0)).toBe('0');
  });

  it('keeps a small nonzero measurement visible instead of printing zero', () => {
    // A free-light-chain ratio of 0.004 is a result, not an absence (#2612);
    // facts store Decimal(15, 5), so the value is shown at that precision.
    expect(fmtNum(0.004)).toBe('0.004');
    expect(fmtNum(-0.004)).toBe('-0.004');
    expect(fmtNum(0.0004)).toBe('0.0004');
    expect(fmtNum('0.004')).toBe('0.004');
  });

  it('leaves a non-numeric value as it came', () => {
    expect(fmtNum('n/a')).toBe('n/a');
  });
});
