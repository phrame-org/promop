"""A direct SLiM-input save reads the scan's evidence (#2885).

A direct edit writes PatientRecord first and does not run the full derivation.
That left `meets_slim` provisional: the record selects kappa and lambda
independently, so it can pair chains from different draws, and it holds only the
newest marrow result, so it can lose an older qualifying one. These tests pin
the narrow read on both edit contracts (native PATCH and `X-Patient-Form: 1`):
the trigger is the field the request wrote, and the overlay is what is still
pending after projection.
"""
from decimal import Decimal
from uuid import uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from omop_core.models import FieldConceptMapping, Measurement
from omop_core.services import patient_record_service
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.write_descriptor import build_writable_field_descriptor
from omop_core.signals import suppress_patient_record_refresh
from patient_portal.models import Identity
from tests.factories import (
    ConceptFactory, MeasurementFactory, ObservationFactory, PatientRecordFactory,
    PersonFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db


def _staff_client(email):
    client = APIClient()
    client.force_authenticate(
        Identity.objects.create_user(email=email, is_staff=True))
    return client


def _url(record):
    return f'/api/v1/patient-records/{record.person_id}/'


def _patch(record, payload, form=False, email=None):
    client = _staff_client(
        email or f'slim-direct-{uuid4().hex}@example.test')
    kwargs = {'HTTP_X_PATIENT_FORM': '1'} if form else {}
    return client.patch(_url(record), payload, format='json', **kwargs)


def _saved(response, form):
    assert response.status_code == 200, response.data
    return response.data['patient_info'] if form else response.data


def _loinc_concept(code, name):
    return ConceptFactory(
        concept_code=code, concept_name=name,
        vocabulary=VocabularyFactory(vocabulary_id='LOINC'),
    )


def _measure(person, code, value, date, unit='mg/L'):
    """A coded Measurement row, the shape the SLiM scan reads."""
    return MeasurementFactory(
        person=person,
        measurement_concept=_loinc_concept(code, f'Lab {code}'),
        measurement_source_value=f'Lab {code}',
        measurement_date=date,
        value_as_number=value,
        unit_source_value=unit,
    )


def _mapping(field, code, name, table='measurement', source=None, unit=None):
    concept = _loinc_concept(code, name)
    return FieldConceptMapping.objects.create(
        field_name=field, concept=concept, omop_table=table,
        source_value=source or f'Lab {code}', status='approved',
        unit=unit or '',
    )


def _mixed_draw_chains(person):
    """Kappa and lambda from different draws: no same-event pair."""
    _measure(person, '36916-5', 300.0, '2023-01-01')
    _measure(person, '33944-0', 1.0, '2024-06-01')


@pytest.mark.parametrize('form', [False, True], ids=['native', 'shared-form'])
def test_a_marrow_save_does_not_pair_mixed_draw_chains(form):
    """A PATCH of clonal_plasma_cells does not divide two chains from different
    draws into a light-chain positive."""
    record = PatientRecordFactory()
    _mixed_draw_chains(record.person)
    refresh_patient_record(record.person)

    response = _patch(record, {'clonal_plasma_cells': '10'}, form=form)
    body = _saved(response, form)

    assert body['meets_slim'] is None
    record.refresh_from_db()
    assert record.meets_slim is None
    assert 'clonal_plasma_cells' in (record.user_edited_fields or [])
    assert refresh_patient_record(record.person).meets_slim is None


def test_a_slim_save_reads_each_snapshot_table_once():
    """The narrow read is the refresh's six snapshot tables, one query each,
    plus the routing lookup; it is not the full extractor path."""
    record = PatientRecordFactory()
    _mixed_draw_chains(record.person)
    refresh_patient_record(record.person)
    tables = (
        'measurement', 'observation', 'condition_occurrence', 'drug_exposure',
        'procedure_occurrence', 'death',
    )

    with CaptureQueriesContext(connection) as ctx:
        response = _patch(record, {'clonal_plasma_cells': '10'})

    assert response.status_code == 200, response.data
    snapshot_queries = {
        table: sum(
            f'FROM "{table}"' in query['sql']
            for query in ctx.captured_queries
        )
        for table in tables
    }
    assert snapshot_queries == {table: 1 for table in tables}


def test_a_shared_form_autosave_does_not_make_echoed_chains_pending():
    """The shared form echoes the whole record. Two imported chains included in
    that echo are not a reader-authored pair, and must not become one when the
    save changes the marrow."""
    record = PatientRecordFactory()
    person = record.person
    _mixed_draw_chains(person)
    refreshed = refresh_patient_record(person)
    assert float(refreshed.kappa_flc) == 300.0
    assert float(refreshed.lambda_flc) == 1.0

    response = _patch(record, {
        'clonal_plasma_cells': '10',
        'kappa_flc': '300',
        'lambda_flc': '1',
    }, form=True)

    assert _saved(response, True)['meets_slim'] is None
    record.refresh_from_db()
    assert record.meets_slim is None
    assert set(record.user_edited_fields or []) == {'clonal_plasma_cells'}
    assert refresh_patient_record(person).meets_slim is None


@pytest.mark.parametrize('form', [False, True], ids=['native', 'shared-form'])
def test_a_chain_save_keeps_an_older_qualifying_marrow(form):
    """A PATCH of one chain keeps the scan's Sixty from an older 65 % marrow,
    which the record's newest-result column no longer holds."""
    record = PatientRecordFactory()
    person = record.person
    _measure(person, '36916-5', 2.0, '2023-01-01')
    _measure(person, '33944-0', 3.0, '2024-06-01')
    _measure(person, '11118-7', 65.0, '2023-01-01', unit='%')
    _measure(person, '11118-7', 15.0, '2024-06-01', unit='%')
    refreshed = refresh_patient_record(person)
    assert float(refreshed.clonal_plasma_cells) == 15.0
    assert refreshed.meets_slim is True

    response = _patch(record, {'kappa_flc': '1'}, form=form)
    body = _saved(response, form)

    assert body['meets_slim'] is True
    record.refresh_from_db()
    assert record.meets_slim is True
    assert refresh_patient_record(person).meets_slim is True


def test_a_projected_chain_is_evidence_not_an_override():
    """A mapped one-chain edit that lands beside its same-event counterpart in
    OMOP completes a real pair. The saved field is confirmed, so it is the
    scan's evidence; passing it as an override would answer unknown."""
    record = PatientRecordFactory()
    person = record.person
    _measure(person, '36916-5', 300.0, timezone.localdate())
    _mapping('lambda_flc', '33944-0', 'Lambda free light chains',
             source='Lab 33944-0', unit='mg/L')
    assert refresh_patient_record(person).meets_slim is None

    response = _patch(record, {'lambda_flc': '2'})
    body = _saved(response, False)

    assert body['meets_slim'] is True
    record.refresh_from_db()
    assert float(record.lambda_flc) == 2.0
    assert 'lambda_flc' not in (record.user_edited_fields or [])
    projected = Measurement.objects.get(
        person=person, measurement_concept__concept_code='33944-0')
    assert projected.measurement_date == timezone.localdate()


def test_a_failed_projection_keeps_the_pending_answer(monkeypatch):
    """A failed projection leaves the field pending, and the pending answer is
    the overlay; the scan's other criterion still comes from OMOP."""
    record = PatientRecordFactory()
    _mixed_draw_chains(record.person)
    _mapping('clonal_plasma_cells', '11118-7',
             'Clonal plasma cells in bone marrow (%)')
    refresh_patient_record(record.person)
    monkeypatch.setattr(
        'omop_core.services.omop_projection.project_single_value',
        lambda *args, **kwargs: False)

    response = _patch(record, {'clonal_plasma_cells': '10'})

    assert _saved(response, False)['meets_slim'] is None
    record.refresh_from_db()
    assert 'clonal_plasma_cells' in (record.user_edited_fields or [])
    assert record.meets_slim is None


def test_a_partially_succeeded_batch_clears_only_the_projected_marker():
    """In one save, the mapped marrow projects and is evidence; the unmapped
    chain stays pending and is the overlay for its own criterion."""
    record = PatientRecordFactory()
    person = record.person
    _measure(person, '36916-5', 250.0, '2023-01-01')
    _measure(person, '33944-0', 1.0, '2024-06-01')
    _mapping('clonal_plasma_cells', '11118-7',
             'Clonal plasma cells in bone marrow (%)')
    refresh_patient_record(person)

    response = _patch(
        record, {'clonal_plasma_cells': '10', 'kappa_flc': '200'})

    assert _saved(response, False)['meets_slim'] is None
    record.refresh_from_db()
    pending = set(record.user_edited_fields or [])
    assert 'kappa_flc' in pending
    assert 'clonal_plasma_cells' not in pending
    assert Measurement.objects.filter(
        person=person, measurement_concept__concept_code='11118-7',
    ).exists()


def test_a_slim_input_does_not_accept_a_result_date_and_reads_nothing(monkeypatch):
    """A date-only SLiM correction is not a reachable outcome: the descriptor
    does not offer a result date for these inputs, so the write is refused
    before the narrow read. Pinned so adding date support later must revisit
    the read."""
    record = PatientRecordFactory()

    def boom(*args, **kwargs):
        raise AssertionError('a refused write must not read the SLiM snapshot')

    monkeypatch.setattr(patient_record_service, '_build_snapshot', boom)

    response = _patch(
        record, {'clonal_plasma_cells': {'value': '65', 'date': '2024-06-01'}})

    assert response.status_code == 400
    assert 'does not accept a result date' in str(response.data['detail'])


def test_a_fully_assessed_negative_reads_false():
    record = PatientRecordFactory()
    person = record.person
    _measure(person, '36916-5', 10.0, '2024-06-01')
    _measure(person, '33944-0', 20.0, '2024-06-01')
    _measure(person, '11118-7', 10.0, '2024-06-01', unit='%')
    assert refresh_patient_record(person).meets_slim is False

    response = _patch(record, {'clonal_plasma_cells': '5'})

    assert _saved(response, False)['meets_slim'] is False


def test_a_pending_explicit_clear_is_not_undone_by_an_older_marrow():
    record = PatientRecordFactory()
    person = record.person
    _measure(person, '11118-7', 65.0, '2023-01-01', unit='%')
    assert refresh_patient_record(person).meets_slim is True

    response = _patch(record, {'clonal_plasma_cells': None})

    assert _saved(response, False)['meets_slim'] is None
    record.refresh_from_db()
    assert record.meets_slim is None
    assert 'clonal_plasma_cells' in (record.user_edited_fields or [])
    assert refresh_patient_record(person).meets_slim is None


@pytest.mark.parametrize('form', [False, True], ids=['native', 'shared-form'])
def test_an_unrelated_edit_reads_no_slim_history_and_keeps_the_markers(form, monkeypatch):
    record = PatientRecordFactory(
        clonal_plasma_cells=Decimal('65'), meets_slim=True)
    record.user_edited_fields = ['clonal_plasma_cells']
    record.save()

    def boom(*args, **kwargs):
        raise AssertionError('an unrelated edit must not read the SLiM snapshot')

    monkeypatch.setattr(patient_record_service, '_build_snapshot', boom)

    # The shared form's autosave echoes the SLiM value; an unchanged echo is
    # written, not an edit, and takes no read either.
    response = _patch(
        record,
        {'ecog_performance_status': 1, 'clonal_plasma_cells': '65'},
        form=form,
    )

    assert _saved(response, form)['meets_slim'] is True
    record.refresh_from_db()
    assert record.clonal_plasma_cells == Decimal('65')
    assert set(record.user_edited_fields or []) == {
        'clonal_plasma_cells', 'ecog_performance_status'}


def test_two_pending_chains_from_separate_saves_are_one_pair():
    """The v35 contract: two pending chains are the reader's pair.

    The record stores concentrations, not draw identity, so two failed
    projections recorded on separate saves are indistinguishable from two
    chains authored together. No same-draw claim is made beyond that.
    """
    record = PatientRecordFactory()
    assert _saved(_patch(record, {'kappa_flc': '300'}), False)['meets_slim'] is None
    assert _saved(_patch(record, {'lambda_flc': '2'}), False)['meets_slim'] is True


def test_an_observation_only_marrow_is_read_by_the_scan():
    """The scan reads a live approved Observation mapping when no Measurement
    row carries the marrow, so the record's 65 % and the verdict agree even
    with nothing pending."""
    person = PersonFactory()
    PatientRecordFactory(person=person)
    concept = _loinc_concept('11118-7', 'Clonal plasma cells in bone marrow (%)')
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value='obs-marrow', observation_date='2024-06-01',
        value_as_number=65.0, unit_source_value='%',
    )
    FieldConceptMapping.objects.create(
        field_name='clonal_plasma_cells', concept=concept,
        omop_table='observation', source_value='obs-marrow', status='approved',
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.clonal_plasma_cells == 65
    assert refreshed.meets_slim is True


def test_an_observation_only_marrow_is_read_live_on_a_chain_edit():
    """A chain edit keeps a live Observation-backed 65 % marrow, as the next
    refresh does. Reading the live mapping, not the stored column, also keeps a
    deleted row from becoming a positive."""
    person = PersonFactory()
    record = PatientRecordFactory(person=person)
    concept = _loinc_concept('11118-7', 'Clonal plasma cells in bone marrow (%)')
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value='obs-marrow', observation_date='2024-06-01',
        value_as_number=65.0, unit_source_value='%',
    )
    FieldConceptMapping.objects.create(
        field_name='clonal_plasma_cells', concept=concept,
        omop_table='observation', source_value='obs-marrow', status='approved',
    )
    assert refresh_patient_record(person).meets_slim is True

    response = _patch(record, {'kappa_flc': '300'})

    assert _saved(response, False)['meets_slim'] is True
    assert refresh_patient_record(person).meets_slim is True


def test_a_projected_edit_agrees_with_the_next_refresh_on_an_observation_marrow():
    """When the save's projection clears its pending marker, the refresh no
    longer has a pending criterion to merge. The scan and the save must both
    still read the live Observation marrow and agree."""
    person = PersonFactory()
    record = PatientRecordFactory(person=person)
    marrow = _loinc_concept('11118-7', 'Clonal plasma cells in bone marrow (%)')
    ObservationFactory(
        person=person, observation_concept=marrow,
        observation_source_value='obs-marrow', observation_date='2024-06-01',
        value_as_number=65.0, unit_source_value='%',
    )
    FieldConceptMapping.objects.create(
        field_name='clonal_plasma_cells', concept=marrow,
        omop_table='observation', source_value='obs-marrow', status='approved',
    )
    _mapping('lambda_flc', '33944-0', 'Lambda free light chains',
             source='Lab 33944-0', unit='mg/L')
    assert refresh_patient_record(person).meets_slim is True

    response = _patch(record, {'lambda_flc': '2'})

    assert _saved(response, False)['meets_slim'] is True
    record.refresh_from_db()
    assert 'lambda_flc' not in (record.user_edited_fields or [])
    assert refresh_patient_record(person).meets_slim is True


def test_a_marrow_edit_projected_into_observation_agrees_with_refresh():
    """A marrow save that projects into an approved Observation mapping is
    evidence the scan reads back in the same save and on the next refresh."""
    person = PersonFactory()
    record = PatientRecordFactory(person=person)
    concept = _loinc_concept('11118-7', 'Clonal plasma cells in bone marrow (%)')
    FieldConceptMapping.objects.create(
        field_name='clonal_plasma_cells', concept=concept,
        omop_table='observation', source_value='obs-marrow', status='approved',
        unit='%',
    )
    assert refresh_patient_record(person).meets_slim is None

    response = _patch(record, {'clonal_plasma_cells': '70'})

    assert _saved(response, False)['meets_slim'] is True
    record.refresh_from_db()
    assert 'clonal_plasma_cells' not in (record.user_edited_fields or [])
    assert refresh_patient_record(person).meets_slim is True


def test_a_pending_value_the_refresh_would_confirm_is_not_an_override():
    """Reverting an earlier chain edit back to the imported 300 must not make
    the save answer Unknown: the next refresh drops the marker by value and
    keeps the same-event pair's True."""
    record = PatientRecordFactory()
    person = record.person
    _measure(person, '36916-5', 300.0, '2024-06-01')
    _measure(person, '33944-0', 1.0, '2024-06-01')
    refreshed = refresh_patient_record(person)
    assert refreshed.meets_slim is True
    record.kappa_flc = Decimal('250')
    record.user_edited_fields = ['kappa_flc']
    record.save()

    response = _patch(record, {'kappa_flc': '300'})

    assert _saved(response, False)['meets_slim'] is True
    record.refresh_from_db()
    assert 'kappa_flc' in (record.user_edited_fields or [])
    assert refresh_patient_record(person).meets_slim is True
    assert 'kappa_flc' not in refresh_patient_record(person).user_edited_fields


def test_a_pending_marrow_equal_to_the_newest_result_keeps_an_older_qualifying_one():
    """The save and the next refresh both drop a pending 15 % that matches the
    newest result, so the older 65 % still establishes Sixty."""
    record = PatientRecordFactory()
    person = record.person
    _measure(person, '11118-7', 65.0, '2023-01-01', unit='%')
    _measure(person, '11118-7', 15.0, '2024-06-01', unit='%')
    refreshed = refresh_patient_record(person)
    assert refreshed.meets_slim is True
    record.clonal_plasma_cells = Decimal('10')
    record.user_edited_fields = ['clonal_plasma_cells']
    record.save()

    response = _patch(record, {'clonal_plasma_cells': '15'})

    assert _saved(response, False)['meets_slim'] is True
    record.refresh_from_db()
    assert 'clonal_plasma_cells' in (record.user_edited_fields or [])
    assert refresh_patient_record(person).meets_slim is True


def test_an_older_observation_marrow_still_establishes_sixty():
    """The Observation-backed marrow follows the Measurement rule: any
    qualifying result counts, while the record shows the newest."""
    person = PersonFactory()
    PatientRecordFactory(person=person)
    concept = _loinc_concept('11118-7', 'Clonal plasma cells in bone marrow (%)')
    for day, value in [('2023-01-01', 70.0), ('2024-06-01', 15.0)]:
        ObservationFactory(
            person=person, observation_concept=concept,
            observation_source_value='obs-marrow', observation_date=day,
            value_as_number=value, unit_source_value='%',
        )
    FieldConceptMapping.objects.create(
        field_name='clonal_plasma_cells', concept=concept,
        omop_table='observation', source_value='obs-marrow', status='approved',
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.clonal_plasma_cells == 15
    assert refreshed.meets_slim is True


def test_a_mapped_marrow_adds_to_the_measurement_evidence():
    """A 70 % result in an approved Observation mapping still establishes
    Sixty beside a 15 % Measurement; the record keeps showing the newest
    Measurement."""
    person = PersonFactory()
    PatientRecordFactory(person=person)
    _measure(person, '11118-7', 15.0, '2023-01-01', unit='%')
    concept = _loinc_concept('11118-7', 'Clonal plasma cells in bone marrow (%)')
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value='obs-marrow', observation_date='2024-06-01',
        value_as_number=70.0, unit_source_value='%',
    )
    FieldConceptMapping.objects.create(
        field_name='clonal_plasma_cells', concept=concept,
        omop_table='observation', source_value='obs-marrow', status='approved',
    )

    refreshed = refresh_patient_record(person)

    assert float(refreshed.clonal_plasma_cells) == 15.0
    assert refreshed.meets_slim is True


def test_an_approved_measurement_mapping_outside_loinc_routing_is_read():
    """A curated code the lab routing does not name can still carry the marrow
    through an approved Measurement mapping."""
    person = PersonFactory()
    PatientRecordFactory(person=person)
    concept = ConceptFactory(
        concept_code='LOCAL-MARROW', concept_name='Local marrow',
        vocabulary=VocabularyFactory(vocabulary_id='SNOMED'),
    )
    FieldConceptMapping.objects.create(
        field_name='clonal_plasma_cells', concept=concept,
        omop_table='measurement', source_value='Local marrow',
        status='approved',
    )
    MeasurementFactory(
        person=person, measurement_concept=concept,
        measurement_source_value='Local marrow', measurement_date='2024-06-01',
        value_as_number=65.0, unit_source_value='%',
    )

    refreshed = refresh_patient_record(person)

    assert float(refreshed.clonal_plasma_cells) == 65.0
    assert refreshed.meets_slim is True


def test_a_mapped_observation_chain_is_confirmed_before_the_overlay():
    """A pending chain the refresh would confirm from a mapped Observation is
    not an override; only the genuinely unbacked chain remains."""
    person = PersonFactory()
    record = PatientRecordFactory(person=person)
    concept = _loinc_concept('36916-5', 'Kappa free light chains')
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value='obs-kappa', observation_date='2024-06-01',
        value_as_number=300.0, unit_source_value='mg/L',
    )
    FieldConceptMapping.objects.create(
        field_name='kappa_flc', concept=concept, omop_table='observation',
        source_value='obs-kappa', status='approved',
    )
    record.kappa_flc = Decimal('300')
    record.lambda_flc = Decimal('1')
    record.user_edited_fields = ['kappa_flc', 'lambda_flc']
    record.save()

    response = _patch(record, {'clonal_plasma_cells': '10'})

    assert _saved(response, False)['meets_slim'] is None
    assert refresh_patient_record(person).meets_slim is None


def test_a_pending_value_confirms_at_the_column_precision():
    """A pending 15.00 confirms against a derived 15.004 at the column's two
    decimals, exactly as the refresh's own comparison does."""
    record = PatientRecordFactory()
    person = record.person
    _measure(person, '11118-7', 65.0, '2023-01-01', unit='%')
    _measure(person, '11118-7', 15.004, '2024-06-01', unit='%')
    assert refresh_patient_record(person).meets_slim is True
    record.clonal_plasma_cells = Decimal('10')
    record.user_edited_fields = ['clonal_plasma_cells']
    record.save()

    response = _patch(record, {'clonal_plasma_cells': '15'})

    assert _saved(response, False)['meets_slim'] is True
    assert refresh_patient_record(person).meets_slim is True


def test_a_mapping_reads_only_its_declared_table():
    """An approved Measurement mapping is not satisfied by an identical key in
    Observation; the refresh's curated reader keeps the same rule."""
    person = PersonFactory()
    PatientRecordFactory(person=person)
    concept = _loinc_concept('LOCAL-MARROW', 'Local marrow')
    FieldConceptMapping.objects.create(
        field_name='clonal_plasma_cells', concept=concept,
        omop_table='measurement', source_value='Local marrow',
        status='approved',
    )
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value='Local marrow', observation_date='2024-06-01',
        value_as_number=70.0, unit_source_value='%',
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.clonal_plasma_cells is None
    assert refreshed.meets_slim is None


def test_a_text_marrow_result_is_evidence_but_not_the_displayed_value():
    """A newer mapped text 15 is criterion evidence beside a numeric 70, but
    the column shows 70; a pending 15 is not confirmed against it."""
    person = PersonFactory()
    record = PatientRecordFactory(person=person)
    _measure(person, '11118-7', 70.0, '2023-01-01', unit='%')
    MeasurementFactory(
        person=person,
        measurement_concept=_loinc_concept(
            '11118-7', 'Clonal plasma cells in bone marrow (%)'),
        measurement_source_value='Lab 11118-7',
        measurement_date='2024-06-01', unit_source_value='%',
        value_as_string='15', value_as_number=None,
    )
    refreshed = refresh_patient_record(person)
    assert float(refreshed.clonal_plasma_cells) == 70.0
    assert refreshed.meets_slim is True
    record.clonal_plasma_cells = Decimal('10')
    record.user_edited_fields = ['clonal_plasma_cells']
    record.save()

    response = _patch(record, {'clonal_plasma_cells': '15'})

    assert _saved(response, False)['meets_slim'] is None
    assert refresh_patient_record(person).meets_slim is None


def test_observation_chains_are_not_paired_by_an_edit():
    """Only Measurement rows form the scan's same-event pair. A record filled
    from approved Observation mappings keeps both chains, but an edit must not
    pair them: the refresh answers unknown there, and so must the save."""
    record = PatientRecordFactory()
    person = record.person
    for field, code, source, value in [
        ('kappa_flc', '36916-5', 'obs-kappa', 300.0),
        ('lambda_flc', '33944-0', 'obs-lambda', 1.0),
    ]:
        concept = _loinc_concept(code, f'Lab {code}')
        ObservationFactory(
            person=person, observation_concept=concept,
            observation_source_value=source, observation_date='2024-06-01',
            value_as_number=value, value_as_string=str(value),
        )
        FieldConceptMapping.objects.create(
            field_name=field, concept=concept, omop_table='observation',
            source_value=source, status='approved',
        )
    refreshed = refresh_patient_record(person)
    assert float(refreshed.kappa_flc) == 300.0
    assert float(refreshed.lambda_flc) == 1.0
    assert refreshed.meets_slim is None

    response = _patch(record, {'clonal_plasma_cells': '10'})

    assert _saved(response, False)['meets_slim'] is None


def test_a_deleted_marrow_row_is_not_resurrected_by_the_edit_fallback():
    """The record still holds the previous marrow value after an OMOP row is
    deleted without a refresh; an edit must not turn it into a positive."""
    record = PatientRecordFactory()
    person = record.person
    marrow = _measure(person, '11118-7', 65.0, '2024-06-01', unit='%')
    assert refresh_patient_record(person).meets_slim is True
    with suppress_patient_record_refresh():
        marrow.delete()

    response = _patch(record, {'kappa_flc': '300'})

    assert _saved(response, False)['meets_slim'] is None
    record.refresh_from_db()
    assert float(record.clonal_plasma_cells) == 65.0


def test_meets_slim_stays_a_computed_tri_state():
    entry = build_writable_field_descriptor()['meets_slim']
    assert entry['kind'] == 'computed'
    assert entry['writable'] is False
    assert entry.get('tri_state') is True
