"""Creatinine clearance units (#3423): mL/min, or mL/s converted.

``PatientRecord.creatinine_clearance_ml_min`` feeds CRAB's renal arm (< 40) and
the renal adequacy status. The lab projection used to copy ``value_as_number``
whatever its unit, so a normal 1.5 mL/s (90 mL/min) read as renal failure.

A clearance indexed to 1.73 m2 of body surface is **not** the stored scale: it
differs from the absolute clearance by the patient's own body surface, which
the row does not state. It is still a unit the reader knows, so that its text is
not overruled by a plain mL/min unit concept beside it. Any other unit leaves
the field unknown rather than guessing.
"""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

#: The unit every canonical value is recorded in.
DEFAULT_UNIT = 'mL/min'

#: Stored code -> multiplier into mL/min.
UNIT_FACTORS = {'mL/min': Decimal('1'), 'mL/s': Decimal('60')}

#: `PatientRecord.creatinine_clearance_ml_min` is `DecimalField(max_digits=6,
#: decimal_places=1)`; half-up is the rounding PostgreSQL's ``numeric`` applies.
CANONICAL_QUANTUM = Decimal('0.1')
CANONICAL_LIMIT = Decimal('99999.9')

#: A clearance per body surface: recognised, with no factor into mL/min.
INDEXED = 'indexed'

_SPELLINGS = {'ml/min': 'mL/min', 'cc/min': 'mL/min', 'ml/s': 'mL/s'}
_WORDS = {
    'per': '/', 'milliliter': 'ml', 'milliliters': 'ml', 'millilitre': 'ml',
    'millilitres': 'ml', 'mls': 'ml', 'mins': 'min', 'minute': 'min',
    'minutes': 'min', 'sec': 's', 'secs': 's', 'second': 's', 'seconds': 's',
}
_WORD = re.compile(r'[a-z]+')


def normalize_unit(value):
    """The code for a unit or label, ``INDEXED`` per 1.73 m2, None if unknown."""
    text = _WORD.sub(lambda word: _WORDS.get(word.group(), word.group()),
                     str(value or '').casefold())
    text = ''.join(text.split())
    if '1.73' in text:
        return INDEXED
    return _SPELLINGS.get(text)


def canonical_from_source(value, unit):
    """Return ``(recognised, canonical)`` for a reported clearance.

    A missing unit means the default. A unit this module cannot convert, a
    non-numeric value or one the column cannot hold is not recognised: callers
    must not invent a number.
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
    if not canonical.is_finite() or abs(canonical) > CANONICAL_LIMIT:
        return False, None
    return True, canonical
