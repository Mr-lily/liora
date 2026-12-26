"""Public, display-only fields of the client release manifest (never expose APK access from history)."""
from datetime import date

HISTORY_LIMIT = 12
NOTES_LIMIT = 6000


def public_date(value):
    if not isinstance(value, str) or len(value) != 10:
        return ""
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return ""
    return value if parsed.isoformat() == value else ""


def _text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def public_history(manifest, current_code, *, include_top=False):
    """Only previous, named releases; same-code retries never duplicate the active release."""
    if not isinstance(manifest, dict):
        return []
    history = manifest.get("history")
    entries = ([manifest] if include_top else []) + (history[:HISTORY_LIMIT] if isinstance(history, list) else [])
    releases = {}
    for row in entries:
        if not isinstance(row, dict):
            continue
        code = row.get("version_code")
        if type(code) is not int or not 0 < code < current_code or code in releases:
            continue
        name = _text(row.get("version_name"), 72)
        if name:
            releases[code] = dict(version_code=code, version_name=name, published_on=public_date(row.get("published_on")),
                                  notes=_text(row.get("notes"), NOTES_LIMIT))
    return [releases[code] for code in sorted(releases, reverse=True)[:HISTORY_LIMIT]]
