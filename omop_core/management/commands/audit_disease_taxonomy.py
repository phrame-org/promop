"""Read-only audit of the reviewed disease taxonomy and crosswalk (#3097/#2968).

Reads the shipped reviewed taxonomy/crosswalk resource
(``omop_core/data/disease_taxonomy_v1.json``) instead of a docs file so it also
works in the Docker image and embedded installations. Compares it with the
installed Disease / DiseaseAlias / DiseaseCategoryMapping rows and exits
non-zero for any uncovered mapping, missing or extra taxonomy key, wrong
category assignment, missing alias, unresolved case-only disagreement, or a
legacy incorrect NCIt code exposed as a clinical terminology alias.

Installation-only categories (PC, LEU) are preserved when installed; this
command does not require the default seed to create them.
"""
from collections import defaultdict

from django.core.management.base import BaseCommand, CommandError

from omop_core.services import disease_taxonomy


def _normalize(value):
    return ' '.join(str(value or '').strip().casefold().split())


class Command(BaseCommand):
    help = 'Audit the disease taxonomy seed and reviewed crosswalk (read-only).'

    def handle(self, *args, **options):
        from omop_core.models import (
            Disease,
            DiseaseAlias,
            DiseaseCategoryChoice,
            DiseaseCategoryMapping,
        )

        data = disease_taxonomy.taxonomy_data()
        crosswalk = data['sources']
        codes = data['codes']
        errors = []

        if len(crosswalk) != 188:
            errors.append(f'crosswalk must have 188 rows, found {len(crosswalk)}')

        reviewed_diseases = {
            row['taxonomy_code']: row for row in codes if row.get('taxonomy_code')
        }
        if len(reviewed_diseases) != 25:
            errors.append(
                f'code allocation must contain 25 taxonomy codes, found {len(reviewed_diseases)}'
            )

        by_normalized = {}
        by_lower = defaultdict(list)
        for row in crosswalk:
            if row.get('status') != 'approved':
                errors.append(
                    f"crosswalk row {row.get('source')!r} is not approved: "
                    f"{row.get('status')!r}"
                )
            if not row.get('owner') or not row.get('reviewed_at'):
                errors.append(f"crosswalk row {row.get('source')!r} lacks owner/reviewed_at")
            normalized = _normalize(row.get('source'))
            by_normalized[normalized] = row
            by_lower[normalized].append(row)
            disposition = row.get('disposition')
            if disposition not in {'diagnosis', 'context_only', 'other', 'needs_review'}:
                errors.append(
                    f"crosswalk row {row.get('source')!r} has unknown disposition {disposition!r}"
                )
            target = (row.get('target_code') or '').strip()
            if disposition == 'diagnosis':
                if target not in reviewed_diseases:
                    errors.append(
                        f"crosswalk diagnosis {row.get('source')!r} targets unknown code {target!r}"
                    )
            elif target:
                errors.append(
                    f"crosswalk row {row.get('source')!r} disposition {disposition} "
                    f'must not have a target code ({target})'
                )

        # Case-only source pairs must agree on target and disposition.
        for normalized, rows in by_lower.items():
            if len(rows) < 2:
                continue
            dispositions = {
                (r.get('target_code') or '', r.get('disposition') or '') for r in rows
            }
            if len(dispositions) > 1:
                errors.append(
                    f'case-only crosswalk rows disagree for {normalized!r}: {sorted(dispositions)}'
                )

        # Every installed category mapping must have a reviewed row.
        mapped = set(
            _normalize(name) for name in
            DiseaseCategoryMapping.objects.values_list('disease_name', flat=True)
        )
        for missing in sorted(mapped - set(by_normalized)):
            errors.append(f'DiseaseCategoryMapping row has no crosswalk disposition: {missing!r}')

        # The installed taxonomy key set must equal the reviewed 25.
        installed_taxonomy = set(
            Disease.objects.exclude(taxonomy_code__isnull=True)
            .values_list('taxonomy_code', flat=True)
        )
        if installed_taxonomy != set(reviewed_diseases):
            errors.append(
                'installed taxonomy keys differ: missing=%s extra=%s'
                % (sorted(set(reviewed_diseases) - installed_taxonomy),
                   sorted(installed_taxonomy - set(reviewed_diseases)))
            )

        for taxonomy_code, reviewed in reviewed_diseases.items():
            row = Disease.objects.filter(taxonomy_code=taxonomy_code).first()
            if row is None:
                errors.append(f'Disease row missing for taxonomy code {taxonomy_code}')
                continue
            if row.code != reviewed['proposed_disease_code']:
                errors.append(
                    f'{taxonomy_code} Disease.code is {row.code!r}, '
                    f"reviewed {reviewed['proposed_disease_code']!r}"
                )
            expected_category = (reviewed.get('category') or '').strip() or None
            actual_category = row.category.code if row.category_id else None
            if actual_category != expected_category:
                errors.append(
                    f'{taxonomy_code} category is {actual_category!r}, '
                    f'expected {expected_category!r}'
                )
            expected_acronym = disease_taxonomy.disease_metadata(taxonomy_code)['acronym']
            if (row.acronym or '') != expected_acronym:
                errors.append(
                    f'{taxonomy_code} acronym is {row.acronym!r}, expected {expected_acronym!r}'
                )
            if row.active:
                errors.append(f'{taxonomy_code} must stay inactive in Phase 2')
            if not disease_taxonomy.disease_metadata(taxonomy_code)['display_title']:
                errors.append(f'{taxonomy_code} lacks a reviewed display title')

        for reviewed in codes:
            code = reviewed['proposed_disease_code']
            row = Disease.objects.filter(code=code).first()
            if row is None:
                errors.append(f"Disease row missing for reviewed code {code!r}")
                continue
            expected_taxonomy = (reviewed.get('taxonomy_code') or '').strip() or None
            meta = disease_taxonomy.disease_metadata_by_code(code)
            if meta is not None and row.title != meta['stored_title']:
                errors.append(
                    f"{code} title is {row.title!r}, reviewed {meta['stored_title']!r}"
                )
            if row.taxonomy_code != expected_taxonomy:
                errors.append(
                    f'{code} taxonomy_code is {row.taxonomy_code!r}, '
                    f'expected {expected_taxonomy!r}'
                )
            expected_category = (reviewed.get('category') or '').strip() or None
            actual_category = row.category.code if row.category_id else None
            if expected_taxonomy is None and actual_category is not None:
                errors.append(f'legacy row {code} must stay uncategorised')
            if expected_taxonomy is not None and row.active:
                errors.append(f'{code} must stay inactive in Phase 2')

        # Reviewed diagnosis aliases are seeded and point at the right Disease.
        diseases_by_taxonomy = {
            row.taxonomy_code: row
            for row in Disease.objects.exclude(taxonomy_code__isnull=True)
        }
        aliases = {
            (namespace, normalized): disease_id
            for namespace, normalized, disease_id in
            DiseaseAlias.objects.values_list('namespace', 'normalized_name', 'disease_id')
        }
        for normalized, reviewed in by_normalized.items():
            if reviewed['disposition'] != 'diagnosis':
                continue
            target = reviewed['target_code']
            disease = diseases_by_taxonomy.get(target)
            if disease is None:
                errors.append(f'Disease missing for diagnosis target {target}')
                continue
            actual = aliases.get(('diagnosis', normalized))
            if actual != disease.id:
                errors.append(
                    f'Missing/incorrect diagnosis alias {reviewed["source"]!r} -> {target}'
                )

        for target in reviewed_diseases:
            if ('diagnosis', _normalize(target)) not in aliases:
                errors.append(f'Missing dx-* alias for {target}')

        expected_diagnosis_aliases = {
            normalized
            for normalized, reviewed in by_normalized.items()
            if reviewed['disposition'] == 'diagnosis'
        }
        actual_diagnosis_aliases = {
            normalized for namespace, normalized in aliases if namespace == 'diagnosis'
        }
        for extra in sorted(actual_diagnosis_aliases - expected_diagnosis_aliases):
            errors.append(f'Unreviewed diagnosis alias: {extra!r}')

        # Context-only / other / needs-review rows must never appear as
        # diagnosis aliases.
        for normalized, reviewed in by_normalized.items():
            if reviewed['disposition'] == 'diagnosis':
                continue
            if ('diagnosis', normalized) in aliases:
                errors.append(
                    f"Non-diagnosis crosswalk row {reviewed['source']!r} "
                    f"({reviewed['disposition']}) is a diagnosis alias"
                )

        # Valid clinical terminology aliases, and never the legacy wrong codes
        # or unreviewed extra terminology aliases.
        expected_terms = disease_taxonomy.terminology_aliases()
        for code, target_code in expected_terms.items():
            target = Disease.objects.filter(code=target_code).first()
            if target is None:
                errors.append(f'Terminology alias {code} targets missing Disease.code {target_code}')
                continue
            actual = aliases.get(('terminology', _normalize(code)))
            if actual != target.id:
                errors.append(f'Missing/incorrect terminology alias {code} -> {target_code}')
        expected_terminal_keys = {_normalize(code) for code in expected_terms}
        actual_terminal_keys = {
            normalized for namespace, normalized in aliases if namespace == 'terminology'
        }
        for extra in sorted(actual_terminal_keys - expected_terminal_keys):
            errors.append(f'Unreviewed terminology alias: {extra!r}')
        for code in ('C2987', 'C4872', 'C5105'):
            if ('terminology', _normalize(code)) in aliases:
                errors.append(f'Legacy code {code} must not be a clinical terminology alias')

        # Context-only fallback targets must be known taxonomy diseases.
        for row in crosswalk:
            if row['disposition'] == 'context_only':
                fallback = disease_taxonomy.fallback_target(row['source'])
                if fallback and fallback not in reviewed_diseases:
                    errors.append(
                        f"Fallback target {fallback} for {row['source']!r} is unknown"
                    )

        # Category visibility: reviewed Phase 2 categories exist and are
        # hidden; every legacy/installation category stays visible.
        categories = {
            row.code: row for row in DiseaseCategoryChoice.objects.all()
        }
        phase2_codes = set(data['categories'])
        for code in phase2_codes:
            if code not in categories:
                errors.append(f'Phase 2 category missing: {code}')
        for code in sorted(phase2_codes & set(categories)):
            cat = categories[code]
            if cat.selectable or cat.published:
                errors.append(f'Phase 2 category {code} must be hidden before Phase 6')
        for code, cat in sorted(categories.items()):
            if code in phase2_codes:
                expected_label = data['categories'][code]['label']
                if cat.label != expected_label:
                    errors.append(
                        f'Phase 2 category {code} label is {cat.label!r}, expected {expected_label!r}'
                    )
                continue
            if code in data['legacy_categories']:
                expected_label = data['legacy_categories'][code]['label']
                if cat.label != expected_label:
                    errors.append(
                        f'Legacy category {code} label is {cat.label!r}, expected {expected_label!r}'
                    )
            if code != 'Other' and not (cat.selectable and cat.published):
                errors.append(f'Legacy/installation category {code} must stay visible')
            if code == 'Other' and not cat.published:
                errors.append('Other category must stay published')
        legacy_codes = set(data['legacy_categories'])
        if not legacy_codes <= set(categories):
            errors.append(
                'legacy categories missing: %s' % sorted(legacy_codes - set(categories))
            )

        if errors:
            raise CommandError('\n'.join(errors))
        self.stdout.write(self.style.SUCCESS(
            'disease taxonomy audit passed: %d crosswalk rows, %d diagnosis aliases, '
            '%d terminology aliases, %d categories'
            % (len(crosswalk), sum(1 for namespace, _ in aliases if namespace == 'diagnosis'),
               sum(1 for namespace, _ in aliases if namespace == 'terminology'), len(categories))
        ))
