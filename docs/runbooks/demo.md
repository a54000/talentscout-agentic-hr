# Demo on the MacBook (TS-E6-05)

The demo is a full copy of the system on **synthetic data only**: HR Guru ATS, the connector, the agents, the MCP tool server, the API and the web app. It runs as its own Docker project (`talentscout-demo`), with its own databases, volumes and ports, next to the live stack and never touching it.

| | |
|---|---|
| TalentScout | http://127.0.0.1:8090: `demo-admin@example.com` (admin), `demo-lead@example.com` (delivery lead) |
| HR Guru ATS (synthetic) | http://127.0.0.1:5003: `admin` |
| Password for all three | `DEMO_ADMIN_PASSWORD` |
| Model | Ollama on this Mac (the same one the live stack uses) |

Both pages are reachable from this Mac only; there is no tunnel.

## How it stays up to date (CD)

GitHub cannot reach the Mac, so the Mac pulls.

1. On every merge to `main`, CD builds and scans the images (`.github/workflows/cd.yml`) and pushes them to GHCR: `agents`, `api`, `web` and `ats`, arm64 included.
2. Every 10 minutes, a launchd job runs `ops/demo/deploy_demo.sh --if-new`. It checks whether all four images on `main` were built from a newer commit than the one running.
3. If they were, the job:
   - pulls the images;
   - starts the demo on them, pinned to that commit;
   - checks that every service is healthy, that the web page, the API and the ATS answer, and that each container runs that commit;
   - writes the result to `~/HRGuruBackups/demo-deploys.log`.
4. If a check fails, it goes back to the last good commit.
5. While CD is still publishing (the images come from different commits), the job waits for its next run.

## First time

1. Add the demo's secrets. Each command prompts or generates; nothing goes in chat.
   ```bash
   ops/dev/env_add.sh DEMO_MONGO_ROOT_PASSWORD --random 32
   ```
   ```bash
   ops/dev/env_add.sh DEMO_MONGO_APP_PASSWORD --random 32
   ```
   ```bash
   ops/dev/env_add.sh DEMO_ATS_DB_PASSWORD --random 32
   ```
   ```bash
   ops/dev/env_add.sh DEMO_ATS_SECRET_KEY --random 48
   ```
   ```bash
   ops/dev/env_add.sh DEMO_SERVICE_TOKEN --random 48
   ```
   ```bash
   ops/dev/env_add.sh DEMO_JWT_SECRET --random 48
   ```
   ```bash
   ops/dev/env_add.sh DEMO_ADMIN_PASSWORD
   ```
   `DEMO_ADMIN_PASSWORD` is the one you type at the demo, so choose it (12+ characters). Optionally add `DEMO_GROQ_API_KEY` for faster job-description analysis; it is never sent candidate data.
2. Make sure Docker is logged in to GHCR (the same login `use_ghcr_image.sh` uses).
3. Deploy once by hand. A new demo seeds itself with the synthetic candidates (2,000 fictional people, the UC-001 set among them):
   ```bash
   ops/demo/deploy_demo.sh
   ```
4. Install the 10-minute job:
   ```bash
   ops/demo/install_demo_schedule.sh
   ```

The connector parses and embeds the CVs every minute with Ollama. Allow about 15 minutes after the first deploy before searches find everyone.

## Everyday use

| Task | Command |
|---|---|
| Is the demo healthy? | `ops/demo/deploy_demo.sh --check` |
| Deploy a specific commit | `ops/demo/deploy_demo.sh <commit>` |
| Start over with fresh synthetic data | `ops/demo/seed_demo.sh --reset` |
| Stop it (data kept) | `docker compose -f ops/demo/compose.demo.yml --env-file .env stop` |
| Stop the automatic updates | `ops/demo/install_demo_schedule.sh --remove` |
| What was deployed when | `tail ~/HRGuruBackups/demo-deploys.log` |

Do not run `docker compose ... config` on this file: it prints the secrets.

## Safety

- **Synthetic data only.** The seed uses `app.synthetic.generate`, which refuses any database not named `*_dev`. The demo database is `hrguru_ats_dev`, in its own container.
- **Separate from live.** The demo uses only `DEMO_*` values from `.env`, and its own project, volumes and ports (8090, 5003).
- **Mac only.** Both ports listen on 127.0.0.1.
