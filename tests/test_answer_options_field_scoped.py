"""Field-scoped answer option resolution (#3408)."""
from contextlib import contextmanager

import pytest
from django.db import connection
from django.utils import timezone

from omop_core.models import (
    FieldChoice, FieldChoiceCode, FieldConceptMapping, Her2Status,
)
from omop_core.services.write_descriptor import (
    _DIRECT_MULTI_FIELDS, _TAB_OWNED_ANSWER_SETS, _field_choice_options,
    answer_options, build_writable_field_descriptor,
)
from tests.factories import ConceptFactory

pytestmark = pytest.mark.django_db


@contextmanager
def _captured_queries():
    queries = []

    def wrapper(execute, sql, params, many, context):
        queries.append((sql, params))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrapper):
        yield queries


def _flatten(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _flatten(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _flatten(item)
    else:
        yield value


def _choice(field, display, *, sort_order=0, code='', value='', context_key='',
            retired=False, codes=()):
    choice = FieldChoice.objects.create(
        field_name=field,
        display=display,
        sort_order=sort_order,
        code=code,
        value=value,
        context_key=context_key,
        retired_at=timezone.now() if retired else None,
    )
    for code_value, primary in codes:
        FieldChoiceCode.objects.create(
            choice=choice,
            vocabulary_id='SNOMED',
            code=code_value,
            is_primary=primary,
        )
    return choice


def _approved_mapping(field_name, *, value_vocabulary='Her2Status',
                      value_kind='string', omop_table='observation',
                      source_value=None, concept=None):
    return FieldConceptMapping.objects.create(
        field_name=field_name,
        concept=concept if concept is not None else ConceptFactory(),
        vocabulary_id='SNOMED',
        concept_code='MAP-1',
        omop_table=omop_table,
        source_value=(f'mapped-source-{field_name}'
                      if source_value is None else source_value),
        value_kind=value_kind,
        status='approved',
        value_vocabulary=value_vocabulary,
    )


def test_single_field_call_filters_choices_and_codes_before_prefetch():
    target = _choice(
        'stem_cell_transplant_history', 'autologous SCT', sort_order=0,
        codes=(('SCT-AUTO', True),),
    )
    other_ids = []
    for n in range(25):
        other = _choice(
            f'other_field_{n}', f'Unrelated {n}',
            codes=((f'OTHER-{n}', True),),
        )
        other_ids.append(other.pk)

    with _captured_queries() as queries:
        options = answer_options({'stem_cell_transplant_history'})

    assert options == {
        'stem_cell_transplant_history': [
            {'value': 'autologous SCT', 'code': 'SCT-AUTO'},
        ],
    }
    field_queries = [
        (sql, params) for sql, params in queries
        if 'FROM "field_choice"' in sql
    ]
    code_queries = [
        (sql, params) for sql, params in queries
        if 'FROM "field_choice_code"' in sql
    ]
    assert len(field_queries) == 1
    assert len(code_queries) == 1
    field_params = list(_flatten(field_queries[0][1]))
    assert 'stem_cell_transplant_history' in field_params
    assert all(f'other_field_{n}' not in field_params for n in range(25))
    code_params = list(_flatten(code_queries[0][1]))
    assert target.pk in code_params
    assert all(other_id not in code_params for other_id in other_ids)


def test_multi_field_call_loads_only_requested_fields():
    _choice('planned_therapies', 'VRd', codes=(('VRD', True),))
    _choice('stem_cell_transplant_history', 'allogeneic SCT')
    unrequested = _choice(
        'not_requested_field', 'Unrelated',
        codes=(('UNREQUESTED', True),),
    )

    with _captured_queries() as queries:
        options = answer_options(
            {'planned_therapies', 'stem_cell_transplant_history'})

    assert options == {
        'planned_therapies': [{'value': 'VRd', 'code': 'VRD'}],
        'stem_cell_transplant_history': [
            {'value': 'allogeneic SCT', 'code': None},
        ],
    }
    field_queries = [
        (sql, params) for sql, params in queries
        if 'FROM "field_choice"' in sql
    ]
    assert len(field_queries) == 1
    field_params = list(_flatten(field_queries[0][1]))
    assert 'planned_therapies' in field_params
    assert 'stem_cell_transplant_history' in field_params
    assert 'not_requested_field' not in field_params
    code_queries = [
        (sql, params) for sql, params in queries
        if 'FROM "field_choice_code"' in sql
    ]
    code_params = [
        value for _sql, params in code_queries for value in _flatten(params)
    ]
    assert unrequested.pk not in code_params


def test_curated_field_choice_shape_order_dedupe_and_exclusions():
    field = 'planned_therapies'
    _choice(
        field, 'Dup', sort_order=0,
        codes=(('SECONDARY', False), ('PRIMARY', True)),
    )
    _choice(
        field, 'Dup from another context', sort_order=1, value='Dup',
        codes=(('IGNORED-DUP', True),),
    )
    _choice(
        field, 'Renamed Label', sort_order=2, value='Stored Value',
    )
    _choice(field, 'Plain', sort_order=3)
    _choice(field, 'Retired', sort_order=4, retired=True)
    _choice(
        field, 'Lookup decision', sort_order=5,
        context_key='lookup:her2-status',
    )

    expected = [
        {'value': 'Dup', 'code': 'PRIMARY'},
        {'value': 'Stored Value', 'code': None, 'label': 'Renamed Label'},
        {'value': 'Plain', 'code': None},
    ]
    assert answer_options({field})[field] == expected
    assert build_writable_field_descriptor()[field]['options'] == expected


def test_approved_mapping_vocabulary_wins_and_matches_descriptor():
    field = 'planned_therapies'
    _choice(field, 'Fallback choice', codes=(('FALLBACK', True),))
    Her2Status.objects.create(code='pos', title='Positive')
    Her2Status.objects.create(code='neg', title='Negative')
    _approved_mapping(field, value_vocabulary='Her2Status')

    expected = [{'value': 'Negative'}, {'value': 'Positive'}]
    assert answer_options({field})[field] == expected
    assert build_writable_field_descriptor()[field]['options'] == expected


def test_unknown_mapping_vocabulary_falls_back_and_matches_descriptor():
    field = 'planned_therapies'
    _choice(field, 'Curated choice', codes=(('CURATED', True),))
    _approved_mapping(field, value_vocabulary='NoSuchVocabulary')

    expected = [{'value': 'Curated choice', 'code': 'CURATED'}]
    assert answer_options({field})[field] == expected
    assert build_writable_field_descriptor()[field]['options'] == expected


@pytest.mark.parametrize('create_kwargs,update_kwargs', [
    ({}, {'status': 'proposed'}),
    ({}, {'value_kind': 'json'}),
    ({}, {'omop_table': 'no-such-table'}),
    ({'source_value': 'x'}, {'concept': None}),
    ({'source_value': ''}, {'empty_concept': True}),
])
def test_non_qualifying_mapping_falls_back_to_field_choices(create_kwargs, update_kwargs):
    field = 'planned_therapies'
    _choice(field, 'Curated choice', codes=(('CURATED', True),))
    Her2Status.objects.create(code='pos', title='Positive')
    mapping = _approved_mapping(field, **create_kwargs)
    updates = dict(update_kwargs)
    if updates.pop('empty_concept', False):
        updates['concept'] = ConceptFactory(concept_code='')
    FieldConceptMapping.objects.filter(pk=mapping.pk).update(**updates)

    assert answer_options({field})[field] == [
        {'value': 'Curated choice', 'code': 'CURATED'},
    ]


def test_wrong_breast_mapping_never_binds_answer_vocabulary():
    field = 'ki67_proliferation_index'
    _choice(field, 'Curated choice', codes=(('CURATED', True),))
    Her2Status.objects.create(code='pos', title='Positive')
    _approved_mapping(field, value_vocabulary='Her2Status')
    FieldConceptMapping.objects.filter(field_name=field).update(
        vocabulary_id='LOINC', concept_code='85319-2')

    assert answer_options({field})[field] == [
        {'value': 'Curated choice', 'code': 'CURATED'},
    ]


def test_tab_owned_answers_stay_unoffered_without_loading_field_choices():
    Her2Status.objects.create(code='pos', title='Positive')
    for field in sorted(_TAB_OWNED_ANSWER_SETS):
        _choice(field, 'Should stay hidden', codes=(('HIDDEN', True),))
        _approved_mapping(field, value_vocabulary='Her2Status')

    with _captured_queries() as queries:
        options = answer_options(set(_TAB_OWNED_ANSWER_SETS))

    assert options == {field: [] for field in _TAB_OWNED_ANSWER_SETS}
    assert not [
        (sql, params) for sql, params in queries
        if 'FROM "field_choice"' in sql or 'FROM "field_choice_code"' in sql
    ]


def test_direct_multi_fields_keep_curated_choices_over_mapping_vocabulary():
    field = 'breast_tumor_location'
    assert field in _DIRECT_MULTI_FIELDS
    _choice(field, 'Left', codes=(('LEFT', True),))
    Her2Status.objects.create(code='pos', title='Positive')
    _approved_mapping(field, value_vocabulary='Her2Status')

    expected = [{'value': 'Left', 'code': 'LEFT'}]
    assert answer_options({field})[field] == expected
    descriptor = build_writable_field_descriptor()
    assert descriptor[field]['options'] == expected
    assert descriptor[field]['multiple'] is True


def test_unscoped_field_choice_options_still_returns_all_fields():
    _choice('planned_therapies', 'VRd', sort_order=0)
    _choice('stem_cell_transplant_history', 'autologous SCT', sort_order=0)

    options = _field_choice_options()
    assert options['planned_therapies'] == [('VRd', None, 'VRd')]
    assert options['stem_cell_transplant_history'] == [
        ('autologous SCT', None, 'autologous SCT'),
    ]
