"""Canonical columns and the code lists published with OSHA ITA data."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Field:
    name: str
    kind: str


SQL_TYPE = {
    "bigint": "BIGINT",
    "double": "DOUBLE",
    "varchar": "VARCHAR",
    "date": "DATE",
    "timestamp": "TIMESTAMP",
}

# Row-level rates are blank below this many hours. Ten full-time workers
# is about 20,000 hours, which is where a single case stops dominating the rate.
RATE_MIN_HOURS = 20_000
HOURS_PER_RATE_BASE = 200_000

SUMMARY_FIELDS: tuple[Field, ...] = (
    Field("id", "bigint"),
    Field("establishment_id", "varchar"),
    Field("establishment_name", "varchar"),
    Field("ein", "varchar"),
    Field("company_name", "varchar"),
    Field("street_address", "varchar"),
    Field("city", "varchar"),
    Field("state", "varchar"),
    Field("zip_code", "varchar"),
    Field("naics_code", "varchar"),
    Field("naics_year", "bigint"),
    Field("industry_description", "varchar"),
    Field("establishment_type", "varchar"),
    Field("size", "varchar"),
    Field("annual_average_employees", "double"),
    Field("total_hours_worked", "double"),
    Field("no_injuries_illnesses", "bigint"),
    Field("total_deaths", "double"),
    Field("total_dafw_cases", "double"),
    Field("total_djtr_cases", "double"),
    Field("total_other_cases", "double"),
    Field("total_dafw_days", "double"),
    Field("total_djtr_days", "double"),
    Field("total_injuries", "double"),
    Field("total_skin_disorders", "double"),
    Field("total_respiratory_conditions", "double"),
    Field("total_poisonings", "double"),
    Field("total_hearing_loss", "double"),
    Field("total_other_illnesses", "double"),
    Field("year_filing_for", "bigint"),
    Field("created_timestamp", "varchar"),
    Field("date_submitted", "date"),
    Field("change_reason", "varchar"),
    Field("source_file", "varchar"),
    Field("source_ingested_at", "timestamp"),
    Field("employer_key", "varchar"),
)

CASE_FIELDS: tuple[Field, ...] = (
    Field("id", "bigint"),
    Field("establishment_id", "varchar"),
    Field("establishment_name", "varchar"),
    Field("ein", "varchar"),
    Field("company_name", "varchar"),
    Field("street_address", "varchar"),
    Field("city", "varchar"),
    Field("state", "varchar"),
    Field("zip_code", "varchar"),
    Field("naics_code", "varchar"),
    Field("naics_year", "bigint"),
    Field("industry_description", "varchar"),
    Field("establishment_type", "varchar"),
    Field("size", "varchar"),
    Field("annual_average_employees", "double"),
    Field("total_hours_worked", "double"),
    Field("case_number", "varchar"),
    Field("job_description", "varchar"),
    Field("soc_code", "varchar"),
    Field("soc_description", "varchar"),
    Field("soc_reviewed", "varchar"),
    Field("soc_probability", "double"),
    Field("unexpected_naics_soc_combo", "varchar"),
    Field("date_of_incident", "date"),
    Field("incident_outcome", "varchar"),
    Field("dafw_num_away", "double"),
    Field("djtr_num_tr", "double"),
    Field("type_of_incident", "varchar"),
    Field("time_started_work", "varchar"),
    Field("time_of_incident", "varchar"),
    Field("time_unknown", "varchar"),
    Field("date_of_death", "date"),
    Field("created_timestamp", "varchar"),
    Field("date_submitted", "date"),
    Field("year_filing_for", "bigint"),
    Field("new_nar_what_happened", "varchar"),
    Field("new_nar_before_incident", "varchar"),
    Field("new_incident_location", "varchar"),
    Field("new_nar_injury_illness", "varchar"),
    Field("new_nar_object_substance", "varchar"),
    Field("new_incident_description", "varchar"),
    Field("nature_code_pred", "varchar"),
    Field("nature_title_pred", "varchar"),
    Field("part_code_pred", "varchar"),
    Field("part_title_pred", "varchar"),
    Field("event_code_pred", "varchar"),
    Field("event_title_pred", "varchar"),
    Field("source_code_pred", "varchar"),
    Field("source_title_pred", "varchar"),
    Field("sec_source_code_pred", "varchar"),
    Field("sec_source_title_pred", "varchar"),
    Field("source_file", "varchar"),
    Field("source_ingested_at", "timestamp"),
    Field("employer_key", "varchar"),
)

DATASETS = {
    "summary_300a": SUMMARY_FIELDS,
    "case_detail": CASE_FIELDS,
}

DATASET_LABELS = {
    "summary_300a": "Form 300A summary",
    "case_detail": "Case detail",
}

# Columns the views add. A source file must not write these names.
GENERATED_COLUMNS = {
    "recordable_cases",
    "dart_cases",
    "trir",
    "dart_rate",
    "severity_rate",
    "establishment_type_label",
    "size_label",
    "incident_outcome_label",
    "type_of_incident_label",
}

ESTABLISHMENT_TYPE = {
    "1": "Private industry",
    "2": "State government",
    "3": "Local government",
}

SIZE_LABELS = {
    "1": "Fewer than 20 employees",
    "2": "20–249 employees",
    "21": "20–99 employees",
    "22": "100–249 employees",
    "3": "250 or more employees",
}

INCIDENT_OUTCOME = {
    "1": "Death",
    "2": "Days away from work",
    "3": "Job transfer or restriction",
    "4": "Other recordable case",
}

INCIDENT_TYPE = {
    "1": "Injury",
    "2": "Skin disorder",
    "3": "Respiratory condition",
    "4": "Poisoning",
    "5": "Hearing loss",
    "6": "Other illness",
}

NAICS2 = {
    "11": "Agriculture, forestry, fishing, and hunting",
    "21": "Mining, quarrying, and oil and gas",
    "22": "Utilities",
    "23": "Construction",
    "31": "Manufacturing",
    "32": "Manufacturing",
    "33": "Manufacturing",
    "42": "Wholesale trade",
    "44": "Retail trade",
    "45": "Retail trade",
    "48": "Transportation and warehousing",
    "49": "Transportation and warehousing",
    "51": "Information",
    "52": "Finance and insurance",
    "53": "Real estate and rental and leasing",
    "54": "Professional, scientific, and technical services",
    "55": "Management of companies",
    "56": "Administrative and support and waste services",
    "61": "Educational services",
    "62": "Health care and social assistance",
    "71": "Arts, entertainment, and recreation",
    "72": "Accommodation and food services",
    "81": "Other services",
    "92": "Public administration",
}

STATE_NAMES = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "DC": "District of Columbia",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
    "AS": "American Samoa",
    "GU": "Guam",
    "MP": "Northern Mariana Islands",
    "PR": "Puerto Rico",
    "VI": "U.S. Virgin Islands",
}

def label_sql(column: str, mapping: dict[str, str]) -> str:
    lines = [f'CASE "{column}"']
    for code, label in mapping.items():
        escaped = label.replace("'", "''")
        lines.append(f"  WHEN '{code}' THEN '{escaped}'")
    lines.append("  ELSE NULL END")
    return "\n".join(lines)
