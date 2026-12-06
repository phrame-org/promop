import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SectionSummary, { SectionSummaryProvider } from './SectionSummary';

const get = vi.fn();
vi.mock('@/api/clinicalTransport', () => ({
  clinicalClient: () => ({ get }),
  clinicalUrl: (path: string) => path,
}));

const renderSections = (personId: number | undefined) => render(
  <SectionSummaryProvider personId={personId} refreshKey="a">
    <SectionSummary section="sleep" />
    <SectionSummary section="body" />
  </SectionSummaryProvider>,
);

describe('the summary bubble beside a Wearables section', () => {
  beforeEach(() => { get.mockReset(); });

  it('shows the summary and its recommendations for the sections that have one', async () => {
    get.mockResolvedValue({ data: { available: true, sections: {
      sleep: { summary: 'You average 7.2 hours.', recommendations: ['Keep a steady bedtime.'] },
    } } });
    renderSections(7);
    expect(screen.getAllByRole('status')[0]).toHaveTextContent('Writing a summary');
    expect(await screen.findByText('You average 7.2 hours.')).toBeInTheDocument();
    expect(screen.getByText('Keep a steady bedtime.')).toBeInTheDocument();
    expect(screen.getByText(/Written by AI/)).toBeInTheDocument();
    expect(document.querySelector('[data-summary="body"]')).toBeNull();
    expect(get).toHaveBeenCalledTimes(1);
    expect(get).toHaveBeenCalledWith('/v1/patient-records/7/wearable-summaries/');
  });

  it('shows nothing where summaries are unavailable or the read fails', async () => {
    get.mockResolvedValue({ data: { available: false, sections: {} } });
    const first = renderSections(7);
    await waitFor(() => expect(document.querySelector('[data-summary]')).toBeNull());
    first.unmount();
  });

  it('shows nothing when the read fails', async () => {
    get.mockImplementation(async () => { throw new Error('down'); });
    renderSections(7);
    await waitFor(() => expect(document.querySelector('[data-summary]')).toBeNull());
  });

  it('asks nothing without a person', () => {
    renderSections(undefined);
    expect(get).not.toHaveBeenCalled();
    expect(document.querySelector('[data-summary]')).toBeNull();
  });
});
