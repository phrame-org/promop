"""Connecting a WHOOP account by OAuth, and syncing from WHOOP's API.

The WHOOP twin of ``oura_oauth.py``. Five routes, all on ``/api/v1/`` only. The rules are in
``omop_core.services.whoop_oauth``.

| Route | Who | What |
|---|---|---|
| ``GET whoop/connection/`` | a signed-in patient | whether it is set up here and whether they are connected |
| ``DELETE whoop/connection/`` | a signed-in patient | disconnect: the token is revoked at WHOOP, the connection removed |
| ``POST whoop/oauth/start/`` | a patient signed in to this site | the URL of WHOOP's consent page for them |
| ``GET whoop/oauth/callback/`` | the same browser, back from WHOOP | stores the connection, returns the patient to their record |
| ``POST whoop/sync/`` | a signed-in patient | reads their days from WHOOP and stores them |

A connection is the person's own act: every route wants the person signed in
(``is_interactive_session``), never a service credential or a token they
delegated to an application. Connecting goes further and wants this site's own
session, because the callback is a page load and a session cookie is the only
thing a page load carries. WHOOP pushes nothing here, so there is no webhook.
"""
import hmac
import logging
import time
from datetime import timedelta

from django.db import transaction
from django.http import HttpResponseRedirect
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle

from omop_core.models import WhoopConnection, Person
from omop_core.services import garmin_oauth, whoop_oauth
from omop_core.services import wearable_rows, workouts
from omop_core.services.mappings import WEARABLE_ARTIFACT_BOUNDS, WEARABLE_TYPE_CONCEPT_ID
from omop_core.signals import suppress_patient_record_refresh
from omop_core.services.whoop_parser import (
    BASELINE_DAYS, samples_from_records, skin_temperature_deviations,
)
from patient_portal.consent import RECORD_OFF, record_permitted
from patient_portal.locks import lock_patient_rows

from .garmin_oauth import _derive, _fold_history
from .permissions import is_interactive_session

logger = logging.getLogger(__name__)

# Where the callback sends the patient: their own record, which reads the
# `whoop` parameter, opens the Wearables tab and says what happened.
RETURN_PATH = '/?whoop={outcome}'
# The session key holding the nonce of the consent this browser started.
SESSION_NONCE = 'whoop_oauth_nonce'


class WhoopConnectThrottle(UserRateThrottle):
    """Starting or ending a connection, per signed-in user. Each one is a
    round trip to WHOOP; a patient needs a handful, nobody needs hundreds.
    Counted beside the project's per-user limit, which covers the reads."""
    scope = 'whoop_connect'
    rate = '30/hour'

    def allow_request(self, request, view):
        # Reading the status is what the Wearables tab does every time it opens.
        return request.method == 'GET' or super().allow_request(request, view)


class WhoopSyncThrottle(UserRateThrottle):
    """A sync reads four collections at WHOOP, whose rate limit is shared by
    every patient of this deployment's app."""
    scope = 'whoop_sync'
    rate = '20/hour'


def _own_person(request):
    """The signed-in patient's person, or the Response that refuses."""
    from patient_portal.models import PatientUser

    if not is_interactive_session(request):
        return None, Response({'error': 'Connecting a WHOOP account is for a signed-in patient.'},
                              status=status.HTTP_403_FORBIDDEN)
    try:
        return PatientUser.objects.get(identity=request.user).person, None
    except PatientUser.DoesNotExist:
        return None, Response({'error': 'No patient record linked to your account'},
                              status=status.HTTP_403_FORBIDDEN)


def _describe(connection):
    return {
        'configured': whoop_oauth.configured(),
        'connected': connection is not None,
        'connected_at': connection.connected_at.isoformat() if connection else None,
        'last_sync_at': (connection.last_sync_at.isoformat()
                         if connection and connection.last_sync_at else None),
        'synced_through': (connection.synced_through.isoformat()
                           if connection and connection.synced_through else None),
    }


@api_view(['GET', 'DELETE'])
@permission_classes([IsAuthenticated])
@throttle_classes([UserRateThrottle, WhoopConnectThrottle])
def connection(request):
    """The caller's own WHOOP connection: read it, or end it."""
    person, refusal = _own_person(request)
    if refusal is not None:
        return refusal
    if request.method == 'GET':
        return Response(_describe(WhoopConnection.objects.filter(person=person).first()))

    # The patient asked to stop: it stops here whatever WHOOP says. The token is
    # revoked so it stops working there too. The row is locked across the call
    # because a token refresh retires the stored refresh token.
    with transaction.atomic():
        row = WhoopConnection.objects.select_for_update().filter(person=person).first()
        if row is None:
            return Response({'disconnected': True, 'whoop_notified': False})
        notified = True
        try:
            whoop_oauth.revoke(whoop_oauth.usable_access_token(row))
        except whoop_oauth.WhoopOAuthError as exc:
            notified = False
            logger.warning('whoop_revoke_failed person_id=%s status=%s', person.person_id, exc.status)
        row.delete()
    logger.info('whoop_disconnected person_id=%s whoop_notified=%s', person.person_id, notified)
    return Response({'disconnected': True, 'whoop_notified': notified})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@throttle_classes([UserRateThrottle, WhoopConnectThrottle])
def oauth_start(request):
    """The URL of WHOOP's consent page for the caller's own record.

    The consent's nonce is left in the caller's session, and the callback
    finishes only for a browser that holds it: the state in the URL names the
    record, but a URL can be handed to somebody else.
    """
    person, refusal = _own_person(request)
    if refusal is not None:
        return refusal
    if not isinstance(getattr(request, 'successful_authenticator', None), SessionAuthentication):
        return Response({'error': 'Connect your WHOOP account from this site, signed in here.'},
                        status=status.HTTP_403_FORBIDDEN)
    if not record_permitted(person):
        return Response({'error': RECORD_OFF}, status=status.HTTP_403_FORBIDDEN)
    try:
        state = whoop_oauth.new_state(person.person_id, request.user.pk)
        url = whoop_oauth.authorize_url(state)
    except whoop_oauth.WhoopOAuthError as exc:
        return Response({'error': exc.message}, status=exc.status)
    request.session[SESSION_NONCE] = whoop_oauth.read_state(state).nonce
    return Response({'authorize_url': url})


def _back(outcome):
    response = HttpResponseRedirect(RETURN_PATH.format(outcome=outcome))
    # The request URL held a one-time code: it is not passed on as a referrer
    # (and never_cache on the view keeps the answer out of any cache).
    response['Referrer-Policy'] = 'no-referrer'
    return response


def _abandon(access_token, person_id):
    """An access token that is not kept (WHOOP issued it and the account is not
    being connected here after all, or a new connection replaced it): revoke it,
    or it would stay good at WHOOP for nothing."""
    try:
        whoop_oauth.revoke(access_token)
    except whoop_oauth.WhoopOAuthError as exc:
        logger.warning('whoop_revoke_failed person_id=%s status=%s', person_id, exc.status)


@never_cache
@require_GET
def oauth_callback(request):
    """WHOOP sends the patient back here with a code, or without one.

    It finishes only for the browser that started: signed in as the account
    the state names, and holding that consent's nonce in its session. Without
    that, a consent link sent to somebody else would attach *their* WHOOP
    account to the sender's record, and a state read from a log or a history
    would attach the reader's account to its owner's. The nonce is spent on
    the first return, so a state is good for one exchange.
    """
    read = whoop_oauth.read_state(request.GET.get('state'))
    if read is None:
        return _back('error')
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated or not user.is_active or user.pk != read.identity_id:
        return _back('error')
    held = request.session.get(SESSION_NONCE)
    if not isinstance(held, str) or not hmac.compare_digest(held.encode(), read.nonce.encode()):
        return _back('error')
    del request.session[SESSION_NONCE]
    code = request.GET.get('code')
    if not code:
        # The patient declined on WHOOP's page, or WHOOP reported an error.
        return _back('denied')

    person_id = read.person_id
    try:
        tokens = whoop_oauth.exchange_code(code)
    except whoop_oauth.WhoopOAuthError as exc:
        logger.warning('whoop_connect_failed person_id=%s status=%s', person_id, exc.status)
        return _back('error')

    from patient_portal.models import PatientUser

    # WHOOP is only called outside the lock: a call here would hold the
    # patient's ETL and clinical writes for as long as WHOOP takes.
    refused = False
    with transaction.atomic():
        # Person first, then the connection: the order a sync takes them in.
        person = Person.objects.select_for_update(no_key=True).filter(pk=person_id).first()
        # Asked again here: minutes passed on WHOOP's page. The account that
        # started this must still be this person's own.
        if (person is None or not record_permitted(person)
                or not PatientUser.objects.filter(identity_id=read.identity_id, person=person).exists()):
            refused = True
        else:
            row = WhoopConnection.objects.select_for_update().filter(person=person).first() \
                or WhoopConnection(person=person)
            # Connecting again, perhaps another WHOOP account: the first sync
            # reads the recent days afresh. The earlier token is NOT revoked:
            # WHOOP's revoke names no token and reads as ending the user's
            # whole grant to this app, which would take the new pair with it.
            row.last_sync_at = None
            row.synced_through = None
            row.connected_by_id = read.identity_id
            row.connected_at = timezone.now()
            whoop_oauth.store_tokens(row, tokens)
            row.save()
    if refused:
        _abandon(tokens.access_token, person_id)
        return _back('error')
    logger.info('whoop_connected person_id=%s', person_id)
    return _back('connected')


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@throttle_classes([UserRateThrottle, WhoopSyncThrottle])
def sync(request):
    """Read the caller's days from WHOOP and store them as an Oura sync's are.

    A day's value from WHOOP is the day's total, so it replaces what an
    earlier sync wrote for that day (``replace_daily``). The first sync
    reads the last 30 days, a later one from a few days before where the
    last stopped. A sync that follows another within five minutes answers
    ``skipped: "recent"`` and reads nothing.

    JSON body: ``person_id``, the record the page is showing, which is refused
    unless it is the caller's own; ``full: true`` re-reads the whole last 30
    days instead of continuing from where the last sync ended (to fill a gap),
    and is not skipped for following a sync within five minutes.
    """
    person, refusal = _own_person(request)
    if refusal is not None:
        return refusal
    body = request.data if isinstance(request.data, dict) else {}
    shown = body.get('person_id')
    if shown not in (None, '') and str(shown).strip() != str(person.person_id):
        return Response({'error': 'WHOOP sync writes to your own record only.'},
                        status=status.HTTP_403_FORBIDDEN)
    code, payload = run_sync(person, request.user, full=body.get('full') is True)
    return Response(payload, status=code)


def _skin_temperature_deviations(person, samples, today):
    """The nights' skin temperature against the wearer's own baseline, as samples.

    WHOOP reports the temperature; Oura and Garmin report its difference from
    the wearer's baseline, which is what the record's 30-day field holds
    (#3375). The baseline is taken from the nights already stored and the ones
    in *samples*, a night just read standing in place of its stored value. Every
    night of the last ``INITIAL_DAYS`` is worked out, not only the ones this
    sync read, so nights stored before this was done get theirs at the next
    sync; a night whose figure is already stored is skipped by the writer.
    """
    low, high = WEARABLE_ARTIFACT_BOUNDS['skin_temperature']
    read = {sample.date: sample.value for sample in samples
            if sample.metric_key == 'skin_temperature' and low <= sample.value <= high}
    since = whoop_oauth.sync_window(None, today)[0]
    code = wearable_rows.device_codes('whoop', ['skin_temperature']).get('skin_temperature')
    nights = {}
    if code is not None:
        span = (since - timedelta(days=BASELINE_DAYS), today + timedelta(days=1))
        for _table, _row_id, day, value, _type_id, under_code in wearable_rows.existing_rows(
                person, code, span):
            # Only WHOOP's own nights: a row at the same concept from another
            # source is not this wearer's wrist.
            if under_code and value is not None and low <= float(value) <= high:
                nights[day] = float(value)
    nights.update(read)
    return skin_temperature_deviations(nights, since)


def _withdraw_unfounded_deviations(person, worked_out, today):
    """Delete the stored deviations of the window's nights that have none now.

    The writer replaces a night's figure when it is given another; it is given
    nothing for a night whose temperature was since flagged entered in error or
    deleted, or whose baseline no longer has its nights, so that night's
    figure would stay in the record's 30-day mean with nothing under it. Only
    rows this sync's own arithmetic wrote: an importer's row under WHOOP's
    deviation code. Returns how many went.
    """
    code = wearable_rows.device_codes('whoop', ['skin_temperature_deviation']).get(
        'skin_temperature_deviation')
    if code is None:
        return 0
    since = whoop_oauth.sync_window(None, today)[0]
    founded = {sample.date for sample in worked_out}
    unfounded = {}
    for table, row_id, day, _value, type_id, under_code in wearable_rows.existing_rows(
            person, code, (since, today + timedelta(days=1))):
        if under_code and type_id == WEARABLE_TYPE_CONCEPT_ID and day not in founded:
            unfounded.setdefault(table, []).append(row_id)
    withdrawn = 0
    with suppress_patient_record_refresh():
        for table, row_ids in unfounded.items():
            model, pk = wearable_rows.TABLES[table][:2]
            withdrawn += model.objects.filter(person=person, **{f'{pk}__in': row_ids}).delete()[0]
    if withdrawn:
        wearable_rows.prune_inventory(person)
    return withdrawn


def run_sync(person, uploaded_by, *, full=False, budget=None):
    """One sync of *person*'s WHOOP account: ``(HTTP status, payload)``.

    What the ``sync`` route answers with, and what the background sync
    (``patient_portal.tasks.sync_whoop_account``) runs on a worker, where
    *budget* is longer than a web request's. The caller has already decided
    that this person may be synced."""
    from .views import PatientRecordViewSet

    if not record_permitted(person):
        return 403, {'error': RECORD_OFF}
    row = WhoopConnection.objects.filter(person=person).first()
    if row is None:
        return 404, {'error': 'No WHOOP account is connected.', 'connected': False}
    if not full and whoop_oauth.recently_synced(row):
        return 200, {'skipped': 'recent', 'samples_created': 0, 'replaced': 0,
                     'last_sync_at': row.last_sync_at.isoformat()}
    if not whoop_oauth.configured():
        return 503, {'error': whoop_oauth.NOT_CONFIGURED}

    # One deadline for the whole sync: the refresh and the read share it.
    deadline = time.monotonic() + (budget or whoop_oauth.BUDGET_SECONDS)
    today = timezone.now().date()
    start, end = whoop_oauth.sync_window(None if full else row.synced_through, today)
    try:
        # The refresh, if one is due, commits on its own before the read: it
        # retires the old refresh token at WHOOP.
        access = whoop_oauth.fresh_access_token(person)
        if access is None:
            return 404, {'error': 'No WHOOP account is connected.', 'connected': False}
        fetched = whoop_oauth.fetch_days(access, start, end, deadline=deadline)
    except whoop_oauth.WhoopOAuthError as exc:
        logger.info('whoop_sync_refused person_id=%s status=%s upstream=%s',
                    person.person_id, exc.status, exc.upstream)
        return exc.status, {'error': exc.message, 'reconnect': exc.status == 409}

    # WHOOP is asked for a wider span of instants than the days wanted (a day
    # is a local day): a day outside the window may be read in part, and a
    # part must not replace that day's total. Only the early edge can be a
    # part; a day after the server's (UTC) today is this morning for somebody
    # east of it, and nothing lies in the future.
    samples = [sample for sample in samples_from_records(fetched.documents)
               if sample.date >= start]
    label = f'WHOOP sync {today:%Y-%m}'
    result = {'samples_created': 0, 'duplicates_skipped': 0, 'replaced': 0}
    with transaction.atomic():
        # One wearable write per patient at a time, the record first and then
        # the person, the order every writer that takes both takes (#3027), and
        # the record asked again: seconds have passed at WHOOP.
        lock_patient_rows(person)
        if not record_permitted(person):
            return 403, {'error': RECORD_OFF}
        # The connection this read was made for, still: the patient may have
        # disconnected, or connected another account (the row is reused, so
        # its pk is the same), while WHOOP was being read. Locked after the
        # person, the order the callback takes them in.
        live = WhoopConnection.objects.select_for_update().filter(
            pk=row.pk, connected_at=row.connected_at).first()
        if live is None:
            return 409, {'error': whoop_oauth.CHANGED, 'reconnect': False}
        workouts.store(person, workouts.from_whoop(fetched.documents.get('workout') or ()))
        # Under the patient's lock, so the stored nights are the ones this write follows.
        # Worked out here, not read from WHOOP, so they are not in ``samples_read``.
        worked_out = _skin_temperature_deviations(person, samples, today)
        if samples or worked_out:
            written = PatientRecordViewSet()._write_wearable_samples(
                uploaded_by, person, 'whoop', samples + worked_out, label, True)
            if isinstance(written, Response):
                # The server cannot store wearable rows at all (its type
                # concept is missing).
                logger.error('whoop_sync_unstorable status=%s', written.status_code)
                return 503, {'error': 'Your WHOOP data could not be stored.'}
            result = written
            _fold_history(person, label, result, 'whoop')
        withdrawn = _withdraw_unfounded_deviations(person, worked_out, today)
        update = {}
        if not fetched.incomplete:
            # Only a read that finished counts as a sync: "Sync again for the
            # rest" must not be answered "up to date".
            update['last_sync_at'] = timezone.now()
            # A kind WHOOP refused (a scope switched off)
            # leaves its days unread: the window stays where it was, so they
            # are read once WHOOP allows them.
            if not fetched.unavailable:
                update['synced_through'] = end
        if update:
            WhoopConnection.objects.filter(pk=live.pk).update(**update)

    # A sync that stored nothing new can still have settled earlier rows
    # (#2835). Re-derived off the request where a worker exists: a bulk-loaded
    # record takes longer than what is left of the request, and the rows are
    # committed already.
    if (result.get('samples_created') or result.get('replaced') or result.get('settled_rows')
            or withdrawn):
        _derive(person, source='whoop_sync')
    result.update({
        'start_date': start.isoformat(),
        'end_date': end.isoformat(),
        'unavailable': fetched.unavailable,
        'incomplete': fetched.incomplete,
        # What WHOOP sent, by kind, and how many daily values this site could
        # read from it: counts only, so an empty sync can be told apart from
        # one whose documents were not in a shape the reader knows.
        'documents_returned': {kind: len(items) for kind, items in fetched.documents.items()},
        'samples_read': len(samples),
    })
    logger.info('whoop_sync_read person_id=%s documents=%s samples=%s unavailable=%s incomplete=%s',
                person.pk, result['documents_returned'], len(samples), fetched.unavailable,
                fetched.incomplete)
    result.setdefault('unmapped_samples', 0)
    result.setdefault('unmapped_metrics', [])
    return 200, result
