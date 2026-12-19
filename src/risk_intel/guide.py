"""Developer guide and MCP tool metadata, built from the live OpenAPI schema."""

from __future__ import annotations

import re

from risk_intel.schema import CASE_FIELDS, SUMMARY_FIELDS

HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")

PURPOSES = {
    "GET /": "The local browser app.",
    "GET /health": "Server is up. No key required.",
    "GET /session": "The API key, and only when the caller is this computer.",
    "GET /api/v1/meta": "Fields, code meanings, years and states on file, and every operation.",
    "GET /api/v1/catalog": "Every file the scanner has seen, including files it could not use.",
    "POST /api/v1/ingest": "Scan the data folder. Unchanged files are skipped unless force is true.",
    "GET /api/v1/ingest/status": "Whether a scan is running.",
    "GET /api/v1/stats/dashboard": "Overview, years, states, industries, and case counts in one call.",
    "GET /api/v1/stats/overview": "Pooled hours, cases, and rates from Form 300A.",
    "GET /api/v1/stats/by-year": "The same pool split by filing year.",
    "GET /api/v1/stats/by-state": "The same pool split by state.",
    "GET /api/v1/stats/by-industry": "The same pool split by NAICS prefix.",
    "GET /api/v1/summaries": "Form 300A filings, one row per establishment and year.",
    "GET /api/v1/summaries/{row_id}": "One filing, including address and illness columns.",
    "GET /api/v1/cases": "Individual incidents.",
    "GET /api/v1/cases/{row_id}": "One incident, including the narratives.",
    "GET /api/v1/companies": "Find employers by company name (name schedule) or establishment name. Each hit includes a name preview and name_count.",
    "GET /api/v1/companies/profile": "One employer, or every employer group for a search. Includes the full names array for that key. related is other EIN keys with the same folded name, not other spellings on this EIN.",
    "GET /api/v1/companies/filings": "Every Form 300A column for one employer key, or for every group from q. Follow next until it is null.",
    "GET /api/v1/companies/cases": "Every incident column for one employer key, or for every group from q. Follow next until it is null.",
    "GET /api/v1/guide.md": "This guide, as a Markdown download.",
    "GET /api/v1/mcp/tools": "One MCP-style tool definition for every operation.",
}

RULES = {
    "GET /api/v1/stats/overview": "Rates are pooled from Form 300A. Do not average establishment rates.",
    "GET /api/v1/stats/by-year": "Rates are pooled from Form 300A. Do not average establishment rates.",
    "GET /api/v1/stats/by-state": "Rates are pooled from Form 300A. Do not average establishment rates.",
    "GET /api/v1/stats/by-industry": "Rates are pooled from Form 300A. Do not average establishment rates.",
    "GET /api/v1/stats/dashboard": "Rates are pooled from Form 300A. Do not average establishment rates.",
    "GET /api/v1/cases": "Never sum hours or employees across case rows. Those establishment totals repeat on every incident.",
    "GET /api/v1/cases/{row_id}": "Never sum hours or employees across case rows. Read hours and employees from the Form 300A filing.",
    "GET /api/v1/companies": "Use the returned key for the profile, filings, and cases calls. names is a preview (up to 10); matched marks the name that matched q.",
    "GET /api/v1/companies/profile": "Rates are pooled from Form 300A inside each employer group. names lists every company_name recorded under that key. Do not add groups together or average their rates. A search with q returns every matching group, including rows with an EIN and rows with no EIN. related lists other keys that share the folded display name, not aliases on the same EIN.",
    "GET /api/v1/companies/filings": "A filing's own TRIR is blank under 20,000 hours. quality=basic hides impossible hours and case counts. quality=all returns them. Follow next until it is null. With q, that walk includes every group from the search.",
    "GET /api/v1/companies/cases": "Never sum hours or employees across case rows. Those establishment totals repeat on every incident. Follow next until it is null. With q, that walk includes every group from the search.",
    "GET /api/v1/summaries": "A filing's own TRIR is blank under 20,000 hours. quality=basic hides impossible hours and case counts. quality=all returns them.",
    "GET /api/v1/summaries/{row_id}": "Pass year when the same submission id was filed in more than one year.",
}

PARAM_HELP = {
    "year": "Filing year. On a detail call, pass it when the same id exists in more than one year.",
    "state": "Two-letter state or territory code.",
    "naics": "NAICS prefix, 2 to 6 digits.",
    "q": "Search text, 2 to 80 characters. Percent and underscore are not treated as wildcards. On company filings, cases, and profile, q pages every matching employer group, including rows with an EIN and rows with no EIN.",
    "zip": "Five-digit ZIP code.",
    "establishment_id": "Establishment id from the filing.",
    "size": "1 is under 20 employees, 2 is 20–249, 21 is 20–99, 22 is 100–249, 3 is 250 or more.",
    "establishment_type": "1 private industry, 2 state government, 3 local government.",
    "quality": "basic hides impossible hours and case counts. all returns every stored row.",
    "min_hours": "Keep filings with at least this many hours. Industry stats default to 20,000.",
    "date_from": "Incident date, inclusive, YYYY-MM-DD.",
    "date_to": "Incident date, inclusive, YYYY-MM-DD.",
    "incident_outcome": "1 death, 2 days away, 3 job transfer or restriction, 4 other recordable.",
    "type_of_incident": "1 injury, 2 skin disorder, 3 respiratory, 4 poisoning, 5 hearing loss, 6 other illness.",
    "deep": "When true, case search also looks through the narratives.",
    "level": "NAICS prefix length: 2, 3, or 4.",
    "limit": "Page size. Lists allow at most 100. Industry stats allow at most 200.",
    "offset": "Rows to skip. Maximum 5000. Filter instead of paging the whole table.",
    "sort": "Field to sort by. Allowed values are on the operation.",
    "direction": "asc or desc.",
    "force": "When true, reread every file instead of skipping unchanged ones.",
    "row_id": "Submission id for a filing, or the case record id.",
    "key": "Employer key from GET /api/v1/companies. ein: plus digits, or name: plus the folded company name.",
    "cursor": "Opaque page token from the previous response. Omit it for the first page. Follow next until it is null.",
    "x-api-key": "Send this value in the X-API-Key header.",
    "x_api_key": "Send this value in the X-API-Key header.",
}

DATA_RULES = [
    "Rates come from Form 300A only. TRIR is (deaths + days-away cases + job-transfer cases + other recordable cases) × 200,000 / hours worked. DART is (days-away cases + job-transfer cases) × 200,000 / hours worked. Deaths are not part of DART.",
    "Do not average establishment rates. Recompute a pool from summed cases and summed hours.",
    "A filing's own TRIR is blank when hours worked are under 20,000. Pooled rates still include that filing when hours are positive.",
    "quality=basic is the default and leaves out filings with impossible hours or case counts. quality=all returns them. The rows are stored either way.",
    "Never sum hours or employees across case rows. Those fields are the establishment totals repeated on every incident. Read them from the Form 300A filing.",
    "If the same submission id and year are in more than one file, the file imported most recently is kept.",
    "Form 300A files in this project cover 2016–2022 and partial 2025. Case detail covers 2023, 2024, and partial 2025. OSHA also publishes 2023 and 2024 Form 300A files; add those zips to the data folder and scan. OSHA did not publish case detail before 2023.",
    "Drop a new CSV or ZIP into the data folder, including a subfolder, and scan again. A file is recognized from its columns.",
]


def operations_from_openapi(schema: dict) -> list[dict]:
    used_names: set[str] = set()
    operations = []
    for path, path_item in schema.get("paths", {}).items():
        shared = [_resolve(schema, item) for item in path_item.get("parameters") or []]
        for method in HTTP_METHODS:
            operation = path_item.get(method)
            if not operation:
                continue
            raw_params = shared + [_resolve(schema, item) for item in operation.get("parameters") or []]
            parameters = [_parameter(schema, item) for item in raw_params]
            key = f"{method.upper()} {path}"
            purpose = PURPOSES.get(key) or operation.get("summary") or operation.get("description") or "Call this operation."
            rule = RULES.get(key)
            operations.append(
                {
                    "name": _tool_name(operation.get("operationId"), method, path, used_names),
                    "method": method.upper(),
                    "path": path,
                    "purpose": purpose,
                    "rule": rule,
                    "parameters": parameters,
                    "auth": _needs_key(parameters, path),
                }
            )
    return operations


def guide_markdown(
    operations: list[dict],
    *,
    base_url: str,
    api_key: str,
    rate_per_min: int,
    summary_rows: int,
    case_rows: int,
    listen_host: str = "127.0.0.1",
    lan_base_urls: list[str] | None = None,
) -> str:
    origin = base_url.rstrip("/")
    remote_urls = list(lan_base_urls or [])
    agent_base = remote_urls[0] if remote_urls else origin
    answering = listen_host in {"0.0.0.0", "::"}
    lines = [
        "# Risk Intel API",
        "",
        "## Address to give another agent",
        "",
        "There is no HTTPS address. Do not look for one, and do not use localhost from another computer.",
        "",
    ]
    if remote_urls:
        lines.extend(
            [
                f"The reachable address on this private network is `{agent_base}`.",
                "",
                "Give the other agent these two values:",
                "",
                "```",
                f"RISK_INTEL_BASE_URL={agent_base}",
                f"RISK_INTEL_API_KEY={api_key}",
                "```",
                "",
            ]
        )
        if answering:
            lines.append("This process is answering that private address. The other computer must be on the same network.")
        else:
            lines.append(
                "This process is only answering 127.0.0.1, so that private address refuses connections until you restart with `npm run dev:all`. That command listens on the private network. Allow inbound TCP 8080 on a private network when Windows asks."
            )
        lines.append("")
        if agent_base != origin:
            lines.append(f"Programs on this laptop can keep using `{origin}`.")
            lines.append("")
    else:
        lines.extend(
            [
                f"No private IPv4 address was found. On this computer the server is `{origin}`.",
                "",
                "```",
                f"RISK_INTEL_BASE_URL={origin}",
                f"RISK_INTEL_API_KEY={api_key}",
                "```",
                "",
            ]
        )
    lines.extend(
        [
        "## Credentials for the other application",
        "",
        "This server has one API key. There is no second key, no client secret, and no user login.",
        "",
        "Put these two values in the environment of the application that calls this server:",
        "",
        "```",
        f"RISK_INTEL_BASE_URL={agent_base}",
        f"RISK_INTEL_API_KEY={api_key}",
        "```",
        "",
        "Send the key on every `/api/` request:",
        "",
        "```http",
        f"X-API-Key: {api_key}",
        "```",
        "",
        "| Name | Value | Where to use it |",
        "| --- | --- | --- |",
        f"| Base URL for other agents | `{agent_base}` | The start of every request from another computer. There is no HTTPS address. |",
        f"| Base URL on this laptop | `{origin}` | Only for a program running on this computer. |",
        f"| `X-API-Key` | `{api_key}` | Request header on every `/api/` call. |",
        f"| `RISK_INTEL_API_KEY` | `{api_key}` | Same key, for the other application's environment. |",
        f"| `RISK_INTEL_BASE_URL` | `{agent_base}` | Same private address, for the other application's environment. |",
        "",
        "`GET /health` does not need the key. A missing or wrong key on `/api/` returns 401.",
        "",
        "The downloaded tool catalog describes the calls. It does not contain this key. Copy the key from this section.",
        "",
        "## Another computer",
        "",
        "Another computer cannot use localhost, because that name means itself. Use the private address at the top of this file.",
        "",
        "`npm run dev:all` listens on the private network. Set `RISK_INTEL_HOST=127.0.0.1` before that command to keep the server on this computer only. Allow inbound TCP 8080 on a private network.",
        "",
        "`GET /session` returns the key only to a program on this laptop. A remote caller gets 403. Copy the key from this guide and give it to the other computer yourself. There is no login and no HTTPS. Anyone on that network who has the key can read injury narratives.",
        "",
        f"This process is listening on `{listen_host}`.",
        "",
        ]
    )
    if lan_base_urls:
        lines.append("Private addresses on this laptop:")
        lines.append("")
        lines.extend(f"- `{url}`" for url in lan_base_urls)
        lines.append("")
        lines.append("Use one of those as `RISK_INTEL_BASE_URL` on the other computer after the server is started with `RISK_INTEL_HOST=0.0.0.0`.")
        lines.append("")
    lines.extend(
        [
            "A browser page hosted on another site also needs `RISK_INTEL_CORS` set to that site's origin. A program calling HTTP does not.",
            "",
        ]
    )
    lines.extend(_agent_playbook(agent_base, api_key, summary_rows, case_rows))
    lines.extend(
        [
            "## Rules",
            "",
        ]
    )
    lines.extend(f"- {rule}" for rule in DATA_RULES)
    lines.extend(
        [
            "",
            f"Indexed right now: {summary_rows} Form 300A filings and {case_rows} case rows. `GET /api/v1/meta` lists the years and states currently loaded.",
            "",
            "## Limits",
            "",
            f"- {rate_per_min} requests per minute for each client address. Over that, the server returns 429.",
            "- List calls return at most 100 rows. `offset` cannot go past 5000. Filter with year, state, NAICS, or search text instead of paging the whole table.",
            "- To retrieve every filing and every incident for one employer group, call the filings and cases routes with `key` and follow `next` until it is null. To include every group from a name search, including rows with an EIN and rows with no EIN, call those routes with `q` instead and follow `next` until it is null. Those cursors are not limited to 5,000 rows. Each group keeps its own rates.",
            "- A busy database returns 503 with `Retry-After`. More requests than the per-minute limit return 429 with `Retry-After`. Retry the same cursor after that many seconds.",
            "- Industry stats return at most 200 groups.",
            "- Only one heavy query runs at a time. A second caller gets 503 until the first finishes.",
            "- A bad parameter returns 422.",
            "",
            "## Operations",
            "",
        ]
    )
    for operation in operations:
        lines.extend(_operation_markdown(operation, origin, api_key))
    lines.append("")
    return "\n".join(lines)


def _agent_playbook(origin: str, api_key: str, summary_rows: int, case_rows: int) -> list[str]:
    summary_fields = ", ".join(f"`{field.name}`" for field in SUMMARY_FIELDS)
    case_fields = ", ".join(f"`{field.name}`" for field in CASE_FIELDS)
    return [
        "## For the agent building the other application",
        "",
        "Read this file from top to bottom before writing a client. The key above is the only credential. The operations below are the complete API. This section is the way to receive the widest set of rows the server actually has.",
        "",
        f"Indexed right now: {summary_rows} Form 300A filings and {case_rows} incidents. `GET /api/v1/meta` lists the years and states in those rows. `GET /api/v1/catalog` lists each source file and whether it was imported.",
        "",
        "### Pull every row for one company",
        "",
        "A legal name is often more than one employer record. Some rows carry an EIN. Some rows for the same spelling have a blank or all-zero EIN and live in a separate `name:` group. Different EINs stay separate even when the display name matches. A call with one `key` returns only that group. A call with `q` walks every group the search found.",
        "",
        "Use `quality=all` on the profile and the filings walk. `quality=basic` hides filings with impossible hours or case counts. Those rows are stored. Case routes ignore `quality`.",
        "",
        "Send one request, wait for it, then send the next. Company pages scan the files and can take a while. A second heavy request during that scan gets 503.",
        "",
        "1. `GET /health` with no key. Continue only when `ready` is true.",
        "2. `GET /api/v1/companies?q=COMPANY` to see each group, its EIN, and its filing and incident counts. The search matches `company_name` and `establishment_name` only.",
        "3. `GET /api/v1/companies/profile?q=COMPANY&quality=all`. Read `groups`. Each group has its own `rates`, `summary_years`, and `case_years`. Keep those rates separate. A case year that is absent from `summary_years` means those incidents have no Form 300A filing on this laptop.",
        "4. `GET /api/v1/companies/filings?q=COMPANY&quality=all&limit=100`. Append `data`. If `next` is a string, call the same path with that `cursor` and the same `quality` and `limit`, and omit `q`. Repeat until `next` is null.",
        "5. `GET /api/v1/companies/cases?q=COMPANY&limit=100`. Follow `next` the same way. This is every incident for every group from the search.",
        "6. Store the last `next` value. If the laptop sleeps, the Wi-Fi drops, or the server restarts, repeat the same cursor. A 503 or 429 includes `Retry-After`. Wait that many seconds and send the same request again.",
        "",
        "One group, when the caller already has its key:",
        "",
        "```http",
        f'curl -H "X-API-Key: {api_key}" "{origin}/api/v1/companies/filings?key=ein:123456789&quality=all&limit=100"',
        "```",
        "",
        "Every group for a name:",
        "",
        "```http",
        f'curl -H "X-API-Key: {api_key}" "{origin}/api/v1/companies/filings?q=Acme&quality=all&limit=100"',
        "```",
        "",
        "The first response carries the key list inside `next`. Later pages send only `cursor`. `related` on a single-key profile lists the other keys that share the folded company name, including the blank-EIN rows.",
        "",
        "### What a complete answer includes",
        "",
        "- Filings and incidents for every returned group, including blank-EIN rows.",
        "- Filings that `quality=basic` would hide, by using `quality=all`.",
        "- Every page until `next` is null. `limit` 100 is the maximum. There is no 5,000-row cap on these cursors.",
        "- Profile rates taken from Form 300A inside each group. Keep each group's `rates` separate. Averaging TRIR across filings or across groups is a different number from the pooled rate.",
        "",
        "Hours and employees on a case row are the establishment totals copied onto every incident. Sum hours, employees, deaths, and case counts from Form 300A rows or from `rates` on the profile. Summing `total_hours_worked` across incidents multiplies the establishment total by the number of incidents.",
        "",
        "A filing's own `trir` is null when `total_hours_worked` is under 20,000. Pooled `rates.trir` still includes that filing when hours are positive. TRIR is (deaths + days-away cases + job-transfer cases + other recordable cases) × 200,000 / hours. DART omits deaths and other recordable cases.",
        "",
        "### What this laptop does not have",
        "",
        "Form 300A rows on file are the years imported into the data folder, currently 2016–2022 plus partial 2025. OSHA also publishes 2023 and 2024 Form 300A files. Until those zips are added and a scan finishes, incidents in those years have no matching filing here. Case detail does not exist before 2023. `summary_years` and `case_years` on the profile are the years present, not every year OSHA has ever published.",
        "",
        "`GET /api/v1/summaries` and `GET /api/v1/cases` are filtered pages. `offset` stops at 5000, so they cannot walk the whole warehouse. Use them to browse a year, state, or NAICS slice. Use the company cursors to exhaust one employer. Use `GET /api/v1/stats/overview`, `by-year`, `by-state`, and `by-industry` for pooled totals across everything loaded. Those stats honor `quality`.",
        "",
        "Leave the data scan idle while a full company pull is running. A finished scan replaces the files the cursor is reading.",
        "",
        "### Fields on each row",
        "",
        "Form 300A filings also include calculated `recordable_cases`, `dart_cases`, and `trir`.",
        "",
        f"Filing columns: {summary_fields}.",
        "",
        f"Incident columns: {case_fields}.",
        "",
        "Codes: `establishment_type` 1 private, 2 state government, 3 local government. `size` 1 under 20 employees, 2 is 20–249, 21 is 20–99, 22 is 100–249, 3 is 250 or more. `incident_outcome` 1 death, 2 days away, 3 job transfer or restriction, 4 other recordable. `type_of_incident` 1 injury, 2 skin disorder, 3 respiratory, 4 poisoning, 5 hearing loss, 6 other illness.",
        "",
        "Narrative text is on the incident columns whose names start with `new_`. `GET /api/v1/cases/{row_id}` returns one incident. Pass `year` when the same id exists in more than one year.",
        "",
    ]


def mcp_tools(operations: list[dict]) -> dict:
    tools = []
    for operation in operations:
        description = operation["purpose"]
        if operation["rule"]:
            description = f"{description} {operation['rule']}"
        properties = {}
        required = []
        for parameter in operation["parameters"]:
            schema = dict(parameter["schema"])
            if parameter["description"]:
                schema["description"] = parameter["description"]
            properties[parameter["name"]] = schema
            if parameter["required"]:
                required.append(parameter["name"])
        tools.append(
            {
                "name": operation["name"],
                "description": description,
                "method": operation["method"],
                "path": operation["path"],
                "auth": "X-API-Key" if operation["auth"] else None,
                "inputSchema": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                },
            }
        )
    return {
        "tools": tools,
        "auth": {
            "header": "X-API-Key",
            "note": "Required on /api/ routes. GET /health and GET /session do not use this header. /session only answers programs on the server machine.",
        },
    }


def _operation_markdown(operation: dict, origin: str, api_key: str) -> list[str]:
    heading = f"{operation['method']} {operation['path']}"
    lines = [f"### {heading}", "", operation["purpose"], ""]
    if operation["rule"]:
        lines.extend([operation["rule"], ""])
    if operation["auth"]:
        lines.append("Auth: `X-API-Key` header.")
    else:
        lines.append("Auth: none.")
    lines.append("")
    if operation["parameters"]:
        lines.extend(
            [
                "| Name | In | Required | Type | Details |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for parameter in operation["parameters"]:
            schema = parameter["schema"]
            kind = schema.get("type", "string")
            details = _constraint_text(schema)
            lines.append(
                f"| `{parameter['name']}` | {parameter['in']} | "
                f"{'yes' if parameter['required'] else 'no'} | {kind} | {_cell(details or parameter['description'])} |"
            )
        lines.append("")
    example = _example(operation, origin, api_key)
    if example:
        lines.extend(["```http", example, "```", ""])
    return lines


def _example(operation: dict, origin: str, api_key: str) -> str:
    path = operation["path"]
    for parameter in operation["parameters"]:
        if parameter["in"] == "path":
            path = path.replace("{" + parameter["name"] + "}", "1")
    header = f' -H "X-API-Key: {api_key}"' if operation["auth"] else ""
    query = ""
    sample = [item for item in operation["parameters"] if item["in"] == "query" and item["name"] in {"year", "state", "limit"}]
    if sample and operation["method"] == "GET" and "/stats/" not in operation["path"] and operation["path"].endswith(("summaries", "cases")):
        query = "?year=2024&limit=25"
    return f"curl{header} \"{origin}{path}{query}\""


def _parameter(schema: dict, item: dict) -> dict:
    body = _resolve(schema, item.get("schema") or {})
    name = item.get("name") or "value"
    return {
        "name": name,
        "in": item.get("in") or "query",
        "required": bool(item.get("required")),
        "description": item.get("description") or PARAM_HELP.get(name, ""),
        "schema": _json_schema(body),
    }


def _json_schema(schema: dict) -> dict:
    if not schema:
        return {"type": "string"}
    if "anyOf" in schema or "oneOf" in schema:
        options = schema.get("anyOf") or schema.get("oneOf") or []
        chosen = next((item for item in options if item.get("type") != "null"), options[0] if options else {})
        merged = _json_schema(chosen)
        for key in ("minimum", "maximum", "minLength", "maxLength", "pattern", "enum", "default", "format"):
            if key in schema and key not in merged:
                merged[key] = schema[key]
        return merged
    out = {}
    if schema.get("type"):
        out["type"] = schema["type"]
    elif "enum" in schema:
        out["type"] = "string"
    for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength", "pattern", "enum", "default", "format"):
        if key in schema:
            out[key] = schema[key]
    if "items" in schema and isinstance(schema["items"], dict):
        out["items"] = _json_schema(schema["items"])
    return out or {"type": "string"}


def _constraint_text(schema: dict) -> str:
    parts = []
    if "enum" in schema:
        parts.append("one of " + ", ".join(str(item) for item in schema["enum"]))
    if "pattern" in schema:
        parts.append(f"pattern `{schema['pattern']}`")
    if "minimum" in schema or "maximum" in schema:
        parts.append(f"{schema.get('minimum', '')} to {schema.get('maximum', '')}".strip())
    if "minLength" in schema or "maxLength" in schema:
        parts.append(f"length {schema.get('minLength', '')} to {schema.get('maxLength', '')}".strip())
    if "default" in schema:
        parts.append(f"default {schema['default']}")
    return "; ".join(part for part in parts if part)


def _needs_key(parameters: list[dict], path: str) -> bool:
    if any(item["name"].replace("_", "-") == "x-api-key" for item in parameters):
        return True
    return path.startswith("/api/")


def _tool_name(operation_id: str | None, method: str, path: str, used: set[str]) -> str:
    raw = operation_id or f"{method}_{path}"
    name = re.sub(r"[^A-Za-z0-9_]+", "_", raw).strip("_").lower() or "tool"
    base = name
    number = 2
    while name in used:
        name = f"{base}_{number}"
        number += 1
    used.add(name)
    return name


def _resolve(schema: dict, node):
    if isinstance(node, dict) and "$ref" in node:
        target = schema
        for part in node["$ref"].lstrip("#/").split("/"):
            target = target[part]
        return target
    return node


def _cell(value: str) -> str:
    return (value or "").replace("|", "\\|").replace("\n", " ")
