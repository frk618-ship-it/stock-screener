# Stage 8: Intermediate Zoom Out Review

- **Target:** `docs/designs/screening_pipeline.md`, the full file. It is unedited, because this run is uninterrupted.
- **Reviewer:** `egm-zoom-out`, standard zoom-out-standard, fresh context.
- **Inputs:** the Stage 5–7 reports plus the GoldfishContext.

**Orchestrator check (S7 A2 / Z4 open item):** `diagnose.yml` commits `reports/stocks/diagnoses.json` and `data/stock_screener` under concurrency group `stock-diagnose`, which differs from `stock-screener`. `us-fundamentals.yml` uses group `us-fundamentals` and writes other files in `data/stock_screener`. Concurrent writers are therefore confirmed.

**Verdict: Pass with required changes. 0 Blockers, 4 Majors, 4 Nits.**

The design meets the zoom-out bar for a 50-stock personal screener: one pass, rule-based, config-driven, and honest about its limits in §9. At this point the main risk is the review output, not the design.

Stages 5–7 produced about 80 findings. Many of them propose machinery out of proportion for this project:

- append-only snapshot pointers
- per-field cache merging with three-valued filters
- a stale-while-revalidate chip cache
- an adaptive threshold
- a second fundamentals pipeline
- new coverage gates

The author should mostly change the document and make about three one-line code fixes.

## Findings

### Z1. 🟡 Major: no stage asked whether the chip facet is worth its cost

Citations: §5.3, §6.2–6.3, §9; `reports/backtest/README.md`.

**What it costs.** The chip facet drives a large share of the findings:

- the FinMind quota
- the 80% all-or-nothing guard
- renormalisation
- scores that cannot be compared across days
- quota coupling with diagnosed stocks
- a guard that counts fetches instead of usable data

**What the backtest shows.** The project's own backtest does not show that chips are needed:

- Removing chips costs −0.79% per month, t = −1.64, which is not significant.
- "只看財務" beats the current weights on Sharpe (2.22 vs 1.97), drawdown (−16.0% vs −17.8%) and IC (0.131 vs 0.113).
- Stage 5 A2 reads too much into differences that the README itself calls not significant.

**Fix:** add a §10 row "不計籌碼面" with this evidence, then keep chips with a stated reason or drop them. Do not build the S5 B2 chip cache.

### Z2. 🟡 Major: daily cadence has no evidence behind it, and no stage named this as the root issue

Citations: §1 "每個交易日"; §9 權重回測 row; `track.py` `_curve`.

- The backtest rebalances monthly and includes costs.
- Production re-picks every day and tracks a daily-switching curve without costs.
- Fundamentals change quarterly and chips use 20-day windows. Daily churn in the picks therefore comes mostly from the technical facet, which is the weakest in the backtest (IC 0.044, Sharpe 1.33).

**Fix:** state in §9 that the evidence supports holding the list monthly and that the daily list is a convenience view. No code change is needed.

### Z3. 🟡 Major: the §1 goals overclaim; this needs one rewrite, not 6+ fixes

Citations: §1 "規則固定、可重現", "分數能比較", "不挑結果". Duplicate findings: S5 A1, A3, B3, B4; S7 A3, C1, C2, C5.2.

**Fix:**

- Rewrite the wording as proposed in S7 C1 and C2.
- Make one code change: keep the **first** report per entry bar in `track.build` (S5 A1 option a).

**Reject as over-engineering:**

- S5 B4: snapshot pointers and a correction path.
- S7 A3: entry strictly after `generated_at`, and blocking manual runs during market hours.

Manual reruns are rare in a one-person repo. One sentence in §8 covers them.

### Z4. 🟡 Major: degraded runs need the smallest real holes fixed, not new gates

Citations: Implementation Plan item 2; workflow lines 70–74.

**Verified:**

- Exit code 1 already fails the job and skips the commit and the publish, so S6 C1 needs only one sentence in §8.
- One real gap: if a single market has zero scored rows, the run still exits 0 and publishes an empty report (`cli.py` line 296).
- The commit loop has no failure exit, so the `sha` it outputs is never pushed and the day's report is lost. The `publish` checkout would then probably fail, so "silently" in S7 A2 overstates the problem.

**Fix:**

- Exit non-zero unless **every** requested market has scored rows.
- Add `|| exit 1` after the commit loop.
- Show per-market price coverage (n/50) and the oldest fundamentals `fetched` date in the report. This also closes the §9 cache-age row.

**Reject as disproportionate:**

- S7 A4: a price-coverage gate.
- S5 B3: per-field merge and three-valued filters.
- S5 B4: a health gate.

### Z5. 🟢 Nit: S7 A1 is graded too high

A security section and a §9 mitigation column are not a Blocker for a personal screener. Treat them as a cheap Major:

- **§9:** one word per row (已緩解 / 接受 / 監控).
- **Security:** two lines. Move `pages: write` / `id-token: write` to the `publish` job, and state that Claude receives numbers only.
- **Pinning:** optional.

### Z6. 🟢 Nit: the reports pull in opposite directions on detail in §5

- Some ask for more code-level detail: S6 C2, S7 A9.1, A9.3, B5.4.
- S5 A6 says the existing tables already duplicate the YAML.

**Fix:**

- Take S5 A6: mark the tables "以設定檔為準" and point to `scoring.py` for the curves.
- Fix only the two wrong statements: the glossary's 均線 wording and the RSI gaps.
- Do not add columns.

### Z7. 🟢 Nit: §10 should grow by two rows, not become a study

- Add "Yahoo vs FinMind 季報" and "不計籌碼".
- Reword the ML rejection instead of quantifying it.

### Z8. 🟢 Nit: reject S5 B6 (adaptive `min_score`) as YAGNI

It would need its own backtest. State in §9 that "no picks in a bear market" is intended behaviour.

## Duplicate clusters

Fix each cluster once.

| Cluster | Findings |
|---|---|
| Rerun and tracking integrity | S5 A1, S5 B4, S7 A3, S7 C5.2 |
| Degraded runs and exit code | S5 A4, S6 C1, S7 A2, S7 A4 |
| Missing data and comparability | S5 A3, S5 B3, S7 C1, S7 C2, S6 C6.1 |
| Chip fallback and guard | S5 A2, S5 B2, S7 A7, S6 C6.6, S6 C6.7, S7 C5.13 |
| Backtest versus production | S5 A5, S5 B1, S6 C4, S7 A8, S7 B4 |
| Diagnoses coupling | S5 A7, S6 C5, S7 A5 |
| Financials coverage denominator | S6 C3, S7 A9.4 |
| MA240 with fewer than 240 bars | S6 C6.3, S7 A9.5 |
| Glossary 均線 wording | S6 C6.2, S7 C5.4 |

## What to do first

1. **Three small code changes:**
   - `|| exit 1` after the commit loop in `.github/workflows/stock-screener.yml`.
   - A non-zero exit when any requested market has zero scored rows (`stock_screener/cli.py:296`).
   - First report wins when deduplicating in `stock_screener/track.py:96`.
2. **§1:** rewrite the three goal phrases (Z3).
3. **§9:**
   - Add a 處理方式 column.
   - Add rows for daily cadence vs the monthly backtest (Z2), the unvalidated US parameters, and "fixed 60 / no picks in a bear market".
   - Link `reports/backtest/README.md`.
4. **§10:** add the "不計籌碼" and "FinMind 季報" rows.
5. **Report:** add per-market price coverage (n/50) and the oldest fundamentals date to the snapshot.
6. **Optional polish:**
   - RSI and glossary fixes.
   - Move the scope text into §1.
   - Move `pages: write` to the `publish` job.
   - The style nits.

   Skip the S5 B1–B4 and B6 redesigns unless real failures show up in `track.json`.
