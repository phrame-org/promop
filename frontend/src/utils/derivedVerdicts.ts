/**
 * Derived defining-event verdicts whose NULL means "insufficient information"
 * rather than a patient's own Unknown answer (#2830, #2908).
 *
 * The patient report and the patient tab print the distinct label for an
 * unresolved verdict; other tri-state fields keep "Unknown".
 */
export const UNRESOLVED_VERDICT_FIELDS = new Set([
  'meets_crab',
  'meets_slim',
]);

export const UNRESOLVED_VERDICT_LABEL = 'Insufficient information';

/** The display label for a NULL derived verdict, or undefined for other fields. */
export function unresolvedVerdictLabel(name: string): string | undefined {
  return UNRESOLVED_VERDICT_FIELDS.has(name) ? UNRESOLVED_VERDICT_LABEL : undefined;
}
