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
    queued = SCCM.objects.create(
        organization=None, source_vocabulary_id='Garmin', source_code='sleep_awake',
        status='proposed', target_concept=None, origin='import', source='HealthKey')
    _ensure()
    queued.refresh_from_db()
    assert queued.target_concept_id is None and queued.status == 'proposed'
    assert queued.source_unit_evidence == [] and queued.metric_key == ''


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
