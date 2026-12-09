"""Pregnancy and breastfeeding answers, and the combined trial-matching status.

Since #3065 the record holds two independent self-assessments instead of one
combined question:

* ``pregnancy_status`` -- LOINC 82810-3 "Pregnancy status";
* ``breastfeeding_status`` -- LOINC 63895-7 "Breastfeeding status".

``no_pregnancy_or_lactation_status`` is no longer authored. It is computed from
those two answers on every derivation, and it is not a separate OMOP fact: the
two facts already say what is known, and a third one could contradict them.
Missing and unknown answers never confirm that a patient is neither pregnant
nor breastfeeding -- the combined answer is unknown unless both negative
answers were recorded.

A record that predates the split keeps its stored combined answer until one of
the two answers is recorded (``NULL`` on both is "not asked", not "no"): the
legacy value is a recorded self-assessment, not an inference. The behavior is
kept in ``patient_record_service`` where the rest of the derivation lives.
"""
from __future__ import annotations

PREGNANCY_STATUS_FIELD = 'pregnancy_status'
BREASTFEEDING_STATUS_FIELD = 'breastfeeding_status'
COMBINED_FIELD = 'no_pregnancy_or_lactation_status'

#: The stored text of each reviewed answer. The picker offers exactly these;
#: the OMOP concept behind each one lives on its ``FieldChoiceCode``.
NOT_PREGNANT = 'Not pregnant'
PREGNANT = 'Pregnant'
PREGNANCY_UNKNOWN = 'Unknown'

CURRENTLY_BREASTFEEDING = 'Currently breastfeeding'
NOT_CURRENTLY_BREASTFEEDING = 'Not currently breastfeeding'

PREGNANCY_ANSWERS = (NOT_PREGNANT, PREGNANT, PREGNANCY_UNKNOWN)
BREASTFEEDING_ANSWERS = (CURRENTLY_BREASTFEEDING, NOT_CURRENTLY_BREASTFEEDING)
COMBINED_INPUT_FIELDS = (PREGNANCY_STATUS_FIELD, BREASTFEEDING_STATUS_FIELD)


def normalize(value):
    """The reviewed spelling of an answer, or the value as received.

    A blank is no answer (an import can store one; the editor cannot). A
    recognised answer is spelled the way the picker offers it, so a text fact
    in another case still displays and combines; an unknown text is kept for a
    reviewer and does not confirm anything.
    """
    if value is None:
        return None
    text = ' '.join(str(value).split())
    if not text:
        return None
    for answer in (*PREGNANCY_ANSWERS, *BREASTFEEDING_ANSWERS):
        if text.casefold() == answer.casefold():
            return answer
    return text


def combine(pregnancy_status, breastfeeding_status) -> bool | None:
    """The combined answer the two self-assessments support, or ``None``.

    A positive answer on either question is a recorded "yes" and settles the
    combined answer as False. True needs both negative answers. Anything else,
    including an explicit "Unknown" and a question nobody answered, is unknown:
    an absent answer is not a no.
    """
    pregnancy_status = normalize(pregnancy_status)
    breastfeeding_status = normalize(breastfeeding_status)
    if pregnancy_status == PREGNANT or breastfeeding_status == CURRENTLY_BREASTFEEDING:
        return False
    if (pregnancy_status == NOT_PREGNANT
            and breastfeeding_status == NOT_CURRENTLY_BREASTFEEDING):
        return True
    return None
