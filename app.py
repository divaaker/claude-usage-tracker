import json
import os
import csv
import io
import sqlite3
import shutil
import hashlib
import subprocess
import tempfile
import threading
import time
import re
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta
from collections import defaultdict
from flask import Flask, render_template, jsonify, send_file, request

app = Flask(__name__)
app.config["JSON_SORT_KEYS"] = False

OVERRIDE_FILE = os.path.join(os.path.dirname(__file__), "override.json")
CLAUDE_COOKIE_DB = os.path.expanduser("~/Library/Application Support/Claude/Cookies")

# ── Cookie decryption (Chromium / Electron on macOS) ─────────────────────────

def _get_aes_key():
    result = subprocess.run(
        ["security", "find-generic-password", "-w", "-s", "Claude Safe Storage", "-a", "Claude"],
        capture_output=True, text=True,
    )
    password = result.stdout.strip() or "peanuts"
    return hashlib.pbkdf2_hmac("sha1", password.encode(), b"saltysalt", 1003, dklen=16)

def _decrypt_cookie(encrypted_value, aes_key):
    if not encrypted_value.startswith(b"v10"):
        return encrypted_value.decode("utf-8", errors="replace")
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.backends import default_backend
        cipher = Cipher(algorithms.AES(aes_key), modes.CBC(b" " * 16), backend=default_backend())
        d = cipher.decryptor()
        pt = d.update(encrypted_value[3:]) + d.finalize()
        pad = pt[-1]
        if 1 <= pad <= 16:
            pt = pt[:-pad]
        return pt
    except Exception:
        return b""

def _find_in_bytes(data, prefix):
    if isinstance(data, str):
        data = data.encode()
    idx = data.find(prefix.encode() if isinstance(prefix, str) else prefix)
    if idx == -1:
        return None
    end = idx
    while end < len(data) and 0x20 <= data[end] <= 0x7E:
        end += 1
    return data[idx:end].decode("ascii", errors="replace")

def _read_claude_cookies():
    """Read and decrypt Claude desktop app cookies. Returns dict of name→value."""
    if not os.path.exists(CLAUDE_COOKIE_DB):
        return {}
    tmp = tempfile.mktemp(suffix=".db")
    try:
        shutil.copy2(CLAUDE_COOKIE_DB, tmp)
        conn = sqlite3.connect(tmp)
        rows = conn.execute(
            "SELECT name, encrypted_value FROM cookies WHERE host_key IN ('.claude.ai','claude.ai')"
        ).fetchall()
        conn.close()
    except Exception:
        return {}
    finally:
        try:
            os.unlink(tmp)
        except Exception:
            pass

    try:
        aes_key = _get_aes_key()
    except Exception:
        return {}

    result = {}
    for name, ev in rows:
        raw = _decrypt_cookie(ev, aes_key)
        if isinstance(raw, bytes):
            # Extract longest printable ASCII run (first 16 bytes may be garbled)
            runs = re.findall(b"[ -~]{4,}", raw)
            result[name] = max(runs, key=len).decode("ascii", errors="replace").lstrip("`").strip() if runs else ""
        else:
            result[name] = raw
    return result


# ── Live sync from Claude's API ───────────────────────────────────────────────

_CLAUDE_SYNC_INTERVAL = 120  # seconds between live API syncs

def _fetch_claude_live_usage():
    """
    Call Claude's /api/organizations/{org}/usage endpoint and return
    {"sessionPct": float, "weeklyPct": float, "sessionResetsAt": str, "weeklyResetsAt": str}
    Returns None on any failure.
    """
    cookies = _read_claude_cookies()
    session_key = _find_in_bytes(cookies.get("sessionKey", ""), "sk-ant-sid")
    if not session_key:
        return None

    cf_raw = cookies.get("cf_clearance", "")
    cf_clearance = cf_raw if cf_raw else ""

    org_id = _find_in_bytes(cookies.get("lastActiveOrg", ""), "")
    if not org_id:
        # Fall back to known org
        org_id = cookies.get("lastActiveOrg", "").strip()
    if not org_id or len(org_id) < 10:
        return None

    url = f"https://claude.ai/api/organizations/{org_id}/usage"
    headers = {
        "Cookie": f"sessionKey={session_key}; cf_clearance={cf_clearance}",
        "Accept": "application/json",
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Claude/0.0.0 Chrome/128.0.6613.186 Electron/32.3.3 Safari/537.36"
        ),
        "anthropic-client-platform": "claude_desktop",
    }
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read())
        session_pct = float(data.get("five_hour", {}).get("utilization") or 0)
        weekly_pct  = float(data.get("seven_day", {}).get("utilization") or 0)
        session_resets = data.get("five_hour", {}).get("resets_at", "")
        weekly_resets  = data.get("seven_day",  {}).get("resets_at",  "")
        return {
            "sessionPct":       round(session_pct, 1),
            "weeklyPct":        round(weekly_pct, 1),
            "sessionResetsAt":  session_resets,
            "weeklyResetsAt":   weekly_resets,
        }
    except Exception:
        return None


def _auto_sync():
    """Background thread: fetch live usage from Claude's API every 2 minutes."""
    while True:
        try:
            live = _fetch_claude_live_usage()
            if live:
                ov = load_override()
                ov["sessionPct"]      = live["sessionPct"]
                ov["weeklyPct"]       = live["weeklyPct"]
                ov["sessionResetsAt"] = live["sessionResetsAt"]
                ov["weeklyResetsAt"]  = live["weeklyResetsAt"]
                ov["_liveSync"]       = True
                ov["updatedAt"]       = datetime.now(timezone.utc).isoformat()
                save_override(ov)
        except Exception:
            pass
        time.sleep(_CLAUDE_SYNC_INTERVAL)


_watcher_started = False

def _ensure_watcher():
    global _watcher_started
    if not _watcher_started:
        _watcher_started = True
        t = threading.Thread(target=_auto_sync, daemon=True)
        t.start()


# ── Data / config ─────────────────────────────────────────────────────────────

DATA_FILE = os.environ.get(
    "DATA_FILE",
    os.path.join(os.path.dirname(__file__), "../backend/data/usage.json"),
)

SESSION_TOKEN_LIMIT = int(os.environ.get("SESSION_TOKEN_LIMIT", 50_000))
WEEKLY_TOKEN_LIMIT  = int(os.environ.get("WEEKLY_TOKEN_LIMIT",  500_000))
DAILY_TOKEN_LIMIT   = int(os.environ.get("DAILY_TOKEN_LIMIT",   1_000_000))
MONTHLY_TOKEN_LIMIT = int(os.environ.get("MONTHLY_TOKEN_LIMIT", 20_000_000))
MONTHLY_BUDGET      = float(os.environ.get("MONTHLY_BUDGET", 20.0))

PRICING = {
    "claude-3-5-sonnet-latest": {"input": 3.0, "output": 15.0},
    "claude-3-7-sonnet-latest": {"input": 3.0, "output": 15.0},
    "claude-3-5-haiku-latest":  {"input": 0.8, "output": 4.0},
    "claude-sonnet-4-0":        {"input": 3.0, "output": 15.0},
    "claude-opus-4-7":          {"input": 15.0, "output": 75.0},
    "claude-haiku-4-5":         {"input": 0.8, "output": 4.0},
}
DEFAULT_PRICING = {"input": 3.0, "output": 15.0}


def load_override():
    try:
        with open(OVERRIDE_FILE, "r") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}

def save_override(data):
    with open(OVERRIDE_FILE, "w") as f:
        json.dump(data, f, indent=2)

def load_usage():
    try:
        with open(DATA_FILE, "r") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


# ── Reset label helpers ───────────────────────────────────────────────────────

def _session_reset_label(resets_at_iso):
    """Convert ISO timestamp to 'X hr Y min' countdown."""
    if not resets_at_iso:
        return "–"
    try:
        resets_at = datetime.fromisoformat(resets_at_iso.replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        secs = max(0, int((resets_at - now).total_seconds()))
        h = secs // 3600
        m = (secs % 3600) // 60
        if h > 0:
            return f"{h} hr {m} min"
        return f"{m} min"
    except Exception:
        return "–"

def _weekly_reset_label(resets_at_iso):
    """Convert ISO timestamp to 'Wed 7:30 PM' style label."""
    if not resets_at_iso:
        return "–"
    try:
        resets_at = datetime.fromisoformat(resets_at_iso.replace("Z", "+00:00"))
        local = resets_at.astimezone()
        return local.strftime("%a %-I:%M %p")
    except Exception:
        return "–"


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    _ensure_watcher()
    return render_template("dashboard.html")


@app.route("/api/sync-status")
def sync_status():
    ov = load_override()
    return jsonify({
        "liveSync":        ov.get("_liveSync", False),
        "updatedAt":       ov.get("updatedAt"),
        "currentSessionPct": ov.get("sessionPct"),
        "currentWeeklyPct":  ov.get("weeklyPct"),
        "sessionResetsAt": ov.get("sessionResetsAt"),
        "weeklyResetsAt":  ov.get("weeklyResetsAt"),
    })


@app.route("/api/limits")
def usage_limits():
    _ensure_watcher()
    records = load_usage()
    now = datetime.now(timezone.utc)
    current_month = now.strftime("%Y-%m")

    monthly_cost = sum(r["costUsd"] for r in records if r["timestamp"][:7] == current_month)
    next_month = (now.replace(day=1) + timedelta(days=32)).replace(day=1)

    ov = load_override()

    # Session & weekly — always from live sync (or manual override fallback)
    session_pct = float(ov.get("sessionPct", 0))
    weekly_pct  = float(ov.get("weeklyPct",  0))
    session_resets_at = ov.get("sessionResetsAt", "")
    weekly_resets_at  = ov.get("weeklyResetsAt",  "")

    # Spend
    if "spendAmount" in ov:
        monthly_cost = float(ov["spendAmount"])
    MONTHLY_BUDGET_eff = float(ov.get("monthlyBudget", MONTHLY_BUDGET))
    spend_pct = monthly_cost / MONTHLY_BUDGET_eff * 100 if MONTHLY_BUDGET_eff else 0

    routine_used = int(ov.get("routineRuns", 0))
    design_pct   = float(ov.get("designPct", 0))

    # Model counts this month
    model_counts = defaultdict(int)
    for r in records:
        if r["timestamp"][:7] == current_month:
            model_counts[r["model"]] += 1
    top_models = sorted(model_counts.items(), key=lambda x: -x[1])

    return jsonify({
        "session": {
            "percentage":  min(session_pct, 100),
            "raw":         session_pct,
            "resetsLabel": _session_reset_label(session_resets_at),
        },
        "weekly": {
            "percentage": min(weekly_pct, 100),
            "raw":        weekly_pct,
            "resetsOn":   _weekly_reset_label(weekly_resets_at),
        },
        "monthlySpend": {
            "spent":      monthly_cost,
            "budget":     MONTHLY_BUDGET_eff,
            "percentage": spend_pct,
            "cappedPct":  min(spend_pct, 100),
            "resetsOn":   next_month.strftime("%b %-d"),
            "isOver":     monthly_cost > MONTHLY_BUDGET_eff,
        },
        "routineRuns": {"used": routine_used, "limit": 5},
        "designPct":   design_pct,
        "topModels":   [{"model": m, "count": c} for m, c in top_models[:3]],
        "totalRecords": len(records),
        "liveSync":    ov.get("_liveSync", False),
        "syncedAt":    ov.get("updatedAt"),
    })


@app.route("/api/current")
def current_usage():
    records = load_usage()
    return jsonify(records[-1] if records else None)


@app.route("/api/daily")
def daily_stats():
    days = int(request.args.get("days", 30))
    records = load_usage()
    daily = defaultdict(lambda: {"totalTokens": 0, "totalCost": 0, "requestCount": 0})
    for r in records:
        d = r["timestamp"][:10]
        daily[d]["totalTokens"]  += r["totalTokens"]
        daily[d]["totalCost"]    += r["costUsd"]
        daily[d]["requestCount"] += 1
    return jsonify([{"date": k, **v} for k, v in sorted(daily.items(), reverse=True)[:days]])


@app.route("/api/account")
def account_stats():
    records = load_usage()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    current_month = datetime.now(timezone.utc).strftime("%Y-%m")
    daily_used   = sum(r["totalTokens"] for r in records if r["timestamp"][:10] == today)
    monthly_used = sum(r["totalTokens"] for r in records if r["timestamp"][:7] == current_month)
    monthly_cost = sum(r["costUsd"]     for r in records if r["timestamp"][:7] == current_month)
    day_of_month = datetime.now().day
    estimated = (monthly_cost / day_of_month * 30) if day_of_month > 0 and monthly_cost > 0 else 0.0
    return jsonify({
        "dailyTokenLimit":       DAILY_TOKEN_LIMIT,
        "monthlyTokenLimit":     MONTHLY_TOKEN_LIMIT,
        "dailyTokenUsed":        daily_used,
        "monthlyTokenUsed":      monthly_used,
        "dailyPercentage":       min(daily_used   / DAILY_TOKEN_LIMIT   * 100, 100),
        "monthlyPercentage":     min(monthly_used / MONTHLY_TOKEN_LIMIT * 100, 100),
        "monthlyCostUsd":        monthly_cost,
        "estimatedMonthlySpend": estimated,
        "totalRecords":          len(records),
    })


@app.route("/api/models")
def model_breakdown():
    records = load_usage()
    current_month = datetime.now(timezone.utc).strftime("%Y-%m")
    models = defaultdict(lambda: {"tokens": 0, "cost": 0, "requests": 0})
    for r in records:
        if r["timestamp"][:7] == current_month:
            m = r["model"]
            models[m]["tokens"]   += r["totalTokens"]
            models[m]["cost"]     += r["costUsd"]
            models[m]["requests"] += 1
    return jsonify([{"model": k, **v} for k, v in models.items()])


@app.route("/api/export")
def export_csv():
    records = load_usage()
    output = io.StringIO()
    fieldnames = ["id", "userId", "timestamp", "model",
                  "inputTokens", "outputTokens", "totalTokens", "costUsd"]
    writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(records)
    output.seek(0)
    return send_file(
        io.BytesIO(output.getvalue().encode()),
        mimetype="text/csv",
        as_attachment=True,
        download_name="claude_usage.csv",
    )


@app.route("/api/override", methods=["GET", "POST"])
def override():
    if request.method == "POST":
        body = request.get_json(force=True) or {}
        current = load_override()
        current.update({k: v for k, v in body.items() if v is not None})
        current["updatedAt"] = datetime.now(timezone.utc).isoformat()
        save_override(current)
        return jsonify({"ok": True, "data": current})
    return jsonify(load_override())


@app.route("/api/health")
def health():
    return jsonify({"ok": True, "timestamp": datetime.now(timezone.utc).isoformat()})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    debug = os.environ.get("FLASK_DEBUG", "1") == "1"
    app.run(debug=debug, use_reloader=debug, port=port)
