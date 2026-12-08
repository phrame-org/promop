/**
 * FLIPI-1 is calculated from five individual record inputs (age at diagnosis,
 * Ann Arbor stage, hemoglobin, involved nodal areas and LDH). The server owns
 * the calculation and the historical fallback; this block shows the result.
 */
export default function FlipiAssessment({ score, risk }: {
  score?: unknown; risk?: unknown;
}) {
  const raw = typeof score === 'string' ? score.trim() : score;
  const parsed = typeof raw === 'number' ? raw : raw == null || raw === '' ? null : Number(raw);
  const value = parsed != null && Number.isFinite(parsed) ? parsed : null;
  const band = typeof risk === 'string' && risk
    ? risk
    : value == null ? null : value <= 1 ? 'Low' : value === 2 ? 'Intermediate' : 'High';
  return (
    <fieldset className="space-y-3">
      <legend className="text-sm font-medium text-portal-text-primary">FLIPI-1 assessment</legend>
      <p className="text-sm text-muted-foreground">
        Calculated from age at diagnosis, Ann Arbor stage, hemoglobin, involved nodal areas and LDH
        when all five are known. Otherwise the last recorded assessment is kept.
      </p>
      <p className="font-medium" aria-live="polite">
        {value == null
          ? 'FLIPI Score: Not assessed — all five inputs are needed'
          : `FLIPI Score: ${value} / 5${band ? ` — ${band} risk` : ''}`}
      </p>
      <p className="text-xs text-muted-foreground">0–1: Low · 2: Intermediate · 3–5: High. FLIPI describes prognosis; GELF assesses tumor burden.</p>
    </fieldset>
  );
}
