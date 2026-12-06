function renderLineups(g) {
    // Lineups ahora en panel derecho (#lineups-panel)
    const el = $("#lineups-list");
    if (!el) return;

    const lineups = g.lineups || { away: [], home: [], confirmed: false };
    const hasData = (lineups.away?.length || lineups.home?.length) > 0;

    const confirmed = lineups.confirmed === true;
    const confirmBadge = confirmed
      ? '<span class="lineup-badge confirmed">\u2713 Confirmada</span>'
      : '<span class="lineup-badge unconfirmed">\u23f3 Pendiente</span>';

    // Actualizar badge en header del panel
    const badgeEl = $("#lineups-confirm-badge");
    if (badgeEl) badgeEl.innerHTML = confirmBadge;

    if (!hasData) {
      el.innerHTML = `<div class="empty">${confirmBadge} Sin alineación publicada. Revisa la pestaña <b>Box Score</b> para ver los jugadores en pista (oncourt).</div>`;
      return;
    }

    // Separar titulares y suplentes
    const getStarters = (players) => (players || []).filter(p => p.starter).slice(0, 5);
    const getBench = (players) => (players || []).filter(p => !p.starter);

    const awayStarters = getStarters(lineups.away);
    const homeStarters = getStarters(lineups.home);
    const awayBench = getBench(lineups.away);
    const homeBench = getBench(lineups.home);

    const renderTeamColumn = (side, starters, bench) => {
      const isHome = side === "home";
      const teamName = isHome ? g.home : g.away;
      const teamAbbr = isHome ? g.home : g.away;
      
      return `
        <div class="lineup-column ${isHome ? 'home' : 'away'}">
          <div class="lineup-header">
            <span class="lineup-team-name">${esc(teamName)}</span>
            <span class="lineup-team-abbr">${esc(teamAbbr)}</span>
          </div>
          <div class="lineup-starters">
            <div class="lineup-section-title">TITULARES</div>
            ${starters.length ? starters.map((p, i) => `
              <div class="lineup-player-row" data-pos="${esc(p.position || '\u2014')}">
                <span class="lineup-player-num">${i + 1}</span>
                <span class="lineup-player-pos">${esc(p.position || '\u2014')}</span>
                <span class="lineup-player-name">${esc(p.name || '\u2014')}</span>
                ${p.jersey ? `<span class="lineup-player-jersey">#${esc(p.jersey)}</span>` : ''}
              </div>
            `).join('') : '<div class="lineup-empty">Sin titulares</div>'}
          </div>
          ${bench.length ? `
            <div class="lineup-bench">
              <div class="lineup-section-title">BANQUILLO</div>
              ${bench.map(p => `
                <div class="lineup-player-row bench">
                  <span class="lineup-player-pos">${esc(p.position || '\u2014')}</span>
                  <span class="lineup-player-name">${esc(p.name || '\u2014')}</span>
                  ${p.jersey ? `<span class="lineup-player-jersey">#${esc(p.jersey)}</span>` : ''}
                </div>
              `).join('')}
            </div>
          ` : ''}
        </div>
      `;
    };

    el.innerHTML = `
      <div class="lineup-grid">
        ${renderTeamColumn('away', awayStarters, awayBench)}
        ${renderTeamColumn('home', homeStarters, homeBench)}
      </div>
    `;
  }