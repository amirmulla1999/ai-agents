# Shared job catalogue: design (production review gap 7)

Status: design for review. Nothing here is built yet. Building starts after the move to PostgreSQL.
Branch: `hirefinch/catalogue-design`, based on `hirefinch/employer-orgs-phase1` (943aa63).
Internal: this describes HireFinch internals. Keep it out of public places.

## 1. Problem

Every job belongs to one user. `job_posting.user_id` is set at ingest, the unique key is
`(source_id, external_id)`, and `job_source` is itself per user. So:

- If 1,000 users follow the Stripe Greenhouse board, there are 1,000 `job_source` rows, 1,000 fetches of
  the same board every discovery interval, and 1,000 copies of every Stripe posting. Each copy has its
  own description (up to 200 KB raw), parse, requirements and safety scan.
- Dedupe (`jobs/dedupe.py`) only compares a user's own rows. A posting seen by two users is never known
  to be the same posting.
- A job posted by a recruiter (employer accounts, phase 2) has no owner among the seekers. There is no
  row it could live in that every seeker could see.
- Scheduled discovery runs per user, one user after another (`scheduler._for_each_user`). The fetch cost
  grows with users × boards, not with boards.

Live data today: about 1,700 jobs, 122 applications, 3 users. The migration is small. The design
matters because of the code paths it changes, not because of the data volume.

## 2. Goals and non-goals

Goals
1. Each public posting is stored once, in a shared `job` table. Each source feed (one Greenhouse board,
   one career page) is fetched once per interval, whoever follows it.
2. Everything personal stays per user: status, match, notes, tailored resumes, application, outreach,
   offer, follow-up, interview prep.
3. Private sources stay private. A manual import, a job-alert email (IMAP or Gmail), or a search run with
   a user's own API key must never show to anyone else, and must never be used to match or dedupe
   someone else's jobs.
4. Existing `/jobs/{id}` links, notification emails, saved-search cursors, audit entries and artifact
   paths keep working. **No id changes.**
5. The design gives employer-posted jobs a home: a `job` row owned by an organisation.
6. Every phase ships on its own, with tests, and can be rolled back.

Non-goals (for now)
- A public "browse every job" page. The catalogue makes it possible (section 4.6), but it is a
  separate product decision.
- Sharing match scores. Matching depends on each person's resume and preferences, so it stays per user.
- Spreading the per-user pipeline (evaluate, tailor, apply) across several workers. That is a separate
  scaling item. See risks R8.

## 3. Decision in one paragraph

Add a shared **`job`** table for posting content, a **`feed`** table for the unit that is fetched
(one board, one page, one private mailbox), and a **`job_listing`** table recording where each job was
seen. **Keep `job_posting` as the per-user row**, with the same ids, and give it a `job_id` foreign key
to the catalogue. The content columns move from `job_posting` to `job`. Every table that references a
job today (applications, matches, resumes, outreach, offers, follow-ups, interview prep, approvals)
references `job_posting.id`, which is per user. Those references stay as they are, so no foreign key and
no URL changes. The migration is expand, then backfill, then dual-write, then switch reads, then
contract. Each step is reversible until the last one. The last one also has a downgrade, because the
dropped columns can be rebuilt from the catalogue.

## 4. Target schema

### 4.1 Overview

```
 feed (shared or private fetch unit) ──< job_listing >── job (catalogue: content, once)
   ^                                                      ^         ^
   | source_feed (who follows which feed)                 |         | organization_id (employer posts)
   |                                                      |
 job_source (per user: settings, on/off) ──< job_posting (per user: status, notes, flags) ──< job_match,
                                               (ids unchanged)                                application,
                                                                                              resume_version,
                                                                                              email_draft, ...
```

### 4.2 `feed`: what is fetched

| column | type | notes |
|---|---|---|
| id | int pk | |
| kind | str(32) | connector key: `greenhouse`, `lever`, `ashby`, `smartrecruiters`, `career_page`, `themuse`, `adzuna`, `jooble`, `job_alerts`, `manual`, `mock`, `employer` |
| key | str(512) | identity inside the kind: board token (lower case), normalised page URL, canonical JSON of a The Muse query, or `""` for a private feed |
| scope | str(24) | `""` for a shared feed, `u{user_id}` for a private one. Used in the unique key, so it works the same on SQLite and PostgreSQL (no NULLs in the key) |
| owner_user_id | int null, FK app_user CASCADE | set when private |
| config | json | the connector config for this one unit, e.g. `{"boards":[{"token":"stripe","company":"Stripe"}]}`. Never per-user filters |
| interval_minutes | int | the shortest interval among subscribers, never below the platform floor (`limits.min_discovery_minutes`) |
| next_fetch_at, last_fetch_at | timestamptz | |
| lease_until | timestamptz null | stops two workers fetching the same feed at once |
| last_status, last_error | str / text | `ok`, `ok_with_warnings`, `not_found`, `failed`, `auth_failed` |
| consecutive_failures | int | for back-off |
| subscriber_count | int | maintained when subscriptions change. 0 means it is not fetched |
| created_at | timestamptz | |

Unique `(kind, key, scope)`.

Shared or private, by kind:

| kind | feed | why |
|---|---|---|
| greenhouse, lever, ashby, smartrecruiters | **shared**, one per board token (Lever adds region: `eu:token`) | public, unauthenticated board APIs |
| career_page | **shared**, one per normalised https URL | public page, robots.txt honoured |
| themuse | **shared**, one per (category, location, page) query | public API, no key needed (open question Q1 covers an optional key) |
| employer | **shared**, one per organisation (phase 5) | the employer chose to publish |
| adzuna, jooble | **private**, one per user | fetched with the user's own key, and the query reveals what the user is looking for. Results may still link to a public job that has the same URL (section 5.4). See Q1 |
| job_alerts (IMAP or Gmail) | **private**, one per user | the user's mailbox |
| manual | **private**, one per user | what someone chose to paste |
| mock | **private**, one per user | demo data. Keeps tests independent of each other |

### 4.3 `job`: the catalogue (content, stored once)

| column | type | notes |
|---|---|---|
| id | int pk | new id space, separate from `job_posting.id`, never shown in URLs |
| visibility | str(8) | `public` or `private` |
| owner_user_id | int null, FK app_user CASCADE | required when private, null when public (check constraint) |
| organization_id | int null, FK organization SET NULL | employer-posted jobs (phase 5) |
| origin | str(16) | `feed`, `import`, `alert`, `employer` |
| canonical_url, canonical_url_sha256 | str(2048), char(64) | the hash carries the index (section 8) |
| url | str(2048) | posting link as first published |
| title, company, normalized_title, normalized_company, location, work_mode, employment_type | as today | |
| salary_min, salary_max, salary_currency, salary_period | float, float, char(3), str(8) | **new**: the amounts as published, before conversion |
| salary_min_lpa, salary_max_lpa, salary_text | as today | converted with the **platform** FX table (section 4.7) |
| experience_min, experience_max, posted_at, deadline | as today | |
| description_raw, description_text, description_sha256 | as today | |
| parsed | json | as today, plus `parser_version` |
| apply_method, apply_url, apply_email, questions | as today | |
| liveness | str(16) | `active`, `expired`, `unverified`. A fact about the posting, the same for everyone |
| flags | json | content flags only: `suspicious`, `suspicious_reasons`, `prompt_injection`, `injection_snippets`, `truncated_description`, `via`, `mock_behavior`, `email_available` |
| contacts | json | recruiter addresses found in the posting (`[{email, name, title, source, verified, note}]`), copied into each user's `recruiter_contact` when the job is linked |
| duplicate_of_job_id | int null, FK job SET NULL | **hint only**: catalogue-level cross-post. Public→public only |
| first_seen_at, last_seen_at, closed_at | timestamptz | `last_seen_at` drives liveness and cleanup |
| publish_state | str(16) null | employer posts only: `draft`, `open`, `closed` |
| posted_by_user_id | int null, FK app_user SET NULL | employer posts only |
| created_at, updated_at | timestamptz | |

`job_requirement.job_id` moves from `job_posting.id` to `job.id`. Requirements come from the parse, so
they are content.

### 4.4 `job_listing`: where a job was seen

| column | type | notes |
|---|---|---|
| id | int pk | |
| feed_id | FK feed CASCADE | |
| job_id | FK job CASCADE | |
| external_id | str(255) | the source's own id (today's `job_posting.external_id`) |
| url | str(2048) | the link as this source gives it |
| first_seen_at, last_seen_at | timestamptz | |
| active | bool | false once a full-board feed stops returning it |

Unique `(feed_id, external_id)`. This replaces today's `UniqueConstraint("source_id", "external_id")`.
It is the "update, don't duplicate" key on re-fetch.

### 4.5 Per-user tables

**`job_source`** (per user, as today) keeps the user's settings: `enabled`, `config` (board list,
`locations`, `remote_country`, queries), `schedule_minutes`. `last_run_at`, `last_status` and
`last_error` become a per-user view of their feeds (worst status wins, with board-level warnings
mapped back to the user's own board list). `auth_ok` stays per user, because it belongs to the
user's credentials.

**`source_feed`** (new): `(source_id FK job_source CASCADE, feed_id FK feed CASCADE)` primary key. It is
rebuilt from `job_source.config` whenever a user saves settings (`api/settings.py`, through
`validate_source_config`). One Greenhouse source with three boards gives three rows.

**`job_posting`** (per user, **same table, same ids**). Kept columns:

| column | stays / new | notes |
|---|---|---|
| id | stays | **the id in `/jobs/{id}`**, every FK and every audit entry |
| user_id | stays | |
| job_id | **new**, FK job RESTRICT, not null after backfill | |
| source_id | stays | the user's own source the job first came through (Jobs page "source" filter, CSV export) |
| status, status_reason | stays | the per-user state machine (`workflow/states.py`) does not change |
| is_duplicate, duplicate_of_id | stays | **per-user** dedupe: hidden only if *this user* also has the original. See section 5.5 |
| flags | stays, narrowed | per-user flags only: `duplicate`, `repost`, `similarity` |
| notes | **new**, text null | the user's own notes on the job (the brief asks for notes; there is no column for them today) |
| match_score, match_band | **new**, denormalised from the latest `job_match` | for the default sort and the score filters without the `max(id) group by` subquery (section 8) |
| discovered_at | stays | when *this user* got the job. Used by the dashboard, digest and "new today" |
| updated_at | stays | |

Unique `(user_id, job_id)`: one row per user per catalogue job. This makes linking idempotent.

Unchanged, because they reference `job_posting.id`: `job_match`, `interview_prep`, `follow_up`,
`job_offer`, `resume_tailoring_run`, `resume_version`, `application` (+ answers, attempts),
`recruiter_contact`, `email_draft` (`dedupe_key` `outreach:{job_posting.id}:{email}` stays valid),
`approval_request`, `saved_search.seen_job_id`.

### 4.6 Column by column: where each `job_posting` column goes

| today (`job_posting`) | goes to | remark |
|---|---|---|
| id | `job_posting.id` | unchanged |
| user_id | `job_posting.user_id` | unchanged |
| source_id | `job_posting.source_id` | unchanged. The catalogue tracks feeds through `job_listing` |
| external_id | `job_listing.external_id` | |
| url | `job.url` and `job_listing.url` | |
| canonical_url | `job.canonical_url` (+ `canonical_url_sha256`) | |
| title, company, normalized_*, location, work_mode, employment_type | `job` | |
| salary_min_lpa, salary_max_lpa, salary_text | `job` (+ new raw amount and currency columns) | see 4.7 |
| experience_min, experience_max, posted_at, deadline | `job` | |
| description_raw, description_text, description_sha256, parsed | `job` | |
| apply_method, apply_url, apply_email, questions | `job` | |
| status, status_reason | `job_posting` | |
| liveness | `job` | per-user expiry is still a status transition on `job_posting` |
| flags | split: content → `job.flags`, dedupe → `job_posting.flags` | |
| duplicate_of_id, is_duplicate | `job_posting` (per user) + `job.duplicate_of_job_id` (hint) | |
| discovered_at | `job_posting.discovered_at`, and `job.first_seen_at` | |
| updated_at | both | |
| requirements (relationship) | `job_requirement.job_id → job.id` | |
| — | `job_posting.notes`, `match_score`, `match_band` | new |

### 4.7 Things that look shared but are per user today

Ingest uses two user preferences. The design has to separate them from the content.

1. **Salary conversion.** `parse_job(raw, text, prefs.fx_rates_to_inr)` turns a USD or EUR salary into
   LPA with *the user's* rates. In the catalogue, the parse uses a platform FX table (a new
   `platform_setting` key, `fx_rates`, managed by the superadmin), and the raw amount and currency are
   kept. If a user has their own rates, `evaluate_job` and `job_summary` recompute the LPA figures for
   that user (a pure function, cheap). The Jobs page `min_salary` filter uses the catalogue LPA value.
   For INR postings (most of today's data) nothing changes. See Q3.
2. **Recency window.** `ingest` skips postings older than `prefs.max_posting_age_days` (or undated
   ones unless `include_undated`). The catalogue keeps everything a feed returns, up to a platform cap
   (90 days). The user's window applies when the job is **linked** to them (5.3).
3. **Location filter.** `locations` and `remote_country` sit in the user's board config and are applied
   in `_BoardConnector.fetch`. A shared feed fetches the whole board, and the filter applies per
   subscriber at link time. The filter code (`_location_filter`) moves out of the connector so both
   steps can call it.
4. **Company name.** The configured `company` is used only when the board publishes none. The feed's
   config keeps the first subscriber's name. A display override per user is not worth building.

### 4.8 Employer-posted jobs (phase 5)

- An organisation that posts jobs gets one shared `feed` (`kind="employer"`, `key=str(organization_id)`).
- A posting is a `job` row: `origin="employer"`, `visibility="public"`, `organization_id`,
  `posted_by_user_id`, `publish_state` going `draft → open → closed`. Only `open` jobs are linked to
  seekers. Closing sets `liveness="expired"`, which the reconcile task already turns into per-user
  `expired` before an application is under way.
- Seekers receive them through a per-user `job_source` of kind `employer` ("Jobs posted on HireFinch").
  It is created by `ensure_sources`, on by default, and can be switched off (Q6). Linking uses a cheap
  prefilter (target roles and locations from preferences), then the normal per-user pipeline scores the
  job. Linking does not tell the employer who received the job.
- Only verified organisations (`verified_at` set) can publish. Recruiters get "post jobs" rights in the
  `OrgRole` checks in `services/organizations.py`, as that module already anticipates.
- Applying in the app (an employer inbox) is out of scope here. `apply_method` stays `manual` or `email`
  until that is designed.

## 5. Fetching once, linking per user

### 5.1 Flow

```
scheduler "feeds" task (global, every few minutes)
  └─ claim due shared feeds (lease)          ──► connector.fetch(feed.config)   [1 HTTP fetch per board]
       └─ catalogue.ingest(feed, raws)       ──► job, job_listing   (dedupe among PUBLIC jobs only)
            └─ link.fan_out(changed jobs)    ──► job_posting rows for each subscriber that passes
                                                  that user's filters (bulk insert, ON CONFLICT DO NOTHING)

scheduler "discovery" task (per user, as today)
  ├─ private feeds of this user (alerts, manual, adzuna, jooble, mock) with the user's credentials
  │    └─ catalogue.ingest(private feed)      ──► job (private, owner = user) or link to a matching public job
  └─ advance_all(user)                        ──► evaluate → shortlist → tailor → ... (unchanged)
```

### 5.2 Ingest into the catalogue (`services/catalogue.py`, new)

For each `RawJob` from a feed:

1. Look up `job_listing (feed_id, external_id)`. If found, update `last_seen_at`. If the description hash
   changed, re-parse and re-scan the `job` once, then mark every linked `job_posting` in
   `match_evaluated` for re-evaluation (the same rule as today's
   `transition(..., "description changed; re-evaluate")`, applied to every linked user).
2. Otherwise, find candidates **in the allowed scope** (5.4) by `canonical_url_sha256` and by
   `(normalized_company, normalized_title)`, and run the unchanged `dedupe.classify`:
   - `same_url`: add a `job_listing` for this feed to the existing job.
   - `duplicate` or `repost` (public scope): create the job with `duplicate_of_job_id` as a hint.
   - `new`: create the job.
3. Parse (`parse_job` with the platform FX table), run the safety scan (`scan`), build requirements and
   contacts. This is today's `_apply_parse` without the per-user parts.
4. For a full-listing feed (the ATS boards and career pages), a successful run that no longer returns a
   listing marks it `active=false`. A job with no active listing for 2 successful runs gets
   `liveness="expired"` (Q4). This is new: today boards only ever set `active`.

### 5.3 Linking to users (`services/link.py`, new): the one place a `job_posting` is created

`link(db, user_id, job, source)` and the bulk `fan_out(job_ids)` are the **only** code that inserts
`job_posting` rows. Checks, in order:

1. **Privacy**: `job.visibility == "private"` requires `job.owner_user_id == user_id`. Otherwise it
   refuses (raises, logs at error level, writes no row). This one check backs privacy rule P1.
2. The user is active, the source is enabled, and the user is not under emergency stop.
3. The subscription's location filter (4.7.3) and the user's recency window (4.7.2). Manual imports skip
   the window, as today.
4. Per-user dedupe against the user's own rows (5.5).
5. Insert the `job_posting` (status `discovered`, `discovered_at=now`) with `ON CONFLICT (user_id, job_id)
   DO NOTHING`. Copy `job.contacts` into `recruiter_contact`. Write the `job.discovered` audit event.

Fan-out is set-based. It collects the subscribers of the job's feeds (`source_feed` ⋈ `job_source` ⋈
`app_user`), groups them by the distinct (location filter, recency window) pair, evaluates each group
once in Python, and bulk-inserts in batches of 500. A board with 1,000 subscribers and 20 new jobs is
about 40 insert statements, not 20,000 round trips.

Paused users: linking is silent data and costs nothing, so it continues while paused. Only the
pipeline (`advance_all`) and outbound actions stop, which is what pause means today (Q9).

### 5.4 Privacy rules (enforced in code, covered by tests)

- **P1.** A private job is linked only to its owner (5.3, check 1).
- **P2.** Dedupe scope. When a shared feed ingests, candidates are **public jobs only**. When a private
  feed ingests, candidates are public jobs plus the **same user's** private jobs. A private posting is
  never compared with another user's private posting. A public ingest never sees any private posting,
  so a public job can never become a duplicate of a private one.
- **P3.** Private never becomes public. Nothing from a private job (content, contacts, flags) is copied
  onto a public job. A private ingest may *link the user to* an existing public job with the same
  canonical URL. That reveals nothing to anyone: the user just gets a row pointing at content that is
  already public.
- **P4.** Subscriptions are private. No API shows who follows a feed or how many people do. Admin
  pages show totals only.
- **P5.** Manual import behaves as it does today. If the user already has a job with that URL, it
  returns that job. If a public job has that URL, it links to it, and the pasted text is not stored, the
  same as today's `same_url` path (Q5). Otherwise it creates a private job owned by the user.
- **P6.** Account deletion deletes the user's `job_posting` rows (as today), their private `job`s and
  `feed`s (cascade through `owner_user_id`) and their `source_feed` rows. Public jobs remain. They hold
  no personal data.
- **P7.** Data export (`services/data_export.py`) includes the user's `job_posting` rows and, for those
  rows, the `job` content and requirements. The generic "child of a user-owned row" walk does not reach
  `job` (it has no `user_id` and is not a child of `job_posting`), so export gets an explicit join.
  Private jobs are also included through `owner_user_id`.
- **P8.** An ops check (`hirefinch catalogue verify`, read-only) asserts that no `job_posting` points
  at a private `job` of another user. It runs in CI against fixtures and after the migration.

### 5.5 Dedupe: two levels

| level | where | purpose |
|---|---|---|
| catalogue | `job.duplicate_of_job_id` | stop storing the same posting twice. Public scope only. A hint, never used to hide anything |
| per user | `job_posting.is_duplicate`, `duplicate_of_id` | today's behaviour, unchanged: hide a cross-post only if *this user* already has the original. Links point at the user's own row, so `/jobs/{duplicate_of_id}` in `JobDetail.tsx` keeps working |

A user who follows only the board that carries the copy still sees it, because they don't have the
original. `applications.previously_applied` keeps walking per-user `duplicate_of_id`, and also checks
whether the user has applied to any `job_posting` whose `job_id` is the same catalogue job or its
`duplicate_of_job_id` root.

### 5.6 What the user sees in source settings

- The board list, location filter and on/off switch stay on the user's `job_source`. Saving rebuilds
  `source_feed`, updates `feed.subscriber_count`, and sets `feed.interval_minutes` to the subscribers'
  minimum (never below the floor).
- "Last run" shows the worst status among the user's feeds, with per-board warnings ("board 'acme' not
  found") taken from `feed.last_error`.
- "Search now" (`run_discovery(source_key=...)`) fetches the user's private feeds immediately. Shared
  feeds are re-fetched only if older than 10 minutes. Otherwise it just runs linking, so one user can't
  hammer a shared board.
- Subscribing to a board that already exists links its recent jobs (within the user's window)
  straight away, with no fetch. This is a visible speed-up.

## 6. Migration from today's data

The data is small (about 1,700 `job_posting` rows, 3 users), so each step is one transaction measured
in seconds. The plan is still written as if the data were large, because the same steps run on every
self-hosted install.

### 6.1 Steps

| # | step | reversible by |
|---|---|---|
| 0 | Back up: `pg_dump -Fc`, or the SQLite online backup, into `data/backups/`. Record the alembic head | restore |
| 1 | **Expand** (alembic revision A): create `feed`, `job`, `job_listing`, `source_feed`. Add `job_posting.job_id` (null), `notes`, `match_score`, `match_band`, `job_requirement.catalogue_job_id` (null), and the unique index `(user_id, job_id)`, which linking's `ON CONFLICT` needs. NULL `job_id`s don't collide. No reads change | `alembic downgrade` drops them |
| 2 | **Backfill** (revision A's data step, also exposed as `hirefinch catalogue backfill`, idempotent): see 6.2 | re-runnable. Downgrade clears it |
| 3 | **Verify** (`hirefinch catalogue verify`, read-only): see 6.4. The deploy stops if any check fails | — |
| 4 | **Dual write** (phase 1 code): ingest writes `job` and links, and still copies content into the old `job_posting` columns. Reads unchanged | deploy the previous image |
| 5 | **Switch reads** (phase 3 code), module by module | deploy the previous image (columns still written) |
| 6 | **Contract** (revision B, after at least 2 weeks of soak and a fresh backup): drop the content columns from `job_posting`, re-point `job_requirement`, set `job_posting.job_id` NOT NULL | revision B's downgrade re-adds the columns and refills them from `job` |

### 6.2 Backfill: how the copies dedupe

1. **Feeds from settings.** For each `job_source`, expand `config` into feeds using the same rules as
   the settings page (board tokens lower-cased, page URLs normalised), and write `source_feed`. Private
   kinds get one feed per source, with `scope=u{user_id}`.
2. **Group the copies.** Rows from shared kinds are grouped by
   `(source.kind, external_id, canonical_url)`. Rows from Greenhouse, Lever, Ashby and SmartRecruiters
   carry the board in their URL, so the group maps to a feed. Rows from career pages map by page host.
   Where the grouping key agrees but the URL doesn't (a board changed its URL scheme), the rows stay in
   separate groups and are listed in the report.
3. **One `job` per group.** The content comes from the copy with the newest `updated_at` (the freshest
   fetch). Copies whose `description_sha256` differs from the chosen one are counted in the report.
   Their users keep the evidence of what they applied to in the application record file
   (`applications._write_record`) and the tailored resume folder, which do not change.
4. **Private rows** (manual, job_alerts, adzuna, jooble, mock): one private `job` per row, owner = the
   row's user. No merging, not even inside one user. Today's per-user dedupe already decided those.
5. **Point every row**: `job_posting.job_id = group's job.id`. Write `job_listing` rows (feed,
   external_id, url). Split `flags` (content flags to `job.flags`, dedupe flags stay). Copy the
   representative copy's requirements to `catalogue_job_id`, and leave the other copies' requirement
   rows for the contract step to delete. Set `match_score` and `match_band` from the latest `job_match`.
   Fill `job.contacts` from the representative copy's `recruiter_contact` rows with
   `source in ('job_description', 'connector')`. User-added contacts stay per user, untouched.
6. **Catalogue hint**: where a user's `duplicate_of_id` links two rows whose jobs are both public, set
   `job.duplicate_of_job_id` (first one wins). Per-user `is_duplicate` and `duplicate_of_id` are not
   touched.

**Ids:** `job_posting.id` does not change, so `/jobs/{id}` links, emails already sent (`reminders._link`),
`saved_search.seen_job_id`, `audit_event.entity_id`, `email_draft.dedupe_key`, artifact folders
(`job-{id}`) and every FK stay valid. No renumbering, no redirect table.

### 6.3 Rollback

- **Before contract (steps 1 to 5):** the old columns are still written, so rolling back means deploying
  the previous image. `alembic downgrade` of revision A drops the new tables and columns without
  touching old data.
- **After contract (step 6):** revision B's downgrade re-adds the content columns and fills them with
  `UPDATE job_posting SET ... FROM job WHERE job.id = job_posting.job_id`, and re-points requirements
  (one copy per user row). It is tested in CI like the upgrade. The pre-contract backup remains the last
  resort.
- Feed fetching (phase 2) has a feature switch (`platform_setting` `catalogue.shared_fetch`). Off means
  per-user fetching exactly as today, still writing through the catalogue.

### 6.4 Dry run against a copy of the live database

Never against the live database, and never from the main checkout (it is the live site's source).

1. Take a copy. PostgreSQL: `pg_dump -Fc` from the live instance (read-only), then `pg_restore` into a
   scratch database on the same host. SQLite: `sqlite3 data/hirefinch.db ".backup /tmp/...db"`.
2. From a separate worktree with the phase 1 code, point `HIREFINCH_DATABASE_URL` at the copy and run
   `alembic upgrade head`, then `hirefinch catalogue backfill --report report.json`, then
   `hirefinch catalogue verify`.
3. `verify` checks, and exits non-zero on any failure:
   - the `job_posting` row count is unchanged, and every row has `job_id`;
   - the `application` count (122 today) is unchanged, and every `application.job_id` resolves through
     `job_posting.job_id` to a `job`;
   - no `job_posting` points at a private `job` owned by someone else (P8);
   - for every row, the content the old columns hold matches the `job` content, or the difference is in
     the report's "content drift" list;
   - every public `job` has at least one `job_posting`, and every private `job` has its owner's;
   - the `/api/jobs` list for each user returns the same ids, in the same order, before and after
     (compared through the API against the copy).
4. The report gives: catalogue jobs created, copies merged, the copies-per-job distribution, drift
   count, unmapped feeds, and timing. With 3 users the expected merge rate is low. The report confirms
   the mapping, not the savings.
5. Read-only first: `hirefinch catalogue plan` (phase 0) runs steps 2 to 4 of the grouping **without
   writing**, and can run against a copy today, before any schema change.

## 7. Affected modules and phases

### 7.1 Phases (each one ships on its own with tests)

**Phase 0: read-only planner** (can start before PostgreSQL)
- `cli.py`: add `catalogue plan` (grouping report against a DB copy).
- Tests: grouping on fixture data (same board followed by 3 users, an import with a public URL, alerts).

**Phase 1: expand, backfill, dual write** (no visible change)
- `db/models.py`: `Feed`, `Job`, `JobListing`, `SourceFeed`. `JobPosting.job_id` and the new columns.
  `JobRequirement.catalogue_job_id`.
- `migrations/versions/`: revision A (works on SQLite in batch mode and on PostgreSQL), with the backfill.
- `services/catalogue.py` (new): catalogue ingest. `services/link.py` (new): `link` and `fan_out`.
- `services/jobs.py`: `ingest` writes `job` and `job_listing`, then links, **and** keeps filling the
  old `job_posting` columns. `import_manual` follows P5.
- `cli.py`: `catalogue backfill`, `catalogue verify`.
- Tests: migration upgrade and downgrade on SQLite, plus PostgreSQL in CI if available. Backfill
  idempotence. Every privacy rule P1 to P3 and P5. The existing suite stays green.

**Phase 2: shared fetching**
- `scheduler.py`: new global task `feeds` (claims due feeds with a lease and fetches them). `discovery`
  keeps per-user private feeds plus `advance_all`.
- `workflow/pipeline.py`: `run_discovery` runs private feeds and triggers shared ones under the
  10-minute rule. `advance_all` unchanged.
- `connectors/ats.py`: `_location_filter` moves out of `_BoardConnector.fetch` and is applied at link
  time. Connectors fetch one feed's config.
- `connectors/base.py`: `SourceContext.preferences` becomes optional for shared feeds. Adzuna, Jooble
  and job alerts (private) still get it.
- `api/settings.py`, `services/source_config.py`: saving a source rebuilds `source_feed`. Source status
  comes from feeds.
- `services/notify.py`: `notify_connector_auth` stays per user. Shared feed failures go to admins
  (`ops_alerts`), not users.
- Tests: 3 users on one board give **1** fetch (counted with a fake `SafeFetcher`). The location filter
  and age window per subscriber. A paused user. Liveness after a job leaves a board. Lease contention
  (two workers, one fetch). The switch off falls back to per-user fetching.

**Phase 3: reads from the catalogue**
- The `JobPosting` model gets read-only properties (`title`, `company`, `description_text`, ...)
  proxying to `self.job` (relationship `lazy="joined"`). Attribute reads in 20-odd modules keep
  working unchanged. Queries that **filter or sort** on content columns join `Job` explicitly.
- Module by module (the table in 7.2). Each one gets its own commit and tests.
- Tests: the full suite, plus list, filter and sort equivalence tests against the dual-written columns.

**Phase 4: contract**
- Revision B. Remove dual writes and the compatibility of the old columns. Keep the properties, or
  rename `JobPosting` → `UserJob` in a mechanical follow-up (Q2).
- Tests: upgrade, downgrade and upgrade round trip. `verify` passes.

**Phase 5: employer postings** (employer accounts phase 2 builds on this)
- `services/organizations.py`, `api/organizations.py`: post, edit, open and close jobs, for verified
  organisations, with role checks.
- `services/jobs.ensure_sources`: the per-user `employer` source. `services/link.py`: prefiltered
  fan-out on publish.
- Frontend: employer job editor. Seeker job detail shows "Posted on HireFinch by <organisation>".

### 7.2 Every module that uses `JobPosting` today

| module | what changes | phase |
|---|---|---|
| `db/models.py` | new tables. `JobPosting.job_id`, `notes`, `match_*`. `JobRequirement` re-keyed. Proxy properties | 1, 3, 4 |
| `db/__init__.py` | export `Job`, `Feed`, `JobListing`, `SourceFeed` | 1 |
| `services/jobs.py` | `ingest` split into catalogue ingest and link. `_snapshot` written once per content version under `artifacts/catalogue/` (private jobs stay under the user's folder). `import_manual` follows P5. `evaluate_job` applies per-user FX. `rescore` re-parses each **catalogue** job once and re-scores each user row. `ensure_sources` adds `employer` | 1–3, 5 |
| `jobs/dedupe.py` | no change: it is pure, and the caller now supplies a scoped candidate list | — |
| `jobs/matching.py` | no change (pure). It receives `job` content | — |
| `workflow/states.py` | no change. `transition` still writes `job_posting.status`. Re-evaluation fan-out calls it per user | — |
| `workflow/pipeline.py` | `run_discovery` split into private feeds and shared triggers. `advance_all` filters by user rows (unchanged). `advance` reads content through `job` | 2, 3 |
| `scheduler.py` | new `feeds` task. `_reconcile` expires per-user rows whose `job.deadline` passed or whose `job.liveness` is `expired` (one join instead of a scan over all users' copies) | 2, 3 |
| `api/jobs.py` | `_filtered` joins `Job` for q, company, title, location, work_mode, salary, experience, posted_after. Score filters and sort use `job_posting.match_score`. `job_detail` reads content from `job`, and duplicates stay per user. `import_job` follows P5 | 3 |
| `api/deps.py` | `job_summary` reads `job` (+ per-user FX). `get_owned` unchanged: ownership is still `job_posting.user_id` | 3 |
| `api/dashboard.py` | counts stay on `job_posting` (status, `discovered_at`, `is_duplicate`). No content join | 3 |
| `api/applications.py` | joins stay on `job_posting` for status. Title, company and URL through `job` | 3 |
| `api/extension.py` | `_matches` and `apply_url` through `job` | 3 |
| `api/outreach.py` | labels through `job` | 3 |
| `api/resume_builder.py`, `api/resumes.py` | ownership on `job_posting`, labels through `job` | 3 |
| `api/tracking.py` | follow-ups and offers unchanged (per-user ids). `newest_job_id` unchanged | 3 |
| `api/settings.py` | saving a source rebuilds `source_feed`. Status shows feed health | 2 |
| `api/admin.py` | the "jobs" stat splits into catalogue jobs and user rows, and adds feeds with their health | 3 |
| `services/applications.py` | `previously_applied` also checks the same catalogue job and root (5.5). Content reads through `job`. `_write_record` unchanged (it snapshots what was applied to) | 3 |
| `services/outreach.py` | content through `job`. `dedupe_key` unchanged | 3 |
| `services/tailoring.py` | content through `job`. Artifact paths keep `job-{job_posting.id}` | 3 |
| `services/interview_prep.py` | content through `job` | 3 |
| `services/skill_gaps.py` | unchanged joins (per user). Requirements through `job` | 3 |
| `services/notify.py` | subjects through `job`. Digest counts on `job_posting` | 3 |
| `services/reminders.py` | `matching()` reuses `api.jobs._filtered`, so it follows automatically. `seen_job_id` cursor unchanged | 3 |
| `services/assistant/tools.py` | `_job` ownership unchanged. Search uses `_filtered`-style joins. Cards read `job` | 3 |
| `services/accounts.py` | delete also clears private `job`, `feed` and `source_feed` (P6). The order is still RESTRICT children first | 1 |
| `services/data_export.py` | explicit export of linked `job` content and requirements (P7) | 1 |
| `services/company_finder.py`, `services/job_fetch.py`, `connectors/catalog.py`, `connectors/web.py` | mention schema.org "JobPosting" only. `connectors/ats.py` loses the location filter (phase 2). Catalogue specs gain a `shared: bool` | 2 |
| `cli.py` | `catalogue plan`, `backfill`, `verify`. The approval command reads content via `job` | 0, 1, 3 |
| `services/organizations.py`, `api/organizations.py` | employer posting | 5 |
| frontend `JobDetail.tsx`, `Outreach.tsx`, `ResumeStudio.tsx` | no change (ids stable). Notes field and "Posted on HireFinch" badge added | 3, 5 |
| `docs/architecture.md`, `docs/deployment.md` | data model, the new `feeds` task, the switch | each phase |

Tests: no test builds `JobPosting(...)` directly. All go through `ingest` or `import_manual`. That
keeps fixture churn low. `test_jobs.py`, `test_sources.py`, `test_workflow_e2e.py`,
`test_tracking.py`, `test_data_export.py`, `test_accounts.py` and `test_multi_instance.py` get the new
cases.

## 8. Performance and indexes

### 8.1 PostgreSQL

| table | index | serves |
|---|---|---|
| job | `UNIQUE (canonical_url_sha256) WHERE visibility = 'public'` | same-URL dedupe and import lookup. Hashing keeps the btree small (URLs run to 2 KB) |
| job | `(normalized_company, normalized_title) WHERE visibility = 'public'` | dedupe candidates for public ingest |
| job | `(owner_user_id, normalized_company, normalized_title) WHERE visibility = 'private'` | private-scope dedupe (P2) |
| job | `(owner_user_id)` | account deletion, export |
| job | `(deadline) WHERE deadline IS NOT NULL` and `(liveness, last_seen_at)` | reconcile, cleanup |
| job | `(organization_id, publish_state)` | employer pages |
| job | `GIN (title gin_trgm_ops)`, `GIN (company gin_trgm_ops)` (pg_trgm) | `ILIKE '%q%'` on the Jobs page. Description search moves to a generated `tsvector` column with GIN when a catalogue browse page exists |
| job_listing | `UNIQUE (feed_id, external_id)`, `(job_id)` | re-fetch upsert, liveness |
| feed | `UNIQUE (kind, key, scope)`, `(next_fetch_at) WHERE subscriber_count > 0` | claiming due feeds |
| source_feed | PK `(source_id, feed_id)`, `(feed_id)` | fan-out subscriber lookup |
| job_posting | `UNIQUE (user_id, job_id)` | idempotent linking |
| job_posting | `(job_id)` | content change → linked users |
| job_posting | `(user_id, status)`, `(user_id, match_score DESC NULLS LAST, id DESC)`, `(user_id, discovered_at)` | the Jobs page default sort, dashboard, digest, `advance_all` |
| job_match | `(job_id, id)` | history. "Latest" no longer needs a subquery |
| job_requirement | `(job_id)` (existing, re-pointed) | |

The worst query today is in `api/jobs._latest_match_subquery`. It computes
`max(job_match.id) GROUP BY job_id` over **all users'** matches on every list request. The new
`job_posting.match_score` and `match_band` (written by `evaluate_job`, inside the same transaction as
the new `job_match` row) remove it from the list, the CSV export and saved-search alerts. This fix
stands alone and could ship before the catalogue.

Fetch and link cost: fetches scale with distinct feeds, not users × feeds. Fan-out is batched
`INSERT ... SELECT ... ON CONFLICT DO NOTHING`. A claimed feed is processed in one transaction per batch
of 500 links, so a big board never holds a long lock. Feed claiming uses
`UPDATE feed SET lease_until = now() + interval ... WHERE id IN (SELECT id ... FOR UPDATE SKIP LOCKED)`,
so several scheduler instances share work.

Storage: today each copy stores a description up to 200 KB raw and 100 KB text. With N subscribers per
posting, content storage falls by about a factor of N. Per-user rows are about 100 bytes each.

### 8.2 SQLite in the meantime

Building waits for PostgreSQL, but tests run on in-memory SQLite (`tests/conftest.py`) and a
self-hosted install may stay on SQLite. So:

- Every migration uses `batch_alter_table` (the `job_posting` and `job_requirement` rebuilds are cheap at
  this size), as the employer-organisations revision already does.
- Partial indexes work on SQLite (`sqlite_where=`, as `uq_organization_verified_domain` already uses).
  The `scope` column avoids NULL-in-unique-key differences.
- `ON CONFLICT DO NOTHING`: a small helper picks `sqlalchemy.dialects.postgresql.insert` or
  `sqlalchemy.dialects.sqlite.insert` (SQLite 3.24+).
- No `SKIP LOCKED` on SQLite. The lease `UPDATE ... WHERE lease_until < now` alone is correct with a
  single writer. SQLite installs run one scheduler instance, as documented.
- No pg_trgm or tsvector: the migration creates those indexes only on PostgreSQL
  (`if op.get_bind().dialect.name == "postgresql"`). SQLite keeps `LIKE` scans, which are fine at
  single-install sizes.
- Fan-out batches stay small (500) so the single SQLite writer lock is held briefly.

## 9. Risks

| # | risk | mitigation |
|---|---|---|
| R1 | A private job leaks to another user (a link bug or a dedupe-scope bug) | one insert path (`link`) with an owner check. Scoped candidate queries. Tests for P1 to P5. `catalogue verify` in CI and after deploys |
| R2 | Content drift: users' copies of one posting differ today (fetched at different times) | the freshest copy wins. Drift is listed in the dry-run report. Applications keep their own record files and tailored resumes |
| R3 | A user sees a different salary because the platform FX differs from their own | per-user FX recompute (4.7.1). INR postings are unaffected. Q3 |
| R4 | A new "absent from board ⇒ expired" rule expires a job someone is applying to | the per-user transition only happens in pre-application states (`_EXIT_EARLY`), as today. A rule of 2 runs. Q4 |
| R5 | Fan-out storm when a popular board posts many jobs | batched set inserts, a per-run cap on links per feed with the remainder on the next run, monitoring of the feed lag |
| R6 | One shared fetch failing now affects every follower | back-off with `consecutive_failures`. Admin alert. Users see "board temporarily unavailable" rather than a per-user error |
| R7 | Aggregator terms (Adzuna, Jooble, The Muse) may not allow showing one user's results to others | keyed aggregators stay private (Q1). The Muse attribution stays on the job |
| R8 | The per-user pipeline (scoring, tailoring) still runs users one after another | out of scope. It is the next scaling item. The catalogue reduces fetching, not scoring |
| R9 | Two migrations change a live table on a live site | dry run on a copy. Backup. Contract only after soak. Tested downgrade |
| R10 | Phase 3's proxy properties hide N+1 queries | `lazy="joined"` on `JobPosting.job`. Query-count assertions in list tests |

## 10. Open questions for the owner

1. **Q1. Keyed aggregators.** Results fetched with a user's own Adzuna or Jooble key: keep them private
   to that user (recommended; their terms tie the key to the user, and the query shows what the user is
   looking for), or share them in the catalogue? And The Muse: shared without a key (recommended), or
   per user when someone has their own key?
2. **Q2. Naming.** Keep the per-user table physically named `job_posting` (recommended: no FK or id
   churn) and only rename the Python class to `UserJob` later, or rename the table too?
3. **Q3. Salary currency.** Keep per-user FX overrides (recomputed per user), or move to one platform FX
   table only?
4. **Q4. Liveness.** Mark a job expired once it has been missing from its board for 2 successful fetches?
   It is new behaviour, and it changes what users see.
5. **Q5. Imports with a public URL.** Link to the public job (fresher, shared updates, the same as today's
   same-URL behaviour; recommended), or always keep the user's pasted copy as a private job?
6. **Q6. Employer jobs to seekers.** A "Jobs posted on HireFinch" source on by default with opt-out
   (recommended), or opt-in? Is a public catalogue browse page wanted at all, and when?
7. **Q7. Retention.** Delete public catalogue jobs that no user row references and no feed has seen
   for 90 days?
8. **Q8. Notes.** Add per-user free-text notes on a job now (a new feature, small), or leave the column
   for later?
9. **Q9. Paused users.** Should new jobs keep arriving in a paused user's list (recommended; it is silent
   and cheap), or nothing until they resume?
10. **Q10. Description versions.** Keep a `job_revision` history of description changes (evidence of what
    was shown when), or rely on application record files and tailored resumes, as today?
11. **Q11. Order.** Ship the `match_score` denormalisation (8.1) ahead of the catalogue, since it helps
    today and does not depend on PostgreSQL?

## 11. Effort estimate

One engineer who knows the codebase, including tests and docs. Calendar time for review and soak is
extra.

| phase | content | estimate |
|---|---|---|
| 0 | read-only `catalogue plan` and the grouping report | 1 day |
| 1 | schema expand, backfill, verify, dual write, P1–P3/P5 tests, export and deletion | 4–5 days |
| 2 | shared feeds task, linking with per-subscriber filters, settings sync, liveness, lease, switch | 5–7 days |
| 3 | reads from the catalogue across about 25 modules, list and filter equivalence, `match_score` | 4–5 days |
| 4 | contract migration with a refilling downgrade, cleanup | 2 days (+ 2 weeks soak before it) |
| 5 | employer postings on the catalogue (posting UI, role checks, fan-out to seekers) | 6–8 days |
| — | dry run on the live copy, deploy runbook updates | 1 day per migration |

Total for gap 7 (phases 0 to 4): about **16–20 engineering days**. Employer posting (phase 5) adds
6–8 days on top.
