# Local release / retired cloud experiment handoff

R3 changes the supported entry to `python -m app.cli serve` (personal) or
`python -m app.cli serve --demo` (isolated synthetic workspace). The listener is
127.0.0.1, one process, SQLite, with proxy-header parsing disabled. Build the
frontend before launching. Existing unbound or multi-user databases are refused;
never point the launcher at legacy `backend/data/app.db`.

Current migration head: `0017_turn_context`; 48 business tables, excluding
`alembic_version`; the school dictionary still contains 2593 rows. Frozen
0001-0016 remain unchanged. A historical 0014 backup must first be verified
against its historical manifest (0014_m4b_community / 51 business tables).
`0014_m4b_community_and_observability.py` remains the historical filename; it is
not a revision ID. There is no automatic stamp or truncation of legacy IDs.

0017 blocks downgrade before DDL when turns, turn receipts or new project-scope
conversations exist. 0016 downgrade loses project relationships. Verify older
backups with explicit EXPECTED_HEAD and EXPECTED_TABLES. Restore the paired
pre-upgrade snapshot to a new path and account for changes since the backup.

Before upgrading an old copy: stop writers, back up committed WAL using the
SQLite backup API, archive all six community tables plus reply notifications and
checkin sharing states, and pair the DB with original files, eval exports and
SHA-256 manifests. Restore to a new path and verify integrity, FKs, row counts and
original-file hashes before offline activation. 0015 downgrade reconstructs six
empty tables only. Full content rollback requires the paired historical backup.
The existing backup.sh PostgreSQL/container workflow is experimental, not a
replacement for local SQLite paired backup and recovery.

Both compose files are disabled by the `retired-cloud-experiment` profile. They
retain optional PostgreSQL/Redis/worker resource configuration for future
independent testing; they are not a supported release topology. The old cross-
container Caddy/API route conflicts with the loopback-only trust boundary.
Dockerfile defaults to the same local CLI; no container, image, remote host,
certificate or live PostgreSQL/Redis validation is claimed by this change.

Web sessions are exchanged with one-use, 60-second launcher tickets. Never print
or persist tickets, cookies, CSRF tokens, model keys or session credentials. The
native bearer bridge is disabled. Browser mutation requests need exact Origin,
CSRF and workspace ID/generation. There is no account-password or WebSocket probe.

Run `deploy/scripts/smoke.sh` with PYTHON selecting the installed backend Python.
It creates a disposable synthetic DB and verifies health, ticket exchange,
bootstrap and protected writes. It never requests access to a personal DB. The
Redis, worker and memory scripts are for an explicitly selected experiment only.
The Caddy file retains SSE flushing but is not enabled by the local launcher.

Personal/demo workspaces, backups, eval exports and private keys are excluded
from Git and the build context. The frozen A2 synthetic corpus, report and publishing documentation live in evaluation/ and the read-only frontend report artifact; A2 results do not validate a real provider or production corpus. The offline migrate-owner activation command is not yet implemented; existing legacy databases remain read-only and cannot be launched.
Configuration edits alone do not establish runtime acceptance.
