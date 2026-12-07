import { clinicalClient, clinicalUrl } from '@/api/clinicalTransport';
import { answerLabelsFrom, buildPatientReport, loadReportExtras, type DiseaseType, type FieldAnswerLabels } from './patientReport';
import { fetchWritableFields } from '@/hooks/useWritableFields';
import { renderReportPdf } from './renderReportPdf';
import { saveBlob } from '@/utils/download';

export function saveFile(data: BlobPart, filename: string, type: string) {
  saveBlob(new Blob([data], { type }), filename);
}

/** `patient-123-record`, or the patient's own wording when it is their copy. */
export const baseFilename = (personId: number, patientMode: boolean) =>
  patientMode ? 'my-health-record' : `patient-${personId}-record`;

/**
 * Save the signed FHIR export byte for byte. Parsing and re-serialising it, as
 * this used to, re-indents the JSON and so voids the digest and signature the
 * server computed over exactly the bytes it sent.
 */
export async function downloadFhir(personId: number, patientMode: boolean) {
  const response = await clinicalClient().get(
    clinicalUrl(`/v1/patient-records/${personId}/export-fhir/`),
    { responseType: 'blob' },
  );
  saveFile(response.data as Blob, `${baseFilename(personId, patientMode)}.fhir.json`, 'application/fhir+json');
}

export async function downloadPdf(input: {
  record: Record<string, unknown>;
  name: string;
  personId: number;
  diseaseType: DiseaseType;
  diseaseLabel?: string;
  patientMode: boolean;
  /** Reviewed boolean wording from the descriptor, so the paper copy asks the
   *  same question as the form (#2640). */
  answerLabels?: FieldAnswerLabels;
}) {
  const extras = await loadReportExtras(input.personId, input.patientMode);
  // The descriptor is per patient and cached by the page, but the download
  // must not depend on whether that render had finished: reading it here uses
  // the same cache (or the same in-flight request), so the first PDF says the
  // same words as a later one (#2640 review). A descriptor that cannot be
  // read must not stop the report: it falls back to Yes/No, as the form does
  // when the descriptor is unavailable.
  const answerLabels = input.answerLabels
    ?? answerLabelsFrom(await fetchWritableFields(input.personId).catch(() => ({})));
  const bytes = renderReportPdf(buildPatientReport({ ...input, extras, answerLabels }));
  saveFile(bytes as BlobPart, `${baseFilename(input.personId, input.patientMode)}.pdf`, 'application/pdf');
}
