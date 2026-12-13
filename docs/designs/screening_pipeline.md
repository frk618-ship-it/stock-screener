# 每日選股流程（as-built 設計文件）

狀態：現況描述，已依 EGM 審查（[總報告](consolidated_review_report.md)）修正。

## 1. 問題、目標與範圍

### 1.1 問題

使用者想每天看到台股、美股中「體質好、趨勢向上」的少數股票，不想自己逐檔看財報與技術線圖。

### 1.2 目標

- 每個交易日自動產生台股、美股各最多 10 檔精選股，附分數、原始指標，以及入選或淘汰的原因。
- **規則固定**：同一份輸入資料會得到相同的分數與排名（Claude 點評除外）。外部資料每次抓取可能不同，所以重跑不保證結果相同。
- 只用公開、免費的資料：Yahoo Finance，以及 FinMind 免費等級。
- 同一市場、同一天的股票用同一套權重與門檻。缺資料的指標或面向不計入，剩下的權重重新正規化（見 5.4、6.2），所以涵蓋率不同的股票，分數只能大致比較。不同天的分數不保證可比（見第 9 節）。
- 公開追蹤每份報告**第一次發布**的全部精選股在發布後的報酬。事後重跑不會換掉已發布的精選（見第 7 節）。

### 1.3 非目標

- 不預測股價，不給目標價或買賣建議。
- 不涵蓋全市場：每日精選只看設定檔裡的 50 檔。全市場排名是另一個流程（產業排名）。
- 不做盤中更新。

### 1.4 範圍

- **在範圍內**：`python -m stock_screener run` 的每日選股，從抓資料到輸出精選股與績效追蹤。
- **不在範圍內，但會在本流程中執行**：以下模組重用本流程的評分函式，也在同一次執行裡被呼叫，相關處會提到。
  - 個股診斷：`diagnose.py`；網頁版 `live.js`。
  - 進出場點位：`levels.py`。
  - 消息面：`news.py`，不計入分數。
- **不在範圍內，也不在本流程中執行**：產業排名與偏好分類（`sectors.py`）。

## 2. 名詞

| 名詞 | 意思 |
|---|---|
| 選股範圍 | `config/stock_screener.yaml` 的 `markets.<tw/us>.stocks`。台股是台灣 50 指數成分股；美股是手動列出的 50 檔大型股，沒有固定的選取規則 |
| 台股清單 | 全部上市櫃股票的代號、名稱、產業別，來自 FinMind `TaiwanStockInfo`，快取在 `data/stock_screener/tw_stocks.json`（7 天）。用途是顯示中文產業別與個股診斷的名稱查詢，不影響選股範圍 |
| 指標分數 | 單一指標換成 0–1：多數指標用 `ramp(v, bad, good)` 線性映射並限制在 0–1；RSI、MACD、KD 用固定的分段規則；trend 用 4 項均線檢查（見 5.1） |
| 面向分數 | 技術面、財務面、籌碼面（只限台股）：有資料的指標分數加權平均 × 100 |
| 涵蓋率（coverage） | 一檔股票在一個面向裡，有資料的指標權重 ÷ 該面向**適用**指標的權重總和（金融股的計算方式見 5.4） |
| 必要條件（filters） | 任一不符就淘汰。第 1–2 項是資料不足；第 3–7 項的值缺漏時**不淘汰**（見 6.1） |
| 綜合分數 | 各面向分數加權平均；技術面與財務面都必須有分數 |
| 精選股 | 通過必要條件、綜合分數 ≥ `min_score`（60）的前 `top_n`（10）檔 |
| 金融股 | Yahoo `info` 的 `sector` 欄位為 `Financial Services` 或 `Financial` |
| 張 | 台股 1 張 = 1,000 股 |

## 3. 資料流

```text
GitHub Actions「台股美股績優選股」（UTC 22:41 週一至週五 = 台北週二至週六 06:41）
  ├─ run 工作（contents: write）：python -m stock_screener -v run
  │    ├─ 讀 reports/stocks/diagnoses.json：已診斷過的個股也一起抓資料、評分（不列入排名）
  │    ├─ Yahoo Finance：100 檔＋已診斷個股＋兩個大盤指數（^TWII、^GSPC），各 2 年還原日 K
  │    ├─ Yahoo Finance：財務資料（Ticker.info），快取 3 天（data/stock_screener/fundamentals.json）
  │    ├─ FinMind（台股）：三大法人、融資融券、外資持股，近 50 個日曆天
  │    ├─ 評分 → 必要條件 → 綜合分數 → 精選（第 5–6 節）；每列另算診斷結果與進出場點位
  │    ├─ （選用）Google News 消息面，不計分
  │    ├─ （選用）Claude 撰寫市場總結與每檔精選股點評
  │    ├─ 寫 reports/stocks/YYYY-MM-DD.json、.md 與 latest.json
  │    ├─ 更新 reports/stocks/track.json（第 7 節）
  │    └─ 更新 diagnoses.json 裡已診斷個股的結果
  └─ run 工作 commit reports/stocks 與 data/stock_screener → publish 工作（pages: write）呼叫 pages.yml：先跑測試，再重建 GitHub Pages
```

## 4. 資料來源與快取

### 日 K

- 用 `yfinance.download(period="2y", auto_adjust=True)`，每 40 檔一批。
- 抓不到的股票只記警告；這些股票會因「技術資料不足」被淘汰。
- yfinance 是非官方介面，也是價格與財務資料的唯一來源。

### 財務資料

- 從 `Ticker.info` 只保留需要的欄位。
- ROE、營益率、淨利率、營收成長四項全部缺少時，視為不完整，最多重試 2 次。淨利率不計分，只用來判斷 Yahoo 是否回傳了完整的財務欄位。
- 快取規則：
  - 未滿 3 天且完整的快取不重抓。
  - 抓到不完整的新資料時：
    - 舊資料完整：保留舊資料，不覆蓋。保留沒有年齡上限，報告也不顯示資料日期（見第 9 節）。
    - 沒有舊資料，或舊資料也不完整：存入新資料。
  - 判斷「完整」只看上述四項中至少一項有值。所以只要新資料有其中一項，就會整筆取代舊資料，即使少了 EPS 或負債比等其他欄位。
- 數值是 Yahoo 的 TTM 比率與「最近一季年增率」，不記錄屬於哪一季。
- 欄位替代：
  - 盈餘年增率沒有 `earningsGrowth` 時，改用 `earningsQuarterlyGrowth`。
  - 殖利率 = `dividendRate`（或 `trailingAnnualDividendRate`）÷ 股價；都沒有時，改用 `trailingAnnualDividendYield`。

### 籌碼資料（只限台股）

- 來自 FinMind 免費 API，每檔 3 次請求（法人、融資融券、外資持股），用 3 個執行緒同時抓。
- 錯誤處理：
  - 收到 HTTP 402 或「upper limit」：之後的請求全部停止。
  - 其他錯誤：同一請求最多試 3 次。
- 請求失敗的股票沒有籌碼資料，仍參與評分與排名（見 6.2、6.3）。
- 配額：
  - 每次執行約 (50＋已診斷台股數) × 3 次請求。台股清單過期時，另加 1 次。
  - 免金鑰每小時約 300 次；設定 `FINMIND_TOKEN` 後上限較高。
  - 台股清單的更新和籌碼共用同一個 FinMind 連線與限流旗標：清單更新時若遇到 402，本次就不會再抓籌碼。

### 大盤

台股用 ^TWII，美股用 ^GSPC，用來計算 3 個月相對強弱。

## 5. 評分

表中的權重與門檻是 `config/stock_screener.yaml` 的預設值，實際以設定檔為準。分段規則寫在 `stock_screener/scoring.py` 與 `chips.py`。

### 5.1 技術面（`scoring.technical`）

日 K 少於 130 根時不計技術面。

| 指標 | 權重 | 計算 | 評分規則 |
|---|---:|---|---|
| trend | 3 | 4 項檢查，各占 1/4：收盤價 > MA20、MA20 > MA60、MA60 > MA120、MA60 高於 20 日前 | 通過幾項得幾分之四 |
| momentum | 2 | 126 日報酬率 | −10% 得 0 → +30% 滿分 |
| rel_strength | 2 | 63 日報酬率減去大盤 63 日報酬率 | −10% 得 0 → +15% 滿分 |
| rsi | 1 | RSI(14) | < 30：0；30–40：0.2；40–55：0.4 線性升到 1；55–70：1；70–80：1 線性降到 0.5；> 80：0.2 |
| macd | 1 | 柱狀體正負，以及和 3 日前比較 | > 0 且高於 3 日前：1；> 0 未升高：0.6；≤ 0 但高於 3 日前：0.3；≤ 0 未升高：0 |
| kd | 1 | KD(9,3,3) | K > D：1（K ≥ 85 時 0.6）；K ≤ D：0.1（K < 20 時 0.4） |
| high_52w | 1 | 距 252 日最高價的跌幅 | 30% 得 0 → 3% 滿分 |
| volume | 1 | 5 日均量 ÷ 60 日均量 | 0.7 得 0 → 1.5 滿分 |

另外會算出以下數值，**都不計分**：20 日平均成交金額（收盤價 × 成交量）、MA240、ATR(14)，以及訊號標籤（均線多頭排列、黃金交叉、接近 52 週新高等）。

日 K 有 130–239 根的股票有技術面分數，但沒有 MA240，所以必要條件第 7 項會因缺值放行。選股範圍都是大型股，這種情況很少。

### 5.2 財務面（`scoring.fundamental`）

| 指標 | 設定鍵 | 權重 | 評分規則（美股；台股覆寫值在括號內） |
|---|---|---:|---|
| ROE | roe | 3 | 5% 得 0 → 25% 滿分 |
| 營益率 | operating_margin | 2 | 3% → 25% |
| 毛利率 | gross_margin | 1 | 10% → 50% |
| 營收年增率（最近一季） | revenue_growth | 2 | −5% → 25% |
| 盈餘年增率（最近一季） | earnings_growth | 2 | −10% → 30% |
| 負債 ÷ 股東權益（%） | debt_to_equity | 1 | 200 → 30 |
| 流動比 | current_ratio | 1 | 0.8 → 2.0 |
| 自由現金流殖利率 | fcf_yield | 1 | 0% → 6% |
| 本益比 | pe | 2 | 45 → 12（台股 35 → 10）；EPS ≤ 0 直接得 0 |
| PEG | peg | 1 | 3.0 → 1.0。由本益比 ÷（盈餘年增率 × 100）自行計算，只在盈餘年增率 > 0 時算 |
| 殖利率 | dividend_yield | 1 | 0% → 5%（台股 1% → 6%） |

- 金融股不計負債比、流動比、自由現金流殖利率與毛利率。
- 財報幣別和報價幣別不同時（例如 -KY 股），自由現金流殖利率視為缺值。

### 5.3 籌碼面（`chips.chip`，只限台股）

除另外註明，看近 20 個交易日。

| 指標 | 設定鍵 | 權重 | 評分規則 |
|---|---|---:|---|
| 外資買賣超股數 ÷ 同期成交股數 | foreign_net | 3 | −5% 得 0 → +5% 滿分 |
| 投信買賣超股數 ÷ 同期成交股數 | trust_net | 2 | −1% → +3% |
| 近 **10** 日三大法人合計買超的天數 | inst_buy_days | 2 | 2 → 7 |
| 外資持股比例變化（百分點） | foreign_holding | 1 | −1 → +1 |
| 融資餘額變化率 | margin_change | 1 | +20% → −5%。20 日前的融資餘額 < 100 張時不計 |

- 成交量取 Yahoo 日 K 的最後 N 天，N = FinMind 回傳的法人資料天數。兩邊的日期沒有逐日對齊。
- 報告裡的 `*_lots` 是買賣超張數（股數 ÷ 1,000）。

### 5.4 面向分數與涵蓋率

`weighted(parts, spec)` 的算法：有資料的指標分數 × 權重，除以有資料的權重總和，再 × 100。

- 缺資料的指標不算進平均，只會降低涵蓋率。
  - 例如財務面只有 ROE 有資料且 ≥ 25% 時，財務面是 100 分，涵蓋率約 0.17。
  - 這種股票會被 6.1 第 2 項的財務涵蓋率下限（50%）淘汰。
  - 技術面與籌碼面沒有涵蓋率下限。
- 金融股：被排除的 4 個指標同時從分子和分母拿掉，所以不會壓低金融股的涵蓋率。
- -KY 股：自由現金流殖利率算缺值，**會**壓低涵蓋率。

## 6. 必要條件、綜合分數與精選

### 6.1 必要條件（`check_filters`）

任一成立就淘汰：

1. 技術面沒有分數（「技術資料不足」）。
2. 財務面沒有分數，或財務涵蓋率 < 50%（「財務資料不足」）。
3. 20 日平均成交金額低於門檻：台股新台幣 5,000 萬元，美股 2,000 萬美元。
4. ROE < 5%。
5. EPS ≤ 0。
6. 非金融股的負債 ÷ 股東權益 > 250%。
7. 收盤價 < MA240。

第 3–7 項的值缺漏時**不淘汰**。

### 6.2 綜合分數（`composite`）

- 台股 = 技術 × 0.35 + 財務 × 0.45 + 籌碼 × 0.20；美股 = 技術 × 0.45 + 財務 × 0.55。
- 技術面或財務面任一沒有分數時，沒有綜合分數。
- 個別台股沒有籌碼分數時，用剩下面向的權重重新正規化：技術 : 財務 = 0.35 : 0.45，約 0.44 : 0.56。

### 6.3 籌碼資料股數門檻

- 台股選股範圍（設定檔的 50 檔）中，算得出籌碼分數的股票少於 80% 時，該次**全部台股**都不計籌碼面，報告標示 `chip_note`。
- FinMind 有回應但沒有資料的股票不算進這 80%。
- 達到 80% 時，沒有籌碼分數的少數股票照 6.2 的方式重新正規化。

為什麼要整批停用：避免同一天的排名裡，有些股票含籌碼面、有些不含。

為什麼是 80%：這是經驗值，沒有回測依據。整批停用時，權重就是回測裡「不計籌碼(44/56/0)」那一組（見第 9、10 節）。

### 6.4 排序與精選

- 依綜合分數由高到低排序，沒有分數的排最後。
- 精選股 = 未被淘汰、綜合分數 ≥ 60 的前 10 檔。不足 10 檔就照實際檔數列出；一檔都沒有也可能。
- 每列都記錄 `rank`、`pick`、淘汰原因（`excluded`）、各面向細項與原始指標，另外還有診斷結果（`diagnosis`）與進出場點位（`levels`）。這兩項每一列都會計算，不只精選股。

## 7. 輸出與績效追蹤

### 報告

- `reports/stocks/YYYY-MM-DD.json`：完整快照，含權重與門檻設定。另外同時寫一份 `latest.json`，供網頁、`explain`、`diagnose` 讀取。
- `.md`：供閱讀的摘要。
- 每個市場的「資料狀態」（`data_status`）：取得價格的股數、財務資料可用的股數（有分數且涵蓋率 ≥ 50%）、最舊的財務資料日期、沿用超過快取天數的舊資料檔數，台股另有算得出籌碼分數的股數。報告、網頁與執行摘要都會顯示。
- 同一天重跑會覆寫報告，但 `first_published` 欄位會保留第一次發布的時間與精選。

### Claude 點評（選用）

- 需要 `ANTHROPIC_API_KEY`，且沒有加 `--no-llm`。
- 用結構化輸出產生：每個市場一段總結，每檔精選股一則 1–2 句的點評。
- 輸入只有分數與數值指標，不含新聞。系統提示要求只根據輸入的數據撰寫，不編造新聞或目標價。
- 下列情況不產生點評，選股照常完成：沒有任何精選股（不呼叫 API）、API 錯誤、被拒絕、輸出被截斷，或無法解析。

### 消息面（選用）

- 只對設定檔 `news.markets` 列出的市場執行（預設只有台股）。
- `--no-news` 可關閉。
- 不計入分數。

### 績效追蹤（`stock_screener/track.py`）

- 追蹤每份報告 `first_published` 裡的全部精選股。同一個進場日之前有多份報告時（例如週六、週日），只算第一份。
- 起算價 = 報告日當天或之後第一個交易日的收盤價。
- 報酬算到最新收盤價，另記持有 5 / 20 / 60 個交易日的報酬。
- 超額報酬 = 報酬 − 同期大盤報酬（台股 ^TWII、美股 ^GSPC）。
- 每日組合：每天等權持有最近一份已進場報告的精選股；不計手續費與稅。
- 追蹤失敗時保留上一次的 `track.json`，選股照常完成。

### 網頁

由 `.github/workflows/pages.yml` 執行 `python -m stock_screener site` 建置。內容有精選股卡片、完整排名（含淘汰原因）、近期入選紀錄。

## 8. 排程與執行環境

- **排程**：`.github/workflows/stock-screener.yml` 的 `cron: "41 22 * * 1-5"`（UTC），即台北週二至週六 06:41，在美股收盤後。
  - 台股用的是前一個台股交易日的收盤。
  - 週六早上那次，對應週五的美股收盤。
- **手動執行**：輸入 `market` 只跑指定市場，`no_llm` 不呼叫 Claude。
  - 盤中手動執行時，Yahoo 可能回傳當天未收盤的 K 線。
  - 追蹤只看第一次發布的精選，不受盤中重跑影響。
- **執行限制**：逾時 30 分鐘；`concurrency: stock-screener` 避免同一個 workflow 重疊執行。
- **commit 與發布**：commit 時最多重試 4 次 `pull --rebase`；都失敗時這個步驟失敗，不發布。
  - 其他 workflow 也會寫入相同檔案，而且用不同的 concurrency group：
    - `diagnose.yml`（`stock-diagnose`）寫 `diagnoses.json` 與 `data/stock_screener`。
    - `us-fundamentals.yml` 寫 `data/stock_screener` 的其他檔案。
  - 衝突時靠上面的重試處理。
- **結束碼**：每個要求的市場都至少有一檔算出綜合分數，才回傳 0。任一市場完全沒有分數時回傳 1，workflow 不 commit、不發布。
- **測試**：只在 `pages.yml` 發布前執行。測試失敗會擋下網頁發布，但這時報告已經 commit。
- **假日**：台灣或美國假日照常執行。日 K 停在前一個交易日，報告日期仍是執行當天。
- **漏跑**：GitHub 排程延遲或漏跑時，沒有任何提醒。

## 9. 已知限制與風險

處理方式：**已緩解**（說明做法）、**接受**（說明理由）、**監控**（說明訊號）、**待辦**（尚未處理）。

| 項目 | 現況 | 處理方式 |
|---|---|---|
| 選股範圍固定 50 檔大型股 | 成分股變動要手動改設定檔；回測有存活者偏差 | 接受：每日精選刻意只看大型股；全市場另有產業排名 |
| 每天換股，但回測是每月換股 | 權重回測每月底選股、持有一個月並扣交易成本；正式版每天重選，追蹤也不計成本。日間變化主要來自技術面，而技術面在回測中最弱（IC 0.044） | 接受：證據支持的是每月持有這份清單，每日清單只是方便瀏覽的版本 |
| 財務資料來源與回測不同 | 每日選股用 Yahoo `info`（TTM、最近一季年增率）；[權重回測](../../reports/backtest/README.md)用 FinMind 季報，並依法定公告期限延遲。金融股的判定也不同：回測看產業名稱是否含「金融」，正式版看 Yahoo `sector` | 接受：回測只能證明評分方法「方向正確」，不能證明正式版的數字。見第 10 節 |
| 美股參數未經驗證 | 美股權重（0.45 / 0.55）、門檻與 `min_score` 都是預設值；美股沒有免費的歷史財報可以回測 | 接受，並在此標明 |
| 權重回測的統計力 | 2023–2026 共 47 個月，只有台股；各權重組合的差距不顯著（\|t\| < 2）。重現指令：`python -m stock_screener backtest` | 接受：維持現行權重，不依回測大幅調整 |
| 缺資料不淘汰 | 必要條件第 3–7 項缺值時放行；財務涵蓋率只要 ≥ 50%；新資料只要有一個核心欄位，就會整筆取代舊快取 | 接受：避免 Yahoo 偶發缺欄位時大型股被淘汰 |
| 財務快取沒有年齡上限 | Yahoo 持續回傳不完整資料時，舊的完整資料會一直沿用 | 監控：報告與網頁的「資料狀態」顯示最舊的財務資料日期，以及幾檔沿用了超過快取天數的舊資料 |
| 單一非官方資料來源 | 價格與財務都來自 yfinance；一批（40 檔）失敗會讓那些股票被淘汰，報告照樣發布 | 已緩解：整個市場沒有分數時，執行失敗且不發布；部分缺漏由「資料狀態」（價格 n/50、財務 n/50）顯示，用來分辨「盤勢差所以精選少」和「資料缺所以精選少」 |
| 籌碼面可能整批停用 | FinMind 限流、算得出籌碼分數的股票不到 80% 時，全部台股改用技術 : 財務 ≈ 0.44 : 0.56，同一檔股票不同天的分數不能直接比較 | 已緩解：報告以 `chip_note` 標示；設定 `FINMIND_TOKEN` 可降低發生機率 |
| 已診斷個股占用配額 | 每檔已診斷的台股每天多 3 次 FinMind 請求，`diagnoses.json` 沒有數量上限。排在選股範圍之後抓，所以主要影響的是診斷結果 | 監控：`chip_note` 出現的頻率；待辦：必要時限制每日更新的診斷數量 |
| 精選門檻固定 | 門檻 60 分不隨盤勢調整；收盤價 < MA240 的條件，讓空頭時可能沒有精選股 | 接受：空頭時沒有精選股是刻意的行為 |
| 績效追蹤 | 不計手續費與稅；只累積了 2026-12 以後的報告，樣本還不足以評估績效 | 接受：累積數個月、跨過不同盤勢後再判斷 |
| 漏跑無提醒 | 排程延遲或漏跑時沒有通知 | 監控：網頁顯示的報告日期 |
| 安全性：權限 | 相依套件沒有鎖定版本，`pip install` 會裝到最新版 | 已緩解權限：workflow 預設只能讀；`run` 工作只有 `contents: write`；`pages: write`、`id-token: write` 只給 `publish`（`pages.yml` 內只給 `deploy`，`build` 只有讀取權限）。接受：鎖定版本可視需要再做 |
| 安全性：金鑰 | `ANTHROPIC_API_KEY`、`FINMIND_TOKEN` 只在選股步驟以環境變數提供；repo 公開，不提交任何金鑰 | 已緩解 |
| 安全性：AI 文字公開發布 | Claude 點評會發布到公開網頁 | 已緩解：輸入只有數值，不含新聞或外部文字，提示注入的風險低；點評失敗時不影響選股 |

## 10. 考慮過的替代方案

| 方案 | 取捨 | 決定 |
|---|---|---|
| 全市場選股 | 涵蓋更多股票，但全市場籌碼資料超過 FinMind 免費額度 | 不採用：每日精選只看 50 檔；全市場由產業排名處理，那邊不計籌碼面 |
| 不計籌碼面 | 可以消除 FinMind 配額、整批停用、跨天不可比、診斷占用配額等問題。回測中拿掉籌碼後每月少約 0.79%（t = −1.64，接近但未達顯著）；「只看財務」的夏普值（2.22）比現行（1.97）高，但年化報酬較低 | **保留籌碼面**：回測顯示籌碼面有接近顯著的正貢獻，現行權重的年化報酬是各組最高（+74.0%）；籌碼面的缺點以 `chip_note` 標示、`FINMIND_TOKEN` 降低停用機率來處理 |
| 台股財務改用 FinMind 季報（和回測、網頁即時診斷相同） | 正式版與回測一致，資料有明確季別；但會增加 FinMind 請求，與籌碼共用配額 | 暫不採用：配額是目前的瓶頸；先在第 9 節標明差異 |
| 缺資料就淘汰 | 規則較嚴格，但 Yahoo 偶發缺欄位時，大型股會被淘汰 | 不採用：改成「缺值不淘汰，財務涵蓋率至少 50%」 |
| 缺值以中性分數（0.5）計 | 涵蓋率低時分數不會被少數指標拉高，但會把「沒資料」當成「普通」 | 不採用：維持重新正規化，用 50% 財務涵蓋率下限處理最極端的情況 |
| 依盤勢調整門檻（例如依當天分數分布） | 空頭時也會有精選股，但需要另外回測，也會讓規則不再固定 | 不採用 |
| 機器學習選股 | 可用的訓練資料只有約 47 個月 × 50 檔，同月份的樣本高度相關，相對於 24 個指標太少；規則式分數可以拆回各指標與權重 | 不採用 |

## Implementation Plan (as built)

本節是現況程式碼的對照表（EGM 審查以這個標題為分界，所以不編號）。路徑相對於儲存庫根目錄。

### 程式對照

1. **設定**：`config/stock_screener.yaml` 由 `stock_screener/config.py` 的 `parse_config()` 解析。
   - `market_overrides` 的 `technical`、`fundamental`、`chip` 以 `_merge()` 逐指標合併。
   - `weights` 由 `_weights()` 逐面向覆寫；技術面與財務面權重必須大於 0，否則載入設定時報錯。
   - `filters.min_avg_turnover` 拆到各市場的 `Market.min_avg_turnover`。
2. **主流程**：`stock_screener/cli.py` 的 `_run()`。
   - `make_sources()` 建立 Yahoo 來源與 FinMind 來源，並以 `resolve.load_tw_list()` 載入台股清單。
     - 需要籌碼、且沒有加 `--no-chips` 時，才把 FinMind 來源交給籌碼使用。
   - 讀 `reports/stocks/diagnoses.json`（`diagnose.load_store()`），把已診斷個股放進 `extra`。
   - `run_screen()` 呼叫 `_fetch()`，抓選股範圍與 `extra` 的日 K、財務、籌碼與產業別，再對每個市場呼叫 `screen_market()`。
     - 對每一列呼叫 `diagnose.diagnose_row()`。
     - `_fundamentals_age()` 依 `load_fundamentals(fetched=…)` 回傳的抓取日期，補上資料狀態的最舊日期與沿用舊資料檔數。
     - 選股範圍以外的已診斷個股由 `_score_extra()` 評分，是否計籌碼跟著該市場的選股結果。
   - 接著依序執行：
     1. `attach_news()`（`news.fetch_news()`，選用）
     2. `commentary.write_commentary()`（選用）
     3. `report.build_snapshot()` 與 `report.write_reports()`
     4. `_track()`
     5. 有診斷紀錄時，以 `_store_rows()` 與 `diagnose.save_store()` 更新診斷紀錄
     6. 有 `--site` 時，以 `page.write_site()` 輸出網頁（workflow 不使用）
     7. `_summary()` 印出摘要
   - 結束碼：每個要求的市場都至少有一檔算出綜合分數，才回傳 0；否則回傳 1。
3. **資料**：`stock_screener/data.py`。
   - `YahooSource.history()` 與 `info()` 抓取資料。
   - `load_fundamentals()` 讀寫財務快取，並以 `is_complete()` 判斷資料是否完整。
4. **籌碼**：`stock_screener/chips.py`。
   - `FinMindSource.dataset()`：發送請求，處理限流（402 後停止）與重試。
   - `load_chips()`：用 3 個執行緒抓取。
   - `chip()`：計算籌碼指標、分數與訊號。
5. **評分**：`stock_screener/scoring.py`。
   - `ramp()`、`weighted()`：分數換算工具。
   - `technical()`：技術面評分，用到 `stock_screener/indicators.py` 的 `sma`、`rsi`、`macd`、`kd`、`crossed_up`。
   - `fundamental_metrics()`、`fundamental()`：財務面評分。
   - `check_filters()`：必要條件。
   - `composite()`：綜合分數。
   - `screen_market()`：
     - 先算出每檔的籌碼分數，算得出分數的股票不足 80% 時，全市場不計籌碼；
     - 再評分、排序、挑選精選股；
     - 對每一列呼叫 `stock_screener/levels.py` 的 `levels()` 計算進出場點位；
     - 算出資料狀態的價格、財務、籌碼股數（`data_status`）。
   - **改評分規則時**：`scoring.py`、`chips.py`、`levels.py` 的規則也要同步改到 `stock_screener/live.js`（網頁即時診斷）。`tests/test_live_js.py` 會比對兩邊的結果。
6. **輸出**：
   - `stock_screener/report.py`：
     - `build_snapshot()` 組快照；
     - `render_markdown()` 產生 `.md`；
     - `data_status_text()` 把資料狀態寫成一行文字；
     - `write_reports()` 寫入日期檔與 `latest.json`，並以 `_first_published()` 保留第一次發布的精選。
   - `stock_screener/commentary.py`：`write_commentary()` 以結構化輸出（`Commentary`、`MarketView`、`PickComment`）呼叫 Claude。模型依序取 `--model`、環境變數 `STOCK_SCREENER_MODEL`、程式內的預設值。
   - `stock_screener/track.py`：`update()` 依序呼叫 `load_reports()`、`build()`、`_curve()`，寫入 `track.json`。`cli._track()` 遇到任何錯誤時保留舊檔。
   - `stock_screener/page.py`：`write_site()` 產生網頁（由 `pages.yml` 的 `site` 指令呼叫）。
7. **Workflow**：`.github/workflows/stock-screener.yml`。
   - 排程與手動執行（輸入 `market`、`no_llm`）。
   - 只安裝 `requirements.txt`，不跑測試。
   - commit，推送失敗時失敗。
   - 呼叫 `.github/workflows/pages.yml`，先跑測試再建網頁。

### 寫在程式裡的門檻

不在設定檔中，要改請改程式：

| 規則 | 值 | 位置 |
|---|---|---|
| 籌碼資料股數門檻 | 80% | `scoring.screen_market(min_chip_coverage=0.8)` |
| 財務涵蓋率下限 | 50% | `scoring.check_filters` |
| 技術面最少日 K | 130 根 | `scoring.MIN_BARS` |
| 籌碼觀察期間 | 20 日／近 10 日 | `chips.WINDOW`／`chips.STREAK_WINDOW` |
| FinMind 抓取期間 | 50 個日曆天 | `chips.load_chips` |
| 融資餘額下限 | 100 張 | `chips.chip` |
| Yahoo 財務重試 | 2 次 | `data.YahooSource(retries=2)` |
| Yahoo 日 K 每批 | 40 檔 | `data.YahooSource.history` |
| 台股清單快取 | 7 天 | `resolve.load_tw_list(max_age_days=7)` |

設定檔中的值有：`top_n`、`min_score`、`weights`、`filters`（ROE、EPS、負債比、年線、成交金額）、`fundamentals_max_age_days`、`history`，以及各指標的權重與門檻。

### 測試

測試位於 `tests/test_stock_screener.py`，使用合成 K 線與假資料來源，不需要網路。

| 規則 | 測試 |
|---|---|
| `ramp` 遞增與遞減兩個方向，結果限制在 0–1 | `test_ramp_both_directions_and_clamps` |
| RSI、MACD、KD 等指標計算 | `test_indicators` |
| 技術面偏好多頭排列；日 K 不足 130 根不計分 | `test_technical_prefers_uptrend` |
| 財務面評分；金融股不計部分財務指標；EPS ≤ 0 時本益比得 0；-KY 股不計自由現金流殖利率 | `test_fundamental_scores_and_financials` |
| 市場覆寫逐指標合併 | `test_market_overrides_merge` |
| 權重逐面向覆寫；缺技術或財務權重時報錯 | `test_market_weight_overrides_merge_per_facet` |
| 整體流程：精選、必要條件第 2–7 項、財務快取 3 天內不重抓、診斷結果、網頁輸出 | `test_run_pipeline_picks_and_reports` |
| 不完整的財務資料會重抓，且不覆蓋既有的完整資料（含過期的完整資料） | `test_incomplete_fundamentals_are_refetched_and_never_replace_good_data` |
| 法人買超時籌碼面得分 | `test_chip_scores_institutional_buying` |
| FinMind 限流後停止請求（單執行緒） | `test_chip_rate_limit_stops_requests` |
| 籌碼資料股數不足時全市場不計籌碼；診斷跟隨選股結果 | `test_chip_dropped_for_whole_market_when_coverage_is_low` |
| 籌碼門檻只計算算得出籌碼分數的股票 | `test_chip_coverage_counts_usable_chip_scores_not_empty_answers` |
| Claude 點評的結構化輸出 | `test_commentary_uses_structured_output` |
| 消息面附加到報告與網頁 | `test_attach_news_and_page` |
| 選股範圍以外的個股診斷與診斷紀錄 | `test_diagnose_outside_universe_and_store` |
| 診斷結果與點位 | `test_diagnosis_levels` |
| 績效追蹤：起算價、報酬、超額報酬、同一進場日只算第一份、每日組合 | `test_track_performance` |
| 同一天重跑時，追蹤第一次發布的精選 | `test_same_day_rerun_keeps_first_published_picks_for_tracking` |
| 任一市場沒有分數時結束碼為 1 | `test_run_fails_when_a_requested_market_has_no_scores` |
| 資料狀態：價格與財務股數、最舊財務日期、沿用舊資料檔數 | `test_data_status_reports_coverage_and_stale_fundamentals` |
| 資料狀態：台股算得出籌碼分數的股數 | `test_tw_data_status_counts_usable_chips` |
| 網頁即時診斷與 Python 評分在測試案例（3 組隨機種子）上結果相同 | `tests/test_live_js.py::test_js_matches_python` |

**執行方式**

- 全部：`pip install -r requirements-dev.txt && python -m pytest -q`。
- 單一測試：例如 `python -m pytest -q tests/test_stock_screener.py::test_track_performance`。
- `tests/test_live_js.py` 需要 `node`，沒有安裝時會自動略過。GitHub 的 `ubuntu-latest` 已內建 node。

**未涵蓋**

- 必要條件：
  - 第 1 項（技術資料不足）；
  - 缺值放行的各種組合；
  - 金融股免除負債比限制。
- 籌碼：
  - 80% 門檻的邊界值；
  - FinMind 網路重試；
  - 3 個執行緒同時遇到限流。
- 評分與精選：
  - 財務涵蓋率介於 0 與 50% 之間的情況；
  - `weighted()` 的單獨測試；
  - `top_n` 截斷與 `min_score` 門檻（測試只有一檔精選）。
- 執行與輸出：
  - `_track()` 失敗時保留舊檔；
  - 點評失敗、被拒絕或沒有精選股時的處理；
  - `--no-chips`、`--no-news`；
  - 財務快取跨多次執行持續沿用；
  - 假日執行。
