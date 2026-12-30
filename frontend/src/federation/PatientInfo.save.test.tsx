/**
 * PatientRecord-first writes in the federated view.
 *
 * All edits go through the PatientRecord PATCH. The backend handles OMOP
 * projection for fields with approved mappings. Profile fields (person target)
 * go to the persons endpoint.
 */
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach, afterEach } from 'vitest';
import type { AxiosInstance } from 'axios';
import { QueryClient } from '@tanstack/react-query';
import PatientInfo from './PatientInfo';
import { patientFormForClient } from './patientFormRuntime';
import { __resetWritableFieldsCache } from '@/hooks/useWritableFields';
import { resetClinicalTransport } from '@/api/clinicalTransport';

vi.mock('@/hooks/useVocabulary', () => ({
  useVocabulary: () => ({ options: [], source: null, loading: false }),
}));

vi.mock('@/hooks/useLabMeasurements', () => ({
  useLabMeasurements: vi.fn(() => ({ grouped: new Map(), isLoading: false })),
}));

const DESCRIPTORS = {
  email: { kind: 'direct', writable: true, target: 'patient_record', control: 'email' },
  preexisting_conditions: { kind: 'direct', writable: true, target: 'patient_record' },
  anc_thousand_per_ul: {
    kind: 'direct', writable: true, target: 'patient_record',
    value_kind: 'number',
    projection: {
      omop_table: 'measurement', concept_id: 3013650, code: '751-8',
      type_concept_id: 32856, source_value: '751-8',
    },
  },
  absolute_neutrophile_count: {
    kind: 'alias', writable: false, canonical: 'anc_thousand_per_ul',
    reason: 'Mirrors anc_thousand_per_ul; edit that field instead.',
  },
};

const PATIENT_INFO = {
  no_pre_existing_conditions: true,
  preexisting_conditions: [],
  person_id: 261,
  anc_thousand_per_ul: 3.1,
  absolute_neutrophile_count: '3.10',
  id: 7,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  derivation_version: 1,
  email: 'howell@example.org',
};

let client: AxiosInstance;
let qc: QueryClient;

/** Every request the host client sees, so a test can assert on the ones the
 *  component chose to make rather than on a single mocked method. */
let posts: Array<[string, unknown]>;
let patches: Array<[string, unknown]>;

beforeEach(() => {
  vi.clearAllMocks();
  __resetWritableFieldsCache();
  resetClinicalTransport();
  posts = [];
  patches = [];

  qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  client = {
    get: vi.fn((url: string) => {
      if (url.includes('writable-fields')) return Promise.resolve({ data: DESCRIPTORS });
      if (url.includes('/patient-info/me/')) {
        return Promise.resolve({
          data: {
            patient_info: { ...PATIENT_INFO },
            user: { name: 'Alishia Howell', email: 'howell@example.org' },
            patient_name: 'Alishia Tawny Howell',
          },
        });
      }
      // measurement lookup during supersede
      return Promise.resolve({ data: [] });
    }),
    post: vi.fn((url: string, body: unknown) => {
      posts.push([url, body]);
      return Promise.resolve({ data: { measurement_id: 1 } });
    }),
    patch: vi.fn((url: string, body: unknown) => {
      patches.push([url, body]);
      // The /me/ PATCH returns the same wrapped shape as GET: the full record
      // under patient_info plus the display name at the top level.
      const merged = { ...PATIENT_INFO, ...(body as Record<string, unknown>) };
      return Promise.resolve({
        data: {
          patient_info: merged,
          patient_name: 'Alishia Tawny Howell',
          write: { applied: Object.keys(body as Record<string, unknown>), rejected: {} },
        },
      });
    }),
  } as unknown as AxiosInstance;
});

afterEach(() => {
  vi.useRealTimers();
  resetClinicalTransport();
  window.history.replaceState({}, '', '/');
});

async function renderAndLoad() {
  render(
    <PatientInfo apiClient={client} apiBasePath="/api" queryClient={qc} />,
  );
  await waitFor(() => expect(screen.getByText('Labs')).toBeInTheDocument());
}

async function openLabsTab() {
  fireEvent.click(screen.getByRole('button', { name: 'Labs' }));
  await waitFor(() => expect(screen.getByDisplayValue('3.1')).toBeInTheDocument());
}

async function editAndSave(displayValue: string, next: string) {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  fireEvent.change(screen.getByDisplayValue(displayValue), { target: { value: next } });
  await act(async () => { await vi.advanceTimersByTimeAsync(500); });
}

describe('federated PatientInfo save', () => {
  it('notifies the host once when it passes a new callback while a batch is pending', async () => {
    const first = vi.fn();
    const second = vi.fn();
    const view = render(<PatientInfo apiClient={client} apiBasePath="/api" queryClient={qc}
      onPatientUpdated={first} />);
    await waitFor(() => expect(screen.getByText('Labs')).toBeInTheDocument());
    const store = patientFormForClient(client, '/api');

    // An inline host callback is a new function on every host render. The
    // store keeps a removed listener until its queue drains, so a
    // subscription keyed on the callback would deliver one batch twice.
    await act(async () => { store.enqueue('email', 'next@example.org'); });
    view.rerender(<PatientInfo apiClient={client} apiBasePath="/api" queryClient={qc}
      onPatientUpdated={second} />);
    await act(async () => { await store.flush(); });

    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
  });

  it('does not resurrect none when an older in-flight PATCH finishes after withdrawal', async () => {
    let finishPatch!: (response: unknown) => void;
    (client.patch as ReturnType<typeof vi.fn>).mockImplementation((url: string, body: unknown) => {
      patches.push([url, body]);
      return new Promise(resolve => { finishPatch = resolve; });
    });
    (client.post as ReturnType<typeof vi.fn>).mockImplementation((url: string, body: unknown) => {
      posts.push([url, body]);
      return Promise.resolve({ data: { no_pre_existing_conditions: null, preexisting_conditions: [] } });
    });
    await renderAndLoad();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled());
    await editAndSave('howell@example.org', 'new@example.org');
    await waitFor(() => expect(patches).toHaveLength(1));
    fireEvent.click(screen.getByLabelText('No pre-existing conditions'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.getByText(/No answer yet/)).toBeInTheDocument());
    await act(async () => { finishPatch({ data: { patient_info: { ...PATIENT_INFO, email: 'new@example.org' },
      write: { applied: ['email'] } } }); });
    expect(screen.getByText(/No answer yet/)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('No pre-existing conditions'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(posts.at(-1)![1]).toMatchObject({
      action: 'set_none', expected_flag: null, expected_categories: [],
    }));
  });
  it('uses the host explicit-answer action without replaying it in pending autosave', async () => {
    (client.post as ReturnType<typeof vi.fn>).mockImplementation((url: string, body: unknown) => {
      posts.push([url, body]);
      return Promise.resolve({ data: { no_pre_existing_conditions: null, preexisting_conditions: [] } });
    });
    (client.patch as ReturnType<typeof vi.fn>).mockImplementation((url: string, body: unknown) => {
      patches.push([url, body]);
      return Promise.resolve({ data: { patient_info: {
        ...PATIENT_INFO, ...(body as Record<string, unknown>),
        no_pre_existing_conditions: null, preexisting_conditions: [],
      }, write: { applied: Object.keys(body as Record<string, unknown>) } } });
    });
    await renderAndLoad();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled());
    vi.useFakeTimers({ shouldAdvanceTime: true });
    fireEvent.change(screen.getByDisplayValue('howell@example.org'), { target: { value: 'new@example.org' } });
    fireEvent.click(screen.getByLabelText('No pre-existing conditions'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.getByText(/No answer yet/)).toBeInTheDocument());
    await act(async () => { vi.advanceTimersByTime(2100); });
    await waitFor(() => expect(patches.length).toBeGreaterThan(0));
    expect(screen.getByText(/No answer yet/)).toBeInTheDocument();
    const body = patches.at(-1)![1];
    expect(body).toMatchObject({ email: 'new@example.org' });
    expect(body).not.toHaveProperty('no_pre_existing_conditions');
    expect(body).not.toHaveProperty('preexisting_conditions');
    expect(posts[0]).toEqual(['/api/v1/patient-records/261/preexisting-conditions-answer/', {
      action: 'set_categories', expected_flag: true, expected_categories: [],
      categories: [],
    }]);
  });
  it('labels mantle cell lymphoma as its own disease tab', async () => {
    (client.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
      if (url.includes('writable-fields')) return Promise.resolve({ data: DESCRIPTORS });
      if (url.includes('/patient-info/me/')) return Promise.resolve({ data: {
        patient_info: { ...PATIENT_INFO, disease: 'mantle cell lymphoma' },
        user: { name: 'Alishia Howell', email: 'howell@example.org' },
        patient_name: 'Alishia Tawny Howell',
      } });
      return Promise.resolve({ data: [] });
    });
    await renderAndLoad();
    expect(screen.getByRole('button', { name: 'Mantle Cell Lymphoma' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Follicular Lymphoma' })).not.toBeInTheDocument();
  });

  it('opens the tab named by the host deep link', async () => {
    window.history.replaceState({}, '', '/info?tab=labs');
    render(<PatientInfo apiClient={client} apiBasePath="/api" queryClient={qc} />);
    await waitFor(() => expect(screen.getByText('Blood Counts')).toBeInTheDocument());
  });

  it('fetches the descriptor through the host client, not the app singleton', async () => {
    await renderAndLoad();
    await openLabsTab();
    await waitFor(() =>
      expect(client.get).toHaveBeenCalledWith(
        '/api/v1/patient-records/writable-fields/',
        expect.anything(),
      ),
    );
  });

  it('writes a clinical edit through the PatientRecord PATCH', async () => {
    await renderAndLoad();
    await openLabsTab();
    await editAndSave('3.1', '5.5');

    await waitFor(() =>
      expect(patches.some(([u]) => u === '/api/v1/patient-records/261/')).toBe(true),
    );
    const [, body] = patches.find(([u]) => u === '/api/v1/patient-records/261/')!;
    expect(body).toMatchObject({ anc_thousand_per_ul: 5.5 });
    // No separate OMOP endpoint post
    expect(posts).toEqual([]);
  });

  it('sends the clinical edit in the PATCH, not to a separate OMOP endpoint', async () => {
    await renderAndLoad();
    await openLabsTab();
    await editAndSave('3.1', '5.5');

    await waitFor(() =>
      expect(patches.some(([u]) => u === '/api/v1/patient-records/261/')).toBe(true),
    );
    // No measurement/observation POST should happen
    expect(posts).toEqual([]);
  });

  it('never sends a mapped field or alias when it does PATCH', async () => {
    await renderAndLoad();
    await editAndSave('howell@example.org', 'a.howell@example.org');

    await waitFor(() =>
      expect(patches.some(([u]) => u === '/api/v1/patient-records/261/')).toBe(true),
    );
    const [, body] = patches.find(([u]) => u === '/api/v1/patient-records/261/')!;
    expect(body).not.toHaveProperty('absolute_neutrophile_count');
  });

  it('never sends lifecycle columns', async () => {
    await renderAndLoad();
    await editAndSave('howell@example.org', 'a.howell@example.org');

    await waitFor(() =>
      expect(patches.some(([u]) => u === '/api/v1/patient-records/261/')).toBe(true),
    );
    const [, body] = patches.find(([u]) => u === '/api/v1/patient-records/261/')!;
    for (const f of ['id', 'created_at', 'updated_at', 'derivation_version']) {
      expect(body).not.toHaveProperty(f);
    }
  });

  it('sends only the changed projection field', async () => {
    await renderAndLoad();
    await editAndSave('howell@example.org', 'a.howell@example.org');

    await waitFor(() =>
      expect(patches.some(([u]) => u === '/api/v1/patient-records/261/')).toBe(true),
    );
    const [, body] = patches.find(([u]) => u === '/api/v1/patient-records/261/')!;
    expect(body).toEqual({ email: 'a.howell@example.org' });
  });

  it('retains the saved value in the input after the PATCH completes (#1083)', async () => {
    await renderAndLoad();
    await editAndSave('howell@example.org', 'a.howell@example.org');

    await waitFor(() =>
      expect(patches.some(([u]) => u === '/api/v1/patient-records/261/')).toBe(true),
    );
    expect(screen.getByDisplayValue('a.howell@example.org')).toBeInTheDocument();
  });

  it('rebases pending edits when a /me refetch replaces the record', async () => {
    await renderAndLoad();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    fireEvent.change(screen.getByDisplayValue('howell@example.org'), {
      target: { value: 'a.howell@example.org' },
    });
    await act(async () => {
      (client.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => Promise.resolve({
        data: url.includes('writable-fields') ? DESCRIPTORS : {
          patient_info: { ...PATIENT_INFO, anc_thousand_per_ul: 4.2 }, patient_name: 'Alishia Tawny Howell',
        },
      }));
      await patientFormForClient(client, '/api').load();
    });
    expect(screen.getByDisplayValue('a.howell@example.org')).toBeInTheDocument();
    fireEvent.change(screen.getByDisplayValue('a.howell@example.org'), {
      target: { value: 'b.howell@example.org' },
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(500); });
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0][1]).toEqual({ email: 'b.howell@example.org' });
  });

  it('keeps the typed value after a failed save and resends it from Save failed · Retry', async () => {
    const patch = client.patch as ReturnType<typeof vi.fn>;
    const succeed = patch.getMockImplementation()!;
    patch.mockImplementationOnce((url: string, body: unknown) => {
      patches.push([url, body]);
      return Promise.reject(new Error('offline'));
    });
    await renderAndLoad();
    await editAndSave('howell@example.org', 'new@example.org');
    await waitFor(() => expect(patches).toHaveLength(1));

    expect(await screen.findByRole('button', { name: 'Save failed · Retry' })).toBeInTheDocument();
    expect(screen.getByDisplayValue('new@example.org')).toBeInTheDocument();
    expect(screen.getByText(/Retry to send it again/)).toBeInTheDocument();

    patch.mockImplementation(succeed);
    fireEvent.click(screen.getByRole('button', { name: 'Save failed · Retry' }));
    await waitFor(() => expect(patches).toHaveLength(2));
    expect(patches[1]).toEqual(['/api/v1/patient-records/261/', { email: 'new@example.org' }]);
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Save failed · Retry' })).not.toBeInTheDocument());
    expect(screen.getByDisplayValue('new@example.org')).toBeInTheDocument();
  });

  it('says no record is linked when the record read answers 404', async () => {
    (client.get as ReturnType<typeof vi.fn>).mockImplementation(() =>
      Promise.reject({ response: { status: 404, data: { error: 'Patient information not found' } } }));

    render(<PatientInfo apiClient={client} apiBasePath="/api" queryClient={qc} />);

    expect(await screen.findByRole('alert')).toHaveTextContent('No patient record linked to this account.');
    expect(screen.queryByText(/Could not load the patient record/)).not.toBeInTheDocument();
  });

  it('attempts nothing when the descriptor cannot be fetched', async () => {
    (client.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
      if (url.includes('writable-fields')) return Promise.reject(new Error('offline'));
      if (url.includes('/patient-info/me/')) {
        return Promise.resolve({
          data: {
            patient_info: { ...PATIENT_INFO },
            user: { name: 'Alishia Howell', email: 'howell@example.org' },
            patient_name: 'Alishia Tawny Howell',
          },
        });
      }
      return Promise.resolve({ data: [] });
    });

    render(<PatientInfo apiClient={client} apiBasePath="/api" queryClient={qc} />);
    await screen.findByRole('alert');
    expect(patches).toEqual([]);
    expect(posts).toEqual([]);
  });
});

describe('embedded PatientInfo wearables (#2819)', () => {
  it("offers the Oura export upload and reads the history: the page is the patient's own record", async () => {
    await renderAndLoad();
    fireEvent.click(screen.getByRole('button', { name: 'Wearable' }));
    // The setup panels open behind the gear.
    fireEvent.click(await screen.findByRole('button', { name: 'Wearable settings' }));
    // Offered only on one's own record; this page is `patient-info/me/`. The
    // general Upload button is gone; Oura's export upload is the one left.
    expect(await screen.findByRole('button', { name: 'Choose Oura export' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^upload$/i })).not.toBeInTheDocument();
    await waitFor(() => expect(
      (client.get as ReturnType<typeof vi.fn>).mock.calls.some(([url]) => String(url).includes('wearable-uploads')),
    ).toBe(true));
  });
});

describe('federated PatientInfo added fields (#721)', () => {
  // Fails on cb-v2 until #2958: the store widget does not carry created fields (#721/#2669).
  it.fails('shows a field added through Field Concept Mapping on its tab, with no Add Field', async () => {
    const original = (client.get as ReturnType<typeof vi.fn>).getMockImplementation()!;
    (client.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
      if (url.includes('custom-patient-fields')) {
        return Promise.resolve({ data: [{
          id: 1, field_name: 'frailty_index', display_name: 'Frailty index', tab: 'labs',
          field_type: 'text', mode: 'editable', unit: '', scope: 'base', diseases: [],
        }] });
      }
      if (url.includes('/patient-info/me/')) {
        return Promise.resolve({ data: {
          patient_info: { ...PATIENT_INFO, custom_fields: { frailty_index: 'Fit' } },
          user: { name: 'Alishia Howell', email: 'howell@example.org' },
          patient_name: 'Alishia Tawny Howell',
        } });
      }
      return original(url);
    });

    await renderAndLoad();
    // Read through the host client, and not on the General tab.
    await waitFor(() => expect(client.get).toHaveBeenCalledWith('/api/v1/custom-patient-fields/'));
    expect(screen.queryByText('Frailty index')).not.toBeInTheDocument();

    await openLabsTab();
    expect(await screen.findByText('Frailty index')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Fit')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Add Field' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Field concept mapping/ })).not.toBeInTheDocument();
    // The host's server does not list the field as writable, so it is no input.
    expect(screen.getByDisplayValue('Fit')).toBeDisabled();
  });

  // Fails on cb-v2 until #2958: the store widget does not carry created fields (#721/#2669).
  it.fails('saves an edit to an added field through the host client (#2669)', async () => {
    const original = (client.get as ReturnType<typeof vi.fn>).getMockImplementation()!;
    (client.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
      if (url.includes('writable-fields')) {
        return Promise.resolve({ data: { ...DESCRIPTORS, frailty_index: {
          kind: 'direct', writable: true, target: 'patient_record', custom: true,
        } } });
      }
      if (url.includes('custom-patient-fields')) {
        return Promise.resolve({ data: [{
          id: 1, field_name: 'frailty_index', display_name: 'Frailty index', tab: 'labs',
          field_type: 'text', mode: 'editable', unit: '', scope: 'base', diseases: [],
        }] });
      }
      if (url.includes('/patient-info/me/')) {
        return Promise.resolve({ data: {
          patient_info: { ...PATIENT_INFO, custom_fields: { frailty_index: 'Fit' } },
          user: { name: 'Alishia Howell', email: 'howell@example.org' },
          patient_name: 'Alishia Tawny Howell',
        } });
      }
      return original(url);
    });

    await renderAndLoad();
    await openLabsTab();
    const input = await screen.findByDisplayValue('Fit');
    await waitFor(() => expect(input).toBeEnabled());
    await editAndSave('Fit', 'Frail');

    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0][1]).toEqual({ custom_fields: { frailty_index: 'Frail' } });
  });

  // Fails on cb-v2 until #2958: no provisional support in the store editor.
  it.fails('rejects a proposed added field by clearing it, and keeps its mark until the save (#2857)', async () => {
    const original = (client.get as ReturnType<typeof vi.fn>).getMockImplementation()!;
    (client.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
      if (url.includes('writable-fields')) {
        return Promise.resolve({ data: { ...DESCRIPTORS, frailty_index: {
          kind: 'direct', writable: true, target: 'patient_record', custom: true,
        } } });
      }
      if (url.includes('custom-patient-fields')) {
        return Promise.resolve({ data: [{
          id: 1, field_name: 'frailty_index', display_name: 'Frailty index', tab: 'labs',
          field_type: 'text', mode: 'editable', unit: '', scope: 'base', diseases: [],
        }] });
      }
      if (url.includes('/patient-info/me/')) {
        return Promise.resolve({ data: {
          patient_info: {
            ...PATIENT_INFO, custom_fields: { frailty_index: 'Fit' },
            provisional_fields: { 'custom_fields.frailty_index': 82 },
          },
          user: { name: 'Alishia Howell', email: 'howell@example.org' },
          patient_name: 'Alishia Tawny Howell',
        } });
      }
      return original(url);
    });

    await renderAndLoad();
    await openLabsTab();
    const input = await screen.findByDisplayValue('Fit');
    await waitFor(() => expect(input).toBeEnabled());
    expect(screen.getByTestId('provisional-custom_fields.frailty_index')).toBeInTheDocument();

    vi.useFakeTimers({ shouldAdvanceTime: true });
    fireEvent.change(input, { target: { value: '' } });
    // A blank is no answer until the save sends it as a rejection: the mark stays.
    expect(screen.getByTestId('provisional-custom_fields.frailty_index')).toBeInTheDocument();
    await act(async () => { vi.advanceTimersByTime(2100); });

    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0][1]).toEqual({
      custom_fields: { frailty_index: null },
      rejected_proposals: ['custom_fields.frailty_index'],
    });
  });
});
