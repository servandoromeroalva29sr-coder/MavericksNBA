(() => {
  "use strict";

  const state = { date: new Date().toISOString().slice(0, 10), days: 7, gameId: null, data: null, legs: [], parlay: null };
  const $ = (selector) => document.querySelector(selector);
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[char]);
  const n = (value, digits = 1) => Number.isFinite(Number(value)) ? Number(value).toFixed(digits) : "—";
  const pct = (value, digits = 0) => Number.isFinite(Number(value)) ? `${(Number(value) * 100).toFixed(digits)}%` : "—";
  const american = (decimal, input) => {
    if (input) return input;
    const odds = Number(decimal);
    if (!Number.isFinite(odds) || odds <= 1) return "N/D";
    return odds >= 2 ? `+${Math.round((odds - 1) * 100)}` : `${Math.round(-100 / (odds - 1))}`;
  };
  const titleCase = (value) => String(value || "").replace(/-/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
  const teamLogo = (abbr) => {
    const normalized = ({ WSH: "wsh", NO: "no", PHO: "phx", BKN: "bkn" })[abbr] || abbr.toLowerCase();
    return `https://a.espncdn.com/i/teamlogos/nba/500/${normalized}.png`;
  };
  const toast = (message) => {
    const box = $("#toast");
    box.textContent = message;
    box.classList.add("show");
    window.setTimeout(() => box.classList.remove("show"), 2800);
  };

  async function getState() {
    const query = new URLSearchParams({ date: state.date, days: String(state.days) });
    if (state.gameId) query.set("game_id", state.gameId);
    try {
      const response = await fetch(`/api/state?${query}`, { cache: "no-store" });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      state.data = payload;
      state.gameId = payload.selected?.game_id || null;
      render();
      if (state.legs.length) calculateParlay();
    } catch (error) {
      $("#error-label").textContent = `Error de datos: ${error.message}`;
      $("#game-list").innerHTML = `<div class="empty-state">No se pudo cargar el estado. ${esc(error.message)}</div>`;
    }
  }

  function render() {
    const data = state.data;
    if (!data) return;
    renderStatus(data.data);
    renderGames(data.games || []);
    if (data.selected) {
      renderBanner(data.selected);
      renderAnalysis(data.selected);
      renderLineups(data.selected);
      renderInjuries(data.selected);
      renderMarkets(data.selected);
    }
    renderPerformance(data.performance);
    renderModelInfo(data);
    renderLegs();
  }

  function renderStatus(data = {}) {
    $("#sync-label").textContent = data.refreshing
      ? "Actualizando marcadores, calendario y líneas…"
      : data.last_sync ? `Última sincronización: ${data.last_sync}` : "Esperando la primera actualización";
    $("#source-label").textContent = (data.sources || []).join(" + ");
    $("#error-label").textContent = data.error || "";
    $("#error-label").title = data.error || "";
    $("#refresh").classList.toggle("loading", Boolean(data.refreshing));
  }

  function statusClass(status) {
    const value = String(status || "").toLowerCase();
    return value.includes("progress") || value.includes("live") ? "live"
      : value.includes("final") ? "final" : "";
  }

  function renderGames(games) {
    $("#game-count").textContent = games.length;
    if (!games.length) {
      $("#game-list").innerHTML = `<div class="empty-state">No hay partidos guardados para estas fechas. Actualiza para consultar el calendario público.</div>`;
      return;
    }
    $("#game-list").innerHTML = games.map((game) => {
      const live = statusClass(game.status) === "live";
      const final = statusClass(game.status) === "final";
      const status = live ? `${game.period ? `Q${game.period}` : "EN VIVO"}${game.clock ? ` · ${game.clock}` : ""}`
        : final ? "FINAL" : "PROGRAMADO";
      const scoreOrTime = final || live
        ? `<span>${game.away_score ?? "—"}</span>` : `<span>${esc(game.time || "Hora N/D")}</span>`;
      const homeValue = final || live ? (game.home_score ?? "—") : `${n(game.margin, 1)}`;
      return `<button class="game-card ${game.game_id === state.gameId ? "selected" : ""}" data-game-id="${esc(game.game_id)}">
        <div class="game-card-top"><span class="game-time">${esc(game.date || "")} · ${esc(game.time || "—")}</span><span class="game-state ${statusClass(game.status)}">${status}</span></div>
        <div class="game-teams">
          <div class="game-team-line"><span>${esc(game.away)}</span><span>${scoreOrTime}</span></div>
          <div class="game-team-line"><span>${esc(game.home)}</span><span>${final || live ? esc(homeValue) : `${esc(homeValue)} proj.`}</span></div>
        </div>
        <div class="game-card-bottom"><span class="game-proj">ML local ${pct(game.home_win_prob)} · Total ${n(game.total)}</span><span class="game-proj">${game.lines_available ? "Líneas" : "Sin líneas"}</span></div>
      </button>`;
    }).join("");
    document.querySelectorAll(".game-card").forEach((button) => {
      button.addEventListener("click", () => {
        state.gameId = button.dataset.gameId;
        getState();
      });
    });
  }

  function rawLine(game, market, selection) {
    return game.market_lines?.[`${market}:${selection}`] || null;
  }

  function lineText(game, market, selection, fallbackSelection) {
    const current = rawLine(game, market, selection);
    if (current?.line !== null && current?.line !== undefined) return `${Number(current.line) > 0 && market === "spread" ? "+" : ""}${n(current.line)}`;
    if (fallbackSelection) {
      const fallback = rawLine(game, market, fallbackSelection);
      if (fallback?.line !== null && fallback?.line !== undefined) return `${Number(fallback.line) > 0 && market === "spread" ? "+" : ""}${n(-Number(fallback.line))}`;
    }
    return "N/D";
  }

  function priceText(game, market, selection) {
    const item = rawLine(game, market, selection);
    return item ? american(item.odds, item.odds_input) : "N/D";
  }

  function renderBanner(game) {
    $("#banner-away").textContent = game.away;
    $("#banner-home").textContent = game.home;
    $("#banner-away-logo").innerHTML = `<img src="${teamLogo(game.away)}" alt="${esc(game.away)}">`;
    $("#banner-home-logo").innerHTML = `<img src="${teamLogo(game.home)}" alt="${esc(game.home)}">`;
    $("#banner-away-score").textContent = game.away_score ?? "—";
    $("#banner-home-score").textContent = game.home_score ?? "—";
    const live = statusClass(game.status) === "live";
    const final = statusClass(game.status) === "final";
    const status = live ? "EN VIVO" : final ? "FINALIZADO" : "PROGRAMADO";
    $("#banner-state").textContent = game.status_detail || status;
    $("#banner-period").textContent = live
      ? `${game.period ? `Q${game.period}` : "EN VIVO"}${game.clock ? ` · ${game.clock}` : ""}`
      : final ? "FINAL" : (game.time || "PROGRAMADO");
    $("#banner-updated").textContent = game.last_score_update ? `Sync ${game.last_score_update}` : "Actualización pendiente";
    const homeProb = Number(game.probabilities?.ml_home || 0.5);
    const awayProb = Number(game.probabilities?.ml_away || (1 - homeProb));
    const winner = homeProb >= awayProb ? game.home : game.away;
    const winnerProb = Math.max(homeProb, awayProb);
    $("#banner-winner-label").textContent = `${winner} tiene mayor probabilidad`;
    $("#banner-prob").textContent = pct(winnerProb);
    $("#banner-prob-bar").style.width = `${Math.max(1, Math.min(99, winnerProb * 100))}%`;
    $("#banner-spread").textContent = lineText(game, "spread", "home", "away");
    $("#banner-total").textContent = lineText(game, "total", "over");
    $("#banner-ml").textContent = `${priceText(game, "ml", "home")} / ${priceText(game, "ml", "away")}`;
    const homeTeamTotal = lineText(game, "tt_home", "over");
    const awayTeamTotal = lineText(game, "tt_away", "over");
    $("#banner-teamtotals").textContent =
      homeTeamTotal === "N/D" && awayTeamTotal === "N/D"
        ? "N/D"
        : `${game.home} ${homeTeamTotal} / ${game.away} ${awayTeamTotal}`;
  }

  function renderAnalysis(game) {
    const available = game.stats_available;
    $("#stats-badge").textContent = available ? "Estadísticas ESPN / SQLite" : "Proyección base · stats limitadas";
    $("#stats-badge").style.color = available ? "var(--green)" : "var(--amber)";
    $("#quick-picks").innerHTML = (game.picks || []).map((pick) => `
      <article class="pick-card">
        <div class="pick-top"><span>${esc(pick.title)}</span><span class="confidence">${esc(pick.confidence || "")}</span></div>
        <div class="pick-conclusion">${esc(pick.conclusion)}</div>
        <div class="pick-detail">${esc(pick.detail)}</div>
        ${pick.value_detail ? `<div class="pick-value">${esc(pick.value_label)} · ${esc(pick.value_detail)}</div>` : ""}
      </article>`).join("");
    const market = game.market_summary || {};
    $("#market-insight").innerHTML = `
      <div class="market-insight-main">
        <span>LECTURA CONTRA EL MERCADO</span>
        <b>${esc(market.headline || "Comparativa disponible al publicar líneas")}</b>
        <small>${esc(market.detail || "La proyección se recalcula con cuota, spread, total y team totals cuando estén disponibles.")}</small>
      </div>
      <div class="market-insight-grid">
        ${(market.blocks || []).map((block) => `
          <div class="market-insight-chip ${block.positive ? "positive" : ""}">
            <span>${esc(block.label)}</span><b>${esc(block.value)}</b><small>${esc(block.detail)}</small>
          </div>`).join("")}
      </div>`;
    const f = game.features || {};
    const home = f.home || {};
    const away = f.away || {};
    const metrics = [
      ["PACE · LOCAL / VISITA", `${n(home.pace)} / ${n(away.pace)}`],
      ["RÉCORD · LOCAL / VISITA", `${home.wins ?? "—"}-${home.losses ?? "—"} / ${away.wins ?? "—"}-${away.losses ?? "—"}`],
      ["ORTG · LOCAL / VISITA", `${n(home.ortg)} / ${n(away.ortg)}`],
      ["DRTG · local / visita (fallback liga si N/D)", `${n(home.drtg)} / ${n(away.drtg)}`],
      ["NET · LOCAL / VISITA", `${n(home.net_rtg)} / ${n(away.net_rtg)}`],
      ["L10 MARGEN · L/V", `${n(home.l10_margin, 1)} / ${n(away.l10_margin, 1)}`],
      ["DESCANSO · L/V", `${home.b2b ? "B2B" : `${home.rest ?? "N/D"} d`} / ${away.b2b ? "B2B" : `${away.rest ?? "N/D"} d`}`],
      ["FOUR FACTORS · eFG%", `${n(home.efg_pct)} / ${n(away.efg_pct)}`],
      ["FOUR FACTORS · TOV%", `${n(home.tov_pct)} / ${n(away.tov_pct)}`],
    ];
    $("#team-metrics").innerHTML = metrics.map(([label, value]) => `<div class="metric-chip"><small>${esc(label)}</small><b>${esc(value)}</b></div>`).join("");
    const why = game.reasons || {};
    const labels = {
      pace: "Ritmo / Pace", home: `Local · ${game.home}`, away: `Visitante · ${game.away}`,
      offense: "Eficiencia ofensiva", margin: "Margen y localía", rest: "Descanso / B2B",
      total: "Total proyectado", four_factors: "Four Factors", injuries: "Ajuste por bajas"
    };
    $("#why-list").innerHTML = Object.entries(labels).filter(([key]) => why[key]).map(([key, label]) =>
      `<div class="why-item"><b>${esc(label)}</b>${esc(why[key])}</div>`).join("");
  }

  function renderLineups(game) {
    const lineups = game.lineups || {};
    const confirmed = Boolean(lineups.confirmed);
    $("#lineups-status").textContent = confirmed
      ? "Alineación confirmada"
      : "Plantilla previa · sin confirmación";
    $("#lineups-status").style.color = confirmed ? "var(--green)" : "var(--amber)";
    const renderTeam = (side, label) => {
      const players = (lineups[side] || [])
        .filter((player) => player && player.name)
        .slice(0, confirmed ? 8 : 10);
      if (!players.length) {
        return `<div class="lineup-team"><div class="lineup-team-head"><b>${esc(label)}</b><span>${esc(game[side] || "")}</span></div>
          <div class="empty-state">Alineación no publicada por la fuente.</div></div>`;
      }
      return `<div class="lineup-team"><div class="lineup-team-head"><b>${esc(label)}</b><span>${esc(game[side] || "")}</span></div>
        <div class="lineup-player-grid">${players.map((player, index) => `
          <div class="lineup-player ${player.status === "Confirmed" || player.starter ? "confirmed" : ""}">
            <span class="lineup-number">${esc(player.jersey || "—")}</span>
            <div><b>${esc(player.name)}</b><small>${esc(player.position || "NBA")} · ${esc(player.status || "Plantilla")}</small></div>
            ${confirmed && player.starter ? `<i>ST</i>` : ""}
          </div>`).join("")}</div></div>`;
    };
    $("#lineups-list").innerHTML =
      renderTeam("away", "Visitante") + renderTeam("home", "Local");
  }

  function renderInjuries(game) {
    const injuries = game.injuries || [];
    const active = injuries.filter((item) => Number(item.impact_pts || 0) > 0);
    const noImpact = injuries.filter((item) => Number(item.impact_pts || 0) <= 0);
    $("#injury-count").textContent = active.length
      ? `${active.length} clave${active.length === 1 ? "" : "s"} · ${noImpact.length} secundario${noImpact.length === 1 ? "" : "s"}`
      : `${noImpact.length} reporte${noImpact.length === 1 ? "" : "s"} sin impacto`;
    const row = (item) => `<div class="injury-row ${Number(item.impact_pts || 0) <= 0 ? "zero-impact" : ""}">
      <div class="injury-main"><b>${esc(item.player_name)} · ${esc(item.team_abbr)}</b>
        <small>${esc(item.reason || "Reporte público sin comentario.")}${item.player_context?.minutes ? ` · ${n(item.player_context.minutes)} min` : ""}</small>
      </div>
      <div class="injury-side"><b>${esc(titleCase(item.status))}</b>
        <small>${Number(item.impact_pts || 0) > 0 ? `−${n(item.impact_pts)} pts aplicados` : "Impacto no estimado"}</small>
      </div></div>`;
    $("#injury-list").innerHTML = active.map(row).join("") +
      (noImpact.length ? `<details><summary class="empty-state">${noImpact.length} baja(s) sin impacto cuantificado · reporte secundario</summary>${noImpact.map(row).join("")}</details>` : "") ||
      `<div class="empty-state">No hay bajas reportadas para este partido en la fuente disponible.</div>`;
  }

  function renderMarkets(game) {
    const rows = game.markets || [];
    $("#market-rows").innerHTML = rows.map((row) => {
      const actual = row.market === "ml"
        ? (row.odds ? american(row.odds, row.odds_input) : "N/D · cuota no publicada")
        : row.market_line ? n(row.line) : "N/D · no publicada";
      const projected = row.market === "ml" ? "Prob. modelo" : n(row.projected_line);
      const delta = row.market === "ml"
        ? (row.edge === null || row.edge === undefined ? "—" : `${(row.edge * 100).toFixed(1)} pp`)
        : row.model_delta === null || row.model_delta === undefined ? "—" : `${Number(row.model_delta) > 0 ? "+" : ""}${n(row.model_delta)} pts`;
      const ev = row.ev_pct === null || row.ev_pct === undefined ? "—" : `${row.ev_pct > 0 ? "+" : ""}${n(row.ev_pct)}%`;
      const value = row.ev_pct === null || row.ev_pct === undefined ? "SIN CUOTA"
        : row.ev_pct > 2 ? "VALOR" : row.ev_pct < 0 ? "EV−" : "NEUTRAL";
      const key = row.key;
      const leg = {
        uid: `${game.game_id}:${key}`, game_id: game.game_id,
        game_label: `${game.away} @ ${game.home}`, market: row.market,
        selection: row.selection, label: row.label, prob: row.prob, odds: row.odds,
        line: row.line
      };
      return `<tr>
        <td>${esc(row.market_label)}</td><td>${esc(row.label)}</td>
        <td class="${row.market_line || (row.market === "ml" && row.odds) ? "line-real" : ""}">${esc(actual)}</td>
        <td class="line-proj">${esc(projected)}</td><td>${esc(delta)}</td>
        <td>${pct(row.prob)}</td><td>${row.implied == null ? "—" : pct(row.implied)}</td>
        <td class="${Number(row.ev_pct) > 0 ? "value-positive" : "value-negative"}">${esc(ev)}</td>
        <td><span class="tag ${row.ev_pct == null ? "no-line" : ""}">${esc(value)}</span></td>
        <td>${row.odds && row.prob ? `<button class="add-leg" data-leg="${encodeURIComponent(JSON.stringify(leg))}" aria-label="Añadir ${esc(row.label)}">+</button>` : ""}</td>
      </tr>`;
    }).join("") || `<tr><td class="empty-cell" colspan="10">El modelo aún no ha generado mercados para este partido.</td></tr>`;
    document.querySelectorAll(".add-leg").forEach((button) => button.addEventListener("click", () => {
      const leg = JSON.parse(decodeURIComponent(button.dataset.leg));
      if (state.legs.some((item) => item.uid === leg.uid)) return toast("Esa selección ya está en el parley.");
      state.legs.push(leg);
      renderLegs();
      calculateParlay();
      toast("Selección añadida al parley.");
    }));
    renderManualInputs(game);
  }

  function renderManualInputs(game) {
    const specs = [
      ["ml", "home", "Moneyline local · cuota", "odds"],
      ["ml", "away", "Moneyline visitante · cuota", "odds"],
      ["spread", "home", "Spread local · línea", "line"],
      ["spread", "home", "Spread local · cuota", "odds"],
      ["total", "over", "Total del partido · línea", "line"],
      ["total", "over", "Total Over · cuota", "odds"],
      ["tt_home", "over", `Team Total ${game.home} · línea`, "line"],
      ["tt_home", "over", `Team Total ${game.home} Over · cuota`, "odds"],
      ["tt_away", "over", `Team Total ${game.away} · línea`, "line"],
      ["tt_away", "over", `Team Total ${game.away} Over · cuota`, "odds"],
    ];
    $("#manual-lines").innerHTML = specs.map(([market, selection, label, field], index) => {
      const item = rawLine(game, market, selection);
      const value = field === "line" ? item?.line : item?.odds_input || "";
      return `<label class="line-input">${esc(label)}<input name="line-${index}" data-market="${market}" data-selection="${selection}" data-field="${field}" value="${esc(value ?? "")}" placeholder="${field === "line" ? "N/D" : "-110 / 1.91"}"></label>`;
    }).join("") + `<div class="manual-actions"><span>Las cuotas se conservan; proveedor: manual.</span><button type="submit">Guardar líneas</button></div>`;
    $("#manual-lines").onsubmit = async (event) => {
      event.preventDefault();
      const inputs = [...event.currentTarget.querySelectorAll("input")];
      const map = new Map();
      inputs.forEach((input) => {
        const key = `${input.dataset.market}:${input.dataset.selection}`;
        if (!map.has(key)) map.set(key, { market: input.dataset.market, selection: input.dataset.selection });
        if (input.dataset.field === "line") map.get(key).line = input.value.trim();
        else map.get(key).odds = input.value.trim();
      });
      try {
        const response = await fetch("/api/lines", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ game_id: game.game_id, lines: [...map.values()] })
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "No se pudieron guardar las líneas.");
        toast(`${result.saved} mercado(s) guardado(s).`);
        await getState();
      } catch (error) { toast(error.message); }
    };
  }

  function renderLegs() {
    const legs = state.legs;
    $("#leg-count").textContent = String(legs.length);
    $("#parlay-legs").innerHTML = legs.length ? legs.map((leg, index) => `
      <div class="parlay-leg"><div><b>${esc(leg.label)}</b><small>${esc(leg.game_label)} · P ${pct(leg.prob)} · ${american(leg.odds)}</small></div>
      <button class="remove-leg" data-index="${index}" aria-label="Quitar selección">×</button></div>`).join("")
      : `<div class="empty-state">Añade selecciones desde la tabla de mercados.</div>`;
    document.querySelectorAll(".remove-leg").forEach((button) => button.addEventListener("click", () => {
      state.legs.splice(Number(button.dataset.index), 1);
      renderLegs();
      calculateParlay();
    }));
    $("#save-parlay").disabled = !(state.parlay?.ok && legs.length);
  }

  async function calculateParlay(save = false) {
    const legs = state.legs;
    if (!legs.length) {
      state.parlay = null;
      $("#parlay-metrics").innerHTML = "";
      $("#parlay-warnings").textContent = "Añade dos o más selecciones para calcular el riesgo.";
      $("#save-parlay").disabled = true;
      return;
    }
    try {
      const response = await fetch("/api/parlay", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ legs, stake: Number($("#stake").value || 10), save })
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "No se pudo calcular el parley.");
      state.parlay = result;
      $("#parlay-metrics").innerHTML = [
        ["Cuota combinada", result.combined_odds == null ? "—" : n(result.combined_odds, 2)],
        ["Prob. correlacionada", pct(result.prob, 1)],
        ["Prob. independiente", pct(result.prob_independent, 1)],
        ["EV / stake", result.ev_pct == null ? "—" : `${n(result.ev_pct, 1)}%`],
        ["Kelly", result.kelly == null ? "—" : pct(result.kelly, 1)],
        ["Pago potencial", result.payout == null ? "—" : n(result.payout, 2)],
      ].map(([label, value]) => `<div class="parlay-metric"><small>${esc(label)}</small><b>${esc(value)}</b></div>`).join("");
      const warnings = [...(result.warnings || [])];
      if (result.error) warnings.unshift(result.error);
      $("#parlay-warnings").textContent = warnings.length ? warnings.join(" · ") : "Sin alertas de correlación detectadas.";
      $("#save-parlay").disabled = !result.ok;
    } catch (error) {
      $("#parlay-warnings").textContent = error.message;
      $("#save-parlay").disabled = true;
    }
  }

  function renderPerformance(report) {
    const detail = report?.detail;
    if (!detail) {
      $("#performance-content").innerHTML = `<div class="empty-state">Rendimiento no disponible: ${esc(report?.error || "no hay datos")}</div>`;
      return;
    }
    const values = [
      ["Moneyline / ganador", detail.acc_ml],
      ["Spread", detail.acc_spread],
      ["Total Over / Under", detail.acc_total],
      ["Team Totals", detail.acc_tt],
    ];
    $("#performance-content").innerHTML = values.map(([label, accuracy]) =>
      `<div class="performance-row"><span>${esc(label)}</span><b>${accuracy == null ? "N/D" : pct(accuracy)}</b></div>`
    ).join("") + `<div class="performance-row"><span>Partidos liquidados</span><b>${detail.n ?? 0}</b></div>`;
  }

  function renderModelInfo(data) {
    const weights = data.weights || {};
    const performance = data.performance?.detail || {};
    $("#model-info").innerHTML = `<span>Versión de pesos<b>${esc(weights.version ?? "Base")}</b></span>
      <span>Muestras calibradas<b>${esc(data.training_samples ?? 0)}</b></span>
      <span>Refresco live<b>≈ 10–15 s durante juego</b></span>
      <span>Fuentes de líneas<b>ESPN / entrada manual</b></span>`;
  }

  function addDays(day, amount) {
    const date = new Date(`${day}T12:00:00`);
    date.setDate(date.getDate() + amount);
    return date.toISOString().slice(0, 10);
  }

  document.querySelectorAll("[data-range]").forEach((button) => button.addEventListener("click", () => {
    document.querySelectorAll("[data-range]").forEach((item) => item.classList.remove("selected"));
    button.classList.add("selected");
    const offset = Number(button.dataset.range);
    state.date = addDays(new Date().toISOString().slice(0, 10), offset);
    state.days = offset === 7 ? 7 : 1;
    $("#date-picker").value = state.date;
    state.gameId = null;
    getState();
  }));
  $("#date-picker").value = state.date;
  $("#date-picker").addEventListener("change", (event) => {
    state.date = event.target.value || new Date().toISOString().slice(0, 10);
    state.days = 1;
    state.gameId = null;
    document.querySelectorAll("[data-range]").forEach((button) => button.classList.remove("selected"));
    getState();
  });
  $("#refresh").addEventListener("click", async () => {
    $("#refresh").classList.add("loading");
    await fetch("/api/refresh", { cache: "no-store" });
    await getState();
    toast("Actualización solicitada a las fuentes públicas.");
  });
  $("#stake").addEventListener("change", () => calculateParlay());
  $("#save-parlay").addEventListener("click", async () => {
    await calculateParlay(true);
    if (state.parlay?.ok) {
      toast("Parley guardado en SQLite.");
      await getState();
    }
  });
  document.querySelectorAll(".nav-link").forEach((button) => button.addEventListener("click", () => {
    document.querySelectorAll(".nav-link").forEach((item) => item.classList.remove("active"));
    button.classList.add("active");
    const target = {
      dashboard: "#analysis-panel", markets: "#markets-panel",
      parlay: "#parlay-panel", performance: "#performance-panel"
    }[button.dataset.tab];
    $(target)?.scrollIntoView({ behavior: "smooth", block: "start" });
  }));

  getState();
  window.setInterval(getState, 10000);
})();
