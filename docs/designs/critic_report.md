# Stage 7: Critic Review

Target: `docs/designs/screening_pipeline.md`, FeatureRange lines 1–202. Mode: uninterrupted, single pass.

Reviewers:

| Reviewer | Standard |
|---|---|
| `egm-design` | feature-spec-standard |
| `egm-structural` | feature-spec-standard |
| `egm-style` | persona vectors only |

Each reviewer ran in a fresh context. GoldfishContext was the same as in Stage 5; the style reviewer read the target only.

Verified by the orchestrator before writing this report:

- The `stock-screener.yml` commit loop has no `exit 1` after its retries.
- `load_chips` stores any non-raising fetch as a truthy dict, so the §6.3 guard counts fetch success.

## Part A: egm-design

**Verdict: Needs revision.** 1 Blocker, 7 Majors, 7 Nits.

### A1. 🔴 Blocker: §9 has no mitigations and the document has no security section

The standard requires failure modes, security implications, and how each one is mitigated. §9 only has the columns 項目 | 現況.

Security items the document should cover:

- `ANTHROPIC_API_KEY` and `FINMIND_TOKEN` are stored in CI.
- Workflow-level `pages: write` and `id-token: write` apply to the job that runs `pip install`. That job does not need them.
- There is no dependency pinning.
- LLM text is published to a public Pages site.

**Fix:**

- Add a 緩解 / 處理方式 column to §9. Each row says whether the risk is mitigated, accepted, or monitored.
- Add a security subsection covering:
  - the scope of each secret;
  - moving the Pages permissions to the `publish` job;
  - pinning dependencies;
  - why prompt-injection risk is low: Claude receives numbers only, and news is not passed to it.

### A2. 🟡 Major: the commit step can fail silently and lose the day's report

- The retry loop has no failure exit.
- `sha` then points to an unpushed commit, and `publish` builds from it.
- `diagnose.yml` writes the same files under another concurrency group (`stock-diagnose`), so §8's `concurrency: stock-screener` does not prevent overlap.

**Fix:**

- Document what happens when the retries run out.
- List the workflows that write these files concurrently.
- Fail the step after the loop, or use one shared concurrency group, or regenerate derived files after the rebase.

### A3. 🟡 Major: manual reruns can break "公開追蹤，不挑結果"

- **Overwrite.** A same-date rerun replaces the tracked picks.
- **Look-ahead.** In a run after the TW close, the entry price is the same close the scores used. This contradicts track.py's "不會用到發布前的價格".
- **Intraday bars.** A run during the US session scores a partial bar, which contradicts the non-goal "不做盤中更新".

**Fix:**

- Make the first report of each date immutable.
- Set the entry price to the first close strictly after `generated_at`.
- Block or flag manual runs during market hours.

### A4. 🟡 Major: a partial Yahoo outage silently shrinks or skews the picks

- Prices are fetched in batches of 40. If one batch fails, up to 40 stocks are filtered out as "技術資料不足", and the report is still published and tracked.
- The only data-health indicator is `chip_note`.

**Fix:**

- List yfinance in §9 as a single, unofficial source.
- Add a price and fundamentals coverage gate, like §6.3: below a threshold, fail the run or mark the report and exclude it from tracking.
- Show missing-data counts per market.

### A5. 🟡 Major: FinMind load grows with the number of diagnosed stocks

- The real load is (50 + N_tw_diagnoses) × 3 requests, plus the stock-list fetch.
- About 50 stored TW diagnoses would use up the token-less quota of roughly 300 requests per hour.
- Nothing caps the size of `diagnoses.json`.

**Fix:** State the real request count, cap the diagnosis refresh, and list it in §9.

### A6. 🟡 Major: §10 is thin

Missing alternatives:

- (a) FinMind quarterly statements in the daily run, as the backtest and live.js already use.
- (b) A coverage-weighted penalty for missing data.

Unsupported claim:

- (c) The ML rejection gives no evidence, while 47 months × 50 stocks of statements exist.

**Fix:** Add (a) and (b) with concrete trade-offs. Back up (c) with numbers, or reword it.

### A7. 🟡 Major: the §6.3 chip guard counts fetch success, not usable data

- A stock whose three lists are all empty counts toward the 80%, but `chip()` returns `score=None` for it. It is then silently renormalised.
- The 80% threshold itself is not justified.

**Fix:** Count `chip()["score"] is not None`, or document the rule as it actually works. Justify the 80%.

### A8. 🟡 Major: the backtest does not validate the production selection rules

The backtest:

- rebalances monthly;
- covers TW only;
- includes trading costs.

Production:

- picks daily;
- covers both markets;
- tracks without costs.

The US weights, US thresholds and `min_score` 60 have no supporting evidence.

**Fix:** In §9, list which production rules the backtest exercises. State that the US parameters are unvalidated defaults.

### A9. 🟢 Nits

1. The RSI curve in §5.1 is incomplete. The code also has:
   - 30–40 → 0.2;
   - 40–55 → linear 0.4 → 1.0;
   - 70–80 → linear 1.0 → 0.5.
2. The margin floor in §5.3 applies to the balance **20 days ago** (`base >= 100`), not the current balance.
3. Two field fallbacks are not documented:
   - `earningsGrowth` falls back to `earningsQuarterlyGrowth`;
   - dividend yield uses `dividendRate` (forward) divided by price, then falls back to trailing figures.
4. For financial stocks, the excluded metrics also leave the coverage denominator. §5.4 should say so.
5. A stock with 130–239 bars skips the MA240 filter. Note this in §9.
6. A missed scheduled run cannot be detected. Note this in §8 or §9.
7. Two claims were not verified: the page content built by `pages.yml`, and whether Yahoo's daily bar is final at 22:41 UTC under both EST and EDT.

## Part B: egm-structural

**Verdict: Pass with revisions.** 0 Blockers, 4 Majors, 6 Nits.

- The heading hierarchy is sound.
- Every area the standard requires has a section.

### B1. 🟡 Major: §9 lists risks but no mitigations

Add a `緩解／接受理由` column. This is the same finding as A1.

### B2. 🟡 Major: §10 has 3 alternatives and skips decisions that §9 calls risky

Decisions without a recorded alternative:

- Yahoo versus FinMind statements;
- the all-or-nothing 80% switch versus per-stock handling;
- renormalising versus treating missing values as 0 or neutral;
- a fixed 60 versus a percentile cut.

The ML rejection has no number. **Fix:** use a table with the columns `方案 | 取捨 | 不採用原因`.

### B3. 🟡 Major: the preamble scope lines render as one paragraph

§1's heading promises 範圍, but the scope sits above §1. **Fix:** move 範圍 and 不在範圍內 into §1 and keep only 狀態 above it.

### B4. 🟡 Major: evidence cited in §9 has no links

**Fix:** link `../../reports/backtest/README.md` and name the command `python -m stock_screener backtest`.

### B5. 🟢 Nits

1. §1 uses bold text as pseudo-headings. Use `### 1.1`–`### 1.4`.
2. In the §3 diagram:
   - line 42 should be `├─`, because it has a sibling below it;
   - "（第 4–6 節）" should be "（第 5–6 節）".
3. The rsi and macd cells in §5.1 do not fit the column "0 分 → 滿分". Spell out the bands, or rename the column to 評分規則.
4. The §5.1–§5.3 tables are inconsistent. Give them the same columns and add a config-key column.
5. Give paths from the repo root for `pages.yml` and `diagnoses.json`.
6. `## Implementation Plan (as built)` breaks the numbering and language pattern of §1–§10. Keep it as the EGM boundary marker and add a one-line note.

## Part C: egm-style

**Verdict: Approve with revisions.** 0 Blockers, 4 Majors, 13 Nits.

- The register is dry, direct, natural Taiwanese technical writing.
- The calibrated caveats on lines 119, 165 and 194 are good.

### C1. 🟡 Major: "規則固定、可重現" overclaims (§1)

The data changes between runs, chips can drop, and reruns overwrite reports. **Rewrite:** 「規則固定：同一份輸入資料會得到相同的分數與排名（Claude 點評除外）。外部資料每次抓取可能不同，重跑不保證結果相同。」

### C2. 🟡 Major: "分數能比較：…同一套權重與資料涵蓋規則" conflicts with §5.4, §6.2 and §9

**Rewrite** to say that weights are the same within a market and day, that missing parts are renormalised, and that scores from different days are not guaranteed to be comparable.

### C3. 🟡 Major: "失敗的股票不放進結果" (§4) is ambiguous

A failed stock only loses its chips; it is still scored. **Rewrite:** 「請求失敗的股票沒有籌碼資料，仍參與評分與排名（見 6.2、6.3）。」

### C4. 🟡 Major: the §9 label "分數是相對排序" is wrong

Indicator scores are absolute mappings; only the ranking is relative. **Fix:** relabel it 「精選門檻固定」.

### C5. 🟢 Nits

1. "as-built" appears twice in three lines.
2. "不挑結果" is an assurance, not a rule. State the actual rule.
3. 台灣 50 should be 台灣 50 指數成分股. Say that the US list was chosen by hand, and give the criterion if one exists.
4. The glossary's "均線排列用固定的評分曲線" does not match the 4 checks in §5.1.
5. "（全部缺）" is redundant.
6. The MACD values and RSI bands are not mapped to conditions. This is the same finding as A9.1.
7. §5.1 should say that the signal tags are 不計分.
8. "看近 20 個交易日" conflicts with the 近 10 日 row. Write 「除另外註明」.
9. "面向分數仍可能很高" is vague. Give an example: ROE alone ≥ 25% makes the financial score 100.
10. Add the effective weights ≈ 0.44 : 0.56.
11. Rename the heading 籌碼涵蓋率保護 to 籌碼資料股數門檻. 涵蓋率 is defined per stock in §2.
12. Wording:
    - 人看的 → 供閱讀的;
    - 進場價 → 起算價, because it implies a trade, against a non-goal;
    - name the benchmark.
13. §9 and §10 wording:
    - drop the redundant clause on line 189;
    - 時有時無 → 可能整批停用;
    - add "樣本不足" to the tracking row;
    - 消失 → 被淘汰;
    - quantify the ML rejection.

## Consolidated view (Stage 7)

| Theme | Findings | Severity |
|---|---|---|
| §9 has no mitigations; no security section | A1, B1 | 🔴 |
| Reruns and look-ahead break "不挑結果" | A3 (also Stage 5 A1, B4) | 🟡 |
| Silent failures: commit loop, partial Yahoo outage, exit code | A2, A4 (also Stage 5 A4) | 🟡 |
| Chip guard counts fetches; diagnoses consume quota | A5, A7 (also Stage 5 A7) | 🟡 |
| Backtest does not cover production rules or US | A8 (also Stage 5 A5, B1) | 🟡 |
| Alternatives too thin | A6, B2 | 🟡 |
| Goals overclaim (可重現, 分數能比較) | C1, C2 (also Stage 5 A3) | 🟡 |
| Missing detail: MACD/RSI, coverage denominator, units | A9, B5.3, C5.6 (also Stage 6 C2, C3) | 🟢 |
