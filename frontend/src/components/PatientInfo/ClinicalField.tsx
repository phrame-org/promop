import { useContext, useState } from 'react';
import Field from './Field';
import { today } from '@/api/clinicalFacts';
import type { VocabSource } from '@/hooks/useVocabulary';
import { editableWithoutFormStore, type FieldDescriptor } from '@/hooks/useWritableFields';
import {
  computedNoInputsNote, hasRecordedComputedValue, isComputedNoInputs,
} from '@/federation/computedNoInputs';
import { PatientFormReadOnlyContext, usePatientFormStore } from '@/federation/PatientFormContext';
import PatientFieldEditor from '@/federation/PatientFieldEditor';
import ExplicitAnswerActions from './ExplicitAnswerActions';
import { useFieldMembership } from './DiseaseProfile';
import type { OptionInput } from './utils';
import { unresolvedVerdictLabel } from '@/utils/derivedVerdicts';

interface Props {
  label: string;
  name: string;
  type: 'text' | 'number' | 'date' | 'boolean' | 'select' | 'multiselect' | 'email';
  value: unknown;
  /** Choices for a select. The descriptor's own `options` win when it has them:
   *  those are the curated set the server resolves a concept from, so a local
   *  list could offer a value the write would then fail to code. */
  options?: OptionInput[];
  vocabSource?: VocabSource | null;
  /** Mark a control the API has no field for at all — distinct from one it
   *  refuses to write. See #646. */
  unknownField?: boolean;
  descriptor?: FieldDescriptor;
  onChange: (name: string, value: unknown, date?: string) => void;
  /** Date precision for date fields (e.g. date_of_birth). */
  precision?: 'day' | 'month' | 'year' | null;
  /** Event date for this edit, shared across the tab. */
  date?: string;
  onDateChange?: (date: string) => void;
  /** Print the reason under the field. Off for a tab where every field shares
   *  one reason — repeating the same paragraph beside 25 boxes buries it. The
   *  tab states it once instead. */
  showReason?: boolean;
  /** The tab's reviewed label already names the unit (for example
   *  "Hemoglobin (g/dL)"). The federated editor then leaves the unit out of
   *  its own suffix, so the row shows it once (#5704). */
  labelIncludesUnit?: boolean;
  /** The patient this row belongs to. An explicit answer is written through its
   *  own endpoint, which needs the record; a field without it stays read-only. */
  personId?: number;
  /** Server values to adopt without a write (an explicit answer's response). */
  onServerValues?: (values: Record<string, unknown>) => void | Promise<void>;
  /** Mark a value that is not a proposal "Accepted" (the Wearables tab, #2835). */
  showAccepted?: boolean;
}

/**
 * A PatientRecord field rendered according to what the server says can be done
 * with it.
 *
 * The projection is derived and owns no writable clinical column, so a box is
 * typeable only when the server can name the OMOP fact behind it. Anything else
 * renders read-only *with the reason* — a field that is computed from height and
 * weight, or that mirrors another column, is not "broken", and saying so is the
 * difference between a UI that looks unfinished and one that explains itself.
 *
 * An absent descriptor means read-only. Failing closed matters: offering an edit
 * the server will refuse is worse than showing a value that cannot yet be changed.
 */
export default function ClinicalField({
  label,
  name,
  type,
  value,
  descriptor,
  onChange,
  options,
  vocabSource,
  unknownField,
  precision,
  date,
  onDateChange,
  showReason = true,
  labelIncludesUnit = false,
  personId,
  onServerValues,
  showAccepted,
}: Props) {
  const store = usePatientFormStore();
  const formReadOnly = useContext(PatientFormReadOnlyContext);
  const empty = value === undefined || value === null || value === ''
    || (Array.isArray(value) && value.length === 0);
  // Called before the store branch returns, so the hook order never changes.
  // Only DiseaseTab provides a disease profile (#2332); the store branch below
  // is reached there only by the federated widget, which passes no category.
  const membership = useFieldMembership(descriptor, !empty);
  // Only the store-less path reads this; the store branch below renders its own editor.
  const writable = editableWithoutFormStore(descriptor) && membership.member;
  // The server says which booleans are three-valued (Yes / No / Unknown, with
  // Unknown an answer of its own, #5521); the federated editor reads the same
  // flag, so a tab never has to repeat the list.
  const triState = descriptor?.tri_state === true;
  const unknownLabel = unresolvedVerdictLabel(name);
  // A tab that shares one date across its fields passes it in — a blood panel is
  // drawn once. A tab whose results come from different specimens, as a pathology
  // report's do, can leave it out and get a date per field rather than one date
  // pretending to cover all of them.
  const [ownDate, setOwnDate] = useState(today());
  // The date shown is a default, not an instruction: only a date the user
  // picked travels with the value, so a value reverted before autosave sends
  // nothing (#2454).
  const [datePicked, setDatePicked] = useState(false);
  const eventDate = date ?? ownDate;
  // A field the server marks `dated` is an event: its value and the date it was
  // observed are one edit. Tabs that share one date pass `onDateChange`; a tab
  // that leaves the date per field still reports it here (#2439).
  const change = (field: string, next: unknown) => {
    if (descriptor?.dated && !onDateChange && datePicked) onChange(field, next, eventDate);
    else onChange(field, next);
  };
  // Both the tabbed profile and embedded Trial Details use the same control,
  // dependency dialogs and save queue. Dedicated authoring views remain separate.
  if (store) return <PatientFieldEditor store={store} name={name} label={label}
    labelIncludesUnit={labelIncludesUnit} readOnly={formReadOnly} options={options}
    controlType={type} />;
  // `absent` is stronger than "not writable": the server has no such field.
  const absent = !!unknownField;
  // The stored text is the option's value; a renamed answer shows its new label.
  const curated = descriptor?.options?.map((o) => (o.label && o.label !== o.value ? { value: o.value, label: o.label } : o.value));
  const choices = curated ?? options;
  // `multiple` is the descriptor saying several answers are stored at once,
  // comma-joined — SCT history is "autologous SCT,tandem SCT". Rendering that as
  // a single select would silently discard every answer but one.
  const control = choices?.length
    ? (descriptor?.multiple ? 'multiselect' : 'select')
    : type;

  // The record's disease does not own this field and it holds no value: nothing to show.
  if (membership.hidden) return null;

  if (!writable) {
    const computedNote = membership.member && isComputedNoInputs(descriptor)
      ? computedNoInputsNote(descriptor, hasRecordedComputedValue(value))
      : undefined;
    const reason =
      (membership.member ? undefined : `Not part of the ${membership.label} record.`)
      ?? computedNote
      ?? descriptor?.reason
      ?? (descriptor?.answerable
        // An answerable field is not derived: this surface cannot offer its
        // endpoint (no patient or no way to apply the answer) (#2606 review).
        ? 'Answered through its own endpoint; this view cannot offer the action.'
        : absent
          // Not a PatientRecord column at all: the API neither returns it nor
          // accepts it, so the box could never show a value and never save one.
          // Saying "derived" here would be wrong in the other direction (#646).
          ? 'Not stored on the patient record yet.'
          : 'Derived from OMOP data; not editable here.');
    // An answer with its own endpoint is not a read-only value: the server
    // advertises the actions, and this is the surface that renders them (#2606).
    // A field outside the record's disease stays read-only (#2332).
    const answerEndpoint = membership.member && descriptor?.answerable === true
      && descriptor.endpoint === 'negative-answer'
      ? descriptor.endpoint : undefined;
    return (
      <div>
        <Field
          label={label}
          name={name}
          type={control}
          value={value}
          options={choices}
          onChange={onChange}
          readOnly
          triState={triState}
          unknownLabel={unknownLabel}
          answerLabels={descriptor?.answer_labels}
          precision={precision}
          showAccepted={showAccepted}
        />
        {answerEndpoint && personId && onServerValues ? (
          <ExplicitAnswerActions
            personId={personId}
            name={name}
            endpoint={answerEndpoint}
            actions={descriptor?.actions}
            actionLabels={descriptor?.action_labels}
            value={value}
            readOnly={formReadOnly}
            onSaved={onServerValues}
          />
        ) : showReason && (
          <p className="mt-1 text-xs text-muted-foreground" data-testid={`reason-${name}`}
            role={computedNote ? 'note' : undefined}>
            {reason}
          </p>
        )}
      </div>
    );
  }

  return (
    <div>
      <Field
        label={label}
        name={name}
        type={control}
        value={value}
        options={choices}
        vocabSource={vocabSource}
        triState={triState}
        unknownLabel={unknownLabel}
        answerLabels={descriptor?.answer_labels}
        onChange={change}
        precision={precision}
        showAccepted={showAccepted}
      />
      {(onDateChange || descriptor?.dated) && (
        <div className="mt-1 flex items-center gap-2">
          <label
            htmlFor={`${name}-date`}
            className="text-xs text-muted-foreground whitespace-nowrap"
          >
            Result date
          </label>
          <input
            id={`${name}-date`}
            type="date"
            value={eventDate}
            onChange={(e) => {
              const next = e.target.value;
              if (onDateChange) onDateChange(next);
              else {
                setOwnDate(next);
                setDatePicked(true);
                if (value !== undefined && value !== null && value !== '') {
                  onChange(name, value, next);
                }
              }
            }}
            className="rounded-md border border-input px-2 py-1 text-xs"
          />
        </div>
      )}
    </div>
  );
}
