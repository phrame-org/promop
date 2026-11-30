import PageTitle from '@/components/Branding/PageTitle';
import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowLeft, Search } from 'lucide-react';
import {
  fetchChronicConditions,
  fetchChronicConditionFrequency,
  type ChronicConditionFrequencyRow,
  type ChronicConditionRow,
} from '@/api/mappingHub';
import ChronicConditionOverridesPage from './ChronicConditionOverridesPage';

const PAGE_SIZE = 50;
const TABS = [
  { key: 'indicator', label: 'Chronic Conditions' },
  { key: 'overrides', label: 'Overrides' },
  { key: 'frequency', label: 'In patient data' },
] as const;
type TabKey = (typeof TABS)[number]['key'];

const INDICATOR_LABEL: Record<number, string> = { 1: 'Chronic', 0: 'Not chronic', 9: 'No determination' };

function Verdict({ row }: { row: ChronicConditionRow }) {
  return (
    <span>
      {row.chronic ? 'Chronic' : 'Not chronic'}
      {row.decided_by === 'override' && (
        <span className="ml-2 rounded bg-teal-50 px-1.5 py-0.5 text-xs font-medium text-teal-700">Override</span>
      )}
    </span>
  );
}

function Pager({ page, count, onPage }: { page: number; count: number; onPage: (p: number) => void }) {
  const pages = Math.max(Math.ceil(count / PAGE_SIZE), 1);
  return (
    <div className="mt-3 flex items-center justify-between text-sm text-muted-foreground">
      <span>{count.toLocaleString()} code{count === 1 ? '' : 's'}</span>
      <div className="flex items-center gap-2">
        <button className="rounded-md border border-input px-3 py-1 hover:bg-accent disabled:opacity-50" disabled={page <= 1} onClick={() => onPage(page - 1)}>Previous</button>
        <span>Page {page} of {pages}</span>
        <button className="rounded-md border border-input px-3 py-1 hover:bg-accent disabled:opacity-50" disabled={page >= pages} onClick={() => onPage(page + 1)}>Next</button>
      </div>
    </div>
  );
}

const th = 'px-4 py-2 text-left font-medium text-muted-foreground';

function IndicatorTab() {
  const [rows, setRows] = useState<ChronicConditionRow[]>([]);
  const [count, setCount] = useState(0);
  const [release, setRelease] = useState('');
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const [indicator, setIndicator] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await fetchChronicConditions({ search: query || undefined, indicator: indicator || undefined, page, page_size: PAGE_SIZE });
      setRows(data.results);
      setCount(data.count);
      setRelease(data.release ?? '');
    } catch {
      setError('Failed to load chronic conditions.');
    } finally {
      setLoading(false);
    }
  }, [query, indicator, page]);

  useEffect(() => {
    queueMicrotask(() => { void load(); });
  }, [load]);

  const submit = () => { setPage(1); setQuery(search.trim()); };

  return (
    <div>
      <p className="mb-4 text-sm text-muted-foreground">
        AHRQ's Chronic Condition Indicator Refined{release ? ` (${release})` : ''}: every ICD-10-CM code and whether AHRQ calls it chronic.
        HealthTree's overrides win over it, and the last column shows what the PHR does.
      </p>
      {error && <div className="mb-4 rounded-md bg-destructive/10 p-3 text-sm text-destructive">{error}</div>}
      <div className="mb-4 flex flex-wrap gap-2">
        <div className="relative min-w-[240px] flex-1">
          <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" />
          <input aria-label="Search codes and names" className="w-full rounded-md border border-input bg-background py-1.5 pl-9 pr-3 text-sm" placeholder="Search codes and names..."
            value={search} onChange={e => setSearch(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') submit(); }} />
        </div>
        <select aria-label="AHRQ indicator" className="rounded-md border border-input bg-background px-3 py-1.5 text-sm" value={indicator}
          onChange={e => { setPage(1); setIndicator(e.target.value); }}>
          <option value="">Any AHRQ indicator</option>
          <option value="1">Chronic</option>
          <option value="0">Not chronic</option>
          <option value="9">No determination</option>
        </select>
        <button className="rounded-md border border-input px-3 py-1.5 text-sm hover:bg-accent" onClick={submit}>Search</button>
      </div>
      {loading ? <p className="text-sm text-muted-foreground">Loading...</p> : (
        <div className="overflow-x-auto rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-muted/50"><tr>
              <th className={th}>Code</th><th className={th}>Description</th><th className={th}>AHRQ says</th><th className={th}>PHR treats as</th>
            </tr></thead>
            <tbody className="divide-y divide-border">
              {rows.length === 0 && <tr><td colSpan={4} className="px-4 py-6 text-center text-muted-foreground">No codes found.</td></tr>}
              {rows.map(r => (
                <tr key={r.code} className="hover:bg-muted/30">
                  <td className="px-4 py-2 font-mono">{r.code}</td>
                  <td className="px-4 py-2">{r.description}</td>
                  <td className="px-4 py-2">{r.indicator == null ? '' : INDICATOR_LABEL[r.indicator]}</td>
                  <td className="px-4 py-2"><Verdict row={r} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Pager page={page} count={count} onPage={setPage} />
    </div>
  );
}

function FrequencyTab() {
  const [rows, setRows] = useState<ChronicConditionFrequencyRow[]>([]);
  const [count, setCount] = useState(0);
  const [uncoded, setUncoded] = useState(0);
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const [chronic, setChronic] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await fetchChronicConditionFrequency({ search: query || undefined, chronic: chronic || undefined, page, page_size: PAGE_SIZE });
      setRows(data.results);
      setCount(data.count);
      setUncoded(data.uncoded_patients);
    } catch {
      setError('Failed to load how often patients carry each code.');
    } finally {
      setLoading(false);
    }
  }, [query, chronic, page]);

  useEffect(() => {
    queueMicrotask(() => { void load(); });
  }, [load]);

  const submit = () => { setPage(1); setQuery(search.trim()); };

  return (
    <div>
      <p className="mb-4 text-sm text-muted-foreground">
        The ICD-10-CM codes patients carry in their conditions, most common first, with what the PHR does with each.
        Counts only; no patient is shown. A patient whose one condition is coded two ways is counted once for each.
      </p>
      {error && <div className="mb-4 rounded-md bg-destructive/10 p-3 text-sm text-destructive">{error}</div>}
      <div className="mb-4 flex flex-wrap gap-2">
        <div className="relative min-w-[240px] flex-1">
          <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" />
          <input aria-label="Search codes and names" className="w-full rounded-md border border-input bg-background py-1.5 pl-9 pr-3 text-sm" placeholder="Search codes and names..."
            value={search} onChange={e => setSearch(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') submit(); }} />
        </div>
        <select aria-label="PHR treats as" className="rounded-md border border-input bg-background px-3 py-1.5 text-sm" value={chronic}
          onChange={e => { setPage(1); setChronic(e.target.value); }}>
          <option value="">Chronic and not</option>
          <option value="true">Chronic only</option>
          <option value="false">Not chronic only</option>
        </select>
        <button className="rounded-md border border-input px-3 py-1.5 text-sm hover:bg-accent" onClick={submit}>Search</button>
      </div>
      {loading ? <p className="text-sm text-muted-foreground">Loading...</p> : (
        <div className="overflow-x-auto rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-muted/50"><tr>
              <th className={th}>Code</th><th className={th}>Description</th><th className={th}>AHRQ says</th><th className={th}>PHR treats as</th>
              <th className="px-4 py-2 text-right font-medium text-muted-foreground">Patients</th>
            </tr></thead>
            <tbody className="divide-y divide-border">
              {rows.length === 0 && <tr><td colSpan={5} className="px-4 py-6 text-center text-muted-foreground">No conditions found.</td></tr>}
              {rows.map(r => (
                <tr key={r.code} className="hover:bg-muted/30">
                  <td className="px-4 py-2 font-mono">{r.code}</td>
                  <td className="px-4 py-2">{r.description}</td>
                  <td className="px-4 py-2">{r.indicator == null ? 'Not in AHRQ table' : INDICATOR_LABEL[r.indicator]}</td>
                  <td className="px-4 py-2"><Verdict row={r} /></td>
                  <td className="px-4 py-2 text-right tabular-nums">{r.patients.toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Pager page={page} count={count} onPage={setPage} />
      {uncoded > 0 && (
        <p className="mt-2 text-xs text-muted-foreground">{uncoded.toLocaleString()} patient condition{uncoded === 1 ? '' : 's'} carry no ICD-10-CM code and are not listed.</p>
      )}
    </div>
  );
}

export default function ChronicConditionsPage() {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const asked = params.get('tab');
  const tab: TabKey = TABS.some(t => t.key === asked) ? (asked as TabKey) : 'indicator';

  return (
    <div className="mx-auto max-w-5xl p-6">
      <div className="mb-6 flex items-center gap-3">
        <button onClick={() => navigate('/mappings')} className="rounded p-1 text-muted-foreground hover:bg-accent" aria-label="Back to Mapping Hub">
          <ArrowLeft size={20} />
        </button>
        <div>
          <PageTitle className="text-2xl font-bold text-foreground">Chronic Conditions</PageTitle>
          <p className="text-sm text-muted-foreground">Decides which diagnoses the PHR lists as ongoing conditions.</p>
        </div>
      </div>
      <div role="tablist" className="mb-6 flex gap-1 border-b border-border">
        {TABS.map(t => (
          <button key={t.key} role="tab" aria-selected={tab === t.key}
            className={`-mb-px border-b-2 px-4 py-2 text-sm font-medium ${tab === t.key ? 'border-primary text-foreground' : 'border-transparent text-muted-foreground hover:text-foreground'}`}
            onClick={() => setParams(t.key === 'indicator' ? {} : { tab: t.key }, { replace: true })}>
            {t.label}
          </button>
        ))}
      </div>
      {tab === 'indicator' && <IndicatorTab />}
      {tab === 'overrides' && <ChronicConditionOverridesPage embedded />}
      {tab === 'frequency' && <FrequencyTab />}
    </div>
  );
}
