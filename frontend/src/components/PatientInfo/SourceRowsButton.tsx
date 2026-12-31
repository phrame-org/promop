import { useContext, useEffect, useState } from 'react';
import { Rows3 } from 'lucide-react';
import api from '@/api/axios';
import { formatMoment, DASH } from '@/components/Patient/omopRows';
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger,
} from '@/components/ui-labs/dialog';
import { SourceRowsContext, type FieldSourceRows, type SourceRow, type SourceRows } from './sourceRows';

/**
 * A field's "source rows" control (#3081): the OMOP rows behind its value,
 * read when it is opened. Shown only for those who may view OMOP data, and only
 * for a field the server can trace.
 */
export default function SourceRowsButton({ name, label, buttonName }: {
  name: string;
  label: string;
  /** Tells apart controls that share a field, and so a label. */
  buttonName?: string;
}) {
  const context = useContext(SourceRowsContext);
  const [open, setOpen] = useState(false);
  if (!context || !context.fields.has(name)) return null;
  return (
    // The trigger belongs to the dialog so that closing it gives focus back.
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <button
          type="button"
          aria-label={`Source rows for ${buttonName ?? label}`}
          title="Source rows in OMOP"
          className="inline-flex text-portal-text-secondary hover:text-portal-text-primary"
        >
          <Rows3 size={12} aria-hidden="true" />
        </button>
      </DialogTrigger>
      {open && (
        <DialogContent className="max-h-[85vh] max-w-[60rem] overflow-y-auto">
          <SourceRowsBody context={context} name={name} label={label} onClose={() => setOpen(false)} />
        </DialogContent>
      )}
    </Dialog>
  );
}

function truncation(result: FieldSourceRows, shown: number): string {
  if (!result.truncated) return '';
  const end = result.truncated_keeps === 'oldest' ? 'the oldest rows are kept and newer ones left out'
    : result.truncated_keeps === 'mixed' ? 'each input keeps the end its rule reads'
      : 'the newest rows are kept and older ones left out';
  return ` List truncated: showing ${shown} of ${result.total_rows} rows; ${end}. Rows the value was read from are always included.`;
}

function explanation(result: FieldSourceRows): string {
  switch (result.selection_status) {
    case 'identified':
      return 'Rows marked "Current value" supply the value on the record. The others are candidate rows the derivation reads for this field.'
        + (result.pending_edit ? ' This field also has an edit that is still pending, so the value shown may differ.' : '');
    case 'pending_edit':
      return result.source_rows.length
        ? 'This field has an edit that its OMOP rows do not yet give. These are candidate rows, not the source of the value shown.'
        : 'This value was edited on the record and no OMOP row backs it yet.';
    case 'candidates':
      return 'Candidate source rows. None could be confirmed as the one supplying the current value.';
    default:
      return 'No OMOP source rows were found for this field. The value may have been entered directly on the record. Entered-in-error and unconfirmed (provisional) rows are not listed.';
  }
}

function SourceRowsBody({ context, name, label, onClose }: {
  context: SourceRows; name: string; label: string; onClose: () => void;
}) {
  const [result, setResult] = useState<FieldSourceRows | null>(null);
  const [failed, setFailed] = useState(false);
  const { personId, onOpenOmopRows } = context;

  useEffect(() => {
    let current = true;
    (async () => {
      try {
        const res = await api.get<FieldSourceRows>(`/v1/patient-records/${personId}/field-provenance/${name}/`);
        if (current) setResult(res.data);
      } catch {
        if (current) setFailed(true);
      }
    })();
    return () => { current = false; };
  }, [personId, name]);

  const rows = result?.source_rows ?? [];
  return (
    <>
      <DialogHeader>
        <DialogTitle>Source rows: {label}</DialogTitle>
        <DialogDescription>
          {result ? explanation(result) : 'The OMOP rows behind this value.'}
        </DialogDescription>
      </DialogHeader>
      {failed && <p role="alert" className="text-sm text-red-600">Could not load the source rows.</p>}
      {!failed && !result && <p role="status" className="text-sm text-muted-foreground">Loading source rows…</p>}
      {result && rows.length > 0 && (
        <>
          <div className="overflow-x-auto rounded-md border border-border">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-[11px] uppercase text-slate-500">
                <tr>
                  {['Table', 'Concept', 'Value', 'Unit', 'Date', 'Date and time', ''].map((heading, i) => (
                    <th key={i} scope="col" className="px-3 py-2 font-semibold">{heading || <span className="sr-only">OMOP tab</span>}</th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {rows.map((row) => (
                  <Row key={`${row.constituent_field ?? ''}-${row.table}-${row.id}`} row={row}
                    onOpen={onOpenOmopRows && row.focus ? () => { onClose(); onOpenOmopRows(row.focus!); } : undefined} />
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-xs text-muted-foreground">
            Values are as the OMOP row holds them; the record may show them converted or summarized.
            {truncation(result, rows.length)}
          </p>
        </>
      )}
    </>
  );
}

function Row({ row, onOpen }: { row: SourceRow; onOpen?: () => void }) {
  const concept = row.concept_id ? row.concept_name : null;
  const code = row.concept_id ? [row.vocabulary_id, row.concept_code].filter(Boolean).join(' ') : '';
  const value = row.value_unproven
    ? 'Not shown: unit cannot be confirmed'
    : row.value === null || row.value === undefined || row.value === '' ? DASH : String(row.value);
  return (
    <tr className={`align-top ${row.selected ? 'bg-emerald-50' : ''}`}>
      <td className="px-3 py-2">
        {row.table}
        <span className="block font-mono text-muted-foreground">#{row.id}</span>
        {row.constituent_field && <span className="block text-muted-foreground">for {row.constituent_field}</span>}
      </td>
      <td className="px-3 py-2">
        {concept || row.source_value || DASH}
        {code && <span className="block font-mono text-muted-foreground">{code}</span>}
        {row.source_value && concept && <span className="block text-muted-foreground">Source: {row.source_value}</span>}
      </td>
      <td className="px-3 py-2 break-words">
        {value}
        {row.selected && (
          <span className="mt-0.5 block w-fit rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-semibold text-emerald-800">
            Current value
          </span>
        )}
      </td>
      <td className="px-3 py-2">{row.unit || DASH}</td>
      <td className="whitespace-nowrap px-3 py-2">
        {row.date || DASH}
        {row.end_date && <span className="block text-muted-foreground">to {row.end_date}</span>}
      </td>
      <td className="whitespace-nowrap px-3 py-2">{row.datetime ? formatMoment(row.datetime, row.date).text : DASH}</td>
      <td className="whitespace-nowrap px-3 py-2">
        {onOpen && (
          <button type="button" onClick={onOpen} className="text-portal-brand hover:underline"
            aria-label={`Open ${row.table} row ${row.id} in the OMOP tab`}>
            Open in OMOP
          </button>
        )}
      </td>
    </tr>
  );
}
