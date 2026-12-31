import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import PreexistingConditionsAnswer from './PreexistingConditionsAnswer';
import { PatientFormContext } from '@/federation/PatientFormContext';
import type { PatientFormStore } from '@/federation/patientFormStore';

const post = vi.fn();
const get = vi.fn();
const vocab = vi.hoisted(() => ({
  options: [{ value: 'infections', label: 'Infections' }],
  loading: false,
}));
vi.mock('@/api/clinicalTransport', () => ({
  clinicalClient: () => ({ post, get }),
  clinicalUrl: (path: string) => `/host${path}`,
}));
vi.mock('@/hooks/useVocabulary', () => ({
  useVocabulary: () => vocab,
}));

beforeEach(() => {
  post.mockReset();
  get.mockReset();
  vocab.options = [{ value: 'infections', label: 'Infections' }];
  vocab.loading = false;
});

function editor(flag: boolean | null = true, categories: unknown = [], readOnly = false) {
  const saved = vi.fn();
  render(<PreexistingConditionsAnswer personId={42} flag={flag} categories={categories}
    readOnly={readOnly} onSaved={saved} />);
  return saved;
}

const ANSWER_URL = '/host/v1/patient-records/42/preexisting-conditions-answer/';

describe('the simplified pre-existing-conditions answer (#2719)', () => {
  it('renders one always-visible checklist with one Save', () => {
    editor(null);
    expect(screen.getByRole('group', { name: 'Pre-existing condition categories' })).toBeVisible();
    expect(screen.getByLabelText('Infections')).toBeVisible();
    expect(screen.getByLabelText('No pre-existing conditions')).toBeVisible();
    expect(screen.getAllByRole('button')).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'Save' })).toBeVisible();
    expect(screen.getByText('No answer yet.')).toBeVisible();
  });

  it('loads the dedicated snapshot when the host withholds the raw flag', async () => {
    get.mockResolvedValue({ data: { no_pre_existing_conditions: true, preexisting_conditions: [] } });
    post.mockResolvedValue({ data: { no_pre_existing_conditions: true, preexisting_conditions: [] } });
    render(<PreexistingConditionsAnswer personId={42} flag={undefined} categories={[]}
      readOnly={false} onSaved={vi.fn()} />);
    expect(post).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByLabelText('No pre-existing conditions')).toBeChecked());
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(get).toHaveBeenCalledWith(ANSWER_URL);
    expect(post).toHaveBeenCalledWith(ANSWER_URL, {
      action: 'set_none', expected_flag: true, expected_categories: [],
    });
  });

  it('offers no editor when the dedicated snapshot cannot be loaded', async () => {
    get.mockRejectedValue(new Error('unsupported'));
    render(<PreexistingConditionsAnswer personId={42} flag={undefined} categories={[]}
      readOnly={false} onSaved={vi.fn()} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load');
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it('keeps a stored “no conditions” answer and saves it again explicitly', async () => {
    post.mockResolvedValue({ data: { no_pre_existing_conditions: true, preexisting_conditions: [] } });
    const saved = editor(true);
    expect(screen.getByLabelText('No pre-existing conditions')).toBeChecked();
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(saved).toHaveBeenCalled());
    expect(post).toHaveBeenCalledWith(ANSWER_URL, {
      action: 'set_none', expected_flag: true, expected_categories: [],
    });
  });

  it('a category withdraws “none” and saves the categories', async () => {
    post.mockResolvedValue({ data: { no_pre_existing_conditions: null, preexisting_conditions: ['infections'] } });
    editor(true);
    fireEvent.click(screen.getByLabelText('Infections'));
    expect(screen.getByLabelText('No pre-existing conditions')).not.toBeChecked();
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post).toHaveBeenCalledWith(ANSWER_URL, {
      action: 'set_categories', expected_flag: true, expected_categories: [],
      categories: ['infections'],
    });
  });

  it('“no conditions” clears the selected categories', () => {
    editor(null, ['infections']);
    fireEvent.click(screen.getByLabelText('No pre-existing conditions'));
    expect(screen.getByLabelText('Infections')).not.toBeChecked();
  });

  it('unselecting everything and saving clears the answer', async () => {
    post.mockResolvedValue({ data: { no_pre_existing_conditions: null, preexisting_conditions: [] } });
    editor(null, ['infections']);
    fireEvent.click(screen.getByLabelText('Infections'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post).toHaveBeenCalledWith(ANSWER_URL, {
      action: 'set_categories', expected_flag: null, expected_categories: ['infections'],
      categories: [],
    });
  });

  it('disables the whole editor for a read-only caller', () => {
    editor(true, [], true);
    expect(screen.getByLabelText('Infections')).toBeDisabled();
    expect(screen.getByLabelText('No pre-existing conditions')).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it('names a recorded code the vocabulary does not carry; only a deliberate none replaces it', () => {
    editor(null, ['mystery-code']);
    expect(screen.getByRole('alert')).toHaveTextContent('mystery-code');
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    fireEvent.click(screen.getByLabelText('No pre-existing conditions'));
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
  });

  it('offers a deliberate clear for a legacy “conditions reported” answer', async () => {
    post.mockResolvedValue({ data: { no_pre_existing_conditions: null, preexisting_conditions: [] } });
    editor(false);
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Clear answer' }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post).toHaveBeenCalledWith(ANSWER_URL, {
      action: 'withdraw', expected_flag: false, expected_categories: [],
    });
  });

  it('does not clear a legacy “conditions reported” answer on an unchanged Save', () => {
    editor(false);
    expect(screen.getByText(/Conditions were reported earlier/)).toBeVisible();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it('still confirms “no conditions” when the vocabulary cannot load', async () => {
    vocab.options = [];
    post.mockResolvedValue({ data: { no_pre_existing_conditions: true, preexisting_conditions: [] } });
    editor(null);
    expect(screen.getByText(/Could not load the condition list/)).toBeVisible();
    fireEvent.click(screen.getByLabelText('No pre-existing conditions'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post).toHaveBeenCalledWith(ANSWER_URL, {
      action: 'set_none', expected_flag: null, expected_categories: [],
    });
  });

  it('reports a changed answer without claiming it was saved', async () => {
    post.mockRejectedValue({ response: { status: 409 } });
    const saved = editor(true);
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('changed elsewhere');
    expect(saved).not.toHaveBeenCalled();
  });

  it.each([
    ['success', () => post.mockResolvedValue({ data: { no_pre_existing_conditions: true, preexisting_conditions: [] } })],
    ['failure', () => post.mockRejectedValue({ response: { status: 500 } })],
  ])('releases the bypass-write hold after a %s', async (_, arrange) => {
    arrange();
    const holds = { count: 0 };
    const store = {
      beginBypassWrite: vi.fn(() => { holds.count += 1; }),
      endBypassWrite: vi.fn(() => { holds.count -= 1; }),
      failBypassWrite: vi.fn(),
    } as unknown as PatientFormStore;
    render(<PatientFormContext.Provider value={store}>
      <PreexistingConditionsAnswer personId={42} flag={true} categories={[]}
        readOnly={false} onSaved={vi.fn()} />
    </PatientFormContext.Provider>);
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(store.endBypassWrite).toHaveBeenCalledTimes(1));
    expect(store.beginBypassWrite).toHaveBeenCalledTimes(1);
    expect(holds.count).toBe(0);
  });
});

describe('the missing-answer message describes the saved answer (#3061)', () => {
  it('does not claim “No answer yet.” while a stored category is only unselected', () => {
    editor(null, ['infections']);
    fireEvent.click(screen.getByLabelText('Infections'));

    expect(screen.getByLabelText('Infections')).not.toBeChecked();
    expect(screen.queryByText('No answer yet.')).not.toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Saved answer: Infections');
    expect(screen.getByText(/To remove recorded conditions/)).toBeVisible();
  });

  it('names a stored “none” while it is only unselected', () => {
    editor(true);
    fireEvent.click(screen.getByLabelText('No pre-existing conditions'));

    expect(screen.queryByText('No answer yet.')).not.toBeInTheDocument();
    expect(screen.getByText(/Unsaved changes/))
      .toHaveTextContent('Saved answer: No pre-existing conditions');
  });

  it('keeps the saved answer visible when the clear fails', async () => {
    post.mockRejectedValue({ response: { status: 500 } });
    editor(null, ['infections']);
    fireEvent.click(screen.getByLabelText('Infections'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Could not save the answer');
    expect(screen.queryByText('No answer yet.')).not.toBeInTheDocument();
    expect(screen.getByText(/Unsaved changes/)).toHaveTextContent('Saved answer: Infections');
  });

  it('shows “No answer yet.” once a successful clear reaches the host', async () => {
    const answer = { no_pre_existing_conditions: null, preexisting_conditions: [] };
    post.mockResolvedValue({ data: answer });
    const onSaved = vi.fn();
    const view = render(<PreexistingConditionsAnswer personId={42} readOnly={false}
      flag={null} categories={['infections']} onSaved={onSaved} />);
    fireEvent.click(screen.getByLabelText('Infections'));
    expect(screen.queryByText('No answer yet.')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(answer));
    view.rerender(<PreexistingConditionsAnswer personId={42} readOnly={false}
      flag={answer.no_pre_existing_conditions} categories={answer.preexisting_conditions}
      onSaved={onSaved} />);
    expect(screen.getByText('No answer yet.')).toBeVisible();
    expect(screen.queryByText(/Unsaved changes/)).not.toBeInTheDocument();
    expect(screen.queryByText(/To remove recorded conditions/)).not.toBeInTheDocument();
  });

  it('applies a successful clear to the fetched snapshot when the host withholds the flag', async () => {
    get.mockResolvedValue({
      data: { no_pre_existing_conditions: null, preexisting_conditions: ['infections'] },
    });
    post.mockResolvedValue({
      data: { no_pre_existing_conditions: null, preexisting_conditions: [] },
    });
    render(<PreexistingConditionsAnswer personId={42} flag={undefined} categories={[]}
      readOnly={false} onSaved={vi.fn()} />);
    await waitFor(() => expect(screen.getByLabelText('Infections')).toBeChecked());
    fireEvent.click(screen.getByLabelText('Infections'));
    expect(screen.getByLabelText('Infections')).not.toBeChecked();
    // #3061 on the fetched-snapshot host: the saved answer still holds it.
    expect(screen.queryByText('No answer yet.')).not.toBeInTheDocument();
    expect(screen.getByText(/Unsaved changes/)).toHaveTextContent('Saved answer: Infections');
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post).toHaveBeenCalledWith(ANSWER_URL, {
      action: 'set_categories', expected_flag: null,
      expected_categories: ['infections'], categories: [],
    });
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
    expect(screen.getByText('No answer yet.')).toBeVisible();
    expect(screen.queryByText(/Unsaved changes/)).not.toBeInTheDocument();
  });

  it('does not assert a missing answer when the save conflicts', async () => {
    post.mockRejectedValue({ response: { status: 409 } });
    editor(null);
    fireEvent.click(screen.getByLabelText('Infections'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('changed elsewhere');
    expect(screen.queryByText('No answer yet.')).not.toBeInTheDocument();
  });

  it('marks a retained snapshot as last seen once the save conflicts', async () => {
    post.mockRejectedValue({ response: { status: 409 } });
    editor(null, ['infections']);
    fireEvent.click(screen.getByLabelText('Infections'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('changed elsewhere');
    expect(screen.getByRole('status')).toHaveTextContent('Last seen answer: Infections');
  });

  it('keeps the legacy “conditions reported” answer named beside an unsaved draft', () => {
    editor(false);
    fireEvent.click(screen.getByLabelText('Infections'));

    expect(screen.getByText(/Unsaved changes/))
      .toHaveTextContent('Saved answer: Conditions were reported earlier');
  });

  it('hides the removal hint for a read-only caller', () => {
    editor(null, ['infections'], true);

    expect(screen.queryByText(/To remove recorded conditions/)).not.toBeInTheDocument();
  });

  it('hides the removal hint when every recorded code is unknown', () => {
    editor(null, ['mystery-code']);

    expect(screen.queryByText(/To remove recorded conditions/)).not.toBeInTheDocument();
  });

  it('restores “No answer yet.” when a fresh empty answer arrives after a conflict', async () => {
    post.mockRejectedValue({ response: { status: 409 } });
    const onSaved = vi.fn();
    const view = render(<PreexistingConditionsAnswer personId={42} readOnly={false} flag={null}
      categories={['infections']} onSaved={onSaved} />);
    fireEvent.click(screen.getByLabelText('Infections'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('changed elsewhere');

    view.rerender(<PreexistingConditionsAnswer personId={42} readOnly={false} flag={null}
      categories={[]} onSaved={onSaved} />);
    expect(await screen.findByText('No answer yet.')).toBeVisible();
  });
});

describe('after a save the host re-renders with the new answer', () => {
  it('keeps the confirmation and re-seeds the selection from the new props', async () => {
    const answer = { no_pre_existing_conditions: null, preexisting_conditions: ['infections'] };
    post.mockResolvedValue({ data: answer });
    const props = { personId: 42, readOnly: false };
    // The host applies the saved answer inside onSaved, while the save is busy.
    const onSaved = vi.fn(() => {
      view.rerender(<PreexistingConditionsAnswer {...props} flag={null} categories={['infections']}
        onSaved={onSaved} />);
    });
    const view = render(<PreexistingConditionsAnswer {...props} flag={true} categories={[]}
      onSaved={onSaved} />);
    fireEvent.click(screen.getByLabelText('Infections'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
    expect(screen.getByLabelText('Infections')).toBeChecked();

    view.rerender(<PreexistingConditionsAnswer {...props} flag={null} categories={[]}
      onSaved={onSaved} />);
    expect(screen.getByLabelText('Infections')).not.toBeChecked();
    expect(screen.queryByText('Saved.')).not.toBeInTheDocument();
  });

  it('drops a stale changed-answer alert once the host delivers the new answer', async () => {
    post.mockRejectedValue({ response: { status: 409 } });
    const props = { personId: 42, readOnly: false, onSaved: vi.fn() };
    const view = render(<PreexistingConditionsAnswer {...props} flag={true} categories={[]} />);
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('changed elsewhere');

    view.rerender(<PreexistingConditionsAnswer {...props} flag={null} categories={['infections']} />);
    await waitFor(() => expect(screen.queryByText(/changed elsewhere/)).not.toBeInTheDocument());
  });
});

describe('malformed stored evidence', () => {
  it('treats a list holding a non-string as needing review, like the server', () => {
    editor(null, [null]);
    expect(screen.getByRole('alert')).toHaveTextContent('need review');
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull();
  });
});
