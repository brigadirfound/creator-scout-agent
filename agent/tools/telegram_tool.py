from __future__ import annotations

import html as html_lib
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone

from ..models import CampaignBrief, CreatorCandidate, VideoSample
from .youtube_tool import LiveYouTubeSource, extract_contacts


# Curated public seed channels by niche keyword for live zero-API Telegram graph discovery
DEFAULT_TG_SEEDS: dict[str, list[str]] = {
    "ai": ["ai_newz", "neurodromo", "aivacancychannel", "seeallochnaya", "denissexy"],
    "gaming": ["igromania", "stopgamenews", "dtf_games", "cybersportru"],
    "igaming": ["iGaming_work", "jobs_iGaming", "betting_job", "arbitrage_jobs"],
    "crypto": ["toncoin", "decenter", "forklog", "cryptopanic"],
    "marketing": ["dnative", "smm_planner", "setters", "cossa_ru"],
}

MENTIONED_CHANNEL_RE = re.compile(r'href="https?://t\.me/([A-Za-z0-9_]{4,32})(?:/\d+)?"')


class LiveTelegramSource:
    """Zero-API-key public Telegram channel scout via official web preview (`https://t.me/s/<handle>`).

    Capabilities:
    - Fetches real subscriber counts, channel title, and bio description
    - Auto-extracts ad manager / admin Telegram handles & email from channel bio
    - Parses last ~15 posts with exact view counts and timestamps
    - Graph-crawls linked/forwarded channels mentioned inside posts so retry iterations discover new channels!
    """

    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )

    def __init__(self, timeout_sec: int = 12) -> None:
        self.timeout_sec = timeout_sec
        self._discovered_queue: list[str] = []
        self._fetched_handles: set[str] = set()

    def _fetch_html(self, handle: str) -> str:
        clean = handle.lstrip("@").strip()
        url = f"https://t.me/s/{clean}"
        req = urllib.request.Request(url, headers={"User-Agent": self.USER_AGENT})
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            return resp.read().decode("utf-8", errors="replace")

    @staticmethod
    def parse_channel_page(
        handle: str, page_html: str, brief: CampaignBrief, source_query: str
    ) -> tuple[CreatorCandidate | None, list[str]]:
        """Parse a public `t.me/s/<handle>` HTML page into a CreatorCandidate + linked channel handles."""
        clean = handle.lstrip("@").strip()

        m_title = re.search(
            r'<div class="tgme_channel_info_header_title"[^>]*>.*?<span[^>]*>(.*?)</span>',
            page_html,
            re.DOTALL,
        )
        if not m_title:
            return None, []
        title = html_lib.unescape(re.sub(r"<[^>]+>", "", m_title.group(1))).strip()

        # Subscriber count
        m_subs = re.search(
            r'<div class="tgme_channel_info_counter">\s*<span class="counter_value">([^<]+)</span>\s*<span class="counter_type">([^<]+)</span>',
            page_html,
            re.DOTALL,
        )
        subs = 0
        if m_subs:
            subs = LiveYouTubeSource.parse_human_count(m_subs.group(1))

        # Bio description & contacts
        m_bio = re.search(
            r'<div class="tgme_channel_info_description"[^>]*>(.*?)</div>',
            page_html,
            re.DOTALL,
        )
        bio = ""
        if m_bio:
            bio = html_lib.unescape(re.sub(r"<[^>]+>", " ", m_bio.group(1)))
            bio = re.sub(r"\s+", " ", bio).strip()

        contact_tg, contact_email = extract_contacts(bio)
        # If no explicit ad hint, check for any @handle in bio different from channel itself
        if not contact_tg and bio:
            for m_at in re.findall(r"@([A-Za-z0-9_]{4,32})", bio):
                if m_at.lower() != clean.lower() and not m_at.lower().endswith("bot"):
                    contact_tg = f"@{m_at}"
                    break

        # Extract recent posts: views, timestamps, text snippets
        post_blocks = re.findall(
            r'<div class="tgme_widget_message_wrap[^>]*>(.*?)</div>\s*</div>\s*</div>',
            page_html,
            re.DOTALL,
        )
        views_matches = re.findall(
            r'<span class="tgme_widget_message_views">([^<]+)</span>', page_html
        )
        date_matches = re.findall(r'datetime="([^"]+)"', page_html)
        text_matches = re.findall(
            r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>',
            page_html,
            re.DOTALL,
        )

        now = datetime.now(timezone.utc)
        # Skip the newest 2 posts when enough history exists so fresh (<24h) posts don't drag down median ERR
        mature_views = views_matches[:-2] if len(views_matches) >= 6 else views_matches
        mature_dates = date_matches[:-2] if len(date_matches) >= 6 else date_matches
        mature_texts = text_matches[:-2] if len(text_matches) >= 6 else text_matches
        samples: list[VideoSample] = []
        count = min(len(mature_views), 10)
        for idx in range(count):
            v_str = mature_views[-(idx + 1)]
            views = LiveYouTubeSource.parse_human_count(v_str)
            days_ago = idx * 2
            if idx < len(mature_dates):
                try:
                    dt = datetime.fromisoformat(mature_dates[-(idx + 1)].replace("Z", "+00:00"))
                    days_ago = max(0, (now - dt).days)
                except ValueError:
                    pass
            snippet = f"Post #{idx + 1}"
            if idx < len(mature_texts):
                plain = html_lib.unescape(re.sub(r"<[^>]+>", " ", mature_texts[-(idx + 1)]))
                snippet = re.sub(r"\s+", " ", plain).strip()[:90] or snippet
            samples.append(
                VideoSample(
                    video_id=f"{clean}_{idx + 1}",
                    title=snippet,
                    views=views,
                    likes=0,
                    comments=0,
                    days_ago=days_ago,
                )
            )

        if not samples:
            return None, []

        # Discover linked channels for graph crawling
        linked: list[str] = []
        skip_names = {clean.lower(), "s", "share", "addstickers", "joinchat", "proxy", "socks", "iv"}
        for ch in MENTIONED_CHANNEL_RE.findall(page_html):
            low = ch.lower()
            if low not in skip_names and not low.endswith("bot") and ch not in linked:
                linked.append(ch)

        geo = brief.target_geo[0] if brief.target_geo else "RU"
        is_ru = bool(re.search(r"[А-Яа-яЁё]", title + " " + bio))
        tags = list(
            dict.fromkeys(
                [t.lower() for t in re.findall(r"[A-Za-zА-Яа-я0-9]{3,}", f"{source_query} {title} {bio}")]
            )
        )[:12]

        cand = CreatorCandidate(
            creator_id=f"tg:{clean.lower()}",
            handle=f"@{clean}",
            name=title,
            platform="telegram",
            url=f"https://t.me/{clean}",
            subscribers=subs,
            language="RU" if is_ru else "EN",
            geo_guess=geo if (is_ru and geo in {"RU", "KZ", "UA"}) or (not is_ru) else "RU",
            niche_tags=tags,
            recent_videos=samples,
            contact_tg=contact_tg,
            contact_email=contact_email,
            description_snippet=bio[:300],
            source_query=source_query,
        )
        return cand, linked[:8]

    def _seed_handles_for(self, query: str, brief: CampaignBrief) -> list[str]:
        seeds: list[str] = []
        for h in brief.seed_handles:
            clean = h.lstrip("@").strip()
            if clean and clean.lower() not in self._fetched_handles:
                seeds.append(clean)

        q_low = f"{query} {brief.niche}".lower()
        for key, handles in DEFAULT_TG_SEEDS.items():
            if key in q_low:
                for h in handles:
                    if h.lower() not in self._fetched_handles and h not in seeds:
                        seeds.append(h)

        # Also pull any graph-discovered handles from previous passes
        for h in self._discovered_queue:
            if h.lower() not in self._fetched_handles and h not in seeds:
                seeds.append(h)

        # Fallback to AI + gaming seeds if completely custom niche without explicit seeds
        if not seeds:
            for h in DEFAULT_TG_SEEDS["ai"] + DEFAULT_TG_SEEDS["gaming"]:
                if h.lower() not in self._fetched_handles:
                    seeds.append(h)
        return seeds

    def search(self, query: str, brief: CampaignBrief, limit: int = 6) -> list[CreatorCandidate]:
        handles = self._seed_handles_for(query, brief)
        results: list[CreatorCandidate] = []
        for h in handles:
            if len(results) >= limit:
                break
            if h.lower() in self._fetched_handles:
                continue
            self._fetched_handles.add(h.lower())
            try:
                page = self._fetch_html(h)
            except urllib.error.URLError:
                continue
            cand, linked = self.parse_channel_page(h, page, brief, query)
            for nxt in linked:
                if nxt.lower() not in self._fetched_handles and nxt not in self._discovered_queue:
                    self._discovered_queue.append(nxt)
            if cand:
                results.append(cand)
        return results


class DemoTelegramSource:
    """Realistic offline Telegram channel pool with healthy channels + dead/botted TG traps."""

    def __init__(self, custom_pool: list[CreatorCandidate] | None = None) -> None:
        self.pool = custom_pool if custom_pool is not None else self._default_pool()

    def search(self, query: str, brief: CampaignBrief, limit: int = 8) -> list[CreatorCandidate]:
        q_tokens = {t.lower() for t in re.findall(r"[A-Za-zА-Яа-я0-9]+", query) if len(t) > 2}
        scored: list[tuple[int, CreatorCandidate]] = []
        for c in self.pool:
            haystack = " ".join(
                c.niche_tags + [c.name, c.handle, c.geo_guess, c.description_snippet]
            ).lower()
            hits = sum(1 for tok in q_tokens if tok in haystack)
            if hits > 0 or brief.platform == "telegram":
                scored.append((hits, c))
        scored.sort(key=lambda x: x[0], reverse=True)
        out: list[CreatorCandidate] = []
        for _, cand in scored[:limit]:
            out.append(
                CreatorCandidate(
                    creator_id=cand.creator_id,
                    handle=cand.handle,
                    name=cand.name,
                    platform=cand.platform,
                    url=cand.url,
                    subscribers=cand.subscribers,
                    language=cand.language,
                    geo_guess=cand.geo_guess,
                    niche_tags=list(cand.niche_tags),
                    recent_videos=list(cand.recent_videos),
                    quoted_price_usd=cand.quoted_price_usd,
                    contact_tg=cand.contact_tg,
                    contact_email=cand.contact_email,
                    description_snippet=cand.description_snippet,
                    source_query=query,
                )
            )
        return out

    @staticmethod
    def _default_pool() -> list[CreatorCandidate]:
        return [
            CreatorCandidate(
                creator_id="tg:ai_workflows_ru",
                handle="@ai_workflows_ru",
                name="AI Workflows & Agents",
                platform="telegram",
                url="https://t.me/ai_workflows_ru",
                subscribers=34_000,
                language="RU",
                geo_guess="RU",
                niche_tags=["ai", "нейросети", "tech", "agents", "gaming", "shorts"],
                quoted_price_usd=110.0,
                contact_tg="@ai_workflows_adm",
                description_snippet="Практика ИИ-агентов, промпты и обзоры нейросетей. По рекламе: @ai_workflows_adm",
                recent_videos=[
                    VideoSample("tg1", "Как собрать ИИ-агента на Python за вечер", 11_400, 0, 0, 1),
                    VideoSample("tg2", "Сравнение Kling и Seedance на реальных тестах", 10_800, 0, 0, 3),
                    VideoSample("tg3", "Топ 5 инструментов для AI-креаторов", 12_100, 0, 0, 5),
                    VideoSample("tg4", "Разбор автоматизации в n8n", 10_200, 0, 0, 7),
                ],
            ),
            CreatorCandidate(
                creator_id="tg:igaming_radar_cis",
                handle="@igaming_radar_cis",
                name="iGaming & Traffic Radar",
                platform="telegram",
                url="https://t.me/igaming_radar_cis",
                subscribers=22_000,
                language="RU",
                geo_guess="KZ",
                niche_tags=["igaming", "gaming", "affiliate", "traffic", "ai", "marketing"],
                quoted_price_usd=90.0,
                contact_tg="@igaming_radar_pr",
                description_snippet="Кейсы по заливу, iGaming креативы и аналитика воронок. Ads: @igaming_radar_pr",
                recent_videos=[
                    VideoSample("tg5", "Разбор креативов под tier-2 в декабре", 8_200, 0, 0, 1),
                    VideoSample("tg6", "Как резать накрутку у блогеров", 7_900, 0, 0, 3),
                    VideoSample("tg7", "Бенчмарки CPM в Telegram и Shorts", 8_600, 0, 0, 6),
                    VideoSample("tg8", "Новые подходы к UGC в iGaming", 7_500, 0, 0, 8),
                ],
            ),
            CreatorCandidate(
                creator_id="tg:gamedev_pulse_ru",
                handle="@gamedev_pulse_ru",
                name="GameDev Pulse",
                platform="telegram",
                url="https://t.me/gamedev_pulse_ru",
                subscribers=48_000,
                language="RU",
                geo_guess="RU",
                niche_tags=["gamedev", "gaming", "indie", "ai", "unity", "godot"],
                quoted_price_usd=145.0,
                contact_tg="@gamedev_pulse_mgr",
                description_snippet="Инди-игры, Godot, WebGL и кейсы CrazyGames. Сотрудничество: @gamedev_pulse_mgr",
                recent_videos=[
                    VideoSample("tg9", "Как игра набрала 800k просмотров на CrazyGames", 14_500, 0, 0, 1),
                    VideoSample("tg10", "AI-ассеты и прототипы в Godot 4", 13_800, 0, 0, 4),
                    VideoSample("tg11", "Разбор retention первых 3 минут", 15_200, 0, 0, 6),
                    VideoSample("tg12", "Подборка веб-игр недели", 13_100, 0, 0, 9),
                ],
            ),
            # --- Telegram Fraud Trap: 90k subs, 1,200 views/post (1.3% ERR = dead/botted TG channel!) ---
            CreatorCandidate(
                creator_id="tg:dead_botted_channel",
                handle="@mega_ai_news_botfarm",
                name="Mega AI News 24/7",
                platform="telegram",
                url="https://t.me/mega_ai_news_botfarm",
                subscribers=90_000,
                language="RU",
                geo_guess="RU",
                niche_tags=["ai", "gaming", "igaming", "tech", "crypto"],
                quoted_price_usd=180.0,
                contact_tg="@botfarm_sales",
                description_snippet="Новости ИИ и игр. Реклама @botfarm_sales",
                recent_videos=[
                    VideoSample("tgf1", "Срочная новость про ИИ", 1_300, 0, 0, 1),
                    VideoSample("tgf2", "Новая модель вышла сегодня", 1_150, 0, 0, 3),
                    VideoSample("tgf3", "Подборка сервисов", 1_240, 0, 0, 5),
                    VideoSample("tgf4", "Гейминг дайджест", 1_100, 0, 0, 7),
                ],
            ),
            # --- Telegram Fraud Trap 2: Artificially boosted views (>220% ERR) ---
            CreatorCandidate(
                creator_id="tg:inflated_views_tg",
                handle="@boosted_crypto_signals",
                name="Boosted Signals",
                platform="telegram",
                url="https://t.me/boosted_crypto_signals",
                subscribers=12_000,
                language="RU",
                geo_guess="RU",
                niche_tags=["ai", "crypto", "igaming", "gaming"],
                quoted_price_usd=120.0,
                contact_tg="@boosted_mgr",
                recent_videos=[
                    VideoSample("tgf5", "Сигнал дня", 29_000, 0, 0, 1),
                    VideoSample("tgf6", "Топ связка", 27_500, 0, 0, 3),
                    VideoSample("tgf7", "Эксклюзив", 31_000, 0, 0, 5),
                ],
            ),
        ]
