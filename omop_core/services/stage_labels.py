"""The reviewed label for a staging value (#2618).

A staging fact often arrives as a SNOMED concept whose display carries the
semantic tag — "Stage 4 (qualifier value)" — and the derivation copied that
display into `PatientRecord.stage`. The record page, trial matching and the
download report then showed the tag, and the Arabic numeral disagreed with the
Roman one clinicians read.

The mapping lives in one dependency-free module so the derivation and any
writer agree; the data migration carries its own frozen copy.
"""
import re

#: SNOMED semantic tags. They say what kind of concept this is, not what the
#: patient has, so they never belong in the record.
SEMANTIC_TAGS = frozenset({
    'qualifier value', 'finding', 'disorder', 'situation', 'event',
    'observable entity', 'procedure', 'body structure',
    'morphologic abnormality', 'clinical finding', 'social context',
    'physical object', 'organism', 'substance', 'specimen',
    'pharmaceutical / biologic product', 'record artifact',
    'environment or geographical location', 'qualifier',
})

_ROMAN = {'0': '0', '1': 'I', '2': 'II', '3': 'III', '4': 'IV',
          'i': 'I', 'ii': 'II', 'iii': 'III', 'iv': 'IV'}

# The reviewed label family, with an optional AJCC prefix. A leading descriptor
# ("American Joint Committee on Cancer stage IA") and a value the importer
# truncated before its closing parenthesis both reduce to the label.
_STAGE_PREFIX = re.compile(
    r'^\s*(?:american joint committee on cancer\s+)?stage\s*'
    r'(?P<number>iv|iii|ii|i|0|[1-4])\s*(?P<suffix>[abc])?$',
    re.IGNORECASE,
)


# Staging values come from uploads, so the two parenthesis scans below read each
# character a fixed number of times. The patterns they replace (kept in
# tests/test_linear_text_scans.py) backtracked over every space or opener
# (CodeQL py/polynomial-redos, #3421).


def _without_semantic_tags(text: str) -> str:
    """Drop trailing ``(tag)`` groups from *text*, which is already stripped."""
    end = len(text)
    while end and text[end - 1] == ')':
        opener = text.rfind('(', 0, end)
        if opener < 0 or text[opener + 1:end - 1].strip().lower() not in SEMANTIC_TAGS:
            break
        end = opener
        while end and text[end - 1].isspace():
            end -= 1
    return text[:end]


def _without_unclosed_tail(text: str) -> str:
    """Drop everything from the first ``(`` that no ``)`` follows."""
    opener = text.find('(', text.rfind(')') + 1)
    return text if opener < 0 else text[:opener].strip()


def normalise_stage_label(value):
    """Return the reviewed stage label for a stored/derived staging value.

    Only an overall stage is rewritten; TNM codes, "ISS II", "Rai 0" and other
    disease-specific systems are returned untouched apart from a semantic tag.
    """
    if not isinstance(value, str):
        return value
    text = _without_semantic_tags(value.strip())
    # The FHIR import truncates a long display at 60 characters, so a trailing
    # "(" may never close; it is still a tail, not a stage.
    text = _without_unclosed_tail(text)
    match = _STAGE_PREFIX.match(text)
    if match:
        suffix = (match.group('suffix') or '').upper()
        return f"Stage {_ROMAN[match.group('number').lower()]}{suffix}"
    return text
