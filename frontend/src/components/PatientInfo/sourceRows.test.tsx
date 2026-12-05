import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import api from '@/api/axios';
import { useSourceRowFields } from '@/components/PatientInfo/sourceRows';

vi.mock('@/api/axios', () => ({ default: { get: vi.fn() } }));
const get = vi.mocked(api.get);

beforeEach(() => {
  get.mockReset();
  get.mockResolvedValue({ data: { fields: ['weight'] } });
});

describe('useSourceRowFields', () => {
  it('asks nothing for someone who may not view OMOP data', () => {
    const { result } = renderHook(() => useSourceRowFields('7', false));
    expect(result.current.size).toBe(0);
    expect(get).not.toHaveBeenCalled();
  });

  it('reads the field list once for the page', async () => {
    const { result, rerender } = renderHook(() => useSourceRowFields('7', true));
    await waitFor(() => expect(result.current.has('weight')).toBe(true));
    rerender();
    expect(get).toHaveBeenCalledTimes(1);
    expect(get).toHaveBeenCalledWith('/v1/patient-records/7/source-row-fields/');
  });

  it('offers nothing when the read fails', async () => {
    get.mockRejectedValue(new Error('403'));
    const { result } = renderHook(() => useSourceRowFields('7', true));
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(result.current.size).toBe(0);
  });
});
