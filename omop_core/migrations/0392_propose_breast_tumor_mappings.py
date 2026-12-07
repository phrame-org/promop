"""Propose how the breast tumor attributes are stored in OMOP (#3103).

Nothing here is approved, and nothing is projected while it stays proposed:
``write_descriptor`` builds a projection from an **approved**
``FieldConceptMapping``, so the two attributes remain record-only until a
curator and, by the two-person rule, an approver sign a decision off.

What is proposed:

* one field-level recipe per attribute — the gate, the table and the source
  key. Its concept is deliberately left blank: which question concept means
  "which breast" and "where in the breast" is a clinical decision for the
  curator and SME, and the candidate representations are recorded in ``notes``
  rather than guessed here;
* one ``value_as_concept`` proposal per answer carrying the candidate standard
  concept as vocabulary and code text, resolved against this instance's
  vocabulary when it is loaded. The answers that are not anatomical sites
  (``unknown``, and ``other`` for a site) are proposed as an explicit
  ``no_equivalent``: no standard concept describes them, and a guessed one
  would assert a finding nobody reviewed;
* the legacy spellings #2968 Phase 8 may backfill (``left breast``,
  ``upper inner quadrant of breast``, ...) as ``FieldChoiceAlias`` rows, so a
  backfilled value resolves to the same reviewed answer and projects under the
  same concept instead of being dropped as an unknown.

The seed is additive and safe to replay: an existing field mapping, an answer
decision of any status, an alias, or a curator's relabelled choice is left
exactly as it is.
"""
from django.db import migrations

PROVENANCE = 'migration 0392 (#3103)'

#: field_name -> the proposed recipe. ``notes`` is what a curator reads in the
#: mapping editor next to the blank concept.
FIELD_MAPPINGS = {
    'breast_tumor_laterality': {
        'omop_table': 'observation',
        'source_value': 'breast-laterality',
        'value_kind': 'concept',
        'multiple': False,
        'notes': (
            'Candidate A (preferred for review): one Observation at a '
            'laterality question concept, value_as_string = the stored answer '
            'and value_as_concept_id = Left 7771000 / Right 24028007 / '
            'Bilateral 51440002. Candidate question concepts: SNOMED '
            '272741003 "Laterality" is an attribute, not a finding, and may '
            'not be a valid Observation concept in this vocabulary; confirm '
            'the question concept with the SME. Candidate B: one Observation '
            'per answer at a breast-structure concept (ICHOM breast cancer IG: '
            '80248007 left breast structure, 73056007 right breast structure), '
            'which needs the per-answer set recipe. Not used: '
            'condition_occurrence, where laterality belongs to the cancer '
            'condition, not to a patient-record attribute. Unknown writes the '
            'question fact as text with no value concept (a proposed '
            'no_equivalent), never a guessed side.'),
    },
    'breast_tumor_location': {
        'omop_table': 'observation',
        'source_value': 'breast-location',
        'value_kind': 'string',
        'multiple': True,
        'notes': (
            'One Observation per selected site, at that site\'s own reviewed '
            'concept, keyed breast-location:<choice code>; a deselected site '
            'is cleared by a dated row. The field concept below is the recipe '
            'gate and the reviewed question; it is not the value of every '
            'row. This needs the per-answer set reader '
            '(omop_core.services.answer_set_projection). A site with no '
            'reviewed concept makes the whole edit stay on the record rather '
            'than write part of the set. Candidate question concept: confirm '
            'with the SME; LOINC 21855-2 "Primary site Cancer" is the NAACCR '
            'topography question and is a candidate only if its ICD-O values '
            'are not intended to be stored per row.'),
    },
}

#: field_name -> choice code -> (vocabulary_id, concept_code) of the candidate,
#: or (None, None, reason) for a proposed ``no_equivalent``.
ANSWER_CANDIDATES = {
    'breast_tumor_laterality': {
        # SNOMED CT qualifier values, the laterality HL7 uses for a body site.
        'left': ('SNOMED', '7771000'),
        'right': ('SNOMED', '24028007'),
        'bilateral': ('SNOMED', '51440002'),
        'unknown': (
            None, None,
            'No standard concept describes an unknown side as an answer; the '
            'record keeps the value, and a laterality fact may carry it as '
            'text with no value concept. Candidate alternative for the SME: '
            'SNOMED 261665006 "Unknown" if an explicit unknown answer is '
            'preferred over text only.'),
    },
    'breast_tumor_location': {
        # HL7 FHIR US Breast Cancer IG BreastSiteVS (SNOMED CT body structure).
        'uoq': ('SNOMED', '76365002'),
        'uiq': ('SNOMED', '77831004'),
        'loq': ('SNOMED', '33564002'),
        'liq': ('SNOMED', '19100000'),
        'central': ('SNOMED', '49058007'),
        'nipple_areola': ('SNOMED', '24142002'),
        'axillary_tail': ('SNOMED', '38412008'),
        # A SNOMED qualifier value in the same IG; the approval check decides
        # whether it is a standard answer in this vocabulary.
        'overlapping': ('SNOMED', '276825009'),
        'other': (
            None, None,
            'No standard concept describes "other specified site"; the record '
            'keeps the value and no site is written rather than a guessed '
            'anatomy.'),
        'unknown': (
            None, None,
            'No standard concept describes an unknown site; the record keeps '
            'the value and no site is written rather than a guessed anatomy.'),
    },
}

#: field_name -> choice code -> older spellings #2968 Phase 8 may backfill.
LEGACY_ALIASES = {
    'breast_tumor_laterality': {
        'left': ('left breast', 'left side'),
        'right': ('right breast', 'right side'),
        'bilateral': ('bilateral breast', 'both breasts'),
        'unknown': ('unknown laterality',),
    },
    'breast_tumor_location': {
        'uoq': ('upper outer quadrant of breast',),
        'uiq': ('upper inner quadrant of breast',),
        'loq': ('lower outer quadrant of breast',),
        'liq': ('lower inner quadrant of breast',),
        'central': ('central portion of breast',),
        'nipple_areola': ('nipple and areola',),
        'axillary_tail': ('axillary tail of breast',),
        'overlapping': ('overlapping sites of breast',),
        'other': ('other specified site of breast',),
        'unknown': ('unknown site', 'unknown location'),
    },
}


def _fold(text):
    return ' '.join(str(text or '').split()).casefold()


def _stored(choice):
    return choice.value or choice.display


def _seed_aliases(apps, aliases):
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')
    FieldChoiceAlias = apps.get_model('omop_core', 'FieldChoiceAlias')

    for field_name, by_code in sorted(aliases.items()):
        choices = list(FieldChoice.objects.filter(field_name=field_name))
        by_code_choice = {choice.code: choice for choice in choices}
        taken = set()
        for choice in choices:
            taken.update({_fold(choice.display), _fold(choice.code), _fold(_stored(choice))})
        taken.update(
            FieldChoiceAlias.objects.filter(choice__in=choices).values_list('alias_key', flat=True)
        )
        for code, spellings in sorted(by_code.items()):
            choice = by_code_choice.get(code)
            if choice is None:
                continue
            for alias in spellings:
                key = _fold(alias)
                if not key or key in taken:
                    continue
                taken.add(key)
                FieldChoiceAlias.objects.get_or_create(
                    field_name=field_name, context_key=choice.context_key,
                    alias_key=key,
                    defaults={'choice': choice, 'alias': alias, 'source': 'migration'},
                )


def _seed_field_mappings(apps, mappings):
    FieldConceptMapping = apps.get_model('omop_core', 'FieldConceptMapping')

    for field_name, spec in sorted(mappings.items()):
        if FieldConceptMapping.objects.filter(field_name=field_name).exists():
            continue
        FieldConceptMapping.objects.create(
            field_name=field_name, concept=None,
            vocabulary_id='', concept_code='',
            omop_table=spec['omop_table'], source_value=spec['source_value'],
            value_kind=spec['value_kind'], multiple=spec['multiple'],
            status='proposed', provenance=PROVENANCE, notes=spec['notes'],
        )


def _release(apps, vocabulary_id):
    Vocabulary = apps.get_model('omop_core', 'Vocabulary')

    return (
        Vocabulary.objects.filter(vocabulary_id=vocabulary_id)
        .values_list('vocabulary_version', flat=True).first() or ''
    )


def _target(apps, vocabulary_id, concept_code):
    """The candidate concept, and how it resolved in this instance."""
    Concept = apps.get_model('omop_core', 'Concept')

    concept = (
        Concept.objects.filter(vocabulary_id=vocabulary_id, concept_code=concept_code)
        .order_by('concept_id').first()
    )
    if concept is None:
        return None, 'unresolved'
    if concept.invalid_reason:
        return None, 'invalid'
    if concept.standard_concept != 'S':
        return None, 'non_standard'
    return concept, 'resolved'


def _seed_answer_candidates(apps, candidates):
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')
    Mapping = apps.get_model('omop_core', 'FieldValueConceptMapping')
    Revision = apps.get_model('omop_core', 'FieldValueConceptMappingRevision')

    for field_name, by_code in sorted(candidates.items()):
        choices = {choice.code: choice for choice in FieldChoice.objects.filter(field_name=field_name)}
        for code, spec in sorted(by_code.items()):
            choice = choices.get(code)
            if choice is None:
                continue
            if Mapping.objects.filter(choice=choice, role='value_as_concept').exists():
                # A decision of any status is a curator's, not this seed's.
                continue
            if spec[0] is None:
                outcome, target, vocabulary_id, concept_code = (
                    'no_equivalent', None, '', '')
                resolution, rationale = '', spec[2]
            else:
                vocabulary_id, concept_code = spec[0], spec[1]
                target, resolution = _target(apps, vocabulary_id, concept_code)
                outcome = 'mapped'
                rationale = (
                    f'Candidate standard concept {vocabulary_id}:{concept_code} '
                    'from the breast-site/laterality value sets; not reviewed.')
                if resolution != 'resolved':
                    rationale += f' It did not resolve here ({resolution}).'
            mapping = Mapping.objects.create(
                choice=choice, role='value_as_concept', outcome=outcome,
                status='proposed', target_concept=target,
                vocabulary_id=vocabulary_id, concept_code=concept_code,
                source_resolution=resolution, provenance=PROVENANCE,
                vocabulary_release=_release(apps, vocabulary_id) if target else '',
                rationale=rationale,
            )
            Revision.objects.create(
                mapping=mapping, revision=1, action='migrated',
                status='proposed', outcome=outcome, role='value_as_concept',
                concept_id=target.pk if target else None,
                vocabulary_id=vocabulary_id, concept_code=concept_code,
                rationale=rationale,
                vocabulary_release=_release(apps, vocabulary_id) if target else '',
                changed_by_label=PROVENANCE,
            )


def seed(apps, schema_editor):
    _seed_aliases(apps, LEGACY_ALIASES)
    _seed_field_mappings(apps, FIELD_MAPPINGS)
    _seed_answer_candidates(apps, ANSWER_CANDIDATES)


def reverse(apps, schema_editor):
    """Withdraw only what this migration wrote and nobody has acted on.

    A proposal a curator edited, approved or rejected is left alone: the seed
    is a starting point, not the owner of a review decision.
    """
    FieldChoiceAlias = apps.get_model('omop_core', 'FieldChoiceAlias')
    FieldConceptMapping = apps.get_model('omop_core', 'FieldConceptMapping')
    Mapping = apps.get_model('omop_core', 'FieldValueConceptMapping')
    Revision = apps.get_model('omop_core', 'FieldValueConceptMappingRevision')

    proposals = Mapping.objects.filter(provenance=PROVENANCE, status='proposed', revision=1)
    Revision.objects.filter(mapping__in=proposals).delete()
    proposals.delete()
    FieldConceptMapping.objects.filter(
        provenance=PROVENANCE, status='proposed', concept__isnull=True).delete()
    aliases = {
        (field_name, _fold(alias))
        for field_name, by_code in LEGACY_ALIASES.items()
        for spellings in by_code.values()
        for alias in spellings
    }
    for field_name, alias_key in sorted(aliases):
        FieldChoiceAlias.objects.filter(
            field_name=field_name, alias_key=alias_key, source='migration',
        ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0391_bone_lesion_count_3076'),
    ]

    operations = [
        migrations.RunPython(seed, reverse),
    ]
