/**
 * FLIPI-1 is calculated from five individual record inputs, not from a manual
 * checklist: age at diagnosis, Ann Arbor stage, hemoglobin, involved nodal
 * areas and LDH against the laboratory's upper limit of normal. The server
 * owns the calculation; this block only shows the result and the risk band.
 */
export default function FlipiAssessment({ score, risk }: {
  score?: unknown; risk?: unknown;
}) {
  const parsed = typeof score === 'number' ? score : score == null ? null : Number(score);
  const value = parsed != null && Number.isFinite(parsed) ? parsed : null;
  const band = typeof risk === 'string' && risk ? risk : null;
  return (
    <fieldset className="space-y-3">
      <legend className="text-sm font-medium text-portal-text-primary">FLIPI-1 assessment</legend>
      <p className="text-sm text-muted-foreground">
        Calculated from age at diagnosis, Ann Arbor stage, hemoglobin, involved nodal areas and LDH.
        It updates when any of those values changes.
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
