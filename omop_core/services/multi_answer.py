"""Wire-form normalisation for list-valued PatientRecord fields (#2574).

One rule for every write path: accept a JSON list or the legacy comma string,
trim, deduplicate in order, fold the retired spellings into the curated ones,
and refuse only a *new* answer that is neither configured nor already stored.
"""

#: The list-valued direct fields whose wire form this module owns. A field
#: added here must also get its descriptor entry (`write_descriptor`); the
#: option source stays the caller's (curated descriptor options or FieldChoice).
FIELDS = frozenset({'protein_expressions', 'breast_tumor_location', 'distant_metastasis_sites'})

#: The answer that cannot sit beside any other answer of its field (#3069).
#: ``None`` asserts that no site is involved; a set holding it and a site says
#: neither, so the write is refused rather than one answer silently winning.
EXCLUSIVE_ANSWER = {'distant_metastasis_sites': 'None'}


class AnswerConflict(ValueError):
    """Two answers of one field that cannot both be true."""


def is_exclusive(choice, exclusive):
    """Whether a FieldChoice stands for the field's exclusive answer."""
    for text in (choice.display, choice.code, choice.stored_value):
        if str(text or '').strip().casefold() == exclusive.casefold():
            return True
    return False

#: The single-answer fields whose value must be one curated choice. They are
#: not list fields: a stored value is already the answer, and a comma-joined
#: pair such as "Left, Right" is not the "Bilateral" answer.
SINGLE_FIELDS = frozenset({
    'breast_tumor_laterality', 'bone_lesions',
    # The two independent pregnancy/breastfeeding self-assessments (#3065).
    'pregnancy_status', 'breastfeeding_status',
})

#: Spellings older clients and the seeded ProteinExpression vocabulary still
#: serve, folded into the curated FieldChoice displays.
_ALIASES = {
    'Kappa (κ) light chain': 'Kappa light chain',
    'Lambda (λ) light chain': 'Lambda light chain',
    'Kappa (k) light chain': 'Kappa light chain',
    'Lambda (l) light chain': 'Lambda light chain',
}

#: ``CD5: positive`` / ``CD5: negative`` from the pre-v32 extractor.
_POLARITY = {
    'positive': '+ve',
    'pos': '+ve',
    'present': '+ve',
    'negative': '-ve',
    'neg': '-ve',
    'absent': '-ve',
}


def _answer(part):
    """The curated spelling of one answer, or None when it is empty."""
    if part is None:
        # A null list item is missing input, never the answer "None" (#3069).
        return None
    text = str(part).strip()
    if not text:
        return None
    for old, new in _ALIASES.items():
        if text.startswith(old):
            text = new + text[len(old):]
            break
    # Split by hand: a pattern with an open-ended gap after the colon backtracks
    # over every space of an uploaded value (CodeQL py/polynomial-redos, #3421).
    label, _, answer = text.partition(':')
    polarity = _POLARITY.get(answer.strip().casefold())
    if label and polarity:
        text = f'{label.strip()} {polarity}'
    return text


def normalise(value, *, options=(), stored='', field=None):
    """The comma-joined stored form of *value*, or None for a clear.

    ``options`` is the configured answer set; empty means the caller has no
    vocabulary to validate against, so the answers are accepted as supplied.
    ``field`` applies that field's exclusivity rule (``EXCLUSIVE_ANSWER``).
    """
    if value is None:
        return None
    parts = value if isinstance(value, (list, tuple)) else str(value).split(',')
    answers = []
    for part in parts:
        text = _answer(part)
        if text and text not in answers:
            answers.append(text)
    if not answers:
        return None
    exclusive = EXCLUSIVE_ANSWER.get(field)
    if exclusive and len(answers) > 1:
        if any(answer.casefold() == exclusive.casefold() for answer in answers):
            raise AnswerConflict(
                f'{exclusive} cannot be selected together with another answer')
    known = {str(option) for option in (options or ()) if str(option)}
    stored_set = {part.strip() for part in str(stored or '').split(',') if part.strip()}
    if known:
        unknown = [answer for answer in answers if answer not in known and answer not in stored_set]
        if unknown:
            raise ValueError(unknown[0])
    return ', '.join(answers)


def normalise_single(value, *, options=(), stored=''):
    """The stored text of one answer, or None for a clear.

    ``options`` is the configured answer set; empty means the caller has no
    vocabulary to validate against, so the answer is accepted as supplied.
    The stored value is accepted too, so a record written before the set was
    curated can still be sent back unchanged.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(str(value))
        value = str(value)
    text = value.strip()
    if not text:
        return None
    known = {str(option) for option in (options or ()) if str(option)}
    if known and text not in known and text != str(stored or '').strip():
        raise ValueError(text)
    return text


def option_values(entry_options):
    """The bare values of a descriptor's option list (dicts or strings)."""
    return [str(option.get('value') if isinstance(option, dict) else option)
            for option in (entry_options or ())]
