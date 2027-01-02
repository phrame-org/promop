import { useEffect, useRef, useState } from 'react';
import api from '@/api/axios';

/**
 * What the administrator asked for:
 * - `on`: tick "Allow public demo access";
 * - `off`: untick it;
 * - `patient-only`: tick "Allow patient sign-up", which switches the demo off,
 *   since the server never has both on.
 */
export type PublicDemoChange = 'on' | 'off' | 'patient-only';

/** The two sign-up settings as the server has them now. */
export interface SignupSettings {
  allows_patient_signup: boolean;
  allows_patient_only_signup: boolean;
}

interface Props {
  slug: string;
  orgName: string;
  change: PublicDemoChange;
  /** "Allow patient sign-up" is on now, so turning the demo on switches it off. */
  patientSignupOn: boolean;
  /** Called with the settings read on opening, so the page shows what is stored. */
  onRead: (settings: SignupSettings) => void;
  onCancel: () => void;
  onConfirm: () => void;
}

/**
 * Asks before public demo access changes, and says what the change does.
 *
 * It reads the organization when it opens, not when the page loaded: with
 * patients, the demo can't be turned on, and turning it off is for good; and
 * somebody else may have made the change already. The server decides either way;
 * this only explains.
 */
export default function PublicDemoDialog({
  slug, orgName, change, patientSignupOn, onRead, onCancel, onConfirm,
}: Props) {
  // undefined while it is being read, null when it could not be.
  const [hasPatients, setHasPatients] = useState<boolean | null | undefined>(undefined);
  // Public demo access as stored, null when it could not be read.
  const [demoOn, setDemoOn] = useState<boolean | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const onCancelRef = useRef(onCancel);
  const onReadRef = useRef(onRead);
  useEffect(() => { onCancelRef.current = onCancel; onReadRef.current = onRead; });

  useEffect(() => {
    let current = true;
    (async () => {
      try {
        const { data } = await api.get<Partial<SignupSettings> & { has_patients?: boolean }>(`/orgs/${slug}/`);
        if (!current) return;
        setHasPatients(data.has_patients ?? null);
        if (data.allows_patient_signup === undefined) return;
        setDemoOn(data.allows_patient_signup);
        onReadRef.current({
          allows_patient_signup: data.allows_patient_signup,
          allows_patient_only_signup: data.allows_patient_only_signup ?? false,
        });
      } catch {
        // Not known: the text below covers both cases.
        if (current) setHasPatients(null);
      }
    })();
    return () => { current = false; };
  }, [slug]);

  // A modal takes focus when it opens, keeps Tab inside it, closes on Escape
  // and gives focus back.
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    cancelRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onCancelRef.current();
      if (event.key !== 'Tab') return;
      const buttons = [...(dialogRef.current?.querySelectorAll<HTMLElement>('button:not(:disabled)') ?? [])];
      if (!buttons.length) return;
      event.preventDefault();
      const at = buttons.indexOf(document.activeElement as HTMLElement);
      const next = event.shiftKey ? (at <= 0 ? buttons.length : at) - 1 : (at + 1) % buttons.length;
      buttons[next].focus();
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      opener?.focus();
    };
  }, []);

  const turningOn = change === 'on';
  // Somebody else made this change after the page loaded.
  const alreadyDone = demoOn === turningOn;
  const refused = !alreadyDone && turningOn && hasPatients === true;
  const asking = !alreadyDone && !refused;
  const loading = hasPatients === undefined;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <div
        ref={dialogRef}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="public-demo-title"
        aria-describedby="public-demo-text"
        className="w-full max-w-lg rounded-lg border bg-white shadow-xl"
      >
        <h2 id="public-demo-title" className="border-b border-gray-200 px-5 py-4 text-lg font-semibold text-gray-900">
          {refused && "Public demo access can't be turned on"}
          {alreadyDone && `Public demo access is already ${turningOn ? 'on' : 'off'}`}
          {asking && turningOn && 'Are you sure you want to turn on public demo access?'}
          {asking && !turningOn && 'Are you sure you want to turn off public demo access?'}
        </h2>

        <div id="public-demo-text" aria-live="polite" className="space-y-3 px-5 py-4 text-sm text-gray-700">
          {loading && <p>Checking whether {orgName} has patients…</p>}

          {alreadyDone && (
            <p>Someone changed it after you opened this page, which now shows the current settings.</p>
          )}

          {refused && (
            <p>
              {orgName} already has patients, and public demo access would show them to every doctor,
              analyst and admin here. Use a separate organization for a public demo.
            </p>
          )}

          {!loading && asking && turningOn && (
            <>
              <p>This is only for a demo with sample patients. Never use it for real patients.</p>
              <ul className="list-disc space-y-1 pl-5">
                <li>Anyone on the internet will be able to create a patient account at {orgName}.</li>
                <li>
                  Every doctor, analyst and admin here will be able to list and download all of its patients.
                </li>
                {patientSignupOn && (
                  <li>&quot;Allow patient sign-up (own record only)&quot; will be turned off.</li>
                )}
              </ul>
              {hasPatients === null && (
                <p>If {orgName} already has patients, this will be refused.</p>
              )}
            </>
          )}

          {!loading && asking && !turningOn && (
            <>
              {change === 'patient-only' && (
                <p>
                  Allowing patient sign-up turns public demo access off, because the two can&apos;t both be on.
                </p>
              )}
              <ul className="list-disc space-y-1 pl-5">
                {change === 'off' && (
                  <li>People will no longer be able to sign up at {orgName} through the public demo.</li>
                )}
                <li>Accounts and roles that already exist here are kept.</li>
                <li>
                  Doctors and admins here will gain access to any organization that trusts {orgName}. Remove
                  the roles you don&apos;t want first.
                </li>
              </ul>
              {hasPatients && (
                <p className="font-semibold text-red-700">
                  This can&apos;t be undone. {orgName} has patients, so public demo access can&apos;t be
                  turned on again.
                </p>
              )}
              {hasPatients === null && (
                <p className="font-semibold text-red-700">
                  If {orgName} has patients, this can&apos;t be undone: public demo access can&apos;t be turned
                  on again.
                </p>
              )}
              {hasPatients === false && (
                <p>Only staff can turn it on again, and only while {orgName} has no patients.</p>
              )}
            </>
          )}
        </div>

        <div className="flex justify-end gap-2 border-t border-gray-200 px-5 py-3">
          <button
            ref={cancelRef}
            type="button"
            onClick={onCancel}
            className="rounded border border-gray-300 px-3 py-1.5 text-sm text-gray-700 hover:bg-gray-50"
          >
            {asking ? 'Cancel' : 'Close'}
          </button>
          {asking && (
            <button
              type="button"
              disabled={loading}
              onClick={onConfirm}
              className="rounded bg-red-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-red-700 disabled:opacity-50"
            >
              {turningOn ? 'Turn on public demo access' : 'Turn off public demo access'}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
