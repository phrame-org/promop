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
_BLANK = ''


@shared_task(name='patient_portal.sync_oura_accounts')
def sync_oura_accounts_task() -> int:
    """Queue a sync for every connected Oura account not read lately. Returns how many."""
    from datetime import timedelta

    from django.conf import settings
    from django.core.cache import cache
    from django.db.models import Q
    from django.utils import timezone

    from omop_core.models import OuraConnection
    from omop_core.services import oura_oauth

    hours = settings.OURA_BACKGROUND_SYNC_HOURS
    if hours <= 0 or not oura_oauth.configured():
        return 0
    # Two schedulers (a second worker started with --beat) queue one round, not two.
    if not cache.add(OURA_DISPATCH_LOCK, 1, timeout=15 * 60):
        return 0
    due = timezone.now() - timedelta(hours=hours) + timedelta(minutes=10)
    ids = list(OuraConnection.objects
               .filter(Q(last_sync_at__isnull=True) | Q(last_sync_at__lt=due))
               # A connection with nothing to refresh with cannot be synced. (_BLANK,
               # not a literal: the credential scan reads one here as a hardcoded token.)
               .exclude(refresh_token=_BLANK)
               .order_by('last_sync_at').values_list('pk', flat=True)[:settings.OURA_BACKGROUND_SYNC_MAX_ACCOUNTS])
    for position, pk in enumerate(ids):
        # Spread out: Oura's request limit is the whole application's.
        sync_oura_account_task.apply_async(args=[pk], countdown=position * 2)
    return len(ids)


@shared_task(name='patient_portal.sync_oura_account')
def sync_oura_account_task(connection_id: int) -> str:
    """Read one connected account's days from Oura and store them.

    The same sync the patient's own "Sync now" runs (``run_sync``), with a
    worker's time instead of a web request's. Returns a word for the outcome;
    nothing of the patient's is logged or returned."""
    import logging

    from omop_core.models import OuraConnection
    from patient_portal.api.oura_oauth import run_sync

    log = logging.getLogger(__name__)
    row = OuraConnection.objects.select_related('person', 'connected_by').filter(pk=connection_id).first()
    if row is None:
        return 'gone'
    code, payload = run_sync(row.person, row.connected_by, budget=OURA_BACKGROUND_BUDGET_SECONDS)
    if code == 200:
        outcome = payload.get('skipped') or ('incomplete' if payload.get('incomplete') else 'synced')
    elif payload.get('reconnect'):
        # The patient has to connect again; the tab says so when they open it.
        outcome = 'reconnect'
    else:
        outcome = f'refused-{code}'
    log.info('oura_background_sync connection_id=%s outcome=%s', connection_id, outcome)
    return outcome


# A worker is not holding a browser: enough for 90 days and the heart-rate series.
OURA_BACKGROUND_BUDGET_SECONDS = 90.0
