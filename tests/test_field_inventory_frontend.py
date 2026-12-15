import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from omop_core.services.field_inventory_frontend import reconcile_frontend_providers

ROOT=Path(__file__).resolve().parents[1]


def parse(tmp_path, source, filename='tabs/GeneralTab.tsx'):
    deps=ROOT/'frontend/node_modules'
    if not (deps/'typescript').exists(): pytest.skip('TypeScript parser dependency required')
    target=tmp_path/'frontend/src/components/PatientInfo'/filename
    target.parent.mkdir(parents=True)
    (tmp_path/'frontend/node_modules').symlink_to(deps)
    target.write_text(source)
    return json.loads(subprocess.check_output(['node',str(ROOT/'scripts/inventory-frontend-options.cjs'),str(tmp_path)],text=True))


def test_nested_constants_keep_gene_identity_and_reject_computed_keys(tmp_path):
    result=parse(tmp_path, '''
throw new Error('source must never execute');
const MUTATION_OPTIONS = {G1: ['unknown', 'v1'], G2: ['unknown'], G3: []};
const DYNAMIC_OPTIONS = {[readGeneFromPatient()]: ['v2']};
''')
    groups=result['constants']
    assert [(g['parent_keys'],g['values']) for g in groups]==[(['G1'],['unknown','v1']),(['G2'],['unknown']),(['G3'],[])]
    assert len({g['name'] for g in groups})==3
    assert result['unresolved'][0]['name']=='DYNAMIC_OPTIONS'


def test_structured_criteria_keep_storage_keys_and_labels_separate(tmp_path):
    result=parse(tmp_path,"const FACTORS = [['large_mass', 'A mass > 7 cm'], ['effusion', 'Pleural effusion']] as const;",'GelfAssessment.tsx')
    group=result['constants'][0]
    assert group['destination_field']=='gelf_criteria_options'
    assert group['disease']=='FL'
    assert group['values']==[{'value':'large_mass','label':'A mass > 7 cm'},{'value':'effusion','label':'Pleural effusion'}]


@pytest.mark.parametrize('helper', [True,False])
def test_general_field_calls_require_the_known_forwarding_helper(tmp_path, helper):
    declaration=('const field=(label,name,type,extra={}) => { return <ClinicalField name={name} type={type} options={extra.options} />; };'
                 if helper else 'const field = unrelatedFunction;')
    result=parse(tmp_path, declaration+'''
function GeneralTab(){return field('Country', 'country', 'select', {options: ['US', 'CA']});}
''')
    calls=[c for c in result['controls'] if c.get('helper')]
    assert len(calls)==int(helper)
    if helper:
        assert calls[0]['field']=='country'
        assert calls[0]['options']==['US','CA']


def fixture(tmp_path, kind='lookup_titles'):
    source=tmp_path/'frontend/source.tsx';source.parent.mkdir();source.write_text('reviewed source')
    rule={'file':'frontend/source.tsx','expression':'lookupOptions','field':'histologic_type',
          'kind':kind,'table':'vocabulary_histologic_type','fallback_constant':'HISTOLOGIC_TYPE_OPTIONS',
          'reason':'Explicit source routing; descriptor has precedence.',
          'sources':{'frontend/source.tsx':hashlib.sha256(source.read_bytes()).hexdigest()}}
    data=tmp_path/'omop_core/data';data.mkdir(parents=True)
    (data/'field_inventory_frontend_providers.json').write_text(json.dumps({'rules':[rule]}))
    frontend={'controls':[{'file':rule['file'],'expression':rule['expression'],'field':rule['field']}], 'unresolved':[]}
    tables={'vocabulary_histologic_type':[{'id':1,'code':'ductal','title':'Invasive ductal carcinoma'}]}
    return frontend,tables,source


def test_lookup_provider_preserves_ui_title_and_underlying_source_code(tmp_path):
    frontend,tables,_=fixture(tmp_path)
    rows=reconcile_frontend_providers(tmp_path,frontend,tables)
    assert rows[0]['canonical_value']=={'type':'string','value':'Invasive ductal carcinoma'}
    assert rows[0]['destination_path']=='histologic_type'
    assert rows[0]['search_evidence'][0]['source_record']['reference_code']=='ductal'
    assert rows[0]['disposition']=='needs_review'
    binding=frontend['controls'][0]['provider_resolution']
    assert binding['descriptor_precedence'] is True
    assert binding['fallback_constant']=='HISTOLOGIC_TYPE_OPTIONS'


@pytest.mark.parametrize('failure',['source_drift','stale_export','missing_source','missing_table'])
def test_reviewed_provider_changes_remain_unresolved(tmp_path,failure):
    frontend,tables,source=fixture(tmp_path)
    reconcile_frontend_providers(tmp_path,frontend,tables)
    assert 'provider_resolution' in frontend['controls'][0]
    if failure=='source_drift':source.write_text('different provider')
    elif failure=='stale_export':frontend['files']={'frontend/source.tsx':'stale-hash'}
    elif failure=='missing_source':source.unlink()
    else:tables={}
    assert reconcile_frontend_providers(tmp_path,frontend,tables)==[]
    assert 'provider_resolution' not in frontend['controls'][0]
    assert frontend['provider_reconciliation'][0]['status']!='source_provider_accounted_for'



def test_catalog_options_provider_captures_managed_rows_and_scopes(tmp_path):
    source = tmp_path / 'frontend/tabs/GeneralTab.tsx'
    source.parent.mkdir(parents=True)
    source.write_text('reviewed source')
    rule = {
        'file': 'frontend/tabs/GeneralTab.tsx',
        'expression': 'categoryDiseaseOptions.map((d) => ({ value: d, label: d }))',
        'kind': 'catalog_options',
        'table': 'disease_category_mapping',
        'value_column': 'disease_name',
        'label_column': 'disease_name',
        'scope_column': 'category',
        'destination': 'disease',
        'fallback_values': [{'value': 'Other', 'label': 'Other'}],
        'reason': 'Managed disease catalog; selection is not a clinical fact.',
        'sources': {'frontend/tabs/GeneralTab.tsx': hashlib.sha256(source.read_bytes()).hexdigest()},
    }
    data = tmp_path / 'omop_core/data'
    data.mkdir(parents=True)
    (data / 'field_inventory_frontend_providers.json').write_text(json.dumps({'rules': [rule]}))
    frontend = {
        'files': {rule['file']: rule['sources'][rule['file']]},
        'controls': [{'file': rule['file'], 'expression': rule['expression'], 'field': None}],
        'unresolved': [],
    }
    tables = {'disease_category_mapping': [
        {'id': 1, 'disease_name': 'Multiple Myeloma', 'category': 'MM'},
        {'id': 2, 'disease_name': 'Myeloma kidney', 'category': 'MM'},
    ]}
    rows = reconcile_frontend_providers(tmp_path, frontend, tables)
    assert [r['canonical_value']['value'] for r in rows] == [
        'Multiple Myeloma', 'Myeloma kidney', 'Other']
    assert {r['destination_path'] for r in rows} == {'disease'}
    assert [r['scope']['disease'] for r in rows[:2]] == ['MM', 'MM']
    assert rows[2]['scope']['basis'] == 'enum_fallback'
    assert rows[2]['search_evidence'][0]['method'] == 'reviewed_source_provider_fallback'
    assert {r['reference_table'] for r in rows} == {'disease_category_mapping'}
    assert rows[0]['search_evidence'][0]['source_record']['scope'] == {'disease': 'MM'}
    assert frontend['controls'][0]['provider_resolution']['table'] == 'disease_category_mapping'


@pytest.mark.parametrize('tables', [{}, {'disease_category_mapping': [{'id': 1, 'disease_name': 'x'}]}])
def test_catalog_options_missing_table_or_columns_stays_unresolved(tmp_path, tables):
    source = tmp_path / 'frontend/tabs/GeneralTab.tsx'
    source.parent.mkdir(parents=True)
    source.write_text('reviewed source')
    rule = {
        'file': 'frontend/tabs/GeneralTab.tsx',
        'expression': 'categoryDiseaseOptions.map((d) => ({ value: d, label: d }))',
        'kind': 'catalog_options',
        'table': 'disease_category_mapping',
        'value_column': 'disease_name',
        'label_column': 'disease_name',
        'scope_column': 'category',
        'reason': 'Managed disease catalog.',
        'sources': {'frontend/tabs/GeneralTab.tsx': hashlib.sha256(source.read_bytes()).hexdigest()},
    }
    data = tmp_path / 'omop_core/data'
    data.mkdir(parents=True)
    (data / 'field_inventory_frontend_providers.json').write_text(json.dumps({'rules': [rule]}))
    frontend = {
        'files': {rule['file']: rule['sources'][rule['file']]},
        'controls': [{'file': rule['file'], 'expression': rule['expression'], 'field': None}],
        'unresolved': [],
    }
    assert reconcile_frontend_providers(tmp_path, frontend, tables) == []
    assert 'provider_resolution' not in frontend['controls'][0]
    assert frontend['provider_reconciliation'][0]['status'] == 'reference_table_missing'


def test_disease_category_fallback_matches_backend_enum():
    from omop_core.models import DiseaseCategory
    config = json.loads((ROOT / 'omop_core/data/field_inventory_frontend_providers.json').read_text())
    rule = next(r for r in config['rules']
                if r.get('kind') == 'catalog_options' and r.get('table') == 'disease_category_choice')
    assert rule['fallback_values'] == [
        {'value': choice.value, 'label': choice.label} for choice in DiseaseCategory]


def test_checked_in_provider_rules_match_current_sources_and_manifest():
    manifest = json.loads((ROOT / 'docs/field-mapping-inventory/manifest.json').read_text())
    config = json.loads((ROOT / 'omop_core/data/field_inventory_frontend_providers.json').read_text())
    frontend = manifest['frontend']
    watched = {
        'omop_core/data/field_inventory_frontend_providers.json',
        'omop_core/management/commands/export_field_mapping_inventory.py',
        'omop_core/services/field_inventory_contracts.py',
        'omop_core/services/field_inventory_frontend.py',
        'scripts/inventory-frontend-options.cjs',
    }
    source_revisions = manifest['source_revisions']['promop']['files']
    for path in watched:
        assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == source_revisions[path], path
    for rule in config['rules']:
        for path, digest in rule['sources'].items():
            assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == digest, path

    def identity(item):
        return (item['file'], item['expression'], item['kind'], item['reason'],
                json.dumps(item['sources'], sort_keys=True))

    reconciliation = frontend['provider_reconciliation']
    reconciled = {identity(r): r['status'] for r in reconciliation}
    assert set(reconciled) == {identity(r) for r in config['rules']}
    assert set(reconciled.values()) == {'source_provider_accounted_for'}
    option_ids = {row_id for record in reconciliation for row_id in record.get('option_row_ids', [])}
    assert option_ids == {row['id'] for row in manifest['rows'] if row['source'] == 'frontend_provider'}
    frontend_coverage = manifest['totals']['source_coverage']['frontend']
    assert frontend_coverage['coverage'] == 'source_providers_accounted_for'
    assert frontend_coverage['dynamic_controls'] == []
    assert frontend_coverage['unresolved_constants'] == []


def test_descriptor_capture_keeps_source_code_separate_from_clinical_approval(monkeypatch):
    from omop_core.management.commands.export_field_mapping_inventory import collect_descriptor_options
    from omop_core.services import write_descriptor
    monkeypatch.setattr(write_descriptor, 'build_writable_field_descriptor', lambda: {
        'gender': {'projection_target':'person', 'options':[{'value':'Female','code':'F'}]},
        'answer': {'projection':{'concept_id':123},'options':[{'value':0},{'value':'0'}]},
    })
    rows, source=collect_descriptor_options({})
    assert source['status']=='base_descriptors_captured'
    assert len({r['id'] for r in rows})==3
    assert rows[0]['search_evidence'][0]['option_code']=='F'
    assert rows[0]['mapping_role']=='reference'
    assert all(r['candidate_ids']==[] and r['disposition']=='needs_review' for r in rows)


def test_descriptor_capture_keeps_distinct_codes_for_a_shared_option_value(monkeypatch):
    from omop_core.management.commands.export_field_mapping_inventory import collect_descriptor_options
    from omop_core.services import write_descriptor
    monkeypatch.setattr(write_descriptor, 'build_writable_field_descriptor', lambda: {
        'first_line_therapy': {'options': [
            {'value': 'Anastrozole', 'code': 'anastrozole', 'label': 'Anastrozole (Arimidex)'},
            {'value': 'Anastrozole', 'code': 'anastrozole_maintenance',
             'label': 'Anastrozole (Arimidex) Maintenance'},
            {'value': 'Anastrozole', 'code': 'anastrozole', 'label': 'Repeated duplicate'},
            {'value': 'Unknown'},
            {'value': 'Unknown', 'code': ''},
        ]},
    })
    rows, source = collect_descriptor_options({})
    assert source['status'] == 'base_descriptors_captured'
    assert len(rows) == 3
    assert len({row['id'] for row in rows}) == 3
    assert {row['canonical_value']['value'] for row in rows} == {'Anastrozole', 'Unknown'}
    assert [row['source_label'] for row in rows[:2]] == [
        'Anastrozole (Arimidex)', 'Anastrozole (Arimidex) Maintenance']
    assert [row['search_evidence'][0]['option_code'] for row in rows[:2]] == [
        'anastrozole', 'anastrozole_maintenance']
    assert [row['scope']['option_code'] for row in rows[:2]] == [
        'anastrozole', 'anastrozole_maintenance']
    assert 'option_code' not in rows[2]['scope']


def test_descriptor_search_terms_include_label_and_stored_value():
    from omop_core.management.commands.export_field_mapping_inventory import _search_terms
    assert _search_terms({
        'source': 'descriptor_option', 'source_label': 'Dara-Pd',
        'canonical_value': {'type': 'string', 'value': 'Dara-VMP'},
    }) == ['Dara-Pd', 'Dara-VMP']
    assert _search_terms({
        'source': 'descriptor_option', 'source_label': 'Fever',
        'canonical_value': {'type': 'string', 'value': 'Fever'},
    }) == ['Fever']
    assert _search_terms({
        'source': 'promop_choice', 'source_label': 'More than 2',
        'canonical_value': {'type': 'string', 'value': 'more than 2'},
    }) == ['More than 2']


def test_descriptor_lookup_cannot_read_patient_models(monkeypatch):
    from omop_core.management.commands.export_field_mapping_inventory import collect_descriptor_options
    from omop_core.services import write_descriptor
    def forbidden():
        raise AssertionError('Must refuse before invoking runtime lookup')
    monkeypatch.setattr(write_descriptor, 'build_writable_field_descriptor', forbidden)
    rows, source=collect_descriptor_options({'field_concept_mapping':[{'status':'approved','value_vocabulary':'PatientRecord'}]})
    assert rows==[]
    assert source['status']=='unresolved_lookup_model'
