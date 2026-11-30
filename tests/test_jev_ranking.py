"""Tests for Jev ranking integration and ranking model dispatch."""
import pytest
from unittest.mock import patch, MagicMock

from omop_core.mapping.suggestions import (
    DEFAULT_RANKING_MODEL,
    RANKING_MODELS,
    rank_candidates_dispatch,
    rank_candidates_jev,
)


def _candidates():
    return [
        {
            'concept_id': 100,
            'concept_name': 'Hemoglobin A1c',
            'concept_code': '4548-4',
            'vocabulary_id': 'LOINC',
            'lexical_score': 0.85,
            'retrieval': 'lexical',
        },
        {
            'concept_id': 200,
            'concept_name': 'Glucose',
            'concept_code': '2345-7',
            'vocabulary_id': 'LOINC',
            'lexical_score': 0.70,
            'retrieval': 'lexical',
        },
    ]


class TestRankingModelConstants:
    def test_default_is_jev(self):
        assert DEFAULT_RANKING_MODEL == 'jev'

    def test_both_models_in_set(self):
        assert RANKING_MODELS == {'anthropic', 'jev', 'reranker', 'both'}


class TestRankCandidatesDispatch:
    def test_routes_to_anthropic_when_asked(self):
        with patch('omop_core.mapping.suggestions.rank_candidates') as mock_rank:
            mock_rank.return_value = (_candidates()[0], 'high confidence: test', [{'concept_id': 100, 'concept_name': 'HbA1c', 'confidence': 0.85, 'ranker': 'anthropic'}])
            chosen, note, alts, timings = rank_candidates_dispatch(
                'HbA1c', _candidates(), 'Hemoglobin A1c', ranking_model='anthropic',
            )
            mock_rank.assert_called_once()
            assert chosen['concept_id'] == 100
            assert alts is not None
            assert 'anthropic_ms' in timings

    def test_routes_to_jev_when_requested(self):
        with patch('omop_core.mapping.suggestions.rank_candidates_jev') as mock_jev:
            mock_jev.return_value = (_candidates()[0], 'high confidence (Jev 85%)', [])
            chosen, note, alts, timings = rank_candidates_dispatch(
                'HbA1c', _candidates(), 'Hemoglobin A1c',
                ranking_model='jev',
            )
            mock_jev.assert_called_once()
            assert chosen['concept_id'] == 100
            assert 'jev_ms' in timings

    def test_explicit_anthropic_routes_correctly(self):
        with patch('omop_core.mapping.suggestions.rank_candidates') as mock_rank:
            mock_rank.return_value = (_candidates()[0], 'test note', None)
            chosen, note, alts, timings = rank_candidates_dispatch(
                'HbA1c', _candidates(), ranking_model='anthropic',
            )
            mock_rank.assert_called_once()
            assert 'anthropic_ms' in timings

    def test_both_runs_both_rankers_concurrently(self):
        r_alts = [{'concept_id': 100, 'concept_name': 'HbA1c', 'confidence': 0.55, 'ranker': 'reranker'}]
        j_alts = [{'concept_id': 200, 'concept_name': 'Glycated', 'confidence': 0.90, 'ranker': 'jev'}]
        with patch('omop_core.mapping.suggestions.rank_candidates_reranker') as mock_r, \
             patch('omop_core.mapping.suggestions.rank_candidates_jev') as mock_j:
            mock_r.return_value = (_candidates()[0], 'medium confidence (Reranker 55%)', r_alts)
            mock_j.return_value = (_candidates()[1], 'high confidence (Jev 90%)', j_alts)
            chosen, note, alts, timings = rank_candidates_dispatch(
                'HbA1c', _candidates(), 'Hemoglobin A1c',
                ranking_model='both',
            )
            mock_r.assert_called_once()
            mock_j.assert_called_once()
            # Jev's pick stands: its probability is the calibrated one.
            assert chosen['concept_id'] == 200
            assert 'reranker disagrees' in note
            # Both rankers' alternatives are merged
            assert len(alts) == 2
            assert set(timings) == {'jev_ms', 'reranker_ms', 'agreement'}
            assert timings['agreement'] == 'disagree'


class TestDualRankerRerankerStatus:
    """A failed or declining reranker must say so, not read as 'reranker 0%'."""

    def _both(self, reranker_result, jev_choice=1):
        j_alts = [{'concept_id': 200, 'concept_name': 'Glycated', 'confidence': 0.90, 'ranker': 'jev'}]
        with patch('omop_core.mapping.suggestions.rank_candidates_reranker', return_value=reranker_result), \
             patch('omop_core.mapping.suggestions.rank_candidates_jev',
                   return_value=(_candidates()[jev_choice], 'high confidence (Jev 90%)', j_alts)):
            return rank_candidates_dispatch('HbA1c', _candidates(), 'Hemoglobin A1c', ranking_model='both')

    def test_unavailable_reranker_reports_its_reason(self):
        _, note, _, timings = self._both((None, 'Ranking model unavailable; expanded search remains unresolved. '
                                                'Details: The reranker model could not be loaded.', None))
        assert note.startswith('high confidence (Jev 90%) (reranker unavailable: The reranker model could not be loaded)')
        assert timings['agreement'] is None, 'nothing to compare'

    def test_fallback_pick_without_a_score_is_unavailable_not_zero(self):
        fallback = (_candidates()[0], 'Best-match fallback. Ranking model unavailable, so this is '
                                      'the first candidate. Details: sentence-transformers is not installed.', None)
        _, note, _, timings = self._both(fallback)
        assert '(reranker unavailable: sentence-transformers is not installed)' in note
        assert 'reranker 0%' not in note
        assert timings['agreement'] is None

    def test_declining_reranker_says_declined(self):
        _, note, _, timings = self._both((None, 'No suitable concept: different analyte', None))
        assert note.startswith('high confidence (Jev 90%) (reranker declined)')
        assert timings['agreement'] == 'disagree'

    def test_scored_reranker_keeps_its_percentage(self):
        r_alts = [{'concept_id': 100, 'concept_name': 'HbA1c', 'confidence': 0.55, 'ranker': 'reranker'}]
        _, note, _, _ = self._both((_candidates()[0], 'medium confidence (Reranker 55%)', r_alts))
        assert 'reranker disagrees' in note and '55%' in note


def _mock_jev_response(choice, probabilities, *, raise_exc=None):
    """Return a patcher for requests.post that returns a Jev API response."""
    json_response = {
        'model': 'jev-1.13.0',
        'answers': {
            'best_match': {
                'type': 'choice',
                'choice': choice,
                'confidence': max(probabilities.values()) if probabilities else 0,
                'probabilities': probabilities,
            },
        },
        'usage': {'input_tokens': 100, 'output_tokens': 20},
    }
    mock_resp = MagicMock()
    mock_resp.json.return_value = json_response
    mock_resp.raise_for_status = MagicMock()
    mock_post = MagicMock(return_value=mock_resp)
    if raise_exc:
        mock_post.side_effect = raise_exc
    return patch('requests.post', mock_post), mock_post


class TestRankCandidatesJev:
    def test_missing_key_degrades_to_fallback(self, settings):
        settings.JEV_API_KEY = ''
        chosen, note, alts = rank_candidates_jev(
            'HbA1c', _candidates(), 'Hemoglobin A1c',
        )
        # Falls back to first candidate.
        assert chosen is not None
        assert chosen['concept_id'] == 100
        assert 'JEV_API_KEY is not configured' in note
        assert alts is None

    def test_missing_key_with_require_model_returns_none(self, settings):
        settings.JEV_API_KEY = ''
        chosen, note, alts = rank_candidates_jev(
            'HbA1c', _candidates(), 'Hemoglobin A1c',
            require_model_selection=True,
        )
        assert chosen is None
        assert 'JEV_API_KEY is not configured' in note

    def test_empty_candidates(self):
        chosen, note, alts = rank_candidates_jev('HbA1c', [], 'Hemoglobin A1c')
        assert chosen is None
        assert 'No candidate concept' in note
        assert alts is None

    def test_successful_jev_response(self, settings):
        settings.JEV_API_KEY = 'test-key'
        patcher, mock_post = _mock_jev_response('100', {'100': 0.85, '200': 0.15})
        with patcher:
            chosen, note, alts = rank_candidates_jev(
                'HbA1c', _candidates(), 'Hemoglobin A1c',
            )
        assert chosen is not None
        assert chosen['concept_id'] == 100
        assert 'Jev 85%' in note
        assert len(alts) == 2
        assert alts[0]['confidence'] == 0.85
        assert alts[0]['concept_id'] == 100
        mock_post.assert_called_once()
        # Verify the payload uses the correct API format.
        payload = mock_post.call_args.kwargs['json']
        assert 'model' in payload
        assert 'questions' in payload
        assert 'best_match' in payload['questions']
        assert 'criteria' in payload['questions']['best_match']

    def test_jev_declines_all_candidates(self, settings):
        settings.JEV_API_KEY = 'test-key'
        patcher, _ = _mock_jev_response('none', {'100': 0.3, '200': 0.2})
        with patcher:
            chosen, note, alts = rank_candidates_jev(
                'HbA1c', _candidates(), 'Hemoglobin A1c',
            )
        assert chosen is None
        assert 'No suitable concept (Jev ranking)' in note
        assert alts is not None
        assert len(alts) == 2

    def test_alternatives_sorted_by_confidence(self, settings):
        settings.JEV_API_KEY = 'test-key'
        patcher, _ = _mock_jev_response('200', {'100': 0.3, '200': 0.7})
        with patcher:
            chosen, note, alts = rank_candidates_jev(
                'HbA1c', _candidates(), 'Hemoglobin A1c',
            )
        assert chosen['concept_id'] == 200
        # Alternatives sorted descending by confidence.
        assert alts[0]['confidence'] > alts[1]['confidence']

    def test_api_failure_degrades(self, settings):
        settings.JEV_API_KEY = 'test-key'
        patcher, _ = _mock_jev_response('100', {}, raise_exc=Exception('Connection refused'))
        with patcher:
            chosen, note, alts = rank_candidates_jev(
                'HbA1c', _candidates(), 'Hemoglobin A1c',
            )
        # Falls back to first candidate.
        assert chosen is not None
        assert chosen['concept_id'] == 100
        assert 'Jev ranking request failed' in note


class TestDualRankerFallbackIsNotAVerdict:
    """A ranker that could not run hands back retrieval's first hit (#2355).

    Beside a ranker that did run, that stand-in must not win or hide a decline.
    """

    FALLBACK_NOTE = (
        'Best-match fallback (score 0.7303). Ranking model unavailable, so this is the '
        'first candidate in retrieval fallback order. Retrieval scores do not establish '
        'clinical compatibility — review carefully. Details: The reranker model could '
        'not be loaded.'
    )
    JEV_FALLBACK_NOTE = FALLBACK_NOTE.replace('The reranker model could not be loaded', 'JEV_API_KEY is not configured')

    def _both(self, reranker_result, jev_result):
        with patch('omop_core.mapping.suggestions.rank_candidates_reranker', return_value=reranker_result), \
             patch('omop_core.mapping.suggestions.rank_candidates_jev', return_value=jev_result):
            return rank_candidates_dispatch('M Spike 1', _candidates(), 'm spike 1', ranking_model='both')

    def test_a_jev_decline_beats_the_reranker_fallback(self):
        j_alts = [{'concept_id': 100, 'concept_name': 'Hemoglobin A1c', 'confidence': 0.09, 'ranker': 'jev'}]
        chosen, note, alts, _ = self._both(
            (_candidates()[0], self.FALLBACK_NOTE, None),
            (None, 'No suitable concept (Jev ranking). Alternatives considered: Hemoglobin A1c (9%)', j_alts),
        )
        assert chosen is None
        assert note.startswith('No suitable concept (Jev ranking).')
        assert 'reranker unavailable: The reranker model could not be loaded' in note
        assert alts == j_alts

    def test_a_jev_pick_beats_the_reranker_fallback(self):
        j_alts = [{'concept_id': 200, 'concept_name': 'Glucose', 'confidence': 0.9, 'ranker': 'jev'}]
        chosen, note, _, _ = self._both(
            (_candidates()[0], self.FALLBACK_NOTE, None),
            (_candidates()[1], 'high confidence (Jev 90%)', j_alts),
        )
        assert chosen['concept_id'] == 200
        assert note.startswith('high confidence (Jev 90%) (reranker unavailable')

    def test_a_reranker_pick_beats_the_jev_fallback(self):
        r_alts = [{'concept_id': 200, 'concept_name': 'Glucose', 'confidence': 0.8, 'ranker': 'reranker'}]
        chosen, note, _, timings = self._both(
            (_candidates()[1], 'high confidence (Reranker 80%)', r_alts),
            (_candidates()[0], self.JEV_FALLBACK_NOTE, None),
        )
        assert chosen['concept_id'] == 200
        assert note.startswith('high confidence (Reranker 80%)')
        assert timings['agreement'] is None

    def test_the_fallback_still_stands_when_neither_ranker_ran(self):
        chosen, note, _, timings = self._both(
            (_candidates()[0], self.FALLBACK_NOTE, None),
            (_candidates()[0], self.FALLBACK_NOTE, None),
        )
        assert chosen['concept_id'] == 100
        assert 'Ranking model unavailable' in note
        assert timings['agreement'] is None

    def test_a_reranker_decline_beats_the_jev_fallback(self):
        r_alts = [{'concept_id': 100, 'concept_name': 'Hemoglobin A1c', 'confidence': 0.05, 'ranker': 'reranker'}]
        chosen, note, _, _ = self._both(
            (None, 'No suitable concept. Nothing fits.', r_alts),
            (_candidates()[0], self.JEV_FALLBACK_NOTE, None),
        )
        assert chosen is None
        assert note == 'No suitable concept. Nothing fits. (Jev unavailable: JEV_API_KEY is not configured)'

    def test_the_fallback_stands_when_the_other_ranker_crashed(self):
        """A crash is neither a pick nor a decline, so it cannot outrank the stand-in."""
        with patch('omop_core.mapping.suggestions.rank_candidates_reranker',
                   return_value=(_candidates()[0], self.FALLBACK_NOTE, None)), \
             patch('omop_core.mapping.suggestions.rank_candidates_jev', side_effect=RuntimeError('boom')):
            chosen, note, _, _ = rank_candidates_dispatch(
                'M Spike 1', _candidates(), 'm spike 1', ranking_model='both')
        assert chosen['concept_id'] == 100
        assert 'Ranking model unavailable' in note
