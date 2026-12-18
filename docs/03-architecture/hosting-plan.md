# Hosting plan: move the live ATS off the MacBook

Status: **proposal, waiting for the PO's choice** (revised 2026-12-18). No cloud resources or infrastructure code exist yet. Closes the open question in risk R-12 ("the ATS runs on a single Mac").

Revision 2 (2026-12-18): the managed option (about $110/month) is too expensive for the budget, and Oracle Cloud's free tier is not available to us. This version runs **the same Docker Compose file on one small server in India** for about $25/month. The managed option is kept in §11 for later.

Prices are list prices from memory, in USD per month, rounded. Re-check them on the provider's pricing page before signing up. ₹ figures use ≈ ₹88 per $.

## 1. Scope

**Phase 1 (this plan): the HR Guru ATS.** It is the live system recruiters depend on, and it holds real candidate data (more each week). Services: `ats`, `ats-worker`, `ats-db`, `tunnel`, and with the `reports` profile `ats-scheduler` and `whatsapp-relay`. Staging (`--profile staging`) comes along.

**Stays on the Mac for now:** TalentScout (`agents`, `mcp-tools`, `api`, `web`, `mongo`, `redis`) and Ollama. Candidate data may only go to a local model (ADR-0004); a server with a model costs more than the whole budget. The connector keeps feeding TalentScout over a private link (§6).

## 2. Options

| | **A. AWS Lightsail, Mumbai** | B. DigitalOcean, Bangalore | C. A or B plus a managed PostgreSQL |
|---|---|---|---|
| India region | `ap-south-1` Mumbai | `BLR1` Bangalore | same |
| Server | 4 GB RAM, 2 vCPU, 80 GB SSD: **$24** (2 GB: $12) | 4 GB, 2 vCPU, 80 GB: **$24** (2 GB: $12) | same |
| Off-server backups in India | Lightsail bucket, 5 GB: **$1** | Spaces: $5 | same |
| Server snapshots | automatic daily, ≈ $0.05/GB: **≈ $2–4** | weekly backups +20% ($5), daily +30% | same |
| Managed PostgreSQL | — | — | Lightsail $15 / DO $15 |
| **Total / month** | **≈ $27–29** (≈ ₹2.5k) | ≈ $30–34 | ≈ $42–49 |
| Effort | ≈ 8 points: same Compose file and scripts | same | + ≈ 3 points |
| Lock-in | none: a Linux server running Docker | none | low |

Not suitable: Render and Railway (no India region), Oracle Cloud free tier (not available to us), Google Cloud's free server (US regions only).

**Recommendation: A, AWS Lightsail Mumbai, 4 GB plan, ≈ $27–29/month.**
- The cheapest way to keep candidate data and its backups in India: a $1 bucket in the same region holds the nightly dumps.
- The Compose file and the `ops/` scripts already work on Linux (`backup_ats.sh` and `deploy_ats.sh` only skip their macOS notifications). Only the backup schedule changes: cron instead of launchd.
- New AWS accounts get free credits (check the current offer), which may cover the first months.
- It can grow later: a bigger plan, Lightsail's managed PostgreSQL (option C), or the full managed setup in §11.

**Why 4 GB and not 2 GB ($12):** the ATS (3 gunicorn processes), PostgreSQL, the worker and the scheduler need about 1.5–2 GB. The WhatsApp relay (Chromium) needs about 1 GB more, and staging the same again while a release is tested. The 2 GB plan works only with the relay left on the Mac, `ATS_WORKERS=2` and a swap file. Not recommended for 40 recruiters.

**What this does not fix:** it is still one server. But it is in a data centre, with power, network, daily snapshots and backups in a second place, instead of a laptop that sleeps and travels. Restoring onto a new server takes about an hour (§8).

## 3. Target setup

```mermaid
flowchart LR
  R[Recruiters] -->|HTTPS| CF[Cloudflare<br/>ats.hrgp.in, TLS, Access]
  CF -->|outbound tunnel| T
  subgraph VM["Lightsail server, Mumbai (Ubuntu LTS, Docker)"]
    T[tunnel] --> ATS[ats]
    ATS & WRK[ats-worker] & SCH[ats-scheduler] --> DB[(ats-db<br/>PostgreSQL 16)]
    ATS & WRK & SCH --> UP[(ats-uploads)]
    SCH --> WAR[whatsapp-relay]
    STG[staging<br/>only while testing]
  end
  VM -->|nightly dump + uploads| B[(Lightsail bucket<br/>Mumbai)]
  VM -->|daily snapshot| S[(Lightsail snapshots)]
  MAC[Mac: TalentScout, Ollama,<br/>ats-connector] -.->|Tailscale, read-only| DB
```

- **Same Compose file**, same profiles, same GHCR images pinned by digest (`use_ghcr_image.sh`). The server is x86; the images are multi-arch.
- **No open ports for the app.** Recruiters come in only through Cloudflare Tunnel, as today; Cloudflare Access stays in front. The Lightsail firewall allows **only SSH**, restricted to Lightsail's browser SSH or the PO's IP. Everything else is closed.
- **Server hardening (once):** SSH keys only (no passwords), automatic security updates (`unattended-upgrades`), Docker from Docker's own packages, a non-root user in the `docker` group, time zone `Asia/Kolkata` (the scheduler runs reports at India times). Lightsail disks are encrypted at rest.

## 4. Secrets

- The `.env` files stay the only place for secrets, as today: the repository `.env` and `apps/ats/.env` on the server, `chmod 600`, git-ignored.
- The PO copies them from the Mac to the server over SSH (`scp`, encrypted), or enters each one on the server with `ops/dev/env_add.sh NAME`. Never in chat, git or GitHub.
- **Change at the move:** create a new Cloudflare tunnel (`hrguru-ats-cloud`) with its own token, and a new `WHATSAPP_RELAY_TOKEN`. Keep `SECRET_KEY` unless you want everyone signed out once. `GMAIL_APP_PASS` and the Google login settings stay.
- The bucket's access key: a Lightsail bucket key that can only write to that bucket, kept in `ops/backup/backup.env` (git-ignored).

## 5. Moving the data, including the new candidates

Candidates added on the Mac up to the moment of the move are carried over: the final backup is taken **after** the ATS on the Mac stops accepting changes (step 2 of §9). Nothing added before then is lost. Expected downtime: **20–40 minutes**, measured in the rehearsal.

**Rehearsal (a few days before; the live ATS keeps running):**
1. Take a normal backup on the Mac: `ops/backup/backup_ats.sh`.
2. Copy it to the server: `scp` (encrypted).
3. On the server, load it into **staging** with `ops/staging/restore_staging.sh <dump>`. This masks it and checks the mask, exactly as on the Mac.
4. Open staging, time each step, then delete the copied dump from the server.

**Checks after the real restore** (counts only, never candidate data):
- Row count per table, Mac and server, compared as `restore_drill.sh` does. The newest candidates are included in the count.
- Number of files and total size of the uploads.
- SHA-256 of the dump and the uploads archive, before and after the copy (the backup already writes them).

**Rollback:**
- **During the window** (before recruiters use the server): move `ats.hrgp.in` back to the Mac's tunnel and start the Mac containers. Nothing is lost: the Mac database was stopped, not changed.
- **After recruiters have used the server:** stop the ATS on the server, back it up, copy the backup to the Mac, restore there, move the hostname back. About as long as the move.
- Keep the Mac's ATS containers and volumes, stopped, for **14 days**. Then remove the candidate data from the Mac (D-6), except what TalentScout keeps.

## 6. TalentScout and the connector

`ats-connector` runs on the Mac (it needs the Mac's MongoDB and Ollama) and today reads the ATS database and CV files from local Docker volumes. After the move it reaches them over **Tailscale** (free plan; an encrypted private network between the Mac and the server, nothing open to the internet):
- **Database:** publish `ats-db` port 5432 **only on the server's Tailscale address**, never on its public address. The connector still logs in as the SELECT-only `talentscout_reader` role. Changes: `AGENTS_ATS_DATABASE_URL` points to the server's Tailscale name, with `sslmode=require`.
- **CV files:** a read-only copy pulled from the server to the Mac every 5 minutes (`rsync` over Tailscale), mounted into the connector read-only as today. The Mac already holds this data for TalentScout.
- If the Mac is off, the connector just catches up when it is back (it syncs by row fingerprints). The ATS is unaffected.

Small Compose and runbook change (≈ 2 points). Without it, audits on sync pause until it is done.

## 7. DNS and TLS

- **No DNS or certificate change** for recruiters: `ats.hrgp.in` stays in Cloudflare.
- The server runs a **new** tunnel. At the move, the public hostname `ats.hrgp.in` is moved from the Mac's tunnel to the new one (Zero Trust → Tunnels → Public Hostname). Do not reuse the Mac's token: Cloudflare would split traffic between the two.
- Cloudflare Access and the `/healthz` bypass (runbook E8, H) stay as they are. `PUBLIC_BASE_URL` and the Google redirect URI do not change.

## 8. Backups

| What | How | Kept | Where |
|---|---|---|---|
| Database + uploads | `backup_ats.sh` nightly at 21:00 IST by cron (replaces the launchd job), then copied to the bucket | 14 days on the server, 30 days in the bucket | server + Lightsail bucket, both in Mumbai |
| Whole server | Lightsail automatic daily snapshot | 7 days | Mumbai |
| Copy outside AWS | weekly: the PO pulls the newest backup to the Mac (`scp`) | as now | Mac (India) |
| Restore drill | `restore_drill.sh` monthly, on the server | — | an alert if it fails |

The Google Drive copy (runbook F) may store data outside India. Stop it after the move (D-5).

**If the server is lost:** create a new server from the latest snapshot (about 15 minutes, up to a day of changes lost), or a fresh server plus the latest bucket backup (about an hour). The second way is written up in the new runbook and tried once.

## 9. Move checklist

**Before:**
- [ ] PO decisions D-1 to D-4 (§12).
- [ ] Lightsail account with MFA; a billing alert at $35.
- [ ] Server created (Mumbai, Ubuntu LTS, 4 GB), static IP, firewall SSH-only, hardened (§3), Docker installed.
- [ ] Repository cloned on the server; `.env` files in place (§4); new tunnel created, not yet given the hostname.
- [ ] Bucket created; backup to the bucket tested once with a synthetic file.
- [ ] Rehearsal done (§5), times written down.
- [ ] Tailscale on the Mac and the server; connector change ready (§6).
- [ ] Recruiters told the window (an evening, IST) a few days ahead.

**Window:**
1. [ ] Announce the start. On the Mac: `docker compose stop ats ats-worker ats-scheduler`. No more changes can be made.
2. [ ] On the Mac: `ops/backup/backup_ats.sh`. Note the file names.
3. [ ] Copy the dump and uploads archive to the server (`scp`); check the SHA-256.
4. [ ] On the server: start `ats-db`, restore the dump (runbook B), restore the uploads (runbook C), recreate the `talentscout_reader` role (runbook J).
5. [ ] Compare counts (§5). If they differ, stop and roll back.
6. [ ] On the server: `ops/deploy/use_ghcr_image.sh` with the commit the Mac runs; start `ats`, `ats-worker`, and the `reports` profile. `/healthz` shows `"ok": true`.
7. [ ] In Cloudflare, move `ats.hrgp.in` to the new tunnel; on the Mac, stop the old tunnel.
8. [ ] Smoke test as the PO from a phone on mobile data: password login, Google login, open a candidate, download a CV. No test data, no load tests.
9. [ ] Go or no-go. On "no": roll back (§5).
10. [ ] WhatsApp relay: scan the QR once (SSH port forward to 8090); check the next report arrives.
11. [ ] Announce the end.

**After:**
- [ ] First nightly backup in the bucket; first snapshot; restore drill passed.
- [ ] UptimeRobot and the Cloudflare tunnel alert still green.
- [ ] Connector syncing over Tailscale.
- [ ] Runbook `docs/runbooks/ats-cloud.md`; HLD §6 and RAID R-12 updated.
- [ ] Day 14: remove the ATS volumes and old backups from the Mac (D-6); stop the Google Drive copy.

## 10. Deploys, staging and monitoring

- **Deploys:** unchanged. The PO runs `ops/deploy/deploy_ats.sh --staging <commit>`, then `ops/deploy/deploy_ats.sh <commit>`, on the server over SSH. Backup, health check and rollback work as on the Mac. GitHub does not need access to the server.
- **Staging:** on the same server, started only while testing a release (`--profile staging`), stopped after. Port 5002 on the server only; the PO opens it through an SSH tunnel. Masked data, no CV files, no e-mail or WhatsApp, as today.
- **Monitoring:** keep UptimeRobot on `/healthz` and the Cloudflare tunnel alert (runbook H); they are outside the server. Add Lightsail alarms (CPU, failed status check) by e-mail, and a daily cron check that warns when the disk is over 80% full.

## 11. Later, when the budget allows

The fully managed setup from revision 1: AWS ECS Fargate + RDS PostgreSQL + EFS in Mumbai, with automatic failover of the app, point-in-time restore and deploys from GitHub. About **$95–120/month** for the ATS. Moving there from Lightsail is the same dump-and-restore as §5. TalentScout in the cloud needs a decision on the local model first (CPU Ollama on a server ≈ $45–105/month, a GPU ≈ $140–440/month).

## 12. Decisions for the PO

| # | Decision | Suggested |
|---|---|---|
| D-1 | Provider | **AWS Lightsail, Mumbai** |
| D-2 | Plan size | **4 GB ($24)**; 2 GB ($12) only with the WhatsApp relay left on the Mac |
| D-3 | Monthly ceiling | ≈ $30 (server, bucket, snapshots) |
| D-4 | Move date and window | an evening after the rehearsal, IST |
| D-5 | Copy outside AWS | weekly pull to the Mac; stop Google Drive |
| D-6 | When to remove ATS data from the Mac | 14 days after a good move |
| D-7 | WhatsApp relay on the server or the Mac | the server (WhatsApp may ask to re-link from a data-centre address; then move it back to the Mac) |

Nothing is created until D-1 to D-3 are decided.
