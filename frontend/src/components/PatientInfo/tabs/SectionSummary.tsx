import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';
import { Sparkles } from 'lucide-react';
import { clinicalClient, clinicalUrl } from '@/api/clinicalTransport';

interface SectionNote { summary: string; recommendations: string[] }
type Notes = Record<string, SectionNote>;
const SummaryContext = createContext<Notes>({});

/**
 * Reads the note for every Wearables section once, and again when the
 * record's readings change. Writing them can take some seconds; a bubble
 * appears when its note arrives. A deployment that cannot write them, or a
 * failure, shows nothing.
 */
export function SectionSummaryProvider({ personId, refreshKey, consentKey = '', off = false, children }: {
  personId?: number; refreshKey?: string;
  /** Changes when the patient changes their permission; `off` takes the notes down at once. */
  consentKey?: string; off?: boolean; children: ReactNode;
}) {
  // The notes, and whose they are: another person's are never shown.
  const [state, setState] = useState<{ personId?: number; notes: Notes }>({ notes: {} });

  useEffect(() => {
    if (personId == null) return undefined;
    let current = true;
    (async () => {
      let notes: Notes = {};
      try {
        const res = await clinicalClient().get(clinicalUrl(`/v1/patient-records/${personId}/wearable-summaries/`));
        if (res.data?.available) notes = res.data.sections ?? {};
      } catch {
        // No bubble.
      }
      if (current) setState({ personId, notes });
    })();
    return () => { current = false; };
  }, [personId, refreshKey, consentKey]);

  const notes = !off && personId != null && state.personId === personId ? state.notes : {};
  return <SummaryContext.Provider value={notes}>{children}</SummaryContext.Provider>;
}

/** The speech bubble beside a section's name: what its numbers show, and what to do. */
export default function SectionSummary({ section }: { section: string }) {
  const note = useContext(SummaryContext)[section];
  if (!note) return null;
  return (
    <div
      data-summary={section}
      className="relative min-w-0 flex-1 rounded-2xl rounded-tl-sm border border-teal-200 bg-teal-50 px-3 py-2 text-sm text-portal-text-primary"
    >
      <p>
        <Sparkles aria-hidden="true" size={13} className="mr-1 inline align-[-1px] text-teal-700" />
        {note.summary}
      </p>
      {note.recommendations.length > 0 && (
        <ul className="mt-1 list-disc space-y-0.5 pl-5">
          {note.recommendations.map((item, index) => <li key={index}>{item}</li>)}
        </ul>
      )}
      <p className="mt-1 text-xs text-portal-text-secondary">
        Written by AI from these 30-day values. Not medical advice.
      </p>
    </div>
  );
}
