"""Explicit playback control. No third-party presence monitoring is used."""
WAIT_FOR_LIVE_INTENT = "_liora_wait_for_live"

def effective_danmaku_source(schedule_config: dict | None, default: str | None) -> str:
    selected = str((schedule_config or {}).get("danmaku_source") or default or "manual").strip().lower()
    return "authorized_push" if selected == "authorized_push" else "manual"
