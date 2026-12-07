"""WHOOP by OAuth: consent, tokens and the API reader.

Only the HTTP session is faked, so the URLs, form fields and headers asserted
here are the ones the service really sends. No test needs a database.
"""
import base64
import json
from datetime import date, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from django.utils import timezone

from omop_core.services import whoop_oauth as wo

CLIENT_ID = 'whoop-client-id'
CLIENT_SECRET = 'whoop-client-secret-NOT-REAL'
ACCESS = 'access-token-AAAA'
REFRESH = 'refresh-token-RRRR'
TOKEN_KEY = base64.urlsafe_b64encode(b'k' * 32).decode()
START, END = date(2026, 11, 1), date(2026, 11, 3)


@pytest.fixture(autouse=True)
def whoop_settings(settings):
    settings.WHOOP_CLIENT_ID = CLIENT_ID
    settings.WHOOP_CLIENT_SECRET = CLIENT_SECRET
    settings.WHOOP_REDIRECT_URI = ''
    settings.GARMIN_TOKEN_KEY = TOKEN_KEY
    settings.GARMIN_TOKEN_KEY_FALLBACKS = []
    settings.APP_BASE_URL = 'https://promop.example.test/'
    settings.SECRET_KEY = 'unit-test-secret-key'
    settings.SECRET_KEY_FALLBACKS = []
    return settings


class FakeResponse:
    def __init__(self, status=200, payload=None, text=None):
        self.status_code = status
        self.text = text if text is not None else ('' if payload is None else json.dumps(payload))

    def json(self):
        try:
            return json.loads(self.text)
        except json.JSONDecodeError as exc:
            raise requests.exceptions.JSONDecodeError(exc.msg, exc.doc, exc.pos) from None


class FakeSession:
    """Answers every request with the next of ``answers`` and records the call."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []
        self.closed = False

    def request(self, method, url, **kwargs):
        self.calls.append(SimpleNamespace(method=method, url=url, **kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self):
        self.closed = True


def token_payload(**over):
    payload = {'access_token': ACCESS, 'token_type': 'bearer', 'expires_in': 3600,
               'refresh_token': REFRESH}
    payload.update(over)
    return payload


def page(records=(), next_token=None):
    return FakeResponse(200, {'records': list(records), 'next_token': next_token})


# ── Configuration ───────────────────────────────────────────────────────────

def test_it_is_configured_only_with_an_id_a_secret_and_a_token_key(settings):
    assert wo.configured()
    for name in ('WHOOP_CLIENT_ID', 'WHOOP_CLIENT_SECRET', 'GARMIN_TOKEN_KEY'):
        kept = getattr(settings, name)
        setattr(settings, name, '  ')
        assert not wo.configured(), name
        setattr(settings, name, kept)


def test_the_redirect_url_is_built_from_the_base_url_unless_one_is_given(settings):
    assert wo.redirect_uri() == 'https://promop.example.test/api/v1/whoop/oauth/callback/'
    settings.WHOOP_REDIRECT_URI = 'https://other.example.test/cb'
    assert wo.redirect_uri() == 'https://other.example.test/cb'


# ── State ───────────────────────────────────────────────────────────────────

def test_a_state_names_who_started_and_carries_a_nonce_of_its_own():
    state = wo.new_state(41, 7)
    read = wo.read_state(state)
    assert (read.person_id, read.identity_id) == (41, 7)
    assert wo.read_state(state) == read and read.nonce
    # WHOOP wants a state of at least eight characters.
    assert len(state) >= 8
    assert wo.read_state(wo.new_state(41, 7)).nonce != read.nonce


def test_a_state_this_server_did_not_issue_or_issued_too_long_ago_is_nothing(monkeypatch, settings):
    state = wo.new_state(41, 7)
    for junk in (None, '', 5, 'x' * 2000, 'not-a-state'):
        assert wo.read_state(junk) is None
    monkeypatch.setattr(wo, 'STATE_MAX_AGE_SECONDS', -1)
    assert wo.read_state(state) is None
    monkeypatch.undo()
    settings.SECRET_KEY = 'a-different-key'
    assert wo.read_state(state) is None


def test_a_garmin_or_oura_state_is_not_a_whoop_state():
    from omop_core.services import garmin_oauth, oura_oauth

    assert wo.read_state(garmin_oauth.new_state(41, 7)) is None
    assert wo.read_state(oura_oauth.new_state(41, 7)) is None


def test_the_consent_url_carries_the_scopes_and_the_state_and_no_pkce_or_secret():
    state = wo.new_state(41, 7)
    url = urlsplit(wo.authorize_url(state))
    params = {key: values[0] for key, values in parse_qs(url.query).items()}
    assert (url.scheme, url.netloc, url.path) == ('https', 'api.prod.whoop.com', '/oauth/oauth2/auth')
    # WHOOP documents no PKCE: nothing but these five is sent.
    assert set(params) == {'response_type', 'client_id', 'redirect_uri', 'scope', 'state'}
    assert params['client_id'] == CLIENT_ID
    assert params['response_type'] == 'code'
    assert params['redirect_uri'] == 'https://promop.example.test/api/v1/whoop/oauth/callback/'
    # ``offline`` is what yields a refresh token.
    assert params['scope'].split() == ['offline', 'read:recovery', 'read:cycles', 'read:sleep', 'read:workout']
    assert params['state'] == state
    assert CLIENT_SECRET not in url.geturl()


def test_no_consent_url_without_configuration_or_for_a_bad_state(settings):
    with pytest.raises(wo.WhoopOAuthError) as bad:
        wo.authorize_url('junk')
    assert bad.value.status == 400
    settings.WHOOP_CLIENT_ID = ''
    with pytest.raises(wo.WhoopOAuthError) as off:
        wo.authorize_url(wo.new_state(1, 1))
    assert off.value.status == 503


# ── Tokens ──────────────────────────────────────────────────────────────────

def test_the_code_is_exchanged_with_the_secret_in_a_form_body_and_no_verifier():
    session = FakeSession(FakeResponse(200, token_payload()))
    tokens = wo.exchange_code('the-code', session=session)
    (call,) = session.calls
    assert (call.method, call.url) == ('POST', 'https://api.prod.whoop.com/oauth/oauth2/token')
    assert call.data == {
        'grant_type': 'authorization_code', 'code': 'the-code',
        'client_id': CLIENT_ID, 'client_secret': CLIENT_SECRET,
        'redirect_uri': 'https://promop.example.test/api/v1/whoop/oauth/callback/'}
    assert call.headers['User-Agent'] and call.allow_redirects is False
    assert (tokens.access_token, tokens.refresh_token) == (ACCESS, REFRESH)
    assert timezone.now() + timedelta(minutes=59) < tokens.access_expires_at <= timezone.now() + timedelta(hours=1)


@pytest.mark.parametrize('code', ['', None, 5, 'has space', 'x' * 3000])
def test_a_code_that_is_not_one_is_not_sent(code):
    session = FakeSession()
    with pytest.raises(wo.WhoopOAuthError) as error:
        wo.exchange_code(code, session=session)
    assert error.value.status == 400 and session.calls == []


@pytest.mark.parametrize('payload', [
    None, [], {}, token_payload(access_token=''), token_payload(refresh_token=None),
    token_payload(expires_in=0), token_payload(expires_in='3600'), token_payload(expires_in=True),
    token_payload(access_token='has space'),
])
def test_a_token_response_that_is_not_one_is_unexpected(payload):
    with pytest.raises(wo.WhoopOAuthError) as error:
        wo.exchange_code('c', session=FakeSession(FakeResponse(200, payload)))
    assert error.value.message == wo.UNEXPECTED


def test_a_refresh_sends_the_refresh_token_and_returns_the_new_pair():
    session = FakeSession(FakeResponse(200, token_payload(access_token='new-a', refresh_token='new-r')))
    tokens = wo.refresh_tokens('old-r', session=session)
    assert session.calls[0].data == {'grant_type': 'refresh_token', 'refresh_token': 'old-r',
                                     'client_id': CLIENT_ID, 'client_secret': CLIENT_SECRET,
                                     'scope': 'offline'}
    assert (tokens.access_token, tokens.refresh_token) == ('new-a', 'new-r')


def test_revoking_deletes_the_users_access_with_the_bearer_token_and_reads_no_body(caplog):
    caplog.set_level('WARNING')
    session = FakeSession(FakeResponse(204))
    assert wo.revoke('secret-access-token', session=session) is None
    call = session.calls[0]
    assert (call.method, call.url) == ('DELETE', 'https://api.prod.whoop.com/developer/v2/user/access')
    assert call.headers['Authorization'] == 'Bearer secret-access-token'
    assert not hasattr(call, 'params') and not hasattr(call, 'data')
    with pytest.raises(wo.WhoopOAuthError):
        wo.revoke('secret-access-token', session=FakeSession(FakeResponse(500)))
    assert 'secret-access-token' not in caplog.text


@pytest.mark.parametrize('status, expected', [(401, 409), (429, 429), (400, 400), (403, 403), (500, 502), (503, 502)])
def test_whoop_errors_are_fixed_wording_by_status(status, expected, caplog):
    session = FakeSession(FakeResponse(status, text='secret detail from WHOOP'))
    with pytest.raises(wo.WhoopOAuthError) as error:
        wo.refresh_tokens('r', session=session)
    assert error.value.status == expected and error.value.upstream == status
    assert 'secret detail' not in error.value.message and 'secret detail' not in caplog.text


def test_a_network_failure_or_an_unreadable_answer_is_reported_without_detail():
    with pytest.raises(wo.WhoopOAuthError) as down:
        wo.refresh_tokens('r', session=FakeSession(requests.ConnectionError('host whoop.example refused')))
    assert down.value.message == wo.UNREACHABLE
    with pytest.raises(wo.WhoopOAuthError) as junk:
        wo.refresh_tokens('r', session=FakeSession(FakeResponse(200, text='<html>')))
    assert junk.value.message == wo.UNEXPECTED


def make_connection(**over):
    row = SimpleNamespace(access_token='', refresh_token='', access_expires_at=None,
                          tokens_updated_at=None, saved=[], last_sync_at=None, **over)
    row.save = lambda update_fields=None: row.saved.append(update_fields)
    return row


def test_tokens_are_stored_encrypted_and_read_back():
    from omop_core.services import garmin_oauth

    row = make_connection()
    wo.store_tokens(row, wo.Tokens(ACCESS, REFRESH, timezone.now() + timedelta(hours=1)))
    assert ACCESS not in row.access_token and REFRESH not in row.refresh_token
    assert garmin_oauth.decrypt(row.access_token) == ACCESS
    assert garmin_oauth.decrypt(row.refresh_token) == REFRESH


def test_a_live_access_token_is_used_without_calling_whoop():
    row = make_connection()
    wo.store_tokens(row, wo.Tokens(ACCESS, REFRESH, timezone.now() + timedelta(hours=1)))
    session = FakeSession()
    assert wo.usable_access_token(row, session=session) == ACCESS and session.calls == []


def test_an_expired_access_token_is_refreshed_and_both_new_tokens_are_saved_together():
    from omop_core.services import garmin_oauth

    row = make_connection()
    wo.store_tokens(row, wo.Tokens(ACCESS, REFRESH, timezone.now() - timedelta(minutes=1)))
    session = FakeSession(FakeResponse(200, token_payload(access_token='new-a', refresh_token='new-r')))
    assert wo.usable_access_token(row, session=session) == 'new-a'
    assert session.calls[0].data['refresh_token'] == REFRESH
    # Single use: the new refresh token is on the row, saved in the same write.
    assert garmin_oauth.decrypt(row.refresh_token) == 'new-r'
    assert row.saved == [['access_token', 'refresh_token', 'access_expires_at', 'tokens_updated_at']]


@pytest.mark.parametrize('upstream', [400, 401, 403])
def test_a_refresh_whoop_refuses_means_connecting_again(upstream):
    row = make_connection()
    wo.store_tokens(row, wo.Tokens(ACCESS, REFRESH, timezone.now() - timedelta(minutes=1)))
    with pytest.raises(wo.WhoopOAuthError) as error:
        wo.usable_access_token(row, session=FakeSession(FakeResponse(upstream)))
    assert (error.value.message, error.value.status) == (wo.RECONNECT, 409)
    assert row.saved == []


def test_tokens_that_cannot_be_read_mean_connecting_again(settings):
    row = make_connection()
    wo.store_tokens(row, wo.Tokens(ACCESS, REFRESH, timezone.now() - timedelta(minutes=1)))
    settings.GARMIN_TOKEN_KEY = base64.urlsafe_b64encode(b'z' * 32).decode()
    with pytest.raises(wo.WhoopOAuthError) as error:
        wo.usable_access_token(row, session=FakeSession())
    assert error.value.status == 409


# ── Which days to read ──────────────────────────────────────────────────────

TODAY = date(2026, 11, 26)


def test_the_first_sync_reads_ninety_days_and_a_later_one_starts_a_few_days_back():
    assert wo.sync_window(None, TODAY) == (TODAY - timedelta(days=wo.INITIAL_DAYS), TODAY)
    assert wo.sync_window(TODAY - timedelta(days=1), TODAY) == (TODAY - timedelta(days=8), TODAY)
    assert wo.sync_window(TODAY, TODAY) == (TODAY - timedelta(days=7), TODAY)
    # A long gap is cut to the ninety days.
    assert wo.sync_window(TODAY - timedelta(days=400), TODAY)[0] == TODAY - timedelta(days=wo.INITIAL_DAYS)


def test_a_sync_right_after_another_would_only_repeat_it():
    now = timezone.now()
    assert not wo.recently_synced(make_connection())
    fresh = make_connection()
    fresh.last_sync_at = now - timedelta(minutes=1)
    assert wo.recently_synced(fresh, now)
    old = make_connection()
    old.last_sync_at = now - timedelta(minutes=6)
    assert not wo.recently_synced(old, now)


# ── Reading the API ─────────────────────────────────────────────────────────

def test_each_kind_is_read_from_its_collection_with_the_bearer_token_and_the_range():
    session = FakeSession(page([{'id': 1}]), page(), page(), page())
    fetched = wo.fetch_days(ACCESS, START, END, session=session)
    assert [call.url for call in session.calls] == [
        f'https://api.prod.whoop.com/developer/{path}'
        for path in ('v2/cycle', 'v2/recovery', 'v2/activity/sleep', 'v2/activity/workout')]
    first = session.calls[0]
    assert first.method == 'GET' and first.headers['Authorization'] == f'Bearer {ACCESS}'
    assert first.headers['User-Agent'] and first.allow_redirects is False
    # Instants, a day wider at the start and two at the end: a day is a local day.
    assert first.params == {'limit': 25, 'start': '2026-10-31T00:00:00.000Z',
                            'end': '2026-11-05T00:00:00.000Z'}
    assert fetched.documents == {'cycle': [{'id': 1}], 'recovery': [], 'sleep': [], 'workout': []}
    assert fetched.unavailable == [] and not fetched.incomplete


def test_pages_are_followed_by_next_token_sent_as_nextToken():
    session = FakeSession(page([{'n': 1}], 'tok-2'), page([{'n': 2}, 'junk'], None), page(), page(), page())
    fetched = wo.fetch_days(ACCESS, START, END, session=session)
    assert [d['n'] for d in fetched.documents['cycle']] == [1, 2]
    assert 'nextToken' not in session.calls[0].params
    assert session.calls[1].params['nextToken'] == 'tok-2'
    assert session.calls[1].params['limit'] == 25 and 'next_token' not in session.calls[1].params
    assert 'nextToken' not in session.calls[2].params


def test_a_kind_whoop_refuses_is_reported_and_the_rest_are_kept():
    session = FakeSession(page([{'id': 1}]), FakeResponse(403), page(), FakeResponse(403))
    fetched = wo.fetch_days(ACCESS, START, END, session=session)
    assert fetched.unavailable == ['recovery', 'workout']
    assert fetched.documents['cycle'] and fetched.documents['recovery'] == []
    assert not fetched.incomplete


def test_refused_for_every_kind_is_no_access():
    session = FakeSession(*[FakeResponse(403)] * 4)
    with pytest.raises(wo.WhoopOAuthError) as error:
        wo.fetch_days(ACCESS, START, END, session=session)
    assert (error.value.message, error.value.status) == (wo.NO_ACCESS, 409)


@pytest.mark.parametrize('status, expected', [(401, 409), (429, 429), (500, 502)])
def test_a_rejected_token_a_limit_or_an_outage_fails_the_whole_read(status, expected):
    session = FakeSession(page([{'id': 1}]), FakeResponse(status))
    with pytest.raises(wo.WhoopOAuthError) as error:
        wo.fetch_days(ACCESS, START, END, session=session)
    assert error.value.status == expected
    assert (error.value.message == wo.RECONNECT) == (status == 401)


@pytest.mark.parametrize('status', [400, 422])
def test_a_request_whoop_refuses_is_not_a_refused_connection(status):
    with pytest.raises(wo.WhoopOAuthError) as error:
        wo.fetch_days(ACCESS, START, END, session=FakeSession(FakeResponse(status)))
    assert (error.value.message, error.value.status) == (wo.UNEXPECTED, 502)


@pytest.mark.parametrize('body', [None, [], {'records': 'x'}, {'data': []}])
def test_an_answer_that_is_not_a_page_is_unexpected(body):
    with pytest.raises(wo.WhoopOAuthError) as error:
        wo.fetch_days(ACCESS, START, END, session=FakeSession(FakeResponse(200, body)))
    assert error.value.message == wo.UNEXPECTED


def test_the_read_stops_starting_calls_when_its_budget_is_spent():
    ticks = iter([0, 0, 100, 100, 100, 100])
    session = FakeSession(page([{'id': 1}]))
    fetched = wo.fetch_days(ACCESS, START, END, session=session, clock=lambda: next(ticks))
    assert len(session.calls) == 1 and fetched.incomplete


def test_a_deadline_given_by_the_caller_is_the_one_used():
    # Spent before the first call: nothing is read, and it is said so.
    session = FakeSession()
    fetched = wo.fetch_days(ACCESS, START, END, session=session, clock=lambda: 50, deadline=10)
    assert session.calls == [] and fetched.incomplete


def test_the_default_budget_leaves_room_for_the_write_under_a_30_second_server():
    # A call started at the deadline can still run its connect and read timeouts.
    assert wo.BUDGET_SECONDS == 12
    assert wo.BUDGET_SECONDS + wo.CONNECT_TIMEOUT_SECONDS + wo.REQUEST_TIMEOUT_SECONDS <= 22


def test_pages_that_never_end_are_cut_off_and_said_so():
    session = FakeSession(*[page([{'n': 1}], 'again')] * wo.MAX_PAGES_PER_ENDPOINT,
                          page(), page(), page())
    fetched = wo.fetch_days(ACCESS, START, END, session=session)
    assert fetched.incomplete and len(fetched.documents['cycle']) == wo.MAX_PAGES_PER_ENDPOINT


def test_a_session_it_made_is_closed_and_one_it_was_given_is_not(monkeypatch):
    made = FakeSession(page(), page(), page(), page())
    monkeypatch.setattr(wo, '_session', lambda: made)
    wo.fetch_days(ACCESS, START, END)
    assert made.closed
    given = FakeSession(page(), page(), page(), page())
    wo.fetch_days(ACCESS, START, END, session=given)
    assert not given.closed
