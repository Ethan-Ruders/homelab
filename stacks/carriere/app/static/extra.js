/* Career Radar v2 — pipeline, sources, statistiques, réglages, lettres, carte, raccourcis. */
(() => {
  "use strict";

  const CR = {
    settings: null,
    pipelineCache: [],
    extraOffers: new Map(),
    extraCompanies: new Map(),
    selectedRow: -1,
    map: null,
  };
  window.CR = CR;

  const $ = (id) => document.getElementById(id);
  const fmtDate = (s) => (s ? String(s).slice(0, 10).split("-").reverse().join("/") : "");
  const fmtDateTime = (s) => {
    if (!s) return "";
    const d = new Date(s);
    return d.toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" });
  };
  const toLocalInput = (s) => {
    if (!s) return "";
    const d = new Date(s);
    const off = d.getTimezoneOffset() * 60000;
    return new Date(d.getTime() - off).toISOString().slice(0, 16);
  };

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      showToast("Copié dans le presse-papiers");
    } catch (e) {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      showToast("Copié");
    }
  }
  CR.copyText = copyText;

  CR.findExtraOffer = (id) => CR.pipelineCache.find((x) => x.id === id) || CR.extraOffers.get(id) || null;
  CR.findExtraCompany = (id) => CR.extraCompanies.get(id) || null;

  // ------------------------------------------------------------------ score feedback
  CR.feedbackButtons = (o) => {
    if (o.score_ia === null || o.score_ia === undefined) return "";
    const up = o.score_feedback === 1 ? "fb-on" : "";
    const down = o.score_feedback === -1 ? "fb-on" : "";
    const tip = o.raison_score ? ` title="${esc(o.raison_score)}"` : "";
    return `<div class="fb-row"${tip}>
      <button class="fb-btn ${up}" title="Score trop bas : cette offre m'intéresse" onclick="CR.feedback(${o.id}, ${o.score_feedback === 1 ? "null" : 1})">&#128077;</button>
      <button class="fb-btn ${down}" title="Score trop haut : pas pour moi" onclick="CR.feedback(${o.id}, ${o.score_feedback === -1 ? "null" : -1})">&#128078;</button>
    </div>`;
  };

  CR.feedback = async (id, vote) => {
    let note = null;
    if (vote !== null) {
      note = prompt(vote === 1 ? "Pourquoi cette offre mérite mieux ? (facultatif, aide Gemini)" : "Pourquoi ce n'est pas pour toi ? (facultatif, aide Gemini)") || null;
    }
    await api(`/api/offres/${id}/feedback`, { method: "POST", body: JSON.stringify({ vote, note }) });
    showToast(vote === null ? "Avis retiré" : "Merci ! Pris en compte au prochain scoring");
    await Promise.all([loadOffres(), loadSelection()]);
  };

  // ------------------------------------------------------------------ relance
  CR.openRelance = async (id) => {
    const r = await api(`/api/offres/${id}/relance`);
    const o = findOfferById(id) || {};
    const mail = (String(o.contact_info || "").match(/[\w.+-]+@[\w-]+\.[\w.-]+/) || [])[0];
    $("drawer-content").innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <h2>Relance — ${esc(o.entreprise_nom || "")}</h2>
        <button class="btn" onclick="closeDrawer()">Fermer</button>
      </div>
      <div class="muted">Modèle modifiable dans Réglages. Après envoi, passe l'offre en « Relancée » (date remplie automatiquement).</div>
      <div class="field"><textarea id="relance-text" style="min-height:320px;">${esc(r.texte)}</textarea></div>
      <div class="row-actions" style="margin-top:10px;">
        <button class="btn btn-primary" onclick="CR.copyText(document.getElementById('relance-text').value)">Copier</button>
        ${mail ? `<a class="btn" href="mailto:${esc(mail)}?subject=${encodeURIComponent("Suivi de ma candidature — " + (o.titre || ""))}">Ouvrir dans Mail</a>` : ""}
        <button class="btn btn-success" onclick="CR.markRelancee(${id})">Marquer « Relancée »</button>
      </div>`;
    $("drawer-bg").classList.add("open");
  };

  CR.markRelancee = async (id) => {
    await api(`/api/offres/${id}`, { method: "PATCH", body: JSON.stringify({ statut: "Relancée" }) });
    closeDrawer();
    showToast("Relance enregistrée");
    await Promise.all([loadStats(), loadSelection(), CR.loadPipeline(true)]);
  };

  // ------------------------------------------------------------------ lettres
  function lettresBlock(kind, id) {
    return `
      <div class="card section-card" id="lettres-box">
        <h3>&#9993;&#65039; Lettre de motivation</h3>
        <div class="muted">3 paragraphes : motivation, compétences, qualités — d'après ton CV et tes lettres (Réglages → Profil).</div>
        <div class="field"><input id="lettre-consigne" placeholder="Consigne facultative (ex. insister sur la cyber défense, mentionner Lannion)" /></div>
        <div class="row-actions" style="margin-top:8px;">
          <button class="btn btn-primary" id="btn-gen-lettre" onclick="CR.generateLettre('${kind}', ${id})">Générer une lettre</button>
        </div>
        <div id="lettres-list" style="margin-top:10px;"></div>
      </div>`;
  }

  CR.loadLettres = async (kind, id) => {
    const q = kind === "offre" ? `offre_id=${id}` : `entreprise_id=${id}`;
    const list = await api(`/api/lettres?${q}`);
    const box = $("lettres-list");
    if (!box) return;
    box.innerHTML = list.length
      ? list.map((l) => `
        <div class="lettre-item">
          <div class="muted">Lettre #${l.id} · ${fmtDateTime(l.updated_at)} · ${esc(l.modele || "manuelle")}</div>
          <textarea id="lettre-${l.id}" class="lettre-text">${esc(l.contenu)}</textarea>
          <div class="row-actions">
            <button class="btn" onclick="CR.saveLettre(${l.id})">Enregistrer</button>
            <button class="btn" onclick="CR.copyText(document.getElementById('lettre-${l.id}').value)">Copier</button>
            <a class="btn" href="/lettres/${l.id}/imprimer" target="_blank" rel="noopener">PDF / Imprimer</a>
            <button class="btn" onclick="CR.deleteLettre(${l.id}, '${kind}', ${id})">Supprimer</button>
          </div>
        </div>`).join("")
      : `<div class="muted">Aucune lettre pour l'instant.</div>`;
  };

  CR.generateLettre = async (kind, id) => {
    const btn = $("btn-gen-lettre");
    btn.disabled = true;
    btn.textContent = "Rédaction en cours (≈ 20 s)…";
    try {
      const consigne = ($("lettre-consigne") || {}).value || null;
      const url = kind === "offre" ? `/api/offres/${id}/lettre` : `/api/entreprises/${id}/lettre`;
      await api(url, { method: "POST", body: JSON.stringify({ consigne }) });
      showToast("Lettre générée — relis-la et ajuste avant envoi");
      await CR.loadLettres(kind, id);
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Générer une lettre";
    }
  };

  CR.saveLettre = async (lid) => {
    await api(`/api/lettres/${lid}`, { method: "PUT", body: JSON.stringify({ contenu: $(`lettre-${lid}`).value }) });
    showToast("Lettre enregistrée");
  };

  CR.deleteLettre = async (lid, kind, id) => {
    if (!confirm("Supprimer cette lettre ?")) return;
    await api(`/api/lettres/${lid}`, { method: "DELETE" });
    await CR.loadLettres(kind, id);
  };

  // ------------------------------------------------------------------ drawers
  CR.extendOfferDrawer = (o) => {
    const drawer = $("drawer-content");
    const saveBtn = [...drawer.querySelectorAll("button")].find((b) => (b.getAttribute("onclick") || "").startsWith("saveOfferDrawer"));
    const statusField = $("d-o-statut")?.closest(".field");
    // Entretien (avant le bouton Enregistrer)
    if (saveBtn) {
      const f = document.createElement("div");
      f.className = "field";
      f.innerHTML = `<label>Date et heure d'entretien (ajoutée à l'agenda)</label><input type="datetime-local" id="d-o-entretien" value="${esc(toLocalInput(o.date_entretien))}" />`;
      saveBtn.parentElement.before(f);
    }
    const extra = document.createElement("div");
    const alts = (o.urls_alternatives || []).map((a) => `<a href="${safeUrl(a.url)}" target="_blank" rel="noopener noreferrer">${esc(a.source)} ↗</a>`).join(" · ");
    const canRelance = ["Postulée", "Relancée", "En attente"].includes(o.statut);
    extra.innerHTML = `
      ${o.raison_score ? `<div class="reason-pill" style="margin-top:10px;">Pourquoi ${esc(o.score_ia)}/100 : ${esc(o.raison_score)}</div>` : ""}
      ${alts ? `<div class="muted" style="margin-top:6px;">Aussi publiée sur : ${alts}</div>` : ""}
      <div class="row-actions" style="margin-top:10px;">
        ${CR.feedbackButtons(o)}
        ${canRelance ? `<button class="btn" onclick="CR.openRelance(${o.id})">&#128236; Texte de relance</button>` : ""}
        ${o.entreprise_id ? `<button class="btn" onclick="CR.openCompanyById(${o.entreprise_id})">&#127970; Fiche entreprise</button>` : ""}
      </div>
      ${lettresBlock("offre", o.id)}`;
    if (statusField) statusField.before(extra);
    else drawer.appendChild(extra);
    CR.loadLettres("offre", o.id).catch((e) => showToast(e.message));
  };

  CR.openCompanyById = async (cid) => {
    const fiche = await api(`/api/entreprises/${cid}/fiche`);
    CR.extraCompanies.set(cid, fiche.entreprise);
    openCompanyDrawer(cid);
  };

  CR.extendCompanyDrawer = async (e) => {
    const drawer = $("drawer-content");
    const saveBtn = [...drawer.querySelectorAll("button")].find((b) => (b.getAttribute("onclick") || "").startsWith("saveCompanyDrawer"));
    if (saveBtn) {
      const f = document.createElement("div");
      f.className = "field";
      f.innerHTML = `<label>Date et heure d'entretien (ajoutée à l'agenda)</label><input type="datetime-local" id="d-e-entretien" value="${esc(toLocalInput(e.date_entretien))}" />`;
      saveBtn.parentElement.before(f);
    }
    const box = document.createElement("div");
    box.innerHTML = `<div class="card section-card" id="fiche-box"><h3>&#127970; Fiche</h3><div class="muted">Chargement…</div></div>${lettresBlock("entreprise", e.id)}`;
    drawer.appendChild(box);
    CR.loadLettres("entreprise", e.id).catch((err) => showToast(err.message));
    try {
      const f = await api(`/api/entreprises/${e.id}/fiche`);
      f.offres.forEach((o) => CR.extraOffers.set(o.id, o));
      const L = f.liens;
      $("fiche-box").innerHTML = `
        <h3>&#127970; Fiche</h3>
        <div class="row-actions">
          <a href="${safeUrl(L.linkedin)}" target="_blank" rel="noopener noreferrer">LinkedIn ↗</a>
          <a href="${safeUrl(L.linkedin_personnes)}" target="_blank" rel="noopener noreferrer">Recruteurs ↗</a>
          <a href="${safeUrl(L.glassdoor)}" target="_blank" rel="noopener noreferrer">Glassdoor ↗</a>
          <a href="${safeUrl(L.societe)}" target="_blank" rel="noopener noreferrer">Societe.com ↗</a>
          <a href="${safeUrl(L.google_actus)}" target="_blank" rel="noopener noreferrer">Actualités ↗</a>
        </div>
        <div style="margin-top:10px;"><strong>Offres (passées et actuelles) : ${f.offres.length}</strong></div>
        ${f.offres.map((o) => `
          <div class="mini-row">
            ${scoreBadge(o.score_ia)} <span class="badge ${o.type_contrat === "stage" ? "b-stage" : "b-alt"}">${esc(o.type_contrat)}</span>
            <a href="${safeUrl(o.url_directe)}" target="_blank" rel="noopener noreferrer">${esc(o.titre)}</a>
            <span class="muted">· ${esc(o.statut)} · ${fmtDate(o.date_publication || o.created_at)}${o.date_candidature ? " · candidature " + fmtDate(o.date_candidature) : ""}</span>
          </div>`).join("") || `<div class="muted">Aucune offre collectée pour cette entreprise.</div>`}`;
    } catch (err) {
      $("fiche-box").innerHTML = `<div class="muted">${esc(err.message)}</div>`;
    }
  };

  // ------------------------------------------------------------------ pipeline (kanban)
  const PIPE_COLS = [
    { key: "_sel", label: "★ Sélection à étudier", statut: "À voir" },
    { key: "À postuler", label: "À postuler" },
    { key: "Postulée", label: "Postulée" },
    { key: "Relancée", label: "Relancée" },
    { key: "En attente", label: "En attente" },
    { key: "Entretien", label: "Entretien" },
    { key: "Accepté", label: "Accepté", closed: true },
    { key: "Refusée", label: "Refusée", closed: true },
  ];

  CR.loadPipeline = async (silent) => {
    const contrat = $("f-pipe-contrat").value;
    const q = $("f-pipe-q").value.trim();
    const p = new URLSearchParams({ light: "true", statuts: "À postuler,Postulée,Relancée,En attente,Entretien,Accepté,Refusée" });
    const p2 = new URLSearchParams({ light: "true", statut: "À voir", starred: "true" });
    if (contrat) { p.set("type_contrat", contrat); p2.set("type_contrat", contrat); }
    if (q) { p.set("q", q); p2.set("q", q); }
    const [main, sel] = await Promise.all([api(`/api/offres?${p}`), api(`/api/offres?${p2}`)]);
    CR.pipelineCache = [...main, ...sel];
    const showClosed = $("f-pipe-closed").checked;
    const delai = (CR.settings && CR.settings.relance_delai_jours) || 10;
    const today = new Date().toISOString().slice(0, 10);
    const relanceDue = (o) => {
      if (!["Postulée", "Relancée", "En attente"].includes(o.statut) || !o.date_candidature) return false;
      const base = new Date(o.date_relance || o.date_candidature);
      base.setDate(base.getDate() + delai);
      return base.toISOString().slice(0, 10) <= today;
    };
    const active = main.filter((o) => !["Accepté", "Refusée"].includes(o.statut)).length;
    $("tab-count-pipe").textContent = active;
    $("pipeline-board").innerHTML = PIPE_COLS.filter((c) => showClosed || !c.closed).map((c) => {
      const items = c.key === "_sel" ? sel : main.filter((o) => o.statut === c.key);
      return `
        <div class="kcol" data-statut="${esc(c.statut || c.key)}" ondragover="event.preventDefault(); this.classList.add('drop');" ondragleave="this.classList.remove('drop')" ondrop="CR.dropCard(event, this)">
          <div class="kcol-head">${esc(c.label)} <span class="badge b-zone">${items.length}</span></div>
          ${items.map((o) => `
            <div class="kcard ${relanceDue(o) ? "kcard-due" : ""}" draggable="true" ondragstart="event.dataTransfer.setData('text/plain', '${o.id}')" data-id="${o.id}">
              <div class="kcard-top">${scoreBadge(o.score_ia)} <span class="badge ${o.type_contrat === "stage" ? "b-stage" : "b-alt"}">${o.type_contrat === "stage" ? "Stage" : "Alt."}</span></div>
              <div class="kcard-title" onclick="openOfferDrawer(${o.id})">${esc(o.titre)}</div>
              <div class="muted">${esc(o.entreprise_nom)} · ${esc(o.ville || o.zone)}</div>
              ${o.date_candidature ? `<div class="muted">Candidature ${fmtDate(o.date_candidature)}${o.date_relance ? " · relance " + fmtDate(o.date_relance) : ""}</div>` : ""}
              ${o.date_entretien ? `<div class="kcard-due-txt">&#128197; Entretien ${fmtDateTime(o.date_entretien)}</div>` : ""}
              ${relanceDue(o) ? `<div class="kcard-due-txt">&#9200; Relance due <button class="btn mini" onclick="CR.openRelance(${o.id})">Texte</button></div>` : ""}
              <select class="status-sel kcard-sel" onchange="CR.moveCard(${o.id}, this.value)">${statusOptions(OFFER_STATUTS, o.statut)}</select>
            </div>`).join("")}
        </div>`;
    }).join("");
    if (!silent && !CR.pipelineCache.length) showToast("Pipeline vide : passe une offre en « À postuler » ou étoile-la");
  };

  CR.dropCard = async (ev, col) => {
    ev.preventDefault();
    col.classList.remove("drop");
    const id = Number(ev.dataTransfer.getData("text/plain"));
    const statut = col.dataset.statut;
    if (statut === "À voir") {
      await api(`/api/offres/${id}`, { method: "PATCH", body: JSON.stringify({ statut: "À voir", is_starred: true }) });
    } else {
      await CR.moveCard(id, statut, true);
      return;
    }
    await CR.loadPipeline(true);
  };

  CR.moveCard = async (id, statut, fromDrop) => {
    await api(`/api/offres/${id}`, { method: "PATCH", body: JSON.stringify({ statut }) });
    showToast(`Offre #${id} → ${statut}`);
    await Promise.all([CR.loadPipeline(true), loadStats()]);
    if (statut === "Entretien") {
      showToast("Pense à saisir la date d'entretien dans la fiche (agenda)");
      openOfferDrawer(id);
    }
  };

  // ------------------------------------------------------------------ sources
  const ETATS = {
    ok: ["b-fit-ok", "OK"],
    instable: ["b-age-orange", "Instable"],
    panne: ["b-fit-ko", "En panne"],
    muette: ["b-age-orange", "Muette (0 offre / 30 j)"],
    non_configuree: ["b-fit-ko", "Non configurée"],
    inconnue: ["b-zone", "Inconnue"],
  };

  CR.loadSources = async () => {
    const list = await api("/api/sources");
    const rows = list.filter((s) => s.id !== "_autres");
    const ko = rows.filter((s) => ["panne", "non_configuree"].includes(s.etat)).length;
    $("dd-sources-ko").textContent = ko ? `${ko} KO` : "OK";
    $("dd-sources-ko").className = `badge ${ko ? "b-fit-ko" : "b-fit-ok"}`;
    $("tab-plus-alert").textContent = ko ? "⚠️" : "";
    $("sources-tbody").innerHTML = rows.map((s) => {
      const [cls, label] = ETATS[s.etat] || ["b-zone", s.etat];
      return `<tr>
        <td><strong>${esc(s.label)}</strong><div class="muted">${esc(s.id)}</div></td>
        <td><span class="badge ${cls}">${esc(label)}</span>${s.echecs_consecutifs ? `<div class="muted">${s.echecs_consecutifs} échec(s) d'affilée</div>` : ""}${s.note ? `<div class="muted">${esc(s.note)}</div>` : ""}</td>
        <td>${fmtDateTime(s.derniere_reussite) || "—"}</td>
        <td>${s.recuperees_7j} / ${s.recuperees_30j}</td>
        <td>${s.offres_7j} / ${s.offres_30j} / ${s.offres_total}</td>
        <td class="muted" style="max-width:380px;">${s.derniere_erreur ? `${fmtDateTime(s.derniere_erreur_le)} — ${esc(s.derniere_erreur)}` : "—"}</td>
      </tr>`;
    }).join("");
    const autres = (list.find((s) => s.id === "_autres") || {}).details || [];
    $("sources-autres").innerHTML = autres.map((a) => `<span class="badge b-zone" style="margin:2px;">${esc(a.id)} : ${a.offres_30j} / 30 j (${a.offres_total} au total)</span>`).join(" ") || "Aucune.";
  };

  CR.checkApisNow = async () => {
    const btn = $("btn-check-apis");
    btn.disabled = true;
    btn.textContent = "Test en cours…";
    try {
      const r = await api("/api/sources/check", { method: "POST" });
      $("check-apis-box").innerHTML = `<strong>${r.passed}/${r.total} OK</strong>` + r.checks.map((c) =>
        `<div class="mini-row"><span class="badge ${c.ok ? "b-fit-ok" : "b-fit-ko"}">${c.ok ? "OK" : "KO"}</span> ${esc(c.label)} <span class="muted">· ${esc(c.detail)} · ${c.latency_ms} ms</span></div>`).join("");
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Tester toutes les API maintenant";
    }
  };

  // ------------------------------------------------------------------ statistiques
  const bar = (v, max, color) => `<div class="bar"><div style="width:${max ? Math.round((100 * v) / max) : 0}%; background:${color};"></div></div>`;

  CR.loadStatistiques = async () => {
    const s = await api("/api/statistiques");
    const e = s.entonnoir;
    $("stats-kpis").innerHTML = `
      <div class="card"><h3>Candidatures envoyées</h3><div class="kpi-val">${e.candidatures}</div><div class="kpi-sub">${e.sans_reponse} sans réponse</div></div>
      <div class="card"><h3>Taux de réponse</h3><div class="kpi-val">${s.taux_reponse_pct === null ? "–" : s.taux_reponse_pct + " %"}</div><div class="kpi-sub">entretiens + refus / candidatures</div></div>
      <div class="card"><h3>Entretiens</h3><div class="kpi-val">${e.entretiens}</div><div class="kpi-sub">Acceptées : ${e.acceptees} · Refus : ${e.refusees}</div></div>
      <div class="card"><h3>Délai moyen de réponse</h3><div class="kpi-val">${s.delai_reponse_moyen_jours ?? "–"}${s.delai_reponse_moyen_jours !== null ? " j" : ""}</div><div class="kpi-sub">Spontanées contactées : ${s.spontanees.contactees}</div></div>`;
    const steps = [["Candidatures", e.candidatures], ["Réponses", e.entretiens + e.refusees], ["Entretiens", e.entretiens], ["Acceptées", e.acceptees]];
    $("stats-funnel").innerHTML = steps.map(([l, v]) => `<div class="mini-row"><span style="width:120px;display:inline-block;">${l}</span> <strong>${v}</strong>${bar(v, e.candidatures || 1, "var(--accent2)")}</div>`).join("");
    const maxW = Math.max(1, ...s.par_semaine.map((w) => w.n));
    $("stats-weeks").innerHTML = s.par_semaine.map((w) => `<div class="mini-row"><span style="width:120px;display:inline-block;">sem. ${fmtDate(w.semaine)}</span> <strong>${w.n}</strong>${bar(w.n, maxW, "var(--accent)")}</div>`).join("") || `<div class="muted">Aucune candidature datée pour l'instant.</div>`;
    $("stats-sources").innerHTML = s.par_source.map((r) => `<tr><td>${esc(r.source)}</td><td>${r.offres}</td><td>${r.pertinentes}</td><td>${r.candidatures}</td><td>${r.reponses}</td><td>${r.candidatures ? Math.round((100 * r.reponses) / r.candidatures) + " %" : "–"}</td><td>${r.score_moyen ?? "–"}</td></tr>`).join("");
    $("stats-tailles").innerHTML = s.par_taille.map((t) => `<div class="mini-row"><span style="width:160px;display:inline-block;">${esc(t.taille)}</span> ${t.reponses}/${t.candidatures} réponses</div>`).join("") || `<div class="muted">Pas encore de candidature.</div>`;
  };

  // ------------------------------------------------------------------ réglages & profil
  const REGLAGES_FORM = [
    ["Fenêtre de stage", [
      ["stage_debut_min", "Début au plus tôt", "date"],
      ["stage_fin_max", "Fin au plus tard", "date"],
      ["stage_duree_min", "Durée min (semaines)", "number"],
      ["stage_duree_max", "Durée max (semaines)", "number"],
    ]],
    ["Scoring & expiration", [
      ["score_seuil_ignore", "Ignorer automatiquement sous ce score", "number"],
      ["score_seuil_prioritaire", "Alerte « offre prioritaire » à partir de", "number"],
      ["expiration_stage_jours", "Expiration d'un stage (jours)", "number"],
      ["expiration_alternance_jours", "Expiration d'une alternance (jours)", "number"],
    ]],
    ["Relances & notifications Discord", [
      ["relance_delai_jours", "Relancer après (jours sans réponse)", "number"],
      ["notif_relances_heure", "Heure du rappel des relances", "number"],
      ["notif_resume_hebdo_jour", "Jour du bilan hebdo (0 = lundi, 6 = dimanche)", "number"],
      ["notif_resume_hebdo_heure", "Heure du bilan hebdo", "number"],
      ["notif_check_apis_heure", "Heure du contrôle quotidien des API", "number"],
      ["alerte_source_echecs_consecutifs", "Alerte source après N échecs d'affilée", "number"],
    ]],
    ["Ménage", [
      ["purge_offres_mois", "Supprimer les offres ignorées/expirées après (mois)", "number"],
      ["purge_collectes_jours", "Garder l'historique des collectes (jours)", "number"],
    ]],
  ];

  CR.loadReglages = async () => {
    const [{ valeurs }, profil, abo] = await Promise.all([api("/api/reglages"), api("/api/profil"), api("/api/agenda/abonnement")]);
    CR.settings = valeurs;
    $("reglages-form").innerHTML = `<h3>Réglages</h3>` + REGLAGES_FORM.map(([title, fields]) => `
      <div class="reg-group"><div class="reg-title">${esc(title)}</div>
      ${fields.map(([k, label, type]) => `<div class="field"><label>${esc(label)}</label><input type="${type}" data-reg="${k}" value="${esc(valeurs[k])}" /></div>`).join("")}
      </div>`).join("") + `
      <div class="reg-group"><div class="reg-title">Modèle de relance</div>
        <div class="muted">Variables : {titre} {entreprise} {date_candidature} {contact}</div>
        <div class="field"><textarea data-reg="relance_modele" style="min-height:200px;">${esc(valeurs.relance_modele)}</textarea></div></div>
      <div class="reg-group"><div class="reg-title">Secrets à renouveler (rappel Discord 14 j avant)</div>
        <div class="muted">Une ligne par secret : nom ; AAAA-MM-JJ ; note</div>
        <div class="field"><textarea id="reg-secrets" style="min-height:90px;">${esc((valeurs.secrets_suivi || []).map((s) => [s.nom, s.expire_le, s.note || ""].join(" ; ")).join("\n"))}</textarea></div></div>
      <div class="row-actions"><button class="btn btn-primary" onclick="CR.saveReglages()">Enregistrer les réglages</button></div>
      <div class="reg-group"><div class="reg-title">Agenda</div>
        <div class="muted">Relances et entretiens. <a href="/api/agenda.ics">Télécharger le .ics</a>. Abonnement (Nextcloud Agenda → « Nouvel abonnement ») :</div>
        <div class="field"><input readonly value="${esc(abo.url)}" onclick="this.select()" /></div></div>`;
    $("profil-form").innerHTML = `<h3>Profil (scoring Gemini &amp; lettres)</h3>
      <div class="field"><label>En-tête des lettres (nom, ville, téléphone, e-mail, liens)</label><textarea id="pf-entete" style="min-height:110px;">${esc(profil.entete || "")}</textarea></div>
      <div class="field"><label>CV (texte)</label><textarea id="pf-cv" style="min-height:220px;">${esc(profil.cv_texte || "")}</textarea></div>
      <div class="field"><label>Ce que je cherche / priorités (utilisé par le scoring)</label><textarea id="pf-pref" style="min-height:140px;">${esc(profil.preferences || "")}</textarea></div>
      <div class="field"><label>Exemples de mes lettres (style à imiter)</label><textarea id="pf-ex" style="min-height:220px;">${esc(profil.exemples_lettres || "")}</textarea></div>
      <div class="muted">Mis à jour : ${fmtDateTime(profil.updated_at)}</div>
      <div class="row-actions" style="margin-top:8px;"><button class="btn btn-primary" onclick="CR.saveProfil()">Enregistrer le profil</button></div>`;
  };

  CR.saveReglages = async () => {
    const payload = {};
    document.querySelectorAll("[data-reg]").forEach((el) => {
      const k = el.dataset.reg;
      payload[k] = el.type === "number" ? Number(el.value) : el.value;
    });
    payload.secrets_suivi = $("reg-secrets").value.split("\n").map((l) => l.split(";").map((x) => x.trim())).filter((p) => p[0])
      .map(([nom, expire_le, note]) => ({ nom, expire_le, note: note || "" }));
    const { valeurs } = await api("/api/reglages", { method: "PUT", body: JSON.stringify(payload) });
    CR.settings = valeurs;
    CR.updateBrand();
    showToast("Réglages enregistrés");
    await loadStats();
  };

  CR.saveProfil = async () => {
    await api("/api/profil", {
      method: "PUT",
      body: JSON.stringify({ entete: $("pf-entete").value, cv_texte: $("pf-cv").value, preferences: $("pf-pref").value, exemples_lettres: $("pf-ex").value }),
    });
    showToast("Profil enregistré");
  };

  CR.updateBrand = () => {
    const s = CR.settings;
    if (!s) return;
    const d1 = new Date(s.stage_debut_min).toLocaleDateString("fr-FR", { day: "numeric", month: "long" });
    const d2 = new Date(s.stage_fin_max).toLocaleDateString("fr-FR", { day: "numeric", month: "long" });
    $("brand-sub").textContent = `Stage ${s.stage_debut_min.slice(0, 4)} (${s.stage_duree_min}–${s.stage_duree_max} sem., ${d1} → ${d2}) & alternance 2 ans · Loperhet / Lannion / Rennes / Caen`;
  };

  // ------------------------------------------------------------------ carte
  function loadLeaflet() {
    if (window.L) return Promise.resolve();
    return new Promise((resolve, reject) => {
      const css = document.createElement("link");
      css.rel = "stylesheet";
      css.href = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
      document.head.appendChild(css);
      const js = document.createElement("script");
      js.src = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
      js.onload = resolve;
      js.onerror = () => reject(new Error("Impossible de charger la carte (Leaflet)"));
      document.head.appendChild(js);
    });
  }

  CR.showEntView = async (view) => {
    setActiveSubtab("ent-subtabs", view);
    $("ent-map-wrap").style.display = view === "carte" ? "" : "none";
    $("ent-list-wrap").style.display = view === "carte" ? "none" : "";
    history.replaceState(null, "", view === "carte" ? "/entreprises/carte" : "/entreprises");
    if (view === "carte") await CR.loadMap();
  };

  CR.loadMap = async () => {
    try {
      await loadLeaflet();
    } catch (err) {
      showToast(err.message);
      return;
    }
    const zone = $("f-map-zone").value;
    const spont = $("f-map-spont").checked;
    const data = await api(`/api/carte?${new URLSearchParams({ ...(zone ? { zone } : {}), spontanees: spont })}`);
    if (!CR.map) {
      CR.map = L.map("ent-map");
      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18, attribution: "© OpenStreetMap" }).addTo(CR.map);
      CR.mapLayer = L.layerGroup().addTo(CR.map);
    }
    CR.mapLayer.clearLayers();
    const bounds = [];
    data.zones.filter((z) => !zone || z.code === zone).forEach((z) => {
      if (z.iso30_geojson) L.geoJSON(z.iso30_geojson, { style: { color: "#38bdf8", weight: 1, fillOpacity: 0.07 } }).addTo(CR.mapLayer);
      if (z.iso20_geojson) L.geoJSON(z.iso20_geojson, { style: { color: "#6366f1", weight: 1, fillOpacity: 0.12 } }).addTo(CR.mapLayer);
      L.marker([z.lat, z.lon]).bindTooltip(z.label).addTo(CR.mapLayer);
      bounds.push([z.lat, z.lon]);
    });
    data.entreprises.forEach((e) => {
      CR.extraCompanies.set(e.id, { ...e, ...(CR.extraCompanies.get(e.id) || {}) });
      const color = e.offres_actives ? "#22c55e" : e.spontanee_recommandee ? "#facc15" : e.priorite === 1 ? "#a855f7" : "#94a3b8";
      L.circleMarker([e.lat, e.lon], { radius: e.offres_actives ? 7 : 5, color, fillColor: color, fillOpacity: 0.8, weight: 1 })
        .bindTooltip(`${esc(e.nom)} · ${esc(e.ville || "")}${e.offres_actives ? ` · ${e.offres_actives} offre(s)` : ""}`)
        .on("click", () => CR.openCompanyById(e.id))
        .addTo(CR.mapLayer);
      bounds.push([e.lat, e.lon]);
    });
    if (bounds.length) CR.map.fitBounds(bounds, { padding: [20, 20] });
    setTimeout(() => CR.map.invalidateSize(), 100);
  };

  // ------------------------------------------------------------------ filtres dans l'URL
  const FILTER_IDS = {
    offres: ["f-offres-q", "f-offres-zone", "f-offres-statut", "f-offres-score", "f-offres-stage-fit"],
    selection: ["f-sel-q", "f-sel-zone", "f-sel-statut", "f-sel-stage-fit"],
    spontanees: ["f-spont-q", "f-spont-score", "f-spont-trajet", "f-spont-lba", "f-spont-statut"],
    entreprises: ["f-ent-q", "f-ent-zone", "f-ent-trajet", "f-ent-taille", "f-ent-lba", "f-ent-statut"],
    pipeline: ["f-pipe-q", "f-pipe-contrat"],
  };

  function writeFiltersToUrl() {
    const params = new URLSearchParams(location.search);
    Object.values(FILTER_IDS).flat().forEach((id) => {
      const el = $(id);
      const key = id.slice(2);
      if (el && el.value) params.set(key, el.value);
      else params.delete(key);
    });
    params.delete("offre");
    const qs = params.toString();
    history.replaceState(null, "", location.pathname + (qs ? "?" + qs : ""));
  }

  function restoreFiltersFromUrl() {
    const params = new URLSearchParams(location.search);
    Object.values(FILTER_IDS).flat().forEach((id) => {
      const v = params.get(id.slice(2));
      if (v !== null && $(id)) $(id).value = v;
    });
  }

  // switchTab remplace l'URL : on y remet les filtres.
  const origSwitch = window.switchTab;
  window.switchTab = function (tab, customPath) {
    origSwitch(tab, customPath);
    writeFiltersToUrl();
    CR.selectedRow = -1;
  };

  // ------------------------------------------------------------------ raccourcis clavier
  function activePanel() {
    const p = document.querySelector(".panel.active");
    return p ? p.id.replace("panel-", "") : "";
  }

  function currentRows() {
    const tb = activePanel() === "selection" ? $("selection-tbody") : $("offres-tbody");
    return [...tb.querySelectorAll("tr[data-offer-id]")];
  }

  function highlight(i) {
    const rows = currentRows();
    rows.forEach((r) => r.classList.remove("row-sel"));
    if (!rows.length) return;
    CR.selectedRow = Math.max(0, Math.min(i, rows.length - 1));
    const r = rows[CR.selectedRow];
    r.classList.add("row-sel");
    r.scrollIntoView({ block: "nearest" });
  }

  function selectedOffer() {
    const r = currentRows()[CR.selectedRow];
    return r ? findOfferById(Number(r.dataset.offerId)) : null;
  }

  CR.showHelp = () => {
    $("drawer-content").innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center;"><h2>Raccourcis clavier</h2><button class="btn" onclick="closeDrawer()">Fermer</button></div>
      <table class="help-table">
        <tr><td><kbd>j</kbd> / <kbd>k</kbd></td><td>Offre suivante / précédente</td></tr>
        <tr><td><kbd>Entrée</kbd> ou <kbd>f</kbd></td><td>Ouvrir la fiche</td></tr>
        <tr><td><kbd>o</kbd></td><td>Ouvrir l'annonce</td></tr>
        <tr><td><kbd>s</kbd></td><td>Étoile (sélection)</td></tr>
        <tr><td><kbd>p</kbd></td><td>Passer en « À postuler »</td></tr>
        <tr><td><kbd>i</kbd></td><td>Ignorer l'offre</td></tr>
        <tr><td><kbd>+</kbd> / <kbd>-</kbd></td><td>Score trop bas / trop haut</td></tr>
        <tr><td><kbd>/</kbd></td><td>Rechercher</td></tr>
        <tr><td><kbd>g</kbd> puis <kbd>o</kbd>/<kbd>s</kbd>/<kbd>p</kbd>/<kbd>e</kbd>/<kbd>d</kbd></td><td>Aller à Offres / Sélection / Pipeline / Entreprises / Tableau de bord</td></tr>
        <tr><td><kbd>Échap</kbd></td><td>Fermer</td></tr>
        <tr><td><kbd>?</kbd></td><td>Cette aide</td></tr>
      </table>`;
    $("drawer-bg").classList.add("open");
  };

  let gPending = false;
  document.addEventListener("keydown", async (ev) => {
    const t = ev.target;
    if (ev.key === "Escape") { closeDrawer(); return; }
    if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) return;
    if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
    if (gPending) {
      gPending = false;
      const map = { o: () => openOffersView(currentOfferContract), s: () => openSelectionView(currentSelContract), p: () => { switchTab("pipeline"); CR.loadPipeline(); }, e: () => switchTab("entreprises"), d: () => switchTab("dashboard") };
      if (map[ev.key]) { ev.preventDefault(); map[ev.key](); }
      return;
    }
    if (ev.key === "g") { gPending = true; setTimeout(() => (gPending = false), 1200); return; }
    if (ev.key === "?") { ev.preventDefault(); CR.showHelp(); return; }
    const panel = activePanel();
    if (ev.key === "/") {
      const search = document.querySelector(".panel.active input[type=search]");
      if (search) { ev.preventDefault(); search.focus(); }
      return;
    }
    if (!["offres", "selection"].includes(panel) || $("drawer-bg").classList.contains("open")) return;
    const o = () => selectedOffer();
    switch (ev.key) {
      case "j": ev.preventDefault(); highlight(CR.selectedRow + 1); break;
      case "k": ev.preventDefault(); highlight(CR.selectedRow - 1); break;
      case "Enter": case "f": if (o()) { ev.preventDefault(); openOfferDrawer(o().id); } break;
      case "o": if (o()) window.open(o().url_directe, "_blank", "noopener"); break;
      case "s": if (o()) { const keep = CR.selectedRow; await toggleOfferStar(o().id, !o().is_starred); highlight(keep); } break;
      case "i": if (o()) { const keep = CR.selectedRow; await quickOfferStatus(o().id, "Ignorée"); await (panel === "offres" ? loadOffres() : loadSelection()); highlight(keep); } break;
      case "p": if (o()) { const keep = CR.selectedRow; await quickOfferStatus(o().id, "À postuler"); await (panel === "offres" ? loadOffres() : loadSelection()); highlight(keep); } break;
      case "+": if (o()) await CR.feedback(o().id, 1); break;
      case "-": if (o()) await CR.feedback(o().id, -1); break;
      default: break;
    }
  });

  // ------------------------------------------------------------------ démarrage
  async function boot() {
    try {
      const { valeurs } = await api("/api/reglages");
      CR.settings = valeurs;
      CR.updateBrand();
    } catch (e) { /* valeurs par défaut */ }
    restoreFiltersFromUrl();
    Object.values(FILTER_IDS).flat().forEach((id) => {
      const el = $(id);
      if (el) { el.addEventListener("change", writeFiltersToUrl); el.addEventListener("input", writeFiltersToUrl); }
    });
    ["f-pipe-q", "f-pipe-contrat", "f-pipe-closed"].forEach((id) => {
      $(id).addEventListener("input", () => CR.loadPipeline(true));
      $(id).addEventListener("change", () => CR.loadPipeline(true));
    });
    ["f-map-zone", "f-map-spont"].forEach((id) => $(id).addEventListener("change", () => CR.loadMap()));
    await window.__CR_BOOT();
    CR.loadPipeline(true).catch(() => {});
    CR.loadSources().catch(() => {});
    const p = window.__CR_INITIAL_PATH;
    if (p === "/pipeline") { switchTab("pipeline"); }
    else if (p === "/sources") { switchTab("sources"); }
    else if (p === "/statistiques") { switchTab("statistiques"); CR.loadStatistiques(); }
    else if (p === "/reglages") { switchTab("reglages"); CR.loadReglages(); }
    else if (p === "/entreprises/carte") { switchTab("entreprises", "/entreprises/carte"); CR.showEntView("carte"); }
    const deep = new URLSearchParams(location.search).get("offre");
    if (deep) {
      const id = Number(deep);
      let o = findOfferById(id);
      if (!o) {
        const list = await api(`/api/offres?statuts=${encodeURIComponent(OFFER_STATUTS.join(","))}&limit=1000`);
        list.forEach((x) => CR.extraOffers.set(x.id, x));
        o = CR.extraOffers.get(id);
      }
      if (o) openOfferDrawer(id);
    }
    // Rafraîchir quickOfferStatus : le pipeline suit.
    const origQuick = window.quickOfferStatus;
    window.quickOfferStatus = async (id, statut) => { await origQuick(id, statut); CR.loadPipeline(true).catch(() => {}); };
  }

  boot();
})();
