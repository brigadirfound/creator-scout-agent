from __future__ import annotations

import csv
import io
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from ..models import AgentRunResult

CSV_FIELDNAMES = [
    "decision",
    "human_status",
    "fit_score",
    "handle",
    "name",
    "platform",
    "geo",
    "subscribers",
    "median_views",
    "views_to_subs_pct",
    "engagement_rate_pct",
    "stability_score",
    "fraud_risk",
    "est_cpm_usd",
    "suggested_price_usd",
    "contact_tg",
    "contact_email",
    "url",
    "fraud_flags",
    "rationale",
    "outreach_angle",
    "creator_id",
]


def build_csv_text(result: AgentRunResult) -> str:
    """Return Google Sheets-ready CSV content as UTF-8 string."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_FIELDNAMES, extrasaction="ignore")
    writer.writeheader()
    for s in result.shortlist + result.rejected + result.newly_blocklisted:
        writer.writerow(s.to_flat_dict())
    return buf.getvalue()


def export_csv(result: AgentRunResult, output_path: str | Path) -> Path:
    """Export shortlisted + rejected + blocklisted creators as a Google Sheets-ready CSV."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_csv_text(result), encoding="utf-8-sig", newline="")
    return path


def format_telegram_digest(result: AgentRunResult) -> str:
    """Build a concise plain-text Telegram digest in RU or EN for human approval checkpoint."""
    b = result.brief
    is_ru = b.ui_lang.lower() == "ru"
    metric_label = "ERR" if b.platform == "telegram" else "ER"

    if is_ru:
        lines = [
            f"Дайджест Creator Scout [{result.run_id}]",
            f"Площадка: {b.platform} | Ниша: {b.niche} | ГЕО: {', '.join(b.target_geo)} | Лимит CPM: ${b.max_cpm_usd:.1f}",
            (
                f"Статус: {result.status} | Итераций: {result.iterations_run} | "
                f"Шортлист: {len(result.shortlist)}/{b.target_count} | "
                f"В бан-лист: {len(result.newly_blocklisted)} | "
                f"Пропущено из памяти: {len(result.skipped_from_memory)}"
            ),
            "",
        ]
        if result.shortlist:
            lines.append("ШОРТЛИСТ (ждёт подтверждения):")
            for idx, s in enumerate(result.shortlist, 1):
                c = s.candidate
                a = s.audit
                contact_parts = [p for p in (c.contact_tg, c.contact_email) if p]
                contact_str = f" | Контакт: {', '.join(contact_parts)}" if contact_parts else ""
                lines.append(
                    f"{idx}. {c.handle} ({c.geo_guess}, {c.subscribers:,} сабов) - "
                    f"скор {s.fit_score:.0f}/100 | медиана {int(a.median_views):,} просм. | "
                    f"{metric_label} {a.engagement_rate*100:.1f}% | CPM ${a.estimated_cpm_usd:.1f} (~${a.suggested_price_usd:.0f})"
                )
                lines.append(f"   Ссылка: {c.url}{contact_str}")
                lines.append(f"   Заход: {s.outreach_angle}")
        else:
            lines.append("ШОРТЛИСТ: 0 подходящих авторов по текущим лимитам.")

        if result.newly_blocklisted:
            lines.append("")
            lines.append("АВТО-БАН (сигналы накрутки / ботов):")
            for s in result.newly_blocklisted:
                lines.append(
                    f"- {s.candidate.handle}: риск {s.audit.fraud_risk:.2f} ({'; '.join(s.audit.fraud_flags[:2])})"
                )

        lines.append("")
        lines.append("Следующий шаг: подтверди или отклони авторов, чтобы обновить память SQLite перед рассылкой.")
        return "\n".join(lines)

    lines = [
        f"Creator Scout Digest [{result.run_id}]",
        f"Platform: {b.platform} | Niche: {b.niche} | GEO: {', '.join(b.target_geo)} | Max CPM: ${b.max_cpm_usd:.1f}",
        (
            f"Status: {result.status} | Iterations: {result.iterations_run} | "
            f"Shortlist: {len(result.shortlist)}/{b.target_count} | "
            f"Blocklisted: {len(result.newly_blocklisted)} | "
            f"Skipped (memory): {len(result.skipped_from_memory)}"
        ),
        "",
    ]

    if result.shortlist:
        lines.append("SHORTLIST (awaiting approval):")
        for idx, s in enumerate(result.shortlist, 1):
            c = s.candidate
            a = s.audit
            contact_parts = [p for p in (c.contact_tg, c.contact_email) if p]
            contact_str = f" | Contact: {', '.join(contact_parts)}" if contact_parts else ""
            lines.append(
                f"{idx}. {c.handle} ({c.geo_guess}, {c.subscribers:,} subs) - "
                f"fit {s.fit_score:.0f}/100 | med {int(a.median_views):,} views | "
                f"{metric_label} {a.engagement_rate*100:.1f}% | est CPM ${a.estimated_cpm_usd:.1f} (~${a.suggested_price_usd:.0f})"
            )
            lines.append(f"   URL: {c.url}{contact_str}")
            lines.append(f"   Pitch: {s.outreach_angle}")
    else:
        lines.append("SHORTLIST: 0 qualified creators found under current caps.")

    if result.newly_blocklisted:
        lines.append("")
        lines.append("AUTO-BLOCKLISTED (fraud/bot signals):")
        for s in result.newly_blocklisted:
            lines.append(
                f"- {s.candidate.handle}: risk {s.audit.fraud_risk:.2f} ({'; '.join(s.audit.fraud_flags[:2])})"
            )

    lines.append("")
    lines.append("Next step: approve/reject creators to update SQLite memory before outreach.")
    return "\n".join(lines)


def send_telegram_digest(
    digest_text: str,
    bot_token: str | None = None,
    chat_id: str | None = None,
    timeout_sec: int = 15,
) -> bool:
    """Optionally push the digest to Telegram via Bot API when credentials are set."""
    token = bot_token or os.getenv("TELEGRAM_BOT_TOKEN", "")
    target_chat = chat_id or os.getenv("TELEGRAM_CHAT_ID", "")
    if not token or not target_chat:
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": target_chat,
            "text": digest_text[:4000],
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return resp.status == 200
    except urllib.error.URLError:
        return False
