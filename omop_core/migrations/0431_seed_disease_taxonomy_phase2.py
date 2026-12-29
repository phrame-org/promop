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

    # Four new categories are seeded hidden. Pre-existing rows (BC/MM/FL/CLL/
    # MCL/DLBCL/Other and installation categories PC/LEU) keep their visible
    # state from the column default (True).
    for code, meta in CATEGORIES.items():
        Category.objects.using(db_alias).get_or_create(
            code=code,
            defaults={
                'label': meta['label'],
                'selectable': meta['selectable'],
                'published': meta['published'],
            },
        )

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
    """Remove only this migration's aliases; leave patient/data references intact."""
    db_alias = schema_editor.connection.alias
    Alias = apps.get_model('omop_core', 'DiseaseAlias')
    Category = apps.get_model('omop_core', 'DiseaseCategoryChoice')
    Disease = apps.get_model('omop_core', 'Disease')

    Alias.objects.using(db_alias).filter(provenance=PROVENANCE).delete()

    new_codes = [meta['code'] for meta in DISEASES if not meta['existing']]
    # Never delete a row a therapy/outcome link still references.
    RegimenLink = apps.get_model('omop_core', 'DiseaseTherapyRegimen')
    Outcome = apps.get_model('omop_core', 'TherapyOutcome')
    referenced = set(
        RegimenLink.objects.using(db_alias).filter(disease__code__in=new_codes)
        .values_list('disease__code', flat=True)
    )
    referenced |= set(
        Outcome.objects.using(db_alias).filter(diseases__code__in=new_codes)
        .values_list('diseases__code', flat=True)
    )
    for code in new_codes:
        if code in referenced:
            continue
        Disease.objects.using(db_alias).filter(code=code).delete()

    # Keep categories still used by a disease or curator mapping.
    Mapping = apps.get_model('omop_core', 'DiseaseCategoryMapping')
    statuses = set(Category.objects.using(db_alias).filter(
        code__in=list(CATEGORIES)).values_list('code', flat=True))
    for code in CATEGORIES:
        if code not in statuses:
            continue
        used = (
            Disease.objects.using(db_alias).filter(category__code=code).exists()
            or Mapping.objects.using(db_alias).filter(category=code).exists()
        )
        if not used:
            Category.objects.using(db_alias).filter(code=code).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0430_disease_taxonomy_phase2'),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
