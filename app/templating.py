from fastapi.templating import Jinja2Templates

from .extraction.normalize import date_to_display, paise_to_display, paise_to_plain

templates = Jinja2Templates(directory="app/templates")
templates.env.filters["money"] = paise_to_display
templates.env.filters["plain"] = paise_to_plain
templates.env.filters["ddmmyyyy"] = date_to_display


def _ts(dt):
    if dt is None:
        return ""
    # Show times in IST for the business; the DB stores timezone-aware UTC.
    from datetime import timedelta, timezone
    ist = timezone(timedelta(hours=5, minutes=30))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ist).strftime("%d-%m-%Y %H:%M:%S IST")


templates.env.filters["ts"] = _ts
