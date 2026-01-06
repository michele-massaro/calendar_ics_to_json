#!/usr/bin/env python3
"""Convert calendar.ics to an expanded JSON feed."""
from __future__ import annotations

import argparse
import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from dateutil import parser as date_parser
from dateutil import rrule
from icalendar import Calendar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

WINDOWS_TZ_MAP = {
    "W. Europe Standard Time": "Europe/Rome",
    "Central Europe Standard Time": "Europe/Berlin",
    "Greenwich Standard Time": "Etc/Greenwich",
    "Pacific Standard Time": "America/Los_Angeles",
    "UTC": "UTC",
}


@dataclass(frozen=True)
class TimezoneContext:
    zone: ZoneInfo
    label: str


UTC_CONTEXT = TimezoneContext(zone=ZoneInfo("UTC"), label="UTC")


def resolve_timezone(tzid: Optional[str]) -> TimezoneContext:
    if not tzid:
        return UTC_CONTEXT
    canonical = WINDOWS_TZ_MAP.get(tzid, tzid)
    try:
        return TimezoneContext(zone=ZoneInfo(canonical), label=canonical)
    except ZoneInfoNotFoundError:
        logging.warning("Unknown timezone id %s; defaulting to UTC", tzid)
        return UTC_CONTEXT


def normalize_datetime(value: Any, tz_ctx: TimezoneContext, is_all_day: bool) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo:
            return value
        return value.replace(tzinfo=tz_ctx.zone)
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=tz_ctx.zone)
    raise TypeError(f"Unsupported datetime value: {value!r}")


def extract_datetime(component, prop_name: str) -> Tuple[Optional[datetime], TimezoneContext, bool]:
    value = component.get(prop_name)
    if value is None:
        return None, UTC_CONTEXT, False
    tzid = getattr(value, "params", {}).get("TZID")
    tz_ctx = resolve_timezone(tzid)
    raw = getattr(value, "dt", value)
    is_all_day = isinstance(raw, date) and not isinstance(raw, datetime)
    dt = normalize_datetime(raw, tz_ctx, is_all_day)
    if dt.tzinfo and hasattr(dt.tzinfo, "key"):
        tz_ctx = TimezoneContext(zone=dt.tzinfo, label=getattr(dt.tzinfo, "key", tz_ctx.label))
    return dt, tz_ctx, is_all_day


def extract_list_datetimes(component, prop_name: str, default_ctx: TimezoneContext) -> List[datetime]:
    entries = component.get(prop_name)
    if not entries:
        return []
    if not isinstance(entries, list):
        entries = [entries]
    results: List[datetime] = []
    for entry in entries:
        tzid = getattr(entry, "params", {}).get("TZID")
        ctx = resolve_timezone(tzid) if tzid else default_ctx
        dts = getattr(entry, "dts", None)
        sequence: Iterable[Any]
        if dts is not None:
            sequence = [dt_prop.dt if hasattr(dt_prop, "dt") else dt_prop for dt_prop in dts]
        else:
            sequence = [getattr(entry, "dt", entry)]
        for raw in sequence:
            results.append(normalize_datetime(raw, ctx, isinstance(raw, date) and not isinstance(raw, datetime)))
    return results


def coerce_categories(component) -> List[str]:
    categories = component.get("categories")
    if not categories:
        return []
    if isinstance(categories, list):
        values = categories
    else:
        values = [categories]
    result: List[str] = []
    for value in values:
        cats = getattr(value, "cats", None)
        if cats:
            result.extend(str(item) for item in cats)
        elif isinstance(value, (list, tuple)):
            result.extend(str(item) for item in value)
        else:
            result.append(str(value))
    return result


def parse_text(component, name: str) -> Optional[str]:
    value = component.get(name)
    if value is None:
        return None
    return str(value)


def collect_extended_properties(component) -> Dict[str, Any]:
    extra: Dict[str, Any] = {}
    for key, val in component.property_items():
        if key.upper().startswith("X-"):
            render = getattr(val, "to_ical", None)
            extra[key.upper()] = render().decode() if callable(render) else str(val)
    return extra


def to_iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def to_utc_iso(dt: Optional[datetime]) -> Optional[str]:
    if not dt:
        return None
    return dt.astimezone(timezone.utc).isoformat()


def key_for_dt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def compute_end(component, start_dt: Optional[datetime]) -> Optional[datetime]:
    end_dt, _, _ = extract_datetime(component, "dtend")
    if end_dt:
        return end_dt
    duration = component.get("duration")
    if duration and start_dt:
        delta = getattr(duration, "dt", duration)
        if isinstance(delta, timedelta):
            return start_dt + delta
    return start_dt


def build_rruleset(component, dtstart: datetime) -> rrule.rruleset:
    rules = rrule.rruleset()
    rrule_value = component.get("rrule")
    if rrule_value:
        rule_str = rrule_value.to_ical().decode()
        rules.rrule(rrule.rrulestr(rule_str, dtstart=dtstart))
    else:
        rules.rdate(dtstart)
    rdate_values = extract_list_datetimes(component, "rdate", TimezoneContext(dtstart.tzinfo, getattr(dtstart.tzinfo, "key", "UTC")))
    for rdate_value in rdate_values:
        rules.rdate(rdate_value)
    exdates = extract_list_datetimes(component, "exdate", TimezoneContext(dtstart.tzinfo, getattr(dtstart.tzinfo, "key", "UTC")))
    for exdate in exdates:
        rules.exdate(exdate)
    return rules


def iterate_occurrences(rules: rrule.rruleset, range_start: Optional[datetime], range_end: Optional[datetime], max_count: Optional[int]) -> Iterable[datetime]:
    produced = 0
    for occurrence in rules:
        occ_utc = occurrence.astimezone(timezone.utc)
        if range_end and occ_utc > range_end:
            break
        if not range_start or occ_utc >= range_start:
            yield occurrence
            produced += 1
            if max_count and produced >= max_count:
                break


def override_lookup(overrides: List[Any]) -> Dict[str, Any]:
    mapping: Dict[str, Any] = {}
    for override in overrides:
        recurrence = override.get("recurrence-id")
        if not recurrence:
            continue
        raw = getattr(recurrence, "dt", None)
        tzid = getattr(recurrence, "params", {}).get("TZID")
        ctx = resolve_timezone(tzid)
        base_dt = normalize_datetime(raw, ctx, isinstance(raw, date) and not isinstance(raw, datetime))
        mapping[key_for_dt(base_dt)] = override
    return mapping


def component_payload(component, start_dt: datetime, end_dt: Optional[datetime], tz_ctx: TimezoneContext, is_all_day: bool, *, original_start: Optional[datetime], is_exception: bool, recurrence_id: Optional[datetime]) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "uid": str(component.get("uid")),
        "summary": parse_text(component, "summary"),
        "description": parse_text(component, "description"),
        "location": parse_text(component, "location"),
        "status": parse_text(component, "status"),
        "categories": coerce_categories(component),
        "start": to_iso(start_dt),
        "end": to_iso(end_dt),
        "start_utc": to_utc_iso(start_dt),
        "end_utc": to_utc_iso(end_dt),
        "timezone": tz_ctx.label,
        "is_all_day": is_all_day,
        "is_exception": is_exception,
        "original_start": to_iso(original_start),
        "original_start_utc": to_utc_iso(original_start),
        "recurrence_id": to_iso(recurrence_id),
        "recurrence_id_utc": to_utc_iso(recurrence_id),
        "extended_properties": collect_extended_properties(component),
    }
    cancelled = payload["status"].upper() == "CANCELLED" if payload["status"] else False
    payload["is_cancelled"] = cancelled
    return payload


def expand_event(master, overrides: List[Any], range_start: Optional[datetime], range_end: Optional[datetime], max_count: Optional[int]) -> List[Dict[str, Any]]:
    dtstart, tz_ctx, is_all_day = extract_datetime(master, "dtstart")
    if not dtstart:
        return []
    dtend = compute_end(master, dtstart)
    rules = build_rruleset(master, dtstart)
    override_map = override_lookup(overrides)
    expanded: List[Dict[str, Any]] = []
    for occurrence in iterate_occurrences(rules, range_start, range_end, max_count):
        base_key = key_for_dt(occurrence)
        override_component = override_map.get(base_key)
        if override_component:
            override_start, override_tz, override_all_day = extract_datetime(override_component, "dtstart")
            override_end = compute_end(override_component, override_start)
            recurrence_id_dt, _, _ = extract_datetime(override_component, "recurrence-id")
            payload = component_payload(
                override_component,
                override_start,
                override_end,
                override_tz,
                override_all_day,
                original_start=occurrence,
                is_exception=True,
                recurrence_id=recurrence_id_dt,
            )
        else:
            payload = component_payload(
                master,
                occurrence,
                occurrence + (dtend - dtstart) if dtend else occurrence,
                tz_ctx,
                is_all_day,
                original_start=None,
                is_exception=False,
                recurrence_id=None,
            )
        if payload.get("is_cancelled"):
            continue
        expanded.append(payload)
    return expanded


def group_events(calendar: Calendar) -> Dict[str, Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = {}
    for component in calendar.walk():
        if component.name != "VEVENT":
            continue
        uid = str(component.get("uid"))
        bucket = grouped.setdefault(uid, {"master": None, "overrides": []})
        if component.get("recurrence-id"):
            bucket["overrides"].append(component)
        else:
            bucket["master"] = component
    return grouped


def parse_range(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    dt = date_parser.isoparse(value)
    if not dt.tzinfo:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def load_calendar(path: Path) -> Calendar:
    with path.open("rb") as handler:
        return Calendar.from_ical(handler.read())


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Convert ICS calendar to expanded JSON")
    parser.add_argument("--input", default="calendar.ics", help="Path to the source ICS file")
    parser.add_argument("--output", default="calendar.json", help="Path to write the JSON output")
    parser.add_argument("--range-start", dest="range_start", help="ISO timestamp (UTC) to include occurrences from")
    parser.add_argument("--range-end", dest="range_end", help="ISO timestamp (UTC) to include occurrences until")
    parser.add_argument("--max-occurrences", dest="max_occurrences", type=int, default=10000, help="Safety cap for infinite recurrences")
    parser.add_argument("--indent", type=int, default=None, help="Pretty-print JSON with the given indent")
    parser.add_argument("--log-level", default="INFO", help="Logging level (DEBUG, INFO, WARNING, ERROR)")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO), format="%(levelname)s %(message)s")
    calendar_path = Path(args.input)
    output_path = Path(args.output)
    calendar = load_calendar(calendar_path)
    grouped = group_events(calendar)
    range_start = parse_range(args.range_start)
    range_end = parse_range(args.range_end)
    occurrences: List[Dict[str, Any]] = []
    for uid, bundle in grouped.items():
        master = bundle.get("master")
        if master is None:
            logging.warning("Skipping UID %s with no master event", uid)
            continue
        expanded = expand_event(master, bundle.get("overrides", []), range_start, range_end, args.max_occurrences)
        occurrences.extend(expanded)
    occurrences.sort(key=lambda item: item.get("start_utc") or item.get("start"))
    output_path.write_text(json.dumps(occurrences, indent=args.indent), encoding="utf-8")
    logging.info("Wrote %d expanded events to %s", len(occurrences), output_path)


if __name__ == "__main__":
    main()
