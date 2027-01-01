"""The log of changes to organization settings and access (``setting_change``).

Two halves (docs/setting-change-log_architecture.md):

- **The database writes the log.** Triggers on the tables in ``TABLES`` record
  every change with its old and new values, in the transaction that makes it,
  whoever makes it: the API, the admin, a command, a migration, another
  application on this database, or a person at a SQL prompt. A change that
  cannot be recorded is not made.
- **The application says who.** ``add_context`` runs on every query Django
  sends and, before one that writes such a table, hands the trigger the account,
  request or command behind it. A row without that came from outside promop and
  carries the database login alone.

``install`` runs after every ``migrate``, so every deploy puts back a trigger
that was dropped or switched off, and the log says that it did.
"""
import json
import logging
import os
import re
import socket
import sys
import time
from contextlib import nullcontext
from contextvars import ContextVar

from django.db import OperationalError, connections, transaction

logger = logging.getLogger(__name__)

TABLES = ('organization', 'org_trust', 'group_access', 'application_organization', 'identity')
LOG_TABLE = 'setting_change'

#: The request being served, set by ``SettingChangeContextMiddleware``.
current_request: ContextVar = ContextVar('setting_change_request', default=None)

_WRITE = re.compile(
    r'\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?)\s+(?:ONLY\s+)?(?:"?\w+"?\.)?"?(?:'
    + '|'.join((*TABLES, LOG_TABLE)) + r')\b',
    re.IGNORECASE,
)


# ---- who is making the change ----------------------------------------------------

def _process() -> str:
    """The command this process runs, without its arguments: one may be a secret."""
    program = os.path.basename(sys.argv[0] or '') or 'python'
    command = sys.argv[1] if len(sys.argv) > 1 else ''
    return f'{program} {command}' if re.fullmatch(r'[a-z][a-z0-9_]*', command) else program


def _task() -> str | None:
    celery = sys.modules.get('celery')
    task = celery.current_task if celery else None
    return task.name if task else None


def _addresses(request) -> str:
    """Every address the request claims, then the one that connected to promop.

    Whole, because a client can type the start of ``X-Forwarded-For``: each proxy
    adds on the right, so the end is what can be believed, and is kept if cut.
    """
    claimed = request.META.get('HTTP_X_FORWARDED_FOR', '').strip()
    return ', '.join(filter(None, (claimed, request.META.get('REMOTE_ADDR'))))[-600:]


def _storable(value):
    """Text jsonb accepts: no NUL and no lone surrogate."""
    if not isinstance(value, str):
        return value
    return value.replace('\0', '').encode('utf-8', 'replace').decode('utf-8')


def _context() -> dict:
    context = {
        # Cloud Run's job execution or revision, else the machine.
        'runtime': (os.environ.get('CLOUD_RUN_EXECUTION') or os.environ.get('K_REVISION')
                    or socket.gethostname()),
    }
    request = current_request.get()
    if request is None:
        task = _task()
        return context | {'source': f'task {task}' if task else _process()}

    from patient_portal.api.middleware import _get_client_id
    from promop.sentry import redact_secret_segments

    user = getattr(request, 'user', None)
    signed_in = bool(user and user.is_authenticated)
    return context | {
        'source': f'{request.method} {redact_secret_segments(request.path)}'[:600],
        'actor_id': str(user.pk) if signed_in else None,
        'actor_email': (getattr(user, 'email', '') or None) if signed_in else None,
        'client_id': _get_client_id(request),
        'ip_address': _addresses(request),
    }


def add_context(execute, sql, params, many, context):
    """Database ``execute_wrapper``: tells the triggers who is behind a write."""
    connection = context['connection']
    if not isinstance(sql, str) or not _WRITE.search(sql):
        return execute(sql, params, many, context)
    # As Django's own execute would, before anything reaches a broken transaction.
    connection.validate_no_broken_transaction()
    described = json.dumps({key: _storable(value) for key, value in _context().items()})
    # The setting lasts until the transaction ends, so a pooled connection never
    # carries one request's account into the next.
    with nullcontext() if connection.in_atomic_block else transaction.atomic(using=connection.alias):
        # On the driver's own cursor: not a query of the caller's to count or log.
        with connection.wrap_database_errors:
            context['cursor'].cursor.execute(
                "SELECT set_config('promop.change_context', %s, true)", [described])
        return execute(sql, params, many, context)


def watch_connection(sender, connection, **kwargs):
    """``connection_created`` receiver. It fires again on every reconnect."""
    if connection.vendor == 'postgresql' and add_context not in connection.execute_wrappers:
        # First, because ``connection.execute_wrapper()`` removes the last one on exit.
        connection.execute_wrappers.insert(0, add_context)


# ---- the triggers ----------------------------------------------------------------

_RECORD = """
DECLARE
    context jsonb := nullif(current_setting('promop.change_context', true), '')::jsonb;
    before jsonb := CASE WHEN TG_OP IN ('UPDATE', 'DELETE') THEN to_jsonb(OLD) END;
    after jsonb := CASE WHEN TG_OP IN ('INSERT', 'UPDATE') THEN to_jsonb(NEW) END;
    subject jsonb := coalesce(after, before);
    org bigint;
    org_slug text;
    account bigint;
    account_address text;
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        NULL;
    ELSIF TG_TABLE_NAME = 'organization' THEN
        org := (subject->>'id')::bigint;
        org_slug := subject->>'slug';
        before := before - 'id' - 'created_at';
        after := after - 'id' - 'created_at';
    ELSIF TG_TABLE_NAME = 'identity' THEN
        -- Only accounts with full access to every organization, before or after.
        IF NOT (coalesce((before->>'is_staff')::boolean, false)
                OR coalesce((before->>'is_superuser')::boolean, false)
                OR coalesce((after->>'is_staff')::boolean, false)
                OR coalesce((after->>'is_superuser')::boolean, false)) THEN
            RETURN NULL;
        END IF;
        account := (subject->>'id')::bigint;
        account_address := subject->>'email';
        SELECT jsonb_object_agg(key, value) INTO before FROM jsonb_each(before)
            WHERE key IN ('is_staff', 'is_superuser', 'is_active', 'email');
        SELECT jsonb_object_agg(key, value) INTO after FROM jsonb_each(after)
            WHERE key IN ('is_staff', 'is_superuser', 'is_active', 'email');
    ELSE
        -- A patient's grant reaches their own record only: it is not an
        -- organization's setting, and there is one per sign-up.
        IF TG_TABLE_NAME = 'group_access'
                AND coalesce(before->>'role', 'patient') = 'patient'
                AND coalesce(after->>'role', 'patient') = 'patient' THEN
            RETURN NULL;
        END IF;
        before := before - 'created_at' - 'granted_at' - 'redirect_url';
        after := after - 'created_at' - 'granted_at' - 'redirect_url';
        org := coalesce(subject->>'org_id', subject->>'granting_org_id', subject->>'organization_id')::bigint;
        IF org IS NULL AND subject->>'group_id' IS NOT NULL THEN
            SELECT organization_id INTO org FROM patient_group WHERE id = (subject->>'group_id')::bigint;
        END IF;
        SELECT slug INTO org_slug FROM organization WHERE id = org;
        account := (subject->>'identity_id')::bigint;
        SELECT email INTO account_address FROM identity WHERE id = account;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF before IS NOT DISTINCT FROM after THEN
            RETURN NULL;
        END IF;
        -- A setting or an account: what changed. A trust or a grant: all of it,
        -- since "expires_at changed" says nothing without the role.
        IF TG_TABLE_NAME IN ('organization', 'identity') THEN
            SELECT jsonb_object_agg(b.key, b.value), jsonb_object_agg(b.key, after->b.key)
                INTO before, after
                FROM jsonb_each(before) b WHERE b.value IS DISTINCT FROM after->b.key;
        END IF;
    END IF;

    INSERT INTO setting_change (
        changed_at, action, table_name, row_id, organization_id, organization_slug,
        account_id, account_email, old_values, new_values,
        actor_id, actor_email, client_id, source, ip_address, runtime,
        database_user, database_application, database_address
    ) VALUES (
        clock_timestamp(),
        CASE TG_OP WHEN 'INSERT' THEN 'added' WHEN 'UPDATE' THEN 'changed'
                   WHEN 'DELETE' THEN 'removed' ELSE 'emptied' END,
        TG_TABLE_NAME, (subject->>'id')::bigint, org, org_slug,
        account, account_address, before, after,
        context->>'actor_id', context->>'actor_email', context->>'client_id', context->>'source',
        context->>'ip_address', context->>'runtime',
        session_user, current_setting('application_name', true), host(inet_client_addr())
    );
    RETURN NULL;
END;
"""

_REFUSE = """
BEGIN
    RAISE EXCEPTION 'setting_change is append-only' USING ERRCODE = 'insufficient_privilege';
END;
"""

_FUNCTIONS = {'record_setting_change': _RECORD, 'refuse_setting_change_edit': _REFUSE}

#: (table, trigger) -> when it fires and what it calls.
_TRIGGERS = {
    **{(table, 'setting_change_row'):
       'AFTER INSERT OR UPDATE OR DELETE ON {} FOR EACH ROW EXECUTE FUNCTION record_setting_change()'
       for table in TABLES},
    **{(table, 'setting_change_truncate'):
       'AFTER TRUNCATE ON {} FOR EACH STATEMENT EXECUTE FUNCTION record_setting_change()'
       for table in (*TABLES, LOG_TABLE)},
    (LOG_TABLE, 'setting_change_append_only'):
        'BEFORE UPDATE OR DELETE ON {} FOR EACH ROW EXECUTE FUNCTION refuse_setting_change_edit()',
}


def problems(connection) -> list[str]:
    """What is missing, switched off or out of date. Empty when the log is complete."""
    with connection.cursor() as cursor:
        cursor.execute(
            'SELECT proname, prosrc FROM pg_proc '
            'WHERE pronamespace = current_schema()::regnamespace AND proname = ANY(%s)',
            [list(_FUNCTIONS)])
        bodies = dict(cursor.fetchall())
        cursor.execute(
            'SELECT c.relname, t.tgname, t.tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid '
            'WHERE c.relnamespace = current_schema()::regnamespace AND t.tgname = ANY(%s)',
            [sorted({name for _table, name in _TRIGGERS})])
        enabled = {(table, name): state for table, name, state in cursor.fetchall()}
    found = [f'function {name}' for name, body in _FUNCTIONS.items() if bodies.get(name) != body]
    # 'A': fires always, a session in replica mode (a data restore) included.
    found += [f'trigger {name} on {table}' for table, name in _TRIGGERS
              if enabled.get((table, name)) not in ('A', b'A')]
    return found


INSTALL_LOCK_TIMEOUT = '2s'
INSTALL_ATTEMPTS = 15
INSTALL_PAUSE_SECONDS = 2


def install(using: str = 'default') -> list[str]:
    """Create or repair the triggers; returns what had to be put right."""
    connection = connections[using]
    if connection.vendor != 'postgresql':
        return []
    # A database migrated only part of the way has nothing to log yet.
    if not {*TABLES, LOG_TABLE, 'patient_group'} <= set(connection.introspection.table_names()):
        return []
    if not problems(connection):
        return []
    for attempt in range(1, INSTALL_ATTEMPTS + 1):
        try:
            return _install(connection)
        except OperationalError:
            # Not skipped: a deploy that cannot log settings should not go on.
            if attempt == INSTALL_ATTEMPTS:
                raise
            logger.warning('Setting-change logging not installed yet (attempt %s): a table is in use', attempt)
            time.sleep(INSTALL_PAUSE_SECONDS)


def _install(connection) -> list[str]:
    with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
        # A trigger waits for open writes to its table, and new writes wait behind
        # it: give up soon and try again, rather than hold the application up.
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [INSTALL_LOCK_TIMEOUT])
        # Several instances may boot at once.
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('setting_change_install'))")
        found = problems(connection)
        if not found:
            return []
        cursor.execute('SELECT quote_ident(current_schema())')
        schema = cursor.fetchone()[0]
        for name, body in _FUNCTIONS.items():
            # SECURITY DEFINER: another application's login may write these tables
            # with no right on the log, and its changes are recorded all the same.
            cursor.execute(
                f'CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER '
                f'SET search_path = pg_catalog, {schema}, pg_temp AS $body${body}$body$')
            cursor.execute(f'REVOKE EXECUTE ON FUNCTION {name}() FROM PUBLIC')
        for (table, name), definition in _TRIGGERS.items():
            if f'trigger {name} on {table}' in found:
                cursor.execute(f'DROP TRIGGER IF EXISTS {name} ON "{table}"')
                cursor.execute(f'CREATE TRIGGER {name} ' + definition.format(f'"{table}"'))
                cursor.execute(f'ALTER TABLE "{table}" ENABLE ALWAYS TRIGGER {name}')
        cursor.execute(
            'INSERT INTO setting_change (changed_at, action, table_name, new_values, source, runtime, database_user) '
            "SELECT clock_timestamp(), CASE WHEN EXISTS (SELECT 1 FROM setting_change) "
            "THEN 'logging_repaired' ELSE 'logging_started' END, %s, %s::jsonb, %s, %s, session_user",
            [LOG_TABLE, json.dumps({'installed': found}), _context()['source'], _context()['runtime']])
    logger.warning('Setting-change logging installed or repaired: %s', ', '.join(found))
    return found


def install_after_migrate(sender, using, **kwargs):
    """``post_migrate`` receiver, connected for this app only."""
    install(using)
