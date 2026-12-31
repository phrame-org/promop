"""Seed the reviewed Phase 2 disease taxonomy (#3097/#2968).

Additive and idempotent. Existing Disease PKs/codes/titles, therapy-regimen FKs
and TherapyOutcome M2Ms are preserved; only the new taxonomy columns, source
provenance for the reviewed legacy codes, the four new categories and the
reviewed aliases are written. Patient records, DiseaseCategoryMapping rows and
field scopes are not modified (Phase 4/6/7 own those changes).

The reviewed ``source_name``/``source_url`` updates on the nine pre-existing
Disease rows are informational provenance and are not reverted by ``unseed``.
"""
import logging

from django.db import migrations

from omop_core.migrations._disease_taxonomy_phase2 import (
    CATEGORIES,
    DIAGNOSIS_ALIASES,
    DISEASES,
    TERMINOLOGY_ALIASES,
)

logger = logging.getLogger(__name__)

PROVENANCE = 'crosswalk-3097-v1'
OTHER_CODE = 'other'


def _normalize(value):
    return ' '.join(str(value or '').strip().casefold().split())


def _category_has_external_refs(apps, db_alias, category, reviewed_codes):
    """True when installation data outside the reviewed seed uses a category."""
    CategoryMapping = apps.get_model('omop_core', 'DiseaseCategoryMapping')
    Membership = apps.get_model('omop_core', 'FieldDiseaseMembership')
    ChoiceDisease = apps.get_model('omop_core', 'FieldChoiceDisease')
    Disease = apps.get_model('omop_core', 'Disease')
    if CategoryMapping.objects.using(db_alias).filter(category=category.code).exists():
        return True
    if Membership.objects.using(db_alias).filter(disease=category.code).exists():
        return True
    if ChoiceDisease.objects.using(db_alias).filter(disease=category.code).exists():
        return True
    return (
        Disease.objects.using(db_alias)
        .filter(category_id=category.id)
        .exclude(code__in=reviewed_codes)
        .exists()
    )


def seed(apps, schema_editor):
    db_alias = schema_editor.connection.alias
    Category = apps.get_model('omop_core', 'DiseaseCategoryChoice')
    Disease = apps.get_model('omop_core', 'Disease')
    Alias = apps.get_model('omop_core', 'DiseaseAlias')

    reviewed_codes = {meta['code'] for meta in DISEASES}
    taxonomy_to_code = {
        meta['taxonomy_code']: meta['code']
        for meta in DISEASES if meta.get('taxonomy_code')
    }
    identity_owners = {}

    def register_identity(name, owner_code):
        normalized = _normalize(name)
        if normalized:
            identity_owners.setdefault(normalized, set()).add(owner_code)

    for meta in DISEASES:
        for name in (meta['code'], meta['stored_title'], meta.get('display_title')):
            register_identity(name, meta['code'])
    for item in DIAGNOSIS_ALIASES:
        owner = taxonomy_to_code.get(item['target'])
        if owner:
            register_identity(item['name'], owner)
    for code, target_code in TERMINOLOGY_ALIASES.items():
        register_identity(code, target_code)

    installed = list(Disease.objects.using(db_alias).all())
    # Pre-flight identity gate: no installed code or title may collide with any
    # reviewed alias/display title owned by a different Disease (for example an
    # installation row titled "Chronic Lymphocytic Leukemia" beside C2987/CLL).
    for row in installed:
        for value in (row.code, row.title):
            owners = identity_owners.get(_normalize(value))
            if owners and any(owner != row.code for owner in owners):
                raise RuntimeError(
                    'Disease taxonomy pre-flight collision: installed %s/%r '
                    'collides with reviewed identity %s'
                    % (row.code, row.title, sorted(owners))
                )

    # Pre-flight collision gate: the reviewed allocation may only match the
    # nine verified existing rows by exact code and stored title. Any
    # case-insensitive or cross-column collision with another installed row
    # is an incompatible installation identity and must stop before writes.
    for meta in DISEASES:
        code, title = meta['code'], meta['stored_title']
        for row in installed:
            same_code = row.code.casefold() == code.casefold()
            same_title = row.title.casefold() == title.casefold()
            code_is_title = row.title.casefold() == code.casefold()
            title_is_code = row.code.casefold() == title.casefold()
            exact = row.code == code and row.title == title
            verified_existing = exact and meta['existing']
            provenance_replay = (
                exact
                and not meta['existing']
                and meta.get('taxonomy_code')
                and (row.source_name or '') == (meta['source_name'] or '')
                and (row.source_url or '') == (meta['source_url'] or '')
            )
            replay = exact and meta.get('taxonomy_code') and (
                row.taxonomy_code == meta['taxonomy_code'] or provenance_replay
            )
            if (same_code or same_title or code_is_title or title_is_code) and not (
                verified_existing or replay
            ):
                raise RuntimeError(
                    'Disease taxonomy pre-flight collision: proposed %s/%r '
                    'matches installed %s/%r'
                    % (code, title, row.code, row.title)
                )

    # Category identity gate: a pre-existing category with a reviewed code
    # must carry the reviewed label and visibility. A visible remnant of a
    # rollback is accepted only when all four reviewed categories are present
    # and no installation rows depend on it; a pre-existing installation
    # category is never silently hidden or attached to the taxonomy.
    installed_categories = {
        row.code: row for row in Category.objects.using(db_alias).all()
    }
    all_reviewed_categories = all(code in installed_categories for code in CATEGORIES)
    for code, meta in CATEGORIES.items():
        existing_category = installed_categories.get(code)
        if existing_category is None:
            continue
        if existing_category.label != meta['label']:
            raise RuntimeError(
                'Disease taxonomy pre-flight category collision: %s is %r, reviewed %r'
                % (code, existing_category.label, meta['label'])
            )
        flags_match = (
            existing_category.selectable == meta['selectable']
            and existing_category.published == meta['published']
        )
        if not flags_match and (
            not all_reviewed_categories
            or _category_has_external_refs(apps, db_alias, existing_category, reviewed_codes)
        ):
            raise RuntimeError(
                'Disease taxonomy pre-flight category collision: %s is already '
                'installed with different visibility' % code
            )

    # Four new categories are seeded hidden. Pre-existing rows (BC/MM/FL/CLL/
    # MCL/DLBCL/Other and installation categories PC/LEU) keep their visible
    # state from the column default (True).
    for code, meta in CATEGORIES.items():
        category, created = Category.objects.using(db_alias).get_or_create(
            code=code,
            defaults={
                'label': meta['label'],
                'selectable': meta['selectable'],
                'published': meta['published'],
            },
        )
        if not created and (category.selectable != meta['selectable']
                            or category.published != meta['published']):
            # After a schema rollback/reapply the columns return with their
            # defaults (True); the reviewed Phase 2 categories stay hidden.
            category.selectable = meta['selectable']
            category.published = meta['published']
            category.save(using=db_alias, update_fields=['selectable', 'published'])

    categories = {
        row.code: row for row in Category.objects.using(db_alias).all()
    }

    by_code = {}
    for meta in DISEASES:
        code = meta['code']
        title = meta['stored_title']
        existing = Disease.objects.using(db_alias).filter(code=code).first()
        if existing is None:
            title_collision = Disease.objects.using(db_alias).filter(title__iexact=title).first()
            if title_collision is not None and title_collision.code != code:
                logger.warning(
                    'Disease taxonomy seed skipped %s: title %r already belongs to code %s',
                    code, title, title_collision.code,
                )
                continue
            existing = Disease.objects.using(db_alias).create(
                code=code, title=title,
            )
        values = {
            'taxonomy_code': meta['taxonomy_code'],
            'category_id': categories[meta['category']].id if meta['category'] else None,
            'acronym': meta['acronym'],
            'active': False,
            'source_name': meta['source_name'],
            'source_url': meta['source_url'],
        }
        for field, value in values.items():
            setattr(existing, field, value)
        existing.save(using=db_alias)
        by_code[code] = existing

    diseases_by_taxonomy = {
        row.taxonomy_code: row
        for row in Disease.objects.using(db_alias).exclude(taxonomy_code__isnull=True)
    }

    def add_alias(namespace, name, disease):
        normalized = ' '.join(str(name or '').strip().casefold().split())
        existing = Alias.objects.using(db_alias).filter(
            namespace=namespace, normalized_name=normalized,
        ).first()
        if existing is not None:
            if existing.disease_id != disease.id:
                logger.warning(
                    'DiseaseAlias collision: %s/%r points to %s, expected %s',
                    namespace, name, existing.disease_id, disease.id,
                )
            return
        Alias.objects.using(db_alias).create(
            namespace=namespace,
            name=name,
            normalized_name=normalized,
            disease=disease,
            provenance=PROVENANCE,
        )

    for item in DIAGNOSIS_ALIASES:
        disease = diseases_by_taxonomy.get(item['target'])
        if disease is None:
            logger.warning('DiseaseAlias skipped %r: target %s missing', item['name'], item['target'])
            continue
        add_alias('diagnosis', item['name'], disease)

    for code, target_code in TERMINOLOGY_ALIASES.items():
        disease = by_code.get(target_code)
        if disease is None:
            logger.warning('Terminology alias %s skipped: disease %s missing', code, target_code)
            continue
        add_alias('terminology', code, disease)


def unseed(apps, schema_editor):
    """Remove migration-owned aliases and unreferenced newly seeded rows.

    Pre-existing rows (including the three legacy codes) and installation-owned
    rows are never deleted. Rows this migration added for the 19 new taxonomy
    diseases are removed only when no regimen/outcome references them and they
    still carry the seeded code, title and taxonomy code; a referenced row is
    kept so a rollback cannot lose therapy links. The four seeded categories
    are removed when no installation data depends on them, so a full rollback
    returns to the previous release's category set.
    """
    db_alias = schema_editor.connection.alias
    Alias = apps.get_model('omop_core', 'DiseaseAlias')
    Category = apps.get_model('omop_core', 'DiseaseCategoryChoice')
    Disease = apps.get_model('omop_core', 'Disease')
    RegimenLink = apps.get_model('omop_core', 'DiseaseTherapyRegimen')
    Outcome = apps.get_model('omop_core', 'TherapyOutcome')

    Alias.objects.using(db_alias).filter(provenance=PROVENANCE).delete()

    for meta in DISEASES:
        if meta['existing']:
            continue
        row = Disease.objects.using(db_alias).filter(
            code=meta['code'], title=meta['stored_title'],
            taxonomy_code=meta['taxonomy_code'],
        ).first()
        if row is None:
            continue
        in_regimen = RegimenLink.objects.using(db_alias).filter(disease=row).exists()
        in_outcome = Outcome.objects.using(db_alias).filter(diseases=row).exists()
        if in_regimen or in_outcome:
            continue
        row.delete()

    reviewed_codes = {meta['code'] for meta in DISEASES}
    for code in CATEGORIES:
        category = Category.objects.using(db_alias).filter(code=code).first()
        if category is None:
            continue
        if _category_has_external_refs(apps, db_alias, category, reviewed_codes):
            logger.warning(
                'Disease taxonomy rollback kept category %s: installation rows reference it',
                code,
            )
            continue
        Disease.objects.using(db_alias).filter(
            category_id=category.id, code__in=reviewed_codes,
        ).update(category=None)
        category.delete(using=db_alias)


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0435_disease_taxonomy_phase2'),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
