"""A section's label groups as one CSV (#3268).

The grouped Code Mapping queue shows one entry per source label, which a
curator reads on screen. This writes the same entries as a file: one line per
label group, so a reviewer can work through them in a spreadsheet.

The groups are the browse's own (:func:`mapping_rollup._grouped`) over the
rows the browse's filters leave, so a line's counts equal the entry's. Reference
data only: no patient value, reviewer or note.
"""
import csv
import io

from django.db.models import Max, Min

from omop_core.services.disease_field_sets import csv_cell
from omop_core.services.mapping_rollup import SYNTHETIC_PREFIX, _grouped

#: A file this long is not a review list; refuse rather than build it in a request.
MAX_GROUPS = 50000

COLUMNS = [
    'Label group', 'Status', 'Source codes', 'Seen', 'Proposed',
    'Destination concept', 'Destination vocabulary', 'Destination code',
    'OMOP domain',
]


def _domain(entry):
    """The destination's domain, else the table the codes are filed under."""
    if entry['destinations'] == 1 and entry['destination_domain']:
        return entry['destination_domain']
    if entry['min_table'] and entry['min_table'] == entry['max_table']:
        return entry['max_table'].replace('_', ' ').title()
    return ''


def label_group_rows(queryset):
    """One list of cells per label group, most seen first."""
    grouped = (_grouped(queryset)
               .annotate(min_table=Min('omop_table'), max_table=Max('omop_table'))
               .order_by('-seen', 'group_key'))
    entries = list(grouped[:MAX_GROUPS + 1])
    if len(entries) > MAX_GROUPS:
        raise ValueError(f'More than {MAX_GROUPS} label groups; narrow the list first.')
    lines = []
    for entry in entries:
        unanimous = entry['destinations'] == 1 and entry['destination'] is not None
        # A single code with no usable label is its own group, headed by its description.
        label = entry['label'] if entry['label'] and not entry['group_key'].startswith(SYNTHETIC_PREFIX) \
            else entry['description']
        lines.append([
            entry['description'] or label,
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
    return ('﻿' + out.getvalue()).encode('utf-8')
