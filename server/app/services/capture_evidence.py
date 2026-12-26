"""Provenance labels are set by the receiving route, not by the external payload."""
def reported_meta(meta):
    supplied = meta.get("source") if isinstance(meta,dict) else None
    source = supplied if supplied in ("simulated","manual","android_manual") else "client_report"
    return {"source":source,"liora_ingress_v1":"client"}

def stored_source(meta):
    if not isinstance(meta,dict): return "unverified"
    origin, source = meta.get("liora_ingress_v1"), meta.get("source")
    if (origin, source) == ("authorized", "authorized_push"):
        return "authorized_push"
    if origin == "client":
        return source if source in ("simulated","manual","android_manual","client_report") else "client_report"
    return "unverified"
