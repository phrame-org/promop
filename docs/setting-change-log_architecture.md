# The setting-change log

Every change to an organization's settings, or to who has access to it, leaves a
row in `setting_change`: what it was, what it became, when, who did it and by what
route. Code: `patient_portal/setting_changes.py`. Tests: `tests/test_setting_changes.py`.

`audit_event` is a different record: one row per request, with no setting and no
values, and nothing for a change that was not a request.

## What is logged

| Table | Logged |
|---|---|
| `organization` | every column: public demo access (`allows_patient_signup`), patient-only sign-up, public aggregated data, sign-up declarations, active status, name, slug, unit system; creation and deletion. A setting added later is logged without further work |
| `org_trust` | email-domain and organization trusts added, changed and removed |
| `group_access` | `org_admin`, `doctor` and `analyst` grants added, changed (role, expiry, pending verification) and removed, at an organization or a patient group. A `patient` grant is left out: it reaches only that person's own record |
| `application_organization` | an API client tied to an organization, moved or removed |
| `identity` | accounts with full access to every organization: staff or superuser status given or taken, and a change to such an account's address or active status |

Not logged here: invitations sent (the grant that follows is), membership of the
staff role groups (`STAFF_ROLES`), patient groups, deployment environment
variables, and the contents of passwords or tokens, ever.

## Who writes it

**Database triggers**, in the transaction that makes the change. A change that is
rolled back leaves no row, and one that cannot be recorded is not made.

The application adds who is behind it. `add_context` sees every query Django
sends; before one that writes a logged table it puts the account, request or
command in a setting that lasts until the transaction ends, and the trigger reads it.

| Route | Recorded as |
|---|---|
| API and web pages | the account, its address, the API client, method and path, and the addresses (below) |
| Django admin | the same |
| Management commands, deploy steps (`ensure_signup_orgs`, `setup_admin`), migrations, data loads | the command (`manage.py ensure_signup_orgs`), never its arguments, and the job execution, revision or host. Not the person who ran it |
| Background tasks | the task's name |
| Another application, or SQL run directly on the database | the change, with `source` empty: the database login, client name and network address. Not the person, where a login is shared |

`ip_address` is the whole `X-Forwarded-For` header followed by the address that
connected to promop. Each proxy adds on the right, and a client can type anything at
the start, so read it from the right: the last entries are the deployment's own
proxies, and the one before them is the client. (`audit_event` keeps only the first
entry, which can be forged.)

`granted_by_id` in a grant's or trust's values names who gave it where the
application knows, such as an invitation accepted by somebody not yet signed in.

## What it does not cover

- **Somebody with the database owner's password** can switch a trigger off or edit the
  log. Editing a row by mistake is refused,
  `TRUNCATE` leaves a row of its own, and a trigger switched off is put back by the
  next deploy with a `logging_repaired` row. That row says logging was broken, not
  what changed meanwhile. Only the database server's own audit log (pgAudit, Cloud
  SQL audit logs), kept where that person cannot reach it, closes this.
- **A false name.** Any login that can write these tables can set
  `promop.change_context` itself and so claim an account, request or command. What
  it cannot choose is `database_user`, and `database_address` is the server's own
  reading: compare them with the application's usual ones.
- **Changes before it was installed.** It starts at the `logging_started` row.
- **A restore.** Restoring a dump brings the dump's settings and the dump's log.
- **During the first deploy** the earlier release may still be serving: its changes
  are recorded without the account, as if made outside the application.
- **SQLite**, which only a developer's fallback uses.

## Keeping the triggers in place

They are installed by a `post_migrate` receiver rather than a migration, so that
every deploy compares them with the code and repairs what differs, and so that the
pytest suite, which skips migrations, has them. To change what is logged, edit
`setting_changes.py`; the next `migrate` replaces the functions. They are
`ENABLE ALWAYS`, so a session in replica mode is logged too, and `SECURITY DEFINER`,
so another application's login needs no right on the log.

Installing needs a short lock on each table. It waits two seconds for one, so writes
are never held up for long behind an open transaction, and tries again for about a
minute. If it still cannot, `migrate` fails, and the deploy with it.

## Reading and keeping it

In the Django admin under **Setting changes**: search by organization slug or
address; read-only for everyone; IP addresses for superusers. SQL works too:

```sql
SELECT changed_at, old_values, new_values, actor_email, source, database_user
  FROM setting_change WHERE organization_slug = 'clinic' ORDER BY id DESC;
```

Rows are kept for good: nothing deletes them, and `prune_audit_events` (which applies
`AUDIT_EVENT_RETENTION_DAYS`, six years by default, to `audit_event` when somebody
runs it; nothing schedules it) does not touch them. They hold the addresses of
professional and staff accounts after those accounts are deleted, which is the
purpose. The table is system data and is never copied between instances.
