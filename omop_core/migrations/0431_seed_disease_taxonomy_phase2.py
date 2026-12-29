"""Seed the reviewed Phase 2 disease taxonomy (#3097/#2968).

Additive and idempotent. Existing Disease PKs/codes/titles, therapy-regimen FKs
and TherapyOutcome M2Ms are preserved; only the new taxonomy columns, source
provenance for the reviewed legacy codes, the four new categories and the
reviewed aliases are written. Patient records, DiseaseCategoryMapping rows and
field scopes are not modified (Phase 4/6/7 own those changes).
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
LEGACY_CODES = frozenset({'C4872', 'C5105', 'other'})


def seed(apps, schema_editor):
    db_alias = schema_editor.connection.alias
    Category = apps.get_model('omop_core', 'DiseaseCategoryChoice')
    Disease = apps.get_model('omop_core', 'Disease')
    Alias = apps.get_model('omop_core', 'DiseaseAlias')

    # Pre-flight collision gate: the reviewed allocation may only match the
    # nine verified existing rows by exact code and stored title. Any
    # case-insensitive or cross-column collision with another installed row
    # is an incompatible installation identity and must stop before writes.
    installed = list(Disease.objects.using(db_alias).all())
    proposed = {m['code']: m for m in DISEASES}
    for meta in DISEASES:
        code, title = meta['code'], meta['stored_title']
        for row in installed:
            same_code = row.code.casefold() == code.casefold()
            same_title = row.title.casefold() == title.casefold()
            code_is_title = row.title.casefold() == code.casefold()
            title_is_code = row.code.casefold() == title.casefold()
            exact = row.code == code and row.title == title
            verified_existing = exact and meta['existing']
            replay = exact and meta.get('taxonomy_code') and row.taxonomy_code == meta['taxonomy_code']
            if (same_code or same_title or code_is_title or title_is_code) and not (
                verified_existing or replay
            ):
                raise RuntimeError(
                    'Disease taxonomy pre-flight collision: proposed %s/%r '
                    'matches installed %s/%r'
                    % (code, title, row.code, row.title)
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
        elif existing.title != title and meta['existing']:
            # The existing nine rows are never renamed; a mismatch is an
            # installation-authored row collision and is left intact.
            logger.warning(
                'Disease taxonomy seed left existing %s title %r (reviewed %r)',
                code, existing.title, title,
            )
        elif existing.title != title and not meta['existing']:
            logger.warning(
                'Disease taxonomy seed skipped new %s: code already has title %r',
                code, existing.title,
            )
            continue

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
    """Remove this migration's aliases only; leave installation-owned rows.

    Reversing a taxonomy seed must not delete a Disease or category row that
    an installation may have owned before the migration (for example a local
    C7149). Schema rollback drops the new columns/model; any seeded disease
    rows remain untouched and can be cleaned up by a reviewed data fix.
    """
    db_alias = schema_editor.connection.alias
    Alias = apps.get_model('omop_core', 'DiseaseAlias')
    Alias.objects.using(db_alias).filter(provenance=PROVENANCE).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0430_disease_taxonomy_phase2'),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
