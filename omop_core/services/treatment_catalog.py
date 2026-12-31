"""Treatment choices copied from cancerbot's disease-specific value options.

The migration seeds TherapyOutcome; defaults also make newly provisioned/test
installations usable before the vocabulary data has been loaded.

A disease is resolved exactly (#3098): by a legacy category/title spelling the
six catalog-backed diseases have always used, by an exact ``Disease`` row's
code or title, or by one of the reviewed per-name diagnosis targets in
``docs/disease_taxonomy_crosswalk.csv``. There is no substring match and the
legacy ``DiseaseCategoryMapping`` table is never an identity source: a name
promotes only when the crosswalk gives it a diagnosis target. ``Smoldering
Multiple Myeloma``, ``Follicular Large B-Cell Lymphoma``, ``Plasma Cell
Leukemia`` and the other split diagnoses resolve only to their own code, never
to the parent's catalog, outcomes or trial key.

Minimal Response (MR) is an IMWG category for multiple myeloma only (CancerBot
#6150, PROMOP #6284): MM gets it, while FL/CLL/MCL/BC/DLBCL and unknown
diseases fall back to the pre-#6150 seven-outcome catalog without MR.
"""
from django.db import DatabaseError
from django.db.models import Q

from omop_core.services.disease_taxonomy import target_disease_code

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




DISEASE_TITLES = {
    'C3242': 'Multiple Myeloma', 'C3209': 'Follicular Lymphoma',
    'C9335': 'Breast Cancer', 'C2987': 'Chronic Lymphocytic Leukemia',
    'MCL': 'Mantle Cell Lymphoma', 'DLBCL': 'Diffuse Large B-Cell Lymphoma',
}

#: Diseases whose catalog the default seed has always supplied, and which stay
#: supported even on an installation that has not run the ``Disease`` seed.
SUPPORTED_DISEASE_CODES = frozenset(DISEASE_TITLES)

#: Exact spellings accepted for a disease. A legacy category code is a spelling
#: of its one disease, not a cohort: ``MM`` names Multiple Myeloma, while a
#: historical cohort named by ``DiseaseCategoryMapping`` is a filter concern.
#: Nothing here matches a longer diagnosis by substring.
_ALIASES = {
    'c9335': 'C9335',
    'bc': 'C9335', 'breast': 'C9335', 'breast cancer': 'C9335',
    'c3242': 'C3242',
    'mm': 'C3242', 'myeloma': 'C3242', 'multiple myeloma': 'C3242',
    'multiple myeloma (disorder)': 'C3242',
    'c3209': 'C3209',
    'fl': 'C3209', 'follicular lymphoma': 'C3209',
    'follicular lymphoma (disorder)': 'C3209',
    'c2987': 'C2987',
    'cll': 'C2987', 'chronic lymphocytic leukemia': 'C2987',
    'chronic lymphocytic leukaemia': 'C2987',
    'chronic lymphocytic leukemia (disorder)': 'C2987',
    'chronic lymphocytic leukaemia (disorder)': 'C2987',
    'mcl': 'MCL', 'mantle cell lymphoma': 'MCL',
    'dlbcl': 'DLBCL', 'diffuse large b-cell lymphoma': 'DLBCL',
    'other': 'Other',
    # The canonical slugs derivation stores in PatientRecord.disease_slug; the
    # therapy-line writer accepts a disease name or slug (#3098).
    'multiple-myeloma': 'C3242',
    'follicular-lymphoma': 'C3209',
    'breast-cancer': 'C9335',
    'chronic-lymphocytic-leukemia': 'C2987',
    'mantle-cell-lymphoma': 'MCL',
    'diffuse-large-b-cell-lymphoma': 'DLBCL',
}


def _normalise(value):
    return ' '.join(str(value or '').strip().casefold().split())


def disease_row(value):
    """The ``Disease`` row an exact code or title names, else ``None`` (#3098).

    Read only when the value is not one of the legacy spellings above, so the
    six catalog-backed diseases keep working before a ``Disease`` seed runs.
    """
    text = str(value or '').strip()
    if not text:
        return None
    from omop_core.models import Disease
    return (
        Disease.objects
        .filter(Q(code__iexact=text) | Q(title__iexact=text))
        .order_by('code')
        .first()
    )


def _disease_row_by_slug(value):
    """An installed ``Disease`` row whose canonical slug names this value."""
    from omop_core.models import Disease
    from omop_core.services.patient_record_service import _disease_name_to_slug

    slug = str(value or '').strip().casefold()
    if not slug or '-' not in slug:
        return None
    for row in Disease.objects.only('code', 'title').order_by('code'):
        if _disease_name_to_slug(row.title or '') == slug:
            return row
    return None


def _resolve(value):
    """``(code, row)`` for a value: exact row, alias or reviewed target."""
    text = _normalise(value)
    if text in _ALIASES:
        return _ALIASES[text], None
    try:
        row = disease_row(value)
    except DatabaseError:
        row = None  # Table may not exist during early migrations
    if row is not None:
        return row.code, row
    target_code = target_disease_code(value)
    if target_code:
        return target_code, None
    try:
        row = _disease_row_by_slug(value)
    except DatabaseError:
        row = None
    if row is not None:
        return row.code, row
    return value or '', None


def disease_code(value):
    """The catalog code a value names exactly, else the value itself.

    A value that names no disease is returned unchanged, as before, so a
    caller can tell "no row matched" (the filter then matches nothing) from a
    resolved code. It is never promoted to a parent category.
    """
    return _resolve(value)[0]


def catalog_code(value):
    """The catalog code the value names, or ``None`` (#3098).

    The six legacy diseases are supported by contract. Every other ``Disease``
    row is supported once a ``DiseaseTherapyRegimen`` or ``TherapyOutcome``
    link exists; a row with no link is an explicitly unsupported diagnosis, not
    a parent's catalog. ``Other`` and an absent disease have no code.
    """
    if _normalise(value) in ('', 'other'):
        return None
    code, row = _resolve(value)
    if code in SUPPORTED_DISEASE_CODES:
        return code
    if row is None and code != (value or ''):
        try:
            row = disease_row(code)
        except DatabaseError:
            row = None
    if row is None:
        return None
    from omop_core.models import DiseaseTherapyRegimen, TherapyOutcome
    if (DiseaseTherapyRegimen.objects.filter(disease=row).exists()
            or TherapyOutcome.objects.filter(diseases=row).exists()):
        return row.code
    return None


def catalog_supported(value):
    """Whether the value names a diagnosis with a therapy/outcome catalog."""
    return catalog_code(value) is not None


def _filter_for_code(code, relation):
    query = Q(**{relation + '__code__iexact': code})
    if code in DISEASE_TITLES:
        query |= Q(**{relation + '__title__iexact': DISEASE_TITLES[code]})
    return query


def disease_filter(value, relation='disease'):
    """Match a disease by its exact code or title; never by a parent category.

    ``DiseaseCategoryMapping`` is deliberately not consulted: it maps a subtype
    to a category, and using it here made SMM/PCL/FLBCL inherit MM/FL (#3098).
    """
    return _filter_for_code(disease_code(value), relation)


def outcomes_for_disease(value):
    """The response-assessment choices for the disease, or ``[]`` (#3098).

    An unsupported diagnosis gets an explicit empty answer; it does not fall
    back to a parent's catalog or to the unscoped defaults. The defaults are
    still returned for a supported disease whose installation has not seeded
    its rows yet, and for an absent disease (a line may be authored before the
    record names one).
    """
    normalised = _normalise(value)
    code = catalog_code(value)
    if code is None and normalised not in ('', 'other'):
        return []
    from omop_core.models import TherapyOutcome
    rows = (
        TherapyOutcome.objects
        .filter(
            _filter_for_code(code or disease_code(value), 'diseases')
            | Q(diseases__isnull=True)
        )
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
