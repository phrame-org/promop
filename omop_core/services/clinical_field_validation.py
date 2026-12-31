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


def _sct_labels_of(value):
    if value is None or value == '':
        return []
    parts = value.split(',') if isinstance(value, str) else value
    if not isinstance(parts, (list, tuple)):
        return []
    return [part.strip() for part in parts if isinstance(part, str) and part.strip()]


def _sct_allowed_labels(field_name, model_name, stored=None, options=None):
    """Titles the field's picker offers, plus labels already on the record.

    The effective descriptor options are authoritative when supplied. Otherwise
    only a complete approved mapping's ``value_vocabulary`` (concept and
    writable table present) supplies titles, else the built-in SCT lookup.
    Keep an already-stored historical label acceptable so an unrelated edit
    cannot force the patient to delete it.
    """
    from omop_core.models import FieldConceptMapping
    from omop_core.services.write_descriptor import _lookup_titles, mapping_target_for

    if options:
        titles = [
            str(option.get('value') if isinstance(option, dict) else option)
            for option in options
        ]
    else:
        mapping = FieldConceptMapping.objects.filter(
            field_name=field_name, status='approved',
            concept__isnull=False).first()
        titles = []
        if (mapping is not None and mapping.value_vocabulary
                and mapping_target_for(mapping.omop_table) is not None):
            titles = _lookup_titles(mapping.value_vocabulary)
        if not titles:
            titles = _lookup_titles(model_name)
    return set(titles) | set(_sct_labels_of(stored))


def _normalize_sct_labels(
        value, *, model_name, field_name, stored=None, options=None):
    """Canonical list of reviewed SCT labels, or a clear.

    The native serializer validates these JSON lists against their vocabulary
    and stores the list; the shared form must accept and store the same
    canonical labels rather than passing duplicates, padding, or unreviewed
    text through to a comma-joined projection.
    """
    if value is None or value == '' or value == []:
        return value
    if isinstance(value, str):
        parts = value.split(',')
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        raise WriteRefused(f'{field_name}: expected a list of answers.')
    raw_labels = []
    for part in parts:
        if not isinstance(part, str):
            raise WriteRefused(f'{field_name}: each answer must be text.')
        text = part.strip()
        if not text:
            raise WriteRefused(f'{field_name}: answers cannot be blank.')
        raw_labels.append(text)
    if (field_name == 'stem_cell_transplant_history'
            and any(text.casefold() == 'none' for text in raw_labels)):
        if len(raw_labels) != 1:
            raise WriteRefused(
                'stem_cell_transplant_history: None cannot be combined with '
                'another answer or repeated.')
        return ['None']
    labels = []
    for text in raw_labels:
        if text not in labels:
            labels.append(text)
    stored_labels = _sct_labels_of(stored)
    if (any(',' in label for label in labels)
            and labels != stored_labels):
        raise WriteRefused(
            f'{field_name}: answers cannot contain commas.')
    allowed = _sct_allowed_labels(
        field_name, model_name, stored=stored, options=options)
    bad = [label for label in labels if label not in allowed]
    if bad:
        raise WriteRefused(
            f'{field_name}: unrecognized answers {bad}. Allowed: {sorted(allowed)}')
    return labels


def normalize_stem_cell_transplant_history(value, stored=None, options=None):
    return _normalize_sct_labels(
        value, model_name='StemCellTransplant',
        field_name='stem_cell_transplant_history', stored=stored,
        options=options)


def normalize_sct_eligibility(value, stored=None, options=None):
    labels = _normalize_sct_labels(
        value, model_name='SctEligibility', field_name='sct_eligibility',
        stored=stored, options=options)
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


def normalize_clinical_field(name, value, stored=None, options=None):
    """Apply the field's shared validator, or return the value unchanged."""
    validator = _VALIDATORS.get(name)
    if validator is None:
        return value
    if name in ('stem_cell_transplant_history', 'sct_eligibility'):
        return validator(value, stored=stored, options=options)
    return validator(value)
