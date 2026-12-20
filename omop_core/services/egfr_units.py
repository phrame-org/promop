"""eGFR units (#3101): mL/min/1.73 m2, or mL/s/1.73 m2 converted.

``PatientRecord.egfr_ml_min_173m2`` is read by CRAB's renal arm and by the
renal adequacy status, so the number must be the one those thresholds are
written in. The generic LOINC projection used to copy ``value_as_number``
whatever its unit: 1 mL/s/1.73 m2 (60 mL/min/1.73 m2) would have read as
severe renal failure. The conversion lives here so derivation is the only
place that decides how an imported unit becomes the stored scale.

A plain ``mL/min`` is **not** the stored scale: eGFR is reported per 1.73 m2
of body surface, and an absolute reading is about 1.73x larger for an average
adult, so reading it as the indexed value could overstate renal failure. An
unlisted spelling leaves the field unknown rather than guessing.
"""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

#: The unit every canonical value is recorded in.
DEFAULT_UNIT = 'mL/min/1.73m2'

#: Stored code -> multiplier into mL/min/1.73 m2.
UNIT_FACTORS = {'mL/min/1.73m2': Decimal('1'), 'mL/s/1.73m2': Decimal('60')}

#: `PatientRecord.egfr_ml_min_173m2` is `DecimalField(max_digits=6,
#: decimal_places=1)`. Quantise with half-up, the rounding PostgreSQL's
#: ``numeric`` applies and the one the other canonical projections use, so the
#: in-memory value a derivation reads is the stored one.
CANONICAL_QUANTUM = Decimal('0.1')


def _key(value):
    """A unit spelling reduced to the form the table keys (dev's CRAB key)."""
    text = str(value or '').casefold().replace('µ', 'u').replace('μ', 'u')
    text = text.replace('²', '2')
    for character in (' ', '{', '}', '_', '^'):
        text = text.replace(character, '')
    return text


_SPELLINGS = {}
for _code, _label in (('mL/min/1.73m2', 'mL/min/1.73 m2'),
                      ('mL/s/1.73m2', 'mL/s/1.73 m2')):
    for _spelling in (_code, _label):
        _SPELLINGS[_key(_spelling)] = _code
# The UCUM spellings a cleaned unit concept carries, and the labels labs send.
_SPELLINGS.update({
    _key('mL/min/{1.73_m2}'): 'mL/min/1.73m2',
    _key('mL/s/{1.73_m2}'): 'mL/s/1.73m2',
    _key('mL/min/1.73 sq m'): 'mL/min/1.73m2',
})


def normalize_unit(value):
    """The stored code for a unit code or display label, or None if unknown."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return _SPELLINGS.get(_key(text))


def canonical_from_source(value, unit):
    """Return ``(recognised, canonical)`` for a reported eGFR value.

    A missing unit means the default, the unit every stored value is in. A
    unit this slice cannot convert (a plain ``mL/min``, an unreadable one) or a
    non-numeric value is not recognised: callers must not invent a number.
    """
    if value is None:
        return True, None
    code = normalize_unit(unit)
    if code is None and unit in (None, ''):
        code = DEFAULT_UNIT
    factor = UNIT_FACTORS.get(code or '')
    if factor is None:
        return False, None
    try:
        canonical = (Decimal(str(value)) * factor).quantize(
            CANONICAL_QUANTUM, rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        return False, None
    if not canonical.is_finite():
        return False, None
    return True, canonical
