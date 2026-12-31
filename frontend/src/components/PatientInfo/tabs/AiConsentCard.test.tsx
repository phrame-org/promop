import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import AiConsentCard from './AiConsentCard';

const get = vi.fn();
const post = vi.fn();
vi.mock('@/api/clinicalTransport', () => ({
  clinicalClient: () => ({ get, post }),
  clinicalUrl: (path: string) => path,
}));

describe('AiConsentCard', () => {
  beforeEach(() => { get.mockReset(); post.mockReset(); });

  it('is off until the patient turns it on, names Anthropic, and can be turned off again', async () => {
    get.mockResolvedValue({ data: { available: true, granted: false } });
    post.mockImplementation((_url, body) => Promise.resolve({ data: { available: true, granted: body.granted } }));
    const onChange = vi.fn();
    render(<AiConsentCard onChange={onChange} />);

    expect(await screen.findByText(/notes and workout tips: off/)).toBeInTheDocument();
    expect(screen.getByText(/sent to Anthropic/)).toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Turn on' }));
    expect(await screen.findByText(/notes and workout tips: on/)).toBeInTheDocument();
    expect(post).toHaveBeenLastCalledWith('/v1/ai-consent/', { granted: true });

    fireEvent.click(screen.getByRole('button', { name: 'Turn off' }));
    expect(await screen.findByText(/notes and workout tips: off/)).toBeInTheDocument();
    expect(onChange.mock.calls).toEqual([[true], [false]]);
  });

  it('on a read-only form can be turned off but not on', async () => {
    get.mockResolvedValue({ data: { available: true, granted: true } });
    post.mockResolvedValue({ data: { available: true, granted: false } });
    render(<AiConsentCard onChange={vi.fn()} readOnly />);

    fireEvent.click(await screen.findByRole('button', { name: 'Turn off' }));
    expect(await screen.findByRole('button', { name: 'Turn on' })).toBeDisabled();
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('shows nothing where the deployment cannot write notes', async () => {
    get.mockResolvedValue({ data: { available: false, granted: false } });
    const { container } = render(<AiConsentCard onChange={vi.fn()} />);
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it('says when the choice was not saved', async () => {
    get.mockResolvedValue({ data: { available: true, granted: false } });
    post.mockRejectedValue(new Error('down'));
    const onChange = vi.fn();
    render(<AiConsentCard onChange={onChange} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('not saved');
    expect(onChange).not.toHaveBeenCalled();
  });
});
