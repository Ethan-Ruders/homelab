// Tableau de bord homelab : rendu côté navigateur. Les actions passent toutes par /api/actions,
// toujours après une confirmation explicite. L'état arrive en temps réel (/api/stream), avec repli
// sur une lecture toutes les 15 s si le flux est coupé.
const $ = (id) => document.getElementById(id);
const fmt = new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 1 });
const GB = 1024 ** 3;
let last = null;

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const size = (b) => (b == null ? "?" : b >= 1024 * GB ? fmt.format(b / 1024 / GB) + " To" : b >= GB ? fmt.format(b / GB) + " Go" : fmt.format(b / 1024 ** 2) + " Mo");
const rate = (b) => (b == null ? "?" : b * 8 >= 1e6 ? fmt.format((b * 8) / 1e6) + " Mbit/s" : fmt.format((b * 8) / 1e3) + " kbit/s");
const pct = (x) => Math.max(0, Math.min(100, x));
const slug = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
const ago = (t) => {
  if (!t) return "jamais";
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  if (s < 60) return `il y a ${s} s`;
  if (s < 3600) return `il y a ${Math.round(s / 60)} min`;
  if (s < 172800) return `il y a ${Math.round(s / 3600)} h`;
  return `il y a ${Math.round(s / 86400)} j`;
};
const inFuture = (t) => {
  if (!t) return "";
  const s = Math.round(t - Date.now() / 1000);
  if (s <= 0) return "imminente";
  return s < 3600 ? `dans ${Math.round(s / 60)} min` : `dans ${Math.round(s / 3600)} h`;
};
const duration = (s) => {
  if (!s) return "";
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600);
  return d ? `${d} j ${h} h` : `${h} h ${Math.floor((s % 3600) / 60)} min`;
};
const hm = (t) => new Date(t * 1000).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
const dt = (t) => new Date(t * 1000).toLocaleString("fr-FR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const fullIn = (s) => { const d = s / 86400; return d > 730 ? "plus de 2 ans" : d > 60 ? `${Math.round(d / 30)} mois` : `${Math.round(d)} j`; };
const flag = (cc) => (cc && /^[A-Z]{2}$/.test(cc) ? String.fromCodePoint(...[...cc].map((c) => 0x1f1a5 + c.charCodeAt(0))) : "🏠");
const LABEL = { ok: "", warn: "à surveiller", down: "en panne", off: "", link: "", unknown: "?" };
const ACT = { restart: "Redémarrer", start: "Démarrer", stop: "Arrêter", update: "Mettre à jour", rollback: "Revenir à la version d’avant" };
const pillOf = (st) => ({ ok: "ok", warn: "warn", down: "down" }[st] || "");
const allServices = () => (last ? last.groups.flatMap((g) => g.services) : []);

// ------------------------------------------------------------------ favoris (gardés dans ce navigateur)

const DEFAULT_FAVS = ["nextcloud", "immich", "vaultwarden"];
const getFavs = () => { try { return JSON.parse(localStorage.getItem("favs")) ?? DEFAULT_FAVS; } catch { return DEFAULT_FAVS; } };
const toggleFav = (id) => {
  const f = getFavs();
  localStorage.setItem("favs", JSON.stringify(f.includes(id) ? f.filter((x) => x !== id) : [...f, id].slice(0, 8)));
  if (last) { renderFavs(last); renderGroups(last); if (currentView()[0] === "service") route(); }
};

// ------------------------------------------------------------------ accueil

function renderBanner(s) {
  const b = $("banner");
  const { ok, warn, down, off } = s.counts;
  const dockerOk = s.sources.docker && s.sources.docker.ok;
  const badBackups = s.backups.items.filter((i) => !i.ok && !i.running);
  const badDisks = (s.smart || []).filter((d) => d.status === "down");
  let cls = "", title, sub;
  if (!dockerOk) {
    cls = "unknown"; title = "État inconnu";
    sub = "Docker ne répond pas au tableau de bord. Les dernières valeurs connues sont affichées.";
  } else if (down || badDisks.length) {
    cls = "down"; const n = down + badDisks.length;
    title = n === 1 ? "1 problème" : `${n} problèmes`;
    if (down && !badDisks.length) title = down === 1 ? "1 service en panne" : `${down} services en panne`;
  } else if (warn || badBackups.length) {
    cls = "warn"; const n = warn + badBackups.length;
    title = n === 1 ? "1 point à surveiller" : `${n} points à surveiller`;
  } else {
    title = "Tout fonctionne";
  }
  if (dockerOk) {
    const pb = s.problems.map((p) => `<a href="#/service/${esc(slug(p.name))}">${esc(p.name)}</a> (${esc(p.detail)})`)
      .concat(badBackups.map((i) => `${esc(i.label)} en retard`))
      .concat(badDisks.map((d) => `<a href="#/machines">disque ${esc(d.model)}</a> en mauvaise santé`)).join(", ");
    sub = pb || `${ok} services en ligne` + (off ? ` · ${off} arrêté${off > 1 ? "s" : ""} à la demande` : "");
    if (s.maintenance) sub += ` · <span class="maint-on">maintenance jusqu’à ${hm(s.maintenance.until)}</span>`;
  }
  b.className = "banner " + cls;
  $("banner-title").textContent = title;
  $("banner-sub").innerHTML = sub;
  document.title = (down ? `(${down}) ` : "") + "Homelab";
  setFavicon(down ? "#fa5252" : warn || badBackups.length ? "#fab005" : null);
}

let favState = null;
function setFavicon(color) {
  if (favState === color) return;
  favState = color;
  const link = $("favicon");
  if (!color) { link.type = "image/svg+xml"; link.href = "/static/icon.svg"; return; }
  const c = document.createElement("canvas"); c.width = c.height = 64;
  const x = c.getContext("2d");
  const g = x.createLinearGradient(0, 0, 64, 64); g.addColorStop(0, "#7c5cff"); g.addColorStop(1, "#2fd3c4");
  x.fillStyle = g; x.beginPath(); x.roundRect(0, 0, 64, 64, 14); x.fill();
  x.fillStyle = "#fff"; x.font = "700 30px -apple-system,system-ui,sans-serif"; x.textAlign = "center"; x.fillText("H", 32, 43);
  x.fillStyle = color; x.strokeStyle = "#111318"; x.lineWidth = 5; x.beginPath(); x.arc(48, 16, 14, 0, 7); x.fill(); x.stroke();
  link.type = "image/png"; link.href = c.toDataURL("image/png");
}

function spark(id, values) {
  const el = $(id);
  if (!values || values.length < 2) { el.innerHTML = ""; return; }
  const max = Math.max(100, ...values) || 100;
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * 100},${24 - (v / max) * 24}`).join(" ");
  el.innerHTML = `<polygon points="0,24 ${pts} 100,24"/><polyline points="${pts}"/>`;
}

function renderKpis(s) {
  const { ok, warn, down } = s.counts;
  $("k-svc").textContent = `${ok}/${ok + warn + down}`;
  $("k-svc-d").textContent = down ? `${down} en panne` : warn ? `${warn} à surveiller` : "tous en ligne";
  const h = s.host || {};
  if (h.cpu != null) {
    $("k-cpu").textContent = `${Math.round(h.cpu)} %`;
    $("k-cpu-d").textContent = `charge ${fmt.format(h.load1 ?? 0)} · 24 h ci-dessous`;
  }
  if (h.mem_total) {
    $("k-mem").textContent = `${Math.round((h.mem_used / h.mem_total) * 100)} %`;
    $("k-mem-d").textContent = `${size(h.mem_used)} / ${size(h.mem_total)}`;
  }
  spark("k-cpu-s", (s.spark || {}).cpu);
  spark("k-mem-s", (s.spark || {}).mem);
  const hdd = s.hdd;
  if (hdd && hdd.total) {
    const sd = (s.smart || []).find((d) => d.size > 3e12);
    $("k-data").textContent = size(hdd.used);
    $("k-data-d").textContent = `sur ${size(hdd.total)}` + (sd && sd.temp ? ` · ${sd.temp} °C · ${sd.health === "PASSED" ? "santé OK" : "santé à vérifier"}` : "") + (hdd.full_in ? ` · plein dans ${fullIn(hdd.full_in)}` : "");
    $("k-data-b").style.width = pct((hdd.used / hdd.total) * 100) + "%";
  }
}

function renderSummary(s) {
  const h = new Date().getHours();
  $("summary-card").hidden = !(s.summary && s.summary.length) || h >= 14;
  $("summary").innerHTML = (s.summary || []).map((l) => `<li>${esc(l)}</li>`).join("");
}

function tile(v, favs) {
  const up = (last.uptime || {})[v.id];
  return `<a class="svc ${v.status}" href="${esc(v.url || "#")}" target="_blank" rel="noopener" title="${esc(v.detail)}">
    <div class="ic c${Number(v.color) || 1}">${esc(v.icon)}</div>
    <div class="st">${LABEL[v.status] || ""}</div>
    ${v.update ? '<div class="up" title="Mise à jour disponible">MàJ</div>' : ""}
    <div><div class="n">${esc(v.name)}</div><div class="m">${esc(v.status === "ok" || v.status === "link" ? v.desc : v.detail)}</div>
    ${v.extra ? `<div class="x">${esc(v.extra)}</div>` : up && up.uptime != null ? `<div class="upt">${fmt.format(up.uptime)} % sur 7 j</div>` : ""}</div>
    <span class="fav ${favs.includes(v.id) ? "on" : ""}" data-fav="${esc(v.id)}" role="button" title="${favs.includes(v.id) ? "Retirer des favoris" : "Ajouter aux favoris"}" aria-label="Favori ${esc(v.name)}">★</span>
    ${v.container ? `<span class="more" data-svc="${esc(v.id)}" title="Détails, logs et actions" role="button" aria-label="Détails de ${esc(v.name)}">⋯</span>` : ""}
  </a>`;
}

function renderFavs(s) {
  const favs = getFavs();
  const items = favs.map((id) => allServices().find((v) => v.id === id)).filter(Boolean);
  $("fav-card").hidden = !items.length || !!$("q").value.trim();
  $("favs").innerHTML = items.map((v) => tile(v, favs)).join("");
}

function renderGroups(s) {
  const q = $("q").value.trim().toLowerCase();
  const favs = getFavs();
  let shown = 0;
  $("groups").innerHTML = s.groups.map((g) => {
    const items = g.services.filter((v) => !q || (v.name + " " + v.desc).toLowerCase().includes(q));
    shown += items.length;
    if (!items.length) return "";
    return `<div class="group"><div class="grp">${esc(g.name)}</div><div class="svcs">${items.map((v) => tile(v, favs)).join("")}</div></div>`;
  }).join("");
  $("noresult").hidden = shown > 0;
  $("fav-card").hidden = $("fav-card").hidden || !!q;
}

function renderAgenda(s) {
  const ev = s.calendar || [];
  const card = $("agenda-card");
  card.hidden = !(s.sources.calendar && s.sources.calendar.ok);
  if (card.hidden) return;
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const t0 = today.getTime() / 1000, t1 = t0 + 86400;
  const part = (from, to) => ev.filter((e) => e.at >= from && e.at < to);
  const rows = (list) => list.map((e) => `<div class="ag"><time>${e.allday ? "journée" : hm(e.at)}</time><span>${e.kind === "anniversaire" ? "🎂 " : ""}${esc(e.title)}${e.place ? ` <span class="muted">· ${esc(e.place)}</span>` : ""}</span></div>`).join("");
  const a = part(t0 - 86400, t1).filter((e) => e.at >= t0 || e.allday), b = part(t1, t1 + 86400);
  $("agenda").innerHTML = `<div class="agday">Aujourd’hui</div>${a.length ? rows(a) : '<p class="muted">Rien de prévu.</p>'}` +
    (b.length ? `<div class="agday">Demain</div>${rows(b)}` : "");
}

function renderBackups(s) {
  $("backups").innerHTML = s.backups.items.map((i) => {
    const cls = i.running ? "warn" : i.ok ? "ok" : "down";
    const when = i.running ? "en cours…" : i.at ? ago(i.at) : "aucune";
    return `<div class="item"><div class="k"><span class="pill ${cls}"></span><span>${esc(i.label)}</span></div>
      <div class="v">${esc(when)}${i.detail ? " · " + esc(i.detail) : ""}${i.next ? `<br><span class="muted">suivante ${inFuture(i.next)}</span>` : ""}</div></div>`;
  }).join("");
  const running = (s.backups.items.find((i) => i.key === "age") || {}).running;
  const btn = document.querySelector('[data-act="backup-now"]');
  btn.disabled = !!running;
  btn.textContent = running ? "Sauvegarde en cours…" : "Sauvegarder maintenant";
}

function renderDisks(s) {
  const rows = s.disks.map((d) => {
    if (!d.size) return `<div class="disk"><div class="row"><span>${esc(d.label)}</span><span class="na">indisponible</span></div></div>`;
    const p = (d.used / d.size) * 100;
    const g = d.growth_per_day > GB / 10 ? ` · +${size(d.growth_per_day)}/j` : "";
    return `<div class="disk ${p > 85 ? "hot" : ""}"><div class="row"><span>${esc(d.label)}</span><span>${size(d.used)} / ${size(d.size)}${g}</span></div><div class="bar"><i style="width:${pct(p)}%"></i></div></div>`;
  });
  if (s.hdd && s.hdd.total) {
    const p = (s.hdd.used / s.hdd.total) * 100;
    rows.push(`<div class="disk"><div class="row"><span>Disque 4 To (Proxmox)</span><span>${size(s.hdd.used)} / ${size(s.hdd.total)}</span></div><div class="bar"><i style="width:${pct(p)}%"></i></div></div>`);
  }
  $("disks").innerHTML = rows.join("");
  const full = s.hdd && s.hdd.full_in ? ` · disque 4 To plein dans ${fullIn(s.hdd.full_in)} au rythme actuel` : "";
  $("uptime").textContent = (s.host && s.host.uptime ? `Serveur-Linux allumé depuis ${duration(s.host.uptime)}` : "") + full;
}

function renderUpdates(s) {
  const u = s.updates || {};
  const svcs = allServices().filter((v) => v.update);
  const b = s.bulk;
  if (u.totalImages == null) { $("updates").innerHTML = '<p class="muted">Arcane injoignable.</p>'; return; }
  const doable = svcs.filter((v) => v.actions.includes("update"));
  let bulk = "";
  if (b && b.running) {
    bulk = `<p class="muted">Mise à jour groupée : ${b.done.length}/${b.total}${b.current ? ` · en cours : ${esc(b.current)}` : ""}</p><div class="progress"><i style="width:${(b.done.length / b.total) * 100}%"></i></div>`;
  } else if (b && b.ended && Date.now() / 1000 - b.ended < 3600) {
    bulk = `<p class="muted">Dernière mise à jour groupée : ${b.done.length}/${b.total} faite(s)${b.failed ? ` · <b>arrêtée sur ${esc(b.failed)}</b>` : ""}.</p>`;
  }
  if (b && b.running && b.auto) bulk = bulk.replace("Mise à jour groupée", "Mise à jour automatique");
  const auto = s.auto_update ? `<p class="muted">Automatiques chaque nuit à ${esc(s.auto_update.replace(":", " h "))}, une par une ; en cas d’échec, retour à la version d’avant.</p>` : "";
  $("updates").innerHTML = `<p class="muted">${u.imagesWithUpdates || 0} image(s) sur ${u.totalImages} ont une version plus récente.</p>` + auto + bulk +
    svcs.map((v) => `<div class="item"><div class="k"><a href="#/service/${esc(v.id)}">${esc(v.name)}</a></div><div class="v">
      <button class="btn small ghost" data-notes="${esc(v.id)}">Notes</button>
      ${v.actions.includes("update") ? `<button class="btn small" data-act="update" data-target="${esc(v.id)}" data-label="Mettre à jour ${esc(v.name)} ? Le service sera coupé quelques secondes. Tu pourras revenir à la version d’avant.">Mettre à jour</button>` : '<span class="muted">via SSH</span>'}</div></div>`).join("") +
    (doable.length > 1 && !(b && b.running) ? `<button class="btn" data-act="update-all" data-target="all" data-label="Mettre à jour ${doable.length} services, un par un ? Ça s’arrête au premier qui ne redémarre pas. Les services protégés (Authelia, NPM, AdGuard…) ne sont pas touchés.">Tout mettre à jour (${doable.length})</button>` : "") +
    `<p class="muted" style="margin-top:8px"><a href="https://arcane.homelab.lan" target="_blank" rel="noopener">Tout voir dans Arcane →</a></p>`;
}

function renderCarriere(s) {
  const c = s.carriere || {};
  const top = c.top || [];
  $("carriere").innerHTML = (c.total == null ? '<p class="muted">Career Radar injoignable.</p>' :
    `<p class="muted">${c.new_24h || 0} nouvelle(s) offre(s) en 24 h · ${c.total} actives` +
    `${c.relances_dues ? ` · <a href="https://carriere.homelab.lan/pipeline" target="_blank" rel="noopener">${c.relances_dues} relance(s) à faire</a>` : ""}` +
    `${(c.sources_en_panne || []).length ? ` · <a href="https://carriere.homelab.lan/sources" target="_blank" rel="noopener">⚠️ ${c.sources_en_panne.length} source(s) en panne</a>` : ""}.</p>` +
    (c.entretiens || []).map((e) => `<p class="muted">📅 Entretien ${esc(new Date(e.date_entretien).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" }))} — ${esc(e.entreprise_nom)}</p>`).join("") +
    top.map((o) => `<a class="offer" href="${esc(o.url || "https://carriere.homelab.lan")}" target="_blank" rel="noopener"><span class="score">${esc(o.score)}</span><b>${esc(o.titre)}</b><span>${esc(o.entreprise || "")}${o.ville ? " · " + esc(o.ville) : ""}${o.contrat ? " · " + esc(o.contrat) : ""}</span></a>`).join("")) +
    `<button class="btn ghost" data-act="carriere-scan" data-target="radar" data-label="Relancer le scan Career Radar maintenant ? Les nouvelles offres arriveront sur Discord." ${s.scan_running ? "disabled" : ""}>${s.scan_running ? "Scan en cours…" : "Relancer le scan"}</button>`;
}

function renderMaint(s) {
  const m = s.maintenance;
  $("maint").innerHTML = m
    ? `<p class="maint-on">Active jusqu’à ${hm(m.until)}.</p><p class="muted">Les alertes de pannes sont en pause ; les alertes de sécurité restent actives.</p>
       <button class="btn ghost" data-act="maintenance" data-target="off" data-label="Terminer le mode maintenance et réactiver toutes les alertes ?">Terminer</button>`
    : `<p class="muted">Avant de bricoler : met en pause les alertes de pannes (les alertes de sécurité restent actives).</p>
       <div class="btns"><button class="btn ghost" data-act="maintenance" data-target="1h" data-label="Mettre les alertes de pannes en pause pendant 1 h ?">1 heure</button>
       <button class="btn ghost" data-act="maintenance" data-target="3h" data-label="Mettre les alertes de pannes en pause pendant 3 h ?">3 heures</button></div>`;
}

function renderEvents(s) {
  const ev = s.events || [];
  $("events").innerHTML = ev.length ? ev.slice(0, 25).map((e) => `<li class="${esc(e.kind)}"><time>${hm(e.at)}</time><span>${esc(e.text)}</span></li>`).join("")
    : '<li class="muted">Rien à signaler.</li>';
}

// ------------------------------------------------------------------ vue service

const svcById = (id) => allServices().find((v) => v.id === id);
let logTimer = null, logLines = [];

function renderService(id) {
  const v = svcById(id);
  const el = $("view-service");
  if (!v) { el.innerHTML = '<a class="back" href="#/">← Accueil</a><p class="muted">Service inconnu.</p>'; return; }
  const acts = v.actions.filter((a) => a !== "logs");
  const up = (last.uptime || {})[v.id];
  const favs = getFavs();
  const rb = (last.rollback || {})[v.container];
  el.innerHTML = `<a class="back" href="#/">← Accueil</a>
    <div class="hero"><div class="ic c${Number(v.color) || 1}">${esc(v.icon)}</div>
      <div><h2>${esc(v.name)} <button class="iconbtn" data-fav="${esc(v.id)}" title="Favori" style="width:32px;height:32px;font-size:15px;color:${favs.includes(v.id) ? "#fcc419" : "var(--quiet)"}">★</button></h2>
      <p><span class="pill ${pillOf(v.status)}"></span> ${esc(v.detail)}</p></div></div>
    <div class="grid2">
      <section class="card"><h2>En bref</h2>
        <div class="item"><span>Conteneur</span><span class="v">${esc(v.container)}</span></div>
        <div class="item"><span>Processeur</span><span class="v">${v.cpu != null ? fmt.format(v.cpu) + " %" : "–"}</span></div>
        <div class="item"><span>Mémoire</span><span class="v">${v.mem != null ? size(v.mem) : "–"}</span></div>
        ${up ? `<div class="item"><span>Disponibilité (7 j, Uptime Kuma)</span><span class="v">${up.uptime != null ? fmt.format(up.uptime) + " %" : "–"}${up.ping ? ` · ${fmt.format(up.ping)} ms` : ""}</span></div>` : ""}
        <div class="item"><span>Mise à jour</span><span class="v">${v.update ? `disponible <button class="btn small ghost" data-notes="${esc(v.id)}">Notes de version</button>` : "à jour"}</span></div>
        ${rb ? `<div class="item"><span>Version précédente gardée</span><span class="v">${esc(rb.previous)} · remplacée ${ago(rb.since)}</span></div>` : ""}
        ${v.url ? `<div class="item"><span>Adresse</span><span class="v"><a href="${esc(v.url)}" target="_blank" rel="noopener">${esc(v.url.replace("https://", ""))}</a></span></div>` : ""}
        <h2 style="margin-top:18px">Actions</h2>
        ${v.protected ? '<p class="muted">Service protégé : aucune action depuis ici, pour ne jamais te couper l’accès. Passe par SSH si besoin.</p>'
          : acts.length ? `<div class="btns">${acts.map((a) => `<button class="btn ${a === "stop" || a === "rollback" ? "danger" : a === "update" ? "" : "ghost"}" data-act="${a}" data-target="${esc(v.id)}" data-label="${esc(ACT[a])} : ${esc(v.name)} ?${a === "rollback" ? " L’image d’avant la dernière mise à jour sera remise en service." : ""}">${ACT[a]}</button>`).join("")}</div>`
          : '<p class="muted">Aucune action disponible pour l’instant.</p>'}
      </section>
      <section class="card"><h2>Si ça ne marche pas</h2>${helpFor(v)}</section>
    </div>
    <section class="card" style="margin-top:16px"><h2>Logs</h2>
      <div class="logbar"><input type="search" id="log-q" placeholder="Chercher dans les logs…" aria-label="Chercher dans les logs">
        <label><input type="checkbox" id="log-err"> erreurs seulement</label>
        <label><input type="checkbox" id="log-live"> en direct</label>
        <button class="btn small ghost" id="logs-refresh">Rafraîchir</button></div>
      <div class="logs" id="logs">Chargement…</div></section>`;
  logLines = [];
  loadLogs(id, true);
  $("logs-refresh").onclick = () => loadLogs(id, true);
  $("log-q").oninput = drawLogs;
  $("log-err").onchange = drawLogs;
  $("log-live").onchange = (e) => {
    clearInterval(logTimer);
    if (e.target.checked) logTimer = setInterval(() => loadLogs(id, false), 3000);
  };
}

function helpFor(v) {
  const generic = [
    "Regarde les logs ci-dessous (coche « erreurs seulement ») : la dernière erreur dit souvent tout.",
    "Essaie « Redémarrer ». Si le service retombe aussitôt, ne relance pas en boucle : lis l’erreur d’abord.",
    "Le problème est apparu juste après une mise à jour ? Utilise « Revenir à la version d’avant ».",
    "Vérifie la mémoire et les disques sur l’accueil : un disque plein casse souvent les bases de données.",
    `Toujours en panne ? Ouvre Arcane, ou connecte-toi en SSH (ethan@10.0.0.74) et lance « docker logs --tail 100 ${v.container} ».`,
  ];
  return `<ol class="help">${(v.help || []).concat(generic).map((h) => `<li>${esc(h)}</li>`).join("")}</ol>`;
}

const ERR_RE = /\b(error|err|fatal|panic|exception|critical|crit|failed|failure)\b|level=(error|fatal)|"level":"(error|fatal)"/i;
const WRN_RE = /\b(warn|warning)\b|level=warn/i;

async function loadLogs(id, reset) {
  const box = $("logs");
  if (!box) { clearInterval(logTimer); return; }
  try {
    const r = await fetch(`/api/logs/${encodeURIComponent(id)}`, { cache: "no-store" });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || r.status);
    const stick = reset || box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
    logLines = data.lines;
    drawLogs();
    if (stick) box.scrollTop = box.scrollHeight;
  } catch (e) { box.textContent = "Logs indisponibles : " + e.message; }
}

function drawLogs() {
  const box = $("logs");
  if (!box) return;
  const q = ($("log-q").value || "").toLowerCase();
  const errOnly = $("log-err").checked;
  const rows = logLines.filter((l) => (!q || l.line.toLowerCase().includes(q)) && (!errOnly || ERR_RE.test(l.line)));
  box.innerHTML = rows.length ? rows.map((l) => {
    const cls = ERR_RE.test(l.line) ? "err" : WRN_RE.test(l.line) ? "wrn" : "";
    return `<span class="t">${hm(l.at)}</span> <span class="${cls}">${esc(l.line)}</span>`;
  }).join("\n") : (logLines.length ? "Aucune ligne ne correspond." : "Aucune ligne de log sur les 6 dernières heures.");
}

async function showNotes(id) {
  const v = svcById(id);
  const d = $("notes");
  $("notes-title").textContent = `Notes de version : ${v ? v.name : id}`;
  $("notes-body").textContent = "Chargement…";
  $("notes-link").hidden = true;
  d.showModal();
  try {
    const r = await fetch(`/api/releasenotes/${encodeURIComponent(id)}`);
    const n = await r.json();
    if (!r.ok) throw new Error(n.detail || r.status);
    $("notes-title").textContent = `${v ? v.name : id} ${n.version || n.title || ""}`.trim();
    $("notes-body").textContent = (n.published ? `Publiée le ${new Date(n.published).toLocaleDateString("fr-FR")}\n\n` : "") +
      (n.body || (n.status === "unsupported" || !n.body ? "Pas de notes de version pour cette image (mise à jour du même tag, souvent des correctifs de sécurité)." : ""));
    if (n.url) { $("notes-link").href = n.url; $("notes-link").hidden = false; }
  } catch (e) { $("notes-body").textContent = "Notes indisponibles : " + e.message; }
}

// ------------------------------------------------------------------ machines

function renderMachines() {
  const p = last.proxmox || {};
  const el = $("view-machines");
  if (!p.guests) { el.innerHTML = '<section class="card"><p class="muted">Proxmox injoignable pour le moment.</p></section>'; return; }
  const mem = p.mem || {};
  const vz = last.backups.items.find((i) => i.key === "vzdump") || {};
  const smart = last.smart || [];
  const net = last.network || {};
  const netSrc = last.sources.opnsense || {};
  el.innerHTML = `<div class="grid2">
    <section class="card"><h2>Hôte Proxmox (${esc(p.node)})</h2>
      <div class="item"><span>Processeur</span><span class="v">${fmt.format((p.cpu || 0) * 100)} %</span></div>
      <div class="item"><span>Mémoire</span><span class="v">${size(mem.used)} / ${size(mem.total)}</span></div>
      <div class="item"><span>Allumé depuis</span><span class="v">${duration(p.uptime)}</span></div>
      <div class="item"><span>Dernière sauvegarde des VMs</span><span class="v">${vz.at ? ago(vz.at) + " · " + esc(vz.detail) : "aucune"}</span></div>
      ${last.hdd && last.hdd.total ? `<div class="item"><span>Disque 4 To</span><span class="v">${size(last.hdd.used)} / ${size(last.hdd.total)}${last.hdd.full_in ? " · plein dans " + fullIn(last.hdd.full_in) : ""}</span></div>` : ""}
      <h2 style="margin-top:18px">Santé des disques</h2>
      ${smart.length ? `<div class="tw"><table class="t"><thead><tr><th>Disque</th><th class="r">Temp.</th><th class="r hm">Heures</th><th class="r">État</th></tr></thead><tbody>
        ${smart.map((d) => `<tr><td>${esc(d.model)}<br><span class="muted">${size(d.size)} · ${esc(d.dev)}</span></td><td class="r">${d.temp != null ? d.temp + " °C" : "–"}</td>
          <td class="r hm">${d.hours != null ? fmt.format(d.hours) : "–"}</td>
          <td class="r"><span class="chip ${d.status}">${d.status === "ok" ? "bonne santé" : d.status === "warn" ? "chaud" : "à surveiller"}</span>${(d.realloc || d.pending || d.uncorrectable) ? `<br><span class="muted">${d.realloc || 0} réalloués · ${d.pending || 0} en attente</span>` : ""}</td></tr>`).join("")}
      </tbody></table></div>` : '<p class="muted">Lecture SMART en attente (toutes les heures).</p>'}
      <p class="muted" style="margin-top:10px">Pas de bouton d’arrêt ni de suppression ici, volontairement.</p>
    </section>
    <div class="main">
    <section class="card"><h2>Machines</h2><div class="tw"><table class="t"><thead><tr><th>Machine</th><th class="r hm">CPU</th><th class="r">Mémoire</th><th class="r">Snapshots</th><th></th></tr></thead><tbody>
      ${p.guests.map((g) => `<tr><td><span class="pill ${g.status === "running" ? "ok" : ""}"></span> ${esc(g.name)} <span class="muted">(${g.vmid})</span></td>
        <td class="r hm">${g.status === "running" ? fmt.format((g.cpu || 0) * 100) + " %" : "arrêtée"}</td>
        <td class="r">${g.status === "running" ? size(g.mem) + " / " + size(g.maxmem) : size(g.maxmem)}</td>
        <td class="r" title="${esc(g.snapshots.map((x) => x.name).join(", "))}">${g.snapshots.length}${g.snapshots.length ? "<br><span class='muted'>" + esc(ago(Math.max(...g.snapshots.map((x) => x.at || 0)))) + "</span>" : ""}</td>
        <td class="r"><button class="btn small ghost" data-act="snapshot" data-target="${g.vmid}" data-label="Prendre un snapshot de ${esc(g.name)} (${g.vmid}) maintenant ? Utile avant une grosse modification.">Snapshot</button></td></tr>`).join("")}
    </tbody></table></div></section>
    <section class="card"><h2>Réseau (OPNsense)</h2>${renderNetwork(net, netSrc)}</section>
    </div></div>`;
}

function renderNetwork(net, src) {
  if (!src.ok) {
    return src.error === "non configuré"
      ? '<p class="muted">À activer : il faut une clé d’API OPNsense en lecture seule (voir le message de Claude dans le fil).</p>'
      : '<p class="muted">OPNsense injoignable pour le moment.</p>';
  }
  const w = net.wan;
  const peers = net.peers || [];
  return (w ? `<div class="item"><span>Internet (${esc(w.label)})</span><span class="v">↓ ${rate(w.rx)} · ↑ ${rate(w.tx)}</span></div>` : '<p class="muted">Débit : mesure en cours (1 min).</p>') +
    (net.gateways || []).map((g) => `<div class="item"><div class="k"><span class="pill ${/online|en ligne/i.test(g.status) ? "ok" : "down"}"></span>${esc(g.name)}</div><span class="v">${esc(g.status)}${g.delay ? " · " + esc(g.delay) : ""}${g.loss ? " · perte " + esc(g.loss) : ""}</span></div>`).join("") +
    `<h2 style="margin-top:14px">VPN WireGuard</h2>` +
    (peers.length ? peers.map((p) => `<div class="item"><div class="k"><span class="pill ${p.online ? "ok" : ""}"></span>${esc(p.name)}</div><span class="v">${p.online ? "connecté" : p.handshake ? "vu " + ago(p.handshake) : "jamais connecté"}</span></div>`).join("") : '<p class="muted">Aucun appareil configuré.</p>');
}

// ------------------------------------------------------------------ sécurité

function renderSecurity() {
  const s = last.security || {};
  const f = s.fail2ban || {};
  const ag = last.adguard || {};
  const certs = (last.certs || []).map((c) => {
    const days = c.expires ? Math.round((c.expires - Date.now() / 1000) / 86400) : null;
    return `<div class="item"><div class="k"><span class="pill ${days == null ? "" : days < 15 ? "down" : days < 30 ? "warn" : "ok"}"></span>${esc(c.label)}</div><div class="v">${days == null ? "illisible" : `expire dans ${days} j`}</div></div>`;
  }).join("");
  const list = (rows, fn, empty) => (rows && rows.length ? rows.map(fn).join("") : `<p class="muted">${empty}</p>`);
  const ctry = s.countries || [];
  const maxC = Math.max(1, ...ctry.map((c) => c.n));
  $("view-securite").innerHTML = `<div class="grid2">
    <div class="main">
    <section class="card"><h2>En bref (24 h)</h2>
      <div class="item"><span>IP bannies par Fail2ban</span><span class="v">${(s.bans || []).length} · ${f.banned ?? "?"} bannie(s) en ce moment</span></div>
      <div class="item"><span>Échecs de connexion SSH</span><span class="v">${s.ssh_failures ?? "?"}</span></div>
      <div class="item"><span>Échecs de connexion Authelia</span><span class="v">${(s.authelia_failures || []).length}</span></div>
      <h2 style="margin-top:18px">Certificats</h2>${certs || '<p class="muted">Vérifiés une fois par heure.</p>'}
      <p class="muted" style="margin-top:10px"><a href="https://grafana.homelab.lan/d/homelab-logs-security" target="_blank" rel="noopener">Tableau Grafana détaillé →</a></p>
    </section>
    <section class="card"><h2>Pays d’origine des IP bannies ou en échec</h2>
      ${ctry.length ? ctry.slice(0, 12).map((c) => `<div class="ctry"><span class="flag">${flag(c.cc)}</span><span style="width:46px">${c.cc === "LAN" ? "réseau local" : esc(c.cc)}</span><div class="bar"><i style="width:${(c.n / maxC) * 100}%"></i></div><span class="muted">${c.n}</span></div>`).join("")
        : '<p class="muted">Aucune IP bannie ni échec de connexion sur 24 h.</p>'}
      <p class="muted" style="margin-top:8px;font-size:11.5px">Localisation hors ligne : base DB-IP Lite (CC BY 4.0).</p>
    </section>
    <section class="card"><h2>AdGuard aujourd’hui</h2>
      ${ag.total != null ? `<div class="item"><span>Requêtes DNS</span><span class="v">${fmt.format(ag.total)}</span></div>
        <div class="item"><span>Bloquées</span><span class="v">${fmt.format(ag.blocked)} (${ag.total ? fmt.format((ag.blocked / ag.total) * 100) : 0} %)</span></div>
        <h2 style="margin-top:14px">Domaines les plus bloqués</h2>
        ${list(ag.top_blocked, ([d, n]) => `<div class="item"><span>${esc(d)}</span><span class="v">${n}</span></div>`, "Rien de bloqué pour l’instant.")}`
        : '<p class="muted">Compteurs AdGuard indisponibles.</p>'}
    </section>
    </div>
    <section class="card"><h2>Connexions SSH réussies</h2>
      ${list(s.ssh_logins, (l) => `<div class="item"><span>${esc(l.user)} depuis ${esc(l.ip)}${l.n > 1 ? ` <span class="muted">· ${l.n} sessions</span>` : ""}</span><span class="v">dernière ${dt(l.at)}</span></div>`, "Aucune sur 24 h.")}
      <h2 style="margin-top:18px">Bannissements</h2>
      ${list(s.bans, (b) => `<div class="item"><span>${esc(b.ip || "?")}</span><span class="v">${dt(b.at)}</span></div>`, "Aucun sur 24 h.")}
      <h2 style="margin-top:18px">Échecs Authelia</h2>
      ${list(s.authelia_failures, (b) => `<div class="item"><span>${esc(b.ip || "IP inconnue")}</span><span class="v">${dt(b.at)}</span></div>`, "Aucun sur 24 h.")}
    </section></div>`;
}

async function renderJournal() {
  const el = $("view-journal");
  try {
    const rows = await (await fetch("/api/journal", { cache: "no-store" })).json();
    el.innerHTML = `<section class="card"><h2>Journal des actions</h2>${rows.length ? `<div class="tw"><table class="t"><thead><tr><th>Quand</th><th>Action</th><th>Résultat</th><th class="hm">Par</th></tr></thead><tbody>
      ${rows.map((r) => `<tr><td>${dt(r.at)}</td><td>${esc(r.label)} ${esc(r.target)}</td><td><span class="pill ${r.ok ? "ok" : "down"}"></span> ${esc(r.result)}</td><td class="muted hm">${esc(r.user)}</td></tr>`).join("")}
      </tbody></table></div>` : '<p class="muted">Aucune action pour l’instant. Chaque bouton utilisé ici sera noté.</p>'}</section>`;
  } catch { el.innerHTML = '<p class="muted">Journal indisponible.</p>'; }
}

// ------------------------------------------------------------------ navigation, actions

function currentView() { return location.hash.replace(/^#\/?/, "").split("/"); }

function route() {
  const [view, arg] = currentView();
  const name = { machines: "machines", securite: "securite", journal: "journal", service: "service" }[view] || "home";
  document.querySelectorAll(".view").forEach((v) => (v.hidden = v.id !== "view-" + name));
  document.querySelectorAll(".tabs a").forEach((a) => a.classList.toggle("on", a.dataset.v === name));
  if (name !== "service") clearInterval(logTimer);
  if (!last) return;
  if (name === "service") renderService(decodeURIComponent(arg || ""));
  if (name === "machines") renderMachines();
  if (name === "securite") renderSecurity();
  if (name === "journal") renderJournal();
  window.scrollTo(0, 0);
}

function toast(msg, ko) {
  const t = $("toast");
  t.textContent = msg; t.className = "on" + (ko ? " ko" : "");
  clearTimeout(toast.h); toast.h = setTimeout(() => (t.className = ""), 4500);
}

function confirmDialog(text, danger) {
  return new Promise((resolve) => {
    const d = $("confirm");
    $("confirm-text").textContent = text;
    $("confirm-yes").className = "btn " + (danger ? "danger" : "");
    d.returnValue = "";
    d.onclose = () => resolve(d.returnValue === "yes");
    d.showModal();
  });
}

async function runAction(btn) {
  const { act, target, label } = btn.dataset;
  if (!(await confirmDialog(label, ["stop", "update", "update-all", "rollback"].includes(act)))) return;
  btn.disabled = true;
  const old = btn.textContent; btn.textContent = "En cours…";
  try {
    const r = await fetch("/api/actions", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: act, target, confirm: true }) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || data.message || r.status);
    toast("C’est fait : " + data.message);
  } catch (e) { toast("Échec : " + e.message, true); }
  btn.disabled = false; btn.textContent = old;
  if (!stream) setTimeout(load, 1500);
}

document.addEventListener("click", (e) => {
  const fav = e.target.closest("[data-fav]");
  if (fav) { e.preventDefault(); toggleFav(fav.dataset.fav); return; }
  const more = e.target.closest(".more");
  if (more) { e.preventDefault(); location.hash = "#/service/" + more.dataset.svc; return; }
  const notes = e.target.closest("[data-notes]");
  if (notes) { e.preventDefault(); showNotes(notes.dataset.notes); return; }
  const btn = e.target.closest("button[data-act]");
  if (btn) { e.preventDefault(); runAction(btn); }
});

function renderFresh() {
  if (!last) return;
  $("fresh").textContent = stream ? "en direct" : `mis à jour ${ago(last.updated)}`;
  const names = { docker: "Docker", metrics: "Prometheus", proxmox: "Proxmox", arcane: "Arcane", loki: "Loki", host: "Tâches serveur",
    opnsense: "OPNsense", calendar: "Agenda", smart: "SMART" };
  $("sources").textContent = Object.entries(last.sources)
    .filter(([k]) => names[k])
    .map(([k, v]) => `${names[k]} : ${v.ok ? "OK" : v.error === "non configuré" ? "à configurer" : "injoignable"}`).join(" · ");
}

function apply(data) {
  last = data;
  renderBanner(last); renderKpis(last); renderSummary(last); renderFavs(last); renderGroups(last); renderAgenda(last);
  renderBackups(last); renderDisks(last); renderUpdates(last); renderCarriere(last); renderMaint(last); renderEvents(last); renderFresh();
  const v = currentView()[0];
  if (v === "machines") renderMachines();
  if (v === "securite") renderSecurity();
}

function offline() {
  $("banner").className = "banner unknown";
  $("banner-title").textContent = "Serveur injoignable";
  $("banner-sub").textContent = "Le VPN est-il actif ? Nouvel essai automatique.";
}

async function load() {
  try {
    const r = await fetch("/api/state", { cache: "no-store" });
    if (!r.ok) throw new Error(r.status);
    apply(await r.json());
  } catch { offline(); }
}

// Temps réel : le serveur pousse l'état dès qu'il change. Repli sur la lecture périodique si le flux tombe.
let stream = null;
function connect() {
  if (!window.EventSource) return;
  stream = new EventSource("/api/stream");
  stream.onmessage = (e) => { try { apply(JSON.parse(e.data)); } catch {} };
  stream.onerror = () => { stream.close(); stream = null; renderFresh(); setTimeout(connect, 10000); };
}

// ------------------------------------------------------------------ thème, raccourcis, démarrage

const THEMES = ["auto", "light", "dark"];
const THEME_LABEL = { auto: "automatique", light: "clair", dark: "sombre" };
function applyTheme() {
  const t = localStorage.getItem("theme") || "auto";
  const dark = t === "dark" || (t === "auto" && !matchMedia("(prefers-color-scheme: light)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  document.querySelector('meta[name="theme-color"]').content = dark ? "#111318" : "#f3f4f8";
  $("theme").title = "Thème : " + THEME_LABEL[t];
  $("theme").textContent = t === "auto" ? "◐" : t === "light" ? "☀" : "☾";
}
function cycleTheme() {
  const t = localStorage.getItem("theme") || "auto";
  const n = THEMES[(THEMES.indexOf(t) + 1) % 3];
  localStorage.setItem("theme", n); applyTheme(); toast("Thème : " + THEME_LABEL[n]);
}
$("theme").onclick = cycleTheme;
matchMedia("(prefers-color-scheme: light)").addEventListener("change", applyTheme);
applyTheme();

const today = new Date().toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" });
$("today").textContent = today.charAt(0).toUpperCase() + today.slice(1);
$("q").addEventListener("input", () => { if (currentView()[0]) location.hash = "#/"; last && (renderFavs(last), renderGroups(last)); });
document.addEventListener("keydown", (e) => {
  const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName) || document.querySelector("dialog[open]");
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); $("q").focus(); $("q").select(); return; }
  if (e.key === "Escape" && document.activeElement === $("q")) { $("q").value = ""; last && (renderFavs(last), renderGroups(last)); $("q").blur(); return; }
  if (e.key === "Enter" && document.activeElement === $("q")) { const a = document.querySelector("#groups a.svc"); if (a) window.open(a.href, "_blank"); return; }
  if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
  const k = e.key.toLowerCase();
  const go = { a: "#/", m: "#/machines", s: "#/securite", j: "#/journal" }[k];
  if (go) { location.hash = go; e.preventDefault(); }
  else if (k === "/") { e.preventDefault(); $("q").focus(); }
  else if (k === "r") { load(); toast("Rafraîchi"); }
  else if (k === "t") cycleTheme();
});
document.addEventListener("visibilitychange", () => { if (!document.hidden && !stream) load(); });
window.addEventListener("hashchange", route);
load().then(route);
connect();
setInterval(() => { if (!stream) load(); }, 15000);
setInterval(renderFresh, 1000);
