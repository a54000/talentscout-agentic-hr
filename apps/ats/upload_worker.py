"""Bulk upload worker (TS-EA-12).

Runs queued upload jobs in its own process, so parsing CVs never slows down the
web server. Used with PostgreSQL: docker compose service `ats-worker`, with
ATS_UPLOAD_WORKER=external on the web service. With SQLite, uploads run in a
background thread of the web process instead (the default, ATS_UPLOAD_WORKER=inline).

Health: the worker serves no web page, so it writes a heartbeat file instead. It is touched after
every successful look at the job queue (every POLL_SECONDS), and every 30 s while a job runs, so a
long bulk upload counts as alive. `python upload_worker.py --healthcheck` fails when the file is
older than ATS_UPLOAD_WORKER_STALE_SECONDS (default 120): the worker has stopped, or has not
reached the database for that long.
"""
import os
import signal
import sys
import threading
import time

HEARTBEAT = os.getenv("ATS_UPLOAD_WORKER_HEARTBEAT", "/tmp/ats-upload-worker.alive")
STALE_SECONDS = float(os.getenv("ATS_UPLOAD_WORKER_STALE_SECONDS", "120"))


def healthcheck(now=None):
    """0 if the heartbeat is fresh, 1 if it is missing or stale (Docker HEALTHCHECK exit codes)."""
    try:
        age = (time.time() if now is None else now) - os.path.getmtime(HEARTBEAT)
    except OSError:
        print("upload worker: no heartbeat yet", flush=True)
        return 1
    if age > STALE_SECONDS:
        print(f"upload worker: heartbeat {age:.0f}s old", flush=True)
        return 1
    return 0


if __name__ == "__main__" and sys.argv[1:] == ["--healthcheck"]:
    sys.exit(healthcheck())   # before the app import: the check must stay light

os.environ["ATS_PROCESS_ROLE"] = "worker"

import app as ats  # noqa: E402  (the environment must be set before the app loads)

POLL_SECONDS = float(os.getenv("ATS_UPLOAD_WORKER_POLL_SECONDS", "2"))
_stopping = False
_busy = threading.Event()


def _beat():
    try:
        with open(HEARTBEAT, "w") as f:
            f.write(str(int(time.time())))
    except OSError as exc:
        print(f"upload worker: cannot write the heartbeat: {exc}", flush=True)


def _beat_while_busy():
    while True:
        _busy.wait()
        _beat()
        time.sleep(30)


def _stop(*_args):
    global _stopping
    _stopping = True


def main():
    if not ats.USE_POSTGRES:
        print("upload worker: needs PostgreSQL (DATABASE_URL). With SQLite, uploads run inside the web process.", flush=True)
        return 1
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    print("upload worker: started", flush=True)
    threading.Thread(target=_beat_while_busy, daemon=True).start()
    while not _stopping:
        try:
            jobs = ats.recover_upload_jobs()
            _beat()   # reached the database
            for job_id in jobs:
                if _stopping:
                    break
                print(f"upload worker: job {job_id} started", flush=True)
                _busy.set()
                try:
                    ats.run_upload_job(job_id)
                finally:
                    _busy.clear()
                print(f"upload worker: job {job_id} finished", flush=True)
        except Exception as exc:
            ats.report_error(exc, "Upload worker loop")
        time.sleep(POLL_SECONDS)
    print("upload worker: stopped", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
