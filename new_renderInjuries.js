function renderInjuries(g) {
    // Injuries ahora en panel derecho (#injuries-panel)
    const el = $("#injury-list");
    if (!el) return;

    const injuries = g.injuries || [];

    // Actualizar contador en el header
    const cnt = $("#injury-count");
    if (cnt) cnt.textContent = injuries.length;

    if (!injuries.length) {
      el.innerHTML = '<div class="empty">Sin bajas reportadas</div>';
      return;
    }

    // Agrupar por equipo
    const homeInjuries = injuries.filter(i => (i.team_abbr || "").toUpperCase() === (g.home || "").toUpperCase());
    const awayInjuries = injuries.filter(i => (i.team_abbr || "").toUpperCase() === (g.away || "").toUpperCase());
    const otherInjuries = injuries.filter(i => {
      const t = (i.team_abbr || "").toUpperCase();
      return t !== (g.home || "").toUpperCase() && t !== (g.away || "").toUpperCase();
    });

    const renderTeamInjuries = (teamName, teamAbbr, teamInjuries) => {
      if (!teamInjuries.length) return '';
      return `
        <div class="injury-team-block">
          <div class="injury-team-header">
            <span class="injury-team-name">${esc(teamName)}</span>
            <span class="injury-team-abbr">${esc(teamAbbr)}</span>
            <span class="injury-team-count">${teamInjuries.length}</span>
          </div>
          <div class="injury-player-list">
            ${teamInjuries.map(i => {
              const displayStatus = mapInjuryStatus(i.status);
              const statusClass = displayStatus === "OUT" ? "injury-badge-out" :
                                  displayStatus === "QUESTIONABLE" ? "injury-badge-q" :
                                  displayStatus === "DOUBTFUL" ? "injury-badge-dtd" :
                                  displayStatus === "DAY-TO-DAY" ? "injury-badge-dtd" :
                                  displayStatus === "AVAILABLE" ? "injury-badge-available" : "";
              const impact = i.impact != null ? n(i.impact, 1) + " pts" : "—";
              return `
                <div class="injury-player-row ${(i.impact||0)===0 ? 'zero' : ''}">
                  <div class="injury-player-info">
                    <span class="injury-player-name">${esc(i.player_name || '—')}</span>
                    <span class="injury-player-pos">${esc(i.position || '—')}</span>
                  </div>
                  <div class="injury-player-status">
                    <span class="injury-badge ${statusClass}">${esc(displayStatus)}</span>
                    <span class="injury-impact">${impact}</span>
                    ${i.reason ? `<span class="injury-reason">${esc(i.reason)}</span>` : ''}
                  </div>
                </div>
              `;
            }).join('')}
          </div>
        </div>
      `;
    };

    el.innerHTML = `
      ${renderTeamInjuries(g.away, g.away, awayInjuries)}
      ${renderTeamInjuries(g.home, g.home, homeInjuries)}
      ${otherInjuries.length ? renderTeamInjuries('Otros', '', otherInjuries) : ''}
    `;
  }