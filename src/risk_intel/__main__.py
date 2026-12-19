"""Commands: ingest, serve, and status."""

from __future__ import annotations

import argparse
import logging
import sys

import uvicorn

from risk_intel import catalog
from risk_intel.config import Settings
from risk_intel.errors import ConfigError, IngestBusy
from risk_intel.ingest import load_pointer, run_ingest


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(
        prog="risk-intel",
        description="Local OSHA injury and illness server. It reads the data folder and serves a small API on this laptop.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest", help="Scan the data folder and refresh the search tables.")
    ingest.add_argument("--force", action="store_true", help="Reread every file, including ones already imported.")
    sub.add_parser("serve", help="Start the local web app and API.")
    sub.add_parser("status", help="Show which files have been imported.")

    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2

    if args.command == "ingest":
        try:
            report = run_ingest(settings, force=args.force)
        except IngestBusy as exc:
            print(exc)
            return 0
        for line in report.messages:
            print(line)
        print(
            f"Converted {report.converted}, skipped {report.skipped}, "
            f"restored {report.restored}, unsupported {report.unsupported}, errors {report.errors}."
        )
        return 1 if report.errors else 0

    if args.command == "status":
        _print_status(settings)
        return 0

    _serve(settings)
    return 0


def _print_status(settings: Settings) -> None:
    rows = catalog.list_sources(settings)
    pointer = load_pointer(settings)
    if pointer:
        summary = (pointer.get("summary_300a") or {}).get("rows", 0)
        cases = (pointer.get("case_detail") or {}).get("rows", 0)
        print(f"Search tables ready. Form 300A rows: {summary}. Case rows: {cases}.")
    else:
        print("Search tables have not been built. Run: python -m risk_intel ingest")
    if not rows:
        print("No files have been scanned.")
        return
    for row in rows:
        count = row["row_count"] if row["row_count"] is not None else "-"
        print(f"{row['status']:12} {str(count):>10}  {row['rel_path']}")
        if row["message"]:
            print(f"             {row['message']}")


def _serve(settings: Settings) -> None:
    key = settings.ensure_api_key()
    host = settings.host
    print(f"Risk Intel   http://{host}:{settings.port}")
    from risk_intel.api import _lan_base_urls

    for url in _lan_base_urls(settings.port):
        print(f"Private      {url}")
    print("No HTTPS address. Other agents use the private address above.")
    print(f"API key      {key}")
    print(f"Data folder  {settings.data_dir}")
    print(f"Memory cap   {settings.memory_limit}, {settings.threads} thread(s)")
    if host in {"0.0.0.0", "::"}:
        print("Listening on all interfaces. Other computers need the API key.")
    print("Press Ctrl+C to stop.")
    uvicorn.run(
        "risk_intel.api:create_app",
        factory=True,
        host=host,
        port=settings.port,
        workers=1,
        limit_concurrency=8,
        timeout_keep_alive=5,
        log_level="info",
    )


if __name__ == "__main__":
    raise SystemExit(main())
