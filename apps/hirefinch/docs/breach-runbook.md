# HireFinch: personal data breach runbook

Use this when personal data may have been seen, copied, changed or lost by someone who should not have it:
a stolen laptop or backup, a leaked key or token, an account taken over, a bug that showed one person's data
to another, a database or resume folder exposed to the internet.

**Not legal advice.** The deadlines below are summarised from the laws as written. Confirm with a lawyer what
applies to you, and keep this page up to date when the rules change.

Commands assume the home deployment (`docker-compose.home.yml`), run from the repository root. On a server
(`docker-compose.prod.yml`), run `hirefinch …` commands with `docker compose --env-file .env -f
apps/hirefinch/docker-compose.yml -f apps/hirefinch/docker-compose.prod.yml exec backend hirefinch …`, and take
the site off the internet by stopping `caddy` in the same way. For another
deployment, run the same `hirefinch` commands inside its API container.

## 0. Start a log, now

Write down in a private file (not in this repository, not in a chat tool), with times in UTC:

- when and how you noticed;
- every step below as you take it, and who took it;
- what you know and what you do not yet know.

The laws below ask you to report "when you became aware", and to keep a record of every breach, including
ones you decide not to report. This log is that record.

Clock: **India's CERT-In expects a report within 6 hours** of noticing a cyber security incident (see 4).

## 1. Contain (first hour)

Pick what matches what happened. Each step is reversible unless it says otherwise.

| Situation | Step |
|---|---|
| Unknown, or the site itself is involved | Take it off the internet: `docker compose -f apps/hirefinch/docker-compose.home.yml --profile tailscale --profile cloudflare --profile cloudflare-named stop tailscale cloudflare cloudflare-named`. The site keeps running locally, so you can still investigate. `make hirefinch-home-up` brings it back. |
| Sessions or accounts may be taken over | Sign everyone out (shows counts first; `--yes` does it; `--api-keys` also revokes browser-extension keys, which people then reconnect): `docker exec hirefinch-home-api-1 hirefinch sign-out-everyone --api-keys`, then again with `--yes`. |
| The administrator account | `docker exec -it hirefinch-home-api-1 hirefinch set-password --email <admin email>`, then turn on two-factor sign-in in Account. |
| `secrets/encryption_key` or a backup with it leaked | Rotate it (section 1a). |
| `HIREFINCH_SECRET_KEY` (workspace `.env`) leaked | Replace it with a new random value of at least 32 characters (`python3 -c "import secrets; print(secrets.token_urlsafe(48))"`) and run `make hirefinch-home-up`. It only signs short-lived Google sign-in state, so nothing else breaks. |
| Tailscale auth key, Cloudflare tunnel token | Revoke it in the Tailscale admin console or the Cloudflare dashboard, then put the new one in `apps/hirefinch/secrets/`. |
| Google sign-in / Gmail app secret | Reset the client secret in Google Cloud Console (APIs and Services, Credentials). Gmail connections then need reconnecting. |
| People's own SMTP passwords, AI keys or Gmail tokens may be exposed | You cannot change these for them: tell them to revoke and replace them (section 4). |

### 1a. Rotate the encryption key

Every saved SMTP password, AI key, Gmail token and two-factor seed is encrypted with it.

1. Make a new key: `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
2. In `apps/hirefinch/secrets/encryption_key`, put the new key **first** and the old one after a comma, on one line:
   `NEWKEY,OLDKEY`. Run `make hirefinch-home-up`.
3. Re-encrypt everything with the new key: `docker exec hirefinch-home-api-1 hirefinch reencrypt-secrets`
   (shows counts), then again with `--yes`.
4. Only when it reports nothing unreadable: remove the old key from the file, save the new key in your password
   manager, and run `make hirefinch-home-up` again.

Rotating protects against the old key from now on. It does not undo exposure: if the key **and** a copy of the
database leaked together, the secrets in that copy are readable, so people must still replace them (step 4).

## 2. Keep the evidence

Before cleaning up anything, keep copies in a private place (mode 600, not on a shared drive):

- a backup: `make hirefinch-home-backup BACKUP_DIR=<private folder>`;
- the logs: `docker logs hirefinch-home-api-1 > <private folder>/api.log 2>&1` (and `-web-1`, `-tailscale-1`);
- the activity log: it is in the database backup (`audit_event` table), and each person's own copy is in their
  "Download my data" zip.

## 3. Work out what happened and who is affected

Answer, and write the answers in the log:

- What data: account details, resumes (these can hold phone numbers, addresses, dates of birth, salary),
  job and application history, emails, saved service secrets?
- Whose data, and how many people? Keep the list of account ids and emails.
- Since when, and is it still happening?
- Is the data encrypted, and was the key exposed too?

Useful read-only checks (they open the database read-only):

```sh
docker exec hirefinch-home-api-1 python -c "
import sqlite3; c = sqlite3.connect('file:/var/lib/hirefinch/data/hirefinch.db?mode=ro', uri=True)
for row in c.execute(\"select created_at, user_id, action, message from audit_event where action like 'account.%' or action like 'admin.%' or action like 'security.%' order by created_at desc limit 200\"): print(row)"
```

Look for sign-ins, password resets, `account.locked`, role or status changes, `account.export` (someone
downloading an account's data) and `admin.*` actions you did not make.

## 4. Tell the people who must be told

Decide with the facts from step 3. When unsure, notify: a late or missing report is the bigger risk.

| Who | When | How |
|---|---|---|
| **CERT-In** (India) | Within **6 hours** of noticing a reportable cyber security incident (CERT-In directions of 28 April 2022). | The incident form on cert-in.org.in, or email incident@cert-in.org.in. |
| **Data Protection Board of India** (DPDP Act 2023, section 8(6); DPDP Rules 2025) | Without delay, then a detailed report within **72 hours** of becoming aware. | As the Board prescribes on its website. Under the Rules' phased start, this duty applies from about May 2027; follow it now anyway. |
| **Each affected person in India** | Without delay. | Email from the privacy contact (below). |
| **EU/UK supervisory authority** (GDPR article 33), if anyone affected is in the EU or UK | Within **72 hours** of becoming aware, unless the breach is unlikely to put anyone at risk. | The authority of the country where they are. |
| **Affected people in the EU/UK** (GDPR article 34) | Without undue delay when the risk to them is high. | Email. |

Failing to tell the Board and the people affected can lead to a penalty of up to ₹200 crore under the DPDP Act.

**What to tell affected people** (plain words, one email each, from the address on the privacy notice):

1. What happened and when, in a sentence or two.
2. What of their data was involved (be specific: "your resume file", "your saved SMTP password").
3. What it could mean for them (phishing using their details, misuse of a key).
4. What you have done (signed everyone out, rotated keys, fixed the bug).
5. What they should do: replace any SMTP password, AI provider key or app password they saved in HireFinch,
   revoke HireFinch's Gmail access in their Google account and reconnect, watch for phishing, change the
   password if they reused it elsewhere.
6. Who to contact with questions: the privacy contact.

## 5. Recover

- Fix the cause, add a test that would have caught it, deploy (`make hirefinch-check`, then
  `make hirefinch-home-up`).
- Bring the site back online.
- Watch the activity log and the logs closely for a few days.

## 6. Afterwards (within two weeks)

- Finish the log: timeline, cause, data and people affected, decisions on notification and why.
- Keep it, and the evidence, for at least as long as the law in your country requires; for DPDP purposes keep the
  logs for at least a year.
- Update this runbook with whatever was missing.

## Who is who

- **Privacy contact**, published on the privacy notice: `HIREFINCH_PRIVACY_CONTACT_EMAIL` (the home deployment
  uses the superadmin's address unless the workspace `.env` sets another).
- **Incident lead**: the superadmin, unless you name someone else here.
