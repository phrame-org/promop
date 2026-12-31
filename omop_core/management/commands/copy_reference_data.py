"""Copy reference data from another PRomop instance into this one.

Reference data is the domain knowledge needed to import patients: field and code
mappings, lookup lists, therapy reference data and HealthKey-minted concepts.
See omop_core/services/instance_data.py for the full classification.

Usage::

    SOURCE_DATABASE_URL="postgresql://..." manage.py copy_reference_data --dry-run
    SOURCE_DATABASE_URL="postgresql://..." manage.py copy_reference_data
    SOURCE_DATABASE_URL="postgresql://..." manage.py copy_reference_data --only therapy
    SOURCE_DATABASE_URL="postgresql://..." manage.py copy_reference_data --wearables --dry-run

--wearables copies only the Wearables tab's code mappings (the source
vocabularies in WEARABLE_SOURCE_VOCABULARIES), their destination units, and the
concepts they name: the locally minted ones and, for an instance with no
vocabulary release loaded, the release concepts too, under the release's ids.

The destination is DATABASE_URL. The source is opened read-only. Rows are
matched on natural keys and overwritten from the source, in one transaction.
Vocabularies, UMLS, LOINC classes and survey definitions come from their own
release loaders and are not copied.

A host can carry only part of the reference set. ``--only`` names a curated
group (its foreign-key closure travels with it, so links stay resolvable), and
``--table`` names one copied table. A filtered run leaves the field and
code-mapping curation behind, so ``--prune`` is refused there. Tables whose app
this host does not install (``patient_portal.LabMarker``) are skipped and
reported rather than failing the copy.
"""
import os
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import connections

from omop_core.models import VocabularyRelease
from omop_core.services.instance_copy import SOURCE_ALIAS, register_source_connection
from omop_core.services.instance_data import REFERENCE_FROM_RELEASE
from omop_core.services.reference_transfer import (
    GROUPS,
    apply_reference,
    apply_wearable_mappings,
    copied_tables,
    read_reference,
    read_wearable_mappings,
    selected_tables,
    unavailable_tables,
)


class Command(BaseCommand):
    help: str = 'Copy reference data from the instance at SOURCE_DATABASE_URL into this one.'

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument('--source-url', help='Source database URL. Defaults to $SOURCE_DATABASE_URL.')
        parser.add_argument(
            '--prune', action='store_true',
            help=("Also delete field and code mappings the source does not have. A field's disease "
                  "scope is replaced from the source either way. Unfiltered runs only."),
        )
        parser.add_argument(
            '--wearables', action='store_true',
            help=('Copy only the Wearables tab\'s code mappings and the concepts they name, release '
                  'concepts included. Nothing else is written.'),
        )
        parser.add_argument('--dry-run', action='store_true', help='Report what would change and roll back.')
        parser.add_argument(
            '--only', action='append', choices=sorted(GROUPS), metavar='GROUP',
            help='Copy one group of reference tables and its foreign-key closure. Repeatable.',
        )
        parser.add_argument(
            '--table', action='append', metavar='TABLE',
            help='Copy one table by object name (TherapyRegimen) or model label '
                 '(omop_core.TherapyRegimen). Repeatable; its foreign-key closure travels too.',
        )

    def handle(self, **options: Any) -> None:
        labels = self._selection(options)
        url = options.get('source_url') or os.environ.get('SOURCE_DATABASE_URL')
        if not url:
            raise CommandError('Set SOURCE_DATABASE_URL (or pass --source-url) to the source database.')

        if options['wearables'] and options['prune']:
            raise CommandError('--prune cannot be combined with --wearables: a narrowed copy deletes nothing.')
        if options['wearables'] and labels is not None:
            raise CommandError('--wearables already names its tables: drop --only and --table.')
        if not options['wearables']:
            self._report_selection(labels)
        register_source_connection(url)
        try:
            self._warn_on_release_mismatch()
            if options['wearables']:
                stats = apply_wearable_mappings(
                    read_wearable_mappings(SOURCE_ALIAS), dry_run=options['dry_run'],
                )
            else:
                payload = read_reference(SOURCE_ALIAS, stream=True, tables=labels)
                stats = apply_reference(
                    payload, prune=options['prune'], dry_run=options['dry_run'], tables=labels)
        except CommandError:
            raise
        except Exception as exc:
            # Streamed tables are read while writing, so a source failure can surface here.
            raise CommandError(f'Could not copy from the source database: {exc}')
        finally:
            connections[SOURCE_ALIAS].close()

        for warning in stats.warnings:
            self.stdout.write(self.style.WARNING(f'  ! {warning}'))
        if stats.suppressed_warnings:
            self.stdout.write(self.style.WARNING(f'  ! ...and {stats.suppressed_warnings} more warnings.'))
        if stats.cleared_concepts:
            self.stdout.write(self.style.WARNING(
                f'  ! {stats.cleared_concepts} concept link(s) cleared: not loaded on this host.'))

        tables = sorted({*stats.created, *stats.updated, *stats.deleted, *stats.skipped})
        for table in tables:
            self.stdout.write(
                f'  {table:34s} created {stats.created.get(table, 0):6d}  '
                f'updated {stats.updated.get(table, 0):6d}  '
                f'deleted {stats.deleted.get(table, 0):6d}  skipped {stats.skipped.get(table, 0):6d}'
            )
        if not options['wearables']:
            loaders = sorted(set(REFERENCE_FROM_RELEASE.values()))
            self.stdout.write(f'  Not copied, load from releases: {", ".join(loaders)}.')

        summary = (
            f'{stats.total(stats.created)} created, {stats.total(stats.updated)} updated, '
            f'{stats.total(stats.deleted)} deleted'
        )
        if options['dry_run']:
            self.stdout.write(self.style.WARNING(f'Dry run, rolled back. Would have been: {summary}.'))
        else:
            self.stdout.write(self.style.SUCCESS(f'Copied reference data: {summary}.'))

    def _selection(self, options: dict[str, Any]) -> list[str] | None:
        """The tables this run copies: None when it copies everything."""
        requested = [*(options.get('table') or []), *(
            label for group in options.get('only') or [] for label in GROUPS[group])]
        if not requested:
            return None
        if options['prune']:
            raise CommandError(
                '--prune rewrites the field and code mappings, which a filtered run '
                'does not copy. Run the unfiltered copy or drop --prune.')
        blocked = [name for name in requested
                   if name.strip().lower() in {t.lower() for t in unavailable_tables()}]
        if blocked:
            raise CommandError(
                f'{", ".join(blocked)} is not installed on this host; it is skipped '
                'by design, not because the name is wrong.')
        try:
            chosen = selected_tables(requested)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        return [table.label for table in chosen]

    def _report_selection(self, labels: list[str] | None) -> None:
        total = len(copied_tables())
        chosen = len(labels) if labels is not None else total
        self.stdout.write(f'  Copying {chosen} of {total} reference tables.')
        skipped = unavailable_tables()
        if skipped:
            self.stdout.write(
                f'  Not installed here, skipped: {", ".join(skipped)}.')
        if labels is not None:
            self.stdout.write(f'  Selected: {", ".join(labels)}.')
        self.stdout.write('  HealthKey-minted concepts travel with every run.')

    def _warn_on_release_mismatch(self) -> None:
        """Concepts resolve by code, so a different vocabulary release leaves gaps."""
        def version(using: str) -> str | None:
            return VocabularyRelease.objects.using(using).filter(status='published').order_by(
                '-published_at').values_list('athena_version', flat=True).first()

        source, here = version(SOURCE_ALIAS), version('default')
        if source != here:
            self.stdout.write(self.style.WARNING(
                f'  ! Vocabulary release differs: source {source}, here {here}. '
                'Concepts missing here are cleared and reported.'
            ))
