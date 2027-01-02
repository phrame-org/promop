"""Questionnaire answers into the patient's own record, through governed mappings.

PROlog keeps a response's answers in its own tables: they are what the person
said, not clinical data (PROlog DEP-7, docs/prolog-surveys.md). A deployment
that wants some of them in the person's record supplies a *record mapping*:
data, reviewed like a survey definition, naming which answers of which survey
version fill which PatientRecord field, and which describe lines of therapy.
Nothing here knows any deployment's questions.

When a response to a mapped survey version is submitted, promop applies its
mapping as the patient:

- record fields through ``apply_patient_record_patch``, the save path of the
  patient's own ``PATCH /api/v1/patient-records/me/``, so every value is
  validated as an edit is, typed patient self-report (32865) with PATIENT_SELF
  provenance, and recorded in the record's revision history;
- lines of therapy through ``author_therapy_line``, typed patient
  self-report and asserted by ``questionnaire``.

A mapping writes only what an answer gives: a skipped or unanswered question,
an option the mapping does not list, or a rule whose ``when`` does not hold
writes nothing. A field is cleared only where the mapping says an answer
clears it (``clears``, below). Applying a response again writes the same
values, so a retry or a backfill is safe; a later response overwrites what an
earlier one wrote.

An answer is the assessment on the day the patient gave it. Every value the
response writes is dated by its submission (``as_of``), a repeated answer on
another day is its own assessment, and an older response never overrides a
newer value, nor a same-day correction written after it was submitted (#2998,
#3012). A value that is itself a date (a diagnosis date, a line's dates) keeps
that date as its value; it is never used as the date of the fact carrying it.
The ordering is decided per field: the record's last change to it and the
newest stored fact of it. A field that is the day of another field's fact (an
ECOG score and its assessment day) travels with it.

A mapping file (JSON, ``mapping_version`` 1)::

    {
      "mapping_version": 1,
      "survey": "<survey slug>",
      "versions": ["1.0.0"],                 # the exact versions it was reviewed against
      "record": [
        {"field": "stage", "answer": "q_stage", "values": {"stage_2": "II"}},
        {"field": "diagnosis_date", "answer": "q_diagnosed",
         "precision_field": "diagnosis_date_precision"},
        {"field": "disease", "value": "Example disease",
         "when": [{"question": "q_disease", "op": "contains", "value": "example"}]},
        {"field": "ecog_assessment_date", "submitted_on": true,
         "when": [{"question": "q_activity", "op": "answered"}]}
      ],
      "therapy_lines": [
        {"line": 1, "disease": "Example disease",
         "details": [{"field": "clinical_trial", "answer": "q_trial",
                      "values": {"yes": "yes", "no": "no"}}],
         "regimen": {"answer": "q_treatment", "labels": {"chemo": "Chemotherapy"}},
         "names": "q_treatment_names",
         "start_date": "q_started", "end_date": "q_ended",
         "outcome": {"answer": "q_response", "values": {"complete": "CR"}},
         "progression_date": "q_progressed"}
      ]
    }

Record rules take their value from exactly one of: ``answer`` (a question key;
``values`` maps an option to the value written, and is required for a choice;
a date answer is written as its first day, with its precision in
``precision_field`` when named), ``value`` (a constant), ``submitted_on``
(the submission's date), or ``sum`` (a number added up from several answers:
a list of terms, each ``{"answer", "values"}`` mapping an option to a number,
with its own ``when``; written when at least one term counts). ``when`` is a
list of PROlog conditions, evaluated with PROlog's own engine, so it means what
``visible_if`` means.

A date rule may list the options of its question that clear the field
(``"clears": ["not_sure"]``): answering one of them empties the field, and its
precision, when the value there is the patient's own (their change was the
last to it); a value anyone else gave stays. A line may do the same for when
the disease came back after it (``"clears": {"progression_date":
["not_sure"]}``), removing only the progression the patient reported; its
start and end dates cannot be cleared, since a line needs a start and a line
with no end is one still received. A ``sum`` totals what the response itself
answers: it suits a questionnaire that restates the whole history each time.
A term may map an option to ``null``, an answer that leaves the total unknown:
then nothing is written. A line's ``clears_when`` clears a date when PROlog
conditions hold (``{"progression_date": [{"question": "q_back", "op": "eq",
"value": "no"}]}``: the patient now says it never came back). A clear never
empties what was written after the response was submitted, so applying an
older response again (a retry, a backfill) leaves newer answers alone.

A line's ``line`` is its number, ``"next"`` (a new line after the person's
last one: a treatment reported later) or ``"latest"`` (their last line: a
treatment reported as finished, or a return after it). A numbered or next line
is written when its ``regimen`` answer is a listed option: the label becomes
the line's source value (with the ``names`` answer, when given, after it), and
its composition stays unknown; a latest line needs no regimen and is written
only when the person has a line. Line dates are written as their first day,
with each date's precision in the line's detail (TherapyLineDetail), beside
what its ``details`` rules give (the same rules as ``record``, naming detail
fields: still receiving, clinical trial, maintenance, expected end). The
detail also names the responses that wrote the line, so applying a response
again updates its own lines and never adds one.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import transaction

logger = logging.getLogger(__name__)

MAPPING_VERSION = 1
QUESTIONNAIRE = 'questionnaire'
_RECORD_SOURCES = ('answer', 'value', 'submitted_on', 'sum')
# Line dates an answer may clear: a line needs its start, and one with no end is still received.
_LINE_CLEARABLE = ('progression_date',)
_LINE_DATES = ('start_date', 'end_date', 'progression_date')
_TARGETS = ('next', 'latest')

# An answer is the assessment on the day the patient gave it (#3012). The score
# and its day are one fact (#2996), so both are written and held back together.
_ECOG_FIELD = 'ecog_performance_status'
_ECOG_DATE_FIELD = 'ecog_assessment_date'

# A field that is the *day* of another field's fact: written with its principal
# so the record shows the day at once, and never kept as its own pending edit,
# because derivation owns that day from the fact and nothing can acknowledge a
# pin on it (#3012).
_FACT_DAY_COMPANIONS = {_ECOG_FIELD: _ECOG_DATE_FIELD}

# Fields whose extractor reads more than the field's own mapping: the fact
# witness must be at least as broad as the reader, or an answer overrides an
# import the reader sees (the performance-score reader matches a code, a source
# value, or a concept named "ecog"/"karnofsky"). The codes come from the reader's
# own constants, pinned by ``test_the_fact_witness_reads_the_codes_the_reader_reads``.
_KARNOFSKY_FIELD = 'karnofsky_performance_score'
_FACT_NAME_FRAGMENTS = {_ECOG_FIELD: 'ecog', _KARNOFSKY_FIELD: 'karnofsky'}
# Fields whose extractor reads only a number, so a text-only row of the same
# concept is not a fact it answers (``_performance_rows``).
_FACT_NUMERIC = frozenset({_ECOG_FIELD, _KARNOFSKY_FIELD})


def _fact_codes(field: str) -> tuple[str, ...]:
    """The codes a field's own extractor reads beyond the field's mapping."""
    if field == _ECOG_FIELD:
        from omop_core.services.patient_record_service import _ECOG_LOINC
        return (_ECOG_LOINC,)
    if field == _KARNOFSKY_FIELD:
        from omop_core.services.patient_record_service import _KARNOFSKY_LOINC
        return (_KARNOFSKY_LOINC,)
    return ()

# The tables a fact's date is the date it was observed in. An occurrence's date
# is the event's, not when it was recorded, so it cannot order two answers.
_FACT_TABLES = ('measurement', 'observation')


class MappingError(ValueError):
    """A mapping file that cannot be used: refused at load, never half-applied."""


# --- loading ----------------------------------------------------------------


def mapping_dirs() -> tuple[str, ...]:
    return tuple(getattr(settings, 'PROLOG_RECORD_MAPPING_DIRS', ()) or ())


@lru_cache(maxsize=4)
def _load(dirs: tuple[str, ...]) -> dict[tuple[str, str], dict[str, Any]]:
    """Every mapping in ``dirs``, by (survey slug, version)."""
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for directory in dirs:
        for path in sorted(Path(directory).glob('*.json')):
            try:
                mapping = json.loads(path.read_text())
            except (OSError, ValueError) as exc:
                raise MappingError(f'{path}: not a readable JSON mapping ({exc})') from exc
            check_mapping(mapping, source=str(path))
            for version in mapping['versions']:
                key = (mapping['survey'], version)
                if key in found:
                    raise MappingError(f'{path}: {key[0]}@{key[1]} is mapped twice')
                found[key] = mapping
    return found


def mappings() -> dict[tuple[str, str], dict[str, Any]]:
    return _load(mapping_dirs())


def mapping_for(slug: str, version: str) -> dict[str, Any] | None:
    return mappings().get((slug, version))


def check_mapping(mapping: Any, *, source: str = 'mapping') -> None:
    """Refuse a mapping whose shape is wrong or that names no real record field."""
    from omop_core.models import PatientRecord

    def fail(message: str):
        raise MappingError(f'{source}: {message}')

    if not isinstance(mapping, dict) or mapping.get('mapping_version') != MAPPING_VERSION:
        fail(f'mapping_version must be {MAPPING_VERSION}')
    if not isinstance(mapping.get('survey'), str) or not mapping['survey']:
        fail('survey must be a survey slug')
    versions = mapping.get('versions')
    if not isinstance(versions, list) or not versions or not all(isinstance(v, str) for v in versions):
        fail('versions must list the survey versions the mapping was reviewed against')
    fields = {f.name for f in PatientRecord._meta.get_fields() if getattr(f, 'concrete', False)}
    for i, rule in enumerate(mapping.get('record', [])):
        where = f'record[{i}]'
        if not isinstance(rule, dict) or rule.get('field') not in fields:
            fail(f'{where}: field must be a PatientRecord field')
        if sum(1 for k in _RECORD_SOURCES if k in rule) != 1:
            fail(f'{where}: give exactly one of answer, value, submitted_on, sum')
        if rule.get('precision_field') is not None and rule['precision_field'] not in fields:
            fail(f'{where}: precision_field must be a PatientRecord field')
        _check_value_rule(rule, where, fail)
    numbers = set()
    detail_fields = _detail_fields()
    for i, line in enumerate(mapping.get('therapy_lines', [])):
        where = f'therapy_lines[{i}]'
        target = line.get('line') if isinstance(line, dict) else None
        if not (target in _TARGETS or (isinstance(target, int) and not isinstance(target, bool) and target >= 1)):
            fail(f'{where}: line must be a line number, "next" or "latest"')
        if target in numbers and target != 'latest':
            fail(f'{where}: line {target} is mapped twice')
        numbers.add(target)
        regimen = line.get('regimen')
        if regimen is None and target != 'latest':
            fail(f'{where}: a line that may be new needs a regimen')
        if regimen is not None and (not isinstance(regimen, dict) or not isinstance(regimen.get('labels'), dict)
                                    or 'answer' not in regimen):
            fail(f'{where}: regimen needs an answer and labels')
        if regimen and (too_long := [k for k, label in regimen['labels'].items()
                                     if len(str(label)) > _source_value_length()]):
            fail(f'{where}: labels longer than a line source value ({_source_value_length()}): {too_long}')
        for j, rule in enumerate(line.get('details', [])):
            if not isinstance(rule, dict) or rule.get('field') not in detail_fields:
                fail(f'{where}.details[{j}]: field must be a line detail ({", ".join(sorted(detail_fields))})')
            if sum(1 for k in _RECORD_SOURCES if k in rule) != 1:
                fail(f'{where}.details[{j}]: give exactly one of answer, value, submitted_on, sum')
            if rule.get('precision_field') is not None and rule['precision_field'] not in detail_fields:
                fail(f'{where}.details[{j}]: precision_field must be a line detail')
            _check_value_rule(rule, f'{where}.details[{j}]', fail)
        outcome = line.get('outcome')
        if outcome is not None and (not isinstance(outcome, dict) or 'answer' not in outcome
                                    or not isinstance(outcome.get('values'), dict)):
            fail(f'{where}: outcome needs an answer and values')
        clears = line.get('clears', {})
        if not isinstance(clears, dict) or any(
                key not in _LINE_CLEARABLE or not line.get(key) or not _option_list(options)
                for key, options in clears.items()):
            fail(f'{where}: clears maps a mapped {" or ".join(_LINE_CLEARABLE)} to the options that clear it')
        clears_when = line.get('clears_when', {})
        if not isinstance(clears_when, dict) or any(
                key not in _LINE_CLEARABLE or not line.get(key) or not isinstance(conds, list) or not conds
                for key, conds in clears_when.items()):
            fail(f'{where}: clears_when maps a mapped {" or ".join(_LINE_CLEARABLE)} to the conditions that clear it')
        for key, conds in clears_when.items():
            _check_when({'when': conds}, f'{where}.clears_when.{key}', fail)
        _check_when(line, where, fail)


def _option_list(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(o, str) for o in value)


def _check_value_rule(rule: dict, where: str, fail) -> None:
    """A record or detail rule's ``clears`` and ``sum``, and its ``when``."""
    if 'clears' in rule and ('answer' not in rule or 'values' in rule or not _option_list(rule['clears'])):
        fail(f'{where}: clears lists the options of a date answer that clear the field')
    if 'sum' in rule:
        terms = rule['sum']
        if not isinstance(terms, list) or not terms or not all(
                isinstance(t, dict) and isinstance(t.get('answer'), str) and isinstance(t.get('values'), dict)
                and all(v is None or (isinstance(v, int) and not isinstance(v, bool)) for v in t['values'].values())
                for t in terms):
            fail(f'{where}: sum is a list of terms, each an answer and the whole number (or null: unknown) each option counts')
        for k, term in enumerate(terms):
            _check_when(term, f'{where}.sum[{k}]', fail)
    _check_when(rule, where, fail)


def _check_when(rule: dict, where: str, fail) -> None:
    when = rule.get('when', [])
    if not isinstance(when, list) or not all(isinstance(c, dict) for c in when):
        fail(f'{where}: when must be a list of PROlog conditions')


def check_against_definition(mapping: dict[str, Any], definition: dict[str, Any]) -> list[str]:
    """Problems with a mapping against the survey version it maps: unknown
    questions, and options it lists that the question does not offer."""
    from prolog_surveys.engine.visibility import condition_questions, question_by_key

    questions = question_by_key(definition)
    problems: list[str] = []

    def question(key: str | None, where: str):
        if key not in questions:
            problems.append(f'{where}: no question {key!r}')
            return None
        return questions[key]

    def options(key: str, listed, where: str):
        q = question(key, where)
        if q is None:
            return
        offered = {o['key'] for o in q.get('options', [])}
        problems.extend(f'{where}: {key!r} has no option {o!r}' for o in listed if o not in offered)

    def conditions(rule: dict, where: str):
        for cond in rule.get('when', []):
            for key in condition_questions(cond):
                question(key, f'{where}.when')

    def value_rule(rule: dict, where: str):
        if 'answer' in rule:
            if 'values' in rule:
                options(rule['answer'], rule['values'], where)
            else:
                question(rule['answer'], where)
            if 'clears' in rule:
                options(rule['answer'], rule['clears'], f'{where}.clears')
                if (questions.get(rule['answer']) or {}).get('type') not in (None, 'date'):
                    problems.append(f'{where}.clears: {rule["answer"]!r} is not a date question')
        for k, term in enumerate(rule.get('sum', [])):
            options(term['answer'], term['values'], f'{where}.sum[{k}]')
            conditions(term, f'{where}.sum[{k}]')
        conditions(rule, where)

    for i, rule in enumerate(mapping.get('record', [])):
        value_rule(rule, f'record[{i}]')
    for i, line in enumerate(mapping.get('therapy_lines', [])):
        where = f'therapy_lines[{i}]'
        if line.get('regimen'):
            options(line['regimen']['answer'], line['regimen']['labels'], f'{where}.regimen')
        for j, rule in enumerate(line.get('details', [])):
            value_rule(rule, f'{where}.details[{j}]')
        if line.get('outcome'):
            options(line['outcome']['answer'], line['outcome']['values'], f'{where}.outcome')
        for key in ('names', *_LINE_DATES):
            if line.get(key):
                question(line[key], f'{where}.{key}')
        for key, cleared_by in line.get('clears', {}).items():
            options(line[key], cleared_by, f'{where}.clears.{key}')
        for key, conds in line.get('clears_when', {}).items():
            conditions({'when': conds}, f'{where}.clears_when.{key}')
        conditions(line, where)
    return problems


def _detail_fields() -> set[str]:
    """The line details a mapping may write: TherapyLineDetail's answer columns."""
    from omop_oncology.models import TherapyLineDetail

    own = {'id', 'episode', 'start_date_unknown', 'source_references', 'updated_at'}
    return {f.name for f in TherapyLineDetail._meta.get_fields() if getattr(f, 'concrete', False)} - own


def _source_value_length() -> int:
    from omop_oncology.models import Episode

    return Episode._meta.get_field('episode_source_value').max_length


# --- what a response says -----------------------------------------------------


def answer_date(value: dict | None) -> tuple[dt.date, str] | None:
    """A date answer (YYYY-MM-DD, YYYY-MM or YYYY) as its first day and its precision."""
    raw = (value or {}).get('date')
    if not isinstance(raw, str):
        return None
    parts = raw.split('-')
    precision = {1: 'year', 2: 'month', 3: 'day'}.get(len(parts))
    try:
        day = dt.date(int(parts[0]), int(parts[1]) if len(parts) > 1 else 1, int(parts[2]) if len(parts) > 2 else 1)
    except (ValueError, IndexError):
        return None
    return day, precision


def _holds(rule: dict, answers: dict[str, dict]) -> bool:
    from prolog_surveys.engine.visibility import conditions_hold

    return conditions_hold(rule.get('when', []), answers)


def _option(answers: dict[str, dict], key: str) -> str | None:
    option = (answers.get(key) or {}).get('option')
    return option if isinstance(option, str) else None


def record_patch(mapping: dict[str, Any], answers: dict[str, dict], submitted_on: dt.date) -> dict[str, Any]:
    """The PatientRecord fields a response gives, as a PATCH body."""
    return _values(mapping.get('record', []), answers, submitted_on)


def _values(rules: list[dict], answers: dict[str, dict], submitted_on: dt.date) -> dict[str, Any]:
    """The field values a list of value rules gives (record fields, or a line's details)."""
    patch: dict[str, Any] = {}
    for rule in rules:
        if not _holds(rule, answers):
            continue
        field_name = rule['field']
        if 'value' in rule:
            patch[field_name] = rule['value']
        elif rule.get('submitted_on'):
            patch[field_name] = submitted_on.isoformat()
        elif 'sum' in rule:
            counted = [term['values'][option] for term in rule['sum']
                       if _holds(term, answers) and (option := _option(answers, term['answer'])) in term['values']]
            if counted and None not in counted:  # an unknown term leaves the total unknown
                patch[field_name] = sum(counted)
        elif _option(answers, rule['answer']) in rule.get('clears', ()):
            patch[field_name] = None
            if rule.get('precision_field'):
                patch[rule['precision_field']] = None
        else:
            given = answers.get(rule['answer']) or {}
            if 'values' in rule:
                option = _option(answers, rule['answer'])
                if option in rule['values']:
                    patch[field_name] = rule['values'][option]
            elif (dated := answer_date(given)) is not None:
                day, precision = dated
                patch[field_name] = day.isoformat()
                if rule.get('precision_field'):
                    patch[rule['precision_field']] = precision
            elif 'number' in given:
                patch[field_name] = given['number']
            elif 'text' in given:
                patch[field_name] = given['text']
    return patch


def therapy_lines(mapping: dict[str, Any], answers: dict[str, dict],
                  submitted_on: dt.date | None = None) -> list[dict[str, Any]]:
    """Each line a response gives: its ``target`` (a number, "next" or "latest"),
    the ``author_therapy_line`` keyword arguments, and its ``detail`` fields
    (each date's precision among them)."""
    submitted_on = submitted_on or dt.date.today()
    lines = []
    for index, line in enumerate(mapping.get('therapy_lines', [])):
        if not _holds(line, answers):
            continue
        kwargs: dict[str, Any] = {}
        regimen = line.get('regimen')
        if regimen:
            label = regimen['labels'].get(_option(answers, regimen['answer']))
            if label:
                names = (answers.get(line.get('names') or '') or {}).get('text')
                named = f'{label} ({names})' if names else label
                # The names only when they fit beside the label; they stay in the answers either way.
                kwargs['source_value'] = named if len(named) <= _source_value_length() else label
        if line['line'] != 'latest' and 'source_value' not in kwargs:
            continue  # a line that may be new is written only with its treatment
        detail = _values(line.get('details', []), answers, submitted_on)
        clears: list[str] = []
        for key in _LINE_DATES:
            if line.get(key) and (dated := answer_date(answers.get(line[key]))) is not None:
                kwargs[key], detail[f'{key}_precision'] = dated
            elif (_option(answers, line.get(key) or '') in line.get('clears', {}).get(key, ())
                  or (key in line.get('clears_when', {}) and _holds({'when': line['clears_when'][key]}, answers))):
                # The patient no longer gives the date: what they had said is
                # removed after the line is written (_clear_own_progression).
                detail[f'{key}_precision'] = None
                clears.append(key)
        outcome = line.get('outcome')
        if outcome and (value := outcome['values'].get(_option(answers, outcome['answer']))):
            kwargs['outcome'] = value
        if not kwargs and not detail:
            continue
        if line.get('disease'):
            kwargs['disease'] = line['disease']
        lines.append({'index': index, 'target': line['line'], 'kwargs': kwargs, 'detail': detail, 'clears': clears})
    return lines


def _existing_lines(person, disease: str | None) -> dict[int, Any]:
    """The person's asserted lines for a cancer (the primary one without ``disease``), by number."""
    from omop_core.services.disease_episodes import primary_lines, regimen_episodes
    from omop_core.services.episode_service import _line_parent

    parent, primary = _line_parent(person, disease, None)
    episodes = primary_lines(person) if primary else regimen_episodes(person).filter(
        episode_parent_id=parent.episode_id)
    episodes = episodes.exclude(assertion__state='retracted').select_related('detail')
    return {e.episode_number: e for e in episodes.order_by('episode_number', 'episode_id')}


def _line_numbers(person, writes: list[dict[str, Any]], response_id: str) -> list[dict[str, Any]]:
    """The writes with their line numbers; a "latest" with no line yet is dropped.

    A number is itself. A line this response already wrote (its ``reference``
    is kept on the line's detail) is that line again, so applying a response
    twice never adds a line. Otherwise "next" follows the person's last line
    for that cancer, and "latest" is their last line other than the one this
    response's "next" wrote.
    """
    known: dict[str | None, dict[int, Any]] = {}
    resolved = []
    for write in writes:
        target = write['target']
        write['reference'] = f'{response_id}:{f"line-{target}" if isinstance(target, int) else target}'
        if isinstance(target, int):
            resolved.append({**write, 'line_number': target})
            continue
        disease = write['kwargs'].get('disease')
        if disease not in known:
            known[disease] = _existing_lines(person, disease)
        lines = known[disease]

        def written_by(reference: str):
            return next((n for n, e in lines.items()
                         if reference in (getattr(getattr(e, 'detail', None), 'source_references', None) or [])), None)

        number = written_by(write['reference'])
        if number is None and target == 'next':
            number = max(lines, default=0) + 1
        elif number is None:  # latest
            own_next = written_by(f'{response_id}:next')
            number = max((n for n in lines if n != own_next), default=None)
        if number is not None:
            resolved.append({**write, 'line_number': number})
    return resolved


# --- applying -----------------------------------------------------------------


@dataclass
class Applied:
    response_id: str
    fields: list[str] = field(default_factory=list)
    lines: list[int] = field(default_factory=list)
    retracted: list[int] = field(default_factory=list)


def _with_pair_canonicals(patch: dict[str, Any]) -> dict[str, Any]:
    """*patch* with each source pair's canonical field added for the witness (#3030).

    A mapping names the pair's source (``hemoglobin_level``); the serializer
    adds the canonical (``hemoglobin_g_dl``) later, and the projection that
    writes the fact is on the canonical. The witness must see the field the
    fact lands on, while the written patch keeps only what the mapping gave.
    """
    from omop_core.services.source_pair_dates import SOURCE_PAIR_CANONICALS

    fields = dict(patch)
    for source, canonical in SOURCE_PAIR_CANONICALS.items():
        if source in patch:
            fields.setdefault(canonical, patch[source])
    return fields


def apply_response(response) -> Applied | None:
    """Write what a submitted response gives into its participant's record, as
    the participant. None when its survey version has no mapping, when it was
    answered through an invitation link, or when nobody holds the participant's
    account (no patient to write as)."""
    from omop_core.api.serializers import outcome_aliases
    from omop_core.models import PatientRecord, Person, RecordRevision
    from omop_core.services.disease_episodes import primary_disease_slug
    from omop_core.services.episode_service import author_therapy_line
    from omop_core.services.omop_projection import (
        affirmative_answer_is_dated, orders_current_state_answer, patient_self_report_type,
    )
    from omop_core.services.patient_record_service import refresh_patient_record
    from omop_core.services.therapy_errors import TherapyLineValidationError
    from omop_core.signals import suppress_patient_record_refresh
    from patient_portal.api.views import apply_patient_record_patch
    from patient_portal.models import PatientUser

    version = response.survey_version
    mapping = mapping_for(version.survey.slug, version.version)
    if mapping is None or not response.submitted_at:
        return None
    if response.administration_id is not None:
        # An invitation link is its own credential: whoever holds it answers as
        # the person it names, so its answers are not that person's own edit.
        logger.info('survey_record_mapping: response %s came through an invitation link; not written', response.pk)
        return None
    person = Person.objects.filter(person_id=response.participant_id).first()
    account = PatientUser.objects.filter(person=person).select_related('identity').first() if person else None
    if account is None:
        logger.info('survey_record_mapping: response %s has no patient account to write as', response.pk)
        return None
    from patient_portal.consent import record_permitted
    if not record_permitted(person):
        logger.info('survey_record_mapping: response %s: the record is off (permission withdrawn); not written',
                    response.pk)
        return None

    answers = {a.question_key: a.value for a in response.answers.all()}
    submitted_on = response.submitted_at.date()
    patch = record_patch(mapping, answers, submitted_on)
    orphan_days = {day for principal, day in _FACT_DAY_COMPANIONS.items()
                   if day in patch and principal not in patch}
    if orphan_days:
        # A day that is the date of another field's fact is not an answer on its
        # own: written alone it would stay pending for good and later show
        # beside a typed score (#3012 review).
        patch = {field: value for field, value in patch.items() if field not in orphan_days}
        logger.info('survey_record_mapping: response %s: an assessment day without '
                    'its answer is not written: %s', response.pk, sorted(orphan_days))
    lines = therapy_lines(mapping, answers, submitted_on)
    witness = _with_pair_canonicals(patch)
    descriptors, projections = _projected_fields(witness)
    # A current-state answer is ordered as the boolean it is stored as: the
    # record serializer reads 1 or "true" as Yes, so the witness must too, or
    # it would order a Yes as a No (#3030).
    for field, projection in projections.items():
        if field in patch and orders_current_state_answer(field, projection):
            patch[field] = witness[field] = _as_tri_state(patch[field])
    groups = _answer_groups(mapping)
    with transaction.atomic():
        # The witnesses and the write see the same row: a correction committed
        # between them used to be invisible to the guard and was overwritten by
        # the answer (#3019). `apply_patient_record_patch` takes the same lock
        # again in this transaction, so the order is unchanged.
        record = (PatientRecord.objects.select_for_update()
                  .filter(person=person).first())
        # Only an answer that left a dated witness can drop the write-time
        # rule: without 32865 a patient's Yes writes no fact to order by, and
        # a Yes whose fact write failed (or predates 32865) has none either.
        # A No or an Unknown is dated by its withdrawal mark, which is kept
        # with or without 32865; only a Yes needs the self-report type.
        self_report = patient_self_report_type()
        ordered = frozenset(
            field for field, projection in projections.items()
            if orders_current_state_answer(field, projection)
            and (self_report or getattr(record, field, None) is not True)
            and affirmative_answer_is_dated(
                person, field, projection, getattr(record, field, None))
        )
        patch = _own_clears_only(mapping, patch, record, account.identity,
                                 response.submitted_at, ordered)
        newer = _newer_fields(
            witness, projections, groups, person, record, submitted_on, response.submitted_at)
        if newer:
            # A newer value stands: an older response neither replaces, clears nor
            # re-dates it. A field that is half of one answer leaves with its
            # companion (#2996, #3012).
            patch = {field: value for field, value in patch.items() if field not in newer}
            logger.info(
                'survey_record_mapping: response %s: a newer value stands for %s; '
                'the answer is not written', response.pk, sorted(newer & set(patch)))
        applied = Applied(str(response.pk), sorted(patch))
        # Every answer is the assessment on the day it was given: its projected
        # fact is dated that day (and its moment), and a value equal to the
        # record's is still a projection, because a repeat on a later day is its
        # own assessment (#2998, #3012).
        as_of = {field: (submitted_on, response.submitted_at) for field in patch} or None
        record, _ = PatientRecord.objects.get_or_create(person=person)
        if patch:
            record, _ = apply_patient_record_patch(
                person, record, patch, actor=account.identity,
                as_of=as_of, revision_source=RecordRevision.SOURCE_QUESTIONNAIRE,
                descriptors=descriptors)
            _release_companion_pins(record, patch)
            pending = [field for field in patch if field in (record.user_edited_fields or [])]
            from omop_core.services.source_pair_dates import (
                SOURCE_PAIR_CANONICALS, SOURCE_PAIR_FIELDS)
            # A pair whose canonical projects is projected: the mapping names the
            # source, the fact is written on the canonical, and the pair stays
            # pending on purpose (it is what derivation compares against).
            projected_pairs = {
                source for source, canonical in SOURCE_PAIR_CANONICALS.items()
                if source in patch and canonical in projections
                and canonical not in pending}
            covered_pairs = {
                field for source in projected_pairs for field in SOURCE_PAIR_FIELDS[source]}
            unprojected = [field for field in pending
                           if field not in projections and field not in covered_pairs]
            if unprojected:
                # A mapping property, not an event: a field the deployment does
                # not project stays pending, and the fact witness has nothing to
                # order two responses by, so only an ordered run
                # (`apply_record_mappings`, submission order) keeps the newest
                # answer (#3019).
                logger.info(
                    'survey_record_mapping: response %s: fields %s have no OMOP '
                    'projection and stay pending; responses can only be ordered by '
                    'an ordered backfill until they do', response.pk, unprojected)
            from omop_core.services.write_descriptor import PINNED_PROJECTION_FIELDS
            # A pinned current-state answer stays pending after its fact is
            # written, on purpose (apply_patient_record_patch): not a failure.
            # An affirmative Yes that left no fact is one, when it could have.
            failed = [field for field in pending if field in projections and (
                field not in PINNED_PROJECTION_FIELDS
                or (projections[field].get('affirmative_only') and patch[field] is True
                    and patient_self_report_type()
                    and not affirmative_answer_is_dated(
                        person, field, projections[field], True)))]
            if failed:
                logger.warning(
                    'survey_record_mapping: response %s: fields %s did not project '
                    '(the write failed) and stay pending; their edit is kept until a '
                    'retry or the next derivation (a current-state Yes: until it is '
                    'answered again)', response.pk, failed)
        if lines:
            record.refresh_from_db()
            # The outcome a mapping names (a code, value or label) as the line's
            # cancer catalogue stores it, as the therapy-lines API accepts it; one
            # the catalogue lacks is left out rather than written.
            aliases_by_disease: dict[str | None, dict[str, str]] = {}
            has_primary = bool(primary_disease_slug(person))
            if not has_primary:
                # A record that names no cancer yet: a line filed under none is the
                # primary cancer's, whichever the record names later.
                for line in lines:
                    line['kwargs'].pop('disease', None)
            with suppress_patient_record_refresh():
                for write in _line_numbers(person, lines, str(response.pk)):
                    kwargs = dict(write['kwargs'])
                    if 'outcome' in kwargs:
                        disease = (
                            (kwargs.get('disease') or record.disease)
                            if has_primary else None
                        )
                        if disease not in aliases_by_disease:
                            aliases_by_disease[disease] = outcome_aliases(disease)
                        outcome = aliases_by_disease[disease].get(kwargs.pop('outcome'))
                        if outcome is not None:
                            kwargs['outcome'] = outcome
                    target = {'line_number': write['line_number'], 'disease': kwargs.get('disease')}
                    existing = _existing_line(person, target)
                    if not _line_is_writable(existing):
                        logger.warning('survey_record_mapping: response %s line %s is not the patient\'s; left as it is',
                                       response.pk, write['line_number'])
                        continue
                    if existing is not None and _newer_response_wrote(
                            getattr(existing, 'detail', None), response):
                        # A later answer is the line: this one is a retry or a
                        # backfill applied out of order, and leaves it alone (#3012).
                        logger.info(
                            'survey_record_mapping: response %s line %s was written by a '
                            'newer response; left as it is', response.pk, write['line_number'])
                        continue
                    try:
                        with transaction.atomic():
                            result = author_therapy_line(
                                person, line_number=write['line_number'], asserted_by=QUESTIONNAIRE,
                                type_concept_id=patient_self_report_type(), **kwargs,
                            )
                            if result.episode is not None:
                                _write_detail(result.episode, write['detail'], write['reference'])
                                if 'progression_date' in write.get('clears', ()):
                                    _clear_own_progression(person, write['line_number'], result.episode, response)
                    except TherapyLineValidationError as exc:
                        # A line the writer refuses (no start date, a future one, an
                        # end before the start, a cancer the record does not have) is
                        # left out; the rest of the response stands.
                        logger.warning('survey_record_mapping: response %s line %s refused: %s',
                                       response.pk, write['line_number'], exc)
                        continue
                    if result.episode is not None:
                        applied.lines.append(write['line_number'])
            refresh_patient_record(person)
        if getattr(response, 'revises_id', None):
            # An update (PROlog's revisable surveys) started from the record as it
            # stood (survey_record_revision): a numbered treatment it no longer
            # gives is one the patient took out, so their own line is retracted.
            applied.retracted = _retract_removed_lines(person, mapping, lines, response)
            if applied.retracted:
                refresh_patient_record(person)
    logger.info(
        'survey_record_mapping: response %s wrote fields %s and lines %s; retracted lines %s',
        applied.response_id, applied.fields, applied.lines, applied.retracted,
    )
    return applied


def _fact_order(fact):
    """Sort key for a ``(date, datetime)`` fact: an undated moment sorts first."""
    day, moment = fact
    return (day, moment or dt.datetime.min.replace(tzinfo=dt.timezone.utc))


def _answer_groups(mapping: dict[str, Any]) -> dict[str, frozenset[str]]:
    """Each record field with the fields that are the same answer.

    A date and the precision its rule names are one answer, and so are a score
    and the day of its fact (#2996). Dropping one and writing the other would
    leave the record describing half an answer, so a newer value drops the
    whole group (#3012).
    """
    parent: dict[str, str] = {}

    def find(name: str) -> str:
        parent.setdefault(name, name)
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    def join(left: str, right: str) -> None:
        parent[find(right)] = find(left)

    for rule in mapping.get('record', []):
        if rule.get('precision_field'):
            join(rule['field'], rule['precision_field'])
    for principal, day in _FACT_DAY_COMPANIONS.items():
        join(principal, day)
    from omop_core.services.source_pair_dates import (
        SOURCE_PAIR_CANONICALS, SOURCE_PAIR_FIELDS,
    )
    for source, canonical in SOURCE_PAIR_CANONICALS.items():
        # A source pair, its unit and the read-model it projects through are one
        # answer: dropping only the canonical would let the serializer add it
        # back from the source, and dropping only the value would leave a
        # unit-only patch (#3030).
        for member in SOURCE_PAIR_FIELDS.get(source, (source,)):
            join(member, canonical)

    groups: dict[str, set[str]] = {}
    for name in parent:
        groups.setdefault(find(name), set()).add(name)
    return {name: frozenset(members)
            for members in groups.values() for name in members}


def _projected_fields(fields) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]]]:
    """The descriptor, and the OMOP fact each of *fields* writes.

    Returns ``(descriptors, projections)``; ``(None, {})`` when the descriptor
    cannot be resolved. A field with no projection writes no fact: the response
    still writes its value to the record, but there is no fact to date or to
    order an answer against. The descriptor is the writer's own rule — built-in
    recipe or approved mapping — so this follows a new mapping without a list
    here (#3012). The caller hands the same descriptor to the save, which would
    otherwise build it a second time for the same response.
    """
    from omop_core.services.omop_projection import projection_for_descriptor
    from omop_core.services.write_descriptor import build_writable_field_descriptor

    if not fields:
        return {}, {}
    try:
        with transaction.atomic():
            descriptors = build_writable_field_descriptor()
    except Exception:
        logger.exception(
            'survey_record_mapping: could not resolve the OMOP projections; facts '
            'are still dated by the submission but the newer-value fact witness is '
            'skipped for this response')
        return None, {}
    projected = {}
    for field in fields:
        projection = projection_for_descriptor(descriptors.get(field))
        if projection:
            projected[field] = projection
    return descriptors, projected


def _fact_models():
    """Each fact table with its concept, source, date and datetime columns."""
    from omop_core.models import Measurement, Observation

    return {
        'measurement': (Measurement, 'measurement_concept', 'measurement_source_value',
                        'measurement_date', 'measurement_datetime'),
        'observation': (Observation, 'observation_concept', 'observation_source_value',
                        'observation_date', 'observation_datetime'),
    }


def _approved_sources(fields) -> dict[str, list[dict[str, Any]]]:
    """The approved FieldConceptMapping rows of *fields*, in one query.

    ``omop_table`` is stored in whatever casing the seed had (the fixture this
    instance is built from writes ``Observation`` and ``Measurement``), so it is
    normalised the way every other reader normalises it.
    """
    from omop_core.models import FieldConceptMapping
    from omop_core.services.write_descriptor import mapping_target_for

    found: dict[str, list[dict[str, Any]]] = {}
    for row in (FieldConceptMapping.objects.filter(field_name__in=list(fields), status='approved')
                .values('field_name', 'omop_table', 'concept_id', 'source_value', 'concept_code')):
        table = mapping_target_for(row.pop('omop_table'))
        if table not in _FACT_TABLES:
            continue
        found.setdefault(row.pop('field_name'), []).append({**row, 'omop_table': table})
    return found


_PDL1_EVENT_COLUMNS = {
    'measurement': ('measurement_event_id', 'meas_event_field_concept'),
    'observation': ('observation_event_id', 'obs_event_field_concept'),
}


def _pdl1_clone_match(table: str, concept_field: str, source_field: str) -> 'Q':
    """The rows the PD-L1 assay reader takes as an imported clone (#3125).

    The same rules as ``_latest_imported_pdl1_clone``: the resolved LOINC
    names the clone (a non-clone LOINC vetoes a stale source code), a row
    linked to an event is not read, and under the two codes that also carry a
    CPS/IC score only a non-numeric result counts
    (``_pdl1_row_states_clone``).
    """
    from django.db.models import Q
    from omop_core.services.patient_record_service import (
        _PDL1_ASSAY_BY_LOINC, _PDL1_NUMERIC_SCORE_CODES,
    )

    loinc = Q(**{f'{concept_field}__vocabulary_id': 'LOINC'}) & ~Q(
        **{f'{concept_field}__concept_code': ''})

    def names(codes):
        return ((loinc & Q(**{f'{concept_field}__concept_code__in': codes}))
                | (~loinc & Q(**{f'{source_field}__in': codes})))

    # Concept 0 is "no matching concept", which the reader's truthiness
    # check rejects too.
    states_clone = Q(value_as_number__isnull=True) & (
        (Q(value_as_string__isnull=False) & ~Q(value_as_string=''))
        | (Q(value_as_concept__isnull=False) & ~Q(value_as_concept_id=0)))
    event_id, event_concept = _PDL1_EVENT_COLUMNS[table]
    return (names(list(_PDL1_ASSAY_BY_LOINC))
            & (~names(list(_PDL1_NUMERIC_SCORE_CODES)) | states_clone)
            & Q(**{f'{event_id}__isnull': True, f'{event_concept}__isnull': True}))


def _fact_matches(field: str, projection: dict[str, Any],
                  approved: list[dict[str, Any]]) -> dict[str, Q]:
    """A ``Q`` per fact table selecting every row that can answer *field*.

    The sources are the descriptor's projection and the field's approved
    mappings — what derivation's curated pass reads
    (``curated_values_from_snapshot``) — plus the codes a field's own extractor
    reads beyond its mapping (``_fact_codes``).
    """
    from django.db.models import Q

    sources = []
    if projection:
        sources.append((
            projection.get('omop_table'), projection.get('concept_id'),
            projection.get('source_value') or projection.get('concept_code') or projection.get('code')))
    sources.extend(
        (row['omop_table'], row['concept_id'], row['source_value'] or row['concept_code'])
        for row in approved)
    name = _FACT_NAME_FRAGMENTS.get(field)
    models = _fact_models()
    matches: dict[str, Q] = {}
    for table, concept_id, source in sources:
        if table not in _FACT_TABLES or not (concept_id or source):
            continue
        _, concept_field, source_field, _, _ = models[table]
        match = matches.get(table) or Q(pk__in=[])
        if concept_id and source:
            # The pairing the writer and derivation both use: a fact under this
            # concept but another source is another field's answer.
            match |= Q(**{f'{concept_field}_id': concept_id, source_field: source})
        elif concept_id:
            match |= Q(**{f'{concept_field}_id': concept_id})
        else:
            match |= Q(**{source_field: source})
        matches[table] = match
    # A code branch answers from a result; the exact descriptor/mapping
    # witnesses above may read a text column a curated reader converts, so the
    # number requirement belongs to this branch only (#3030 review).
    numeric = Q(value_as_number__isnull=False)
    from omop_core.services.patient_record_service import _LAB_WITNESS_FIELDS
    if field in _LAB_WITNESS_FIELDS and 'measurement' in matches:
        # A lab field's numeric Measurement is the lab readers' to answer, and
        # the witness of `selected_lab_measurements` applies their selection and
        # the unit proof. A raw row they reject (an unprovable unit) must not
        # hold the answer back through the mapping match; a curated reader may
        # still convert the row's text (#3030 review).
        matches['measurement'] &= Q(value_as_string__isnull=False) & ~Q(value_as_string='')
    for code in _fact_codes(field):
        # A field whose own extractor reads the code and the source value a row
        # keeps when the vocabulary that resolves it is not loaded.
        for table in _FACT_TABLES:
            _, concept_field, source_field, _, _ = models[table]
            match = matches.get(table) or Q(pk__in=[])
            match |= (Q(**{f'{concept_field}__concept_code': code})
                      | Q(**{source_field: code})) & numeric
            matches[table] = match
    if field == 'pd_l1_assay':
        for table in _FACT_TABLES:
            matches[table] = (matches.get(table) or Q(pk__in=[])) | _pdl1_clone_match(
                table, *models[table][1:3])
    if name:
        for table, match in matches.items():
            _, concept_field, _, _, _ = models[table]
            matches[table] = match | Q(**{f'{concept_field}__concept_name__icontains': name})
    return matches


def _latest_field_fact(person, field: str, projection: dict[str, Any],
                       approved: list[dict[str, Any]] = ()):
    """The newest stored fact of *field*, as ``(date, datetime)``, or None.

    One query per fact table, whatever the number of sources. A proposal's row
    (confidence set) is not a fact and is left out.
    """
    from django.db.models import F

    newest = None
    models = _fact_models()
    for table, match in _fact_matches(field, projection, approved).items():
        model, _, _, day, moment = models[table]
        rows = (model.objects
                .filter(person=person, is_erroneous=False, confidence__isnull=True)
                .filter(match))
        if field in _FACT_NUMERIC:
            # The extractor answers from a number only; a text-only row of the
            # same concept must not hold every answer back.
            rows = rows.filter(value_as_number__isnull=False)
        row = (rows
               .order_by(F(day).desc(), F(moment).desc(nulls_last=True),
                         f'-{model._meta.pk.name}')
               .values(day, moment).first())
        if row is None:
            continue
        candidate = (row[day], row[moment])
        if newest is None or _fact_order(candidate) > _fact_order(newest):
            newest = candidate
    return newest


def _selected_lab_rows(person, fields) -> dict[str, Any]:
    """The Measurement each lab field's own reader selects (#3030).

    The reader's selection *is* the witness, not another list of codes: a newer
    result filed under an alias, a display name, a historical concept name, or
    one the reader cannot convert still owns its field. Empty when none of
    *fields* is a lab field.
    """
    from omop_core.services.patient_record_service import selected_lab_measurements

    return selected_lab_measurements(person, fields)


def _fact_is_after(fact, submitted_on, submitted_at) -> bool:
    """Whether a ``(date, datetime)`` fact stands after the response was submitted.

    A same-day fact with no moment cannot be ordered, so it does not hold the
    answer back; a fact on a later day always does (#3019).
    """
    day, moment = fact
    if day > submitted_on:
        return True
    return day == submitted_on and moment is not None and moment > submitted_at


def _newer_fields(patch: dict[str, Any], projections: dict[str, dict[str, Any]],
                  groups: dict[str, frozenset[str]], person, record,
                  submitted_on, submitted_at) -> set[str]:
    """The fields of *patch* a newer value already stands for (#3012).

    Two witnesses, both needed: the record's own last change to the field (a
    typed edit or a confirmation, whether or not derivation has read its fact
    back) and the newest stored fact (an import no revision names). Revisions a
    questionnaire wrote are left out: their ``changed_at`` is when the response
    was *applied*, which is later than every other response's submission in a
    backfill and would make the oldest answer win. Response-versus-response
    ordering is the fact's: its moment is the answer's submission.

    For a lab field the fact witness is the row the field's own reader selects
    (``_selected_lab_rows``), so a result filed under a display name, a
    historical concept name, an alias, or one the count, FLC or QTcF reader
    picks by its own rule is seen too (#3030).

    For a current-state (``affirmative_only``) answer a No writes no fact, so
    its dated withdrawal is the witness too, and a same-day fact or withdrawal
    that cannot be ordered keeps the current value (#3030).

    The fields that travel with a dropped one go with it (``_answer_groups``).
    """
    from omop_core.models import RecordRevision
    from omop_core.services.omop_projection import orders_current_state_answer

    newer: set[str] = set()
    if record is not None:
        newer.update(RecordRevision.objects
                     .filter(patient_record=record, field__in=list(patch))
                     .exclude(source=RecordRevision.SOURCE_QUESTIONNAIRE)
                     .filter(changed_at__gt=submitted_at)
                     .values_list('field', flat=True))
    approved = _approved_sources(projections)
    lab_rows = _selected_lab_rows(person, patch)
    # A lab column the answer names need not carry a descriptor projection: the
    # reader's row still orders it (a pair's unit column, a legacy alias).
    # pd_l1_assay's imported clones are read whatever its write recipe, so its
    # fact witness runs without a projection too (#3125).
    for field in (set(projections) | (set(patch) & set(lab_rows))
                  | (set(patch) & {'pd_l1_assay'})):
        projection = projections.get(field)
        affirmative = orders_current_state_answer(field, projection)
        # A clear is ordered by `_own_clears_only`, except a current-state
        # Unknown, which the withdrawal witness below orders (#3030).
        if field in newer or (patch.get(field) is None and not affirmative):
            continue
        if affirmative:
            # A current-state answer has its own witness, which orders by
            # instant and keeps an unorderable same-day value (#3030).
            from omop_core.services.omop_projection import affirmative_answer_stands_after
            if affirmative_answer_stands_after(
                    person, field, projection, submitted_on, submitted_at,
                    answer=patch.get(field)):
                newer.add(field)
            continue
        fact = (_latest_field_fact(person, field, projection, approved.get(field, ()))
                if projection or field == 'pd_l1_assay' else None)
        row = lab_rows.get(field)
        if row is not None:
            # The row the field's own reader selects, which may be unusable in
            # its unit (the record then shows an explicit unknown). The fact
            # witness above reads concepts and sources; this one reads the
            # reader's selection, so a display-name, historical-name, count,
            # FLC or QTcF result is seen too (#3030).
            selected_fact = (row.measurement_date, row.measurement_datetime)
            if fact is None or _fact_order(selected_fact) > _fact_order(fact):
                fact = selected_fact
        if fact is not None and _fact_is_after(fact, submitted_on, submitted_at):
            newer.add(field)
    dropped: set[str] = set()
    for field in newer:
        dropped |= groups.get(field, frozenset({field}))
    return dropped


def _release_companion_pins(record, patch) -> None:
    """Let derivation own a day whose fact this response has just written.

    ``ecog_assessment_date`` has no projection of its own, so a pending marker
    on it can never be acknowledged; left behind, it shows the answered day
    beside a later typed score on every refresh (#3012). While its principal
    stays pending (no projection, or a failed one) the day stays with it: they
    are one answer.
    """
    pending = set(record.user_edited_fields or ())
    released = {day for principal, day in _FACT_DAY_COMPANIONS.items()
                if principal in patch and day in pending and principal not in pending}
    if released:
        record.user_edited_fields = sorted(pending - released)
        record.save(update_fields=['user_edited_fields'])


def _as_tri_state(value):
    """*value* as the record serializer stores a yes/no answer: True, False or None.

    The serializer's own rule (a nullable ``BooleanField``), so the witness
    sees what is stored. Anything it would not read as a boolean is left as it
    is, for the serializer to refuse."""
    from rest_framework.exceptions import ValidationError
    from rest_framework.fields import BooleanField

    try:
        return BooleanField(allow_null=True).to_internal_value(value)
    except ValidationError:
        return value


def _own_clears_only(mapping: dict[str, Any], patch: dict[str, Any], record, identity, submitted_at,
                     ordered: frozenset[str] = frozenset()) -> dict[str, Any]:
    """``patch`` with each field it clears kept only where the record's value is
    the patient's own and older than the response: the last change to it was
    theirs, to what it holds now, before ``submitted_at``. A value from anyone
    else (a clinician, an import) stays, with its precision, and so does one
    written since (a later questionnaire, when an older response is applied again).

    *ordered* fields (a current-state answer, #3030) keep the ownership rule
    but not the write-time rule: a revision's time is when a response was
    applied, not answered, and the withdrawal witness orders them by
    submission instead."""
    from omop_core.models import RecordRevision

    precision_of = {r['field']: r['precision_field'] for r in mapping.get('record', []) if r.get('precision_field')}
    kept = dict(patch)
    for field_name, value in patch.items():
        if value is not None or field_name in precision_of.values() or record is None:
            continue
        now = getattr(record, field_name, None)
        if now is None or now == '':
            continue  # nothing to clear
        last = RecordRevision.objects.filter(patient_record=record, field=field_name).order_by('-changed_at', '-pk').first()
        if (last is None or last.changed_by != str(identity.pk) or last.new_value != str(now)
                or (field_name not in ordered and last.changed_at > submitted_at)):
            kept.pop(field_name)
            if field_name in precision_of:
                kept.pop(precision_of[field_name], None)
    return kept


def _clear_own_progression(person, line_number: int, episode, response) -> None:
    """Remove when the disease came back after this line, as the patient had
    said it (typed patient self-report); a clinical progression stays, and so
    does the line's whole progression when a response submitted after this one
    has written the line (this one is being applied again)."""
    from omop_core.services.episode_service import _line_observations
    from omop_core.services.omop_projection import PATIENT_SELF_REPORT_TYPE

    if _newer_response_wrote(getattr(episode, 'detail', None), response):
        return
    _line_observations(person, f'LOT-{line_number}-progression', episode, False).filter(
        observation_type_concept_id=PATIENT_SELF_REPORT_TYPE).delete()


def _retract_removed_lines(person, mapping: dict[str, Any], given: list[dict[str, Any]], response) -> list[int]:
    """Retract the patient's own lines that the mapping numbers (for the cancer
    each rule names) and an update did not give, and that this questionnaire
    wrote (one of the patient's responses to it is among the line's sources).
    A line another questionnaire added (a check-in's next line, perhaps after
    the update started) is not this update's to take out; nor is a line from
    the EHR or a clinician (_writable_line). Retracting keeps the row for audit."""
    from prolog_surveys.models import SurveyResponse

    from omop_core.services.episode_service import retract_therapy_line
    from omop_core.signals import suppress_patient_record_refresh

    from omop_core.services.therapy_errors import TherapyLineValidationError

    # By the rule that gave each line: apply_response may drop a line's cancer
    # (a record naming none yet), so the line's own fields cannot say which rule.
    kept = {line['index'] for line in given}
    removed = [(rule.get('disease'), rule['line']) for index, rule in enumerate(mapping.get('therapy_lines', []))
               if isinstance(rule.get('line'), int) and index not in kept]
    from omop_core.services.disease_episodes import primary_disease_slug

    if not primary_disease_slug(person):
        # As the lines were written: a record naming no cancer yet files them all
        # under the primary cancer, whichever it becomes.
        removed = [(None, number) for _, number in removed]
    existing: dict[str | None, dict[int, Any]] = {}
    mine: set[str] | None = None
    retracted = []
    with suppress_patient_record_refresh():
        for disease, number in removed:
            if disease not in existing:
                try:
                    existing[disease] = _existing_lines(person, disease)
                except TherapyLineValidationError:
                    existing[disease] = {}  # a cancer the record does not have: nothing to take out
            episode = existing[disease].get(number)
            if episode is None or not _writable_line(person, {'line_number': number, 'disease': disease}):
                continue
            if mine is None:
                mine = {str(pk) for pk in SurveyResponse.objects.filter(
                    participant_id=person.person_id, survey_version__survey=response.survey_version.survey,
                ).values_list('pk', flat=True)}
            sources = getattr(getattr(episode, 'detail', None), 'source_references', None) or []
            if not any(reference.split(':', 1)[0] in mine for reference in sources):
                continue
            if _newer_response_wrote(getattr(episode, 'detail', None), response):
                # A later answer wrote the line; this older update is a retry or
                # a backfill applied out of order and does not take it out (#3012).
                continue
            retract_therapy_line(person, episode)
            retracted.append(number)
    return retracted


def _write_detail(episode, detail: dict[str, Any], reference: str) -> None:
    """The line's detail: what this response says (a field it does not give
    keeps its value), and that this response wrote the line."""
    from omop_oncology.models import TherapyLineDetail

    row, _ = TherapyLineDetail.objects.select_for_update().get_or_create(episode=episode)
    for name, value in detail.items():
        setattr(row, name, value)
    if reference not in row.source_references:
        row.source_references = [*row.source_references, reference]
    row.save()


def _existing_line(person, line: dict[str, Any]):
    """The line the mapping would write, or None (a cancer the record lacks too)."""
    from omop_core.services.episode_service import _find_line, _line_parent
    from omop_core.services.therapy_errors import TherapyLineValidationError

    try:
        parent, primary = _line_parent(person, line.get('disease'), None)
    except TherapyLineValidationError:
        return None
    return _find_line(person, line['line_number'], parent, primary)


def _line_is_writable(existing) -> bool:
    """Whether a mapping may write this line: a new one, or one the patient
    reported (typed patient self-report, or asserted by a questionnaire). A line
    from the EHR or a clinician is never overwritten by an answer."""
    from omop_core.services.omop_projection import PATIENT_SELF_REPORT_TYPE

    if existing is None:
        return True
    asserted = getattr(getattr(existing, 'assertion', None), 'source', None)
    return existing.episode_type_concept_id == PATIENT_SELF_REPORT_TYPE or asserted == QUESTIONNAIRE


def _writable_line(person, line: dict[str, Any]) -> bool:
    """Whether a mapping may write this line (see ``_line_is_writable``)."""
    return _line_is_writable(_existing_line(person, line))


def _response_writers(detail) -> set[uuid.UUID]:
    """The responses whose answers wrote a line: its ``<response>:line-N`` references."""
    writers = set()
    for reference in getattr(detail, 'source_references', None) or []:
        try:
            writers.add(uuid.UUID(str(reference).split(':', 1)[0]))
        except (ValueError, AttributeError):
            continue  # not a response's reference
    return writers


def _newer_response_wrote(detail, response) -> bool:
    """Whether a response submitted after *response* wrote this line.

    A retry or a backfill applied out of submission order writes the same line
    again; the later answer is the line, so this one leaves it alone (#3012).
    """
    from prolog_surveys.models import SurveyResponse

    writers = _response_writers(detail)
    writers.discard(response.pk)
    if not writers:
        return False
    return SurveyResponse.objects.filter(
        pk__in=writers, submitted_at__gt=response.submitted_at).exists()


def run_response(response_id) -> None:
    """Apply a response's mapping by id (the task, or inline): a failure is
    logged with the command that retries it, and never raised."""
    from prolog_surveys.models import SurveyResponse

    try:
        response = SurveyResponse.objects.select_related('survey_version__survey').get(pk=response_id)
    except SurveyResponse.DoesNotExist:
        # Erased after it was submitted (the member closed their account or
        # withdrew their record's permission): there is nothing to write.
        logger.info('survey_record_mapping: response %s no longer exists; nothing to write', response_id)
        return
    try:
        apply_response(response)
    except Exception:
        logger.exception(
            'survey_record_mapping: response %s was not written to the record; '
            'retry with `manage.py apply_record_mappings --response %s`', response_id, response_id,
        )


def on_response_saved(sender, instance, created, update_fields=None, **kwargs):
    """post_save of a PROlog response: when a response to a mapped survey
    becomes submitted (created submitted, or saved with its status), apply its
    mapping once the save commits, on a worker when there is one. Any other save
    of a submitted response (an admin edit, a script) applies nothing, so it
    never writes old answers over newer edits; ``apply_record_mappings`` does
    that on purpose."""
    from django.conf import settings as django_settings
    from prolog_surveys.models import ResponseStatus

    if instance.status != ResponseStatus.SUBMITTED:
        return
    if not created and (update_fields is None or 'status' not in update_fields):
        return
    if not mapping_dirs():
        return
    response_id = str(instance.pk)

    def apply():
        if getattr(django_settings, 'CELERY_BROKER_URL', ''):
            from patient_portal.tasks import apply_record_mapping_task

            apply_record_mapping_task.delay(response_id)
        else:
            run_response(response_id)

    transaction.on_commit(apply)


def reset_cache() -> None:
    """Forget loaded mappings (tests, and a deployment that changed its files)."""
    _load.cache_clear()


__all__ = [
    'Applied', 'MappingError', 'answer_date', 'apply_response', 'check_against_definition', 'run_response',
    'check_mapping', 'mapping_for', 'mappings', 'on_response_saved', 'record_patch', 'reset_cache',
    'therapy_lines',
]
