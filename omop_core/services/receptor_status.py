"""ER, PR and HER2 receptor answers, their legacy spellings and HR/TNBC rules.

The ER/PR choices keep the expression tier as part of the answer rather than
collapsing it into a generic ``Positive`` (promop#2864): ``Positive``,
``Positive with low expression``, ``Positive with high expression``,
``Negative``, ``Equivocal`` and ``Unknown``. HER2 has its own ``HER2-low``
answer, distinct from ``Equivocal``.

Normalization is a safe fallback to an exact closed vocabulary (promop#3340):
only canonical/legacy labels, explicit receptor-scoped aliases, explicit
postfix labels (``Negative for ER``) and exact separator-dash uncertainty
forms (``ER - unknown``, ``HER2 - equivocal``) normalize. Everything else --
free-text report prose, mixed axes, mixed signs, negated/absent/control/
mutation statements, foreign markers and assay qualifiers -- is preserved
title-cased instead of guessed. See ``docs/DERIVATION_CHANGELOG.md`` version 71.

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
_TERMINAL_PUNCT = '.!?'
_AXIS_ALIAS_RE = re.compile(
    r'\b(?:her[\s-]?2(?:[\s/-]*neu)?|erbb2)\b')
_PGR_RE = re.compile(r'\bpgr\b')
_ESR1_RE = re.compile(r'\besr1\b')
_ER_SPELLED_RE = re.compile(r'\b(?:estrogen|oestrogen)\s+receptor\b')
_PR_SPELLED_RE = re.compile(r'\bprogesterone\s+receptor\b')
_HER2_SPELLED_RE = re.compile(
    r'\bhuman\s+epidermal\s+growth\s+factor(?:\s+receptor)?\s+2\b')
_POSTFIX_RE = re.compile(
    r'^(?P<label>.+?) (?:for|in) (?:the )?'
    r'(?P<axis>er|pr|her2)(?: receptor)?$')
_MORPH_HYPHEN_RE = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)+$')

_NEUTRAL_ANSWERS = {
    'positive': POSITIVE,
    'negative': NEGATIVE,
    'equivocal': EQUIVOCAL,
    'indeterminate': EQUIVOCAL,
    'unknown': UNKNOWN,
    'low positive': POSITIVE_LOW,
    'high positive': POSITIVE_HIGH,
    'positive with low expression': POSITIVE_LOW,
    'positive with low exp': POSITIVE_LOW,
    'positive low expression': POSITIVE_LOW,
    'positive low': POSITIVE_LOW,
    'positive with high expression': POSITIVE_HIGH,
    'positive with hi expression': POSITIVE_HIGH,
    'positive high expression': POSITIVE_HIGH,
    'positive high': POSITIVE_HIGH,
}


def _build_aliases() -> dict[str, tuple[str, str | None]]:
    aliases: dict[str, tuple[str, str | None]] = {
        key: (answer, None) for key, answer in _NEUTRAL_ANSWERS.items()
    }
    for axis in (ER, PR):
        aliases.update({
            f'{axis}+': (POSITIVE, axis),
            f'{axis} plus': (POSITIVE, axis),
            f'{axis} positive': (POSITIVE, axis),
            f'{axis}-': (NEGATIVE, axis),
            f'{axis} minus': (NEGATIVE, axis),
            f'{axis} negative': (NEGATIVE, axis),
            f'{axis} low positive': (POSITIVE_LOW, axis),
            f'{axis} high positive': (POSITIVE_HIGH, axis),
            f'{axis}+ with low expression': (POSITIVE_LOW, axis),
            f'{axis}+ with low exp': (POSITIVE_LOW, axis),
            f'{axis}+ low expression': (POSITIVE_LOW, axis),
            f'{axis}+ low': (POSITIVE_LOW, axis),
            f'{axis} plus with low expression': (POSITIVE_LOW, axis),
            f'{axis} plus with low exp': (POSITIVE_LOW, axis),
            f'{axis} plus low expression': (POSITIVE_LOW, axis),
            f'{axis} plus low exp': (POSITIVE_LOW, axis),
            f'{axis}+ with high expression': (POSITIVE_HIGH, axis),
            f'{axis}+ with high exp': (POSITIVE_HIGH, axis),
            f'{axis}+ with hi expression': (POSITIVE_HIGH, axis),
            f'{axis}+ with hi exp': (POSITIVE_HIGH, axis),
            f'{axis}+ high expression': (POSITIVE_HIGH, axis),
            f'{axis}+ high': (POSITIVE_HIGH, axis),
            f'{axis} plus with high expression': (POSITIVE_HIGH, axis),
            f'{axis} plus with high exp': (POSITIVE_HIGH, axis),
            f'{axis} plus with hi expression': (POSITIVE_HIGH, axis),
            f'{axis} plus with hi exp': (POSITIVE_HIGH, axis),
            f'{axis} plus high expression': (POSITIVE_HIGH, axis),
            f'{axis} plus high': (POSITIVE_HIGH, axis),
            f'{axis} positive with low expression': (POSITIVE_LOW, axis),
            f'{axis} positive with high expression': (POSITIVE_HIGH, axis),
            f'{axis} positive low expression': (POSITIVE_LOW, axis),
            f'{axis} positive high expression': (POSITIVE_HIGH, axis),
        })
    aliases.update({
        'her2+': (POSITIVE, HER2),
        'her2 plus': (POSITIVE, HER2),
        'her2 positive': (POSITIVE, HER2),
        'her2-': (NEGATIVE, HER2),
        'her2 minus': (NEGATIVE, HER2),
        'her2 negative': (NEGATIVE, HER2),
        'her2 low': (HER2_LOW, HER2),
        'her2 low expression': (HER2_LOW, HER2),
        'her2 (low)': (HER2_LOW, HER2),
        'her2: low': (HER2_LOW, HER2),
    })
    for axis in (ER, PR, HER2):
        for label, answer in (
            ('unknown', UNKNOWN),
            ('equivocal', EQUIVOCAL),
            ('indeterminate', EQUIVOCAL),
        ):
            aliases[f'{axis} {label}'] = (answer, axis)
            # A dash before an uncertainty label is a separator, not a
            # negative sign (HER2- equivocal, ER- unknown).
            aliases[f'{axis}- {label}'] = (answer, axis)
    return aliases


_ALIASES = _build_aliases()


def _folded(text: str) -> str:
    """Fold case, separators, dashes and explicit receptor aliases."""
    folded = ' '.join(_SPACE_RE.sub(' ', text.strip().casefold()).split())
    folded = _DASH_RE.sub('-', folded)
    folded = _AXIS_ALIAS_RE.sub(HER2, folded)
    folded = _PGR_RE.sub(PR, folded)
    folded = _ESR1_RE.sub(ER, folded)
    folded = _ER_SPELLED_RE.sub(ER, folded)
    folded = _PR_SPELLED_RE.sub(PR, folded)
    folded = _HER2_SPELLED_RE.sub(HER2, folded)
    return folded


def _strip_outer_parens(text: str) -> str:
    """Strip parentheses that wrap the whole label, e.g. ``(HER2-low)``.

    The pairs are matched once, so the work does not grow with the nesting
    depth of an uploaded value (#3421).
    """
    result = text.strip()
    if not (result.startswith('(') and result.endswith(')')):
        return result
    closer_of: dict[int, int] = {}
    openers: list[int] = []
    for index, char in enumerate(result):
        if char == '(':
            openers.append(index)
        elif char == ')' and openers:
            closer_of[openers.pop()] = index
    start, last = 0, len(result) - 1
    while start < last and closer_of.get(start) == last:
        start, last = start + 1, last - 1
        while start <= last and result[start].isspace():
            start += 1
        while last >= start and result[last].isspace():
            last -= 1
    return result[start:last + 1]


def _label_key(folded: str) -> str:
    """Normalize a folded label into the exact closed-vocabulary key.

    Whitespace around a signed ``+``/``-`` attaches to its axis token so
    ``ER +`` and ``ER+`` compare alike, and morphological hyphens inside a
    token (``ER-positive``, ``high-expression``, ``HER2-low``) become spaces.
    A dash kept as its own token before an answer is attached to the axis
    (``ER - unknown`` -> ``er- unknown``), where only the explicit
    separator-dash uncertainty aliases match; ``ER- positive`` stays distinct
    from ``ER positive`` and is preserved.
    """
    tokens = _strip_outer_parens(folded).split()
    normalized: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token in ('+', '-') and normalized and normalized[-1] in (ER, PR, HER2):
            normalized[-1] += token
        elif (token in (ER, PR, HER2) and index + 1 < len(tokens)
              and tokens[index + 1] in ('+', '-')):
            normalized.append(token + tokens[index + 1])
            index += 1
        elif token in ('er-', 'pr-', 'her2-'):
            normalized.append(token)
        elif _MORPH_HYPHEN_RE.match(token):
            normalized.extend(token.split('-'))
        else:
            normalized.append(token)
        index += 1
    return ' '.join(normalized)


def _allowed_for_kind(answer: str, kind: str | None) -> bool:
    if kind == HER2:
        return answer in HER2_CHOICES
    if kind in (ER, PR):
        return answer in ER_PR_CHOICES
    return answer in set(ER_PR_CHOICES) | set(HER2_CHOICES)


def _answer_for_key(key: str, kind: str | None) -> str | None:
    alias = _ALIASES.get(key)
    if alias is not None:
        answer, axis = alias
        if axis is not None and kind is not None and axis != kind:
            return None
        if not _allowed_for_kind(answer, kind):
            return None
        return answer
    postfix = _POSTFIX_RE.match(key)
    if postfix is not None:
        axis = postfix.group('axis')
        if kind is not None and axis != kind:
            return None
        answer = _NEUTRAL_ANSWERS.get(postfix.group('label').strip())
        if answer is not None and _allowed_for_kind(answer, kind):
            return answer
    return None


def normalize_receptor_status(raw, kind: str | None = None) -> str | None:
    """Return the canonical receptor answer for *raw*, or None for blank.

    Only the exact closed vocabulary and explicit aliases normalize. Any
    other text, including free-text report prose, mixed axes, mixed signs,
    negated staining, mutation/fusion statements and assay controls, is
    preserved title-cased. Values the canonical set does not know are
    preserved as before.
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raw = str(raw)
    text = raw.strip()
    if not text:
        return None
    if '?' in text:
        # A question mark states uncertainty; do not normalize a guessed answer.
        return text.title()
    folded = _folded(text).strip().rstrip(_TERMINAL_PUNCT).strip()
    answer = _answer_for_key(_label_key(folded), kind)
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
