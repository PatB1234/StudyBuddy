"""One screen for the whole swarm. Usage: python dashboard.py   (Ctrl+C closes it; the test carries on)"""
import os
import ssl
import threading
import time
import urllib.request

import swarm

NAMES = {"crowd": "1 Crowd", "files": "2 Files", "ai": "3 AI", "gui": "4 GUI", "attacker": "5 Attacker", "chaos": "6 Chaos"}
R, G, Y, B, D, X = "\033[31m", "\033[32m", "\033[33m", "\033[1m", "\033[2m", "\033[0m"
site = {"ok": None, "secs": 0.0, "worst": 0.0, "bad": 0, "n": 0}


def check_site():
    while True:
        t0 = time.time()
        try:
            req = urllib.request.Request(swarm.r.API + "/cloud_check", headers={"User-Agent": "studdy-dashboard"})
            site["ok"] = urllib.request.urlopen(req, timeout=10, context=ssl.create_default_context()).status == 200
        except Exception:
            site["ok"] = False
        site["secs"] = time.time() - t0
        site["worst"] = max(site["worst"], site["secs"])
        site["n"] += 1
        site["bad"] += not site["ok"]
        time.sleep(3)


def screen():
    every = swarm.statuses()
    latest = {}
    for s in sorted(every, key=lambda s: s["t"]):
        latest[s["front"]] = s
    now = time.time()
    live = [s for s in latest.values() if s["state"] == "running" and now - s["t"] < 15]
    phase = live[0]["phase"] if live else (max(latest.values(), key=lambda s: s["t"])["phase"] if latest else "-")
    mark = "checking" if site["ok"] is None else f"{G}UP{X}" if site["ok"] else f"{R}DOWN{X}"
    left = f"{max(0, max(s['end'] for s in live) - now) / 60:.1f} min left" if live else "not running"
    out = [f"{B}StuddyBuddy swarm{X}   {time.strftime('%H:%M:%S')}   phase {B}{phase}{X}, {left}",
           f"Site {mark}  answers in {site['secs']:.2f}s (worst {site['worst']:.2f}s, {site['bad']} of {site['n']} checks failed)", ""]
    out.append(f"{B}{'agent':12}{'state':13}{'students':>9}{'requests':>10}{'failed':>8}{'p95':>8}{'slowest':>9}{'leaks':>7}{'AI':>6}  latest{X}")
    for f in swarm.FRONTS:
        s = latest.get(f)
        if not s:
            out.append(f"{NAMES[f]:12}{D}waiting{X}")
            continue
        quiet = s["state"] not in ("finished", "stopped") and now - s["t"] > 15
        state = "no signal" if quiet else s["state"]
        colour = R if quiet or state == "stopped" else G if state == "running" else D if state == "finished" else Y
        out.append(f"{NAMES[f]:12}{colour}{state:13}{X}{s['students']:>5}/{s['of']:<3}{s['requests']:>10}{R if s['failed'] else ''}{s['failed']:>8}{X}"
                   f"{s['p95']:>7.1f}s{s['max']:>8.1f}s{R if s['leaks'] else ''}{s['leaks']:>7}{X}{s['ai']:>6}  {s['last'][:60]}")
    now_rows = [s for s in latest.values() if s["phase"] == phase]
    out.append(f"{B}{'this phase':25}{sum(s['students'] for s in now_rows):>5}/{sum(s['of'] for s in now_rows):<3}{sum(s['requests'] for s in now_rows):>10}{sum(s['failed'] for s in now_rows):>8}{'':17}"
               f"{sum(s['leaks'] for s in now_rows):>7}{sum(s['ai'] for s in now_rows):>6}{X}")
    out += ["", f"AI requests, all phases: {sum(s['ai'] for s in every)} of {swarm.AI_BUDGET}      p95 and slowest cover the last minute"]
    if os.path.exists(swarm.r.STOP_FILE):
        with open(swarm.r.STOP_FILE) as f:
            out.append(f"{R}{B}STOPPED: {f.read().strip()}{X}")
    out += ["", f"{B}Events{X}"]
    try:
        with open(swarm.EVENTS) as f:
            out += [line.rstrip()[:150] for line in f.readlines()[-12:]]
    except OSError:
        out.append("nothing yet")
    out += ["", f"{D}Stop everything:  touch {swarm.r.STOP_FILE}{X}"]
    return out


if __name__ == "__main__":
    threading.Thread(target=check_site, daemon=True).start()
    try:
        while True:
            print("\033[H" + "\n".join(line + "\033[K" for line in screen()) + "\033[J", end="", flush=True)
            time.sleep(1)
    except KeyboardInterrupt:
        print()
