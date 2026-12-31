"""
provenance_service.py — Per-(row, field) OMOP provenance lookup.

Given a Person and a PatientRecord field name, returns the OMOP rows behind the
field's value (#3081).

The rows listed are **candidate source rows**: the rows a derivation of this
field looks at, read through the same snapshot derivation reads (entered-in-error
and provisional rows left out, cleared history hidden, measurement values read in
``unit_source_value``'s unit, a secondary cancer's linked facts kept out).

A row is marked ``selected`` only when it is shown to supply the current value:
the derivation's own extractors are run over that snapshot with tracing on, say
which row they read, and the value they read must equal the one the record holds.
Anything else (a pending edit, a stale record, a formula, a composite of several
inputs) leaves the rows unmarked.

The list is capped at ``MAX_ROWS``, from the end the field's selection rule
looks at (the oldest rows for an ``earliest`` field, otherwise the newest), and
never drops a row an extractor read; ``truncated_keeps`` says which end was kept.

``sct_date`` and the genomic fields keep their own, older rule: the mark is the
stored history's winner (or the asserted finding), whatever the record holds; a
pending edit is reported beside it as ``pending_edit``.

Nothing is written.
"""

from __future__ import annotations

import copy
import dataclasses
import decimal
from datetime import date, datetime, timezone as dt_timezone
from typing import Any

from omop_core.models import (
    ConditionOccurrence,
    Death,
    DrugExposure,
    FieldFormula,
    Measurement,
    Observation,
    PatientRecord,
    Person,
    ProcedureOccurrence,
)
from omop_core.services import omop_row_pages
from omop_core.services.mappings import WEARABLE_TYPE_CONCEPT_ID
from omop_core.services.provenance_registry import FieldProvenance, get_registry

MAX_ROWS = 20

#: Composites computed from their constituents' stored record values, so the row
#: behind a constituent value is also behind the composite. The others
#: (CRAB, SLiM, measurable disease, TP53) select their inputs their own way.
_COMPOSITES_OVER_RECORD_VALUES = frozenset({
    'bmi', 'hr_status', 'metastatic_status', 'renal_adequacy_status',
})

#: Fields the registry lists with no way to match their rows.
_EXTRA_SOURCE_VALUES = {
    'stem_cell_transplant_history': ('mm-sct-history',),
    'sct_eligibility': ('mm-sct-eligibility',),
    'cytogenetic_markers': ('mm-cytogenetic-markers',),
}

#: Registry entries whose rows are only the ones the derivation picked out of the
#: patient's conditions (by SNOMED hierarchy), not every condition.
_TRACE_ONLY_FIELDS = frozenset({'active_infection_status', 'active_malignancies'})

_OMOP_TAB_TABLES = {
    'Measurement': 'measurements',
    'Observation': 'observations',
    'ConditionOccurrence': 'condition_occurrences',
    'DrugExposure': 'drug_exposures',
    'ProcedureOccurrence': 'procedure_occurrences',
    'Death': 'death',
}


def get_field_provenance(person: Person, field_name: str) -> dict[str, Any] | None:
    """Return the OMOP rows behind a PatientRecord field value.

    Returns None if the field has no OMOP source lookup.
    """
    return get_fields_provenance(person, [field_name])[field_name]


def get_fields_provenance(
    person: Person, field_names: list[str]
) -> dict[str, dict[str, Any] | None]:
    """Bulk provenance lookup for multiple fields.

    The PatientRecord, the registry and the OMOP snapshot are read once and
    shared across the fields.
    """
    lookup = _Lookup(person)
    results: dict[str, dict[str, Any] | None] = {}
    for name in field_names:
        entry = lookup.entry(name)
        results[name] = None if entry is None else lookup.build(name, entry)
    return results


def traceable_fields() -> list[str]:
    """The PatientRecord fields that have an OMOP source lookup.

    What the patient page offers a "source rows" control on. A fixed, small
    number of queries and no patient data: a field with no entry here has no
    OMOP source this module can read.
    """
    registry = get_registry()
    names = set(registry) | set(_alias_fields(registry)) | set(_extractor_entries())
    names |= set(_curated_mappings())
    return sorted(names)


# ---------------------------------------------------------------------------
# Which rows a field can come from
# ---------------------------------------------------------------------------


def _alias_fields(registry) -> dict[str, str]:
    """``{legacy alias: canonical lab field}`` for canonicals the registry knows."""
    from omop_core.services.patient_record_service import _LAB_FIELD_ALIASES
    return {alias: canonical
            for canonical, aliases in _LAB_FIELD_ALIASES.items() if canonical in registry
            for alias in aliases}


def _extractor_entries() -> dict[str, FieldProvenance]:
    """Entries for fields the extractors derive from their own code tables."""
    from omop_core.services.patient_record_service import (
        _ASSERTION_DETAIL_FIELDS, _ASSERTION_FIELDS, _BEHAVIOR_MEASUREMENT_FIELDS,
        _INFECTION_RESULT_CODES, _TOBACCO_STATUS_CODES,
    )

    def entry(table, codes, extractor):
        return FieldProvenance(
            omop_table=table, lookup_strategy='loinc', concept_codes=list(codes),
            source_values=list(codes), extractor=extractor, selection_rule='latest',
            description=f"Latest {table.replace(',', ' or ')} row coded {', '.join(codes)}",
        )

    entries = {}
    for code, (field, _) in _BEHAVIOR_MEASUREMENT_FIELDS.items():
        entries[field] = entry('Measurement', [code], '_get_behavior_data')
    for code, (field, _) in _ASSERTION_FIELDS.items():
        entries[field] = entry('Measurement,Observation', [code], '_get_assertion_data')
        detail = _ASSERTION_DETAIL_FIELDS.get(code)
        if detail:
            entries[detail] = entry('Measurement,Observation', [code], '_get_assertion_data')
    entries['pregnancy_test_date'] = entry(
        'Measurement,Observation', ['2106-3'], '_get_assertion_data')
    for field, codes in _INFECTION_RESULT_CODES.items():
        entries[field] = entry('Measurement', codes, '_get_infection_data')
    for field in ('no_tobacco_use_status', 'tobacco_use_details'):
        entries[field] = entry('Observation', _TOBACCO_STATUS_CODES, '_get_behavior_data')
    return entries


def _curated_mappings() -> dict[str, dict]:
    """``{field: approved mapping}`` for the mappings derivation reads rows through."""
    from omop_core.services.omop_projection import curated_read_mappings, curated_readable_fields
    from omop_core.services.write_descriptor import mapping_target_for
    return {
        mapping['field_name']: mapping
        for mapping in curated_read_mappings(curated_readable_fields())
        if mapping_target_for(mapping['omop_table']) in ('measurement', 'observation')
    }


def _mapping_keys(mapping) -> set[tuple[str, int, str]]:
    """``(table, concept_id, source value)`` of a mapping and its additional concepts."""
    from omop_core.services.write_descriptor import mapping_target_for
    table = mapping_target_for(mapping['omop_table']).title()
    keys = {(table, mapping['concept_id'],
             mapping['source_value'] or mapping['concept__concept_code'])}
    for key in mapping['extra_keys'] or ():
        concept_id, _, source = key.partition('|')
        keys.add((table, int(concept_id), source))
    return keys


# ---------------------------------------------------------------------------
# One request's lookup
# ---------------------------------------------------------------------------


class _Lookup:
    def __init__(self, person: Person):
        self.person = person
        self.record = PatientRecord.objects.filter(person=person).first()
        self.registry = get_registry()
        self._mappings = None
        self._derivation = None
        self._device_codes = None

    @property
    def mappings(self) -> dict[str, dict]:
        if self._mappings is None:
            self._mappings = _curated_mappings()
        return self._mappings

    def entry(self, field: str) -> FieldProvenance | None:
        if field in self.registry:
            return self.registry[field]
        canonical = _alias_fields(self.registry).get(field)
        if canonical:
            return dataclasses.replace(
                self.registry[canonical], description=f'Copy of {canonical}')
        extractor_entry = _extractor_entries().get(field)
        if extractor_entry:
            return extractor_entry
        mapping = self.mappings.get(field)
        if mapping:
            return FieldProvenance(
                omop_table=mapping['omop_table'].title(), lookup_strategy='mapping',
                extractor='curated_values_from_snapshot', selection_rule='latest',
                description='Latest row of the approved field concept mapping',
            )
        return None

    def build(self, field: str, entry: FieldProvenance) -> dict[str, Any]:
        record = self.record
        current = getattr(record, field, None) if record else None
        total = None
        keeps: set[str] = set()   # the end kept by each list that was cut
        if field == 'sct_date':
            totals: list[int] = []
            rows = self._enrich(_lookup_sct(self.person, totals))
            total = totals[0]
            if total > len(rows):
                keeps.add('newest')
        elif entry.lookup_strategy == 'genomics':
            rows = self._enrich(_lookup_genomics(self.person, field))
        elif entry.selection_rule == 'composite' and entry.constituent_fields:
            rows, total, keeps = self._composite(field, entry)
        else:
            rows, total = self._rows(field, entry)
            if total > len(rows):
                keeps.add(_kept_end(entry))

        pending = bool(record) and field in (record.user_edited_fields or [])
        if any(row['selected'] for row in rows):
            status = 'identified'
        elif pending:
            status = 'pending_edit'
        elif rows:
            status = 'candidates'
        else:
            status = 'no_rows'

        return {
            'field': field,
            'current_value': _serialize_value(current),
            'derivation_version': record.derivation_version if record else None,
            'derived_at': record.derived_at.isoformat() if record and record.derived_at else None,
            'selection_rule': entry.selection_rule,
            'description': entry.description,
            'selection_status': status,
            'pending_edit': pending,
            'total_rows': len(rows) if total is None else total,
            'truncated': bool(keeps),
            'truncated_keeps': None if not keeps else keeps.pop() if len(keeps) == 1 else 'mixed',
            'source_rows': rows,
        }

    # -- the derivation's picture -------------------------------------------

    @property
    def derivation(self) -> '_Derivation':
        if self._derivation is None:
            self._derivation = _Derivation(self.person, self.record)
        return self._derivation

    def _candidates(self, field: str, entry: FieldProvenance) -> tuple[list, set, set]:
        """``(rows, keys of the rows that supply the current value, keys of the
        rows an extractor read)``; model instances. The last includes the first,
        and also names rows whose value the record no longer holds."""
        derivation = self.derivation
        snapshot = derivation.snapshot
        winners = derivation.winners.get(field, ())
        found: dict[tuple, Any] = {}

        def add(row):
            if not getattr(row, 'is_erroneous', False):
                found[_row_key(row)] = row

        codes = set(entry.concept_codes or ())
        sources = set(entry.source_values or ()) | set(_EXTRA_SOURCE_VALUES.get(field, ()))
        patterns = [p.lower() for p in entry.concept_name_patterns or ()]
        mapping = self.mappings.get(field)
        keys = _mapping_keys(mapping) if mapping else set()

        from omop_core.services.clinical_input_contract import RECIPES
        clinical_input = field in RECIPES

        tables = {t.strip() for t in entry.omop_table.split(',')} | {key[0] for key in keys}
        for table, rows in (('Measurement', snapshot.measurements),
                            ('Observation', snapshot.observations)):
            if table not in tables:
                continue
            prefix = table.lower()
            if clinical_input and table == 'Observation':
                # The raw history of a clinical input, cleared answers included.
                rows = snapshot.clinical_input_observations
            for row in rows:
                concept = getattr(row, f'{prefix}_concept')
                source = getattr(row, f'{prefix}_source_value')
                code = concept.concept_code if concept else None
                name = ((concept.concept_name if concept else '') or '').lower()
                if (code in codes or source in sources or source in codes
                        or any(p in name for p in patterns)
                        or (table, getattr(row, f'{prefix}_concept_id'), source) in keys):
                    add(row)
        if field not in _TRACE_ONLY_FIELDS:
            if 'ConditionOccurrence' in tables and entry.lookup_strategy == 'condition':
                for row in snapshot.conditions:
                    add(row)
            if 'DrugExposure' in tables:
                for row in snapshot.drug_exposures:
                    add(row)
            if 'ProcedureOccurrence' in tables:
                for row in snapshot.procedures:
                    add(row)
        if 'Death' in tables:
            if snapshot.death:
                add(Death.objects.get(pk=snapshot.death.pk))
            if snapshot.death_date_assertion:
                add(snapshot.death_date_assertion)
        if field == 'cytogenetic_markers':
            for row in snapshot.cytogenetic_observations:
                add(row)

        for row in winners:
            if isinstance(row, Death):
                row = Death.objects.get(pk=row.pk)
            add(row)

        traced = {_row_key(row) for row in winners} & set(found)
        selected = traced if derivation.matches(field) else set()
        return list(found.values()), selected, traced

    def _rows(self, field, entry) -> tuple[list[dict], int]:
        rows, selected, traced = self._candidates(field, entry)
        return self._serialize(rows, selected, traced, _kept_end(entry)), len(rows)

    def _composite(self, field, entry) -> tuple[list[dict], int, set[str]]:
        """The rows of every constituent, each tagged with the one it feeds."""
        out: list[dict] = []
        total = 0
        keeps: set[str] = set()
        # A stated answer for the composite itself (a recorded CRAB assertion).
        winners = self.derivation.winners.get(field, ())
        if winners and self.derivation.matches(field):
            stated = [row for row in winners if not getattr(row, 'is_erroneous', False)]
            keys = {_row_key(row) for row in stated}
            out += self._serialize(stated, keys, keys, 'newest')
            total += len(stated)

        constituents = []
        for name in entry.constituent_fields:
            sub = self.entry(name)
            if sub is None:
                continue
            if sub.lookup_strategy == 'genomics':
                constituents.append((name, sub, None))
            else:
                constituents.append((name, sub, self._candidates(name, sub)))
        marked = self._inputs_to_mark(field, {
            name: found[1] for name, _, found in constituents if found is not None})

        for name, sub, found in constituents:
            if found is None:
                rows = self._enrich(_lookup_genomics(self.person, name))
                for row in rows:
                    row['selected'] = False
                count = len(rows)
            else:
                candidates, selected, traced = found
                if name not in marked:
                    selected = set()
                rows = self._serialize(candidates, selected, traced, _kept_end(sub))
                count = len(candidates)
                if count > len(rows):
                    keeps.add(_kept_end(sub))
            for row in rows:
                row['constituent_field'] = name
            out += rows
            total += count
        return out, total, keeps

    def _inputs_to_mark(self, field: str, confirmed: dict[str, set]) -> set[str]:
        """The constituents whose confirmed rows also supply the composite's value.

        None unless the composite is shown to be what its inputs give: it is one
        computed from stored record values, it is neither a pending edit nor a
        formula's result, recomputing it gives the value the record holds (so a
        stale record marks nothing), and every input the computation used has a
        confirmed row.
        """
        record = self.record
        if (record is None or field not in _COMPOSITES_OVER_RECORD_VALUES
                or field in (record.user_edited_fields or [])
                or FieldFormula.objects.filter(field_name=field, is_active=True).exists()
                or not _recomputes_to_stored(record, field)):
            return set()
        used = _inputs_used(record, field)
        return used if all(confirmed.get(name) for name in used) else set()

    # -- serialization ------------------------------------------------------

    def _serialize(self, rows, selected, traced, keep: str) -> list[dict]:
        """Capped at ``MAX_ROWS``, keeping the *keep* end (``newest`` or ``oldest``),
        which is listed first. A row an extractor read is never dropped, so a
        value drawn from more rows than that lists them all."""
        ordered = sorted(rows, key=_recency, reverse=keep == 'newest')
        must = selected | traced
        spare = max(0, MAX_ROWS - sum(_row_key(row) in must for row in ordered))
        shown = []
        for row in ordered:
            if _row_key(row) in must:
                shown.append(row)
            elif spare:
                shown.append(row)
                spare -= 1
        return [self._row(row, _row_key(row) in selected) for row in shown]

    def _row(self, row, selected: bool) -> dict:
        if isinstance(row, Measurement):
            return self._result_row(row, 'measurement', selected)
        if isinstance(row, Observation):
            return self._result_row(row, 'observation', selected)
        if isinstance(row, ConditionOccurrence):
            return self._event_row(row, 'condition', 'condition_start_date',
                                   'condition_start_datetime', 'condition_end_date', selected)
        if isinstance(row, DrugExposure):
            return self._event_row(row, 'drug', 'drug_exposure_start_date',
                                   'drug_exposure_start_datetime', 'drug_exposure_end_date', selected)
        if isinstance(row, ProcedureOccurrence):
            return self._event_row(row, 'procedure', 'procedure_date',
                                   'procedure_datetime', None, selected)
        return {
            'table': 'Death', 'id': row.pk, 'concept_id': None, 'concept_name': None,
            'concept_code': None, 'vocabulary_id': None, 'source_value': None,
            'value': _iso(row.death_date), 'unit': None, 'date': _iso(row.death_date),
            'datetime': _iso(getattr(row, 'death_datetime', None)), 'selected': selected,
            'focus': _focus('Death', 0, None, False),
        }

    def _result_row(self, row, prefix, selected) -> dict:
        table = prefix.title()
        concept = getattr(row, f'{prefix}_concept')
        unproven = bool(getattr(row, 'value_unproven', False))
        value = None
        if not unproven:
            value = row.value_as_number
            if value is None:
                value = row.value_as_string or None
            if value is None and row.value_as_concept_id:
                value = row.value_as_concept.concept_name
            if value is None:
                value = row.value_source_value or None
        unit = row.unit_source_value or (row.unit_concept.concept_code if row.unit_concept_id else None)
        concept_id = getattr(row, f'{prefix}_concept_id')
        source = getattr(row, f'{prefix}_source_value')
        out = {
            'table': table, 'id': row.pk, 'concept_id': concept_id,
            **_concept_fields(concept),
            'source_value': source, 'value': _serialize_value(value), 'unit': unit,
            'date': _iso(getattr(row, f'{prefix}_date')),
            'datetime': _iso(getattr(row, f'{prefix}_datetime')),
            'selected': selected,
            'focus': _focus(table, concept_id, source, self._is_device(table, row, prefix)),
        }
        if unproven:
            out['value_unproven'] = True
        return out

    def _event_row(self, row, prefix, date_attr, datetime_attr, end_attr, selected) -> dict:
        table = type(row).__name__
        concept = getattr(row, f'{prefix}_concept')
        concept_id = getattr(row, f'{prefix}_concept_id')
        source = getattr(row, f'{prefix}_source_value')
        fields = _concept_fields(concept)
        out = {
            'table': table, 'id': row.pk, 'concept_id': concept_id, **fields,
            'source_value': source, 'value': fields['concept_name'] or source, 'unit': None,
            'date': _iso(getattr(row, date_attr)),
            'datetime': _iso(getattr(row, datetime_attr)),
            'selected': selected,
            'focus': _focus(table, concept_id, source, False),
        }
        if end_attr:
            out['end_date'] = _iso(getattr(row, end_attr))
        if isinstance(row, DrugExposure):
            out['start_date'] = out['date']   # the key this endpoint first gave drug rows
        return out

    def _is_device(self, table, row, prefix) -> bool:
        """Whether the OMOP tab files this concept-0 row in a wearable's group."""
        if getattr(row, f'{prefix}_concept_id') != 0:
            return False
        if getattr(row, f'{prefix}_type_concept_id') != WEARABLE_TYPE_CONCEPT_ID:
            return False
        if self._device_codes is None:
            self._device_codes = omop_row_pages.device_codes_held(self.person)
        return getattr(row, f'{prefix}_source_value') in self._device_codes[f'{prefix}s']

    def _enrich(self, rows: list[dict]) -> list[dict]:
        """Give the SCT and genomics lookups' rows the columns every row carries."""
        by_table: dict[str, list[int]] = {}
        for row in rows:
            by_table.setdefault(row['table'], []).append(row['id'])
        stored = {}
        for table, model in (('Measurement', Measurement), ('Observation', Observation)):
            if table in by_table:
                prefix = table.lower()
                for item in model.objects.filter(pk__in=by_table[table]).select_related(
                        f'{prefix}_concept'):
                    stored[table, item.pk] = item
        for row in rows:
            item = stored.get((row['table'], row['id']))
            if item is None:
                continue
            prefix = row['table'].lower()
            concept = getattr(item, f'{prefix}_concept')
            concept_id = getattr(item, f'{prefix}_concept_id')
            source = getattr(item, f'{prefix}_source_value')
            row.update({
                'concept_code': concept.concept_code if concept else None,
                'vocabulary_id': concept.vocabulary_id if concept else None,
                'datetime': _iso(getattr(item, f'{prefix}_datetime')),
                'focus': _focus(row['table'], concept_id, source,
                                self._is_device(row['table'], item, prefix)),
            })
            row['value'] = _serialize_value(row.get('value'))
        return rows


class _Derivation:
    """The extractors run over the snapshot derivation reads, with tracing on."""

    def __init__(self, person: Person, record: PatientRecord | None):
        from omop_core.services import patient_record_service as prs
        from omop_core.services.cancer_details import primary_snapshot
        from omop_core.services.clinical_input_contract import values_from_snapshot
        from omop_core.services.omop_projection import curated_values_from_snapshot

        self.record = record
        snapshot = prs._build_snapshot(person)
        snapshot, linked = primary_snapshot(person, snapshot)
        self.snapshot = snapshot = dataclasses.replace(
            snapshot, trace={}, genomics_cache={}, lab_routing_cache={}, cancer_lines={})
        self.values: dict[str, Any] = {}
        self.winners: dict[str, tuple] = {}

        traced = {
            prs._get_demographics, prs._get_disease_data, prs._get_active_condition_data,
            prs._get_vitals_data, prs._get_biomarker_data, prs._get_staging_data,
            prs._get_behavior_data, prs._get_assertion_data, prs._get_infection_data,
            prs._get_laboratory_data, prs._get_performance_data, prs._get_prior_procedures,
            prs._get_lymphoma_data, prs._get_mm_specific_data, prs._get_sct_cytogenetic_data,
        }
        lab_fields: set[str] = set()
        performance_facts: dict[str, Any] = {}
        # In refresh_patient_record's order, so a later reader wins as it does there.
        for reader in prs._section_readers():
            if reader not in traced:
                continue
            snapshot.trace.clear()
            if reader is prs._get_performance_data:
                values = reader(person, snapshot, facts_out=performance_facts)
            else:
                values = reader(person, snapshot)
            if reader is prs._get_laboratory_data:
                lab_fields = set(values)
            self._take(values)

        # Approved mappings override every extractor but the lab one.
        snapshot.trace.clear()
        # The refresh's own pairing: an older mapped ECOG score does not win.
        curated = curated_values_from_snapshot(
            snapshot, ecog_reference=performance_facts.get('ecog'), pair_ecog=True)
        selected: dict[str, tuple[str, int]] = {}
        clinical = values_from_snapshot(snapshot, selected_sources=selected)
        inputs = {row.pk: row for row in snapshot.clinical_input_observations}
        for field, (_, pk) in selected.items():
            if field in clinical and field != 'sct_date':
                snapshot.trace[field] = (inputs[pk],)
        for field, value in curated.items():
            if field in lab_fields:
                continue
            if field in prs._ANSWER_LINE_FIELDS and value is not None:
                value = prs._answer_line(field, value)
            if record is None or prs._fits_column(record, field, value):
                self.values[field] = value
                self.winners[field] = snapshot.trace.get(field, ())

        # A value copied from the primary cancer's linked facts names no row here.
        for field, value in linked.items():
            self.values[field] = value
            self.winners[field] = ()

    def _take(self, values):
        for field, value in values.items():
            self.values[field] = value
            self.winners[field] = self.snapshot.trace.get(field, ())

    def matches(self, field: str) -> bool:
        """Whether what the traced rows give is what the record holds."""
        from omop_core.services.patient_record_service import _derived_value_matches
        if self.record is None or not self.winners.get(field):
            return False
        return _derived_value_matches(
            field, self.values.get(field), getattr(self.record, field, None))


def _kept_end(entry: FieldProvenance) -> str:
    """Which end of a long history the cap keeps, by the field's selection rule."""
    return 'oldest' if entry.selection_rule == 'earliest' else 'newest'


def _inputs_used(record: PatientRecord, field: str) -> set[str]:
    """The constituents ``_compute_derived_fields`` took *field*'s value from."""
    if field == 'bmi':
        return {'weight', 'height'}
    if field == 'metastatic_status':
        return {'distant_metastasis_stage'}
    if field == 'renal_adequacy_status':
        return {'egfr_ml_min_173m2' if record.egfr_ml_min_173m2 is not None
                else 'serum_creatinine_mg_dl'}
    receptors = ('estrogen_receptor_status', 'progesterone_receptor_status')
    if record.hr_status == 'HR+':
        # One positive receptor is enough; a negative or unknown one decided nothing.
        return {name for name in receptors
                if 'positive' in (getattr(record, name) or '').lower()}
    return set(receptors)


def _recomputes_to_stored(record: PatientRecord, field: str) -> bool:
    """Whether the record's own inputs still give the composite it stores."""
    from omop_core.services.patient_record_service import _compute_derived_fields, _derived_value_matches
    scratch = copy.copy(record)
    setattr(scratch, field, None)   # some composites are left alone without inputs
    _compute_derived_fields(scratch, apply_formulas=False)
    expected, stored = getattr(scratch, field), getattr(record, field)
    if expected is None or stored is None:
        return False
    if field == 'bmi':
        # PatientRecord.save rounds its own BMI to two places, derivation to one.
        return stored == expected or stored == _saved_bmi(record)
    return _derived_value_matches(field, expected, stored)


def _saved_bmi(record: PatientRecord) -> float | None:
    """The BMI ``PatientRecord.save`` computes from this record."""
    if not (record.weight and record.height):
        return None
    weight = float(record.weight) * (0.453592 if record.weight_units == 'lb' else 1.0)
    factor = {'in': 0.0254, 'cm': 0.01, 'm': 1.0, 'meter': 1.0, 'meters': 1.0,
              'metre': 1.0, 'metres': 1.0}.get(record.height_units)
    if factor is None:
        return None
    return round(weight / (float(record.height) * factor) ** 2, 2)


def _row_key(row) -> tuple[str, Any]:
    return type(row).__name__, row.pk


_DATE_ATTRS = (
    ('measurement_date', 'measurement_datetime'),
    ('observation_date', 'observation_datetime'),
    ('condition_start_date', 'condition_start_datetime'),
    ('drug_exposure_start_date', 'drug_exposure_start_datetime'),
    ('procedure_date', 'procedure_datetime'),
    ('death_date', 'death_datetime'),
)


def _recency(row):
    """Date, then datetime (a day-only row after the timed ones), then id."""
    for day_attr, moment_attr in _DATE_ATTRS:
        if hasattr(row, day_attr):
            moment = getattr(row, moment_attr, None)
            if moment is not None and moment.tzinfo is None:
                moment = moment.replace(tzinfo=dt_timezone.utc)
            return (getattr(row, day_attr) or date.min,
                    moment or datetime.min.replace(tzinfo=dt_timezone.utc), row.pk)
    return (date.min, datetime.min.replace(tzinfo=dt_timezone.utc), row.pk)


def _concept_fields(concept) -> dict:
    return {
        'concept_name': concept.concept_name if concept else None,
        'concept_code': concept.concept_code if concept else None,
        'vocabulary_id': concept.vocabulary_id if concept else None,
    }


def _focus(table: str, concept_id, source_value, wearable: bool) -> dict:
    """Where the OMOP tab holds the row: its table, and for a grouped table its group."""
    return {
        'table': _OMOP_TAB_TABLES[table],
        'concept_id': concept_id or 0,
        'source_value': source_value,
        'wearable': wearable,
    }


def _iso(value) -> str | None:
    return value.isoformat() if value else None


# ---------------------------------------------------------------------------
# Lookups with their own authority rules
# ---------------------------------------------------------------------------


def _lookup_genomics(person: Person, field_name: str) -> list[dict]:
    """Trace canonical finding parents and correctly typed component links."""
    from omop_core.services.genomics import (
        _component_codes, _component_field, _measurement_event_concepts, _note_reader, _read_note_text,
    )
    from omop_core.services.patient_record_service import _build_snapshot, _get_genetic_mutations

    snapshot = _build_snapshot(person)
    projection = _get_genetic_mutations(person, snapshot)
    parent_ids = {v['id'] for v in projection.get(field_name, [])
                  if v.get('provenance') == 'asserted' and 'id' in v}
    if not parent_ids:
        return []  # A derived row is not a stored clinical assertion.
    event_ids = set(_measurement_event_concepts().values_list('pk', flat=True))
    reader = _note_reader(snapshot, person.pk)
    codes = _component_codes(snapshot)
    result = []
    for rows, prefix, event_field in (
        (snapshot.measurements, 'measurement', 'meas_event_field_concept_id'),
        (snapshot.observations, 'observation', 'obs_event_field_concept_id'),
    ):
        for row in rows:
            is_parent = prefix == 'measurement' and row.pk in parent_ids
            parent_id = row.pk if is_parent else getattr(row, f'{prefix}_event_id')
            if (not is_parent and (parent_id not in parent_ids
                                   or getattr(row, event_field) not in event_ids)):
                continue
            if not is_parent and not _component_field(row, prefix, codes):
                continue
            concept = getattr(row, f'{prefix}_concept')
            value = row.value_as_number
            if value is None:
                value = _read_note_text(row, parent_id, reader)
            if value is None and row.value_as_concept_id:
                value = row.value_as_concept.concept_name
            result.append({
                'table': prefix.title(), 'id': row.pk,
                'concept_id': concept.pk, 'concept_name': concept.concept_name,
                'value': value, 'unit': row.unit_source_value,
                'date': str(getattr(row, f'{prefix}_date')),
                'selected': True, 'finding_id': parent_id,
                'source_value': getattr(row, f'{prefix}_source_value'),
            })
    return result


def _lookup_sct(person: Person, totals: list[int] | None = None) -> list[dict]:
    """Use derivation's SCT winner; retained history is not a recency contest.

    The list is capped; *totals*, when given, receives the length of the history.
    """
    from datetime import date
    from types import SimpleNamespace
    from django.db.models import Q
    from omop_core.models import FieldConceptMapping
    from omop_core.services.clinical_input_contract import RECIPES, select_sct_source
    from omop_core.services.omop_projection import without_cleared_history
    from omop_core.services.write_descriptor import mapping_target_for

    mapping = (FieldConceptMapping.objects.filter(field_name='sct_date', status='approved')
               .exclude(value_kind='json').values(
                   'omop_table', 'concept_id', 'concept__concept_code', 'source_value',
               ).first())
    canonical = RECIPES['sct_date'][0]
    filters = Q(observation_source_value=canonical)
    target = mapping_target_for(mapping['omop_table']) if mapping else None
    source = (mapping['source_value'] or mapping['concept__concept_code']) if mapping else None
    if target == 'observation':
        filters |= Q(observation_concept_id=mapping['concept_id'], observation_source_value=source)
    observations = list(Observation.objects.filter(person=person, is_erroneous=False, confidence__isnull=True)
                        .filter(filters).select_related('observation_concept')
                        .order_by('-observation_date', '-observation_id'))
    measurements = []
    if target == 'measurement':
        measurements = list(Measurement.objects.filter(
            person=person, is_erroneous=False, confidence__isnull=True,
            measurement_concept_id=mapping['concept_id'],
            measurement_source_value=source,
        ).select_related('measurement_concept').order_by('-measurement_date', '-measurement_id'))
    snapshot = SimpleNamespace(
        observations=without_cleared_history(observations, 'observation'),
        measurements=without_cleared_history(measurements, 'measurement'),
        clinical_input_observations=[row for row in observations if row.observation_source_value == canonical],
    )
    selected_key = select_sct_source(snapshot, mapping).selected_key
    history = [('observation', row) for row in observations] + [('measurement', row) for row in measurements]
    # Cross-table tie-breaks order the display only; they never decide authority.
    history.sort(key=lambda item: (getattr(item[1], f'{item[0]}_date') or date.min,
                                   item[0], item[1].pk), reverse=True)
    if totals is not None:
        totals.append(len(history))
    rows = history[:20]
    selected = next((item for item in history if (item[0], item[1].pk) == selected_key), None)
    if selected is not None and selected not in rows:
        rows[-1] = selected
    result = []
    for table, row in rows:
        result.append({
            'table': table.title(), 'id': row.pk,
            'concept_id': getattr(row, f'{table}_concept_id'),
            'concept_name': getattr(row, f'{table}_concept').concept_name,
            'source_value': getattr(row, f'{table}_source_value'),
            'value': row.value_as_number if row.value_as_number is not None else row.value_as_string,
            'unit': row.unit_source_value, 'date': str(getattr(row, f'{table}_date')),
            'selected': (table, row.pk) == selected_key,
        })
    return result


def _serialize_value(value: Any) -> Any:
    """Ensure the value is JSON-serializable."""
    import decimal

    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (list, dict)):
        return value
    # Fallback for dates etc.
    return str(value)
