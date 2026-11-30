// Same LCD geometry and segment glyphs as the full panel; no controls or simulation.
const segments={0:'abcedf',1:'bc',2:'abged',3:'abgcd',4:'fgbc',5:'afgcd',6:'afgecd',7:'abc',8:'abcdefg',9:'abfgcd',C:'adef',A:'abcefg',B:'cdefg',D:'bcdeg',E:'adefg',F:'aefg',P:'abefg','-':'g',' ':''};const polygons={a:'9,2 35,2 40,7 35,12 9,12 4,7',b:'37,14 42,9 42,38 37,43 32,38 32,19',c:'37,47 42,42 42,72 37,77 32,72 32,52',d:'9,74 35,74 40,79 35,84 9,84 4,79',e:'2,47 7,42 12,47 12,72 7,77 2,72',f:'2,14 7,9 12,14 12,38 7,43 2,38',g:'9,38 35,38 40,43 35,48 9,48 4,43'};
// Fixed LCD coordinates follow the controller-display diagram in the IC-2730 manual.
// Both bands use the same 520 × 280 coordinate grid, so labels cannot drift with fonts.
function lcdNumber(chars,x,y,width,height){let parts=[],offset=0;for(const c of chars){if(c==='.'){parts.push(`<rect x="${offset}" y="77" width="6" height="7" rx="1"/>`);offset+=10;continue}parts.push(`<g transform="translate(${offset},0)">${Object.entries(polygons).map(([k,p])=>`<polygon points="${p}" opacity="${segments[c]?.includes(k)?1:.018}"/>`).join('')}</g>`);offset+=49}return `<g transform="translate(${x},${y}) scale(${width/offset},${height/86})">${parts.join('')}</g>`}
// Fourteen independently drawn LCD segments; no font dependency for menu glyphs.
const alphaPolygons={a:'9,2 35,2 39,6 35,10 9,10 5,6',b:'37,12 41,8 43,12 43,37 39,41 35,37 35,16',c:'39,46 43,42 43,73 39,77 35,73 35,50',d:'9,76 35,76 39,80 35,84 9,84 5,80',e:'3,47 7,43 11,47 11,72 7,76 3,72',f:'3,13 7,9 11,13 11,37 7,41 3,37',g1:'10,39 19,39 22,43 19,47 10,47 6,43',g2:'25,39 34,39 38,43 34,47 25,47 22,43',h:'12,13 17,17 22,33 20,38 17,34 12,19',i:'20,12 24,12 24,34 22,38 20,34',j:'32,13 32,19 27,34 24,38 22,33 27,17',k:'17,52 20,48 22,53 17,69 12,74 12,68',l:'20,52 22,48 24,52 24,74 20,74',m:'24,48 27,52 32,68 32,74 27,69 22,53'};
const alphaGlyphs={A:'a b c e f g1 g2',B:'a b c d g2 i l',C:'a d e f',D:'a b c d i l',E:'a d e f g1 g2',F:'a e f g1 g2',G:'a c d e f g2',H:'b c e f g1 g2',I:'a d i l',J:'b c d e',K:'e f j m',L:'d e f',M:'b c e f h j',N:'b c e f h m',O:'a b c d e f',P:'a b e f g1 g2',Q:'a b c d e f m',R:'a b e f g1 g2 m',S:'a c d f g1 g2',T:'a i l',U:'b c d e f',V:'e f j k',W:'b c e f k m',X:'h j k m',Y:'h j l',Z:'a d j k','0':'a b c d e f','1':'b c','2':'a b d e g1 g2','3':'a b c d g1 g2','4':'b c f g1 g2','5':'a c d f g1 g2','6':'a c d e f g1 g2','7':'a b c','8':'a b c d e f g1 g2','9':'a b c d f g1 g2','-':'g1 g2','+':'g1 g2 i l','/':'j k',' ':''};
function lcdFrequency(text) {
  const parts = [];
  let cell = 0;
  let decimalShown = false;
  let visible = '';
  for (const character of String(text).toUpperCase()) {
    if (character === '.') {
      if (!decimalShown && cell > 0 && cell < 6) {
        parts.push(`<rect x="${cell * 49 - 4}" y="77" width="5" height="7" rx=".8"/>`);
        decimalShown = true;
        visible += '.';
      }
      continue;
    }
    if (cell === 6) break;
    parts.push(lcdCharacter(character, cell++));
    visible += character;
  }
  for (; cell < 6; cell++) parts.push(lcdCharacter(' ', cell));
  const label = visible.replaceAll('&', '&amp;').replaceAll('"', '&quot;');
  return `<foreignObject x="0" y="54" width="475" height="124">
    <svg class="menu-segment-strip" viewBox="0 0 294 87" preserveAspectRatio="none" role="img"
      aria-label="${label}">${parts.join('')}</svg>
  </foreignObject>`;
}

function lcdCharacter(character, cell) {
  const active = (alphaGlyphs[character] || '').split(' ');
  const shapes = Object.entries(alphaPolygons).map(([name, points]) =>
    `<polygon points="${points}" opacity="${active.includes(name) ? 1 : .012}"/>`
  ).join('');
  return `<g transform="translate(${cell * 49},0)">${shapes}</g>`;
}

function lcdTextMark(text, x, y, size, on, width) {
  const fitted = width ? `textLength="${width}" lengthAdjust="spacingAndGlyphs"` : '';
  return `<text data-lcd-mark="${text}" x="${x}" y="${y}" font-size="${size}" ${fitted}
    opacity="${on ? 1 : .018}">${text}</text>`;
}

function lcdBadge(text, x, y, width, height, on) {
  return `<g data-lcd-mark="${text}" opacity="${on ? 1 : .018}">
    <rect x="${x}" y="${y}" width="${width}" height="${height}" rx="6"/>
    <text x="${x + width / 2}" y="${y + height - 5}" text-anchor="middle"
      font-size="${height - 2}" font-weight="700" fill="#eef2ee">${text}</text>
  </g>`;
}

const lcdBell = '<path d="M274 12q-7 0-7 10v5h14v-5q0-10-7-10m-3 19h6" fill="none" stroke="currentColor" stroke-width="3"/>';

function lcdFineMarks(fine) {
  return `
    ${lcdTextMark('75', 478, 113, 28, fine === 75, 37)}
    ${lcdTextMark('50', 478, 146, 28, fine === 50, 37)}
    ${lcdTextMark('25', 478, 179, 28, fine === 25, 37)}`;
}

function lcdBandMarks(labels, { blinkBusy = false } = {}) {
  const has = name => labels.includes(name);
  const duplex = has('DUP+') ? 'DUP+' : 'DUP−';
  return `
    ${lcdBadge('MAIN', 0, 4, 102, 32, has('MAIN'))}
    ${lcdBadge('TX', 113, 4, 70, 32, has('TX'))}
    ${lcdTextMark(duplex, 192, 29, 31, has(duplex), 78)}
    ${lcdTextMark('TSQL', 285, 29, 31, has('TSQL') || has('TSQL-R'), 84)}
    ${lcdTextMark('T', 285, 29, 31, has('T'))}
    ${lcdTextMark('DTCS', 383, 29, 31, has('DTCS') || has('DTCS-R'), 85)}
    ${lcdTextMark('−R', 472, 29, 29, has('TSQL-R') || has('DTCS-R'), 45)}
    <g class="${blinkBusy ? 'lcd-blink' : ''}">${lcdTextMark('BUSY', 0, 217, 30, has('BUSY'), 60)}</g>
    ${lcdTextMark('LOW', 72, 217, 30, has('LOW'), 55)}
    ${lcdTextMark('MID', 147, 217, 30, has('MID'), 47)}
    ${lcdTextMark('NAR', 203, 217, 30, has('NAR'), 49)}
    ${lcdTextMark('AM', 258, 217, 30, has('AM'), 38)}
    ${lcdBadge('MR', 301, 193, 56, 28, has('MR'))}
    <g data-lcd-badge="SKIP" opacity="${has('SKIP') ? 1 : .018}">
      <rect x="301" y="228" width="56" height="27" rx="4" fill="none" stroke="#222d30" stroke-width="2"/>
      ${lcdTextMark('SKIP', 303, 250, 26, true, 52)}
    </g>`;
}


export { lcdFrequency, lcdFineMarks, lcdBandMarks, lcdNumber };
