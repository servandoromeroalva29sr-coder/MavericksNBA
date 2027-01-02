(() => {
  "use strict";

  const state = {
    date: (() => {
      const q = new URLSearchParams(location.search).get("date");
      return /^\d{4}-\d{2}-\d{2}$/.test(q || "") ? q : dateKey();
    })(),
    days: 1,
    gameId: null,
    data: null,
    legs: [],
    gameFilter: "ALL",
    view: "dashboard",
    detailTab: "analysis",
    pickFilter: "ALL",
  injuryTarget: null,
  quickOpen: null,
  compactView: false,
  expanded: new Set(),
};

  const IS_MOBILE = window.innerWidth < 900;

  const $ = (s) => document.querySelector(s);
  const $$ = (s) => document.querySelectorAll(s);

  const IS_CAPACITOR_APP = Boolean(
    window.Capacitor?.isNativePlatform?.()
    || location.protocol === "capacitor:"
    || (location.protocol === "https:" && location.hostname.toLowerCase() === "localhost" && !location.port)
  );

  // ---- URL base del servidor remoto (opcional en APK) ----
  let API_BASE = "";
  try { API_BASE = localStorage.getItem("mavericks-api-base") || ""; } catch(e) {}
  if (API_BASE && !API_BASE.endsWith("/")) API_BASE += "/";
  if (IS_CAPACITOR_APP && API_BASE) {
    try {
      const hostname = new URL(API_BASE).hostname.toLowerCase().replace(/^\[|\]$/g, "");
      if (hostname === "localhost" || hostname === "::1" || /^127(?:\.\d{1,3}){3}$/.test(hostname)) {
        API_BASE = "";
        localStorage.removeItem("mavericks-api-base");
      }
    } catch(e) {}
  }

  function apiPath(p) {
    return (API_BASE || "") + p.replace(/^\//, "");
  }

  // ---- Fallback de logos para WebView/APK sin red ----
  // Si ESPN CDN (u otro origen externo) no carga, muestra iniciales del equipo
  // en lugar de imagen rota o espacio vacío. Cubre team-logo, matchup-logo,
  // mini-logo y football-logo (tanto HTML estático como JS dinámico).
  const LOGO_CLASSES = new Set(["team-logo","matchup-logo","mini-logo","football-logo","cs-logo"]);
  function logoInitials(abbr) {
    const a = String(abbr || "").toUpperCase().replace(/[^A-Z]/g, "");
    return a ? a.slice(0, 2) : "??";
  }
  function logoSvg(initials) {
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40" viewBox="0 0 40 40">` +
      `<rect width="40" height="40" fill="#1a1730" rx="8"/>` +
      `<text x="50%" y="56%" dominant-baseline="middle" text-anchor="middle" ` +
      `font-family="system-ui,-apple-system,Segoe UI,Roboto,sans-serif" font-weight="800" ` +
      `font-size="15" fill="#b7c9e6">${esc(initials)}</text></svg>`;
    return "data:image/svg+xml;utf-8," + encodeURIComponent(svg);
  }
  document.addEventListener("error", (ev) => {
    const img = ev.target;
    if (!(img instanceof HTMLImageElement)) return;
    if (img.dataset.mavLogoFallback === "1") return;
    const cls = img.className || "";
    if (!LOGO_CLASSES.has(cls) && !cls.split(" ").some(c => LOGO_CLASSES.has(c))) return;
    img.dataset.mavLogoFallback = "1";
    img.src = logoSvg(logoInitials(img.alt || ""));
    img.style.display = "block";
    img.style.background = "#1a1730";
  }, true);

  // ---- THEME ----
  const THEME_KEY = "mavericks-theme";
  function applyTheme(t) {
    document.documentElement.dataset.theme = t === "light" ? "light" : "dark";
    const btn = $("#theme-toggle");
    if (btn) btn.textContent = t === "light" ? "🌙" : "☀️";
  }
  (function initTheme() {
    let s = null;
    try { s = localStorage.getItem(THEME_KEY); } catch(e) {}
    applyTheme(s === "light" ? "light" : "dark");
  })();

  // ---- FILL WIDTHS ----
  // Los anchos dinamicos llegan en data-fill-width (Jinja) y aqui se
  // aplican como style.width. Asi la plantilla no mete {{ }} dentro
  // de style="", que el validador CSS del editor marcaba como error.
  $$("[data-fill-width]").forEach((el) => {
    const v = Number(el.dataset.fillWidth);
    if (Number.isFinite(v)) el.style.width = `${Math.max(0, Math.min(100, v))}%`;
  });

  $("#theme-toggle")?.addEventListener("click", () => {
    const cur = document.documentElement.dataset.theme === "light" ? "light" : "dark";
    const next = cur === "light" ? "dark" : "light";
    try { localStorage.setItem(THEME_KEY, next); } catch(e) {}
    applyTheme(next);
  });

  // ---- HELPERS ----
  const esc = (v) => String(v ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&#39;");
  const n = (v, d=1) => v==null||!Number.isFinite(Number(v)) ? "—" : Number(v).toFixed(d);
  const pct = (v, d=0) => v==null||!Number.isFinite(Number(v)) ? "—" : `${(Number(v)*100).toFixed(d)}%`;
  const sgn = (v, d=1, s="") => { const x=Number(v); return !Number.isFinite(x) ? "—" : `${x>0?"+":""}${x.toFixed(d)}${s}`; };
  const american = (dec, inp) => {
    if (inp) return inp;
    if (typeof dec === "string") {
      const t = dec.trim();
      if (!t) return "—";
      // Cuota ya formateada en americano: nunca reconvertir (+149 -> +14800).
      if (/^[+-]\d+$/.test(t)) return t;
    }
    const o = Number(dec);
    if (!Number.isFinite(o) || o <= 1) return "—";
    return o >= 2 ? `+${Math.round((o-1)*100)}` : `${Math.round(-100/(o-1))}`;
  };
  const noLine = () => '<span style="color:var(--faint)">—</span>';

  // Mini-barras de tendencia determinista: últimos resultados del equipo
  // (L10 del partido). Verde = ganó, Rojo = perdió, ancho ∝ puntos.
  function teamTrend(covers, team) {
    const games = ((covers && covers[team] && covers[team].l10 && covers[team].l10.games) || []).slice(-5);
    if (!games.length) return `<span class="trend-empty">Sin datos</span>`;
    let wins = 0, maxPts = 0;
    games.forEach(gx => {
      const home = String(gx.home_abbr || "").toUpperCase() === team;
      const mine = home ? Number(gx.home_score||0) : Number(gx.away_score||0);
      const his  = home ? Number(gx.away_score||0) : Number(gx.home_score||0);
      if (mine > his) wins++;
      if (mine > maxPts) maxPts = mine;
    });
    const lost = games.length - wins;
    const bars = games.map(gx => {
      const home = String(gx.home_abbr || "").toUpperCase() === team;
      const mine = home ? Number(gx.home_score||0) : Number(gx.away_score||0);
      const his  = home ? Number(gx.away_score||0) : Number(gx.home_score||0);
      const won = mine > his;
      const pct = maxPts > 0 ? Math.round((mine / maxPts) * 100) : 50;
      return `<span class="trend-seg ${won?"win":"loss"}" style="width:${pct}%" title="${won?"Ganó":"Perdió"} ${mine}-${his}">${won?"▲":"▼"}</span>`;
    }).join("");
    return `<div class="trend-wrap"><div class="trend-label">Últimos ${games.length}: ${wins}G-${lost}P</div><div class="trend-bars">${bars}</div></div>`;
  }

  document.addEventListener("click", (e) => {
    const btn = e.target.closest(".gc-expand");
    if (!btn) return;
    const id = btn.dataset.id;
    if (!id) return;
    const panel = document.querySelector(`.gc-picks-panel[data-id="${id}"]`);
    const open = panel && !panel.hidden;
    if (open) { panel.hidden = true; btn.setAttribute("aria-expanded","false"); state.expanded.delete(id); }
    else { panel.hidden = false; btn.setAttribute("aria-expanded","true"); state.expanded.add(id); }
  });

  const MONTHS = ["ENE","FEB","MAR","ABR","MAY","JUN","JUL","AGO","SEP","OCT","NOV","DIC"];
  function shortDate(v) {
    const p = String(v||"").split("-");
    return p.length >= 3 ? `${+p[2]} ${MONTHS[+p[1]-1]||p[1]}` : (v||"");
  }
  function dateKey(d = new Date()) {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "America/Caracas", year: "numeric", month: "2-digit", day: "2-digit"
    }).formatToParts(d);
    const values = Object.fromEntries(parts.map((part) => [part.type, part.value]));
    return `${values.year}-${values.month}-${values.day}`;
  }
  function localYesterdayISO() {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "UTC", year: "numeric", month: "2-digit", day: "2-digit"
    }).formatToParts(new Date()).map(p => p.value);
    const d = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
    return `${d.getUTCFullYear()}-${String(d.getUTCMonth()+1).padStart(2,"0")}-${String(d.getUTCDate()).padStart(2,"0")}`;
  }
  function clockText(g) {
    if (g?.start_time_label) return g.start_time_label;
    const raw = String(g?.start_time || g?.time || "");
    const hasOffset = /(?:Z|[+-]\d{2}:\d{2})$/i.test(raw);
    const instant = hasOffset ? new Date(raw) : null;
    const m = instant && !Number.isNaN(instant.getTime())
      ? new Intl.DateTimeFormat("en-US", {
        timeZone: "America/Caracas", hour: "numeric", minute: "2-digit", hour12: true
      }).formatToParts(instant).reduce((acc, part) => {
        if (part.type === "hour") acc.hour = part.value;
        if (part.type === "minute") acc.minute = part.value;
        if (part.type === "dayPeriod") acc.dayPeriod = part.value.toLowerCase();
        return acc;
      }, {})
      : (raw.match(/T(\d{1,2}):(\d{2})/) || raw.match(/^(\d{1,2}):(\d{2})/));
    if (m && typeof m === "object" && !Array.isArray(m)) {
      return `${m.hour}:${m.minute} ${m.dayPeriod === "pm" ? "p.m." : "a.m."} (UTC-4)`;
    }
    if (!m) return "Hora por confirmar";
    let h = Number(m[1]);
    const suffix = h >= 12 ? "p.m." : "a.m.";
    h = h % 12 || 12;
    return `${h}:${m[2]} ${suffix} (UTC-4)`;
  }
  function statusInfo(s) {
    const v = String(s||"").toLowerCase();
    if (v.includes("postpon")) return { kind:"postponed", label:"APLAZADO" };
    if (v.includes("cancel")) return { kind:"canceled", label:"CANCELADO" };
    if (v.includes("progress")||v.includes("live")) return { kind:"live", label:"LIVE" };
    if (v.includes("final")||v.includes("complete")) return { kind:"final", label:"FINAL" };
    return { kind:"scheduled", label:"PROGRAMADO" };
  }
  function confClass(l) {
    const v = String(l||"").toLowerCase();
    if (v.includes("alta")) return "high";
    if (v.includes("media")) return "medium";
    if (v.includes("baja")||v.includes("limit")) return "low";
    return "low";
  }
  const teamLogo = (a) => {
    const m = { WSH:"wsh", NO:"no", NOP:"no", UTA:"utah", PHO:"phx", BKN:"bkn" };
    return `https://a.espncdn.com/i/teamlogos/nba/500/${m[a]||String(a||"").toLowerCase()}.png`;
  };
  const TEAM_NAMES = {
    ATL:"Atlanta Hawks",BOS:"Boston Celtics",BKN:"Brooklyn Nets",CHA:"Charlotte Hornets",
    CHI:"Chicago Bulls",CLE:"Cleveland Cavaliers",DAL:"Dallas Mavericks",DEN:"Denver Nuggets",
    DET:"Detroit Pistons",GSW:"Golden State Warriors",HOU:"Houston Rockets",IND:"Indiana Pacers",
    LAC:"LA Clippers",LAL:"Los Angeles Lakers",MEM:"Memphis Grizzlies",MIA:"Miami Heat",
    MIL:"Milwaukee Bucks",MIN:"Minnesota Timberwolves",NOP:"New Orleans Pelicans",NYK:"New York Knicks",
    OKC:"Oklahoma City Thunder",ORL:"Orlando Magic",PHI:"Philadelphia 76ers",PHX:"Phoenix Suns",
    POR:"Portland Trail Blazers",SAC:"Sacramento Kings",SAS:"San Antonio Spurs",TOR:"Toronto Raptors",
    UTA:"Utah Jazz",WAS:"Washington Wizards",WSH:"Washington Wizards"
  };
  const teamFullName = (a) => TEAM_NAMES[a] || a;

  const MARKET_LABELS = { ml:"Moneyline", spread:"Spread", total:"Total", tt_home:"Team Total Local", tt_away:"Team Total Visitante" };
  const marketLabel = (m) => MARKET_LABELS[m] || m;

  function toast(msg) {
    const t = $("#toast");
    if (!t) return;
    t.textContent = msg;
    t.classList.add("show");
    setTimeout(() => t.classList.remove("show"), 2800);
  }

  // ---- PROB RING (SVG-safe) ----
  function setProbRing(id, prob, cls="") {
    const ring = document.getElementById(id);
    if (!ring) return;
    const fg = ring.querySelector(".prob-ring__fg");
    const val = ring.querySelector(".prob-ring__value");
    if (!fg || !val) return;
    const p = Number(prob);
    if (!Number.isFinite(p)) { fg.style.strokeDashoffset = "283"; val.textContent = "—"; return; }
    const c = 2 * Math.PI * 20.5;
    fg.style.strokeDashoffset = String(c * (1 - Math.max(0, Math.min(1, p))));
    fg.setAttribute("class", `prob-ring__fg ${cls}`);
    val.textContent = `${Math.round(p*100)}%`;
  }

  // ---- DATA ----
  let mobileSnapshotMode = false;
  let mobileSnapshotState = null;
  let mobileSnapshotBackendError = null;

  function buildMobileSnapshotState(snapshot) {
    if (!snapshot || !snapshot.nba || !Array.isArray(snapshot.nba.games)) {
      throw new Error("El snapshot móvil tiene un formato inválido.");
    }
    const games = snapshot.nba.games.map((game) => {
      const picks = Array.isArray(game.two_picks) ? game.two_picks : [];
      const totalPick = picks.find((pick) => pick.market === "total");
      const bestEv = picks.reduce((best, pick) => {
        const ev = pick.ev_pct == null ? NaN : Number(pick.ev_pct);
        return Number.isFinite(ev) && (best == null || ev > best) ? ev : best;
      }, null);
      return {
        ...game,
        two_picks: picks,
        date: game.game_date || snapshot.date,
        away: game.away_abbr,
        home: game.home_abbr,
        away_wins: 0,
        away_losses: 0,
        home_wins: 0,
        home_losses: 0,
        total_line: totalPick?.line ?? null,
        total_odds: totalPick?.odds ?? null,
        markets: [],
        best_ev: bestEv,
        high_injury_uncertainty: Boolean(game.injury_audit?.high_injury_uncertainty),
        home_out_count: game.injury_audit?.home_out_count ?? null,
        away_out_count: game.injury_audit?.away_out_count ?? null,
      };
    });
    const dailyTop3 = games.flatMap((game) =>
      game.two_picks
        .filter((pick) => pick.ev_pct != null && Number(pick.ev_pct) > 0)
        .map((pick) => ({ ...pick, matchup: `${game.away} @ ${game.home}` }))
    ).sort((a, b) => Number(b.ev_pct) - Number(a.ev_pct)).slice(0, 3);
    const live = games.filter((game) => statusInfo(game.status).kind === "live").length;
    const final = games.filter((game) => statusInfo(game.status).kind === "final").length;
    const highConfidence = games.filter((game) => {
      const probability = Number(game.home_win_prob);
      return game.home_win_prob != null && Number.isFinite(probability)
        && (probability >= 0.65 || probability <= 0.35);
    }).length;

    return {
      date: snapshot.date,
      generated_at: snapshot.generated_at,
      age_hours: snapshot.age_hours,
      stale_sources: snapshot.stale_sources || [],
      mode: snapshot.mode,
      mobile_snapshot: true,
      read_only: true,
      games,
      daily_top3: dailyTop3,
      daily_parlay: {},
      day_summary: {
        scheduled: games.length - live - final,
        live,
        final,
        closing: 0,
        ev: games.filter((game) => game.best_ev != null && game.best_ev > 5).length,
        high_conf: highConfidence,
        total: games.length,
      },
      data: { last_sync: snapshot.generated_at, error: null },
      performance: null,
      daily_learning: null,
      learning_insights: [],
    };
  }

  async function loadMobileSnapshot() {
    if (mobileSnapshotState) return mobileSnapshotState;
    const response = await fetch("./assets/mobile-snapshot.json", { cache: "no-store" });
    if (!response.ok) throw new Error(`Snapshot móvil no disponible (HTTP ${response.status}).`);
    mobileSnapshotState = buildMobileSnapshotState(await response.json());
    return mobileSnapshotState;
  }

  function showMobileSnapshot(snapshot, backendError = null) {
    mobileSnapshotMode = true;
    state.data = snapshot;
    state.date = snapshot.date;
    state.gameId = null;
    const backendMessage = backendError instanceof Error ? backendError.message : String(backendError || "");
    snapshot.data.error = backendError
      ? `Backend no disponible (${backendMessage}); se muestran datos del snapshot local.`
      : null;
    syncDateLabel();
    render();
    try { renderGames(snapshot.games); } catch (e) { console.error("renderGames:", e); }
  }

  async function getState(forceBackend = false) {
    if (IS_CAPACITOR_APP && mobileSnapshotMode && !forceBackend) {
      showMobileSnapshot(mobileSnapshotState, mobileSnapshotBackendError);
      return;
    }
    const q = new URLSearchParams({ date: state.date, days: String(state.days) });
    if (state.gameId) q.set("game_id", state.gameId);
    let backendError = null;
    if (!IS_CAPACITOR_APP || API_BASE) {
      try {
        const r = await fetch(apiPath(`/api/state?${q}`), { cache:"no-store" });
        const d = await r.json();
        if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
        mobileSnapshotMode = false;
        mobileSnapshotBackendError = null;
        state.data = d;
        state.gameId = d.selected?.game_id || null;
        render();
        // Garantía: pintar la lista aunque alguna sección secundaria falle.
        try { renderGames(d.games || []); } catch (e) { console.error("renderGames:", e); }
        return;
      } catch(e) {
        backendError = e;
        mobileSnapshotBackendError = e;
      }
    }
    if (IS_CAPACITOR_APP) {
      try {
        showMobileSnapshot(await loadMobileSnapshot(), mobileSnapshotBackendError);
        return;
      } catch(snapshotError) {
        const el = $("#error-label");
        if (el) {
          const snapshotReason = snapshotError instanceof Error ? snapshotError.message : String(snapshotError);
          const backendReason = mobileSnapshotBackendError instanceof Error
            ? `Backend no disponible (${mobileSnapshotBackendError.message}). `
            : "";
          el.textContent = `${backendReason}${snapshotReason}`;
        }
        return;
      }
    }
    const el = $("#error-label");
    if (el) {
      el.textContent = backendError instanceof Error ? backendError.message : String(backendError);
    }
  }

  function render() {
    const d = state.data;
    if (!d) return;
    // Cada sección es aislada: un fallo secundario no deja la página en blanco.
    const safe = (fn) => { try { fn(); } catch (e) { console.error("render:", e); } };
    // Los partidos se pintan primero (lo más importante).
    safe(() => renderGames(d.games || []));
    safe(() => updateLiveScoreDom(d.games || []));
    safe(() => renderTopPicks(d.games || [], d.daily_top3));
    safe(() => renderDreamParley(d.games || []));
    if (d.selected) safe(() => renderCenter(d.selected));
    safe(() => renderStatus(d.data));
    safe(() => renderDaySummary(d.day_summary));
    if (d.read_only) {
      safe(() => {
        const lbl = $("#sync-label");
        if (lbl) lbl.textContent = (lbl.textContent ? lbl.textContent + " · " : "") + "🔒 SOLO LECTURA";
        ["#refresh", "#btn-closing", "#save-parlay", "#audit-parlay"].forEach(s => { const b = $(s); if (b) b.disabled = true; });
      });
    }
    if (d.selected) {
      safe(() => renderMatchSummary(d.selected));
      safe(() => renderAnalysis(d.selected));
      safe(() => renderParlayMatchup(d.selected));
      safe(() => renderLineups(d.selected));
      safe(() => renderInjuries(d.selected));
    }
    safe(() => renderPerformance(d.performance));
    safe(() => renderCalibration(d.performance));
    safe(() => renderPickPerformance(d.performance));
    safe(() => renderDailyLearning(d.daily_learning));
    safe(() => renderLearning(d.learning_insights));
    safe(() => renderModelInfo(d));
    safe(() => renderFreshnessIndicator(d));
    safe(() => renderLegs());
  }

  function renderDaySummary(ds) {
    const el = $("#day-summary");
    if (!el) return;
    if (!ds) { el.innerHTML = ""; return; }
    const chip = (label, val, cls) => `<span class="ds-chip ${cls||""}"><b>${val}</b> ${label}</span>`;
    const compact = state.compactView ? "Expandida" : "Compacta";
    el.innerHTML = `
      <div class="ds-chips">
        ${chip("prog.", ds.scheduled ?? 0, "prog")}
        ${chip("vivo", ds.live ?? 0, "live")}
        ${chip("final", ds.final ?? 0, "final")}
        ${chip("cierre", ds.closing ?? 0, "close")}
        ${chip("+EV", ds.ev ?? 0, "ev")}
        ${chip("alta conf.", ds.high_conf ?? 0, "conf")}
      </div>
      <div class="ds-controls">
        <button type="button" id="btn-closing" class="ds-closing" title="Fijar cierre de programados (no toca live/final)">Fijar cierre</button>
        <button type="button" id="btn-view-toggle" class="ds-toggle" title="Alternar vista">${compact}</button>
        <button type="button" id="btn-pick-filter" class="ds-pick-filter" title="Alternar picks auditables / todos">${state.pickFilter === "AUDITABLE" ? "Solo auditables" : "Todos los picks"}</button>
      </div>`;
  }

  function renderStatus(data) {
    const lbl = $("#sync-label");
    if (lbl) lbl.textContent = data?.refreshing ? "Actualizando..." : (data?.last_sync ? `Sync: ${data.last_sync}` : "Esperando...");
    const err = $("#error-label");
    if (err) { err.textContent = data?.error || ""; err.style.display = data?.error ? "block" : "none"; }
  }

  async function renderLive(g) {
    const sec = $("#live-section");
    if (!sec) return;
    const info = statusInfo(g.status);
    if (info.kind !== "live") { sec.hidden = true; return; }
    sec.hidden = false;
    const clock = $("#live-clock");
    if (clock) clock.textContent = `${g.period ? "Q" + g.period : ""}${g.clock ? " · " + g.clock : ""}`;
    try {
      const r = await fetch(apiPath(`/api/live?game_id=${encodeURIComponent(g.game_id)}`), { cache: "no-store" });
      const d = await r.json();
      const leaders = $("#live-leaders");
      if (leaders) {
        const frag = document.createDocumentFragment();
        (d.leaders || []).forEach(t => {
          const card = document.createElement("div");
          card.className = "live-team";
          const L = t.leaders || {};
          const row = (k, lbl) => L[k] ? `<span>${lbl} <b>${esc(L[k].player)} ${n(L[k].value,0)}</b></span>` : "";
          card.innerHTML = `<b class="live-team-abbr">${esc(t.team || "")}</b>${row("points","PTS")}${row("rebounds","REB")}${row("assists","AST")}`;
          frag.appendChild(card);
        });
        leaders.replaceChildren(frag);
      }
      const plays = $("#live-plays");
      if (plays) {
        const frag = document.createDocumentFragment();
        (d.plays || []).slice(0, 8).forEach(p => {
          const div = document.createElement("div");
          div.className = "live-play";
          div.innerHTML = `<span class="lp-clock">${esc(p.clock ?? "")}</span><span class="lp-text">${esc(p.text || "")}</span>${p.score ? `<span class="lp-score">${esc(p.score)}</span>` : ""}`;
          frag.appendChild(div);
        });
        plays.replaceChildren(frag);
      }
    } catch (e) { /* sin datos en vivo */ }
  }

  async function renderCenter(g) {
    const board = $("#center-score");
    if (!board) return;
    const info = statusInfo(g.status);
    const frozen = info.kind === "live" || info.kind === "final";
    const fb = $("#frozen-badge");
    if (fb) fb.hidden = !frozen;
    let d = {};
    try {
      const r = await fetch(apiPath(`/api/live?game_id=${encodeURIComponent(g.game_id)}`), { cache: "no-store" });
      d = await r.json();
    } catch (e) { d = {}; }

    const home = d.teams?.find(t => t.homeAway === "home") || {};
    const away = d.teams?.find(t => t.homeAway === "away") || {};
    const lsH = d.linescores?.home || [];
    const lsA = d.linescores?.away || [];
    const qn = Math.max(lsH.length, lsA.length);
    const quarters = Array.from({ length: qn }, (_, i) => `<th>Q${i+1}</th>`).join("");
    const rowA = lsA.map(v => `<td>${v ?? "-"}</td>`).join("") + (lsA.length < qn ? "<td>-</td>".repeat(qn-lsA.length) : "");
    const rowH = lsH.map(v => `<td>${v ?? "-"}</td>`).join("") + (lsH.length < qn ? "<td>-</td>".repeat(qn-lsH.length) : "");
    const lastPlay = (d.plays || [])[0];

    const teamBlock = (abbr, name, logo, side) => `
      <div class="cs-team ${side}">
        <img class="cs-logo" src="${teamLogo(logo)}" alt="${esc(abbr)}">
        <span class="cs-name">${esc(name)}</span>
        <span class="cs-abbr">${esc(abbr)}</span>
      </div>`;
    const outMassTooltip = (gm) => {
      const hasCounts = gm.home_out_count != null || gm.away_out_count != null;
      if (!hasCounts) return "Alta incertidumbre por bajas OUT masivas";
      return `Bajas OUT: ${gm.away || "Visita"} ${gm.away_out_count ?? 0} · ${gm.home || "Local"} ${gm.home_out_count ?? 0}`;
    };
    const outMassBadgeHtml = (gm) => {
      if (!gm || !gm.high_injury_uncertainty) return "";
      return `<span class="out-mass-badge" title="${esc(outMassTooltip(gm))}">OUT masivos</span>`;
    };
    const scoreStr = (d.status?.type || info.label);
    board.innerHTML = `
      <div class="cs-status ${info.kind}">${esc(scoreStr)} ${d.status?.clock ? "· " + esc(d.status.clock) : ""} ${frozen ? "· FROZEN" : ""} ${outMassBadgeHtml(g)}</div>
      <div class="cs-grid">
        ${teamBlock(g.away, teamFullName(g.away), g.away, "away")}
        <div class="cs-center">
          ${qn ? `<table class="rs-table"><tbody><tr><td>${rowA ? lsA.join("·") : "-"}</td></tr></tbody></table>` : ""}
          <div class="cs-score">${g.away_score ?? "-"}<span>:</span>${g.home_score ?? "-"}</div>
          ${qn ? `<div class="cs-quarters">${lsA.map((_,i)=>`<span>Q${i+1}</span>`).join("")}</div>` : ""}
        </div>
        ${teamBlock(g.home, teamFullName(g.home), g.home, "home")}
      </div>
      ${qn ? `<div class="cs-lines"><div class="cs-lrow"><span class="cs-lg">${esc(g.away)}</span>${lsA.map(v=>`<b>${v??"-"}</b>`).join("")}<b class="cs-tot">${g.away_score??"-"}</b></div><div class="cs-lrow"><span class="cs-lg">${esc(g.home)}</span>${lsH.map(v=>`<b>${v??"-"}</b>`).join("")}<b class="cs-tot">${g.home_score??"-"}</b></div></div>` : ""}
      ${g.home_win_prob != null ? `<div class="winbar"><div class="winbar-head"><span>${esc(g.away)} ${pct(1-g.home_win_prob)}</span><span>${esc(g.home)} ${pct(g.home_win_prob)}</span></div><div class="winbar-track"><i style="width:${Math.max(2,Math.min(98,(1-g.home_win_prob)*100))}%"></i></div></div>` : ""}
      ${lastPlay ? `<div class="rs-last"><span>${esc(lastPlay.clock ?? "")}</span> ${esc(lastPlay.text || "")}</div>` : ""}
      ${momentumSvg(d.plays)}`;

    const box = $("#rt-box");
    if (box) {
      const tables = (d.box || []).map(b => {
        const rows = (b.players || []).map(p => `
          <tr class="${p.onCourt ? "oncourt" : ""}">
            <td class="b-name">${p.onCourt ? '<i class="oc-dot"></i>' : ""}${esc(p.name || "")}</td>
            <td>${p.min ?? "-"}</td><td>${p.pts ?? "-"}</td><td>${p.reb ?? "-"}</td>
            <td>${p.ast ?? "-"}</td><td>${p.fg ?? "-"}</td><td>${p.pf ?? "-"}</td><td>${p.pm != null ? (p.pm>0?"+":"")+n(p.pm,0) : "-"}</td>
          </tr>`).join("");
        return `<div class="box-team"><h4>${esc(b.team || "")}</h4><table class="box-table"><thead><tr><th>Jugador</th><th>MIN</th><th>PTS</th><th>REB</th><th>AST</th><th>FG</th><th>PF</th><th>+/-</th></tr></thead><tbody>${rows}</tbody></table></div>`;
      }).join("");
      box.innerHTML = tables || '<div class="empty">Sin box score.</div>';
    }
    const plays = $("#rt-plays");
    if (plays) {
      const all = d.plays || [];
      const scoring = all.filter(p => /score|pts|three|free throw|layup|dunk|jump|steal/i.test(p.text || ""));
      const frag2 = document.createDocumentFragment();
      (state._playsScoring ? scoring : all).slice(0, 20).forEach(p => {
        const div = document.createElement("div");
        div.className = "rs-play";
        div.innerHTML = `<span>${esc(p.clock ?? "")}</span><b class="rp-t">${esc(p.text || "")}</b>${p.score ? `<span class="rp-s">${esc(p.score)}</span>` : ""}`;
        frag2.appendChild(div);
      });
      plays.innerHTML = `<div class="plays-filter"><button class="pf ${!state._playsScoring?"active":""}" data-pf="all">Todas</button><button class="pf ${state._playsScoring?"active":""}" data-pf="score">Anotaciones</button></div>`;
      const wrap = document.createElement("div");
      wrap.className = "rs-plays";
      wrap.appendChild(frag2);
      plays.appendChild(wrap);
    }
    const cmp = $("#rt-compare");
    if (cmp) {
      const rows = (g.markets || []).filter(r => r.market !== "ml" || r.odds);
      cmp.innerHTML = rows.length ? rows.map(r => {
        const line = r.line != null ? (r.market === "spread" ? sgn(r.line) : n(r.line,1)) : "—";
        const ev = r.ev_pct != null ? Number(r.ev_pct) : null;
        return `<div class="cmp-row"><span class="cmp-m">${esc(r.market_label || marketLabel(r.market))}</span><span class="cmp-s">${esc(r.label)}</span><span class="cmp-l">${line}</span><span class="cmp-ev ${ev>0?"pos":ev<0?"neg":""}">${ev!=null?sgn(ev,1,"%"):"—"}</span></div>`;
      }).join("") : '<div class="empty">Sin mercados.</div>';
    }
  }

  // ---- 3D tilt (GPU transform) ----
  document.addEventListener("mousemove", (e) => {
    const el = e.target.closest(".rz-center, .game-card");
    if (!el) return;
    const r = el.getBoundingClientRect();
    const px = (e.clientX - r.left) / r.width;
    const py = (e.clientY - r.top) / r.height;
    el.style.setProperty("--ry", ((px - 0.5) * 6).toFixed(2) + "deg");
    el.style.setProperty("--rx", ((0.5 - py) * 6).toFixed(2) + "deg");
    el.style.setProperty("--mx", (px * 100).toFixed(0) + "%");
    el.style.setProperty("--my", (py * 100).toFixed(0) + "%");
  }, { passive: true });
  document.addEventListener("mouseout", (e) => {
    const el = e.target.closest(".rz-center, .game-card");
    if (el && !el.contains(e.relatedTarget)) {
      el.style.setProperty("--rx", "0deg");
      el.style.setProperty("--ry", "0deg");
    }
  }, true);

  function momentumSvg(plays) {
    const pts = [];
    let cum = 0;
    (plays || []).slice(0, 10).reverse().forEach((p, i) => {
      const m = String(p.score || "").match(/(\d+)\s*[-–]\s*(\d+)/);
      if (m) cum = (parseInt(m[1]) - parseInt(m[2]));
      pts.push(`${(4 + i * (92 / 9)).toFixed(1)},${(17 - Math.max(-15, Math.min(15, cum)) * 0.9).toFixed(1)}`);
    });
    const last = (plays || [])[0];
    const mm = String(last?.score || "").match(/(\d+)\s*[-–]\s*(\d+)/);
    let cls = "";
    if (mm) cls = parseInt(mm[1]) >= parseInt(mm[2]) ? "pos" : "neg";
    return `<svg class="rs-momentum ${cls}" viewBox="0 0 100 34" preserveAspectRatio="none" role="img" aria-label="Impulso">
      <line class="mom-bg" x1="4" y1="17" x2="96" y2="17"/>
      <polyline class="mom-line" points="${pts.join(" ")}"/>
    </svg>`;
  }

  function renderTopPicks(games, dailyTop3) {
    const el = $("#top-picks");
    if (!el) return;
    const cnt = $("#top-picks-count");
    
    // Usar el Top 3 guardado (foto del día) si existe
    if (dailyTop3 && dailyTop3.length) {
      const top = dailyTop3.slice(0, 3);
      if (cnt) cnt.textContent = top.length;
      if (!top.length) {
        el.innerHTML = '<div class="empty">No hay picks con +EV claro hoy.</div>';
        return;
      }
      const frag = document.createDocumentFragment();
      top.forEach((c, i) => {
        const card = document.createElement("div");
        card.className = "tp-card";
        const odds = american(c.odds);
        card.innerHTML = `
          <span class="tp-rank">#${i + 1}</span>
          <div class="tp-main">
            <b class="tp-game">${esc(c.matchup || `${c.away} @ ${c.home}`)}</b>
            <span class="tp-pick">${esc(c.label || c.market_label || marketLabel(c.market))}</span>
          </div>
          <div class="tp-stats">
            <span class="tp-ev">EV ${sgn(c.ev_pct, 1, "%")}</span>
            <span class="tp-meta">prob ${pct(c.prob)} · cuota ${odds}</span>
          </div>`;
        frag.appendChild(card);
      });
      el.replaceChildren(frag);
      return;
    }
    
    // Fallback: cálculo en vivo (solo si no hay foto guardada)
    const cands = [];
    for (const g of (games || [])) {
      const info = statusInfo(g.status);
      if (info.kind === "live" || info.kind === "final") continue; // solo pre-partido
      for (const r of (g.markets || [])) {
        if (!r.odds || r.ev_pct == null) continue;
        const p = r.prob != null ? Number(r.prob) : 0;
        const imp = 1 / Number(r.odds);
        if (imp < 0.40 && p < 0.32) continue; // descarta long-shots sin fundamento
        cands.push({ ev: Number(r.ev_pct), g, r, p });
      }
    }
    cands.sort((a, b) => b.ev - a.ev);
    const seen = new Set();
    const top = [];
    for (const c of cands) {
      if (seen.has(c.g.game_id)) continue; // 1 pick por partido
      seen.add(c.g.game_id);
      top.push(c);
      if (top.length >= 3) break;
    }
    if (cnt) cnt.textContent = top.length;
    if (!top.length) {
      el.innerHTML = '<div class="empty">No hay picks con +EV claro hoy.</div>';
      return;
    }
    const frag = document.createDocumentFragment();
    top.forEach((c, i) => {
      const card = document.createElement("div");
      card.className = "tp-card";
      const odds = american(c.r.odds);
      card.innerHTML = `
        <span class="tp-rank">#${i + 1}</span>
        <div class="tp-main">
          <b class="tp-game">${esc(c.g.away)} @ ${esc(c.g.home)}</b>
          <span class="tp-pick">${esc(c.r.label || c.r.market_label || marketLabel(c.r.market))}</span>
        </div>
        <div class="tp-stats">
          <span class="tp-ev">EV ${sgn(c.ev, 1, "%")}</span>
          <span class="tp-meta">prob ${pct(c.p)} · cuota ${odds}</span>
        </div>`;
      frag.appendChild(card);
    });
    el.replaceChildren(frag);
  }

  function renderDreamParley(games) {
    const el = $("#dream-parley");
    if (!el) return;
    const cnt = $("#dream-count");
    // Foto persistida del día (no se vacía al iniciar/terminar los juegos).
    const saved = state.data?.daily_parlay?.parley_6;
    if (Array.isArray(saved) && saved.length) {
      const legs = saved.slice(0, 6);
      if (cnt) cnt.textContent = legs.length;
      let combOdds = 1, combProb = 1;
      for (const c of legs) {
        if (c.odds) combOdds *= Number(c.odds);
        if (c.prob != null) combProb *= Number(c.prob);
      }
      const rows = legs.map((c, i) => `
        <div class="dream-leg">
          <span class="dream-rank">${i + 1}</span>
          <span class="dream-game">${esc(c.matchup || "—")}</span>
          <span class="dream-pick">${esc(c.label || marketLabel(c.market))}</span>
          <span class="dream-odds">${c.odds ? american(c.odds) : "—"}</span>
        </div>`).join("");
      el.innerHTML = `
        <div class="dream-summary">
          <span>Cuota total <b>${american(combOdds)}</b></span>
          <span>Prob. conjunta <b>${pct(combProb)}</b></span>
          <span>Jugadas <b>${legs.length}</b></span>
        </div>
        <div class="dream-legs">${rows}</div>
        <div class="dream-note">Parley de fantasía (6 selecciones, 1 por partido). Alto riesgo; solo con fines de simulación.</div>`;
      return;
    }
    const cands = [];
    for (const g of (games || [])) {
      const info = statusInfo(g.status);
      if (info.kind === "live" || info.kind === "final") continue;
      // Take ALL markets with +EV from each game (up to 2 per game: Total + best Side)
      const gamePicks = [];
      for (const r of (g.markets || [])) {
        if (!r.odds || r.ev_pct == null) continue;
        const p = r.prob != null ? Number(r.prob) : 0;
        const imp = 1 / Number(r.odds);
        if (imp < 0.40 && p < 0.32) continue;
        gamePicks.push({ ev: Number(r.ev_pct), r, p });
      }
      // Sort by EV and take up to 2 per game: prefer Total + best Side (Spread/ML)
      gamePicks.sort((a, b) => b.ev - a.ev);
      const seenMarkets = new Set();
      for (const pick of gamePicks) {
        const market = pick.r.market;
        // Allow Total + one Side (Spread or ML)
        if (market === "total" || (market !== "total" && !seenMarkets.has("side"))) {
          if (market === "spread" || market === "ml") seenMarkets.add("side");
          cands.push({ ev: pick.ev, g, r: pick.r, p: pick.p });
        }
        if (seenMarkets.has("total") && seenMarkets.has("side")) break;
      }
    }
    cands.sort((a, b) => b.ev - a.ev);
    const top = cands.slice(0, 6); // 6 jugadas (1 por partido)
    if (cnt) cnt.textContent = top.length;
    if (top.length < 2) {
      el.innerHTML = '<div class="empty">Se necesitan al menos 6 partidos con +EV para el parley soñador.</div>';
      return;
    }
    let combOdds = 1, combProb = 1, allOdds = true;
    for (const c of top) {
      combOdds *= Number(c.r.odds);
      combProb *= c.p;
    }
    const rows = top.map((c, i) => `
      <div class="dream-leg">
        <span class="dream-rank">${i + 1}</span>
        <span class="dream-game">${esc(c.g.away)} @ ${esc(c.g.home)}</span>
        <span class="dream-pick">${esc(c.r.label || marketLabel(c.r.market))}</span>
        <span class="dream-odds">${american(c.r.odds)}</span>
      </div>`).join("");
    el.innerHTML = `
      <div class="dream-summary">
        <span>Cuota total <b>${american(combOdds)}</b></span>
        <span>Prob. conjunta <b>${pct(combProb)}</b></span>
        <span>Jugadas <b>${top.length}</b></span>
      </div>
      <div class="dream-legs">${rows}</div>
      <div class="dream-note">Parley de fantasía (6 selecciones, 1 por partido). Alto riesgo; solo con fines de simulación.</div>`;
  }

  function isAuditablePick(p) {
    if (!p) return false;
    if (p.informational === true) return false;
    const label = String(p.label || "");
    if (label.includes("EV atípico / Revisión")) return false;
    return true;
  }

  function renderGames(games) {
    const filtered = (games||[]).filter(g => {
      if (state.gameFilter === "ev") return g.best_ev != null && Number(g.best_ev) > 5;
      if (state.gameFilter === "conf") return (g.home_win_prob >= 0.65 || g.home_win_prob <= 0.35);
      return true;
    });
    // Filtro de nivel pick: cuando pickFilter === "AUDITABLE", excluye picks
    // informational o con etiqueta "EV atípico / Revisión" (no altera el juego,
    // solo qué selecciones se muestran dentro de cada tarjeta).
    const viewGames = state.pickFilter === "AUDITABLE"
      ? filtered.map(g => ({ ...g, two_picks: (g.two_picks || []).filter(isAuditablePick) }))
      : filtered;
    const cnt = $("#game-count");
    if (cnt) cnt.textContent = filtered.length;
    const list = $("#game-list");
    if (!list) return;

    if (!filtered.length) {
      let emptyMsg = "Sin partidos programados para esta fecha";
      if (state.gameFilter === "ev") emptyMsg = "Sin partidos con +EV > 5%";
      if (state.gameFilter === "conf") emptyMsg = "Sin partidos con alta confianza";
      list.innerHTML = `<div class="empty">${esc(emptyMsg)}</div>`;
      return;
    }

    const tpl = document.getElementById("game-card-tpl");
    if (!tpl) {
      const t = document.createElement("template");
      t.id = "game-card-tpl";
      t.innerHTML = `
        <article class="game-card" data-id="" role="listitem">
          <div class="gc-head">
            <span class="gc-time"></span>
            <span class="gc-date"></span>
            <span class="out-mass-badge" hidden>OUT masivos</span>
            <span class="gc-status"></span>
          </div>
          <div class="team-row away" data-side="away">
            <img class="team-logo" alt="" loading="lazy">
            <div class="team-info"><span class="team-abbr"></span><span class="team-name"></span></div>
            <span class="team-record"></span>
            <span class="odds-cell spread"></span>
            <span class="odds-cell ml"></span>
            <span class="odds-cell total"></span>
            <span class="team-score"></span>
          </div>
          <div class="team-row home" data-side="home">
            <img class="team-logo" alt="" loading="lazy">
            <div class="team-info"><span class="team-abbr"></span><span class="team-name"></span></div>
            <span class="team-record"></span>
            <span class="odds-cell spread"></span>
            <span class="odds-cell ml"></span>
            <span class="odds-cell total"></span>
            <span class="team-score"></span>
          </div>
          <div class="gc-total">
            <label>TOTAL OFICIAL O/U</label>
            <span class="total-val"></span>
          </div>
          <div class="gc-pick" hidden></div>
          <div class="gc-no-picks" hidden></div>
          <div class="gc-context"></div>
          <div class="gc-actions">
            <button class="gc-action details" type="button">Detalles</button>
            <button class="gc-action parlay" type="button">+ Parley</button>
            <button class="gc-action reanalyze" type="button" data-id="">Reanalizar</button>
          </div>
          <div class="gc-quick" hidden></div>
          <div class="gc-settlement"></div>
        </article>`;
      document.body.appendChild(t);
    }

    const frag = document.createDocumentFragment();
    for (const g of viewGames) {
      let info = statusInfo(g.status);
      if (info.kind === "scheduled" && ((g.home_score || 0) > 0 || (g.away_score || 0) > 0)) {
        info = { kind: "live", label: "EN VIVO", cls: "live" };
      } else if (info.kind === "scheduled") {
        const _stMs = Date.parse(g.start_time_utc || g.start_time || "");
        if (!Number.isNaN(_stMs) && Date.now() - _stMs > 5 * 60000) {
          info = { ...info, label: "Inicio inminente" };
        }
      }
      const frozen = info.kind === "live" || info.kind === "final";
      const hasSpread = g.spread_line != null;
      const hasTotal = g.total_line != null;
      const hasMl = g.ml_home_odds != null || g.ml_away_odds != null;
      
      // Calcular probOver/probUnder desde los mercados del partido
      const getProbOver = (markets) => {
        const m = (markets || []).find(m => m.market === "total" && m.selection === "over");
        return m?.prob ?? null;
      };
      const getProbUnder = (markets) => {
        const m = (markets || []).find(m => m.market === "total" && m.selection === "under");
        return m?.prob ?? null;
      };
      const probOver = getProbOver(g.markets);
      const probUnder = getProbUnder(g.markets);
      
      const node = tpl.content.cloneNode(true);
      const card = node.querySelector(".game-card");
      card.dataset.id = g.game_id;
      const reBtn = card.querySelector(".gc-action.reanalyze");
      if (reBtn) reBtn.dataset.id = g.game_id;
      if (state.data?.mobile_snapshot) {
        card.querySelectorAll(".gc-action").forEach((button) => { button.disabled = true; });
      }
      if (g.game_id === state.gameId) card.classList.add("selected");
      if (state.compactView) card.classList.add("compact");

      card.querySelector(".gc-time").textContent = clockText(g);
      card.querySelector(".gc-date").textContent = shortDate(g.date);
      const st = card.querySelector(".gc-status");
      st.textContent = info.label;
      st.className = `gc-status ${info.kind}`;
      const outBadge = card.querySelector(".out-mass-badge");
      if (outBadge) {
        const showOut = Boolean(g.high_injury_uncertainty);
        outBadge.hidden = !showOut;
        if (showOut) {
          const hasCounts = g.home_out_count != null || g.away_out_count != null;
          outBadge.title = hasCounts
            ? `Bajas OUT: ${g.away || "Visita"} ${g.away_out_count ?? 0} · ${g.home || "Local"} ${g.home_out_count ?? 0}`
            : "Alta incertidumbre por bajas OUT masivas";
        } else {
          outBadge.removeAttribute("title");
        }
      }
      const showScore = info.kind === "live" || info.kind === "final";
      // Reloj/periodo prominente en vivo (estilo CBS)
      const timeEl = card.querySelector(".gc-time");
      if (info.kind === "live") {
        timeEl.textContent = `${g.period ? "Q" + g.period : "EN VIVO"}${g.clock ? " · " + g.clock : ""}`;
      } else {
        timeEl.textContent = clockText(g);
      }

      // Away team
      const awayRow = card.querySelector('[data-side="away"]');
      awayRow.querySelector(".team-logo").src = teamLogo(g.away);
      awayRow.querySelector(".team-logo").alt = g.away;
      awayRow.querySelector(".team-abbr").textContent = g.away;
      awayRow.querySelector(".team-name").textContent = teamFullName(g.away);
      awayRow.querySelector(".team-record").textContent = (g.away_wins + g.away_losses) > 0 ? `${g.away_wins}-${g.away_losses}` : "—";
      const aSpread = awayRow.querySelector(".odds-cell.spread");
      aSpread.innerHTML = `<label>SPR</label><b>${hasSpread ? `${g.away} ${sgn(-g.spread_line)}` : "Sin línea"}</b>${(g.spread_away_odds ?? g.spread_odds) ? `<i class="odds">${american(g.spread_away_odds ?? g.spread_odds)}</i>` : ""}`;
      if (hasSpread) aSpread.classList.add("has-line");
      const aMl = awayRow.querySelector(".odds-cell.ml");
      aMl.innerHTML = g.ml_away_odds != null
        ? `<label>ML</label><b>${american(g.ml_away_odds)}</b>`
        : `<label>ML</label><b class="odds-pending">Línea pendiente</b>`;
      if (g.ml_away_odds != null) aMl.classList.add("has-line");
      const aScore = awayRow.querySelector(".team-score");
      aScore.textContent = showScore ? (g.away_score ?? "") : "";
      aScore.style.display = showScore ? "block" : "none";

      // Home team
      const homeRow = card.querySelector('[data-side="home"]');
      homeRow.querySelector(".team-logo").src = teamLogo(g.home);
      homeRow.querySelector(".team-logo").alt = g.home;
      homeRow.querySelector(".team-abbr").textContent = g.home;
      homeRow.querySelector(".team-name").textContent = teamFullName(g.home);
      homeRow.querySelector(".team-record").textContent = (g.home_wins + g.home_losses) > 0 ? `${g.home_wins}-${g.home_losses}` : "—";
      const hSpread = homeRow.querySelector(".odds-cell.spread");
      hSpread.innerHTML = `<label>SPR</label><b>${hasSpread ? `${g.home} ${sgn(g.spread_line)}` : "Sin línea"}</b>${(g.spread_home_odds ?? g.spread_odds) ? `<i class="odds">${american(g.spread_home_odds ?? g.spread_odds)}</i>` : ""}`;
      if (hasSpread) hSpread.classList.add("has-line");
      const hMl = homeRow.querySelector(".odds-cell.ml");
      hMl.innerHTML = g.ml_home_odds != null
        ? `<label>ML</label><b>${american(g.ml_home_odds)}</b>`
        : `<label>ML</label><b class="odds-pending">Línea pendiente</b>`;
      if (g.ml_home_odds != null) hMl.classList.add("has-line");
      // Total (away row)
      const aTotal = awayRow.querySelector(".odds-cell.total");
      const totalPickRow = (g.two_picks || []).find(p => p.market === "total");
      const totalSelSide = (g.total_pick && g.total_pick.selection) || (totalPickRow && totalPickRow.selection) || ((probOver || 0) >= (probUnder || 0) ? "over" : "under");
      const totalSideLabel = hasTotal ? String(totalSelSide).toUpperCase() : "Sin línea";
      const ouSideAway = totalSideLabel;
      aTotal.innerHTML = !hasTotal
        ? `<label>O/U</label><b>Sin línea</b>`
        : (g.total_odds != null
          ? `<label>O/U</label><b>${ouSideAway}</b><i class="odds">${american(g.total_odds)}</i>`
          : `<label>O/U</label><b class="odds-pending">Línea pendiente</b>`);
      if (hasTotal) aTotal.classList.add("has-line");
      // Total (home row)
      const hTotal = homeRow.querySelector(".odds-cell.total");
      const ouSideHome = totalSideLabel;
      hTotal.innerHTML = !hasTotal
        ? `<label>O/U</label><b>Sin línea</b>`
        : (g.total_odds != null
          ? `<label>O/U</label><b>${ouSideHome}</b><i class="odds">${american(g.total_odds)}</i>`
          : `<label>O/U</label><b class="odds-pending">Línea pendiente</b>`);
      if (hasTotal) hTotal.classList.add("has-line");
      const hScore = homeRow.querySelector(".team-score");
      hScore.textContent = showScore ? (g.home_score ?? "") : "";
      hScore.style.display = showScore ? "block" : "none";

      // Total
      const totalEl = card.querySelector(".gc-total .total-val");
      totalEl.innerHTML = ` <b>${hasTotal ? n(g.total_line,1) : "Sin línea"}</b>${g.total_odds ? `<span class="odds">${american(g.total_odds)}</span>` : ""}`;

      // Pick (2 principales: lado + total) — desplegable con flechita
      const gcPick = card.querySelector(".gc-pick");
      const twoPicks = g.two_picks || [];
      if (twoPicks.length > 0) {
        gcPick.hidden = false;
        gcPick.classList.toggle("locked", !!g.pick_locked);
        const open = state.expanded.has(g.game_id) || densityState.nba === "expanded";
        const totalPick = twoPicks.find(p => p.market === "total");
        const sidePick = twoPicks.find(p => p.market !== "total");
        const orderedPicksRaw = [totalPick, sidePick].filter(Boolean);
        const posPicksGc = orderedPicksRaw.filter((p) => p.ev_pct != null && Number(p.ev_pct) > 0);
        const orderedPicks = posPicksGc.length === 1 ? posPicksGc : orderedPicksRaw;
        const pickSummary = totalPick && sidePick ? "Alta/Baja + Lado" : totalPick ? "Alta/Baja" : "Lado";
          const rows = orderedPicks.map(p => {
            const isTotal = p.market === "total";
            const marketLabel = p.market === "total" ? "TOTAL" : (p.market === "spread" ? "SPREAD" : (p.market === "ml" ? "ML" : String(p.market || "").toUpperCase()));
            const labelText = String(p.label || "");
            const lineNum = p.line != null ? n(p.line,1) : null;
            const lineSuffix = (lineNum != null && !labelText.includes(lineNum)) ? ` ${lineNum}` : "";
            const labelWords = labelText.split(/\s+/).filter(Boolean);
            const selMain = labelWords[0] || marketLabel;
            const selSecondary = [labelWords.slice(1).join(" "), lineSuffix.trim()].filter(Boolean).join(" ");
            const selectionHtml = `<span class="gc-pick-selection"><span class="gc-pick-sel-main">${esc(selMain)}</span>${selSecondary ? ` <span class="gc-pick-sel-line">${esc(selSecondary)}</span>` : ""}</span>`;
            const prob = p.prob != null ? `<span class="gc-pick-prob">Prob ${pct(p.prob, 1)}</span>` : "";
            const evCls = p.ev_pct == null ? "ev-missing" : (p.ev_pct > 0 ? "ev-pos" : "ev-neg");
            const ev = p.data_complete === false ? `<span class="gc-pick-ev ev-missing">Sin base</span>` : (p.ev_pct != null ? `<span class="gc-pick-ev ${evCls}">EV ${sgn(p.ev_pct,1,"%")}</span>` : `<span class="gc-pick-ev ev-missing">EV pendiente</span>`);
            const valueBadge = p.ev_pct != null && p.ev_pct > 5 && p.ev_pct < 15 ? `<span class="value-badge">VALUE</span>` : "";
            const reanalyzeBadge = p.reanalyze_reason ? `<span class="reanalyze-badge" title="${esc(String(p.reanalyze_reason))}">Reanalizado</span>` : "";
            const reason = p.reason ? `<span class="gc-pick-reason">${esc(p.reason)}</span>` : "";
            const alt = (!isTotal && p.alt_market_ev_pct != null) ? `<span class="gc-pick-alt">Alt: ${esc(String(p.alt_market || "").toUpperCase())} ${sgn(p.alt_market_ev_pct, 1, "%")}</span>` : "";
            const resTxt = (p.result_label && p.result_label !== "Pendiente") ? `<span class="gc-pick-result rs-${p.settlement_status || "pending"}">${esc(p.result_label)}</span>` : "";
          return `
            <div class="gc-pick-row ${isTotal ? "gc-pick-total" : "gc-pick-side"}">
              <div class="gc-pick-left">
                <span class="gc-pick-type">${isTotal ? "ALTA / BAJA · TOTAL" : marketLabel}${(p.ev_pct != null && Number(p.ev_pct) <= 0) ? " · Informativo (-EV)" : ""}</span>
                ${selectionHtml}
              </div>
              <div class="gc-pick-nums pick-right">${prob}${ev}${valueBadge}${reanalyzeBadge}${alt}${resTxt}</div>
              ${reason}
            </div>`;
        }).join("");
        // Tendencias equipo (L10 del partido)
        const covers = g.covers || {};
        const hTrend = teamTrend(covers, g.home);
        const aTrend = teamTrend(covers, g.away);
        gcPick.innerHTML = `
          <button class="gc-expand" data-id="${g.game_id}" aria-expanded="${open}" type="button">
                <span class="exp-arrow">${open?"▲":"▼"}</span> ${orderedPicks.some((p) => p.ev_pct != null && Number(p.ev_pct) > 0) ? `${orderedPicks.length} pick${orderedPicks.length !== 1 ? "s" : ""}` : "Sin picks +EV"} · ${pickSummary}${orderedPicks.some((p) => p.frozen) ? " · Congelado" : ""}
          </button>
          <div class="gc-picks-panel" data-id="${g.game_id}" ${open?"":"hidden"}>
            <div class="gc-trends">
              <div class="gc-trend"><span class="t-team">${esc(g.away)}</span>${aTrend}</div>
              <div class="gc-trend"><span class="t-team">${esc(g.home)}</span>${hTrend}</div>
            </div>
            <div class="gc-pick-list">${rows.length > 0 ? rows : state.pickFilter === "AUDITABLE" ? '<div class="gc-pick-empty">Sin picks auditables</div>' : '<div class="gc-pick-empty">Sin picks</div>'}</div>
            ${sidePick ? "" : `<div class="gc-pick-optional-empty">Sin pick de ML/Spread</div>`}
          </div>`;
      } else {
        gcPick.hidden = true;
        gcPick.innerHTML = "";
        const gcNoPicks = card.querySelector(".gc-no-picks");
        if (gcNoPicks) {
          const outInj = (g.injuries || []).filter((inj) => ["out", "doubtful", "injured reserve", "suspended"].includes(String(inj.status || "").toLowerCase()));
          const nOut = outInj.length || (g.injuries || []).length;
          gcNoPicks.textContent = g.frozen_missing
            ? (g.frozen_reason || "Sin pick congelado registrado")
            : `Sin picks disponibles${nOut ? ` · Bajas: ${nOut} OUT` : ""}`;
          gcNoPicks.hidden = false;
        }
      }

      // Context
      const ctxParts = [];
      if (info.kind !== "scheduled") ctxParts.push(info.label);
      if (g.home_b2b || g.away_b2b) ctxParts.push(`B2B: ${g.away_b2b?g.away:""}${g.away_b2b&&g.home_b2b?" / ":""}${g.home_b2b?g.home:""}`);
      if (!frozen && g.best_ev != null && Number(g.best_ev) > 0) ctxParts.push(`+EV ${sgn(g.best_ev,1,"%")}`);
      const ctxEl = card.querySelector(".gc-context");
      ctxEl.textContent = ctxParts.join("  ·  ");
      ctxEl.style.display = ctxParts.length ? "block" : "none";

      // Settlement
      const setEl = card.querySelector(".gc-settlement");
      if (info.kind === "final" && g.settlement?.settled) {
        const twoPicks = g.two_picks || [];
        const settledPicks = twoPicks.filter(p => p.result !== undefined && p.result !== null);
        const hits = settledPicks.filter(p => p.result === "hit").length;
        const evaluated = settledPicks.length;
        const picksHtml = settledPicks.map(p => {
          const marketLabel = p.market === "total" ? "O/U" : (p.market === "spread" ? "SPREAD" : (p.market === "ml" ? "ML" : p.market.toUpperCase()));
          const resultIcon = p.result === "hit" ? "✅" : p.result === "miss" ? "❌" : p.result === "push" ? "➖" : "⏳";
          return `<div class="gc-settle-row"><span class="gc-settle-label">${marketLabel}</span><span class="gc-settle-value">${esc(p.label || "—")} ${resultIcon}</span></div>`;
        }).join("");
        setEl.innerHTML = `<div class="gc-settle-header">${hits}/${evaluated} aciertos</div>${picksHtml}`;
        setEl.style.display = "block";
      } else {
        setEl.style.display = "none";
      }

      // Actions
      card.querySelector(".details").dataset.id = g.game_id;
      card.querySelector(".parlay").dataset.id = g.game_id;

      // Panel inline persistente (toggle) — se re-abre tras cada render.
      const quick = card.querySelector(".gc-quick");
      if (quick) {
        if (state.quickOpen != null && String(state.quickOpen) === String(g.game_id)) {
          const game = (state.data?.games || []).find(x => String(x.game_id) === String(g.game_id)) || g;
          quick.innerHTML = `<div class="gc-quick-head"><b>Resumen rápido</b><button type="button" class="gc-quick-close" aria-label="Cerrar">×</button></div>${buildQuickCards(game)}`;
          quick.hidden = false;
        } else {
          quick.hidden = true;
          quick.innerHTML = "";
        }
      }

      frag.appendChild(node);
    }
    list.replaceChildren(frag);
  }

  // Event delegation for game list
  $("#game-list")?.addEventListener("click", (e) => {
    const closeBtn = e.target.closest(".gc-quick-close");
    if (closeBtn) {
      state.quickOpen = null;
      const q = closeBtn.closest(".gc-quick");
      if (q) q.hidden = true;
      e.stopPropagation();
      return;
    }
    const btn = e.target.closest(".gc-action");
    if (btn) {
      const id = btn.dataset.id;
      if (btn.classList.contains("details")) {
        state.gameId = id;
        state.detailTab = "analysis";
        switchDetailTab("analysis");
        getState();
      } else if (btn.classList.contains("parlay")) {
        handleParlayAdd(id);
      } else if (btn.classList.contains("reanalyze")) {
        handleReanalyze(id);
      }
      e.stopPropagation();
      return;
    }
    const card = e.target.closest(".game-card");
    if (card && !e.target.closest(".odds-cell, .gc-quick")) {
      state.gameId = card.dataset.id;
      getState();
    }
  });

  async function handleReanalyze(gameId) {
    const btn = document.querySelector(`.gc-action.reanalyze[data-id="${gameId}"]`);
    const prev = btn ? btn.textContent : "Reanalizar";
    try {
      btn.textContent = "Reanalizando…";
      btn.disabled = true;
      const r = await fetch(apiPath("/api/reanalyze"), {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({game_id: gameId, reason: "manual_ui"}),
      });
      const json = await r.json().catch(() => ({}));
      if (r.status === 429) {
        showToast(`Reanálisis en cooldown: ${json.message || "espera un momento"}`);
      } else if (json.status === "source_unavailable") {
        showToast(`Sin datos de fuente: ${json.message || "reintenta más tarde"}`);
      } else if (json.status === "no_change") {
        showToast("Sin cambios reales; picks sin modificar");
      } else if (json.status === "updated") {
        showToast("Partido reanalizado · picks actualizados");
        await getState();
      } else {
        showToast(`Respuesta: ${json.status || r.status}`);
      }
    } catch (err) {
      showToast("Error al reanalizar: " + (err && err.message ? err.message : err));
    } finally {
      if (btn) { btn.textContent = prev; btn.disabled = false; }
    }
  }

  function showToast(msg) {
    const el = document.createElement("div");
    el.textContent = msg;
    el.className = "reanalyze-toast";
    el.style.cssText = "position:fixed;left:50%;top:10px;transform:translateX(-50%);z-index:2000;background:#111;color:#fff;padding:6px 10px;border-radius:4px;font-size:12px;opacity:0;transition:opacity .25s;pointer-events:none;white-space:nowrap;";
    document.body.appendChild(el);
    requestAnimationFrame(() => { el.style.opacity = "1"; });
    setTimeout(() => { el.style.opacity = "0"; setTimeout(() => el.remove(), 300); }, 2200);
  }

  async function handleParlayAdd(gameId) {
    const g = state.data?.selected;
    if (g && g.markets) {
      const top = g.markets
        .filter(r => r.odds && r.ev_pct != null)
        .sort((a,b) => Number(b.ev_pct) - Number(a.ev_pct))
        .slice(0, 2);
      for (const p of top) {
        const leg = {
          uid: `${g.game_id}:${p.key}`, game_id: g.game_id,
          game_label: `${g.away} @ ${g.home}`,
          market: p.market, selection: p.selection,
          market_label: p.market_label || marketLabel(p.market),
          label: p.label, prob: p.prob, odds: p.odds,
          line: p.line, ev_pct: p.ev_pct,
        };
        if (!state.legs.some(l => l.uid === leg.uid)) state.legs.push(leg);
      }
      renderLegs();
      calculateParlay();
    }
    state.detailTab = "parlay";
    switchDetailTab("parlay");
  }

  function renderMatchSummary(g) {
    const el = $("#match-summary");
    if (!el) return;
    const info = statusInfo(g.status);
    const homeProb = Number(g.probabilities?.ml_home || 0.5);
    const awayProb = Number(g.probabilities?.ml_away || (1 - homeProb));
    const winner = homeProb >= awayProb ? g.home : g.away;
    const winProb = Math.max(homeProb, awayProb);
    const proj = g.projection || {};

    el.innerHTML = `
      <div class="ms-teams">
        <div class="ms-team away">
          <img class="team-logo" src="${teamLogo(g.away)}" alt="${esc(g.away)}">
          <b>${esc(teamFullName(g.away))}</b>
          <small>${esc(g.away)}</small>
        </div>
        <div class="ms-score">
          ${info.kind === "scheduled" ? `<div class="ms-time">${clockText(g)}</div>` : `<span>${g.away_score??"—"}</span><span class="sep">:</span><span>${g.home_score??"—"}</span>`}
          <div style="font-size:9px;color:var(--muted);margin-top:2px">${esc(info.label)} · ${shortDate(g.date)}</div>
          ${g.high_injury_uncertainty ? `<div style="margin-top:4px"><span class="out-mass-badge" title="${esc((g.home_out_count != null || g.away_out_count != null) ? `Bajas OUT: ${g.away || "Visita"} ${g.away_out_count ?? 0} · ${g.home || "Local"} ${g.home_out_count ?? 0}` : "Alta incertidumbre por bajas OUT masivas")}">OUT masivos</span></div>` : ""}
        </div>
        <div class="ms-team home">
          <img class="team-logo" src="${teamLogo(g.home)}" alt="${esc(g.home)}">
          <b>${esc(teamFullName(g.home))}</b>
          <small>${esc(g.home)}</small>
        </div>
      </div>
      <div class="ms-prob">
        <div class="ms-prob-head">
          <span>Proyección: ${esc(winner)} ${pct(winProb)}</span>
          <b>${n(proj.away_pts)}-${n(proj.home_pts)}</b>
        </div>
        <div class="prob-track"><i style="width:${Math.max(1,Math.min(99,winProb*100))}%"></i></div>
      </div>
      ${g.pick_label ? `<div style="margin-top:8px;padding:8px 10px;border-radius:6px;background:var(--cyan-dim);display:flex;align-items:center;gap:8px">
        <span style="font-size:8px;font-weight:700;color:var(--cyan);white-space:nowrap">${g.pick_locked?"PICK FIJO":"PICK"}</span>
        <b style="flex:1;min-width:0;font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(g.pick_label)}</b>
        <span style="font-size:9px;color:var(--faint)">${esc(g.pick_confidence||"")}</span>
      </div>` : ""}`;
  }

  function renderAnalysis(g) {
    const proj = g.projection || {};
    const probs = g.probabilities || {};
    const markets = g.markets || [];

    // Metrics
    const metrics = [
      { label:"POSICIONES", value:n(proj.possessions) },
      { label:"MARGEN ESP.", value:sgn(proj.exp_margin) },
      { label:"TOTAL ESP.", value:n(proj.exp_total,1) },
      { label:"EF. LOCAL", value:n(proj.home_ortg_adj) },
      { label:"EF. VISITA", value:n(proj.away_ortg_adj) },
      { label:"ML LOCAL", value:pct(probs.ml_home) },
      { label:"ML VISITA", value:pct(probs.ml_away) },
      { label:"OVER PROB", value:pct(probs.over) },
    ];
    const mEl = $("#team-metrics");
    if (mEl) mEl.innerHTML = metrics.map(m => `
      <div class="metric"><label>${esc(m.label)}</label><b>${esc(m.value)}</b></div>`).join("");

    // Why list
    const why = [];
    if (proj.exp_margin != null) {
      const fav = proj.exp_margin >= 0 ? g.home : g.away;
      why.push(`El modelo proyecta a <b>${esc(fav)}</b> como favorito por <b>${Math.abs(proj.exp_margin).toFixed(1)}</b> pts.`);
    }
    if (proj.exp_total != null && g.total_line != null) {
      const diff = proj.exp_total - g.total_line;
      why.push(`Total proyectado <b>${proj.exp_total.toFixed(1)}</b> vs línea <b>${g.total_line}</b> (Δ ${sgn(diff,1)}).`);
    }
    if (g.home_b2b || g.away_b2b) {
      why.push(`⚡ B2B: ${g.away_b2b?g.away:""}${g.away_b2b&&g.home_b2b?" / ":""}${g.home_b2b?g.home:""}`);
    }
    const wEl = $("#why-list");
    if (wEl) wEl.innerHTML = why.length ? why.map(t => `<div class="why-item"><b>${t.split("·")[0].replace(/<[^>]+>/g,"").trim()}</b>${t.includes("·")?t.substring(t.indexOf("·")+1).trim():""}</div>`).join("") : "";

    // Quick analysis (ML / Spread / O/U)
    renderQuickAnalysis(g);
    // Compare
    renderCompare(g);
    // Covers modules
    renderCovers(g);
    // Picks
    renderPicks(g);
    // Market table
    renderMarketTable(g);
  }

  function buildQuickCards(g) {
    const info = statusInfo(g.status);
    const frozen = info.kind === "live" || info.kind === "final";
    const proj = g.projection || {};
    const expTotal = (proj.exp_total != null) ? Number(proj.exp_total)
      : (g.total != null ? Number(g.total) : null);
    // Fuente ÚNICA: picks del motor (detalle) o campos del motor en la tarjeta.
    const picks = (g.primary_picks && g.primary_picks.length) ? g.primary_picks : (g.picks || []);
    const pickOf = (market) => picks.find(p => String(p.market) === market) || null;

    const card = (tag, cls, main, sub) => `
      <div class="qa-card ${cls}">
        <div class="qa-tag">${tag}</div>
        <div class="qa-main">${main}</div>
        <div class="qa-sub">${sub}</div>
      </div>`;

    // --- Moneyline ---
    let mlMain, mlSub, mlCls = frozen ? "frozen" : "";
    const mlPick = pickOf("ml");
    if (mlPick) {
      const team = mlPick.selection === "home" ? g.home : g.away;
      const prob = mlPick.probability != null ? Number(mlPick.probability) : null;
      mlMain = `${esc(team)} <span class="qa-conf">${prob != null ? pct(prob) : "—"}</span>`;
      mlSub = `Cuota ${mlPick.odds ? american(mlPick.odds) : "—"}`;
    } else if (g.home_win_prob != null) {
      const homeFav = Number(g.home_win_prob) >= 0.5;
      const team = homeFav ? g.home : g.away;
      const prob = homeFav ? Number(g.home_win_prob) : 1 - Number(g.home_win_prob);
      const odds = homeFav ? (g.odds_ml_home ?? g.ml_home_odds) : (g.odds_ml_away ?? g.ml_away_odds);
      mlMain = `${esc(team)} <span class="qa-conf">${pct(prob)}</span>`;
      mlSub = `Cuota ${odds ? american(odds) : "—"}`;
    } else {
      mlMain = g.pick_label ? esc(g.pick_label) : "Sin pick del motor";
      mlSub = "—";
    }

    // --- Spread ---
    let spMain, spSub, spCls = "";
    const spPick = pickOf("spread");
    if (spPick) {
      spMain = esc(spPick.label || "Spread");
      const dm = spPick.model_delta != null ? Number(spPick.model_delta) : null;
      spSub = dm != null ? `Δ modelo ${sgn(dm,1)}` : (spPick.line != null ? `Línea ${sgn(Number(spPick.line))}` : "—");
      spCls = dm != null && dm > 0 ? "pos" : dm != null && dm < 0 ? "neg" : "";
    } else if (g.spread_line != null) {
      const homeSide = (g.spread_delta == null) || (Number(g.spread_delta) >= 0);
      const team = homeSide ? g.home : g.away;
      const lineShown = homeSide ? Number(g.spread_line) : -Number(g.spread_line);
      spMain = `${esc(team)} ${sgn(lineShown)}`;
      spSub = g.spread_delta != null ? `Δ modelo ${sgn(Number(g.spread_delta),1)}` : "—";
      spCls = g.spread_delta != null && Number(g.spread_delta) > 0 ? "pos" : g.spread_delta != null && Number(g.spread_delta) < 0 ? "neg" : "";
    } else {
      spMain = "Sin línea";
      spSub = "—";
    }

    // --- Total O/U ---
    let ouMain, ouSub, ouCls = "";
    const ouPick = pickOf("total");
    if (ouPick) {
      const side = ouPick.selection === "over" ? "ALTA" : ouPick.selection === "under" ? "BAJA" : (ouPick.selection || "").toUpperCase();
      const line = ouPick.line != null ? Number(ouPick.line) : (g.total_line != null ? Number(g.total_line) : null);
      const delta = (line != null && expTotal != null) ? +(expTotal - line).toFixed(1) : null;
      ouCls = side === "ALTA" ? "pos" : side === "BAJA" ? "neg" : "";
      ouMain = `${side ? `<span class="qa-ou ${ouCls}">${side}</span>` : ""} ${line != null ? `<span class="qa-ou-line">${n(line,1)}</span>` : ""}`;
      const parts = [];
      if (expTotal != null) parts.push(`Proy ${n(expTotal,1)}`);
      if (delta != null) parts.push(`Δ ${sgn(delta,1)}`);
      ouSub = parts.length ? parts.join(" · ") : "—";
    } else if (g.total_line != null || g.total_delta != null) {
      const line = g.total_line != null ? Number(g.total_line) : null;
      const delta = g.total_delta != null ? Number(g.total_delta) : ((line != null && expTotal != null) ? +(expTotal - line).toFixed(1) : null);
      const side = delta != null ? (delta >= 0 ? "ALTA" : "BAJA") : null;
      ouCls = side === "ALTA" ? "pos" : side === "BAJA" ? "neg" : "";
      ouMain = `${side ? `<span class="qa-ou ${ouCls}">${side}</span>` : ""} ${line != null ? `<span class="qa-ou-line">${n(line,1)}</span>` : ""}`;
      const parts = [];
      if (expTotal != null) parts.push(`Proy ${n(expTotal,1)}`);
      if (delta != null) parts.push(`Δ ${sgn(delta,1)}`);
      ouSub = parts.length ? parts.join(" · ") : "—";
    } else {
      ouMain = "Sin línea";
      ouSub = "—";
    }

    const closingParts = [];
    if (g.closing_spread != null) closingParts.push(`Cierre SPR ${sgn(Number(g.closing_spread))}`);
    if (g.closing_total != null) closingParts.push(`Cierre O/U ${n(Number(g.closing_total),1)}`);
    const closingLine = closingParts.length ? `<div class="qa-closing-line">🔒 ${closingParts.join(" · ")}</div>` : "";

    // CLV: tratar 0.0 como cierre válido (sin movimiento), nunca como dato faltante
    const clvParts = [];
    if (g.clv_spread != null) clvParts.push(`CLV SPR ${sgn(Number(g.clv_spread),1,"%")}`);
    if (g.clv_total != null) clvParts.push(`CLV O/U ${sgn(Number(g.clv_total),1,"%")}`);
    if (g.clv_ml != null) clvParts.push(`CLV ML ${sgn(Number(g.clv_ml),1,"%")}`);
    const clvLine = clvParts.length ? `<div class="qa-clv-line">📊 ${clvParts.join(" · ")}</div>` : "";

    return `
      ${frozen ? `<div class="qa-frozen-line">${esc(info.label)} · picks congelados (pre-partido)</div>` : ""}
      ${g.pick_label ? `<div class="qa-pick-label">Pick Principal: <b>${esc(g.pick_label)}</b></div>` : ""}
      <div class="qa-grid">
        ${card("MONEYLINE", mlCls, mlMain, mlSub)}
        ${card("SPREAD", spCls, spMain, spSub)}
        ${card("ALTA / BAJA", ouCls, ouMain, ouSub)}
      </div>
      ${closingLine}
      ${clvLine}`;
  }

  function renderQuickAnalysis(g) {
    const el = $("#quick-analysis");
    if (!el) return;
    el.innerHTML = `
      <div class="qa-head"><h2 class="analysis-title">Resumen rápido</h2></div>
      ${buildQuickCards(g)}`;
  }

  function renderCovers(g) {
    const covers = g.covers || {};
    renderCoversRecords(covers, g);
    renderCoversL10(covers, g);
    renderCoversMovement(covers);
    renderCoversFF(covers);
    renderOU(g, covers);
    renderH2H(covers);
    renderSituational(covers, g);
  }

  function renderOU(g, covers) {
    const el = $("#covers-ou");
    if (!el) return;
    const markets = g.markets || [];
    const over = markets.find(r => r.key === "total:over");
    const under = markets.find(r => r.key === "total:under");
    const totalRow = over || under;
    const proj = g.projection || {};
    const expTotal = proj.exp_total;
    const mv = (covers.line_movement || {}).total;

    if (!totalRow || (totalRow.line == null && !mv)) {
      el.innerHTML = '<div class="empty">Sin línea de total publicada para este partido.</div>';
      return;
    }
    const line = totalRow.line != null ? Number(totalRow.line) : (mv ? mv.current : null);
    const open = mv ? mv.open : null;
    const delta = mv ? mv.delta : (line != null && expTotal != null ? +(expTotal - line).toFixed(1) : null);
    const pOver = over && over.prob != null ? Number(over.prob) : null;
    const pUnder = under && under.prob != null ? Number(under.prob) : null;
    const evOver = over && over.ev_pct != null ? Number(over.ev_pct) : null;
    const evUnder = under && under.ev_pct != null ? Number(under.ev_pct) : null;
    const bestSide = (evOver != null && (evUnder == null || evOver >= evUnder)) ? "OVER" : "UNDER";
    const bestEv = Math.max(evOver ?? -1e9, evUnder ?? -1e9);
    const mvCls = delta != null && delta > 0 ? "pos" : delta != null && delta < 0 ? "neg" : "neu";
    const mvTxt = delta != null ? (delta > 0 ? `+${n(delta,1)}` : n(delta,1)) : "—";

    el.innerHTML = `
      <div class="ou-grid">
        <div class="ou-cell"><label>Línea actual</label><b>${line != null ? n(line,1) : "—"}</b></div>
        <div class="ou-cell"><label>Apertura</label><b>${open != null ? n(open,1) : "—"}</b></div>
        <div class="ou-cell"><label>Movimiento</label><b class="${mvCls}">${mvTxt}</b></div>
        <div class="ou-cell"><label>Total proyectado</label><b>${expTotal != null ? n(expTotal,1) : "—"}</b></div>
        <div class="ou-cell"><label>Δ Modelo</label><b class="${mvCls}">${delta != null ? (delta>0?"+":"")+n(delta,1) : "—"}</b></div>
      </div>
      <div class="ou-side">
        <div class="ou-pick over ${bestSide==="OVER"?"best":""}">
          <label>OVER ${line != null ? n(line,1) : ""}</label>
          <b>prob ${pOver != null ? pct(pOver) : "—"} · EV ${evOver != null ? sgn(evOver,1,"%") : "—"}</b>
        </div>
        <div class="ou-pick under ${bestSide==="UNDER"?"best":""}">
          <label>UNDER ${line != null ? n(line,1) : ""}</label>
          <b>prob ${pUnder != null ? pct(pUnder) : "—"} · EV ${evUnder != null ? sgn(evUnder,1,"%") : "—"}</b>
        </div>
      </div>
      ${bestEv != null && bestEv > -1e8 ? `<div class="ou-best">Mejor lado: <b>${bestSide}</b> · EV ${sgn(bestEv,1,"%")}</div>` : ""}`;
  }

  function renderH2H(covers) {
    const el = $("#covers-h2h");
    if (!el) return;
    const h2h = covers.h2h;
    if (!h2h || !h2h.gp) {
      el.innerHTML = '<div class="empty">Sin enfrentamientos directos registrados</div>';
      return;
    }
    const rec = (label, d) => `<div class="h2h-rec"><label>${label}</label><b>${esc(d.text)}</b></div>`;
    const meetings = (h2h.meetings || []).slice(0, 5).map(m => {
      const ouCls = m.ou === "O" ? "O" : m.ou === "U" ? "U" : "P";
      return `<div class="h2h-meeting">
        <span class="mtch">${esc(m.away)} @ ${esc(m.home)}</span>
        <span class="sc">${m.away_score}-${m.home_score}</span>
        <span class="ou ${ouCls}">${m.ou || "—"}</span>
      </div>`;
    }).join("");
    el.innerHTML = `
      <div class="h2h-records">
        ${rec("SU (A)", h2h.su)}
        ${rec("ATS (A)", h2h.ats)}
        ${rec("O/U (A)", h2h.ou)}
      </div>
      <div class="h2h-avg">
        <span>Prom ${esc(h2h.team_a)}: <b>${h2h.avg_a ?? "—"}</b></span>
        <span>Prom ${esc(h2h.team_b)}: <b>${h2h.avg_b ?? "—"}</b></span>
        <span>Total: <b>${h2h.avg_total ?? "—"}</b></span>
      </div>
      <div class="h2h-meetings">${meetings}</div>`;
  }

  function renderSituational(covers, g) {
    const el = $("#covers-situational");
    if (!el) return;
    const s = covers.situational;
    if (!s) { el.innerHTML = ""; return; }
    const seqLabel = (v) => String(v || "—").replace(/-/g, " ");
    el.innerHTML = `
      <div class="sit-row"><label>Huso (cruce)</label><b>${esc(s.tz_label)}</b></div>
      <div class="sit-row"><label>Secuencia ${esc(g.away)}</label><b>${esc(seqLabel(s.away?.sequence))} · rest ${s.away?.rest ?? "—"}</b></div>
      <div class="sit-row"><label>Secuencia ${esc(g.home)}</label><b>${esc(seqLabel(s.home?.sequence))} · rest ${s.home?.rest ?? "—"}</b></div>
      <div class="sit-row"><label>Penalización viaje</label><b class="${s.travel_penalty > 0 ? "pen" : ""}">−${n(s.travel_penalty, 2)} pts (margen)</b></div>`;
  }

  function renderCoversRecords(covers, g) {
    const el = $("#covers-records");
    if (!el) return;
    const away = covers.away?.records;
    const home = covers.home?.records;
    const awayName = g?.away || covers.away?.records?.team || "Visita";
    const homeName = g?.home || covers.home?.records?.team || "Local";
    if (!away && !home) { el.innerHTML = ""; return; }

    const card = (rec, cls, name) => {
      if (!rec || !rec.su || rec.su.gp === 0) {
        return `<div class="rec-card ${cls}"><div class="rec-team">${esc(name)}</div><div class="rec-line"><label>SIN DATOS</label></div></div>`;
      }
      const atsCls = rec.ats.w > rec.ats.l ? "pos" : rec.ats.w < rec.ats.l ? "neg" : "";
      const ouCls = rec.ou.w > rec.ou.l ? "pos" : rec.ou.w < rec.ou.l ? "neg" : "";
      return `<div class="rec-card ${cls}">
        <div class="rec-team">${esc(name)}</div>
        <div class="rec-line"><label>SU</label><b>${esc(rec.su.text)}</b></div>
        <div class="rec-line"><label>ATS</label><b class="${atsCls}">${esc(rec.ats.text)}</b></div>
        <div class="rec-line"><label>O/U</label><b class="${ouCls}">${esc(rec.ou.text)}</b></div>
      </div>`;
    };
    el.innerHTML = card(away, "away", awayName) + card(home, "home", homeName);
  }

  function renderCoversL10(covers, g) {
    const el = $("#covers-l10");
    if (!el) return;
    const away = covers.away?.l10;
    const home = covers.home?.l10;
    if (!away && !home) { el.innerHTML = ""; return; }

    const card = (l10, cls, name) => {
      if (!l10 || l10.gp === 0) {
        return `<div class="l10-card ${cls}"><div class="l10-head"><b>${esc(name)}</b><span>L10</span></div><div style="font-size:9px;color:var(--faint)">Sin historial</div></div>`;
      }
      return `<div class="l10-card ${cls}">
        <div class="l10-head"><b>${esc(name)}</b><span>L${l10.gp}</span></div>
        <div class="l10-grid">
          <div class="l10-item"><label>SU</label><b>${esc(l10.su)}</b></div>
          <div class="l10-item"><label>ATS</label><b>${esc(l10.ats)}</b></div>
          <div class="l10-item"><label>O/U</label><b>${esc(l10.ou)}</b></div>
        </div>
      </div>`;
    };
    el.innerHTML = card(away, "away", g.away) + card(home, "home", g.home);
  }

  function renderCoversMovement(covers) {
    const el = $("#covers-movement");
    if (!el) return;
    const mv = covers.line_movement || {};
    const rows = [];
    if (mv.spread) {
      const d = mv.spread.delta;
      rows.push(mvRow("Spread", mv.spread.open, mv.spread.current, d));
    }
    if (mv.total) {
      const d = mv.total.delta;
      rows.push(mvRow("Total", mv.total.open, mv.total.current, d));
    }
    el.innerHTML = rows.length ? rows.join("") : '<div class="empty">Sin historial de líneas</div>';
  }

  function mvRow(label, open, cur, delta) {
    const cls = delta > 0 ? "pos" : delta < 0 ? "neg" : "neu";
    const txt = delta > 0 ? `+${n(delta,1)}` : n(delta,1);
    const fmt = (v) => label === "Spread" ? sgn(v) : n(v,1);
    return `<div class="mv-row">
      <label>${esc(label)}</label>
      <span class="mv-open">${fmt(open)}</span>
      <span class="mv-cur">${fmt(cur)}</span>
      <span class="mv-delta ${cls}">Δ ${txt}</span>
    </div>`;
  }

  function renderCoversFF(covers) {
    const el = $("#covers-ff");
    if (!el) return;
    const rows = covers.four_factors?.rows || [];
    if (!rows.length) { el.innerHTML = ""; return; }
    el.innerHTML = `<table class="ff-table">
      <thead><tr><th>Métrica</th><th class="away-h">Visita</th><th class="home-h">Local</th></tr></thead>
      <tbody>${rows.map(r => `<tr><td>${esc(r.label)}</td><td>${esc(r.away)}</td><td>${esc(r.home)}</td></tr>`).join("")}</tbody>
    </table>`;
  }

  function renderCompare(g) {
    const el = $("#market-compare");
    if (!el) return;
    const markets = g.markets || [];
    const lines = g.market_lines || {};
    const groups = {};
    for (const r of markets) {
      const k = `${r.market}:${r.selection}`;
      if (!groups[k] || (r.odds && !groups[k].odds)) groups[k] = r;
    }
    const items = Object.values(groups).filter(r => r.market !== "ml" || r.odds);
    if (!items.length) { el.innerHTML = '<div class="empty">Sin líneas</div>'; return; }

    const frag = document.createDocumentFragment();
    items.forEach(r => {
      const ev = r.ev_pct != null ? Number(r.ev_pct) : null;
      const cls = ev != null && ev > 0 ? "positive" : ev != null && ev < 0 ? "negative" : "";
      const line = r.line != null ? (r.market === "spread" ? sgn(r.line) : n(r.line,1)) : "—";
      const proj = r.projected_line != null ? (r.market === "spread" ? sgn(r.projected_line) : n(r.projected_line,1)) : "—";
      const delta = r.model_delta != null ? sgn(r.model_delta,1) : "—";
      const row = document.createElement("div");
      row.className = "cmp-line " + cls;
      row.innerHTML = `
        <span class="cl-mkt">${esc(r.market_label || marketLabel(r.market))}</span>
        <span class="cl-sel">${esc(r.label)}</span>
        <span class="cl-line">${line}</span>
        <span class="cl-proj">${proj}</span>
        <span class="cl-delta">${delta}</span>
        <span class="cl-ev">${ev!=null?sgn(ev,1,"%"):"—"}</span>
        <button class="compare-add" data-key="${esc(r.key)}" data-gid="${esc(g.game_id)}" aria-label="Añadir">+</button>`;
      frag.appendChild(row);
    });
    el.replaceChildren(frag);

    el.querySelectorAll(".compare-add").forEach(btn => {
      btn.addEventListener("click", () => {
        const g2 = state.data?.selected;
        if (g2?.markets) {
          const row = g2.markets.find(r => r.key === btn.dataset.key);
          if (row) addLegFromRow(g2, row);
        }
      });
    });
  }

  function renderPicks(g) {
    const el = $("#quick-picks");
    if (!el) return;
    const picks = g.primary_picks || g.picks || [];
    if (!picks.length) { el.innerHTML = '<div class="empty">Sin picks</div>'; return; }

    el.innerHTML = picks.map(p => {
      const conf = p.confidence || "Baja";
      return `<div class="pick-card ${confClass(conf)}">
        <div class="pick-top"><span class="pick-title">${esc(p.title)}</span><span class="pick-conf ${confClass(conf)}">${esc(conf)}</span></div>
        <div class="pick-conclusion">${esc(p.conclusion)}</div>
        <div class="pick-detail">${esc(p.detail || "")}</div>
      </div>`;
    }).join("");
  }

  function renderMarketTable(g) {
    const el = $("#market-rows");
    if (!el) return;
    const markets = (g.markets || []).filter(r => r.market !== "ml" || r.odds);
    if (!markets.length) { el.innerHTML = '<tr><td colspan="6" class="empty-cell">Sin mercados</td></tr>'; return; }
    const frag = document.createDocumentFragment();
    markets.forEach(r => {
      const tr = document.createElement("tr");
      const line = r.line != null ? (r.market === "spread" ? sgn(r.line) : n(r.line,1)) : "—";
      const odds = r.odds ? american(r.odds) : "—";
      const ev = r.ev_pct != null ? Number(r.ev_pct) : null;
      tr.innerHTML = `
        <td class="c-mkt">${esc(r.market_label || marketLabel(r.market))}</td>
        <td class="c-sel">${esc(r.label)}</td>
        <td class="c-line col-line">${line}</td>
        <td class="c-odds">${odds}</td>
        <td class="c-ev col-ev ${ev!=null&&ev>0?"pos":ev!=null&&ev<0?"neg":""}">${ev!=null?sgn(ev,1,"%"):"—"}</td>
        <td class="c-add"><button class="add-leg" data-key="${esc(r.key)}" data-gid="${esc(g.game_id)}" aria-label="Añadir">+</button></td>`;
      frag.appendChild(tr);
    });
    el.replaceChildren(frag);
    el.querySelectorAll(".add-leg").forEach(btn => {
      btn.addEventListener("click", () => {
        const g2 = state.data?.selected;
        if (g2?.markets) {
          const row = g2.markets.find(r => r.key === btn.dataset.key);
          if (row) addLegFromRow(g2, row);
        }
      });
    });
  }

  function renderLineups(g) {
    const section = $("#lineups-section");
    if (!section) return;
    const lineups = g.lineups || { away:[], home:[] };
    const hasData = (lineups.away?.length || lineups.home?.length) > 0;
    section.hidden = false;
    const el = $("#lineups-list");
    if (!el) return;
    if (!hasData) {
      el.innerHTML = '<div class="empty">Sin alineación publicada. Revisa la pestaña <b>Box Score</b> para ver los jugadores en pista (oncourt).</div>';
      return;
    }
    const renderTeam = (side) => {
      const players = lineups[side] || [];
      return `<div class="lineup-team">
        <h4>${esc(side === "home" ? g.home : g.away)}</h4>
        ${players.map((p,i) => `<div class="lineup-player"><span class="num">${i+1}</span>${esc(p.name||"—")}</div>`).join("")}
      </div>`;
    };
    el.innerHTML = renderTeam("away") + renderTeam("home");
  }

  function renderInjuries(g) {
    const section = $("#injuries-section");
    if (!section) return;
    const injuries = g.injuries || [];
    section.hidden = !injuries.length;
    if (!injuries.length) return;

    const cnt = $("#injury-count");
    if (cnt) cnt.textContent = injuries.length;

    const el = $("#injury-list");
    if (!el) return;
    el.innerHTML = injuries.map(i => `
      <div class="injury-row ${(i.impact||0)===0?"zero":""}">
        <div class="injury-main"><b>${esc(i.player_name||"—")}</b><small>${esc(i.status||"")}</small></div>
        <div class="injury-side"><b class="${(i.impact||0)>0?"has-impact":""}">${i.impact!=null?n(i.impact,1)+" pts":"—"}</b><small>${esc(i.team_abbr||"")}</small></div>
      </div>`).join("");
  }

  function renderParlayMatchup(g) {
    const el = $("#parlay-matchup");
    if (!el) return;
    const info = statusInfo(g.status);
    const frozen = info.kind === "live" || info.kind === "final";
    if (frozen) {
      el.innerHTML = `<div class="empty">Predicción congelada · ${esc(info.label)}</div>`;
      return;
    }
    const hasSpread = g.spread_line != null;
    const hasTotal = g.total_line != null;
    const hasMl = g.ml_home_odds != null || g.ml_away_odds != null;
    el.innerHTML = `
      <div class="pm-teams"><b>${esc(g.away)} @ ${esc(g.home)}</b><span class="pm-state">${esc(info.label)}</span></div>
      <div class="pm-odds">
        <div class="pm-odd"><label>ML</label><b>${(g.ml_home_odds != null && g.ml_away_odds != null) ? american(g.ml_home_odds)+"/"+american(g.ml_away_odds) : (hasMl ? "Línea pendiente" : pct(g.home_win_prob))}</b></div>
        <div class="pm-odd"><label>SPR</label><b>${hasSpread ? sgn(g.spread_line) : "Línea pendiente"}</b></div>
        <div class="pm-odd"><label>O/U</label><b>${hasTotal ? n(g.total_line,1) : "Línea pendiente"}</b></div>
      </div>`;
  }

  function renderLegs() {
    const el = $("#parlay-legs");
    const cnt = $("#leg-count");
    const cntInline = $("#parlay-count");
    if (cnt) cnt.textContent = state.legs.length;
    if (cntInline) cntInline.textContent = state.legs.length;

    if (!state.legs.length) {
      if (el) el.innerHTML = '<div class="empty">Añade selecciones</div>';
      const sb = $("#save-parlay");
      if (sb) sb.disabled = true;
      return;
    }
    const sb = $("#save-parlay");
    if (sb) sb.disabled = false;

    if (el) el.innerHTML = state.legs.map((l,i) => `
      <div class="parlay-leg" data-uid="${esc(l.uid)}">
        <div class="leg-main"><b>${esc(l.label)}</b><small>${esc(l.market_label)} · ${l.odds?american(l.odds):"—"}</small></div>
        <button class="remove-leg" data-idx="${i}" aria-label="Eliminar">×</button>
      </div>`).join("");

    el?.querySelectorAll(".remove-leg").forEach(btn => {
      btn.addEventListener("click", () => {
        state.legs.splice(Number(btn.dataset.idx), 1);
        renderLegs();
        calculateParlay();
      });
    });
  }

  function addLegFromRow(g, r) {
    if (!r?.odds) return toast("Sin cuota");
    const leg = {
      uid: `${g.game_id}:${r.key}`, game_id: g.game_id,
      game_label: `${g.away} @ ${g.home}`,
      market: r.market, selection: r.selection,
      market_label: r.market_label || marketLabel(r.market),
      label: r.label, prob: r.prob, odds: r.odds,
      line: r.line, ev_pct: r.ev_pct,
    };
    if (state.legs.some(l => l.uid === leg.uid)) return toast("Ya añadido");
    state.legs.push(leg);
    renderLegs();
    calculateParlay();
    toast("Añadido al parley");
  }

  function calculateParlay() {
    if (state.legs.length < 2) {
      const m = $("#parlay-metrics");
      if (m) m.innerHTML = "";
      const w = $("#parlay-warnings");
      if (w) { w.textContent = "Añade 2+ selecciones"; w.className = "parlay-warn neutral"; }
      return;
    }
    let cp = 1, co = 1, allOdds = true;
    const warns = [];
    for (const l of state.legs) {
      const p = l.prob != null ? Number(l.prob) : 0;
      const o = l.odds != null ? Number(l.odds) : null;
      if (o && o > 1) { cp *= p; co *= o; } else { allOdds = false; }
      if (p < 0.4) warns.push(`Prob baja: ${l.label}`);
    }
    const byGame = new Map();
    for (const l of state.legs) {
      if (!byGame.has(l.game_id)) byGame.set(l.game_id, []);
      byGame.get(l.game_id).push(l);
    }
    for (const legs of byGame.values()) {
      if (legs.length > 2) warns.push("Más de 2 legs del mismo partido: la prob. conjunta mostrada asume independencia.");
      const markets = new Set(legs.map(l => l.market));
      if (markets.has("ml") && markets.has("spread")) {
        warns.push("ML + Spread del mismo partido están correlacionados: la prob. mostrada puede sobreestimar.");
      }
    }
    const stake = Number($("#stake")?.value) || 0;
    const payout = allOdds ? co * stake : null;
    const ev = allOdds ? (cp * co - 1) * 100 : null;

    const m = $("#parlay-metrics");
    if (m) m.innerHTML = `
      <div class="parlay-metric ${ev!=null&&ev>0?"pos":ev!=null&&ev<0?"neg":""}"><label>EV</label><b>${ev!=null?sgn(ev,2,"%"):"—"}</b></div>
      <div class="parlay-metric"><label>PROB</label><b>${pct(cp)}</b></div>
      <div class="parlay-metric"><label>CUOTA</label><b>${allOdds?american(co):"—"}</b></div>
      <div class="parlay-metric ${payout!=null&&payout>stake?"pos":""}"><label>PAGO</label><b>${payout!=null?n(payout,2):"—"}</b></div>`;

    const w = $("#parlay-warnings");
    if (w) {
      if (warns.length) {
        w.innerHTML = `<b>⚠</b> ${warns.join(" · ")}`;
        w.className = "parlay-warn warn";
      } else {
        w.textContent = "✓ Parley válido";
        w.className = "parlay-warn neutral";
      }
    }
  }

  $("#stake")?.addEventListener("input", calculateParlay);

  // ---- DETAIL TABS ----
  function switchDetailTab(tab) {
    state.detailTab = tab;
    $$(".detail-tab").forEach(b => {
      b.classList.toggle("active", b.dataset.detail === tab);
    });
    $$(".detail-content").forEach(c => {
      c.classList.toggle("active", c.id === `detail-${tab}`);
    });
  }

  $$(".detail-tab").forEach(btn => {
    btn.addEventListener("click", () => switchDetailTab(btn.dataset.detail));
  });

  // ---- VIEW TABS ----
  function switchView(view) {
    state.view = view;
    $$(".nav-btn").forEach(b => {
      b.classList.toggle("active", b.dataset.view === view);
      b.setAttribute("aria-selected", b.dataset.view === view ? "true" : "false");
    });
    const mc = $(".dash2");
    const inMatchCenter = (view === "dashboard" || view === "results");
    if (mc) mc.style.display = inMatchCenter ? "grid" : "none";
    $$(".view").forEach(v => {
      const show = !inMatchCenter && v.id === `view-${view}`;
      v.hidden = !show;
      v.classList.toggle("active", show);
    });
    if (view === "results" && state.data?.games) {
      const first = state.data.games.find(g => { const k = statusInfo(g.status).kind; return k === "live" || k === "final"; }) || state.data.selected;
      if (first) { state.gameId = first.game_id; getState(); }
      switchCenterTab("box");
    }
    if (view === "agents") {
      fetchAgents();
    }
    if (view === "parley") {
      loadParlayHistory();
    }
  }

  function switchCenterTab(tab) {
    $$(".ctab").forEach(b => b.classList.toggle("active", b.dataset.ctab === tab));
    $$(".ct-panel").forEach(p => p.classList.toggle("active", p.id === `ct-${tab}`));
    // Render lineups when switching to that tab
    if (tab === 'lineups' && state.data?.selected) {
      renderLineupsCenter(state.data.selected);
    }
  }
  $$(".ctab").forEach(btn => btn.addEventListener("click", () => switchCenterTab(btn.dataset.ctab)));

  $$(".nav-btn").forEach(btn => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  // ---- FILTERS ----
  $$(".filter").forEach(btn => {
    btn.addEventListener("click", () => {
      $$(".filter").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      state.gameFilter = btn.dataset.filter;
      if (state.data?.games) renderGames(state.data.games);
    });
  });

  // Toggle picks auditables vs todos
  const btnPickFilter = $("#btn-pick-filter");
  if (btnPickFilter) {
    btnPickFilter.addEventListener("click", () => {
      state.pickFilter = state.pickFilter === "AUDITABLE" ? "ALL" : "AUDITABLE";
      btnPickFilter.textContent = state.pickFilter === "AUDITABLE" ? "Solo auditables" : "Todos los picks";
      if (state.data?.games) renderGames(state.data.games);
    });
  }

  // ---- DATE NAV ----
  async function refreshSecondaryViews() {
    if (IS_CAPACITOR_APP && mobileSnapshotMode) return;
    try {
      const perf = await fetch(apiPath(`/api/performance?days=7`), { cache:"no-store" }).then(r=>r.json());
      const perfSection = $("#performance-view");
      if (perfSection && perf.history) {
        const tbody = perfSection.querySelector(".data-table tbody");
        const summary = perfSection.querySelector(".perf-summary");
        if (summary) summary.innerHTML = `Récord del Modelo: <b>${perf.hits}</b> Aciertos - <b>${perf.misses}</b> Fallos (${Math.round(perf.accuracy*100)}% de efectividad)`;
        if (tbody) tbody.innerHTML = perf.history.map(h =>
          `<tr><td>${h.game_date}</td><td class="t-team">${h.matchup}</td><td>${h.market.toUpperCase()}</td><td>${h.selection}</td><td>${h.line ?? '—'}</td><td>${h.actual}</td><td><span class="res-badge ${h.result}">${h.result==='hit'?'ACIERTO':h.result==='miss'?'FALLO':'PUSH'}</span></td></tr>`
        ).join("");
      }
    } catch(e) { console.error("perf refresh:", e); }
    try {
      const learn = await fetch(apiPath(`/api/learning?days=7`), { cache:"no-store" }).then(r=>r.json());
      const learnSection = $("#learning-view");
      if (learnSection && Array.isArray(learn)) {
        const container = learnSection.querySelector(".lessons");
        if (container) container.innerHTML = learn.map(l =>
          `<div class="lesson-card"><div class="lesson-head"><b>${l.matchup}</b><span>${l.game_date}</span></div><div class="lesson-cmp">Proy. <b>${l.exp_total}</b> · Real <b>${l.actual_total}</b> · Δ ${l.diff}</div><div class="lesson-text">${l.text}</div></div>`
        ).join("") || '<div class="empty-state">Sin partidos liquidados</div>';
      }
    } catch(e) { console.error("learning refresh:", e); }
  }

  function shiftDateKey(iso, delta) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || ""));
    if (!m) return dateKey();
    const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
    d.setDate(d.getDate() + Number(delta || 0));
    return dateKey(d);
  }

  function syncDateLabel() {
    const iso = state.date || dateKey();
    const dp = $("#date-picker");
    if (dp) dp.value = iso;
    const lbl = $("#date-label");
    if (!lbl) return;
    const parts = iso.split("-").map(Number);
    if (parts.length !== 3 || parts.some(Number.isNaN)) return;
    const selected = new Date(parts[0], parts[1] - 1, parts[2]);
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const tomorrow = new Date(today);
    tomorrow.setDate(tomorrow.getDate() + 1);
    if (selected.getTime() === today.getTime()) lbl.textContent = "Hoy";
    else if (selected.getTime() === tomorrow.getTime()) lbl.textContent = "Mañana";
    else lbl.textContent = selected.toLocaleDateString("es-ES", { weekday: "short", day: "numeric", month: "short" });
    const yest = new Date(today);
    yest.setDate(yest.getDate() - 1);
    const fmtKey = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    document.querySelector('[data-dir="prev"]')?.classList.toggle("active", iso === fmtKey(yest));
    lbl.classList.toggle("active", iso === fmtKey(today));
    document.querySelector('[data-dir="next"]')?.classList.toggle("active", iso === fmtKey(tomorrow));
    if (window.innerWidth < 900) {
      lbl.textContent = `${selected.getDate()}/${selected.getMonth() + 1}`;
    }
    document.getElementById("date-today-pill")?.classList.toggle("active", iso === fmtKey(today));
    dp?.classList.toggle("active", !(iso === fmtKey(today) || iso === fmtKey(yest) || iso === fmtKey(tomorrow)));
  }

  $$(".date-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      $$(".date-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      state.days = 1;
      state.date = dateKey(new Date(Date.now() + Number(btn.dataset.range) * 86400000));
      const dp = $("#date-picker");
      if (dp) dp.value = state.date;
      getState();
      refreshSecondaryViews();
    });
  });

  $("#date-picker")?.addEventListener("change", (e) => {
    if (!e.target.value) return;
    state.date = e.target.value;
    state.days = 1;
    syncDateLabel();
    window.location.href = `/?date=${encodeURIComponent(state.date)}`;
  });

  $$(".date-nav").forEach(btn => {
    btn.addEventListener("click", () => {
      const delta = btn.dataset.dir === "next" ? 1 : -1;
      const current = new URLSearchParams(location.search).get("date") || state.date || dateKey();
      state.date = shiftDateKey(current, delta);
      state.days = 1;
      syncDateLabel();
      window.location.href = `/?date=${encodeURIComponent(state.date)}`;
    });
  });

  syncDateLabel();

  $("#date-label")?.addEventListener("click", () => {
    const dp = $("#date-picker");
    if (dp) dp.showPicker?.();
  });

  $("#parlay-history-date")?.addEventListener("change", (e) => {
    loadParlayHistory();
  });
  $("#load-parlay-history")?.addEventListener("click", () => {
    loadParlayHistory();
  });

  $("#refresh")?.addEventListener("click", () => {
    state.data = null;
    getState();
  });

  $("#results-list")?.addEventListener("click", (e) => {
    const chip = e.target.closest(".res-chip");
    if (chip) { state._resultsId = chip.dataset.id; if (state.data?.games) renderResults(state.data.games); }
  });
  document.addEventListener("click", (e) => {
    const tab = e.target.closest(".rz-tab");
    if (tab) {
      $$(".rz-tab").forEach(t => t.classList.remove("active"));
      $$(".rz-panel").forEach(p => p.classList.remove("active"));
      tab.classList.add("active");
      const p = $("#rt-" + tab.dataset.rtab);
      if (p) p.classList.add("active");
    }
    const pf = e.target.closest(".pf");
    if (pf) {
      state._playsScoring = pf.dataset.pf === "score";
      if (state.data?.games) renderResults(state.data.games);
    }
  });

  $("#day-summary")?.addEventListener("click", async (e) => {
    if (e.target.closest("#btn-closing")) {
      const b = e.target.closest("#btn-closing");
      if (b) b.disabled = true;
      try {
        const r = await fetch(apiPath("/api/closing"), { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        const d = await r.json();
        if (!r.ok) throw new Error(d.error || "Error");
        toast(`Cierre fijado (${d.updated ?? 0} programados)`);
        getState();
      } catch (err) {
        toast(`Error: ${err.message}`);
      } finally {
        if (b) b.disabled = false;
      }
    }
    if (e.target.closest("#btn-view-toggle")) {
      state.compactView = !state.compactView;
      if (state.data?.games) renderGames(state.data.games);
    }
  });

  // ---- PERFORMANCE / LEARNING ----
  function renderPerformance(perf) {
    const el = $("#performance-content");
    if (!el) return;
    if (!perf) { el.innerHTML = '<div class="empty">Sin datos</div>'; return; }
    const s = perf.summary || {};
    const d = perf.detail || {};
    const nGames = s.n_games ?? d.n ?? (perf.recent || []).length;
    const accMl = s.acc_ml ?? d.acc_ml;
    const accSpread = s.acc_spread ?? d.acc_spread;
    const accTotal = s.acc_total ?? d.acc_total;
    const roiMl = d.roi_ml;
    const brier = s.brier_ml;
    const kpis = [
      { l:"PARTIDOS", v:String(nGames ?? 0) },
      { l:"ACIERTO ML", v:accMl!=null?pct(accMl):"—", c:accMl!=null&&accMl>=0.5?"text-green":accMl!=null?"text-red":"" },
      { l:"ACIERTO SPR", v:accSpread!=null?pct(accSpread):"—", c:accSpread!=null&&accSpread>=0.5?"text-green":"" },
      { l:"ACIERTO O/U", v:accTotal!=null?pct(accTotal):"—", c:accTotal!=null&&accTotal>=0.5?"text-green":"" },
      { l:"ROI ML", v:roiMl!=null?sgn(roiMl*100,2,"%"):"—", c:roiMl!=null&&roiMl>0?"text-green":roiMl!=null&&roiMl<0?"text-red":"" },
      { l:"BRIER", v:brier!=null?Number(brier).toFixed(3):"—" },
    ];
    el.innerHTML = `<div class="metrics-grid">${kpis.map(k=>`<div class="metric"><label>${esc(k.l)}</label><b class="${k.c||""}">${esc(k.v)}</b></div>`).join("")}</div>`;
  }

  function renderPickPerformance(perf) {
    const el = $("#pick-performance-content");
    if (!el) return;
    if (!perf) { el.innerHTML = '<div class="empty">Sin datos de rendimiento.</div>'; return; }
    const detail = perf.detail || {};
    const summary = perf.summary || {};
    const recent = perf.recent || perf.games || [];

    const accMl = detail.acc_ml != null ? detail.acc_ml : (summary.acc_ml != null ? summary.acc_ml : null);
    const brier = summary.brier_ml != null ? summary.brier_ml : null;
    const nGames = detail.n != null ? detail.n : (summary.n_games != null ? summary.n_games : recent.length);

    let html = `<div class="metrics-grid">
      <div class="metric"><label>ACERTO ML</label><b class="${accMl!=null&&accMl>=0.5?"text-green":accMl!=null?"text-red":""}">${accMl!=null?pct(accMl):"—"}</b></div>
      <div class="metric"><label>PARTIDOS</label><b>${nGames}</b></div>
      <div class="metric"><label>BRIER</label><b>${brier!=null?Number(brier).toFixed(3):"—"}</b></div>
      <div class="metric"><label>ROI ML</label><b class="${detail.roi_ml>0?"text-green":detail.roi_ml<0?"text-red":""}">${detail.roi_ml!=null?sgn(detail.roi_ml*100,2,"%"):"—"}</b></div>
    </div>`;

    if (!recent.length) {
      const clvMkt0 = perf.clv_by_market || {};
      const clvRows0 = ["total", "spread", "ml"].map((k) => {
        const m = clvMkt0[k] || {};
        const lbl = k === "total" ? "Total" : k === "spread" ? "Spread" : "ML";
        const meanTxt = m.mean_pct != null ? `${Number(m.mean_pct) >= 0 ? "+" : ""}${Number(m.mean_pct).toFixed(2)}%` : "—";
        const beatTxt = m.beat_pct != null ? `${Number(m.beat_pct).toFixed(1)}%` : "—";
        return `<div class="wf-row"><span>CLV ${lbl} · n=${m.n ?? 0}</span><b>${meanTxt}${m.beat_pct != null ? ` · beat ${beatTxt}` : ""}</b></div>`;
      }).join("");
      html += `<div class="cal-wf" style="margin-top:10px"><h4>CLV real por mercado</h4>${clvRows0}</div>`;
      html += '<div class="empty" style="margin-top:10px">Aún no hay picks liquidados. El historial aparece al finalizar y liquidar partidos.</div>';
      el.innerHTML = html;
      return;
    }

    const clvMkt = perf.clv_by_market || {};
    const clvRowsHtml = ["total", "spread", "ml"].map((k) => {
      const m = clvMkt[k] || {};
      const lbl = k === "total" ? "Total" : k === "spread" ? "Spread" : "ML";
      const meanTxt = m.mean_pct != null ? `${Number(m.mean_pct) >= 0 ? "+" : ""}${Number(m.mean_pct).toFixed(2)}%` : "—";
      const beatTxt = m.beat_pct != null ? `${Number(m.beat_pct).toFixed(1)}%` : "—";
      return `<div class="wf-row"><span>CLV ${lbl} · n=${m.n ?? 0}</span><b>${meanTxt}${m.beat_pct != null ? ` · beat ${beatTxt}` : ""}</b></div>`;
    }).join("");
    html += `<div class="cal-wf" style="margin-top:10px"><h4>CLV real por mercado</h4>${clvRowsHtml}</div>`;
    const resultLabel = { hit: "ACIERTO", miss: "FALLO", push: "PUSH", not_evaluated: "SIN LÍNEA" };
    const marketLabelMap = { ml: "ML", spread: "SPREAD", total: "TOTAL", tt_home: "TT LOCAL", tt_away: "TT VISITA" };
    
    // Helper: pick up to 2 per game. Fuente unica: lo marcado is_primary
    // por el backend (misma seleccion que la tarjeta, ML/spread por valor).
    // Fallback sin marca: lado por valor (EV + prob), sin preferencia fija
    // de mercado (antes el spread ganaba siempre sobre el ML).
    const pickTwoPerGame = (markets) => {
      const primaries = markets.filter(m => m.is_primary);
      if (primaries.length) return primaries.slice(0, 2);
      const scoreOf = (m) => {
        const ev = m.ev_pct != null ? m.ev_pct : m.ev;
        const p = m.probability != null ? m.probability : m.prob;
        let s = (p != null ? (Number(p) - 0.5) * 3 : 0);
        if (ev != null && Number.isFinite(Number(ev))) s += Math.max(-12, Math.min(10, Number(ev)));
        return s;
      };
      const total = markets.find(m => m.market === "total");
      const lados = markets.filter(m => m.market === "ml" || m.market === "spread");
      const bestLado = lados.length ? lados.reduce((a, b) => (scoreOf(b) > scoreOf(a) ? b : a)) : null;
      const picks = [];
      if (total) picks.push(total);
      if (bestLado) picks.push(bestLado);
      return picks.slice(0, 2);
    };

    // Normalize market data: state API uses 'picks' with 'label', direct API uses 'markets' with 'selection'
    const normalizeMarkets = (g) => {
      if (g.markets && g.markets.length) return g.markets;
      if (g.picks && g.picks.length) {
        return g.picks.map(p => ({
          market: p.market,
          selection: p.selection || p.label?.split(" ").pop() || "",
          probability: p.probability,
          result: p.result,
          ev: p.ev,
          line: p.line,
          label: p.label
        }));
      }
      return [];
    };

    html += `<div style="margin-top:12px;display:grid;gap:8px">` + recent.map(g => {
      const markets = normalizeMarkets(g);
      const evaluated = markets.filter(m => m.result && m.result !== "not_evaluated");
      const hits = evaluated.filter(m => m.result === "hit").length;
      const totalEvaluated = evaluated.length;
      const showMarkets = pickTwoPerGame(markets);
      
      return `
      <div class="result-game">
        <div class="result-game-head">
          <b>${esc(g.date || "")}</b>
          <span>${esc(g.matchup || "")}</span>
        </div>
        ${g.score ? `<div class="result-game-summary">Marcador ${esc(g.score)} · ${hits}/${totalEvaluated} aciertos</div>` : `<div class="result-game-summary">${hits}/${totalEvaluated} aciertos</div>`}
        <div class="result-picks">
          ${showMarkets.map(p => {
            const res = p.result || "not_evaluated";
            const badge = resultLabel[res] || res;
            return `<div class="result-pick ${res}">
              <span class="rp-badge ${res}">${esc(badge)}</span>
              <span class="rp-label">${esc(p.label || marketLabelMap[p.market] || p.market)}</span>
            </div>`;
          }).join("")}
        </div>
      </div>`;
    }).join("") + `</div>`;
    el.innerHTML = html;
  }

  function renderDailyLearning(dl) {
    const el = $("#daily-learning-content");
    if (!el) return;
    if (!dl || !dl.has_data) {
      el.innerHTML = `<div class="empty">${esc(dl?.message || "Sin partidos liquidados para el día anterior.")}</div>`;
      return;
    }
    const s = dl.summary || {};
    const games = dl.games || [];
    const acc = (m) => m && (m.hits + m.misses) > 0 ? pct(m.accuracy) : "—";
    const picksAcc = s.picks && s.picks.evaluated > 0 ? `${s.picks.hits}/${s.picks.evaluated}` : "—";
    const dateLabel = dl.date ? ` · ${esc(dl.date)}` : "";
    let html = `<div class="dl-head">Resultados diarios${dateLabel}<span class="dl-note">PICKS = 2 por partido (Total + mejor Lado). ML/SPREAD/O/U son métricas por mercado.</span></div>`;
    html += `<div class="dl-metrics">
      <div class="dl-metric"><label>PARTIDOS</label><b>${s.total_games ?? games.length}</b></div>
      <div class="dl-metric"><label>PICKS (2/PARTIDO)</label><b>${picksAcc}</b></div>
      <div class="dl-metric"><label>ML</label><b>${acc(s.ml)}</b></div>
      <div class="dl-metric"><label>SPREAD</label><b>${acc(s.spread)}</b></div>
      <div class="dl-metric"><label>O/U</label><b>${acc(s.total)}</b></div>
      <div class="dl-metric"><label>BRIER</label><b>${s.avg_brier != null ? Number(s.avg_brier).toFixed(3) : "—"}</b></div>
    </div>`;
    if (games.length) {
      const tag = (r) => {
        if (r === "hit") return `<span class="dl-res hit">✓</span>`;
        if (r === "miss") return `<span class="dl-res miss">✗</span>`;
        if (r === "push") return `<span class="dl-res push">=</span>`;
        return `<span class="dl-res not-evaluated">—</span>`;
      };
      html += `<div class="dl-games">` + games.map(g => {
        const picks = g.picks || [];
        const picksHtml = picks.length
          ? picks.map(p => `<span class="dl-mkt">${esc(p.label || marketLabel(p.market))} ${tag(p.result)}</span>`).join("")
          : `<span class="dl-mkt">ML ${tag(g.ml_result)}</span>
             <span class="dl-mkt">SPR ${tag(g.spread_result)}</span>
             <span class="dl-mkt">O/U ${tag(g.total_result)}</span>`;
        return `
        <div class="dl-game">
          <div class="dl-game-head"><b>${esc(g.matchup)}</b><span class="dl-score">${esc(g.score || "")}</span></div>
          <div class="dl-game-res">
            ${picksHtml}
            <span class="dl-mkt dl-x2">${g.hits ?? 0}/${g.evaluated ?? 0}</span>
          </div>
          ${g.margin_error != null ? `<div class="dl-err">Δ margen ${sgn(g.margin_error,1)} · Δ total ${sgn(g.total_error,1)}</div>` : ""}
        </div>`;
      }).join("") + `</div>`;
    }
    el.innerHTML = html;
  }

  function renderLearning(li) {
    const el = $("#learning-content");
    if (!el) return;
    if (!li) { el.innerHTML = '<div class="empty">Sin datos</div>'; return; }
    const patterns = li.patterns || [];
    const lessons = li.lessons || [];
    const checked = li.checked ?? lessons.length;
    let html = `<div class="dl-metrics">
      <div class="dl-metric"><label>ANALIZADOS</label><b>${checked}</b></div>
      <div class="dl-metric"><label>LECCIONES</label><b>${lessons.length}</b></div>
      <div class="dl-metric"><label>PATRONES</label><b>${patterns.length}</b></div>
    </div>`;
    if (patterns.length) {
      html += `<div class="learning-block"><h4>Patrones</h4>` + patterns.map(p => `
        <div class="pattern-card">
          <b class="pattern-title">${esc(p.title || p.type || "Patrón")}</b>
          <span class="pattern-detail">${esc(p.detail || p.message || "")}</span>
        </div>`).join("") + `</div>`;
    }
    if (lessons.length) {
      html += `<div class="learning-block"><h4>Lecciones recientes</h4>` + lessons.map(l => `
        <div class="lesson-card">
          <div class="lesson-head"><b>${esc(l.matchup)}</b><span>${esc(l.date || "")}</span></div>
          ${l.score ? `<div class="lesson-score">Marcador ${esc(l.score)}</div>` : ""}
          <div class="lesson-pick"><b>${esc(l.pick || "")}</b> <span>· prob ${l.probability != null ? pct(l.probability) : "—"}</span></div>
          ${l.predicted != null ? `<div class="lesson-cmp">Proy ${n(l.predicted)} · Real ${n(l.actual)} · error ${sgn(l.error,1)}</div>` : ""}
          ${l.why ? `<div class="lesson-why">${esc(l.why)}</div>` : ""}
          ${(l.context && l.context.length) ? `<div class="lesson-ctx">${l.context.map(c => `<span>${esc(c)}</span>`).join("")}</div>` : ""}
        </div>`).join("") + `</div>`;
    }
    if (!patterns.length && !lessons.length) {
      html += '<div class="empty">Aún no hay suficientes partidos liquidados para detectar patrones.</div>';
    }
    el.innerHTML = html;
  }

  function renderCalibration(perf) {
    const el = $("#calibration-content");
    if (!el) return;
    const cal = perf?.calibration;
    const wf = perf?.walk_forward;
    if (!cal || cal.n === 0) {
      el.innerHTML = '<div class="empty">Aún no hay partidos liquidados para calibrar.</div>';
      return;
    }
    const cls = (v, good, warn) => v == null ? "" : (v <= good ? "good" : v <= warn ? "warn" : "");
    const smallSample = cal.small_sample || (cal.n != null && cal.n < 40);
    const fewClosing = (cal.closing_count != null && cal.closing_count < 5) || (cal.clv_count != null && cal.clv_count < 5);
    let html = "";
    if (smallSample || fewClosing) {
      html += `<div class="cal-warn">⚠ Muestra reducida (n=${cal.n ?? 0}, cierres=${cal.closing_count ?? 0}, CLV=${cal.clv_count ?? 0}). Se prioriza Log Loss/CLV sobre ROI corto; calibrador ${esc((cal.method||"platt"))} (sin isotónica).</div>`;
    }
    html += `<div class="cal-grid">
      <div class="cal-card ${cls(cal.log_loss, 0.55, 0.70)}"><label>Log Loss</label><b>${cal.log_loss ?? "—"}</b></div>
      <div class="cal-card ${cls(cal.brier, 0.20, 0.28)}"><label>Brier</label><b>${cal.brier ?? "—"}</b></div>
      <div class="cal-card ${cls(cal.ece, 0.05, 0.10)}"><label>ECE</label><b>${cal.ece ?? "—"}</b></div>
    </div>`;
    if (wf && wf.eligible && wf.test) {
      html += `<div class="cal-wf">
        <h4>Walk-Forward (70/30) · ${esc(wf.method||"platt")}</h4>
        <div class="wf-row"><span>Train / Test</span><b>${wf.train_n} / ${wf.test_n}</b></div>
        <div class="wf-row"><span>Log Loss (test)</span><b>${wf.test.log_loss ?? "—"}</b></div>
        <div class="wf-row"><span>Brier (test)</span><b>${wf.test.brier ?? "—"}</b></div>
        <div class="wf-row"><span>Platt a / b</span><b>${wf.platt_a} / ${wf.platt_b}</b></div>
      </div>`;
    } else if (wf && !wf.eligible) {
      html += `<div class="cal-note">${esc(wf.message || "")}</div>`;
    }
    const mf = perf?.market_confidence || {};
    const mfKeys = Object.keys(mf);
    if (mfKeys.length) {
      const order = { ml:0, spread:1, total:2, tt_home:3, tt_away:4 };
      const labels = { ml:"Moneyline", spread:"Spread", total:"Total", tt_home:"TT Local", tt_away:"TT Visita" };
      html += `<div class="cal-wf"><h4>Confianza por mercado (retroalimentación)</h4>` +
        mfKeys.sort((a,b)=>(order[a]??9)-(order[b]??9)).map(k => {
          const f = mf[k] || {};
          const pctFactor = Math.round((f.factor ?? 1) * 100);
          return `<div class="wf-row"><span>${esc(labels[k]||k)} · n=${f.n ?? 0}</span><b>factor ${pctFactor}%${f.acc!=null?` · acc ${pct(f.acc)}`:""}</b></div>`;
        }).join("") + `</div>`;
    }
    const bt = perf?.backtest?.versions || [];
    if (bt.length) {
      html += `<div class="cal-wf"><h4>Backtesting por versión</h4>` +
        bt.map(v => `<div class="wf-row"><span>v${esc(v.version)} · n=${v.n}</span><b>LL ${v.log_loss ?? "—"} · Brier ${v.brier ?? "—"} · acc ${v.acc_ml!=null?pct(v.acc_ml):"—"}</b></div>`).join("") + `</div>`;
    }
    const sp = perf?.sample_progress;
    if (sp && sp.total != null) {
      const chips = (sp.per_day || []).slice(0, 10).map(d => `<span class="sp-chip">${esc(shortDate(d.date))} · ${d.n}</span>`).join("");
      html += `<div class="cal-wf"><h4>Progreso de muestra</h4>
        <div class="wf-row"><span>Liquidados</span><b>${sp.total} / ${sp.goal} (${sp.pct}%)</b></div>
        <div class="sp-bar"><i style="width:${Math.max(2, Math.min(100, sp.pct))}%"></i></div>
        <div class="sp-chips">${chips}</div>
        <div class="cal-note">Objetivo ~${sp.goal} liquidados para calibración fiable (~13/día → 2 semanas).</div>
      </div>`;
    }
    const clvMkt = perf?.clv_by_market || {};
    if (Object.keys(clvMkt).length) {
      const clvLabels = { total: "Total", spread: "Spread", ml: "Moneyline" };
      html += `<div class="cal-wf"><h4>CLV real por mercado</h4>` +
        ["total", "spread", "ml"].map((k) => {
          const m = clvMkt[k] || {};
          const meanTxt = m.mean_pct != null ? `${Number(m.mean_pct) >= 0 ? "+" : ""}${Number(m.mean_pct).toFixed(2)}%` : "—";
          return `<div class="wf-row"><span>${esc(clvLabels[k] || k)} · n=${m.n ?? 0}</span><b>${meanTxt}${m.beat_pct != null ? ` · beat ${Number(m.beat_pct).toFixed(1)}%` : ""}</b></div>`;
        }).join("") + `</div>`;
    }
    html += `<div class="cal-note">n=${cal.n} liquidados · método ${esc(cal.method||"platt")} · cierres=${cal.closing_count ?? 0} · CLV=${cal.clv_count ?? 0} · Moneyline local (walk-forward, sin datos futuros).</div>`;
    el.innerHTML = html;
  }

  // ---- PARLAY HISTORY ----
  function renderParlayHistory(data) {
    const el = $("#parlay-history");
    if (!el) return;
    if (!data || !data.has_data || !data.parlays || !data.parlays.length) {
      el.innerHTML = '<div class="empty">No hay parleys guardados para esta fecha.</div>';
      return;
    }
    const frag = document.createDocumentFragment();
    data.parlays.forEach(parlay => {
      const card = document.createElement("div");
      card.className = `parlay-card ${parlay.overall_result || "pending"}`;
      const summary = parlay.summary || {};
      const total = summary.total_legs || 0;
      const hits = summary.hits || 0;
      const misses = summary.misses || 0;
      const pending = summary.pending || 0;
      
      let legsHtml = "";
      (parlay.legs || []).forEach(leg => {
        const resultClass = leg.result || "pending";
        legsHtml += `
          <div class="parlay-leg ${resultClass}">
            <span class="parlay-leg-game">${esc(leg.game_id)}</span>
            <span class="parlay-leg-pick">${esc(leg.label || `${leg.market}:${leg.selection}`)}</span>
            <span class="parlay-leg-prob">${pct(leg.prob)}</span>
            <span class="parlay-leg-result ${resultClass}">${esc(leg.result_text)}</span>
          </div>
        `;
      });
      
      card.innerHTML = `
        <div class="parlay-header">
          <div class="parlay-meta">
            <span class="parlay-date">${esc(parlay.created_at?.split(" ")[0] || "")}</span>
            <span class="parlay-badge ${parlay.overall_result || "pending"}">${esc(parlay.overall_text || "PENDIENTE")}</span>
          </div>
          <div>
            <span class="parlay-odds">Cuota: ${n(parlay.odds)}</span>
            <span class="parlay-ev">EV: ${sgn(parlay.ev * 100, 1, "%")}</span>
          </div>
        </div>
        <div class="parlay-legs">${legsHtml}</div>
        <div class="parlay-summary">
          <span>Total: <b>${total}</b></span>
          <span class="hit">Acertados: <b>${hits}</b></span>
          <span class="miss">Fallados: <b>${misses}</b></span>
          <span class="pending">Pendientes: <b>${pending}</b></span>
        </div>
      `;
      frag.appendChild(card);
    });
    el.replaceChildren(frag);
  }

  function renderModelInfo(data) {
    const el = $("#model-info");
    if (!el) return;
    const m = data?.model || {};
    const c = data?.calibration || {};
    el.innerHTML = `
      <div class="metric"><label>VERSIÓN</label><b>${esc(m.version||"2.0")}</b></div>
      <div class="metric"><label>ENTRENADO</label><b>${esc(m.trained_at||"—")}</b></div>
      <div class="metric"><label>PARTIDOS</label><b>${esc(m.train_games||"—")}</b></div>
      <div class="metric"><label>CALIBRACIÓN</label><b>${esc(c.method||"Platt")}</b></div>`;
  }

  function renderFreshnessIndicator(data) {
    const el = $("#freshness-indicator");
    if (!el) return;
    const mode = data?.mode || "";
    const gen = data?.generated_at || null;
    const sourceAge = data?.age_hours == null ? NaN : Number(data.age_hours);
    const staleSources = Array.isArray(data?.stale_sources) ? data.stale_sources : [];
    let label = "Desconocido";
    let cls = "freshness-unknown";
    if (gen) {
      try {
        const d = new Date(gen.replace("Z", "+00:00"));
        const now = new Date();
        const generatedHours = (now - d) / (1000 * 60 * 60);
        const hours = Number.isFinite(sourceAge) ? sourceAge : generatedHours;
        const absHours = Math.abs(hours);
        if (staleSources.length) {
          label = `Desfasado (${hours.toFixed(1)}h)`;
          cls = "freshness-stale";
        } else if (absHours <= 6) {
          label = `Fresco (${hours.toFixed(1)}h)`;
          cls = "freshness-fresh";
        } else if (absHours <= 12) {
          label = `Moderado (${hours.toFixed(1)}h)`;
          cls = "freshness-moderate";
        } else {
          label = `Desfasado (${hours.toFixed(1)}h)`;
          cls = "freshness-stale";
        }
        const modeLabel = mode === "static_slim" ? " · solo lectura" : "";
        const staleLabel = staleSources.length ? ` · Fuentes antiguas: ${staleSources.join(", ")}` : "";
        el.innerHTML = `<span class="freshness-badge ${cls}" title="${label}${modeLabel}${staleLabel}">${label}</span>`;
      } catch (e) {
        el.innerHTML = `<span class="freshness-badge freshness-unknown" title="generated_at inválido">Inválido</span>`;
      }
    } else {
      el.innerHTML = `<span class="freshness-badge freshness-unknown" title="Sin metadatos de frescura">Sin datos</span>`;
    }
  }

  // ---- INJURY MODAL ----
  $("#injury-cancel")?.addEventListener("click", () => { const m = $("#injury-modal"); if (m) m.hidden = true; });
  $("#injury-cancel-2")?.addEventListener("click", () => { const m = $("#injury-modal"); if (m) m.hidden = true; });
  $("#injury-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const team = $("#injury-team")?.value;
    const player = $("#injury-player")?.value?.trim();
    const impact = Number($("#injury-impact")?.value);
    const status = $("#injury-status")?.value;
    if (!team || !player) return toast("Completa campos");
    try {
      const r = await fetch(apiPath("/api/injury/adjust"), {
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({team,player,impact,status})
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error||"Error");
      toast(`Guardado: ${player}`);
      const m = $("#injury-modal"); if (m) m.hidden = true;
      getState();
    } catch(err) { toast(`Error: ${err.message}`); }
  });

  // ---- AGENTS ----
  async function fetchAgents() {
    const gameId = state.gameId || null;
    try {
      const url = gameId ? `/api/agents?game_id=${encodeURIComponent(gameId)}` : "/api/agents";
      const r = await fetch(url);
      if (!r.ok) throw new Error("Error al cargar agentes");
      const data = await r.json();
      renderAgents(data);
    } catch (err) {
      const el = $("#agents-grid");
      if (el) el.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
    }
  }

  // ---- PARLAY HISTORY ----
  async function loadParlayHistory() {
    const dateInput = $("#parlay-history-date");
    const date = dateInput ? dateInput.value : (state.date || localTodayISO());
    try {
      const r = await fetch(apiPath(`/api/parlays_history?date=${encodeURIComponent(date)}`));
      if (!r.ok) throw new Error("Error al cargar historial de parleys");
      const data = await r.json();
      renderParlayHistory(data);
    } catch (err) {
      const el = $("#parlay-history");
      if (el) el.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
    }
  }

  function renderAgents(data) {
    const el = $("#agents-grid");
    if (!el) return;
    if (!data || !data.agents || !data.agents.length) {
      el.innerHTML = '<div class="empty">Sin datos de agentes</div>';
      return;
    }
    const frag = document.createDocumentFragment();
    data.agents.forEach(a => {
      const card = document.createElement("div");
      card.className = "agent-card";
      card.style.setProperty("--agent-color", a.color);
      const act = a.activity || {};
      let actHtml = "";
      for (const [key, val] of Object.entries(act)) {
        if (key === "two_picks" && Array.isArray(val)) {
          const picks = val.map(p => `<span class="agent-pick">${esc(p.label)}</span>`).join("");
          if (picks) actHtml += `<div class="agent-activity-row"><span class="agent-activity-label">2 picks</span><span class="agent-activity-value">${picks}</span></div>`;
        } else if (key === "learning_adjustments_saved" || key === "learning_trace_saved") {
          const lbl = key === "learning_adjustments_saved" ? "Ajustes AUDITOR guardados" : "Trace AUDITOR guardado";
          actHtml += `<div class="agent-activity-row"><span class="agent-activity-label">${lbl}</span><span class="agent-activity-value">${val ? "Sí" : "No"}</span></div>`;
        } else if (key === "detail") {
          actHtml += `<div class="agent-activity-row"><span class="agent-activity-label">${esc(key)}</span><span class="agent-activity-value">${esc(val)}</span></div>`;
        } else if (key === "last") {
          actHtml += `<div class="agent-activity-row"><span class="agent-activity-label">Último sync</span><span class="agent-activity-value">${esc(val || "—")}</span></div>`;
        } else if (key === "live_selected") {
          actHtml += `<div class="agent-activity-row"><span class="agent-activity-label">Live seleccionado</span><span class="agent-activity-value">${val ? "Sí" : "No"}</span></div>`;
        } else if (val !== undefined && val !== null && typeof val === "object") {
          for (const [k2, v2] of Object.entries(val)) {
            if (v2 !== undefined && v2 !== null) {
              actHtml += `<div class="agent-activity-row"><span class="agent-activity-label">${esc(k2)}</span><span class="agent-activity-value">${esc(v2)}</span></div>`;
            }
          }
        } else if (val !== undefined && val !== null) {
          actHtml += `<div class="agent-activity-row"><span class="agent-activity-label">${esc(key)}</span><span class="agent-activity-value">${esc(val)}</span></div>`;
        }
      }
      card.innerHTML = `
        <div class="agent-header">
          <div class="agent-icon" aria-hidden="true"><svg>${a.icon}</svg></div>
          <div class="agent-info">
            <div class="agent-id">${esc(a.id)}</div>
            <div class="agent-role">${esc(a.role)}</div>
            <div class="agent-network">${esc(a.network)}</div>
          </div>
        </div>
        <div class="agent-detail">${esc(a.detail)}</div>
        <div class="agent-activity">${actHtml}</div>
      `;
      frag.appendChild(card);
    });
    el.replaceChildren(frag);
  }

  // ---- INIT ----
  getState();
  $("#refresh-btn")?.addEventListener("click", () => getState(true));
  window.addEventListener("online", () => {
    if (IS_CAPACITOR_APP) getState(true);
  });
  // Initialize parlay history date to yesterday
  const phd = $("#parlay-history-date");
  if (phd) phd.value = localYesterdayISO();
  // Reintento tras carga completa (evita pantalla en blanco por recursos/timing).
  window.addEventListener("load", () => { if (!state.data) getState(); });
  // Fallback: si tras 2.5 s la lista sigue en "Cargando", reintentar.
  setTimeout(() => {
    const list = $("#game-list");
    if (list && list.querySelector(".loading")) {
      if (state.data) { try { renderGames(state.data.games || []); } catch (e) {} }
      else getState();
    }
  }, 2500);
  // Sondeo en vivo: refresca el estado cada 6 s (pausa si la pestaña está oculta).
  setInterval(() => {
    if (!document.hidden) getState();
  }, 6000);

  // ---- Toggle de panel de los 2 Picks ----
  document.addEventListener("click", (e) => {
    const btn = e.target.closest(".expand-btn");
    if (!btn) return;
    const targetId = btn.dataset.target;
    if (!targetId) return;
    const panel = document.getElementById(targetId);
    if (!panel) return;
    const isOpen = btn.getAttribute("aria-expanded") === "true";
    if (isOpen) {
      panel.hidden = true;
      btn.setAttribute("aria-expanded", "false");
      const arrow = btn.querySelector(".arrow");
      if (arrow) arrow.textContent = "▼";
    } else {
      panel.hidden = false;
      btn.setAttribute("aria-expanded", "true");
      const arrow = btn.querySelector(".arrow");
      if (arrow) arrow.textContent = "▲";
    }
  });

  // ---- Refresh injuries button ----
  document.addEventListener("click", async (e) => {
    const btn = e.target.closest(".refresh-injuries-btn");
    if (!btn) return;
    const gameId = btn.dataset.gameId;
    if (!gameId) return;
    const originalText = btn.textContent;
    btn.textContent = "⏳";
    btn.disabled = true;
    try {
      const resp = await fetch(apiPath(`/api/refresh_injuries?game_id=${gameId}`));
      const data = await resp.json();
      if (data.injuries && data.injuries.length > 0) {
        // Update the injury info in the panel
        const panel = btn.closest(".picks-panel");
        if (panel) {
          // Reload the page to get fresh data (simpler than DOM manipulation)
          location.reload();
        }
      }
      // Show brief feedback
      btn.textContent = "✅";
      setTimeout(() => { btn.textContent = originalText; btn.disabled = false; }, 1500);
    } catch (err) {
      btn.textContent = "❌";
      setTimeout(() => { btn.textContent = originalText; btn.disabled = false; }, 1500);
    }
  });

  // ---- Marcadores en vivo sobre las tarjetas renderizadas por servidor ----
  function updateLiveScoreDom(games) {
    if (!Array.isArray(games)) return;
    for (const g of games) {
      if (!g || !g.game_id) continue;
      const gid = CSS.escape(String(g.game_id));
      const card = document.querySelector(
        `.game-card[data-game-id="${gid}"], .game-card[data-id="${gid}"]`
      );
      if (!card) continue;
      const awayScoreEl = card.querySelector('.side-away .team-score, [data-side="away"] .team-score');
      const homeScoreEl = card.querySelector('.side-home .team-score, [data-side="home"] .team-score');
      const _stLow = String(g.status || "").toLowerCase();
      const _hasScore = (g.home_score || 0) > 0 || (g.away_score || 0) > 0;
      const _kindLiveFinal = _stLow.includes("final") || ["live", "in_progress", "in progress", "progress"].includes(_stLow) || _hasScore;
      if (awayScoreEl) awayScoreEl.textContent = _kindLiveFinal ? String(g.away_score ?? "") : "";
      if (homeScoreEl) homeScoreEl.textContent = _kindLiveFinal ? String(g.home_score ?? "") : "";

      const stateEl = card.querySelector(".center-cell .game-state, .gc-status");
      const st = String(g.status || "").toLowerCase();
      if (stateEl) {
        const isGc = stateEl.classList.contains("gc-status");
        if (st.includes("final")) {
          stateEl.className = isGc ? "gc-status final" : "game-state final";
          stateEl.textContent = "FINAL";
        } else if (["live", "in_progress", "in progress", "progress"].includes(st) || _hasScore) {
          if (isGc) {
            stateEl.className = "gc-status live";
            stateEl.textContent = `${g.period ? "Q" + g.period : "LIVE"}${g.clock ? " · " + g.clock : ""}`;
          } else {
            stateEl.className = "game-state live";
            stateEl.innerHTML = `<span class="live-dot"></span>${esc(g.period || "")}º <span class="game-clock">${esc(g.clock || "")}</span>`;
          }
        } else if (!isGc) {
          stateEl.className = "game-state";
          const _stMs2 = Date.parse(g.start_time_utc || g.start_time || "");
          const _pastStart = !Number.isNaN(_stMs2) && Date.now() - _stMs2 > 5 * 60000;
          stateEl.textContent = (g.start_time_label || clockText(g)) + (_pastStart ? " · Inicio inminente" : "");
        }
      }
      if (g.status) card.dataset.status = g.status;
    }
  }

  // ---- Auto-actualización de marcadores en vivo (respaldo cada 15 s) ----
  async function refreshLiveScores() {
    if (IS_CAPACITOR_APP && mobileSnapshotMode) return;
    const params = new URLSearchParams(location.search);
    const date = params.get("date") || state.date;
    if (!date) return;
    try {
      const resp = await fetch(apiPath(`/api/state?date=${encodeURIComponent(date)}&days=1`), { cache: "no-store" });
      const data = await resp.json();
      updateLiveScoreDom(data.games || data.live_games || []);
      if (typeof renderNbaStrips === "function") renderNbaStrips(data);
    } catch (e) {}
  }
  // Sondeo de marcadores en vivo sin reconstruir filas ni cerrar paneles.
  async function refreshFootballLive() {
    if (IS_CAPACITOR_APP && mobileSnapshotMode) return;
    const view = document.getElementById("football-view");
    if (!view || view.hidden) return;
    try {
      const params = new URLSearchParams();
      if (footballComp) params.set("competition", footballComp);
      if (footballTomorrow) params.set("tomorrow", "1");
      else if (footballDate) params.set("date", footballDate);
      const qs = params.toString() ? `?${params.toString()}` : "";
      const resp = await fetch(apiPath(`/api/football/matches${qs}`), { cache: "no-store" });
      const data = await resp.json();
      (data.matches || []).forEach((m) => {
        const row = document.querySelector(`.football-row[data-match-id="${m.id}"]`);
        if (!row) return;
        const st = String(m.status || "").toLowerCase();
        const live = st.includes("progress") || st.includes("live");
        const fin = st.includes("final");
        const pill = row.querySelector(".football-status-pill");
        if (pill) {
          pill.textContent = fin ? "TC" : live ? (m.clock || m.status_detail || "En vivo") : pill.textContent;
          pill.className = "football-status-pill" + (live ? " live" : fin ? " final" : "");
        }
        const scoreEl = row.querySelector(".football-score");
        if (scoreEl && (live || fin) && m.home_goals != null && m.away_goals != null) {
          scoreEl.textContent = `${m.home_goals} - ${m.away_goals}`;
          scoreEl.classList.remove("scheduled");
        }
      });
    } catch (e) { /* reintenta en el siguiente ciclo */ }
  }
  setInterval(refreshFootballLive, 12000);

  // ---- Navegación unificada de vistas ----
  function showView(view) {
    const map = {
      schedules: ".games-section",
      standings: "#standings-view",
      stats: "#stats-view",
      odds: "#odds-view",
      performance: "#performance-view",
      learning: "#learning-view",
      h2h: "#h2h-view",
      matchups: "#matchups-view",
      football: "#football-view",
      nhl: "#nhl-view",
      live: "#live-view",
    };
    Object.values(map).forEach((sel) => {
      const el = document.querySelector(sel);
      if (el) el.hidden = true;
    });
    const target = document.querySelector(map[view] || map.schedules);
    if (target) target.hidden = false;
    // Un solo ítem de sidebar activo según la vista (evita doble resaltado).
    document.querySelectorAll(".sidebar-left .nav-item").forEach((n) => n.classList.remove("active"));
    const navTarget = document.querySelector(`[data-side-view="${view}"]`)
      || (view === "schedules" ? document.querySelector(".sidebar-left .nav-item") : null);
    if (navTarget) navTarget.classList.add("active");
    if (view === "football") loadFootball();
    if (view === "nhl") loadNhl();
    if (view === "live") loadLiveView();
    if (view === "standings" && sportState.standings === "NHL") loadNhlStandings();
    if (view === "performance" && sportState.performance === "NHL") loadNhlPerformanceView();
    if (view === "learning" && sportState.learning === "NHL") loadNhlLearning();
    if (view === "h2h" && sportState.h2h === "NHL") loadNhlH2hTeams();
    if (view === "matchups" && sportState.matchups === "NHL") loadNhlMatchups();
    document.body.classList.toggle("view-nhl", view === "nhl");
    const subtitle = document.querySelector(".sidebar-header .subtitle");
    if (subtitle) subtitle.textContent = view === "nhl" ? "NHL" : "NBA";
  }

  // ---- Fútbol (distribucion FotMob: jornada, tarjetas y acordeon) ----
  const FOOTBALL_ORDER = ["PL", "PD", "SA", "BL1", "FL1", "CL", "EL", "ECL"];
  const FOOTBALL_TITLES = {
    PL: "Inglaterra - Premier League", PD: "España - LaLiga", SA: "Italia - Serie A",
    BL1: "Alemania - Bundesliga", FL1: "Francia - Ligue 1",
    CL: "UEFA - Champions League", EL: "UEFA - Europa League", ECL: "UEFA - Conference League",
  };
  const FOOTBALL_MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];
  let footballChipsBuilt = false;
  let footballMatches = [];
  let footballComp = "";
  let footballDate = (() => {
    const q = new URLSearchParams(location.search).get("date");
    return /^\d{4}-\d{2}-\d{2}$/.test(q || "") ? q : dateKey();
  })();
  let footballTomorrow = false;
  let footballLiveOnly = false;
  let footballByTime = true;
  let footballQuery = "";
  let footballOpenId = null;
  const footballDetailCache = new Map();
  const footballKnownDates = new Set();

  function footballMonogram(name) {
    const words = String(name || "?").trim().split(/\s+/).filter(Boolean);
    if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase();
    return String(name || "?").slice(0, 3).toUpperCase();
  }

  // Escudo servido por nuestro servidor (/api/football/logo/<id>, cacheado)
  // con fallback a monograma circular si falta/falla la imagen.
  function footballLogoHtml(name, logoUrl, teamId) {
    const mono = `<span class="football-mono">${esc(footballMonogram(name))}</span>`;
    const src = teamId ? apiPath(`/api/football/logo/${teamId}`) : (logoUrl || "");
    if (!src) return mono;
    return `<span class="football-logo-wrap"><img class="football-logo" src="${esc(src)}" alt="${esc(name)}" loading="lazy" onerror="this.remove()">${mono}</span>`;
  }

  function footballShortDate(iso) {
    const parts = String(iso || "").split("-");
    if (parts.length !== 3) return String(iso || "");
    return `${Number(parts[2])} ${FOOTBALL_MONTHS[Number(parts[1]) - 1] || ""}`;
  }

  function footballTimePart(iso) {
    const raw = String(iso || "");
    const hasOffset = /(?:Z|[+-]\d{2}:\d{2})$/i.test(raw);
    if (hasOffset) {
      const instant = new Date(raw);
      if (!Number.isNaN(instant.getTime())) {
        const parts = new Intl.DateTimeFormat("en-US", {
          timeZone: "America/Caracas", hour: "numeric", minute: "2-digit", hour12: true
        }).formatToParts(instant);
        const hour = parts.find((part) => part.type === "hour")?.value;
        const minute = parts.find((part) => part.type === "minute")?.value;
        const period = parts.find((part) => part.type === "dayPeriod")?.value?.toLowerCase();
        if (hour && minute && period) return `${hour}:${minute} ${period === "pm" ? "p.m." : "a.m."} (UTC-4)`;
      }
    }
    const m = raw.match(/(\d{1,2}):(\d{2})/);
    if (!m) return null;
    let h = Number(m[1]);
    const suffix = h >= 12 ? "p.m." : "a.m.";
    h = h % 12 || 12;
    return `${h}:${m[2]} ${suffix} (UTC-4)`;
  }

  // Centro de la fila: hora local del saque si viene informada; si no, fecha corta.
  function footballKickoffLabel(iso) {
    return footballTimePart(iso) || footballShortDate(String(iso || "").slice(0, 10));
  }

  function footballDateTimeLabel(iso) {
    const d = footballShortDate(String(iso || "").slice(0, 10));
    const t = footballTimePart(iso);
    return t ? `${d} · ${t}` : d;
  }

  function footballDateLabel() {
    if (footballTomorrow) return "Mañana";
    if (!footballDate || footballDate === dateKey()) return "Hoy";
    const p = footballDate.split("-");
    return `${Number(p[2])} ${FOOTBALL_MONTHS[Number(p[1]) - 1] || ""} ${p[0]}`;
  }

  function footballIsLive(m) {
    const s = String(m.status || "").toLowerCase();
    return s.includes("progress") || s.includes("live") || s.includes("in play");
  }

  function footballIsFinal(m) {
    return String(m.status || "").toLowerCase().includes("final");
  }

  async function loadFootball() {
    const chipsEl = document.getElementById("football-competitions");
    const matchesEl = document.getElementById("football-matches");
    if (!chipsEl || !matchesEl) return;
    bindFootballControls();
    try {
      if (!footballChipsBuilt) {
        const resp = await fetch(apiPath("/api/football/competitions"), { cache: "no-store" });
        const data = await resp.json();
        const comps = (data.competitions || []).slice().sort((x, y) => FOOTBALL_ORDER.indexOf(x.code) - FOOTBALL_ORDER.indexOf(y.code));
        const all = [{ code: "", name: "Todas" }].concat(comps);
        chipsEl.innerHTML = "";
        all.forEach((c) => {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "football-chip" + (c.code === footballComp ? " active" : "");
          b.textContent = c.name;
          b.addEventListener("click", () => {
            chipsEl.querySelectorAll(".football-chip").forEach((x) => x.classList.remove("active"));
            b.classList.add("active");
            footballComp = c.code;
            footballOpenId = null;
            loadFootball();
          });
          chipsEl.appendChild(b);
        });
        footballChipsBuilt = true;
      }
      if (!footballKnownDates.size) {
        // Primera carga: descubrir fechas futuras (>= hoy) para que la
        // navegacion Hoy -> manana tenga paradas reales; la lista visible
        // sigue filtrada al dia seleccionado en renderFootballList.
        const fres = await fetch(apiPath(`/api/football/matches?from=${encodeURIComponent(dateKey())}`), { cache: "no-store" });
        const fdata = await fres.json();
        footballMatches = fdata.matches || [];
        footballMatches.forEach((m) => { const d = String(m.match_date || "").slice(0, 10); if (d) footballKnownDates.add(d); });
        if (footballComp) footballMatches = footballMatches.filter((m) => m.competition_code === footballComp);
      } else {
        const params = new URLSearchParams();
        if (footballComp) params.set("competition", footballComp);
        if (footballTomorrow) {
          const d = new Date();
          d.setDate(d.getDate() + 1);
          params.set("tomorrow", "1");
        } else if (footballDate) {
          params.set("date", footballDate);
        }
        const qs = params.toString() ? `?${params.toString()}` : "";
        const mresp = await fetch(apiPath(`/api/football/matches${qs}`), { cache: "no-store" });
        const mdata = await mresp.json();
        footballMatches = mdata.matches || [];
        footballMatches.forEach((m) => { const d = String(m.match_date || "").slice(0, 10); if (d) footballKnownDates.add(d); });
      }
      renderFootballList();
      if (typeof densityState !== "undefined" && densityState.football === "expanded") {
        const firstRow = document.querySelector("#football-matches .football-row");
        if (firstRow && !firstRow.classList.contains("open")) firstRow.click();
      }
    } catch (e) {
      matchesEl.textContent = "Fútbol no disponible ahora.";
    }
  }

  function bindFootballControls() {
    const prev = document.getElementById("football-prev");
    const next = document.getElementById("football-next");
    const today = document.getElementById("football-today");
    const liveBtn = document.getElementById("football-live-toggle");
    const timeBtn = document.getElementById("football-time-toggle");
    const input = document.getElementById("football-filter-text");
    if (prev && !prev.dataset.bound) {
      prev.dataset.bound = "1";
      prev.addEventListener("click", () => stepFootballDate(-1));
      next.addEventListener("click", () => stepFootballDate(1));
      today.addEventListener("click", () => { footballDate = dateKey(); footballTomorrow = false; footballOpenId = null; loadFootball(); });
      liveBtn.addEventListener("click", () => {
        footballLiveOnly = !footballLiveOnly;
        liveBtn.classList.toggle("active", footballLiveOnly);
        footballOpenId = null;
        renderFootballList();
      });
      timeBtn.addEventListener("click", () => {
        footballByTime = !footballByTime;
        timeBtn.classList.toggle("active", footballByTime);
        renderFootballList();
      });
      input.addEventListener("input", () => {
        footballQuery = String(input.value || "").trim().toLowerCase();
        renderFootballList();
      });
    }
    if (today) today.textContent = footballDateLabel();
  }

  function stepFootballDate(step) {
    const dates = Array.from(footballKnownDates).filter((d) => d >= dateKey()).sort();
    const stops = [dateKey()].concat(dates).filter((d, i, arr) => arr.indexOf(d) === i).sort();
    let idx = stops.indexOf(footballDate);
    if (idx < 0) idx = 0;
    idx = Math.max(0, Math.min(stops.length - 1, idx + step));
    footballDate = stops[idx];
    const _td = new Date(); _td.setDate(_td.getDate() + 1);
    footballTomorrow = footballDate === `${_td.getFullYear()}-${String(_td.getMonth()+1).padStart(2,"0")}-${String(_td.getDate()).padStart(2,"0")}`;
    footballOpenId = null;
    loadFootball();
  }

  function renderFootballList() {
    const matchesEl = document.getElementById("football-matches");
    const labelEl = document.getElementById("football-today");
    if (!matchesEl) return;
    if (labelEl) labelEl.textContent = footballDateLabel();
    let list = footballMatches.slice();
    if (footballDate) list = list.filter((m) => String(m.match_date || "").slice(0, 10) === footballDate);
    else list = list.filter((m) => String(m.match_date || "").slice(0, 10) >= dateKey());
    if (footballLiveOnly) list = list.filter((m) => footballIsLive(m));
    if (footballQuery) list = list.filter((m) => `${m.home} ${m.away}`.toLowerCase().includes(footballQuery));
    const byComp = {};
    list.forEach((m) => { (byComp[m.competition_code] = byComp[m.competition_code] || []).push(m); });
    let codes = FOOTBALL_ORDER.filter((c) => byComp[c]);
    if (footballByTime) {
      codes = codes.slice().sort((a, b) => String((byComp[a][0] || {}).match_date || "").localeCompare(String((byComp[b][0] || {}).match_date || "")));
    }
    matchesEl.innerHTML = "";
    codes.forEach((code) => {
      const grp = document.createElement("div");
      grp.className = "football-group";
      const head = document.createElement("button");
      head.type = "button";
      head.className = "football-group-head";
      head.innerHTML = `<span class="football-badge">${esc(code)}</span><span class="football-group-name">${esc(FOOTBALL_TITLES[code] || code)}</span><span class="football-group-arrow">▾</span>`;
      const body = document.createElement("div");
      body.className = "football-group-body";
      head.addEventListener("click", () => grp.classList.toggle("collapsed"));
      grp.appendChild(head);
      const rows = byComp[code].slice().sort((x, y) => String(x.match_date).localeCompare(String(y.match_date)));
      rows.forEach((m) => body.appendChild(buildFootballRow(m)));
      grp.appendChild(body);
      matchesEl.appendChild(grp);
    });
    if (!list.length) matchesEl.textContent = footballLiveOnly ? "Sin partidos en vivo ahora." : "Sin partidos para este filtro.";
  }

  function buildFootballRow(m) {
    const wrap = document.createElement("div");
    wrap.className = "football-matchwrap";
    const isLive = footballIsLive(m);
    const isFinal = footballIsFinal(m);
    const pillTxt = isFinal ? "TC" : isLive ? esc(m.clock || m.status_detail || "En vivo") : "Programado";
    const pillCls = isLive ? "football-status-pill live" : isFinal ? "football-status-pill final" : "football-status-pill";
    const centerTxt = (isLive || isFinal) && (m.home_goals != null && m.away_goals != null)
      ? `${esc(m.home_goals)} - ${esc(m.away_goals)}`
      : esc(footballKickoffLabel(m.match_date));
    const row = document.createElement("button");
    row.type = "button";
    row.className = "football-row";
    row.dataset.matchId = m.id;
    row.innerHTML = `<span class="${pillCls}">${pillTxt}</span><span class="football-center"><span class="football-team home">${esc(m.home)}</span>${footballLogoHtml(m.home, m.home_logo, m.home_team_id)}<span class="football-score ${isLive || isFinal ? "" : "scheduled"}">${centerTxt}</span>${footballLogoHtml(m.away, m.away_logo, m.away_team_id)}<span class="football-team away">${esc(m.away)}</span></span><span class="football-action"><span class="football-hint">Ver picks</span><span class="football-arrowbtn">▸</span></span>`;
    const panel = document.createElement("div");
    panel.className = "football-panel";
    row.addEventListener("click", () => toggleFootballPanel(m, row, panel));
    wrap.appendChild(row);
    wrap.appendChild(panel);
    return wrap;
  }

  async function toggleFootballPanel(m, row, panel) {
    const opening = footballOpenId !== m.id;
    document.querySelectorAll(".football-row.open").forEach((r) => r.classList.remove("open"));
    document.querySelectorAll(".football-panel.open").forEach((p) => p.classList.remove("open"));
    footballOpenId = opening ? m.id : null;
    if (!opening) return;
    row.classList.add("open");
    panel.classList.add("open");
    if (!panel.innerHTML) panel.innerHTML = `<div class="football-detail-lambda">Cargando análisis…</div>`;
    try {
      let a = footballDetailCache.get(m.id);
      if (!a) {
        const resp = await fetch(apiPath(`/api/football/analysis?match_id=${encodeURIComponent(m.id)}`), { cache: "no-store" });
        a = await resp.json();
        footballDetailCache.set(m.id, a);
      }
      panel.innerHTML = a.error ? `<div class="football-detail-lambda">${esc(a.error)}</div>` : footballDetailHtml(a);
    } catch (e) {
      panel.innerHTML = `<div class="football-detail-lambda">Detalle no disponible.</div>`;
    }
  }

  // Etiqueta legible del pick: nunca home/away crudos (la API ya envia el
  // nombre del equipo; esto cubre cualquier payload heredado).
  function footballPickLabel(p, a) {
    const H = (a.match && a.match.home) || "Local";
    const A = (a.match && a.match.away) || "Visitante";
    const sel = String(p.selection || "");
    if (p.market === "1X2") return sel === "home" ? `${H} (1X2)` : sel === "away" ? `${A} (1X2)` : "Empate (1X2)";
    if (p.market === "DNB") return `${sel === "home" ? H : A} (Sin Empate · DNB)`;
    if (p.market === "AH") return `${sel === "home" ? H : A} (${p.line != null ? (Number(p.line) > 0 ? "+" : "") + Number(p.line).toFixed(2) : ""} AH)`;
    if (p.market === "DC") return sel === "1X" ? `${H} o Empate (1X)` : sel === "12" ? `${H} o ${A} (12)` : `${A} o Empate (X2)`;
    if (p.market === "OU") return `${sel === "over" ? "Más de" : "Menos de"} ${p.line} goles`;
    if (p.market === "BTTS") return sel === "yes" ? "Ambos Marcan · Sí" : "Ambos Marcan · No";
    return p.label || sel;
  }

  function footballDetailHtml(a) {
    const picks = (a.picks2 && a.picks2.length)
      ? a.picks2.slice(0, 2)
      : (a.pick ? [a.pick] : (a.reanalysis ? [a.reanalysis] : []));
    const cards = picks.length ? picks.map((p) => {
      const ev = p.ev_pct == null ? "—" : `${p.ev_pct > 0 ? "+" : ""}${Number(p.ev_pct).toFixed(1)}%`;
      const cls = p.ev_pct != null && p.ev_pct > 0 ? "football-ev-pos" : "football-ev-neg";
      const poolBase = p.pool === "goles" ? "GOLES" : "RESULTADO";
      const pool = (!a.pick && a.reanalysis) ? `Reevaluación · ${poolBase}` : `${poolBase}${a.pick_frozen ? " · Congelado" : ""}`;
      const stake = p.stake_units ? ` · Stake ${Number(p.stake_units).toFixed(2)}u` : "";
      const reasonsHtml = (p.reasons || []).map((r) => `<div class="football-pick-reason">· ${esc(r)}</div>`).join("");
      const noOdds = p.odds == null;
      const oddsTxt = noOdds ? "Sin cuota de mercado" : Number(p.odds).toFixed(2);
      const evTxt = noOdds ? "EV pendiente" : `<span class="${cls}">EV ${ev}</span>`;
      const actionCls = String(p.action || "").toLowerCase() === "veto" ? "football-action-veto" : "";
      return `<div class="football-pick-card"><div class="football-pick-pool">${pool}</div><div class="football-pick-label">${esc(footballPickLabel(p, a))}</div><div class="football-pick-meta">Prob. ${(Number(p.prob || 0) * 100).toFixed(1)}% · ${oddsTxt} · ${evTxt}</div><div class="football-pick-action ${actionCls}">${noOdds ? "Modelo sin cuota" : esc(p.action || "")}${stake}</div>${reasonsHtml}</div>`;
    }).join("") : `<div class="football-detail-lambda">Sin pick con valor tras filtros (cuota ≥1.36 / −278 y EV; BTTS puede salir por modelo ≥60% sin cuota).</div>`;
    const p1x2 = (a.markets && a.markets["1X2"]) || {};
    const bar = `<div class="football-probbar"><span class="fb-home" style="width:${(p1x2.home || 0) * 100}%"></span><span class="fb-draw" style="width:${(p1x2.draw || 0) * 100}%"></span><span class="fb-away" style="width:${(p1x2.away || 0) * 100}%"></span></div><div class="football-probbar-labels"><span>${esc(a.match.home)} ${((p1x2.home || 0) * 100).toFixed(0)}%</span><span>Empate ${((p1x2.draw || 0) * 100).toFixed(0)}%</span><span>${esc(a.match.away)} ${((p1x2.away || 0) * 100).toFixed(0)}%</span></div>`;
    const stTxt = a.match.status && String(a.match.status).toLowerCase().includes("final") ? "Final"
      : footballIsLive(a.match) ? `En vivo · ${esc(a.match.clock || a.match.status_detail || "")}` : "Programado";
    const audit = a.audit || {};
    const auditLine = audit.settled_total ? `<div class="football-audit-note">Auditoría ${esc(audit.competition || "")}: n=${audit.settled_total}${audit.avg_clv_pct != null ? ` · CLV ${audit.avg_clv_pct > 0 ? "+" : ""}${Number(audit.avg_clv_pct).toFixed(1)}%` : ""}${audit.pick_breaker && audit.pick_breaker.status === "triggered" ? " · precaución: stake reducido" : audit.pick_breaker && audit.pick_breaker.status === "caution" ? " · precaución" : ""}</div>` : "";
    return `<div class="football-detail-head"><div class="football-detail-comp">${esc(a.match.competition)} · ${esc(footballDateTimeLabel(a.match.date))} · ${stTxt}</div><div class="football-detail-teams"><span class="football-detail-team">${footballLogoHtml(a.match.home, a.match.home_logo, a.match.home_team_id)}<span>${esc(a.match.home)}</span></span><span class="football-vs">vs</span><span class="football-detail-team">${footballLogoHtml(a.match.away, a.match.away_logo, a.match.away_team_id)}<span>${esc(a.match.away)}</span></span></div><div class="football-detail-lambda">Goles esperados λ ${a.lambdas.home} - ${a.lambdas.away}</div></div>${bar}<div class="football-picks">${cards}</div>${auditLine}`;
  }


  // ---- NHL (Moneyline 2 vías, Puck Line, Total, Team Totals; máx. 2 picks) ----
  let nhlGames = [];
  let nhlDate = dateKey();
  let nhlFilter = "all";
  let nhlQuery = "";
  let nhlAudit = { n_predictions: 0, n_settled: 0, synthesized: false };
  let nhlTodayLocal = null;
  let nhlDateTouched = false;
  const nhlOpenIds = new Set();

  function nhlShiftedDate(days) {
    const parts = nhlDate.split("-").map(Number);
    const d = new Date(parts[0], (parts[1] || 1) - 1, (parts[2] || 1) + days);
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    return `${d.getFullYear()}-${mm}-${dd}`;
  }

  function nhlGoalieHtml(side, goalie) {
    if (!goalie || !goalie.name) return `<span class="nhl-goalie nhl-goalie-unknown">${esc(side)} Portero: Sin confirmar</span>`;
    const sv = goalie.save_pct != null ? ` (SV% ${String(Number(goalie.save_pct).toFixed(3)).replace(/^0/, "")})` : "";
    const cls = goalie.confirmed ? "nhl-goalie-confirmed" : "nhl-goalie-probable";
    const act = goalie.updated_at ? ` — act. ${footballTimePart(goalie.updated_at) || ""}` : "";
    const statusTxt = goalie.confidence || goalie.status || "";
    return `<span class="nhl-goalie ${cls}">${esc(side)} Portero: ${esc(goalie.name)} — ${esc(statusTxt)}${sv}${act}</span>`;
  }

  function nhlPickBoxHtml(p) {
    const probPct = p.prob_pct != null ? Number(p.prob_pct).toFixed(1) : (p.prob != null ? (Number(p.prob) * 100).toFixed(1) : "—");
    const oddsTxt = p.odds != null ? Number(p.odds).toFixed(2) : "pendiente";
    const evTxt = p.ev_pct == null
      ? `<span class="football-ev-neg">EV pendiente</span>`
      : `<span class="${Number(p.ev_pct) > 0 ? "football-ev-pos" : "football-ev-neg"}">EV ${Number(p.ev_pct) > 0 ? "+" : ""}${Number(p.ev_pct).toFixed(1)}%</span>`;
    const pool = `${esc(p.market_label || "")}${p.frozen ? " · Congelado" : ""}${(p.ev_pct != null && Number(p.ev_pct) <= 0) ? " · Informativo (-EV)" : ""}`;
    const resTxtNhl = (p.result_label && p.result_label !== "Pendiente") ? ` · <span class="gc-pick-result rs-${p.settlement_status || "pending"}">${esc(p.result_label)}</span>` : "";
    return `<div class="football-pick-card"><div class="football-pick-pool">${pool}</div><div class="football-pick-label">${esc(p.selection_label || p.label || "")}</div><div class="football-pick-meta">Prob. ${probPct}% · Cuota ${oddsTxt} · ${evTxt}${resTxtNhl}</div></div>`;
  }

  function nhlGoalieAdjHtml(abbr, goalie) {
    if (!goalie || !goalie.name || goalie.goalie_delta == null) return "";
    const sv = goalie.save_pct != null ? `SV% ${String(Number(goalie.save_pct).toFixed(3)).replace(/^0/, "")}` : "SV% —";
    const gsax = goalie.gsax_proxy != null ? Number(goalie.gsax_proxy) : null;
    const gsaxTxt = gsax != null ? `, GSAx proxy ${gsax >= 0 ? "+" : ""}${gsax.toFixed(1)}` : "";
    return `<div class="nhl-goalie-adj">${esc(abbr)} Ajuste portero: ${Number(goalie.goalie_delta) >= 0 ? "+" : ""}${Number(goalie.goalie_delta).toFixed(2)} goles (${sv}${gsaxTxt})</div>`;
  }

  function nhlMetricsHtml(g) {
    const m = g.metrics || {};
    if (!m || m.corsi_pct == null) return "";
    const pct = (v) => (v != null ? `${(Number(v) * 100).toFixed(1)}%` : "—");
    const num = (v) => (v != null ? Number(v).toFixed(1) : "—");
    return `<div class="nhl-metric-chips"><span class="nhl-metric-chip">Corsi ${pct(m.corsi_pct)}</span><span class="nhl-metric-chip">PDO ${num(m.pdo)}</span><span class="nhl-metric-chip">PP ${pct(m.pp_pct)}</span><span class="nhl-metric-chip">PK ${pct(m.pk_pct)}</span><span class="nhl-metric-chip">source: ${esc(g.metrics_source || m.source || "proxy")}</span></div>`;
  }

  function nhlDetailHtml(g) {
    const probs = g.probabilities || {};
    const proj = g.projection || {};
    const lamH = g.expected_goals && g.expected_goals.lambda_home != null ? g.expected_goals.lambda_home : proj.exp_home_goals;
    const lamA = g.expected_goals && g.expected_goals.lambda_away != null ? g.expected_goals.lambda_away : proj.exp_away_goals;
    const isFinal = String(g.status || "").toLowerCase().includes("final");
    const stTxt = isFinal ? "Final" : g.is_live ? `En juego${g.clock ? " · " + esc(g.clock) : ""}` : "Programado";
    const picksListRaw = (g.picks && g.picks.length ? g.picks : g.two_picks || []);
    const posPicksNhl = picksListRaw.filter((p) => p.ev_pct != null && Number(p.ev_pct) > 0);
    const picksList = posPicksNhl.length === 1 ? posPicksNhl : picksListRaw;
    const picksHtml = g.frozen_missing
      ? `<div class="no-picks-banner">${esc(g.frozen_reason || "Sin pick congelado registrado")}</div>`
      : (picksList.length
        ? picksList.slice(0, 2).map(nhlPickBoxHtml).join("")
        : `<div class="football-detail-lambda">Sin pick con valor tras filtros.</div>`);
    const bar = `<div class="football-probbar"><span class="fb-home" style="width:${(probs.reg_home_win || 0) * 100}%"></span><span class="fb-draw" style="width:${(probs.reg_draw || 0) * 100}%"></span><span class="fb-away" style="width:${(probs.reg_away_win || 0) * 100}%"></span></div><div class="football-probbar-labels"><span>${esc(g.home_name || g.home_abbr)} ${((probs.reg_home_win || 0) * 100).toFixed(0)}%</span><span>Empate ${((probs.reg_draw || 0) * 100).toFixed(0)}%</span><span>${esc(g.away_name || g.away_abbr)} ${((probs.reg_away_win || 0) * 100).toFixed(0)}%</span></div>`;
    const injuries = (g.injuries || []).map((inj) => {
      const pos = inj.is_goalie ? " (POR)" : (inj.position ? ` (${esc(inj.position)})` : "");
      return `<span class="nhl-injury-chip">OUT ${esc(inj.name || inj.player_name || "")}${pos}${inj.status ? " · " + esc(inj.status) : ""}</span>`;
    }).join("");
    const goalieAdjHtml = [nhlGoalieAdjHtml(g.home_abbr, (g.goalies || {}).home), nhlGoalieAdjHtml(g.away_abbr, (g.goalies || {}).away)].filter(Boolean).join("");
    const metricsHtml = nhlMetricsHtml(g);
    const totalLineVal = (g.lines || {}).total;
    const fmtP = (v) => (v != null ? `${(Number(v) * 100).toFixed(1)}%` : "—");
    const total60Html = totalLineVal != null
      ? `<div class="nhl-total-lines">Total 60: Over ${esc(totalLineVal)} ${fmtP(probs.over_60)} · Total completo: Over ${esc(totalLineVal)} ${fmtP(probs.over_full)}</div>` : "";
    const staleHtml = g.odds_stale ? `<span class="nhl-stale-badge">Cuota vieja</span>` : "";
    const shotsHtml = (g.shots_home != null && g.shots_away != null)
      ? `<div class="nhl-total-lines">Tiros: ${esc(g.home_abbr)} ${esc(g.shots_home)} - ${esc(g.shots_away)} ${esc(g.away_abbr)}</div>` : "";
    const _lsH = g.linescores_home || [], _lsA = g.linescores_away || [];
    const linescoresHtml = (_lsH.length && _lsA.length)
      ? `<table class="nhl-linescores"><thead><tr><th></th>${_lsH.map((_, i) => `<th>${i === 3 ? "OT" : `${i + 1}P`}</th>`).join("")}<th>T</th></tr></thead><tbody><tr><td>${esc(g.home_abbr)}</td>${_lsH.map((v) => `<td>${esc(v ?? 0)}</td>`).join("")}<td>${esc(g.home_score ?? "")}</td></tr><tr><td>${esc(g.away_abbr)}</td>${_lsA.map((v) => `<td>${esc(v ?? 0)}</td>`).join("")}<td>${esc(g.away_score ?? "")}</td></tr></tbody></table>` : "";
    const venueHtml = g.venue ? `<div class="nhl-total-lines">Sede: ${esc(g.venue)}</div>` : "";
    const datePart = footballShortDate(String(g.game_date_local || String(g.start_time || "").slice(0, 10))).toUpperCase();
    const timePart = g.start_time_label || footballTimePart(g.start_time) || "";
    const audit = nhlAudit || {};
    const auditLine = `<div class="football-audit-note">Auditoría NHL: n=${audit.n_settled != null ? audit.n_settled : 0}${audit.synthesized ? " · sintetizado" : ""}</div>`;
    return `<div class="football-detail-head"><div class="football-detail-comp">NHL · ${esc(datePart)}${timePart ? " · " + esc(timePart) : ""} · ${esc(stTxt.toUpperCase())}</div><div class="football-detail-teams"><span class="football-detail-team">${footballLogoHtml(g.home_name || g.home_abbr, g.home_logo_url || "", null)}<span>${esc(g.home_name || g.home_abbr)}</span></span><span class="football-vs">vs</span><span class="football-detail-team">${footballLogoHtml(g.away_name || g.away_abbr, g.away_logo_url || "", null)}<span>${esc(g.away_name || g.away_abbr)}</span></span></div><div class="football-detail-lambda">Goles esperados λ ${lamH != null ? Number(lamH).toFixed(3) : "—"} - ${lamA != null ? Number(lamA).toFixed(3) : "—"}</div></div>${bar}${linescoresHtml}<div class="football-picks">${picksHtml}</div><div class="nhl-context"><div class="nhl-goalies">${nhlGoalieHtml(g.home_abbr, (g.goalies || {}).home)}${nhlGoalieHtml(g.away_abbr, (g.goalies || {}).away)}</div>${goalieAdjHtml ? `<div class="nhl-goalie-adjs">${goalieAdjHtml}</div>` : ""}${metricsHtml}${shotsHtml}${venueHtml}${total60Html}${staleHtml}${injuries ? `<div class="nhl-injuries">${injuries}</div>` : ""}<div class="nhl-settlement-note">Total y Moneyline (2 vías) incluyen OT/SO · ML 3 vías liquida a los 60 min</div></div>${auditLine}`;
  }

  function nhlRowHtml(g) {
    const open = nhlOpenIds.has(g.game_id);
    const isFinal = String(g.status || "").toLowerCase().includes("final");
    const pillTxt = isFinal ? "Final" : g.is_live ? esc(g.clock || "En vivo") : "Programado";
    const pillCls = g.is_live ? "football-status-pill live" : isFinal ? "football-status-pill final" : "football-status-pill";
    const centerTxt = (g.is_live || isFinal) && (g.home_score != null && g.away_score != null)
      ? `${esc(g.home_score)} - ${esc(g.away_score)}`
      : esc(`${footballShortDate(String(g.start_time || "").slice(0, 10))}${g.start_time_label ? " · " + g.start_time_label : ""}`);
    return `<div class="football-matchwrap nhl-matchwrap" data-nhl-game="${esc(g.game_id)}"><button type="button" class="football-row${open ? " open" : ""}" data-nhl-toggle="${esc(g.game_id)}" aria-expanded="${open ? "true" : "false"}"><span class="${pillCls}">${pillTxt}</span><span class="football-center"><span class="football-badge">NHL</span><span class="football-team home">${esc(g.home_name || g.home_abbr)}</span>${footballLogoHtml(g.home_name || g.home_abbr, g.home_logo_url || "", null)}<span class="football-score ${g.is_live || isFinal ? "" : "scheduled"}">${centerTxt}</span>${footballLogoHtml(g.away_name || g.away_abbr, g.away_logo_url || "", null)}<span class="football-team away">${esc(g.away_name || g.away_abbr)}</span></span><span class="football-action"><span class="football-hint">Ver picks</span><span class="football-arrowbtn">▸</span></span></button><div class="football-panel${open ? " open" : ""}">${nhlDetailHtml(g)}</div></div>`;
  }

  function renderNhl() {
    const box = document.getElementById("nhl-matches");
    if (!box) return;
    const q = nhlQuery.trim().toLowerCase();
    const filtered = nhlGames.filter((g) => {
      if (nhlFilter === "upcoming" && String(g.status || "").toLowerCase() === "final") return false;
      if (nhlFilter === "edge" && !g.has_edge) return false;
      if (nhlFilter === "tt" && !g.has_team_totals) return false;
      if (q) {
        const hay = `${g.away_name || ""} ${g.home_name || ""} ${g.away_abbr || ""} ${g.home_abbr || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    box.innerHTML = filtered.length
      ? filtered.map(nhlRowHtml).join("")
      : `<div class="empty-state">Sin partidos NHL para esta fecha/filtro</div>`;
    if (typeof renderNhlStrip === "function") renderNhlStrip();
    if (typeof renderNhlTrends === "function") renderNhlTrends();
    if (typeof renderNhlAuditPanel === "function") renderNhlAuditPanel();
  }

  function syncNhlDatePills() {
    const todayIso = nhlTodayLocal || dateKey();
    const parts = todayIso.split("-").map(Number);
    if (parts.length !== 3 || parts.some(Number.isNaN)) return;
    const fmt = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    const base = new Date(parts[0], parts[1] - 1, parts[2]);
    const yest = new Date(base); yest.setDate(yest.getDate() - 1);
    const tom = new Date(base); tom.setDate(tom.getDate() + 1);
    document.getElementById("nhl-prev")?.classList.toggle("active", nhlDate === fmt(yest));
    document.getElementById("nhl-today")?.classList.toggle("active", nhlDate === todayIso);
    document.getElementById("nhl-next")?.classList.toggle("active", nhlDate === fmt(tom));
  }

  async function loadNhl() {
    syncNhlDatePills();
    const box = document.getElementById("nhl-matches");
    const dateInput = document.getElementById("nhl-date");
    if (dateInput && dateInput.value !== nhlDate) dateInput.value = nhlDate;
    try {
      const resp = await fetch(apiPath(`/api/state?sport=NHL&date=${encodeURIComponent(nhlDate)}`));
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "NHL no disponible");
      nhlGames = data.games || [];
      nhlAudit = data.audit || { n_predictions: 0, n_settled: 0, synthesized: !!data.synthesized };
      nhlTodayLocal = data.today_local || nhlTodayLocal;
      syncNhlDatePills();
      if (!nhlDateTouched && nhlTodayLocal && nhlTodayLocal !== nhlDate) {
        nhlDate = nhlTodayLocal;
        if (dateInput) dateInput.value = nhlDate;
        return loadNhl();
      }
      if (typeof densityState !== "undefined" && densityState.nhl === "expanded") nhlGames.forEach((g) => nhlOpenIds.add(g.game_id));
      // Auto-expandir el primer partido con pick solo en modo Expandido
      // (en Compacto nada se abre solo; la expansión manual sigue disponible).
      if (densityState.nhl === "expanded" && ![...nhlOpenIds].some((id) => nhlGames.some((g) => g.game_id === id))) {
        const firstPick = nhlGames.find((g) => (g.picks && g.picks.length) || (g.two_picks || []).length);
        if (firstPick) nhlOpenIds.add(firstPick.game_id);
      }
      renderNhlTopPicks(data.top_picks || []);
      const parleyBox = document.getElementById("nhl-parley");
      if (parleyBox) {
        const legs = ((data.parley_3 || {}).legs || []);
        if (legs.length) {
          const byGame = {};
          legs.forEach((leg) => { byGame[leg.game_id] = (byGame[leg.game_id] || 0) + 1; });
          const correlated = Object.values(byGame).some((n) => n > 1);
          const combined = legs.reduce((acc, leg) => acc * (Number(leg.prob) || 0), 1);
          const combinedOddsNum = legs.every((leg) => leg.odds) ? legs.reduce((acc, leg) => acc * Number(leg.odds), 1) : null;
          const combinedOddsTxt = combinedOddsNum != null ? combinedOddsNum.toFixed(2) : "—";
          const combinedEvTxt = combinedOddsNum != null ? `EV combinado aprox.: ${combined * combinedOddsNum - 1 >= 0 ? "+" : ""}${((combined * combinedOddsNum - 1) * 100).toFixed(1)}%` : "EV combinado: —";
          parleyBox.innerHTML = `<div class="nhl-parley-title">🏒 Parley NHL de 3</div><div class="nhl-parley-legs">${legs.map((leg) => `<span class="nhl-pick"><b>${esc(leg.matchup || "")}</b> · ${esc(leg.market_label || leg.market || "")} ${esc(leg.label || "")} · ${leg.prob != null ? `${(Number(leg.prob) * 100).toFixed(1)}%` : "—"} · Cuota ${leg.odds != null ? Number(leg.odds).toFixed(2) : "pendiente"} · ${leg.ev_pct != null ? `EV ${Number(leg.ev_pct) > 0 ? "+" : ""}${Number(leg.ev_pct).toFixed(1)}%` : "EV pendiente"}${leg.start_time_label ? ` · ${esc(leg.start_time_label)}` : ""}</span>`).join("")}</div>${correlated ? `<div class="nhl-parley-warn">⚠ Correlación: hay selecciones del mismo partido; la prob. combinada puede sobreestimar.</div>` : ""}${legs.length > 1 ? `<div class="nhl-parley-note">Prob. combinada (independiente): ${(combined * 100).toFixed(1)}% · Cuota combinada: ${combinedOddsTxt} · ${combinedEvTxt}</div>` : ""}${(data.parley_3 || {}).note ? `<div class="nhl-parley-note">${esc((data.parley_3 || {}).note)}</div>` : ""}`;
        } else {
          parleyBox.innerHTML = "";
        }
      }
      renderNhlPerformance();
      renderNhl();
    } catch (e) {
      nhlGames = [];
      if (box) box.innerHTML = `<div class="empty-state">Sin partidos NHL para esta fecha/filtro</div>`;
    }
  }

  function renderNhlTopPicks(topPicks) {
    const box = document.getElementById("nhl-top-picks");
    if (!box) return;
    if (!topPicks || !topPicks.length) { box.innerHTML = ""; return; }
    box.innerHTML = `<div class="nhl-parley-title">🏒 Top picks NHL</div><div class="nhl-parley-legs">${topPicks.map((p) => `<button type="button" class="nhl-top-chip" data-nhl-open="${esc(p.game_id)}"><b>${esc(p.matchup || "")}</b> · ${esc(p.market_label || p.market || "")} ${esc(p.label || "")} · ${p.prob_pct != null ? `${Number(p.prob_pct).toFixed(1)}%` : (p.prob != null ? `${(Number(p.prob) * 100).toFixed(1)}%` : "—")} · Cuota ${p.odds != null ? Number(p.odds).toFixed(2) : "pendiente"} · ${p.ev_pct != null ? `EV ${Number(p.ev_pct) > 0 ? "+" : ""}${Number(p.ev_pct).toFixed(1)}%` : "EV pendiente"}${p.start_time_label ? ` · ${esc(p.start_time_label)}` : ""}${p.odds_stale ? " · Cuota vieja" : ""}</button>`).join("")}</div>`;
  }

  async function renderNhlPerformance() {
    const box = document.getElementById("nhl-performance");
    if (!box) return;
    try {
      const resp = await fetch(apiPath("/api/nhl/performance"));
      const m = await resp.json();
      if (!resp.ok || !m.n_settled) {
        box.innerHTML = `<span class="nhl-performance-badge">Auditoría NHL · En recopilación (n=0 snapshots liquidados)${nhlAudit.synthesized ? " · sintetizado" : ""}${nhlAudit.n_predictions ? ` · ${nhlAudit.n_predictions} predicciones` : ""}</span>`;
        return;
      }
      const fmt = (v, suf) => (v != null ? `${Number(v).toFixed(3)}${suf || ""}` : "—");
      box.innerHTML = `<span class="nhl-performance-line">Rendimiento NHL: n=${m.n_settled} · Brier ${fmt(m.brier)} · Log-loss ${fmt(m.log_loss)} · ROI ${m.roi_per_unit != null ? `${Number(m.roi_per_unit) >= 0 ? "+" : ""}${Number(m.roi_per_unit).toFixed(2)}u` : "—"} · CLV ${m.avg_clv_pct != null ? `${Number(m.avg_clv_pct) >= 0 ? "+" : ""}${Number(m.avg_clv_pct).toFixed(1)}%` : "—"}</span>`;
    } catch (e) {
      box.innerHTML = `<span class="nhl-performance-badge">Auditoría NHL · En recopilación (n=0 snapshots liquidados)${nhlAudit.synthesized ? " · sintetizado" : ""}${nhlAudit.n_predictions ? ` · ${nhlAudit.n_predictions} predicciones` : ""}</span>`;
    }
  }

  document.getElementById("nhl-top-picks")?.addEventListener("click", (e) => {
    const chip = e.target.closest("[data-nhl-open]");
    if (!chip) return;
    nhlOpenIds.add(chip.dataset.nhlOpen);
    renderNhl();
    document.querySelector(`.nhl-matchwrap[data-nhl-game="${chip.dataset.nhlOpen}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  });
  document.getElementById("nhl-matches")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-nhl-toggle]");
    if (!btn) return;
    const wrap = btn.closest(".nhl-matchwrap");
    const panel = wrap ? wrap.querySelector(".football-panel") : null;
    const opening = !btn.classList.contains("open");
    btn.classList.toggle("open", opening);
    btn.setAttribute("aria-expanded", opening ? "true" : "false");
    if (panel) panel.classList.toggle("open", opening);
    if (opening) nhlOpenIds.add(btn.dataset.nhlToggle);
    else nhlOpenIds.delete(btn.dataset.nhlToggle);
  });
  document.getElementById("nhl-prev")?.addEventListener("click", () => { nhlDateTouched = true; nhlDate = nhlShiftedDate(-1); loadNhl(); });
  document.getElementById("nhl-next")?.addEventListener("click", () => { nhlDateTouched = true; nhlDate = nhlShiftedDate(1); loadNhl(); });
  document.getElementById("nhl-today")?.addEventListener("click", () => { nhlDateTouched = true; nhlDate = nhlTodayLocal || dateKey(); loadNhl(); });
  document.getElementById("nhl-date")?.addEventListener("change", (e) => { if (e.target.value) { nhlDateTouched = true; nhlDate = e.target.value; loadNhl(); } });
  document.getElementById("nhl-search")?.addEventListener("input", (e) => { nhlQuery = e.target.value || ""; renderNhl(); });
  document.querySelectorAll(".nhl-filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".nhl-filter-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      nhlFilter = btn.dataset.nhlFilter || "all";
      renderNhl();
    });
  });

  // ---- NHL v1.4: selector de deporte por sección + live/standings/H2H ----
  const sportState = { live: "NBA", standings: "NBA", performance: "NBA", learning: "NBA", h2h: "NBA", matchups: "NBA" };

  function wireSportSelector(scope, onNhl) {
    document.querySelectorAll(`[data-sport-scope="${scope}"] .sport-pill`).forEach((btn) => {
      btn.addEventListener("click", () => {
        const sport = btn.dataset.sport || "NBA";
        sportState[scope] = sport;
        document.querySelectorAll(`[data-sport-scope="${scope}"] .sport-pill`).forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(`[data-sport-panel="${scope}-nba"], [data-sport-panel="${scope}-nhl"]`).forEach((p) => {
          p.hidden = p.dataset.sportPanel !== `${scope}-${sport.toLowerCase()}`;
        });
        if (sport === "NHL" && onNhl) onNhl();
        if (sport === "NBA" && scope === "live") loadLiveView();
      });
    });
  }

  function nhlShouldAutoRefresh(games, visible) {
    return !!visible && (games || []).some((g) => g.is_live);
  }

  // Auto-refresh NHL: 30s solo con juegos en vivo y pestaña visible (un solo intervalo).
  setInterval(() => {
    const nhlViewEl = document.getElementById("nhl-view");
    if (nhlShouldAutoRefresh(nhlGames, document.visibilityState === "visible") && nhlViewEl && !nhlViewEl.hidden) loadNhl();
  }, 30000);

  async function loadLiveView() {
    if (sportState.live === "NHL") return loadLiveNhl();
    const box = document.getElementById("live-nba");
    if (!box) return;
    try {
      const resp = await fetch(apiPath("/api/state"));
      const data = await resp.json();
      const live = (data.games || []).filter((g) => {
        const s = String(g.status || "").toLowerCase();
        return s.includes("live") || s.includes("progress");
      });
      box.innerHTML = live.length
        ? live.map((g) => `<div class="nhl-live-row"><span class="football-badge">NBA</span><span>${esc(g.away_abbr || (g.away || {}).abbr || "")} ${esc(g.away_score ?? "—")} - ${esc(g.home_score ?? "—")} ${esc(g.home_abbr || (g.home || {}).abbr || "")}</span><span class="nhl-live-clock">${esc(g.clock_display || g.status_detail || "EN VIVO")}</span></div>`).join("")
        : `<div class="empty-state">No hay juegos NBA en vivo ahora</div>`;
    } catch (e) {
      box.innerHTML = `<div class="empty-state">No hay juegos NBA en vivo ahora</div>`;
    }
  }

  async function loadLiveNhl() {
    const box = document.getElementById("live-nhl");
    if (!box) return;
    try {
      const resp = await fetch(apiPath(`/api/state?sport=NHL&date=${encodeURIComponent(nhlDate)}&fresh=1`));
      const data = await resp.json();
      if (!resp.ok) throw new Error("NHL live no disponible");
      const now = Date.now();
      const games = (data.games || []).filter((g) => {
        if (g.is_live) return true;
        const t = Date.parse(g.start_time_utc || g.start_time || "");
        return !Number.isNaN(t) && t - now >= 0 && t - now <= 2 * 3600 * 1000;
      });
      nhlTodayLocal = data.today_local || nhlTodayLocal;
      box.innerHTML = games.length
        ? games.map((g) => {
            const score = (g.score_home != null && g.score_away != null) ? `${esc(g.score_away)} - ${esc(g.score_home)}` : esc(g.start_time_label || "");
            const livePick = ((g.picks || [])[0] || (g.two_picks || [])[0] || null);
            const liveDetail = `${g.shots_away != null ? `Tiros ${esc(g.shots_away)}-${esc(g.shots_home)}` : ""}${livePick ? ` · ${esc(livePick.selection_label || livePick.label || "")}` : ""}`;
            return `<button type="button" class="football-row nhl-live-row" data-nhl-live-open="${esc(g.game_id)}"><span class="football-status-pill ${g.is_live ? "live nhl-live-pill" : ""}">${g.is_live ? "EN VIVO" : "Programado"}</span><span class="football-center"><span class="football-badge">NHL</span><span class="football-team home">${esc(g.away_name || g.away_abbr)}</span><span class="football-score">${score}</span><span class="football-team away">${esc(g.home_name || g.home_abbr)}</span></span><span class="football-action"><span class="football-hint">${esc(g.status_detail || g.clock || g.start_time_label || "")}</span><span class="nhl-live-detail">${liveDetail}</span><span class="football-arrowbtn">▸</span></span></button>`;
          }).join("")
        : `<div class="empty-state">No hay juegos NHL en vivo ahora</div>`;
    } catch (e) {
      box.innerHTML = `<div class="empty-state">No hay juegos NHL en vivo ahora</div>`;
    }
  }

  document.getElementById("live-nhl")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-nhl-live-open]");
    if (!btn) return;
    nhlOpenIds.add(btn.dataset.nhlLiveOpen);
    showView("nhl");
    setTimeout(() => document.querySelector(`.nhl-matchwrap[data-nhl-game="${btn.dataset.nhlLiveOpen}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" }), 350);
  });

  async function loadNhlStandings() {
    const box = document.getElementById("standings-nhl");
    if (!box) return;
    try {
      const resp = await fetch(apiPath("/api/nhl/standings"));
      const data = await resp.json();
      if (!resp.ok || !(data.groups || []).length) throw new Error("sin standings");
      const pct = (v) => (v != null ? `${(Number(v) * 100).toFixed(1)}%` : "—");
      box.innerHTML = data.groups.map((g) => `<h3 class="conf-title">Conferencia ${esc(g.conference === "Eastern" ? "Este" : g.conference === "Western" ? "Oeste" : g.conference)}</h3>` + g.divisions.map((d) => `<h4 class="nhl-div-title">${esc(d.division)}</h4><table class="data-table"><thead><tr><th>#</th><th>Equipo</th><th>GP</th><th>W</th><th>L</th><th>OTL</th><th>PTS</th><th>GF</th><th>GA</th><th>DIFF</th><th>PP%</th><th>PK%</th></tr></thead><tbody>${d.rows.map((r) => `<tr class="${r.playoff ? "standings-playoff" : ""}"><td>${esc(r.div_rank ?? r.conf_rank ?? "")}</td><td class="t-team">${footballLogoHtml(r.team_name || r.team_abbr, `https://a.espncdn.com/i/teamlogos/nhl/500/${String(r.team_abbr || "").toLowerCase()}.png`, null)} ${esc(r.team_abbr)}</td><td>${esc(r.gp ?? "—")}</td><td>${esc(r.wins ?? "—")}</td><td>${esc(r.losses ?? "—")}</td><td>${esc(r.otl ?? "—")}</td><td><b>${esc(r.pts ?? "—")}</b></td><td>${esc(r.gf ?? "—")}</td><td>${esc(r.ga ?? "—")}</td><td>${esc(r.diff ?? ((r.gf ?? 0) - (r.ga ?? 0)))}</td><td>${pct(r.pp_pct)}</td><td>${pct(r.pk_pct)}</td></tr>`).join("")}</tbody></table>`).join("")).join("");
    } catch (e) {
      box.innerHTML = `<div class="empty-state">Sin datos de posiciones NHL</div>`;
    }
  }

  async function loadNhlPerformanceView() {
    const box = document.getElementById("performance-nhl");
    if (!box) return;
    try {
      const resp = await fetch(apiPath("/api/nhl/performance"));
      const m = await resp.json();
      if (!resp.ok || !m.n_settled) {
        box.innerHTML = `<span class="nhl-performance-badge">Auditoría NHL · En recopilación (n=0 snapshots liquidados)${nhlAudit.synthesized ? " · sintetizado" : ""}</span>`;
        return;
      }
      const num = (v, d) => (v != null ? Number(v).toFixed(d) : "—");
      const byMarket = Object.entries(m.by_market || {}).map(([k, v]) => `<tr><td class="t-team">${esc(k)}</td><td>${esc(v.n)}</td><td>${v.hit_rate != null ? `${(Number(v.hit_rate) * 100).toFixed(1)}%` : "—"}</td><td>${v.roi_per_unit != null ? `${Number(v.roi_per_unit) >= 0 ? "+" : ""}${Number(v.roi_per_unit).toFixed(2)}u` : "—"}</td></tr>`).join("");
      const calib = (m.calibration || []).map((c) => `<tr><td>${esc(c.bucket)}</td><td>${esc(c.n)}</td><td>${(Number(c.avg_prob) * 100).toFixed(1)}%</td><td>${(Number(c.hit_rate) * 100).toFixed(1)}%</td></tr>`).join("");
      box.innerHTML = `<div class="perf-kpis"><div class="perf-kpi"><label>Liquidados</label><b>${m.n_settled}</b><span>snapshots</span></div><div class="perf-kpi"><label>Acierto</label><b>${m.hit_rate != null ? `${(Number(m.hit_rate) * 100).toFixed(1)}%` : "—"}</b><span>${esc(m.hits ?? 0)} aciertos · ${esc(m.pushes ?? 0)} pushes</span></div><div class="perf-kpi"><label>Brier</label><b>${num(m.brier, 3)}</b><span>calibración</span></div><div class="perf-kpi"><label>Log-Loss</label><b>${num(m.log_loss, 3)}</b><span>menor es mejor</span></div><div class="perf-kpi"><label>ROI / unidad</label><b>${m.roi_per_unit != null ? `${Number(m.roi_per_unit) >= 0 ? "+" : ""}${Number(m.roi_per_unit).toFixed(2)}u` : "—"}</b><span>plano 1u</span></div><div class="perf-kpi"><label>CLV medio</label><b>${m.avg_clv_pct != null ? `${Number(m.avg_clv_pct) >= 0 ? "+" : ""}${Number(m.avg_clv_pct).toFixed(1)}%` : "—"}</b><span>vs cierre</span></div></div>${byMarket ? `<table class="data-table"><thead><tr><th>Mercado</th><th>n</th><th>Acierto</th><th>ROI</th></tr></thead><tbody>${byMarket}</tbody></table>` : ""}${calib ? `<h3 class="conf-title">Calibración por buckets</h3><table class="data-table"><thead><tr><th>Bucket</th><th>n</th><th>Prob. media</th><th>Acierto</th></tr></thead><tbody>${calib}</tbody></table>` : ""}`;
    } catch (e) {
      box.innerHTML = `<span class="nhl-performance-badge">Auditoría NHL · En recopilación (n=0 snapshots liquidados)</span>`;
    }
  }

  async function loadNhlLearning() {
    const box = document.getElementById("learning-nhl");
    if (!box) return;
    try {
      const resp = await fetch(apiPath("/api/nhl/learning"));
      const d = await resp.json();
      if (!resp.ok) throw new Error("learning no disponible");
      const params = d.params || {};
      const recent = (d.recent_snapshots || []).map((r) => `<div class="lesson-card"><div class="lesson-head"><b>${esc(r.matchup || "")}</b><span>${esc(r.result || "")}</span></div><div class="lesson-cmp">${esc(r.market || "")} ${esc(r.selection || "")} · Prob. ${r.prob != null ? `${(Number(r.prob) * 100).toFixed(1)}%` : "—"} · CLV ${r.clv_pct != null ? `${Number(r.clv_pct) >= 0 ? "+" : ""}${Number(r.clv_pct).toFixed(1)}%` : "—"}</div></div>`).join("");
      box.innerHTML = `<div class="lessons"><div class="lesson-card"><div class="lesson-head"><b>Modelo NHL ${esc(d.model_version || "")}</b><span>parámetros</span></div><div class="lesson-text">Shrinkage: ${esc(params.shrinkage || "—")}<br>Regresión PDO: ${esc(params.pdo_regression || "—")}<br>Dixon-Coles rho: ${esc(params.dixon_coles_rho ?? "—")} · Share OT: ${esc(params.ot_decision_share ?? "—")} · Base OT local: ${esc(params.ot_home_base ?? "—")}<br>Portero: ${esc(params.goalie || "—")}<br>${(params.settlement || []).map((s) => `· ${esc(s)}`).join("<br>")}</div></div>${recent || `<div class="empty-state">Aún no hay snapshots liquidados: cuando se liquiden, aquí verás calibración, Brier/log-loss y CLV por pick.</div>`}</div>`;
    } catch (e) {
      box.innerHTML = `<div class="empty-state">Aprendizaje NHL no disponible por ahora</div>`;
    }
  }

  let nhlH2hTeamsLoaded = false;
  async function loadNhlH2hTeams() {
    if (nhlH2hTeamsLoaded) return;
    nhlH2hTeamsLoaded = true;
    try {
      const resp = await fetch(apiPath("/api/nhl/standings"));
      const data = await resp.json();
      const rows = data.rows || [];
      const opts = rows.map((r) => `<option value="${esc(r.team_abbr)}">${esc(r.team_abbr)} — ${esc(r.team_name || r.team_abbr)}</option>`).join("");
      const homeSel = document.getElementById("nhl-h2h-home");
      const awaySel = document.getElementById("nhl-h2h-away");
      if (homeSel && awaySel && opts) {
        homeSel.innerHTML = opts;
        awaySel.innerHTML = opts;
        const g0 = (nhlGames || [])[0];
        if (g0) { homeSel.value = g0.home_abbr; awaySel.value = g0.away_abbr; }
      }
    } catch (e) { /* selects quedan vacíos; el botón mostrará estado vacío */ }
  }

  async function loadNhlH2h() {
    const box = document.getElementById("nhl-h2h-result");
    if (!box) return;
    const home = (document.getElementById("nhl-h2h-home") || {}).value || "";
    const away = (document.getElementById("nhl-h2h-away") || {}).value || "";
    box.innerHTML = `<div class="empty-state">Consultando…</div>`;
    try {
      const resp = await fetch(apiPath(`/api/nhl/h2h?home=${encodeURIComponent(home)}&away=${encodeURIComponent(away)}`));
      const d = await resp.json();
      if (!resp.ok) throw new Error(d.error || "H2H no disponible");
      const s = d.summary || {};
      const rows = (d.games || []).map((g) => `<tr><td>${esc(g.game_date_local || "")}</td><td>${esc(g.away_score)} - ${esc(g.home_score)}</td><td class="winner">${esc(g.winner_abbr || "")}</td><td>${esc(g.total_goals)}</td></tr>`).join("");
      box.innerHTML = (d.games || []).length
        ? `<div class="nhl-h2h-summary">Récord: ${esc(s.home_wins ?? 0)}-${esc(s.away_wins ?? 0)} · Prom. goles ${s.avg_total != null ? Number(s.avg_total).toFixed(2) : "—"} · Over 5.5: ${s.over55_pct != null ? `${(Number(s.over55_pct) * 100).toFixed(0)}%` : "—"} · Over 6.5: ${s.over65_pct != null ? `${(Number(s.over65_pct) * 100).toFixed(0)}%` : "—"} · Racha: ${esc(s.current_streak || "—")}</div><table class="h2h-table"><thead><tr><th>Fecha</th><th>Resultado</th><th>Ganador</th><th>Total goles</th></tr></thead><tbody>${rows}</tbody></table>`
        : `<div class="empty-state">Sin enfrentamientos finales recientes entre ${esc(home)} y ${esc(away)}</div>`;
    } catch (e) {
      box.innerHTML = `<div class="empty-state">Sin enfrentamientos finales recientes</div>`;
    }
  }
  document.getElementById("nhl-h2h-btn")?.addEventListener("click", loadNhlH2h);

  async function loadNhlMatchups() {
    const box = document.getElementById("matchups-nhl");
    if (!box) return;
    try {
      const resp = await fetch(apiPath(`/api/state?sport=NHL&date=${encodeURIComponent(nhlDate)}`));
      const data = await resp.json();
      if (!resp.ok) throw new Error("matchups no disponibles");
      const games = data.games || [];
      box.innerHTML = games.length
        ? `<div class="matchups-grid">${games.map((g) => {
            const pick = (g.picks && g.picks[0]) || (g.two_picks || [])[0] || null;
            return `<div class="matchup-small-card"><div class="matchup-title-section"><span class="matchup-title-text">${esc(g.away_abbr)} @ ${esc(g.home_abbr)}</span></div><div class="summary-cards-row"><div class="summary-card-box"><span class="summary-card-label">λ</span><span class="summary-card-value">${g.projection && g.projection.exp_away_goals != null ? Number(g.projection.exp_away_goals).toFixed(2) : "—"}-${g.projection && g.projection.exp_home_goals != null ? Number(g.projection.exp_home_goals).toFixed(2) : "—"}</span></div><div class="summary-card-box"><span class="summary-card-label">ML local</span><span class="summary-card-value">${g.probabilities && g.probabilities.ml_home != null ? `${(Number(g.probabilities.ml_home) * 100).toFixed(1)}%` : "—"}</span></div><div class="summary-card-box"><span class="summary-card-label">Top pick</span><span class="summary-card-value">${pick ? esc(pick.selection_label || pick.label || "") : "—"}</span></div></div><div class="nhl-matchup-context">${nhlGoalieHtml(g.home_abbr, (g.goalies || {}).home)}${nhlGoalieHtml(g.away_abbr, (g.goalies || {}).away)}${(g.injuries || []).length ? `<div class="nhl-injuries">${g.injuries.map((inj) => `<span class="nhl-injury-chip">OUT ${esc(inj.name || inj.player_name || "")}${inj.is_goalie ? " (POR)" : ""}</span>`).join("")}</div>` : ""}</div></div>`;
          }).join("")}</div>`
        : `<div class="empty-state">No hay partidos NHL para esta fecha</div>`;
    } catch (e) {
      box.innerHTML = `<div class="empty-state">No hay partidos NHL para esta fecha</div>`;
    }
  }

  wireSportSelector("live", loadLiveNhl);
  wireSportSelector("standings", loadNhlStandings);
  wireSportSelector("performance", loadNhlPerformanceView);
  wireSportSelector("learning", loadNhlLearning);
  wireSportSelector("h2h", loadNhlH2hTeams);
  wireSportSelector("matchups", loadNhlMatchups);

  // ---- UI v2.0: densidad Expandido/Compacto persistente por deporte ----
  const densityState = { nba: "compact", nhl: "compact", football: "compact", live: "compact" };

  function getStoredDensity(scope) {
    try { return localStorage.getItem(`mavericks-density-${scope}`) || "compact"; } catch (e) { return "compact"; }
  }

  function applyDensity(scope, mode) {
    densityState[scope] = mode;
    try { localStorage.setItem(`mavericks-density-${scope}`, mode); } catch (e) {}
    document.querySelectorAll(`[data-density-scope="${scope}"] [data-density]`).forEach((b) => b.classList.toggle("active", b.dataset.density === mode));
    const cap = scope.charAt(0).toUpperCase() + scope.slice(1);
    document.body.dataset[`density${cap}`] = mode;
    if (scope === "nhl") {
      if (mode === "expanded") nhlGames.forEach((g) => nhlOpenIds.add(g.game_id));
      else nhlOpenIds.clear();
      renderNhl();
    }
    if (scope === "nba") {
      document.querySelectorAll(".gc-picks-panel, .picks-panel").forEach((p) => { p.hidden = mode !== "expanded"; });
      document.querySelectorAll(".gc-expand, .expand-btn").forEach((b) => b.setAttribute("aria-expanded", mode === "expanded" ? "true" : "false"));
      document.querySelectorAll(".gc-picks-panel[data-id]").forEach((p) => {
        if (mode === "expanded") state.expanded.add(p.dataset.id);
        else state.expanded.delete(p.dataset.id);
      });
    }
    if (scope === "football" && mode === "expanded") {
      const first = document.querySelector("#football-matches .football-row");
      if (first && !first.classList.contains("open")) first.click();
    }
  }

  function wireDensity() {
    document.querySelectorAll("[data-density-scope]").forEach((group) => {
      const scope = group.dataset.densityScope;
      group.querySelectorAll("[data-density]").forEach((btn) => btn.addEventListener("click", () => applyDensity(scope, btn.dataset.density)));
    });
    ["nba", "nhl", "football", "live"].forEach((scope) => applyDensity(scope, getStoredDensity(scope)));
  }
  wireDensity();

  // Paralaje del portal desactivado: disco estático por rendimiento (sin requestAnimationFrame ni pointermove).
  // respeta prefers-reduced-motion; --portal-x / --portal-y quedan en 0 mediante transform: none en CSS.
  (() => {
    const _x = "--portal-x"; const _y = "--portal-y";
    void _x; void _y;
  })();

  function openNhlGame(gameId) {
    if (!gameId) return;
    nhlOpenIds.add(gameId);
    renderNhl();
    document.querySelector(`.nhl-matchwrap[data-nhl-game="${gameId}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  function renderNhlStrip() {
    const strip = document.getElementById("nhl-matchup-strip");
    if (!strip) return;
    if (!nhlGames.length) { strip.innerHTML = ""; return; }
    strip.innerHTML = `<span class="nhl-parley-title">Enfrentamientos de hoy</span>` + nhlGames.map((g) => {
      const score = (g.score_home != null && g.score_away != null) ? `${esc(g.away_abbr)} ${esc(g.score_away)}-${esc(g.home_score)} ${esc(g.home_abbr)}` : `${esc(g.away_abbr)} @ ${esc(g.home_abbr)}`;
      return `<button type="button" class="matchup-chip" data-nhl-open="${esc(g.game_id)}">${footballLogoHtml(g.away_name || g.away_abbr, g.away_logo_url || "", null)}<span>${score}</span>${footballLogoHtml(g.home_name || g.home_abbr, g.home_logo_url || "", null)}<span>${esc(g.start_time_label || "")}</span></button>`;
    }).join("");
  }

  function renderNhlTrends() {
    const box = document.getElementById("nhl-trends");
    if (!box) return;
    const byDiff = [...nhlGames].sort((a, b) => Math.abs(((b.projection || {}).exp_diff) || 0) - Math.abs(((a.projection || {}).exp_diff) || 0)).slice(0, 4);
    const evPicks = [];
    nhlGames.forEach((g) => (g.picks || g.two_picks || []).forEach((p) => {
      if (p.ev_pct != null && Number(p.ev_pct) > 0) evPicks.push({ g, p });
    }));
    evPicks.sort((a, b) => Number(b.p.ev_pct) - Number(a.p.ev_pct));
    const staleCount = nhlGames.filter((g) => g.odds_stale).length;
    const card = (title, rows) => `<div class="trend-card"><h3>${title}</h3>${rows || `<div class="empty-state">Sin datos</div>`}</div>`;
    const formaRows = byDiff.length
      ? byDiff.map((g) => `<div class="trend-row"><span>${esc(g.away_abbr)} @ ${esc(g.home_abbr)}</span><b>λ ${Number((g.projection || {}).exp_away_goals || 0).toFixed(2)}-${Number((g.projection || {}).exp_home_goals || 0).toFixed(2)}</b></div>`).join("") : "";
    const crucesRows = nhlGames.length
      ? nhlGames.slice(0, 4).map((g) => `<div class="trend-row"><span>${esc(g.away_abbr)} @ ${esc(g.home_abbr)}</span><b>${esc(g.start_time_label || "")}</b></div>`).join("") + `<div class="trend-row"><span>Detalle H2H en Enfrentamientos</span></div>` : "";
    const evRows = evPicks.length
      ? evPicks.slice(0, 4).map(({ g, p }) => `<div class="trend-row"><span>${esc(p.selection_label || p.label || "")}</span><b>EV +${Number(p.ev_pct).toFixed(1)}%</b></div>`).join("") + (staleCount ? `<div class="trend-row"><span>⚠ Cuota vieja</span><b>${staleCount} juegos</b></div>` : "") : "";
    box.innerHTML = card("Forma reciente · Ventaja λ", formaRows) + card("Cruces de hoy", crucesRows) + card("+EV del día", evRows);
  }

  function renderNhlAuditPanel() {
    const box = document.getElementById("nhl-audit-panel");
    if (!box) return;
    const a = nhlAudit || {};
    box.innerHTML = `<span class="audit-badge">Auditoría NHL: n=${a.n_settled != null ? a.n_settled : 0}${a.synthesized ? " · sintetizado" : ""}${a.n_predictions ? ` · ${a.n_predictions} predicciones` : ""}</span><span class="nhl-performance-line">${nhlGames.length} juegos · ${sportState.live} / ${nhlDate}</span><button type="button" class="sport-pill" data-nhl-nav="nba">NBA</button><button type="button" class="sport-pill" data-nhl-nav="football">Fútbol</button><button type="button" class="sport-pill active" data-nhl-nav="nhl">NHL</button>`;
  }

  document.getElementById("nhl-matchup-strip")?.addEventListener("click", (e) => {
    const chip = e.target.closest("[data-nhl-open]");
    if (chip) openNhlGame(chip.dataset.nhlOpen);
  });
  document.getElementById("nhl-audit-panel")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-nhl-nav]");
    if (!btn) return;
    if (btn.dataset.nhlNav === "nba") { window.location.href = "/"; return; }
    document.querySelector(`[data-side-view="${btn.dataset.nhlNav}"]`)?.click();
  });

  function renderNbaStrips(data) {
    const abbrOf = (g, side) => String(g[`${side}_abbr`] || (typeof g[side] === "string" ? g[side] : ((g[side] || {}).abbr)) || "");
    const strip = document.getElementById("nba-matchup-strip");
    if (strip && data && data.games) {
      strip.innerHTML = data.games.length
        ? `<span class="nhl-parley-title">Enfrentamientos de hoy</span>` + data.games.slice(0, 12).map((g) => {
            const away = abbrOf(g, "away");
            const home = abbrOf(g, "home");
            const _stLow = String(g.status || "").toLowerCase();
            const _isLiveG = _stLow.includes("live") || _stLow.includes("progress");
            const _isFinalG = _stLow.includes("final");
            const _hasRealScore = (g.home_score != null && g.away_score != null) && (_isLiveG || _isFinalG);
            const _shortTime = String(g.start_time_label || "").replace(/\s*\(UTC[^)]*\)\s*$/, "");
            const label = _hasRealScore
              ? `${esc(away)} ${esc(g.away_score)}-${esc(g.home_score)} ${esc(home)}`
              : `${esc(away)} vs ${esc(home)}${_shortTime ? ` · ${esc(_shortTime)}` : ""}`;
            return `<button type="button" class="matchup-chip" data-nba-open="${esc(g.game_id || "")}">${label}</button>`;
          }).join("")
        : "";
    }
    const top = document.getElementById("nba-top-picks");
    if (top && data) {
      let picks = (((data.daily_top3 || {}).picks) || ((data.parley_3 || {}).legs) || []);
      if (!picks.length && data.games) {
        const fromGames = [];
        data.games.forEach((g) => {
          const matchup = `${abbrOf(g, "away")} @ ${abbrOf(g, "home")}`;
          (g.two_picks || []).forEach((p) => fromGames.push({
            matchup, market: p.market, market_label: p.market_label || "",
            label: p.selection_label || p.label || "", selection_label: p.selection_label || p.label || "",
            prob: p.prob, odds: p.odds, ev_pct: p.ev_pct, start_time_label: g.start_time_label || "",
          }));
        });
        fromGames.sort((a, b) => ((b.ev_pct == null ? -Infinity : b.ev_pct) - (a.ev_pct == null ? -Infinity : a.ev_pct)) || ((b.prob || 0) - (a.prob || 0)));
        picks = fromGames.slice(0, 3);
      }
      top.innerHTML = picks.length
        ? `<span class="nhl-parley-title">🏀 Top Picks NBA</span>` + picks.slice(0, 3).map((p) => `<span class="matchup-chip"><b>${esc(p.matchup || p.label || "")}</b> · ${esc(p.market_label || p.market || "")} ${esc(p.selection_label || p.label || "")} ${p.prob != null ? ` · ${(Number(p.prob) * 100).toFixed(1)}%` : ""}${p.odds != null ? ` · Cuota ${Number(p.odds).toFixed(2)}` : ""}${p.ev_pct != null ? ` · EV ${Number(p.ev_pct) > 0 ? "+" : ""}${Number(p.ev_pct).toFixed(1)}%` : ""}</span>`).join("")
        : `<span class="nhl-parley-title">🏀 Top Picks NBA</span><span class="audit-badge">Sin picks disponibles hoy</span>`;
      const auditPanel = document.getElementById("nba-audit-panel");
      if (auditPanel) {
        auditPanel.innerHTML = `<span class="audit-badge">Auditoría NBA · ${esc(data.date || "")} · ${(data.games || []).length} juegos</span><span class="nhl-performance-line">${picks.length ? `${picks.length} picks disponibles` : "Sin picks disponibles"}</span>`;
        renderNbaTrends(data);
      }
      const floatSection = document.querySelector(".games-section.dashboard-float");
      if (floatSection) {
        const hasRight = (top && top.children.length > 0) || (auditPanel && auditPanel.innerHTML.trim());
        floatSection.classList.toggle("bento-single", !hasRight);
      }
    }
  }

  document.getElementById("nba-matchup-strip")?.addEventListener("click", (e) => {
    const chip = e.target.closest("[data-nba-open]");
    if (!chip || !chip.dataset.nbaOpen) return;
    if (typeof state !== "undefined" && state.expanded) state.expanded.add(chip.dataset.nbaOpen);
    document.querySelector(`.game-card[data-id="${chip.dataset.nbaOpen}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  });

  // ---- Sidebar colapsable v2.1.1: rail en escritorio, drawer en móvil ----
  function syncSidebarToggleAria(expanded) {
    document.querySelectorAll("#sidebar-toggle, #menu-toggle").forEach((b) => b.setAttribute("aria-expanded", expanded ? "true" : "false"));
  }

  function closeMobileDrawer() {
    document.body.classList.remove("menu-open");
    const bd = document.getElementById("sidebar-backdrop");
    if (bd) bd.hidden = true;
    document.body.style.overflow = "";
    syncSidebarToggleAria(window.innerWidth >= 900 && !document.body.classList.contains("sidebar-collapsed"));
  }

  function toggleSidebar() {
    if (window.innerWidth < 900) {
      const open = document.body.classList.toggle("menu-open");
      const bd = document.getElementById("sidebar-backdrop");
      if (bd) bd.hidden = !open;
      document.body.style.overflow = open ? "hidden" : "";
      syncSidebarToggleAria(open);
    } else {
      const collapsed = document.body.classList.toggle("sidebar-collapsed");
      try { localStorage.setItem("mavericks-sidebar-collapsed", collapsed ? "1" : "0"); } catch (e) {}
      syncSidebarToggleAria(!collapsed);
    }
  }

  function initSidebar() {
    let collapsed = false;
    try { collapsed = localStorage.getItem("mavericks-sidebar-collapsed") === "1"; } catch (e) {}
    if (collapsed && window.innerWidth >= 900) document.body.classList.add("sidebar-collapsed");
    syncSidebarToggleAria(!collapsed);
    document.getElementById("sidebar-toggle")?.addEventListener("click", toggleSidebar);
    document.getElementById("sidebar-backdrop")?.addEventListener("click", closeMobileDrawer);
    document.querySelectorAll(".sidebar-left .nav-item").forEach((item) => {
      const label = item.querySelector(".nav-label");
      if (label && !item.title) item.title = label.textContent.trim();
      item.addEventListener("click", () => { if (window.innerWidth < 900) closeMobileDrawer(); });
    });
  }
  initSidebar();

  // ---- v2.1.8: píldora Hoy, atajos rápidos y tendencias NBA ----
  document.getElementById("date-today-pill")?.addEventListener("click", () => {
    state.date = dateKey();
    state.days = 1;
    syncDateLabel();
    getState();
  });
  document.getElementById("nba-shortcuts")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-nav-view]");
    if (!btn) return;
    document.querySelector(`[data-side-view="${btn.dataset.navView}"]`)?.click();
  });

  function renderNbaTrends(data) {
    const box = document.getElementById("nba-trends");
    if (!box || !data) return;
    const games = data.games || [];
    const abbrOf2 = (g, side) => String(g[`${side}_abbr`] || (typeof g[side] === "string" ? g[side] : ((g[side] || {}).abbr)) || "");
    const byDiff = [...games].sort((a, b) => Math.abs(((b.projection || {}).exp_margin) || 0) - Math.abs(((a.projection || {}).exp_margin) || 0)).slice(0, 4);
    const formaRows = byDiff.length
      ? byDiff.map((g) => `<div class="trend-row"><span>${esc(abbrOf2(g, "away"))} @ ${esc(abbrOf2(g, "home"))}</span><b>Δ ${Number(((g.projection || {}).exp_margin) || 0).toFixed(1)}</b></div>`).join("") : "";
    const crucesRows = games.length
      ? games.slice(0, 4).map((g) => `<div class="trend-row"><span>${esc(abbrOf2(g, "away"))} vs ${esc(abbrOf2(g, "home"))}</span><b>${esc(g.start_time_label || "")}</b></div>`).join("") + `<div class="trend-row"><span>Detalle H2H en Enfrentamientos</span></div>` : "";
    const evPicks = [];
    games.forEach((g) => (g.two_picks || []).forEach((p) => {
      if (p.ev_pct != null && Number(p.ev_pct) > 0) evPicks.push({ g, p });
    }));
    evPicks.sort((a, b) => Number(b.p.ev_pct) - Number(a.p.ev_pct));
    const evRows = evPicks.length
      ? evPicks.slice(0, 4).map(({ p }) => `<div class="trend-row"><span>${esc(p.selection_label || p.label || "")}</span><b>EV +${Number(p.ev_pct).toFixed(1)}%</b></div>`).join("")
      : `<div class="trend-row"><span>Sin picks +EV hoy</span></div>`;
    const card = (title, rows) => `<div class="trend-card"><h3>${title}</h3>${rows || `<div class="empty-state">Sin datos</div>`}</div>`;
    box.innerHTML = card("Forma reciente", formaRows) + card("Cruces de hoy", crucesRows) + card("+EV / Alertas", evRows);
  }

  document.querySelectorAll(".sub-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".sub-tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      showView(tab.dataset.view);
    });
  });

  document.querySelectorAll("[data-side-view]").forEach((link) => {
    link.addEventListener("click", (e) => {
      e.preventDefault();
      showView(link.dataset.sideView);
      document.querySelectorAll(".nav-item").forEach((n) => n.classList.remove("active"));
      link.classList.add("active");
    });
  });

  // ---- Menú hamburguesa (móvil) ----
  document.getElementById("menu-toggle")?.addEventListener("click", toggleSidebar);

  // Ruta directa /nhl: abrir la sección NHL al cargar.
  if (location.pathname.replace(/\/$/, "") === "/nhl") {
    document.querySelector('[data-side-view="nhl"]')?.click();
  }

  setInterval(refreshLiveScores, 15000);

  // ---- Matchup Modal ----
  function openMatchupModal(gameId) {
    const modal = document.getElementById('matchup-modal');
    const body = document.getElementById('modal-body-content');
    const detail = document.getElementById('detail-' + gameId);
    
    if (detail) {
      body.innerHTML = detail.innerHTML;
      modal.style.display = 'flex';
      document.body.style.overflow = 'hidden';
    }
  }

  function closeMatchupModal() {
    const modal = document.getElementById('matchup-modal');
    if (modal) {
      modal.style.display = 'none';
      document.body.style.overflow = '';
    }
  }

  // Close modal when clicking outside
  document.addEventListener('click', (e) => {
    const modal = document.getElementById('matchup-modal');
    if (modal && e.target === modal) {
      closeMatchupModal();
    }
  });

  // Close modal with Escape key
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closeMatchupModal();
    }
  });

  // ---- Modal de Parleys (ticket) ----
  function renderParleyTicket(parley, title) {
    const legs = (parley && parley.legs) || [];
    const rows = legs.map((l, i) => `
      <div class="ticket-leg">
        <span class="ticket-rank">${i + 1}</span>
        <span class="ticket-game">${esc(l.matchup || "—")}</span>
        <span class="ticket-pick">${esc(l.label || marketLabel(l.market))}</span>
        <span class="ticket-prob">${l.prob != null ? pct(l.prob) : "—"}</span>
        <span class="ticket-reason">${esc(l.reason || "")}</span>
      </div>`).join("");
    const summary = `
      <div class="ticket-summary">
        <span>Prob. combinada <b>${parley && parley.combined_prob != null ? pct(parley.combined_prob) : "—"}</b></span>
        <span>EV total <b>${parley && parley.combined_ev != null ? parley.combined_ev : "—"}</b></span>
      </div>`;
    return `<h3 class="ticket-title">${esc(title)}</h3><div class="ticket-legs">${rows || '<div class="ticket-empty">Sin picks disponibles</div>'}</div>${summary}`;
  }

  function openParley(which) {
    const dataEl = document.getElementById("parley-data");
    const modal = document.getElementById("parley-modal");
    const content = document.getElementById("parley-ticket-content");
    if (!dataEl || !modal || !content) return;
    let data;
    try { data = JSON.parse(dataEl.textContent); } catch (e) { return; }
    const need = which === "6" ? 6 : 3;
    const parley = which === "6" ? data.parley_6 : data.parley_3;
    const title = which === "6" ? "Parley de 6 (Soñador)" : "Parley de 3 (Top)";
    const legs = (parley && parley.legs) || [];
    if (legs.length < need) {
      content.innerHTML =
        `<h3 class="ticket-title">${esc(title)}</h3>` +
        `<div class="ticket-empty">Hoy solo hay ${legs.length} picks con valor en el modelo. ` +
        `El ${title} requiere al menos ${need}. Vuelve más tarde.</div>`;
    } else {
      content.innerHTML = renderParleyTicket(parley, title);
    }
    modal.hidden = false;
  }

  document.addEventListener("click", (e) => {
    const link = e.target.closest("[data-parley]");
    if (link) {
      e.preventDefault();
      openParley(link.dataset.parley);
      return;
    }
    if (e.target.closest(".parley-close") || e.target.id === "parley-modal") {
      const modal = document.getElementById("parley-modal");
      if (modal) modal.hidden = true;
    }
  });
})();