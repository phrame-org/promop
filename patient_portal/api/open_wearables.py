"""Routes a phone app built on the Open Wearables SDK talks to (#2810).

There is no Open Wearables server. The SDK is given a host and posts to fixed
paths under ``{host}/api/v1/``; these views answer at those paths, so the
app's host is this deployment. Rules and the protocol:
``omop_core/services/open_wearables.py``.

Two audiences:

* **The patient, signed in to this site** (``connection``, ``invitation_code``):
  makes a short code on the Wearables tab, sees what is connected, disconnects.
* **The phone** (everything else): redeems the code for tokens, then syncs
  with a bearer token. These views read no session and set no cookie; a phone
  is known by its token alone, and a token names one connection, so what a
  phone sends can only reach the record of the patient who made its code.

What a sync stores goes through the wearable writer the file uploads use
(``PatientRecordViewSet._write_wearable_samples``), so the rows, the units and
the upload history are the ``export.zip`` upload's.
"""
import json
import logging
import uuid
from datetime import date, datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle, UserRateThrottle

from omop_core.models import (
    OpenWearablesConnection, OpenWearablesDevice, Person,
)
from omop_core.services import open_wearables, workouts
from patient_portal.consent import RECORD_OFF, record_permitted

from .garmin_oauth import _derive, _fold_history
from .mapping_votes import client_address
from .permissions import is_interactive_session

logger = logging.getLogger(__name__)

NOT_FOUND = 'Invitation code not found or expired.'
# What a phone is told when its credential does not work (a message, not a
# credential; named so that the credential scan does not take it for one).
NOT_SIGNED_IN = 'Invalid or expired token.'
BEARER = 'bearer'
WRONG_USER = 'Token does not match user_id.'
UNKNOWN_PROVIDER = 'Unknown provider. Expected one of: apple, health_connect, samsung.'
#: Changed batches inside this many seconds share one derivation. A first
#: export is thousands of batches, and each derivation rebuilds the record.
DERIVE_QUIET_SECONDS = 60
#: The derivation runs this long after the first of them: past the window, so
#: a batch that found one already due has committed by then.
DERIVE_AFTER_SECONDS = 75
#: A small body: a code or a refresh token.
MAX_CREDENTIAL_BYTES = 4096


# ── Limits ──────────────────────────────────────────────────────────────────

class OpenWearablesPatientThrottle(UserRateThrottle):
    """Making codes and disconnecting, per signed-in user. Reading the status
    is what the Wearables tab does every time it opens, so it is not counted."""
    scope = 'open_wearables_patient'
    rate = '30/hour'

    def allow_request(self, request, view):
        return request.method == 'GET' or super().allow_request(request, view)


class _FailureThrottle(SimpleRateThrottle):
    """Requests that carried no working credential, per client address as
    the deployment's proxies report it (``mapping_votes.client_address``).

    Only failures are counted, after the credential has been looked up. A
    working code or token is never refused here: where the address is a
    shared one (``MAPPING_VOTE_PROXY_HOPS`` left at 0 behind a proxy puts
    every client in one bucket), a stranger posting junk would otherwise
    stop every patient connecting a phone and every phone refreshing. What
    it bounds is the cost of junk, not guessing: 32^8 codes that live fifteen
    minutes are not found by trying.
    """

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': client_address(request)}


class RedeemFailureThrottle(_FailureThrottle):
    scope = 'open_wearables_redeem'
    rate = '60/hour'


class RefreshFailureThrottle(_FailureThrottle):
    scope = 'open_wearables_refresh'
    rate = '120/hour'


class ConnectionThrottle(SimpleRateThrottle):
    """One patient's phones together, whatever addresses they sync from. Per
    connection, not per phone: a patient can sign in several, and each would
    otherwise bring a budget of its own."""
    scope = 'open_wearables_connection'
    rate = '1200/hour'

    def __init__(self, connection_id):
        self.connection_id = connection_id
        super().__init__()

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.connection_id}


def _json(data, status_code=200):
    response = JsonResponse(data, status=status_code)
    response['Cache-Control'] = 'no-store'
    # The answer is the whole story: Django's request log would otherwise
    # record every refused token as a warning with the path.
    response._has_been_logged = True
    return response


def _limited(throttle, request):
    """The 429 for a caller over ``throttle``'s rate, or None."""
    if throttle.allow_request(request, None):
        return None
    response = _json({'detail': 'Too many requests. Try again later.'}, 429)
    wait = throttle.wait()
    if wait:
        response['Retry-After'] = str(int(wait) + 1)
    return response


def _off():
    return HttpResponse(status=404)


# ── The patient ─────────────────────────────────────────────────────────────

def _own_person(request):
    """The signed-in patient's person, or the Response that refuses."""
    from patient_portal.models import PatientUser

    if not is_interactive_session(request):
        return None, Response({'error': 'Connecting a phone is for a signed-in patient.'},
                              status=status.HTTP_403_FORBIDDEN)
    try:
        return PatientUser.objects.get(identity=request.user).person, None
    except PatientUser.DoesNotExist:
        return None, Response({'error': 'No patient record linked to your account'},
                              status=status.HTTP_403_FORBIDDEN)


def _host():
    return (settings.APP_BASE_URL or '').rstrip('/')


def _describe(connection):
    now = timezone.now()
    live = list(connection.devices.filter(expires_at__gt=now).values_list('created_at', flat=True)
                ) if connection else []
    pending = bool(connection and connection.code_hash
                   and connection.code_expires_at and connection.code_expires_at > now)
    return {
        'enabled': open_wearables.enabled(),
        'connected': bool(live),
        'devices': len(live),
        'code_pending': pending,
        # Which code is pending, without the code: a panel showing one that a
        # newer one replaced can tell. And when a phone last joined: the count
        # alone does not move when the newest phone displaces the oldest.
        'code_expires_at': connection.code_expires_at.isoformat() if pending else None,
        'last_connected_at': max(live).isoformat() if live else None,
        'last_sync_at': (connection.last_sync_at.isoformat()
                         if connection and connection.last_sync_at else None),
        'providers': sorted((connection.synced_until or {}).keys()) if connection else [],
        # What the patient types into the app as the server address.
        'host': _host(),
    }


@api_view(['GET', 'DELETE'])
@permission_classes([IsAuthenticated])
@throttle_classes([UserRateThrottle, OpenWearablesPatientThrottle])
def connection(request):
    """Whether a phone is connected to the caller's own record, or disconnect them all.

    Disconnecting signs every phone out and forgets the running day totals.
    The values already stored stay: they are the patient's data, removed from
    the upload history like any other upload.
    """
    person, refused = _own_person(request)
    if refused is not None:
        return refused
    if request.method == 'GET':
        return Response(_describe(OpenWearablesConnection.objects.filter(person=person).first()))
    with transaction.atomic():
        # Under the patient's lock, which a sync holds while it writes: a
        # delete that slipped between a sync's rows would fail on them.
        Person.objects.select_for_update(no_key=True).filter(pk=person.pk).first()
        OpenWearablesConnection.objects.filter(person=person).delete()
    return Response(_describe(None))


@api_view(['GET'])
@permission_classes([IsAuthenticated])
@throttle_classes([UserRateThrottle])
def unrecognized_types(request):
    """What phones send that this server does not read (#2963), for an administrator.

    ``GET open-wearables/unrecognized-types/`` adds up every connection's
    count per HealthKit or Health Connect type: ``{types: [{type, records,
    phones, first_seen, last_seen}], connections}`` most records first;
    ``?person_id=`` narrows it to one patient's phones. Counts and dates only,
    never a value. Staff, and org admins for the patients of their own
    organizations (a person_id outside them reads as nothing), signed in: not a
    patient, an analyst or a machine credential.
    """
    from omop_core.services.access import get_admin_orgs

    admin_orgs = get_admin_orgs(request.user)
    if (not is_interactive_session(request)
            or not (request.user.is_staff or admin_orgs.exists())):
        return Response({'error': 'Administrators only.'}, status=status.HTTP_403_FORBIDDEN)
    rows = OpenWearablesConnection.objects.exclude(unrecognized_types={})
    person_id = request.query_params.get('person_id')
    if person_id:
        if not person_id.isdigit():
            return Response({'error': 'person_id must be a number.'}, status=status.HTTP_400_BAD_REQUEST)
        rows = rows.filter(person_id=int(person_id))
    if not request.user.is_staff:
        rows = rows.filter(person__patient_record__organization__in=admin_orgs)
    totals = {}
    seen_connections = 0
    for held in rows.values_list('unrecognized_types', flat=True).iterator():
        if not isinstance(held, dict):
            continue
        seen_connections += 1
        for name, entry in held.items():
            if not isinstance(entry, dict):
                continue
            total = totals.setdefault(name, {'type': name, 'records': 0, 'phones': 0,
                                             'first_seen': None, 'last_seen': None})
            total['records'] += int(entry.get('records') or 0)
            total['phones'] += 1
            first, last = entry.get('first_seen'), entry.get('last_seen')
            if first and (total['first_seen'] is None or first < total['first_seen']):
                total['first_seen'] = first
            if last and (total['last_seen'] is None or last > total['last_seen']):
                total['last_seen'] = last
    ordered = sorted(totals.values(), key=lambda t: (-t['records'], t['type']))
    return Response({'types': ordered, 'connections': seen_connections})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@throttle_classes([UserRateThrottle, OpenWearablesPatientThrottle])
def invitation_code(request):
    """Make the code the patient types into the app. Shown once.

    A new code replaces the one before it. ``time_zone`` is the browser's IANA
    zone: HealthKit rarely says where a record was taken, so it decides which
    day a late-evening record belongs to.
    """
    if not open_wearables.enabled():
        return Response({'error': 'Connecting a phone is not set up on this server.'},
                        status=status.HTTP_404_NOT_FOUND)
    person, refused = _own_person(request)
    if refused is not None:
        return refused
    if not record_permitted(person):
        return Response({'error': RECORD_OFF}, status=status.HTTP_403_FORBIDDEN)
    zone = open_wearables.clean_time_zone(
        request.data.get('time_zone') if isinstance(request.data, dict) else None)
    code, digest = open_wearables.new_code()
    expires_at = timezone.now() + open_wearables.CODE_LIFETIME
    with transaction.atomic():
        Person.objects.select_for_update(no_key=True).filter(pk=person.pk).first()
        row, _created = OpenWearablesConnection.objects.get_or_create(
            person=person, defaults={'user_id': uuid.uuid4(), 'created_by': request.user})
        row.code_hash = digest
        row.code_expires_at = expires_at
        # The zone decides which day a record is counted under, so it is set
        # before any is: changed later (a code made while travelling), a
        # record sent again would land on the day beside its own and be
        # counted twice.
        if zone and not row.days.exists():
            row.time_zone = zone
        row.save(update_fields=['code_hash', 'code_expires_at', 'time_zone'])
    return Response({
        **_describe(row), 'code': code,
        # Seconds from now, for a browser whose clock is not this server's.
        'code_expires_in': int(open_wearables.CODE_LIFETIME.total_seconds()),
    }, status=status.HTTP_201_CREATED)


# ── The phone: credentials ──────────────────────────────────────────────────

def _small_body(request):
    """A small JSON object from the stream, or None."""
    raw = request.read(MAX_CREDENTIAL_BYTES + 1)
    if len(raw) > MAX_CREDENTIAL_BYTES:
        return None
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return body if isinstance(body, dict) else None


def _tokens(device, refresh_token=None):
    data = {
        'access_token': open_wearables.access_token(device),
        'token_type': BEARER,
        'expires_in': open_wearables.ACCESS_TOKEN_SECONDS,
    }
    if refresh_token is not None:
        data['refresh_token'] = refresh_token
    return data


@csrf_exempt
@require_POST
def redeem(request):
    """Exchange a connection code for tokens. Public: the code is the proof.

    One answer for every code that does not work (unknown, used, expired,
    malformed, or the record has since been switched off).
    """
    if not open_wearables.enabled():
        return _off()
    body = _small_body(request)
    digest = open_wearables.code_digest(body.get('code')) if body else None
    now = timezone.now()
    person_id = (OpenWearablesConnection.objects
                 .filter(code_hash=digest, code_expires_at__gt=now)
                 .values_list('person_id', flat=True).first()) if digest else None

    def refused():
        return _limited(RedeemFailureThrottle(), request) or _json({'detail': NOT_FOUND}, 404)

    if person_id is None:
        return refused()
    with transaction.atomic():
        # The patient first and the connection second, as a sync takes them,
        # and the code read again under the lock: two phones with one code.
        person = Person.objects.select_for_update(no_key=True).filter(pk=person_id).first()
        row = (OpenWearablesConnection.objects.select_for_update()
               .filter(person_id=person_id, code_hash=digest, code_expires_at__gt=now).first())
        if person is None or row is None or not record_permitted(person):
            return refused()
        # Single use: a second phone needs a second code.
        row.code_hash = ''
        row.code_expires_at = None
        row.save(update_fields=['code_hash', 'code_expires_at'])
        # A patient who keeps reinstalling does not collect live tokens.
        keep = list(row.devices.order_by('-created_at', '-id')
                    .values_list('pk', flat=True)[:open_wearables.MAX_DEVICES - 1])
        row.devices.exclude(pk__in=keep).delete()
        refresh_token, refresh_hash = open_wearables.new_refresh_token()
        device = OpenWearablesDevice.objects.create(
            connection=row, refresh_hash=refresh_hash, last_used_at=now,
            expires_at=now + open_wearables.REFRESH_TOKEN_LIFETIME)
    return _json({**_tokens(device, refresh_token), 'user_id': str(row.user_id)})


@csrf_exempt
@require_POST
def refresh(request):
    """A new access token for a phone's refresh token.

    The refresh token is not rotated: a phone that never received the answer
    (a lost connection) would be signed out for good, and what the token can
    do is add wearable values to one record until its patient disconnects it.
    """
    if not open_wearables.enabled():
        return _off()
    body = _small_body(request)
    digest = open_wearables.refresh_digest(body.get('refresh_token')) if body else None
    now = timezone.now()
    device = (OpenWearablesDevice.objects.select_related('connection')
              .filter(refresh_hash=digest, expires_at__gt=now).first()) if digest else None
    if device is None:
        return _limited(RefreshFailureThrottle(), request) or _json({'detail': NOT_SIGNED_IN}, 401)
    refused = _limited(ConnectionThrottle(device.connection_id), request)
    if refused is not None:
        return refused
    device.last_used_at = now
    device.expires_at = now + open_wearables.REFRESH_TOKEN_LIFETIME
    device.save(update_fields=['last_used_at', 'expires_at'])
    return _json(_tokens(device))


def _device(request, user_id):
    """The signed-in phone a request's bearer token names, or the refusal.

    401 for a token that is missing, expired or no longer names a phone (the
    SDK refreshes on 401 and tries once more); 403 for a good token used on
    another user's path.
    """
    header = request.META.get('HTTP_AUTHORIZATION', '')
    scheme, _, token = header.partition(' ')
    claims = open_wearables.read_access_token(token.strip()) if scheme.lower() == 'bearer' else None
    if claims is None:
        return None, _json({'detail': NOT_SIGNED_IN}, 401)
    token_user, device_id = claims
    if not open_wearables.same_user(token_user, str(user_id).lower()):
        return None, _json({'detail': WRONG_USER}, 403)
    device = (OpenWearablesDevice.objects.select_related('connection')
              .filter(pk=device_id, connection__user_id=token_user,
                      expires_at__gt=timezone.now()).first())
    if device is None:
        return None, _json({'detail': NOT_SIGNED_IN}, 401)
    refused = _limited(ConnectionThrottle(device.connection_id), request)
    if refused is not None:
        return None, refused
    return device, None


# ── The phone: data ─────────────────────────────────────────────────────────

def _ingest(device, provider, device_type, batch):
    """Count one batch into the patient's days and write the days that changed.

    Returns ``(person to re-derive or None, what happened)``. The record is
    locked first and the patient second, the order every writer that takes both
    takes (#3027), with NO KEY UPDATE on the patient so a clinical insert for
    the person is not held up; the connection is locked after both and must
    still name this person and this device.
    """
    from rest_framework.response import Response as DrfResponse

    from omop_core.services import wearable_rows

    from patient_portal.locks import lock_patient_rows

    from .views import PatientRecordViewSet

    now = timezone.now()
    outcome = {'stored': 0, 'repeated': 0, 'late': 0, 'unmapped': 0, 'days_written': 0}
    from omop_core.models import Concept
    can_wait = Concept.objects.filter(concept_id=wearable_rows.NO_MATCHING_CONCEPT_ID).exists()

    def countable(kind, readings, spans):
        """*readings* and *spans* less the metrics device *kind* cannot store."""
        # Every metric the device has a code for is counted and written (#2835):
        # under an approved mapping as accepted rows, otherwise unresolved, to be
        # resolved when a mapping answers for the code. Only a metric with no code
        # on this device, or an instance that cannot hold an unresolved row, is
        # left out, and then not counted either: a day counted and never written
        # would not be written later, since only a day that grows is written.
        codes = wearable_rows.device_codes(kind, {r.metric_key for r in readings})
        mapped = {key for key, code in codes.items() if can_wait or code.concept is not None}
        kept = [reading for reading in readings if reading.metric_key in mapped]
        # The night's time awake, time in bed and efficiency (#3309) are counted
        # only when all three have a code on this device: efficiency needs the others.
        night_codes = (wearable_rows.device_codes(kind, ['sleep_awake', 'sleep_time_in_bed', 'sleep_efficiency'])
                       if spans else {})
        nights = spans if len(night_codes) == 3 and all(
            can_wait or code.concept is not None for code in night_codes.values()) else ()
        return kept, nights

    readings, spans = countable(device_type, batch.readings, batch.spans)
    outcome['unmapped'] = len(batch.readings) - len(readings)
    # What an Apple Watch itself wrote is counted again, into the watch's own
    # days, and written as a device's rows (#3390).
    watch_readings, watch_spans = ((), ())
    if device_type == open_wearables.APPLE:
        watch_readings, watch_spans = countable(open_wearables.WATCH, *open_wearables.watch_part(batch))

    def write(row, person, kind, readings, spans):
        """Count *readings* into device *kind*'s days and write the days that changed.

        ``(what was counted, the writer's result or None)``.
        """
        applied = open_wearables.apply_readings(row, kind, readings, now)
        nights = open_wearables.apply_nights(row, kind, spans, now)
        applied = open_wearables.Applied(
            applied.samples + nights.samples, applied.counted + nights.counted,
            applied.repeated + nights.repeated, applied.late + nights.late)
        if not applied.samples:
            return applied, None
        label = f'{open_wearables.HISTORY_LABELS[kind]} {now:%Y-%m}'
        # A day's value here is the day's total so far, so it replaces what
        # this device's uploads and syncs wrote for that day (replace_daily).
        # keep_larger: a running total never takes a day below what a file
        # or an earlier sync already stored for it.
        result = PatientRecordViewSet()._write_wearable_samples(
            row.created_by, person, kind, applied.samples, label, True, keep_larger=True)
        if isinstance(result, DrfResponse):
            # The server cannot store wearable rows at all (its type concept
            # is missing). Everything above is rolled back; the phone retries.
            raise RuntimeError(f'wearable rows cannot be stored (status {result.status_code})')
        _fold_history(person, label, result, kind)
        return applied, result

    with transaction.atomic():
        person = (Person.objects
                  .filter(open_wearables_connection=device.connection_id).first())
        if person is None:
            return None, None       # disconnected while this request was read
        # The record first, then the person: the order every writer that takes
        # both takes (#3027). The connection below is re-read under its own lock
        # and re-checks that it is still this person's and this device's.
        lock_patient_rows(person)
        row = (OpenWearablesConnection.objects.select_for_update()
               .filter(pk=device.connection_id).first())
        if (row is None or row.person_id != person.pk
                or not row.devices.filter(pk=device.pk).exists()):
            return None, None       # disconnected while this request was read
        if not record_permitted(person):
            return None, outcome    # the record is off: nothing is kept
        # Sleep of nights already counted by the day it started stays there.
        if any(reading.started for reading in readings):
            if row.sleep_dated_by_night_after is None:
                row.sleep_dated_by_night_after = open_wearables.last_start_dated_night(row)
            readings = open_wearables.date_as_counted(readings, row.sleep_dated_by_night_after)
            watch_readings = open_wearables.date_as_counted(watch_readings, row.sleep_dated_by_night_after)
        # Before the phone's own count, which adds these records to its days: a day
        # the phone already holds the watch's records for is not the watch's to begin.
        watch_readings, watch_spans = open_wearables.watch_days_to_count(row, watch_readings, watch_spans)
        applied, result = write(row, person, device_type, readings, spans)
        watch_result = None
        if watch_readings or watch_spans:
            _counted, watch_result = write(row, person, open_wearables.WATCH, watch_readings, watch_spans)
        workouts.store(person, batch.workouts)
        # After, never before: a day this batch added to is not idle.
        open_wearables.close_idle_days(row, now)
        outcome.update(stored=applied.counted, repeated=applied.repeated, late=applied.late)
        row.last_sync_at = now
        if batch.unrecognized_counts:
            row.unrecognized_types = open_wearables.merge_unrecognized(
                row.unrecognized_types, batch.unrecognized_counts, now)
        if batch.newest is not None:
            synced = dict(row.synced_until or {})
            try:
                held = datetime.fromisoformat(synced[provider])
            except (KeyError, TypeError, ValueError):
                held = None
            if held is None or batch.newest > held:
                synced[provider] = batch.newest.isoformat()
            row.synced_until = synced
        row.save(update_fields=['last_sync_at', 'synced_until', 'unrecognized_types',
                                'sleep_dated_by_night_after'])
    results = [found for found in (result, watch_result) if found is not None]
    if not results:
        return None, outcome
    # Day values written, as opposed to records counted: a day whose value
    # falls outside the plausible range for its metric is counted and not
    # written, like any other wearable value. The watch's days are its own
    # count: its records are the phone's too, so they are in ``stored`` once.
    outcome['days_written'] = (result or {}).get('samples_created') or 0
    if watch_result is not None and watch_result.get('samples_created'):
        outcome['watch_days_written'] = watch_result['samples_created']
    # A batch that stored nothing new can still have settled earlier rows.
    changed = any(found.get('samples_created') or found.get('replaced') or found.get('settled_rows')
                  for found in results)
    return (person if changed else None), outcome


def _derive_soon(person):
    """Re-derive the patient's record once for a burst of batches.

    With a worker, the first changed batch queues one derivation a little
    past ``DERIVE_QUIET_SECONDS`` and the batches inside that window ride on
    it. Without one there is nothing to defer to, so it runs in the request,
    as the Garmin push does.
    """
    from django.core.cache import cache

    from omop_core.services.derivation_jobs import CeleryDispatcher, get_dispatcher

    if not isinstance(get_dispatcher(), CeleryDispatcher):
        _derive(person, 'open_wearables_sync')
        return
    try:
        if not cache.add(f'open-wearables-derive:{person.person_id}', 1, DERIVE_QUIET_SECONDS):
            return
        from omop_core.tasks import refresh_patient_record_task
        refresh_patient_record_task.apply_async(
            args=[person.person_id], countdown=DERIVE_AFTER_SECONDS)
    except Exception:
        logger.exception('open_wearables_sync_dispatch_failed person_id=%s', person.person_id)
        _derive(person, 'open_wearables_sync')


@csrf_exempt
@require_POST
def sync(request, user_id):
    """One batch from the SDK: records, sleep stages, workouts.

    Answers 202 in the SDK's own shape. A record the reader cannot use is
    counted in the answer and the rest of the batch is kept. **The SDK sends
    any batch that is not answered 2xx again, unchanged, for ever**, so
    refusals are kept to what no SDK produces: a body that is not the SDK's
    JSON at all (400) or is past the size ceiling (413). A failure of this
    server's own is a 503: counting a record twice is harmless.
    """
    if not open_wearables.enabled():
        return _off()
    device, refused = _device(request, user_id)
    if refused is not None:
        return refused
    raw = request.read(open_wearables.MAX_SYNC_BYTES + 1)
    if len(raw) > open_wearables.MAX_SYNC_BYTES:
        return _json({'detail': 'Request body too large.'}, 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        return _json({'detail': 'Send a JSON object with "provider" and "data".'}, 400)
    provider = open_wearables.PROVIDER_SLUGS.get(str(body.get('provider') or '').strip().lower())
    if provider is None:
        return _json({'detail': UNKNOWN_PROVIDER}, 400)
    answer = {'status_code': 202, 'response': 'Sync received', 'user_id': str(user_id)}
    device_type = open_wearables.PROVIDER_DEVICE[provider]
    try:
        batch = open_wearables.read_sync(body, device_type, time_zone=device.connection.time_zone)
    except open_wearables.SyncError as exc:
        return _json({'detail': exc.message}, exc.status)
    try:
        person, outcome = _ingest(device, provider, device_type, batch)
    except Exception:
        logger.exception('open_wearables_sync_failed connection_id=%s', device.connection_id)
        return _json({'detail': 'Could not store the sync. Try again.'}, 503)
    if outcome is None:
        return _json({'detail': NOT_SIGNED_IN}, 401)
    if person is not None:
        _derive_soon(person)
    return _json({**answer, **outcome, 'rejected': batch.rejected,
                  'unrecognized': batch.unrecognized}, 202)


@require_http_methods(['GET'])
def sync_status(request, user_id):
    """Where the server says this user's sync stands for one provider.

    Only ``syncedUntil`` is known here: this deployment keeps day totals, not
    the per-type export ranges an Open Wearables server tracks.
    """
    if not open_wearables.enabled():
        return _off()
    device, refused = _device(request, user_id)
    if refused is not None:
        return refused
    provider = open_wearables.PROVIDER_SLUGS.get(str(request.GET.get('provider') or '').strip().lower())
    if provider is None:
        return _json({'detail': UNKNOWN_PROVIDER}, 400)
    return _json({
        'provider': provider,
        'historicalSyncCompleted': None,
        'syncedUntil': (device.connection.synced_until or {}).get(provider),
        'dataTypes': [],
    })


#: The newest days of each series the phone is sent (the web tab reads up to a
#: year; a phone's chart shows the recent past).
SUMMARY_DAYS = 90


def _number(value):
    """A stored aggregate as JSON: Decimal and int become numbers, text stays."""
    from decimal import Decimal
    return float(value) if isinstance(value, Decimal) else value


def _slim_days(days, end):
    """The newest ``SUMMARY_DAYS`` days up to *end*, with only what a chart draws."""
    if end is not None:
        floor = (end - timedelta(days=SUMMARY_DAYS - 1)).isoformat()
        days = [d for d in days if d['date'] >= floor]
    return [{'date': d['date'], 'value': d['value'], 'in_window': d['in_window'],
             'counted': d['counted'], 'status': d['status']} for d in days]


def _last_received(person):
    """When a wearable source of *person*'s was last read or last sent, or
    None: the newest of each source's own time. ``wearable_last_sync_at`` is
    not that: it is the last day of the 30-day window at midnight (#3366).

    A connected account's last read or push (Oura, WHOOP, Garmin, a phone),
    the last sync by a saved Garmin Connect key, and the newest history row
    (every file upload and key sync leaves one; the other sources fold a
    month's history into its first row, so theirs are older than their
    syncs). A read or push that brought nothing new still counts: the record
    is up to date as of then.

    The times live on the connections, so this can step back when an account
    is disconnected or connected again: its row goes, or its time is cleared,
    and what is left is the other sources and the history."""
    from django.db.models import Max

    from omop_core.models import (
        GarminConnection, GarminPersonalKey, OuraConnection, WearableUpload, WhoopConnection,
    )

    def one(model, field):
        return model.objects.filter(person=person).values_list(field, flat=True).first()

    times = [
        one(GarminConnection, 'last_push_at'),
        one(GarminPersonalKey, 'last_used_at'),
        one(OuraConnection, 'last_sync_at'),
        one(WhoopConnection, 'last_sync_at'),
        one(OpenWearablesConnection, 'last_sync_at'),
        WearableUpload.objects.filter(person=person).aggregate(newest=Max('uploaded_at'))['newest'],
    ]
    return max((t for t in times if t is not None), default=None)


@require_http_methods(['GET'])
def wearable_summary(request, user_id):
    """Every 30-day aggregate on the Wearables tab, with the daily series behind it.

    What the patient sees on the web tab, for the phone: the stored value of
    each aggregate (all devices that feed the record: Apple, Garmin, Oura) and
    the day-by-day values it was taken over, and the same per device that
    feeds the metric (one entry for a metric a single device feeds, so the
    phone can name it). A phone is known by its token, and a token names one
    record, so this reads that patient's own record and no other.
    """
    from omop_core.models import PatientRecord
    from omop_core.services import wearable_metric_series as metric_series
    from omop_core.services.provisional_record import overlay

    if not open_wearables.enabled():
        return _off()
    device, refused = _device(request, user_id)
    if refused is not None:
        return refused
    person = Person.objects.filter(open_wearables_connection=device.connection_id).first()
    if person is None:
        return _json({'detail': NOT_SIGNED_IN}, 401)
    if not record_permitted(person):
        return _json({'detail': 'This record is switched off.'}, 403)
    record = PatientRecord.objects.filter(person=person).first()
    shown = overlay(record, lists=False, custom=False)[0] if record is not None else None
    synced = getattr(shown, 'wearable_last_sync_at', None)
    anchor = timezone.localtime(synced).date() if synced else None
    metrics = []
    for field in metric_series.FIELD_METRICS:
        one = metric_series.series(person, field, anchor, include_groups=False)
        end = anchor or (date.fromisoformat(one['days'][-1]['date']) if one['days'] else None)
        metrics.append({
            'field': field,
            'label': one['label'],
            'metric': one['metric'],
            'standard_code': metric_series.standard_code(one['metric']),
            'statistic': one['statistic'],
            'aggregate': one['aggregate'],
            'value': _number(getattr(shown, field, None)),
            'window': one['window'],
            'days': _slim_days(one['days'], end),
            # One entry per device that feeds the metric, a single device
            # included: without it the phone cannot say whose a one-device
            # value is (#3396). Empty when no device holds a row.
            'sources': [{'source': src['source'], 'label': src['label'], 'value': _number(src['value']),
                         'days': _slim_days(src['days'], end)}
                        for src in (one.get('sources') or [])],
        })
    coverage = getattr(shown, 'wearable_coverage_ratio_30d', None)
    received = _last_received(person)
    return _json({
        # The last day of the window, at midnight: a day, not a time (the
        # phone shows it as "Data through"). When data last arrived is
        # last_received_at.
        'last_sync_at': synced.isoformat() if synced else None,
        'last_received_at': received.isoformat() if received else None,
        'coverage_ratio': _number(coverage),
        'metrics': metrics,
    })


@require_http_methods(['GET'])
def wearable_section_summaries(request, user_id):
    """The note Claude wrote beside each Wearables section, for the phone.

    The same answer as ``GET patient-records/<id>/wearable-summaries/`` gives a
    person signed in at the page, but asked with the phone's own bearer token,
    which the app refreshes by itself, so the notes do not stop when a web
    session lapses. A token names one record, so this is that patient's own
    record and no other. Written from the approved values only, with the same
    cache and the same off-switch (no key, or none written: ``available:
    false``).
    """
    from omop_core.models import PatientRecord
    from omop_core.services import wearable_section_summary

    if not open_wearables.enabled():
        return _off()
    device, refused = _device(request, user_id)
    if refused is not None:
        return refused
    person = Person.objects.filter(open_wearables_connection=device.connection_id).first()
    if person is None:
        return _json({'detail': NOT_SIGNED_IN}, 401)
    if not record_permitted(person):
        return _json({'detail': 'This record is switched off.'}, 403)
    record = PatientRecord.objects.filter(person=person).first()
    if record is None:
        return _json({'available': False, 'sections': {}})
    synced = record.wearable_last_sync_at
    anchor = timezone.localtime(synced).date() if synced else None
    return _json(wearable_section_summary.summaries(person, record, anchor))


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def ai_consent_state(request, user_id):
    """The patient's permission for the AI-written notes, read or set from the phone.

    ``GET`` and ``POST {"granted": bool}`` both answer ``{"available", "granted"}``
    (``patient_portal.ai_consent``). A record that is switched off can still take
    the permission away.
    """
    from django.core.exceptions import ValidationError

    from patient_portal import ai_consent

    if not open_wearables.enabled():
        return _off()
    device, refused = _device(request, user_id)
    if refused is not None:
        return refused
    person = Person.objects.filter(open_wearables_connection=device.connection_id).first()
    if person is None:
        return _json({'detail': NOT_SIGNED_IN}, 401)
    grant = None
    if request.method == 'POST':
        grant = (_small_body(request) or {}).get('granted')
        if not isinstance(grant, bool):
            return _json({'detail': 'granted must be true or false.'}, 400)
    if grant is not False and not record_permitted(person):
        return _json({'detail': 'This record is switched off.'}, 403)
    if grant is not None:
        try:
            ai_consent.set_granted(person, grant)
        except ValidationError as e:
            return _json({'detail': e.messages[0]}, 400)
    return _json(ai_consent.state(person))


@require_http_methods(['GET'])
def workout_list(request, user_id):
    """The phone's Workouts tab: each recorded activity of the last 90 days, newest first.

    ``{"workouts": [...]}``, from every device on the record. Read with the
    phone's token, which names one record and no other, as ``wearable_summary``.
    """
    if not open_wearables.enabled():
        return _off()
    device, refused = _device(request, user_id)
    if refused is not None:
        return refused
    person = Person.objects.filter(open_wearables_connection=device.connection_id).first()
    if person is None:
        return _json({'detail': NOT_SIGNED_IN}, 401)
    if not record_permitted(person):
        return _json({'detail': 'This record is switched off.'}, 403)
    return _json(workouts.listing(person))


@require_http_methods(['GET'])
def workout_insight_notes(request, user_id):
    """The tips above the phone's Workouts tab, as ``GET patient-records/<id>/workout-insights/`` gives them.

    ``{available, pending, insights}``, asked with the phone's token, which
    names one record and no other. "Today" is by ``?tz=`` when the app sends an
    IANA zone, else the zone the connection was made in. Same cache as the
    page's, so the phone and the page read one note.
    """
    from omop_core.models import PatientRecord
    from omop_core.services import workout_insights

    if not open_wearables.enabled():
        return _off()
    device, refused = _device(request, user_id)
    if refused is not None:
        return refused
    person = Person.objects.filter(open_wearables_connection=device.connection_id).first()
    if person is None:
        return _json({'detail': NOT_SIGNED_IN}, 401)
    if not record_permitted(person):
        return _json({'detail': 'This record is switched off.'}, 403)
    record = PatientRecord.objects.filter(person=person).first()
    synced = record.wearable_last_sync_at if record is not None else None
    anchor = timezone.localtime(synced).date() if synced else None
    zone = (workout_insights.zone_for(request.GET.get('tz'))
            or workout_insights.zone_for(device.connection.time_zone))
    return _json(workout_insights.insights(person, record, anchor, zone=zone))


@csrf_exempt
@require_POST
def logs(request, user_id):
    """The SDK's own diagnostics. Accepted so the SDK does not retry them, and
    dropped unread: a phone's logs are not this deployment's to keep."""
    if not open_wearables.enabled():
        return _off()
    _device_row, refused = _device(request, user_id)
    if refused is not None:
        return refused
    return _json({'status_code': 202, 'response': 'Accepted'}, 202)


@csrf_exempt
@require_http_methods(['DELETE'])
def disconnect(request, user_id, provider):
    """The user signed out in the app: this phone's tokens stop working.

    Other phones on the connection, the day totals and the stored values stay.
    """
    if not open_wearables.enabled():
        return _off()
    device, refused = _device(request, user_id)
    if refused is not None:
        return refused
    if open_wearables.PROVIDER_SLUGS.get(provider.strip().lower()) is None:
        return _json({'detail': UNKNOWN_PROVIDER}, 400)
    OpenWearablesDevice.objects.filter(pk=device.pk).delete()
    response = HttpResponse(status=204)
    response['Cache-Control'] = 'no-store'
    return response
