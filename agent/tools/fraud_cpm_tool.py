from __future__ import annotations

import statistics

from ..models import AuditMetrics, CampaignBrief, CreatorCandidate


def _median(values: list[float]) -> float:
    return float(statistics.median(values)) if values else 0.0


def audit_creator(candidate: CreatorCandidate, brief: CampaignBrief) -> AuditMetrics:
    """Deterministic anti-fraud, view stability, and CPM economics check.

    Platform-aware:
    - YouTube / Shorts: uses median views, (likes + comments)/views ER, zero-comment click-farm check.
    - Telegram channels: uses median post views, ERR (views/subscribers reach), dead-channel check,
      and view stability without falsely penalizing channels that disable comments.
    """
    videos = candidate.recent_videos
    if not videos:
        return AuditMetrics(
            median_views=0.0,
            mean_views=0.0,
            views_to_subs_ratio=0.0,
            engagement_rate=0.0,
            stability_score=0.0,
            avg_days_between_posts=999.0,
            estimated_cpm_usd=999.0,
            suggested_price_usd=0.0,
            fraud_flags=["no_recent_posts"],
            fraud_risk=1.0,
            passed_hard_filters=False,
        )

    is_telegram = candidate.platform.lower() == "telegram"
    views_list = [float(v.views) for v in videos]
    med_views = _median(views_list)
    mean_views = sum(views_list) / len(views_list)

    subs = max(candidate.subscribers, 1)
    views_to_subs = med_views / subs

    # Engagement metric:
    # - YouTube: (likes + comments) / views
    # - Telegram: ERR (median post views / subscribers), scaled conservatively if reactions exist
    if is_telegram:
        er = min(1.0, views_to_subs)
    else:
        er_samples = [
            (v.likes + v.comments) / max(v.views, 1) for v in videos if v.views > 0
        ]
        er = _median(er_samples) if er_samples else 0.0

    # Stability score: penalize one-hit spikes (mean >> median) and wild variance
    spike_ratio = mean_views / max(med_views, 1.0)
    if len(views_list) >= 2 and mean_views > 0:
        stdev = statistics.pstdev(views_list)
        cv = stdev / mean_views
        stability = max(0.0, min(1.0, 1.0 - (cv / 2.0)))
    else:
        stability = 0.5

    sorted_days = sorted(v.days_ago for v in videos)
    if len(sorted_days) >= 2:
        gaps = [
            max(0, sorted_days[i + 1] - sorted_days[i])
            for i in range(len(sorted_days) - 1)
        ]
        avg_gap = sum(gaps) / len(gaps)
    else:
        avg_gap = float(sorted_days[0])
    newest_post_days = sorted_days[0]

    flags: list[str] = []
    risk = 0.0

    if is_telegram:
        # Telegram fraud heuristics (ERR = median views / subscribers)
        if candidate.subscribers >= 5_000 and views_to_subs < 0.05:
            flags.append(
                f"dead_or_botted_tg_channel (ERR={views_to_subs*100:.1f}%, subs={candidate.subscribers}, med_views={int(med_views)})"
            )
            risk += 0.65
        elif candidate.subscribers >= 5_000 and views_to_subs < 0.09:
            flags.append(f"low_tg_reach (ERR={views_to_subs*100:.1f}%)")
            risk += 0.35

        # Suspicious unnatural reach > 180% of subscribers across multiple posts (purchased views)
        if candidate.subscribers >= 5_000 and views_to_subs > 1.8:
            flags.append(f"inflated_tg_views (ERR={views_to_subs*100:.0f}%)")
            risk += 0.60

        if spike_ratio >= 3.0:
            flags.append(f"single_post_boost_spike (mean/median={spike_ratio:.1f}x)")
            risk += 0.25

        if newest_post_days > 21:
            flags.append(f"inactive_tg_channel (last_post={newest_post_days}d_ago)")
            risk += 0.30
    else:
        # YouTube / Shorts fraud heuristics
        if candidate.subscribers >= 20_000 and views_to_subs < 0.015:
            flags.append(
                f"severe_dead_or_botted_subs (ratio={views_to_subs:.3f}, subs={candidate.subscribers}, med_views={int(med_views)})"
            )
            risk += 0.65
        elif candidate.subscribers >= 20_000 and views_to_subs < 0.03:
            flags.append(
                f"dead_or_botted_subs (ratio={views_to_subs:.3f}, subs={candidate.subscribers}, med_views={int(med_views)})"
            )
            risk += 0.45

        if med_views >= 5_000 and er < 0.005:
            flags.append(f"botted_views_low_er (er={er*100:.2f}%)")
            risk += 0.45

        zero_comment_high_view = sum(
            1 for v in videos if v.views >= 10_000 and v.comments == 0
        )
        if zero_comment_high_view >= max(2, len(videos) // 2):
            flags.append("zero_comments_on_high_views")
            risk += 0.35

        if spike_ratio >= 3.5:
            flags.append(f"single_spike_distortion (mean/median={spike_ratio:.1f}x)")
            risk += 0.20

        if newest_post_days > 45:
            flags.append(f"inactive_channel (last_post={newest_post_days}d_ago)")
            risk += 0.25

    risk = round(min(1.0, risk), 3)

    # CPM & pricing economics
    default_cpm = 10.0 if is_telegram else (8.0 if brief.platform == "youtube_shorts" else 14.0)
    target_cpm = min(brief.max_cpm_usd * 0.75, default_cpm)
    if candidate.quoted_price_usd is not None and med_views > 0:
        est_cpm = (candidate.quoted_price_usd / med_views) * 1000.0
        suggested_price = min(
            candidate.quoted_price_usd,
            round((med_views / 1000.0) * brief.max_cpm_usd, 2),
        )
    else:
        est_cpm = target_cpm
        suggested_price = round((med_views / 1000.0) * target_cpm, 2)

    # Hard filter compliance
    passed = True
    if risk >= 0.55:
        passed = False
    if candidate.subscribers > brief.max_subscribers:
        flags.append(f"over_sub_cap ({candidate.subscribers}>{brief.max_subscribers})")
        passed = False
    if med_views < brief.min_median_views:
        flags.append(f"below_min_views ({int(med_views)}<{brief.min_median_views})")
        passed = False
    min_er_threshold = 0.08 if is_telegram else brief.min_engagement_rate
    if er < min_er_threshold:
        flags.append(f"below_min_er ({er*100:.2f}%<{min_er_threshold*100:.2f}%)")
        passed = False
    if est_cpm > brief.max_cpm_usd:
        flags.append(f"over_cpm_cap (${est_cpm:.2f}>${brief.max_cpm_usd:.2f})")
        passed = False
    if brief.target_geo and candidate.geo_guess.upper() not in {
        g.upper() for g in brief.target_geo
    }:
        flags.append(f"geo_mismatch ({candidate.geo_guess} not in {brief.target_geo})")
        passed = False

    return AuditMetrics(
        median_views=round(med_views, 1),
        mean_views=round(mean_views, 1),
        views_to_subs_ratio=round(views_to_subs, 4),
        engagement_rate=round(er, 4),
        stability_score=round(stability, 3),
        avg_days_between_posts=round(avg_gap, 1),
        estimated_cpm_usd=round(est_cpm, 2),
        suggested_price_usd=round(suggested_price, 2),
        fraud_flags=flags,
        fraud_risk=risk,
        passed_hard_filters=passed,
    )
