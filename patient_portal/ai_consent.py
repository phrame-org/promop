"""A patient's permission for the AI-written Wearables notes and workout tips.

Both features send figures from the patient's record to Anthropic
(``omop_core.services.wearable_section_summary`` and ``workout_insights``),
so both are off until the patient turns them on. The answer is an ordinary
consent v2 purpose, ``ai_insights`` (``patient_portal.consent``): append-only
history, the ledger, the member's export and staff withdrawal all apply.

The purpose and its first text are created the first time somebody grants it,
so a deployment needs no data load, and until then nobody has granted it. A
deployment may reword the text (a new version) or switch the feature off for
everyone by making the purpose inactive.
"""
from django.db import transaction
from django.utils import timezone

from omop_core.services import wearable_section_summary
from patient_portal import consent as consent_service
from patient_portal.models import ConsentEvent, ConsentPurpose, ConsentText

PURPOSE_KEY = 'ai_insights'

TEXT = {
    'title': 'AI-written notes about your wearable and workout data',
    'summary': (
        'Allow figures from your wearable devices and workouts to be sent to Anthropic, an '
        'AI company, so that its Claude model can write notes and tips for you.'
    ),
    'body': (
        'When this is on, the following is sent to Anthropic: your 30-day wearable figures '
        '(activity, sleep, body measures including weight, heart, blood pressure, breathing '
        'and walking), the figures of your most recent days, and your recorded workouts '
        '(activity type, how long, distance, energy, heart rate, part of the day and how many '
        'days ago). Your name, contact details, date of birth, diagnoses, device names, '
        'calendar dates and workout titles are not sent. It is off unless you turn it on, and '
        'you can turn it off at any time: nothing more is then sent and the notes are no '
        'longer shown. The notes are written by AI and are not medical advice.'
    ),
}


def available() -> bool:
    """Whether this deployment can write the notes at all."""
    return (wearable_section_summary.configured()
            and not ConsentPurpose.objects.filter(key=PURPOSE_KEY, is_active=False).exists())


def granted(person) -> bool:
    return consent_service.has_consent(person, PURPOSE_KEY)


def state(person) -> dict:
    return {'available': available(), 'granted': granted(person)}


def _purpose() -> ConsentPurpose:
    purpose, _ = ConsentPurpose.objects.get_or_create(
        key=PURPOSE_KEY, defaults={'kind': ConsentPurpose.PERMISSION, 'answers': ConsentPurpose.YES_NO})
    if consent_service.current_version(purpose.texts.all()) is None:
        ConsentText.objects.get_or_create(
            purpose=purpose, version='1.0', language='en',
            defaults={**TEXT, 'published_at': timezone.now()})
    return purpose


def set_granted(person, grant: bool, *, recorded_by=None) -> None:
    """Record the patient's own yes or no. Repeating the standing answer writes nothing.

    Raises ``ValidationError`` when it cannot be recorded (an account with no
    email address, or a grant of a purpose the deployment switched off).
    """
    with transaction.atomic():
        # Re-entrant with record_consent's own lock: two devices answering at
        # once record one change each, never a withdrawal of nothing.
        consent_service._lock_answers_of(person)
        purpose = _purpose() if grant else ConsentPurpose.objects.filter(key=PURPOSE_KEY).first()
        if purpose is None:
            return
        latest = consent_service.latest_events(person).get(purpose.id)
        standing = latest is not None and latest.decision == ConsentEvent.GRANTED
        if standing == grant:
            return
        consent_service.record_consent(
            person, purpose,
            ConsentEvent.GRANTED if grant else ConsentEvent.WITHDRAWN,
            version=consent_service.current_version(purpose.texts.all()),
            recorded_by=recorded_by,
            # An inactive purpose refuses a member's answer; taking permission
            # away must work even then.
            source=ConsentEvent.MEMBER if grant or purpose.is_active else ConsentEvent.SYSTEM,
        )
