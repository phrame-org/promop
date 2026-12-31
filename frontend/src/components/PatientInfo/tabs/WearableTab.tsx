import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { Settings } from 'lucide-react';
import { useWritableFields } from '@/hooks/useWritableFields';
import { MetricField } from './WearableMetricTools';
import { WearableMetricProvider } from './wearableMetricContext';
import type { OmopFocus } from '@/components/Patient/omopRows';
import ProvisionalBadge from '../ProvisionalBadge';
import Section from '../Section';
import KeyMetricsStrip, { KeyMetricsProvider } from './KeyMetricsStrip';
import WearableSubTabs from './WearableSubTabs';
import { SUB_TAB_KEYS, subTabId, subTabPanelId, type SubTabKey } from './subTabKeys';
import WearableWorkouts from './WearableWorkouts';
import SectionSummary, { SectionSummaryProvider } from './SectionSummary';
import AiConsentCard from './AiConsentCard';
import SortableMetricGrid from './SortableMetricGrid';
import GarminAccountLink from './GarminAccountLink';
import GarminConnectSync from './GarminConnectSync';
import OpenWearablesLink from './OpenWearablesLink';
import OuraAccountLink from './OuraAccountLink';
import OuraUpload from './OuraUpload';
import WhoopAccountLink from './WhoopAccountLink';
import UploadsList, { type UploadRecord } from './UploadsList';
import { pendingClause } from './wearableResult';
import { clinicalClient, clinicalUrl } from '@/api/clinicalTransport';

interface Props {
  formData: Record<string, unknown>;
  // onChange is accepted for API consistency with other tabs but not invoked —
  // all wearable fields are read-only (derived from OMOP, not user-editable).
  onChange?: (field: string, value: unknown) => void;
  onRefresh?: () => void;
  /** A viewer who may not upload: the drop zone ignores drops (#2398). */
  readOnly?: boolean;
  /**
   * True when the signed-in person is the patient of this record. A Garmin
   * Connect sync is filed under whoever is signed in, so the panel is offered
   * nowhere else: not to a clinician on a patient's page, not in a read-only
   * embed.
   */
  canSyncOwnDevice?: boolean;
  /**
   * Opens the OMOP tab at a concept group. Passed only where that tab is
   * offered (staff and org admins outside patient mode); without it a 30-day
   * value has its chart and no link to rows (#2887).
   */
  onOpenOmopRows?: (focus: OmopFocus) => void;
  /**
   * True for a reader who may open the mapping pages (staff, org admins and
   * professional grants, outside patient mode): each 30-day value then links to
   * the Code Mapping page's rows for the metric's source codes.
   */
  canOpenMappings?: boolean;
  /**
   * True when the page is the signed-in person's own record. A file upload,
   * the upload history and its deletes all act on the caller's own record,
   * wherever they are used from, so they are offered nowhere else (#2819):
   * on somebody else's page an upload would land on the viewer's record
   * while the page reported it on the patient's.
   */
  ownRecord?: boolean;
}

const METRIC_LABELS: Record<string, string> = {
  steps: 'Steps',
  active_minutes: 'Exercise (Intensity) Minutes',
  resting_hr: 'Resting Heart Rate',
  hrv_sdnn: 'HRV SDNN',
  hrv_rmssd: 'HRV RMSSD',
  spo2: 'SpO\u2082',
  respiratory_rate: 'Respiratory Rate',
  sleep_duration: 'Sleep Duration',
  vo2_max: 'VO\u2082 Max',
  distance: 'Distance',
  walking_speed: 'Walking Speed',
  walking_step_length: 'Step Length',
  walking_double_support_pct: 'Double Support %',
  walking_hr_avg: 'Walking HR',
  flights_climbed: 'Flights Climbed',
  active_energy: 'Active Energy',
  basal_energy: 'Basal Energy',
  body_mass: 'Body Mass',
  sleep_deep_duration: 'Deep Sleep',
  sleep_light_duration: 'Light Sleep',
  sleep_rem_duration: 'REM Sleep',
  sleep_awake: 'Time Awake',
  hr_24h_mean: 'Daily Mean Heart Rate',
  hr_24h_max: 'Daily Max Heart Rate',
  hr_24h_min: 'Daily Min Heart Rate',
  sedentary_time: 'Sedentary Time',
  body_bmi: 'BMI',
  body_fat_pct: 'Body Fat',
  bp_systolic: 'Systolic Blood Pressure',
  bp_diastolic: 'Diastolic Blood Pressure',
  sleep_time_in_bed: 'Time in Bed',
  body_water_pct: 'Body Water',
  body_muscle_mass: 'Muscle Mass',
  body_bone_mass: 'Bone Mass',
  height: 'Height',
  workout_minutes: 'Workout Minutes',
};

/** What the upload history calls the device an upload came from. */
const DEVICE_LABELS: Record<string, string> = {
  garmin: 'Garmin',
  apple: 'Apple',
  watch: 'Apple Watch',
  android: 'Android',
  oura: 'Oura',
  whoop: 'WHOOP',
};

/** A device type the list does not name is shown as the server sent it. */
function deviceLabel(deviceType: string): string {
  return Object.prototype.hasOwnProperty.call(DEVICE_LABELS, deviceType) ? DEVICE_LABELS[deviceType] : deviceType;
}

function formatSyncDate(raw: unknown): string {
  if (!raw) return '';
  try {
    return new Date(raw as string).toLocaleString();
  } catch {
    return String(raw);
  }
}

function formatMetricValue(metric: string, value: number): string {
  if (metric === 'steps') return value.toLocaleString();
  if (metric === 'active_minutes') return `${value.toFixed(0)} min`;
  if (metric === 'resting_hr') return `${value.toFixed(0)} bpm`;
  if (metric === 'hrv_sdnn') return `${value.toFixed(1)} ms`;
  if (metric === 'hrv_rmssd') return `${value.toFixed(1)} ms`;
  if (metric === 'spo2') return `${value.toFixed(1)}%`;
  if (metric === 'respiratory_rate') return `${value.toFixed(1)} breaths/min`;
  if (metric === 'sleep_duration') return `${value.toFixed(1)} hrs`;
  if (metric === 'vo2_max') return `${value.toFixed(1)} mL/kg/min`;
  if (metric === 'distance') return `${value.toFixed(2)} km`;
  if (metric === 'walking_speed') return `${value.toFixed(2)} km/hr`;
  if (metric === 'walking_step_length') return `${value.toFixed(1)} cm`;
  if (metric === 'walking_double_support_pct') return `${value.toFixed(1)}%`;
  if (metric === 'walking_hr_avg') return `${value.toFixed(0)} bpm`;
  if (metric === 'flights_climbed') return `${value.toFixed(0)}`;
  if (metric === 'active_energy') return `${value.toFixed(0)} kcal`;
  if (metric === 'basal_energy') return `${value.toFixed(0)} kcal`;
  if (metric === 'body_mass') return `${value.toFixed(1)} kg`;
  if (metric === 'sleep_deep_duration') return `${value.toFixed(1)} hrs`;
  if (metric === 'sleep_light_duration') return `${value.toFixed(1)} hrs`;
  if (metric === 'sleep_rem_duration') return `${value.toFixed(1)} hrs`;
  if (metric === 'sleep_awake') return `${value.toFixed(1)} hrs`;
  if (metric === 'sedentary_time') return `${value.toFixed(1)} hrs`;
  if (metric === 'hr_24h_mean') return `${value.toFixed(1)} bpm`;
  if (metric === 'hr_24h_max') return `${value.toFixed(1)} bpm`;
  if (metric === 'hr_24h_min') return `${value.toFixed(1)} bpm`;
  if (metric === 'body_bmi') return `${value.toFixed(1)} kg/m\u00b2`;
  if (metric === 'body_fat_pct') return `${value.toFixed(1)}%`;
  if (metric === 'bp_systolic') return `${value.toFixed(1)} mmHg`;
  if (metric === 'bp_diastolic') return `${value.toFixed(1)} mmHg`;
  return String(value);
}

/** How long after a sync the record is read again: its derivation is queued, not done in the sync. */
const DERIVATION_WAIT_MS = 8000;

/** A pending removal of ?wtab after the Wearables page closed; see the effect in WearableTab. */
let pendingStrip: ReturnType<typeof setTimeout> | undefined;

export default function WearableTab({ formData, onRefresh, readOnly = false, canSyncOwnDevice = false, ownRecord = false, onOpenOmopRows, canOpenMappings = false }: Props) {
  // Ask about *this* patient: whether a field may be edited depends on who is
  // asking and whose record it is, not only on whether the field is mapped.
  const personId = (formData?.person_id ?? formData?.person) as number | undefined;
  const { descriptors } = useWritableFields(personId);
  const noData = !formData?.wearable_last_sync_at;
  const garminHeadingId = useId();
  const setupId = useId();
  // Changes when the record's readings do, so the charts drawn in place read again.
  const lastSync = formData?.wearable_last_sync_at as string | undefined;
  // Readings changed here (a sync, an upload or a delete): the charts read their rows again at
  // once (the record's last-sync day does not move for a second change of one day), and the
  // record is read now and once more when its derivation, which runs behind the change on a
  // worker, has had time to finish.
  const [syncs, setSyncs] = useState(0);
  const lateRefresh = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(lateRefresh.current), []);
  const readingsChanged = useCallback(() => {
    setSyncs((n) => n + 1);
    onRefresh?.();
    clearTimeout(lateRefresh.current);
    lateRefresh.current = setTimeout(() => onRefresh?.(), DERIVATION_WAIT_MS);
  }, [onRefresh]);
  // The record's wearable values: a later read that brings different ones redraws the charts too.
  const valuesKey = Object.keys(formData ?? {})
    .filter((name) => name.startsWith('wearable_') || name.endsWith('_30d'))
    .sort()
    .map((name) => `${name}=${String((formData as Record<string, unknown>)[name])}`)
    .join('|');
  const chartKey = `${lastSync ?? ''}|${syncs}|${valuesKey}`;
  // The patient's answer about AI-written notes, once they change it here: the notes and tips
  // are read again, or taken down. The server holds the permission and enforces it.
  const [aiChoice, setAiChoice] = useState<{ changes: number; granted?: boolean }>({ changes: 0 });
  const onAiChoice = useCallback(
    (granted: boolean) => setAiChoice((held) => ({ changes: held.changes + 1, granted })), [],
  );
  const aiOff = ownRecord && aiChoice.granted === false;
  const aiKey = String(aiChoice.changes);
  // The device setup panels (phone app, Garmin, Oura, WHOOP) stay out of sight
  // until the gear is pressed, so the page opens on the patient's data. They
  // open by themselves when the browser comes back from a Garmin, Oura or WHOOP
  // consent page, whose outcome they report and, for Oura and WHOOP, act on.
  const [showSetup, setShowSetup] = useState(
    () => ['garmin', 'oura', 'whoop'].some(name => new URLSearchParams(window.location.search).has(name)),
  );
  const [uploading, setUploading] = useState(false);
  // A Garmin Connect sync in flight: uploads and deletes wait for it, as it
  // waits for them.
  // A count, not a flag: the Garmin sync and the Oura and WHOOP accounts' syncs can run
  // together, and the first to finish must not unlock what the other holds.
  const [syncCount, setSyncCount] = useState(0);
  const syncing = syncCount > 0;
  const setSyncing = useCallback((busy: boolean) => {
    setSyncCount(count => Math.max(0, count + (busy ? 1 : -1)));
  }, []);
  const [uploadResult, setUploadResult] = useState<string | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  // Which section's upload the result and error above belong to, so each is
  // shown beside the button that was used.
  const [messageAt, setMessageAt] = useState<'top' | 'oura'>('top');

  // Upload history
  const [uploads, setUploads] = useState<UploadRecord[]>([]);
  // The history is the caller's own, so it is read only on their own record.
  const [uploadsLoading, setUploadsLoading] = useState(ownRecord);
  const [expandedUpload, setExpandedUpload] = useState<number | null>(null);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  // Whether the phone-app panel is on the page: it offers nothing, and draws
  // nothing, where connecting a phone is not set up. Null until it has asked.
  const [phonePanelShown, setPhonePanelShown] = useState<boolean | null>(null);

  const fetchUploads = useCallback(async () => {
    try {
      const res = await clinicalClient().get(clinicalUrl('/v1/patient-records/wearable-uploads/'));
      setUploads(res.data);
    } catch {
      // silently fail — upload history is non-critical
    } finally {
      setUploadsLoading(false);
    }
  }, []);

  // Load history on mount. The fetch is scoped to the effect and ignores a
  // late response after unmount — calling fetchUploads() from the effect body
  // reads to the linter as a synchronous setState, and left a real window
  // where a slow request could resolve against a gone component.
  useEffect(() => {
    if (!ownRecord) return undefined;
    let cancelled = false;
    (async () => {
      try {
        const res = await clinicalClient().get(clinicalUrl('/v1/patient-records/wearable-uploads/'));
        if (!cancelled) setUploads(res.data);
      } catch {
        // silently fail — upload history is non-critical
      } finally {
        if (!cancelled) setUploadsLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [ownRecord]);

  const handleDelete = useCallback(async (uploadId: number) => {
    if (!confirm('Delete this upload and its associated measurements?')) return;
    setDeletingId(uploadId);
    try {
      await clinicalClient().delete(clinicalUrl(`/v1/patient-records/wearable-uploads/${uploadId}/`));
      setUploads(prev => prev.filter(u => u.id !== uploadId));
      if (expandedUpload === uploadId) setExpandedUpload(null);
      readingsChanged();
    } catch {
      // A refusal is told in the section the upload is listed in.
      setMessageAt(uploads.find(u => u.id === uploadId)?.device_type === 'oura' ? 'oura' : 'top');
      setUploadResult(null);
      setUploadError('Failed to delete upload. Please try again.');
    } finally {
      setDeletingId(null);
    }
  }, [expandedUpload, readingsChanged, uploads]);

  /** Upload a list of files with a given device type. Shared by file-picker and drag-and-drop. */
  const uploadFiles = useCallback(async (files: File[], deviceType: string, at: 'top' | 'oura' = 'top') => {
    setUploading(true);
    setMessageAt(at);
    setUploadResult(null);
    setUploadError(null);

    let totalCreated = 0;
    let totalDuplicates = 0;
    let totalProvisional = 0;
    let totalUnresolved = 0;
    let totalSettled = 0;
    let storedFiles = 0;

    try {
      for (const file of files) {
        const payload = new FormData();
        payload.append('file', file);
        payload.append('device_type', deviceType);
        // The record this page shows: the server refuses one that is not the
        // caller's own, so an upload is never filed under somebody else's page.
        if (personId != null) payload.append('person_id', String(personId));

        const res = await clinicalClient().post(clinicalUrl('/v1/patient-records/upload-wearable/'), payload, {
          headers: { 'Content-Type': 'multipart/form-data' },
        });

        totalCreated += res.data.samples_created || 0;
        totalDuplicates += res.data.duplicates_skipped || 0;
        totalProvisional += res.data.provisional_samples || 0;
        totalUnresolved += res.data.unresolved_samples || 0;
        totalSettled += res.data.settled_rows || 0;
        storedFiles += 1;
      }

      const pending = pendingClause({
        provisional_samples: totalProvisional, unresolved_samples: totalUnresolved,
      });
      setUploadResult(
        `Uploaded ${totalCreated} sample${totalCreated !== 1 ? 's' : ''}` +
        (totalDuplicates > 0 ? ` (${totalDuplicates} duplicate${totalDuplicates !== 1 ? 's' : ''} skipped)` : '') +
        (pending ? `. ${pending}` : '')
      );

      // Refresh upload history and patient record. The record is re-read when
      // rows were stored, and also when the upload settled earlier readings
      // whose mapping has been approved or proposed since (#2835).
      fetchUploads();
      if (totalCreated > 0 || totalSettled > 0) readingsChanged();
    } catch (err: unknown) {
      const msg = (err as { response?: { data?: { error?: string } } })?.response?.data?.error
        || 'Upload failed. Please try again.';
      setUploadError(storedFiles > 0
        ? `${msg} ${storedFiles} of ${files.length} files were stored before it failed.` : msg);
      if (storedFiles > 0) {
        fetchUploads();
        readingsChanged();
      }
    } finally {
      setUploading(false);
    }
  }, [readingsChanged, fetchUploads, personId]);

  // Each upload sits in the section of its device (#2861): Garmin's in the
  // Garmin section, Apple Health's and Android's in the phone-app section, and
  // with them an Apple Watch's (#3390): the watch arrives through the phone's sync.
  // One that has no such section on this page is not lost: it goes to a
  // collapsed block of its own.
  const PHONE_DEVICES = ['apple', 'watch', 'android'];
  const garminUploads = canSyncOwnDevice ? uploads.filter(u => u.device_type === 'garmin') : [];
  const phoneUploads = canSyncOwnDevice && phonePanelShown
    ? uploads.filter(u => PHONE_DEVICES.includes(u.device_type))
    : [];
  // Oura's sit in the Oura section, which is offered wherever an upload is.
  const ouraUploads = ownRecord ? uploads.filter(u => u.device_type === 'oura') : [];
  // WHOOP's sync history sits in the WHOOP section, offered where its account is.
  const whoopUploads = canSyncOwnDevice ? uploads.filter(u => u.device_type === 'whoop') : [];
  const placed = new Set(
    [...garminUploads, ...phoneUploads, ...ouraUploads, ...whoopUploads].map(u => u.id));
  // The phone uploads wait while the panel has not said whether it is there,
  // rather than show here for a moment and then move.
  const waiting = canSyncOwnDevice && phonePanelShown === null;
  const leftoverUploads = uploads.filter(
    u => !placed.has(u.id) && !(waiting && PHONE_DEVICES.includes(u.device_type)));
  const uploadsProps = {
    deviceLabel,
    metricLabel: (metric: string) => METRIC_LABELS[metric] || metric,
    formatValue: formatMetricValue,
    expandedUpload,
    onToggleUpload: (id: number) => setExpandedUpload(expandedUpload === id ? null : id),
    onDelete: handleDelete,
    deletingId,
    // A read-only mount keeps the list expandable but not deletable (#2418).
    busy: syncing || readOnly,
  };

  // Last sync and coverage: part of the settings view on the person's own record,
  // unless that view cannot be opened (a read-only mount).
  const coverageOnPage = !ownRecord || readOnly;
  const dataCoverage = (
    <Section title="Data Coverage">
        <div className="grid grid-cols-1 gap-x-8 gap-y-5 sm:grid-cols-2">
          <div className="space-y-1.5">
            <div className="flex items-center gap-1.5">
              <label className="text-sm font-medium text-portal-text-primary">Last Sync</label>
              {/* Both are read from the same readings as the values below, so
                  they are provisional when all of those are (#2835). */}
              <ProvisionalBadge name="wearable_last_sync_at" fromDevice />
            </div>
            <p className="text-sm text-gray-700 py-1.5">
              {formatSyncDate(formData?.wearable_last_sync_at) || '\u2014'}
            </p>
          </div>
          <div className="space-y-1.5">
            <div className="flex items-center gap-1.5">
              <label className="text-sm font-medium text-portal-text-primary">
                Coverage Ratio (30 days)
              </label>
              <ProvisionalBadge name="wearable_coverage_ratio_30d" fromDevice />
            </div>
            <p className="text-sm text-gray-700 py-1.5">
              {formData?.wearable_coverage_ratio_30d != null
                ? `${(Number(formData.wearable_coverage_ratio_30d) * 100).toFixed(0)}%`
                : '\u2014'}
            </p>
          </div>
        </div>
    </Section>
  );

  const hasGait = [
    formData?.walking_speed_avg_30d, formData?.walking_step_length_avg_30d,
    formData?.walking_double_support_pct_avg_30d, formData?.walking_hr_avg_30d,
  ].some((value) => value != null && value !== '');

  // A sync that stored something: the history is read again and the readings reread.
  const afterSync = (changed: boolean) => {
    fetchUploads();
    if (changed) readingsChanged();
  };

  // One section at a time keeps the page short. The choice rides in the address
  // (?wtab=), so a reload or a shared link opens the same section.
  const readTab = (): SubTabKey => {
    const asked = new URLSearchParams(window.location.search).get('wtab');
    return (SUB_TAB_KEYS as readonly string[]).includes(asked ?? '') ? (asked as SubTabKey) : 'activity';
  };
  const [tab, setTab] = useState<SubTabKey>(readTab);
  const selectTab = (key: SubTabKey) => {
    // The tab already shown: nothing to choose, and no history entry for it.
    if (key === shown) return;
    setTab(key);
    const url = new URL(window.location.href);
    url.searchParams.set('wtab', key);
    // One history entry per choice, so the browser's back and forward move between sections.
    window.history.pushState(window.history.state, '', url);
  };
  // Leaving the Wearables page takes ?wtab with it: the choice belongs to this page, not to the
  // next page or patient. The removal is deferred and cancelled by any Wearables page mounting
  // right after (module-level, so another instance cancels it too), which keeps React.StrictMode's
  // simulated unmount in development, or a switch of patient, from stripping a link's ?wtab.
  useEffect(() => {
    clearTimeout(pendingStrip);
    const onPop = () => setTab(readTab());
    window.addEventListener('popstate', onPop);
    return () => {
      window.removeEventListener('popstate', onPop);
      pendingStrip = setTimeout(() => {
        const url = new URL(window.location.href);
        if (url.searchParams.has('wtab')) {
          url.searchParams.delete('wtab');
          window.history.replaceState(window.history.state, '', url);
        }
      }, 0);
    };
  }, []);
  const subTabs = SUB_TAB_KEYS.filter((key) => key !== 'gait' || hasGait);
  // Gait is only shown with gait data. Derived, not reset in an effect: the patient's data
  // can arrive after the first render, and a shared ?wtab=gait link must still land on it.
  const shown: SubTabKey = tab === 'gait' && !hasGait ? 'activity' : tab;

  return (
    <WearableMetricProvider value={{ personId, onOpenOmopRows, canOpenMappings, inlineCharts: true, refreshKey: chartKey }}>
    <SectionSummaryProvider personId={personId} refreshKey={lastSync} consentKey={aiKey} off={aiOff}>
    <KeyMetricsProvider>
    <div className="relative">
      {/* A refusal to delete an upload is told here; the Oura section tells its own. */}
      {ownRecord && messageAt === 'top' && uploadError && (
        <p className="mb-4 text-sm text-red-600">{uploadError}</p>
      )}

      {ownRecord && (
        <div className="mb-3 flex justify-end">
          <button
            type="button"
            aria-label="Wearable settings"
            title="Wearable settings"
            disabled={readOnly}
            aria-expanded={showSetup}
            aria-controls={setupId}
            onClick={() => setShowSetup(open => !open)}
            className={`rounded-md p-1.5 hover:bg-gray-100 ${showSetup ? 'bg-gray-100 text-portal-brand' : 'text-gray-500'}`}
          >
            <Settings className="h-5 w-5" aria-hidden="true" />
          </button>
        </div>
      )}

      {/* Somebody else's record: nothing here can add to it. */}
      {!ownRecord && (
        <p className="mb-4 text-sm text-gray-500">
          Wearable data is added by the patient, from their own record.
        </p>
      )}

      {/* Hidden, not unmounted: a sync in flight and the return from a consent
          page keep working with the panels closed. */}
      {ownRecord && (
        <div id={setupId} hidden={!showSetup}>
          {!coverageOnPage && dataCoverage}
      {/* A phone app built on Open Wearables, connected with a one-time code:
          it then sends what it reads from Apple Health or Health Connect. */}
      {canSyncOwnDevice && (
        <OpenWearablesLink
          disabled={readOnly || uploading || syncing || deletingId !== null}
          onShownChange={setPhonePanelShown}
        >
          {!uploadsLoading && <UploadsList {...uploadsProps} uploads={phoneUploads} name="phone" />}
        </OpenWearablesLink>
      )}

      {/* Garmin, in one place (#2832): the account linked once, where this
          deployment has a Garmin app, after which Garmin sends each day by
          itself (#2802); and under it the sync by Personal API key, which
          reads past days through Garmin's API when asked (#2794). */}
      {canSyncOwnDevice && (
        <section aria-labelledby={garminHeadingId} className="mb-4 rounded-md border border-gray-200 px-4 pt-3 pb-2">
          <h3 id={garminHeadingId} className="text-sm font-medium text-portal-text-primary">Garmin</h3>
          <div className="divide-y divide-gray-200">
            <GarminAccountLink disabled={readOnly || uploading || syncing || deletingId !== null} />
            <GarminConnectSync
              personId={personId}
              disabled={readOnly || uploading || deletingId !== null}
              metricLabels={METRIC_LABELS}
              onBusyChange={setSyncing}
              onSynced={afterSync}
            />
            {!uploadsLoading && <UploadsList {...uploadsProps} uploads={garminUploads} name="garmin" />}
          </div>
        </section>
      )}

      {/* Oura Ring: the account linked once (#2900), whose days this site reads,
          and under it the export file Oura's Membership Hub sends (#2889). */}
      {ownRecord && (
        <OuraUpload
          disabled={readOnly || uploading || syncing || deletingId !== null}
          uploading={uploading && messageAt === 'oura'}
          result={messageAt === 'oura' ? uploadResult : null}
          error={messageAt === 'oura' ? uploadError : null}
          onFiles={(files) => void uploadFiles(files, 'oura', 'oura')}
          account={canSyncOwnDevice ? (
            <OuraAccountLink
              personId={personId}
              disabled={readOnly || uploading || deletingId !== null}
              onBusyChange={setSyncing}
              onSynced={afterSync}
            />
          ) : null}
        >
          {!uploadsLoading && <UploadsList {...uploadsProps} uploads={ouraUploads} name="oura" />}
        </OuraUpload>
      )}

      {/* WHOOP: the account linked once, whose days this site reads, as Oura's
          are. It has no file upload, so the section is its account alone. */}
      {canSyncOwnDevice && (
        <WhoopAccountLink
          personId={personId}
          disabled={readOnly || uploading || deletingId !== null}
          onBusyChange={setSyncing}
          onSynced={afterSync}
          hasUploads={!uploadsLoading && whoopUploads.length > 0}
        >
          {!uploadsLoading && <UploadsList {...uploadsProps} uploads={whoopUploads} name="whoop" />}
        </WhoopAccountLink>
      )}
        </div>
      )}

      {/* Uploads with no section above to sit in (#2861): a device whose panel
          is not offered on this page, as on the embedded page. Collapsed, and
          still reachable, so no upload is hidden. It stays outside the hidden
          settings panel so a read-only record can still open its history. */}
      {ownRecord && !uploadsLoading && leftoverUploads.length > 0 && (
        <div className="mb-4 rounded-md border border-gray-200 px-4">
          <UploadsList {...uploadsProps} uploads={leftoverUploads} name="other" />
        </div>
      )}

      {noData && !uploadsLoading && uploads.length === 0 && (
        <p className="mb-4 text-sm text-gray-500 italic">
          {ownRecord
            ? <>No wearable data synced yet. Use the settings icon above to connect a device or your phone.</>
            : 'No wearable data synced yet.'}
        </p>
      )}

      {/* Where the settings are not there or cannot be opened, coverage stays on the page. */}
      {coverageOnPage && dataCoverage}

      <div className="mb-5 rounded-md border border-border bg-muted/40 px-4 py-3">
        <p className="text-xs text-muted-foreground">
          Every value below is a 30-day aggregate over device readings, so none of
          them is typed in: a clinician does not enter a median.{' '}
          {ownRecord
            ? 'Use the settings icon above to connect a device, and these follow.'
            : 'They follow from the device data the patient adds.'}
          {' '}Each value is marked Accepted or Provisional. Provisional means the
          readings behind it have been stored and are not yet confirmed.
        </p>
      </div>

      {ownRecord && <AiConsentCard onChange={onAiChoice} readOnly={readOnly} />}

      <KeyMetricsStrip values={formData as Record<string, unknown> | undefined} />

      {/* What a person can act on first: movement and sleep, then body, then
          heart and breathing. */}
      <WearableSubTabs tabs={subTabs} selected={shown} onSelect={selectTab} />
      <div role="tabpanel" id={subTabPanelId(shown)} aria-labelledby={subTabId(shown)} tabIndex={0}>

      {shown === 'workouts' && <WearableWorkouts key={personId} personId={personId} refreshKey={chartKey} consentKey={aiKey} insightsOff={aiOff} />}

      {shown === 'activity' && (
      <Section title="Activity & Energy (30-Day)" aside={<SectionSummary section="activity" />}>
        <SortableMetricGrid section="activity" readOnly={readOnly}>
          <MetricField
            label="Median Daily Steps"
            name="median_daily_steps_30d"
            descriptor={descriptors.median_daily_steps_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.median_daily_steps_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Workout Minutes (per workout day)"
            name="workout_minutes_per_day_30d"
            descriptor={descriptors.workout_minutes_per_day_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.workout_minutes_per_day_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Distance (km/day)"
            name="distance_km_per_day_30d"
            descriptor={descriptors.distance_km_per_day_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.distance_km_per_day_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Flights Climbed / Day"
            name="flights_climbed_per_day_30d"
            descriptor={descriptors.flights_climbed_per_day_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.flights_climbed_per_day_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Active Energy (kcal/day)"
            name="active_energy_per_day_30d"
            descriptor={descriptors.active_energy_per_day_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.active_energy_per_day_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Basal Energy (kcal/day)"
            name="basal_energy_per_day_30d"
            descriptor={descriptors.basal_energy_per_day_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.basal_energy_per_day_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Total Energy (kcal/day)"
            name="total_energy_per_day_30d"
            descriptor={descriptors.total_energy_per_day_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.total_energy_per_day_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Sedentary Time (hours/day)"
            name="sedentary_hours_per_day_30d"
            descriptor={descriptors.sedentary_hours_per_day_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.sedentary_hours_per_day_30d}
            onChange={() => {}}
          />
        </SortableMetricGrid>
      </Section>
      )}

      {shown === 'sleep' && (
      <Section title="Sleep (30-Day)" aside={<SectionSummary section="sleep" />}>
        <SortableMetricGrid section="sleep" readOnly={readOnly}>
          <MetricField
            label="Avg Sleep Duration (hours)"
            name="sleep_duration_hours_avg_30d"
            descriptor={descriptors.sleep_duration_hours_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.sleep_duration_hours_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Avg Deep Sleep (hours)"
            name="deep_sleep_hours_avg_30d"
            descriptor={descriptors.deep_sleep_hours_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.deep_sleep_hours_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Avg Light Sleep (hours)"
            name="light_sleep_hours_avg_30d"
            descriptor={descriptors.light_sleep_hours_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.light_sleep_hours_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Avg REM Sleep (hours)"
            name="rem_sleep_hours_avg_30d"
            descriptor={descriptors.rem_sleep_hours_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.rem_sleep_hours_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Avg Time Awake at Night (hours)"
            name="awake_hours_avg_30d"
            descriptor={descriptors.awake_hours_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.awake_hours_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Avg Time in Bed (hours)"
            name="time_in_bed_hours_avg_30d"
            descriptor={descriptors.time_in_bed_hours_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.time_in_bed_hours_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Avg Sleep Efficiency (%)"
            name="sleep_efficiency_pct_avg_30d"
            descriptor={descriptors.sleep_efficiency_pct_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.sleep_efficiency_pct_avg_30d}
            onChange={() => {}}
          />
        </SortableMetricGrid>
      </Section>
      )}

      {shown === 'body' && (
      <Section title="Body (30-Day)" aside={<SectionSummary section="body" />}>
        <SortableMetricGrid section="body" readOnly={readOnly}>
          <MetricField
            label="Body Mass (kg)"
            name="body_mass_avg_30d"
            descriptor={descriptors.body_mass_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.body_mass_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Body Mass Index (kg/m&#178;)"
            name="body_bmi_avg_30d"
            descriptor={descriptors.body_bmi_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.body_bmi_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Body Fat (%)"
            name="body_fat_pct_avg_30d"
            descriptor={descriptors.body_fat_pct_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.body_fat_pct_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Body Water (%)"
            name="body_water_pct_avg_30d"
            descriptor={descriptors.body_water_pct_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.body_water_pct_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Muscle Mass (kg)"
            name="muscle_mass_kg_avg_30d"
            descriptor={descriptors.muscle_mass_kg_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.muscle_mass_kg_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Bone Mass (kg)"
            name="bone_mass_kg_avg_30d"
            descriptor={descriptors.bone_mass_kg_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.bone_mass_kg_avg_30d}
            onChange={() => {}}
          />
          {/* The night's skin temperature against the wearer's own baseline, so
              it is small and as often below zero as above. Oura and Garmin
              report it; a WHOOP sync works it out from its nightly reading. */}
          <MetricField
            label="Skin Temp. vs Baseline (&#176;C)"
            name="skin_temp_deviation_avg_30d"
            descriptor={descriptors.skin_temp_deviation_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.skin_temp_deviation_avg_30d}
            onChange={() => {}}
          />
        </SortableMetricGrid>
      </Section>
      )}

      {shown === 'heart' && (
      <Section title="Heart & Breathing (30-Day)" aside={<SectionSummary section="cardiovascular" />}>
        {/* Two to a line: resting and max heart rate, min and mean heart rate,
            systolic and diastolic pressure, then both HRV methods, then breathing:
            oxygen saturation, respiratory rate and VO2 max. */}
        <SortableMetricGrid section="cardiovascular" readOnly={readOnly}>
          <MetricField
            label="Resting Heart Rate (bpm)"
            name="resting_heart_rate_avg_30d"
            descriptor={descriptors.resting_heart_rate_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.resting_heart_rate_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Avg Daily Max Heart Rate (bpm)"
            name="heart_rate_max_avg_30d"
            descriptor={descriptors.heart_rate_max_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.heart_rate_max_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Avg Daily Min Heart Rate (bpm)"
            name="heart_rate_min_avg_30d"
            descriptor={descriptors.heart_rate_min_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.heart_rate_min_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Avg Daily Heart Rate (bpm)"
            name="heart_rate_mean_avg_30d"
            descriptor={descriptors.heart_rate_mean_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.heart_rate_mean_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Avg Systolic Blood Pressure (mmHg)"
            name="systolic_bp_avg_30d"
            descriptor={descriptors.systolic_bp_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.systolic_bp_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Avg Diastolic Blood Pressure (mmHg)"
            name="diastolic_bp_avg_30d"
            descriptor={descriptors.diastolic_bp_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.diastolic_bp_avg_30d}
            onChange={() => {}}
          />
          {/* SDNN and RMSSD are distinct statistics and are shown as
              distinct fields. A patient normally has one or the other
              depending on their device, not both. */}
          <MetricField
            label="HRV RMSSD (ms)"
            name="hrv_rmssd_avg_30d"
            descriptor={descriptors.hrv_rmssd_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.hrv_rmssd_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="HRV SDNN (ms)"
            name="hrv_sdnn_avg_30d"
            descriptor={descriptors.hrv_sdnn_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.hrv_sdnn_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Min SpO&#8322; (%)"
            name="oxygen_saturation_min_30d"
            descriptor={descriptors.oxygen_saturation_min_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.oxygen_saturation_min_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Avg SpO&#8322; (%)"
            name="oxygen_saturation_avg_30d"
            descriptor={descriptors.oxygen_saturation_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.oxygen_saturation_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Respiratory Rate (breaths/min)"
            name="respiratory_rate_avg_30d"
            descriptor={descriptors.respiratory_rate_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.respiratory_rate_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="VO&#8322; Max (mL/kg/min)"
            name="vo2_max_avg_30d"
            descriptor={descriptors.vo2_max_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.vo2_max_avg_30d}
            onChange={() => {}}
          />
        </SortableMetricGrid>
      </Section>
      )}

      {/* Only an iPhone or Apple Watch reports these, so the section is shown
          only to a patient who has a value in it. */}
      {shown === 'gait' && (
      <Section title="Gait & Mobility (30-Day)" aside={<SectionSummary section="gait-mobility" />}>
        <p className="mb-3 text-xs text-portal-text-secondary">
          Reported by an iPhone or Apple Watch. Oura and Garmin do not measure these.
        </p>
        <SortableMetricGrid section="gait-mobility" readOnly={readOnly}>
          <MetricField
            label="Walking Speed (km/hr)"
            name="walking_speed_avg_30d"
            descriptor={descriptors.walking_speed_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.walking_speed_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Step Length (cm)"
            name="walking_step_length_avg_30d"
            descriptor={descriptors.walking_step_length_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.walking_step_length_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Double Support (%)"
            name="walking_double_support_pct_avg_30d"
            descriptor={descriptors.walking_double_support_pct_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.walking_double_support_pct_avg_30d}
            onChange={() => {}}
          />
          <MetricField
            label="Walking Heart Rate (bpm)"
            name="walking_hr_avg_30d"
            descriptor={descriptors.walking_hr_avg_30d}
            showReason={false}
            showAccepted
            type="number"
            value={formData?.walking_hr_avg_30d}
            onChange={() => {}}
          />
        </SortableMetricGrid>
      </Section>
      )}
      </div>
    </div>
    </KeyMetricsProvider>
    </SectionSummaryProvider>
    </WearableMetricProvider>
  );
}
