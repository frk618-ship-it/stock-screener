/* 核對畫面:在名片照片上標出每行文字、顯示欄位對應的局部放大圖、點照片上的文字填入欄位。 */
(function (root) {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';

  /** 把辨識結果整理成可以存進名片的精簡格式 */
  function pack(r) {
    if (!r || !r.lines) return null;
    return { size: r.size.map(Math.round), lines: r.lines.map(l => ({ text: l.text, conf: +l.conf.toFixed(3), low: +(l.low ?? l.conf).toFixed(3), quad: l.quad.map(p => p.map(Math.round)) })) };
  }
  /** 這一行有沒有把握不足的字 */
  const doubtful = l => l.low < 0.55 || l.conf < 0.88;

  /** 欄位 → 行號,以及需要人工核對的欄位 */
  function link(ocr, fields) {
    if (!ocr) return { map: {}, check: new Set(), unused: [] };
    const map = root.CardParser.locate(fields, ocr.lines.map(l => l.text)), used = new Set(Object.values(map).flat());
    return {
      map, check: new Set(Object.keys(map).filter(k => map[k].some(i => doubtful(ocr.lines[i])))),
      unused: ocr.lines.map((l, i) => i).filter(i => !used.has(i) && ocr.lines[i].text.replace(/[\s\W_]/g, '').length + (ocr.lines[i].text.match(/[\u3040-\u9fff]/g) || []).length > 1),
    };
  }

  /** 在照片上疊文字框;onPick(行號) 為點選回呼 */
  function overlay(host, ocr, onPick) {
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', `0 0 ${ocr.size[0]} ${ocr.size[1]}`); svg.setAttribute('class', 'boxes');
    ocr.lines.forEach((l, i) => {
      const p = document.createElementNS(NS, 'polygon');
      p.setAttribute('points', l.quad.map(q => q.join(',')).join(' ')); p.dataset.i = i;
      p.setAttribute('role', 'button'); p.setAttribute('aria-label', l.text);
      p.addEventListener('click', e => { e.stopPropagation(); onPick(i); });
      svg.appendChild(p);
    });
    host.appendChild(svg);
    return svg;
  }

  /** 一或多行的局部放大圖 */
  function cropLines(img, ocr, idx) {
    const pts = idx.flatMap(i => ocr.lines[i].quad), k = img.naturalWidth / ocr.size[0];
    const xs = pts.map(p => p[0] * k), ys = pts.map(p => p[1] * k), pad = 4 * k;
    const x = Math.max(0, Math.min(...xs) - pad), y = Math.max(0, Math.min(...ys) - pad), w = Math.min(img.naturalWidth, Math.max(...xs) + pad) - x, h = Math.min(img.naturalHeight, Math.max(...ys) + pad) - y;
    const c = document.createElement('canvas'), z = Math.min(3, 900 / w); c.width = Math.max(1, w * z); c.height = Math.max(1, h * z); c.className = 'crop';
    const g = c.getContext('2d'); g.imageSmoothingQuality = 'high'; g.drawImage(img, x, y, w, h, 0, 0, c.width, c.height);
    return c;
  }

  root.CardReview = { pack, link, overlay, cropLines, doubtful };
})(typeof self !== 'undefined' ? self : this);
