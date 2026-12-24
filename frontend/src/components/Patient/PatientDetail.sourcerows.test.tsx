/**
 * A field's source rows on the patient page (#3081): offered only to a reader
 * who has the OMOP tab, and its "Open in OMOP" switches to that tab.
 */
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach } from 'vitest';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { PatientDetailRoute } from './PatientDetail';
import Field from '@/components/PatientInfo/Field';
import { __resetWritableFieldsCache } from '@/hooks/useWritableFields';
import { __resetDiseaseCategoryCaches } from '@/hooks/useDiseaseCategories';
import type { User } from '@/hooks/useAuth';

vi.mock('@/api/axios', () => ({
  default: { get: vi.fn(), patch: vi.fn(), post: vi.fn(), delete: vi.fn() },
}));
vi.mock('@/hooks/useVocabulary', () => ({
  useVocabulary: () => ({ options: [], source: null, loading: false }),
}));
vi.mock('@/components/PatientInfo/tabs/GeneralTab', () => ({
  default: () => <Field label="Weight" name="weight" type="number" value={70} onChange={() => {}} />,
}));
vi.mock('./PatientOmopTab', () => ({
  default: ({ focus }: { focus?: unknown }) => <div data-testid="omop-tab">{JSON.stringify(focus ?? null)}</div>,
}));

import api from '@/api/axios';

const get = api.get as ReturnType<typeof vi.fn>;
const STAFF = { id: 1, sub: 's', email: 's@example.org', name: 'Staff', is_staff: true } as User;
const DOCTOR = { id: 2, sub: 'd', email: 'd@example.org', name: 'Doctor' } as User;
const focus = { table: 'measurements', concept_id: 3, source_value: '29463-7', wearable: false };

beforeEach(() => {
  vi.clearAllMocks();
  __resetWritableFieldsCache();
  __resetDiseaseCategoryCaches();
  get.mockImplementation((url: string) => {
    if (url.includes('source-row-fields')) return Promise.resolve({ data: { fields: ['weight'] } });
    if (url.includes('field-provenance')) {
      return Promise.resolve({ data: {
        field: 'weight', description: '', selection_status: 'identified', pending_edit: false, total_rows: 1,
        source_rows: [{ table: 'Measurement', id: 5, concept_id: 3, concept_name: 'Body weight',
          value: 70, unit: 'kg', date: '2025-01-01', selected: true, focus }],
      } });
    }
    if (url.includes('writable-fields')) return Promise.resolve({ data: {} });
    if (url.includes('/v1/patient-records/101/')) {
      return Promise.resolve({ data: { patient_info: { person_id: 101, patient_name: 'Ada Lovelace' }, user: null } });
    }
    return Promise.resolve({ data: [] });
  });
});

async function renderPatient(user: User) {
  render(
    <MemoryRouter initialEntries={['/patient/101']}>
      <Routes>
        <Route path="/patient/:personId" element={<PatientDetailRoute user={user} />} />
      </Routes>
    </MemoryRouter>,
  );
  await screen.findByText('Ada Lovelace');
}

describe('PatientDetail source rows', () => {
  it('lets a reader with the OMOP tab go from a value to its group there', async () => {
    await renderPatient(STAFF);
    fireEvent.click(await screen.findByRole('button', { name: 'Source rows for Weight' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Open Measurement row 5 in the OMOP tab' }));

    expect(JSON.parse((await screen.findByTestId('omop-tab')).textContent ?? 'null')).toMatchObject(focus);
  });

  it('offers nothing, and asks nothing, without OMOP view', async () => {
    await renderPatient(DOCTOR);
    await waitFor(() => expect(get).toHaveBeenCalled());

    expect(screen.queryByRole('button', { name: /source rows/i })).not.toBeInTheDocument();
    expect(get.mock.calls.some(([url]) => String(url).includes('source-row-fields'))).toBe(false);
  });
});
