import { describe, expect, it } from 'vitest';
import { displayUnitLabel, labelNamesUnit } from './unitPresentation';

describe('unit presentation (#2610)', () => {
  it.each([
    ['mm[Hg]', 'mmHg'],
    ['10*3/uL', '10³/µL'],
    ['10*6/uL', '10⁶/µL'],
    ['10*9/L', '10⁹/L'],
    ['10*12/L', '10¹²/L'],
    ['mL/min/1.73m2', 'mL/min/1.73m²'],
    ['mm/h', 'mm/hr'],
    ['g/dL', 'g/dL'],
  ])('shows %s as %s', (stored, shown) => {
    expect(displayUnitLabel(stored)).toBe(shown);
  });

  it('keeps the shared per-minute code neutral (#3140)', () => {
    // The seeds file breaths/min, steps/min and beats/min under one code.
    expect(displayUnitLabel('/min')).toBe('/min');
    expect(displayUnitLabel('/min', '9279-1')).toBe('/min');
  });

  it.each([
    ['8867-4'], // Heart rate
    ['40443-4'], // Heart rate --resting
    ['phrame-wear-walk-hr'], // Walking heart rate average
  ])('spells a heart rate concept %s as bpm (#3140)', (code) => {
    expect(displayUnitLabel('/min', code)).toBe('bpm');
  });

  it('leaves an explicit bpm alone, whatever the concept', () => {
    expect(displayUnitLabel('bpm')).toBe('bpm');
    expect(displayUnitLabel('bpm', '9279-1')).toBe('bpm');
  });

  it('spells the patient-form heart-rate unit as bpm (#3140)', () => {
    // A hand-entered heart rate is stored with this non-UCUM spelling.
    expect(displayUnitLabel('{beats}/min')).toBe('bpm');
    expect(displayUnitLabel('{beats}/min', '8867-4')).toBe('bpm');
  });

  it('has nothing to show for a placeholder or an empty unit', () => {
    expect(displayUnitLabel('{score}')).toBeNull();
    expect(displayUnitLabel('')).toBeNull();
    expect(displayUnitLabel(null)).toBeNull();
  });

  it.each([
    ['Systolic Blood Pressure (mmHg)', 'mm[Hg]', true],
    ['Average Sleep Hours per Night', 'h', true],
    ['Weight (kg)', 'kg', true],
    ['Weight (kg) (self-reported)', 'kg', true],
    ['Weight', 'kg', false],
    ['Stress Level', 's', false],
    ['COVID-19 severity', 'h', false],
    // A heart-rate label's bpm is the same stored code, so the label is kept
    // rather than rewritten as the neutral code (#3140).
    ['Heart Rate (bpm)', '/min', true],
    ['Respiratory Rate (breaths/min)', '/min', true],
    ['Steps', '/min', false],
    ['Heart Rate (bpm)', '{beats}/min', true],
  ])('label %s with unit %s names it: %s', (label, unit, expected) => {
    expect(labelNamesUnit(label, unit)).toBe(expected);
  });
});
