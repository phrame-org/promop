import { createContext, useEffect, useState } from 'react';
import api from '@/api/axios';
import type { OmopFocus } from '@/components/Patient/omopRows';

/** One OMOP row behind a PatientRecord field, as `field-provenance` returns it (#3081). */
export interface SourceRow {
  table: string;
  id: number;
  concept_id: number | null;
  concept_name: string | null;
  concept_code?: string | null;
  vocabulary_id?: string | null;
  source_value?: string | null;
  value: unknown;
  unit?: string | null;
  date?: string | null;
  datetime?: string | null;
  start_date?: string | null;
  end_date?: string | null;
  /** The derivation is shown to take the current value from this row. */
  selected: boolean;
  /** For a composite field, the input this row feeds. */
  constituent_field?: string;
  /** The stored number's unit cannot be shown, so no number is given. */
  value_unproven?: boolean;
  /** Where the OMOP tab holds the row. */
  focus?: OmopFocus;
}

export interface FieldSourceRows {
  field: string;
  description: string;
  selection_status: 'identified' | 'candidates' | 'pending_edit' | 'no_rows';
  pending_edit: boolean;
  total_rows: number;
  truncated?: boolean;
  /** The end of the history a cut list kept; `mixed` when a composite's inputs differ. */
  truncated_keeps?: 'newest' | 'oldest' | 'mixed' | null;
  source_rows: SourceRow[];
}

export interface SourceRows {
  personId: string;
  /** The fields that have an OMOP source lookup. */
  fields: ReadonlySet<string>;
  onOpenOmopRows?: (focus: OmopFocus) => void;
}

/**
 * Whether patient-editor fields offer their source rows. Set once by the patient
 * page, for those who may view OMOP data. Without a provider it is off.
 */
export const SourceRowsContext = createContext<SourceRows | null>(null);

const NONE: ReadonlySet<string> = new Set();

/**
 * The fields of a record that can be traced, read once per page and only for
 * someone who may view OMOP data. Empty until it answers, and when it fails.
 */
export function useSourceRowFields(personId: string | undefined, enabled: boolean): ReadonlySet<string> {
  const [read, setRead] = useState<{ personId: string; fields: ReadonlySet<string> } | null>(null);
  useEffect(() => {
    if (!enabled || !personId) return;
    let current = true;
    (async () => {
      try {
        const res = await api.get<{ fields?: string[] }>(`/v1/patient-records/${personId}/source-row-fields/`);
        if (current) setRead({ personId, fields: new Set(res?.data?.fields ?? []) });
      } catch {
        // No control is offered; the page itself is unaffected.
      }
    })();
    return () => { current = false; };
  }, [personId, enabled]);
  return enabled && read && read.personId === personId ? read.fields : NONE;
}
