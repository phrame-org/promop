import { useCallback, useEffect, useRef, useState } from "react";
import api from "@/api/axios";

interface Extra {
  id: number;
  concept_id: number;
  concept_name: string;
  vocabulary_id: string;
  concept_code: string;
  status: "proposed" | "approved" | "rejected";
}

interface Hit {
  concept_id: number;
  concept_name: string;
  concept_code: string;
  vocabulary_id: string;
}

/**
 * Further concepts that feed a field beside its mapping's own (#3008). An approved one is read
 * as the primary is, and the latest fact across them is the field's value; edits are still
 * written under the primary. Anyone who writes mappings proposes one; approving is for approvers.
 */
export default function AdditionalConcepts({
  mappingId, canApprove, canWrite = true,
}: { mappingId: number; canApprove: boolean; canWrite?: boolean }) {
  const base = `/v1/field-mappings/${mappingId}/additional-concepts/`;
  const [items, setItems] = useState<Extra[]>([]);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<Hit[]>([]);
  const [error, setError] = useState("");
  const seq = useRef(0);

  const load = useCallback(async () => {
    try {
      const resp = await api.get(base);
      setItems(Array.isArray(resp.data) ? resp.data : []);
    } catch {
      setError("Could not load the additional concepts.");
    }
  }, [base]);

  useEffect(() => { void load(); }, [load]);

  useEffect(() => {
    const mine = ++seq.current;
    if (query.trim().length < 3) return;
    const timer = setTimeout(async () => {
      try {
        const resp = await api.get("/v1/concepts/search/", { params: { q: query.trim(), limit: "10" } });
        if (mine === seq.current) setHits(resp.data.results || resp.data || []);
      } catch {
        if (mine === seq.current) setHits([]);
      }
    }, 300);
    return () => clearTimeout(timer);
  }, [query]);

  const attach = async (hit: Hit) => {
    setError("");
    try {
      await api.post(base, { concept_id: hit.concept_id, ...(canApprove ? { status: "approved" } : {}) });
      setQuery("");
      setHits([]);
      await load();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(detail || "Could not add the concept.");
    }
  };

  const change = async (extra: Extra, status?: "approved" | "rejected") => {
    setError("");
    try {
      if (status) await api.patch(`${base}${extra.id}/`, { status });
      else await api.delete(`${base}${extra.id}/`);
      await load();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(detail || "Could not change the concept.");
    }
  };

  return (
    <div className="space-y-2" data-testid="additional-concepts">
      <div className="text-sm font-medium text-slate-700">Additional concepts</div>
      <p className="text-xs text-slate-500">
        Facts coded under these concepts also feed this field (the latest wins). Edits are still saved
        under the concept above.
      </p>
      {items.length === 0 && <p className="text-xs text-slate-500">None.</p>}
      <ul className="space-y-1">
        {items.map((extra) => (
          <li key={extra.id} className="flex items-center gap-2 text-sm" data-testid={`additional-concept-${extra.id}`}>
            <span className="min-w-0 flex-1 truncate">
              {extra.concept_name} <span className="text-slate-500">({extra.vocabulary_id} {extra.concept_code})</span>
            </span>
            <span className="rounded bg-slate-100 px-1.5 text-xs text-slate-700">{extra.status}</span>
            {canWrite && extra.status !== "approved" && canApprove && (
              <button type="button" className="text-xs text-blue-700 hover:underline"
                onClick={() => change(extra, "approved")}>Approve</button>
            )}
            {canWrite && (extra.status !== "approved" || canApprove) && (
              <button type="button" className="text-xs text-red-700 hover:underline"
                aria-label={`Remove ${extra.concept_name}`} onClick={() => change(extra)}>Remove</button>
            )}
          </li>
        ))}
      </ul>
      {canWrite && (
        <div>
          <input
            type="text" value={query} onChange={(e) => setQuery(e.target.value)}
            placeholder="Search for a concept to add…" aria-label="Search for an additional concept"
            className="w-full rounded border border-slate-300 px-2 py-1 text-sm"
          />
          {hits.length > 0 && (
            <ul className="mt-1 max-h-40 overflow-auto rounded border border-slate-200 bg-white text-sm">
              {hits.map((hit) => (
                <li key={hit.concept_id}>
                  <button type="button" className="w-full px-2 py-1 text-left hover:bg-slate-50"
                    onClick={() => attach(hit)}>
                    {hit.concept_name} <span className="text-slate-500">({hit.vocabulary_id} {hit.concept_code})</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {error && <p role="alert" className="text-xs text-red-700">{error}</p>}
    </div>
  );
}
