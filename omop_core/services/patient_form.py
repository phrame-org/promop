"""Portable patient-field form contract; no host auth or clinical formulas.

Bindings name existing fields, never translate answer codes or clinical units.
Unknown bindings are intentionally not inferred from casing/display labels.
Computed dependencies are navigation metadata, not permission to write a verdict.
"""
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from decimal import Decimal, InvalidOperation

from omop_core.models import PatientRecord
from omop_core.services.field_write_service import apply_field_writes, FieldWriteResult
from omop_core.services.patient_record_service import (
    MEETS_SLIM_INPUT_FIELDS,
    refresh_patient_record,
    recompute_patient_record_fields,
    imwg_flc_component_for_edit, slim_components_for_edit,
)
from omop_core.services.write_descriptor import build_writable_field_descriptor
from omop_core.services.write_refusal import WriteRefused
from omop_core.services.boolean_answers import BOOLEAN_ANSWERS
from omop_core.services.demographics import resolve_race_pair
from omop_core.services.creatinine_units import (
    CANONICAL_FIELD as CREATININE_CANONICAL,
    DEFAULT_UNIT as CREATININE_DEFAULT_UNIT,
    PAIR_FIELD as CREATININE_PAIR,
    UNIT_FIELD as CREATININE_UNIT,
    canonical_from_pair as creatinine_canonical_from_pair,
    canonical_in_range as creatinine_canonical_in_range,
    normalize_unit as normalize_creatinine_unit,
)
from omop_core.services.hemoglobin_units import (
    CANONICAL_FIELD as HEMOGLOBIN_CANONICAL,
    DEFAULT_UNIT as HEMOGLOBIN_DEFAULT_UNIT,
    PAIR_FIELD as HEMOGLOBIN_PAIR,
    UNIT_FIELD as HEMOGLOBIN_UNIT,
    canonical_from_pair as hemoglobin_canonical_from_pair,
    canonical_in_range as hemoglobin_canonical_in_range,
    normalize_unit as normalize_hemoglobin_unit,
)
from omop_core.services.blood_count_source_pairs import (
    PAIRS as COUNT_SOURCE_PAIRS,
    canonical_from_source as count_canonical_from_source,
    normalize_unit as normalize_count_unit,
)
from omop_core.services import direct_bilirubin_units
from omop_core.services.source_pair_dates import (
    SOURCE_PAIR_CANONICALS,
    SOURCE_PAIR_FIELDS,
    field_matches,
    pair_canonicals_in,
    pair_fields_match,
    pair_sources_in,
    remember_dates,
    stored_dates,
)
from omop_core.services.chemistry_units import (
    PAIRS as CHEMISTRY_SOURCE_PAIRS,
    canonical_from_pair as chemistry_canonical_from_pair,
    canonical_in_range as chemistry_canonical_in_range,
    normalize_unit as normalize_chemistry_unit,
    unit_hint as chemistry_unit_hint,
)

logger = logging.getLogger(__name__)


from omop_core.services.multi_answer import (  # noqa: E402
    FIELDS as _MULTI_ANSWER_FIELDS, SINGLE_FIELDS as _SINGLE_ANSWER_FIELDS,
)


def _multiple_answer_value(name, value, entry, stored):
    """The stored comma-joined form of a list answer (#2574)."""
    from omop_core.services.multi_answer import AnswerConflict, normalise, option_values
    try:
        return normalise(
            value, options=option_values(entry.get('options')), stored=stored,
            field=name)
    except AnswerConflict as exc:
        raise WriteRefused(f'{name}: {exc}') from exc
    except ValueError as exc:
        raise WriteRefused(
            f'{name}: {str(exc)!r} is not one of the listed answers; '
            'choose an option or remove it.') from exc


def _single_answer_value(name, value, entry, stored):
    """The stored text of one curated answer (#2969)."""
    from omop_core.services.multi_answer import normalise_single, option_values
    try:
        return normalise_single(
            value, options=option_values(entry.get('options')), stored=stored)
    except ValueError as exc:
        raise WriteRefused(
            f'{name}: {str(exc)!r} is not one of the listed answers; '
            'choose an option or clear the field.') from exc


def _check_projected_text_length(name, value, projection):
    """Refuse a string fact whose projected text exceeds value_as_string."""
    from omop_core.services.omop_projection import string_fact_value
    if len(string_fact_value(value, projection)) > 60:
        raise WriteRefused(
            f'{name}: this scalar write supports at most 60 characters; '
            'no value was saved.')


def _is_empty_projection_value(value):
    """True for the empty shapes an autosave echoes for a JSON/list field."""
    return value is None or value == '' or value == [] or value == () or value == {}


def _profile_record_value(name, value, entry):
    """Translate a profile display choice to the code PatientRecord stores.

    Gender is the one profile column whose stored value is a code (M/F), while
    the form's descriptor offers display labels (Male/Female). Race and
    ethnicity are stored as the submitted text. Whitespace-only values are
    clears, normalized here so PatientRecord and Person/Location agree.
    """
    if isinstance(value, str):
        value = value.strip() or None
    if name != 'gender' or not isinstance(value, str):
        return value
    for option in entry.get('options') or []:
        if str(option.get('value')).casefold() == value.casefold():
            return option.get('code') or value
    return value


def fact_date_or_error(raw, field):
    """The clinical date carried by a dated edit, or the refusal to explain it.

    Returns ``(date, None)`` or ``(None, message)``. The message is built here
    from the parsed input rather than from a raised exception, so a caller that
    answers 400 can return it without exposing exception text
    (code scanning `py/stack-trace-exposure`).

    A date is never inferred: an unknown date must not become "today" and a
    future date is not a measurement that happened (clinical-event-time-policy).
    """
    from datetime import date

    if not isinstance(raw, str) or not raw:
        return None, f'{field}: a dated result requires a date.'
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        return None, f'{field}: a result date must be YYYY-MM-DD.'
    if parsed > timezone.localdate():
        return None, f'{field}: a result date cannot be in the future.'
    return parsed, None


def parse_fact_date(raw, field):
    """The clinical date carried by a dated edit; raises on a refused date."""
    parsed, error = fact_date_or_error(raw, field)
    if error is not None:
        raise WriteRefused(error)
    return parsed


def _project_side_effects(person, direct, projections, authorship=None, dates=None,
                          patient_author=False, skip_condition_codes=(),
                          previous_values=None, disease_edited=False):
    """Mirror PatientRecord answers into OMOP without risking the saved answer.

    The record write already happened and is the source of truth; a projection
    failure must not roll it back or fail the request (#5521). ``authorship``
    carries the caller's self-report typing and provenance, exactly as the
    native PATCH does, so a patient answer does not take over a clinical fact
    when 32865 is available. Without it, only pinned current-state fields skip
    projection; non-pinned fields keep the recipe type and may update a
    matching same-day clinical fact, as the native PATCH also does.
    ``dates`` carries the clinical date of a dated edit, so a correction lands
    on the day the result was observed rather than the day it was typed.
    ``patient_author`` without resolved authorship means concept 32865 is not
    loaded: only pinned current-state fields must skip projection; other fields
    keep the recipe type, matching the native PATCH.
    """
    acknowledged = set()
    from omop_core.services.condition_codes import (
        CONDITION_CODE_FIELDS, CONDITION_WRITER_FIELDS, project_condition_codes,
        withdraw_disease_projection,
    )
    condition_edits = {
        name: direct[name] for name in CONDITION_CODE_FIELDS
        if name in direct and name not in skip_condition_codes
    }
    if condition_edits:
        acknowledged |= project_condition_codes(
            person, condition_edits, dates=dates, authorship=authorship,
            previous_values=previous_values, patient_author=patient_author,
            withdraw_title=disease_edited)
    elif disease_edited:
        withdraw_disease_projection(
            person, authorship=authorship, patient_author=patient_author)
    if not projections:
        return acknowledged
    from omop_core.services.omop_projection import project_single_value
    from omop_core.services.write_descriptor import PINNED_PROJECTION_FIELDS

    # The descriptor only advertises a projection whose concepts resolved, and
    # the view only supplies a self-report type it found, so nothing here can
    # fail a foreign key at commit. The guard below is for anything else:
    # project_single_value keeps its own savepoint, but a failure before it
    # gets there must not take the saved answer with it.
    for name, projection in projections.items():
        if (name not in direct or not projection
                or name in CONDITION_WRITER_FIELDS):
            continue
        if patient_author and not authorship and name in PINNED_PROJECTION_FIELDS:
            # Without 32865 the patient's fact cannot be told apart from a
            # clinical one; a current-state answer must not overwrite today's
            # clinical fact. Non-pinned fields keep the recipe type. A No is
            # still dated, so an older Yes cannot come back over it (#3030).
            if (projection.get('affirmative_only')
                    and direct[name] in (False, None, '')):
                from omop_core.services.omop_projection import record_affirmative_withdrawal
                record_affirmative_withdrawal(person, name)
            continue
        try:
            changed = project_single_value(
                person, name, direct[name], projection, acknowledge_existing=True,
                fact_date=(dates or {}).get(name),
                **(authorship or {}),
            )
            # A pinned current-state answer stays pending on the record even
            # after its fact is written: derivation does not read that row back
            # as the answer (matches the native PATCH's `projected` set).
            if changed and name not in PINNED_PROJECTION_FIELDS:
                acknowledged.add(name)
        except Exception:
            logger.warning(
                'OMOP projection failed for %s; the PatientRecord answer is saved', name,
            )
    return acknowledged


FIELD_BINDINGS = {
    'bmi': ['bmi', 'bmiMin', 'bmiMax'],
    'weight': ['weight'], 'height': ['height'],
    'disease': ['disease'], 'gender': ['gender'],
    'date_of_birth': ['dateOfBirth'], 'patient_age': ['patientAge', 'ageMin', 'ageMax'],
    'ecog_performance_status': ['ecogPerformanceStatus'],
    'karnofsky_performance_score': ['karnofskyPerformanceScore'],
    'planned_therapies': ['plannedTherapies'],
    'meets_slim': ['meetsSLIM'], 'meets_crab': ['meetsCRAB'],
    'clonal_plasma_cells': ['clonalPlasmaCells'],
    'kappa_flc': ['kappaFLC'], 'lambda_flc': ['lambdaFLC'],
    'bone_lesions': ['boneLesions'],
    'hemoglobin_g_dl': ['hemoglobinLevel'],
    'platelet_count_thousand_per_ul': ['plateletCount'],
    'wbc_count_thousand_per_ul': ['whiteBloodCellCount'],
    'anc_thousand_per_ul': ['absoluteNeutrophileCount'],
    'serum_calcium_mg_dl': ['serumCalciumLevel'],
    'ionized_calcium_mg_dl': ['ionizedCalciumLevel'],
    'albumin_corrected_serum_calcium_mg_dl': ['albuminCorrectedSerumCalciumLevel'],
    'creatinine_clearance_rate': ['creatinineClearanceRate'],
    'serum_creatinine_mg_dl': ['serumCreatinineLevel'],
    'estrogen_receptor_status': ['estrogenReceptorStatus'],
    'progesterone_receptor_status': ['progesteroneReceptorStatus'],
    'her2_status': ['her2Status'], 'hr_status': ['hrStatus'],
    'tnbc_status': ['tnbcStatus'], 'ki67_proliferation_index': ['ki67ProliferationIndex'],
    'monoclonal_protein_serum': ['monoclonalProteinSerum'],
    'monoclonal_protein_urine': ['monoclonalProteinUrine'],
    'measurable_disease_imwg': ['measurableDiseaseImwg', 'measurableDiseaseImwgRequired'],
    # CB Trial Details names these two by their PatientRecord column in
    # camelCase; without a binding the shared form cannot resolve the row even
    # though migration 0160 makes the field writable.
    'no_mental_health_disorder_status': ['noMentalHealthDisorderStatus'],
    'no_substance_use_status': ['noSubstanceUseStatus'],
    # Trial Details names the six current-diagnosis questions in camelCase
    # (#5521); without a binding the shared form cannot resolve the row.
    'mgus': ['mgus'],
    'smoldering_multiple_myeloma': ['smolderingMultipleMyeloma'],
    'waldenstrom_macroglobulinemia': ['waldenstromMacroglobulinemia'],
    'igm_multiple_myeloma': ['igmMultipleMyeloma'],
    'al_amyloidosis': ['alAmyloidosis'],
    'poems_syndrome': ['poemsSyndrome'],
    'flipi_score': ['flipiScore'], 'gelf_criteria_status': ['gelfCriteriaStatus'],
    'tumor_grade': ['tumorGrade'], 'stage': ['stage'],
    'peripheral_neuropathy_grade': ['peripheralNeuropathyGrade'],
    'largest_lymph_node_size': ['largestLymphNodeSize'], 'spleen_size': ['spleenSize'],
    'mipi_risk': ['mipiRisk', 'mipiRisksRequired'],
    'mipi_c_risk': ['mipiCRisk', 'mipiCRisksRequired'],
    'ldh_u_l': ['lactateDehydrogenaseLevel'],
    'ldh_uln': ['lactateDehydrogenaseLevelUln'],
    'high_risk_mcl_criteria': ['highRiskMclCriteriaRequired', 'highRiskMclCriteriaExcluded',
                               'highRiskMclCriteriaSufficientAny'],
}

# Ported navigation from CB SUBFORM_ATTRS_MAPPING/DERIVED_SUBFORM_INPUTS.
# Unreviewed result equivalence is explicit, rather than silently replacing the
# CB rule or allowing an input change to appear to establish that verdict.
FORM_INPUTS = {
    'bmi': ['weight', 'height'],
    # Kept in step with `write_descriptor._COMPUTED_INPUTS['meets_slim']` by a test:
    # this table is still what the form serves, so it must not disagree with the
    # derivation, which reads the FLC ratio and does not infer the MRI criterion
    # from `bone_lesions`.
    'meets_slim': ['clonal_plasma_cells', 'kappa_flc', 'lambda_flc', 'kappa_lambda_ratio'],
    'meets_crab': ['serum_calcium_mg_dl', 'creatinine_clearance_ml_min',
                   'egfr_ml_min_173m2', 'serum_creatinine_mg_dl',
                   'hemoglobin_g_dl', 'bone_lesions'],
    'tnbc_status': ['estrogen_receptor_status', 'progesterone_receptor_status', 'her2_status'],
    'hr_status': ['estrogen_receptor_status', 'progesterone_receptor_status'],
    # Navigate to existing source controls; never expose a host-withheld age
    # value or invent an LDH-ULN alias. These lists do not calculate MIPI, whose
    # separate input/result compatibility gate remains in force.
    'mipi_risk': ['date_of_birth', 'ecog_performance_status', 'ldh_u_l', 'ldh_upper_limit_normal', 'wbc_count_thousand_per_ul'],
    'mipi_c_risk': ['date_of_birth', 'ecog_performance_status', 'ldh_u_l', 'ldh_upper_limit_normal',
                    'wbc_count_thousand_per_ul', 'ki67_proliferation_index'],
    # The renal verdict uses PROMOP's own eGFR/creatinine rule; editing an input
    # never writes the verdict. Hepatic and haematological adequacy are patient
    # answers since #5986, not derivations, so they are not computed nodes.
    'renal_adequacy_status': ['date_of_birth', 'gender', 'serum_creatinine_mg_dl',
                              'creatinine_clearance_ml_min'],
    'high_risk_mcl_criteria': ['mipi_risk', 'mipi_c_risk', 'ki67_proliferation_index',
                               'cytogenetic_markers', 'largest_lymph_node_size',
                               'spleen_size', 'alc_thousand_per_ul'],
    # Trial Details reads these two patient attributes as answers, and both are
    # derived from facts the patient already records: no column exists, so the
    # row navigates to the sources instead of offering a second place to type
    # the verdict. The values themselves are `PatientRecord` properties.
    'abnormal_kappa_lambda_ratio': ['kappa_flc', 'lambda_flc'],
    'day_since_stem_cell_transplant': ['sct_date'],
    # Age is materialised on the record but its only input is the birth date,
    # with the precision control the date editor already carries. A host may
    # show the age; editing it edits the date (#5664).
    'patient_age': ['date_of_birth'],
}
COMPATIBILITY_GATES = {
    'meets_slim': 'The SLiM result is not authored by this form and its full parity with Trial Details '
                  'is pending clinical review: CB includes MRI lesions; PROMOP derives marrow/FLC criteria '
                  'with different unknown/history semantics. The source facts remain editable.',
    'meets_crab': 'The CRAB result is not authored by this form and its parity with Trial Details is '
                  'pending clinical review. The source facts it is derived from remain editable.',
    'mipi_risk': 'PROMOP does not yet expose MIPI as a reviewed PatientRecord result. '
                 'Its source facts remain editable; the result is not.',
    'mipi_c_risk': 'PROMOP does not yet expose MIPI-c as a reviewed PatientRecord result. '
                   'Its source facts remain editable; the result is not.',
    'renal_adequacy_status': 'PROMOP derives its own renal verdict from eGFR and creatinine; Trial Details '
                             'uses CB\'s clearance/eGFR rule. The result is not authored here, while the '
                             'source facts remain editable.',
    'high_risk_mcl_criteria': 'The complete MCL result and source-field bindings require review. '
                              'Its navigable inputs remain editable; the result is not.',
}
# Reviewed patient-facing labels and units for fields whose model verbose_name
# is not the label a patient should read, or where the unit belongs beside the
# control instead of in a separate companion field. The native tabs already use
# these; the shared form must agree with them, including inside computed
# subforms (MIPI, #4559).
FORM_LABELS = {
    'race_other_detail': ('Please specify', None),
    # #5986 qualitative organ-function answers. No native tab renders these
    # since cancerbot#6155; the labels stay for the shared form.
    'hepatic_adequacy_status': ('Hepatic adequacy', None),
    'haematological_adequacy_status': ('Haematological adequacy', None),

    # Labs: the label carries the acronym, the second element the reviewed unit
    # in its storage code (the client maps UCUM to display wording, #2610).
    'ldh_u_l': ('LDH', 'U/L'),
    'ldh_upper_limit_normal': ('LDH upper limit of normal', 'U/L'),
    'wbc_count_thousand_per_ul': ('WBC count', '10*3/uL'),
    'anc_thousand_per_ul': ('ANC', '10*3/uL'),
    'alc_thousand_per_ul': ('ALC', '10*3/uL'),
    'amc_thousand_per_ul': ('AMC', '10*3/uL'),
    'rbc_million_per_ul': ('RBC count', '10*6/uL'),
    'ast_u_l': ('AST', 'U/L'),
    'alt_u_l': ('ALT', 'U/L'),
    # Legacy pair replaced by ast_u_l/alt_u_l in the tabs, still served.
    'liver_enzyme_levels_ast': ('AST', 'U/L'),
    'liver_enzyme_levels_alt': ('ALT', 'U/L'),
    'bun_mg_dl': ('Blood urea nitrogen', 'mg/dL'),
    'egfr': ('eGFR', 'mL/min/1.73m2'),
    'egfr_ml_min_173m2': ('eGFR', 'mL/min/1.73m2'),
    'hba1c_percent': ('HbA1c', '%'),
    # A ratio, not a unit: {ratio} fields carry no physical unit (#2610).
    'inr': ('INR', None),
    'ptt_seconds': ('aPTT', 's'),
    'pt_seconds': ('Prothrombin time', 's'),
    'prothrombin_time_uln': ('Prothrombin time ULN', None),
    'activated_partial_thromboplastin_time_uln': (
        'Activated partial thromboplastin time ULN', None),
    'esr': ('ESR', 'mm/h'),
    'psa_ng_ml': ('PSA', 'ng/mL'),
    'beta2_microglobulin': ('Beta-2 microglobulin', 'mg/L'),
    'serum_beta2_microglobulin_level': ('Serum Beta-2 microglobulin', 'mg/L'),
    'cea_ng_ml': ('CEA', 'ng/mL'),
    'ca19_9_u_ml': ('CA 19-9', 'U/mL'),
    'bnp_pg_ml': ('BNP', 'pg/mL'),
    'bmi': ('BMI', None),
    'body_bmi_avg_30d': ('Body Mass Index', 'kg/m²'),
    'vo2_max_avg_30d': ('VO2 max', 'mL/kg/min'),
    'walking_hr_avg_30d': ('Walking HR', 'bpm'),
    'ecog_performance_status': ('ECOG performance status', None),
    'ecog_assessment_date': ('ECOG assessment date', None),
    # #3126: the reviewed fields ask completion and tip distance, not a
    # normal/abnormal result or an organ diameter.
    'pulmonary_function_test_result': ('Pulmonary function test done', None),
    # #3066: whether bone imaging was performed, whatever it found.
    'bone_imaging_result': ('Bone imaging performed', None),
    'spleen_size': ('Spleen tip distance', 'cm'),
    'ki67_proliferation_index': ('Ki-67 proliferation index', '%'),
    'mipi_risk': ('MIPI Risk', None),
    'mipi_c_risk': ('MIPI-C Risk', None),
    'mrd_status': ('MRD status', None),
    'first_line_mrd_status': ('First-line MRD status', None),
    'second_line_mrd_status': ('Second-line MRD status', None),
    'later_mrd_status': ('Later-line MRD status', None),
    'pod24': ('POD24 status', None),
    'measurable_disease_imwg': ('Measurable disease (IMWG)', None),
    'measurable_disease_iwcll': ('Measurable disease (IWCLL)', None),
    'her2_status': ('HER2 status', None),
    # The native tab spells these two out; the shared form agrees (#2652).
    'tnbc_status': ('Triple negative status', None),
    'hr_status': ('HR status', None),
    'tp53_disruption': ('TP53 disruption', None),
    'hrd_status': ('HRD status', None),
    'pd_l1_assay': ('PD-L1 assay', None),
    'pd_l1_tumor_cells': ('PD-L1 status', '%'),
    'pd_l1_ic_percentage': ('PD-L1 IC', '%'),
    'pd_l1_combined_positive_score': ('PD-L1 combined positive score', None),
    'oncotype_dx_score': ('Oncotype DX score', None),
    'btk_inhibitor_refractory': ('BTK inhibitor refractory', None),
    'bcl2_inhibitor_refractory': ('BCL-2 inhibitor refractory', None),
    # One row per finding; the symbol is the label, so the fallback cannot
    # flatten a gene name into prose (#2652).
    'genomics_atm': ('Genomics ATM', None),
    'genomics_atm_atr': ('Genomics ATM/ATR', None),
    'genomics_bcl2': ('Genomics BCL2', None),
    'genomics_bcl2_amplification': ('Genomics BCL2 amplification', None),
    'genomics_bcl6': ('Genomics BCL6', None),
    'genomics_braf': ('Genomics BRAF', None),
    'genomics_brca1': ('Genomics BRCA1', None),
    'genomics_brca2': ('Genomics BRCA2', None),
    'genomics_ccnd1': ('Genomics CCND1', None),
    'genomics_cdkn2a': ('Genomics CDKN2A', None),
    'genomics_chromothripsis': ('Genomics chromothripsis', None),
    'genomics_complex_karyotype': ('Genomics complex karyotype', None),
    'genomics_complex_karyotype_excl_t1114': (
        'Genomics complex karyotype excluding t(11;14)', None),
    'genomics_crebbp': ('Genomics CREBBP', None),
    'genomics_del11q': ('Genomics del(11q)', None),
    'genomics_del13q': ('Genomics del(13q)', None),
    'genomics_del17p': ('Genomics del(17p)', None),
    'genomics_dis3': ('Genomics DIS3', None),
    'genomics_esr1': ('Genomics ESR1', None),
    'genomics_ezh2': ('Genomics EZH2', None),
    'genomics_fam46c': ('Genomics FAM46C', None),
    'genomics_gain1q': ('Genomics gain(1q)', None),
    'genomics_hyperdiploidy': ('Genomics hyperdiploidy', None),
    'genomics_igh': ('Genomics IGH', None),
    'genomics_kmt2d': ('Genomics KMT2D', None),
    'genomics_kras': ('Genomics KRAS', None),
    'genomics_myc': ('Genomics MYC', None),
    'genomics_notch1': ('Genomics NOTCH1', None),
    'genomics_notch1_notch2': ('Genomics NOTCH1/NOTCH2', None),
    'genomics_notch2': ('Genomics NOTCH2', None),
    'genomics_nras': ('Genomics NRAS', None),
    'genomics_nsd2': ('Genomics NSD2', None),
    'genomics_palb2': ('Genomics PALB2', None),
    'genomics_pik3ca': ('Genomics PIK3CA', None),
    'genomics_sf3b1': ('Genomics SF3B1', None),
    'genomics_smarca4': ('Genomics SMARCA4', None),
    'genomics_t1114': ('Genomics t(11;14)', None),
    'genomics_t1416': ('Genomics t(14;16)', None),
    'genomics_t414': ('Genomics t(4;14)', None),
    'genomics_tp53': ('Genomics TP53', None),
    'genomics_trisomy12': ('Genomics trisomy 12', None),
    'genomics_xbp1': ('Genomics XBP1', None),
    'clonal_b_lymphocyte_count': ('Clonal B lymphocyte count', None),
    'kappa_flc': ('Kappa free light chains', None),
    'lambda_flc': ('Lambda free light chains', None),
    'flipi_score': ('FLIPI score', None),
    'flipi_risk_category': ('FLIPI risk category', None),
    'flipi_score_options': ('FLIPI score options', None),
    'gelf_criteria_status': ('GELF criteria status', None),
    'gelf_criteria_options': ('GELF criteria options', None),
    # Legacy aliases of ldh_u_l, still served to descriptor consumers.
    'ldh': ('LDH', 'U/L'),
    'ldh_level': ('LDH', 'U/L'),
    'date_of_birth': ('Date of birth', None),
    # Acronyms the fallback would flatten to "Sct date"/"Dlbcl transformation
    # date": `capitalize()` lower-cases the rest of the verbose name, and CB
    # derives its precision companions from these labels (#2601).
    'sct_date': ('SCT date', None),
    'dlbcl_transformation_date': ('DLBCL transformation date', None),
    # The descriptor serves the companions itself, so they inherit nothing from
    # the date's entry; without these the same response would say "SCT date"
    # beside "Sct date precision" (#2601 review).
    'sct_date_precision': ('SCT date precision', None),
    'dlbcl_transformation_date_precision': ('DLBCL transformation date precision', None),
    'sct_eligibility': ('SCT eligibility', None),
    'transformed_to_dlbcl': ('Transformed to DLBCL', None),
    'hiv_status': ('HIV status', None),
    # The inverted view of hiv_status; the row asks the negated question.
    'no_hiv_status': ('No HIV', None),
    'no_hepatitis_b_status': ('No hepatitis B', None),
    'no_hepatitis_c_status': ('No hepatitis C', None),
    'hepatitis_b_status': ('Hepatitis B status', None),
    'hepatitis_c_status': ('Hepatitis C status', None),
}


# No PatientRecord field is refused here: death date has its dated assertion
# writer (#5602), and relapse/refractory answers are stored as the native
# serializer's therapy_overrides (#5605/#5604).
DEDICATED_WRITES = {}

# Inferred by default from therapy-line outcomes, but the native serializer
# already stores an explicit answer in PatientRecord.therapy_overrides so a
# refresh does not replace it. The shared form must use that same contract
# rather than writing the derived column directly (#5605/#5604).
THERAPY_OVERRIDE_FIELDS = frozenset({'relapse_count', 'treatment_refractory_status'})


def _attach_latest_fact_dates(record, entries):
    """Name the latest recorded date per dated field for this patient, in place.

    The date is metadata about the fact that currently wins derivation, so a
    correction can target it instead of defaulting to today. Lab result dates
    come from derivation's own selection rather than a second implementation
    of its rules.
    """
    from django.db.models import Max
    from omop_core.models import Observation

    measurement_names = set()
    measurement_concepts = {}
    observation_concepts = {}
    # A dated field without a projection of its own is a source pair: the
    # editable cell count is stored on PatientRecord while the canonical
    # thousands/µL measurement records the event. Derivation already copies the
    # canonical's date to the legacy alias, so the alias is where the source's
    # latest date comes from; requiring projection metadata on every dated field
    # raised KeyError for these and blanked the whole shared form.
    unprojected_dated = set()
    for name, entry in entries.items():
        if not entry.get('dated'):
            continue
        projection = entry.get('projection') or {}
        if projection.get('concept_id') is None:
            if not projection:
                unprojected_dated.add(name)
            continue
        if projection['omop_table'] == 'measurement':
            measurement_names.add(name)
            measurement_concepts[name] = projection['concept_id']
        else:
            observation_concepts.setdefault(
                projection['concept_id'], []).append(name)
    latest = {}
    if measurement_names or unprojected_dated:
        from omop_core.services.patient_record_service import _get_laboratory_data
        lab_dates = {}
        _get_laboratory_data(record.person, dates_out=lab_dates)
        for name in measurement_names | unprojected_dated:
            if lab_dates.get(name) is not None:
                latest[name] = lab_dates[name]
    if observation_concepts:
        rows = (
            Observation.objects.filter(
                person=record.person, is_erroneous=False,
                observation_concept_id__in=observation_concepts)
            .values('observation_concept_id').annotate(latest=Max('observation_date'))
        )
        for row in rows:
            for name in observation_concepts[row['observation_concept_id']]:
                latest[name] = row['latest']
    for name, value in latest.items():
        entries[name]['latest_date'] = value.isoformat()
    edited = set(getattr(record, 'user_edited_fields', None) or [])
    for name in edited:
        entry = entries.get(name)
        if entry is not None and entry.get('dated'):
            # The reader's pair may be older than the newest fact — or have no
            # projected fact at all. Either way the editor must ask for the
            # correction date instead of defaulting to `latest_date` (or today)
            # and filing the edit on a different result.
            entry['user_edited'] = True


def patient_form_descriptors(descriptor=None, *, readable_fields=None, writable=True,
                             record=None, include_latest_dates=True):
    """Enrich the existing descriptor, without granting any additional writes."""
    descriptor = build_writable_field_descriptor() if descriptor is None else descriptor
    model_fields = {field.name: field for field in PatientRecord._meta.fields}
    result = {}
    descriptor = dict(descriptor)
    descriptor['patient_name'] = {'kind': 'direct', 'writable': True, 'target': 'patient_record', 'value_kind': 'string'}
    # `__descriptor__` is the envelope, not a field: it carries the schema
    # version and documentation pointer. Enriching it would invent a label and
    # a control for it.
    names = {name for name in set(descriptor) | set(FORM_INPUTS)
             if not name.startswith('__')}
    if readable_fields is not None:
        # Synthetic blocked computed nodes may expose input navigation, never
        # model data withheld by the embedding host.
        names &= set(readable_fields) | (set(FORM_INPUTS) - set(model_fields))
    for name in sorted(names):
        entry = dict(descriptor.get(name) or {
            'kind': 'computed', 'writable': False, 'reason': 'Computed result; edit its source inputs.',
        })
        field = model_fields.get(name)
        reviewed_label, reviewed_unit = FORM_LABELS.get(name, (None, None))
        entry['label'] = reviewed_label or entry.get('label') or (
            str(field.verbose_name).replace('_', ' ').capitalize() if field
            else name.replace('_', ' ').capitalize())
        # A projection owns the unit of the fact it writes (#2652 review): a
        # reviewed display unit must not silently become that row's
        # `unit_source_value`, so it only fills entries that never project.
        if reviewed_unit and not entry.get('unit') and not entry.get('projection'):
            entry['unit'] = reviewed_unit
        entry['bindings'] = FIELD_BINDINGS.get(name, [])
        kind = field.get_internal_type() if field else ''
        entry['control'] = ('boolean' if kind == 'BooleanField' else 'number'
                            if kind in ('FloatField', 'DecimalField', 'IntegerField', 'PositiveIntegerField')
                            else 'date' if kind == 'DateField' else 'text')
        if kind == 'BooleanField' and name in BOOLEAN_ANSWERS:
            positive, negative = BOOLEAN_ANSWERS[name]
            entry['answer_labels'] = {'true': positive, 'false': negative}
        if name in FORM_INPUTS:
            entry['inputs'] = list(FORM_INPUTS[name])
            entry.update(kind='computed', writable=False)
        if name == 'planned_therapies':
            entry.update(options_source='therapy_regimens', multiple=True)
        if record is not None and name in (
                'first_line_outcome', 'second_line_outcome', 'later_outcome'):
            from omop_core.services.treatment_catalog import outcomes_for_disease
            outcome_options = outcomes_for_disease(getattr(record, 'disease', '') or '')
            entry['options'] = [
                {'value': row['value'], 'label': row['label']}
                for row in outcome_options
            ]
            entry['control'] = 'select'
            if not outcome_options:
                entry['options_note'] = (
                    'No disease-specific outcome catalog is available for this diagnosis yet.')
        if name in COMPATIBILITY_GATES:
            entry['compatibility_reason'] = COMPATIBILITY_GATES[name]
            # The gate withholds permission to author the RESULT, not permission
            # to record the source facts it is derived from. Those inputs are
            # ordinary writable fields; a host must keep the result read-only and
            # must not present an input edit as establishing the result.
            entry['compatibility_scope'] = 'result'
        projection = entry.get('projection') or {}
        unsupported = DEDICATED_WRITES.get(name)
        # A best-effort projection is written to PatientRecord first; the fact is
        # a side effect that need not be readable back. An ordinary direct field
        # whose mapping targets an occurrence is saved on PatientRecord without
        # authoring that occurrence, because it cannot be derived back into the
        # current answer.
        if (projection and not projection.get('best_effort')
                and entry.get('value_kind') == 'json'):
            unsupported = 'This field requires its dedicated structured-data editor.'
        # An entry that names its own endpoint (genetic_mutations -> the
        # genomics API) HAS that dedicated editor: `writable` tells the host to
        # offer it. The shared-form PATCH still refuses it, because its target
        # is not patient_record (apply_patient_form_patch).
        if (entry.get('kind') == 'editable' and not projection
                and 'concept_id' not in entry and not entry.get('endpoint')):
            unsupported = 'This field requires its dedicated structured-data editor.'
        if record is not None and name in ('height', 'weight'):
            unit = getattr(record, f'{name}_units')
            canonical_unit = 'cm' if name == 'height' else 'kg'
            if unit and unit != canonical_unit and getattr(record, name) is not None:
                unsupported = f'This value uses {unit}; canonical-unit editing requires a reviewed conversion.'
            entry['unit'] = unit or canonical_unit
        if unsupported:
            entry.update(writable=False, reason=unsupported)
        if not writable and entry.get('writable'):
            entry.update(writable=False, read_only_for_caller=True,
                         reason='Editing is not available for this patient in the current session.')
        result[name] = entry
    if record is not None:
        result = scope_outcome_options(result, getattr(record, 'disease', None) or '')
    if record is not None and include_latest_dates:
        _attach_latest_fact_dates(record, result)
    return result


def scope_outcome_options(entries, disease):
    """Scope shared-form therapy-line outcome choices to the patient's disease."""
    outcome_fields = [
        name for name in (
            'first_line_outcome', 'second_line_outcome', 'later_outcome',
        )
        if name in entries and 'options' in entries[name]
    ]
    if not outcome_fields:
        return entries
    from omop_core.services.treatment_catalog import outcomes_for_disease

    options = [
        {'value': row['value'], 'label': row['label']}
        for row in outcomes_for_disease(disease or '')
    ]
    return {
        **entries,
        **{name: {**entries[name], 'options': options} for name in outcome_fields},
    }


def _pair_write_plan(direct, pair_pending, fact_dates, record):
    from omop_core.services.source_pair_dates import entry_default_sources
    """The day to remember per source pair this form wrote, and unchanged echoes.

    Called before the submitted values are written to ``record``, so an
    unchanged re-send is recognised as one: it keeps the day the pair was first
    entered rather than moving the answer to today on every autosave echo. A
    changed number or unit is a new result and dates from today; a legacy pair
    with no recorded day stays undated. A dated edit names its day.

    An unchanged pair that was **not** pending is an echo of a value derivation
    already backs, not an edit: it is returned separately so the caller does not
    protect it. Marking it pending would hide every later import behind a value
    the reader never authored (#2426).
    """
    sent = set(direct) | set(pair_pending)
    sources = pair_sources_in(sent)
    if not sources:
        return {}, set(), set(), set()
    stored = stored_dates(record)
    stored_defaults = entry_default_sources(record)
    pending = set(record.user_edited_fields or [])
    today = timezone.localdate()
    dates, echoes, entered_default, retried = {}, set(), set(), set()
    for source in sources:
        canonical = SOURCE_PAIR_CANONICALS[source]
        day = fact_dates.get(source) or fact_dates.get(canonical)
        if day is not None:
            fact_dates.setdefault(canonical, day)
            dates[source] = day
            continue
        fields = SOURCE_PAIR_FIELDS[source] & sent
        # A unit compares by its storage code: a stored `g/dl` is the same unit
        # as the submitted `G/DL`, so an autosave echo is not dated today and
        # does not hide a later import (#2508).
        changed = not pair_fields_match(fields, direct, record)
        if not changed and source in pending and source in stored:
            day = stored[source]
            retried.add(source)
            if source in stored_defaults:
                entered_default.add(source)
        elif changed:
            # The canonical projection carries the date; without this a new
            # answer would be written on the day it is retried instead.
            day = today
            if source in ('serum_calcium_level', 'albumin_level'):
                entered_default.add(source)
        elif not changed and source not in pending:
            echoes.add(source)
            continue
        else:
            # An unchanged autosave echo of a pair whose day was never
            # recorded. It is not evidence of a day, and guessing one would let
            # a later import retire a legacy answer.
            continue
        fact_dates[canonical] = day
        dates[source] = day
    return dates, echoes, entered_default, retried


#: The 400 sentence for a write that failed for a reason that is not a
#: deliberate refusal; the cause is logged, not sent (#2489).
UNSAVED_MESSAGE = 'The changes could not be saved. No value was changed.'


@transaction.atomic
def apply_patient_form_patch(person, changes, *, allowed_fields=None, descriptor=None,
                             authorship=None, patient_author=False, changed_by='system'):
    """Shared form write, with explicit acknowledgements and no no-op success.

    The host must authorize the person first. Existing OMOP mapping/provenance
    and clear restrictions remain owned by apply_field_writes. Direct columns
    retain their existing PatientRecord-only behavior (e.g. planned_therapies).
    ``authorship`` is the caller's project_single_value typing (self-report and
    provenance) for best-effort side-effect projections; ``patient_author``
    says the caller is the patient or their representative. A patient author
    with no authorship means the self-report type concept is not loaded:
    pinned current-state fields are skipped, while other fields keep the
    recipe type, matching the native PATCH.

    A refusal is a ``ValidationError`` whatever its depth. A deliberate refusal
    (``WriteRefused``, worded for the reader) is restated as one with its own
    message. Any other ``ValueError`` is internal: it is logged with the person
    and the submitted field names only, never values or the exception's text,
    and answered with a generic sentence (#2489). The API layer answers with
    ``exc.messages`` and never forwards a caught exception's text (code
    scanning `py/stack-trace-exposure`).
    """
    try:
        return _apply_patient_form_patch(
            person, changes, allowed_fields=allowed_fields, descriptor=descriptor,
            authorship=authorship, patient_author=patient_author, changed_by=changed_by,
        )
    except ValidationError:
        raise
    except WriteRefused as exc:
        raise ValidationError(str(exc)) from exc
    except ValueError as exc:
        logger.warning(
            'Shared-form write failed (%s at %s) for person_id=%s, fields=%s',
            type(exc).__name__, _raise_site(exc), getattr(person, 'pk', None),
            sorted(str(name) for name in (changes or {})),
        )
        raise ValidationError(UNSAVED_MESSAGE) from exc


def _raise_site(exc):
    """``module:lineno (function)`` of the frame that raised, for the log.

    Only the location: never the exception's text or the source line, which
    may carry a value.
    """
    import os
    import traceback

    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return 'unknown'
    frame = frames[-1]
    module = os.path.splitext(os.path.basename(frame.filename))[0]
    return f'{module}:{frame.lineno} ({frame.name})'


def _apply_patient_form_patch(person, changes, *, allowed_fields=None, descriptor=None,
                              authorship=None, patient_author=False, changed_by='system'):
    """The write behind ``apply_patient_form_patch``; raises while unwinding."""
    result = FieldWriteResult()
    record, _ = PatientRecord.objects.get_or_create(person=person)
    record = PatientRecord.objects.select_for_update().get(pk=record.pk)
    # A direct computed-only assignment is a validation error for the whole
    # request, before any field is applied (#2135). An unchanged echo of the
    # current value is not an assignment; the field is simply not an editor.
    from omop_core.services.write_descriptor import (
        computed_only_assignments, computed_only_fields,
    )
    computed_assignments = computed_only_assignments(changes, record)
    if computed_assignments:
        raise ValidationError(computed_assignments)
    # An unchanged echo of the whole GET representation is not an edit. Drop it
    # before the writable check so it cannot appear as a rejection beside a
    # real field in the same request.
    changes = dict(changes)
    for field_name in computed_only_fields():
        changes.pop(field_name, None)
    raw_descriptor = (build_writable_field_descriptor()
                      if descriptor is None else descriptor)
    # An allowed alias may be the only thing the host lists; keep its canonical
    # entry privately for projection metadata. It is NOT added to the filtered
    # descriptor or the write surface, so an excluded canonical field stays
    # unwritable.
    canonical_entries = {
        entry.get('canonical'):
            raw_descriptor.get(entry.get('canonical')) or entry
        for entry in raw_descriptor.values()
        if entry.get('canonical')
    }
    descriptor = patient_form_descriptors(
        raw_descriptor, readable_fields=allowed_fields, record=record,
        include_latest_dates=False)
    facts, direct, person_changes, profile_applied = {}, {}, set(), set()
    line_changes = {}
    profile_changes = {}
    # The fields this save actually changed, as the native PATCH computes them.
    # A full-form autosave echoes every value; an echo is written but is not an
    # edit, and must not acquire a history read or re-open a settled verdict.
    recompute_fields = set()
    changed_value_fields = set()
    echo_fields = set()
    combined_fields = set()
    therapy_overrides_applied = set()
    preserved_legacy_refractory = None
    previous_override_values = {}
    override_values = {}
    # A dated fact carries its clinical date with the value: an edit of an
    # existing result updates that date, and a new result records the day it was
    # actually measured rather than the day it was typed
    # (docs/clinical-event-time-policy.md). Shared with the direct applier so
    # both federation PATCH paths behave the same.
    from omop_core.services.field_write_service import split_dated_edits
    changes, fact_dates, refusal = split_dated_edits(changes, descriptor)
    if refusal is not None:
        raise WriteRefused(refusal)
    # Hemoglobin's source pair (#2318): the form writer must apply the same
    # validation and normalisation as the native serializer, because the
    # descriptor now offers `hemoglobin_level` and its unit rather than the
    # canonical g/dL column.
    pair_derived = set()
    pair_pending = set()
    if HEMOGLOBIN_PAIR in changes or HEMOGLOBIN_UNIT in changes:
        # Permission comes from the filtered descriptor, before any value is
        # added: a host that withheld the source pair must not have its
        # canonical or unit changed through the pair path.
        source_entry = descriptor.get(HEMOGLOBIN_PAIR) or {}
        source_allowed = (
            bool(source_entry) and bool(source_entry.get('writable'))
            and not source_entry.get('read_only_for_caller')
        )
        canonical_entry = descriptor.get(HEMOGLOBIN_CANONICAL) or {}
        canonical_allowed = (
            bool(canonical_entry)
            and bool(canonical_entry.get('writable')
                     or canonical_entry.get('normalised_read_model'))
            and not canonical_entry.get('read_only_for_caller')
        )
        unit_entry = descriptor.get(HEMOGLOBIN_UNIT) or {}
        explicit_unit = HEMOGLOBIN_UNIT in changes
        stored_code = normalize_hemoglobin_unit(
            getattr(record, HEMOGLOBIN_UNIT, None))
        requested_code = (normalize_hemoglobin_unit(changes.get(HEMOGLOBIN_UNIT))
                          if explicit_unit else None)
        unit_forbidden = bool(unit_entry.get('read_only_for_caller'))
        # A read-only unit may still be used as it is already stored. Changing
        # it — or initialising one where the record has none — is the write the
        # caller is not allowed to make.
        unit_change_forbidden = unit_forbidden and (
            (explicit_unit and requested_code != stored_code)
            or stored_code is None
        )
        canonical_forbidden = bool(canonical_entry.get('read_only_for_caller'))
        if canonical_forbidden:
            # A host that marks the canonical read-only refuses the pair as a
            # whole: the recompute would otherwise write the canonical from the
            # pending pair and bypass the restriction entirely.
            reason = (canonical_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (HEMOGLOBIN_PAIR, HEMOGLOBIN_UNIT):
                changes.pop(field, None)
                result.rejected[field] = reason
        elif not source_allowed:
            # A caller-level restriction on either half rejects the pair as a
            # whole: saving the number without its unit would change the
            # meaning of the value.
            reason = (source_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (HEMOGLOBIN_PAIR, HEMOGLOBIN_UNIT):
                changes.pop(field, None)
                result.rejected[field] = reason
        elif explicit_unit and requested_code is None:
            result.rejected[HEMOGLOBIN_UNIT] = 'Choose one of: g/dL, g/L.'
            changes.pop(HEMOGLOBIN_PAIR, None)
            changes.pop(HEMOGLOBIN_UNIT, None)
        elif unit_change_forbidden:
            reason = (unit_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (HEMOGLOBIN_PAIR, HEMOGLOBIN_UNIT):
                changes.pop(field, None)
                result.rejected[field] = reason
        elif explicit_unit and HEMOGLOBIN_PAIR not in changes:
            result.rejected[HEMOGLOBIN_UNIT] = 'Send the unit together with its value.'
            changes.pop(HEMOGLOBIN_UNIT, None)
        elif (not explicit_unit and stored_code is None
              and getattr(record, HEMOGLOBIN_UNIT, None) not in (None, '')):
            # A stored unit this slice cannot convert is not the same as a
            # missing one: defaulting it would silently reinterpret the number.
            result.rejected[HEMOGLOBIN_UNIT] = 'Choose one of: g/dL, g/L.'
            changes.pop(HEMOGLOBIN_PAIR, None)
            changes.pop(HEMOGLOBIN_UNIT, None)
        else:
            code = requested_code or stored_code or HEMOGLOBIN_DEFAULT_UNIT
            recognised, canonical_value = hemoglobin_canonical_from_pair(
                changes.get(HEMOGLOBIN_PAIR), code,
            )
            if not recognised:
                result.rejected[HEMOGLOBIN_PAIR] = 'Enter a number.'
                changes.pop(HEMOGLOBIN_PAIR, None)
                changes.pop(HEMOGLOBIN_UNIT, None)
            elif not hemoglobin_canonical_in_range(canonical_value):
                result.rejected[HEMOGLOBIN_PAIR] = (
                    'Hemoglobin is outside the storable range.')
                changes.pop(HEMOGLOBIN_PAIR, None)
                changes.pop(HEMOGLOBIN_UNIT, None)
            else:
                if unit_forbidden:
                    # A read-only unit is left untouched; the pair's value is
                    # normalised in the unit the record already has. The
                    # companion marker still has to be pending, or the next
                    # refresh clears the unit and reads the number as g/dL.
                    changes.pop(HEMOGLOBIN_UNIT, None)
                    pair_pending.add(HEMOGLOBIN_UNIT)
                else:
                    changes[HEMOGLOBIN_UNIT] = code
                if canonical_allowed:
                    # A host that withheld the canonical still gets the pair;
                    # recompute derives the read-model without projecting it.
                    changes[HEMOGLOBIN_CANONICAL] = canonical_value
                    pair_derived.add(HEMOGLOBIN_CANONICAL)
                    if HEMOGLOBIN_PAIR in fact_dates:
                        # The canonical projection is the same dated result.
                        fact_dates[HEMOGLOBIN_CANONICAL] = fact_dates[HEMOGLOBIN_PAIR]
    if CREATININE_PAIR in changes or CREATININE_UNIT in changes:
        # Permission comes from the filtered descriptor, before any value is
        # added: a host that withheld the source pair must not have its
        # canonical or unit changed through the pair path.
        source_entry = descriptor.get(CREATININE_PAIR) or {}
        source_allowed = (
            bool(source_entry) and bool(source_entry.get('writable'))
            and not source_entry.get('read_only_for_caller')
        )
        canonical_entry = descriptor.get(CREATININE_CANONICAL) or {}
        canonical_allowed = (
            bool(canonical_entry)
            and bool(canonical_entry.get('writable')
                     or canonical_entry.get('normalised_read_model'))
            and not canonical_entry.get('read_only_for_caller')
        )
        unit_entry = descriptor.get(CREATININE_UNIT) or {}
        explicit_unit = CREATININE_UNIT in changes
        stored_code = normalize_creatinine_unit(
            getattr(record, CREATININE_UNIT, None))
        requested_code = (normalize_creatinine_unit(changes.get(CREATININE_UNIT))
                          if explicit_unit else None)
        unit_forbidden = bool(unit_entry.get('read_only_for_caller'))
        # A read-only unit may still be used as it is already stored. Changing
        # it — or initialising one where the record has none — is the write the
        # caller is not allowed to make.
        unit_change_forbidden = unit_forbidden and (
            (explicit_unit and requested_code != stored_code)
            or stored_code is None
        )
        canonical_forbidden = bool(canonical_entry.get('read_only_for_caller'))
        if canonical_forbidden:
            # A host that marks the canonical read-only refuses the pair as a
            # whole: the recompute would otherwise write the canonical from the
            # pending pair and bypass the restriction entirely.
            reason = (canonical_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (CREATININE_PAIR, CREATININE_UNIT):
                changes.pop(field, None)
                result.rejected[field] = reason
        elif not source_allowed:
            # A caller-level restriction on either half rejects the pair as a
            # whole: saving the number without its unit would change the
            # meaning of the value.
            reason = (source_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (CREATININE_PAIR, CREATININE_UNIT):
                changes.pop(field, None)
                result.rejected[field] = reason
        elif explicit_unit and requested_code is None:
            result.rejected[CREATININE_UNIT] = 'Choose one of: mg/dL, umol/L.'
            changes.pop(CREATININE_PAIR, None)
            changes.pop(CREATININE_UNIT, None)
        elif unit_change_forbidden:
            reason = (unit_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (CREATININE_PAIR, CREATININE_UNIT):
                changes.pop(field, None)
                result.rejected[field] = reason
        elif explicit_unit and CREATININE_PAIR not in changes:
            result.rejected[CREATININE_UNIT] = 'Send the unit together with its value.'
            changes.pop(CREATININE_UNIT, None)
        elif (not explicit_unit and stored_code is None
              and getattr(record, CREATININE_UNIT, None) not in (None, '')):
            # A stored unit this slice cannot convert is not the same as a
            # missing one: defaulting it would silently reinterpret the number.
            result.rejected[CREATININE_UNIT] = 'Choose one of: mg/dL, umol/L.'
            changes.pop(CREATININE_PAIR, None)
            changes.pop(CREATININE_UNIT, None)
        else:
            code = requested_code or stored_code or CREATININE_DEFAULT_UNIT
            recognised, canonical_value = creatinine_canonical_from_pair(
                changes.get(CREATININE_PAIR), code,
            )
            if not recognised:
                result.rejected[CREATININE_PAIR] = 'Enter a number.'
                changes.pop(CREATININE_PAIR, None)
                changes.pop(CREATININE_UNIT, None)
            elif not creatinine_canonical_in_range(canonical_value):
                result.rejected[CREATININE_PAIR] = (
                    'Creatinine is outside the storable range.')
                changes.pop(CREATININE_PAIR, None)
                changes.pop(CREATININE_UNIT, None)
            else:
                if unit_forbidden:
                    # A read-only unit is left untouched; the pair's value is
                    # normalised in the unit the record already has. The
                    # companion marker still has to be pending, or the next
                    # refresh clears the unit and reads the number as g/dL.
                    changes.pop(CREATININE_UNIT, None)
                    pair_pending.add(CREATININE_UNIT)
                else:
                    changes[CREATININE_UNIT] = code
                if canonical_allowed:
                    # A host that withheld the canonical still gets the pair;
                    # recompute derives the read-model without projecting it.
                    changes[CREATININE_CANONICAL] = canonical_value
                    pair_derived.add(CREATININE_CANONICAL)
                    if CREATININE_PAIR in fact_dates:
                        # The canonical projection is the same dated result.
                        fact_dates[CREATININE_CANONICAL] = fact_dates[CREATININE_PAIR]

    # The chemistry source pairs (#2318): albumin, serum calcium and total
    # bilirubin. Same descriptor-permission and derivation contract as
    # creatinine — the pair is the write target and the canonical follows it.
    for canonical, spec in CHEMISTRY_SOURCE_PAIRS.items():
        pair_field = spec['value']
        unit_field = spec['unit']
        if pair_field not in changes and unit_field not in changes:
            continue
        # Permission comes from the filtered descriptor, before any value is
        # added: a host that withheld the pair must not have its canonical or
        # unit changed through the pair path.
        source_entry = descriptor.get(pair_field) or {}
        source_allowed = (
            bool(source_entry) and bool(source_entry.get('writable'))
            and not source_entry.get('read_only_for_caller')
        )
        canonical_entry = descriptor.get(canonical) or {}
        canonical_allowed = (
            bool(canonical_entry)
            and bool(canonical_entry.get('writable')
                     or canonical_entry.get('normalised_read_model'))
            and not canonical_entry.get('read_only_for_caller')
        )
        unit_entry = descriptor.get(unit_field) or {}
        explicit_unit = unit_field in changes
        # An empty reported pair echoed back over an empty stored pair is not
        # a write; in particular it must not clear a formula-derived canonical
        # read-model such as corrected calcium.
        if (pair_field in changes
                and changes.get(pair_field) is None
                and getattr(record, pair_field, None) is None):
            changes.pop(pair_field, None)
            changes.pop(unit_field, None)
            continue
        stored_code = normalize_chemistry_unit(
            canonical, getattr(record, unit_field, None))
        requested_code = (normalize_chemistry_unit(canonical, changes.get(unit_field))
                          if explicit_unit else None)
        unit_forbidden = bool(unit_entry.get('read_only_for_caller'))
        # A read-only unit may still be used as it is already stored. Changing
        # it — or initialising one where the record has none — is the write the
        # caller is not allowed to make.
        unit_change_forbidden = unit_forbidden and (
            (explicit_unit and requested_code != stored_code)
            or stored_code is None
        )
        canonical_forbidden = bool(canonical_entry.get('read_only_for_caller'))
        if canonical_forbidden:
            # A host that marks the canonical read-only refuses the pair as a
            # whole: the recompute would otherwise write the canonical from the
            # pending pair and bypass the restriction entirely.
            reason = (canonical_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (pair_field, unit_field):
                changes.pop(field, None)
                result.rejected[field] = reason
        elif not source_allowed:
            reason = (source_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (pair_field, unit_field):
                changes.pop(field, None)
                result.rejected[field] = reason
        elif explicit_unit and requested_code is None:
            result.rejected[unit_field] = chemistry_unit_hint(canonical)
            changes.pop(pair_field, None)
            changes.pop(unit_field, None)
        elif unit_change_forbidden:
            reason = (unit_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (pair_field, unit_field):
                changes.pop(field, None)
                result.rejected[field] = reason
        elif explicit_unit and pair_field not in changes:
            result.rejected[unit_field] = 'Send the unit together with its value.'
            changes.pop(unit_field, None)
        elif (not explicit_unit and stored_code is None
              and getattr(record, unit_field, None) not in (None, '')):
            # A stored unit this slice cannot convert is not the same as a
            # missing one: defaulting it would silently reinterpret the number.
            result.rejected[unit_field] = chemistry_unit_hint(canonical)
            changes.pop(pair_field, None)
            changes.pop(unit_field, None)
        else:
            code = requested_code or stored_code or spec['default_unit']
            recognised, canonical_value = chemistry_canonical_from_pair(
                canonical, changes.get(pair_field), code,
            )
            if not recognised:
                result.rejected[pair_field] = 'Enter a number.'
                changes.pop(pair_field, None)
                changes.pop(unit_field, None)
            elif not chemistry_canonical_in_range(canonical, canonical_value):
                result.rejected[pair_field] = (
                    f'{spec["label"]} is outside the storable range.')
                changes.pop(pair_field, None)
                changes.pop(unit_field, None)
            else:
                if unit_forbidden:
                    # A read-only unit is left untouched; the pair's value is
                    # normalised in the unit the record already has. The
                    # companion marker still has to be pending, or the next
                    # refresh clears the unit and reads the number as the
                    # canonical unit.
                    changes.pop(unit_field, None)
                    pair_pending.add(unit_field)
                else:
                    changes[unit_field] = code
                if canonical_allowed:
                    # A host that withheld the canonical still gets the pair;
                    # recompute derives the read-model without projecting it.
                    changes[canonical] = canonical_value
                    pair_derived.add(canonical)
                    if pair_field in fact_dates:
                        # The canonical projection is the same dated result.
                        fact_dates[canonical] = fact_dates[pair_field]

    # Direct bilirubin's pair (#2318): no canonical column, so the value and
    # unit are the whole fact. The unitless alias follows on recompute.
    direct_pair = direct_bilirubin_units.PAIR_FIELD
    direct_unit = direct_bilirubin_units.UNIT_FIELD
    if direct_pair in changes or direct_unit in changes:
        source_entry = descriptor.get(direct_pair) or {}
        source_allowed = (
            bool(source_entry) and bool(source_entry.get('writable'))
            and not source_entry.get('read_only_for_caller')
        )
        unit_entry = descriptor.get(direct_unit) or {}
        explicit_unit = direct_unit in changes
        stored_code = direct_bilirubin_units.normalize_unit(
            getattr(record, direct_unit, None))
        requested_code = (
            direct_bilirubin_units.normalize_unit(changes.get(direct_unit))
            if explicit_unit else None)
        unit_forbidden = bool(unit_entry.get('read_only_for_caller'))
        unit_change_forbidden = unit_forbidden and (
            (explicit_unit and requested_code != stored_code)
            or stored_code is None
        )
        if not source_allowed:
            reason = (source_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (direct_pair, direct_unit):
                changes.pop(field, None)
                result.rejected[field] = reason
        elif explicit_unit and requested_code is None:
            result.rejected[direct_unit] = 'Choose one of: mg/dL, umol/L.'
            changes.pop(direct_pair, None)
            changes.pop(direct_unit, None)
        elif unit_change_forbidden:
            reason = (unit_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (direct_pair, direct_unit):
                changes.pop(field, None)
                result.rejected[field] = reason
        elif explicit_unit and direct_pair not in changes:
            result.rejected[direct_unit] = 'Send the unit together with its value.'
            changes.pop(direct_unit, None)
        elif (not explicit_unit and stored_code is None
              and getattr(record, direct_unit, None) not in (None, '')):
            # A stored unit this slice cannot read is not a missing one:
            # defaulting it would reinterpret the number.
            result.rejected[direct_unit] = 'Choose one of: mg/dL, umol/L.'
            changes.pop(direct_pair, None)
            changes.pop(direct_unit, None)
        else:
            code = requested_code or stored_code or direct_bilirubin_units.DEFAULT_UNIT
            recognised, pair_value = direct_bilirubin_units.pair_value(
                changes.get(direct_pair))
            if not recognised:
                result.rejected[direct_pair] = (
                    'Enter a valid direct bilirubin value.')
                changes.pop(direct_pair, None)
                changes.pop(direct_unit, None)
            elif direct_bilirubin_units.has_excess_precision(
                    changes.get(direct_pair)):
                result.rejected[direct_pair] = (
                    'Use at most two decimal places.')
                changes.pop(direct_pair, None)
                changes.pop(direct_unit, None)
            else:
                changes[direct_pair] = pair_value
                if unit_forbidden:
                    changes.pop(direct_unit, None)
                    pair_pending.add(direct_unit)
                else:
                    changes[direct_unit] = code

    # The cell-count source pairs are the same contract: the row is typed in
    # cells/µL and the canonical thousands/µL field is derived and projected.
    count_unit_sources = {
        spec['unit_field']: source
        for source, spec in COUNT_SOURCE_PAIRS.items()
        if spec.get('unit_field')
    }
    # A chemistry pair's unit is its validated companion, not an independently
    # editable selectable field (#2318).
    chemistry_unit_sources = {
        spec['unit']: spec['value'] for spec in CHEMISTRY_SOURCE_PAIRS.values()
    }
    chemistry_unit_sources[direct_bilirubin_units.UNIT_FIELD] = (
        direct_bilirubin_units.PAIR_FIELD)
    for source, spec in COUNT_SOURCE_PAIRS.items():
        unit_field = spec.get('unit_field')
        if source not in changes and not (unit_field and unit_field in changes):
            continue
        source_entry = descriptor.get(source) or {}
        source_allowed = (
            bool(source_entry) and bool(source_entry.get('writable'))
            and not source_entry.get('read_only_for_caller')
        )
        canonical_entry = descriptor.get(spec['canonical']) or {}
        canonical_allowed = (
            bool(canonical_entry)
            and bool(canonical_entry.get('writable')
                     or canonical_entry.get('normalised_read_model'))
            and not canonical_entry.get('read_only_for_caller')
        )
        unit_entry = (descriptor.get(unit_field) or {}) if unit_field else {}
        explicit_unit = bool(unit_field and unit_field in changes)
        stored = getattr(record, unit_field, None) if unit_field else spec['unit']
        stored_code = normalize_count_unit(stored)
        stored_missing = stored_code is None and stored in (None, '')
        if stored_missing and not unit_entry.get('read_only_for_caller'):
            stored_code = spec['unit']
        requested_code = (normalize_count_unit(changes.get(unit_field))
                          if explicit_unit else None)
        unit_forbidden = bool(unit_entry.get('read_only_for_caller'))
        unit_change_forbidden = unit_forbidden and (
            (explicit_unit and requested_code != stored_code)
            or stored_missing
        )
        if canonical_entry.get('read_only_for_caller'):
            # A read-only canonical refuses the pair as a whole: the recompute
            # would otherwise write it from the pending source and bypass the
            # caller restriction, exactly as the hemoglobin/creatinine pairs
            # already guard.
            reason = (canonical_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (source, unit_field):
                if field:
                    changes.pop(field, None)
                    result.rejected[field] = reason
            continue
        if not source_allowed:
            reason = (source_entry.get('reason')
                      or 'Editing is not available for this caller.')
            for field in (source, unit_field):
                if field:
                    changes.pop(field, None)
                    result.rejected[field] = reason
            continue
        if explicit_unit and requested_code is None:
            result.rejected[unit_field] = 'Choose a supported count unit.'
            changes.pop(source, None)
            changes.pop(unit_field, None)
            continue
        if unit_change_forbidden:
            if stored_code is None and stored not in (None, ''):
                result.rejected[source] = 'Choose a supported count unit.'
            else:
                result.rejected[source] = (
                    unit_entry.get('reason')
                    or 'Editing is not available for this caller.'
                )
            for field in (source, unit_field):
                if field:
                    changes.pop(field, None)
                    result.rejected[field] = result.rejected[source]
            continue
        if explicit_unit and source not in changes:
            result.rejected[unit_field] = 'Send the unit together with its value.'
            changes.pop(unit_field, None)
            continue
        if stored_code is None:
            result.rejected[unit_field or source] = 'Choose a supported count unit.'
            changes.pop(source, None)
            if unit_field:
                changes.pop(unit_field, None)
            continue
        source_value = changes.get(source)
        if source == 'platelet_count' and source_value is not None:
            # The legacy platelet column is an integer; the canonical may be
            # fractional, but the typed cells value may not be. Django's
            # IntegerField.clean() would silently truncate 150.5 to 150.
            try:
                numeric = Decimal(str(source_value))
            except (InvalidOperation, TypeError, ValueError):
                numeric = None
            if numeric is None or numeric != numeric.to_integral_value():
                result.rejected[source] = 'Platelet count must be a whole number of cells/µL.'
                changes.pop(source, None)
                if unit_field:
                    changes.pop(unit_field, None)
                continue
        code = requested_code or stored_code or spec['unit']
        recognised, canonical_value = count_canonical_from_source(
            source, source_value, code,
        )
        if not recognised:
            result.rejected[source] = 'Enter a valid count in the chosen unit.'
            changes.pop(source, None)
            if unit_field:
                changes.pop(unit_field, None)
            continue
        if unit_forbidden:
            if unit_field:
                changes.pop(unit_field, None)
                pair_pending.add(unit_field)
        elif unit_field:
            changes[unit_field] = code
        if canonical_allowed:
            changes[spec['canonical']] = canonical_value
            pair_derived.add(spec['canonical'])
            if source in fact_dates:
                fact_dates[spec['canonical']] = fact_dates[source]

    side_effect_projections = {}
    record_profile_fields = set()
    birth_changes = {}
    from omop_core.services.therapy_line_form import (
        THERAPY_LINE_FORM_FIELDS, changed_line_values,
    )
    for name, value in changes.items():
        if name == HEMOGLOBIN_UNIT and HEMOGLOBIN_PAIR in changes:
            # Normalised with the pair above: the unit is its companion, not
            # an independently editable selectable field.
            direct[name] = value
            continue
        if name == CREATININE_UNIT and CREATININE_PAIR in changes:
            # Same rule for creatinine's companion unit.
            direct[name] = value
            continue
        if name in count_unit_sources and count_unit_sources[name] in changes:
            # Normalised with the count source above.
            direct[name] = value
            continue
        if name in chemistry_unit_sources and chemistry_unit_sources[name] in changes:
            # Normalised with the chemistry pair above.
            direct[name] = value
            continue
        entry = descriptor.get(name, {})
        if entry.get('read_only_for_caller'):
            # A caller-level restriction is absolute: it wins even when the
            # entry also says `writable` (a supplied descriptor can carry
            # both, and the canonical compatibility path must not override it).
            result.rejected[name] = (
                entry.get('reason') or 'Editing is not available for this caller.'
            )
            continue
        if entry.get('normalised_read_model'):
            # A canonical import is still accepted from a client that speaks
            # the normalised field (#2318). It is not advertised as writable
            # because the source pair is the editor's target, but the server
            # honours the old shape and retires the pending pair in recompute.
            # `direct` here restores the pre-pair path exactly: the record is
            # written first and the projection is the same best-effort side
            # effect, not the legacy facts applier.
            entry = {**entry, 'kind': 'direct', 'writable': True,
                     'target': 'patient_record'}
        if not entry.get('writable') or entry.get('target') != 'patient_record':
            result.rejected[name] = entry.get('reason') or 'No supported patient-record write path.'
            continue
        if name in THERAPY_LINE_FORM_FIELDS:
            # A projection of a persisted therapy line, not a column: collect
            # it and author the line after the rest of the batch is validated,
            # so a refused field elsewhere cannot leave a line half-written.
            line_changes[name] = value
            continue
        if name in THERAPY_OVERRIDE_FIELDS or name == 'refractory_status':
            # These are inferred from the therapy lines, but an explicit answer
            # is an override the native serializer already keeps in
            # therapy_overrides. Store it there so a refresh cannot replace it,
            # and never write the derived column as if it were a fact.
            canonical = 'treatment_refractory_status' if name == 'refractory_status' else name
            if canonical == 'relapse_count':
                if value in (None, ''):
                    override_value = None
                elif isinstance(value, bool) or (
                        isinstance(value, float) and not value.is_integer()):
                    result.rejected[name] = 'Relapse count must be a whole number.'
                    continue
                else:
                    try:
                        override_value = int(value)
                    except (TypeError, ValueError):
                        result.rejected[name] = 'Relapse count must be a whole number.'
                        continue
                    if override_value < 0:
                        result.rejected[name] = 'Relapse count cannot be negative.'
                        continue
                    try:
                        record._meta.get_field(canonical).clean(override_value, record)
                    except ValidationError as exc:
                        result.rejected[name] = '; '.join(exc.messages)
                        continue
            else:
                from omop_core.services.treatment_catalog import (
                    REFRACTORY_STATUS_INVALID_ERROR,
                    is_retired_refractory_status,
                    refractory_status_error,
                )
                if value in (None, ''):
                    override_value = None
                else:
                    error = refractory_status_error(
                        value, getattr(record, canonical, None))
                    if error:
                        result.rejected[name] = (
                            f'Unknown refractory status: {value!r}.'
                            if error == REFRACTORY_STATUS_INVALID_ERROR else error
                        )
                        continue
                    if is_retired_refractory_status(value):
                        # Unchanged legacy echo: leave any existing override
                        # alone and never create or project a new one.
                        preserved_legacy_refractory = value
                        result.applied.append(name)
                        continue
                    override_value = value
            previous_override_values.setdefault(
                canonical, getattr(record, canonical, None))
            override_values[canonical] = override_value
            overrides = dict(record.therapy_overrides or {})
            if override_value is None:
                overrides.pop(canonical, None)
            else:
                overrides[canonical] = override_value
            record.therapy_overrides = overrides
            setattr(record, canonical, override_value)
            pending = set(record.user_edited_fields or [])
            if override_value is None:
                # A clear must not enter the generic pending-value backfill:
                # that is how a cleared assertion is replaced by an inferred 0.
                pending.discard(canonical)
            else:
                pending.add(canonical)
            record.user_edited_fields = sorted(pending)
            therapy_overrides_applied.add(canonical)
            result.applied.append(name)
            continue
        # Existing profile writes belong to Person, not clinical OMOP facts.
        # Keep identity handling here portable; a host may also synchronize its
        # own login/display-name account within the outer transaction.
        if name == 'patient_name':
            if not isinstance(value, str) or not value.strip():
                result.rejected[name] = 'Provide a non-empty patient name.'
                continue
            parts = value.strip().split(None, 1)
            for key, text in [('given_name', parts[0]), ('family_name', parts[1] if len(parts) > 1 else '')]:
                try:
                    person._meta.get_field(key).clean(text, person)
                except ValidationError as exc:
                    raise WriteRefused(f'{name}: {"; ".join(exc.messages)}') from exc
                setattr(person, key, text)
                person_changes.add(key)
            result.applied.append(name)
            profile_applied.add(name)
            continue
        if name in ('date_of_birth', 'date_of_birth_precision'):
            try:
                birth_changes[name] = record._meta.get_field(name).clean(None if value == '' else value, record)
            except ValidationError as exc:
                raise WriteRefused(f'{name}: {"; ".join(exc.messages)}') from exc
            if name == 'date_of_birth' and birth_changes[name] and birth_changes[name] > timezone.localdate():
                raise WriteRefused('date_of_birth: Date of birth cannot be in the future.')
            result.applied.append(name)
            profile_applied.add(name)
            continue
        if name in ('phone_number', 'email'):
            try:
                value = record._meta.get_field(name).clean(None if value == '' else value, record)
            except ValidationError as exc:
                raise WriteRefused(f'{name}: {"; ".join(exc.messages)}') from exc
            value = value.strip() if isinstance(value, str) else value
            updates = {name: value}
            setattr(record, name, value)
            record_profile_fields.add(name)
            for key, item in updates.items():
                setattr(person, key, item)
                person_changes.add(key)
            result.applied.append(name)
            profile_applied.add(name)
            continue
        projection = entry.get('projection') or {}
        # PatientRecord-first: the record is the source of truth, and every
        # mapped scalar and profile value is stored there before its OMOP or
        # Person/Location side effect is attempted. Only dedicated clinical-input
        # recipes (which own their writer) still take the legacy facts path.
        best_effort = (entry.get('kind') == 'direct'
                       and entry.get('target') == 'patient_record'
                       and projection.get('best_effort') is True)
        scalar_projection = (
            entry.get('kind') == 'direct'
            and entry.get('target') == 'patient_record'
            and not entry.get('clinical_input_contract')
            and entry.get('value_kind') != 'json'
            and entry.get('projection_target') not in ('person', 'location')
            and projection.get('omop_table') in ('measurement', 'observation')
        )
        profile_projection = (
            entry.get('kind') == 'direct'
            and entry.get('target') == 'patient_record'
            and entry.get('projection_target') in ('person', 'location')
        )
        occurrence_projection = (
            entry.get('kind') == 'direct'
            and entry.get('target') == 'patient_record'
            and not entry.get('clinical_input_contract')
            and entry.get('value_kind') != 'json'
            and projection.get('omop_table') in ('condition', 'drug_exposure', 'procedure')
        )
        if profile_projection:
            # The record is the source of truth for the profile value too; the
            # Person/Location copy is projected after the record write, without
            # a full derivation. Person keeps the display text (e.g. "Female")
            # while PatientRecord stores its code (e.g. "F").
            profile_value = value
            if isinstance(profile_value, str):
                profile_value = profile_value.strip() or None
            profile_changes[name] = profile_value
            value = _profile_record_value(name, value, entry)
        if best_effort or scalar_projection:
            from omop_core.services.omop_projection import projection_for_descriptor
            side_effect_projections[name] = projection_for_descriptor(entry)
        if name not in side_effect_projections and entry.get('kind') == 'direct':
            # A No or Unknown still withdraws the answer an earlier Yes wrote
            # when no mapping can write one now (#3184).
            from omop_core.services.omop_projection import retract_only_projection
            cleanup = retract_only_projection(name)
            if cleanup is not None:
                side_effect_projections[name] = cleanup
        if ((not entry.get('projection') or best_effort or scalar_projection
                or profile_projection or occurrence_projection)
                and entry.get('kind') == 'direct'):
            field = record._meta.get_field(name)
            if not field.concrete or field.is_relation or field.primary_key:
                result.rejected[name] = 'Not an editable patient-record column.'
                continue
            if entry.get('multiple') and name in _MULTI_ANSWER_FIELDS:
                value = _multiple_answer_value(
                    name, value, entry, getattr(record, name, None))
            elif name in _SINGLE_ANSWER_FIELDS:
                value = _single_answer_value(
                    name, value, entry, getattr(record, name, None))
            from omop_core.services.clinical_field_validation import normalize_clinical_field
            value = normalize_clinical_field(
                name, value, stored=getattr(record, name, None),
                options=entry.get('options'))
            if (scalar_projection and name not in _MULTI_ANSWER_FIELDS
                    and entry.get('value_kind') != 'number'
                    and value is not None):
                # Keep the legacy scalar contract: a rejected edit is better
                # than a successful, silently truncated clinical assertion. A
                # multiple mapping measures its comma-joined labels, not the
                # Python list repr.
                _check_projected_text_length(
                    name, value, side_effect_projections.get(name) or projection)
            try:
                # JSON numbers arrive as floats. Django's DecimalField converts
                # a float with Decimal(float), which produces a long binary
                # expansion and fails its own decimal_places validator for
                # perfectly ordinary values such as 2.4. Go through str().
                if (field.get_internal_type() == 'DecimalField'
                        and isinstance(value, (int, float)) and not isinstance(value, bool)):
                    value = Decimal(str(value))
                clean_value = value
                if value == '' and name not in (
                    'flipi_score_options', 'gelf_criteria_options',
                ):
                    clean_value = None
                direct[name] = field.clean(clean_value, record)
                if name == 'death_date' and direct[name] is not None:
                    # The native PATCH validates the same two rules. A death
                    # date is an assertion about a dated event, so an unknown
                    # date must not become today and a future date is not a
                    # fact; a date before birth is not this person's.
                    if direct[name] > timezone.localdate():
                        raise WriteRefused('death_date: Death date cannot be in the future.')
            except ValidationError as exc:
                raise WriteRefused(f'{name}: {"; ".join(exc.messages)}') from exc
        else:
            # The legacy scalar applier's string column is 60 characters. A
            # rejected edit is preferable to a successful, silently truncated
            # clinical assertion. Do not change its provenance or projector.
            if ((entry.get('projection') or entry.get('kind') == 'editable')
                    and name not in _MULTI_ANSWER_FIELDS
                    and entry.get('value_kind') != 'number'
                    and value is not None):
                _check_projected_text_length(
                    name, value, side_effect_projections.get(name) or projection)
            facts[name] = value
    # Validate the EFFECTIVE Race category/detail pair before any write. The
    # detail exists only while the category is "Other Race"; leaving it clears
    # the detail, and a new non-empty detail beside another category is refused.
    profile_echoes = set()
    from omop_core.services.treatment_catalog import REFRACTORY_STATUS_INPUT_FIELDS
    refractory_inputs_changed = any(
        name in direct
        and name in REFRACTORY_STATUS_INPUT_FIELDS
        and direct[name] != getattr(record, name, None)
        for name in direct
    )
    race_in_direct = 'race' in direct
    detail_in_direct = 'race_other_detail' in direct
    if race_in_direct or detail_in_direct:
        pair = resolve_race_pair(
            current_race=record.race,
            current_detail=record.race_other_detail,
            race_present=race_in_direct,
            incoming_race=changes.get('race'),
            detail_present=detail_in_direct,
            incoming_detail=changes.get('race_other_detail'),
        )
        if race_in_direct:
            direct['race'] = pair['race']
            profile_changes['race'] = pair['race']
        if pair['detail_changed'] and not detail_in_direct:
            detail_entry = descriptor.get('race_other_detail') or {}
            if (not detail_entry.get('writable')
                    or detail_entry.get('target') != 'patient_record'
                    or detail_entry.get('read_only_for_caller')):
                raise WriteRefused(
                    'race: race_other_detail cannot be cleared for this caller.')
        if detail_in_direct or pair['detail_changed']:
            direct['race_other_detail'] = pair['detail']
            profile_changes['race_other_detail'] = pair['detail']
        pending = set(record.user_edited_fields or [])
        for name in ('race', 'race_other_detail'):
            if (name in profile_changes and name not in pending
                    and getattr(record, name) == profile_changes[name]):
                profile_echoes.add(name)
    # Validate the EFFECTIVE pair, not the stored birth date alone: a PATCH
    # may submit a new DOB and a death date together (the native serializer
    # validates the submitted pair), a DOB-only edit must be checked against a
    # death date already on the record, and a precision-only edit changes the
    # normalized date (month/year placeholders are not assertions).
    from omop_core.services.birth_dates import normalize_birth_date, person_birth_values
    dob, precision = normalize_birth_date(
        person, birth_changes) if birth_changes else (record.date_of_birth,
                                                      record.date_of_birth_precision)
    effective_death = direct.get('death_date', record.death_date)
    if effective_death and dob and effective_death < dob:
        raise WriteRefused('death_date: Death date cannot precede date of birth.')
    # PatientRecordSerializer's transformation rules, which the shared form
    # skipped: field.clean() is model validation only. Judged on the effective
    # record, and only when this request touches one of the three fields, so an
    # unrelated autosave is not blocked by a stored inconsistency.
    for name, label in (('dlbcl_transformation_date', 'DLBCL transformation date'),
                        ('sct_date', 'SCT date')):
        value = direct.get(name)
        if value is not None and value > timezone.localdate():
            raise WriteRefused(f'{name}: {label} cannot be in the future.')
    outcome = direct.get('post_transformation_outcome')
    if outcome:
        from omop_core.models import PostTransformationOutcome
        allowed = set(PostTransformationOutcome.objects.values_list('title', flat=True))
        if outcome not in allowed:
            raise WriteRefused(
                f'post_transformation_outcome: Unrecognized value {outcome!r}. '
                f'Allowed: {sorted(allowed)}')
    transformation_fields = ('transformed_to_dlbcl', 'dlbcl_transformation_date',
                             'post_transformation_outcome')
    if any(name in direct for name in transformation_fields):
        effective = {name: direct.get(name, getattr(record, name))
                     for name in transformation_fields}
        if not effective['transformed_to_dlbcl'] and (
                effective['dlbcl_transformation_date']
                or effective['post_transformation_outcome']):
            touched = next(name for name in transformation_fields if name in direct)
            raise WriteRefused(
                f'{touched}: dlbcl_transformation_date and post_transformation_outcome '
                'require transformed_to_dlbcl to be true.')
    if birth_changes:
        for name, value in person_birth_values(dob, precision).items():
            setattr(person, name, value)
            person_changes.add(name)
        record.person = person
        record.date_of_birth = dob
        record.date_of_birth_precision = precision
        record.patient_age = None
        record_profile_fields |= {'date_of_birth', 'date_of_birth_precision', 'patient_age'}
    if record_profile_fields:
        record.save(update_fields=sorted(record_profile_fields))
    if person_changes:
        person.save(update_fields=sorted(person_changes))
    if therapy_overrides_applied:
        # The model's save applies therapy_overrides to the inferred columns;
        # one write covers the answer, its provenance marker and the override.
        record.save(update_fields=sorted(therapy_overrides_applied)
                    + ['therapy_overrides', 'user_edited_fields'])
        from omop_core.services.omop_projection import projection_for_descriptor
        projections = {}
        for canonical in therapy_overrides_applied:
            entry = descriptor.get(canonical) or canonical_entries.get(canonical) or {}
            projection = projection_for_descriptor(entry)
            if projection:
                projections[canonical] = projection
        acknowledged = _project_side_effects(
            person, override_values, projections, authorship,
            patient_author=patient_author)
        if acknowledged:
            # The fact is written; the override itself is the source of
            # truth, so the pending marker is no longer needed. Keeping it
            # lets a later generic backfill overwrite a cleared assertion.
            record.user_edited_fields = sorted(
                set(record.user_edited_fields or []) - acknowledged)
            record.save(update_fields=['user_edited_fields'])
    if profile_changes:
        # Validate the effective coordinate pair and the Location value ranges
        # before the profile write so a bad profile edit returns 400 instead of an
        # IntegrityError after the PatientRecord save (the native PATCH does
        # the same).
        from omop_core.services.field_write_service import (
            validate_location_pair, validate_profile_changes,
        )
        coordinate_keys = {'latitude', 'longitude'} & set(profile_changes)
        if coordinate_keys:
            final_lat = profile_changes.get('latitude', record.latitude)
            final_lng = profile_changes.get('longitude', record.longitude)
            if final_lat is None and final_lng is None:
                # A full clear must clear Location too, or the projection would
                # leave a half-set Location behind.
                profile_changes.setdefault('latitude', None)
                profile_changes.setdefault('longitude', None)
        projection_changes = {
            name: value for name, value in profile_changes.items()
            if name not in profile_echoes
        }
        validate_profile_changes(projection_changes)
        validate_location_pair(person, projection_changes, record=record)
    previous_receptors = None
    retried_pairs = set()
    if direct:
        previous_direct = {name: getattr(record, name, None) for name in direct}
        previous_receptors = {
            name: getattr(record, name, None)
            for name in ('estrogen_receptor_status', 'progesterone_receptor_status')
        }
        # An unchanged ECOG score is not a new assessment. The shared form can
        # echo it on a save of another field; projecting that echo would write
        # a same-day fact and, with the date pairing, redate the record
        # (#2988 back-merge). The editor's own row sends a dated pair, so the
        # supplied day must equal the record's day: a different day is a
        # date-only correction. A pending score is a failed projection and is
        # retried; a pending day alone is not a reason to write the score.
        pending_fields = set(record.user_edited_fields or ())
        from omop_core.services.condition_codes import CONDITION_CODE_FIELDS
        from omop_core.models import RecordRevision
        condition_code_echoes = set()
        condition_retry_previous = {}
        for name in CONDITION_CODE_FIELDS:
            if name not in direct or direct[name] != previous_direct.get(name):
                continue
            latest_revision = (
                RecordRevision.objects.filter(
                    patient_record_id=record.pk, field=name,
                ).order_by('-changed_at', '-pk').first()
            )
            # An unchanged pending code is an explicit retry only for the same
            # editor whose latest revision left this value pending; another
            # caller's form echo must not re-project it under a new author type.
            retry = (
                name in pending_fields
                and latest_revision is not None
                and str(latest_revision.changed_by) == str(changed_by)
                and str(latest_revision.new_value or '').strip()
                == str(direct[name] or '').strip()
            )
            if retry:
                condition_retry_previous[name] = latest_revision.old_value
            else:
                condition_code_echoes.add(name)
        disease_echo = (
            'disease' in direct
            and direct['disease'] == previous_direct.get('disease')
        )
        disease_echoes = {'disease'} if disease_echo else set()
        disease_edited = 'disease' in direct and not disease_echo
        condition_echoes = condition_code_echoes | disease_echoes
        score_pending = 'ecog_performance_status' in pending_fields
        score_unchanged = (
            'ecog_performance_status' in direct
            and direct['ecog_performance_status']
            == previous_direct.get('ecog_performance_status')
        )
        supplied_ecog_day = fact_dates.get('ecog_performance_status')
        record_ecog_day = record.ecog_assessment_date
        ecog_echo = (
            score_unchanged
            and not score_pending
            and (supplied_ecog_day is None or supplied_ecog_day == record_ecog_day)
        )
        # The score's fact and its assessment day are written on the same day.
        # Resolve it once, so the projection and the record cannot straddle
        # local midnight. An undated shared-form retry is a new reading today:
        # the record's day may belong to an unrelated earlier edit, and a
        # questionnaire retry comes through its own writer with `as_of`.
        ecog_fact_date = supplied_ecog_day or timezone.localdate()
        if 'ecog_performance_status' in direct and not ecog_echo:
            fact_dates.setdefault('ecog_performance_status', ecog_fact_date)
        # A different day is a new dated result here. The shared form sends no
        # correction target, and an unchanged score on another day may be a
        # repeat assessment, so it must not move the fact the record shows.
        # A named correction stays on the native PATCH, which carries `fact_id`.
        # A submitted SLiM value equal to the stored one is an autosave echo,
        # not a reader edit. It must not become a pending pair or project a new
        # same-day fact; the next refresh would then remove the marker and
        # answer differently (#2885).
        slim_echoes = {
            name for name in MEETS_SLIM_INPUT_FIELDS
            if name in direct and direct[name] == previous_direct.get(name)
        }
        # Before the write: an unchanged pair is only an echo, and comparing
        # after `setattr` would make every write look like one (#2426).
        pair_date_values, echo_pairs, entry_default_dates, retried_pairs = (
            _pair_write_plan(direct, pair_pending, fact_dates, record))
        echo_fields = set()
        for source in echo_pairs:
            echo_fields |= SOURCE_PAIR_FIELDS[source]
            # The pair's canonical is injected from it, so an echo would write
            # a fresh patient fact for a value nobody edited. Keep the derived
            # read-model and its fact untouched.
            canonical = SOURCE_PAIR_CANONICALS[source]
            echo_fields.add(canonical)
            side_effect_projections.pop(canonical, None)
        for name in slim_echoes:
            # An unchanged SLiM echo is not a fact anyone authored now.
            side_effect_projections.pop(name, None)
        if ecog_echo:
            # An unchanged ECOG echo is not an assessment taken now.
            side_effect_projections.pop('ecog_performance_status', None)
        # An unchanged current-state answer is not an answer given now, by
        # whichever author saves the form: it neither writes nor withdraws a
        # fact. Written, a Yes echo would be a fact timed now that a newer
        # questionnaire No, applied late, loses to; a No echo would re-date
        # the withdrawal that orders a questionnaire answer (#3030).
        # Like an ECOG echo it is written but not made pending: it is not an
        # edit made now. A pin it already had stays.
        from omop_core.services.omop_projection import orders_current_state_answer
        current_state_echoes = set()
        from omop_core.services.legacy_answer_preservation import (
            preserved_fields as legacy_preserved_fields,
        )
        legacy_fields = legacy_preserved_fields(record)
        legacy_echoes = {
            name for name in direct
            if name in legacy_fields
            and name not in fact_dates
            and direct[name] == previous_direct.get(name)
        }
        for name in list(side_effect_projections):
            if name in legacy_echoes:
                side_effect_projections.pop(name)
        for name, projection in list(side_effect_projections.items()):
            if (orders_current_state_answer(name, projection) and name in direct
                    and name not in fact_dates
                    and direct[name] == previous_direct.get(name)):
                side_effect_projections.pop(name)
                current_state_echoes.add(name)
        # A performed-procedure answer echoed unchanged is not an answer given
        # now either: projecting it would write another procedure for a value
        # nobody edited, and an Unknown echo would pin the field against a
        # later import. A pending answer is a failed projection and is
        # retried (#3184).
        answer_echoes = set()
        for name, projection in list(side_effect_projections.items()):
            if (projection.get('retract_by_answer_key') and name in direct
                    and name not in fact_dates and name not in pending_fields
                    and direct[name] == previous_direct.get(name)):
                side_effect_projections.pop(name)
                answer_echoes.add(name)
        # An unchanged empty scalar or JSON list is not an edit anybody made:
        # the shared form echoes the whole record, so a field already empty
        # would write a clear dated today, and an unchanged recorded list
        # would write a new fact dated today. A clear now reaches the field's
        # answers under other source keys for the fields that read more than
        # one key (toxicity_grade, #3142), so an echo must not hide a real
        # answer. A pending edit is a failed projection and is retried.
        empty_echoes = set()
        for name, projection in list(side_effect_projections.items()):
            if not (projection and projection.get('omop_table') in ('measurement', 'observation')
                    and name in direct and name not in fact_dates
                    and name not in pending_fields):
                continue
            value = direct[name]
            previous = previous_direct.get(name)
            unchanged_empty = (
                _is_empty_projection_value(value)
                and _is_empty_projection_value(previous))
            unchanged_list = isinstance(value, (list, tuple)) and value == previous
            if unchanged_empty or unchanged_list:
                side_effect_projections.pop(name)
                empty_echoes.add(name)
        changed_value_fields = {
            name for name, value in direct.items()
            if not field_matches(
                name, value, getattr(record, name, None))
        }
        for name, value in direct.items():
            setattr(record, name, value)
        recompute_fields = {
            name for name in direct
            if direct[name] != previous_direct.get(name)
            or name in fact_dates
        }
        # A dated echo is still an echo for the two pregnancy answers: their
        # combination must not clear a legacy value nobody changed (#3065).
        combined_fields = {
            name for name in direct
            if direct[name] != previous_direct.get(name)
        }
        unit_fields = set()
        for field, unit in (('height', 'cm'), ('weight', 'kg')):
            if field in direct:
                # The shared editor's height/weight inputs are canonical; set
                # the companion unit before Model.save computes BMI.
                setattr(record, f'{field}_units', unit)
                unit_fields.add(f'{field}_units')
        # An echo is written but not protected: it is not the reader's edit.
        ecog_echoes = {'ecog_performance_status'} if ecog_echo else set()
        clinical_direct = (
            set(direct) - set(profile_changes) - echo_fields - slim_echoes
            - ecog_echoes - current_state_echoes - answer_echoes - empty_echoes
            - legacy_echoes - condition_echoes
        )
        pair_pending -= echo_fields
        # A pair's canonical (injected from the pair) is written but is a
        # derived read-model, never a second pending edit: protecting it would
        # leave a stale value masking a newer import when its projection fails,
        # exactly as the native writer excludes `_derived_from_pair` (#2318,
        # #2426).
        record.user_edited_fields = sorted(
            set(record.user_edited_fields or [])
            | (clinical_direct - pair_derived) | pair_pending)
        from omop_core.services.legacy_answer_preservation import release as release_legacy
        legacy_released = release_legacy(record, clinical_direct)
        remember_dates(record, pair_date_values, entry_default_dates)
        record.save(update_fields=sorted(set(direct) | unit_fields)
                    + ['user_edited_fields', 'pending_source_pair_dates']
                    + (['legacy_preserved_fields'] if legacy_released else []))
        from omop_core.services.patient_record_revisions import write_record_revisions
        write_record_revisions(record, previous_direct, changed_by=changed_by)
        # An echo was written (it just matched what was there); report it as
        # applied without making it pending, so a pure echo save is not a 400.
        result.applied.extend(
            clinical_direct | (echo_fields & set(direct)) | slim_echoes | ecog_echoes
            | current_state_echoes | answer_echoes | empty_echoes | legacy_echoes
            | condition_echoes)
        condition_previous = dict(previous_direct)
        condition_previous.update(condition_retry_previous)
        from omop_core.services.patient_record_service import (
            crab_projection_value,
        )
        changed_pair_canonicals = pair_canonicals_in(changed_value_fields)
        projection_values = {
            name: (
                crab_projection_value(record, name, value, from_pair=True)
                if name in changed_pair_canonicals else
                value if name in changed_value_fields else
                crab_projection_value(record, name, value)
            )
            for name, value in direct.items()
        }
        acknowledged = set(_project_side_effects(
            person, projection_values, side_effect_projections, authorship,
            dates=fact_dates, patient_author=patient_author,
            skip_condition_codes=condition_code_echoes,
            previous_values=condition_previous,
            disease_edited=disease_edited))
        if 'ecog_performance_status' in acknowledged:
            # The score's fact is written: give the record its day, not a
            # read-back. This is the same pairing the native PATCH does
            # (#2988); without it the shared form's Save result leaves the
            # date empty or stale until a later refresh.
            from omop_core.services.patient_record_service import pair_ecog_assessment_date
            previous_assessment_date = record.ecog_assessment_date
            if pair_ecog_assessment_date(record, ecog_fact_date):
                record.save(update_fields=[
                    'ecog_assessment_date', 'user_edited_fields'])
                write_record_revisions(
                    record,
                    {'ecog_assessment_date': previous_assessment_date},
                    changed_by=changed_by)
        if direct_bilirubin_units.PAIR_FIELD in acknowledged:
            # The pair is one fact: a successful projection confirms the
            # companion unit too, or it would re-attach to a later import.
            acknowledged.add(direct_bilirubin_units.UNIT_FIELD)
        if acknowledged:
            # The fact is written, so the record no longer has to mask
            # derivation: clear only what the projection acknowledged.
            # A newer fact from another day must not be hidden forever
            # behind a marker left by today's successful save.
            record.user_edited_fields = sorted(
                set(record.user_edited_fields or []) - acknowledged)
            record.save(update_fields=['user_edited_fields'])
        if profile_changes:
            if {'latitude', 'longitude'} & set(profile_changes):
                # Project the effective pair, not just the submitted
                # coordinate: a half-set Location breaks the next derivation.
                profile_changes['latitude'] = record.latitude
                profile_changes['longitude'] = record.longitude
                projection_changes = {
                    name: value for name, value in profile_changes.items()
                    if name not in profile_echoes
                }
            # The record already holds the profile value; mirror it onto
            # Person/Location without re-deriving the whole record. A profile
            # projection failure must not undo the saved record value.
            result.applied.extend(profile_changes)
            if projection_changes:
                try:
                    profile_result = apply_field_writes(
                        person, projection_changes, descriptor=descriptor, refresh=False)
                except Exception:
                    # Keep the record value pending so a later derivation cannot
                    # restore the old Person/Location value over the saved edit.
                    record.user_edited_fields = sorted(
                        set(record.user_edited_fields or [])
                        | set(projection_changes))
                    record.save(update_fields=['user_edited_fields'])
                    logger.warning(
                        'Profile projection failed; the PatientRecord value is saved')
                else:
                    result.applied.extend(profile_result.applied)
                    result.rejected.update(profile_result.rejected)
                    result.profile.update(profile_result.profile)
                    profile_applied.update(profile_result.applied)
                    if profile_result.profile:
                        # A deferred Person field was saved on PatientRecord but
                        # not projected; protect it until the backing write lands.
                        record.user_edited_fields = sorted(
                            set(record.user_edited_fields or [])
                            | set(profile_result.profile))
                        record.save(update_fields=['user_edited_fields'])
                    if profile_result.applied:
                        # The projection now backs the record value, so it no longer
                        # needs pending protection.
                        record.user_edited_fields = sorted(
                            set(record.user_edited_fields or [])
                            - set(profile_result.applied))
                        record.save(update_fields=['user_edited_fields'])
            result.applied = list(dict.fromkeys(result.applied))
    if facts:
        previous_facts = {name: getattr(record, name, None) for name in facts}
        fact_result = apply_field_writes(person, facts, descriptor=descriptor, dates=fact_dates)
        result.applied.extend(fact_result.applied)
        result.rejected.update(fact_result.rejected)
        result.profile.update(fact_result.profile)
        if fact_result.applied:
            # The dedicated clinical-input writer updates the record through
            # its own readback; record the resulting values like the direct
            # path does, so the revisions endpoint sees them too.
            # write_record_revisions refreshes the record itself.
            from omop_core.services.patient_record_revisions import write_record_revisions
            write_record_revisions(record, previous_facts, changed_by=changed_by)
        # A previously direct edit must stop masking the successfully projected
        # fact once an approved mapping exists. Remove only acknowledged fields.
        pending = set(record.user_edited_fields or []) & set(fact_result.applied)
        if pending:
            record.refresh_from_db()
            record.user_edited_fields = sorted(set(record.user_edited_fields or []) - pending)
            record.save(update_fields=['user_edited_fields'])
            refresh_patient_record(person)
    if direct or profile_applied or therapy_overrides_applied:
        # PatientRecord first: the record already holds the answer, and the
        # OMOP side effect is not read back (docs/patient-record-first-writes.md).
        # There is deliberately no refresh_patient_record() here, as there is
        # none on the native PATCH: a derivation now would rank the side
        # effect against the record's own history. Recompute the dependent
        # defining events from the record's own canonical inputs instead, so
        # the saved verdict is the one the form will read back.
        trigger_fields = (
            recompute_fields | profile_applied | therapy_overrides_applied
        )
        # A save that names a changed SLiM input reads the scan narrowly, under
        # the lock taken above and after projection. The trigger is what was
        # written and changed; the recompute overlays only what is still
        # pending (#2885).
        slim_components = slim_components_for_edit(
            person, trigger_fields=trigger_fields)
        imwg_flc_component = imwg_flc_component_for_edit(
            person, trigger_fields=recompute_fields)
        retried_canonicals = {
            SOURCE_PAIR_CANONICALS[source] for source in retried_pairs
        }
        calcium_authored_fields = {
            name for name in direct
            if name not in retried_canonicals
            and (name in fact_dates or direct[name] != previous_direct.get(name))
        }
        locked_record = PatientRecord.objects.select_for_update().get(pk=record.pk)
        if (preserved_legacy_refractory is not None
                and 'treatment_refractory_status' not in therapy_overrides_applied
                and not refractory_inputs_changed):
            locked_record._preserved_legacy_refractory_status = (
                preserved_legacy_refractory)
        record = recompute_patient_record_fields(
            locked_record,
            changed_fields=(
                set(direct) | profile_applied | therapy_overrides_applied),
            calcium_authored_fields=calcium_authored_fields,
            previous_values=previous_receptors,
            pair_derived=pair_derived,
            slim_components=slim_components,
            slim_trigger_fields=recompute_fields,
            # An unchanged pair echo (or another unit spelling / date-only
            # correction) is not a CRAB edit; its canonical and exact bound
            # stay as derived (#2430).
            crab_trigger_fields=changed_value_fields,
            presence_trigger_fields=recompute_fields,
            combined_trigger_fields=combined_fields,
            imwg_flc_component=imwg_flc_component,
            imwg_trigger_fields=recompute_fields,
        )
        if therapy_overrides_applied:
            # Active formulas run after the save; reapply the explicit answers
            # so the recomputation cannot replace an authored override.
            explicit = {
                name: (record.therapy_overrides or {})[name]
                for name in therapy_overrides_applied
                if name in (record.therapy_overrides or {})
            }
            if explicit:
                for name, value in explicit.items():
                    setattr(record, name, value)
                record.save(update_fields=sorted(explicit))
    if line_changes:
        from omop_core.services.therapy_line_form import (
            author_lines_from_form, changed_line_values,
        )
        # The full-form autosave echoes the record back on every save; only a
        # value that actually differs is an instruction to author the line.
        line_changes = changed_line_values(line_changes, record)
    if line_changes:
        from omop_core.services.therapy_line_form import author_lines_from_form
        applied, rejected = author_lines_from_form(
            person, line_changes, disease=record.disease)
        result.applied.extend(applied)
        result.rejected.update(rejected)
    record.refresh_from_db()
    record.__dict__.pop('_preserved_legacy_refractory_status', None)
    if therapy_overrides_applied:
        from omop_core.services.patient_record_revisions import write_record_revisions
        # After recomputation, so a clear is recorded as old -> inferred value,
        # not old -> the transient zero the override removal left behind.
        write_record_revisions(record, previous_override_values, changed_by=changed_by)
    return record, result
