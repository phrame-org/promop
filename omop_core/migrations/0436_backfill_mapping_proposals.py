"""Start the proposal history from the mappings that already name a proposer.

A proposal that a later one replaced is gone, so this counts only the current
one on each row. No time was measured for any of them.
"""
from django.db import migrations


def backfill(apps, schema_editor):
    db = schema_editor.connection.alias
    Mapping = apps.get_model('omop_core', 'SourceCodeConceptMapping')
    Proposal = apps.get_model('omop_core', 'MappingProposal')
    rows = (Mapping.objects.using(db)
            .filter(proposed_by__isnull=False, target_concept__isnull=False)
            .values('pk', 'organization_id', 'proposed_by_id', 'reviewer_id', 'updated_by_id',
                    'target_concept_id', 'status', 'created_at', 'updated_at', 'reviewed_at'))
    proposals = []
    for row in rows.iterator(chunk_size=2000):
        outcome, reviewer, decided_at = 'pending', None, None
        if row['status'] == 'approved':
            outcome, reviewer = 'approved', row['reviewer_id']
            decided_at = row['reviewed_at'] or row['updated_at']
        elif row['status'] == 'rejected':
            own = row['updated_by_id'] == row['proposed_by_id']
            outcome = 'withdrawn' if own else 'rejected'
            reviewer = None if own else row['updated_by_id']
            decided_at = row['updated_at']
        proposals.append(Proposal(
            mapping_id=row['pk'], organization_id=row['organization_id'],
            proposer_id=row['proposed_by_id'], reviewer_id=reviewer,
            concept_id=row['target_concept_id'], outcome=outcome,
            proposed_at=row['created_at'], decided_at=decided_at,
        ))
    Proposal.objects.using(db).bulk_create(proposals, batch_size=2000)


class Migration(migrations.Migration):

    dependencies = [('omop_core', '0435_work_tracking')]

    # Reversing 0435 drops the table, so there is nothing to undo here.
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
