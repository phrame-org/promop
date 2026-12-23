/**
 * One generic rule for a descriptor entry that is `kind: computed` with no
 * editable inputs (for example plasma cell leukemia, derived from the recorded
 * diagnosis). A client must not offer an editor or an edit prompt for it:
 * show the value and a short patient-facing note, or `Unknown` and the
 * not-recorded note.
 *
 * The wording belongs to the descriptor (`patient_copy`). The descriptor
 * `reason` is integrator copy and is only a fallback when `patient_copy` is
 * absent; the built-in defaults are the last resort for an older producer.
 */

export interface ComputedNoInputsDescriptor {
  kind?: string | null;
  inputs?: unknown;
  reason?: string;
  answerable?: boolean;
  patient_copy?: {
    known?: unknown;
    unknown?: unknown;
  } | null;
}

const DEFAULT_KNOWN_NOTE =
  'Based on your health record. This is not edited here.';
const DEFAULT_UNKNOWN_NOTE = 'Not recorded in your health record yet';

function nonEmpty(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value.trim() : undefined;
}

/** A computed value is recorded unless it is absent, blank text or null.
 *  An empty list is a recorded list result, not Unknown; a list of only blank
 *  items is not a recorded answer. */
export function hasRecordedComputedValue(value: unknown): boolean {
  if (value === null || value === undefined) return false;
  if (typeof value === 'string') return value.trim() !== '';
  if (Array.isArray(value)) {
    if (value.length === 0) return true;
    return value.some((item) => item != null && String(item).trim() !== '');
  }
  return true;
}

/** A missing `inputs` counts as empty, matching the CB/EXACT host rule. */
export function isComputedNoInputs(
  descriptor: ComputedNoInputsDescriptor | null | undefined,
): boolean {
  if (!descriptor || descriptor.kind !== 'computed') return false;
  // An answerable entry has its own endpoint actions, independent of `kind`.
  if (descriptor.answerable === true) return false;
  if (!Array.isArray(descriptor.inputs)) return true;
  return !descriptor.inputs.some(
    (name) => typeof name === 'string' && name.trim().length > 0,
  );
}

/** Patient-facing note for a known or unknown computed-no-inputs value. */
export function computedNoInputsNote(
  descriptor: ComputedNoInputsDescriptor | null | undefined,
  recorded: boolean,
): string {
  const copy = descriptor?.patient_copy;
  const preferred = nonEmpty(recorded ? copy?.known : copy?.unknown);
  if (preferred) return preferred;
  const fallback = nonEmpty(descriptor?.reason);
  if (fallback) return fallback;
  return recorded ? DEFAULT_KNOWN_NOTE : DEFAULT_UNKNOWN_NOTE;
}
