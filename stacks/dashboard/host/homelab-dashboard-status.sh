#!/usr/bin/env bash
# Écrit l'état des tâches système pour le tableau de bord (lecture seule pour lui).
# Lancé par root via homelab-dashboard-status.timer toutes les 2 minutes.
set -euo pipefail
OUT_DIR=/var/lib/homelab-dashboard/status
mkdir -p "$OUT_DIR"
python3 - "$OUT_DIR" <<'PY'
import json, os, sqlite3, subprocess, sys, time
from collections import Counter

OUT = sys.argv[1]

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
    return {"active": s.get("ActiveState"), "result": s.get("Result"), "exit_code": s.get("ExecMainStatus"),
            "started": ts(s.get("ExecMainStartTimestamp")), "finished": ts(s.get("ExecMainExitTimestamp")),
            "next": ts(t.get("NextElapseUSecRealtime"))}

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
        if "Banned IP list" in line: r["ips"] = line.split(":", 1)[-1].split()
    return r

def kuma():
    """Disponibilité sur 7 jours, lue en lecture seule dans la base d'Uptime Kuma."""
    p = "/var/lib/docker/volumes/uptime-kuma_uptime_kuma_data/_data/kuma.db"
    try:
        c = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
        since = int(time.time()) - 7 * 86400
        rows = c.execute("""SELECT m.id, m.name, m.active, COALESCE(SUM(s.up),0), COALESCE(SUM(s.down),0), AVG(s.ping)
                            FROM monitor m LEFT JOIN stat_daily s ON s.monitor_id = m.id AND s.timestamp >= ?
                            GROUP BY m.id ORDER BY m.name""", (since,)).fetchall()
        last = dict(c.execute("""SELECT monitor_id, status FROM heartbeat WHERE id IN
                                 (SELECT MAX(id) FROM heartbeat GROUP BY monitor_id)""").fetchall())
        c.close()
        return [{"name": n, "active": bool(a), "uptime": (u / (u + d) * 100) if (u + d) else None,
                 "ping": round(p, 1) if p else None, "up_now": last.get(i) == 1} for i, n, a, u, d, p in rows]
    except Exception as exc:
        return {"error": type(exc).__name__}

def adguard():
    """Compteurs AdGuard lus de façon incrémentale dans querylog.json (jamais relu en entier)."""
    log = "/home/ethan/adguard/workdir/data/querylog.json"
    st_path = os.path.join(OUT, "adguard-state.json")
    try:
        st = json.load(open(st_path))
    except Exception:
        st = {}
    try:
        info = os.stat(log)
    except OSError:
        return {"error": "querylog absent"}
    offset = st.get("offset", 0)
    if st.get("inode") != info.st_ino or offset > info.st_size:
        offset = max(0, info.st_size - 20 * 2**20)  # premier passage ou rotation : les 20 derniers Mo
    days = st.get("days", {})
    with open(log, "rb") as f:
        f.seek(offset)
        if offset and st.get("inode") != info.st_ino:
            offset += len(f.readline())  # ligne coupée au début de la fenêtre
        for raw in f:
            if not raw.endswith(b"\n"):
                break
            offset += len(raw)
            try:
                q = json.loads(raw)
            except ValueError:
                continue
            day = q.get("T", "")[:10]
            d = days.setdefault(day, {"total": 0, "blocked": 0, "top": {}, "clients": {}})
            d["total"] += 1
            ip = q.get("IP", "?")
            d["clients"][ip] = d["clients"].get(ip, 0) + 1
            if (q.get("Result") or {}).get("IsFiltered"):
                d["blocked"] += 1
                host = q.get("QH", "?")
                d["top"][host] = d["top"].get(host, 0) + 1
    for k in sorted(days)[:-3]:
        del days[k]
    for d in days.values():  # on borne la taille des compteurs
        d["top"] = dict(Counter(d["top"]).most_common(200))
        d["clients"] = dict(Counter(d["clients"]).most_common(50))
    json.dump({"inode": info.st_ino, "offset": offset, "days": days}, open(st_path, "w"))
    today = time.strftime("%Y-%m-%d", time.gmtime())
    d = days.get(today, {"total": 0, "blocked": 0, "top": {}, "clients": {}})
    return {"day": today, "total": d["total"], "blocked": d["blocked"],
            "top_blocked": Counter(d["top"]).most_common(5), "top_clients": Counter(d["clients"]).most_common(5)}

def images():
    """Historique des images de chaque conteneur (pour pouvoir revenir à la version d'avant)."""
    path = os.path.join(OUT, "images.json")
    try:
        hist = json.load(open(path))
    except Exception:
        hist = {}
    out = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True).stdout.split()
    for name in out:
        r = subprocess.run(["docker", "inspect", name, "--format", "{{.Image}}|{{.Config.Image}}|{{.Created}}"],
                           capture_output=True, text=True)
        if r.returncode:
            continue
        img_id, ref, _ = r.stdout.strip().split("|", 2)
        h = hist.setdefault(name, [])
        if not h or h[-1]["id"] != img_id:
            h.append({"id": img_id, "ref": ref, "seen": time.time()})
            del h[:-5]
    json.dump(hist, open(path, "w"))
    os.chmod(path, 0o644)
    rollback = {}
    for name, h in hist.items():
        if len(h) >= 2:
            ok = subprocess.run(["docker", "image", "inspect", h[-2]["id"]], capture_output=True).returncode == 0
            if ok:
                rollback[name] = {"previous": h[-2]["id"][7:19], "since": h[-1]["seen"]}
    return rollback

def maintenance():
    try:
        d = json.load(open(os.path.join(OUT, "maintenance.json")))
        return d if d.get("until", 0) > time.time() else None
    except Exception:
        return None

snaps = "/srv/nextcloud-copy/snapshots"
try:
    n_snaps = len([d for d in os.listdir(snaps) if d.startswith("20")])
except OSError:
    n_snaps = None

data = {
    "generated": time.time(),
    "jobs": {"backup": job("homelab-backup"), "nextcloud_copy": job("nextcloud-copy"),
             "health_check": job("homelab-cert-check"),
             "carriere_scan": {"active": show("homelab-dashboard-carriere-scan.service", ["ActiveState"]).get("ActiveState")}},
    "backup_latest": latest_file("/home/ethan/backups/homelab/latest.tar.gz.age"),
    "nextcloud_copy_latest": latest_file(snaps + "/latest"),
    "nextcloud_copy_count": n_snaps,
    "fail2ban_sshd": f2b(),
    "kuma": kuma(),
    "adguard": adguard(),
    "rollback": images(),
    "maintenance": maintenance(),
}
tmp = os.path.join(OUT, "status.json.tmp")
with open(tmp, "w") as f:
    json.dump(data, f)
os.chmod(tmp, 0o644)
os.replace(tmp, os.path.join(OUT, "status.json"))
PY
