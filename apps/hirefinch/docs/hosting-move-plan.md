# HireFinch: moving off the home PC (production review gaps 1 and 2)

Status: plan, not started. Written 2026-12-13.

## Where things stand

| | Today (home PC) | After the move |
|---|---|---|
| Machine | One home PC, residential connection, Tailscale Funnel | A cloud VM in an Indian region |
| Database | SQLite file, 33 MB (1,717 jobs, 3 users) | PostgreSQL 16 (managed, or in Compose at first: decision D2) |
| Files | Local disk: ~63 MB generated resumes, a few uploads | Phase 1: a disk volume on the VM. Phase 2: a private object storage bucket |
| Address | `hirefinch.<tailnet>.ts.net` | Your own domain, e.g. `jobs.<yourdomain>` (decision D3) |
| HTTPS | Tailscale | Caddy with Let's Encrypt (already in `docker-compose.prod.yml`) |
| Scheduler | Inside the API | Its own `worker` container (already in the prod overlay) |
| Backups | Archives on the same PC | Nightly, encrypted, copied to another provider or region, with a tested restore |

The production setup already exists and is tested: `docker-compose.yml` + `docker-compose.prod.yml`
(PostgreSQL, API, worker, Redis, web, Caddy), `deploy/deploy.sh`, `deploy/backup.sh`,
`make hirefinch-deploy TARGET=me@server`, and `docs/deployment.md`. What is missing is the data move,
off-site backups and object storage. Phase 0 is done (see below).

Every stored file path is relative (`data:…`, `artifacts:…`; checked on the live database: 0 absolute
paths), so files can move to another folder or bucket without rewriting the database.

## Decisions needed from you

- **D1. Provider and account.** Recommended: one provider for the VM, the database and object storage,
  in an Indian region (Mumbai or Bangalore), billed to whoever owns HireFinch. If the owner already has
  a cloud account and a policy for where personal data may live, use that. Options: AWS (Lightsail or EC2,
  RDS, S3), DigitalOcean (Droplet, Managed PostgreSQL, Spaces), Azure (VM, Flexible Server, Blob).
- **D2. Managed PostgreSQL now, or later?** Managed gives automatic backups, point-in-time restore and
  patching, at a higher monthly cost. PostgreSQL in Compose on the VM is cheaper and enough for a few
  users, but then nightly dumps are the only backups. Recommended: managed, if the budget allows.
- **D3. Domain.** A domain you control, with a DNS record for the site (e.g. `jobs.<yourdomain>`).
  The Tailscale address cannot be kept.
- **D4. Platform email.** Sign-up verification and password resets need a sending service with SPF, DKIM
  and DMARC on the domain (e.g. Amazon SES, Postmark, Brevo). People's own mailboxes keep working as they do now.
- **D5. Downtime window.** About an hour, announced to the users beforehand.

## Phase 0: prepare (no user impact), about 2 days of work

**Done 2026-12-13.** The backend tests now also run on PostgreSQL (they all passed unchanged; CI runs
both), `hirefinch copy-database` copied a snapshot of the live database (17,156 rows, 28 tables) into
PostgreSQL and verified it in 9 seconds, `backup.sh` uploads off-site with restic, `make
hirefinch-restore-check` restores into a throwaway database, and `deploy.sh` packages the extension for
`HIREFINCH_DOMAIN`. Still to try on the server: the restic upload, and `backup.sh` with a managed database (D2:
it dumps from the Compose `db` service today).

1. **Tests on PostgreSQL:** run the backend suite and `alembic upgrade head`/`check` against a
   PostgreSQL 16 container too (locally and in CI, like the Saathi workflow), and fix what differs
   (case-sensitive LIKE, string lengths, time zones, JSON).
2. **`hirefinch copy-database`** (new command): copies every table from the SQLite file into an empty
   PostgreSQL database that `alembic upgrade head` has created. It goes table by table in foreign-key
   order, in batches with bound parameters, resets the id sequences, and checks row counts and a
   per-table checksum afterwards. It counts only unless given `--yes`, and refuses to write into a
   database that already has rows. Tests: a seeded SQLite database copied to PostgreSQL in CI, compared
   row by row.
3. **Off-site backups:** `deploy/backup.sh` gains an optional upload (restic or rclone, encrypted with its
   own key) to a bucket at a different provider or region, and `make hirefinch-restore-check`
   restores the latest backup into a scratch database and counts rows. Retention: 14 daily and 8 weekly.
4. **Domain-bound pieces:** the extension zip is built for `HIREFINCH_DOMAIN` (today it reads
   `data/public_url`), and the extension allows that host.
5. **Runbook updates:** `docs/deployment.md` and `docs/breach-runbook.md` for the server (commands
   change from `docker exec hirefinch-home-api-1` to the prod Compose project).

## Phase 1: the server (no user impact), about 1 day

1. Create the VM (2 vCPU, 4 GB RAM, 40 GB disk, Ubuntu LTS), with SSH keys only, the firewall open on
   80 and 443 only, automatic security updates and Docker.
2. Create the database (D2) with private networking only, TLS required, and a least-privilege
   `hirefinch` role that owns only its database.
3. Create the backup bucket (private, encrypted, versioned, lifecycle rules).
4. Point the DNS record at the VM.
5. Secrets in `.env` on the server, mode 600 (see `docs/deployment.md`):
   - **`HIREFINCH_ENCRYPTION_KEYS`: the same key as the home site** (`apps/hirefinch/secrets/encryption_key`),
     or every saved SMTP password, AI key, Gmail token and two-factor seed becomes unreadable;
   - a **new** `HIREFINCH_SECRET_KEY` (it only signs short-lived sign-in state);
   - the database password, the superadmin email, `HIREFINCH_PRIVACY_CONTACT_EMAIL`, and platform email (D4).
6. Google Cloud Console: add the new address's redirect URIs for Google sign-in and Gmail
   (`https://<domain>/api/auth/google/callback` and `https://<domain>/api/integrations/gmail/callback`); keep the old ones until the cutover is done.
7. Deploy with `make hirefinch-deploy TARGET=me@server` and check `/healthz`, `/readyz` and
   `/healthz/scheduler`.

## Phase 2: rehearsal (no user impact), half a day

1. Take a home backup. Copy the database and files to the server.
2. `hirefinch copy-database` into the new database, then copy the files into the files volume.
3. Run through: sign in (with two-factor), the job list and region filter, open a generated resume,
   download my data, send a test email, a discovery run, and a scheduled task.
4. Measure how long the copy takes: that sets the downtime.
5. Wipe the rehearsal database (it holds real personal data) and keep the notes.

## Phase 3: cutover (about an hour of downtime)

1. Tell users the time, and that they will need to sign in again at the new address and reinstall the
   browser extension.
2. Stop the home site (`make hirefinch-home-down`). Do not delete anything.
3. Take a final home backup and copy it to the server.
4. `hirefinch copy-database --yes`, copy the files, and start the server stack. Check row counts against the home database.
5. Smoke-test as in the rehearsal, then open the site.
6. Keep the old address showing a short "HireFinch has moved" page with the new link for a month.

**Rollback:** start the home site again (`make hirefinch-home-up`). Anything written on the server after
the cutover would be lost, so decide within the first hour.

## Phase 4: files to object storage (gap 2), about 3–4 days, any time after the move

1. A storage layer with two backends, local disk (as today, and for tests) and S3-compatible. It keeps the
   existing stored keys (`data:masters/1/x.pdf`), so the database does not change.
2. Change the places that read or write files (uploads, rendering, tailoring, the data export, retention
   deletion, application records, admin) to use it. Rendering still works in a temporary folder and
   uploads the result.
3. A private bucket with server-side encryption and no public access. Downloads still go through the API
   (it checks the owner and streams the file), so there are no public links.
4. `hirefinch copy-files` (counts unless `--yes`, verifies checksums), then switch `HIREFINCH_STORAGE=s3`.
5. Backups then cover the database and the bucket (versioning plus a copy to the backup bucket).

## Phase 5: afterwards

- Two weeks after a quiet cutover: wipe the home copies of personal data (keep the final backup
  off the PC, encrypted), revoke the Tailscale auth key, and delete the first rollback archive.
- Outside uptime check on `/healthz` and `/healthz/scheduler` (gap 5).
- Restore drill once a month.
- Then the work that waits on PostgreSQL: full-text search (gap 8, step 2) and the shared job catalogue (gap 7).

## Effort

| Phase | Work | Estimate |
|---|---|---|
| 0 | PostgreSQL test run, copy-database, off-site backups and restore check, extension URL, docs | 2 days |
| 1 | server, database, bucket, DNS, secrets, first deploy | 1 day |
| 2 | rehearsal with real data | 0.5 day |
| 3 | cutover | 1 hour of downtime, half a day in all |
| 4 | object storage | 3–4 days |

Phases 0–3: about 4 days of work. Phases 0 and 4 are code and can start now; 1–3 need D1–D5.

## Risks

- **Wrong encryption key on the server:** stored secrets become unreadable. Check with
  `hirefinch reencrypt-secrets` (dry run) on the rehearsal copy: it must report 0 unreadable.
- **A gap in the copied data** (an SQLite-only value PostgreSQL rejects, such as a string longer than its
  column): the rehearsal finds it, and copy-database stops on the first error without a partial result.
- **Personal data in transit:** copy over SSH only, never through a chat or file-sharing tool. Delete the
  rehearsal data after use.
- **Email deliverability** at the new domain: set SPF, DKIM and DMARC before the cutover, and send a test.
