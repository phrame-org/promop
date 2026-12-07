"""The reranker reads the source context Jev is sent, as words (#3123)."""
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
    'vocabulary_id': 'LOINC', 'concept_class_id': 'Lab Test',
    'matched_synonyms': [{'text': 'Glu SerPl-mCnc', 'language_concept_id': 4180186}],
    'loinc_axes': {'component': 'Glucose', 'system': 'Ser/Plas', 'property': 'MCnc',
                   'time_aspect': 'Pt', 'scale_type': 'Qn', 'method_type': ''},
}
SNOMED_CANDIDATE = {
    'concept_id': 2, 'concept_name': 'Glucose measurement, serum', 'vocabulary_id': 'SNOMED',
    'concept_class_id': 'Procedure', 'matched_synonyms': [], 'loinc_axes': None,
}


# --- the source's text -------------------------------------------------------------

def test_the_source_is_everything_the_context_knows_it_by():
    assert reranker._source_text('GLU', 'Glucose', GLUCOSE) == (
        'Glucose'
        # what the sending system attached, the loaded concept, UMLS, the SNOMED reference;
        # its own description again ("Glucose") is not a second name
        '. Also called: GLUCOSE, SERUM; Glucose [Mass/volume] in Serum or Plasma; Glucose lab; '
        'Glucose measurement'
        '. Method: Hexokinase. Body site: Left arm'
        '. Code system: LOINC')


def test_a_patients_value_is_not_part_of_what_the_code_is():
    text = reranker._source_text('GLU', 'Glucose', GLUCOSE)
    assert 'High' not in text and 'mg/dL' not in text and '5.4' not in text


def test_at_most_four_other_names_most_direct_first():
    text = reranker._source_text('GLU', 'Glucose', GLUCOSE)
    assert 'Blood glucose measurement' not in text, 'the fifth name is left out'
    fewer = {**GLUCOSE, 'source_metadata': {}}
    assert 'Also called: Glucose lab; Glucose measurement; Blood glucose measurement' in \
        reranker._source_text('GLU', 'Glucose', fewer)


@pytest.mark.parametrize('description, context, expected', [
    ('Aspirin', None, 'Aspirin'),
    ('Aspirin', {}, 'Aspirin'),
    ('', {'original_description': 'From the context'}, 'From the context'),
    ('', {}, 'A-1'),
    ('  spaced \n out ', None, 'spaced out'),
])
def test_without_context_the_source_is_its_description_as_before(description, context, expected):
    assert reranker._source_text('A-1', description, context) == expected


def test_aggregated_metadata_names_the_code_too():
    """The inventory's summary keeps ``display`` and ``text`` beside the resource."""
    context = {'source_metadata': {'display': 'Sodium level', 'text': 'NA', 'records': 4,
                                   'category': {'top': 'laboratory'}}}
    assert reranker._source_text('NA', 'Sodium', context) == 'Sodium. Also called: Sodium level; NA'


def test_a_resource_that_lists_a_panel_lends_only_the_codes_own_name():
    """Epic files a set of vital signs under one resource, each with its LOINC."""
    panel = [{'code': code, 'display': display} for code, display in (
        ('8716-3', 'Vital signs'), ('9279-1', 'Respiratory rate'), ('8310-5', 'Body temperature'),
        ('8302-2', 'Body height'), ('8867-4', 'Heart rate'), ('29463-7', 'Body weight'))]
    context = {'code': '8867-4', 'source_metadata': {'fhir': {'code': {'coding': panel}}}}
    assert reranker._source_text('8867-4', 'Pulse', context) == 'Pulse. Also called: Heart rate'
    assert reranker._source_text('LOCAL-9', 'Pulse', {**context, 'code': 'LOCAL-9'}) == 'Pulse'
    # a few codings are names of the one thing, the code's own first
    pair = {'code': '8867-4', 'source_metadata': {'code': {'coding': panel[:1] + panel[4:5]}}}
    assert reranker._source_text('8867-4', 'Pulse', pair) == 'Pulse. Also called: Heart rate; Vital signs'


# --- a candidate's text ---------------------------------------------------------------

def test_a_candidate_shows_its_code_system_when_the_source_expects_one():
    assert reranker._candidate_text(LOINC_CANDIDATE, GLUCOSE) == (
        'Glucose [Mass/volume] in Serum or Plasma; Glu SerPl-mCnc. Code system: LOINC')
    assert reranker._candidate_text(SNOMED_CANDIDATE, GLUCOSE) == (
        'Glucose measurement, serum. Code system: SNOMED')


def test_a_fact_the_source_does_not_state_is_not_shown_on_the_candidate():
    """A label on one side alone is a word that may happen to match, not evidence."""
    for context in (None, {}, {'original_description': 'Glucose', 'omop_table': 'measurement'}):
        assert reranker._candidate_text(LOINC_CANDIDATE, context) == \
            'Glucose [Mass/volume] in Serum or Plasma; Glu SerPl-mCnc'
        assert reranker._candidate_text(SNOMED_CANDIDATE, context) == 'Glucose measurement, serum'
    only_expected = {'expected_vocabulary': {'vocabulary_id': 'LOINC'}}
    assert reranker._candidate_text(LOINC_CANDIDATE, only_expected).endswith('mCnc. Code system: LOINC')


def test_the_class_and_the_kind_of_record_are_shown_on_neither_side():
    """The prototype's "clinical observation" against LOINC's class of that name (#3123)."""
    context = {**GLUCOSE, 'omop_table': 'observation', 'expected_domain': 'Observation'}
    candidate = {**LOINC_CANDIDATE, 'concept_class_id': 'Clinical Observation', 'domain_id': 'Observation'}
    texts = reranker._source_text('GLU', 'Glucose', context) + reranker._candidate_text(candidate, context)
    assert 'bservation' not in texts


def test_the_loinc_axes_are_not_written_out():
    """The axis rules already dropped every candidate that conflicts with a settled axis,
    so the words would be the same on every LOINC pair (measured, #3123)."""
    texts = reranker._source_text('GLU', 'Glucose', GLUCOSE) + reranker._candidate_text(LOINC_CANDIDATE, GLUCOSE)
    for word in ('Ser/Plas', 'MCnc', 'SCnc', 'Qn', 'Component', 'Property'):
        assert word not in texts.replace('Glu SerPl-mCnc', '')


# --- bounded and never an error ----------------------------------------------------------

def test_each_side_is_bounded_whatever_was_attached():
    long = 'x' * 5000
    context = {'source_metadata': {'code': {'text': long, 'coding': [{'display': long}] * 3},
                                   'method': {'text': long}, 'bodySite': {'text': long}},
               'umls_preferred_name': long,
               'expected_vocabulary': {'vocabulary_id': long}}
    text = reranker._source_text('C', long, context)
    assert len(text) <= reranker.MAX_TEXT_CHARS
    assert reranker._source_text('C', long, {'expected_vocabulary': {'vocabulary_id': 'LOINC'}}) \
        .endswith('x. Code system: LOINC'), 'a long description does not push the code system out'
    candidate = {'concept_name': long, 'vocabulary_id': long, 'loinc_axes': {'component': long},
                 'matched_synonyms': [{'text': long}] * 9}
    assert len(reranker._candidate_text(candidate, context)) <= reranker.MAX_TEXT_CHARS


@pytest.mark.parametrize('context', [
    'not a dict', 7, [],
    {'source_metadata': 'text'}, {'source_metadata': ['a']}, {'source_metadata': {'fhir': 'x'}},
    {'source_metadata': {'code': 'A plain code'}}, {'source_metadata': {'code': {'coding': 'x'}}},
    {'source_metadata': {'code': {'coding': [None, 3, {'display': None}]}, 'method': 5,
                         'bodySite': {'coding': 'x'}}},
    {'loinc_axes': 'Qn'}, {'loinc_axes': {'component': None, 'system': 5, 'property': [None, 'MCnc']}},
    {'expected_vocabulary': 'LOINC'}, {'expected_vocabulary': {'vocabulary_id': None}},
    {'snomed': 'x'}, {'snomed': {'references': [None, {'concept_name': 3}]}},
    {'loaded_source_concept': 'x', 'umls_preferred_name': None},
    {'umls_preferred_name': True, 'source_metadata': {'code': {'text': False}}},
])
def test_a_context_of_the_wrong_shape_is_read_as_far_as_it_goes_and_never_raises(context):
    text = reranker._source_text('C-1', 'Described', context)
    assert text.startswith('Described') and 'True' not in text and 'False' not in text
    for candidate in (LOINC_CANDIDATE, SNOMED_CANDIDATE,
                      {'concept_id': 3, 'concept_name': None, 'loinc_axes': 'x', 'vocabulary_id': None}):
        assert isinstance(reranker._candidate_text(candidate, context), str)


# --- through the ranker and the pipeline -----------------------------------------------

def test_the_ranker_passes_the_context_to_both_texts(monkeypatch):
    model = FakeModel([0.2, 0.9])
    monkeypatch.setattr(reranker, '_get_model', lambda: model)

    chosen, _note, _alts = reranker.rank_candidates_reranker(
        'GLU', [LOINC_CANDIDATE, SNOMED_CANDIDATE], 'Glucose', source_context=GLUCOSE)

    assert chosen['concept_id'] == 2
    assert model.pairs == [
        (reranker._source_text('GLU', 'Glucose', GLUCOSE), reranker._candidate_text(LOINC_CANDIDATE, GLUCOSE)),
        (reranker._source_text('GLU', 'Glucose', GLUCOSE), reranker._candidate_text(SNOMED_CANDIDATE, GLUCOSE)),
    ]
    assert model.pairs[0][0].endswith('Code system: LOINC')


@pytest.mark.django_db
def test_the_ranker_reads_no_database(monkeypatch, django_assert_num_queries):
    monkeypatch.setattr(reranker, '_get_model', lambda: FakeModel())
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
def test_a_run_gives_the_reranker_what_it_gives_jev(monkeypatch):
    """A real Suggest run with the reranker: only retrieval and the model are stubbed."""
    model = FakeModel()
    monkeypatch.setattr(reranker, '_get_model', lambda: model)
    source = ConceptFactory(concept_code='123-4', concept_name='Canonical source name',
                            standard_concept=None)
    target = ConceptFactory(concept_name='Candidate destination',
                            vocabulary=VocabularyFactory(vocabulary_id='SNOMED'))
    release = UmlsRelease.objects.create(release_version='context-test')
    cui = UmlsConcept.objects.create(cui='C123', preferred_name='UMLS source name', release=release)
    UmlsSourceCode.objects.create(concept=cui, root_source='LNC', code='123-4',
                                  name='UMLS source name', is_preferred=True)
    monkeypatch.setattr(suggest, 'lexical_candidates', Mock(return_value=[{
        'concept_id': target.pk, 'concept_name': target.concept_name,
        'concept_code': target.concept_code, 'vocabulary_id': target.vocabulary_id,
        'domain_id': target.domain_id, 'concept_class_id': target.concept_class_id,
        'retrieval': 'lexical', 'lexical_score': 0.8,
    }]))
    SourceCodeConceptMapping.objects.create(
        source_code='123-4', source_vocabulary_id='LOINC',
        source_code_description='Original local description', source_concept=source,
        omop_table='measurement', domain_id='Measurement', occurrence_count=12,
        source_metadata={'fhir': {'code': {'text': 'What the hospital called it'},
                                  'subject': {'reference': 'Patient/1'}}},
    )

    suggest.suggest_mappings('measurement', strategies=['lexical'], ranking_model='reranker')

    [(query, candidate)] = model.pairs
    for part in ('Original local description', 'What the hospital called it',
                 'Canonical source name', 'UMLS source name',
                 # a LOINC source code is a laboratory-style test: LOINC is expected
                 'Code system: LOINC'):
        assert part in query, part
    assert 'Patient/1' not in query
    assert candidate == 'Candidate destination. Code system: SNOMED'
