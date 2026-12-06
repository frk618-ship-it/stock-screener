"""Load ``config/stock_screener.yaml`` and resolve per-market settings."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class Market:
    key: str
    name: str
    benchmark: str
    currency: str
    stocks: dict[str, str]                      # symbol -> display name
    technical: dict[str, dict]
    fundamental: dict[str, dict]
    min_avg_turnover: float = 0.0
    weights: dict[str, float] = field(default_factory=lambda: {"technical": 0.45, "fundamental": 0.55})
    chip: dict[str, dict] = field(default_factory=dict)       # 只有 weights 含 chip 的市場才會用到


@dataclass
class Config:
    markets: dict[str, Market]
    top_n: int = 10
    min_score: float = 60.0
    weights: dict[str, float] = field(default_factory=lambda: {"technical": 0.45, "fundamental": 0.55})
    history: str = "2y"
    fundamentals_max_age_days: int = 3
    filters: dict = field(default_factory=dict)
    us_aliases: dict[str, str] = field(default_factory=dict)   # 中文名稱 -> 美股代號(診斷用)
    news: dict = field(default_factory=dict)                   # 消息面(Google News):markets、days


def _merge(base: dict, over: dict | None) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = {**out.get(k, {}), **v} if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def parse_config(raw: dict) -> Config:
    filters = dict(raw.get("filters") or {})
    turnover = filters.pop("min_avg_turnover", 0) or 0
    overrides = raw.get("market_overrides") or {}
    base_w = {k: float(v) for k, v in (raw.get("weights") or {"technical": 0.45, "fundamental": 0.55}).items()}
    markets = {}
    for key, m in (raw.get("markets") or {}).items():
        ov = overrides.get(key) or {}
        markets[key] = Market(
            key=key,
            name=m.get("name", key),
            benchmark=m.get("benchmark", ""),
            currency=m.get("currency", ""),
            stocks={str(s): str(n) for s, n in (m.get("stocks") or {}).items()},
            technical=_merge(raw.get("technical") or {}, ov.get("technical")),
            fundamental=_merge(raw.get("fundamental") or {}, ov.get("fundamental")),
            min_avg_turnover=float(turnover.get(key, 0) if isinstance(turnover, dict) else turnover),
            weights={k: float(v) for k, v in (ov.get("weights") or base_w).items()},
            chip=_merge(raw.get("chip") or {}, ov.get("chip")),
        )
    return Config(
        markets=markets,
        top_n=int(raw.get("top_n", 10)),
        min_score=float(raw.get("min_score", 60)),
        weights=base_w,
        history=str(raw.get("history", "2y")),
        fundamentals_max_age_days=int(raw.get("fundamentals_max_age_days", 3)),
        filters=filters,
        us_aliases={str(k): str(v) for k, v in (raw.get("us_aliases") or {}).items()},
        news=dict(raw.get("news") or {}),
    )


def load_config(path: str | Path) -> Config:
    return parse_config(yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {})
