# Deploying metrikon

metrikon runs in one of two topologies:

- **Single machine** -- everything (database, scans, compute, web review) on
  one computer. This is the default and needs no configuration.
- **Hub + worker** -- an always-on **hub** (a small server or single-board
  computer) holds the database, the scans and the web review queue; a
  **worker** (a machine with a GPU or Apple silicon) runs the heavy jobs and
  reaches the hub over SSH.

Files referenced below live in `deploy/hub/` and `deploy/worker/`.

---

## Single-machine mode

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[web,identity]'
.venv/bin/metrikon init
.venv/bin/metrikon ingest scans.zip
.venv/bin/metrikon stitch && .venv/bin/metrikon queue
.venv/bin/metrikon serve --dev-user "Jan Nowak"      # http://127.0.0.1:8848
```

Run the pipeline commands (`segment`, `htr`, `layers`, `facts`, ...)
directly. The queue commands (`job`, `worker`, `sync`) are only for the
hub + worker topology; without `[remote] hub` they stop with
`no hub configured: set [remote] hub and hub_dir in metrikon.toml`.

To let other people review, pick one of the options in
[Exposing the review UI safely](#exposing-the-review-ui-safely).

---

## Hub + worker mode

### How it works

```mermaid
sequenceDiagram
    autonumber
    participant W as Worker
    participant H as Hub

    loop --loop
        W->>H: ssh: metrikon job claim
        Note right of H: queue in the hub DB
        H-->>W: next job (or none)
        W->>H: ssh: metrikon snapshot
        Note right of H: SQLite backup API,<br/>site keeps running
        H-->>W: rsync down (started by the worker):<br/>data/remote-snapshot.db, data/pages, data/lines, ...
        Note over W: compute on a private copy<br/>METRIKON_DB=data/remote/archive.db
        W->>H: rsync up:<br/>data/result dirs, data/remote-job-N.json
        W->>H: ssh: metrikon import-results ...
        Note right of H: machine layers only,<br/>human decisions skipped
        W->>H: ssh: metrikon job finish N done --log-file ...
    end
```

The worker starts every step. The hub only answers: it never opens a connection to the worker.

The hub is the single source of truth. The worker keeps no working database
of its own: for every job it takes a fresh snapshot, computes, and returns
only what the job produced.

### Security design

- **The hub never connects to the worker.** All traffic is SSH initiated by
  the worker (`BatchMode=yes`, key authentication). No port is opened on the
  worker; it works behind NAT or on a phone hotspot.
- **The hub cannot start anything on the worker.** It is usually exposed to
  the internet and must not be able to. Cancelling a job is a flag in the
  hub database that the worker reads with every progress update (about every
  20 s); pausing the queue only stops handing out *new* jobs, so a
  multi-hour fine-tune is never killed by a stray click.
- **Only machine layers come back.** Each job kind declares the tables and
  data directories it returns (`metrikon.remote.JOBS`). Review cards created
  by a job are only *added*; the state of the queue belongs to people.
- **Human decisions are never overwritten**, not even if someone changed
  them while the worker was computing: human sheet classes, human
  orientation and human or curated transcriptions (`engine = 'human'` or
  `curated:*`) are skipped on import. Re-segmentation replaces only lines
  whose geometry actually changed, so the text read on unchanged lines
  survives. Results about sheets that people merged, folded or split during
  the job are left out and counted, and answers on cards about values and
  spellings are applied again after the import.
- **The worker never touches the hub's live database file**: it works on a
  snapshot made with the SQLite backup API while the site keeps running.
- Use a **dedicated unprivileged account** on the hub that owns only the
  checkout, and a dedicated SSH key on the worker.

### Hub setup

1. Create an account (e.g. `metrikon`) and a checkout in `/srv/metrikon`:

   ```bash
   python3 -m venv .venv && .venv/bin/pip install -e '.[web,identity]'
   .venv/bin/metrikon init
   ```

2. Write `metrikon.toml` (see `metrikon.example.toml`): `[archive]`,
   `[paths]`, and `[web] auth_mode` / `public_url`.
3. Secrets go into `/srv/metrikon/metrikon.env` (`chmod 600`), never into
   `metrikon.toml` or git:

   ```
   METRIKON_AUTH_MODE=invite
   METRIKON_LLM_API_KEY=...        # only if [cloud] base_url is set
   ```

4. Edit `deploy/hub/metrikon.service` (`User=`, `/srv/metrikon`), optionally
   create `deploy/hub/Caddyfile` from `Caddyfile.example`, then run
   `sh deploy/hub/install-root.sh` (it uses `sudo`; note that it replaces
   `/etc/caddy/Caddyfile`, keeping a timestamped backup).
5. Nightly identity resolution, GEDCOM export, optional Gramps Web
   re-import and backup: install `deploy/hub/crontab.example` with
   `crontab -e`.

### Worker setup

1. Checkout and environments as on the hub, plus the HTR environment and
   models (`metrikon models --download`).
2. SSH key for the hub account. Accept the host key once interactively --
   with `BatchMode=yes` an unknown host key is an error, not a prompt:

   ```bash
   ssh-keygen -t ed25519 -f ~/.ssh/metrikon
   ssh-copy-id -i ~/.ssh/metrikon.pub metrikon@hub.example.org
   ssh metrikon@hub.example.org true
   ```

   (Add a `Host` entry with `IdentityFile ~/.ssh/metrikon` to
   `~/.ssh/config`.)

3. `metrikon.toml` on the worker: a copy of the hub's file (the archive
   settings must match) plus

   ```toml
   [remote]
   hub = "metrikon@hub.example.org"     # or env METRIKON_HUB
   hub_dir = "/srv/metrikon"            # or env METRIKON_HUB_DIR
   # worker_name = "gpu-box"            # default: host name
   # hub_python = ".venv/bin/python"    # relative to hub_dir
   ```

4. Seed the worker's local database (used by the local review mirror) from
   a hub snapshot. Both copies must grow from the same snapshot: decisions
   made before the split are matched by a uid derived from their id.

   ```bash
   ssh metrikon@hub.example.org 'cd /srv/metrikon && .venv/bin/python -m metrikon.cli snapshot data/seed.db'
   rsync metrikon@hub.example.org:/srv/metrikon/data/seed.db data/archive.db
   ```

5. Start the services.
   - **macOS:** `sh deploy/worker/install-agents.sh` installs three launchd
     agents -- `org.metrikon.worker` (job runner), `org.metrikon.mirror`
     (local review queue on `http://127.0.0.1:8848`, works offline) and
     `org.metrikon.sync` (exchanges human decisions with the hub every
     minute). Logs: `~/Library/Logs/org.metrikon.*.log`.
   - **Linux:** run `metrikon worker --loop` and `metrikon sync --loop`
     under a supervisor that restarts them (a systemd user unit with
     `Restart=always`, or tmux).

### Using the queue

```bash
metrikon job add segment                 # on the hub
metrikon job add htr --priority 5        # higher = earlier
metrikon job list                        # recent jobs + all job kinds
```

Owners can pause the queue and cancel the running job in the web UI. A job
cancelled by the owner returns to the queue together with whatever it had
computed, so resumable runs (HTR, layers, sweeps) do not start over. After a
worker crash or reboot, jobs left `running` under its name are requeued
automatically. A job whose data could not be pulled is retried a few times
before it is marked failed.

Extra job kinds can be declared without code changes:

```toml
[remote.jobs.finetune-mine]
args = ["finetune", "--base", "trocr-kurrent", "--out", "models/ft/mine", "--group", "kurrent"]
tables = []          # machine tables to return
dirs = ["lines"]     # data directories to return
```

The worker must know a kind too, so keep `[remote.jobs]` identical on both.

### Keeping code in sync

Hub and worker must run the same code: a job computed with an older formula
is the worst kind of error, because nobody notices. With
`[remote] pull_code = true` the worker mirrors `metrikon/`, `config/`,
`tests/`, `deploy/`, `docs/`, `pyproject.toml` and `README.md` from the hub
every 5 minutes and right before each job (rsync `--delete`), then exits so
its supervisor restarts it with the new code. Enable it only on a worker
that is a pure executor, **never on a development checkout** -- local edits
would be overwritten. Otherwise update both sides yourself (e.g. `git pull`).

---

## Exposing the review UI safely

**Rule: in production the app listens on `127.0.0.1` only** and is reached
exclusively through a reverse proxy that terminates TLS. `metrikon serve`
reads the mode from `--mode`, `METRIKON_AUTH_MODE` or `[web] auth_mode`:

| mode     | who is the reviewer                           | use for                        |
|----------|-----------------------------------------------|--------------------------------|
| `invite` | personal link, token kept in an HttpOnly cookie | public site behind any TLS proxy |
| `header` | e-mail set by an authenticating proxy          | Cloudflare Access and similar  |
| `lan`    | name typed by the reviewer, optional shared token | trusted home network       |
| `dev`    | one fixed user (`--dev-user`), loopback only   | yourself                       |

In `invite` and `header` mode uvicorn trusts `X-Forwarded-*` headers only
from `127.0.0.1`, so cookies get the `Secure` flag behind HTTPS.

### Option A: invite links behind Caddy (simplest)

1. `cp deploy/hub/Caddyfile.example deploy/hub/Caddyfile`, replace
   `review.example.org` with your domain, install with
   `sh deploy/hub/install-root.sh`. Caddy obtains the certificate itself.
2. Set `[web] public_url = "https://review.example.org"`.
3. Create links:

   ```bash
   metrikon invite add "Anna Kowalska"            # reviewer
   metrikon invite add "Jan Nowak" --owner        # can also control compute
   metrikon invite list
   metrikon invite revoke 3
   ```

   Opening the link moves the token into a cookie and removes it from the
   address bar (so it does not end up in history or screenshots). Send each
   link only to its person; revoke it if it leaks.

### Option B: trusted header from an authenticating proxy

Here the proxy does the login (e.g. Cloudflare Access with one-time e-mail
codes) and passes the user's e-mail in a header (`[web] auth_header`,
default `Cf-Access-Authenticated-User-Email`). The app believes whatever
that header says.

**Why the app must listen on 127.0.0.1:** anyone who can reach the app's port
without passing through the proxy -- another machine on the LAN, a container
on the same network, a public reverse proxy without login -- can send
`Cf-Access-Authenticated-User-Email: owner@example.org` and become that
person. Listening on loopback makes the proxy the only way in;
`metrikon serve --mode header` refuses any other address. For the same
reason, do not also publish the app through an ordinary public proxy (the
example Caddyfile strips this header, so such a route fails closed), and run
the hub on a machine whose local accounts you trust.

With Cloudflare, use a tunnel -- an outbound connection, no open port:

```bash
cloudflared tunnel login
cloudflared tunnel create metrikon
cloudflared tunnel route dns metrikon review.example.org
```

`~/.cloudflared/config.yml`:

```yaml
tunnel: metrikon
credentials-file: /home/<you>/.cloudflared/<tunnel-id>.json
ingress:
  - hostname: review.example.org
    service: http://127.0.0.1:8848
  - service: http_status:404
```

In Cloudflare Zero Trust -> Access -> Applications, add an application for
`review.example.org` with a policy listing the reviewers' e-mails. Then run
`metrikon serve --mode header` (or set it in `metrikon.env`) and
`cloudflared tunnel run metrikon`.

Check before sending the link to anyone:

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://review.example.org/api/me   # redirect to the login
curl -s -o /dev/null -w "%{http_code}\n" http://<hub-lan-ip>:8848/           # must not answer
```

If the second command gets an answer, the app is not on loopback -- do not
share the link.

### Option C: local network only

```bash
metrikon serve --lan                  # anyone on the network
metrikon serve --lan --token S3CRET   # only with the link containing the token
```

Listens on `0.0.0.0`; the proxy header is ignored entirely, reviewers type
their own name, which signs their decisions. Use only on a network you
trust, never on a port forwarded from the internet.

---

## Backups

The irreplaceable part is the database: human decisions, transcriptions,
corrections. Everything machine-made can be recomputed; the original scans
should be kept safe separately (the zip files you ingested).

`deploy/hub/backup.sh [OUT_DIR]` writes a consistent copy (SQLite backup
API, safe while the site runs) of

- the database -> `archive.db`,
- `metrikon.toml`, `config/` and the knowledge notes (`[paths] knowledge`),
- GEDCOM exports from `data/export/`,
- optionally Gramps Web (`METRIKON_GRAMPS_CONTAINER=<container>`): tree,
  undo log, users and a Gramps XML export that opens in desktop Gramps.

Secrets (`metrikon.env`, API key files) are never copied.

A backup on the same disk protects against mistakes, not against losing the
machine. Set an off-site target:

```bash
METRIKON_BACKUP_OFFSITE=metrikon@backup.example.org:backups     # rsync
METRIKON_BACKUP_OFFSITE=rclone:<remote>:metrikon-backups        # rclone
```

`deploy/hub/nightly.sh` runs the backup every night into
`$METRIKON_BACKUP_DIR` (default `~/backups`) and keeps the newest
`$METRIKON_BACKUP_KEEP` (default 7).

**Restore:** stop the service, replace `data/archive.db` with the backup
copy, delete `data/archive.db-wal` and `data/archive.db-shm` if present,
start the service. Try a restore once on a spare machine -- an untested
backup is a hope, not a backup.

In hub + worker mode the hub is the copy to back up. Decisions made in a
worker's local mirror exist only there until `org.metrikon.sync` has
delivered them.
