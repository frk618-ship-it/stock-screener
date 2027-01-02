/* 名片庫主程式:清單與快速索引、掃描流程、編輯、重複偵測、匯入匯出、設定。 */
(function () {
  'use strict';
  const { CardIndex, groupCards, highlight, escapeHtml, parseQuery } = self.CardSearch;
  const Store = self.CardStore, OCR = self.CardOCR, Camera = self.CardCamera, Review = self.CardReview, { splitExt, joinExt } = self.CardParser;
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = escapeHtml;

  const FIELD_LABELS = {
    name: '姓名', nameEn: '英文姓名', company: '公司', companyEn: '公司英文名', department: '部門', title: '職稱',
    mobile: '手機', tel: '電話', ext: '分機', fax: '傳真', email: 'Email', website: '網站', address: '地址', taxId: '統一編號', lineId: 'LINE ID',
    tags: '標籤', notes: '備註',
  };
  const EDIT_FIELDS = Object.keys(FIELD_LABELS);
  const MULTI = ['mobile', 'tel', 'fax', 'email'];

  /* ---------- 設定 ---------- */
  const SETTINGS_KEY = 'card-scanner-settings';
  const settings = Object.assign({ engine: 'paddle', langs: 'chi_tra', apiKey: '', model: 'claude-opus-5-5', mode: 'name', layout: 'auto', autoCrop: true, mcServer: '', mcModel: 'minicpm-ocr', mcKey: '', mcMode: 'text' }, (() => {
    try { return JSON.parse(localStorage.getItem(SETTINGS_KEY) || '{}'); } catch (e) { return {}; }
  })());
  const saveSettings = () => { try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings)); } catch (e) { /* 私密瀏覽 */ } };

  if (!settings.v2) { if (settings.engine === 'tesseract') settings.engine = 'paddle'; settings.v2 = true; saveSettings(); } // 舊版預設的 Tesseract 換成新引擎

  /* ---------- 狀態 ---------- */
  let cards = [], index = new CardIndex([]), results = [], sel = -1;
  const filters = { tags: new Set(), review: false, fav: false };
  const thumbs = new Map(); // id → objectURL

  /* ---------- 小工具 ---------- */
  /** 底部訊息;action = {label, fn} 時附一顆按鈕(例如「復原」) */
  function toast(msg, ms = 2600, action) {
    const t = $('#toast');
    // 開著全螢幕對話框時,訊息要放進最上層才看得到
    ($$('dialog[open]').filter(d => d.matches(':modal')).pop() || document.body).appendChild(t);
    t.textContent = msg; t.classList.add('on');
    if (action) { const b = document.createElement('button'); b.type = 'button'; b.textContent = action.label; b.onclick = () => { t.classList.remove('on'); action.fn(); }; t.appendChild(b); }
    clearTimeout(toast.t); toast.t = setTimeout(() => t.classList.remove('on'), ms);
  }
  /** 詢問視窗:buttons = [[值, 文字, 樣式]];回傳選到的值,關閉則為 null */
  function ask(title, body, buttons) {
    return new Promise(res => {
      const d = $('#dlg-ask'); let val = null;
      $('#ask-title').textContent = title; $('#ask-body').innerHTML = body || '';
      $('#ask-btns').replaceChildren(...buttons.map(([v, label, cls]) => { const b = document.createElement('button'); b.type = 'button'; b.className = 'btn ' + (cls || ''); b.textContent = label; b.onclick = () => { val = v; d.close(); }; return b; }));
      d.onclose = () => res(val);
      d.onclick = e => { if (e.target === d) d.close(); };
      d.showModal();
    });
  }
  const Native = self.CardAndroid || null; // Android App 提供的功能(android/ 的 MainActivity.Bridge)
  async function nativeSave(blob, name) {
    if (!Native.saveBegin(name, (blob.type || 'application/octet-stream').split(';')[0])) { toast('無法存檔'); return; }
    for (let i = 0; i < blob.size; i += 768 * 1024) if (!Native.saveChunk(await OCR.blobToBase64(blob.slice(i, i + 768 * 1024)))) { toast('無法存檔,空間可能不足'); return; }
    Native.saveEnd(); // 接著由系統詢問要存在哪裡,結果回到 CardApp.saved
  }
  function download(content, name, type) {
    const blob = content instanceof Blob ? content : new Blob([content], { type });
    if (Native) { nativeSave(blob, name); return; }
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob); a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  }
  const today = () => new Date().toISOString().slice(0, 10);
  const digits = s => String(s || '').replace(/\D/g, '');
  const splitMulti = s => String(s || '').split(/\s*\/\s*/).map(x => x.trim()).filter(Boolean);
  const splitTags = s => [...new Set(String(s || '').split(/[,，、;；]/).map(x => x.trim().replace(/^#/, '')).filter(Boolean))];
  /** 市話(含分機)清單;分機屬於第一支電話。show = 顯示用「分機 215」,dial = 撥號用(逗號 = 接通後暫停再按分機) */
  const telList = c => splitMulti(joinExt(c).tel).map(p => ({ raw: p, show: p.replace(/\s*#\s*/, ' 分機 '), dial: p.replace(/\s*#\s*/, ',') }));
  const initial = c => ((c.name || c.company || '?').trim().charAt(0) || '?').toUpperCase();

  /* ---------- 版面:電腦版(清單 + 右側編輯窗格)/ 手機版(單欄、全螢幕編輯、底部掃描鈕) ---------- */
  const wideMq = matchMedia('(min-width: 900px)');
  const isDesktop = () => document.documentElement.classList.contains('lay-desktop');
  function applyLayout() {
    const desk = settings.layout === 'desktop' || (settings.layout !== 'mobile' && wideMq.matches);
    const root = document.documentElement;
    if (root.classList.contains('lay-desktop') === desk && root.classList.contains('lay-mobile') === !desk) return;
    root.classList.toggle('lay-desktop', desk); root.classList.toggle('lay-mobile', !desk);
    const dlg = $('#dlg-edit'), wasOpen = dlg.open;
    if (wasOpen) { ed.switching = true; dlg.close(); ed.switching = false; }
    (desk ? $('#pane') : document.body).appendChild(dlg);
    if (wasOpen) showEditor();
    setHdr();
    renderRail(railGroups());
  }
  function setHdr() { document.documentElement.style.setProperty('--hdr', $('#top').offsetHeight + 'px'); }

  /* ---------- 資料載入 ---------- */
  async function refresh() {
    try { cards = (await Store.allCards()).map(splitExt); } // 舊名片的「#215」在這裡拆成分機欄位
    catch (e) { cards = []; toast('無法開啟資料庫:' + e.message, 6000); }
    index = new CardIndex(cards);
    updateDatalists();
    render();
  }

  function updateDatalists() {
    const companies = [...new Set(cards.map(c => c.company).filter(Boolean))].sort();
    $('#dl-company').innerHTML = companies.map(c => `<option value="${esc(c)}">`).join('');
    $('#dl-tags').innerHTML = allTags().map(([t]) => `<option value="${esc(t)}">`).join('');
  }
  function allTags() {
    const m = new Map();
    for (const c of cards) for (const t of c.tags || []) m.set(t, (m.get(t) || 0) + 1);
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }

  /* ---------- 清單 ---------- */
  function filtered(list) {
    return list.filter(c => (!filters.review || c.needsReview) && (!filters.fav || c.favorite) &&
      [...filters.tags].every(t => (c.tags || []).includes(t)));
  }

  function renderChips() {
    const review = cards.filter(c => c.needsReview).length;
    const fav = cards.filter(c => c.favorite).length;
    const tags = allTags().slice(0, 12);
    for (const t of filters.tags) if (!tags.some(([x]) => x === t)) tags.push([t, 0]);
    $('#chips').innerHTML =
      (review ? `<button type="button" class="chip warn" data-chip="review" aria-pressed="${filters.review}">待確認 ${review}</button>` : '') +
      (fav ? `<button type="button" class="chip" data-chip="fav" aria-pressed="${filters.fav}">★ 星號 ${fav}</button>` : '') +
      tags.map(([t, n]) => `<button type="button" class="chip" data-tag="${esc(t)}" aria-pressed="${filters.tags.has(t)}">#${esc(t)} <small>${n || ''}</small></button>`).join('');
  }

  function cardHtml(c, q, i) {
    const sub = [c.title, c.department, c.company].filter(Boolean);
    const meta = [splitMulti(c.mobile)[0], (telList(c)[0] || {}).raw, splitMulti(c.email)[0]].filter(Boolean);
    // 搜尋命中但不在顯示欄位的資訊(地址、備註…)也露出來,讓人知道為何被找到
    let extra = '';
    if (q) {
      const terms = parseQuery(q).filter(t => !t.negate);
      for (const k of ['address', 'notes', 'website', 'taxId', 'lineId', 'nameEn', 'companyEn', 'fax']) {
        const v = c[k];
        if (v && terms.some(t => String(v).normalize('NFKC').toLowerCase().includes(t.norm))) { extra = `${FIELD_LABELS[k]}:${highlight(v, q)}`; break; }
      }
    }
    const tags = (c.tags || []).map(t => `<span class="tag">#${highlight(t, q)}</span>`).join('') + (c.needsReview ? '<span class="tag review">待確認</span>' : '');
    return `<button type="button" class="card" data-id="${esc(c.id)}" data-i="${i}">
      <span class="avatar" data-thumb="${c.hasImage ? esc(c.id) : ''}">${esc(initial(c))}</span>
      <span><span class="nm">${highlight(c.name || c.company || '(未命名)', q)}${c.nameEn && c.name !== c.nameEn ? `<small>${highlight(c.nameEn, q)}</small>` : ''}</span>
        ${sub.length ? `<span class="sub" style="display:block">${sub.map(s => highlight(s, q)).join(' · ')}</span>` : ''}
        ${meta.length ? `<span class="meta" style="display:block">${meta.map(s => highlight(s, q)).join(' · ')}</span>` : ''}
        ${extra ? `<span class="meta" style="display:block">${extra}</span>` : ''}
        ${tags ? `<span class="tags">${tags}</span>` : ''}</span>
      ${c.favorite ? '<span class="star" aria-label="星號">★</span>' : '<span></span>'}
    </button>`;
  }

  function render() {
    const q = $('#q').value.trim();
    $('#search-box').classList.toggle('has-q', !!q);
    $('#count').textContent = cards.length ? `${cards.length} 張` : '';
    $$('#group-mode button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.mode === settings.mode)));
    renderChips();
    const main = $('#main');
    if (!cards.length) {
      main.innerHTML = `<div class="empty"><svg class="i big"><use href="#i-card"/></svg><h2>掃描第一張名片</h2>
        <ol class="steps"><li><b>拍照</b>把名片放進框內,或選一張照片</li><li><b>核對</b>自動填好欄位,有疑問的會標出來</li><li><b>找人</b>輸入姓名、公司或電話末幾碼</li></ol>
        <div class="actions"><button class="btn primary desk-only" type="button" data-act="scan"><svg class="i"><use href="#i-camera"/></svg>掃描名片</button>
        <button class="btn" type="button" data-act="demo">先看示範</button><button class="btn" type="button" data-act="import">匯入備份</button></div><p class="hint">名片只存在這台裝置,不會上傳。</p></div>`;
      $('#rail').innerHTML = ''; $('#result-info').textContent = ''; results = []; return;
    }
    const t0 = performance.now();
    let groups;
    if (q) {
      const hits = filtered(index.search(q).map(r => r.card));
      groups = hits.length ? [{ key: '最相關', cards: hits }] : [];
    } else if (settings.mode === 'name' && cards.length <= 12) groups = [{ key: '全部名片', cards: groupCards(filtered(cards), 'name').flatMap(g => g.cards) }].filter(g => g.cards.length); // 還不多時不分組
    else groups = groupCards(filtered(cards), settings.mode);
    results = [];
    let html = '';
    for (const g of groups) {
      const items = g.cards.map(c => { results.push(c); return cardHtml(c, q, results.length - 1); }).join('');
      html += `<section class="group" data-key="${esc(g.key)}"><h2>${esc(g.key)} <small>${g.cards.length}</small></h2><div class="cards">${items}</div></section>`;
    }
    const ms = performance.now() - t0;
    main.innerHTML = html || `<div class="empty"><h2>找不到符合的名片</h2><p>試試較短的關鍵字、電話末四碼,或清除標籤篩選。</p></div>`;
    $('#result-info').textContent = q || filters.tags.size || filters.review || filters.fav ? `${results.length} 筆 · ${ms < 1 ? '<1' : ms.toFixed(0)} ms` : '';
    sel = q && results.length ? 0 : -1;
    markSel(false);
    renderRail(q ? [] : groups);
    markOpen();
    observeThumbs();
  }

  /* ---------- 縮圖(進入畫面才讀) ---------- */
  const io = 'IntersectionObserver' in self ? new IntersectionObserver(entries => {
    for (const e of entries) if (e.isIntersecting) { io.unobserve(e.target); loadThumb(e.target); }
  }, { rootMargin: '300px' }) : null;
  function observeThumbs() {
    $$('.avatar[data-thumb]:not([data-thumb=""])').forEach(el => (io ? io.observe(el) : loadThumb(el)));
  }
  async function loadThumb(el) {
    const id = el.dataset.thumb;
    let url = thumbs.get(id);
    if (!url) {
      const blob = await Store.getImage(id).catch(() => null);
      if (!blob) return;
      url = URL.createObjectURL(blob); thumbs.set(id, url);
    }
    el.innerHTML = `<img src="${url}" alt="">`;
  }
  function dropThumb(id) { const u = thumbs.get(id); if (u) { URL.revokeObjectURL(u); thumbs.delete(id); } }

  /* ---------- 快速索引列 ---------- */
  function renderRail(groups) {
    const rail = $('#rail');
    if (groups.length < 2) { rail.innerHTML = ''; return; }
    const label = k => settings.mode === 'month' ? k.slice(2).replace('-', '/') : k.startsWith('(') ? '…' : k.slice(0, settings.mode === 'name' ? 1 : 2);
    // 太多組時抽樣顯示,拖曳仍可逐組跳
    const max = Math.max(8, Math.floor((rail.clientHeight || 500) / 17));
    const step = Math.ceil(groups.length / max);
    rail.dataset.keys = JSON.stringify(groups.map(g => g.key));
    rail.innerHTML = groups.filter((g, i) => i % step === 0).map(g => `<button type="button" data-key="${esc(g.key)}" title="${esc(g.key)}">${esc(label(g.key))}</button>`).join('');
  }
  function jumpTo(key, pop) {
    const sec = $$('.group').find(s => s.dataset.key === key);
    if (!sec) return;
    const hdr = $('#top').offsetHeight;
    window.scrollTo({ top: sec.getBoundingClientRect().top + scrollY - hdr - 4 });
    if (pop) { const p = $('#rail-pop'); p.textContent = key.length > 6 ? key.slice(0, 6) + '…' : key; p.classList.add('on'); }
  }
  function railFromPoint(y) {
    const rail = $('#rail');
    const keys = JSON.parse(rail.dataset.keys || '[]');
    if (!keys.length) return null;
    const r = rail.getBoundingClientRect();
    const btns = $$('button', rail);
    const usedH = btns.length ? btns[btns.length - 1].getBoundingClientRect().bottom - r.top : r.height;
    const k = Math.max(0, Math.min(keys.length - 1, Math.floor((y - r.top) / Math.max(1, usedH) * keys.length)));
    return keys[k];
  }
  function setupRail() {
    const rail = $('#rail');
    let dragging = false;
    const move = e => { const k = railFromPoint(e.clientY); if (k) jumpTo(k, true); };
    rail.addEventListener('pointerdown', e => { dragging = true; rail.setPointerCapture(e.pointerId); move(e); e.preventDefault(); });
    rail.addEventListener('pointermove', e => { if (dragging) move(e); });
    const end = () => { dragging = false; setTimeout(() => $('#rail-pop').classList.remove('on'), 350); };
    rail.addEventListener('pointerup', end); rail.addEventListener('pointercancel', end);
  }

  /* ---------- 鍵盤 ---------- */
  function markSel(scroll = true) {
    $$('.card.sel').forEach(el => el.classList.remove('sel'));
    if (sel < 0) return;
    const el = $(`.card[data-i="${sel}"]`);
    if (el) { el.classList.add('sel'); if (scroll) el.scrollIntoView({ block: 'nearest' }); }
  }
  function anyModal() {
    try { return !!document.querySelector('dialog:modal'); } catch (e) { return $$('dialog[open]').some(d => d.id !== 'dlg-edit' || !isDesktop()); }
  }
  function setupKeys() {
    document.addEventListener('keydown', e => {
      const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) && e.target.id !== 'q';
      if (anyModal()) return;
      if (e.key === 'Escape' && isDesktop() && $('#dlg-edit').open && (typing || $('#dlg-edit').contains(e.target))) { e.preventDefault(); closeEditor(); return; }
      if (typing || $('#dlg-edit').contains(e.target)) return;
      if (e.key === '/' && e.target.id !== 'q') { e.preventDefault(); $('#q').focus(); $('#q').select(); return; }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        if (!results.length) return;
        e.preventDefault();
        sel = Math.max(0, Math.min(results.length - 1, sel + (e.key === 'ArrowDown' ? 1 : -1)));
        markSel();
        if (isDesktop()) { clearTimeout(setupKeys.t); setupKeys.t = setTimeout(() => results[sel] && !(ed.dirty) && openCard(results[sel]), 120); } // 電腦版:右側即時預覽
      } else if (e.key === 'Enter' && sel >= 0 && results[sel]) {
        e.preventDefault();
        if (isDesktop() && $('#dlg-edit').open && ed.card && ed.card.id === results[sel].id) { setMode('edit'); $('#edit-form').elements.name.focus(); }
        else openCard(results[sel]);
      }
      else if (e.key === 'Escape' && e.target.id === 'q') { $('#q').value = ''; render(); }
    });
  }

  /* ---------- 掃描 ---------- */
  function jobUi(name) {
    const el = document.createElement('div');
    el.className = 'job';
    el.innerHTML = `<div><b>${esc(name)}</b> <span class="st">準備中…</span></div><div class="bar"><i></i></div>`;
    $('#queue').appendChild(el);
    return {
      progress(status, p) {
        $('.st', el).textContent = statusText(status);
        $('.bar', el).classList.toggle('busy', p == null);
        if (p != null) $('.bar i', el).style.width = Math.round(p * 100) + '%';
      },
      fail(msg) { el.classList.add('err'); $('.st', el).textContent = msg; setTimeout(() => el.remove(), 8000); },
      done() { $('.bar i', el).style.width = '100%'; setTimeout(() => el.remove(), 600); },
    };
  }
  function statusText(s, p, got, total) {
    if (s === 'download') return got >= total ? '準備辨識引擎…' : `第一次使用,下載辨識引擎 ${(got / 1048576).toFixed(0)} / ${(total / 1048576).toFixed(0)} MB`;
    return ({ init: '準備辨識引擎…', detect: '尋找文字…', read: '讀取文字…', 'loading tesseract core': '載入辨識引擎', 'initializing tesseract': '準備中', 'loading language traineddata': '下載語言檔(第一次較久)',
      'initializing api': '準備中', 'recognizing text': '讀取文字…', 'initialized api': '準備中' })[s] || s || '';
  }

  async function runOcr(prep, onProgress) {
    if (settings.engine === 'minicpm') {
      try { return await OCR.minicpm(prep, { serverUrl: settings.mcServer, model: settings.mcModel, apiKey: settings.mcKey, mode: settings.mcMode, onProgress }); }
      catch (e) { toast('MiniCPM-OCR 無法使用(' + (e.message || e) + '),改用內建辨識', 5000); }
    }
    if (settings.engine === 'claude') {
      try { return await OCR.claude(prep, { apiKey: settings.apiKey, model: settings.model, onProgress }); }
      catch (e) { toast('Claude 無法使用(' + (e.message || e) + '),改用內建辨識', 4500); }
    }
    if (settings.engine !== 'tesseract') {
      let ready = false;
      try { await self.CardPaddle.load(onProgress); ready = true; } catch (e) { toast('內建辨識無法載入,暫時改用舊版引擎,準確度較低', 5000); }
      if (ready) return OCR.paddle(prep, { onProgress });
    }
    return OCR.tesseract(prep, { langs: settings.langs, onProgress });
  }
  /** 打開相機或選照片時先在背景載入引擎,拍完就能馬上辨識 */
  const warmUp = () => { if (settings.engine === 'paddle') self.CardPaddle.load().catch(() => {}); };
  const cardFrom = r => ({ ...r.fields, rawText: r.text, source: r.engine || settings.engine, ocr: Review.pack(r) });

  async function scanFiles(files) {
    files = [...files].filter(f => /^image\//.test(f.type));
    if (!files.length || !await okToLeave()) return;
    if (files.length === 1) return scanOne(files[0]);
    // 多張:逐張辨識直接建檔,再一張一張核對
    const job = jobUi(`${files.length} 張名片`), bad = [];
    let ok = 0;
    for (const [i, f] of files.entries()) {
      try {
        const prep = await OCR.prepare(f, { autoCrop: settings.autoCrop });
        const r = await runOcr(prep, (s, p, ...x) => job.progress(s === 'download' ? statusText(s, p, ...x) : `第 ${i + 1} 張辨識中`, s === 'download' ? p : (i + (p || 0)) / files.length));
        await Store.saveCard({ ...cardFrom(r), tags: [], notes: '', needsReview: true }, prep.image);
        ok++;
      } catch (e) { bad.push(`${f.name || '第 ' + (i + 1) + ' 張'}:${e.message || e}`); }
    }
    job.done();
    await refresh();
    if (bad.length) await ask(`${bad.length} 張沒有成功`, `<ul>${bad.map(b => `<li>${esc(b)}</li>`).join('')}</ul>`, [[1, '知道了', 'primary']]);
    if (ok) { Store.persist(); nextReview(`已存入 ${ok} 張,逐張核對一下`); }
  }
  /** 打開下一張待確認的名片 */
  function nextReview(msg) {
    const c = cards.filter(c => c.needsReview).sort((a, b) => a.createdAt - b.createdAt)[0];
    if (c) { if (msg) toast(msg, 3000); openCard(c, { force: true }); }
    return !!c;
  }

  let scanToken = 0;
  async function scanOne(file) {
    const token = ++scanToken, still = () => token === scanToken && $('#dlg-edit').open;
    let prep;
    try { prep = await OCR.prepare(file, { autoCrop: settings.autoCrop }); }
    catch (e) { toast('無法讀取這張照片,請換一張試試', 4000); return; }
    openEditor({}, { image: prep.image, isNew: true, busy: true });
    try {
      const r = await runOcr(prep, (s, p, ...x) => still() && busy(statusText(s, p, ...x), p));
      if (still()) openEditor(cardFrom(r), { image: prep.image, isNew: true, ocr: r });
    } catch (e) {
      if (still()) openEditor({}, { image: prep.image, isNew: true, error: e.message || String(e) });
    }
  }
  function busy(text, p) {
    const n = $('#edit-notice');
    if (!$('.busybar', n)) n.innerHTML = '<div class="busybar"><span></span><div class="bar"><i></i></div></div>';
    $('span', n).textContent = text;
    $('.bar', n).classList.toggle('busy', p == null);
    if (p != null) $('.bar i', n).style.width = Math.round(p * 100) + '%';
  }

  /* ---------- 名片內容:檢視 / 編輯 ---------- */
  const ed = { card: null, image: null, imageChanged: false, isNew: false, url: null, dirty: false, switching: false, mode: 'view', shown: new Set(), focus: null };
  const ALWAYS = ['name', 'title', 'company', 'mobile', 'email', 'tags', 'notes']; // 一定顯示;其他欄位有內容才顯示

  /** 編輯窗格有未儲存的修改時,離開前先確認 */
  async function okToLeave() {
    if (!($('#dlg-edit').open && ed.dirty)) return true;
    return await ask(ed.isNew ? '這張名片還沒儲存' : '修改還沒儲存', '', [[true, '放棄', 'danger'], [null, '繼續編輯', 'primary']]) === true;
  }
  async function openCard(card, { force } = {}) {
    if (!force && ed.card && ed.card.id === card.id && $('#dlg-edit').open && !ed.isNew) return;
    if (!force && !await okToLeave()) return;
    const image = card.hasImage ? await Store.getImage(card.id).catch(() => null) : null;
    openEditor(card, { image, isNew: false });
  }
  function showEditor() {
    const dlg = $('#dlg-edit');
    if (isDesktop()) {
      if (dlg.open && dlg.matches(':modal')) { ed.switching = true; dlg.close(); ed.switching = false; }
      if (!dlg.open) dlg.show();
      $('#pane').classList.add('has-card');
    } else {
      if (dlg.open && !dlg.matches(':modal')) { ed.switching = true; dlg.close(); ed.switching = false; }
      if (!dlg.open) dlg.showModal();
    }
    markOpen();
  }
  async function closeEditor() {
    if (!await okToLeave()) return;
    ed.dirty = false; scanToken++;
    $('#dlg-edit').close();
  }
  function markOpen() {
    $$('.card.open').forEach(el => el.classList.remove('open'));
    if (!$('#dlg-edit').open || !ed.card || !ed.card.id || !isDesktop()) return;
    const el = $(`.card[data-id="${CSS.escape(ed.card.id)}"]`);
    if (el) el.classList.add('open');
  }
  function setMode(mode) {
    ed.mode = mode;
    const d = $('#dlg-edit'); d.classList.toggle('is-view', mode === 'view'); d.classList.toggle('is-edit', mode === 'edit');
    $('.dlg-body', d).scrollTop = 0;
  }
  const waiting = () => cards.filter(c => c.needsReview && (!ed.card || c.id !== ed.card.id)).length;

  function openEditor(card, { image, isNew, ocr, error, busy: isBusy } = {}) {
    ed.card = { ...card }; ed.image = image || null; ed.imageChanged = isNew && !!image; ed.isNew = !!isNew; ed.dirty = !!isNew && !isBusy; ed.focus = null;
    const form = $('#edit-form');
    ed.shown = new Set(ALWAYS);
    for (const k of EDIT_FIELDS) {
      const v = k === 'tags' ? (card.tags || []).join(', ') : card[k] || '';
      form.elements[k].value = v; if (v) ed.shown.add(k);
    }
    $('#edit-title').textContent = isBusy ? '辨識中' : isNew ? (ocr ? '核對名片' : '新增名片') : card.needsReview ? '核對名片' : card.name || card.company || '名片';
    setFav(!!card.favorite);
    const n = $('#edit-notice'); n.innerHTML = '';
    if (error) n.innerHTML = `<div class="notice">${esc(error)}<div class="notice-act"><button type="button" class="btn small" data-retake>重拍</button></div></div>`;
    else if (ocr && ocr.poor) n.innerHTML = '<div class="notice">照片偏小或模糊,有些字可能不準。靠近名片重拍會更準。<div class="notice-act"><button type="button" class="btn small" data-retake>重拍</button></div></div>';
    if (isBusy) busy('準備中…', null);
    $('#dlg-edit').classList.toggle('is-busy', !!isBusy);
    const left = card.needsReview ? waiting() : 0;
    $('#edit-save').textContent = left ? `儲存,看下一張(剩 ${left})` : '儲存';
    showEditor();
    setMode(isNew || card.needsReview ? 'edit' : 'view');
    renderView(); showShot(); refreshFields();
    $('#edit-title').focus({ preventScroll: true });
  }

  /* 檢視:像通訊錄一樣,常用動作放大 */
  const telHref = p => 'tel:' + p.replace(/[^\d+#]/g, '').replace('#', ',');
  const icon = i => `<svg class="i"><use href="#i-${i}"/></svg>`;
  function renderView() {
    const c = ed.card, v = $('#card-view');
    const phone = splitMulti(c.mobile)[0] || (telList(c)[0] || {}).raw, mail = splitMulti(c.email)[0], web = c.website && (/^https?:/i.test(c.website) ? c.website : 'https://' + c.website);
    const actBtn = (href, ic, label, ext) => (href ? `<a href="${esc(href)}"${ext ? ' target="_blank" rel="noopener"' : ''}>${icon(ic)}<span>${label}</span></a>` : '');
    const row = (k, val, href) => `<li><button type="button" data-copy="${esc(val)}" title="點一下複製"><small>${FIELD_LABELS[k]}</small><span>${esc(val)}</span>${icon('copy')}</button>${href ? `<a href="${esc(href)}" aria-label="${k === 'email' ? '寄信' : '撥打'}">${icon(k === 'email' ? 'mail' : 'phone')}</a>` : ''}</li>`;
    const rows = [];
    for (const p of splitMulti(c.mobile)) rows.push(row('mobile', p, telHref(p)));
    for (const t of telList(c)) rows.push(row('tel', t.show, telHref(t.raw)));
    if (c.ext && !c.tel) rows.push(row('ext', c.ext));
    for (const m of splitMulti(c.email)) rows.push(row('email', m, 'mailto:' + m));
    for (const k of ['fax', 'address', 'website', 'lineId', 'taxId', 'companyEn']) if (c[k]) rows.push(row(k, c[k]));
    v.innerHTML = `<div class="who"><h3>${esc(c.name || c.company || '(未命名)')}</h3>${c.nameEn && c.nameEn !== c.name ? `<p>${esc(c.nameEn)}</p>` : ''}
      ${[c.department, c.title].some(Boolean) ? `<p>${esc([c.department, c.title].filter(Boolean).join(' '))}</p>` : ''}${c.name && c.company ? `<p class="co">${esc(c.company)}</p>` : ''}</div>
      <div class="acts">${actBtn(phone && telHref(phone), 'phone', '撥打')}${actBtn(mail && 'mailto:' + mail, 'mail', '寄信')}${actBtn(c.address && 'https://www.google.com/maps/search/?api=1&query=' + encodeURIComponent(c.address), 'pin', '地圖', 1)}${actBtn(web, 'link', '網站', 1)}
        <button type="button" data-contact>${icon('user')}<span>加入通訊錄</span></button></div>
      ${ed.image ? '<button type="button" class="view-shot" data-zoom aria-label="放大名片照片"><img alt="名片照片"></button>' : ''}
      <ul class="rows">${rows.join('')}</ul>
      ${(c.tags || []).length ? `<div class="tags">${c.tags.map(t => `<span class="tag">#${esc(t)}</span>`).join('')}</div>` : ''}
      ${c.notes ? `<p class="note">${esc(c.notes)}</p>` : ''}
      ${c.createdAt ? `<p class="hint">${new Date(c.createdAt).toLocaleDateString('zh-TW')} 建檔</p>` : ''}`;
  }

  /* 編輯:照片上標出文字,欄位與照片互相對應 */
  function showShot() {
    if (ed.url) { URL.revokeObjectURL(ed.url); ed.url = null; }
    const shot = $('#edit-shot');
    shot.replaceChildren();
    if (ed.image) {
      ed.url = URL.createObjectURL(ed.image);
      const w = document.createElement('div'); w.className = 'shot-in';
      const img = new Image(); img.alt = '名片照片'; img.src = ed.url; w.appendChild(img);
      if (ed.card.ocr) Review.overlay(w, ed.card.ocr, pickLine);
      shot.appendChild(w);
      const v = $('#card-view .view-shot img'); if (v) v.src = ed.url;
      img.onload = refreshFields;
    } else shot.innerHTML = '<button type="button" class="none" data-addphoto>' + icon('camera') + '加入名片照片</button>';
    $('.shot-tools').hidden = !ed.image;
  }
  function currentFields() {
    const c = readForm(), out = {};
    for (const k of EDIT_FIELDS) if (!['tags', 'notes'].includes(k) && c[k]) out[k] = c[k];
    return out;
  }
  /** 依目前內容更新:顯示哪些欄位、哪些要核對、照片上的標記、剩下沒用到的文字 */
  function refreshFields() {
    const ocr = ed.card.ocr, fields = currentFields(), { map, check, unused } = Review.link(ocr, fields), img = $('#edit-shot img');
    const seen = ed.card.checked || (ed.card.checked = []);
    if (fields.tel) ed.shown.add('ext'); // 有電話就顯示分機,方便補填
    for (const lab of $$('#edit-fields label')) {
      const k = lab.dataset.f, need = check.has(k) && !seen.includes(k), on = ed.focus === k;
      lab.hidden = !ed.shown.has(k); lab.classList.toggle('check', need);
      $$('.crop,.check-tip', lab).forEach(x => x.remove());
      if ((need || on) && map[k] && img && img.complete && img.naturalWidth) {
        lab.appendChild(Review.cropLines(img, ocr, map[k]));
        if (need) { const t = document.createElement('em'); t.className = 'check-tip'; t.textContent = '和照片對一下'; lab.appendChild(t); }
      }
    }
    for (const p of $$('#edit-shot polygon')) {
      const i = +p.dataset.i;
      p.classList.toggle('active', !!(ed.focus && map[ed.focus] && map[ed.focus].includes(i)));
      p.classList.toggle('check', Object.keys(map).some(k => check.has(k) && !seen.includes(k) && map[k].includes(i)));
      p.classList.toggle('unused', unused.includes(i));
    }
    $('#more-fields').innerHTML = EDIT_FIELDS.filter(k => !ed.shown.has(k)).map(k => `<button type="button" class="chip" data-add="${k}">+ ${FIELD_LABELS[k]}</button>`).join('');
    $('#leftover').innerHTML = unused.length ? `<p>名片上還有這些文字,點一下填入欄位</p><div class="chips">${unused.map(i => `<button type="button" class="chip" data-line="${i}">${esc(ocr.lines[i].text)}</button>`).join('')}</div>` : '';
  }
  function putField(k, v, append) {
    const el = $('#edit-form').elements[k];
    el.value = append && el.value.trim() ? el.value.trim() + (k === 'notes' ? '\n' : ' / ') + v : v;
    ed.shown.add(k); ed.dirty = true; ed.focus = k; refreshFields();
  }
  /** 點照片上的一行文字 → 選要填到哪個欄位 */
  async function pickLine(i) {
    const text = ed.card.ocr.lines[i].text, form = $('#edit-form'), clean = text.replace(/^\s*(手機|行動電話|電話|傳真|地址|信箱|網址|統一編號|統編|公司|e-?mail|mobile|cell|tel|fax|phone|[TMFEWA])\s*[:：.]\s*/i, '').trim();
    const order = [...(ed.focus ? [ed.focus] : []), ...EDIT_FIELDS.filter(k => k !== ed.focus && k !== 'tags')];
    const k = await ask('填到哪個欄位?', `<p class="pick">${esc(text)}</p>`, order.map(k => [k, FIELD_LABELS[k], form.elements[k].value.trim() ? '' : 'soft']).concat([['copy', '複製文字', 'ghost']]));
    if (!k) return;
    if (k === 'copy') return copy(text);
    let append = false;
    if ((MULTI.includes(k) || k === 'notes') && form.elements[k].value.trim() && !form.elements[k].value.includes(clean)) append = k === 'notes' || await ask(`${FIELD_LABELS[k]}已經有內容`, `<p class="pick">${esc(form.elements[k].value)}</p>`, [[false, '取代'], [true, '加在後面', 'primary']]);
    if (append === null) return;
    putField(k, clean, append);
  }
  async function copy(t) { if (Native) { Native.copy(t); toast('已複製'); return; } try { await navigator.clipboard.writeText(t); toast('已複製'); } catch (e) { toast('這個瀏覽器不能自動複製'); } }

  /** 加入手機通訊錄:能分享檔案就用系統分享,否則下載 vCard */
  async function addContact(c) {
    if (Native) {
      const phones = ['mobile', 'tel', 'fax'].flatMap(type => (type === 'tel' ? telList(c).map(t => t.dial) : splitMulti(c[type])).map(number => ({ type, number }))); // 逗號 = 撥通後暫停再按分機
      Native.addContact(JSON.stringify({ name: c.name || c.nameEn || '', company: c.company || '', title: [c.department, c.title].filter(Boolean).join(' '), phones, emails: splitMulti(c.email), address: c.address || '', website: c.website || '',
        notes: [c.nameEn && c.nameEn !== c.name ? c.nameEn : '', c.notes, c.taxId && '統一編號 ' + c.taxId, c.lineId && 'LINE ' + c.lineId].filter(Boolean).join('\n') }));
      return;
    }
    const name = `${c.name || c.company || 'card'}.vcf`, f = new File([toVcard(c)], name, { type: 'text/vcard' });
    if (!isDesktop() && navigator.canShare && navigator.canShare({ files: [f] })) { try { await navigator.share({ files: [f] }); return; } catch (e) { if (e.name === 'AbortError') return; } }
    download(f, name); toast('已下載聯絡人檔案,開啟即可加入通訊錄', 3500);
  }

  function setFav(on) {
    const b = $('#edit-fav');
    b.setAttribute('aria-pressed', String(on)); b.textContent = on ? '★' : '☆'; b.style.color = on ? 'var(--orange)' : '';
    ed.card.favorite = on;
  }

  function readForm() {
    const form = $('#edit-form');
    const c = { ...ed.card };
    for (const k of EDIT_FIELDS) {
      const v = form.elements[k].value.trim();
      if (k === 'tags') c.tags = splitTags(v);
      else if (v) c[k] = v; else delete c[k];
    }
    return c;
  }

  function findDuplicate(c) {
    const emails = splitMulti(c.email).map(e => e.toLowerCase());
    const phones = splitMulti(c.mobile).map(digits).filter(d => d.length >= 8);
    return cards.find(o => o.id !== c.id && (
      emails.some(e => splitMulti(o.email).map(x => x.toLowerCase()).includes(e)) ||
      phones.some(p => splitMulti(o.mobile).map(digits).includes(p)) ||
      (c.name && o.name === c.name && c.company && o.company === c.company)));
  }

  function mergeInto(old, neu) {
    old = joinExt(old); neu = joinExt(neu);
    const m = { ...old }, base = p => digits(p.replace(/#.*$/, ''));
    for (const k of Object.keys(FIELD_LABELS)) {
      if (k === 'tags') { m.tags = [...new Set([...(old.tags || []), ...(neu.tags || [])])]; continue; }
      const nv = neu[k]; if (!nv) continue;
      if (k === 'notes') { m.notes = old.notes && old.notes !== nv ? old.notes + '\n' + nv : nv; continue; }
      if (MULTI.includes(k) && old[k]) {
        const have = splitMulti(old[k]);
        for (const v of splitMulti(nv)) {
          const at = k === 'tel' ? have.findIndex(h => base(h) && base(h) === base(v)) : -1;
          if (at >= 0) { if (v.includes('#')) have[at] = v; continue; } // 同一支電話:有新分機就更新
          if (!have.some(h => digits(h) === digits(v) && digits(v) ? true : h.toLowerCase() === v.toLowerCase())) have.push(v);
        }
        m[k] = have.join(' / ');
      } else {
        if (old[k] && old[k] !== nv && ['title', 'company', 'department', 'address'].includes(k)) m.notes = (m.notes ? m.notes + '\n' : '') + `舊${FIELD_LABELS[k]}:${old[k]}`;
        m[k] = nv;
      }
    }
    m.rawText = neu.rawText || old.rawText; if (neu.ocr) m.ocr = neu.ocr;
    m.favorite = old.favorite || neu.favorite;
    return splitExt(m);
  }

  async function saveEditor() {
    let c = splitExt(readForm()); // 在電話欄直接打「#215」也會歸到分機
    if (!c.name && !c.company && !c.mobile && !c.tel && !c.email) { toast('請至少填入姓名、公司、電話或 Email 其中一項'); return false; }
    const queued = c.needsReview; c.needsReview = false; delete c.checked;
    let image = ed.imageChanged ? ed.image : null;
    let absorbed = null; // 批次建檔的名片併入既有名片後,原本那張要移除
    if (ed.isNew || queued) {
      const dup = findDuplicate(c);
      if (dup) {
        const v = await ask('名片庫裡已經有這個人', `<p class="pick">${esc([dup.name, dup.title, dup.company].filter(Boolean).join(' · '))}</p><p>合併會更新成新名片的內容,電話與 Email 都保留,舊職稱記到備註。</p>`, [['new', '另存一張'], ['merge', '合併', 'primary']]);
        if (!v) return false;
        if (v === 'merge') {
          if (queued) { absorbed = c.id; image = image || ed.image; }
          c = mergeInto(dup, c); c.needsReview = false;
          if (image) dropThumb(dup.id);
        }
      }
    }
    if (image) dropThumb(c.id);
    const saved = await Store.saveCard(c, image);
    if (absorbed && absorbed !== saved.id) { await Store.deleteCard(absorbed); dropThumb(absorbed); }
    const wasNew = ed.isNew;
    ed.dirty = false;
    if (wasNew) Store.persist(); // 請瀏覽器不要自動清掉資料
    await refresh();
    if (queued) {
      if (nextReview()) toast('已儲存');
      else { $('#dlg-edit').close(); filters.review = false; render(); toast('全部核對完成'); }
      return true;
    }
    if (isDesktop()) {
      const fresh = cards.find(x => x.id === saved.id);
      if (fresh) await openCard(fresh, { force: true });
    } else $('#dlg-edit').close();
    toast(wasNew ? '已存入名片庫' : '已更新');
    return true;
  }

  async function rotateImage() {
    if (!ed.image) return;
    const bmp = await createImageBitmap(ed.image);
    const c = document.createElement('canvas');
    c.width = bmp.height; c.height = bmp.width;
    const g = c.getContext('2d');
    g.translate(c.width / 2, c.height / 2); g.rotate(Math.PI / 2); g.drawImage(bmp, -bmp.width / 2, -bmp.height / 2);
    ed.image = await new Promise(r => c.toBlob(r, 'image/jpeg', 0.88));
    ed.imageChanged = true; ed.dirty = true; ed.card.ocr = null; // 轉過之後文字位置不再對得上
    showShot(); refreshFields();
  }

  async function reOcr(file) {
    const src = file || ed.image, token = ++scanToken, still = () => token === scanToken && $('#dlg-edit').open;
    if (!src) return;
    $('#dlg-edit').classList.add('is-busy');
    try {
      const prep = await OCR.prepare(src, { autoCrop: settings.autoCrop });
      const r = await runOcr(prep, (s, p, ...x) => still() && busy(statusText(s, p, ...x), p));
      if (!still()) return;
      const form = $('#edit-form'), diff = Object.entries(r.fields).filter(([k, v]) => form.elements[k] && form.elements[k].value.trim() && form.elements[k].value.trim() !== v);
      const over = diff.length ? await ask('辨識結果和目前內容不同', `<ul>${diff.map(([k, v]) => `<li><small>${FIELD_LABELS[k]}</small> ${esc(form.elements[k].value)} → <b>${esc(v)}</b></li>`).join('')}</ul>`, [[false, '保留目前內容'], [true, '用新的結果', 'primary']]) : false;
      ed.image = prep.image; ed.imageChanged = true; ed.dirty = true;
      ed.card.ocr = Review.pack(r); ed.card.rawText = r.text; ed.card.checked = [];
      for (const [k, v] of Object.entries(r.fields)) if (form.elements[k] && (over || !form.elements[k].value.trim())) { form.elements[k].value = v; ed.shown.add(k); }
      $('#edit-notice').innerHTML = '';
      showShot(); refreshFields();
    } catch (e) { if (still()) { $('#edit-notice').innerHTML = `<div class="notice">${esc(e.message || String(e))}</div>`; if (file) { ed.image = file; ed.imageChanged = true; ed.card.ocr = null; showShot(); } } }
    finally { if (still()) $('#dlg-edit').classList.remove('is-busy'); }
  }

  /* ---------- 匯出 ---------- */
  const CSV_COLS = ['name', 'nameEn', 'company', 'companyEn', 'department', 'title', 'mobile', 'tel', 'ext', 'fax', 'email', 'website', 'address', 'taxId', 'lineId', 'tags', 'notes', 'createdAt'];
  function toCsv(list) {
    const q = v => '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"';
    const head = CSV_COLS.map(k => q(k === 'createdAt' ? '建檔日期' : FIELD_LABELS[k])).join(',');
    const rows = list.map(c => CSV_COLS.map(k => q(k === 'tags' ? (c.tags || []).join(', ') : k === 'createdAt' ? (c.createdAt ? new Date(c.createdAt).toISOString().slice(0, 10) : '') : c[k])).join(','));
    return '\ufeff' + [head, ...rows].join('\r\n');
  }
  const COMPOUND = ['歐陽', '司馬', '諸葛', '上官', '張簡', '范姜', '東方', '皇甫', '司徒', '公孫', '令狐', '慕容', '尉遲', '長孫', '夏侯', '端木'];
  function splitName(name) {
    name = (name || '').trim();
    if (/^[\u3400-\u9fff]{2,5}$/.test(name)) {
      const fam = COMPOUND.find(s => name.startsWith(s) && name.length > 2) || name[0];
      return [fam, name.slice(fam.length)];
    }
    const w = name.split(/\s+/);
    return w.length > 1 ? [w[w.length - 1], w.slice(0, -1).join(' ')] : [name, ''];
  }
  const vesc = s => String(s || '').replace(/\\/g, '\\\\').replace(/\n/g, '\\n').replace(/([,;])/g, '\\$1');
  function toVcard(c) {
    const [fam, given] = splitName(c.name || c.nameEn || '');
    const L = ['BEGIN:VCARD', 'VERSION:3.0', `N:${vesc(fam)};${vesc(given)};;;`, `FN:${vesc(c.name || c.nameEn || c.company || '')}`];
    if (c.nameEn && c.nameEn !== c.name) L.push(`X-PHONETIC-FIRST-NAME:${vesc(c.nameEn)}`);
    if (c.company || c.department) L.push(`ORG:${vesc(c.company)}${c.department ? ';' + vesc(c.department) : ''}`);
    if (c.title) L.push(`TITLE:${vesc(c.title)}`);
    for (const p of splitMulti(c.mobile)) L.push(`TEL;TYPE=CELL:${p}`);
    for (const t of telList(c)) L.push(`TEL;TYPE=WORK,VOICE:${t.dial}`);
    for (const p of splitMulti(c.fax)) L.push(`TEL;TYPE=WORK,FAX:${p}`);
    for (const m of splitMulti(c.email)) L.push(`EMAIL;TYPE=INTERNET,WORK:${m}`);
    if (c.website) L.push(`URL:${c.website}`);
    if (c.address) L.push(`ADR;TYPE=WORK:;;${vesc(c.address)};;;;`);
    if (c.tags && c.tags.length) L.push(`CATEGORIES:${c.tags.map(vesc).join(',')}`);
    const note = [c.notes, c.taxId && '統一編號:' + c.taxId, c.lineId && 'LINE:' + c.lineId].filter(Boolean).join('\n');
    if (note) L.push(`NOTE:${vesc(note)}`);
    L.push('END:VCARD');
    return L.join('\r\n');
  }
  async function exportJson() {
    const images = {};
    for (const c of cards) if (c.hasImage) {
      const b = await Store.getImage(c.id).catch(() => null);
      if (b) images[c.id] = 'data:image/jpeg;base64,' + await OCR.blobToBase64(b);
    }
    download(JSON.stringify({ app: 'card-scanner', version: 1, exportedAt: new Date().toISOString(), cards, images }), `名片庫備份-${today()}.json`, 'application/json');
  }

  /* ---------- 匯入 ---------- */
  function parseCsv(text) {
    const rows = []; let row = [], f = '', i = 0, inQ = false;
    text = text.replace(/^\ufeff/, '');
    for (; i < text.length; i++) {
      const ch = text[i];
      if (inQ) { if (ch === '"') { if (text[i + 1] === '"') { f += '"'; i++; } else inQ = false; } else f += ch; }
      else if (ch === '"') inQ = true;
      else if (ch === ',') { row.push(f); f = ''; }
      else if (ch === '\n' || ch === '\r') { if (ch === '\r' && text[i + 1] === '\n') i++; row.push(f); rows.push(row); row = []; f = ''; }
      else f += ch;
    }
    if (f || row.length) { row.push(f); rows.push(row); }
    return rows.filter(r => r.some(x => x.trim()));
  }
  function csvToCards(text) {
    const rows = parseCsv(text);
    if (rows.length < 2) return [];
    const byLabel = Object.fromEntries(Object.entries(FIELD_LABELS).map(([k, v]) => [v.toLowerCase(), k]));
    const extra = { 'first name': 'name', 'e-mail': 'email', 'e-mail address': 'email', mobile: 'mobile', 'mobile phone': 'mobile', phone: 'tel', 'business phone': 'tel', ext: 'ext', extension: 'ext',
      company: 'company', 'job title': 'title', 'title': 'title', 'business fax': 'fax', 'web page': 'website', 'notes': 'notes', 'categories': 'tags', 'address': 'address' };
    const keys = rows[0].map(h => { const x = h.trim().toLowerCase(); return byLabel[x] || (FIELD_LABELS[h.trim()] ? h.trim() : extra[x]) || null; });
    return rows.slice(1).map(r => {
      const c = { tags: [] };
      keys.forEach((k, i) => { const v = (r[i] || '').trim(); if (!k || !v) return; if (k === 'tags') c.tags = splitTags(v); else c[k] = c[k] ? c[k] + ' / ' + v : v; });
      return c;
    }).filter(c => c.name || c.company || c.email || c.mobile || c.tel);
  }
  function vcfToCards(text) {
    const out = [];
    const lines = text.replace(/\r\n[ \t]/g, '').replace(/\n[ \t]/g, '').split(/\r?\n/);
    let c = null;
    const un = s => s.replace(/\\n/gi, '\n').replace(/\\([,;\\])/g, '$1');
    for (const line of lines) {
      const m = line.match(/^([^:]+):(.*)$/); if (!m) continue;
      const [prop, ...params] = m[1].split(';'); const P = prop.toUpperCase().replace(/^ITEM\d+\./, ''); const ps = params.join(';').toUpperCase(); const v = m[2];
      if (P === 'BEGIN') c = { tags: [] };
      else if (!c) continue;
      else if (P === 'END') { if (c.name || c.company || c.email || c.mobile || c.tel) out.push(c); c = null; }
      else if (P === 'FN') c.name = un(v);
      else if (P === 'N' && !c.name) { const [fam, giv] = v.split(';'); c.name = /[\u3400-\u9fff]/.test(fam + giv) ? un(fam + giv) : un(`${giv} ${fam}`).trim(); }
      else if (P === 'ORG') { const [o, d] = v.split(/(?<!\\);/); c.company = un(o || ''); if (d) c.department = un(d); }
      else if (P === 'TITLE') c.title = un(v);
      else if (P === 'TEL') { const k = /FAX/.test(ps) ? 'fax' : /CELL|MOBILE|IPHONE/.test(ps) ? 'mobile' : 'tel', n = k === 'tel' ? v.replace(/\s*(?:[,;pw]+|;\s*ext=)\s*(\d{1,6})$/i, ' #$1') : v; c[k] = c[k] ? c[k] + ' / ' + n : n; }
      else if (P === 'EMAIL') c.email = c.email ? c.email + ' / ' + v : v;
      else if (P === 'URL') c.website = v;
      else if (P === 'ADR') c.address = un(v.split(/(?<!\\);/).filter(Boolean).join(' '));
      else if (P === 'NOTE') c.notes = un(v);
      else if (P === 'CATEGORIES') c.tags = splitTags(un(v));
    }
    return out;
  }
  async function importFile(file) {
    const text = await file.text();
    let list = [], images = new Map();
    try {
      if (/\.json$/i.test(file.name) || /^\s*\{/.test(text)) {
        const data = JSON.parse(text);
        list = Array.isArray(data) ? data : data.cards || [];
        for (const [id, url] of Object.entries(data.images || {})) images.set(id, await (await fetch(url)).blob());
      } else if (/BEGIN:VCARD/i.test(text)) list = vcfToCards(text);
      else list = csvToCards(text);
    } catch (e) { toast('無法讀取檔案:' + e.message, 5000); return; }
    if (!list.length) { toast('檔案裡沒有可匯入的名片'); return; }
    const now = Date.now();
    list = list.map(splitExt).map(c => ({ ...c, id: c.id || Store.newId(), tags: c.tags || [], createdAt: c.createdAt || now, updatedAt: c.updatedAt || now, hasImage: !!(c.hasImage && images.has(c.id)) }));
    const existing = new Set(cards.map(c => c.id));
    const overwrite = list.filter(c => existing.has(c.id)).length;
    if (overwrite && !await ask(`${overwrite} 張已經在名片庫裡`, '<p>要換成檔案裡的內容嗎?</p>', [[null, '略過這些'], [true, '換成檔案內容', 'primary']])) list = list.filter(c => !existing.has(c.id));
    for (const c of list) dropThumb(c.id);
    await Store.putMany(list, images);
    await refresh();
    toast(`已匯入 ${list.length} 張名片`);
  }

  /* ---------- 示範資料(虛構) ---------- */
  const DEMO = [
    { name: '林雅婷', nameEn: 'Ya-Ting Lin', company: '星河光電股份有限公司', department: '採購部', title: '資深採購專員', mobile: '0912-345-678', tel: '03-578-1234 #215', email: 'yating.lin@galaxy-opto.example', address: '新竹市東區園區二路 18 號', tags: ['客戶', '面板'], notes: '2026 半導體展認識,關心 ITO 靶交期' },
    { name: '陳建宏', company: '宏碩真空設備有限公司', title: '業務經理', mobile: '0928-111-222', tel: '06-505-0001', fax: '06-505-0002', email: 'kh.chen@hongshuo-vac.example', website: 'www.hongshuo-vac.example', address: '台南市新市區南科三路 9 號', tags: ['供應商', '設備'] },
    { name: 'Emily Carter', company: 'Northwind Materials Inc.', title: 'Director of Sales, APAC', mobile: '+1 (415) 555-0134', email: 'emily.carter@northwind.example', address: '500 Market Street, Suite 12, San Francisco, CA', tags: ['海外', '客戶'] },
    { name: '王志明', company: '晶達半導體股份有限公司', department: '製程整合處', title: '副理', tel: '03-563-6688 #7721', email: 'cmwang@jingda-semi.example', taxId: '24681357', tags: ['客戶', '半導體'], favorite: true, notes: '簡稱晶達,PVD 製程窗口' },
    { name: '佐藤健', nameEn: 'Ken Sato', company: '株式会社サンプル金属', title: '営業部 課長', tel: '+81-3-1234-5678', email: 'k.sato@sample-kinzoku.example', tags: ['日本', '供應商'] },
    { name: '張簡美玲', company: '鈺豐貿易有限公司', title: '負責人', mobile: '0933-246-810', lineId: 'meiling.trade', email: 'meiling@yufeng-trade.example', address: '台中市西屯區工業區一路 100 號 5 樓', tags: ['代理商'] },
    { name: '李國華', company: '清研材料研究所', department: '薄膜實驗室', title: '研究員', tel: '03-591-0000 #33', email: 'kh.lee@tsing-lab.example', tags: ['學研'] },
    { name: 'Daniel Kim', nameEn: 'Daniel Kim', company: 'Hanbit Display Co., Ltd.', title: 'Purchasing Manager', mobile: '+82-10-2345-6789', email: 'daniel.kim@hanbit.example', tags: ['海外', '面板', '客戶'] },
  ];
  async function loadDemo() {
    const base = Date.now() - 86400000 * 120;
    const list = DEMO.map((c, i) => ({ ...c, id: Store.newId(), createdAt: base + i * 86400000 * 17, updatedAt: base + i * 86400000 * 17, demo: true }));
    await Store.putMany(list);
    await refresh();
    toast('已載入 8 張虛構的示範名片,可在設定中清除');
  }

  /* ---------- 設定 ---------- */
  async function openSettings() {
    const f = $('#dlg-settings form');
    f.elements.engine.value = settings.engine; f.elements.langs.value = settings.langs;
    f.elements.apiKey.value = settings.apiKey; f.elements.model.value = settings.model;
    f.elements.mcServer.value = settings.mcServer; f.elements.mcModel.value = settings.mcModel;
    f.elements.mcKey.value = settings.mcKey; f.elements.mcMode.value = settings.mcMode; $('#set-mc-result').textContent = '';
    f.elements.layout.value = settings.layout; f.elements.autoCrop.checked = settings.autoCrop !== false;
    const est = await Store.estimate();
    $('#set-storage').textContent = `名片 ${cards.length} 張` + (est ? `,已使用約 ${(est.usage / 1048576).toFixed(1)} MB` : '') +
      '。資料只存在這台裝置的瀏覽器,清除瀏覽資料會一併刪除,請定期「完整備份」。';
    openSettings.sync();
    $('#dlg-settings').showModal();
  }

  /* ---------- 事件 ---------- */
  function bind() {
    const q = $('#q');
    let t;
    q.addEventListener('input', () => { clearTimeout(t); t = setTimeout(render, 60); });
    $('#q-clear').onclick = () => { q.value = ''; render(); q.focus(); };
    $('#group-mode').onclick = e => { const b = e.target.closest('button'); if (!b) return; settings.mode = b.dataset.mode; saveSettings(); render(); scrollTo({ top: 0 }); };
    $('#chips').onclick = e => {
      const b = e.target.closest('.chip'); if (!b) return;
      if (b.dataset.chip) filters[b.dataset.chip] = !filters[b.dataset.chip];
      else { const tg = b.dataset.tag; filters.tags.has(tg) ? filters.tags.delete(tg) : filters.tags.add(tg); }
      render();
    };
    $('#main').addEventListener('click', e => {
      const c = e.target.closest('.card');
      if (c) { const card = cards.find(x => x.id === c.dataset.id); if (card) { sel = +c.dataset.i; markSel(false); openCard(card); } return; }
      const a = e.target.closest('[data-act]'); if (a) act(a.dataset.act);
    });
    $('#rail').addEventListener('click', e => { const b = e.target.closest('button'); if (b) jumpTo(b.dataset.key); });
    $('#btn-scan').onclick = () => act('scan-file');
    $('#bb-scan').onclick = () => act('scan');
    $('#btn-cam').hidden = !Camera.supported();
    $('#btn-cam').onclick = () => openCamera();
    $('#btn-new').onclick = async () => { if (await okToLeave()) { openEditor({ tags: [] }, { isNew: true }); ed.dirty = false; } };
    Camera.bind();
    $('#file-scan').onchange = e => { scanFiles(e.target.files); e.target.value = ''; };
    $('#file-import').onchange = e => { if (e.target.files[0]) importFile(e.target.files[0]); e.target.value = ''; };
    const menu = $('#menu');
    $('#btn-menu').onclick = e => { e.stopPropagation(); const o = !menu.classList.contains('open'); menu.classList.toggle('open', o); $('#btn-menu').setAttribute('aria-expanded', String(o)); };
    document.addEventListener('click', e => { if (!menu.contains(e.target)) menu.classList.remove('open'); });
    $('.menu-list').onclick = e => { const b = e.target.closest('[data-act]'); if (b) { menu.classList.remove('open'); act(b.dataset.act); } };

    // 對話框
    $$('dialog [data-close]').forEach(b => (b.onclick = () => (b.closest('dialog').id === 'dlg-edit' ? closeEditor() : b.closest('dialog').close())));
    $('#dlg-edit').addEventListener('close', () => {
      if (ed.switching) return; // 只是在電腦版 / 手機版之間搬移
      if (ed.url) { URL.revokeObjectURL(ed.url); ed.url = null; }
      $('#pane').classList.remove('has-card'); markOpen();
    });
    $('#dlg-edit').addEventListener('cancel', e => { e.preventDefault(); closeEditor(); });
    $('#edit-form').addEventListener('submit', e => { e.preventDefault(); saveEditor(); });
    $('#edit-fav').onclick = () => setFav(!ed.card.favorite);
    $('#edit-rotate').onclick = rotateImage;
    $('#edit-reocr').onclick = () => reOcr();
    const pickPhoto = () => {
      const inp = document.createElement('input'); inp.type = 'file'; inp.accept = 'image/*';
      inp.onchange = () => inp.files[0] && reOcr(inp.files[0]); inp.click();
    };
    $('#edit-photo').onclick = pickPhoto;
    const zoom = src => { const z = $('#zoom'); $('img', z).src = src; (isDesktop() ? document.body : $('#dlg-edit')).appendChild(z); z.classList.add('on'); };
    $('#zoom').onclick = () => $('#zoom').classList.remove('on');
    $('#edit-shot').onclick = e => { if (e.target.closest('[data-addphoto]')) pickPhoto(); else if (ed.url) zoom(ed.url); };
    $('#edit-notice').onclick = async e => { if (!e.target.closest('[data-retake]')) return; ed.dirty = false; $('#dlg-edit').close(); act('scan'); };
    $('#card-view').onclick = e => {
      const c = e.target.closest('[data-copy]');
      if (c) copy(c.dataset.copy); else if (e.target.closest('[data-contact]')) addContact(ed.card); else if (e.target.closest('[data-zoom]')) zoom(ed.url);
    };
    $('#edit-start').onclick = () => { setMode('edit'); refreshFields(); };
    $('#edit-cancel').onclick = async () => {
      if (ed.isNew || ed.card.needsReview) return closeEditor();
      if (!await okToLeave()) return;
      const c = cards.find(x => x.id === ed.card.id); ed.dirty = false; if (c) openCard(c, { force: true });
    };
    $('#edit-delete').onclick = async () => {
      const c = cards.find(x => x.id === ed.card.id), image = c.hasImage ? await Store.getImage(c.id).catch(() => null) : null;
      await Store.deleteCard(c.id); dropThumb(c.id);
      ed.dirty = false; $('#dlg-edit').close(); await refresh();
      toast(`已刪除「${c.name || c.company || '名片'}」`, 8000, { label: '復原', fn: async () => { await Store.putMany([c], new Map(image ? [[c.id, image]] : [])); await refresh(); toast('已復原'); } });
    };
    const ff = $('#edit-fields');
    ff.addEventListener('focusin', e => { const l = e.target.closest('label'); if (l && ed.focus !== l.dataset.f) { ed.focus = l.dataset.f; refreshFields(); } });
    ff.addEventListener('focusout', e => { const l = e.target.closest('label'); if (l && l.classList.contains('check')) ed.card.checked.push(l.dataset.f); }); // 點進去看過就不再提醒
    ff.addEventListener('input', e => { ed.dirty = true; clearTimeout(ff.t); ff.t = setTimeout(refreshFields, 250); });
    $('.form-col').addEventListener('click', e => {
      const a = e.target.closest('[data-add]'), l = e.target.closest('[data-line]');
      if (a) { ed.shown.add(a.dataset.add); refreshFields(); $('#edit-form').elements[a.dataset.add].focus(); } else if (l) pickLine(+l.dataset.line);
    });

    const sf = $('#dlg-settings form');
    sf.addEventListener('submit', e => {
      e.preventDefault();
      settings.engine = sf.elements.engine.value || 'paddle'; settings.langs = sf.elements.langs.value;
      settings.apiKey = sf.elements.apiKey.value.trim(); settings.model = sf.elements.model.value;
      settings.mcServer = sf.elements.mcServer.value.trim(); settings.mcModel = sf.elements.mcModel.value.trim() || 'minicpm-ocr';
      settings.mcKey = sf.elements.mcKey.value.trim(); settings.mcMode = sf.elements.mcMode.value;
      if (settings.engine === 'minicpm' && !settings.mcServer) { toast('使用 MiniCPM-OCR 需要輸入伺服器網址'); return; }
      settings.layout = sf.elements.layout.value; settings.autoCrop = sf.elements.autoCrop.checked;
      if (settings.engine === 'claude' && !settings.apiKey) { toast('使用 Claude 需要輸入 API 金鑰'); return; }
      saveSettings(); $('#dlg-settings').close(); applyLayout(); toast('設定已儲存');
    });
    const showFor = () => $$('[data-for]', sf).forEach(x => { x.hidden = sf.elements.engine.value !== x.dataset.for; });
    sf.addEventListener('change', showFor); openSettings.sync = showFor;
    $('#set-mc-test').onclick = async () => {
      const out = $('#set-mc-result'), f = sf.elements;
      out.textContent = '連線中…';
      try {
        const models = await OCR.minicpmPing({ serverUrl: f.mcServer.value.trim(), apiKey: f.mcKey.value.trim() });
        const want = f.mcModel.value.trim() || 'minicpm-ocr';
        out.textContent = models.length ? (models.some(m => m === want || m.split(':')[0] === want) ? `✓ 已連線,找到模型 ${want}` : `已連線,但沒有 ${want}(伺服器上有:${models.join(', ')})`) : '✓ 已連線';
      } catch (e) { out.textContent = '✗ 無法連線:' + (e.message || e) + '(伺服器是否啟動?是否允許跨來源?)'; }
    };
    $('#set-persist').onclick = async () => toast((await Store.persist()) ? '瀏覽器已同意永久保存,不會因空間不足自動清除' : '瀏覽器未同意(可把網頁加入主畫面後再試)', 4000);
    $('#set-demo').onclick = async () => { $('#dlg-settings').close(); await loadDemo(); };
    $('#set-clear').onclick = async () => {
      if (!await ask(`刪除全部 ${cards.length} 張名片?`, '<p>刪除後無法復原,建議先做完整備份。</p>', [[null, '取消', 'primary'], [true, '全部刪除', 'danger']])) return;
      await Store.clearAll(); thumbs.forEach(u => URL.revokeObjectURL(u)); thumbs.clear();
      $('#dlg-settings').close(); await refresh(); toast('已清除');
    };

    // 拖放與貼上
    let dragN = 0;
    addEventListener('dragenter', e => { if ([...(e.dataTransfer && e.dataTransfer.types || [])].includes('Files')) { dragN++; document.body.classList.add('dragging'); } });
    addEventListener('dragleave', () => { if (--dragN <= 0) { dragN = 0; document.body.classList.remove('dragging'); } });
    addEventListener('dragover', e => e.preventDefault());
    addEventListener('drop', e => { e.preventDefault(); dragN = 0; document.body.classList.remove('dragging'); if (e.dataTransfer.files.length) scanFiles(e.dataTransfer.files); });
    addEventListener('paste', e => {
      if (anyModal()) return;
      const files = [...(e.clipboardData && e.clipboardData.files || [])].filter(f => /^image\//.test(f.type));
      if (files.length) { e.preventDefault(); scanFiles(files); }
    });

    // 表頭高度 → 分組標題黏附位置
    setHdr();
    if ('ResizeObserver' in self) new ResizeObserver(setHdr).observe($('#top'));
    addEventListener('resize', () => renderRail(railGroups()));
    wideMq.addEventListener ? wideMq.addEventListener('change', applyLayout) : wideMq.addListener(applyLayout);
  }
  function railGroups() {
    return $('#q').value.trim() ? [] : $$('.group').map(s => ({ key: s.dataset.key }));
  }

  async function openCamera() {
    if (!await okToLeave()) return;
    ed.dirty = false; warmUp();
    Camera.open({
      onShots: files => scanFiles(files),
      onPickFile: () => $('#file-scan').click(),
      onError: msg => toast(msg, 5000),
    });
  }

  function act(a) {
    if (a === 'scan') { if (!isDesktop() && Camera.supported()) openCamera(); else { warmUp(); $('#file-scan').click(); } }
    else if (a === 'scan-file') { warmUp(); $('#file-scan').click(); }
    else if (a === 'import') $('#file-import').click();
    else if (a === 'demo') loadDemo();
    else if (a === 'settings') openSettings();
    else if (a === 'export-csv' || a === 'export-vcf' || a === 'export-json') {
      if (!cards.length) { toast('名片庫是空的'); return; }
      const list = results.length && ($('#q').value.trim() || filters.tags.size || filters.review || filters.fav) ? results : cards;
      const scope = list === cards ? '全部' : `目前篩選的 ${list.length} 張`;
      if (a === 'export-csv') download(toCsv(list), `名片庫-${today()}.csv`, 'text/csv;charset=utf-8');
      else if (a === 'export-vcf') download(list.map(toVcard).join('\r\n'), `名片庫-${today()}.vcf`, 'text/vcard;charset=utf-8');
      else exportJson();
      if (!Native) toast(a === 'export-json' ? '已產生完整備份' : `已匯出${scope}`);
    }
  }

  // 給測試與除錯用
  /** Android 返回鍵:關掉最上層的東西;都沒有就回傳 false(離開 App) */
  function back() {
    const menu = $('#menu'), open = $$('dialog[open]').filter(d => d.matches(':modal')).pop();
    if ($('#zoom').classList.contains('on')) $('#zoom').classList.remove('on');
    else if (menu.classList.contains('open')) menu.classList.remove('open');
    else if (open && open.id === 'dlg-cam') $('#cam-close').click();
    else if (open && open.id !== 'dlg-edit') open.close();
    else if ($('#dlg-edit').open) { if (ed.mode === 'edit' && !ed.isNew && !ed.card.needsReview) $('#edit-cancel').click(); else closeEditor(); }
    else if ($('#q').value || filters.review || filters.fav || filters.tags.size) { $('#q').value = ''; filters.review = filters.fav = false; filters.tags.clear(); render(); }
    else return false;
    return true;
  }
  const saved = r => { if (r !== 'cancel') toast(r === 'ok' ? '已存檔' : '存檔失敗,請換個位置再試', 3500); };
  self.CardApp = { back, saved, toCsv, toVcard, csvToCards, vcfToCards, mergeInto, findDuplicate: c => findDuplicate(c), refresh };

  // 由 `card_scanner serve --ocr-backend` 開啟時,同源的 /minicpm 代理可用:沒設定過就自動改用 MiniCPM-OCR
  async function detectProxy() {
    if (Native || settings.mcServer || settings.mcProbed || !/^https?:$/.test(location.protocol) || /github\.io$/.test(location.hostname)) return;
    try {
      const r = await fetch('/minicpm/v1/models', { cache: 'no-store' });
      if (!r.ok || !/json/.test(r.headers.get('content-type') || '')) return; // 有些主機對任何網址都回傳網頁
      settings.mcServer = '/minicpm';
      if (settings.engine === 'paddle') settings.engine = 'minicpm';
      settings.mcProbed = true; saveSettings();
      toast('偵測到 MiniCPM-OCR 伺服器,已改用它辨識(可在設定切換)', 4500);
    } catch (e) { /* 沒有代理 */ }
  }

  if (Native) { const h = $('[name=engine][value=paddle] + span small'); if (h) h.textContent = '免費,照片不離開這台裝置,不需要網路。支援繁中、簡中、英文、日文。'; }
  applyLayout(); bind(); setupRail(); setupKeys(); detectProxy();
  refresh();
})();
