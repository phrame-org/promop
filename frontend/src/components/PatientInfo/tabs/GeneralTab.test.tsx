/**
 * The General tab spans both write targets.
 *
 * Gender, race, ethnicity and the address live on `Person`; the vitals and
 * performance scores are OMOP measurements. Sixteen of its thirty fields are
 * writable and the rest are refused for three different reasons, so this is the
 * tab where "render what the server says" has to mean more than one thing.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach } from 'vitest';
import GeneralTab from './GeneralTab';
import { __resetWritableFieldsCache } from '@/hooks/useWritableFields';
import { PatientFormContext } from '@/federation/PatientFormContext';
import { PatientFormStore } from '@/federation/patientFormStore';
import type { AxiosInstance } from 'axios';

const mockGet = vi.fn();
vi.mock('@/api/axios', () => ({
  default: { get: (...a: unknown[]) => mockGet(...a), post: vi.fn(), patch: vi.fn() },
}));

vi.mock('@/hooks/useVocabulary', () => ({
  useVocabulary: () => ({ options: [], source: null, loading: false }),
}));

vi.mock('@/hooks/useDiseaseCategories', () => ({
  useCategoryObjects: () => ({ categories: [], loading: false }),
  useAllDiseaseMappings: () => ({
    categoryForDisease: () => null,
    diseasesByCategory: {},
    saveDiseaseMapping: vi.fn(),
    loading: false,
  }),
}));

vi.mock('@/hooks/useAuth', () => ({
  useAuth: () => ({ currentUser: null }),
}));

const measurement = (code: string) => ({
  kind: 'direct', writable: true, target: 'patient_record',
  value_kind: 'number', dated: true,
  projection: {
    omop_table: 'measurement', concept_id: 1, code,
    type_concept_id: 32856, source_value: code,
  },
});

const DESCRIPTORS: Record<string, unknown> = {
  death_date: { kind: 'direct', writable: true, target: 'patient_record', value_kind: 'date' },
  // Person attributes — no event date, because the record keeps no history of them.
  gender: {
    kind: 'profile', writable: true, target: 'person', payload_field: 'gender',
    value_kind: 'string',
    options: [{ value: 'Female', code: 'F' }, { value: 'Male', code: 'M' },
              { value: 'Unknown', code: 'UNK' }],
  },
  race: {
    kind: 'direct', writable: true, target: 'patient_record',
    projection_target: 'person', person_field: 'race', payload_field: 'race',
    value_kind: 'string',
    options: [
      { value: 'Asian', code: '2028-9' }, { value: 'White', code: '2106-3' },
      { value: 'Other Race' },
    ],
  },
  race_other_detail: {
    kind: 'direct', writable: true, target: 'patient_record',
    projection_target: 'person', person_field: 'race_other_detail',
    payload_field: 'race_other_detail', value_kind: 'string',
  },
  email: { kind: 'profile', writable: true, target: 'person', payload_field: 'email', value_kind: 'string' },
  city: { kind: 'profile', writable: true, target: 'person', payload_field: 'city', value_kind: 'string' },
  date_of_birth: {
    kind: 'direct', writable: true, target: 'patient_record',
    projection_target: 'person', value_kind: 'date',
  },
  // OMOP measurements — these do carry a date.
  weight: measurement('29463-7'),
  height: measurement('8302-2'),
  systolic_blood_pressure: measurement('8480-6'),
  ecog_performance_status: measurement('89247-1'),
  // The day belongs to the score's fact (#2996/#2997): read-only, with the
  // control that does set it named in the reason.
  ecog_assessment_date: {
    kind: 'computed', writable: false, inputs: ['ecog_performance_status'],
    reason: 'Date of the ECOG result. Set it with the Result date when you save the score.',
  },
  bmi: {
    kind: 'computed', writable: false, inputs: ['height', 'weight'],
    reason: 'Computed from height, weight.',
  },
  hepatic_adequacy_status: {
    kind: 'direct', writable: true, target: 'patient_record',
    value_kind: 'boolean', tri_state: true,
  },
  haematological_adequacy_status: {
    kind: 'direct', writable: true, target: 'patient_record',
    value_kind: 'boolean', tri_state: true,
  },
  disease: {
    kind: 'unmapped', writable: false, group: 'needs-concept-set',
    reason: 'No concept set assigned yet.',
  },
  hiv_status: {
    kind: 'unmapped', writable: false, group: 'needs-concept-set',
    reason: 'No concept set assigned yet.',
    answer_labels: { true: 'HIV Positive', false: 'No HIV' },
  },
  hepatitis_b_status: {
    kind: 'unmapped', writable: false, group: 'needs-concept-set',
    reason: 'No concept set assigned yet.',
    answer_labels: { true: 'Hepatitis B Positive', false: 'No Hepatitis B' },
  },
  hepatitis_c_status: {
    kind: 'unmapped', writable: false, group: 'needs-concept-set',
    reason: 'No concept set assigned yet.',
    answer_labels: { true: 'Hepatitis C Positive', false: 'No Hepatitis C' },
  },
  // Written directly to PatientRecord until a concept is curated.
  disease_management: { kind: 'direct', writable: true, target: 'patient_record', value_kind: 'string' },
  disease_status: { kind: 'direct', writable: true, target: 'patient_record', value_kind: 'string' },
  care_setting: { kind: 'direct', writable: true, target: 'patient_record', value_kind: 'string' },
};

beforeEach(() => {
  vi.clearAllMocks();
  __resetWritableFieldsCache();
  mockGet.mockResolvedValue({ data: DESCRIPTORS });
});

function renderTab(
  formData: Record<string, unknown> = {},
  onChange: (field: string, value: unknown) => void = vi.fn(),
  showCoordinates = true,
  patientMode = false,
) {
  return act(async () => {
    render(
      <GeneralTab
        formData={formData}
        onChange={onChange}
        editedName="Alishia Howell"
        onNameChange={vi.fn()}
        onZipcodeChange={vi.fn()}
        showCoordinates={showCoordinates}
        patientMode={patientMode}
      />,
    );
  });
}

describe('GeneralTab', () => {
  it('keeps all three current Infection Status labels in the shared editor', async () => {
    const fields = {
      hiv_status: { label: 'Hiv status', writable: true, target: 'patient_record', control: 'boolean', value_kind: 'boolean' },
      hepatitis_b_status: { label: 'Hepatitis b status', writable: true, target: 'patient_record', control: 'boolean', value_kind: 'boolean' },
      hepatitis_c_status: { label: 'Hepatitis c status', writable: true, target: 'patient_record', control: 'boolean', value_kind: 'boolean' },
    };
    const client = {
      get: vi.fn(async (url: string) => url.endsWith('/patient-info/me/')
        ? { data: { patient_info: { person_id: 12 }, write_enabled: true } }
        : { data: fields }),
      patch: vi.fn(),
    } as unknown as AxiosInstance;
    const store = new PatientFormStore(client, '/api');
    await store.load();

    await act(async () => {
      render(
        <PatientFormContext.Provider value={store}>
          <GeneralTab
            formData={{ person_id: 12 }} onChange={vi.fn()} editedName="Patient"
            onNameChange={vi.fn()} onZipcodeChange={vi.fn()}
          />
        </PatientFormContext.Provider>,
      );
    });
    // The row asks the question; the answers name the fact (#2608). A row
    // labelled "HIV Positive" would render "HIV Positive: HIV Positive".
    for (const label of [
      'HIV status', 'Hepatitis B status', 'Hepatitis C status',
    ]) {
      expect(screen.getByText(new RegExp(`^${label}:?$`))).toBeVisible();
    }
    for (const label of [
      'Hiv status', 'Hepatitis b status', 'Hepatitis c status',
    ]) {
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    }
  });

  // cancerbot#6155: adequacy is assessed by the trial investigator, so the
  // tab does not ask for it, even when an answer is stored.
  it('does not render the organ-function answers', async () => {
    await renderTab({ hepatic_adequacy_status: false, haematological_adequacy_status: true });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    expect(await screen.findByText('Clinical Summary')).toBeVisible();

    expect(screen.queryByText('Organ Function')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Hepatic adequacy')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Haematological adequacy')).not.toBeInTheDocument();
  });

  it('shows Please specify only when race is Other Race', async () => {
    await renderTab({ race: 'Other Race', race_other_detail: 'Anyvak' });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    expect(await screen.findByRole('textbox', { name: 'Please specify' })).toHaveValue('Anyvak');
  });

  it('hides Please specify for another race', async () => {
    await renderTab({ race: 'White', race_other_detail: 'Anyvak' });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    expect(screen.queryByRole('textbox', { name: 'Please specify' })).not.toBeInTheDocument();
  });

  it('reports the free-text race detail', async () => {
    const onChange = vi.fn();
    await renderTab({ race: 'Other Race', race_other_detail: 'Anyvak' }, onChange);
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    fireEvent.change(screen.getByRole('textbox', { name: 'Please specify' }), {
      target: { value: 'Another detail' },
    });
    expect(onChange).toHaveBeenCalledWith('race_other_detail', 'Another detail');
  });

  it('fetches the descriptor', async () => {
    await renderTab();
    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith(
        '/v1/patient-records/writable-fields/',
        expect.anything(),
      ),
    );
  });

  it('offers a result date for a measurement but not for a Person attribute', async () => {
    // A measurement is an event and needs a date. Gender is not, and offering
    // one would suggest the record keeps a history of it.
    await renderTab({ weight: 70, gender: 'Female' });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    const dates = screen.getAllByLabelText('Result date');
    expect(dates.length).toBeGreaterThan(0);
    expect((dates[0] as HTMLInputElement).value).toBe(
      new Date().toISOString().slice(0, 10),
    );
    // One per writable measurement on the tab, and no more.
    const measurements = ['weight', 'height', 'systolic_blood_pressure',
                          'ecog_performance_status'];
    expect(dates).toHaveLength(measurements.length);
  });

  it('sends a value edit without a date unless the user picked one (#2454)', async () => {
    const onChange = vi.fn();
    await renderTab({ weight: 70 }, onChange);
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    fireEvent.change(screen.getByDisplayValue('70'), { target: { value: '72' } });
    expect(onChange).toHaveBeenCalledWith('weight', 72);

    fireEvent.change(document.getElementById('weight-date')!,
      { target: { value: '2026-10-01' } });
    expect(onChange).toHaveBeenLastCalledWith('weight', 70, '2026-10-01');
  });

  it('renders a writable Person attribute as an editable control', async () => {
    // Gender carries curated options from the descriptor, and GeneralTab passes
    // no local list of its own -- the server's set is the only source. Which set
    // wins when both exist is covered in ClinicalField.test.tsx.
    await renderTab({ gender: 'Female' });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    expect(screen.getByText('Female')).toBeInTheDocument();
    expect(screen.queryByTestId('reason-gender')).not.toBeInTheDocument();
  });

  it('shows how the cancer is managed, how it is today and where care happens, as editable choices', async () => {
    await renderTab({ disease_management: 'Maintenance treatment', disease_status: 'In remission', care_setting: 'Local clinic' });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    expect(screen.getByText('Disease Management')).toBeInTheDocument();
    expect(screen.getByText('Maintenance treatment')).toBeInTheDocument();
    expect(screen.getByText('In remission')).toBeInTheDocument();
    expect(screen.getByText('Local clinic')).toBeInTheDocument();
    for (const name of ['disease_management', 'disease_status', 'care_setting']) {
      expect(screen.queryByTestId(`reason-${name}`)).not.toBeInTheDocument();
    }
  });

  it('offers the patient-facing choices for how the cancer is managed, and reports the one picked', async () => {
    const onChange = vi.fn();
    await renderTab({}, onChange);
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    const box = screen.getByText('Disease Management').closest('div')!.parentElement!;
    const trigger = within(box).getByRole('combobox');
    fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' });
    fireEvent.click(trigger);
    const listbox = await screen.findByRole('listbox');
    const offered = within(listbox).getAllByRole('option').map((o) => o.textContent?.trim()).filter((t) => t && !t.startsWith('—'));
    expect(offered).toEqual([
      'Watch and wait, never treated', 'Receiving first treatment', 'Monitored after first treatment',
      'Receiving treatment after relapse', 'Monitored after relapse', 'Maintenance treatment',
      'No regular follow-up or treatment', 'Other', 'Not sure',
    ]);
    fireEvent.click(within(listbox).getByRole('option', { name: 'Maintenance treatment' }));
    expect(onChange).toHaveBeenCalledWith('disease_management', 'Maintenance treatment');
  });

  it('renders date of birth as an editable calendar control', async () => {
    const onChange = vi.fn();
    await renderTab({ date_of_birth: '1970-01-01' }, onChange);
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    const input = screen.getByText('Date of Birth').parentElement?.parentElement
      ?.querySelector('input') as HTMLInputElement;
    expect(input).toBeEnabled();
    expect(input).toHaveAttribute('type', 'date');
    expect(input).toHaveValue('1970-01-01');
    expect(screen.queryByTestId('reason-date_of_birth')).not.toBeInTheDocument();

    fireEvent.change(input, { target: { value: '1971-02-03' } });
    expect(onChange).toHaveBeenCalledWith('date_of_birth', '1971-02-03');
  });

  it('explains a computed field rather than offering it', async () => {
    await renderTab({ bmi: 24.2, height: 170, weight: 70 });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    expect(screen.getByTestId('reason-bmi')).toHaveTextContent(/computed from/i);
  });

  it('shows the ECOG assessment date read-only and names the control that sets it', async () => {
    // #2997: the day follows the score's fact, so the input invited an edit the
    // next save replaced. The value stays visible; the way to date a score is
    // the Result date on the score itself.
    await renderTab({ ecog_performance_status: '1', ecog_assessment_date: '2026-10-15' });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    const input = screen.getByLabelText('ECOG Assessment Date') as HTMLInputElement;
    expect(input).toBeDisabled();
    expect(input).toHaveValue('2026-10-15');
    expect(screen.getByTestId('reason-ecog_assessment_date')).toHaveTextContent(/Result date/i);
  });

  it('keeps disease attributes on the Disease tab rather than duplicating editors', async () => {
    // Twelve of the thirty are unmapped. They were selects and text boxes that
    // returned 405 on every save.
    await renderTab({ disease: 'Multiple Myeloma', stage: 'III', histologic_type: 'Plasma cell myeloma', hiv_status: false });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    // The controls now carry accessible names, so "not found by label" is no
    // longer the right question: none of them may be an *editable* duplicate.
    for (const label of ['Disease', 'Stage', 'Histologic Type']) {
      for (const control of screen.queryAllByLabelText(label)) {
        expect(control).toBeDisabled();
      }
    }
    expect(screen.getByTestId('reason-hiv_status')).toBeInTheDocument();
  });

  it('answers each viral status with its own pair and never a second row (#5601)', async () => {
    await renderTab({ hiv_status: false, hepatitis_b_status: true, hepatitis_c_status: null });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    // One row per condition, and the answers name the fact: the row label is a
    // question, the selected value is the reviewed wording (#2608).
    for (const label of ['HIV status', 'Hepatitis B status', 'Hepatitis C status']) {
      expect(screen.getAllByText(label).length).toBeGreaterThan(0);
    }
    expect(screen.getAllByText('Hepatitis B Positive').length).toBeGreaterThan(0);
    const section = screen.getByText('Infection Status').closest('div')?.parentElement;
    expect(section).not.toBeNull();
    expect(within(section as HTMLElement).getAllByRole('combobox')).toHaveLength(3);
    // The stored negative reads as the negative answer, not as "Portion: No".
    expect(screen.getByText('No HIV')).toBeInTheDocument();
    expect(screen.queryByText('No Hepatitis B')).not.toBeInTheDocument();
    expect(screen.queryByText('No Hepatitis C')).not.toBeInTheDocument();
    // Three rows, not six: the retired negative columns have no row of their own.
  });

  it('leaves the age display alone', async () => {
    // Not a PatientRecord column at all — worked out in the browser from the
    // date of birth.
    await renderTab({ date_of_birth: '1970-06-15' });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    expect(screen.getByText(/calculated from the date of birth/i)).toBeInTheDocument();
  });

  it('keeps the patient name and zip controls, which are not descriptor fields', async () => {
    // patient_name is applied to Person before the serializer sees it, and the
    // zip control auto-fills city and region.
    await renderTab({ postal_code: '02114' });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    expect(screen.getByDisplayValue('Alishia Howell')).toBeInTheDocument();
    expect(screen.getByDisplayValue('02114')).toBeInTheDocument();
  });

  it('fails closed when the descriptor cannot be fetched', async () => {
    // Offering an edit the server will refuse is worse than showing a value that
    // cannot yet change.
    mockGet.mockRejectedValue(new Error('offline'));
    await renderTab({ weight: 70, gender: 'Female' });

    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    await waitFor(() =>
      expect(screen.queryAllByLabelText('Result date')).toHaveLength(0),
    );
  });

  it('keeps every section it had before the conversion', async () => {
    await renderTab();
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    for (const title of ['Patient Details', 'Location', 'Race & Ethnicity',
                         'Clinical Summary', 'Medical History',
                         'Infection Status', 'Physical Measurements', 'End of Life']) {
      expect(screen.getByText(title)).toBeInTheDocument();
    }
  });

  it('puts death date at the bottom of the tab', async () => {
    await renderTab({ death_date: '2025-02-01' });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    const deathDate = screen.getByText('Death Date').parentElement?.parentElement
      ?.querySelector('input') as HTMLInputElement;
    const physicalMeasurements = screen.getByText('Physical Measurements');
    expect(
      physicalMeasurements.compareDocumentPosition(deathDate)
      & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(deathDate).toHaveAttribute('type', 'date');
  });
});

/**
 * Person fields that no tab showed (plan step 5).
 *
 * Writable on the persons endpoint and invisible, so the write path existed and
 * nothing could reach it. Contact details sit with the other Person attributes;
 * the coordinates sit with the address they are derived from; and the clinician
 * validation flags get their own block, because "has a clinician checked this"
 * is a different question from any of the demographics around it.
 */
describe('GeneralTab — previously unreachable Person fields', () => {
  const profile = (payload_field: string, value_kind = 'string') => ({
    kind: 'profile', writable: true, target: 'person', payload_field, value_kind,
  });

  const PERSON_FIELDS: Record<string, unknown> = {
    phone_number: profile('phone_number'),
    facility_name: profile('facility_name'),
    latitude: profile('latitude', 'number'),
    longitude: profile('longitude', 'number'),
    validated: profile('validated', 'boolean'),
    validated_by: profile('validated_by'),
    validation_date: profile('validation_date', 'date'),
  };

  beforeEach(() => {
    __resetWritableFieldsCache();
    mockGet.mockResolvedValue({ data: PERSON_FIELDS });
  });

  it('renders each of them, and none read-only', async () => {
    await renderTab({
      phone_number: '617-555-0100', facility_name: 'Dana-Farber',
      latitude: 42.36, longitude: -71.06,
    });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    for (const name of Object.keys(PERSON_FIELDS)) {
      expect(screen.queryByTestId(`reason-${name}`)).not.toBeInTheDocument();
    }
    expect(screen.getByDisplayValue('617-555-0100')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Dana-Farber')).toBeInTheDocument();
    // The point is reachable on a record that has one (#2616 keeps that).
    expect(screen.getByDisplayValue('42.36')).toBeEnabled();
    expect(screen.getByDisplayValue('-71.06')).toBeEnabled();
  });

  it('adds a first point through an explicit action, not empty boxes (#2616)', async () => {
    const onChange = vi.fn();
    await renderTab({ city: 'Boston', person_id: 998 }, onChange);
    expect(screen.queryByText(/^latitude$/i)).not.toBeInTheDocument();

    fireEvent.click(await screen.findByRole('button', { name: /add coordinates/i }));
    const latitude = screen.getByText(/^latitude$/i).parentElement?.parentElement
      ?.querySelector('input');
    expect(latitude).toBeInTheDocument();
    expect(screen.getByText(/^longitude$/i)).toBeInTheDocument();
    // The button unmounts the row it sits in, so the revealed control must
    // take focus or a keyboard reader lands on the document body.
    await waitFor(() => expect(document.activeElement).toBe(latitude));

    fireEvent.change(latitude!, { target: { value: '42.36' } });
    expect(onChange).toHaveBeenCalledWith('latitude', expect.anything());

    // An abandoned first point can be closed again instead of leaving two
    // empty boxes until the tab remounts.
    fireEvent.click(screen.getByRole('button', { name: /^cancel$/i }));
    expect(screen.queryByText(/^latitude$/i)).not.toBeInTheDocument();
    expect(screen.getByText('Not recorded.')).toBeInTheDocument();
  });

  it('does not offer first-point entry when one side is refused (#2616)', async () => {
    // The write is the pair, so one refused side is enough to withhold it.
    mockGet.mockResolvedValue({
      data: { ...PERSON_FIELDS, latitude: { ...profile('latitude', 'number'), writable: false } },
    });
    await renderTab({ city: 'Boston', person_id: 999 });
    expect(await screen.findByText('Not recorded.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /add coordinates/i })).not.toBeInTheDocument();
  });

  it('does not offer first-point entry when only longitude is refused (#2616)', async () => {
    mockGet.mockResolvedValue({
      data: { ...PERSON_FIELDS, longitude: { ...profile('longitude', 'number'), writable: false } },
    });
    await renderTab({ city: 'Boston', person_id: 1001 });
    expect(await screen.findByText('Not recorded.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /add coordinates/i })).not.toBeInTheDocument();
  });

  it('gives clinician validation its own section', async () => {
    await renderTab({ validated_by: 'Dr Chen' });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    expect(screen.getByText('Clinician Validation')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Dr Chen')).toBeInTheDocument();
  });

  it('hides clinician validation from the patient-facing view', async () => {
    await renderTab({ validated_by: 'Dr Chen' }, vi.fn(), true, true);
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    expect(screen.queryByText('Clinician Validation')).not.toBeInTheDocument();
    expect(screen.queryByDisplayValue('Dr Chen')).not.toBeInTheDocument();
  });

  it('offers no result date for a Person attribute', async () => {
    // None of these is an event; a result date would imply a history the record
    // does not keep.
    await renderTab({ latitude: 42.36 });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    expect(screen.queryAllByLabelText('Result date')).toHaveLength(0);
  });
});

it('allows correcting the death date', async () => {
  await renderTab({ death_date: '2025-02-01' });
  await waitFor(() => expect(screen.getByText('Death Date').parentElement?.parentElement?.querySelector('input')).toBeEnabled());
  expect(screen.getByText('Death Date').parentElement?.parentElement?.querySelector('input')).toHaveValue('2025-02-01');
});


describe('GeneralTab — coordinates', () => {
  // Distinct person ids: the descriptor cache is keyed by patient, and reusing
  // one leaks an empty descriptor into the tests above.
  const COORDS = {
    city: { kind: 'profile', writable: true, target: 'person', payload_field: 'city' },
    latitude: { kind: 'profile', writable: true, target: 'person', payload_field: 'latitude', value_kind: 'number' },
    longitude: { kind: 'profile', writable: true, target: 'person', payload_field: 'longitude', value_kind: 'number' },
  };
  beforeEach(() => {
    __resetWritableFieldsCache();
    mockGet.mockResolvedValue({ data: COORDS });
  });

  it('says the point is not recorded instead of offering empty boxes (#2616)', async () => {
    await renderTab({ city: 'Boston', person_id: 991 });
    expect(await screen.findByText(/^city$/i)).toBeInTheDocument();
    expect(screen.queryByText(/^latitude$/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/^longitude$/i)).not.toBeInTheDocument();
    expect(screen.getByText('Not recorded.')).toBeInTheDocument();
  });

  it('treats 0 as a coordinate, in number and string form (#2616)', async () => {
    // The API sends DecimalField values as strings, and 0 is the equator or the
    // prime meridian; a truthiness refactor must not hide it.
    await renderTab({ latitude: 0, longitude: 0, person_id: 1000 });
    expect(await screen.findByText(/^latitude$/i)).toBeInTheDocument();
    expect(screen.getAllByDisplayValue('0')).toHaveLength(2);
    expect(screen.queryByText('Not recorded.')).not.toBeInTheDocument();
  });

  it('treats "0" strings as a recorded point too (#2616)', async () => {
    await renderTab({ latitude: '0', longitude: '0', person_id: 1002 });
    expect(await screen.findByText(/^latitude$/i)).toBeInTheDocument();
    expect(screen.getAllByDisplayValue('0')).toHaveLength(2);
  });

  it('shows a recorded point and keeps it correctable (#2616)', async () => {
    await renderTab({ latitude: 42.36, longitude: -71.06, person_id: 993 });
    expect(await screen.findByText(/^latitude$/i)).toBeInTheDocument();
    expect(screen.getByText(/^longitude$/i)).toBeInTheDocument();
    expect(screen.getByDisplayValue('42.36')).toBeEnabled();
    expect(screen.getByDisplayValue('-71.06')).toBeEnabled();
    expect(screen.queryByText('Not recorded.')).not.toBeInTheDocument();
  });

  it('renders a point read-only when the caller may not edit it (#2616)', async () => {
    mockGet.mockResolvedValue({
      data: {
        ...COORDS,
        latitude: { ...COORDS.latitude, writable: false },
        longitude: { ...COORDS.longitude, writable: false },
      },
    });
    await renderTab({ latitude: 42.36, longitude: -71.06, person_id: 995 });
    expect(await screen.findByDisplayValue('42.36')).toBeDisabled();
    expect(screen.getByDisplayValue('-71.06')).toBeDisabled();
  });

  it('says the point may be withheld or unrecorded when demographics are redacted (#2616)', async () => {
    // The serializer nulls the pair for a non-owner while suppression is on and
    // cannot say whether a point existed, so the row must not pick one state.
    await renderTab({ city: null, demographics_redacted: true, person_id: 997 });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    expect(screen.queryByText(/^latitude$/i)).not.toBeInTheDocument();
    expect(screen.getByText('Withheld or not recorded.')).toBeInTheDocument();
    expect(screen.queryByText('Not recorded.')).not.toBeInTheDocument();
  });

  it('keeps the editor open while a recorded point is corrected (#2616)', async () => {
    // Clearing the only recorded side makes both values null; unmounting the
    // pair there would take the focus and autosave the deletion.
    const props = {
      onChange: vi.fn(), editedName: 'Alishia Howell', onNameChange: vi.fn(),
      onZipcodeChange: vi.fn(), showCoordinates: true, patientMode: false,
    };
    let view: ReturnType<typeof render>;
    await act(async () => {
      view = render(<GeneralTab {...props} formData={{ latitude: 42.36, person_id: 996 }} />);
    });
    expect(await screen.findByText(/^latitude$/i)).toBeInTheDocument();
    await act(async () => {
      view.rerender(<GeneralTab {...props} formData={{ person_id: 996 }} />);
    });
    expect(screen.getByText(/^latitude$/i)).toBeInTheDocument();
    expect(screen.getByText(/^longitude$/i)).toBeInTheDocument();
    expect(screen.queryByText('Not recorded.')).not.toBeInTheDocument();
  });

  it('hides precise coordinates when the host withholds them', async () => {
    // A federated host that does not send latitude/longitude must not offer a
    // field whose save it would refuse, and must not borrow the "not recorded"
    // wording either: withheld and unrecorded are different states (#2616).
    await renderTab({ city: 'Boston', latitude: 42.36, longitude: -71.06, person_id: 992 }, vi.fn(), false);
    expect(await screen.findByText(/^city$/i)).toBeInTheDocument();
    expect(screen.queryByText(/^latitude$/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/^longitude$/i)).not.toBeInTheDocument();
    // A present point must not leak through a withholding mount.
    expect(screen.queryByDisplayValue('42.36')).not.toBeInTheDocument();
    expect(screen.queryByDisplayValue('-71.06')).not.toBeInTheDocument();
    expect(screen.queryByText('Not recorded.')).not.toBeInTheDocument();
  });
});
