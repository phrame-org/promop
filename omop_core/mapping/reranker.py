"""The cross-encoder ranker: the second opinion beside Jev (#2950).

Anthropic's ranker could only say high, medium or low (0.85, 0.55, 0.25), so it could
never reach an auto-approve threshold, and when its call failed the row got a fallback
with no score. This ranker replaces it in "Both". It is a different kind of model from
Jev: a cross-encoder reads the source text and each candidate together and scores the
pair, with no prompt and no network call (``BAAI/bge-reranker-v2-m3``, run on the
worker like the vector retrieval's ``bge-small-en-v1.5``).

Its contract is that of :func:`omop_core.mapping.suggestions.rank_candidates_jev`:
``(chosen, note, alternatives)``, with a score in ``alternatives`` for every candidate.
Its scores are relevance scores, not calibrated probabilities, so a run uses its
choice as a *vote* (see "Auto-approve on agreement") and Jev's probability stays the
confidence a mapping stores.
"""
from __future__ import annotations

import logging
import math
import threading

logger = logging.getLogger(__name__)

RERANKER_MODEL_NAME = 'BAAI/bge-reranker-v2-m3'
RANKER_ID = 'reranker'
#: Below this the best candidate is not one the reranker will put its name to.
MIN_SCORE = 0.30
#: How many synonyms of a candidate are shown to the model with its name.
MAX_SYNONYMS = 3
#: The most candidate pairs scored in one call (the shortlist is far smaller).
BATCH_SIZE = 32

_model = None
_lock = threading.Lock()


def _get_model():
    """The cached CrossEncoder (thread-safe), read from wherever ``HF_HOME`` points.

    As for the embedding model, an absent cache under ``HF_HUB_OFFLINE=1`` raises here
    rather than downloading on a request.
    """
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                from sentence_transformers import CrossEncoder
                _model = CrossEncoder(RERANKER_MODEL_NAME)
    return _model


def _source_text(source_value, source_description, source_context):
    ctx = source_context if isinstance(source_context, dict) else {}
    text = (source_description or ctx.get('original_description') or '').strip()
    return text or str(source_value or '').strip()


def _synonym_text(synonym):
    """The words of one matched synonym.

    ``suggestion_context.enrich_candidates`` stores each as ``{'text',
    'language_concept_id'}``; a plain string is accepted too. Printing the dict would
    have the model score its keys and the language concept id (#3116).
    """
    if isinstance(synonym, dict):
        synonym = synonym.get('text')
    return str(synonym or '').strip()


def _candidate_text(candidate):
    parts = [str(candidate.get('concept_name') or '').strip()]
    synonyms = [_synonym_text(s) for s in candidate.get('matched_synonyms') or []]
    parts += [s for s in synonyms if s][:MAX_SYNONYMS]
    return '; '.join(p for p in parts if p)


def _sigmoid(x):
    return 1.0 / (1.0 + math.exp(-x)) if x > -700 else 0.0


def _unit_scores(raw):
    """*raw* model outputs as scores from 0 to 1.

    Depending on the library version the cross-encoder returns the logit or the sigmoid
    of it. Anything outside 0-1 is a logit, and the sigmoid is applied to all of them.
    """
    values = [float(v) for v in raw]
    if any(v < 0.0 or v > 1.0 for v in values):
        values = [_sigmoid(v) for v in values]
    return values


def rank_candidates_reranker(source_value, candidates, source_description='', *,
                             source_context=None, require_model_selection=False):
    """Pick from *candidates* with the cross-encoder.

    Returns ``(chosen, note, alternatives)`` as the other rankers do. ``alternatives``
    holds ``{concept_id, concept_name, confidence, ranker}`` for every candidate, best
    first. A best score under :data:`MIN_SCORE` is a decline (the note begins "No
    suitable concept"). When the model cannot run the first retrieval hit is returned
    with the "Ranking model unavailable" note, as for the other rankers, unless
    *require_model_selection* says a stand-in is not wanted.
    """
    if not candidates:
        return None, 'No candidate concept scored above the similarity threshold.', None

    fallback = None if require_model_selection else candidates[0]
    fallback_note = (
        'Ranking model unavailable; expanded search remains unresolved.' if require_model_selection else
        'Best-match fallback. Ranking model unavailable, so this is the first candidate in '
        'retrieval fallback order. Retrieval scores do not establish clinical compatibility '
        '— review carefully.'
    )

    def unavailable(reason, detail, error=None):
        # The kind of failure only: a library message can carry the source text.
        logger.warning('Reranker ranking unavailable reason=%s candidate_count=%s error_class=%s',
                       reason, len(candidates), type(error).__name__ if error else None)
        return fallback, f'{fallback_note} Details: {detail}', None

    try:
        model = _get_model()
    except ImportError as exc:
        return unavailable('sdk_unavailable', 'sentence-transformers is not installed.', exc)
    except Exception as exc:  # noqa: BLE001 - degrade, never fail
        return unavailable('model_unavailable', 'The reranker model could not be loaded.', exc)

    query = _source_text(source_value, source_description, source_context)
    pairs = [(query, _candidate_text(c)) for c in candidates]
    try:
        scores = _unit_scores(model.predict(pairs, batch_size=BATCH_SIZE))
        if len(scores) != len(candidates) or not all(math.isfinite(s) for s in scores):
            raise ValueError('unexpected scores')
    except Exception as exc:  # noqa: BLE001 - degrade, never fail
        return unavailable('scoring_failed', 'The reranker could not score the candidates.', exc)

    scored = sorted(
        ({'concept_id': c['concept_id'], 'concept_name': c.get('concept_name', ''),
          'confidence': round(s, 4), 'ranker': RANKER_ID} for c, s in zip(candidates, scores)),
        key=lambda a: a['confidence'], reverse=True,
    )
    best = scored[0]
    if best['confidence'] < MIN_SCORE:
        return (None, 'No suitable concept: the best candidate scored '
                      f"{best['confidence']:.0%} with the reranker.", scored)
    chosen = next(c for c in candidates if c['concept_id'] == best['concept_id'])
    label = 'high' if best['confidence'] >= 0.7 else 'medium' if best['confidence'] >= 0.4 else 'low'
    shown = '; '.join(f"{a['concept_name']} ({a['confidence']:.0%})" for a in scored[:5])
    return chosen, f"{label} confidence (Reranker {best['confidence']:.0%}): {shown}", scored
