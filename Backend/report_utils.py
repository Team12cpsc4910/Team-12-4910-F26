"""Helpers shared by the report pages: date-range filters and CSV downloads."""
import csv
import io
from datetime import date, datetime, timedelta

from flask import Response


class ReportFilterError(ValueError):
    pass


def parse_date_range(args):
    """Read the optional From/To dates (YYYY-MM-DD, both inclusive) from the query string.

    Returns (start, end_exclusive, values) where start/end_exclusive are datetimes or None,
    ready for `col >= start AND col < end_exclusive`, and values are the cleaned strings to
    put back in the form. Raises ReportFilterError for a bad date or a backwards range.
    """
    values = {key: (args.get(key) or '').strip()[:10] for key in ('start', 'end')}
    parsed = {}
    for key, label in (('start', 'From'), ('end', 'To')):
        if values[key]:
            try:
                parsed[key] = datetime.strptime(values[key], '%Y-%m-%d').date()
            except ValueError:
                raise ReportFilterError(f'Enter the {label} date as a valid date.') from None
    start, end = parsed.get('start'), parsed.get('end')
    if start and end and start > end:
        raise ReportFilterError('The From date must be on or before the To date.')
    return (datetime.combine(start, datetime.min.time()) if start else None,
            datetime.combine(end + timedelta(days=1), datetime.min.time()) if end else None,
            values)


def date_range_label(values):
    """Human label for the chosen range, e.g. "Nov 01, 2026 – Nov 29, 2026" or "All dates"."""
    def nice(text):
        return date.fromisoformat(text).strftime('%b %d, %Y')
    start, end = values.get('start'), values.get('end')
    if start and end:
        return f'{nice(start)} – {nice(end)}'
    if start:
        return f'Since {nice(start)}'
    if end:
        return f'Through {nice(end)}'
    return 'All dates'


def csv_safe(value):
    """Stop spreadsheet apps from running text that starts like a formula."""
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + value
    return value


def csv_response(filename, header, rows):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(header)
    writer.writerows([[csv_safe(value) for value in row] for row in rows])
    return Response(output.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename={filename}'})
