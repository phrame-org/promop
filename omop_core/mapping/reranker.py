"""The cross-encoder ranker: the second opinion beside Jev (#2950).

Anthropic's ranker could only say high, medium or low (0.85, 0.55, 0.25), so it could
never reach an auto-approve threshold, and when its call failed the row got a fallback
with no score. This ranker replaces it in "Both". It is a different kind of model from
Jev: a cross-encoder reads the source text and each candidate together and scores the
pair, with no prompt and no network call (``BAAI/bge-reranker-v2-m3``, run on the
worker like the vector retrieval's ``bge-small-en-v1.5``).

Its contract is that of :func:`omop_core.mapping.suggestions.rank_candidates_jev`:
``(chosen, note, alternatives)``, with a score in ``alternatives`` for every candidate.
It reads the source context Jev is sent, as words rather than JSON (#3123; see "what
the model reads" below), so the two rankers judge the same evidence.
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


# --- what the model reads -----------------------------------------------------------
#
# A cross-encoder scores the words two texts share. So the source's text holds
# everything the pipeline knows the source by, and a candidate is shown a fact beyond
# its name only where the source states the same kind of fact in the same words: its
# code system, when the source is expected in one. A label on one side alone is not
# evidence; it is a word that may happen to match (#3123: "clinical observation" on a
# source against LOINC's class of that name).
#
# The LOINC axes are not written out. The axis rules have already removed every
# candidate that conflicts with an axis the source settled, so the candidates left
# agree with the source on those axes, and writing them on both sides adds the same
# words to every LOINC pair. Measured on 3,127 codes, it raised the scores and lowered
# agreement with Jev (hematology 81% to 70%).

#: Other names of the source shown after its description.
MAX_NAMES = 4
#: One name, the description, and one whole side of a pair, in characters: a pair far
#: inside what the model reads in one pass, whatever a sending system attached. The
#: description is cut short of the whole so that what follows it is never cut off.
MAX_NAME_CHARS = 160
MAX_DESCRIPTION_CHARS = 400
MAX_TEXT_CHARS = 700
#: Elements of the source resource whose display says what was measured or where,
#: with the word the text gives them.
_METADATA_FACTS = (('method', 'Method'), ('bodySite', 'Body site'))


def _clean(value, limit=MAX_NAME_CHARS):
    """*value* as one line of text, or '' for anything that is not text or a number."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ''
    return ' '.join(str(value).split())[:limit]


def _concept_text(value):
    """The display of a FHIR CodeableConcept or string: its text, else its first coding's."""
    if isinstance(value, str):
        return _clean(value)
    if not isinstance(value, dict):
        return ''
    if isinstance(value.get('text'), str) and value['text'].strip():
        return _clean(value['text'])
    for coding in value.get('coding') if isinstance(value.get('coding'), list) else []:
        if isinstance(coding, dict) and _clean(coding.get('display')):
            return _clean(coding['display'])
    return ''


def _resource(metadata):
    """The resource in stored source metadata: under ``fhir``, or the metadata itself."""
    if not isinstance(metadata, dict):
        return {}
    return metadata['fhir'] if isinstance(metadata.get('fhir'), dict) else metadata


def _metadata_names(metadata, source_code):
    """What the sending system called the code: ``code.text`` and its codings' displays.

    The coding that is the source code itself comes first. A resource that lists more
    codings than :data:`MAX_NAMES` is naming a panel (Epic files a set of vital signs
    under one resource, each with its LOINC), and the displays of the others would be
    the names of other tests, so only its own is taken.
    """
    resource = _resource(metadata)
    code = resource.get('code')
    names = []
    if isinstance(code, dict):
        names.append(_clean(code.get('text')))
        codings = [c for c in code.get('coding') if isinstance(c, dict)] \
            if isinstance(code.get('coding'), list) else []
        own = [c for c in codings if source_code and _clean(c.get('code')) == _clean(source_code)]
        others = [c for c in codings if c not in own] if len(codings) <= MAX_NAMES else []
        names += [_clean(c.get('display')) for c in own + others]
    elif isinstance(code, str):
        names.append(_clean(code))
    for key in ('display', 'text'):
        if isinstance(metadata, dict) and isinstance(metadata.get(key), str):
            names.append(_clean(metadata[key]))
    return [n for n in names if n]


def _other_names(ctx, known):
    """Names of the source beyond *known*, most direct first, each once."""
    snomed = ctx.get('snomed') if isinstance(ctx.get('snomed'), dict) else {}
    loaded = ctx.get('loaded_source_concept') if isinstance(ctx.get('loaded_source_concept'), dict) else {}
    names = [
        *_metadata_names(ctx.get('source_metadata'), ctx.get('code')),
        _clean(loaded.get('name')),
        _clean(ctx.get('umls_preferred_name')),
        *(_clean(r.get('concept_name')) for r in snomed.get('references') or [] if isinstance(r, dict)),
    ]
    seen, out = {k.casefold() for k in known}, []
    for name in names:
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            out.append(name)
    return out[:MAX_NAMES]


def _expected_vocabulary(ctx):
    expected = ctx.get('expected_vocabulary')
    return _clean(expected.get('vocabulary_id')) if isinstance(expected, dict) else ''


def _join(parts):
    return '. '.join(p.rstrip('.') for p in parts if p)[:MAX_TEXT_CHARS]


def _source_text(source_value, source_description, source_context):
    """Everything the source context says the source is, as one line of words.

    The description first, as before; then the other names the context holds for it
    (what the sending system attached, the loaded source concept, UMLS, the SNOMED
    concept it means at least), the method and body site the resource names, and the
    code system a fitting answer is expected in. These come from the context Jev is
    sent (:func:`suggestions.rank_candidates_jev`). The rest of the metadata reaches
    the ranking through what the pipeline derives from it: a unit, a value type or a
    specimen settles a LOINC axis, which decides the candidates both rankers are
    shown; a laboratory category or an attached LOINC sets the expected code system.
    """
    ctx = source_context if isinstance(source_context, dict) else {}
    text = _clean(source_description, MAX_DESCRIPTION_CHARS) \
        or _clean(ctx.get('original_description'), MAX_DESCRIPTION_CHARS) or _clean(source_value)
    parts = [text]
    names = _other_names(ctx, known=[text])
    if names:
        parts.append('Also called: ' + '; '.join(names))
    resource = _resource(ctx.get('source_metadata'))
    for key, word in _METADATA_FACTS:
        fact = _concept_text(resource.get(key))
        if fact:
            parts.append(f'{word}: {fact}')
    expected = _expected_vocabulary(ctx)
    if expected:
        parts.append(f'Code system: {expected}')
    return _join(parts)


def _synonym_text(synonym):
    """The words of one matched synonym.

    ``suggestion_context.enrich_candidates`` stores each as ``{'text',
    'language_concept_id'}``; a plain string is accepted too. Printing the dict would
    have the model score its keys and the language concept id (#3116).
    """
    if isinstance(synonym, dict):
        synonym = synonym.get('text')
    return str(synonym or '').strip()


def _candidate_text(candidate, source_context=None):
    """A candidate's name and matched synonyms, and its code system where one is expected.

    With no source context, or one that expects no code system, this is the name and
    synonyms alone.
    """
    ctx = source_context if isinstance(source_context, dict) else {}
    names = [str(candidate.get('concept_name') or '').strip()]
    synonyms = [_synonym_text(s) for s in candidate.get('matched_synonyms') or []]
    names += [s for s in synonyms if s][:MAX_SYNONYMS]
    parts = ['; '.join(n for n in names if n)]
    if _expected_vocabulary(ctx) and _clean(candidate.get('vocabulary_id')):
        parts.append(f"Code system: {_clean(candidate.get('vocabulary_id'))}")
    return _join(parts)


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
    pairs = [(query, _candidate_text(c, source_context)) for c in candidates]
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
