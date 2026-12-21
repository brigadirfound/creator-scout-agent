from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent.llm_client import LLMClient
from agent.memory import AgentMemory
from agent.models import CampaignBrief
from agent.orchestrator import CreatorScoutOrchestrator
from agent.tools.export_tool import export_csv, format_telegram_digest, send_telegram_digest
from agent.tools.telegram_tool import DemoTelegramSource, LiveTelegramSource
from agent.tools.youtube_tool import DemoCreatorSource, LiveYouTubeSource


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Creator Scout Agent: autonomous YouTube & Telegram creator discovery, anti-fraud audit, SQLite memory, and CPM shortlist."
    )
    parser.add_argument("--niche", default="gaming", help="Target niche (e.g. 'gaming', 'ai', 'crypto')")
    parser.add_argument(
        "--geo",
        default="RU,KZ,UA",
        help="Comma-separated target GEO codes (e.g. 'RU,KZ,UA' or 'US,UK')",
    )
    parser.add_argument(
        "--platform",
        default="youtube_shorts",
        choices=["youtube_shorts", "telegram"],
        help="Target platform: youtube_shorts or telegram",
    )
    parser.add_argument(
        "--seeds",
        default="",
        help="Optional comma-separated seed Telegram handles for live TG crawling (e.g. 'neurodromo,ai_newz')",
    )
    parser.add_argument("--target", type=int, default=4, help="Desired shortlist size")
    parser.add_argument("--max-subs", type=int, default=150_000, help="Subscriber cap")
    parser.add_argument("--min-views", type=int, default=5_000, help="Minimum median views")
    parser.add_argument("--max-cpm", type=float, default=12.0, help="Maximum CPM in USD")
    parser.add_argument(
        "--pricing",
        default="cpv_cap",
        choices=["cpv_cap", "hybrid_revshare", "fixed"],
        help="Preferred pricing model for outreach pitch",
    )
    parser.add_argument("--live", action="store_true", help="Use live public YouTube or Telegram web parsing")
    parser.add_argument("--demo", action="store_true", help="Run deterministic offline demo mode")
    parser.add_argument("--db", default="data/agent_memory.db", help="SQLite memory database path")
    parser.add_argument("--export-dir", default="exports", help="Directory for CSV and digest output")
    parser.add_argument("--skip-seen", action="store_true", help="Skip creators seen in previous runs")
    parser.add_argument("--send-tg", action="store_true", help="Push digest to Telegram Bot API if env vars set")
    parser.add_argument("--lang", default="en", choices=["ru", "en"], help="Output language for rationale/digest (ru or en)")
    parser.add_argument("--json", action="store_true", help="Also print machine-readable run summary JSON")
    return parser.parse_args(argv)


def build_source(platform: str, use_live: bool):
    if platform == "telegram":
        return LiveTelegramSource() if use_live else DemoTelegramSource()
    return LiveYouTubeSource() if use_live else DemoCreatorSource()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    geo_list = [g.strip().upper() for g in args.geo.split(",") if g.strip()]
    seed_list = [s.strip().lstrip("@") for s in args.seeds.split(",") if s.strip()]

    brief = CampaignBrief(
        niche=args.niche,
        target_geo=geo_list,
        platform=args.platform,
        target_count=args.target,
        max_subscribers=args.max_subs,
        min_median_views=args.min_views,
        max_cpm_usd=args.max_cpm,
        pricing_model=args.pricing,
        seed_handles=seed_list,
        ui_lang=args.lang,
        raw_prompt=f"{args.platform} | {args.niche} | {args.geo} | target={args.target} | max_cpm=${args.max_cpm}",
    )

    use_live = args.live and not args.demo
    source = build_source(args.platform, use_live)
    memory = AgentMemory(args.db)
    llm = LLMClient(offline_mode=not use_live)

    orchestrator = CreatorScoutOrchestrator(source=source, memory=memory, llm=llm)
    result = orchestrator.run(brief, skip_previously_seen=args.skip_seen)

    export_dir = Path(args.export_dir)
    csv_path = export_csv(result, export_dir / f"{result.run_id}_shortlist.csv")
    digest = format_telegram_digest(result)
    digest_path = export_dir / f"{result.run_id}_digest.txt"
    digest_path.write_text(digest, encoding="utf-8")

    print(digest)
    print("")
    print(f"CSV exported:    {csv_path}")
    print(f"Digest saved:    {digest_path}")
    print(f"Memory stats:    {memory.get_stats()}")

    if args.send_tg:
        sent = send_telegram_digest(digest)
        print(f"Telegram pushed: {sent}")

    if args.json:
        print(json.dumps(result.summary_dict(), ensure_ascii=False, indent=2))

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
