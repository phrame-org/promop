import { useEffect, useState } from 'react';
import { Sparkles } from 'lucide-react';
import { clinicalClient, clinicalUrl } from '@/api/clinicalTransport';

type TipKind = 'do_more' | 'ease_off' | 'keep_up' | 'insight';
interface Tip { kind: TipKind; text: string }
interface Insights { summary: string; recent: string; tips: Tip[] }

const KINDS: Record<TipKind, { label: string; className: string }> = {
  do_more: { label: 'Do more', className: 'bg-emerald-100 text-emerald-800' },
  ease_off: { label: 'Ease off', className: 'bg-amber-100 text-amber-800' },
  keep_up: { label: 'Keep up', className: 'bg-sky-100 text-sky-800' },
  insight: { label: 'Insight', className: 'bg-gray-200 text-gray-700' },
};

/** How long to wait before asking again for tips that were still being written, and how often. */
export const PENDING_RETRY_MS = 6000;
export const PENDING_RETRIES = 3;

function readerZone(): string | undefined {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  } catch {
    return undefined;
  }
}

function usable(data: unknown): Insights | null {
  const found = (data as { insights?: Partial<Insights> | null } | null)?.insights;
  if (!found || typeof found.summary !== 'string' || !found.summary) return null;
  const tips = (Array.isArray(found.tips) ? found.tips : [])
    .filter((tip): tip is Tip => !!tip && typeof tip.kind === 'string' && typeof tip.text === 'string'
      && tip.text.trim() !== '' && Object.prototype.hasOwnProperty.call(KINDS, tip.kind));
  return { summary: found.summary, recent: typeof found.recent === 'string' ? found.recent : '', tips };
}

/**
 * The tips above the workout list: the pattern of the last 30 days, the last few days, and what
 * to do more of or ease off. Writing them can take some seconds: an answer still being written is
 * asked for again, a few times. A deployment that cannot write them, no workouts, or a failure shows nothing.
 */
export default function WorkoutInsights({ personId, refreshKey, consentKey = '', off = false }: {
  personId?: number; refreshKey?: string; consentKey?: string; off?: boolean;
}) {
  // The tips, and whose they are: another person's are never shown.
  const [state, setState] = useState<{ personId?: number; insights: Insights | null }>({ insights: null });

  useEffect(() => {
    if (personId == null) return undefined;
    let current = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const zone = readerZone();
    const read = async (retries: number) => {
      let insights: Insights | null = null;
      let pending = false;
      try {
        const res = await clinicalClient().get(
          clinicalUrl(`/v1/patient-records/${personId}/workout-insights/`),
          zone ? { params: { tz: zone } } : undefined,
        );
        insights = usable(res.data);
        pending = !insights && res.data?.pending === true;
      } catch {
        // No panel.
      }
      if (!current) return;
      if (pending && retries > 0) {
        timer = setTimeout(() => { void read(retries - 1); }, PENDING_RETRY_MS);
        return;
      }
      // Tips still being written do not take this person's earlier ones off the page.
      setState((held) => (pending && held.personId === personId ? held : { personId, insights }));
    };
    (async () => {
      await read(PENDING_RETRIES);
    })();
    return () => { current = false; if (timer) clearTimeout(timer); };
  }, [personId, refreshKey, consentKey]);

  const insights = personId != null && state.personId === personId ? state.insights : null;
  if (off || !insights) return null;
  return (
    <section
      data-testid="workout-insights"
      aria-label="Workout tips"
      className="mb-5 rounded-2xl rounded-tl-sm border border-teal-200 bg-teal-50 px-4 py-3 text-sm text-portal-text-primary"
    >
      <p>
        <Sparkles aria-hidden="true" size={13} className="mr-1 inline align-[-1px] text-teal-700" />
        <span className="font-semibold">Last 30 days: </span>
        {insights.summary}
      </p>
      {insights.recent && (
        <p className="mt-1">
          <span className="font-semibold">Last few days: </span>
          {insights.recent}
        </p>
      )}
      {insights.tips.length > 0 && (
        <ul role="list" className="mt-2 space-y-1.5">
          {insights.tips.map((tip, index) => (
            <li key={index} className="flex items-start gap-2">
              <span className={`mt-0.5 shrink-0 rounded-full px-2 py-0.5 text-xs font-medium ${KINDS[tip.kind].className}`}>
                {KINDS[tip.kind].label}
              </span>
              <span>{tip.text}</span>
            </li>
          ))}
        </ul>
      )}
      <p className="mt-2 text-xs text-portal-text-secondary">
        Written by AI from every device&apos;s recorded workouts of the last 30 days. Not medical advice.
      </p>
    </section>
  );
}
