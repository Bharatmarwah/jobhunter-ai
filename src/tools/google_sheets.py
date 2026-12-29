"""Timeout-guarded Google Sheets wrapper using Google Sheets API v4.

Supports key-based deduplication & upsert by (company_normalized, email_lower).
"""

from __future__ import annotations

from typing import Any

from src.db.config import settings
from src.tools.http_client import describe_error, get_http_client

DEFAULT_HEADERS = [
    "Company",
    "Domain",
    "Contact Name",
    "Title",
    "Email",
    "Email Type",
    "Source",
    "Confidence",
    "Draft Status",
    "Draft ID",
]


def _row_key(row: list[Any]) -> tuple[str, str]:
    company = str(row[0] if len(row) > 0 else "").strip().lower()
    email = str(row[4] if len(row) > 4 else "").strip().lower()
    return company, email


async def create_or_append_sheet(
    rows: list[list[Any]],
    sheet_id: str | None = None,
    title: str = "JobHunt Outreach Tracker",
    access_token: str | None = None,
) -> dict[str, Any]:
    """Create a Google Sheet or dedupe/upsert rows by (company, email) key."""
    target_id = sheet_id or settings.google_sheets_default_id or None
    token = access_token

    if not token:
        return {
            "ok": False,
            "sheet_id": target_id,
            "sheet_url": f"https://docs.google.com/spreadsheets/d/{target_id}" if target_id else None,
            "rows_written": 0,
            "rows_updated": 0,
            "error": (
                "Google account is not connected. Open /auth/google/start in a browser "
                "to grant Sheets access."
            ),
        }

    headers = {"Authorization": f"Bearer {token}"}
    client = get_http_client()

    # Dedupe incoming rows in memory first by (company, email) key.
    deduped_rows: list[list[Any]] = []
    seen_keys: dict[tuple[str, str], int] = {}
    for row in rows:
        key = _row_key(row)
        if not key[0] and not key[1]:
            continue
        if key in seen_keys:
            deduped_rows[seen_keys[key]] = row
        else:
            seen_keys[key] = len(deduped_rows)
            deduped_rows.append(row)

    try:
        if not target_id:
            create_resp = await client.post(
                "https://sheets.googleapis.com/v4/spreadsheets",
                headers=headers,
                json={"properties": {"title": title}},
            )
            create_resp.raise_for_status()
            created = create_resp.json()
            target_id = created["spreadsheetId"]
            sheet_url = created.get(
                "spreadsheetUrl",
                f"https://docs.google.com/spreadsheets/d/{target_id}",
            )
            values_to_append = [DEFAULT_HEADERS, *deduped_rows]
            if values_to_append:
                append_resp = await client.post(
                    f"https://sheets.googleapis.com/v4/spreadsheets/{target_id}/values/A1:append",
                    headers=headers,
                    params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
                    json={"values": values_to_append},
                )
                append_resp.raise_for_status()
            return {
                "ok": True,
                "sheet_id": target_id,
                "sheet_url": sheet_url,
                "rows_written": len(deduped_rows),
                "rows_updated": 0,
                "error": None,
            }

        sheet_url = f"https://docs.google.com/spreadsheets/d/{target_id}"

        # Fetch existing rows to dedupe/upsert by (company, email).
        existing_resp = await client.get(
            f"https://sheets.googleapis.com/v4/spreadsheets/{target_id}/values/A:J",
            headers=headers,
        )
        existing_values: list[list[Any]] = []
        if existing_resp.status_code == 200:
            existing_values = existing_resp.json().get("values") or []

        existing_key_to_row_num: dict[tuple[str, str], int] = {}
        for idx, erow in enumerate(existing_values, start=1):
            if idx == 1 and str(erow[0] if erow else "").strip().lower() == "company":
                continue
            existing_key_to_row_num[_row_key(erow)] = idx

        updates: list[dict[str, Any]] = []
        new_rows: list[list[Any]] = []
        if not existing_values:
            new_rows.append(DEFAULT_HEADERS)

        for row in deduped_rows:
            key = _row_key(row)
            row_num = existing_key_to_row_num.get(key)
            if row_num is not None:
                updates.append({"range": f"A{row_num}:J{row_num}", "values": [row]})
            else:
                new_rows.append(row)

        if updates:
            upd_resp = await client.post(
                f"https://sheets.googleapis.com/v4/spreadsheets/{target_id}/values:batchUpdate",
                headers=headers,
                json={"valueInputOption": "USER_ENTERED", "data": updates},
            )
            upd_resp.raise_for_status()

        if new_rows:
            append_resp = await client.post(
                f"https://sheets.googleapis.com/v4/spreadsheets/{target_id}/values/A1:append",
                headers=headers,
                params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
                json={"values": new_rows},
            )
            append_resp.raise_for_status()

        added_count = len(new_rows) - (1 if not existing_values and new_rows else 0)
        return {
            "ok": True,
            "sheet_id": target_id,
            "sheet_url": sheet_url,
            "rows_written": max(0, added_count),
            "rows_updated": len(updates),
            "error": None,
        }
    except Exception as exc:
        return {
            "ok": False,
            "sheet_id": target_id,
            "sheet_url": f"https://docs.google.com/spreadsheets/d/{target_id}" if target_id else None,
            "rows_written": 0,
            "rows_updated": 0,
            "error": describe_error("sheets", exc),
        }
