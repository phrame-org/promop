"""The reranker works from the source context Jev is sent (#3123).

The names in the context are its text; the expected code system is a rule applied to
its scores.
"""
from unittest.mock import Mock

import pytest

from omop_core.mapping import reranker
from omop_core.mapping import suggestions as suggest
from omop_core.mapping.suggestion_context import build_source_context
from omop_core.models import SourceCodeConceptMapping, UmlsConcept, UmlsRelease, UmlsSourceCode
from tests.factories import ConceptFactory, VocabularyFactory


class FakeModel:
    def __init__(self, scores=None):
        self.scores = scores
        self.pairs = None

    def predict(self, pairs, **kwargs):
        self.pairs = pairs
        return self.scores or [0.9] + [0.1] * (len(pairs) - 1)


GLUCOSE = {
    'code': 'GLU', 'vocabulary_id': 'urn:oid:1.2.3',
    'original_description': 'Glucose',
    'loaded_source_concept': {'name': 'Glucose lab'},
    'umls_preferred_name': 'Glucose measurement',
    'omop_table': 'measurement', 'expected_domain': 'Measurement',
    'source_metadata': {'fhir': {
        'code': {'text': 'GLUCOSE, SERUM', 'coding': [
            {'system': 'http://loinc.org', 'code': '2345-7',
             'display': 'Glucose [Mass/volume] in Serum or Plasma'},
            {'system': 'urn:oid:1.2.3', 'code': 'GLU', 'display': 'Glucose'}]},
        'method': {'coding': [{'display': 'Hexokinase'}]},
        'bodySite': {'text': 'Left arm'},
        'valueQuantity': {'value': 5.4, 'unit': 'mg/dL'},
        'interpretation': [{'text': 'High'}],
    }},
    'loinc_axes': {'component': 'Glucose', 'system': 'Ser/Plas', 'property': ['MCnc', 'SCnc'],
                   'method_type': ''},
    'snomed': {'references': [{'concept_id': 7, 'concept_name': 'Blood glucose measurement'}]},
    'expected_vocabulary': {'vocabulary_id': 'LOINC', 'reason': 'The sending system attached a LOINC coding'},
}
LOINC_CANDIDATE = {
    'concept_id': 1, 'concept_name': 'Glucose [Mass/volume] in Serum or Plasma',
    'vocabulary_id': 'LOINC', 'concept_class_id': 'Lab Test', 'domain_id': 'Measurement',
    'matched_synonyms': [{'text': 'Glu SerPl-mCnc', 'language_concept_id': 4180186}],
    'loinc_axes': {'component': 'Glucose', 'system': 'Ser/Plas', 'property': 'MCnc',
                   'time_aspect': 'Pt', 'scale_type': 'Qn', 'method_type': ''},
}
SNOMED_CANDIDATE = {
    'concept_id': 2, 'concept_name': 'Glucose measurement, serum', 'vocabulary_id': 'SNOMED',
    'concept_class_id': 'Procedure', 'matched_synonyms': [], 'loinc_axes': None,
}
EXPECTS_LOINC = {'expected_vocabulary': {'vocabulary_id': 'LOINC'}}


def use(monkeypatch, scores=None):
    model = FakeModel(scores)
    monkeypatch.setattr(reranker, '_get_model', lambda: model)
    return model


# --- the source's text: what it is known by ----------------------------------------

def test_the_source_is_every_name_the_context_knows_it_by():
    assert reranker._source_text('GLU', 'Glucose', GLUCOSE) == (
        'Glucose'
        # what the sending system attached, the loaded concept, UMLS; its own
        # description again ("Glucose", its own coding's display) is not a second name
        '. Also called: GLUCOSE, SERUM; Glucose [Mass/volume] in Serum or Plasma; Glucose lab; '
        'Glucose measurement'
        '. Method: Hexokinase. Body site: Left arm')


def test_at_most_four_other_names_most_direct_first():
    text = reranker._source_text('GLU', 'Glucose', GLUCOSE)
    assert 'Blood glucose measurement' not in text, 'the fifth name, the SNOMED reference, is left out'
    fewer = {**GLUCOSE, 'source_metadata': {}}
    assert reranker._source_text('GLU', 'Glucose', fewer) == \
        'Glucose. Also called: Glucose lab; Glucose measurement; Blood glucose measurement'


def test_what_the_context_says_about_the_source_is_not_written_into_the_text():
    """Labels are words the model would match, not evidence it could weigh (#3123)."""
    context = {**GLUCOSE, 'omop_table': 'observation', 'expected_domain': 'Observation'}
    candidate = {**LOINC_CANDIDATE, 'concept_class_id': 'Clinical Observation', 'domain_id': 'Observation'}
    texts = reranker._source_text('GLU', 'Glucose', context) + ' | ' + reranker._candidate_text(candidate)
    for word in (
        'LOINC', 'Code system',                # the expected code system: a rule, below
        'bservation', 'Lab Test', 'Class',     # the table, the domain, the candidate's class
        'Ser/Plas', 'SCnc', 'Qn', 'Component',  # the LOINC axes: applied to the candidate list
        'High', 'mg/dL', '5.4',                # one patient's value is not what the code is
    ):
        assert word not in texts, word


@pytest.mark.parametrize('description, context, expected', [
    ('Aspirin', None, 'Aspirin'),
    ('Aspirin', {}, 'Aspirin'),
    ('Aspirin', EXPECTS_LOINC, 'Aspirin'),
    ('', {'original_description': 'From the context'}, 'From the context'),
    ('', {}, 'A-1'),
    ('  spaced \n out ', None, 'spaced out'),
])
def test_without_other_names_the_source_is_its_description_as_before(description, context, expected):
    assert reranker._source_text('A-1', description, context) == expected


def test_epics_vital_signs_coding_is_not_a_name_of_each_vital_sign():
    """Epic files every vital sign under LOINC 8716-3 beside its own code (#1778)."""
    codings = [{'code': '8716-3', 'display': 'Vital signs'}, {'code': '8867-4', 'display': 'Heart rate'}]
    context = {'code': 'EPIC-8', 'source_metadata': {'fhir': {'code': {'coding': codings}}}}
    assert reranker._source_text('EPIC-8', 'Pulse', context) == 'Pulse. Also called: Heart rate'
    # ... unless it is the code being mapped
    own = {'code': '8716-3', 'source_metadata': {'code': {'coding': codings[:1]}}}
    assert reranker._source_text('8716-3', 'Vitals', own) == 'Vitals. Also called: Vital signs'


def test_a_resource_that_lists_a_panel_lends_only_the_codes_own_name():
    panel = [{'code': code, 'display': display} for code, display in (
        ('9279-1', 'Respiratory rate'), ('8310-5', 'Body temperature'), ('8302-2', 'Body height'),
        ('8867-4', 'Heart rate'), ('29463-7', 'Body weight'))]
    context = {'code': '8867-4', 'source_metadata': {'fhir': {'code': {'coding': panel}}}}
    assert reranker._source_text('8867-4', 'Pulse', context) == 'Pulse. Also called: Heart rate'
    assert reranker._source_text('LOCAL-9', 'Pulse', {**context, 'code': 'LOCAL-9'}) == 'Pulse'
    # a few codings are names of the one thing, the code's own first
    pair = {'code': '8867-4', 'source_metadata': {'code': {'coding': panel[:1] + panel[3:4]}}}
    assert reranker._source_text('8867-4', 'Pulse', pair) == 'Pulse. Also called: Heart rate; Respiratory rate'


def test_aggregated_metadata_lends_a_name_only_when_it_gives_one():
    """The inventory gathers ``text`` and ``display`` over every record, as lists."""
    one = {'source_metadata': {'text': ['Blood Pressure', 'blood pressure'], 'display': ['Vital signs'],
                               'records': 4, 'category': {'top': 'laboratory'}}}
    assert reranker._source_text('BP', 'Vitals', one) == 'Vitals. Also called: Blood Pressure; Vital signs'
    several = {'source_metadata': {'text': ['Pulse', 'Resp'], 'display': 'Sodium level'}}
    assert reranker._source_text('X', 'Vitals', several) == 'Vitals. Also called: Sodium level'


def test_a_body_site_given_as_a_list_is_read():
    context = {'source_metadata': {'bodySite': [{'coding': [{'display': 'Left knee'}]}, {'text': 'Right knee'}]}}
    assert reranker._source_text('P', 'Arthroscopy', context) == 'Arthroscopy. Body site: Left knee'


# --- a candidate's text ---------------------------------------------------------------

def test_a_candidate_is_its_name_and_matched_synonyms():
    assert reranker._candidate_text(LOINC_CANDIDATE) == 'Glucose [Mass/volume] in Serum or Plasma; Glu SerPl-mCnc'
    assert reranker._candidate_text(SNOMED_CANDIDATE) == 'Glucose measurement, serum'


# --- the expected code system is a rule, not a word ------------------------------------

def test_the_best_candidate_in_the_expected_code_system_is_chosen_when_it_fits(monkeypatch):
    use(monkeypatch, [0.62, 0.95])

    chosen, note, alternatives = reranker.rank_candidates_reranker(
        'GLU', [LOINC_CANDIDATE, SNOMED_CANDIDATE], 'Glucose', source_context=EXPECTS_LOINC)

    assert chosen['concept_id'] == 1, 'the LOINC candidate, though the SNOMED name is closer'
    assert [(a['concept_id'], a['confidence']) for a in alternatives] == [(2, 0.95), (1, 0.62)], \
        'the scores are the model\'s own, unchanged, best first'
    assert note.startswith('medium confidence (Reranker 62%)')
    assert 'LOINC is expected for this source' in note
    assert suggest.chosen_confidence(chosen, alternatives) == 0.62


def test_a_candidate_that_does_not_fit_is_not_chosen_for_its_code_system(monkeypatch):
    use(monkeypatch, [0.29, 0.95])
    chosen, note, _alts = reranker.rank_candidates_reranker(
        'GLU', [LOINC_CANDIDATE, SNOMED_CANDIDATE], 'Glucose', source_context=EXPECTS_LOINC)
    assert chosen['concept_id'] == 2 and 'is expected' not in note


def test_the_rule_never_turns_a_decline_into_a_pick(monkeypatch):
    use(monkeypatch, [0.29, 0.2])
    chosen, note, alternatives = reranker.rank_candidates_reranker(
        'GLU', [LOINC_CANDIDATE, SNOMED_CANDIDATE], 'Glucose', source_context=EXPECTS_LOINC)
    assert chosen is None and note.startswith('No suitable concept')
    assert [a['confidence'] for a in alternatives] == [0.29, 0.2]


@pytest.mark.parametrize('context', [None, {}, {'expected_vocabulary': None},
                                     {'expected_vocabulary': {'vocabulary_id': 'RxNorm'}}])
def test_with_no_expected_code_system_among_the_candidates_the_best_score_wins(monkeypatch, context):
    use(monkeypatch, [0.62, 0.95])
    chosen, note, _alts = reranker.rank_candidates_reranker(
        'GLU', [LOINC_CANDIDATE, SNOMED_CANDIDATE], 'Glucose', source_context=context)
    assert chosen['concept_id'] == 2 and 'is expected' not in note


def test_an_expected_system_does_not_change_what_the_model_is_shown(monkeypatch):
    """Written into the text it lifted every LOINC candidate, whatever its name (#3123)."""
    plain = use(monkeypatch, [0.9, 0.1])
    reranker.rank_candidates_reranker('GLU', [LOINC_CANDIDATE, SNOMED_CANDIDATE], 'Glucose')
    expecting = use(monkeypatch, [0.9, 0.1])
    reranker.rank_candidates_reranker('GLU', [LOINC_CANDIDATE, SNOMED_CANDIDATE], 'Glucose',
                                      source_context=EXPECTS_LOINC)
    assert expecting.pairs == plain.pairs


def test_candidates_the_rounding_makes_equal_keep_the_models_order(monkeypatch):
    use(monkeypatch, [0.99981, 0.99984])
    chosen, _note, alternatives = reranker.rank_candidates_reranker(
        'GLU', [LOINC_CANDIDATE, SNOMED_CANDIDATE], 'Glucose')
    assert chosen['concept_id'] == 2, 'not the one that happened to arrive first'
    assert [a['confidence'] for a in alternatives] == [0.9998, 0.9998]


# --- bounded and never an error ----------------------------------------------------------

def test_each_side_is_bounded_and_names_give_way_before_the_rest():
    long = 'x' * 5000
    context = {'source_metadata': {'code': {'text': 'n' * 200, 'coding': [{'display': 'd' * 200}] * 3},
                                   'method': {'text': 'm' * 200}, 'bodySite': {'text': 'b' * 200}},
               'umls_preferred_name': 'u' * 200}
    text = reranker._source_text('C', long, context)
    assert len(text) <= reranker.MAX_TEXT_CHARS
    assert text.startswith('x' * reranker.MAX_DESCRIPTION_CHARS + '. ')
    assert 'Method: ' + 'm' * 100 in text and 'Also called' not in text, \
        'the names were dropped to make room, the least direct first'
    candidate = {'concept_name': long, 'matched_synonyms': [{'text': long}] * 9}
    assert len(reranker._candidate_text(candidate)) <= reranker.MAX_TEXT_CHARS


def test_a_long_description_is_not_repeated_as_its_own_other_name():
    long = 'Long description ' * 20
    context = {'source_metadata': {'code': {'text': long}}}
    assert 'Also called' not in reranker._source_text('C', long, context)


WRONG_SHAPES = [
    'not a dict', 7, [],
    {'source_metadata': 'text'}, {'source_metadata': ['a']}, {'source_metadata': {'fhir': 'x'}},
    {'source_metadata': {'code': 'LOCAL-77'}}, {'source_metadata': {'code': {'coding': 'x'}}},
    {'source_metadata': {'code': {'coding': [None, 3, {'display': None}]}, 'method': 5,
                         'bodySite': {'coding': 'x'}, 'text': 5, 'display': [None, 3, {}]}},
    {'source_metadata': {'bodySite': [], 'method': [None, 4]}},
    {'loinc_axes': 'Qn'}, {'expected_vocabulary': 'LOINC'}, {'expected_vocabulary': {'vocabulary_id': None}},
    {'snomed': 'x'}, {'snomed': {'references': 5}}, {'snomed': {'references': [None, {'concept_name': 3}]}},
    {'loaded_source_concept': 'x', 'umls_preferred_name': None},
    {'umls_preferred_name': True, 'source_metadata': {'code': {'text': False}}},
]


@pytest.mark.parametrize('context', WRONG_SHAPES)
def test_a_context_of_the_wrong_shape_is_read_as_far_as_it_goes(monkeypatch, context):
    text = reranker._source_text('C-1', 'Described', context)
    assert text.startswith('Described') and 'True' not in text and 'False' not in text
    assert 'LOCAL-77' not in text, 'a bare code is not a name'
    use(monkeypatch, [0.9, 0.1])
    chosen, _note, alternatives = reranker.rank_candidates_reranker(
        'C-1', [LOINC_CANDIDATE, SNOMED_CANDIDATE], 'Described', source_context=context)
    assert chosen['concept_id'] == 1 and len(alternatives) == 2


@pytest.mark.parametrize('candidate', [
    {'concept_id': 3, 'concept_name': None, 'matched_synonyms': 5, 'vocabulary_id': None},
    {'concept_id': 3, 'concept_name': 'Named', 'matched_synonyms': 'abc'},
])
def test_a_candidate_of_the_wrong_shape_is_scored_by_its_name(monkeypatch, candidate):
    model = use(monkeypatch, [0.9])
    chosen, _note, _alts = reranker.rank_candidates_reranker('C', [candidate], 'Described',
                                                             source_context=EXPECTS_LOINC)
    assert chosen == candidate and model.pairs[0][1] == (candidate['concept_name'] or '')


def test_text_that_cannot_be_built_degrades_like_a_scoring_failure(monkeypatch):
    """The ranker's contract is to degrade, never to raise into the run."""
    use(monkeypatch)
    monkeypatch.setattr(reranker, '_source_text', Mock(side_effect=TypeError('boom')))
    chosen, note, alternatives = reranker.rank_candidates_reranker('C', [LOINC_CANDIDATE], 'Described')
    assert chosen == LOINC_CANDIDATE and 'Ranking model unavailable' in note and alternatives is None


# --- through the ranker and the pipeline -----------------------------------------------

def test_the_ranker_shows_the_model_the_names_on_both_sides(monkeypatch):
    model = use(monkeypatch, [0.2, 0.9])
    reranker.rank_candidates_reranker('GLU', [LOINC_CANDIDATE, SNOMED_CANDIDATE], 'Glucose',
                                      source_context={**GLUCOSE, 'expected_vocabulary': None})
    query = reranker._source_text('GLU', 'Glucose', GLUCOSE)
    assert model.pairs == [(query, reranker._candidate_text(LOINC_CANDIDATE)),
                           (query, reranker._candidate_text(SNOMED_CANDIDATE))]
    assert 'GLUCOSE, SERUM' in query


@pytest.mark.django_db
def test_the_ranker_reads_no_database(monkeypatch, django_assert_num_queries):
    use(monkeypatch)
    concept = ConceptFactory()
    context = build_source_context(
        source_code='LOCAL', vocabulary_id='', description='Local description', source_concept=concept,
        umls_name='UMLS name', domain_id='Measurement', omop_table='measurement',
        source_metadata={'code': {'text': 'Attached name'}})
    candidate = {'concept_id': concept.pk, 'concept_name': concept.concept_name,
                 'vocabulary_id': concept.vocabulary_id}
    with django_assert_num_queries(0):
        chosen, _note, _alts = reranker.rank_candidates_reranker(
            'LOCAL', [candidate], 'Local description', source_context=context)
    assert chosen == candidate


@pytest.mark.django_db
def test_a_run_gives_the_reranker_the_context_it_gives_jev(monkeypatch):
    """A real Suggest run with the reranker: only retrieval and the model are stubbed."""
    # The SNOMED name scores higher; LOINC is expected, because the source code is LOINC.
    by_text = {'Closer name elsewhere': 0.95, 'Expected destination': 0.62}

    class ByName(FakeModel):
        def predict(self, pairs, **kwargs):
            self.pairs = pairs
            return [by_text[text] for _query, text in pairs]

    model = ByName()
    monkeypatch.setattr(reranker, '_get_model', lambda: model)
    source = ConceptFactory(concept_code='123-4', concept_name='Canonical source name',
                            standard_concept=None)
    snomed = ConceptFactory(concept_name='Closer name elsewhere',
                            vocabulary=VocabularyFactory(vocabulary_id='SNOMED'))
    loinc = ConceptFactory(concept_name='Expected destination',
                           vocabulary=VocabularyFactory(vocabulary_id='LOINC'))
    release = UmlsRelease.objects.create(release_version='context-test')
    cui = UmlsConcept.objects.create(cui='C123', preferred_name='UMLS source name', release=release)
    UmlsSourceCode.objects.create(concept=cui, root_source='LNC', code='123-4',
                                  name='UMLS source name', is_preferred=True)
    monkeypatch.setattr(suggest, 'lexical_candidates', Mock(return_value=[{
        'concept_id': c.pk, 'concept_name': c.concept_name, 'concept_code': c.concept_code,
        'vocabulary_id': c.vocabulary_id, 'domain_id': c.domain_id,
        'concept_class_id': c.concept_class_id, 'retrieval': 'lexical', 'lexical_score': 0.8,
    } for c in (snomed, loinc)]))
    row = SourceCodeConceptMapping.objects.create(
        source_code='123-4', source_vocabulary_id='LOINC',
        source_code_description='Original local description', source_concept=source,
        omop_table='measurement', domain_id='Measurement', occurrence_count=12,
        source_metadata={'fhir': {'code': {'text': 'What the hospital called it'}}},
    )

    suggest.suggest_mappings('measurement', strategies=['lexical'], ranking_model='reranker')

    query = model.pairs[0][0]
    assert all(pair[0] == query for pair in model.pairs)
    for part in ('Original local description', 'What the hospital called it',
                 'Canonical source name', 'UMLS source name'):
        assert part in query, part
    assert {text for _query, text in model.pairs} == set(by_text)
    row.refresh_from_db()
    assert row.target_concept_id == loinc.pk, 'the expected code system decided between them'
    assert row.suggestion_confidence == 0.62, "the stored score is the chosen candidate's own"
