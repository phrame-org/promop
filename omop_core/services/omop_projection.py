"""Project PatientRecord edits into today's OMOP facts, retaining earlier days."""
import datetime as _datetime
import logging
from datetime import date

from django.core.exceptions import ValidationError
from django.contrib.postgres.expressions import ArraySubquery
from django.db import transaction
from django.db.models import CharField, OuterRef, Q, Value
from django.db.models.functions import Cast, Coalesce, Concat, NullIf
from django.utils import timezone

from omop_core.models import (
    Concept, ConditionOccurrence, DrugExposure, FieldConceptMapping,
    FieldConceptMappingConcept, Measurement, Observation,
    PatientRecord, Person, ProcedureOccurrence,
)
from omop_core.services.breast_mapping_safety import wrong_breast_field_mappings
from omop_core.services.mappings import CONCEPT_PATIENT_REPORTED_TYPE
from omop_core.services.pk import next_pk
from omop_core.services.receptor_status import (
    RECEPTOR_FIELDS, normalize_receptor_status,
)

logger = logging.getLogger(__name__)

# An explicit empty result stops derivation from falling back to older results.
CLEAR_VALUE = 'PatientRecord:cleared'

# OMOP type concept "Patient self-report" (Type Concept vocabulary).
PATIENT_SELF_REPORT_TYPE = CONCEPT_PATIENT_REPORTED_TYPE

_TARGET_CONFIG = {
    'measurement': (
        Measurement, 'measurement_id', 'measurement_concept_id',
        'measurement_date', 'measurement_type_concept_id',
        'measurement_source_value', 'value_as_number', 'value_as_string',
    ),
    'observation': (
        Observation, 'observation_id', 'observation_concept_id',
        'observation_date', 'observation_type_concept_id',
        'observation_source_value', 'value_as_number', 'value_as_string',
    ),
    'condition': (
        ConditionOccurrence, 'condition_occurrence_id', 'condition_concept_id',
        'condition_start_date', 'condition_type_concept_id',
        'condition_source_value', None, None,
    ),
    'drug_exposure': (
        DrugExposure, 'drug_exposure_id', 'drug_concept_id',
        'drug_exposure_start_date', 'drug_type_concept_id',
        'drug_source_value', None, None,
    ),
    'procedure': (
        ProcedureOccurrence, 'procedure_occurrence_id', 'procedure_concept_id',
        'procedure_date', 'procedure_type_concept_id',
        'procedure_source_value', None, None,
    ),
}


def _is_empty(value):
    return value is None or value == '' or value == [] or value == {}


def _is_length_unit(unit):
    from omop_core.services.canonical_units import UNIT_GROUPS, unit_code
    return unit_code(unit or '') in UNIT_GROUPS['Len']


def _measurement_value_in_unit(row, target_unit):
    """The snapshot row's number in *target_unit*.

    ``_build_snapshot`` rewrites a Measurement's ``value_as_number`` to the
    unit named by ``unit_source_value`` (or the unit concept when it has no
    source spelling), so that is the unit to convert from (#2249). Only a
    length mapping is converted (the reviewed spleen field, #3126); every other
    curated unit keeps its historical behaviour. ``None`` means the unit is not
    proven (neither the source spelling nor the UCUM concept is recognised), or
    a known length unit cannot be converted to the field's unit; the caller
    must not present the number.
    """
    from omop_core.services.canonical_units import (
        UNIT_GROUPS, convert, is_known_unit, unit_code,
    )
    target = unit_code(target_unit)
    lengths = UNIT_GROUPS['Len']
    if target not in lengths:
        # This PR reviews a length field. Other curated units keep their
        # historical read behaviour rather than gain a new conversion rule.
        return row.value_as_number
    source = (row.unit_source_value or '').strip()
    source = unit_code(source) if source else ''
    if not source or not is_known_unit(source):
        # The text spelling may be a hospital's own wording ("millimeters");
        # the recognised UCUM concept is the ETL's other proof.
        concept_unit = (
            row.unit_concept.concept_code
            if (row.unit_concept_id and row.unit_concept is not None
                and row.unit_concept.vocabulary_id == 'UCUM')
            else ''
        )
        source = unit_code(concept_unit) if concept_unit else ''
    if not source or not is_known_unit(source):
        # Neither spelling proves the unit; a length must not be presented as
        # centimetres without one (#2249).
        return None
    if source == target:
        return row.value_as_number
    if source not in lengths:
        return None
    try:
        return convert(row.value_as_number, source, target, 'Len')
    except ValueError:
        return None


def projection_for_descriptor(entry):
    """Use the same recipe and value/unit semantics the editor advertises.

    A computed entry normally has no projection: it follows from inputs stored
    on the record. The one exception is a normalised read-model, such as
    hemoglobin's g/dL value derived from the source pair (#2318): the source is
    what the reader writes, and this entry is what reaches OMOP. Such an entry
    states its projection explicitly and is never a client write target, so the
    writable check does not apply to it.

    A curator's ``read_only`` lock closes the editor, not the record: a
    questionnaire answer is still saved to a locked field, so its fact is too.
    """
    if (not entry or entry.get('clinical_input_contract')
            or entry.get('read_only_for_caller')):
        return None
    normalised_read_model = bool(entry.get('normalised_read_model'))
    if (not normalised_read_model
            and (not (entry.get('writable') or entry.get('read_only'))
                 or entry.get('target') != 'patient_record')):
        return None
    if not entry.get('projection'):
        return None
    projection = {
        **entry['projection'],
        'value_kind': entry.get('value_kind'),
        'unit': entry.get('unit') or entry['projection'].get('unit'),
    }
    if entry.get('multiple'):
        projection['multiple'] = True
    return projection


def _pdl1_mapping_clear_key(snapshot, mapping):
    """The newest clear written under *mapping*'s own table/concept/source."""
    from omop_core.services.patient_record_service import _pdl1_unlinked
    target = (mapping['omop_table'] or '').lower()
    source = mapping['source_value'] or mapping['concept__concept_code']
    if not source:
        return None
    if target == 'observation':
        rows, concept, source_field, date_field, id_field = (
            snapshot.cleared_observations, 'observation_concept_id',
            'observation_source_value', 'observation_date', 'observation_id')
    elif target == 'measurement':
        rows, concept, source_field, date_field, id_field = (
            snapshot.cleared_measurements, 'measurement_concept_id',
            'measurement_source_value', 'measurement_date', 'measurement_id')
    else:
        return None
    best = None
    for row in rows:
        if not _pdl1_unlinked(row, target):
            continue
        if (getattr(row, concept) != mapping['concept_id']
                or getattr(row, source_field) != source):
            continue
        key = (getattr(row, date_field) or date.min, 1,
               getattr(row, id_field) or 0)
        if best is None or key > best:
            best = key
    return best


def _pdl1_unlinked_mapping_row(snapshot, target, mapping, source_value):
    """The newest unlinked row under a preserved recipe's own key.

    A linked row may be newest in the generic index; it is ignored until the
    ownership follow-up, so the recipe's unlinked answer must still be found.
    """
    from omop_core.services.patient_record_service import _pdl1_unlinked
    # Every row under the recipe's key carries its source, so the source
    # index holds them all.
    if target == 'observation':
        rows, concept, source, date_field, id_field = (
            snapshot.obs_by_source.get(source_value) or [],
            'observation_concept_id',
            'observation_source_value', 'observation_date', 'observation_id')
    elif target == 'measurement':
        rows, concept, source, date_field, id_field = (
            snapshot.meas_by_source.get(source_value) or [],
            'measurement_concept_id',
            'measurement_source_value', 'measurement_date', 'measurement_id')
    else:
        return None
    best = None
    for row in rows:
        if not _pdl1_unlinked(row, target):
            continue
        if (getattr(row, concept) != mapping['concept_id']
                or getattr(row, source) != source_value):
            continue
        key = (getattr(row, date_field) or date.min,
               getattr(row, id_field) or 0)
        if best is None or key > best[0]:
            best = (key, row)
    return best[1] if best else None


def _fact_order(row):
    """Newest-first ordering key of a measurement or observation row."""
    return (getattr(row, 'measurement_date', None) or getattr(row, 'observation_date', None) or date.min,
            row.pk)


def curated_readable_fields() -> dict:
    """``{name: model field}`` of the columns an approved mapping may be read into."""
    from omop_core.services.condition_codes import CONDITION_WRITER_FIELDS
    from omop_core.services.patient_record_service import (
        PATIENT_RECORD_OMOP_MAPPED_FIELDS, PERFORMED_PROCEDURE_ROOT_CODES,
        RECORD_ONLY_ANSWER_FIELDS,
    )
    from omop_core.services.write_descriptor import (
        PINNED_PROJECTION_FIELDS, _LIFECYCLE_FIELDS, _WRITE_RECIPE_INCOMPLETE,
        get_serializer_read_only_fields,
    )
    read_only = get_serializer_read_only_fields()
    return {
        field.name: field for field in PatientRecord._meta.concrete_fields
        if field.name in PATIENT_RECORD_OMOP_MAPPED_FIELDS
        and field.name not in RECORD_ONLY_ANSWER_FIELDS
        and field.name not in CONDITION_WRITER_FIELDS
        and field.name not in read_only
        and field.name not in _LIFECYCLE_FIELDS
        and field.name not in _WRITE_RECIPE_INCOMPLETE
        and field.name not in PINNED_PROJECTION_FIELDS
        # Procedure evidence or the patient's own answer decides these (#3066);
        # a scalar fact under a curator's other mapping must not override them.
        and field.name not in PERFORMED_PROCEDURE_ROOT_CODES
        and field.get_internal_type() != 'JSONField'
    }


def curated_read_mappings(field_names):
    """The approved scalar mappings derivation reads for *field_names*.

    One joined mapping lookup is sufficient. The editor descriptor also loads
    choices, units, and unrelated vocabulary recipes that readers do not need
    and that would exceed the full-refresh query budget.
    """
    from omop_core.services.write_descriptor import _DIRECT_MULTI_FIELDS
    return FieldConceptMapping.objects.filter(
        status='approved', field_name__in=field_names,
    ).exclude(wrong_breast_field_mappings()).exclude(value_kind='json').exclude(field_name='cytogenetic_markers', vocabulary_id='SNOMED', concept_code='107675007').exclude(field_name__in=_DIRECT_MULTI_FIELDS).annotate(
        # The field's approved additional concepts (#3008) as "concept|source value"
        # strings, read in this same query so a refresh costs no more of them.
        extra_keys=ArraySubquery(
            FieldConceptMappingConcept.objects.filter(
                mapping=OuterRef('pk'), status='approved',
            ).annotate(key=Concat(
                Cast('concept_id', CharField()), Value('|'),
                Coalesce(NullIf('source_value', Value('')), 'concept__concept_code'),
                output_field=CharField(),
            )).values('key')
        ),
    ).values(
        'field_name', 'omop_table', 'concept_id', 'concept__concept_code', 'source_value',
        'value_kind', 'extra_keys', 'unit', 'concept__vocabulary_id',
    )


def curated_values_from_snapshot(snapshot, *, confirmed_clinical_fields=None,
                                 ecog_reference=None, pair_ecog=False, dates_out=None,
                                 rows_out=None):
    """Read approved scalar mappings during external OMOP refreshes only.

    Direct saves acknowledge successful projections without reading them back.
    Later imports must therefore be able to read approved mappings even when
    the field has no built-in extractor (for example supportive therapy dates).
    All facts come from the snapshot already loaded by that external refresh.

    ``pair_ecog`` is set by the full refresh, with ``ecog_reference`` the
    extractor's newest ECOG fact (a ``(date, value)`` row or None). An approved
    `ecog_performance_status` mapping then obeys it: a strictly older mapping is
    suppressed, and the winning score is dated by its own row (#2996). The
    provisional pass leaves it off, since it has no extractor read to pair a
    proposed score against and must not suppress one.

    ``dates_out``, when given, receives ``field -> (row_date, row_id)`` for every
    value read, so the caller can order it against an extractor's own pick.
    ``rows_out`` receives the indexed candidate row per field, even when a
    later filter rejects the mapping, for a caller that has to check it against
    another rule (the toxicity clear).
    """
    from omop_core.services.patient_record_service import (
        _ASSERTION_DETAIL_FIELDS, _CRAB_LAB_FIELDS,
        _latest_assertion_rows, _latest_blood_count_measurements,
        _lab_routing, _latest_loinc_measurement, _measurement_code, _trace,
        _PDL1_ASSAY_BY_LOINC,
        _pdl1_assay_winner,
    )
    from omop_core.services.clinical_units import (
        BLOOD_COUNT_FIELDS, LEGACY_COUNT_ALIASES, blood_count_projection,
    )
    from omop_core.services.field_write_service import _invert_inverse_assertion
    from omop_core.services.write_descriptor import mapping_target_for

    readable_fields = curated_readable_fields()

    indexed = {}
    for target, rows in (('measurement', snapshot.measurements), ('observation', snapshot.observations)):
        _, _, concept_field, _, _, source_field, _, _ = _TARGET_CONFIG[target]
        by_key = {}
        for row in rows:
            by_key.setdefault((getattr(row, concept_field), getattr(row, source_field)), row)
        indexed[target] = by_key
    from omop_core.services.clinical_input_contract import (
        NEW_INPUT_FIELDS, select_sct_source, values_from_snapshot,
    )
    values = values_from_snapshot(snapshot, confirmed_fields=confirmed_clinical_fields)
    values.pop('sct_date', None)
    if confirmed_clinical_fields is not None:
        confirmed_clinical_fields.discard('sct_date')
    # Assertion fields are answered across both OMOP tables: the latest row
    # wins, and a newer unusable answer deliberately leaves the field unknown.
    # An exact mapping reads only one table, so use the same selected row as
    # the assertion extractor for precedence. A reviewed mapping to another
    # concept is still read when no assertion-code row answers the field.
    assertion_rows = dict(_latest_assertion_rows(snapshot))
    for field, selected in list(assertion_rows.items()):
        detail_field = _ASSERTION_DETAIL_FIELDS.get(selected[2])
        if detail_field:
            assertion_rows.setdefault(detail_field, selected)
    count_dates = {
        field: (row.measurement_date, row.pk)
        for field, row in _latest_blood_count_measurements(snapshot).items()
    }
    mappings = curated_read_mappings(readable_fields)
    sct_mapping = None
    answers_by_concept = None   # read once, and only when a fact needs it
    ecog_mapped_score = False   # an approved mapping's row answered the score
    ecog_mapped_date = None     # ... and its own day, the pair's date
    ecog_mapped_row = None
    for mapping in mappings:
        name = mapping['field_name']
        if name == 'sct_date':
            sct_mapping = mapping
            continue
        source_value = mapping['source_value'] or mapping['concept__concept_code']
        if name in NEW_INPUT_FIELDS:
            # Dedicated decoder owns units, tombstones and invalid latest facts;
            # generic conversion must not resurrect an older mapped result.
            continue
        # The code the winning row states its answer under; an additional concept
        # below can win with another one, whose answer may read the other way round.
        concept_code = mapping['concept__concept_code']
        target = mapping_target_for(mapping['omop_table'])
        if target not in indexed:
            continue
        if name == 'pd_l1_assay' and (
                mapping['concept__vocabulary_id'] == 'LOINC'
                and mapping['concept__concept_code'] in _PDL1_ASSAY_BY_LOINC):
            # A recipe on a clone question is not used for writes, so a row
            # under it is read as an import, which the import selector already
            # ranks at import priority; reading it here as well would give an
            # import the local tie-break. Known exception: a recipe 0413 kept
            # because it already had rows, whose own earlier answers read as
            # the code's clone until they are moved (#3199).
            winner = _pdl1_assay_winner(snapshot)
            if winner is not None:
                values['pd_l1_assay'] = winner[1]
                _trace(snapshot, 'pd_l1_assay', winner[2])
            continue
        if name == 'pd_l1_assay':
            # The extractor has already selected the newest imported or
            # local-mint evidence. A preserved curator recipe writes under its
            # own key, so its newest unlinked row (or clear) competes by date
            # and the winner is carried through for the provisional pass too
            # (#3125). A diagnosis-linked row is ignored until the ownership
            # follow-up and must not hide the unlinked answer behind it.
            row = _pdl1_unlinked_mapping_row(
                snapshot, target, mapping, source_value)
            row_date = None
            if row is not None:
                row_date = (getattr(row, 'measurement_date', None)
                            or getattr(row, 'observation_date', None))
            winner = _pdl1_assay_winner(snapshot)
            if row is None:
                # ``without_cleared_history`` already removed every row a
                # clear hides, so a surviving row is newer than its clear.
                clear_key = _pdl1_mapping_clear_key(snapshot, mapping)
                if clear_key is not None and (
                        winner is None or clear_key > winner[0]):
                    values['pd_l1_assay'] = None
                elif winner is not None:
                    values['pd_l1_assay'] = winner[1]
                    _trace(snapshot, 'pd_l1_assay', winner[2])
                continue
            mapped_key = (row_date or date.min, 1, row.pk)
            if winner is not None and winner[0] > mapped_key:
                values['pd_l1_assay'] = winner[1]
                _trace(snapshot, 'pd_l1_assay', winner[2])
                continue
        else:
            row = indexed[target].get((mapping['concept_id'], source_value))
            for key in mapping['extra_keys'] or ():
                # An approved additional concept feeds the field too (#3008): the
                # latest fact across the primary and these is the field's value.
                extra_id, _, extra_source = key.partition('|')
                extra = indexed[target].get((int(extra_id), extra_source))
                if (extra is not None and name in _CRAB_LAB_FIELDS
                        and target == 'measurement'
                        and _lab_routing(snapshot).get(
                            _measurement_code(extra), (None,))[0] == name):
                    # The lab pass routes it, and reads its unit. Here a
                    # text-only "80" umol/L would become 80 mg/dL (#3423 review).
                    continue
                if extra is not None and (row is None or _fact_order(extra) > _fact_order(row)):
                    row = extra
                    source_value = extra_source
                    concept_code = getattr(extra, f'{target}_concept').concept_code
            row_date = None
            if row is not None:
                row_date = (getattr(row, 'measurement_date', None)
                            or getattr(row, 'observation_date', None))
        if row is None:
            continue
        if rows_out is not None:
            rows_out[name] = row
        selected = assertion_rows.get(name)
        if selected is not None:
            # Only a strictly older approved mapping is suppressed. A mapped
            # row and the selected assertion can share a date on different
            # tables, and their table-local ids are not comparable (separate
            # sequences); deferring to the other table there would silently
            # undo a reviewed same-day edit on the next refresh.
            if (row_date or date.min) < (selected[0] or date.min):
                continue
        if name == 'ecog_performance_status' and pair_ecog:
            # The score and its assessment date are one fact (#2996): the
            # extractor's newest row is read across both tables, so a mapping
            # older than it is suppressed as for an assertion. When the
            # mapping wins, its own row dates the pair (after the loop, so no
            # other mapping can date the score from another fact).
            if (ecog_reference is not None
                    and (row_date or date.min) < (ecog_reference[0] or date.min)):
                continue
        question = {
            'ki67_proliferation_index': '29593-1',
            'test_methodology': '85069-3',
        }.get(name)
        if question:
            latest = _latest_loinc_measurement(snapshot, question)
            if latest and (latest.measurement_date, latest.pk) >= (row_date, row.pk):
                # The extractor has already handled this question, including
                # coded answers, newer source-only results, and explicit clears.
                continue
        count_field = LEGACY_COUNT_ALIASES.get(name, name)
        if count_field in BLOOD_COUNT_FIELDS:
            # Approved question mappings still carry source-scale results.
            if count_dates.get(count_field, (row_date, row.pk)) > (row_date, row.pk):
                continue
            count_dates[count_field] = (row_date, row.pk)
            projected = blood_count_projection(count_field, row)
            values.update(projected)
            for projected_name in projected:
                _trace(snapshot, projected_name, row)
            continue
        value = row.value_as_number if row.value_as_number is not None else row.value_as_string
        # A reviewed assertion code reads through the same strict boolean
        # decoder as the extractor: a numeric 2 is not "yes", and the negation
        # of `bool(2)` would turn unknown into a definite answer (#3070).
        assertion = None
        is_assertion = False
        try:
            from omop_core.services.patient_record_service import (
                _ASSERTION_FIELDS, _assertion_value,
            )
            spec = (_ASSERTION_FIELDS.get(source_value)
                    or _ASSERTION_FIELDS.get(concept_code))
            if spec is not None and spec[0] == name:
                is_assertion = True
                assertion = _assertion_value(row, spec[1])
        except ImportError:
            is_assertion = False
        if (target == 'measurement' and mapping['unit']
                and _is_length_unit(mapping['unit'])):
            # A curated unit is the field's display unit, not the unit the row
            # happens to be stored in (#2249). Convert a proven numeric length
            # before it is shown as cm; a string is not a proven measurement.
            if row.value_as_number is None:
                value = None
            else:
                converted = _measurement_value_in_unit(row, mapping['unit'])
                if converted is None:
                    continue
                value = converted
        if value is None and mapping['value_kind'] == 'concept' and row.value_as_concept_id:
            # A fact that carries the answer as a concept and no text (the
            # ETL's, #1224) reads as the answer that concept stands for, by the
            # same approved decisions the projection writes it from.
            if answers_by_concept is None:
                from omop_core.services.field_value_mappings import answer_values_by_concept
                answers_by_concept = answer_values_by_concept(
                    {m['field_name'] for m in mappings if m['value_kind'] == 'concept'})
            value = answers_by_concept.get(name, {}).get(row.value_as_concept_id)
        if is_assertion:
            if assertion is None:
                # The reviewed answer cannot be decoded (a numeric 2, an empty
                # or unparseable string): unknown, not a negation of bool().
                continue
            value = assertion
        elif value is None:
            continue
        try:
            # The stored row carries the source answer. Invert only when the
            # mapping is the reviewed inverse code for this field; another
            # approved concept already describes the field directly.
            if not is_assertion:
                value = _invert_inverse_assertion(
                    name, value, source_value, concept_code)
                value = readable_fields[name].to_python(value)
            if name in RECEPTOR_FIELDS:
                value = normalize_receptor_status(value, RECEPTOR_FIELDS[name])
                if value is None:
                    continue
            if name == 'cytogenetic_markers':
                from omop_core.services.cytogenetics import (
                    normalise_cytogenetic_markers, read_cytogenetic_summary,
                )
                value = normalise_cytogenetic_markers(read_cytogenetic_summary(row))
            values[name] = value
            if dates_out is not None:
                # The row this value came from, so a caller can order it
                # against its own extractor's pick (#3104).
                dates_out[name] = (row_date, row.pk)
            if name == 'ecog_performance_status':
                ecog_mapped_score = True
                ecog_mapped_date = row_date
                ecog_mapped_row = row
            if name == 'sct_date' and confirmed_clinical_fields is not None:
                # A valid custom source is the final curated winner. Its source
                # evidence, not an older invalid SDK row, resolves pending intent.
                confirmed_clinical_fields.add(name)
            _trace(snapshot, name, row)
        except (ValidationError, ValueError, TypeError):
            continue
    if pair_ecog:
        # One fact, one day. A mapped score is dated by its own row, or by
        # nothing when that row is undated; an extractor fact keeps its own
        # day; and a date a mapping read from another fact never stands beside
        # either (#2996). With no score there is no pair to keep, and a mapped
        # date (a record with no ECOG result) is read as before.
        if ecog_mapped_score:
            values.pop('ecog_assessment_date', None)
            if ecog_mapped_date:
                values['ecog_assessment_date'] = ecog_mapped_date
                _trace(snapshot, 'ecog_assessment_date', ecog_mapped_row)
        elif ecog_reference is not None:
            values.pop('ecog_assessment_date', None)
            if ecog_reference[0]:
                values['ecog_assessment_date'] = ecog_reference[0]
                _trace(snapshot, 'ecog_assessment_date', *ecog_reference[2:])

    sct = select_sct_source(snapshot, sct_mapping)
    if sct.has_value:
        values['sct_date'] = sct.value
    if sct.confirmed and confirmed_clinical_fields is not None:
        confirmed_clinical_fields.add('sct_date')
    return values


def project_field_to_omop(mapping) -> int:
    """Backfill pending user edits, not values already derived from OMOP.

    The pending-field list makes retries idempotent. Lock each record through
    projection and refresh, using the same lock as the PATCH handler.
    """
    from omop_core.services.patient_record_service import refresh_patient_record
    from omop_core.services.write_descriptor import (
        PINNED_PROJECTION_FIELDS, build_writable_field_descriptor,
    )
    from omop_core.services.clinical_input_contract import uses_dedicated_writer

    if mapping.field_name in ('drug_exposure.role', 'drug_exposure.category'):
        # The pending JSON/revision log does not preserve per-attribute fact
        # authorship. Curation cannot turn a patient answer into an EHR fact.
        return 0
    from omop_core.services.condition_codes import CONDITION_WRITER_FIELDS
    if mapping.field_name in CONDITION_WRITER_FIELDS:
        return 0
    if uses_dedicated_writer(mapping.field_name):
        # Curation is not evidence of who authored pending projection values.
        return 0
    from omop_core.services.patient_record_service import PERFORMED_PROCEDURE_ROOT_CODES
    if mapping.field_name in PERFORMED_PROCEDURE_ROOT_CODES:
        # A pending answer here may be a carried legacy Yes (#3066, 0403) whose
        # author is unknown. With no author the backfill would write an EHR
        # procedure dated today that a patient's later No cannot retract.
        return 0
    if mapping.field_name in PINNED_PROJECTION_FIELDS:
        # A reviewed built-in recipe owns these fields. A curator mapping must
        # not re-project a pending current-state answer: the backfill has no
        # author, so it would write the recipe type and could take over a
        # clinical fact (#5521).
        return 0
    if mapping.status != 'approved':
        return 0
    projection = projection_for_descriptor(
        build_writable_field_descriptor().get(mapping.field_name)
    )
    if not projection:
        return 0
    records = PatientRecord.objects.filter(
        user_edited_fields__contains=[mapping.field_name],
    ).values_list('pk', flat=True)
    count = 0
    for record_id in records.iterator():
        try:
            with transaction.atomic():
                record = PatientRecord.objects.select_for_update().select_related('person').get(pk=record_id)
                if mapping.field_name not in (record.user_edited_fields or []):
                    continue
                if project_single_value(record.person, mapping.field_name,
                                        getattr(record, mapping.field_name), projection,
                                        fresh=True):
                    refresh_patient_record(record.person)
                    count += 1
        except Exception:
            # Database exceptions can contain patient values; keep diagnostics
            # free of identifiers, values, and exception text/tracebacks.
            logger.warning('OMOP mapping backfill failed for a record; edit remains pending')
    return count


def _projection_unit_for_person(person, projection):
    """The stored source unit a dynamic-unit recipe projects (#2318).

    Returns ``(label, concept_id)`` or ``(None, None)`` when the record has no
    usable unit. The descriptor supplies the code -> label/concept map, so the
    projection does not carry a second unit table.
    """
    from omop_core.models import PatientRecord
    field = projection['unit_from']
    record = PatientRecord.objects.filter(person=person).only(field).first()
    code = getattr(record, field, None) if record is not None else None
    choice = (projection.get('unit_by_code') or {}).get(code)
    if not choice or not choice.get('label'):
        return None, None
    return choice['label'], choice.get('concept_id')


def string_fact_value(value, projection):
    """The text a string-valued fact stores for *value*.

    A ``multiple`` mapping stores several answers in one string column, and
    every reader splits that column on commas. Passing a list through ``str()``
    wrote its Python repr (``"['a', 'b']"``), which no reader can split back
    into the selected labels. Strip, drop blanks, preserve order and dedupe so
    the stored text is the canonical comma-splittable answer.
    """
    if (projection.get('multiple')
            and isinstance(value, (list, tuple, set, frozenset))):
        items = sorted(value, key=str) if isinstance(value, (set, frozenset)) else value
        labels = []
        for item in items:
            if item is None:
                continue
            text = str(item).strip()
            if text and text not in labels:
                labels.append(text)
        return ', '.join(labels)
    return str(value)


def project_single_value(person, field_name, value, projection, *, acknowledge_existing=False,
                         after_pk=None, type_concept_id=None, patient_user_id=None,
                         fact_date=None, as_of=None, as_of_datetime=None, fresh=False):
    """Update a matching non-erroneous fact on its date, or create it.

    Matching includes the concept and source key. Earlier dates are history and
    are never updated. The person lock serializes concurrent first writes for a
    day; an atomic savepoint keeps projection failures from poisoning PATCH.
    ``fact_date`` is the clinical date of a dated edit; it defaults to today.

    *type_concept_id* types the fact by who wrote it, overriding the recipe's
    type: 32865 when a patient or their representative is the author. It then
    also narrows matching to facts of that type, so a patient's answer never
    updates a clinical fact in place and takes over its type and provenance;
    it sits beside it as its own fact. The rule holds the other way too: an
    edit by anyone else never updates a patient's self-report fact, unless the
    recipe itself is typed self-report. *patient_user_id* (``issuer|sub``)
    records a PATIENT_SELF provenance row whenever the patient themselves
    writes, the same row the PHR entry endpoints record.

    Normally returns whether a fact changed. Direct saves can acknowledge an
    identical existing fact too, so it is not mistaken for a failed projection.
    Collection edits can supply after_pk to keep corrections newer than an
    aggregate import that superseded earlier individual rows on the same day.

    *as_of* dates the fact when it was observed instead of today, and *as_of_datetime*
    its time when the table has one: a professional confirming a proposed reading
    (#2870), and every questionnaire answer, by its submission (#3012). The moment
    wins over a scoped fact's write clock, so a retry of an answer is ordered by the
    answer, not by when it ran. A typed edit passes neither and is today's fact.

    *fresh* is read by the per-answer set recipe: the mapping-approval backfill
    holds one descriptor across many patients, so the recipe is rebuilt inside
    each patient's transaction and a decision withdrawn while it runs cannot
    authorize a later write.
    """
    from omop_core.services.clinical_input_contract import uses_dedicated_writer
    if uses_dedicated_writer(field_name):
        raise ValidationError('Clinical inputs require the dedicated source writer.')
    if field_name == 'cytogenetic_markers' and 'choice_projections' in projection:
        from omop_core.services.cytogenetics import project_selections
        try:
            return project_selections(person, value, projection)
        except Exception:
            logger.warning('Cytogenetic projection failed; edit remains pending')
            return False
    from omop_core.services.answer_set_projection import FIELDS as ANSWER_SET_FIELDS
    if field_name in ANSWER_SET_FIELDS and 'choice_projections' in projection:
        from omop_core.services.answer_set_projection import project_selections
        try:
            return project_selections(
                person, field_name, value, projection,
                type_concept_id=type_concept_id, patient_user_id=patient_user_id,
                fact_date=fact_date, as_of=as_of, as_of_datetime=as_of_datetime,
                fresh=fresh)
        except Exception:
            logger.warning('Answer-set projection failed; edit remains pending')
            return False
    # Some descriptors project affirmative answers only: No/Unknown is not a
    # negative occurrence, so it stays pending on PatientRecord. Distinct from
    # an ordinary boolean observation, which records No as 0.0 (#5521). The
    # rows an earlier Yes wrote are withdrawn, or derivation would keep
    # reading a fact the record no longer asserts.
    if projection.get('affirmative_only') and (value is False or _is_empty(value)):
        if orders_current_state_answer(field_name, projection):
            retracted = _retract_affirmative_facts(
                person, projection, type_concept_id, field_name=field_name,
                as_of=as_of, as_of_datetime=as_of_datetime)
        else:
            retracted = _retract_affirmative_facts(person, projection, type_concept_id)
        # An explicit Unknown says there is no evidence, so it is not a pin: with
        # this answer's own rows withdrawn, derivation decides, and the record
        # keeps no marker that would hide a recorded procedure (#3184). A No
        # still stays pending: an occurrence cannot express it.
        if projection.get('retract_by_answer_key') and _is_empty(value):
            return retracted
        return False
    target = projection.get('omop_table')
    concept_id = projection.get('concept_id')
    source_value = projection.get('source_value')
    if target not in _TARGET_CONFIG or concept_id is None or not source_value:
        return False
    # This path carries the PatientRecord value. A reviewed inverse assertion
    # code stores the opposite answer; other approved concepts keep their own.
    from omop_core.services.field_write_service import _invert_inverse_assertion
    value = _invert_inverse_assertion(
        field_name, value, source_value, projection.get('concept_code'))
    if (projection.get('multiple')
            and isinstance(value, (list, tuple, set, frozenset))):
        value = string_fact_value(value, projection)
    model, pk_field, concept_field, date_field, type_field, src_field, val_num, val_str = _TARGET_CONFIG[target]
    # Occurrence tables cannot encode a null/negative answer. Leave that edit
    # pending on PatientRecord instead of inventing an affirmative occurrence.
    if val_num is None and (_is_empty(value) or value is False):
        return False

    # A source pair projects the unit it was stored with (#2318). Resolve it
    # before touching a fact: an unknown unit must keep the edit pending, not
    # write a number under the recipe's static unit.
    if projection.get('unit_from'):
        unit_source, unit_concept_id = _projection_unit_for_person(person, projection)
        if unit_source is None:
            logger.warning(
                'OMOP projection skipped: the source unit in %s is missing or '
                'unsupported; edit remains pending', projection['unit_from'],
            )
            return False
    else:
        unit_source = projection.get('unit')
        unit_concept_id = projection.get('unit_concept_id')

    today = fact_date or as_of or timezone.localdate()
    fact_type = type_concept_id or projection.get('type_concept_id') or 32817
    if not Concept.objects.filter(pk=fact_type).exists():
        # A missing type concept would fail the deferred FK check at commit,
        # outside this savepoint, and roll back the PatientRecord edit. Keep
        # the edit pending instead; the projection is best-effort.
        logger.warning(
            'OMOP projection skipped: type concept %s is not loaded; edit remains pending',
            fact_type,
        )
        return False
    try:
        with transaction.atomic():
            # NO KEY UPDATE: serialises projections (all take it), and does not
            # wait on a bulk write's key-share lock on the person (its INSERT
            # comes first and its derivation after), which would be the AB-BA
            # this lock order exists to avoid (#3027).
            Person.objects.select_for_update(no_key=True).get(pk=person.pk)
            from omop_core.services.cancer_details import projection_scope
            scope = projection_scope(person, field_name, model)
            # A proposal's row (confidence set) is never the fact this writes: updating it in
            # place would leave the value a proposal. Reachable once a fact is dated when it
            # was observed (as_of) and the reading is a proposal of that very day.
            candidates = model.objects.filter(
                person=person, is_erroneous=False, confidence__isnull=True,
                **{concept_field: concept_id, src_field: source_value, date_field: today}, **scope,
            )
            if field_name == 'pd_l1_assay':
                # The reader ignores diagnosis-linked assay facts until the
                # ownership follow-up, so a write must not reuse one: it would
                # be acknowledged and then disappear on refresh.
                event_field = (
                    'measurement_event_id' if target == 'measurement'
                    else 'observation_event_id'
                )
                kind_field = (
                    'meas_event_field_concept_id' if target == 'measurement'
                    else 'obs_event_field_concept_id'
                )
                candidates = candidates.filter(**{
                    f'{event_field}__isnull': True,
                    f'{kind_field}__isnull': True,
                })
            # Reusing an older same-author row behind another author's newer
            # fact acknowledges a correction that refresh will immediately undo.
            # Only the current same-day fact is eligible for in-place reuse.
            current_pk = candidates.order_by('-' + pk_field).values_list(pk_field, flat=True).first()
            if current_pk is not None:
                candidates = candidates.filter(pk=current_pk)
            if type_concept_id is not None:
                candidates = candidates.filter(**{type_field: type_concept_id})
            elif fact_type != PATIENT_SELF_REPORT_TYPE:
                candidates = candidates.exclude(**{type_field: PATIENT_SELF_REPORT_TYPE})
            if after_pk is not None:
                candidates = candidates.filter(pk__gt=after_pk)
            instance = candidates.order_by('-' + pk_field).first()
            existing = instance is not None
            if instance is None:
                instance = model(**{
                    pk_field: next_pk(model, pk_field), 'person': person,
                    concept_field: concept_id, src_field: source_value,
                    date_field: today, type_field: fact_type, **scope,
                })
            answer_fields = ('value_as_number', 'value_as_string', 'value_as_concept_id',
                             'value_source_value', 'unit_source_value', 'unit_concept_id')
            # An import's `>` was about the number this replaces; `=` states no bound.
            replaces_bound = False
            if target == 'measurement':
                from omop_core.services.patient_record_service import (
                    _operator_is_bounded, reference_range_in_unit,
                )
                replaces_bound = _operator_is_bounded(instance)
                # Read before the unit below changes what the bounds are in.
                moved_range = reference_range_in_unit(
                    instance, field_name, unit_source,
                    assumed=None if projection.get('unit_from') else unit_source)
            if replaces_bound:
                answer_fields += ('operator_concept_id',)
            previous = {f: getattr(instance, f) for f in answer_fields} if val_num else {}
            note_changed = False
            if val_num is not None:
                # Reset all answer columns, including answers on same-day imports.
                instance.value_as_number = None
                instance.value_as_string = None
                instance.value_as_concept_id = None
                if replaces_bound:
                    instance.operator_concept_id = None
                instance.value_source_value = CLEAR_VALUE if _is_empty(value) else None
                if not _is_empty(value):
                    kind = projection.get('value_kind')
                    if kind in ('string', 'date', 'json'):
                        if field_name == 'cytogenetic_markers':
                            from omop_core.services.cytogenetics import store_cytogenetic_summary
                            instance.value_as_string, note_changed = store_cytogenetic_summary(instance, str(value))
                        else:
                            instance.value_as_string = string_fact_value(value, projection)
                    elif kind == 'concept':
                        instance.value_as_string = str(value)
                        concept_pk = projection.get('value_concept_map', {}).get(str(value))
                        if concept_pk is not None:
                            instance.value_as_concept_id = concept_pk
                    else:
                        try:
                            instance.value_as_number = float(value)
                        except (ValueError, TypeError):
                            instance.value_as_string = str(value)
                if target == 'measurement':
                    instance.range_low, instance.range_high = moved_range
                instance.unit_source_value = unit_source or None
                instance.unit_concept_id = unit_concept_id or None
            datetime_field = date_field.replace('_date', '_datetime')
            # A typed current-state answer is given now: reusing its author's
            # row of the day must still record when (#3030). Unchanged echoes
            # never reach here (the shared form drops them).
            typed_answer = (orders_current_state_answer(field_name, projection)
                            and hasattr(instance, datetime_field)
                            and fact_date is None and as_of is None and as_of_datetime is None)
            moment_agrees = not typed_answer and (
                as_of_datetime is None
                or not hasattr(instance, datetime_field)
                or getattr(instance, datetime_field) == as_of_datetime)
            if (existing and not note_changed
                    and all(getattr(instance, f) == v for f, v in previous.items())
                    and moment_agrees):
                if acknowledge_existing and patient_user_id:
                    _record_patient_provenance(instance, patient_user_id)
                return acknowledge_existing
            if (existing and target == 'measurement' and today != timezone.localdate()
                    and not _projection_owned(instance)):
                # A dated correction never rewrites a past result this
                # projector did not write (an EHR/FHIR import, a lab feed): that
                # destroyed the source value and its unit (#2431). The result it
                # corrects is retired as erroneous, its value and unit intact
                # for audit, so no reader counts it any more (all-history CRAB
                # extrema included); the correction is a new row. Our own row is
                # still corrected in place, so repeated edits and typo fixes do
                # not pile up. Today's edit keeps dev's same-day behaviour
                # (test_patient_record_edit_history).
                if as_of_datetime is not None and patient_user_id:
                    # A patient's own answer of that day sits beside a same-day
                    # fact it does not own (a PHR upload, say) instead of
                    # retiring it: the answer could not be ordered against a row
                    # with no moment, and another source's result is not this
                    # answer's to mark entered in error (#3019). Today the survey
                    # record mapping is the only caller that passes both
                    # `as_of_datetime` and a patient author; a new one must
                    # choose this behaviour deliberately.
                    answered = instance
                    instance = model(**{
                        pk_field: next_pk(model, pk_field), 'person': person,
                        concept_field: concept_id, src_field: source_value,
                        date_field: today, type_field: fact_type, **scope,
                    })
                    for field in answer_fields:
                        setattr(instance, field, getattr(answered, field))
                else:
                    model.objects.filter(pk=instance.pk).update(is_erroneous=True)
                    correction = model(**{
                        pk_field: next_pk(model, pk_field), 'person': person,
                        concept_field: concept_id, src_field: source_value,
                        date_field: today, type_field: fact_type, **scope,
                    })
                    for field in answer_fields:
                        setattr(correction, field, getattr(instance, field))
                    instance = correction
                existing = False
            if as_of_datetime is not None:
                # The moment is the reading's, not the write's: a later answer
                # on the same day moves it, or a replay of the earlier one
                # could not be told from the correction that replaced it (#2998).
                # It wins over a scoped fact's write clock too, so a scoped
                # answer (a cancer-detail field, #3012) is ordered by when the
                # patient gave it and a retry of the same answer is not refused.
                if hasattr(model, datetime_field):
                    setattr(instance, datetime_field, as_of_datetime)
            elif scope and any(value is not None for value in scope.values()):
                setattr(instance, f'{target}_datetime', timezone.now())
            elif (orders_current_state_answer(field_name, projection)
                  and hasattr(model, datetime_field)
                  and fact_date is None and as_of is None):
                # A typed current-state Yes is an answer given now: its moment
                # orders it against a questionnaire answer of the same day, as
                # the withdrawal of a typed No is ordered (#3030). A caller that
                # names only the day keeps the fact date-only: today's clock on
                # a past day would order it after answers it preceded.
                setattr(instance, datetime_field, timezone.now())
            instance._skip_patient_record_refresh = True
            instance.save()
            if patient_user_id:
                _record_patient_provenance(instance, patient_user_id,
                                           owned=not existing and target == 'measurement')
            elif not existing and target == 'measurement':
                _record_projection_provenance(instance)
        return True
    except Exception:
        logger.warning('OMOP value projection failed; edit remains pending')
        return False


def orders_current_state_answer(field_name, projection):
    """Whether *field_name*'s answers are ordered by #3030's rules.

    The pinned current-state recipes (the myeloma-related disorders): a dated
    withdrawal mark for a No or an Unknown, a moment on a typed Yes, and an
    unchanged shared-form answer that neither writes nor withdraws.
    ``bone_imaging_result`` is ``affirmative_only`` too, but its answers are a
    procedure with its own carry-over (#3176); it keeps that behaviour until it
    is ordered on its own terms (#3179).
    """
    from omop_core.services.write_descriptor import PINNED_PROJECTION_FIELDS

    return (field_name in PINNED_PROJECTION_FIELDS
            and bool(projection and projection.get('affirmative_only')))


def answer_is_after(day, moment, other_day, other_moment):
    """Whether ``(day, moment)`` is after ``(other_day, other_moment)`` (#3030).

    The one ordering rule of current-state answers: two moments compare as
    instants, whatever calendar each day was written in; without a moment on
    either side only a later day is after.
    """
    if moment is not None and other_moment is not None:
        return moment > other_moment
    return day > other_day


def _record_withdrawal(person, field_name, answered_on, answered_at):
    """Keep the newest withdrawal of *field_name*'s answer (#3030).

    An older answer applied later must not move it back, so it only moves
    forward. The caller holds the person lock.
    """
    from omop_core.models import AffirmativeAnswerRetraction

    mark = (AffirmativeAnswerRetraction.objects.select_for_update()
            .filter(person=person, field_name=field_name).first())
    if mark is None:
        AffirmativeAnswerRetraction.objects.create(
            person=person, field_name=field_name,
            answered_on=answered_on, answered_at=answered_at)
    elif answer_is_after(answered_on, answered_at, mark.answered_on, mark.answered_at):
        mark.answered_on, mark.answered_at = answered_on, answered_at
        mark.save(update_fields=['answered_on', 'answered_at', 'recorded_at'])


def record_affirmative_withdrawal(person, field_name, *, as_of=None, as_of_datetime=None):
    """Date a No or Unknown that writes nothing else (#3030).

    For a caller that does not run the projector for this answer (a patient's
    answer while the self-report type is not loaded): the answer still has to
    be ordered against an older one applied later. A typed answer is now.
    """
    if as_of is None:
        as_of, as_of_datetime = timezone.localdate(), timezone.now()
    try:
        with transaction.atomic():
            Person.objects.select_for_update(no_key=True).get(pk=person.pk)
            _record_withdrawal(person, field_name, as_of, as_of_datetime)
    except Exception:
        # A side effect: the saved answer must not go with it.
        logger.warning('Could not date the withdrawn answer of %s; edit remains pending', field_name)


def affirmative_answer_stands_after(person, field_name, projection, answered_on, answered_at,
                                    answer=None):
    """Whether an ``affirmative_only`` field has an answer an answer of
    ``(answered_on, answered_at)`` must not override (#3030).

    Two kinds of evidence, as there are two kinds of answer: a live fact under
    the recipe's concept, whoever wrote it (a Yes, or an imported diagnosis),
    and the newest withdrawal (a No or an Unknown, which writes no fact). A
    proposal's row (confidence set) is not a fact.

    Evidence with a moment later than the answer's stands. When either side
    has no moment, evidence on a later day stands, and so does evidence of the
    same day, which cannot be ordered: such an answer keeps the current value
    rather than flip it (decision on #3030).

    Evidence at the answer's very instant cannot be ordered either, but only a
    conflicting *answer* (True for a Yes, anything else for a No or an
    Unknown) is held back by it: a withdrawal at that instant holds a Yes back,
    a fact holds a No or an Unknown back, and a replay of the same answer
    still applies.
    """
    from omop_core.models import AffirmativeAnswerRetraction

    yes = answer is True

    def stands(day, moment, conflicts):
        # After the answer, or of its day and unorderable against it.
        return (answer_is_after(day, moment, answered_on, answered_at)
                or ((moment is None or answered_at is None) and day == answered_on)
                or (conflicts and moment is not None and moment == answered_at))

    mark = (AffirmativeAnswerRetraction.objects
            .filter(person=person, field_name=field_name)
            .values_list('answered_on', 'answered_at').first())
    if mark is not None and stands(*mark, conflicts=yes):
        return True
    target = projection.get('omop_table')
    concept_id = projection.get('concept_id')
    if target not in _TARGET_CONFIG or concept_id is None:
        return False
    model, _pk, concept_field, date_field, *_ = _TARGET_CONFIG[target]
    datetime_field = date_field.replace('_date', '_datetime')
    if answered_at is None:
        newer = Q(**{f'{date_field}__gte': answered_on})
    else:
        newer = (Q(**{f'{datetime_field}__gt': answered_at})
                 | Q(**{f'{datetime_field}__isnull': True, f'{date_field}__gte': answered_on}))
        if not yes:
            newer |= Q(**{datetime_field: answered_at})
    return (model.objects
            .filter(person=person, is_erroneous=False, confidence__isnull=True,
                    **{concept_field: concept_id})
            .filter(newer)
            .exists())


def affirmative_answer_is_dated(person, field_name, projection, value):
    """Whether the record's *value* for an ``affirmative_only`` field left the
    evidence `affirmative_answer_stands_after` orders by (#3030).

    A Yes is dated by a live fact under the recipe's concept, a No or an
    Unknown by its withdrawal mark. A Yes whose fact write failed, or one saved
    before 32865 was loaded, has neither: nothing would order an older answer
    against it, so the caller keeps its write-time rule.
    """
    from omop_core.models import AffirmativeAnswerRetraction

    if value is not True:
        return AffirmativeAnswerRetraction.objects.filter(
            person=person, field_name=field_name).exists()
    target = projection.get('omop_table')
    concept_id = projection.get('concept_id')
    if target not in _TARGET_CONFIG or concept_id is None:
        return False
    model, _pk, concept_field, *_ = _TARGET_CONFIG[target]
    return model.objects.filter(
        person=person, is_erroneous=False, confidence__isnull=True,
        **{concept_field: concept_id}).exists()


def _own_affirmative_rows(person, projection, type_concept_id=None):
    """The live rows an affirmative-only recipe wrote for this kind of author.

    Found by the recipe's own source value, so an imported diagnosis with the
    same concept is never one of them. The author rule is
    project_single_value's: a patient's rows are self-report, anyone else's are
    the rest. A performed-procedure answer is the exception: its key alone
    proves the row is the field's answer, so a No withdraws it whatever its
    author type or the concept it was written under (#3184). None when the
    recipe cannot have written any.
    """
    target = projection.get('omop_table')
    concept_id = projection.get('concept_id')
    source_value = projection.get('source_value')
    # A withdrawal by answer key needs no concept: the key names the rows.
    if (target not in _TARGET_CONFIG or not source_value
            or (concept_id is None and not projection.get('retract_by_answer_key'))):
        return None
    model, _pk, concept_field, _date, type_field, src_field, _num, _str = _TARGET_CONFIG[target]
    if projection.get('retract_by_answer_key'):
        return model.objects.filter(
            person=person, is_erroneous=False, **{src_field: source_value},
        )
    fact_type = type_concept_id or projection.get('type_concept_id') or 32817
    rows = model.objects.filter(
        person=person, is_erroneous=False,
        **{concept_field: concept_id, src_field: source_value},
    )
    if type_concept_id is not None:
        rows = rows.filter(**{type_field: type_concept_id})
    elif fact_type != PATIENT_SELF_REPORT_TYPE:
        rows = rows.exclude(**{type_field: PATIENT_SELF_REPORT_TYPE})
    return rows


def _retract_affirmative_facts(person, projection, type_concept_id=None, *, field_name=None,
                               as_of=None, as_of_datetime=None):
    """Mark the facts an affirmative-only recipe wrote as entered in error.

    Only this recipe's own rows are touched, found by the source value it
    writes, so an imported diagnosis with the same concept is never flagged.
    The author rule is project_single_value's: a patient's No retracts only
    self-report rows, and anyone else's No retracts only the rest. Flagging
    rather than deleting keeps the history and takes effect the same day; an
    end date of today would still count as current.

    The answer is dated (#3030). *as_of* / *as_of_datetime* are its own day and
    moment (a questionnaire's submission): only rows it is newer than are
    retracted, so an older No applied late never erases a newer Yes, and a row
    of the same day with no moment, which cannot be ordered, is left as it is.
    A typed answer passes neither and is now. The withdrawal itself is kept
    (``_record_withdrawal``) so a later-applied older Yes can be ordered
    against it.

    Returns whether the retraction was applied, which is what lets an explicit
    Unknown release the field's pending marker (#3184).
    """
    target = projection.get('omop_table')
    concept_id = projection.get('concept_id')
    source_value = projection.get('source_value')
    if as_of is None:
        answered_on, answered_at = timezone.localdate(), timezone.now()
    else:
        answered_on, answered_at = as_of, as_of_datetime
    rows = _own_affirmative_rows(person, projection, type_concept_id)
    if rows is not None:
        date_field = _TARGET_CONFIG[target][3]
        if as_of is not None:
            # Rows the answer is after (`answer_is_after`), or the same moment.
            datetime_field = date_field.replace('_date', '_datetime')
            if as_of_datetime is None:
                older = Q(**{f'{date_field}__lt': as_of})
            else:
                older = (Q(**{f'{datetime_field}__lte': as_of_datetime})
                         | Q(**{f'{datetime_field}__isnull': True, f'{date_field}__lt': as_of}))
            rows = rows.filter(older)
    if rows is None and not field_name:
        return False
    try:
        with transaction.atomic():
            # The same lock the Yes path takes, so a No cannot evaluate its
            # rows before a concurrent Yes has committed its own.
            Person.objects.select_for_update(no_key=True).get(pk=person.pk)
            if field_name:
                _record_withdrawal(person, field_name, answered_on, answered_at)
            for row in rows if rows is not None else ():
                row.is_erroneous = True
                row.erroneous_reason = 'retracted by a later PatientRecord answer'
                row._skip_patient_record_refresh = True
                row.save(update_fields=['is_erroneous', 'erroneous_reason'])
                del row._skip_patient_record_refresh
    except Exception:
        logger.warning('Could not retract the earlier affirmative fact; edit remains pending')
        return False
    return True


def retract_only_projection(field_name):
    """The minimal projection that withdraws a performed-procedure answer.

    A Yes needs the approved mapping to write its procedure, but a No or an
    Unknown only cleans up what an earlier Yes wrote, and the answer's fixed
    key names those rows. The writers use this when the descriptor has no
    projection -- a curator rejected the mapping or moved it outside the
    hierarchy the reader uses -- so the answer can still withdraw its own
    procedure (#3184). None for any other field.
    """
    from omop_core.services.patient_record_service import PERFORMED_PROCEDURE_ROOT_CODES
    from omop_core.services.write_descriptor import pinned_projection_source_value

    if field_name not in PERFORMED_PROCEDURE_ROOT_CODES:
        return None
    return {
        'omop_table': 'procedure',
        'source_value': pinned_projection_source_value(field_name),
        'affirmative_only': True,
        'retract_by_answer_key': True,
    }


def patient_self_report_type():
    """32865 when this database has the concept, else None.

    Fact type columns are foreign keys checked when the request's transaction
    commits, after the projection savepoint has closed. A type the vocabulary
    lacks would fail the whole save there rather than leave the edit pending,
    so without the concept the recipe's type stands, as it did before.
    """
    from omop_core.models import Concept

    if Concept.objects.filter(concept_id=PATIENT_SELF_REPORT_TYPE).exists():
        return PATIENT_SELF_REPORT_TYPE
    logger.warning('Concept %s (Patient self-report) is not loaded; patient edits keep the recipe type',
                   PATIENT_SELF_REPORT_TYPE)
    return None


#: modification_reason on the provenance row this projector writes for a
#: Measurement it inserted on someone's behalf. It is the ownership marker that
#: lets a later edit correct that row in place (#2431).
PROJECTION_PROVENANCE_REASON = 'promop record edit'


def _projection_owned(instance):
    """Whether this projector wrote the fact (patient or on-behalf edit)."""
    from django.contrib.contenttypes.models import ContentType
    from omop_core.models import ProvenanceRecord

    # The reason, not the source, is the marker: imports and patient lab
    # uploads write PATIENT_SELF too, and those rows are not ours to rewrite.
    return ProvenanceRecord.objects.filter(
        content_type=ContentType.objects.get_for_model(type(instance)), object_id=instance.pk,
        source__in=('PATIENT_SELF', 'ADMIN_CORRECTION'),
        modification_reason=PROJECTION_PROVENANCE_REASON,
    ).exists()


def _same_projection_value(row, value, val_num, val_str, projection):
    if val_num is not None:
        try:
            return float(getattr(row, val_num)) == float(value)
        except (TypeError, ValueError):
            return False
    if val_str is not None:
        return str(getattr(row, val_str) or '') == string_fact_value(value, projection)
    return False


class AmbiguousFactDateError(Exception):
    """More than one owned result holds the value an unnamed correction dates."""


def move_owned_fact_date(person, field_name, value, projection, fact_date, *,
                         type_concept_id=None, fact_id=None):
    """Move the fact this projector owns to ``fact_date``, if it can.

    Returns the fact's primary key when it is already on that day or was moved,
    None when no fact this edit may move matches (the caller may create one),
    and False when an owned fact cannot move: a different result already
    occupies the target day. ``fact_id`` is the id a previous PATCH returned for
    this result; without it the newest fact is the candidate when it holds the
    value being dated, and a newer fact with another value cannot hide an owned
    result that does (the record may have been edited without a re-derive); two
    owned results with that value cannot be told apart, so the correction is
    refused. An unnamed edit falls through to a new result when nothing movable
    matches (an equal value on another day is legitimate, #2454 review). A named
    fact that does not move is a refused correction.
    """
    target = projection.get('omop_table')
    concept_id = projection.get('concept_id')
    source_value = projection.get('source_value')
    if target not in _TARGET_CONFIG or concept_id is None or not source_value:
        return False
    model, pk_field, concept_field, date_field, type_field, src_field, val_num, val_str = (
        _TARGET_CONFIG[target])
    if value is None or _is_empty(value):
        return False
    from omop_core.services.cancer_details import projection_scope
    scope = projection_scope(person, field_name, model)
    # Proposals (``confidence`` set) are never the projection's own rows, and a
    # same-day proposal is not a different result occupying the target day.
    rows = model.objects.select_for_update().filter(
        person=person, is_erroneous=False, confidence__isnull=True,
        **{concept_field: concept_id, src_field: source_value}, **scope,
    )
    if fact_id is not None:
        rows = rows.filter(pk=fact_id)
    ordered = list(rows.order_by('-' + date_field, '-' + pk_field))
    if not ordered:
        return None if fact_id is None else False
    newest = ordered[0]

    def movable(candidate):
        candidate_type = getattr(candidate, type_field)
        if type_concept_id is not None:
            if candidate_type != type_concept_id:
                return False
        elif candidate_type == PATIENT_SELF_REPORT_TYPE and (
                projection.get('type_concept_id') or 32817) != PATIENT_SELF_REPORT_TYPE:
            return False
        return (_projection_owned(candidate)
                and _same_projection_value(candidate, value, val_num, val_str, projection))

    if _same_projection_value(newest, value, val_num, val_str, projection):
        # The value on screen is the newest fact: correct that one or, when it
        # is not ours, let the projection record a new result. An older owned
        # result with the same value is not what the user is dating (#2454).
        current = newest if movable(newest) else None
    else:
        # The newest fact holds another value (the record was edited without a
        # re-derive). Find the owned fact with the value being corrected; when
        # several do, an unnamed edit cannot know which one the user means, so
        # it refuses instead of moving the wrong result (#2454 review).
        candidates = [candidate for candidate in ordered if movable(candidate)]
        if len(candidates) > 1:
            raise AmbiguousFactDateError(
                'More than one result holds this value, so an unnamed correction cannot '
                'tell them apart.')
        current = candidates[0] if candidates else None
    if current is None:
        return None if fact_id is None else False
    if getattr(current, date_field) == fact_date:
        return current.pk
    siblings = model.objects.filter(
        person=person, is_erroneous=False, confidence__isnull=True,
        **{concept_field: concept_id, src_field: source_value, date_field: fact_date},
        **scope,
    ).exclude(pk=current.pk)
    if siblings.exists():
        return False
    model.objects.filter(pk=current.pk).update(**{date_field: fact_date})
    return current.pk


def projected_fact_id(person, field_name, value, projection, fact_date, *,
                       type_concept_id=None):
    """The id of the fact this write projected, for a later date correction."""
    target = projection.get('omop_table')
    concept_id = projection.get('concept_id')
    source_value = projection.get('source_value')
    if target not in _TARGET_CONFIG or concept_id is None or not source_value:
        return None
    model, pk_field, concept_field, date_field, type_field, src_field, _num, _str = (
        _TARGET_CONFIG[target])
    from omop_core.services.cancer_details import projection_scope
    scope = projection_scope(person, field_name, model)
    # The projection writes approved rows only, so a same-day proposal's row is
    # never the one it wrote, however recent its pk.
    rows = model.objects.filter(
        person=person, is_erroneous=False, confidence__isnull=True,
        **{concept_field: concept_id, src_field: source_value,
           date_field: fact_date or timezone.localdate()}, **scope,
    )
    if type_concept_id is not None:
        rows = rows.filter(**{type_field: type_concept_id})
    else:
        fact_type = projection.get('type_concept_id') or 32817
        if fact_type != PATIENT_SELF_REPORT_TYPE:
            rows = rows.exclude(**{type_field: PATIENT_SELF_REPORT_TYPE})
    return rows.order_by('-' + pk_field).values_list(pk_field, flat=True).first()


def _record_projection_provenance(instance):
    from django.contrib.contenttypes.models import ContentType
    from omop_core.models import ProvenanceRecord

    ProvenanceRecord.objects.get_or_create(
        content_type=ContentType.objects.get_for_model(type(instance)), object_id=instance.pk,
        source='ADMIN_CORRECTION', modification_reason=PROJECTION_PROVENANCE_REASON,
        defaults={'target_patient_id': str(instance.person_id)},
    )


def _record_patient_provenance(instance, patient_user_id, owned=False):
    """Record the patient as the author. ``owned`` marks a row this projector
    inserted, so a later edit may correct it in place; an acknowledged or
    pre-existing row is never claimed."""
    from django.contrib.contenttypes.models import ContentType
    from omop_core.models import ProvenanceRecord

    ProvenanceRecord.objects.get_or_create(
        content_type=ContentType.objects.get_for_model(type(instance)), object_id=instance.pk,
        source='PATIENT_SELF', source_user_id=patient_user_id,
        defaults={'modification_reason': PROJECTION_PROVENANCE_REASON if owned else None,
                  'target_patient_id': str(instance.person_id)},
    )


def without_cleared_history(rows, target, cross_clear=None):
    """Hide cleared results and their predecessors from derivation, not storage.

    Input is sorted newest first by date and ID. A later non-empty result is
    retained and becomes current even when a previous day was cleared.

    A clear hides the rows of its own key: concept, source value, event and
    field. ``cross_clear``, when given, is ``(table, key, day)`` for a clear
    that reaches further. The rows given here then answer one field under
    several source keys at once (#3142, the toxicity grade), and the clear was
    written through the field's mapping: every row under another key (its
    table, concept, source value, event or field differing), from the clear's
    day back, is hidden as well, or a grade the patient cleared would return
    on refresh because an importer filed it under another source value, a
    linked event, or the other answer table. The clear's day is included,
    because a same-day edit through the mapping wins over an imported row
    (#3104). Rows under the clear's own key keep the rule above. The caller
    passes the rows of that one field, never a table: a row under another
    field's key is that field's, whatever its concept.
    """
    _, _, concept_field, date_field, _, source_field, _, _ = _TARGET_CONFIG[target]
    cleared = set()
    result = []
    event = 'measurement_event_id' if target == 'measurement' else 'observation_event_id'
    kind = 'meas_event_field_concept_id' if target == 'measurement' else 'obs_event_field_concept_id'
    for row in rows:
        key = (getattr(row, concept_field), getattr(row, source_field),
               getattr(row, event, None), getattr(row, kind, None))
        if row.value_source_value == CLEAR_VALUE:
            cleared.add(key)
        elif key not in cleared and not (
                cross_clear is not None
                and (target, key) != (cross_clear[0], cross_clear[1])
                and (getattr(row, date_field) or date.min) <= cross_clear[2]):
            result.append(row)
    return result
