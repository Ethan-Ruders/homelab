"""Tableau de bord du homelab.

Phase 1 (lecture) : le serveur interroge les sources en tâche de fond et garde tout en cache ;
les onglets ouverts ne sollicitent jamais directement Docker, Prometheus, Proxmox ou Arcane.
Phase 2 (actions) : une seule route POST, /api/actions, avec une liste blanche stricte,
une confirmation obligatoire, un verrou par cible et un journal SQLite.

Règles (cahier des charges, « À ne surtout pas faire ») : aucune suppression, aucun arrêt
de Proxmox ou d'une VM, aucune action sur Authelia, NPM, AdGuard, Arcane ou le tableau de bord
lui-même, aucun secret renvoyé au navigateur.
"""

import asyncio
import json
import os
import re
import socket
import sqlite3
import ssl
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

TZ = ZoneInfo(os.environ.get("TZ", "Europe/Paris"))
DOCKER_URL = os.environ.get("DOCKER_URL", "http://docker-socket-proxy:2375")
PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://prometheus:9090")
LOKI_URL = os.environ.get("LOKI_URL", "http://loki:3100")
ARCANE_URL = os.environ.get("ARCANE_URL", "http://arcane:3552")
ARCANE_KEY = os.environ.get("ARCANE_API_KEY", "")
PVE_URL = os.environ.get("PROXMOX_URL", "https://192.168.1.200:8006")
PVE_TOKEN = f"{os.environ.get('PROXMOX_TOKEN_ID', '')}={os.environ.get('PROXMOX_TOKEN_SECRET', '')}"
CARRIERE_URL = os.environ.get("CARRIERE_URL", "http://homelab-carriere:8000")
CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", "/config"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
HOST_STATUS = Path(os.environ.get("HOST_STATUS", "/host-status/status.json"))
HOST_REQUESTS = Path(os.environ.get("HOST_REQUESTS", "/host-requests"))
STATIC = Path(__file__).parent / "static"

# Conteneurs sur lesquels aucune action n'est jamais proposée : s'en servir couperait l'accès.
PROTECTED = {"authelia", "nginx-proxy-manager", "adguard-home", "homelab-dashboard", "arcane", "docker-socket-proxy"}

state: dict = {"updated": None, "sources": {}, "docker": {}, "metrics": {}, "proxmox": {}, "arcane": {},
               "host": {}, "loki": {}, "events": [], "carriere": {}, "certs": [], "trend": {}}
_config: dict = {"mtime": None, "data": {"groups": [], "disks": []}}
_locks: set[str] = set()


# ---------------------------------------------------------------- configuration, base de données

def load_config() -> dict:
    path = CONFIG_DIR / "services.yaml"
    try:
        mtime = path.stat().st_mtime
        if mtime != _config["mtime"]:
            _config["data"] = yaml.safe_load(path.read_text()) or {}
            _config["mtime"] = mtime
    except (OSError, yaml.YAMLError) as exc:
        state["sources"]["config"] = {"ok": False, "error": str(exc)[:200]}
    return _config["data"]


def all_services() -> list[dict]:
    return [s for g in load_config().get("groups", []) for s in g.get("services", [])]


def db() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DATA_DIR / "dashboard.db")
    con.execute("CREATE TABLE IF NOT EXISTS journal (at REAL, user TEXT, action TEXT, target TEXT, result TEXT, ok INTEGER)")
    con.execute("CREATE TABLE IF NOT EXISTS samples (at REAL, key TEXT, value REAL)")
    return con


def journal(user: str, action: str, target: str, result: str, ok: bool) -> None:
    with db() as con:
        con.execute("INSERT INTO journal VALUES (?,?,?,?,?,?)", (time.time(), user, action, target, result, int(ok)))


def sample(key: str, value: float) -> None:
    """Un point par heure et par clé, pour les tendances (90 jours gardés)."""
    now = time.time()
    with db() as con:
        last = con.execute("SELECT MAX(at) FROM samples WHERE key=?", (key,)).fetchone()[0]
        if not last or now - last >= 3600:
            con.execute("INSERT INTO samples VALUES (?,?,?)", (now, key, value))
            con.execute("DELETE FROM samples WHERE at < ?", (now - 90 * 86400,))


def series(key: str, days: int = 30) -> list[tuple[float, float]]:
    with db() as con:
        return con.execute("SELECT at, value FROM samples WHERE key=? AND at>=? ORDER BY at",
                           (key, time.time() - days * 86400)).fetchall()


# ---------------------------------------------------------------- sources

async def fetch_docker(c: httpx.AsyncClient) -> dict:
    r = await c.get(f"{DOCKER_URL}/containers/json", params={"all": "true"})
    r.raise_for_status()
    out = {}
    for ct in r.json():
        for name in ct.get("Names", []):
            out[name.lstrip("/")] = {"state": ct.get("State"), "status": ct.get("Status"), "image": ct.get("Image")}
    return out


async def fetch_docker_events(c: httpx.AsyncClient) -> list:
    now = int(time.time())
    flt = json.dumps({"type": ["container"], "event": ["die", "oom", "restart"]})
    r = await c.get(f"{DOCKER_URL}/events", params={"since": now - 86400, "until": now, "filters": flt}, timeout=10)
    r.raise_for_status()
    events = []
    for line in r.text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        attrs = e.get("Actor", {}).get("Attributes", {})
        code = attrs.get("exitCode")
        events.append({"at": e.get("time"), "kind": e.get("Action"), "container": attrs.get("name"), "exit": code})
    return events


async def prom(c: httpx.AsyncClient, query: str) -> list:
    r = await c.get(f"{PROMETHEUS_URL}/api/v1/query", params={"query": query})
    r.raise_for_status()
    return r.json()["data"]["result"]


def first(result: list) -> float | None:
    return float(result[0]["value"][1]) if result else None


async def fetch_metrics(c: httpx.AsyncClient, mounts: list[str]) -> dict:
    fs = 'fstype!~"tmpfs|overlay|squashfs|nsfs"'
    cpu, mt, ma, boot, now, size, avail, load1, ccpu, cmem = await asyncio.gather(
        prom(c, '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[2m])))'),
        prom(c, "node_memory_MemTotal_bytes"),
        prom(c, "node_memory_MemAvailable_bytes"),
        prom(c, "node_boot_time_seconds"),
        prom(c, "node_time_seconds"),
        prom(c, f"node_filesystem_size_bytes{{{fs}}}"),
        prom(c, f"node_filesystem_avail_bytes{{{fs}}}"),
        prom(c, "node_load1"),
        prom(c, 'sum by (name) (rate(container_cpu_usage_seconds_total{name!=""}[2m])) * 100'),
        prom(c, 'sum by (name) (container_memory_working_set_bytes{name!=""})'),
    )
    sizes = {r["metric"]["mountpoint"]: float(r["value"][1]) for r in size}
    avails = {r["metric"]["mountpoint"]: float(r["value"][1]) for r in avail}
    disks = {m: {"size": sizes[m], "used": sizes[m] - avails.get(m, 0)} for m in mounts if m in sizes}
    b, n = first(boot), first(now)
    return {
        "cpu": first(cpu), "load1": first(load1),
        "mem_total": first(mt), "mem_used": (first(mt) or 0) - (first(ma) or 0),
        "uptime": (n - b) if b and n else None, "disks": disks,
        "containers": {r["metric"]["name"]: {"cpu": float(r["value"][1])} for r in ccpu},
        "containers_mem": {r["metric"]["name"]: float(r["value"][1]) for r in cmem},
    }


async def fetch_trend(c: httpx.AsyncClient, mounts: list[str]) -> dict:
    """Croissance sur 30 jours des disques de données (Prometheus) : octets par jour."""
    out = {}
    for m in mounts:
        q = f'deriv(node_filesystem_avail_bytes{{mountpoint="{m}"}}[7d]) * -86400'
        res = await prom(c, q)
        if res:
            out[m] = float(res[0]["value"][1])
    return out


def pve_client() -> httpx.AsyncClient:
    ctx = ssl.create_default_context(cafile=str(CONFIG_DIR / "pve-root-ca.pem"))
    return httpx.AsyncClient(base_url=f"{PVE_URL}/api2/json", verify=ctx, timeout=6.0,
                             headers={"Authorization": f"PVEAPIToken={PVE_TOKEN}"})


async def fetch_proxmox(pc: httpx.AsyncClient, with_snapshots: bool) -> dict:
    async def get(path, **params):
        r = await pc.get(path, params=params)
        r.raise_for_status()
        return r.json()["data"]

    node = (await get("/nodes"))[0]["node"]
    status, qemu, lxc, storages, tasks = await asyncio.gather(
        get(f"/nodes/{node}/status"), get(f"/nodes/{node}/qemu"), get(f"/nodes/{node}/lxc"),
        get(f"/nodes/{node}/storage"), get(f"/nodes/{node}/tasks", typefilter="vzdump", limit=10),
    )
    guests = []
    prev = {g["vmid"]: g for g in state["proxmox"].get("guests", [])}
    for kind, items in (("qemu", qemu), ("lxc", lxc)):
        for g in items:
            vmid = int(g["vmid"])
            snaps = prev.get(vmid, {}).get("snapshots", [])
            if with_snapshots:
                try:
                    snaps = [{"name": s["name"], "at": s.get("snaptime"), "desc": s.get("description", "")}
                             for s in await get(f"/nodes/{node}/{kind}/{vmid}/snapshot") if s["name"] != "current"]
                except httpx.HTTPError:
                    pass
            guests.append({"vmid": vmid, "kind": kind, "name": g.get("name"), "status": g.get("status"),
                           "cpu": g.get("cpu"), "maxcpu": g.get("cpus") or g.get("maxcpu"),
                           "mem": g.get("mem"), "maxmem": g.get("maxmem"), "maxdisk": g.get("maxdisk"),
                           "uptime": g.get("uptime"), "snapshots": snaps})
    guests.sort(key=lambda g: g["vmid"])
    dumps = [{"at": t.get("starttime"), "end": t.get("endtime"), "status": t.get("status")} for t in tasks]
    stor = {s["storage"]: {"used": s.get("used"), "total": s.get("total"), "active": s.get("active")}
            for s in storages}
    return {"node": node, "cpu": status.get("cpu"), "mem": status.get("memory", {}),
            "uptime": status.get("uptime"), "loadavg": status.get("loadavg"),
            "guests": guests, "vzdump": dumps, "storage": stor}


async def fetch_arcane(c: httpx.AsyncClient) -> dict:
    h = {"X-Api-Key": ARCANE_KEY}
    summ, cts = await asyncio.gather(
        c.get(f"{ARCANE_URL}/api/agents/0/images/updates/summary", headers=h),
        c.get(f"{ARCANE_URL}/api/agents/0/containers", params={"limit": 500}, headers=h),
    )
    summ.raise_for_status()
    cts.raise_for_status()
    containers = {}
    for ct in cts.json().get("data", []):
        for n in ct.get("names") or []:
            u = ct.get("updateInfo") or {}
            containers[n.lstrip("/")] = {"id": ct["id"], "update": bool(u.get("hasUpdate")), "image": ct.get("image")}
    return {"summary": summ.json().get("data", {}), "containers": containers}


async def loki(c: httpx.AsyncClient, query: str, hours: int = 24, limit: int = 200) -> list[tuple[float, str]]:
    end = time.time_ns()
    r = await c.get(f"{LOKI_URL}/loki/api/v1/query_range", params={
        "query": query, "start": end - hours * 3600 * 10**9, "end": end, "limit": limit, "direction": "backward"})
    r.raise_for_status()
    out = []
    for stream in r.json()["data"]["result"]:
        for ts, line in stream["values"]:
            out.append((int(ts) / 1e9, line))
    out.sort(key=lambda x: x[0], reverse=True)
    return out[:limit]


IP_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


async def fetch_loki(c: httpx.AsyncClient) -> dict:
    bans, ssh_ok, ssh_ko, auth_ko = await asyncio.gather(
        loki(c, '{job="fail2ban"} |= " Ban "'),
        loki(c, '{job="auth"} |= "sshd" |= "Accepted"'),
        loki(c, '{job="auth"} |= "sshd" |~ "Failed password|Invalid user"'),
        loki(c, '{container="authelia"} |~ "(?i)unsuccessful"'),
    )

    def ips(rows):
        return [{"at": t, "ip": (IP_RE.search(l) or [None, None])[1]} for t, l in rows]

    def logins(rows):
        out = []
        for t, l in rows:
            m = re.search(r"Accepted (\S+) for (\S+) from (\S+)", l)
            if m:
                out.append({"at": t, "method": m[1], "user": m[2], "ip": m[3]})
        return out

    return {"bans": ips(bans), "ssh_logins": logins(ssh_ok), "ssh_failures": len(ssh_ko),
            "authelia_failures": ips(auth_ko)}


async def fetch_carriere(c: httpx.AsyncClient) -> dict:
    r = await c.get(f"{CARRIERE_URL}/api/offres", timeout=10)
    r.raise_for_status()
    data = r.json()
    rows = data if isinstance(data, list) else data.get("offres") or data.get("items") or []
    since = datetime.now(TZ) - timedelta(hours=24)
    new = 0
    for o in rows:
        v = o.get("created_at")
        try:
            if v and datetime.fromisoformat(str(v).replace("Z", "+00:00")) >= since:
                new += 1
        except ValueError:
            pass
    return {"new_24h": new, "total": len(rows)}


def fetch_certs() -> list:
    """Date d'expiration des certificats servis (lecture du certificat seulement)."""
    out = []
    targets = [("Certificat *.homelab.lan", "nginx-proxy-manager", 443, "home.homelab.lan", "homelab-root-ca.crt"),
               ("Certificat Proxmox", PVE_URL.split("//")[1].split(":")[0], 8006, None, "pve-root-ca.pem")]
    for label, host, port, sni, ca in targets:
        try:
            ctx = ssl.create_default_context(cafile=str(CONFIG_DIR / ca))
            ctx.check_hostname = False
            with socket.create_connection((host, port), timeout=4) as sock:
                with ctx.wrap_socket(sock, server_hostname=sni or host) as s:
                    na = s.getpeercert()["notAfter"]
            out.append({"label": label, "expires": ssl.cert_time_to_seconds(na)})
        except Exception as exc:
            out.append({"label": label, "expires": None, "error": type(exc).__name__})
    return out


def read_host_status() -> dict:
    data = json.loads(HOST_STATUS.read_text())
    log = HOST_STATUS.parent / "requests.log"
    reqs = []
    if log.exists():
        for line in log.read_text().splitlines()[-20:]:
            parts = line.split("\t")
            if len(parts) == 3:
                reqs.append({"at": float(parts[0]), "name": parts[1], "msg": parts[2]})
    data["requests"] = reqs
    return data


# ---------------------------------------------------------------- boucle de rafraîchissement

async def run_source(key: str, coro) -> None:
    try:
        result = await coro
        state[key] = result
        state["sources"][key] = {"ok": True, "at": time.time()}
    except Exception as exc:  # une source en panne ne bloque pas les autres
        prev = state["sources"].get(key, {})
        state["sources"][key] = {"ok": False, "at": prev.get("at"), "error": type(exc).__name__}


async def _sync(fn):
    return await asyncio.to_thread(fn)


async def refresher() -> None:
    tick = 0
    async with httpx.AsyncClient(timeout=6.0) as c, pve_client() as pc:
        while True:
            cfg = load_config()
            mounts = [d["mount"] for d in cfg.get("disks", [])]
            jobs = [run_source("docker", fetch_docker(c)), run_source("metrics", fetch_metrics(c, mounts)),
                    run_source("host", _sync(read_host_status))]
            if tick % 3 == 0:  # toutes les minutes
                jobs += [run_source("proxmox", fetch_proxmox(pc, with_snapshots=tick % 15 == 0)),
                         run_source("loki", fetch_loki(c)), run_source("events", fetch_docker_events(c))]
            if tick % 15 == 0:  # toutes les 5 minutes
                jobs += [run_source("arcane", fetch_arcane(c)), run_source("carriere", fetch_carriere(c)),
                         run_source("trend", fetch_trend(c, mounts))]
            if tick % 180 == 0:  # toutes les heures
                jobs.append(run_source("certs", _sync(fetch_certs)))
            await asyncio.gather(*jobs)
            try:
                st = state["proxmox"].get("storage", {}).get("hdd-4to")
                if st and st.get("used") is not None:
                    await asyncio.to_thread(sample, "hdd-4to", float(st["used"]))
                await asyncio.to_thread(write_summary_file)
            except Exception:
                pass
            state["updated"] = time.time()
            tick += 1
            await asyncio.sleep(20)


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(refresher())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


# ---------------------------------------------------------------- calculs

def service_status(svc: dict) -> tuple[str, str]:
    """(statut, détail). ok, warn, down, off (à la demande), link (hors Docker), unknown."""
    name = svc.get("container")
    if not name:
        return "link", "hors Docker"
    if not state["sources"].get("docker", {}).get("ok"):
        return "unknown", "Docker injoignable"
    c = state["docker"].get(name)
    if c is None:
        return ("off", "arrêté (à la demande)") if svc.get("on_demand") else ("down", "conteneur absent")
    st, status = c["state"], c["status"] or ""
    if st == "running":
        if "unhealthy" in status:
            return "warn", "en ligne, santé dégradée"
        if "health: starting" in status:
            return "warn", "démarrage en cours"
        return "ok", status.replace("Up ", "en ligne depuis ").replace(" (healthy)", "")
    if svc.get("on_demand"):
        return "off", "arrêté (à la demande)"
    if st == "restarting":
        return "down", "redémarre en boucle"
    return "down", "arrêté"


def allowed_actions(svc: dict, status: str) -> list[str]:
    name = svc.get("container")
    if not name or name in PROTECTED:
        return []
    acts = ["logs"]
    if status in ("ok", "warn", "down"):
        acts.append("restart")
    if svc.get("on_demand"):
        acts.append("stop" if status in ("ok", "warn") else "start")
    elif status == "down":
        acts.append("start")
    a = state["arcane"].get("containers", {}).get(name)
    if a and a["update"]:
        acts.append("update")
    return acts


def backups_view() -> dict:
    h = state["host"] or {}
    now = time.time()
    items = []
    b = h.get("backup_latest")
    job = (h.get("jobs") or {}).get("backup", {})
    items.append({"key": "age", "label": "Sauvegarde chiffrée (age)", "at": b and b["mtime"],
                  "detail": b and f"{b['size'] / 2**20:.0f} Mo", "next": job.get("next"),
                  "ok": bool(b) and now - b["mtime"] < 26 * 3600 and job.get("result") in ("success", None),
                  "running": job.get("active") == "active"})
    n = h.get("nextcloud_copy_latest")
    job = (h.get("jobs") or {}).get("nextcloud_copy", {})
    items.append({"key": "nextcloud", "label": "Copie Nextcloud (1 To)", "at": n and n["mtime"],
                  "detail": h.get("nextcloud_copy_count") and f"{h['nextcloud_copy_count']} instantanés",
                  "next": job.get("next"),
                  "ok": bool(n) and now - n["mtime"] < 26 * 3600 and job.get("result") in ("success", None),
                  "running": job.get("active") == "active"})
    dumps = state["proxmox"].get("vzdump") or []
    last = dumps[0] if dumps else None
    items.append({"key": "vzdump", "label": "Sauvegarde des VMs (vzdump)", "at": last and last["end"],
                  "detail": last and ("réussie" if last["status"] == "OK" else last["status"]), "next": None,
                  "ok": bool(last) and last["status"] == "OK" and now - (last["end"] or 0) < 8 * 86400,
                  "running": bool(last) and last["end"] is None})
    return {"items": items, "requests": h.get("requests", [])[-5:]}


def hdd_view() -> dict:
    st = (state["proxmox"].get("storage") or {}).get("hdd-4to")
    if not st or not st.get("total"):
        return {}
    pts = series("hdd-4to", 30)
    full_in = None
    if len(pts) >= 7 * 24:  # au moins 7 jours d'historique propre, sinon l'estimation n'a pas de sens
        (t0, v0), (t1, v1) = pts[0], pts[-1]
        rate = (v1 - v0) / max(t1 - t0, 1)
        if rate > 0:
            full_in = (st["total"] - st["used"]) / rate
    return {"used": st["used"], "total": st["total"], "full_in": full_in, "history_points": len(pts)}


def events_view() -> list:
    """Événements des dernières 24 h, du plus récent au plus ancien."""
    ev = []
    lk = state["loki"] or {}
    for b in lk.get("bans", []):
        ev.append({"at": b["at"], "kind": "ban", "text": f"IP bannie par Fail2ban : {b['ip'] or '?'}"})
    ssh: dict = {}
    for s in lk.get("ssh_logins", []):  # regroupées : un agent ouvre souvent des dizaines de sessions
        k = (s["user"], s["ip"])
        e = ssh.setdefault(k, {"at": s["at"], "n": 0})
        e["n"] += 1
    for (u, ip), e in ssh.items():
        n = f" ({e['n']} sessions)" if e["n"] > 1 else ""
        ev.append({"at": e["at"], "kind": "ssh", "text": f"Connexion SSH de {u} depuis {ip}{n}"})
    for a in lk.get("authelia_failures", []):
        ev.append({"at": a["at"], "kind": "auth", "text": f"Échec de connexion Authelia ({a['ip'] or 'IP inconnue'})"})
    for e in state["events"] or []:
        if e["kind"] == "die" and str(e.get("exit")) in NORMAL_EXIT:
            continue
        label = {"die": "s'est arrêté (code %s)" % e.get("exit"), "oom": "a manqué de mémoire",
                 "restart": "a redémarré"}.get(e["kind"], e["kind"])
        ev.append({"at": e["at"], "kind": "docker", "text": f"{e['container']} {label}"})
    for item in backups_view()["items"]:
        if item["at"] and time.time() - item["at"] < 86400:
            ev.append({"at": item["at"], "kind": "backup" if item["ok"] else "backup-ko",
                       "text": f"{item['label']} : {'OK' if item['ok'] else 'problème'}" + (f" · {item['detail']}" if item["detail"] else "")})
    with db() as con:
        for at, user, action, target, result, ok in con.execute(
                "SELECT * FROM journal WHERE at>=? ORDER BY at DESC", (time.time() - 86400,)):
            ev.append({"at": at, "kind": "action", "text": f"{ACTION_LABELS.get(action, action)} {target} : {result}"})
    ev.sort(key=lambda e: e["at"] or 0, reverse=True)
    return ev[:60]


def night_summary(counts: dict) -> list[str]:
    lines = []
    for item in backups_view()["items"]:
        if item["at"] and time.time() - item["at"] < 30 * 3600:
            lines.append(f"{'✅' if item['ok'] else '❌'} {item['label']}" + (f" ({item['detail']})" if item["detail"] else ""))
        elif item["key"] != "vzdump":
            lines.append(f"❌ {item['label']} : pas de passage récent")
    lk = state["loki"] or {}
    if lk.get("bans"):
        lines.append(f"🛡️ {len(lk['bans'])} IP bannie(s) par Fail2ban")
    crashes = [e for e in state["events"] or [] if e["kind"] == "oom" or (e["kind"] == "die" and str(e.get("exit")) not in NORMAL_EXIT)]
    if crashes:
        lines.append(f"⚠️ {len(crashes)} arrêt(s) inattendu(s) de conteneur")
    upd = (state["arcane"].get("summary") or {}).get("imagesWithUpdates")
    if upd:
        lines.append(f"⬆️ {upd} image(s) à mettre à jour")
    nc = state["carriere"].get("new_24h") if state["carriere"] else None
    if nc:
        lines.append(f"💼 Career Radar : {nc} nouvelle(s) offre(s)")
    if counts.get("down"):
        lines.append(f"🔴 {counts['down']} service(s) en panne en ce moment")
    return lines


def write_summary_file() -> None:
    """Résumé lu par la tâche du matin côté serveur, qui l'envoie sur Discord via n8n."""
    counts = build_state()["counts"]
    out = {"generated": time.time(), "title": "Résumé de la nuit", "lines": night_summary(counts),
           "severity": "critical" if counts.get("down") else ("warning" if any(l.startswith(("❌", "⚠️")) for l in night_summary(counts)) else "ok")}
    tmp = DATA_DIR / "summary.json.tmp"
    tmp.write_text(json.dumps(out, ensure_ascii=False))
    tmp.replace(DATA_DIR / "summary.json")


NORMAL_EXIT = {"0", "143"}  # arrêt propre ou demandé (SIGTERM)

ACTION_LABELS = {"restart": "Redémarrage de", "start": "Démarrage de", "stop": "Arrêt de",
                 "update": "Mise à jour de", "backup-now": "Sauvegarde", "snapshot": "Snapshot de"}


def build_state(user: str | None = None) -> dict:
    cfg = load_config()
    groups, counts, problems = [], {"ok": 0, "warn": 0, "down": 0, "off": 0}, []
    m = state["metrics"] or {}
    arc = state["arcane"].get("containers", {})
    for g in cfg.get("groups", []):
        items = []
        for svc in g.get("services", []):
            st, detail = service_status(svc)
            if st in counts:
                counts[st] += 1
            if st in ("down", "warn"):
                problems.append({"name": svc["name"], "status": st, "detail": detail})
            cname = svc.get("container")
            extra = ""
            if svc.get("widget") == "carriere" and state["carriere"]:
                extra = f"{state['carriere'].get('new_24h', 0)} nouvelle(s) offre(s) en 24 h"
            items.append({
                "id": slug(svc["name"]), "name": svc["name"], "url": svc.get("url"), "desc": svc.get("desc", ""),
                "icon": svc.get("icon", svc["name"][:2]), "color": svc.get("color", 1),
                "status": st, "detail": detail, "extra": extra, "container": cname,
                "protected": cname in PROTECTED, "help": svc.get("help", []),
                "update": bool(cname and arc.get(cname, {}).get("update")),
                "cpu": cname and (m.get("containers", {}).get(cname) or {}).get("cpu"),
                "mem": cname and m.get("containers_mem", {}).get(cname),
                "actions": allowed_actions(svc, st),
            })
        groups.append({"name": g["name"], "services": items})
    disks = [{"label": d["label"], "mount": d["mount"], **m.get("disks", {}).get(d["mount"], {}),
              "growth_per_day": (state["trend"] or {}).get(d["mount"])} for d in cfg.get("disks", [])]
    px = state["proxmox"] or {}
    return {
        "user": user, "updated": state["updated"], "sources": state["sources"], "counts": counts,
        "problems": problems, "groups": groups,
        "host": {k: m.get(k) for k in ("cpu", "load1", "mem_total", "mem_used", "uptime")},
        "disks": disks, "hdd": hdd_view(), "backups": backups_view(),
        "proxmox": {k: px.get(k) for k in ("node", "cpu", "mem", "uptime", "loadavg", "guests")},
        "updates": (state["arcane"].get("summary") or {}), "carriere": state["carriere"],
        "certs": state["certs"], "security": {
            "bans": (state["loki"] or {}).get("bans", [])[:20],
            "ssh_logins": group_logins((state["loki"] or {}).get("ssh_logins", [])),
            "ssh_failures": (state["loki"] or {}).get("ssh_failures"),
            "authelia_failures": (state["loki"] or {}).get("authelia_failures", [])[:20],
            "fail2ban": (state["host"] or {}).get("fail2ban_sshd"),
        },
    }


def group_logins(rows: list) -> list:
    out: dict = {}
    for r in rows:
        e = out.setdefault((r["user"], r["ip"]), {"user": r["user"], "ip": r["ip"], "at": r["at"], "n": 0})
        e["n"] += 1
        e["at"] = max(e["at"], r["at"])
    return sorted(out.values(), key=lambda e: e["at"], reverse=True)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def who(request: Request) -> str:
    return request.headers.get("remote-user") or "inconnu"


# ---------------------------------------------------------------- routes de lecture

@app.get("/api/state")
def api_state(request: Request) -> JSONResponse:
    s = build_state(request.headers.get("remote-name") or request.headers.get("remote-user"))
    s["events"] = events_view()
    s["summary"] = night_summary(s["counts"])
    return JSONResponse(s, headers={"Cache-Control": "no-store"})


@app.get("/api/logs/{service_id}")
async def api_logs(service_id: str) -> JSONResponse:
    svc = next((s for s in all_services() if slug(s["name"]) == service_id), None)
    if not svc or not svc.get("container"):
        raise HTTPException(404, "service inconnu")
    async with httpx.AsyncClient(timeout=8.0) as c:
        try:
            rows = await loki(c, f'{{container="{svc["container"]}"}}', hours=6, limit=200)
        except httpx.HTTPError:
            raise HTTPException(502, "Loki injoignable")
    return JSONResponse({"lines": [{"at": t, "line": l[:2000]} for t, l in reversed(rows)]},
                        headers={"Cache-Control": "no-store"})


@app.get("/api/journal")
def api_journal() -> JSONResponse:
    with db() as con:
        rows = con.execute("SELECT * FROM journal ORDER BY at DESC LIMIT 200").fetchall()
    return JSONResponse([{"at": r[0], "user": r[1], "action": r[2], "label": ACTION_LABELS.get(r[2], r[2]),
                          "target": r[3], "result": r[4], "ok": bool(r[5])} for r in rows])


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


# ---------------------------------------------------------------- actions (liste blanche)

@app.post("/api/actions")
async def api_actions(request: Request) -> JSONResponse:
    origin = request.headers.get("origin")
    host = request.headers.get("host")
    if origin and host and origin.split("://", 1)[-1] != host:
        raise HTTPException(403, "origine refusée")
    body = await request.json()
    if body.get("confirm") is not True:
        raise HTTPException(400, "confirmation manquante")
    action, target = str(body.get("action", "")), str(body.get("target", ""))
    user = who(request)
    key = f"{action}:{target}"
    if key in _locks:
        raise HTTPException(409, "action déjà en cours sur cette cible")
    _locks.add(key)
    try:
        ok, msg, label = await run_action(action, target)
    except HTTPException:
        raise
    except Exception as exc:
        ok, msg, label = False, f"échec : {type(exc).__name__}", target
    finally:
        _locks.discard(key)
    journal(user, action, label, msg, ok)
    return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 502)


async def run_action(action: str, target: str) -> tuple[bool, str, str]:
    if action in ("restart", "start", "stop", "update"):
        svc = next((s for s in all_services() if slug(s["name"]) == target), None)
        if not svc:
            raise HTTPException(404, "service inconnu")
        st, _ = service_status(svc)
        if action not in allowed_actions(svc, st):
            raise HTTPException(403, "action non autorisée pour ce service")
        cid = state["arcane"].get("containers", {}).get(svc["container"], {}).get("id")
        if not cid:
            raise HTTPException(503, "Arcane ne connaît pas ce conteneur")
        h = {"X-Api-Key": ARCANE_KEY}
        async with httpx.AsyncClient(timeout=120.0) as c:
            if action == "update":
                r = await c.post(f"{ARCANE_URL}/api/agents/0/containers/{cid}/update", params={"async": "true"}, headers=h)
            else:
                r = await c.post(f"{ARCANE_URL}/api/agents/0/containers/{cid}", params={"action": action}, headers=h)
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        ok = r.status_code < 300 and (data.get("success", True) is not False)
        if action == "update" and ok:
            asyncio.create_task(refresh_arcane_later())
        async with httpx.AsyncClient(timeout=6.0) as c2:  # l'écran reflète l'action tout de suite
            await run_source("docker", fetch_docker(c2))
        msgs = {"restart": "redémarré", "start": "démarré", "stop": "arrêté", "update": "mise à jour lancée"}
        return ok, msgs[action] if ok else f"échec ({r.status_code})", svc["name"]

    if action == "backup-now":
        jobs = (state["host"] or {}).get("jobs", {})
        if jobs.get("backup", {}).get("active") == "active":
            return False, "une sauvegarde est déjà en cours", "chiffrée (age)"
        (HOST_REQUESTS / "backup-now").write_text(str(time.time()))
        return True, "demandée au serveur", "chiffrée (age)"

    if action == "snapshot":
        guest = next((g for g in state["proxmox"].get("guests", []) if str(g["vmid"]) == target), None)
        if not guest:
            raise HTTPException(404, "machine inconnue")
        name = "dash-" + datetime.now(TZ).strftime("%Y%m%d-%H%M")
        node = state["proxmox"]["node"]
        async with pve_client() as pc:
            r = await pc.post(f"/nodes/{node}/{guest['kind']}/{guest['vmid']}/snapshot",
                              data={"snapname": name, "description": "Snapshot via tableau de bord"})
        ok = r.status_code < 300
        return ok, (f"snapshot {name} lancé" if ok else f"échec ({r.status_code})"), f"{guest['name']} ({guest['vmid']})"

    raise HTTPException(400, "action inconnue")


async def refresh_arcane_later() -> None:
    await asyncio.sleep(60)
    async with httpx.AsyncClient(timeout=10.0) as c:
        await run_source("arcane", fetch_arcane(c))


# ---------------------------------------------------------------- pages

@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
