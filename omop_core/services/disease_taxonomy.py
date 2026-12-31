"""Reviewed Phase 2 disease taxonomy and crosswalk resolution (#3097/#2968).

The checked-in reviewed crosswalk (`docs/disease_taxonomy_crosswalk.csv`) and
code allocation (`docs/disease_taxonomy_codes.csv`) are mirrored into
`omop_core/data/disease_taxonomy_v1.json` for runtime lookups. The data
migration carries its own frozen copy; tests keep the three in sync.

Resolution is exact and namespace-aware:

* ``diagnosis`` aliases are reviewed diagnosis spellings, ``dx-*`` keys and
  approved acronyms. Context-only, other and needs-review rows are never
  diagnosis aliases.
* ``terminology`` aliases are valid clinical terminology codes. Legacy internal
  codes kept for migration compatibility (C2987, C4872, C5105) are not seeded
  or accepted as clinical terminology mappings.
* An unknown diagnosis is not dropped: callers preserve the original string
  and treat it as the ``Other`` fallback. Installation categories (PC, LEU)
  remain supported through their category rows.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from omop_core.models import normalize_disease_alias

OTHER_DISEASE_CODE = 'other'
OTHER_DISPOSITION = 'other'
CONTEXT_ONLY = 'context_only'
NEEDS_REVIEW = 'needs_review'
DIAGNOSIS = 'diagnosis'
DIAGNOSIS_NAMESPACE = 'diagnosis'
TERMINOLOGY_NAMESPACE = 'terminology'
CROSSWALK_PROVENANCE = 'crosswalk-3097-v1'


@lru_cache(maxsize=1)
def taxonomy_data() -> dict:
    path = Path(__file__).resolve().parent.parent / 'data/disease_taxonomy_v1.json'
    return json.loads(path.read_text())


def normalize_name(value) -> str:
    return normalize_disease_alias(value)


def diseases() -> list[dict]:
    return taxonomy_data()['diseases']


def disease_metadata(taxonomy_code: str) -> dict | None:
    if not taxonomy_code:
        return None
    return next((row for row in diseases() if row.get('taxonomy_code') == taxonomy_code), None)


def disease_metadata_by_code(code: str) -> dict | None:
    return next((row for row in diseases() if row.get('code') == code), None)


def taxonomy_codes() -> list[str]:
    return [row['taxonomy_code'] for row in diseases() if row.get('taxonomy_code')]


def diagnosis_aliases() -> list[dict]:
    return taxonomy_data()['diagnosis_aliases']


def terminology_aliases() -> dict[str, str]:
    return taxonomy_data()['terminology_aliases']


def source_row(value) -> dict | None:
    normalized = normalize_name(value)
    return next((row for row in taxonomy_data()['sources']
                 if row['normalized'] == normalized), None)


def _canonical_disease(value) -> dict | None:
    normalized = normalize_name(value)
    if not normalized:
        return None
    return next(
        (meta for meta in diseases()
         if normalize_name(meta.get('display_title')) == normalized
         or normalize_name(meta.get('stored_title')) == normalized),
        None,
    )


def disposition(value) -> str:
    """Reviewed disposition for a name/code; unknown values fall back to other."""
    row = source_row(value)
    if row is not None:
        return row['disposition']
    meta = _canonical_disease(value)
    if meta is not None and meta.get('taxonomy_code'):
        return DIAGNOSIS
    normalized = normalize_name(value)
    if any((alias.get('normalized') or normalize_name(alias['name'])) == normalized
           for alias in diagnosis_aliases()):
        return DIAGNOSIS
    return OTHER_DISPOSITION


def target_taxonomy_code(value) -> str | None:
    row = source_row(value)
    if row is not None:
        return row.get('target_code') or None
    meta = _canonical_disease(value)
    if meta is not None and meta.get('taxonomy_code'):
        return meta['taxonomy_code']
    normalized = normalize_name(value)
    for alias in diagnosis_aliases():
        if normalize_name(alias['name']) == normalized:
            return alias['target']
    return None


def fallback_target(value) -> str | None:
    """Context-only rows that may establish a disease when explicitly supported."""
    row = source_row(value)
    if row is None or row['disposition'] != CONTEXT_ONLY:
        return None
    return row.get('fallback_target') or None


def installation_category(value) -> str | None:
    row = source_row(value)
    if row is None:
        return None
    return row.get('installation_category') or None


def resolve_alias(value, namespace: str = DIAGNOSIS_NAMESPACE):
    """Resolve a DiseaseAlias row by namespace and normalized name."""
    from omop_core.models import DiseaseAlias

    normalized = normalize_name(value)
    if not normalized:
        return None
    alias = (DiseaseAlias.objects.filter(namespace=namespace, normalized_name=normalized)
             .select_related('disease').first())
    return alias.disease if alias else None


def resolve_diagnosis(value):
    """Resolve an approved diagnosis to its Disease, or None.

    Exact ``dx-*`` codes win, then seeded diagnosis aliases, then an exact
    Disease code/title for legacy compatibility. Context-only, other,
    needs-review and unknown names return None so the caller preserves the
    original diagnosis and does not invent a disease.
    """
    from omop_core.models import Disease

    text = str(value or '').strip()
    if not text:
        return None
    normalized = normalize_name(text)
    if normalized.startswith('dx-'):
        row = Disease.objects.filter(taxonomy_code=normalized).first()
        if row is not None:
            return row
    row = resolve_alias(text, DIAGNOSIS_NAMESPACE)
    if row is not None:
        return row
    # Reviewed canonical display/stored titles (and the five unchanged titles)
    # resolve even when they are not a source spelling in the crosswalk.
    meta = _canonical_disease(text)
    if meta is not None and meta.get('taxonomy_code'):
        return Disease.objects.filter(taxonomy_code=meta['taxonomy_code']).first()
    if disposition(text) in (CONTEXT_ONLY, NEEDS_REVIEW):
        return None
    if disposition(text) == OTHER_DISPOSITION and source_row(text) is not None:
        return None
    # Legacy compatibility: exact stored code or title.
    legacy = Disease.objects.filter(code__iexact=text).first()
    if legacy is None:
        legacy = Disease.objects.filter(title__iexact=text).first()
    if legacy is not None and legacy.code != OTHER_DISEASE_CODE:
        return legacy
    return None


def resolve_terminology_code(value):
    """Resolve a clinically valid terminology code; legacy wrong codes are rejected."""
    text = str(value or '').strip()
    if not text:
        return None
    return resolve_alias(text, TERMINOLOGY_NAMESPACE)


def valid_clinical_codes() -> set[str]:
    return set(terminology_aliases())


def seed() -> None:
    """Write the Phase 2 taxonomy for test databases built without migrations.

    The migrations carry their own frozen copy; production and CI fresh-migrate
    use those. Pytest runs with ``--no-migrations``, so this mirrors the seed
    idempotently for tests that need the reviewed taxonomy.
    """
    from omop_core.models import Disease, DiseaseAlias, DiseaseCategoryChoice

    data = taxonomy_data()
    for code, meta in {**data['legacy_categories'], **data['categories']}.items():
        DiseaseCategoryChoice.objects.get_or_create(
            code=code,
            defaults={
                'label': meta['label'],
                'selectable': meta['selectable'],
                'published': meta['published'],
            },
        )
    for meta in data['diseases']:
        disease, _ = Disease.objects.get_or_create(
            code=meta['code'],
            defaults={'title': meta['stored_title']},
        )
        disease.taxonomy_code = meta['taxonomy_code']
        disease.category = (DiseaseCategoryChoice.objects.filter(
            code=meta['category']).first() if meta['category'] else None)
        disease.acronym = meta['acronym']
        disease.active = False
        disease.source_name = meta['source_name']
        disease.source_url = meta['source_url']
        disease.save()
    diseases_by_taxonomy = {
        row.taxonomy_code: row
        for row in Disease.objects.exclude(taxonomy_code__isnull=True)
    }
    by_code = {row.code: row for row in Disease.objects.all()}

    def add(namespace, name, disease):
        normalized = normalize_name(name)
        DiseaseAlias.objects.get_or_create(
            namespace=namespace,
            normalized_name=normalized,
            defaults={
                'name': name,
                'disease': disease,
                'provenance': CROSSWALK_PROVENANCE,
            },
        )

    for item in data['diagnosis_aliases']:
        disease = diseases_by_taxonomy.get(item['target'])
        if disease is not None:
            add(DIAGNOSIS_NAMESPACE, item['name'], disease)
    for code, target_code in data['terminology_aliases'].items():
        disease = by_code.get(target_code)
        if disease is not None:
            add(TERMINOLOGY_NAMESPACE, code, disease)
