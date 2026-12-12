# Hosting plan: from the MacBook to a managed platform

Status: **proposal, waiting for the PO's choice** (2026-12-12). No cloud resources or infrastructure code exist yet. Closes the open question in risk R-12 ("the ATS runs on a single Mac").

Prices are list prices from memory, rounded, in USD per month. They are estimates to compare options, **not quotes**: re-check each one in the provider's price calculator for the chosen region before deciding. ₹ figures use ≈ ₹88 per $.

## 1. What has to move

| Today (Docker Compose on the Mac) | State it keeps | What it needs in the cloud |
|---|---|---|
| `ats` (Flask, gunicorn ×3) | none in the container | always-on web service, 1 vCPU / 2 GB |
| `ats-worker` (bulk uploads) | heartbeat file only | always-on background process, no public port |
| `ats-scheduler` (6 daily reports) | `uploads/.scheduler/state.json` | always-on background process |
| `whatsapp-relay` (Chromium) | WhatsApp Web session on a volume | always-on, 1 GB, persistent session, QR scan once |
| `ats-db` (PostgreSQL 16) | **all ATS data, real candidates** | managed PostgreSQL 16, private, encrypted, point-in-time restore |
| `ats-uploads` volume | **CV and JD files, real candidates** | a **shared** file system: `ats`, `ats-worker` and `ats-scheduler` write it, `ats-connector` reads it. The ATS writes plain files (`app.py`, `send_from_directory`), so object storage would need a code change |
| `tunnel` (cloudflared) | none | outbound-only container; keeps DNS, TLS and Cloudflare Access as they are |
| `ats-*-staging` | own database and uploads | same shape, smaller, started only when testing |
| `ats-connector` | none | reads ATS PostgreSQL (SELECT-only role) and the uploads read-only; writes MongoDB; embeds with local Ollama |
| `agents`, `mcp-tools`, `api`, `web`, `redis` | agents: SQLite checkpoints on a volume | small always-on services; `web` and `api` need a public hostname |
| `mongo` (atlas-local) | **TalentScout's copy of candidates** | MongoDB Atlas (already used for synthetic data) in Mumbai |
| Ollama on the Mac (llama3.1:8b, nomic-embed-text) | models | the **only** route allowed for candidate data (ADR-0004). See §4 |
| Groq, Gemini, Langfuse Cloud | — | unchanged: they never receive candidate data |

**The hard parts** (they decide the option, more than price does):
1. **Shared uploads folder.** Four processes share one folder. Platforms whose disks attach to one service only (Render, Railway, Fly.io) need the ATS changed to object storage first.
2. **The PII model route.** Candidate data may only go to a model on HR Guru-controlled hardware. A cloud GPU costs more than everything else combined. §4 gives the choices.
3. **India residency.** The DPDP Act does not itself require data to stay in India (it allows transfers except to countries the government blocks), but keeping it in India is the PO's requirement and simplifies the DPDP sign-off. Render and Railway have no India region.

## 2. Options

### 2.1 Comparison (Phase 1: the ATS, live and staging)

| | **A. AWS: ECS Fargate + RDS + EFS** | B. GCP: Cloud Run + Cloud SQL + GCS | C. Azure Container Apps + Flexible Server + Azure Files | D. Render / Railway / Fly.io |
|---|---|---|---|---|
| India region | Mumbai `ap-south-1`; Hyderabad `ap-south-2` for a second copy | Mumbai `asia-south1`, Delhi `asia-south2` | Central India (Pune), South India | Render, Railway: **no** (Singapore nearest). Fly.io: Mumbai `bom` for apps; managed Postgres not offered there (verify) |
| `ats` web | Fargate service, ARM, 1 vCPU / 2 GB | Cloud Run service, min 1 instance, CPU always on | Container App, min 1 replica | web service |
| `ats-worker`, `ats-scheduler` | Fargate services, 0.25 vCPU / 0.5 GB each | Cloud Run worker pools | Container Apps, no ingress | background workers |
| Uploads (shared) | **EFS** mounted in every task: no code change | GCS mounted with Cloud Storage FUSE (works; not full POSIX, test the upload paths) or Filestore (too expensive) | **Azure Files** mounted in every app: no code change | volume per service only: **ATS code change to object storage first** |
| PostgreSQL 16 | RDS `db.t4g.micro`/`small`, private, PITR 7–35 days | Cloud SQL Enterprise, shared core | Flexible Server B1ms | Render/Railway managed Postgres (outside India) |
| Public access | cloudflared as a container: **no load balancer**, Cloudflare Access kept | Cloud Run URL behind Cloudflare, or cloudflared worker pool | Container Apps ingress behind Cloudflare, or cloudflared | built-in HTTPS |
| Staging | same services, `desiredCount 0` when idle; a second database on the same RDS instance | min 0 instances | min 0 replicas | separate services |
| Backups | RDS automated + AWS Backup copy to Hyderabad; EFS in AWS Backup; nightly `pg_dump` to S3 | Cloud SQL backups; GCS versioning | Flexible Server backups; Azure Files snapshots | provider snapshots |
| Uses the GHCR images as built | yes (multi-arch, ARM is cheaper) | yes (amd64) | yes (amd64) | yes |
| **Phase 1 cost / month** | **≈ $95–120** (≈ ₹8.5–10.5k) | ≈ $120–150 | ≈ $100–130 | Fly ≈ $60–90 + code change; Render/Railway ruled out by region |
| Migration effort | ≈ 13 points (one sprint) | ≈ 13 points + FUSE testing | ≈ 13 points | 13 points + ≈ 8 points for object storage |
| Lock-in | low–medium: containers and PostgreSQL are portable; task definitions, IAM and EFS are AWS-specific | low–medium | low–medium | low, but the region rules them out |

### 2.2 Phase 1 cost detail for option A (Mumbai, list prices, approximate)

| Item | Size | $/month |
|---|---|---|
| `ats` + cloudflared sidecar | Fargate ARM, 1 vCPU / 2 GB, always on | 30 |
| `ats-worker` | 0.25 vCPU / 0.5 GB | 8 |
| `ats-scheduler` | 0.25 vCPU / 0.5 GB | 8 |
| `whatsapp-relay` | 0.5 vCPU / 1 GB (Chromium) | 15 |
| RDS PostgreSQL 16 | `db.t4g.micro`, single-AZ, 20 GB gp3, 7-day PITR (`db.t4g.small` adds ≈ $15) | 18 |
| EFS | a few GB of CVs, encrypted | 2 |
| S3 (backups, migration bucket), AWS Backup copy to Hyderabad | | 3 |
| Public IPv4 for tasks (no NAT gateway) | 4 × $3.65 | 15 |
| CloudWatch logs and alarms, KMS, Secrets Manager / SSM | 30-day log retention | 8 |
| Staging (runs only while testing) | | 3 |
| **Total** | | **≈ $110** (range $95–120) |

Ways to spend less: run `ats-worker` and `ats-scheduler` in one task (−$8 and one IP); keep the WhatsApp relay on the Mac (−$19, but reports then depend on the Mac again). Multi-AZ RDS (≈ +$18) is not worth it for 40 users; point-in-time restore covers the realistic failures.

**Not "managed", but cheapest:** one Lightsail or EC2 VM in Mumbai running today's Compose file (≈ $25–40 with managed RDS ≈ $45–55). Least migration work, but you patch the OS, and the uploads and backups stay on one machine. Listed for completeness; not recommended.

### 2.3 Recommendation

**Option A: AWS Mumbai, ECS Fargate (ARM) + RDS PostgreSQL + EFS, with cloudflared kept as the entry point.**
- Cheapest of the managed options that meet the India requirement with no ATS code change (EFS behaves like today's Docker volume).
- Keeping Cloudflare Tunnel means no load balancer (≈ $20 saved), no DNS or certificate change, and Cloudflare Access stays in front of a legacy app (R-15).
- Two Indian regions (Mumbai for running, Hyderabad for the backup copy), so backups never leave India.
- The CD pipeline already builds ARM images.
- Moving to S3 for uploads later is an optional, separate story; it would make GCP or Azure equally easy if prices change.

**Phasing.** Move the ATS first (Phase 1): it is the live system and the R-12 risk. Move TalentScout in Phase 2, once the PO picks the PII model route (§4). During the gap the connector cannot reach the ATS from the Mac (decision D-5).

## 3. Target architecture (option A)

```mermaid
flowchart LR
  R[Recruiters] -->|HTTPS| CF[Cloudflare edge<br/>ats.hrgp.in, TLS, Access]
  CF -->|outbound tunnel| CFD
  subgraph AWS["AWS ap-south-1 (Mumbai), one VPC"]
    subgraph ECS["ECS cluster (Fargate, ARM)"]
      CFD[cloudflared] --> ATS[ats]
      WRK[ats-worker]
      SCH[ats-scheduler] --> WAR[whatsapp-relay]
      STG[ats-staging + worker<br/>desired count 0 when idle]
      CON[ats-connector<br/>Phase 2]
      TS[agents, mcp-tools, api, web<br/>Phase 2]
    end
    RDS[(RDS PostgreSQL 16<br/>hrguru_ats + hrguru_ats_staging)]
    EFS[(EFS<br/>/uploads, /staging-uploads,<br/>/whatsapp-session)]
    S3[(S3: nightly dumps,<br/>migration bucket)]
    ATS & WRK & SCH --> RDS
    ATS & WRK & SCH --> EFS
    WAR --> EFS
    STG --> RDS
    CON -.->|SELECT-only| RDS
    CON -.->|read-only| EFS
  end
  RDS -->|AWS Backup copy| HYD[(ap-south-2 Hyderabad)]
  TS & CON --> ATL[(MongoDB Atlas<br/>Mumbai, Phase 2)]
  TS --> LLM[PII model route<br/>see §4]
  GH[GitHub Actions] -->|OIDC role, deploy| ECS
  GHCR[GHCR or ECR images] --> ECS
```

- **Network:** one VPC, two public subnets for the tasks (public IP for outbound only; security groups allow **no inbound** traffic), two private subnets for RDS and EFS. RDS and EFS accept connections only from the tasks' security group. No NAT gateway (≈ $35 saved).
- **Identity:** each service has its own IAM task role with only what it needs (the backup task may write to S3; the web app may not). The PO signs in through IAM Identity Center with MFA; the root account is locked away.
- **Images:** pull the scanned GHCR images by digest, as `deploy_ats.sh` does today. Optionally mirror them to ECR in Mumbai so a GitHub outage cannot block a restart (decision D-7).
- **The ATS settings** that live in `apps/ats/.env` today become ECS secrets and plain variables (§5). `DATABASE_URL` gains `sslmode=require`.

## 4. The PII model route (decides Phase 2)

ADR-0004: candidate data goes only to a local model; if it is down, the task fails and retries, it never falls back to the cloud. Three ways to keep that rule:

| Route | How | $/month | Notes |
|---|---|---|---|
| **P1. Keep Ollama on the Mac** | Cloud services reach it over a private link (Tailscale free plan, or a Cloudflare private network). No public port | $0 | Candidate text goes Mumbai → Mac over an encrypted link. The ATS no longer depends on the Mac; only AI tasks pause when the Mac is off, and they retry. Needs an ADR update to say what "local" means |
| **P2. CPU Ollama in AWS** | EC2 `t4g.xlarge` (4 ARM cores, 16 GB) in the private subnet, started for office hours by a schedule | ≈ $45 office hours, ≈ $105 always on | Data never leaves the VPC. llama3.1:8b on CPU is several times slower than the M2; fine for batch audits, slow for interactive use. Needs a spike like TS-E0-06 |
| P3. GPU in AWS | `g4dn.xlarge` (T4 GPU) | ≈ $140 office hours, ≈ $440 always on | Fast, but more than the whole rest of the bill |

**Suggested:** P1 for the pilot, with a spike to measure P2. Phase 2 total then ≈ **$70–100 more** (api, web, agents, mcp-tools, connector on Fargate ≈ $55; Atlas Flex in Mumbai ≈ $10–30, or M10 ≈ $60 if vector search needs it; Redis as a sidecar in the agents task, $0). With P2 add ≈ $45.

Phase 2 also needs:
- **Agent checkpoints** move off SQLite (SQLite on a network file system is unsafe) to the MongoDB checkpointer the LLD already plans (TS-E4-04).
- **MongoDB:** dump from atlas-local, restore into Atlas Mumbai, with the `talentscout_app` user that cannot change audit events (TS-E1-06), and IP access limited to the VPC (Atlas private endpoint or the tasks' IPs).
- `web` and `api` behind a second public hostname in the same tunnel, with Cloudflare Access.

## 5. Secrets

- **Store:** AWS Secrets Manager (≈ $0.40 per secret) or SSM Parameter Store SecureString (free). ECS injects them as environment variables at start; they never appear in task definitions, images, logs or git.
- **Who enters them:** the PO, on the Mac, from the existing `.env`, with a new helper (`ops/aws/secret_put.sh NAME`, Phase 1 story) that reads the value from `.env` and writes it to SSM without printing it. Never in chat, never in GitHub.
- **New values, not copies,** for anything that was ever on a laptop and is cheap to change: `SECRET_KEY` (signs everyone out once), the RDS master password (generated by RDS, kept in Secrets Manager), a new Cloudflare tunnel token, `WHATSAPP_RELAY_TOKEN`. `GMAIL_APP_PASS` and the Google OAuth client stay.
- **GitHub to AWS:** OpenID Connect role, limited to this repository's `main` branch and the `production` environment. No long-lived AWS keys anywhere.
- **Rotation:** RDS master password by Secrets Manager rotation; the rest by hand, listed in the runbook.

## 6. Moving the live data (PostgreSQL and uploads)

The ATS is small (one PostgreSQL database, a few GB of CVs), so a **dump and restore in a short evening window** is simpler and safer than live replication. Expected downtime: **30–60 minutes**, measured in the rehearsal.

**Rehearsal (a week before; no effect on the live ATS):**
1. Take a normal backup on the Mac (`ops/backup/backup_ats.sh`).
2. Upload it to a private, encrypted S3 bucket in Mumbai (`aws s3 cp`, from the Mac).
3. A one-off ECS task restores it into the **staging** database, then masks it (`ops/staging/mask.sql`), exactly as `restore_staging.sh` does today.
4. Run the staging smoke test and time every step. This also proves the restore of a real backup.

Note: the rehearsal must restore into staging and mask there, so the unmasked copy only ever exists in the scratch database, as today.

**Uploads, copied in advance:** sync the uploads folder from the Mac to the S3 bucket (`aws s3 sync`, run by the PO), then a one-off task copies S3 → EFS. At cut-over only the files added since are copied (a delta of minutes).

**Cut-over:** see the checklist in §12.

**Checks after the restore** (counts only, never candidate data): row count per table on the Mac and in RDS (as `restore_drill.sh` does), file count and total size of uploads, SHA-256 of the dump file before and after upload.

**Rollback:**
- **Before recruiters use AWS** (go/no-go, within the window): point `ats.hrgp.in` back at the Mac tunnel and start the Mac containers. Nothing is lost: the Mac database was stopped, not changed.
- **After recruiters have used AWS:** stop the AWS services, `pg_dump` RDS and sync EFS back to the Mac, restore there, switch the hostname. Takes about as long as the cut-over.
- Keep the Mac stack stopped but intact, and its last backup, for **14 days** after cut-over. Then delete the Mac copies of candidate data (D-9).

## 7. DNS and TLS

- **No DNS or certificate change** for recruiters: `ats.hrgp.in` stays in Cloudflare with its edge certificate.
- Create a **new tunnel** `hrguru-ats-aws`; cloudflared in ECS uses its token. At cut-over, move the public hostname `ats.hrgp.in` from the Mac tunnel to the new one (Zero Trust → Tunnels → Public Hostname). Do not run both tunnels with one token: Cloudflare would split traffic between the Mac and AWS.
- Cloudflare Access policy and the `/healthz` bypass (runbook E8, H) stay as they are.
- Behind the tunnel, traffic stays inside the VPC. RDS forces TLS (`rds.force_ssl=1`); EFS mounts with TLS.
- `PUBLIC_BASE_URL` and the Google OAuth redirect URI do not change.

## 8. CI/CD

Today: `cd.yml` builds, scans and pushes multi-arch images to GHCR on every merge; the PO runs `deploy_ats.sh` on the Mac.

Planned (a new `deploy-aws` job, Phase 1 story):
1. On merge, after the images job: assume the AWS role through OIDC.
2. Register a new task definition revision with the image **digest** for `ats`, `ats-worker` and `ats-scheduler`.
3. **Staging first:** start staging (desired count 1), deploy, run the same checks `deploy_ats.sh --staging` runs (`/healthz` shows the commit, login page, 30 s stable), stop staging.
4. **Production needs the PO's approval:** GitHub environment `production` with the PO as required reviewer.
5. Before production: take an RDS snapshot (replaces step 2 of `deploy_ats.sh`).
6. Deploy with the ECS deployment circuit breaker: if the new tasks fail health checks, ECS rolls back to the previous revision by itself.
7. Append the result to a deploy log (CloudWatch log group, the equivalent of `deploys.log`).

`deploy_ats.sh` and its staging-first rule stay valid for the Mac until cut-over, then become the rollback path only.

## 9. Backups

| What | How | Kept | Where |
|---|---|---|---|
| RDS | automated backups, point-in-time restore to any minute | 14 days | Mumbai |
| RDS + EFS | AWS Backup daily plan, copy to Hyderabad | 30 days | Mumbai + Hyderabad |
| Logical dump | nightly ECS scheduled task: `pg_dump -Fc` + uploads archive + SHA-256 to S3 (`backup_ats.sh` adapted) | 14 days, S3 lifecycle | Mumbai, S3 Object Lock (cannot be deleted early) |
| Restore drill | monthly scheduled task: restore the newest dump into a scratch database and compare counts (`restore_drill.sh` adapted) | — | alarm on failure |

The Google Drive off-site copy (runbook F) is **not** guaranteed to stay in India. Stop it after cut-over (D-8).

## 10. Monitoring

- **Keep** the UptimeRobot keyword check on `https://ats.hrgp.in/healthz` and the Cloudflare tunnel health alert (runbook H). They are outside AWS, so they still alert if AWS or the tunnel fails.
- **CloudWatch alarms** (email to the PO): a service below its desired task count; tasks restarting; `ats-worker` heartbeat check failing; RDS CPU > 80%, free storage < 20%, free memory low; backup or restore-drill task failed.
- **Cost:** an AWS Budget at $130/month with alerts at 80% and 100%, and a cost anomaly alert.
- **Logs:** CloudWatch Logs, 30 days. The ATS and TalentScout already log ids and counts, not candidate data; keep that rule and check the gunicorn access log does not carry personal data in URLs or query strings before cut-over.
- **Audit:** CloudTrail on (management events, free).

## 11. Staging

- Same ECS cluster: `ats-staging` and `ats-worker-staging`, desired count **0** except while a release is tested (cost: minutes).
- Its own database `hrguru_ats_staging` on the same RDS instance with its own user, which cannot reach the live database; its own EFS folder. CV files are not copied, as today.
- Loaded by a one-off task that does what `restore_staging.sh` does: restore the newest dump into a scratch database, mask, check, swap in. The masking check stays the gate.
- No public hostname. The PO reaches it with `aws ecs execute-command` port forwarding, or a separate Access-protected hostname limited to the PO (D-6).
- No e-mail, WhatsApp or cloud-AI settings in staging, as today (`CLOUD_AI_FOR_CANDIDATE_DATA=off`).

## 12. Cut-over checklist (Phase 1)

**Before (the PO's AWS account; no live change):**
- [ ] PO decisions D-1 to D-9 made.
- [ ] AWS account: MFA on root, IAM Identity Center user for the PO, billing alerts, CloudTrail.
- [ ] Infrastructure created from code (Terraform or CDK, D-4) through a reviewed PR: VPC, ECS, RDS, EFS, S3, IAM, alarms.
- [ ] Secrets entered by the PO from the Mac (§5); new tunnel `hrguru-ats-aws` created, its token stored.
- [ ] `deploy-aws` job working against staging.
- [ ] Rehearsal done (§6), times recorded; mask check passed.
- [ ] Uploads pre-synced to EFS.
- [ ] Recruiters told the window (an evening, IST) a few days ahead.

**Window:**
1. [ ] Announce the start. Stop writes on the Mac: `docker compose stop ats ats-worker ats-scheduler` (the tunnel then shows Cloudflare's error page).
2. [ ] Final backup: `ops/backup/backup_ats.sh`; note the file name and checksum.
3. [ ] Upload the dump to S3; final uploads delta sync.
4. [ ] One-off task: `pg_restore --no-owner` into RDS; recreate the `talentscout_reader` role (runbook J) with a new password.
5. [ ] Compare row counts and file counts (Mac vs AWS). Stop here and roll back if they differ.
6. [ ] Start `ats`, `ats-worker`, `ats-scheduler` (and the relay) in ECS; `/healthz` shows `"ok": true` and the expected commit.
7. [ ] In Cloudflare, move `ats.hrgp.in` to the `hrguru-ats-aws` tunnel. Stop the Mac tunnel.
8. [ ] Smoke test as the PO: password login, Google login, open one candidate, download one CV, upload one **synthetic** test CV in a test requirement, then delete it. No load tests, no other test data.
9. [ ] Go/no-go. On "no": §6 rollback, first case.
10. [ ] WhatsApp relay: scan the QR once (through ECS Exec port forwarding); check the next scheduled report arrives.
11. [ ] Announce the end.

**After:**
- [ ] First nightly backup and AWS Backup copy to Hyderabad succeeded; first monthly restore drill passed.
- [ ] UptimeRobot and Cloudflare alerts still green; CloudWatch alarms tested once.
- [ ] Runbook updated (a new `docs/runbooks/ats-aws.md`); HLD §6 and RAID R-12 updated.
- [ ] Day 14: delete the Mac's live database and uploads volumes and old Mac backups (D-9); stop the Google Drive copy.

## 13. Decisions for the PO

| # | Decision | Suggested |
|---|---|---|
| D-1 | Platform | **A: AWS Mumbai**, ECS Fargate + RDS + EFS |
| D-2 | Budget ceiling (cash budget is $0 today, technical-scope §3.1) | ≈ $110/month for Phase 1, ≈ $180–210 with Phase 2 |
| D-3 | PII model route for Phase 2 | P1 (Ollama on the Mac over a private link), plus a P2 spike |
| D-4 | Infrastructure as code tool | Terraform (portable if D-1 changes later) |
| D-5 | ATS connector during the gap between Phase 1 and Phase 2: pause it (audits on sync stop; recruiters unaffected), or run it in AWS early against Atlas Mumbai with embeddings off | Keep the gap short; pause it, or move it with Phase 1 if audits are in daily use |
| D-6 | How the PO reaches staging | ECS Exec port forwarding (no hostname) |
| D-7 | Images from GHCR, or mirrored to ECR Mumbai | ECR mirror (restarts do not depend on GitHub) |
| D-8 | Off-site backup outside AWS (Google Drive is not India-only) | AWS Backup copy to Hyderabad only |
| D-9 | When to delete candidate data from the Mac | 14 days after a good cut-over |
| D-10 | WhatsApp relay in AWS (datacenter IPs may be challenged by WhatsApp) or kept on the Mac | Try AWS; fall back to the Mac |
| D-11 | Cut-over date and window | An evening after the rehearsal, IST |

Nothing in AWS is created until D-1 to D-4 are decided.
