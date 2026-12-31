"""The therapy-line write payload, packaged so a host can serve the editor.

Moved out of ``patient_portal``: the validation is clinical, not a property of the
in-place product, and an embedder that mounts the editor needs exactly it. The
in-place serializer imports these names, so both surfaces validate identically.
"""
from rest_framework import serializers
from django.utils import timezone

from omop_core.models import Observation, PatientRecord, Person
from omop_core.services.treatment_catalog import outcomes_for_disease


def outcome_aliases(disease: str | None) -> dict[str, str]:
    """Map each outcome code, value and label of the disease catalog to its value."""
    return {
        key: item['value'] for item in outcomes_for_disease(disease)
        for key in (item['code'], item['value'], item['label'])
    }


def _outcome_disease(attrs, record, context):
    """The cancer whose outcome catalog validates this therapy line.

    A new line names its cancer in ``disease`` or defaults to the patient's
    primary cancer. An existing line keeps the cancer of its Disease Episode,
    which is also what the writer uses when editing that line; the primary
    record may have changed since the line was filed, and a stale parent follows
    the reader's primary-cancer fallback.
    """
    episode = context.get('episode') if context else None
    if episode is not None:
        if episode.episode_parent_id:
            from omop_core.services.disease_episodes import primary_disease_ids, slug_of
            from omop_oncology.models import Episode

            parent = Episode.objects.filter(
                episode_id=episode.episode_parent_id,
            ).only('episode_source_value').first()
            slug = slug_of(parent) if parent is not None else ''
            if slug:
                if parent.episode_id in primary_disease_ids(episode.person):
                    return record.disease if record is not None else ''
                return slug
        return record.disease if record is not None else ''
    return attrs.get('disease') or (record.disease if record is not None else '')


def _target_episode(person, attrs, context):
    """The existing line this payload names, without creating any Episode."""
    episode = context.get('episode') if context else None
    if episode is not None:
        return episode
    from omop_core.services import disease_episodes
    from omop_core.services.episode_service import _find_line

    line_number = attrs.get('line_number')
    disease = attrs.get('disease')
    if not disease:
        return _find_line(person, line_number, None, True)
    slug = disease_episodes.disease_slug(disease)
    if not slug:
        return None
    primary_slug = disease_episodes.primary_disease_slug(person)
    if disease_episodes.disease_key(slug) == disease_episodes.disease_key(primary_slug):
        parent = disease_episodes.find_disease_episode(person, slug)
        return _find_line(person, line_number, parent, True)
    if disease_episodes.disease_key(slug) not in disease_episodes.disease_keys_on_record(person):
        return None
    parent = disease_episodes.find_disease_episode(person, slug)
    if parent is None:
        return None
    return _find_line(person, line_number, parent, False)


def _has_legacy_outcome(person, attrs, context, value):
    """Whether ``value`` is this line's own stored outcome from before catalogs."""
    episode = _target_episode(person, attrs, context)
    if episode is None:
        return False
    from omop_core.services.episode_service import _line_observations, _line_parent

    _, is_primary = _line_parent(person, None, episode)
    rows = _line_observations(
        person, f"LOT-{attrs['line_number']}-outcome", episode, is_primary)
    return rows.filter(value_as_string=value, is_erroneous=False).exists()


class TherapyLineDrugSerializer(serializers.Serializer):
    """One drug given in a line, named by concept."""

    # Existing administrations are addressed by their own row, so repeated doses
    # of one drug survive a save (#1926).
    drug_exposure_id = serializers.IntegerField(required=False, min_value=1)
    maintenance = serializers.BooleanField(required=False)
    concept_id = serializers.IntegerField(min_value=1)
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False, allow_null=True)
    source_value = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=50,
    )

    def validate_start_date(self, value):
        if value > timezone.localdate():
            raise serializers.ValidationError(
                'A future drug administration is planned, not received treatment.')
        return value


class TherapyLineWriteSerializer(serializers.Serializer):
    """A line of therapy as a clinician describes it.

    Deliberately not a ModelSerializer: a line of therapy is not a row. It is a
    set of DrugExposures grouped by an Episode through EpisodeEvent, and the
    therapy fields on ``PatientRecord`` are inferred back out of that grouping.
    This is the vocabulary of the clinic -- which line, which drugs, which dates
    -- and the service turns it into the CDM shape.
    """

    person = serializers.PrimaryKeyRelatedField(queryset=Person.objects.all())
    line_number = serializers.IntegerField(min_value=1)
    start_date = serializers.DateField(required=False, allow_null=True)
    end_date = serializers.DateField(required=False, allow_null=True)
    drugs = TherapyLineDrugSerializer(many=True, required=False)
    #: The line happened; which drugs were given is not known. Distinct from an
    #: omitted ``drugs`` (leave composition alone) and from an explicit empty list
    #: (the line's composition is being cleared). Only a caller that says so can
    #: create a line with no composition (#1924).
    composition_unknown = serializers.BooleanField(required=False, default=False)
    regimen_concept_id = serializers.IntegerField(required=False, allow_null=True)
    outcome = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    mrd_status = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=10)
    intent = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=50)
    discontinuation_reason = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=60)
    source_value = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=50)
    # The cancer this line treats, as a disease name or slug. Omitted, the line
    # is the patient's primary cancer's (every client before #1739).
    disease = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=100)
    progression_date = serializers.DateField(required=False, allow_null=True)

    def validate_start_date(self, value):
        if value and value > timezone.localdate():
            raise serializers.ValidationError('start_date cannot be in the future.')
        return value

    def validate_progression_date(self, value):
        if value and value > timezone.localdate():
            raise serializers.ValidationError('progression_date cannot be in the future.')
        return value

    def validate(self, attrs):
        start, end = attrs.get('start_date'), attrs.get('end_date')
        if start and end and end < start:
            raise serializers.ValidationError(
                {'end_date': 'end_date cannot precede start_date.'})
        prog = attrs.get('progression_date')
        if prog and start and prog < start:
            raise serializers.ValidationError(
                {'progression_date': 'progression_date cannot precede start_date.'})
        # A line with neither drugs nor a named regimen asserts only that a line
        # happened. That is a real clinical statement (#1924) but it must be
        # deliberate: without the flag, an accidental empty payload is still
        # refused rather than recorded as unknown composition.
        if (not self.partial and not attrs.get('drugs')
                and not attrs.get('regimen_concept_id')
                and not attrs.get('composition_unknown')):
            raise serializers.ValidationError(
                'Provide at least one drug, a regimen_concept_id naming the '
                'regimen, or composition_unknown=true to record the line alone.',
            )
        if attrs.get('outcome'):
            from omop_core.services.mrd_status import (
                MRD_OUTCOME_RETIRED, retired_mrd_outcome_error,
            )
            record = PatientRecord.objects.filter(person=attrs['person']).first()
            if 'disease' in self.context:
                disease = self.context['disease']
            else:
                disease = _outcome_disease(attrs, record, self.context)
            aliases = outcome_aliases(disease)
            value = attrs['outcome']
            legacy_echo = _has_legacy_outcome(
                attrs['person'], attrs, self.context, value)
            retired_error = (None if legacy_echo
                             else retired_mrd_outcome_error(value))
            if retired_error is not None:
                raise serializers.ValidationError({'outcome': retired_error})
            if legacy_echo and value not in aliases:
                # An unchanged legacy outcome is a safe echo, not a write: keep
                # the existing fact untouched and let other fields save.
                attrs.pop('outcome', None)
            elif value not in aliases:
                raise serializers.ValidationError(
                    {'outcome': 'Select an outcome for this disease.'})
            else:
                attrs['outcome'] = aliases[value]
        if 'mrd_status' in attrs and attrs['mrd_status'] not in (None, ''):
            from omop_core.services.mrd_status import MRD_STATUS_INVALID, mrd_status_error
            error = mrd_status_error(attrs['mrd_status'])
            if error:
                raise serializers.ValidationError({'mrd_status': MRD_STATUS_INVALID})
        return attrs
