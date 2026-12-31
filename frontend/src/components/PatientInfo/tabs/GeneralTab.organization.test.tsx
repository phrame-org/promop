import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { vi, describe, it, expect } from 'vitest';
import GeneralTab from './GeneralTab';

const mockGet = vi.fn();
const mockPatch = vi.fn();
vi.mock('@/api/axios', () => ({
  default: { get: (...a: unknown[]) => mockGet(...a), post: vi.fn(), patch: (...a: unknown[]) => mockPatch(...a) },
}));
vi.mock('@/hooks/useVocabulary', () => ({ useVocabulary: () => ({ options: [], source: null, loading: false }) }));
vi.mock('@/hooks/useDiseaseCategories', () => ({
  useCategoryObjects: () => ({ categories: [], loading: false }),
  useAllDiseaseMappings: () => ({
    categoryForDisease: () => null, diseasesByCategory: {}, saveDiseaseMapping: vi.fn(), loading: false,
  }),
}));
vi.mock('@/hooks/useAuth', () => ({ useAuth: () => ({ currentUser: null }) }));

const props = {
  formData: { person_id: 7 }, onChange: vi.fn(), editedName: 'A B',
  onNameChange: vi.fn(), onZipcodeChange: vi.fn(),
};

describe('GeneralTab organization', () => {
  it('shows the record organization and assigns another', async () => {
    mockGet.mockImplementation((url: string) => url.endsWith('/organization/')
      ? Promise.resolve({ data: {
          organization: { id: 1, slug: 'a', name: 'Org A' },
          options: [{ id: 1, slug: 'a', name: 'Org A' }, { id: 2, slug: 'b', name: 'Org B' }],
        } })
      : Promise.resolve({ data: {} }));
    mockPatch.mockResolvedValue({ data: { organization: { id: 2, slug: 'b', name: 'Org B' } } });
    render(<GeneralTab {...props} />);
    const select = await screen.findByLabelText('Organization') as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe('a'));
    fireEvent.change(select, { target: { value: 'b' } });
    await waitFor(() => expect(mockPatch).toHaveBeenCalledWith('/v1/patient-records/7/organization/', { organization: 'b' }));
    await waitFor(() => expect(select.value).toBe('b'));
  });

  it('is not offered in patient mode', () => {
    render(<GeneralTab {...props} patientMode />);
    expect(screen.queryByLabelText('Organization')).toBeNull();
  });
});
