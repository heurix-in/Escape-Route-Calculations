# EVAQ multi-user: sign-in, roles, audit log, database

Sign-in is **off by default**. With it off EVAQ works exactly as before (single user, no accounts).

## Turning it on

```bash
cd backend
export EVAQ_DATA_DIR=/srv/evaq-data          # projects, drawings, evaq.db
export EVAQ_AUTH=1                           # require sign-in on every /api request
export EVAQ_RECORDS=db                       # optional: keep project records in the database
python -m evaq.auth.cli migrate              # copy existing file projects into the database (files are kept)
python -m evaq.auth.cli create-user --username admin --name "Site Admin" --role approver --admin
uvicorn evaq.main:app --port 8000
```

The password is typed at a prompt (or read from `EVAQ_NEW_PASSWORD` for scripted set-ups). It is never a
command-line argument. Further accounts are added on the **Users & Audit** page or with the CLI.

| Setting | Default | Meaning |
|---|---|---|
| `EVAQ_AUTH` | off | `1` requires sign-in |
| `EVAQ_DATABASE_URL` | `sqlite:///<data>/evaq.db` | any SQLAlchemy URL, e.g. `postgresql+psycopg://user@host/evaq` (install `psycopg`) |
| `EVAQ_RECORDS` | `file` | `db` stores project JSON records in the database; source PDFs/DXFs, overlays and logos stay in the data folder |
| `EVAQ_SESSION_HOURS` | 12 | session length |

## Roles

| Role | May |
|---|---|
| viewer | read everything, download reports |
| engineer | everything a viewer may, plus change projects, drawings, models, scenarios and settings, run calculations, raise and prepare report revisions |
| checker | as engineer, plus check or return a report revision |
| approver | as checker, plus approve a report revision and delete projects |

*Administrator* is a separate flag: manage accounts, set project roles, read the whole audit log.
A **project role** replaces an account's own role inside one project (e.g. a viewer who is the engineer on one job).

Rules are enforced on the server for every request (`evaq/auth/rbac.py`), not only hidden in the screens.
When sign-in is on, a report is signed by the signed-in account (the typed name is ignored); the preparer
cannot check or approve their own revision (compared by account id).

## Security measures

* Passwords: scrypt (N=2^14, r=8, p=1, 16-byte salt), minimum 10 characters, must not contain the user name.
* Sessions: random 256-bit tokens; only a SHA-256 of each token is stored. Ended by sign-out, expiry, password
  change, or disabling the account.
* Five wrong passwords lock the account for 15 minutes. Unknown user names take as long to refuse as wrong passwords.
* Browser sessions use an HttpOnly, SameSite=Strict cookie, and every change request must carry the `X-EVAQ`
  header the app sends (cross-site request protection). Scripts can use `Authorization: Bearer <token>` instead.
* The last active administrator cannot be removed or disabled.

Not included: HTTPS termination (run behind a TLS reverse proxy), password reset by email, multi-factor sign-in.

## Audit log

Every change request (method, path, result, project, account), every refused request, sign-in, failed sign-in,
lock-out, sign-out and account change is written to `audit_events`. Project audit lines (calculation run, report
signed, …) also record the account name and id. Administrators read it on **Users & Audit** or at
`GET /api/auth/audit?user_id=&project_id=`.

## Single sign-on (ready, not connected)

`evaq/auth/providers.py` defines the `IdentityProvider` interface. The local password provider is the only one
implemented. An OIDC or SAML provider would return an `Identity(provider="oidc:<issuer>", subject=<sub>)`;
`AuthService.login_identity` then opens a session only for an account an administrator registered with that
provider and subject (`auth_provider`, `external_subject` columns). No identity provider is configured or contacted.

## Database and migration

All tables use portable SQLAlchemy Core types (`evaq/db.py`); the test suite checks the schema compiles for
PostgreSQL as well as SQLite, but it has only been run against SQLite.
`python -m evaq.auth.cli migrate [--dry-run]` copies every project record and the project audit trail into the
database, checks every run's content hash after the copy, never overwrites a record already in the database, and
leaves the files in place as the backup. Running it twice copies nothing new.

Not included: a job queue for long vision tasks, optimistic locking between two people editing the same drawing
model at the same moment (the last save wins, and the audit log shows both), per-project hiding of projects
(every account can read every project).
