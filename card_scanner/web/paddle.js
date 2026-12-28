/* PaddleOCR(PP-OCRv5 mobile)瀏覽器版:onnxruntime-web(WASM)執行官方 ONNX 模型,照片不離開裝置。
 * 流程:文字偵測(DB)→ 取出每一行的旋轉外框 → 轉正裁切 → 文字辨識(CTC)。
 * 一個模型同時認得繁中、簡中、英文、日文;除了文字,也回傳每行的位置、字高與可信度,
 * 供欄位判斷(姓名通常字最大)與「在照片上標出來」使用。
 * boxesFromMap / decodeCtc / groupRows 是純函式,Node 測試共用。 */
(function (root) {
  'use strict';
  const HF = 'https://huggingface.co/PaddlePaddle/';
  // 版本釘死:模型以 commit、執行環境以版本號指定
  const ASSETS = {
    ort: 'https://cdn.jsdelivr.net/npm/onnxruntime-web@1.23.2/dist/',
    det: { url: HF + 'PP-OCRv5_mobile_det_onnx/resolve/e6f4fa85f00e168c862bc462aebca69eef9b3d3d/inference.onnx', bytes: 4826518 },
    rec: { url: HF + 'PP-OCRv5_mobile_rec_onnx/resolve/ed152b8b495f84de93cda5709d768548a9127622/inference.onnx', bytes: 16534782 },
  };
  // Android App:引擎與模型包在 App 裡,不需要網路
  const BUNDLED = !!root.CardAndroid;
  if (BUNDLED) { ASSETS.ort = new URL('engine/', root.location.href).href; ASSETS.det.url = ASSETS.ort + 'det.onnx'; ASSETS.rec.url = ASSETS.ort + 'rec.onnx'; }
  const CACHE = 'card-ocr-models-v1';

  /* ---------- 純函式 ---------- */
  function convexHull(pts) {
    pts = pts.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    const half = list => {
      const h = [];
      for (const p of list) { while (h.length > 1 && cross(h[h.length - 2], h[h.length - 1], p) <= 0) h.pop(); h.push(p); }
      h.pop();
      return h;
    };
    return half(pts).concat(half(pts.reverse()));
  }

  /** 最小面積外接矩形 → {cx, cy, w, h, angle(弧度,寬邊方向,-45°..45° 以水平為主)} */
  function minAreaRect(pts) {
    const hull = pts.length > 2 ? convexHull(pts) : pts;
    let best = null;
    for (let i = 0; i < hull.length; i++) {
      const a = hull[i], b = hull[(i + 1) % hull.length];
      const t = Math.atan2(b[1] - a[1], b[0] - a[0]), c = Math.cos(t), s = Math.sin(t);
      let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
      for (const p of hull) {
        const u = p[0] * c + p[1] * s, v = -p[0] * s + p[1] * c;
        if (u < x0) x0 = u; if (u > x1) x1 = u; if (v < y0) y0 = v; if (v > y1) y1 = v;
      }
      const area = (x1 - x0) * (y1 - y0);
      if (!best || area < best.area) {
        const u = (x0 + x1) / 2, v = (y0 + y1) / 2;
        best = { area, w: x1 - x0, h: y1 - y0, angle: t, cx: u * c - v * s, cy: u * s + v * c };
      }
    }
    if (!best) return null;
    let { w, h, angle } = best;
    while (angle > Math.PI / 4) { angle -= Math.PI / 2; [w, h] = [h, w]; }
    while (angle <= -Math.PI / 4) { angle += Math.PI / 2; [w, h] = [h, w]; }
    return { cx: best.cx, cy: best.cy, w, h, angle };
  }

  /** DB 後處理:機率圖 → 文字行外框(原圖座標)。sx、sy 是機率圖到原圖的倍率 */
  function boxesFromMap(prob, W, H, sx = 1, sy = 1, { thresh = 0.3, boxThresh = 0.5, unclip = 1.6, minSize = 3 } = {}) {
    const seen = new Uint8Array(W * H), stack = new Int32Array(W * H), out = [];
    for (let s = 0; s < prob.length; s++) {
      if (seen[s] || prob[s] <= thresh) continue;
      let top = 0, sum = 0, n = 0;
      const rowMin = new Map(), rowMax = new Map();
      stack[top++] = s; seen[s] = 1;
      while (top) {
        const p = stack[--top], x = p % W, y = (p / W) | 0;
        sum += prob[p]; n++;
        if (!rowMin.has(y) || x < rowMin.get(y)) rowMin.set(y, x);
        if (!rowMax.has(y) || x > rowMax.get(y)) rowMax.set(y, x);
        for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
          const xx = x + dx, yy = y + dy;
          if (xx < 0 || yy < 0 || xx >= W || yy >= H) continue;
          const q = yy * W + xx;
          if (!seen[q] && prob[q] > thresh) { seen[q] = 1; stack[top++] = q; }
        }
      }
      if (n < 12 || sum / n < boxThresh) continue;
      const pts = [];
      for (const [y, x] of rowMin) { pts.push([x, y], [x, y + 1]); }
      for (const [y, x] of rowMax) { pts.push([x + 1, y], [x + 1, y + 1]); }
      const r = minAreaRect(pts);
      if (!r || Math.min(r.w, r.h) < minSize) continue;
      const d = r.w * r.h * unclip / (2 * (r.w + r.h));
      // 在原圖座標重算(sx≈sy,差異極小)
      out.push({ cx: r.cx * sx, cy: r.cy * sy, w: (r.w + 2 * d) * sx, h: (r.h + 2 * d) * sy, angle: r.angle, score: sum / n });
    }
    return out;
  }

  /** CTC 解碼 → {text, conf, chars:[每字可信度]};logits 為 T×C 的機率 */
  function decodeCtc(data, T, C, dict) {
    let text = '', prev = 0;
    const chars = [];
    for (let t = 0; t < T; t++) {
      let k = 0, v = -Infinity;
      for (let c = 0, o = t * C; c < C; c++) if (data[o + c] > v) { v = data[o + c]; k = c; }
      if (k && k !== prev) {
        const ch = k - 1 < dict.length ? dict[k - 1] : ' ';
        text += ch; chars.push(v);
      }
      prev = k;
    }
    return { text, conf: chars.length ? chars.reduce((a, b) => a + b, 0) / chars.length : 0, chars };
  }

  const corners = b => {
    const c = Math.cos(b.angle), s = Math.sin(b.angle), dx = b.w / 2, dy = b.h / 2;
    return [[-dx, -dy], [dx, -dy], [dx, dy], [-dx, dy]].map(([x, y]) => [b.cx + x * c - y * s, b.cy + x * s + y * c]);
  };

  const LABEL_ONLY = /^(手\s*機|行動(電話)?|電\s*話|傳\s*真|地\s*址|公司地址|信\s*箱|網\s*址|統一編號|統編|分\s*機|e-?mail|mobile|cell|tel|phone|fax|add(ress)?|web(site)?|line(\s*id)?|[tmfeao])\s*[:.]?$/i;

  /** 同一列上被拆開的片段接回來:字距小的直接相連;單獨的標籤(「電話」)接右邊最近的內容 */
  function groupRows(lines) {
    const used = new Set(), out = [];
    const sorted = lines.slice().sort((a, b) => (a.cx - a.w / 2) - (b.cx - b.w / 2));
    const sameRow = (a, b) => Math.abs(a.cy + Math.tan(a.angle) * (b.cx - a.cx) - b.cy) < Math.min(a.h, b.h) * 0.45 && Math.max(a.h, b.h) / Math.min(a.h, b.h) < 1.5;
    for (const l of sorted) {
      if (used.has(l)) continue;
      used.add(l);
      const parts = [l];
      for (;;) {
        const last = parts[parts.length - 1], right = last.cx + last.w / 2;
        let next = null, gap = Infinity;
        for (const m of sorted) {
          if (used.has(m) || !sameRow(last, m)) continue;
          const g = m.cx - m.w / 2 - right;
          if (g > -last.h * 0.8 && g < gap) { gap = g; next = m; }
        }
        const isLabel = parts.length === 1 && LABEL_ONLY.test(last.text.trim());
        if (!next || gap > (isLabel ? last.h * 8 : last.h * 0.55)) break;
        used.add(next); parts.push(next);
      }
      if (parts.length === 1) { out.push(l); continue; }
      const x0 = Math.min(...parts.map(p => p.cx - p.w / 2)), x1 = Math.max(...parts.map(p => p.cx + p.w / 2));
      const n = parts.reduce((s, p) => s + p.text.length, 0) || 1;
      out.push({ text: parts.map(p => p.text.trim()).join(' '), conf: parts.reduce((s, p) => s + p.conf * p.text.length, 0) / n, low: Math.min(...parts.map(p => p.low ?? p.conf)), cx: (x0 + x1) / 2,
        cy: parts.reduce((s, p) => s + p.cy, 0) / parts.length, w: x1 - x0, h: Math.max(...parts.map(p => p.h)), angle: l.angle });
    }
    return out.sort((a, b) => Math.abs(a.cy - b.cy) > Math.min(a.h, b.h) * 0.5 ? a.cy - b.cy : a.cx - b.cx);
  }

  /* ---------- 載入 ---------- */
  let ready = null;
  function script(src) {
    return new Promise((res, rej) => {
      const s = document.createElement('script');
      s.src = src; s.crossOrigin = 'anonymous'; s.onload = res; s.onerror = () => { s.remove(); rej(new Error('無法下載辨識引擎,請確認網路連線')); };
      document.head.appendChild(s);
    });
  }
  /** 下載並快取(Cache API):第二次起不需要網路 */
  async function fetchCached(url, bytes, onBytes) {
    let cache = null;
    if (!BUNDLED) try { cache = await caches.open(CACHE); const hit = await cache.match(url); if (hit) { const b = await hit.arrayBuffer(); if (!bytes || b.byteLength === bytes) { onBytes(b.byteLength); return b; } await cache.delete(url); } } catch (e) { cache = null; }
    const res = await fetch(url).catch(() => null);
    if (!res || !res.ok) throw new Error('無法下載辨識模型,請確認網路連線');
    const chunks = []; let got = 0;
    const rd = res.body.getReader();
    for (;;) { const { done, value } = await rd.read(); if (done) break; chunks.push(value); got += value.length; onBytes(got); }
    if (bytes && got !== bytes) throw new Error('辨識模型下載不完整,請再試一次');
    const buf = await new Blob(chunks).arrayBuffer();
    if (cache) try { await cache.put(url, new Response(buf)); } catch (e) { /* 空間不足就不快取 */ }
    return buf;
  }

  function load(onProgress) {
    if (ready) return ready;
    ready = (async () => {
      const wasmUrl = ASSETS.ort + 'ort-wasm-simd-threaded.wasm', wasmBytes = 11905541;
      const total = ASSETS.det.bytes + ASSETS.rec.bytes + wasmBytes, got = [0, 0, 0];
      const tick = i => n => { got[i] = n; const g = got[0] + got[1] + got[2]; onProgress && (BUNDLED ? onProgress('init', Math.min(1, g / total) * 0.9) : onProgress('download', Math.min(1, g / total), g, total)); };
      const [, wasm, det, rec] = await Promise.all([
        root.ort ? null : script(ASSETS.ort + 'ort.wasm.min.js'),
        fetchCached(wasmUrl, wasmBytes, tick(0)),
        fetchCached(ASSETS.det.url, ASSETS.det.bytes, tick(1)),
        fetchCached(ASSETS.rec.url, ASSETS.rec.bytes, tick(2)),
      ]);
      onProgress && onProgress('init', null);
      const ort = root.ort;
      ort.env.wasm.wasmBinary = wasm;
      ort.env.wasm.wasmPaths = ASSETS.ort;
      ort.env.wasm.numThreads = root.crossOriginIsolated ? Math.min(4, navigator.hardwareConcurrency || 1) : 1;
      ort.env.logLevel = 'error';
      const opt = { executionProviders: ['wasm'], graphOptimizationLevel: 'all' };
      return { ort, det: await ort.InferenceSession.create(det, opt), rec: await ort.InferenceSession.create(rec, opt) };
    })();
    ready.catch(() => { ready = null; });
    return ready;
  }

  /* ---------- 推論 ---------- */
  function mk(w, h) { const c = document.createElement('canvas'); c.width = Math.max(1, Math.round(w)); c.height = Math.max(1, Math.round(h)); return c; }
  const g2d = c => { const g = c.getContext('2d', { willReadFrequently: true }); g.imageSmoothingEnabled = true; g.imageSmoothingQuality = 'high'; return g; };
  /** canvas → CHW Float32(BGR,依模型的正規化) */
  function tensorData(c, mean, std, padW) {
    const { width: w, height: h } = c, W = Math.max(w, padW || 0), px = g2d(c).getImageData(0, 0, w, h).data, out = new Float32Array(3 * h * W);
    for (let ch = 0; ch < 3; ch++) {
      const src = 2 - ch, m = mean[ch], s = std[ch], o = ch * h * W;
      for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) out[o + y * W + x] = (px[(y * w + x) * 4 + src] / 255 - m) / s;
    }
    return { data: out, W, h };
  }

  // 推論占用主執行緒:每一步之間讓瀏覽器先把進度畫出來
  const breathe = () => new Promise(r => setTimeout(r, 16));

  async function detect(m, src, side) {
    await breathe();
    const k = side / Math.max(src.width, src.height);
    const w = Math.max(32, Math.round(src.width * k / 32) * 32), h = Math.max(32, Math.round(src.height * k / 32) * 32);
    const c = mk(w, h), g = g2d(c);
    g.fillStyle = '#fff'; g.fillRect(0, 0, w, h); g.drawImage(src, 0, 0, w, h);
    const t = tensorData(c, [0.485, 0.456, 0.406], [0.229, 0.224, 0.225]);
    const out = await m.det.run({ [m.det.inputNames[0]]: new m.ort.Tensor('float32', t.data, [1, 3, h, w]) });
    return boxesFromMap(out[m.det.outputNames[0]].data, w, h, src.width / w, src.height / h);
  }

  /** 依外框把一行文字轉正裁下,高 48 px;turn 為額外旋轉(0 或 180) */
  function cropLine(src, b, turn = 0) {
    const vertical = b.h > b.w * 1.5; // 直行(側躺的字)
    const lw = vertical ? b.h : b.w, lh = vertical ? b.w : b.h, k = 48 / lh;
    const c = mk(Math.min(3200, Math.max(16, lw * k)), 48), g = g2d(c);
    g.fillStyle = '#fff'; g.fillRect(0, 0, c.width, 48);
    g.translate(c.width / 2, 24); g.scale(k, k);
    g.rotate(-b.angle + (vertical ? Math.PI / 2 : 0) + turn * Math.PI / 180);
    // 縮小很多時先降採樣,避免鋸齒:瀏覽器的 high quality smoothing 已處理
    g.translate(-b.cx, -b.cy); g.drawImage(src, 0, 0);
    return c;
  }

  async function readLine(m, dict, c) {
    const t = tensorData(c, [0.5, 0.5, 0.5], [0.5, 0.5, 0.5], 320);
    const out = await m.rec.run({ [m.rec.inputNames[0]]: new m.ort.Tensor('float32', t.data, [1, 3, 48, t.W]) });
    const o = out[m.rec.outputNames[0]];
    return decodeCtc(o.data, o.dims[1], o.dims[2], dict);
  }

  const turnCanvas = (img, deg) => {
    const t = deg * Math.PI / 180, s = Math.abs(Math.sin(t)), co = Math.abs(Math.cos(t));
    const c = mk(img.width * co + img.height * s, img.width * s + img.height * co), g = g2d(c);
    const px = g2d(img).getImageData(0, 0, 1, 1).data;
    g.fillStyle = `rgb(${px[0]},${px[1]},${px[2]})`; g.fillRect(0, 0, c.width, c.height);
    g.translate(c.width / 2, c.height / 2); g.rotate(t); g.drawImage(img, -img.width / 2, -img.height / 2);
    return c;
  };
  /** 外框跟著影像一起轉 deg 度 */
  const turnBoxes = (boxes, from, to, deg) => {
    const t = deg * Math.PI / 180, c = Math.cos(t), s = Math.sin(t);
    return boxes.map(b => {
      const x = b.cx - from.width / 2, y = b.cy - from.height / 2;
      let { w, h } = b, angle = b.angle + t;
      while (angle > Math.PI / 4) { angle -= Math.PI / 2; [w, h] = [h, w]; }
      while (angle <= -Math.PI / 4) { angle += Math.PI / 2; [w, h] = [h, w]; }
      return { ...b, cx: x * c - y * s + to.width / 2, cy: x * s + y * c + to.height / 2, w, h, angle };
    });
  };
  const bounds = boxes => {
    const p = boxes.flatMap(corners), xs = p.map(q => q[0]), ys = p.map(q => q[1]);
    return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
  };

  /**
   * 辨識整張照片:先找出所有文字行,由文字行決定方向、傾斜與名片範圍(不依賴背景顏色,陰影或雜亂桌面也可靠),
   * 裁出名片後以較高解析度再偵測一次並逐行辨識。
   * 回傳 {lines:[{text, conf, cx, cy, w, h, angle, quad}], rotate, canvas, width, height}(座標為裁切轉正後的圖)
   */
  async function recognize(src, { onProgress, side = 1280, dict = root.PaddleDict, autoCrop = true } = {}) {
    const m = await load(onProgress);
    onProgress && onProgress('detect', 0.03);
    let img = src, rotate = 0, boxes = await detect(m, img, side);
    if (!boxes.length) boxes = await detect(m, img, 1920);
    if (!boxes.length) return { lines: [], rotate: 0, canvas: src, width: src.width, height: src.height };
    const turn = deg => { const c = turnCanvas(img, deg); boxes = turnBoxes(boxes, img, c, deg); img = c; rotate += deg; };
    const area = f => boxes.reduce((s, b) => s + (f(b) ? Math.max(b.w, b.h) : 0), 0);
    if (area(b => b.h > b.w * 1.5) > area(b => b.w > b.h * 1.5)) turn(90);
    // 正放還是倒放:挑最長的幾行各讀一次
    let up = 0, down = 0;
    for (const b of boxes.filter(b => b.w > b.h * 2).sort((a, b) => b.w - a.w).slice(0, 4)) {
      up += (await readLine(m, dict, cropLine(img, b))).conf; down += (await readLine(m, dict, cropLine(img, b, 180))).conf;
      if (Math.abs(up - down) > 0.4) break;
    }
    if (down > up) turn(180);
    // 以長文字行的傾斜(長度加權中位數)拉正
    const long = boxes.filter(b => b.w > b.h * 2.5).sort((a, b) => a.angle - b.angle);
    let half = long.reduce((s, b) => s + b.w, 0) / 2, tilt = 0;
    for (const b of long) { half -= b.w; if (half <= 0) { tilt = b.angle * 180 / Math.PI; break; } }
    let changed = false;
    if (Math.abs(tilt) > 0.6) { turn(-tilt); changed = true; }
    if (autoCrop) {
      let [x0, y0, x1, y1] = bounds(boxes);
      const tb = [x0, y0, x1, y1], mx = (x1 - x0) * 0.07, my = Math.max((y1 - y0) * 0.09, mx * 0.6);
      x0 -= mx; y0 -= my; x1 += mx; y1 += my;
      // 背景分得出來時,用名片的實際外框(要包住所有文字)
      if (root.CardImaging) {
        const k = Math.min(1, 480 / Math.max(img.width, img.height)), sm = mk(img.width * k, img.height * k), g = g2d(sm);
        g.drawImage(img, 0, 0, sm.width, sm.height);
        const c = root.CardImaging.detectCard(g.getImageData(0, 0, sm.width, sm.height).data, sm.width, sm.height), q = c.box && [c.box.x / k, c.box.y / k, (c.box.x + c.box.w) / k, (c.box.y + c.box.h) / k], e = 6 / k;
        if (c.found && Math.abs(c.angle) < 6 && q[0] < tb[0] + e && q[1] < tb[1] + e && q[2] > tb[2] - e && q[3] > tb[3] - e) [x0, y0, x1, y1] = q;
      }
      x0 = Math.max(0, x0); y0 = Math.max(0, y0); x1 = Math.min(img.width, x1); y1 = Math.min(img.height, y1);
      if ((x1 - x0) * (y1 - y0) < img.width * img.height * 0.9) {
        const c = mk(x1 - x0, y1 - y0); g2d(c).drawImage(img, x0, y0, x1 - x0, y1 - y0, 0, 0, c.width, c.height);
        img = c; changed = true;
      }
    }
    if (changed) { const again = await detect(m, img, side); if (again.length) boxes = again; }
    const lines = [];
    for (let i = 0; i < boxes.length; i++) {
      onProgress && onProgress('read', 0.2 + 0.8 * i / boxes.length);
      if (i % 2 === 0) await breathe();
      const b = boxes[i], r = await readLine(m, dict, cropLine(img, b)), text = r.text.replace(/　/g, ' ').trim();
      if (!text || r.conf < 0.5) continue;
      lines.push({ ...b, text, conf: r.conf, low: Math.min(...r.chars.filter((_, j) => [...r.text][j] !== ' ')) });
    }
    const rows = groupRows(lines).map(l => ({ ...l, quad: corners(l) }));
    if (root.CardHant && root.CardHant.isTraditional(rows.map(r => r.text).join(''))) rows.forEach(r => { r.text = root.CardHant.toTrad(r.text); });
    return { lines: rows, rotate, canvas: img, width: img.width, height: img.height };
  }

  const cached = async () => { try { const c = await caches.open(CACHE); return !!(await c.match(ASSETS.rec.url)); } catch (e) { return false; } };

  const api = { load, recognize, cached, minAreaRect, boxesFromMap, decodeCtc, groupRows, ASSETS };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.CardPaddle = api;
})(typeof self !== 'undefined' ? self : this);
