"""
Tests for the benchmark_eligibility_search management command.

Covers:
  - The three statements (projection, raw correlated, raw set-based) find the
    same patients over a small fixture cohort, and leave out one who fails a
    criterion.
  - A raw result that differs from the projection's is an error, not a number.
  - The criteria list, the statement shapes and the option checks.
"""
import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from omop_core.management.commands import benchmark_eligibility_search as bench
from omop_core.management.commands.benchmark_trial_eligibility import is_benchmark_database
from omop_core.models import Concept, PatientRecord, ProcedureOccurrence
from omop_oncology.models import Episode, EpisodeEvent
from tests.factories import (
    ConceptFactory,
    ConditionOccurrenceFactory,
    DrugExposureFactory,
    MeasurementFactory,
    ObservationFactory,
    PatientRecordFactory,
    PersonFactory,
)


pytestmark = pytest.mark.django_db

_LABS = {
    '718-7': 10.2, '2160-0': 1.1, '2164-2': 64.0, '17861-6': 9.4,
    '1975-2': 0.84, '1920-8': 31, '1742-6': 28, '1751-7': 3.6,
}


def _concept(code, name=None, concept_id=None):
    found = Concept.objects.filter(concept_code=code).first()
    if found:
        return found
    extra = {'concept_id': concept_id} if concept_id else {}
    return ConceptFactory(concept_code=code, concept_name=name or code, **extra)


def _seed_patient(*, hemoglobin=10.2, ast=31, transplant=True):
    """A patient who meets all 20 criteria unless an argument says otherwise."""
    person = PersonFactory(year_of_birth=1960)
    PatientRecordFactory(person=person)
    ConditionOccurrenceFactory(
        person=person, condition_concept=_concept('MM-1', 'Multiple myeloma'),
        condition_source_value='Multiple Myeloma',
    )
    for code, value in {**_LABS, '718-7': hemoglobin, '1920-8': ast}.items():
        MeasurementFactory(person=person, measurement_concept=_concept(code),
                           measurement_source_value=code, value_as_number=value)
    for code, value in (('777-3', 142.0), ('6690-2', 5.1)):
        MeasurementFactory(person=person, measurement_concept=_concept(code), measurement_source_value=code,
                           value_as_number=value, unit_source_value='10*3/uL')
    for code, value in (('89247-1', 1), ('89243-0', 80), ('hko:meets-crab-criteria', 1)):
        ObservationFactory(person=person, observation_concept=_concept(code),
                           observation_source_value=code, value_as_number=value)
    ObservationFactory(person=person, observation_concept=_concept('hko:r-iss-stage'),
                       observation_source_value='hko:r-iss-stage', value_as_string='R-ISS II')

    exposure = DrugExposureFactory(
        person=person, drug_concept=_concept('DARA', 'daratumumab', bench.DARATUMUMAB))
    episode = Episode.objects.create(
        episode_id=person.person_id * 10 + 1, person=person, episode_number=1, episode_start_date='2023-01-01',
        episode_concept=_concept('REGIMEN', 'Treatment Regimen', bench.TREATMENT_REGIMEN),
        episode_object_concept=_concept('EP-OBJ'), episode_type_concept=_concept('EP-TYPE'),
    )
    EpisodeEvent.objects.create(
        episode_id=episode.episode_id, event_id=exposure.drug_exposure_id,
        episode_event_field_concept=_concept('DE-FIELD', 'drug_exposure_id', bench.DRUG_EXPOSURE_FIELD),
    )
    asct = _concept('ASCT', 'Autologous transplant', bench.AUTOLOGOUS_TRANSPLANT)
    if transplant:
        ProcedureOccurrence.objects.create(
            procedure_occurrence_id=person.person_id, person=person, procedure_date='2023-09-01',
            procedure_concept=asct, procedure_type_concept=_concept('TYPE-PROC'),
        )
    return person


def _project(person, **changes):
    """The projection's columns, set as the derivation would leave them."""
    values = dict(
        patient_age=65, gender='M', disease='Multiple Myeloma', stage='R-ISS II',
        ecog_performance_status=1, karnofsky_performance_score=80,
        hemoglobin_g_dl=10.2, platelet_count_thousand_per_ul=142.0, wbc_count_thousand_per_ul=5.1,
        serum_creatinine_mg_dl=1.1, creatinine_clearance_ml_min=64.0, serum_calcium_mg_dl=9.4,
        bilirubin_total_mg_dl=0.8, ast_u_l=31, alt_u_l=28, albumin_g_dl=3.6,
        therapy_lines_count=1, therapy_component_ids=[bench.DARATUMUMAB],
        prior_procedures=[{'procedure': 'Autologous transplant', 'date': '2023-09-01',
                           'concept_id': bench.AUTOLOGOUS_TRANSPLANT}],
        meets_crab=True,
    )
    values.update(changes)
    # update(), not save(): the rows above must not be re-derived over these values.
    PatientRecord.objects.filter(person=person).update(**values)


class TestBenchmarkEligibilitySearch:

    def test_all_three_statements_find_the_same_patients(self, tmp_path):
        eligible = _seed_patient()
        _project(eligible)
        anemic = _seed_patient(hemoglobin=6.4)
        _project(anemic, hemoglobin_g_dl=6.4)
        out = tmp_path / 'search.json'

        call_command('benchmark_eligibility_search', repeat=1, explain=True, output=str(out))

        report = json.loads(out.read_text())
        assert report['patients'] == 2
        assert report['matching_patients'] == 1
        assert report['same_patients'] is True
        assert len(report['criteria']) == 20
        for name in ('projection', 'raw_correlated', 'raw_set_based'):
            entry = report['statements'][name]
            assert (entry['returned'], entry['only_here'], entry['missing_here']) == (1, 0, 0)
            assert entry['plan']['scan_nodes'] >= 1
        assert report['statements']['projection']['table_references'] == 1
        assert 'commit' in report['environment']

    def test_a_raw_result_that_differs_is_an_error(self):
        person = _seed_patient(transplant=False)
        _project(person)   # the projection says a transplant the OMOP rows do not hold

        with pytest.raises(CommandError, match='same patients'):
            call_command('benchmark_eligibility_search', repeat=1)

    def test_a_cohort_nobody_matches_in_is_an_error(self):
        """Three statements that return nobody agree without having been compared."""
        anemic = _seed_patient(hemoglobin=6.4)
        _project(anemic, hemoglobin_g_dl=6.4)

        with pytest.raises(CommandError, match='No patient meets'):
            call_command('benchmark_eligibility_search', repeat=1)

    def test_a_projection_that_finds_nobody_where_the_raw_rows_do_is_a_disagreement(self):
        person = _seed_patient()
        _project(person, hemoglobin_g_dl=6.4)   # a stale record: the rows say 9 or more

        with pytest.raises(CommandError, match='same patients'):
            call_command('benchmark_eligibility_search', repeat=1)

    @pytest.mark.parametrize('host, name, expected', [
        ('localhost', 'promop_bench_mm', True),
        ('', 'test_promop_test', True),
        ('/tmp', 'promop-bench', True),
        ('127.0.0.1', 'bench', True),
        ('localhost', 'promop_latest', False),      # "test" inside another word
        ('localhost', 'attest_prod', False),
        ('localhost', 'promop', False),
        ('localhost', '', False),
        ('db.example.org', 'promop_bench', False),  # not this machine
    ])
    def test_which_databases_count_as_benchmark_ones(self, monkeypatch, host, name, expected):
        monkeypatch.setitem(connection.settings_dict, 'HOST', host)
        monkeypatch.setitem(connection.settings_dict, 'NAME', name)
        assert is_benchmark_database() is expected

    def test_a_database_without_the_named_concepts_is_an_error(self):
        _project(_seed_patient())
        ProcedureOccurrence.objects.all().delete()
        Concept.objects.filter(concept_id=bench.AUTOLOGOUS_TRANSPLANT).delete()

        with pytest.raises(CommandError, match='not in this database'):
            call_command('benchmark_eligibility_search', repeat=1)

    def test_a_whole_number_lab_is_cut_as_the_projection_cuts_it(self, tmp_path):
        """The projection stores AST with int(): 100.7 is 100 and passes "at most 100"."""
        person = _seed_patient(ast=100.7)
        _project(person, ast_u_l=100)
        out = tmp_path / 'search.json'

        call_command('benchmark_eligibility_search', repeat=1, output=str(out))

        report = json.loads(out.read_text())
        assert report['matching_patients'] == 1 and report['same_patients'] is True

    def test_a_database_that_is_not_a_benchmark_one_is_refused(self, monkeypatch):
        monkeypatch.setattr(bench, 'is_benchmark_database', lambda: False)
        with pytest.raises(CommandError, match='allow-remote'):
            call_command('benchmark_eligibility_search', repeat=1)

    def test_one_raw_statement_can_be_left_out(self, capsys):
        _project(_seed_patient())

        call_command('benchmark_eligibility_search', repeat=1, skip='raw_correlated')

        printed = capsys.readouterr().out
        assert 'raw_set_based' in printed and 'raw_correlated' not in printed

    def test_a_session_setting_is_applied_and_recorded(self, tmp_path):
        _project(_seed_patient())
        output = tmp_path / 'report.json'

        call_command('benchmark_eligibility_search', repeat=1, pg_set=['work_mem=64MB', 'jit=off'],
                     output=str(output))

        assert json.loads(output.read_text())['pg_settings'] == {'work_mem': '64MB', 'jit': 'off'}
        with connection.cursor() as cursor:
            cursor.execute('SHOW work_mem')
            assert cursor.fetchone()[0] == '64MB'

    @pytest.mark.parametrize('options', [
        {'repeat': 0}, {'skip': 'projection'}, {'skip': 'nonsense'}, {'pg_set': ['jit=off; drop table person']},
    ])
    def test_bad_options_are_refused(self, options):
        with pytest.raises(CommandError):
            call_command('benchmark_eligibility_search', **options)


def test_twenty_criteria_reach_the_tables_the_narrower_benchmark_does_not():
    assert len(bench.CRITERIA) == 20
    tables = {table for _n, _t, _p, names in bench.CRITERIA for table in names}
    assert {'person', 'condition_occurrence', 'measurement', 'observation',
            'drug_exposure', 'episode', 'procedure_occurrence'} <= tables
    references, named = bench.table_references(bench.STATEMENTS['raw_correlated'])
    assert references > 20 and 'patient_record' not in named
    assert bench.table_references(bench.PROJECTION_SQL) == (1, ['patient_record'])
