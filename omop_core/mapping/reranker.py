"""The cross-encoder ranker: the second opinion beside Jev (#2950).

Anthropic's ranker could only say high, medium or low (0.85, 0.55, 0.25), so it could
never reach an auto-approve threshold, and when its call failed the row got a fallback
with no score. This ranker replaces it in "Both". It is a different kind of model from
Jev: a cross-encoder reads the source text and each candidate together and scores the
pair, with no prompt and no network call (``BAAI/bge-reranker-v2-m3``, run on the
worker like the vector retrieval's ``bge-small-en-v1.5``).

Its contract is that of :func:`omop_core.mapping.suggestions.rank_candidates_jev`:
``(chosen, note, alternatives)``, with a score in ``alternatives`` for every candidate.
It works from the source context Jev is sent (#3123; see "what the model reads"
below): the names in it are its text, and the expected code system is applied to its
scores as a rule.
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
# A cross-encoder scores the words two texts share, so it is shown names and nothing
# else. The source's text is everything the context knows the source *by*: its
# description, what the sending system called it, the loaded source concept, UMLS, the
# SNOMED concept it means at least, and the method and body site the resource names.
# A candidate's text is its name and matched synonyms.
#
# What the context says *about* the source is not written into either text (#3123):
#
# - The expected code system is applied to the scores afterwards, as the rule it is
#   (see ``rank_candidates_reranker``). Written as "Code system: LOINC" on both sides
#   it lifted every LOINC candidate, whatever its name: an unrelated pair went from
#   0.001 to 0.9, the decline under MIN_SCORE stopped firing, and a candidate with the
#   exact name in another code system fell from 1.0 to 0.02.
# - The candidate's class, its domain and the record's table are labels with no
#   counterpart on the other side: "clinical observation" on a source drew it to
#   LOINC's class of that name.
# - The LOINC axes: the axis rules have already removed every candidate that conflicts
#   with a settled axis, so the words would be the same on every LOINC pair, and on
#   3,127 measured codes they lowered agreement with Jev.

#: Other names of the source shown after its description.
MAX_NAMES = 4
#: One name, the description, and one whole side of a pair, in characters: a pair far
#: inside what the model reads in one pass, whatever a sending system attached.
MAX_NAME_CHARS = 160
MAX_DESCRIPTION_CHARS = 400
MAX_TEXT_CHARS = 700
#: Elements of the source resource whose display says how or where it was measured,
#: with the word the text gives them.
_METADATA_FACTS = (('method', 'Method'), ('bodySite', 'Body site'))
#: Codes a sending system attaches to every record of a kind, whose display names the
#: kind and not the test: Epic files each vital sign under LOINC 8716-3 "Vital signs"
#: beside its own code (#1778).
GENERIC_CODES = frozenset({'8716-3'})


def _clean(value, limit=MAX_NAME_CHARS):
    """*value* as one line of text, or '' for anything that is not text or a number."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ''
    return ' '.join(str(value).split())[:limit]


def _dicts(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _concept_text(value):
    """The display of a FHIR CodeableConcept (or the first of a list of them, or a
    string): its text, else its first coding's display."""
    if isinstance(value, list):
        value = next((v for v in value if isinstance(v, (dict, str))), None)
    if isinstance(value, str):
        return _clean(value)
    if not isinstance(value, dict):
        return ''
    if _clean(value.get('text')):
        return _clean(value['text'])
    return next((_clean(c.get('display')) for c in _dicts(value.get('coding'))
                 if _clean(c.get('display'))), '')


def _resource(metadata):
    """The resource in stored source metadata: under ``fhir``, or the metadata itself."""
    if not isinstance(metadata, dict):
        return {}
    return metadata['fhir'] if isinstance(metadata.get('fhir'), dict) else metadata


def _one_name(values):
    """The name an aggregated ``text`` or ``display`` gives, when it gives exactly one.

    The inventory gathers these over every record carrying the code, as a list; several
    different texts are several things (``source_metadata_description``'s rule).
    """
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return ''
    names = {}
    for value in values:
        if _clean(value):
            names.setdefault(_clean(value).casefold(), _clean(value))
    return next(iter(names.values())) if len(names) == 1 else ''


def _metadata_names(metadata, source_code):
    """What the sending system called the code.

    ``code.text`` first, then its codings' displays, the coding that is the source
    code itself before the others. A :data:`GENERIC_CODES` coding names the kind of
    record, not the test, and is skipped unless it is the source code. A resource that
    still lists more codings than :data:`MAX_NAMES` is naming a panel, and the
    displays of the others would be the names of other tests, so only its own is taken.
    """
    resource = _resource(metadata)
    code = resource.get('code')
    own_code = _clean(source_code)
    names = []
    if isinstance(code, dict):
        names.append(_clean(code.get('text')))
        codings = _dicts(code.get('coding'))
        own = [c for c in codings if own_code and _clean(c.get('code')) == own_code]
        others = [c for c in codings if c not in own and _clean(c.get('code')) not in GENERIC_CODES]
        if len(others) + len(own) > MAX_NAMES:
            others = []
        names += [_clean(c.get('display')) for c in own + others]
    if isinstance(metadata, dict):
        names += [_one_name(metadata.get('text')), _one_name(metadata.get('display'))]
    return [n for n in names if n]


def _other_names(ctx, known):
    """Names of the source beyond *known*, most direct first, each once."""
    snomed = ctx.get('snomed') if isinstance(ctx.get('snomed'), dict) else {}
    loaded = ctx.get('loaded_source_concept') if isinstance(ctx.get('loaded_source_concept'), dict) else {}
    names = [
        *_metadata_names(ctx.get('source_metadata'), ctx.get('code')),
        _clean(loaded.get('name')),
        _clean(ctx.get('umls_preferred_name')),
        *(_clean(r.get('concept_name')) for r in _dicts(snomed.get('references'))),
    ]
    # A long description is cut later than a name is: compare what a name can hold.
    seen, out = {k[:MAX_NAME_CHARS].casefold() for k in known}, []
    for name in names:
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            out.append(name)
    return out[:MAX_NAMES]


def _expected_vocabulary(source_context):
    """The code system the pipeline expects a fitting answer in, or ''."""
    ctx = source_context if isinstance(source_context, dict) else {}
    expected = ctx.get('expected_vocabulary')
    return _clean(expected.get('vocabulary_id')) if isinstance(expected, dict) else ''


def _source_text(source_value, source_description, source_context):
    """Everything the source context knows the source by, as one line of words.

    The description first, as before; then the other names the context holds for it,
    and the method and body site its resource names. These come from the context Jev
    is sent (:func:`suggestions.rank_candidates_jev`). The rest of that context is
    applied, not written: a unit, a value type or a specimen settles a LOINC axis,
    which decides the candidates both rankers are shown, and the expected code system
    decides between candidates after they are scored.
    """
    ctx = source_context if isinstance(source_context, dict) else {}
    text = _clean(source_description, MAX_DESCRIPTION_CHARS) \
        or _clean(ctx.get('original_description'), MAX_DESCRIPTION_CHARS) or _clean(source_value)
    names = _other_names(ctx, known=[text])
    resource = _resource(ctx.get('source_metadata'))
    facts = [f'{word}: {fact}' for key, word in _METADATA_FACTS
             if (fact := _concept_text(resource.get(key)))]

    def joined():
        called = ['Also called: ' + '; '.join(names)] if names else []
        return '. '.join(p.rstrip('.') for p in [text, *called, *facts] if p)

    # Names give way first, the last (least direct) one first; the description and
    # the facts are short enough to fit by their own limits.
    while names and len(joined()) > MAX_TEXT_CHARS:
        names.pop()
    return joined()[:MAX_TEXT_CHARS]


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
    """A candidate's name and matched synonyms: what it is called, and nothing about it."""
    parts = [str(candidate.get('concept_name') or '').strip()]
    matched = candidate.get('matched_synonyms')
    synonyms = [_synonym_text(s) for s in matched] if isinstance(matched, list) else []
    parts += [s for s in synonyms if s][:MAX_SYNONYMS]
    return '; '.join(p for p in parts if p)[:MAX_TEXT_CHARS]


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
    score first; *chosen* is the first of them, or, where the source context expects a
    code system, the best one in that system that scores :data:`MIN_SCORE` or more. A
    best score under :data:`MIN_SCORE` is a decline (the note begins "No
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

    try:
        query = _source_text(source_value, source_description, source_context)
        pairs = [(query, _candidate_text(c)) for c in candidates]
        scores = _unit_scores(model.predict(pairs, batch_size=BATCH_SIZE))
        if len(scores) != len(candidates) or not all(math.isfinite(s) for s in scores):
            raise ValueError('unexpected scores')
    except Exception as exc:  # noqa: BLE001 - degrade, never fail
        return unavailable('scoring_failed', 'The reranker could not score the candidates.', exc)

    # Ordered on the model's own number, then rounded: candidates the rounding makes
    # equal keep the order the model gave them, not the order they arrived in.
    order = sorted(range(len(candidates)), key=lambda i: scores[i], reverse=True)
    scored = [{'concept_id': candidates[i]['concept_id'],
               'concept_name': candidates[i].get('concept_name', ''),
               'confidence': round(scores[i], 4), 'ranker': RANKER_ID} for i in order]
    if scored[0]['confidence'] < MIN_SCORE:
        return (None, 'No suitable concept: the best candidate scored '
                      f"{scored[0]['confidence']:.0%} with the reranker.", scored)

    # The expected code system is the pipeline's rule, told to Jev as "prefer a LOINC
    # candidate that fits; choose another vocabulary only if none does". Here a
    # candidate fits when its own name scores MIN_SCORE or more. The scores are not
    # changed: the rule decides between candidates, it does not make one look alike.
    expected = _expected_vocabulary(source_context)
    pick = next((n for n, i in enumerate(order)
                 if expected and scored[n]['confidence'] >= MIN_SCORE
                 and candidates[i].get('vocabulary_id') == expected), 0)
    best, chosen = scored[pick], candidates[order[pick]]
    label = 'high' if best['confidence'] >= 0.7 else 'medium' if best['confidence'] >= 0.4 else 'low'
    shown = '; '.join(f"{a['concept_name']} ({a['confidence']:.0%})" for a in scored[:5])
    preferred = (f". {expected} is expected for this source, so its best {expected} candidate, "
                 f"{best['concept_name']}, is chosen over a closer name in another code system."
                 if pick else '')
    return chosen, f"{label} confidence (Reranker {best['confidence']:.0%}): {shown}{preferred}", scored
