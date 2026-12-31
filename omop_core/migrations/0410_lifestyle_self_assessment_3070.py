"""Lifestyle and self-assessment answers get reviewed concepts (#3070).

CancerBot stores five of these answers as a negation (``no_*``, or "can the
patient consent") and the previous mapping recipes named three LOINC codes,
``74204-0``, ``75618-3`` and ``75985-6``, that are **not in the vocabulary**.
Migration 0160 skipped a code it could not resolve, so those fields never got a
mapping row at all and could not be written; the fourth and fifth fields had no
concept either. The SME decision (cancerbot#5925 / promop#3070) is:

===========================  ===================================  ==============
PatientRecord field          Concept                             SNOMED code
===========================  ===================================  ==============
``consent_capability``       SNOMED 4231836 Self consent         405627000
``no_mental_health_disorder_status``  SNOMED 432586 Mental disorder    74732009
``no_substance_use_status``  SNOMED 4314941 Recreational drug user  424848002
``no_tobacco_use_status``    SNOMED 4005823 Tobacco user          110483000
``no_concomitant_medication_status``  ``hko:concomitant-medication``   (minted)
===========================  ===================================  ==============

The issue names the concepts by OMOP **concept id**; the mapping row keys the
fact by the vocabulary **code**, so the codes above are what is stored and what
the assertion registry reads.

The four negated fields write the *presence* answer their concept names; the
registry in ``patient_record_service._ASSERTION_FIELDS`` inverts it on read, so
the descriptor and the fact keep one meaning. ``consent_capability`` is a direct
boolean: SNOMED 4231836 says consent is the patient's own, so Yes answers the
question and No says consent is not self-given.

Concomitant medication is minted because no standard concept asserts "takes
concomitant medication" as a Yes/No answer: LOINC 52418-1 carries a medication
name, and a bare Yes cannot be turned into one. That text keeps its own mapping.

The concepts are resolved by natural key ``(vocabulary_id, concept_code)``; on an
instance whose vocabulary is not loaded yet the row keeps the reviewed text and a
NULL concept, which ``load_athena_vocabularies`` /
``manage.py resolve_field_concept_mappings`` fills in later. A row a curator has
already re-pointed to another concept, or rejected, is left alone and logged:
this migration corrects the stale seed, not a local clinical decision.

The three invalid codes stay in the read registry as legacy aliases so a fact an
import wrote under one is still read; no mapping points at them any more.

Nothing here rewrites patient facts. A fact under a legacy code keeps its
answer (the alias reads it) and a fact under a new concept is written by the
editor or by CB's migration. Counts of both are printed, before and after, so an
operator can see what the deploy touched without a second query.
"""
import logging
from datetime import date

from django.db import migrations
from django.db.models import Max

logger = logging.getLogger(__name__)

LOCAL_CONCEPT_ID_MIN = 2_000_000_000

# 2_100_007_902 is reserved for the PD-L1 assay concept (#3125) and
# 2_100_007_903 is the bone-only metastasis concept (#3068).
CONCOMITANT_CONCEPT_ID = 2_100_007_904
CONCOMITANT_CONCEPT_CODE = 'hko:concomitant-medication'
CONCOMITANT_CONCEPT_NAME = 'Takes concomitant medication'
VOCABULARY_ID = 'phrame-observation'

#: Curated, human-entered clinical assertion.
_EHR_TYPE_CONCEPT_ID = 32817

#: Field, reviewed SNOMED code, the seed rows this migration replaces.
#: A row at any other concept is a local curation decision and is left alone.
FIELD_MAPPINGS = {
    'consent_capability': {
        'vocabulary_id': 'SNOMED',
        'concept_code': '405627000',
        'old_seeds': {
            ('SNOMED', '405193005'), ('LOINC', '75985-6'),
            # What dev's 0385 repointed that seed to, before and after 0388.
            ('HK-Observation', 'hko:consent-capability'),
            ('phrame-observation', 'hko:consent-capability'),
        },
        'notes': (
            'SNOMED 405627000 Self consent (#3070). Direct polarity: Yes = consent '
            'is the patient\'s own. Replaces invalid LOINC 75985-6 and the proposed '
            'SNOMED 405193005 Caregiver wellbeing, which describes the caregiver.'
        ),
    },
    'no_mental_health_disorder_status': {
        'vocabulary_id': 'SNOMED',
        'concept_code': '74732009',
        'old_seeds': {('LOINC', '75618-3')},
        'notes': (
            'SNOMED 74732009 Mental disorder (#3070). The fact carries presence; the '
            'record stores the negation. Scope is any disorder, controlled or not.'
        ),
    },
    'no_substance_use_status': {
        'vocabulary_id': 'SNOMED',
        'concept_code': '424848002',
        'old_seeds': {('LOINC', '74204-0')},
        'notes': (
            'SNOMED 424848002 Recreational drug user (#3070). The fact carries '
            'presence; the record stores the negation.'
        ),
    },
    'no_tobacco_use_status': {
        'vocabulary_id': 'SNOMED',
        'concept_code': '110483000',
        'old_seeds': set(),
        'notes': (
            'SNOMED 110483000 Tobacco user (#3070). Current tobacco use, distinct '
            'from the categorical smoking_status (LOINC 72166-2).'
        ),
    },
    'no_concomitant_medication_status': {
        'vocabulary_id': VOCABULARY_ID,
        'concept_code': CONCOMITANT_CONCEPT_CODE,
        'old_seeds': set(),
        'notes': (
            'Local mint (#3070): no standard concept asserts concomitant medication '
            'as a Yes/No answer. The medication names stay under LOINC 52418-1.'
        ),
    },
}

#: The codes this registry used before the decision; counted, never written.
LEGACY_CODES = ('74204-0', '75618-3', '75985-6')


def _mint_concomitant_concept(apps):
    Vocabulary = apps.get_model('omop_core', 'Vocabulary')
    Domain = apps.get_model('omop_core', 'Domain')
    ConceptClass = apps.get_model('omop_core', 'ConceptClass')
    Concept = apps.get_model('omop_core', 'Concept')

    Vocabulary.objects.get_or_create(
        vocabulary_id=VOCABULARY_ID,
        defaults={
            'vocabulary_name': 'HealthKey local observation source concepts',
            'vocabulary_reference': 'https://healthkey.ai',
            'vocabulary_version': '1.0',
            'vocabulary_concept_id': 0,
        },
    )
    Domain.objects.get_or_create(
        domain_id='Observation',
        defaults={'domain_name': 'Observation', 'domain_concept_id': 0},
    )
    ConceptClass.objects.get_or_create(
        concept_class_id='Clinical Observation',
        defaults={
            'concept_class_name': 'Clinical Observation',
            'concept_class_concept_id': 0,
        },
    )

    concept = Concept.objects.filter(
        vocabulary_id=VOCABULARY_ID, concept_code=CONCOMITANT_CONCEPT_CODE,
    ).order_by('concept_id').first()
    if concept is not None:
        if not concept.source:
            Concept.objects.filter(pk=concept.pk).update(source='HealthKey')
        return concept

    concept_id = CONCOMITANT_CONCEPT_ID
    if Concept.objects.filter(concept_id=concept_id).exists():
        # Another concept sits at the id on this instance. Mint above the
        # highest local id; the code is what callers resolve by.
        highest = Concept.objects.aggregate(top=Max('concept_id'))['top'] or 0
        if highest >= 2_147_483_647:
            # concept_id is int4. Do not overflow the deploy; the field stays
            # record-only until the id space is freed.
            return None
        concept_id = max(highest, LOCAL_CONCEPT_ID_MIN) + 1
    return Concept.objects.create(
        concept_id=concept_id,
        vocabulary_id=VOCABULARY_ID,
        concept_code=CONCOMITANT_CONCEPT_CODE,
        concept_name=CONCOMITANT_CONCEPT_NAME,
        domain_id='Observation',
        concept_class_id='Clinical Observation',
        standard_concept=None,
        source='HealthKey',
        valid_start_date=date(1970, 1, 1),
        valid_end_date=date(2099, 12, 31),
        invalid_reason=None,
    )


def _legacy_fact_counts(Observation, Measurement):
    """Rows a legacy code still answers, per table: read-only aliases keep them."""
    return {
        'observation': Observation.objects.filter(
            observation_source_value__in=LEGACY_CODES).count(),
        'measurement': Measurement.objects.filter(
            measurement_source_value__in=LEGACY_CODES).count(),
    }


def _seedable(existing, seeds, target):
    """Whether the stored row is this migration's to correct.

    A rejected row is a curator's decision. A row at a concept this migration
    did not seed is a later clinical decision. A row with a NULL concept is
    this migration's to correct only when its natural key is the reviewed one
    (a re-run) or blank — a curator may have selected a target before that
    vocabulary loaded, and that selection is theirs too.
    """
    if existing is None:
        return True
    if existing.status == 'rejected':
        return False
    current = (existing.vocabulary_id, existing.concept_code)
    if current in seeds:
        return True
    if current == target and existing.provenance == 'migration 0410':
        return True
    return existing.concept_id is None and not existing.concept_code


def seed_lifestyle_mappings(apps, schema_editor):
    # 0240 / 0327 / 0391 / 0402 / 0396 keep their seed out of Django-runner test
    # databases, where a test may create its own row; this one does the same.
    if schema_editor is not None:
        name = str(schema_editor.connection.settings_dict.get('NAME') or '')
        if name.startswith('test_'):
            return

    Concept = apps.get_model('omop_core', 'Concept')
    FieldConceptMapping = apps.get_model('omop_core', 'FieldConceptMapping')
    Observation = apps.get_model('omop_core', 'Observation')
    Measurement = apps.get_model('omop_core', 'Measurement')

    before = _legacy_fact_counts(Observation, Measurement)
    concept = _mint_concomitant_concept(apps)

    written, unresolved, kept = [], [], []
    for field, spec in FIELD_MAPPINGS.items():
        existing = FieldConceptMapping.objects.filter(field_name=field).first()
        target_key = (spec['vocabulary_id'], spec['concept_code'])
        if not _seedable(existing, spec['old_seeds'], target_key):
            kept.append(f'{field} ({existing.vocabulary_id} {existing.concept_code}, '
                        f'{existing.status})')
            continue
        # The approved source key is unique per table: another field already
        # writing under it is a conflict to report, not a row to collide with.
        from django.db.models import Q
        owner = (FieldConceptMapping.objects
                 .filter(omop_table__iexact='observation', status='approved',
                         source_value=spec['concept_code'])
                 .exclude(field_name=field).values_list('field_name', flat=True).first())
        if owner is None:
            # A blank source_value means the descriptor uses the concept's own
            # code (the FK), which can be set while the text column is blank.
            owner = (FieldConceptMapping.objects
                     .filter(Q(source_value='') & (
                         Q(concept_code=spec['concept_code'])
                         | Q(concept__concept_code=spec['concept_code'])),
                         omop_table__iexact='observation', status='approved')
                     .exclude(field_name=field)
                     .values_list('field_name', flat=True).first())
        if owner is not None:
            kept.append(f'{field} (source {spec["concept_code"]} already approved for '
                        f'{owner})')
            continue

        if field == 'no_concomitant_medication_status' and concept is None:
            unresolved.append(f'{field} (minted concept could not be created)')
            continue
        target = concept if field == 'no_concomitant_medication_status' else (
            Concept.objects.filter(
                vocabulary_id=spec['vocabulary_id'],
                concept_code=spec['concept_code'],
            ).order_by('concept_id').first()
        )
        defaults = dict(
            concept=target,
            vocabulary_id=spec['vocabulary_id'],
            concept_code=spec['concept_code'],
            omop_table='observation',
            # The key the fact is stored and found by: the vocabulary code. A
            # row whose concept has not loaded yet keeps it, and
            # resolve_field_concept_mappings fills the FK in later.
            source_value=spec['concept_code'],
            value_kind='boolean',
            type_concept_id=_EHR_TYPE_CONCEPT_ID,
            status='approved',
            unit='',
            value_vocabulary='',
            multiple=False,
            provenance='migration 0410',
            reviewer=None,
            reviewed_at=None,
            notes=spec['notes'],
        )
        if existing is None:
            FieldConceptMapping.objects.create(field_name=field, **defaults)
        else:
            for name, value in defaults.items():
                setattr(existing, name, value)
            existing.save()
        written.append(field)
        if target is None:
            unresolved.append(f'{field} ({spec["vocabulary_id"]} {spec["concept_code"]})')

    after = _legacy_fact_counts(Observation, Measurement)
    print(
        '  [0410] lifestyle mappings written '
        f'{len(written)}: {", ".join(written) or "none"}'
    )
    if unresolved:
        print(
            '  [0410] concept not loaded yet, row kept for '
            'resolve_field_concept_mappings: ' + ', '.join(unresolved)
        )
    if kept:
        print(
            '  [0410] kept a local curation decision, not overwritten: '
            + ', '.join(kept)
        )
    print(
        '  [0410] legacy-coded facts read through the aliases '
        f'observation {before["observation"]}->{after["observation"]}, '
        f'measurement {before["measurement"]}->{after["measurement"]}'
    )


class Migration(migrations.Migration):

    dependencies = [('omop_core', '0409_merge_distant_metastasis_and_cyclophosphamide')]

    operations = [
        # The concept and mappings stay on rollback: deleting them would leave
        # stored patient facts pointing at a concept that no longer exists, and
        # a rollback of the code would restore the invalid LOINC recipes.
        migrations.RunPython(seed_lifestyle_mappings, migrations.RunPython.noop),
    ]
