"""Bounded, read-only SEC submission metadata; no filing-body downloads."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import html
import json
import os
import re
import threading
import time

MAX_SUBMISSION_BYTES = 2 * 1024 * 1024
MAX_SUBMISSION_ROWS = 10_000
PARSER_VERSION = "4"  # Recheck snapshots that silently discarded conflicting duplicate accessions.
DEFAULT_FORMS = ("10-K", "10-Q", "8-K", "20-F", "40-F", "6-K")
FORM_LABELS = {
    "10-K": "Annual report", "10-Q": "Quarterly report", "8-K": "Current report",
    "20-F": "Foreign annual report", "40-F": "Canadian annual report",
    "6-K": "Foreign issuer report",
}
CONTACT_ENV = "SIGNAL_DASH_SEC_CONTACT"
# Concise explanations of SEC Form 8-K item codes, not inferred outcomes.
# https://www.sec.gov/files/form8-k.pdf (verified October 11, 2026).
ITEM_LABELS = {
    "1.01": "Material agreement", "1.02": "Agreement ended", "1.03": "Bankruptcy",
    "1.04": "Mine safety", "1.05": "Material cyber incident",
    "2.01": "Acquisition / asset sale", "2.02": "Results of operations",
    "2.03": "Debt / financial obligation", "2.04": "Debt acceleration",
    "2.05": "Restructuring costs", "2.06": "Asset impairment",
    "3.01": "Listing status", "3.02": "Unregistered equity sale", "3.03": "Shareholder rights",
    "4.01": "Auditor change", "4.02": "Unreliable financial statements",
    "5.01": "Control change", "5.02": "Leadership / compensation",
    "5.03": "Charter / fiscal year", "5.04": "Benefit-plan trading pause",
    "5.05": "Ethics policy", "5.06": "Shell status", "5.07": "Shareholder vote",
    "5.08": "Shareholder nominations", "7.01": "Regulation FD disclosure",
    "8.01": "Other event", "9.01": "Financial statements / exhibits",
}


def current_report_label(numbers: list[str]) -> str:
    if not numbers:
        return FORM_LABELS["8-K"]
    # Keep the existing results hint first. Every supplied code still appears
    # in the complete body; title width does not silently discard event types.
    ordered = (["2.02"] if "2.02" in numbers else []) + [number for number in numbers if number != "2.02"]
    labels = [ITEM_LABELS.get(number, f"Unmapped item {number}") for number in ordered]
    label = " + ".join(labels[:3])
    return label + (f" +{len(labels) - 3} more" if len(labels) > 3 else "")


def normalized_cik(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("SEC cik must be a 1-10 digit company identifier")
    value = str(value)
    if not re.fullmatch(r"[0-9]{1,10}", value) or int(value) == 0:
        raise ValueError("SEC cik must be a 1-10 digit company identifier")
    return value.zfill(10)


def submissions_url(cik: object) -> str:
    return f"https://data.sec.gov/submissions/CIK{normalized_cik(cik)}.json"


def filing_limit(value: str = "30") -> int:
    if not re.fullmatch(r"[0-9]{1,3}", value) or not 1 <= int(value) <= 100:
        raise ValueError("SEC limit must be an integer between 1 and 100")
    return int(value)


def form_types(value: object = DEFAULT_FORMS) -> tuple[str, ...]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ValueError("SEC forms must be an array of financial report form names") from None
    if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= len(DEFAULT_FORMS) or any(
        not isinstance(form, str) or form not in DEFAULT_FORMS for form in value
    ):
        raise ValueError("SEC forms must contain 10-K, 10-Q, 8-K, 20-F, 40-F, or 6-K")
    return tuple(sorted(set(value)))


def sec_user_agent(contact: str = "") -> str:
    # A config-scoped fallback avoids changing the environment of other
    # sources/configs. An explicitly empty environment override disables SEC.
    contact = os.environ.get(CONTACT_ENV, contact)
    if not isinstance(contact, str) or len(contact) > 254 or ".." in contact or not re.fullmatch(
        r"[A-Za-z0-9._%+-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}", contact
    ):
        # Never include the supplied value in a diagnostic or cached source state.
        raise ValueError(f"Set [sec].contact in your private config or {CONTACT_ENV} to a valid contact email before SEC polling; cached filings remain readable")
    return f"SignalDashCLI/0.1 ({contact})"


class RequestGate:
    """Reserve at most two SEC request starts per second across source workers."""

    def __init__(self) -> None:
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            delay = self._next - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            # Do not issue accumulated reservations in a burst after a stall.
            self._next = time.monotonic() + 0.5


REQUEST_GATE = RequestGate()


def _text(value: str) -> str:
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", value).split())[:512]


def _date(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("SEC returned an invalid filing date; keeping cached content")
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValueError("SEC returned an invalid filing date; keeping cached content") from None
    return value


def parse_submissions(
    cik: object, payload: bytes, forms: object = DEFAULT_FORMS, limit: str = "30",
) -> list[dict[str, str]]:
    expected, selected, count = normalized_cik(cik), form_types(forms), filing_limit(limit)
    if len(payload) > MAX_SUBMISSION_BYTES:
        raise ValueError("SEC metadata exceeds 2 MiB limit; keeping cached content")
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError):
        raise ValueError("SEC did not return valid submission metadata; keeping cached content") from None
    try:
        actual = normalized_cik(data.get("cik")) if isinstance(data, dict) else ""
    except ValueError:
        actual = ""
    if actual != expected:
        raise ValueError("SEC metadata does not match the configured company; keeping cached content")
    name = data.get("name")
    if not isinstance(name, str) or not _text(name):
        raise ValueError("SEC metadata lacks the company name; keeping cached content")
    filings = data.get("filings")
    recent = filings.get("recent") if isinstance(filings, dict) else None
    required = ("accessionNumber", "form", "filingDate", "primaryDocument")
    optional = ("acceptanceDateTime", "reportDate", "items", "primaryDocDescription")
    if not isinstance(recent, dict) or any(not isinstance(recent.get(key), list) for key in required):
        raise ValueError("SEC metadata lacks recent filing columns; keeping cached content")
    rows = len(recent["accessionNumber"])
    columns = required + tuple(key for key in optional if key in recent)
    if rows > MAX_SUBMISSION_ROWS or any(
        not isinstance(recent.get(key), list) or len(recent[key]) != rows
        for key in columns
    ):
        raise ValueError("SEC filing columns are misaligned or too large; keeping cached content")
    result, seen = [], {}
    for index in range(rows):
        form = recent["form"][index]
        if not isinstance(form, str):
            raise ValueError("SEC returned an invalid filing form; keeping cached content")
        base = form.removesuffix("/A")
        if base not in selected:
            continue
        accession, document = recent["accessionNumber"][index], recent["primaryDocument"][index]
        if not isinstance(accession, str) or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession):
            raise ValueError("SEC returned an invalid accession number; keeping cached content")
        if not isinstance(document, str) or ".." in document or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,255}", document):
            raise ValueError("SEC returned an invalid document name; keeping cached content")
        # Only identical selected-record metadata can share an accession.
        # Check before coalescing, including records beyond the output limit;
        # otherwise source order can silently hide a different event or date.
        signature = tuple(recent[key][index] for key in columns)
        if accession in seen:
            if seen[accession] != signature:
                raise ValueError("conflicting SEC filing metadata; keeping cached content")
            continue
        seen[accession] = signature
        filed = _date(recent["filingDate"][index])
        published = filed
        date_kind = "filed"
        lines = [f"Filing date: {filed}"]
        accepted = recent["acceptanceDateTime"][index] if "acceptanceDateTime" in recent else ""
        try:
            timestamp = datetime.fromisoformat(accepted.replace("Z", "+00:00")) if isinstance(accepted, str) and accepted else None
        except ValueError:
            timestamp = None
        if timestamp is not None and timestamp.tzinfo is not None:
            published = timestamp.astimezone(timezone.utc).isoformat()
            date_kind = "accepted"
            lines.append(f"SEC accepted: {published}")
        else:
            lines.append("Acceptance time unavailable; sorting uses the filing day, not an inferred event time.")
        report = recent["reportDate"][index] if "reportDate" in recent else ""
        if report:
            lines.append(f"Reporting period / event date: {_date(report)}")
        item_numbers = recent["items"][index] if "items" in recent else ""
        if not isinstance(item_numbers, str):
            raise ValueError("SEC returned invalid filing items; keeping cached content")
        numbers = [part.strip() for part in item_numbers.split(",") if part.strip()]
        if any(not re.fullmatch(r"[0-9]{1,2}\.[0-9]{2}", number) for number in numbers):
            raise ValueError("SEC returned invalid filing items; keeping cached content")
        numbers = list(dict.fromkeys(numbers))
        if numbers:
            lines.append("Reported items: " + ", ".join(numbers))
        if base == "8-K":
            if numbers:
                lines.extend(["", "8-K categories (metadata):"])
                lines.extend(f"{number} · {ITEM_LABELS.get(number, 'Unmapped item')}" for number in numbers)
            else:
                lines.append("Detailed 8-K item categories unavailable; this report is still included.")
            lines.append("These are metadata categories, not financial outcomes or AI relevance.")
        label = current_report_label(numbers) if base == "8-K" else FORM_LABELS[base]
        if form.endswith("/A"):
            label += " (amended)"
        description = recent["primaryDocDescription"][index] if "primaryDocDescription" in recent else ""
        if isinstance(description, str) and description:
            lines.append(f"SEC document description: {_text(description)}")
        lines.extend(["", "Filing metadata only, not the report or its financial figures.",
                      "Open original for the full report. The form category does not establish AI relevance."])
        result.append({
            "id": f"sec:{expected}:{accession}", "title": f"{_text(name)} · {form} · {label}",
            "url": f"https://www.sec.gov/Archives/edgar/data/{int(expected)}/{accession.replace('-', '')}/{document}",
            "published": published, "body": html.escape("\n".join(lines)), "_kind": "filing",
            "categories": json.dumps([base]), "_sec_cik": expected, "_sec_accession": accession,
            "_sec_date_kind": date_kind,
        })
    return sorted(result, key=lambda item: item["published"], reverse=True)[:count]


def load_filings(
    cik: object, forms: object, limit: str, fetch: Callable[[str], bytes],
) -> list[dict[str, str]]:
    form_types(forms)
    filing_limit(limit)
    return parse_submissions(cik, fetch(submissions_url(cik)), forms, limit)
