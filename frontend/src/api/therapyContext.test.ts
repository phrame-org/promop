import { describe, expect, it } from 'vitest';

import { diseaseToDiseaseCode } from './therapyContext';

describe('diseaseToDiseaseCode', () => {
  it('resolves the catalog-backed diagnoses exactly', () => {
    expect(diseaseToDiseaseCode('Multiple Myeloma')).toBe('C3242');
    expect(diseaseToDiseaseCode('multiple myeloma')).toBe('C3242');
    expect(diseaseToDiseaseCode('C3242')).toBe('C3242');
    expect(diseaseToDiseaseCode('Follicular Lymphoma')).toBe('C3209');
    expect(diseaseToDiseaseCode('Breast Cancer')).toBe('C9335');
    expect(diseaseToDiseaseCode('CLL')).toBe('C2987');
    expect(diseaseToDiseaseCode('Mantle Cell Lymphoma')).toBe('MCL');
    expect(diseaseToDiseaseCode('Diffuse large B-cell lymphoma')).toBe('DLBCL');
  });

  it('does not promote a subtype to its parent (#3098)', () => {
    for (const disease of [
      'Smoldering Multiple Myeloma',
      'Plasma Cell Leukemia',
      'Follicular Large B-Cell Lymphoma',
      'Monoclonal B-Cell Lymphocytosis, CLL-Type',
    ]) {
      expect(diseaseToDiseaseCode(disease, 'myeloma')).toBeUndefined();
    }
  });

  it('takes the server-resolved catalog code first', () => {
    expect(diseaseToDiseaseCode('Carcinoma of breast', 'other', 'C9335'))
      .toBe('C9335');
    expect(diseaseToDiseaseCode('Smoldering Multiple Myeloma', 'myeloma', null))
      .toBeUndefined();
    // An absent server value still resolves the six exact spellings.
    expect(diseaseToDiseaseCode('Multiple Myeloma', 'other', null))
      .toBe('C3242');
    // The code belongs to the diagnosis it resolved; an edited disease must
    // not inherit the previous one's catalog.
    expect(diseaseToDiseaseCode(
      'Smoldering Multiple Myeloma', 'other', 'C3242', 'Multiple Myeloma'))
      .toBeUndefined();
    expect(diseaseToDiseaseCode(
      'Multiple Myeloma', 'other', 'C3242', 'Multiple Myeloma')).toBe('C3242');
  });

  it('uses the disease type only when no diagnosis is named', () => {
    expect(diseaseToDiseaseCode(undefined, 'myeloma')).toBe('C3242');
    expect(diseaseToDiseaseCode('', 'cll')).toBe('C2987');
    expect(diseaseToDiseaseCode(null, 'breast')).toBe('C9335');
    expect(diseaseToDiseaseCode(undefined, 'other')).toBeUndefined();
    // An object literal's prototype keys are not diseases.
    expect(diseaseToDiseaseCode('constructor')).toBeUndefined();
    expect(diseaseToDiseaseCode('__proto__')).toBeUndefined();
  });
});
