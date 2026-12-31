import { useEffect, useId, useState } from 'react';
import { Sparkles } from 'lucide-react';
import { clinicalClient, clinicalUrl } from '@/api/clinicalTransport';

/**
 * The patient's switch for the AI-written section notes and workout tips, off until they turn it
 * on. Shown on their own record only, and only where the deployment can write them.
 * `onChange` is told after their answer is saved, so the notes are read again or taken down.
 * On a `readOnly` form they cannot turn it on, but can still withdraw, as the endpoint allows.
 */
export default function AiConsentCard({ onChange, readOnly = false }: {
  onChange: (granted: boolean) => void;
  readOnly?: boolean;
}) {
  const [state, setState] = useState<{ available: boolean; granted: boolean } | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const titleId = useId();

  useEffect(() => {
    let current = true;
    (async () => {
      try {
        const res = await clinicalClient().get(clinicalUrl('/v1/ai-consent/'));
        if (current) setState(res.data);
      } catch {
        // No card.
      }
    })();
    return () => { current = false; };
  }, []);

  if (!state?.available) return null;

  const set = async (granted: boolean) => {
    setSaving(true);
    setError('');
    try {
      const res = await clinicalClient().post(clinicalUrl('/v1/ai-consent/'), { granted });
      setState(res.data);
      onChange(res.data.granted);
    } catch (e) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      setError(detail || 'Your choice was not saved. Please try again.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <section aria-labelledby={titleId} className="mb-5 rounded-md border border-border px-4 py-3 text-sm">
      <div className="flex items-start justify-between gap-4">
        <h3 id={titleId} className="font-medium text-portal-text-primary">
          <Sparkles aria-hidden="true" size={14} className="mr-1 inline align-[-2px] text-teal-700" />
          AI-written notes and workout tips: {state.granted ? 'on' : 'off'}
        </h3>
        <button
          type="button"
          disabled={saving || (readOnly && !state.granted)}
          onClick={() => void set(!state.granted)}
          className="shrink-0 rounded-md border border-gray-300 px-3 py-1 font-medium text-portal-brand hover:bg-gray-100 disabled:opacity-50"
        >
          {state.granted ? 'Turn off' : 'Turn on'}
        </button>
      </div>
      <p className="mt-1 text-portal-text-secondary">
        When on, figures from your record are sent to Anthropic, an AI company, whose Claude model
        writes the notes: your 30-day wearable figures (activity, sleep, body measures including
        weight, heart, blood pressure, breathing and walking), your most recent days, and your
        recorded workouts (activity type, length, distance, energy, heart rate, part of the day
        and how many days ago). Your name, contact details, date of birth, diagnoses, device
        names, calendar dates and workout titles are not sent. You can turn this off at any time.
      </p>
      {error && <p role="alert" className="mt-1 text-red-600">{error}</p>}
    </section>
  );
}
