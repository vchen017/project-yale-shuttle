"""Date-range parsing shared by the pages that take a from/to range (#215).

The accuracy dashboard and the crowding page both read the same
`?from=&to=` query params with the same rules, so the parsing lives here
once and the views pass their own defaults and limits.
"""

import datetime as dt


def parse_date_range(request, default_start, default_end, max_days):
    """(start, end, error): the Eastern date range the `from`/`to` query
    params ask for, falling back to the default with a message when a value
    isn't a date, the range runs backwards, or it is longer than max_days."""
    start, end = _date(request.GET.get("from")), _date(request.GET.get("to"))
    if start is None and request.GET.get("from"):
        return default_start, default_end, "Use YYYY-MM-DD dates, like 2026-11-10."
    if end is None and request.GET.get("to"):
        return default_start, default_end, "Use YYYY-MM-DD dates, like 2026-11-16."
    start, end = start or default_start, end or default_end
    if start > end:
        return default_start, default_end, "'From' is after 'To'."
    if (end - start).days >= max_days:
        return default_start, default_end, f"Pick at most {max_days} days at a time."
    return start, end, None


def _date(value):
    try:
        return dt.date.fromisoformat(value) if value else None
    except ValueError:
        return None
