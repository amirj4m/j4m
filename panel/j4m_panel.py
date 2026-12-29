#!/usr/bin/env python3
"""J4M admin panel (stage 7).

A small server-rendered web UI for the operator: the stats dashboard
(users, tree growth, per-node load, error rate), per-user data usage
from the core's usage ledger (today and total, in readable units —
the operator judges consumption by bytes, not by anyone's word),
the node cost ledger
with its EUR 50 alarm, and the revoke/reset controls. It also carries
the suspicion-flag view (stage 9, pulled forward at the owner's order
of 29 Dec 2026): flagged users with their reason and signal summary,
where the operator — a human, never the machinery — decides between
unflagging and revoking. There is no delete: the tree and the
evidence stay.

The panel owns nothing. It holds no database and no state beyond the
operator's login session; every number it shows is read from the
core's admin API and every action is a request to that API (the
one-door rule from the stage-4 decision — the core is the single
writer). If the core is down, the panel says so and shows nothing
stale.

It is an operator tool, not a public surface: in production it binds
to the tailnet interface only, behind the panel password, and the
core accepts its calls only with the panel's own credential
(J4M_CORE_PANEL_TOKEN on the core side).

Standard library only, like the rest of the system.

Environment:
    J4M_PANEL_CORE_URL  core base URL (default http://127.0.0.1:8787)
    J4M_PANEL_TOKEN     this panel's credential for the core (required)
    J4M_PANEL_PASSWORD  the operator login password (required)
    J4M_PANEL_HOST      bind host (default 127.0.0.1; production sets
                        the tailnet address)
    J4M_PANEL_PORT      bind port (default 8899)
"""

import hashlib
import hmac
import html
import json
import os
import secrets
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SESSION_COOKIE = "j4m_panel_session"
SESSION_SECRET = secrets.token_hex(32)


def esc(value):
    return html.escape(str(value), quote=True)


def fmt_age(ts, now_ts):
    """A heartbeat timestamp as a human age: '12s ago', '3m ago'."""
    if ts is None:
        return "never"
    delta = max(0.0, now_ts - ts)
    if delta < 90:
        return f"{int(delta)}s ago"
    if delta < 5400:
        return f"{int(delta // 60)}m ago"
    if delta < 129600:
        return f"{int(delta // 3600)}h ago"
    return f"{int(delta // 86400)}d ago"


def fmt_date(ts):
    if ts is None:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(ts))


def fmt_bytes(n):
    """A byte count the operator can read at a glance: exact
    under a kilobyte, one decimal above it (usage accounting)."""
    n = int(n or 0)
    if n < 1024:
        return f"{n} B"
    for unit, size in (("GB", 1024 ** 3), ("MB", 1024 ** 2),
                       ("KB", 1024)):
        if n >= size:
            return f"{n / size:.1f} {unit}"
    return f"{n} B"


class CoreClient:
    """The panel's only door: the core's admin API."""

    def __init__(self, base_url, token):
        self.base = base_url.rstrip("/")
        self.token = token

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read())
            except (ValueError, UnicodeDecodeError):
                return e.code, {"error": f"core returned {e.code}"}
        except OSError as e:
            raise CoreDown(str(e))

    def stats(self):
        return self.call("GET", "/admin/stats")

    def users(self):
        return self.call("GET", "/admin/users")

    def costs(self):
        return self.call("GET", "/admin/costs")

    def add_cost(self, body):
        return self.call("POST", "/admin/costs", body)

    def live(self):
        return self.call("GET", "/admin/live")

    def updates(self):
        return self.call("GET", "/admin/updates")

    def check_updates(self):
        return self.call("POST", "/admin/updates/check")

    def revoke_user(self, user_id):
        return self.call("POST", f"/admin/users/{user_id}/revoke")

    def flag_user(self, user_id, reason):
        return self.call("POST", f"/admin/users/{user_id}/flag",
                         {"reason": reason})

    def unflag_user(self, user_id):
        return self.call("POST", f"/admin/users/{user_id}/unflag")

    def revoke_edge(self, edge_id):
        return self.call("POST", f"/admin/edges/{edge_id}/revoke")

    def edges(self):
        return self.call("GET", "/admin/edges")


class CoreDown(Exception):
    pass


CSS = """
/* j4m-modern-ui-v1 — Linear/Stripe-class SaaS shell, all inline. */
:root {
  --bg: #f6f7f9; --surface: #ffffff; --border: #e4e7ec;
  --border-strong: #d0d5dd; --text: #101828; --muted: #667085;
  --faint: #98a2b3; --accent: #4f46e5; --accent-hover: #4338ca;
  --accent-soft: #eef2ff; --sidebar: #0b1220; --sidebar-2: #111a2e;
  --sidebar-text: #cbd5e1; --sidebar-muted: #7d8aa5;
  --green-bg: #ecfdf3; --green-text: #027a48; --green-border: #a6f4c5;
  --amber-bg: #fffaeb; --amber-text: #b54708; --amber-border: #fedf89;
  --red-bg: #fef3f2; --red-text: #b42318; --red-border: #fecdca;
  --red-solid: #d92d20; --radius: 12px;
  --shadow: 0 1px 2px rgba(16,24,40,.06), 0 1px 3px rgba(16,24,40,.1);
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
    "Helvetica Neue", Arial, sans-serif;
  background: var(--bg); color: var(--text); font-size: 14px;
  line-height: 1.5; -webkit-font-smoothing: antialiased;
}
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }

/* ---- app shell ---- */
.app { display: flex; min-height: 100vh; }
.sidebar {
  width: 232px; flex: 0 0 232px; background: var(--sidebar);
  color: var(--sidebar-text); display: flex; flex-direction: column;
  padding: 20px 12px 16px; position: sticky; top: 0; height: 100vh;
}
.brand { display: flex; align-items: center; gap: 10px;
  padding: 2px 10px 18px; }
.logo {
  background: var(--accent); color: #fff; font-weight: 700;
  font-size: 15px; letter-spacing: .04em; border-radius: 8px;
  padding: 5px 9px;
}
.brand-sub { color: var(--sidebar-muted); font-size: 12px;
  font-weight: 500; letter-spacing: .02em; }
.sidenav { display: flex; flex-direction: column; gap: 2px;
  flex: 1; }
.sidenav a {
  color: var(--sidebar-text); padding: 8px 10px; border-radius: 8px;
  font-size: 13.5px; font-weight: 500; display: block;
}
.sidenav a:hover { background: var(--sidebar-2);
  text-decoration: none; color: #fff; }
.sidenav a.active { background: var(--sidebar-2); color: #fff;
  box-shadow: inset 2px 0 0 var(--accent); }
.sidebar-foot { border-top: 1px solid var(--sidebar-2);
  padding-top: 12px; }
.sidebar-foot form { margin: 0; }
.btn-logout {
  width: 100%; text-align: left; background: transparent;
  border: 0; color: var(--sidebar-text); font: inherit;
  font-size: 13.5px; font-weight: 500; padding: 8px 10px;
  border-radius: 8px; cursor: pointer;
}
.btn-logout:hover { background: var(--sidebar-2); color: #fff; }
.main { flex: 1; min-width: 0; }
.topbar {
  padding: 22px 32px 0; max-width: 1180px; margin: 0 auto;
}
.topbar h1 { font-size: 22px; font-weight: 650; margin: 0;
  letter-spacing: -.01em; }
.content { padding: 18px 32px 40px; max-width: 1180px;
  margin: 0 auto; }
h2 { font-size: 15px; font-weight: 650; margin: 26px 0 10px;
  letter-spacing: -.005em; }
.content > h2:first-child, .table-card h2 { margin-top: 4px; }
p { margin: 8px 0; }
.muted { color: var(--muted); }

/* ---- cards & tables ---- */
.table-card {
  background: var(--surface); border: 1px solid var(--border);
  border-radius: var(--radius); box-shadow: var(--shadow);
  padding: 16px 18px 6px; margin: 14px 0 22px; overflow-x: auto;
}
.table-card table { margin: 0 0 10px; box-shadow: none;
  border: 0; border-radius: 0; }
table {
  border-collapse: separate; border-spacing: 0; width: 100%;
  background: var(--surface); border: 1px solid var(--border);
  border-radius: var(--radius); box-shadow: var(--shadow);
  margin: 10px 0 22px; overflow: hidden;
}
th, td { padding: 9px 14px; text-align: left; font-size: 13.5px;
  border-bottom: 1px solid var(--border); vertical-align: top; }
tr:last-child td { border-bottom: 0; }
th {
  font-size: 11.5px; font-weight: 650; text-transform: uppercase;
  letter-spacing: .05em; color: var(--muted); background: #f9fafb;
  border-bottom: 1px solid var(--border);
}
tbody tr:hover td, table tr:hover td { background: #f9fafb; }
th:hover, tr:hover th { background: #f9fafb; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
td .sub { color: var(--muted); font-size: 12.5px; }

/* ---- stat cards ---- */
.cards { display: grid; gap: 14px; margin: 16px 0 6px;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); }
.card {
  background: var(--surface); border: 1px solid var(--border);
  border-radius: var(--radius); padding: 16px 18px;
  box-shadow: var(--shadow); color: var(--muted);
  font-size: 13px; font-weight: 500;
}
.card .num { font-size: 28px; font-weight: 700; color: var(--text);
  line-height: 1.15; letter-spacing: -.02em;
  font-variant-numeric: tabular-nums; }

/* ---- alerts ---- */
.alarm, .ok, .err {
  border-radius: var(--radius); padding: 12px 16px; margin: 12px 0;
  font-size: 13.5px; border: 1px solid transparent;
}
.alarm { background: var(--red-solid); color: #fff; font-weight: 600;
  border-color: var(--red-solid); }
.ok { background: var(--green-bg); color: var(--green-text);
  border-color: var(--green-border); font-weight: 550; }
.err { background: var(--red-bg); color: var(--red-text);
  border-color: var(--red-border); font-weight: 550; }
.stat-line {
  background: var(--surface); border: 1px solid var(--border);
  border-radius: var(--radius); box-shadow: var(--shadow);
  padding: 12px 16px; font-weight: 550;
  font-variant-numeric: tabular-nums;
}

/* ---- pills, chips, badges ---- */
.pill {
  display: inline-block; padding: 1px 9px; border-radius: 999px;
  font-size: 12px; font-weight: 600; border: 1px solid transparent;
  white-space: nowrap;
}
.pill-ok { background: var(--green-bg); color: var(--green-text);
  border-color: var(--green-border); }
.pill-suspect { background: var(--amber-bg); color: var(--amber-text);
  border-color: var(--amber-border); }
.pill-blocked, .pill-down { background: var(--red-bg);
  color: var(--red-text); border-color: var(--red-border); }
.pill-unknown { background: #f2f4f7; color: var(--muted);
  border-color: var(--border); }
.chip {
  display: inline-block; padding: 1px 8px; border-radius: 6px;
  font-size: 12px; font-weight: 600; background: #f2f4f7;
  color: #344054; border: 1px solid var(--border); white-space: nowrap;
}
.chip-active { background: var(--green-bg); color: var(--green-text);
  border-color: var(--green-border); }
.chip-standby { background: var(--accent-soft); color: var(--accent);
  border-color: #d9d6fe; }
.chip-green { background: var(--green-bg); color: var(--green-text);
  border-color: var(--green-border); }
.chip-yellow { background: var(--amber-bg); color: var(--amber-text);
  border-color: var(--amber-border); }
.revoked { color: var(--red-text); font-weight: 650; }
.flagged { color: var(--amber-text); font-weight: 650; }
.idle { color: #475467; background: #eaecf0; border-radius: 999px;
        padding: 1px 8px; font-weight: 600; font-size: 12px;
        display: inline-block; }

/* ---- buttons & forms ---- */
button, .btn {
  font: inherit; font-size: 13px; font-weight: 550; cursor: pointer;
  background: var(--surface); color: #344054;
  border: 1px solid var(--border-strong); border-radius: 8px;
  padding: 6px 12px; box-shadow: 0 1px 2px rgba(16,24,40,.05);
}
button:hover, .btn:hover { background: #f9fafb; }
.btn-primary { background: var(--accent); border-color: var(--accent);
  color: #fff; }
.btn-primary:hover { background: var(--accent-hover); }
.btn-danger { color: var(--red-text); border-color: var(--red-border);
  background: var(--surface); }
.btn-danger:hover { background: var(--red-bg); }
.btn-wide { width: 100%; padding: 9px 12px; font-size: 14px; }
.actions { display: flex; flex-wrap: wrap; gap: 6px; }
.actions form { display: inline-flex; gap: 6px; margin: 0; }
input, select {
  font: inherit; font-size: 13.5px; color: var(--text);
  padding: 7px 10px; margin: 0 8px 0 0;
  border: 1px solid var(--border-strong); border-radius: 8px;
  background: var(--surface); box-shadow: 0 1px 2px rgba(16,24,40,.05);
}
input:focus, select:focus { outline: 2px solid var(--accent-soft);
  border-color: var(--accent); }
label { font-size: 13px; font-weight: 550; color: #344054; }
.form-card {
  background: var(--surface); border: 1px solid var(--border);
  border-radius: var(--radius); box-shadow: var(--shadow);
  padding: 16px 18px; display: flex; flex-wrap: wrap; gap: 10px 14px;
  align-items: end; margin-bottom: 22px;
}
.form-card label { display: flex; flex-direction: column; gap: 5px; }
.form-card input, .form-card select { margin: 0; }

/* ---- login ---- */
.auth-wrap {
  min-height: 100vh; display: flex; align-items: center;
  justify-content: center; padding: 24px;
  background: radial-gradient(1100px 500px at 50% -10%, #e0e7ff 0,
    var(--bg) 55%);
}
.auth-card {
  background: var(--surface); border: 1px solid var(--border);
  border-radius: 16px; box-shadow: 0 12px 32px rgba(16,24,40,.12);
  padding: 32px 30px 26px; width: 100%; max-width: 360px;
}
.auth-card .brand { padding: 0 0 6px; }
.auth-card .brand-sub { color: var(--muted); }
.auth-card h1 { font-size: 20px; font-weight: 650; margin: 8px 0 16px; }
.auth-card form { display: flex; flex-direction: column; gap: 14px; }
.auth-card label { display: flex; flex-direction: column; gap: 6px; }
.auth-card input { margin: 0; padding: 9px 12px; font-size: 14px; }

/* ---- responsive ---- */
@media (max-width: 860px) {
  .app { flex-direction: column; }
  .sidebar { width: 100%; flex: none; height: auto; position: static;
    flex-direction: row; align-items: center; flex-wrap: wrap;
    padding: 10px 14px; gap: 6px 14px; }
  .brand { padding: 0; }
  .sidenav { flex-direction: row; flex-wrap: wrap; flex: 1; }
  .sidenav a { padding: 6px 9px; }
  .sidebar-foot { border-top: 0; padding-top: 0; }
  .topbar { padding: 18px 18px 0; }
  .content { padding: 14px 18px 32px; }
}
"""

NAV_ITEMS = (
    ("/", "Dashboard"), ("/users", "Users"),
    ("/flagged", "Flagged"), ("/edges", "Edges"),
    ("/costs", "Costs"), ("/updates", "Updates"),
)
TITLE_TO_PATH = {
    "Dashboard": "/", "Users": "/users", "Flagged": "/flagged",
    "Edges": "/edges", "Costs": "/costs",
    "Engine updates": "/updates",
}


def page(title, body, nav=True):
    head = (
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        '<meta name="viewport" content="width=device-width, '
        f'initial-scale=1"><title>{esc(title)} — J4M panel</title>'
        f"<style>{CSS}</style></head><body>"
    )
    if not nav:
        return (
            head
            + '<div class="auth-wrap"><div class="auth-card">'
              '<div class="brand"><span class="logo">J4M</span>'
              '<span class="brand-sub">Admin Panel</span></div>'
            + f"<h1>{esc(title)}</h1>{body}</div></div>"
              "</body></html>"
        )
    active = TITLE_TO_PATH.get(title)
    links = "".join(
        f'<a href="{href}"'
        + (' class="active"' if href == active else "")
        + f">{label}</a>"
        for href, label in NAV_ITEMS
    )
    return (
        head
        + '<div class="app"><aside class="sidebar">'
          '<div class="brand"><span class="logo">J4M</span>'
          '<span class="brand-sub">Admin Panel</span></div>'
        + f'<nav class="sidenav">{links}</nav>'
          '<div class="sidebar-foot">'
          '<form method="post" action="/logout">'
          '<button type="submit" class="btn-logout">Log out</button>'
          "</form></div></aside>"
        + '<div class="main"><header class="topbar">'
        + f"<h1>{esc(title)}</h1></header>"
        + f'<div class="content">{body}</div></div></div>'
          "</body></html>"
    )


def login_page(error=None):
    err = f'<p class="err">{esc(error)}</p>' if error else ""
    body = (
        err
        + '<form method="post" action="/login">'
          '<label>Password <input type="password" name="password" '
          'required autofocus></label>'
          '<button type="submit" class="btn-primary btn-wide">'
          'Log in</button></form>'
    )
    return page("Log in", body, nav=False)


def live_section(live):
    """The concurrency-counting view: distinct real source IPs per
    user inside the counting window, straight from the core's door
    attribution of the edge reports."""
    rows = ""
    for code, info in live["users"].items():
        flag = (' <span class="revoked">OVER CEILING</span>'
                if info["over_ceiling"] else "")
        rows += (
            f'<tr><td>{esc(code)}</td>'
            f'<td class="num">{info["distinct_ips"]}{flag}</td>'
            f'<td>{esc(", ".join(info["ips"]))}</td></tr>'
        )
    if not rows:
        rows = ('<tr><td colspan="3">no attributed connections in '
                "the window</td></tr>")
    return (
        '<div class="table-card">'
        f"<h2>Live source IPs (last "
        f'{int(live["window_seconds"] // 60)} min, ceiling '
        f'{live["ceiling"]})</h2>'
        "<table><tr><th>User</th><th class=\"num\">Distinct IPs</th>"
        "<th>Addresses</th></tr>"
        + rows + "</table></div>"
    )


def verdict_html(verdict):
    """A verdict as the operator should feel it: ok is calm,
    suspect is a raised eyebrow, blocked and down are red."""
    cls = {"ok": "pill-ok", "suspect": "pill-suspect",
           "blocked": "pill-blocked", "down": "pill-down"}.get(
               verdict, "pill-unknown")
    return (f'<span class="pill {cls}">'
            f'{esc(verdict or "unknown")}</span>')


def role_chip(role):
    """An edge role as a chip: active is green, standby is indigo,
    anything else is neutral grey. Text is unchanged."""
    cls = {"active": "chip-active", "standby": "chip-standby"}.get(
        role, "")
    return f'<span class="chip {cls}">{esc(role)}</span>'


def seg_chip(segment):
    """A zone as a chip: green zone green, yellow zone amber."""
    cls = {"green": "chip-green", "yellow": "chip-yellow"}.get(
        segment, "")
    return f'<span class="chip {cls}">{esc(segment)}</span>'


def fleet_section(fleet):
    """The stage-8 fleet strip for the dashboard: one line per
    edge with its verdict, then the recent detection/rotation
    events — the things the operator must see without clicking."""
    now_ts = time.time()
    rows = ""
    for e in fleet["edges"]:
        role = e.get("role") or "—"
        seg = e.get("segment") or "—"
        rows += (
            f'<tr><td>{esc(e.get("name") or e.get("address") or "")}'
            f'</td><td>{esc(e.get("host") or "")}</td>'
            f'<td>{seg_chip(seg) if seg != "—" else "—"}</td>'
            f'<td>{role_chip(role) if role != "—" else "—"}</td>'
            f'<td>{fmt_age(e.get("last_heartbeat"), now_ts)}</td>'
            f'<td>{verdict_html(e.get("verdict"))}</td></tr>'
        )
    if not rows:
        rows = '<tr><td colspan="6">no edges known yet</td></tr>'
    events = ""
    for ev in fleet.get("events", []):
        payload = ev.get("payload", {})
        who = payload.get("edge") or payload.get("from_edge") or ""
        extra = ""
        if ev["kind"] == "edge_rotated":
            extra = f' → {esc(payload.get("to_edge") or "")}'
        elif ev["kind"] == "edge_verdict":
            extra = (f' {esc(payload.get("from") or "")} → '
                     f'{esc(payload.get("to") or "")}')
        events += (
            f'<tr><td>{fmt_date(ev["ts"])}</td>'
            f'<td>{esc(ev["kind"])}</td>'
            f'<td>{esc(who)}{extra}</td></tr>'
        )
    if not events:
        events = ('<tr><td colspan="3">no detection or rotation '
                  "events yet</td></tr>")
    return (
        '<div class="table-card"><h2>Edge fleet</h2>'
        "<table><tr><th>Edge</th><th>Host</th>"
        "<th>Segment</th><th>Role</th><th>Last heartbeat</th>"
        "<th>Verdict</th></tr>" + rows + "</table></div>"
        '<div class="table-card">'
        "<h2>Detection &amp; rotation events</h2><table>"
        "<tr><th>When</th><th>Event</th><th>Detail</th></tr>"
        + events + "</table></div>"
    )


def edges_page(fleet, nodes):
    """The fleet page (stage 8): per edge — identity, assignment,
    pulse, the eye's witness, verdict; then the nodes with their
    draining flags. Everything the rotation machinery believes,
    on one screen."""
    now_ts = time.time()
    rows = ""
    for e in fleet["edges"]:
        if e.get("eye_ts") is None:
            eye = "no reports"
        elif e.get("eye_silent"):
            eye = "SILENT — no report for " + fmt_age(
                e.get("eye_ts"), now_ts).replace(" ago", "")
        elif e.get("eye_reachable"):
            eye = f'reaches it ({e.get("eye_latency_ms")} ms, ' \
                  + fmt_age(e.get("eye_ts"), now_ts) + ")"
        else:
            eye = "FAILING — streak " \
                  f'{e.get("eye_fail_streak") or 0}, last ' \
                  + fmt_age(e.get("eye_ts"), now_ts)
        # Each eye's own witness under the aggregate (the
        # real-phone fix): the aggregate is whichever phone
        # reported last; these lines keep every phone's own
        # freshness visible, so a healthy eye cannot mask a
        # silent one on this page.
        for w in e.get("eyes") or []:
            wstate = (f'reaches it ({w.get("latency_ms")} ms)'
                      if w.get("reachable") else "FAILING")
            eye += (f'<br><span class="sub">eye '
                    f'{esc(w.get("eye_id") or "")}: {wstate}, '
                    + fmt_age(w.get("ts"), now_ts) + "</span>")
        target = {1: "ok", 0: "FAILING"}.get(
            e.get("last_target_ok"), "—")
        rows += (
            f'<tr><td>{esc(e.get("name") or "")}</td>'
            f'<td>{esc(e.get("host") or e.get("address") or "")}</td>'
            f'<td>{seg_chip(e["segment"]) if e.get("segment") else "—"}</td>'
            f'<td>{role_chip(e["role"]) if e.get("role") else "—"}</td>'
            f'<td>{esc(e.get("status") or "")}</td>'
            f'<td>{fmt_age(e.get("last_heartbeat"), now_ts)}'
            f' (target {target})</td>'
            f'<td>{esc(eye)}</td>'
            f'<td>{verdict_html(e.get("verdict"))}</td></tr>'
        )
    if not rows:
        rows = '<tr><td colspan="8">no edges known yet</td></tr>'
    assignments = fleet.get("assignments", {})
    assign_line = ", ".join(
        f'{esc(seg)} → {esc(name or "env fallback")}'
        for seg, name in sorted(assignments.items()))
    node_rows = ""
    for n in nodes:
        node_rows += (
            f'<tr><td>{esc(n["name"])}</td>'
            f'<td>{esc(n["engine"])}</td>'
            f'<td>{esc(n["status"])}</td>'
            f'<td>{"yes" if n.get("draining") else "no"}</td>'
            f'<td>{fmt_age(n["last_heartbeat"], now_ts)}</td></tr>'
        )
    if not node_rows:
        node_rows = '<tr><td colspan="5">no nodes registered</td></tr>'
    body = (
        f'<p class="muted">Segment assignments: {assign_line}</p>'
        '<div class="table-card">'
        "<table><tr><th>Edge</th><th>Host</th><th>Segment</th>"
        "<th>Role</th><th>Status</th><th>Heartbeat</th>"
        "<th>Eye (Iran)</th><th>Verdict</th></tr>"
        + rows + "</table></div>"
        '<div class="table-card"><h2>Nodes</h2>'
        "<table><tr><th>Name</th><th>Engine</th>"
        "<th>Status</th><th>Draining</th><th>Last heartbeat</th>"
        "</tr>" + node_rows + "</table></div>"
    )
    return page("Edges", body)


def dashboard_page(stats, live=None, fleet=None):
    now_ts = time.time()
    users = stats["users"]
    costs = stats["costs"]
    if costs["alarm"]:
        banner = (
            '<p class="alarm">COST ALARM: recurring spend is '
            f'{costs["monthly_recurring_eur"]:.2f} EUR/month — past '
            f'the {costs["alarm_eur"]:.0f} EUR line where the '
            'funding model gets decided.</p>'
        )
    else:
        banner = (
            '<p class="ok">Recurring spend: '
            f'{costs["monthly_recurring_eur"]:.2f} EUR/month '
            f'(alarm line: {costs["alarm_eur"]:.0f} EUR).</p>'
        )
    usage = stats.get("usage") or {}
    data_line = (
        '<p class="stat-line">Data served today: '
        f"↓ {fmt_bytes(usage.get('today_down', 0))} · "
        f"↑ {fmt_bytes(usage.get('today_up', 0))}</p>"
    )
    seg = users["by_segment"]
    cards = "".join([
        f'<div class="card"><div class="num">{users["total"]}</div>'
        "users total</div>",
        f'<div class="card"><div class="num">{users["active"]}</div>'
        "active</div>",
        f'<div class="card"><div class="num">{seg.get("green", 0)}'
        "</div>green zone</div>",
        f'<div class="card"><div class="num">{seg.get("yellow", 0)}'
        "</div>yellow zone</div>",
        f'<div class="card"><div class="num">'
        f'{stats["events"]["last_24h"]}</div>events in 24h</div>',
        f'<div class="card"><div class="num">'
        f'{stats["events"]["errors_last_24h"]}</div>errors in 24h</div>',
    ])
    growth_rows = "".join(
        f'<tr><td>{esc(g["date"])}</td>'
        f'<td class="num">{g["signups"]}</td></tr>'
        for g in users["growth_14d"]
    ) or '<tr><td colspan="2">no signups in the last 14 days</td></tr>'
    node_rows = ""
    for n in stats["nodes"]:
        node_rows += (
            f'<tr><td>{esc(n["name"])}</td><td>{esc(n["engine"])}</td>'
            f'<td>{esc(n["status"])}</td>'
            f'<td>{fmt_age(n["last_heartbeat"], now_ts)}</td></tr>'
        )
    if not node_rows:
        node_rows = '<tr><td colspan="4">no nodes registered</td></tr>'
    edge_rows = ""
    for e in stats["edges"]:
        action = ""
        if e["status"] == "active":
            action = (
                f'<form method="post" action="/edges/{e["id"]}/revoke" '
                'onsubmit="return confirm(\'Revoke this edge?\')">'
                '<button type="submit" class="btn-danger">Revoke</button>'
                '</form>'
            )
        edge_rows += (
            f'<tr><td>{esc(e["address"] or "")}</td>'
            f'<td>{esc(e["node_id"] or "")}</td>'
            f'<td>{esc(e["status"])}</td><td>{action}</td></tr>'
        )
    if not edge_rows:
        edge_rows = '<tr><td colspan="4">no edges registered</td></tr>'
    body = (
        banner
        + data_line
        + f'<div class="cards">{cards}</div>'
        + (live_section(live) if live else "")
        + (fleet_section(fleet) if fleet else "")
        + '<div class="table-card">'
          "<h2>Tree growth (14 days)</h2><table>"
          "<tr><th>Date</th><th class=\"num\">Signups</th></tr>"
        + growth_rows + "</table></div>"
        + '<div class="table-card"><h2>Nodes</h2>'
          "<table><tr><th>Name</th><th>Engine</th>"
          "<th>Status</th><th>Last heartbeat</th></tr>"
        + node_rows + "</table></div>"
        + '<div class="table-card"><h2>Edges</h2>'
          "<table><tr><th>Address</th><th>Node</th>"
          "<th>Status</th><th></th></tr>"
        + edge_rows + "</table></div>"
    )
    return page("Dashboard", body)


def _revoke_form(user_id, label="Revoke"):
    return (
        f'<form method="post" action="/users/{user_id}/revoke" '
        'onsubmit="return confirm('
        "'Revoke this user? Both links die immediately.')"
        f'"><button type="submit" class="btn-danger">{label}</button>'
        '</form>'
    )


def _unflag_form(user_id, next_path):
    return (
        f'<form method="post" action="/users/{user_id}/unflag">'
        f'<input type="hidden" name="next" value="{next_path}">'
        '<button type="submit">Unflag</button></form>'
    )


def users_page(users, error=None):
    idle_count = sum(
        1 for u in users if (u.get("usage") or {}).get("idle")
    )
    rows = ""
    for u in users:
        actions = []
        if u["status"] == "active":
            actions.append(_revoke_form(u["id"]))
        if u.get("flagged"):
            actions.append(_unflag_form(u["id"], "/users"))
        elif u["status"] == "active":
            actions.append(
                f'<form method="post" action="/users/{u["id"]}/flag">'
                '<input name="reason" required size="14" '
                'placeholder="reason">'
                '<button type="submit">Flag</button></form>'
            )
        status = (
            '<span class="revoked">revoked</span>'
            if u["status"] == "revoked" else esc(u["status"])
        )
        if u.get("flagged"):
            status += (
                ' <span class="flagged">⚑ FLAGGED</span>'
                '<br><span class="sub">'
                f'{esc(u.get("flag_reason") or "")}</span>'
            )
        if (u.get("usage") or {}).get("idle"):
            # The no-usage badge: a grey housekeeping marker for
            # accounts that registered and never connected. It is
            # deliberately NOT the suspicion flag — idle users do
            # not belong on the flagged page.
            status += ' <span class="idle">بدون مصرف</span>'
        ub = u.get("usage_bytes") or {}
        usage_cell = (
            f"today ↓ {fmt_bytes(ub.get('today_down', 0))}"
            f" · ↑ {fmt_bytes(ub.get('today_up', 0))}"
            f"<br>total ↓ {fmt_bytes(ub.get('total_down', 0))}"
            f" · ↑ {fmt_bytes(ub.get('total_up', 0))}"
        )
        rows += (
            f'<tr><td class="num">{u["id"]}</td>'
            f'<td>{esc(u["display_name"])}</td>'
            f'<td>{esc(u["user_code"] or "")}</td>'
            f'<td>{seg_chip(u["segment"])}</td>'
            f'<td>{esc(u["parent_id"] or "")}</td>'
            f"<td>{status}</td><td>{usage_cell}</td>"
            f"<td>{fmt_date(u['created_at'])}</td>"
            f'<td><div class="actions">{"".join(actions)}</div></td>'
            "</tr>"
        )
    if not rows:
        rows = '<tr><td colspan="9">no users yet</td></tr>'
    err = f'<p class="err">{esc(error)}</p>' if error else ""
    idle_line = (
        f'<p class="muted">{idle_count} idle (بدون مصرف) — registered '
        "over a day ago and never used.</p>"
    )
    body = (
        err
        + idle_line
        + '<div class="table-card">'
        "<table><tr><th class=\"num\">ID</th><th>Name</th><th>Code</th>"
        "<th>Zone</th>"
        "<th>Parent</th><th>Status</th><th>Usage</th><th>Created</th>"
        "<th></th></tr>"
        + rows + "</table></div>"
    )
    return page("Users", body)


def flagged_page(users):
    """The suspicion-flag view (stage 9, pulled forward): every
    flagged user with the reason they were flagged, when, and the
    signal summary the core keeps — children, resets, concurrency
    strikes, last connection activity. The two decisions a human
    can take here are Unflag (the watch ends) and Revoke (the
    existing kill switch). Nothing here deletes anyone."""
    now_ts = time.time()
    rows = ""
    for u in users:
        if not u.get("flagged"):
            continue
        sig = u.get("signals") or {}
        last = sig.get("last_activity")
        last_txt = fmt_age(last, now_ts) if last else "never"
        actions = _unflag_form(u["id"], "/flagged")
        if u["status"] == "active":
            actions += _revoke_form(u["id"])
        rows += (
            f'<tr><td>{esc(u["display_name"])}</td>'
            f'<td>{esc(u["user_code"] or "")}</td>'
            f'<td>{seg_chip(u["segment"])}</td>'
            f'<td>{esc(u.get("flag_reason") or "")}</td>'
            f'<td>{fmt_date(u.get("flagged_at"))}</td>'
            f'<td class="num">{sig.get("children", 0)}</td>'
            f'<td class="num">{sig.get("resets", 0)}</td>'
            f'<td class="num">{sig.get("strikes", 0)}</td>'
            f'<td>{last_txt}</td>'
            f'<td><div class="actions">{actions}</div></td></tr>'
        )
    if not rows:
        rows = ('<tr><td colspan="10">nobody is flagged — '
                "the watch list is empty</td></tr>")
    body = (
        '<p class="muted">A flag is a watch marker only: a flagged '
        "user's access is untouched. Unflag ends the watch; Revoke "
        "is the kill switch. There is no delete — the tree and the "
        "evidence stay.</p>"
        '<div class="table-card">'
        "<table><tr><th>Name</th><th>Code</th><th>Zone</th>"
        "<th>Reason</th><th>Flagged at</th>"
        "<th class=\"num\">Children</th>"
        "<th class=\"num\">Resets</th><th class=\"num\">Strikes</th>"
        "<th>Last activity</th>"
        "<th></th></tr>"
        + rows + "</table></div>"
    )
    return page("Flagged", body)


def costs_page(costs, summary, error=None):
    rows = ""
    for c in costs:
        rows += (
            f'<tr><td>{esc(c["label"] or "")}</td>'
            f'<td class="num">{c["amount_eur"]:.2f}</td>'
            f'<td>{esc(c["period"] or "")}</td>'
            f'<td>{esc(c["renewal_date"] or "")}</td>'
            f'<td>{esc(c["node_id"] or "")}</td></tr>'
        )
    if not rows:
        rows = '<tr><td colspan="5">no costs recorded yet</td></tr>'
    err = f'<p class="err">{esc(error)}</p>' if error else ""
    if summary["alarm"]:
        banner = (
            '<p class="alarm">COST ALARM: recurring spend is '
            f'{summary["monthly_recurring_eur"]:.2f} EUR/month — past '
            f'the {summary["alarm_eur"]:.0f} EUR line.</p>'
        )
    else:
        banner = (
            '<p class="ok">Recurring spend: '
            f'{summary["monthly_recurring_eur"]:.2f} EUR/month '
            f'(alarm line: {summary["alarm_eur"]:.0f} EUR; one-off '
            f'total: {summary["one_off_total_eur"]:.2f} EUR).</p>'
        )
    body = (
        err + banner
        + '<div class="table-card">'
          "<table><tr><th>Label</th><th class=\"num\">EUR</th>"
          "<th>Period</th>"
          "<th>Renewal</th><th>Node</th></tr>"
        + rows + "</table></div>"
        + "<h2>Add a cost</h2>"
          '<form method="post" action="/costs" class="form-card">'
          '<label>Label <input name="label" required></label>'
          '<label>EUR <input name="amount_eur" type="number" '
          'step="0.01" min="0" required></label>'
          '<label>Period <select name="period">'
          '<option value="monthly">monthly</option>'
          '<option value="yearly">yearly</option>'
          '<option value="one-off">one-off</option></select></label>'
          '<label>Renewal <input name="renewal_date" '
          'placeholder="2027-01-28"></label>'
          '<label>Node ID <input name="node_id" type="number" '
          'min="1"></label>'
          '<button type="submit" class="btn-primary">Add</button>'
          '</form>'
    )
    return page("Costs", body)


def updates_page(updates):
    rows = ""
    for engine, info in sorted(updates["engines"].items()):
        running = ", ".join(
            f'{esc(n["node"])}: {esc(n["version"] or "unknown")}'
            for n in info["running"]
        ) or "no node is running it"
        if info["error"]:
            status = ('<span class="pill pill-blocked">check failed: '
                      f'{esc(info["error"])}</span>')
        elif info["latest"] is None:
            status = "not checked yet"
        elif info["update_available"]:
            status = ('<span class="pill pill-suspect">'
                      'update available</span>')
        else:
            status = "up to date"
        latest = (
            f'<a href="{esc(info["url"])}">{esc(info["latest"])}</a>'
            if info["latest"] else "—"
        )
        checked = fmt_age(info["checked_at"], time.time()) \
            if info["checked_at"] else "never"
        rows += (
            f"<tr><td>{esc(engine)}</td><td>{running}</td>"
            f"<td>{latest}</td><td>{status}</td><td>{checked}</td>"
            "</tr>"
        )
    body = (
        '<div class="table-card">'
        "<table><tr><th>Engine</th><th>Running</th><th>Latest</th>"
        "<th>Status</th><th>Checked</th></tr>"
        + rows + "</table></div>"
        + '<form method="post" action="/updates/check">'
          '<button type="submit" class="btn-primary">Check now</button>'
          '</form>'
          '<p class="muted">The watchman only watches. Whether an '
          "update is worth switching for is a human decision; nothing "
          "here upgrades anything by itself.</p>"
    )
    return page("Engine updates", body)


def make_handler(core, password):
    expected_cookie = hmac.new(
        SESSION_SECRET.encode(), b"operator", hashlib.sha256
    ).hexdigest()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep test output clean
            pass

        # -- plumbing -------------------------------------------------
        def _send_html(self, code, text, extra=None):
            data = text.encode()
            self.send_response(code)
            self.send_header("Content-Type",
                             "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _redirect(self, location, extra=None):
            headers = {"Location": location}
            headers.update(extra or {})
            self._send_html(303, "", headers)

        def _authed(self):
            cookies = self.headers.get("Cookie") or ""
            for part in cookies.split(";"):
                name, _, value = part.strip().partition("=")
                if name == SESSION_COOKIE:
                    return hmac.compare_digest(value, expected_cookie)
            return False

        def _form(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode() if length else ""
            return {k: v[0] for k, v in parse_qs(raw).items()}

        def _core_or_down(self, fn):
            try:
                return fn()
            except CoreDown:
                self._send_html(
                    502, page("Core unreachable",
                              '<p class="err">The core API did not '
                              "answer. The panel shows nothing "
                              "rather than something stale.</p>",
                              nav=False))
                return None

        # -- routes ---------------------------------------------------
        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/login":
                return self._send_html(200, login_page())
            if not self._authed():
                return self._redirect("/login")
            if path == "/":
                result = self._core_or_down(core.stats)
                if result is None:
                    return
                code, stats = result
                if code != 200:
                    return self._send_html(
                        502, page("Error", '<p class="err">The core '
                                  "refused the stats read.</p>"))
                live = None
                live_result = self._core_or_down(core.live)
                if live_result is not None and live_result[0] == 200:
                    live = live_result[1]
                fleet = None
                fleet_result = self._core_or_down(core.edges)
                if fleet_result is not None \
                        and fleet_result[0] == 200:
                    fleet = fleet_result[1]
                return self._send_html(
                    200, dashboard_page(stats, live, fleet))
            if path == "/edges":
                result = self._core_or_down(core.edges)
                if result is None:
                    return
                code, fleet = result
                if code != 200:
                    return self._send_html(
                        502, page("Error", '<p class="err">The core '
                                  "refused the edges read.</p>"))
                nodes = []
                stats_result = self._core_or_down(core.stats)
                if stats_result is not None \
                        and stats_result[0] == 200:
                    nodes = stats_result[1].get("nodes", [])
                return self._send_html(
                    200, edges_page(fleet, nodes))
            if path == "/users":
                result = self._core_or_down(core.users)
                if result is None:
                    return
                code, obj = result
                if code != 200:
                    return self._send_html(
                        502, page("Error", '<p class="err">The core '
                                  "refused the user list.</p>"))
                return self._send_html(200, users_page(obj["users"]))
            if path == "/flagged":
                result = self._core_or_down(core.users)
                if result is None:
                    return
                code, obj = result
                if code != 200:
                    return self._send_html(
                        502, page("Error", '<p class="err">The core '
                                  "refused the user list.</p>"))
                return self._send_html(
                    200, flagged_page(obj["users"]))
            if path == "/updates":
                result = self._core_or_down(core.updates)
                if result is None:
                    return
                code, obj = result
                if code != 200:
                    return self._send_html(
                        502, page("Error", '<p class="err">The core '
                                  "refused the updates read.</p>"))
                return self._send_html(200, updates_page(obj))
            if path == "/costs":
                result = self._core_or_down(core.costs)
                if result is None:
                    return
                code, obj = result
                if code != 200:
                    return self._send_html(
                        502, page("Error", '<p class="err">The core '
                                  "refused the cost ledger.</p>"))
                return self._send_html(
                    200, costs_page(obj["costs"], obj["summary"]))
            return self._send_html(404, page("Not found", ""))

        def do_POST(self):
            path = urlparse(self.path).path
            parts = [p for p in path.split("/") if p]
            if path == "/login":
                form = self._form()
                if hmac.compare_digest(
                        form.get("password", ""), password):
                    return self._redirect("/", {
                        "Set-Cookie":
                            f"{SESSION_COOKIE}={expected_cookie}; "
                            "HttpOnly; SameSite=Lax; Path=/"})
                return self._send_html(
                    403, login_page("Wrong password."))
            if not self._authed():
                return self._redirect("/login")
            if path == "/logout":
                return self._redirect("/login", {
                    "Set-Cookie":
                        f"{SESSION_COOKIE}=; HttpOnly; Path=/; "
                        "Max-Age=0"})
            if path == "/updates/check":
                result = self._core_or_down(core.check_updates)
                if result is None:
                    return
                return self._redirect("/updates")
            if path == "/costs":
                form = self._form()
                body = {"label": form.get("label", ""),
                        "period": form.get("period", "monthly"),
                        "renewal_date":
                            form.get("renewal_date") or None}
                try:
                    body["amount_eur"] = float(
                        form.get("amount_eur", ""))
                except ValueError:
                    body["amount_eur"] = -1  # core rejects, we relay
                if form.get("node_id"):
                    try:
                        body["node_id"] = int(form["node_id"])
                    except ValueError:
                        body["node_id"] = None
                result = self._core_or_down(
                    lambda: core.add_cost(body))
                if result is None:
                    return
                code, obj = result
                if code == 201:
                    return self._redirect("/costs")
                result = self._core_or_down(core.costs)
                if result is None:
                    return
                _, current = result
                return self._send_html(
                    400, costs_page(current["costs"],
                                    current["summary"],
                                    error=obj.get(
                                        "error", "rejected")))
            if (len(parts) == 3 and parts[0] == "users"
                    and parts[1].isdigit() and parts[2] == "revoke"):
                result = self._core_or_down(
                    lambda: core.revoke_user(int(parts[1])))
                if result is None:
                    return
                return self._redirect("/users")
            if (len(parts) == 3 and parts[0] == "users"
                    and parts[1].isdigit() and parts[2] == "flag"):
                form = self._form()
                reason = (form.get("reason") or "").strip()
                if not reason:
                    result = self._core_or_down(core.users)
                    if result is None:
                        return
                    _, obj = result
                    return self._send_html(
                        400, users_page(
                            obj["users"],
                            error="A flag needs a reason."))
                result = self._core_or_down(
                    lambda: core.flag_user(int(parts[1]), reason))
                if result is None:
                    return
                return self._redirect("/users")
            if (len(parts) == 3 and parts[0] == "users"
                    and parts[1].isdigit() and parts[2] == "unflag"):
                form = self._form()
                result = self._core_or_down(
                    lambda: core.unflag_user(int(parts[1])))
                if result is None:
                    return
                next_path = form.get("next")
                if next_path not in ("/users", "/flagged"):
                    next_path = "/users"
                return self._redirect(next_path)
            if (len(parts) == 3 and parts[0] == "edges"
                    and parts[1].isdigit() and parts[2] == "revoke"):
                result = self._core_or_down(
                    lambda: core.revoke_edge(int(parts[1])))
                if result is None:
                    return
                return self._redirect("/")
            return self._send_html(404, page("Not found", ""))

    return Handler


def main():
    token = os.environ.get("J4M_PANEL_TOKEN")
    if not token:
        raise SystemExit("J4M_PANEL_TOKEN is not set; refusing to start")
    password = os.environ.get("J4M_PANEL_PASSWORD")
    if not password:
        raise SystemExit(
            "J4M_PANEL_PASSWORD is not set; refusing to start")
    core = CoreClient(
        os.environ.get("J4M_PANEL_CORE_URL", "http://127.0.0.1:8787"),
        token)
    host = os.environ.get("J4M_PANEL_HOST", "127.0.0.1")
    port = int(os.environ.get("J4M_PANEL_PORT", "8899"))
    server = ThreadingHTTPServer(
        (host, port), make_handler(core, password))
    print(f"J4M panel listening on {host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
