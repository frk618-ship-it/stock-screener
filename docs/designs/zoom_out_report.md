# Stage 5: Initial Zoom Out Review

Target: `docs/designs/screening_pipeline.md` (full file).
Reviewers: `egm-zoom-out` (standard: zoom-out-standard) and `egm-inventive-catalyst` (Mode: REVIEW). Each ran in a fresh context.
GoldfishContext: `config/stock_screener.yaml`; `stock_screener/{config,data,chips,scoring,cli,report,track,commentary,backtest}.py`; `.github/workflows/stock-screener.yml`; `reports/backtest/README.md`.

## Part A: egm-zoom-out

**Verdict: Pass with required changes.** 0 Blockers, 4 Majors, 4 Nits.

- The objective is clear and the design is simple: one pass, rule-based, config-driven.
- No YAGNI or reinvention problems were found.
- Every factual claim was checked against the code and matches, test names included. The one exception is the page content in §7, which was not verified because `pages.yml` was not supplied.

The Majors are not factual errors. In each one, the document's stated goals and the behaviour it describes disagree, and the document does not say which one wins.

### A1. 🟡 Major: "不挑結果" (§1) conflicts with how reruns are tracked (§7)

Citation: §1 "精選股發布後的實際報酬公開追蹤，不挑結果"; §7 "同一天重跑會覆寫同一份報告", "同一個進場日有多份報告時，只算最後一份".

- `write_reports` overwrites `YYYY-MM-DD.json` and `latest.json`.
- `track.build` keeps only the last report for each entry bar.
- So a manual rerun before the entry close silently replaces that day's tracked picks. Git history keeps the old commit, but `track.json` ignores it.

**Fix**, choose one:

- (a) Track the *first* published report per entry date. This is a one-line change to the dedup.
- (b) Keep "last wins", but count only scheduled runs, and record a rerun flag plus the overwritten picks in the snapshot.

### A2. 🟡 Major: the chip fallback is the weakest mixed configuration in the backtest

Citation: §6.2 "技術 : 財務 = 0.35 : 0.45"; §6.3; §9 "籌碼面時有時無".

- 0.35 : 0.45 normalizes to 44/56. That is the "不計籌碼(44/56/0)" row of `reports/backtest/README.md`.
- That row has the lowest Sharpe of the mixed sets (1.74) and averages −0.79% per month against the current weights (t = −1.64).
- The backtest never applies the 80% coverage guard, so this degraded mode was never exercised as a pipeline.

**Fix:**

- State in §9 that the fallback is the backtest's worst mixed weight set.
- Choose one response:
  - make `FINMIND_TOKEN` effectively required;
  - define an explicit fallback weight set chosen from the backtest;
  - accept the degradation and give the reason.

### A3. 🟡 Major: the "分數能比較" goal is not delivered by the coverage design

Citation: §1 "分數能比較"; §5.4 "面向分數仍可能很高"; §6.1 item 2; §9 "缺資料不淘汰".

- `weighted()` drops missing metrics from both the numerator and the denominator.
- So a fundamental score built on 50% of its weight competes directly with one built on 100%.
- The technical and chip sections have no coverage floor at all.

**Fix**, choose one:

- Reword the goal to "同一套規則，缺資料的指標不計入平均" and move comparability into §9 as an accepted trade-off.
- Adopt one rule, for example score missing metrics at a neutral 0.5, or set a coverage floor for every section.

### A4. 🟡 Major: degraded runs are silent; the exit code hides whole-market failures

Citation: Implementation Plan item 2 "任一市場有任何綜合分數就回傳 0"; §9 "報告不顯示資料日期"; §7.

- If the whole US market gets no Yahoo data, the run still exits 0, and an empty US report is committed and published.
- These failures are logged only:
  - missing prices;
  - fundamentals of unknown age;
  - track failures;
  - commentary failures.
- Only the chip drop is visible in the report, through `chip_note`.

**Fix:**

- Return non-zero if any requested market has zero scored rows.
- Add a per-market "資料狀態" block to the snapshot:
  - prices n/50;
  - fundamentals fresh versus cached, with the oldest `fetched` date;
  - chips n/50.
- This also closes the cache-age item in §9.

### A5. 🟢 Nit: §9 states the backtest/production mismatch without a decision

- The financial-stock classification also differs:
  - The backtest treats a stock as financial if its Chinese industry name contains "金融" (`backtest.py` line 203).
  - Production uses the Yahoo sector `Financial Services` / `Financial`.
- Add this difference to §9, and say whether it is accepted or will be aligned.

### A6. 🟢 Nit: §5 copies every YAML threshold and will drift

Add to each table: "數值為 `config/stock_screener.yaml` 的預設值，以設定檔為準".

### A7. 🟢 Nit: §3 and §4 leave out that diagnosed stocks share the same fetch and the FinMind quota

- `run_screen` adds stored diagnosis symbols before `_fetch`. Each diagnosed Taiwan stock costs 3 more FinMind requests.
- `levels` and `diagnose_row` run inside this pipeline even though §1 declares them out of scope.
- **Fix:** change the count to "100 檔＋已診斷個股＋2 個指數", and note the quota coupling.

### A8. 🟢 Nit: the root README disagrees on the schedule

- `README.md` line 186 says "週一至週五台灣時間 06:41".
- The cron runs Tuesday to Saturday in Taipei, and the design document is correct.
- Fix the README.

## Part B: egm-inventive-catalyst

**Verdict: false compromises present.** 0 Blockers, 4 Majors, 2 Nits. All findings are advisory (REVIEW mode). The document's factual claims match the code.

### B1. 🟡 Major: the backtest validates a different fundamentals pipeline from the one in production

Scope: §9 "財務資料來源與回測不同"; §4; §10.

- **False compromise:** "free data" and "validated behaviour" are treated as mutually exclusive.
- The repo already has a point-in-time FinMind path: `backtest.tw_metrics` (TTM, delayed to the filing deadline) feeds `sectors.fundamental_from_metrics`.
- The daily run still scores Taiwan stocks from Yahoo `info`, which does not record which quarter the numbers come from.
- So the 0.45 財務 weight and the "has stock-picking ability" claim (t ≈ 2–3.4) do not carry over to the live code. US weights are not backtested at all.

**Resolution:**

- Put one fundamentals adapter behind `fundamental()`.
- Make FinMind point-in-time quarterly metrics the primary Taiwan source for both the daily run and the backtest.
- Cache statements per quarter, and refetch only after a filing deadline passes.
- Keep Yahoo as a fallback and tag each row with its source.

**Liabilities:**

- Competes with chips for the FinMind quota.
- Taiwan and US would use different definitions.
- The cache schema has to record quarter identity.
- US still needs its own backtest.

### B2. 🟡 Major: on FinMind rate limits, the run must drop chips for the whole market or mix scoring bases

Scope: §6.3; §9 "籌碼面時有時無"; §4.

- **False compromise:** chip data is fetch-now-or-nothing. `load_chips` keeps nothing between runs.
- The metrics are 20-day windows, so yesterday's raw data is almost as good as today's.

**Resolution (stale-while-revalidate):**

- Persist the raw FinMind rows per stock under `data/stock_screener`.
- On a rate limit or failure, score from the last good snapshot within a bounded age (for example ≤ 2 trading days).
- Mark such rows `chip_stale` and report the data age.
- Apply the 80% rule to fresh-or-recently-stale coverage.
- Optionally fetch only the days since the last snapshot.

**Liabilities:** scores lag by a day or two; one more cached file; a new age parameter; stale paths need tests.

### B3. 🟡 Major: robustness to missing data is bought by weakening the filters

Scope: §6.1 "第 3–7 項的值缺漏時不淘汰"; §5.4; §10; §9.

- **Root cause:** the cache works at record level, and `is_complete` uses `any` over `CORE_KEYS`.
- A fresh response that has ROE but lacks `trailingEps` or `debtToEquity` replaces a record that had them.
- The EPS and D/E filters then pass because the values are missing.
- In the other direction, a complete but old record is reused indefinitely, and no date is shown.

**Resolution:**

- Merge each response field by field into a per-field last-known-good value, with a fetch date and a maximum age.
- Make filters three-valued: pass, fail, or unknown.
- Allow "unknown" only when no last-known value within the age limit exists.
- Show unknowns and data age in the report.
- Consider blocking `pick` (keeping the stock in the ranking) when a hard filter such as EPS is unknown.
- Optionally shrink sparse sections toward a neutral value instead of renormalizing.

**Liabilities:** mixed fetch dates within a record; cache migration; imputation can hide outages; fewer picks on days with real gaps.

### B4. 🟡 Major: report overwrites and "last report wins" conflict with "不挑結果"

Scope: §1; §7; §8.

- A same-day manual rerun overwrites `YYYY-MM-DD.json`. During market hours, yfinance may also include a partial bar for that day.
- `_run` returns 0 if any market has a score, so badly degraded runs are published like healthy ones.

**Resolution:**

- Write append-only timestamped snapshots, and keep `YYYY-MM-DD.json` as a pointer.
- Track the *first* published snapshot per entry date, and record reruns as corrections.
- Add a per-market health gate: mark weak runs `degraded`, exit non-zero, and do not replace the last healthy published view.

**Liabilities:** more files; an explicit correction path is needed; thresholds can raise false alarms; the tracker and the page must read the pointers.

### B5. 🟢 Nit: chip volume is aligned by tail length, not by date (§5.3)

Join the FinMind and Yahoo series on date before summing, and require a minimum number of overlapping days.

### B6. 🟢 Nit: the fixed `min_score` is accepted as uncalibrated (§9)

- A bounded adaptive threshold (for example derived from the day's score distribution, clamped to [55, 70], and logged) would keep the rule reproducible and calibrated.
- It needs its own backtest.
- "No picks in a bear market" may be intended behaviour.

## Overlap

- A1 and B4 are the same issue: rerun tracking. B4 adds the health gate.
- A4 and B4 overlap on silent degraded runs.
- A2 and B2 are the same issue: the chip fallback.
- A3 and B3 are the same issue: missing data and coverage.
- A5 and B1 are the same issue: backtest versus production.
