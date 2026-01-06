# Calendar Converter

Python utility that expands every event in `calendar.ics` (including recurring series and their exceptions) and emits a flattened JSON feed.

## Features

- Parses ICS files created by Outlook/Exchange (handles `X-MICROSOFT-*` fields and Windows timezone IDs).
- Expands `RRULE`, `RDATE`, `EXDATE`, and `RECURRENCE-ID` overrides so each JSON entry represents a single concrete occurrence.
- Normalizes timestamps to both local time (per event timezone) and UTC for easier downstream processing.
- Preserves metadata like summary, description, location, categories, status, and extended properties.

## Requirements

- Python 3.11+ (needed for the standard `zoneinfo` module).
- Install dependencies once:

```bash
pip install -r requirements.txt
```

### Optional: Python virtual environment

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Usage

Run the converter from the project root. By default it reads `calendar.ics` and writes `calendar.json`.

```bash
python convert_calendar.py --indent 2
```

### Common options

- `--input`: path to the source ICS file (default `calendar.ics`).
- `--output`: JSON destination path (default `calendar.json`).
- `--range-start`, `--range-end`: ISO timestamps (UTC) that bound the expansion window, e.g. `2025-01-01T00:00:00Z`.
- `--max-occurrences`: safety cap per series (default `10000`). Increase it for very long recurrences.
- `--log-level`: switch to `DEBUG` for verbose diagnostics.
- `--indent`: pretty-print JSON with the provided indentation level (default `None`).

### Example

```bash
python convert_calendar.py \
  --input calendar.ics \
  --output calendar.json \
  --range-start 2025-01-01T00:00:00Z \
  --range-end 2025-06-30T23:59:59Z \
  --indent 2
```

## Output Format

Each JSON array item contains (non-exhaustive list):

- `uid`: event identifier.
- `summary`, `description`, `location`, `categories`, `status`.
- `start`, `end`: ISO strings in the event timezone; `start_utc`, `end_utc`: UTC equivalents.
- `timezone`: canonical IANA zone label used during normalization.
- `is_all_day`, `is_exception`, `is_cancelled` flags.
- `original_start`, `original_start_utc`: slot from the parent recurrence (for exceptions).
- `recurrence_id`, `recurrence_id_utc`: original override timestamp if supplied.
- `extended_properties`: dictionary of `X-*` ICS attributes.

## Timezone Mapping

The script maps common Windows timezone IDs (e.g., `W. Europe Standard Time`) to IANA names. If your calendar references additional IDs, extend the `WINDOWS_TZ_MAP` dictionary in `convert_calendar.py` before running the conversion.

## Troubleshooting

- **Unknown timezone warning**: add the missing Windows→IANA mapping as described above.
- **Events missing from JSON**: raise `--max-occurrences` or widen the date range filters.
- **Cancelled instances still appear**: ensure the ICS marks them with `STATUS:CANCELLED`; the converter drops those automatically.

## License

This project currently has no explicit license. Add one if you plan to distribute the tool publicly.
