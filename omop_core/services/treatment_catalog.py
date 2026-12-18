"""Treatment choices copied from cancerbot's disease-specific value options.

The migration seeds TherapyOutcome; defaults also make newly provisioned/test
installations usable before the vocabulary data has been loaded.

A disease is resolved exactly (#3098): by a legacy category/title spelling the
six catalog-backed diseases have always used, by a safe legacy category
spelling (BC/MCL/DLBCL), or by a ``Disease`` row's code or title. There is no substring match and no promotion of a subtype through the
legacy ``DiseaseCategoryMapping`` category. ``Smoldering Multiple Myeloma``,
``Follicular Large B-Cell Lymphoma`` and ``Plasma Cell Leukemia`` are their own
diagnoses; they must not inherit the MM or FL catalog, outcomes or trial key.
"""
from django.db import DatabaseError
from django.db.models import Q

from omop_core.services.disease_taxonomy import UNSAFE_CATEGORY_PROMOTIONS

OUTCOMES = [
    ('CR', 'Complete Response', 'Complete Response (CR)'),
    ('sCR', 'Stringent Complete Response', 'Stringent Complete Response (sCR)'),
    ('VGPR', 'Very Good Partial Response', 'Very Good Partial Response (VGPR)'),
    ('PR', 'Partial Response', 'Partial Response (PR)'),
    ('MRD', 'Minimal Residual Disease Negativity', 'Minimal Residual Disease (MRD) Negativity'),
    ('SD', 'Stable Disease', 'Stable Disease (SD)'),
    ('PD', 'Progressive Disease', 'Progressive Disease (PD)'),
]
REFRACTORY_STATUSES = ['Unknown', 'Not Refractory', 'Primary Refractory', 'Secondary Refractory', 'Multi-Refractory']



_CATEGORY_TO_NCI = {
    'BC': 'C9335', 'MM': 'C3242', 'FL': 'C3209',
    'CLL': 'C2987', 'MCL': 'MCL', 'DLBCL': 'DLBCL', 'Other': '',
}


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


def disease_code(value):
    """The catalog code a value names exactly, else the value itself.

    A value that names no disease is returned unchanged, as before, so a
    caller can tell "no row matched" (the filter then matches nothing) from a
    resolved code. It is never promoted to a parent category.
    """
    text = _normalise(value)
    if text in _ALIASES:
        return _ALIASES[text]
    row = disease_row(value)
    if row is not None:
        return row.code
    # A legacy spelling the DiseaseCategoryMapping files under a category that
    # is still one disease (BC, MCL, DLBCL) resolves through that category.
    # MM/FL/CLL now hold subtypes, so a name mapped there must not inherit the
    # parent (#3098). An installation's own category has no catalog code here
    # yet; it stays unsupported until Phase 2/5 gives it one.
    try:
        from omop_core.models import DiseaseCategoryMapping
        category = (
            DiseaseCategoryMapping.objects
            .filter(disease_name__iexact=str(value or '').strip())
            .values_list('category', flat=True)
            .first()
        )
        if category and category not in UNSAFE_CATEGORY_PROMOTIONS:
            code = _CATEGORY_TO_NCI.get(category)
            if code:
                return code
            # An installation's own category may be a Disease row itself.
            row = disease_row(category)
            if row is not None:
                return row.code
    except DatabaseError:
        pass  # Table may not exist during early migrations
    return value or ''


def catalog_code(value):
    """The catalog code the value names, or ``None`` (#3098).

    The six legacy diseases are supported by contract. Every other ``Disease``
    row is supported once a ``DiseaseTherapyRegimen`` link exists; a row with no
    link is an explicitly unsupported diagnosis, not a parent's catalog.
    ``Other`` and an absent disease have no code.
    """
    if _normalise(value) in ('', 'other'):
        return None
    code = disease_code(value)
    if code in SUPPORTED_DISEASE_CODES:
        return code
    row = disease_row(value)
    if row is None:
        return None
    from omop_core.models import DiseaseTherapyRegimen, TherapyOutcome
    if (DiseaseTherapyRegimen.objects.filter(disease=row).exists()
            or TherapyOutcome.objects.filter(diseases=row).exists()):
        return code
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
    rows = TherapyOutcome.objects.filter(
        _filter_for_code(code or disease_code(value), 'diseases')
        | Q(diseases__isnull=True),
    ).distinct()
    if rows.exists():
        return [{'code': row.code, 'value': row.value, 'label': row.title} for row in rows]
    return [
        {'code': key, 'value': value, 'label': label}
        for key, value, label in OUTCOMES
        if code != 'C9335' or key in {'CR', 'PR', 'SD', 'PD'}
    ]
