/**
 * The exact disease spelling to catalog code map (#3098).
 *
 * The backend resolves a catalog by exact code/title; a subtype the 25-disease
 * list makes its own diagnosis must not be sent as its parent. There is no
 * substring match: `Smoldering Multiple Myeloma` is not `Multiple Myeloma`.
 */
const DISEASE_ALIASES = new Map<string, string>([
  ['c3242', 'C3242'],
  ['mm', 'C3242'],
  ['myeloma', 'C3242'],
  ['multiple myeloma', 'C3242'],
  ['c3209', 'C3209'],
  ['fl', 'C3209'],
  ['follicular lymphoma', 'C3209'],
  ['c9335', 'C9335'],
  ['bc', 'C9335'],
  ['breast', 'C9335'],
  ['breast cancer', 'C9335'],
  ['c2987', 'C2987'],
  ['cll', 'C2987'],
  ['chronic lymphocytic leukemia', 'C2987'],
  ['chronic lymphocytic leukaemia', 'C2987'],
  ['mcl', 'MCL'],
  ['mantle cell lymphoma', 'MCL'],
  ['dlbcl', 'DLBCL'],
  ['diffuse large b-cell lymphoma', 'DLBCL'],
]);

const CATEGORY_CODES = new Map<string, string>([
  ['myeloma', 'C3242'],
  ['cll', 'C2987'],
  ['breast', 'C9335'],
]);

export function diseaseToDiseaseCode(
  disease: unknown,
  diseaseType = 'other',
  catalogCode?: string | null,
  catalogFor?: string | null,
): string | undefined {
  // `Other` is a sentinel, never a diagnosis: no catalog code, even a stale
  // one the server still carries beside it, may make it look like one.
  if (isOtherDisease(disease)) return undefined;
  // The server owns disease identity: its exact code wins when it sent one,
  // but only beside the disease text it describes. A code-only payload cannot
  // prove which diagnosis it belongs to, so an unsaved edit must not reuse it.
  const sameDisease = typeof catalogFor === 'string' && catalogFor.trim().length > 0
    && typeof disease === 'string'
    && catalogFor.trim().toLowerCase() === disease.trim().toLowerCase();
  if (sameDisease && typeof catalogCode === 'string' && catalogCode.trim()) {
    return catalogCode.trim();
  }
  if (typeof disease === 'string') {
    const text = disease.trim().toLowerCase().replace(/\s+/g, ' ');
    // A named diagnosis resolves exactly or not at all; the category tab is
    // not evidence for it. A subtype therefore asks for no parent catalog.
    if (text) return DISEASE_ALIASES.get(text);
  }
  return CATEGORY_CODES.get(diseaseType);
}

export interface ReturnedDiseaseCatalog {
  disease?: string | null;
  disease_catalog_code?: string | null;
  disease_catalog_for?: string | null;
}

/** Adopt the server's disease catalog pair after a disease PATCH when it
 *  still describes the disease currently in the editor. */
export function adoptReturnedDiseaseCatalog(
  currentDisease: unknown,
  returned: ReturnedDiseaseCatalog | undefined,
): { disease_catalog_code: string | null; disease_catalog_for: string | null } | null {
  if (!returned || !('disease_catalog_code' in returned)) return null;
  const returnedFor = returned.disease_catalog_for ?? null;
  const returnedCode = returned.disease_catalog_code ?? null;
  const acknowledged = returnedFor ?? returned.disease ?? null;
  const matches = typeof currentDisease === 'string' && typeof acknowledged === 'string'
    && currentDisease.trim().toLowerCase() === acknowledged.trim().toLowerCase();
  return matches ? { disease_catalog_code: returnedCode, disease_catalog_for: returnedFor } : null;
}

/** Whether the value is the `Other` sentinel rather than a named diagnosis. */
export function isOtherDisease(disease: unknown): boolean {
  return typeof disease === 'string'
    && disease.trim().toLowerCase() === 'other';
}

/** Whether the value names a diagnosis: non-blank and not the `Other` sentinel. */
export function isNamedDisease(disease: unknown): boolean {
  return typeof disease === 'string'
    && disease.trim().length > 0 && !isOtherDisease(disease);
}

/** The highest line number the record's line rows carry; 0 when there are none.
 *  A row without a readable `line` (missing, null, non-numeric, or a null row)
 *  counts as no line rather than turning the result into NaN. */
export function lastRecordedTherapyLine(lines: unknown): number {
  if (!Array.isArray(lines)) return 0;
  return lines.reduce<number>((max, row) => {
    const line = Number((row as { line?: unknown } | null)?.line);
    return Number.isFinite(line) ? Math.max(max, line) : max;
  }, 0);
}

/**
 * The therapy-regimen round for the next planned line, shared by the Treatment
 * tab and the federated store so the two surfaces ask the catalog the same
 * question. The derived `therapy_lines_count` still counts: an imported
 * patient can carry a count of 1 without readable line rows, and the next
 * planned round is then second-line.
 */
export function plannedTherapyRound(therapyLinesCount: unknown, lines: unknown): string {
  const raw = String(therapyLinesCount ?? '');
  const count = raw === '3+' ? 3 : parseInt(raw) || 0;
  const next = Math.max(count, lastRecordedTherapyLine(lines)) + 1;
  return next === 1 ? 'first_line_therapy'
    : next === 2 ? 'second_line_therapy'
    : 'later_line_therapy';
}
