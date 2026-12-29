"""Read-only audit of the reviewed disease taxonomy and crosswalk (#3097/#2968).

Reads the checked-in reviewed crosswalk and code allocation, compares them
with the installed Disease / DiseaseAlias / DiseaseCategoryMapping rows, and
exits non-zero for any uncovered mapping, missing diagnosis disease, invalid
``dx-*`` target, missing alias, unresolved case-only disagreement, or a legacy
incorrect NCIt code exposed as a clinical terminology alias.

Installation-only categories (PC, LEU) are preserved when installed; this
command does not require the default seed to create them.
"""
import csv
from collections import defaultdict
from pathlib import Path

from django.conf import settings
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

        docs = Path(settings.BASE_DIR) / 'docs'
        crosswalk_path = docs / 'disease_taxonomy_crosswalk.csv'
        codes_path = docs / 'disease_taxonomy_codes.csv'
        errors = []
        if not crosswalk_path.exists():
            raise CommandError(f'Missing crosswalk: {crosswalk_path}')
        if not codes_path.exists():
            raise CommandError(f'Missing code allocation: {codes_path}')

        with crosswalk_path.open(newline='') as handle:
            crosswalk = list(csv.DictReader(handle))
        with codes_path.open(newline='') as handle:
            codes = list(csv.DictReader(handle))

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

        # The reviewed allocation and the installed Disease rows agree.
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
            if row.active:
                errors.append(f'{taxonomy_code} must stay inactive in Phase 2')

        for reviewed in codes:
            code = reviewed['proposed_disease_code']
            row = Disease.objects.filter(code=code).first()
            if row is None:
                errors.append(f"Disease row missing for reviewed code {code!r}")
                continue
            expected_taxonomy = (reviewed.get('taxonomy_code') or '').strip() or None
            if row.taxonomy_code != expected_taxonomy:
                errors.append(
                    f'{code} taxonomy_code is {row.taxonomy_code!r}, '
                    f'expected {expected_taxonomy!r}'
                )
            if reviewed.get('taxonomy_code') is None:
                continue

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

        for target, reviewed in reviewed_diseases.items():
            if ('diagnosis', _normalize(target)) not in aliases:
                errors.append(f'Missing dx-* alias for {target}')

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

        # Valid clinical terminology aliases, and never the legacy wrong codes.
        expected_terms = disease_taxonomy.terminology_aliases()
        for code, target_code in expected_terms.items():
            target = Disease.objects.filter(code=target_code).first()
            if target is None:
                errors.append(f'Terminology alias {code} targets missing Disease.code {target_code}')
                continue
            actual = aliases.get(('terminology', _normalize(code)))
            if actual != target.id:
                errors.append(f'Missing/incorrect terminology alias {code} -> {target_code}')
        for code in ('C2987', 'C4872', 'C5105'):
            if ('terminology', _normalize(code)) in aliases:
                errors.append(f'Legacy code {code} must not be a clinical terminology alias')

        # Referenced categories and fallback targets must exist.
        for row in crosswalk:
            fallback = (row.get('target_code') or '').strip()
            if fallback and row['disposition'] == 'context_only':
                errors.append(
                    f"Context-only row {row['source']!r} must not carry a direct target"
                )
            if row['disposition'] == 'context_only':
                service_fallback = disease_taxonomy.fallback_target(row['source'])
                if service_fallback and service_fallback not in reviewed_diseases:
                    errors.append(
                        f"Fallback target {service_fallback} for {row['source']!r} is unknown"
                    )

        categories = set(DiseaseCategoryChoice.objects.values_list('code', flat=True))
        phase2_codes = {'BN', 'PCD', 'BCL', 'CLLR'}
        for code in phase2_codes:
            if code not in categories:
                errors.append(f'Phase 2 category missing: {code}')
        for code in categories & phase2_codes:
            cat = DiseaseCategoryChoice.objects.get(code=code)
            if cat.selectable or cat.published:
                errors.append(f'Phase 2 category {code} must be hidden before Phase 6')
        for code in sorted(categories - phase2_codes):
            cat = DiseaseCategoryChoice.objects.get(code=code)
            if code != 'Other' and not (cat.selectable and cat.published):
                errors.append(f'Legacy/installation category {code} must stay visible')

        if errors:
            raise CommandError('\n'.join(errors))
        self.stdout.write(self.style.SUCCESS(
            'disease taxonomy audit passed: %d crosswalk rows, %d diagnosis aliases, '
            '%d terminology aliases, %d categories'
            % (len(crosswalk), sum(1 for namespace, _ in aliases if namespace == 'diagnosis'),
               sum(1 for namespace, _ in aliases if namespace == 'terminology'), len(categories))
        ))
