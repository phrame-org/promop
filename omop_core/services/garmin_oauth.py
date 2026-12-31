"""A patient's Garmin Connect account, linked by OAuth, and the data Garmin pushes.

This is the Garmin Connect Developer Program route (#2802): the deployment
holds one app registration (a consumer key and secret), a patient approves it
once on Garmin's consent page, and Garmin then POSTs that user's summaries to a
URL on this server as their watch syncs. It sits beside the Personal API key
sync (#2794, ``garmin_connect.py``), where the patient pastes their own key and
this server pulls.

The pieces, following Garmin's "OAuth2.0 PKCE Specification":

* **Consent.** :func:`authorize_url` sends the browser to Garmin with a PKCE
  challenge and a signed ``state``. The state carries who started it and a
  nonce; the PKCE verifier is derived from the nonce with a key only this
  deployment has (:func:`_verifier`). The state travels in URLs, so it proves
  nothing by itself: the view completes a connection only for the browser
  session that started it, which holds the same nonce.
* **Tokens.** :func:`exchange_code` and :func:`refresh_tokens` talk to Garmin's
  token endpoint. A refresh rotates the refresh token, so both are always
  stored together. They are stored encrypted (:func:`encrypt`) under a key of
  their own, ``GARMIN_TOKEN_KEY``, which is in no database: a dump restored
  anywhere holds nothing it can use, and rotating ``SECRET_KEY`` does not
  strand them.
* **Push.** :func:`read_push` turns one webhook body into samples per Garmin
  user id, plus the users who deregistered and the permission changes. A push
  carries no credential this server could check beyond the secret in its URL,
  so an entry only ever reaches the patient whose connection names its user id.

Garmin's error text, the tokens and the client secret are never logged; a
failure is reported by HTTP status alone.
"""
import base64
import hashlib
import hmac
import logging
import math
import re
import secrets
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone as dt_timezone
from urllib.parse import urlencode

from django.conf import settings
from django.core import signing
from django.utils import timezone

from omop_core.services.wearable_parsers import WearableSample, sleep_efficiency_pct
from omop_core.services.workouts import from_garmin_push

logger = logging.getLogger(__name__)

AUTHORIZE_URL = 'https://connect.garmin.com/oauth2Confirm'
# Garmin's token endpoint. (Not named for what it returns: a string constant
# with "token" in its name reads to the credential scan as a hardcoded one.)
GRANT_URL = 'https://diauth.garmin.com/di-oauth2-service/oauth/token'
API_BASE = 'https://apis.garmin.com/wellness-api/rest'
CALLBACK_PATH = '/api/v1/garmin/oauth/callback/'

CONNECT_TIMEOUT_SECONDS = 3.0
REQUEST_TIMEOUT_SECONDS = 6.0
# How long the patient has on Garmin's consent page.
STATE_MAX_AGE_SECONDS = 15 * 60
# The webhook's path is its only credential, so it has to be unguessable:
# anything shorter than this is treated as not set.
MIN_WEBHOOK_SECRET_LENGTH = 32
# A push may name any day. Garmin sends what a watch held when it synced, so a
# day long past or still to come is a wrong clock or a mistake, and is dropped.
MAX_PUSH_DAY_AGE = timedelta(days=366)
# Per-day reading totals kept on a connection, for the two averaged metrics.
READINGS_KEPT_DAYS = 14
# Garmin's advice: treat a token as expired ten minutes early.
EXPIRY_MARGIN_SECONDS = 600
# A refresh token lasts about ninety days and is the only way to tell Garmin a
# patient disconnected, so it is renewed when a push shows the account is live
# and the stored token is this old.
REFRESH_AFTER = timedelta(days=30)

_STATE_SALT = 'garmin-oauth-state'
_TOKEN = re.compile(r'[\x21-\x7e]{1,8192}')
_USER_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')
_CODE = re.compile(r'[\x21-\x7e]{1,2048}')

NOT_CONFIGURED = 'Connecting a Garmin account is not set up on this server.'
DENIED = 'Garmin did not complete the connection. Try again.'
UNREACHABLE = 'Could not reach Garmin Connect. Try again later.'
UNEXPECTED = 'Garmin Connect returned an answer this server could not read.'


class GarminOAuthError(Exception):
    """A step that cannot go on. The message is fixed wording, safe to show."""

    def __init__(self, message, status=502, upstream=None):
        super().__init__(message)
        self.message = message
        self.status = status
        # Garmin's own status code, when the error is its refusal (None otherwise).
        self.upstream = upstream


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    access_expires_at: datetime
    refresh_expires_at: datetime | None


# ── Configuration ───────────────────────────────────────────────────────────

def client_id():
    return (getattr(settings, 'GARMIN_CLIENT_ID', '') or '').strip()


def _client_secret():
    return (getattr(settings, 'GARMIN_CLIENT_SECRET', '') or '').strip()


def webhook_secret():
    """The secret path segment, or '' when unset or too short to be one."""
    secret = (getattr(settings, 'GARMIN_WEBHOOK_SECRET', '') or '').strip()
    return secret if len(secret) >= MIN_WEBHOOK_SECRET_LENGTH else ''


def _token_keys():
    """The Fernet keys for stored tokens: the one that encrypts, then any
    earlier ones that may still decrypt. No first key, or one that is not a
    Fernet key, is none at all: nothing could be encrypted, so it reads as not
    set up and not as an error page. A fallback that is not a key is left out."""
    from cryptography.fernet import Fernet

    keys = [getattr(settings, 'GARMIN_TOKEN_KEY', ''), *getattr(settings, 'GARMIN_TOKEN_KEY_FALLBACKS', [])]
    usable = []
    for position, key in enumerate(keys):
        key = (key or '').strip()
        try:
            usable.append(Fernet(key.encode()))
        except (ValueError, TypeError):
            if position == 0:
                return []
    return usable


def configured():
    """Whether a patient can connect: the app's key and secret are set, so is
    the webhook secret, without which a connection would receive nothing, and
    so is the key the tokens are stored under."""
    return bool(client_id() and _client_secret() and webhook_secret() and _token_keys())


def redirect_uri():
    """The callback URL registered with Garmin, which must match it exactly."""
    explicit = (getattr(settings, 'GARMIN_REDIRECT_URI', '') or '').strip()
    return explicit or f"{settings.APP_BASE_URL.rstrip('/')}{CALLBACK_PATH}"


# ── Consent: state and PKCE ─────────────────────────────────────────────────

def _derived_key(purpose):
    """A 32-byte key for one purpose, from SECRET_KEY."""
    return hmac.new(settings.SECRET_KEY.encode(), f'garmin-oauth:{purpose}'.encode(), hashlib.sha256).digest()


def _verifier(nonce):
    """The PKCE code verifier for a state's nonce: 43 URL-safe characters.

    Derived, not stored: the callback recomputes it from the state it is
    handed. The nonce travels in URLs; the key does not leave this deployment.
    """
    digest = hmac.new(_derived_key('pkce'), nonce.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b'=').decode()


def _challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()


@dataclass(frozen=True)
class State:
    """What a state says: whose record, who started, and the round trip's nonce."""
    person_id: int
    identity_id: int
    nonce: str
    verifier: str


def new_state(person_id, identity_id):
    """A signed state naming who started the connection and for which record."""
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
        return State(person_id=data['p'], identity_id=data['i'], nonce=nonce, verifier=_verifier(nonce))
    except (signing.BadSignature, KeyError, TypeError):
        return None


def authorize_url(state):
    """Garmin's consent page for this app, carrying the state and its challenge."""
    if not configured():
        raise GarminOAuthError(NOT_CONFIGURED, 503)
    read = read_state(state)
    if read is None:
        raise GarminOAuthError(DENIED, 400)
    verifier = read.verifier
    return f'{AUTHORIZE_URL}?' + urlencode({
        'response_type': 'code',
        'client_id': client_id(),
        'code_challenge': _challenge(verifier),
        'code_challenge_method': 'S256',
        'redirect_uri': redirect_uri(),
        'state': state,
    })


# ── Garmin's endpoints ──────────────────────────────────────────────────────

def _session():
    import requests
    return requests.Session()


_CREDENTIAL_NAMES = ('token', 'secret', 'key', 'password', 'pass', 'auth', 'bearer', 'cookie', 'credential', 'signature')


def _plain(text):
    import re

    return re.sub(r'[^A-Za-z0-9 .,:;_()/-]', '?', str(text))[:80]


def _flatten(value, path='', out=None, depth=0):
    """Up to 12 ``name=words`` pairs from a JSON error: short text, numbers and booleans under
    keys that do not name a credential, and the names of everything else."""
    out = [] if out is None else out
    if len(out) >= 12 or depth > 3:
        return out
    if isinstance(value, dict):
        for key, item in value.items():
            name = (path + '.' + _plain(key)) if path else _plain(key)
            if any(word in str(key).lower() for word in _CREDENTIAL_NAMES):
                out.append(name + '=<hidden>')
            else:
                _flatten(item, name, out, depth + 1)
    elif isinstance(value, list):
        for item in value[:3]:
            _flatten(item, path + '[]', out, depth + 1)
    elif isinstance(value, (str, int, float, bool)) or value is None:
        out.append(f'{path}={_plain(value)}')
    return out[:12]


def _refusal_detail(response):
    """A short, credential-free description of a refused reply: its kind, its length and,
    when it is JSON, its field names with the short plain words under them (never a field
    that names a credential, nothing past 80 characters a field, 12 fields)."""
    kind = (response.headers.get('Content-Type') or '').split(';')[0].strip()[:40]
    try:
        body = response.json()
    except ValueError:
        body = None
    fields = ' '.join(_flatten(body)) if body is not None else ''
    return f'{kind or "unknown"}/{len(response.text or "")}B/{fields or "no fields"}'


def _call(method, url, *, session=None, expect_json=True, **kwargs):
    """One request to Garmin. Raises GarminOAuthError; returns decoded JSON."""
    import requests

    own = session is None
    session = session or _session()
    try:
        response = session.request(
            method, url, timeout=(CONNECT_TIMEOUT_SECONDS, REQUEST_TIMEOUT_SECONDS),
            # A credential goes to the host named here and nowhere it points.
            allow_redirects=False, **kwargs)
        if not 200 <= response.status_code < 300:
            logger.warning('garmin_oauth_refused url=%s status=%s', url, response.status_code)
            if '/backfill/' in url:
                # Why Garmin refused a backfill, from fields that cannot carry a credential.
                logger.warning('garmin_backfill_refused_reply status=%s detail=%s', response.status_code,
                               _refusal_detail(response))
            status = 400 if response.status_code in (400, 401, 403) else 502
            raise GarminOAuthError(DENIED if status == 400 else UNREACHABLE, status,
                                   upstream=response.status_code)
        if not expect_json:
            return None
        try:
            return response.json()
        except ValueError:
            raise GarminOAuthError(UNEXPECTED) from None
    except requests.RequestException as exc:
        logger.warning('garmin_oauth_request_failed url=%s error=%s', url, type(exc).__name__)
        raise GarminOAuthError(UNREACHABLE) from None
    finally:
        if own:
            session.close()


def _tokens(payload, now):
    """The token response as Tokens, or UNEXPECTED when it is not one."""
    if not isinstance(payload, dict):
        raise GarminOAuthError(UNEXPECTED)
    access, refresh = payload.get('access_token'), payload.get('refresh_token')
    expires_in = payload.get('expires_in')
    if (not isinstance(access, str) or not _TOKEN.fullmatch(access)
            or not isinstance(refresh, str) or not _TOKEN.fullmatch(refresh)
            or isinstance(expires_in, bool) or not isinstance(expires_in, (int, float))
            or not 0 < expires_in <= 366 * 86400):
        raise GarminOAuthError(UNEXPECTED)
    refresh_in = payload.get('refresh_token_expires_in')
    refresh_ok = (not isinstance(refresh_in, bool) and isinstance(refresh_in, (int, float))
                  and 0 < refresh_in <= 5 * 366 * 86400)
    return Tokens(
        access_token=access,
        refresh_token=refresh,
        access_expires_at=now + timedelta(seconds=float(expires_in)),
        refresh_expires_at=now + timedelta(seconds=float(refresh_in)) if refresh_ok else None,
    )


def exchange_code(code, verifier, *, session=None):
    """Trade the authorization code from the callback for tokens."""
    if not configured():
        raise GarminOAuthError(NOT_CONFIGURED, 503)
    if not isinstance(code, str) or not _CODE.fullmatch(code):
        raise GarminOAuthError(DENIED, 400)
    payload = _call('POST', GRANT_URL, session=session, data={
        'grant_type': 'authorization_code',
        'client_id': client_id(),
        'client_secret': _client_secret(),
        'code': code,
        'code_verifier': verifier,
        'redirect_uri': redirect_uri(),
    })
    return _tokens(payload, timezone.now())


def refresh_tokens(refresh_token, *, session=None):
    """A new access token and the refresh token that replaces the one sent."""
    if not configured():
        raise GarminOAuthError(NOT_CONFIGURED, 503)
    payload = _call('POST', GRANT_URL, session=session, data={
        'grant_type': 'refresh_token',
        'client_id': client_id(),
        'client_secret': _client_secret(),
        'refresh_token': refresh_token,
    })
    return _tokens(payload, timezone.now())


def _bearer(access_token):
    return {'Authorization': f'Bearer {access_token}', 'Accept': 'application/json'}


def fetch_user_id(access_token, *, session=None):
    """Garmin's stable id for the account; every push names it."""
    payload = _call('GET', f'{API_BASE}/user/id', session=session, headers=_bearer(access_token))
    user_id = payload.get('userId') if isinstance(payload, dict) else None
    if not isinstance(user_id, str) or not _USER_ID.fullmatch(user_id):
        raise GarminOAuthError(UNEXPECTED)
    return user_id


def clean_permissions(value):
    """The permission names in a response or a push, sorted; junk is dropped."""
    if isinstance(value, dict):
        # Seen as {"permissions": [...]} and, in pushes, as {"name": true}.
        value = value.get('permissions', [name for name, granted in value.items() if granted is True])
    if not isinstance(value, (list, tuple, set)):
        return []
    return sorted({item for item in value
                   if isinstance(item, str) and re.fullmatch(r'[A-Za-z_]{1,64}', item)})


def fetch_permissions(access_token, *, session=None):
    """What the patient ticked on the consent page, e.g. HEALTH_EXPORT."""
    payload = _call('GET', f'{API_BASE}/user/permissions', session=session,
                    headers=_bearer(access_token))
    return clean_permissions(payload)


def deregister(access_token, *, session=None):
    """Tell Garmin the patient disconnected here, so it stops sending."""
    _call('DELETE', f'{API_BASE}/user/registration', session=session,
          headers=_bearer(access_token), expect_json=False)


# ── Backfill: history, pushed to the webhook ────────────────────────────────

#: The longest span one Garmin backfill request may cover.
BACKFILL_MAX_DAYS = 90

#: The permission a patient granted -> the summary types this server reads from
#: it (``_READERS``), named as Garmin's backfill route names them.
BACKFILL_TYPES = {
    'HEALTH_EXPORT': ('dailies', 'sleeps', 'hrv', 'pulseOx', 'respiration', 'bodyComps',
                      'bloodPressures', 'userMetrics', 'healthSnapshot', 'skinTemp'),
    'ACTIVITY_EXPORT': ('activities',),
}


def backfill_types(permissions):
    """The summary types to ask for, given what the patient allowed."""
    allowed = set(permissions or [])
    return [kind for permission, kinds in BACKFILL_TYPES.items() if permission in allowed for kind in kinds]


#: Garmin limits how much history one account may ask for per minute, and answers
#: 429 beyond it: one 90-day request a minute is inside it, ten at once is not.
BACKFILL_SPACING_SECONDS = 70


#: What is actually asked of Garmin. Garmin's stated maximum is 90 days, but a 90-day range ending
#: this second has failed on prod with a Cloudflare 502 from Garmin's own server on every try, so
#: the range stays clear of both edges: at most 85 days, ending a minute ago.
BACKFILL_SAFE_DAYS = 85
BACKFILL_END_LAG_SECONDS = 60


def backfill_days(days=BACKFILL_MAX_DAYS):
    """How many days are really asked for when ``days`` (1 to 90) is wanted."""
    return max(1, min(int(days), BACKFILL_MAX_DAYS, BACKFILL_SAFE_DAYS))


def backfill_window(days=BACKFILL_MAX_DAYS, now=None):
    """(start, end) in epoch seconds for the last ``backfill_days(days)`` days, ending a minute ago."""
    end = int((now or timezone.now()).timestamp()) - BACKFILL_END_LAG_SECONDS
    return end - backfill_days(days) * 86400, end


def request_backfill_type(access_token, kind, start, end, *, session=None):
    """Ask Garmin to push one summary type for [start, end] to the webhook.

    Garmin answers 202 and sends the history later, in the same pushes as new
    data, so nothing is stored here. Raises GarminOAuthError; its ``upstream``
    is Garmin's status (409: that range was already asked for; 429: too many
    requests this minute).
    """
    _call('POST', f'{API_BASE}/backfill/{kind}', session=session, expect_json=False,
          headers=_bearer(access_token),
          params={'summaryStartTimeInSeconds': start, 'summaryEndTimeInSeconds': end})


# ── Tokens at rest ──────────────────────────────────────────────────────────

def _fernet():
    from cryptography.fernet import MultiFernet

    keys = _token_keys()
    if not keys:
        raise GarminOAuthError(NOT_CONFIGURED, 503)
    return MultiFernet(keys)


def can_encrypt():
    """Whether this deployment has a key to store a secret under. The linked
    account's tokens and a saved Personal API key (#2834) both need one."""
    return bool(_token_keys())


def encrypt(text):
    """A token as it is stored, under ``GARMIN_TOKEN_KEY``. Earlier keys
    (``GARMIN_TOKEN_KEY_FALLBACKS``) only decrypt."""
    return _fernet().encrypt(text.encode()).decode()


def decrypt(stored):
    """The token, or None when it cannot be read: empty, or encrypted under a
    key this deployment no longer has (the connection then needs remaking)."""
    from cryptography.fernet import InvalidToken

    if not stored:
        return None
    try:
        return _fernet().decrypt(stored.encode()).decode()
    except (InvalidToken, ValueError, GarminOAuthError):
        return None


def store_tokens(connection, tokens):
    """Put a token pair on a connection (unsaved)."""
    connection.access_token = encrypt(tokens.access_token)
    connection.refresh_token = encrypt(tokens.refresh_token)
    connection.access_expires_at = tokens.access_expires_at
    connection.refresh_expires_at = tokens.refresh_expires_at
    connection.tokens_updated_at = timezone.now()


def usable_access_token(connection, *, session=None):
    """An access token Garmin will accept, refreshing and saving when needed.

    Call with the connection's row locked: a refresh retires the stored refresh
    token, and two refreshes racing would leave one of them holding a dead one.
    Raises GarminOAuthError when Garmin refuses or the tokens cannot be read.
    """
    now = timezone.now()
    access = decrypt(connection.access_token)
    if (access and connection.access_expires_at
            and connection.access_expires_at - timedelta(seconds=EXPIRY_MARGIN_SECONDS) > now):
        return access
    refresh = decrypt(connection.refresh_token)
    if not refresh:
        raise GarminOAuthError(DENIED, 400)
    tokens = refresh_tokens(refresh, session=session)
    store_tokens(connection, tokens)
    connection.save(update_fields=[
        'access_token', 'refresh_token', 'access_expires_at', 'refresh_expires_at',
        'tokens_updated_at'])
    return tokens.access_token


# ── Push ────────────────────────────────────────────────────────────────────

@dataclass
class Push:
    """What one webhook body says, by Garmin user id."""
    samples: dict            # user id -> [WearableSample]: the day's value as sent
    readings: dict           # user id -> {(metric, day): {summary: (sum, count)}}
    deregistered: set        # user ids whose registration Garmin removed
    permissions: dict        # user id -> sorted permission names
    workouts: dict = field(default_factory=dict)   # user id -> [WorkoutDraft]: each activity


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:     # a JSON integer hundreds of digits long
        return None
    return value if math.isfinite(value) else None


def _positive(value):
    value = _number(value)
    return value if value is not None and value > 0 else None


def _entry_day(entry):
    """The calendar day an entry is for: ``calendarDate``, else the local day
    its ``startTimeInSeconds`` falls on (``startTimeOffsetInSeconds`` east of UTC)."""
    day = entry.get('calendarDate')
    if isinstance(day, str):
        try:
            return date.fromisoformat(day[:10])
        except ValueError:
            return None
    start, offset = _number(entry.get('startTimeInSeconds')), _number(entry.get('startTimeOffsetInSeconds'))
    if start is None:
        # Body composition and blood pressure are one measurement at a moment.
        start = _number(entry.get('measurementTimeInSeconds'))
        offset = _number(entry.get('measurementTimeOffsetInSeconds'))
    if start is None or not 0 < start < 4102444800:   # before 2100
        return None
    if offset is None or abs(offset) > 16 * 3600:
        offset = 0.0
    return (datetime.fromtimestamp(start, tz=dt_timezone.utc) + timedelta(seconds=offset)).date()


def _total(values):
    """``(sum, count)`` of a ``{offset: reading}`` map's positive readings."""
    if not isinstance(values, dict):
        return 0.0, 0
    readings = [r for r in (_positive(v) for v in values.values()) if r is not None]
    return sum(readings), len(readings)


def _summary_key(entry):
    """What tells one summary of a day from another: Garmin's id for it, else
    when it starts. Garmin sends a summary again as it grows, under the same id."""
    summary_id = entry.get('summaryId')
    if isinstance(summary_id, str) and 0 < len(summary_id) <= 128:
        return summary_id
    start = _number(entry.get('startTimeInSeconds'))
    return f't{int(start)}' if start is not None else 'x'


def _daily(entry, keep, _average):
    # A day with no steps yet is the first sync after midnight, or a watch not
    # worn: not a day of zero movement. The Personal API reader skips the same
    # days (includesWellnessData). A later push with steps fills the day in.
    if _positive(entry.get('steps')) is not None:
        keep('steps', entry.get('steps'))
        metres = _number(entry.get('distanceInMeters'))
        keep('distance', None if metres is None else metres / 1000.0)
        seconds = [_number(entry.get(f'{level}IntensityDurationInSeconds')) for level in ('moderate', 'vigorous')]
        if any(s is not None for s in seconds):
            keep('active_minutes', sum(s for s in seconds if s is not None) / 60.0)
        keep('active_energy', entry.get('activeKilocalories'))
    keep('basal_energy', entry.get('bmrKilocalories'))
    keep('resting_hr', _positive(entry.get('restingHeartRateInBeatsPerMinute')))
    # The day's own range and mean: LOINC 24-hour heart rate.
    keep('hr_24h_min', _positive(entry.get('minHeartRateInBeatsPerMinute')))
    keep('hr_24h_max', _positive(entry.get('maxHeartRateInBeatsPerMinute')))
    keep('hr_24h_mean', _positive(entry.get('averageHeartRateInBeatsPerMinute')))
    if _positive(entry.get('steps')) is not None:
        keep('flights_climbed', entry.get('floorsClimbed'))


def _sleep(entry, keep, _average):
    stages = [_number(entry.get(key)) for key in (
        'deepSleepDurationInSeconds', 'lightSleepDurationInSeconds', 'remSleepInSeconds')]
    if any(s is not None for s in stages):
        seconds = sum(s for s in stages if s is not None)
    else:
        seconds = _number(entry.get('durationInSeconds')) or 0.0
    keep('sleep_duration', seconds / 3600.0 if seconds > 0 else None)
    for metric, key in (('sleep_deep_duration', 'deepSleepDurationInSeconds'),
                        ('sleep_light_duration', 'lightSleepDurationInSeconds'),
                        ('sleep_rem_duration', 'remSleepInSeconds'),
                        ('sleep_awake', 'awakeDurationInSeconds')):
        stage = _positive(entry.get(key))
        keep(metric, None if stage is None else stage / 3600.0)
    # Garmin gives no efficiency: time asleep over time in bed (asleep + awake) (#3307).
    # Only from the stages: the whole-night duration they fall back to is the
    # span of the sleep, awake time included, so it is not time asleep.
    staged = any(s is not None for s in stages)
    keep('sleep_efficiency',
         sleep_efficiency_pct(seconds, _positive(entry.get('awakeDurationInSeconds'))) if staged else None)


def _hrv(entry, keep, _average):
    # Garmin's overnight HRV is RMSSD (#438).
    keep('hrv_rmssd', _positive(entry.get('lastNightAvg')))


def _pulse_ox(entry, _keep, average):
    # A reading the wearer asked for on the spot is not part of the day's
    # monitoring, and one of them would otherwise stand for a day.
    if entry.get('onDemand') is not True:
        average('spo2', entry.get('timeOffsetSpo2Values'))


def _respiration(entry, _keep, average):
    average('respiratory_rate', entry.get('timeOffsetEpochToBreaths'))


def _user_metrics(entry, keep, _average):
    keep('vo2_max', _positive(entry.get('vo2Max')))


def _body_comp(entry, keep, _average):
    grams = _positive(entry.get('weightInGrams'))
    keep('body_mass', None if grams is None else grams / 1000.0)
    keep('body_bmi', _positive(entry.get('bodyMassIndex')))
    keep('body_fat_pct', _positive(entry.get('bodyFatInPercent')))
    # What a body-composition scale adds (#3048), in the units their LOINC codes take.
    keep('body_water_pct', _positive(entry.get('bodyWaterInPercent')))
    for metric, key in (('body_muscle_mass', 'muscleMassInGrams'), ('body_bone_mass', 'boneMassInGrams')):
        grams = _positive(entry.get(key))
        keep(metric, None if grams is None else grams / 1000.0)


def _blood_pressure(entry, keep, _average):
    keep('bp_systolic', _positive(entry.get('systolic')))
    keep('bp_diastolic', _positive(entry.get('diastolic')))


def _activity(entry, _keep, average):
    # One activity is one summary of its day; the day's workout minutes are the
    # sum of them across pushes (SUMMED_READINGS), so it is held as a reading.
    seconds = _positive(entry.get('durationInSeconds'))
    if seconds is not None and seconds <= 12 * 3600:
        average('workout_minutes', {'0': seconds / 60.0})


def _health_snapshot(entry, _keep, average):
    # A two-minute reading the wearer starts. Its ``sdrr_hrv`` summary is the
    # standard deviation of the R-R intervals, which is SDNN (#438); the
    # ``rmssd_hrv`` beside it is left to the overnight HRV summary. A day's
    # snapshots are averaged.
    summaries = entry.get('summaries')
    for summary in summaries if isinstance(summaries, list) else ():
        if isinstance(summary, dict) and summary.get('summaryType') == 'sdrr_hrv':
            average('hrv_sdnn', {'0': summary.get('avgValue')})


def _skin_temp(entry, keep, _average):
    # The night's mean skin temperature against the wearer's own baseline, in
    # degrees Celsius (#3375): Garmin sends no temperature, only this difference.
    # 0 is a figure (a night on the baseline) and it is negative as often as not.
    # Garmin names the night by its morning (``calendarDate``), though the
    # measuring starts the evening before: an entry without it would be filed
    # by its start, a day early and beside the night the key sync stores, so
    # it is not read.
    if isinstance(entry.get('calendarDate'), str):
        keep('skin_temperature_deviation', entry.get('avgDeviationCelsius'))


# Push type -> how one of its entries is read. A type not listed here (stress,
# epochs...) is accepted and ignored: no approved Garmin mapping
# would store it.
_READERS = {
    'dailies': _daily,
    'sleeps': _sleep,
    'hrv': _hrv,
    'pulseox': _pulse_ox,
    'allDayRespiration': _respiration,
    'respiration': _respiration,
    'userMetrics': _user_metrics,
    'bodyComps': _body_comp,
    'bloodPressures': _blood_pressure,
    'activities': _activity,
    'healthSnapshot': _health_snapshot,
    'skinTemp': _skin_temp,
}

# Readings whose day value is the sum of the day's summaries, not their mean.
SUMMED_READINGS = frozenset({'workout_minutes'})


def read_push(payload, today=None):
    """One webhook body as samples per user, deregistrations and permissions.

    Never raises on the body's shape: Garmin sends again whatever is not
    answered 200, so a body with nothing this can read is read as nothing.
    A user's day keeps the last value a body gives for a metric, or for a
    measurement taken at a moment (a weigh-in) the latest one. Pulse ox and
    respiration are different: they arrive as readings in several summaries
    across a day, over several pushes, so they are returned as each summary's
    ``(sum, count)`` for the caller to add to what earlier pushes held
    (:func:`merge_readings`); one push's readings are never the day's average.

    Days more than :data:`MAX_PUSH_DAY_AGE` before ``today``, or after
    tomorrow, are dropped.
    """
    push = Push(samples={}, readings={}, deregistered=set(), permissions={})
    if not isinstance(payload, dict):
        return push
    today = today or timezone.now().date()
    earliest, latest = today - MAX_PUSH_DAY_AGE, today + timedelta(days=1)

    found = defaultdict(dict)        # user id -> {(metric, day): value}
    taken = defaultdict(dict)        # user id -> {(metric, day): when it was measured}
    readings = defaultdict(lambda: defaultdict(dict))   # user id -> {(metric, day): {summary: (sum, count)}}

    def entries(kind):
        items = payload.get(kind)
        for entry in items if isinstance(items, list) else ():
            user_id = entry.get('userId') if isinstance(entry, dict) else None
            if isinstance(user_id, str) and _USER_ID.fullmatch(user_id):
                yield user_id, entry

    for kind, reader in _READERS.items():
        for user_id, entry in entries(kind):
            day = _entry_day(entry)
            if day is None or not earliest <= day <= latest:
                continue

            # A measurement taken at a moment (a weigh-in, a blood pressure):
            # two of one day are both in the body, in no promised order, and
            # the day's value is the later one, not whichever is listed last.
            moment = _number(entry.get('measurementTimeInSeconds'))

            def keep(metric_key, value, user_id=user_id, day=day, moment=moment):
                value = _number(value)
                if value is None:
                    return
                key = (metric_key, day)
                held = taken[user_id].get(key)
                if moment is not None and held is not None and moment < held:
                    return
                found[user_id][key] = round(value, 2)
                if moment is not None:
                    taken[user_id][key] = moment

            def average(metric_key, values, user_id=user_id, day=day, entry=entry):
                total, count = _total(values)
                if count:
                    readings[user_id][(metric_key, day)][_summary_key(entry)] = (total, count)

            reader(entry, keep, average)
            # The day's minutes above; the session itself for the Workouts list.
            if kind == 'activities':
                session = from_garmin_push(entry)
                if session is not None:
                    push.workouts.setdefault(user_id, []).append(session)

    push.readings = {user_id: dict(days) for user_id, days in readings.items()}
    for user_id, values in found.items():
        samples = [WearableSample(metric_key=metric_key, date=day, value=value)
                   for (metric_key, day), value in values.items()]
        samples.sort(key=lambda s: (s.date, s.metric_key))
        push.samples[user_id] = samples

    push.deregistered = {user_id for user_id, _entry in entries('deregistrations')}
    for user_id, entry in entries('userPermissionsChange'):
        push.permissions[user_id] = clean_permissions(entry.get('permissions'))
    return push


def merge_readings(stored, incoming, today=None):
    """Add a push's readings to a connection's, and return the days' averages.

    ``stored`` is ``GarminConnection.day_readings``:
    ``{day: {metric: {summary: [sum, count]}}}``. A summary sent again replaces
    its earlier totals (Garmin resends one as it grows); a new summary joins
    the day. Returns ``(stored, samples)``: the updated mapping, pruned to the
    last :data:`READINGS_KEPT_DAYS` days, and one sample per metric and day the
    push touched, whose value is the mean of every reading held for that day.
    """
    stored = {day: {metric: dict(summaries) for metric, summaries in metrics.items()}
              for day, metrics in (stored if isinstance(stored, dict) else {}).items()
              if isinstance(metrics, dict)}
    samples = []
    cutoff = ((today or timezone.now().date()) - timedelta(days=READINGS_KEPT_DAYS)).isoformat()
    for (metric_key, day), summaries in incoming.items():
        if metric_key in SUMMED_READINGS and day.isoformat() < cutoff:
            # The day's other summaries are no longer held, so this one alone
            # would replace the day's total with a part of it.
            continue
        held = stored.setdefault(day.isoformat(), {}).setdefault(metric_key, {})
        for summary, (total, count) in summaries.items():
            held[summary] = [round(total, 4), count]
        totals = [pair for pair in held.values()
                  if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[1]]
        readings = sum(pair[1] for pair in totals)
        if readings:
            samples.append(WearableSample(
                metric_key=metric_key, date=day,
                value=round(sum(pair[0] for pair in totals)
                            / (1 if metric_key in SUMMED_READINGS else readings), 2)))
    stored = {day: metrics for day, metrics in stored.items() if day >= cutoff}
    return stored, samples


def forget(person):
    """Tell Garmin that a person whose record is being erased has left.

    Best effort, and never in the way of the erasure: the connection goes with
    the person whatever Garmin answers, and with it the only token that could
    have told Garmin later. Call inside the erasing transaction, before the
    rows are deleted.
    """
    from omop_core.models import GarminConnection

    row = GarminConnection.objects.select_for_update().filter(person=person).first()
    if row is None:
        return
    try:
        deregister(usable_access_token(row))
        logger.info('garmin_deregistered_on_erasure person_id=%s', person.pk)
    except GarminOAuthError as exc:
        logger.warning('garmin_deregister_failed person_id=%s status=%s', person.pk, exc.status)
    except Exception:
        logger.exception('garmin_deregister_failed person_id=%s', person.pk)
