const fs = require('fs');
const content = fs.readFileSync('C:/Users/Jose/Documents/NBA PREDICCION/web/app.js', 'utf8');

// Remove the first aTotal declaration (lines 610-613)
const lines = content.split('\n');
const newLines = [];
let skipNext = false;
for (let i = 0; i < lines.length; i++) {
  const line = lines[i];
  // Skip the first aTotal declaration block (lines 610-613 in 1-indexed, which is 609-612 in 0-indexed)
  if (i === 609 && line.trim() === '// Total (away row)') {
    skipNext = true;
    continue;
  }
  if (skipNext) {
    if (line.trim().startsWith('const aTotal = awayRow.querySelector(".odds-cell.total");')) {
      continue;
    }
    if (line.trim().startsWith('aTotal.innerHTML =')) {
      continue;
    }
    if (line.trim().startsWith('if (hasTotal) aTotal.classList.add("has-line");')) {
      skipNext = false;
      continue;
    }
    continue;
  }
  newLines.push(line);
}

const newContent = newLines.join('\n');
fs.writeFileSync('C:/Users/Jose/Documents/NBA PREDICCION/web/app.js', newContent);
console.log('Fixed duplicate aTotal declaration by line removal');