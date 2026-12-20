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
_CLAUSE_SPLIT_RE = re.compile(r'[/,;]+|\band\b')
_TRAILING_PAREN_RE = re.compile(r'\s*\([^()]*\)\s*$')
_PAREN_RE = re.compile(r'\(([^()]*)\)')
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


def _clauses(text: str) -> list[str]:
    """Split label clauses and keep qualifiers with the receptor they follow."""
    merged = []
    for part in _CLAUSE_SPLIT_RE.split(text):
        part = part.strip()
        if not part:
            continue
        if merged and not _AXIS_WORD_RE.search(part):
            merged[-1] = f'{merged[-1]} {part}'
        else:
            merged.append(part)
    return merged


def _has_answer_token(folded: str) -> bool:
    if _is_her2_low(folded):
        return True
    if any(_has_word(folded, word) for word in (
            'positive', 'negative', 'equivocal', 'unknown', 'low', 'high',
            'plus', 'minus', 'expression', 'exp')):
        return True
    return any(re.search(rf'\b{axis}\s*[+-]', folded)
               for axis in (ER, PR, HER2))


def _resolve_parentheticals(folded: str) -> str:
    """Turn receptor-bearing notes into clauses and drop assay annotations."""
    def replace(match):
        content = ' '.join(match.group(1).split())
        if not content or not _has_answer_token(content):
            return ' '
        if _AXIS_WORD_RE.search(content):
            return f' , {content} '
        return f' {content} '

    resolved = _PAREN_RE.sub(replace, folded)
    return _TERMINAL_PUNCT_RE.sub('', ' '.join(resolved.split())).strip()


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
    if kind in (None, HER2) and _is_her2_low(folded):
        return HER2_LOW

    resolved = _resolve_parentheticals(folded)
    axis_mentions = set(_AXIS_WORD_RE.findall(resolved))
    if kind is not None and axis_mentions and kind not in axis_mentions:
        # The result clause names only another receptor; incidental mentions
        # of other receptors in a note were removed above.
        return text.title()
    scope = resolved
    if kind is not None and kind in axis_mentions:
        all_clauses = _clauses(resolved)
        target_parts = [
            part for part in all_clauses
            if re.search(rf'\b{re.escape(kind)}\b', part)
        ]
        if target_parts:
            scope = ' '.join(target_parts).strip()
            if not _has_answer_token(scope):
                scope = ' '.join(all_clauses).strip()

    if kind in (None, HER2) and _is_her2_low(scope):
        return HER2_LOW
    phrase_folded = ' '.join(scope.replace('-', ' ').split())
    if kind != HER2:
        positive = (_has_word(scope, 'positive')
                    or _has_word(scope, 'plus')
                    or (kind in (None, ER) and scope.startswith('er+'))
                    or (kind in (None, PR) and scope.startswith('pr+')))
        if (_alias_in(scope, _LOW_ALIASES, kind)
                or _alias_in(phrase_folded, _LOW_ALIASES, kind)
                or (_LOW_PHRASE_RE.search(phrase_folded) and positive)):
            return POSITIVE_LOW
        if (_alias_in(scope, _HIGH_ALIASES, kind)
                or _alias_in(phrase_folded, _HIGH_ALIASES, kind)
                or (_HIGH_PHRASE_RE.search(phrase_folded) and positive)):
            return POSITIVE_HIGH

    if (_alias_in(scope, _POSITIVE_ALIASES, kind)
            or _has_word(scope, 'positive')):
        return POSITIVE
    if (_alias_in(scope, _NEGATIVE_ALIASES, kind)
            or _has_word(scope, 'negative')):
        return NEGATIVE
    if scope in _EQUIVOCAL_ALIASES or _has_word(scope, 'equivocal'):
        return EQUIVOCAL
    if scope in _UNKNOWN_ALIASES or _has_word(scope, 'unknown'):
        return UNKNOWN
    return text.title()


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
