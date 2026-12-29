"""Shared semantics for explicit negative answer attestations (#5666, #2493).

An attestation and a contradicting source fact are both kept for audit. While
they disagree the answer is conflicted: its derived value is unknown (None),
never True, so the negative cannot confirm eligibility until someone reconciles
the source fact or withdraws the attestation. The rule is the same whichever
assertion arrived first.
"""

FIELDS = {
    'no_active_infection_status': 'active_infection_status',
    'no_other_active_malignancies': 'active_malignancies',
}

CONFLICT_MESSAGES = {
    'no_active_infection_status': (
        'An active infection is recorded; the confirmation conflicts with that '
        'fact and needs reconciliation.'
    ),
    'no_other_active_malignancies': (
        'More than one active malignancy is recorded; the confirmation '
        'conflicts with that fact and needs reconciliation.'
    ),
}


def source_value(record, field):
    return getattr(record, FIELDS[field])


def derived_value(record, field):
    source = source_value(record, field)
    if field == 'no_active_infection_status':
        return None if source is None else not source
    if source is None or not isinstance(source, (list, tuple)):
        return None
    return len(source) <= 1


def contradicts_source(field, source):
    """Whether *source* contradicts the negative statement for *field*."""
    if field == 'no_active_infection_status':
        if source is None:
            return False
        # Match the BooleanField save coercion: a formula may leave `1`, `'0'`
        # or `'False'` in memory before the field converts it.
        from django.core.exceptions import ValidationError
        from django.db import models
        try:
            return bool(models.BooleanField(null=True).to_python(source))
        except ValidationError:
            return bool(source)
    if field == 'no_other_active_malignancies':
        if source is None:
            return False
        if not isinstance(source, (list, tuple)):
            # Malformed stored data cannot prove "no other active malignancy";
            # keep the attestation conflicted/unknown until corrected.
            return True
        return len(source) > 1
    raise ValueError(f'Unsupported explicit negative answer field: {field}')


def contradiction_reason(field, source):
    if contradicts_source(field, source):
        return CONFLICT_MESSAGES[field]
    return None


def conflict_detail(record, field):
    return contradiction_reason(field, source_value(record, field))


def attested_value(record, field):
    """The derived value of a confirmed negative: unknown while conflicted."""
    if contradicts_source(field, source_value(record, field)):
        return None
    return True
