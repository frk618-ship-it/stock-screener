# 每日選股流程（as-built 設計文件）

狀態：現況描述（as-built），供 EGM 審查使用。
範圍：`python -m stock_screener run` 的每日選股（台股、美股各 50 檔），從抓資料到輸出精選股與績效追蹤。
不在範圍內：個股診斷（`diagnose`、網頁 `live.js`）、產業排名與偏好分類（`sectors`）、進出場點位（`levels`）、
消息面（`news`，不計入分數）。這些模組重用本流程的評分函式，只在相關處提到。

## 1. 問題、目標與範圍

**問題**：使用者想每天看到台股、美股中「體質好、趨勢向上」的少數股票，不想自己逐檔看財報與技術線圖。

**目標**

- 每個交易日自動產生台股、美股各最多 10 檔精選股，附分數、原始指標與入選或淘汰原因。
- 規則固定、可重現，只用公開資料，不需付費資料源（FinMind 免費等級、Yahoo Finance）。
- 分數能比較：同一市場內每檔股票用同一套權重與資料涵蓋規則。
- 精選股發布後的實際報酬公開追蹤，不挑結果。

**非目標**

- 不預測股價、不給目標價或買賣建議。
- 不涵蓋全市場：每日精選只看設定檔的 50 檔（全市場排名是另一個流程）。
- 不做盤中更新。

## 2. 名詞

| 名詞 | 意思 |
|---|---|
| 選股範圍 | `config/stock_screener.yaml` 的 `markets.<tw/us>.stocks`：台股是台灣 50 成分股，美股是 50 檔大型股 |
| 指標分數 | 單一指標換成 0–1：`ramp(v, bad, good)` 線性映射並截在 0–1；RSI、MACD、KD、均線排列用固定的評分曲線 |
| 面向分數 | 技術面、財務面、籌碼面（只限台股）：有資料的指標分數加權平均 × 100 |
| 涵蓋率（coverage） | 有資料的指標權重 ÷ 該面向全部指標權重 |
| 必要條件（filters） | 任一不符就淘汰；**值缺漏時不淘汰** |
| 綜合分數 | 各面向分數加權平均；技術面與財務面都必須有分數 |
| 精選股 | 通過必要條件、綜合分數 ≥ `min_score`（60）的前 `top_n`（10）檔 |
| 金融股 | Yahoo 產業為 Financial Services 或 Financial |

## 3. 資料流

```text
GitHub Actions「台股美股績優選股」（UTC 22:41 週一至週五 = 台北週二至週六 06:41）
  └─ python -m stock_screener -v run
       ├─ Yahoo Finance：100 檔加上兩個大盤指數（^TWII、^GSPC），各 2 年還原日 K
       ├─ Yahoo Finance：財務資料（Ticker.info），快取 3 天（data/stock_screener/fundamentals.json）
       ├─ FinMind（台股）：三大法人、融資融券、外資持股，近 50 個日曆天
       ├─ 評分 → 必要條件 → 綜合分數 → 精選（第 4–6 節）
       ├─ （選用）Google News 消息面，不計分
       ├─ （選用）Claude 撰寫市場總結與每檔精選股點評
       ├─ 寫 reports/stocks/YYYY-MM-DD.json、.md
       ├─ 更新 reports/stocks/track.json（第 7 節）
       └─ 更新 diagnoses.json 裡已診斷過的個股
  └─ commit reports/stocks 與 data/stock_screener → 重新發布 GitHub Pages
```

## 4. 資料來源與快取

- **日 K**：`yfinance.download(period="2y", auto_adjust=True)`，每 40 檔一批。抓不到的股票只記警告。
- **財務資料**：從 `Ticker.info` 只留需要的欄位。
  - 回傳的資料缺少 ROE、營益率、淨利率、營收成長這四項（全部缺）時，視為不完整，重試 2 次。
  - 快取規則：
    - 未滿 3 天且完整的快取不重抓。
    - 不完整的新資料不會覆蓋完整的舊資料，舊資料會一直沿用，沒有年齡上限。
  - 數值是 Yahoo 的 TTM 比率與「最近一季年增率」，不記錄這些數字屬於哪一季。
- **籌碼資料**：FinMind 免費 API，每檔 3 次請求。
  - 收到 HTTP 402 或「upper limit」就停止後續請求。
  - 請求失敗的股票沒有籌碼資料，仍參與評分與排名（見 6.2、6.3）。
- **大盤**：台股用 ^TWII，美股用 ^GSPC，用來算 3 個月相對強弱。

## 5. 評分

### 5.1 技術面（`scoring.technical`）

日 K 少於 130 根就不計技術面。指標與預設權重如下：

| 指標 | 權重 | 計算 | 0 分 → 滿分 |
|---|---:|---|---|
| trend | 3 | 4 項檢查各 1/4：價 > MA20、MA20 > MA60、MA60 > MA120、MA60 比 20 日前高 | 0 → 4 項全過 |
| momentum | 2 | 126 日報酬率 | −10% → +30% |
| rel_strength | 2 | 63 日報酬率減大盤 63 日報酬率 | −10% → +15% |
| rsi | 1 | RSI(14) 評分曲線 | < 30 得 0；55–70 得 1；> 80 得 0.2 |
| macd | 1 | 柱狀體正負與 3 日前比較 | 0 / 0.3 / 0.6 / 1 |
| kd | 1 | KD(9,3,3) | K > D 得 1（K ≥ 85 得 0.6）；K ≤ D 得 0.1（K < 20 得 0.4） |
| high_52w | 1 | 距 252 日最高價的跌幅 | 30% → 3% |
| volume | 1 | 5 日均量 ÷ 60 日均量 | 0.7 → 1.5 |

另外算出 20 日平均成交金額（收盤價 × 成交量）、MA240、ATR(14)、訊號標籤（均線多頭排列、黃金交叉、接近 52 週新高等）。

### 5.2 財務面（`scoring.fundamental`）

| 指標 | 權重 | 0 分 → 滿分（美股；台股覆寫值在括號內） |
|---|---:|---|
| ROE | 3 | 5% → 25% |
| 營益率 | 2 | 3% → 25% |
| 毛利率 | 1 | 10% → 50% |
| 營收年增率（最近一季） | 2 | −5% → 25% |
| 盈餘年增率（最近一季） | 2 | −10% → 30% |
| 負債 / 股東權益（%） | 1 | 200 → 30 |
| 流動比 | 1 | 0.8 → 2.0 |
| 自由現金流殖利率 | 1 | 0% → 6% |
| 本益比 | 2 | 45 → 12（台股 35 → 10）；EPS ≤ 0 直接 0 分 |
| PEG | 1 | 3.0 → 1.0；只在盈餘成長 > 0 時計算 |
| 殖利率 | 1 | 0% → 5%（台股 1% → 6%） |

- 金融股不計負債比、流動比、自由現金流殖利率與毛利率。
- 財報幣別和報價幣別不同（例如 -KY 股）時，不計自由現金流殖利率。

### 5.3 籌碼面（`chips.chip`，只限台股）

看近 20 個交易日：

| 指標 | 權重 | 0 分 → 滿分 |
|---|---:|---|
| 外資買賣超 ÷ 同期成交量 | 3 | −5% → +5% |
| 投信買賣超 ÷ 同期成交量 | 2 | −1% → +3% |
| 近 10 日三大法人合計買超天數 | 2 | 2 → 7 |
| 外資持股比例變化（百分點） | 1 | −1 → +1 |
| 融資餘額變化率 | 1 | +20% → −5%；融資餘額 < 100 張不計 |

成交量取 Yahoo 日 K 的最後 N 天，N = FinMind 回傳的法人資料天數；兩邊的日期沒有逐日對齊。

### 5.4 面向分數

`weighted(parts, spec)`：有資料的指標分數 × 權重，再除以有資料的權重總和，最後 × 100。
缺資料的指標不算進平均，只會降低涵蓋率。所以一檔股票如果只有少數指標有資料，面向分數仍可能很高。

## 6. 必要條件、綜合分數與精選

### 6.1 必要條件（`check_filters`）

任一成立就淘汰：

1. 技術面沒有分數（「技術資料不足」）。
2. 財務面沒有分數，或財務涵蓋率 < 50%（「財務資料不足」）。
3. 20 日平均成交金額低於門檻（台股 5,000 萬元、美股 2,000 萬美元）。
4. ROE < 5%。
5. EPS ≤ 0。
6. 非金融股的負債 / 股東權益 > 250%。
7. 收盤價 < MA240。

第 3–7 項的值缺漏時**不淘汰**。

### 6.2 綜合分數（`composite`）

- 台股 = 技術 × 0.35 + 財務 × 0.45 + 籌碼 × 0.20；美股 = 技術 × 0.45 + 財務 × 0.55。
- 技術面或財務面任一沒有分數：沒有綜合分數。
- 某檔台股沒有籌碼分數時，以剩下面向的權重重新正規化，也就是技術 : 財務 = 0.35 : 0.45。

### 6.3 籌碼涵蓋率保護

台股選股範圍內算得出籌碼分數的股票少於 80% 時（FinMind 有回應但沒有資料的不算），該次**全部台股**都不計籌碼面，報告標示 `chip_note`。
達到 80% 時，沒有籌碼資料的少數股票仍照 6.2 的方式重新正規化。

### 6.4 排序與精選

- 依綜合分數由高到低排序，沒有分數的排最後。
- 精選股 = 未被淘汰、綜合分數 ≥ 60 的前 10 檔。不足 10 檔就照實際檔數列出。
- 每列都記錄 `rank`、`pick`、淘汰原因（`excluded`）、各面向細項與原始指標。

## 7. 輸出與績效追蹤

- **報告**：`reports/stocks/YYYY-MM-DD.json`（完整快照，含設定的權重與門檻）與 `.md`（人看的摘要）。
  同一天重跑會覆寫同一份報告，但 `first_published` 保留第一次發布的精選與時間。
- **Claude 點評**（選用，需 `ANTHROPIC_API_KEY`）：
  - 用結構化輸出，產生每個市場的總結與每檔精選股的 1–2 句點評。
  - 系統提示要求只根據輸入的數據寫，不編造新聞或目標價。
  - API 失敗時報告不帶點評，選股照常完成。
- **績效追蹤**（`track.py`）：
  - 每份報告的精選股都追蹤：進場價 = 報告日當天或之後第一個交易日的收盤價。
  - 報酬算到最新收盤價，另記持有 5 / 20 / 60 個交易日的報酬。
  - 和大盤比較超額報酬。
  - 追蹤第一次發布的精選（`first_published`）；同一個進場日有多份報告時，只算第一份。
  - 價格抓不到時保留上一次的 `track.json`。
- **網頁**：由 `pages.yml` 建置，有精選股卡片、完整排名（含淘汰原因）、近期入選紀錄。

## 8. 排程與執行環境

- `.github/workflows/stock-screener.yml`：`cron: "41 22 * * 1-5"`（UTC），對應台北週二至週六 06:41，在美股收盤後。
  - 台股看到的是前一個台股交易日的收盤。
  - 週六早上那次對應週五的美股收盤。
- 可手動執行，能指定市場或不呼叫 Claude。逾時 30 分鐘。
- 用 `concurrency: stock-screener` 避免重疊執行。commit 時最多重試 4 次 `pull --rebase`；都失敗時步驟失敗，不發布。
- 台灣或美國假日照常執行，日 K 停在前一個交易日，報告日期仍是執行當天。

## 9. 已知限制與風險

| 項目 | 現況 |
|---|---|
| 選股範圍固定 50 檔大型股 | 成分股變動要手動改設定檔；回測有存活者偏差 |
| 財務資料來源與回測不同 | 每日選股用 Yahoo `info`（TTM、最近一季年增率）；權重回測用 FinMind 季報並依法定公告期限延遲。回測驗證的財務面計算方式和實際上線的不同 |
| 缺資料不淘汰 | 必要條件第 3–7 項缺值時放行；財務涵蓋率只要 ≥ 50% |
| 財務快取沒有年齡上限 | Yahoo 持續回傳不完整的資料時，舊的完整資料會無限期沿用，報告不顯示資料日期 |
| 籌碼面時有時無 | FinMind 限流時，全部台股改用技術 : 財務 = 0.35 : 0.45；同一檔股票不同天的分數不能直接比較 |
| 分數是相對排序 | 門檻 60 分是固定值，沒有隨盤勢校準；年線條件讓空頭時可能沒有精選股 |
| 權重回測 | 2023–2026 共 47 個月；各權重組合的差距不顯著（\|t\| < 2）；美股沒有回測 |
| 績效追蹤 | 不計手續費與稅；只累積了 2026-12 以後的報告 |

## 10. 考慮過的替代方案

- **全市場選股**：籌碼資料超過 FinMind 免費額度，所以每日精選只看 50 檔。全市場另由產業排名處理，那邊不計籌碼面。
- **缺資料就淘汰**：會讓 Yahoo 偶發缺欄位的大型股消失，所以改成「缺值不淘汰、財務涵蓋率至少 50%」。
- **用機器學習模型選股**：沒有足夠的歷史財報與樣本，而且規則式較容易解釋，所以沒有採用。

## Implementation Plan (as built)

本節是現況程式碼的對照表（路徑相對於 repo 根目錄）。

1. `config/stock_screener.yaml` → `stock_screener/config.py` `parse_config()`：
   - `market_overrides` 的 `technical`／`fundamental`／`chip` 以 `_merge` 逐指標合併；`weights` 由 `_weights()` 逐面向覆寫，技術面與財務面權重必須大於 0，否則載入設定時報錯。
   - `filters.min_avg_turnover` 拆到各市場的 `Market.min_avg_turnover`。
2. `stock_screener/cli.py` `_run()`：
   - `make_sources()` 建立 Yahoo、FinMind 來源與台股清單。
   - `run_screen()` → `_fetch()` 抓日 K、財務、籌碼與產業別，再對每個市場呼叫 `screen_market()`。
   - 接著依序：`attach_news()` → `write_commentary()`（選用）→ `build_snapshot()` / `write_reports()` → `_track()` → 更新診斷紀錄。
   - 結束碼：每個要求的市場都至少有一檔算出綜合分數才回傳 0；任一市場完全沒有分數就回傳 1，workflow 不 commit、不發布。
3. `stock_screener/data.py`：`YahooSource.history()` / `info()`、`load_fundamentals()`（快取與不完整判斷 `is_complete()`）。
4. `stock_screener/chips.py`：
   - `FinMindSource.dataset()` 處理限流與重試，`load_chips()` 每次用 3 個執行緒。
   - `chip()` 計算籌碼指標與訊號。
5. `stock_screener/scoring.py`：
   - `ramp()`、`weighted()`、`technical()`、`fundamental_metrics()` / `fundamental()`。
   - `check_filters()`、`composite()`。
   - `screen_market()`：處理籌碼涵蓋率保護、排序、精選與點位。
6. `stock_screener/report.py`、`commentary.py`、`track.py`：輸出、Claude 點評、績效追蹤。
7. `.github/workflows/stock-screener.yml`：排程、執行、commit，並呼叫 `pages.yml`。

**測試**（`tests/test_stock_screener.py`，使用合成 K 線與假資料來源）

| 規則 | 測試 |
|---|---|
| `ramp` 兩個方向、截在 0–1 | `test_ramp_both_directions_and_clamps` |
| 技術面偏好多頭排列 | `test_technical_prefers_uptrend` |
| 財務面評分、金融股排除指標 | `test_fundamental_scores_and_financials` |
| 市場覆寫合併 | `test_market_overrides_merge` |
| 整體流程：選股、淘汰、報告 | `test_run_pipeline_picks_and_reports` |
| 不完整財務資料重抓、不覆蓋好資料 | `test_incomplete_fundamentals_are_refetched_and_never_replace_good_data` |
| 籌碼面評分 | `test_chip_scores_institutional_buying` |
| FinMind 限流後停止請求 | `test_chip_rate_limit_stops_requests` |
| 籌碼涵蓋率不足時全市場不計籌碼 | `test_chip_dropped_for_whole_market_when_coverage_is_low` |
| Claude 點評結構化輸出 | `test_commentary_uses_structured_output` |
| 績效追蹤 | `test_track_performance` |
| 權重逐面向覆寫、缺技術或財務權重時報錯 | `test_market_weight_overrides_merge_per_facet` |
| 籌碼門檻只計算得出籌碼分數的股票 | `test_chip_coverage_counts_usable_chip_scores_not_empty_answers` |
| 同一天重跑時追蹤第一次發布的精選 | `test_same_day_rerun_keeps_first_published_picks_for_tracking` |
| 任一市場沒有分數時結束碼為 1 | `test_run_fails_when_a_requested_market_has_no_scores` |
| 網頁即時診斷與 Python 評分一致 | `tests/test_live_js.py::test_js_matches_python` |

執行：`pip install -r requirements-dev.txt && python -m pytest -q`。

未涵蓋：必要條件缺值放行的各種組合、綜合分數在部分股票缺籌碼時的重新正規化、財務快取無限期沿用、假日執行。
