# Stage 6: Comprehension Test

Target: `docs/designs/screening_pipeline.md`.

- FeatureRange: lines 1–202.
- DetailedRange: lines 203–245.

Reviewer: `egm-comprehension`. It ran in a fresh context, read only the target document and applied no document standard.

## Paraphrase: FeatureRange

**What this describes:** This is a design document that describes the daily screen as it is currently built. The command `python -m stock_screener run` takes a fixed list of 50 Taiwan stocks (台灣 50 constituents) and 50 US large-cap stocks, both from `config/stock_screener.yaml`. It picks up to 10 "精選股" per market. The goal is to show the user a few stocks with good fundamentals and an upward trend, without the user reading statements or charts. The rules are fixed and reproducible, it uses only free data, and it publicly tracks how the picks perform afterwards. It does not predict prices, give buy or sell advice, update during the trading day, or cover the whole market.

**How it works, per this document:**

- **Schedule:** A GitHub Actions cron job runs at UTC 22:41 Monday to Friday, which is 06:41 Taipei time Tuesday to Saturday, after the US close.
- **Data:** For 100 stocks plus ^TWII and ^GSPC it pulls 2 years of adjusted daily bars from Yahoo. It also pulls Yahoo `Ticker.info` fundamentals, cached for 3 days. If an incomplete fetch comes back, it never overwrites complete old data, and that old data is reused with no age limit. For Taiwan only, it pulls FinMind institutional flows, margin data and foreign holdings, and stops requesting when FinMind returns HTTP 402 or "upper limit".
- **Facet scores:** Each indicator is mapped to 0–1, mostly with a linear `ramp`. Each facet (technical, fundamental, and chips for Taiwan only) is the weighted average of the indicators that have data, times 100. Missing indicators only lower "coverage".
- **Exclusion filters:** A stock is excluded if any of these holds:
  - it has no technical score;
  - it has no fundamental score, or fundamental coverage is under 50%;
  - it has low turnover, ROE < 5%, EPS ≤ 0, debt/equity > 250% (non-financials only), or close < MA240.

  The last five filters let the stock through when the value is missing.
- **Composite score:**
  - Taiwan: 0.35 tech + 0.45 fund + 0.20 chips.
  - US: 0.45 tech + 0.55 fund.
  - If a Taiwan stock has no chip score, the weights are renormalised.
  - If fewer than 80% of Taiwan stocks have chip data, chips are dropped for the whole Taiwan market that run.
- **Picks:** The top 10 non-excluded stocks with a composite of at least 60.
- **Outputs:** Optional Google News (not scored) and optional Claude commentary. It writes dated JSON and MD reports, updates `track.json` (entry price is the first close on or after the report date, with returns at 5/20/60 days and versus the index), commits, and republishes GitHub Pages.
- **Known risks the document lists:** survivorship bias, a backtest that used a different fundamentals source, missing values passing the filters, a stale cache with no age limit, chip scores that appear on some days and not others, a fixed threshold of 60, a backtest that is not significant, and no fees or taxes in tracking.

## Paraphrase: DetailedRange

This section maps the design to the code:

1. `config.py parse_config()` merges per-market overrides one indicator at a time and splits the turnover threshold out per market.
2. `cli.py _run()` does the following, in order:
   - builds the sources (`make_sources`);
   - fetches everything (`run_screen`/`_fetch`) and calls `screen_market()` for each market;
   - runs news, then the optional commentary, then snapshot and reports, then tracking, then the diagnoses update;
   - exits with 0 if any market produced any composite score, otherwise 1.
3. Other modules:
   - `data.py`: Yahoo access and the fundamentals cache.
   - `chips.py`: FinMind access with rate limiting, 3 threads, and chip scoring.
   - `scoring.py`: ramp, weighted, the facet scores, filters, composite, and `screen_market` (chip-coverage guard, ranking, picks, and levels).
   - `report.py`, `commentary.py` and `track.py`: outputs.
   - The workflow YAML: schedules, runs, commits, and calls `pages.yml`.
4. A table maps 12 rules to pytest tests, using synthetic bars and fake sources. The document lists what is not tested:
   - the combinations of missing values that pass the filters;
   - renormalisation when only some stocks lack chip data;
   - indefinite reuse of the fundamentals cache;
   - runs on holidays.

## Findings

0 Blockers, 5 Majors, 12 Nits.

### C1. 🟡 Major: exit code 1 is never tied to workflow behaviour

Citation: Implementation Plan item 2, "結束碼：任一市場有任何綜合分數就回傳 0，否則回傳 1".

The FeatureRange never says the run can fail. It also never says what happens when it exits with 1: does the GitHub Actions job fail, is the commit or the Pages publish skipped, does an old report stay up?

**Fix:** In §3 or §8, state when the run exits with 1 and what the workflow then does.

### C2. 🟡 Major: MACD and RSI rules are incomplete (§5.1)

- MACD: the table does not say which combination of sign and direction gives which score.
- RSI: the table gives no rule for 30–55 or 70–80.
- The document's own goal is "規則固定、可重現", yet a reader has to guess here.

**Fix:** List all four MACD cases. State how RSI is interpolated between the listed points.

### C3. 🟡 Major: coverage denominator for financial and -KY stocks is ambiguous

Citation: §2 "涵蓋率", §5.2, §6.1 item 2.

It is unclear whether indicators excluded by rule leave the denominator or count as missing. That decides whether a bank can fall under the 50% filter.

**Fix:** State it explicitly.

### C4. 🟡 Major: the weight backtest is cited but never described

Citation: §9 rows, §10.

The document does not say:

- what was backtested;
- what the t-statistic measures;
- which weight combinations were compared;
- where the backtest lives.

**Fix:** Add one paragraph describing the backtest, or link to `reports/backtest/README.md`.

### C5. 🟡 Major: unexplained side effects of the pipeline

Citation: §3 "更新 diagnoses.json"; Implementation Plan item 5 "排序、精選與點位".

`diagnose` and `levels` are out of scope, yet the run updates `diagnoses.json` and computes 點位.

**Fix:** For each step, add one sentence saying what it updates, where it writes, and whether a failure there blocks the run.

### C6. 🟢 Nits

1. The glossary entry "值缺漏時不淘汰" contradicts §6.1 items 1–2. Write "第 3–7 項…".
2. The glossary says "均線排列用固定的評分曲線", but §5.1 defines trend as four checks worth 1/4 each.
3. A stock with 130–239 bars has no MA240, so filter 7 passes it because the value is missing. State that this is intended.
4. The completeness check includes 淨利率, which is not a scoring indicator. Explain why.
5. Two cache cases are not described: an incomplete entry under 3 days old, and incomplete data when no old data exists.
6. The §6.3 80% base is unclear: is it the 50 configured stocks, or the stocks that have prices?
7. §9 "FinMind 限流時…" is imprecise. The drop happens only when coverage falls below 80%.
8. Some units are implicit:
   - NTD for the turnover threshold;
   - shares versus 張 in §5.3;
   - the PEG formula and source;
   - the benchmark used for excess return in §7.
9. The switches for optional features are not named (news config key, workflow input names).
10. "3 次請求" and "3 個執行緒" are easy to confuse. Say what is retried, and on which errors.
11. "台股清單" in Implementation Plan item 2 is undefined.
12. For "金融股", name the Yahoo field: `sector` or `industry`.
