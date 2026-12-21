from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Protocol

from ..models import CampaignBrief, CreatorCandidate, VideoSample


class CreatorDiscoverySource(Protocol):
    def search(self, query: str, brief: CampaignBrief, limit: int = 8) -> list[CreatorCandidate]: ...


EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
TG_LINK_RE = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z0-9_]{4,32})", re.IGNORECASE)
TG_HANDLE_NEAR_HINT_RE = re.compile(
    r"(?:tg|тг|telegram|телеграм|реклам\w*|сотрудничеств\w*|ads|pr|manager|менеджер|по вопросам)[^@\n]{0,28}@([A-Za-z0-9_]{4,32})",
    re.IGNORECASE,
)


def extract_contacts(text: str) -> tuple[str, str]:
    """Extract Telegram contact (@handle or t.me/...) and business email from channel bio text."""
    if not text:
        return "", ""
    email = ""
    for m in EMAIL_RE.findall(text):
        lower = m.lower()
        if not any(bad in lower for bad in ("example.com", "youtube.com", "google.com", "sentry.io", "wixpress")):
            email = m
            break

    tg = ""
    m_hint = TG_HANDLE_NEAR_HINT_RE.search(text)
    if m_hint:
        tg = f"@{m_hint.group(1)}"
    else:
        for m in TG_LINK_RE.findall(text):
            if m.lower() not in {"share", "addstickers", "joinchat", "proxy", "socks"}:
                tg = f"@{m}"
                break
    return tg, email


class LiveYouTubeSource:
    """Zero-API-key public YouTube discovery via search HTML + channel page metadata + RSS feed.

    Extracts:
    - Real subscriber count (from YouTube channel page JSON metadata)
    - Real @handle (from canonical vanity URL)
    - Channel bio description + auto-extracted Telegram & email business contacts
    - Recent videos/Shorts views, likes, and publish dates (from official XML RSS feed)
    """

    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )

    def __init__(self, timeout_sec: int = 12) -> None:
        self.timeout_sec = timeout_sec

    def _fetch_text(self, url: str) -> str:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": self.USER_AGENT,
                "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            return resp.read().decode("utf-8", errors="replace")

    @staticmethod
    def parse_human_count(text: str) -> int:
        """Parse subscriber strings like '45.2K subscribers', '128 тыс. подписчиков', '1,2M'."""
        if not text:
            return 0
        cleaned = text.strip().replace("\xa0", " ").replace(",", ".")
        m = re.search(r"([\d.]+)\s*(тыс|млн|млрд|[KMB])?", cleaned, re.IGNORECASE)
        if not m:
            return 0
        num = float(m.group(1))
        unit = (m.group(2) or "").lower()
        mult = {
            "k": 1_000,
            "тыс": 1_000,
            "m": 1_000_000,
            "млн": 1_000_000,
            "b": 1_000_000_000,
            "млрд": 1_000_000_000,
        }.get(unit, 1)
        return int(round(num * mult))

    def _fetch_channel_profile(self, channel_id: str) -> dict[str, object]:
        """Fetch channel page HTML to extract real subscribers, real @handle, and bio contacts."""
        url = f"https://www.youtube.com/channel/{channel_id}/about"
        try:
            html = self._fetch_text(url)
        except urllib.error.URLError:
            return {}

        info: dict[str, object] = {}

        # Real @handle from vanityChannelUrl or canonical URL
        m_handle = re.search(r'"vanityChannelUrl":"https?://www\.youtube\.com/(@[^"]+)"', html)
        if not m_handle:
            m_handle = re.search(r'youtube\.com/(@[A-Za-z0-9_.-]{3,35})', html)
        if m_handle:
            info["handle"] = m_handle.group(1)

        # Real subscriber count from subscriberCountText or metadataParts
        sub_patterns = [
            r'"subscriberCountText":\{"(?:accessibility":\{[^}]+\},"|)simpleText":"([^"]+)"',
            r'"content":"([\d.,]+\s*(?:K|M|B|тыс\.?|млн\.?)\s*(?:subscribers|подписчик[^"]*))"',
            r'([\d.,]+\s*(?:K|M|B|тыс\.?|млн\.?)\s*(?:subscribers|подписчик\w*))',
        ]
        for pat in sub_patterns:
            m_sub = re.search(pat, html, re.IGNORECASE)
            if m_sub:
                parsed = self.parse_human_count(m_sub.group(1))
                if parsed > 0:
                    info["subscribers"] = parsed
                    break

        # Channel description for contact extraction
        m_desc = re.search(r'"description":"((?:\\.|[^"\\]){0,2000})"', html)
        if m_desc:
            raw_desc = (
                m_desc.group(1)
                .replace("\\n", "\n")
                .replace('\\"', '"')
                .replace("\\/", "/")
            )
            info["description"] = raw_desc[:400]
            tg, email = extract_contacts(raw_desc)
            info["contact_tg"] = tg
            info["contact_email"] = email

        return info

    def _fetch_channel_rss(self, channel_id: str) -> tuple[str, list[VideoSample]]:
        feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
        xml_text = self._fetch_text(feed_url)
        root = ET.fromstring(xml_text)
        ns = {
            "atom": "http://www.w3.org/2005/Atom",
            "yt": "http://www.youtube.com/xml/schemas/2015",
            "media": "http://search.yahoo.com/mrss/",
        }
        title_el = root.find("atom:title", ns)
        channel_name = title_el.text.strip() if title_el is not None and title_el.text else channel_id

        samples: list[VideoSample] = []
        now = datetime.now(timezone.utc)
        for entry in root.findall("atom:entry", ns)[:8]:
            vid_el = entry.find("yt:videoId", ns)
            vtitle_el = entry.find("atom:title", ns)
            pub_el = entry.find("atom:published", ns)
            stats_el = entry.find(".//media:statistics", ns)
            rating_el = entry.find(".//media:starRating", ns)

            vid = vid_el.text if vid_el is not None and vid_el.text else "unknown"
            vtitle = vtitle_el.text if vtitle_el is not None and vtitle_el.text else ""
            views = int(stats_el.attrib.get("views", "0")) if stats_el is not None else 0
            likes = int(rating_el.attrib.get("count", "0")) if rating_el is not None else 0
            days_ago = 7
            if pub_el is not None and pub_el.text:
                try:
                    dt = datetime.fromisoformat(pub_el.text.replace("Z", "+00:00"))
                    days_ago = max(0, (now - dt).days)
                except ValueError:
                    pass
            samples.append(
                VideoSample(
                    video_id=vid,
                    title=vtitle,
                    views=views,
                    likes=likes,
                    comments=max(1, likes // 25) if likes > 0 else 0,
                    days_ago=days_ago,
                )
            )
        return channel_name, samples

    def search(self, query: str, brief: CampaignBrief, limit: int = 8) -> list[CreatorCandidate]:
        q = urllib.parse.quote_plus(query)
        url = f"https://www.youtube.com/results?search_query={q}"
        try:
            html = self._fetch_text(url)
        except urllib.error.URLError:
            return []

        channel_ids = list(dict.fromkeys(re.findall(r'"browseId":"(UC[0-9A-Za-z_-]{22})"', html)))
        results: list[CreatorCandidate] = []
        for cid in channel_ids[:limit]:
            try:
                name, videos = self._fetch_channel_rss(cid)
            except (urllib.error.URLError, ET.ParseError):
                continue
            if not videos:
                continue

            profile = self._fetch_channel_profile(cid)
            fallback_subs = max(1_000, int(sum(v.views for v in videos) / max(len(videos), 1) * 1.4))
            real_subs = int(profile.get("subscribers") or fallback_subs)
            handle = str(
                profile.get("handle")
                or f"@{re.sub(r'[^a-zA-Z0-9_]', '', name)[:24] or cid[:10]}"
            )
            geo = brief.target_geo[0] if brief.target_geo else "GLOBAL"
            tags = [t.lower() for t in re.findall(r"[A-Za-zА-Яа-я0-9]{3,}", query)]
            channel_url = (
                f"https://www.youtube.com/{handle}"
                if handle.startswith("@") and profile.get("handle")
                else f"https://www.youtube.com/channel/{cid}"
            )
            results.append(
                CreatorCandidate(
                    creator_id=f"yt:{cid}",
                    handle=handle,
                    name=name,
                    platform=brief.platform,
                    url=channel_url,
                    subscribers=real_subs,
                    language="RU" if geo in {"RU", "KZ", "UA"} else "EN",
                    geo_guess=geo,
                    niche_tags=tags,
                    recent_videos=videos,
                    contact_tg=str(profile.get("contact_tg", "")),
                    contact_email=str(profile.get("contact_email", "")),
                    description_snippet=str(profile.get("description", "")),
                    source_query=query,
                )
            )
        return results


class DemoCreatorSource:
    """Realistic offline YouTube creator pool with healthy channels, fraud traps, and geo/budget mismatches."""

    def __init__(self, custom_pool: list[CreatorCandidate] | None = None) -> None:
        self.pool = custom_pool if custom_pool is not None else self._default_pool()

    def search(self, query: str, brief: CampaignBrief, limit: int = 8) -> list[CreatorCandidate]:
        q_tokens = {t.lower() for t in re.findall(r"[A-Za-zА-Яа-я0-9]+", query) if len(t) > 2}
        scored_matches: list[tuple[int, CreatorCandidate]] = []
        for c in self.pool:
            haystack = " ".join(
                c.niche_tags + [c.name, c.handle, c.geo_guess] + [v.title for v in c.recent_videos]
            ).lower()
            hits = sum(1 for tok in q_tokens if tok in haystack)
            if hits > 0:
                scored_matches.append((hits, c))
        scored_matches.sort(key=lambda x: x[0], reverse=True)
        out: list[CreatorCandidate] = []
        for _, cand in scored_matches[:limit]:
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
                creator_id="yt:UC_healthy_01",
                handle="@pixel_clutch",
                name="Pixel Clutch Shorts",
                platform="youtube_shorts",
                url="https://youtube.com/@pixel_clutch",
                subscribers=42_000,
                language="RU",
                geo_guess="RU",
                niche_tags=["gaming", "гейминг", "shorts", "cs2", "gameplay"],
                quoted_price_usd=210.0,
                contact_tg="@pixel_ads",
                contact_email="ads@pixelclutch.gg",
                recent_videos=[
                    VideoSample("v1", "CS2 clutch 1v4 gaming shorts", 34_000, 1_900, 145, 2),
                    VideoSample("v2", "Топ 3 фишки в CS2 гейминг", 29_500, 1_650, 112, 5),
                    VideoSample("v3", "Новый патч гейминг обзор", 31_000, 1_820, 130, 9),
                    VideoSample("v4", "Почему проигрываешь катки", 27_000, 1_400, 98, 12),
                ],
            ),
            CreatorCandidate(
                creator_id="yt:UC_healthy_02",
                handle="@indie_radar",
                name="Indie Radar",
                platform="youtube_shorts",
                url="https://youtube.com/@indie_radar",
                subscribers=28_500,
                language="RU",
                geo_guess="KZ",
                niche_tags=["gaming", "гейминг", "gamedev", "indie", "обзор", "shorts"],
                quoted_price_usd=150.0,
                contact_tg="@indie_radar_pr",
                recent_videos=[
                    VideoSample("v5", "3 инди игры за минуту обзор", 24_000, 1_550, 110, 1),
                    VideoSample("v6", "Эта игра взорвала Steam гейминг", 22_000, 1_300, 95, 4),
                    VideoSample("v7", "Хоррор за 5 минут обзор", 26_500, 1_700, 140, 8),
                    VideoSample("v8", "Во что поиграть на выходных", 21_000, 1_250, 82, 11),
                ],
            ),
            CreatorCandidate(
                creator_id="yt:UC_healthy_03",
                handle="@fps_lab_ru",
                name="FPS Lab",
                platform="youtube_shorts",
                url="https://youtube.com/@fps_lab_ru",
                subscribers=64_000,
                language="RU",
                geo_guess="RU",
                niche_tags=["gaming", "гейминг", "tech", "pc", "gameplay", "trends"],
                quoted_price_usd=340.0,
                contact_tg="@fpslab_mgr",
                contact_email="collab@fpslab.ru",
                recent_videos=[
                    VideoSample("v9", "Тест RTX в GTA gameplay", 52_000, 2_800, 220, 3),
                    VideoSample("v10", "Настройки FPS для слабых ПК", 46_000, 2_400, 185, 6),
                    VideoSample("v11", "Разбор новой видеокарты trends", 49_000, 2_550, 210, 10),
                    VideoSample("v12", "Гейминг сборка до 80к", 44_000, 2_200, 175, 14),
                ],
            ),
            CreatorCandidate(
                creator_id="yt:UC_healthy_04",
                handle="@loot_breakdown",
                name="Loot Breakdown",
                platform="youtube_shorts",
                url="https://youtube.com/@loot_breakdown",
                subscribers=19_200,
                language="RU",
                geo_guess="UA",
                niche_tags=["gaming", "гейминг", "igaming", "tips", "micro", "creator", "community"],
                quoted_price_usd=110.0,
                contact_tg="@loot_creator",
                recent_videos=[
                    VideoSample("v13", "Математика дропа и шансов tips", 18_000, 1_100, 88, 2),
                    VideoSample("v14", "Как устроена экономика в играх", 16_500, 960, 74, 6),
                    VideoSample("v15", "Гейминг механики удержания", 19_500, 1_240, 102, 9),
                    VideoSample("v16", "Разбор ивентов и бонусов", 17_200, 990, 81, 13),
                ],
            ),
            CreatorCandidate(
                creator_id="yt:UC_healthy_05",
                handle="@quick_quest",
                name="Quick Quest",
                platform="youtube_shorts",
                url="https://youtube.com/@quick_quest",
                subscribers=51_000,
                language="RU",
                geo_guess="RU",
                niche_tags=["gaming", "гейминг", "challenge", "gameplay", "shorts"],
                quoted_price_usd=260.0,
                contact_tg="@quickquest_tg",
                recent_videos=[
                    VideoSample("v17", "Пройти босса без урона challenge", 38_000, 2_300, 170, 2),
                    VideoSample("v18", "Секретная концовка гейминг", 35_000, 2_100, 150, 5),
                    VideoSample("v19", "Челлендж в Dota 2 gameplay", 41_000, 2_600, 195, 8),
                    VideoSample("v20", "Худшая сборка победила", 33_000, 1_950, 140, 12),
                ],
            ),
            CreatorCandidate(
                creator_id="yt:UC_fraud_deadsubs",
                handle="@mega_gamer_999",
                name="Mega Gamer 999",
                platform="youtube_shorts",
                url="https://youtube.com/@mega_gamer_999",
                subscribers=120_000,
                language="RU",
                geo_guess="RU",
                niche_tags=["gaming", "гейминг", "shorts", "обзор"],
                quoted_price_usd=300.0,
                recent_videos=[
                    VideoSample("f1", "Гейминг обзор нового шутера", 820, 12, 0, 3),
                    VideoSample("f2", "Стрим нарезка shorts", 610, 8, 1, 8),
                    VideoSample("f3", "Открытие кейсов гейминг", 740, 9, 0, 15),
                    VideoSample("f4", "Топ игр месяца", 590, 6, 0, 22),
                ],
            ),
            CreatorCandidate(
                creator_id="yt:UC_fraud_botviews",
                handle="@hyper_views_play",
                name="Hyper Views Play",
                platform="youtube_shorts",
                url="https://youtube.com/@hyper_views_play",
                subscribers=45_000,
                language="RU",
                geo_guess="RU",
                niche_tags=["gaming", "гейминг", "shorts", "gameplay"],
                quoted_price_usd=180.0,
                recent_videos=[
                    VideoSample("f5", "Гейминг хайлайт #1 shorts", 48_000, 95, 0, 1),
                    VideoSample("f6", "Гейминг хайлайт #2 shorts", 51_000, 110, 0, 4),
                    VideoSample("f7", "Гейминг хайлайт #3 gameplay", 44_000, 88, 0, 7),
                    VideoSample("f8", "Гейминг хайлайт #4", 49_500, 102, 0, 10),
                ],
            ),
            CreatorCandidate(
                creator_id="yt:UC_overpriced_01",
                handle="@vip_streamer_ru",
                name="VIP Streamer",
                platform="youtube_shorts",
                url="https://youtube.com/@vip_streamer_ru",
                subscribers=75_000,
                language="RU",
                geo_guess="RU",
                niche_tags=["gaming", "гейминг", "shorts", "обзор"],
                quoted_price_usd=650.0,
                contact_tg="@vip_streamer_mgr",
                recent_videos=[
                    VideoSample("o1", "Гейминг новости недели обзор", 23_000, 1_300, 90, 2),
                    VideoSample("o2", "Стрим момент shorts", 21_500, 1_150, 82, 5),
                    VideoSample("o3", "Разбор патча гейминг", 24_000, 1_400, 105, 9),
                ],
            ),
            CreatorCandidate(
                creator_id="yt:UC_wrong_geo_br",
                handle="@br_gaming_clips",
                name="BR Gaming Clips",
                platform="youtube_shorts",
                url="https://youtube.com/@br_gaming_clips",
                subscribers=39_000,
                language="PT",
                geo_guess="BR",
                niche_tags=["gaming", "shorts", "gameplay"],
                quoted_price_usd=140.0,
                recent_videos=[
                    VideoSample("g1", "Gaming shorts highlight BR", 31_000, 2_000, 120, 2),
                    VideoSample("g2", "Best gameplay clip", 28_000, 1_800, 98, 5),
                    VideoSample("g3", "New patch gaming", 33_000, 2_100, 140, 8),
                ],
            ),
            CreatorCandidate(
                creator_id="yt:UC_crypto_en_01",
                handle="@alpha_chain_daily",
                name="Alpha Chain Daily",
                platform="youtube_shorts",
                url="https://youtube.com/@alpha_chain_daily",
                subscribers=36_000,
                language="EN",
                geo_guess="US",
                niche_tags=["crypto", "wallet", "defi", "shorts", "trends", "tips"],
                quoted_price_usd=240.0,
                contact_tg="@alphachain_bd",
                recent_videos=[
                    VideoSample("c1", "Crypto wallet security tips", 26_000, 1_400, 115, 2),
                    VideoSample("c2", "DeFi yield breakdown shorts", 24_500, 1_250, 98, 5),
                    VideoSample("c3", "Telegram wallet airdrop trends", 29_000, 1_600, 130, 8),
                ],
            ),
            CreatorCandidate(
                creator_id="yt:UC_crypto_en_02",
                handle="@onchain_pulse",
                name="OnChain Pulse",
                platform="youtube_shorts",
                url="https://youtube.com/@onchain_pulse",
                subscribers=22_000,
                language="EN",
                geo_guess="UK",
                niche_tags=["crypto", "ton", "telegram", "wallet", "shorts", "community"],
                quoted_price_usd=175.0,
                contact_tg="@onchain_ads",
                recent_videos=[
                    VideoSample("c4", "TON ecosystem crypto shorts", 19_000, 1_100, 84, 1),
                    VideoSample("c5", "Best crypto wallets 2026", 21_000, 1_300, 96, 4),
                    VideoSample("c6", "DeFi alpha community recap", 18_500, 1_050, 79, 8),
                ],
            ),
            CreatorCandidate(
                creator_id="yt:UC_crypto_fraud",
                handle="@moon_1000x_bots",
                name="Moon 1000x Crypto",
                platform="youtube_shorts",
                url="https://youtube.com/@moon_1000x_bots",
                subscribers=95_000,
                language="EN",
                geo_guess="US",
                niche_tags=["crypto", "wallet", "shorts", "trends"],
                quoted_price_usd=200.0,
                recent_videos=[
                    VideoSample("cf1", "1000x crypto gem alert", 62_000, 120, 0, 2),
                    VideoSample("cf2", "Buy this crypto coin now", 58_000, 95, 0, 5),
                    VideoSample("cf3", "Crypto wallet giveaway", 55_000, 80, 0, 9),
                ],
            ),
        ]
