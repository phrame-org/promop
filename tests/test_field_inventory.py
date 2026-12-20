import copy
import json
from datetime import date
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from omop_core.services.field_inventory import (
    _table_matches, cancerbot_source, coverage, fixture_mapping_problems,
    fixture_shape_divergences, fixture_status_divergences, inventory_row,
    screen_candidate, validate_live_export,
)

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'docs' / 'field-mapping-inventory' / 'manifest.json'
CURATION_FIXTURE = ROOT / 'omop_core' / 'data' / 'field_curation_v1.json'


@pytest.fixture(scope='module')
def checked_in_manifest():
    return json.loads(MANIFEST.read_text())


@pytest.fixture(scope='module')
def curation_fixture_rows():
    return json.loads(CURATION_FIXTURE.read_text())['mappings']


def test_identity_keeps_types_scope_and_mutable_label_separate():
    def row(value, **kwargs):
        return inventory_row('test', 'answers', value, 'label', value=value, **kwargs)
    values = [True, 1, '1', False, 0, '', None]
    rows = [row(value) for value in values]
    assert len({r['id'] for r in rows}) == len(values)
    assert row('T1', scope={'basis': 'c'})['id'] != row('T1', scope={'basis': 'p'})['id']
    original = row('code')
    renamed = inventory_row('test', 'answers', 'code', 'new label', value='code')
    assert original['id'] == renamed['id']


def test_coverage_keeps_unresolved_duplicate_and_structured_rows():
    rows = [inventory_row('test', 'answers', '', 'Unknown'),
            inventory_row('test', 'answers', 'none', 'None', disposition='requires_structured_representation')]
    result = coverage(rows + rows[:1], {})
    assert result['total_rows'] == sum(result['by_disposition'].values()) == 3
    assert result['without_candidate'] == 3
    assert result['without_destination'] == 3
    assert result['duplicate_source_ids'] == [rows[0]['id']]
    assert coverage(list(reversed(rows + rows[:1])), {}) == result


def test_static_scan_keeps_literals_inside_dynamic_lists_without_execution(tmp_path):
    source = tmp_path / 'options.py'
    source.write_text('''
raise RuntimeError("Never execute this file")
class ValueOptions:
    def bone_lesions(self):
        return {'': 'Unknown', 1: 'One', **database_options()}
    def get_all_options(self):
        return {'boneLesions': {'options': self.bone_lesions()}}
''')
    data = cancerbot_source(source)
    assert len(data['rows']) == 2
    assert data['bindings'][0]['option_list'] == 'boneLesions'
    assert data['bindings'][0]['coverage'] == 'requires_live_export'
    assert {r['canonical_value']['type'] for r in data['rows']} == {'string', 'integer'}


def test_complete_literal_list_does_not_require_a_live_database(tmp_path):
    source = tmp_path / 'options.py'
    source.write_text('''
class ValueOptions:
    def bone_lesions(self):
        return {'': 'Unknown', '1': '1', '2': '2', 'more than 2': 'More than 2'}
    def get_all_options(self):
        return {'boneLesions': {'options': self.to_value_and_label(self.bone_lesions)}}
''')
    data = cancerbot_source(source)
    assert data['bindings'][0]['coverage'] == 'covered_by_static_source'
    assert set(data['bindings'][0]['source_row_ids']) == {r['id'] for r in data['rows']}


@pytest.mark.parametrize('expression', [
    'self.filter_using_database(self.answers)',
    'self.to_value_and_label(self.filter_using_database(self.answers))',
    'self.answers if self.enabled else self.database_answers',
    'self.answers | self.database_answers',
    'self.to_value_and_label(self.answers, filter=self.current_disease)',
])
def test_dynamic_use_of_literal_list_stays_unresolved(tmp_path, expression):
    source = tmp_path / 'options.py'
    source.write_text(f'''class ValueOptions:
    def answers(self):
        return {{'positive': 'Positive', 'negative': 'Negative'}}
    def get_all_options(self):
        return {{'filteredAnswers': {{'options': {expression}}}}}
''')
    data = cancerbot_source(source)
    assert data['bindings'][0]['coverage'] == 'requires_live_export'
    assert 'source_row_ids' not in data['bindings'][0]
    assert len(data['rows']) == 2  # Keep source evidence without asserting membership.


@pytest.mark.parametrize('expression', ['self.answers', 'self.answers()', 'self.to_value_and_label(self.answers())'])
def test_direct_literal_binding_forms(expression):
    from omop_core.services.field_inventory import literal_binding_method
    assert literal_binding_method("{'options': " + expression + '}', {'answers'}) == 'answers'


def test_live_export_keeps_nested_gene_context_and_reports_missing_lists():
    payload = {'schema_version': 1, 'source_revision': 'abc', 'exported_at': '2026-09-14',
               'options': {'variants': {'BRCA1': {'options': [{'value': 'unknown', 'label': 'Unknown'}]},
                                        'BRCA2': {'options': [{'value': 'unknown', 'label': 'Unknown'}]}}}}
    rows, missing = validate_live_export(payload, ['variants', 'origins'])
    assert missing == ['origins']
    assert len({r['id'] for r in rows}) == 2
    assert rows[0]['scope']['parent_keys'] == ['BRCA1']
    payload['patient_id'] = 123
    with pytest.raises(ValueError, match='only'):
        validate_live_export(payload, ['variants'])


@pytest.mark.parametrize('bad', [
    {'value': 'a', 'label': 'A', 'patient_id': 1}, {'value': {}, 'label': 'A'},
])
def test_live_export_rejects_non_reference_option_shape(bad):
    payload = {'schema_version': 1, 'source_revision': 'abc', 'exported_at': '2026-09-14',
               'options': {'variants': {'options': [bad]}}}
    with pytest.raises(ValueError):
        validate_live_export(payload, ['variants'])


def test_standard_flag_does_not_override_dates_or_synthetic_provenance():
    concept = {'concept_id': 9191, 'concept_code': '10828004', 'standard_concept': 'S',
               'invalid_reason': None, 'valid_start_date': '2000-01-01', 'valid_end_date': '2099-12-31',
               'source': None}
    vocabulary = {'vocabulary_version': 'SNOMED CT (synthetic, benchmark seed)', 'is_deprecated': False}
    result = screen_candidate(concept, vocabulary, date(2026, 9, 14))
    assert not result['passes_mechanical_screen']
    assert not result['semantic_approval']
    assert not result['provenance_verified']
    vocabulary['vocabulary_version'] = '20260101'
    concept['valid_end_date'] = '2025-01-01'
    assert not screen_candidate(concept, vocabulary, date(2026, 9, 14))['checks']['valid_dates']
    concept['valid_end_date'] = '2099-01-01'
    assert screen_candidate(concept, vocabulary, date(2026, 9, 14))['passes_mechanical_screen']
    concept['concept_id'] = 2_000_000_001
    assert not screen_candidate(concept, vocabulary, date(2026, 9, 14))['checks']['external_number_range']


def test_reference_column_allowlists_exclude_identity_and_notes():
    from omop_core.management.commands.export_field_mapping_inventory import REFERENCE_COLUMNS, RELEASE_COLUMNS
    assert not {'reviewer_id', 'created_by_id', 'notes', 'person_id', 'patient_id', 'email'} & (REFERENCE_COLUMNS | RELEASE_COLUMNS)


def test_manifest_conservation_and_missing_references():
    from omop_core.services.field_inventory import validate_manifest
    row = inventory_row('test', 'answers', 'unknown', 'Unknown')
    manifest = {'rows': [row], 'totals': coverage([row], {}), 'candidates': {}, 'maps_to': []}
    validate_manifest(manifest)
    manifest['totals']['total_rows'] = 0
    with pytest.raises(ValueError, match='totals'):
        validate_manifest(manifest)
    row['candidate_ids'] = [123]
    manifest['totals'] = coverage([row], {})
    with pytest.raises(ValueError, match='Candidate reference'):
        validate_manifest(manifest)


def test_typescript_parser_preserves_literals_and_flags_dynamic_options(tmp_path):
    import json
    from pathlib import Path
    import subprocess
    root = Path(__file__).resolve().parent.parent
    deps = root / 'frontend/node_modules'
    if not (deps / 'typescript').exists():
        pytest.skip('Frontend TypeScript dependency required for source parser integration test')
    source_dir = tmp_path / 'frontend/src/components/PatientInfo'
    source_dir.mkdir(parents=True)
    (tmp_path / 'frontend/node_modules').symlink_to(deps)
    (source_dir / 'Example.tsx').write_text('''
throw new Error("never execute source");
const MIXED_OPTIONS = [true, 1, '1', null, ''];
const DYNAMIC_OPTIONS = loadFromApi();
function Example() {
  return <ClinicalField name="marker" type="select" options={MIXED_OPTIONS} />;
}
''')
    result = json.loads(subprocess.check_output(['node', str(root / 'scripts/inventory-frontend-options.cjs'), str(tmp_path)], text=True))
    assert result['constants'][0]['values'] == [True, 1, '1', None, '']
    assert result['controls'][0]['field'] == 'marker'
    assert result['controls'][0]['component'] == 'Example'
    assert result['unresolved'][0]['name'] == 'DYNAMIC_OPTIONS'


def test_checked_in_snapshot_reconciles_and_grants_no_approvals():
    import json
    from pathlib import Path
    from omop_core.services.field_inventory import validate_manifest
    manifest = json.loads((Path(__file__).resolve().parent.parent /
                           'docs/field-mapping-inventory/manifest.json').read_text())
    validate_manifest(manifest)
    assert manifest['complete'] is False
    assert not manifest['totals']['duplicate_source_ids']
    assert all(row['disposition'] != 'verified_mapping' for row in manifest['rows'])


def test_staging_therapy_adapter_uses_links_and_keeps_planned_context_distinct():
    from omop_core.services.field_inventory import staging_therapy_coverage
    tables = {
        'vocabulary_disease': [{'id': 1, 'code': 'C3242'}, {'id': 2, 'code': 'C9335'}],
        'therapy_round': [{'id': 1, 'code': 'first_line_therapy'}, {'id': 2, 'code': 'second_line_therapy'}],
        'therapy_regimen': [{'id': 1}, {'id': 2}],
        'therapy_component': [{'id': 10}, {'id': 20}], 'therapy_class': [{'id': 100}, {'id': 200}],
        'disease_therapy_regimen': [
            {'id': 1, 'disease_id': 1, 'regimen_id': 1, 'round_id': 1},
            {'id': 2, 'disease_id': 2, 'regimen_id': 2, 'round_id': 2}],
        'therapy_regimen_component': [{'regimen_id': 1, 'component_id': 10}, {'regimen_id': 2, 'component_id': 20}],
        'therapy_component_class': [{'component_id': 10, 'therapy_class_id': 100}, {'component_id': 20, 'therapy_class_id': 200}],
    }
    bindings = [{'option_list': name, 'coverage': 'requires_live_export'} for name in [
        'therapiesAll', 'therapiesFirstLineMm', 'therapiesSecondLineMm', 'therapyComponentsMm',
        'therapyTypesMm', 'plannedTherapiesMm', 'mutationGenes']]
    result = staging_therapy_coverage(tables, bindings)
    members = {r['option_list']: r for r in result['memberships']}
    assert members['therapiesAll']['source_ids'] == [1, 2]
    assert members['therapiesFirstLineMm']['source_ids'] == [1]
    assert members['therapiesSecondLineMm']['source_ids'] == []
    assert members['therapyComponentsMm']['source_ids'] == [10]
    assert members['therapyTypesMm']['source_ids'] == [100]
    assert result['context_pending_lists'] == ['plannedTherapiesMm']
    assert bindings[-1]['coverage'] == 'requires_live_export'
    assert not result['orphan_disease_round_links']


def test_inventory_live_export_updates_bindings_provider_totals_and_pending_context(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from omop_core.management.commands import export_field_mapping_inventory as command

    source = {'rows': [], 'bindings': [
        {'option_list': 'answers', 'coverage': 'requires_live_export'},
        {'option_list': 'emptyAnswers', 'coverage': 'requires_live_export'},
        {'option_list': 'missingAnswers', 'coverage': 'requires_live_export'},
        {'option_list': 'plannedTherapiesMm', 'coverage': 'staging_catalog_available_context_pending'},
    ]}
    payload = {'schema_version': 1, 'source_revision': 'live-revision', 'exported_at': '2026-09-14T00:00:00Z',
               'options': {'answers': {'options': [{'value': 'x', 'label': 'X'}]},
                           'emptyAnswers': {'options': []},
                           'plannedTherapiesMm': {'options': [{'value': 'regimen', 'label': 'Regimen'}]}}}
    live = tmp_path / 'live.json'
    live.write_text(json.dumps(payload))
    monkeypatch.setattr(command, 'collect_reference_tables', lambda: ({}, []))
    monkeypatch.setattr(command.models.Vocabulary.objects, 'values', lambda *args: [])
    monkeypatch.setattr(command, 'collect_rows', lambda *args: [])
    monkeypatch.setattr(command, 'collect_descriptor_options', lambda *args: ([], {'status': 'base_descriptors_captured'}))
    monkeypatch.setattr(command, 'cancerbot_source', lambda *args: source)
    monkeypatch.setattr(command, 'staging_therapy_coverage', lambda *args: {'context_pending_lists': ['plannedTherapiesMm']})
    monkeypatch.setattr(command, 'attach_candidates', lambda *args: {})
    monkeypatch.setattr(command, 'attach_relationships', lambda *args: [])
    monkeypatch.setattr(command.connection.introspection, 'table_names', lambda: [])
    monkeypatch.setattr(command, 'read_table', lambda *args: [])
    monkeypatch.setattr(command, 'source_revision', lambda *args: {})
    result = command.build_inventory(Path(__file__).resolve().parent.parent, tmp_path,
        {'files': {}, 'constants': [], 'controls': [], 'unresolved': []}, live)
    coverage_data = result['totals']['source_coverage']['cancerbot_public_lists']
    assert coverage_data['missing_live_lists'] == ['missingAnswers']
    assert coverage_data['by_provider'] == {'covered_by_live_export': 3, 'requires_live_export': 1}
    assert result['therapy_source_coverage']['context_pending_lists'] == []
    bindings = {b['option_list']: b for b in result['cancerbot_bindings']}
    assert bindings['emptyAnswers']['live_source_row_ids'] == []
    assert bindings['answers']['live_source_revision'] == 'live-revision'
    live_ids = {r['id'] for r in result['rows'] if r['source'] == 'cancerbot_live'}
    assert live_ids == {i for b in bindings.values() for i in b.get('live_source_row_ids', [])}
    command.validate_manifest(result)


def test_the_checked_in_inventory_matches_the_proposed_seed_mappings(
        checked_in_manifest, curation_fixture_rows):
    assert fixture_mapping_problems(checked_in_manifest, curation_fixture_rows) == []


def test_the_inventory_check_reports_a_repointed_proposed_seed(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    row = next(r for r in manifest['reference_tables']['field_concept_mapping']
               if r['field_name'] == 'toxicity_grade')
    row.update(concept_code='246112005', concept_id=4077563, value_kind='')

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('toxicity_grade' in problem and 'concept_code' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_a_fixture_that_moved_a_proposed_seed(
        checked_in_manifest, curation_fixture_rows):
    fixture = copy.deepcopy(curation_fixture_rows)
    row = next(r for r in fixture if r['field_name'] == 'toxicity_grade')
    row.update(concept_code='999999', concept_id=9_999_999,
               concept_vocabulary_id='SNOMED', vocabulary_id='SNOMED')

    problems = fixture_mapping_problems(checked_in_manifest, fixture)

    assert any('toxicity_grade' in problem and "concept_code='999999'" in problem
               for problem in problems), problems


def test_the_inventory_check_reports_an_approved_seed_left_proposed(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    row = next(r for r in manifest['reference_tables']['field_concept_mapping']
               if r['field_name'] == 'planned_therapies')
    row.update(status='proposed', concept_code='410942007', concept_id=4254051,
               value_kind='')

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('planned_therapies' in problem and 'concept_code' in problem
               for problem in problems), problems


def test_the_inventory_check_leaves_a_curator_decision_alone(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    row = next(r for r in manifest['reference_tables']['field_concept_mapping']
               if r['field_name'] == 'toxicity_grade')
    row.update(provenance='curator', concept_code='246112005', concept_id=4077563,
               value_kind='')

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert not any('toxicity_grade' in problem for problem in problems), problems


def test_the_inventory_check_reports_status_divergences_without_failing(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    row = next(r for r in manifest['reference_tables']['field_concept_mapping']
               if r['field_name'] == 'toxicity_grade')
    row['status'] = 'approved'

    divergences = fixture_status_divergences(manifest, curation_fixture_rows)

    assert any('toxicity_grade' in item for item in divergences), divergences
    assert fixture_mapping_problems(manifest, curation_fixture_rows) == []


def test_the_inventory_check_uses_the_fixture_code_pair_over_a_stale_id(
        checked_in_manifest, curation_fixture_rows):
    fixture = copy.deepcopy(curation_fixture_rows)
    row = next(r for r in fixture if r['field_name'] == 'toxicity_grade')
    row['concept_id'] = 4077563

    assert fixture_mapping_problems(checked_in_manifest, fixture) == []


def test_the_inventory_check_rejects_a_lost_resolved_seed_fk(
        checked_in_manifest, curation_fixture_rows):
    for missing in (None, 0):
        manifest = copy.deepcopy(checked_in_manifest)
        row = next(r for r in manifest['reference_tables']['field_concept_mapping']
                   if r['field_name'] == 'toxicity_grade')
        row['concept_id'] = missing

        problems = fixture_mapping_problems(manifest, curation_fixture_rows)

        assert any('toxicity_grade' in item and f'manifest has {missing!r}' in item
                   for item in problems), problems


def test_the_inventory_check_allows_an_unmapped_concept_zero_seed(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    mapping = next(r for r in manifest['reference_tables']['field_concept_mapping']
                   if r['field_name'] == 'genomics_atm_atr')
    mapping['concept_id'] = None
    field_row = next(r for r in manifest['rows']
                     if r.get('source') == 'promop_field'
                     and r.get('destination_path') == 'genomics_atm_atr')
    field_row['existing_mappings'][0]['concept_id'] = None
    field_row['candidate_ids'] = []

    assert fixture_mapping_problems(manifest, curation_fixture_rows) == []


def test_manifest_validation_checks_selected_search_candidate_references():
    from omop_core.services.field_inventory import validate_manifest
    base = json.loads(MANIFEST.read_text())
    row = next(r for r in base['rows']
               if any(len(e.get('selected_ids') or []) >= 2 for e in r.get('search_evidence') or []))
    evidence = next(e for e in row['search_evidence'] if len(e.get('selected_ids') or []) >= 2)
    row_id, term, selected_ids = row['id'], evidence['term'], evidence['selected_ids']
    mutations = [
        lambda e: e.__setitem__('selected_ids', [9_999_999_999]),
        lambda e: e.__setitem__('selected_ids', [e['selected_ids'][0]] * len(e['selected_ids'])),
        lambda e: e.__setitem__('selected_ids', list(reversed(e['selected_ids']))),
        lambda e: e.__setitem__('recorded_limit', 0),
        lambda e: e.__setitem__('matches', len(e['selected_ids']) - 1),
        lambda e: e.pop('selected_ids'),
    ]
    for mutate in mutations:
        manifest = copy.deepcopy(base)
        mutated_row = next(r for r in manifest['rows'] if r['id'] == row_id)
        target = next(e for e in mutated_row['search_evidence']
                      if e.get('term') == term and e.get('selected_ids') == selected_ids)
        mutate(target)
        with pytest.raises(ValueError, match='selected_ids'):
            validate_manifest(manifest)


def test_the_inventory_check_reports_a_fixture_resolved_pair_drift(
        checked_in_manifest, curation_fixture_rows):
    fixture = copy.deepcopy(curation_fixture_rows)
    row = next(r for r in fixture if r['field_name'] == 'toxicity_grade')
    row['concept_code_resolved'] = '999999'

    problems = fixture_mapping_problems(checked_in_manifest, fixture)

    assert any('toxicity_grade' in problem and 'resolved pair' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_an_incomplete_candidate_refresh(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    del manifest['candidates']['763789']

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('toxicity_grade' in problem and 'candidates has no concept 763789' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_a_drifted_existing_mapping(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    row = next(r for r in manifest['rows']
               if r.get('source') == 'promop_field'
               and r.get('destination_path') == 'toxicity_grade')
    row['existing_mappings'][0]['concept_code'] = '246112005'

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('toxicity_grade' in problem and 'existing_mappings' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_a_drifted_field_table(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    row = next(r for r in manifest['rows']
               if r.get('source') == 'promop_field'
               and r.get('destination_path') == 'toxicity_grade')
    row['existing_mappings'][0]['omop_table'] = 'Measurement'

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('toxicity_grade' in problem and 'existing_mappings' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_missing_candidate_ids(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    row = next(r for r in manifest['rows']
               if r.get('source') == 'promop_field'
               and r.get('destination_path') == 'toxicity_grade')
    row['candidate_ids'] = []

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('toxicity_grade' in problem and 'candidate_ids' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_wrong_existing_code_evidence(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    row = next(r for r in manifest['rows']
               if r.get('source') == 'promop_field'
               and r.get('destination_path') == 'toxicity_grade')
    row['search_evidence'][0]['vocabulary_code'] = ['SNOMED', '246112005']

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('toxicity_grade' in problem and 'evidence' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_a_missing_reference_row(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    manifest['reference_tables']['field_concept_mapping'] = [
        row for row in manifest['reference_tables']['field_concept_mapping']
        if row['field_name'] != 'toxicity_grade'
    ]

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('toxicity_grade' in problem and 'reference_tables' in problem
               for problem in problems), problems


def test_the_export_check_refuses_an_output_artifact():
    with pytest.raises(CommandError, match='omit --output and --report'):
        call_command(
            'export_field_mapping_inventory', '--check', '--output', 'x.json',
            stdout=StringIO(),
        )


def test_the_export_check_rejects_an_empty_fixture(tmp_path):
    fixture_path = tmp_path / 'fixture.json'
    fixture_path.write_text(json.dumps({'mappings': []}))

    with pytest.raises(CommandError, match='has no mappings to check'):
        call_command(
            'export_field_mapping_inventory', '--check',
            '--fixture', str(fixture_path), stdout=StringIO(),
        )


def test_the_export_check_rejects_an_unparseable_manifest(tmp_path):
    manifest_path = tmp_path / 'manifest.json'
    manifest_path.write_text('{')

    with pytest.raises(CommandError, match='is malformed'):
        call_command(
            'export_field_mapping_inventory', '--check',
            '--manifest', str(manifest_path), stdout=StringIO(),
        )


def test_the_export_check_rejects_a_fixture_without_mappings(tmp_path):
    fixture_path = tmp_path / 'fixture.json'
    fixture_path.write_text('{}')

    with pytest.raises(CommandError, match='has no mappings to check'):
        call_command(
            'export_field_mapping_inventory', '--check',
            '--fixture', str(fixture_path), stdout=StringIO(),
        )


@pytest.mark.django_db
def test_search_candidates_records_selected_ids_for_each_descriptor_term():
    from omop_core.models import ConceptSynonym
    from omop_core.management.commands.export_field_mapping_inventory import search_candidates
    from tests.factories import ConceptFactory
    first = ConceptFactory(concept_id=8_000_001, concept_name='Shared Name', concept_code='S1')
    second = ConceptFactory(concept_id=8_000_002, concept_name='Shared Name', concept_code='S2')
    synonym_target = ConceptFactory(concept_id=8_000_003, concept_name='Synonym Target', concept_code='S3')
    language = ConceptFactory(concept_id=8_000_004, concept_name='English', concept_code='en')
    ConceptSynonym.objects.create(
        concept=synonym_target, concept_synonym_name='Stored Name', language_concept=language)
    row = {
        'source': 'descriptor_option', 'kind': 'value',
        'source_label': 'Shared Name',
        'canonical_value': {'type': 'string', 'value': 'Stored Name'},
        'candidate_ids': [], 'search_evidence': [],
    }
    candidates = {}
    search_candidates(
        [row], candidates, {'LOINC': {'vocabulary_version': '20260101', 'is_deprecated': False}},
        date(2026, 12, 14))
    evidence = {e['term']: e for e in row['search_evidence']
                if e['method'] == 'exact_name_or_synonym_case_sensitive'}
    assert evidence['Shared Name']['selected_ids'] == [first.concept_id, second.concept_id]
    assert evidence['Stored Name']['selected_ids'] == [synonym_target.concept_id]
    assert row['candidate_ids'] == sorted([
        first.concept_id, second.concept_id, synonym_target.concept_id])


@pytest.mark.django_db
def test_promop_choice_canonical_value_uses_stored_value_or_display_fallback():
    from omop_core.management.commands.export_field_mapping_inventory import collect_rows
    tables = {
        'field_concept_mapping': [], 'field_formula': [], 'field_synonym': [],
        'field_choice_code': [],
        'field_choice': [
            {'id': 297, 'field_name': 'bone_lesions', 'display': 'More than 2',
             'value': 'more than 2', 'context_key': ''},
            {'id': 298, 'field_name': 'bone_lesions', 'display': 'Unknown',
             'value': '', 'context_key': ''},
        ],
        'vocabulary_toxicity_grade': [], 'omop_core_therapyoutcome': [],
    }
    frontend = {'files': {}, 'constants': [], 'controls': [], 'unresolved': []}
    rows = collect_rows(tables, [], frontend)
    choices = {row['source_key']['value']: row for row in rows if row['source'] == 'promop_choice'}
    assert choices[297]['source_label'] == 'More than 2'
    assert choices[297]['canonical_value'] == {'type': 'string', 'value': 'more than 2'}
    assert choices[298]['source_label'] == 'Unknown'
    assert choices[298]['canonical_value'] == {'type': 'string', 'value': 'Unknown'}


def test_the_inventory_check_reports_a_reference_table_drift(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    row = next(r for r in manifest['reference_tables']['field_concept_mapping']
               if r['field_name'] == 'toxicity_grade')
    row['omop_table'] = 'Measurement'

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('toxicity_grade' in problem and 'fixture omop_table' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_a_descriptor_table_drift(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    manifest['base_descriptors']['fields']['disease_activity']['projection']['omop_table'] = 'measurement'

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('disease_activity' in problem and 'base descriptor projection' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_a_descriptor_option_table_drift(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    options = [r for r in manifest['rows']
               if r.get('source') == 'descriptor_option'
               and r.get('destination_path') == 'disease_activity']
    options[-1]['field_projection']['omop_table'] = 'measurement'

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('disease_activity' in problem and 'descriptor option projection' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_a_descriptor_value_kind_drift(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    manifest['base_descriptors']['fields']['disease_activity']['value_kind'] = 'string'

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('disease_activity' in problem and 'base descriptor value_kind' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_an_old_descriptor_concept(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    manifest['base_descriptors']['fields']['disease_activity']['projection']['concept_id'] = 2100000002

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('disease_activity' in problem and 'still names concept' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_a_descriptor_option_concept(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    options = [r for r in manifest['rows']
               if r.get('source') == 'descriptor_option'
               and r.get('destination_path') == 'disease_activity']
    options[-1]['field_projection']['concept_id'] = 2100000002

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('disease_activity' in problem and 'option projection still names' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_a_candidate_identity_drift(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    manifest['candidates']['763789']['concept_code'] = '246112005'

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('toxicity_grade' in problem and 'candidate 763789' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_a_manifest_pair_drift(
        checked_in_manifest, curation_fixture_rows):
    fixture = copy.deepcopy(curation_fixture_rows)
    row = next(r for r in fixture if r['field_name'] == 'toxicity_grade')
    row.update(concept_vocabulary_id='SNOMED', concept_code_resolved='999999',
               vocabulary_id='SNOMED', concept_code='999999', concept_id=9_999_999)

    problems = fixture_mapping_problems(checked_in_manifest, fixture)

    assert any('toxicity_grade' in problem and 'but the manifest has' in problem
               for problem in problems), problems


def test_the_inventory_check_reports_a_missing_field_row(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    manifest['rows'] = [
        row for row in manifest['rows']
        if not (row.get('source') == 'promop_field'
                and row.get('destination_path') == 'toxicity_grade')
    ]

    problems = fixture_mapping_problems(manifest, curation_fixture_rows)

    assert any('toxicity_grade' in problem and 'no promop_field row' in problem
               for problem in problems), problems


def test_table_matches_accepts_a_compound_mapping_and_rejects_a_blank_one():
    assert _table_matches('Measurement,Observation', 'measurement')
    assert _table_matches('Measurement,Observation', 'Observation')
    assert not _table_matches('Measurement,Observation', 'Condition')
    assert not _table_matches('', 'observation')


def test_the_check_reports_shape_divergences_on_approved_seed_rows(
        checked_in_manifest, curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    row = next(r for r in manifest['reference_tables']['field_concept_mapping']
               if r['field_name'] == 'ecog_performance_status')
    row['unit'] = '{score}'

    divergences = fixture_shape_divergences(manifest, curation_fixture_rows)

    assert any('ecog_performance_status' in item and "unit=''" in item
               for item in divergences), divergences


def test_the_export_check_rejects_a_stale_coverage_report(
        tmp_path, checked_in_manifest):
    manifest_path = tmp_path / 'manifest.json'
    report_path = tmp_path / 'coverage.md'
    manifest_path.write_text(json.dumps(checked_in_manifest))
    report_path.write_text('stale report\n')

    with pytest.raises(CommandError, match='coverage.md is stale'):
        call_command(
            'export_field_mapping_inventory', '--check',
            '--manifest', str(manifest_path), stdout=StringIO(),
        )


def test_the_export_check_rejects_a_non_object_fixture(tmp_path):
    fixture_path = tmp_path / 'fixture.json'
    fixture_path.write_text('[]')

    with pytest.raises(CommandError, match='has no mappings to check'):
        call_command(
            'export_field_mapping_inventory', '--check',
            '--fixture', str(fixture_path), stdout=StringIO(),
        )


def test_the_export_check_rejects_non_object_fixture_rows(tmp_path):
    fixture_path = tmp_path / 'fixture.json'
    fixture_path.write_text(json.dumps({'mappings': [1]}))

    with pytest.raises(CommandError, match='has no mappings to check'):
        call_command(
            'export_field_mapping_inventory', '--check',
            '--fixture', str(fixture_path), stdout=StringIO(),
        )


def test_the_export_check_rejects_non_object_reference_tables(
        tmp_path, checked_in_manifest):
    manifest = copy.deepcopy(checked_in_manifest)
    manifest['reference_tables'] = []
    manifest_path = tmp_path / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest))

    with pytest.raises(CommandError, match='has no reference_tables'):
        call_command(
            'export_field_mapping_inventory', '--check',
            '--manifest', str(manifest_path), stdout=StringIO(),
        )


def test_the_export_check_rejects_non_object_reference_rows(
        tmp_path, checked_in_manifest):
    manifest = copy.deepcopy(checked_in_manifest)
    manifest['reference_tables']['field_concept_mapping'] = [1]
    manifest_path = tmp_path / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest))

    with pytest.raises(CommandError, match='has no reference_tables'):
        call_command(
            'export_field_mapping_inventory', '--check',
            '--manifest', str(manifest_path), stdout=StringIO(),
        )


@pytest.mark.parametrize('descriptors', [[1], {'fields': [1]}])
def test_the_export_check_rejects_malformed_base_descriptors(
        tmp_path, checked_in_manifest, descriptors):
    manifest = copy.deepcopy(checked_in_manifest)
    manifest['base_descriptors'] = descriptors
    manifest_path = tmp_path / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest))

    with pytest.raises(CommandError, match='malformed base_descriptors'):
        call_command(
            'export_field_mapping_inventory', '--check',
            '--manifest', str(manifest_path), stdout=StringIO(),
        )


def test_the_export_check_rejects_a_manifest_without_reference_tables(
        tmp_path, checked_in_manifest):
    manifest = copy.deepcopy(checked_in_manifest)
    manifest.pop('reference_tables')
    manifest_path = tmp_path / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest))

    with pytest.raises(CommandError, match='has no reference_tables'):
        call_command(
            'export_field_mapping_inventory', '--check',
            '--manifest', str(manifest_path), stdout=StringIO(),
        )


def test_the_export_check_mode_accepts_the_checked_in_manifest():
    out = StringIO()

    call_command('export_field_mapping_inventory', '--check', stdout=out)

    assert 'matches the system-generated fixture mappings' in out.getvalue()


def test_the_export_check_mode_fails_for_a_stale_manifest(tmp_path, checked_in_manifest,
                                                          curation_fixture_rows):
    manifest = copy.deepcopy(checked_in_manifest)
    row = next(r for r in manifest['reference_tables']['field_concept_mapping']
               if r['field_name'] == 'toxicity_grade')
    row.update(concept_code='246112005', concept_id=4077563, value_kind='')
    manifest_path = tmp_path / 'manifest.json'
    fixture_path = tmp_path / 'fixture.json'
    manifest_path.write_text(json.dumps(manifest))
    fixture_path.write_text(json.dumps({'mappings': curation_fixture_rows}))

    with pytest.raises(CommandError) as excinfo:
        call_command(
            'export_field_mapping_inventory', '--check',
            '--manifest', str(manifest_path), '--fixture', str(fixture_path),
            stdout=StringIO(),
        )

    assert 'inventory is stale' in str(excinfo.value)
    assert 'toxicity_grade' in str(excinfo.value)
