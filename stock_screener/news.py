"""台股消息面評比:Google News 近三日新聞標題的正負面。

資料來源:Google News 搜尋 RSS(https://news.google.com/rss/search,免費、不需金鑰;Google 沒有官方的
News API,RSS 是取得 Google 新聞搜尋結果的標準方式)。查詢「公司名稱 股票代號」,限近 N 天、繁體中文台灣版。

評分方式(可重現、不需 AI):
- 只計標題含公司名稱或代號的新聞;同一則新聞被多家轉載(標題相同)只算一次。
- 每則標題用財經關鍵字判斷:正面字多於負面字 → 正面,反之 → 負面,其餘中性。
- 消息面分數 = 50 + 50 × (正面 − 負面) / (正面 + 負面 + 2),0–100 分;分母加 2 讓只有一兩則新聞時不會太極端。
  ≥ 60 偏多、≤ 40 偏空,其餘中性;沒有新聞時不給分。
- 消息面只當參考評比,不計入綜合分數:沒有免費的歷史新聞資料,無法像技術 / 財務 / 籌碼一樣回測驗證。
"""

from __future__ import annotations

import email.utils
import logging
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Callable

log = logging.getLogger(__name__)

RSS = "https://news.google.com/rss/search"

POSITIVE = (
    "創新高", "新高", "漲停", "大漲", "勁揚", "走揚", "上漲", "反彈", "攻頂", "噴出", "飆", "強漲", "收紅",
    "上修", "調升", "調高", "升評", "買進評等", "看好", "樂觀", "利多", "受惠", "優於預期", "超乎預期", "超標",
    "成長", "年增", "月增", "雙增", "創同期新高", "轉盈", "獲利增", "賺", "營收佳", "旺", "暢旺", "熱銷",
    "接單", "訂單", "奪單", "大單", "擴產", "擴廠", "加碼", "買超", "回購", "庫藏股", "增資擴產", "配息創",
    "突破", "強勢", "亮眼", "報喜", "加薪", "合作", "結盟", "得標", "認證", "量產",
)
NEGATIVE = (
    "跌停", "大跌", "重挫", "暴跌", "急跌", "下跌", "走低", "收黑", "崩", "殺盤", "跳水", "失守", "跌破", "破底",
    "下修", "調降", "降評", "賣出評等", "看淡", "悲觀", "利空", "不如預期", "低於預期", "失色", "疲弱", "走弱",
    "衰退", "年減", "月減", "雙減", "轉虧", "虧損", "大虧", "減產", "砍單", "停工", "停產", "裁員", "減薪",
    "賣超", "倒貨", "調節", "減碼", "警示", "處置", "違約", "訴訟", "罰", "調查", "掏空", "火災", "爆炸", "事故",
    "跌價", "逆風", "衝擊", "拖累", "示警", "隱憂",
)
_NEG_OVERRIDES = ("虧損收斂", "虧損減少", "轉虧為盈", "庫存去化", "庫存調整結束")   # 看起來負面、其實是正面


def http_get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; stock-screener/1.0)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def search_url(name: str, code: str, days: int) -> str:
    q = f'"{name}" OR "{code}" when:{days}d' if name and name != code else f'"{code}" when:{days}d'
    return RSS + "?" + urllib.parse.urlencode({"q": q, "hl": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"})


def parse_rss(xml: bytes | str) -> list[dict]:
    root = ET.fromstring(xml)
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        src = (it.findtext("source") or "").strip()
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3].rstrip()
        pub = it.findtext("pubDate")
        try:
            dt = email.utils.parsedate_to_datetime(pub) if pub else None
        except (TypeError, ValueError):
            dt = None
        out.append({"title": title, "source": src, "link": (it.findtext("link") or "").strip(),
                    "time": dt.astimezone(timezone.utc).isoformat(timespec="minutes") if dt else ""})
    return out


def sentiment(title: str) -> int:
    t = title
    for ok in _NEG_OVERRIDES:
        t = t.replace(ok, "■好■")
    pos = sum(t.count(w) for w in POSITIVE) + t.count("■好■")
    neg = sum(t.count(w) for w in NEGATIVE)
    return 1 if pos > neg else -1 if neg > pos else 0


def _norm(title: str) -> str:
    return re.sub(r"[\s\W_]+", "", title).lower()


def score_items(items: list[dict], name: str, code: str, now: datetime, days: int = 3, keep: int = 5) -> dict:
    """``items`` from :func:`parse_rss`. Returns the 消息面 section for one stock."""
    since = now - timedelta(days=days)
    seen, rel = set(), []
    for it in items:
        if not (name and name in it["title"]) and code not in it["title"]:
            continue
        if it["time"] and datetime.fromisoformat(it["time"]) < since:
            continue
        k = _norm(it["title"])
        if k in seen:
            continue
        seen.add(k)
        rel.append({**it, "s": sentiment(it["title"].replace(name, "") if name else it["title"])})   # 公司名稱本身不算(例如旺宏、合作金庫)
    rel.sort(key=lambda x: x["time"], reverse=True)
    pos = sum(1 for x in rel if x["s"] > 0)
    neg = sum(1 for x in rel if x["s"] < 0)
    score = round(50 + 50 * (pos - neg) / (pos + neg + 2), 1) if rel else None
    label = "無新聞" if score is None else "偏多" if score >= 60 else "偏空" if score <= 40 else "中性"
    # 先列有立場的新聞(正負面各自依時間),再補中性
    ts = lambda x: datetime.fromisoformat(x["time"]).timestamp() if x["time"] else 0
    top = sorted(rel, key=lambda x: (x["s"] == 0, -ts(x)))[:keep]
    return {"score": score, "label": label, "count": len(rel), "pos": pos, "neg": neg, "days": days,
            "items": [{k: x[k] for k in ("title", "source", "link", "time", "s")} for x in top]}


def fetch_news(stocks: dict[str, str], days: int = 3, get: Callable[[str], bytes] = http_get,
               now: datetime | None = None, pause: float = 1.0) -> dict[str, dict]:
    """``stocks``: symbol(2330.TW)→ 中文名稱。抓不到的股票不會出現在結果裡。"""
    now = now or datetime.now(timezone.utc)
    out, fails = {}, 0
    for sym, name in stocks.items():
        code = sym.split(".")[0]
        for attempt in range(3):
            try:
                items = parse_rss(get(search_url(name, code, days)))
                out[sym] = score_items(items, name, code, now, days)
                break
            except Exception as exc:                       # 網路錯誤 / Google 暫時拒絕:稍等重試
                log.debug("Google News %s 第 %d 次失敗:%s", sym, attempt + 1, exc)
                time.sleep(pause * (attempt + 2) * 2)
        else:
            fails += 1
            if fails >= 5 and not out:                     # 一開始就連續失敗:大概連不上,不要一直等
                log.warning("Google News 連續失敗,略過消息面")
                break
        time.sleep(pause)
    log.info("消息面:%d / %d 檔取得新聞資料", len(out), len(stocks))
    return out
