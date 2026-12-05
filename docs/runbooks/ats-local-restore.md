# Runbook: run the HR Guru ATS locally (macOS)

The production ATS ran on AWS EC2 (Nginx, Waitress, Flask, PostgreSQL, Cloudflare DNS at `ats.hrgp.in`). That host was torn down. This runbook brings it back on the Mac with Docker, and makes it reachable for 25 recruiters.

## 0. Before you start: what data do we have?

| Source | Where it might be | Use procedure |
|---|---|---|
| PostgreSQL dump (`pg_dump`) of `hrguru_ats` | EC2 snapshot, S3, a laptop download | **B1** (preferred) |
| EBS volume snapshot of the old EC2 | AWS console → EC2 → Snapshots | Attach, copy `/var/lib/postgresql`, or `pg_dump` it → **B1** |
| Legacy SQLite `ats.db` | `/Users/surindersingh/Coding/ats/ats.db` or an old Windows copy `D:\hrguru-ats` | **B2** (data may be older than production) |
| Uploaded CVs/JDs (`uploads/`) | EC2 snapshot, local copies | Copy into the `ats-uploads` volume (step C) |
| Nothing | — | **B3** fresh, empty ATS |

> Production had ~3,600 candidates and ~400 requirements (knowledge base §9). Check counts after restoring.

## A. One-time setup
1. Install and start Docker Desktop. Settings → Resources: memory ≥ 6 GB.
2. In the repo root, create the root env file and set `ATS_DB_PASSWORD`:

```bash
cp .env.example .env
```

3. Create the ATS env file and set `SECRET_KEY`, `ADMIN_PASSWORD`, and the Google/Gmail values if used:

```bash
cp apps/ats/.env.example apps/ats/.env
```

4. Start the database:

```bash
docker compose up -d ats-db
```

## B. Load data (choose one)

**B1. From a PostgreSQL dump** (start the database first: `docker compose up -d ats-db`)

```bash
docker compose exec -T ats-db pg_restore -U hrguru -d hrguru_ats --no-owner < hrguru_ats.dump
```

(For a plain `.sql` dump use `psql -U hrguru -d hrguru_ats` instead of `pg_restore`.)

**B2. From a legacy SQLite `ats.db`** (the HR Guru case: the file is on the MacBook).
`scripts/restore_from_sqlite.sh` works on a **copy** of the file, so the original is never changed. It:
- upgrades the copy to the current ATS schema;
- migrates every table into the empty PostgreSQL database;
- prints row counts and the newest record dates.

It refuses to run if the database already has ATS tables. It runs **inside the ATS container**, so it needs no Python on the Mac and no host port.

1. Back up the original file first:

```bash
cp /Users/surindersingh/Coding/ats/ats.db ~/ats-backup-$(date +%Y%m%d).db
```

2. Build the ATS image:

```bash
docker compose build ats
```

3. Run the restore. This also starts `ats-db`; the file is mounted read-only:

```bash
docker compose run --rm -v /Users/surindersingh/Coding/ats/ats.db:/restore/ats.db:ro ats scripts/restore_from_sqlite.sh /restore/ats.db
```

4. Check the printed counts against the last known production figures (about 3,600 candidates and 400 requirements). Also check the **newest created_at** dates: production moved from SQLite to PostgreSQL around May–June 2026, so anything entered after that move is not in `ats.db`. Record the result in TS-EA-04.

Existing users and passwords come across with the data, so recruiters log in as before.

**B3. Fresh, empty ATS.** This refuses to run if tables already exist:

```bash
docker compose run --rm -e PYTHON=python ats scripts/bootstrap_empty_postgres.sh
```

## C. Restore uploaded files (if you have them)

```bash
docker compose run --rm -v /path/to/old/uploads:/restore:ro ats sh -c 'cp -a /restore/. /app/uploads/'
```

## D. Start and verify

```bash
docker compose up -d ats ats-worker
```

`ats-worker` processes bulk uploads in the background (TS-EA-12). Without it, bulk uploads wait in the queue: the page keeps showing "Reading the spreadsheet and CVs...". Check it with:

```bash
docker compose logs --tail 20 ats-worker
```

You should see `upload worker: started`. A worker restart does not lose or duplicate rows: an interrupted upload resumes where it stopped after 10 minutes without progress.

```bash
curl -s http://localhost:5001/healthz
```

Then log in at http://localhost:5001 as `admin` and check the candidate and requirement counts.

## D2. Logins

**Password login (works immediately).** Accounts and passwords come from the restored data. To see them, or to reset a password (it is asked for with a hidden prompt):

```bash
docker compose run --rm ats python scripts/manage_users.py list
```

```bash
docker compose run --rm ats python scripts/manage_users.py set-password admin
```

**Google login.** On first Google sign-in, the ATS creates an account automatically for any team member whose email is in Team Members. That is why the restore has only a few accounts. To enable it:

1. In Google Cloud Console → APIs & Services → Credentials, open the existing **OAuth 2.0 Client ID** used for `ats.hrgp.in`, or create one of type *Web application*. This is free.
2. Under **Authorised redirect URIs**, add both:
   - `http://localhost:5001/login/callback` (local use)
   - `https://ats.hrgp.in/login/callback` (recruiters, after section E)
3. Put the client ID and secret into `apps/ats/.env` (`GOOGLE_CLIENT_ID=`, `GOOGLE_CLIENT_SECRET=`).
4. Recreate the container so it reads the new values:

```bash
docker compose up -d --force-recreate ats
```

Until this is done, the Google button shows *"Google login is not configured"* instead of Google's error page.

## E. Make it reachable for recruiters: Cloudflare Tunnel (free, no open ports)

The tunnel container makes an **outbound** connection to Cloudflare. Cloudflare serves `https://ats.hrgp.in` (with a certificate) and forwards requests to the `ats` container. No router port forwarding and no public IP are needed.

**E1. Free up the hostname.** In the Cloudflare dashboard, go to `hrgp.in` → DNS → Records. Delete the old **A** record for `ats` that points to the torn-down EC2 IP. If there is an old `hireflow` tunnel CNAME you no longer use, delete it too.

**E2. Create the tunnel.** In Zero Trust (free plan), go to Networks → Tunnels → **Create a tunnel** → type **Cloudflared**, named `hrguru-ats`. On the install screen, choose *Docker* and copy only the **token**: the long string after `--token`.

**E3. Add the public hostname.** In the same wizard (Public Hostname tab):
- Subdomain `ats`, domain `hrgp.in`, path empty
- Service type `HTTP`, URL `ats:5001` (the container name on the compose network, not localhost)

**E4. Give the token to compose.** In the root `.env` add `CLOUDFLARE_TUNNEL_TOKEN=<token>`. It is git-ignored; never commit it.

**E5. Point the ATS at its public URL.** In `apps/ats/.env` set:
- `PUBLIC_BASE_URL=https://ats.hrgp.in`
- `PREFERRED_URL_SCHEME=https`
- `GOOGLE_REDIRECT_URI=https://ats.hrgp.in/login/callback`

Make sure that redirect URI is in the Google OAuth client's list. Then recreate the ATS:

```bash
docker compose up -d --force-recreate ats
```

**E6. Start the tunnel:**

```bash
docker compose --profile live up -d tunnel
```

```bash
docker compose logs --tail 20 tunnel
```

Look for `Registered tunnel connection` (normally 4 lines). The tunnel then shows **Healthy** in the dashboard.

**E7. Verify** from a phone on mobile data (not office Wi-Fi):
- `https://ats.hrgp.in/healthz` returns `"ok":true`.
- Google login and password login work.

**E8. Recommended hardening (free for up to 50 users): Cloudflare Access.** The ATS is a legacy app with known weaknesses (R-15), and the tunnel makes it reachable from the whole internet. In Zero Trust → Access → Applications, add a *Self-hosted* app for `ats.hrgp.in` with a policy that allows only HR Guru emails (Google or one-time PIN). Recruiters then pass a Cloudflare login before the ATS login. If external client users also use the ATS, add their emails or domains to the policy.

**E9. Keep the Mac serving during working hours:**
- Docker Desktop → Settings → General → *Start Docker Desktop when you sign in*.
- System Settings → Battery/Energy → *Prevent automatic sleeping when the display is off* (on power adapter).
- All ATS containers use `restart: unless-stopped`, so they come back after a reboot once Docker starts.

## F. Backups (do not skip: the last outage lost the host)

Scripts are in `ops/backup/`:
- **`backup_ats.sh`** writes three files to `BACKUP_DIR`, then optionally copies them to `OFFSITE_DIR` and deletes copies older than `KEEP_DAYS`:
  - `pg_dump` of the database (compressed);
  - an archive of the uploaded CVs and JDs;
  - SHA-256 checksums.

  If the database dump is empty or the off-Mac folder is missing, it fails loudly and shows a macOS notification.
- **`restore_drill.sh`** restores the newest backup into a **scratch** database, compares row counts with the live database, and drops the scratch copy. The live database is only read.
- **`install_schedule.sh`** installs a launchd job that runs the backup every day at 21:00. If the Mac is asleep then, the job runs when it wakes.

**Setup (once):**
1. Create a settings file and set `OFFSITE_DIR` to a folder that is **not only on this Mac**: a Google Drive or iCloud Drive folder that syncs to the cloud, or an external disk.

```bash
cp ops/backup/backup.env.example ops/backup/backup.env
```

2. Run a backup now and check the result:

```bash
ops/backup/backup_ats.sh
```

3. Prove that the backup restores:

```bash
ops/backup/restore_drill.sh
```

4. Schedule it nightly:

```bash
ops/backup/install_schedule.sh
```

5. **macOS permission for cloud folders.** A scheduled (background) job cannot open Google Drive, iCloud or OneDrive folders until you allow it. Go to System Settings → Privacy & Security → **Full Disk Access** → **+** → Cmd+Shift+G → `/bin/bash`, and turn it on. Without this the scheduled run fails with *"macOS blocked access …"*, even though running the script by hand works.

6. Test the scheduled run once:

```bash
launchctl kickstart gui/$(id -u)/in.hrgp.ats-backup && sleep 30 && tail -n 10 ~/Library/Logs/hrguru-ats-backup.log
```

**Current setup (2026-11-28):** the off-Mac copy goes to Google Drive `My Drive/HRGuruBackups`. First backup and restore drill passed (9,988 candidates, 1,685 requirements). The scheduled run is verified.

**Monthly:** run `restore_drill.sh` and note the result in Jira (TS-14).

To restore for real after a disaster, use procedure **B1** with the newest `hrguru_ats-*.dump`, then procedure **C** with the matching `uploads-*.tgz` (extract it first).

## H. Down alerts (TS-EA-09)

Monitoring must run **outside the Mac**: if the Mac sleeps, loses power or loses internet, nothing on it can send an alert. Two free layers:

**H1. Uptime monitor on `/healthz` (catches everything: Mac off, Docker stopped, ATS crashed, database down, tunnel down, internet down).**
1. Create a free account at **UptimeRobot** (uptimerobot.com; the free plan has 50 monitors and 5-minute checks). Better Stack's free plan works the same way.
2. Add a monitor:
   - Type **HTTP(s) – Keyword**
   - URL `https://ats.hrgp.in/healthz`
   - Keyword `"ok":true`, alert when the keyword **does not exist**
   - Interval 5 minutes
   - `/healthz` returns HTTP 503 and `"ok": false` when the database is unreachable, so this catches database failures too.
3. Alert contacts: your email, plus the **UptimeRobot mobile app** for push notifications. Add the Delivery Lead too, if they should know.
4. Optional: create a free **status page** from the monitor and share it with recruiters ("Is the ATS down, or is it just me?").

**H2. Cloudflare tunnel alert (says *why*: the tunnel lost its connection).**
In Zero Trust → **Notifications** → *Add* → **Tunnel health alert** (or *Tunnel creation/deletion* plus *health*), for tunnel `hrguru-ats`, delivered to your email.

**If you add Cloudflare Access (E8):** the monitor cannot log in, so it would see the Access login page and report "down". Add a second Access application for `ats.hrgp.in/healthz` with a **Bypass** policy for *Everyone*. That path only returns `{"ok": true, ...}` with no data.

**When an alert fires:** check, in order:
1. Is the Mac awake and online?
2. Is Docker Desktop running?
3. `docker compose ps`
4. `docker compose logs --tail 50 ats ats-worker tunnel`
5. `docker compose --profile live up -d`

## I. Scheduled WhatsApp reports (TS-EA-14)

On EC2, six systemd timers sent the team reminders and submission reports. On the Mac they run in two Docker services under the `reports` profile:
- **`whatsapp-relay`:** WhatsApp Web in headless Chromium, logged in with a QR scan.
- **`ats-scheduler`:** runs each report at its old time (IST).

| Time (IST) | Days | Report |
|---|---|---|
| 10:00 / 14:30 / 18:00 | Mon–Sat | Team reminders: morning, afternoon, evening |
| 16:00 | Mon–Sat | Recruiters with no submission yet |
| 19:00 | Mon–Sat | Daily submission report |
| 19:10 | Sat | Weekly submission report |

**I1. One-time setup**

1. Put a long random token in the root `.env`, as `WHATSAPP_RELAY_TOKEN=<token>`. Generate one with:

```bash
openssl rand -hex 24
```

2. Start the relay:

```bash
docker compose --profile reports up -d --build whatsapp-relay
```

3. Save the login QR as an image and open it. Run this from the repository folder, after `export WHATSAPP_RELAY_TOKEN=<token>`:

```bash
curl -s -H "Authorization: Bearer $WHATSAPP_RELAY_TOKEN" http://localhost:8090/qr | python3 -c "import sys,json,base64; d=json.load(sys.stdin); open('/tmp/wa-qr.png','wb').write(base64.b64decode(d['qr_data_url'].split(',')[1])); print('saved /tmp/wa-qr.png')" && open /tmp/wa-qr.png
```

4. On the phone whose WhatsApp account sends the reports, open **WhatsApp → Settings → Linked devices → Link a device** and scan the QR. The QR expires within a minute or so; if it does, run step 3 again.
5. Find the group the reports go to and copy its `id` (it ends in `@g.us`):

```bash
curl -s -H "Authorization: Bearer $WHATSAPP_RELAY_TOKEN" http://localhost:8090/groups | python3 -m json.tool
```

6. Put it in the root `.env` as `WHATSAPP_GROUP_ID=<id>`.

**I2. Test, then start the schedule**

Preview a message without sending it:

```bash
docker compose --profile reports run --rm ats-scheduler python report_scheduler.py --run-now daily-submission-report --dry-run
```

Send one real message to the group:

```bash
docker compose --profile reports run --rm ats-scheduler python report_scheduler.py --run-now team-morning-reminder
```

Start the schedule:

```bash
docker compose --profile reports up -d --build ats-scheduler
```

See the schedule and the next run of each report:

```bash
docker compose --profile reports exec ats-scheduler python report_scheduler.py --list
```

**I3. Day to day**
- **Logs:** each run writes `ok` or `FAILED` with the script's last lines. Check them with:

```bash
docker compose logs --tail 50 ats-scheduler
```

- **A failed report** is logged and not retried that day, so nobody gets duplicate messages. It never affects the ATS.
- **If the Mac was asleep:** a report is still sent if the Mac wakes within 60 minutes of its time. Later than that, it's logged as `MISSED` and skipped.
- **The WhatsApp login** is kept in the `whatsapp-session` volume. If WhatsApp logs the device out, repeat I1 steps 3–4.
- **Risk R-17:** the relay uses an unofficial WhatsApp Web library, so keep volumes low and send only to the team group.

## J. TalentScout ATS connector (TS-EA-08)
TalentScout reads candidates and requirements from the ATS database through a **read-only** role and copies them into its own MongoDB every 5 minutes. It never writes to the ATS.

**J1. One-time setup**
1. Add a long random value to the root `.env` (never commit it, never paste it in chat):
   ```bash
   ops/dev/env_add.sh TALENTSCOUT_READER_PASSWORD --random 24
   ```
2. Create the role (safe to run again; it resets the password and the grants):
   ```bash
   set -a; . ./.env; set +a
   ```
   ```bash
   docker compose exec -T -e TALENTSCOUT_READER_PASSWORD ats-db psql -v ON_ERROR_STOP=1 -U hrguru -d hrguru_ats < apps/ats/deploy/sql/talentscout_reader.sql
   ```
3. Start MongoDB and the connector:
   ```bash
   docker compose --profile connector up -d --build mongo ats-connector
   ```

**J1a. After an update that changes the reader's grants** (for example TS-E7-09, which lets it read the team's id, name and role, never emails or phones): run step 2 again. It is safe to repeat. Until then the connector logs `team_members: skipped` and audits name sourcers by id ("Team member 12").

**J2. Check it**
```bash
docker compose logs --tail 5 ats-connector
```
Each run logs one line of counts only (`atsRows`, `created`, `updated`, `deleted`, `missingColumns`, `seconds`), never names or contact details. The first run copies everything; later runs only what changed. On the live ATS (2026-11-29) the first run copied 1,686 requirements and 9,989 candidates in 9.9 s.

After each sync the connector also parses new CVs (TS-E2-07) and logs one `cv-parse` line with counts: `parsed`, `needs_review` (with reasons such as `no_text` for scanned PDFs, or `unsupported_format:.doc`), `not_available` (no CV file, as for most CVs uploaded before the EC2 loss), and `remaining` (parsed in later cycles, 200 per cycle). No CV text is logged or sent to any model.

`docker compose ps ats-connector` shows **healthy** when a sync succeeded in the last 15 minutes, and **unhealthy** after three missed or failed runs (database down, password changed, mass delete refused): check the log.

**J3. If a run is refused with `MassDeleteRefused`**
The connector refuses a run that would delete more than half of TalentScout's copy (at least 20 records): that usually means it is pointed at a wrong or freshly restored database. Check the ATS first. If the deletes are real, accept them once:
```bash
docker compose run --rm ats-connector python -m app.connector.sync --once --allow-mass-delete
```
## K. TalentScout logins (TS-E1-02)
TalentScout has its own logins (separate from the ATS). Roles: `recruiter`, `delivery_lead`, `admin`.

1. Add a signing key to the root `.env` (once; changing it signs everyone out):
   ```bash
   ops/dev/env_add.sh JWT_SECRET --random 32
   ```
2. Start MongoDB and the API:
   ```bash
   docker compose up -d --build mongo api
   ```
3. Create the first admin. The password is read from the environment, so type it at the prompt rather than on the command line (zsh, the macOS default shell; check with `echo ${#ADMIN_PASSWORD}` that it is 12 or more):
   ```bash
   read -rs "ADMIN_PASSWORD?Admin password (12+ chars): " && echo && export ADMIN_PASSWORD
   ```
   ```bash
   docker compose exec -e ADMIN_EMAIL=you@hrgp.in -e ADMIN_PASSWORD api node apps/api/dist/cli/create-admin.js
   ```
   Running it again for the same email resets that admin's password and signs them out everywhere.
4. **Recruiters and delivery leads.** A recruiter needs their ATS team member id (it decides which requirements and submissions are theirs). A delivery lead needs the exact ATS client names they cover. List both (read-only; names and roles only, no emails or phones):
   ```bash
   ops/dev/ats_team_list.sh
   ```
5. Create each person. Type their first password at the prompt (12+ characters) and give it to them in person or by phone; they can change it later:
   ```bash
   read -rs "USER_PASSWORD?First password for the new user (12+ chars): " && echo && export USER_PASSWORD
   ```
   A recruiter (replace the email and the id from step 4):
   ```bash
   docker compose exec -e USER_EMAIL=name@hrgp.in -e USER_ROLE=recruiter -e USER_TEAM_MEMBER_ID=12 -e USER_PASSWORD api node apps/api/dist/cli/create-user.js
   ```
   A delivery lead (client names from step 4, separated by semicolons):
   ```bash
   docker compose exec -e USER_EMAIL=lead@hrgp.in -e USER_ROLE=delivery_lead -e "USER_CLIENTS=Client A;Client B" -e USER_PASSWORD api node apps/api/dist/cli/create-user.js
   ```
   It prints `recruiter created` or `delivery_lead created`. Running it again for the same email updates the role, scope and password and signs that person out. Then `unset USER_PASSWORD`.
6. **Or on screen (TS-E1-11):** sign in as an admin, open **Users**, then **Add user**: pick the role, the ATS team member (recruiter) or the clients (delivery lead), and a first password. **Edit** changes the role, scope or password; **Disable** signs the person out at once. The team list appears after runbook J1a.

## L. Run the ATS from the scanned GHCR images (TS-EA-16)
Every merge to `main` builds the ATS image, scans it (Trivy, critical = stop) and pushes it to GHCR as `ghcr.io/a54000/talentscout-ats:<commit>`. Running that exact image means what is live is what passed the security gate, and the Mac no longer builds from source.

**L1. One-time: let Docker on the Mac read GHCR** (the repository and its images are private)
1. GitHub → Settings → Developer settings → Personal access tokens → **Tokens (classic)** → Generate new token (classic), with only the **`read:packages`** scope and a 90-day expiry (GHCR does not accept fine-grained tokens). Keep it in your password manager. Never paste it in chat, Jira or a file in the repo.
2. Log in once. Docker keeps it in the macOS keychain:
   ```bash
   docker login ghcr.io -u a54000
   ```
   Paste the token at the password prompt.

**L2. Deploy a commit (TS-EA-17: backup, health checks, automatic rollback)**
```bash
git pull
```
Staging first (section R): the live deploy is refused until the same image has passed there.
```bash
ops/deploy/deploy_ats.sh --staging <commit>
```
```bash
ops/deploy/deploy_ats.sh <commit>
```
In an emergency only, `ops/deploy/deploy_ats.sh --skip-staging "<reason>" <commit>` goes live without staging; the reason is logged.
Use `main` for the newest image (wait until the `cd` run for that merge has finished in GitHub Actions). The script:
1. pulls the commit's image and checks it was built from that commit (a missing or wrong image is refused before anything else);
2. takes a backup (section F); **if the backup fails it stops and changes nothing**;
3. switches `ats` and `ats-worker` (and `ats-scheduler` if running) to the new image, pinned by digest, without building;
4. checks `/healthz`, the login page, and that `ats` and `ats-worker` stay up for 30 s without restarting;
5. **if any check fails, switches back to the previous image automatically**, verifies it, and tells you why (also as a macOS notification);
6. appends one line to `~/HRGuruBackups/deploys.log`: time, commit, result (`deployed`, `rolled_back`, `not_deployed`, `backup_failed`, `rollback_failed`, `staging_passed`, `staging_failed`), backup file, previous and new image, reason.

Exit code 0 = deployed; 1 = not deployed or rolled back (the ATS runs the previous version); 3 = **rollback failed: act now** (`docker compose logs --tail 100 ats`, then restore from the backup named in the log, section F).

Schema changes: the ATS only adds columns and indexes at start-up, so the previous image runs on the newer schema and a rollback needs no restore.

`ops/deploy/use_ghcr_image.sh <commit>` (switch only, no backup or rollback) still works for emergencies.

Images are published for **linux/amd64 and linux/arm64** under one tag; the M2 Mac pulls the arm64 image and runs it natively (before this fix the images were amd64-only and ran under emulation, with a "platform does not match" warning).

**L3. Check what is running** (any time)
```bash
ops/deploy/use_ghcr_image.sh --check
```
Or open `https://ats.hrgp.in/healthz`: `version.commit` and `version.image` show the commit and the digest.

**L4. Go back to an earlier version:** run L2 with the earlier commit (the deploy log lists them).

**L5. Fallback when GHCR is unreachable** (GitHub down, token expired, no internet for the pull)
1. Remove the `ATS_IMAGE=` line from `.env` (Compose then builds from source as before).
2. Build and start:
   ```bash
   docker compose up -d --build ats ats-worker
   ```
3. `/healthz` now shows `"commit":"source","image":"local-build"`, so it is clear the running code was not scanned by CD. Return to L2 when GHCR is back.

## M. TalentScout MongoDB login and the audit trail (TS-E1-06)
TalentScout's MongoDB now requires a login. Two users:
- **`talentscout_root`**: only creates roles (the one-shot `mongo-setup` service).
- **`talentscout_app`**: used by the connector, API and agents. It can read and write TalentScout data, but on the audit trail (`talentscout_audit.audit_events`) it can **only add and read**. MongoDB refuses edits and deletes.

All TalentScout ports, and the ATS's port 5001, now listen only on this Mac (`127.0.0.1`). Recruiters are unaffected: they use the Cloudflare tunnel.

**M1. One-time switch-over** (about 2 minutes; the ATS keeps running)
1. Add two different random passwords to the root `.env`. Never commit them or paste them in chat:
   ```bash
   ops/dev/env_add.sh MONGO_ROOT_PASSWORD --random 24 && ops/dev/env_add.sh MONGO_APP_PASSWORD --random 24
   ```
2. Start the new MongoDB (a fresh volume, `mongo-data-auth`), create the users, and restart the connector:
   ```bash
   docker compose --profile connector up -d --build mongo mongo-setup ats-connector
   ```
   ```bash
   docker compose logs mongo-setup
   ```
   It should print `mongo-setup: role created, user created`.
3. Apply the port change to the ATS (same image, no rebuild):
   ```bash
   docker compose up -d --no-build ats ats-worker
   ```
4. Check that the connector re-synced into the new database (about 10 s for the first sync):
   ```bash
   docker compose logs --tail 2 ats-connector
   ```

If MongoDB exits with `error writing key file: permission denied`, the compose file is older than this fix: `git pull` and run step 2 again.

The old MongoDB volume (`talentscout_mongo-data`) is no longer used. Its data was a copy synced from the ATS, plus any TalentScout logins you created (create those again: section K). Once the connector shows `"ok": true`, you can delete the old volume:
```bash
docker volume rm talentscout_mongo-data
```

**M2. Look at the audit trail of an analysis.** The requirement detail shows a `runId`. Each analysis writes `model_call` events (route, model, tokens, latency, prompt version) and an `outcome` event. Events never contain JD, CV or reply text. If the audit trail can't be written, the analysis is refused (503) rather than run unrecorded.

**M3. Search indexes on CV chunks (TS-E2-03).** `mongo-setup` also creates the two Atlas Search indexes on `resume_chunks`: `vector_index` (meaning search on the 768-number embeddings) and `text_index` (exact words such as "EKS"). After pulling a change, re-run it; running it again changes nothing:
```bash
docker compose up -d --build mongo-setup
```
```bash
docker compose logs mongo-setup
```
It should end with `search indexes: vector_index created, text_index created` the first time, then `unchanged`. To check they are ready (`READY true`):
```bash
docker compose exec mongo mongosh -u talentscout_root -p "$(grep ^MONGO_ROOT_PASSWORD .env | cut -d= -f2)" --quiet --eval 'db.getSiblingDB("talentscout").resume_chunks.getSearchIndexes().forEach(i => print(i.name, i.status, i.queryable))'
```

**M4. CV search: chunks and embeddings (TS-E2-02).** The connector now turns each parsed CV into masked chunks and embeds them with `nomic-embed-text` on this Mac (Ollama must be running; nothing goes to the cloud). Up to 100 candidates per 5-minute cycle, so a full first pass of about 10,000 candidates takes several hours; leave it running.
```bash
docker compose --profile connector up -d --build ats-connector
```
```bash
docker compose logs --tail 20 ats-connector | grep cv-embed
```
You should see `cv-embed {"pending": …, "candidates": …, "embedded": …}`; `pending` falls each cycle. `cv-embed skipped: Ollama not reachable` means `ollama serve` is not running: start the Ollama app and it continues next cycle. To pause embedding (for example during a busy day), set `AGENTS_CONNECTOR_EMBED_LIMIT: "0"` in `docker-compose.yml` and run the first command again.

**M5. MongoDB exits with code 2 after being recreated ("RSGhost", "No primary exists").** The MongoDB image names its replica set after the container's hostname the first time it starts, and stores that name in the data volume. Before the fixed `hostname` in `docker-compose.yml`, every new container got a random hostname, so a recreated container no longer recognised its own data. The data is intact. One-time fix for a volume created before then:
1. Find the original hostname (12 letters and digits) in the failed container's log:
   ```bash
   docker compose logs mongo | grep -o 'Could not find address for [a-f0-9]*' | head -1 | awk '{print $NF}'
   ```
2. Keep it in `.env` (replace `<name>` with the value from step 1):
   ```bash
   ops/dev/env_add.sh MONGO_HOSTNAME <name>
   ```
3. Start again; MongoDB keeps that hostname from now on, however often it is recreated:
   ```bash
   docker compose up -d --build --wait web
   ```
   ```bash
   docker compose --profile connector up -d ats-connector
   ```

**M6. Submission audit (TS-E7-04).** After every sync, the connector audits new or changed submissions (candidates linked to a requirement) with rules only; no model, nothing written to the ATS. Results are in TalentScout's `submission_audits` collection. The log shows counts only:
```bash
docker compose logs --tail 20 ats-connector | grep " audit "
```
For example `audit {"submissions": …, "audited": …, "unchanged": …, "statuses": {"invalid_no_cv": …, "clean": …}}`. The first run audits the whole backlog (up to 2,000 per cycle); later cycles only what changed. Settings (in `docker-compose.yml`, connector `environment`): `AUDIT_REVIEW_BELOW` (default 60), `AUDIT_LIVE_FROM` (default 2026-12-01: submissions before it are history, not in the queue or scorecards), `AGENTS_CONNECTOR_AUDIT_LIMIT` (0 turns it off). Results are on the **Review queue** and **Scorecard** tabs of TalentScout (http://localhost:8080; TS-E7-05): leads see their clients' submissions, the evidence for each flag and accept or override it with a reason; recruiters see only their own. Since TS-E7-01, parsed CVs also get the detail-accuracy check on the local model (`llama3.1:8b`, Ollama must run), at most `AGENTS_CONNECTOR_AUDIT_LLM_LIMIT` (default 20) per cycle; the log line then has `"detail": …` and, if Ollama is not running, `"modelDown": true` (rules-only results are kept and completed later).

## N. Synthetic data in a development ATS database (TS-E2-01)
2,000 fictional candidates for development and demos: the UC-001 "AWS Cloud Architect" funnel (500 → 80 → 25 → 12 → 2, plus candidates a replan finds) and 55 labelled audit submissions for UC-002. Everything is fictional (`@example.com`, phones `9000…`, invented companies).

**It never touches the live ATS:** the generator writes only to a database whose name ends in `_dev`, and refuses if that database holds any real candidate.

1. Create an empty development database and the ATS tables in it (next to the live one, in the same PostgreSQL; the live database is not read or changed):
   ```bash
   docker compose exec ats-db createdb -U hrguru hrguru_ats_dev
   ```
   ```bash
   set -a; . ./.env; set +a; docker compose exec -e DATABASE_URL="postgresql://hrguru:${ATS_DB_PASSWORD}@ats-db:5432/hrguru_ats_dev" ats scripts/bootstrap_empty_postgres.sh
   ```
2. Generate and load (seed 42; the same seed always gives the same data). CVs go to `./synthetic-out/cvs` (git-ignored):
   ```bash
   docker compose --profile connector run --rm --no-deps -v "$PWD/services/agents:/app" -v "$PWD/synthetic-out:/out" --entrypoint python ats-connector -m app.synthetic.generate --seed 42 --out /out --ats-db "postgresql://hrguru:${ATS_DB_PASSWORD}@ats-db:5432/hrguru_ats_dev"
   ```
   It prints `UC-001 first search: 500 -> 80 -> 25 -> 12 -> 2 …`. To reload after a change, add `--reset` (it replaces only earlier synthetic rows).

Labels with the expected audit results are in `synthetic-out/labels/audit.json`; the UC-001 funnel per strategy in `synthetic-out/labels/uc001.json`.

**Adding settings to `.env`.** Always use `ops/dev/env_add.sh NAME VALUE` (or `NAME --random BYTES` for a secret): it starts on a new line, refuses a name that is already set, and never prints the value. Never `echo … >> .env`: on 2026-12-01 a line appended to a file without a final newline was glued onto the tunnel token and took https://ats.hrgp.in offline (RAID I-04). `ops/dev/stack_check.sh` now checks `.env` first (names only): glued lines, names set twice, a missing final newline and an unreadable tunnel token.

## O. TalentScout local stack in one command (TS-E0-05)
Needs Docker Desktop, the Ollama app running with `llama3.1:8b` and `nomic-embed-text` pulled, and the MongoDB passwords in `.env` (section M1).
```bash
docker compose up -d --build --wait web
```
This starts MongoDB → `mongo-setup` (users and search indexes) → Redis → agents → API → web, each waiting until the previous one is healthy; `--wait` returns when all are healthy. The ATS and the connector are separate (sections D, J) and are not restarted by this. Then:
```bash
ops/dev/stack_check.sh
```
It prints each service's health, whether the agents service reaches Ollama on this Mac with both models and MongoDB (`/ready`), and whether the web app reaches the API. The last line is `Stack OK` or `Stack NOT OK`. Open TalentScout at http://localhost:8080.

| `stack_check.sh` says | Fix |
|---|---|
| `ready NOT ready … "ollama": {"ok": false, "error": "ConnectError"}` | Start the Ollama app |
| `"models": {"nomic-embed-text": false}` | `ollama pull nomic-embed-text` |
| `"mongo": {"ok": false}` | `docker compose logs mongo mongo-setup`; passwords in `.env` (section M1) |
| a service `unhealthy` or `not running` | `docker compose logs --tail 50 <service>` |

## P. Erase a candidate on request (DPDP, TS-E5-10)
The full procedure (identity check, the ATS deletion, confirming to the person) is in `docs/01-business/dpdp-pack.md`, section 5. This is step 2, erasing TalentScout's copy. It needs an admin login; the password must have been entered in the last 10 minutes, which these commands do. In zsh on the Mac:

1. Sign in as an admin (the password is read at a prompt and never appears on a command line):
   ```bash
   export ADMIN_EMAIL=you@hrgp.in; read -rs "ADMIN_PASSWORD?Admin password: " && echo && export ADMIN_PASSWORD
   ```
   ```bash
   TOKEN=$(python3 -c 'import json,os; print(json.dumps({"email": os.environ["ADMIN_EMAIL"], "password": os.environ["ADMIN_PASSWORD"]}))' | curl -s -H 'Content-Type: application/json' --data @- http://localhost:8080/api/v1/auth/login | python3 -c 'import sys,json; print(json.load(sys.stdin)["accessToken"])'); unset ADMIN_PASSWORD
   ```
2. Erase the candidate by their ATS candidate id (replace `1234`):
   ```bash
   curl -s -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"candidateId": 1234}' http://localhost:8080/api/v1/admin/erasures
   ```
   The answer lists what was deleted (counts only). From now on the connector will not copy this candidate again, even if the ATS record still exists; delete it in the ATS too (step 3 of the procedure).

Retention needs nothing from you: the connector erases TalentScout's copy 12 months after a candidate's last ATS activity (`AGENTS_RETENTION_DAYS`) and logs `retention purged N candidate(s)`.

## Q. The verification mailbox (TS-E8-04)
Verification emails go out from one mailbox HR Guru chooses (for example a Google Workspace or Microsoft 365 account used only for this), sent by the `mcp-tools` container over SMTP with TLS. Until it is set, approved batches wait and nothing is sent.

1. In the mailbox's settings, create an **app password** (with two-step verification on). Note the SMTP host and port (Google: `smtp.gmail.com`, 587; Microsoft 365: `smtp.office365.com`, 587).
2. Add the settings to the root `.env` (the password is generated elsewhere, so paste it at the prompt `env_add.sh` gives; never in chat):
   ```bash
   ops/dev/env_add.sh AGENTS_SMTP_HOST smtp.gmail.com
   ```
   ```bash
   ops/dev/env_add.sh AGENTS_SMTP_USER verify@yourdomain
   ```
   ```bash
   ops/dev/env_add.sh AGENTS_MAIL_FROM verify@yourdomain
   ```
   ```bash
   ops/dev/env_add.sh AGENTS_SMTP_PASSWORD
   ```
   Replies are read from the same mailbox over IMAP (TS-E8-05; Google: `imap.gmail.com`, Microsoft 365: `outlook.office365.com`; IMAP must be enabled in the mailbox settings):
   ```bash
   ops/dev/env_add.sh AGENTS_IMAP_HOST imap.gmail.com
   ```
3. Restart the tool server and the agents service (which sends opt-out confirmations): `docker compose up -d mcp-tools agents`.
4. Check with one approved batch of synthetic test records only, sent to your own address first.

Limits: 30 emails an hour and 150 a day (`AGENTS_MAIL_PER_HOUR`, `AGENTS_MAIL_PER_DAY`); the rest wait and go in the next rounds (every 5 minutes).

Replies: every 5 minutes the agents service reads unread mail in the mailbox's INBOX, links each reply or bounce to its verification message and marks it read. Mail it cannot link (not a reply to a verification email) is marked read and **starred**, and nothing of it is stored: look at starred mail now and then. Do not move or delete unread mail before it has been read. The log shows counts only (`verification inbox: {'reply': 2, 'bounce': 1}`).

### Q1. The unsubscribe link (TS-E8-09, optional)
Without it, candidates opt out by replying STOP (every email says so, and mail clients show an Unsubscribe button that writes that reply). To add a link as well:

1. Publish **only** the path `/api/v1/unsubscribe` of the TalentScout API on a public https hostname (for example a Cloudflare Tunnel public hostname `talentscout.hrgp.in` with a path rule `^/api/v1/unsubscribe`, service `http://api:4000`). Nothing else of TalentScout should be public.
2. Add the settings (the secret is random and never shown):
   ```bash
   ops/dev/env_add.sh AGENTS_UNSUBSCRIBE_BASE_URL https://talentscout.hrgp.in/api/v1/unsubscribe
   ```
   ```bash
   ops/dev/env_add.sh AGENTS_UNSUBSCRIBE_SECRET --random 32
   ```
3. Restart: `docker compose up -d agents mcp-tools`. Batches drafted from then on carry the link.
4. Opt-outs are in MongoDB `opt_outs` as hashes only. To check whether an address is opted out, hash it locally (`printf %s "person@example.com" | tr A-Z a-z | shasum -a 256`) and look up that `_id`.

## R. Staging copy of the ATS (TS-EA-18)
A second ATS on this Mac for trying a release before recruiters see it. It has its own database and uploads, runs on **http://127.0.0.1:5002** (this Mac only; never behind the tunnel), and does not read `apps/ats/.env`, so it never sends e-mail or WhatsApp. Its data is last night's backup with **names, e-mails and phones masked**; CV and JD files are not copied.

**R1. One-time: three settings** (hidden prompts; never paste them in chat)
```bash
ops/dev/env_add.sh ATS_STAGING_SECRET_KEY --random 32
```
```bash
ops/dev/env_add.sh ATS_STAGING_ADMIN_PASSWORD
```
```bash
ops/dev/env_add.sh ATS_STAGING_DB_PASSWORD --random 24
```

**R2. Load (or refresh) staging from the newest backup**
```bash
ops/staging/restore_staging.sh
```
It restores into a scratch database, masks it (`ops/staging/mask.sql`), and only swaps it in if the mask check passes: no e-mail address or phone number left anywhere, every name, e-mail and phone column masked. If anything fails, the scratch copy is dropped and staging keeps what it had. Then log in at http://127.0.0.1:5002 as `staging_admin` with the password from R1. Every other user's password is disabled in staging.

What the mask does:
- names become `Person 3FA2C1`, e-mails `u…@example.invalid`, phones `+91 9…`; the same input always gives the same output, so duplicates and recruiter links still match;
- e-mails and phones inside free text become `[email]` / `[phone]`, and a candidate's own name in their remarks and CV summary becomes `[name]`;
- logs, caches, password-reset tokens and stored API keys are deleted.

Known limit: a person's name typed into free text elsewhere (for example a submission note naming a candidate) is not detected. Staging stays on this Mac for that reason.

**R3. Try a release on staging, then live** (section L2)
```bash
ops/deploy/deploy_ats.sh --staging <commit>
```
It passes when `/healthz`, the login page and 30 s of stability pass on staging; the result is in `~/HRGuruBackups/deploys.log` (`staging_passed` / `staging_failed`). Then `ops/deploy/deploy_ats.sh <commit>` deploys that same image (by digest) live.

**R4. Stop staging when not needed** (it uses memory)
```bash
docker compose --profile staging stop ats-staging ats-worker-staging ats-db-staging
```

## G. Known limits of running on a laptop
Single point of failure (sleep, reboot, travel, power). RAM is shared with TalentScout's local LLM, so avoid heavy model runs during working hours. Logged as risk R-12. Revisit hosting when budget allows.
