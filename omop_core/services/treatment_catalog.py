"""Treatment choices copied from cancerbot's disease-specific value options.

The migration seeds TherapyOutcome; defaults also make newly provisioned/test
installations usable before the vocabulary data has been loaded.

Minimal Response (MR) is an IMWG category for multiple myeloma only (CancerBot
#6150, PROMOP #6284): MM gets it, while FL/CLL/MCL/BC/DLBCL and unknown
diseases fall back to the pre-#6150 seven-outcome catalog without MR.
"""
from django.db import DatabaseError
from django.db.models import Q

OUTCOMES = [
    ('CR', 'Complete Response', 'Complete Response (CR)'),
    ('sCR', 'Stringent Complete Response', 'Stringent Complete Response (sCR)'),
    ('VGPR', 'Very Good Partial Response', 'Very Good Partial Response (VGPR)'),
    ('PR', 'Partial Response', 'Partial Response (PR)'),
    ('MR', 'Minimal Response', 'Minimal Response (MR)'),
    ('SD', 'Stable Disease', 'Stable Disease (SD)'),
    ('PD', 'Progressive Disease', 'Progressive Disease (PD)'),
]
# Retired by cancerbot-org/cancerbot#6151: MRD is a separate per-line status,
# not a treatment response. Old catalog rows stay readable only as legacy
# outcome data; neither the catalog API nor new writes offer them.
RETIRED_OUTCOME_CODES = frozenset({'MRD'})
MM_ONLY_OUTCOMES = frozenset({'MR'})
BC_OUTCOMES = frozenset({'CR', 'PR', 'SD', 'PD'})
REFRACTORY_STATUSES = ['Unknown', 'Not Refractory', 'Primary Refractory', 'Secondary Refractory']
# Retired by cancerbot-org/cancerbot#6152: Multi-Refractory describes a
# different aspect of the disease, not an exclusive overall status. Stored
# legacy values stay readable and match as refractory downstream, but new
# writes must not introduce them. An unchanged stored legacy value may
# round-trip in a whole-record save (cancerbot-org/cancerbot#6278).
RETIRED_REFRACTORY_STATUSES = frozenset({'Multi-Refractory', 'multiRefractory'})
#: Record inputs the refractory-status formula reads; a change to one of these
#: makes an echoed legacy display recalculate instead of staying preserved.
REFRACTORY_STATUS_INPUT_FIELDS = frozenset({
    'first_line_therapy', 'first_line_outcome', 'first_line_mrd_status',
    'second_line_therapy', 'second_line_outcome', 'second_line_mrd_status',
    'later_therapy', 'later_outcome', 'later_mrd_status', 'therapy_lines_count',
})
REFRACTORY_STATUS_RETIRED_ERROR = (
    'Multi-Refractory is no longer a supported treatment refractory status. '
    'Use Not Refractory, Primary Refractory, or Secondary Refractory.'
)
REFRACTORY_STATUS_INVALID_ERROR = 'Select a recognized refractory status.'


def is_retired_refractory_status(value):
    """Whether ``value`` is the retired legacy Multi-Refractory spelling."""
    return isinstance(value, str) and value in RETIRED_REFRACTORY_STATUSES


def refractory_status_error(value, stored_value=None):
    """Return an error message for a refractory-status write, or ``None``.

    ``stored_value`` is the value already on the record. The exact retired legacy
    value may round-trip unchanged so existing overrides stay readable; any new
    or changed value must be one of :data:`REFRACTORY_STATUSES`.
    """
    if value in (None, ''):
        return None
    if value in REFRACTORY_STATUSES:
        return None
    if is_retired_refractory_status(value):
        if stored_value == value:
            return None
        return REFRACTORY_STATUS_RETIRED_ERROR
    return REFRACTORY_STATUS_INVALID_ERROR


_CATEGORY_TO_NCI = {
    'BC': 'C9335', 'MM': 'C3242', 'FL': 'C3209',
    'CLL': 'C2987', 'MCL': 'MCL', 'Other': '',
}


def disease_code(value):
    text = (value or '').strip().lower()
    normalized = text.replace('-', ' ').replace('_', ' ')
    for keys, code in [
        (('c9335', 'bc', 'breast'), 'C9335'),
        (('c3242', 'mm', 'myeloma'), 'C3242'),
        (('c3209', 'fl', 'follicular'), 'C3209'),
        (('c2987', 'cll', 'chronic lymph'), 'C2987'),
        (('mcl', 'mantle'), 'MCL'),
        (('dlbcl', 'diffuse large'), 'DLBCL'),
    ]:
        if any(normalized == key or (len(key) > 3 and key in normalized)
               for key in keys):
            return code
    # Fallback: consult the DiseaseCategoryMapping table
    try:
        from omop_core.models import DiseaseCategoryMapping
        row = DiseaseCategoryMapping.objects.filter(
            disease_name__iexact=(value or '').strip(),
        ).values_list('category', flat=True).first()
        if row:
            nci = _CATEGORY_TO_NCI.get(row)
            if nci:
                return nci
    except DatabaseError:
        pass  # Table may not exist during early migrations
    return value or ''


DISEASE_TITLES = {
    'C3242': 'Multiple Myeloma', 'C3209': 'Follicular Lymphoma',
    'C9335': 'Breast Cancer', 'C2987': 'Chronic Lymphocytic Leukemia',
    'MCL': 'Mantle Cell Lymphoma', 'DLBCL': 'Diffuse Large B-Cell Lymphoma',
}


def disease_filter(value, relation='disease'):
    """Match canonical codes and existing vocabulary rows kept under legacy codes."""
    code = disease_code(value)
    query = Q(**{relation + '__code__iexact': code})
    if code in DISEASE_TITLES:
        query |= Q(**{relation + '__title__iexact': DISEASE_TITLES[code]})
    return query


def outcomes_for_disease(value):
    from omop_core.models import TherapyOutcome
    code = disease_code(value)
    rows = (
        TherapyOutcome.objects
        .filter(disease_filter(code, 'diseases') | Q(diseases__isnull=True))
        .exclude(code__in=RETIRED_OUTCOME_CODES)
        .distinct()
    )
    if rows.exists():
        return [{'code': row.code, 'value': row.value, 'label': row.title} for row in rows]
    return [
        {'code': key, 'value': value, 'label': label}
        for key, value, label in OUTCOMES
        if (code != 'C9335' or key in BC_OUTCOMES)
        and (code == 'C3242' or key not in MM_ONLY_OUTCOMES)
    ]
