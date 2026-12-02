import { renderHook, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockPatch = vi.fn();
vi.mock('@/api/axios', () => ({
  default: {
    get: (...a: unknown[]) => mockGet(...a),
    post: (...a: unknown[]) => mockPost(...a),
    patch: (...a: unknown[]) => mockPatch(...a),
  },
}));

import {
  useCategoryObjects, useAllDiseaseMappings, __resetDiseaseCategoryCaches,
} from './useDiseaseCategories';

beforeEach(() => {
  vi.clearAllMocks();
  __resetDiseaseCategoryCaches();
});

describe('useCategoryObjects', () => {
  it('refetches on a later mount so a category added meanwhile is listed (#3034)', async () => {
    mockGet.mockResolvedValueOnce({ data: [{ value: 'MM', label: 'Multiple Myeloma' }] });
    const first = renderHook(() => useCategoryObjects());
    await waitFor(() => expect(first.result.current.categories).toHaveLength(1));
    first.unmount();

    mockGet.mockResolvedValueOnce({
      data: [{ value: 'MM', label: 'Multiple Myeloma' }, { value: 'LEU', label: 'Leukemia' }],
    });
    const second = renderHook(() => useCategoryObjects());
    await waitFor(() => expect(second.result.current.categories).toHaveLength(2));
    expect(second.result.current.categories.map((c) => c.value)).toContain('LEU');
  });
});

describe('useAllDiseaseMappings.saveDiseaseMapping', () => {
  it('creates a mapping for an unmapped disease', async () => {
    mockGet.mockResolvedValue({ data: [] });
    mockPost.mockResolvedValue({ data: { id: 5, disease_name: 'AML', category: 'LEU' } });
    const { result } = renderHook(() => useAllDiseaseMappings());
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => { await result.current.saveDiseaseMapping(' AML ', 'LEU'); });
    expect(mockPost).toHaveBeenCalledWith('/v1/disease-category-mappings/', { disease_name: 'AML', category: 'LEU' });
    expect(result.current.categoryForDisease('aml')).toBe('LEU');
  });

  it('re-points an existing mapping with PATCH', async () => {
    mockGet.mockResolvedValue({ data: [{ id: 9, disease_name: 'AML', category: 'Other' }] });
    mockPatch.mockResolvedValue({ data: { id: 9, disease_name: 'AML', category: 'LEU' } });
    const { result } = renderHook(() => useAllDiseaseMappings());
    await waitFor(() => expect(result.current.categoryForDisease('AML')).toBe('Other'));
    await act(async () => { await result.current.saveDiseaseMapping('AML', 'LEU'); });
    expect(mockPatch).toHaveBeenCalledWith('/v1/disease-category-mappings/9/', { category: 'LEU' });
    expect(result.current.categoryForDisease('AML')).toBe('LEU');
  });
});
