"""
patient_record_service.py — Reusable service for deriving PatientRecord from OMOP tables.

Usage:
    from omop_core.services.patient_record_service import refresh_patient_record
    patient_info = refresh_patient_record(person)
"""

import contextlib
import contextvars
import copy
import dataclasses
import logging
import math
import re
import statistics
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import date, datetime, timedelta
from functools import lru_cache
from itertools import groupby
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, models, transaction
from django.db.models import DateTimeField, Q
from django.db.models.functions import Cast, Coalesce, Lower, Trim
from django.utils import timezone
from omop_core.models import (
    Person, PatientRecord, ConditionOccurrence, Concept, ConceptAncestor,
    Measurement, Observation, DrugExposure, Location, ProcedureOccurrence,
    Death, ConceptRelationship,
    PERSON_YEAR_PLACEHOLDERS, format_language_skills,
)
from omop_core.services.concept_cache import concept_by_id as _cc_by_id, concept_by_loinc as _cc_by_loinc
from omop_core.services.demographics import is_other_race
from omop_core.services.pk import LOCAL_CONCEPT_MIN_ID
from omop_core.services.mappings import (
    CONCEPT_DISEASE_FIRST_OCCURRENCE,
    CONCEPT_DRUG_EXPOSURE_FIELD,
    SUGGESTED_FIELD_CODES,
    WEARABLE_CONCEPT_CODE, WEARABLE_FIELD_CODES, WEARABLE_ARTIFACT_BOUNDS, WEARABLE_MIN_VALID_DAYS,
    WEARABLE_TYPE_CONCEPT_ID,
    WEARABLE_TREND_IMPROVING_PCT, WEARABLE_TREND_DECLINING_PCT,
)
from omop_core.services.source_vocabularies import (
    WEARABLE_DIRECT_DEVICE_VOCABULARIES, WEARABLE_HEALTH_STORE_VOCABULARIES,
    WEARABLE_ENERGY_GROUP, WEARABLE_SLEEP_GROUP, preferred_wearable_devices,
    WEARABLE_MIN_NIGHT_HOURS,
)
from omop_core.services.clinical_units import (
    BLOOD_COUNT_FIELDS,
    canonical_wbc_unit, flc_to_canonical, wbc_to_canonical, blood_count_projection,
    count_in_cells_per_ul, measurement_count_unit, unit_presence,
)
from omop_core.services.lot_regimens import (
    HEMONC_COMPONENT_RELATIONSHIP_IDS,
    get_regimen_concept_id,
    get_regimen_name,
    get_regimen_concept_id_by_name,
    normalize_drug_name,
    regimen_components,
)
from omop_core.services.hemoglobin_units import (
    CANONICAL_FIELD as HEMOGLOBIN_CANONICAL,
    DEFAULT_UNIT as HEMOGLOBIN_DEFAULT_UNIT,
    PAIR_FIELD as HEMOGLOBIN_PAIR,
    UNIT_FIELD as HEMOGLOBIN_UNIT,
    SOURCE_PAIRS as _SOURCE_PAIRS,
    canonical_from_pair as hemoglobin_canonical_from_pair,
    converted_from_pair as hemoglobin_converted_from_pair,
    canonical_in_range as hemoglobin_canonical_in_range,
    bound_from_pair as hemoglobin_bound_from_pair,
    IMPORT_MOLAR_UNIT as HEMOGLOBIN_MOLAR_UNIT,
    imported_pair as hemoglobin_imported_pair,
    normalize_import_unit as normalize_hemoglobin_import_unit,
    stored_pair_value as hemoglobin_stored_pair_value,
    same_number,
)
from omop_core.services.creatinine_units import (
    SOURCE_PAIRS as _CREATININE_SOURCE_PAIRS,
    CANONICAL_FIELD as CREATININE_CANONICAL,
    PAIR_FIELD as CREATININE_PAIR,
    UNIT_FIELD as CREATININE_UNIT,
    canonical_from_pair as creatinine_canonical_from_pair,
    converted_from_pair as creatinine_converted_from_pair,
    canonical_in_range as creatinine_canonical_in_range,
    normalize_unit as creatinine_normalize_unit,
    DEFAULT_UNIT as CREATININE_DEFAULT_UNIT,
)
from omop_core.services.blood_count_source_pairs import (
    PAIRS as _COUNT_SOURCE_PAIRS,
    canonical_from_source as count_canonical_from_source,
    source_fields as count_source_fields,
    source_from_canonical as count_source_from_canonical,
)
from omop_core.services import clearance_units, direct_bilirubin_units, egfr_units
from omop_core.services.receptor_status import (
    HER2 as _RECEPTOR_HER2,
    ER as _RECEPTOR_ER,
    PR as _RECEPTOR_PR,
    derive_tnbc_status as _derive_tnbc_status,
    derive_hr_status as _derive_hr_status,
    legacy_derive_hr_status as _legacy_derive_hr_status,
    normalize_receptor_status as _normalize_receptor_status,
)
from omop_core.services.receptor_status_legacy import (
    legacy_pre_contract_derive_hr_status as _legacy_pre_contract_derive_hr_status,
)
from omop_core.services.patient_record_revisions import write_record_revisions
from omop_core.services.source_pair_dates import (
    SOURCE_PAIR_CANONICALS as _SOURCE_PAIR_CANONICALS,
    entry_default_sources as _entry_default_pair_sources,
    forget_unedited_dates as _forget_unedited_pair_dates,
    fields_for as _source_pair_fields,
    stored_dates as _stored_pair_dates,
    superseded_sources as _superseded_pair_sources,
)
from omop_core.services.chemistry_units import (
    PAIRS as _CHEMISTRY_PAIRS,
    canonical_from_pair as chemistry_canonical_from_pair,
    converted_from_pair as chemistry_converted_from_pair,
    canonical_in_range as chemistry_canonical_in_range,
    bound_from_pair as chemistry_bound_from_pair,
    normalize_unit as normalize_chemistry_unit,
)

#: The canonical columns whose imports must be converted to the canonical unit
#: (#2318). The LOINC and display-name projections copy `value_as_number`, so an
#: SI-scale result would otherwise be stored at the wrong magnitude.
_CHEMISTRY_CANONICAL_FIELDS = frozenset(_CHEMISTRY_PAIRS)
#: The legacy concept-name path writes the source pair, not the canonical.
_CHEMISTRY_PAIR_CANONICAL = {
    spec['value']: canonical for canonical, spec in _CHEMISTRY_PAIRS.items()
}

#: Direct bilirubin is a source pair without a canonical column (#2318): the
#: pair is the stored fact and the unitless alias mirrors its mg/dL value.
_DIRECT_PAIR_FIELD = direct_bilirubin_units.PAIR_FIELD
_DIRECT_UNIT_FIELD = direct_bilirubin_units.UNIT_FIELD
_DIRECT_ALIAS_FIELD = direct_bilirubin_units.ALIAS_FIELD
_CHEMISTRY_SELECTED_FIELDS = _CHEMISTRY_CANONICAL_FIELDS | {_DIRECT_PAIR_FIELD}
#: The chronological import pass also owns hemoglobin's canonical/pair, because
#: a LOINC 718-7 result can arrive in g/L and must not be stored as g/dL, and
#: serum creatinine's, because 2160-0 arrives in umol/L as often as in mg/dL:
#: 80 umol/L (normal) was stored as 80 mg/dL (#2438).
_UNIT_PAIR_SELECTED_FIELDS = _CHEMISTRY_SELECTED_FIELDS | {
    HEMOGLOBIN_CANONICAL, CREATININE_CANONICAL,
}

#: Corrected calcium is reported by some labs and otherwise computed from the
#: total calcium and albumin of the SAME collection day. This is the only
#: fallback: a patient with total calcium but no albumin stays Unknown.
_CORRECTED_CALCIUM_FIELD = 'albumin_corrected_serum_calcium_mg_dl'
_CORRECTED_CALCIUM_PAIR = 'albumin_corrected_serum_calcium_level'
_SERUM_CALCIUM_FIELD = 'serum_calcium_mg_dl'
_IONIZED_CALCIUM_FIELD = 'ionized_calcium_mg_dl'
_ALBUMIN_FIELD = 'albumin_g_dl'
_MOLAR_CALCIUM_LOINC_CODES = frozenset({'1995-0', '29265-6'})
#: The moles/volume codes routed into a mass column that CRAB reads (#3423,
#: #2538): hemoglobin, total calcium, creatinine. A row under one of them that
#: states no unit is no evidence. The column's mass default would read 8.5
#: mmol/L hemoglobin as anemia, and a molar default would read a mass result
#: filed under the code (9.4 mg/dL calcium) as hypercalcaemia.
_UNIT_REQUIRED_LOINC_CODES = frozenset({'59260-0', '2000-8', '14682-9'})
_CLEARANCE_FIELD = 'creatinine_clearance_ml_min'
_EGFR_FIELD = 'egfr_ml_min_173m2'
#: The lab columns ``derive_meets_crab`` reads. For these (#3423):
#:
#: - the newest *stated* result, under any of the field's codes, owns the field.
#:   It is a number, or it is unreadable: a unit that cannot be shown, or a
#:   bound. Unreadable leaves the field unknown; an older number does not stand
#:   in for it. A row that states no result (a comment) owns nothing;
#: - within a day, a readable result comes before one in an unreadable unit;
#: - an approved additional concept (#3008) is read by the lab pass, which
#:   converts units, and never by the generic curated reader, which does not.
_CRAB_LAB_FIELDS = frozenset({
    HEMOGLOBIN_CANONICAL, _SERUM_CALCIUM_FIELD, CREATININE_CANONICAL,
    _CLEARANCE_FIELD, _EGFR_FIELD,
})
#: A comparison as an import words it, ``>5``: ``(comparator, number)``. It is all
#: that says so when no operator concept is loaded.
_TEXT_BOUND = re.compile(r'^\s*=?([<>\u2264\u2265])=?\s*(\.?[0-9][0-9.]*)')
#: A text that is a number and nothing else ("6.2", "=6,2", "6.2e0"), not "2nd
#: sample".
_TEXT_NUMBER = re.compile(r'^\s*(?:=\s*)?[+-]?[.,]?[0-9][0-9.,]*([eE][+-]?[0-9]+)?\s*$')
#: IMWG's filtration threshold, mL/min.
_CRAB_FILTRATION_FLOOR = Decimal('40')


def corrected_calcium_from_pair(total_mg_dl, albumin_g_dl):
    """Corrected calcium (mg/dL) = total + 0.8 * (4 - albumin), or None.

    Missing or non-finite inputs stay unknown: there is deliberately no
    fallback to uncorrected total calcium.
    """
    if total_mg_dl is None or albumin_g_dl is None:
        return None
    try:
        total = Decimal(str(total_mg_dl))
        albumin = Decimal(str(albumin_g_dl))
        if total <= 0 or albumin <= 0:
            return None
        corrected = total + Decimal('0.8') * (Decimal('4') - albumin)
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not corrected.is_finite():
        return None
    corrected = corrected.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
    if not chemistry_canonical_in_range(_CORRECTED_CALCIUM_FIELD, corrected):
        return None
    return corrected


def _unit_skip_reason(unit_code, recognised):
    """Why a unit-normalised projection skipped a row: unit, value or range.

    Names the cause, never the value or the source text (#2954). A missing unit
    code covers both a unit text that could not be read and one that conflicts
    with the row's unit concept; a value the converter does not recognise is
    different from one it recognises but finds outside the column's range.
    """
    if unit_code is None:
        return 'unusable_unit'
    if not recognised:
        return 'unusable_value'
    return 'out_of_range'


def _concept_unit_code(measurement):
    """The unit concept's code, 'unknown' for a dangling one, None for none.

    Concept 0 is OMOP's "No matching concept": the ETL's way of saying the row
    has no unit concept, not a unit. Reading its code blocked hemoglobin and
    the chemistry pairs on unitless rows that dev reads (#2418 review).
    """
    if not measurement.unit_concept_id:
        return None
    try:
        concept = measurement.unit_concept
    except ObjectDoesNotExist:
        # A referenced concept that is missing is still a named unit the
        # converter cannot read; it must block rather than default.
        return 'unknown'
    if concept is None:
        return 'unknown'
    return concept.concept_code or 'unknown'


def _names_unit_required_code(measurement) -> bool:
    """Whether the row was reported under a molar code with no default unit.

    Either identifier counts: where a curator aliases the code to the mass
    concept, the row carries that concept and only its source value still names
    the lab's own code.
    """
    if measurement.measurement_source_value in _UNIT_REQUIRED_LOINC_CODES:
        return True
    concept = (measurement.measurement_concept
               if measurement.measurement_concept_id else None)
    return getattr(concept, 'concept_code', None) in _UNIT_REQUIRED_LOINC_CODES


def _states_unreadable_result(measurement) -> bool:
    """A row with no usable number that still says a result exists.

    A plain number kept as text counts for the molar codes only: under a mass
    code the generic curated reader reads it, when no numeric row does.
    """
    if measurement.value_as_number is not None:
        return False
    if getattr(measurement, 'value_unproven', False):
        return True
    text = measurement.value_as_string or ''
    return _TEXT_BOUND.match(text) is not None or (
        _TEXT_NUMBER.match(text) is not None and _names_unit_required_code(measurement))


def _excludes_low_clearance(measurement) -> bool:
    """Whether a clearance states a lower bound that rules CRAB's < 40 out."""
    text = _TEXT_BOUND.match(measurement.value_as_string or '')
    comparator = _measurement_operator(measurement) or (text and text.group(1))
    if comparator not in ('>', '>=', '\u2265'):
        return False
    value = measurement.value_as_number
    if value is None and text is not None:
        value = text.group(2)
    _reported, unit_code = _resolve_reported_unit(
        measurement, clearance_units.normalize_unit, clearance_units.DEFAULT_UNIT,
        needs_proof=clearance_units.UNIT_FACTORS)
    factor = clearance_units.UNIT_FACTORS.get(unit_code)
    number = _decimal_or_none(value)
    if factor is None or number is None:
        return False
    # Unrounded: >39.98 is not >= 40.
    return number * factor >= _CRAB_FILTRATION_FLOOR


def _filtration_field(measurement, code_fields):
    """The filtration column a row answers, by its routed code or its name."""
    for field in (code_fields.get(_measurement_code(measurement), (None,))[0],
                  _SOURCE_VALUE_LAB_FIELDS.get(measurement.measurement_source_value)):
        if field in _FILTRATION_READERS:
            return field
    return None


def _pair_field(measurement, code_fields):
    """``(field, representation)`` for the unit-pair column a row answers.

    By its routed code, else its display name, else its historical concept name.
    """
    for field, representation in (
        (code_fields.get(_measurement_code(measurement), (None,))[0], 'coded'),
        (_SOURCE_VALUE_LAB_FIELDS.get(measurement.measurement_source_value), 'display'),
    ):
        if field in _UNIT_PAIR_SELECTED_FIELDS:
            return field, representation
    concept = measurement.measurement_concept
    name = ((concept.concept_name if concept else '') or '').casefold().strip()
    legacy = _LEGACY_LAB_CONCEPT_FIELDS.get(name)
    field = _CHEMISTRY_PAIR_CANONICAL.get(legacy)
    if field is None and legacy == HEMOGLOBIN_CANONICAL:
        field = HEMOGLOBIN_CANONICAL
    if field is None and legacy == CREATININE_PAIR:
        field = CREATININE_CANONICAL
    return field, 'legacy' if field is not None else None


def _crab_lab_field(measurement, code_fields):
    """The CRAB lab column a row answers, or None."""
    field = (_filtration_field(measurement, code_fields)
             or _pair_field(measurement, code_fields)[0])
    return field if field in _CRAB_LAB_FIELDS else None


def _uninformative_last_in_day(measurements, code_fields):
    """Newest-first rows, with each day's unreadable CRAB labs put last.

    A result in no unit its column is read in must not hide a usable one of
    the same day (#2482): a lab may report an absolute and an indexed clearance
    together. Between days it keeps its place, and so does a bound: ``<15`` is
    evidence, and a number beside it does not cancel it.
    """
    def uninformative(row):
        field = _crab_lab_field(row, code_fields)
        if field is None:
            return False
        if _operator_is_bounded(row):
            return False
        if row.value_as_number is None:
            return True
        if field in _FILTRATION_READERS:
            return _FILTRATION_READERS[field](row) is None
        return _CRAB_UNIT_READERS[field](row)[1] is None

    ordered = []
    for _day, group in groupby(measurements, key=lambda row: row.measurement_date):
        ordered.extend(sorted(group, key=uninformative))
    return ordered


def _resolve_reported_unit(measurement, normalize, default, needs_proof=()):
    """``(reported_unit, unit_code)`` for a lab row, preferring a readable unit.

    The source text wins when the converter reads it. A spelling it does not
    read ("gm/dL", a lab's local form) defers to the unit concept, where the
    ETL puts the cleaned UCUM unit (#2248): dropping a 13.2 g/dL hemoglobin
    because its text said "gm/dL" lost real results (#2418 regression review).
    With neither, the field's default unit applies, except under a code that
    has none (``_UNIT_REQUIRED_LOINC_CODES``); an unreadable or missing unit
    gives ``unit_code=None`` and the caller blocks the field.

    Text and a unit concept that name two units (mmol/L and mg/L) may mean the
    load converted the number and kept the text; the snapshot relates only units
    of one property. For a molar code, and for a unit in ``needs_proof``, the
    text is then believed only when the number as sent is the stored one: 8.1
    g/dL would otherwise be multiplied again into a normal 13.1 (#3423 review).
    """
    from omop_core.services.canonical_units import (
        is_known_unit, number_is_as_sent, unit_code,
    )
    text = (measurement.unit_source_value or '').strip()
    concept_unit = _concept_unit_code(measurement)
    if not text and concept_unit is None:
        return None, None if _names_unit_required_code(measurement) else default
    if text:
        # The lab's own spelling, then the UCUM unit it names ("gm/dL").
        code = normalize(text)
        if code is None:
            code = normalize(unit_code(text))
        molar = _names_unit_required_code(measurement)
        if (concept_unit is not None and (molar or code in needs_proof)
                and unit_code(concept_unit) != unit_code(text)
                and (code is None or normalize(concept_unit) != code)
                # As sent, the number is in the text's unit: the concept cannot
                # name it for a text that is unreadable ("mEq/L" calcium).
                and (code is None or not number_is_as_sent(measurement))):
            return text, None
        if code is not None or concept_unit is None:
            return text, code
        # Invariant: when the text names a unit promop knows, the snapshot
        # holds value_as_number in THAT unit (#2249 restores proven
        # conversions; a cross-property pair is left as sent). The concept then
        # does not describe the number, so a known text the converter cannot
        # read blocks the field: mg/L calcium is not mg/dL, umol/L hemoglobin
        # is not g/dL. Only a text promop cannot read at all defers to the
        # concept, where the ETL puts the cleaned UCUM unit (#2248).
        if unit_code(text) != unit_code(concept_unit) and is_known_unit(text):
            return text, None
    code = normalize(concept_unit)
    if code is None and text:
        # Neither is readable: keep the lab's own text as the reported unit.
        return text, None
    return concept_unit, code


def _clearance_canonical(measurement):
    """The clearance in mL/min, or None when the result cannot state it.

    `CrCl < 40` says CRAB's renal criterion may be met; read as 40 it would
    answer the arm negative (#3101 review). A unit that is not a clearance's
    leaves the field unknown rather than copying the raw number (#3423).
    """
    if _operator_is_bounded(measurement):
        return None
    _reported, unit_code = _resolve_reported_unit(
        measurement, clearance_units.normalize_unit, clearance_units.DEFAULT_UNIT,
        needs_proof=clearance_units.UNIT_FACTORS)
    recognised, canonical = clearance_units.canonical_from_source(
        measurement.value_as_number, unit_code)
    if unit_code is None or not recognised:
        return None
    return canonical


def _resolve_hemoglobin_unit(measurement):
    """``_resolve_reported_unit`` for hemoglobin, whose import may state mmol/L."""
    return _resolve_reported_unit(
        measurement, normalize_hemoglobin_import_unit, HEMOGLOBIN_DEFAULT_UNIT,
        needs_proof=(HEMOGLOBIN_MOLAR_UNIT,))


def _egfr_canonical(measurement):
    """The eGFR in mL/min/1.73 m2, or None when the result cannot state it.

    eGFR feeds fixed thresholds (CRAB's 40, renal adequacy's 30), so two rows
    are not a number in that unit: a comparison operator states a bound the
    threshold may not settle, and a unit this slice cannot convert (an
    unreadable one) must leave the field unknown rather than copy the raw
    number (#3101 review).
    """
    if _operator_is_bounded(measurement):
        return None
    _reported, unit_code = _resolve_reported_unit(
        measurement, egfr_units.normalize_unit, egfr_units.DEFAULT_UNIT)
    recognised, canonical = egfr_units.canonical_from_source(
        measurement.value_as_number, unit_code)
    if unit_code is None or not recognised:
        return None
    return canonical


#: The filtration columns, each with the reader that converts its unit.
_FILTRATION_READERS = {
    _EGFR_FIELD: _egfr_canonical,
    _CLEARANCE_FIELD: _clearance_canonical,
}

#: The other CRAB lab columns, each with the reader of its reported unit.
_CRAB_UNIT_READERS = {
    HEMOGLOBIN_CANONICAL: _resolve_hemoglobin_unit,
    CREATININE_CANONICAL: lambda measurement: _resolve_reported_unit(
        measurement, creatinine_normalize_unit, CREATININE_DEFAULT_UNIT),
    _SERUM_CALCIUM_FIELD: lambda measurement: _resolve_reported_unit(
        measurement,
        lambda unit: normalize_chemistry_unit(_SERUM_CALCIUM_FIELD, unit),
        _CHEMISTRY_PAIRS[_SERUM_CALCIUM_FIELD]['canonical_unit']),
}


#: The IMWG relative arms (#3101), per canonical field: the result is positive
#: when it is more than this delta below its own LLN (low) or above its own ULN
#: (high). Without a usable bound the fixed threshold decides and the relative
#: half is not asserted negative.
_CRAB_RELATIVE_LOW = {'hemoglobin_g_dl': Decimal('2')}
_CRAB_RELATIVE_HIGH = {'serum_calcium_mg_dl': Decimal('1')}
#: The source pairs whose unrounded conversion decides a CRAB threshold. Their
#: exact winning value is kept in crab_reference_bounds even when the pair
#: column's precision or the canonical column's rounding would lose it.
_CRAB_PAIR_FIELDS = {
    HEMOGLOBIN_CANONICAL: (HEMOGLOBIN_PAIR, HEMOGLOBIN_UNIT),
    CREATININE_CANONICAL: (CREATININE_PAIR, CREATININE_UNIT),
    'serum_calcium_mg_dl': (
        _CHEMISTRY_PAIRS['serum_calcium_mg_dl']['value'],
        _CHEMISTRY_PAIRS['serum_calcium_mg_dl']['unit'],
    ),
}
_CRAB_PAIR_TRIGGER_FIELDS = {
    field: canonical
    for canonical, fields in _CRAB_PAIR_FIELDS.items()
    for field in fields
}


def _crab_bound(field, raw, unit_code):
    """A reference bound in the field's canonical unit, keeping its precision.

    A bound is not stored in the value column, so the value converters' one
    decimal would lose a strict comparison (11.0 against an LLN of 13.04).
    """
    if raw is None:
        return None
    if field == HEMOGLOBIN_CANONICAL:
        recognised, bound = hemoglobin_bound_from_pair(
            *hemoglobin_imported_pair(raw, unit_code))
    else:
        recognised, bound = chemistry_bound_from_pair(field, raw, unit_code)
    return bound if recognised else None


def reference_range_in_unit(measurement, field, unit):
    """The row's ``(range_low, range_high)`` for a number about to be in *unit*.

    For a writer that replaces a result's number and unit in place: a range left
    in the old unit is compared with the new number (12.5 g/dL against an LLN of
    120 g/L is anemia, #3443). Call it before changing the row.

    Hemoglobin and calcium decide CRAB by their range, so a bound means after
    the edit what it meant to that reader before it; one whose unit it cannot
    read is None, and the fixed threshold decides alone. For any other lab the
    range moves between two units ``UNIT_GROUPS`` relates and is dropped between
    two it knows and does not (umol/L and mg/dL). It stays when promop does not
    know one of them: that is often one unit spelled two ways ("IU/L" and "U/L",
    "x10E3/uL" and "10*3/uL"), and the range is then right.
    """
    from omop_core.services.canonical_units import (
        convert_bound, is_known_unit, is_unproven, measurement_range_in_source_unit,
        measurement_stored_unit, unit_code, units_are_related, value_in_source_unit,
    )
    bounds = measurement.range_low, measurement.range_high
    if bounds == (None, None):
        return bounds
    if is_unproven(measurement):
        return None, None
    stored = measurement_stored_unit(measurement)
    if stored and unit and unit_code(stored) == unit_code(unit):
        return bounds
    if field not in _CRAB_RELATIVE_LOW and field not in _CRAB_RELATIVE_HIGH:
        if units_are_related(stored, unit):
            return tuple(convert_bound(bound, stored, unit) for bound in bounds)
        differ = is_known_unit(stored) and is_known_unit(unit)
        return (None, None) if differ else bounds
    # Read them as the CRAB reader does: same unit rules, same factors.
    read = copy.copy(measurement)
    read.range_low, read.range_high = measurement_range_in_source_unit(measurement)
    read.value_as_number = value_in_source_unit(measurement)
    old_code = _CRAB_UNIT_READERS[field](read)[1]
    new_code = _CRAB_UNIT_READERS[field](Measurement(unit_source_value=unit))[1]
    one = _crab_bound(field, 1, new_code) if new_code else None
    if not old_code or not one:
        return None, None

    def moved(bound):
        bound = _crab_bound(field, bound, old_code)
        return None if bound is None else convert_bound(bound / one, unit, unit)

    return moved(read.range_low), moved(read.range_high)


def _operator_is_bounded(measurement):
    """True when the row states a comparison other than exact equality.

    By its operator concept, else by its wording: an import that finds no
    operator concept loaded keeps the number and says ``>5`` in the text. Read
    here rather than decided by each import, which cannot tell what lab a local
    code or a display name will turn out to be (#3423 review).
    """
    operator = _measurement_operator(measurement)
    if operator is not None:
        return operator != '='
    return _TEXT_BOUND.match(getattr(measurement, 'value_as_string', None) or '') is not None


def replaced_result_columns(measurement, columns):
    """``columns`` to write on a result, with the bound of its old number gone.

    ``columns`` maps ``value_as_number`` and ``value_as_string`` to what the
    caller sent, where it sent them. A `>` was about the number it came with:
    left behind, it makes the reader take the correction for a bound and drop
    it. A client may send the stored text back unseen, so only a text it changed
    says anything about the new number; a bound stated there is kept, and its
    operator with it.
    """
    columns = dict(columns)
    stored = (measurement.value_as_string or '').strip()
    text = (columns.get('value_as_string') or '').strip()
    number = columns.get('value_as_number')
    new_number = number is not None and number != measurement.value_as_number
    new_text = 'value_as_string' in columns and text != stored
    stated = _TEXT_BOUND.match(text) if new_text else None
    if new_number and not new_text and _TEXT_BOUND.match(stored):
        columns['value_as_string'] = None
    if stated or (new_number and _operator_is_bounded(measurement)):
        columns['operator_concept'] = _stated_operator(stated)
    return columns


def _stated_operator(bound):
    """The operator concept a ``_TEXT_BOUND`` match names, None if not loaded."""
    if bound is None:
        return None
    symbol = {'\u2264': '<=', '\u2265': '>='}.get(bound.group(1), bound.group(1))
    if '=' in bound.group(0) and len(symbol) == 1:
        symbol += '='
    pk = next(key for key, value in _OPERATOR_SYMBOLS.items()
              if value == symbol and key.isdigit())
    return Concept.objects.filter(
        pk=pk, standard_concept='S', invalid_reason__isnull=True).first()


def _remember_crab_bounds(ranges_out, field, measurement, value, unit_code,
                          exact_value=None):
    """Keep the winning result's own reference bounds beside its exact value.

    Kept for the CRAB threshold inputs: the IMWG relative arms and creatinine.
    A row that states an inequality is not a result: its number is a bound, so
    the reference range is not paired with it. A bound the converter cannot
    read or that is negative is dropped, leaving that side unknown rather than
    a universal value. ``value`` is the stored canonical for backward
    compatibility when no unrounded converted value is supplied.
    """
    if ranges_out is None or value is None:
        return
    if (field not in _CRAB_RELATIVE_LOW
            and field not in _CRAB_RELATIVE_HIGH
            and field not in _CRAB_PAIR_FIELDS):
        return
    if _operator_is_bounded(measurement):
        return
    if field in _CRAB_RELATIVE_LOW or field in _CRAB_RELATIVE_HIGH:
        low = _crab_bound(field, measurement.range_low, unit_code)
        high = _crab_bound(field, measurement.range_high, unit_code)
    else:
        low = high = None
    ranges_out[field] = (
        Decimal(str(exact_value if exact_value is not None else value)),
        low,
        high,
    )


#: The columns of a declared source pair. They are one assertion, so a
#: canonical match in the default unit must not acknowledge them independently.
_SOURCE_PAIR_FIELDS = frozenset(
    field
    for pairs in (_SOURCE_PAIRS, _CREATININE_SOURCE_PAIRS)
    for fields in pairs.values()
    for field in fields
) | count_source_fields() | frozenset(
    field
    for spec in _CHEMISTRY_PAIRS.values()
    for field in (spec['value'], spec['unit'])
)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

logger = logging.getLogger(__name__)

# Concept 0 is seeded with this name; it must never leak into user-visible
# labels.  _get_disease_data already guards against it; the same guard must be
# applied everywhere a concept_name is surfaced (therapy labels, concomitant
# medications, etc.).  See #458.
_SENTINEL_CONCEPT_NAME = 'No matching concept'


def _usable_concept_name(concept) -> str | None:
    """Return the concept's name unless it is the unmapped sentinel (concept 0)."""
    if concept is None:
        return None
    name = concept.concept_name
    if not name or name == _SENTINEL_CONCEPT_NAME:
        return None
    return name

# Bump this whenever aggregation or computation logic changes in any section
# extractor or in _compute_derived_fields.  See DERIVATION_CHANGELOG.md.
DERIVATION_VERSION = 80

# Sentinels for "no projection provided this refresh". Direct callers of
# _compute_derived_fields (unit tests, legacy call sites) and recompute did not
# have a chance to attach the FLC pair/component, so they keep the old fallback.
_FLC_PAIR_UNSET = object()
_FLC_COMPONENT_UNSET = object()

# Therapy-line assertions the FHIR import stores as Measurement rows.
_THERAPY_INTENT_CODE = '104803-2'          # Therapeutic intent [Interpretation]
_DISCONTINUATION_REASON_CODE = '64882-4'   # Reason stopped [PhenX]

# These PatientRecord columns are projections of PersonLanguageSkill, never
# independent edits. Older PATCH requests could mark them as user-edited and
# preserve a value that disagreed with the source rows across refreshes.
DERIVED_LANGUAGE_FIELDS = frozenset({
    'languages_skills',
    'english_speak', 'english_read', 'english_write', 'english_understand',
    'spanish_speak', 'spanish_read', 'spanish_write', 'spanish_understand',
})

# Public ownership contract for API serializers and writers.  This is broader
# than ``_OMOP_DERIVED_FIELDS`` because a few Person/Location fields are
# populated by refresh but intentionally not cleared when their source is
# incomplete.  They are still OMOP-backed facts, not projection-owned values.
# The derived field list itself (reset before each refresh so deletions show)
# lives in omop_core/derived_fields.py, which the provisional models also read.
from omop_core.derived_fields import _OMOP_DERIVED_FIELDS
from omop_core.services.genomics_catalog import patient_fields as _genomic_patient_fields

#: Patient-stated answers that no OMOP fact may populate or replace (#5986).
#: They are in the descriptor registry for coverage, but an approved concept
#: mapping must not read a stored fact back into the answer on refresh.
RECORD_ONLY_ANSWER_FIELDS = frozenset({
    'hepatic_adequacy_status', 'haematological_adequacy_status',
    # cancerbot-org/cancerbot#5651: iwCLL is a patient-entered yes/no/unknown
    # answer, not an OMOP-derived verdict. No mapping may recreate it.
    'measurable_disease_iwcll',
})

# Populated by section extractors but not cleared before a refresh (mostly
# because they carry structured / negative findings). They nevertheless
# originate from OMOP facts and must not become writable projection exceptions
# merely because they are absent from the reset list.
EXTRACTOR_FILLED_NOT_CLEARED_FIELDS = frozenset({
    'autoimmune_cytopenias_refractory_to_steroids',
    'clonal_b_lymphocyte_count', 'clonal_bone_marrow_b_lymphocytes',
    'concomitant_medication_details',
    'first_line_outcome', 'second_line_outcome', 'later_outcome',
    'flipi_score_options', 'hepatitis_b_status', 'hepatitis_c_status',
    'hiv_status',
    'no_pre_existing_conditions', 'no_tobacco_use_status',
    'measurable_disease_imwg', 'measurable_disease_iwcll',
    'protein_expressions', 'richter_transformation', 'tobacco_use_details',
    'tp53_disruption',
})

# Clinical projection columns whose OMOP derivation is pending: no extractor
# fills them, so a stored value is whatever was entered or imported.
# API editability is determined by the write descriptor; this registry
# records derivation coverage. See field_concept_mapping_architecture.md and
# docs/patient-record-first-writes.md.
PENDING_DERIVATION_FIELDS = frozenset({
    'no_other_active_malignancies', 'preexisting_conditions', 'myeloma_type',
    'progression', 'condition_code_icd_10', 'condition_code_snomed_ct',
    # Current-diagnosis myeloma-related disorders (#5521). User-entered, never
    # derived: an imported historical occurrence must not become a current Yes.
    # They are listed here for descriptor coverage and projection, not in
    # _OMOP_DERIVED_FIELDS, because derivation must not clear an answer.
    'mgus', 'smoldering_multiple_myeloma', 'waldenstrom_macroglobulinemia',
    'igm_multiple_myeloma', 'al_amyloidosis', 'poems_syndrome',
    # A clinician's Lugano assessment. User-entered, never derived: there is
    # no PET/CT or marrow result to compute it from. Listed for descriptor
    # coverage (and because every concrete data column must be classified).
    'meets_lugano',
    # Breast tumor attributes (#2969). User-entered: a refresh never clears one
    # to re-derive it. A reviewed mapping (#3103) reads its facts back only
    # when a fact exists, and a per-site clear is that answer's explicit empty
    # set, so the record's value is changed only by data written for it.
    'breast_tumor_laterality', 'breast_tumor_location',
    # Sites of distant metastasis (#3069). User-entered like the breast
    # attributes: a reviewed per-answer set recipe reads its facts back.
    'distant_metastasis_sites',
    # Qualitative organ-function answers (#5986). User-entered, never derived:
    # imported labs must not become a Yes/No. Listed for descriptor coverage,
    # not in _OMOP_DERIVED_FIELDS, so a refresh cannot clear an answer.
    'hepatic_adequacy_status', 'haematological_adequacy_status',
    'supportive_therapies', 'supportive_therapy_date',
    'supportive_therapy_start_date', 'supportive_therapy_end_date',
    'supportive_therapy_intent', 'absolute_neutrophile_count_units',
    'red_blood_cell_count_units', 'serum_bilirubin_level_direct_units',
    'pulmonary_function_test_result',
    'no_pregnancy_or_lactation_status', 'pregnancy_test_result',
    # The two independent self-assessments behind the combined answer (#3065).
    # User-entered, never cleared by a refresh; an approved mapping reads their
    # facts back when one exists.
    'pregnancy_status', 'breastfeeding_status',
    'no_concomitant_medication_status', 'substance_use_details',
    'geographic_exposure_risk_details', 'no_active_infection_status',
    'concomitant_medication_date', 'planned_therapies', 'spleen_size',
    # How the cancer is managed now, how it is today, and the main care setting:
    # patient-described, written to PatientRecord until concepts are curated.
    'disease_management', 'disease_status', 'care_setting',
})

PATIENT_RECORD_OMOP_MAPPED_FIELDS = frozenset(_OMOP_DERIVED_FIELDS) | frozenset({
    # DOB precision is projected from Person's partial birth-date components,
    # alongside the date itself; neither is an unmapped clinical attribute.
    'date_of_birth', 'date_of_birth_precision', 'gender', 'race', 'race_other_detail',
    'ethnicity', 'languages_skills',
    'country', 'region', 'city', 'postal_code', 'latitude', 'longitude',
    # Flattened language capabilities (#827). Derived from PersonLanguageSkill
    # by _flatten_language_capabilities, so they are read-only over the API:
    # a PATCH would be silently overwritten by the next refresh.
    'english_speak', 'english_read', 'english_write', 'english_understand',
    'spanish_speak', 'spanish_read', 'spanish_write', 'spanish_understand',
}) | EXTRACTOR_FILLED_NOT_CLEARED_FIELDS | PENDING_DERIVATION_FIELDS


# LOINC code → (PatientRecord field name, coercion function)
#
# The checked-in inventory of lab fields the extractor derives from OMOP
# Measurement rows, and the seed for the curation tables: migration 0240 loads
# every field here as a FieldConceptMapping from field_curation_v1.json, 0285
# approves the alias codes as SourceCodeConceptMapping rows, 0327 approves what
# was still proposed, and 0432 attaches the molar codes as additional concepts.
# Routing at derivation time reads those tables (``resolve_lab_code_fields``);
# this table decides a field's codes only while the field has no approved,
# concept-resolved mapping -- a fresh install before Athena loads, or a test
# database built without migrations. The cast per
# field lives only here (``_LAB_FIELD_CASTS``).
_LOINC_LAB_FIELDS = {
    # CBC
    '718-7':   ('hemoglobin_g_dl',               float),
    '59260-0': ('hemoglobin_g_dl',               float),  # Hemoglobin [Moles/volume] in Blood
    '20570-8': ('hematocrit_percent',             float),
    '6690-2':  ('wbc_count_thousand_per_ul',      float),
    '789-8':   ('rbc_million_per_ul',             float),
    '777-3':   ('platelet_count_thousand_per_ul', float),
    '751-8':   ('anc_thousand_per_ul',            float),
    '731-0':   ('alc_thousand_per_ul',            float),
    '742-7':   ('amc_thousand_per_ul',            float),
    # Hematocrit — service default is 20570-8 (calculated); mCODE uses 4544-3 (automated count)
    '4544-3':  ('hematocrit_percent',             float),
    # CMP
    '17861-6': ('serum_calcium_mg_dl',            float),
    '49765-1': ('serum_calcium_mg_dl',            float),  # mCODE: Calcium in Blood
    '2000-8':  ('serum_calcium_mg_dl',            float),  # Calcium [Moles/volume] in Serum or Plasma
    '17863-2': ('ionized_calcium_mg_dl',          float),  # Calcium.ionized [Mass/volume] in Serum or Plasma
    '1995-0':  ('ionized_calcium_mg_dl',          float),  # Calcium.ionized [Moles/volume] in Serum or Plasma
    '46099-8': ('albumin_corrected_serum_calcium_mg_dl', float),  # Calcium corrected for albumin [Mass/volume] in Serum or Plasma
    '29265-6': ('albumin_corrected_serum_calcium_mg_dl', float),  # Calcium corrected for albumin [Moles/volume] in Serum or Plasma
    '2160-0':  ('serum_creatinine_mg_dl',         float),
    '38483-4': ('serum_creatinine_mg_dl',         float),  # mCODE: Creatinine in Blood
    '14682-9': ('serum_creatinine_mg_dl',         float),  # Creatinine [Moles/volume] in Serum or Plasma
    '2164-2':  ('creatinine_clearance_ml_min',    float),
    '62238-1': ('egfr_ml_min_173m2',              float),
    '33914-3': ('egfr_ml_min_173m2',              float),  # mCODE: eGFR CKD-EPI
    '3094-0':  ('bun_mg_dl',                      float),
    '6299-2':  ('bun_mg_dl',                      float),  # mCODE: BUN in Blood
    '2951-2':  ('sodium_meq_l',                   float),
    '2947-0':  ('sodium_meq_l',                   float),  # mCODE: Sodium in Blood
    '2823-3':  ('potassium_meq_l',                float),
    '6298-4':  ('potassium_meq_l',                float),  # mCODE: Potassium in Blood
    '2601-3':  ('magnesium_mg_dl',                float),
    # Glucose — service default is 2345-7 (Serum); mCODE uses 2339-0 (Blood)
    '2345-7':  ('glucose_mg_dl',                  int),
    '2339-0':  ('glucose_mg_dl',                  int),    # mCODE: Glucose in Blood
    # LFT / cardiac
    '1975-2':  ('bilirubin_total_mg_dl',          float),
    '1968-7':  ('serum_bilirubin_level_direct',  float),
    '1742-6':  ('alt_u_l',                        int),
    '1920-8':  ('ast_u_l',                        int),
    '6768-6':  ('alkaline_phosphatase_u_l',       int),
    '1751-7':  ('albumin_g_dl',                   float),
    '2885-2':  ('total_protein',                  float),
    '10839-9': ('troponin_ng_ml',                 float),
    '42637-9': ('bnp_pg_ml',                      int),
    '4548-4':  ('hba1c_percent',                  float),
    '2532-0':  ('ldh_u_l',                        int),
    # Coagulation and tumour-marker results are Measurements too.  Use their
    # exact LOINC identities; never infer an analyte from a display name.
    '6301-6':  ('inr',                            float),
    '5902-2':  ('pt_seconds',                     float),
    '3173-2':  ('ptt_seconds',                    float),
    '2039-6':  ('cea_ng_ml',                      float),
    '25390-6': ('ca19_9_u_ml',                    float),
    '2857-1':  ('psa_ng_ml',                      float),
    '2777-1':  ('phosphorus',                     float),
    # Cardiac / electrophysiology.  HRV here is the current SDNN reading;
    # the separate hrv_sdnn_avg_30d remains the wearable-window aggregate.
    '80404-7': ('heartrate_variability',          int),
    '8806-2':  ('ejection_fraction',              int),
    '8632-1':  ('qtcf_value',                     float),
    # Other markers
    '1952-1':  ('beta2_microglobulin',            float),
    '1988-5':  ('c_reactive_protein',             float),
    '30341-2': ('esr',                            int),
    # MM disease burden labs. Real-world data codes these several ways, so every
    # LOINC spelling is listed. The invented demo codes 33944-8 / 33945-5 that
    # used to sit here were retired by migration 0328; the MM generator now
    # emits 36916-5 / 33944-0. CAUTION: 36916-5 is kappa and 33944-0 is lambda.
    '51435-6': ('monoclonal_protein_serum',       float),  # M-protein band 1, SPEP
    '33358-3': ('monoclonal_protein_serum',       float),  # M-protein, SPEP (3046299)
    # 32730-5, the demo generator's old urine M-spike code, is not a LOINC code;
    # migration 0385 recoded its rows to 42482-0.
    '42482-0': ('monoclonal_protein_urine',       float),  # Approved FCM destination
    '36916-5': ('kappa_flc',                      Decimal),  # Kappa FLC, Serum (3034860)
    '80515-0': ('kappa_flc',                      Decimal),  # Kappa FLC by nephelometry
    '104544-2': ('kappa_flc',                     Decimal),  # Approved FCM destination
    '33944-0': ('lambda_flc',                     Decimal),  # Lambda FLC, Serum (3047169)
    '80516-8': ('lambda_flc',                     Decimal),  # Lambda FLC by nephelometry
    '48378-4': ('kappa_lambda_ratio',             Decimal),  # Kappa/lambda ratio (3053209)
    '80517-6': ('kappa_lambda_ratio',             Decimal),  # ratio by nephelometry
    '104546-7': ('kappa_lambda_ratio',            Decimal),  # ratio, newer LOINC
    # '26098-4' is "XR Ankle - left Views" in LOINC, so it used to project ankle
    # radiographs into clonal_plasma_cells. '11118-7' is the real marrow code.
    '11118-7': ('clonal_plasma_cells',            float),  # Plasma cells/100 cells in marrow (3003879)
    '93021-4': ('clonal_plasma_cells',            float),  # Approved FCM destination
}

# Every lab field the extractor can populate, and how each value is cast.
# Readers that need the field inventory use these; readers that need a code
# → field route use ``resolve_lab_code_fields`` / ``_lab_routing``.
LAB_FIELDS = frozenset(field for field, _ in _LOINC_LAB_FIELDS.values())
_LAB_FIELD_CASTS = {field: cast for field, cast in _LOINC_LAB_FIELDS.values()}

# Keyed by field name not by code, so a new LOINC spelling above feeds both the
# lab projection and the SLiM criteria.
_SLIM_FIELDS = frozenset({
    'clonal_plasma_cells', 'kappa_flc', 'lambda_flc', 'kappa_lambda_ratio',
})

# Projected in mg/L when the source unit says which unit it is in.
_FLC_FIELDS = frozenset({'kappa_flc', 'lambda_flc'})

# Legacy field aliases for deduplicated LOINC codes (issue #471).
#
# Before this fix, nine LOINC codes were each mapped by two or three
# PatientRecord fields in LAB_FIELD_TO_LOINC, causing write collisions and
# stale projections. The duplicates were removed; only the canonical
# unit-suffixed field survives in LAB_FIELD_TO_LOINC. During derivation the
# canonical value is copied to the legacy aliases so API consumers that read
# the old field names continue to work.
#
# canonical field           → [legacy aliases]
#
# Two canonicals carry more than one legacy alias. They must stay in a single
# entry each: this literal previously listed 'egfr_ml_min_173m2' and
# 'alkaline_phosphatase_u_l' twice, and Python kept only the last, so 'egfr' and
# 'alkaline_phosphatase' were cleared on every refresh and never repopulated.
# test_no_canonical_is_listed_twice guards the shape.
_LAB_FIELD_ALIASES = {
    'serum_calcium_mg_dl':    ['calcium_mg_dl', 'serum_calcium_level'],
    'ionized_calcium_mg_dl':  ['ionized_calcium_level'],
    'albumin_corrected_serum_calcium_mg_dl': ['albumin_corrected_serum_calcium_level'],
    'serum_creatinine_mg_dl': ['creatinine_mg_dl', 'serum_creatinine_level'],
    'egfr_ml_min_173m2':      ['egfr', 'estimated_glomerular_filtration_rate'],
    'bun_mg_dl':              ['blood_urea_nitrogen'],
    'sodium_meq_l':           ['serum_sodium'],
    'potassium_meq_l':        ['serum_potassium'],
    'magnesium_mg_dl':        ['magnesium'],
    'alkaline_phosphatase_u_l': ['alkaline_phosphatase', 'liver_enzyme_levels_alp'],
    'ldh_u_l':                ['ldh_level', 'ldh', 'lactate_dehydrogenase_level'],
    'hemoglobin_g_dl':       ['hemoglobin_level'],
    'albumin_g_dl':          ['albumin_level'],
    'bilirubin_total_mg_dl': ['serum_bilirubin_level_total'],
    'anc_thousand_per_ul':    ['absolute_neutrophile_count'],
    'alc_thousand_per_ul':    ['absolute_lymphocyte_count'],
    'platelet_count_thousand_per_ul': ['platelet_count'],
    'rbc_million_per_ul':     ['red_blood_cell_count'],
    'creatinine_clearance_ml_min': ['creatinine_clearance_rate'],
    'serum_bilirubin_level_direct': ['serum_bilirubin_level'],
    'ast_u_l': ['liver_enzyme_levels_ast'],
    'alt_u_l': ['liver_enzyme_levels_alt'],
}


def _lab_alias_value(canonical, value):
    if canonical in ('anc_thousand_per_ul', 'alc_thousand_per_ul'):
        return count_in_cells_per_ul(value)
    if canonical == 'platelet_count_thousand_per_ul':
        return count_source_from_canonical('platelet_count', value)
    return value


def _lab_alias_units(canonical, value):
    if canonical == 'anc_thousand_per_ul':
        return {'absolute_neutrophile_count_units': 'CELLS/UL' if value is not None else None}
    if canonical == 'platelet_count_thousand_per_ul':
        return {'platelet_count_units': 'CELLS/UL' if value is not None else None}
    if canonical == 'hemoglobin_g_dl':
        return {'hemoglobin_level_units': 'G/DL' if value is not None else None}
    if canonical == 'serum_creatinine_mg_dl':
        return {'serum_creatinine_level_units': 'MG/DL' if value is not None else None}
    chemistry = _CHEMISTRY_PAIRS.get(canonical)
    if chemistry is not None:
        return {chemistry['unit']: chemistry['canonical_unit'] if value is not None else None}
    return {}

# A FHIR Condition.stage summary is an asserted clinical fact, but the FHIR
# element does not require a LOINC coding. Keep its source identity explicit
# in OMOP Observation rather than writing the derived PatientRecord.stage
# field directly. A coded staging Observation remains preferred when present.
FHIR_CONDITION_STAGE_SOURCE_VALUE = 'FHIR-condition-stage'

# Source-value fallback map for environments where LOINC Concepts aren't loaded.
# Key  = measurement_source_value (as stored by the FHIR upload pipeline or PATCH write-through)
# Value = PatientRecord field name
_SOURCE_VALUE_LAB_FIELDS = {
    'Hemoglobin [Mass/volume] in Blood':          'hemoglobin_g_dl',
    'Hematocrit [Volume Fraction] of Blood':      'hematocrit_percent',
    'Leukocytes [#/volume] in Blood':             'wbc_count_thousand_per_ul',
    'Erythrocytes [#/volume] in Blood':           'rbc_million_per_ul',
    'Platelets [#/volume] in Blood':              'platelet_count_thousand_per_ul',
    'Neutrophils [#/volume] in Blood':            'anc_thousand_per_ul',
    'Lymphocytes [#/volume] in Blood':            'alc_thousand_per_ul',
    'Monocytes [#/volume] in Blood':              'amc_thousand_per_ul',
    'Calcium [Mass/volume] in Serum or Plasma':   'serum_calcium_mg_dl',
    'Calcium.ionized [Mass/volume] in Serum or Plasma': 'ionized_calcium_mg_dl',
    'Calcium [Mass/volume] corrected for albumin in Serum or Plasma': 'albumin_corrected_serum_calcium_mg_dl',
    # Short aliases used by the FHIR bundle generator
    'Serum Calcium':                              'serum_calcium_mg_dl',
    'Calcium':                                    'serum_calcium_mg_dl',
    'Ionized Calcium':                            'ionized_calcium_mg_dl',
    'Albumin-Corrected Serum Calcium':            'albumin_corrected_serum_calcium_mg_dl',
    'Creatinine [Mass/volume] in Serum or Plasma': 'serum_creatinine_mg_dl',
    'Serum Creatinine':                           'serum_creatinine_mg_dl',
    'Creatinine':                                 'serum_creatinine_mg_dl',
    'Creatinine Clearance':                       'creatinine_clearance_ml_min',
    'GFR/BSA pred CKD-EPI ArA':                  'egfr_ml_min_173m2',
    'Urea nitrogen [Mass/volume] in Serum or Plasma': 'bun_mg_dl',
    'Blood Urea Nitrogen':                        'bun_mg_dl',
    'Sodium [Moles/volume] in Serum or Plasma':   'sodium_meq_l',
    'Sodium':                                     'sodium_meq_l',
    'Potassium [Moles/volume] in Serum or Plasma': 'potassium_meq_l',
    'Potassium':                                  'potassium_meq_l',
    'Magnesium [Mass/volume] in Serum or Plasma': 'magnesium_mg_dl',
    'Magnesium':                                  'magnesium_mg_dl',
    'Bilirubin.total [Mass/volume] in Serum or Plasma': 'bilirubin_total_mg_dl',
    'Total Bilirubin':                            'bilirubin_total_mg_dl',
    'Bilirubin.direct [Mass/volume] in Serum or Plasma': 'serum_bilirubin_level_direct',
    'Direct Bilirubin':                           'serum_bilirubin_level_direct',
    'Alanine aminotransferase [Enzymatic activity/volum': 'alt_u_l',
    'ALT':                                        'alt_u_l',
    'Aspartate aminotransferase [Enzymatic activity/vol': 'ast_u_l',
    'AST':                                        'ast_u_l',
    'Alkaline phosphatase [Enzymatic activity/volume] i': 'alkaline_phosphatase_u_l',
    'Alkaline Phosphatase':                       'alkaline_phosphatase_u_l',
    'Albumin [Mass/volume] in Serum or Plasma':    'albumin_g_dl',
    'Albumin':                                     'albumin_g_dl',
    'Protein [Mass/volume] in Serum or Plasma':    'total_protein',
    'Troponin I.cardiac [Mass/volume] in Serum or Plasm': 'troponin_ng_ml',
    'BNP [Mass/volume] in Serum or Plasma':        'bnp_pg_ml',
    'Glucose [Mass/volume] in Serum or Plasma':    'glucose_mg_dl',
    'Glucose':                                     'glucose_mg_dl',
    'Hemoglobin A1c/Hemoglobin.total in Blood':    'hba1c_percent',
    'HbA1c':                                       'hba1c_percent',
    'Lactate dehydrogenase [Enzymatic activity/volume] ': 'ldh_u_l',
    'LDH':                                         'ldh_u_l',
    'Beta-2-Microglobulin [Mass/volume] in Serum or Pla': 'beta2_microglobulin',
    'C reactive protein [Mass/volume] in Serum or Plasm': 'c_reactive_protein',
    'Erythrocyte sedimentation rate':              'esr',
    # Short aliases used by the FHIR bundle generator
    'White blood cell count':                     'wbc_count_thousand_per_ul',
    'Red blood cell count':                       'rbc_million_per_ul',
    'Platelets':                                  'platelet_count_thousand_per_ul',
    'Absolute Neutrophil Count':                  'anc_thousand_per_ul',
    'Absolute Lymphocyte Count':                  'alc_thousand_per_ul',
    'Absolute Monocyte Count':                    'amc_thousand_per_ul',
    # MM-specific aliases (match display strings used by _mm_generator.py)
    'M-protein serum spike':                      'monoclonal_protein_serum',
    'M-protein urine 24h':                        'monoclonal_protein_urine',
    'Kappa free light chains':                    'kappa_flc',
    'Lambda free light chains':                   'lambda_flc',
    'Clonal plasma cells in bone marrow (%)':     'clonal_plasma_cells',
    'Free light chain ratio':                     'kappa_lambda_ratio',
}

# Display names the SLiM scan matches on, beside the routed LOINC codes.
_SLIM_SOURCE_NAMES = frozenset(
    name for name, field in _SOURCE_VALUE_LAB_FIELDS.items() if field in _SLIM_FIELDS
)

#: Concept names the blood-count selection also reads (#2282), beside the routed
#: codes and the display names. Shared with the survey witness (#3030).
BLOOD_COUNT_CONCEPT_NAMES = {
    'platelet count': 'platelet_count_thousand_per_ul',
    'absolute neutrophil count': 'anc_thousand_per_ul',
    'absolute lymphocyte count': 'alc_thousand_per_ul',
    'absolute monocyte count': 'amc_thousand_per_ul',
}


def _slim_match_values(code_fields: Mapping[str, tuple[str, Callable]]) -> frozenset[str]:
    """Codes and names that bound the SLiM query, from the resolved routing.

    Without a bound the criteria walk every Measurement a person owns, which on
    a bulk loaded patient is tens of thousands of rows.
    """
    return frozenset(
        [code for code, (field, _) in code_fields.items() if field in _SLIM_FIELDS]
    ) | _SLIM_SOURCE_NAMES


def resolve_lab_code_fields(
    measurements: Iterable | None = None,
) -> dict[str, tuple[str, Callable]]:
    """LOINC code → (PatientRecord lab field, cast) for lab derivation.

    The curation tables are the authority (#1796): an approved, concept-resolved
    FieldConceptMapping decides which code feeds each field in ``LAB_FIELDS``,
    and approved global SourceCodeConceptMapping LOINC aliases whose target is
    that mapping's concept add further codes for it, as do the mapping's
    approved additional LOINC concepts (#3008), whose rows keep their own
    concept. Those are read only for the columns in ``_CRAB_LAB_FIELDS``, whose
    readers take the unit from the row, and only when they are not limited to
    one source's spelling, which a code cannot express. ``_LOINC_LAB_FIELDS``
    supplies a field only while it has no such mapping: a fresh install before
    Athena loads (migration 0240 seeds the rows with no concept), or a test
    database built without migrations.

    With ``measurements`` given, the tables are not queried for a person
    without a LOINC-coded Measurement that states a number, so unrelated ones do not
    raise the full-refresh query budget (#541); the table alone answers.
    """
    code_fields = dict(_LOINC_LAB_FIELDS)
    if measurements is not None and not any(
        (m.value_as_number is not None or _states_unreadable_result(m)) and (
            getattr(m.measurement_concept, 'vocabulary_id', None) == 'LOINC'
            or bool(_LOINC_CODE_RE.fullmatch(m.measurement_source_value or ''))
        ) for m in measurements
    ):
        return code_fields
    from django.contrib.postgres.expressions import ArraySubquery
    from omop_core.models import (
        FieldConceptMapping, FieldConceptMappingConcept, SourceCodeConceptMapping,
    )
    # A row's own concept_code column may be blank; the concept's code is the
    # same thing and is never blank, so the field cannot silently route nothing.
    approved = [
        (field, code or concept_code, concept_id, extra_codes)
        for field, code, concept_id, concept_code, extra_codes
        in FieldConceptMapping.objects.filter(
            field_name__in=LAB_FIELDS,
            status='approved', vocabulary_id='LOINC', omop_table__iexact='measurement',
            concept_id__isnull=False,
        ).annotate(extra_codes=ArraySubquery(
            FieldConceptMappingConcept.objects.filter(
                Q(source_value='') | Q(source_value=models.F('concept__concept_code')),
                mapping=models.OuterRef('pk'), status='approved',
                concept__vocabulary_id='LOINC',
            ).values('concept__concept_code')
        )).values_list('field_name', 'concept_code', 'concept_id',
                       'concept__concept_code', 'extra_codes')
    ]
    if not approved:
        return code_fields
    mapped = {field for field, _, _, _ in approved}
    code_fields = {code: entry for code, entry in code_fields.items()
                   if entry[0] not in mapped}
    field_by_target = {concept_id: field for field, _, concept_id, _ in approved}
    # Every routed field is in LAB_FIELDS, so its cast is in the table.
    for field, code, _, _ in approved:
        code_fields[code] = (field, _LAB_FIELD_CASTS[field])
    for code, target_id in SourceCodeConceptMapping.objects.filter(
        organization_id=None, source_vocabulary_id='LOINC',
        status='approved', omop_table__iexact='measurement',
        target_concept_id__in=field_by_target,
    ).values_list('source_code', 'target_concept_id'):
        field = field_by_target[target_id]
        code_fields[code] = (field, _LAB_FIELD_CASTS[field])
    for field, _, _, extra_codes in approved:
        for code in extra_codes if field in _CRAB_LAB_FIELDS else ():
            # A primary code or an alias already names its own field.
            code_fields.setdefault(code, (field, _LAB_FIELD_CASTS[field]))
    return code_fields


def _lab_routing(snapshot: 'OmopSnapshot') -> dict[str, tuple[str, Callable]]:
    """``resolve_lab_code_fields`` for a snapshot, resolved once per refresh.

    Memoized on the snapshot so the lab, MM and blood-count readers of one
    refresh share the two curation queries; never cached process-wide.
    """
    cache = getattr(snapshot, 'lab_routing_cache', None)
    if cache is None:
        return resolve_lab_code_fields(snapshot.measurements)
    if 'code_fields' not in cache:
        cache['code_fields'] = resolve_lab_code_fields(snapshot.measurements)
    return cache['code_fields']

# Historic, non-LOINC test names for the old paired lab fields. This fallback
# must be an explicit allowlist: substring matching turns distinct analytes
# (for example direct bilirubin, creatinine clearance, and HbA1c) into a
# different clinical value. New fields use _LOINC_LAB_FIELDS instead.
_LEGACY_LAB_CONCEPT_FIELDS = {
    # Old uncoded Hemoglobin facts still feed the canonical field, so its
    # compatibility alias cannot become blank on refresh.
    'hemoglobin': 'hemoglobin_g_dl',
    'hemoglobin measurement': 'hemoglobin_g_dl',
    'platelet count': 'platelet_count',
    'creatinine': 'serum_creatinine_level',
    'creatinine in serum': 'serum_creatinine_level',
    'calcium': 'serum_calcium_level',
    'calcium ionized': 'ionized_calcium_level',
    'ionized calcium': 'ionized_calcium_level',
    'calcium corrected for albumin': 'albumin_corrected_serum_calcium_level',
    'albumin corrected calcium': 'albumin_corrected_serum_calcium_level',
    'bilirubin total': 'serum_bilirubin_level_total',
    'bilirubin.total [mass/volume] in serum or plasma': 'serum_bilirubin_level_total',
    'albumin': 'albumin_level',
}


#: The legacy column and unit column a blood count's canonical value also fills.
_COUNT_SIBLING_FIELDS = {
    spec['canonical']: frozenset(
        {source} | ({spec['unit_field']} if spec.get('unit_field') else set()))
    for source, spec in _COUNT_SOURCE_PAIRS.items()
}

#: The legacy column one stored result fills beside the field its code routes
#: to, where no alias table names the relation (the WBC projections write both,
#: #3030). Only the paths that fill it add it, not every routed WBC row.
_LEGACY_RESULT_SIBLINGS = {
    'wbc_count_thousand_per_ul': frozenset({
        'white_blood_cell_count', 'white_blood_cell_count_units'}),
}
_SIBLING_CANONICAL = {
    sibling: canonical
    for canonical, siblings in _LEGACY_RESULT_SIBLINGS.items()
    for sibling in siblings
}

#: A pair's value and unit columns, and the count columns with no alias entry,
#: mapped back to the canonical field they are read with, so a patch naming one
#: of them alone still finds the reader's row (#3030).
_COLUMN_CANONICAL: dict[str, str] = dict(_SIBLING_CANONICAL)
for _canonical, _spec in _CHEMISTRY_PAIRS.items():
    _COLUMN_CANONICAL[_spec['value']] = _canonical
    _COLUMN_CANONICAL[_spec['unit']] = _canonical
_COLUMN_CANONICAL[HEMOGLOBIN_UNIT] = HEMOGLOBIN_CANONICAL
_COLUMN_CANONICAL[CREATININE_UNIT] = CREATININE_CANONICAL
_COLUMN_CANONICAL[_DIRECT_UNIT_FIELD] = _DIRECT_PAIR_FIELD
for _canonical, _siblings in _COUNT_SIBLING_FIELDS.items():
    for _sibling in _siblings:
        _COLUMN_CANONICAL.setdefault(_sibling, _canonical)

#: QTcF is read twice: the lab pass writes it from its routed code or alias, and
#: ``_get_cll_data`` then overwrites it from a numeric row at this concept code,
#: whatever the alias row's date (#3030).
_QTcF_CONCEPT_CODE = '8632-1'

#: Fields a ``_get_cll_data`` measurement read answers by concept code alone
#: (#3030): the reader keys on ``snapshot.meas_by_code``, so an alias or a source
#: value is not read for them. QTcF is additionally written by the lab pass and
#: overridden by this read when a row at the code exists.
_CONCEPT_CODE_LAB_FIELDS = {
    _QTcF_CONCEPT_CODE: 'qtcf_value',
    '48094-6': 'serum_beta2_microglobulin_level',
}


@lru_cache(maxsize=None)
def _lab_field_family(field: str) -> frozenset[str]:
    """Every PatientRecord lab column one stored result of *field* answers.

    A quantified result fills the value its code routes to and the legacy or
    pair columns the reader writes from the same row (a pair's value and unit,
    a count's cells/µL column). The survey witness asks by column, so a row has
    to match its whole family (#3030).
    """
    canonical = next((name for name, aliases in _LAB_FIELD_ALIASES.items()
                      if field == name or field in aliases), field)
    family = {field, canonical}
    family.update(_LAB_FIELD_ALIASES.get(canonical, ()))
    family.update(_COUNT_SIBLING_FIELDS.get(canonical, ()))
    pair = _CHEMISTRY_PAIRS.get(canonical)
    if pair is not None:
        family.update({pair['value'], pair['unit']})
    if canonical == HEMOGLOBIN_CANONICAL:
        family.update({HEMOGLOBIN_PAIR, HEMOGLOBIN_UNIT})
    elif canonical == CREATININE_CANONICAL:
        family.update({CREATININE_PAIR, CREATININE_UNIT})
    elif canonical == _DIRECT_PAIR_FIELD:
        family.update({_DIRECT_UNIT_FIELD, _DIRECT_ALIAS_FIELD})
    return frozenset(family)


def _lab_witness_family(field: str) -> frozenset[str]:
    """The columns asked about when a patch names *field*, canonicalised.

    A legacy WBC column has no alias entry of its own; it follows the field its
    code routes to, so a patch naming it looks up the same rows (#3030).
    """
    canonical = _COLUMN_CANONICAL.get(field, field)
    return _lab_field_family(canonical) | {field}


def _lab_witness_fields() -> frozenset[str]:
    """Every PatientRecord column a lab reader can answer (#3030)."""
    fields = set(LAB_FIELDS)
    fields.update(_SOURCE_VALUE_LAB_FIELDS.values())
    fields.update(_LEGACY_LAB_CONCEPT_FIELDS.values())
    fields.update(BLOOD_COUNT_CONCEPT_NAMES.values())
    fields.update(_LEGACY_RESULT_SIBLINGS['wbc_count_thousand_per_ul'])
    fields.update(_CONCEPT_CODE_LAB_FIELDS.values())
    family: set[str] = set()
    for field in fields:
        family.update(_lab_witness_family(field))
    return frozenset(family)


_LAB_WITNESS_FIELDS = _lab_witness_fields()

#: The columns the count, FLC and pair readers own; the generic passes skip them
#: (``_get_laboratory_data`` skips the same sets).
_SPECIAL_LAB_FIELDS = (frozenset(BLOOD_COUNT_FIELDS) | frozenset(_FLC_FIELDS)
                       | frozenset(_UNIT_PAIR_SELECTED_FIELDS))


def _legacy_pair_field(legacy: str | None) -> str | None:
    """The pair field a historical concept name feeds, as the pair pass maps it."""
    if legacy is None:
        return None
    if legacy in _UNIT_PAIR_SELECTED_FIELDS:
        return legacy
    canonical = _CHEMISTRY_PAIR_CANONICAL.get(legacy)
    if canonical is not None:
        return canonical
    if legacy == HEMOGLOBIN_CANONICAL:
        return HEMOGLOBIN_CANONICAL
    if legacy == CREATININE_PAIR:
        return CREATININE_CANONICAL
    return None


def _lab_fields_for_measurement(
    measurement: Measurement,
    code_fields: Mapping[str, tuple[str, Callable]] | None = None,
) -> frozenset[str]:
    """The PatientRecord lab columns one stored Measurement decides.

    Each reader has its own precedence, and the witness applies it per row
    rather than taking every identifier the row carries (#3030): the count
    selection reads its code, else its display name, else its concept name
    (and takes a row without a number as an explicit unknown); the FLC and
    pair readers read the code and fall back to the display name; the generic
    passes read the routed code, the display name and the historical concept
    name, and skip the columns the special readers own. A stored row can still
    feed more than one of those passes.
    """
    if code_fields is None:
        code_fields = resolve_lab_code_fields()
    numeric = measurement.value_as_number is not None
    code = _measurement_code(measurement)
    routed = code_fields.get(code, (None,))[0]
    display = _SOURCE_VALUE_LAB_FIELDS.get(measurement.measurement_source_value)
    concept = measurement.measurement_concept if measurement.measurement_concept_id else None
    name = (getattr(concept, 'concept_name', '') or '').casefold().strip()
    legacy = _LEGACY_LAB_CONCEPT_FIELDS.get(name)
    fields: set[str] = set()

    def take(field: str) -> None:
        fields.update(_lab_field_family(field))

    count_field = next((field for field in (routed, display,
                                            BLOOD_COUNT_CONCEPT_NAMES.get(name))
                        if field in BLOOD_COUNT_FIELDS), None)
    if count_field is not None:
        take(count_field)
    if numeric:
        flc_field = next((field for field in (routed, display)
                          if field in _FLC_FIELDS), None)
        if flc_field is not None:
            take(flc_field)
        pair_field = next((field for field in (routed, display)
                           if field in _UNIT_PAIR_SELECTED_FIELDS), None)
        if pair_field is None:
            pair_field = _legacy_pair_field(legacy)
        if pair_field is not None:
            take(pair_field)
        if routed is not None and routed not in _SPECIAL_LAB_FIELDS:
            take(routed)
        if display is not None and display not in _SPECIAL_LAB_FIELDS:
            take(display)
        if (legacy is not None and legacy not in _SPECIAL_LAB_FIELDS
                and _legacy_pair_field(legacy) is None
                and name not in BLOOD_COUNT_CONCEPT_NAMES):
            take(legacy)
    elif _states_unreadable_result(measurement):
        crab_field = _crab_lab_field(measurement, code_fields)
        if crab_field is not None:
            take(crab_field)
    if (numeric and getattr(concept, 'concept_code', None)
            in _CONCEPT_CODE_LAB_FIELDS):
        fields.add(_CONCEPT_CODE_LAB_FIELDS[getattr(concept, 'concept_code')])
    if 'wbc_count_thousand_per_ul' in fields and measurement.value_as_number is not None:
        # The legacy whole-blood-count columns are written only where the WBC
        # selection actually converts: the coded 6690-2 path, or a display-name
        # row the coded pass did not claim. An unusable unit writes neither.
        converted = None
        if code == '6690-2':
            converted = wbc_to_canonical(measurement.value_as_number,
                                         measurement_count_unit(measurement))
        elif display == 'wbc_count_thousand_per_ul' and routed != 'wbc_count_thousand_per_ul':
            unit = (measurement.unit_source_value or '').strip()
            converted = (float(measurement.value_as_number) if not unit
                         else wbc_to_canonical(measurement.value_as_number, unit))
        if converted is not None:
            fields.update(_LEGACY_RESULT_SIBLINGS['wbc_count_thousand_per_ul'])
    return frozenset(fields)


def _lab_candidate_filter(code_fields: Mapping[str, tuple[str, Callable]],
                          wanted: set[str]):
    """A ``Q`` selecting the Measurements that could answer *wanted* (#3030).

    The walk is bounded to the test identities of the fields asked about — the
    routed codes, display names, historical and count names, and the concept
    codes ``_get_cll_data`` re-reads — instead of every Measurement the patient
    owns. A clear marker and the rows it hides share their test's identity, so
    they stay in the set.
    """
    family: set[str] = set()
    for field in wanted:
        family.update(_lab_witness_family(field))
    codes = {code for code, (field, _) in code_fields.items() if field in family}
    names = {name for name, field in _SOURCE_VALUE_LAB_FIELDS.items() if field in family}
    concept_names = {
        name for name, field in list(_LEGACY_LAB_CONCEPT_FIELDS.items())
        + list(BLOOD_COUNT_CONCEPT_NAMES.items())
        if field in family
    }
    for concept_code, field in _CONCEPT_CODE_LAB_FIELDS.items():
        if field in family:
            codes.add(concept_code)
    candidates = Q(pk__in=[])
    if codes:
        candidates |= Q(measurement_concept__concept_code__in=codes)
        # A row whose concept is not resolved keeps the code as its source
        # value, which is the effective code ``_measurement_code`` reads.
        candidates |= Q(measurement_source_value__in=codes)
    if names:
        candidates |= Q(measurement_source_value__in=names)
    if concept_names:
        # The readers casefold and strip the concept name; the caller annotates
        # the same key so a trailing space does not hide a row.
        candidates |= Q(concept_name_key__in=concept_names)
    return candidates


def selected_lab_measurements(
    person: Person, fields: Iterable[str] | None = None,
) -> dict[str, Measurement]:
    """The stored Measurement that decides each lab field, as its reader selects it.

    One walk, newest first (clinical date, then row id), over the person's real
    Measurements that can answer the fields asked about, with the same two
    readings derivation gives them: the unit proof of
    ``_read_values_in_source_units`` (#2249, a value that cannot be shown is not
    read, nor are the older results of its test; for a CRAB lab its row still
    owns the field, #3423) and the cleared-history rows of
    ``without_cleared_history``. The first row that can answer a field decides
    it — the readers' own selection, not a second list of codes (#3030):
    each reader's precedence (see ``_lab_fields_for_measurement``) is applied per
    row.

    A row the reader selects but cannot convert still decides its field: the
    record then shows an explicit unknown (a count or a pair) or the lab's own
    number (an FLC), and an older answer must not be written back over it. QTcF
    follows ``_get_cll_data``: a numeric row at its concept code decides it
    after the lab pass, whatever the alias row's date; with none, the lab pass's
    routed or alias row stands.

    *fields* narrows the walk to the columns asked about; a request naming no
    lab column queries nothing. Returns ``{field: Measurement}`` (the row's date
    and datetime are the witness).
    """
    from omop_core.services.omop_projection import without_cleared_history

    wanted = (set(fields) & _LAB_WITNESS_FIELDS if fields is not None
              else set(_LAB_WITNESS_FIELDS))
    if not wanted:
        return {}
    # The routing is the reader's (``_lab_routing``): the curated tables answer
    # only for a person who has a numeric LOINC-shaped result at all, so the
    # same existence question is asked here rather than always loading them.
    # It is asked of the stored numbers; derivation asks it of the snapshot,
    # which the unit proof and a clear may have emptied. A patient whose every
    # numeric LOINC result is removed is the one case the two can disagree.
    loinc_rows = (Measurement.objects
                  .filter(person=person, is_erroneous=False, confidence__isnull=True)
                  .filter(Q(measurement_concept__vocabulary_id='LOINC')
                          | Q(measurement_source_value__regex=LOINC_CODE_PATTERN)))
    loinc_row = (loinc_rows.filter(value_as_number__isnull=False)
                 .only('measurement_id', 'value_as_number', 'measurement_source_value')
                 .first())
    code_fields = resolve_lab_code_fields(
        [loinc_row] if loinc_row else
        loinc_rows.filter(Q(value_as_string__regex=_TEXT_BOUND.pattern)
                          | Q(value_as_string__regex=_TEXT_NUMBER.pattern))
        .select_related('measurement_concept'))
    rows = list(Measurement.objects
                .annotate(concept_name_key=Lower(Trim(
                    'measurement_concept__concept_name')))
                .filter(_lab_candidate_filter(code_fields, wanted),
                        person=person, is_erroneous=False, confidence__isnull=True)
                .select_related('measurement_concept', 'unit_concept',
                                'operator_concept')
                .order_by('-measurement_date', '-measurement_id'))
    # The unit proof removes a whole test, not one row, so the rows sharing a
    # candidate's concept or source value come with it: a newer number the proof
    # cannot place must still block the test's older rows, as it does in
    # derivation (#3030 review).
    test_concepts = {row.measurement_concept_id for row in rows
                     if row.measurement_concept_id}
    test_sources = {row.measurement_source_value for row in rows
                    if row.measurement_source_value}
    if test_concepts or test_sources:
        rows = list(Measurement.objects
                    .filter(Q(measurement_concept_id__in=test_concepts)
                            | Q(measurement_source_value__in=test_sources),
                            person=person, is_erroneous=False,
                            confidence__isnull=True)
                    .select_related('measurement_concept', 'unit_concept',
                                    'operator_concept')
                    .order_by('-measurement_date', '-measurement_id'))
    _read_values_in_source_units(person, rows)
    rows = _uninformative_last_in_day(
        without_cleared_history(rows, 'measurement'), code_fields)
    selected: dict[str, Measurement] = {}
    routed_qtcf = None
    concept_qtcf = None
    for row in rows:
        fields_for_row = _lab_fields_for_measurement(row, code_fields)
        for field in fields_for_row:
            if field in wanted and field not in selected:
                selected[field] = row
        concept = row.measurement_concept if row.measurement_concept_id else None
        if (getattr(concept, 'concept_code', None) == _QTcF_CONCEPT_CODE
                and row.value_as_number is not None):
            concept_qtcf = concept_qtcf or row
        elif 'qtcf_value' in fields_for_row and routed_qtcf is None:
            routed_qtcf = row
    if 'qtcf_value' in wanted:
        # `_get_cll_data` runs after the lab pass and wins whenever it finds a
        # row at the concept code, whatever the alias row's date.
        if concept_qtcf is not None:
            selected['qtcf_value'] = concept_qtcf
        elif routed_qtcf is not None:
            selected['qtcf_value'] = routed_qtcf
    return selected


_BEHAVIOR_MEASUREMENT_FIELDS = {
    '72166-2': ('smoking_status', str),
    '63640-7': ('pack_years', float),
    '74013-4': ('alcohol_use', str),
    '44940-5': ('drinks_per_week', int),  # Alcoholic drinks per week - Reported
    '68516-4': ('exercise_frequency', str),
    '89555-7': ('exercise_minutes_per_week', int),
    '88365-2': ('diet_type', str),
    '93832-4': ('sleep_hours_per_night', float),
    '93831-6': ('sleep_quality', str),
    '73985-4': ('stress_level', str),
    '93033-9': ('social_support', str),
    '74165-2': ('employment_status', str),
    '82589-3': ('education_level', str),
    '45404-1': ('marital_status', str),
    '76513-1': ('insurance_type', str),
    '63512-8': ('number_of_dependents', int),
    '63586-2': ('annual_household_income', int),  # total family income, last year [PhenX]
}


# #505 assertion registry.  The importer represents FHIR Observation answers
# as OMOP Measurement rows; native OMOP producers may use Observation instead.
# The registry intentionally accepts only these reviewed LOINC questions.  A
# missing row is unknown, and an arbitrary string or concept-name match cannot
# accidentally turn into a clinical assertion.
#
# (PatientRecord field, value kind).  ``inverse_boolean`` is for questions
# whose answer describes the *presence* of a risk whereas the projection says
# ``no_*``.
_ASSERTION_FIELDS = {
    '2106-3': ('pregnancy_test_result_value', 'string'),
    # 8659-8 was a spelling no LOINC release contains; migration 0385 recoded
    # its rows. contraceptive_use follows its approved mapping (SNOMED 13197004
    # "Uses contraception").
    '13197004': ('contraceptive_use', 'boolean'),
    '74014-2': ('caregiver_availability_status', 'boolean'),
    '82593-5': ('no_geographic_exposure_risk', 'inverse_boolean'),
    # Lifestyle and self-assessment answers (#3070, cancerbot#5925). The three
    # LOINC codes this registry used before (75985-6, 75618-3, 74204-0) are not
    # in the vocabulary, so no reviewed mapping could point at them; the SME
    # decision replaced them with these concepts. They stay below as read-only
    # legacy aliases: a fact an import wrote with one of those source values
    # still answers the field, while the editor can only write the new concept.
    #
    # `consent_capability` asks whether the patient can consent, and SNOMED
    # 4231836 (Self consent) says consent is the patient's own: a Yes answers
    # the question directly, a No says consent is not self-given. Only a value
    # a patient actually answered is written (CB migrates an answered False),
    # so the fact never invents a refusal for someone who was never asked.
    '405627000': ('consent_capability', 'boolean'),
    # The stored columns are the negations; each fact carries the presence
    # answer the concept names, hence `inverse_boolean`.
    '74732009': ('no_mental_health_disorder_status', 'inverse_boolean'),
    '424848002': ('no_substance_use_status', 'inverse_boolean'),
    '110483000': ('no_tobacco_use_status', 'inverse_boolean'),
    # Locally minted (#3070, migration 0410): no standard concept asserts
    # "takes concomitant medication" as a Yes/No answer. The drug-name text
    # field (LOINC 52418-1) cannot be derived from a bare Yes, so it keeps its
    # own mapping and this one answers the presence question.
    'hko:concomitant-medication': ('no_concomitant_medication_status', 'inverse_boolean'),
    # Legacy read aliases (#5925): invalid LOINC codes, kept so a fact an
    # import wrote under one is still read instead of silently dropped.
    '75985-6': ('consent_capability', 'boolean'),
    '75618-3': ('no_mental_health_disorder_status', 'inverse_boolean'),
    '74204-0': ('no_substance_use_status', 'inverse_boolean'),
    # What migration 0385 (dev) recoded those rows to, before the reviewed
    # concepts above were chosen: read, never written.
    'hko:consent-capability': ('consent_capability', 'boolean'),
    '45420-7': ('no_mental_health_disorder_status', 'inverse_boolean'),  # Mental health history
    '74204-9': ('no_substance_use_status', 'inverse_boolean'),           # Drug use [NTDS]
    # Locally minted (#785, migrations 0180/0181). No Athena code says which
    # drug class the disease is refractory to, so these are the curated answer
    # to that question. _get_cll_data still infers the same fields from drug
    # exposures; a row here supersedes that — see _CURATED_REFRACTORY_CODES.
    'hko:btk-inhibitor-refractory': ('btk_inhibitor_refractory', 'boolean'),
    'hko:bcl2-inhibitor-refractory': ('bcl2_inhibitor_refractory', 'boolean'),
    # Locally minted (#3068, migration 0402): metastatic disease restricted to
    # bone. Only this answer populates the field; bone metastases recorded
    # under another concept (LOINC 44667-4 = Bone) do not say they are the only
    # site, so they leave it unknown.
    'hko:bone-only-metastasis': ('bone_only_metastasis_status', 'boolean'),
    # B symptoms (FL, #slice3). Each symptom is its own SNOMED Observation;
    # the composite b_symptoms boolean is derived in recompute_patient_record_fields.
    '386661006': ('b_symptom_fever', 'boolean'),
    '42984000': ('b_symptom_night_sweats', 'boolean'),
    '262285001': ('b_symptom_weight_loss', 'boolean'),
}

# The curated codes above, by the field each answers. _get_cll_data runs after
# _get_assertion_data in the extractor list and assigns field by field, so
# without this check its drug-exposure inference would overwrite an explicitly
# curated answer on every refresh.
_CURATED_REFRACTORY_CODES = {
    'btk_inhibitor_refractory': 'hko:btk-inhibitor-refractory',
    'bcl2_inhibitor_refractory': 'hko:bcl2-inhibitor-refractory',
}

_ASSERTION_DETAIL_FIELDS = {
    # The note beside the recreational-drug answer, on the same fact (#3070).
    '424848002': 'substance_use_details',
    # Legacy alias (#5925), same row shape.
    '74204-0': 'substance_use_details',
    '74204-9': 'substance_use_details',
    '82593-5': 'geographic_exposure_risk_details',
}


# Tables whose entries name a PatientRecord field. The extractors read these and
# assign through a variable -- ``data[field] = …`` -- so a field can be fully
# derived without its name appearing anywhere in the source as a literal.
_FIELD_NAMING_TABLES = (
    '_LOINC_LAB_FIELDS', '_SOURCE_VALUE_LAB_FIELDS', '_LEGACY_LAB_CONCEPT_FIELDS',
    '_LAB_FIELD_ALIASES', '_BEHAVIOR_MEASUREMENT_FIELDS', '_ASSERTION_FIELDS',
    '_ASSERTION_DETAIL_FIELDS', '_GENETIC_MUTATION_LOINCS',
    'WEARABLE_CONCEPT_CODE', '_FLC_FIELDS', '_SLIM_FIELDS',
)


def derived_fields() -> frozenset:
    """Every PatientRecord field some extractor populates.

    There is no registry to read: the extractors assign into a dict, and roughly
    two in five do it through a variable taken from a lookup table rather than a
    literal. Counting only the literals says ``smoking_status`` has no
    extractor, when in fact ``_BEHAVIOR_MEASUREMENT_FIELDS`` maps LOINC 72166-2
    straight to it -- and 206 patients carry a value derived that way.

    Getting this wrong matters in one direction in particular. A mapping makes a
    field writable but does not make anything read the value back, so "nothing
    derives this" is the warning that stops a curator approving a write into a
    void. A warning that fires on a field which *is* derived teaches people to
    ignore it.

    Not provably complete -- a field could be assigned through a table this does
    not list -- so it is used to *warn*, never to block.

    Reads this module's own source, which makes it a tool rather than something
    to call from a request: it costs a file read, and it needs the source to be
    on disk. Both are fine for a management command and neither is fine in a
    view.
    """
    import re
    from pathlib import Path

    source = Path(__file__).read_text()
    fields = set(re.findall(r"data\[\s*'([a-z_0-9]+)'\s*\]\s*=", source))

    module = globals()
    for name in _FIELD_NAMING_TABLES:
        table = module.get(name)
        if table is None:
            continue
        entries = table.items() if isinstance(table, dict) else [(x, None) for x in table]
        for key, value in entries:
            for candidate in (key, value):
                if isinstance(candidate, str):
                    fields.add(candidate)
                elif isinstance(candidate, (tuple, list)):
                    fields.update(x for x in candidate if isinstance(x, str))

    # Only names that are actually columns: the tables also carry LOINC codes and
    # units, which are not fields.
    columns = {f.name for f in PatientRecord._meta.get_fields()}
    return frozenset(fields & columns)


def _clear_derived_fields(patient_info: PatientRecord) -> None:
    """Reset all OMOP-derived fields to None so deletions are reflected."""
    for field in _OMOP_DERIVED_FIELDS:
        if hasattr(patient_info, field):
            default = [] if field in (
                'prior_procedures', 'later_therapies', 'genetic_mutations', 'later_therapy_ids',
                'first_line_component_ids', 'second_line_component_ids',
                'later_component_ids', 'therapy_component_ids',
                'first_line_therapy_type_ids', 'second_line_therapy_type_ids',
                'later_therapy_type_ids', 'therapy_type_ids',
                'stem_cell_transplant_history', 'sct_eligibility', 'disease_slugs',
            ) or field in _genomic_patient_fields() else None
            if field in ('medication_contexts', 'crab_reference_bounds'):
                default = {}
            setattr(patient_info, field, default)


def _is_empty(value) -> bool:
    """True for the values derivation leaves behind when it finds no source data.

    Deliberately not falsy-testing: 0 (ECOG 0, zero relapses) and False (a
    recorded negative) are real derived answers, not absences.
    """
    return value is None or value == '' or value == [] or value == {}


@dataclasses.dataclass(frozen=True)
class OmopSnapshot:
    """Pre-fetched OMOP rows for a single person.

    Built once per refresh call; passed to every section extractor so each table
    is queried at most once instead of 10-15 times.  Indexes (``meas_by_code``,
    ``obs_by_code``, ``meas_by_source``, ``obs_by_source``) give O(1) lookup by
    concept code or source value.
    """
    measurements: list          # non-erroneous, -date -id, select_related(concept, value_as_concept, qualifier_concept)
    observations: list          # non-erroneous, -date -id, select_related(concept, value_as_concept, vocabulary)
    conditions: list            # all, -start_date, select_related(concept, status_concept)
    drug_exposures: list        # all, start_date id, select_related(drug_concept)
    procedures: list            # all, -date, select_related(procedure_concept)
    death: object | None        # Death row or None
    # Computed indexes for O(1) lookup:
    meas_by_code: dict          # concept_code → [Measurement]
    obs_by_code: dict           # concept_code → [Observation]
    meas_by_source: dict        # source_value → [Measurement]
    obs_by_source: dict         # source_value → [Observation]
    death_date_assertion: object | None = None  # Latest UI assertion, including an explicit clear
    cytogenetic_observations: list = dataclasses.field(default_factory=list)
    # Observations before the cleared-history filter: a cleared answer-set row
    # this app wrote (a removed breast site, #3103) stays visible to its reader,
    # which orders the rows itself.
    answer_set_observations: list = dataclasses.field(default_factory=list)
    # Clear markers hidden from the lists above, kept so a field's own reader
    # can let a clear suppress evidence under another concept. The PD-L1 assay
    # clear is written under the active field mapping, while the evidence it
    # clears may be a clone-specific LOINC question (#3125).
    cleared_observations: list = dataclasses.field(default_factory=list)
    cleared_measurements: list = dataclasses.field(default_factory=list)
    # Rows whose concept is a proposed mapping's (confidence is not null). The
    # lists above hold real rows only, so a provisional value never reaches
    # patient_record (docs/provisional_data_plan.md, invariant 3).
    # provisional_measurements is read through _read_values_in_source_units like
    # the real list (#2249).
    provisional_measurements: list = dataclasses.field(default_factory=list)
    provisional_observations: list = dataclasses.field(default_factory=list)
    provisional_conditions: list = dataclasses.field(default_factory=list)
    provisional_drug_exposures: list = dataclasses.field(default_factory=list)
    provisional_procedures: list = dataclasses.field(default_factory=list)
    # Per-refresh memoization only; never cache database mappings process-wide.
    genomics_cache: dict = dataclasses.field(default_factory=dict, compare=False)
    # Keep clear markers for the corrected breast questions: a source-only
    # clear must also suppress an older vocabulary-resolved result.
    breast_measurements: list | None = None
    # Per-refresh memo of (disease slug, end date) per line of therapy, read
    # only when the person has more than one cancer to choose the primary from.
    cancer_lines: dict = dataclasses.field(default_factory=dict, compare=False)
    # Raw source-input history, including tombstones. Generic filtering is keyed
    # by concept+source and cannot clear an older legacy SCT concept by source.
    clinical_input_observations: list | None = None
    # Assertion rows before cleared-history filtering: a real clear tombstone
    # must still tell the assertion reader that the reviewed answer was cleared
    # (and suppress a legacy questionnaire answer, #3070 follow-up).
    assertion_rows: list | None = None
    cancer_detail_rows: list = dataclasses.field(default_factory=list, compare=False)
    # Set only by provenance (#3081): field -> the rows an extractor took its
    # value from. None during derivation, so tracing costs a refresh nothing.
    trace: dict | None = dataclasses.field(default=None, compare=False)
    # Per-refresh memo of the LOINC → lab field routing (``_lab_routing``).
    lab_routing_cache: dict = dataclasses.field(default_factory=dict, compare=False)
    # Per-refresh memo of the SLiM scan's per-criterion answer, shared by the
    # section extractor and the refresh's explicit recompute argument (#2885).
    slim_components_cache: dict = dataclasses.field(default_factory=dict, compare=False)
    # Per-refresh dict of approved per-answer set mappings (#3069), read once
    # in _build_snapshot so the import read-back adds no per-field query.
    answer_set_mappings: dict | None = None
    # Per-refresh memo of the grade rows toxicity_grade is read from, asked for
    # by the section extractor and by the curated pass (#3142).
    toxicity_grade_cache: dict = dataclasses.field(default_factory=dict, compare=False)
    # Per-refresh memo of which device holds each wearable code in the patient's
    # inventory (``_wearable_device_owner``). It does not depend on which rows a
    # snapshot holds, so the provisional pass's views share it (``dataclasses.replace``
    # keeps the dict) and the inventory is read once however often they are derived.
    wearable_owner_cache: dict = dataclasses.field(default_factory=dict, compare=False)


def _trace(snapshot: OmopSnapshot, field: str, *rows) -> None:
    """Record which rows *field* was read from, when provenance asks."""
    if getattr(snapshot, 'trace', None) is not None:
        snapshot.trace[field] = tuple(row for row in rows if row is not None)


def _first_by_code(snapshot: OmopSnapshot, code: str, table: str = 'measurement'):
    """O(1) lookup of the latest row with a given concept code."""
    idx = snapshot.meas_by_code if table == 'measurement' else snapshot.obs_by_code
    rows = idx.get(code, ())
    return rows[0] if rows else None


def _first_by_source(snapshot: OmopSnapshot, source_value: str, table: str = 'measurement'):
    """O(1) lookup of the latest row with a given source value."""
    idx = snapshot.meas_by_source if table == 'measurement' else snapshot.obs_by_source
    rows = idx.get(source_value, ())
    return rows[0] if rows else None


def _rows_by_codes(snapshot: OmopSnapshot, codes, table: str = 'measurement') -> list:
    """Collect rows matching any code in *codes* from the snapshot index.

    Within each code bucket rows are in snapshot order (latest first); across
    codes, order follows *codes* iteration.
    """
    idx = snapshot.meas_by_code if table == 'measurement' else snapshot.obs_by_code
    result = []
    for code in codes:
        result.extend(idx.get(code, ()))
    return result


def _rows_by_sources(snapshot: OmopSnapshot, source_values, table: str = 'measurement') -> list:
    """Collect rows matching any source value from the snapshot index."""
    idx = snapshot.meas_by_source if table == 'measurement' else snapshot.obs_by_source
    result = []
    for sv in source_values:
        result.extend(idx.get(sv, ()))
    return result


def _union_by_code_and_source(snapshot: OmopSnapshot, codes, table: str = 'measurement') -> list:
    """Union of code-matched and source-matched rows, deduplicated by row id."""
    id_attr = 'measurement_id' if table == 'measurement' else 'observation_id'
    seen = set()
    result = []
    for row in _rows_by_codes(snapshot, codes, table):
        rid = getattr(row, id_attr)
        if rid not in seen:
            seen.add(rid)
            result.append(row)
    for row in _rows_by_sources(snapshot, codes, table):
        rid = getattr(row, id_attr)
        if rid not in seen:
            seen.add(rid)
            result.append(row)
    return result


def _fact_recency_key(row):
    """Newest-first sort key for an OMOP fact row: event date, then row id.

    The per-code and per-source snapshot indexes are each newest-first, but a
    union of them is not globally ordered, and a table's id sequence only
    breaks ties within that table. Callers that mix Measurement and Observation
    rows therefore still get a deterministic (date, id) order, matching
    ``_latest_assertion_rows``.
    """
    if isinstance(row, Measurement):
        return (row.measurement_date or date.min, row.measurement_id)
    if isinstance(row, Observation):
        return (row.observation_date or date.min, row.observation_id)
    if isinstance(row, ConditionOccurrence):
        return (row.condition_start_date or date.min, row.condition_occurrence_id)
    raise TypeError(f'not an OMOP fact row: {type(row)!r}')


def _read_values_in_source_units(person, measurements):
    """Give every extractor the value in unit_source_value's unit (#2249).

    Extractors read value_as_number in unit_source_value's unit, but a row
    converted on write holds it in unit_concept's. These instances are only
    read, never saved. A row whose unit cannot be shown loses its value, so
    nothing presents it in the wrong unit, and so do the older results of the
    same test: the newest decides, and an older one is not the current value.
    *measurements* is newest first.
    """
    from omop_core.services.canonical_units import (
        measurement_range_in_source_unit, value_in_source_unit,
    )
    unknown = 0
    blocked = set()
    for measurement in measurements:
        concept = measurement.measurement_concept if measurement.measurement_concept_id else None
        test = concept.concept_code if concept else measurement.measurement_source_value
        value = None if test in blocked else value_in_source_unit(measurement)
        if value is None and measurement.value_as_number is not None:
            unknown += 1
            # The field's other codes are other tests here; the readers of
            # CRAB's labs stop at this row for them too (#3423).
            measurement.value_unproven = test not in blocked
            blocked.add(test)
        # The bounds were stored in the same unit as the value; restore both
        # before the value is replaced (#3101 review).
        if measurement.range_low is not None or measurement.range_high is not None:
            measurement.range_low, measurement.range_high = (
                measurement_range_in_source_unit(measurement))
        measurement.value_as_number = value
    if unknown:
        logger.warning(
            'Ignoring %s measurement value(s) for person_id=%s: stored in a unit that '
            'is neither unit_source_value nor a proven conversion of it, or older than one',
            unknown, person.person_id,
        )


def _split_provisional(rows) -> tuple[list, list]:
    """Split *rows* into (real, provisional) by the clinical row's confidence.

    A real row has no confidence; a number marks a row whose concept came from
    a proposed mapping. Done in memory over the rows already fetched, so it adds
    no query.
    """
    real, provisional = [], []
    for row in rows:
        (real if row.confidence is None else provisional).append(row)
    return real, provisional


def _code_source_indexes(measurements, observations):
    """(meas_by_code, meas_by_source, obs_by_code, obs_by_source) for two row lists."""
    meas_by_code: dict[str, list] = defaultdict(list)
    meas_by_source: dict[str, list] = defaultdict(list)
    for m in measurements:
        cc = getattr(m.measurement_concept, 'concept_code', None)
        if cc:
            meas_by_code[cc].append(m)
        sv = m.measurement_source_value
        if sv:
            meas_by_source[sv].append(m)

    obs_by_code: dict[str, list] = defaultdict(list)
    obs_by_source: dict[str, list] = defaultdict(list)
    for o in observations:
        cc = getattr(o.observation_concept, 'concept_code', None)
        if cc:
            obs_by_code[cc].append(o)
        sv = o.observation_source_value
        if sv:
            obs_by_source[sv].append(o)
    return dict(meas_by_code), dict(meas_by_source), dict(obs_by_code), dict(obs_by_source)


def _build_snapshot(person: Person) -> OmopSnapshot:
    """Fetch all OMOP rows for *person* in ~6 SQL queries and build lookup indexes.

    The snapshot's own lists hold real rows only; provisional rows (confidence
    set) are kept apart in ``provisional_*`` so no extractor can read one.
    """
    measurements = list(
        Measurement.objects
        .filter(person=person, is_erroneous=False)
        .select_related(
            'measurement_concept', 'value_as_concept',
            'measurement_source_concept',
            'qualifier_concept', 'measurement_concept__vocabulary',
            'unit_concept', 'operator_concept',
        )
        .order_by('-measurement_date', '-measurement_id')
    )
    measurements, provisional_measurements = _split_provisional(measurements)
    _read_values_in_source_units(person, measurements)
    # Provisional rows are not unit-converted on write, but read them the same
    # way, so a consumer never has to prove the unit itself (#2249). With the
    # switch off nothing reads them, so no work is spent on them.
    if settings.PROVISIONAL_DATA_ENABLED:
        _read_values_in_source_units(person, provisional_measurements)
    observations = list(
        Observation.objects
        .filter(person=person, is_erroneous=False)
        .select_related(
            'observation_concept', 'value_as_concept',
            'observation_concept__vocabulary',
            'unit_concept',
        )
        .order_by('-observation_date', '-observation_id')
    )
    conditions = list(
        ConditionOccurrence.objects
        .filter(person=person, is_erroneous=False)
        .select_related('condition_concept', 'condition_status_concept')
        .order_by('-condition_start_date')
    )
    drug_exposures = list(
        DrugExposure.objects
        .filter(person=person, is_erroneous=False)
        .select_related('drug_concept')
        .order_by('drug_exposure_start_date', 'drug_exposure_id')
    )
    procedures = list(
        ProcedureOccurrence.objects
        .filter(person=person, is_erroneous=False)
        .select_related('procedure_concept')
        .order_by('-procedure_date')
    )
    observations, provisional_observations = _split_provisional(observations)
    conditions, provisional_conditions = _split_provisional(conditions)
    drug_exposures, provisional_drug_exposures = _split_provisional(drug_exposures)
    procedures, provisional_procedures = _split_provisional(procedures)
    death = Death.objects.filter(person=person).only('death_date').first()

    death_date_assertion = next((o for o in observations
        if o.observation_source_value == 'patient-record:death_date'), None)
    from omop_core.services.cytogenetics import SOURCE_PREFIX, LEGACY_SOURCE
    cytogenetic_observations = [o for o in observations if
        (o.observation_source_value or '').startswith(SOURCE_PREFIX)
        or o.observation_source_value == LEGACY_SOURCE]
    from omop_core.services.omop_projection import CLEAR_VALUE, without_cleared_history
    # A clear marker is hidden from the derivation lists, but the pd_l1_assay
    # reader needs it to suppress older clone-specific evidence (#3125).
    cleared_observations = [
        o for o in observations if o.value_source_value == CLEAR_VALUE
    ]
    cleared_measurements = [
        m for m in measurements if m.value_source_value == CLEAR_VALUE
    ]
    breast_measurements = [m for m in measurements if
        m.measurement_source_value in ('29593-1', '85069-3')
        or getattr(m.measurement_concept, 'concept_code', None) in ('29593-1', '85069-3')]
    from omop_core.services.clinical_input_contract import RECIPES
    clinical_sources = {recipe[0] for recipe in RECIPES.values()}
    clinical_input_observations = [o for o in observations if o.observation_source_value in clinical_sources]
    # The answer-set reader needs a clear row, which the filter below removes.
    # Only the field's own keyed rows are kept: every other observation is of
    # no use to it and would be a second reference to the whole table.
    from omop_core.services.answer_set_projection import (
        SOURCE_PREFIXES as ANSWER_SET_PREFIXES, approved_set_mappings,
    )
    answer_set_prefixes = tuple(ANSWER_SET_PREFIXES.values())
    answer_set_observations = [
        o for o in observations
        if (o.observation_source_value or '').startswith(answer_set_prefixes)
    ]
    cancer_detail_rows = measurements + observations
    assertion_codes = frozenset(_ASSERTION_FIELDS)
    assertion_rows = []
    for row in cancer_detail_rows:
        if isinstance(row, Measurement):
            concept_code = getattr(row.measurement_concept, 'concept_code', None)
            source_value = row.measurement_source_value
        else:
            concept_code = getattr(row.observation_concept, 'concept_code', None)
            source_value = row.observation_source_value
        if concept_code in assertion_codes or source_value in assertion_codes:
            assertion_rows.append(row)
    measurements = without_cleared_history(measurements, 'measurement')
    observations = without_cleared_history(observations, 'observation')

    # Build code/source indexes
    meas_by_code, meas_by_source, obs_by_code, obs_by_source = _code_source_indexes(
        measurements, observations)

    return OmopSnapshot(
        measurements=measurements,
        observations=observations,
        conditions=conditions,
        drug_exposures=drug_exposures,
        procedures=procedures,
        death=death,
        death_date_assertion=death_date_assertion,
        cancer_detail_rows=cancer_detail_rows,
        assertion_rows=assertion_rows,
        cytogenetic_observations=cytogenetic_observations,
        breast_measurements=breast_measurements,
        answer_set_observations=answer_set_observations,
        cleared_observations=cleared_observations,
        cleared_measurements=cleared_measurements,
        answer_set_mappings=approved_set_mappings(),
        clinical_input_observations=clinical_input_observations,
        meas_by_code=meas_by_code,
        obs_by_code=obs_by_code,
        meas_by_source=meas_by_source,
        obs_by_source=obs_by_source,
        provisional_measurements=provisional_measurements,
        provisional_observations=provisional_observations,
        provisional_conditions=provisional_conditions,
        provisional_drug_exposures=provisional_drug_exposures,
        provisional_procedures=provisional_procedures,
    )


def _get_custom_patient_field_data(snapshot: OmopSnapshot, person: Person = None) -> dict[str, object]:
    """Project approved editable custom mappings from the latest OMOP facts.

    The values of ``custom_field_answers``, which also says which row answered
    each field (the provisional pass reads that row's confidence).
    """
    return {name: value for name, (value, _row) in custom_field_answers(snapshot, person).items()}


def custom_field_answers(snapshot: OmopSnapshot, person: Person = None) -> dict[str, tuple[object, object]]:
    """``{name: (value, row)}`` for each approved editable custom field a fact answers.

    A selected concept is sufficient for imported data; the field's own source
    key (``custom:<name>``) marks a value entered in the record editor, which
    is read back as entered (``custom_field_values.read_value``). The latest
    fact answers the field, so a newer import replaces an entered value, and
    on one day the entered value wins. With ``person``, a value cleared in the
    editor stays cleared against facts of that day or before. Values are
    JSON-ready.
    """
    from omop_core.models import CustomPatientField
    from omop_core.services import custom_field_values

    values: dict[str, tuple[object, object]] = {}
    fields = list(CustomPatientField.objects.active().filter(
        mode='editable', mapping__status='approved',
    ).select_related('mapping__concept'))
    cleared = custom_field_values.cleared_days(person, fields) if person is not None else {}
    # A dropdown reads only as one of its answers (a fact's text or concept); read once.
    choice_names = [f.field_name for f in fields if f.field_type == 'choice']
    answers = custom_field_values.AnswerIndex(choice_names) if choice_names else None
    for field in fields:
        mapping = field.mapping
        target = custom_field_values.target_for(mapping.omop_table)
        source = custom_field_values.source_key(field)
        concept_id = mapping.concept_id
        entered: list = []
        imported: list = []
        if target in ('measurement', 'observation'):
            by_source = snapshot.meas_by_source if target == 'measurement' else snapshot.obs_by_source
            rows = snapshot.measurements if target == 'measurement' else snapshot.observations
            concept_attr = f'{target}_concept_id'
            if source:
                entered = list(by_source.get(source, ()))
            if concept_id:
                seen_ids = {row.pk for row in entered}
                imported = [row for row in rows
                            if getattr(row, concept_attr) == concept_id and row.pk not in seen_ids]
        elif target == 'condition':
            imported = [row for row in snapshot.conditions if row.condition_concept_id == concept_id]
        elif target == 'drug_exposure':
            imported = [row for row in snapshot.drug_exposures if row.drug_concept_id == concept_id]
        elif target == 'procedure':
            imported = [row for row in snapshot.procedures if row.procedure_concept_id == concept_id]
        if field.field_type == 'choice':
            # A fact that matches no answer is not read, and does not hide an
            # older one that does. A value the editor wrote reads as entered.
            def reads(row, was_entered, name=field.field_name):
                return custom_field_values.read_value(
                    'choice', row, entered=was_entered, answers=answers, name=name) is not None
            entered = [row for row in entered if reads(row, True)]
            imported = [row for row in imported if reads(row, False)]
        row, was_entered = custom_field_values.latest_row(
            entered, imported, cleared.get((target, source)))
        if row is None:
            continue
        value = custom_field_values.read_value(
            field.field_type, row, entered=was_entered, answers=answers, name=field.field_name)
        if value is not None:
            values[field.field_name] = (value, row)
    return values


def disease_values_match(derived_value, saved_value) -> bool:
    """Compare disease titles without collapsing clinically distinct diagnoses."""
    return (
        str(derived_value or '').strip().casefold()
        == str(saved_value or '').strip().casefold()
    )


def _derived_value_matches(field_name, derived_value, saved_value):
    """Compare at the PatientRecord column's precision, including float extractors."""
    if _is_empty(derived_value) or _is_empty(saved_value):
        return _is_empty(derived_value) and _is_empty(saved_value)
    if field_name == 'disease':
        return disease_values_match(derived_value, saved_value)
    from omop_core.services.answer_set_projection import FIELDS as ANSWER_SET_FIELDS
    if field_name in ANSWER_SET_FIELDS:
        # A comma-joined set is answers, not a string: its order is the order
        # the reader checked them in, and a derivation returns the field's
        # canonical order (#3103). The same members are the same answer.
        def members(text):
            return sorted(part.strip() for part in str(text or '').split(',') if part.strip())
        return members(derived_value) == members(saved_value)
    field = PatientRecord._meta.get_field(field_name)
    if isinstance(field, models.DecimalField):
        quantum = Decimal(1).scaleb(-field.decimal_places)
        try:
            return Decimal(str(derived_value)).quantize(quantum, rounding=ROUND_HALF_UP) == (
                Decimal(str(saved_value)).quantize(quantum, rounding=ROUND_HALF_UP)
            )
        except (InvalidOperation, ValueError):
            return False
    return derived_value == saved_value


def _get_blood_type_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    from omop_core.services.blood_type import blood_type_from_measurements
    rows = snapshot.measurements if snapshot is not None else _build_snapshot(person).measurements
    return {'blood_type': blood_type_from_measurements(rows)}


def _section_readers():
    """The section extractors ``refresh_patient_record`` runs, in the order it runs them.

    One definition, read by the real refresh and by the provisional pass
    (``PROVISIONAL_SECTION_READERS`` names the subset the pass runs), so the two
    cannot disagree about which readers run or which wins a field (#2646).
    """
    return (
        _get_demographics,
        _get_blood_type_data,
        _get_location_data,
        _get_disease_data,
        _get_active_condition_data,
        _get_treatment_data,
        _get_vitals_data,
        _get_biomarker_data,
        _get_genomics_pathology_data,
        _get_staging_data,
        _get_social_data,
        _get_behavior_data,
        _get_assertion_data,
        _get_infection_data,
        _get_assessment_data,
        _get_laboratory_data,
        _get_performance_data,
        _get_genetic_mutations,
        _get_tumor_size_data,
        _get_cll_data,
        _get_lymphoma_data,
        _get_bc_clinical_data,
        _get_prior_procedures,
        _get_performed_procedure_data,
        _get_wearable_data,
        _get_mm_specific_data,
        _get_sct_cytogenetic_data,
    )


def provisional_section_readers():
    """The readers the provisional pass runs: those whose fields can carry a confidence,
    in the real refresh's relative order."""
    # Vitals are here so a proposed weight and height can give a BMI (#2661).
    # The wearable summaries are here so a 30-day metric whose readings came in
    # under a proposed wearable mapping is shown, marked provisional (#2835).
    wanted = {_get_assertion_data, _get_laboratory_data, _get_vitals_data, _get_wearable_data}
    return tuple(fn for fn in _section_readers() if fn in wanted)


def _curated_values(patient_info, snapshot, lab_derived_fields, confirmed_inputs,
                    seen=None, ecog_reference=None, pair_ecog=False) -> dict:
    """Values from approved field mappings, as the refresh applies them.

    The lab extractor has already selected the latest code across canonical and
    approved-alias results (including unit handling), so an older exact mapping
    row must not overwrite a field it decided. Shared with the provisional pass.

    ``pair_ecog`` is set by the full refresh, with ``ecog_reference`` the
    extractor's newest ECOG fact (a ``(date, value)`` row or None): a mapped
    score older than that fact is suppressed, and the winning score is dated
    from its own row (#2996). The provisional pass leaves it off, since it has
    no extractor read to pair a proposed score against and must not suppress one.

    ``seen``, when given, collects every field a mapping produced, including
    those not applied, as the refresh's ``derived_fields`` record.
    """
    from omop_core.services.omop_projection import curated_values_from_snapshot
    values = {}
    mapped_dates = {}
    mapped_rows = {}
    for field, value in curated_values_from_snapshot(
        snapshot, confirmed_clinical_fields=confirmed_inputs,
        ecog_reference=ecog_reference, pair_ecog=pair_ecog,
        dates_out=mapped_dates, rows_out=mapped_rows,
    ).items():
        if seen is not None:
            seen.add(field)
        if field == 'toxicity_grade' and seen is not None:
            # The extractor reads the newest toxicity observation across
            # source keys. An older mapped grade must not hide a newer
            # imported answer or a newer empty one (#3104). A same-day mapping
            # edit wins: the projector updates its own row in place, so its id
            # no longer says which write came later.
            tox_row = _latest_toxicity_observation(snapshot)
            if tox_row is not None:
                mapped = mapped_dates.get(field)
                mapped_date = (mapped[0] or date.min) if mapped else None
                extractor_date = tox_row.observation_date or date.min
                if mapped_date is None or mapped_date < extractor_date:
                    continue
            # A mapped row can still be hidden by the clear, or compete with a
            # grade the extractor kept, when it sits under another event link
            # or table. The curated reader indexes by concept and source alone,
            # so check its own row by the full key (#3142).
            clear = _toxicity_grade_clear(snapshot)
            row = mapped_rows.get(field)
            if clear is not None and row is not None:
                table, key, day = _toxicity_row_clear_key(row)
                if (table, key) != (clear[0], clear[1]) and (day or date.min) <= clear[2]:
                    continue
        if field == 'bone_lesions':
            # The MM extractor owns this field now: it normalizes a count to
            # the 1/2/more than 2 bucket. Letting the generic mapping reader
            # write the raw number back would undo that (#3076).
            continue
        if field in _ANSWER_LINE_FIELDS and value is not None:
            value = _answer_line(field, value)
        if field not in lab_derived_fields and _fits_column(patient_info, field, value):
            values[field] = value
    return values


def refresh_patient_record(person: Person) -> PatientRecord:
    """Derive and upsert PatientRecord from OMOP tables for a given person.

    This is the single source of truth for PatientRecord derivation. It is called
    by:
      - The populate_patient_record management command
      - OMOP post_save signals (ConditionOccurrence, DrugExposure, Measurement, etc.)
      - The FHIR upload endpoint (after writing OMOP records)
    """
    with transaction.atomic():
        try:
            patient_info = PatientRecord.objects.select_for_update().get(person=person)
        except PatientRecord.DoesNotExist:
            patient_info = PatientRecord(person=person)
        # Reuse the supplied Person when save computes age; avoid another lookup.
        patient_info.person = person

        # Snapshot user-edited values that may not yet have OMOP backing.
        # After derivation, these are restored when derivation produced nothing
        # for the field (meaning no OMOP fact backs it yet).
        user_edited = set(patient_info.user_edited_fields or []) - DERIVED_LANGUAGE_FIELDS
        preserved = {}
        for field in user_edited:
            if hasattr(patient_info, field):
                preserved[field] = getattr(patient_info, field)
        # A pending height/weight value is meaningless without its canonical
        # unit: derivation clears both unit columns, and BMI would then treat
        # the number as metres. Keep the companion unit with the value.
        preserved_units = set()
        for value_field, unit_field in (
            ('height', 'height_units'), ('weight', 'weight_units'),
            (_DIRECT_PAIR_FIELD, _DIRECT_UNIT_FIELD),
        ):
            if value_field in preserved and hasattr(patient_info, unit_field):
                preserved[unit_field] = getattr(patient_info, unit_field)
                preserved_units.add(unit_field)
        # Created fields have no column: their pending edits are named
        # ``custom_fields.<name>`` and held in the custom_fields object.
        from omop_core.services import custom_field_removal, custom_field_values
        pending_custom = custom_field_values.pending_values(patient_info)
        previous_custom_fields = dict(patient_info.custom_fields or {})
        previous_user_edited = list(patient_info.user_edited_fields or [])
        from omop_core.services.legacy_answer_preservation import (
            PRESERVED_FIELDS as _LEGACY_PRESERVED_FIELDS,
            preserved_fields as _legacy_preserved_fields,
        )
        legacy_values = {
            field: getattr(patient_info, field)
            for field in _legacy_preserved_fields(patient_info)
            if hasattr(patient_info, field)
        }
        # A pending clearance of the count supersedes the count facts it clears
        # until the projection lands; they may still say "2". Presence-only
        # facts are not superseded and still answer the bone arm.
        pending_bone_clear = (
            'bone_lesions' in preserved
            and not str(preserved.get('bone_lesions') or '').strip()
        )

        # Clear all OMOP-derived fields before re-deriving so deletions are reflected.
        _clear_derived_fields(patient_info)

        # Pre-fetch all OMOP rows once (~6 queries) instead of per-section.
        snapshot = _build_snapshot(person)
        full_snapshot = snapshot   # keeps the provisional_* lists for the provisional pass
        from omop_core.services.cancer_details import primary_snapshot
        snapshot, linked_cancer_values = primary_snapshot(person, snapshot)

        # Explicit demo/local assessment codes are fallbacks. Real extractors
        # and approved mappings below retain precedence during imports.
        from omop_core.services.sample_disease_profiles import read_profile_rows
        derived_fields = set()
        for field, value in read_profile_rows(snapshot.measurements + snapshot.observations).items():
            setattr(patient_info, field, value)
            derived_fields.add(field)

        # Populate all sections
        lab_derived_fields = set()
        lab_dates = {}
        lab_ranges = {}
        lab_unusable = set()
        performance_facts = {}
        for section_fn in _section_readers():
            if section_fn is _get_laboratory_data:
                # The extractor's own selection names the day of the winning
                # fact per field; a newer import retires an older pending pair
                # (#2426) without re-implementing those rules here.
                section_values = _get_laboratory_data(
                    person, snapshot, dates_out=lab_dates, ranges_out=lab_ranges,
                    unusable_out=lab_unusable)
                lab_derived_fields = set(section_values)
            elif section_fn is _get_performance_data:
                # Its ECOG fact is handed to the curated pass below, so a mapped
                # score is paired with (or suppressed by) the same row (#2996).
                section_values = _get_performance_data(
                    person, snapshot, facts_out=performance_facts)
            elif section_fn is _get_mm_specific_data:
                section_values = section_fn(
                    person, snapshot,
                    ignore_count_presence=pending_bone_clear)
            else:
                section_values = section_fn(person, snapshot)
            for field, value in section_values.items():
                setattr(patient_info, field, value)
                derived_fields.add(field)

        # The reference bounds of the results that decided hemoglobin and
        # calcium travel on the record (#3101), so a direct edit can reproduce
        # CRAB's relative arms without reading OMOP history.
        patient_info.crab_reference_bounds = _crab_bounds_json(lab_ranges)

        # The scan's per-criterion evidence is handed to the final recompute
        # explicitly, never left as a transient attribute on the instance a
        # caller happens to hold (#2885). `_get_mm_specific_data` already asked
        # for it, and the snapshot memo makes this the same answer.
        slim_components = _slim_components_from_snapshot(snapshot)

        # A pending created-field edit wins until derivation represents it,
        # and is put back before any formula reads these values.
        patient_info.custom_fields, pending_custom_keys = custom_field_values.restore_pending(
            _get_custom_patient_field_data(snapshot, person), pending_custom)
        # A retired created field has no reader, but its stored value is kept as it was
        # so that restoring the field finds it (custom_field_removal).
        retired_custom = custom_field_removal.retired_values(previous_custom_fields)
        if retired_custom:
            patient_info.custom_fields = {**(patient_info.custom_fields or {}), **retired_custom}
        pending_custom_keys = set(pending_custom_keys) | custom_field_removal.retired_pins(
            previous_user_edited)

        confirmed_inputs = set()
        for field, value in _curated_values(
            patient_info, snapshot, lab_derived_fields, confirmed_inputs,
            seen=derived_fields,
            ecog_reference=performance_facts.get('ecog'),
            pair_ecog=True,
        ).items():
            setattr(patient_info, field, value)

        for field, value in linked_cancer_values.items():
            width = PatientRecord._meta.get_field(field).max_length
            # Preserve the complete source fact; this is the legacy-width mirror.
            setattr(patient_info, field, value[:width] if width and isinstance(value, str) else value)
            derived_fields.add(field)

        # Linked cancer metadata and approved mappings can carry the same SNOMED
        # display the staging extractor normalised, and they write after it. The
        # record's stage is a reviewed label whichever source wrote it last
        # (#2618).
        from omop_core.services.stage_labels import normalise_stage_label
        if getattr(patient_info, 'stage', None):
            patient_info.stage = normalise_stage_label(patient_info.stage)

        # Pending edits (including explicit clears) win until OMOP actually
        # represents the saved value. A stale fact or a failed projection must
        # not silently undo a user's change.
        from omop_core.services.clinical_input_contract import (
            NEW_INPUT_FIELDS, values_from_snapshot,
        )
        clinical_values = values_from_snapshot(snapshot) if preserved else {}
        # A source pair is confirmed only when number and unit both match the
        # imported fact. The value alone is not evidence: the same number under
        # another unit is a different result (#2318).
        direct_pair_evidence = (
            _DIRECT_PAIR_FIELD in derived_fields
            and _DIRECT_UNIT_FIELD in derived_fields
            and _derived_value_matches(
                _DIRECT_PAIR_FIELD,
                getattr(patient_info, _DIRECT_PAIR_FIELD, None),
                preserved.get(_DIRECT_PAIR_FIELD),
            )
            and _derived_value_matches(
                _DIRECT_UNIT_FIELD,
                getattr(patient_info, _DIRECT_UNIT_FIELD, None),
                preserved.get(_DIRECT_UNIT_FIELD),
            )
        )
        # A newer imported result retires an older patient-entered pair (#2426).
        # The pair is the reader's assertion, so only derivation's own pick for
        # the canonical field decides: a same-day result, an unusable one, or a
        # pair whose entered day is unknown leaves it pending. Retire before
        # restoring, or the old number and unit would win beside the new fact.
        superseded_pairs = _superseded_pair_sources(
            user_edited,
            _stored_pair_dates(patient_info),
            lab_dates,
            {
                canonical: getattr(patient_info, canonical, None)
                for canonical in set(_SOURCE_PAIR_CANONICALS.values())
            },
        )
        # The entry a retirement removes leaves the record, so the change
        # history has to keep it (#2426 review). `preserved` is the only copy
        # of the old values: _clear_derived_fields already reset the columns.
        retired_values = {}
        if superseded_pairs:
            for source in superseded_pairs:
                for field in _source_pair_fields(source):
                    if field in preserved:
                        retired_values[field] = preserved[field]
                    preserved.pop(field, None)
                    preserved_units.discard(field)
                    user_edited.discard(field)
                # A legacy row can still carry a canonical marker from before
                # the pair owned it; restoring it would put the old read-model
                # back over the newer result this retirement is accepting.
                canonical = _SOURCE_PAIR_CANONICALS[source]
                if canonical != source:
                    if canonical in preserved:
                        retired_values[canonical] = preserved[canonical]
                    preserved.pop(canonical, None)
                    user_edited.discard(canonical)
            if _forget_unedited_pair_dates(patient_info, user_edited):
                logger.info(
                    'Retired pending source pairs behind a newer result for '
                    'person_id=%s: %s', person.person_id,
                    ', '.join(sorted(superseded_pairs)),
                )

        still_orphaned = []
        for field, value in preserved.items():
            if (field == _DIRECT_UNIT_FIELD
                    and _DIRECT_PAIR_FIELD not in preserved):
                # An orphan unit is not a fact; do not let it outlive the pair
                # and re-attach to a later import.
                continue
            if field in preserved_units:
                # Restore the unit with its pending value; it is not an
                # independent user edit and must not get its own marker.
                setattr(patient_info, field, value)
                continue
            derived_value = getattr(patient_info, field, None)
            # A retained attribute is not evidence: a field this refresh did
            # not evaluate keeps its value only because nothing cleared it.
            # Dropping its marker there would let a later derivation or a
            # mapping approval treat an unbacked edit as confirmed.
            has_evidence = field in derived_fields or field in _OMOP_DERIVED_FIELDS
            if field in _SOURCE_PAIR_FIELDS:
                # A source pair is one assertion, not two independently
                # acknowledged columns. The extractor mirrors the canonical
                # into the legacy alias in g/dL, so a numerical match would
                # clear a g/dL pair but keep the equivalent g/L pair pending.
                # A numerical match does not retire it either: only an explicit
                # canonical event (recompute) or a strictly newer result above
                # does, because the chosen unit is the reader's declaration.
                matches = False
            elif field == _DIRECT_PAIR_FIELD:
                # Direct bilirubin has no canonical, so the pair is confirmed
                # when the import carries the same number and unit together.
                matches = has_evidence and direct_pair_evidence
            elif field == 'medication_contexts':
                from omop_core.services.medication_context import context_delta, merge_contexts
                eligible = {str(row.pk) for row in snapshot.drug_exposures}
                value = {pk: attributes for pk, attributes in (value or {}).items() if pk in eligible}
                # Per-attribute evidence: the imported object may carry
                # attributes the pending edit never touched, so whole-object
                # equality would keep a fully backed edit pending.
                matches = has_evidence and not context_delta(derived_value or {}, value)
                value = merge_contexts(derived_value or {}, value or {})
            else:
                matches = has_evidence and _derived_value_matches(field, derived_value, value)
            if field in NEW_INPUT_FIELDS or field in clinical_values:
                matches = matches and field in confirmed_inputs
            if (field == 'flipi_score_options' and value is None
                    and patient_info.flipi_score is not None):
                # A pending explicit clear also supersedes a legacy numeric
                # score. Keep that edit pending while OMOP still carries it.
                matches = False
            # Keep the already-stored representation even on a match so saving
            # a float extractor result cannot introduce another rounding step.
            setattr(patient_info, field, value)
            if not matches:
                still_orphaned.append(field)
        # A pending count is an edited answer, so presence follows it: the API
        # must not show "2 lesions" beside an empty or fact-derived negative
        # presence. An explicit clear is different -- it states no count, not
        # "no lesions" -- and leaves the facts' presence until it projects.
        if ('bone_lesions' in still_orphaned
                and _bone_lesions_component(patient_info.bone_lesions) is not None):
            patient_info.bone_lesion_presence = bool(
                _bone_lesions_component(patient_info.bone_lesions))
            still_orphaned = [
                field for field in still_orphaned
                if field != 'bone_lesion_presence'
            ]
        # Individual courses supersede legacy aggregate supportive-field edits.
        from omop_core.services.supportive_therapy_service import supportive_course_summary
        course_values = supportive_course_summary(person)
        for field, value in course_values.items():
            setattr(patient_info, field, value)
        # An ECOG score and its assessment date are one fact (#2996). A pending
        # score has no fact in OMOP yet, so a day another fact supplied must not
        # stay beside it; a day the patient typed and that is still pending is
        # their own pair and stays.
        if ('ecog_performance_status' in still_orphaned
                and 'ecog_assessment_date' not in preserved):
            patient_info.ecog_assessment_date = None
        patient_info.user_edited_fields = sorted(
            (set(still_orphaned) - course_values.keys()) | pending_custom_keys)

        # Carry legacy unbacked answers through derivation, separately from
        # pending edits: a derived fact, an explicit clear/unusable assertion
        # or an authored edit supersedes the carried value and releases it.
        assertion_clears = {
            field for field, (_row_date, _row_id, code, row)
            in _latest_assertion_rows(snapshot).items()
            if _assertion_value(row, _ASSERTION_FIELDS[code][1]) is None
        }
        remaining_legacy = []
        for field, previous_value in legacy_values.items():
            if (field not in _LEGACY_PRESERVED_FIELDS
                    or field in user_edited
                    or field in derived_fields
                    or field in assertion_clears):
                continue
            if previous_value is not None:
                setattr(patient_info, field, previous_value)
                remaining_legacy.append(field)
        patient_info.legacy_preserved_fields = sorted(remaining_legacy)

        patient_info.derivation_version = DERIVATION_VERSION
        patient_info.derived_at = timezone.now()
        record = recompute_patient_record_fields(
            patient_info,
            changed_fields=(
                user_edited & {'flipi_score_options', 'gelf_criteria_options'}
            ) | ({'disease'} if 'disease' in user_edited else set())
            # A pending edit of a verdict input that survived this refresh is
            # still not backed by OMOP: re-derive the verdict from the record's
            # final inputs, as a direct edit does, or SLiM keeps the stale
            # False from the OMOP scan (#2732).
            | (
                MEETS_SLIM_INPUT_FIELDS
                & set(patient_info.user_edited_fields or ())
            ),
            # A stated CRAB result (a hko:meets-crab-criteria fact or an
            # approved mapping) stands. Otherwise the verdict comes from the
            # record's final inputs, after pending edits and source pairs are
            # settled, with the rule an edit uses (#2480).
            derive_crab=patient_info.meets_crab is None,
            crab_reference_ranges=lab_ranges,
            slim_components=slim_components,
            calcium_import_dates={
                _CHEMISTRY_PAIRS[_SERUM_CALCIUM_FIELD]['value']:
                    lab_dates.get(_SERUM_CALCIUM_FIELD),
                _CHEMISTRY_PAIRS[_ALBUMIN_FIELD]['value']:
                    lab_dates.get(_ALBUMIN_FIELD),
            },
            calcium_reported_unusable=(
                _CORRECTED_CALCIUM_FIELD in lab_unusable
            ),
        )
        if retired_values:
            write_record_revisions(record, retired_values, changed_by='system')
        if settings.PROVISIONAL_DATA_ENABLED:
            # The second, provisional picture, in the same transaction so it is
            # as fresh as the record it overlays (docs/provisional_data_plan.md).
            from omop_core.services.provisional_record import write_provisional_pair
            write_provisional_pair(person, full_snapshot, record, user_edited)
        return record


def combine_b_symptoms(values) -> bool | None:
    """The composite B-symptoms answer from fever, night sweats and weight loss.

    Any present symptom is True, all three recorded absent is False, anything
    else is unknown. The real recompute and the provisional computation share it.
    """
    values = list(values)
    if any(v is True for v in values):
        return True
    if all(v is False for v in values):
        return False
    return None


def recompute_patient_record_fields(patient_info: PatientRecord, *, changed_fields=(),
                                    previous_values=None,
                                    pair_derived=(), derive_crab=False,
                                    crab_reference_ranges=None,
                                    crab_trigger_fields=None,
                                    slim_components=None,
                                    slim_trigger_fields=None,
                                    presence_trigger_fields=None,
                                    combined_trigger_fields=None,
                                    imwg_flc_component=_FLC_COMPONENT_UNSET,
                                    imwg_trigger_fields=None,
                                    derive_calcium_correction=True,
                                    calcium_import_dates=None,
                                    calcium_reported_unusable=False,
                                    calcium_authored_fields=None) -> PatientRecord:
    """Save aliases and calculations from the current record without reading OMOP facts.

    This does not advance derived_at/version: those describe the last full
    OMOP refresh, not the last edit of PatientRecord's own values.
    ``derive_crab`` re-derives ``meets_crab`` from the record's inputs even
    when none of them changed; a full refresh with no stated CRAB fact sets it.

    ``slim_components`` is the scan's per-criterion SLiM evidence, supplied by a
    caller that took the narrow read (the refresh, or a direct save that named a
    SLiM input). A generic caller passes None and the verdict stays an in-memory
    derivation, so naming a SLiM field does not itself acquire a history read.

    ``slim_trigger_fields`` narrows what counts as a SLiM write when the
    caller's ``changed_fields`` describes a broader write event. A shared-form
    autosave echoes every value; an unchanged SLiM echo is a written value, not
    an edit, and must not re-open the verdict.

    ``presence_trigger_fields`` does the same for the bone-presence column: a
    count write that did not change the value is an echo, and must not replace
    a migrated or fact-derived presence answer.

    ``combined_trigger_fields`` does the same for the two pregnancy answers: a
    shared-form autosave echoes every value, and an echoed NULL pair must not
    clear a legacy combined answer nobody changed (#3065).

    ``crab_trigger_fields`` does the same for the CRAB inputs: the shared-form
    writer sends every value it echoes, so an unchanged eGFR beside an
    unrelated edit must not re-derive a stated verdict.
    """
    from omop_core.services.pre_existing_conditions import (
        contradicts_no_pre_existing_conditions,
        supersede_no_preexisting_conditions,
    )
    from omop_core.services import pregnancy_status as pregnancy_answers
    # An explicit canonical write retires a pending source pair here, not in a
    # full refresh. Snapshot the pair columns before this function overwrites
    # them, so the entry it removes still leaves a revision row (#2426 review).
    pending_fields = set(patient_info.user_edited_fields or ())
    pair_entry_values = {
        field: getattr(patient_info, field, None)
        for field in _SOURCE_PAIR_FIELDS
        if field in pending_fields
    }
    # The category list is the evidence; an explicit "no conditions" answer cannot
    # stand beside it (#1988). Invalidate the answer rather than delete the list.
    if contradicts_no_pre_existing_conditions(
        patient_info.no_pre_existing_conditions, patient_info.preexisting_conditions,
    ):
        patient_info.no_pre_existing_conditions = None
    # A recorded category is also a more specific answer than a blanket "none",
    # so it withdraws the attestation that backed the flag (#1988).
    supersede_no_preexisting_conditions(patient_info)
    if 'date_of_birth' in changed_fields:
        # PatientRecord.save recalculates age when a DOB exists, but it must be
        # explicitly cleared first when the date and Person birth components
        # were removed.
        patient_info.patient_age = None

    pending_aliases = set(patient_info.user_edited_fields or [])
    # The combined pregnancy/lactation answer is computed now (#3065); a
    # marker from before the split would pin the legacy value over the two
    # answers for ever.
    pending_aliases.discard(pregnancy_answers.COMBINED_FIELD)
    pair_derived = set(pair_derived)
    # The hemoglobin source pair (#2318) is authoritative for the canonical
    # read-model while it is pending or is the only value present. A refresh
    # clears derived fields before extraction, so without this a failed or
    # missing projection would leave the pair on the record and the canonical
    # None — matching would silently read the wrong value.
    pair_pending = HEMOGLOBIN_PAIR in pending_aliases
    canonical_import = (HEMOGLOBIN_CANONICAL in changed_fields
                        and HEMOGLOBIN_CANONICAL not in pair_derived)
    if canonical_import:
        # An explicit canonical edit/import supersedes the pair; its unit is
        # not an independent user edit and must not outlive it.
        pending_aliases.discard(HEMOGLOBIN_PAIR)
        pending_aliases.discard(HEMOGLOBIN_UNIT)
    pair_recognised, pair_value = hemoglobin_canonical_from_pair(
        getattr(patient_info, HEMOGLOBIN_PAIR),
        getattr(patient_info, HEMOGLOBIN_UNIT),
    )
    canonical_now = getattr(patient_info, HEMOGLOBIN_CANONICAL)
    # An explicit canonical edit/clear is itself a pending user answer. A pair
    # that is no longer pending must not re-derive over it from a stale source
    # column: a legacy clear writes canonical None while the old source value can
    # survive until derivation, and the pair would otherwise resurrect it.
    canonical_pending = HEMOGLOBIN_CANONICAL in pending_aliases
    pair_authoritative = (
        not canonical_import and pair_recognised
        # An import may hold a value the canonical column cannot store; that is
        # a preserved legacy fact, not a read-model matching can consume.
        and hemoglobin_canonical_in_range(pair_value)
        and (pair_pending
             or (not canonical_pending
                 and (canonical_now is None
                      or same_number(pair_value, canonical_now))))
    )
    dependency_changed = set(changed_fields)
    if pair_authoritative:
        if not same_number(canonical_now, pair_value):
            setattr(patient_info, HEMOGLOBIN_CANONICAL, pair_value)
            dependency_changed.add(HEMOGLOBIN_CANONICAL)
        # The pair stays pending: the chosen unit is the patient's declaration
        # and derivation cannot reproduce it from a g/dL fact. Only an explicit
        # canonical import retires it (handled above).
    # Creatinine's source pair (#2318 follow-up): the canonical follows the pair
    # the patient typed rather than the inverse. It is a storage/projection
    # read-model — the CKD-EPI matcher reads the pair, because the canonical's
    # two decimals can move a threshold. Same precedence as hemoglobin: a
    # pending pair wins, an explicit canonical import/clear retires it.
    creatinine_pair_pending = CREATININE_PAIR in pending_aliases
    creatinine_canonical_import = (
        CREATININE_CANONICAL in changed_fields
        and CREATININE_CANONICAL not in pair_derived
    )
    if creatinine_canonical_import:
        pending_aliases.discard(CREATININE_PAIR)
        pending_aliases.discard(CREATININE_UNIT)
    creatinine_recognised, creatinine_pair_value = creatinine_canonical_from_pair(
        getattr(patient_info, CREATININE_PAIR),
        getattr(patient_info, CREATININE_UNIT),
    )
    creatinine_canonical_now = getattr(patient_info, CREATININE_CANONICAL)
    creatinine_canonical_pending = CREATININE_CANONICAL in pending_aliases
    creatinine_pair_authoritative = (
        not creatinine_canonical_import and creatinine_recognised
        and creatinine_canonical_in_range(creatinine_pair_value)
        and (creatinine_pair_pending
             or (not creatinine_canonical_pending
                 and (creatinine_canonical_now is None
                      or same_number(creatinine_pair_value, creatinine_canonical_now))))
    )
    if creatinine_pair_authoritative:
        if not same_number(creatinine_canonical_now, creatinine_pair_value):
            setattr(patient_info, CREATININE_CANONICAL, creatinine_pair_value)
            dependency_changed.add(CREATININE_CANONICAL)

    # The chemistry source pairs (#2318): albumin, serum calcium and total
    # bilirubin. Same contract as creatinine — the pair is what the record and
    # the matcher read, and the canonical is the normalised storage/projection
    # read-model, quantised to the column's one decimal.
    chemistry_pair_authoritative_canonicals = set()
    for canonical, spec in _CHEMISTRY_PAIRS.items():
        chemistry_pair = spec['value']
        chemistry_unit = spec['unit']
        chemistry_pair_pending = chemistry_pair in pending_aliases
        chemistry_canonical_import = (
            canonical in changed_fields and canonical not in pair_derived
        )
        if chemistry_canonical_import:
            pending_aliases.discard(chemistry_pair)
            pending_aliases.discard(chemistry_unit)
        chemistry_recognised, chemistry_pair_value = chemistry_canonical_from_pair(
            canonical,
            getattr(patient_info, chemistry_pair),
            getattr(patient_info, chemistry_unit),
        )
        chemistry_canonical_now = getattr(patient_info, canonical)
        chemistry_canonical_pending = canonical in pending_aliases
        chemistry_pair_authoritative = (
            not chemistry_canonical_import and chemistry_recognised
            and chemistry_canonical_in_range(canonical, chemistry_pair_value)
            and (chemistry_pair_pending
                 or (not chemistry_canonical_pending
                     and (chemistry_canonical_now is None
                          or same_number(chemistry_pair_value, chemistry_canonical_now))))
        )
        if chemistry_pair_authoritative:
            if not same_number(chemistry_canonical_now, chemistry_pair_value):
                setattr(patient_info, canonical, chemistry_pair_value)
                dependency_changed.add(canonical)
            chemistry_pair_authoritative_canonicals.add(canonical)

    # A direct edit of total calcium or albumin, or clearing the reported
    # corrected value, recomputes corrected calcium on the record itself. A
    # formula falls back only to a pair of results collected on the same day:
    # the pending pair dates are that evidence, and a single save that authored
    # both canonical entries is the legacy undated case. A reported corrected
    # value (the source pair or a canonical import) always wins.
    calcium_changed_fields = (
        set(changed_fields) if calcium_authored_fields is None
        else set(calcium_authored_fields)
    ) - set(pair_derived)
    corrected_canonical_import = (
        _CORRECTED_CALCIUM_FIELD in calcium_changed_fields
        and _CORRECTED_CALCIUM_FIELD not in pair_derived)
    calcium_canonical_fields = {
        _SERUM_CALCIUM_FIELD, _ALBUMIN_FIELD, _CORRECTED_CALCIUM_FIELD,
        _CHEMISTRY_PAIRS[_SERUM_CALCIUM_FIELD]['value'],
        _CHEMISTRY_PAIRS[_SERUM_CALCIUM_FIELD]['unit'],
        _CHEMISTRY_PAIRS[_ALBUMIN_FIELD]['value'],
        _CHEMISTRY_PAIRS[_ALBUMIN_FIELD]['unit'],
        _CORRECTED_CALCIUM_PAIR,
        _CHEMISTRY_PAIRS[_CORRECTED_CALCIUM_FIELD]['unit'],
    }
    calcium_formula_inputs = calcium_canonical_fields - {
        _CHEMISTRY_PAIRS[_CORRECTED_CALCIUM_FIELD]['unit'],
    }
    calcium_touched = bool(
        calcium_changed_fields & calcium_formula_inputs
        or (calcium_import_dates is not None
            and pending_fields & calcium_formula_inputs))
    if (derive_calcium_correction and calcium_touched
            and not corrected_canonical_import
            and not calcium_reported_unusable
            and _CORRECTED_CALCIUM_FIELD not in pending_fields
            and getattr(patient_info, _CORRECTED_CALCIUM_PAIR, None) is None):
        pending_sources = {
            source for source, spec in _CHEMISTRY_PAIRS.items()
            if spec['value'] in pending_aliases
        } | {
            source for source in (pending_fields & _SOURCE_PAIR_FIELDS)
        }
        pair_dates = {
            source: day for source, day in _stored_pair_dates(patient_info).items()
            if source in pending_aliases
        }
        entered_default = _entry_default_pair_sources(patient_info)
        imported_dates = calcium_import_dates or {}
        total_source = _CHEMISTRY_PAIRS[_SERUM_CALCIUM_FIELD]['value']
        albumin_source = _CHEMISTRY_PAIRS[_ALBUMIN_FIELD]['value']
        total_day = (None if total_source in entered_default
                     else pair_dates.get(total_source))
        if (total_day is None and total_source not in entered_default
                and total_source not in pending_aliases
                and _SERUM_CALCIUM_FIELD not in pending_fields):
            total_day = imported_dates.get(total_source)
        albumin_day = (None if albumin_source in entered_default
                       else pair_dates.get(albumin_source))
        if (albumin_day is None and albumin_source not in entered_default
                and albumin_source not in pending_aliases
                and _ALBUMIN_FIELD not in pending_fields):
            albumin_day = imported_dates.get(albumin_source)
        if total_day is not None or albumin_day is not None:
            same_day = total_day is not None and total_day == albumin_day
        else:
            same_day = bool(
                calcium_changed_fields & {
                    _SERUM_CALCIUM_FIELD, total_source,
                    _CHEMISTRY_PAIRS[_SERUM_CALCIUM_FIELD]['unit'],
                }
                and calcium_changed_fields & {
                    _ALBUMIN_FIELD, albumin_source,
                    _CHEMISTRY_PAIRS[_ALBUMIN_FIELD]['unit'],
                }
            )
        calculated = (
            corrected_calcium_from_pair(
                getattr(patient_info, _SERUM_CALCIUM_FIELD, None),
                getattr(patient_info, _ALBUMIN_FIELD, None),
            )
            if same_day else None
        )
        if not same_number(
                getattr(patient_info, _CORRECTED_CALCIUM_FIELD, None),
                calculated):
            setattr(patient_info, _CORRECTED_CALCIUM_FIELD, calculated)
            dependency_changed.add(_CORRECTED_CALCIUM_FIELD)

    # The same rule for the cell-count source pairs: the trial row edits
    # cells/µL (`absolute_neutrophile_count`, ...), and the canonical
    # thousands/µL column must follow it rather than the inverse.
    count_pair_authoritative = set()
    for source, spec in _COUNT_SOURCE_PAIRS.items():
        canonical = spec['canonical']
        source_pending = source in pending_aliases
        canonical_import = (canonical in changed_fields
                            and canonical not in pair_derived)
        if canonical_import:
            pending_aliases.discard(source)
            if spec.get('unit_field'):
                pending_aliases.discard(spec['unit_field'])
        unit = (getattr(patient_info, spec['unit_field'], None)
                if spec.get('unit_field') else spec['unit'])
        recognised, source_value = count_canonical_from_source(
            source, getattr(patient_info, source), unit,
        )
        canonical_now = getattr(patient_info, canonical)
        canonical_pending = canonical in pending_aliases
        authoritative = (
            not canonical_import and recognised
            and (source_pending
                 or (not canonical_pending
                     and (canonical_now is None
                          or same_number(source_value, canonical_now))))
        )
        if authoritative:
            if not same_number(canonical_now, source_value):
                setattr(patient_info, canonical, source_value)
                dependency_changed.add(canonical)
            count_pair_authoritative.add(canonical)
    for canonical, aliases in _LAB_FIELD_ALIASES.items():
        if canonical == _DIRECT_PAIR_FIELD:
            # The unitless mirror is always normalised to mg/dL. A pending alias
            # edit predates the pair contract and is left for the data audit
            # rather than silently reinterpreted.
            if _DIRECT_ALIAS_FIELD not in pending_aliases:
                _, alias_value = direct_bilirubin_units.alias_from_pair(
                    getattr(patient_info, _DIRECT_PAIR_FIELD),
                    getattr(patient_info, _DIRECT_UNIT_FIELD),
                )
                setattr(patient_info, _DIRECT_ALIAS_FIELD, alias_value)
            continue
        value = getattr(patient_info, canonical)
        if canonical == HEMOGLOBIN_CANONICAL and pair_authoritative:
            # The pair already supplies the canonical; copying it back would
            # replace the reader's chosen unit with g/dL.
            continue
        if canonical == CREATININE_CANONICAL and creatinine_pair_authoritative:
            # The pair already supplies the canonical, so it must not be copied
            # back (that would replace the reader's chosen unit with mg/dL). The
            # canonical's other legacy alias still has to follow the value.
            aliases = [alias for alias in aliases if alias != CREATININE_PAIR]
        if canonical in count_pair_authoritative:
            # The source count already supplies the canonical.
            continue
        if canonical in chemistry_pair_authoritative_canonicals:
            # The chemistry pair already supplies the canonical; copying it
            # back would replace the reader's chosen unit with the canonical
            # one. The canonical's other legacy alias still follows the value.
            aliases = [alias for alias in aliases
                       if alias != _CHEMISTRY_PAIRS[canonical]['value']]
        retire_aliases = canonical in changed_fields and canonical not in pair_derived
        skip_chemistry_units = False
        if (canonical == _CORRECTED_CALCIUM_FIELD
                and getattr(patient_info, _CORRECTED_CALCIUM_PAIR, None) is None
                and not retire_aliases
                and _CORRECTED_CALCIUM_FIELD not in pending_fields):
            # A formula-derived corrected calcium is a read-model only; it is
            # not a reported lab pair and must not start masquerading as one.
            aliases = []
            skip_chemistry_units = True
        if retire_aliases:
            # A new canonical edit supersedes an older pending edit to a field
            # that is now an alias — including the alias's chosen unit, which
            # arrives as a separate record field (#2318). A refresh without
            # such an edit must not erase the old user's value before its
            # conflict is reviewed.
            pending_aliases.difference_update(aliases)
            pending_aliases.difference_update(
                {f'{alias}_units' for alias in aliases})
        if (canonical == HEMOGLOBIN_CANONICAL and not retire_aliases
                and value is None and patient_info.hemoglobin_level_units
                and patient_info.hemoglobin_level_units.strip().casefold() != 'g/dl'):
            # An uncoded hemoglobin result in another unit is a legacy fact,
            # not a g/dL canonical value. Keep its number and recorded unit.
            continue
        for alias in aliases:
            if alias not in pending_aliases:
                setattr(patient_info, alias, _lab_alias_value(canonical, value))
        if skip_chemistry_units:
            unit_field = _CHEMISTRY_PAIRS[_CORRECTED_CALCIUM_FIELD]['unit']
            if unit_field not in pending_aliases:
                setattr(patient_info, unit_field, None)
        elif not any(alias in pending_aliases for alias in aliases):
            unit_updates = _lab_alias_units(canonical, value)
            if canonical == CREATININE_CANONICAL and creatinine_pair_authoritative:
                # The pair owns its own unit; only the ordinary alias is updated.
                unit_updates.pop(CREATININE_UNIT, None)
            if canonical in chemistry_pair_authoritative_canonicals:
                unit_updates.pop(_CHEMISTRY_PAIRS[canonical]['unit'], None)
            for unit_field, unit in unit_updates.items():
                setattr(patient_info, unit_field, unit)
    # A pending pair owns its canonical read-model: the pair is the reader's
    # input and the canonical follows it, so a canonical marker left by an
    # older edit must not outlive it. Otherwise, once a newer import retires
    # the pair, that stale marker would restore the old canonical over the new
    # result (#2426).
    for source, canonical in _SOURCE_PAIR_CANONICALS.items():
        if canonical != source and source in pending_aliases:
            pending_aliases.discard(canonical)
    patient_info.user_edited_fields = sorted(pending_aliases)
    # A pending pair's entered day lives only while the pair is pending: an
    # explicit canonical write or import retires both together (#2426).
    _forget_unedited_pair_dates(patient_info, pending_aliases)
    # Full refresh clears these before extraction. Direct edits need to clear
    # dependent results when an input is removed, without clearing other data.
    from omop_core.services.explicit_negative_answers import attested_value
    attested = attested_negative_fields(patient_info)
    explicit_hr = None
    if patient_info.hr_status and previous_values is not None:
        previous_er = previous_values.get('estrogen_receptor_status')
        previous_pr = previous_values.get('progesterone_receptor_status')
        old_derived_hr = _derive_hr_status(previous_er, previous_pr)
        # Only a derivation with a stored answer that differs from it can be
        # an explicit assessment: a derived Unknown is not one, and must clear
        # when the last inconclusive input is removed. A generic HR+/HR- that
        # matches the pre-v62 generic calculation beside receptors now deriving
        # an expression tier is stale previous-version output, not an imported
        # assessment; a stored answer that the old calculation could not have
        # produced (for example HR- beside a positive tier) stays explicit.
        if patient_info.hr_status != old_derived_hr:
            legacy_derivation = (
                patient_info.derivation_version < 62
                and (patient_info.derived_at is not None
                     or patient_info.derivation_version > 1)
            )
            stale_legacy_hr = (
                legacy_derivation
                and patient_info.hr_status == _legacy_derive_hr_status(
                    previous_er, previous_pr)
            )
            # Records below version 71 may hold a raw receptor label whose
            # old normalization derived this HR verdict; do not mistake it
            # for an explicit assessment when an edit makes it inconclusive.
            stale_pre_contract_hr = (
                patient_info.derivation_version < 71
                and patient_info.hr_status == _legacy_pre_contract_derive_hr_status(
                    previous_er, previous_pr)
            )
            if not stale_legacy_hr and not stale_pre_contract_hr:
                explicit_hr = patient_info.hr_status
    for result, inputs in {
        'hr_status': {'estrogen_receptor_status', 'progesterone_receptor_status'},
        'metastatic_status': {'distant_metastasis_stage'},
        'renal_adequacy_status': {'egfr_ml_min_173m2', 'serum_creatinine_mg_dl'},
        'no_active_infection_status': {'active_infection_status'},
        'no_other_active_malignancies': {'active_malignancies'},
    }.items():
        if inputs.intersection(changed_fields):
            if result == 'hr_status' and explicit_hr:
                continue
            # An explicit confirmation survives a source edit; a resulting
            # contradiction leaves its derived value unknown (None) until
            # reconciliation rather than confirming the negative.
            setattr(patient_info, result,
                    attested_value(patient_info, result) if result in attested else None)
    # `disease_slug` is what the descriptor names as computed from `disease`, so a
    # direct edit to the name has to move the slug here; the full refresh only
    # derives it from the OMOP condition, which a record-level edit does not touch.
    if 'disease' in changed_fields:
        # A cleared disease has no slug; leaving the previous one would keep a
        # machine-readable diagnosis the record no longer claims.
        patient_info.disease_slug = (
            _disease_name_to_slug(patient_info.disease) if patient_info.disease else None
        )

    from omop_core.services.flipi import (
        FLIPI_INPUT_FIELDS, assess_from_record, calculate_flipi,
    )
    assessment = assess_from_record(patient_info)
    if assessment is not None:
        # All five inputs are known: they are the assessment, and a stored
        # checklist is history.
        patient_info.flipi_score, patient_info.flipi_risk_category = assessment
    elif patient_info.flipi_score_options is not None:
        # Incomplete inputs: an explicitly assessed checklist is the historical
        # score. A missing input is not an absent risk factor, so do not read
        # the partial record as a lower score.
        try:
            patient_info.flipi_score, patient_info.flipi_risk_category = calculate_flipi(patient_info.flipi_score_options)
        except ValueError:
            patient_info.flipi_score = patient_info.flipi_risk_category = None
    elif ('flipi_score_options' in changed_fields
          or FLIPI_INPUT_FIELDS.intersection(changed_fields)):
        # An explicit legacy clear, or an input the computed score was based on
        # has been removed: the old number no longer describes the record. An
        # unrelated edit keeps a historical score that has no recorded factors.
        patient_info.flipi_score = patient_info.flipi_risk_category = None
    if patient_info.gelf_criteria_options is not None:
        patient_info.gelf_criteria_status = 'Met' if patient_info.gelf_criteria_options.strip() else 'Not Met'
    elif 'gelf_criteria_options' in changed_fields:
        patient_info.gelf_criteria_status = None
    # MM defining events are computed, but their source facts are ordinary
    # editable inputs. A direct edit to one of those inputs must move the verdict
    # now rather than leaving a stale result from the last OMOP refresh.
    if 'bone_lesions' in (
            dependency_changed if presence_trigger_fields is None
            else set(presence_trigger_fields)):
        # A genuine count edit owns the presence answer now: it follows a
        # recognised count answer, and an unknown or cleared value states no
        # presence. Only the presence marker is dropped; the count's own marker
        # stays, so an explicit clear survives until the projection represents
        # it (record-first) and the old fact cannot silently restore the count.
        component = _bone_lesions_component(patient_info.bone_lesions)
        patient_info.bone_lesion_presence = component
        pending = set(patient_info.user_edited_fields or ())
        pending.discard('bone_lesion_presence')
        patient_info.user_edited_fields = sorted(pending)
    clearance = _stored_decimal(patient_info.creatinine_clearance_ml_min, 1)
    crab_triggers = _CRAB_INPUT_TRIGGERS
    if clearance is not None and clearance > 0:
        # A usable recorded clearance decides the renal arm; an eGFR edit
        # cannot move the verdict, so it must not overwrite a stated CRAB fact
        # either. A 0 is a placeholder, which is why the rule falls back to
        # eGFR for it.
        crab_triggers = crab_triggers - {'egfr_ml_min_173m2'}
    triggers = changed_fields if crab_trigger_fields is None else crab_trigger_fields
    if derive_crab or crab_triggers.intersection(triggers):
        # A source-pair edit changes the canonical g/dL read-model without
        # being an explicit canonical write, so the verdict must follow it too.
        bounds = _crab_bounds_from_record(patient_info)
        if crab_reference_ranges is not None:
            bounds = crab_reference_ranges
        # A typed value carries no reference range: drop the old result's
        # bound rather than let an equal number adopt it later. An autosave
        # echo or date-only correction of an unchanged value is not an edit
        # and keeps its exact evidence; a pending pair with a changed value
        # is in the trigger set itself.
        cleared = {
            _CRAB_PAIR_TRIGGER_FIELDS.get(name, name) for name in triggers
        }
        if cleared.intersection(bounds):
            bounds = {field: entry for field, entry in bounds.items()
                      if field not in cleared}
            patient_info.crab_reference_bounds = _crab_bounds_json(bounds)
        patient_info.meets_crab = derive_meets_crab(patient_info, bounds)
    slim_inputs = MEETS_SLIM_INPUT_FIELDS.intersection(
        changed_fields if slim_trigger_fields is None else slim_trigger_fields
    )
    if slim_inputs:
        # `changed_fields` is the trigger: it decides whether the caller took
        # the narrow read. The overlay is what is still pending after
        # projection -- a confirmed projection is evidence the scan already
        # holds, not an override.
        slim_overrides = (
            set(patient_info.user_edited_fields or ()) & MEETS_SLIM_INPUT_FIELDS
        )
        patient_info.meets_slim = derive_meets_slim(
            patient_info,
            scan_components=slim_components,
            changed_fields=slim_overrides,
        )

    # Derive composite b_symptoms from the three individual B-symptom fields.
    # Only act when at least one individual field carries a value or was just
    # changed; an unrelated edit must not overwrite a previously stored
    # b_symptoms (same guard pattern as gelf_criteria_options above).
    _b_symptom_fields = ('b_symptom_fever', 'b_symptom_night_sweats', 'b_symptom_weight_loss')
    _vals = [getattr(patient_info, f) for f in _b_symptom_fields]
    if any(f in changed_fields for f in _b_symptom_fields) or any(v is not None for v in _vals):
        patient_info.b_symptoms = combine_b_symptoms(_vals)
    imwg_has_transient_evidence = (
        getattr(patient_info, '_flc_component', _FLC_COMPONENT_UNSET)
        is not _FLC_COMPONENT_UNSET
    )
    imwg_triggers = set(
        changed_fields if imwg_trigger_fields is None else imwg_trigger_fields)
    if imwg_has_transient_evidence or imwg_flc_component is not _FLC_COMPONENT_UNSET:
        recompute_imwg, imwg_component = True, imwg_flc_component
    elif IMWG_INPUT_FIELDS.intersection(imwg_triggers):
        # A named IMWG input changed without same-event evidence: do not pair
        # the display columns from possibly different draws.
        recompute_imwg, imwg_component = True, None
    else:
        recompute_imwg, imwg_component = False, _FLC_COMPONENT_UNSET
    pending_flc = (
        {'kappa_flc', 'lambda_flc', 'kappa_lambda_ratio'}
        & set(patient_info.user_edited_fields or ())
    )
    if (recompute_imwg and not imwg_has_transient_evidence
            and pending_flc and imwg_component is not _FLC_COMPONENT_UNSET):
        # A pending FLC edit is the record's current answer, not the older
        # same-event scan; do not let the historical pair revive a verdict.
        imwg_component = None
    _compute_derived_fields(
        patient_info, apply_formulas=False, recompute_imwg=recompute_imwg,
        flc_component=imwg_component, allow_stored_flc_fallback=False)
    # A direct edit that cleared both independent answers states that nothing
    # is recorded now; the legacy combined answer must not survive it. The
    # derivation keeps a record that never answered the two questions as it
    # was, so no stored self-assessment is turned into an inference. An echo
    # of the whole shared form is not an edit, so its own narrow trigger set
    # decides.
    combined_triggers = (
        changed_fields if combined_trigger_fields is None
        else combined_trigger_fields
    )
    if set(pregnancy_answers.COMBINED_INPUT_FIELDS) & set(combined_triggers):
        patient_info.no_pregnancy_or_lactation_status = pregnancy_answers.combine(
            patient_info.pregnancy_status, patient_info.breastfeeding_status,
        )
    _clear_overflowing_decimal_fields(patient_info)
    patient_info.save()
    # Model.save retains legacy calculations (notably BMI). Active formulas
    # remain the final authority, for both direct edits and full OMOP refreshes.
    formula_fields = _apply_active_field_formulas(patient_info)
    if formula_fields:
        concrete_names = {field.name for field in PatientRecord._meta.concrete_fields}
        updates = {
            field: getattr(patient_info, field) for field in formula_fields
            if field in concrete_names
        }
        if any(field not in concrete_names for field in formula_fields):
            updates['custom_fields'] = patient_info.custom_fields
        updates['updated_at'] = timezone.now()
        PatientRecord.objects.filter(pk=patient_info.pk).update(**updates)
    pending_fields = set(patient_info.user_edited_fields or ())
    retired_pairs = {
        field: value for field, value in pair_entry_values.items()
        if field not in pending_fields
    }
    if retired_pairs:
        write_record_revisions(patient_info, retired_pairs, changed_by='system')
    return patient_info


def _fits_column(patient_info: PatientRecord, field: str, value) -> bool:
    """Whether a mapped text value fits its column (#2290).

    One that doesn't is not written, and not cut either: cutting could change
    what it says. The field keeps what the extractors derived in this refresh,
    and the rest of the record still saves.
    """
    width = getattr(PatientRecord._meta.get_field(field), 'max_length', None)
    if not (width and isinstance(value, str) and len(value) > width):
        return True
    logger.warning(
        'Skipping overlong mapped value for person_id=%s field=%s (%s chars, max_length=%s)',
        patient_info.person_id, field, len(value), width,
    )
    return False


def _clear_overflowing_decimal_fields(patient_info: PatientRecord) -> None:
    """Leave an oversized derived decimal unset instead of losing the refresh.

    PostgreSQL reports only a generic numeric overflow at save time. Checking
    the integer portion against each model column's declared precision lets the
    remaining derived fields persist and names the field in logs, not its value
    (#2954). Values are checked after rounding to the column's stored scale, since
    a near-limit fraction can otherwise round up into an overflow.
    """
    for field in PatientRecord._meta.concrete_fields:
        if not isinstance(field, models.DecimalField):
            continue
        value = getattr(patient_info, field.attname)
        if value is None:
            continue
        try:
            decimal_value = Decimal(str(value))
            stored_value = decimal_value.quantize(
                Decimal(1).scaleb(-field.decimal_places),
                rounding=ROUND_HALF_UP,
            )
        except (InvalidOperation, ValueError):
            continue
        integer_digits = field.max_digits - field.decimal_places
        if not stored_value.is_finite() or stored_value.adjusted() + 1 > integer_digits:
            logger.warning(
                'Skipping overflowing derived value for person_id=%s field=%s '
                '(max_digits=%s decimal_places=%s)',
                patient_info.person_id, field.name,
                field.max_digits, field.decimal_places,
            )
            setattr(patient_info, field.attname, None)


# ---------------------------------------------------------------------------
# Section extractors — each returns a dict of {field_name: value}
# ---------------------------------------------------------------------------


# Alias -> the SNOMED code for that language. An alias table in server code, not
# a name lookup: resolution is still by (vocabulary_id, concept_code), which is
# the rule in docs/vocabularies.md and the defect in #812. The aliases match the
# prefixes on the flattened PatientRecord columns so the two cannot drift apart.
LANGUAGE_ALIASES = {
    'english': '297487008',
    'spanish': '297510001',
}


def _flatten_language_capabilities(capabilities_by_code):
    """Unroll {language: [capability, ...]} into the eight boolean columns.

    Three-valued, and the third value carries the weight. A language absent from
    the summary was never asked about, so its four columns stay None; a language
    present was asked about, so capabilities it does not list are False. That
    line is drawn per language rather than per person on purpose: knowing
    somebody speaks English says nothing about whether anyone asked them about
    Spanish, and treating it as an answer would manufacture negatives that a
    trial filter would then act on.

    Returns every one of the eight keys on every call, including None ones, so
    that clearing a person's languages resets the columns instead of leaving
    stale True values behind.

    Keyed on concept_code, not concept_name. Matching on the name meant a SNOMED
    release renaming "English language" blanked all four English columns while
    the rows sat there intact -- silently, and in the direction that makes a
    patient look unasked rather than erroring. LANGUAGE_ALIASES is the same
    table set_language_skills writes through, so the reader and the writer
    identify a language the same way.
    """
    from omop_core.models import SKILL_LEVEL_CHOICES

    capabilities = [value for value, _label in SKILL_LEVEL_CHOICES]
    flattened = {}
    for prefix, concept_code in LANGUAGE_ALIASES.items():
        held = capabilities_by_code.get(concept_code)
        for capability in capabilities:
            flattened[f'{prefix}_{capability}'] = (
                None if held is None else capability in held
            )
    return flattened

def _get_demographics(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)

    if snapshot.death:
        data['death_date'] = snapshot.death.death_date
        _trace(snapshot, 'death_date', snapshot.death)
    assertion = snapshot.death_date_assertion
    if assertion is not None:
        _trace(snapshot, 'death_date', assertion)
        from omop_core.services.omop_projection import CLEAR_VALUE
        if assertion.value_source_value == CLEAR_VALUE:
            data['death_date'] = None
        elif assertion.value_as_string:
            try:
                data['death_date'] = date.fromisoformat(assertion.value_as_string)
            except ValueError:
                pass

    if person.year_of_birth not in PERSON_YEAR_PLACEHOLDERS:
        month = person.month_of_birth
        day = person.day_of_birth
        if month and day:
            precision = 'day'
        elif month:
            precision = 'month'
        else:
            precision = 'year'
        try:
            data['date_of_birth'] = date(
                person.year_of_birth,
                month or 1,
                day or 1,
            )
        except ValueError:
            # OMOP permits partial dates and some imported rows contain an
            # invalid partial month/day. Keep the known year rather than
            # discarding the patient's age and DOB entirely.
            data['date_of_birth'] = date(person.year_of_birth, 1, 1)
            precision = 'year'
        data['date_of_birth_precision'] = precision

    gender_src = None
    if person.gender_concept:
        gender_src = person.gender_concept.concept_name.lower()
    elif person.gender_source_value:
        gender_src = person.gender_source_value.lower()
    if gender_src:
        if 'male' in gender_src and 'female' not in gender_src:
            data['gender'] = 'M'
        elif 'female' in gender_src:
            data['gender'] = 'F'
        else:
            data['gender'] = 'U'

    if person.race_concept and person.race_concept.concept_id != 0:
        data['race'] = person.race_concept.concept_name
    elif person.race_source_value and person.race_source_value != 'unknown':
        data['race'] = person.race_source_value
    data['race_other_detail'] = (
        person.race_other_detail
        if is_other_race(data.get('race'))
        else None
    )
    if person.ethnicity_concept and person.ethnicity_concept.concept_id != 0:
        data['ethnicity'] = person.ethnicity_concept.concept_name
    elif person.ethnicity_source_value and person.ethnicity_source_value != 'unknown':
        data['ethnicity'] = person.ethnicity_source_value

    # One entry per language with its capabilities grouped, not one per row.
    # Since #810 a person holds a row per capability, so the old per-row join
    # repeated the language name up to four times: "English language: speak,
    # English language: read, ...". Shares its formatter with
    # PatientRecord.get_languages_display so the two cannot disagree.
    # Fetched once and shared: the display string keys on concept_name and the
    # flattened columns key on concept_code, and querying for each put this
    # derivation over its query budget.
    language_rows = list(
        person.language_skills.select_related('language_concept').all())
    language_summary = person.get_language_skills_summary(language_rows)
    data['languages_skills'] = (
        format_language_skills(language_summary) if language_summary else None
    )
    data.update(_flatten_language_capabilities(
        person.get_language_capabilities_by_code(language_rows)))

    data.update({
        'email': person.email,
        'phone_number': person.phone_number,
        'facility_name': person.facility_name,
        'validated': person.validated,
        'validated_by': person.validated_by,
        'validation_date': person.validation_date,
        'suppress_demographics_for_others': person.suppress_demographics_for_others,
    })

    return data


def _get_location_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    # No snapshot usage — Location is a Person FK, not an OMOP scan.

    if person.location_id:
        try:
            location = Location.objects.get(location_id=person.location_id)
            data.update({
                'country': location.country,
                'region': location.state,
                'city': location.city,
                'postal_code': location.zip,
                'latitude': float(location.latitude) if location.latitude is not None else None,
                'longitude': float(location.longitude) if location.longitude is not None else None,
            })
        except Location.DoesNotExist:
            pass

    return data


# Clinical-interpretation aliases: raw OMOP condition concept names remapped to
# the canonical disease titles PRomop uses (ADR 0001).
# Keyed by lowercased concept name; only exact matches are remapped, so
# unrelated conditions pass through untouched.
_DISEASE_ALIASES = {
    'myeloma': 'Multiple Myeloma',
    'myeloma (disorder)': 'Multiple Myeloma',
    'multiple myeloma': 'Multiple Myeloma',
    'multiple myeloma (disorder)': 'Multiple Myeloma',
    'follicular lymphoma': 'Follicular Lymphoma',
    'follicular lymphoma (disorder)': 'Follicular Lymphoma',
    'chronic lymphocytic leukemia': 'Chronic Lymphocytic Leukemia',
    'chronic lymphocytic leukemia (disorder)': 'Chronic Lymphocytic Leukemia',
    'mantle cell lymphoma': 'Mantle Cell Lymphoma',
    'mantle cell lymphoma (disorder)': 'Mantle Cell Lymphoma',
    # Breast cancer — all common OMOP/SNOMED surface forms → single canonical title
    'breast cancer': 'Breast Cancer',
    'breast cancer (disorder)': 'Breast Cancer',
    'malignant neoplasm of breast': 'Breast Cancer',
    'malignant neoplasm of breast (disorder)': 'Breast Cancer',
    'carcinoma of breast': 'Breast Cancer',
    'carcinoma of breast (disorder)': 'Breast Cancer',
    'er|erbb2 breast cancer': 'Breast Cancer',
    'er|erbb2 breast cancer (disorder)': 'Breast Cancer',
}

# DiseaseCategory code → canonical title used by _canonicalize_disease.
# Hardcoded fallback for the original five categories; the dynamic lookup
# reads DiseaseCategoryChoice and covers curator-added categories (PC, PANC, …).
_CATEGORY_TITLES_FALLBACK = {
    'BC': 'Breast Cancer',
    'MM': 'Multiple Myeloma',
    'FL': 'Follicular Lymphoma',
    'CLL': 'Chronic Lymphocytic Leukemia',
    'MCL': 'Mantle Cell Lymphoma',
}

_category_titles_cache: dict[str, str] | None = None


def _category_titles() -> dict[str, str]:
    """Return published {code: label} from DiseaseCategoryChoice, cached.

    The hardcoded fallback applies only when the managed table is empty (e.g.
    test databases running with --no-migrations). An all-unpublished managed
    table yields an empty map rather than reviving legacy labels.
    """
    global _category_titles_cache
    if _category_titles_cache is not None:
        return _category_titles_cache
    try:
        from omop_core.models import DiseaseCategoryChoice
        rows = list(DiseaseCategoryChoice.objects.values_list('code', 'label', 'published'))
        if rows:
            result = {code: label for code, label, published in rows if published}
        else:
            result = dict(_CATEGORY_TITLES_FALLBACK)
    except DatabaseError:
        result = dict(_CATEGORY_TITLES_FALLBACK)  # Table may not exist during early migrations
    _category_titles_cache = result
    return _category_titles_cache


def invalidate_category_titles_cache():
    """Call after DiseaseCategoryChoice rows change."""
    global _category_titles_cache
    _category_titles_cache = None


def _is_context_only_disease(name):
    """Relevance to a cancer is not evidence the patient has that cancer."""
    return (name or '').strip().casefold().startswith((
        'family history', 'fh of ', 'fh:', 'at high risk', 'at increased risk',
        'at risk for ', 'at risk of ', 'risk of ', 'screening for ',
    ))


# One answer per name while a caller holds ``canonical_disease_names()``: the
# provisional pass asks for the same few cancer names over and over (one per
# condition row, per reader) and a curator's edit cannot land inside one pass.
# Outside it every call reads the table, as before.
_DISEASE_NAME_MEMO = contextvars.ContextVar('disease_name_memo', default=None)


@contextlib.contextmanager
def canonical_disease_names(names=()):
    """Memoize ``_canonicalize_disease`` inside the block; *names* are read in one query.

    A name outside the alias table costs one lookup. A pass that knows its names
    up front reads them together, so its cost does not grow with the number of
    distinct names.
    """
    memo = {}
    wanted = {name.strip() for name in names if name and name.strip()
              and name.strip().lower() not in _DISEASE_ALIASES}
    if wanted:
        try:
            from omop_core.models import DiseaseCategoryMapping
            lowered = {name.lower(): name for name in wanted}
            found = {}
            for row in (DiseaseCategoryMapping.objects.annotate(_lower=Lower('disease_name'))
                        .filter(_lower__in=list(lowered)).order_by('disease_name')):
                found.setdefault(row._lower, row)      # the first row, as ``.first()`` would take
            titles = _category_titles()
            for key in lowered:
                row = found.get(key)
                memo[key] = titles.get(row.category) if row else None
        except DatabaseError:
            memo.clear()      # Table may not exist during early migrations
    token = _DISEASE_NAME_MEMO.set(memo)
    try:
        yield
    finally:
        _DISEASE_NAME_MEMO.reset(token)


def _canonicalize_disease(name: str) -> str:
    """Map a raw OMOP condition concept name to EXACT's canonical disease title.

    Checks the in-code alias dict first (fast path), then falls back to the
    DiseaseCategoryMapping table for curator-maintained entries.
    Unrecognised names are returned unchanged (preserve, don't drop).
    """
    if not name or _is_context_only_disease(name):
        return name
    normalized = name.strip().lower()
    # Fast path: hardcoded aliases (most common names)
    alias = _DISEASE_ALIASES.get(normalized)
    if alias:
        return alias
    memo = _DISEASE_NAME_MEMO.get()
    if memo is not None and normalized in memo:
        return memo[normalized] or name         # None: no title, keep the caller's spelling
    # Fallback: consult the DiseaseCategoryMapping table
    title = None
    try:
        from omop_core.models import DiseaseCategoryMapping
        row = DiseaseCategoryMapping.objects.filter(disease_name__iexact=name.strip()).first()
        if row:
            title = _category_titles().get(row.category)
    except DatabaseError:
        pass  # Table may not exist during early migrations
    if memo is not None:
        memo[normalized] = title
    return title or name


SAMPLE_DISEASE_STATUS_SOURCE_VALUE = 'sample-patient-disease-status'


def meaningful_disease_status(value):
    return bool(value and value.strip().lower() not in {
        '', 'unknown', 'n/a', 'not recorded', 'not available', 'no matching concept',
    })


def condition_clinical_status(condition):
    """Read a condition's clinical status, including unmapped source values."""
    if condition is None:
        return None
    concept = condition.condition_status_concept
    name = (_usable_concept_name(concept) if condition.condition_status_concept_id else None)
    name = name or condition.condition_status_source_value
    if not meaningful_disease_status(name):
        return None
    name = name.strip().lower()
    if 'remission' in name:
        return 'remission'
    if 'relapse' in name or 'recur' in name:
        return 'relapse'
    if 'resolved' in name or 'inactive' in name:
        return 'resolved'
    if 'active' in name:
        return 'active'
    return name[:50]
# EXACT's canonical trial disease vocabulary (lowercased). These are the SUBMITTED values
# CB stores in PatientInfo.disease and in trials_trial.disease (the matcher compares them
# with disease__iexact) — i.e. the keys of CB's disease_utils.DISEASE_TITLE_TO_CODE, NOT the
# display labels ("Multiple Myeloma"). The CB profile-write path stores that value verbatim in
# condition_source_value. When a source value canonicalizes into this set it is a CB-authored
# disease and is preferred over the mapped concept_name in `_get_disease_data`, because a
# standard Condition concept can be a status/subtype variant (e.g. "Multiple myeloma in
# remission") that would not match the trial strings. FHIR-imported rows (source value = a code
# / free text) are not in this set and keep the existing concept-first behavior. Kept in sync
# with CB's disease vocabulary by hand (omop_core cannot import CB). [CB #625a, preserved
# through the dev back-merge]
_CANONICAL_DISEASES = frozenset({
    'multiple myeloma', 'follicular lymphoma', 'breast cancer',
    'chronic lymphocytic leukemia', 'mantle cell lymphoma',
})


def _condition_slug(condition) -> str:
    # Canonicalizing a name reads the curated disease categories, and the ranking
    # and the slug list both ask for every cancer's slug on each refresh: one
    # answer per row object, which lives as long as one snapshot.
    memo = condition.__dict__.get('_slug_memo')
    if memo is None:
        concept_name = _usable_concept_name(condition.condition_concept) if condition.condition_concept_id else None
        name = concept_name or condition.condition_source_value or ''
        memo = condition.__dict__['_slug_memo'] = (
            _disease_name_to_slug(_canonicalize_disease(name)) if name.strip() else '')
    return memo


def _cancers_with_lines(person, snapshot: OmopSnapshot, today) -> tuple[set, set]:
    """Disease slugs with a current line of therapy, and with any line (#1738).

    A line belongs to the cancer its Disease Episode names (#1739). A line
    with no Disease Episode, or one whose cancer is no longer on the record,
    belongs to the primary cancer, which here is the one the record held before
    this refresh: the row is still unsaved. Slugs are in the stored key form
    (``disease_key``), as Disease Episodes keep them.
    """
    if 'lines' not in snapshot.cancer_lines:
        from omop_core.services.disease_episodes import (
            disease_key, primary_disease_ids, primary_disease_slug, regimen_episodes, slug_of,
        )
        from omop_oncology.models import Episode

        diseases = {
            e.episode_id: slug_of(e)
            for e in Episode.objects.filter(person=person, episode_concept_id=CONCEPT_DISEASE_FIRST_OCCURRENCE)
        }
        lines = list(regimen_episodes(person).values_list('episode_parent_id', 'episode_end_date'))
        stored = primary_disease_slug(person)
        primary_ids = primary_disease_ids(person, stored) if diseases else set()
        owner = disease_key(stored)
        snapshot.cancer_lines['lines'] = [
            (diseases.get(parent, '') if parent is not None and parent not in primary_ids else owner, end)
            for parent, end in lines
        ]
    lines = snapshot.cancer_lines['lines']
    treated = {slug for slug, _ in lines if slug}
    current = {slug for slug, end in lines if slug and (end is None or end >= today)}
    return current, treated


def _primary_cancer_condition(person, snapshot: OmopSnapshot, cancers: list):
    """The cancer the record is about, among the person's cancer conditions (#1738).

    The most recent diagnosis is not enough: a cancer diagnosed later and since
    resolved would displace the one still being treated, taking its stage,
    biomarkers and lines of therapy with it. In order of preference:

    1. a cancer that is not resolved over one that is (ended, or a resolved,
       inactive, history-of or rule-out status);
    2. one with a current line of therapy;
    3. one with any line of therapy;
    4. one not in remission;
    5. the most recently diagnosed.

    ``cancers`` is newest first, so a single cancer costs no extra queries.
    """
    if len(cancers) < 2:
        return cancers[0] if cancers else None
    today = timezone.localdate()
    current, treated = _cancers_with_lines(person, snapshot, today)

    from omop_core.services.disease_episodes import disease_key

    def rank(condition):
        slug = disease_key(_condition_slug(condition))
        return (
            _condition_is_current(condition, today),
            slug in current,
            slug in treated,
            condition_clinical_status(condition) != 'remission',
            condition.condition_start_date or date.min,
            condition.condition_occurrence_id or 0,
        )

    return max(cancers, key=rank)


def _is_current_state_answer(cond):
    """A row a pinned current-state recipe wrote from a PatientRecord answer (#5521).

    It records that the patient answered Yes, dated the day they answered. It
    is not a diagnosis the record is about, so it must not become the primary
    cancer or the diagnosis date, which an EHR row for the same concept may.
    """
    from omop_core.services.write_descriptor import PINNED_PROJECTION_SOURCE_VALUES
    return cond.condition_source_value in PINNED_PROJECTION_SOURCE_VALUES

# Names a cancer without being one: a past cancer, a complication or symptom
# of one (#2181), a benign or uncertain growth, a test, a visit, an inherited
# risk or a worry, or "malignant" in its other sense (malignant hypertension).
# Shared with the PHR's diagnoses (HealthTree/ht-phr-one#119).
NOT_CANCER_NAME = re.compile(
    r'\bhistory of\b|\bh/o\b|\bdue to\b|\bsecondary to\b|\bbenign\b|uncertain behaviou?r|'
    r'\bscreening\b|\bsuspected\b|\brisk of\b|\bfear of\b|\bpredisposition\b|'
    r'\bpain\b|\bfatigue\b|\bcachexia\b|\bnausea\b|\bascites\b|\banx(iety|ious)\b|\ban(a)?emia (in|assoc)|'
    r'\bamyloidosis\b|\bneuropathy\b|\bfracture\b|\btumou?r lysis\b|\bcompression\b|'
    r'\beffusion\b|\bmorbidity\b|\bresearch study\b|'
    r'\bencounter\b|\bfollow.?up\b|\baftercare\b|\bchemotherapy\b|\btumou?r markers?\b|\btemplate\b|'
    r'\bsusceptibility\b|\bcounsell?ing\b|\brisk evaluation\b|\bhamartoma\b|'
    r'\bhypertension\b|\bhyperthermia\b|\bneuroleptic\b',
    re.IGNORECASE,
)

# A recorded diagnosis of plasma cell leukemia, the one diagnosis the
# `plasma_cell_leukemia` flag stands for (#2739). The flag is not a marrow
# plasma-cell count (LOINC 47082-2) and is not the MM category: PCL in
# remission and a secondary PCL are still PCL, so it is matched on the
# diagnosis name before any category canonicalization. Both spellings occur in
# imported source text; SNOMED's concept name uses the American one.
PLASMA_CELL_LEUKEMIA_NAME = re.compile(
    r'\bplasma[\s-]+cell\s+leu[ck]a?emia\b|\bplasmacytic\s+leu[ck]a?emia\b',
    re.IGNORECASE,
)
# The same diagnosis is not one when the name only raises or excludes it.
# Deliberately narrower than NOT_CANCER_NAME: "secondary to" and "due to" are
# how a genuine secondary PCL is spelled, and the SME decision counts it.
# A row that records a past PCL sets the flag (trials exclude any history), but
# it is not the record's current cancer: the primary selector has excluded it
# all along through NOT_CANCER_NAME.
PLASMA_CELL_LEUKEMIA_PAST_NAME = re.compile(
    r'\bhistory of\b|\bh/o\b',
    re.IGNORECASE,
)
PLASMA_CELL_LEUKEMIA_NOT_A_DIAGNOSIS = re.compile(
    r'\bsuspected\b|\bscreening\b|\brule[ds]? out\b|\brefuted\b|'
    r'\bnot diagnosed\b|\bdifferential\b',
    re.IGNORECASE,
)
# ICD-10-CM plasma cell leukemia: C90.1 and its remission/relapse children.
PLASMA_CELL_LEUKEMIA_ICD_CODES = frozenset({'C90.1', 'C90.10', 'C90.11', 'C90.12'})
# SNOMED CT "Plasma cell leukemia". A source-only row can carry just the code:
# the bulk FHIR import stores ``text or code``, and a vocabulary without the
# concept leaves ``condition_concept_id`` at 0.
PLASMA_CELL_LEUKEMIA_CONCEPT_CODE = '95210003'
# A row that says the diagnosis is only being considered (or has been refuted)
# is not a recorded diagnosis. Remission, resolved and "history of" still count:
# the SME decision is that a past PCL stays PCL, and trials exclude any history
# (#2739).
PLASMA_CELL_LEUKEMIA_RULED_OUT = (
    'rule out', 'ruled out', 'refuted', 'differential',
)

# A cancer that has spread to a site, naming the site and not the cancer
# (#2181). Metastatic melanoma or lung cancer name their cancer and are not
# matched.
METASTASIS_NAME = re.compile(
    r'\bmetasta\w*\s+(to|from)\b|\bmetastatic malignant neoplas|'
    r'\bsecondary (and unspecified )?malignant\b|\bmetastatic, nos\b',
    re.IGNORECASE,
)


def _condition_names(cond) -> tuple[str, str]:
    cname = (cond.condition_concept.concept_name or '').lower() if cond.condition_concept else ''
    return cname, (cond.condition_source_value or '').lower()


def _is_oncologic(cond):
    """Shared cancer predicate for the primary selector and scoped projections."""
    if cond.is_erroneous or _is_current_state_answer(cond):
        return False
    if getattr(cond, 'condition_role', 'main') == 'preexisting':
        # A non-cancer diagnosis demoted beside a cancer stays pre-existing
        # even if a free-text name happens to contain a cancer word (#3216).
        return False
    cname, src = _condition_names(cond)
    if _is_context_only_disease(cname) or _is_context_only_disease(src):
        return False
    if 'screening' in cname or (not cond.condition_concept_id and 'screening' in src):
        return False
    if NOT_CANCER_NAME.search(cname) or NOT_CANCER_NAME.search(src):
        return False
    # Both spellings occur in imported free text: a source-only row must be a
    # cancer for the PCL False branch (#2739) every bit as much as for the
    # primary selector, so the British forms are part of the vocabulary.
    return any(word in cname or word in src for word in (
        'cancer', 'neoplasm', 'malignant', 'lymphoma', 'lymphomata',
        'leukemia', 'leukaemia', 'myeloma', 'carcinoma', 'sarcoma',
        'tumor', 'tumour',
    ))


def _cancer_conditions(conditions) -> list:
    """The cancers on the record, in the order given.

    A metastasis stands in only when no cancer names its primary (#2181).
    """
    cancers = [c for c in conditions if _is_oncologic(c)]
    primaries = [c for c in cancers if not any(METASTASIS_NAME.search(n) for n in _condition_names(c))]
    return primaries or cancers


def _is_plasma_cell_leukemia(condition) -> bool:
    """Whether one recorded condition is a PCL diagnosis (#2739).

    A PCL row is a cancer even where `_is_oncologic` misses it (British
    "leukaemia" in an imported source spelling), so the match reads the names
    directly. A row known only by the SNOMED code counts too: an unresolved
    import keeps the code in the source value and leaves the concept at 0. It
    still honours the shared exclusions: an erroneous row, a pinned
    current-state answer, a ruled-out/refuted problem-list entry, and a name
    that says the diagnosis is historical or only suspected are not the
    diagnosis. A resolved or in-remission PCL does count.
    """
    if condition.is_erroneous or _is_current_state_answer(condition):
        return False
    # The FHIR sync stores clinicalStatus and verificationStatus on the row's
    # own columns, while other writers use the concept/source pair the helper
    # reads; a refuted row from either path is not a diagnosis.
    status = ' '.join(filter(None, (
        condition_clinical_status(condition),
        getattr(condition, 'condition_clinical_status', ''),
        getattr(condition, 'condition_verification_status', ''),
    ))).casefold()
    if any(marker in status for marker in PLASMA_CELL_LEUKEMIA_RULED_OUT):
        return False
    concept = condition.condition_concept if condition.condition_concept_id else None
    source_value = (condition.condition_source_value or '').strip()
    from omop_core.services.chronic_conditions import normalize_icd10cm
    icd_code = normalize_icd10cm(source_value)
    if (
        (getattr(concept, 'concept_code', '') or '').strip() == PLASMA_CELL_LEUKEMIA_CONCEPT_CODE
        or source_value == PLASMA_CELL_LEUKEMIA_CONCEPT_CODE
        or (icd_code is not None and icd_code in PLASMA_CELL_LEUKEMIA_ICD_CODES)
    ):
        return True
    for name in _condition_names(condition):
        if not name or _is_context_only_disease(name):
            continue
        if PLASMA_CELL_LEUKEMIA_NOT_A_DIAGNOSIS.search(name):
            continue
        if PLASMA_CELL_LEUKEMIA_NAME.search(name):
            return True
    return False


def _plasma_cell_leukemia(conditions) -> bool | None:
    """The PCL flag from the recorded diagnoses (#2739).

    True when any diagnosis is PCL -- remission and a secondary PCL count --
    False when another cancer is recorded and none of the diagnoses is PCL,
    and unknown when no cancer diagnosis is recorded at all.
    """
    if any(_is_plasma_cell_leukemia(c) for c in conditions):
        return True
    return False if _cancer_conditions(conditions) else None


def _get_disease_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)

    # snapshot.conditions is ordered -condition_start_date (newest first).
    cancers = _cancer_conditions(snapshot.conditions)
    # A PCL name that says "secondary to"/"due to" is not a cancer to the shared
    # name filter, but it is the record's diagnosis when no other cancer row
    # exists; it is an MM-category disease (#2739). A history-only row sets the
    # flag but is not the current cancer, so it is not promoted here.
    pcl_only = not cancers
    if pcl_only:
        cancers = [
            c for c in snapshot.conditions
            if _is_plasma_cell_leukemia(c)
            and not any(PLASMA_CELL_LEUKEMIA_PAST_NAME.search(name)
                        for name in _condition_names(c))
        ]
    cancer_condition = _primary_cancer_condition(person, snapshot, cancers)
    data['plasma_cell_leukemia'] = _plasma_cell_leukemia(snapshot.conditions)

    if cancer_condition:
        # Prefer source_value when concept is unmapped (id=0 / sentinel). [dev's helper]
        concept_name = _usable_concept_name(cancer_condition.condition_concept) if cancer_condition.condition_concept_id else None
        # CB #625a (preserved through the dev back-merge): a CB-authored profile edit stores the
        # canonical disease title verbatim in condition_source_value. The mapped concept_name can
        # be a status/subtype variant ("Multiple myeloma in remission") that does not match
        # EXACT's trial disease vocabulary, so when the source value IS a recognized canonical
        # disease, prefer it over the concept name. Non-CB rows (FHIR imports: source value is a
        # code or free text) are not recognized and keep the concept-first behavior.
        src = (cancer_condition.condition_source_value or '').strip()
        if pcl_only:
            # The curated category maps a PCL diagnosis to MM; a secondary-only
            # phrase canonicalizes to no alias, so name the category directly.
            raw_name = 'Multiple Myeloma'
        elif src and _canonicalize_disease(src).lower() in _CANONICAL_DISEASES:
            raw_name = src
        else:
            raw_name = concept_name or src or ''
        if raw_name:
            data['disease'] = _canonicalize_disease(raw_name)
            _trace(snapshot, 'disease', cancer_condition)
        if cancer_condition.condition_start_date:
            data['diagnosis_date'] = cancer_condition.condition_start_date
            data['diagnosis_date_precision'] = 'day'
            _trace(snapshot, 'diagnosis_date', cancer_condition)

    # Any condition for diagnosis_date fallback (earliest)
    if 'diagnosis_date' not in data:
        dated = [c for c in snapshot.conditions
                 if c.condition_start_date and not _is_current_state_answer(c)]
        if dated:
            earliest = min(dated, key=lambda c: c.condition_start_date)
            data['diagnosis_date'] = earliest.condition_start_date
            data['diagnosis_date_precision'] = 'day'
            _trace(snapshot, 'diagnosis_date', earliest)

    # condition_clinical_status — from condition_status_concept
    # snapshot.conditions is -start_date ordered, so first is most recent
    most_recent_condition = snapshot.conditions[0] if snapshot.conditions else None

    # With a cancer, its own status: a later, unrelated condition (a resolved
    # infection, say) says nothing about it.
    status_row = cancer_condition or most_recent_condition
    status = condition_clinical_status(status_row)
    if not status:
        rows = snapshot.obs_by_source.get(SAMPLE_DISEASE_STATUS_SOURCE_VALUE, ())
        status_row = next((o for o in rows if meaningful_disease_status(o.value_as_string)), None)
        status = status_row.value_as_string if status_row else None
    if status:
        data['condition_clinical_status'] = status
        _trace(snapshot, 'condition_clinical_status', status_row)

    # disease_slug — machine-readable ID derived from disease name
    disease_name = data.get('disease', '')
    if disease_name:
        data['disease_slug'] = _disease_name_to_slug(disease_name)
        _trace(snapshot, 'disease_slug', cancer_condition)

    # Every cancer on the record, primary first, so a patient with two cancers
    # is found under both (#2182). Same cancers the primary is chosen from.
    slugs = [data['disease_slug']] if data.get('disease_slug') else []
    for condition in cancers:
        if condition is cancer_condition:
            continue  # its slug is disease_slug, named by the rule above
        slug = _condition_slug(condition)
        if slug and slug not in slugs:
            slugs.append(slug)
    data['disease_slugs'] = slugs

    return data


_ACTIVE_CONDITION_ROOT_CODES = {
    'active_infection_status': '40733004',  # SNOMED CT: Infectious disease
    'active_malignancies': '363346000',     # SNOMED CT: Malignant neoplastic disease
}
_INACTIVE_CONDITION_STATUS_MARKERS = (
    'resolved', 'inactive', 'history of', 'rule out', 'ruled out',
)


_DESCENDANT_CACHE: dict[tuple[str, str], set[int] | None] = {}


def clear_descendant_cache() -> None:
    """Clear the SNOMED descendant cache.

    Called by vocabulary loaders after a successful load so that the next
    derivation reads fresh hierarchy from the database.  Also called by
    tests between cases to prevent cross-test pollution.
    """
    _DESCENDANT_CACHE.clear()


def _active_condition_descendant_ids(root_code: str) -> set[int] | None:
    """Return descendants of a loaded SNOMED condition root, including itself."""
    return _snomed_descendant_ids(root_code, 'Condition')


def _snomed_descendant_ids(root_code: str, domain_id: str) -> set[int] | None:
    """Return descendants of a loaded SNOMED root in *domain_id*, including itself.

    Numeric OMOP concept IDs vary with the loaded vocabulary release, so the
    stable SNOMED code is resolved at runtime.  ``None`` means the vocabulary
    hierarchy is unavailable; callers must preserve an unknown result rather
    than treating an incomplete vocabulary load as a negative finding.

    Results are cached at module level because the SNOMED hierarchy is static
    within a vocabulary release.  A miss (vocabulary not yet loaded) is
    intentionally *not* cached so that a later vocabulary load is picked up
    without a process restart; ``clear_descendant_cache()`` is called by the
    vocabulary loaders once the concepts are committed.
    """
    key = (root_code, domain_id)
    if key in _DESCENDANT_CACHE:
        return _DESCENDANT_CACHE[key]

    root = (
        Concept.objects.filter(
            vocabulary_id='SNOMED',
            concept_code=root_code,
            domain_id=domain_id,
            invalid_reason__isnull=True,
        )
        .only('concept_id')
        .first()
    )
    if root is None:
        return None
    descendants = set(
        ConceptAncestor.objects.filter(ancestor_concept_id=root.concept_id)
        .values_list('descendant_concept_id', flat=True)
    )
    descendants.add(root.concept_id)
    _DESCENDANT_CACHE[key] = descendants
    return descendants


# A Yes/No field answered by a performed procedure (#3066): any procedure in
# the SNOMED root's hierarchy makes it True. The absence of one is not a No --
# the field stays unknown until the patient answers -- so the reader never
# writes False. The patient's own answer is the field's approved mapping: a
# Yes projects a ProcedureOccurrence under the root concept, which this reader
# reads back; a No stays pending on the record (an occurrence cannot say No).
PERFORMED_PROCEDURE_ROOT_CODES = {
    'bone_imaging_result': '1343575007',  # SNOMED CT: Imaging of skeletal system
}


def _get_performed_procedure_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    """True for each field whose procedure hierarchy holds a performed procedure.

    A procedure counts when it is not entered in error and is not dated in the
    future (a scheduled study has not been performed). The patient's own answer
    is exempt from that gate: it is dated on the client's calendar day, which
    can be the server's tomorrow, and it states the imaging happened rather than
    scheduling it (#3184). Nothing is returned for a field whose root is not in
    the loaded vocabulary, nor for a field with no matching procedure: both
    leave the field unknown, never No.
    """
    snapshot = snapshot or _build_snapshot(person)
    today = timezone.localdate()
    from omop_core.services.write_descriptor import pinned_projection_source_value
    answer_keys = {pinned_projection_source_value(f) for f in PERFORMED_PROCEDURE_ROOT_CODES}
    performed = [
        proc for proc in snapshot.procedures
        if not proc.is_erroneous and proc.procedure_date
        and (proc.procedure_date <= today or proc.procedure_source_value in answer_keys)
    ]
    data = {}
    for field, root_code in PERFORMED_PROCEDURE_ROOT_CODES.items():
        ids = _snomed_descendant_ids(root_code, 'Procedure')
        if ids is not None and any(proc.procedure_concept_id in ids for proc in performed):
            data[field] = True
    return data


def _condition_is_current(condition: ConditionOccurrence, today: date) -> bool:
    """Apply the current-condition convention used by active projections."""
    if condition.is_erroneous or condition.condition_start_date > today:
        return False
    if condition.condition_end_date and condition.condition_end_date < today:
        return False
    status_parts = [
        getattr(condition.condition_status_concept, 'concept_name', None),
        condition.condition_status_source_value,
    ]
    status = ' '.join(part for part in status_parts if part).lower()
    return not any(marker in status for marker in _INACTIVE_CONDITION_STATUS_MARKERS)


def _get_active_condition_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    """Project current SNOMED infection and malignancy conditions onto PatientRecord.

    A condition is current when it has started, is not ended, and does not carry
    a resolved/inactive/history/rule-out status.  This is necessarily a
    convention because OMOP condition rows do not universally carry a status.
    """
    snapshot = snapshot or _build_snapshot(person)
    today = timezone.localdate()
    # A current-state answer row is the patient's Yes to one of the pinned
    # questions, not a diagnosis; it must not count as another active
    # malignancy or infection on top of the record's own history.
    current_conditions = [
        condition for condition in snapshot.conditions
        if _condition_is_current(condition, today) and not _is_current_state_answer(condition)
    ]
    data = {}

    infection_ids = _active_condition_descendant_ids(
        _ACTIVE_CONDITION_ROOT_CODES['active_infection_status']
    )
    if infection_ids is not None:
        infections = [condition for condition in current_conditions
                      if condition.condition_concept_id in infection_ids]
        data['active_infection_status'] = bool(infections)
        _trace(snapshot, 'active_infection_status', *infections)

    malignancies = malignancy_rows(current_conditions)
    if malignancies is not None:
        data['active_malignancies'] = sorted(malignancies)
        _trace(snapshot, 'active_malignancies',
               *(row for rows in malignancies.values() for row in rows))

    return data


def malignancy_rows(current_conditions) -> dict | None:
    """Name -> the conditions that give it, for ``active_malignancies``; None when the
    malignancy hierarchy is not loaded.

    *current_conditions* are already filtered to the current ones. Shared with the
    provisional pass, which runs it over provisional conditions and needs the rows
    to say which proposals decided each name.
    """
    malignancy_ids = _active_condition_descendant_ids(
        _ACTIVE_CONDITION_ROOT_CODES['active_malignancies']
    )
    if malignancy_ids is None:
        return None
    named = {}
    for condition in current_conditions:
        if condition.condition_concept_id in malignancy_ids:
            name = _usable_concept_name(condition.condition_concept)
            if name:
                named.setdefault(name, []).append(condition)
    return named


def _disease_name_to_slug(name: str) -> str:
    """Convert a disease concept name to a URL-friendly slug."""
    import re
    slug = name.lower()
    slug = re.sub(r'[^a-z0-9]+', '-', slug)
    slug = slug.strip('-')
    return slug[:100]


def recent_medications(drug_exposures) -> tuple[list, list]:
    """(names, rows) of the medications ``concomitant_medications`` lists.

    *drug_exposures* is ordered oldest first. Of the last ten rows, the five
    newest are taken, newest first, and a nameless one among them is dropped
    rather than replaced by an older row, so fewer than five names are possible. Shared with the
    provisional pass, which runs it over provisional rows only and needs the
    rows to say which proposals decided the field.
    """
    names, rows = [], []
    for drug in list(reversed(drug_exposures[-10:]))[:5]:
        name = _usable_concept_name(drug.drug_concept) or drug.drug_source_value
        if name:
            names.append(name)
            rows.append(drug)
    return names, rows


def _get_treatment_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)

    # An explicit confirmation is the only thing that makes the recorded line
    # count exact; without it the projection leaves the flag NULL (#1924).
    from omop_core.models import TherapyHistoryAttestation
    if TherapyHistoryAttestation.objects.filter(person=person).exists():
        data['therapy_history_complete'] = True

    drug_exposures = snapshot.drug_exposures  # already ordered by start_date, id
    from omop_core.services.medication_context import medication_contexts
    data['medication_contexts'] = {str(pk): values for pk, values in
        medication_contexts(person.pk, [row.pk for row in drug_exposures]).items()}

    current_meds, _ = recent_medications(drug_exposures)
    if current_meds:
        data['concomitant_medications'] = ', '.join(current_meds)

    # Therapy-line projections have one durable source of truth: persisted
    # Episode/EpisodeEvent groups.  Refresh must not invent an in-memory line
    # from DrugExposure rows; ARTEMIS (or another episode producer) owns that
    # transformation and persists it before this read model is refreshed.
    try:
        from omop_core.services.disease_episodes import primary_lines, regimen_episodes
        # A person with no line at all costs one query, as before #1739; the
        # primary cancer's Disease Episodes are only looked up when there are lines.
        if regimen_episodes(person).exists():
            # The flat therapy fields are the primary cancer's lines (#1739): a
            # second cancer's line 1 must not stand in for the first line here,
            # and trial eligibility counts prior lines for the cancer it matches.
            primary_slug = _get_disease_data(person, snapshot).get('disease_slug') or ''
            episodes = primary_lines(person, primary_slug).select_related(
                'episode_source_concept', 'episode_object_concept', 'detail').order_by('episode_number')
            if episodes.exists():
                return _get_treatment_data_from_episodes(person, data, episodes, drug_exposures, snapshot,
                                                         disease_slug=primary_slug)
    except Exception:
        pass

    # Record-only legacy MRD migration may leave an unparented line-local
    # status Observation when no Episode exists. Keep that answer readable on
    # refresh without inventing therapy lines; other line fields still stay
    # empty when no persisted episode exists.
    from omop_core.services.mrd_status import normalize_mrd_status
    unlinked_mrd: dict = {}
    if snapshot is not None:
        mrd_rows = [
            row for row in snapshot.observations
            if getattr(row, 'observation_event_id', None) is None
            and (row.observation_source_value or '').startswith('LOT-')
            and (row.observation_source_value or '').endswith('-mrd-status')
        ]
    else:
        mrd_rows = list(
            Observation.objects.filter(
                person=person, is_erroneous=False, confidence__isnull=True,
                observation_event_id__isnull=True,
                observation_source_value__startswith='LOT-',
                observation_source_value__endswith='-mrd-status',
            ).order_by('observation_date', 'observation_id')
        )
    for row in sorted(
            mrd_rows, key=lambda item: (
                getattr(item, 'observation_date', None) or date.min,
                getattr(item, 'observation_id', 0) or 0)):
        src = row.observation_source_value or ''
        try:
            lot_n = int(src.split('-')[1])
        except (IndexError, ValueError):
            continue
        try:
            status = normalize_mrd_status(row.value_as_string)
        except ValueError:
            continue
        if status:
            unlinked_mrd[lot_n] = status
    if 1 in unlinked_mrd:
        data['first_line_mrd_status'] = unlinked_mrd[1]
    if 2 in unlinked_mrd:
        data['second_line_mrd_status'] = unlinked_mrd[2]
    later_mrd_lots = sorted(k for k in unlinked_mrd if k >= 3)
    if later_mrd_lots:
        data['later_mrd_status'] = unlinked_mrd[later_mrd_lots[0]]

    # Deliberately leave all first-/second-/later-line fields absent when no
    # persisted episode exists.  refresh_patient_record clears those fields
    # first, so this also removes stale projections after an Episode is deleted.
    return data


# HemOnc regimen→component relationship ids. Direction: concept_id_1 is the
# HemOnc Regimen concept, concept_id_2 is a component drug concept.
_COMPONENT_RELATIONSHIP_IDS = HEMONC_COMPONENT_RELATIONSHIP_IDS

# Relationships used to level any drug concept to its standard/ingredient
# forms so consumers (EXACT/SoC) can match by plain concept_id overlap (#189):
# 'Maps to' reaches the standard concept (e.g. HemOnc drug → RxNorm), and
# 'Has ingredient' reaches ingredient granularity (clinical drug → ingredient,
# matching EXACT's TherapyComponent.omop_concept_id leveling).
_LEVELING_RELATIONSHIP_IDS = ('Maps to', 'Has ingredient')

# A live edge to a live target. Athena keeps retired relationships and concepts
# with invalid_reason set; following one would put an outdated drug into a
# patient's component ids, where it can satisfy or trip a trial criterion
# (#2764). Empty string counts as live, as in _standard_drug_targets.
_LIVE_EDGE_TO_LIVE_TARGET = (
    (Q(invalid_reason__isnull=True) | Q(invalid_reason=''))
    & (Q(concept_2__invalid_reason__isnull=True) | Q(concept_2__invalid_reason=''))
)


def _expand_component_ids(regimen_concept_ids, drug_concept_ids):
    """Expand one therapy line's inputs into a set of component drug concept_ids.

    regimen_concept_ids: HemOnc regimen concept_ids for the line (may be empty).
    drug_concept_ids: concept_ids from the line's backing DrugExposure rows.

    The returned set is the union of:
      1. HemOnc components of the regimen(s) via _COMPONENT_RELATIONSHIP_IDS,
         under the rules in lot_regimens.regimen_components,
      2. the exposure drug concept_ids themselves,
      3. 'Maps to' / 'Has ingredient' targets of (1) and (2) — ingredient leveling,
      4. 'Has ingredient' targets of the 'Maps to' targets from (3), covering
         HemOnc drug → RxNorm clinical drug → ingredient.

    Steps 1, 3 and 4 follow only live edges to live targets. The exposure ids in
    (2) are kept as recorded.

    At most 3 batched queries regardless of input size.
    """
    base = set()
    regimen_ids = {int(r) for r in (regimen_concept_ids or ()) if r}
    if regimen_ids:
        # Live edges only: a component edge whose target was retired must not
        # supply a drug (#2764). regimen_components applies the HemOnc
        # lone-target rule to the same live rows.
        edges = ConceptRelationship.objects.filter(
            _LIVE_EDGE_TO_LIVE_TARGET,
            concept_1_id__in=regimen_ids,
            relationship_id__in=_COMPONENT_RELATIONSHIP_IDS,
        ).values_list('concept_1_id', 'relationship_id',
                      'concept_2__concept_class_id', 'concept_2_id')
        for components in regimen_components(edges).values():
            base.update(components)
    base.update(int(d) for d in (drug_concept_ids or ()) if d)
    if not base:
        return set()

    hop1 = set(
        ConceptRelationship.objects.filter(
            _LIVE_EDGE_TO_LIVE_TARGET,
            concept_1_id__in=base,
            relationship_id__in=_LEVELING_RELATIONSHIP_IDS,
        ).values_list('concept_2_id', flat=True)
    )
    hop2 = set()
    if hop1:
        hop2 = set(
            ConceptRelationship.objects.filter(
                _LIVE_EDGE_TO_LIVE_TARGET,
                concept_1_id__in=hop1,
                relationship_id='Has ingredient',
            ).values_list('concept_2_id', flat=True)
        )
    return base | hop1 | hop2


def _latest_published_release_id():
    """The current published vocabulary release identity as a string, or None.

    Stamped into therapy-id provenance so a consumer knows which vocabulary
    release a regimen concept_id was resolved against. Returned as a **string** to
    match the documented API contract / frontend type (`lines_of_therapy.release_id`
    is a string). Until a content-addressed release id exists (ADR 0001), the value
    is the decimal string of the VocabularyRelease pk (e.g. "7"), not yet the
    `rel-...` shape the field comment shows as the eventual target.
    """
    try:
        from django.db.models import F
        from omop_core.models import VocabularyRelease
        pk = (VocabularyRelease.objects
              .filter(status='published')
              # published_at is nullable; nulls_last so a stray null-timestamp
              # published row can't sort ahead of a real one under DESC.
              .order_by(F('published_at').desc(nulls_last=True))
              .values_list('pk', flat=True)
              .first())
        return str(pk) if pk is not None else None
    except Exception:
        return None


def _asserted_line_name(episode):
    """The human name a caller gave an asserted line that records no drugs.

    'LOT-{n}' is the mirror the writer uses when nobody named the line, so it is
    not a name. Returning None keeps the projection honest instead of inventing
    "Unknown" as if it were a regimen.
    """
    value = (episode.episode_source_value or '').strip()
    if not value or value.upper() == f'LOT-{episode.episode_number}':
        return None
    return value


# A therapy line's own concept, read when nothing else resolves it (#2760).
#
# It carries meaning when it is a real vocabulary concept: valid, not flagged as
# a classification concept (standard_concept 'C'), and not local (a phrame-* or
# other non-Athena vocabulary, source 'HealthKey', or a local id range). A local
# quarantine concept is a placeholder minted for an unmatched name and must
# read as unresolved. The standard flag is not the test:
# a HemOnc Component and a SNOMED substance (cisplatin, 4301188, a catalog
# therapy id) are non-standard yet name a real therapy.
#
# It identifies the line when its domain is Drug or Procedure: the regimen
# catalog uses SNOMED procedures (surgery, a transplant) as therapy ids. A
# Measurement is a test, not a treatment. HemOnc concepts are decided by the
# HemOnc branch of the derivation, never here.
#
# It names one of the line's drugs when its domain is Drug. A HemOnc Component
# or a standard non-HemOnc concept (an RxNorm ingredient or drug product) is the
# drug itself. A non-standard non-HemOnc concept (a SNOMED substance such as
# cisplatin) names the standard drugs it 'Maps to', and none when it maps to
# none (an RxNorm brand name, a SNOMED substance class). Other HemOnc classes
# with domain Drug (Regimen, Regimen Class, Component Class, Route, Brand Name)
# are not one drug. A line that names no drug keeps its id all the same.
_LINE_IDENTITY_DOMAINS = frozenset({'Drug', 'Procedure'})
# Locally minted concepts that may still lack source='HealthKey' (an install
# that has not run `backfill_concept_source --apply`): the same evidence as that
# command's RULES -- a non-Athena vocabulary, a legacy mint range, or the OHDSI
# custom range.
# Migration 0388 renamed the project's own `HK-*` vocabularies to `phrame-*`.
_LOCAL_VOCABULARIES = frozenset({'LOCAL', 'sct', 'FHIR'})
_LEGACY_LOCAL_ID_RANGES = ((9_000_000, 9_099_999), (392_021_000, 392_022_000))


def _is_vocabulary_concept(concept) -> bool:
    if concept is None or getattr(concept, 'invalid_reason', None):
        return False
    if getattr(concept, 'standard_concept', None) == 'C':
        return False
    concept_id = getattr(concept, 'concept_id', None) or 0
    if concept_id >= LOCAL_CONCEPT_MIN_ID or any(lo <= concept_id <= hi for lo, hi in _LEGACY_LOCAL_ID_RANGES):
        return False
    vocabulary_id = getattr(concept, 'vocabulary_id', None) or ''
    return (not vocabulary_id.startswith(('phrame-', 'HK-')) and vocabulary_id not in _LOCAL_VOCABULARIES
            and getattr(concept, 'source', None) != 'HealthKey')


def _line_identity_concept(concept):
    """The line's own non-HemOnc concept, when it can stand as the line's id."""
    if (_is_vocabulary_concept(concept)
            and getattr(concept, 'vocabulary_id', None) != 'HemOnc'
            and getattr(concept, 'domain_id', None) in _LINE_IDENTITY_DOMAINS):
        return concept
    return None


def _line_own_drug_kind(concept):
    """How the line's own concept names one of its drugs: 'self' when it is the
    drug, 'mapped' when its standard 'Maps to' targets are, None otherwise."""
    if not _is_vocabulary_concept(concept) or getattr(concept, 'domain_id', None) != 'Drug':
        return None
    if getattr(concept, 'vocabulary_id', None) == 'HemOnc':
        return 'self' if getattr(concept, 'concept_class_id', None) == 'Component' else None
    return 'self' if getattr(concept, 'standard_concept', None) == 'S' else 'mapped'


def _standard_drug_targets(concept_ids):
    """concept_id -> its valid 'Maps to' targets that are standard, valid Drug concepts.

    One query for every line of the record. A concept with none (an RxNorm brand
    name, a SNOMED substance class) maps to nothing and names no drug.
    """
    targets: dict = {}
    if not concept_ids:
        return targets
    rows = (
        ConceptRelationship.objects
        .filter(concept_1_id__in=concept_ids, relationship_id='Maps to',
                concept_2__standard_concept='S', concept_2__domain_id='Drug')
        .filter(Q(invalid_reason__isnull=True) | Q(invalid_reason=''))
        .filter(Q(concept_2__invalid_reason__isnull=True) | Q(concept_2__invalid_reason=''))
        .values_list('concept_1_id', 'concept_2_id')
    )
    for source_id, target_id in rows:
        targets.setdefault(source_id, set()).add(target_id)
    return targets


def _is_asserted_regimen(concept) -> bool:
    """True only for a source-asserted HemOnc *regimen* concept — the one case a
    consumer is told it may trust without re-verifying.

    Requires a HemOnc, Regimen-class, standard, non-invalid concept. A HemOnc
    concept that is a component drug (not a Regimen), non-standard, or retired is
    NOT asserted: its id may still be used as the line's regimen, but the origin
    is reported as 'inferred' so a consumer verifies it. Guards the dangerous
    inferred→asserted direction.
    """
    return bool(
        concept is not None
        and getattr(concept, 'vocabulary_id', None) == 'HemOnc'
        and getattr(concept, 'concept_class_id', None) == 'Regimen'
        and getattr(concept, 'standard_concept', None) == 'S'
        and not getattr(concept, 'invalid_reason', None)
    )


def _prov_entry(concept_id, origin, release_id):
    """A therapy_ids_provenance entry, or None when there is nothing to record.

    origin is 'asserted' only when the source supplied a validated HemOnc regimen
    concept via Episode.episode_source_concept; otherwise 'inferred' (resolved by
    matching the line's drug-name set, or from a text/synthetic exposure backfill).
    """
    if not concept_id:
        return None
    return {'value': concept_id, 'origin': origin, 'release_id': release_id}
# HemOnc concept_class_id for drug-class ("type") concepts, e.g. Proteasome
# inhibitor / IMiD / anti-CD38. A drug's class membership is a 'Is a' edge
# (HemOnc Component --[Is a]--> Component Class); classes themselves chain to
# broader classes by the same edge. NOT concept_ancestor — a class's ancestry
# there is the regimens that *use* it, not its member drugs (ADR 0002 Phase 0).
_TYPE_CONCEPT_CLASS_ID = 'Component Class'
_TYPE_RELATIONSHIP_ID = 'Is a'
# Depth backstop for the class BFS. Real HemOnc class chains are ~2-3 deep
# (drug → narrow class → broad class); the cap only guards pathological graphs.
_CLASS_MAX_HOPS = 5


def _expand_class_ids(component_ids):
    """Derive therapy-class ("type") concept_ids for one line's components.

    Given the line's component drug concept_ids (as produced by
    _expand_component_ids — which includes the HemOnc Component seeds plus any
    'Maps to'/'Has ingredient'-leveled RxNorm concepts), follow HemOnc
    'Component --[Is a]--> Component Class' edges transitively, keeping only
    targets whose concept_class_id is 'Component Class' (the drug-class
    concepts). Non-class concepts in the input (e.g. leveled RxNorm ingredients)
    simply contribute no 'Is a → Component Class' edges and fall away. Sub-class
    chains (narrow class --Is a--> broader class) are followed so a patient
    carries *every* applicable class, not just the narrowest — matching how
    trial type criteria are authored.

    Bounded BFS: one query per hop, a visited set prevents cycles, and
    _CLASS_MAX_HOPS backstops any pathological graph. Returns a set of
    class concept_ids (never includes the seed component ids themselves).
    """
    def _class_parents(ids):
        # Exclude retired edges and retired class targets: Athena preserves
        # invalid_reason on historical rows, and an obsolete class id in a
        # patient's set would produce a false type-criterion match downstream.
        return set(
            ConceptRelationship.objects.filter(
                concept_1_id__in=ids,
                relationship_id=_TYPE_RELATIONSHIP_ID,
                concept_2__concept_class_id=_TYPE_CONCEPT_CLASS_ID,
                invalid_reason__isnull=True,
                concept_2__invalid_reason__isnull=True,
            ).values_list('concept_2_id', flat=True)
        )

    seed_size = len({int(c) for c in (component_ids or ()) if c})
    if not seed_size:
        return set()
    seen = {int(c) for c in (component_ids or ()) if c}
    classes = set()
    frontier = seen
    for _ in range(_CLASS_MAX_HOPS):
        new = _class_parents(frontier) - seen
        if not new:
            return classes          # graph fully resolved within the cap
        classes |= new
        seen |= new
        frontier = new
    # Cap reached with a non-empty frontier. Probe one more hop to tell
    # "chain ended exactly at the cap" (complete) from a genuine truncation —
    # only the latter is worth a warning. Never drop silently (project
    # convention): surface real truncations for triage.
    if _class_parents(frontier) - seen:
        logger.warning(
            "therapy-class BFS hit depth cap _CLASS_MAX_HOPS=%d with deeper "
            "'Is a' → Component Class ancestors still unexpanded (seed size %d, "
            "classes so far %d)",
            _CLASS_MAX_HOPS, seed_size, len(classes),
        )
    return classes


def _regimen_from_exposures(exposure_ids, de_info_by_id):
    """Resolve (display_name, concept_id, origin) from a LOT's backing DrugExposures.

    de_info_by_id maps drug_exposure_id -> (concept_id, vocabulary_id, name).

    This is the no-Episode inference path, so origin is 'inferred' for any
    resolved concept_id (None when nothing resolves) — never 'asserted'. Even a
    HemOnc regimen concept sitting on a DrugExposure is not a source assertion
    here: those rows can come from a text/synthetic backfill (e.g. breast-cancer
    enrichment, fill_org_analytics_gaps), not from the source's own regimen code.
    Only the Episode path's episode_source_concept is treated as asserted.

    If an exposure's drug_concept is itself a HemOnc concept, use it directly;
    otherwise a regimen resolved from the drug-name set, else the canonical
    regimen name, else the joined original concept names (preserving casing).
    """
    infos = [de_info_by_id[e] for e in exposure_ids if e in de_info_by_id]
    if not infos:
        return 'Unknown', None, None
    for concept_id, vocab_id, name in infos:
        if concept_id and vocab_id in ('HemOnc', 'phrame-regimen'):
            return name, concept_id, 'inferred'
    display_names = [name for _, _, name in infos]
    norm_key = {normalize_drug_name(n).lower().strip() for n in display_names}
    concept_id = get_regimen_concept_id(norm_key)
    if concept_id:
        concept = _cc_by_id(concept_id)
        if concept:
            return concept.concept_name, concept_id, 'inferred'
    regimen_name = get_regimen_name(norm_key)
    if regimen_name:
        return regimen_name, concept_id, ('inferred' if concept_id else None)
    return ' + '.join(display_names), concept_id, ('inferred' if concept_id else None)


def _apply_inferred_lots(data: dict, lots, drug_exposures=None) -> None:
    """Map in-memory inferred LOTs onto first/second/later therapy fields."""
    data['therapy_lines_count'] = len(lots)

    # Bulk-resolve (concept_id, vocabulary_id, name) for every exposure across
    # all lots. concept.vocabulary_id is the FK's string PK — no extra join.
    exp_ids = [eid for lot in lots for eid in lot.exposure_ids]
    exp_id_set = set(exp_ids)
    de_info_by_id = {}
    if exp_ids:
        exposures = drug_exposures
        if exposures is None:
            exposures = (
                DrugExposure.objects
                .filter(drug_exposure_id__in=exp_ids, confidence__isnull=True)
                .select_related('drug_concept')
            )
        for de in exposures:
            if de.drug_exposure_id not in exp_id_set:
                continue
            name = _usable_concept_name(de.drug_concept)
            if name:
                de_info_by_id[de.drug_exposure_id] = (
                    de.drug_concept.concept_id,
                    de.drug_concept.vocabulary_id,
                    name,
                )
            else:
                de_info_by_id[de.drug_exposure_id] = (None, None, de.drug_source_value or 'Unknown')

    release_id = _latest_published_release_id()
    prov: dict = {}
    later = []
    later_ids = []
    later_origins = []
    later_components = set()
    all_components = set()
    later_classes = set()
    all_classes = set()
    for lot in lots:
        name, concept_id, origin = _regimen_from_exposures(lot.exposure_ids, de_info_by_id)
        exposure_concept_ids = [
            de_info_by_id[e][0]
            for e in lot.exposure_ids
            if e in de_info_by_id and de_info_by_id[e][0]
        ]
        components = _expand_component_ids(
            [concept_id] if concept_id else [], exposure_concept_ids,
        )
        all_components |= components
        classes = _expand_class_ids(components)
        all_classes |= classes
        start = str(lot.start) if lot.start else None
        end = str(lot.end) if lot.end else None
        if lot.lot_number == 1:
            data['first_line_therapy'] = name
            data['first_line_therapy_id'] = concept_id
            data['first_line_component_ids'] = sorted(components)
            data['first_line_therapy_type_ids'] = sorted(classes)
            data['first_line_date'] = start
            data['first_line_start_date'] = start
            data['first_line_end_date'] = end
            if concept_id:
                prov['first_line_therapy_id'] = _prov_entry(concept_id, origin, release_id)
        elif lot.lot_number == 2:
            data['second_line_therapy'] = name
            data['second_line_therapy_id'] = concept_id
            data['second_line_component_ids'] = sorted(components)
            data['second_line_therapy_type_ids'] = sorted(classes)
            data['second_line_date'] = start
            data['second_line_start_date'] = start
            data['second_line_end_date'] = end
            if concept_id:
                prov['second_line_therapy_id'] = _prov_entry(concept_id, origin, release_id)
        else:  # lot_number >= 3
            later_components |= components
            later_classes |= classes
            if not data.get('later_therapy'):
                data['later_therapy'] = name
                data['later_date'] = start
                data['later_start_date'] = start
                data['later_end_date'] = end
            # Carry the actual line number, per-line concept_id (may be None when
            # the regimen did not resolve) and origin so the structured
            # lines_of_therapy payload keeps the true line number, pairs each
            # later line with its own id, and reports per-line asserted/inferred.
            later.append({'lineNumber': lot.lot_number, 'therapy': name,
                          'startDate': start, 'endDate': end,
                          'concept_id': concept_id, 'origin': origin})
            if concept_id:
                later_ids.append(concept_id)
                later_origins.append(origin)
    if later:
        data['later_therapies'] = later
    if later_ids:
        data['later_therapy_ids'] = later_ids
        # Field-level provenance is a single origin for the aggregate list, so
        # report 'asserted' only when every resolved later line is asserted —
        # never over-claim assertion for a mixed set. Per-line origins live in
        # later_therapies for the payload's per-line regimen_source.
        _later_origin = 'asserted' if later_origins and all(o == 'asserted' for o in later_origins) else 'inferred'
        prov['later_therapy_ids'] = {'value': later_ids, 'origin': _later_origin, 'release_id': release_id}
    if later_components:
        data['later_component_ids'] = sorted(later_components)
    if all_components:
        data['therapy_component_ids'] = sorted(all_components)
    if prov:
        data['therapy_ids_provenance'] = prov
    if later_classes:
        data['later_therapy_type_ids'] = sorted(later_classes)
    if all_classes:
        data['therapy_type_ids'] = sorted(all_classes)


def _get_treatment_data_from_episodes(person, data, episodes, drug_exposures, snapshot: OmopSnapshot = None,
                                      *, disease_slug: str = ''):
    """Use Episode records for structured therapy line grouping."""
    try:
        from omop_oncology.models import EpisodeEvent
        from omop_core.services.lot_regimens import get_regimen_concept_id
    except ImportError:
        return data

    # ── Bulk-fetch EpisodeEvents and DrugExposures for all episodes ────────
    # Replaces per-episode queries with 2 total queries.
    all_episode_ids = [e.episode_id for e in episodes]

    ee_by_episode: dict = {}
    for ee in EpisodeEvent.objects.filter(
        episode_id__in=all_episode_ids,
        episode_event_field_concept_id=CONCEPT_DRUG_EXPOSURE_FIELD,
    ).values('episode_id', 'event_id'):
        ee_by_episode.setdefault(ee['episode_id'], []).append(ee['event_id'])

    # #1924: a line whose composition is unknown is still a line. Only the
    # canonical writer asserts one, so a dangling header from a partial import
    # or a direct caller is still ignored rather than counted as treatment.
    from omop_oncology.models import TherapyLineAssertion
    assertion_states = dict(
        TherapyLineAssertion.objects
        .filter(episode_id__in=all_episode_ids)
        .values_list('episode_id', 'state')
    )

    all_event_ids = [eid for ids in ee_by_episode.values() for eid in ids]
    de_by_id: dict = {
        de.drug_exposure_id: de
        for de in DrugExposure.objects.filter(person=person, is_erroneous=False, confidence__isnull=True,
                                              drug_exposure_id__in=all_event_ids).select_related('drug_concept')
    } if all_event_ids else {}

    # ── First pass: compute drug name sets and regimen concept_ids ─────────
    # No additional DB queries here — episode_source_concept already loaded via select_related.
    episode_rows: list = []  # (episode, drugs_in_episode, concept_id)
    needed_concept_ids: set = set()

    for episode in episodes:
        event_ids = ee_by_episode.get(episode.episode_id, [])
        # An Episode only represents a therapy line when the canonical writer
        # asserted it, or when its backing events are persisted. A dangling
        # header row is neither (#1924).
        state = assertion_states.get(episode.episode_id)
        if state == TherapyLineAssertion.RETRACTED:
            # Retracted: the patient or clinician withdrew the claim that this
            # line happened. Any exposures it linked are not deleted, but they
            # no longer make it a therapy line.
            continue
        asserted = state == TherapyLineAssertion.ASSERTED
        if not event_ids and not asserted:
            continue
        drugs_in_episode = [de_by_id[eid] for eid in event_ids if eid in de_by_id]
        if not drugs_in_episode and not asserted:
            continue

        drug_name_set = {
            normalize_drug_name(n)
            for de in drugs_in_episode
            for n in [_usable_concept_name(de.drug_concept)]
            if n
        }
        # Drug source values (regimen names set by import handler) as fallback
        source_value_set = {
            de.drug_source_value.strip()
            for de in drugs_in_episode
            if de.drug_source_value and de.drug_source_value.strip()
        }

        # Prefer HemOnc concept already joined via select_related; if the attached
        # concept is from a different vocabulary (e.g. a generic Drug domain fallback),
        # it does not represent the MM regimen — skip it and resolve from drug names.
        concept_id = None
        origin = None
        src_concept = episode.episode_source_concept
        if (episode.episode_source_concept_id and src_concept and
                getattr(src_concept, 'vocabulary_id', None) == 'HemOnc'):
            concept_id = episode.episode_source_concept_id
            # Only a validated HemOnc Regimen concept is 'asserted'; a HemOnc
            # component / non-standard / retired source concept keeps the id but
            # is reported 'inferred' — never over-claim assertion.
            origin = 'asserted' if _is_asserted_regimen(src_concept) else 'inferred'
        elif drug_name_set:
            concept_id = get_regimen_concept_id(drug_name_set)
            if concept_id:
                origin = 'inferred'  # resolved by matching the line's drug names
        # Fallback: treat each drug_source_value as an abbreviated regimen name
        if not concept_id and source_value_set:
            for sv in source_value_set:
                cid = get_regimen_concept_id_by_name(sv)
                if cid:
                    concept_id = cid
                    origin = 'inferred'
                    break
        # Last resort: an enrichment-built episode carries the (derived) regimen in
        # episode_object_concept, not the source slot (#362). When the name fallbacks
        # can't recover it — e.g. a FHIR regimen with a valid concept_id but a display
        # name outside the alias table — take it from the object slot so the record
        # doesn't silently lose its regimen id. Always 'inferred' (object ≠ a source
        # assertion), never 'asserted'.
        if not concept_id:
            obj = episode.episode_object_concept
            if (episode.episode_object_concept_id and obj
                    and getattr(obj, 'vocabulary_id', None) == 'HemOnc'
                    and getattr(obj, 'concept_class_id', None) == 'Regimen'):
                concept_id = episode.episode_object_concept_id
                origin = 'inferred'
        # Last of all, the source concept itself when it is a drug or a procedure
        # (#2760). Taken only when nothing above resolved, so a regimen found from
        # the linked drugs' names still wins over it. Otherwise the source concept
        # is the writer's statement of what the line is, and linked exposures that
        # resolve no regimen do not unseat it; on the reverse-sync they are linked
        # by an open-ended date window and may belong to other care. Never
        # 'asserted': it is not a validated HemOnc regimen.
        if not concept_id and _line_identity_concept(src_concept):
            concept_id = episode.episode_source_concept_id
            origin = 'inferred'

        if concept_id:
            needed_concept_ids.add(concept_id)
        episode_rows.append((episode, drugs_in_episode, concept_id, source_value_set, origin))

    # ── Bulk-fetch Concept names in one query ──────────────────────────────
    # Concept rows already loaded via select_related are re-used directly.
    # Filter the sentinel so concept 0 / 'No matching concept' never reaches
    # therapy labels (#480, follow-up to #458).
    concept_name_map: dict = {
        ep.episode_source_concept_id: name
        for ep in episodes
        if ep.episode_source_concept_id and ep.episode_source_concept
        for name in [_usable_concept_name(ep.episode_source_concept)]
        if name
    }
    to_fetch = needed_concept_ids - set(concept_name_map)
    if to_fetch:
        concept_name_map.update(
            (c.concept_id, name)
            for c in Concept.objects.filter(concept_id__in=to_fetch).only('concept_id', 'concept_name')
            for name in [_usable_concept_name(c)]
            if name
        )

    # ── Bulk-fetch maintenance flags for all episodes ──────────────────────
    from omop_oncology.models import TherapyLineExposure
    maint_exposure_ids = set(
        TherapyLineExposure.objects
        .filter(episode_id__in=all_episode_ids, is_maintenance=True)
        .values_list('drug_exposure_id', flat=True)
    )

    # ── Second pass: populate data dict ───────────────────────────────────
    release_id = _latest_published_release_id()
    prov: dict = {}
    later_origins = []
    therapy_line_numbers = set()
    later_components = set()
    all_components = set()
    later_classes = set()
    all_classes = set()

    own_drug_targets = _standard_drug_targets({
        episode.episode_source_concept_id
        for episode, *_rest in episode_rows
        if _line_own_drug_kind(episode.episode_source_concept) == 'mapped'
    })
    for episode, drugs_in_episode, concept_id, source_value_set, origin in episode_rows:
        lot = episode.episode_number
        if lot is None:
            continue
        therapy_line_numbers.add(lot)

        # Nullify dangling FK concept_ids (not in Concept table)
        if concept_id and concept_id not in concept_name_map:
            concept_id = None
            origin = None

        # Component drug concept_ids for this line: HemOnc regimen expansion
        # unioned with the line's exposure drug concepts, leveled to ingredients.
        # A line whose own concept is a single drug lists that drug too (#2760):
        # with no exposures recorded it would otherwise offer no component.
        line_drug_ids = [de.drug_concept_id for de in drugs_in_episode if de.drug_concept_id]
        own_kind = _line_own_drug_kind(episode.episode_source_concept)
        if own_kind == 'self':
            line_drug_ids.append(episode.episode_source_concept_id)
        elif own_kind == 'mapped':
            line_drug_ids.extend(own_drug_targets.get(episode.episode_source_concept_id, ()))
        components = _expand_component_ids(
            [concept_id] if concept_id else [],
            line_drug_ids,
        )
        all_components |= components
        # Therapy-class ("type") concept_ids for this line (ADR 0002).
        classes = _expand_class_ids(components)
        all_classes |= classes

        if concept_id:
            drug_names = concept_name_map[concept_id]
        elif not drugs_in_episode:
            # An asserted line with no recorded drugs: its name is what the
            # caller wrote, not a drug list it never supplied (#1924).
            drug_names = _asserted_line_name(episode) or 'Unknown'
        else:
            # Try regimen name resolution: drug concept names first, then source values
            from omop_core.services.lot_regimens import get_regimen_name
            _drug_cnames = [normalize_drug_name(n) for de in drugs_in_episode for n in [_usable_concept_name(de.drug_concept)] if n]
            _regimen_name = get_regimen_name({n.lower().strip() for n in _drug_cnames}) if _drug_cnames else None
            # Retry per source value only for a single-drug line. This asks about
            # one value at a time, so on a combination every answer is about one
            # of its drugs -- which is how a line of bortezomib and lenalidomide
            # came to read "Lenalidomide monotherapy" (#642). The multi-drug guard
            # inside get_regimen_name cannot see that from a one-element set.
            if not _regimen_name and len({n.lower().strip() for n in _drug_cnames}) <= 1:
                for sv in source_value_set:
                    _regimen_name = get_regimen_name({sv.lower()})
                    if _regimen_name:
                        break
            # A single source value may itself be the regimen as written ("VRd"),
            # so it is worth more than a joined list. Several of them are not:
            # `next(iter(...))` over a set picks an arbitrary one and silently
            # drops the rest, which relabelled the same combination as
            # "bortezomib". Name every drug instead, in a stable order.
            _single_source = (
                next(iter(source_value_set)) if len(source_value_set) == 1 else None
            )
            drug_names = (
                _regimen_name
                or _single_source
                or ' + '.join(sorted(source_value_set or _drug_cnames))
                or 'Unknown'
            )

        start_date = str(episode.known_start_date) if episode.known_start_date else None
        end_date = str(episode.episode_end_date) if episode.episode_end_date else None
        maint_drugs = [
            _usable_concept_name(de.drug_concept) or de.drug_source_value
            for de in drugs_in_episode if de.pk in maint_exposure_ids
        ]
        has_maintenance = bool(maint_drugs)

        if lot == 1:
            data['first_line_therapy'] = drug_names
            data['first_line_therapy_id'] = concept_id
            data['first_line_component_ids'] = sorted(components)
            data['first_line_therapy_type_ids'] = sorted(classes)
            data['first_line_date'] = start_date
            data['first_line_start_date'] = start_date
            if end_date:
                data['first_line_end_date'] = end_date
            if concept_id:
                prov['first_line_therapy_id'] = _prov_entry(concept_id, origin, release_id)
        elif lot == 2:
            data['second_line_therapy'] = drug_names
            data['second_line_therapy_id'] = concept_id
            data['second_line_component_ids'] = sorted(components)
            data['second_line_therapy_type_ids'] = sorted(classes)
            data['second_line_date'] = start_date
            data['second_line_start_date'] = start_date
            if end_date:
                data['second_line_end_date'] = end_date
            if concept_id:
                prov['second_line_therapy_id'] = _prov_entry(concept_id, origin, release_id)
        elif lot >= 3:
            later_components |= components
            if concept_id:
                later_origins.append(origin)
            later_classes |= classes
            later = data.get('later_therapies', [])
            # Keep the true episode line number, per-line concept_id (may be None
            # for an unresolved regimen) and origin so lines_of_therapy renders
            # the correct line number, pairs each later line with its own id, and
            # reports per-line asserted/inferred.
            entry = {'lineNumber': lot, 'therapy': drug_names,
                     'startDate': start_date, 'endDate': end_date, 'origin': origin,
                     'concept_id': concept_id}
            if has_maintenance:
                entry['has_maintenance'] = True
                entry['maintenance_drugs'] = maint_drugs
            later.append(entry)
            data['later_therapies'] = later
            if concept_id:
                ids = data.get('later_therapy_ids') or []
                ids.append(concept_id)
                data['later_therapy_ids'] = ids
            if not data.get('later_therapy'):
                data['later_therapy'] = drug_names
            # The first later line's start even when it is not known: a later
            # line's would stand beside this one's therapy and end date.
            data.setdefault('later_date', start_date)
            data.setdefault('later_start_date', start_date)
            if end_date and not data.get('later_end_date'):
                data['later_end_date'] = end_date

    if therapy_line_numbers:
        data['therapy_lines_count'] = len(therapy_line_numbers)
    if later_components:
        data['later_component_ids'] = sorted(later_components)
    if all_components:
        data['therapy_component_ids'] = sorted(all_components)
    if data.get('later_therapy_ids'):
        # One field-level origin for the aggregate list: 'asserted' only when
        # every resolved later line is asserted; per-line origins live in
        # later_therapies for the payload's per-line regimen_source.
        _later_origin = 'asserted' if later_origins and all(o == 'asserted' for o in later_origins) else 'inferred'
        prov['later_therapy_ids'] = {'value': data['later_therapy_ids'], 'origin': _later_origin, 'release_id': release_id}
    if prov:
        data['therapy_ids_provenance'] = prov
    if later_classes:
        data['later_therapy_type_ids'] = sorted(later_classes)
    if all_classes:
        data['therapy_type_ids'] = sorted(all_classes)

    # ── Per-line outcomes from LOT-N-outcome Observations ─────────────────
    # Written by the synthetic enrichment commands (and any future ingest path
    # that records a response assessment per line of therapy).
    response_code_map = {
        '182840001': 'Complete Response',
        '182841002': 'Partial Response',
        '182843004': 'Stable Disease',
        '182842009': 'Progressive Disease',
    }
    lot_outcomes: dict = {}
    # An outcome marks its line received (cancerbot#5650), so a retracted line,
    # or a header #1924 does not count, must not come back through the rows it
    # keeps. A row linked to an Episode is read only when that Episode was
    # counted; an unlinked (pre-#1739) row only when its line number is not
    # one of an uncounted Episode alone. A line number with no Episode at all
    # is read as before.
    counted_episode_ids = {
        episode.episode_id for episode, *_ in episode_rows if episode.episode_number is not None
    }
    uncounted_line_numbers = {
        e.episode_number for e in episodes if e.episode_number is not None
    } - therapy_line_numbers

    def _of_counted_line(obs, lot_n):
        event_id = getattr(obs, 'observation_event_id', None)
        if event_id is not None:
            return event_id in counted_episode_ids
        return lot_n not in uncounted_line_numbers
    # A LOT-N-outcome row is this line's when it is linked to one of these
    # Episodes, or (written before #1739) linked to none.
    line_ids = {getattr(e, 'episode_id', None) for e in episodes}
    # Use snapshot observations filtered in Python
    outcome_obs = sorted(
        (o for o in (snapshot.observations if snapshot else [])
         if (o.observation_source_value or '').startswith('LOT-')
         and (o.observation_source_value or '').endswith('-outcome')
         and _belongs_to_lines(o, line_ids)),
        key=lambda o: o.observation_date or date.min,
    )
    if not outcome_obs and not snapshot:
        # Legacy path: no snapshot provided
        outcome_obs = (
            Observation.objects
            .filter(
                Q(observation_event_id__isnull=True) | Q(observation_event_id__in=line_ids),
                person=person,
                is_erroneous=False,
                confidence__isnull=True,
                observation_source_value__startswith='LOT-',
                observation_source_value__endswith='-outcome',
            )
            .select_related('observation_concept')
            .order_by('observation_date')
        )
    for obs in outcome_obs:
        src = obs.observation_source_value or ''
        try:
            lot_n = int(src.split('-')[1])
        except (IndexError, ValueError):
            continue
        if not _of_counted_line(obs, lot_n):
            continue
        concept_code = obs.observation_concept.concept_code if obs.observation_concept else None
        outcome = obs.value_as_string or response_code_map.get(concept_code)
        if outcome:
            lot_outcomes[lot_n] = outcome  # ordered by date → latest assessment wins

    if 1 in lot_outcomes:
        data['first_line_outcome'] = lot_outcomes[1]
    if 2 in lot_outcomes:
        data['second_line_outcome'] = lot_outcomes[2]
    later_lots = sorted(k for k in lot_outcomes if k >= 3)
    if later_lots:
        data['later_outcome'] = lot_outcomes[later_lots[0]]

    # ── Per-line MRD status from LOT-N-mrd-status Observations (#6151) ────
    # Stored as a line-local Observation like intent/discontinuation, under
    # the no-match concept (never LOINC 98847-0, the overall mrd_status code).
    # A non-empty negative/positive status marks its line received for the
    # refractory formula; its polarity is never a refractory outcome.
    from omop_core.services.mrd_status import normalize_mrd_status
    lot_mrd_statuses: dict = {}
    mrd_obs = sorted(
        (o for o in (snapshot.observations if snapshot else [])
         if (o.observation_source_value or '').startswith('LOT-')
         and (o.observation_source_value or '').endswith('-mrd-status')
         and _belongs_to_lines(o, line_ids)),
        key=lambda o: o.observation_date or date.min,
    )
    if not mrd_obs and not snapshot:
        mrd_obs = (
            Observation.objects
            .filter(
                Q(observation_event_id__isnull=True) | Q(observation_event_id__in=line_ids),
                person=person,
                is_erroneous=False,
                confidence__isnull=True,
                observation_source_value__startswith='LOT-',
                observation_source_value__endswith='-mrd-status',
            )
            .order_by('observation_date')
        )
    for obs in mrd_obs:
        src = obs.observation_source_value or ''
        try:
            lot_n = int(src.split('-')[1])
        except (IndexError, ValueError):
            continue
        if not _of_counted_line(obs, lot_n):
            continue
        try:
            status = normalize_mrd_status(obs.value_as_string)
        except ValueError:
            continue
        if status:
            lot_mrd_statuses[lot_n] = status  # ordered by date → latest wins

    if 1 in lot_mrd_statuses:
        data['first_line_mrd_status'] = lot_mrd_statuses[1]
    if 2 in lot_mrd_statuses:
        data['second_line_mrd_status'] = lot_mrd_statuses[2]
    # The flat later slot is authored against the first counted 3L+ line
    # (line 3 normally), so read it from that same line rather than borrowing
    # another later line's status. Other later statuses stay per-line in
    # later_therapies entries.
    first_later_line = min(
        (k for k in therapy_line_numbers if k >= 3), default=None)
    if first_later_line in lot_mrd_statuses:
        data['later_mrd_status'] = lot_mrd_statuses[first_later_line]
    for line in data.get('later_therapies', []):
        status = lot_mrd_statuses.get(line.get('lineNumber'))
        if status:
            line['mrd_status'] = status

    # ── Per-line progression dates from LOT-N-progression Observations ────
    lot_progression_dates: dict = {}
    progression_obs = sorted(
        (o for o in (snapshot.observations if snapshot else [])
         if (o.observation_source_value or '').startswith('LOT-')
         and (o.observation_source_value or '').endswith('-progression')
         and _belongs_to_lines(o, line_ids)),
        key=lambda o: o.observation_date or date.min,
    )
    if not progression_obs and not snapshot:
        progression_obs = (
            Observation.objects
            .filter(
                Q(observation_event_id__isnull=True) | Q(observation_event_id__in=line_ids),
                person=person,
                is_erroneous=False,
                confidence__isnull=True,
                observation_source_value__startswith='LOT-',
                observation_source_value__endswith='-progression',
            )
            .order_by('observation_date')
        )
    for obs in progression_obs:
        src = obs.observation_source_value or ''
        try:
            lot_n = int(src.split('-')[1])
        except (IndexError, ValueError):
            continue
        if not _of_counted_line(obs, lot_n):
            continue
        if obs.observation_date:
            lot_progression_dates[lot_n] = obs.observation_date

    if 1 in lot_progression_dates:
        data['first_line_progression_date'] = lot_progression_dates[1]
    if 2 in lot_progression_dates:
        data['second_line_progression_date'] = lot_progression_dates[2]
    later_prog = sorted(k for k in lot_progression_dates if k >= 3)
    if later_prog:
        data['later_progression_date'] = lot_progression_dates[later_prog[0]]
    for line in data.get('later_therapies', []):
        progression = lot_progression_dates.get(line.get('lineNumber'))
        line['progression_date'] = progression.isoformat() if progression else None

    # ── POD24: progression within 24 months of first-line start ───────────
    # POD24 is an FL-specific prognostic marker; only compute for FL patients.
    first_start = data.get('first_line_start_date')
    first_prog = lot_progression_dates.get(1)
    is_fl = disease_slug == 'follicular-lymphoma'
    if is_fl and first_start and first_prog:
        try:
            start_d = date.fromisoformat(first_start) if isinstance(first_start, str) else first_start
            days = (first_prog - start_d).days
            data['pod24'] = days <= 730  # 24 months ≈ 730 days
        except (ValueError, TypeError):
            pass

    _apply_treatment_assertions(data, person, episodes, snapshot)

    return data


def _treatment_assertion_value(row):
    """Read a typed treatment assertion without treating source codes as values."""
    value_concept = getattr(row, 'value_as_concept', None)
    return (
        _usable_concept_name(value_concept)
        or getattr(row, 'value_as_string', None)
        or getattr(row, 'value_source_value', None)
    )


def _belongs_to_lines(obs, line_ids) -> bool:
    """A LOT-N-* Observation is these lines' when linked to one, or (pre-#1739) to none."""
    event_id = getattr(obs, 'observation_event_id', None)
    return event_id is None or event_id in line_ids


def _apply_treatment_assertions(data, person, episodes, snapshot: OmopSnapshot = None):
    """Project dated intent/discontinuation assertions onto their Episode line.

    Explicit ``LOT-N-*`` source values win.  FHIR's standard LOINC therapy
    intent/discontinuation observations are persisted as Measurements; when
    they do not carry a line number, they are associated only when their event
    date falls within exactly one persisted Episode interval.  Ambiguous facts
    are deliberately left unprojected.
    """
    import re

    bounds = {
        # No start, or neither date, for a line recorded without a start (#2866).
        e.episode_number: (e.known_start_date, e.episode_end_date or e.known_start_date)
        for e in episodes if e.episode_number
    }
    if not bounds:
        return

    assertions = []  # (date, line, kind, value)
    pattern = re.compile(r'^LOT-(\d+)-(intent|discontinuation)$')
    # Snapshot observations are ordered -date -id (descending).  The dict
    # below uses last-write-wins, so iterate in ascending order so the
    # latest observation wins.
    obs_list = list(reversed(snapshot.observations)) if snapshot else list(
        Observation.objects.filter(person=person, is_erroneous=False, confidence__isnull=True)
        .select_related('value_as_concept').order_by('observation_date', 'observation_id')
    )
    line_ids = {getattr(e, 'episode_id', None) for e in episodes}
    for obs in obs_list:
        match = pattern.match(obs.observation_source_value or '')
        if not match:
            continue
        if not _belongs_to_lines(obs, line_ids):
            continue  # another cancer's line (#1739)
        value = _treatment_assertion_value(obs)
        line = int(match.group(1))
        if value and line in bounds:
            assertions.append((obs.observation_date, line, match.group(2), value))

    # Both FHIR importers write these non-laboratory observations to
    # Measurement (the bulk importer lists them in MEASUREMENT_LOINC). They
    # are only assigned where the date has one unambiguous line owner.
    # 104803-2 is "Therapeutic intent", 64882-4 "Reason stopped"; the codes
    # read before (42804-5, a fungus culture, and 91379-3, not a LOINC code)
    # were retired by migration 0385.
    _INTENT_CODES = (_THERAPY_INTENT_CODE, _DISCONTINUATION_REASON_CODE)
    if snapshot:
        intent_measurements = sorted(
            (m for code in _INTENT_CODES
             for m in snapshot.meas_by_code.get(code, []) + snapshot.meas_by_source.get(code, [])),
            key=lambda m: (m.measurement_date or date.min, m.measurement_id),
        )
        # Deduplicate (a row may appear in both code and source lists)
        seen_ids = set()
        deduped = []
        for m in intent_measurements:
            if m.measurement_id not in seen_ids:
                seen_ids.add(m.measurement_id)
                deduped.append(m)
        intent_measurements = deduped
    else:
        intent_measurements = list(
            Measurement.objects.filter(person=person, is_erroneous=False, confidence__isnull=True)
            .select_related('measurement_concept', 'value_as_concept')
            .filter(
                models.Q(measurement_concept__concept_code__in=_INTENT_CODES)
                | models.Q(measurement_source_value__in=_INTENT_CODES)
            ).order_by('measurement_date', 'measurement_id')
        )
    for measurement in intent_measurements:
        candidate_lines = [
            line for line, (start, end) in bounds.items()
            if start and start <= measurement.measurement_date <= end
        ]
        if len(candidate_lines) != 1:
            continue
        value = _treatment_assertion_value(measurement)
        if value:
            kind = 'intent' if _measurement_code(measurement) == _THERAPY_INTENT_CODE else 'discontinuation'
            assertions.append((measurement.measurement_date, candidate_lines[0], kind, value))

    latest = {}
    for event_date, line, kind, value in assertions:
        latest[(line, kind)] = (event_date, value)

    field_prefix = {1: 'first_line', 2: 'second_line'}
    for (line, kind), (_, value) in latest.items():
        prefix = field_prefix.get(line, 'later' if line >= 3 else None)
        if prefix:
            field = f'{prefix}_{"intent" if kind == "intent" else "discontinuation_reason"}'
            data[field] = value[:50]

    # Legacy aggregate fields represent the most recently asserted line fact.
    for kind, aggregate in (
        ('intent', 'therapy_intent'),
        ('discontinuation', 'reason_for_discontinuation'),
    ):
        candidates = [entry for (line, entry_kind), entry in latest.items() if entry_kind == kind]
        if candidates:
            data[aggregate] = max(candidates, key=lambda entry: entry[0])[1][:100 if kind == 'discontinuation' else 50]

    # A washout is an observed gap between *persisted* therapy episodes, not a
    # guess from refresh time.  Preserve the minimum positive inter-line gap.
    ordered = sorted(bounds.items())
    gaps = [
        (next_start - current_end).days
        for (_, (_, current_end)), (_, (next_start, _)) in zip(ordered, ordered[1:])
        if next_start and current_end and next_start > current_end
    ]
    if gaps:
        data['washout_period_duration'] = f'{min(gaps)} days'
    data['line_of_therapy'] = str(max(bounds))


# The source value the Oura sync used to file the profile's height under.
PROFILE_HEIGHT_SOURCE = 'oura_height'  # no longer written; rows stored earlier stay


def _get_vitals_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)

    vital_sign_concepts = {
        'systolic_bp': '8480-6',
        'diastolic_bp': '8462-4',
        'heart_rate': '8867-4',
        'weight': '29463-7',
        'height': '8302-2',
        'temperature': '8310-5',
    }

    codes = set(vital_sign_concepts.values())
    # O(1) index lookups instead of O(N) linear scan
    first_by_code = {}
    for code in codes:
        for m in snapshot.meas_by_code.get(code, ()):
            # The height typed into a ring's profile is not a measurement: it is
            # written on every sync day and must not outrank a measured one (#3048).
            if m.value_as_number is not None and m.measurement_source_value != PROFILE_HEIGHT_SOURCE:
                first_by_code.setdefault(code, m)
                break
        if code not in first_by_code:
            for m in snapshot.meas_by_source.get(code, ()):
                if m.value_as_number is not None:
                    first_by_code.setdefault(code, m)
                    break

    for vital_type, loinc_code in vital_sign_concepts.items():
        measurement = first_by_code.get(loinc_code)
        if not measurement:
            continue
        value = float(measurement.value_as_number)
        _trace(snapshot, {'systolic_bp': 'systolic_blood_pressure',
                          'diastolic_bp': 'diastolic_blood_pressure',
                          'heart_rate': 'heartrate'}.get(vital_type, vital_type), measurement)
        if vital_type == 'systolic_bp':
            data['systolic_blood_pressure'] = int(value)
        elif vital_type == 'diastolic_bp':
            data['diastolic_blood_pressure'] = int(value)
        elif vital_type == 'heart_rate':
            data['heartrate'] = int(value)
        elif vital_type == 'weight':
            data['weight'] = value
            data['weight_units'] = 'kg'
        elif vital_type == 'height':
            # PatientRecord stores height canonically in centimetres.  A number
            # of FHIR/OMOP importers retain metres in unit_source_value, so
            # preserve the numerical meaning before assigning the canonical
            # PatientRecord unit (rather than treating 1.829 m as 1.829 cm).
            source_unit = (measurement.unit_source_value or '').strip().lower()
            if source_unit in {'m', 'meter', 'meters', 'metre', 'metres'}:
                value *= 100
            data['height'] = value
            data['height_units'] = 'cm'
        elif vital_type == 'temperature':
            data['temperature'] = value

    return data


_BIOMARKER_MEASUREMENT_LOINCS = frozenset({
    '83052-1',  # PD-L1 by clone 22C3 [Presence] in Tissue by Immune stain
    '16112-5',  # Estrogen receptor
    '16113-3',  # Progesterone receptor
    '48676-1',  # HER2
    '29593-1',  # Ki-67 nuclear antigen cell fraction (%)
    '83055-4',  # PD-L1 by clone 28-8 [Presence] in Tissue by Immune stain
    '83054-7',  # PD-L1 by clone 22C3 [Interpretation] in Tissue Narrative
    '44648-4',  # Biopsy/Nottingham grade
    # Menopausal status: no clean LOINC exists. 76690-7 is "Sexual orientation"
    # (Observation domain), not menopausal status. Removed to prevent
    # cross-contamination. Only 42802-9 "Age at menopause" is available, which
    # does not map to a status enum. Menopausal status will only populate from
    # the Observation table (SNOMED/local codes).
})
_HISTOLOGIC_TYPE_LOINCS = frozenset({'59847-4'})
_GENETIC_MUTATION_LOINCS = {
    # Generic, repeatable LOINC question used by the clinician-facing mutation
    # editor (#905).  The gene is carried in qualifier_source_value.
    '36908-2': None,
    '81252-9': None,  # Discrete genetic variant, with linked components.
    '21636-6': 'BRCA1',
    '21640-8': 'BRCA2',   # BRCA2 gene c.6174delT [Presence] in Blood or Tissue
    '79208-5': 'BRCA2',   # BRCA2 gene mutation analysis limited to known familial mutations (demo generators)
    '21739-8': 'TP53',    # TP53 gene mutations found [Identifier] in Blood or Tissue
    '96970-9': 'TP53',    # TP53 gene deletion and duplication mutation analysis [Identifier] in Blood or Tissue
    '103680-5': 'TP53',   # TP53 gene full mutation analysis (demo generators)
    '48013-7': 'KRAS',
    '62862-8': 'EGFR',
    '60033-8': 'PIK3CA',  # PIK3CA gene mutations found [Identifier] in Blood or Tissue
    '60034-6': 'PIK3CA',  # PIK3CA gene targeted mutation analysis (demo generators)
}
# The one code the mutation editor writes per gene. Readers accept every code
# above; the editor must not drift to whichever was added last, so this is
# explicit rather than inverted from the table.
_GENETIC_MUTATION_WRITE_LOINCS = {
    'BRCA1': '21636-6', 'BRCA2': '21640-8', 'TP53': '96970-9',
    'KRAS': '48013-7', 'EGFR': '62862-8', 'PIK3CA': '60033-8',
}

# Pathology report fields which have an unambiguous LOINC representation in
# the FHIR payloads we accept.  The keys are source codes, not local concept
# ids: Athena reloads may change concept ids, while the source code is the
# durable vocabulary contract.
_GENOMICS_PATHOLOGY_LOINCS = frozenset({
    '85069-3',  # Lab test method [Type]
    '31208-2',  # specimen source
    '69548-6',  # pathology test interpretation
    # Androgen receptor. 49457-5 ("Androgen receptor Ag [Presence] in Tissue by
    # Immune stain") is the only standard LOINC concept for this analyte and is
    # what new writes use. 82185-1 is not a LOINC code at all — it resolves
    # against no vocabulary release, so rows carrying it exist only as
    # source_value text. It stays readable so any deployment that already wrote
    # one still projects; nothing new is written under it.
    '49457-5',
    '82185-1',
    '21907-1',  # distant-metastasis status (not TNM M category)
    '44648-4',  # Nottingham biopsy grade
})

# MRD does not have one universal LOINC across oncology programmes.  We only
# accept an explicitly vocabulary-backed OMOP Genomic/NCIt/SNOMED assertion,
# never a free-text source value or a name from an arbitrary local vocabulary.
_MRD_VOCABULARIES = frozenset({'OMOP Genomic', 'NCIt', 'SNOMED'})


_LOINC_CODE_RE = __import__('re').compile(r'^\d+-\d+$')
#: The same shape for the one SQL caller: the survey witness asks whether the
#: curated routing answers at all, exactly as ``resolve_lab_code_fields`` does
#: for a refresh (#3030).
LOINC_CODE_PATTERN = _LOINC_CODE_RE.pattern


def _measurement_code(measurement):
    """Return a stable measurement code from concept mapping or FHIR source_value.

    Prefers whichever of concept_code / measurement_source_value looks like a
    real LOINC code (pattern: digits-digits, e.g. '718-7').  This handles two
    common cases in imported data:
      - concept_code='16112-5', source_value='Estrogen receptor...' → concept_code
      - concept_code='0',       source_value='718-7'                → source_value
    Falls back to source_value if neither matches the LOINC pattern.
    """
    concept_code = getattr(measurement.measurement_concept, 'concept_code', None)
    source_value = measurement.measurement_source_value
    if concept_code and _LOINC_CODE_RE.match(concept_code):
        return concept_code
    if source_value and _LOINC_CODE_RE.match(source_value):
        return source_value
    return source_value or concept_code


def _observation_code(observation):
    """Return a stable observation code from concept mapping or FHIR source_value."""
    concept_code = getattr(observation.observation_concept, 'concept_code', None)
    source_value = observation.observation_source_value
    if concept_code and _LOINC_CODE_RE.match(concept_code):
        return concept_code
    if source_value and _LOINC_CODE_RE.match(source_value):
        return source_value
    return source_value or concept_code


#: The local concept the field is mapped to; a direct answer and its clear are
#: written as Observation rows under this code (#3125).
PDL1_ASSAY_CONCEPT_CODE = 'hko:pd-l1-assay-clone-version'

#: LOINC questions whose own names identify the PD-L1 antibody clone (#3125).
#: The field stores the clone/version, so the question code is the assay
#: identity; the value under it is an expression result, not the answer.
#: 105302-4 (PD-L1 scoring method) and generic PD-L1 codes are deliberately
#: absent: they cannot name a clone, and guessing one would be wrong.
_PDL1_ASSAY_BY_LOINC = {
    '83052-1': '22C3',   # PD-L1 by clone 22C3 [Presence] in Tissue
    '83054-7': '22C3',   # PD-L1 by clone 22C3 [Interpretation] in Tissue
    '85147-7': '22C3',   # PD-L1 by clone 22C3 in Tissue ... Report
    '83055-4': '28-8',   # PD-L1 by clone 28-8 [Presence] in Tissue
    '83056-2': '28-8',   # PD-L1 by clone 28-8 [Interpretation] in Tissue
    '85148-5': '28-8',   # PD-L1 by clone 28-8 in Tissue ... Report
    '83057-0': 'SP142',  # PD-L1 by clone SP142 [Presence] in Tissue
    '85149-3': 'SP142',  # PD-L1 by clone SP142 in Tissue ... Report
    '99064-8': 'SP263',  # PD-L1 by clone SP263 in Tissue Document
}

#: The two clone questions this codebase also uses for a numeric CPS or
#: immune-cell score (``DERIVED_FIELD_TO_CODE``). A numeric row under them is a
#: score projection, not evidence that the user named an assay; a textual or
#: coded row is the imported clone question (#3125).
_PDL1_NUMERIC_SCORE_CODES = frozenset({'83054-7', '83055-4'})


def _pdl1_row_states_clone(row, code):
    """Whether a row under clone question *code* states that clone (#3125).

    Under the two codes that also carry a CPS/IC score projection only a
    textual or coded result is the clone question; a number, including one
    whose unit normalization cleared it, is a score and names no assay.
    """
    if code not in _PDL1_NUMERIC_SCORE_CODES:
        return True
    if getattr(row, 'value_as_number', None) is not None:
        return False
    return bool(getattr(row, 'value_as_string', None)
                or getattr(row, 'value_as_concept_id', None))


def _pdl1_unlinked(row, table):
    """A row not tied to a diagnosis stays the legacy primary fallback (#3125).

    Diagnosis-scoped PD-L1 evidence needs the event-ownership follow-up; until
    then a linked row is not read at all rather than guessed into the primary.
    """
    if table == 'measurement':
        return (getattr(row, 'measurement_event_id', None) is None
                and getattr(row, 'meas_event_field_concept_id', None) is None)
    return (getattr(row, 'observation_event_id', None) is None
            and getattr(row, 'obs_event_field_concept_id', None) is None)


def _pdl1_resolved_code(row, concept_attr, source_attr):
    """The mapping key a row carries, preferring its resolved LOINC.

    A bulk upsert can correct the resolved concept while leaving an older
    source code; the resolved concept is the vocabulary-qualified answer. A
    resolved LOINC that is not a clone question vetoes the stale source code
    instead of reporting the clone it used to mean.
    """
    concept = getattr(row, concept_attr, None)
    resolved = getattr(concept, 'concept_code', None)
    if getattr(concept, 'vocabulary_id', None) == 'LOINC' and resolved:
        return resolved if resolved in _PDL1_ASSAY_BY_LOINC else None
    source = getattr(row, source_attr, None)
    return source if source in _PDL1_ASSAY_BY_LOINC else None


def _latest_imported_pdl1_clone(snapshot: OmopSnapshot):
    """``((date, priority, id), answer, row)`` for the newest imported clone."""
    best = None
    for code in _PDL1_ASSAY_BY_LOINC:
        for rows, table, concept_attr, source_attr, date_attr, id_attr in (
            (snapshot.meas_by_code.get(code), 'measurement',
             'measurement_concept', 'measurement_source_value',
             'measurement_date', 'measurement_id'),
            (snapshot.meas_by_source.get(code), 'measurement',
             'measurement_concept', 'measurement_source_value',
             'measurement_date', 'measurement_id'),
            (snapshot.obs_by_code.get(code), 'observation',
             'observation_concept', 'observation_source_value',
             'observation_date', 'observation_id'),
            (snapshot.obs_by_source.get(code), 'observation',
             'observation_concept', 'observation_source_value',
             'observation_date', 'observation_id'),
        ):
            if not rows:
                continue
            # Each bucket is newest-first. A head whose resolved concept
            # vetoes its source code is skipped for the next eligible row.
            for row in rows:
                if not _pdl1_unlinked(row, table):
                    continue
                row_code = _pdl1_resolved_code(row, concept_attr, source_attr)
                if row_code is None:
                    continue
                if not _pdl1_row_states_clone(row, row_code):
                    continue
                key = (getattr(row, date_attr, None) or date.min, 0,
                       getattr(row, id_attr, 0) or 0)
                if best is None or key > best[0]:
                    best = (key, _PDL1_ASSAY_BY_LOINC[row_code], row)
                break
    return best


def _pdl1_local_matches(row, table):
    """Whether *row* is the local mint's own answer or clear.

    A resolved LOINC is authoritative: a stale local source code on a row the
    vocabulary has repointed to another LOINC is not a local answer.
    """
    if table == 'observation':
        concept = getattr(row, 'observation_concept', None)
        source = getattr(row, 'observation_source_value', None)
    else:
        concept = getattr(row, 'measurement_concept', None)
        source = getattr(row, 'measurement_source_value', None)
    code = getattr(concept, 'concept_code', None)
    if getattr(concept, 'vocabulary_id', None) == 'LOINC' and code:
        return code == PDL1_ASSAY_CONCEPT_CODE
    return code == PDL1_ASSAY_CONCEPT_CODE or source == PDL1_ASSAY_CONCEPT_CODE


def _latest_local_pdl1_assay(snapshot: OmopSnapshot):
    """``((date, priority, id), answer, row)`` for the newest local answer or clear.

    A clear carries ``None`` as its answer. Priority 1 makes a direct answer
    win a same-day tie with an imported question, the record-first rule.
    """
    def _indexed(by_code, by_source):
        # A local row carries the mint as its concept code or source value;
        # the indexes hold exactly those rows, so the full lists are not
        # scanned. ``_pdl1_local_matches`` still applies the LOINC veto.
        rows = {}
        for row in ((by_code or {}).get(PDL1_ASSAY_CONCEPT_CODE) or []):
            rows[id(row)] = row
        for row in ((by_source or {}).get(PDL1_ASSAY_CONCEPT_CODE) or []):
            rows[id(row)] = row
        return list(rows.values())

    best = None
    for rows, table, is_clear, date_attr, id_attr in (
        (_indexed(snapshot.obs_by_code, snapshot.obs_by_source), 'observation',
         False, 'observation_date', 'observation_id'),
        (snapshot.cleared_observations, 'observation', True,
         'observation_date', 'observation_id'),
        (_indexed(snapshot.meas_by_code, snapshot.meas_by_source), 'measurement',
         False, 'measurement_date', 'measurement_id'),
        (snapshot.cleared_measurements, 'measurement', True,
         'measurement_date', 'measurement_id'),
    ):
        for row in rows:
            if not _pdl1_unlinked(row, table):
                continue
            if not _pdl1_local_matches(row, table):
                continue
            key = (getattr(row, date_attr, None) or date.min, 1,
                   getattr(row, id_attr, 0) or 0)
            if is_clear:
                value = None
            elif table == 'observation':
                value = row.value_as_string
            else:
                value = (row.value_as_string if row.value_as_string is not None
                         else row.value_as_number)
                value = None if value is None else str(value)
            if best is None or key > best[0]:
                best = (key, value, row)
    return best


def _pdl1_assay_winner(snapshot: OmopSnapshot):
    """``((date, priority, id), answer, row)`` for the newest assay evidence."""
    best = None
    for candidate in (
        _latest_imported_pdl1_clone(snapshot),
        _latest_local_pdl1_assay(snapshot),
    ):
        if candidate is not None and (best is None or candidate[0] > best[0]):
            best = candidate
    return best


def _get_biomarker_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)

    # Use index lookups instead of building filtered sublists
    # A row is found by its concept code, else by a LOINC source value: an
    # import into an instance whose vocabulary lacks the concept stores it at
    # concept 0 with the code in measurement_source_value (_measurement_code).
    # Both are read and the newest wins, so an older row that resolved its
    # concept does not hide a newer one that did not.
    def _latest_coded(code):
        rows = _union_by_code_and_source(snapshot, [code])
        return max(rows, key=_fact_recency_key) if rows else None

    pdl1_test = _latest_coded('83052-1')
    if pdl1_test:
        data['pd_l1_tumor_cells'] = int(pdl1_test.value_as_number) if pdl1_test.value_as_number else None
        _trace(snapshot, 'pd_l1_tumor_cells', pdl1_test)
    pdl1_assay = _pdl1_assay_winner(snapshot)
    if pdl1_assay is not None:
        # None is an explicit clear and must clear a demo/profile fallback.
        data['pd_l1_assay'] = pdl1_assay[1]
        if pdl1_assay[1] is not None:
            _trace(snapshot, 'pd_l1_assay', pdl1_assay[2])

    def _receptor_status(measurement, kind):
        """Return a canonical receptor status from a Measurement row.

        Keeps the ER/PR expression tier and HER2-low distinct from Equivocal,
        and normalises the legacy titles from migrations 0196/0197. Values the
        canonical set does not know are preserved (title-cased) rather than
        dropped. Returns None only when no value is present at all.
        """
        raw = None
        if measurement.value_as_concept:
            raw = measurement.value_as_concept.concept_name
        if not raw and measurement.value_as_string:
            raw = measurement.value_as_string
        if not raw and measurement.value_source_value:
            raw = measurement.value_source_value
        if not raw:
            return None
        return _normalize_receptor_status(raw, kind)

    er_measurement = _latest_coded('16112-5')
    if er_measurement:
        status = _receptor_status(er_measurement, _RECEPTOR_ER)
        if status:
            data['estrogen_receptor_status'] = status
            _trace(snapshot, 'estrogen_receptor_status', er_measurement)

    pr_measurement = _latest_coded('16113-3')
    if pr_measurement:
        status = _receptor_status(pr_measurement, _RECEPTOR_PR)
        if status:
            data['progesterone_receptor_status'] = status
            _trace(snapshot, 'progesterone_receptor_status', pr_measurement)

    her2_measurement = _latest_coded('48676-1')
    if her2_measurement:
        status = _receptor_status(her2_measurement, _RECEPTOR_HER2)
        if status:
            data['her2_status'] = status
            _trace(snapshot, 'her2_status', her2_measurement)

    if any(field in data for field in (
            'estrogen_receptor_status', 'progesterone_receptor_status', 'her2_status')):
        data['tnbc_status'] = _derive_tnbc_status(
            data.get('estrogen_receptor_status'),
            data.get('progesterone_receptor_status'),
            data.get('her2_status'),
        )

    def _first_m(concept_code):
        """Return the most recent Measurement for a LOINC code, checking concept first then source_value."""
        return _first_by_code(snapshot, concept_code) or _first_by_source(snapshot, concept_code)

    # 85319-2 is HER2 presence, not Ki-67. Do not retain it as an alias.
    ki67_m = _latest_loinc_measurement(snapshot, '29593-1')
    if ki67_m and ki67_m.value_as_number is not None:
        data['ki67_proliferation_index'] = int(ki67_m.value_as_number)
        _trace(snapshot, 'ki67_proliferation_index', ki67_m)

    # PD-L1 immune cell percentage — LOINC 83055-4, or 105305-7 (area fraction
    # of PD-L1 expressing immune cells), which the demo generators write
    pdl1_ic_m = _first_m('83055-4') or _first_m('105305-7')
    if pdl1_ic_m and pdl1_ic_m.value_as_number is not None:
        data['pd_l1_ic_percentage'] = int(pdl1_ic_m.value_as_number)
        _trace(snapshot, 'pd_l1_ic_percentage', pdl1_ic_m)

    # PD-L1 combined positive score — LOINC 83054-7, or 105303-2 (the CPS
    # ratio), which the demo generators write
    pdl1_cps_m = _first_m('83054-7') or _first_m('105303-2')
    if pdl1_cps_m and pdl1_cps_m.value_as_number is not None:
        data['pd_l1_combined_positive_score'] = int(pdl1_cps_m.value_as_number)
        _trace(snapshot, 'pd_l1_combined_positive_score', pdl1_cps_m)

    # Biopsy (Nottingham) grade — LOINC 44648-4
    biopsy_m = _first_m('44648-4')
    if biopsy_m and biopsy_m.value_as_number is not None:
        data['biopsy_grade'] = int(biopsy_m.value_as_number)
        _trace(snapshot, 'biopsy_grade', biopsy_m)

    # Menopausal status — SNOMED 276477006 "Menopause finding", the approved
    # mapping, which the demo generators write too (76690-7, once used, is
    # "Sexual orientation"); otherwise read from Observation matched by a
    # concept name containing 'menopaus'.
    menopause_obs = next(
        (obs for obs in snapshot.observations
         if obs.observation_source_value == '276477006'
         or (obs.observation_concept
             and obs.observation_concept.concept_name
             and 'menopaus' in obs.observation_concept.concept_name.lower())),
        None,
    )
    if menopause_obs:
        val = menopause_obs.value_as_string
        if not val and menopause_obs.value_as_concept:
            val = menopause_obs.value_as_concept.concept_name
        if val:
            data['menopausal_status'] = val
            _trace(snapshot, 'menopausal_status', menopause_obs)

    # HRD status — Observation concept name containing 'homologous recombination'
    hrd_obs = next(
        (
            obs for obs in snapshot.observations
            if obs.observation_concept
            and 'homologous recombination' in obs.observation_concept.concept_name.lower()
        ),
        None,
    )
    if hrd_obs:
        val = hrd_obs.value_as_string or hrd_obs.value_source_value
        if val:
            data['hrd_status'] = val
            _trace(snapshot, 'hrd_status', hrd_obs)

    # Bone-only metastasis status is a curated assertion (#3068): see
    # 'hko:bone-only-metastasis' in _ASSERTION_FIELDS.

    # Histologic type — index lookup by LOINC code (concept or source), then concept-name fallback
    histologic_measurement = None
    for code in _HISTOLOGIC_TYPE_LOINCS:
        for m in snapshot.meas_by_code.get(code, ()):
            if m.value_as_string:
                histologic_measurement = m
                break
        if not histologic_measurement:
            for m in snapshot.meas_by_source.get(code, ()):
                if m.value_as_string:
                    histologic_measurement = m
                    break
        if histologic_measurement:
            break
    if histologic_measurement and histologic_measurement.value_as_string:
        data['histologic_type'] = histologic_measurement.value_as_string
        _trace(snapshot, 'histologic_type', histologic_measurement)
        return data

    histologic_obs = None
    for code in _HISTOLOGIC_TYPE_LOINCS:
        for o in snapshot.obs_by_code.get(code, ()):
            if o.value_as_string:
                histologic_obs = o
                break
        if not histologic_obs:
            for o in snapshot.obs_by_source.get(code, ()):
                if o.value_as_string:
                    histologic_obs = o
                    break
        if histologic_obs:
            break
    if not histologic_obs:
        histologic_obs = next(
            (
                obs for obs in snapshot.observations
                if obs.value_as_string
                and obs.observation_concept
                and 'histolog' in obs.observation_concept.concept_name.lower()
            ),
            None,
        )
    if histologic_obs and histologic_obs.value_as_string:
        data['histologic_type'] = histologic_obs.value_as_string
        _trace(snapshot, 'histologic_type', histologic_obs)

    return data


def _coded_value(row):
    """Return the user-facing value carried by a coded OMOP fact.

    Prefer a value concept, then an explicit string/source value.  A concept-0
    value is intentionally suppressed by ``_usable_concept_name``.
    """
    return (
        _usable_concept_name(getattr(row, 'value_as_concept', None))
        or getattr(row, 'value_as_string', None)
        or getattr(row, 'value_source_value', None)
    )


def _latest_loinc_measurement(snapshot, code):
    """Select across mapped and unmapped imports without trusting conflicting codes."""
    rows = snapshot.breast_measurements
    if rows is None:
        rows = _union_by_code_and_source(snapshot, [code])
    rows = [row for row in rows if (
        (row.measurement_concept_id in (None, 0)
         and row.measurement_source_value == code)
        or (row.measurement_concept is not None
            and row.measurement_concept.vocabulary_id == 'LOINC'
            and row.measurement_concept.concept_code == code)
    )]
    return max(rows, key=lambda row: (row.measurement_date, row.pk), default=None)


def _get_genomics_pathology_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    """Derive report-level genomics/pathology fields from dated OMOP facts.

    This deliberately keys off standard vocabulary codes (or the explicit
    OMOP Genomic/NCIt/SNOMED MRD registry) rather than concept names.  It makes
    the projection portable across Athena loads and prevents a similarly named
    local concept from silently populating a clinical field.
    """
    snapshot = snapshot or _build_snapshot(person)
    data = {}

    def latest(code):
        return _first_by_code(snapshot, code) or _first_by_source(snapshot, code)

    # 85337-4 is ER presence. Neither its label nor a numeric payload makes
    # it a method or an Oncotype score. Score/event selection remains #1227.
    methodology = _latest_loinc_measurement(snapshot, '85069-3')
    from omop_core.services.omop_projection import CLEAR_VALUE
    if methodology and methodology.value_source_value != CLEAR_VALUE:
        value = _coded_value(methodology)
        if value:
            data['test_methodology'] = value[:50]

    specimen = latest('31208-2')
    if specimen:
        value = _coded_value(specimen)
        if value:
            data['test_specimen_type'] = _answer_line('test_specimen_type', value)

    interpretation = latest('69548-6')
    if interpretation:
        value = _coded_value(interpretation)
        if value:
            data['report_interpretation'] = value[:50]

    report_facts = [row for row in (methodology, specimen, interpretation) if row]
    if report_facts:
        # Reports are not a separate CDM table.  Their safest compatible date
        # is therefore the newest dated report-level fact, never refresh time
        # or an undated projection patch.
        data['test_date'] = max(row.measurement_date for row in report_facts)

    # Prefer the real LOINC concept; fall back to the legacy non-code so an
    # existing row still projects. Order matters — a deployment holding both
    # should read the standard one.
    androgen_receptor = latest('49457-5') or latest('82185-1')
    if androgen_receptor:
        value = _coded_value(androgen_receptor)
        if value:
            data['androgen_receptor_status'] = value[:50]

    # 92837-4 is perineural invasion, not nodal involvement. Do not infer
    # nodal negativity from its absence; reviewed nodal/event mappings remain
    # available through the curated projection path.

    metastasis = latest('21907-1')
    if metastasis:
        value = _coded_value(metastasis)
        if value:
            data['metastasis_status'] = value[:50]

    biopsy_grade = latest('44648-4')
    if biopsy_grade and biopsy_grade.value_as_number is not None:
        data['biopsy_grade_depr'] = str(int(biopsy_grade.value_as_number))

    mrd_observation = next(
        (
            obs for obs in snapshot.observations
            if obs.observation_concept
            and hasattr(obs.observation_concept, 'vocabulary') and obs.observation_concept.vocabulary
            and obs.observation_concept.vocabulary.vocabulary_id in _MRD_VOCABULARIES
            and obs.observation_concept.concept_name
            and 'minimal residual disease' in obs.observation_concept.concept_name.lower()
        ),
        None,
    )
    if mrd_observation:
        value = _coded_value(mrd_observation)
        if value:
            data['mrd_status'] = value[:50]

    mutations = _get_genetic_mutations(person, snapshot).get('genetic_mutations', [])
    # The canonical state already accounts for explicit and legacy evidence.
    mutations = [m for m in mutations if m.get('status') == 'present']
    if mutations:
        # ``genetic_mutations`` remains the structured canonical projection;
        # molecular_markers is its legacy display-compatible summary.
        data['molecular_markers'] = '; '.join(
            f"{mutation.get('genomic_feature') or mutation['gene'].upper()}: {mutation['variant']}"
            for mutation in mutations
        )

    return data


# R-ISS has no LOINC code: hko:r-iss-stage is a HealthKey concept (migration
# 0385), matched by source_value like the LOINC staging codes. The MM
# generator's old spelling '21908-9-riss' was recoded by that migration.
R_ISS_STAGE_CODE = 'hko:r-iss-stage'
SAMPLE_STAGE_SOURCE_VALUE = 'sample-patient-stage'

_STAGING_LOINCS = frozenset({'21908-9', R_ISS_STAGE_CODE, '21905-5', '21906-3', '21901-4'})


#: Answers a staging row may carry that are not a stage: legacy boolean RECIST
#: results coded as stage. The trial-eligibility benchmark skips the same set.
STAGE_BOOLEAN_ANSWERS = frozenset({'true', 'false', 'yes', 'no', 'unknown'})


def _get_staging_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    """Derive TNM staging and overall stage group from OMOP Measurement/Observation rows.

    Reads staging data by LOINC code matched on either the concept code
    (OMOP-native path) or the source_value (FHIR upload path), across both
    Measurement and Observation rows.
    """
    snapshot = snapshot or _build_snapshot(person)
    data = {}

    def _stage_row_value(row):
        """Extract and validate a staging value from a row.

        Ignores empty rows and legacy boolean RECIST results incorrectly coded
        as stage. A blank Measurement must not hide a populated Observation.
        """
        value = row.value_as_string
        if not value and getattr(row, 'value_as_concept', None):
            value = row.value_as_concept.concept_name
        if not value and row.value_as_number is not None:
            value = str(int(row.value_as_number))
        if value and value.strip().lower() not in STAGE_BOOLEAN_ANSWERS:
            return value.strip()
        return None

    stage_rows = {}   # stage text -> the first row that gave it, for tracing

    def _stage_value(loinc_code):
        """Return the best string value for a staging LOINC code (Measurement then Observation)."""
        # Try measurement by concept code, then by source_value
        for m in snapshot.meas_by_code.get(loinc_code, ()):
            val = _stage_row_value(m)
            if val:
                stage_rows[loinc_code] = m
                return val
        for m in snapshot.meas_by_source.get(loinc_code, ()):
            val = _stage_row_value(m)
            if val:
                stage_rows[loinc_code] = m
                return val
        # Then observation by concept code, then by source_value
        for o in snapshot.obs_by_code.get(loinc_code, ()):
            val = _stage_row_value(o)
            if val:
                stage_rows[loinc_code] = o
                return val
        for o in snapshot.obs_by_source.get(loinc_code, ()):
            val = _stage_row_value(o)
            if val:
                stage_rows[loinc_code] = o
                return val
        return None

    # Overall stage group. For MM both ISS (21908-9) and R-ISS (hko:r-iss-stage)
    # are recorded; prefer R-ISS as it is the more current MM staging system.
    stage_val = _stage_value(R_ISS_STAGE_CODE) or _stage_value('21908-9')
    stage_row = stage_rows.get(R_ISS_STAGE_CODE) or stage_rows.get('21908-9')
    if not stage_val:
        # Fallback for a dated FHIR Condition.stage assertion which had no
        # standard staging code. This is still an OMOP fact; its distinct
        # source value prevents it being confused with a coded LOINC result.
        fhir_stage_rows = snapshot.obs_by_source.get(FHIR_CONDITION_STAGE_SOURCE_VALUE, ())
        stage_row = next((obs for obs in fhir_stage_rows if obs.value_as_string), None)
        stage_val = stage_row.value_as_string if stage_row else None
    if not stage_val:
        sample_stage_rows = snapshot.obs_by_source.get(SAMPLE_STAGE_SOURCE_VALUE, ())
        stage_row = next((o for o in sample_stage_rows if o.value_as_string), None)
        stage_val = stage_row.value_as_string if stage_row else None
    if stage_val:
        # A SNOMED display ("Stage 4 (qualifier value)") is not clinical
        # wording; the record keeps the reviewed label (#2618).
        from omop_core.services.stage_labels import normalise_stage_label
        data['stage'] = normalise_stage_label(stage_val)
        _trace(snapshot, 'stage', stage_row)

    # T stage — LOINC 21905-5
    t_val = _stage_value('21905-5')
    if t_val:
        data['tumor_stage'] = t_val
        _trace(snapshot, 'tumor_stage', stage_rows.get('21905-5'))

    # N stage — LOINC 21906-3
    n_val = _stage_value('21906-3')
    if n_val:
        data['nodes_stage'] = n_val
        _trace(snapshot, 'nodes_stage', stage_rows.get('21906-3'))

    # M (distant metastasis) stage — LOINC 21901-4
    m_val = _stage_value('21901-4')
    if m_val:
        data['distant_metastasis_stage'] = m_val
        _trace(snapshot, 'distant_metastasis_stage', stage_rows.get('21901-4'))

    # Staging modalities — Observation concept name containing 'staging method'
    staging_vals = list(dict.fromkeys(
        obs.value_as_string for obs in snapshot.observations
        if obs.value_as_string
        and obs.observation_concept
        and 'staging' in obs.observation_concept.concept_name.lower()
    ))
    if staging_vals:
        data['staging_modalities'] = ', '.join(staging_vals)

    return data


# The finding a treatment-related toxicity is graded by (#3104): the CTCAE
# grade finding, SNOMED 446401000124104 (OMOP 763789), as (vocabulary, code).
TOXICITY_GRADE_CONCEPT = SUGGESTED_FIELD_CODES['toxicity_grade'][::-1]


def _is_toxicity_grade_row(observation) -> bool:
    """Whether *observation* can answer ``toxicity_grade``.

    The CTCAE grade finding by vocabulary and code, so the row is read however
    the concept is named; or a concept whose name says it is a grade:
    ``toxicity grade`` (the rows written before #3104) or an adverse event
    that is a grade. The CTCAE finding's own name contains ``adverse event``,
    so matching that alone let any adverse-event observation with a number
    answer the field (#3142).
    """
    concept = observation.observation_concept
    if not concept:
        return False
    if (concept.vocabulary_id, concept.concept_code) == TOXICITY_GRADE_CONCEPT:
        return True
    name = (concept.concept_name or '').lower()
    return ('toxicity grade' in name
            or ('adverse event' in name and 'grade' in name))


def _toxicity_grade_clear(snapshot):
    """The newest clear written through the toxicity mapping, as ``(table, key, day)``.

    ``key`` is the four-part ``(concept, source, event, field)`` key of the
    clear row, the one ``without_cleared_history`` compares.

    Called once the snapshot is known to hold a grade row. A clear hides the
    rows of its own key; the grade also arrives under other source keys, which
    that clear has to reach too, or a refresh brings back the grade the
    patient cleared (#3142). Only this field's clear does: one written through
    another field's mapping belongs to that field, at the same concept or
    not. The approved mapping names the key, and the table the projector wrote
    the clear to. A clear written before the mapping left its old concept
    (migration 0395) stays under that key, which is no longer the field's.

    ``None`` without such a clear. The mapping is not looked up unless the
    person has a clear row; the answer stays on the snapshot, because one
    refresh asks twice.
    """
    from omop_core.models import FieldConceptMapping
    from omop_core.services.omop_projection import CLEAR_VALUE, _TARGET_CONFIG
    from omop_core.services.write_descriptor import mapping_target_for
    if 'clear' in snapshot.toxicity_grade_cache:
        return snapshot.toxicity_grade_cache['clear']
    clear = None
    raw = snapshot.cancer_detail_rows
    if any(row.value_source_value == CLEAR_VALUE for row in raw):
        mapping = (FieldConceptMapping.objects
                   .filter(field_name='toxicity_grade', status='approved', concept__isnull=False)
                   .values('omop_table', 'concept_id', 'concept__concept_code', 'source_value')
                   .first())
        table = mapping_target_for(mapping['omop_table']) if mapping else None
        if table in ('measurement', 'observation'):
            key = (mapping['concept_id'],
                   mapping['source_value'] or mapping['concept__concept_code'])
            model, pk_field, concept_field, date_field, _type, source_field, _num, _str = (
                _TARGET_CONFIG[table])
            event = 'measurement_event_id' if table == 'measurement' else 'observation_event_id'
            kind = ('meas_event_field_concept_id' if table == 'measurement'
                    else 'obs_event_field_concept_id')
            clears = [row for row in raw
                      if isinstance(row, model) and row.value_source_value == CLEAR_VALUE
                      and (getattr(row, concept_field), getattr(row, source_field)) == key
                      and getattr(row, date_field)]
            if clears:
                # The clear's own key includes the event and field columns, the
                # same four the history filter compares: a grade under the
                # mapping key but another event link is a different key
                # (#3142), and a later same-day grade under this key stays.
                row = max(clears, key=lambda r: (getattr(r, date_field) or date.min,
                                                  getattr(r, pk_field) or 0))
                clear = (table, (getattr(row, concept_field), getattr(row, source_field),
                                 getattr(row, event, None), getattr(row, kind, None)),
                         getattr(row, date_field) or date.min)
    snapshot.toxicity_grade_cache['clear'] = clear
    return clear


def _toxicity_grade_rows(snapshot):
    """The grade rows ``toxicity_grade`` is read from, newest first.

    Only the grade rows, and only for this field: the snapshot keeps every
    row, so a created field mapped to the grade concept keeps its own answers
    under its own key (#3142). A grade under another source key that is not
    later than the field's clear is left out here.
    """
    if 'rows' not in snapshot.toxicity_grade_cache:
        from omop_core.services.omop_projection import without_cleared_history
        rows = [o for o in snapshot.observations if _is_toxicity_grade_row(o)]
        if rows:
            clear = _toxicity_grade_clear(snapshot)
            if clear is not None:
                rows = without_cleared_history(rows, 'observation', cross_clear=clear)
        snapshot.toxicity_grade_cache['rows'] = rows
    return snapshot.toxicity_grade_cache['rows']


def _toxicity_row_clear_key(row):
    """One stored row's ``(table, full key, day)``, as the clear compares them."""
    if isinstance(row, Measurement):
        return ('measurement',
                (row.measurement_concept_id, row.measurement_source_value,
                 row.measurement_event_id, row.meas_event_field_concept_id),
                row.measurement_date)
    return ('observation',
            (row.observation_concept_id, row.observation_source_value,
             row.observation_event_id, row.obs_event_field_concept_id),
            row.observation_date)


def _toxicity_clear_hides_row(clear, row):
    """Whether the toxicity clear hides *row*, for the provisional pass.

    The full refresh keeps every row in the shared snapshot and orders only the
    grade rows in the toxicity reader. The provisional pass filters its own
    rows first, so it needs the same test: a row under the clear's own full key
    keeps the ordinary rule, while another key or table at or before the clear
    day is hidden. A field that writes under its own ``custom:`` or
    ``patient-record:`` key is not toxicity's to hide (#3142).
    """
    if clear is None:
        return False
    table, key, day = _toxicity_row_clear_key(row)
    if (table, key) == (clear[0], clear[1]) or (day or date.min) > clear[2]:
        return False
    source = key[1] or ''
    if source.startswith(('custom:', 'patient-record:')):
        return False
    if isinstance(row, Observation) and _is_toxicity_grade_row(row):
        return True
    return (key[0], key[1]) == (clear[1][0], clear[1][1])


def _latest_toxicity_observation(snapshot):
    """The newest observation that can answer ``toxicity_grade``.

    The rows are newest first, so the first is the answer, even when it
    carries no value (an empty answer is still the latest one).
    """
    rows = _toxicity_grade_rows(snapshot)
    return rows[0] if rows else None


def _get_bc_clinical_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    """Derive breast-cancer clinical assessment fields from OMOP Observation rows.

    Covers CTCAE toxicity/neuropathy grades stored as clinical assessments.
    """
    snapshot = snapshot or _build_snapshot(person)
    data = {}

    # Peripheral neuropathy CTCAE grade — LOINC 75691-6 (the approved mapping),
    # else a concept whose name says peripheral ... neuropathy
    def _is_neuropathy_grade(row):
        code = getattr(row, 'observation_source_value', None) or getattr(row, 'measurement_source_value', None)
        if code == '75691-6':
            return True
        concept = getattr(row, 'observation_concept', None)
        if concept is None or not concept.concept_name:
            return False
        name = concept.concept_name.lower()
        return concept.concept_code == '75691-6' or ('neuropathy' in name and 'peripheral' in name)

    # The legacy uploader writes every observation to Measurement, the bulk
    # importer puts 75691-6 in Observation; read both.
    pn_obs = next(
        (o for o in list(snapshot.observations) + list(snapshot.meas_by_source.get('75691-6', ()))
         if _is_neuropathy_grade(o)),
        None,
    )
    if pn_obs and pn_obs.value_as_number is not None:
        data['peripheral_neuropathy_grade'] = int(pn_obs.value_as_number)

    # Toxicity grade — CTCAE adverse event grade
    tox_obs = _latest_toxicity_observation(snapshot)
    if tox_obs and tox_obs.value_as_number is not None:
        data['toxicity_grade'] = int(tox_obs.value_as_number)

    # Breast tumor attributes (#3103). A reviewed per-answer set recipe reads
    # its own rows back; a proposed mapping and a record nobody projected leave
    # the stored value alone.
    from omop_core.services import answer_set_projection
    for field in sorted(answer_set_projection.FIELDS):
        value = answer_set_projection.read_value(field, snapshot)
        if value is not None:
            data[field] = value

    return data


def _get_social_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)

    _EMPLOYMENT_CODES = ('224362002', '160903007')
    employment_obs = None
    for code in _EMPLOYMENT_CODES:
        employment_obs = _first_by_code(snapshot, code, table='observation')
        if employment_obs:
            break
    if employment_obs:
        data['employment_status'] = employment_obs.value_as_string

    insurance_obs = _first_by_code(snapshot, '408729009', table='observation')
    if insurance_obs:
        data['insurance_type'] = insurance_obs.value_as_string

    return data


def _get_behavior_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)

    # New format (question/answer, #451): observation_concept = LOINC 72166-2,
    # answer in value_as_concept (LA18978-9 / LA15920-4 / LA18976-3).
    tobacco_qa_obs = [
        o for o in snapshot.obs_by_code.get('72166-2', ())
        if getattr(o.observation_concept, 'vocabulary_id', None) == 'LOINC'
    ]
    _ANSWER_MAP = {
        'LA18978-9': (True,  'Never smoker'),
        'LA15920-4': (False, None),           # date appended below
        'LA18976-3': (False, 'Current smoker'),
    }
    for obs in tobacco_qa_obs:
        if obs.value_as_concept_id is None:
            continue
        answer_code = obs.value_as_concept.concept_code
        if answer_code in _ANSWER_MAP:
            no_use, details = _ANSWER_MAP[answer_code]
            data['no_tobacco_use_status'] = no_use
            _trace(snapshot, 'no_tobacco_use_status', obs)
            _trace(snapshot, 'tobacco_use_details', obs)
            if answer_code == 'LA15920-4':
                data['tobacco_use_details'] = f'Former smoker, quit {obs.observation_date}'
            else:
                data['tobacco_use_details'] = details
            break

    # Backward compat: old format wrote SNOMED codes directly into
    # observation_concept_id. Only apply if the new format didn't match.
    if 'no_tobacco_use_status' not in data:
        _OLD_TOBACCO_CODES = ('266919005', '8517006', '77176002')
        old_tobacco_obs = _rows_by_codes(snapshot, _OLD_TOBACCO_CODES, table='observation')
        # The three code buckets are each newest-first but not ordered against
        # each other, so the newest row overall decides, regardless of code.
        old_tobacco_obs.sort(key=_fact_recency_key, reverse=True)
        for obs in old_tobacco_obs:
            code = obs.observation_concept.concept_code
            _trace(snapshot, 'no_tobacco_use_status', obs)
            _trace(snapshot, 'tobacco_use_details', obs)
            if code == '266919005':
                data['no_tobacco_use_status'] = True
                data['tobacco_use_details'] = 'Never smoker'
            elif code == '8517006':
                data['no_tobacco_use_status'] = False
                data['tobacco_use_details'] = f'Former smoker, quit {obs.observation_date}'
            elif code == '77176002':
                data['no_tobacco_use_status'] = False
                data['tobacco_use_details'] = 'Current smoker'
            break

    # Use index lookups instead of scanning all measurements
    for code, (field_name, caster) in _BEHAVIOR_MEASUREMENT_FIELDS.items():
        if field_name in data:
            continue
        # Union of concept code and source value indexes (not fallback).
        # The union groups code matches ahead of source-only matches, so sort
        # by date/id before taking the first usable value.
        candidates = _union_by_code_and_source(snapshot, (code,))
        candidates.sort(key=_fact_recency_key, reverse=True)
        for measurement in candidates:
            if measurement.value_as_string not in (None, ''):
                if caster is str:
                    data[field_name] = measurement.value_as_string
                    _trace(snapshot, field_name, measurement)
                    break
                try:
                    value = float(measurement.value_as_string)
                    if not math.isfinite(value):
                        continue
                    data[field_name] = caster(value)
                    _trace(snapshot, field_name, measurement)
                except (TypeError, ValueError, OverflowError):
                    continue
                break

            if measurement.value_as_number is None:
                continue
            try:
                value = float(measurement.value_as_number)
                if not math.isfinite(value):
                    continue
                data[field_name] = caster(value) if caster is not str else str(value)
                _trace(snapshot, field_name, measurement)
            except (TypeError, ValueError, OverflowError):
                continue
            break

    return data


def _assertion_value(row, value_kind):
    """Return a typed assertion value, or None when the answer is unusable."""
    value = row.value_as_string
    if value in (None, '') and getattr(row, 'value_as_concept_id', None):
        value = _usable_concept_name(row.value_as_concept)
    if value in (None, ''):
        value = row.value_as_number
    if value is None:
        return None
    if value_kind == 'string':
        return str(value)

    if isinstance(value, str):
        normalized = value.strip().casefold()
        if normalized not in {'true', 'false', 'yes', 'no', '1', '0'}:
            return None
        parsed = normalized in {'true', 'yes', '1'}
    else:
        # Numeric values originate from FHIR valueBoolean (1/0). Do not treat
        # arbitrary quantities such as 2 as a boolean clinical assertion.
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return None
        if numeric not in (0, 1):
            return None
        parsed = bool(numeric)
    return not parsed if value_kind == 'inverse_boolean' else parsed


# Labs append comments to these answers, such as "NEG\nSamples with Specific
# Gravity <1.010 ..." (#2250) or "Passed Stone\nMAYO MEDICAL LABORATORIES, ..."
# (#2290). The first line is the answer.
_ANSWER_LINE_FIELDS = frozenset({'pregnancy_test_result_value', 'test_specimen_type'})


def _answer_line(field, value):
    """The first line of a text answer, trimmed and cut to the field's width."""
    lines = str(value).strip().splitlines()
    answer = lines[0].strip() if lines else ''
    return answer[:PatientRecord._meta.get_field(field).max_length] or None


def _assertion_detail(row):
    """Return optional detail text carried beside an assertion answer."""
    for attr in ('value_source_value', 'qualifier_source_value'):
        value = getattr(row, attr, None)
        if value not in (None, ''):
            return str(value)
    return None


def _latest_assertion_rows(snapshot: OmopSnapshot) -> dict:
    """Latest dated row per assertion field, including an unusable answer.

    The row is selected before parsing because a newer unparseable answer must
    suppress an older valid one rather than resurrecting it. Held separately so
    the curated reader can apply the same precedence without parsing twice.
    """
    # Only collect rows matching known assertion codes (O(K) instead of O(N)).
    # The snapshot's raw assertion rows keep clear tombstones, which the
    # cleared-history filter removes from the indexes.
    _assertion_codes = set(_ASSERTION_FIELDS.keys())
    rows = []
    if getattr(snapshot, 'assertion_rows', None) is not None:
        for row in snapshot.assertion_rows:
            if isinstance(row, Measurement):
                row_date, row_id = row.measurement_date, row.measurement_id
                concept_code = getattr(row.measurement_concept, 'concept_code', None)
                source_value = row.measurement_source_value
            else:
                row_date, row_id = row.observation_date, row.observation_id
                concept_code = getattr(row.observation_concept, 'concept_code', None)
                source_value = row.observation_source_value
            # A created or pinned field writes under its own key. It may share
            # the assertion concept, but its answer (or clear) is not this
            # field's: do not let it answer or hide a reviewed assertion.
            if (source_value or '').startswith(('custom:', 'patient-record:')):
                continue
            for code in (concept_code, source_value):
                if code in _assertion_codes:
                    rows.append((row_date, row_id, code, row))
    else:
        meas_by_code = getattr(snapshot, 'meas_by_code', {})
        meas_by_source = getattr(snapshot, 'meas_by_source', {})
        obs_by_code = getattr(snapshot, 'obs_by_code', {})
        obs_by_source = getattr(snapshot, 'obs_by_source', {})
        for code in _assertion_codes:
            for m in meas_by_code.get(code, ()):
                if not (m.measurement_source_value or '').startswith(
                        ('custom:', 'patient-record:')):
                    rows.append((m.measurement_date, m.measurement_id, code, m))
            for m in meas_by_source.get(code, ()):
                if not (m.measurement_source_value or '').startswith(
                        ('custom:', 'patient-record:')):
                    rows.append((m.measurement_date, m.measurement_id, code, m))
            for o in obs_by_code.get(code, ()):
                if not (o.observation_source_value or '').startswith(
                        ('custom:', 'patient-record:')):
                    rows.append((o.observation_date, o.observation_id, code, o))
            for o in obs_by_source.get(code, ()):
                if not (o.observation_source_value or '').startswith(
                        ('custom:', 'patient-record:')):
                    rows.append((o.observation_date, o.observation_id, code, o))
    # Deduplicate by (table, id) since a row could appear in both code and source indexes
    seen = set()
    deduped = []
    for item in rows:
        key = (type(item[3]).__name__, item[1])
        if key not in seen:
            seen.add(key)
            deduped.append(item)
    rows = deduped
    rows.sort(key=lambda item: (item[0], item[1]), reverse=True)

    latest = {}
    for row_date, row_id, code, row in rows:
        field, _ = _ASSERTION_FIELDS[code]
        latest.setdefault(field, (row_date, row_id, code, row))
    return latest


def _get_assertion_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    """Project latest dated, typed OMOP eligibility/social assertions.

    Both OMOP tables are supported because FHIR ingestion uses Measurement for
    its coded Observations, while native OMOP integrations correctly use
    Observation for non-measurement facts.  OMOP requires a date and type
    concept for both tables; erroneous rows are excluded.  No row, or an
    unparseable answer, deliberately leaves the projection unknown.
    """
    snapshot = snapshot or _build_snapshot(person)
    data = {}
    for field, (row_date, _, code, row) in _latest_assertion_rows(snapshot).items():
        value_kind = _ASSERTION_FIELDS[code][1]
        value = _assertion_value(row, value_kind)
        if field == 'pregnancy_test_result_value' and value is not None:
            value = _answer_line(field, value)
        if value is None:
            # The newest reviewed answer is present but unusable (a cleared or
            # unparseable value). It means unknown, so for tobacco it supersedes
            # the older questionnaire answer this field gets from
            # `_get_behavior_data` (72166-2, #3070) instead of being skipped.
            # Other assertions keep omitting the field as before.
            if field == 'no_tobacco_use_status':
                data[field] = None
                data['tobacco_use_details'] = None
            continue
        data[field] = value
        _trace(snapshot, field, row)
        if field == 'no_tobacco_use_status':
            # The reviewed answer decides the flag; an older questionnaire's
            # "Current smoker" detail must not be shown beside it (#3070).
            data['tobacco_use_details'] = None
        detail_field = _ASSERTION_DETAIL_FIELDS.get(code)
        if detail_field:
            detail = _assertion_detail(row)
            if detail:
                data[detail_field] = detail
                _trace(snapshot, detail_field, row)
        if field == 'pregnancy_test_result_value':
            # The event date comes from the same fact; it is never copied from
            # a separately patched PatientRecord column.
            data['pregnancy_test_date'] = row_date
            _trace(snapshot, 'pregnancy_test_date', row)
    return data


_INFECTION_RESULT_CODES = {
    'hiv_status': ('5221-7', '7917-8'),
    'hepatitis_b_status': ('5195-3',),
    'hepatitis_c_status': ('5196-1',),
}
_TOBACCO_STATUS_CODES = ('72166-2', '266919005', '8517006', '77176002')


def _get_infection_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)

    def _infection_value(m):
        """Return 'negative', 'positive', or None from a Measurement row."""
        if m.value_as_concept_id:
            concept = _cc_by_id(m.value_as_concept_id)
            if concept:
                name = concept.concept_name.lower()
                if 'negative' in name:
                    return 'negative'
                if 'positive' in name:
                    return 'positive'
        if m.value_as_string:
            s = m.value_as_string.lower()
            if 'negative' in s or s in ('neg', 'n', 'non-reactive'):
                return 'negative'
            if 'positive' in s or s in ('pos', 'p', 'reactive', 'detected'):
                return 'positive'
        return None

    def _latest_result(codes, positive_field):
        """Apply the newest recognized result across the code/source union.

        The union lists code-matched rows ahead of source-only rows, so it must
        be re-sorted by date/id before reading it; sorting also skips a newer
        unparseable answer instead of letting a stale one win.
        """
        rows = _union_by_code_and_source(snapshot, codes)
        rows.sort(key=_fact_recency_key, reverse=True)
        for m in rows:
            result = _infection_value(m)
            if result == 'negative':
                data[positive_field] = False
                _trace(snapshot, positive_field, m)
                return
            if result == 'positive':
                data[positive_field] = True
                _trace(snapshot, positive_field, m)
                return

    for field, codes in _INFECTION_RESULT_CODES.items():
        _latest_result(codes, field)

    return data


#: IMWG 2014: involved/uninvolved ratio >= 100 with involved chain >= 100 mg/L.
_SLIM_FLC_RATIO = Decimal('100')
_SLIM_INVOLVED_FLC_MG_L = Decimal('100')

#: IMWG measurable-disease FLC window and absolute threshold (CB #858).
_FLC_RATIO_NORMAL_LOW = Decimal('0.26')
_FLC_RATIO_NORMAL_HIGH = Decimal('1.65')
_FLC_IMWG_ABSOLUTE_MG_L = Decimal('100')

#: Record inputs that decide the IMWG measurable-disease verdict. A direct edit
#: to none of them must keep the stored same-event verdict instead of rebuilding
#: it from display fields that may come from different draws.
IMWG_INPUT_FIELDS = frozenset({
    'monoclonal_protein_serum', 'monoclonal_protein_urine',
    'kappa_flc', 'lambda_flc', 'kappa_lambda_ratio',
})
# An event that cannot establish the FLC component (skip to an older event), and
# an event whose complete pair is invalid (blocks every older event, as before).
_FLC_COMPONENT_UNKNOWN = object()
_FLC_COMPONENT_STOP = object()
#: A reported ratio row that states an inequality instead of an exact value.
_FLC_RATIO_BOUNDED = object()


def _lab_field_for_measurement(
    measurement, code_fields: Mapping[str, tuple[str, Callable]],
) -> str | None:
    """Return the target lab field for either LOINC or display-name rows.

    ``code_fields`` is the resolved routing (``resolve_lab_code_fields``).
    """
    code = _measurement_code(measurement)
    field = code_fields.get(code, (None, None))[0]
    if field is None:
        field = _SOURCE_VALUE_LAB_FIELDS.get(measurement.measurement_source_value)
    return field


def _flc_field_for_measurement(
    measurement, code_fields: Mapping[str, tuple[str, Callable]],
) -> str | None:
    """Return kappa_flc/lambda_flc for either LOINC or display-name rows."""
    field = _lab_field_for_measurement(measurement, code_fields)
    return field if field in _FLC_FIELDS else None


def _flc_event_key(measurement):
    """Group FLC rows by the best available specimen/lab-event identity.

    OMOP Measurement has no specimen_id in this schema. Prefer an explicit
    measurement_event_id qualified by the field concept it points at, then a
    visit + timestamp, then a visit + date, then the timestamp/date alone.
    Rows without any key cannot prove they belong to the same draw and are
    never paired.
    """
    event_id = getattr(measurement, 'measurement_event_id', None)
    event_domain = getattr(measurement, 'meas_event_field_concept_id', None)
    if event_id is not None and event_domain is not None:
        # measurement_event_id alone may point at another domain's event. OMOP
        # requires meas_event_field_concept_id to interpret the reference.
        return ('event', event_domain, event_id)

    visit_id = getattr(measurement, 'visit_occurrence_id', None)
    event_at = getattr(measurement, 'measurement_datetime', None)
    event_date = getattr(measurement, 'measurement_date', None)
    if visit_id is not None:
        if event_at is not None:
            return ('visit_datetime', visit_id, event_at)
        if event_date is not None:
            return ('visit_date', visit_id, event_date)
    if event_at is not None:
        return ('datetime', event_at)
    if event_date is not None:
        return ('date', event_date)
    return None


def _flc_event_observed_at(measurement):
    """Sort key for the collection time, falling back to the measurement date."""
    event_at = getattr(measurement, 'measurement_datetime', None)
    if event_at is not None:
        return (
            event_at.date(), event_at.hour, event_at.minute,
            event_at.second, event_at.microsecond, 1,
        )
    event_date = getattr(measurement, 'measurement_date', None) or date.min
    return (event_date, 0, 0, 0, 0, 0)


def _flc_events(
    measurements, code_fields: Mapping[str, tuple[str, Callable]],
):
    """FLC rows grouped by same lab event, newest collection time first.

    OMOP Measurement has no specimen identifier in this schema, so the grouping
    key is the best available event identity (qualified measurement_event_id,
    visit + timestamp/date, then timestamp/date). Rows without any key never
    join a pair. Grouping shares one event's kappa, lambda and reported ratio,
    so values from separate draws are never combined.

    The snapshot is ordered by date and row id, not collection time. Sort the
    grouped events explicitly so a later draw on the same day wins even when
    its rows were inserted first.
    """
    events = {}
    for measurement in measurements:
        if measurement.value_as_number is None:
            continue
        field = _lab_field_for_measurement(measurement, code_fields)
        if field not in _FLC_FIELDS and field != 'kappa_lambda_ratio':
            continue
        key = _flc_event_key(measurement)
        if key is None:
            continue
        event = events.setdefault(
            key, {'observed_at': _flc_event_observed_at(measurement), 'rows': {}},
        )
        event['observed_at'] = max(
            event['observed_at'], _flc_event_observed_at(measurement),
        )
        event['rows'].setdefault(field, measurement)
    return sorted(
        events.values(), key=lambda event: event['observed_at'], reverse=True,
    )


def _flc_reported_ratio(rows):
    """The event's own reported kappa/lambda ratio, or None when unusable."""
    ratio_row = rows.get('kappa_lambda_ratio')
    if ratio_row is None or _operator_is_bounded(ratio_row):
        return None
    try:
        candidate = Decimal(str(ratio_row.value_as_number))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if candidate.is_finite() and candidate > 0:
        return candidate
    return None


def _flc_concentration(row):
    """A convertible, finite, non-negative chain result in mg/L, else None."""
    if _operator_is_bounded(row):
        return None
    value = flc_to_canonical(row.value_as_number, row.unit_source_value)
    if value is None or not value.is_finite() or value < 0:
        return None
    return value


def _flc_component_for_event(event):
    """Evaluate the IMWG FLC component from one lab event's own results.

    A complete convertible pair is evaluated with the reviewed window and
    absolute threshold. When one chain is missing, the same laboratory report
    still settles the criterion only when its own reported ratio is normal
    (ratio not abnormal), or when the abnormal ratio plus the available chain
    proves the absolute threshold for the involved side. Anything less leaves
    the component unknown rather than inventing a negative from missing data.
    """
    rows = event['rows']
    kappa_row = rows.get('kappa_flc')
    lambda_row = rows.get('lambda_flc')
    kappa_exact = kappa_row is not None and not _operator_is_bounded(kappa_row)
    lambda_exact = lambda_row is not None and not _operator_is_bounded(lambda_row)
    if kappa_exact and lambda_exact:
        kappa = _flc_concentration(kappa_row)
        lam = _flc_concentration(lambda_row)
        if kappa is None or lam is None or lam == 0:
            # The newest complete pair is unusable; an older draw cannot
            # resurrect a stale threshold result.
            return _FLC_COMPONENT_STOP
        ratio = kappa / lam
        if not (ratio < _FLC_RATIO_NORMAL_LOW or ratio > _FLC_RATIO_NORMAL_HIGH):
            return False
        return (kappa >= _FLC_IMWG_ABSOLUTE_MG_L
                or lam >= _FLC_IMWG_ABSOLUTE_MG_L)

    # One chain is absent or only a comparison bound: ignore the bounded number
    # as an exact concentration and let the same report's exact results decide.
    both_rows_present = kappa_row is not None and lambda_row is not None
    inconclusive = _FLC_COMPONENT_STOP if both_rows_present else _FLC_COMPONENT_UNKNOWN
    ratio = _flc_reported_ratio(rows)
    if ratio is None:
        return inconclusive
    if not (ratio < _FLC_RATIO_NORMAL_LOW or ratio > _FLC_RATIO_NORMAL_HIGH):
        # A normal ratio cannot satisfy the FLC criterion, even without the
        # individual chain values.
        return False

    kappa = _flc_concentration(kappa_row) if kappa_exact else None
    lam = _flc_concentration(lambda_row) if lambda_exact else None
    if kappa_exact and kappa is None:
        return inconclusive
    if lambda_exact and lam is None:
        return inconclusive
    if ratio > _FLC_RATIO_NORMAL_HIGH:
        if kappa is not None:
            return kappa >= _FLC_IMWG_ABSOLUTE_MG_L
        if lam is not None and lam * _FLC_RATIO_NORMAL_HIGH >= _FLC_IMWG_ABSOLUTE_MG_L:
            # kappa > 1.65 * lambda, so kappa is above the threshold too.
            return True
        return inconclusive
    if lam is not None:
        return lam >= _FLC_IMWG_ABSOLUTE_MG_L
    if (kappa is not None
            and kappa / _FLC_RATIO_NORMAL_LOW >= _FLC_IMWG_ABSOLUTE_MG_L):
        # lambda > kappa / 0.26, so lambda is above the threshold too.
        return True
    return inconclusive


def _flc_component_from_values(kappa, lam, ratio):
    """Evaluate the FLC component from stored record values (direct edits).

    A fresh record has no transient per-event rows, so the same thresholds and
    partial-ratio rule run over its stored canonical chain values and reported
    ratio. A complete pair still uses the computed ratio; when one chain is
    missing the recorded ratio may settle the component as on refresh.
    """
    kappa_dec = _decimal_or_none(kappa)
    lam_dec = _decimal_or_none(lam)
    ratio_dec = _decimal_or_none(ratio)
    if ratio_dec is not None and ratio_dec <= 0:
        ratio_dec = None
    if kappa_dec is not None and lam_dec is not None:
        if lam_dec == 0:
            return None
        computed = kappa_dec / lam_dec
        if not (computed < _FLC_RATIO_NORMAL_LOW
                or computed > _FLC_RATIO_NORMAL_HIGH):
            return False
        return (kappa_dec >= _FLC_IMWG_ABSOLUTE_MG_L
                or lam_dec >= _FLC_IMWG_ABSOLUTE_MG_L)
    if ratio_dec is None:
        return None
    if not (ratio_dec < _FLC_RATIO_NORMAL_LOW
            or ratio_dec > _FLC_RATIO_NORMAL_HIGH):
        return False
    if ratio_dec > _FLC_RATIO_NORMAL_HIGH:
        if kappa_dec is not None:
            return kappa_dec >= _FLC_IMWG_ABSOLUTE_MG_L
        if (lam_dec is not None
                and lam_dec * _FLC_RATIO_NORMAL_HIGH >= _FLC_IMWG_ABSOLUTE_MG_L):
            return True
        return None
    if lam_dec is not None:
        return lam_dec >= _FLC_IMWG_ABSOLUTE_MG_L
    if (kappa_dec is not None
            and kappa_dec / _FLC_RATIO_NORMAL_LOW >= _FLC_IMWG_ABSOLUTE_MG_L):
        return True
    return None


def _select_flc_component(
    measurements, code_fields: Mapping[str, tuple[str, Callable]] | None = None,
):
    """The IMWG FLC component from the newest event that can evaluate it.

    An incomplete report without enough same-report evidence is skipped so an
    older complete same-event pair still answers; an unusable complete pair
    stops the search (unknown), matching the pair selector.
    """
    if code_fields is None:
        code_fields = resolve_lab_code_fields(measurements)
    for event in _flc_events(measurements, code_fields):
        outcome = _flc_component_for_event(event)
        if outcome is _FLC_COMPONENT_UNKNOWN:
            continue
        if outcome is _FLC_COMPONENT_STOP:
            return None
        return outcome
    return None


def _select_flc_pair_with_ratio(
    measurements, code_fields: Mapping[str, tuple[str, Callable]] | None = None,
):
    """Return the newest complete kappa/lambda pair and its same-event ratio.

    A ratio must not combine kappa from one draw with lambda from another. The
    newest event that contains both chains decides; if its units cannot be
    converted, the pair is unknown rather than falling back to an older event.
    Events with only one chain are skipped because they cannot form a ratio.
    The reported ratio is included only when it belongs to the selected event.
    """
    if code_fields is None:
        code_fields = resolve_lab_code_fields(measurements)
    for event in _flc_events(measurements, code_fields):
        rows = event['rows']
        kappa_row = rows.get('kappa_flc')
        lambda_row = rows.get('lambda_flc')
        if kappa_row is None or lambda_row is None:
            continue
        if _operator_is_bounded(kappa_row) or _operator_is_bounded(lambda_row):
            return None
        kappa = flc_to_canonical(
            kappa_row.value_as_number, kappa_row.unit_source_value,
        )
        lam = flc_to_canonical(
            lambda_row.value_as_number, lambda_row.unit_source_value,
        )
        if kappa is None or lam is None:
            return None
        if not kappa.is_finite() or not lam.is_finite() or kappa < 0 or lam < 0:
            return None
        ratio_row = rows.get('kappa_lambda_ratio')
        if ratio_row is not None and _operator_is_bounded(ratio_row):
            # Keep the exact same-draw pair for the displayed ratio, but mark
            # the reported ratio unusable so SLiM cannot replace it with a
            # computed ratio and turn '<99' into a positive result.
            return kappa, lam, _FLC_RATIO_BOUNDED
        return kappa, lam, _flc_reported_ratio(rows)
    return None


def _select_flc_pair(
    measurements, code_fields: Mapping[str, tuple[str, Callable]] | None = None,
):
    """Return the newest complete kappa/lambda pair from one lab event."""
    selected = _select_flc_pair_with_ratio(measurements, code_fields)
    return selected[:2] if selected is not None else None


def _meets_flc_criterion(
    kappa: Decimal | None,
    lam: Decimal | None,
    reported_ratio: Decimal | None,
) -> bool:
    """Whether the SLiM light chain criterion is established.

    ``kappa`` and ``lam`` are a same-event pair already converted to mg/L.
    Both halves must hold, so a reported ratio without that pair is unproven
    rather than satisfied. Ratios use Decimal to keep an exact 100 inclusive.
    """
    if kappa is None or lam is None:
        return False
    if reported_ratio is _FLC_RATIO_BOUNDED:
        return None

    if reported_ratio is not None:
        ratio = reported_ratio
    elif lam > 0:
        ratio = kappa / lam
    else:
        return False
    if ratio <= 0:
        return False

    if ratio >= _SLIM_FLC_RATIO:
        involved = kappa
    elif ratio <= 1 / _SLIM_FLC_RATIO:
        involved = lam
    else:
        return False

    return involved >= _SLIM_INVOLVED_FLC_MG_L


#: Canonical PatientRecord inputs for the two MM defining events. A direct edit
#: to any of them re-derives the verdict for that event without waiting for the
#: next OMOP refresh.
MEETS_CRAB_INPUT_FIELDS = frozenset({
    'hemoglobin_g_dl', 'serum_calcium_mg_dl', 'creatinine_clearance_ml_min',
    'egfr_ml_min_173m2', 'serum_creatinine_mg_dl', 'bone_lesions',
})
#: A source-pair edit can move the verdict even when the rounded canonical
#: column stays the same, so the pair and its unit are CRAB triggers too.
_CRAB_INPUT_TRIGGERS = MEETS_CRAB_INPUT_FIELDS | frozenset(
    _CRAB_PAIR_TRIGGER_FIELDS)
#: The two SLiM criteria, each with the record fields that carry its evidence.
#: A pending edit moves only the criterion its own inputs belong to; the other
#: one keeps the scan's assessment, so evidence from different draws or from
#: different measurements is never recombined into a single verdict (#2876).
_SLIM_SIXTY_INPUTS = frozenset({'clonal_plasma_cells'})
_SLIM_LIGHT_INPUTS = frozenset({'kappa_flc', 'lambda_flc', 'kappa_lambda_ratio'})
MEETS_SLIM_INPUT_FIELDS = _SLIM_SIXTY_INPUTS | _SLIM_LIGHT_INPUTS


def _decimal_or_none(value):
    """A finite non-negative Decimal, or None for a missing/invalid input."""
    if value is None or value == '':
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not number.is_finite() or number < 0:
        return None
    return number


#: ``bone_lesions`` answers that are a lesion and that are none. The writers
#: emit Yes / No / Unknown (the curated choices) and Present / Absent (the OMOP
#: extractor); CancerBot's source answers are counts (1, 2, >2).
_BONE_LESIONS_POSITIVE = frozenset({
    'present', 'yes', 'true', '1', '2', '>2', 'more than 2', 'more than two',
})
_BONE_LESIONS_NEGATIVE = frozenset({'absent', 'no', 'false', '0', 'none', 'negative'})


def _bone_lesions_component(value):
    """True for a recognised lesion, False for a recognised negative, else None.

    ``bone_lesions`` is stored as free text. Only an answer known to mean a
    lesion counts: "Unknown", "Indeterminate" or "Not detected" read as a
    lesion set CRAB with no evidence. Treating an explicit negative as
    evidence is what lets a fully negative CRAB work-up answer "not met"
    instead of "unknown".
    """
    if value is None:
        return None
    text = str(value).strip().casefold()
    if text in _BONE_LESIONS_POSITIVE:
        return True
    if text in _BONE_LESIONS_NEGATIVE:
        return False
    return None


def _stored_decimal(value, places):
    """A CRAB input at the precision its column stores.

    A full refresh hands over the extractor's number while an edit reads the
    saved column. Comparing the unrounded number made a verdict move with no
    new evidence: an eGFR of 39.99 is 40.0 beside the 40 threshold once the
    column keeps one decimal (#3101 review). Half-up is the rounding
    PostgreSQL's ``numeric`` applies on save.
    """
    number = _decimal_or_none(value)
    if number is None:
        return None
    return number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _pending_crab_fields(patient_info):
    """Canonical CRAB fields a pending edit owns: a typed value has no range."""
    pending = set(patient_info.user_edited_fields or ())
    fields = {
        field for field in (*_CRAB_RELATIVE_LOW, *_CRAB_RELATIVE_HIGH)
        if field in pending
    }
    for source, canonical in _SOURCE_PAIR_CANONICALS.items():
        if source in pending:
            fields.add(canonical)
    return fields


def _crab_relative_bounds(reference_ranges, field, canonical_value, places,
                          pending_fields=frozenset()):
    """The winning result's exact value and own LLN/ULN, or ``(None, None, None)``.

    A bound is kept beside the value it described, so it applies only while
    that value is still the record's: a curated mapping or a pending edit that
    replaced the number cannot borrow another result's range (#3101). The
    stored entry carries the unrounded converted value; it belongs to the
    canonical read-model when it quantises to the same stored column.
    """
    if field in pending_fields:
        return None, None, None
    entry = (reference_ranges or {}).get(field)
    if entry is None or canonical_value is None:
        return None, None, None
    selected, low, high = entry
    exact = _decimal_or_none(selected)
    if exact is None or _stored_decimal(exact, places) != canonical_value:
        return None, None, None
    return exact, low, high


def _crab_pair_exact(patient_info, field, canonical_value, places):
    """The unrounded converted value of the record's source pair, or None.

    A clinical threshold reads the conversion before the display column's
    rounding (30.9 umol/L bilirubin is 1.807 mg/dL, not 1.8; 2.745 mmol/L
    calcium is 11.002 mg/dL, not 11.0). The pair must still describe the
    canonical on the record; a stale pair is ignored.
    """
    if canonical_value is None:
        return None
    if field == HEMOGLOBIN_CANONICAL:
        recognised, exact = hemoglobin_converted_from_pair(
            getattr(patient_info, HEMOGLOBIN_PAIR, None),
            getattr(patient_info, HEMOGLOBIN_UNIT, None),
        )
    elif field == CREATININE_CANONICAL:
        recognised, exact = creatinine_converted_from_pair(
            getattr(patient_info, CREATININE_PAIR, None),
            getattr(patient_info, CREATININE_UNIT, None),
        )
    else:
        spec = _CHEMISTRY_PAIRS.get(field)
        if spec is None:
            return None
        recognised, exact = chemistry_converted_from_pair(
            field, getattr(patient_info, spec['value'], None),
            getattr(patient_info, spec['unit'], None),
        )
    if not recognised or exact is None:
        return None
    if _stored_decimal(exact, places) != canonical_value:
        return None
    return exact


def crab_projection_value(patient_info, field, value, *, from_pair=False):
    """The exact converted CRAB value to project.

    A source-pair write stores the lab's reported number beside the rounded
    canonical column, so the projected fact carries the unrounded conversion
    (99.99 g/L hemoglobin is 9.999 g/dL; 2.745 mmol/L calcium is 11.002 mg/dL).
    For an unchanged input the exact winning value in crab_reference_bounds is
    used instead, so a date-only correction does not throw away the original
    precision (#2430).
    """
    if field not in _CRAB_PAIR_FIELDS or value is None:
        return value
    places = 2 if field == CREATININE_CANONICAL else 1
    canonical = _stored_decimal(value, places)
    if canonical is None:
        return value
    if from_pair:
        exact = _crab_pair_exact(patient_info, field, canonical, places)
        return exact if exact is not None else value
    entry = _crab_bounds_from_record(patient_info).get(field)
    if entry is None:
        return value
    exact, _low, _high = entry
    if _stored_decimal(exact, places) != canonical:
        return value
    return exact


#: What ``_CLEARANCE_FIELD`` maps to among the reference bounds when the newest
#: clearance is unreadable and no newer eGFR exists. The column alone cannot
#: say it: None there also means that no clearance was measured (#3423).
_UNREADABLE_RESULT = (None, None, None)


def _crab_bounds_json(ranges):
    """The record's serialisable form of ``{field: (value, low, high)}``."""
    return {
        field: {
            'value': None if value is None else str(value),
            'low': None if low is None else str(low),
            'high': None if high is None else str(high),
        }
        for field, (value, low, high) in ranges.items()
    }


def _crab_bounds_from_record(patient_info):
    """The reference bounds stored on the record, as Decimals.

    Reading them from the record, not from OMOP, is what keeps a direct edit
    from reloading history (``test_direct_save_never_reads_omop_history``).
    """
    raw = patient_info.crab_reference_bounds or {}
    ranges = {}
    for field, entry in raw.items():
        if field == _CLEARANCE_FIELD:
            ranges[field] = _UNREADABLE_RESULT
            continue
        if not isinstance(entry, dict) or entry.get('value') in (None, ''):
            continue
        try:
            value = Decimal(str(entry['value']))
            low = (None if entry.get('low') in (None, '')
                   else Decimal(str(entry['low'])))
            high = (None if entry.get('high') in (None, '')
                    else Decimal(str(entry['high'])))
        except (InvalidOperation, TypeError, ValueError):
            continue
        ranges[field] = (value, low, high)
    return ranges


def _anemia_component(value, low):
    """IMWG anemia: value < 10 g/dL, or more than 2 g/dL below its own LLN.

    With no LLN the fixed threshold decides and the relative half is not
    asserted negative — the owner's fallback for a result without a reference
    range (#3101). A 0 g/dL row is a placeholder, not a blood count.
    """
    if value is None or value <= 0:
        return None
    if value < Decimal('10'):
        return True
    return low is not None and value < low - _CRAB_RELATIVE_LOW['hemoglobin_g_dl']


def _hypercalcaemia_component(value, high):
    """IMWG hypercalcaemia: value > 11 mg/dL, or more than 1 mg/dL above ULN.

    With no ULN the fixed threshold decides, as anemia's does (#3101).
    """
    if value is None or value <= 0:
        # 0 mg/dL is a placeholder, not a calcium result (#3101 review).
        return None
    if value > Decimal('11'):
        return True
    return high is not None and value > high + _CRAB_RELATIVE_HIGH['serum_calcium_mg_dl']


def derive_meets_crab(patient_info: PatientRecord, reference_ranges=None):
    """Three-valued CRAB from the record's canonical inputs.

    The one CRAB rule: a direct edit and a full refresh without a stated CRAB
    fact both call it (#2480). A stated CRAB fact is kept by the refresh
    but not yet by an edit (#2520).

    The rule is IMWG 2014, chosen by the clinical owner over cb-v2's narrower
    wording (#3101): hemoglobin < 10 g/dL or more than 2 g/dL below its own
    LLN, calcium > 11 mg/dL or more than 1 mg/dL above its own ULN, and a renal
    arm that is an OR — measured creatinine clearance < 40 mL/min, else eGFR
    < 40 mL/min/1.73 m2 when no clearance is recorded, or serum creatinine > 2
    mg/dL however normal the filtration is. A positive component establishes
    CRAB; a negative answer requires every component to be evaluated,
    otherwise the result stays unknown rather than asserting a defining event
    that was never assessed ("not enough data" is Unknown, slide 15).

    IMWG's relative arms are read from the winning result's own reference
    range, in its canonical unit: hemoglobin more than 2 g/dL below LLN,
    calcium more than 1 mg/dL above ULN, OR with the fixed thresholds.
    ``reference_ranges`` carries ``{field: (value, low, high)}`` from the
    extractor or the edit path's own selection; a bound only applies when the
    value it was stored with is still the record's value, so a curated mapping
    that replaced the number cannot borrow another fact's range. With no
    usable bound the fixed threshold decides and the relative half is not
    asserted negative, and no predefined universal LLN/ULN is used (#3101).
    A bound exists only where a source sent one: the production ETL's
    Measurement entity has no range columns (staging holds 0 ranged rows among
    its 10,009 CRAB rows; 92 of 278,150 measurements carry one overall, none of
    them CRAB), while promop's optional FHIR sync imports ``referenceRange``, so
    a bundle-imported record can carry one.

    The bone arm reads the count bucket first and the derived
    ``bone_lesion_presence`` when the bucket is empty, so a presence-only fact
    that says "no lesions seen" still answers "not met" (#3076).
    """
    hgb_canonical = _stored_decimal(patient_info.hemoglobin_g_dl, 1)
    calcium_canonical = _stored_decimal(patient_info.serum_calcium_mg_dl, 1)
    pending_crab = _pending_crab_fields(patient_info)
    hgb_exact, hgb_low, _hgb_high = _crab_relative_bounds(
        reference_ranges, 'hemoglobin_g_dl', hgb_canonical, 1, pending_crab)
    calcium_exact, _calcium_low, calcium_high = _crab_relative_bounds(
        reference_ranges, 'serum_calcium_mg_dl', calcium_canonical, 1,
        pending_crab)
    hgb = hgb_exact
    if hgb is None:
        hgb = _crab_pair_exact(
            patient_info, 'hemoglobin_g_dl', hgb_canonical, 1)
    if hgb is None:
        hgb = hgb_canonical
    calcium = calcium_exact
    if calcium is None:
        calcium = _crab_pair_exact(
            patient_info, 'serum_calcium_mg_dl', calcium_canonical, 1)
    if calcium is None:
        calcium = calcium_canonical
    clearance = _stored_decimal(patient_info.creatinine_clearance_ml_min, 1)
    if clearance is not None and clearance <= 0:
        # 0 mL/min fits the column but is an ETL placeholder, as a 0 g/dL
        # hemoglobin is; an anuric patient's creatinine still decides (#2485).
        clearance = None
    egfr = _stored_decimal(patient_info.egfr_ml_min_173m2, 1)
    if egfr is not None and egfr <= 0:
        egfr = None
    creatinine_canonical = _stored_decimal(
        patient_info.serum_creatinine_mg_dl, 2)
    creatinine_exact, _creatinine_low, _creatinine_high = _crab_relative_bounds(
        reference_ranges, 'serum_creatinine_mg_dl', creatinine_canonical, 2,
        pending_crab)
    creatinine = creatinine_exact
    if creatinine is None:
        creatinine = _crab_pair_exact(
            patient_info, 'serum_creatinine_mg_dl', creatinine_canonical, 2)
    if creatinine is None:
        creatinine = creatinine_canonical
    # eGFR stands in only when no measured clearance is recorded: IMWG's 40
    # mL/min is the clearance itself, and a recorded clearance decides first.
    filtration = clearance if clearance is not None else egfr
    renal = filtration < _CRAB_FILTRATION_FLOOR if filtration is not None else None
    if (renal is False and clearance is None
            and _CLEARANCE_FIELD in (reference_ranges or {})):
        # A clearance was measured and cannot be read. An eGFR no newer than
        # it cannot say that clearance is normal (#3423 review).
        renal = None
    if creatinine is not None and creatinine > Decimal('2'):
        # The renal arm is an OR: a normal filtration does not cancel a
        # creatinine above 2. A normal creatinine cannot decide the arm the
        # other way when no clearance or eGFR was measured: IMWG's clearance
        # criterion is unassessed, not negative (#3101 review).
        renal = True
    bone = _bone_lesions_component(patient_info.bone_lesions)
    pending_presence = (
        'bone_lesion_presence' in (patient_info.user_edited_fields or ())
        and patient_info.bone_lesion_presence is not None
    )
    if pending_presence:
        # A pending patient answer outranks the count (record-first): an older
        # imported count must not overrule it before its projection lands.
        bone = bool(patient_info.bone_lesion_presence)
    elif bone is None and patient_info.bone_lesion_presence is not None:
        # The count bucket is the newer, more specific answer (#3076); a
        # presence-only fact still counts as an assessed bone arm, and its
        # negative answer is what lets a full work-up say "not met".
        bone = bool(patient_info.bone_lesion_presence)
    components = [
        _anemia_component(hgb, hgb_low),
        _hypercalcaemia_component(calcium, calcium_high),
        renal,
        bone,
    ]
    if any(component is True for component in components):
        return True
    if all(component is not None for component in components):
        return False
    return None


def _slim_record_components(patient_info: PatientRecord) -> dict:
    """The record's own assessment of each SLiM criterion, three-valued.

    ``None`` means the criterion has no usable input. The light-chain
    criterion reads the record's two chains as one pair, which is why a caller
    that also holds the OMOP scan's assessment keeps it for the criterion the
    edit did not touch: the record's fields can come from different draws.
    """
    plasma = _decimal_or_none(patient_info.clonal_plasma_cells)
    sixty = None if plasma is None else plasma >= Decimal('60')
    kappa = _decimal_or_none(patient_info.kappa_flc)
    lam = _decimal_or_none(patient_info.lambda_flc)
    ratio = _decimal_or_none(patient_info.kappa_lambda_ratio)
    if kappa is None or lam is None:
        light = None
    else:
        light = _meets_flc_criterion(kappa, lam, ratio)
    return {'sixty': sixty, 'light': light}


def _edited_light_component(patient_info, changed, same_event_pair):
    """The light criterion an edit assesses, without pairing across draws.

    Only a complete pair may satisfy it: the scan's same-event chain pair with a
    reported ratio the edit supplies, or two chains the edit itself supplies.
    One chain from the reader beside the counterpart derivation happened to
    select from another draw is not a pair, so the criterion stays unknown
    rather than asserting the defining event.
    """
    ratio_edited = 'kappa_lambda_ratio' in changed
    ratio = _decimal_or_none(patient_info.kappa_lambda_ratio) if ratio_edited else None
    kappa_edited = 'kappa_flc' in changed
    lam_edited = 'lambda_flc' in changed
    if not (kappa_edited or lam_edited):
        # Only the ratio is the edit: it carries no concentration, so the scan's
        # same-event pair supplies the involved-chain burden.
        if same_event_pair is None or ratio is None:
            return None
        return _meets_flc_criterion(same_event_pair[0], same_event_pair[1], ratio)
    if not (kappa_edited and lam_edited):
        return None
    kappa = _decimal_or_none(patient_info.kappa_flc)
    lam = _decimal_or_none(patient_info.lambda_flc)
    if kappa is None or lam is None:
        return None
    return _meets_flc_criterion(kappa, lam, ratio)


def _combine_slim(sixty, light):
    """One SLiM verdict from its two criteria (each True/False/None).

    A positive criterion establishes the event; a negative answer needs both
    criteria assessed and unmet, otherwise the result is unknown ("not enough
    data") rather than asserting that the defining event was never met. MRI
    lesions are not assessed, so False speaks only for the two laboratory
    criteria (#3077).
    """
    if sixty is True or light is True:
        return True
    if sixty is False and light is False:
        return False
    return None


def _confirmed_slim_fields(patient_info: PatientRecord, changed, scan_components) -> set:
    """Pending SLiM values the next refresh would confirm by value.

    The refresh retires a pending field whose value matches its derivation
    before it recomputes the verdict. Applying the same rule here keeps a save
    from treating a just-restored value as an unbacked override and answering
    differently from that refresh (#2885).
    """
    newest = scan_components.get('newest') or {}
    values = {
        'clonal_plasma_cells': patient_info.clonal_plasma_cells,
        'kappa_flc': patient_info.kappa_flc,
        'lambda_flc': patient_info.lambda_flc,
        'kappa_lambda_ratio': patient_info.kappa_lambda_ratio,
    }
    return {
        field for field in set(changed) & MEETS_SLIM_INPUT_FIELDS
        if _derived_value_matches(field, newest.get(field), values[field])
    }


def derive_meets_slim(patient_info: PatientRecord, *, scan_components=None,
                      changed_fields=None):
    """Three-valued SLiM from the record's canonical inputs.

    Uses the same Sixty and Light-chain rule as :func:`_get_mm_specific_data`,
    including the involved-chain burden guard. The MRI-lesion criterion is not
    inferred here: ``bone_lesions`` is a shared CRAB presence flag whose value
    set does not distinguish "one lesion" from "more than one", so treating any
    recorded value as the SLiM-M criterion would invent a positive.

    ``scan_components`` is the refresh's per-criterion assessment (the same-draw
    FLC pair and any qualifying marrow measurement). When it is given, only the
    criterion named by ``changed_fields`` is re-read from the record and the
    other keeps the scan's answer, so a pending edit of one input cannot
    recombine the other criterion's evidence from the record (`#2876`). Without
    it — in-memory callers, which do not read OMOP history — both criteria come
    from the record. A pending value that matches the newest live evidence the
    refresh would derive is confirmed, not an override (#2885). There is no
    implicit record fallback for the scan-backed path: the scan reads the live
    evidence, including the mapped marrow the refresh can fill the record from.
    """
    record = _slim_record_components(patient_info)
    if scan_components is None:
        return _combine_slim(record['sixty'], record['light'])
    changed = (
        MEETS_SLIM_INPUT_FIELDS if changed_fields is None else set(changed_fields)
    )
    changed -= _confirmed_slim_fields(patient_info, changed, scan_components)
    sixty = (
        record['sixty'] if changed & _SLIM_SIXTY_INPUTS
        else scan_components.get('sixty')
    )
    if changed & _SLIM_LIGHT_INPUTS:
        light = _edited_light_component(
            patient_info, changed, scan_components.get('pair'),
        )
    else:
        light = scan_components.get('light')
    return _combine_slim(sixty, light)


#: Imported marker concept names -> the picker's reviewed label (#2574). A
#: bounded match, not a substring: "CD50" is not CD5, and a name that mentions
#: two markers (a kappa/lambda ratio) names neither.
_PROTEIN_MARKERS = (
    (r'CD-?38', 'CD38'), (r'CD-?49D', 'CD49d'), (r'CD-?19', 'CD19'),
    (r'CD-?20', 'CD20'), (r'CD-?23', 'CD23'), (r'CD-?5', 'CD5'),
    (r'ZAP-?70', 'ZAP-70'), (r'KAPPA', 'Kappa light chain'),
    (r'LAMBDA', 'Lambda light chain'),
)
_PROTEIN_MARKER_RES = tuple(
    (re.compile(rf'(?<![A-Z0-9]){pattern}(?![0-9])'), label)
    for pattern, label in _PROTEIN_MARKERS
)
#: Both the raw answer and the picker's own spelling, so a re-import of an
#: already-normalised value does not turn "+ve" into "CD5: +ve".
#: Qualitative answers only. A numeric result ("1") is a concentration, not a
#: positive expression, and must not manufacture a marker.
_PROTEIN_POSITIVE = frozenset({
    'positive', 'pos', '+', '+ve', 've+', 'present', 'true',
})
_PROTEIN_NEGATIVE = frozenset({
    'negative', 'neg', '-', '-ve', 've-', 'absent', 'false',
})
#: A name that carries one of these is a panel, a ratio or a quantitative
#: assay, not the qualitative expression the picker lists.
_PROTEIN_MARKER_EXCLUDES = ('/', 'RATIO', 'FREE', 'SERUM', 'PLASMA', 'CONCENTRATION')


def _protein_marker_label(concept_name):
    """The picker label for an imported marker concept name, or None.

    Exactly one marker must match: an ambiguous name (kappa/lambda ratio, a
    panel) is not one of the picker's answers.
    """
    upper = (concept_name or '').upper()
    if any(token in upper for token in _PROTEIN_MARKER_EXCLUDES):
        return None
    labels = {label for pattern, label in _PROTEIN_MARKER_RES if pattern.search(upper)}
    return labels.pop() if len(labels) == 1 else None


def _mapped_slim_values(snapshot: OmopSnapshot) -> dict:
    """Live SLiM values an approved mapping carries, newest first.

    Reads both OMOP tables the refresh's curated pass can fill a field from.
    Marrow keeps every value (the criterion is any qualifying result); the
    chain and ratio values are only used to decide whether a pending value is
    already backed, never to form a same-event pair.
    """
    from omop_core.models import FieldConceptMapping
    from omop_core.services.write_descriptor import mapping_target_for
    mappings = FieldConceptMapping.objects.filter(
        field_name__in=MEETS_SLIM_INPUT_FIELDS, status='approved',
        concept_id__isnull=False,
    ).exclude(value_kind='json').values_list(
        'field_name', 'omop_table', 'concept_id', 'source_value',
        'concept__concept_code')
    rows = {}
    for field, omop_table, concept_id, source_value, concept_code in mappings:
        target = mapping_target_for(omop_table)
        if target == 'measurement':
            table_rows = snapshot.measurements
        elif target == 'observation':
            table_rows = snapshot.observations
        else:
            continue
        source = source_value or concept_code
        concept_attr = f'{target}_concept_id'
        source_attr = f'{target}_source_value'
        date_attr = f'{target}_date'
        id_attr = f'{target}_id'
        for row in table_rows:
            if (getattr(row, concept_attr) != concept_id
                    or getattr(row, source_attr) != source):
                continue
            value = (
                row.value_as_number if row.value_as_number is not None
                else row.value_as_string
            )
            value = _decimal_or_none(value)
            if value is None:
                continue
            rows.setdefault(field, []).append((
                getattr(row, date_attr) or date.min,
                getattr(row, id_attr), value,
            ))
    result = {}
    for field, found in rows.items():
        found.sort(key=lambda item: (item[0], item[1]), reverse=True)
        result[field] = {
            'all': [value for _date, _pk, value in found],
            'newest': found[0][2],
        }
    return result


def _slim_components_from_snapshot(snapshot: OmopSnapshot) -> dict:
    """The scan's per-criterion SLiM answer for one snapshot.

    Sixty reads the routed marrow rows (including a percentage an approved
    mapping carried as text); when those do not establish the criterion, it
    reads every live marrow result an approved mapping carries in either OMOP
    table, so an older qualifying result counts and a deleted row cannot become
    a positive. Light reads the newest same-event kappa/lambda pair. Each
    criterion is three-valued: no usable result is unknown, not "not met", so an
    edit's partial evidence agrees with the scan (#2876).

    The refresh and a SLiM-input edit share this function, so the value a save
    returns cannot drift from the one the next refresh derives.
    """
    # SLiM = Sixty (plasma cells ≥60%), Light chain ratio ≥100, or MRI lesions
    # (MRI lesions are not tracked in OMOP, so we check plasma cells and FLC).
    # EHR rows carry the display name in source_value and the LOINC on the
    # concept, so a source_value-only filter saw demo data and nothing else.
    cached = snapshot.slim_components_cache.get('components')
    if cached is not None:
        return cached
    slim_vals = {}
    code_fields = _lab_routing(snapshot)
    slim_match_values = _slim_match_values(code_fields)
    _slim_candidates = _rows_by_codes(snapshot, slim_match_values) + _rows_by_sources(snapshot, slim_match_values)
    # Deduplicate (a row could appear in both indexes) via seen set
    _slim_seen = set()
    slim_measurements = []
    for m in _slim_candidates:
        if m.measurement_id in _slim_seen:
            continue
        # A row that matched on source_value resolved its concept to some other
        # code; _lab_field_for_measurement falls back to the display name map.
        field = _lab_field_for_measurement(m, code_fields)
        if field not in _SLIM_FIELDS:
            continue
        value = m.value_as_number
        if value is None and field == 'clonal_plasma_cells':
            # An approved mapping can carry the percentage as text; the scan
            # reads the evidence the record's own Sixty assessment reads, so a
            # qualifying marrow result is not invisible to it (#2876).
            value = _decimal_or_none(m.value_as_string)
        if value is None:
            continue
        _slim_seen.add(m.measurement_id)
        slim_measurements.append((m, field, float(value)))
    slim_measurements.sort(
        key=lambda item: (item[0].measurement_date or date.min, item[0].measurement_id))
    for m, field, value in slim_measurements:
        slim_vals.setdefault(field, []).append((value, m.unit_source_value))

    # Only a usable percentage can assess the criterion: a negative or
    # non-finite row is no evidence, the same rule `_slim_record_components`
    # applies to the record's value. The list is oldest first, so its last item
    # is the value the record's own column would show.
    marrow_values = [
        _decimal_or_none(value)
        for value, _unit in slim_vals.get('clonal_plasma_cells', ())
    ]
    marrow_values = [value for value in marrow_values if value is not None]
    flc_pair = _select_flc_pair_with_ratio(snapshot.measurements, code_fields)

    # The newest value per input is what the full refresh would derive, so a
    # pending value equal to it is confirmed and must not override the scan.
    # The display value is the raw result (the lab reader does not convert an
    # unrecognised chain unit here) and, for marrow, the newest numeric routed
    # result; the text a mapping carries is criterion evidence, not the column.
    newest = {'clonal_plasma_cells': None}
    for m, field, value in slim_measurements:
        if field == 'clonal_plasma_cells':
            if m.value_as_number is not None:
                newest[field] = _decimal_or_none(value)
        elif field in ('kappa_flc', 'lambda_flc'):
            newest[field] = _decimal_or_none(value)
        elif field == 'kappa_lambda_ratio':
            newest[field] = _decimal_or_none(value)

    # Approved mappings can carry a result the lab routing does not name, in
    # either table. Marrow adds every value (any qualifying result); chain and
    # ratio values only fill a missing display value for confirmation and never
    # form a same-event pair.
    need_mapped = (
        not any(value >= Decimal('60') for value in marrow_values)
        or any(field not in newest for field in _SLIM_LIGHT_INPUTS)
    )
    mapped = _mapped_slim_values(snapshot) if need_mapped else {}
    mapped_marrow = mapped.get('clonal_plasma_cells') or {}
    if not any(value >= Decimal('60') for value in marrow_values):
        marrow_values = marrow_values + mapped_marrow.get('all', [])
    if newest['clonal_plasma_cells'] is None and mapped_marrow:
        newest['clonal_plasma_cells'] = mapped_marrow['newest']
    for field in _SLIM_LIGHT_INPUTS:
        if newest.get(field) is None and field in mapped:
            newest[field] = mapped[field]['newest']

    # Ratio alone is not enough. A patient with both chains low reaches a ratio
    # of 100 without the absolute burden, and this decides a myeloma defining
    # event.
    components = {
        'sixty': (
            None if not marrow_values
            else any(v >= Decimal('60') for v in marrow_values)
        ),
        'light': None if flc_pair is None else _meets_flc_criterion(*flc_pair),
        'pair': flc_pair,
        'newest': newest,
    }
    snapshot.slim_components_cache['components'] = components
    return components


def slim_components_for_edit(person: Person, *, trigger_fields) -> dict | None:
    """The scan's SLiM evidence for a direct save, or None when it needs none.

    A direct save still writes PatientRecord first and does not run the full
    derivation. The one exception is a save that names a SLiM input: without
    the scan's per-criterion evidence it would state a verdict the next refresh
    corrects (#2885). The read is the refresh's own snapshot and scan, so it
    cannot drift, and it is skipped entirely -- no OMOP query -- when the save
    touches no SLiM input.

    Call it under the caller's PatientRecord lock and after projection, so a
    successfully written fact is part of the evidence and a failed one remains
    the record's pending answer.
    """
    if not MEETS_SLIM_INPUT_FIELDS.intersection(trigger_fields):
        return None
    return _slim_components_from_snapshot(_build_snapshot(person))


def imwg_flc_component_for_edit(person: Person, *, trigger_fields):
    """Same-event IMWG FLC component for a direct save naming an IMWG input.

    Like `slim_components_for_edit`, this is the narrow history read allowed
    for a computed verdict when the save names one of its inputs; an unrelated
    save or an empty edit reads nothing. The scan returns the explicit
    component (True/False/None); callers pass it to recompute so the direct
    save cannot rebuild a pair from display columns of different draws.
    """
    if not IMWG_INPUT_FIELDS.intersection(trigger_fields):
        return _FLC_COMPONENT_UNSET
    snapshot = _build_snapshot(person)
    return _select_flc_component(snapshot.measurements, _lab_routing(snapshot))


#: Standard OMOP comparison-operator concepts (CDM `operator_concept_id`).
_OPERATOR_SYMBOLS = {
    '4172703': '=', '4172704': '>', '4171755': '>=',
    '4171754': '<', '4171756': '<=',
}
_OPERATOR_NAMES = {
    'equal to': '=', 'equals': '=', 'exact': '=',
    'greater than': '>', 'greater than or equal to': '>=',
    'less than': '<', 'less than or equal to': '<=',
}
#: An operator concept that is not one of the supported comparisons. It is
#: *not* the same as no operator: without an operator a number is the exact
#: count, while `!= 2` (for example) admits zero as well and states nothing.
UNKNOWN_OPERATOR = '?'


def _measurement_operator(row) -> str | None:
    """The comparison symbol of a fact's operator concept, or None.

    OMOP stores the operator as a standard concept (4172703 ``=``, 4172704
    ``>``, 4171755 ``>=``, 4171754 ``<``, 4171756 ``<=``) whose code may be
    the id, a symbol or a SNOMED code; fixtures use the symbol itself. One
    normalisation feeds both the bucket reader and the presence reader, so an
    imported standard operator cannot mean one thing to one and nothing to the
    other. An operator concept that matches none of these returns
    :data:`UNKNOWN_OPERATOR`, which both readers treat as "states nothing" --
    never as an exact count.
    """
    operator = getattr(row, 'operator_concept', None)
    if operator is None:
        return None
    for value in (getattr(operator, 'concept_id', None),
                  getattr(operator, 'concept_code', None)):
        symbol = _OPERATOR_SYMBOLS.get(str(value))
        if symbol is not None:
            return symbol
    code = (getattr(operator, 'concept_code', None) or '').strip()
    if code in ('=', '==', '>', '>=', '<', '<='):
        return '=' if code == '==' else code
    name = (getattr(operator, 'concept_name', '') or '').strip().casefold()
    return _OPERATOR_NAMES.get(name, UNKNOWN_OPERATOR)

def _get_mm_specific_data(
        person: Person, snapshot: OmopSnapshot = None, *,
        ignore_count_presence: bool = False) -> dict:
    """Derive MM-specific boolean and coded fields from OMOP Observation table.

    Covers fields the lab routing cannot derive (boolean / string-valued
    observations): bone_lesions, an explicit meets_crab fact, and meets_slim.
    `plasma_cell_leukemia` is a diagnosis and is read in `_get_disease_data`
    (#2739); LOINC 47082-2 is a marrow plasma-cell count and never set it.
    Without an explicit fact, meets_crab comes from
    :func:`derive_meets_crab` at the end of :func:`refresh_patient_record`.
    Uses measurement_source_value as the code lookup since Concept rows may not
    be loaded in all environments.
    """
    snapshot = snapshot or _build_snapshot(person)
    data = {}

    # FHIR Observations with a recognisable LOINC code arrive as Measurement
    # rows, but some environments keep them in Observation, so both tables are
    # read below.
    # The generator's old codes (47082-2, 24646-7 — not LOINC codes — and
    # 89599-5, a Toxoplasma culture) were recoded by migration 0385.
    MM_LOINC_CODES = {
        'hko:meets-crab-criteria': 'meets_crab',       # CRAB criteria met (boolean)
    }

    # `bone_lesions` is a count bucket, not presence (#3076). Only the local
    # count concept populates it: a presence fact leaves the
    # count unknown, and a count for another site is a different concept. The
    # presence fact is not discarded: it answers `bone_lesion_presence`, which
    # CRAB's bone arm reads when the bucket is empty.

    BONE_LESION_COUNT_CODE = 'hko:number-of-bone-lesions'
    # Migration 0385 recoded the invented 24646-7 to the local concept; a row an
    # import still writes under the old spelling is read too (#3101, #3121).
    BONE_LESION_PRESENCE_CODES = ['hko:bone-lesions', '24646-7']

    def _coerce_mm_boolean(number_value, string_value):
        if number_value is not None:
            return bool(number_value)
        if string_value:
            normalized = string_value.strip().lower()
            if normalized in ('true', '1', 'yes', 'present', 'positive'):
                return True
            if normalized in ('false', '0', 'no', 'absent', 'none', 'negative'):
                return False
        return None

    def _presence_answer(row):
        """Yes/No for a presence row, from its number, string or coded answer.

        A presence question takes the numeric boolean encodings 0 and 1 only;
        any other quantity (a count entered under the wrong concept, a -1
        placeholder) states no yes/no answer.
        """
        number = getattr(row, 'value_as_number', None)
        if number is not None:
            if number == int(number) and int(number) in (0, 1):
                return bool(int(number))
            return None
        value = _coerce_mm_boolean(
            None, getattr(row, 'value_as_string', None))
        if value is not None:
            return value
        # The bulk ingest can carry the answer as a coded value with neither a
        # number nor a string; an unrecognised concept stays undecided.
        return _coerce_mm_boolean(
            None, _usable_concept_name(getattr(row, 'value_as_concept', None)),
        )

    def _row_number(row):
        """A fact's number and operator, from its value or a numeric string."""
        number = getattr(row, 'value_as_number', None)
        if number is None:
            text = (getattr(row, 'value_as_string', None) or '').strip()
            try:
                number = Decimal(text)
            except (InvalidOperation, TypeError, ValueError):
                return None, None
            if not number.is_finite():
                return None, None
        else:
            number = Decimal(str(number))
            if not number.is_finite():
                return None, None
        return number, _measurement_operator(row)

    def _count_presence(row):
        """Presence established by a count row that may not fill a bucket.

        An exact 0 is "none seen"; a ``>``/``>=`` that admits a positive count
        is "at least one"; a ``<``/``<=`` whose only admissible count is zero is
        "none". A bound that admits both zero and a lesion, or admits no
        non-negative count at all, states nothing. A string count is read with
        its operator, exactly as a numeric one is.
        """
        number, operator = _row_number(row)
        if number is None or number != number.to_integral_value():
            return None
        number = int(number)
        if operator == UNKNOWN_OPERATOR:
            return None
        if operator == '>':
            return True if number >= 0 else None
        if operator == '>=':
            return True if number >= 1 else None
        if operator == '<':
            return False if number == 1 else None
        if operator == '<=':
            return False if number == 0 else None
        if operator == '=' or not operator:
            if number < 0:
                return None
            return number >= 1
        return None

    def _set_mm_field(field, bool_val, row):
        if bool_val is None or field in data:
            return
        _trace(snapshot, field, row)
        if field == 'bone_lesions':
            data[field] = 'Present' if bool_val else 'Absent'
        else:
            data[field] = bool_val

    def _bone_lesion_count(row):
        """The stored bucket for a count fact, or None when it carries no count.

        A numeric 3 or more is the ``more than 2`` bucket, never the exact
        number. A presence-only fact (``value_as_concept_id`` and no value)
        deliberately returns None: it does not say how many lesions there are.
        A numeric string carries the same operator as a number.
        """
        number, operator = _row_number(row)
        if number is not None:
            if operator == '>':
                # "> 2" is the bucket. "> 1" is at least two, which the buckets
                # cannot tell from "> 2"; leave the ambiguous ones empty.
                return 'more than 2' if number >= 2 else None
            if operator == '>=':
                return 'more than 2' if number >= 3 else None
            if operator == '=':
                # An explicit exact count, e.g. an imported "exactly 2".
                if number != number.to_integral_value():
                    return None
                value = int(number)
                if value == 1:
                    return '1'
                if value == 2:
                    return '2'
                return 'more than 2' if value > 2 else None
            if operator:
                # "<" / "<=" describe a ceiling, not a count.
                return None
            if number != number.to_integral_value():
                return None
            value = int(number)
            if value == 1:
                return '1'
            if value == 2:
                return '2'
            if value > 2:
                return 'more than 2'
            return None
        text = (getattr(row, 'value_as_string', None) or '').strip().casefold()
        return {
            'more than 2': 'more than 2',
            'more than two': 'more than 2',
            '>2': 'more than 2',
        }.get(text)

    # Some environments split MM facts across Measurement and Observation, so
    # merge both and let the newest usable row per field win regardless of
    # table. The sort is stable, so a Measurement still wins an exact
    # (date, id) tie, matching _latest_assertion_rows.
    mm_rows = list(_rows_by_sources(snapshot, MM_LOINC_CODES.keys()))
    mm_rows += _rows_by_sources(snapshot, MM_LOINC_CODES.keys(), table='observation')
    mm_rows.sort(key=_fact_recency_key, reverse=True)
    for row in mm_rows:
        source_value = (
            row.measurement_source_value
            if isinstance(row, Measurement)
            else row.observation_source_value
        )
        _set_mm_field(
            MM_LOINC_CODES.get(source_value),
            _coerce_mm_boolean(row.value_as_number, row.value_as_string),
            row,
        )

    # Newest usable count wins across both tables; a newer presence-only row
    # does not erase an older count, it simply carries no count of its own.
    # Match the resolved concept code as well as the source text: the bulk
    # ingest preserves a hospital's source code on a row whose concept is the
    # local count (#3076).
    count_rows = list(_union_by_code_and_source(
        snapshot, [BONE_LESION_COUNT_CODE], table='measurement'))
    count_rows += _union_by_code_and_source(
        snapshot, [BONE_LESION_COUNT_CODE], table='observation')
    count_rows.sort(key=_fact_recency_key, reverse=True)
    count_presence = None
    for row in count_rows:
        count = _bone_lesion_count(row)
        if count is not None:
            data['bone_lesions'] = count
            if not ignore_count_presence:
                count_presence = True
            break
        if ignore_count_presence:
            continue
        # A newer row that states an answer without a bucket (an exact 0, or a
        # ">0") is still the newest answer: an older count must not override it.
        row_presence = _count_presence(row)
        if row_presence is not None:
            count_presence = row_presence
            break

    # The presence fact is evidence on its own: "no lesions seen" is what lets
    # a fully negative CRAB work-up answer "not met" instead of "unknown". A
    # count fact is the more specific answer, so its presence (or an exact 0)
    # wins; otherwise the newest presence fact that states an answer decides.
    presence = count_presence
    if presence is None:
        presence_rows = list(_union_by_code_and_source(
            snapshot, BONE_LESION_PRESENCE_CODES, table='measurement'))
        presence_rows += _union_by_code_and_source(
            snapshot, BONE_LESION_PRESENCE_CODES, table='observation')
        presence_rows.sort(key=_fact_recency_key, reverse=True)
        for row in presence_rows:
            value = _presence_answer(row)
            if value is not None:
                presence = value
                break
    if presence is not None:
        data['bone_lesion_presence'] = presence

    # ── meets_slim: derived from plasma cells and FLC ratio in OMOP ─────────
    slim_components = _slim_components_from_snapshot(snapshot)
    data['meets_slim'] = _combine_slim(
        slim_components['sixty'], slim_components['light'])

    # meets_crab is not computed here. A stated fact (hko:meets-crab-criteria;
    # 89599-5 was a mis-identified culture) is read above; without one,
    # `derive_meets_crab` applies IMWG 2014 to the record's final inputs (#3101).
    return data


def _get_sct_cytogenetic_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    """Derive cytogenetic markers and SCT fields from OMOP Observation rows.

    These values are written as Observation rows by the bulk FHIR import
    (and eventually the upload handler) with custom observation_source_value
    keys: mm-cytogenetic-markers, mm-sct-date, mm-sct-history, mm-sct-eligibility.
    """
    snapshot = snapshot or _build_snapshot(person)
    data = {}
    from omop_core.services.clinical_input_contract import native_sct_source
    sct = native_sct_source(snapshot)
    if sct.has_value:
        data['sct_date'] = sct.value
        data['sct_date_precision'] = 'day'
    _SOURCE_KEYS = ('mm-cytogenetic-markers',
        'mm-sct-history', 'mm-sct-eligibility')
    # Use index lookups instead of scanning all observations
    obs_qs = _rows_by_sources(snapshot, _SOURCE_KEYS, table='observation')
    seen = set()
    for obs in obs_qs:
        src = obs.observation_source_value
        if src in seen:
            continue  # take most recent only
        seen.add(src)
        val = obs.value_as_string
        if not val:
            continue

        if src == 'mm-cytogenetic-markers':
            from omop_core.services.cytogenetics import (
                normalise_cytogenetic_markers, read_cytogenetic_summary,
            )
            data['cytogenetic_markers'] = normalise_cytogenetic_markers(read_cytogenetic_summary(obs))
            _trace(snapshot, 'cytogenetic_markers', obs)
        elif src == 'mm-sct-history':
            data['stem_cell_transplant_history'] = [
                t.strip() for t in val.split(',') if t.strip()
            ]
            _trace(snapshot, 'stem_cell_transplant_history', obs)
        elif src == 'mm-sct-eligibility':
            data['sct_eligibility'] = [
                t.strip() for t in val.split(',') if t.strip()
            ]
            _trace(snapshot, 'sct_eligibility', obs)

    from omop_core.services.cytogenetics import values_from_rows
    if any((o.observation_source_value or '').startswith('cytogenetic:')
           or (o.observation_concept.vocabulary_id == 'SNOMED'
               and o.observation_concept.concept_code == '107675007')
           for o in snapshot.cytogenetic_observations):
        data['cytogenetic_markers'] = ', '.join(values_from_rows(snapshot.cytogenetic_observations))
        # A summary of many assertions: no single row is "the" source.
        _trace(snapshot, 'cytogenetic_markers')
    return data


def _get_assessment_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)

    # O(1) index lookups instead of O(N) linear scans
    tumor_stage_obs = _first_by_code(snapshot, '21905-5', table='observation')
    metastasis_obs = _first_by_code(snapshot, '21901-4', table='observation')

    t_stage_val = tumor_stage_obs.value_as_string if tumor_stage_obs else None
    m_stage_val = metastasis_obs.value_as_string if metastasis_obs else None

    if t_stage_val or m_stage_val:
        if (m_stage_val and 'M1' in m_stage_val) or (
            t_stage_val and any(t_stage_val.startswith(t) for t in ['T3', 'T4'])
        ):
            data['measurable_disease_by_recist_status'] = True
        elif m_stage_val and 'Unknown' not in m_stage_val:
            data['measurable_disease_by_recist_status'] = False

    return data


def _latest_blood_count_measurements(
    snapshot, code_fields: Mapping[str, tuple[str, Callable]] | None = None,
) -> dict:
    # Select ANC/ALC/AMC/platelets once across coded, source-only and
    # legacy-name facts (#640, #2282). The latest result owns the projection
    # even if its value/unit is unknown. ``code_fields`` is the refresh's
    # resolved code -> (field, cast) map (approved FieldConceptMapping
    # destinations and SCCM aliases; see resolve_lab_code_fields), so a
    # LOINC a curator routed to a count field joins this selection instead
    # of falling through to the unconverted cast in the generic lab loop.
    if code_fields is None:
        code_fields = _lab_routing(snapshot)
    count_codes = {code: field for code, (field, _) in code_fields.items()
                   if field in BLOOD_COUNT_FIELDS}
    selected_counts = {}
    for measurement in snapshot.measurements:
        code = _measurement_code(measurement)
        field = count_codes.get(code)
        if field is None:
            field = _SOURCE_VALUE_LAB_FIELDS.get(measurement.measurement_source_value)
        if field not in BLOOD_COUNT_FIELDS:
            name = (getattr(measurement.measurement_concept, 'concept_name', '') or '').casefold().strip()
            field = BLOOD_COUNT_CONCEPT_NAMES.get(name)
        if field is None or field in selected_counts:
            continue
        selected_counts[field] = measurement
    return selected_counts


def _get_laboratory_data(person: Person, snapshot: OmopSnapshot = None,
                         dates_out: dict = None, ranges_out: dict = None,
                         unusable_out: set = None) -> dict:
    """Derive lab values; optionally record the winning fact's date and range.

    ``dates_out`` lets the editor name the day the value it shows was measured
    without re-implementing every selection rule here (legacy names, source
    codes, FLC pairing, ANC/platelet selection).

    ``ranges_out`` carries the reference bounds of the result that decided
    hemoglobin and calcium, in their canonical units, as
    ``{field: (value, low, high)}``. CRAB's IMWG relative arms read them
    (#3101); the bounds travel with the value they describe so a later curated
    mapping cannot pair a bound with a number from another fact.
    """
    data = {}
    snapshot = snapshot or _build_snapshot(person)
    measurements = snapshot.measurements
    selected_dates = {}
    selected_fact_keys = {}

    def select_lab_value(field, value, measurement):
        """Choose the newest usable fact across supported lab representations.

        Coded LOINC, historical concept-name and source-value rows are all
        read paths for the same PatientRecord field. They compete by clinical
        date, then measurement ID for same-day corrections, rather than by
        which extractor runs first.
        """
        fact_key = (
            measurement.measurement_date or date.min,
            measurement.measurement_id,
        )
        current_key = selected_fact_keys.get(field)
        if current_key is not None and fact_key <= current_key:
            return False
        data[field] = value
        selected_fact_keys[field] = fact_key
        selected_dates[field] = measurement.measurement_date
        if dates_out is not None:
            dates_out[field] = measurement.measurement_date
        return True
    code_fields = _lab_routing(snapshot)
    selected_blood_counts = _latest_blood_count_measurements(snapshot, code_fields)
    blood_count_fields = set(selected_blood_counts)
    for field, measurement in selected_blood_counts.items():
        projected_count = blood_count_projection(field, measurement)
        data.update(projected_count)
        blood_count_fields.update(projected_count)
        selected_dates[field] = measurement.measurement_date
        if dates_out is not None:
            dates_out[field] = measurement.measurement_date
        for name in projected_count:
            _trace(snapshot, name, measurement)

    # --- Legacy fields via exact historic concept-name matching ---
    for measurement in measurements:
        if not measurement.measurement_concept or measurement.value_as_number is None:
            continue
        concept_name = measurement.measurement_concept.concept_name.casefold().strip()
        field_name = _LEGACY_LAB_CONCEPT_FIELDS.get(concept_name)
        if not field_name or field_name in blood_count_fields:
            continue
        if (field_name in _CHEMISTRY_PAIR_CANONICAL or field_name == HEMOGLOBIN_CANONICAL
                or field_name == CREATININE_PAIR):
            # Selected with its canonical in one chronological pass below: a
            # pair and its read-model must come from the same newest fact.
            continue
        selected = select_lab_value(field_name, measurement.value_as_number, measurement)
        if selected:
            _trace(snapshot, field_name, measurement)
            if measurement.unit_source_value:
                data[f'{field_name}_units'] = measurement.unit_source_value

    # --- FLC values: one chronological pass across both representations ---
    # Measurements are newest-first. The first kappa/lambda row decides: if its
    # unit cannot be converted, an older row must not resurrect a stale value
    # that could satisfy the IMWG absolute threshold.
    flc_blocked = set()
    for m in measurements:
        if m.value_as_number is None:
            continue
        code = _measurement_code(m)
        field = code_fields.get(code, (None, None))[0]
        if field not in _FLC_FIELDS:
            field = _SOURCE_VALUE_LAB_FIELDS.get(m.measurement_source_value)
        if field not in _FLC_FIELDS or field in data or field in flc_blocked:
            continue
        canonical_flc = flc_to_canonical(m.value_as_number, m.unit_source_value)
        if canonical_flc is None:
            # The latest row still owns the display field, as the lab reported
            # it: blanking thousands of patients is worse than the lab's own
            # unit (#640). It can never satisfy a threshold, though: IMWG and
            # SLiM read only the converted same-event pair, which refuses it.
            flc_blocked.add(field)
            logger.warning(
                'FLC projected without unit conversion for person_id=%s: '
                'unit_source_value (%s) is not convertible to mg/L',
                person.person_id, unit_presence(m.unit_source_value),
            )
            data[field] = Decimal(str(m.value_as_number))
            if dates_out is not None:
                dates_out[field] = m.measurement_date
            _trace(snapshot, field, m)
            continue
        data[field] = canonical_flc
        if dates_out is not None:
            dates_out[field] = m.measurement_date
        _trace(snapshot, field, m)

    # The ratio-bearing values must come from one lab event, not the newest
    # kappa and the newest lambda independently. The individual fields above
    # remain useful for display; this transient pair is what SLiM consumes, and
    # the component carries the same-event IMWG evaluation (including partial
    # same-report confirmation) for the derived verdict.
    data['_flc_pair'] = _select_flc_pair(measurements, code_fields)
    data['_flc_component'] = _select_flc_component(measurements, code_fields)

    # --- Filtration rates: one chronological pass across both representations ---
    # The newest row decides even when it cannot state a number: an older one
    # must not stand in for a row whose unit is unreadable or whose value is
    # only a bound, and the explicit None stops the curated fallback restoring
    # it. Deciding per representation let an old unreadable coded row block a
    # newer readable display-name one (#3423 review).
    ordered_measurements = _uninformative_last_in_day(measurements, code_fields)
    unreadable_clearance_date = None
    for m in ordered_measurements:
        field = _filtration_field(m, code_fields)
        if field is None or field in data or (
                m.value_as_number is None and not _states_unreadable_result(m)):
            continue
        canonical_value = (None if m.value_as_number is None
                           else _FILTRATION_READERS[field](m))
        if canonical_value is None:
            data[field] = None
            if field == _CLEARANCE_FIELD and not _excludes_low_clearance(m):
                unreadable_clearance_date = m.measurement_date
            logger.warning(
                '%s projection skipped for person_id=%s: unusable unit '
                'or a stated comparison (unit %s)',
                field, person.person_id, unit_presence(m.unit_source_value),
            )
        elif select_lab_value(field, float(canonical_value), m):
            _trace(snapshot, field, m)
    if (ranges_out is not None and unreadable_clearance_date is not None
            and unreadable_clearance_date >= selected_dates.get(
                _EGFR_FIELD, unreadable_clearance_date)):
        ranges_out[_CLEARANCE_FIELD] = _UNREADABLE_RESULT

    # --- New UI fields via LOINC concept code (primary path) ---
    # Lazy unit_system: queried at most once, outside the per-measurement loop.
    _unit_system_cache = []  # sentinel: empty = not yet fetched

    def _get_unit_system():
        if not _unit_system_cache:
            _unit_system_cache.append(
                PatientRecord.objects.filter(person=person)
                .values_list('organization__clinical_unit_system', flat=True)
                .first()
            )
        return _unit_system_cache[0]

    loinc_ms = [m for m in measurements if m.value_as_number is not None]
    wbc_projection_blocked = False
    wbc_blocked_date = None
    for m in loinc_ms:
        code = _measurement_code(m)
        if code not in code_fields:
            continue
        field, cast = code_fields[code]
        if field in _FLC_FIELDS or field in blood_count_fields:
            continue
        if field in _UNIT_PAIR_SELECTED_FIELDS:
            continue
        if field in BLOOD_COUNT_FIELDS:
            # Owned by the blood count projection above, which reads the
            # unit; the raw cast here would land the lab's own scale.
            continue
        if field in _FILTRATION_READERS:
            continue
        canonical_value = None
        if code == '6690-2':
            if wbc_projection_blocked:
                continue
            unit = measurement_count_unit(m)
            canonical_value = wbc_to_canonical(m.value_as_number, unit)
            if canonical_value is None:
                # This is the latest WBC row due to the query ordering. Do not
                # silently substitute an older result with a known unit.
                wbc_projection_blocked = True
                wbc_blocked_date = m.measurement_date
                logger.warning(
                    'WBC projections skipped for person_id=%s: unsupported or absent '
                    'unit (%s)', person.person_id, unit_presence(unit),
                )
                continue
        if code != '6690-2' or canonical_value is not None:
            selected = select_lab_value(
                field, cast(canonical_value if code == '6690-2' else m.value_as_number), m)
            if selected:
                _trace(snapshot, field, m)
        if code == '6690-2' and canonical_value is not None and 'white_blood_cell_count' not in data:
            data['white_blood_cell_count'] = canonical_value
            _trace(snapshot, 'white_blood_cell_count', m)
            data['white_blood_cell_count_units'] = canonical_wbc_unit(_get_unit_system())
            selected_dates['white_blood_cell_count'] = m.measurement_date
            if dates_out is not None:
                dates_out['white_blood_cell_count'] = m.measurement_date

    # --- New UI fields via display-name source_value (legacy/generator path) ---
    for source_value, field in _SOURCE_VALUE_LAB_FIELDS.items():
        if field in blood_count_fields:
            continue
        if (field in _FLC_FIELDS or field in _UNIT_PAIR_SELECTED_FIELDS
                or field in _FILTRATION_READERS):
            continue
        for m in snapshot.meas_by_source.get(source_value, ()):
            if m.value_as_number is not None:
                if field == 'wbc_count_thousand_per_ul':
                    if wbc_blocked_date is not None and m.measurement_date <= wbc_blocked_date:
                        break
                    # Keep the established source-display contract for unitless
                    # imports (their numeric value is already stored in the
                    # PatientRecord display scale); explicit units must be
                    # convertible before competing with another representation.
                    canonical_value = (
                        float(m.value_as_number) if not (m.unit_source_value or '').strip()
                        else wbc_to_canonical(m.value_as_number, m.unit_source_value)
                    )
                    if canonical_value is None:
                        current_date = selected_dates.get(field)
                        if current_date is None or m.measurement_date > current_date:
                            data.pop(field, None)
                            selected_dates.pop(field, None)
                            data.pop('white_blood_cell_count', None)
                            selected_dates.pop('white_blood_cell_count', None)
                            wbc_blocked_date = m.measurement_date
                            if dates_out is not None:
                                dates_out.pop(field, None)
                                dates_out.pop('white_blood_cell_count', None)
                        break
                    selected = select_lab_value(field, canonical_value, m)
                    if selected:
                        data['white_blood_cell_count'] = canonical_value
                        data['white_blood_cell_count_units'] = canonical_wbc_unit(_get_unit_system())
                        selected_dates['white_blood_cell_count'] = m.measurement_date
                        if dates_out is not None:
                            dates_out['white_blood_cell_count'] = m.measurement_date
                        _trace(snapshot, field, m)
                        _trace(snapshot, 'white_blood_cell_count', m)
                else:
                    selected = select_lab_value(field, float(m.value_as_number), m)
                    if selected:
                        _trace(snapshot, field, m)
                break

    # --- Chemistry canonical columns: one chronological pass (#2318) ---
    # The pair and its canonical read-model must come from the same newest fact
    # across the legacy concept-name, coded and display-name representations.
    # Deciding per representation let a newer unconvertible row be defeated by
    # an older convertible one from another path. Measurements are newest-first.
    chemistry_winners = {}
    chemistry_by_date = defaultdict(dict)
    for measurement in ordered_measurements:
        field, representation = _pair_field(measurement, code_fields)
        if measurement.value_as_number is None and not (
                field in _CRAB_LAB_FIELDS and _states_unreadable_result(measurement)):
            continue
        if field is not None and field not in chemistry_winners:
            chemistry_winners[field] = (measurement, representation)
    for field, (measurement, representation) in chemistry_winners.items():
        # A winner with no number is a CRAB lab whose newest result is unreadable.
        unusable = (measurement.value_as_number is None
                    or _operator_is_bounded(measurement))
        if field == HEMOGLOBIN_CANONICAL and unusable:
            # `Hb > 9` read as 9 is anemia the row does not state; `Hb < 11`
            # read as 11 is not anemia the row may contradict. Unknown
            # (#3101 review).
            data[HEMOGLOBIN_CANONICAL] = None
            data[HEMOGLOBIN_PAIR] = None
            data[HEMOGLOBIN_UNIT] = None
            logger.warning(
                'Hemoglobin projection skipped for person_id=%s: no exact '
                'number (unit %s)',
                person.person_id, unit_presence(measurement.unit_source_value),
            )
            continue
        if field == HEMOGLOBIN_CANONICAL:
            reported_unit, reported_code = _resolve_hemoglobin_unit(measurement)
            pair_value, unit_code = hemoglobin_imported_pair(
                measurement.value_as_number, reported_code)
            recognised, canonical_value = hemoglobin_canonical_from_pair(
                pair_value, unit_code)
            _, exact_value = hemoglobin_converted_from_pair(
                pair_value, unit_code)
            if (unit_code is None or not recognised
                    or not hemoglobin_canonical_in_range(canonical_value)):
                if representation == 'legacy' and reported_unit is not None:
                    # A historic concept-name fact keeps the number and unit
                    # the lab reported, as before (#475): the canonical stays
                    # unknown rather than reinterpreting an unsupported scale.
                    data[HEMOGLOBIN_CANONICAL] = None
                    data[HEMOGLOBIN_PAIR] = Decimal(str(measurement.value_as_number))
                    data[HEMOGLOBIN_UNIT] = reported_unit
                    selected_dates[HEMOGLOBIN_PAIR] = measurement.measurement_date
                    if dates_out is not None:
                        dates_out[HEMOGLOBIN_PAIR] = measurement.measurement_date
                    continue
                # The newest coded/display result owns the pair even with an
                # unreadable unit; explicit Nones stop the curated fallback.
                logger.warning(
                    'Hemoglobin projection skipped for person_id=%s: %s (unit %s)',
                    person.person_id, _unit_skip_reason(unit_code, recognised),
                    unit_presence(reported_unit),
                )
                data[HEMOGLOBIN_CANONICAL] = None
                data[HEMOGLOBIN_PAIR] = None
                data[HEMOGLOBIN_UNIT] = None
                continue
            data[HEMOGLOBIN_CANONICAL] = canonical_value
            _trace(snapshot, HEMOGLOBIN_CANONICAL, measurement)
            _remember_crab_bounds(
                ranges_out, HEMOGLOBIN_CANONICAL, measurement, canonical_value,
                reported_code, exact_value)
            selected_dates[HEMOGLOBIN_CANONICAL] = measurement.measurement_date
            if dates_out is not None:
                dates_out[HEMOGLOBIN_CANONICAL] = measurement.measurement_date
            # Keep the reported value and unit beside the converted canonical
            # (#2430): a date-only correction then carries 99.99 g/L, not the
            # 10.0 g/dL display rounding, into its projected fact. A mmol/L
            # result is kept converted: the pair cannot store that unit.
            data[HEMOGLOBIN_PAIR] = hemoglobin_stored_pair_value(pair_value)
            data[HEMOGLOBIN_UNIT] = unit_code
            selected_dates[HEMOGLOBIN_PAIR] = measurement.measurement_date
            if dates_out is not None:
                dates_out[HEMOGLOBIN_PAIR] = measurement.measurement_date
            continue
        if field == CREATININE_CANONICAL:
            if unusable:
                # `<3 mg/dL` is an upper bound, not a result: read as 3 it
                # would establish CRAB's renal arm beside a normal clearance,
                # which the row does not prove (#3101 review).
                data[CREATININE_CANONICAL] = None
                data[CREATININE_PAIR] = None
                data[CREATININE_UNIT] = None
                logger.warning(
                    'Serum creatinine projection skipped for person_id=%s: '
                    'no exact number (unit %s)',
                    person.person_id, unit_presence(measurement.unit_source_value),
                )
                continue
            # mg/dL or umol/L (#2438); a unitless row is mg/dL, the unit every
            # canonical value is recorded in. The pair keeps the number and
            # unit the lab reported: eGFR reads the pair, because the
            # canonical's two decimals can move a threshold (creatinine_units).
            reported_unit, unit_code = _resolve_reported_unit(
                measurement, creatinine_normalize_unit, CREATININE_DEFAULT_UNIT)
            recognised, canonical_value = creatinine_canonical_from_pair(
                measurement.value_as_number, unit_code)
            _, creatinine_exact = creatinine_converted_from_pair(
                measurement.value_as_number, unit_code)
            if (unit_code is None or not recognised or canonical_value is None
                    or not creatinine_canonical_in_range(canonical_value)):
                # The newest result owns the field even when it is unusable: an
                # older one must not stand in for it, and the explicit Nones
                # stop the curated mapping from storing the raw number.
                if representation == 'legacy' and reported_unit is not None:
                    # A historic concept-name fact cannot be kept as the pair
                    # either: the pair's choices and the serializer know only
                    # mg/dL and umol/L, so the raw spelling would be rejected
                    # on the next save and reinterpreted on the next edit
                    # (#2519 review). Report no pair rather than an unreadable
                    # one; the number is deliberately not kept.
                    logger.warning(
                        'Serum creatinine legacy pair skipped for person_id=%s: '
                        '%s (unit %s)', person.person_id,
                        _unit_skip_reason(unit_code, recognised),
                        unit_presence(reported_unit),
                    )
                else:
                    logger.warning(
                        'Serum creatinine projection skipped for person_id=%s: '
                        '%s (unit %s)', person.person_id,
                        _unit_skip_reason(unit_code, recognised),
                        unit_presence(reported_unit),
                    )
                data[CREATININE_CANONICAL] = None
                data[CREATININE_PAIR] = None
                data[CREATININE_UNIT] = None
                continue
            data[CREATININE_CANONICAL] = canonical_value
            _trace(snapshot, CREATININE_CANONICAL, measurement)
            data[CREATININE_PAIR] = Decimal(str(measurement.value_as_number))
            data[CREATININE_UNIT] = unit_code
            _trace(snapshot, CREATININE_PAIR, measurement)
            _remember_crab_bounds(
                ranges_out, CREATININE_CANONICAL, measurement, canonical_value,
                unit_code, creatinine_exact)
            for dated in (CREATININE_CANONICAL, CREATININE_PAIR):
                selected_dates[dated] = measurement.measurement_date
                if dates_out is not None:
                    dates_out[dated] = measurement.measurement_date
            continue
        if field == _DIRECT_PAIR_FIELD:
            reported_unit, unit_code = _resolve_reported_unit(
                measurement, direct_bilirubin_units.normalize_unit,
                direct_bilirubin_units.DEFAULT_UNIT)
            recognised, pair_value = direct_bilirubin_units.pair_value(
                measurement.value_as_number)
            alias_recognised, alias_value = direct_bilirubin_units.alias_from_pair(
                measurement.value_as_number, unit_code)
            if (unit_code is None or not recognised or not alias_recognised):
                # The newest result owns the pair even when its unit is not one
                # this slice can read. Explicit Nones also stop the curated
                # mapping fallback from restoring the raw number.
                logger.warning(
                    'Direct bilirubin projection skipped for person_id=%s: '
                    '%s (unit %s)', person.person_id,
                    _unit_skip_reason(unit_code, recognised and alias_recognised),
                    unit_presence(reported_unit),
                )
                data[_DIRECT_PAIR_FIELD] = None
                data[_DIRECT_UNIT_FIELD] = None
                data[_DIRECT_ALIAS_FIELD] = None
                continue
            data[_DIRECT_PAIR_FIELD] = pair_value
            data[_DIRECT_UNIT_FIELD] = unit_code
            data[_DIRECT_ALIAS_FIELD] = alias_value
            selected_dates[_DIRECT_PAIR_FIELD] = measurement.measurement_date
            selected_dates[_DIRECT_ALIAS_FIELD] = measurement.measurement_date
            if dates_out is not None:
                dates_out[_DIRECT_PAIR_FIELD] = measurement.measurement_date
                dates_out[_DIRECT_ALIAS_FIELD] = measurement.measurement_date
            continue
        if field in (_SERUM_CALCIUM_FIELD, _IONIZED_CALCIUM_FIELD,
                     _CORRECTED_CALCIUM_FIELD, _ALBUMIN_FIELD) and unusable:
            # `>11 mg/dL` read as 11 is not hypercalcaemia by the fixed
            # threshold, and the relative arm has no exact value to compare
            # (#3101 review). A bounded albumin (`<2 g/dL`) is likewise not
            # an exact correction input. Unknown, like creatinine.
            data[field] = None
            data[_CHEMISTRY_PAIRS[field]['value']] = None
            data[_CHEMISTRY_PAIRS[field]['unit']] = None
            if unusable_out is not None:
                unusable_out.add(field)
            logger.warning(
                'Calcium/albumin projection skipped for person_id=%s field=%s: '
                'no exact number (unit %s)',
                person.person_id, field,
                unit_presence(measurement.unit_source_value),
            )
            continue
        spec = _CHEMISTRY_PAIRS[field]
        default_unit = spec['canonical_unit']
        codes = {
            _measurement_code(measurement),
            measurement.measurement_source_value,
            getattr(measurement.measurement_concept, 'concept_code', None),
        }
        molar_for_field = any(
            code in _MOLAR_CALCIUM_LOINC_CODES
            and code_fields.get(code, (None,))[0] == field
            for code in codes
        )
        if (field in (_IONIZED_CALCIUM_FIELD, _CORRECTED_CALCIUM_FIELD)
                and molar_for_field):
            # A molar LOINC property defines moles/volume even when the row
            # carries no unit text or unit concept. Only the alias that routes
            # to this field may set its scale.
            default_unit = 'MMOL/L'
        reported_unit, unit_code = _resolve_reported_unit(
            measurement, lambda unit, field=field: normalize_chemistry_unit(field, unit),
            default_unit)
        recognised, canonical_value = chemistry_canonical_from_pair(
            field, measurement.value_as_number, unit_code)
        _, exact_value = chemistry_converted_from_pair(
            field, measurement.value_as_number, unit_code)
        if (unit_code is None or not recognised
                or not chemistry_canonical_in_range(field, canonical_value)):
            # The newest result owns the field even when it is unusable: an
            # older fact from another representation must not resurrect it.
            # The explicit Nones also mark all three columns as handled, so
            # the generic curated-mapping fallback cannot fill the canonical
            # with the same unconverted number.
            logger.warning(
                'Chemistry projection skipped for person_id=%s field=%s: '
                '%s (unit %s)', person.person_id, field,
                _unit_skip_reason(unit_code, recognised),
                unit_presence(reported_unit),
            )
            data[field] = None
            data[spec['value']] = None
            data[spec['unit']] = None
            if unusable_out is not None:
                unusable_out.add(field)
            continue
        data[field] = canonical_value
        if (field in (_SERUM_CALCIUM_FIELD, _ALBUMIN_FIELD,
                      _CORRECTED_CALCIUM_FIELD)
                and measurement.measurement_date is not None):
            chemistry_by_date[field].setdefault(
                measurement.measurement_date, canonical_value)
        _remember_crab_bounds(
            ranges_out, field, measurement, canonical_value, unit_code,
            exact_value)
        selected_dates[field] = measurement.measurement_date
        if dates_out is not None:
            dates_out[field] = measurement.measurement_date
        # Keep what the lab reported and its unit beside the converted
        # canonical: the pair is the source for unrounded threshold checks,
        # while the canonical remains the one-decimal display/projection.
        data[spec['value']] = Decimal(str(measurement.value_as_number))
        data[spec['unit']] = unit_code
        selected_dates[spec['value']] = measurement.measurement_date
        if dates_out is not None:
            dates_out[spec['value']] = measurement.measurement_date

    # Corrected calcium: a reported corrected result wins; otherwise calculate
    # it from total calcium and albumin drawn on the SAME collection day.
    # Never fall back to uncorrected total calcium when albumin is missing.
    if _CORRECTED_CALCIUM_FIELD not in chemistry_winners:
        shared_days = (
            set(chemistry_by_date[_SERUM_CALCIUM_FIELD])
            & set(chemistry_by_date[_ALBUMIN_FIELD])
        )
        if shared_days:
            day = max(shared_days)
            calculated = corrected_calcium_from_pair(
                chemistry_by_date[_SERUM_CALCIUM_FIELD][day],
                chemistry_by_date[_ALBUMIN_FIELD][day],
            )
            if calculated is not None:
                data[_CORRECTED_CALCIUM_FIELD] = calculated
                selected_dates[_CORRECTED_CALCIUM_FIELD] = day
                if dates_out is not None:
                    dates_out[_CORRECTED_CALCIUM_FIELD] = day

    # --- Copy canonical values to legacy aliases (issue #471) ---
    for canonical, aliases in _LAB_FIELD_ALIASES.items():
        if canonical == _DIRECT_PAIR_FIELD:
            # The chronological pass above writes the pair, its unit and the
            # normalised alias together; copying the raw value back would make
            # the unitless mirror ambiguous.
            continue
        if canonical == HEMOGLOBIN_CANONICAL:
            # The pass writes the pair and its unit from the same newest fact;
            # copying the canonical back would replace a reported g/L pair
            # with the g/dL read-model.
            continue
        if canonical == CREATININE_CANONICAL:
            # Same for creatinine: the pair keeps the reported umol/L; only the
            # ordinary alias follows the mg/dL value.
            aliases = [alias for alias in aliases if alias != CREATININE_PAIR]
        chemistry = _CHEMISTRY_PAIRS.get(canonical)
        if chemistry is not None:
            # The pair and canonical were selected together above; copying the
            # canonical back would replace the unit the lab reported. The
            # ordinary legacy alias still follows the value.
            aliases = [alias for alias in aliases
                       if alias != chemistry['value']]
        value = data.get(canonical)
        if value is not None:
            for alias in aliases:
                data[alias] = _lab_alias_value(canonical, value)
                if dates_out is not None and canonical in dates_out:
                    dates_out[alias] = dates_out[canonical]
                if getattr(snapshot, 'trace', None) is not None:
                    _trace(snapshot, alias, *snapshot.trace.get(canonical, ()))
            unit_updates = _lab_alias_units(canonical, value)
            if chemistry is not None:
                unit_updates.pop(chemistry['unit'], None)
            if canonical == CREATININE_CANONICAL:
                unit_updates.pop(CREATININE_UNIT, None)
            data.update(unit_updates)

    return data


# Performance status lands in either OMOP table depending on how it arrived:
# the FHIR upload can route these LOINCs to `observation`, while other OMOP
# imports may use `measurement`. Reading only one table loses valid OMOP facts.
_ECOG_LOINC = '89247-1'
_KARNOFSKY_LOINC = '89243-0'


def _performance_rows(snapshot: OmopSnapshot, name_fragment: str, loinc_code: str) -> list:
    """Latest-first performance scores from both `observation` and `measurement`.

    Matches on concept name or LOINC code so a row still resolves when the
    vocabulary is not loaded and the code survives only in the source value.
    """
    name_lower = name_fragment.lower()
    # Use index lookups for code/source, then add name-based matches
    _seen_obs = set()
    obs = []
    for o in snapshot.obs_by_code.get(loinc_code, ()):
        if o.value_as_number is not None:
            obs.append((o.observation_date, o.value_as_number, o))
            _seen_obs.add(o.observation_id)
    for o in snapshot.obs_by_source.get(loinc_code, ()):
        if o.value_as_number is not None and o.observation_id not in _seen_obs:
            obs.append((o.observation_date, o.value_as_number, o))
            _seen_obs.add(o.observation_id)
    # Name-based matches: always include, deduplicating against index matches
    for o in snapshot.observations:
        if (o.value_as_number is not None
                and o.observation_id not in _seen_obs
                and o.observation_concept and o.observation_concept.concept_name
                and name_lower in o.observation_concept.concept_name.lower()):
            obs.append((o.observation_date, o.value_as_number, o))
            _seen_obs.add(o.observation_id)

    _seen_meas = set()
    meas = []
    for m in snapshot.meas_by_code.get(loinc_code, ()):
        if m.value_as_number is not None:
            meas.append((m.measurement_date, m.value_as_number, m))
            _seen_meas.add(m.measurement_id)
    for m in snapshot.meas_by_source.get(loinc_code, ()):
        if m.value_as_number is not None and m.measurement_id not in _seen_meas:
            meas.append((m.measurement_date, m.value_as_number, m))
            _seen_meas.add(m.measurement_id)
    # Name-based matches: always include, deduplicating against index matches
    for m in snapshot.measurements:
        if (m.value_as_number is not None
                and m.measurement_id not in _seen_meas
                and m.measurement_concept and m.measurement_concept.concept_name
                and name_lower in m.measurement_concept.concept_name.lower()):
            meas.append((m.measurement_date, m.value_as_number, m))
            _seen_meas.add(m.measurement_id)
    # Measurements first, and the sort below is stable (reverse=True preserves
    # the order of equal keys), so a same-date tie resolves in favour of
    # `measurement`. That is the PATCH write-through's table and
    # _sync_measurement always stamps today, so the tie case is "clinician
    # corrected a score a bundle loaded the same day" — the correction has to
    # win, or the refresh silently reverts it.
    rows = meas + obs
    # date.min for undated rows so a dated score always outranks one with no date.
    rows.sort(key=lambda r: (r[0] or date.min), reverse=True)
    return rows


def _latest_performance_row(snapshot: OmopSnapshot, name_fragment: str, loinc_code: str):
    """The newest performance score row, or None.

    The score and its assessment date are read from this one row: they are one
    fact (#2996), so no reader may pair one row's value with another's date.
    """
    rows = _performance_rows(snapshot, name_fragment, loinc_code)
    return rows[0] if rows else None


def _get_performance_data(person: Person, snapshot: OmopSnapshot = None,
                          facts_out: dict = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)

    ecog = _latest_performance_row(snapshot, 'ecog', _ECOG_LOINC)
    if facts_out is not None:
        # The curated pass pairs its score with this fact's own day (#2996).
        facts_out['ecog'] = ecog
    if ecog:
        ecog_date, ecog_value, ecog_row = ecog
        data['ecog_performance_status'] = int(ecog_value)
        _trace(snapshot, 'ecog_performance_status', ecog_row)
        if ecog_date:
            data['ecog_assessment_date'] = ecog_date
            _trace(snapshot, 'ecog_assessment_date', ecog_row)

    karnofsky = _latest_performance_row(snapshot, 'karnofsky', _KARNOFSKY_LOINC)
    if karnofsky:
        data['karnofsky_performance_score'] = int(karnofsky[1])
        _trace(snapshot, 'karnofsky_performance_score', karnofsky[2])

    return data


def pair_ecog_assessment_date(patient_info: PatientRecord, fact_date) -> bool:
    """Make ECOG Assessment Date the date of the score's projected fact (#2988).

    Derivation reads ``ecog_assessment_date`` from the fact behind the score
    (``_get_performance_data``). A direct save does not derive back, so once the
    score's fact is written its caller sets the date here: ``fact_date`` is the
    day that fact was written with, and a cleared score clears it. The date is
    then backed by the score's fact, so it is no longer a pending edit of its
    own. A date typed by hand, earlier or in the same edit, does not date the
    fact; it is replaced, and the caller records the replacement from the day
    the record held before the save (the revision history keeps it).

    Returns whether the record changed. The caller saves it.
    """
    assessed = None if patient_info.ecog_performance_status is None else fact_date
    pending = set(patient_info.user_edited_fields or ())
    if patient_info.ecog_assessment_date == assessed and 'ecog_assessment_date' not in pending:
        return False
    patient_info.ecog_assessment_date = assessed
    patient_info.user_edited_fields = sorted(pending - {'ecog_assessment_date'})
    return True


def _get_genetic_mutations(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)
    if 'projection' in snapshot.genomics_cache:
        return snapshot.genomics_cache['projection']

    from omop_core.services.genomic_concepts import interpretation_for, origin_for

    mutations = []
    from omop_core.models import FieldConceptMapping
    from omop_core.services.genomics_catalog import canonicalize_variant, marker_sources as catalog_sources, project_priority_variants
    marker_sources = catalog_sources()
    marker_sources.update({m.source_value: _genomic_patient_fields()[m.field_name]
        for m in FieldConceptMapping.objects.filter(field_name__in=_genomic_patient_fields()) if m.source_value})

    _gen_codes = set(_GENETIC_MUTATION_LOINCS.keys())
    _gen_seen = set()
    genetic_measurements = []
    for code in _gen_codes:
        for m in snapshot.meas_by_code.get(code, ()):
            if m.measurement_id not in _gen_seen:
                _gen_seen.add(m.measurement_id)
                genetic_measurements.append(m)
        for m in snapshot.meas_by_source.get(code, ()):
            if m.measurement_id not in _gen_seen:
                _gen_seen.add(m.measurement_id)
                genetic_measurements.append(m)
    for src in marker_sources:
        for m in snapshot.meas_by_source.get(src, ()):
            if m.measurement_id not in _gen_seen:
                _gen_seen.add(m.measurement_id)
                genetic_measurements.append(m)

    for measurement in genetic_measurements:
        marker = marker_sources.get(measurement.measurement_source_value)
        if not measurement.value_as_string and _measurement_code(measurement) not in ('36908-2', '81252-9') and not marker:
            continue
        code = _measurement_code(measurement)
        gene = _GENETIC_MUTATION_LOINCS.get(code)
        if code in ('36908-2', '81252-9') or marker:
            gene = measurement.qualifier_source_value
        if not gene and code not in ('36908-2', '81252-9') and not marker:
            continue

        from omop_core.services.genomics import _note_reader, _read_note_text
        mutation_data = {
            'id': measurement.measurement_id,
            'gene': gene if gene and gene.strip().upper() == 'PALB1' else (gene or '').lower(),
            'variant': _read_note_text(measurement, measurement.pk, _note_reader(snapshot, person.pk)),
            'test_date': measurement.measurement_date.isoformat() if measurement.measurement_date else None,
        }
        if marker:
            mutation_data['marker_key'] = marker['key']

        origin = origin_for(measurement)
        if origin:
            mutation_data['origin'] = origin

        interpretation = interpretation_for(measurement)
        if interpretation:
            mutation_data['interpretation'] = interpretation

        if measurement.qualifier_source_value and code not in ('36908-2', '81252-9') and not marker:
            mutation_data['assay_method'] = measurement.qualifier_source_value

        mutations.append(mutation_data)

    from omop_core.services.genomics import enrich_variants
    from omop_core.services.genomics_features import describe_finding
    data['genetic_mutations'] = [describe_finding(canonicalize_variant(v))
        for v in enrich_variants(mutations, snapshot) if v.get('gene') or v.get('genomic_feature')]
    from omop_core.services.genomics_state import effective_status
    for v in data['genetic_mutations']:
        v['status'] = effective_status(v)
        v['provenance'] = 'asserted'
    data.update(project_priority_variants(data['genetic_mutations']))
    snapshot.genomics_cache['projection'] = data
    return data


def _get_tumor_size_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    """Derive tumour size from the semantically tumour-specific LOINC row.

    LOINC 21889-1 is ``Size Tumor``.  Some legacy feeds reused it for a
    lymph-node measurement; those rows must carry an explicit
    ``qualifier_source_value=lymph-node`` and are routed by ``_get_cll_data``.
    A code-only row is therefore never allowed to populate both projections.
    """
    snapshot = snapshot or _build_snapshot(person)
    row = None
    for m in snapshot.meas_by_code.get('21889-1', ()):
        if m.value_as_number is not None and (m.qualifier_source_value or '').lower() != 'lymph-node':
            row = m
            break
    if not row:
        for m in snapshot.meas_by_source.get('21889-1', ()):
            if m.value_as_number is not None and (m.qualifier_source_value or '').lower() != 'lymph-node':
                row = m
                break
    return {'tumor_size': float(row.value_as_number)} if row else {}


def _get_cll_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)
    measurements = snapshot.measurements
    observations = snapshot.observations
    conditions = snapshot.conditions

    # 731-0 (ALC) is intentionally absent — the canonical column is
    # alc_thousand_per_ul, populated by _get_laboratory_data via
    # the lab routing.  Deriving absolute_lymphocyte_count here duplicated
    # the value under an ambiguous name (see issue #544).
    loinc_map = {
        '48094-6': 'serum_beta2_microglobulin_level',
        '8632-1':  'qtcf_value',
        # Spleen size is no longer read from 44996-6 (ultrasound diameter): the
        # reviewed field is the spleen tip distance below the costal margin,
        # LOINC 32489-7 (#3126). It is a derived field now, so a refresh clears
        # the old diameter-derived value and the approved mapping supplies the
        # tip distance; a user's own answer survives as a pending edit.
    }
    for loinc_code, field in loinc_map.items():
        m = None
        for candidate in snapshot.meas_by_code.get(loinc_code, ()):
            if candidate.value_as_number is not None:
                m = candidate
                break
        if m:
            data[field] = float(m.value_as_number)

    # Athena Cancer Modifier 36769292 (Dimension of Largest Lymph Node) is the
    # specific standard concept for this field (#911).  Keep the qualified
    # legacy LOINC form readable so historical imports remain intact.
    # Athena Cancer Modifier 36769292 is the specific standard concept (#911),
    # so check it first; then fall back to the qualified legacy LOINC form.
    lymph_node = None
    for m in snapshot.measurements:
        if (getattr(m.measurement_concept, 'concept_id', None) == 36769292
                and m.value_as_number is not None):
            lymph_node = m
            break
    if not lymph_node:
        for m in snapshot.meas_by_code.get('21889-1', ()):
            if m.value_as_number is not None and (m.qualifier_source_value or '').lower() == 'lymph-node':
                lymph_node = m
                break
    if not lymph_node:
        for m in snapshot.meas_by_source.get('21889-1', ()):
            if m.value_as_number is not None and (m.qualifier_source_value or '').lower() == 'lymph-node':
                lymph_node = m
                break
    if lymph_node:
        data['largest_lymph_node_size'] = float(lymph_node.value_as_number)

    for m in measurements:
        # LOINC 32525-8 "CD19 cells/cells in Bone marrow" is the FL generator's
        # code and the field's proposed mapping (migration 0385).
        if m.value_as_number is not None and (
                m.measurement_source_value == '32525-8'
                or (m.measurement_concept and m.measurement_concept.concept_code == '32525-8')):
            data.setdefault('clonal_bone_marrow_b_lymphocytes', float(m.value_as_number))
            continue
        if not m.measurement_concept:
            continue
        cname = m.measurement_concept.concept_name.lower()
        if ('clonal' in cname and 'bone marrow' in cname and 'b' in cname
                and m.value_as_number is not None):
            data.setdefault('clonal_bone_marrow_b_lymphocytes', float(m.value_as_number))
        elif ('clonal b' in cname and 'lymphocyte' in cname
                and m.value_as_number is not None):
            data.setdefault('clonal_b_lymphocyte_count', int(m.value_as_number))

    cd_markers = []
    for m in measurements:
        cname = m.measurement_concept.concept_name if m.measurement_concept else ''
        label = _protein_marker_label(cname or '')
        answer_text = m.value_as_string
        if not answer_text and m.value_as_concept is not None:
            answer_text = m.value_as_concept.concept_name
        if label and answer_text:
            token = answer_text.strip().casefold()
            if token in _PROTEIN_POSITIVE:
                answer = f'{label} +ve'
            elif token in _PROTEIN_NEGATIVE:
                answer = f'{label} -ve'
            else:
                # An answer the picker cannot express stays visible (and thus
                # removable) instead of being silently dropped.
                answer = f'{label}: {answer_text.strip()}'
            if answer not in cd_markers:
                cd_markers.append(answer)
    if cd_markers:
        data['protein_expressions'] = ', '.join(cd_markers)

    def _cll_bool_answer(value_str, value_num, truthy_tokens, falsy_tokens):
        """Three-valued CLL boolean: None when the row carried no usable answer.

        A row that answers the question with an empty value, a padded token, or
        an unrecognised string must not fabricate a negative and then block an
        older usable answer; only an explicit truthy/falsy token (or numeric
        ``1``/``0``) is a decisive answer.
        """
        if value_str:
            normalized = value_str.strip()
            if normalized in truthy_tokens:
                return True
            if normalized in falsy_tokens:
                return False
            return None
        if value_num is None:
            return None
        if value_num == 1:
            return True
        if value_num == 0:
            return False
        return None

    for obs in observations:
        if not obs.observation_concept:
            continue
        cname = obs.observation_concept.concept_name.lower()
        val_str = (obs.value_as_string or '').lower()
        val_num = obs.value_as_number

        if 'binet' in cname:
            stage_val = obs.value_as_string or (str(int(val_num)) if val_num else None)
            if stage_val:
                data.setdefault('binet_stage', stage_val)
        elif 'tumor burden' in cname or 'tumour burden' in cname:
            if obs.value_as_string:
                data.setdefault('tumor_burden', obs.value_as_string)
        elif 'disease activity' in cname:
            if obs.value_as_string:
                data.setdefault('disease_activity', obs.value_as_string)
        elif 'bone marrow involvement' in cname or 'bone marrow infiltrat' in cname:
            answer = _cll_bool_answer(
                val_str, val_num, ('true', 'yes', '1'), ('false', 'no', '0'),
            )
            if answer is not None:
                data.setdefault('bone_marrow_involvement', answer)
        elif 'hepatomegaly' in cname:
            answer = _cll_bool_answer(
                val_str, val_num, ('true', 'yes', '1', 'present'),
                ('false', 'no', '0', 'absent'),
            )
            if answer is not None:
                data.setdefault('hepatomegaly', answer)
        elif 'splenomegaly' in cname:
            answer = _cll_bool_answer(
                val_str, val_num, ('true', 'yes', '1', 'present'),
                ('false', 'no', '0', 'absent'),
            )
            if answer is not None:
                data.setdefault('splenomegaly', answer)
        elif 'lymphadenopathy' in cname:
            answer = _cll_bool_answer(
                val_str, val_num, ('true', 'yes', '1', 'present'),
                ('false', 'no', '0', 'absent'),
            )
            if answer is not None:
                data.setdefault('lymphadenopathy', answer)
        elif 'autoimmune cytopenia' in cname:
            answer = _cll_bool_answer(
                val_str, val_num, ('true', 'yes', '1', 'refractory'),
                ('false', 'no', '0'),
            )
            if answer is not None:
                data.setdefault('autoimmune_cytopenias_refractory_to_steroids', answer)

    # Newest condition start first, so the latest Richter report wins by
    # date/id rather than by snapshot ordering.
    for cond in sorted(conditions, key=_fact_recency_key, reverse=True):
        if not cond.condition_concept:
            continue
        cname = (cond.condition_concept.concept_name or '').lower()
        if 'richter' in cname:
            data.setdefault('richter_transformation', cond.condition_concept.concept_name)
        if 'hepatomegaly' in cname and 'hepatomegaly' not in data:
            data['hepatomegaly'] = True
        if 'splenomegaly' in cname and 'splenomegaly' not in data:
            data['splenomegaly'] = True
        if 'lymphadenopathy' in cname and 'lymphadenopathy' not in data:
            data['lymphadenopathy'] = True

    drug_exposures = snapshot.drug_exposures
    btk_terms = ('ibrutinib', 'zanubrutinib', 'acalabrutinib', 'pirtobrutinib')
    bcl2_terms = ('venetoclax',)

    had_btk = any(
        any(t in (de.drug_concept.concept_name or '').lower() for t in btk_terms)
        for de in drug_exposures if de.drug_concept
    )
    had_bcl2 = any(
        any(t in (de.drug_concept.concept_name or '').lower() for t in bcl2_terms)
        for de in drug_exposures if de.drug_concept
    )

    has_progression = bool(snapshot.obs_by_code.get('182842009', ()))

    # A curated assertion answers the question directly. The inference is a
    # fallback for records that have none: it means "took the drug and
    # progressed at some point", not "this drug failed", so it must not
    # overwrite a clinician's explicit answer on the next derivation.
    def _has_curated_answer(code):
        # The assertion extractor reads both OMOP tables; a Measurement answer
        # must suppress inference exactly like an Observation answer.
        return bool(
            snapshot.obs_by_code.get(code) or snapshot.obs_by_source.get(code)
            or snapshot.meas_by_code.get(code) or snapshot.meas_by_source.get(code)
        )

    if had_btk and not _has_curated_answer(_CURATED_REFRACTORY_CODES['btk_inhibitor_refractory']):
        data['btk_inhibitor_refractory'] = has_progression
    if had_bcl2 and not _has_curated_answer(_CURATED_REFRACTORY_CODES['bcl2_inhibitor_refractory']):
        data['bcl2_inhibitor_refractory'] = has_progression

    # ALC doubling time — index lookup by LOINC concept code 731-0
    alc_rows = sorted(
        (m for m in snapshot.meas_by_code.get('731-0', ())
         if getattr(getattr(m.measurement_concept, 'vocabulary', None), 'vocabulary_id', None) == 'LOINC'
         and m.value_as_number is not None),
        key=lambda m: m.measurement_date or date.min,
    )
    if len(alc_rows) >= 2:
        pts = [(m.measurement_date, m.value_as_number) for m in alc_rows]
        ldt = _compute_lymphocyte_doubling_time(pts)
        if ldt is not None:
            data['lymphocyte_doubling_time'] = ldt

    return data


def _get_lymphoma_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    data = {}
    snapshot = snapshot or _build_snapshot(person)
    observations = snapshot.observations
    measurements = snapshot.measurements

    for obs in observations:
        if not obs.observation_concept:
            continue
        cname = obs.observation_concept.concept_name.lower()
        if 'flipi' in cname:
            if obs.value_as_number is not None:
                if 'flipi_score' not in data:
                    data['flipi_score'] = int(obs.value_as_number)
                    _trace(snapshot, 'flipi_score', obs)
            elif obs.value_as_string and 'flipi_score_options' not in data:
                data['flipi_score_options'] = obs.value_as_string
                _trace(snapshot, 'flipi_score_options', obs)
        elif 'gelf' in cname:
            if obs.value_as_string and 'gelf_criteria_status' not in data:
                data['gelf_criteria_status'] = obs.value_as_string
                _trace(snapshot, 'gelf_criteria_status', obs)

    for m in measurements:
        if not m.measurement_concept:
            continue
        cname = m.measurement_concept.concept_name.lower()
        if 'grade' in cname and (m.value_as_number is not None or m.value_as_string):
            from omop_core.services.flipi import normalize_grade
            try:
                grade = normalize_grade(m.value_as_number if m.value_as_number is not None else m.value_as_string)
            except ValueError:
                continue
            if 'tumor_grade' not in data:
                data['tumor_grade'] = grade
                _trace(snapshot, 'tumor_grade', m)

    data.update(_get_dlbcl_transformation(person, observations, snapshot))

    return data


# ---------------------------------------------------------------------------
# FL → DLBCL histologic transformation
# ---------------------------------------------------------------------------

_DLBCL_CONDITION_TERMS = ('diffuse large b-cell', 'dlbcl')

# Maps LOT-line outcome strings onto PostTransformationOutcome titles.
# Ordered: 'stringent complete response' contains 'complete response', and
# 'very good partial response' contains 'partial response', so substring
# matching in this order lands on the right bucket.
_TRANSFORMATION_OUTCOME_MAP = (
    ('complete response', 'Complete Response'),
    ('partial response', 'Partial Response'),
    ('stable disease', 'Stable Disease'),
    ('progressive', 'Progressive Disease'),
    ('relapse', 'Progressive Disease'),
)


def _normalize_transformation_outcome(outcome: str) -> str:
    low = (outcome or '').lower()
    for term, title in _TRANSFORMATION_OUTCOME_MAP:
        if term in low:
            return title
    return 'Unknown'


def _get_dlbcl_transformation(person: Person, observations, snapshot: OmopSnapshot = None) -> dict:
    """Derive FL → DLBCL transformation fields from OMOP.

    Evidence, in order:
      1. a DLBCL ConditionOccurrence (transformation date = its start date)
      2. fallback: an Observation whose concept name or source value mentions
         histologic transformation (transformation date = observation date)

    Post-transformation outcome precedence: death on/after transformation →
    'Deceased'; else the latest post-transformation LOT-line outcome
    Observation; else None (manual entry).

    `observations` is the person's Observation list ordered by
    -observation_date (already fetched by _get_lymphoma_data).
    """
    snapshot = snapshot or _build_snapshot(person)
    data = {}

    transformation_date = None
    # snapshot.conditions is -start_date ordered; we need earliest DLBCL, so sort ascending
    dlbcl_conditions = sorted(snapshot.conditions, key=lambda c: c.condition_start_date or date.min)
    for cond in dlbcl_conditions:
        cname = (cond.condition_concept.concept_name or '').lower() if cond.condition_concept else ''
        if any(term in cname for term in _DLBCL_CONDITION_TERMS):
            transformation_date = cond.condition_start_date
            break

    if transformation_date is None:
        for obs in observations:
            cname = (obs.observation_concept.concept_name or '').lower() if obs.observation_concept else ''
            src = (obs.observation_source_value or '').lower()
            if 'transformation' in cname or 'transformed' in src:
                transformation_date = obs.observation_date
                break

    if transformation_date is None:
        data['transformed_to_dlbcl'] = False
        return data

    data['transformed_to_dlbcl'] = True
    data['dlbcl_transformation_date'] = transformation_date
    data['dlbcl_transformation_date_precision'] = 'day'

    death = snapshot.death
    if death and death.death_date and death.death_date >= transformation_date:
        data['post_transformation_outcome'] = 'Deceased'
    else:
        from omop_core.services.disease_episodes import other_cancer_line_ids
        other_lines = other_cancer_line_ids(person)
        for obs in observations:  # -observation_date: first hit is latest
            src = obs.observation_source_value or ''
            if getattr(obs, 'observation_event_id', None) in other_lines:
                continue  # another cancer's line (#1739)
            if (src.startswith('LOT-') and src.endswith('-outcome')
                    and obs.observation_date >= transformation_date
                    and obs.value_as_string):
                data['post_transformation_outcome'] = _normalize_transformation_outcome(obs.value_as_string)
                break

    return data


def _get_prior_procedures(person: Person, snapshot: OmopSnapshot = None) -> dict:
    """Extract ProcedureOccurrence records into prior_procedures JSONField."""
    snapshot = snapshot or _build_snapshot(person)
    data = {}

    procedures = snapshot.procedures  # already ordered -procedure_date
    # A performed-procedure answer (#3066) is the patient's Yes, dated the day
    # it was given, not a procedure history entry; a retracted one is a No.
    from omop_core.services.write_descriptor import pinned_projection_source_value
    answer_keys = {pinned_projection_source_value(f) for f in PERFORMED_PROCEDURE_ROOT_CODES}
    procedures = [p for p in procedures if p.procedure_source_value not in answer_keys]

    if procedures:
        data['prior_procedures'] = [procedure_item(proc) for proc in procedures]
        _trace(snapshot, 'prior_procedures', *procedures)

    return data


def procedure_item(proc) -> dict:
    """One ``prior_procedures`` entry. Shared with the provisional pass."""
    return {
        'procedure': proc.procedure_concept.concept_name if proc.procedure_concept else 'Unknown',
        'date': str(proc.procedure_date) if proc.procedure_date else None,
        'concept_id': proc.procedure_concept_id,
    }


# ---------------------------------------------------------------------------
# Derived fields (must run after all sections are populated)
# ---------------------------------------------------------------------------

def _parse_date_value(v):
    """Parse a date value that may be a date object or an ISO date string."""
    if isinstance(v, date):
        return v
    if isinstance(v, str):
        try:
            return date.fromisoformat(v)
        except ValueError:
            return None
    return None


def tp53_disruption_from_findings(findings):
    """Ternary TP53 aggregate: True (disrupted), False (tested negative), None (unknown).

    True  — at least one qualifying positive (pathogenic, present status).
    False — TP53 findings exist but none qualify as positive (e.g. absent).
    None  — no TP53 findings at all, or only indeterminate/not-tested results.
    """
    tp53_findings = [
        m for m in (findings or [])
        if m.get('gene', '').lower() == 'tp53'
    ]
    if not tp53_findings:
        return None
    if any(
        (m.get('interpretation') or '').lower() == 'pathogenic'
        and m.get('assessment') in (None, '', 'present')
        and m.get('status', 'present') == 'present'
        for m in tp53_findings
    ):
        return True
    # TP53 findings exist; return False only when at least one has a definitive
    # negative status, otherwise remain unknown.
    if any(m.get('status') == 'absent' for m in tp53_findings):
        return False
    return None


def attested_negative_fields(patient_info):
    """The negative fields the person explicitly confirmed (#5666).

    The attestation and source facts are both kept. While they agree the
    confirmation wins over the source-fact derivation; while a source fact
    contradicts it the derived value is unknown (None), so the negative cannot
    confirm eligibility until the conflict is reconciled (#2493).
    """
    cached = getattr(patient_info, '_attested_negative_fields', None)
    if cached is not None:
        return cached
    person_id = getattr(patient_info, 'person_id', None)
    if not person_id:
        patient_info._attested_negative_fields = set()
        return patient_info._attested_negative_fields
    from omop_core.models import ExplicitNegativeAnswer
    patient_info._attested_negative_fields = set(
        ExplicitNegativeAnswer.objects.filter(
            person_id=person_id, answer=True,
        ).values_list('field', flat=True)
    )
    return patient_info._attested_negative_fields


def _has_date_value(value) -> bool:
    return value is not None and value != ''


def _derive_last_treatment(patient_info: PatientRecord):
    """Confirmed end date of the latest therapy line, or ``None`` (Unknown).

    Clinical rule (cb#5652):
    - one therapy line is one Episode; combination components stay one line;
    - only confirmed line end dates count -- starts are never substituted;
    - the latest line (highest LOT number) must be completed: an ongoing
      latest line or one missing its end date makes the value Unknown, with no
      fallback to an earlier line;
    - when the latest line has an end, the latest confirmed end date wins;
      an earlier missing end is not invented and does not invalidate a
      confirmed latest end;
    - malformed, conflicting or non-monotonic dates (reversed line dates,
      starts/ends going backwards in LOT order, or duplicate conflicting
      lines) make the value Unknown instead of inventing a date.
    """
    raw_lines = []

    def add_line(number, start_raw, end_raw):
        raw_lines.append((number, start_raw, end_raw))

    def line_fields_present(prefix, *, exclude=()):
        for field in PatientRecord._meta.fields:
            if not field.name.startswith(prefix) or field.name in exclude:
                continue
            # Assertions survive retraction for audit (the Episode is kept);
            # non-counted metadata alone is not evidence that a line happened.
            if field.name.endswith(('_intent', '_discontinuation_reason')):
                continue
            value = getattr(patient_info, field.name, None)
            if value not in (None, '', [], {}):
                return True
        return False

    if line_fields_present('first_line_'):
        add_line(
            1,
            getattr(patient_info, 'first_line_start_date', None)
            or getattr(patient_info, 'first_line_date', None),
            getattr(patient_info, 'first_line_end_date', None),
        )

    if line_fields_present('second_line_'):
        add_line(
            2,
            getattr(patient_info, 'second_line_start_date', None)
            or getattr(patient_info, 'second_line_date', None),
            getattr(patient_info, 'second_line_end_date', None),
        )

    later_entries = getattr(patient_info, 'later_therapies', None)
    has_structured_later = False
    if later_entries not in (None, '', []):
        if not isinstance(later_entries, list):
            return None
        has_structured_later = True
        for index, entry in enumerate(later_entries):
            if not isinstance(entry, dict):
                return None
            number = entry.get('lineNumber', entry.get('line_number'))
            try:
                number = int(number)
            except (TypeError, ValueError):
                number = 3 + index
            add_line(
                number,
                entry.get('startDate') or entry.get('start_date') or entry.get('date'),
                entry.get('endDate') or entry.get('end_date') or entry.get('end'),
            )

    # Structured later lines are authoritative, including an explicit null end
    # for an ongoing line. The flat later_* projection is a legacy fallback
    # only when no structured list exists (and holds one line, not all 3L+).
    if not has_structured_later and line_fields_present(
            'later_', exclude=('later_therapies',)):
        add_line(
            3,
            getattr(patient_info, 'later_start_date', None)
            or getattr(patient_info, 'later_date', None),
            getattr(patient_info, 'later_end_date', None),
        )

    def parse_line_date(raw):
        if not _has_date_value(raw):
            return True, None
        parsed = _parse_date_value(raw)
        return (parsed is not None), parsed

    lines = {}
    for number, start_raw, end_raw in raw_lines:
        start_ok, start = parse_line_date(start_raw)
        end_ok, end = parse_line_date(end_raw)
        if not start_ok or not end_ok:
            return None
        if number in lines:
            existing = lines[number]
            for key, value in (('start', start), ('end', end)):
                current = existing[key]
                if current is not None and value is not None and current != value:
                    return None
                if current is None and value is not None:
                    existing[key] = value
        else:
            lines[number] = {'start': start, 'end': end}

    if not lines:
        return None

    latest_number = max(lines)
    latest_end = lines[latest_number]['end']
    if latest_end is None:
        return None

    # Validate the history in LOT order: a line cannot end before it starts,
    # starts and ends cannot go backwards across lines, and a line cannot end
    # before an earlier line's start. Overlaps are allowed (the writer accepts
    # them and the washout-gap calculation treats them as no positive gap);
    # missing historical dates are tolerated, never invented.
    previous_start = None
    previous_end = None
    end_dates = []
    for _number, line in sorted(lines.items()):
        start, end = line['start'], line['end']
        if start is not None and end is not None and end < start:
            return None
        if start is not None:
            if previous_start is not None and start < previous_start:
                return None
        if end is not None:
            if previous_end is not None and end < previous_end:
                return None
            if previous_start is not None and end < previous_start:
                return None
        if start is not None:
            previous_start = start
        if end is not None:
            previous_end = end
            end_dates.append(end)
    return max(end_dates)


def _compute_derived_fields(patient_info: PatientRecord, *, apply_formulas=True,
                            recompute_imwg=True, flc_component=_FLC_COMPONENT_UNSET,
                            allow_stored_flc_fallback=True) -> None:
    """Compute fields that depend on other PatientRecord fields being set."""
    # #5666/#2493: an explicit confirmation is an attestation, not a formula
    # output. While it exists and agrees with the source facts it wins;
    # withdrawing it removes the row and the source facts below take over
    # again. A contradicting source fact keeps both assertions for audit and
    # leaves the derived answer unknown (None), never True.
    from omop_core.services.explicit_negative_answers import (
        attested_value, derived_value,
    )
    attested = attested_negative_fields(patient_info)
    if 'no_active_infection_status' in attested:
        patient_info.no_active_infection_status = attested_value(
            patient_info, 'no_active_infection_status')
    elif patient_info.active_infection_status is not None:
        patient_info.no_active_infection_status = not patient_info.active_infection_status
    if 'no_other_active_malignancies' in attested:
        patient_info.no_other_active_malignancies = attested_value(
            patient_info, 'no_other_active_malignancies')
    elif patient_info.active_malignancies is not None:
        # The active-malignancies list includes the primary cancer when present;
        # one entry therefore means there is no *other* active malignancy.
        patient_info.no_other_active_malignancies = derived_value(
            patient_info, 'no_other_active_malignancies')
    # The combined pregnancy/lactation answer is computed from the two
    # independent self-assessments (#3065). NULL on both means nobody asked, so
    # the stored legacy answer is left alone rather than read as "neither";
    # one answered question is enough to re-state the combination, and a
    # missing or explicitly Unknown answer stays Unknown.
    from omop_core.services import pregnancy_status as pregnancy_answers
    raw_pregnancy_status = patient_info.pregnancy_status
    raw_breastfeeding_status = patient_info.breastfeeding_status
    pregnancy_status = pregnancy_answers.normalize(raw_pregnancy_status)
    breastfeeding_status = pregnancy_answers.normalize(raw_breastfeeding_status)
    if raw_pregnancy_status is not None:
        patient_info.pregnancy_status = pregnancy_status
    if raw_breastfeeding_status is not None:
        patient_info.breastfeeding_status = breastfeeding_status
    if pregnancy_status is not None or breastfeeding_status is not None:
        patient_info.no_pregnancy_or_lactation_status = pregnancy_answers.combine(
            pregnancy_status, breastfeeding_status,
        )

    serum_mp = patient_info.monoclonal_protein_serum
    urine_mp = patient_info.monoclonal_protein_urine
    flc_pair = getattr(patient_info, '_flc_pair', _FLC_PAIR_UNSET)
    if flc_pair is _FLC_PAIR_UNSET:
        # Direct callers/tests construct PatientRecord without a projection.
        kappa = patient_info.kappa_flc
        lam = patient_info.lambda_flc
    else:
        # A refresh always supplies the pair, including None when no two chains
        # came from the same lab event. Never reconstruct a ratio from fields
        # that may belong to different draws.
        kappa, lam = flc_pair if flc_pair else (None, None)

    # The involved/uninvolved ratio shown on the record comes from the same
    # pair IMWG uses when there is one. Without a convertible same-event pair
    # it falls back to the projected fields, as before: a display ratio, never
    # a threshold.
    ratio_kappa, ratio_lam = (kappa, lam) if flc_pair else (patient_info.kappa_flc, patient_info.lambda_flc)
    try:
        kappa_f = None if ratio_kappa is None else float(ratio_kappa)
        lam_f = None if ratio_lam is None else float(ratio_lam)
    except (TypeError, ValueError):
        kappa_f = lam_f = None
    if (kappa_f is not None and lam_f is not None and math.isfinite(kappa_f)
            and math.isfinite(lam_f) and min(kappa_f, lam_f) > 0):
        patient_info.involved_uninvolved_ratio = max(kappa_f, lam_f) / min(kappa_f, lam_f)
    else:
        patient_info.involved_uninvolved_ratio = None

    # Keep this in lockstep with CB PatientInfoAttributes.measurable_disease_imwg
    # (and trials/signals.py): a negative OR is definitive only when all three
    # components were evaluated; a missing component keeps the result unknown.
    # The FLC window and thresholds are the reviewed CB rule (CB #858). Decimal
    # (not float) is required so exact boundary ratios such as 100.65/61.00
    # (1.65) and 33.80/130.00 (0.26) stay inside the normal window.
    def _decimal(value):
        # Invalid/non-finite/negative concentrations are unknown, not a
        # positive result. Comparisons on NaN would otherwise raise and abort
        # the whole refresh.
        try:
            number = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
        if not number.is_finite() or number < 0:
            return None
        return number

    serum_threshold = Decimal('0.5')
    urine_threshold = Decimal('200')

    if recompute_imwg:
        serum_dec = _decimal(serum_mp)
        urine_dec = _decimal(urine_mp)
        serum_component = None if serum_dec is None else serum_dec >= serum_threshold
        urine_component = None if urine_dec is None else urine_dec >= urine_threshold
        component = getattr(patient_info, '_flc_component', _FLC_COMPONENT_UNSET)
        if component is _FLC_COMPONENT_UNSET:
            component = flc_component
        if component is _FLC_COMPONENT_UNSET:
            # A direct save has no same-event rows; only the explicit
            # _compute_derived_fields callers/tests keep the legacy flat-field
            # fallback. The edit paths supply the scan or preserve the verdict.
            component = (_flc_component_from_values(
                kappa, lam, getattr(patient_info, 'kappa_lambda_ratio', None))
                if allow_stored_flc_fallback else None)

        components = [serum_component, urine_component, component]
        if any(component is True for component in components):
            imwg = True
        elif all(component is False for component in components):
            imwg = False
        else:
            imwg = None
        patient_info.measurable_disease_imwg = imwg

    # measurable_disease_iwcll is a patient-entered yes/no/unknown answer, not
    # a derived verdict (cancerbot-org/cancerbot#5651). Refresh must not
    # calculate or overwrite it; an automatic iwCLL calculation is a separate,
    # clinically reviewed post-migration enhancement.

    patient_info.tp53_disruption = tp53_disruption_from_findings(patient_info.genetic_mutations)

    # BMI — computed from weight and height when units are known
    weight = patient_info.weight
    height = patient_info.height
    patient_info.bmi = None
    if weight is not None and height is not None and float(height) > 0:
        weight_units = (patient_info.weight_units or 'kg').lower()
        height_units = (patient_info.height_units or 'cm').lower()
        weight_kg = float(weight) * (0.453592 if weight_units in ('lbs', 'lb') else 1.0)
        if height_units in ('in', 'inch', 'inches'):
            height_m = float(height) * 0.0254
        elif height_units in ('m', 'meter', 'meters', 'metre', 'metres'):
            # Handle legacy/direct records that predate canonical extraction.
            height_m = float(height)
        else:
            height_m = float(height) * 0.01
        if height_m >= 0.5:  # sanity-check: skip implausible heights
            patient_info.bmi = round(weight_kg / (height_m ** 2), 1)

    # HR status and TNBC — derived from the receptor answers (promop#2864).
    er = patient_info.estrogen_receptor_status
    pr = patient_info.progesterone_receptor_status
    her2 = patient_info.her2_status
    patient_info.tnbc_status = _derive_tnbc_status(er, pr, her2)
    # An explicit imported HR assessment wins over a missing or inconclusive
    # ER/PR derivation; clearing an input already cleared hr_status in
    # recompute_patient_record_fields before reaching here.
    derived_hr = _derive_hr_status(er, pr)
    if not (derived_hr in (None, 'Unknown') and patient_info.hr_status):
        patient_info.hr_status = derived_hr

    # Metastatic status — True when M stage is M1
    m_stage = patient_info.distant_metastasis_stage
    if m_stage is not None:
        patient_info.metastatic_status = 'M1' in m_stage.upper()

    # Renal adequacy — eGFR >= 30 mL/min/1.73m² (CTCAE G4 threshold)
    egfr = patient_info.egfr_ml_min_173m2
    creatinine = patient_info.serum_creatinine_mg_dl
    if egfr is not None:
        patient_info.renal_adequacy_status = float(egfr) >= 30.0
    elif creatinine is not None:
        patient_info.renal_adequacy_status = float(creatinine) <= 1.5

    # last_treatment — confirmed end date of the latest completed line.
    # Starts never stand in for an end; an ongoing or end-less latest line
    # leaves the value Unknown (cb#5652). _compute_derived_fields owns the
    # clear too, so direct callers cannot keep a stale date.
    patient_info.last_treatment = _derive_last_treatment(patient_info)

    if apply_formulas:
        _apply_active_field_formulas(patient_info)


def _formula_values(patient_info: PatientRecord) -> dict[str, object]:
    """Return scalar PatientRecord values that a validated formula may read."""
    values = {
        field.name: getattr(patient_info, field.name)
        for field in PatientRecord._meta.get_fields()
        if getattr(field, 'concrete', False) and not field.is_relation
    }
    values.update(patient_info.custom_fields or {})
    return values


def _apply_active_field_formulas(patient_info: PatientRecord) -> set[str]:
    """Apply admin-approved formulas after OMOP and built-in derivations."""
    from omop_core.models import CustomPatientField, FieldFormula
    from omop_core.services.formula_evaluator import evaluate_formula

    overrides = patient_info.therapy_overrides or {}
    for field in ('relapse_count', 'treatment_refractory_status'):
        if field in overrides:
            setattr(patient_info, field, overrides[field])
    values = _formula_values(patient_info)
    custom_fields = dict(patient_info.custom_fields or {})
    # A retired created field's formula does not run: its stored result is kept as it was.
    custom_field_names, retired_names = set(), set()
    for name, mode, retired_at, approved in CustomPatientField.objects.filter(
            Q(retired_at__isnull=False) | Q(mode='computed', mapping__status='approved'),
    ).values_list('field_name', 'mode', 'retired_at', 'mapping__status'):
        if retired_at is not None:
            retired_names.add(name)
        elif mode == 'computed' and approved == 'approved':
            custom_field_names.add(name)
    changed_fields = set()
    attested_negative = None

    def reconcile_negative_after_formula(source_field):
        """Re-derive an attested negative right after its source formula runs.

        Dependent formulas later in field-name order read `values`, so update
        both the record and `values` before they are evaluated (#2493).
        """
        nonlocal attested_negative
        from omop_core.services.explicit_negative_answers import (
            FIELDS as NEGATIVE_FIELDS, attested_value,
        )
        for answer_field, candidate_source in NEGATIVE_FIELDS.items():
            if candidate_source != source_field:
                continue
            if attested_negative is None:
                attested_negative = attested_negative_fields(patient_info)
            if answer_field not in attested_negative:
                return
            new_value = attested_value(patient_info, answer_field)
            values[answer_field] = new_value
            if getattr(patient_info, answer_field) != new_value:
                setattr(patient_info, answer_field, new_value)
                changed_fields.add(answer_field)
            return

    # #5666/#2343: these are explicit answers. The database also refuses an
    # active formula row, but the evaluator skips them defensively so an older
    # schema or a stale object cannot overwrite an attestation or a
    # self-assessment.
    from omop_core.services.authored_answers import (
        AUTHORED_ANSWER_FORMULA_FIELDS,
    )
    source_negative_fields = ('active_infection_status', 'active_malignancies')
    formulas = sorted(
        FieldFormula.objects.filter(is_active=True).order_by('field_name'),
        key=lambda formula: (
            formula.field_name not in source_negative_fields, formula.field_name,
        ),
    )
    for field_formula in formulas:
        if field_formula.field_name in AUTHORED_ANSWER_FORMULA_FIELDS:
            continue
        if field_formula.field_name in overrides or field_formula.field_name in retired_names:
            continue
        try:
            value = evaluate_formula(field_formula.formula, values)
        except ValueError:
            # Invalid legacy rows are surfaced in the mapping UI and must not
            # abort clinical refreshes. The row id identifies the row without
            # writing a clinical field name to the log (code scanning
            # `py/clear-text-logging-sensitive-data`).
            logger.warning('Skipping an invalid field formula (row %s)', field_formula.pk)
            continue
        if (field_formula.field_name == 'active_malignancies'
                and value is not None and not isinstance(value, (list, tuple))):
            logger.warning(
                'Skipping invalid active_malignancies formula result (row %s)',
                field_formula.pk,
            )
            continue
        if field_formula.field_name in custom_field_names:
            custom_fields[field_formula.field_name] = value
        else:
            setattr(patient_info, field_formula.field_name, value)
        values[field_formula.field_name] = value
        changed_fields.add(field_formula.field_name)
        if field_formula.field_name in source_negative_fields:
            reconcile_negative_after_formula(field_formula.field_name)
    if custom_fields != (patient_info.custom_fields or {}):
        patient_info.custom_fields = custom_fields
    return changed_fields


def recompute_formula_field(field_formula) -> int:
    """Immediately recalculate active formulas after one formula is changed."""
    if not field_formula.is_active:
        return 0
    updated = 0
    from omop_core.models import CustomPatientField
    custom_field_names = set(CustomPatientField.objects.active().values_list('field_name', flat=True))
    concrete_fields = {model_field.name for model_field in PatientRecord._meta.concrete_fields}
    patient_ids = (
        PatientRecord.objects.order_by('pk')
        .values_list('pk', flat=True)
        .iterator(chunk_size=500)
    )
    for patient_pk in patient_ids:
        with transaction.atomic():
            try:
                patient_info = PatientRecord.objects.select_for_update().get(pk=patient_pk)
            except PatientRecord.DoesNotExist:
                continue
            changed_fields = _apply_active_field_formulas(patient_info)
            if not changed_fields:
                continue
            updates = {
                field: getattr(patient_info, field) for field in changed_fields
                if field in concrete_fields
            }
            updates['updated_at'] = timezone.now()
            computed = changed_fields & custom_field_names
            if computed:
                # custom_fields also holds values people entered. Only the
                # computed keys are written, over the locked record, so an edit
                # saved while this loop was running is not put back.
                results = patient_info.custom_fields or {}
                updates['custom_fields'] = {
                    **results, **{name: results.get(name) for name in computed}}
            PatientRecord.objects.filter(pk=patient_info.pk).update(**updates)
            updated += 1
    return updated


def _wearable_device_owner(person: Person, snapshot: OmopSnapshot = None) -> dict:
    """``wearable_metric_series.source_devices(person)``, read once per refresh.

    The provisional pass derives the wearable fields again for each group of
    proposed codes, over views of one snapshot; the memo on the snapshot keeps
    that to one read of the inventory.
    """
    from omop_core.services.wearable_metric_series import source_devices
    cache = getattr(snapshot, 'wearable_owner_cache', None)
    if cache is None:
        return source_devices(person)
    if 'owner' not in cache:
        cache['owner'] = source_devices(person)
    return cache['owner']


def _get_wearable_data(person: Person, snapshot: OmopSnapshot = None) -> dict:
    """Derive 30-day wearable summaries from OMOP Measurement/Observation rows."""
    snapshot = snapshot or _build_snapshot(person)
    data = {}

    # Prefer recent data (last 90 days) so stale/synthetic rows from years
    # ago don't anchor the 30-day window. Fall back to all data if nothing
    # exists within the recency window.
    recency_cutoff = (timezone.now() - timedelta(days=90)).date()
    _wearable_codes = set(WEARABLE_FIELD_CODES.values())

    def _wearable_measurements(date_filter=None):
        result = []
        seen = set()
        for code in _wearable_codes:
            for m in snapshot.meas_by_code.get(code, ()):
                if (m.measurement_id not in seen and m.value_as_number is not None
                        and (date_filter is None or (m.measurement_date and m.measurement_date >= date_filter))):
                    seen.add(m.measurement_id)
                    result.append((getattr(m.measurement_concept, 'concept_code', None),
                                   m.measurement_source_value, m.measurement_date, m.value_as_number,
                                   m.measurement_type_concept_id))
            for m in snapshot.meas_by_source.get(code, ()):
                if (m.measurement_id not in seen and m.value_as_number is not None
                        and (date_filter is None or (m.measurement_date and m.measurement_date >= date_filter))):
                    seen.add(m.measurement_id)
                    result.append((getattr(m.measurement_concept, 'concept_code', None),
                                   m.measurement_source_value, m.measurement_date, m.value_as_number,
                                   m.measurement_type_concept_id))
        return result

    def _wearable_observations(date_filter=None):
        result = []
        seen = set()
        for code in _wearable_codes:
            for o in snapshot.obs_by_code.get(code, ()):
                if (o.observation_id not in seen and o.value_as_number is not None
                        and (date_filter is None or (o.observation_date and o.observation_date >= date_filter))):
                    seen.add(o.observation_id)
                    result.append((getattr(o.observation_concept, 'concept_code', None),
                                   o.observation_source_value, o.observation_date, o.value_as_number,
                                   o.observation_type_concept_id))
            for o in snapshot.obs_by_source.get(code, ()):
                if (o.observation_id not in seen and o.value_as_number is not None
                        and (date_filter is None or (o.observation_date and o.observation_date >= date_filter))):
                    seen.add(o.observation_id)
                    result.append((getattr(o.observation_concept, 'concept_code', None),
                                   o.observation_source_value, o.observation_date, o.value_as_number,
                                   o.observation_type_concept_id))
        return result

    # Try recent data first; fall back to all data if nothing within 90 days
    measurement_rows = _wearable_measurements(recency_cutoff)
    observation_rows = _wearable_observations(recency_cutoff)
    if not measurement_rows and not observation_rows:
        measurement_rows = _wearable_measurements()
        observation_rows = _wearable_observations()

    if not measurement_rows and not observation_rows:
        return data

    # Key each row by the wearable LOINC it actually carries. A row may have an
    # unrelated concept_code (e.g. an unmapped source concept) yet a wearable
    # measurement_source_value — prefer whichever is a known wearable code so
    # the source_value fallback isn't shadowed by a present-but-unrelated concept.
    _wearable_codes = set(WEARABLE_FIELD_CODES.values())
    rows_by_code: dict[str, list[tuple[date, float]]] = {}
    # Measurement and Observation rows are merged into one index keyed by code,
    # so a metric is read the same way regardless of which table its concept's
    # domain routed it to.
    for table, table_rows in (('measurements', measurement_rows), ('observations', observation_rows)):
        for concept_code, source_value, mdate, val, type_concept_id in table_rows:
            code = concept_code if concept_code in _wearable_codes else source_value
            if code not in _wearable_codes:
                continue
            rows_by_code.setdefault(code, []).append(
                (mdate, float(val), source_value, table, type_concept_id))

    # Which rows are a phone's health store's (Apple Health, Health Connect), and
    # which a directly connected device's (#3388). The store holds what other
    # devices and apps wrote into it, so on a day a connected device reported a
    # metric the store's rows of that day are a copy of it, or an inflated one,
    # and are not read. The device is the one that holds the row's code in the
    # patient's inventory, and only an importer's row is a device's: the chart's
    # own rule (``wearable_metric_series``), and never the spelling of a source
    # value: a store's code can be any an approved mapping names. Read only when
    # an importer wrote one of the rows, once per refresh: one query, and none
    # for a patient whose wearable codes all came from somewhere else.
    device_owner = {}
    if any(row[4] == WEARABLE_TYPE_CONCEPT_ID for rows in rows_by_code.values() for row in rows):
        device_owner = _wearable_device_owner(person, snapshot)

    def _held_by(table, source_value, type_concept_id):
        """The device vocabulary a row is filed under, or None for a row no device holds."""
        if type_concept_id != WEARABLE_TYPE_CONCEPT_ID:
            return None
        return device_owner.get((table, source_value or ''))

    def _metric_daily(metric_key):
        loinc_code = WEARABLE_FIELD_CODES[metric_key]
        lo, hi = WEARABLE_ARTIFACT_BOUNDS[metric_key]
        # day -> (writer, whether it is a health store) -> the day's readings
        by_device: dict[date, dict[tuple, list[float]]] = {}
        connected: set[date] = set()
        for mdate, val, source_value, table, type_concept_id in rows_by_code.get(loinc_code, []):
            if lo <= val <= hi:
                vocabulary = _held_by(table, source_value, type_concept_id)
                by_device.setdefault(mdate, {}).setdefault(
                    (_wearable_device(source_value), vocabulary in WEARABLE_HEALTH_STORE_VOCABULARIES),
                    []).append(val)
                if vocabulary in WEARABLE_DIRECT_DEVICE_VOCABULARIES:
                    connected.add(mdate)
        summed = metric_key in _SUMMED_WEARABLE_METRICS
        daily: dict[date, list[float]] = {}
        for mdate, devices in by_device.items():
            if mdate in connected:
                # A connected device reported the day: the health store's copy is not read.
                devices = {key: values for key, values in devices.items() if not key[1]}
            if summed and len(devices) > 1:
                # Two devices measuring one day are one day, not two: a sum across
                # them would count the same steps twice. One device's day stands.
                daily[mdate] = max(devices.values(), key=sum)
            else:
                daily[mdate] = [value for values in devices.values() for value in values]
        return daily

    def _device_totals(metric_key, owner):
        """``{day: {device: the day's total}}`` for a metric a day adds up.

        The device is the one that holds the row's code in the patient's
        inventory (*owner*), and only an importer's row can be a device's: the
        chart's own rule (``wearable_metric_series``), so the two name the same
        device. ``_metric_daily`` tells writers apart by the spelling of the
        source value, which cannot put a device's two metrics together: Garmin
        files each under its own bare key, and a row from before #2835 carries
        its concept's code. Rows no device holds are one group, where the
        larger writer's total stands, as in ``_metric_daily``.
        """
        loinc_code = WEARABLE_FIELD_CODES[metric_key]
        lo, hi = WEARABLE_ARTIFACT_BOUNDS[metric_key]
        writers: dict[date, dict[str, dict[str, float]]] = {}
        for mdate, val, source_value, table, type_concept_id in rows_by_code.get(loinc_code, []):
            if lo <= val <= hi:
                device = (owner.get((table, source_value or ''), _UNHELD_DEVICE)
                          if type_concept_id == WEARABLE_TYPE_CONCEPT_ID else _UNHELD_DEVICE)
                totals = writers.setdefault(mdate, {}).setdefault(device, {})
                writer = _wearable_device(source_value)
                totals[writer] = totals.get(writer, 0.0) + val
        return {day: {device: max(totals.values()) for device, totals in devices.items()}
                for day, devices in writers.items()}

    # A day's total energy where no device reported one is one device's own
    # active + basal. A device's newest day is not a day yet: it was synced part
    # way through, so its energy so far is not the day's, and it is whole only
    # once the device has sent a later day (#3365). Worked out over every row,
    # before any device is chosen and before the window is cut.
    active_by_device = _device_totals('active_energy', device_owner)
    basal_by_device = _device_totals('basal_energy', device_owner)
    newest_energy_day: dict[str, date] = {}
    for by_device in (active_by_device, basal_by_device):
        for day, devices in by_device.items():
            for device in devices:
                if device not in newest_energy_day or day > newest_energy_day[device]:
                    newest_energy_day[device] = day

    def _row_device(row):
        _day, _val, source_value, table, type_concept_id = row
        return _held_by(table, source_value, type_concept_id) or _UNHELD_DEVICE

    def _devices_by_day(metric_key, ignored=frozenset()):
        """``{day: devices}`` that reported the metric, a health store not beside a connected device.
        *ignored* is ``{(day, device)}`` that do not count, for a store either."""
        lo, hi = WEARABLE_ARTIFACT_BOUNDS[metric_key]
        days: dict[date, set] = {}
        for row in rows_by_code.get(WEARABLE_FIELD_CODES[metric_key], []):
            if lo <= row[1] <= hi:
                devices = days.setdefault(row[0], set())
                if (row[0], _row_device(row)) not in ignored:
                    devices.add(_row_device(row))
        for devices in days.values():
            if devices & WEARABLE_DIRECT_DEVICE_VOCABULARIES:
                devices -= WEARABLE_HEALTH_STORE_VOCABULARIES
        return days

    # A night too short to be one (``WEARABLE_MIN_NIGHT_HOURS``): that device's
    # sleep figures of the day are not read.
    lo, hi = WEARABLE_ARTIFACT_BOUNDS['sleep_duration']
    short_nights = {
        (row[0], _row_device(row))
        for row in rows_by_code.get(WEARABLE_FIELD_CODES['sleep_duration'], [])
        if lo <= row[1] <= hi and row[1] < WEARABLE_MIN_NIGHT_HOURS.get(_row_device(row), 0)}

    # Sleep and energy: one device a day for the whole group (#3388's stores
    # have already given way), in ``WEARABLE_DEVICE_PRIORITY`` order. The other
    # devices' rows of that group and day are not read below.
    chosen_by_headline: dict[str, dict[date, set]] = {}
    for group, headline in ((WEARABLE_SLEEP_GROUP, 'sleep_duration'),
                            (WEARABLE_ENERGY_GROUP, 'total_energy')):
        ignored = short_nights if headline == 'sleep_duration' else frozenset()
        reported = {metric: _devices_by_day(metric, ignored) for metric in group}
        chosen = chosen_by_headline[headline] = {}
        for day in set().union(*reported.values()):
            present = set().union(*(days.get(day, set()) for days in reported.values()))
            complete = set(reported[headline].get(day, set()))
            if headline == 'total_energy':
                complete |= {
                    device for device in
                    reported['active_energy'].get(day, set()) & reported['basal_energy'].get(day, set())
                    if day != newest_energy_day.get(device)}
            chosen[day] = preferred_wearable_devices(present, complete)
        for metric in group:
            code = WEARABLE_FIELD_CODES[metric]
            if code in rows_by_code:
                rows_by_code[code] = [
                    row for row in rows_by_code[code]
                    if row[0] not in chosen or _row_device(row) in chosen[row[0]]]

    steps_daily = _metric_daily('steps')
    active_daily = _metric_daily('active_minutes')
    rhr_daily = _metric_daily('resting_hr')
    # SDNN and RMSSD are separate metrics with separate concepts — they must
    # never be merged into one summary. See #438.
    hrv_sdnn_daily = _metric_daily('hrv_sdnn')
    hrv_rmssd_daily = _metric_daily('hrv_rmssd')
    spo2_daily = _metric_daily('spo2')
    rr_daily = _metric_daily('respiratory_rate')
    vo2_daily = _metric_daily('vo2_max')
    distance_daily = _metric_daily('distance')
    walk_speed_daily = _metric_daily('walking_speed')
    walk_step_len_daily = _metric_daily('walking_step_length')
    walk_dbl_sup_daily = _metric_daily('walking_double_support_pct')
    walk_hr_daily = _metric_daily('walking_hr_avg')
    flights_daily = _metric_daily('flights_climbed')
    active_energy_daily = _metric_daily('active_energy')
    basal_energy_daily = _metric_daily('basal_energy')
    body_mass_daily = _metric_daily('body_mass')
    # The LOINC-coded metrics a device can add beyond the ones above (sleep
    # stages, daily heart-rate range, sedentary time, scale and cuff readings),
    # each one 30-day field: a day's sum or mean, then the mean over the days.
    extra_daily = {metric: _metric_daily(metric) for metric in _EXTRA_WEARABLE_FIELDS}

    def _connected_only(devices):
        """A day's devices without the health stores, where a connected device has the day (#3388)."""
        if devices.keys() & WEARABLE_DIRECT_DEVICE_VOCABULARIES:
            return {device: total for device, total in devices.items()
                    if device not in WEARABLE_HEALTH_STORE_VOCABULARIES}
        return devices

    # A device's newest day is taken from every row it has (above); the health
    # store's halves then give way, each on the days a connected device has it.
    derived_energy = {}
    for day in active_by_device.keys() & basal_by_device.keys():
        active, basal = _connected_only(active_by_device[day]), _connected_only(basal_by_device[day])
        paired = [active[device] + basal[device]
                  for device in active.keys() & basal.keys() & chosen_by_headline['total_energy'].get(day, set())
                  if day != newest_energy_day[device]]
        if paired:
            derived_energy[day] = max(paired)

    # Sleep needs no special-casing now that observation rows are merged above.
    sleep_daily = _metric_daily('sleep_duration')

    all_valid_days = sorted(
        steps_daily.keys() | active_daily.keys()
        | rhr_daily.keys() | hrv_sdnn_daily.keys() | hrv_rmssd_daily.keys()
        | spo2_daily.keys() | rr_daily.keys()
        | sleep_daily.keys() | vo2_daily.keys()
        | distance_daily.keys() | walk_speed_daily.keys()
        | walk_step_len_daily.keys() | walk_dbl_sup_daily.keys()
        | walk_hr_daily.keys() | flights_daily.keys()
        | active_energy_daily.keys() | basal_energy_daily.keys()
        | body_mass_daily.keys()
        | set().union(*(d.keys() for d in extra_daily.values()))
    )
    if not all_valid_days:
        return data

    def _window_valid_day_count(anchor_date):
        start = anchor_date - timedelta(days=29)
        return sum(start <= day <= anchor_date for day in all_valid_days)

    anchor_date = None
    for candidate in reversed(all_valid_days):
        if _window_valid_day_count(candidate) >= WEARABLE_MIN_VALID_DAYS:
            anchor_date = candidate
            break
    if anchor_date is None:
        anchor_date = all_valid_days[-1]

    window_start = anchor_date - timedelta(days=29)
    window_end = anchor_date
    data['wearable_last_sync_at'] = timezone.make_aware(
        timezone.datetime.combine(anchor_date, timezone.datetime.min.time())
    )

    def _within_window(daily_map):
        return {
            day: values
            for day, values in daily_map.items()
            if window_start <= day <= window_end
        }

    steps_daily = _within_window(steps_daily)
    active_daily = _within_window(active_daily)
    rhr_daily = _within_window(rhr_daily)
    hrv_sdnn_daily = _within_window(hrv_sdnn_daily)
    hrv_rmssd_daily = _within_window(hrv_rmssd_daily)
    spo2_daily = _within_window(spo2_daily)
    rr_daily = _within_window(rr_daily)
    sleep_daily = _within_window(sleep_daily)
    vo2_daily = _within_window(vo2_daily)
    distance_daily = _within_window(distance_daily)
    walk_speed_daily = _within_window(walk_speed_daily)
    walk_step_len_daily = _within_window(walk_step_len_daily)
    walk_dbl_sup_daily = _within_window(walk_dbl_sup_daily)
    walk_hr_daily = _within_window(walk_hr_daily)
    flights_daily = _within_window(flights_daily)
    active_energy_daily = _within_window(active_energy_daily)
    basal_energy_daily = _within_window(basal_energy_daily)
    body_mass_daily = _within_window(body_mass_daily)
    extra_daily = {metric: _within_window(daily) for metric, daily in extra_daily.items()}

    steps_totals = {d: sum(vs) for d, vs in steps_daily.items()}
    active_totals = {d: sum(vs) for d, vs in active_daily.items()}
    sleep_nightly = {d: sum(vs) for d, vs in sleep_daily.items()}

    # ---- Coverage ratio (union of all wearable metric days) ----------
    all_valid_days = (
        steps_totals.keys() | active_totals.keys()
        | rhr_daily.keys() | hrv_sdnn_daily.keys() | hrv_rmssd_daily.keys()
        | spo2_daily.keys() | rr_daily.keys()
        | sleep_nightly.keys() | vo2_daily.keys()
        | distance_daily.keys() | walk_speed_daily.keys()
        | walk_step_len_daily.keys() | walk_dbl_sup_daily.keys()
        | walk_hr_daily.keys() | flights_daily.keys()
        | active_energy_daily.keys() | basal_energy_daily.keys()
        | body_mass_daily.keys()
        | set().union(*(d.keys() for d in extra_daily.values()))
    )
    coverage = round(len(all_valid_days) / 30.0, 2)
    data['wearable_coverage_ratio_30d'] = coverage

    # ---- Median daily steps ------------------------------------------
    if steps_totals:
        data['median_daily_steps_30d'] = int(statistics.median(steps_totals.values()))

    # ---- Active minutes ----------------------------------------------
    if active_totals:
        data['active_minutes_per_day_30d'] = round(
            statistics.mean(active_totals.values()), 1
        )

    # ---- Activity trend (steps, first vs second half of window) ------
    # Default to insufficient_data; overwrite only when both halves have enough days.
    data['activity_trend_30d'] = 'insufficient_data'
    if steps_totals:
        mid = window_start + timedelta(days=15)
        first_half  = [v for d, v in steps_totals.items() if d < mid]
        second_half = [v for d, v in steps_totals.items() if d >= mid]
        if len(first_half) >= WEARABLE_MIN_VALID_DAYS and len(second_half) >= WEARABLE_MIN_VALID_DAYS:
            mean_first  = statistics.mean(first_half)
            mean_second = statistics.mean(second_half)
            if mean_first > 0:
                pct_change = (mean_second - mean_first) / mean_first * 100
            else:
                pct_change = 0.0
            if pct_change >= WEARABLE_TREND_IMPROVING_PCT:
                data['activity_trend_30d'] = 'improving'
            elif pct_change <= WEARABLE_TREND_DECLINING_PCT:
                data['activity_trend_30d'] = 'declining'
            else:
                data['activity_trend_30d'] = 'stable'

    # ---- Resting heart rate ------------------------------------------
    rhr_means = {d: statistics.mean(vs) for d, vs in rhr_daily.items()}
    if rhr_means:
        data['resting_heart_rate_avg_30d'] = int(round(statistics.mean(rhr_means.values())))

    # ---- HRV SDNN ----------------------------------------------------
    hrv_sdnn_means = {d: statistics.mean(vs) for d, vs in hrv_sdnn_daily.items()}
    if hrv_sdnn_means:
        data['hrv_sdnn_avg_30d'] = round(statistics.mean(hrv_sdnn_means.values()), 1)

    # ---- HRV RMSSD ---------------------------------------------------
    # Kept separate from SDNN deliberately: they are different statistics and
    # averaging them together would produce a number that is neither (#438).
    hrv_rmssd_means = {d: statistics.mean(vs) for d, vs in hrv_rmssd_daily.items()}
    if hrv_rmssd_means:
        data['hrv_rmssd_avg_30d'] = round(statistics.mean(hrv_rmssd_means.values()), 1)

    # ---- SpO2 minimum (single low reading is clinically significant) -
    all_spo2 = [v for vs in spo2_daily.values() for v in vs]
    if all_spo2:
        data['oxygen_saturation_min_30d'] = round(min(all_spo2), 2)

    # ---- SpO2 average (baseline oxygen saturation tracking) ----------
    spo2_means = {d: statistics.mean(vs) for d, vs in spo2_daily.items()}
    if spo2_means:
        data['oxygen_saturation_avg_30d'] = round(statistics.mean(spo2_means.values()), 2)

    # ---- Respiratory rate -------------------------------------------
    rr_means = {d: statistics.mean(vs) for d, vs in rr_daily.items()}
    if rr_means:
        data['respiratory_rate_avg_30d'] = round(statistics.mean(rr_means.values()), 1)

    # ---- Sleep duration (from Observation) ---------------------------
    if sleep_nightly:
        data['sleep_duration_hours_avg_30d'] = round(
            statistics.mean(sleep_nightly.values()), 1
        )

    # ---- VO2 Max -----------------------------------------------------
    vo2_means = {d: statistics.mean(vs) for d, vs in vo2_daily.items()}
    if vo2_means:
        data['vo2_max_avg_30d'] = round(statistics.mean(vo2_means.values()), 1)

    # ---- Distance (sum-per-day metrics) --------------------------------
    distance_totals = {d: sum(vs) for d, vs in distance_daily.items()}
    if distance_totals:
        data['distance_km_per_day_30d'] = round(statistics.mean(distance_totals.values()), 2)

    # ---- Walking speed --------------------------------------------------
    ws_means = {d: statistics.mean(vs) for d, vs in walk_speed_daily.items()}
    if ws_means:
        data['walking_speed_avg_30d'] = round(statistics.mean(ws_means.values()), 2)

    # ---- Walking step length --------------------------------------------
    wsl_means = {d: statistics.mean(vs) for d, vs in walk_step_len_daily.items()}
    if wsl_means:
        data['walking_step_length_avg_30d'] = round(statistics.mean(wsl_means.values()), 1)

    # ---- Walking double support % ---------------------------------------
    wds_means = {d: statistics.mean(vs) for d, vs in walk_dbl_sup_daily.items()}
    if wds_means:
        data['walking_double_support_pct_avg_30d'] = round(statistics.mean(wds_means.values()), 2)

    # ---- Walking heart rate ---------------------------------------------
    whr_means = {d: statistics.mean(vs) for d, vs in walk_hr_daily.items()}
    if whr_means:
        data['walking_hr_avg_30d'] = int(round(statistics.mean(whr_means.values())))

    # ---- Flights climbed (sum-per-day) ----------------------------------
    flights_totals = {d: sum(vs) for d, vs in flights_daily.items()}
    if flights_totals:
        data['flights_climbed_per_day_30d'] = round(statistics.mean(flights_totals.values()), 1)

    # ---- Active energy (sum-per-day) ------------------------------------
    ae_totals = {d: sum(vs) for d, vs in active_energy_daily.items()}
    if ae_totals:
        data['active_energy_per_day_30d'] = round(statistics.mean(ae_totals.values()), 1)

    # ---- Basal energy (sum-per-day) -------------------------------------
    be_totals = {d: sum(vs) for d, vs in basal_energy_daily.items()}
    if be_totals:
        data['basal_energy_per_day_30d'] = round(statistics.mean(be_totals.values()), 1)

    # ---- Body mass ------------------------------------------------------
    bm_means = {d: statistics.mean(vs) for d, vs in body_mass_daily.items()}
    if bm_means:
        data['body_mass_avg_30d'] = round(statistics.mean(bm_means.values()), 1)

    # ---- Total energy: a device's own figure, else active + basal --------
    # Only Oura and WHOOP report a day's total. Every other source reports active
    # and basal energy, so a day on which one device has both, and no total was
    # reported, is that device's sum (``derived_energy`` above; not the device's
    # newest day, which is still in progress).
    total_daily = extra_daily['total_energy']
    for day, total in derived_energy.items():
        if window_start <= day <= window_end and day not in total_daily:
            total_daily[day] = [total]

    # ---- The other LOINC-coded metrics ----------------------------------
    for metric, (field, summed, places) in _EXTRA_WEARABLE_FIELDS.items():
        per_day = [sum(vs) if summed else statistics.mean(vs) for vs in extra_daily[metric].values()]
        if per_day:
            # ``or 0.0``: a mean that rounds to nothing from below is 0, not -0.0.
            data[field] = round(statistics.mean(per_day), places) or 0.0

    return data


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# metric key -> (30-day PatientRecord field, summed within a day (else the mean
# of the day's readings), decimal places). The metrics here read the same way:
# one concept each, a value per day, the mean over the window's days.
_PHONE_SLEEP_STAGES = ('sleep_deep_duration', 'sleep_light_duration', 'sleep_rem_duration')


# metric key -> (30-day PatientRecord field, summed within a day (else the mean
# of the day's readings), decimal places). The metrics here read the same way:
# one concept each, a value per day, the mean over the window's days.
_EXTRA_WEARABLE_FIELDS = {
    'sleep_deep_duration': ('deep_sleep_hours_avg_30d', True, 1),
    'sleep_light_duration': ('light_sleep_hours_avg_30d', True, 1),
    'sleep_rem_duration': ('rem_sleep_hours_avg_30d', True, 1),
    'sleep_awake': ('awake_hours_avg_30d', True, 1),
    'hr_24h_mean': ('heart_rate_mean_avg_30d', False, 1),
    'hr_24h_max': ('heart_rate_max_avg_30d', False, 1),
    'hr_24h_min': ('heart_rate_min_avg_30d', False, 1),
    'sedentary_time': ('sedentary_hours_per_day_30d', True, 1),
    'body_bmi': ('body_bmi_avg_30d', False, 1),
    'body_fat_pct': ('body_fat_pct_avg_30d', False, 1),
    'bp_systolic': ('systolic_bp_avg_30d', False, 1),
    'bp_diastolic': ('diastolic_bp_avg_30d', False, 1),
    'sleep_time_in_bed': ('time_in_bed_hours_avg_30d', True, 1),
    'body_water_pct': ('body_water_pct_avg_30d', False, 1),
    'body_muscle_mass': ('muscle_mass_kg_avg_30d', False, 1),
    'body_bone_mass': ('bone_mass_kg_avg_30d', False, 1),
    'workout_minutes': ('workout_minutes_per_day_30d', True, 1),
    'sleep_efficiency': ('sleep_efficiency_pct_avg_30d', False, 1),
    'total_energy': ('total_energy_per_day_30d', True, 0),
    # A difference from the wearer's baseline: small, and negative as often as not.
    'skin_temperature_deviation': ('skin_temp_deviation_avg_30d', False, 2),
}


# The metrics a day adds up (as opposed to averaging). When several devices
# report one of them for the same day only one device's total counts.
_SUMMED_WEARABLE_METRICS = frozenset({
    'steps', 'active_minutes', 'sleep_duration', 'distance', 'flights_climbed',
    'active_energy', 'basal_energy',
}) | frozenset(m for m, (_f, summed, _p) in _EXTRA_WEARABLE_FIELDS.items() if summed)


def _wearable_device(source_value) -> str:
    """Which device wrote a wearable row, from the source value it is filed under:
    Oura's carry ``oura_``, WHOOP's ``whoop_``, an Apple Watch's ``watch_``, HealthKit's ``HK``,
    Health Connect's are a record type (``StepsRecord``, or one with a suffix:
    ``SleepSessionRecord#rem``), and Garmin's are the bare metric keys, so a source value is its
    own device."""
    value = source_value or ''
    if value.startswith('oura_'):
        return 'oura'
    if value.startswith('whoop_'):
        return 'whoop'
    if value.startswith('watch_'):
        return 'watch'
    if value.startswith('HK'):
        return 'apple'
    if value.partition('#')[0].endswith('Record'):
        return 'android'
    return value


# The rows of a metric no device holds in the patient's inventory, as one group.
_UNHELD_DEVICE = 'other'


def _compute_lymphocyte_doubling_time(alc_points):
    """Estimate lymphocyte doubling time (months) from serial ALC measurements."""
    if len(alc_points) < 2:
        return None
    first_date, first_alc = alc_points[0]
    last_date, last_alc = alc_points[-1]
    if float(last_alc) <= float(first_alc) or float(first_alc) <= 0:
        return None
    days = (last_date - first_date).days
    if days <= 0:
        return None
    months = days / 30.44
    ldt = months * math.log(2) / math.log(float(last_alc) / float(first_alc))
    return max(1, int(round(ldt)))


# ---------------------------------------------------------------------------
# Language skills (#808)
# ---------------------------------------------------------------------------

class LanguageSkillError(ValueError):
    """A language-skills payload the caller must fix."""


def sync_language_columns(person, patient_info=None):
    """Re-derive the eight flattened language columns and the display string.

    A language edit writes PersonLanguageSkill rows, not PatientRecord columns,
    and the flattened columns are what the trial matcher reads. Without this
    the rows are correct and the record still says "not asked" until the next
    full derivation, which is a silently stale answer in the direction that
    loses a patient's own fact.
    """
    rows = list(person.language_skills.select_related('language_concept').all())
    summary = person.get_language_skills_summary(rows)
    values = _flatten_language_capabilities(
        person.get_language_capabilities_by_code(rows))
    values['languages_skills'] = (
        format_language_skills(summary) if summary else None
    )
    if patient_info is None:
        patient_info = PatientRecord.objects.get(person=person)
    for field, value in values.items():
        setattr(patient_info, field, value)
    patient_info.save(update_fields=[*values, 'updated_at'])
    return patient_info


def set_language_skills(person, skills_by_alias):
    """Replace a person's capabilities for each language named.

    ``skills_by_alias`` maps an alias in LANGUAGE_ALIASES to the list of
    capabilities the person has in it. Replace, not merge: the listed
    capabilities become exactly what is stored for that language.

    A language absent from the payload is left alone. That is what keeps "not
    asked" distinguishable from "asked and has none" for the *other* language --
    a caller setting English must not silently assert something about Spanish.

    An empty list clears the language back to unknown rather than recording that
    the person has no capability in it. The data model has no way to say the
    second: capability lives in the presence of a row, so no rows means no
    answer, and the flattened columns derive NULL either way. Storing a sentinel
    row to carry the difference would put a value in language_concept that is
    not a language.

    Returns the number of rows created and removed. Raises LanguageSkillError
    for an unknown alias, an unknown capability, or a missing language concept.
    """
    unknown_aliases = [a for a in skills_by_alias if a not in LANGUAGE_ALIASES]
    if unknown_aliases:
        raise LanguageSkillError(
            f"unknown language {unknown_aliases[0]!r}; expected one of "
            f"{sorted(LANGUAGE_ALIASES)}")

    return set_language_skills_by_code(
        person,
        {LANGUAGE_ALIASES[alias]: capabilities
         for alias, capabilities in skills_by_alias.items()},
        labels={LANGUAGE_ALIASES[alias]: alias for alias in skills_by_alias},
    )


def set_language_skills_by_code(person, skills_by_code, labels=None):
    """Replace a person's capabilities, addressing each language by SNOMED code.

    The general form. set_language_skills is the two-language alias wrapper the
    API uses; management commands and anything reaching the other 876 SNOMED
    languages come through here.

    ``labels`` optionally maps a code to a friendlier name for error messages,
    so the API can say "english" where the CLI says the code.

    Atomic, and deliberately so: replacing a language is a delete followed by a
    create, and a payload naming two languages used to write the first before
    rejecting the second. The caller got a 400 describing a write that had
    half-happened, and a failure between the delete and the create left
    capabilities removed and not restored.
    """
    from django.db import transaction

    from omop_core.models import Concept, PersonLanguageSkill, SKILL_LEVEL_CHOICES

    labels = labels or {}
    valid_capabilities = {value for value, _label in SKILL_LEVEL_CHOICES}
    created = removed = 0

    with transaction.atomic():
        for concept_code, capabilities in skills_by_code.items():
            label = labels.get(concept_code, concept_code)

            if not isinstance(capabilities, (list, tuple)):
                raise LanguageSkillError(
                    f"{label}: expected a list of capabilities, got "
                    f"{type(capabilities).__name__}")

            unknown = [c for c in capabilities if c not in valid_capabilities]
            if unknown:
                raise LanguageSkillError(
                    f"{label}: unknown capabilities {unknown}; expected any of "
                    f"{sorted(valid_capabilities)}")

            # By (vocabulary_id, concept_code) and constrained to the Language
            # domain. Never by concept_name: docs/vocabularies.md:216, and the
            # defect this replaces (#812) matched names across every loaded
            # vocabulary, so "English" could resolve to anything so named.
            concept = Concept.objects.filter(
                vocabulary_id='SNOMED', concept_code=concept_code,
                domain_id='Language',
            ).first()
            if concept is None:
                # SNOMED loads separately from migrations. Refusing beats writing
                # the row against a concept that is not there.
                raise LanguageSkillError(
                    f"{label}: SNOMED concept {concept_code} is not a loaded "
                    f"Language-domain concept, so it cannot be recorded")

            wanted = set(capabilities)
            existing = {
                row.skill_level: row
                for row in PersonLanguageSkill.objects.filter(
                    person=person, language_concept=concept)
            }

            for capability in sorted(set(existing) - wanted):
                existing[capability].delete()
                removed += 1
            for capability in sorted(wanted - set(existing)):
                # Not bulk_create: save() resolves skill_concept and makes the
                # person's first language their primary one, and bulk_create runs
                # neither.
                PersonLanguageSkill.objects.create(
                    person=person, language_concept=concept, skill_level=capability)
                created += 1

    return created, removed
