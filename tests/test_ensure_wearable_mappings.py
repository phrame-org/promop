"""``ensure_wearable_mappings``: the deploy step that loads the wearable mapping rows a
database is missing (#3317), and the check that every code ingest can emit has a seed row."""
from io import StringIO

import pytest
from django.core.management import call_command

from omop_core.models import Concept, SourceCodeConceptMapping as SCCM
from omop_core.services import wearable_mapping_seeds as seeds
from tests.factories import ConceptFactory, VocabularyFactory

pytestmark = pytest.mark.django_db

GARMIN_STEPS = ('Garmin', 'steps')


def _load_concepts(skip=()):
    """Every concept the seeders propose, except the vocabularies in *skip*."""
    for vocabulary, code in sorted({row.target for row in seeds.seed_rows() if row.target}):
        if vocabulary in skip or Concept.objects.filter(vocabulary_id=vocabulary, concept_code=code).exists():
            continue
        VocabularyFactory(vocabulary_id=vocabulary) if vocabulary != 'LOINC' else None
        ConceptFactory(vocabulary_id=vocabulary, concept_code=code, concept_name=code,
                       domain_id='Measurement', standard_concept='S')
    # The units the rows name: a row waits for its UCUM unit as it does for its target.
    if 'UCUM' not in skip:
        from omop_core.management.commands.seed_openwearables_mappings import UCUM_BY_UNIT
        VocabularyFactory(vocabulary_id='UCUM') if not Concept.objects.filter(vocabulary_id='UCUM').exists() else None
        from omop_core.models import Domain
        Domain.objects.get_or_create(
            domain_id='Unit', defaults=dict(domain_name='Unit', domain_concept_id=0))
        for code in sorted(set(UCUM_BY_UNIT.values())):
            if not Concept.objects.filter(vocabulary_id='UCUM', concept_code=code).exists():
                ConceptFactory(vocabulary_id='UCUM', concept_code=code, concept_name=code,
                               domain_id='Unit', standard_concept='S')


def _ensure(*args):
    out, err = StringIO(), StringIO()
    try:
        call_command('ensure_wearable_mappings', *args, stdout=out, stderr=err)
        code = 0
    except SystemExit as exit_:
        code = exit_.code
    return code, out.getvalue(), err.getvalue()


def _row(vocabulary, code):
    return SCCM.objects.get(organization=None, source_vocabulary_id=vocabulary, source_code=code)


@pytest.fixture
def loaded():
    _load_concepts()


def test_a_missing_row_is_created(loaded):
    assert not SCCM.objects.filter(organization=None, source_vocabulary_id='Garmin').exists()
    code, out, _err = _ensure()
    assert code == 0
    assert _row(*GARMIN_STEPS).target_concept.concept_code == '55423-8'
    assert 'created: Garmin:steps' in out
    # Every row the seeders hold is there, and the check agrees.
    assert {row.key for row in seeds.seed_rows()} <= {
        (vocabulary, code) for vocabulary, code in SCCM.objects.filter(
            organization=None).values_list('source_vocabulary_id', 'source_code')}
    assert _ensure('--check')[0] == 0


def test_only_the_missing_row_is_created(loaded):
    _ensure()
    total = SCCM.objects.count()
    _row('Whoop', 'whoop_sleep_efficiency').delete()
    code, out, _err = _ensure()
    assert code == 0 and SCCM.objects.count() == total
    assert 'created: Whoop:whoop_sleep_efficiency' in out
    assert 'Wearable mappings: 1 created' in out


def test_a_row_that_exists_is_never_changed(loaded):
    _ensure()
    other = Concept.objects.exclude(concept_code='55423-8').first()
    edited = _row(*GARMIN_STEPS)
    SCCM.objects.filter(pk=edited.pk).update(
        status='rejected', target_concept=other, source_code_description='curated',
        category='', metric_key='', source_unit_evidence=[])
    approved = _row('Oura', 'oura_steps')
    SCCM.objects.filter(pk=approved.pk).update(status='approved', source_code_description='kept')
    _row('Whoop', 'whoop_sleep_efficiency').delete()
    before = {pk: values for pk, *values in SCCM.objects.order_by('pk').values_list(
        'pk', 'status', 'target_concept_id', 'source_code_description', 'category',
        'metric_key', 'source_unit_evidence', 'updated_at')}
    _ensure()
    after = {pk: values for pk, *values in SCCM.objects.filter(pk__in=before).order_by('pk').values_list(
        'pk', 'status', 'target_concept_id', 'source_code_description', 'category',
        'metric_key', 'source_unit_evidence', 'updated_at')}
    assert after == before
    assert _row(*GARMIN_STEPS).status == 'rejected' and _row(*GARMIN_STEPS).category == ''


def test_a_code_queued_without_a_destination_is_not_filled_or_approved(loaded):
    # Not a device import's own queue row (no ``wearable-import`` stamp): see #3373 below.
    queued = SCCM.objects.create(
        organization=None, source_vocabulary_id='Garmin', source_code='sleep_awake',
        status='proposed', target_concept=None, origin='import', source='HealthKey')
    _ensure()
    queued.refresh_from_db()
    assert queued.target_concept_id is None and queued.status == 'proposed'
    assert queued.source_unit_evidence == [] and queued.metric_key == ''


# ── A code a device import queued before its seed row existed (#3373) ──────────────────

OURA_TOTAL = ('Oura', 'oura_total_energy')        # seeded approved, at LOINC 41979-6
OURA_STEPS = ('Oura', 'oura_steps')               # seeded proposed


def _import_queues(device, metric):
    """What a sync does on meeting a metric no mapping row holds: the code is queued."""
    from omop_core.services import wearable_rows
    codes = wearable_rows.device_codes(device, [metric])
    assert wearable_rows.queue_unmapped(codes.values()) == 1
    return _row(codes[metric].vocabulary, codes[metric].source_code)


def test_a_code_an_import_queued_is_given_the_seeds_destination_and_approved(loaded):
    queued = _import_queues('oura', 'total_energy')
    assert (queued.status, queued.target_concept_id, queued.origin_system) == ('proposed', None, 'wearable-import')
    assert _ensure('--check')[0] == 1                # the deploy would adopt it
    code, out, _err = _ensure()
    queued.refresh_from_db()
    assert code == 0 and 'adopted: Oura:oura_total_energy' in out and '1 adopted' in out
    assert queued.status == 'approved' and queued.target_concept.concept_code == '41979-6'
    assert queued.destination_vocabulary_id == 'LOINC' and queued.omop_table == 'measurement'
    assert queued.origin_system == 'phrame-wearables-oura' and queued.metric_key == 'total_energy'
    assert queued.category and queued.measure_class and queued.source_unit_evidence
    assert queued.source_code_description not in ('', 'total energy')    # the seed's, not the placeholder
    assert queued.reviewer_id is None and queued.proposed_by_id is None
    assert _ensure('--check')[0] == 0
    # ... and it is the row the seed would have created, so the next run leaves it alone.
    stamp = queued.updated_at
    assert '0 adopted' in _ensure()[1]
    queued.refresh_from_db()
    assert queued.updated_at == stamp


def test_a_queued_code_the_seed_proposes_is_filled_and_stays_proposed(loaded):
    queued = _import_queues('oura', 'steps')
    _ensure()
    queued.refresh_from_db()
    assert queued.status == 'proposed' and queued.target_concept.concept_code == '55423-8'
    assert queued.origin_system == 'phrame-wearables-oura'


def test_a_queued_code_a_full_seed_run_filled_is_approved_where_the_seed_approves(loaded):
    """Staging's state: the destination was filled while the row was still proposed."""
    queued = _import_queues('oura', 'total_energy')
    queued.target_concept = Concept.objects.get(vocabulary_id='LOINC', concept_code='41979-6')
    queued.save(update_fields=['target_concept'])
    _ensure()
    queued.refresh_from_db()
    assert queued.status == 'approved'


@pytest.mark.parametrize('touch', [
    dict(status='rejected'),
    dict(origin_system=''),                           # a curator cleared the destination
    dict(origin_system='curator'),
    dict(curator_note_at='2026-12-01T00:00:00Z'),
    dict(target='55423-8'),                           # somebody chose another concept
])
def test_a_queued_code_somebody_touched_is_left_alone(loaded, touch):
    queued = _import_queues('oura', 'total_energy')
    target = touch.pop('target', None)
    if target:
        touch['target_concept'] = Concept.objects.get(vocabulary_id='LOINC', concept_code=target)
    SCCM.objects.filter(pk=queued.pk).update(**touch)
    before = SCCM.objects.filter(pk=queued.pk).values().get()
    code, out, _err = _ensure()
    assert code == 0 and '0 adopted' in out
    assert SCCM.objects.filter(pk=queued.pk).values().get() == before
    assert _ensure('--check')[0] == 0                 # nothing a run would do


def test_a_queued_code_a_person_proposed_or_reviewed_is_left_alone(loaded):
    from patient_portal.models import Identity
    curator = Identity.objects.create_user(email='curator@seed.test', password='pw')
    for field in ('proposed_by', 'reviewer', 'updated_by'):      # updated_by: any curator's save
        SCCM.objects.filter(organization=None, source_vocabulary_id='Oura').delete()
        queued = _import_queues('oura', 'total_energy')
        SCCM.objects.filter(pk=queued.pk).update(**{field: curator})
        _ensure()
        queued.refresh_from_db()
        assert (queued.status, queued.target_concept_id) == ('proposed', None), field


def test_a_queued_code_whose_concept_is_not_loaded_waits(db):
    _load_concepts(skip={'LOINC'})
    queued = _import_queues('oura', 'total_energy')
    code, out, _err = _ensure()
    queued.refresh_from_db()
    assert code == 0 and '0 adopted' in out
    assert (queued.status, queued.target_concept_id) == ('proposed', None)
    _load_concepts()
    _ensure()
    queued.refresh_from_db()
    assert queued.status == 'approved'


def test_an_adopted_codes_stored_readings_follow_it(loaded, django_capture_on_commit_callbacks, settings):
    """The readings stored while the code had no destination are re-pointed, a
    provisional one made real, and another patient's hospital row of the same
    spelling is not touched."""
    from datetime import date
    from omop_core.models import Measurement, PatientSourceCode
    from tests.factories import MeasurementFactory, PersonFactory

    settings.CELERY_BROKER_URL = ''
    wearable_type = _clinical_world()
    hospital_type = ConceptFactory(concept_code='LAB-TYPE')
    target = Concept.objects.get(vocabulary_id='LOINC', concept_code='41979-6')
    wearer, other = PersonFactory(), PersonFactory()
    PatientSourceCode.objects.create(
        person=wearer, source_vocabulary_id='Oura', source_value='oura_total_energy',
        omop_table='measurement', occurrence_count=2)

    def reading(person, day, type_concept, concept_id=0, **more):
        return MeasurementFactory(
            person=person, measurement_concept_id=concept_id, measurement_date=date(2026, 12, day),
            measurement_source_value='oura_total_energy', measurement_type_concept=type_concept,
            value_as_number=2500, **more)

    unresolved = reading(wearer, 20, wearable_type)
    provisional = reading(wearer, 21, wearable_type, concept_id=target.concept_id, confidence=70)
    hospital = reading(other, 20, hospital_type)
    _import_queues('oura', 'total_energy')

    with django_capture_on_commit_callbacks(execute=True):
        _ensure()

    unresolved.refresh_from_db(), provisional.refresh_from_db(), hospital.refresh_from_db()
    assert unresolved.measurement_concept_id == target.concept_id and unresolved.confidence is None
    assert provisional.measurement_concept_id == target.concept_id and provisional.confidence is None
    assert hospital.measurement_concept_id == 0
    assert Measurement.objects.filter(measurement_source_value='oura_total_energy').count() == 3


def _clinical_world():
    """The no-concept row and the two type concepts a stored reading needs."""
    from omop_core.services.mappings import WEARABLE_TYPE_CONCEPT_ID
    if not Concept.objects.filter(concept_id=0).exists():
        ConceptFactory(concept_id=0, concept_name='No matching concept', concept_code='0',
                       vocabulary=VocabularyFactory(vocabulary_id='None'), standard_concept=None)
    return (Concept.objects.filter(concept_id=WEARABLE_TYPE_CONCEPT_ID).first()
            or ConceptFactory(concept_id=WEARABLE_TYPE_CONCEPT_ID, concept_code='PSR'))


def test_readings_the_import_filed_in_the_other_table_are_moved_and_re_pointed(
        loaded, django_capture_on_commit_callbacks, settings):
    from datetime import date
    from omop_core.models import Measurement, Observation, PatientSourceCode
    from tests.factories import ObservationFactory, PersonFactory

    settings.CELERY_BROKER_URL = ''
    wearable_type = _clinical_world()
    target = Concept.objects.get(vocabulary_id='LOINC', concept_code='41979-6')
    wearer = PersonFactory()
    PatientSourceCode.objects.create(
        person=wearer, source_vocabulary_id='Oura', source_value='oura_total_energy',
        omop_table='observation', occurrence_count=1)
    ObservationFactory(
        person=wearer, observation_concept_id=0, observation_date=date(2026, 12, 20),
        observation_source_value='oura_total_energy', observation_type_concept=wearable_type,
        value_as_number=2500)
    queued = _import_queues('oura', 'total_energy')
    SCCM.objects.filter(pk=queued.pk).update(omop_table='observation')

    with django_capture_on_commit_callbacks(execute=True):
        _ensure()

    queued.refresh_from_db()
    assert (queued.status, queued.omop_table) == ('approved', 'measurement')
    assert not Observation.objects.filter(person=wearer, observation_source_value='oura_total_energy').exists()
    moved = Measurement.objects.get(person=wearer, measurement_source_value='oura_total_energy')
    assert moved.measurement_concept_id == target.concept_id and float(moved.value_as_number) == 2500
    assert PatientSourceCode.objects.get(person=wearer, source_value='oura_total_energy').omop_table == 'measurement'


def test_a_full_seed_run_adopts_the_same_row_and_re_points_once(
        loaded, django_capture_on_commit_callbacks, settings):
    """What the vocabulary load runs: no ``--create-only``. The older blocks that follow
    the adoption find the row already the seed's and leave it."""
    from datetime import date
    from omop_core.models import PatientSourceCode
    from tests.factories import MeasurementFactory, PersonFactory

    settings.CELERY_BROKER_URL = ''
    wearable_type = _clinical_world()
    target = Concept.objects.get(vocabulary_id='LOINC', concept_code='41979-6')
    wearer = PersonFactory()
    PatientSourceCode.objects.create(
        person=wearer, source_vocabulary_id='Oura', source_value='oura_total_energy',
        omop_table='measurement', occurrence_count=1)
    stored = MeasurementFactory(
        person=wearer, measurement_concept_id=0, measurement_date=date(2026, 12, 20),
        measurement_source_value='oura_total_energy', measurement_type_concept=wearable_type,
        value_as_number=2500)
    queued = _import_queues('oura', 'total_energy')
    untouched_elsewhere = SCCM.objects.create(          # not an import's row: the old path
        organization=None, source_vocabulary_id='Garmin', source_code='sleep_awake',
        status='proposed', target_concept=None)

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        call_command('seed_wearable_device_mappings', verbosity=0, stdout=StringIO())

    queued.refresh_from_db(), stored.refresh_from_db(), untouched_elsewhere.refresh_from_db()
    assert queued.status == 'approved' and queued.origin_system == 'phrame-wearables-oura'
    assert stored.measurement_concept_id == target.concept_id
    # one re-point, for the one adopted row, and the holders' derivation after it
    assert [callback.__qualname__.split('.')[0] for callback in callbacks] == ['queue_repoints', 'Command']
    assert untouched_elsewhere.target_concept.concept_code == '93828-2'     # filled as before
    assert untouched_elsewhere.status == 'proposed'


def test_the_holders_of_an_adopted_approval_are_derived_after_the_re_point(
        loaded, django_capture_on_commit_callbacks, settings, monkeypatch):
    """The re-point marks a record stale and derives nothing, and a sync derives only
    when it stored something new: without this the 30-day field waits for a changed day."""
    from omop_core import tasks
    from omop_core.models import PatientSourceCode
    from tests.factories import PersonFactory

    queued_tasks = []
    monkeypatch.setattr(tasks.repoint_mapping_rows_task, 'delay',
                        lambda mapping_id: queued_tasks.append(('repoint', mapping_id)))
    monkeypatch.setattr(tasks.refresh_patient_record_task, 'apply_async',
                        lambda args, countdown: queued_tasks.append(('derive', args[0], countdown)))
    settings.CELERY_BROKER_URL = 'redis://broker.invalid/0'
    wearer, bystander = PersonFactory(), PersonFactory()
    for code in ('oura_total_energy', 'oura_sleep_efficiency'):       # both seeded approved
        PatientSourceCode.objects.create(
            person=wearer, source_vocabulary_id='Oura', source_value=code,
            omop_table='measurement', occurrence_count=1)
    PatientSourceCode.objects.create(                                   # a proposed seed: no derivation
        person=bystander, source_vocabulary_id='Oura', source_value='oura_steps',
        omop_table='observation', occurrence_count=1)
    total = _import_queues('oura', 'total_energy')
    efficiency = _import_queues('oura', 'sleep_efficiency')
    _import_queues('oura', 'steps')

    with django_capture_on_commit_callbacks(execute=True):
        _ensure()

    # one derivation for the wearer, however many of her codes were adopted, after the re-points
    assert sorted(queued_tasks[:2]) == sorted([('repoint', total.pk), ('repoint', efficiency.pk)])
    assert queued_tasks[2:] == [('derive', wearer.person_id, 180)]

    # with no worker nothing is derived in the deploy
    queued_tasks.clear()
    settings.CELERY_BROKER_URL = ''
    SCCM.objects.filter(pk=total.pk).update(
        status='proposed', target_concept=None, origin_system='wearable-import')
    with django_capture_on_commit_callbacks(execute=True):
        _ensure()
    assert _row(*OURA_TOTAL).status == 'approved' and queued_tasks == []


def test_a_destination_a_curator_removed_is_not_put_back_by_a_full_seed_run(loaded):
    """``clear_destination`` leaves the row proposed, with no destination, proposer or
    reviewer, and stamps who saved it: the vocabulary load's seed run must not undo it."""
    from patient_portal.models import Identity
    curator = Identity.objects.create_user(email='remover@seed.test', password='pw')
    _ensure()
    for vocabulary, code in (OURA_TOTAL, OURA_STEPS):                    # an approved seed, a proposed one
        SCCM.objects.filter(organization=None, source_vocabulary_id=vocabulary, source_code=code).update(
            status='proposed', target_concept=None, destination_vocabulary_id='',
            origin_system='', updated_by=curator)
    call_command('seed_wearable_device_mappings', verbosity=0, stdout=StringIO())
    for vocabulary, code in (OURA_TOTAL, OURA_STEPS):
        row = _row(vocabulary, code)
        assert (row.status, row.target_concept_id) == ('proposed', None), code


def test_a_second_run_creates_nothing(loaded):
    _ensure()
    total = SCCM.objects.count()
    code, out, _err = _ensure()
    assert code == 0 and SCCM.objects.count() == total
    assert 'Wearable mappings: 0 created' in out


def test_a_row_whose_concept_is_not_loaded_is_skipped_and_reported():
    _load_concepts(skip={'phrame-wearable'})
    code, out, _err = _ensure()
    assert code == 0
    assert not SCCM.objects.filter(organization=None, source_vocabulary_id='Garmin',
                                   source_code='sleep_efficiency').exists()
    assert 'waiting, concept not loaded: Garmin:sleep_efficiency' in out
    assert _row(*GARMIN_STEPS)
    # Once the concept is loaded, the next run adds it.
    _load_concepts()
    _ensure()
    assert _row('Garmin', 'sleep_efficiency').target_concept.concept_code == 'phrame-wear-sleep-efficiency'


def test_with_no_vocabulary_loaded_a_run_succeeds_and_creates_no_unmapped_rows():
    code, out, _err = _ensure()
    assert code == 0
    # Nothing is created without the concept it is proposed at.
    assert not SCCM.objects.filter(organization=None, source_vocabulary_id__in=['Garmin', 'Oura']).exists()
    assert not SCCM.objects.filter(organization=None, target_concept__isnull=True,
                                   source_vocabulary_id='OpenWearables',
                                   source_code__in=[r.code for r in seeds.seed_rows()
                                                    if r.vocabulary == 'OpenWearables' and r.target]).exists()
    assert 'waiting, concept not loaded' in out


def test_check_exits_1_while_loadable_rows_are_missing_and_writes_nothing(loaded):
    code, out, _err = _ensure('--check')
    assert code == 1 and 'missing: Garmin:steps' in out
    assert not SCCM.objects.exists()


def test_check_passes_when_nothing_but_unloadable_rows_are_missing():
    _load_concepts(skip={'phrame-wearable'})
    _ensure()
    code, out, _err = _ensure('--check')
    assert code == 0 and 'waiting, concept not loaded' in out
    assert _ensure('--check', '--strict')[0] == 1


# ── Every code ingest can emit has a seed row ───────────────────────────────

def test_every_code_ingest_can_emit_has_a_seed_row():
    assert seeds.uncovered_codes() == []


def test_known_unseeded_codes_are_still_unseeded():
    held = {row.key for row in seeds.seed_rows()}
    assert not seeds.KNOWN_UNSEEDED & held, 'seeded now: remove it from KNOWN_UNSEEDED'
    assert seeds.KNOWN_UNSEEDED <= seeds.emitted_codes()


def test_the_emitted_codes_include_each_devices_codes():
    emitted = seeds.emitted_codes()
    assert {('Garmin', 'steps'), ('Oura', 'oura_sleep_efficiency'), ('Whoop', 'whoop_sleep_debt'),
            ('Apple', 'HKQuantityTypeIdentifierStepCount'),
            ('HealthConnect', 'SleepSessionRecord#rem')} <= emitted
    assert ('Oura', 'oura_heart_rate') not in emitted


def test_a_code_without_a_seed_row_is_found_and_fails_the_check(monkeypatch, loaded):
    rows = [row for row in seeds.seed_rows() if row.key != ('Garmin', 'sleep_efficiency')]
    monkeypatch.setattr(seeds, 'seed_rows', lambda: rows)
    assert seeds.uncovered_codes() == [('Garmin', 'sleep_efficiency')]
    _ensure()
    code, _out, err = _ensure('--check')
    assert code == 1 and 'No seed row for Garmin:sleep_efficiency' in err


def test_the_seeders_own_distinct_source_codes():
    """No (vocabulary, code) is held by two seeders (#3338): one owner per wearable source code."""
    from omop_core.services.wearable_mapping_seeds import overlapping_codes
    assert overlapping_codes() == {}
