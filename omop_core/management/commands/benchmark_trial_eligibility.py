"""
Management command: benchmark_trial_eligibility

Benchmarks a 20-criterion trial eligibility pull from raw OMOP tables versus
the same 20 fields materialized on PatientRecord.

This is narrower than benchmark_patient_record.py: it does not re-derive the
full PatientRecord projection. Instead it measures the query shape that trial
matching cares about most:

    raw OMOP tables -> one patient eligibility row
    PatientRecord    -> the same row from a flat projection

Both paths return the same 20 named fields. The raw path applies the
derivation's rules for age (from the full date of birth), disease (the shared
disease-title rule), stage (R-ISS before the overall stage group, so a myeloma
patient's stage is the one the projection holds; the two extra subqueries run
for every patient, also in a cohort with no R-ISS) blood counts (only with
a readable unit), the labs PROMOP keeps as a reported pair (hemoglobin,
creatinine, calcium, bilirubin and albumin) and creatinine clearance, each
converted from its stored unit. It takes the newest row of a code as stored, where the
derivation skips a blank row or one entered in error; it is not a
second implementation of the whole derivation, so the command does not assume
the two agree: it reports, per field, how many patients each path returned a
value for and how many values agree.

The JSON written by --output lists the cohort's person ids and, for a field
whose values differ, up to three example pairs of values. Keep it to
synthetic cohorts.

The two paths are timed interleaved: each pass visits the patients in a new
random order, and for each patient a coin decides which path runs first, so
neither path owns the warm half of the run. ``--order sequential`` restores
the older "all of one path, then all of the other" order for comparison.

Usage:
    python manage.py benchmark_trial_eligibility --org-slugs synthea-mm --limit 10
    python manage.py benchmark_trial_eligibility --person-ids 123,456
    python manage.py benchmark_trial_eligibility --repeat 5 --output results.json
"""
import json
import os
import platform
import random
import re
import statistics
import subprocess
import sys
import time
from datetime import date, datetime, timezone
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from types import SimpleNamespace

import django
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.models import (
    BigIntegerField,
    Case,
    CharField,
    DecimalField,
    F,
    Func,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Cast, Coalesce, JSONObject, Lower, NullIf

from omop_core.models import (
    PERSON_YEAR_PLACEHOLDERS,
    ConditionOccurrence,
    Measurement,
    Observation,
    PatientRecord,
    Person,
)
from omop_core.services.chemistry_units import (
    PAIRS as CHEMISTRY_PAIRS,
    canonical_from_pair as chemistry_canonical_from_pair,
    canonical_in_range as chemistry_canonical_in_range,
    normalize_unit as normalize_chemistry_unit,
)
from omop_core.services.canonical_units import value_in_source_unit
from omop_core.services.clinical_units import blood_count_to_canonical, count_unit, wbc_to_canonical
from omop_core.services.creatinine_units import (
    DEFAULT_UNIT as CREATININE_DEFAULT_UNIT,
    canonical_from_pair as creatinine_canonical_from_pair,
    canonical_in_range as creatinine_canonical_in_range,
    normalize_unit as normalize_creatinine_unit,
)
from omop_core.services.hemoglobin_units import (
    canonical_from_pair as hemoglobin_canonical_from_pair,
    canonical_in_range as hemoglobin_canonical_in_range,
    imported_pair as hemoglobin_imported_pair,
)
from omop_core.services.patient_record_service import (
    STAGE_BOOLEAN_ANSWERS,
    _LOINC_CODE_RE,
    _clearance_canonical,
    _operator_is_bounded,
    _resolve_hemoglobin_unit,
    _resolve_reported_unit,
    resolve_lab_code_fields,
)
from omop_core.services.stage_labels import normalise_stage_label


TRIAL_ELIGIBILITY_FIELDS = [
    'patient_age',
    'gender',
    'disease',
    'stage',
    'ecog_performance_status',
    'karnofsky_performance_score',
    'hemoglobin_g_dl',
    'platelet_count_thousand_per_ul',
    'anc_thousand_per_ul',
    'wbc_count_thousand_per_ul',
    'serum_creatinine_mg_dl',
    'creatinine_clearance_ml_min',
    'serum_calcium_mg_dl',
    'bilirubin_total_mg_dl',
    'ast_u_l',
    'alt_u_l',
    'albumin_g_dl',
    'her2_status',
    'estrogen_receptor_status',
    'progesterone_receptor_status',
]

_CANCER_TERMS = (
    'cancer', 'neoplasm', 'malignant', 'lymphoma', 'leukemia', 'myeloma',
    'carcinoma', 'sarcoma', 'tumor',
)


def _cancer_condition_filter():
    """A cancer by its concept name, or by its source text when the concept is
    not loaded here (an import into an instance without the vocabulary stores
    the row at concept 0 and keeps the source text)."""
    condition = Q()
    for term in _CANCER_TERMS:
        condition |= Q(condition_concept__concept_name__icontains=term)
        condition |= Q(condition_source_value__icontains=term)
    return condition


# Overall stage: LOINC 21908-9, and for myeloma the R-ISS stage, which has no
# LOINC code (patient_record_service.R_ISS_STAGE_CODE).
_STAGE_GROUP, _R_ISS_STAGE = '21908-9', 'hko:r-iss-stage'

# Measurement.value_as_number as the table holds it.
_RAW_NUMBER = DecimalField(max_digits=15, decimal_places=5)


def _stats(samples_sec):
    if not samples_sec:
        return {}
    ordered = sorted(samples_sec)
    p95_index = max(0, int(len(ordered) * 0.95) - 1)
    return {
        'n': len(ordered),
        'mean_ms': round(statistics.mean(ordered) * 1000, 3),
        'median_ms': round(statistics.median(ordered) * 1000, 3),
        'p95_ms': round(ordered[p95_index] * 1000, 3),
        'min_ms': round(ordered[0] * 1000, 3),
        'max_ms': round(ordered[-1] * 1000, 3),
    }


def _cohort_person_ids(org_slugs, person_ids_arg, limit):
    if person_ids_arg:
        return [int(x) for x in person_ids_arg.split(',') if x.strip()]

    qs = (
        PatientRecord.objects
        .filter(organization__slug__in=org_slugs)
        .order_by('person_id')
        .values_list('person_id', flat=True)
    )
    return list(qs[:limit]) if limit else list(qs)


def _effective_code():
    """The row's named code, with `_measurement_code`'s precedence.

    A LOINC-shaped concept code wins; otherwise the source value, else the
    concept code. Matching either column read a row whose concept names a
    different analyte through its source value (#2475/#2708).
    """
    return Case(
        When(measurement_concept__concept_code__regex=_LOINC_CODE_PATTERN,
             then=F('measurement_concept__concept_code')),
        default=Coalesce(
            NullIf(F('measurement_source_value'), Value('')),
            F('measurement_concept__concept_code')),
        output_field=CharField(),
    )


def _non_empty(field):
    return Q(**{f'{field}__isnull': False}) & ~Q(**{field: ''})


#: The characters ``str.strip()`` removes, spelled out: what PostgreSQL's
#: ``\s`` matches depends on the database's ctype, and under en_US.utf8 it
#: leaves NBSP, NEL and U+001C-U+001F (#2720 review). None of these is special
#: inside a bracket expression. Every ``str.isspace`` character is below U+3001.
PYTHON_WHITESPACE = ''.join(c for c in map(chr, range(0x3001)) if c.isspace())
_STRIP_PATTERN = f'^[{PYTHON_WHITESPACE}]+|[{PYTHON_WHITESPACE}]+$'


def _python_strip(expression):
    """``str.strip()`` in SQL, independent of the database locale."""
    return Func(expression, Value(_STRIP_PATTERN), Value(''), Value('g'),
                function='REGEXP_REPLACE', output_field=CharField())


def _stage_row_text():
    """`_stage_row_value`'s answer for one row, in SQL.

    The first non-empty of the string, the answer concept's name and the
    number truncated to an integer, then stripped. The field is chosen before
    the row is judged, so a whitespace-only string rejects the row even when an
    answer concept is present, as in the extractor. ``value_source_value`` is
    not an answer there, so it is not one here.
    """
    chosen = Case(
        When(_non_empty('value_as_string'), then=F('value_as_string')),
        When(_non_empty('value_as_concept__concept_name'),
             then=F('value_as_concept__concept_name')),
        When(value_as_number__isnull=False, then=Cast(
            Cast(Func(F('value_as_number'), function='TRUNC'), BigIntegerField()),
            CharField())),
        output_field=CharField(),
    )
    return _python_strip(chosen)


_STAGE_TABLES = {
    Measurement: ('measurement_concept__concept_code', 'measurement_source_value',
                  '-measurement_date', '-measurement_id'),
    Observation: ('observation_concept__concept_code', 'observation_source_value',
                  '-observation_date', '-observation_id'),
}


def _stage_subquery(model, code):
    """The stage `_stage_value` reads from one table for one code.

    The extractor walks the concept-coded rows, newest first, before the
    source-only rows, and stops at the first row with a usable answer: one
    that is not empty and not a boolean RECIST result (#2720 review). Its
    snapshot holds neither entered-in-error nor provisional rows.

    Not mirrored (#2708): a row hidden by a later clear in the snapshot's
    cleared history still counts here.
    """
    concept, source, *ordering = _STAGE_TABLES[model]
    qs = (
        model.objects
        .filter(person=OuterRef('pk'), is_erroneous=False, confidence__isnull=True)
        .filter(Q(**{concept: code}) | Q(**{source: code}))
        .annotate(
            _concept_match=Case(When(**{concept: code}, then=Value(0)), default=Value(1)),
            stage_text=_stage_row_text(),
        )
        .annotate(_stage_key=Lower('stage_text'))
        .filter(stage_text__gt='')
        .exclude(_stage_key__in=sorted(STAGE_BOOLEAN_ANSWERS))
        .order_by('_concept_match', *ordering)
        .values('stage_text')[:1]
    )
    return Subquery(qs, output_field=CharField())


def _stage_expression():
    """`_get_staging_data`'s coded overall stage: R-ISS before ISS, and within
    each code Measurement before Observation.

    Not mirrored (#2708): the extractor's uncoded fallbacks (a FHIR
    Condition.stage assertion, the sample-patient stage) when no coded row
    answers.
    """
    return Coalesce(*(
        _stage_subquery(model, code)
        for code in ('hko:r-iss-stage', '21908-9')
        for model in (Measurement, Observation)
    ))


def _receptor_answer_subquery(concept_code):
    """The answer `_receptor_status` reads off `_latest_coded`'s row.

    The row is the newest real Measurement that names the receptor by its
    concept code or its source value. The newest row wins even when it holds
    no answer, as in the extractor. Its answer is the concept name, then the
    string, then the source value, each skipped when empty (#2720 review).
    """
    qs = (
        Measurement.objects
        .filter(Q(measurement_concept__concept_code=concept_code)
                | Q(measurement_source_value=concept_code),
                person=OuterRef('pk'), is_erroneous=False, confidence__isnull=True)
        .order_by('-measurement_date', '-measurement_id')
        .annotate(raw_text=Coalesce(
            NullIf(F('value_as_concept__concept_name'), Value('')),
            NullIf(F('value_as_string'), Value('')),
            NullIf(F('value_source_value'), Value('')),
            output_field=CharField(),
        ))
        .values('raw_text')[:1]
    )
    return Subquery(qs, output_field=CharField())


def _latest_measurement_number_subquery(concept_codes, output_field):
    qs = (
        Measurement.objects
        .filter(person=OuterRef('pk'), is_erroneous=False)
        .annotate(effective_code=_effective_code())
        .filter(effective_code__in=concept_codes)
        .exclude(value_as_number__isnull=True)
        .order_by('-measurement_date', '-measurement_id')
        .values('value_as_number')[:1]
    )
    return Subquery(qs, output_field=output_field)


def _latest_blood_count_subquery(concept_codes):
    """Keep the source unit alongside the newest count, including unknowns.

    The selection follows the derivation's blood-count projection, which takes
    the newest row across every code routed to the field and converts its unit.
    WBC keeps its single code: its derivation path converts ``6690-2`` only.
    """
    return _latest_measurement_pair_subquery(concept_codes)


#: A code that names the row's measurement, as ``_measurement_code`` decides it:
#: a LOINC-shaped concept code wins over the source value, so a row that carries
#: a different LOINC concept is not read through a LOINC-shaped source value.
#: The derivation's own pattern, so the two dialects cannot drift.
_LOINC_CODE_PATTERN = _LOINC_CODE_RE.pattern


def _codes_for(code_fields, field):
    """The LOINC codes the derivation routes to *field*.

    The curation tables are the authority (#1796): reading the benchmark's own
    hardcoded list would miss an alias a curator approved, and a row whose
    concept is that alias would silently drop out of the benchmark while the
    derivation still reads it (#2475).

    Resolved once per run without measurements, so the derivation's
    "no LOINC lab on this person means no curation" fallback is approximated
    here; #2708 tracks it.
    """
    return tuple(sorted(
        code for code, (target, _cast) in code_fields.items() if target == field))


def _latest_measurement_pair_subquery(concept_codes):
    """The newest measurement with its value, source unit and UCUM unit.

    The derivation reads a value in its canonical unit, so a benchmark that
    compared the raw ``value_as_number`` would report 221 umol/L creatinine as
    221 mg/dL (#2438 class). The payload carries the unit to convert with.

    The row is selected by its effective code, the same precedence
    ``_measurement_code`` uses: a LOINC-shaped concept code names the
    measurement, and only a concept that is not LOINC-shaped defers to the
    source value. Matching either column, as this query did before #2475, read a
    row through a source value that names a different analyte. The payload keeps
    both identifiers: a molar code in either one has no default unit (#3423).
    A row that states no number still wins its day here, where the derivation
    prefers a usable result of the same day.

    The number builders use the same effective code. The text fields follow
    their own extractors instead: stage reads concept or source value, the
    receptors read the concept code only. This does not make the benchmark row
    equal the derived record; the module docstring lists what still differs
    (#2708).
    """
    return Subquery(
        Measurement.objects.filter(person=OuterRef('pk'), is_erroneous=False)
        .annotate(effective_code=_effective_code())
        .filter(effective_code__in=concept_codes)
        .exclude(value_as_number__isnull=True)
        .order_by('-measurement_date', '-measurement_id').annotate(
            measurement_payload=JSONObject(
                value='value_as_number',
                unit='unit_source_value',
                ucum=Case(When(unit_concept__vocabulary_id='UCUM', then='unit_concept__concept_code')),
                concept_id='unit_concept_id',
                concept_code='unit_concept__concept_code',
                concept_vocabulary='unit_concept__vocabulary_id',
                source_value='value_source_value',
                test_concept_id='measurement_concept_id',
                test_code='measurement_concept__concept_code',
                test_source='measurement_source_value',
                text='value_as_string',
                operator_id='operator_concept_id',
                operator_code='operator_concept__concept_code',
                operator_name='operator_concept__concept_name',
            ),
        ).values('measurement_payload')[:1]
    )


def _reading(payload):
    """The measurement shape ``canonical_units`` and ``_resolve_reported_unit`` read."""
    concept_id = payload.get('concept_id')
    return SimpleNamespace(
        value_as_number=payload['value'],
        unit_source_value=payload['unit'],
        unit_concept_id=concept_id,
        unit_concept=(SimpleNamespace(
            vocabulary_id=payload.get('concept_vocabulary'),
            concept_code=payload.get('concept_code'),
        ) if concept_id is not None else None),
        value_source_value=payload.get('source_value'),
        value_as_string=payload.get('text'),
        measurement_source_value=payload.get('test_source'),
        measurement_concept_id=payload.get('test_concept_id'),
        measurement_concept=SimpleNamespace(concept_code=payload.get('test_code')),
        operator_concept=(SimpleNamespace(
            concept_id=payload['operator_id'],
            concept_code=payload.get('operator_code'),
            concept_name=payload.get('operator_name'),
        ) if payload.get('operator_id') is not None else None),
    )


def _canonical_pair(payload, resolve_unit, from_pair, in_range, reads_bounds=False):
    """A measurement payload in its canonical unit, or None (no evidence).

    Read exactly as the derivation does: first put the number back in
    ``unit_source_value``'s unit (a row converted on write holds it in
    ``unit_concept``'s, #2249), then resolve the reported unit and convert.
    A unit that cannot be proven is no evidence, not a number to guess, and so
    is a canonical the destination column cannot hold (``in_range``, the same
    predicate the derivation applies after conversion, #2475). A stated
    comparison is no evidence either, except for a field whose derivation keeps
    its number (``reads_bounds``).
    """
    if not payload:
        return None
    reading = _reading(payload)
    sent = value_in_source_unit(reading)
    if sent is None or (_operator_is_bounded(reading) and not reads_bounds):
        return None
    reading.value_as_number = sent
    _reported, code = resolve_unit(reading)
    if code is None:
        return None
    recognised, canonical = from_pair(sent, code)
    if not recognised or not in_range(canonical):
        return None
    return canonical


def _chemistry_unit_resolver(field):
    return lambda reading: _resolve_reported_unit(
        reading, lambda unit: normalize_chemistry_unit(field, unit),
        CHEMISTRY_PAIRS[field]['canonical_unit'])


def _canonical_blood_count(payload):
    """A count in thousands/µL, read the way the derivation does.

    A converted row holds the stored count in ``unit_concept``'s unit and the
    sent one in ``value_source_value``; ``count_unit`` then names the source
    unit. Without a proven sent value the count is no evidence.
    """
    if not payload:
        return None
    sent = value_in_source_unit(_reading(payload))
    if sent is None:
        return None
    return blood_count_to_canonical(sent, count_unit(payload['unit'], payload['ucum']))


def _latest_observation_number_subquery(concept_codes, output_field):
    qs = (
        Observation.objects
        .filter(person=OuterRef('pk'))
        .filter(
            Q(observation_concept__concept_code__in=concept_codes)
            | Q(observation_source_value__in=concept_codes)
        )
        .exclude(value_as_number__isnull=True)
        .order_by('-observation_date', '-observation_id')
        .values('value_as_number')[:1]
    )
    return Subquery(qs, output_field=output_field)


def _latest_observation_number_name_subquery(name_terms, output_field):
    name_filter = Q()
    for term in name_terms:
        name_filter |= Q(observation_concept__concept_name__icontains=term)

    qs = (
        Observation.objects
        .filter(person=OuterRef('pk'))
        .filter(name_filter)
        .exclude(value_as_number__isnull=True)
        .order_by('-observation_date', '-observation_id')
        .values('value_as_number')[:1]
    )
    return Subquery(qs, output_field=output_field)


def _latest_cancer_condition_subquery():
    """The newest cancer condition's concept name and source text."""
    qs = (
        ConditionOccurrence.objects
        .filter(person=OuterRef('pk'))
        .filter(_cancer_condition_filter())
        .order_by('-condition_start_date', '-condition_occurrence_id')
        .annotate(
            disease_payload=JSONObject(
                concept_name=Case(
                    When(condition_concept_id__gt=0, then='condition_concept__concept_name'),
                    output_field=CharField(),
                ),
                source_value='condition_source_value',
            ),
        )
        .values('disease_payload')[:1]
    )
    return Subquery(qs)


def _normalize_gender(raw):
    if not raw:
        return None
    value = str(raw).lower()
    if 'female' in value:
        return 'F'
    if 'male' in value and 'female' not in value:
        return 'M'
    return 'U'


def _normalize_receptor_status(raw, kind):
    from omop_core.services.receptor_status import normalize_receptor_status
    return normalize_receptor_status(raw, kind)


def _normalize_disease(payload):
    """The disease title, by the rule the projection uses (_get_disease_data).

    The source text wins when it is itself a canonical disease title; otherwise
    the concept name, else the source text, mapped to the canonical title.
    """
    from omop_core.services.patient_record_service import _CANONICAL_DISEASES, _canonicalize_disease

    if not payload:
        return None
    if isinstance(payload, str):
        payload = {'concept_name': payload, 'source_value': None}
    source = (payload.get('source_value') or '').strip()
    concept_name = (payload.get('concept_name') or '').strip()
    if source and _canonicalize_disease(source).lower() in _CANONICAL_DISEASES:
        raw = source
    else:
        raw = concept_name or source
    return _canonicalize_disease(raw) if raw else None


def _age(year, month, day, today):
    """Completed years from the birth components, as PatientRecord.save does.

    A missing month or day counts as 1; a placeholder year has no age.
    """
    if year in PERSON_YEAR_PLACEHOLDERS:
        return None
    try:
        born = date(year, month or 1, day or 1)
    except ValueError:
        born = date(year, 1, 1)
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def _canonical_wbc(payload):
    """A WBC in 10^3/uL, read from the number as sent (see `_canonical_blood_count`)."""
    if not payload or payload['value'] is None:
        return None
    sent = value_in_source_unit(_reading(payload))
    if sent is None:
        return None
    value = wbc_to_canonical(sent, count_unit(payload['unit'], payload['ucum']))
    return None if value is None else Decimal(str(value))


def _fetch_patient_record_trial_row(person_id):
    return (
        PatientRecord.objects
        .filter(person_id=person_id)
        .values(*TRIAL_ELIGIBILITY_FIELDS)
        .get()
    )


def omop_trial_queryset(code_fields=None):
    """The raw OMOP eligibility query for every person; filter it to a cohort or one person.

    ``code_fields`` is the lab routing, resolved once per run by the caller.
    """
    code_fields = code_fields or resolve_lab_code_fields()
    return (
        Person.objects
        .annotate(
            gender_raw=Coalesce('gender_concept__concept_name', 'gender_source_value'),
            disease=_latest_cancer_condition_subquery(),
            stage=_stage_expression(),
            ecog_performance_status=_latest_observation_number_name_subquery(['ecog'], IntegerField()),
            karnofsky_performance_score=_latest_observation_number_name_subquery(['karnofsky'], IntegerField()),
            hemoglobin_g_dl=_latest_measurement_pair_subquery(
                _codes_for(code_fields, 'hemoglobin_g_dl')),
            platelet_count_thousand_per_ul=_latest_blood_count_subquery(
                _codes_for(code_fields, 'platelet_count_thousand_per_ul')),
            anc_thousand_per_ul=_latest_blood_count_subquery(
                _codes_for(code_fields, 'anc_thousand_per_ul')),
            wbc_count_thousand_per_ul=_latest_blood_count_subquery(['6690-2']),
            serum_creatinine_mg_dl=_latest_measurement_pair_subquery(
                _codes_for(code_fields, 'serum_creatinine_mg_dl')),
            creatinine_clearance_ml_min=_latest_measurement_pair_subquery(
                _codes_for(code_fields, 'creatinine_clearance_ml_min')),
            serum_calcium_mg_dl=_latest_measurement_pair_subquery(
                _codes_for(code_fields, 'serum_calcium_mg_dl')),
            bilirubin_total_mg_dl=_latest_measurement_pair_subquery(
                _codes_for(code_fields, 'bilirubin_total_mg_dl')),
            # The number as stored, not cast to the projection's integer column:
            # the cast would hide what the comparison is there to show.
            ast_u_l=_latest_measurement_number_subquery(
                _codes_for(code_fields, 'ast_u_l'), _RAW_NUMBER),
            alt_u_l=_latest_measurement_number_subquery(
                _codes_for(code_fields, 'alt_u_l'), _RAW_NUMBER),
            albumin_g_dl=_latest_measurement_pair_subquery(
                _codes_for(code_fields, 'albumin_g_dl')),
            her2_raw=_receptor_answer_subquery('48676-1'),
            estrogen_receptor_raw=_receptor_answer_subquery('16112-5'),
            progesterone_receptor_raw=_receptor_answer_subquery('16113-3'),
        )
        .values(
            'person_id',
            'year_of_birth',
            'month_of_birth',
            'day_of_birth',
            'gender_raw',
            'disease',
            'stage',
            'ecog_performance_status',
            'karnofsky_performance_score',
            'hemoglobin_g_dl',
            'platelet_count_thousand_per_ul',
            'anc_thousand_per_ul',
            'wbc_count_thousand_per_ul',
            'serum_creatinine_mg_dl',
            'creatinine_clearance_ml_min',
            'serum_calcium_mg_dl',
            'bilirubin_total_mg_dl',
            'ast_u_l',
            'alt_u_l',
            'albumin_g_dl',
            'her2_raw',
            'estrogen_receptor_raw',
            'progesterone_receptor_raw',
        )
    )


def _fetch_omop_trial_row(person_id, code_fields=None):
    today = date.today()
    row = omop_trial_queryset(code_fields).filter(person_id=person_id).get()
    return {
        # The year alone is off by one for everyone whose birthday is still to
        # come this year; the projection counts completed years.
        'patient_age': _age(row['year_of_birth'], row['month_of_birth'], row['day_of_birth'], today),
        'gender': _normalize_gender(row['gender_raw']),
        'disease': _normalize_disease(row['disease']),
        'stage': normalise_stage_label(row['stage']),
        'ecog_performance_status': row['ecog_performance_status'],
        'karnofsky_performance_score': row['karnofsky_performance_score'],
        'hemoglobin_g_dl': _canonical_pair(
            row['hemoglobin_g_dl'], _resolve_hemoglobin_unit,
            lambda value, unit: hemoglobin_canonical_from_pair(
                *hemoglobin_imported_pair(value, unit)),
            hemoglobin_canonical_in_range),
        'platelet_count_thousand_per_ul': _canonical_blood_count(row['platelet_count_thousand_per_ul']),
        'anc_thousand_per_ul': _canonical_blood_count(row['anc_thousand_per_ul']),
        # Same unit rule as the other counts and as the projection: a white
        # cell count with no readable unit is not a value in 10^3/uL.
        'wbc_count_thousand_per_ul': _canonical_wbc(row['wbc_count_thousand_per_ul']),
        'serum_creatinine_mg_dl': _canonical_pair(
            row['serum_creatinine_mg_dl'],
            lambda reading: _resolve_reported_unit(
                reading, normalize_creatinine_unit, CREATININE_DEFAULT_UNIT),
            creatinine_canonical_from_pair,
            creatinine_canonical_in_range),
        'creatinine_clearance_ml_min': (
            _clearance_canonical(_reading(row['creatinine_clearance_ml_min']))
            if row['creatinine_clearance_ml_min'] else None),
        'serum_calcium_mg_dl': _canonical_pair(
            row['serum_calcium_mg_dl'],
            _chemistry_unit_resolver('serum_calcium_mg_dl'),
            lambda value, unit: chemistry_canonical_from_pair(
                'serum_calcium_mg_dl', value, unit),
            lambda value: chemistry_canonical_in_range('serum_calcium_mg_dl', value)),
        'bilirubin_total_mg_dl': _canonical_pair(
            row['bilirubin_total_mg_dl'],
            _chemistry_unit_resolver('bilirubin_total_mg_dl'),
            lambda value, unit: chemistry_canonical_from_pair(
                'bilirubin_total_mg_dl', value, unit),
            lambda value: chemistry_canonical_in_range('bilirubin_total_mg_dl', value),
            reads_bounds=True),
        'ast_u_l': row['ast_u_l'],
        'alt_u_l': row['alt_u_l'],
        'albumin_g_dl': _canonical_pair(
            row['albumin_g_dl'],
            _chemistry_unit_resolver('albumin_g_dl'),
            lambda value, unit: chemistry_canonical_from_pair(
                'albumin_g_dl', value, unit),
            lambda value: chemistry_canonical_in_range('albumin_g_dl', value)),
        'her2_status': _normalize_receptor_status(row['her2_raw'], 'her2'),
        'estrogen_receptor_status': _normalize_receptor_status(row['estrogen_receptor_raw'], 'er'),
        'progesterone_receptor_status': _normalize_receptor_status(row['progesterone_receptor_raw'], 'pr'),
    }


def _populated(value):
    return value not in (None, '', [], {})


def _count_populated_fields(row):
    return sum(1 for value in row.values() if _populated(value))


# How one field of one patient compares between the two paths.
AGREEMENT_KEYS = (
    'both_empty',            # neither path returned a value
    'projection_only',       # only PatientRecord returned one
    'raw_only',              # only the raw OMOP query returned one
    'equal',                 # both returned the same value
    'equal_at_stored_precision',  # the raw value, rounded to the column's decimals, is the stored one
    'equal_truncated',       # the raw value, cut to the column's decimals, is the stored one
    'different',             # both returned a value and they differ
)


def _stored_decimals(field_name):
    """Decimal places the PatientRecord column keeps, or None for a non-numeric column."""
    field = PatientRecord._meta.get_field(field_name)
    internal = field.get_internal_type()
    if internal == 'DecimalField':
        return field.decimal_places
    if internal in ('IntegerField', 'SmallIntegerField', 'PositiveIntegerField', 'BigIntegerField'):
        return 0
    return None


def _as_decimal(value):
    if isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def compare_values(field_name, projection_value, raw_value):
    """One of AGREEMENT_KEYS for a field of one patient."""
    has_projection, has_raw = _populated(projection_value), _populated(raw_value)
    if not has_projection and not has_raw:
        return 'both_empty'
    if not has_raw:
        return 'projection_only'
    if not has_projection:
        return 'raw_only'
    if projection_value == raw_value:
        return 'equal'
    decimals = _stored_decimals(field_name)
    if decimals is not None:
        stored, raw = _as_decimal(projection_value), _as_decimal(raw_value)
        if stored is not None and raw is not None:
            if stored == raw:
                return 'equal'
            quantum = Decimal(1).scaleb(-decimals)
            if raw.quantize(quantum, rounding=ROUND_HALF_UP) == stored.quantize(quantum, rounding=ROUND_HALF_UP):
                return 'equal_at_stored_precision'
            if raw.quantize(quantum, rounding=ROUND_DOWN) == stored.quantize(quantum, rounding=ROUND_DOWN):
                return 'equal_truncated'
    return 'different'


def _field_report(person_ids):
    """Per-field coverage and agreement over the cohort, outside the timed loop."""
    report = {
        name: {**{key: 0 for key in AGREEMENT_KEYS}, 'projection_returned': 0, 'raw_returned': 0, 'examples': []}
        for name in TRIAL_ELIGIBILITY_FIELDS
    }
    patients = 0
    code_fields = resolve_lab_code_fields()
    for pid in person_ids:
        try:
            projection_row = _fetch_patient_record_trial_row(pid)
            raw_row = _fetch_omop_trial_row(pid, code_fields)
        except (PatientRecord.DoesNotExist, Person.DoesNotExist):
            continue
        patients += 1
        for name in TRIAL_ELIGIBILITY_FIELDS:
            entry = report[name]
            outcome = compare_values(name, projection_row[name], raw_row[name])
            entry[outcome] += 1
            entry['projection_returned'] += _populated(projection_row[name])
            entry['raw_returned'] += _populated(raw_row[name])
            if outcome in ('different', 'equal_at_stored_precision', 'equal_truncated') and len(entry['examples']) < 3:
                # Values only, never the person: an output file may be shared.
                entry['examples'].append([str(projection_row[name]), str(raw_row[name])])
    return patients, report


def _git_commit():
    """(commit, dirty) of the checkout, or (None, None) outside a git checkout."""
    try:
        base = str(settings.BASE_DIR)
        commit = subprocess.run(
            ['git', 'rev-parse', 'HEAD'], cwd=base, capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip()
        dirty = bool(subprocess.run(
            ['git', 'status', '--porcelain', '--untracked-files=no'],
            cwd=base, capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip())
        return commit, dirty
    except (OSError, subprocess.SubprocessError):
        return None, None


def _cpu_model():
    try:
        if sys.platform == 'darwin':
            return subprocess.run(
                ['sysctl', '-n', 'machdep.cpu.brand_string'], capture_output=True, text=True, timeout=5,
            ).stdout.strip() or None
        with open('/proc/cpuinfo') as handle:
            for line in handle:
                if line.lower().startswith('model name'):
                    return line.split(':', 1)[1].strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return platform.processor() or None


def _memory_gb():
    try:
        return round(os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 1024 ** 3, 1)
    except (ValueError, OSError, AttributeError):
        return None


LOCAL_HOSTS = {'', 'localhost', '127.0.0.1', '::1'}
_BENCHMARK_NAME = re.compile(r'(^|[^a-z0-9])(bench|test)([^a-z0-9]|$)')


def is_benchmark_database():
    """True for a database on this machine whose name says benchmark or test.

    The host alone does not say so: a deployment reached through a proxy or a
    tunnel answers on localhost. The benchmark commands that write, or that
    load a whole cohort, refuse anything else unless told otherwise. The name
    must carry ``bench`` or ``test`` as a word of its own (``promop_bench``,
    ``test_promop``): ``promop_latest`` is not a test database.
    """
    settings_dict = connection.settings_dict
    host = (settings_dict.get('HOST') or '').strip()
    name = str(settings_dict.get('NAME') or '').lower()
    return (host in LOCAL_HOSTS or host.startswith('/')) and bool(_BENCHMARK_NAME.search(name))


def environment():
    """What a reader needs to say which code and machine produced a result."""
    commit, dirty = _git_commit()
    with connection.cursor() as cursor:
        cursor.execute('SHOW server_version')
        postgres = cursor.fetchone()[0]
    try:
        import psycopg
        driver = f'psycopg {psycopg.__version__}'
    except ImportError:  # pragma: no cover - psycopg is a hard dependency
        driver = None
    return {
        'commit': commit,
        'uncommitted_changes': dirty,
        'python': platform.python_version(),
        'django': django.get_version(),
        'driver': driver,
        'postgresql': postgres,
        'os': platform.platform(),
        'cpu': _cpu_model(),
        'memory_gb': _memory_gb(),
        'debug': bool(settings.DEBUG),
        'run_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }


def _speedup(projection_stats, raw_stats, key):
    if projection_stats.get(key) and raw_stats.get(key):
        return round(raw_stats[key] / projection_stats[key], 1)
    return None


class Command(BaseCommand):
    help = (
        'Benchmark a 20-criterion trial eligibility fetch from raw OMOP tables '
        'versus the same fields on PatientRecord.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--org-slugs',
            default='synthea-mm',
            help='Comma-separated organization slugs to scope the cohort to.',
        )
        parser.add_argument(
            '--person-ids',
            default='',
            help='Comma-separated person_ids — overrides --org-slugs cohort selection.',
        )
        parser.add_argument('--limit', type=int, default=None)
        parser.add_argument(
            '--repeat',
            type=int,
            default=1,
            help='Timed passes over the cohort. Each pass times both paths once per patient.',
        )
        parser.add_argument(
            '--order',
            choices=('interleaved', 'sequential'),
            default='interleaved',
            help=(
                'interleaved (default): a new random patient order each pass, and a random '
                'path first for each patient. sequential: every PatientRecord read, then '
                'every raw OMOP read.'
            ),
        )
        parser.add_argument(
            '--seed',
            type=int,
            default=None,
            help='Seed for the interleaved order. Default: a new seed each run, recorded in the output.',
        )
        parser.add_argument('--output', default='', help='Write the results as JSON to this path.')

    def handle(self, *args, **options):
        org_slugs = [s.strip() for s in options['org_slugs'].split(',') if s.strip()]
        person_ids = _cohort_person_ids(org_slugs, options['person_ids'], options['limit'])

        if not person_ids:
            raise CommandError('No matching patients found for the given cohort.')

        repeat = options['repeat']
        order = options['order']
        seed = options['seed'] if options['seed'] is not None else random.SystemRandom().randrange(2 ** 31)
        rng = random.Random(seed)
        env = environment()
        if env['debug']:
            self.stderr.write(self.style.WARNING(
                'DEBUG is on: every query is recorded by CursorDebugWrapper, which costs the '
                'raw OMOP path more than the PatientRecord path. Time with DEBUG off.'
            ))
        self.stdout.write(
            f'Benchmarking {len(person_ids)} patient(s), '
            f'{repeat} repeat pass(es) per path, order {order} (seed {seed})...'
        )

        # Warm-up: touch both paths once per patient so the timed runs do not
        # inherit a one-sided cold-cache penalty. The field report is that pass.
        patients, fields = _field_report(person_ids)
        if not patients:
            raise CommandError(
                f'None of the given person_ids {person_ids} resolved to an actual '
                f'Person/PatientRecord — no timing samples collected.'
            )

        # The lab routing is one lookup per run, not part of a patient's read.
        code_fields = resolve_lab_code_fields()
        timers = {
            'patient_record': _fetch_patient_record_trial_row,
            'omop': lambda pid: _fetch_omop_trial_row(pid, code_fields),
        }
        missing = (PatientRecord.DoesNotExist, Person.DoesNotExist)
        times = {'patient_record': [], 'omop': []}
        populated = {'patient_record': [], 'omop': []}
        per_pass = []

        def timed(path, pid, bucket):
            try:
                t0 = time.perf_counter()
                row = timers[path](pid)
                bucket[path].append(time.perf_counter() - t0)
            except missing:
                return
            populated[path].append(_count_populated_fields(row))

        for _ in range(repeat):
            bucket = {'patient_record': [], 'omop': []}
            if order == 'sequential':
                for path in ('patient_record', 'omop'):
                    for pid in person_ids:
                        timed(path, pid, bucket)
            else:
                visit = list(person_ids)
                rng.shuffle(visit)
                for pid in visit:
                    first, second = ('patient_record', 'omop') if rng.random() < 0.5 else ('omop', 'patient_record')
                    timed(first, pid, bucket)
                    timed(second, pid, bucket)
            for path in times:
                times[path].extend(bucket[path])
            pass_projection, pass_raw = _stats(bucket['patient_record']), _stats(bucket['omop'])
            per_pass.append({
                'patient_record': pass_projection,
                'omop': pass_raw,
                'speedup_mean': _speedup(pass_projection, pass_raw, 'mean_ms'),
                'speedup_median': _speedup(pass_projection, pass_raw, 'median_ms'),
            })

        pr_stats = _stats(times['patient_record'])
        omop_stats = _stats(times['omop'])

        self.stdout.write(self.style.SUCCESS(f'\npatient_record pull: {pr_stats}'))
        self.stdout.write(self.style.SUCCESS(f'OMOP pull:           {omop_stats}'))

        speedup_mean = _speedup(pr_stats, omop_stats, 'mean_ms')
        speedup_median = _speedup(pr_stats, omop_stats, 'median_ms')
        if speedup_mean:
            self.stdout.write(self.style.SUCCESS(
                f'\npatient_record is ~{speedup_mean:.1f}x faster than the OMOP pull '
                f'(mean {pr_stats["mean_ms"]}ms vs {omop_stats["mean_ms"]}ms; '
                f'median {pr_stats["median_ms"]}ms vs {omop_stats["median_ms"]}ms, ~{speedup_median:.1f}x)'
            ))
            pass_speedups = [p['speedup_mean'] for p in per_pass if p['speedup_mean']]
            if len(pass_speedups) > 1:
                self.stdout.write(
                    f'Per-pass speedup (mean): {min(pass_speedups):.1f}x to {max(pass_speedups):.1f}x '
                    f'over {len(pass_speedups)} passes'
                )

        total = len(TRIAL_ELIGIBILITY_FIELDS)
        if populated['patient_record'] and populated['omop']:
            self.stdout.write(
                f'Avg populated eligibility fields: '
                f'patient_record={statistics.mean(populated["patient_record"]):.1f}/{total}, '
                f'OMOP={statistics.mean(populated["omop"]):.1f}/{total}'
            )

        returned_by = {
            'both': [n for n in TRIAL_ELIGIBILITY_FIELDS if fields[n]['projection_returned'] and fields[n]['raw_returned']],
            'projection_only': [n for n in TRIAL_ELIGIBILITY_FIELDS if fields[n]['projection_returned'] and not fields[n]['raw_returned']],
            'raw_only': [n for n in TRIAL_ELIGIBILITY_FIELDS if fields[n]['raw_returned'] and not fields[n]['projection_returned']],
            'neither': [n for n in TRIAL_ELIGIBILITY_FIELDS if not fields[n]['projection_returned'] and not fields[n]['raw_returned']],
        }
        self.stdout.write(f'\nField coverage and agreement over {patients} patient(s):')
        self.stdout.write(
            f'  {"field":32} {"projection":>10} {"raw OMOP":>9} {"equal":>6} {"rounded":>8} {"truncated":>10} {"different":>10}'
        )
        for name in TRIAL_ELIGIBILITY_FIELDS:
            entry = fields[name]
            self.stdout.write(
                f'  {name:32} {entry["projection_returned"]:>10} {entry["raw_returned"]:>9} '
                f'{entry["equal"]:>6} {entry["equal_at_stored_precision"]:>8} {entry["equal_truncated"]:>10} '
                f'{entry["different"]:>10}'
            )
        self.stdout.write(
            f'  Returned by both paths: {len(returned_by["both"])}; projection only: '
            f'{len(returned_by["projection_only"])} {returned_by["projection_only"]}; raw only: '
            f'{len(returned_by["raw_only"])} {returned_by["raw_only"]}; neither: '
            f'{len(returned_by["neither"])} {returned_by["neither"]}'
        )
        self.stdout.write(
            '  "rounded" / "truncated": the raw value equals the stored one once rounded (half up) or '
            'cut to the decimals the PatientRecord column keeps.'
        )
        self.stdout.write(
            f'\nCode {env["commit"] or "unknown"}{" (uncommitted changes)" if env["uncommitted_changes"] else ""}; '
            f'PostgreSQL {env["postgresql"]}; Python {env["python"]}; Django {env["django"]}; '
            f'{env["cpu"]}, {env["memory_gb"]} GB; {env["os"]}'
        )

        if options['output']:
            with open(options['output'], 'w') as f:
                json.dump({
                    'patient_record': pr_stats,
                    'omop': omop_stats,
                    'speedup_mean': speedup_mean,
                    'speedup_median': speedup_median,
                    'passes': per_pass,
                    'patients': patients,
                    'repeat': repeat,
                    'order': order,
                    'seed': seed,
                    'avg_populated': {
                        path: round(statistics.mean(values), 2) if values else None
                        for path, values in populated.items()
                    },
                    'fields': fields,
                    'fields_returned_by': returned_by,
                    'environment': env,
                    'person_ids': person_ids,
                    'org_slugs': org_slugs,
                    'criteria_fields': TRIAL_ELIGIBILITY_FIELDS,
                }, f, indent=2)
            self.stdout.write(self.style.SUCCESS(f'\nResults written to {options["output"]}'))
