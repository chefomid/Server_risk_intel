# Risk Intel

Local server for OSHA ITA injury and illness data (Form 300A summaries and case detail). It ingests CSV/ZIP files from a `data/` folder, builds DuckDB-backed search tables in `warehouse/`, and exposes a browser UI plus JSON API (company search by EIN, filings, incidents).

## Quick start (this machine)

```powershell
.\run.ps1 serve
```

First time, import data:

```powershell
.\run.ps1 ingest
```

Put OSHA files in `data/` (or subfolders), then run `ingest` again when you add files.

API key: printed on `serve`, or read from `warehouse/api_key` unless you set `RISK_INTEL_API_KEY`.

## Environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `RISK_INTEL_ROOT` | repo root | Project root |
| `RISK_INTEL_DATA_DIR` | `data/` | CSV/ZIP source files |
| `RISK_INTEL_WAREHOUSE` | `warehouse/` | Parquet, SQLite catalog, serving tables |
| `RISK_INTEL_API_KEY` | (auto file) | Required on read-only hosts (Vercel); no file write |
| `RISK_INTEL_HOST` | `127.0.0.1` | Bind address (`0.0.0.0` for LAN) |
| `RISK_INTEL_PORT` | `8080` | HTTP port |
| `RISK_INTEL_MEMORY` | `1280MB` | DuckDB memory cap |
| `RISK_INTEL_THREADS` | `2` | DuckDB threads (max 3) |
| `RISK_INTEL_CORS` | (empty) | Comma-separated allowed origins |

## GitHub

Git is not required to run the app, but you need it to publish the repo.

1. Install [Git for Windows](https://git-scm.com/download/win) and restart your terminal.
2. Create an empty repository on [GitHub](https://github.com/new) (no README license if you already have this one).
3. From this folder:

```powershell
git init
git add .
git commit -m "Initial commit: Risk Intel OSHA server"
git branch -M main
git remote add origin https://github.com/YOUR_USER/YOUR_REPO.git
git push -u origin main
```

**What is not pushed** (see `.gitignore`): `warehouse/api_key` only (set `RISK_INTEL_API_KEY` on the host). `.venv` and `.env` stay local.

The **database** in `warehouse/` (`catalog.sqlite`, `parquet/`, `serving/` including EIN employer tables) and raw files in `data/` are on **Git LFS**. Cloud deploy after clone:

```bash
git lfs install && git lfs pull
export RISK_INTEL_API_KEY='your-secret'
pip install .
python -m risk_intel serve
```

Serving is pre-built; you do not need to run ingest unless you change `data/`.

## Deployment: Vercel vs container hosts

This app is a **stateful** Python service: DuckDB, multi‑hundred‑MB parquet serving files, background **ingest** subprocess, and writes under `warehouse/`. That fits a **container or VM with a persistent disk**, not a typical serverless-only setup.

### Recommended: Docker (Railway, Render, Fly.io, Cloud Run with volume)

```bash
docker build -t risk-intel .
docker run --rm -p 8080:8080 ^
  -e RISK_INTEL_API_KEY=your-secret-key ^
  -v "%CD%\data:/app/data" ^
  -v "%CD%\warehouse:/app/warehouse" ^
  risk-intel
```

Run ingest inside the container (or on the host sharing the same `warehouse` volume) before serving:

```bash
docker run --rm -v "%CD%\data:/app/data" -v "%CD%\warehouse:/app/warehouse" risk-intel ingest
```

On Railway / Render: connect the GitHub repo, use the **Dockerfile**, add a **persistent volume** mounted at `/app/warehouse` (and optionally `/app/data`), set `RISK_INTEL_API_KEY`, expose port `8080`.

### Vercel (possible but limited)

[`app.py`](app.py) and [`vercel.json`](vercel.json) wire the FastAPI ASGI app for Vercel’s Python runtime.

**Limitations you should expect:**

- **No durable disk** — each invocation gets ephemeral storage. Your local `warehouse/` (hundreds of MB of parquet) is **not** deployed (see `.vercelignore`). The API will show `ready: false` unless you ship serving data another way (e.g. download from S3/R2 on cold start — not built in yet).
- **Ingest** (`POST /api/v1/ingest`) spawns a subprocess and scans `data/` — unreliable or disallowed on serverless.
- **Timeouts and memory** — large DuckDB queries can exceed function limits.
- **Must set** `RISK_INTEL_API_KEY` in the Vercel project; the app cannot create `warehouse/api_key` on a read-only filesystem.

**If you still use Vercel:** import the GitHub repo in the Vercel dashboard, set environment variables, and treat it as a **read-only API demo** until serving parquet lives on external storage. For a full copy of your OSHA warehouse on the public internet, use Docker + volume instead.

Vercel env example:

- `RISK_INTEL_API_KEY` = long random secret
- `RISK_INTEL_WAREHOUSE` = `/tmp/warehouse` (ephemeral unless you add sync)
- `RISK_INTEL_MEMORY` = `512MB` or `1024MB` (plan limits)

## Development

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e .
python -m unittest tests.test_pipeline -q
```

## License

Private / your choice — add a `LICENSE` file when you publish the GitHub repo.