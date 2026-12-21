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
# deployment's app shares: 100 requests a minute and 10,000 a day. A sync is
# four requests (eight for a first one), so accounts are queued further apart
# and fewer to a round than Oura's.

WHOOP_DISPATCH_LOCK = 'whoop-background-sync-dispatch'
WHOOP_DISPATCH_LOCK_SECONDS = 10 * 60
# An account WHOOP refused is left alone this long: its patient has to connect again.
WHOOP_RECONNECT_WAIT_SECONDS = 24 * 3600
# A worker is not holding a browser: enough for the 30 days of a first sync.
WHOOP_BACKGROUND_BUDGET_SECONDS = 45.0
# Twelve accounts a minute: under fifty requests a minute for later syncs and
# under a hundred if every one were a first.
WHOOP_DISPATCH_SPACING_SECONDS = 5


def _whoop_wait_key(connection_id) -> str:
    return f'whoop-background-sync-wait:{connection_id}'


@shared_task(name='patient_portal.sync_whoop_accounts')
def sync_whoop_accounts_task() -> int:
    """Queue a sync for every connected WHOOP account not read lately. Returns how many."""
    import logging
    from datetime import timedelta

    from django.conf import settings
    from django.core.cache import cache
    from django.db.models import F, Q
    from django.utils import timezone

    from omop_core.models import WhoopConnection
    from omop_core.services import whoop_oauth

    hours = settings.WHOOP_BACKGROUND_SYNC_HOURS
    if hours <= 0:
        return 0
    if not whoop_oauth.configured():
        # The worker needs the WHOOP app's id and secret and the token key, as the web service does.
        logging.getLogger(__name__).warning('whoop_background_sync skipped=not_configured')
        return 0
    if not cache.add(WHOOP_DISPATCH_LOCK, 1, timeout=WHOOP_DISPATCH_LOCK_SECONDS):
        return 0
    due = timezone.now() - timedelta(hours=hours)
    ids = list(WhoopConnection.objects
               .filter(Q(last_sync_at__isnull=True) | Q(last_sync_at__lt=due))
               # Never read first, then the longest unread.
               .order_by(F('last_sync_at').asc(nulls_first=True), 'pk')
               .values_list('pk', flat=True)[:settings.WHOOP_BACKGROUND_SYNC_MAX_ACCOUNTS])
    for position, pk in enumerate(ids):
        sync_whoop_account_task.apply_async(args=[pk], countdown=position * WHOOP_DISPATCH_SPACING_SECONDS)
    return len(ids)


@shared_task(name='patient_portal.sync_whoop_account')
def sync_whoop_account_task(connection_id: int) -> str:
    """Read one connected account's days from WHOOP and store them.

    The same sync the patient's own "Sync now" runs (``run_sync``), with a
    worker's time instead of a web request's. Returns a word for the outcome;
    nothing of the patient's is logged or returned.

    Only for the account that connected it, while that account is active and
    still this record's patient: a record handed to another account does not
    go on being fed by its earlier patient's band."""
    import logging

    from django.core.cache import cache

    from omop_core.models import WhoopConnection
    from patient_portal.api.whoop_oauth import run_sync
    from patient_portal.models import PatientUser

    log = logging.getLogger(__name__)
    row = WhoopConnection.objects.select_related('person', 'connected_by').filter(pk=connection_id).first()
    if row is None:
        return 'gone'
    owner = row.connected_by
    if owner is None or not owner.is_active \
            or not PatientUser.objects.filter(identity=owner, person=row.person).exists():
        outcome = 'unlinked'
    elif cache.get(_whoop_wait_key(connection_id)) == row.connected_at.isoformat():
        outcome = 'reconnect-wait'
    else:
        code, payload = run_sync(row.person, owner, budget=WHOOP_BACKGROUND_BUDGET_SECONDS)
        if code == 200:
            outcome = payload.get('skipped') or ('incomplete' if payload.get('incomplete') else 'synced')
        elif payload.get('reconnect'):
            # The patient has to connect again; the tab says so when they open
            # it. Connecting again changes connected_at, which ends the wait.
            cache.set(_whoop_wait_key(connection_id), row.connected_at.isoformat(), WHOOP_RECONNECT_WAIT_SECONDS)
            outcome = 'reconnect'
        else:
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
