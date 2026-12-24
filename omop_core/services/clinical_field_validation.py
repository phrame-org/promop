"""Shared validation/normalization for clinical assessment inputs.

The native serializer and the shared patient form must apply the same rules to
GELF criteria, FLIPI factors, and tumor grade. Keeping the rules here prevents
the shared path from accepting a value the native PATCH would reject.
"""
from omop_core.services import flipi
from omop_core.services.sample_disease_profiles import GELF_FACTORS
from omop_core.services.write_refusal import WriteRefused


def normalize_gelf_criteria_options(value):
    """Return the canonical comma-joined GELF keys, or raise ValueError."""
    if value is None:
        return None
    selected = {part.strip() for part in str(value).split(',') if part.strip()}
    if selected - GELF_FACTORS.keys():
        raise WriteRefused('Select recognized GELF criteria.')
    return ','.join(key for key in GELF_FACTORS if key in selected)


def normalize_flipi_score_options(value):
    """Return the canonical comma-joined FLIPI factors, or raise ValueError."""
    selected = flipi.parse_factors(value)
    return None if selected is None else ','.join(selected)


def normalize_tumor_grade(value):
    """Return the canonical tumor grade, or raise ValueError."""
    return flipi.normalize_grade(value)


def _normalize_sct_labels(value, *, model_name, field_name):
    """Canonical list of reviewed SCT labels, or a clear.

    The native serializer validates these JSON lists against their vocabulary
    and stores the list; the shared form must accept and store the same
    canonical labels rather than passing duplicates, padding, or unreviewed
    text through to a comma-joined projection.
    """
    from django.apps import apps

    if value is None or value == '' or value == []:
        return value
    if isinstance(value, str):
        parts = value.split(',')
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        raise WriteRefused(f'{field_name}: expected a list of answers.')
    labels = []
    for part in parts:
        if not isinstance(part, str):
            raise WriteRefused(f'{field_name}: each answer must be text.')
        text = part.strip()
        if not text:
            raise WriteRefused(f'{field_name}: answers cannot be blank.')
        if text not in labels:
            labels.append(text)
    allowed = set(
        apps.get_model('omop_core', model_name).objects.values_list('title', flat=True))
    bad = [label for label in labels if label not in allowed]
    if bad:
        raise WriteRefused(
            f'{field_name}: unrecognized answers {bad}. Allowed: {sorted(allowed)}')
    return labels


def normalize_stem_cell_transplant_history(value):
    return _normalize_sct_labels(
        value, model_name='StemCellTransplant',
        field_name='stem_cell_transplant_history')


def normalize_sct_eligibility(value):
    labels = _normalize_sct_labels(
        value, model_name='SctEligibility', field_name='sct_eligibility')
    if isinstance(labels, list):
        for transplant_type in ('autologous', 'allogeneic'):
            eligible = f'eligible for {transplant_type} SCT'
            ineligible = f'ineligible for {transplant_type} SCT'
            if eligible in labels and ineligible in labels:
                raise WriteRefused(
                    'sct_eligibility: cannot be both eligible and ineligible '
                    f'for {transplant_type} SCT.')
    return labels


_VALIDATORS = {
    'gelf_criteria_options': normalize_gelf_criteria_options,
    'flipi_score_options': normalize_flipi_score_options,
    'tumor_grade': normalize_tumor_grade,
    'stem_cell_transplant_history': normalize_stem_cell_transplant_history,
    'sct_eligibility': normalize_sct_eligibility,
}


def normalize_clinical_field(name, value):
    """Apply the field's shared validator, or return the value unchanged."""
    validator = _VALIDATORS.get(name)
    return validator(value) if validator else value
