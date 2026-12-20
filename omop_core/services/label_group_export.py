"""A section's label groups as one CSV (#3268).

The grouped Code Mapping queue shows one entry per source label, which a
curator reads on screen. This writes the same entries as a file: one line per
label group, so a reviewer can work through them in a spreadsheet.

The groups are the browse's own grouping key and counts (a slim copy of
:func:`mapping_rollup._grouped`, with only the columns a line shows) over the
rows the browse's filters leave, so a line's counts equal the entry's. Reference
data only: no patient value, reviewer or note.
"""
import csv
import io

from django.db.models import Count, Max, Min, Q, Sum
from django.db.models.functions import Coalesce

from omop_core.services.disease_field_sets import csv_cell
from omop_core.services.mapping_rollup import SYNTHETIC_PREFIX, _group_key
from omop_core.services.source_vocabularies import domain_for_table

#: A file this long is not a review list; refuse rather than build it in a request.
MAX_GROUPS = 50000

COLUMNS = [
    'Label group', 'Status', 'Source codes', 'Seen', 'Proposed',
    'Destination concept', 'Destination vocabulary', 'Destination code',
    'OMOP domain',
]


class TooManyGroups(Exception):
    """The section holds more label groups than a file should."""

    def __init__(self):
        super().__init__(f'More than {MAX_GROUPS} label groups; narrow the list first.')


def _domain(entry):
    """The destination's OMOP domain, else the domain of the table the codes are filed under.

    One vocabulary in the column: OMOP ``domain_id`` values (``Measurement``,
    ``Drug``, ``Condition``, ``Procedure``, ``Observation``). A table name is
    mapped through ``source_vocabularies.domain_for_table``, so the same
    domain is never spelt two ways; a table with no domain shows its own name.
    """
    if entry['destinations'] == 1 and entry['destination_domain']:
        return entry['destination_domain']
    if entry['min_table'] and entry['min_table'] == entry['max_table']:
        return domain_for_table(entry['max_table']) or entry['max_table'].replace('_', ' ').title()
    return ''


def _slim_groups(queryset):
    """The label groups with only what the file shows.

    The browse's own grouping (``mapping_rollup._grouped``) carries about
    twenty-five aggregates for the review table (units, categories, suggested
    actions, axis variants), several of them COUNT(DISTINCT). The file needs
    these few, under the same group key, so its counts equal the entry's.
    """
    return (
        queryset.order_by()
        .annotate(group_key=_group_key())
        .values('group_key')
        .annotate(
            summed_seen=Sum('occurrence_count'),
            supplied_group_seen=Max('source_group_occurrence_count'),
            members=Count('pk'),
            label=Max('source_label_norm'),
            description=Min('source_code_description'),
            # NULL is its own answer (no destination against this concept): fold it onto 0.
            destinations=Count(Coalesce('target_concept_id', 0), distinct=True),
            destination=Max('target_concept_id'),
            destination_name=Max('target_concept__concept_name'),
            destination_code=Max('target_concept__concept_code'),
            destination_vocabulary=Max('target_concept__vocabulary_id'),
            destination_domain=Max('target_concept__domain_id'),
            statuses=Count('status', distinct=True),
            only_status=Max('status'),
            proposed=Count('pk', filter=Q(status='proposed')),
            min_table=Min('omop_table'),
            max_table=Max('omop_table'),
        )
        .annotate(seen=Coalesce('supplied_group_seen', 'summed_seen', 0))
    )


def _check_size(queryset):
    """Refuse a section of more than ``MAX_GROUPS`` groups before the aggregates run.

    Reads only the distinct group keys, at most ``MAX_GROUPS + 1`` of them. That
    early refusal costs one cheap scan on every export; capping the aggregate
    itself instead would make a refused section pay for the whole aggregate.
    """
    keys = (queryset.order_by().annotate(group_key=_group_key())
            .values_list('group_key', flat=True).distinct()[:MAX_GROUPS + 1])
    if len(keys) > MAX_GROUPS:
        raise TooManyGroups()


def _heading(entry):
    """What heads a line: the members' description; a group with none shows its label.

    A single code with no usable label is its own (synthetic) group and has no
    label to fall back on, so its heading is its code's id rather than blank.
    """
    if entry['description']:
        return entry['description']
    if entry['group_key'].startswith(SYNTHETIC_PREFIX):
        return f"Code #{entry['group_key'][len(SYNTHETIC_PREFIX):]}"
    return entry['label'] or ''


def label_group_rows(queryset):
    """One list of cells per label group, most seen first.

    Raises :class:`TooManyGroups` when the section is too long for a file.
    """
    _check_size(queryset)
    entries = list(_slim_groups(queryset).order_by('-seen', 'group_key'))
    lines = []
    for entry in entries:
        unanimous = entry['destinations'] == 1 and entry['destination'] is not None
        lines.append([
            _heading(entry),
            entry['only_status'] if entry['statuses'] == 1 else 'mixed',
            entry['members'],
            entry['seen'],
            entry['proposed'],
            entry['destination_name'] if unanimous else ('mixed' if entry['destinations'] > 1 else ''),
            entry['destination_vocabulary'] if unanimous else '',
            entry['destination_code'] if unanimous else '',
            _domain(entry),
        ])
    return lines


def to_csv(queryset):
    """The file's bytes: UTF-8 with a byte order mark so Excel reads it right."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow(COLUMNS)
    for line in label_group_rows(queryset):
        writer.writerow([csv_cell(cell) for cell in line])
    return ('\ufeff' + out.getvalue()).encode('utf-8')
