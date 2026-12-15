# Stage 9: Implementation Readiness Test

Target: `docs/designs/screening_pipeline.md`, DetailedRange lines 203–245. Mode: uninterrupted, single pass.

Reviewers (each in a fresh context):

| Reviewer | Standard |
|---|---|
| `egm-implementation-readiness` | implementation-readiness-standard |
| `egm-codebase-details` | implementation-readiness-standard |
| `egm-style` | persona vectors only |

**Orchestrator checks**

- **Confirmed:** `config.py:63` replaces `weights` wholesale; it does not merge them.
- **Corrected:** Part A M1 says the `live.js` parity test "never runs in CI". `test.yml` does not install node explicitly. However, GitHub's `ubuntu-latest` runner image ships with Node.js, so `test_live_js.py` most likely runs in CI. The skip only applies on machines without node. The doc should still state the node requirement. This finding is downgraded to a Nit.

## Part A: egm-implementation-readiness

**Verdict: Needs revision.** 0 Blockers, 3 Majors (after the downgrade), 6 Nits.

Every file, function and test name in the plan exists. Every behaviour claim it checked matches the code. Phasing does not apply to an as-built map.

### A1. 🟢 Nit (downgraded from Major): scoring changes must be mirrored in `stock_screener/live.js`

`tests/test_live_js.py` compares `live.js` with `technical()`, `chip()`, `fundamental()` and `levels()`. It is skipped when `node` is missing.

**Fix:** In item 5, add that any rule change in `scoring.py`, `chips.py` or `levels.py` must also be made in `live.js`. Add that the test needs `node`.

### A2. 🟡 Major: the plan does not say which thresholds are in config and which are hard-coded

Hard-coded values:

| Rule | Value | Location |
|---|---|---|
| Chip coverage | 80% | `scoring.py:285` (`min_chip_coverage`) |
| Financial coverage | 50% | `scoring.py:251` |
| Minimum bars | 130 | `scoring.py` `MIN_BARS` |
| FinMind lookback | 50 days | `chips.py:107` |
| Chip windows | 20 / 10 days | `chips.py` `WINDOW` / `STREAK_WINDOW` |
| Yahoo retries | 2 | `data.py:46` |
| Price batch size | 40 | `data.py:54` |

The rest come from YAML: `top_n`, `min_score`, weights, filters, `fundamentals_max_age_days`, `history`.

**Fix:** add a table with the columns rule, value, and location.

### A3. 🟡 Major: `market_overrides.weights` is replaced, not merged

This is the same defect as B1 below.

### A4. 🟡 Major: item 6 is too coarse to locate §7

The plan should name these functions:

- `build_snapshot`, `render_markdown`, `write_reports`
- `write_commentary` and its schema
- `track.update` → `load_reports` → `build`
- `cli._track`
- `_store_rows` / `save_store`
- `page.write_site`

It should also map `diagnose_row`, `levels()` and `indicators.py`. These run on every row.

### A5. 🟢 Nits

1. `test_run_pipeline_picks_and_reports` also covers filters 3–7, `財務資料不足`, cache refetch counts, and the site build. Filter 1 (`技術資料不足`) is not asserted.
2. The 「未涵蓋」 list is missing:
   - the exit code
   - the `min_score` / `top_n` cutoff and the "fewer than 10 picks" case
   - financial coverage between 0 and 50%
   - `_track`'s fallback
   - the 5 / 20 / 60-day returns
   - `weighted()` on its own
   - the D/E exemption for financial stocks
3. `test_indicators` is missing from the table.
4. The plan does not show how to run a single test (`pytest tests/...::test_x`).
5. Items 3–6 should use full `stock_screener/...` paths.

## Part B: egm-codebase-details

**Verdict: Does not pass.** 1 Blocker, 5 Majors, 6 Nits.

What was checked and matched:

- Every function in the map exists at its stated path.
- All 12 test names exist. `test_js_matches_python` is parametrized over seeds 1, 7 and 42.
- The `_run` call order matches `cli.py:274-288`.
- The exit-code claim matches `cli.py:296`.
- 3 FinMind workers.
- The `pages.yml` call with the sha.

### B1. 🔴 Blocker: "`market_overrides` 以 `_merge` 逐指標覆寫" is false for `weights`

`config.py:60-61,64` merges `technical`, `fundamental` and `chip`. `config.py:63` replaces `weights` as a whole.

Today's tw override lists all three weights, so the output is correct. But if someone follows the doc and writes `tw.weights: {chip: 0.25}`, technical and fundamental silently drop out. `composite()` then returns the chip score as the 綜合分數.

**Fix:**

- Change the doc to: 「`technical`／`fundamental`／`chip` 以 `_merge` 逐指標合併；`weights` 整組取代，必須列出全部面向。」
- Add a test for weights replacement. `test_market_overrides_merge` covers neither `weights` nor `chip`.
- Consider validating at load time that override weights include `technical` and `fundamental`.

### B2. 🟡 Major: the code map omits modules on the run path

- `indicators.py`: `sma`, `rsi`, `macd`, `kd`, `crossed_up`
- `levels.py`: `levels()`, called for every row
- `diagnose.py`: `diagnose_row`, `specs_of`, `load_store`, `save_store`
- `news.py`: `fetch_news`
- `resolve.py`: `load_tw_list`, with a 7-day `tw_stocks.json` cache
- `page.py`: `write_site`

### B3. 🟡 Major: step 2 hides that diagnosed stocks are fetched and scored inside `run_screen()`

- `_run` loads `diagnoses.json` and builds `extra`.
- `run_screen` adds those symbols to `_fetch`. Each one costs prices, fundamentals and 3 FinMind requests.
- `diagnose_row` runs on every row.
- `_score_extra` forces `min_chip_coverage` to 1.0 or 0.0 to match the reference.
- The store update runs only `if store:`.

### B4. 🟡 Major: step 6 lacks functions and behaviour

- `write_reports()` also writes `latest.json`. `site`, `explain` and `diagnose` all read it.
- `write_commentary()` returns `None` in these cases:
  - there are no picks (the API is not called);
  - `APIError`;
  - a refusal;
  - `max_tokens`;
  - `parsed_output` is null.
- The commentary model is chosen in this order: `--model` → `STOCK_SCREENER_MODEL` → default.
- `track.update` → `load_reports` → `build` → `_curve`.
- `cli._track` swallows every exception.

### B5. 🟡 Major: the test table understates coverage and omits tests

**Missing tests:**

- `test_indicators`
- `test_attach_news_and_page`
- `test_diagnose_outside_universe_and_store`
- `test_diagnosis_levels`

**Coverage the table understates:**

- The pipeline test also covers the cache refetch, diagnosis levels and `write_site`.
- `test_technical_prefers_uptrend` also covers the 130-bar rule.
- The financials test also covers EPS ≤ 0 → `pe` 0, and the -KY `fcf_yield` exclusion.
- The chip-coverage test also covers `_score_extra`.

### B6. 🟡 Major: the 「未涵蓋」 list is incomplete and partly wrong

**Also untested:**

- the exit code
- the `_track` fallback
- commentary failure paths
- the 80% boundary (only 1/2 and 2/2 are tested)
- `top_n` and `min_score` cutoffs
- FinMind network retry
- rate limiting with 3 concurrent workers (the test uses `workers=1`)
- `--no-chips` and `--no-news`

**Partly wrong:** 「財務快取無限期沿用」 is partly tested. Stale complete data surviving a quote-only answer is asserted. Reuse across many runs is not, and neither is the missing data date in the report.

### B7. 🟢 Nits

1. `make_sources()` always builds a `FinMindSource` for the TW list.
   - That list refresh uses the same quota and the same `limited` flag.
   - A 402 on the list fetch therefore disables all chip requests for the run.
2. News is optional too:
   - It is turned off by `--no-news` and only runs for `cfg.news.markets`.
   - Commentary needs `ANTHROPIC_API_KEY`.
   - The `--site` / `write_site` and `_summary` steps are missing from the sequence.
3. `levels()` runs for every row, not only for picks.
   - The 80% numerator counts raw FinMind data, not usable data. This is the same as Stage 7 A7.
4. Step 7 is missing four facts:
   - The workflow runs no tests.
   - Tests run in `pages.yml:37-39`, so a failing test blocks publishing after the commit has already been pushed.
   - A non-zero `run` exit skips both commit and publish.
   - When the commit loop exhausts its retries, the step still outputs an unpushed sha.
5. Test command: `test_live_js.py` needs `node`, `tests/live_harness.js` and `stock_screener/live.js`.
6. Use full paths for `commentary.py` and `track.py`.

(Outside the range: §5.3's margin floor checks the balance from about 20 days earlier, not the current one. This is the same as Stage 7 A9.2.)

## Part C: egm-style

**Verdict: Approve with revisions.** 0 Blockers, 2 Majors, 9 Nits.

### C1. 🟡 Major: "→" and "/" each carry more than one meaning

- **"→"** is used for three different things:
  - "is parsed by" (line 207)
  - "calls" (line 212)
  - "then runs" (line 213)
- **"/"** is used for both "and" and "either".

**Rewrite:**

- 「`config/stock_screener.yaml` 由 `stock_screener/config.py` 的 `parse_config()` 解析」
- 「`run_screen()` 呼叫 `_fetch()`…，再對每個市場呼叫 `screen_market()`」
- 「接著依序執行：`attach_news()`、`write_commentary()`（選用）、`build_snapshot()` 與 `write_reports()`、`_track()`，最後更新診斷紀錄」
- Replace "/" with 「、」 or 「與」.

### C2. 🟡 Major: test-table labels claim more than the test names show

| Line | Current label | Rewrite |
|---|---|---|
| 236 | 「籌碼面評分」 | 「法人買超時籌碼面得分」 |
| 240 | 「績效追蹤」 | Name what the test asserts |
| 241 | — | 「網頁即時診斷與 Python 評分在測試案例上結果相同」 |

### C3. 🟢 Nits

1. Line 214: rewrite as 「只要任一市場至少有一檔股票算出綜合分數，就回傳 0；否則回傳 1。」
2. Line 215 has no verb. Rewrite as 「`load_fundamentals()` 讀寫財務快取，並以 `is_complete()` 判斷資料是否完整」.
3. Line 222: the meaning of 「保護」 is unclear. Say what actually happens, and that 點位 is computed for every row.
4. Lines 220–221 are name lists only. Add a short description of what each function does.
5. Line 223: use 「分別負責報告輸出、Claude 點評、績效追蹤」.
6. 「好資料」 → 「既有的完整資料」.
7. 「金融股排除指標」 → 「金融股不計部分財務指標」; 「截在」 → 「限制在」.
8. Line 245: 「財務快取沒有到期機制（會無限期沿用）」.
9. Formatting: `**測試**` → `### 測試`. Keep the English EGM boundary heading or renumber it as §11.
