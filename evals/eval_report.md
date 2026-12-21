# Creator Scout Agent Eval Report

| Scenario | Verdict | Precision | Fraud Catch | Budget OK | Iterations | Notes |
|---|---|---:|---:|---:|---:|---|
| Gaming Shorts RU/KZ/UA (Mixed Traps) | **PASS** | 100% | 100% | 100% | 1 | shortlist=5/5, blocklisted=2, queries=3 |
| EN Crypto Wallet KOLs (US/UK + Bot Trap) | **PASS** | 100% | 100% | 100% | 1 | shortlist=2/2, blocklisted=3 |
| Persistent SQLite Memory & Blocklist Reuse | **PASS** | 100% | 100% | 100% | 1 | run1_blocked=2, run2_skipped_from_memory=2 |
| Self-Check & Query-Expansion Retry Loop | **PASS** | 100% | 100% | 100% | 3 | iterations=3, shortlist=3/3, queries=9 |
| Telegram Channels RU/KZ (ERR & Bot Traps) | **PASS** | 100% | 100% | 100% | 1 | shortlist=3/3, blocklisted=2 |

**Overall Score:** 5/5 scenarios passed.
