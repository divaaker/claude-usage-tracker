"""
Claude Usage — macOS menubar
Polls http://localhost:8080/api/limits every 30 s.
"""
import rumps
import urllib.request
import json
import subprocess

DASHBOARD_URL     = "http://localhost:8080"
POLL_INTERVAL     = 30   # seconds between normal polls
BOOT_DELAY        = 5    # seconds before first fetch (gives Flask time to start)
RETRY_DELAY       = 8    # seconds to retry after a failed fetch
NOTIFY_THRESHOLDS = [25, 50, 75]


def _icon(pct):
    if pct >= 75: return "🔴"
    if pct >= 50: return "🟡"
    return "🟢"


class ClaudeUsage(rumps.App):
    def __init__(self):
        super().__init__("Claude", quit_button=rumps.MenuItem("Quit"))
        self._notified  = set()   # thresholds fired this session
        self._prev_pct  = None    # last known session %
        self._last_good = None    # last successful API response

        self.i_sess    = rumps.MenuItem("Session:   –")
        self.i_sreset  = rumps.MenuItem("  ↩ resets in –")
        self.i_week    = rumps.MenuItem("Weekly:    –")
        self.i_wreset  = rumps.MenuItem("  ↩ resets –")
        self.i_spend   = rumps.MenuItem("Spend:     –")
        self.i_budget  = rumps.MenuItem("Budget:    $20")
        self.i_design  = rumps.MenuItem("Design:    0%")
        self.i_routine = rumps.MenuItem("Routines:  0 / 5")

        self.menu = [
            self.i_sess,   self.i_sreset,  None,
            self.i_week,   self.i_wreset,  None,
            self.i_spend,  self.i_budget,  None,
            self.i_design, self.i_routine, None,
            rumps.MenuItem("Open Dashboard", callback=self.open_dash),
            rumps.MenuItem("⟳  Refresh Now", callback=self.manual_refresh),
        ]

        _app    = self
        _booted = [False]
        _retry  = [None]   # holds the one-shot retry timer

        @rumps.timer(BOOT_DELAY)
        def _boot(sender):
            if not _booted[0]:
                success = _app._fetch()
                if success:
                    _booted[0] = True
                    sender.stop()
                # else: keep retrying every BOOT_DELAY until Flask is up

        @rumps.timer(POLL_INTERVAL)
        def _poll(sender):
            success = _app._fetch()
            if not success:
                # Schedule a quick retry without waiting the full 30 s
                if _retry[0] is None:
                    @rumps.timer(RETRY_DELAY)
                    def _once(s):
                        _app._fetch()
                        s.stop()
                        _retry[0] = None
                    _retry[0] = _once

    # ── fetch ────────────────────────────────────────────────────────────
    def _fetch(self):
        """Fetch live data. On success apply it; on failure keep last good values."""
        try:
            req = urllib.request.Request(
                f"{DASHBOARD_URL}/api/limits",
                headers={"Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                d = json.loads(r.read())
            self._last_good = d
            self._apply(d)
            return True
        except Exception:
            # Keep showing last known good data rather than blanking the title
            if self._last_good is not None:
                self._apply(self._last_good)
            # If we've never had a good fetch yet, show a subtle loading indicator
            # but preserve any previous title so nothing blanks out
            return False

    # ── apply ────────────────────────────────────────────────────────────
    def _apply(self, d):
        try:
            sp = float(d["session"]["raw"])
            wp = float(d["weekly"]["raw"])
            ms = d["monthlySpend"]
            dp = float(d.get("designPct") or 0)
            rt = d["routineRuns"]
        except (KeyError, TypeError, ValueError):
            return  # malformed response — keep whatever was shown

        self.title = f"{_icon(sp)} {sp:.0f}%"

        # Detect session reset (was > 20%, dropped to < 5%)
        if self._prev_pct is not None and self._prev_pct > 20 and sp < 5:
            self._notified.clear()
            rumps.notification(
                title="Claude Usage",
                subtitle="Session limit reset",
                message="Your session limit is fresh — full capacity available.",
            )

        self._prev_pct = sp

        # Threshold notifications (25 / 50 / 75 %)
        for t in NOTIFY_THRESHOLDS:
            if sp >= t and t not in self._notified:
                self._notified.add(t)
                rumps.notification(
                    title="Claude Usage",
                    subtitle=f"Session at {t}%",
                    message=f"You've used {sp:.0f}% of your current session limit.",
                )
            elif sp < t:
                self._notified.discard(t)

        self.i_sess.title    = f"Session:   {sp:.1f}%"
        self.i_sreset.title  = f"  ↩ resets in {d['session'].get('resetsLabel', '–')}"
        self.i_week.title    = f"Weekly:    {wp:.1f}%"
        self.i_wreset.title  = f"  ↩ resets {d['weekly'].get('resetsOn', '–')}"
        over = "  ⚠ OVER" if ms.get("isOver") else ""
        self.i_spend.title   = f"Spend:     ${ms['spent']:.2f}  ({ms['percentage']:.0f}%{over})"
        self.i_budget.title  = f"Budget:    ${ms['budget']:.0f}"
        self.i_design.title  = f"Design:    {dp:.0f}%"
        self.i_routine.title = f"Routines:  {rt['used']} / {rt['limit']}"

    # ── callbacks ────────────────────────────────────────────────────────
    def open_dash(self, _):
        subprocess.run(["open", DASHBOARD_URL])

    def manual_refresh(self, _):
        self._fetch()


if __name__ == "__main__":
    ClaudeUsage().run()
