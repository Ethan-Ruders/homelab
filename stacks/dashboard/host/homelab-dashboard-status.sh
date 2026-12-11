#!/usr/bin/env bash
# Écrit l'état des tâches système pour le tableau de bord (lecture seule pour lui).
# Lancé par root via homelab-dashboard-status.timer toutes les 2 minutes.
set -euo pipefail
OUT_DIR=/var/lib/homelab-dashboard/status
mkdir -p "$OUT_DIR"
python3 - "$OUT_DIR/status.json" <<'PY'
import json, os, subprocess, sys, time

def show(unit, props):
    out = subprocess.run(["systemctl", "show", unit, "-p", ",".join(props), "--timestamp=unix"],
                         capture_output=True, text=True).stdout
    d = {}
    for line in out.splitlines():
        k, _, v = line.partition("=")
        d[k] = v
    return d

def ts(v):
    v = (v or "").strip()
    return float(v.lstrip("@")) if v.startswith("@") else None

def job(unit):
    s = show(unit + ".service", ["Result", "ExecMainStatus", "ExecMainStartTimestamp", "ExecMainExitTimestamp", "ActiveState"])
    t = show(unit + ".timer", ["NextElapseUSecRealtime", "LastTriggerUSec"])
    return {
        "active": s.get("ActiveState"),
        "result": s.get("Result"),
        "exit_code": s.get("ExecMainStatus"),
        "started": ts(s.get("ExecMainStartTimestamp")),
        "finished": ts(s.get("ExecMainExitTimestamp")),
        "next": ts(t.get("NextElapseUSecRealtime")),
    }

def latest_file(path):
    try:
        real = os.path.realpath(path)
        st = os.stat(real)
        return {"name": os.path.basename(real), "size": st.st_size, "mtime": st.st_mtime}
    except OSError:
        return None

def f2b():
    try:
        out = subprocess.run(["fail2ban-client", "status", "sshd"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return None
    r = {}
    for line in out.splitlines():
        if "Currently banned" in line: r["banned"] = int(line.split(":")[-1])
        if "Total banned" in line: r["total_banned"] = int(line.split(":")[-1])
        if "Total failed" in line: r["total_failed"] = int(line.split(":")[-1])
    return r

snaps = "/srv/nextcloud-copy/snapshots"
try:
    n_snaps = len([d for d in os.listdir(snaps) if d.startswith("20")])
except OSError:
    n_snaps = None

data = {
    "generated": time.time(),
    "jobs": {
        "backup": job("homelab-backup"),
        "nextcloud_copy": job("nextcloud-copy"),
        "health_check": job("homelab-cert-check"),
    },
    "backup_latest": latest_file("/home/ethan/backups/homelab/latest.tar.gz.age"),
    "nextcloud_copy_latest": latest_file(snaps + "/latest"),
    "nextcloud_copy_count": n_snaps,
    "fail2ban_sshd": f2b(),
}
tmp = sys.argv[1] + ".tmp"
with open(tmp, "w") as f:
    json.dump(data, f)
os.chmod(tmp, 0o644)
os.replace(tmp, sys.argv[1])
PY
