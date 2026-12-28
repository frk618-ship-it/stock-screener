// 辨識率基準測試:24 張虛構名片 × 8 種拍攝狀況,走 App 實際流程,計算欄位正確率。用法見 README.md。
// node bench.cjs [--engine paddle,tesseract] [--set dev|holdout|final|all] [--cards d1,h2] [--conds clean,...] [--page dist/index.html] [-v]
const { chromium } = require('playwright');
const fs = require('fs'), path = require('path');
const CARDS = require('./cards.cjs');
const arg = (k, d) => { const i = process.argv.indexOf('--' + k); return i < 0 ? d : process.argv[i + 1]; };
const NM = process.env.BENCH_MODULES || path.join(__dirname, 'node_modules');
const MODELS = process.env.BENCH_MODELS || path.join(__dirname, 'models');
const PAGE = arg('page', path.join(__dirname, '..', '..', 'dist', 'index.html')), OUT = arg('out', path.join(__dirname, 'out'));
const set = arg('set', 'all'), engines = arg('engine', 'paddle').split(','), V = process.argv.includes('-v'), WORKERS = +arg('workers', 4);
fs.mkdirSync(OUT, { recursive: true });
// 用瀏覽器的 3D 變形與濾鏡模擬:rz 旋轉、rx/ry 透視、scale 大小、f 濾鏡、shade 陰影、q JPEG 品質
const CONDS = {
  clean: { full: 1, q: 92 }, table: { rz: 6, q: 85 }, tilt: { rz: -4, rx: 24, ry: -14, q: 85 }, shadow: { rz: 3, shade: 1, q: 82 },
  rot90: { rz: 92, scale: 0.86, q: 85 }, upside: { rz: 176, q: 85 }, small: { rz: 2, scale: 0.42, f: 'blur(.55px)', q: 62 }, dim: { rz: -2, f: 'brightness(.5) contrast(.8) blur(.5px)', noise: 1, q: 70 },
};
const norm = s => String(s || '').normalize('NFKC').replace(/臺/g, '台').replace(/[\s\-()#.,:/]/g, '').toLowerCase();
const html = (c, o) => `<body style="margin:0;width:1200px;height:900px;overflow:hidden;background:${o.full ? '#fff' : 'repeating-linear-gradient(92deg,#6b5a4a 0 7px,#645342 7px 15px,#705e4c 15px 21px)'}">
<div style="position:absolute;inset:0;perspective:1500px;filter:${o.f || 'none'}"><div style="position:absolute;left:${o.full ? 0 : 150}px;top:${o.full ? 0 : 177}px;width:900px;height:545px;background:${c.bg};overflow:hidden;box-shadow:${o.full ? 'none' : '0 6px 22px rgba(0,0,0,.5)'};transform:rotateX(${o.rx || 0}deg) rotateY(${o.ry || 0}deg) rotate(${o.rz || 0}deg) scale(${o.scale || 1})">${c.html}</div></div>
${o.shade ? '<div style="position:absolute;inset:0;background:linear-gradient(105deg,rgba(0,0,0,0) 30%,rgba(0,0,0,.55) 62%,rgba(0,0,0,.3))"></div>' : ''}
${o.noise ? '<svg style="position:absolute;inset:0;width:100%;height:100%;opacity:.16"><filter id="n"><feTurbulence baseFrequency=".8" numOctaves="2"/></filter><rect width="100%" height="100%" filter="url(#n)"/></svg>' : ''}</body>`;
(async () => {
  const b = await chromium.launch();
  const cards = CARDS.filter(c => (arg('cards') ? arg('cards').split(',').includes(c.id) : set === 'all' || c.id[0] === set[0]));
  const conds = arg('conds', Object.keys(CONDS).join(',')).split(',');
  const jobs = []; const rp = await (await b.newContext({ viewport: { width: 1200, height: 900 }, deviceScaleFactor: 1.5 })).newPage();
  for (const c of cards) for (const k of conds) {
    const f = path.join(OUT, `${c.id}-${k}.jpg`), o = CONDS[k];
    if (!fs.existsSync(f)) { await rp.setContent(html(c, o)); await rp.evaluate(() => document.fonts.ready); await rp.screenshot({ path: f, type: 'jpeg', quality: o.q, ...(o.full ? { clip: { x: 0, y: 0, width: 900, height: 545 } } : {}) }); }
    jobs.push({ c, k, f });
  }
  const srv = require('http').createServer((q, r) => { r.setHeader('content-type', 'text/html; charset=utf-8'); r.end(fs.readFileSync(PAGE)); }).listen(0);
  await new Promise(r => srv.once('listening', r));
  const local = u => {
    const p = decodeURIComponent(new URL(u).pathname); let m;
    if ((m = p.match(/PaddlePaddle\/(.+)_onnx\/resolve\/[^/]+\/(.+)$/))) return path.join(MODELS, m[1], m[2]);
    if ((m = p.match(/^\/npm\/(@tesseract\.js-data\/[^/]+)\/(.*)$/))) return path.join(NM, m[1], m[2]);
    if ((m = p.match(/^\/npm\/(@?[^@]+)@v?[^/]+\/(.*)$/))) return path.join(NM, m[1], m[2]);
  };
  for (const eng of engines) {
    const T0 = Date.now(), res = [], q = jobs.slice(), errs = new Set();
    await Promise.all(Array.from({ length: WORKERS }, async () => {
      const ctx = await b.newContext();
      await ctx.route(/cdn\.jsdelivr\.net|huggingface\.co/, r => { const f = local(r.request().url()); if (!f || !fs.existsSync(f)) return r.fulfill({ status: 404, body: '' }); r.fulfill({ status: 200, body: fs.readFileSync(f), headers: { 'content-type': f.endsWith('.js') || f.endsWith('.mjs') ? 'application/javascript' : f.endsWith('.wasm') ? 'application/wasm' : 'application/octet-stream', 'access-control-allow-origin': '*' } }); });
      const p = await ctx.newPage(); p.on('pageerror', e => errs.add(e.message));
      await p.goto(`http://127.0.0.1:${srv.address().port}/`);
      for (let j; (j = q.shift());) {
        const r = await p.evaluate(async ({ url, eng }) => { try {
          const blob = await (await fetch(url)).blob(); const t0 = performance.now(); const prep = await CardOCR.prepare(blob); const r = await CardOCR[eng](prep, eng === 'tesseract' ? { langs: 'chi_tra' } : {});
          const chk = window.CardReview && r.lines ? [...CardReview.link(CardReview.pack(r), r.fields).check] : []; return { fields: r.fields, text: r.text, poor: r.poor, chk, ms: performance.now() - t0 }; } catch (e) { return { fields: {}, text: 'ERR ' + (e.stack || e), ms: 0 }; } }, { url: 'data:image/jpeg;base64,' + fs.readFileSync(j.f).toString('base64'), eng });
        const miss = Object.entries(j.c.truth).filter(([k, v]) => norm(r.fields[k]) !== norm(v)).map(([k, v]) => `${k}: ${v} ← ${r.fields[k] || '∅'}`);
        res.push({ id: j.c.id, k: j.k, n: Object.keys(j.c.truth).length, miss, ms: r.ms, text: r.text, poor: r.poor, chk: r.chk || [], wrong: Object.entries(j.c.truth).filter(([k, v]) => r.fields[k] && norm(r.fields[k]) !== norm(v)).map(x => x[0]), right: Object.entries(j.c.truth).filter(([k, v]) => norm(r.fields[k]) === norm(v)).map(x => x[0]) });
      }
      await ctx.close();
    }));
    const rate = a => { const n = a.reduce((s, r) => s + r.n, 0), m = a.reduce((s, r) => s + r.miss.length, 0); return n ? `${(100 * (n - m) / n).toFixed(1)}% (${n - m}/${n})` : '-'; };
    console.log(`\n## ${eng}`);
    for (const [nm, x] of [['dev', 'd'], ['holdout', 'h'], ['final', 'f']]) console.log(nm.padEnd(8), rate(res.filter(r => r.id[0] === x)));
    console.log(conds.map(k => `${k} ${rate(res.filter(r => r.k === k)).split(' ')[0]}`).join(' · '));
    const per = {}; res.forEach(r => r.miss.forEach(m => { const f = m.split(':')[0]; per[f] = (per[f] || 0) + 1; }));
    console.log('misses by field', JSON.stringify(per), '| median', (res.map(r => r.ms).sort((a, c) => a - c)[res.length >> 1] / 1000).toFixed(1) + 's per card,', ((Date.now() - T0) / 1000).toFixed(0) + 's total', errs.size ? [...errs] : '');
    const cnt = (k, f) => res.reduce((s, r) => s + r[k].filter(x => f(r, x)).length, 0), W = cnt('wrong', () => 1), R = cnt('right', () => 1);
    if (W && eng === 'paddle') console.log(`「請核對」標示:填錯的欄位標出 ${cnt('wrong', (r, x) => r.chk.includes(x))}/${W}(含重拍提醒 ${cnt('wrong', (r, x) => r.chk.includes(x) || r.poor)}/${W}),填對卻被標 ${cnt('right', (r, x) => r.chk.includes(x))}/${R}`);
    fs.writeFileSync(path.join(OUT, `${eng}.json`), JSON.stringify(res, null, 1));
    if (V) for (const r of res.filter(r => r.miss.length)) console.log(`${r.id}/${r.k}  ${r.miss.join(' | ')}`);
  }
  await b.close(); srv.close();
})();
