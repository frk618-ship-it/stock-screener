/* 個股即時診斷引擎(瀏覽器端,不需要任何權杖)
 *
 * 資料:FinMind 公開 API(免金鑰、允許跨網域)
 *   台股:日 K(依除權息還原)、本益比 / 殖利率、季報(損益、資產負債、現金流量)、三大法人、融資、外資持股
 *   美股:日 K(還原);財務指標由 GitHub Actions 每天從 Yahoo 更新到 us_fundamentals.json
 * 評分:與 Python 版(stock_screener/scoring.py、chips.py、diagnose.py)同一套規則與設定,
 *       tests/test_live_js.py 會比對兩邊的計算結果。
 * 免金鑰每個 IP 每小時約 300 次請求;一檔台股約 10 次,美股 1 次(大盤資料只抓一次)。
 */
(function (root) {
"use strict";

const API = "https://api.finmindtrade.com/api/v4/data";
const MIN_BARS = 130, WINDOW = 20, STREAK_WINDOW = 10;
const FOREIGN = ["Foreign_Investor", "Foreign_Dealer_Self"], TRUST = ["Investment_Trust"], DEALER = ["Dealer_self", "Dealer_Hedging"];
const NOT_FOR_FINANCIALS = new Set(["debt_to_equity", "current_ratio", "fcf_yield", "gross_margin"]);
const DEBT_TYPES = ["ShortTermBorrowings", "ShortTermNotesAndBillsPayable", "LongtermBorrowings", "BondsPayable", "LongtermLiabilitiesCurrentPortion"];
const SECTION_NAMES = {technical: "技術", fundamental: "財務", chip: "籌碼"};

class RateLimited extends Error {}

/* ------------------------------------------------------------ helpers */

const isNum = v => typeof v === "number" && isFinite(v);
const num = v => { const f = typeof v === "string" ? parseFloat(v) : v; return isNum(f) ? f : null; };
const round = (v, d) => Math.round(v * 10 ** d) / 10 ** d;
const valid = a => a.filter(isNum);
function lastv(a, back = 0) { const v = valid(a); return v.length > back ? v[v.length - 1 - back] : null; }
function ret(close, n) {
  const c = valid(close);
  return c.length > n && c[c.length - 1 - n] > 0 ? c[c.length - 1] / c[c.length - 1 - n] - 1 : null;
}
const mean = a => a.length ? a.reduce((s, x) => s + x, 0) / a.length : NaN;
const isoDay = d => new Date(d).toISOString().slice(0, 10);
const daysAgo = (n, today = new Date()) => isoDay(today.getTime() - n * 864e5);

function ramp(v, bad, good) {
  if (!isNum(v) || bad === good) return null;
  return Math.min(Math.max((v - bad) / (good - bad), 0), 1);
}
function rp(spec, key, v) {
  if (!(key in spec)) return null;
  const c = spec[key] || {};
  return ramp(v, +(c.bad ?? 0), +(c.good ?? 1));
}
function weighted(parts, spec) {
  const keys = Object.keys(parts).filter(k => k in spec);
  const w = k => +((spec[k] || {}).weight ?? 1);
  const total = keys.reduce((s, k) => s + w(k), 0);
  const got = keys.filter(k => parts[k] != null);
  const sw = got.reduce((s, k) => s + w(k), 0);
  if (!sw) return [null, 0];
  return [round(100 * got.reduce((s, k) => s + w(k) * parts[k], 0) / sw, 1), total ? round(sw / total, 2) : 0];
}

/* ------------------------------------------------------------ indicators(對應 indicators.py) */

function sma(a, n) {
  const out = new Array(a.length).fill(null);
  let s = 0;
  for (let i = 0; i < a.length; i++) {
    s += a[i];
    if (i >= n) s -= a[i - n];
    if (i >= n - 1) out[i] = s / n;
  }
  return out;
}

// pandas ewm(adjust=False, min_periods=n):從第一個有效值開始遞迴,有效值滿 n 個才輸出
function ewm(a, alpha, minPeriods) {
  const out = new Array(a.length).fill(null);
  let y = null, cnt = 0;
  for (let i = 0; i < a.length; i++) {
    const x = a[i];
    if (isNum(x)) { y = y == null ? x : alpha * x + (1 - alpha) * y; cnt++; }
    if (y != null && cnt >= minPeriods) out[i] = y;
  }
  return out;
}
const ema = (a, n) => ewm(a, 2 / (n + 1), n);

function rsi(close, n = 14) {
  const gain = close.map((c, i) => i ? Math.max(c - close[i - 1], 0) : null);
  const loss = close.map((c, i) => i ? Math.max(close[i - 1] - c, 0) : null);
  const g = ewm(gain, 1 / n, n), l = ewm(loss, 1 / n, n);
  return g.map((gv, i) => gv == null ? null : l[i] === 0 ? 100 : 100 - 100 / (1 + gv / l[i]));
}

function macd(close, fast = 12, slow = 26, signal = 9) {
  const f = ema(close, fast), s = ema(close, slow);
  const line = f.map((v, i) => v == null || s[i] == null ? null : v - s[i]);
  const sig = ewm(line, 2 / (signal + 1), signal);
  return [line, sig, line.map((v, i) => v == null || sig[i] == null ? null : v - sig[i])];
}

function kd(high, low, close, n = 9) {
  const K = [], D = [];
  let k = 50, d = 50;
  for (let i = 0; i < close.length; i++) {
    if (i < n - 1) { K.push(null); D.push(null); continue; }
    const lo = Math.min(...low.slice(i - n + 1, i + 1)), hi = Math.max(...high.slice(i - n + 1, i + 1));
    const rsv = hi !== lo ? (close[i] - lo) / (hi - lo) * 100 : 50;
    k = k * 2 / 3 + rsv / 3; d = d * 2 / 3 + k / 3;
    K.push(k); D.push(d);
  }
  return [K, D];
}

function crossedUp(a, b, within) {
  const diff = a.map((v, i) => v == null || b[i] == null ? null : v - b[i]).filter(isNum);
  if (diff.length < within + 1 || diff[diff.length - 1] <= 0) return false;
  return diff.slice(-(within + 1), -1).some(x => x <= 0);
}

/* ------------------------------------------------------------ technical(對應 scoring.technical) */

function rsiScore(v) {
  if (v == null) return null;
  if (v < 30) return 0;
  if (v < 40) return 0.2;
  if (v < 55) return 0.4 + 0.6 * (v - 40) / 15;
  if (v <= 70) return 1;
  if (v <= 80) return 1 - 0.5 * (v - 70) / 10;
  return 0.2;
}

/** bars: [{date, close, high, low, volume}] 由舊到新;benchClose: 大盤收盤價陣列 */
function technical(bars, benchClose, spec) {
  bars = bars.filter(b => isNum(b.close));
  const close = bars.map(b => b.close), high = bars.map(b => b.high), low = bars.map(b => b.low);
  const vol = bars.map(b => isNum(b.volume) ? b.volume : 0);
  const out = {bars: bars.length, metrics: {}, parts: {}, signals: [], score: null, coverage: 0};
  if (bars.length < MIN_BARS) { out.signals.push("歷史資料不足"); return out; }

  const price = close[close.length - 1];
  const ma = {};
  for (const n of [20, 60, 120, 240]) ma[n] = lastv(sma(close, n));
  const ma60 = sma(close, 60);
  const ma60_20 = lastv(ma60, 20);
  const slope = ma60_20 ? lastv(ma60) / ma60_20 - 1 : null;
  const r = lastv(rsi(close));
  const [line, sig, hist] = macd(close);
  const [K, D] = kd(high, low, close);
  const kv = lastv(K), dv = lastv(D);
  const hi52 = Math.max(...high.slice(-252));
  const tr = close.map((c, i) => i ? Math.max(high[i] - low[i], Math.abs(high[i] - close[i - 1]), Math.abs(low[i] - close[i - 1])) : high[i] - low[i]);
  const atr = lastv(ewm(tr, 1 / 14, 14));                     // Wilder ATR(14)
  const offHigh = hi52 > 0 ? 1 - price / hi52 : null;
  const v5 = mean(vol.slice(-5)), v60 = mean(vol.slice(-60));
  const volRatio = v60 > 0 ? v5 / v60 : null;
  const ret126 = ret(close, 126);
  let rel = null;
  if (benchClose && valid(benchClose).length > 63) {
    const r63 = ret(close, 63), b63 = ret(benchClose, 63);
    rel = r63 == null || b63 == null ? null : r63 - b63;
  }
  const checks = [
    ma[20] != null && price > ma[20],
    ma[20] != null && ma[60] != null && ma[20] > ma[60],
    ma[60] != null && ma[120] != null && ma[60] > ma[120],
    slope != null && slope > 0,
  ];
  const h0 = lastv(hist), h3 = lastv(hist, 3);
  const macdS = h0 == null ? null : h0 > 0 ? (h3 != null && h0 > h3 ? 1 : 0.6) : (h3 != null && h0 > h3 ? 0.3 : 0);
  const kdS = kv == null || dv == null ? null : kv > dv ? (kv >= 85 ? 0.6 : 1) : (kv < 20 ? 0.4 : 0.1);
  const all = {
    trend: checks.filter(Boolean).length / 4,
    momentum: rp(spec, "momentum", ret126),
    rel_strength: rp(spec, "rel_strength", rel),
    rsi: rsiScore(r), macd: macdS, kd: kdS,
    high_52w: rp(spec, "high_52w", offHigh),
    volume: rp(spec, "volume", volRatio),
  };
  const parts = {};
  for (const [k, v] of Object.entries(all)) if (k in spec) parts[k] = v == null ? null : round(v, 3);
  [out.score, out.coverage] = weighted(parts, spec);
  out.parts = parts;
  const turn = mean(bars.slice(-20).map(b => b.close * (isNum(b.volume) ? b.volume : 0)));
  out.metrics = {
    price: round(price, 2), change_1d: ret(close, 1), ret_1m: ret(close, 21), ret_3m: ret(close, 63), ret_6m: ret126,
    rel_3m: rel, ma20: ma[20], ma60: ma[60], ma120: ma[120], ma240: ma[240],
    rsi: r, k: kv, d: dv, macd_hist: h0, off_52w_high: offHigh, high_52w: hi52, atr, vol_ratio: volRatio, avg_turnover: turn,
  };
  const s = out.signals;
  if (checks.every(Boolean)) s.push("均線多頭排列");
  else if (ma[60] != null && price < ma[60]) s.push("跌破季線");
  if (crossedUp(line, sig, 5)) s.push("MACD 黃金交叉");
  if (crossedUp(K, D, 3)) s.push("KD 黃金交叉");
  if (offHigh != null && offHigh <= 0.03) s.push("接近 52 週新高");
  if (volRatio != null && volRatio >= 1.5) s.push("量增");
  if (r != null && r >= 80) s.push("RSI 過熱");
  if (rel != null && rel >= 0.10) s.push("強於大盤");
  return out;
}

/* ------------------------------------------------------------ 進出場點位(對應 levels.py) */

function tick(p, market) {
  if (market !== "tw") return 0.01;
  for (const [lim, t] of [[10, 0.01], [50, 0.05], [100, 0.1], [500, 0.5], [1000, 1]]) if (p < lim) return t;
  return 5;
}
function roundPrice(v, market, mode = "near") {
  const t = tick(v, market), x = v / t;
  const n = mode === "down" ? Math.floor(x + 1e-9) : mode === "up" ? Math.ceil(x - 1e-9) : Math.round(x);
  return Math.round(n * t * 100) / 100;
}
function levels(m, market) {
  const {price: p, ma20, ma60, atr} = m || {};
  if ([p, ma20, ma60, atr].some(v => v == null) || atr <= 0) return null;
  const lo = roundPrice(ma20 - 0.5 * atr, market, "down"), hi = roundPrice(ma20 + 0.5 * atr, market, "up");
  const stop = roundPrice(ma20 - 2 * atr, market, "down"), target = roundPrice(ma20 + 2 * (2 * atr), market, "up");
  const entry = roundPrice(ma20, market), hi52 = m.high_52w;
  let status, note;
  if (p < ma60 || ma20 < ma60) { status = "weak"; note = `趨勢偏弱(股價或月線在季線 ${roundPrice(ma60, market)} 之下),暫不建議進場`; }
  else if (p > hi) { status = "wait"; note = `可買進;現價高於進場區間 ${((p / hi - 1) * 100).toFixed(1)}%,追價風險較高,建議分批`; }
  else if (p >= lo) { status = "buy"; note = "現價位於進場區間,可分批進場"; }
  else { status = "below"; note = "可買進;現價低於月線但仍在季線之上,留意停損"; }
  return {entry, entry_low: lo, entry_high: hi, stop, target,
          resistance: hi52 && entry < hi52 && hi52 < target ? roundPrice(hi52, market) : null,
          status, note, risk_now: p > stop ? (p - stop) / p : null};
}

/* ------------------------------------------------------------ fundamental(對應 scoring.fundamental) */

function fundamental(m, spec, financial, sector = "", industry = "") {
  const out = {metrics: {}, parts: {}, score: null, coverage: 0, sector, industry, financial: !!financial};
  if (!m) return out;
  const parts = {};
  for (const [key, c] of Object.entries(spec)) {
    if (financial && NOT_FOR_FINANCIALS.has(key)) continue;
    const v = m[key];
    if (key === "pe" && v == null && m.eps != null && m.eps <= 0) { parts[key] = 0; continue; }
    const s = ramp(v, +(c.bad ?? 0), +(c.good ?? 1));
    parts[key] = s == null ? null : round(s, 3);
  }
  const used = Object.fromEntries(Object.entries(spec).filter(([k]) => k in parts));
  [out.score, out.coverage] = weighted(parts, used);
  out.metrics = m; out.parts = parts;
  return out;
}

/** 台股財務指標(近四季 TTM),欄位與 Yahoo 版 fundamental_metrics 相同 */
function twMetrics({income, balance, cashflow, per, holding, price}) {
  const by = rows => {
    const o = {};
    for (const r of rows || []) (o[r.date] ||= {})[r.type] = num(r.value);
    return o;
  };
  const inc = by(income), bs = by(balance), cf = by(cashflow);
  const qs = Object.keys(inc).sort();
  const yearAgo = d => (+d.slice(0, 4) - 1) + d.slice(4);
  const ni = q => inc[q] ? (inc[q].EquityAttributableToOwnersOfParent ?? inc[q].IncomeAfterTaxes ?? inc[q].IncomeAfterTax ?? null) : null;
  const last4 = qs.slice(-4);
  const ttm = f => {
    if (last4.length < 4 || !(last4[0] > yearAgo(last4[3]))) return null;   // 必須是連續四季
    const v = last4.map(q => inc[q] ? f(q) : null);
    return v.every(isNum) ? v.reduce((s, x) => s + x, 0) : null;
  };
  const get = t => q => inc[q][t] ?? null;
  const q = qs[qs.length - 1];
  const m = {};
  const revT = ttm(get("Revenue")), niT = ttm(ni);
  const bq = Object.keys(bs).sort().pop();
  const b = bq ? bs[bq] : {};
  const equity = b.EquityAttributableToOwnersOfParent ?? b.Equity ?? null;
  m.roe = niT != null && equity > 0 ? niT / equity : null;
  const opT = ttm(get("OperatingIncome")), gpT = ttm(get("GrossProfit"));
  m.operating_margin = opT != null && revT > 0 ? opT / revT : null;
  m.gross_margin = gpT != null && revT > 0 ? gpT / revT : null;
  const qa = q ? yearAgo(q) : null;
  const rev0 = q ? inc[q].Revenue : null, rev1 = qa && inc[qa] ? inc[qa].Revenue : null;
  m.revenue_growth = isNum(rev0) && rev1 > 0 ? rev0 / rev1 - 1 : null;
  const n0 = q ? ni(q) : null, n1 = qa ? ni(qa) : null;
  m.earnings_growth = isNum(n0) && n1 > 0 ? n0 / n1 - 1 : null;
  const epsT = ttm(get("EPS"));
  m.eps = epsT;
  if (bq) {
    const debt = DEBT_TYPES.reduce((s, t) => s + (b[t] || 0), 0);
    m.debt_to_equity = equity > 0 && b.Liabilities != null ? debt / (b.Equity ?? equity) * 100 : null;
    m.current_ratio = b.CurrentAssets != null && b.CurrentLiabilities > 0 ? b.CurrentAssets / b.CurrentLiabilities : null;
  } else { m.debt_to_equity = null; m.current_ratio = null; }
  // 現金流量表是年初至今累計:TTM = 今年累計 + 去年全年 − 去年同期累計
  const cq = Object.keys(cf).sort().pop();
  const cfTTM = t => {
    if (!cq) return null;
    const y = +cq.slice(0, 4), cur = cf[cq][t];
    if (cq.endsWith("-12-31")) return cur ?? null;
    const fy = cf[`${y - 1}-12-31`]?.[t], prev = cf[yearAgo(cq)]?.[t];
    return isNum(cur) && isNum(fy) && isNum(prev) ? cur + fy - prev : null;
  };
  const cfo = cfTTM("CashFlowsFromOperatingActivities"), capex = cfTTM("PropertyAndPlantAndEquipment");
  const shares = num((holding || []).slice(-1)[0]?.NumberOfSharesIssued);
  const mcap = shares && price ? shares * price : null;
  m.market_cap = mcap;
  m.fcf_yield = cfo != null && mcap ? (cfo + (capex || 0)) / mcap : null;
  m.pe = epsT > 0 && price ? price / epsT : null;
  m.peg = m.pe != null && m.earnings_growth != null && m.earnings_growth > 0 ? m.pe / (m.earnings_growth * 100) : null;
  const p = (per || []).slice(-1)[0];
  const dy = p ? num(p.dividend_yield) : null;
  m.dividend_yield = dy != null && dy >= 0 ? dy / 100 : null;
  m.pb = p ? num(p.PBR) || null : null;
  m.period = q || "";
  return m;
}

/** 美股:us_fundamentals.json 的指標,用即時股價重算本益比、PEG、殖利率 */
function usMetrics(entry, price) {
  if (!entry || !entry.m) return null;
  const m = {...entry.m};
  if (m.eps != null && price) m.pe = m.eps > 0 ? price / m.eps : null;
  m.peg = m.pe != null && m.earnings_growth != null && m.earnings_growth > 0 ? m.pe / (m.earnings_growth * 100) : null;
  if (entry.dr != null && price) m.dividend_yield = entry.dr / price;
  if (entry.p && m.market_cap && price) m.market_cap = m.market_cap * price / entry.p;
  return m;
}

/* ------------------------------------------------------------ chip(對應 chips.chip) */

function dailyFlows(inst) {
  const by = {};
  for (const r of inst || []) {
    const g = FOREIGN.includes(r.name) ? "foreign" : TRUST.includes(r.name) ? "trust" : DEALER.includes(r.name) ? "dealer" : null;
    const o = by[r.date] ||= {date: r.date, foreign: 0, trust: 0, dealer: 0};
    if (g) o[g] += (+r.buy || 0) - (+r.sell || 0);
  }
  return Object.values(by).sort((a, b) => a.date.localeCompare(b.date)).map(o => ({...o, total: o.foreign + o.trust + o.dealer}));
}
function streak(a) { let n = 0; for (let i = a.length - 1; i >= 0 && a[i] > 0; i--) n++; return n; }

function chip(raw, volumes, spec) {
  const out = {metrics: {}, parts: {}, signals: [], score: null, coverage: 0};
  if (!raw || !spec || !Object.keys(spec).length) return out;
  const flows = dailyFlows(raw.inst).slice(-WINDOW);
  const sum = (a, k) => a.reduce((s, x) => s + x[k], 0);
  const vv = valid(volumes || []);
  const vol = flows.length && vv.length ? vv.slice(-flows.length).reduce((s, x) => s + x, 0) : null;
  const m = {};
  if (flows.length >= 5) {
    m.foreign_net_lots = Math.round(sum(flows, "foreign") / 1000);
    m.trust_net_lots = Math.round(sum(flows, "trust") / 1000);
    m.dealer_net_lots = Math.round(sum(flows, "dealer") / 1000);
    if (vol) { m.foreign_net = sum(flows, "foreign") / vol; m.trust_net = sum(flows, "trust") / vol; }
    m.inst_buy_days = flows.slice(-STREAK_WINDOW).filter(f => f.total > 0).length;
    m.foreign_streak = streak(flows.map(f => f.foreign));
    m.trust_streak = streak(flows.map(f => f.trust));
    m.days = flows.length;
  }
  const hold = [...(raw.holding || [])].sort((a, b) => a.date.localeCompare(b.date));
  const ratios = hold.map(r => num(r.ForeignInvestmentSharesRatio)).filter(isNum);
  if (ratios.length >= 5) {
    const base = ratios.length > WINDOW ? ratios[ratios.length - WINDOW - 1] : ratios[0];
    m.foreign_holding = ratios[ratios.length - 1] - base;
    m.foreign_holding_pct = ratios[ratios.length - 1];
  }
  const mar = [...(raw.margin || [])].sort((a, b) => a.date.localeCompare(b.date));
  const bal = mar.map(r => num(r.MarginPurchaseTodayBalance)).filter(isNum);
  if (bal.length >= 5) {
    const base = bal.length > WINDOW ? bal[bal.length - WINDOW - 1] : bal[0];
    m.margin_balance_lots = Math.trunc(bal[bal.length - 1]);
    if (base >= 100) m.margin_change = bal[bal.length - 1] / base - 1;
  }
  const parts = {};
  for (const [k, c] of Object.entries(spec)) {
    const s = ramp(m[k] ?? null, +(c.bad ?? 0), +(c.good ?? 1));
    parts[k] = s == null ? null : round(s, 3);
  }
  [out.score, out.coverage] = weighted(parts, spec);
  out.parts = parts; out.metrics = m;
  const sg = out.signals;
  if ((m.foreign_streak || 0) >= 3) sg.push(`外資連買 ${m.foreign_streak} 日`);
  if ((m.trust_streak || 0) >= 3) sg.push(`投信連買 ${m.trust_streak} 日`);
  if (flows.length >= 5 && sum(flows.slice(-5), "foreign") > 0 && sum(flows.slice(-5), "trust") > 0) sg.push("土洋同買");
  if (m.margin_change != null && m.margin_change >= 0.15) sg.push("融資大增");
  if ((m.foreign_net || 0) <= -0.05) sg.push("外資大賣");
  return out;
}

/* ------------------------------------------------------------ filters / composite / diagnosis */

function checkFilters(tech, fund, market, filters) {
  const why = [], tm = tech.metrics || {}, fm = fund.metrics || {};
  if (tech.score == null) why.push("技術資料不足");
  if (fund.score == null || (fund.coverage || 0) < 0.5) why.push("財務資料不足");
  const t = tm.avg_turnover;
  if (market.min_avg_turnover && t != null && t < market.min_avg_turnover) why.push("成交金額不足");
  if (filters.min_roe != null && fm.roe != null && fm.roe < +filters.min_roe) why.push(`ROE < ${Math.round(+filters.min_roe * 100)}%`);
  if (filters.require_positive_eps && fm.eps != null && fm.eps <= 0) why.push("虧損(EPS ≤ 0)");
  if (filters.max_debt_to_equity && fm.debt_to_equity != null && !fund.financial && fm.debt_to_equity > +filters.max_debt_to_equity) why.push("負債比過高");
  const n = +(filters.above_ma || 0);
  if (n && tm[`ma${n}`] != null && tm.price != null && tm.price < tm[`ma${n}`]) why.push(`股價在 MA${n} 之下`);
  return why;
}

function composite(scores, weights) {
  if (scores.technical == null || scores.fundamental == null) return null;
  const got = Object.entries(weights).filter(([k, w]) => w > 0 && scores[k] != null);
  return round(got.reduce((s, [k, w]) => s + w * scores[k], 0) / got.reduce((s, [, w]) => s + w, 0), 1);
}

const LABELS = {
  trend: ["均線排列", "technical", "", "trend"], momentum: ["6 個月漲幅", "technical", "ret_6m", "pct"],
  rel_strength: ["3 個月相對大盤", "technical", "rel_3m", "pct"], rsi: ["RSI(14)", "technical", "rsi", "int"],
  macd: ["MACD 柱狀體", "technical", "macd_hist", "sign"], kd: ["KD 指標", "technical", "k", "kd"],
  high_52w: ["距 52 週高點", "technical", "off_52w_high", "neg_pct"], volume: ["量能(5 日 / 60 日均量)", "technical", "vol_ratio", "x"],
  roe: ["ROE", "fundamental", "roe", "pct0"], operating_margin: ["營業利益率", "fundamental", "operating_margin", "pct0"],
  gross_margin: ["毛利率", "fundamental", "gross_margin", "pct0"], revenue_growth: ["營收年增率", "fundamental", "revenue_growth", "pct"],
  earnings_growth: ["盈餘年增率", "fundamental", "earnings_growth", "pct"], debt_to_equity: ["負債 / 股東權益", "fundamental", "debt_to_equity", "pp"],
  current_ratio: ["流動比率", "fundamental", "current_ratio", "x"], fcf_yield: ["自由現金流殖利率", "fundamental", "fcf_yield", "pct0"],
  pe: ["本益比", "fundamental", "pe", "num"], peg: ["PEG", "fundamental", "peg", "num"],
  dividend_yield: ["現金殖利率", "fundamental", "dividend_yield", "pct0"],
  foreign_net: ["外資 20 日買賣超", "chip", "foreign_net_lots", "lots"], trust_net: ["投信 20 日買賣超", "chip", "trust_net_lots", "lots"],
  inst_buy_days: ["近 10 日法人買超天數", "chip", "inst_buy_days", "days"], foreign_holding: ["外資持股比例變化", "chip", "foreign_holding", "ppt"],
  margin_change: ["融資餘額 20 日變化", "chip", "margin_change", "pct"],
};

function fmt(kind, v, sec) {
  if (kind === "trend") { const p = sec?.parts?.trend; return p == null ? "—" : `${Math.round(p * 4)}/4 項多頭條件`; }
  if (kind === "kd") { const m = sec?.metrics || {}; return m.k == null ? "—" : `K ${m.k.toFixed(0)} / D ${m.d.toFixed(0)}`; }
  if (v == null) return "—";
  switch (kind) {
    case "pct": return `${v * 100 >= 0 ? "+" : "-"}${Math.abs(v * 100).toFixed(1)}%`;
    case "pct0": return `${(v * 100).toFixed(1)}%`;
    case "neg_pct": return `-${(v * 100).toFixed(1)}%`;
    case "int": return v.toFixed(0);
    case "num": return v.toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2});
    case "sign": return v > 0 ? "翻正" : "為負";
    case "x": return `${v.toFixed(2)} 倍`;
    case "pp": return `${v.toFixed(0)}%`;
    case "ppt": return `${v >= 0 ? "+" : "-"}${Math.abs(v).toFixed(2)} 個百分點`;
    case "lots": return `${v >= 0 ? "+" : "-"}${Math.abs(v).toLocaleString("en-US", {maximumFractionDigits: 0})} 張`;
    case "days": return `${v} / 10 日`;
  }
  return String(v);
}

function items(row, specs, cond) {
  const out = [];
  for (const sk of ["technical", "fundamental", "chip"]) {
    const sec = row[sk] || {}, spec = specs[sk] || {};
    for (const [k, v] of Object.entries(sec.parts || {})) {
      if (v == null || !cond(v) || !(k in LABELS)) continue;
      const [label, , field, kind] = LABELS[k];
      out.push({key: k, section: SECTION_NAMES[sk], label, value: fmt(kind, (sec.metrics || {})[field] ?? null, sec),
                score: Math.round(v * 100), weight: +((spec[k] || {}).weight ?? 1)});
    }
  }
  return out;
}

function diagnoseRow(row, universe, marketName, minScore, specs) {
  const s = row.score, failed = row.excluded || [];
  const level = s == null ? "資料不足" : !failed.length && s >= minScore ? "績優股" : s >= minScore - 10 ? "觀察" : "不符合";
  const others = (universe || []).filter(r => r.score != null && r.symbol !== row.symbol).map(r => r.score);
  const pct = s != null && others.length ? Math.round(100 * others.filter(x => x < s).length / others.length) : null;
  const strengths = items(row, specs, v => v >= 0.75).sort((a, b) => b.weight - a.weight || b.score - a.score).slice(0, 5);
  const weaknesses = items(row, specs, v => v <= 0.3).sort((a, b) => b.weight - a.weight || a.score - b.score).slice(0, 5);
  const secs = ["technical", "fundamental", "chip"].filter(k => row[k]?.score != null).map(k => `${SECTION_NAMES[k]} ${row[k].score.toFixed(0)}`);
  let summary;
  if (level === "資料不足") summary = "價格或財務資料不足,無法評分。";
  else {
    summary = `綜合 ${s.toFixed(1)} 分(門檻 ${minScore});` + secs.join("、") + "。";
    if (pct != null) summary += `勝過${marketName}選股範圍內 ${pct}% 的股票。`;
    if (failed.length) summary += "未通過:" + failed.join("、") + "。";
    else if (level === "觀察") summary += `距門檻差 ${(minScore - s).toFixed(1)} 分。`;
  }
  return {level, summary, percentile: pct, strengths, weaknesses, failed};
}

/* ------------------------------------------------------------ 資料抓取 */

const memo = new Map();
function dataset(name, id, start, fetchFn = root.fetch?.bind(root)) {
  const url = `${API}?dataset=${name}&data_id=${encodeURIComponent(id)}&start_date=${start}`;
  if (!memo.has(url)) {
    const p = (async () => {
      let res, j = {};
      try { res = await fetchFn(url); } catch (e) { throw new Error("無法連線到資料來源(FinMind),請檢查網路後再試"); }
      try { j = await res.json(); } catch {}
      if (res.status === 402 || /upper limit/i.test(j.msg || "")) throw new RateLimited("資料來源的免費查詢次數已用完(每小時約 300 次),請約一小時後再試");
      if (j.status !== 200) throw new Error(`資料來源回應錯誤(${name}:${j.msg || res.status})`);
      return j.data || [];
    })();
    p.catch(() => memo.delete(url));
    memo.set(url, p);
  }
  return memo.get(url);
}

/** 台股日 K:依除權息參考價還原(與 Yahoo 還原價相近) */
function adjustTW(prices, dividends) {
  const bars = prices.filter(p => +p.close > 0).map(p => ({date: p.date, close: +p.close, high: +p.max, low: +p.min, volume: +p.Trading_Volume}));
  for (const d of dividends || []) {
    const f = +d.after_price / +d.before_price;
    if (!(f > 0 && f < 1.5) || f === 1) continue;
    for (const b of bars) if (b.date < d.date) { b.close *= f; b.high *= f; b.low *= f; }
  }
  return bars;
}
function adjustUS(prices) {
  return prices.filter(p => +p.Close > 0).map(p => {
    const f = (+p.Adj_Close || +p.Close) / +p.Close;
    return {date: p.date, close: +p.Close * f, high: +p.High * f, low: +p.Low * f, volume: +p.Volume};
  });
}

/**
 * 即時診斷一檔股票。
 * opts: {market: "tw"|"us", symbol, name, industry, cfg(網頁內嵌的設定), universe(該市場每日選股的 rows),
 *        marketName, useChip, usFundamentals(載入 us_fundamentals.json 的函式), today}
 */
async function diagnose(opts) {
  const {market, symbol, cfg} = opts;
  const mc = cfg.markets[market];
  const today = opts.today || new Date();
  const start = daysAgo(740, today);
  const id = symbol.replace(/\.TWO?$/, "");
  let bars, bench, fund, ch = null, name = opts.name || symbol, sector = "", industry = opts.industry || "", longName = "";
  if (market === "tw") {
    const useChip = opts.useChip !== false && (mc.weights.chip || 0) > 0 && Object.keys(mc.chip || {}).length;
    const cstart = daysAgo(50, today), fstart = daysAgo(800, today);
    const [px, div, ix, per, inc, bal, cf, inst, mar, hold] = await Promise.all([
      dataset("TaiwanStockPrice", id, start), dataset("TaiwanStockDividendResult", id, start),
      dataset("TaiwanStockPrice", "TAIEX", start), dataset("TaiwanStockPER", id, daysAgo(20, today)),
      dataset("TaiwanStockFinancialStatements", id, fstart), dataset("TaiwanStockBalanceSheet", id, daysAgo(200, today)),
      dataset("TaiwanStockCashFlowsStatement", id, fstart),
      useChip ? dataset("TaiwanStockInstitutionalInvestorsBuySell", id, cstart) : null,
      useChip ? dataset("TaiwanStockMarginPurchaseShortSale", id, cstart) : null,
      dataset("TaiwanStockShareholding", id, cstart),
    ]);
    bars = adjustTW(px, div);
    bench = ix.map(r => +r.close);
    const price = bars.length ? bars[bars.length - 1].close : null;
    const financial = /金融/.test(industry) || (!inc.some(r => r.type === "GrossProfit") && inc.some(r => r.type === "NetInterestIncome"));
    const m = inc.length ? twMetrics({income: inc, balance: bal, cashflow: cf, per, holding: hold, price}) : null;
    fund = fundamental(m, mc.fundamental, financial, financial ? "Financial Services" : "", industry);
    if (useChip) ch = chip({inst, margin: mar, holding: hold}, bars.map(b => b.volume), mc.chip);
  } else {
    const [px, ix, usf] = await Promise.all([
      dataset("USStockPrice", symbol, start), dataset("USStockPrice", "^GSPC", start), opts.usFundamentals ? opts.usFundamentals() : {},
    ]);
    bars = adjustUS(px);
    bench = ix.map(r => +r.Close);
    const e = (usf || {})[symbol];
    const price = bars.length ? bars[bars.length - 1].close : null;
    if (e) { name = opts.name && opts.name !== symbol ? opts.name : e.n || name; sector = e.s || ""; industry = e.i || ""; longName = e.ln || ""; }
    fund = fundamental(usMetrics(e, price), mc.fundamental, e && e.f, sector, industry);
  }
  if (!bars.length) throw new Error("查無股價資料(代號可能有誤,或已下市 / 暫停交易)");
  const tech = technical(bars, bench, mc.technical);
  const scores = {technical: tech.score, fundamental: fund.score};
  const row = {symbol, name, long_name: longName, sector: fund.sector || sector, industry: industry || fund.industry,
               technical: tech, fundamental: fund};
  if (ch) { scores.chip = ch.score; row.chip = ch; }
  row.score = composite(scores, mc.weights);
  row.excluded = checkFilters(tech, fund, {min_avg_turnover: mc.min_avg_turnover}, cfg.filters);
  row.levels = levels(tech.metrics, market);
  row.diagnosis = diagnoseRow(row, opts.universe, opts.marketName || mc.name, cfg.min_score,
                              {technical: mc.technical, fundamental: mc.fundamental, chip: mc.chip});
  row.date = bars[bars.length - 1].date;
  row.spark = bars.slice(-120).map(b => +b.close.toPrecision(4));   // 近 120 日收盤(網頁走勢圖用)
  row.live = true;
  return row;
}

const LIVE = {LABELS, fmt, diagnose, technical, levels, fundamental, chip, twMetrics, usMetrics, checkFilters, composite, diagnoseRow,
              sma, ema, rsi, macd, kd, crossedUp, adjustTW, adjustUS, dataset, RateLimited};
if (typeof module !== "undefined" && module.exports) module.exports = LIVE;
else root.LIVE = LIVE;
})(typeof window !== "undefined" ? window : globalThis);
