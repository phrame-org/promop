import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';
import { Sparkles } from 'lucide-react';
import { clinicalClient, clinicalUrl } from '@/api/clinicalTransport';

interface SectionNote { summary: string; recommendations: string[] }
type Notes = Record<string, SectionNote>;
interface SummaryState { loading: boolean; notes: Notes }

const SummaryContext = createContext<SummaryState>({ loading: false, notes: {} });

/**
 * Reads the note for every Wearables section once, and again when the
 * record's readings change. Writing them can take some seconds, so the
 * sections show a placeholder meanwhile; a deployment that cannot write
 * them, or a failure, shows nothing.
 */
export function SectionSummaryProvider({ personId, refreshKey, children }: {
  personId?: number; refreshKey?: string; children: ReactNode;
}) {
  const [state, setState] = useState<SummaryState>({ loading: personId != null, notes: {} });

  useEffect(() => {
    if (personId == null) return undefined;
    let current = true;
    (async () => {
      setState((before) => ({ ...before, loading: true }));
      try {
        const res = await clinicalClient().get(clinicalUrl(`/v1/patient-records/${personId}/wearable-summaries/`));
        if (current) setState({ loading: false, notes: res.data?.available ? res.data.sections ?? {} : {} });
      } catch {
        if (current) setState({ loading: false, notes: {} });
      }
    })();
    return () => { current = false; };
  }, [personId, refreshKey]);

  return <SummaryContext.Provider value={state}>{children}</SummaryContext.Provider>;
}

/** The speech bubble beside a section's name: what its numbers show, and what to do. */
export default function SectionSummary({ section }: { section: string }) {
  const { loading, notes } = useContext(SummaryContext);
  const note = notes[section];
  if (!note && !loading) return null;
  return (
    <div
      data-summary={section}
      className="relative min-w-0 flex-1 rounded-2xl rounded-tl-sm border border-teal-200 bg-teal-50 px-3 py-2 text-sm text-portal-text-primary"
    >
      {!note ? (
        <p className="text-portal-text-secondary" role="status">Writing a summary…</p>
      ) : (
        <>
          <p>
            <Sparkles aria-hidden="true" size={13} className="mr-1 inline align-[-1px] text-teal-700" />
            {note.summary}
          </p>
          {note.recommendations.length > 0 && (
            <ul className="mt-1 list-disc space-y-0.5 pl-5">
              {note.recommendations.map((item) => <li key={item}>{item}</li>)}
            </ul>
          )}
          <p className="mt-1 text-xs text-portal-text-secondary">
            Written by AI from these 30-day values. Not medical advice.
          </p>
        </>
      )}
    </div>
  );
}
