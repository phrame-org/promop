"""Curated demographic concept sets, resolved by natural key.

`Person.gender_concept`, `race_concept` and `ethnicity_concept` are standard OMOP
FKs, and derivation reads the concept before falling back to `*_source_value`. So
a demographic correction that writes only source text is silently outranked by
whatever concept is already there — both have to move together.

**Curated, not the whole vocabulary.** OMOP's `Race` holds 1,409 concepts and
`Ethnicity` holds 150 nationality-style entries (`Afghan`, `Albanian`, `Angolan`),
which is not the question a clinical form asks. What a picker should offer is the
OMB race categories (including Middle Eastern or North African, which the 2024
standards make a category of its own), the standard ethnicity pair, and the
non-response answers ("Other Race", "Prefer not to answer") that no concept
stands for.
Anything a caller sends is still preserved verbatim in `*_source_value`, so
curation narrows the *coded* answer without discarding what was actually
recorded.

**Resolved by `(vocabulary_id, concept_code)`, never by a hardcoded id.** A
concept_id is a number some vocabulary release owns; the natural key is the thing
that stays true. This module exists partly because the opposite approach —
hardcoding 3000963 as a generic lab placeholder — turned every unmapped lab into a
haemoglobin result once a real vocabulary redefined that id.
"""
from omop_core.models import Concept
from omop_core.services.write_refusal import WriteRefused

GENDER_VOCABULARY = 'Gender'
RACE_VOCABULARY = 'Race'
ETHNICITY_VOCABULARY = 'Ethnicity'

# (concept_code, display) in the order a picker should show them.
GENDER_CHOICES = (
    ('F', 'Female'),
    ('M', 'Male'),
    ('U', 'Unknown'),
)

# The OMB race categories. The original five use concept_codes 1-5 in OMOP's
# Race vocabulary; Middle Eastern or North African (#2718) is standard concept
# 5.02. In OMOP's concept_ancestor 5.02 is a child of White (5), but the 2024
# OMB standards make it a category of its own, so it stays a separate picker
# answer resolved by its own code — PROMOP does not roll race up through
# concept_ancestor. A `None` code is an answer the picker offers that no
# *standard* concept stands for: OMOP does carry "Other Race" (code 9) and
# "Unknown" (code UNK), but both are non-standard and retired (invalid_reason D),
# and `resolve_concept` filters on vocabulary and code, not on standing — so do
# not add either as a code. The answer is recorded as text only, which the write
# path already supports (see `resolve_concept_code`). Deliberately no "Unknown"
# option: derivation treats the exact text 'unknown' as not set
# (`race_source_value != 'unknown'`) and the legacy Person patch lists 'Unknown'
# as a placeholder, so the answer would vanish or read as an answer depending on
# casing.
RACE_CHOICES = (
    ('1', 'American Indian or Alaska Native'),
    ('2', 'Asian'),
    ('3', 'Black or African American'),
    ('5.02', 'Middle Eastern or North African'),
    ('4', 'Native Hawaiian or Other Pacific Islander'),
    ('5', 'White'),
    # "Prefer not to answer" is an answer of its own, kept distinct from a
    # missing value; "Other Race" is the answer for a patient whose race is not
    # one of the listed categories (#2718).
    (None, 'Other Race'),
    (None, 'Prefer not to answer'),
)

ETHNICITY_CHOICES = (
    ('Hispanic', 'Hispanic or Latino'),
    ('Not Hispanic', 'Not Hispanic or Latino'),
    # The same non-response answer on the other half of the question.
    (None, 'Prefer not to answer'),
)

# The curated picker answer that may carry a free-text clarification. The
# category stays "Other Race" on both models; the clarification lives in the
# separate race_other_detail column (#3327).
RACE_OTHER_ANSWER = 'Other Race'
RACE_SOURCE_VALUE_MAX_LENGTH = 255
RACE_OTHER_DETAIL_MAX_LENGTH = 255
DEMOGRAPHIC_SOURCE_MAX_LENGTH = 50


def is_other_race(value):
    """Whether a race answer is the curated uncoded Other Race option."""
    return isinstance(value, str) and value.strip().casefold() == RACE_OTHER_ANSWER.casefold()


def _normalise_race_text(value, field, max_length, current=None):
    """Strip a race text value and enforce its column limit.

    An unchanged echo of an existing value may already exceed a newly widened
    limit (PatientRecord.race is a TextField), so it is allowed through rather
    than breaking an unrelated autosave.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise WriteRefused(f'{field}: must be text.')
    text = value.strip()
    if not text:
        return None
    if len(text) > max_length:
        current_text = current.strip() if isinstance(current, str) else None
        if current_text is not None and text == current_text:
            return text
        raise WriteRefused(f'{field}: at most {max_length} characters.')
    return text


def normalize_race_source(value, current=None):
    return _normalise_race_text(
        value, 'race', RACE_SOURCE_VALUE_MAX_LENGTH, current=current)


def normalize_race_detail(value, current=None):
    return _normalise_race_text(
        value, 'race_other_detail', RACE_OTHER_DETAIL_MAX_LENGTH, current=current)


def normalize_demographic_source(kind, value):
    """Validate one Person.*_source_value write (race is wider than the rest)."""
    max_length = (
        RACE_SOURCE_VALUE_MAX_LENGTH if kind == 'race'
        else DEMOGRAPHIC_SOURCE_MAX_LENGTH
    )
    return _normalise_race_text(value, kind, max_length)


def resolve_race_pair(*, current_race, current_detail, race_present=False,
                      incoming_race=None, detail_present=False, incoming_detail=None):
    """Apply the Race category/detail contract to one write.

    The detail is meaningful only while the category is "Other Race": leaving
    that category clears it, and a newly changed non-empty detail beside another
    category is refused. An unchanged echo is not a new edit.
    """
    current_race = (
        current_race.strip() if isinstance(current_race, str) and current_race.strip()
        else None
    )
    current_detail = (
        current_detail.strip() if isinstance(current_detail, str) and current_detail.strip()
        else None
    )
    race_value = current_race
    if race_present:
        race_value = normalize_race_source(incoming_race, current=current_race)
    detail_value = current_detail
    if detail_present:
        detail_value = normalize_race_detail(incoming_detail, current=current_detail)
    race_changed = race_present and race_value != current_race
    if is_other_race(race_value):
        if (race_changed and not detail_present
                and not is_other_race(current_race)):
            effective_detail = None
        else:
            effective_detail = detail_value
    else:
        if detail_present and detail_value is not None and detail_value != current_detail:
            raise WriteRefused(
                'race_other_detail: only allowed when race is Other Race.')
        effective_detail = None
    return {
        'race': race_value,
        'detail': effective_detail,
        'race_changed': race_changed,
        'detail_changed': effective_detail != current_detail,
        'race_present': race_present,
        'detail_present': detail_present,
    }


def person_race_category(person):
    """The category a Person currently answers, or None when unanswered."""
    if person.race_concept and person.race_concept.concept_id != 0:
        return person.race_concept.concept_name
    if person.race_source_value and person.race_source_value != 'unknown':
        return person.race_source_value
    return None

# Codes that resolve but are not offered in a picker. OMOP's Gender vocabulary
# carries non-standard OTHER (O) and AMBIGUOUS (A) alongside the three standard
# answers. Ingest sees them — a FHIR bundle may say 'ambiguous' — so they must
# resolve; a clinician choosing from a list should not be offered them.
GENDER_EXTRA = (
    ('O', 'Other'),
    ('A', 'Ambiguous'),
)

_KINDS = {
    'gender': (GENDER_VOCABULARY, GENDER_CHOICES, GENDER_EXTRA),
    'race': (RACE_VOCABULARY, RACE_CHOICES, ()),
    'ethnicity': (ETHNICITY_VOCABULARY, ETHNICITY_CHOICES, ()),
}

# Spellings a caller may send for a curated answer. FHIR, free text and the
# projection's own abbreviations all differ from the OMOP display name, and a
# correction typed as "female" should not fall through to uncoded.
_ALIASES = {
    'gender': {
        'f': 'F', 'female': 'F', 'w': 'F', 'woman': 'F',
        'm': 'M', 'male': 'M', 'man': 'M',
        'u': 'U', 'unknown': 'U',
        # Preserved from the id-keyed map this replaced: 'other' resolved to
        # UNKNOWN there, not to OTHER. Repointing it at 8521 would be a change in
        # meaning for every FHIR import, so it is left as a separate decision.
        'other': 'U',
        'ambiguous': 'A',
    },
    'race': {
        'white': '5', 'caucasian': '5',
        'black': '3', 'black or african american': '3', 'african american': '3',
        'asian': '2',
        'native hawaiian or other pacific islander': '4',
        'pacific islander': '4', 'native hawaiian': '4',
        'american indian or alaska native': '1',
        'american indian': '1', 'alaska native': '1',
        'middle eastern or north african': '5.02',
        'middle eastern': '5.02', 'north african': '5.02', 'mena': '5.02',
    },
    'ethnicity': {
        'hispanic': 'Hispanic', 'hispanic or latino': 'Hispanic',
        'latino': 'Hispanic', 'latina': 'Hispanic', 'latinx': 'Hispanic',
        'not hispanic': 'Not Hispanic',
        'not hispanic or latino': 'Not Hispanic',
        'non-hispanic': 'Not Hispanic', 'non hispanic': 'Not Hispanic',
    },
}


def choices(kind):
    """The curated (code, display) pairs a picker should offer for `kind`.

    Deliberately narrower than what resolves: see GENDER_EXTRA.
    """
    return _KINDS[kind][1]


def resolve_concept_code(kind, value):
    """Map free text to a curated concept_code, or None if it is not one of them.

    None is a real answer: it means "recorded, but not one of the coded options".
    The caller keeps the raw text in `*_source_value` either way.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    _vocabulary, options, extra = _KINDS[kind]
    lowered = text.casefold()
    # Aliases are consulted first so an explicit mapping beats a coincidental
    # match on a display name. 'other' is the case that matters: it is aliased to
    # UNKNOWN for continuity with the id-keyed table this replaced, while an
    # OTHER concept also exists whose display name it would otherwise match.
    aliased = _ALIASES[kind].get(lowered)
    if aliased is not None:
        return aliased
    for code, display in tuple(options) + tuple(extra):
        # An uncoded choice has no spelling to compare: only its display text
        # can name it, and it resolves to `None` like any other uncoded answer.
        if code is None:
            spellings = (display.casefold(),)
        else:
            spellings = (code.casefold(), display.casefold())
        if lowered in spellings:
            return code
    return None


def resolve_concept(kind, value):
    """Return the Concept for `value`, or None.

    None when the value is not a curated answer *or* when the vocabulary is not
    loaded — the caller must then clear the stored concept rather than leave a
    stale one outranking the new source value.
    """
    code = resolve_concept_code(kind, value)
    if code is None:
        return None
    vocabulary = _KINDS[kind][0]
    return Concept.objects.filter(
        vocabulary_id=vocabulary, concept_code=code
    ).order_by('concept_id').first()
