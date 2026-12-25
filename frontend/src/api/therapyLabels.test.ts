import { describe, expect, it } from 'vitest';
import { intentLabel, mrdStatusLabel, valueLabel } from './therapyLabels';

describe('therapy line wording (#2613)', () => {
  it.each([
    ['DEFINITIVE_LOCAL', 'Definitive local'],
    ['ADJUVANT', 'Adjuvant'],
    ['METASTATIC_DISEASE_CONTROL', 'Metastatic disease control'],
    ['PALLIATIVE_SYMPTOM', 'Palliative or symptom control'],
    ['adjuvant', 'Adjuvant'],
  ])('maps %s to %s', (token, expected) => {
    expect(intentLabel(token)).toBe(expected);
  });

  it('humanises an underscore-joined token the table does not know', () => {
    expect(intentLabel('SOME_NEW_CODE')).toBe('Some new code');
    expect(valueLabel('PARTIAL_RESPONSE')).toBe('Partial response');
  });

  it('never rewrites the catalog’s clinical shorthand (#2634 review)', () => {
    // "Cr" reads like creatinine, and a hyphen is part of the code.
    for (const code of ['CR', 'sCR', 'VGPR', 'PR', 'MR', 'SD', 'PD']) {
      expect(valueLabel(code)).toBe(code);
    }
    expect(valueLabel('COVID-19')).toBe('COVID-19');
    expect(valueLabel('G-CSF')).toBe('G-CSF');
    expect(valueLabel('ALL')).toBe('ALL');
  });

  it('names the closed per-line MRD status domain and passes unknown legacy text through', () => {
    expect(mrdStatusLabel('negative')).toBe('Negative');
    expect(mrdStatusLabel('positive')).toBe('Positive');
    expect(mrdStatusLabel('')).toBeNull();
    expect(mrdStatusLabel(null)).toBeNull();
    expect(mrdStatusLabel('indeterminate')).toBe('indeterminate');
  });

  it('leaves already-written wording alone and renders nothing for absent values', () => {
    expect(intentLabel('Curative')).toBe('Curative');
    expect(intentLabel('Palliative')).toBe('Palliative');
    expect(intentLabel(null)).toBeNull();
    expect(intentLabel('  ')).toBeNull();
    expect(valueLabel(undefined)).toBeNull();
  });
});
