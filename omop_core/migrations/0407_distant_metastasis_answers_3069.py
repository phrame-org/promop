"""Seed the distant-metastasis site answers and propose their mappings (#3069).

The attribute is a multi-select set on ``PatientRecord``: the anatomical sites
of distant metastasis. The answers are the suggested list from the ticket;
scope is Breast Cancer today (the only solid-tumour category this instance
ships), so a future solid-tumour type gets membership rows rather than a
second field.

Nothing here is approved, and nothing is projected while it stays proposed:
``write_descriptor`` builds a projection from an **approved**
``FieldConceptMapping``, so the field is record-only until a curator and, by
the two-person rule, an approver sign it off.

What is proposed:

* the field-level recipe — gate, table and source key. Its concept is left
  blank: the candidate question is LOINC 44667-4 "Site of distant metastasis
  in Breast tumor" (answer list LL61-3) for breast, and LOINC 21920-4 "Site of
  distant metastasis Cancer" shares the same answer list and may be the
  cross-tumour question. The per-tumour concepts are for the SME to confirm,
  so they are recorded in ``notes`` rather than guessed here;
* one ``value_as_concept`` candidate per answer carrying the LOINC LL61-3
  answer code as vocabulary and code text, resolved against this instance's
  vocabulary when it is loaded. ``other`` is proposed as an explicit
  ``no_equivalent``: LL61-3's nearest row is "NOS, unknown" (LA4708-9), which
  says the site is not stated rather than that it is a different site, and a
  guessed answer would assert a finding nobody reviewed.

The seed is additive and safe to replay: an existing field mapping, an answer
decision of any status, or a curator's relabelled choice is left exactly as it
is. It has **no reverse**, as migration 0390's seed has none and 0392's
proposal has none: a proposal a curator edited, approved or rejected is
reference data, and a rollback that deleted it would destroy review work.
"""
from django.db import migrations

SEED_PROVENANCE = 'disease-tab-seed v1'
PROVENANCE = 'migration 0407 (#3069)'
FIELD = 'distant_metastasis_sites'

#: stable code -> display, in the order the picker offers them.
FIELD_CHOICES = {
    FIELD: (
        ('bone', 'Bone'),
        ('lung', 'Lung'),
        ('liver', 'Liver'),
        ('central_nervous_system', 'Central Nervous System'),
        ('distant_lymph_nodes', 'Distant Lymph Nodes'),
        ('peritoneum', 'Peritoneum'),
        ('pleura', 'Pleura'),
        ('skin', 'Skin'),
        ('other', 'Other'),
        ('none', 'None'),
    ),
}

FIELD_DISEASE_SEED = {
    'BC': frozenset({FIELD}),
}

FIELD_MAPPINGS = {
    FIELD: {
        'omop_table': 'observation',
        'source_value': 'distant-metastasis',
        'value_kind': 'concept',
        'multiple': True,
        'notes': (
            'One Observation per selected site at the reviewed question '
            'concept (the field concept below), with the site\'s reviewed '
            'answer as value_as_concept_id and its text as value_as_string, '
            'keyed distant-metastasis:<choice code>; a deselected site is '
            'cleared by a dated row. This is the concept-mode per-answer set '
            'reader (omop_core.services.answer_set_projection): a LOINC '
            'answer-list code is a value, never the observation concept. A '
            'site with no reviewed concept makes the whole edit stay on the '
            'record rather than write part of the set. "None" asserts that no '
            'site is involved and cannot be stored beside a site. Candidate '
            'question concepts: LOINC 44667-4 "Site of distant metastasis in '
            'Breast tumor" (breast; answer list LL61-3) and LOINC 21920-4 '
            '"Site of distant metastasis Cancer" (same answer list, candidate '
            'for a cross-tumour question); the per-tumour concepts for other '
            'solid tumours need SME review. Missing information stays '
            'unpopulated and is never read as "None".'),
    },
}

#: field_name -> choice code -> (vocabulary_id, concept_code) of the candidate,
#: or (None, None, reason) for a proposed ``no_equivalent``.
ANSWER_CANDIDATES = {
    FIELD: {
        # LOINC answer list LL61-3 (NAACCR site of distant metastasis).
        'bone': ('LOINC', 'LA4277-5'),
        'lung': ('LOINC', 'LA4579-4'),
        'liver': ('LOINC', 'LA4584-4'),
        'central_nervous_system': ('LOINC', 'LA4174-4'),
        'distant_lymph_nodes': ('LOINC', 'LA4577-8'),
        'peritoneum': ('LOINC', 'LA4689-1'),
        'pleura': ('LOINC', 'LA4680-0'),
        'skin': ('LOINC', 'LA4332-8'),
        'none': ('LOINC', 'LA137-2'),
        'other': (
            None, None,
            'LL61-3 has "NOS, unknown" (LA4708-9), which says the site is not '
            'stated, not that it is a different site. The record keeps the '
            'value and no site is written rather than a guessed concept.'),
    },
}


def _seed_choices(apps):
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')
    for field_name, answers in sorted(FIELD_CHOICES.items()):
        held = set(
            FieldChoice.objects.filter(field_name=field_name).values_list('code', flat=True)
        )
        FieldChoice.objects.bulk_create([
            FieldChoice(
                field_name=field_name, code=code, display=display,
                sort_order=order, context_key='',
            )
            for order, (code, display) in enumerate(answers)
            if code not in held
        ])


def _seed_memberships(apps):
    Membership = apps.get_model('omop_core', 'FieldDiseaseMembership')
    Category = apps.get_model('omop_core', 'DiseaseCategoryChoice')
    known = set(Category.objects.values_list('code', flat=True))
    held = set(
        Membership.objects
        .filter(disease__in=[code for code in FIELD_DISEASE_SEED if code in known])
        .values_list('field_name', 'disease')
    )
    Membership.objects.bulk_create([
        Membership(field_name=field_name, disease=code, provenance=SEED_PROVENANCE)
        for code, fields in sorted(FIELD_DISEASE_SEED.items())
        if code in known
        for field_name in sorted(fields)
        if (field_name, code) not in held
    ])


def _seed_field_mappings(apps):
    FieldConceptMapping = apps.get_model('omop_core', 'FieldConceptMapping')
    for field_name, spec in sorted(FIELD_MAPPINGS.items()):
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


def _seed_answer_candidates(apps):
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')
    Mapping = apps.get_model('omop_core', 'FieldValueConceptMapping')
    Revision = apps.get_model('omop_core', 'FieldValueConceptMappingRevision')

    for field_name, by_code in sorted(ANSWER_CANDIDATES.items()):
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
                    f'Candidate LOINC LL61-3 answer {vocabulary_id}:{concept_code} '
                    'for the site of distant metastasis; not reviewed.')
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
    _seed_choices(apps)
    _seed_memberships(apps)
    _seed_field_mappings(apps)
    _seed_answer_candidates(apps)


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0406_distant_metastasis_sites_3069'),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
