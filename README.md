# 台股 / 美股績優選股(`stock_screener`)

每個交易日自動抓 Yahoo Finance 的日 K 與財務資料,依**技術指標**與**財務指標**(台股另加**籌碼指標**)各算一個 0–100 分,先淘汰不符必要條件的股票,再依綜合分數選出台股、美股各前 10 檔精選股;設定 `ANTHROPIC_API_KEY` 時,由 Claude 撰寫市場總結與每檔精選股的點評(只根據數據,不編造新聞或目標價)。

另有**個股診斷**:輸入任何台股或美股的代號或公司名稱(例如 `2330 聯發科 AAPL 輝達`),用同一套規則判斷是否為績優股,並列出優勢、弱點與未通過的條件。

## 運作流程

```
config/stock_screener.yaml(選股範圍、權重、門檻)
        │
        ▼
Yahoo Finance:2 年日 K(含大盤 ^TWII / ^GSPC)+ 財務資料(快取 3 天,data/stock_screener/fundamentals.json)
FinMind(台股):三大法人買賣超、融資融券、外資持股比例(近 50 天)
        │
        ▼
技術面分數                         財務面分數                       籌碼面分數(台股)
  均線多頭排列 MA20/60/120、MA60 斜率    ROE、營益率、毛利率               外資 20 日買賣超 / 成交量
  6 個月動能、3 個月相對大盤強弱          營收 / 盈餘年增率                 投信 20 日買賣超 / 成交量
  RSI(14)、MACD 柱狀體、KD(9,3,3)        負債比、流動比、自由現金流殖利率   近 10 日法人買超天數
  距 52 週高點、量能(5 日 / 60 日均量)   本益比、PEG、現金殖利率           外資持股比例變化、融資餘額變化
        │
        ▼
必要條件:成交金額、ROE ≥ 5%、EPS > 0、負債比 ≤ 250%(金融股除外)、股價在年線之上
        │
        ▼
綜合分數:台股 = 技術 × 0.35 + 財務 × 0.45 + 籌碼 × 0.20;美股 = 技術 × 0.45 + 財務 × 0.55
→ 門檻 60 分 → 每個市場前 10 檔
        │
        ▼(選用)Claude:市場總結 + 每檔點評
        ▼
reports/stocks/YYYY-MM-DD.md / .json、GitHub Pages
```

- 每個指標以線性映射換成 0–1:數值 ≤ `bad` 得 0、≥ `good` 得滿分(本益比、負債比這類越低越好的指標,`bad` 大於 `good`)。RSI、MACD、KD、均線排列用固定的評分曲線,例如 RSI 55–70 滿分、> 80 視為過熱扣分。
- 缺資料的指標不計入,只降低該面向的「資料涵蓋率」;財務資料涵蓋率低於 50% 的股票不列入精選。
- 金融股(Yahoo 產業為 Financial Services)不計負債比、流動比、自由現金流與毛利率。
- 訊號標籤:均線多頭排列、MACD / KD 黃金交叉、接近 52 週新高、量增、強於大盤、RSI 過熱、跌破季線;籌碼:外資 / 投信連買 N 日、土洋同買、融資大增、外資大賣。

## 籌碼面(台股)

資料來自 [FinMind](https://finmindtrade.com/) 免費資料集(每檔約 3 次請求)。買賣超以「20 日買賣超股數 ÷ 同期成交量」計算,股本大小不同的股票也能比較;融資餘額減少代表籌碼較安定,得分較高。

- FinMind 免金鑰每小時約 300 次請求。建議到 finmindtrade.com 免費註冊,把 API token 設成 repo secret `FINMIND_TOKEN`(Settings → Secrets and variables → Actions),上限會提高。
- 若請求次數用完,選股範圍內取得籌碼資料的股票不到 80% 時,該次台股綜合分數**全部不計籌碼面**(報告與網頁會註明),避免有的股票有籌碼分數、有的沒有而無法比較。
- 大戶持股分布(集保)需要 FinMind 付費等級,目前未納入。

## 個股診斷

輸入一或多檔股票的代號或名稱(空白或逗號分隔):

| 輸入 | 解析為 |
|---|---|
| `2330`、`2330.TW`、`台積電`、`臺積電` | 2330.TW(上市) |
| `5274`、`信驊` | 5274.TWO(上櫃自動判斷) |
| `聯發`(部分名稱) | 2454.TW 聯發科;有多個相似名稱時列出其他候選 |
| `AAPL`、`apple`、`microsoft` | 美股代號(英文名稱以 Yahoo 搜尋) |
| `輝達`、`蘋果` | 美股中文名稱,對照設定檔的 `us_aliases`(可自行新增) |

判定(與每日選股同一套規則):

- **績優股**:通過所有必要條件,且綜合分數 ≥ 60(每日精選 = 績優股中分數最高的 10 檔)
- **觀察**:分數 ≥ 50,或分數達標但有未通過的必要條件
- **不符合**:其餘;**資料不足**:沒有足夠資料可評分

每檔會列出綜合與各面向分數、勝過選股範圍內多少比例的股票、最多 5 項優勢與弱點(附原始數值),以及技術與籌碼訊號。

三種用法:

1. **網頁**「個股診斷」分頁(給一般使用者,不需要 GitHub 帳號、權杖或任何設定):輸入代號或名稱按「診斷」,
   瀏覽器會即時抓最新資料、用同一套規則評分,每檔約 2–5 秒,任何上市櫃台股或美股都可以。網址可分享,例如 `…/#diag=2330 AAPL`。
   - 程式是 `stock_screener/live.js`(純 JavaScript,建置網頁時內嵌),與 Python 版的評分由 `tests/test_live_js.py` 比對,確保一致。
   - 台股:直接向 FinMind 公開 API 取得日 K(依除權息還原)、季報(近四季 TTM)、本益比 / 殖利率、三大法人、融資、外資持股。
     免金鑰每位訪客每小時約 300 次請求,一檔台股約 10 次,約可診斷 30 檔;超過時改顯示已存的結果並提示稍後再試。
   - 美股:股價即時向 FinMind 取得;財務指標因瀏覽器無法直接向 Yahoo 取資料,由 GitHub Actions「更新美股財務資料」
     (`.github/workflows/us-fundamentals.yml`)每天更新到 `data/stock_screener/us_fundamentals.json`,範圍是市值約 50 億美元以上的公司
     (約 1,400 檔,每次更新最舊的 400 檔)。範圍外的美股只能評估技術面。
   - 即時診斷的台股財務指標來自 FinMind 季報,每日精選則用 Yahoo 的財務資料,兩者分數可能略有差異。
2. **GitHub Actions**(管理者):Actions →「個股診斷」→ Run workflow,在「股票」欄輸入代號或名稱。結果會顯示在該次執行的 Summary,並存進 `reports/stocks/diagnoses.json`(網頁上的「最近診斷」);之後每天的選股排程也會自動更新這些股票的診斷。
3. **命令列**:`python -m stock_screener diagnose 2330 聯發科 AAPL 輝達`(加 `--save` 存進網頁用的診斷紀錄,`--json` 輸出 JSON)。

## 消息面(台股)

每日選股時,會用 Google News 為每檔台股做近三日的消息面評比(`stock_screener/news.py`):

- **資料來源**:Google News 搜尋 RSS(`news.google.com/rss/search`,免費、不需金鑰。Google 沒有官方的 News API,
  RSS 是取得 Google 新聞搜尋結果的標準方式)。查詢「公司名稱 OR 代號」,限近 3 天、繁體中文台灣版。
- **計算方式**:只計標題提到公司名稱或代號的新聞,重複轉載只算一次。每則標題用財經關鍵字判斷正面、負面或中性,
  例如創新高、上修、接單、買超是正面;下修、虧損、砍單、賣超是負面。公司名稱本身不列入判斷,避免像「旺宏」的「旺」被誤判。
- **分數**:消息面 = 50 + 50 × (正面 − 負面) / (正面 + 負面 + 2)。≥ 60 為偏多,≤ 40 為偏空,其餘為中性。
- **顯示位置**:精選股卡片、完整排名的「消息」欄、個股診斷與每日報告。網頁上可直接點開新聞標題。
- **不計入綜合分數**:沒有免費的歷史新聞資料可以回測驗證,所以消息面只當參考評比。
  天數與市場可在設定檔的 `news` 調整,`run --no-news` 可略過。
- **限制**:用關鍵字判斷,同一則標題好壞消息混雜時可能判斷錯;新聞多半是當天的盤勢與法人進出,和財報一樣有時效性。

## 建議進出場點位

精選股卡片、個股診斷與每日報告都會附上依技術面規則計算的參考點位(`stock_screener/levels.py`,網頁即時診斷用 `live.js` 的相同計算):

- **進場區間**:月線 MA20 ± 0.5 × ATR(14),追價風險最低的位置
- **停損價**:MA20 − 2 × ATR,收盤跌破就出場;**參考目標**:MA20 + 4 × ATR(風險報酬比 1 : 2);52 週高點若在中間列為壓力
- **狀態**:在區間內 → 可分批進場;高於區間 → 可買進(追價風險較高,建議分批);
  跌破月線但在季線之上 → 可買進(低於月線,留意停損);股價或月線在季線之下 → 趨勢偏弱、暫不建議進場
- 台股價格依證交所升降單位取整。「績優股」判斷的是體質,點位判斷的是時機,兩者可能不同(例如績優股但暫時趨勢偏弱)。
- **回測結果**(`reports/backtest/levels/`,台股 2023–2026):完整照點位操作(等拉回才買、跌破季線出場、達目標賣一半)
  年化 +19.7%,月底直接買進是 +72.0%。原因是等拉回會錯過強勢股,季線出場容易被洗掉。
  只用停損、或只排除趨勢偏弱,與直接買進沒有顯著差異。因此點位只當風險參考,不當硬性的買賣時機。

## 產業排名

網頁「產業排名」分頁:台股全部上市櫃普通股(約 2,100 檔)、美股市值約 50 億美元以上的公司(約 1,400 檔),依產業分組排名,
列出每個產業的績優股數量、平均分數,以及前 20 名(綜合、技術、財務分數、6 個月漲跌、ROE、本益比、殖利率、營收年增、市值)。
點股票名稱會跳到「個股診斷」做完整的即時診斷。

- 判定規則與每日選股相同(通過必要條件且綜合分數 ≥ 60 為績優股)。台股全市場的籌碼資料超過 FinMind 免費額度,所以產業排名不計籌碼面,
  綜合分數 = 技術 35% : 財務 45%(換算為 44% : 56%)。台股產業別來自 FinMind(上市 / 上櫃同類別合併),美股用 Yahoo 的 11 個產業類別。
- 由 workflow「更新財務資料與產業排名」(`.github/workflows/us-fundamentals.yml`)每天台灣時間 17:17 更新:先輪流更新最舊的一批
  台股 / 美股財務資料(`tw_fundamentals.json`、`us_fundamentals.json`),再抓全部股價計算排名(`reports/stocks/sectors.json`),然後重新發布網頁。
- 命令列:`python -m stock_screener tw-fundamentals --max 50`、`python -m stock_screener sectors`。

## 安裝成 App(手機 / 電腦)

網站是 PWA(漸進式網頁應用程式),不用上架 App Store,直接從網站安裝:

- **Android / 電腦(Chrome、Edge)**:開啟網站,點右上角的「安裝 App」按鈕(或瀏覽器網址列的安裝圖示)。
- **iPhone / iPad**:用 Safari 開啟網站,點下方「分享」→「加入主畫面」。網站上的「安裝 App」按鈕也會顯示這個說明。

安裝後會以全螢幕、獨立視窗開啟,有自己的圖示。內容和網站同步:連線時永遠讀取最新選股結果;離線時顯示上次存下的版本(個股即時診斷需要連線)。
相關檔案在 `stock_screener/static/`(manifest、service worker `sw.js`、圖示),建置網頁時會一起輸出。

## 使用方式

```bash
pip install -r requirements.txt

python -m stock_screener run                 # 台股 + 美股,輸出 reports/stocks/
python -m stock_screener run --market tw     # 只跑台股
python -m stock_screener run --no-llm --site site/stocks   # 不呼叫 Claude,同時輸出網頁
python -m stock_screener run --no-chips      # 不抓台股籌碼資料
python -m stock_screener diagnose 2330 聯發科 AAPL 輝達   # 個股診斷
python -m stock_screener explain 2330.TW     # 查看單一股票在最近一次結果中的評分細節
python -m stock_screener site -o site/stocks # 用最近一次結果產生網頁
python -m stock_screener us-fundamentals --max 50   # 更新網頁即時診斷用的美股財務資料
```

網頁(GitHub Pages 的 `https://<帳號>.github.io/<repo>/`,`/stocks/` 也導向同一頁;第一次請到 repo 的 Settings → Pages,把 Source 設為「GitHub Actions」):每個市場的精選股卡片(技術 / 財務 / 籌碼分數、關鍵指標、訊號、AI 點評)、可排序與搜尋的完整排名(含未入選原因,點股票名稱可看診斷)、近期入選紀錄與連續入選次數,以及「個股診斷」分頁。

## 每日自動執行(GitHub Actions)

`.github/workflows/stock-screener.yml`:週一至週五台灣時間 06:41(美股收盤後)執行,commit 報告後重新發布網站。手動執行可指定市場或不呼叫 Claude。Claude 點評需要在 repo 的 Settings → Secrets and variables → Actions 設定 `ANTHROPIC_API_KEY`;模型可用 `STOCK_SCREENER_MODEL` 環境變數或 `--model` 指定。台股籌碼建議設定 `FINMIND_TOKEN`(見上方〈籌碼面〉)。

`.github/workflows/diagnose.yml`:手動執行的「個股診斷」(見上方)。

## 設定(`config/stock_screener.yaml`)

| 項目 | 說明 |
|---|---|
| `markets.<key>.stocks` | 選股範圍。預設台股為台灣 50 成分股、美股為 50 檔大型股;台股上市加 `.TW`、上櫃加 `.TWO` |
| `weights` / `min_score` / `top_n` | 綜合分數權重、入選門檻、每個市場的精選檔數 |
| `filters` | 必要條件(設為 0 或刪除即關閉) |
| `technical` / `fundamental` / `chip` | 每個指標的權重與 `bad` / `good` 門檻 |
| `market_overrides` | 個別市場覆寫權重與門檻,例如台股加入籌碼面權重、本益比與殖利率標準 |
| `us_aliases` | 個股診斷用的美股中文名稱對照(台股名稱自動查詢) |

## 開發

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

測試使用合成的 K 線與假的資料來源 / Claude client,不需要網路或金鑰。

## 注意事項

- 台股代號與名稱清單快取在 `data/stock_screener/tw_stocks.json`(每 7 天更新,不含興櫃股票)。
- 財務資料來自 Yahoo Finance(最近一季年增率、TTM 比率),可能有延遲或缺漏,請以公司公告為準;`-KY` 等以外幣編製財報的股票不計自由現金流殖利率。
- 分數為**相對排序**:大盤走弱時精選股也可能在季線之下,請搭配「訊號」與個股細節判斷。
- GitHub Pages 是公開網址(已設 robots.txt 禁止搜尋引擎收錄),選股結果任何拿到網址的人都看得到。
- 結果僅供研究參考,不構成任何投資建議。
