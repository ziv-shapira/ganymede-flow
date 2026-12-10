# Deploying `gmd serve`

`gmd serve` is the part of ganymede-flow that stays up: it takes webhooks, starts scheduled runs, answers the
[HTTP API](http-api.md) and serves the [approval page](approvals.md). This page shows how to run it on a server,
in a container or under systemd. The files are in the [`deploy/`](../deploy) folder.

Whichever way you run it, the same four things matter:

1. **State is the journal.** Keep it on a disk that survives restarts (a Docker volume, a server folder, or a
   PostgreSQL database; see [journal.md](journal.md)). Runs that were in progress, or waiting for a person, pick up
   where they were on the next start.
2. **Secrets come from the environment**, never from `ganymede.toml` or the image: the model key
   (`ANTHROPIC_API_KEY`), the admin token (`GANYMEDE_SERVE_TOKEN`), an approver token if people answer runs
   (`GANYMEDE_APPROVER_TOKEN`), and the variables your `[[serve.notify]]` and `[[serve.hooks]]` entries name.
   If you do not set an admin token, `gmd serve` makes one up and writes it to `.ganymede/admin-token`, which
   is no use in a container: always set your own.
3. **Put TLS in front.** The server speaks plain HTTP and has no rate limiting. Publish its port to a reverse
   proxy, not to the internet.
4. **Set `public_url`** in `[serve]` (for example `public_url = "https://flows.example.com"`) so notifications
   can link to the approval page.

Stopping the server with SIGTERM (what `docker stop`, `docker compose down` and systemd send) shuts it down the
same way Ctrl+C does: the notifier gets a few seconds to deliver what it has, and runs still working are left
resumable.

## Docker

Copy `deploy/Dockerfile`, `deploy/docker-compose.yml` and `deploy/.dockerignore` into your project folder (the
one with `ganymede.toml`). Put your secrets in a `.env` file beside them and keep it out of version control:

```
ANTHROPIC_API_KEY=...
GANYMEDE_SERVE_TOKEN=...
GANYMEDE_APPROVER_TOKEN=...
```

```powershell
docker compose up -d --build
docker compose logs -f
```

What the image does:

- installs `ganymede-flow-cli` (the latest, or the one you pin with `--build-arg GMD_VERSION=1.4.0`), copies your
  project to `/srv/project` and runs as an unprivileged user;
- keeps the journal in the `/data` volume (`GANYMEDE_JOURNAL=/data/journal.db`);
- listens on `0.0.0.0:8787` inside the container. Compose publishes it on the host's `127.0.0.1` only;
- has a health check on [`GET /health`](http-api.md#get-health), so `docker ps` shows `healthy`.

To use PostgreSQL instead of a file, add `pip install "ganymede-flow[postgres]"` to the Dockerfile and set
`GANYMEDE_JOURNAL` to a `postgresql://` URL in your environment. Several containers can then serve the same
project from one database: each run is worked on by one of them at a time, and the runs of a container that
dies are picked up by another about 30 seconds later ([who is working on a run](journal.md#who-is-working-on-a-run)).

Tools written in Python run inside the image as they do anywhere else, as long as their libraries are installed
in it. Tools written for Node need Node in the image, which this one does not include; start from an image that
has both if you use them.

## systemd

`deploy/ganymede-flow.service` is a unit for a Linux server without Docker. The comments at the top of the file list
the commands to create the user, copy the project, store the secrets in a file only its owner can read,
and enable the service. It keeps the journal in `/var/lib/ganymede-flow`.

## A reverse proxy with TLS

Any proxy works. With [Caddy](https://caddyserver.com), which gets the certificate for you:

```
flows.example.com {
    reverse_proxy 127.0.0.1:8787
}
```

Send everything through it, including `/approve`, `/hooks/...` and `/health`. Point webhook senders at
`https://flows.example.com/hooks/NAME`. If you want to keep the API private and expose only what people outside
need, forward just `/approve*`, the `GET /runs/{id}`, `POST /runs/{id}/approve` and `POST /runs/{id}/answer`
endpoints the page uses, and `/hooks/*`, and give people the approver token rather than the admin one.

Server-sent events (`/runs/{id}/stream`) are long-lived responses: turn response buffering off for that path if
your proxy buffers by default (in nginx, `proxy_buffering off`).

## Before you go live

- `gmd doctor` and `gmd serve` print what is missing at start-up and refuse to start on a bad configuration, so
  start it once with `docker compose up` (no `-d`) and read the output.
- `curl https://flows.example.com/health` answers `{"status": "ok", ...}` without a token.
- Start a run that waits for approval and open the link in the notification from your phone.
- Restart the container while a run waits and check that it is still there afterwards.
- Back up the journal like any other database. It holds your runs' inputs and results.
