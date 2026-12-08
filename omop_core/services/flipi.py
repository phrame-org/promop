"""FLIPI-1: five equally weighted, explicitly assessed baseline factors."""
import re

from omop_core.services.write_refusal import WriteRefused

FACTORS = {
    'age': 'Age > 60 years',
    'stage': 'Ann Arbor stage III or IV',
    'hemoglobin': 'Hemoglobin < 12 g/dL',
    'nodalAreas': 'More than 4 involved nodal areas',
    'ldh': 'LDH above the laboratory upper limit of normal',
}


def risk_category(score):
    return 'Low' if score <= 1 else 'Intermediate' if score == 2 else 'High'


_ALIASES = {
    'age ≥ 60': 'age', 'age > 60': 'age', 'stage iii/iv': 'stage',
    'hgb < 12 g/dl': 'hemoglobin', 'nodal areas > 4': 'nodalAreas', 'elevated ldh': 'ldh',
    **{label.lower(): key for key, label in FACTORS.items()},
    **{key.lower(): key for key in FACTORS},
}


def parse_factors(value):
    """None is unassessed; an explicit empty selection is a valid score of zero."""
    if value is None:
        return None
    values = value if isinstance(value, (list, tuple)) else re.split(r'[,;]', str(value))
    selected = set()
    for item in values:
        item = str(item).strip()
        if not item:
            continue
        key = _ALIASES.get(item.lower())
        if key is None:
            raise WriteRefused(f'Unrecognized FLIPI factor: {item}')
        selected.add(key)
    return [key for key in FACTORS if key in selected]


def calculate_flipi(value):
    selected = parse_factors(value)
    if selected is None:
        return None, None
    score = len(selected)
    return score, risk_category(score)


def is_follicular_lymphoma(record):
    """FLIPI is an FL index; another disease's shared inputs do not score it."""
    slug = str(getattr(record, 'disease_slug', '') or '').strip().lower()
    if slug:
        return slug == 'follicular-lymphoma'
    return 'follicular' in str(getattr(record, 'disease', '') or '').lower()


def _age_at_diagnosis(record):
    """Age on the diagnosis date; current age when only that is known.

    FLIPI is a baseline index, so the diagnosis date owns the age when both
    dates exist. A record without a diagnosis date keeps the previous
    behaviour and reads ``patient_age``: the alternative would leave every
    such record unassessed.
    """
    dob = getattr(record, 'date_of_birth', None)
    diagnosed = getattr(record, 'diagnosis_date', None)
    if dob and diagnosed:
        return (
            diagnosed.year - dob.year
            - ((diagnosed.month, diagnosed.day) < (dob.month, dob.day))
        )
    return getattr(record, 'patient_age', None)


def _stage_is_advanced(stage):
    text = str(stage or '').upper().replace('STAGE ', '').strip()
    return text.startswith(('III', 'IV'))


def _ldh_value(record):
    # `ldh_u_l` is the canonical column the alias reconciliation writes;
    # `lactate_dehydrogenase_level` is a legacy alias that a save may clear.
    value = getattr(record, 'ldh_u_l', None)
    if value is None:
        value = getattr(record, 'lactate_dehydrogenase_level', None)
    return value


def assess_from_record(record):
    """Return ``(score, risk)`` from the five record inputs, or ``None``.

    ``None`` means at least one input is unknown. That is not a score of zero:
    a missing input must never count as an absent risk factor. The score is
    computed only when all five are known, so a partial record keeps whatever
    assessment it already had (the caller decides that fallback).
    """
    if not is_follicular_lymphoma(record):
        return None
    age = _age_at_diagnosis(record)
    stage = getattr(record, 'stage', None)
    hemoglobin = getattr(record, 'hemoglobin_g_dl', None)
    nodal = getattr(record, 'number_of_nodal_sites', None)
    ldh = _ldh_value(record)
    uln = getattr(record, 'ldh_upper_limit_normal', None)
    if (
        age is None
        or not str(stage or '').strip()
        or hemoglobin is None
        or nodal is None
        or ldh is None
        or uln is None
        or uln <= 0
    ):
        return None
    factors = (
        age > 60,
        _stage_is_advanced(stage),
        hemoglobin < 12,
        nodal > 4,
        ldh > uln,
    )
    score = sum(factors)
    return score, risk_category(score)


def normalize_grade(value):
    if value in (None, ''):
        return None
    text = str(value).strip().upper()
    match = re.match(r'^(?:GRADE\s*)?([123](?:[AB])?)(?:\b|\s|\()', text)
    if not match or match.group(1) not in {'1', '2', '3', '3A', '3B'}:
        raise WriteRefused('Use grade 1, 2, 3A, or 3B (3 for an unspecified historical grade).')
    return match.group(1)
