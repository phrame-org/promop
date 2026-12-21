"""Celery tasks of the patient portal."""
from celery import shared_task


@shared_task(name='patient_portal.apply_record_mapping')
def apply_record_mapping_task(response_id: str) -> None:
    """Write a submitted questionnaire response into its patient's record
    (patient_portal.survey_record_mapping), off the request that submitted it."""
    from patient_portal.survey_record_mapping import run_response

    run_response(response_id)


@shared_task(name='patient_portal.send_password_reset', bind=True, max_retries=3)
def send_password_reset_task(self, identity_id: int, by_administrator: bool) -> None:
    """Email a password-reset link, off the request that asked for it, so its
    response time does not say whether the account exists
    (patient_portal.api.password_reset.queue_password_reset). A mail provider
    that fails is tried again, three times over about seven minutes; the
    link's token stays valid for days."""
    from patient_portal.api.password_reset import PasswordResetEmailError, send_password_reset_to

    try:
        send_password_reset_to(identity_id, by_administrator=by_administrator, raise_on_failure=True)
    except PasswordResetEmailError as exc:
        raise self.retry(exc=exc, countdown=60 * 2 ** self.request.retries)


# ── Oura in the background ──────────────────────────────────────────────────
# A connected Oura account is read on a schedule, so a patient's days are here
# without the Wearables tab being opened (Celery beat runs the first task; see
# CELERY_BEAT_SCHEDULE). Each account is its own task: one slow or refused
# account holds up nobody else's.

OURA_DISPATCH_LOCK = 'oura-background-sync-dispatch'
# Beat asks every quarter hour, so a worker restarted often (a deploy restarts
# beat's clock) still gets a round; which accounts are due is their last sync's
# business, not beat's. The lock keeps two schedulers to one round.
OURA_DISPATCH_LOCK_SECONDS = 10 * 60
# An account Oura refused is left alone this long: its patient has to connect
# again, and asking Oura every round would not change that.
OURA_RECONNECT_WAIT_SECONDS = 24 * 3600
# A worker is not holding a browser: enough for 90 days and the heart-rate series.
OURA_BACKGROUND_BUDGET_SECONDS = 90.0


def _oura_wait_key(connection_id) -> str:
    return f'oura-background-sync-wait:{connection_id}'


@shared_task(name='patient_portal.sync_oura_accounts')
def sync_oura_accounts_task() -> int:
    """Queue a sync for every connected Oura account not read lately. Returns how many."""
    import logging
    from datetime import timedelta

    from django.conf import settings
    from django.core.cache import cache
    from django.db.models import F, Q
    from django.utils import timezone

    from omop_core.models import OuraConnection
    from omop_core.services import oura_oauth

    hours = settings.OURA_BACKGROUND_SYNC_HOURS
    if hours <= 0:
        return 0
    if not oura_oauth.configured():
        # The worker needs the Oura app's id and secret and the token key, as the web service does.
        logging.getLogger(__name__).warning('oura_background_sync skipped=not_configured')
        return 0
    if not cache.add(OURA_DISPATCH_LOCK, 1, timeout=OURA_DISPATCH_LOCK_SECONDS):
        return 0
    due = timezone.now() - timedelta(hours=hours)
    ids = list(OuraConnection.objects
               .filter(Q(last_sync_at__isnull=True) | Q(last_sync_at__lt=due))
               # Never read first, then the longest unread.
               .order_by(F('last_sync_at').asc(nulls_first=True), 'pk')
               .values_list('pk', flat=True)[:settings.OURA_BACKGROUND_SYNC_MAX_ACCOUNTS])
    for position, pk in enumerate(ids):
        # Spread out: Oura's request limit is the whole application's.
        sync_oura_account_task.apply_async(args=[pk], countdown=position * 2)
    return len(ids)


@shared_task(name='patient_portal.sync_oura_account')
def sync_oura_account_task(connection_id: int) -> str:
    """Read one connected account's days from Oura and store them.

    The same sync the patient's own "Sync now" runs (``run_sync``), with a
    worker's time instead of a web request's. Returns a word for the outcome;
    nothing of the patient's is logged or returned.

    Only for the account that connected it, while that account is active and
    still this record's patient: a record handed to another account does not
    go on being fed by its earlier patient's ring."""
    import logging

    from django.core.cache import cache

    from omop_core.models import OuraConnection
    from patient_portal.api.oura_oauth import run_sync
    from patient_portal.models import PatientUser

    log = logging.getLogger(__name__)
    row = OuraConnection.objects.select_related('person', 'connected_by').filter(pk=connection_id).first()
    if row is None:
        return 'gone'
    owner = row.connected_by
    if owner is None or not owner.is_active \
            or not PatientUser.objects.filter(identity=owner, person=row.person).exists():
        outcome = 'unlinked'
    elif cache.get(_oura_wait_key(connection_id)) == row.connected_at.isoformat():
        outcome = 'reconnect-wait'
    else:
        code, payload = run_sync(row.person, owner, budget=OURA_BACKGROUND_BUDGET_SECONDS)
        if code == 200:
            outcome = payload.get('skipped') or ('incomplete' if payload.get('incomplete') else 'synced')
        elif payload.get('reconnect'):
            # The patient has to connect again; the tab says so when they open
            # it. Connecting again changes connected_at, which ends the wait.
            cache.set(_oura_wait_key(connection_id), row.connected_at.isoformat(), OURA_RECONNECT_WAIT_SECONDS)
            outcome = 'reconnect'
        else:
            outcome = f'refused-{code}'
    log.info('oura_background_sync connection_id=%s outcome=%s', connection_id, outcome)
    return outcome


# ── WHOOP in the background ─────────────────────────────────────────────────
# As Oura above: WHOOP pushes nothing, so without this a connected account is
# read only while its patient has the Wearables tab or the phone app open
# (#3367). What differs is WHOOP's allowance, which every patient of this
# deployment's app shares, the ones syncing by hand included: 100 requests a
# minute and 10,000 a day. So, where Oura's round only spaces its tasks out:
#
# * an account's task runs no more often than WHOOP_DISPATCH_SPACING_SECONDS
#   on a worker (the task's rate limit), however late the worker gets to them;
# * a 429 stops the rest of the round (WHOOP_RATE_LIMIT_KEY);
# * an account that could not be read waits before it is queued again, so it
#   neither spends requests every round nor keeps a place at the head of one.

WHOOP_DISPATCH_LOCK = 'whoop-background-sync-dispatch'
WHOOP_DISPATCH_LOCK_SECONDS = 10 * 60
# A worker is not holding a browser: enough for the 30 days of a first sync.
WHOOP_BACKGROUND_BUDGET_SECONDS = 45.0
# Ten accounts a minute. A later sync is four requests (one page a kind) and a
# first one, or one after two weeks unread, eight to ten: forty a minute as a
# rule and a hundred at the very worst.
WHOOP_DISPATCH_SPACING_SECONDS = 6
# After WHOOP answers 429 nothing more is asked for this long: the minute's
# allowance has returned by then, and if it is the day's that is spent, each
# round costs one request to find out.
WHOOP_RATE_LIMIT_KEY = 'whoop-background-sync-rate-limited'
WHOOP_RATE_LIMIT_SECONDS = 10 * 60
# How long an account that could not be read is left alone. One that needs its
# patient (WHOOP refused the tokens, the record is off) waits a day; a failure
# that may pass (WHOOP down, a read that ran out of time) an hour. An account
# that is no longer its record's patient is not queued at all.
WHOOP_RECONNECT_WAIT_SECONDS = 24 * 3600
WHOOP_RETRY_WAIT_SECONDS = 3600


def _whoop_wait_key(connection_id) -> str:
    return f'whoop-background-sync-wait:{connection_id}'


@shared_task(name='patient_portal.sync_whoop_accounts')
def sync_whoop_accounts_task() -> int:
    """Queue a sync for every connected WHOOP account not read lately. Returns how many."""
    import logging
    from datetime import timedelta

    from django.conf import settings
    from django.core.cache import cache
    from django.db.models import Exists, F, OuterRef, Q
    from django.utils import timezone

    from omop_core.models import WhoopConnection
    from omop_core.services import whoop_oauth
    from patient_portal.models import PatientUser

    hours = settings.WHOOP_BACKGROUND_SYNC_HOURS
    if hours <= 0:
        return 0
    if not whoop_oauth.configured():
        # The worker needs the WHOOP app's id and secret and the token key, as the web service does.
        logging.getLogger(__name__).warning('whoop_background_sync skipped=not_configured')
        return 0
    if cache.get(WHOOP_RATE_LIMIT_KEY):
        return 0
    if not cache.add(WHOOP_DISPATCH_LOCK, 1, timeout=WHOOP_DISPATCH_LOCK_SECONDS):
        return 0
    due = timezone.now() - timedelta(hours=hours)
    rows = list(WhoopConnection.objects
                .filter(Q(last_sync_at__isnull=True) | Q(last_sync_at__lt=due))
                # Only for the account that connected it, while it is still
                # the record's patient (the task checks again when it runs).
                .filter(connected_by__is_active=True)
                .filter(Exists(PatientUser.objects.filter(
                    identity=OuterRef('connected_by'), person=OuterRef('person'))))
                # Never read first, then the longest unread.
                .order_by(F('last_sync_at').asc(nulls_first=True), 'pk')
                .values_list('pk', 'connected_at'))
    # Not the accounts that are waiting: they would fill the round's places
    # ahead of every account that can be read.
    waiting = cache.get_many([_whoop_wait_key(pk) for pk, _ in rows]) if rows else {}
    ids = [pk for pk, connected_at in rows
           if waiting.get(_whoop_wait_key(pk)) != connected_at.isoformat()
           ][:settings.WHOOP_BACKGROUND_SYNC_MAX_ACCOUNTS]
    for position, pk in enumerate(ids):
        sync_whoop_account_task.apply_async(args=[pk], countdown=position * WHOOP_DISPATCH_SPACING_SECONDS)
    return len(ids)


# The rate limit is what holds the pace: a countdown is only the earliest a
# task may start, and a worker that was busy would otherwise run every task
# that came due meanwhile at once. Celery keeps it per worker process.
@shared_task(name='patient_portal.sync_whoop_account',
             rate_limit=f'{60 // WHOOP_DISPATCH_SPACING_SECONDS}/m')
def sync_whoop_account_task(connection_id: int) -> str:
    """Read one connected account's days from WHOOP and store them.

    The same sync the patient's own "Sync now" runs (``run_sync``), with a
    worker's time instead of a web request's. Returns a word for the outcome;
    nothing of the patient's is logged or returned.

    Only for the account that connected it, while that account is active and
    still this record's patient: a record handed to another account does not
    go on being fed by its earlier patient's band."""
    import logging
    from datetime import timedelta

    from django.conf import settings
    from django.core.cache import cache
    from django.utils import timezone

    from omop_core.models import WhoopConnection
    from patient_portal.api.whoop_oauth import run_sync
    from patient_portal.models import PatientUser

    log = logging.getLogger(__name__)
    row = WhoopConnection.objects.select_related('person', 'connected_by').filter(pk=connection_id).first()
    if row is None:
        return 'gone'

    def wait(seconds):
        # Connecting again changes connected_at, which ends the wait.
        cache.set(_whoop_wait_key(connection_id), row.connected_at.isoformat(), seconds)

    owner = row.connected_by
    hours = settings.WHOOP_BACKGROUND_SYNC_HOURS
    if owner is None or not owner.is_active \
            or not PatientUser.objects.filter(identity=owner, person=row.person).exists():
        outcome = 'unlinked'
    elif cache.get(_whoop_wait_key(connection_id)) == row.connected_at.isoformat():
        outcome = 'waiting'
    elif cache.get(WHOOP_RATE_LIMIT_KEY):
        outcome = 'rate-limited'
    elif hours > 0 and row.last_sync_at and row.last_sync_at > timezone.now() - timedelta(hours=hours):
        # Read since it was queued (by its patient, or a task delivered twice).
        outcome = 'recent'
    else:
        code, payload = run_sync(row.person, owner, budget=WHOOP_BACKGROUND_BUDGET_SECONDS)
        if code == 200:
            outcome = payload.get('skipped') or ('incomplete' if payload.get('incomplete') else 'synced')
            if outcome == 'incomplete':
                wait(WHOOP_RETRY_WAIT_SECONDS)
        elif code == 429:
            # WHOOP's allowance is spent: this account is tried again next
            # round, and nobody else's is asked for until then.
            cache.set(WHOOP_RATE_LIMIT_KEY, 1, WHOOP_RATE_LIMIT_SECONDS)
            outcome = 'rate-limited'
        elif payload.get('reconnect'):
            # The patient has to connect again; the tab says so when they open it.
            wait(WHOOP_RECONNECT_WAIT_SECONDS)
            outcome = 'reconnect'
        else:
            # The record is off (403) waits for its patient; anything else may pass.
            wait(WHOOP_RECONNECT_WAIT_SECONDS if code == 403 else WHOOP_RETRY_WAIT_SECONDS)
            outcome = f'refused-{code}'
    log.info('whoop_background_sync connection_id=%s outcome=%s', connection_id, outcome)
    return outcome


@shared_task(name='patient_portal.garmin_backfill_type', bind=True, max_retries=6)
def garmin_backfill_type_task(self, person_id: int, kind: str, start: int, end: int) -> str:
    """Ask Garmin for one summary type of a patient's history (patient_portal.api.garmin_oauth.backfill).

    One type per task, queued a minute apart: Garmin answers 429 when an account
    asks for more history than its per-minute allowance. A 429 or a Garmin error
    is tried again after a minute and a half; a range Garmin already has (409)
    is done; any other refusal is logged and given up. Returns what happened.
    """
    import logging

    from django.db import transaction

    from omop_core.models import GarminConnection
    from omop_core.services import garmin_oauth

    logger = logging.getLogger(__name__)
    with transaction.atomic():
        row = GarminConnection.objects.select_for_update().filter(person_id=person_id).first()
        if row is None:
            return 'disconnected'
        try:
            access = garmin_oauth.usable_access_token(row)
        except garmin_oauth.GarminOAuthError:
            logger.warning('garmin_backfill_token person_id=%s kind=%s', person_id, kind)
            return 'no_token'
    try:
        garmin_oauth.request_backfill_type(access, kind, start, end)
    except garmin_oauth.GarminOAuthError as exc:
        upstream = exc.upstream
        if upstream == 409:
            return 'already_requested'
        if upstream == 429 or upstream is None or upstream >= 500:
            if self.request.retries < self.max_retries:
                raise self.retry(exc=exc, countdown=90)
            logger.warning('garmin_backfill_gave_up person_id=%s kind=%s upstream=%s', person_id, kind, upstream)
            return 'gave_up'
        logger.warning('garmin_backfill_refused person_id=%s kind=%s upstream=%s', person_id, kind, upstream)
        return 'refused'
    logger.info('garmin_backfill_requested person_id=%s kind=%s', person_id, kind)
    return 'requested'
