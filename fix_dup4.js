const fs = require('fs');
const content = fs.readFileSync('C:/Users/Jose/Documents/NBA PREDICCION/web/app.js', 'utf8');

// Remove the old aTotal declaration at line 611 (old code that uses probOver/probUnder before they're defined)
const oldCode = `      if (hasMl) aMl.classList.add("has-line");
      // Total (away row)
      const aTotal = awayRow.querySelector(".odds-cell.total");
      aTotal.innerHTML = \`<label>O/U</label><b>\${hasTotal ? (g.total_odds ? (probOver >= probUnder ? "OVER" : "UNDER") : "—") : "—"}</b>\${g.total_odds ? \`<i class="odds">\${american(g.total_odds)}</i>\` : ""}\`;
      if (hasTotal) aTotal.classList.add("has-line");
      const aScore = awayRow.querySelector(".team-score");`;

const newCode = `      if (hasMl) aMl.classList.add("has-line");
      // Total (away row)
      const aTotal = awayRow.querySelector(".odds-cell.total");
      aTotal.innerHTML = \`<label>O/U</label><b>\${hasTotal ? (g.total_odds ? (probOver >= probUnder ? "OVER" : "UNDER") : "—") : "—"}</b>\${g.total_odds ? \`<i class="odds">\${american(g.total_odds)}</i>\` : ""}\`;
      if (hasTotal) aTotal.classList.add("has-line");
      const aScore = awayRow.querySelector(".team-score");`;

const newContent = content.replace(oldCode, newCode);
fs.writeFileSync('C:/Users/Jose/Documents/NBA PREDICCION/web/app.js', newContent);
console.log('Fixed duplicate aTotal declaration');