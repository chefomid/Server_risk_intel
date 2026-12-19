# Risk Intel API

## Credentials for the other application

This server has one API key. There is no second key, no client secret, and no user login.

Put these two values in the environment of the application that calls this server:

```
RISK_INTEL_BASE_URL=http://127.0.0.1:8081
RISK_INTEL_API_KEY=FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i
```

Send the key on every `/api/` request:

```http
X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i
```

| Name | Value | Where to use it |
| --- | --- | --- |
| Base URL | `http://127.0.0.1:8081` | The start of every request. |
| `X-API-Key` | `FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i` | Request header on every `/api/` call. |
| `RISK_INTEL_API_KEY` | `FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i` | Same key, for the other application's environment. |
| `RISK_INTEL_BASE_URL` | `http://127.0.0.1:8081` | Same base URL, for the other application's environment. |

`GET /health` does not need the key. A missing or wrong key on `/api/` returns 401.

The downloaded tool catalog describes the calls. It does not contain this key. Copy the key from this section.

## Another computer

This server listens on 127.0.0.1 unless `RISK_INTEL_HOST` is changed. Another computer cannot use localhost, because that name means itself.

On this laptop, start the server with `RISK_INTEL_HOST=0.0.0.0` and allow inbound TCP 8080 on a private network. The other computer then calls `http://<this-laptop-LAN-address>:8080`.

`GET /session` returns the key only to a program on this laptop. A remote caller gets 403. Copy the key from this guide and give it to the other computer yourself. There is no login and no HTTPS. Anyone on that network who has the key can read injury narratives.

This process is listening on `127.0.0.1`.

Private addresses on this laptop:

- `http://192.168.0.11:8081`

Use one of those as `RISK_INTEL_BASE_URL` on the other computer after the server is started with `RISK_INTEL_HOST=0.0.0.0`.

A browser page hosted on another site also needs `RISK_INTEL_CORS` set to that site's origin. A program calling HTTP does not.

## For the agent building the other application

Read this file from top to bottom before writing a client. The key above is the only credential. The operations below are the complete API. This section is the way to receive the widest set of rows the server actually has.

Indexed right now: 2411159 Form 300A filings and 2362855 incidents. `GET /api/v1/meta` lists the years and states in those rows. `GET /api/v1/catalog` lists each source file and whether it was imported.

### Pull every row for one company

A legal name is often more than one employer record. Some rows carry an EIN. Some rows for the same spelling have a blank or all-zero EIN and live in a separate `name:` group. Different EINs stay separate even when the display name matches. A call with one `key` returns only that group. A call with `q` walks every group the search found.

Use `quality=all` on the profile and the filings walk. `quality=basic` hides filings with impossible hours or case counts. Those rows are stored. Case routes ignore `quality`.

Send one request, wait for it, then send the next. Company pages scan the files and can take a while. A second heavy request during that scan gets 503.

1. `GET /health` with no key. Continue only when `ready` is true.
2. `GET /api/v1/companies?q=COMPANY` to see each group, its EIN, and its filing and incident counts. The search matches `company_name` and `establishment_name` only.
3. `GET /api/v1/companies/profile?q=COMPANY&quality=all`. Read `groups`. Each group has its own `rates`, `summary_years`, and `case_years`. Keep those rates separate. A case year that is absent from `summary_years` means those incidents have no Form 300A filing on this laptop.
4. `GET /api/v1/companies/filings?q=COMPANY&quality=all&limit=100`. Append `data`. If `next` is a string, call the same path with that `cursor` and the same `quality` and `limit`, and omit `q`. Repeat until `next` is null.
5. `GET /api/v1/companies/cases?q=COMPANY&limit=100`. Follow `next` the same way. This is every incident for every group from the search.
6. Store the last `next` value. If the laptop sleeps, the Wi-Fi drops, or the server restarts, repeat the same cursor. A 503 or 429 includes `Retry-After`. Wait that many seconds and send the same request again.

One group, when the caller already has its key:

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/companies/filings?key=ein:123456789&quality=all&limit=100"
```

Every group for a name:

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/companies/filings?q=Acme&quality=all&limit=100"
```

The first response carries the key list inside `next`. Later pages send only `cursor`. `related` on a single-key profile lists the other keys that share the folded company name, including the blank-EIN rows.

### What a complete answer includes

- Filings and incidents for every returned group, including blank-EIN rows.
- Filings that `quality=basic` would hide, by using `quality=all`.
- Every page until `next` is null. `limit` 100 is the maximum. There is no 5,000-row cap on these cursors.
- Profile rates taken from Form 300A inside each group. Keep each group's `rates` separate. Averaging TRIR across filings or across groups is a different number from the pooled rate.

Hours and employees on a case row are the establishment totals copied onto every incident. Sum hours, employees, deaths, and case counts from Form 300A rows or from `rates` on the profile. Summing `total_hours_worked` across incidents multiplies the establishment total by the number of incidents.

A filing's own `trir` is null when `total_hours_worked` is under 20,000. Pooled `rates.trir` still includes that filing when hours are positive. TRIR is (deaths + days-away cases + job-transfer cases + other recordable cases) × 200,000 / hours. DART omits deaths and other recordable cases.

### What this laptop does not have

Form 300A rows on file are the years imported into the data folder, currently 2016–2022 plus partial 2025. OSHA also publishes 2023 and 2024 Form 300A files. Until those zips are added and a scan finishes, incidents in those years have no matching filing here. Case detail does not exist before 2023. `summary_years` and `case_years` on the profile are the years present, not every year OSHA has ever published.

`GET /api/v1/summaries` and `GET /api/v1/cases` are filtered pages. `offset` stops at 5000, so they cannot walk the whole warehouse. Use them to browse a year, state, or NAICS slice. Use the company cursors to exhaust one employer. Use `GET /api/v1/stats/overview`, `by-year`, `by-state`, and `by-industry` for pooled totals across everything loaded. Those stats honor `quality`.

Leave the data scan idle while a full company pull is running. A finished scan replaces the files the cursor is reading.

### Fields on each row

Form 300A filings also include calculated `recordable_cases`, `dart_cases`, and `trir`.

Filing columns: `id`, `establishment_id`, `establishment_name`, `ein`, `company_name`, `street_address`, `city`, `state`, `zip_code`, `naics_code`, `naics_year`, `industry_description`, `establishment_type`, `size`, `annual_average_employees`, `total_hours_worked`, `no_injuries_illnesses`, `total_deaths`, `total_dafw_cases`, `total_djtr_cases`, `total_other_cases`, `total_dafw_days`, `total_djtr_days`, `total_injuries`, `total_skin_disorders`, `total_respiratory_conditions`, `total_poisonings`, `total_hearing_loss`, `total_other_illnesses`, `year_filing_for`, `created_timestamp`, `date_submitted`, `change_reason`, `source_file`, `source_ingested_at`.

Incident columns: `id`, `establishment_id`, `establishment_name`, `ein`, `company_name`, `street_address`, `city`, `state`, `zip_code`, `naics_code`, `naics_year`, `industry_description`, `establishment_type`, `size`, `annual_average_employees`, `total_hours_worked`, `case_number`, `job_description`, `soc_code`, `soc_description`, `soc_reviewed`, `soc_probability`, `unexpected_naics_soc_combo`, `date_of_incident`, `incident_outcome`, `dafw_num_away`, `djtr_num_tr`, `type_of_incident`, `time_started_work`, `time_of_incident`, `time_unknown`, `date_of_death`, `created_timestamp`, `date_submitted`, `year_filing_for`, `new_nar_what_happened`, `new_nar_before_incident`, `new_incident_location`, `new_nar_injury_illness`, `new_nar_object_substance`, `new_incident_description`, `nature_code_pred`, `nature_title_pred`, `part_code_pred`, `part_title_pred`, `event_code_pred`, `event_title_pred`, `source_code_pred`, `source_title_pred`, `sec_source_code_pred`, `sec_source_title_pred`, `source_file`, `source_ingested_at`.

Codes: `establishment_type` 1 private, 2 state government, 3 local government. `size` 1 under 20 employees, 2 is 20–249, 21 is 20–99, 22 is 100–249, 3 is 250 or more. `incident_outcome` 1 death, 2 days away, 3 job transfer or restriction, 4 other recordable. `type_of_incident` 1 injury, 2 skin disorder, 3 respiratory, 4 poisoning, 5 hearing loss, 6 other illness.

Narrative text is on the incident columns whose names start with `new_`. `GET /api/v1/cases/{row_id}` returns one incident. Pass `year` when the same id exists in more than one year.

## Rules

- Rates come from Form 300A only. TRIR is (deaths + days-away cases + job-transfer cases + other recordable cases) × 200,000 / hours worked. DART is (days-away cases + job-transfer cases) × 200,000 / hours worked. Deaths are not part of DART.
- Do not average establishment rates. Recompute a pool from summed cases and summed hours.
- A filing's own TRIR is blank when hours worked are under 20,000. Pooled rates still include that filing when hours are positive.
- quality=basic is the default and leaves out filings with impossible hours or case counts. quality=all returns them. The rows are stored either way.
- Never sum hours or employees across case rows. Those fields are the establishment totals repeated on every incident. Read them from the Form 300A filing.
- If the same submission id and year are in more than one file, the file imported most recently is kept.
- Form 300A files in this project cover 2016–2022 and partial 2025. Case detail covers 2023, 2024, and partial 2025. OSHA also publishes 2023 and 2024 Form 300A files; add those zips to the data folder and scan. OSHA did not publish case detail before 2023.
- Drop a new CSV or ZIP into the data folder, including a subfolder, and scan again. A file is recognized from its columns.

Indexed right now: 2411159 Form 300A filings and 2362855 case rows. `GET /api/v1/meta` lists the years and states currently loaded.

## Limits

- 180 requests per minute for each client address. Over that, the server returns 429.
- List calls return at most 100 rows. `offset` cannot go past 5000. Filter with year, state, NAICS, or search text instead of paging the whole table.
- To retrieve every filing and every incident for one employer group, call the filings and cases routes with `key` and follow `next` until it is null. To include every group from a name search, including rows with an EIN and rows with no EIN, call those routes with `q` instead and follow `next` until it is null. Those cursors are not limited to 5,000 rows. Each group keeps its own rates.
- A busy database returns 503 with `Retry-After`. More requests than the per-minute limit return 429 with `Retry-After`. Retry the same cursor after that many seconds.
- Industry stats return at most 200 groups.
- Only one heavy query runs at a time. A second caller gets 503 until the first finishes.
- A bad parameter returns 422.

## Operations

### GET /health

Server is up. No key required.

Auth: none.

```http
curl "http://127.0.0.1:8081/health"
```

### GET /session

The API key, and only when the caller is this computer.

Auth: none.

```http
curl "http://127.0.0.1:8081/session"
```

### GET /

The local browser app.

Auth: none.

```http
curl "http://127.0.0.1:8081/"
```

### GET /api/v1/meta

Fields, code meanings, years and states on file, and every operation.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/meta"
```

### GET /api/v1/guide.md

This guide, as a Markdown download.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/guide.md"
```

### GET /api/v1/mcp/tools

One MCP-style tool definition for every operation.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/mcp/tools"
```

### GET /api/v1/catalog

Every file the scanner has seen, including files it could not use.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/catalog"
```

### GET /api/v1/ingest/status

Whether a scan is running.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/ingest/status"
```

### POST /api/v1/ingest

Scan the data folder. Unchanged files are skipped unless force is true.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `force` | query | no | boolean | default False |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/ingest"
```

### GET /api/v1/stats/dashboard

Overview, years, states, industries, and case counts in one call.

Rates are pooled from Form 300A. Do not average establishment rates.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `year` | query | no | integer | 2000 to 2100 |
| `state` | query | no | string | pattern `^[A-Za-z]{2}$` |
| `naics` | query | no | string | pattern `^[0-9]{2,6}$` |
| `q` | query | no | string | length 2 to 80 |
| `zip` | query | no | string | pattern `^[0-9]{5}$` |
| `establishment_id` | query | no | string | pattern `^[A-Za-z0-9-]{1,40}$` |
| `size` | query | no | string | pattern `^(1\|2\|3\|21\|22)$` |
| `establishment_type` | query | no | string | pattern `^[123]$` |
| `quality` | query | no | string | pattern `^(all\|basic)$`; default basic |
| `min_hours` | query | no | integer | 0 to 100000000 |
| `date_from` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `date_to` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `incident_outcome` | query | no | string | pattern `^[1-4]$` |
| `type_of_incident` | query | no | string | pattern `^[1-6]$` |
| `deep` | query | no | boolean | default False |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/stats/dashboard"
```

### GET /api/v1/stats/overview

Pooled hours, cases, and rates from Form 300A.

Rates are pooled from Form 300A. Do not average establishment rates.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `year` | query | no | integer | 2000 to 2100 |
| `state` | query | no | string | pattern `^[A-Za-z]{2}$` |
| `naics` | query | no | string | pattern `^[0-9]{2,6}$` |
| `q` | query | no | string | length 2 to 80 |
| `zip` | query | no | string | pattern `^[0-9]{5}$` |
| `establishment_id` | query | no | string | pattern `^[A-Za-z0-9-]{1,40}$` |
| `size` | query | no | string | pattern `^(1\|2\|3\|21\|22)$` |
| `establishment_type` | query | no | string | pattern `^[123]$` |
| `quality` | query | no | string | pattern `^(all\|basic)$`; default basic |
| `min_hours` | query | no | integer | 0 to 100000000 |
| `date_from` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `date_to` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `incident_outcome` | query | no | string | pattern `^[1-4]$` |
| `type_of_incident` | query | no | string | pattern `^[1-6]$` |
| `deep` | query | no | boolean | default False |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/stats/overview"
```

### GET /api/v1/stats/by-year

The same pool split by filing year.

Rates are pooled from Form 300A. Do not average establishment rates.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `year` | query | no | integer | 2000 to 2100 |
| `state` | query | no | string | pattern `^[A-Za-z]{2}$` |
| `naics` | query | no | string | pattern `^[0-9]{2,6}$` |
| `q` | query | no | string | length 2 to 80 |
| `zip` | query | no | string | pattern `^[0-9]{5}$` |
| `establishment_id` | query | no | string | pattern `^[A-Za-z0-9-]{1,40}$` |
| `size` | query | no | string | pattern `^(1\|2\|3\|21\|22)$` |
| `establishment_type` | query | no | string | pattern `^[123]$` |
| `quality` | query | no | string | pattern `^(all\|basic)$`; default basic |
| `min_hours` | query | no | integer | 0 to 100000000 |
| `date_from` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `date_to` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `incident_outcome` | query | no | string | pattern `^[1-4]$` |
| `type_of_incident` | query | no | string | pattern `^[1-6]$` |
| `deep` | query | no | boolean | default False |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/stats/by-year"
```

### GET /api/v1/stats/by-state

The same pool split by state.

Rates are pooled from Form 300A. Do not average establishment rates.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `year` | query | no | integer | 2000 to 2100 |
| `state` | query | no | string | pattern `^[A-Za-z]{2}$` |
| `naics` | query | no | string | pattern `^[0-9]{2,6}$` |
| `q` | query | no | string | length 2 to 80 |
| `zip` | query | no | string | pattern `^[0-9]{5}$` |
| `establishment_id` | query | no | string | pattern `^[A-Za-z0-9-]{1,40}$` |
| `size` | query | no | string | pattern `^(1\|2\|3\|21\|22)$` |
| `establishment_type` | query | no | string | pattern `^[123]$` |
| `quality` | query | no | string | pattern `^(all\|basic)$`; default basic |
| `min_hours` | query | no | integer | 0 to 100000000 |
| `date_from` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `date_to` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `incident_outcome` | query | no | string | pattern `^[1-4]$` |
| `type_of_incident` | query | no | string | pattern `^[1-6]$` |
| `deep` | query | no | boolean | default False |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/stats/by-state"
```

### GET /api/v1/stats/by-industry

The same pool split by NAICS prefix.

Rates are pooled from Form 300A. Do not average establishment rates.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `level` | query | no | integer | 2 to 4; default 2 |
| `min_hours` | query | no | integer | 0 to 100000000 |
| `limit` | query | no | integer | 1 to 200; default 50 |
| `year` | query | no | integer | 2000 to 2100 |
| `state` | query | no | string | pattern `^[A-Za-z]{2}$` |
| `naics` | query | no | string | pattern `^[0-9]{2,6}$` |
| `q` | query | no | string | length 2 to 80 |
| `zip` | query | no | string | pattern `^[0-9]{5}$` |
| `establishment_id` | query | no | string | pattern `^[A-Za-z0-9-]{1,40}$` |
| `size` | query | no | string | pattern `^(1\|2\|3\|21\|22)$` |
| `establishment_type` | query | no | string | pattern `^[123]$` |
| `quality` | query | no | string | pattern `^(all\|basic)$`; default basic |
| `date_from` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `date_to` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `incident_outcome` | query | no | string | pattern `^[1-4]$` |
| `type_of_incident` | query | no | string | pattern `^[1-6]$` |
| `deep` | query | no | boolean | default False |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/stats/by-industry"
```

### GET /api/v1/summaries

Form 300A filings, one row per establishment and year.

A filing's own TRIR is blank under 20,000 hours. quality=basic hides impossible hours and case counts. quality=all returns them.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `sort` | query | no | string | pattern `^(year\|name\|state\|deaths\|recordable\|trir\|dart\|hours\|employees)$`; default year |
| `direction` | query | no | string | pattern `^(asc\|desc)$`; default desc |
| `limit` | query | no | integer | 1 to 100; default 25 |
| `offset` | query | no | integer | 0 to 5000; default 0 |
| `year` | query | no | integer | 2000 to 2100 |
| `state` | query | no | string | pattern `^[A-Za-z]{2}$` |
| `naics` | query | no | string | pattern `^[0-9]{2,6}$` |
| `q` | query | no | string | length 2 to 80 |
| `zip` | query | no | string | pattern `^[0-9]{5}$` |
| `establishment_id` | query | no | string | pattern `^[A-Za-z0-9-]{1,40}$` |
| `size` | query | no | string | pattern `^(1\|2\|3\|21\|22)$` |
| `establishment_type` | query | no | string | pattern `^[123]$` |
| `quality` | query | no | string | pattern `^(all\|basic)$`; default basic |
| `min_hours` | query | no | integer | 0 to 100000000 |
| `date_from` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `date_to` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `incident_outcome` | query | no | string | pattern `^[1-4]$` |
| `type_of_incident` | query | no | string | pattern `^[1-6]$` |
| `deep` | query | no | boolean | default False |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/summaries?year=2024&limit=25"
```

### GET /api/v1/summaries/{row_id}

One filing, including address and illness columns.

Pass year when the same submission id was filed in more than one year.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `row_id` | path | yes | integer | Submission id for a filing, or the case record id. |
| `year` | query | no | integer | 2000 to 2100 |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/summaries/1"
```

### GET /api/v1/cases

Individual incidents.

Never sum hours or employees across case rows. Those establishment totals repeat on every incident.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `sort` | query | no | string | pattern `^(date\|year\|name\|state\|outcome)$`; default date |
| `direction` | query | no | string | pattern `^(asc\|desc)$`; default desc |
| `limit` | query | no | integer | 1 to 100; default 25 |
| `offset` | query | no | integer | 0 to 5000; default 0 |
| `year` | query | no | integer | 2000 to 2100 |
| `state` | query | no | string | pattern `^[A-Za-z]{2}$` |
| `naics` | query | no | string | pattern `^[0-9]{2,6}$` |
| `q` | query | no | string | length 2 to 80 |
| `zip` | query | no | string | pattern `^[0-9]{5}$` |
| `establishment_id` | query | no | string | pattern `^[A-Za-z0-9-]{1,40}$` |
| `size` | query | no | string | pattern `^(1\|2\|3\|21\|22)$` |
| `establishment_type` | query | no | string | pattern `^[123]$` |
| `quality` | query | no | string | pattern `^(all\|basic)$`; default basic |
| `min_hours` | query | no | integer | 0 to 100000000 |
| `date_from` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `date_to` | query | no | string | pattern `^\d{4}-\d{2}-\d{2}$` |
| `incident_outcome` | query | no | string | pattern `^[1-4]$` |
| `type_of_incident` | query | no | string | pattern `^[1-6]$` |
| `deep` | query | no | boolean | default False |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/cases?year=2024&limit=25"
```

### GET /api/v1/cases/{row_id}

One incident, including the narratives.

Never sum hours or employees across case rows. Read hours and employees from the Form 300A filing.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `row_id` | path | yes | integer | Submission id for a filing, or the case record id. |
| `year` | query | no | integer | 2000 to 2100 |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/cases/1"
```

### GET /api/v1/companies

Find employers by company or establishment name. The match does not look at city, industry, or incident text.

Use the returned key for the profile, filings, and cases calls.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `q` | query | yes | string | length 2 to 80 |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/companies"
```

### GET /api/v1/companies/profile

One employer, or every employer group for a search. Each group keeps its own Form 300A rates. An unknown key returns 404.

Rates are pooled from Form 300A inside each employer group. Do not add groups together or average their rates. A search with q returns every matching group, including rows with an EIN and rows with no EIN. related lists the other keys that share the folded company name.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `key` | query | no | string | pattern `^(ein:[0-9]{1,20}\|name:[A-Z0-9 ]{0,180})$`; length 5 to 200 |
| `q` | query | no | string | length 2 to 80 |
| `quality` | query | no | string | pattern `^(all\|basic)$`; default basic |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/companies/profile"
```

### GET /api/v1/companies/filings

Every Form 300A column for one employer key, or for every group from q. Follow next until it is null.

A filing's own TRIR is blank under 20,000 hours. quality=basic hides impossible hours and case counts. quality=all returns them. Follow next until it is null. With q, that walk includes every group from the search.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `key` | query | no | string | pattern `^(ein:[0-9]{1,20}\|name:[A-Z0-9 ]{0,180})$`; length 5 to 200 |
| `q` | query | no | string | length 2 to 80 |
| `cursor` | query | no | string | pattern `^[A-Za-z0-9_-]+$`; length  to 4000 |
| `limit` | query | no | integer | 1 to 100; default 100 |
| `quality` | query | no | string | pattern `^(all\|basic)$`; default basic |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/companies/filings"
```

### GET /api/v1/companies/cases

Every incident column for one employer key, or for every group from q. Follow next until it is null.

Never sum hours or employees across case rows. Those establishment totals repeat on every incident. Follow next until it is null. With q, that walk includes every group from the search.

Auth: `X-API-Key` header.

| Name | In | Required | Type | Details |
| --- | --- | --- | --- | --- |
| `key` | query | no | string | pattern `^(ein:[0-9]{1,20}\|name:[A-Z0-9 ]{0,180})$`; length 5 to 200 |
| `q` | query | no | string | length 2 to 80 |
| `cursor` | query | no | string | pattern `^[A-Za-z0-9_-]+$`; length  to 4000 |
| `limit` | query | no | integer | 1 to 100; default 100 |
| `x-api-key` | header | no | string | Send this value in the X-API-Key header. |

```http
curl -H "X-API-Key: FBOgNUncK5rS1SCHzcTQpiCuVo6Fi45i" "http://127.0.0.1:8081/api/v1/companies/cases?year=2024&limit=25"
```

