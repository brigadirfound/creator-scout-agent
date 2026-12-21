from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from .models import AuditMetrics, CampaignBrief, CreatorCandidate


class LLMClient:
    """Zero-dependency OpenAI-compatible client with model fallback + offline heuristic mode.

    Works with Groq, OpenRouter, OpenAI, Gemini OpenAI endpoint, or local Ollama
    via env vars or explicit constructor params:
      LLM_API_KEY, LLM_BASE_URL, LLM_MODELS (comma-separated fallback chain)
    """

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        models: list[str] | None = None,
        offline_mode: bool = False,
        timeout_sec: int = 25,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("LLM_API_KEY", "")
        self.base_url = (
            base_url
            or os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
        ).rstrip("/")
        env_models = os.getenv("LLM_MODELS", "llama-3.3-70b-versatile,llama-3.1-8b-instant")
        self.models = models or [m.strip() for m in env_models.split(",") if m.strip()]
        self.offline_mode = offline_mode or not bool(self.api_key)
        self.timeout_sec = timeout_sec

    @property
    def mode_label(self) -> str:
        if self.offline_mode:
            return "offline_heuristic"
        return f"live_llm ({self.models[0] if self.models else 'custom'})"

    def _chat_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any] | None:
        if self.offline_mode:
            return None

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        for model in self.models:
            payload = {
                "model": model,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                    content = body["choices"][0]["message"]["content"]
                    return json.loads(content)
            except (urllib.error.URLError, KeyError, json.JSONDecodeError, TimeoutError):
                continue
        return None

    def plan_queries(
        self, brief: CampaignBrief, previous_queries: list[str], iteration: int
    ) -> list[str]:
        """Generate search queries for initial discovery or retry expansion."""
        if not self.offline_mode:
            sys_p = (
                "You are a creator-scouting planner. Return strict JSON: "
                '{"queries": ["q1", "q2", "q3"]}. Keep queries short and specific.'
            )
            usr_p = json.dumps(
                {
                    "niche": brief.niche,
                    "platform": brief.platform,
                    "target_geo": brief.target_geo,
                    "previous_queries": previous_queries,
                    "iteration": iteration,
                    "instruction": "Generate fresh search queries that do not repeat previous_queries.",
                },
                ensure_ascii=False,
            )
            parsed = self._chat_json(sys_p, usr_p)
            if parsed and isinstance(parsed.get("queries"), list):
                fresh = [
                    str(q).strip()
                    for q in parsed["queries"]
                    if str(q).strip() and str(q).strip() not in previous_queries
                ]
                if fresh:
                    return fresh[:4]

        base = brief.niche.strip().lower()
        geo_hint = " ".join(brief.target_geo[:2]).lower() if brief.target_geo else ""
        if iteration == 1:
            candidates = [
                f"{base} shorts",
                f"{base} обзор",
                f"{base} {geo_hint}".strip(),
            ]
        elif iteration == 2:
            candidates = [
                f"{base} gameplay",
                f"{base} trends",
                f"{base} micro creator",
            ]
        else:
            candidates = [
                f"{base} community",
                f"{base} tips",
                f"{base} challenge",
            ]
        return [q for q in candidates if q not in previous_queries]

    @staticmethod
    def build_outreach_dm(
        candidate: CreatorCandidate, audit: AuditMetrics, brief: CampaignBrief
    ) -> str:
        """Build a clean, human, paste-ready outreach DM in RU or EN (zero em dashes)."""
        is_ru = brief.ui_lang.lower() == "ru"
        is_tg = candidate.platform.lower() == "telegram"
        med = int(round(audit.median_views))
        price = int(round(audit.suggested_price_usd))

        if is_ru:
            if is_tg:
                return (
                    f"Привет! Смотрю твой канал {candidate.handle}, нравится живая подача и стабильные охваты (~{med:,} на пост).\n\n"
                    f"Хотим протестировать нативную интеграцию в нише {brief.niche} с трекинговой ссылкой. "
                    f"Ориентируемся на тестовый бюджет около ${price} (либо можем обсудить формат). Подскажешь актуальный прайс и свободные даты?"
                )
            model_text = (
                f"оплату за просмотры с потолком (ориентир до ${price} за тест)"
                if brief.pricing_model == "cpv_cap"
                else f"гибрид фикс + % с оплат (тестовый бюджет около ${price})"
            )
            return (
                f"Привет! Попались твои ролики на {candidate.handle}, крутой темп и стабильные просмотры (~{med:,} в среднем).\n\n"
                f"Ищем авторов под тестовую нативную рекламу в теме {brief.niche}. "
                f"Предлагаем {model_text}. Интересно поработать? Если да, скину короткие условия и пример."
            )

        # English outreach DM
        if is_tg:
            return (
                f"Hi! I came across your Telegram channel {candidate.handle} and noticed your consistent reach (~{med:,} median views per post).\n\n"
                f"We are looking to test a native placement in the {brief.niche} niche with a tracked link (est. test budget around ${price}). "
                f"Could you share your current rate card and open slots?"
            )
        model_en = (
            f"pay-per-view with a cap (est. around ${price} for a test)"
            if brief.pricing_model == "cpv_cap"
            else f"a hybrid fix + RevShare deal (test budget around ${price})"
        )
        return (
            f"Hi! Found your channel {candidate.handle} and liked your pacing and consistent views (~{med:,} median).\n\n"
            f"We are testing native short-form integrations in the {brief.niche} niche and offer {model_en}. "
            f"Open to a quick test collaboration? Happy to share a short brief."
        )

    def evaluate_creator(
        self, candidate: CreatorCandidate, audit: AuditMetrics, brief: CampaignBrief
    ) -> dict[str, Any]:
        """Score a candidate creator and produce decision + rationale + outreach DM."""
        is_ru = brief.ui_lang.lower() == "ru"
        default_dm = self.build_outreach_dm(candidate, audit, brief)

        if not self.offline_mode:
            lang_inst = (
                "Write rationale, hook_notes, outreach_angle, and outreach_dm in natural Russian without em dashes."
                if is_ru
                else "Write rationale, hook_notes, outreach_angle, and outreach_dm in concise English."
            )
            sys_p = (
                "You evaluate creator candidates for performance ad campaigns. "
                "Return strict JSON with keys: fit_score (0-100 number), "
                "decision ('shortlist' | 'reject' | 'blocklist'), "
                "rationale (concise 1-2 sentences), hook_notes (1 sentence), "
                "outreach_angle (1 sentence), outreach_dm (short 2-paragraph human DM). "
                "If audit.fraud_risk >= 0.55 you MUST return decision='blocklist'. "
                "If audit.passed_hard_filters is false you MUST NOT return 'shortlist'. "
                + lang_inst
            )
            usr_p = json.dumps(
                {
                    "brief": {
                        "niche": brief.niche,
                        "platform": brief.platform,
                        "target_geo": brief.target_geo,
                        "max_cpm_usd": brief.max_cpm_usd,
                        "pricing_model": brief.pricing_model,
                    },
                    "creator": {
                        "handle": candidate.handle,
                        "name": candidate.name,
                        "subscribers": candidate.subscribers,
                        "geo": candidate.geo_guess,
                        "niche_tags": candidate.niche_tags,
                        "contact_tg": candidate.contact_tg,
                        "sample_titles": [v.title for v in candidate.recent_videos[:4]],
                    },
                    "audit": {
                        "median_views": audit.median_views,
                        "engagement_rate": audit.engagement_rate,
                        "stability_score": audit.stability_score,
                        "fraud_risk": audit.fraud_risk,
                        "fraud_flags": audit.fraud_flags,
                        "estimated_cpm_usd": audit.estimated_cpm_usd,
                        "suggested_price_usd": audit.suggested_price_usd,
                        "passed_hard_filters": audit.passed_hard_filters,
                    },
                },
                ensure_ascii=False,
            )
            parsed = self._chat_json(sys_p, usr_p)
            if parsed and {"fit_score", "decision", "rationale"} <= set(parsed.keys()):
                decision = str(parsed["decision"])
                if audit.fraud_risk >= 0.55:
                    decision = "blocklist"
                elif not audit.passed_hard_filters and decision == "shortlist":
                    decision = "reject"
                return {
                    "fit_score": float(parsed["fit_score"]),
                    "decision": decision,
                    "rationale": str(parsed["rationale"]),
                    "hook_notes": str(parsed.get("hook_notes", "")),
                    "outreach_angle": str(parsed.get("outreach_angle", "")),
                    "outreach_dm": str(parsed.get("outreach_dm") or default_dm),
                }

        # Deterministic heuristic evaluation (used in offline/demo/CI mode)
        niche_tokens = {
            t.strip().lower() for t in brief.niche.replace("/", " ").split() if len(t) > 2
        }
        tag_tokens = {t.lower() for t in candidate.niche_tags}
        title_text = " ".join(v.title.lower() for v in candidate.recent_videos)
        overlap = sum(
            1 for tok in niche_tokens if tok in tag_tokens or tok in title_text
        )
        niche_ratio = overlap / max(len(niche_tokens), 1)

        if audit.fraud_risk >= 0.55:
            rat = (
                f"Авто-бан за высокий риск накрутки ({audit.fraud_risk:.2f}): {', '.join(audit.fraud_flags[:2])}."
                if is_ru
                else f"Auto-blocklisted due to high fraud risk ({audit.fraud_risk:.2f}): {', '.join(audit.fraud_flags[:2])}."
            )
            return {
                "fit_score": round(max(0.0, 25.0 * (1.0 - audit.fraud_risk)), 1),
                "decision": "blocklist",
                "rationale": rat,
                "hook_notes": "Пропуск: аномальные или мёртвые метрики." if is_ru else "Skip: artificial or dead audience.",
                "outreach_angle": "",
                "outreach_dm": "",
            }

        if not audit.passed_hard_filters:
            rat = (
                f"Отсеян по жёстким лимитам брифа: {', '.join(audit.fraud_flags[:2])}."
                if is_ru
                else f"Filtered out on hard brief constraints: {', '.join(audit.fraud_flags[:2])}."
            )
            return {
                "fit_score": round(min(48.0, 20.0 + niche_ratio * 25.0), 1),
                "decision": "reject",
                "rationale": rat,
                "hook_notes": "Не проходит по текущим лимитам." if is_ru else "Does not meet current campaign caps.",
                "outreach_angle": "",
                "outreach_dm": "",
            }

        if niche_ratio == 0.0:
            rat = (
                f"Живые метрики, но теги ({', '.join(candidate.niche_tags[:4])}) мимо ниши '{brief.niche}'."
                if is_ru
                else f"Healthy metrics, but content tags ({', '.join(candidate.niche_tags[:4])}) miss target niche '{brief.niche}'."
            )
            return {
                "fit_score": 38.0,
                "decision": "reject",
                "rationale": rat,
                "hook_notes": "Нецелевая ниша." if is_ru else "Off-niche audience.",
                "outreach_angle": "",
                "outreach_dm": "",
            }

        is_tg = candidate.platform.lower() == "telegram"
        er_denom = 0.30 if is_tg else 0.06
        er_label = "ERR" if is_tg else "ER"
        er_score = min(1.0, audit.engagement_rate / er_denom) * 25.0
        stab_score = audit.stability_score * 25.0
        cpm_efficiency = max(
            0.0, min(1.0, (brief.max_cpm_usd - audit.estimated_cpm_usd) / max(brief.max_cpm_usd, 1.0))
        ) * 20.0
        niche_score = min(1.0, niche_ratio) * 30.0
        fit = round(min(100.0, er_score + stab_score + cpm_efficiency + niche_score), 1)

        decision = "shortlist" if fit >= 55.0 else "reject"
        if is_ru:
            rationale = (
                f"Стабильные просмотры (медиана {int(audit.median_views):,}, стабильность {audit.stability_score:.2f}), "
                f"живой {er_label} {audit.engagement_rate*100:.1f}%, попадает в нишу '{brief.niche}' ({candidate.geo_guess})."
            )
            hook_notes = f"Свежий пример формата: '{candidate.recent_videos[0].title}'."
            if is_tg:
                outreach_angle = (
                    f"Писать {candidate.contact_tg or 'админу'}: тест нативного поста "
                    f"(~${audit.suggested_price_usd:.0f} при CPM ${audit.estimated_cpm_usd:.1f}) с уникальной ссылкой."
                )
            else:
                model_ru = (
                    f"оплата за просмотры с кэпом (~${audit.suggested_price_usd:.0f}, CPM ${audit.estimated_cpm_usd:.1f})"
                    if brief.pricing_model == "cpv_cap"
                    else f"гибрид фикс + RevShare (тест ~${audit.suggested_price_usd:.0f})"
                )
                c_hint = f" через {candidate.contact_tg}" if candidate.contact_tg else ""
                outreach_angle = f"Заход{c_hint}: {model_ru}, хук в первые 3 сек + трекинг-ссылка."
        else:
            rationale = (
                f"Consistent views (median {int(audit.median_views):,}, stability {audit.stability_score:.2f}), "
                f"healthy {er_label} {audit.engagement_rate*100:.1f}%, fits {brief.niche} in {candidate.geo_guess}."
            )
            hook_notes = f"Recent format sample: '{candidate.recent_videos[0].title}'."
            if is_tg:
                outreach_angle = (
                    f"DM {candidate.contact_tg or 'channel admin'}: test native post "
                    f"(~${audit.suggested_price_usd:.0f} at ${audit.estimated_cpm_usd:.1f} CPM) with unique tracked invite link."
                )
            else:
                pricing_pitch = (
                    f"pay-per-view cap (~${audit.suggested_price_usd:.0f} est. at ${audit.estimated_cpm_usd:.1f} CPM)"
                    if brief.pricing_model == "cpv_cap"
                    else f"hybrid fix + RevShare (~${audit.suggested_price_usd:.0f} test budget)"
                )
                contact_hint = f" via {candidate.contact_tg}" if candidate.contact_tg else ""
                outreach_angle = (
                    f"Pitch{contact_hint} {pricing_pitch} with a 3-second native hook and tracked bot link."
                )

        return {
            "fit_score": fit,
            "decision": decision,
            "rationale": rationale,
            "hook_notes": hook_notes,
            "outreach_angle": outreach_angle,
            "outreach_dm": default_dm,
        }
