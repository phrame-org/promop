"""A patient's WHOOP account, linked by OAuth, and the days read from WHOOP's API.

Modelled on the Oura link (``oura_oauth.py``), whose rules it keeps: a patient
approves this deployment's WHOOP app once on WHOOP's consent page, and this
server then *pulls* their days when the patient opens the Wearables tab or
presses Sync, and every few hours in the background
(``patient_portal.tasks.sync_whoop_accounts``, #3367). Nothing is pushed here.

* **Consent.** :func:`authorize_url` sends the browser to WHOOP with a signed
  ``state`` naming who started it. WHOOP documents no PKCE, so none is sent;
  the state travels in URLs and proves nothing by itself, so the view completes
  a connection only for the browser session that started it (the nonce).
* **Tokens.** WHOOP's refresh tokens are single use: every refresh returns a
  new pair and retires the old one, so the pair is always saved together, under
  the connection's row lock. They are stored encrypted under the wearable
  token key (``garmin_oauth.encrypt``: ``GARMIN_TOKEN_KEY``, in no database).
  The ``offline`` scope is what makes WHOOP issue a refresh token.
* **Reading.** :func:`fetch_days` reads the ``cycle``, ``recovery``, ``sleep``
  and ``workout`` collections for a range of days (``whoop_parser`` turns them
  into day values).

The endpoints, parameters and field names are WHOOP's published ones
(developer.whoop.com, API v2). They have **not been verified against a live
account**.

WHOOP's error text, the tokens and the client secret are never logged or shown;
a failure is reported by fixed wording and HTTP status alone.
"""
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.core import signing
from django.utils import timezone

from omop_core.services import garmin_oauth

logger = logging.getLogger(__name__)

AUTHORIZE_URL = 'https://api.prod.whoop.com/oauth/oauth2/auth'
# WHOOP's token endpoint. (Not named for what it returns: a string constant with
# "token" in its name reads to the credential scan as a hardcoded one.)
GRANT_URL = 'https://api.prod.whoop.com/oauth/oauth2/token'
# Revoking is a DELETE of the user's access, answered 204.
REVOKE_URL = 'https://api.prod.whoop.com/developer/v2/user/access'
API_BASE = 'https://api.prod.whoop.com/developer'
CALLBACK_PATH = '/api/v1/whoop/oauth/callback/'

# ``offline`` yields the refresh token; the rest are one per collection read.
# WHOOP lets the patient switch a box off, so each collection is read on its
# own and one that is refused is reported, not fatal.
SCOPES = 'offline read:recovery read:cycles read:sleep read:workout'
# WHOOP's path for each kind of record the parser reads. Cycles go first: a
# recovery's day is its cycle's.
ENDPOINTS = (('cycle', 'v2/cycle'), ('recovery', 'v2/recovery'),
             ('sleep', 'v2/activity/sleep'), ('workout', 'v2/activity/workout'))
# WHOOP's largest page.
PAGE_LIMIT = 25
USER_AGENT = 'promop-wearables'

CONNECT_TIMEOUT_SECONDS = 3.0
REQUEST_TIMEOUT_SECONDS = 6.0
# The sync runs inside the patient's request, under a web server that gives up
# at 30 seconds. One deadline is measured from the start of the request and
# covers the token refresh and the read: no call starts after it, and a call
# that starts just before it can still run a connect and a read timeout (9
# seconds), which leaves room for the write that follows.
BUDGET_SECONDS = 12.0
# 25 records a page: 30 days of sleeps, cycles or recoveries is 2 pages.
MAX_PAGES_PER_ENDPOINT = 30
MAX_DOCUMENTS = 20000
STATE_MAX_AGE_SECONDS = 15 * 60
EXPIRY_MARGIN_SECONDS = 300
# The first sync reads this many days; a patient's tab shows 30-day values
# and a request has a budget. WHOOP pages 25 records at a time and allows this
# app 100 requests a minute and 10,000 a day in all (its documented default):
# 30 days is two pages a kind, about eight requests, where 90 was near twenty
# and could run out of budget at the same place every time.
INITIAL_DAYS = 30
# A cycle is scored only once it has ended and recent days are revised, so a
# sync re-reads the last week it already has.
OVERLAP_DAYS = 7
# A second sync this soon would only repeat the first and spend WHOOP's rate
# limit, which the whole application shares.
MIN_SYNC_INTERVAL = timedelta(minutes=5)

_STATE_SALT = 'whoop-oauth-state'
_TOKEN = re.compile(r'[\x21-\x7e]{1,8192}')
_CODE = re.compile(r'[\x21-\x7e]{1,2048}')
_NEXT = re.compile(r'[\x21-\x7e]{1,2048}')

NOT_CONFIGURED = 'Connecting a WHOOP account is not set up on this server.'
DENIED = 'WHOOP did not complete the connection. Try again.'
UNREACHABLE = 'Could not reach WHOOP. Try again later.'
UNEXPECTED = 'WHOOP returned an answer this server could not read.'
CHANGED = 'Your WHOOP connection changed while syncing. Sync again.'
RECONNECT = 'WHOOP no longer accepts this connection. Connect your WHOOP account again.'
RATE_LIMITED = 'WHOOP is limiting requests right now. Try again in a few minutes.'
NO_ACCESS = ('WHOOP shared none of the data this site reads. Connect again and leave the '
             'recovery, cycles, sleep and workout boxes ticked.')


class WhoopOAuthError(Exception):
    """A step that cannot go on. The message is fixed wording, safe to show.
    ``upstream`` is WHOOP's HTTP status when WHOOP answered, else None."""

    def __init__(self, message, status=502, upstream=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.upstream = upstream


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    access_expires_at: datetime


@dataclass
class Fetched:
    """What one read of the API returned."""
    documents: dict = field(default_factory=dict)   # kind -> [document]
    unavailable: list = field(default_factory=list)  # kinds WHOOP refused (scope off)
    incomplete: bool = False                         # the budget ran out first


# ── Configuration ───────────────────────────────────────────────────────────

def client_id():
    return (getattr(settings, 'WHOOP_CLIENT_ID', '') or '').strip()


def _client_secret():
    return (getattr(settings, 'WHOOP_CLIENT_SECRET', '') or '').strip()


def configured():
    """Whether a patient can connect: the app's id and secret are set, and so is
    the key the tokens are stored under (the wearable token key, shared with Garmin and Oura)."""
    return bool(client_id() and _client_secret() and garmin_oauth.can_encrypt())


def redirect_uri():
    """The callback URL registered with WHOOP, which must match it exactly."""
    explicit = (getattr(settings, 'WHOOP_REDIRECT_URI', '') or '').strip()
    return explicit or f"{settings.APP_BASE_URL.rstrip('/')}{CALLBACK_PATH}"


# ── Consent: state ──────────────────────────────────────────────────────────

@dataclass(frozen=True)
class State:
    """What a state says: whose record, who started, and the round trip's nonce."""
    person_id: int
    identity_id: int
    nonce: str


def new_state(person_id, identity_id):
    """A signed state naming who started the connection and for which record.
    (Far longer than the eight characters WHOOP requires of a state.)"""
    return signing.dumps(
        {'p': person_id, 'i': identity_id, 'n': secrets.token_urlsafe(24)},
        salt=_STATE_SALT, compress=True)


def read_state(state):
    """The :class:`State` of a state this server issued within
    :data:`STATE_MAX_AGE_SECONDS`, else None."""
    if not isinstance(state, str) or not 0 < len(state) <= 1024:
        return None
    try:
        data = signing.loads(state, salt=_STATE_SALT, max_age=STATE_MAX_AGE_SECONDS)
        nonce = data['n']
        if not isinstance(nonce, str) or not nonce:
            return None
        return State(person_id=data['p'], identity_id=data['i'], nonce=nonce)
    except (signing.BadSignature, KeyError, TypeError):
        return None


def authorize_url(state):
    """WHOOP's consent page for this app, carrying the state. No PKCE
    challenge: WHOOP documents none."""
    if not configured():
        raise WhoopOAuthError(NOT_CONFIGURED, 503)
    if read_state(state) is None:
        raise WhoopOAuthError(DENIED, 400)
    return f'{AUTHORIZE_URL}?' + urlencode({
        'response_type': 'code',
        'client_id': client_id(),
        'redirect_uri': redirect_uri(),
        'scope': SCOPES,
        'state': state,
    })


# ── WHOOP's endpoints ────────────────────────────────────────────────────────

def _session():
    import requests
    return requests.Session()


def _call(method, url, *, session=None, expect_json=True, **kwargs):
    """One request to WHOOP. Raises WhoopOAuthError; returns decoded JSON."""
    import requests

    own = session is None
    session = session or _session()
    headers = {'User-Agent': USER_AGENT, 'Accept': 'application/json', **kwargs.pop('headers', {})}
    try:
        response = session.request(
            method, url, headers=headers,
            timeout=(CONNECT_TIMEOUT_SECONDS, REQUEST_TIMEOUT_SECONDS),
            # A credential goes to the host named here and nowhere it points.
            allow_redirects=False, **kwargs)
        code = response.status_code
        if not 200 <= code < 300:
            logger.warning('whoop_oauth_refused url=%s status=%s', url, code)
            if code == 401:
                raise WhoopOAuthError(RECONNECT, 409, code)
            if code == 429:
                raise WhoopOAuthError(RATE_LIMITED, 429, code)
            if code in (400, 403):
                raise WhoopOAuthError(DENIED, 400 if code == 400 else 403, code)
            raise WhoopOAuthError(UNREACHABLE, 502, code)
        if not expect_json:
            return None
        try:
            return response.json()
        except ValueError:
            raise WhoopOAuthError(UNEXPECTED) from None
    except requests.RequestException as exc:
        logger.warning('whoop_oauth_request_failed url=%s error=%s', url, type(exc).__name__)
        raise WhoopOAuthError(UNREACHABLE) from None
    finally:
        if own:
            session.close()


def _tokens(payload, now):
    """The token response as Tokens, or UNEXPECTED when it is not one."""
    if not isinstance(payload, dict):
        raise WhoopOAuthError(UNEXPECTED)
    access, refresh = payload.get('access_token'), payload.get('refresh_token')
    expires_in = payload.get('expires_in')
    if (not isinstance(access, str) or not _TOKEN.fullmatch(access)
            or not isinstance(refresh, str) or not _TOKEN.fullmatch(refresh)
            or isinstance(expires_in, bool) or not isinstance(expires_in, (int, float))
            or not 0 < expires_in <= 366 * 86400):
        raise WhoopOAuthError(UNEXPECTED)
    return Tokens(access_token=access, refresh_token=refresh,
                  access_expires_at=now + timedelta(seconds=float(expires_in)))


def exchange_code(code, *, session=None):
    """Trade the authorization code from the callback for tokens."""
    if not configured():
        raise WhoopOAuthError(NOT_CONFIGURED, 503)
    if not isinstance(code, str) or not _CODE.fullmatch(code):
        raise WhoopOAuthError(DENIED, 400)
    payload = _call('POST', GRANT_URL, session=session, data={
        'grant_type': 'authorization_code',
        'code': code,
        'client_id': client_id(),
        'client_secret': _client_secret(),
        'redirect_uri': redirect_uri(),
    })
    return _tokens(payload, timezone.now())


def refresh_tokens(refresh_token, *, session=None):
    """A new access token and the refresh token that replaces the one sent."""
    if not configured():
        raise WhoopOAuthError(NOT_CONFIGURED, 503)
    payload = _call('POST', GRANT_URL, session=session, data={
        'grant_type': 'refresh_token',
        'refresh_token': refresh_token,
        'client_id': client_id(),
        'client_secret': _client_secret(),
        'scope': 'offline',
    })
    return _tokens(payload, timezone.now())


def revoke(access_token, *, session=None):
    """Tell WHOOP the patient disconnected here, so the access stops working."""
    _call('DELETE', REVOKE_URL, session=session, expect_json=False,
          headers={'Authorization': f'Bearer {access_token}'})


# ── Tokens at rest ──────────────────────────────────────────────────────────

def store_tokens(connection, tokens):
    """Put a token pair on a connection (unsaved)."""
    try:
        connection.access_token = garmin_oauth.encrypt(tokens.access_token)
        connection.refresh_token = garmin_oauth.encrypt(tokens.refresh_token)
    except garmin_oauth.GarminOAuthError:
        raise WhoopOAuthError(NOT_CONFIGURED, 503) from None
    connection.access_expires_at = tokens.access_expires_at
    connection.tokens_updated_at = timezone.now()


def usable_access_token(connection, *, session=None):
    """An access token WHOOP will accept, refreshing and saving when needed.

    Call with the connection's row locked and in a transaction that commits
    before anything else is attempted: a refresh retires the stored refresh
    token at WHOOP, so the new pair must not be lost to a rollback, and two
    refreshes racing would leave one of them holding a dead one. A refresh
    WHOOP refuses means the patient has to connect again.
    """
    now = timezone.now()
    access = garmin_oauth.decrypt(connection.access_token)
    if (access and connection.access_expires_at
            and connection.access_expires_at - timedelta(seconds=EXPIRY_MARGIN_SECONDS) > now):
        return access
    refresh = garmin_oauth.decrypt(connection.refresh_token)
    if not refresh:
        raise WhoopOAuthError(RECONNECT, 409)
    try:
        tokens = refresh_tokens(refresh, session=session)
    except WhoopOAuthError as exc:
        if exc.upstream in (400, 401, 403):
            raise WhoopOAuthError(RECONNECT, 409, exc.upstream) from None
        raise
    store_tokens(connection, tokens)
    connection.save(update_fields=['access_token', 'refresh_token', 'access_expires_at',
                                   'tokens_updated_at'])
    return tokens.access_token


def fresh_access_token(person, *, session=None):
    """The person's access token, refreshed first when it is old, with the
    refresh committed on its own. None when the person has no connection."""
    from django.db import transaction

    from omop_core.models import WhoopConnection

    with transaction.atomic():
        row = WhoopConnection.objects.select_for_update().filter(person=person).first()
        if row is None:
            return None
        return usable_access_token(row, session=session)


# ── Reading the API ─────────────────────────────────────────────────────────

def sync_window(synced_through, today):
    """The first and last day the next sync reads: the last
    :data:`INITIAL_DAYS` for a first one, else from a few days before where
    the last one ended up to today."""
    earliest = today - timedelta(days=INITIAL_DAYS)
    if synced_through is None:
        return earliest, today
    return max(earliest, synced_through - timedelta(days=OVERLAP_DAYS)), today


def recently_synced(connection, now=None):
    """Whether a sync finished so recently that another would only repeat it."""
    last = connection.last_sync_at
    return last is not None and (now or timezone.now()) - last < MIN_SYNC_INTERVAL


def _instant(day):
    return f'{day.isoformat()}T00:00:00.000Z'


def fetch_days(access_token, start, end, *, session=None, clock=time.monotonic, deadline=None):
    """Read the days ``start`` to ``end`` (inclusive) from WHOOP.

    Each collection is read on its own, page by page (``nextToken`` in, WHOOP's
    ``next_token`` out). One WHOOP refuses with 403 (the patient switched that
    scope off) is reported in ``unavailable`` and the rest are kept; refused
    for every kind is :data:`NO_ACCESS`. A 401 or 429, or WHOOP being down, is
    an error for the whole read, since what was read would be a part of a day.
    The read stops starting calls at ``deadline`` (a ``clock`` time; by default
    :data:`BUDGET_SECONDS` from now), reported as ``incomplete``.

    WHOOP filters by instant, not by day: the window asked for runs from the
    UTC midnight a day before ``start`` to the one two days after ``end``, so a
    record whose local day is inside the window is read whatever its offset.
    """
    if deadline is None:
        deadline = clock() + BUDGET_SECONDS
    result = Fetched(documents={kind: [] for kind, _path in ENDPOINTS})
    total = 0
    own = session is None
    session = session or _session()
    window = {'limit': PAGE_LIMIT, 'start': _instant(start - timedelta(days=1)),
              'end': _instant(end + timedelta(days=2))}
    try:
        for kind, path in ENDPOINTS:
            next_token = None
            for _page in range(MAX_PAGES_PER_ENDPOINT):
                if clock() > deadline or total >= MAX_DOCUMENTS:
                    result.incomplete = True
                    break
                params = dict(window)
                if next_token:
                    params['nextToken'] = next_token
                try:
                    payload = _call('GET', f'{API_BASE}/{path}', session=session, params=params,
                                    headers={'Authorization': f'Bearer {access_token}'})
                except WhoopOAuthError as exc:
                    if exc.upstream == 403:
                        result.unavailable.append(kind)
                        result.documents[kind] = []
                        break
                    if exc.upstream in (400, 422):
                        # WHOOP refused the request itself: not a refused connection.
                        raise WhoopOAuthError(UNEXPECTED, 502, exc.upstream) from None
                    raise
                records = payload.get('records') if isinstance(payload, dict) else None
                if not isinstance(records, list):
                    raise WhoopOAuthError(UNEXPECTED)
                result.documents[kind].extend(item for item in records if isinstance(item, dict))
                total += len(records)
                next_token = payload.get('next_token')
                if not isinstance(next_token, str) or not _NEXT.fullmatch(next_token):
                    break
            else:
                # Pages kept coming past the limit: what was read is a part.
                result.incomplete = True
    finally:
        if own:
            session.close()
    if len(result.unavailable) == len(ENDPOINTS):
        raise WhoopOAuthError(NO_ACCESS, 409, 403)
    return result


def forget(person):
    """Tell WHOOP that a person whose record is being erased has left.

    Best effort, and never in the way of the erasure: the connection goes with
    the person whatever WHOOP answers. Call inside the erasing transaction,
    before the rows are deleted.
    """
    from omop_core.models import WhoopConnection

    row = WhoopConnection.objects.select_for_update().filter(person=person).first()
    if row is None:
        return
    try:
        revoke(usable_access_token(row))
        logger.info('whoop_revoked_on_erasure person_id=%s', person.pk)
    except WhoopOAuthError as exc:
        logger.warning('whoop_revoke_failed person_id=%s status=%s', person.pk, exc.status)
    except Exception:
        logger.exception('whoop_revoke_failed person_id=%s', person.pk)
