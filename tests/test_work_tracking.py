"""The proposal history behind ProMap's Work Tracking."""
import importlib

import pytest
from django.apps import apps
from django.db import connection

from omop_core.models import MappingProposal, MappingWorkTime, SourceCodeConceptMapping
from omop_core.services.work_tracking import add_work_time
from patient_portal.models import Identity

pytestmark = pytest.mark.django_db


@pytest.fixture
def ana():
    return Identity.objects.create_user(email='ana@example.test', password=None)


@pytest.fixture
def ben():
    return Identity.objects.create_user(email='ben@example.test', password=None)


def _propose(user, concept_id=1001, code='1'):
    return SourceCodeConceptMapping.objects.create(
        source_code=code, source_vocabulary_id='LOINC', target_concept_id=concept_id,
        status='proposed', proposed_by=user, created_by=user, updated_by=user,
    )


def _save(mapping, user, **values):
    for field, value in values.items():
        setattr(mapping, field, value)
    mapping.updated_by = user
    mapping.save()


def _history(mapping):
    return list(mapping.proposals.order_by('proposed_at', 'pk').values_list(
        'proposer_id', 'concept_id', 'outcome'))


def test_a_second_persons_approval(ana, ben):
    mapping = _propose(ana)
    _save(mapping, ben, status='approved', reviewer=ben)
    assert _history(mapping) == [(ana.pk, 1001, 'approved')]
    assert mapping.proposals.get().reviewer_id == ben.pk


def test_a_second_persons_rejection_and_the_proposers_own(ana, ben):
    rejected, withdrawn = _propose(ana, code='1'), _propose(ana, code='2')
    _save(rejected, ben, status='rejected')
    _save(withdrawn, ana, status='rejected')
    assert _history(rejected) == [(ana.pk, 1001, 'rejected')]
    assert _history(withdrawn) == [(ana.pk, 1001, 'withdrawn')]


def test_changing_the_concept_keeps_the_first_proposal_as_changed(ana, ben):
    mapping = _propose(ana)
    _save(mapping, ben, target_concept_id=2002, proposed_by=ben)
    assert _history(mapping) == [(ana.pk, 1001, 'changed'), (ben.pk, 2002, 'pending')]


def test_a_machine_moving_the_destination_is_not_an_error(ana, ben):
    mapping = _propose(ana)
    _save(mapping, ben, target_concept_id=2002, proposed_by=None)
    assert _history(mapping) == [(ana.pk, 1001, 'superseded')]


def test_a_save_that_changes_nothing_adds_nothing(ana):
    mapping = _propose(ana)
    _save(mapping, ana, notes='a note')
    assert _history(mapping) == [(ana.pk, 1001, 'pending')]


def test_an_approval_taken_back_can_still_be_rejected(ana, ben):
    mapping = _propose(ana)
    _save(mapping, ben, status='approved', reviewer=ben)
    _save(mapping, ben, status='proposed', reviewer=None)
    _save(mapping, ben, status='rejected')
    assert _history(mapping) == [(ana.pk, 1001, 'rejected')]


def test_time_joins_the_open_proposal_whenever_it_is_reported(ana, ben):
    unsaved = SourceCodeConceptMapping.objects.create(
        source_code='9', source_vocabulary_id='LOINC', status='proposed')
    add_work_time(ana, unsaved, 30)
    _save(unsaved, ana, target_concept_id=1001, proposed_by=ana)
    add_work_time(ana, unsaved, 12)
    add_work_time(ben, unsaved, 50)
    proposal = unsaved.proposals.get()
    assert sorted(proposal.work_time.values_list('seconds', flat=True)) == [12, 30]
    assert MappingWorkTime.objects.get(identity=ben).proposal is None


def test_time_is_capped_and_never_negative(ana):
    mapping = _propose(ana)
    assert add_work_time(ana, mapping, 10_000).seconds == 3600
    assert add_work_time(ana, mapping, -5) is None


def test_backfill_reads_the_outcome_from_the_row(ana, ben):
    approved, rejected = _propose(ana, code='1'), _propose(ana, code='2')
    _save(approved, ben, status='approved', reviewer=ben)
    _save(rejected, ben, status='rejected')
    MappingProposal.objects.all().delete()
    migration = importlib.import_module('omop_core.migrations.0436_backfill_mapping_proposals')

    class Editor:
        pass

    Editor.connection = connection
    migration.backfill(apps, Editor())
    assert _history(approved) == [(ana.pk, 1001, 'approved')]
    assert _history(rejected) == [(ana.pk, 1001, 'rejected')]
