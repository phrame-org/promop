"""Explicit confirmations of the two derived negative states (#5666, #2493).

`no_active_infection_status` and `no_other_active_malignancies` are answered
through this endpoint with a snapshot. The attestation and the source facts
are both kept for audit. While they agree the confirmation wins; while a
recorded source fact contradicts the attestation, the answer is marked
conflicted and its derived value is unknown (None), so the negative cannot
confirm eligibility. Either correcting the source fact or withdrawing the
confirmation resolves the conflict, whichever assertion arrived first.
"""
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response

from omop_core.models import ExplicitNegativeAnswer, PatientRecord
from omop_core.services.explicit_negative_answers import (
    FIELDS,
    attested_value,
    conflict_detail,
    contradicts_source,
    derived_value,
    source_value,
)


class NegativeAnswerSerializer(serializers.Serializer):
    field = serializers.ChoiceField(choices=sorted(FIELDS))
    action = serializers.ChoiceField(choices=['confirm_negative', 'withdraw'])
    expected_value = serializers.BooleanField(allow_null=True)
    expected_source = serializers.JSONField(allow_null=True)


def write_revisions(record, previous, request):
    from omop_core.models import RecordRevision
    RecordRevision.objects.bulk_create([
        RecordRevision(
            patient_record=record, field=field,
            old_value=str(old), new_value=str(getattr(record, field)),
            changed_by=str(request.user.pk),
        )
        for field, old in previous.items() if old != getattr(record, field)
    ])


def write_answer(request, record, *, source, revision_writer=write_revisions):
    serializer = NegativeAnswerSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    field = data['field']
    with transaction.atomic():
        record = PatientRecord.objects.select_for_update().get(pk=record.pk)
        attestation = (
            ExplicitNegativeAnswer.objects.select_for_update()
            .filter(person_id=record.person_id, field=field)
            .first()
        )
        attested = attestation is not None and attestation.answer
        # Mirror the snapshot's effective value for an existing attestation: a
        # stale pre-migration conflict row may still store True while the
        # snapshot already reports unknown (None).
        current_value = attested_value(record, field) if attested else getattr(record, field)
        if (current_value != data['expected_value']
                or source_value(record, field) != data['expected_source']):
            return Response(
                {'detail': 'The answer or its source changed. Reload before confirming.'},
                status=409,
            )
        previous = {field: getattr(record, field)}
        if data['action'] == 'confirm_negative':
            # A repeated confirmation keeps the original provenance and moment;
            # only a new or non-confirming row gets this caller's source.
            if not attested:
                now = timezone.now()
                if attestation is None:
                    ExplicitNegativeAnswer.objects.create(
                        person_id=record.person_id, field=field, answer=True,
                        confirmed_at=now, source=source,
                    )
                else:
                    attestation.answer = True
                    attestation.confirmed_at = now
                    attestation.source = source
                    attestation.save(update_fields=['answer', 'confirmed_at', 'source'])
            # Both assertions stay recorded. A contradicting source fact keeps
            # the attestation but leaves the derived answer unknown (None), so
            # the negative cannot confirm eligibility until reconciliation.
            setattr(record, field, attested_value(record, field))
            conflicted = contradicts_source(field, source_value(record, field))
            detail = conflict_detail(record, field) if conflicted else None
        else:
            # Back to the source fact rather than a stale explicit value.
            setattr(record, field, derived_value(record, field))
            if attestation is not None:
                attestation.delete()
            conflicted = False
            detail = None
        record.save(update_fields=[field, 'updated_at'])
        revision_writer(record, previous, request)
    return Response({
        'field': field,
        'value': getattr(record, field),
        'confirmed': data['action'] == 'confirm_negative',
        'conflicted': conflicted,
        'conflict_detail': detail,
        'source': source_value(record, field),
    })
