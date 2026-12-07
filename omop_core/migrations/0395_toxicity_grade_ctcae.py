"""Point treatment-related toxicity grade at the CTCAE grade finding (#3104).

The field's mapping named SNOMED 246112005 "Severity" (OMOP 4077563): an
Observation and valid, but non-standard, and an attribute that does not say
what the number is a severity of. The SME review behind CancerBot #5927 and
PROMOP #3104 settled on SNOMED 446401000124104 / OMOP 763789, "National Cancer
Institute common terminology criteria for adverse event grade finding": the
parent of the CTCAE grades 1-5, an Observation, standard and valid. The
answers stay the numeric grades 0-4 in ``value_as_number``; whether they mean
the highest historical grade or the current unresolved one is CancerBot #6126,
not this mapping.

Only a **proposed** mapping is re-pointed. An approved mapping is an active
write recipe whose projected answers and clears are keyed to the old concept;
changing it here would orphan acknowledged answers on the next refresh, so it
is left for a curator who can review that transition. A rejected row is a
decision too. The row keeps its status, review evidence and source key style;
a blank ``value_kind`` becomes ``number``, the shape the answers have always
had.

Stored clinical facts are not rewritten. A row at the old pair cannot be
proven to be this field's — a hospital's patient-reported "Severity"
observation has the same concept, source value and type — so no fact is
relabelled and none is read as toxicity by this change.

When the vocabulary does not carry the new concept yet, the pair is written as
text with no concept and ``resolve_field_concept_mappings`` points the row at
it once a load brings it, exactly as 0240's seed does.

Reversing would relabel CTCAE answers as bare "Severity" and change their
meaning, so there is no reverse.

Historical models and this file's own constants only (#2440).
"""
import logging

from django.db import migrations
from django.db.models import Q

logger = logging.getLogger(__name__)

FIELD = 'toxicity_grade'
VOCABULARY = 'SNOMED'
DOMAIN = 'Observation'
OLD_CONCEPT_ID = 4077563
OLD_CODE = '246112005'
NEW_CONCEPT_ID = 763789
NEW_CODE = '446401000124104'


def _names_the_old_choice(mapping):
    """Whether both identifiers the row carries agree on "Severity".

    A partial update can leave the text pair and the foreign key disagreeing;
    that is a curator's row to resolve, not this migration's to overwrite. A
    missing identifier tells nothing and takes the other one's answer.
    """
    code_is_old = mapping.concept_code == OLD_CODE and mapping.vocabulary_id == VOCABULARY
    concept_is_old = mapping.concept_id == OLD_CONCEPT_ID
    if mapping.concept_id is None:
        return code_is_old
    if concept_is_old:
        return not mapping.concept_code or code_is_old
    return False


def repair(apps, schema_editor):
    alias = schema_editor.connection.alias
    Mapping = apps.get_model('omop_core', 'FieldConceptMapping')
    Concept = apps.get_model('omop_core', 'Concept')

    # The lock keeps a curator's approval, or a re-code, from landing between
    # the decision below and the update.
    mapping = (
        Mapping.objects.using(alias).select_for_update()
        .filter(field_name=FIELD).first()
    )
    if mapping is None:
        return
    if mapping.status != 'proposed':
        # An active or rejected mapping is a decision this step must not
        # rewrite; an approved one still keys its facts to the old concept.
        logger.info(
            '%s: mapping is %s; left on its recorded concept for curator review',
            FIELD, mapping.status,
        )
        return
    if not _names_the_old_choice(mapping):
        logger.info(
            '%s: mapping identifiers disagree or name another concept; left for review',
            FIELD,
        )
        return
    # Only a machine proposal is this step's to rewrite. A curator's own
    # proposal (or a row a previous approval left behind) keeps its author.
    if mapping.provenance and mapping.provenance != 'system_generated' \
            and not mapping.provenance.startswith('suggest'):
        logger.info(
            '%s: proposal provenance is %r; left for its author to re-point',
            FIELD, mapping.provenance,
        )
        return

    concept = Concept.objects.using(alias).filter(
        vocabulary_id=VOCABULARY,
        concept_code=NEW_CODE,
        domain_id=DOMAIN,
        standard_concept='S',
    ).filter(Q(invalid_reason__isnull=True) | Q(invalid_reason='')).first()

    source_value = mapping.source_value
    if source_value == OLD_CODE:
        source_value = NEW_CODE

    # ``update()`` rather than ``save()``: this changes the proposal's text,
    # not its review decision, and must not fire any approval side effect.
    Mapping.objects.using(alias).filter(pk=mapping.pk).update(
        vocabulary_id=VOCABULARY,
        concept_code=NEW_CODE,
        concept_id=concept.concept_id if concept is not None else None,
        source_value=source_value,
        value_kind=mapping.value_kind or 'number',
    )
    if concept is None:
        logger.info(
            '%s: concept %s %s is not loaded; the mapping resolves with the '
            'vocabulary when it arrives',
            FIELD, VOCABULARY, NEW_CODE,
        )


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0393_bone_lesion_presence_3076'),
    ]

    operations = [
        migrations.RunPython(repair, migrations.RunPython.noop),
    ]
