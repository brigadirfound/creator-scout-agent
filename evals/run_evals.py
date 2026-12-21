from __future__ import annotations

import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

# Allow running directly via `python evals/run_evals.py`
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.llm_client import LLMClient
from agent.memory import AgentMemory
from agent.models import CampaignBrief
from agent.orchestrator import CreatorScoutOrchestrator
from agent.tools.telegram_tool import DemoTelegramSource
from agent.tools.youtube_tool import DemoCreatorSource


@dataclass
class EvalCaseResult:
    name: str
    passed: bool
    precision: float
    fraud_catch_rate: float
    budget_compliance: float
    iterations_run: int
    notes: str


def _eval_gaming_shorts_ru_kz() -> EvalCaseResult:
    """Scenario 1: RU/KZ/UA gaming Shorts campaign with mixed healthy, fraud, wrong-GEO, and overpriced creators."""
    expected_good = {
        "yt:UC_healthy_01",
        "yt:UC_healthy_02",
        "yt:UC_healthy_03",
        "yt:UC_healthy_04",
        "yt:UC_healthy_05",
    }
    expected_fraud = {"yt:UC_fraud_deadsubs", "yt:UC_fraud_botviews"}

    with tempfile.TemporaryDirectory() as tmp:
        mem = AgentMemory(Path(tmp) / "eval1.db")
        orch = CreatorScoutOrchestrator(DemoCreatorSource(), mem, LLMClient(offline_mode=True))
        brief = CampaignBrief(
            niche="gaming",
            target_geo=["RU", "KZ", "UA"],
            target_count=5,
            max_cpm_usd=12.0,
            max_retries=2,
        )
        res = orch.run(brief)

    shortlist_ids = {s.candidate.creator_id for s in res.shortlist}
    blocklist_ids = {s.candidate.creator_id for s in res.newly_blocklisted}

    true_positives = len(shortlist_ids & expected_good)
    precision = true_positives / max(len(shortlist_ids), 1)
    fraud_catch = len(blocklist_ids & expected_fraud) / len(expected_fraud)
    budget_ok = sum(1 for s in res.shortlist if s.audit.estimated_cpm_usd <= brief.max_cpm_usd) / max(
        len(res.shortlist), 1
    )

    passed = (
        precision == 1.0
        and fraud_catch == 1.0
        and budget_ok == 1.0
        and len(shortlist_ids) >= 4
        and "yt:UC_overpriced_01" not in shortlist_ids
        and "yt:UC_wrong_geo_br" not in shortlist_ids
    )
    return EvalCaseResult(
        name="Gaming Shorts RU/KZ/UA (Mixed Traps)",
        passed=passed,
        precision=precision,
        fraud_catch_rate=fraud_catch,
        budget_compliance=budget_ok,
        iterations_run=res.iterations_run,
        notes=f"shortlist={len(shortlist_ids)}/5, blocklisted={len(blocklist_ids)}, queries={len(res.queries_used)}",
    )


def _eval_crypto_en_kols() -> EvalCaseResult:
    """Scenario 2: English-speaking US/UK crypto wallet KOLs with botted scam channel trap."""
    expected_good = {"yt:UC_crypto_en_01", "yt:UC_crypto_en_02"}
    expected_fraud = {"yt:UC_crypto_fraud"}

    with tempfile.TemporaryDirectory() as tmp:
        mem = AgentMemory(Path(tmp) / "eval2.db")
        orch = CreatorScoutOrchestrator(DemoCreatorSource(), mem, LLMClient(offline_mode=True))
        brief = CampaignBrief(
            niche="crypto wallet",
            target_geo=["US", "UK"],
            target_count=2,
            max_cpm_usd=14.0,
            pricing_model="hybrid_revshare",
            max_retries=2,
        )
        res = orch.run(brief)

    shortlist_ids = {s.candidate.creator_id for s in res.shortlist}
    blocklist_ids = {s.candidate.creator_id for s in res.newly_blocklisted}

    precision = len(shortlist_ids & expected_good) / max(len(shortlist_ids), 1)
    fraud_catch = len(blocklist_ids & expected_fraud) / len(expected_fraud)
    budget_ok = sum(1 for s in res.shortlist if s.audit.estimated_cpm_usd <= brief.max_cpm_usd) / max(
        len(res.shortlist), 1
    )
    passed = precision == 1.0 and fraud_catch == 1.0 and budget_ok == 1.0 and len(shortlist_ids) == 2
    return EvalCaseResult(
        name="EN Crypto Wallet KOLs (US/UK + Bot Trap)",
        passed=passed,
        precision=precision,
        fraud_catch_rate=fraud_catch,
        budget_compliance=budget_ok,
        iterations_run=res.iterations_run,
        notes=f"shortlist={len(shortlist_ids)}/2, blocklisted={len(blocklist_ids)}",
    )


def _eval_memory_blocklist_persistence() -> EvalCaseResult:
    """Scenario 3: Second campaign run must skip previously blocklisted fraud accounts from SQLite memory."""
    with tempfile.TemporaryDirectory() as tmp:
        mem = AgentMemory(Path(tmp) / "eval3.db")
        orch = CreatorScoutOrchestrator(DemoCreatorSource(), mem, LLMClient(offline_mode=True))
        brief = CampaignBrief(
            niche="gaming",
            target_geo=["RU", "KZ", "UA"],
            target_count=3,
            max_cpm_usd=12.0,
            max_retries=1,
        )
        first = orch.run(brief)
        second = orch.run(brief)

    skipped_blocked = [s for s in second.skipped_from_memory if "blocklisted" in s]
    passed = (
        len(first.newly_blocklisted) >= 2
        and len(second.newly_blocklisted) == 0
        and len(skipped_blocked) >= 2
    )
    return EvalCaseResult(
        name="Persistent SQLite Memory & Blocklist Reuse",
        passed=passed,
        precision=1.0 if passed else 0.0,
        fraud_catch_rate=1.0 if len(skipped_blocked) >= 2 else 0.0,
        budget_compliance=1.0,
        iterations_run=second.iterations_run,
        notes=f"run1_blocked={len(first.newly_blocklisted)}, run2_skipped_from_memory={len(skipped_blocked)}",
    )


def _eval_retry_expansion_loop() -> EvalCaseResult:
    """Scenario 4: Agent must self-check low yield on iteration 1 and expand queries on iteration 2+."""
    from agent.models import CreatorCandidate, VideoSample

    staged_pool = [
        # Only matches iteration 1 ("igaming shorts")
        CreatorCandidate(
            creator_id="yt:stage1_a",
            handle="@igaming_short_a",
            name="iGaming Short A",
            platform="youtube_shorts",
            url="https://youtube.com/@igaming_short_a",
            subscribers=25_000,
            language="RU",
            geo_guess="RU",
            niche_tags=["igaming", "shorts"],
            quoted_price_usd=130.0,
            recent_videos=[
                VideoSample("s1", "iGaming shorts review", 20_000, 1_100, 75, 2),
                VideoSample("s2", "iGaming bonuses shorts", 22_000, 1_200, 80, 5),
            ],
        ),
        # Only discoverable when orchestrator expands to iteration 2 ("gameplay" / "trends")
        CreatorCandidate(
            creator_id="yt:stage2_b",
            handle="@crash_trends_b",
            name="Crash Trends B",
            platform="youtube_shorts",
            url="https://youtube.com/@crash_trends_b",
            subscribers=31_000,
            language="RU",
            geo_guess="KZ",
            niche_tags=["igaming", "trends", "gameplay"],
            quoted_price_usd=160.0,
            recent_videos=[
                VideoSample("s3", "Crash trends gameplay", 25_000, 1_450, 95, 1),
                VideoSample("s4", "iGaming gameplay mechanics", 23_000, 1_300, 88, 4),
            ],
        ),
        # Only discoverable when orchestrator expands to iteration 3 ("tips" / "community")
        CreatorCandidate(
            creator_id="yt:stage3_c",
            handle="@slot_math_tips",
            name="Slot Math Tips",
            platform="youtube_shorts",
            url="https://youtube.com/@slot_math_tips",
            subscribers=18_000,
            language="RU",
            geo_guess="RU",
            niche_tags=["igaming", "tips", "community"],
            quoted_price_usd=95.0,
            recent_videos=[
                VideoSample("s5", "iGaming tips community", 16_000, 920, 65, 2),
                VideoSample("s6", "RTP tips breakdown", 15_500, 880, 61, 6),
            ],
        ),
    ]

    class StagedSource:
        def search(self, query: str, brief: CampaignBrief, limit: int = 8):
            q = query.lower()
            if "shorts" in q:
                return [staged_pool[0]]
            if "gameplay" in q:
                return [staged_pool[1]]
            if "tips" in q:
                return [staged_pool[2]]
            return []

    with tempfile.TemporaryDirectory() as tmp:
        mem = AgentMemory(Path(tmp) / "eval4.db")
        orch = CreatorScoutOrchestrator(
            StagedSource(), mem, LLMClient(offline_mode=True)
        )
        brief = CampaignBrief(
            niche="igaming",
            target_geo=["RU", "KZ"],
            target_count=3,
            max_cpm_usd=12.0,
            max_retries=2,
        )
        res = orch.run(brief)

    passed = res.iterations_run >= 2 and len(res.shortlist) == 3
    return EvalCaseResult(
        name="Self-Check & Query-Expansion Retry Loop",
        passed=passed,
        precision=1.0 if passed else 0.0,
        fraud_catch_rate=1.0,
        budget_compliance=1.0,
        iterations_run=res.iterations_run,
        notes=f"iterations={res.iterations_run}, shortlist={len(res.shortlist)}/3, queries={len(res.queries_used)}",
    )


def _eval_telegram_channels_fraud_catch() -> EvalCaseResult:
    """Scenario 5: Telegram channels scouting with ERR anti-fraud (dead subs + artificially inflated views)."""
    expected_good = {"tg:ai_workflows_ru", "tg:igaming_radar_cis", "tg:gamedev_pulse_ru"}
    expected_fraud = {"tg:dead_botted_channel", "tg:inflated_views_tg"}

    with tempfile.TemporaryDirectory() as tmp:
        mem = AgentMemory(Path(tmp) / "eval5.db")
        orch = CreatorScoutOrchestrator(DemoTelegramSource(), mem, LLMClient(offline_mode=True))
        brief = CampaignBrief(
            niche="ai gaming",
            target_geo=["RU", "KZ"],
            platform="telegram",
            target_count=3,
            max_subscribers=100_000,
            min_median_views=3_000,
            max_cpm_usd=15.0,
            max_retries=1,
        )
        res = orch.run(brief)

    shortlist_ids = {s.candidate.creator_id for s in res.shortlist}
    blocklist_ids = {s.candidate.creator_id for s in res.newly_blocklisted}

    precision = len(shortlist_ids & expected_good) / max(len(shortlist_ids), 1)
    fraud_catch = len(blocklist_ids & expected_fraud) / len(expected_fraud)
    budget_ok = sum(1 for s in res.shortlist if s.audit.estimated_cpm_usd <= brief.max_cpm_usd) / max(
        len(res.shortlist), 1
    )
    passed = precision == 1.0 and fraud_catch == 1.0 and budget_ok == 1.0 and len(shortlist_ids) == 3
    return EvalCaseResult(
        name="Telegram Channels RU/KZ (ERR & Bot Traps)",
        passed=passed,
        precision=precision,
        fraud_catch_rate=fraud_catch,
        budget_compliance=budget_ok,
        iterations_run=res.iterations_run,
        notes=f"shortlist={len(shortlist_ids)}/3, blocklisted={len(blocklist_ids)}",
    )


def run_all_evals(write_report: bool = True) -> list[EvalCaseResult]:
    results = [
        _eval_gaming_shorts_ru_kz(),
        _eval_crypto_en_kols(),
        _eval_memory_blocklist_persistence(),
        _eval_retry_expansion_loop(),
        _eval_telegram_channels_fraud_catch(),
    ]
    if write_report:
        lines = [
            "# Creator Scout Agent Eval Report",
            "",
            "| Scenario | Verdict | Precision | Fraud Catch | Budget OK | Iterations | Notes |",
            "|---|---|---:|---:|---:|---:|---|",
        ]
        for r in results:
            verdict = "PASS" if r.passed else "FAIL"
            lines.append(
                f"| {r.name} | **{verdict}** | {r.precision*100:.0f}% | {r.fraud_catch_rate*100:.0f}% | "
                f"{r.budget_compliance*100:.0f}% | {r.iterations_run} | {r.notes} |"
            )
        passed_count = sum(1 for r in results if r.passed)
        lines.extend(
            [
                "",
                f"**Overall Score:** {passed_count}/{len(results)} scenarios passed.",
            ]
        )
        report_path = ROOT / "evals" / "eval_report.md"
        report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return results


if __name__ == "__main__":
    eval_results = run_all_evals(write_report=True)
    all_ok = all(r.passed for r in eval_results)
    for r in eval_results:
        status = "PASS" if r.passed else "FAIL"
        print(
            f"[{status}] {r.name}: precision={r.precision*100:.0f}%, "
            f"fraud_catch={r.fraud_catch_rate*100:.0f}%, budget={r.budget_compliance*100:.0f}% ({r.notes})"
        )
    raise SystemExit(0 if all_ok else 1)
