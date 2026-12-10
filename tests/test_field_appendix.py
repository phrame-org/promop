"""The field appendix is generated from the code, and says what the code does."""
import json

import pytest
from django.core.management import call_command

from omop_core.services import field_appendix as fa

pytestmark = pytest.mark.django_db


@pytest.fixture(scope='module')
def entries(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        return {entry.name: entry for entry in fa.build_entries()}


def test_every_column_is_listed_once_with_a_known_kind(entries):
    columns = [field.name for field in fa.model_fields()]
    assert 'id' not in columns and 'person' in columns
    assert sorted(entries) == sorted(columns)
    for entry in entries.values():
        assert entry.kind in fa.KINDS
        assert entry.category in fa.CATEGORIES
        assert entry.paper_kind not in (fa.ALIAS, fa.UNIT)


def test_a_rule_or_formula_is_never_a_selection(entries):
    for name in ('hr_status', 'tnbc_status', 'meets_crab', 'meets_slim', 'bmi', 'flipi_score',
                 'no_pre_existing_conditions', 'no_other_active_malignancies', 'patient_age',
                 'pod24', 'transformed_to_dlbcl', 'relapse_count', 'prior_therapy'):
        assert entries[name].kind == fa.DERIVED, name


def test_a_recorded_multi_select_is_selected_not_inferred(entries):
    for name in ('sct_eligibility', 'stem_cell_transplant_history'):
        assert entries[name].kind == fa.ALL, name


def test_a_latest_value_is_not_aggregated(entries):
    for name in ('wbc_count_thousand_per_ul', 'platelet_count_thousand_per_ul', 'sleep_hours_per_night'):
        assert entries[name].kind == fa.LATEST, name
    assert entries['median_daily_steps_30d'].kind == fa.AGGREGATED
    assert entries['white_blood_cell_count'].paper_kind == fa.LATEST
    assert entries['platelet_count_units'].paper_kind == fa.LATEST


def test_lines_of_therapy_are_projected_from_stored_episodes(entries):
    for name in ('first_line_therapy', 'second_line_therapy', 'later_therapy', 'line_of_therapy',
                 'therapy_lines_count', 'first_line_start_date'):
        entry = entries[name]
        assert entry.kind == fa.INFERRED, name
        assert 'Episode' in entry.source and 'stored' in entry.method


def test_columns_no_reader_fills_are_entered(entries):
    for name in ('preexisting_conditions', 'condition_code_icd_10', 'condition_code_snomed_ct',
                 'bone_imaging_result', 'pulmonary_function_test_result', 'pregnancy_test_result',
                 'concomitant_medication_date', 'supportive_therapy_date',
                 'no_concomitant_medication_status', 'lymph_node_status', 'liver_enzyme_levels'):
        assert entries[name].kind == fa.ENTERED, name
    # A refresh clears these two unless the value is a recorded edit.
    for name in ('lymph_node_status', 'liver_enzyme_levels'):
        assert 'clears' in entries[name].method


def test_every_alias_names_its_canonical_column_and_unit(entries):
    for name, (canonical, unit, fill) in fa.ALIAS_COLUMNS.items():
        assert name in entries and canonical in entries, name
        assert unit and fill in ('copy', 'scaled', 'own row')
        assert entries[name].kind == fa.ALIAS
        assert canonical in entries[name].method
    for pair in ('white_blood_cell_count', 'platelet_count', 'albumin_level',
                 'serum_bilirubin_level_total', 'serum_calcium_level', 'serum_creatinine_level'):
        assert pair in fa.ALIAS_COLUMNS


def test_refresh_owned_columns_all_have_a_stated_reader(entries):
    assert [name for name, entry in entries.items() if entry.unregistered] == []


def test_command_writes_tables_defaults_and_aliases(tmp_path):
    markdown, payload = tmp_path / 'appendix.md', tmp_path / 'appendix.json'
    call_command('generate_field_appendix', output=str(markdown), json=str(payload))
    text = markdown.read_text()
    assert '## Columns whose default is not null' in text
    assert '## Columns that repeat another column' in text
    assert '| `wbc_count_thousand_per_ul` | number | Selected (latest) |' in text
    rows = json.loads(payload.read_text())
    assert len(rows) == len(fa.model_fields())


def test_compare_reports_kind_and_listing_differences(entries):
    report = fa.compare(list(entries.values()), {
        'Labs': [['wbc_count_thousand_per_ul', 'number', 'Aggregated', ''],
                 ['hemoglobin_g_dl', 'number', entries['hemoglobin_g_dl'].paper_kind, ''],
                 ['no_hiv_status', 'boolean', 'Selected (latest)', '']],
    })
    assert report['listed_not_in_model'] == ['no_hiv_status']
    assert [(row['name'], row['appendix'], row['code']) for row in report['kind_changes']] == [
        ('wbc_count_thousand_per_ul', 'Aggregated', 'Selected (latest)'),
    ]
