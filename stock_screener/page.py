"""Static page (``site/stocks/index.html``): data embedded, so it works offline and on GitHub Pages.

The 個股診斷 tab runs ``live.js`` in the visitor's browser: it fetches prices, statements and chip data
from FinMind's public API (no key, CORS allowed) and scores them with the same rules as the Python
screener. US fundamentals come from ``us_fundamentals.json``, written next to the page.
"""

from __future__ import annotations

import json
from pathlib import Path

from .report import history

TEMPLATE = Path(__file__).with_name("template.html")
LIVE_JS = Path(__file__).with_name("live.js")
STATIC = Path(__file__).with_name("static")      # App(PWA)檔案:manifest、service worker、圖示


def _js(o) -> str:
    return json.dumps(o, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def page_config(cfg) -> dict:
    """The parts of the config the in-browser diagnosis needs."""
    if cfg is None:
        return {}
    return {"min_score": cfg.min_score, "filters": cfg.filters,
            "markets": {k: {"name": m.name, "weights": m.weights, "technical": m.technical, "fundamental": m.fundamental,
                            "chip": m.chip, "min_avg_turnover": m.min_avg_turnover} for k, m in cfg.markets.items()}}


def compact_vibe(v: dict | None) -> dict | None:
    """績優股回測(vibe.json)→ 網頁用的精簡版:所有策略共用一條日期軸與 0050 曲線,每個策略只留累積報酬數列。"""
    if not v or not v.get("strategies"):
        return None
    base = v["strategies"][0]["curve"]
    dates = [c[0] for c in base]
    out = {k: v.get(k) for k in ("engine", "generated_at", "start", "end", "months", "universe", "top_n", "min_score", "rules")}
    out["dates"], out["bench"], out["strategies"] = dates, [c[2] for c in base], []
    for s in v["strategies"]:
        got, last, port = {c[0]: c[1] for c in s["curve"]}, 0.0, []
        for d in dates:
            last = got.get(d, last)
            port.append(last)
        out["strategies"].append({k: s.get(k) for k in ("name", "weights", "metrics", "simple", "ic", "months")} | {"port": port})
    return out


def render_page(snapshot: dict | None, past: list[dict] | None = None, diagnoses: dict | None = None,
                tw_list: list | None = None, aliases: dict | None = None, repo: str = "",
                us_list: list | None = None, config: dict | None = None, sectors: dict | None = None,
                track: dict | None = None, videos: dict | None = None, vibe: dict | None = None) -> str:
    html = TEMPLATE.read_text(encoding="utf-8")
    for key, val in (("/*__DATA__*/null", snapshot), ("/*__HISTORY__*/[]", past or []),
                     ("/*__DIAG__*/{}", diagnoses or {}), ("/*__TWLIST__*/[]", tw_list or []),
                     ("/*__ALIASES__*/{}", aliases or {}), ('/*__REPO__*/""', repo or ""),
                     ("/*__USLIST__*/[]", us_list or []), ("/*__CONFIG__*/{}", config or {}),
                     ("/*__SECTORS__*/null", sectors if sectors and sectors.get("markets") else None),
                     ("/*__TRACK__*/null", track if track and track.get("markets") else None),
                     ("/*__VIDEOS__*/{}", videos or {}), ("/*__VIBE__*/null", compact_vibe(vibe))):
        html = html.replace(key, _js(val), 1)
    return html.replace("/*__LIVE__*/", LIVE_JS.read_text(encoding="utf-8").replace("</", "<\\/"), 1)


def write_site(snapshot: dict | None, out_dir: Path, reports_dir: Path | None = None, diagnoses: dict | None = None,
               tw_list: list | None = None, repo: str = "", aliases: dict | None = None,
               us_store: dict | None = None, cfg=None, video: bool = False) -> Path:
    """``tw_list``, ``us_store`` and ``aliases`` let the page turn names into codes for the 個股診斷 tab."""
    from .usfund import page_list

    out_dir.mkdir(parents=True, exist_ok=True)
    past = history(reports_dir) if reports_dir and reports_dir.exists() else []
    page = out_dir / "index.html"
    tw = [s[:4] for s in (tw_list or [])]
    us_store = us_store or {"stocks": {}}
    from .sectors import load as load_sectors

    from .track import FILE, load as load_track

    from .sectors import TW_MERGE, US_SECTORS

    sectors = load_sectors(reports_dir / "sectors.json") if reports_dir else None
    if sectors:                                      # 個股的產業名稱 → 產業排名的名稱(找同業平均用)
        sectors = {**sectors, "alias": {**TW_MERGE, **US_SECTORS}}
    track = load_track(reports_dir / FILE) if reports_dir else None
    from .vibe import FILE as VIBE_FILE, load as load_vibe

    vibe = load_vibe(reports_dir.parent / "backtest" / VIBE_FILE) if reports_dir else None   # 績優股回測(vibe-backtest)
    videos = {}
    if video:                                        # 精選股影片(需要 ffmpeg 與中文字型;沒有時略過)
        from .video import make_videos

        owner, _, name = (repo or "").partition("/")
        videos = make_videos(snapshot, out_dir, f"{owner}.github.io/{name}" if owner and name else "")
    page.write_text(render_page(snapshot, past, diagnoses, tw, aliases, repo, page_list(us_store), page_config(cfg),
                                sectors, track, videos, vibe), encoding="utf-8")
    (out_dir / "us_fundamentals.json").write_text(_js(us_store.get("stocks", {})), encoding="utf-8")
    for f in STATIC.iterdir():
        (out_dir / f.name).write_bytes(f.read_bytes())
    return page
