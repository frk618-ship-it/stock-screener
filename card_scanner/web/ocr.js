/* 影像前處理與 OCR 引擎:
 *  - 前處理(prepare):自動找出名片、裁掉背景、拉正傾斜;辨識前放大、去陰影、深底白字反相,並以試辨識判斷 0/90/180/270 度方向。
 *  - tesseract:Tesseract.js 在瀏覽器內辨識,免金鑰;第一次使用會下載語言檔(約 20 MB,之後快取)。
 *  - minicpm:OpenBMB 的 MiniCPM-OCR 1.0(1.3B)跑在自己的伺服器(llama.cpp / Ollama / vLLM),經 OpenAI 相容 API 呼叫。
 *  - claude:Claude 視覺模型直接讀名片並回傳結構化欄位,準確度高,需自己的 Anthropic API 金鑰(只存在這台裝置)。 */
(function (root) {
  'use strict';
  const TESSERACT_URL = 'https://cdn.jsdelivr.net/npm/tesseract.js@7.0.0/dist/tesseract.min.js';
  const ANTHROPIC_SDK_URL = 'https://cdn.jsdelivr.net/npm/@anthropic-ai/sdk@0.135.0/+esm';
  const FALLBACK_MODELS = ['claude-opus-5-5', 'claude-sonnet-5-5', 'claude-fable-5-1'];

  /* ---------- 影像 ---------- */
  const IM = () => root.CardImaging;
  const MAX_WORK = 3200; // 處理用的最大邊長(記憶體與速度的折衷)

  async function loadBitmap(file) {
    if (root.createImageBitmap) {
      try { return await createImageBitmap(file, { imageOrientation: 'from-image' }); } catch (e) { /* 舊瀏覽器退回 <img> */ }
    }
    const url = URL.createObjectURL(file);
    try {
      const img = new Image();
      img.src = url;
      await img.decode();
      return img;
    } finally { URL.revokeObjectURL(url); }
  }

  function canvas(w, h) {
    const c = document.createElement('canvas');
    c.width = Math.max(1, Math.round(w)); c.height = Math.max(1, Math.round(h));
    return c;
  }
  function ctx(c) {
    const g = c.getContext('2d', { willReadFrequently: true });
    g.imageSmoothingEnabled = true; g.imageSmoothingQuality = 'high';
    return g;
  }

  /** 縮放到長邊 maxSide(不放大) */
  function fit(src, maxSide) {
    const k = Math.min(1, maxSide / Math.max(src.width, src.height));
    const c = canvas(src.width * k, src.height * k);
    ctx(c).drawImage(src, 0, 0, c.width, c.height);
    return c;
  }

  /** 旋轉任意角度(度),畫布擴大到能容納整張圖,空白處補 fill 色 */
  function rotateAny(src, deg, fill) {
    const t = deg * Math.PI / 180, s = Math.abs(Math.sin(t)), co = Math.abs(Math.cos(t));
    const c = canvas(src.width * co + src.height * s, src.width * s + src.height * co);
    const g = ctx(c);
    if (fill) { g.fillStyle = fill; g.fillRect(0, 0, c.width, c.height); }
    g.translate(c.width / 2, c.height / 2); g.rotate(t); g.drawImage(src, -src.width / 2, -src.height / 2);
    return c;
  }
  /** 0/90/180/270 度旋轉 + 縮放 */
  function orient(src, rot, scale = 1) {
    const sw = src.width * scale, sh = src.height * scale, swap = rot === 90 || rot === 270;
    const c = canvas(swap ? sh : sw, swap ? sw : sh);
    const g = ctx(c);
    g.translate(c.width / 2, c.height / 2); g.rotate(rot * Math.PI / 180); g.drawImage(src, -sw / 2, -sh / 2, sw, sh);
    return c;
  }
  function crop(src, x, y, w, h) {
    x = Math.max(0, Math.round(x)); y = Math.max(0, Math.round(y));
    w = Math.min(src.width - x, Math.round(w)); h = Math.min(src.height - y, Math.round(h));
    const c = canvas(w, h);
    ctx(c).drawImage(src, x, y, w, h, 0, 0, w, h);
    return c;
  }
  function analyze(src, side = 480) {
    const sm = fit(src, side);
    const d = ctx(sm).getImageData(0, 0, sm.width, sm.height).data;
    return { sm, k: src.width / sm.width, card: IM().detectCard(d, sm.width, sm.height) };
  }
  function grayOf(c) {
    const d = ctx(c).getImageData(0, 0, c.width, c.height).data;
    return IM().toGray(d, c.width * c.height);
  }
  function putGray(c, gray) {
    const g = ctx(c), im = g.createImageData(c.width, c.height), d = im.data;
    for (let i = 0, j = 0; j < gray.length; i += 4, j++) { d[i] = d[i + 1] = d[i + 2] = gray[j]; d[i + 3] = 255; }
    g.putImageData(im, 0, 0);
    return c;
  }
  const toBlob = (c, type, q) => new Promise(r => c.toBlob(r, type, q));

  /**
   * 讀入照片並找出名片:自動裁掉桌面背景、拉正傾斜。
   * 回傳 {canvas: 裁切後的彩色名片, image: 存檔用 JPEG, info}。
   * 方向(0/90/180/270)由 OCR 判斷後再更新 image。
   */
  async function prepare(file, { autoCrop = true } = {}) {
    const bmp = await loadBitmap(file), full = fit(bmp, 2600);
    if (bmp.close) bmp.close();
    return { canvas: full, image: await toBlob(fit(full, 1600), 'image/jpeg', 0.88), rotate: 0, autoCrop, straight: false, info: {} };
  }

  /** PaddleOCR 以外的引擎用:依背景色找名片外框、裁切、拉正(PaddleOCR 由文字位置自行處理) */
  async function straighten(prep) {
    if (prep.straight) return prep;
    const autoCrop = prep.autoCrop;
    let work = prep.canvas;
    const info = { cropped: false, skew: 0 };
    if (autoCrop) {
      const a = analyze(work);
      if (a.card.found) {
        let fill = null;
        if (Math.abs(a.card.angle) >= 0.4) {
          const px = ctx(work).getImageData(0, 0, 1, 1).data; // 補邊用背景色,避免黑邊被當成名片
          fill = `rgb(${px[0]},${px[1]},${px[2]})`;
          work = rotateAny(work, -a.card.angle, fill);
          info.skew = -a.card.angle;
        }
        const b = a.card.found && Math.abs(a.card.angle) < 0.4 ? a : analyze(work);
        if (b.card.found) {
          const { x, y, w, h } = b.card.box, k = b.k, inset = Math.min(w, h) * 0.012;
          work = crop(work, (x + inset) * k, (y + inset) * k, (w - 2 * inset) * k, (h - 2 * inset) * k);
          info.cropped = true;
        }
      }
    }
    // 文字列投影微調剩下的傾斜(沒找到名片外框時可修正較大角度)
    const probe = fit(work, 900);
    const pg = IM().normalizeLighting(grayOf(probe), probe.width, probe.height);
    const skew = IM().textSkew(pg, probe.width, probe.height, info.cropped ? 3 : 10);
    if (Math.abs(skew) >= 0.4) {
      const rotated = rotateAny(work, skew, '#ffffff');
      // 旋轉後四角會多出白邊:裁回原本的內容範圍
      const t = Math.abs(skew) * Math.PI / 180, dx = work.height * Math.sin(t), dy = work.width * Math.sin(t);
      work = crop(rotated, dx * 0.5, dy * 0.5, rotated.width - dx, rotated.height - dy);
      info.skew += skew;
    }
    const image = await toBlob(fit(work, 1600), 'image/jpeg', 0.88);
    return Object.assign(prep, { canvas: work, image, info, straight: true });
  }

  /** OCR 用影像:放大到文字夠大、去陰影、深底白字反相 */
  function ocrCanvas(src, rot, targetW) {
    const w = rot === 90 || rot === 270 ? src.height : src.width;
    const scale = targetW ? Math.min(3, targetW / w) : IM().upscaleFactor(w);
    const c = orient(src, rot, scale);
    return putGray(c, IM().normalizeLighting(grayOf(c), c.width, c.height));
  }

  /* ---------- Tesseract ---------- */
  let tessWorker = null, tessLangs = '';
  function loadScript(src) {
    return new Promise((resolve, reject) => {
      if ([...document.scripts].some(s => s.src === src)) return resolve();
      const s = document.createElement('script');
      s.src = src; s.async = true; s.crossOrigin = 'anonymous';
      s.onload = resolve;
      s.onerror = () => reject(new Error('無法載入 OCR 引擎(需要網路連線下載一次)'));
      document.head.appendChild(s);
    });
  }

  async function getWorker(langs, onProgress) {
    await loadScript(TESSERACT_URL);
    if (!tessWorker || tessLangs !== langs) {
      if (tessWorker) await tessWorker.terminate();
      tessWorker = await root.Tesseract.createWorker(langs.split('+'), 1, {
        logger: m => onProgress.fn && onProgress.fn(m.status, m.progress),
      });
      tessLangs = langs;
    }
    return tessWorker;
  }
  const progressHolder = { fn: null };

  // 可信度 × 有效字數:倒置或側躺的文字會辨識成少量、低可信度的亂碼
  function orientationScore(data) {
    const chars = (String(data.text || '').match(/[㐀-鿿A-Za-z0-9@]/g) || []).length;
    return (data.confidence || 0) * Math.min(1, chars / 30);
  }

  async function tesseract(prep, { langs = 'chi_tra', onProgress } = {}) {
    await straighten(prep);
    progressHolder.fn = onProgress;
    const worker = await getWorker(langs, progressHolder);
    // PSM 11(稀疏文字):名片常是左右分欄、大小字混排,逐塊找字比預設的單一區塊(PSM 6)準
    await worker.setParameters({ preserve_interword_spaces: '1', tessedit_pageseg_mode: '11', user_defined_dpi: '300' });
    const src = prep.canvas;
    // 1) 判斷方向:在縮小的影像上試各方向,分數夠高就提前結束
    const portrait = src.height > src.width * 1.15;
    const order = portrait ? [90, 270, 0, 180] : [0, 180, 90, 270];
    let best = { rot: 0, score: -1, data: null };
    for (const rot of order) {
      onProgress && onProgress('判斷名片方向', null);
      const { data } = await worker.recognize(ocrCanvas(src, rot, 1000));
      const score = orientationScore(data);
      if (score > best.score) best = { rot, score, data };
      if (score >= 72) break;
    }
    // 2) 正式辨識(較大的尺寸);和方向判斷時的小尺寸結果互補:
    //    可信度高的為主,另一份補上主結果缺少的欄位
    onProgress && onProgress('辨識文字', null);
    const runs = [best.data, (await worker.recognize(ocrCanvas(src, best.rot))).data];
    // 3) 兩份都偏低時,再用自動版面分析(PSM 3)跑一次
    if (Math.max(runs[0].confidence, runs[1].confidence) < 70) {
      await worker.setParameters({ tessedit_pageseg_mode: '3' });
      runs.push((await worker.recognize(ocrCanvas(src, best.rot))).data);
    }
    runs.sort((a, b) => b.confidence - a.confidence);
    const parsed = root.CardParser.parseCardText(runs[0].text || '');
    for (const r of runs.slice(1)) {
      for (const [k, v] of Object.entries(root.CardParser.parseCardText(r.text || '').fields)) if (!parsed.fields[k]) parsed.fields[k] = v;
    }
    const text = runs[0].text || '', confidence = runs[0].confidence;
    if (best.rot) {
      prep.rotate = best.rot;
      prep.canvas = orient(src, best.rot);
      prep.image = await toBlob(fit(prep.canvas, 1600), 'image/jpeg', 0.88);
    }
    return { text, fields: parsed.fields, unmatched: parsed.unmatched, confidence, rotate: best.rot };
  }

  /* ---------- Claude ---------- */
  const CLAUDE_FIELDS = ['name', 'nameEn', 'company', 'companyEn', 'department', 'title', 'mobile', 'tel', 'fax',
    'email', 'website', 'address', 'taxId', 'lineId', 'other', 'rawText'];
  const SCHEMA = {
    type: 'object',
    properties: Object.fromEntries(CLAUDE_FIELDS.map(k => [k, { type: 'string' }])),
    required: CLAUDE_FIELDS,
    additionalProperties: false,
  };
  const PROMPT = `這是一張名片的照片(可能是中文、英文或日文,也可能正反面都在同一張圖)。請讀出名片上的所有資訊,填入 JSON 欄位:
- name:姓名(中文名優先;只有外文名就填外文名)。名片上的姓名通常沒有「姓名」之類的標籤,而是直接列出、字通常最大;不要把公司名、職稱、部門、地名或「敬上」之類的字當成姓名。nameEn:英文/外文姓名(和 name 不同時才填)。
- company:公司全名(中文優先)。companyEn:公司英文名。department:部門。title:職稱(多個用「 / 」分隔)。
- mobile:手機;tel:市話/公司電話(含分機寫成「 #123」);fax:傳真。多個號碼用「 / 」分隔,保留原本的區碼與 + 國碼格式。標示為電話類的項目(手機、Mobile、M、行動、電話、Tel、T、O、Office、直撥、☎、傳真、Fax、F 等)後面的內容一定是電話號碼,請依標籤放進對應欄位;電話欄位只能填號碼(數字、+、-、括號、分機),不要放其他文字。
- email、website、address(完整地址,中文地址優先)、taxId(統一編號)、lineId。
- other:名片上其他有用但不屬於上述欄位的資訊(例如服務項目、其他社群帳號),沒有就空字串。
- rawText:名片上所有文字,依原本排列逐行抄寫。
看不清楚或名片上沒有的欄位填空字串,不要猜測或補造。`;

  async function claude(prep, { apiKey, model = 'claude-opus-5-5', onProgress } = {}) {
    await straighten(prep);
    if (!apiKey) throw new Error('請先在「設定」輸入 Anthropic API 金鑰');
    onProgress && onProgress('載入 Claude SDK', 0.1);
    let mod;
    try { mod = await import(ANTHROPIC_SDK_URL); } catch (e) { throw new Error('無法載入 Claude SDK(需要網路連線)'); }
    const Anthropic = mod.default || mod.Anthropic;
    const client = new Anthropic({ apiKey, dangerouslyAllowBrowser: true, maxRetries: 2 });
    const data = await blobToBase64(prep.image);
    onProgress && onProgress('Claude 辨識中', 0.4);
    const params = {
      model,
      max_tokens: 8000,
      output_config: { effort: 'low', format: { type: 'json_schema', schema: SCHEMA } },
      messages: [{
        role: 'user',
        content: [
          { type: 'image', source: { type: 'base64', media_type: 'image/jpeg', data } },
          { type: 'text', text: PROMPT },
        ],
      }],
    };
    if (FALLBACK_MODELS.includes(model)) { // 模型婉拒時由伺服器改用備援模型重跑
      params.betas = ['server-side-fallback-2026-07-01'];
      params.fallbacks = 'default';
    }
    let msg;
    try {
      msg = await client.beta.messages.create(params);
    } catch (e) {
      if (e instanceof Anthropic.AuthenticationError) throw new Error('API 金鑰無效,請到「設定」確認');
      if (e instanceof Anthropic.PermissionDeniedError) throw new Error('這把金鑰沒有使用此模型的權限');
      if (e instanceof Anthropic.RateLimitError) throw new Error('呼叫太頻繁或額度不足,請稍後再試');
      if (e instanceof Anthropic.BadRequestError) throw new Error('請求被拒:' + (e.message || '格式錯誤'));
      if (e instanceof Anthropic.APIConnectionError) throw new Error('連不上 Claude API,請檢查網路');
      throw e;
    }
    if (msg.stop_reason === 'refusal') throw new Error('Claude 無法處理這張圖片,請改用本機 OCR');
    if (msg.stop_reason === 'max_tokens') throw new Error('回應被截斷,請再試一次');
    const block = msg.content.find(b => b.type === 'text');
    if (!block) throw new Error('Claude 沒有回傳內容');
    const out = JSON.parse(block.text);
    const fields = {};
    for (const k of CLAUDE_FIELDS) if (k !== 'rawText' && k !== 'other' && out[k]) fields[k] = String(out[k]).trim();
    onProgress && onProgress('完成', 1);
    return { text: out.rawText || '', fields: root.CardParser.splitExt(fields), unmatched: out.other ? [out.other] : [], model: msg.model };
  }

  /* ---------- PaddleOCR(預設引擎) ---------- */
  async function paddle(prep, { onProgress } = {}) {
    const r = await root.CardPaddle.recognize(prep.canvas, { onProgress, autoCrop: prep.autoCrop });
    if (!r.lines.length) throw new Error('照片裡找不到文字,請靠近名片、對準焦距再拍一次');
    prep.rotate = r.rotate; prep.straight = true;
    // 字太小或整體沒把握:提醒重拍
    const hs = r.lines.map(l => l.h).sort((a, b) => a - b), n = r.lines.reduce((s, l) => s + l.text.length, 0), avg = r.lines.reduce((s, l) => s + l.conf * l.text.length, 0) / n;
    const poor = hs[hs.length >> 1] < 22 || avg < 0.86;
    prep.canvas = r.canvas;
    prep.image = await toBlob(fit(r.canvas, 1600), 'image/jpeg', 0.88);
    const text = r.lines.map(l => l.text).join("\n");
    const parsed = root.CardParser.parseCardText(r.lines);
    return { text, fields: parsed.fields, unmatched: parsed.unmatched, lines: r.lines.map(l => ({ text: l.text, conf: l.conf, low: l.low, h: l.h, quad: l.quad })), size: [r.width, r.height], rotate: r.rotate, engine: 'paddle', poor };
  }

  /* ---------- MiniCPM-OCR(自架伺服器,OpenAI 相容 API) ----------
   * OpenBMB 的 1.3B OCR 模型,用 llama.cpp(llama-server,可純 CPU)、Ollama 或 vLLM 在自己的電腦 / 伺服器上執行,
   * 這裡透過 /v1/chat/completions 呼叫。兩種模式:
   *  - text:用官方的「Text Recognition:」提示逐字辨識,再交給 parser.js 判斷欄位(預設)
   *  - kie :用官方的關鍵資訊擷取格式,直接要模型回傳名片欄位 JSON(沒有的欄位填 ###) */
  const KIE_FIELDS = { name: '姓名', nameEn: '英文姓名', company: '公司', companyEn: '公司英文名', department: '部門', title: '職稱',
    mobile: '手機', tel: '電話', fax: '傳真', email: 'Email', website: '網址', address: '地址', taxId: '統一編號', lineId: 'LINE ID' };
  const MINICPM_TEXT_PROMPT = 'Text Recognition:';
  function kiePrompt() {
    const keys = Object.values(KIE_FIELDS).map(k => `"${k}"`).join(', ');
    return `Extract ${keys}. 這是一張名片。請以 JSON 物件回傳以上欄位,欄位名稱照抄;多個電話或 Email 用「 / 」分隔;圖片中沒有的欄位填 "###"。`
      + '姓名通常沒有標籤、直接列出(字通常最大),不要把公司、職稱、地名當姓名。標示為手機/Mobile/M、電話/Tel/T、傳真/Fax/F 的內容一定是電話號碼,依標籤填入「手機」「電話」「傳真」,這些欄位只能填號碼。';
  }
  /** 伺服器網址 → chat completions 端點:接受 http://host:18499、…/v1、…/v1/chat/completions,或同源代理路徑 /minicpm */
  function minicpmEndpoint(base) {
    let u = String(base || '').trim().replace(/\/+$/, '');
    if (!u) throw new Error('請先在「設定」輸入 MiniCPM-OCR 伺服器網址');
    if (/\/chat\/completions$/.test(u)) return u;
    if (!/\/v1$/.test(u)) u += '/v1';
    return u + '/chat/completions';
  }
  function stripThinking(t) {
    return String(t || '').replace(/<think>[\s\S]*?<\/think>/g, '').replace(/^```[a-z]*\s*|\s*```$/gi, '').trim();
  }
  function parseKie(text) {
    const t = stripThinking(text);
    const m = t.match(/\{[\s\S]*\}/);
    if (!m) throw new Error('模型沒有回傳 JSON');
    const obj = JSON.parse(m[0]);
    const fields = {};
    for (const [k, label] of Object.entries(KIE_FIELDS)) {
      const v = obj[label] != null ? obj[label] : obj[k];
      const s = Array.isArray(v) ? v.join(' / ') : String(v == null ? '' : v).trim();
      if (s && s !== '###' && !/^(無|none|null|n\/a)$/i.test(s)) fields[k] = s;
    }
    return fields;
  }

  // 主要欄位抓到幾個:用來判斷方向對不對
  const keyFieldCount = f => ['name', 'company', 'mobile', 'tel', 'email', 'title', 'address'].filter(k => f[k]).length;

  /** MiniCPM-OCR 不判斷照片方向:結果太少(主要欄位 < 2)時,依序試 180°/90°/270°,保留欄位最多的結果 */
  async function minicpm(prep, opts = {}) {
    await straighten(prep);
    let best = await minicpmOnce(prep.image, opts), bestRot = 0;
    if (keyFieldCount(best.fields) < 2 && prep.canvas) {
      const portrait = prep.canvas.height > prep.canvas.width * 1.15;
      for (const rot of portrait ? [90, 270, 180] : [180, 90, 270]) {
        opts.onProgress && opts.onProgress(`方向不對?改試 ${rot}°`, null);
        const img = await toBlob(fit(orient(prep.canvas, rot), 1600), 'image/jpeg', 0.88);
        const r = await minicpmOnce(img, opts).catch(() => null);
        if (r && keyFieldCount(r.fields) > keyFieldCount(best.fields)) { best = r; bestRot = rot; }
        if (keyFieldCount(best.fields) >= 3) break;
      }
      if (bestRot) {
        prep.rotate = bestRot; prep.canvas = orient(prep.canvas, bestRot);
        prep.image = await toBlob(fit(prep.canvas, 1600), 'image/jpeg', 0.88);
      }
    }
    return { ...best, rotate: bestRot };
  }

  async function minicpmOnce(image, { serverUrl, model = 'minicpm-ocr', apiKey = '', mode = 'text', timeoutMs = 180000, onProgress } = {}) {
    const url = minicpmEndpoint(serverUrl);
    const data = await blobToBase64(image);
    const body = {
      model: model || 'minicpm-ocr',
      messages: [{ role: 'user', content: [
        { type: 'image_url', image_url: { url: 'data:image/jpeg;base64,' + data } },
        { type: 'text', text: mode === 'kie' ? kiePrompt() : MINICPM_TEXT_PROMPT },
      ] }],
      // 官方範例的取樣設定(近似貪婪解碼);thinking 關閉
      temperature: 0.01, top_p: 0.001, top_k: 1, max_tokens: 2048, stream: false,
      chat_template_kwargs: { enable_thinking: false },
    };
    const headers = { 'Content-Type': 'application/json' };
    if (apiKey) headers.Authorization = 'Bearer ' + apiKey;
    onProgress && onProgress('MiniCPM-OCR 辨識中', null);
    const ctrl = new AbortController(), timer = setTimeout(() => ctrl.abort(), timeoutMs);
    let res;
    try {
      res = await fetch(url, { method: 'POST', headers, body: JSON.stringify(body), signal: ctrl.signal });
    } catch (e) {
      throw new Error(e.name === 'AbortError' ? 'MiniCPM-OCR 逾時(電腦太慢可改用 GPU 或較小的量化模型)'
        : '連不上 MiniCPM-OCR 伺服器:請確認已啟動、網址正確,且伺服器允許此網頁跨來源連線(或改用 card_scanner serve 的代理)');
    } finally { clearTimeout(timer); }
    if (res.status === 401 || res.status === 403) throw new Error('MiniCPM-OCR 伺服器拒絕存取:請確認 API 金鑰');
    if (res.status === 404) throw new Error('找不到模型或端點:請確認模型名稱(預設 minicpm-ocr)與網址');
    if (!res.ok) throw new Error(`MiniCPM-OCR 伺服器錯誤 ${res.status}:` + (await res.text().catch(() => '')).slice(0, 200));
    const json = await res.json();
    const choice = json.choices && json.choices[0];
    const content = choice && choice.message && choice.message.content;
    const raw = Array.isArray(content) ? content.map(c => c.text || '').join('') : content;
    if (!raw) throw new Error('MiniCPM-OCR 沒有回傳內容');
    const truncated = choice.finish_reason === 'length';
    onProgress && onProgress('完成', 1);
    if (mode === 'kie') {
      const fields = root.CardParser.splitExt(parseKie(raw));
      return { text: Object.entries(fields).map(([k, v]) => `${KIE_FIELDS[k]}:${v}`).join('\n'), fields, unmatched: [], truncated, engine: 'minicpm' };
    }
    const text = stripThinking(raw);
    const parsed = root.CardParser.parseCardText(text);
    return { text, fields: parsed.fields, unmatched: parsed.unmatched, truncated, engine: 'minicpm' };
  }

  /** 測試連線:GET /v1/models,回傳模型清單 */
  async function minicpmPing({ serverUrl, apiKey = '' } = {}) {
    const url = minicpmEndpoint(serverUrl).replace(/\/chat\/completions$/, '/models');
    const res = await fetch(url, { headers: apiKey ? { Authorization: 'Bearer ' + apiKey } : {} });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const j = await res.json().catch(() => ({}));
    return (j.data || j.models || []).map(m => m.id || m.name).filter(Boolean);
  }

  function blobToBase64(blob) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => resolve(String(r.result).split(',')[1]);
      r.onerror = () => reject(r.error);
      r.readAsDataURL(blob);
    });
  }

  root.CardOCR = { prepare, paddle, tesseract, claude, minicpm, minicpmPing, minicpmEndpoint, parseKie, blobToBase64, CLAUDE_FIELDS, ocrCanvas };
})(typeof self !== 'undefined' ? self : this);
