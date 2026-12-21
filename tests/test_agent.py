from __future__ import annotations

import csv
import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from agent.llm_client import LLMClient
from agent.memory import AgentMemory
from agent.models import CampaignBrief, CreatorCandidate, VideoSample
from agent.orchestrator import CreatorScoutOrchestrator
from agent.tools.export_tool import export_csv, format_telegram_digest
from agent.tools.fraud_cpm_tool import audit_creator
from agent.tools.telegram_tool import DemoTelegramSource, LiveTelegramSource
from agent.tools.youtube_tool import DemoCreatorSource, LiveYouTubeSource, extract_contacts
from evals.run_evals import run_all_evals
from main import main as cli_main
from web import create_server


class TestFraudAndCpmAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.brief = CampaignBrief(
            niche="gaming",
            target_geo=["RU", "KZ"],
            target_count=3,
            max_subscribers=150_000,
            min_median_views=5_000,
            max_cpm_usd=12.0,
            min_engagement_rate=0.015,
        )

    def test_healthy_creator_passes_audit(self) -> None:
        cand = CreatorCandidate(
            creator_id="yt:good1",
            handle="@clean_gamer",
            name="Clean Gamer",
            platform="youtube_shorts",
            url="https://youtube.com/@clean_gamer",
            subscribers=30_000,
            language="RU",
            geo_guess="RU",
            niche_tags=["gaming", "shorts"],
            quoted_price_usd=180.0,
            recent_videos=[
                VideoSample("1", "Gaming clip 1", 25_000, 1_400, 100, 2),
                VideoSample("2", "Gaming clip 2", 24_000, 1_300, 95, 5),
                VideoSample("3", "Gaming clip 3", 27_000, 1_500, 110, 9),
            ],
        )
        audit = audit_creator(cand, self.brief)
        self.assertTrue(audit.passed_hard_filters)
        self.assertLess(audit.fraud_risk, 0.2)
        self.assertAlmostEqual(audit.median_views, 25_000.0)
        self.assertAlmostEqual(audit.estimated_cpm_usd, 7.2, places=1)

    def test_botted_views_and_zero_comments_flagged_high_risk(self) -> None:
        cand = CreatorCandidate(
            creator_id="yt:bot1",
            handle="@fake_views",
            name="Fake Views",
            platform="youtube_shorts",
            url="https://youtube.com/@fake_views",
            subscribers=40_000,
            language="RU",
            geo_guess="RU",
            niche_tags=["gaming"],
            quoted_price_usd=150.0,
            recent_videos=[
                VideoSample("1", "Clip 1", 50_000, 80, 0, 1),
                VideoSample("2", "Clip 2", 52_000, 90, 0, 4),
                VideoSample("3", "Clip 3", 48_000, 75, 0, 8),
            ],
        )
        audit = audit_creator(cand, self.brief)
        self.assertFalse(audit.passed_hard_filters)
        self.assertGreaterEqual(audit.fraud_risk, 0.7)
        self.assertTrue(any("botted_views_low_er" in f for f in audit.fraud_flags))
        self.assertTrue(any("zero_comments" in f for f in audit.fraud_flags))

    def test_single_viral_spike_does_not_fool_median(self) -> None:
        cand = CreatorCandidate(
            creator_id="yt:spike1",
            handle="@one_hit",
            name="One Hit",
            platform="youtube_shorts",
            url="https://youtube.com/@one_hit",
            subscribers=80_000,
            language="RU",
            geo_guess="RU",
            niche_tags=["gaming"],
            quoted_price_usd=200.0,
            recent_videos=[
                VideoSample("1", "Viral fluke", 320_000, 12_000, 400, 30),
                VideoSample("2", "Recent 1", 900, 35, 3, 2),
                VideoSample("3", "Recent 2", 1_100, 40, 4, 6),
                VideoSample("4", "Recent 3", 850, 28, 2, 10),
                VideoSample("5", "Recent 4", 950, 32, 3, 14),
            ],
        )
        audit = audit_creator(cand, self.brief)
        self.assertFalse(audit.passed_hard_filters)
        self.assertEqual(audit.median_views, 950.0)
        self.assertTrue(any("single_spike_distortion" in f for f in audit.fraud_flags))

    def test_overpriced_cpm_rejected_without_blocklist(self) -> None:
        cand = CreatorCandidate(
            creator_id="yt:pricey",
            handle="@pricey",
            name="Pricey",
            platform="youtube_shorts",
            url="https://youtube.com/@pricey",
            subscribers=50_000,
            language="RU",
            geo_guess="RU",
            niche_tags=["gaming"],
            quoted_price_usd=600.0,
            recent_videos=[
                VideoSample("1", "Good vid 1", 20_000, 1_200, 80, 2),
                VideoSample("2", "Good vid 2", 19_000, 1_100, 75, 6),
            ],
        )
        audit = audit_creator(cand, self.brief)
        self.assertFalse(audit.passed_hard_filters)
        self.assertEqual(audit.fraud_risk, 0.0)
        self.assertTrue(any("over_cpm_cap" in f for f in audit.fraud_flags))

    def test_contact_and_subscriber_parsing(self) -> None:
        tg, email = extract_contacts("По рекламе писать: @max_ad_mgr или на collab@studio.io")
        self.assertEqual(tg, "@max_ad_mgr")
        self.assertEqual(email, "collab@studio.io")
        self.assertEqual(LiveYouTubeSource.parse_human_count("45.2K subscribers"), 45_200)
        self.assertEqual(LiveYouTubeSource.parse_human_count("128 тыс. подписчиков"), 128_000)
        self.assertEqual(LiveYouTubeSource.parse_human_count("1,2 млн подписчиков"), 1_200_000)


class TestTelegramScout(unittest.TestCase):
    def test_parse_public_telegram_html_and_graph_links(self) -> None:
        sample_html = """
        <div class="tgme_channel_info_header_title"><span>AI Agents Daily</span></div>
        <div class="tgme_channel_info_counter">
            <span class="counter_value">24.5K</span>
            <span class="counter_type">subscribers</span>
        </div>
        <div class="tgme_channel_info_description">AI automation cases. По рекламе: @agents_adm, ads@agents.dev</div>
        <div class="tgme_widget_message_text">Built an agent with <a href="https://t.me/partner_ai_hub/42">@partner_ai_hub</a></div>
        <span class="tgme_widget_message_views">8.2K</span>
        <time datetime="2026-12-18T12:00:00+00:00"></time>
        <div class="tgme_widget_message_text">Second post about Python agents</div>
        <span class="tgme_widget_message_views">7.9K</span>
        <time datetime="2026-12-17T12:00:00+00:00"></time>
        """
        brief = CampaignBrief(niche="ai", target_geo=["RU"], platform="telegram")
        cand, linked = LiveTelegramSource.parse_channel_page("ai_agents_daily", sample_html, brief, "ai")
        self.assertIsNotNone(cand)
        assert cand is not None
        self.assertEqual(cand.subscribers, 24_500)
        self.assertEqual(cand.contact_tg, "@agents_adm")
        self.assertEqual(cand.contact_email, "ads@agents.dev")
        self.assertEqual(len(cand.recent_videos), 2)
        self.assertEqual(cand.recent_videos[0].views, 7_900)
        self.assertIn("partner_ai_hub", linked)

    def test_telegram_fraud_heuristics_catch_dead_and_boosted(self) -> None:
        brief = CampaignBrief(
            niche="ai",
            target_geo=["RU"],
            platform="telegram",
            max_subscribers=100_000,
            min_median_views=1_000,
            max_cpm_usd=15.0,
        )
        pool = DemoTelegramSource().pool
        dead = next(c for c in pool if c.creator_id == "tg:dead_botted_channel")
        boosted = next(c for c in pool if c.creator_id == "tg:inflated_views_tg")
        healthy = next(c for c in pool if c.creator_id == "tg:ai_workflows_ru")

        self.assertGreaterEqual(audit_creator(dead, brief).fraud_risk, 0.55)
        self.assertGreaterEqual(audit_creator(boosted, brief).fraud_risk, 0.55)
        self.assertTrue(audit_creator(healthy, brief).passed_hard_filters)


class TestMemoryOrchestratorAndWebDashboard(unittest.TestCase):
    def test_orchestrator_end_to_end_and_human_decision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            mem = AgentMemory(db_path)
            orch = CreatorScoutOrchestrator(
                DemoCreatorSource(), mem, LLMClient(offline_mode=True)
            )
            brief = CampaignBrief(
                niche="gaming",
                target_geo=["RU", "KZ", "UA"],
                target_count=4,
                max_cpm_usd=12.0,
            )
            res = orch.run(brief)

            self.assertEqual(res.status, "awaiting_human_decision")
            self.assertEqual(len(res.shortlist), 4)
            self.assertGreaterEqual(len(res.newly_blocklisted), 2)

            top_id = res.shortlist[0].candidate.creator_id
            mem.record_human_decision(top_id, "approved", "Strong fit for Q1 test")
            stats = mem.get_stats()
            self.assertEqual(stats["human_approved"], 1)
            self.assertEqual(stats["total_runs"], 1)

            csv_file = export_csv(res, Path(tmp) / "out.csv")
            with csv_file.open("r", encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            self.assertGreaterEqual(len(rows), 6)
            self.assertIn("contact_tg", rows[0])

            digest = format_telegram_digest(res)
            self.assertIn("SHORTLIST (awaiting approval):", digest)
            self.assertIn("AUTO-BLOCKLISTED", digest)

    def test_cli_demo_modes_youtube_and_telegram(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code_yt = cli_main(
                [
                    "--demo",
                    "--platform",
                    "youtube_shorts",
                    "--niche",
                    "gaming",
                    "--geo",
                    "RU,KZ,UA",
                    "--target",
                    "3",
                    "--db",
                    str(Path(tmp) / "cli_yt.db"),
                    "--export-dir",
                    str(Path(tmp) / "exports_yt"),
                ]
            )
            self.assertEqual(code_yt, 0)

            code_tg = cli_main(
                [
                    "--demo",
                    "--platform",
                    "telegram",
                    "--niche",
                    "ai gaming",
                    "--geo",
                    "RU,KZ",
                    "--target",
                    "3",
                    "--max-cpm",
                    "15",
                    "--db",
                    str(Path(tmp) / "cli_tg.db"),
                    "--export-dir",
                    str(Path(tmp) / "exports_tg"),
                ]
            )
            self.assertEqual(code_tg, 0)

    def test_web_dashboard_api_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server = create_server(host="127.0.0.1", port=0, db_path=Path(tmp) / "web.db")
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # 1. Serve HTML dashboard
                with urllib.request.urlopen(f"{base}/") as resp:
                    self.assertEqual(resp.status, 200)
                    html = resp.read().decode("utf-8")
                    self.assertIn("Creator Scout Agent", html)

                # 2. POST /api/run (Telegram Demo)
                req = urllib.request.Request(
                    f"{base}/api/run",
                    data=json.dumps(
                        {
                            "platform": "telegram",
                            "mode": "demo",
                            "niche": "ai gaming",
                            "geo": "RU,KZ",
                            "target_count": 3,
                            "max_cpm_usd": 15,
                            "ui_lang": "ru",
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as resp:
                    run_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(run_data["shortlist_count"], 3)
                self.assertEqual(run_data["newly_blocklisted_count"], 2)
                self.assertIn("ШОРТЛИСТ", run_data["digest"])
                self.assertNotIn("—", run_data["digest"])
                self.assertTrue(run_data["shortlist"][0]["outreach_dm"])
                self.assertNotIn("—", run_data["shortlist"][0]["outreach_dm"])
                self.assertGreaterEqual(len(run_data["shortlist"][0]["recent_videos"]), 1)

                # 3. POST /api/decision (Approve first shortlisted creator)
                cid = run_data["shortlist"][0]["creator_id"]
                dec_req = urllib.request.Request(
                    f"{base}/api/decision",
                    data=json.dumps({"creator_id": cid, "human_status": "approved"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(dec_req) as resp:
                    dec_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(dec_data["ok"])
                self.assertEqual(dec_data["memory_stats"]["human_approved"], 1)

                # 4. GET /api/export/<run_id>
                with urllib.request.urlopen(f"{base}/api/export/{run_data['run_id']}") as resp:
                    csv_text = resp.read().decode("utf-8-sig")
                    self.assertIn("contact_tg", csv_text)
                    self.assertIn("approved", csv_text)

                # 5. GET /api/evals
                with urllib.request.urlopen(f"{base}/api/evals") as resp:
                    eval_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(eval_data["passed"], eval_data["total"])
                self.assertGreaterEqual(eval_data["total"], 5)
            finally:
                server.shutdown()
                server.server_close()

    def test_all_eval_benchmarks_pass(self) -> None:
        results = run_all_evals(write_report=False)
        self.assertEqual(len(results), 5)
        self.assertTrue(all(r.passed for r in results), f"Failed evals: {[r for r in results if not r.passed]}")


if __name__ == "__main__":
    unittest.main()
