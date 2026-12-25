# Quick Start

## Docker / TrueNAS

See **[DOCKER.md](DOCKER.md)** for container deployment. Short version:

```bash
cp .env.example .env
$EDITOR .env            # paste DISCORD_TOKEN
docker compose up -d --build
docker compose logs -f clawy
```

TrueNAS users: use `docker-compose.truenas.yml` and configure everything via
environment variables in the Apps UI — no file editing needed. Strata on the
NAS is supported too: set `LLM_BACKEND=strata` (see README §3.1).

---

## Local install — Linux / macOS

After extracting the zip, run:

```bash
bash install.sh
```

The installer will automatically:
- Fix its own executable permissions
- Fix start.sh executable permissions
- Create the virtual environment (Python 3.13)
- Install all dependencies (runtime + pytest via `requirements-dev.txt`)

If you get "Permission denied", just run it with `bash` explicitly (shown above).

After installation:
```bash
./start.sh
```

## Local install — Windows

```
install.bat
```

No permission issues on Windows.

---

## First commands to try

Once Clawy is online and joined to your server:

- `!help` — list all available commands grouped by function
- `!help <command>` — details for any specific command
- `!diag` — health check: Ollama reachable, current model, mode, gating state
- `!perms` — confirm Clawy has the Discord permissions she needs in a channel

**Full documentation:** See `README.md` (local install) or `DOCKER.md` (containers).
