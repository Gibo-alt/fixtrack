# FixTrack

A maintenance portal where tenants report a problem and staff take it from submission to resolution. Each tenant can see only their own requests, including when opening a request by URL.

**Stack:** Python WSGI · server-rendered HTML/CSS · SQLite  
**Verified:** Six automated tests cover the workflow, tenant isolation, filters, and session behaviour.

[Run locally](#run-locally) · [Walkthrough](#walkthrough) · [Tests](#tests)

![FixTrack tenant dashboard with the request queue and status cards. All records shown are fictional.](docs/demo-screenshot.jpg)

*FixTrack tenant dashboard with the request queue and status cards. All records shown are fictional.*

```mermaid
flowchart LR
  Tenant[Tenant: submit and track] --> Portal[FixTrack portal]
  Staff[Staff: assign and resolve] --> Portal
  Portal --> DB[(SQLite: requests and timeline)]
```

## Run locally

Requires Python 3.11 or later. No packages, external services, or credentials to install.

```bash
python3 app.py --db data/demo.sqlite3 demo
python3 app.py --db data/demo.sqlite3 serve
```

Open <http://127.0.0.1:8080>. On Windows, use `py -3` in place of `python3`.

| Role | Username | Password |
| --- | --- | --- |
| Tenant | `tenant.alex` | `tenant-demo-2026` |
| Separate tenant | `tenant.sam` | `tenant-demo-2026` |
| Staff | `staff.jo` | `staff-demo-2026` |

These documented demo accounts exist only after explicitly seeding a demo database. Do not use them with real data. For a fresh non-demo database, use `python3 app.py --db data/local.sqlite3 add-user your.name tenant` to provision a tenant; replace the role with `staff` for staff. The CLI prompts for the password without echoing it.

## Walkthrough

1. As Alex, report a leaking tap. The new request appears on your dashboard.
2. Sign out and sign in as Sam. The request does not appear, and opening its URL directly returns “Request not found.”
3. Sign in as Jo. Assign the request to yourself, start work, and mark it resolved. As Alex, reopen it and check the timeline.

## Engineering decisions

- **Python WSGI and server-rendered HTML:** The core workflow needs no JavaScript. The responsive interface is served with one stylesheet.
- **SQLite:** Users, sessions, requests and timeline events are stored locally. A staff transition updates the request and appends its event in one transaction. Conditional updates reject stale or unassigned changes.
- **Permissions:** The server checks tenant ownership before returning a request or processing an update. The assignment and status endpoints also require the staff role. A hidden link or button is not the security boundary.
- **Sessions:** Random session tokens are hashed at rest. Passwords use salted PBKDF2, state-changing forms use CSRF checks, and signing out invalidates the stored session.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests exercise the real route handlers with fresh SQLite databases. They cover sign-in, cross-tenant isolation, status filters, staff-only changes, invalid form submissions, persistence, the assignment-to-resolution workflow and sign-out.

## Scope and attribution

This is a local MVP, not a hosted production service. A production deployment would need HTTPS and secure cookies, a production WSGI server, login throttling, multi-staff assignment/reassignment policy, fixture-free onboarding and an operations plan for backups and retention. Requests are intentionally single-assignee and have only three states.

Initial implementation and documentation were generated with AI assistance for Alex Gibson's review. Use the walkthrough and tests to understand the design before describing any part as your own work.
