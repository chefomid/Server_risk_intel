"""Import and API tests that use tiny files, not the full OSHA extracts."""

from __future__ import annotations

import csv
import io
import json
import shutil
import time
import unittest
import zipfile
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import duckdb
from fastapi.testclient import TestClient

from risk_intel.api import create_app
from risk_intel.config import Settings
from risk_intel.ingest import CSV_OPTIONS, classify_columns, configure_duckdb, run_ingest
from risk_intel.schema import RATE_MIN_HOURS


def make_settings(root: Path) -> Settings:
    data = root / "data"
    data.mkdir()
    warehouse = root / "warehouse"
    warehouse.mkdir()
    return Settings(
        root=root,
        data_dir=data,
        warehouse=warehouse,
        host="127.0.0.1",
        port=8080,
        memory_limit="512MB",
        threads=1,
        page_max=100,
        rate_per_min=180,
        cors_origins=(),
        api_key="test-key",
    )


class Clock:
    def __init__(self):
        from datetime import datetime, timezone

        self.current = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        self.current += timedelta(minutes=1)
        return self.current


SUMMARY_HEADER = (
    "id,establishment_id,establishment_name,company_name,city,state,naics_code,"
    "industry_description,establishment_type,size,annual_average_employees,total_hours_worked,"
    "no_injuries_illnesses,total_deaths,total_dafw_cases,total_djtr_cases,total_other_cases,"
    "total_dafw_days,year_filing_for,inspector_note"
)


def summary_row(**kwargs) -> str:
    values = {
        "establishment_type": "1",
        "size": "22",
        "no_injuries_illnesses": "0",
        "total_deaths": "0",
        "total_dafw_cases": "0",
        "total_djtr_cases": "0",
        "total_other_cases": "0",
        "total_dafw_days": "0",
        "inspector_note": "",
        "industry_description": "Test industry",
    }
    values.update(kwargs)
    columns = SUMMARY_HEADER.split(",")
    return ",".join(str(values[column]) for column in columns)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.settings = make_settings(self.root)
        self.client = TestClient(create_app(self.settings), client=("127.0.0.1", 50000))
        self.auth = {"X-API-Key": "test-key"}

    def tearDown(self):
        self.client.app.state.warehouse.close()
        self.client.close()
        self.tmp.cleanup()

    def test_classify_headers(self):
        self.assertEqual(classify_columns({"id", "case_number", "total_hours_worked"}), "case_detail")
        self.assertEqual(classify_columns({"total_dafw_cases", "no_injuries_illnesses"}), "summary_300a")
        self.assertIsNone(classify_columns({"foo", "bar"}))

    def test_memory_cap_is_applied(self):
        connection = duckdb.connect()
        try:
            configure_duckdb(connection, self.settings)
            limit = connection.execute("SELECT current_setting('memory_limit')").fetchone()[0]
            threads = connection.execute("SELECT current_setting('threads')").fetchone()[0]
        finally:
            connection.close()
        text = str(limit).upper().replace(" ", "")
        number = float("".join(ch if ch.isdigit() or ch == "." else " " for ch in text).split()[0])
        self.assertLess(number, 600)
        self.assertEqual(str(threads), "1")

    def test_import_rates_dates_encoding_and_incremental_scan(self):
        data = self.settings.data_dir
        good = data / "form a.csv"
        good.write_text(
            SUMMARY_HEADER
            + "\n"
            + summary_row(
                id=10,
                establishment_id=100,
                establishment_name="Alpha\tWelding",
                company_name="Alpha",
                city="Erie",
                state="pa",
                naics_code="238220",
                industry_description="Plumbing and HVAC",
                annual_average_employees=100,
                total_hours_worked=200000,
                total_dafw_cases=2,
                total_djtr_cases=1,
                total_other_cases=1,
                total_dafw_days=10,
                year_filing_for=2024,
                inspector_note="kept",
            )
            + "\n"
            + summary_row(
                id=11,
                establishment_id=101,
                establishment_name="Tiny Shop",
                company_name="Tiny",
                city="Dayton",
                state="OH",
                naics_code="623110",
                annual_average_employees=1,
                total_hours_worked=1000,
                total_dafw_cases=1,
                year_filing_for=2024,
            )
            + "\n"
            + summary_row(
                id=12,
                establishment_id=102,
                establishment_name="Broken Hours",
                company_name="Broken",
                city="Erie",
                state="PA",
                naics_code="238220",
                annual_average_employees=2,
                total_hours_worked=99999999,
                year_filing_for=2023,
            )
            + "\n",
            encoding="utf-8",
        )
        (data / "cases.csv").write_text(
            "id,establishment_name,state,naics_code,case_number,date_of_incident,incident_outcome,"
            "dafw_num_away,type_of_incident,total_hours_worked,year_of_filing,job_description,new_incident_description\n"
            "5,Alpha Welding,PA,238220,A-1,6/9/2025,2,4,1,999999,2025,Welder,Pinched a finger\n"
            "6,Alpha Welding,PA,238220,A-2,01/12/2024,1,0,1,999999,2024,Welder,Fatal fall\n",
            encoding="utf-8",
        )
        encoded = data / "encoded.csv"
        encoded.write_bytes(
            (
                "id,establishment_name,company_name,state,naics_code,annual_average_employees,"
                "total_hours_worked,no_injuries_illnesses,total_deaths,total_dafw_cases,total_djtr_cases,"
                "total_other_cases,year_filing_for\n"
                "20,Pena Shop,Pe\u00f1a,TX,236220,10,40000,0,0,1,0,0,2022\n"
            ).encode("cp1252")
        )
        nested = data / "incoming"
        nested.mkdir()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                "nested/inside file.csv",
                SUMMARY_HEADER
                + "\n"
                + summary_row(
                    id=77,
                    establishment_id=770,
                    establishment_name="Zipped Co",
                    company_name="Zipped",
                    city="Austin",
                    state="TX",
                    naics_code="236220",
                    annual_average_employees=40,
                    total_hours_worked=80000,
                    total_dafw_cases=1,
                    year_filing_for=2021,
                )
                + "\n",
            )
        (nested / "bundle.zip").write_bytes(buffer.getvalue())
        (data / "notes.csv").write_text("foo,bar\n1,2\nthis is not an osha extract\n", encoding="utf-8")

        clock = Clock()
        report = run_ingest(self.settings, clock=clock)
        self.assertEqual(report.errors, 0, report.messages)
        self.assertGreaterEqual(report.converted, 4)
        self.assertEqual(report.unsupported, 1)

        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertTrue(health.json()["ready"])
        self.assertEqual(self.client.get("/api/v1/meta").status_code, 401)
        session = self.client.get("/session")
        self.assertEqual(session.status_code, 200)
        self.assertEqual(session.json()["api_key"], "test-key")

        overview = self.client.get(
            "/api/v1/stats/overview",
            params={"state": "pa", "quality": "basic"},
            headers=self.auth,
        )
        self.assertEqual(overview.status_code, 200)
        body = overview.json()["data"]
        self.assertEqual(body["filings"], 1)
        self.assertEqual(body["recordable_cases"], 4)
        self.assertEqual(body["hours"], 200000)
        self.assertEqual(body["trir"], 4.0)
        self.assertGreaterEqual(body["recordable_cases"], RATE_MIN_HOURS / RATE_MIN_HOURS)

        pooled = self.client.get("/api/v1/stats/overview", params={"quality": "basic"}, headers=self.auth)
        self.assertEqual(pooled.json()["data"]["trir"], 4.3614)
        everyone = self.client.get("/api/v1/stats/overview", params={"quality": "all"}, headers=self.auth)
        self.assertLess(everyone.json()["data"]["trir"], 1)

        detail = self.client.get("/api/v1/summaries/10", headers=self.auth)
        self.assertEqual(detail.status_code, 200)
        row = detail.json()["data"]
        self.assertEqual(row["establishment_name"], "Alpha Welding")
        self.assertEqual(row["state"], "PA")
        self.assertEqual(row["inspector_note"], "kept")
        self.assertEqual(row["trir"], 4.0)
        self.assertIsNone(
            self.client.get("/api/v1/summaries", params={"quality": "basic", "q": "Tiny"}, headers=self.auth)
            .json()["data"][0]["trir"]
        )

        hidden = self.client.get(
            "/api/v1/summaries",
            params={"quality": "basic", "q": "Broken"},
            headers=self.auth,
        )
        self.assertEqual(hidden.json()["page"]["total"], 0)
        shown = self.client.get(
            "/api/v1/summaries",
            params={"quality": "all", "q": "Broken"},
            headers=self.auth,
        )
        self.assertEqual(shown.json()["page"]["total"], 1)

        injected = self.client.get(
            "/api/v1/summaries",
            params={"q": "' OR 1=1 --", "quality": "all"},
            headers=self.auth,
        )
        self.assertEqual(injected.status_code, 200)
        self.assertEqual(injected.json()["page"]["total"], 0)

        cases = self.client.get("/api/v1/cases", params={"q": "finger"}, headers=self.auth)
        self.assertEqual(cases.json()["page"]["total"], 1)
        self.assertEqual(cases.json()["data"][0]["date_of_incident"], "2025-06-09")
        fatal = self.client.get("/api/v1/cases/6", headers=self.auth).json()["data"]
        self.assertEqual(fatal["date_of_incident"], "2024-01-12")
        self.assertEqual(fatal["incident_outcome_label"], "Death")
        self.assertEqual(fatal["year_filing_for"], 2024)

        encoded_row = self.client.get("/api/v1/summaries/20", headers=self.auth).json()["data"]
        self.assertEqual(encoded_row["company_name"], "Peña")
        zipped = self.client.get("/api/v1/summaries/77", headers=self.auth)
        self.assertEqual(zipped.status_code, 200)
        self.assertIn("bundle.zip", zipped.json()["data"]["source_file"])

        serving = next((self.settings.warehouse / "serving").glob("summary_300a-*.parquet"))
        stamp = serving.stat().st_mtime_ns
        again = run_ingest(self.settings, clock=clock)
        self.assertEqual(again.converted, 0)
        self.assertGreater(again.skipped, 0)
        self.assertEqual(serving.stat().st_mtime_ns, stamp)

        good.write_text(
            SUMMARY_HEADER + "\n",
            encoding="utf-8",
        )
        failed = run_ingest(self.settings, clock=clock)
        self.assertEqual(failed.errors, 1)
        kept = self.client.get("/api/v1/summaries/10", headers=self.auth)
        self.assertEqual(kept.status_code, 200)
        self.assertEqual(kept.json()["data"]["total_deaths"], 0)

        catalog = self.client.get("/api/v1/catalog", headers=self.auth).json()
        form = next(item for item in catalog["files"] if item["file"].endswith("form a.csv"))
        self.assertIn("Kept the previous import", form["message"])
        self.assertEqual(self.client.get("/api/v1/summaries", params={"limit": 101}, headers=self.auth).status_code, 422)

    def test_newer_file_replaces_same_submission_and_keeps_other_years(self):
        data = self.settings.data_dir
        first = data / "a form.csv"
        second = data / "b form.csv"
        first.write_text(
            "id,establishment_name,state,annual_average_employees,total_hours_worked,no_injuries_illnesses,"
            "total_deaths,total_dafw_cases,total_djtr_cases,total_other_cases,year_filing_for\n"
            "10,Old Name,PA,50,200000,0,5,0,0,0,2024\n",
            encoding="utf-8",
        )
        second.write_text(
            "id,establishment_name,state,annual_average_employees,total_hours_worked,no_injuries_illnesses,"
            "total_deaths,total_dafw_cases,total_djtr_cases,total_other_cases,year_filing_for\n"
            "10,New Name,PA,50,200000,0,1,0,0,0,2024\n"
            "10,Older Name,PA,50,200000,0,4,0,0,0,2023\n",
            encoding="utf-8",
        )
        report = run_ingest(self.settings, clock=Clock())
        self.assertEqual(report.errors, 0, report.messages)
        listed = self.client.get(
            "/api/v1/summaries",
            params={"quality": "all", "q": "Name", "sort": "year", "direction": "asc"},
            headers=self.auth,
        )
        payload = listed.json()["data"]
        self.assertEqual([row["year_filing_for"] for row in payload], [2023, 2024])
        self.assertEqual(payload[0]["total_deaths"], 4)
        self.assertEqual(payload[1]["total_deaths"], 1)
        self.assertEqual(payload[1]["establishment_name"], "New Name")

    def test_fully_quoted_headers_keep_separate_columns(self):
        path = self.settings.data_dir / "quoted.csv"
        header = [
            "id",
            "establishment_name",
            "state",
            "annual_average_employees",
            "total_hours_worked",
            "no_injuries_illnesses",
            "total_deaths",
            "total_dafw_cases",
            "total_djtr_cases",
            "total_other_cases",
            "year_filing_for",
        ]
        row = ["88", 'Plant "A", West\nSide', "CA", "20", "40000", "0", "0", "1", "0", "0", "2018"]
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
            writer.writerow(header)
            writer.writerow(row)
        (self.settings.data_dir / "wrapped.csv").write_text(
            "id,establishment_name,company_name,state,annual_average_employees,total_hours_worked,"
            "no_injuries_illnesses,total_deaths,total_dafw_cases,total_djtr_cases,total_other_cases,"
            "year_filing_for\n"
            '91,"""Quoted Plant""","""Quoted Co""",CA,20,40000,0,0,1,0,0,2018\n',
            encoding="utf-8",
        )
        report = run_ingest(self.settings, clock=Clock())
        self.assertEqual(report.errors, 0, report.messages)
        self.assertEqual(report.unsupported, 0)
        wrapped = self.client.get("/api/v1/summaries/91", headers=self.auth)
        self.assertEqual(wrapped.status_code, 200, wrapped.text)
        self.assertEqual(wrapped.json()["data"]["establishment_name"], "Quoted Plant")
        self.assertEqual(wrapped.json()["data"]["company_name"], "Quoted Co")
        found = self.client.get("/api/v1/summaries/88", headers=self.auth)
        self.assertEqual(found.status_code, 200, found.text)
        self.assertEqual(found.json()["data"]["establishment_name"], 'Plant "A", West Side')

    def test_real_2018_summary_header_is_not_collapsed(self):
        archive = Path(__file__).resolve().parents[1] / "data" / "ITA Data CY 2018.zip"
        if not archive.is_file():
            self.skipTest("2018 extract is not in data/")
        dest = self.root / "y2018.csv"
        with zipfile.ZipFile(archive) as bundle:
            info = bundle.infolist()[0]
            with bundle.open(info) as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out, length=1024 * 1024)
        names = [
            row[0]
            for row in duckdb.connect()
            .execute(f"DESCRIBE SELECT * FROM read_csv('{dest.as_posix()}', {CSV_OPTIONS})")
            .fetchall()
        ]
        self.assertIn("id", names)
        self.assertIn("total_dafw_cases", names)
        self.assertNotIn("case_number", names)

    def test_scan_endpoint_runs_in_another_process(self):
        target = self.settings.data_dir / "remote.csv"
        target.write_text(
            "id,establishment_name,state,annual_average_employees,total_hours_worked,no_injuries_illnesses,"
            "total_deaths,total_dafw_cases,total_djtr_cases,total_other_cases,year_filing_for\n"
            "3,Remote Co,WA,10,30000,0,0,1,0,0,2024\n",
            encoding="utf-8",
        )
        started = self.client.post("/api/v1/ingest", headers=self.auth)
        self.assertIn(started.status_code, {200, 202})
        deadline = time.time() + 60
        state = None
        while time.time() < deadline:
            state = self.client.get("/api/v1/ingest/status", headers=self.auth).json().get("state")
            lock = self.settings.warehouse / "ingest.lock"
            if state in {"done", "error"} and not lock.exists():
                break
            time.sleep(0.2)
        self.assertEqual(state, "done", self.client.get("/api/v1/ingest/status", headers=self.auth).text)
        found = self.client.get("/api/v1/summaries/3", headers=self.auth)
        self.assertEqual(found.status_code, 200)
        self.assertEqual(found.json()["data"]["establishment_name"], "Remote Co")


    def test_guide_and_tool_catalog_cover_every_route(self):
        paths = set(self.client.app.openapi()["paths"])
        missing = self.client.get("/api/v1/guide.md")
        self.assertEqual(missing.status_code, 401)
        guide = self.client.get("/api/v1/guide.md", headers=self.auth)
        self.assertEqual(guide.status_code, 200, guide.text[:500])
        self.assertIn("test-key", guide.text)
        self.assertIn("RISK_INTEL_API_KEY=test-key", guide.text)
        self.assertIn("RISK_INTEL_BASE_URL=", guide.text)
        self.assertIn("X-API-Key: test-key", guide.text)
        self.assertIn("Never sum hours or employees across case rows.", guide.text)
        self.assertIn("There is no HTTPS address.", guide.text)
        self.assertIn("For the agent building the other application", guide.text)
        self.assertIn("quality=all", guide.text)
        self.assertIn("new_incident_description", guide.text)
        self.assertIn("offset` stops at 5000", guide.text)
        self.assertIn('attachment; filename="risk-intel-api-guide.md"', guide.headers["content-disposition"])
        tools = self.client.get("/api/v1/mcp/tools", headers=self.auth)
        self.assertEqual(tools.status_code, 200, tools.text[:500])
        payload = tools.json()
        listed = {item["path"] for item in payload["tools"]}
        self.assertEqual(paths, listed)
        for item in payload["tools"]:
            self.assertIn("inputSchema", item)
            self.assertEqual(item["inputSchema"]["type"], "object")
            self.assertIn("properties", item["inputSchema"])
            self.assertIn(item["path"], guide.text)
        summaries = next(item for item in payload["tools"] if item["path"] == "/api/v1/summaries")
        self.assertIn("year", summaries["inputSchema"]["properties"])
        self.assertEqual(summaries["method"], "GET")

    def test_company_cursor_returns_every_row_for_one_employer(self):
        data = self.settings.data_dir
        (data / "companies.csv").write_text(
            "id,establishment_id,establishment_name,company_name,ein,state,annual_average_employees,"
            "total_hours_worked,no_injuries_illnesses,total_deaths,total_dafw_cases,total_djtr_cases,"
            "total_other_cases,year_filing_for\n"
            "1,A1,Acme North,Acme Foods,12-3456789,OH,100,200000,0,0,2,0,0,2024\n"
            "2,A2,Acme South,Acme Foods Inc,123456789,TX,100,200000,0,0,2,0,0,2025\n"
            "3,A3,Acme Bad,Acme Foods,123456789,TX,2,99999999,0,0,1,0,0,2024\n"
            "4,B1,Beta Plant,Beta Works,,WA,80,200000,0,0,1,0,0,2024\n",
            encoding="utf-8",
        )
        (data / "company-cases.csv").write_text(
            "id,establishment_id,establishment_name,company_name,ein,state,case_number,date_of_incident,"
            "incident_outcome,type_of_incident,total_hours_worked,annual_average_employees,year_filing_for,"
            "job_description,new_incident_description\n"
            "10,A1,Acme North,Acme Foods,123456789,OH,C1,2025-06-01,2,1,99999999,100,2025,Welder,Pinched a finger\n"
            "11,A2,Acme South,Acme Foods,12-3456789,TX,C2,2025-07-01,1,1,99999999,100,2025,Welder,Fatal fall\n"
            "12,B1,Beta Plant,Beta Works,,WA,C3,2024-01-01,2,1,50000,80,2024,Tech,Cut a hand\n",
            encoding="utf-8",
        )
        report = run_ingest(self.settings, clock=Clock())
        self.assertEqual(report.errors, 0, report.messages)

        found = self.client.get("/api/v1/companies", params={"q": "Acme"}, headers=self.auth)
        self.assertEqual(found.status_code, 200, found.text)
        matches = found.json()["data"]
        self.assertEqual(len(matches), 1)
        key = matches[0]["key"]
        self.assertEqual(key, "ein:123456789")
        self.assertEqual(matches[0]["ein"], "123456789")

        other = self.client.get("/api/v1/companies", params={"q": "Beta"}, headers=self.auth)
        self.assertEqual(other.status_code, 200, other.text)
        beta = other.json()["data"]
        self.assertEqual(len(beta), 1)
        self.assertEqual(beta[0]["key"], "name:BETA WORKS")
        self.assertIsNone(beta[0]["ein"])

        missing = self.client.get("/api/v1/companies/profile", params={"key": "name:NOBODY"}, headers=self.auth)
        self.assertEqual(missing.status_code, 404)

        profile = self.client.get(
            "/api/v1/companies/profile",
            params={"key": key, "quality": "basic"},
            headers=self.auth,
        )
        self.assertEqual(profile.status_code, 200, profile.text)
        body = profile.json()
        self.assertEqual(body["company_name"], "Acme Foods")
        self.assertEqual(body["filings"], 2)
        self.assertEqual(body["cases"], 2)
        self.assertEqual(body["rates"]["trir"], 2.0)
        self.assertEqual(body["rates"]["hours"], 400000)
        self.assertEqual(body["summary_years"], [2024, 2025])
        self.assertGreaterEqual(body.get("name_count", 0), 2)
        schedule = {item["company_name"] for item in body.get("names", [])}
        self.assertIn("Acme Foods", schedule)
        self.assertIn("Acme Foods Inc", schedule)

        alt = self.client.get("/api/v1/companies", params={"q": "Acme Foods Inc"}, headers=self.auth)
        self.assertEqual(alt.status_code, 200, alt.text)
        self.assertEqual(alt.json()["data"][0]["key"], "ein:123456789")
        self.assertIn("matched_name", alt.json()["data"][0])

        filings = self._walk_company("/api/v1/companies/filings", key, quality="basic")
        self.assertEqual(filings, [1, 2])
        everything = self._walk_company("/api/v1/companies/filings", key, quality="all")
        self.assertEqual(everything, [1, 3, 2])
        cases = self._walk_company("/api/v1/companies/cases", key)
        self.assertEqual(cases, [10, 11])
        first_case = self.client.get(
            "/api/v1/companies/cases",
            params={"key": key, "limit": 1},
            headers=self.auth,
        )
        self.assertEqual(first_case.status_code, 200, first_case.text)
        self.assertEqual(first_case.json()["data"][0]["total_hours_worked"], 99999999)
        self.assertEqual(first_case.json()["data"][0]["employer_key"], key)
        self.assertIsNotNone(first_case.json()["next"])

        guide = self.client.get("/api/v1/guide.md", headers=self.auth)
        self.assertIn("/api/v1/companies/cases", guide.text)
        self.assertIn("Follow next until it is null", guide.text)
        tools = self.client.get("/api/v1/mcp/tools", headers=self.auth).json()["tools"]
        names = {item["name"] for item in tools}
        self.assertIn("find_companies", names)
        self.assertIn("get_company", names)
        self.assertIn("list_company_filings", names)
        self.assertIn("list_company_cases", names)

    def test_eight_digit_ein_merges_to_nine(self):
        data = self.settings.data_dir
        (data / "ein-merge.csv").write_text(
            "id,establishment_id,establishment_name,company_name,ein,state,annual_average_employees,"
            "total_hours_worked,no_injuries_illnesses,total_deaths,total_dafw_cases,total_djtr_cases,"
            "total_other_cases,year_filing_for\n"
            "1,E1,East,Merge Co,12345678,OH,50,100000,0,0,1,0,0,2024\n"
            "2,E2,West,Merge Co,012345678,OH,50,100000,0,0,1,0,0,2025\n",
            encoding="utf-8",
        )
        report = run_ingest(self.settings, clock=Clock())
        self.assertEqual(report.errors, 0, report.messages)

        profile = self.client.get(
            "/api/v1/companies/profile",
            params={"key": "ein:012345678"},
            headers=self.auth,
        )
        self.assertEqual(profile.status_code, 200, profile.text)
        body = profile.json()
        self.assertEqual(body["filings"], 2)
        filings = self._walk_company("/api/v1/companies/filings", key="ein:012345678")
        self.assertEqual(sorted(filings), [1, 2])

    def test_search_pull_includes_ein_rows_and_blank_ein_rows(self):
        data = self.settings.data_dir
        (data / "mixed.csv").write_text(
            "id,establishment_id,establishment_name,company_name,ein,state,annual_average_employees,"
            "total_hours_worked,no_injuries_illnesses,total_deaths,total_dafw_cases,total_djtr_cases,"
            "total_other_cases,year_filing_for\n"
            "1,A1,Acme North,Acme Foods,123456789,OH,100,200000,0,0,2,0,0,2024\n"
            "2,A2,Acme Annex,Acme Foods,,OH,100,200000,0,0,2,0,0,2025\n",
            encoding="utf-8",
        )
        (data / "mixed-cases.csv").write_text(
            "id,establishment_id,establishment_name,company_name,ein,state,case_number,date_of_incident,"
            "incident_outcome,type_of_incident,total_hours_worked,annual_average_employees,year_filing_for,"
            "job_description,new_incident_description\n"
            "10,A1,Acme North,Acme Foods,123456789,OH,C1,2024-06-01,2,1,999999,100,2024,Welder,Pinched a finger\n"
            "11,A2,Acme Annex,Acme Foods,,OH,C2,2025-07-01,2,1,999999,100,2025,Welder,Cut a hand\n"
            "12,A1,Acme North,Acme Foods,123456789,OH,C3,2023-01-01,2,1,1000,100,2023,Welder,Older strain\n",
            encoding="utf-8",
        )
        report = run_ingest(self.settings, clock=Clock())
        self.assertEqual(report.errors, 0, report.messages)

        filings = self._walk_company("/api/v1/companies/filings", q="Acme")
        self.assertEqual(filings, [1, 2])
        cases = self._walk_company("/api/v1/companies/cases", q="Acme")
        self.assertEqual(cases, [12, 10, 11])
        ein_only = self._walk_company("/api/v1/companies/filings", key="ein:123456789")
        self.assertEqual(ein_only, [1])

        grouped = self.client.get("/api/v1/companies/profile", params={"q": "Acme"}, headers=self.auth)
        self.assertEqual(grouped.status_code, 200, grouped.text)
        body = grouped.json()
        self.assertNotIn("rates", body)
        self.assertEqual(len(body["groups"]), 2)
        self.assertEqual([group["rates"]["hours"] for group in body["groups"]], [200000, 200000])

        one = self.client.get(
            "/api/v1/companies/profile",
            params={"key": "ein:123456789"},
            headers=self.auth,
        )
        self.assertEqual(one.status_code, 200, one.text)
        profile = one.json()
        self.assertIn(2023, profile["case_years"])
        self.assertNotIn(2023, profile["summary_years"])
        self.assertIn("name:ACME FOODS", [item["key"] for item in profile["related"]])

        session = self.client.get("/session")
        self.assertEqual(session.json()["host"], "127.0.0.1")
        self.assertIsInstance(session.json()["lan_base_urls"], list)

    def test_rate_limit_tells_the_caller_when_to_retry(self):
        limited = TestClient(
            create_app(replace(self.settings, rate_per_min=1)),
            client=("127.0.0.1", 50001),
        )
        try:
            first = limited.get("/api/v1/meta", headers=self.auth)
            self.assertEqual(first.status_code, 200, first.text)
            second = limited.get("/api/v1/meta", headers=self.auth)
            self.assertEqual(second.status_code, 429, second.text)
            self.assertGreaterEqual(int(second.headers["Retry-After"]), 1)
        finally:
            limited.app.state.warehouse.close()
            limited.close()

    def _walk_company(self, path: str, key: str | None = None, **extra) -> list[int]:
        seen = []
        cursor = None
        for _ in range(8):
            params = {"limit": 1}
            if "quality" in extra:
                params["quality"] = extra["quality"]
            if cursor:
                params["cursor"] = cursor
                if key:
                    params["key"] = key
            else:
                if key:
                    params["key"] = key
                params.update({name: value for name, value in extra.items() if name != "quality"})
            response = self.client.get(path, params=params, headers=self.auth)
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertLessEqual(len(body["data"]), 1)
            seen.extend(row["id"] for row in body["data"])
            if body["next"] is None:
                return seen
            self.assertNotEqual(body["next"], cursor)
            cursor = body["next"]
        self.fail("cursor did not end")


if __name__ == "__main__":
    unittest.main()
