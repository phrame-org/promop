"""Keeping ``MappingProposal`` in step with mappings, and recording time spent.

The proposal history follows every ``save()`` of a mapping (``omop_core.signals``),
so each app that shares the database records it the same way. ``update()`` and
``bulk_*`` writes fire no signal; today none of those is a curator's decision.

A failure here is logged and never fails the mapping save.
"""
import logging

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

#: The most one report may add: a longer stretch is a tab left open.
MAX_SECONDS_PER_REPORT = 3600

_TRACKED = {'status', 'target_concept', 'target_concept_id', 'proposed_by', 'proposed_by_id'}


def _tracked(update_fields):
    return update_fields is None or bool(_TRACKED & set(update_fields))


def mapping_loaded(sender, instance, **kwargs):
    """Note the proposer the row was loaded with, without reading a deferred column."""
    instance._proposer_loaded = instance.__dict__.get('proposed_by_id')


def _nobody_proposed(instance):
    """Most saves are imports and machine runs on rows no person proposed: no queries for those."""
    return instance.proposed_by_id is None and getattr(instance, '_proposer_loaded', None) is None


def mapping_pre_save(sender, instance, update_fields=None, raw=False, **kwargs):
    """Remember what the mapping said before this save."""
    instance._proposal_before = None
    if raw or not instance.pk or not _tracked(update_fields) or _nobody_proposed(instance):
        return
    instance._proposal_before = sender.objects.filter(pk=instance.pk).values(
        'status', 'target_concept_id', 'proposed_by_id').first()


def mapping_saved(sender, instance, created=False, update_fields=None, raw=False, **kwargs):
    if raw or not _tracked(update_fields):
        return
    if _nobody_proposed(instance):
        return
    instance._proposer_loaded = instance.proposed_by_id
    before = None if created else getattr(instance, '_proposal_before', None)
    after = {
        'status': instance.status,
        'target_concept_id': instance.target_concept_id,
        'proposed_by_id': instance.proposed_by_id,
    }
    if before == after:
        return
    try:
        with transaction.atomic():
            _record(instance, before, after)
    except Exception:  # noqa: BLE001 - measurement must not block curation
        logger.exception('Could not record the proposal history of mapping %s', instance.pk)


def _close(proposal, outcome, actor_id):
    proposal.outcome = outcome
    proposal.reviewer_id = None if actor_id == proposal.proposer_id else actor_id
    proposal.decided_at = timezone.now()
    proposal.save(update_fields=['outcome', 'reviewer', 'decided_at'])


def _record(mapping, before, after):
    from omop_core.models import MappingProposal, MappingWorkTime

    actor_id = mapping.updated_by_id or mapping.created_by_id
    status, concept_id, proposer_id = (
        after['status'], after['target_concept_id'], after['proposed_by_id'])
    history = MappingProposal.objects.filter(mapping_id=mapping.pk).order_by('-proposed_at', '-pk')
    open_proposal = history.filter(outcome=MappingProposal.PENDING).first()

    if status == 'rejected':
        proposal = open_proposal or history.filter(outcome=MappingProposal.APPROVED).first()
        if proposal and (before is None or before['status'] != 'rejected'):
            _close(proposal, MappingProposal.WITHDRAWN if actor_id == proposal.proposer_id
                   else MappingProposal.REJECTED, actor_id)
        return

    # Taking an approval back puts the proposal up for review again.
    if (open_proposal is None and before and before['status'] == 'approved' and status == 'proposed'):
        open_proposal = history.filter(
            outcome=MappingProposal.APPROVED, concept_id=before['target_concept_id']).first()
        if open_proposal:
            open_proposal.outcome = MappingProposal.PENDING
            open_proposal.reviewer = None
            open_proposal.decided_at = None
            open_proposal.save(update_fields=['outcome', 'reviewer', 'decided_at'])

    if open_proposal and (open_proposal.concept_id != concept_id
                          or (proposer_id and proposer_id != open_proposal.proposer_id)):
        if not proposer_id and concept_id is not None:
            outcome = MappingProposal.SUPERSEDED     # a machine moved the destination
        elif actor_id == open_proposal.proposer_id:
            outcome = MappingProposal.WITHDRAWN
        else:
            outcome = MappingProposal.CHANGED
        _close(open_proposal, outcome, actor_id)
        open_proposal = None

    is_new = before is None or (
        before['proposed_by_id'] != proposer_id
        or before['target_concept_id'] != concept_id
        or before['status'] == 'rejected'
    )
    if open_proposal is None and proposer_id and concept_id is not None and is_new:
        open_proposal = MappingProposal.objects.create(
            mapping=mapping, organization_id=mapping.organization_id,
            proposer_id=proposer_id, concept_id=concept_id,
        )
        # Time reported before the save that made the proposal.
        MappingWorkTime.objects.filter(
            identity_id=proposer_id, mapping=mapping, proposal__isnull=True,
        ).update(proposal=open_proposal)

    if status == 'approved' and open_proposal:
        _close(open_proposal, MappingProposal.APPROVED, mapping.reviewer_id or actor_id)


def add_work_time(identity, mapping, seconds):
    """Record active time ``identity`` spent on ``mapping``; None if there is none to record."""
    from omop_core.models import MappingProposal, MappingWorkTime

    seconds = min(int(seconds), MAX_SECONDS_PER_REPORT)
    if seconds <= 0:
        return None
    proposal = MappingProposal.objects.filter(
        mapping=mapping, proposer=identity, outcome=MappingProposal.PENDING,
    ).order_by('-proposed_at', '-pk').first()
    return MappingWorkTime.objects.create(
        identity=identity, mapping=mapping, proposal=proposal, seconds=seconds)
