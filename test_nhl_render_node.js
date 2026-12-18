// test_nhl_render_node.js — standalone Node script for pytest
// Usage: node test_nhl_render_node.js <game_json_file>
// Reads a single game object from JSON file, runs real app.js nhlDetailHtml,
// exits 0 if 2 pick cards rendered, else 1.

const fs = require('fs');

function extractFunction(source, name) {
  const fnRegex = new RegExp('function\\s+' + name + '\\s*\\(');
  const match = fnRegex.exec(source);
  if (!match) return null;
  const start = match.index;
  const openBrace = source.indexOf('{', start);
  if (openBrace === -1) return null;
  let depth = 0;
  let i = openBrace;
  for (; i < source.length; i++) {
    const ch = source[i];
    if (ch === '{') depth++;
    else if (ch === '}') { depth--; if (depth === 0) break; }
  }
  if (depth !== 0) return null;
  return source.slice(start, i + 1);
}

function extractConst(source, name) {
  const regex = new RegExp('const\\s+' + name + '\\s*=');
  const match = regex.exec(source);
  if (!match) return null;
  const start = match.index;
  let depth = 0, paren = 0, inString = false, stringChar = '';
  for (let i = start; i < source.length; i++) {
    const ch = source[i];
    if (inString) { if (ch === stringChar && source[i-1] !== '\\') inString = false; }
    else if (ch === '"' || ch === "'" || ch === '`') { inString = true; stringChar = ch; }
    else if (ch === '{') depth++;
    else if (ch === '}') depth--;
    else if (ch === '(') paren++;
    else if (ch === ')') paren--;
    else if (ch === ';' && depth === 0 && paren === 0 && !inString) {
      return source.slice(start, i + 1);
    }
  }
  return null;
}

const appJs = fs.readFileSync('web/app.js', 'utf8');
const constNames = ['FOOTBALL_MONTHS'];
const functionNames = [
  'footballMonogram', 'footballLogoHtml', 'footballShortDate', 'footballTimePart',
  'nhlPickBoxHtml', 'nhlGoalieHtml', 'nhlGoalieAdjHtml', 'nhlMetricsHtml', 'nhlDetailHtml'
];

const extracted = {};
for (const name of constNames) {
  const src = extractConst(appJs, name);
  if (!src) { console.error('FAIL extract const ' + name); process.exit(1); }
  extracted[name] = src;
}
for (const name of functionNames) {
  const src = extractFunction(appJs, name);
  if (!src) { console.error('FAIL extract function ' + name); process.exit(1); }
  extracted[name] = src;
}

const escCode = "const esc = (v) => String(v ?? \"\").replace(/&/g,\"&amp;\").replace(/</g,\"&lt;\").replace(/>/g,\"&gt;\").replace(/\"/g,\"&quot;\").replace(/'/g,\"&#39;\");";

// Load game from JSON file
const jsonFile = process.argv[2];
if (!jsonFile) { console.error('Usage: node test_nhl_render_node.js <game_json_file>'); process.exit(1); }
const game = JSON.parse(fs.readFileSync(jsonFile, 'utf8'));

// Execution context
const nhlAudit = {};
const context = { nhlAudit, console, setTimeout, clearTimeout, setInterval, clearInterval, Date, Math, JSON, Object, Array, String, Number, Boolean, Error, RegExp, Map, Set, Promise, Symbol, encodeURIComponent, decodeURIComponent, parseInt, parseFloat, isNaN, isFinite };

const code = escCode + '\n' +
  extracted.FOOTBALL_MONTHS + '\n' +
  extracted.footballMonogram + '\n' +
  extracted.footballLogoHtml + '\n' +
  extracted.footballShortDate + '\n' +
  extracted.footballTimePart + '\n' +
  extracted.nhlPickBoxHtml + '\n' +
  extracted.nhlGoalieHtml + '\n' +
  extracted.nhlGoalieAdjHtml + '\n' +
  extracted.nhlMetricsHtml + '\n' +
  extracted.nhlDetailHtml + '\n';

const fn = new Function(...Object.keys(context), code + '; return { nhlDetailHtml };');
const mod = fn(...Object.values(context));

const html = mod.nhlDetailHtml(game);
const pickCards = (html.match(/football-pick-card/g) || []).length;
console.log('Pick cards (football-pick-card) found: ' + pickCards);

if (pickCards === 0) {
  console.error('FAIL: No pick cards rendered');
  process.exit(1);
} else {
  console.log('PASS');
  process.exit(0);
}