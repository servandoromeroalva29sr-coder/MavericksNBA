const fs = require('fs');
const content = fs.readFileSync('C:/Users/Jose/Documents/NBA PREDICCION/web/app.js', 'utf8');

// Remove the duplicate aTotal declaration at line 643 (the second one)
const oldCode = `      if (hasMl) hMl.classList.add("has-line");
      // Helper: get prob_over/prob_under from markets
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
      // Total (away row)
      const aTotal = awayRow.querySelector(".odds-cell.total");`;

const newCode = `      if (hasMl) hMl.classList.add("has-line");
      // Total (away row)
      const aTotal = awayRow.querySelector(".odds-cell.total");`;

const newContent = content.replace(oldCode, newCode);
fs.writeFileSync('C:/Users/Jose/Documents/NBA PREDICCION/web/app.js', newContent);
console.log('Fixed duplicate aTotal declaration');