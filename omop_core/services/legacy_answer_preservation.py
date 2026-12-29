"""Carry legacy, unbacked PatientRecord answers across the first derivation.

Migration 0412 records the pre-release cohort of ``no_concomitant_medication_status``
answers that have no OMOP fact behind them.  The field became derived in
promop#3228, so without this carry-over the first refresh would reset every
existing value, including a real answer entered before the column was derived.

The marker is deliberately separate from ``user_edited_fields``: a carried
legacy value is not a pending patient edit, must not be projected as an EHR
fact by the pending-edit backfill, and is superseded by any derived fact, clear
or authored edit.  The marker is removed as soon as one of those arrives.
"""

FIELD = 'legacy_preserved_fields'
PRESERVED_FIELDS = frozenset({'no_concomitant_medication_status'})


def preserved_fields(record) -> set[str]:
    """Known carry-over fields still marked on *record*."""
    return {
        name for name in (getattr(record, FIELD, None) or ())
        if name in PRESERVED_FIELDS
    }


def release(record, written_fields) -> bool:
    """Drop the carry-over marker for fields that were just written.

    Returns whether ``record.legacy_preserved_fields`` changed, so the caller
    can include the column in its ``update_fields``.
    """
    current = list(getattr(record, FIELD, None) or ())
    remaining = sorted(set(current) - set(written_fields))
    if remaining == sorted(current):
        return False
    setattr(record, FIELD, remaining)
    return True
