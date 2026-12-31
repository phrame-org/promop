"""``/api/v1/ai-consent/``: the signed-in patient's own permission for the
AI-written notes (``patient_portal.ai_consent``). The phone's route is
``open_wearables.ai_consent_state``.

``GET`` and ``POST {"granted": bool}`` both answer ``{"available", "granted"}``.
Only the patient, signed in: not a service credential, a token delegated to an
application, or anybody looking at somebody else's record.
"""
from django.core.exceptions import ValidationError
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from patient_portal import ai_consent
from patient_portal.consent import RECORD_OFF, record_permitted
from patient_portal.models import PatientUser

from .permissions import is_interactive_session


def _answer(data, code=status.HTTP_200_OK):
    response = Response(data, status=code)
    response['Cache-Control'] = 'no-store'
    return response


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def own_ai_consent(request):
    link = (PatientUser.objects.filter(identity=request.user, is_active=True)
            .select_related('person').first()
            if is_interactive_session(request) else None)
    if link is None:
        return _answer({'detail': 'Only for a patient signed in to their own record.'},
                       status.HTTP_403_FORBIDDEN)
    person = link.person
    if request.method == 'POST':
        grant = request.data.get('granted') if isinstance(request.data, dict) else None
        if not isinstance(grant, bool):
            return _answer({'granted': 'granted must be true or false.'}, status.HTTP_400_BAD_REQUEST)
        if grant and not record_permitted(person):
            return _answer({'detail': RECORD_OFF}, status.HTTP_403_FORBIDDEN)
        try:
            ai_consent.set_granted(person, grant, recorded_by=request.user)
        except ValidationError as e:
            return _answer({'detail': e.messages[0]}, status.HTTP_400_BAD_REQUEST)
    return _answer(ai_consent.state(person))
