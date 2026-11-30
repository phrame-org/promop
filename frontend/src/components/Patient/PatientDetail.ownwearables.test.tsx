/** A patient sees her own 30-day wearable values and can chart them. */
import { render, screen, fireEvent, within } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import PatientDetail from './PatientDetail';
import { __resetWritableFieldsCache } from '@/hooks/useWritableFields';
import { __resetDiseaseCategoryCaches } from '@/hooks/useDiseaseCategories';
import type { User } from '@/hooks/useAuth';

vi.mock('@/api/axios', () => ({
  default: { get: vi.fn(), patch: vi.fn(), post: vi.fn(), delete: vi.fn() },
}));
vi.mock('@/hooks/useVocabulary', () => ({
  useVocabulary: () => ({ options: [], source: null, loading: false }),
}));
vi.mock('@/components/PatientInfo/tabs/GeneralTab', () => ({ default: () => <div>general fields</div> }));

import api from '@/api/axios';

const PATIENT = { id: 5, sub: 'p', email: 'p@example.org', name: 'Lisa', is_patient: true, person_id: 101 } as User;

beforeEach(() => {
  vi.clearAllMocks();
  __resetWritableFieldsCache();
  __resetDiseaseCategoryCaches();
  (api.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
    if (url.includes('wearable-metric')) {
      return Promise.resolve({ data: { field: 'median_daily_steps_30d', label: 'Steps', statistic: 'sum',
        aggregate: 'x', window: null, days: [], recency_cutoff: null, truncated: false, groups: null } });
    }
    if (url.includes('writable-fields')) return Promise.resolve({ data: {} });
    if (url.includes('/v1/patient-records/101/')) {
      return Promise.resolve({ data: {
        patient_info: { person_id: 101, patient_name: 'Lisa Blum', median_daily_steps_30d: 6051,
          wearable_last_sync_at: '2026-11-29T00:00:00Z' },
        user: null,
      } });
    }
    return Promise.resolve({ data: [] });
  });
});

describe('a patient and her own wearable values', () => {
  it('shows the value and offers the chart', async () => {
    render(<MemoryRouter><PatientDetail personIdOverride="101" patientMode user={PATIENT} onLogout={() => {}} /></MemoryRouter>);
    await screen.findAllByText(/Lisa/);
    fireEvent.click(within(await screen.findByRole('navigation', { name: 'Patient info tabs' }))
      .getByRole('button', { name: /wearable/i }));
    await screen.findByText(/Data Coverage/);
    expect(await screen.findByDisplayValue(/6,?051/)).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: /chart median daily steps/i })).toBeInTheDocument();
  });
});
