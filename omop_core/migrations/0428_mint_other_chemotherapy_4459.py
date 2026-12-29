"""Mint the local class concept for CancerBot's Other Chemotherapy bucket (#4459).

CancerBot's `other_chemotherapy` therapy/component category has no suitable
OMOP concept (the generic Chemotherapy concepts collapse it into the
`chemotherapy` category, which is a different CB code). The SME baseline
(cancerbot#4459, 2026-12-22) asks to mint a local concept so the category is
preserved; on the CB dev lane the mapping stays crosswalk-only under ADR-A and
is not a runtime matching key.

The concept lives under ``phrame-drug`` with the usual local-mint quarantine:
``source='HealthKey'``, ``standard_concept=None`` and a ``concept_id`` in
OHDSI's reserved local range. The fixed id is a cross-repo contract (CB's
therapy crosswalk names 2100010000), so a collision fails loudly instead of
renumbering. 2100010000 sits well above both the highest fixed seed id
(2100007904) and the running local-mint range (observed up to 2100007997),
leaving headroom so runtime ``next_pk`` quarantine mints cannot take it.
Pre-deploy read-only check::

    SELECT concept_id, vocabulary_id, concept_code, concept_name
    FROM concept
    WHERE concept_id = 2100010000
       OR (vocabulary_id = 'phrame-drug'
           AND concept_code = 'hkd:other-chemotherapy');

Reverse is a no-op: the fixed id is a cross-repo crosswalk contract and
deleting it on rollback could strand references; re-running forward is
idempotent.
"""
from datetime import date

from django.db import migrations


CONCEPT_ID = 2_100_010_000
CONCEPT_CODE = 'hkd:other-chemotherapy'
CONCEPT_NAME = 'Other Chemotherapy'
VOCABULARY_ID = 'phrame-drug'
DOMAIN_ID = 'Drug'
CONCEPT_CLASS_ID = 'Component Class'


def _refuse_identity_conflicts(Concept):
    occupant = Concept.objects.filter(pk=CONCEPT_ID).first()
    if occupant is not None and (
            occupant.vocabulary_id, occupant.concept_code) != (VOCABULARY_ID, CONCEPT_CODE):
        raise RuntimeError(
            f'concept_id {CONCEPT_ID} is reserved for {VOCABULARY_ID} '
            f'{CONCEPT_CODE} but is already used by {occupant.vocabulary_id} '
            f'{occupant.concept_code!r} ({occupant.concept_name!r}). Resolve the '
            'collision before migrating; see the pre-deploy check in this migration.'
        )


def mint_other_chemotherapy(apps, schema_editor):
    if schema_editor is not None:
        name = str(schema_editor.connection.settings_dict.get('NAME') or '')
        if name.startswith('test_'):
            return

    Vocabulary = apps.get_model('omop_core', 'Vocabulary')
    Domain = apps.get_model('omop_core', 'Domain')
    ConceptClass = apps.get_model('omop_core', 'ConceptClass')
    Concept = apps.get_model('omop_core', 'Concept')

    Vocabulary.objects.get_or_create(
        vocabulary_id=VOCABULARY_ID,
        defaults={
            'vocabulary_name': 'HealthKey local drug quarantine',
            'vocabulary_reference': 'https://healthkey.ai',
            'vocabulary_version': '1.0',
            'vocabulary_concept_id': 0,
        },
    )
    Domain.objects.get_or_create(
        domain_id=DOMAIN_ID,
        defaults={'domain_name': DOMAIN_ID, 'domain_concept_id': 0},
    )
    ConceptClass.objects.get_or_create(
        concept_class_id=CONCEPT_CLASS_ID,
        defaults={
            'concept_class_name': CONCEPT_CLASS_ID,
            'concept_class_concept_id': 0,
        },
    )

    concept = Concept.objects.filter(
        vocabulary_id=VOCABULARY_ID, concept_code=CONCEPT_CODE,
    ).order_by('concept_id').first()
    if concept is not None:
        if concept.concept_id != CONCEPT_ID:
            raise RuntimeError(
                f'{VOCABULARY_ID} {CONCEPT_CODE} exists under concept_id '
                f'{concept.concept_id}, not the reserved {CONCEPT_ID}.'
            )
        expected = {
            'concept_name': CONCEPT_NAME,
            'domain_id': DOMAIN_ID,
            'concept_class_id': CONCEPT_CLASS_ID,
            'standard_concept': None,
            'invalid_reason': None,
            'valid_start_date': date(1970, 1, 1),
            'valid_end_date': date(2099, 12, 31),
        }
        mismatches = {
            field: (getattr(concept, field), value)
            for field, value in expected.items()
            if getattr(concept, field) != value
        }
        if concept.source not in (None, '', 'HealthKey'):
            mismatches['source'] = (concept.source, 'HealthKey')
        if mismatches:
            raise RuntimeError(
                f'existing {VOCABULARY_ID} {CONCEPT_CODE} under concept_id '
                f'{CONCEPT_ID} is incompatible with the reserved local concept: '
                f'{mismatches}. Resolve the collision before migrating.'
            )
        if not concept.source:
            Concept.objects.filter(pk=concept.pk).update(source='HealthKey')
        return

    _refuse_identity_conflicts(Concept)
    Concept.objects.create(
        concept_id=CONCEPT_ID,
        concept_name=CONCEPT_NAME,
        domain_id=DOMAIN_ID,
        vocabulary_id=VOCABULARY_ID,
        concept_class_id=CONCEPT_CLASS_ID,
        standard_concept=None,
        concept_code=CONCEPT_CODE,
        source='HealthKey',
        valid_start_date=date(1970, 1, 1),
        valid_end_date=date(2099, 12, 31),
        invalid_reason=None,
    )


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0427_retire_mrd_therapy_outcome_6151'),
    ]

    operations = [
        # Reverse no-op: keep the fixed cross-repo concept id; see docstring.
        migrations.RunPython(mint_other_chemotherapy, migrations.RunPython.noop),
    ]
