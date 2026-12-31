"""Per-line MRD status and the legacy MRD outcome spellings (#6151).

MRD negativity is not a conventional treatment response. CancerBot #6151
moved it out of the per-line outcome enum into separate per-line status
fields with the closed domain ``negative`` / ``positive`` / blank (Unknown).
The legacy outcome code and its two display spellings remain readable so old
rows do not crash or become a response; new writes of them are refused.

This module is dependency-free so model, serializer, form, line writer and
derivation can share one declaration.
"""

MRD_STATUS_NEGATIVE = 'negative'
MRD_STATUS_POSITIVE = 'positive'
MRD_STATUS_VALUES = frozenset({MRD_STATUS_NEGATIVE, MRD_STATUS_POSITIVE})
MRD_STATUS_CHOICES = [
    ('', 'Unknown'),
    (MRD_STATUS_NEGATIVE, 'Negative'),
    (MRD_STATUS_POSITIVE, 'Positive'),
]

MRD_STATUS_FIELDS = (
    'first_line_mrd_status',
    'second_line_mrd_status',
    'later_mrd_status',
)
MRD_OUTCOME_FIELDS = (
    'first_line_outcome',
    'second_line_outcome',
    'later_outcome',
)

#: Legacy therapy-outcome spellings that were actually MRD negativity. The
#: code and the two labels come from the old model choices / catalog tuple.
LEGACY_MRD_OUTCOMES = frozenset({
    'MRD',
    'Minimal Residual Disease Negativity',
    'Minimal Residual Disease (MRD) Negativity',
})
_LEGACY_MRD_NORMALIZED = frozenset(value.casefold() for value in LEGACY_MRD_OUTCOMES)

MRD_OUTCOME_RETIRED = (
    'MRD is no longer a treatment outcome. Record the MRD status separately.'
)
MRD_STATUS_INVALID = 'Select a valid MRD status: Negative, Positive, or Unknown.'


def is_blank_mrd_status(value) -> bool:
    """Whether a per-line MRD status is unanswered (Unknown)."""
    return value is None or (isinstance(value, str) and not value.strip())


def normalize_mrd_status(value):
    """Return the stored status code, None for blank, or raise ValueError.

    The domain is exact and lowercase; the picker sends the stored code. Empty
    and whitespace-only answers are the absence of an answer (Unknown).
    """
    if is_blank_mrd_status(value):
        return None
    if isinstance(value, str) and value in MRD_STATUS_VALUES:
        return value
    raise ValueError(MRD_STATUS_INVALID)


def mrd_status_error(value):
    """Validation message for a per-line MRD status write, or None."""
    try:
        normalize_mrd_status(value)
    except ValueError:
        return MRD_STATUS_INVALID
    return None


def is_legacy_mrd_outcome(value) -> bool:
    """Whether *value* is any old spelling that meant MRD negativity."""
    if not isinstance(value, str):
        return False
    return value.strip().casefold() in _LEGACY_MRD_NORMALIZED


def retired_mrd_outcome_error(value, stored_value=None):
    """Refuse new MRD outcome writes while allowing an unchanged legacy echo.

    The returned message is None for a normal outcome or for the exact value
    already stored, so a client that resends a whole old record is not broken.
    """
    if value in (None, ''):
        return None
    if value == stored_value:
        return None
    if is_legacy_mrd_outcome(value):
        return MRD_OUTCOME_RETIRED
    return None
