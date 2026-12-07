import { useEffect, useState } from 'react';
import { clinicalClient, clinicalUrl } from '@/api/clinicalTransport';
import { useVocabulary } from '@/hooks/useVocabulary';
import { usePatientFormStore } from '@/federation/PatientFormContext';
import { Button } from '@/components/shadcn/button';

export interface ConditionsAnswer {
  no_pre_existing_conditions: boolean | null;
  preexisting_conditions: string[] | null;
  /** The generic "adopt these server values" channel (#2606) also carries an
   * explicit answer's field, so the payload is not closed to these two keys. */
  [field: string]: unknown;
}

/**
 * The pre-existing-conditions answer: one checklist, one Save (#2719).
 *
 * "No pre-existing conditions" and the categories answer different questions and
 * cannot both be true, so choosing one clears the other. The answer is written
 * through its own endpoint, not the form's autosave: it carries an attestation
 * and a stale-snapshot check (#1988), and the issue's testers preferred an
 * explicit Save. An uncoded category the vocabulary no longer carries is shown
 * and blocks saving until it is resolved.
 */
export default function PreexistingConditionsAnswer({
  personId, flag, categories, readOnly, onSaved,
}: {
  personId: number;
  flag: unknown;
  categories: unknown;
  readOnly: boolean;
  onSaved: (answer: ConditionsAnswer) => void | Promise<void>;
}) {
  const store = usePatientFormStore();
  const { options, loading } = useVocabulary('pre-existing-condition-category', 'code');
  const [selected, setSelected] = useState<string[]>(
    Array.isArray(categories) ? categories.filter((v): v is string => typeof v === 'string') : []);
  const [noneSelected, setNoneSelected] = useState(flag === true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [loaded, setLoaded] = useState<ConditionsAnswer | null>(null);
  // A 409 means the snapshot these notes describe is stale. Until a fresh
  // answer arrives, the widget must not assert what the server now stores.
  const [conflict, setConflict] = useState(false);
  const needsSnapshot = flag === undefined;
  const answerFlag = needsSnapshot ? loaded?.no_pre_existing_conditions : flag;
  const answerCategories = needsSnapshot ? loaded?.preexisting_conditions : categories;
  const ready = !needsSnapshot || loaded !== null;

  // A saved answer comes back as new props — or, on a host that withholds the
  // flag, as the snapshot this component fetched. Re-seed from the effective
  // answer during render instead of remounting on a key: a remount also dropped
  // the "Saved." confirmation the save had just set.
  const answerKeyOf = (nextFlag: unknown, nextCategories: unknown) =>
    JSON.stringify([nextFlag ?? null, nextCategories ?? null]);
  const seedDraft = (nextFlag: unknown, nextCategories: unknown) => {
    const stored = Array.isArray(nextCategories)
      ? nextCategories.filter((v): v is string => typeof v === 'string') : [];
    setSelected(stored);
    setNoneSelected(nextFlag === true && stored.length === 0);
  };
  const answerKey = answerKeyOf(answerFlag, answerCategories);
  const [seededFrom, setSeededFrom] = useState(answerKey);
  if (seededFrom !== answerKey) {
    setSeededFrom(answerKey);
    setConflict(false);
    seedDraft(answerFlag, answerCategories);
    // An answer that changed outside this editor answers its old alert and
    // outdates its old confirmation. Our own save is still busy when its result
    // arrives, and sets its message after.
    if (!busy) {
      setError('');
      setMessage('');
    }
  }
  useEffect(() => {
    if (!needsSnapshot) return;
    let cancelled = false;
    clinicalClient().get<ConditionsAnswer>(clinicalUrl(
      `/v1/patient-records/${personId}/preexisting-conditions-answer/`,
    )).then(({ data }) => {
      if (cancelled) return;
      setLoaded(data);
      seedDraft(data.no_pre_existing_conditions, data.preexisting_conditions);
    }).catch(() => {
      if (!cancelled) setError('Could not load the current answer. Reopen the page to try again.');
    });
    return () => { cancelled = true; };
  }, [needsSnapshot, personId]);

  const malformed = answerCategories != null && (
    !Array.isArray(answerCategories)
    || answerCategories.some(value => typeof value !== 'string'));
  const storedCodes = Array.isArray(answerCategories)
    ? answerCategories.filter((v): v is string => typeof v === 'string') : [];
  // An unrecognized stored code is the record's answer, not a draft choice:
  // clearing the draft must not let `set_none` erase evidence nobody reviewed.
  const storedUnknownCodes = storedCodes.filter(
    code => !options.some(option => option.value === code));
  const sameSet = (a: string[], b: string[]) =>
    a.length === b.length && [...a].sort().join('\n') === [...b].sort().join('\n');
  // The empty-answer note reads the saved snapshot, not the draft (#3061). An
  // empty draft over a stored category is an unsaved edit: the server still
  // holds the category until Save succeeds, so the widget must not claim it was
  // cleared. A differing draft is called out as unsaved instead.
  const storedAnswerEmpty = !malformed && !conflict
    && answerFlag == null && storedCodes.length === 0;
  const draftDiffers = noneSelected !== (answerFlag === true)
    || !sameSet(selected, storedCodes);
  const labelFor = (code: string) =>
    options.find(option => option.value === code)?.label ?? code;
  const savedAnswerLabel = storedCodes.length > 0
    ? storedCodes.map(labelFor).join(', ')
    : answerFlag === true ? 'No pre-existing conditions'
      : answerFlag === false ? 'Conditions were reported earlier' : null;
  const savedAnswerName = conflict ? 'Last seen answer' : 'Saved answer';
  // "No pre-existing conditions" is also how a stored "none" is reaffirmed, so
  // it always enables Save; a stored "none" also has to be saveable when it is
  // cleared. The categories enable it only when they changed.
  const dirty = noneSelected || answerFlag === true
    || !sameSet(selected, storedCodes);
  const locked = readOnly || busy || !ready;
  const canSave = ready && !malformed && dirty
    && (noneSelected || storedUnknownCodes.length === 0)
    && (noneSelected || selected.length === 0 || (!loading && options.length > 0));

  const toggleCategory = (code: string, checked: boolean) => {
    setNoneSelected(false);
    setSelected(checked ? [...selected, code] : selected.filter(value => value !== code));
    setMessage('');
  };

  const save = async (override?: 'withdraw') => {
    const action = override ?? (noneSelected ? 'set_none' : 'set_categories');
    setBusy(true);
    setError('');
    setMessage('');
    // The answer endpoint bypasses the save queue; hold the host's listeners
    // until the answer, its acknowledgement and `onSaved` land.
    store?.beginBypassWrite();
    try {
      const { data } = await clinicalClient().post<ConditionsAnswer>(
        clinicalUrl(`/v1/patient-records/${personId}/preexisting-conditions-answer/`), {
          // `set_none` clears any recorded categories and confirms "none" in one
          // atomic answer; a plain `confirm_none` refuses to overwrite them.
          action,
          expected_flag: answerFlag ?? null,
          expected_categories: answerCategories ?? null,
          ...(action === 'set_categories' ? { categories: selected } : {}),
        });
      // On a host that withholds the flag the fetched snapshot is the only
      // saved answer, so it has to take the response too; seed the draft with it
      // in the same update, or the re-seed would treat the acknowledged answer
      // as an external change and drop "Saved.".
      if (needsSnapshot) {
        setLoaded(data);
        setSeededFrom(answerKeyOf(data.no_pre_existing_conditions, data.preexisting_conditions));
        seedDraft(data.no_pre_existing_conditions, data.preexisting_conditions);
      }
      setConflict(false);
      await onSaved(data);
      setMessage('Saved.');
    } catch (e) {
      const status = (e as { response?: { status?: number } }).response?.status;
      if (status === 409) setConflict(true);
      setError(status === 409
        ? 'This answer changed elsewhere. Reopen the page to see the current answer.'
        : 'Could not save the answer. Reopen the page before retrying.');
      store?.failBypassWrite('Could not save the pre-existing conditions answer.');
    } finally {
      store?.endBypassWrite();
      setBusy(false);
    }
  };

  return <div className="space-y-3">
    <p className="text-sm font-medium">Pre-existing Conditions</p>
    <p className="text-sm text-muted-foreground">
      Select all applicable conditions, or choose “No pre-existing conditions”.
    </p>
    {!ready && <p className="text-sm text-muted-foreground">Loading the current answer…</p>}
    {ready && answerFlag === false && selected.length === 0 && (
      <p className="text-sm text-muted-foreground">
        Conditions were reported earlier. Select them below if you know them.
      </p>
    )}
    {ready && storedAnswerEmpty && (
      <p className="text-sm text-muted-foreground">No answer yet.</p>
    )}
    {ready && !malformed && draftDiffers && !busy && (
      <p role="status" aria-live="polite" className="text-sm text-muted-foreground">
        Unsaved changes.{savedAnswerLabel && ` ${savedAnswerName}: ${savedAnswerLabel}.`}
      </p>
    )}
    {malformed && <p role="alert">The recorded categories need review. Reopen the page.</p>}
    {ready && !malformed && storedUnknownCodes.length > 0 && (
      <p role="alert">
        Some recorded categories need review: {storedUnknownCodes.join(', ')}.
      </p>
    )}
    {!malformed && ready && <>
      <label className="flex items-center gap-2 text-sm font-medium">
        <input type="checkbox" disabled={locked} checked={noneSelected}
          onChange={e => {
            setNoneSelected(e.target.checked);
            if (e.target.checked) setSelected([]);
            setMessage('');
          }} />
        No pre-existing conditions
      </label>
      <div role="group" aria-label="Pre-existing condition categories"
        className="space-y-1 rounded-md border border-input p-3">
        {loading ? <p className="text-sm">Loading conditions…</p> : options.length ? options.map(option => <label
          key={option.value} className="flex items-center gap-2 text-sm">
          <input type="checkbox" disabled={locked} checked={selected.includes(option.value)}
            onChange={e => toggleCategory(option.value, e.target.checked)} />{option.label}
        </label>) : <p className="text-sm text-muted-foreground">
          Could not load the condition list. Reopen the page to edit conditions.
        </p>}
      </div>
      <div className="flex items-center gap-3">
        <Button type="button" size="sm" disabled={locked || !canSave} onClick={() => save()}>Save</Button>
        {answerFlag === false && storedCodes.length === 0 && (
          <button type="button" className="text-xs underline" disabled={locked}
            onClick={() => save('withdraw')}>Clear answer</button>
        )}
        {!readOnly && storedCodes.length > storedUnknownCodes.length && (
          <p className="text-xs text-muted-foreground">
            To remove recorded conditions, unselect them and save.
          </p>
        )}
      </div>
    </>}
    {busy && <p role="status">Saving…</p>}
    {message && <p role="status">{message}</p>}
    {error && <p role="alert">{error}</p>}
  </div>;
}
