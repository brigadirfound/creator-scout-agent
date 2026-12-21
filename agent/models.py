from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class CampaignBrief:
    """Structured campaign request parsed from a user brief."""

    niche: str
    target_geo: list[str]
    platform: str = "youtube_shorts"  # youtube_shorts | telegram
    target_count: int = 5
    max_subscribers: int = 150_000
    min_median_views: int = 5_000
    max_cpm_usd: float = 12.0
    min_engagement_rate: float = 0.015
    pricing_model: str = "cpv_cap"  # cpv_cap | hybrid_revshare | fixed
    max_retries: int = 2
    seed_handles: list[str] = field(default_factory=list)
    ui_lang: str = "en"  # en | ru
    raw_prompt: str = ""


@dataclass
class VideoSample:
    """Single recent video, Short, or Telegram post from a creator channel."""

    video_id: str
    title: str
    views: int
    likes: int
    comments: int
    days_ago: int


@dataclass
class CreatorCandidate:
    """Raw creator or channel profile fetched by a discovery tool."""

    creator_id: str
    handle: str
    name: str
    platform: str
    url: str
    subscribers: int
    language: str
    geo_guess: str
    niche_tags: list[str]
    recent_videos: list[VideoSample]
    quoted_price_usd: float | None = None
    contact_tg: str = ""
    contact_email: str = ""
    description_snippet: str = ""
    source_query: str = ""


@dataclass
class AuditMetrics:
    """Deterministic anti-fraud, view stability, and CPM economics audit."""

    median_views: float
    mean_views: float
    views_to_subs_ratio: float
    engagement_rate: float
    stability_score: float  # 0.0..1.0 (higher is more consistent)
    avg_days_between_posts: float
    estimated_cpm_usd: float
    suggested_price_usd: float
    fraud_flags: list[str] = field(default_factory=list)
    fraud_risk: float = 0.0  # 0.0..1.0
    passed_hard_filters: bool = True


@dataclass
class ScoredCreator:
    """Creator evaluated by deterministic audit + LLM/heuristic reasoning."""

    candidate: CreatorCandidate
    audit: AuditMetrics
    fit_score: float  # 0..100
    decision: str  # "shortlist" | "reject" | "blocklist"
    rationale: str
    hook_notes: str = ""
    outreach_angle: str = ""
    outreach_dm: str = ""
    human_status: str = "pending"

    def to_flat_dict(self) -> dict[str, Any]:
        return {
            "creator_id": self.candidate.creator_id,
            "handle": self.candidate.handle,
            "name": self.candidate.name,
            "platform": self.candidate.platform,
            "url": self.candidate.url,
            "geo": self.candidate.geo_guess,
            "subscribers": self.candidate.subscribers,
            "median_views": int(round(self.audit.median_views)),
            "views_to_subs_pct": round(self.audit.views_to_subs_ratio * 100, 1),
            "engagement_rate_pct": round(self.audit.engagement_rate * 100, 2),
            "stability_score": round(self.audit.stability_score, 2),
            "fraud_risk": round(self.audit.fraud_risk, 2),
            "fraud_flags": "; ".join(self.audit.fraud_flags),
            "est_cpm_usd": round(self.audit.estimated_cpm_usd, 2),
            "suggested_price_usd": round(self.audit.suggested_price_usd, 2),
            "contact_tg": self.candidate.contact_tg,
            "contact_email": self.candidate.contact_email,
            "fit_score": round(self.fit_score, 1),
            "decision": self.decision,
            "human_status": self.human_status,
            "rationale": self.rationale,
            "hook_notes": self.hook_notes,
            "outreach_angle": self.outreach_angle,
            "outreach_dm": self.outreach_dm,
        }

    def to_rich_dict(self) -> dict[str, Any]:
        data = self.to_flat_dict()
        data["recent_videos"] = [asdict(v) for v in self.candidate.recent_videos[:8]]
        return data


@dataclass
class AgentStepLog:
    """Observable trace record for each step of the autonomous loop."""

    iteration: int
    phase: str
    detail: str
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass
class AgentRunResult:
    """Complete result returned at the human-in-the-loop decision checkpoint."""

    run_id: str
    brief: CampaignBrief
    shortlist: list[ScoredCreator]
    rejected: list[ScoredCreator]
    newly_blocklisted: list[ScoredCreator]
    skipped_from_memory: list[str]
    queries_used: list[str]
    iterations_run: int
    status: str  # "awaiting_human_decision" | "partial_shortlist"
    trace: list[AgentStepLog] = field(default_factory=list)

    def summary_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "iterations_run": self.iterations_run,
            "queries_used": self.queries_used,
            "shortlist_count": len(self.shortlist),
            "rejected_count": len(self.rejected),
            "newly_blocklisted_count": len(self.newly_blocklisted),
            "skipped_from_memory_count": len(self.skipped_from_memory),
            "brief": asdict(self.brief),
        }

    def to_api_dict(self) -> dict[str, Any]:
        return {
            **self.summary_dict(),
            "shortlist": [s.to_rich_dict() for s in self.shortlist],
            "rejected": [s.to_rich_dict() for s in self.rejected],
            "newly_blocklisted": [s.to_rich_dict() for s in self.newly_blocklisted],
            "skipped_from_memory": list(self.skipped_from_memory),
            "trace": [asdict(t) for t in self.trace],
        }
