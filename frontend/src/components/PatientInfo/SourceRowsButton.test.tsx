import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import api from '@/api/axios';
import Field from './Field';
import { SourceRowsContext, type FieldSourceRows, type SourceRows } from './sourceRows';

vi.mock('@/api/axios', () => ({ default: { get: vi.fn() } }));
const get = vi.mocked(api.get);

const focus = { table: 'measurements', concept_id: 301, source_value: '718-7', wearable: false };

const answer: FieldSourceRows = {
  field: 'hemoglobin_g_dl',
  description: '',
  selection_status: 'identified',
  pending_edit: false,
  total_rows: 2,
  source_rows: [
    {
      table: 'Measurement', id: 11, concept_id: 301, concept_name: 'Hemoglobin', concept_code: '718-7',
      vocabulary_id: 'LOINC', source_value: '718-7', value: 12.5, unit: 'g/dL',
      date: '2025-03-02', datetime: '2025-03-02T08:30:00+00:00', selected: true, focus,
    },
    {
      table: 'Measurement', id: 10, concept_id: 301, concept_name: 'Hemoglobin', value: null,
      value_unproven: true, unit: 'mg/dL', date: '2024-01-01', datetime: null, selected: false, focus,
    },
  ],
};

function renderField(context: SourceRows | null, props: Partial<React.ComponentProps<typeof Field>> = {}) {
  return render(
    <SourceRowsContext.Provider value={context}>
      <Field label="Hemoglobin" name="hemoglobin_g_dl" type="number" value={12.5} onChange={vi.fn()} {...props} />
    </SourceRowsContext.Provider>,
  );
}

const context = (over: Partial<SourceRows> = {}): SourceRows => ({
  personId: '7', fields: new Set(['hemoglobin_g_dl']), ...over,
});

const button = () => screen.queryByRole('button', { name: 'Source rows for Hemoglobin' });

beforeEach(() => {
  get.mockReset();
  get.mockResolvedValue({ data: answer });
});

describe('source rows control', () => {
  it('is absent without the OMOP permission context', () => {
    renderField(null);
    expect(button()).not.toBeInTheDocument();
  });

  it('is absent for a field with no OMOP source, an empty value or an added field', () => {
    const { unmount } = renderField(context({ fields: new Set(['weight']) }));
    expect(button()).not.toBeInTheDocument();
    unmount();
    const empty = renderField(context(), { value: '' });
    expect(button()).not.toBeInTheDocument();
    empty.unmount();
    renderField(context(), { markName: 'custom_fields.hemoglobin_g_dl' });
    expect(button()).not.toBeInTheDocument();
  });

  it('asks nothing until opened, then lists value, unit, date and datetime', async () => {
    renderField(context());
    expect(get).not.toHaveBeenCalled();

    await userEvent.click(button()!);

    expect(get).toHaveBeenCalledWith('/v1/patient-records/7/field-provenance/hemoglobin_g_dl/');
    const dialog = await screen.findByRole('dialog', { name: 'Source rows: Hemoglobin' });
    const [, current, other] = await within(dialog).findAllByRole('row');
    expect(current).toHaveTextContent('12.5');
    expect(current).toHaveTextContent('g/dL');
    expect(current).toHaveTextContent('2025-03-02 08:30 UTC');
    expect(current).toHaveTextContent('LOINC 718-7');
    expect(current).toHaveTextContent('Current value');
    expect(other).toHaveTextContent('unit cannot be confirmed');
    expect(other).not.toHaveTextContent('Current value');
  });

  it('opens the row group in the OMOP tab and closes the dialog', async () => {
    const onOpenOmopRows = vi.fn();
    renderField(context({ onOpenOmopRows }));
    await userEvent.click(button()!);

    await userEvent.click(await screen.findByRole('button', { name: 'Open Measurement row 11 in the OMOP tab' }));

    expect(onOpenOmopRows).toHaveBeenCalledWith(focus);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('says so when the field has no OMOP rows', async () => {
    get.mockResolvedValue({ data: { ...answer, selection_status: 'no_rows', source_rows: [], total_rows: 0 } });
    renderField(context());
    await userEvent.click(button()!);
    expect(await screen.findByText(/No OMOP source rows were found/)).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('labels unconfirmed rows as candidates', async () => {
    get.mockResolvedValue({ data: { ...answer, selection_status: 'candidates' } });
    renderField(context());
    await userEvent.click(button()!);
    expect(await screen.findByText(/Candidate source rows\. None could be confirmed/)).toBeInTheDocument();
    expect(screen.queryByText(/List truncated/)).not.toBeInTheDocument();
  });

  it.each([
    ['newest', /the newest rows are kept and older ones left out/],
    ['oldest', /the oldest rows are kept and newer ones left out/],
    ['mixed', /each input keeps the end its rule reads/],
  ] as const)('says a cut list keeps the %s rows', async (kept, text) => {
    get.mockResolvedValue({ data: { ...answer, total_rows: 30, truncated: true, truncated_keeps: kept } });
    renderField(context());
    await userEvent.click(button()!);
    expect(await screen.findByText(/List truncated: showing 2 of 30 rows/)).toHaveTextContent(text);
  });

  it.each(['Escape', 'Close'])('gives focus back to the button when closed by %s', async (how) => {
    renderField(context());
    await userEvent.click(button()!);
    const dialog = await screen.findByRole('dialog');

    if (how === 'Escape') await userEvent.keyboard('{Escape}');
    else await userEvent.click(within(dialog).getByRole('button', { name: 'Close' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(button()).toHaveFocus());
  });

  it('names its table columns', async () => {
    renderField(context());
    await userEvent.click(button()!);
    const headers = await screen.findAllByRole('columnheader');
    expect(headers.every((header) => header.getAttribute('scope') === 'col')).toBe(true);
  });

  it('reports a failed read', async () => {
    get.mockRejectedValue(new Error('403'));
    renderField(context());
    await userEvent.click(button()!);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load the source rows.');
  });
});
