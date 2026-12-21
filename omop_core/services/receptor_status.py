"""ER, PR and HER2 receptor answers, their legacy spellings and HR/TNBC rules.

The ER/PR choices keep the expression tier as part of the answer rather than
collapsing it into a generic ``Positive`` (promop#2864): ``Positive``,
``Positive with low expression``, ``Positive with high expression``,
``Negative``, ``Equivocal`` and ``Unknown``. HER2 has its own ``HER2-low``
answer, distinct from ``Equivocal``.

The helpers here are shared by the OMOP reader, the curated mapping refresh,
the record derivation and the HR/TNBC calculations, so a label written by the
editor, an imported fact and a legacy value all read back the same way.
"""
from __future__ import annotations

import re

ER = 'er'
PR = 'pr'
HER2 = 'her2'

RECEPTOR_FIELDS = {
    'estrogen_receptor_status': ER,
    'progesterone_receptor_status': PR,
    'her2_status': HER2,
}

POSITIVE = 'Positive'
POSITIVE_LOW = 'Positive with low expression'
POSITIVE_HIGH = 'Positive with high expression'
NEGATIVE = 'Negative'
EQUIVOCAL = 'Equivocal'
UNKNOWN = 'Unknown'
HER2_LOW = 'HER2-low'

ER_PR_POSITIVE = frozenset({POSITIVE, POSITIVE_LOW, POSITIVE_HIGH})
ER_PR_CHOICES = (
    POSITIVE,
    POSITIVE_LOW,
    POSITIVE_HIGH,
    NEGATIVE,
    EQUIVOCAL,
    UNKNOWN,
)
HER2_CHOICES = (
    POSITIVE,
    NEGATIVE,
    HER2_LOW,
    EQUIVOCAL,
    UNKNOWN,
)

_SPACE_RE = re.compile(r'[\s_]+')
_DASH_RE = re.compile(r'[\u2010-\u2015\u2212\uFE58\uFE63\uFF0D]')
_LOW_PHRASE_RE = re.compile(r'\b(?:low\s+(?:expression|exp|positive))\b')
_HIGH_PHRASE_RE = re.compile(r'\b(?:high\s+(?:expression|exp|positive))\b')
_PUNCTUATION_RE = re.compile(r'[():]')
_AXIS_PREFIX_RE = re.compile(r'^(er|pr|her2)\b')
_AXIS_WORD_RE = re.compile(r'\b(er|pr|her2)\b')
_AXIS_MENTION_RE = re.compile(
    r'\b(?:her[\s-]?2(?:[\s/-]*neu)?|erbb2|pgr|esr1|er|pr)\b')
_RECEPTOR_AXIS_PATTERN = r'her[\s-]?2(?:[\s/-]*neu)?|erbb2|pgr|esr1|er|pr'
_SIGNED_POSITIVE_RE = re.compile(
    rf'\b(?:{_RECEPTOR_AXIS_PATTERN})\s*\+')
_SIGNED_NEGATIVE_RE = re.compile(
    rf'\b(?:{_RECEPTOR_AXIS_PATTERN})-(?!\w)')
_MIXED_SIGN_RE = re.compile(r'\+\s*/\s*-|-\s*/\s*\+')
_RESULT_WORD_RE = re.compile(
    r'\b(?:positive|negative|equivocal|unknown|low|high)\b')
_TRAILING_PAREN_RE = re.compile(r'\s*\([^()]*\)\s*$')
_TERMINAL_PUNCT_RE = re.compile(r'[.!?]+$')

_LOW_ALIASES = frozenset({
    'positive with low expression',
    'positive low expression',
    'positive low',
    'er+ with low expression',
    'pr+ with low expression',
    'er+ low expression',
    'pr+ low expression',
    'er plus with low expression',
    'pr plus with low expression',
    'er plus with low exp',
    'pr plus with low exp',
    'er plus low expression',
    'pr plus low expression',
    'er+ low',
    'pr+ low',
})
_HIGH_ALIASES = frozenset({
    'positive with high expression',
    'positive with hi expression',
    'positive high expression',
    'positive high',
    'er+ with high expression',
    'pr+ with high expression',
    'er+ with hi expression',
    'pr+ with hi expression',
    'er+ high expression',
    'pr+ high expression',
    'er plus with high expression',
    'pr plus with high expression',
    'er plus with hi expression',
    'pr plus with hi expression',
    'er plus with hi exp',
    'pr plus with hi exp',
    'er plus high expression',
    'pr plus high expression',
    'er+ high',
    'pr+ high',
})
_HER2_LOW_ALIASES = frozenset({
    'her2 low',
    'her2 low expression',
})
_POSITIVE_ALIASES = frozenset({
    'positive',
    'er+',
    'pr+',
    'her2+',
    'er plus',
    'pr plus',
    'her2 plus',
})
_NEGATIVE_ALIASES = frozenset({
    'negative',
    'er-',
    'pr-',
    'her2-',
    'er minus',
    'pr minus',
    'her2 minus',
})
_EQUIVOCAL_ALIASES = frozenset({
    'equivocal',
    'indeterminate',
})
_UNKNOWN_ALIASES = frozenset({
    'unknown',
})


def _folded(text: str) -> str:
    """Fold dashes, separators and case for matching labels and legacy titles."""
    folded = ' '.join(_SPACE_RE.sub(' ', text.strip().casefold()).split())
    return _DASH_RE.sub('-', folded)


def _has_word(folded: str, word: str) -> bool:
    return re.search(rf'\b{re.escape(word)}\b', folded) is not None


def _her2_low_key(folded: str) -> str:
    """Fold hyphens and label punctuation so ``(HER2-low)`` is its answer."""
    without_hyphens = folded.replace('-', ' ')
    return ' '.join(_PUNCTUATION_RE.sub(' ', without_hyphens).split())


def _is_her2_low(folded: str) -> bool:
    for candidate in (folded, _TRAILING_PAREN_RE.sub('', folded)):
        candidate = _TERMINAL_PUNCT_RE.sub('', candidate.strip()).strip()
        if _her2_low_key(candidate) in _HER2_LOW_ALIASES:
            return True
    return False


def _strip_qualifier(folded: str) -> str:
    """Drop a trailing parenthetical assay qualifier for exact label checks."""
    cleaned = _TRAILING_PAREN_RE.sub('', folded.strip())
    return _TERMINAL_PUNCT_RE.sub('', cleaned).strip()


def _canonical_from_axis_text(folded: str, kind: str | None) -> str | None:
    """Read a label that mentions at most one receptor axis."""
    if kind in (None, HER2) and _is_her2_low(folded):
        return HER2_LOW
    mixed_sign = _MIXED_SIGN_RE.search(folded)
    if mixed_sign and not _RESULT_WORD_RE.search(folded[:mixed_sign.start()]):
        # The +/- pair is the receptor result itself, not a later assay note.
        return None
    phrase_folded = ' '.join(folded.replace('-', ' ').split())
    positive_present = (
        _has_word(folded, 'positive')
        or _has_word(folded, 'plus')
        or folded.startswith(('er+', 'pr+'))
        or _SIGNED_POSITIVE_RE.search(folded) is not None
    )
    negative_present = (
        _has_word(folded, 'negative')
        or _has_word(folded, 'minus')
        or _SIGNED_NEGATIVE_RE.search(folded) is not None
    )
    if positive_present and negative_present:
        return None
    if kind != HER2:
        if (_alias_in(folded, _LOW_ALIASES, kind)
                or _alias_in(phrase_folded, _LOW_ALIASES, kind)
                or (_LOW_PHRASE_RE.search(phrase_folded)
                    and positive_present)):
            return POSITIVE_LOW
        if (_alias_in(folded, _HIGH_ALIASES, kind)
                or _alias_in(phrase_folded, _HIGH_ALIASES, kind)
                or (_HIGH_PHRASE_RE.search(phrase_folded)
                    and positive_present)):
            return POSITIVE_HIGH
    if (_alias_in(folded, _POSITIVE_ALIASES, kind)
            or _has_word(folded, 'positive')):
        return POSITIVE
    if (_alias_in(folded, _NEGATIVE_ALIASES, kind)
            or _has_word(folded, 'negative')):
        return NEGATIVE
    if folded in _EQUIVOCAL_ALIASES or _has_word(folded, 'equivocal'):
        return EQUIVOCAL
    if folded in _UNKNOWN_ALIASES or _has_word(folded, 'unknown'):
        return UNKNOWN
    return None


def _canonical_from_unlabelled(folded: str, kind: str | None) -> str | None:
    """Read a receptor-neutral label only through the explicit vocabulary."""
    clean = _strip_qualifier(folded)
    phrase_folded = ' '.join(clean.replace('-', ' ').split())
    if kind in (None, HER2) and _is_her2_low(clean):
        return HER2_LOW
    if kind != HER2:
        if (_alias_in(clean, _LOW_ALIASES, kind)
                or _alias_in(phrase_folded, _LOW_ALIASES, kind)):
            return POSITIVE_LOW
        if (_alias_in(clean, _HIGH_ALIASES, kind)
                or _alias_in(phrase_folded, _HIGH_ALIASES, kind)):
            return POSITIVE_HIGH
    if _alias_in(clean, _POSITIVE_ALIASES, kind):
        return POSITIVE
    if _alias_in(clean, _NEGATIVE_ALIASES, kind):
        return NEGATIVE
    if clean in _EQUIVOCAL_ALIASES:
        return EQUIVOCAL
    if clean in _UNKNOWN_ALIASES:
        return UNKNOWN
    return None


def _prefix_axis(folded: str) -> str | None:
    """The receptor an axis-specific label names, e.g. ``er_plus`` or ``HER2-``."""
    match = _AXIS_PREFIX_RE.match(folded)
    return match.group(1) if match else None


def _alias_in(folded: str, aliases: frozenset[str], kind: str | None) -> bool:
    """Whether *folded* is an alias for *kind* (or an axis-neutral alias)."""
    if folded not in aliases:
        return False
    axis = _prefix_axis(folded)
    return axis is None or kind is None or axis == kind


def normalize_receptor_status(raw, kind: str | None = None) -> str | None:
    """Return the canonical receptor answer for *raw*, or None for blank.

    The migration inputs from 0196/0197 (``ER+ with low expression``,
    ``HER2 low``, uppercase values, ``Indeterminate``) keep their meaning
    instead of being collapsed to a generic Positive/Equivocal. Values the
    canonical set does not know are preserved (title-cased), as before.
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raw = str(raw)
    text = raw.strip()
    if not text:
        return None
    folded = _TERMINAL_PUNCT_RE.sub('', _folded(text).strip()).strip()
    if ';' in folded:
        # Mixed report text is preserved, not guessed.
        return text.title()
    if len(_AXIS_MENTION_RE.findall(folded)) > 1:
        # Repeated or mixed receptor mentions state no single-field answer.
        return text.title()
    axis_mentions = set(_AXIS_WORD_RE.findall(folded))
    if len(axis_mentions) > 1:
        # A label naming several receptors states no single-field answer.
        return text.title()
    if axis_mentions:
        axis = next(iter(axis_mentions))
        if kind is not None and axis != kind:
            return text.title()
        match = _AXIS_WORD_RE.search(folded)
        scope = folded[match.start():] if match else folded
        answer = _canonical_from_axis_text(scope, kind)
    else:
        answer = _canonical_from_unlabelled(folded, kind)
    return answer if answer is not None else text.title()


def legacy_derive_hr_status(er, pr) -> str | None:
    """The pre-v62 generic HR calculation, used to recognise stale stored HR.

    Before DERIVATION_VERSION 62, only text containing ``positive`` produced
    HR+ and both ``Negative`` answers produced HR-; an imported HR answer
    survived when neither rule matched.
    """
    if er is None and pr is None:
        return None
    er_text = '' if er is None else str(er).casefold()
    pr_text = '' if pr is None else str(pr).casefold()
    if 'positive' in er_text or 'positive' in pr_text:
        return 'HR+'
    if er == NEGATIVE and pr == NEGATIVE:
        return 'HR-'
    return None


def _canonical(value, kind: str | None = None) -> str | None:
    return normalize_receptor_status(value, kind)


def derive_hr_status(er, pr) -> str | None:
    """Derive HR status from ER and PR answers (Samar, 2026-12-20).

    - HR+: at least one positive, regardless of expression level;
    - HR+ with high expression: at least one positive with high expression;
    - HR+ with low expression: at least one positive low, and the other is
      negative or positive low;
    - HR-: both negative;
    - Unknown: no confirmed positive and at least one Unknown or Equivocal.
    """
    er = _canonical(er, ER)
    pr = _canonical(pr, PR)
    if er is None and pr is None:
        return None
    values = (er, pr)
    if POSITIVE_HIGH in values:
        return 'HR+ with high expression'
    if ((er == POSITIVE_LOW and pr in (NEGATIVE, POSITIVE_LOW))
            or (pr == POSITIVE_LOW and er in (NEGATIVE, POSITIVE_LOW))):
        return 'HR+ with low expression'
    if any(value in ER_PR_POSITIVE for value in values):
        return 'HR+'
    if er == NEGATIVE and pr == NEGATIVE:
        return 'HR-'
    if any(value in (UNKNOWN, EQUIVOCAL) for value in values):
        return UNKNOWN
    return None


def derive_tnbc_status(er, pr, her2) -> bool | None:
    """Derive TNBC (True / False / None) from the receptor answers.

    - Yes (True): ER and PR negative, HER2 negative or HER2-low;
    - No (False): ER or PR positive (any tier), or HER2 positive;
    - Unknown (None): no confirmed positive and at least one Unknown/Equivocal,
      or any receptor missing.
    """
    er = _canonical(er, ER)
    pr = _canonical(pr, PR)
    her2 = _canonical(her2, HER2)
    if (er in ER_PR_POSITIVE) or (pr in ER_PR_POSITIVE) or her2 == POSITIVE:
        return False
    if (er == NEGATIVE and pr == NEGATIVE
            and her2 in (NEGATIVE, HER2_LOW)):
        return True
    return None
