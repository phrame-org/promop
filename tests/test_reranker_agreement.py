"""The reranker as the second ranker, and Auto-approve on agreement (#2950).

Both = Jev + the cross-encoder reranker. Jev's probability is the confidence a mapping
keeps; the reranker's choice is a vote. Agreement approves, disagreement is flagged.
"""
import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from omop_core.mapping import reranker, suggestions
from omop_core.models import SourceCodeConceptMapping, SuggestRun
from omop_core.services import suggest_auto_approve, suggest_jobs
from omop_core.services.suggest_jobs import FakeDispatcher, use_dispatcher
from patient_portal.api.views import code_mapping_list
from tests.test_suggest_auto_approve import (  # noqa: F401 - fixtures and helpers
    SUGGEST, as_candidate, client_for, execute, pick, queue_row, staff,
)

pytestmark = pytest.mark.django_db

CANDIDATES = [
    {'concept_id': 1, 'concept_name': 'Glucose [Mass/volume] in Serum', 'matched_synonyms': ['Glu']},
    {'concept_id': 2, 'concept_name': 'Glucose [Moles/volume] in Blood', 'matched_synonyms': []},
]


class FakeModel:
    def __init__(self, scores):
        self.scores = scores
        self.pairs = None

    def predict(self, pairs, **kwargs):
        self.pairs = pairs
        return self.scores


# --- the reranker ------------------------------------------------------------------

def test_the_reranker_chooses_the_best_pair_and_scores_every_candidate(monkeypatch):
    model = FakeModel([0.2, 0.9])
    monkeypatch.setattr(reranker, '_get_model', lambda: model)

    chosen, note, alternatives = reranker.rank_candidates_reranker('GLU', CANDIDATES, 'Glucose in blood')

    assert chosen['concept_id'] == 2
    assert [(a['concept_id'], a['confidence'], a['ranker']) for a in alternatives] == [
        (2, 0.9, 'reranker'), (1, 0.2, 'reranker')]
    assert 'Reranker 90%' in note and note.startswith('high confidence')
    assert model.pairs[0][0] == 'Glucose in blood', 'the source text is the query'
    assert 'Glu' in model.pairs[0][1], 'a candidate is shown with its synonyms'


def test_a_synonym_is_shown_as_its_text_not_as_the_dict_that_holds_it(monkeypatch):
    """``enrich_candidates`` stores a synonym as ``{'text', 'language_concept_id'}`` (#3116)."""
    model = FakeModel([0.9, 0.2])
    monkeypatch.setattr(reranker, '_get_model', lambda: model)
    candidates = [
        {'concept_id': 1, 'concept_name': 'Leukocytes [#/volume] in Blood', 'matched_synonyms': [
            {'text': 'WBC', 'language_concept_id': 4180186},
            {'text': '  ', 'language_concept_id': 4180186},
            {'language_concept_id': 4180186},
            None,
            {'text': 'White blood cells', 'language_concept_id': 4180186},
            'Leucocytes',
            {'text': 'A fourth synonym', 'language_concept_id': 4180186},
        ]},
        {'concept_id': 2, 'concept_name': 'White blood cell count', 'matched_synonyms': []},
    ]

    reranker.rank_candidates_reranker('WBC', candidates, 'WBC')

    assert [text for _query, text in model.pairs] == [
        'Leukocytes [#/volume] in Blood; WBC; White blood cells; Leucocytes',
        'White blood cell count',
    ], 'the first three synonyms that have text, and nothing of the dict around them'


def test_the_reranker_reads_the_synonyms_enrichment_attaches(monkeypatch, pick):
    """The shape is taken from ``enrich_candidates`` itself, not restated here."""
    from omop_core.mapping.suggestion_context import enrich_candidates
    from omop_core.models import ConceptSynonym
    from tests.factories import ConceptFactory

    language = ConceptFactory(concept_code='LANG-EN', concept_name='English')
    ConceptSynonym.objects.create(
        concept=pick, concept_synonym_name='Distinctive source assay', language_concept=language)
    model = FakeModel([0.9])
    monkeypatch.setattr(reranker, '_get_model', lambda: model)

    enriched = enrich_candidates(
        [as_candidate(pick)], 'Distinctive source assay', None, min_similarity=0.3)
    assert enriched[0]['matched_synonyms'], 'the synonym matched'
    reranker.rank_candidates_reranker('X1', enriched, 'Distinctive source assay')

    assert model.pairs[0][1] == 'Model pick; Distinctive source assay'


def test_raw_logits_become_scores_between_zero_and_one(monkeypatch):
    monkeypatch.setattr(reranker, '_get_model', lambda: FakeModel([-4.0, 3.0]))
    chosen, _note, alternatives = reranker.rank_candidates_reranker('GLU', CANDIDATES)
    assert chosen['concept_id'] == 2
    assert all(0 <= a['confidence'] <= 1 for a in alternatives)
    assert alternatives[0]['confidence'] == pytest.approx(0.9526, abs=1e-3)


def test_a_best_score_under_the_floor_is_a_decline(monkeypatch):
    monkeypatch.setattr(reranker, '_get_model', lambda: FakeModel([0.1, 0.2]))
    chosen, note, alternatives = reranker.rank_candidates_reranker('GLU', CANDIDATES)
    assert chosen is None and note.startswith('No suitable concept')
    assert suggestions._ranker_answered(chosen, note)
    assert len(alternatives) == 2


@pytest.mark.parametrize('required, expected', [(False, 1), (True, None)])
def test_when_the_model_cannot_load_the_fallback_is_marked_and_never_a_verdict(monkeypatch, required, expected):
    def boom():
        raise ImportError('no sentence-transformers')
    monkeypatch.setattr(reranker, '_get_model', boom)

    chosen, note, alternatives = reranker.rank_candidates_reranker(
        'GLU', CANDIDATES, require_model_selection=required)

    assert (chosen or {}).get('concept_id') == expected
    assert suggestions.is_fallback_note(note)
    assert alternatives is None
    assert chosen is None or suggestions._is_retrieval_fallback(chosen, note)


def test_a_scoring_error_degrades_to_the_fallback(monkeypatch):
    class Broken:
        def predict(self, *a, **k):
            raise RuntimeError('secret source text')
    monkeypatch.setattr(reranker, '_get_model', lambda: Broken())
    chosen, note, _ = reranker.rank_candidates_reranker('GLU', CANDIDATES)
    assert suggestions.is_fallback_note(note) and 'secret' not in note


def test_no_candidates_is_not_an_error():
    assert reranker.rank_candidates_reranker('GLU', [])[0] is None


# --- Both = Jev + reranker ---------------------------------------------------------

def stub_rankers(monkeypatch, jev, rerank):
    monkeypatch.setattr(suggestions, 'rank_candidates_jev', lambda *a, **k: jev)
    monkeypatch.setattr(suggestions, 'rank_candidates_reranker', lambda *a, **k: rerank)


def verdict(concept_id, confidence, ranker):
    candidate = CANDIDATES[concept_id - 1]
    return candidate, f'{ranker} ranked', [
        {'concept_id': concept_id, 'concept_name': candidate['concept_name'],
         'confidence': confidence, 'ranker': ranker}]


DECLINE = (None, 'No suitable concept: nothing fits', [])
FALLBACK = (CANDIDATES[0], 'Best-match fallback. Ranking model unavailable. Details: x', None)


def both(monkeypatch, jev, rerank):
    stub_rankers(monkeypatch, jev, rerank)
    return suggestions.rank_candidates_dispatch('GLU', CANDIDATES, ranking_model='both')


def test_agreement_keeps_jevs_pick_and_jevs_confidence(monkeypatch):
    chosen, note, alternatives, timings = both(
        monkeypatch, verdict(1, 0.8, 'jev'), verdict(1, 0.95, 'reranker'))
    assert chosen['concept_id'] == 1
    assert timings['agreement'] == 'agree' and set(timings) == {'jev_ms', 'reranker_ms', 'agreement'}
    assert suggestions.chosen_confidence(chosen, alternatives) == 0.8, 'Jev\'s probability is the stored one'
    assert 'reranker agrees' in note


def test_disagreement_is_reported_and_jev_still_wins(monkeypatch):
    chosen, note, alternatives, timings = both(
        monkeypatch, verdict(1, 0.9, 'jev'), verdict(2, 0.99, 'reranker'))
    assert chosen['concept_id'] == 1 and timings['agreement'] == 'disagree'
    assert 'reranker disagrees' in note
    assert suggestions.chosen_confidence(chosen, alternatives) == 0.9


@pytest.mark.parametrize('jev, rerank, winner', [
    (DECLINE, 'pick', 2),       # one declines where the other chooses: a disagreement
    ('pick', DECLINE, 1),
])
def test_one_declining_where_the_other_chooses_is_a_disagreement(monkeypatch, jev, rerank, winner):
    jev = verdict(1, 0.9, 'jev') if jev == 'pick' else jev
    rerank = verdict(2, 0.9, 'reranker') if rerank == 'pick' else rerank
    chosen, _note, _alts, timings = both(monkeypatch, jev, rerank)
    assert chosen['concept_id'] == winner and timings['agreement'] == 'disagree'


def test_the_reranker_answers_alone_when_jev_is_unavailable(monkeypatch):
    chosen, note, alternatives, timings = both(monkeypatch, FALLBACK, verdict(2, 0.7, 'reranker'))
    assert chosen['concept_id'] == 2 and timings['agreement'] is None, 'nothing to compare'
    assert suggestions.chosen_confidence(chosen, alternatives) == 0.7
    assert not suggestions.is_fallback_note(note) or 'Jev' in note


def test_both_declining_or_neither_answering_is_no_comparison(monkeypatch):
    chosen, note, _a, timings = both(monkeypatch, DECLINE, DECLINE)
    assert chosen is None and timings['agreement'] is None and 'Both rankers declined' in note
    chosen, _note, _a, timings = both(monkeypatch, FALLBACK, FALLBACK)
    assert timings['agreement'] is None
    assert suggestions._is_retrieval_fallback(chosen, _note)


def test_a_ranker_that_raises_degrades_the_run_not_the_request(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError('x')
    monkeypatch.setattr(suggestions, 'rank_candidates_jev', boom)
    monkeypatch.setattr(suggestions, 'rank_candidates_reranker', lambda *a, **k: verdict(2, 0.7, 'reranker'))
    chosen, _note, _alts, timings = suggestions.rank_candidates_dispatch(
        'GLU', CANDIDATES, ranking_model='both')
    assert chosen['concept_id'] == 2 and timings['agreement'] is None


def test_the_reranker_alone_is_a_ranking_model(monkeypatch):
    monkeypatch.setattr(suggestions, 'rank_candidates_reranker', lambda *a, **k: verdict(2, 0.7, 'reranker'))
    chosen, _note, _alts, timings = suggestions.rank_candidates_dispatch(
        'GLU', CANDIDATES, ranking_model='reranker')
    assert chosen['concept_id'] == 2 and 'reranker_ms' in timings
    assert 'reranker' in suggestions.RANKING_MODELS


# --- a relevance score is not a confidence (#3118) -----------------------------------

def test_the_stored_score_names_the_ranker_it_came_from(monkeypatch):
    chosen, _note, alternatives, _t = both(monkeypatch, DECLINE, verdict(2, 0.95, 'reranker'))
    assert suggestions.chosen_ranker(chosen, alternatives) == 'reranker'
    chosen, _note, alternatives, _t = both(
        monkeypatch, verdict(1, 0.9, 'jev'), verdict(1, 0.99, 'reranker'))
    assert suggestions.chosen_ranker(chosen, alternatives) == 'jev', 'the score stored is Jev\'s'
    assert suggestions.chosen_ranker(chosen, [{'concept_id': 1, 'confidence': 0.9}]) is None
    assert suggestions.chosen_ranker(None, alternatives) is None
    assert suggestions.chosen_ranker(chosen, None) is None


def threshold_run(monkeypatch, concept, user, *, model, jev, rerank_score, threshold=90):
    """A real dispatch through *model* at a percent threshold: only the two rankers are stubbed."""
    candidate = as_candidate(concept)
    monkeypatch.setattr(suggestions, 'umls_candidates', lambda *a: ([candidate], 'C1'))
    scored = lambda score, ranker: (candidate, f'{ranker} ranked', [  # noqa: E731
        {'concept_id': candidate['concept_id'], 'concept_name': candidate['concept_name'],
         'confidence': score, 'ranker': ranker}])
    jev_verdict = {
        # As the real ranker does: a declining Jev still scores every candidate it was
        # shown, here above the threshold, so only the order of the two rankers' entries
        # keeps its number from being read as the score of the reranker's pick.
        'declines': (None, 'No suitable concept: nothing fits', scored(0.97, 'jev')[2]),
        'unavailable': (candidate, 'Best-match fallback. Ranking model unavailable. Details: x', None),
        # Jev chose the concept and gave no probability for it.
        'unscored': (candidate, 'jev ranked', []),
    }.get(jev) or scored(jev, 'jev')
    stub_rankers(monkeypatch, jev_verdict, scored(rerank_score, 'reranker'))
    return suggestions.suggest_mappings(
        'condition', strategies=['umls'], min_occurrences=1,
        auto_approve_threshold=threshold, approve_as=user, ranking_model=model)


@pytest.mark.parametrize('model, jev, threshold', [
    ('both', 'declines', 90),       # Jev found nothing suitable; the reranker's pick wins
    ('both', 'unavailable', 90),    # Jev could not be reached; the reranker answers alone
    ('both', 'unscored', 90),       # Jev's pick, but the only score for it is the reranker's
    ('both', 'unscored', suggest_auto_approve.ON_AGREEMENT),  # ... and they agree
    ('reranker', 'declines', 90),   # Jev is not asked
    ('reranker', 'declines', 100),  # not even a score of exactly 1.0
])
def test_a_reranker_score_never_clears_a_percent_threshold(monkeypatch, pick, staff, model, jev, threshold):
    row = queue_row()

    [entry] = threshold_run(monkeypatch, pick, staff, model=model, jev=jev, rerank_score=1.0,
                            threshold=threshold)

    row.refresh_from_db()
    assert row.target_concept_id == pick.pk and row.status == 'proposed', 'written, for a person to decide'
    assert row.suggestion_confidence == 1.0, 'the score is still shown; it is only not approved on'
    assert not entry.get('auto_approved') and not row.suggestion_auto_approved
    assert row.origin_system == suggestions.SUGGESTION_PROVENANCE


def test_jevs_confidence_still_clears_the_threshold_under_both(monkeypatch, pick, staff):
    row = queue_row()

    [entry] = threshold_run(monkeypatch, pick, staff, model='both', jev=0.95, rerank_score=0.4)

    row.refresh_from_db()
    assert entry['auto_approved'] is True and row.status == 'approved'
    assert row.suggestion_confidence == 0.95 and row.auto_approved_confidence == 0.95


def test_only_a_ranker_known_to_give_a_confidence_qualifies(pick):
    row = queue_row(suggestion_confidence=0.95, target_concept=pick)
    for ranker in ('jev', 'anthropic'):
        assert suggest_auto_approve.qualifies(row, 90, concept=pick, scored_by=ranker)
    # Fails closed: the reranker, a ranker added later, and a score nobody can attribute.
    for ranker in ('reranker', 'some-new-ranker', None, ''):
        assert not suggest_auto_approve.qualifies(row, 90, concept=pick, scored_by=ranker), ranker
        assert not suggest_auto_approve.qualifies(
            row, suggest_auto_approve.ON_AGREEMENT, concept=pick, agreement='agree', scored_by=ranker)


def test_a_reranker_only_run_is_told_before_it_starts(pick, staff):
    queue_row()
    response, dispatcher = post(staff, ranking_model='reranker', auto_approve_threshold=95)
    assert response.status_code == 202, response.data
    [(_run, params)] = dispatcher.calls
    assert params['auto_approve_threshold'] is None and params['auto_approve_reason'] == 'reranker_only'
    assert response.data['auto_approve'] == {
        'state': 'disabled', 'threshold': None, 'mode': 'threshold', 'reason': 'reranker_only'}
    staff.refresh_from_db()
    assert staff.suggest_auto_approve_threshold == 95, 'the value is the curator\'s, and is still kept'


def test_the_worker_holds_to_it_whatever_the_params_say(monkeypatch, pick, staff):
    """Params outlive the request; one that pairs a threshold with the reranker approves nothing."""
    row = queue_row()
    candidate = as_candidate(pick)
    monkeypatch.setattr(suggestions, 'umls_candidates', lambda *a: ([candidate], 'C1'))
    monkeypatch.setattr(suggestions, 'rank_candidates_reranker', lambda *a, **k: (candidate, 'ranked', [
        {'concept_id': candidate['concept_id'], 'concept_name': 'x', 'confidence': 0.99, 'ranker': 'reranker'}]))

    run = execute(staff, ranking_model='reranker', auto_approve_threshold=90)

    row.refresh_from_db()
    assert row.status == 'proposed' and row.target_concept_id == pick.pk
    assert run.selection['auto_approve_state'] == 'disabled'
    assert run.selection['auto_approve_reason'] == suggest_auto_approve.REASON_RERANKER_ONLY
    assert run.selection['auto_approved'] == 0


# --- Auto-approve on agreement -------------------------------------------------------

def rank_with(monkeypatch, concept, confidence, agreement):
    candidate = as_candidate(concept)
    monkeypatch.setattr(suggestions, 'umls_candidates', lambda *a: ([candidate], 'C1'))
    monkeypatch.setattr(suggestions, 'rank_candidates_dispatch', lambda *a, **kw: (
        candidate, 'ranked', [{'concept_id': concept.concept_id, 'confidence': confidence, 'ranker': 'jev'}],
        {'agreement': agreement}))


def run_agreement(user):
    return suggestions.suggest_mappings(
        'condition', strategies=['umls'], min_occurrences=1,
        auto_approve_threshold=suggest_auto_approve.ON_AGREEMENT, approve_as=user,
        ranking_model='both')


def test_agreement_approves_and_says_why(monkeypatch, pick, staff):
    row = queue_row()
    rank_with(monkeypatch, pick, 0.8, 'agree')

    [entry] = run_agreement(staff)

    row.refresh_from_db()
    assert entry['auto_approved'] is True and row.status == 'approved'
    assert row.reviewer_id == staff.pk
    assert row.origin_system == 'suggest v0.4 auto-approved agreement'
    assert 'Jev and the reranker agreed, Jev 80% confidence.' in row.notes
    assert row.suggestion_auto_approved and row.auto_approved_confidence == 0.8
    assert row.rankers_disagree is False


def test_a_disagreement_is_flagged_and_never_approved(monkeypatch, pick, staff):
    row = queue_row()
    rank_with(monkeypatch, pick, 0.99, 'disagree')

    [entry] = run_agreement(staff)

    row.refresh_from_db()
    assert not entry.get('auto_approved') and row.status == 'proposed'
    assert row.target_concept_id == pick.pk, 'still written as a proposal'
    assert row.rankers_disagree is True


@pytest.mark.parametrize('agreement, confidence', [
    (None, 0.9),        # a ranker did not answer: nothing to agree on
    ('agree', 0.49),    # an agreement Jev is not moderately sure of waits for a person
    ('agree', None),    # no score a ranker stood behind
])
def test_without_a_real_agreement_the_row_stays_proposed(monkeypatch, pick, staff, agreement, confidence):
    row = queue_row()
    rank_with(monkeypatch, pick, confidence, agreement)
    run_agreement(staff)
    row.refresh_from_db()
    assert row.status == 'proposed' and row.rankers_disagree is False


def test_agreement_mode_reads_no_threshold(monkeypatch, pick, staff):
    mapping = type('M', (), {'suggestion_fallback': False, 'suggestion_confidence': 0.6})()
    on = suggest_auto_approve.ON_AGREEMENT
    assert suggest_auto_approve.qualifies(mapping, on, concept=pick, agreement='agree', scored_by='jev') is True
    assert suggest_auto_approve.qualifies(mapping, 90, concept=pick, agreement='agree', scored_by='jev') is False
    assert suggest_auto_approve.qualifies(mapping, on, concept=pick, agreement='disagree', scored_by='jev') is False
    mapping.suggestion_fallback = True
    assert suggest_auto_approve.qualifies(mapping, on, concept=pick, agreement='agree', scored_by='jev') is False


def test_a_later_run_replaces_the_flag(monkeypatch, pick, staff):
    row = queue_row()
    rank_with(monkeypatch, pick, 0.9, 'disagree')
    suggestions.suggest_mappings('condition', strategies=['umls'], min_occurrences=1, ranking_model='both')
    row.refresh_from_db()
    assert row.rankers_disagree is True
    rank_with(monkeypatch, pick, 0.9, 'agree')
    suggestions.suggest_mappings('condition', strategies=['umls'], min_occurrences=1,
                                 ranking_model='both', resuggest=True)
    row.refresh_from_db()
    assert row.rankers_disagree is False


# --- the request and the run --------------------------------------------------------

def post(user, **body):
    with use_dispatcher(FakeDispatcher()) as dispatcher:
        response = client_for(user).post(
            SUGGEST, {'source_vocabulary_id': 'ICD10', **body}, format='json')
    return response, dispatcher


def test_the_request_needs_the_both_ranker_and_a_boolean(staff):
    for body in ({'auto_approve_on_agreement': True},
                 {'auto_approve_on_agreement': True, 'ranking_model': 'jev'},
                 {'auto_approve_on_agreement': 'yes', 'ranking_model': 'both'}):
        response, dispatcher = post(staff, **body)
        assert response.status_code == 400 and 'auto_approve_on_agreement' in response.data, body
        assert dispatcher.calls == []


def test_an_agreement_run_is_recorded_and_does_not_touch_the_saved_threshold(staff):
    response, dispatcher = post(staff, ranking_model='both', auto_approve_on_agreement=True,
                                auto_approve_threshold=93)
    assert response.status_code == 202, response.data
    [(run_id, params)] = dispatcher.calls
    assert params['auto_approve_threshold'] == 'agreement' and params['auto_approve_state'] == 'on'
    assert response.data['auto_approve']['mode'] == 'agreement'
    staff.refresh_from_db()
    assert staff.suggest_auto_approve_threshold is None, 'agreement is for this run only'


def test_an_agreement_run_approves_by_agreement_through_the_worker(monkeypatch, pick, staff):
    row = queue_row()
    rank_with(monkeypatch, pick, 0.8, 'agree')
    run_row = execute(staff, ranking_model='both', auto_approve_threshold='agreement',
                      auto_approve_state='on')
    row.refresh_from_db()
    assert row.status == 'approved'
    selection = run_row.selection
    assert selection['auto_approve_mode'] == 'agreement' and selection['auto_approve_threshold'] is None
    assert selection['auto_approved'] == 1


def test_a_stored_agreement_run_without_both_approves_nothing(monkeypatch, pick, staff):
    row = queue_row()
    rank_with(monkeypatch, pick, 0.8, 'agree')
    run_row = execute(staff, ranking_model='jev', auto_approve_threshold='agreement',
                      auto_approve_state='on')
    row.refresh_from_db()
    assert row.status == 'proposed'
    assert run_row.selection['auto_approve_reason'] == suggest_auto_approve.REASON_NEEDS_BOTH


def test_off_wins_over_agreement(staff):
    staff.suggest_auto_approve_off = True
    staff.save(update_fields=['suggest_auto_approve_off'])
    response, dispatcher = post(staff, ranking_model='both', auto_approve_on_agreement=True)
    assert response.data['auto_approve']['state'] == 'off'


# --- the flag in the list -------------------------------------------------------------

@pytest.fixture()
def browse(staff):
    def get(**params):
        request = APIRequestFactory().get('/api/v1/code-mappings/', {'browse': '1', **params})
        force_authenticate(request, user=staff)
        return code_mapping_list(request)
    return get


def test_the_list_flags_and_filters_open_disagreements(pick, browse):
    queue_row(source_code='DIS', rankers_disagree=True)
    queue_row(source_code='OK')
    queue_row(source_code='DECIDED', rankers_disagree=True, status='approved', target_concept=pick)

    everything = browse(source='ICD10', order_0='source_code').data['results']
    flags = {r['source_code']: r['rankers_disagree'] for r in everything}
    assert flags == {'DIS': True, 'OK': False, 'DECIDED': False}, 'a decided row is no longer flagged'

    only = browse(source='ICD10', disagreements='1').data['results']
    assert [r['source_code'] for r in only] == ['DIS']
    assert browse(source='ICD10', disagreements='maybe').status_code == 400
