"""How each PatientRecord column is produced, stated from the code.

The paper's field appendix (Supplementary Appendix A) lists every column with a
kind and a method. This module derives both from the same tables the
derivation itself reads, so the appendix can be regenerated and diffed rather
than maintained by hand:

    provenance_registry        the registered reader and its selection rule
    _OMOP_DERIVED_FIELDS       the columns a refresh owns (clears and rebuilds)
    field_curation_v1.json     approved field mappings and formulas
    _LAB_FIELD_ALIASES etc.    columns that repeat another column

Kinds. The first five are the appendix's own; the rest name what the five
cannot say truthfully.

    Direct              copied from one Person / Location value
    Selected (latest)   the newest recorded value of a one-to-many source
    Selected (earliest) the oldest recorded value (a diagnosis date)
    Selected (all)      every recorded value, as a list (a recorded multi-select)
    Aggregated          a statistic over a window of rows (30-day wearables)
    Inferred            projected from stored OMOP episodes (lines of therapy)
    Clinically-derived  a rule or formula over other values
    Alias               repeats another column (see ALIAS_COLUMNS for the unit)
    Unit label          the unit text that goes with a value column
    Entered             stored as written; no reader derives it
    Metadata            record bookkeeping

A kind is never a guess presented as a fact: ``basis`` says what it rests on,
and ``unregistered`` marks a column whose reader is not in the provenance
registry, where the kind is the category's default and wants a reviewer.
"""
import ast
import json
import logging
import subprocess
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from django.conf import settings
from django.db import DatabaseError

logger = logging.getLogger(__name__)

DIRECT = 'Direct'
LATEST = 'Selected (latest)'
EARLIEST = 'Selected (earliest)'
ALL = 'Selected (all)'
AGGREGATED = 'Aggregated'
INFERRED = 'Inferred'
DERIVED = 'Clinically-derived'
ALIAS = 'Alias'
UNIT = 'Unit label'
ENTERED = 'Entered'
METADATA = 'Metadata'
KINDS = (DIRECT, LATEST, EARLIEST, ALL, AGGREGATED, INFERRED, DERIVED, ALIAS, UNIT, ENTERED, METADATA)

CATEGORIES = (
    'Demographics & social',
    'Disease & staging',
    'Laboratory values & biomarkers',
    'Treatment & therapy',
    'Derived and computed clinical fields',
    'Behavioral & wearable',
    'Metadata',
)

_METADATA_FIELDS = frozenset({
    'id', 'person', 'organization', 'created_at', 'updated_at', 'derivation_version',
    'derived_at', 'user_edited_fields', 'suppress_demographics_for_others',
})

# Columns that repeat another column: (canonical column, the alias's unit, how it is filled).
# "copy" is the canonical value written again in the same unit; "scaled" the
# canonical value in another unit; "own row" a separate read that is not
# converted, so it can differ from the canonical column.
ALIAS_COLUMNS = {
    # White blood cells
    'white_blood_cell_count': ('wbc_count_thousand_per_ul', '10^3/uL (label in white_blood_cell_count_units)', 'copy'),
    # Platelets, neutrophils, lymphocytes: the legacy columns are cells/uL
    'platelet_count': ('platelet_count_thousand_per_ul', 'cells/uL (integer)', 'scaled'),
    'absolute_neutrophile_count': ('anc_thousand_per_ul', 'cells/uL', 'scaled'),
    'absolute_lymphocyte_count': ('alc_thousand_per_ul', 'cells/uL', 'scaled'),
    'red_blood_cell_count': ('rbc_million_per_ul', '10^6/uL', 'copy'),
    # Same-unit copies
    'calcium_mg_dl': ('serum_calcium_mg_dl', 'mg/dL', 'copy'),
    'creatinine_mg_dl': ('serum_creatinine_mg_dl', 'mg/dL', 'copy'),
    'egfr': ('egfr_ml_min_173m2', 'mL/min/1.73 m2', 'copy'),
    'estimated_glomerular_filtration_rate': ('egfr_ml_min_173m2', 'mL/min/1.73 m2', 'copy'),
    'blood_urea_nitrogen': ('bun_mg_dl', 'mg/dL', 'copy'),
    'serum_sodium': ('sodium_meq_l', 'mEq/L', 'copy'),
    'serum_potassium': ('potassium_meq_l', 'mEq/L', 'copy'),
    'magnesium': ('magnesium_mg_dl', 'mg/dL', 'copy'),
    'alkaline_phosphatase': ('alkaline_phosphatase_u_l', 'U/L', 'copy'),
    'liver_enzyme_levels_alp': ('alkaline_phosphatase_u_l', 'U/L', 'copy'),
    'liver_enzyme_levels_ast': ('ast_u_l', 'U/L', 'copy'),
    'liver_enzyme_levels_alt': ('alt_u_l', 'U/L', 'copy'),
    'ldh_level': ('ldh_u_l', 'U/L', 'copy'),
    'ldh': ('ldh_u_l', 'U/L', 'copy'),
    'lactate_dehydrogenase_level': ('ldh_u_l', 'U/L', 'copy'),
    'hemoglobin_level': ('hemoglobin_g_dl', 'g/dL (label in hemoglobin_level_units)', 'copy'),
    'creatinine_clearance_rate': ('creatinine_clearance_ml_min', 'mL/min', 'copy'),
    'serum_bilirubin_level': ('serum_bilirubin_level_direct', 'mg/dL', 'copy'),
    # Read on their own from a Measurement named exactly for the analyte, in
    # whatever unit that row carries (label in <column>_units). Not converted.
    'albumin_level': ('albumin_g_dl', 'the source row\'s unit (albumin_level_units)', 'own row'),
    'serum_bilirubin_level_total': ('bilirubin_total_mg_dl', 'the source row\'s unit (serum_bilirubin_level_total_units)', 'own row'),
    'serum_calcium_level': ('serum_calcium_mg_dl', 'the source row\'s unit (serum_calcium_level_units)', 'own row'),
    'serum_creatinine_level': ('serum_creatinine_mg_dl', 'the source row\'s unit (serum_creatinine_level_units)', 'own row'),
}

_LINE_PREFIXES = ('first_line_', 'second_line_', 'later_')
# A stored line's own attributes are read from the Episode; these are dated
# assertions attached to it.
_LINE_ASSERTION_SUFFIXES = ('outcome', 'intent', 'discontinuation_reason', 'progression_date')
_LINE_SUMMARY_FIELDS = frozenset({
    'first_line_therapy', 'second_line_therapy', 'later_therapy', 'later_therapies',
    'line_of_therapy', 'therapy_lines_count', 'prior_therapy', 'last_treatment',
    'therapy_component_ids', 'therapy_type_ids', 'therapy_ids_provenance',
})
# Rules over the projected lines and their outcomes.
_LINE_RULE_FIELDS = frozenset({
    'relapse_count', 'treatment_refractory_status', 'refractory_status', 'washout_period_duration',
})
# Flattened from PersonLanguageSkill rows, one flag per language and skill.
_LANGUAGE_FLAGS = frozenset(
    f'{language}_{skill}' for language in ('english', 'spanish')
    for skill in ('speak', 'read', 'write', 'understand')
)
# Derived columns the refresh clears and no reader fills (verified against the
# readers): an untracked value does not survive a refresh.
_CLEARED_NOT_DERIVED = frozenset({
    'lymph_node_status', 'liver_enzyme_levels', 'remission_duration', 'remission_duration_min',
    'bulky_disease', 'number_of_nodal_sites', 'gelf_criteria_options', 'ldh_upper_limit_normal',
})
# Readers the provenance registry does not list, read from the code:
# (kind, source, method).
READ_FIELDS = {
    'insurance_type': (LATEST, 'Observation', 'latest recorded value (76513-1)'),
    'test_methodology': (LATEST, 'Measurement', 'latest recorded value (85069-3)'),
    'test_date': (LATEST, 'Measurement', 'date of the latest genomic report result'),
    'therapy_intent': (LATEST, 'Observation, Measurement, Episode', 'most recently asserted intent of any stored line'),
    'reason_for_discontinuation': (
        LATEST, 'Observation, Measurement, Episode',
        'most recently asserted discontinuation reason of any stored line'),
    'pregnancy_test_date': (LATEST, 'Measurement, Observation', 'date of the latest pregnancy test (2106-3)'),
    'medication_contexts': (ALL, 'DrugExposure', 'the recorded context of every drug exposure'),
    'toxicity_grade': (LATEST, 'Observation', 'latest recorded grade'),
    'biopsy_grade_depr': (LATEST, 'Measurement', 'latest recorded value (33732-9)'),
    'pd_l1_assay': (LATEST, 'Measurement', 'assay named on the latest PD-L1 result'),
    'flipi_score_options': (LATEST, 'Observation', 'latest recorded list of FLIPI factors'),
    'dlbcl_transformation_date': (
        EARLIEST, 'ConditionOccurrence, Observation', 'start date of the earliest recorded transformation'),
    'largest_lymph_node_size': (LATEST, 'Measurement', 'latest recorded value (21889-1)'),
    'serum_beta2_microglobulin_level': (LATEST, 'Measurement', 'latest recorded value (48094-6)'),
    'clonal_b_lymphocyte_count': (LATEST, 'Measurement', 'latest recorded value'),
    'clonal_bone_marrow_b_lymphocytes': (LATEST, 'Measurement', 'latest recorded value'),
    'ionized_calcium_level': (LATEST, 'Measurement', 'latest recorded value (17863-2)'),
    'albumin_corrected_serum_calcium_level': (LATEST, 'Measurement', 'latest recorded value (46099-8)'),
    'protein_expressions': (ALL, 'Measurement', 'every recorded protein marker with its answer'),
}
# Declared computed in the field descriptor, but nothing computes it: the
# column holds what was written, and null otherwise.
_DECLARED_COMPUTED_NOT_DERIVED = frozenset({'no_concomitant_medication_status'})
# Answers stated by the patient or a clinician that no recorded fact derives:
# field -> what a refresh does with the stored answer.
_STATED_ANSWERS = {
    'no_pre_existing_conditions': 'a refresh clears it only when a recorded condition contradicts it',
    'measurable_disease_iwcll': 'a refresh leaves it as it is',
}
# Columns a rule in the code decides, which no table above says. Each was read
# in patient_record_service / PatientRecord.save: (source, rule).
RULE_FIELDS = {
    'patient_age': ('Person (birth date)', 'completed years at the time the record is saved'),
    'tnbc_status': ('ER, PR and HER2 results', 'true when all three receptors are negative'),
    'measurable_disease_by_recist_status': (
        'Measurement (lesion size)', 'true or false by a size rule over the recorded lesions'),
    'btk_inhibitor_refractory': (
        'Observation, DrugExposure, Episode',
        'the curated answer when recorded, else inferred from progression on a BTK inhibitor'),
    'bcl2_inhibitor_refractory': (
        'Observation, DrugExposure, Episode',
        'the curated answer when recorded, else inferred from progression on a BCL2 inhibitor'),
    'pod24': ('diagnosis and progression dates', 'true when progression is within 730 days of first-line start'),
    'transformed_to_dlbcl': ('ConditionOccurrence', 'true when a DLBCL transformation is recorded'),
    'bone_only_metastasis_status': ('Observation, ConditionOccurrence', 'rule over the recorded metastatic sites'),
    'crab_reference_bounds': (
        'Measurement (reference ranges)', 'the reference bounds of the laboratory rows the CRAB rule reads, and a newest clearance it cannot read'),
    'b_symptoms': ('b_symptom_fever, b_symptom_night_sweats, b_symptom_weight_loss',
                   'true when any B symptom is recorded'),
    'prior_therapy': ('therapy_lines_count', 'wording for the number of stored lines'),
    'last_treatment': ('Episode', 'latest end date across the stored lines'),
    'disease_slug': ('disease', 'catalog slug for the disease name'),
    'disease_slugs': ('ConditionOccurrence', 'catalog slugs of every recorded cancer'),
    'flipi_risk_category': ('flipi_score', 'risk group for the score'),
    'activity_trend_30d': ('Measurement (device readings)', 'direction of daily steps over the last 30 days'),
    'blood_type': ('Measurement', 'ABO group and Rh type results combined'),
    'therapy_history_complete': (
        'TherapyHistoryAttestation', 'true when the therapy history has been attested, else null'),
    'tobacco_use_details': ('Observation', 'wording built from the latest smoking status'),
    'post_transformation_outcome': (
        'Death, Observation', 'Deceased when death follows the transformation, else the latest recorded outcome'),
    'lymphocyte_doubling_time': ('Measurement (lymphocyte counts)', 'computed from two or more dated counts'),
}


@dataclass(frozen=True)
class FieldEntry:
    name: str
    type: str
    category: str
    kind: str
    source: str
    method: str
    basis: str
    unregistered: bool
    default: str        # '' when the column's default is null
    paper_kind: str = ''  # the kind as the paper's appendix prints it (see paper_kinds)


def _type_label(field):
    internal = field.get_internal_type()
    if internal in ('CharField', 'TextField', 'EmailField', 'SlugField'):
        return 'text'
    if internal in ('IntegerField', 'SmallIntegerField', 'PositiveIntegerField', 'BigIntegerField',
                    'DecimalField', 'FloatField', 'BigAutoField', 'AutoField'):
        return 'number'
    if internal == 'BooleanField':
        return 'boolean'
    if internal == 'DateField':
        return 'date'
    if internal == 'DateTimeField':
        return 'datetime'
    if internal == 'JSONField':
        default = field.default() if callable(field.default) else None
        return 'object' if isinstance(default, dict) else 'list'
    if internal in ('ForeignKey', 'OneToOneField'):
        return 'reference'
    return internal


def default_label(field):
    """The column's non-null default as text, or '' when a new row holds null."""
    if not field.has_default():
        return ''
    value = field.default() if callable(field.default) else field.default
    if value is None:
        return ''
    if value == []:
        return 'empty list'
    if value == {}:
        return 'empty object'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if value == '':
        return 'empty text'
    return str(value)


def _curation():
    path = Path(settings.BASE_DIR) / 'omop_core' / 'data' / 'field_curation_v1.json'
    data = json.loads(path.read_text())
    approved = {
        row['field_name']: row for row in data['mappings'] if row.get('status') == 'approved'
    }
    formulas = {row['field_name']: row['formula'] for row in data['formulas'] if row.get('is_active')}
    return approved, formulas


def _wearable_fields():
    from omop_core.services import mappings, patient_record_service
    names = {field for fields in mappings.WEARABLE_METRIC_FIELDS.values() for field, _label in fields}
    names |= {spec[0] for spec in patient_record_service._EXTRA_WEARABLE_FIELDS.values()}
    return names


def _category(name, kind, tab):
    if kind == METADATA:
        return 'Metadata'
    if tab in ('behavior', 'wearable') or name.endswith('_30d') or name.startswith('wearable_'):
        return 'Behavioral & wearable'
    if tab == 'general':
        return 'Demographics & social'
    if kind in (INFERRED, DERIVED):
        return 'Derived and computed clinical fields'
    if tab in ('labs', 'blood', 'genomics'):
        return 'Laboratory values & biomarkers'
    if tab == 'treatment':
        return 'Treatment & therapy'
    if tab == 'disease':
        return 'Disease & staging'
    if kind in (ALIAS, UNIT):
        return 'Laboratory values & biomarkers'
    return 'Disease & staging'


def _classify(name, context):
    """(kind, source, method, basis, unregistered) for one column."""
    registry, derived, approved, formulas, wearable, descriptor, assertions = (
        context['registry'], context['derived'], context['approved'], context['formulas'],
        context['wearable'], context['descriptor'], context['assertions'],
    )
    registered = registry.get(name)

    if name in _METADATA_FIELDS:
        return METADATA, 'PatientRecord', 'record bookkeeping', 'metadata list', False
    if name in descriptor['person_copies']:
        return DIRECT, 'Person', 'copied from Person', 'field_descriptor person-equivalence list', False
    if name in ALIAS_COLUMNS:
        canonical, unit, fill = ALIAS_COLUMNS[name]
        method = {
            'copy': f'copy of {canonical}, same unit ({unit})',
            'scaled': f'{canonical} expressed in {unit}',
            'own row': (f'latest Measurement named for the analyte, not converted: {unit}. '
                        f'Can differ from {canonical}'),
        }[fill]
        return ALIAS, canonical, method, 'ALIAS_COLUMNS', False
    if name.endswith('_units'):
        return UNIT, name[:-len('_units')], 'unit text for the value column beside it', 'name suffix', False
    if name in wearable or name.endswith('_30d'):
        return (AGGREGATED, 'Measurement, Observation (device readings)',
                'statistic over the last 30 days of daily values', 'WEARABLE_METRIC_FIELDS', False)
    if name == 'wearable_last_sync_at':
        return LATEST, 'device uploads', 'time of the latest device sync', 'wearable metadata', False
    if name in formulas:
        return DERIVED, 'PatientRecord', f'formula: {formulas[name]}', 'active formula in field_curation_v1.json', False
    if name in _DECLARED_COMPUTED_NOT_DERIVED:
        return (ENTERED, 'direct entry or import into PatientRecord',
                'declared computed, but nothing computes it: null unless written',
                'no reader, formula or approved mapping', False)
    if name in _STATED_ANSWERS:
        return (ENTERED, 'direct entry into PatientRecord',
                f'the stated answer; {_STATED_ANSWERS[name]}', 'stated-answer list', False)
    if name in RULE_FIELDS:
        source, rule = RULE_FIELDS[name]
        return DERIVED, source, f'rule: {rule}', 'rule read from the code', False
    if name in READ_FIELDS:
        kind, source, method = READ_FIELDS[name]
        return kind, source, method, 'reader read from the code', False
    if name.endswith('_precision') and name[:-len('_precision')] in context['names']:
        base = name[:-len('_precision')]
        kind, source, _method, basis, unregistered = _classify(base, context)
        return kind, source, f'precision (day, month or year) of {base}', basis, unregistered
    if name in assertions:
        code, value_kind = assertions[name]
        if value_kind == 'inverse_boolean':
            return (DERIVED, 'Observation', f'negation of the latest recorded answer ({code})',
                    '_ASSERTION_FIELDS', False)
        return LATEST, 'Observation', f'latest recorded answer ({code})', '_ASSERTION_FIELDS', False
    if name in _LINE_RULE_FIELDS:
        return (DERIVED, 'projected therapy lines and their outcomes', 'rule over the stored lines',
                'therapy rule list', False)
    if name in _LINE_SUMMARY_FIELDS or name.startswith(_LINE_PREFIXES):
        if name.endswith(_LINE_ASSERTION_SUFFIXES):
            return (LATEST, 'Observation, Measurement, Episode',
                    'latest dated assertion attached to that stored line', 'therapy-line reader', False)
        return (INFERRED, 'Episode, EpisodeEvent',
                'projected from the stored OMOP episodes of the primary cancer; '
                'no line is built from DrugExposure at refresh', '_get_treatment_data', False)
    if registered and registered.selection_rule == 'composite':
        inputs = ', '.join(registered.constituent_fields or []) or 'other fields'
        return DERIVED, registered.omop_table, f'rule over {inputs}: {registered.description}', 'provenance registry', False
    if name in _LANGUAGE_FLAGS:
        return DIRECT, 'PersonLanguageSkill', 'flag for one language and skill', 'language flags', False
    if name in descriptor['computed']:
        return DERIVED, 'PatientRecord', 'rule over other fields', 'field_descriptor computed list', False
    if registered:
        kind = {'latest': LATEST, 'earliest': EARLIEST, 'all': ALL, 'boolean': DERIVED,
                'aggregate': AGGREGATED}.get(registered.selection_rule, LATEST)
        codes = registered.concept_codes or []
        coded = f' ({", ".join(str(code) for code in codes[:4])})' if codes else ''
        method = {
            LATEST: 'latest recorded value', EARLIEST: 'earliest recorded value',
            ALL: 'all recorded values', DERIVED: 'presence rule over the recorded rows',
            AGGREGATED: 'statistic over the rows',
        }[kind] + coded
        return kind, registered.omop_table, method, 'provenance registry', False
    if name in descriptor['person'] or name in descriptor['location']:
        table = 'Location' if name in descriptor['location'] else 'Person'
        return DIRECT, table, f'copied from {table}', 'field_descriptor', False
    if name in _CLEARED_NOT_DERIVED:
        return (ENTERED, 'direct entry into PatientRecord',
                'no reader fills it; a refresh clears it unless the value is a recorded user edit',
                'derived-field list without a reader', False)
    row = approved.get(name)
    if row:
        # An approved mapping is read at every refresh (_curated_values),
        # whether or not the refresh clears the column first.
        code = ' '.join(part for part in (row.get('vocabulary_id'), row.get('concept_code')) if part)
        kind = ALL if row.get('multiple') else LATEST
        rule = 'every recorded value' if kind == ALL else 'latest value'
        return (kind, (row.get('omop_table') or 'Measurement, Observation').capitalize()
                if (row.get('omop_table') or '').islower() else (row.get('omop_table') or 'Measurement, Observation'),
                f'approved field mapping{", " + code if code else ""}; {rule}', 'approved mapping', False)
    if name in derived or name in context['extractor_filled']:
        return LATEST, 'OMOP clinical tables', 'reader not registered; latest value by default', 'derived-field list', True
    return (ENTERED, 'direct entry or import into PatientRecord',
            'stored as written; no reader derives it, so a refresh leaves it as it is',
            'no reader, formula or approved mapping', False)


def model_fields():
    """The columns the model declares, in model order (not the automatic ``id``)."""
    from omop_core.models import PatientRecord
    return [field for field in PatientRecord._meta.concrete_fields if not field.auto_created]


def build_entries():
    """One FieldEntry per declared PatientRecord column, in model order."""
    from omop_core.derived_fields import _OMOP_DERIVED_FIELDS
    from omop_core.models import PatientRecord
    from omop_core.services import field_descriptor
    from omop_core.services import patient_record_service
    from omop_core.services import provenance_registry

    try:
        registry = provenance_registry.get_registry()
    except DatabaseError as exc:
        # No database: the static entries still classify most columns, but the
        # lab entries read from the mapping tables are missing, so say so.
        logger.warning('Field appendix built without the mapping tables (%s); lab sources come from '
                       'the static registry only', type(exc).__name__)
        registry = dict(provenance_registry._MANUAL_ENTRIES)
    approved, formulas = _curation()
    context = {
        'registry': registry,
        'derived': frozenset(_OMOP_DERIVED_FIELDS),
        'approved': approved,
        'formulas': formulas,
        'wearable': _wearable_fields(),
        'names': frozenset(field.name for field in model_fields()),
        'extractor_filled': patient_record_service.EXTRACTOR_FILLED_NOT_CLEARED_FIELDS,
        'assertions': {
            field: (code, value_kind)
            for code, (field, value_kind) in patient_record_service._ASSERTION_FIELDS.items()
        },
        'descriptor': {
            'person_copies': field_descriptor._DIRECT_PERSON_EQUIVALENCE_FIELDS,
            'computed': field_descriptor._COMPUTED_FIELDS | field_descriptor._COMPUTED_THERAPY_FIELDS,
            'person': field_descriptor._PERSON_FIELDS | field_descriptor.DEMOGRAPHIC_FIELDS
                      | {'date_of_birth_precision'},
            'location': field_descriptor._LOCATION_FIELDS,
        },
    }
    entries = []
    for field in model_fields():
        kind, source, method, basis, unregistered = _classify(field.name, context)
        entries.append(FieldEntry(
            name=field.name, type=_type_label(field),
            category=_category(field.name, kind, field_descriptor._classify_tab(field.name)),
            kind=kind, source=source, method=method, basis=basis, unregistered=unregistered,
            default=default_label(field),
        ))
    printed = paper_kinds(entries)
    return [replace(entry, paper_kind=printed[entry.name]) for entry in entries]


def paper_kinds(entries):
    """{column: kind} in the paper appendix's vocabulary.

    The appendix prints one kind per row and describes an alias or a unit label
    in the row's text, so those two take the kind of the column they repeat or
    accompany: an alias read from its own row is Selected (latest), a copied or
    scaled alias has its canonical column's kind, and a unit label has its
    value column's. Every other kind is printed as it is.
    """
    by_name = {entry.name: entry for entry in entries}

    def resolve(name, seen=()):
        entry = by_name.get(name)
        if entry is None or name in seen:
            return LATEST
        if entry.kind == ALIAS:
            canonical, _unit, fill = ALIAS_COLUMNS[name]
            return LATEST if fill == 'own row' else resolve(canonical, seen + (name,))
        if entry.kind == UNIT:
            return resolve(entry.source, seen + (name,))
        return entry.kind

    return {name: resolve(name) for name in by_name}


def field_names_at(revision):
    """Names of the PatientRecord columns in omop_core/models.py at a git revision."""
    source = subprocess.run(
        ['git', 'show', f'{revision}:omop_core/models.py'], cwd=str(settings.BASE_DIR),
        capture_output=True, text=True, check=True,
    ).stdout
    for node in ast.parse(source).body:
        if isinstance(node, ast.ClassDef) and node.name in ('PatientRecord', 'PatientInfo'):
            names = []
            for statement in node.body:
                if not (isinstance(statement, ast.Assign) and isinstance(statement.value, ast.Call)):
                    continue
                function = statement.value.func
                owner = getattr(function, 'value', None)
                if isinstance(function, ast.Attribute) and getattr(owner, 'id', None) == 'models':
                    names.extend(target.id for target in statement.targets if isinstance(target, ast.Name))
            return names
    raise ValueError(f'No PatientRecord model in omop_core/models.py at {revision}')


def compare(entries, appendix_rows):
    """Differences between generated entries and the appendix as it stands.

    ``appendix_rows`` is {section: [[name, type, kind, text], ...]}.
    """
    generated = {entry.name: entry for entry in entries}
    listed = {}
    for section, rows in appendix_rows.items():
        for row in rows:
            listed[row[0]] = {'section': section, 'type': row[1], 'kind': row[2], 'text': row[3]}
    kind_changes = [
        {'name': name, 'section': row['section'], 'appendix': row['kind'], 'code': generated[name].paper_kind,
         'kind': generated[name].kind, 'method': generated[name].method,
         'unregistered': generated[name].unregistered}
        for name, row in listed.items()
        if name in generated and row['kind'] != generated[name].paper_kind
    ]
    return {
        'listed': len(listed),
        'in_model': len(generated),
        'listed_not_in_model': sorted(set(listed) - set(generated)),
        'in_model_not_listed': sorted(set(generated) - set(listed)),
        'kind_changes': kind_changes,
        'sections': {section: len(rows) for section, rows in appendix_rows.items()},
    }


def render_markdown(entries, title_note=''):
    lines = ['# PatientRecord field appendix (generated)', '']
    lines.append('Generated by `manage.py generate_field_appendix` from the model and the '
                 'derivation tables. Do not edit by hand.' + (f' {title_note}' if title_note else ''))
    lines.append('')
    counts = {}
    for entry in entries:
        counts[entry.kind] = counts.get(entry.kind, 0) + 1
    lines.append(f'{len(entries)} columns. By kind: '
                 + '; '.join(f'{kind} {counts[kind]}' for kind in KINDS if kind in counts) + '.')
    lines.append('')
    lines += [
        'Kinds: **Direct** copied from one Person or Location value; **Selected (latest)**, '
        '**(earliest)**, **(all)** the newest, the oldest or every recorded value of a one-to-many source; '
        '**Aggregated** a statistic over a window of rows; **Inferred** projected from stored OMOP '
        'episodes (lines of therapy); **Clinically-derived** a rule or formula over other values; '
        '**Alias** repeats another column; **Unit label** the unit text of a value column; '
        '**Entered** stored as written, no reader derives it; **Metadata** record bookkeeping. '
        'An alias or unit label is "printed as" the kind of the column it repeats or accompanies '
        'where a listing gives one kind per row.',
        '',
    ]
    for category in CATEGORIES:
        rows = [entry for entry in entries if entry.category == category]
        if not rows:
            continue
        lines += [f'## {category} ({len(rows)} fields)', '',
                  '| Field | Type | Kind | Source | Method |', '|---|---|---|---|---|']
        for entry in rows:
            flag = ' [reader not registered: confirm]' if entry.unregistered else ''
            kind = entry.kind if entry.kind == entry.paper_kind else f'{entry.kind} (printed as {entry.paper_kind})'
            lines.append(f'| `{entry.name}` | {entry.type} | {kind} | {entry.source} | {entry.method}{flag} |')
        lines.append('')
    defaults = [entry for entry in entries if entry.default]
    lines += ['## Columns whose default is not null', '',
              'Every other column holds null until a value is derived or entered.', '',
              '| Field | Type | Default | Kind |', '|---|---|---|---|']
    lines += [f'| `{entry.name}` | {entry.type} | {entry.default} | {entry.kind} |' for entry in defaults]
    lines.append('')
    lines += ['## Columns that repeat another column', '',
              '| Column | Canonical column | Unit of this column | How it is filled |', '|---|---|---|---|']
    present = {entry.name for entry in entries}
    for name, (canonical, unit, fill) in ALIAS_COLUMNS.items():
        if name in present:
            lines.append(f'| `{name}` | `{canonical}` | {unit} | {fill} |')
    lines.append('')
    return '\n'.join(lines)


def as_json(entries):
    return [asdict(entry) for entry in entries]
