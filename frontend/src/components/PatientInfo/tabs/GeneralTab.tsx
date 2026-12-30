import { useState, useEffect, useMemo, useRef } from 'react';
import { useVocabulary } from '@/hooks/useVocabulary';
import { useCategoryObjects, useAllDiseaseMappings } from '@/hooks/useDiseaseCategories';
import { useAuth } from '@/hooks/useAuth';
import api from '@/api/axios';
import { isStaffOrOrgAdmin } from '@/utils/roles';
import { editableWithoutFormStore, useWritableFields } from '@/hooks/useWritableFields';
import ClinicalField from '../ClinicalField';
import TreatingInstitutionField from '../TreatingInstitutionField';
import Section from '../Section';
import { Input } from '@/components/shadcn/input';
import { usePatientFormReadOnly } from '@/federation/PatientFormContext';
import SelectControl from '../controls/SelectControl';
import { today } from '@/api/clinicalFacts';
import PreexistingConditionsAnswer from '../PreexistingConditionsAnswer';
import {
  COUNTRY_OPTIONS, US_STATES,
  ECOG_OPTIONS, KARNOFSKY_OPTIONS, DISEASE_MANAGEMENT_OPTIONS, DISEASE_STATUS_OPTIONS, CARE_SETTING_OPTIONS,
} from '../patientConstants';

interface Props {
  formData: Record<string, unknown>;
  onChange: (field: string, value: unknown, date?: string) => void;
  editedName: string;
  onNameChange: (name: string) => void;
  onZipcodeChange: (zip: string) => void;
  patientMode?: boolean;
  /** Precise coordinates are matched from the host's own address data; a federated
   *  host that withholds them must not be offered inputs whose save it refuses. */
  showCoordinates?: boolean;
  /** Server values to adopt without a write: an explicit answer's response,
   *  which travels through its own endpoint rather than the PATCH queue. */
  onServerValues?: (values: Record<string, unknown>) => void | Promise<void>;
  conditionsReadOnly?: boolean;
}

interface OrgChoice { id: number; slug: string; name: string }

/**
 * Demographics, diagnosis summary and vitals, rendered against the descriptor.
 *
 * This tab is the one that spans both write targets. Gender, race, ethnicity and
 * the address live on `Person` and are written by patching it; the vitals and
 * the performance scores are OMOP measurements, written as facts that derivation
 * reads back. `writeFieldValue` routes on the target, so the tab does not need
 * to know which is which — only to stop offering boxes the server refuses.
 *
 * Most fields are writable. The rest divide into honest refusals: some are
 * unmapped and have no write path at all yet, and `bmi` is computed from height
 * and weight. Language capabilities are editable on the Behavior tab.
 *
 * Where the descriptor carries its own `options` — gender, race, ethnicity —
 * those win over the local constant. They are the curated set the server
 * resolves a concept from, and a longer local list would offer values the write
 * could not code.
 */
export default function GeneralTab({
  formData, onChange, editedName, onNameChange, onZipcodeChange,
  patientMode = false,
  showCoordinates = true,
  onServerValues,
  conditionsReadOnly = false,
}: Props) {
  // Ask about *this* patient: whether a field may be edited depends on who is
  // asking and whose record it is, not only on whether the field is mapped.
  const personId = (formData?.person_id ?? formData?.person) as number | undefined;
  const { descriptors, loading } = useWritableFields(personId);
  // A read-only form keeps navigation usable, so each writing control opts out.
  const locked = usePatientFormReadOnly();
  const [dates, setDates] = useState<Record<string, string>>({});
  const dateFor = (name: string) => dates[name] ?? today();

  const { source: ecogSource }        = useVocabulary('ecog-status', 'code');
  const { source: karnofskySource }   = useVocabulary('karnofsky-score', 'code');
  const { source: ethnicitySource }   = useVocabulary('ethnicity', 'title');
  const { categories }               = useCategoryObjects();
  const { categoryForDisease, diseasesByCategory, saveDiseaseMapping } = useAllDiseaseMappings();
  const { currentUser } = useAuth();
  const canMapDiseases = !patientMode && isStaffOrOrgAdmin(currentUser);

  // Derive the selected category from the current disease value.
  const currentDisease = (formData?.disease as string) ?? '';
  const derivedCategory = useMemo(
    () => (currentDisease ? categoryForDisease(currentDisease) : null),
    [currentDisease, categoryForDisease],
  );
  const [selectedCategory, setSelectedCategory] = useState<string | null>(null);

  // Sync the local category state when the derived category becomes available.
  useEffect(() => {
    if (derivedCategory && selectedCategory === null) {
      setSelectedCategory(derivedCategory);
    }
  }, [derivedCategory, selectedCategory]);

  const categoryDiseaseOptions = useMemo(
    () => (selectedCategory ? diseasesByCategory[selectedCategory] ?? [] : []),
    [selectedCategory, diseasesByCategory],
  );

  // Organization assignment: an immediate action, not part of the autosaved form.
  const [orgChoices, setOrgChoices] = useState<OrgChoice[]>([]);
  const [orgSlug, setOrgSlug] = useState('');
  const [orgError, setOrgError] = useState<string | null>(null);
  const showOrg = !patientMode && personId != null;
  useEffect(() => {
    if (!showOrg) return;
    let cancelled = false;
    api.get(`/v1/patient-records/${personId}/organization/`).then(({ data }) => {
      if (cancelled) return;
      setOrgChoices(data.options ?? []);
      setOrgSlug(data.organization?.slug ?? '');
    }).catch(() => { /* not offered to a reader who may not assign */ });
    return () => { cancelled = true; };
  }, [showOrg, personId]);
  const changeOrg = async (slug: string) => {
    if (!slug || slug === orgSlug) return;
    setOrgError(null);
    try {
      const { data } = await api.patch(`/v1/patient-records/${personId}/organization/`, { organization: slug });
      setOrgSlug(data.organization?.slug ?? slug);
    } catch {
      setOrgError('Could not assign the organization.');
    }
  };

  const age = formData?.date_of_birth
    ? calculateAge(formData.date_of_birth as string)
    : null;

  // The API keeps both coordinates or neither; the OR covers the moment a
  // correction has cleared one side, which must not close the pair mid-edit
  // (#2616).
  const hasCoordinate = (value: unknown) => value !== null && value !== undefined && value !== '';
  const hasCoordinates = hasCoordinate(formData?.latitude) || hasCoordinate(formData?.longitude);
  // Opened once, never closed on a keystroke: clearing the only recorded side
  // empties both inputs, and unmounting the pair there would take the focus
  // and autosave the deletion before the replacement is typed (#2616 review).
  const [coordinateEditorOpen, setCoordinateEditorOpen] = useState(hasCoordinates);
  useEffect(() => {
    if (hasCoordinates) setCoordinateEditorOpen(true);
  }, [hasCoordinates]);
  // A first point stays reachable from the empty state, but only through an
  // explicit action: the row must not look like two broken boxes, and must not
  // offer a write the caller cannot make (#2616 review).
  // The write is the pair: offering the action with one side refused would open
  // a form that can never be completed (#2616 review).
  const canAddCoordinates = !locked
    && editableWithoutFormStore(descriptors.latitude)
    && editableWithoutFormStore(descriptors.longitude);
  // The action replaces the row that holds the button, so the revealed control
  // must take the focus; otherwise a keyboard reader lands on <body> (#2616
  // review).
  const latitudeWrap = useRef<HTMLDivElement>(null);
  const [focusCoordinate, setFocusCoordinate] = useState(false);
  useEffect(() => {
    if (!focusCoordinate || !coordinateEditorOpen) return;
    latitudeWrap.current?.querySelector('input')?.focus();
    setFocusCoordinate(false);
  }, [focusCoordinate, coordinateEditorOpen]);

  /**
   * A measurement is an event, so it needs a date; a Person attribute is not, so
   * it does not. Offering a result date beside a gender picker would suggest the
   * record keeps a history of it, which it does not.
   */
  const field = (
    label: string,
    name: string,
    type: 'text' | 'number' | 'date' | 'boolean' | 'select' | 'email',
    extra: { options?: string[]; vocabSource?: ReturnType<typeof useVocabulary>['source'] } = {},
  ) => {
    const descriptor = descriptors[name];
    // Only the server's `dated` contract accepts a result date; a measurement
    // projection alone is not enough (#2439).
    const dated = descriptor?.dated === true;
    const changeWithDate = (field: string, value: unknown) => (
      dated && dates[field] ? onChange(field, value, dates[field]) : onChange(field, value)
    );
    const changeDate = (field: string, next: string) => {
      setDates((current) => ({ ...current, [field]: next }));
      const value = formData?.[field];
      if (value !== undefined && value !== null && value !== '') {
        onChange(field, value, next);
      }
    };
    const prec = name === 'date_of_birth'
      ? ((formData?.date_of_birth_precision as string) ?? 'day')
      : undefined;
    return (
      <ClinicalField
        label={label}
        name={name}
        type={type}
        value={formData?.[name]}
        descriptor={descriptor}
        options={extra.options}
        vocabSource={extra.vocabSource}
        onChange={changeWithDate}
        personId={personId}
        onServerValues={onServerValues}
        precision={prec as 'day' | 'month' | 'year' | undefined}
        date={dated ? dateFor(name) : undefined}
        onDateChange={dated ? (next) => changeDate(name, next) : undefined}
      />
    );
  };

  return (
    <div>
      {!loading && (
        <p className="mb-4 text-xs text-muted-foreground">
          Edits are saved to the patient record first. Where a mapping exists,
          vitals and performance scores are also projected to dated OMOP
          measurements. Computed fields explain why they are read-only.
        </p>
      )}

      <Section title="Patient Details" description="Basic patient information and demographics.">
        <div className="grid grid-cols-1 gap-x-8 gap-y-5 sm:grid-cols-2">
          <div className="space-y-1.5">
            <label className="text-sm font-medium text-portal-text-primary">Patient Name</label>
            <Input value={editedName} disabled={locked} onChange={(e) => onNameChange(e.target.value)} />
          </div>

          {showOrg && (
            <div className="space-y-1.5">
              <label htmlFor="patient-organization" className="text-sm font-medium text-portal-text-primary">Organization</label>
              <select
                id="patient-organization"
                value={orgSlug}
                disabled={orgChoices.length === 0}
                onChange={(e) => changeOrg(e.target.value)}
                className="flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
              >
                {!orgSlug && <option value="">No organization</option>}
                {orgChoices.map((o) => <option key={o.slug} value={o.slug}>{o.name}</option>)}
              </select>
              {orgError && <p role="alert" className="text-xs text-destructive">{orgError}</p>}
            </div>
          )}

          {field('Date of Birth', 'date_of_birth', 'date')}

          <div className="space-y-1.5">
            <label className="text-sm font-medium text-portal-text-primary">Date Precision</label>
            <SelectControl
              value={(formData?.date_of_birth_precision as string) ?? 'day'}
              disabled={locked}
              options={[
                { value: 'day', label: 'Full date' },
                { value: 'month', label: 'Month & year' },
                { value: 'year', label: 'Year only' },
              ]}
              onChange={(v) => {
                const newPrec = v ?? 'day';
                onChange('date_of_birth_precision', newPrec);
                const current = formData?.date_of_birth as string | undefined;
                const year = current?.substring(0, 4);
                if (year && /^\d{4}$/.test(year)) {
                  if (newPrec === 'year') {
                    onChange('date_of_birth', `${year}-01-01`);
                  } else if (newPrec === 'month') {
                    const month = current?.substring(5, 7) || '01';
                    onChange('date_of_birth', `${year}-${month}-01`);
                  }
                  // 'day': keep the existing full date as-is
                } else {
                  onChange('date_of_birth', null);
                }
              }}
            />
          </div>


          <div className="space-y-1.5">
            <label className="text-sm font-medium text-portal-text-primary">Age</label>
            <Input value={age ?? ''} disabled readOnly />
            <p className="text-xs text-muted-foreground">
              Calculated from the date of birth.
            </p>
          </div>

          {field('Gender', 'gender', 'select')}

          {field('Email', 'email', 'email')}
          {field('Phone Number', 'phone_number', 'text')}

          <div className="space-y-1.5 sm:col-start-1">
            <label className="text-sm font-medium text-portal-text-primary">Disease Category</label>
            <SelectControl
              value={selectedCategory ?? ''}
              disabled={locked}
              options={categories.map((c) => ({ value: c.value, label: c.label }))}
              onChange={(v: unknown) => {
                const cat = (v as string) || null;
                setSelectedCategory(cat);
                if (cat && currentDisease) {
                  const newDiseases = diseasesByCategory[cat] ?? [];
                  if (!newDiseases.some((d: string) => d.toLowerCase() === currentDisease.toLowerCase())) {
                    if (canMapDiseases && !derivedCategory) {
                      // A disease with no category yet: picking one maps it (#3034).
                      saveDiseaseMapping(currentDisease, cat).catch(() => onChange('disease', null));
                    } else {
                      onChange('disease', null);
                    }
                  }
                }
                if (!cat) {
                  onChange('disease', null);
                }
              }}
            />
          </div>

          <div className="space-y-1.5">
            <label className="text-sm font-medium text-portal-text-primary">Disease</label>
            <SelectControl
              value={(formData?.disease as string) ?? ''}
              options={categoryDiseaseOptions.map((d) => ({ value: d, label: d }))}
              disabled={locked || !selectedCategory}
              placeholder={selectedCategory ? 'Select…' : 'Select a category first'}
              allowClear
              onChange={(v: unknown) => onChange('disease', (v as string) || null)}
            />
          </div>

          <div className="sm:col-span-2">
            <TreatingInstitutionField key={personId} value={String(formData?.facility_name || '')}
              descriptor={descriptors.facility_name} onChange={onChange} />
          </div>
        </div>
      </Section>

      <Section title="Location" description="Patient address and region.">
        <div className="grid grid-cols-1 gap-x-8 gap-y-5 sm:grid-cols-2">
          {field('Country', 'country', 'select', { options: COUNTRY_OPTIONS })}

          <div className="space-y-1.5">
            <label className="text-sm font-medium text-portal-text-primary">Postal Code / Zip Code</label>
            <Input
              value={(formData?.postal_code as string) || ''}
              disabled={locked}
              onChange={(e) => onZipcodeChange(e.target.value)}
              placeholder="Enter 5-digit US zip code to auto-fill city and state"
            />
          </div>

          {field('City', 'city', 'text')}

          {formData?.country === 'United States'
            ? field('State', 'region', 'select', { options: US_STATES })
            : field('Region/State', 'region', 'text')}

          {/* A point that exists is worth being able to correct by hand (the
              matcher measures distance to sites from it). A record without one
              says so instead of offering two empty boxes a reader takes for a
              broken control; the postal-code lookup fills city and region, not
              the point, and a first point is added through an explicit action.
              A host mounted through the federation adapter gets neither (the
              `showCoordinates={false}` mount), so withheld and unrecorded never
              read the same (#2616). */}
          {showCoordinates && (formData?.demographics_redacted ? (
            // The serializer nulls the point for a non-owner when the patient
            // suppresses demographics. It cannot say whether a point exists, so
            // the row must not claim either way.
            <div className="space-y-1.5 sm:col-span-2">
              <div className="text-sm font-medium text-portal-text-primary">Coordinates</div>
              <p className="text-sm text-muted-foreground">Withheld or not recorded.</p>
            </div>
          ) : coordinateEditorOpen ? (
            <div ref={latitudeWrap} className="contents">
              {field('Latitude', 'latitude', 'number')}
              {field('Longitude', 'longitude', 'number')}
              {!hasCoordinates && (
                <div className="sm:col-span-2">
                  <button type="button"
                    className="text-sm text-muted-foreground underline"
                    onClick={() => setCoordinateEditorOpen(false)}>
                    Cancel
                  </button>
                </div>
              )}
            </div>
          ) : (
            <div className="space-y-1.5 sm:col-span-2">
              <div className="text-sm font-medium text-portal-text-primary">Coordinates</div>
              <p className="text-sm text-muted-foreground">
                Not recorded.
                {canAddCoordinates && (
                  <>
                    {' '}
                    <button type="button" className="font-medium underline"
                      onClick={() => { setCoordinateEditorOpen(true); setFocusCoordinate(true); }}>
                      Add coordinates
                    </button>
                  </>
                )}
              </p>
            </div>
          ))}
        </div>
      </Section>

      {!patientMode && (
        <Section title="Clinician Validation" description="Whether a clinician has checked this record.">
          <div className="grid grid-cols-1 gap-x-8 gap-y-5 sm:grid-cols-2">
            {field('Validated', 'validated', 'boolean')}
            {field('Validated By', 'validated_by', 'text')}
            {field('Validation Date', 'validation_date', 'date')}
          </div>
        </Section>
      )}

      <Section title="Race &amp; Ethnicity" description="Self-reported race and ethnicity. You may decline to answer.">
        <div className="grid grid-cols-1 gap-x-8 gap-y-5 sm:grid-cols-2">
          {field('Race', 'race', 'select')}
          {typeof formData?.race === 'string'
            && formData.race.trim().toLowerCase() === 'other race'
            && field('Please specify', 'race_other_detail', 'text')}
          {field('Ethnicity', 'ethnicity', 'select', { vocabSource: ethnicitySource })}
        </div>
      </Section>

      <Section title="Clinical Summary" description="Eligibility-related information. Disease attributes are edited on the Disease tab.">
        <div className="grid grid-cols-1 gap-x-8 gap-y-5 sm:grid-cols-2">
          {field('ECOG Performance Status', 'ecog_performance_status', 'select', { options: ECOG_OPTIONS, vocabSource: ecogSource })}
          {field('ECOG Assessment Date', 'ecog_assessment_date', 'date')}
          {field('Karnofsky Performance Score', 'karnofsky_performance_score', 'select', { options: KARNOFSKY_OPTIONS, vocabSource: karnofskySource })}
          {field('Disease Management', 'disease_management', 'select', { options: DISEASE_MANAGEMENT_OPTIONS })}
          {field('Disease Status Today', 'disease_status', 'select', { options: DISEASE_STATUS_OPTIONS })}
          {field('Main Care Setting', 'care_setting', 'select', { options: CARE_SETTING_OPTIONS })}
        </div>
      </Section>

      {/*
        No "Organ Function" section: hepatic and haematological adequacy are
        assessed by the trial investigator (cancerbot#6155), so the tab does
        not ask for them. The stored answers and their write path are unchanged.
      */}

      <Section title="Medical History" description="Pre-existing conditions and clinical status.">
        <div className="grid grid-cols-1 gap-x-8 gap-y-5 sm:grid-cols-2">
          <div className="sm:col-span-2">
            {personId && onServerValues ? <PreexistingConditionsAnswer
              key={personId}
              personId={personId}
              flag={formData.no_pre_existing_conditions}
              categories={formData.preexisting_conditions}
              // The explicit answer has its own snapshot/write endpoint; the
              // generic field descriptor deliberately does not advertise it
              // (a PATCH to these columns is not how they are authored). The
              // host's write gate and that endpoint's own 409 are the authority.
              readOnly={conditionsReadOnly || loading}
              onSaved={onServerValues}
            /> : <p className="text-sm">Pre-existing conditions require the explicit answer editor.</p>}
          </div>
          {field('Peripheral Neuropathy Grade', 'peripheral_neuropathy_grade', 'number')}
          {field('No Other Active Malignancies', 'no_other_active_malignancies', 'boolean')}
          {field('No Active Infection', 'no_active_infection_status', 'boolean')}
        </div>
      </Section>

      <Section title="Infection Status" description="Viral infection history.">
        <div className="grid grid-cols-1 gap-x-8 gap-y-5 sm:grid-cols-2">
          {field('HIV status', 'hiv_status', 'boolean')}
          {field('Hepatitis B status', 'hepatitis_b_status', 'boolean')}
          {field('Hepatitis C status', 'hepatitis_c_status', 'boolean')}
        </div>
      </Section>

      <Section title="Physical Measurements" description="Body measurements and vital signs.">
        <div className="grid grid-cols-1 gap-x-8 gap-y-5 sm:grid-cols-2">
          {field('Weight (kg)', 'weight', 'number')}
          {field('Height (cm)', 'height', 'number')}
          {field('BMI', 'bmi', 'number')}
          {field('Systolic Blood Pressure (mmHg)', 'systolic_blood_pressure', 'number')}
          {field('Diastolic Blood Pressure (mmHg)', 'diastolic_blood_pressure', 'number')}
          {field('Heart Rate (bpm)', 'heartrate', 'number')}
        </div>
      </Section>

      <Section title="End of Life">
        <div className="grid grid-cols-1 gap-x-8 gap-y-5 sm:grid-cols-2">
          {field('Death Date', 'death_date', 'date')}
        </div>
      </Section>
    </div>
  );
}

function calculateAge(dateOfBirth: string): number | null {
  if (!dateOfBirth) return null;
  const today = new Date();
  const birthDate = new Date(dateOfBirth);
  let age = today.getFullYear() - birthDate.getFullYear();
  const m = today.getMonth() - birthDate.getMonth();
  if (m < 0 || (m === 0 && today.getDate() < birthDate.getDate())) age--;
  return age;
}
