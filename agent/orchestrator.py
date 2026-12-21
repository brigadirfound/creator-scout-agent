from __future__ import annotations

import uuid

from .llm_client import LLMClient
from .memory import AgentMemory
from .models import (
    AgentRunResult,
    AgentStepLog,
    CampaignBrief,
    ScoredCreator,
)
from .tools.fraud_cpm_tool import audit_creator
from .tools.youtube_tool import CreatorDiscoverySource


class CreatorScoutOrchestrator:
    """Autonomous Plan -> Discover -> Audit -> Score -> Self-Check/Retry -> Human Checkpoint loop."""

    def __init__(
        self,
        source: CreatorDiscoverySource,
        memory: AgentMemory,
        llm: LLMClient,
    ) -> None:
        self.source = source
        self.memory = memory
        self.llm = llm

    def run(
        self,
        brief: CampaignBrief,
        skip_previously_seen: bool = False,
    ) -> AgentRunResult:
        run_id = f"run-{uuid.uuid4().hex[:8]}"
        trace: list[AgentStepLog] = []
        queries_used: list[str] = []

        blocklist_ids = self.memory.get_blocklist_ids()
        seen_ids = self.memory.get_seen_creator_ids() if skip_previously_seen else set()
        inspected_this_run: set[str] = set()

        shortlist: list[ScoredCreator] = []
        rejected: list[ScoredCreator] = []
        newly_blocklisted: list[ScoredCreator] = []
        skipped_from_memory: list[str] = []

        max_iterations = max(1, brief.max_retries + 1)
        iterations_run = 0

        for iteration in range(1, max_iterations + 1):
            iterations_run = iteration
            # 1. PLAN: generate search queries for this pass
            new_queries = self.llm.plan_queries(brief, queries_used, iteration)
            trace.append(
                AgentStepLog(
                    iteration=iteration,
                    phase="plan",
                    detail=f"Planned {len(new_queries)} queries",
                    metrics={"queries": new_queries},
                )
            )
            if not new_queries:
                break

            # 2. DISCOVER: run discovery tool across planned queries
            batch_candidates = []
            for q in new_queries:
                queries_used.append(q)
                found = self.source.search(q, brief, limit=10)
                batch_candidates.extend(found)

            trace.append(
                AgentStepLog(
                    iteration=iteration,
                    phase="discover",
                    detail=f"Fetched {len(batch_candidates)} raw candidates",
                    metrics={"raw_count": len(batch_candidates)},
                )
            )

            # 3. MEMORY FILTER + DETERMINISTIC AUDIT + LLM EVALUATION
            new_shortlisted_this_iter = 0
            for cand in batch_candidates:
                if cand.creator_id in inspected_this_run:
                    continue
                if cand.creator_id in blocklist_ids:
                    skipped_from_memory.append(f"{cand.handle} (blocklisted)")
                    inspected_this_run.add(cand.creator_id)
                    continue
                if cand.creator_id in seen_ids:
                    skipped_from_memory.append(f"{cand.handle} (seen)")
                    inspected_this_run.add(cand.creator_id)
                    continue

                inspected_this_run.add(cand.creator_id)
                audit = audit_creator(cand, brief)
                verdict = self.llm.evaluate_creator(cand, audit, brief)

                scored = ScoredCreator(
                    candidate=cand,
                    audit=audit,
                    fit_score=verdict["fit_score"],
                    decision=verdict["decision"],
                    rationale=verdict["rationale"],
                    hook_notes=verdict.get("hook_notes", ""),
                    outreach_angle=verdict.get("outreach_angle", ""),
                    outreach_dm=verdict.get("outreach_dm", ""),
                )

                self.memory.upsert_scored_creator(scored)
                if scored.decision == "shortlist":
                    shortlist.append(scored)
                    new_shortlisted_this_iter += 1
                elif scored.decision == "blocklist":
                    newly_blocklisted.append(scored)
                    blocklist_ids.add(cand.creator_id)
                else:
                    rejected.append(scored)

            # 4. SELF-CHECK / CRITIQUE: do we have enough high-fit creators?
            shortlist.sort(key=lambda s: s.fit_score, reverse=True)
            trace.append(
                AgentStepLog(
                    iteration=iteration,
                    phase="self_check",
                    detail=(
                        f"Shortlist {len(shortlist)}/{brief.target_count} "
                        f"(+{new_shortlisted_this_iter} this pass, "
                        f"{len(newly_blocklisted)} blocklisted)"
                    ),
                    metrics={
                        "shortlist_count": len(shortlist),
                        "target_count": brief.target_count,
                        "new_shortlisted": new_shortlisted_this_iter,
                    },
                )
            )
            if len(shortlist) >= brief.target_count:
                break

        # Cap shortlist to target_count (keeping top scores)
        shortlist = shortlist[: brief.target_count]
        status = (
            "awaiting_human_decision"
            if len(shortlist) >= brief.target_count
            else "partial_shortlist"
        )

        result = AgentRunResult(
            run_id=run_id,
            brief=brief,
            shortlist=shortlist,
            rejected=rejected,
            newly_blocklisted=newly_blocklisted,
            skipped_from_memory=skipped_from_memory,
            queries_used=queries_used,
            iterations_run=iterations_run,
            status=status,
            trace=trace,
        )
        self.memory.save_run(result)
        return result
