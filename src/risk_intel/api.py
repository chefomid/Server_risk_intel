"""HTTP API and the local browser app."""

from __future__ import annotations

import hmac
import json
import socket
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from risk_intel import __version__, catalog
from risk_intel.config import Settings
from risk_intel.errors import ApiError
from risk_intel.guide import guide_markdown, mcp_tools, operations_from_openapi
from risk_intel.ingest import read_status, spawn_ingest
from risk_intel.schema import (
    CASE_FIELDS,
    DATASET_LABELS,
    ESTABLISHMENT_TYPE,
    HOURS_PER_RATE_BASE,
    INCIDENT_OUTCOME,
    INCIDENT_TYPE,
    NAICS2,
    RATE_MIN_HOURS,
    SIZE_LABELS,
    STATE_NAMES,
    SUMMARY_FIELDS,
)
from risk_intel.store import CASE_SORTS, SUMMARY_SORTS, Filters, Warehouse, decode_company_cursor

STATIC_DIR = Path(__file__).resolve().parent / "static"


class RateLimiter:
    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self.lock:
            recent = self.hits[key]
            while recent and now - recent[0] > 60:
                recent.popleft()
            if len(recent) >= self.per_minute:
                retry = max(1, int(60 - (now - recent[0])) + 1)
                return False, retry
            recent.append(now)
            return True, 0


class NoStoreStatic(StaticFiles):
    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store"
        return response


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    api_key = settings.ensure_api_key()
    app = FastAPI(
        title="Risk Intel",
        version=__version__,
        description=(
            "Local API for OSHA Injury Tracking Application files. "
            "Rates come from Form 300A summaries. Case rows are individual incidents: "
            "do not sum hours or employee counts across cases, because those establishment "
            "totals repeat on every incident."
        ),
        docs_url="/docs",
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.api_key = api_key
    app.state.warehouse = Warehouse(settings)
    app.state.limiter = RateLimiter(settings.rate_per_min)

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_methods=["GET", "POST"],
            allow_headers=["X-API-Key", "Content-Type"],
        )

    @app.exception_handler(ApiError)
    async def api_error(_request: Request, exc: ApiError):
        headers = {}
        if exc.retry_after is not None:
            headers["Retry-After"] = str(exc.retry_after)
        return JSONResponse(
            status_code=exc.status,
            content={"error": exc.error, "message": exc.message},
            headers=headers,
        )

    @app.middleware("http")
    async def protect(request: Request, call_next):
        started = time.perf_counter()
        if request.url.path.startswith("/api/"):
            client = request.client.host if request.client else "local"
            allowed, retry_after = request.app.state.limiter.allow(client)
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={"error": "rate_limited", "message": "Too many requests. Wait a minute and try again."},
                    headers={"Retry-After": str(retry_after)},
                )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Elapsed-Ms"] = str(int((time.perf_counter() - started) * 1000))
        if request.url.path.startswith("/api/") or request.url.path in {"/health", "/session"}:
            response.headers["Cache-Control"] = "no-store"
        return response

    def require_key(request: Request, x_api_key: str | None = Header(default=None)) -> None:
        supplied = x_api_key or ""
        if not supplied or not hmac.compare_digest(supplied, request.app.state.api_key):
            raise ApiError(401, "unauthorized", "Send the X-API-Key header.")

    def warehouse(request: Request) -> Warehouse:
        return request.app.state.warehouse

    @app.get("/health")
    def health(request: Request):
        pointer_ready = request.app.state.warehouse.ready()
        from risk_intel.ingest import load_pointer

        pointer = load_pointer(request.app.state.settings) or {}
        summary = pointer.get("summary_300a") or {}
        cases = pointer.get("case_detail") or {}
        return {
            "status": "ok",
            "version": __version__,
            "ready": pointer_ready,
            "summary_rows": summary.get("rows", 0),
            "case_rows": cases.get("rows", 0),
        }

    @app.get("/session")
    def session(request: Request):
        host = request.client.host if request.client else ""
        if host not in {"127.0.0.1", "::1", "localhost"}:
            raise ApiError(403, "forbidden", "The API key is only handed out on this computer.")
        settings = request.app.state.settings
        return {
            "api_key": request.app.state.api_key,
            "host": settings.host,
            "lan_base_urls": _lan_base_urls(settings.port),
        }

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})

    app.mount("/static", NoStoreStatic(directory=STATIC_DIR), name="static")

    @app.get("/api/v1/meta", dependencies=[Depends(require_key)])
    def meta(request: Request, store: Warehouse = Depends(warehouse)):
        facets = store.facets()
        return {
            "version": __version__,
            "summary_fields": [field.name for field in SUMMARY_FIELDS],
            "case_fields": [field.name for field in CASE_FIELDS],
            "endpoints": _endpoint_list(request.app),
            "years": facets["years"],
            "states": [{"code": code, "name": STATE_NAMES.get(code, code)} for code in facets["states"]],
            "codes": {
                "establishment_type": ESTABLISHMENT_TYPE,
                "size": SIZE_LABELS,
                "incident_outcome": INCIDENT_OUTCOME,
                "type_of_incident": INCIDENT_TYPE,
                "naics2": NAICS2,
            },
            "rate_min_hours": RATE_MIN_HOURS,
            "rate_base_hours": HOURS_PER_RATE_BASE,
            "sorts": {"summaries": list(SUMMARY_SORTS), "cases": list(CASE_SORTS)},
            "page_max": 100,
            "notes": [
                "Drop a new CSV or ZIP into the data folder, including a subfolder, and scan again. A file is recognized from its columns, so the name can change as long as the layout matches.",
                "TRIR is (deaths + days-away cases + job-transfer cases + other recordable cases) × 200,000 / hours worked. DART leaves out deaths and other recordable cases.",
                "A filing's own TRIR is blank when hours worked are under 20,000. Pooled rates still use every included filing that has positive hours.",
                "quality=basic leaves out filings with impossible hours or case counts. quality=all returns them.",
                "Case files repeat the establishment's hours and employees on every incident. Never sum those two fields across case rows.",
                "If the same submission id and year are in more than one file, the file imported most recently is kept.",
                "Company profile and search responses include a name schedule (every company_name filed under that employer key). Filings and cases return every stored column for the same employer_key.",
            ],
        }

    @app.get("/api/v1/guide.md", dependencies=[Depends(require_key)])
    def api_guide(request: Request):
        settings = request.app.state.settings
        text = guide_markdown(
            operations_from_openapi(request.app.openapi()),
            base_url=str(request.base_url),
            api_key=request.app.state.api_key,
            rate_per_min=settings.rate_per_min,
            summary_rows=_pointer_rows(request, "summary_300a"),
            case_rows=_pointer_rows(request, "case_detail"),
            listen_host=settings.host,
            lan_base_urls=_lan_base_urls(settings.port),
        )
        return Response(
            content=text,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="risk-intel-api-guide.md"'},
        )

    @app.get("/api/v1/mcp/tools", dependencies=[Depends(require_key)])
    def api_tools(request: Request):
        payload = mcp_tools(operations_from_openapi(request.app.openapi()))
        return Response(
            content=json.dumps(payload, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="risk-intel-mcp-tools.json"'},
        )

    @app.get("/api/v1/catalog", dependencies=[Depends(require_key)])
    def file_catalog(request: Request):
        rows = []
        for row in catalog.list_sources(request.app.state.settings):
            columns = []
            if row.get("columns_json"):
                import json

                columns = json.loads(row["columns_json"])
            rows.append(
                {
                    "file": row["rel_path"],
                    "dataset": row["dataset"],
                    "dataset_label": DATASET_LABELS.get(row["dataset"] or "", None),
                    "status": row["status"],
                    "rows": row["row_count"],
                    "size_bytes": row["size_bytes"],
                    "ingested_at": row["ingested_at"],
                    "message": row["message"],
                    "column_count": len(columns),
                    "columns": columns,
                }
            )
        from risk_intel.ingest import load_pointer

        pointer = load_pointer(request.app.state.settings) or {}
        serving_labels = {
            **DATASET_LABELS,
            "employer_accounts": "Employer accounts (EIN master)",
            "employer_names": "Employer name schedule",
        }
        serving = {}
        for name in ("summary_300a", "case_detail", "employer_accounts", "employer_names"):
            info = pointer.get(name)
            serving[name] = {
                "ready": bool(info),
                "rows": (info or {}).get("rows", 0),
                "label": serving_labels.get(name, name),
            }
        return {
            "data_dir": _display_dir(request.app.state.settings),
            "files": rows,
            "serving": serving,
            "scan": read_status(request.app.state.settings),
        }

    @app.get("/api/v1/ingest/status", dependencies=[Depends(require_key)])
    def ingest_status(request: Request):
        return read_status(request.app.state.settings)

    @app.post("/api/v1/ingest", dependencies=[Depends(require_key)])
    def start_scan(request: Request, force: bool = False):
        if not request.app.state.settings.data_dir.is_dir():
            raise ApiError(400, "no_data_dir", "The data folder does not exist.")
        try:
            state = spawn_ingest(request.app.state.settings, force=force)
        except OSError as exc:
            raise ApiError(500, "scan_failed", "The scan could not be started.") from exc
        code = 202 if state == "started" else 200
        return JSONResponse(status_code=code, content={"status": state})

    @app.get("/api/v1/stats/dashboard", dependencies=[Depends(require_key)])
    def dashboard(filters: Filters = Depends(_filters), store: Warehouse = Depends(warehouse)):
        return store.aggregates(filters)

    @app.get("/api/v1/stats/overview", dependencies=[Depends(require_key)])
    def overview(filters: Filters = Depends(_filters), store: Warehouse = Depends(warehouse)):
        payload = store.aggregates(filters)
        return {"ready": payload["ready"], "filters": payload["filters"], "data": payload["overview"], "cases": payload["cases"]}

    @app.get("/api/v1/stats/by-year", dependencies=[Depends(require_key)])
    def by_year(filters: Filters = Depends(_filters), store: Warehouse = Depends(warehouse)):
        payload = store.aggregates(filters)
        return {"ready": payload["ready"], "filters": payload["filters"], "data": payload["by_year"]}

    @app.get("/api/v1/stats/by-state", dependencies=[Depends(require_key)])
    def by_state(filters: Filters = Depends(_filters), store: Warehouse = Depends(warehouse)):
        payload = store.aggregates(filters)
        return {"ready": payload["ready"], "filters": payload["filters"], "data": payload["by_state"]}

    @app.get("/api/v1/stats/by-industry", dependencies=[Depends(require_key)])
    def by_industry(
        level: int = Query(2, ge=2, le=4),
        min_hours: int = Query(RATE_MIN_HOURS, ge=0, le=100_000_000),
        limit: int = Query(50, ge=1, le=200),
        filters: Filters = Depends(_filters),
        store: Warehouse = Depends(warehouse),
    ):
        return store.by_industry(filters, level, min_hours, limit)

    @app.get("/api/v1/summaries", dependencies=[Depends(require_key)])
    def summaries(
        sort: str = Query("year", pattern="^(year|name|state|deaths|recordable|trir|dart|hours|employees)$"),
        direction: str = Query("desc", pattern="^(asc|desc)$"),
        limit: int = Query(25, ge=1, le=100),
        offset: int = Query(0, ge=0, le=5000),
        filters: Filters = Depends(_filters),
        store: Warehouse = Depends(warehouse),
    ):
        return store.list_summaries(filters, sort, direction, limit, offset)

    @app.get("/api/v1/summaries/{row_id}", dependencies=[Depends(require_key)])
    def summary_detail(
        row_id: int,
        year: int | None = Query(default=None, ge=2000, le=2100),
        store: Warehouse = Depends(warehouse),
    ):
        return store.get_summary(row_id, year)

    @app.get("/api/v1/cases", dependencies=[Depends(require_key)])
    def cases(
        sort: str = Query("date", pattern="^(date|year|name|state|outcome)$"),
        direction: str = Query("desc", pattern="^(asc|desc)$"),
        limit: int = Query(25, ge=1, le=100),
        offset: int = Query(0, ge=0, le=5000),
        filters: Filters = Depends(_filters),
        store: Warehouse = Depends(warehouse),
    ):
        return store.list_cases(filters, sort, direction, limit, offset)

    @app.get("/api/v1/cases/{row_id}", dependencies=[Depends(require_key)])
    def case_detail(
        row_id: int,
        year: int | None = Query(default=None, ge=2000, le=2100),
        store: Warehouse = Depends(warehouse),
    ):
        return store.get_case(row_id, year)

    @app.get(
        "/api/v1/companies",
        dependencies=[Depends(require_key)],
        operation_id="find_companies",
    )
    def find_companies(
        q: str = Query(min_length=2, max_length=80),
        store: Warehouse = Depends(warehouse),
    ):
        return store.find_companies(q)

    @app.get(
        "/api/v1/companies/profile",
        dependencies=[Depends(require_key)],
        operation_id="get_company",
    )
    def company_profile(
        key: str | None = Query(default=None, min_length=5, max_length=200, pattern=r"^(ein:[0-9]{1,20}|name:[A-Z0-9 ]{0,180})$"),
        q: str | None = Query(default=None, min_length=2, max_length=80),
        quality: str = Query("basic", pattern="^(all|basic)$"),
        store: Warehouse = Depends(warehouse),
    ):
        _one_company_selector(key, q)
        return store.company_profile(key, quality, q)

    @app.get(
        "/api/v1/companies/filings",
        dependencies=[Depends(require_key)],
        operation_id="list_company_filings",
    )
    def company_filings(
        key: str | None = Query(default=None, min_length=5, max_length=200, pattern=r"^(ein:[0-9]{1,20}|name:[A-Z0-9 ]{0,180})$"),
        q: str | None = Query(default=None, min_length=2, max_length=80),
        cursor: str | None = Query(default=None, max_length=4000, pattern=r"^[A-Za-z0-9_-]+$"),
        limit: int = Query(100, ge=1, le=100),
        quality: str = Query("basic", pattern="^(all|basic)$"),
        store: Warehouse = Depends(warehouse),
    ):
        decoded = decode_company_cursor(cursor)
        _one_company_selector(key, q, decoded)
        return store.company_filings(key, decoded, limit, quality, q)

    @app.get(
        "/api/v1/companies/cases",
        dependencies=[Depends(require_key)],
        operation_id="list_company_cases",
    )
    def company_cases(
        key: str | None = Query(default=None, min_length=5, max_length=200, pattern=r"^(ein:[0-9]{1,20}|name:[A-Z0-9 ]{0,180})$"),
        q: str | None = Query(default=None, min_length=2, max_length=80),
        cursor: str | None = Query(default=None, max_length=4000, pattern=r"^[A-Za-z0-9_-]+$"),
        limit: int = Query(100, ge=1, le=100),
        store: Warehouse = Depends(warehouse),
    ):
        decoded = decode_company_cursor(cursor)
        _one_company_selector(key, q, decoded)
        return store.company_cases(key, decoded, limit, q)

    return app


def _one_company_selector(key: str | None, text: str | None, cursor: dict | None = None) -> None:
    if key and text:
        raise ApiError(422, "bad_query", "Send either key or q, not both.")
    if cursor and cursor.get("keys"):
        return
    if not key and not text:
        raise ApiError(422, "bad_query", "Send key, q, or a cursor from a search page.")


def _lan_base_urls(port: int) -> list[str]:
    urls = []
    seen = set()
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    for info in infos:
        ip = info[4][0]
        if ip in seen or not _private_ipv4(ip):
            continue
        seen.add(ip)
        urls.append(f"http://{ip}:{port}")
    return urls


def _private_ipv4(ip: str) -> bool:
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        first = int(parts[0])
        second = int(parts[1])
    except ValueError:
        return False
    if first == 10:
        return True
    if first == 172 and 16 <= second <= 31:
        return True
    return first == 192 and second == 168


def _endpoint_list(app: FastAPI) -> list[dict]:
    listed = []
    for operation in operations_from_openapi(app.openapi()):
        listed.append(
            {
                "method": operation["method"],
                "path": operation["path"],
                "purpose": operation["purpose"],
                "parameters": [
                    {"name": item["name"], "in": item["in"], "required": item["required"]}
                    for item in operation["parameters"]
                    if item["name"].replace("_", "-") != "x-api-key"
                ],
            }
        )
    return listed


def _pointer_rows(request: Request, dataset: str) -> int:
    from risk_intel.ingest import load_pointer

    pointer = load_pointer(request.app.state.settings) or {}
    info = pointer.get(dataset) or {}
    return int(info.get("rows") or 0)


def _filters(
    year: int | None = Query(default=None, ge=2000, le=2100),
    state: str | None = Query(default=None, pattern="^[A-Za-z]{2}$"),
    naics: str | None = Query(default=None, pattern="^[0-9]{2,6}$"),
    q: str | None = Query(default=None, min_length=2, max_length=80),
    zip_code: str | None = Query(default=None, alias="zip", pattern="^[0-9]{5}$"),
    establishment_id: str | None = Query(default=None, pattern="^[A-Za-z0-9-]{1,40}$"),
    size: str | None = Query(default=None, pattern="^(1|2|3|21|22)$"),
    establishment_type: str | None = Query(default=None, pattern="^[123]$"),
    quality: str = Query("basic", pattern="^(all|basic)$"),
    min_hours: int | None = Query(default=None, ge=0, le=100_000_000),
    date_from: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_to: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    incident_outcome: str | None = Query(default=None, pattern="^[1-4]$"),
    type_of_incident: str | None = Query(default=None, pattern="^[1-6]$"),
    deep: bool = False,
) -> Filters:
    return Filters(
        year=year,
        state=state.upper() if state else None,
        naics=naics,
        q=q,
        zip_code=zip_code,
        establishment_id=establishment_id,
        size=size,
        establishment_type=establishment_type,
        quality=quality,
        min_hours=min_hours,
        date_from=date_from,
        date_to=date_to,
        incident_outcome=incident_outcome,
        type_of_incident=type_of_incident,
        deep=deep,
    )


def _display_dir(settings: Settings) -> str:
    try:
        return settings.data_dir.resolve().relative_to(settings.root.resolve()).as_posix()
    except ValueError:
        return str(settings.data_dir)
