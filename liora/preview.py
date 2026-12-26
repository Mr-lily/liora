"""Preview only: never write a script or issue a live command from a document."""
from __future__ import annotations

from .word_v2.draft import run_pipeline
from .word_v2.templates import TEMPLATES

MAX_DOCUMENT_BYTES = 2 * 1024 * 1024


def preview_doc(data, template):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_DOCUMENT_BYTES:
        raise ValueError("文档需要小于或等于 2 MiB。")
    if template not in TEMPLATES:
        raise ValueError("请选择酒店或年卡模板。")
    res = run_pipeline(data, template)
    # Source excerpts are requested explicitly, returned only to the local operator,
    # and not retained by the demo. "committable" here is NOT a publishing action.
    return {"draft_only": True, "items_total": len(res.items), "sources_total": len(res.read.blocks),
        "facts_total": len(res.facts), "items": [
            {"usage": i.usage, "status": i.status, "text": i.draft_text or i.source_text,
             "sources": list(i.source_ids), "steps": i.step, "reasons": list(i.blocking_reason)}
            for i in res.items[:100]
        ]}
