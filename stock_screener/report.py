"""Snapshot (JSON) and Markdown report for one screening run."""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

DISCLAIMER = "本報告由程式依公開資料與固定規則自動產生,僅供研究參考,不構成任何投資建議。"


def _clean(o):
    if isinstance(o, float):
        return None if math.isnan(o) or math.isinf(o) else round(o, 4)
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_clean(v) for v in o]
    return o


def build_snapshot(markets: list[dict], cfg, run_date: str, commentary: dict | None = None) -> dict:
    return _clean({
        "date": run_date,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "settings": {"top_n": cfg.top_n, "min_score": cfg.min_score,
                     "weights": {k: m.weights for k, m in cfg.markets.items()},
                     "filters": cfg.filters},
        "markets": markets,
        "commentary": commentary,
    })


def _pct(v, digits: int = 1) -> str:
    return "—" if v is None else f"{v * 100:+.{digits}f}%"


def _pct_plain(v, digits: int = 1) -> str:
    return "—" if v is None else f"{v * 100:.{digits}f}%"


SECTION = {"technical": "技術面", "fundamental": "財務面", "chip": "籌碼面"}


def _lots(v) -> str:
    return "—" if v is None else f"{v:+,.0f} 張"


def _num(v, digits: int = 1) -> str:
    return "—" if v is None else f"{v:,.{digits}f}"


def data_status_text(st: dict | None) -> str:
    """One line on how much data this market's run had, e.g.
    「資料狀態:價格 50/50、財務 49/50(最舊 2026-12-10,2 檔沿用舊資料)、籌碼 30/50」."""
    if not st:
        return ""
    n = st.get("stocks", 0)
    fund = f"財務 {st.get('fundamentals', 0)}/{n}"
    extra = []
    if st.get("fund_oldest"):
        extra.append(f"最舊 {st['fund_oldest']}")
    if st.get("fund_kept"):
        extra.append(f"{st['fund_kept']} 檔沿用舊資料")
    if extra:
        fund += "(" + ",".join(extra) + ")"
    parts = [f"價格 {st.get('prices', 0)}/{n}", fund]
    if st.get("chips") is not None:
        parts.append(f"籌碼 {st['chips']}/{n}")
    return "資料狀態:" + "、".join(parts)


def render_markdown(snap: dict) -> str:
    c = snap.get("commentary") or {}
    s = snap["settings"]
    lines = [
        f"# 台股 / 美股績優股精選 {snap['date']}",
        "",
        f"須通過必要條件且綜合分數 ≥ {s['min_score']:g},每個市場取前 {s['top_n']} 檔。",
        "",
    ]
    for m in snap["markets"]:
        rows = {r["symbol"]: r for r in m["rows"]}
        w = m.get("weights") or {}
        has_chip = w.get("chip", 0) > 0
        lines += [f"## {m['name']}", "",
                  "綜合分數 = " + " + ".join(f"{SECTION[k]} × {v:g}" for k, v in w.items() if v > 0), ""]
        if m.get("benchmark_ret_3m") is not None:
            lines += [f"大盤({m['benchmark']})近 3 個月 {_pct(m['benchmark_ret_3m'])}", ""]
        status = (m.get("data_status") or {}).get("text") or data_status_text(m.get("data_status"))
        if status:
            lines += [status, ""]
        if (c.get("markets") or {}).get(m["key"]):
            lines += [f"> {c['markets'][m['key']]}", ""]
        if not m["picks"]:
            lines += ["本次沒有股票同時通過必要條件與分數門檻。", ""]
        else:
            chip_h = (" 籌碼 | 外資 20 日 | 投信 20 日 |", "---:|---:|---:|") if has_chip else ("", "")
            lines += [
                f"| # | 代號 | 名稱 | 綜合 | 技術 | 財務 |{chip_h[0]} 股價 | 6 個月 | ROE | 營收年增 | 本益比 | 殖利率 | 訊號 |",
                f"|---:|---|---|---:|---:|---:|{chip_h[1]}---:|---:|---:|---:|---:|---:|---|",
            ]
            for i, sym in enumerate(m["picks"], 1):
                r = rows[sym]
                t, f = r["technical"]["metrics"], r["fundamental"]["metrics"]
                ch = r.get("chip") or {}
                cm = ch.get("metrics") or {}
                chip_c = (f" {_num(ch.get('score'))} | {_lots(cm.get('foreign_net_lots'))} | {_lots(cm.get('trust_net_lots'))} |"
                          if has_chip else "")
                sig = r["technical"]["signals"] + ch.get("signals", [])
                lines.append(
                    f"| {i} | {sym} | {r['name']} | **{_num(r['score'])}** | {_num(r['technical']['score'])} | "
                    f"{_num(r['fundamental']['score'])} |{chip_c} {_num(t.get('price'), 2)} | {_pct(t.get('ret_6m'))} | "
                    f"{_pct_plain(f.get('roe'))} | {_pct(f.get('revenue_growth'))} | {_num(f.get('pe'))} | "
                    f"{_pct_plain(f.get('dividend_yield'), 2)} | {'、'.join(sig) or '—'} |"
                )
            lines.append("")
            lv_rows = [(sym, rows[sym].get("levels")) for sym in m["picks"] if rows[sym].get("levels")]
            if lv_rows:
                lines += ["**建議進出場點位**(進場區間 = 月線 ± 0.5 ATR、停損 = 月線 − 2 ATR(收盤跌破出場)、參考目標 = 風險報酬比 1:2;不必等拉回,點位當作風險參考)", "",
                          "| 代號 | 名稱 | 現價 | 進場區間 | 停損 | 目標 | 狀態 |", "|---|---|---:|---:|---:|---:|---|"]
                for sym, lv in lv_rows:
                    lines.append(f"| {sym} | {rows[sym]['name']} | {_num(rows[sym]['technical']['metrics'].get('price'), 2)} | "
                                 f"{lv['entry_low']:g}–{lv['entry_high']:g} | {lv['stop']:g} | {lv['target']:g} | {lv['note']} |")
                lines.append("")
            nw_rows = [(sym, rows[sym]["news"]) for sym in m["picks"] if rows[sym].get("news")]
            if nw_rows:
                d = nw_rows[0][1]["days"]
                lines += [f"**消息面**(Google News 近 {d} 日新聞標題正負面;參考評比,不計入綜合分數)", "",
                          "| 代號 | 名稱 | 消息面 | 新聞數(正 / 負) | 最新重點標題 |", "|---|---|---:|---:|---|"]
                for sym, nw in nw_rows:
                    head = next((x for x in nw["items"] if x["s"]), (nw["items"] or [None])[0])
                    title = head["title"].replace("|", "/") if head else "—"
                    lines.append(f"| {sym} | {rows[sym]['name']} | {nw['label']} {_num(nw['score'], 0)} | "
                                 f"{nw['count']}({nw['pos']} / {nw['neg']}) | {title} |")
                lines.append("")
            notes = [(sym, (c.get("picks") or {}).get(sym)) for sym in m["picks"]]
            if any(n for _, n in notes):
                lines += ["**AI 點評**", ""]
                lines += [f"- **{sym} {rows[sym]['name']}**:{n}" for sym, n in notes if n]
                lines.append("")
        near = [r for r in m["rows"] if not r["pick"] and r["score"] is not None][:5]
        if near:
            lines += ["<details><summary>未入選的高分股(前 5)</summary>", ""]
            for r in near:
                why = "、".join(r["excluded"]) or f"綜合分數未達門檻或名額已滿"
                lines.append(f"- {r['symbol']} {r['name']}:{_num(r['score'])} 分 — {why}")
            lines += ["", "</details>", ""]
    lines += ["---", "", f"*{DISCLAIMER}*", ""]
    return "\n".join(lines)


def _picks_of(snap: dict) -> dict[str, list[dict]]:
    out = {}
    for m in snap.get("markets", []):
        rows = {r["symbol"]: r for r in m.get("rows", [])}
        out[m["key"]] = [{"symbol": s, "name": rows.get(s, {}).get("name", s), "score": rows.get(s, {}).get("score")}
                         for s in m.get("picks", [])]
    return out


def _first_published(snap: dict, path: Path) -> dict:
    """The picks of the first run that wrote this date's report. A same-day rerun keeps them, so
    performance tracking (track.py) follows what was published first, not the latest rerun."""
    first = {"generated_at": snap.get("generated_at"), "picks": _picks_of(snap)}
    if not path.exists():
        return first
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return first
    prev = old.get("first_published") or {"generated_at": old.get("generated_at"), "picks": _picks_of(old)}
    # markets the first run did not cover (e.g. it ran with --market tw) come from this run
    return {"generated_at": prev.get("generated_at"), "picks": {**first["picks"], **(prev.get("picks") or {})}}


def write_reports(snap: dict, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    js = out_dir / f"{snap['date']}.json"
    md = out_dir / f"{snap['date']}.md"
    snap = {**snap, "first_published": _first_published(snap, js)}
    text = json.dumps(snap, ensure_ascii=False, indent=1)
    js.write_text(text, encoding="utf-8")
    (out_dir / "latest.json").write_text(text, encoding="utf-8")
    md.write_text(render_markdown(snap), encoding="utf-8")
    return js, md


def load_latest(out_dir: Path) -> dict | None:
    p = out_dir / "latest.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def history(out_dir: Path, limit: int = 30) -> list[dict]:
    """Past runs' picks, newest first: ``[{"date", "picks": {market: [symbols]}, "names": {symbol: name}}]``."""
    out = []
    for p in sorted(out_dir.glob("????-??-??.json"), reverse=True)[:limit]:
        try:
            snap = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        names = {r["symbol"]: r.get("name") or r["symbol"] for m in snap["markets"] for r in m.get("rows", []) if r["symbol"] in m["picks"]}
        out.append({"date": snap["date"], "picks": {m["key"]: m["picks"] for m in snap["markets"]}, "names": names})
    return out
