"""Deliberate answers, separate from full-form autosave (#1988).

The write is a service, not only an endpoint: an embedding host (the CancerBot
migration) records the same answer without a request, and the endpoint is the
transport in front of it. Both go through ``store_answer``, so the guard that
keeps "no conditions" and recorded categories from contradicting each other
lives in one place.
"""
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response

from omop_core.models import (
    PatientRecord, PreExistingConditionCategory, PreexistingConditionsAttestation, RecordRevision,
)
from omop_core.services.pre_existing_conditions import (
    REMOVED_CATEGORY_CODES, condition_categories,
)

#: "the caller has no opinion", distinct from ``expected=False``/``[]``.
_UNSET = object()


class AnswerChanged(Exception):
    """The record moved since the client read it; the endpoint answers 409."""


def _is_string_list(value):
    """A stored category list, not a legacy object or a list holding non-strings."""
    return value is None or (isinstance(value, list)
                             and all(isinstance(item, str) for item in value))


def _known_categories(codes):
    known = set(PreExistingConditionCategory.objects.filter(
        code__in=codes).values_list('code', flat=True))
    if set(codes) - known:
        raise serializers.ValidationError({'categories': 'Select known category codes.'})
    if set(codes) & REMOVED_CATEGORY_CODES:
        raise serializers.ValidationError({
            'categories': 'These categories are no longer offered.'})


ACTIONS = ('confirm_none', 'set_none', 'withdraw', 'set_categories')


class AnswerSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=ACTIONS)
    expected_flag = serializers.BooleanField(allow_null=True)
    expected_categories = serializers.JSONField(allow_null=True)
    categories = serializers.ListField(child=serializers.CharField(), required=False)

    def validate(self, data):
        if data['action'] == 'set_categories':
            if 'categories' not in data:
                raise serializers.ValidationError({'categories': 'This field is required.'})
            _known_categories(data['categories'])
        elif 'categories' in data:
            raise serializers.ValidationError({'categories': 'Only allowed with set_categories.'})
        return data


def write_revisions(record, previous, request):
    """Host-neutral audit history; the caller has already authorized the write."""
    RecordRevision.objects.bulk_create([
        RecordRevision(
            patient_record=record, field=field,
            old_value=str(old), new_value=str(getattr(record, field)),
            changed_by=str(request.user.pk),
        )
        for field, old in previous.items() if old != getattr(record, field)
    ])


def store_answer(record, *, action, source, categories=None, changed_by='system',
                 expected_flag=_UNSET, expected_categories=_UNSET,
                 on_applied=None):
    """Store one deliberate pre-existing-conditions answer.

    ``action`` is the API's vocabulary: ``set_categories`` records the codes,
    ``set_none``/``confirm_none`` record the blanket answer, ``withdraw``
    clears it. ``expected_flag``/``expected_categories`` enable the client
    compare-and-set; omit them for a server-initiated write.

    ``on_applied(record, previous)`` runs inside the transaction (the endpoint
    passes its request-scoped revision writer); without it the revision rows
    are written with ``changed_by``.

    Raises ``AnswerChanged`` when the compare-and-set fails and
    ``serializers.ValidationError`` for an answer the writer must refuse.
    """
    if action not in ACTIONS:
        raise serializers.ValidationError({'action': f'Unknown action {action!r}.'})
    if action == 'set_categories':
        if categories is None:
            raise serializers.ValidationError({'categories': 'This field is required.'})
        if (not isinstance(categories, (list, tuple))
                or not all(isinstance(code, str) for code in categories)):
            raise serializers.ValidationError({
                'categories': 'A list of category codes is required.'})
        _known_categories(categories)
    elif categories is not None:
        raise serializers.ValidationError({'categories': 'Only allowed with set_categories.'})

    if on_applied is None:
        def on_applied(applied, previous):
            from omop_core.services.patient_record_revisions import write_record_revisions
            write_record_revisions(applied, previous, changed_by=changed_by)

    with transaction.atomic():
        record = PatientRecord.objects.select_for_update().get(pk=record.pk)
        # Each supplied expectation is compared on its own: a host that read one
        # column must not have the other compared against "unset".
        if expected_flag is not _UNSET and record.no_pre_existing_conditions != expected_flag:
            raise AnswerChanged()
        if (expected_categories is not _UNSET
                and record.preexisting_conditions != expected_categories):
            raise AnswerChanged()
        previous = {
            'no_pre_existing_conditions': record.no_pre_existing_conditions,
            'preexisting_conditions': record.preexisting_conditions,
        }
        if action in ('confirm_none', 'set_none'):
            # `confirm_none` reaffirms a stored answer and refuses to overwrite
            # recorded categories; `set_none` is the one-step "I have none"
            # that clears them, which the simplified editor sends (#2719).
            if action == 'confirm_none':
                # Malformed source data must not be silently interpreted as empty.
                if (record.preexisting_conditions not in (None, [])
                        or condition_categories(record.preexisting_conditions)):
                    raise serializers.ValidationError({
                        'categories': 'Remove recorded categories before confirming none.',
                    })
            else:
                # "No conditions" replaces the whole answer, but malformed
                # evidence (an object, a list holding null) must be reviewed,
                # not silently attested over. Unknown category codes are a
                # string list and are visible in the editor, so they may be
                # replaced by the deliberate answer.
                if not _is_string_list(record.preexisting_conditions):
                    raise serializers.ValidationError({
                        'categories': 'The recorded categories need review before replacing them.',
                    })
                record.preexisting_conditions = []
            record.no_pre_existing_conditions = True
            PreexistingConditionsAttestation.objects.update_or_create(
                person_id=record.person_id,
                defaults={'confirmed_at': timezone.now(), 'source': source},
            )
        else:
            record.no_pre_existing_conditions = None
            if action == 'set_categories':
                record.preexisting_conditions = list(dict.fromkeys(categories))
            PreexistingConditionsAttestation.objects.filter(person_id=record.person_id).delete()
        # No formula or OMOP inference: these are explicitly authored categories.
        record.save(update_fields=['no_pre_existing_conditions', 'preexisting_conditions', 'updated_at'])
        on_applied(record, previous)
    return record


def write_answer(request, record, *, source, revision_writer=write_revisions):
    serializer = AnswerSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    try:
        record = store_answer(
            record,
            action=data['action'],
            categories=data.get('categories'),
            source=source,
            changed_by=str(getattr(request.user, 'pk', None) or 'system'),
            expected_flag=data['expected_flag'],
            expected_categories=data['expected_categories'],
            on_applied=lambda applied, previous: revision_writer(applied, previous, request),
        )
    except AnswerChanged:
        return Response({'detail': 'The answer changed. Reload before confirming.'}, status=409)
    return Response({
        'no_pre_existing_conditions': record.no_pre_existing_conditions,
        'preexisting_conditions': record.preexisting_conditions,
    })
