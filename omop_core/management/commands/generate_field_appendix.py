"""
Management command: generate_field_appendix

Writes the PatientRecord field appendix from the code: every column with its
type, kind, source and method, the columns whose default is not null, and the
columns that repeat another column with their unit. See
omop_core/services/field_appendix.py for how a kind is decided.

    python manage.py generate_field_appendix --output docs/patientrecord-field-appendix.md
    python manage.py generate_field_appendix --at-revision 5a3fad29      # only the columns of that version
    python manage.py generate_field_appendix --compare appendix_rows.json  # diff against a listing

It reads the model and the repository's curation fixture. The lab entries of
the provenance registry come from the database's mapping tables when one is
reachable; nothing is written.
"""
import json

from django.core.management.base import BaseCommand, CommandError

from omop_core.services import field_appendix


class Command(BaseCommand):
    help = 'Generate the PatientRecord field appendix (kind, source, method, defaults, aliases) from the code.'

    def add_arguments(self, parser):
        parser.add_argument('--output', default='', help='Write the Markdown tables to this path.')
        parser.add_argument('--json', default='', help='Write the entries as JSON to this path.')
        parser.add_argument(
            '--at-revision', default='',
            help='List only the columns PatientRecord had at this git revision; the kind and method '
                 'are still the current code\'s. Columns since removed are reported.',
        )
        parser.add_argument(
            '--compare', default='',
            help='A JSON file {section: [[name, type, kind, text], ...]} of an existing appendix; '
                 'prints what differs.',
        )

    def handle(self, *args, **options):
        entries = field_appendix.build_entries()
        note = ''
        if options['at_revision']:
            try:
                names = field_appendix.field_names_at(options['at_revision'])
            except Exception as exc:
                raise CommandError(f'Cannot read the model at {options["at_revision"]}: {type(exc).__name__}')
            current = {entry.name for entry in entries}
            removed = [name for name in names if name not in current]
            entries = [entry for entry in entries if entry.name in set(names)]
            note = (f'Columns of the model at revision {options["at_revision"]} ({len(names)}); '
                    f'{len(removed)} of them are no longer in the model: {", ".join(removed) or "none"}.')
            self.stdout.write(note)

        counts = {}
        for entry in entries:
            counts[entry.kind] = counts.get(entry.kind, 0) + 1
        self.stdout.write(f'{len(entries)} columns')
        for kind in field_appendix.KINDS:
            if kind in counts:
                self.stdout.write(f'  {kind:20} {counts[kind]}')
        by_category = {}
        for entry in entries:
            by_category[entry.category] = by_category.get(entry.category, 0) + 1
        for category in field_appendix.CATEGORIES:
            self.stdout.write(f'  {category:40} {by_category.get(category, 0)}')
        unregistered = [entry.name for entry in entries if entry.unregistered]
        self.stdout.write(f'  reader not registered (kind is the default, confirm): {len(unregistered)}')

        if options['output']:
            with open(options['output'], 'w') as handle:
                handle.write(field_appendix.render_markdown(entries, note))
            self.stdout.write(self.style.SUCCESS(f'Wrote {options["output"]}'))
        if options['json']:
            with open(options['json'], 'w') as handle:
                json.dump(field_appendix.as_json(entries), handle, indent=2)
            self.stdout.write(self.style.SUCCESS(f'Wrote {options["json"]}'))

        if options['compare']:
            with open(options['compare']) as handle:
                report = field_appendix.compare(field_appendix.build_entries(), json.load(handle))
            self.stdout.write(
                f'\nAppendix lists {report["listed"]} fields in {len(report["sections"])} sections; '
                f'the model has {report["in_model"]}.'
            )
            self.stdout.write(f'Listed but not in the model ({len(report["listed_not_in_model"])}): '
                              f'{", ".join(report["listed_not_in_model"]) or "none"}')
            self.stdout.write(f'In the model but not listed: {len(report["in_model_not_listed"])}')
            self.stdout.write(f'Kind differs for {len(report["kind_changes"])} listed field(s):')
            for change in report['kind_changes']:
                flag = '  [confirm]' if change['unregistered'] else ''
                self.stdout.write(
                    f'  {change["name"]:44} {change["appendix"]:20} -> {change["code"]}{flag}'
                )
            if options['json']:
                with open(options['json'].replace('.json', '') + '.compare.json', 'w') as handle:
                    json.dump(report, handle, indent=2)
