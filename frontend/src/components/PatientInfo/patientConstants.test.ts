import { describe, expect, it } from 'vitest';
import { REFRACTORY_STATUS_OPTIONS } from './patientConstants';

describe('REFRACTORY_STATUS_OPTIONS', () => {
  it('offers the current refractory statuses without the retired Multi-Refractory', () => {
    expect(REFRACTORY_STATUS_OPTIONS).toEqual([
      'Unknown',
      'Not Refractory',
      'Primary Refractory',
      'Secondary Refractory',
    ]);
    expect(REFRACTORY_STATUS_OPTIONS).not.toContain('Multi-Refractory');
  });
});
