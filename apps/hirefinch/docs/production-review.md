# HireFinch: architecture review, gaps and roadmap

December 2026. This review covers how the app is built today, what was fixed in this round, what stands
between HireFinch and a production service for many users, and a proposed design for recruiter and company
accounts. Competitor notes come from public help pages and vendor material; vendor claims are marked.

## 1. What changed in this round (all tested)

| Area | Change | How it was checked |
|---|---|---|
| Resume (ATS) parsing | **Dates:** `Jan-2020`, `Jan'20`, `January, 2020`, `01-2020`, `06.2019`, `till now`, `until`, `Since Jan 2021`. Durations like `(2 yrs 3 mos)` are dropped. Implausible years are rejected. **Headings:** about 60 new ones, incl. Indian (`Educational Qualifications`, `Personal Details`, `Declaration`, `Languages Known`, `Internships`). `Volunteer Experience` is no longer work. **Roles:** company-first entries, `Title at Company`, `Title – Company Pvt. Ltd.`. **Header:** a `RESUME`/`Curriculum Vitae` title line is not the name. Name and contact on one line. Labelled fields (`Mobile:`, `Address:`). GitHub/portfolio links. `(+91)` and US phone formats. A `Contact` sidebar section. **Skills:** one skill per bullet, `\|`/`•` separators; repeated skills, education or certification sections are merged, not overwritten. **Files:** DOCX page header (contact), contact lines in footers, tables in reading order (two-column layouts), text boxes. PDF running headers repeated on every page. | 19 new tests (`tests/test_ats_parsing_gaps.py`); all older parser tests unchanged |
| Region search | New `geo.py`: 27 countries with their states and cities, city aliases (Bangalore/Bengaluru, Gurgaon/Gurugram, Bombay/Mumbai, ...), metros (Delhi NCR, MMR, Bay Area), "remote, anywhere" detection. Jobs API: `country=IN\|US\|...\|REMOTE`, `include_remote`, alias-aware `location`, `GET /api/jobs/regions` with counts. UI: region picker with counts, "+ Remote anywhere", one-tap Indian city chips. Matching: a preference of "India" or "Delhi NCR" now matches "Hyderabad" / "Noida" (before, such on-site jobs could be wrongly disqualified). | 13 backend tests (`tests/test_regions.py`), 1 UI test, and a browser check on a local copy |
| Theme | Light / Dark / System, five accents (indigo, blue, violet, fuchsia, rose; each keeps white text on buttons at ≥4.5:1), Standard / Large text. No flash on load (CSP-safe `theme-init.js`), synced across tabs. Toggle in the sidebar; full options under Account → Appearance. | 11 UI tests; build; contrast measured on 8 pages in both modes, failures fixed |
| Assistant skills | New tools: `skill_gaps`, `interview_prep`, `resume_check` (ATS read-back test), region arguments on `search_jobs`. The no-AI fallback understands them too ("what are my skill gaps?", "prepare me for job #9", "check how an ATS reads my resume", "jobs in India including remote"). New chat cards for skill gaps and in-app links. | 2 new tests; all four tried in the browser |

Final suite: **backend 426 passed, 1 skipped; frontend 60 passed; type-check and production build pass.**

## 2. Current architecture in one paragraph

One FastAPI process holds the API, an in-process scheduler (database leases), and all services. The data lives
in PostgreSQL in production and SQLite at home. The SPA is React 19 + Vite + Tailwind 4. Every external call goes
through one allowlisted, SSRF-safe HTTP client (`net.py`). LLMs only propose wording, and deterministic
validators accept or reject it. Strong points worth keeping:

- an explicit job state machine;
- crash-safe "attempt row first" submissions;
- per-user encrypted secrets;
- TOTP, Google sign-in, CSRF, and a strict CSP;
- a full audit trail;
- a read-only master resume, with a validator that refuses invented facts.

That honesty is the product's real differentiator (section 6).

## 3. Gaps before this is production for "all users"

Ordered by risk. **P0** = before inviting the public, **P1** = soon after, **P2** = scale.

Fixed since this table was written (each with tests):
- **Gap 3:** secrets moved to `secrets/`; the API gets only its own variables.
- **Gap 5, in part:** JSON logs with a request ID, and `/healthz/scheduler`. Error tracking and alerting are still open.
- **Gap 6, in part:** several API instances are now safe: migration lock, lease renewal, recovery grace.
- **Home backups:** `make hirefinch-home-backup` and `make hirefinch-home-restore`.
- **Sign-in abuse:**
  - failed sign-ins are counted per account and address (10 in 15 minutes), so nobody can lock someone else out by knowing their email;
  - 50 failures from all addresses pause the account;
  - two-factor challenges work once and are spent after 5 wrong codes.
- **AI cost (gap 10, per user):** hourly limits on advancing, tailoring and processing a job, and a daily AI
  request budget per user (`HIREFINCH_AI_DAILY_REQUESTS`, default 300). A platform-wide budget for shared keys
  and per-source token buckets are still open.
- **Gap 6:** the scheduler can run as its own `worker` container (`HIREFINCH_ROLE`); the prod overlay does.
  Moving resume rendering and parsing off the API is still open.
- **Gap 11:** two-column PDFs are read column by column; scanned PDFs are read with Tesseract when switched on.
- **Gap 4:** Account → Your data → "Download my data" (a zip of everything kept about the person, without
  sign-in secrets), next to the existing self-service delete; a published privacy contact on the privacy
  notice (`HIREFINCH_PRIVACY_CONTACT_EMAIL`); and a breach runbook (`docs/breach-runbook.md`) with
  `hirefinch sign-out-everyone` and `hirefinch reencrypt-secrets`; and consent per purpose (AI help,
  equal-opportunity answers): asked separately at sign-up or once after sign-in, changed in Account → Privacy
  choices, enforced in code (no AI call, no stored answers without it), every change in the activity log.
- **Gap 13:** the unused `skills` and `ats` guide sections are dropped, with the ATS guide file nothing else read.
- **Gap 14, in part:** axe-core runs in the web tests on 15 pages and page states (sign-in pages, privacy
  notice, account, dashboard, jobs, profile, automation, tracker, queue, outreach, resume studio, activity log,
  integrations, organisation, resume builder); it found and fixed an unnamed table column. Not yet covered: job
  detail, admin, assistant; contrast in a real browser is still checked by the theme tests only.
- **Gap 5, in part:** a failed scheduled task emails the administrators (once a day per task). Error tracking
  and an outside uptime check on `/healthz/scheduler` are still open.
- **Gap 8, step 1:** each job's country, city and remote scope are stored at ingest (`hirefinch backfill-places`
  for old rows) and the region filter uses them. Full-text search waits for PostgreSQL.
- **Gap 9:** pay is kept as written (amount, currency, period) next to the LPA value filters use
  (`hirefinch backfill-salaries`).
- **Gap 12:** education entries are structured: degree, field, institution, year, CGPA or %, and school boards.
- **Gap 7:** design written (`docs/job-catalogue-design.md` on `hirefinch/catalogue-design`); 11 owner questions open.
- **Seeker features:** saved searches with daily email alerts (region step 3), follow-up reminders, an offer
  stage with deadline reminders.

| # | Gap | Why it matters | Recommendation | Pri |
|---|---|---|---|---|
| 1 | **Hosting is a home PC behind a tunnel** | One machine, residential uplink, no off-site backup. The Funnel outage this week took the site down. | Small VPS or managed platform with managed PostgreSQL. Run the existing `docker-compose.prod.yml` + Caddy, with nightly off-site `make hirefinch-backup`. Keep home hosting for demos only. | P0 |
| 2 | **Files on local disk** (`data/masters`, `artifacts/`) | Resumes are personal data; local disk cannot scale out or survive a host loss. | S3-compatible object storage, server-side encryption, private bucket, signed URLs. Keep the checksum manifest. | P0 |
| 3 | **Secrets in the wrong container** (fixed) | `data/home.env` (with the Tailscale auth key) is the API's `env_file`. The API mounts all of `data/`, so it could read a future tunnel token. | Give the API only the variables it needs. Mount only `data/` subfolders it uses. Use a secrets manager in production. | P0 |
| 4 | **Privacy law** (India DPDP Act 2023, GDPR for EU users) | Resumes contain DOB, phone, CTC; Indian resumes often add father's name, marital status. | Consent text per purpose, self-service export and delete (retention service exists: expose it), a grievance contact, a breach runbook. Never send DOB or similar unless the user opts in. | P0 |
| 5 | **Observability** | Nobody is told when discovery, email or the scheduler fails. | Structured JSON logs, error tracking (e.g. Sentry, self-hostable), uptime check on `/healthz`, metrics for queue depth and source failures. | P0 |
| 6 | **One process does API + scheduler + parsing + rendering** | A heavy PDF render or LLM call slows every request. | Run the scheduler as a separate worker container from the same image (leases already allow it). Move render/parse to the worker. Set `HIREFINCH_REDIS_URL` so rate limits are shared. | P1 |
| 7 | **Jobs are copied per user** (`job_posting.user_id`) | 1,000 users × the same Greenhouse board = 1,000 copies and 1,000 fetches. A recruiter's post cannot be shown to every seeker. | Split into a shared `job` catalogue (deduped, fetched once per source) and per-user `job_match` / saved / status rows. This is also the base for employer posting (section 4). | P1 |
| 8 | **Search is `LIKE`** | Fine for hundreds of jobs, slow for 100k. No ranking. | PostgreSQL full-text (`tsvector` + GIN) first; Meilisearch/OpenSearch later. Store normalised `country`, `city` and `remote_scope` columns at ingest (from `geo.py`) and index them. | P1 |
| 9 | **Salary is LPA-only** | Global users think in annual USD/GBP/EUR; the parser converts currencies to LPA. | Store `salary_min`, `salary_max`, `currency`, `period` as written, plus a normalised value for filters. Show it in the user's currency. | P1 |
| 10 | **No quotas per user for LLM and sources** | One user can exhaust shared keys or a source's rate limit. | Per-user daily budgets; a platform-level budget for shared keys; per-source global token buckets in Redis. | P1 |
| 11 | **Multi-column PDFs and scanned PDFs** | pypdf reading order can interleave columns; image-only PDFs have no text. | Try pdfplumber/pdfminer layout analysis to detect columns; offer OCR (Tesseract) as an opt-in. Today the app says "scanned PDFs are not supported". | P1 |
| 12 | **Education is plain lines** | Recruiters filter on degree, year, CGPA vs %. | Structured education (degree, field, institution, start/end, score + scale), mapped to JSON Resume with India extensions (10th/12th board and marks). | P2 |
| 13 | **Two installed writing guides are never used** | The `skills` and `ats` sections of the skill packs (`resume/skillpacks`) are loaded but no prompt asks for them. | Use them when the AI rewrites the skills section and when explaining ATS test failures, or drop them from the manifest. | P2 |
| 14 | **Accessibility** | Contrast is now measured, but there is no automated check. | Add axe-core to the vitest suite or a Playwright smoke test per page, in both themes. | P2 |

## 4. Recruiter, company and job-seeker accounts (proposed design)

Today every account is a job seeker (`Role` = `user`, `admin`, `superadmin`). How others do it:

- **LinkedIn and Indeed:** a **company page** sits above **recruiter seats**. A "verified" badge requires both a
  verified company and a poster who works there.
- **Hirect and Instahyre (India):** stress verified, decision-maker recruiters.
- **India-specific fields are first-class everywhere:** CTC in LPA, notice period ("serving notice, can join
  by"), immediate joiner, years of experience, and freshness filters.

**Data model (new tables):**

- `organization`: name, domain, website, logo, size, industry, HQ country, `verified_at` and `verification_method`
  (`work_email` | `dns_txt`).
- `org_member`: user, organization, `role` (owner | admin | recruiter), `status`, invited_by.
- `app_user.account_type`: `seeker` | `employer` (a person may be both; the UI switches mode).
- `job_post`: written by an employer, in the shared catalogue (gap 7). Fields:
  - title, description, employment type, work mode, locations (country/city via `geo`), remote scope;
  - salary min/max + currency + period, with an option to hide it from seekers but still match on it (as Instahyre does);
  - experience range, notice-period preference, skills;
  - screening questions with a **must-have** flag;
  - status draft | open | paused | closed, `expires_at` (30 days, renewable).
- `candidate_application`: the application to a `job_post`, with stage
  (applied → screening → shortlisted → interview → offer → hired | rejected). A `stage_event` history records who
  and when, and recruiters can add notes.
- `seeker_profile.visibility`: private (default) | visible to verified recruiters | public. Recruiter talent
  search sees **only opted-in** profiles and never contact details until the seeker accepts a contact request.

**Flows:**

- **Sign-up:** sign-up asks "Looking for a job" or "Hiring", and employers then create or join an organization.
- **Company verification:** a work email at the company domain, or a DNS TXT record. Posting needs a verified
  organization. The existing scam and prompt-injection checks (`jobs/safety.py`) also run on employer posts.
- **Posting:** a guided form that shows a preview of how the post will match. Screening must-haves auto-sort
  applicants, but a person always confirms a rejection.
- **Seeker transparency:** status updates come from the employer's pipeline, with "viewed", "shortlisted" and
  "closed" shown to the seeker. Each employer also gets a response-rate badge.
- **Matching both ways:** the existing explainable scorer ranks applicants for the recruiter, with the same "why"
  reasons seekers already see. The verified-resume guarantee means recruiters can trust the facts.

**Size:** this is the largest piece (new tables, migrations, permissions, three UIs). It should come after gaps
1–7, and needs a product decision: stay a seeker-side agent, or become a two-sided job board.

## 5. Region-wise search: next steps

Done now: country, city aliases, metros, remote-anywhere, India city shortcuts, and region counts.

Next:

1. Store normalised geo at ingest (gap 8).
2. Radius search ("within 25 km of Pune") with a GeoNames city table: lat/long, no PostGIS needed at first.
3. A saved search per region with email alerts ("new Python jobs in Delhi NCR, daily").
4. Per-region discovery defaults: Adzuna/Jooble country and Naukri/Indeed alert parsing for India; Greenhouse,
   Lever and Ashby boards everywhere.

## 6. What HireFinch can do that others don't

1. **Verified, honest tailoring.** Every tailored resume is checked against the master, so no invented skills,
   years or numbers. Auto-apply tools are criticised for exactly this (LazyApply reviews are about 2/5 on
   Trustpilot).
2. **Supervised auto-apply.** Nothing is submitted or sent without approval (or an explicit policy), and every
   attempt is recorded once.
3. **A measured ATS test, not a guessed score.** "52 of 52 facts read back from your PDF and Word file", rather
   than Jobscan-style keyword percentages.
4. **An explainable match score** with the evidence line from your resume for each requirement.
5. **India and global in one product:** CTC in LPA, notice period, Delhi NCR, *and* remote-anywhere.
6. **Privacy:** self-hostable, bring-your-own AI key, encrypted secrets, full audit export.
7. **Legitimacy signals:** scam and prompt-injection checks, repost detection, and your own response rate per company.

## 7. Suggested order

1. **P0 hosting and safety (gaps 1–5):** move to a VPS + managed PostgreSQL + object storage, fix the env/mount
   leak, add monitoring and DPDP/GDPR basics.
2. **Worker split, shared job catalogue, full-text and geo columns (gaps 6–8).**
3. **Salary currencies, quotas, layout-aware PDF parsing (gaps 9–11).**
4. **Employer accounts (section 4), in phases:** organizations and verification → job posting → applicant
   pipeline → opt-in talent search.
