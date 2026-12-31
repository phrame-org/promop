"""Mint the local phrame-genomics BCMA marker concept (#5674).

`bcmaExpression` is a trial marker with no exact standard concept in the loaded
vocabulary: the only BCMA rows are an IL2::TNFRSF17 fusion and anti-BCMA
therapy classes, both asserting something different. Aliasing the expression
marker onto either would be the same class of defect as the old origin/
interpretation code mix (#5671).

The marker is minted under ``phrame-genomics`` with the quarantine rules every
local concept follows: ``source='HealthKey'``, ``standard_concept=None`` and a
``concept_id`` in OHDSI's reserved local range. The trial envelope still carries
the canonical ``bcmaExpression`` code until it is recompiled to emit this
feature, and the string fallback stays. Resolve the concept by vocabulary and
code: its id differs on an instance where 2100007900 was already taken (#2427).

Duplicated in ``omop_core/concept_fixtures.py`` so a test database has it
without running migrations; the drift test in ``omop_core/tests.py`` asserts the
two definitions stay identical.
"""
from datetime import date

from django.db import migrations
from django.db.models import Max


# (preferred concept_id, concept_code, concept_name)
_CONCEPTS = (
    (2_100_007_900, 'phrame-marker:bcma-expression', 'BCMA protein expression'),
)


def _vacant_concept_id(Concept, preferred):
    """``preferred`` when it is free, else the first id above every concept here.

    Runtime minting (``omop_core.services.pk.next_pk``) hands out local ids from
    ``MAX(concept_id)`` up, so an instance can already hold the preferred id
    under an unrelated concept (#2427). HealthKey ids are not expected to agree
    across instances, the code is the key (as in 0385 and 0391): EXACT turns the
    marker code into an id with its own table and never reads this one.
    """
    if not Concept.objects.filter(pk=preferred).exists():
        return preferred
    return Concept.objects.aggregate(top=Max('concept_id'))['top'] + 1


def seed_bcma_marker(apps, schema_editor):
    Vocabulary = apps.get_model('omop_core', 'Vocabulary')
    Domain = apps.get_model('omop_core', 'Domain')
    ConceptClass = apps.get_model('omop_core', 'ConceptClass')
    Concept = apps.get_model('omop_core', 'Concept')

    Vocabulary.objects.get_or_create(
        vocabulary_id='phrame-genomics',
        defaults={
            'vocabulary_name': 'HealthKey genomic marker concepts',
            'vocabulary_reference': 'https://healthkey.ai',
            'vocabulary_version': '1.0',
            'vocabulary_concept_id': 0,
        },
    )
    Domain.objects.get_or_create(
        domain_id='Measurement',
        defaults={'domain_name': 'Measurement', 'domain_concept_id': 21},
    )
    ConceptClass.objects.get_or_create(
        concept_class_id='Lab Test',
        defaults={'concept_class_name': 'Lab Test', 'concept_class_concept_id': 0},
    )

    for preferred_id, concept_code, concept_name in _CONCEPTS:
        concept, created = Concept.objects.get_or_create(
            vocabulary_id='phrame-genomics',
            concept_code=concept_code,
            defaults={
                'concept_id': _vacant_concept_id(Concept, preferred_id),
                'concept_name': concept_name,
                'domain_id': 'Measurement',
                'concept_class_id': 'Lab Test',
                'standard_concept': None,
                'source': 'HealthKey',
                'valid_start_date': date(1970, 1, 1),
                'valid_end_date': date(2099, 12, 31),
                'invalid_reason': None,
            },
        )
        if not created and (
            concept.concept_name != concept_name
            or concept.domain_id != 'Measurement'
            or concept.concept_class_id != 'Lab Test'
        ):
            raise RuntimeError(
                f'{concept_code} already exists under a different identity '
                f'({concept.concept_id} {concept.concept_name!r}); refusing to '
                'adopt it as the BCMA marker.'
            )


def unseed_bcma_marker(apps, schema_editor):
    """Remove the mint, and the vocabulary if nothing else uses it.

    A Measurement that references the concept protects the delete; that is the
    correct outcome while the mint is in use.
    """
    Concept = apps.get_model('omop_core', 'Concept')
    Vocabulary = apps.get_model('omop_core', 'Vocabulary')

    Concept.objects.filter(
        vocabulary_id='phrame-genomics',
        concept_code__in=[code for _cid, code, _name in _CONCEPTS],
    ).delete()
    if not Concept.objects.filter(vocabulary_id='phrame-genomics').exists():
        Vocabulary.objects.filter(vocabulary_id='phrame-genomics').delete()


class Migration(migrations.Migration):

    dependencies = [('omop_core', '0326_explicit_negative_answers')]

    operations = [
        migrations.RunPython(seed_bcma_marker, unseed_bcma_marker),
    ]
