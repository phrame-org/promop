"""FLIPI-1: five equally weighted, explicitly assessed factors."""
import re
from datetime import date

from omop_core.services.write_refusal import WriteRefused

FACTORS = {
    'age': 'Age > 60 years',
    'stage': 'Ann Arbor stage III or IV',
    'hemoglobin': 'Hemoglobin < 12 g/dL',
    'nodalAreas': 'More than 4 involved nodal areas',
    'ldh': 'LDH above the laboratory upper limit of normal',
}

#: Record inputs that decide the computed score. The age factor is the current
#: age (date of birth); either LDH column can carry the value, and its ULN is
#: the laboratory's own. A change to any of them invalidates a computed score.
FLIPI_INPUT_FIELDS = frozenset({
    'date_of_birth', 'stage', 'hemoglobin_g_dl',
    'number_of_nodal_sites', 'lactate_dehydrogenase_level', 'ldh_u_l',
    'ldh_upper_limit_normal',
})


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
    """FLIPI is an FL index; another disease's shared inputs do not score it.

    The current disease name wins, so a direct edit to FL scores on that save;
    the slug list covers graded FL names and FL as a secondary cancer. An
    exact slug comparison would miss `Follicular lymphoma grade 3B`.
    """
    name = str(getattr(record, 'disease', '') or '').strip().lower()
    if name:
        if name.startswith(('follicular lymphoma', 'follicular non-hodgkin', 'nodular lymphoma')):
            return True
    slugs = [
        str(slug).strip().lower()
        for slug in (getattr(record, 'disease_slugs', None) or [])
        if slug
    ]
    primary = str(getattr(record, 'disease_slug', '') or '').strip().lower()
    if primary:
        slugs.append(primary)
    return any(
        slug == 'follicular-lymphoma' or slug.startswith('follicular-lymphoma-')
        for slug in slugs
    )


def _current_age(record):
    """The patient's age today, or ``None`` when it is not known.

    The clinical owner chose the most recent values for every factor, age
    included, over age at diagnosis (cancerbot-org/cancerbot#6097, 2026-12-08):
    trials also assess FLIPI at screening or relapse, and baseline capture is a
    separate, future change. The date of birth decides; `patient_age` is used
    only without one, because a full refresh clears it before this runs.
    """
    dob = getattr(record, 'date_of_birth', None)
    if isinstance(dob, str):
        try:
            dob = date.fromisoformat(dob)
        except ValueError:
            dob = None
    if dob:
        today = date.today()
        return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
    return getattr(record, 'patient_age', None)


_STAGE_EARLY = frozenset({
    '0', 'I', 'IA', 'IB', 'II', 'IIA', 'IIB', '1', '2', '1A', '1B', '2A', '2B',
})


def _stage_factor(stage):
    """True for stage III/IV, False for a recognized early stage, else None.

    `Unknown` is a selectable value and the column is free text. An
    unrecognized stage must not be read as early, which would understate the
    score.
    """
    text = str(stage or '').upper().replace('STAGE ', '').strip()
    if not text:
        return None
    if text in _STAGE_EARLY:
        return False
    if re.fullmatch(r'(III|IV)[ABC]?', text):
        return True
    if re.fullmatch(r'[34][ABC]?', text):
        return True
    return None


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
    age = _current_age(record)
    stage = _stage_factor(getattr(record, 'stage', None))
    hemoglobin = getattr(record, 'hemoglobin_g_dl', None)
    nodal = getattr(record, 'number_of_nodal_sites', None)
    ldh = _ldh_value(record)
    uln = getattr(record, 'ldh_upper_limit_normal', None)
    if (
        age is None
        or stage is None
        or hemoglobin is None
        or nodal is None
        or ldh is None
        or uln is None
        or uln <= 0
    ):
        return None
    factors = (
        age > 60,
        stage,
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
