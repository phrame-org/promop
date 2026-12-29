import { StrictMode } from 'react';
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import WearableTab from './WearableTab';
import { __resetWritableFieldsCache } from '@/hooks/useWritableFields';
import { ProvisionalContext } from '../ProvisionalContext';

// ---------------------------------------------------------------------------
// Mocks
// ---------------------------------------------------------------------------

const mockPost = vi.fn();
const mockGet = vi.fn();
const mockDelete = vi.fn();
vi.mock('@/api/axios', () => ({
  default: {
    post: (...args: unknown[]) => mockPost(...args),
    get: (...args: unknown[]) => mockGet(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
  },
}));

// Stub Section and Field to simplify rendering
vi.mock('../Section', () => ({
  default: ({ title, children }: { title: string; children: React.ReactNode }) => (
    <div data-testid={`section-${title}`}>{children}</div>
  ),
}));

// The tab renders ClinicalField now, and no test asserted on the old Field stub,
// so it is gone rather than left as a mock of something nothing imports.

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function renderTab(
  props: Partial<React.ComponentProps<typeof WearableTab>> = {},
  { openSetup = true }: { openSetup?: boolean } = {},
) {
  const defaultProps = {
    formData: {},
    onChange: vi.fn(),
    onRefresh: vi.fn(),
    // The person's own record, where uploads are offered (#2819).
    ownRecord: true,
    ...props,
  };
  const view = render(<WearableTab {...defaultProps} />);
  // The setup panels start closed behind the gear; most tests are about them.
  if (openSetup) {
    const gear = screen.queryByRole('button', { name: 'Wearable settings' });
    if (gear) fireEvent.click(gear);
  }
  return view;
}

/** Upload through the Oura section, the one file upload the tab still offers. */
function uploadFiles(files: File[]) {
  const input = screen.getByLabelText('Oura export files') as HTMLInputElement;
  fireEvent.change(input, { target: { files } });
}

function createFile(name: string, content = 'fake-data'): File {
  return new File([content], name, { type: 'application/octet-stream' });
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

beforeEach(() => {
  mockPost.mockReset();
  mockGet.mockReset();
  __resetWritableFieldsCache();
  // Upload history is empty; the writable-field descriptor is served separately
  // because the tab now asks what may be written before rendering a box.
  mockGet.mockImplementation((url: string) =>
    Promise.resolve({
      data: url.includes('writable-fields') ? DESCRIPTORS : [],
    }),
  );
});

/** Every wearable field is a 30-day aggregate over device readings. */
const aggregate = (metric: string) => ({
  kind: 'computed', writable: false, inputs: [metric], window_days: 30,
  reason: `A 30-day aggregate of ${metric} readings. Upload device data rather `
    + 'than entering a summary value.',
});

const DESCRIPTORS: Record<string, unknown> = {
  median_daily_steps_30d: aggregate('steps'),
  resting_heart_rate_avg_30d: aggregate('resting_hr'),
  vo2_max_avg_30d: aggregate('vo2_max'),
  body_mass_avg_30d: aggregate('body_mass'),
};

describe('WearableTab — settings gear', () => {
  it('keeps last sync and coverage on the page when the gear cannot be opened', () => {
    renderTab({ readOnly: true, formData: { person_id: 101 } }, { openSetup: false });
    expect(screen.getByRole('button', { name: 'Wearable settings' })).toBeDisabled();
    expect(screen.getByTestId('section-Data Coverage')).toBeVisible();
  });

  it('shows the data and no setup panel until the gear is pressed', () => {
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } }, { openSetup: false });
    const gear = screen.getByRole('button', { name: 'Wearable settings' });
    expect(gear).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('region', { name: 'Garmin' })).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Oura Ring' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Phone health app' })).not.toBeInTheDocument();
    // Last sync and coverage are settings, not data: they open with the panels.
    expect(screen.getByTestId('section-Data Coverage')).not.toBeVisible();
    expect(screen.getByTestId('section-Activity & Energy (30-Day)')).toBeVisible();

    fireEvent.click(gear);
    expect(gear).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('section-Data Coverage')).toBeVisible();
    expect(screen.getByRole('region', { name: 'Garmin' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Oura Ring' })).toBeInTheDocument();

    fireEvent.click(gear);
    expect(screen.queryByRole('region', { name: 'Garmin' })).not.toBeInTheDocument();
  });

  it('opens by itself on the way back from a Garmin or Oura consent page', () => {
    window.history.pushState({}, '', '/?oura=connected');
    try {
      renderTab({ canSyncOwnDevice: true }, { openSetup: false });
      expect(screen.getByRole('button', { name: 'Wearable settings' })).toHaveAttribute('aria-expanded', 'true');
      expect(screen.getByRole('region', { name: 'Oura Ring' })).toBeInTheDocument();
    } finally {
      window.history.pushState({}, '', '/');
    }
  });

  it("has no gear on somebody else's record, which has no setup", () => {
    renderTab({ ownRecord: false, formData: { person_id: 202 } }, { openSetup: false });
    expect(screen.queryByRole('button', { name: 'Wearable settings' })).not.toBeInTheDocument();
  });
});

describe('WearableTab', () => {
  it('shows no-data message when wearable_last_sync_at is absent', async () => {
    renderTab({ formData: {} });
    await waitFor(() => {
      expect(screen.getByText(/no wearable data synced yet/i)).toBeInTheDocument();
    });
  });

  it('hides no-data message when wearable_last_sync_at is present', () => {
    renderTab({ formData: { wearable_last_sync_at: '2024-07-01T00:00:00Z' } });
    expect(screen.queryByText(/no wearable data synced yet/i)).not.toBeInTheDocument();
  });
});

/** Open the collapsed "Uploads" row of the section a test is looking at (#2861). */
async function openUploads(nth = 0) {
  const toggles = await screen.findAllByRole('button', { name: /^Uploads \(\d+\)$/ });
  fireEvent.click(toggles[nth]);
}

describe('WearableTab — upload history', () => {
  it('fetches upload history on mount', async () => {
    renderTab();
    await waitFor(() => {
      expect(mockGet).toHaveBeenCalledWith('/v1/patient-records/wearable-uploads/');
    });
  });

  it('renders upload history list when uploads exist', async () => {
    mockGet.mockResolvedValue({
      data: [
        {
          id: 1,
          device_type: 'garmin',
          filename: 'M87E3429.FIT',
          samples_created: 3,
          duplicates_skipped: 0,
          sample_summary: [
            { metric: 'steps', date: '2026-08-07', value: 11589 },
            { metric: 'resting_hr', date: '2026-08-07', value: 48 },
          ],
          uploaded_at: '2026-08-07T13:50:00Z',
        },
      ],
    });
    renderTab();

    // Collapsed until opened, with the count on the closed row.
    const toggle = await screen.findByRole('button', { name: 'Uploads (1)' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('M87E3429.FIT')).not.toBeInTheDocument();
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(await screen.findByText('M87E3429.FIT')).toBeInTheDocument();
    expect(screen.getByText('3 samples')).toBeInTheDocument();
    expect(screen.getByText('Garmin')).toBeInTheDocument();
  });

  it.each([
    ['garmin', 'Garmin'],
    ['apple', 'Apple'],
    // An Apple Watch's own records, counted apart from the phone's store (#3390).
    ['watch', 'Apple Watch'],
    // What a phone app syncs from Health Connect is filed as android.
    ['android', 'Android'],
    // A device type the tab has no name for is shown as the server sent it.
    ['fitbit', 'fitbit'],
    ['toString', 'toString'],
  ])('labels a %s upload %s', async (deviceType, label) => {
    mockGet.mockImplementation((url: string) => Promise.resolve({
      data: url.includes('writable-fields') ? DESCRIPTORS : [{
        id: 3, device_type: deviceType, filename: 'Phone health app 2026-11', samples_created: 4,
        duplicates_skipped: 0, sample_summary: [], uploaded_at: '2026-11-20T10:00:00Z',
      }],
    }));
    renderTab();
    await openUploads();
    const row = (await screen.findByText('Phone health app 2026-11')).closest('button')!;
    expect(row.firstElementChild).toHaveTextContent(new RegExp(`^${label}$`));
  });

  it('expands upload to show sample details on click', async () => {
    mockGet.mockResolvedValue({
      data: [
        {
          id: 1,
          device_type: 'garmin',
          filename: 'test.FIT',
          samples_created: 2,
          duplicates_skipped: 0,
          sample_summary: [
            { metric: 'steps', date: '2026-08-07', value: 11589 },
            { metric: 'resting_hr', date: '2026-08-07', value: 48 },
          ],
          uploaded_at: '2026-08-07T13:50:00Z',
        },
      ],
    });
    renderTab();
    await openUploads();

    await waitFor(() => {
      expect(screen.getByText('test.FIT')).toBeInTheDocument();
    });

    // Click to expand
    fireEvent.click(screen.getByText('test.FIT'));

    // Each day is closed until it is opened.
    expect(screen.queryByText('Steps')).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: /2026-08-07/ }));

    await waitFor(() => {
      expect(screen.getByText('Steps')).toBeInTheDocument();
      expect(screen.getByText('Resting Heart Rate')).toBeInTheDocument();
      expect(screen.getByText('11,589')).toBeInTheDocument();
      expect(screen.getByText('48 bpm')).toBeInTheDocument();
    });
  });
});

describe("WearableTab — somebody else's record (#2819)", () => {
  const HISTORY = [{
    id: 1, device_type: 'garmin', filename: 'MINE.FIT', samples_created: 3, duplicates_skipped: 0,
    sample_summary: [{ metric: 'steps', date: '2026-08-07', value: 11589 }],
    uploaded_at: '2026-08-07T13:50:00Z',
  }];
  const withHistory = () => mockGet.mockImplementation((url: string) =>
    Promise.resolve({ data: url.includes('writable-fields') ? DESCRIPTORS : HISTORY }));

  it('offers no upload, and says who adds wearable data', async () => {
    renderTab({ ownRecord: false, formData: { person_id: 202 } });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    expect(screen.queryByRole('button', { name: /upload/i })).not.toBeInTheDocument();
    expect(document.querySelector('input[type="file"]')).toBeNull();
    expect(screen.getByText(/added by the patient, from their own record/i)).toBeInTheDocument();
  });

  it("does not read or show the viewer's own upload history, or a delete", async () => {
    withHistory();
    renderTab({ ownRecord: false, formData: { person_id: 202 } });
    // The descriptor read is the tab's only request.
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    await Promise.resolve();
    expect(mockGet).not.toHaveBeenCalledWith('/v1/patient-records/wearable-uploads/');
    expect(screen.queryByText('MINE.FIT')).not.toBeInTheDocument();
    expect(screen.queryByTitle('Delete upload')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Uploads/ })).not.toBeInTheDocument();
  });

  it('says only that nothing is synced when the record has no wearable data', async () => {
    renderTab({ ownRecord: false, formData: { person_id: 202 } });
    expect(await screen.findByText('No wearable data synced yet.')).toBeInTheDocument();
    expect(screen.queryByText(/settings icon above/i)).not.toBeInTheDocument();
  });

  it('still shows the wearable fields, and does not point at an upload that is not there', () => {
    renderTab({ ownRecord: false, formData: { person_id: 202, wearable_last_sync_at: '2024-07-01T00:00:00Z' } });
    expect(screen.getByTestId('section-Data Coverage')).toBeInTheDocument();
    expect(screen.queryByText(/settings icon above/i)).not.toBeInTheDocument();
    expect(screen.getByText(/follow from the device data the patient adds/i)).toBeInTheDocument();
  });

  it('points at the settings icon on the own record', () => {
    renderTab({ formData: { person_id: 101 } });
    expect(screen.getByText(/settings icon above to connect a device/i)).toBeInTheDocument();
  });

  it('is what a caller that says nothing gets', async () => {
    render(<WearableTab formData={{ person_id: 202 }} onChange={vi.fn()} />);
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    expect(screen.queryByRole('button', { name: /upload/i })).not.toBeInTheDocument();
  });
});

describe('WearableTab — an upload names the record it was started from (#2819)', () => {
  it("sends the page's person_id with the file", async () => {
    mockPost.mockResolvedValue({ data: { samples_created: 2, duplicates_skipped: 0 } });
    renderTab({ formData: { person_id: 101 } });
    uploadFiles([createFile('oura.zip')]);
    await waitFor(() => expect(mockPost).toHaveBeenCalled());
    const [url, payload] = mockPost.mock.calls[0] as [string, FormData];
    expect(url).toBe('/v1/patient-records/upload-wearable/');
    expect(payload.get('person_id')).toBe('101');
    expect(payload.get('device_type')).toBe('oura');
  });

  it('sends none when the record has no person yet', async () => {
    mockPost.mockResolvedValue({ data: { samples_created: 1, duplicates_skipped: 0 } });
    renderTab({ formData: {} });
    uploadFiles([createFile('oura.zip')]);
    await waitFor(() => expect(mockPost).toHaveBeenCalled());
    expect((mockPost.mock.calls[0][1] as FormData).has('person_id')).toBe(false);
  });

  it("shows the server's refusal", async () => {
    mockPost.mockRejectedValue({ response: { data: { error: 'Wearable uploads go to your own record only.' } } });
    renderTab({ formData: { person_id: 101 } });
    uploadFiles([createFile('oura.zip')]);
    expect(await screen.findByText('Wearable uploads go to your own record only.')).toBeInTheDocument();
  });
});

describe('WearableTab — descriptor-driven', () => {
  it('offers no editable control', async () => {
    renderTab({ formData: { median_daily_steps_30d: 8000, vo2_max_avg_30d: 42 } });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    // Number fields carry role spinbutton, not textbox.
    const inputs = [...screen.queryAllByRole('textbox'),
                    ...screen.queryAllByRole('spinbutton')];
    expect(inputs.length).toBeGreaterThan(0);
    for (const input of inputs) expect(input).toBeDisabled();
  });

  it('explains once that these follow from uploaded readings', async () => {
    // Twenty near-identical reasons differing only by metric name — which the
    // label already carries — would bury the one thing worth reading.
    renderTab();
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    expect(screen.getByText(/a clinician does not enter a median/i)).toBeInTheDocument();
    expect(screen.queryByTestId('reason-median_daily_steps_30d')).not.toBeInTheDocument();
  });

  it('still shows the aggregated values', async () => {
    // Read-only is not hidden: reading these back is the whole purpose of the tab.
    renderTab({ formData: { median_daily_steps_30d: 8000 } });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());

    expect(screen.getByDisplayValue('8000')).toBeInTheDocument();
  });

  it('stays read-only when the descriptor cannot be fetched', async () => {
    mockGet.mockRejectedValue(new Error('offline'));
    renderTab({ formData: { median_daily_steps_30d: 8000 } });

    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    await waitFor(() => {
      const inputs = [...screen.queryAllByRole('textbox'),
                      ...screen.queryAllByRole('spinbutton')];
      expect(inputs.length).toBeGreaterThan(0);
      for (const input of inputs) expect(input).toBeDisabled();
    });
  });
});

/**
 * Sync from Garmin Connect with the patient's own Personal API key (#2794).
 * The key is never kept in the page, so the field empties as soon as the
 * server has accepted a sync. Saving it on the server (#2834) is covered in
 * GarminConnectSync.test.tsx; here the site has not said it can save.
 */
describe('WearableTab — Garmin Connect sync', () => {
  const KEY = 'gcpk_TEST-key.0123456789';
  const SYNCED = {
    samples_created: 210, duplicates_skipped: 30, replaced: 12,
    unmapped_samples: 0, unmapped_metrics: [],
    start_date: '2026-10-24', end_date: '2026-11-22', datasets_failed: [],
  };

  const keyField = () => screen.getByLabelText('Garmin Connect Personal API key') as HTMLInputElement;
  const syncButton = () => screen.getByRole('button', { name: 'Sync' });
  // The button is aria-disabled, not disabled, so it keeps focus through a sync.
  const canSync = () => syncButton().getAttribute('aria-disabled') !== 'true';
  /** The tab as the patient sees it on their own record. */
  const renderOwn = (props: Partial<React.ComponentProps<typeof WearableTab>> = {}) => {
    const view = renderTab({ canSyncOwnDevice: true, ...props });
    // The sync section starts closed; the tests below work with it open.
    fireEvent.click(screen.getByRole('button', { name: /sync past days/i }));
    return view;
  };

  function typeKey(value = KEY) {
    fireEvent.change(keyField(), { target: { value } });
  }

  it('offers Garmin\'s automatic updates (Connect Garmin) to a patient on their own record, where a Garmin app is set up (#2802)', async () => {
    const first = renderTab({ ownRecord: false });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    // A clinician's view of the record never asks for the patient's connection.
    expect(mockGet.mock.calls.some(([url]) => String(url).includes('/v1/garmin/connection/'))).toBe(false);
    first.unmount();

    mockGet.mockImplementation((url: string) => Promise.resolve({
      data: String(url).includes('/v1/garmin/connection/')
        ? { configured: true, connected: false, connected_at: null, last_push_at: null, permissions: [] }
        : [],
    }));
    renderOwn();
    expect(await screen.findByRole('button', { name: 'Connect Garmin' })).toBeInTheDocument();
    // Beside it, not in place of, the sync by Personal API key.
    expect(screen.getByRole('heading', { name: 'Sync past days' })).toBeInTheDocument();
  });

  it('keeps both Garmin ways in under one Garmin heading, the account first (#2832)', async () => {
    mockGet.mockImplementation((url: string) => {
      if (String(url).includes('/v1/garmin/connection/')) {
        return Promise.resolve({
          data: { configured: true, connected: false, connected_at: null, last_push_at: null, permissions: [] },
        });
      }
      if (String(url).includes('/v1/open-wearables/connection/')) {
        return Promise.resolve({
          data: {
            enabled: true, connected: false, devices: 0, code_pending: false, last_sync_at: null, providers: [],
            host: 'https://records.example.org',
          },
        });
      }
      return Promise.resolve({ data: [] });
    });
    renderOwn();
    const garmin = screen.getByRole('region', { name: 'Garmin' });
    const connect = await within(garmin).findByRole('button', { name: 'Connect Garmin' });
    const account = within(garmin).getByRole('heading', { name: 'Automatic updates' });
    const sync = within(garmin).getByRole('heading', { name: 'Sync past days' });
    // Each part says what it is for.
    expect(garmin).toHaveTextContent('from the day you connect');
    expect(garmin).toHaveTextContent('up to 90 past days');
    expect(within(garmin).getByLabelText('Garmin Connect Personal API key')).toBeInTheDocument();
    // The account first, the sync by key under it.
    expect(account.compareDocumentPosition(sync) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(connect.compareDocumentPosition(sync) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // The phone app is a panel of its own, at the top: before Garmin, not inside it.
    const phone = await screen.findByRole('heading', { name: 'Phone health app' });
    expect(garmin).not.toContainElement(phone);
    expect(phone.compareDocumentPosition(garmin) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('shows the Garmin section with the sync by key alone where no Garmin app is set up (#2832)', async () => {
    mockGet.mockImplementation((url: string) => Promise.resolve({
      data: String(url).includes('/v1/garmin/connection/')
        ? { configured: false, connected: false, connected_at: null, last_push_at: null, permissions: [] }
        : [],
    }));
    renderOwn();
    const garmin = screen.getByRole('region', { name: 'Garmin' });
    await waitFor(() => expect(
      mockGet.mock.calls.some(([url]) => String(url).includes('/v1/garmin/connection/'))).toBe(true));
    // Let the answer land before saying what it did not bring.
    await act(async () => {});
    expect(within(garmin).getByRole('heading', { name: 'Sync past days' })).toBeInTheDocument();
    expect(within(garmin).queryByRole('heading', { name: 'Automatic updates' })).not.toBeInTheDocument();
    expect(within(garmin).queryByRole('button', { name: 'Connect Garmin' })).not.toBeInTheDocument();
  });

  it('offers the phone health app panel to a patient on their own record, where it is set up (#2810)', async () => {
    const first = renderTab();
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    // A clinician's view of the record never asks for the patient's connection.
    expect(mockGet.mock.calls.some(([url]) => String(url).includes('/v1/open-wearables/'))).toBe(false);
    expect(screen.queryByText('Phone health app')).not.toBeInTheDocument();
    first.unmount();

    // Asked for on the patient's own record, and not shown where the answer is not a status.
    const second = renderOwn();
    await waitFor(() => expect(
      mockGet.mock.calls.some(([url]) => String(url).includes('/v1/open-wearables/connection/'))).toBe(true));
    expect(screen.queryByText('Phone health app')).not.toBeInTheDocument();
    second.unmount();

    mockGet.mockImplementation((url: string) => Promise.resolve({
      data: String(url).includes('/v1/open-wearables/connection/')
        ? {
          enabled: true, connected: false, devices: 0, code_pending: false, last_sync_at: null, providers: [],
          host: 'https://records.example.org',
        }
        : [],
    }));
    renderOwn();
    expect(await screen.findByRole('button', { name: 'Get a connection code' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Phone health app' })).toBeInTheDocument();
    // Beside the Garmin ways in, not in place of them.
    expect(screen.getByRole('heading', { name: 'Sync past days' })).toBeInTheDocument();
  });

  it('is offered only to a patient on their own record', () => {
    // The server files a sync under whoever is signed in. A clinician on a
    // patient's page must not be asked for a key, nor offered an upload (#2819).
    const clinician = renderTab({ ownRecord: false });
    expect(screen.queryByRole('region', { name: 'Garmin' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Sync past days' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Garmin Connect Personal API key')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /upload/i })).not.toBeInTheDocument();
    clinician.unmount();

    // The federated page is the patient's own record without this site's
    // session: no key sync, and the file upload as before.
    renderTab();
    expect(screen.queryByRole('region', { name: 'Garmin' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Sync past days' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Garmin Connect Personal API key')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^upload$/i })).not.toBeInTheDocument();
  });

  it('asks for the key in a masked field no browser will store, and says it is not stored where the site cannot save', () => {
    renderOwn();
    // Not a password field: that would invite the browser to fill in the
    // saved sign-in password, and to save the key as the site's password.
    expect(keyField().type).toBe('text');
    expect(keyField().className).toContain('[-webkit-text-security:disc]');
    expect(keyField()).toHaveAttribute('autocomplete', 'off');
    expect(keyField()).toHaveAttribute('data-1p-ignore');
    expect(keyField()).toHaveAttribute('data-lpignore', 'true');
    expect(screen.getByText(/used for this sync only and is not stored/i)).toBeInTheDocument();
    expect(screen.getByText(/Settings, Account, Personal API\s+Token/i)).toBeInTheDocument();
  });

  it('cannot sync without a key', () => {
    renderOwn();
    expect(canSync()).toBe(false);
    fireEvent.click(syncButton());
    typeKey('   ');
    expect(canSync()).toBe(false);
    fireEvent.click(syncButton());
    fireEvent.keyDown(keyField(), { key: 'Enter' });
    expect(mockPost).not.toHaveBeenCalled();
    typeKey();
    expect(canSync()).toBe(true);
  });

  it('sends the key, the range and the local today, then clears the key', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 10, 23, 9, 30));
    try {
      mockPost.mockResolvedValue({ data: SYNCED });
      const onRefresh = vi.fn();
      renderOwn({ onRefresh });
      const historyReads = () =>
        mockGet.mock.calls.filter(([url]) => String(url).includes('wearable-uploads')).length;
      await waitFor(() => expect(historyReads()).toBe(1));

      typeKey(`  ${KEY} `);
      fireEvent.change(screen.getByLabelText('Range'), { target: { value: '90' } });
      fireEvent.click(syncButton());

      await waitFor(() => {
        // Nothing here has said the site can save a key, so the sync is a one-off (#2834).
        expect(mockPost).toHaveBeenCalledWith('/v1/patient-records/sync-garmin/', {
          api_key: KEY, remember: false, days: 90, end_date: '2026-11-23',
        });
      });
      await waitFor(() => {
        expect(screen.getByText(
          'Synced 2026-10-24 to 2026-11-22: 210 new values, 12 replaced, 30 already stored.',
        )).toBeInTheDocument();
      });
      expect(keyField().value).toBe('');
      expect(onRefresh).toHaveBeenCalledTimes(1);
      // The sync is a row in the upload history, so the history is read again.
      await waitFor(() => expect(historyReads()).toBe(2));
    } finally {
      vi.useRealTimers();
    }
  });

  it('reads the charts again after a sync, though the last-sync day has not moved', async () => {
    mockPost.mockResolvedValue({ data: SYNCED });
    const onRefresh = vi.fn();
    renderOwn({
      onRefresh,
      formData: { person_id: 7, wearable_last_sync_at: '2026-11-22T00:00:00Z', median_daily_steps_30d: 5400 },
    });
    const chartReads = () => mockGet.mock.calls.filter(([url, config]) =>
      String(url).includes('/wearable-metric/') && config?.params?.field === 'median_daily_steps_30d').length;
    await waitFor(() => expect(chartReads()).toBe(1));
    typeKey();
    fireEvent.click(syncButton());
    await waitFor(() => expect(chartReads()).toBe(2));
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it('defaults to 30 days and syncs on Enter', async () => {
    mockPost.mockResolvedValue({ data: { ...SYNCED, samples_created: 1, replaced: 0, duplicates_skipped: 0 } });
    renderOwn();
    typeKey();
    fireEvent.keyDown(keyField(), { key: 'Enter' });
    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
    expect(mockPost.mock.calls[0][1]).toMatchObject({ api_key: KEY, days: 30 });
    await waitFor(() => {
      expect(screen.getByText('Synced 2026-10-24 to 2026-11-22: 1 new value.')).toBeInTheDocument();
    });
  });

  it('does not reload the record when nothing changed', async () => {
    mockPost.mockResolvedValue({
      data: { ...SYNCED, samples_created: 0, replaced: 0, duplicates_skipped: 240 },
    });
    const onRefresh = vi.fn();
    renderOwn({ onRefresh });
    typeKey();
    fireEvent.click(syncButton());
    await waitFor(() => {
      expect(screen.getByText(/0 new values, 240 already stored/)).toBeInTheDocument();
    });
    expect(onRefresh).not.toHaveBeenCalled();
  });

  it('names the data Garmin did not return', async () => {
    mockPost.mockResolvedValue({ data: { ...SYNCED, datasets_failed: ['sleep', 'hrv', 'vo2_max'] } });
    renderOwn();
    typeKey();
    fireEvent.click(syncButton());
    await waitFor(() => {
      expect(screen.getByText(/Garmin did not return sleep, HRV, VO₂ max for this range/)).toBeInTheDocument();
    });
  });

  it('names metrics the server has no mapping for', async () => {
    mockPost.mockResolvedValue({ data: { ...SYNCED, unmapped_metrics: ['vo2_max'] } });
    renderOwn();
    typeKey();
    fireEvent.click(syncButton());
    await waitFor(() => {
      expect(screen.getByText('Not stored: VO\u2082 Max. This site cannot store this metric yet.')).toBeInTheDocument();
    });
  });

  it("shows the server's reason when the key is refused, and keeps the key to correct", async () => {
    mockPost.mockRejectedValue({ response: { status: 400, data: { error: 'Garmin did not accept this API key.' } } });
    const onRefresh = vi.fn();
    renderOwn({ onRefresh });
    typeKey();
    fireEvent.click(syncButton());
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('Garmin did not accept this API key.');
    });
    expect(keyField().value).toBe(KEY);
    expect(onRefresh).not.toHaveBeenCalled();
    expect(canSync()).toBe(true);
    // Focus is back on the field that has to be corrected.
    expect(keyField()).toHaveFocus();
  });

  it('shows the throttle message, which arrives as detail', async () => {
    mockPost.mockRejectedValue({
      response: { status: 429, data: { detail: 'Request was throttled. Expected available in 120 seconds.' } },
    });
    renderOwn();
    typeKey();
    fireEvent.click(syncButton());
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/throttled/));
  });

  it('falls back to a plain message when the request never reached the server', async () => {
    mockPost.mockRejectedValue(new Error('Network Error'));
    renderOwn();
    typeKey();
    fireEvent.click(syncButton());
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Sync failed. Please try again.'));
  });

  it('sends one request however often Sync is pressed while it runs', async () => {
    let finish: (value: unknown) => void = () => {};
    mockPost.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    renderOwn();
    typeKey();
    fireEvent.click(syncButton());
    const busy = await screen.findByRole('button', { name: 'Syncing...' });
    expect(busy).toHaveAttribute('aria-disabled', 'true');
    // Said to a screen reader too, not only on the button.
    expect(screen.getByText(/Syncing with Garmin Connect/)).toBeInTheDocument();
    expect(keyField()).toHaveAttribute('readonly');
    fireEvent.click(busy);
    fireEvent.keyDown(keyField(), { key: 'Enter' });
    expect(mockPost).toHaveBeenCalledTimes(1);
    finish({ data: SYNCED });
    await waitFor(() => expect(keyField().value).toBe('')); // key cleared
    expect(canSync()).toBe(false);
    expect(screen.queryByText(/Syncing with Garmin Connect/)).not.toBeInTheDocument();
  });

  it('says whose record the page shows, so the server can refuse another person\'s', async () => {
    mockPost.mockResolvedValue({ data: SYNCED });
    renderOwn({ formData: { person_id: 4321 } });
    typeKey();
    fireEvent.click(syncButton());
    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
    expect(mockPost.mock.calls[0][1]).toMatchObject({ api_key: KEY, person_id: 4321 });
  });

  it('holds uploads and deletes while a sync runs', async () => {
    mockGet.mockImplementation((url: string) => Promise.resolve({
      data: url.includes('writable-fields') ? DESCRIPTORS : [{
        id: 7, device_type: 'garmin', filename: 'day.fit', samples_created: 1,
        duplicates_skipped: 0, sample_summary: [], uploaded_at: '2026-11-20T10:00:00Z',
      }],
    }));
    let finish: (value: unknown) => void = () => {};
    mockPost.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    renderOwn();
    const upload = screen.getByRole('button', { name: 'Choose Oura export' });
    await openUploads();
    const remove = await screen.findByTitle('Delete upload');
    expect(upload).toBeEnabled();

    typeKey();
    fireEvent.click(syncButton());
    await screen.findByRole('button', { name: 'Syncing...' });
    expect(upload).toBeDisabled();
    expect(remove).toBeDisabled();
    finish({ data: SYNCED });
    await waitFor(() => expect(upload).toBeEnabled());
    expect(remove).toBeEnabled();
  });

  it('cannot sync while a file upload runs', async () => {
    let finish: (value: unknown) => void = () => {};
    mockPost.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    renderOwn();
    typeKey();
    expect(canSync()).toBe(true);
    uploadFiles([createFile('oura.zip')]);
    await waitFor(() => expect(canSync()).toBe(false));
    fireEvent.click(syncButton());
    expect(mockPost).toHaveBeenCalledTimes(1); // the upload only
    finish({ data: { samples_created: 1, duplicates_skipped: 0 } });
    await waitFor(() => expect(canSync()).toBe(true));
  });

  it("ends at the reader's own today, not the server's or UTC's", async () => {
    // 00:30 on New Year's Day in Auckland is still 30 December in UTC: the
    // last whole day for this reader is 31 December.
    const zone = process.env.TZ;
    process.env.TZ = 'Pacific/Auckland';
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2027, 0, 1, 0, 30));
    try {
      mockPost.mockResolvedValue({ data: SYNCED });
      renderOwn();
      typeKey();
      fireEvent.click(syncButton());
      await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
      expect(mockPost.mock.calls[0][1]).toMatchObject({ end_date: '2027-01-01' });
    } finally {
      vi.useRealTimers();
      if (zone === undefined) delete process.env.TZ; else process.env.TZ = zone;
    }
  });
});

describe('WearableTab — every 30-day value says Accepted or Provisional (#2835)', () => {
  /** The tab with the record's provisional marks, as the patient page provides them. */
  async function renderMarked(formData: Record<string, unknown>, marks: Record<string, number> = {}) {
    const view = render(
      <ProvisionalContext.Provider value={{ marks, patientMode: false }}>
        <WearableTab formData={formData} onChange={vi.fn()} onRefresh={vi.fn()} ownRecord />
      </ProvisionalContext.Provider>,
    );
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    return view;
  }
  afterEach(() => { window.history.replaceState({}, '', '/'); });
  const openTab = (key: string) => fireEvent.click(screen.getByTestId(`wearable-subtab-${key}`));

  it('marks a metric that has a value and no provisional mark Accepted', async () => {
    await renderMarked({ median_daily_steps_30d: 8000 });

    const badge = screen.getByTestId('accepted-median_daily_steps_30d');
    expect(badge).toHaveTextContent('Accepted');
    expect(badge.title).toMatch(/code mapping is approved/);
    expect(screen.queryByTestId('provisional-median_daily_steps_30d')).not.toBeInTheDocument();
  });

  it('marks a metric the record holds as a proposal Provisional, and not Accepted', async () => {
    await renderMarked(
      { median_daily_steps_30d: 8000, vo2_max_avg_30d: 42, resting_heart_rate_avg_30d: 61 },
      { median_daily_steps_30d: 70, vo2_max_avg_30d: 80 },
    );

    expect(screen.getByTestId('provisional-median_daily_steps_30d').textContent).toBe('Provisional 70%');
    expect(screen.queryByTestId('accepted-median_daily_steps_30d')).not.toBeInTheDocument();
    openTab('heart');
    expect(screen.getByTestId('provisional-vo2_max_avg_30d').textContent).toBe('Provisional 80%');
    expect(screen.queryByTestId('accepted-vo2_max_avg_30d')).not.toBeInTheDocument();
    // The value beside them came in under an approved mapping.
    expect(screen.getByTestId('accepted-resting_heart_rate_avg_30d')).toBeInTheDocument();
  });

  it('marks the sleep-stage, heart-rate and body fields Provisional or Accepted like the rest', async () => {
    await renderMarked(
      { deep_sleep_hours_avg_30d: 1.4, heart_rate_max_avg_30d: 150, systolic_bp_avg_30d: 118, body_fat_pct_avg_30d: 18 },
      { deep_sleep_hours_avg_30d: 70, systolic_bp_avg_30d: 70 },
    );

    openTab('sleep');
    expect(screen.getByTestId('provisional-deep_sleep_hours_avg_30d').textContent).toBe('Provisional 70%');
    openTab('heart');
    expect(screen.getByTestId('provisional-systolic_bp_avg_30d').textContent).toBe('Provisional 70%');
    expect(screen.getByTestId('accepted-heart_rate_max_avg_30d')).toBeInTheDocument();
    openTab('body');
    expect(screen.getByTestId('accepted-body_fat_pct_avg_30d')).toBeInTheDocument();
  });

  it('shows skin temperature against the wearer\'s baseline on the Body tab, below nought included', async () => {
    await renderMarked({ skin_temp_deviation_avg_30d: '-0.12', body_fat_pct_avg_30d: 18 }, {});

    openTab('body');
    expect(screen.getByText(/Skin Temp\. vs Baseline/)).toBeInTheDocument();
    expect(screen.getByTestId('accepted-skin_temp_deviation_avg_30d')).toBeInTheDocument();
    expect(screen.getByDisplayValue('-0.12')).toBeInTheDocument();
  });

  it('marks a metric with no value neither', async () => {
    await renderMarked({
      median_daily_steps_30d: null, vo2_max_avg_30d: '', resting_heart_rate_avg_30d: 61,
    });

    for (const name of ['median_daily_steps_30d', 'vo2_max_avg_30d', 'body_mass_avg_30d']) {
      expect(screen.queryByTestId(`accepted-${name}`)).not.toBeInTheDocument();
      expect(screen.queryByTestId(`provisional-${name}`)).not.toBeInTheDocument();
    }
    openTab('heart');
    expect(screen.getAllByText('Accepted')).toHaveLength(1);
  });

  it('does not show an activity trend tile', async () => {
    await renderMarked({ activity_trend_30d: 'stable', median_daily_steps_30d: 9000 });
    // Whatever the marker: no tile, accepted or provisional, carries the field.
    expect(screen.queryByText('Activity Trend')).not.toBeInTheDocument();
    expect(screen.queryByTestId('accepted-activity_trend_30d')).not.toBeInTheDocument();
    expect(screen.queryByTestId('provisional-activity_trend_30d')).not.toBeInTheDocument();
    expect(document.querySelector('[data-testid*="activity_trend"]')).toBeNull();
    expect(screen.getByTestId('accepted-median_daily_steps_30d')).toBeInTheDocument();
  });

  it('marks the coverage figures when the readings behind them are provisional', async () => {
    await renderMarked(
      { wearable_last_sync_at: '2026-11-20T00:00:00Z', wearable_coverage_ratio_30d: 0.5 },
      { wearable_last_sync_at: 70, wearable_coverage_ratio_30d: 70 });
    expect(screen.getByTestId('provisional-wearable_last_sync_at')).toHaveTextContent('Provisional 70%');
    expect(screen.getByTestId('provisional-wearable_coverage_ratio_30d')).toBeInTheDocument();
  });

  it('counts zero as a value', async () => {
    await renderMarked({ flights_climbed_per_day_30d: 0 });
    expect(screen.getByTestId('accepted-flights_climbed_per_day_30d')).toBeInTheDocument();
  });

  it('says what the two marks mean, once, in the note above the values', async () => {
    await renderMarked({});
    const note = screen.getByText(/a clinician does not enter a median/i);
    expect(note).toHaveTextContent(
      /Each value is marked Accepted or Provisional\. Provisional means the readings behind it have been stored and are not yet confirmed\./);
    // Shown to the patient on their own record: no curator's words.
    expect(note).not.toHaveTextContent(/mapping/i);
  });
});

describe('WearableTab — samples stored as provisional or still waiting (#2835)', () => {
  it('says how many uploaded samples are provisional', async () => {
    mockPost.mockResolvedValue({ data: { samples_created: 5, duplicates_skipped: 0, provisional_samples: 3 } });
    renderTab();
    uploadFiles([createFile('oura.zip')]);

    expect(await screen.findByText(
      'Uploaded 5 samples. 3 are provisional: stored, and not yet confirmed.')).toBeInTheDocument();
  });

  it('adds them up across the files of one upload, after the duplicates', async () => {
    mockPost
      .mockResolvedValueOnce({ data: { samples_created: 2, duplicates_skipped: 1, provisional_samples: 1 } })
      .mockResolvedValueOnce({ data: { samples_created: 3, duplicates_skipped: 0 } });
    renderTab();
    uploadFiles([createFile('a.zip'), createFile('b.zip')]);

    expect(await screen.findByText(
      'Uploaded 5 samples (1 duplicate skipped). 1 is provisional: stored, and not yet confirmed.')).toBeInTheDocument();
  });

  it('says how many uploaded samples are stored and still waiting', async () => {
    mockPost.mockResolvedValue({ data: { samples_created: 5, duplicates_skipped: 0, unresolved_samples: 2 } });
    renderTab();
    uploadFiles([createFile('oura.zip')]);

    expect(await screen.findByText(
      'Uploaded 5 samples. 2 are stored and waiting to be matched to a standard code.')).toBeInTheDocument();
  });

  it('says both counts as the server gives them: separate readings, provisional first', async () => {
    mockPost.mockResolvedValue({
      data: { samples_created: 9, duplicates_skipped: 0, unresolved_samples: 5, provisional_samples: 3 },
    });
    renderTab();
    uploadFiles([createFile('oura.zip')]);

    expect(await screen.findByText(
      'Uploaded 9 samples. 3 are provisional: stored, and not yet confirmed. 5 are stored and waiting to be matched to a standard code.',
    )).toBeInTheDocument();
  });

  it('re-reads the record when an upload stored nothing new and settled earlier readings', async () => {
    mockPost.mockResolvedValue({ data: { samples_created: 0, duplicates_skipped: 5, settled_rows: 12 } });
    const onRefresh = vi.fn();
    renderTab({ onRefresh });
    uploadFiles([createFile('oura.zip')]);

    await screen.findByText(/Uploaded 0 samples/);
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it('says nothing about provisional samples when the upload stored none', async () => {
    mockPost.mockResolvedValue({ data: { samples_created: 5, duplicates_skipped: 0 } });
    renderTab();
    uploadFiles([createFile('oura.zip')]);

    expect(await screen.findByText('Uploaded 5 samples')).toBeInTheDocument();
    expect(screen.queryByText(/provisional: stored/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/waiting to be matched/i)).not.toBeInTheDocument();
  });

  const SYNCED = {
    samples_created: 210, duplicates_skipped: 30, replaced: 12, unmapped_metrics: [],
    start_date: '2026-10-24', end_date: '2026-11-22', datasets_failed: [],
  };

  async function sync(data: Record<string, unknown>) {
    mockPost.mockResolvedValue({ data });
    renderTab({ canSyncOwnDevice: true });
    fireEvent.click(screen.getByRole('button', { name: /sync past days/i }));
    fireEvent.change(screen.getByLabelText('Garmin Connect Personal API key'), { target: { value: 'gcpk_TEST-key' } });
    fireEvent.click(screen.getByRole('button', { name: 'Sync' }));
    await waitFor(() => expect(mockPost).toHaveBeenCalled());
  }

  it('says how many synced values are provisional', async () => {
    await sync({ ...SYNCED, provisional_samples: 40 });

    expect(await screen.findByText(
      'Synced 2026-10-24 to 2026-11-22: 210 new values, 12 replaced, 30 already stored. '
      + '40 are provisional: stored, and not yet confirmed.')).toBeInTheDocument();
  });

  it('says how many synced values are stored and still waiting, after the provisional ones', async () => {
    await sync({ ...SYNCED, unresolved_samples: 30, unresolved_metrics: ['vo2_max', 'spo2'], provisional_samples: 40 });

    expect(await screen.findByText(
      'Synced 2026-10-24 to 2026-11-22: 210 new values, 12 replaced, 30 already stored. '
      + '40 are provisional: stored, and not yet confirmed. 30 are stored and waiting to be matched to a standard code.')).toBeInTheDocument();
  });

  it('says how many synced values wait when none is provisional', async () => {
    await sync({ ...SYNCED, unresolved_samples: 1, unresolved_metrics: ['vo2_max'] });

    expect(await screen.findByText(
      'Synced 2026-10-24 to 2026-11-22: 210 new values, 12 replaced, 30 already stored. '
      + '1 is stored and waiting to be matched to a standard code.')).toBeInTheDocument();
  });

  it('says nothing about provisional values when the sync stored none', async () => {
    await sync(SYNCED);

    expect(await screen.findByText(
      'Synced 2026-10-24 to 2026-11-22: 210 new values, 12 replaced, 30 already stored.')).toBeInTheDocument();
    expect(screen.queryByText(/provisional: stored/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/waiting to be matched/i)).not.toBeInTheDocument();
  });
});

describe('WearableTab — uploads sit in the section of their device (#2861)', () => {
  const upload = (id: number, device_type: string, filename: string) => ({
    id, device_type, filename, samples_created: 2, duplicates_skipped: 0,
    sample_summary: [{ metric: 'steps', date: '2026-11-20', value: 9000 }],
    uploaded_at: '2026-11-20T10:00:00Z',
  });
  const HISTORY = [
    upload(1, 'garmin', 'garmin-a.fit'), upload(2, 'garmin', 'garmin-b.fit'),
    upload(3, 'apple', 'export.zip'), upload(4, 'android', 'Phone health app 2026-11'),
    upload(5, 'fitbit', 'ring.csv'),
  ];
  const connection = (enabled: boolean) => ({
    enabled, connected: false, devices: 0, code_pending: false, code_expires_at: null,
    last_connected_at: null, last_sync_at: null, providers: [], host: 'https://example.test',
  });
  function load(phoneEnabled: boolean) {
    mockGet.mockImplementation((url: string) => {
      if (url.includes('writable-fields')) return Promise.resolve({ data: DESCRIPTORS });
      if (url.includes('wearable-uploads')) return Promise.resolve({ data: HISTORY });
      if (url.includes('open-wearables')) return Promise.resolve({ data: connection(phoneEnabled) });
      return Promise.resolve({ data: {} });
    });
  }
  const within_ = (testId: string) => within(screen.getByTestId(testId));

  it("puts Garmin's uploads at the bottom of the Garmin section, closed", async () => {
    load(true);
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } });

    const garmin = await screen.findByTestId('uploads-garmin');
    const section = garmin.closest('section')!;
    expect(within(section).getByRole('heading', { name: 'Garmin' })).toBeInTheDocument();
    // Last in the section, after the account link and the key sync.
    expect(section.lastElementChild!.lastElementChild).toBe(garmin);
    expect(within(garmin).getByRole('button', { name: 'Uploads (2)' })).toHaveAttribute('aria-expanded', 'false');
    expect(within(garmin).queryByText('garmin-a.fit')).not.toBeInTheDocument();

    fireEvent.click(within(garmin).getByRole('button', { name: 'Uploads (2)' }));
    expect(within(garmin).getByText('garmin-a.fit')).toBeInTheDocument();
    expect(within(garmin).getByText('garmin-b.fit')).toBeInTheDocument();
    expect(within(garmin).queryByText('export.zip')).not.toBeInTheDocument();
  });

  it("puts Apple Health's and Android's in the phone-app section", async () => {
    load(true);
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } });

    const phone = await screen.findByTestId('uploads-phone');
    expect(within(phone.closest('section')!).getByRole('heading', { name: 'Phone health app' })).toBeInTheDocument();
    fireEvent.click(within(phone).getByRole('button', { name: 'Uploads (2)' }));
    expect(within(phone).getByText('export.zip')).toBeInTheDocument();
    expect(within(phone).getByText('Phone health app 2026-11')).toBeInTheDocument();
    expect(within(phone).queryByText('garmin-a.fit')).not.toBeInTheDocument();
  });

  it("puts an Apple Watch's sync history in the phone-app section too (#3390)", async () => {
    mockGet.mockImplementation((url: string) => {
      if (url.includes('writable-fields')) return Promise.resolve({ data: DESCRIPTORS });
      if (url.includes('wearable-uploads')) {
        return Promise.resolve({ data: [
          upload(6, 'apple', 'Open Wearables sync (iPhone) 2026-11'),
          upload(7, 'watch', 'Open Wearables sync (Apple Watch) 2026-11'),
        ] });
      }
      if (url.includes('open-wearables')) return Promise.resolve({ data: connection(true) });
      return Promise.resolve({ data: {} });
    });
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } });

    const phone = await screen.findByTestId('uploads-phone');
    fireEvent.click(within(phone).getByRole('button', { name: 'Uploads (2)' }));
    expect(within(phone).getByText('Open Wearables sync (Apple Watch) 2026-11')).toBeInTheDocument();
    expect(screen.queryByTestId('uploads-other')).not.toBeInTheDocument();
  });

  it('keeps an upload nothing above has a section for, in a closed block of its own', async () => {
    load(true);
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } });

    const other = await screen.findByTestId('uploads-other');
    expect(other.closest('section')).toBeNull();
    fireEvent.click(within(other).getByRole('button', { name: 'Uploads (1)' }));
    expect(within(other).getByText('ring.csv')).toBeInTheDocument();
  });

  it('leaves the phone uploads reachable where connecting a phone is not set up', async () => {
    load(false);
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } });

    await screen.findByTestId('uploads-garmin');
    await waitFor(() => expect(screen.queryByTestId('uploads-phone')).not.toBeInTheDocument());
    const other = await screen.findByTestId('uploads-other');
    expect(within(other).getByRole('button', { name: 'Uploads (3)' })).toBeInTheDocument();
  });

  it('gathers every upload in the closed block where no device section is offered at all', async () => {
    load(true);
    renderTab({ formData: { person_id: 101 } });      // the embedded page: no Garmin, no phone panel

    const other = await screen.findByTestId('uploads-other');
    expect(within(other).getByRole('button', { name: 'Uploads (5)' })).toBeInTheDocument();
    expect(screen.queryByTestId('uploads-garmin')).not.toBeInTheDocument();
    expect(screen.queryByTestId('uploads-phone')).not.toBeInTheDocument();
  });

  it('lists a device\'s days as one list, newest first, each closed until clicked', async () => {
    const history = [
      {
        id: 7, device_type: 'oura', filename: 'Oura Ring sync 2026-10', samples_created: 2,
        duplicates_skipped: 0, uploaded_at: '2026-10-30T10:00:00Z',
        sample_summary: [
          { metric: 'steps', date: '2026-11-28', value: 4000 },
          { metric: 'resting_hr', date: '2026-10-30', value: 55 },
        ],
      },
      {
        id: 8, device_type: 'oura', filename: 'Oura Ring sync 2026-11', samples_created: 3,
        duplicates_skipped: 0, uploaded_at: '2026-11-30T10:00:00Z',
        sample_summary: [
          { metric: 'steps', date: '2026-11-28', value: 5000 },
          { metric: 'steps', date: '2026-11-30', value: 9000 },
          { metric: 'resting_hr', date: '2026-11-30', value: 51 },
        ],
      },
    ];
    mockGet.mockImplementation((url: string) => Promise.resolve({
      data: url.includes('writable-fields') ? DESCRIPTORS : url.includes('wearable-uploads') ? history : {},
    }));
    renderTab({ ownRecord: true });
    const oura = await screen.findByTestId('uploads-oura');
    fireEvent.click(within(oura).getByRole('button', { name: 'Uploads (2)' }));
    const merged = within(await within(oura).findByTestId('days-oura'));
    const days = merged.getAllByRole('button').map(b => b.textContent ?? '');
    // Both uploads' days in one list, newest first.
    expect(days.map(text => text.slice(0, 10))).toEqual(['2026-11-30', '2026-11-28', '2026-10-30']);
    expect(merged.queryByText('51 bpm')).not.toBeInTheDocument();
    fireEvent.click(merged.getByRole('button', { name: /2026-11-30/ }));
    expect(merged.getByText('51 bpm')).toBeInTheDocument();
    // A day two uploads hold is the newest upload's value.
    fireEvent.click(merged.getByRole('button', { name: /2026-11-28/ }));
    expect(merged.getByText('5,000')).toBeInTheDocument();
    expect(merged.queryByText('4,000')).not.toBeInTheDocument();
  });

  it('opens an upload to its samples and deletes it from inside its section', async () => {
    load(true);
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    mockDelete.mockResolvedValue({ data: {} });
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } });

    const garmin = await screen.findByTestId('uploads-garmin');
    fireEvent.click(within(garmin).getByRole('button', { name: 'Uploads (2)' }));
    fireEvent.click(within(garmin).getByText('garmin-a.fit'));
    fireEvent.click((await within(garmin).findAllByRole('button', { name: /2026-11-20/ }))[0]);
    expect((await within(garmin).findAllByText('9,000'))[0]).toBeInTheDocument();

    fireEvent.click(within(garmin).getByRole('button', { name: 'Delete upload garmin-a.fit' }));
    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith('/v1/patient-records/wearable-uploads/1/'));
    await waitFor(() => expect(within_('uploads-garmin').getByRole('button', { name: 'Uploads (1)' })).toBeInTheDocument());
  });

  it('shows nothing for a section with no uploads', async () => {
    mockGet.mockImplementation((url: string) => Promise.resolve({
      data: url.includes('writable-fields') ? DESCRIPTORS : url.includes('open-wearables') ? connection(true) : [],
    }));
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    expect(screen.queryByRole('button', { name: /^Uploads/ })).not.toBeInTheDocument();
  });
});

describe('WearableTab — WHOOP', () => {
  const whoopStatus = (over: Record<string, unknown> = {}) => ({
    configured: true, connected: false, connected_at: null, last_sync_at: null, synced_through: null, ...over,
  });
  function serve(status: unknown, history: unknown[] = []) {
    mockGet.mockImplementation((url: string) => Promise.resolve({
      data: url.includes('writable-fields') ? DESCRIPTORS
        : url.includes('wearable-uploads') ? history
          : url.includes('/v1/whoop/connection/') ? status : [],
    }));
  }

  it('has its section directly below the Oura Ring section, behind the gear', async () => {
    serve(whoopStatus());
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } });
    const whoop = await screen.findByRole('region', { name: 'WHOOP' });
    expect(screen.getByRole('region', { name: 'Oura Ring' }).nextElementSibling).toBe(whoop);
    expect(within(whoop).getByRole('button', { name: 'Connect WHOOP' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Wearable settings' }));
    expect(screen.queryByRole('region', { name: 'WHOOP' })).not.toBeInTheDocument();
  });

  it('is offered only where the account part is: the signed-in person on their own record', async () => {
    serve(whoopStatus());
    renderTab({ ownRecord: true, canSyncOwnDevice: false, formData: { person_id: 101 } });
    expect(await screen.findByRole('region', { name: 'Oura Ring' })).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'WHOOP' })).not.toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalledWith(expect.stringContaining('/v1/whoop/connection/'));
  });

  it('shows no section where no WHOOP app is set up and nothing was synced', async () => {
    serve(whoopStatus({ configured: false }));
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } });
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith(expect.stringContaining('/v1/whoop/connection/')));
    await act(async () => {});
    expect(screen.queryByRole('region', { name: 'WHOOP' })).not.toBeInTheDocument();
  });

  it('opens the settings by itself on the way back from the WHOOP consent page', async () => {
    window.history.pushState({}, '', '/?whoop=denied');
    try {
      serve(whoopStatus());
      renderTab({ canSyncOwnDevice: true }, { openSetup: false });
      expect(screen.getByRole('button', { name: 'Wearable settings' })).toHaveAttribute('aria-expanded', 'true');
      const whoop = await screen.findByRole('region', { name: 'WHOOP' });
      expect(within(whoop).getByText(/access was not approved on WHOOP/)).toBeInTheDocument();
    } finally {
      window.history.pushState({}, '', '/');
    }
  });

  it('lists its sync history in its own section, named WHOOP', async () => {
    serve(whoopStatus({ connected: true, connected_at: '2026-11-20T10:00:00Z', last_sync_at: new Date().toISOString() }), [{
      id: 11, device_type: 'whoop', filename: 'WHOOP sync 2026-11', samples_created: 1, duplicates_skipped: 0,
      sample_summary: [{ metric: 'resting_hr', date: '2026-11-20', value: 52 }],
      uploaded_at: '2026-11-20T10:00:00Z',
    }]);
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } });
    const list = await screen.findByTestId('uploads-whoop');
    expect(await screen.findByRole('region', { name: 'WHOOP' })).toContainElement(list);
    expect(screen.queryByTestId('uploads-other')).not.toBeInTheDocument();
  });
});

describe('WearableTab — Oura Ring export (#2889)', () => {
  const ouraUpload = {
    id: 9, device_type: 'oura', filename: 'oura-export.zip', samples_created: 4, duplicates_skipped: 0,
    sample_summary: [{ metric: 'steps', date: '2026-11-20', value: 9000 }],
    uploaded_at: '2026-11-20T10:00:00Z',
  };
  const garminUpload = { ...ouraUpload, id: 8, device_type: 'garmin', filename: 'garmin-a.fit' };
  const ouraSection = () => screen.getByRole('region', { name: 'Oura Ring' });
  const ouraInput = () => within(ouraSection()).getByLabelText('Oura export files') as HTMLInputElement;

  function loadHistory(history: unknown[]) {
    mockGet.mockImplementation((url: string) => Promise.resolve({
      data: url.includes('writable-fields') ? DESCRIPTORS : url.includes('wearable-uploads') ? history : [],
    }));
  }

  it('sits directly below the Garmin section', () => {
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } });
    const garmin = screen.getByRole('region', { name: 'Garmin' });
    expect(garmin.nextElementSibling).toBe(ouraSection());
  });

  it('is offered on the patient\'s own record only', () => {
    renderTab({ ownRecord: false, canSyncOwnDevice: false, formData: { person_id: 202 } });
    expect(screen.queryByRole('region', { name: 'Oura Ring' })).not.toBeInTheDocument();
  });

  it('uploads the chosen export as oura, for the page\'s record, and says so in its own section', async () => {
    mockPost.mockResolvedValue({ data: { samples_created: 12, duplicates_skipped: 2 } });
    const onRefresh = vi.fn();
    renderTab({ onRefresh, formData: { person_id: 101 } });

    fireEvent.change(ouraInput(), { target: { files: [createFile('oura-export.zip')] } });

    await waitFor(() => expect(mockPost).toHaveBeenCalled());
    const [url, payload] = mockPost.mock.calls[0] as [string, FormData];
    expect(url).toBe('/v1/patient-records/upload-wearable/');
    expect(payload.get('device_type')).toBe('oura');
    expect(payload.get('person_id')).toBe('101');
    expect(await within(ouraSection()).findByText(/uploaded 12 samples \(2 duplicates skipped\)/i)).toBeInTheDocument();
    // Not repeated beside the Upload button at the top.
    expect(screen.getAllByText(/uploaded 12 samples/i)).toHaveLength(1);
    expect(onRefresh).toHaveBeenCalled();
  });

  it('reads one of the export\'s CSV files too, several at once', async () => {
    mockPost.mockResolvedValue({ data: { samples_created: 1, duplicates_skipped: 0 } });
    renderTab();
    fireEvent.change(ouraInput(), {
      target: { files: [createFile('dailyactivity.csv'), createFile('sleepmodel.csv')] },
    });
    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(2));
    for (const call of mockPost.mock.calls) expect((call[1] as FormData).get('device_type')).toBe('oura');
  });

  it('refuses another file type without sending anything', async () => {
    renderTab();
    fireEvent.change(ouraInput(), { target: { files: [createFile('activity.fit')] } });
    expect(await within(ouraSection()).findByRole('alert')).toHaveTextContent(/oura export \(\.zip\) or one of its \.csv files/i);
    expect(mockPost).not.toHaveBeenCalled();
  });

  it('shows the server\'s refusal in its own section', async () => {
    mockPost.mockRejectedValue({ response: { data: { error: 'Failed to parse file.' } } });
    renderTab();
    fireEvent.change(ouraInput(), { target: { files: [createFile('oura.zip')] } });
    expect(await within(ouraSection()).findByRole('alert')).toHaveTextContent('Failed to parse file.');
    expect(screen.getAllByText('Failed to parse file.')).toHaveLength(1);
  });

  it('lists its uploads, collapsed, in its own section and not in the leftovers', async () => {
    loadHistory([garminUpload, ouraUpload]);
    renderTab({ canSyncOwnDevice: true, formData: { person_id: 101 } });

    const list = await screen.findByTestId('uploads-oura');
    expect(ouraSection()).toContainElement(list);
    const toggle = within(list).getByRole('button', { name: 'Uploads (1)' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(within(list).queryByText('oura-export.zip')).not.toBeInTheDocument();
    expect(screen.queryByTestId('uploads-other')).not.toBeInTheDocument();

    fireEvent.click(toggle);
    expect(within(list).getByText('oura-export.zip')).toBeInTheDocument();
    // The section already names the device: no badge repeats it.
    expect(within(list).queryByText('Oura')).not.toBeInTheDocument();
  });

  it('deletes an upload from inside its section', async () => {
    loadHistory([ouraUpload]);
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    mockDelete.mockResolvedValue({ data: {} });
    renderTab({ formData: { person_id: 101 } });

    const list = await screen.findByTestId('uploads-oura');
    fireEvent.click(within(list).getByRole('button', { name: 'Uploads (1)' }));
    fireEvent.click(within(list).getByRole('button', { name: 'Delete upload oura-export.zip' }));
    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith('/v1/patient-records/wearable-uploads/9/'));
    await waitFor(() => expect(screen.queryByTestId('uploads-oura')).not.toBeInTheDocument());
  });

  it('says how many files were stored when a later one fails, and re-reads the record', async () => {
    mockPost
      .mockResolvedValueOnce({ data: { samples_created: 2, duplicates_skipped: 0 } })
      .mockRejectedValueOnce({ response: { data: { error: 'No Oura export files found.' } } });
    const onRefresh = vi.fn();
    renderTab({ onRefresh });
    fireEvent.change(ouraInput(), { target: { files: [createFile('a.csv'), createFile('b.csv')] } });

    expect(await within(ouraSection()).findByRole('alert'))
      .toHaveTextContent('No Oura export files found. 1 of 2 files were stored before it failed.');
    expect(onRefresh).toHaveBeenCalled();
  });

  it('is disabled while its own upload is running', async () => {
    let finish: (value: unknown) => void = () => {};
    mockPost.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    renderTab();
    fireEvent.change(ouraInput(), { target: { files: [createFile('oura.zip')] } });
    const button = await within(ouraSection()).findByRole('button', { name: 'Sending...' });
    expect(button).toBeDisabled();
    await act(async () => { finish({ data: { samples_created: 1, duplicates_skipped: 0 } }); });
    expect(within(ouraSection()).getByRole('button', { name: 'Choose Oura export' })).toBeEnabled();
  });
});


describe('WearableTab — sub-tabs', () => {
  afterEach(() => { window.history.replaceState({}, '', '/'); });
  const props = (extra: Record<string, unknown> = {}) => ({ formData: { person_id: 5, sleep_duration_hours_avg_30d: 7, ...extra }, onChange: vi.fn() });

  it('shows one section at a time, remembers the choice in the address, and hides Gait without data', async () => {
    window.history.replaceState({}, '', '/?wtab=sleep');
    render(<WearableTab {...props()} />);
    expect(screen.getByTestId('wearable-subtab-sleep')).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByTestId('wearable-subtab-gait')).toBeNull();
    expect(screen.queryByTestId('section-Activity & Energy (30-Day)')).toBeNull();
    fireEvent.click(screen.getByTestId('wearable-subtab-workouts'));
    expect(new URLSearchParams(window.location.search).get('wtab')).toBe('workouts');
    expect(screen.queryByText('Avg Sleep Duration (hours)')).toBeNull();
  });

  it('opens on Activity for a ?wtab it does not know', () => {
    window.history.replaceState({}, '', '/?wtab=nonsense');
    render(<WearableTab {...props()} />);
    expect(screen.getByTestId('wearable-subtab-activity')).toHaveAttribute('aria-selected', 'true');
  });

  it('keeps a shared ?wtab=gait link: Activity until the gait data arrives, then Gait', () => {
    window.history.replaceState({}, '', '/?wtab=gait');
    const { rerender } = render(<WearableTab {...props()} />);
    expect(screen.getByTestId('wearable-subtab-activity')).toHaveAttribute('aria-selected', 'true');
    expect(new URLSearchParams(window.location.search).get('wtab')).toBe('gait');
    rerender(<WearableTab {...props({ walking_speed_avg_30d: 5.1 })} />);
    expect(screen.getByTestId('wearable-subtab-gait')).toHaveAttribute('aria-selected', 'true');
  });

  it('follows the browser back and forward, through the entries a choice pushes', async () => {
    window.history.replaceState({}, '', '/');
    render(<WearableTab {...props()} />);
    fireEvent.click(screen.getByTestId('wearable-subtab-sleep'));
    fireEvent.click(screen.getByTestId('wearable-subtab-body'));
    expect(screen.getByTestId('wearable-subtab-body')).toHaveAttribute('aria-selected', 'true');
    act(() => { window.history.back(); });
    await waitFor(() => expect(screen.getByTestId('wearable-subtab-sleep')).toHaveAttribute('aria-selected', 'true'));
    act(() => { window.history.forward(); });
    await waitFor(() => expect(screen.getByTestId('wearable-subtab-body')).toHaveAttribute('aria-selected', 'true'));
  });

  it('adds no history entry for the tab already shown', () => {
    window.history.replaceState({}, '', '/?wtab=sleep');
    render(<WearableTab {...props()} />);
    const before = window.history.length;
    fireEvent.click(screen.getByTestId('wearable-subtab-sleep'));
    fireEvent.keyDown(screen.getByTestId('wearable-subtab-sleep'), { key: 'Home' });   // first tab: Activity is chosen
    expect(window.history.length).toBe(before + 1);
    fireEvent.keyDown(screen.getByTestId('wearable-subtab-activity'), { key: 'Home' }); // already first
    expect(window.history.length).toBe(before + 1);
  });

  it('leaves no ?wtab behind when the page closes, but keeps it through StrictMode\'s simulated unmount', async () => {
    window.history.replaceState({}, '', '/?wtab=sleep');
    const { unmount } = render(<StrictMode><WearableTab {...props()} /></StrictMode>);
    await new Promise((resolve) => { setTimeout(resolve, 20); });
    expect(new URLSearchParams(window.location.search).get('wtab')).toBe('sleep');
    expect(screen.getByTestId('wearable-subtab-sleep')).toHaveAttribute('aria-selected', 'true');
    unmount();
    await waitFor(() => expect(new URLSearchParams(window.location.search).has('wtab')).toBe(false));
  });

  it('is a tabs widget: one tab stop, arrow keys, Home and End, and a panel the chosen tab names', () => {
    render(<WearableTab {...props()} />);
    const activity = screen.getByTestId('wearable-subtab-activity');
    const workouts = screen.getByTestId('wearable-subtab-workouts');
    expect(activity).toHaveAttribute('tabindex', '0');
    expect(workouts).toHaveAttribute('tabindex', '-1');
    const panel = screen.getByRole('tabpanel');
    expect(activity).toHaveAttribute('aria-controls', panel.id);
    expect(panel).toHaveAttribute('aria-labelledby', activity.id);
    fireEvent.keyDown(activity, { key: 'ArrowRight' });
    expect(workouts).toHaveAttribute('aria-selected', 'true');
    expect(workouts).toHaveFocus();
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', workouts.id);
    fireEvent.keyDown(workouts, { key: 'End' });
    expect(screen.getByTestId('wearable-subtab-heart')).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(screen.getByTestId('wearable-subtab-heart'), { key: 'ArrowRight' });
    expect(activity).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(activity, { key: 'ArrowLeft' });
    expect(screen.getByTestId('wearable-subtab-heart')).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(screen.getByTestId('wearable-subtab-heart'), { key: 'Home' });
    expect(activity).toHaveAttribute('aria-selected', 'true');
  });
});

describe('WearableTab — the record and charts read again after an upload (#3071)', () => {
  // The day the 30-day window ends does not move on a second change of that day.
  const formData = {
    person_id: 101, median_daily_steps_30d: 7277, wearable_last_sync_at: '2026-12-04T00:00:00Z',
  };
  const stepReads = () => mockGet.mock.calls.filter(
    ([url, config]) => String(url).includes('wearable-metric')
      && (config as { params: { field: string } }).params.field === 'median_daily_steps_30d').length;

  async function upload(onRefresh: ReturnType<typeof vi.fn>) {
    mockPost.mockResolvedValue({ data: { samples_created: 6 } });
    const view = renderTab({ onRefresh, formData });
    await waitFor(() => expect(stepReads()).toBe(1));
    uploadFiles([createFile('oura.zip')]);
    await waitFor(() => expect(stepReads()).toBe(2));
    return { view, onRefresh };
  }

  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('reads the record at once and once more, without redrawing unchanged charts', async () => {
    const { onRefresh } = await upload(vi.fn().mockResolvedValue(undefined));
    expect(onRefresh).toHaveBeenCalledTimes(1);
    await act(() => vi.advanceTimersByTimeAsync(8_000));
    expect(onRefresh).toHaveBeenCalledTimes(2);
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(onRefresh).toHaveBeenCalledTimes(2);
    expect(stepReads()).toBe(2);
  });

  it('redraws the charts when a later read brings different values', async () => {
    const { view, onRefresh } = await upload(vi.fn().mockResolvedValue(undefined));
    view.rerender(
      <WearableTab formData={{ ...formData, median_daily_steps_30d: 7400 }}
        onChange={vi.fn()} onRefresh={onRefresh} ownRecord />,
    );
    await waitFor(() => expect(stepReads()).toBe(3));
  });
});
