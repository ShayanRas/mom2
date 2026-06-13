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


def _recent_leads(ledger, limit: int):
    rows = ledger.db.execute(
        "SELECT email, status, COALESCE(last_attempt, first_seen) AS ts FROM leads "
        "ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    return [(r["ts"], r["status"], r["email"]) for r in rows]


def collect_status(ledger, now_utc, stale_after_seconds: int = 120) -> dict:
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
        "recent": _recent_leads(ledger, 8),
    }


def render_status(s: dict, now_local_str: str) -> str:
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
        "  Recent:",
    ]
    if s["recent"]:
        for ts, st, em in s["recent"]:
            stamp = (ts or "")[11:19] or (ts or "")[:10]
            lines.append("   %-8s  %-11s %s" % (stamp, st, em))
    else:
        lines.append("   (no leads yet)")
    lines += [BAR, "  refreshes every 10s - close this window to stop watching"]
    return "\n".join(lines)
