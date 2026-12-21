from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from agent.llm_client import LLMClient
from agent.memory import AgentMemory
from agent.models import AgentRunResult, CampaignBrief
from agent.orchestrator import CreatorScoutOrchestrator
from agent.tools.export_tool import build_csv_text, format_telegram_digest
from agent.tools.telegram_tool import DemoTelegramSource, LiveTelegramSource
from agent.tools.youtube_tool import DemoCreatorSource, LiveYouTubeSource
from evals.run_evals import run_all_evals

ROOT = Path(__file__).resolve().parent
STATIC_INDEX = ROOT / "static" / "index.html"


class DashboardState:
    def __init__(self, db_path: str | Path = "data/agent_memory.db") -> None:
        self.memory = AgentMemory(db_path)
        self.runs: dict[str, AgentRunResult] = {}
        self.latest_run_id: str | None = None


def create_handler(state: DashboardState):
    class ScoutHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(
            self,
            data: bytes,
            content_type: str,
            status: int = HTTPStatus.OK,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return {}

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path in {"/", "/index.html"}:
                if not STATIC_INDEX.exists():
                    self._send_json({"error": "index.html not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_bytes(STATIC_INDEX.read_bytes(), "text/html; charset=utf-8")
                return

            if path == "/api/memory":
                self._send_json(
                    {
                        "stats": state.memory.get_stats(),
                        "creators": state.memory.list_creators(limit=150),
                        "blocklist": state.memory.list_blocklist(),
                        "runs": state.memory.list_runs(limit=25),
                    }
                )
                return

            if path == "/api/evals":
                results = run_all_evals(write_report=True)
                self._send_json(
                    {
                        "passed": sum(1 for r in results if r.passed),
                        "total": len(results),
                        "cases": [
                            {
                                "name": r.name,
                                "passed": r.passed,
                                "precision": round(r.precision * 100, 1),
                                "fraud_catch_rate": round(r.fraud_catch_rate * 100, 1),
                                "budget_compliance": round(r.budget_compliance * 100, 1),
                                "iterations_run": r.iterations_run,
                                "notes": r.notes,
                            }
                            for r in results
                        ],
                    }
                )
                return

            if path.startswith("/api/export/"):
                run_id = path.split("/api/export/", 1)[1].strip()
                res = state.runs.get(run_id)
                if not res:
                    self._send_json({"error": "Run not found in active session"}, HTTPStatus.NOT_FOUND)
                    return
                csv_bytes = build_csv_text(res).encode("utf-8-sig")
                self._send_bytes(
                    csv_bytes,
                    "text/csv; charset=utf-8",
                    extra_headers={
                        "Content-Disposition": f'attachment; filename="{run_id}_shortlist.csv"'
                    },
                )
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            body = self._read_json_body()

            if path == "/api/run":
                platform = str(body.get("platform", "youtube_shorts")).strip()
                if platform not in {"youtube_shorts", "telegram"}:
                    platform = "youtube_shorts"
                mode = str(body.get("mode", "demo")).strip().lower()
                use_live = mode == "live"
                ui_lang = str(body.get("ui_lang", "ru")).strip().lower()
                if ui_lang not in {"ru", "en"}:
                    ui_lang = "ru"

                raw_geo = str(body.get("geo", "RU,KZ,UA"))
                geo_list = [g.strip().upper() for g in raw_geo.split(",") if g.strip()]
                raw_seeds = str(body.get("seeds", ""))
                seed_list = [s.strip().lstrip("@") for s in raw_seeds.split(",") if s.strip()]

                brief = CampaignBrief(
                    niche=str(body.get("niche", "gaming")).strip() or "gaming",
                    target_geo=geo_list,
                    platform=platform,
                    target_count=max(1, min(20, int(body.get("target_count", 4)))),
                    max_subscribers=max(1_000, int(body.get("max_subscribers", 150_000))),
                    min_median_views=max(0, int(body.get("min_median_views", 5_000))),
                    max_cpm_usd=max(1.0, float(body.get("max_cpm_usd", 12.0))),
                    pricing_model=str(body.get("pricing_model", "cpv_cap")),
                    max_retries=max(0, min(3, int(body.get("max_retries", 2)))),
                    seed_handles=seed_list,
                    ui_lang=ui_lang,
                )
                skip_seen = bool(body.get("skip_seen", False))

                if platform == "telegram":
                    source = LiveTelegramSource() if use_live else DemoTelegramSource()
                else:
                    source = LiveYouTubeSource() if use_live else DemoCreatorSource()

                llm_api_key = str(body.get("llm_api_key", "")).strip() or None
                llm_base_url = str(body.get("llm_base_url", "")).strip() or None
                llm_model = str(body.get("llm_model", "")).strip()
                llm_models = [m.strip() for m in llm_model.split(",") if m.strip()] if llm_model else None

                llm = LLMClient(
                    api_key=llm_api_key,
                    base_url=llm_base_url,
                    models=llm_models,
                    offline_mode=(not use_live and not llm_api_key),
                )
                orch = CreatorScoutOrchestrator(source=source, memory=state.memory, llm=llm)
                result = orch.run(brief, skip_previously_seen=skip_seen)
                state.runs[result.run_id] = result
                state.latest_run_id = result.run_id

                payload = result.to_api_dict()
                payload["digest"] = format_telegram_digest(result)
                payload["llm_mode"] = llm.mode_label
                payload["memory_stats"] = state.memory.get_stats()
                self._send_json(payload)
                return

            if path == "/api/decision":
                creator_id = str(body.get("creator_id", "")).strip()
                human_status = str(body.get("human_status", "")).strip()
                note = str(body.get("note", "")).strip()
                if not creator_id or human_status not in {"approved", "rejected", "blocklisted", "pending"}:
                    self._send_json({"error": "Invalid creator_id or human_status"}, HTTPStatus.BAD_REQUEST)
                    return

                state.memory.record_human_decision(creator_id, human_status, note)

                for run_res in state.runs.values():
                    for item in run_res.shortlist + run_res.rejected + run_res.newly_blocklisted:
                        if item.candidate.creator_id == creator_id:
                            item.human_status = human_status

                self._send_json(
                    {
                        "ok": True,
                        "creator_id": creator_id,
                        "human_status": human_status,
                        "memory_stats": state.memory.get_stats(),
                    }
                )
                return

            if path == "/api/unblock":
                creator_id = str(body.get("creator_id", "")).strip()
                if not creator_id:
                    self._send_json({"error": "Missing creator_id"}, HTTPStatus.BAD_REQUEST)
                    return
                state.memory.remove_from_blocklist(creator_id)
                self._send_json({"ok": True, "memory_stats": state.memory.get_stats()})
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return ScoutHandler


def create_server(
    host: str = "127.0.0.1", port: int = 8000, db_path: str | Path = "data/agent_memory.db"
) -> ThreadingHTTPServer:
    state = DashboardState(db_path=db_path)
    return ThreadingHTTPServer((host, port), create_handler(state))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Creator Scout Agent local web dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default="data/agent_memory.db")
    args = parser.parse_args(argv)

    server = create_server(host=args.host, port=args.port, db_path=args.db)
    print(f"Creator Scout Dashboard running at http://{args.host}:{args.port}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
