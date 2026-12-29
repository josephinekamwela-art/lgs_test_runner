"""Google Sheets client, parsing, and cell operations."""

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any

import gspread
from fastapi import HTTPException
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials as ServiceAccountCredentials

# Colors for status cells
GREEN = {"red": 0.7, "green": 0.9, "blue": 0.7}
RED = {"red": 0.95, "green": 0.7, "blue": 0.7}
WHITE = {"red": 1.0, "green": 1.0, "blue": 1.0}

logger = logging.getLogger(__name__)

TOKEN_FILE = "token.json"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

# Spreadsheet layout: tests on the first worksheet, service config on the second.
TESTS_WORKSHEET_INDEX = 0
CONFIG_WORKSHEET_INDEX = 1
CONFIG_LABELS = ("service", "repo", "parent_module")
# Each fixture is its own config row: "fixture.<name>" in column A, "module:function" in B.
FIXTURE_LABEL_PREFIX = "fixture."


@dataclass(frozen=True)
class ServiceConfig:
    """The service described by the config worksheet."""

    name: str
    repo: str
    parent_module: str
    # Fixture name -> "package.module:function" factory. Test rows pick one by name.
    fixtures: dict[str, str] = field(default_factory=dict)


def parse_service_config(rows: list[list[str]]) -> ServiceConfig:
    """Build the service config from config worksheet rows.

    Each row is a label in column A and its value in column B. Blank rows are skipped.
    The labels in CONFIG_LABELS are required; any number of "fixture.<name>" rows may follow.
    Raises ValueError on unknown, repeated or missing labels, empty values, malformed
    fixtures, or anything past column B.
    """
    values: dict[str, str] = {}
    fixtures: dict[str, str] = {}
    for i, cells in enumerate(rows):
        row = i + 1
        label = cells[0].strip() if cells else ""
        value = cells[1].strip() if len(cells) > 1 else ""

        if any(c.strip() for c in cells[2:]):
            raise ValueError(f"Config sheet row {row}: only columns A and B are read")
        if not label:
            if value:
                raise ValueError(f"Config sheet row {row}: value '{value}' has no label")
            continue  # blank row
        if label in values or label in fixtures:
            raise ValueError(f"Config sheet row {row}: duplicate label '{label}'")

        if label.startswith(FIXTURE_LABEL_PREFIX):
            name = label.removeprefix(FIXTURE_LABEL_PREFIX)
            if not re.fullmatch(r"\w+", name):
                raise ValueError(
                    f"Config sheet row {row}: fixture name in '{label}' must be letters, "
                    "digits or underscores"
                )
            if not re.fullmatch(r"[\w.]+:\w+", value):
                raise ValueError(
                    f"Config sheet row {row}: '{label}' must look like "
                    f"'package.module:function', got '{value}'"
                )
            fixtures[name] = value
        elif label in CONFIG_LABELS:
            values[label] = value
        else:
            raise ValueError(
                f"Config sheet row {row}: unknown label '{label}', expected one of "
                f"{list(CONFIG_LABELS)} or '{FIXTURE_LABEL_PREFIX}<name>'"
            )

    missing = [label for label in CONFIG_LABELS if label not in values]
    if missing:
        raise ValueError(f"Config sheet is missing labels: {missing}")

    empty = [label for label in CONFIG_LABELS if not values[label]]
    if empty:
        raise ValueError(f"Config sheet: {empty} must have a value")

    return ServiceConfig(values["service"], values["repo"], values["parent_module"], fixtures)


def load_service_config(spreadsheet: gspread.Spreadsheet) -> ServiceConfig:
    """Read the spreadsheet's service config from the config worksheet."""
    worksheet = spreadsheet.get_worksheet(CONFIG_WORKSHEET_INDEX)
    return parse_service_config(worksheet.get_all_values())


def get_sheets_client() -> gspread.Client:
    """Get authenticated gspread client.

    Supports:
    - GOOGLE_SERVICE_ACCOUNT_FILE env var pointing to JSON file (for Docker/server)
    - token.json file (for local OAuth)
    """
    sa_file = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE")
    if sa_file and os.path.exists(sa_file):
        creds = ServiceAccountCredentials.from_service_account_file(sa_file, scopes=SCOPES)
        logger.info("Using service account %s", creds.service_account_email)
        return gspread.authorize(creds)

    if os.path.exists(TOKEN_FILE):
        logger.info("Using OAuth token from %s", TOKEN_FILE)
        creds = OAuthCredentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(TOKEN_FILE, "w") as f:
                f.write(creds.to_json())
        return gspread.authorize(creds)

    raise HTTPException(
        500,
        "No credentials found. Set GOOGLE_SERVICE_ACCOUNT_FILE or run OAuth flow locally.",
    )


def extract_spreadsheet_id(value: str) -> str:
    """Extract spreadsheet ID from URL or return as-is."""
    match = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", value)
    return match.group(1) if match else value.strip()


def parse_input(input_str: str) -> list[Any]:
    """Parse input string into arguments."""
    if not input_str or not input_str.strip():
        return []

    args = []
    pattern = r"""(?:"[^"]*"|'[^']*'|[^,]+)"""
    parts = re.findall(pattern, input_str)

    for part in parts:
        part = part.strip()
        if not part:
            continue
        if (part.startswith('"') and part.endswith('"')) or (
            part.startswith("'") and part.endswith("'")
        ):
            args.append(part[1:-1])
        else:
            try:
                args.append(int(part) if "." not in part else float(part))
            except ValueError:
                args.append(part)
    return args


def normalize_value(value: Any) -> Any:
    """Normalize value for comparison."""
    if isinstance(value, str):
        value = value.strip()
        try:
            return int(value) if "." not in value else float(value)
        except ValueError:
            return value
    return value
