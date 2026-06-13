# src/leadsubmitter/status.py
"""Read-only status view over the ledger for the double-click Status window.
ASCII-only output: the Windows console is cp1252 and non-encodable chars crash it."""
from datetime import datetime
from .models import LeadStatus

BAR = "=" * 60
DASH = "-" * 60


def _last_event_detail(ledger, kind: str) -> str:
    r = ledger.db.execute("SELECT detail FROM events WHERE kind=? ORDER BY id DESC LIMIT 1",
                          (kind,)).fetchone()
    return (r["detail"] or "") if r else ""


def _recent_leads(ledger, limit: int, offset: int):
    # rowid DESC tiebreak makes OFFSET paging deterministic when timestamps tie
    # (e.g. a burst of leads attempted in the same instant) — without it, pages could overlap.
    rows = ledger.db.execute(
        "SELECT email, status, COALESCE(last_attempt, first_seen) AS ts FROM leads "
        "ORDER BY ts DESC, rowid DESC LIMIT ? OFFSET ?", (limit, offset)).fetchall()
    return [(r["ts"], r["status"], r["email"]) for r in rows]


def _total_leads(ledger) -> int:
    return ledger.db.execute("SELECT COUNT(*) c FROM leads").fetchone()["c"]


def collect_status(ledger, now_utc, stale_after_seconds: int = 120,
                   recent_limit: int = 15, recent_offset: int = 0) -> dict:
    hb = ledger.get_state("last_heartbeat")
    running = False
    if hb:
        running = (now_utc - datetime.fromisoformat(hb)).total_seconds() <= stale_after_seconds
    paused = ledger.is_paused()
    return {
        "running": running,
        "last_heartbeat": hb,
        "submitted_today": ledger.count_submitted_today(),
        "total_submitted": ledger.total_submitted(),
        "pending": ledger.count_status(LeadStatus.PENDING),
        "needs_review": ledger.count_status(LeadStatus.NEEDS_REVIEW),
        "paused": paused,
        "paused_reason": _last_event_detail(ledger, "paused") if paused else "",
        "recent": _recent_leads(ledger, recent_limit, recent_offset),
        "recent_offset": recent_offset,
        "total_leads": _total_leads(ledger),
    }


def _local_hm(ts: str, tz) -> str:
    """UTC ISO timestamp -> local HH:MM (tz=None keeps the raw HH:MM:SS slice)."""
    if not ts:
        return ""
    if tz is None:
        return ts[11:19] or ts[:10]
    try:
        return datetime.fromisoformat(ts).astimezone(tz).strftime("%H:%M")
    except ValueError:
        return ts[11:19] or ts[:10]


def render_status(s: dict, now_local_str: str, tz=None, interactive: bool = False) -> str:
    flag = "RUNNING" if s["running"] else "STOPPED - app is not running"
    paused = "NO"
    if s["paused"]:
        paused = "YES - " + (s["paused_reason"] or "paused")
    lines = [
        BAR,
        "  LEAD SUBMITTER STATUS        " + flag,
        "  " + now_local_str,
        BAR,
        "  Submitted today : %-6d  In queue (pending) : %d" % (s["submitted_today"], s["pending"]),
        "  Total submitted : %-6d  Needs review       : %d" % (s["total_submitted"], s["needs_review"]),
        "  Paused          : " + paused,
        DASH,
    ]
    offset = s.get("recent_offset", 0)
    if interactive and s["recent"]:
        start = offset + 1
        end = offset + len(s["recent"])
        lines.append("  Recent  (%d-%d of %d)" % (start, end, s.get("total_leads", end)))
    else:
        lines.append("  Recent:")
    if s["recent"]:
        for i, (ts, st, em) in enumerate(s["recent"]):
            if interactive:
                lines.append("  %3d) %-12s %-30s %s" % (offset + i + 1, st, em, _local_hm(ts, tz)))
            else:
                lines.append("   %-8s  %-11s %s" % (_local_hm(ts, tz), st, em))
    else:
        lines.append("   (no leads yet)")
    lines.append(BAR)
    if interactive:
        lines.append("  [Enter] refresh   [m] more   [r] re-submit   [x] exit")
    else:
        lines.append("  refreshes every 10s - close this window to stop watching")
    return "\n".join(lines)


def resolve_targets(ledger, text: str) -> dict:
    """Parse a re-submit target spec into concrete email_norms.
    Forms: '<email> <email>...' | 'last N' | 'status <name>'. Returns
    {emails: [...], unknown: [...], error: str}."""
    # Returns display `email` values; these equal `email_norm` by the LeadRecord invariant
    # (email_norm = email.strip().lower()), and requeue_targets re-normalizes defensively.
    out = {"emails": [], "unknown": [], "error": ""}
    text = (text or "").strip()
    if not text:
        return out
    parts = text.split()
    head = parts[0].lower()

    if head == "last":
        if len(parts) != 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
            out["error"] = "usage: last <positive number>"
            return out
        n = int(parts[1])
        rows = ledger.db.execute(
            "SELECT email FROM leads ORDER BY COALESCE(last_attempt, first_seen) DESC, rowid DESC "
            "LIMIT ?", (n,)).fetchall()
        out["emails"] = [r["email"] for r in rows]
        return out

    if head == "status":
        if len(parts) != 2:
            out["error"] = "usage: status <name>"
            return out
        valid = {s.value for s in LeadStatus}
        name = parts[1].lower()
        if name not in valid:
            out["error"] = f"unknown status '{parts[1]}' (valid: {', '.join(sorted(valid))})"
            return out
        rows = ledger.db.execute(
            "SELECT email FROM leads WHERE status=? ORDER BY COALESCE(last_attempt, first_seen) DESC",
            (name,)).fetchall()
        out["emails"] = [r["email"] for r in rows]
        return out

    # otherwise: treat every token as an email; validate against the ledger by email_norm
    for tok in parts:
        norm = tok.strip().lower()
        row = ledger.db.execute(
            "SELECT email FROM leads WHERE email_norm=?", (norm,)).fetchone()
        if row:
            out["emails"].append(row["email"])
        else:
            out["unknown"].append(norm)
    return out


def requeue_targets(ledger, emails) -> int:
    """Re-queue each lead (by displayed email) to PENDING with a fresh retry budget;
    record a manual_requeue event. Returns the count re-queued."""
    n = 0
    for em in emails:
        ledger.requeue(em.strip().lower(), reset_attempts=True)
        ledger.record_event("manual_requeue", "operator re-submit", em.strip().lower())
        n += 1
    return n
