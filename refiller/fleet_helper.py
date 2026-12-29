#!/usr/bin/env python3
"""Fleet helper — the refiller's hands on the core box.

This small script is deployed ON the core box (web-02) and nowhere
else. The standby refiller (which lives on the old droplet) reaches
it over SSH through the droplet's Tailscale bridge and asks it two
things:

    fleet_helper.py state      print the fleet view as JSON
    fleet_helper.py register   read an edge registration JSON from
                               stdin, post it, print the answer

Both go through the core's own admin API on the loopback interface.
The panel token is read here, on this box, from the core's env file
— it never leaves the box, never crosses the SSH channel, and is
never printed. What crosses the channel is only the API's answers:
edges, verdicts, assignments and recent detection events, none of
which are secrets.

Standard library only.

Environment (both optional; the defaults are this box's layout):
    J4M_FLEET_HELPER_ENV_FILE  env file holding the panel token
                               (default: /home/amir/j4m/env/core.env)
    J4M_FLEET_HELPER_CORE_URL  the core's loopback base URL
                               (default: http://127.0.0.1:8787)
"""

import json
import os
import sys
import urllib.error
import urllib.request

ENV_FILE = os.environ.get(
    "J4M_FLEET_HELPER_ENV_FILE", "/home/amir/j4m/env/core.env")
CORE_URL = os.environ.get(
    "J4M_FLEET_HELPER_CORE_URL", "http://127.0.0.1:8787").rstrip("/")


def read_panel_token(path):
    """The panel token from the core's env file. Read here, used
    here, printed nowhere."""
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line.startswith("J4M_CORE_PANEL_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("fleet_helper: J4M_CORE_PANEL_TOKEN not in env file")


def call(method, path, token, body=None):
    data = None
    headers = {"Authorization": f"Bearer {token}"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        CORE_URL + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"error": raw[:200]}


def main(argv):
    if len(argv) != 2 or argv[1] not in ("state", "register"):
        print("usage: fleet_helper.py state|register", file=sys.stderr)
        return 2
    token = read_panel_token(ENV_FILE)
    if argv[1] == "state":
        code, obj = call("GET", "/admin/edges", token)
    else:
        try:
            body = json.loads(sys.stdin.read())
        except ValueError:
            print("fleet_helper: register body is not JSON",
                  file=sys.stderr)
            return 2
        code, obj = call("POST", "/admin/edges", token, body)
    print(json.dumps({"status": code, "body": obj}))
    return 0 if code in (200, 201) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
