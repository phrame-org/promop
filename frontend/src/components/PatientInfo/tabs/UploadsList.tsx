import { useId, useMemo, useState } from 'react';

/** One upload as the server lists it (`GET patient-records/wearable-uploads/`). */
export interface UploadRecord {
  id: number;
  device_type: string;
  filename: string;
  samples_created: number;
  duplicates_skipped: number;
  sample_summary: { metric: string; date: string; value: number }[];
  uploaded_at: string;
}

interface Props {
  uploads: UploadRecord[];
  /** What the upload history calls a device, for the badge on each row. */
  deviceLabel: (deviceType: string) => string;
  /** The label of a metric key, and how its value reads. */
  metricLabel: (metric: string) => string;
  formatValue: (metric: string, value: number) => string;
  expandedUpload: number | null;
  onToggleUpload: (id: number) => void;
  onDelete: (id: number) => void;
  deletingId: number | null;
  /** True while a sync is running: a delete waits for it. */
  busy: boolean;
  /** Names the section it sits in, for the test ids and the accessible name. */
  name: string;
}

/** An upload's samples by day, newest day first. */
function byDay(samples: UploadRecord['sample_summary']) {
  const days = new Map<string, UploadRecord['sample_summary']>();
  for (const sample of samples) {
    const list = days.get(sample.date);
    if (list) list.push(sample); else days.set(sample.date, [sample]);
  }
  return [...days.entries()]
    .sort(([a], [b]) => (a < b ? 1 : a > b ? -1 : 0))
    .map(([date, items]) => ({
      date,
      items: [...items].sort((x, y) => x.metric.localeCompare(y.metric)),
    }));
}

type Day = { date: string; items: UploadRecord['sample_summary'] };

/** The collapsed days of a list, newest first; a day opens to its values. */
function DayRows({ days, keyPrefix, openDays, toggleDay, metricLabel, formatValue }: {
  days: Day[];
  keyPrefix: string;
  openDays: Set<string>;
  toggleDay: (key: string) => void;
  metricLabel: (metric: string) => string;
  formatValue: (metric: string, value: number) => string;
}) {
  return (
    <>
      {days.map(({ date, items }) => {
        const key = `${keyPrefix}:${date}`;
        const dayOpen = openDays.has(key);
        return (
          <div key={key}>
            <button
              type="button"
              onClick={() => toggleDay(key)}
              aria-expanded={dayOpen}
              className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-sm hover:bg-gray-100"
            >
              <svg
                aria-hidden="true"
                className={`h-3.5 w-3.5 text-gray-400 transition-transform ${dayOpen ? 'rotate-90' : ''}`}
                fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}
              >
                <path strokeLinecap="round" strokeLinejoin="round" d="M9 5l7 7-7 7" />
              </svg>
              <span className="font-medium text-gray-700">{date}</span>
              <span className="text-xs text-gray-500">
                {items.length} value{items.length !== 1 ? 's' : ''}
              </span>
            </button>
            {dayOpen && (
              <table className="w-full text-sm">
                <tbody>
                  {items.map(sample => (
                    <tr key={sample.metric} className="border-t border-gray-100">
                      <td className="py-1 pl-9 pr-3 text-gray-700">{metricLabel(sample.metric)}</td>
                      <td className="px-3 py-1 text-right text-gray-700">
                        {formatValue(sample.metric, sample.value)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        );
      })}
    </>
  );
}

/**
 * Every day of a section's uploads as one list, newest first. A metric that
 * several uploads hold for a day is the newest upload's value.
 */
function mergeDays(uploads: UploadRecord[]): Day[] {
  const newestLast = [...uploads].sort((a, b) =>
    (a.uploaded_at < b.uploaded_at ? -1 : a.uploaded_at > b.uploaded_at ? 1 : a.id - b.id));
  const latest = new Map<string, UploadRecord['sample_summary'][number]>();
  for (const upload of newestLast) {
    for (const sample of upload.sample_summary) latest.set(`${sample.date}|${sample.metric}`, sample);
  }
  return byDay([...latest.values()]);
}

/** What an upload is, for a patient: a sync is the account's days, a file is one file. */
function describeUpload(filename: string) {
  return / sync /i.test(` ${filename} `) ? 'Days read from your account, one entry per month' : null;
}

/**
 * The uploads of one section, collapsed until opened (#2861): a closed
 * "Uploads (N)" row, which opens to the list; each upload opens to its
 * samples and can be deleted, as the one history list did before. Renders
 * nothing when the section has none.
 */
export default function UploadsList({
  uploads, deviceLabel, metricLabel, formatValue, expandedUpload, onToggleUpload,
  onDelete, deletingId, busy, name,
}: Props) {
  const [open, setOpen] = useState(false);
  // Days opened inside an upload: "<upload id>:<date>". Every day starts closed.
  const [openDays, setOpenDays] = useState<Set<string>>(new Set());
  const listId = useId();
  const dayGroups = useMemo(
    () => new Map(uploads.map(upload => [upload.id, byDay(upload.sample_summary)])),
    [uploads]);
  const mergedDays = useMemo(() => (name === 'other' ? [] : mergeDays(uploads)), [uploads, name]);
  const toggleDay = (key: string) => setOpenDays(current => {
    const next = new Set(current);
    if (!next.delete(key)) next.add(key);
    return next;
  });
  if (uploads.length === 0) return null;

  return (
    <div className="py-2" data-testid={`uploads-${name}`}>
      <button
        type="button"
        onClick={() => setOpen(value => !value)}
        aria-expanded={open}
        aria-controls={listId}
        className="flex w-full items-center gap-2 rounded px-1 py-1.5 text-left text-sm font-medium text-portal-text-primary hover:bg-gray-50"
      >
        <svg
          aria-hidden="true"
          className={`h-4 w-4 text-gray-400 transition-transform ${open ? 'rotate-90' : ''}`}
          fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}
        >
          <path strokeLinecap="round" strokeLinejoin="round" d="M9 5l7 7-7 7" />
        </svg>
        <span>Uploads</span>{' '}
        <span className="text-xs font-normal text-gray-500">({uploads.length})</span>
      </button>

      {open && mergedDays.length > 0 && (
        <div data-testid={`days-${name}`} className="mt-1 mb-2">
          <h5 className="px-1 text-xs font-semibold uppercase tracking-wide text-gray-500">
            Daily values ({mergedDays.length} day{mergedDays.length !== 1 ? 's' : ''})
          </h5>
          <div className="mt-1 divide-y divide-gray-100 rounded border border-gray-100 bg-gray-50">
            <DayRows
              days={mergedDays} keyPrefix="all" openDays={openDays} toggleDay={toggleDay}
              metricLabel={metricLabel} formatValue={formatValue}
            />
          </div>
        </div>
      )}

      {open && (
        <div id={listId} className="mt-1 divide-y divide-gray-100">
          {name !== 'other' && (
            <h5 className="px-1 pt-1 text-xs font-semibold uppercase tracking-wide text-gray-500">
              Upload history
            </h5>
          )}
          {uploads.map(upload => (
            <div key={upload.id}>
              <div className="flex items-center">
                <button
                  type="button"
                  onClick={() => onToggleUpload(upload.id)}
                  aria-expanded={expandedUpload === upload.id}
                  className="flex min-w-0 flex-1 items-center gap-3 rounded px-2 py-2.5 text-left text-sm hover:bg-gray-50"
                >
                  {/* In a device's own section the device is already named. */}
                  {(name === 'other' || name === 'phone') && (
                    <span className="inline-flex items-center rounded bg-gray-100 px-1.5 py-0.5 text-xs font-medium text-gray-600">
                      {deviceLabel(upload.device_type)}
                    </span>
                  )}
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-gray-700">{upload.filename}</span>
                    {describeUpload(upload.filename) && (
                      <span className="block truncate text-xs text-gray-400">{describeUpload(upload.filename)}</span>
                    )}
                  </span>
                  <span className="text-xs text-gray-500">
                    {upload.samples_created} sample{upload.samples_created !== 1 ? 's' : ''}
                  </span>
                  <span className="text-xs text-gray-400">
                    {new Date(upload.uploaded_at).toLocaleDateString()}
                  </span>
                  <svg
                    aria-hidden="true"
                    className={`h-4 w-4 text-gray-400 transition-transform ${expandedUpload === upload.id ? 'rotate-180' : ''}`}
                    fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}
                  >
                    <path strokeLinecap="round" strokeLinejoin="round" d="M19 9l-7 7-7-7" />
                  </svg>
                </button>
                <button
                  type="button"
                  onClick={() => onDelete(upload.id)}
                  disabled={deletingId === upload.id || busy}
                  className="ml-1 rounded p-1 text-gray-400 hover:bg-red-50 hover:text-red-500 disabled:opacity-50"
                  title="Delete upload"
                  aria-label={`Delete upload ${upload.filename}`}
                >
                  {deletingId === upload.id ? (
                    <svg className="h-4 w-4 animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                      <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                      <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
                    </svg>
                  ) : (
                    <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2} aria-hidden="true">
                      <path strokeLinecap="round" strokeLinejoin="round" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
                    </svg>
                  )}
                </button>
              </div>

              {expandedUpload === upload.id && upload.sample_summary.length > 0 && (
                <div className="mb-2 ml-2 divide-y divide-gray-100 rounded border border-gray-100 bg-gray-50">
                  <DayRows
                    days={dayGroups.get(upload.id) ?? []} keyPrefix={`${upload.id}`}
                    openDays={openDays} toggleDay={toggleDay}
                    metricLabel={metricLabel} formatValue={formatValue}
                  />
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
