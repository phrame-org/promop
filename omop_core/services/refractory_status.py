"""Overall treatment-refractory status from the three therapy-line slots.

Aligned with CancerBot's formula (cancerbot-org/cancerbot#5650; CB
``trials/services/patient_info/treatment_refractory_status.py``), which the
clinical owner confirmed on 2026-12-08
(https://github.com/cancerbot-org/cancerbot/issues/5650#issuecomment-7533571247):

- An explicit "no prior therapy" (``therapy_lines_count == 0``) is
  Not Refractory: a treatment-naive patient must not match a trial requiring
  refractory disease. It wins over anything recorded in the slots, as
  CancerBot's ``prior_therapy == 'None'`` does.
- A line the patient received whose outcome is not entered makes the overall
  status Unknown ("1L CR, 2L outcome not entered" and "1L PD, 2L outcome not
  entered" are both Unknown). A line counts as received when the line count
  covers its slot, when the slot records a therapy or an outcome, or when a
  later slot is received (lines are sequential).
- A legacy MRD outcome (the retired code or either old display label) is not a
  conventional response, so it also makes the status Unknown. A non-empty
  per-line MRD status (`negative`/`positive`, CancerBot #6151) is evidence
  that its line was received, never a refractory outcome: its polarity never
  decides the status, and the line still needs a conventional response.
- Otherwise lines with Stable or Progressive Disease are counted: 0 → Not
  Refractory, 1 → Primary, 2 or more → Secondary. The disease-specific
  per-line rules (#5650, #5684) are not decided yet.

Multi-Refractory was removed as an exclusive overall status
(cancerbot-org/cancerbot#6152): it describes multi-drug/class refractoriness,
a separate aspect of the disease. Three or more refractory lines now derive
Secondary Refractory. A legacy stored Multi-Refractory value (explicit
override or display) remains readable and matches as refractory downstream;
this function never emits it. New writes of the retired value are refused.

Outcomes are matched in all three catalog spellings (code, value, label;
``treatment_catalog.OUTCOMES``), exactly. Known limitations, both predating
this rule: an outcome outside those spellings (a free-text FHIR value, a
trailing space) reads as a response, not as unknown; and unlike CancerBot, a
slot's date or ``later_therapies`` rows do not mark it received here -- the
refresh's line count normally covers those slots. The "later" slot carries a
single outcome for lines 3 and beyond (as in CancerBot), so an MRD or missing
outcome on line 4 or later is not seen.
"""

from omop_core.services.mrd_status import (
    LEGACY_MRD_OUTCOMES, is_legacy_mrd_outcome,
)

UNKNOWN = 'Unknown'
LEVELS = ('Not Refractory', 'Primary Refractory', 'Secondary Refractory')

REFRACTORY_OUTCOMES = frozenset({
    'SD', 'Stable Disease', 'Stable Disease (SD)',
    'PD', 'Progressive Disease', 'Progressive Disease (PD)',
})
#: Outcomes that record no conventional response for the line; any of them
#: leaves the overall status undetermined. These are the retired MRD outcome
#: spellings still found in legacy rows.
NO_RESPONSE_OUTCOMES = LEGACY_MRD_OUTCOMES

#: Line slots on PatientRecord: first, second, and "later" (third and beyond).
SLOTS = 3


def _is_blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def refractory_status_from_lines(lines_count, slots, *, mrd_statuses=()):
    """``slots`` is three ``(therapy, outcome)`` pairs: first, second, later.

    ``lines_count`` is the record's line count (``None`` when unknown).
    ``mrd_statuses`` is an optional parallel three-tuple of per-line MRD status
    values. Any non-empty status marks that line received; its polarity is
    deliberately ignored (CancerBot #6151).
    """
    slots = tuple(slots)
    if len(slots) != SLOTS:
        raise ValueError(f'expected {SLOTS} line slots, got {len(slots)}')
    if not mrd_statuses:
        mrd_statuses = (None,) * SLOTS
    mrd_statuses = tuple(mrd_statuses)
    if len(mrd_statuses) != SLOTS:
        raise ValueError(f'expected {SLOTS} MRD statuses, got {len(mrd_statuses)}')
    if lines_count == 0:
        return LEVELS[0]

    covered = min(lines_count or 0, SLOTS)
    evidenced = [
        index < covered or not _is_blank(therapy) or not _is_blank(outcome)
        or not _is_blank(mrd_statuses[index])
        for index, (therapy, outcome) in enumerate(slots)
    ]
    # Lines are sequential: a received later line means every earlier one was
    # received too, whether or not anything was recorded for it.
    last = max((index for index, flag in enumerate(evidenced) if flag), default=-1)
    received = [index <= last for index in range(SLOTS)]
    if not any(received):
        return UNKNOWN
    outcomes = [outcome for line_received, (_, outcome) in zip(received, slots) if line_received]
    if any(_is_blank(outcome) for outcome in outcomes):
        return UNKNOWN
    if any(is_legacy_mrd_outcome(outcome) or outcome in NO_RESPONSE_OUTCOMES
           for outcome in outcomes if not _is_blank(outcome)):
        return UNKNOWN
    return LEVELS[min(
        sum(1 for outcome in outcomes if outcome in REFRACTORY_OUTCOMES),
        len(LEVELS) - 1,
    )]
