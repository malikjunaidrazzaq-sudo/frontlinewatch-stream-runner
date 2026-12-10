"""
FrontlineWatch configuration — paths, non-secret defaults, and secret references via env only.

Secrets MUST be supplied via environment variables or a `.env` file (never commit `.env`).
There are intentionally NO hardcoded secret fallbacks.
"""

from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

_ROOT = Path(__file__).resolve().parent
BASE_DIR = str(_ROOT)
REPO_ROOT = _ROOT

# ─── Secrets (env only — empty string means unset) ──────────────────────────


def _env(name: str, default: str = "") -> str:
    raw = os.environ.get(name, default)
    if not isinstance(raw, str):
        return default
    # Strip whitespace and optional wrapping quotes from .env lines.
    v = raw.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        v = v[1:-1].strip()
    return v


# ─── Optional per-job workspace (cloud / parallel workers) ───────────────────
# When set *before* first import of this module, output + Remotion `public/` live under
# this directory so concurrent workers never share `remotion/public/`.
_JOB_WS_RAW = _env("FRONTLINE_JOB_WORKSPACE").strip()
JOB_WORKSPACE_ROOT: Path | None = Path(_JOB_WS_RAW).resolve() if _JOB_WS_RAW else None


# ─── LLM providers (DeepSeek primary, Gemini safety-net) ────────────────────
# Set at least one of:
#   DEEPSEEK_API_KEY — primary script LLM (deepseek-chat / V3, OpenAI-compatible)
#   GEMINI_API_KEY   — Google AI Studio key, used as fallback
DEEPSEEK_API_KEY = _env("DEEPSEEK_API_KEY")
# `deepseek-chat` is V3 (general purpose). `deepseek-reasoner` is R1 (much slower,
# only worth it for hard reasoning — not needed for news scripts).
DEEPSEEK_MODEL = _env("DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_BASE_URL = _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
# Claude vision (Visual Guard / Visual Expert) — Anthropic Messages API.
ANTHROPIC_API_KEY = _env("ANTHROPIC_API_KEY")
CLAUDE_VISION_MODEL = _env("CLAUDE_VISION_MODEL", "claude-sonnet-4-6")
CLAUDE_VISION_MAX_CONCURRENT = int(_env("CLAUDE_VISION_MAX_CONCURRENT", "1"))
# Upscale tiny press thumbs before Claude vision (API struggles below ~200px edges).
CLAUDE_VISION_MIN_SIDE = int(_env("CLAUDE_VISION_MIN_SIDE", "400"))
CLAUDE_VISION_MAX_SIDE = int(_env("CLAUDE_VISION_MAX_SIDE", "1024"))
CLAUDE_VISION_ENABLED = _env("CLAUDE_VISION_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ANTHROPIC_BASE_URL = _env("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
ANTHROPIC_API_VERSION = _env("ANTHROPIC_API_VERSION", "2023-06-01")

GEMINI_API_KEY = _env("GEMINI_API_KEY")
GEMINI_MODEL = _env("GEMINI_MODEL", "gemini-2.5-flash")
FAL_KEY: str = os.getenv("FAL_KEY", "").strip()

SERPER_API_KEY = _env("SERPER_API_KEY")
# Set SERPER_ENABLED=1 when Serper credits are active. Code stays in place; off = DuckDuckGo fallback.
SERPER_ENABLED = _env("SERPER_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Local Serper clone (serper/server.py) — free image/search fallback when serper.dev credits run out.
SERPER_LOCAL_URL = _env("SERPER_LOCAL_URL", "http://127.0.0.1:5000").strip().rstrip("/")
SERPER_USE_LOCAL = _env("SERPER_USE_LOCAL", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SERPER_LOCAL_FALLBACK = _env("SERPER_LOCAL_FALLBACK", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
GNEWS_API_KEY = _env("GNEWS_API_KEY")

ELEVENLABS_API_KEY = _env("ELEVENLABS_API_KEY")
OPENAI_API_KEY = _env("OPENAI_API_KEY")
# OpenAI Responses API + web_search — finds press-photo URLs per story (before DDG/Serper).
OPENAI_VISUAL_PLANNER_ENABLED = _env("OPENAI_VISUAL_PLANNER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
OPENAI_VISUAL_PLANNER_MODEL = _env("OPENAI_VISUAL_PLANNER_MODEL", "gpt-4o-mini")
OPENAI_VISUAL_PLANNER_TIMEOUT = int(_env("OPENAI_VISUAL_PLANNER_TIMEOUT", "120"))
# Image relevance vision (Visual Expert / Visual Guard) — ranks downloaded photo candidates.
# openai = GPT-4o-mini (recommended — same OPENAI_API_KEY as visual planner)
# claude = Anthropic Sonnet (separate API credits)
# qwen = Alibaba DashScope Qwen-VL (needs QWEN_API_KEY or DASHSCOPE_API_KEY)
# auto = first available: openai → claude → qwen
VISION_PROVIDER = _env("VISION_PROVIDER", "openai").strip().lower()
VISION_MAX_CONCURRENT = int(_env("VISION_MAX_CONCURRENT", _env("CLAUDE_VISION_MAX_CONCURRENT", "1")))
OPENAI_VISION_MODEL = _env("OPENAI_VISION_MODEL", "gpt-4o-mini")
OPENAI_VISION_ENABLED = _env("OPENAI_VISION_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
QWEN_API_KEY = _env("QWEN_API_KEY") or _env("DASHSCOPE_API_KEY")
QWEN_VISION_MODEL = _env("QWEN_VISION_MODEL", "qwen-vl-plus")
QWEN_BASE_URL = _env("QWEN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
QWEN_VISION_ENABLED = _env("QWEN_VISION_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

AZURE_SPEECH_KEY = _env("AZURE_SPEECH_KEY")
AZURE_SPEECH_REGION = _env("AZURE_SPEECH_REGION")

PEXELS_API_KEY = _env("PEXELS_API_KEY")

YOUTUBE_CLIENT_ID = _env("YOUTUBE_CLIENT_ID")
YOUTUBE_CLIENT_SECRET = _env("YOUTUBE_CLIENT_SECRET")
YOUTUBE_TOKEN_B64 = _env("YOUTUBE_TOKEN_B64")
DRIVE_TOKEN_B64 = _env("DRIVE_TOKEN_B64")
YOUTUBE_CLIENT_SECRET_B64 = _env("YOUTUBE_CLIENT_SECRET_B64")
YOUTUBE_OAUTH_REDIRECT_URI = _env("YOUTUBE_OAUTH_REDIRECT_URI")

# Optional Render API credentials for syncing rotated OAuth tokens to Render env
RENDER_API_KEY = _env("RENDER_API_KEY")
RENDER_SERVICE_ID = _env("RENDER_SERVICE_ID")

# GitHub Actions cloud dispatch (optional — used by dashboard "Run in Cloud" button)
GITHUB_TOKEN = _env("GITHUB_TOKEN")
GITHUB_REPO = _env("GITHUB_REPO")
GITHUB_WORKFLOW_FILE = _env("GITHUB_WORKFLOW_FILE", "run_pipeline.yml")
GITHUB_REF = _env("GITHUB_REF", "main")

# Cloud Dashboard persistent login protection (unset = open on localhost)
DASHBOARD_PASSWORD = _env("DASHBOARD_PASSWORD")
DASHBOARD_SESSION_SECRET = _env("DASHBOARD_SESSION_SECRET")

# 5 TB Google Drive Vault + 24/7 Cloud Live Stream
GOOGLE_DRIVE_SERVICE_ACCOUNT_B64 = _env("GOOGLE_DRIVE_SERVICE_ACCOUNT_B64")
GOOGLE_DRIVE_FOLDER_ID = _env("GOOGLE_DRIVE_FOLDER_ID")
YOUTUBE_STREAM_KEY = _env("YOUTUBE_STREAM_KEY")

# Smart Hybrid Visual Mode: "hybrid" (75% 6s full-screen images + 25% 3.5s 108%-zoom B-roll) | "images_only"
VISUAL_MODE = _env("VISUAL_MODE", "hybrid").strip().lower()
BROLL_BURST_SECONDS = float(_env("BROLL_BURST_SECONDS", "3.5"))
HYBRID_IMAGE_CADENCE_SEC = float(_env("HYBRID_IMAGE_CADENCE_SEC", "6.0"))

PLAYHT_API_KEY = _env("PLAYHT_API_KEY")
PLAYHT_USER_ID = _env("PLAYHT_USER_ID")

RESEMBLE_API_KEY = _env("RESEMBLE_API_KEY")

TELEGRAM_BOT_TOKEN = _env("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = _env("TELEGRAM_CHAT_ID")
DISCORD_WEBHOOK_URL = _env("DISCORD_WEBHOOK_URL")

# ─── Paths ─────────────────────────────────────────────────────────────────
REMOTION_PROJECT_PATH = _ROOT / "remotion"

if JOB_WORKSPACE_ROOT is not None:
    OUTPUT_DIR = JOB_WORKSPACE_ROOT / "output"
    VIDEO_OUTPUT_DIR = OUTPUT_DIR / "videos"
    THUMBNAIL_OUTPUT_DIR = OUTPUT_DIR / "thumbnails"
    METADATA_OUTPUT_DIR = OUTPUT_DIR / "metadata"
    REMOTION_PUBLIC = JOB_WORKSPACE_ROOT / "public"
else:
    OUTPUT_DIR = _ROOT / "output"
    VIDEO_OUTPUT_DIR = OUTPUT_DIR / "videos"
    THUMBNAIL_OUTPUT_DIR = OUTPUT_DIR / "thumbnails"
    METADATA_OUTPUT_DIR = OUTPUT_DIR / "metadata"
    REMOTION_PUBLIC = REMOTION_PROJECT_PATH / "public"

SEGMENTS_DIR = REMOTION_PUBLIC / "segments"
AUDIO_PUBLIC_DIR = REMOTION_PUBLIC / "audio"
PROPS_JSON = REMOTION_PUBLIC / "props.json"
TEMPLATES_DIR = _ROOT / "templates"
NEWS_SOURCES_YAML = _ROOT / "news_sources.yaml"
DATA_DIR = _ROOT / "data"
QUEUE_DIR = DATA_DIR / "queue"
QUEUE_PENDING = QUEUE_DIR / "pending"
QUEUE_PROCESSING = QUEUE_DIR / "processing"
QUEUE_DONE = QUEUE_DIR / "done"
QUEUE_FAILED = QUEUE_DIR / "failed"
SEEN_HEADLINES_FILE = DATA_DIR / "seen_headlines.txt"

# D2 — persistent SQLite headline dedupe lookback window (days). Same
# headline within this window is rejected even across pipeline runs.
HEADLINE_DEDUPE_LOOKBACK_DAYS = int(os.environ.get("HEADLINE_DEDUPE_LOOKBACK_DAYS", "14"))
UPLOAD_LOG_FILE = METADATA_OUTPUT_DIR / "uploads.jsonl"
YOUTUBE_TOKEN_JSON = _ROOT / "token.json"
YOUTUBE_CLIENT_SECRET_JSON = _ROOT / "client_secret.json"
_yt_cred_env = _env("YOUTUBE_CREDENTIALS_JSON").strip()
if _yt_cred_env:
    YOUTUBE_CREDENTIALS_JSON = Path(_yt_cred_env).expanduser().resolve()
elif (_ROOT / "credentials.json").is_file():
    YOUTUBE_CREDENTIALS_JSON = _ROOT / "credentials.json"
elif YOUTUBE_CLIENT_SECRET_JSON.is_file():
    YOUTUBE_CREDENTIALS_JSON = YOUTUBE_CLIENT_SECRET_JSON
else:
    YOUTUBE_CREDENTIALS_JSON = _ROOT / "credentials.json"


def hydrate_youtube_credentials_from_env(*, force: bool = False) -> None:
    """Decode base64 YouTube OAuth secrets into local JSON files if missing on disk.

    Enables stateless cloud runners (GitHub Actions / containers) without committing
    secret files to git. Never overwrites existing files on disk unless ``force=True``
    and never raises.
    """
    import base64

    def _decode_write(b64_val: str, target: Path) -> bool:
        if not b64_val or (target.is_file() and not force):
            return False
        try:
            raw = base64.b64decode(b64_val.strip())
            if not raw:
                return False
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_target = target.with_name(f".{target.name}.{os.getpid()}.tmp")
            tmp_target.write_bytes(raw)
            try:
                os.chmod(tmp_target, 0o600)
            except OSError:
                pass
            os.replace(tmp_target, target)
            return True
        except Exception:  # noqa: BLE001
            return False

    tok_b64 = os.getenv("YOUTUBE_TOKEN_B64", "").strip() or YOUTUBE_TOKEN_B64
    sec_b64 = os.getenv("YOUTUBE_CLIENT_SECRET_B64", "").strip() or YOUTUBE_CLIENT_SECRET_B64
    _decode_write(tok_b64, YOUTUBE_TOKEN_JSON)
    if sec_b64:
        _decode_write(sec_b64, YOUTUBE_CLIENT_SECRET_JSON)
        _decode_write(sec_b64, YOUTUBE_CREDENTIALS_JSON)


hydrate_youtube_credentials_from_env()

OUTPUT_VIDEOS = VIDEO_OUTPUT_DIR
OUTPUT_THUMBNAILS = THUMBNAIL_OUTPUT_DIR
OUTPUT_METADATA = METADATA_OUTPUT_DIR

# ─── Video ─────────────────────────────────────────────────────────────────
FPS = 30
WIDTH = 1920
HEIGHT = 1080
RESOLUTION = (WIDTH, HEIGHT)

# Clean hard cuts between segments (no colored flash / wipe overlays).
CLEAN_SEGMENT_CUTS = _env("CLEAN_SEGMENT_CUTS", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

# YouTube thumbnail JPEG output (1280×720).
THUMBNAIL_JPEG_QUALITY = int(_env("THUMBNAIL_JPEG_QUALITY", "96"))

# ─── Intelligent thumbnail system (v2) ─────────────────────────────────────
# Single compositor driven by an LLM-emitted brief; replaces TOI/cinematic/
# legacy stacks. Curated theme-tagged backgrounds, no AI image-gen.
THUMBNAIL_BACKGROUND_PACK_DIR = _env(
    "THUMBNAIL_BACKGROUND_PACK_DIR",
    str(REPO_ROOT / "assets" / "backgrounds"),
)
THUMBNAIL_USE_WIKIPEDIA_FALLBACK = _env(
    "THUMBNAIL_USE_WIKIPEDIA_FALLBACK", "1"
).strip().lower() in ("1", "true", "yes", "on")
THUMBNAIL_DEFAULT_THEME = _env("THUMBNAIL_DEFAULT_THEME", "conflict").strip().lower()
THUMBNAIL_BRAND_BADGE_TEXT = _env("THUMBNAIL_BRAND_BADGE_TEXT", "FRONTLINE WATCH")

# ─── Brand palette — premium black / neon red / gold (matches Remotion theme.ts) ─
FIRE_RED = _env("BRAND_FIRE_RED", "#E50914")
PRIMARY_RED = _env("BRAND_PRIMARY_RED", FIRE_RED)
BASE_BLACK = _env("BRAND_BASE_BLACK", "#0B0B0B")
ACCENT_GOLD_HEX = _env("BRAND_GOLD", "#FFD000")
BORDER_RED_HEX = _env("BRAND_BORDER_RED", "#C40000")
FIRE_ORANGE = _env("BRAND_FIRE_ORANGE", "#FF4500")
CORE_YELLOW = _env("BRAND_CORE_YELLOW", "#FFC107")
CRISIS_RED = _env("BRAND_CRISIS_RED", "#DC2626")

PRIMARY_BG = PRIMARY_RED
BG_CANVAS = BASE_BLACK
ACCENT_RED = BORDER_RED_HEX
ACCENT = PRIMARY_RED
GOLD = ACCENT_GOLD_HEX
WHITE = "#FFFFFF"
LIGHT_GRAY = "#C0C0C0"

# RGB tuples for Pillow / thumbnails
BRAND_RGB = {
    "primary_bg": (229, 9, 20),
    "fire_red": (229, 9, 20),
    "base_black": (11, 11, 11),
    "accent": (185, 28, 28),
    "gold": (255, 215, 0),
    "fire_orange": (255, 69, 0),
    "core_yellow": (255, 193, 7),
    "crisis_red": (220, 38, 38),
    "white": (255, 255, 255),
    "light_gray": (192, 192, 192),
}

# ─── Audio / TTS (gTTS default; OpenAI and ElevenLabs optional) ────────────
TTS_PROVIDER = _env("TTS_PROVIDER", "gtts").strip().lower()
TTS_PROVIDER_DEFAULT = TTS_PROVIDER
GTTS_LANG = _env("GTTS_LANG", "en")
GTTS_TLD = _env("GTTS_TLD", "com")
# Cache successful MP3s by content hash — speeds retries and test-all-templates.
TTS_CACHE_ENABLED = _env("TTS_CACHE_ENABLED", "1").strip().lower() not in (
    "0",
    "false",
    "no",
)
TTS_CACHE_DIR = DATA_DIR / "tts_cache"

ELEVENLABS_VOICE_ID = _env("ELEVENLABS_VOICE_ID")
ELEVENLABS_MODEL_ID = _env("ELEVENLABS_MODEL_ID", "eleven_turbo_v2_5")

OPENAI_TTS_MODEL = _env("OPENAI_TTS_MODEL", "gpt-4o-mini-tts")
OPENAI_TTS_VOICE = _env("OPENAI_TTS_VOICE", "alloy")

AZURE_TTS_VOICE = _env("AZURE_TTS_VOICE")
GOOGLE_TTS_VOICE = _env("GOOGLE_TTS_VOICE")

# ─── Background music (root folder: music/<mood>/ tracks) ─────────────────
_m_dir = _env("MUSIC_DIR", "music").strip()
MUSIC_DIR = str(Path(_m_dir).resolve() if os.path.isabs(_m_dir) else (_ROOT / _m_dir).resolve())
MUSIC_VOLUME = float(_env("MUSIC_VOLUME", "0.22"))
MUSIC_FADE_IN = float(_env("MUSIC_FADE_IN", "2.0"))
MUSIC_FADE_OUT = float(_env("MUSIC_FADE_OUT", "3.0"))

# ─── Image validation ───────────────────────────────────────────────────────
MIN_IMAGE_WIDTH = 640
MIN_IMAGE_HEIGHT = 360
VISUAL_FETCH_MIN_WIDTH = int(_env("VISUAL_FETCH_MIN_WIDTH", "1280"))
VISUAL_FETCH_MIN_HEIGHT = int(_env("VISUAL_FETCH_MIN_HEIGHT", "720"))
MIN_IMAGE_SIZE_KB = 40
MAX_IMAGE_AGE_DAYS = 7

# ─── Visual safety ─────────────────────────────────────────────────────────
VISUAL_SAFETY_ENABLED = _env("VISUAL_SAFETY_ENABLED", "1") not in ("0", "false", "False")
VISUAL_SAFETY_MIN_AREA_RATIO = float(_env("VISUAL_SAFETY_MIN_AREA_RATIO", "0.002"))
# We blur ONLY news-channel corner watermarks (CNN / Reuters / AP / BBC bugs).
# Legitimate text content (protest signs, building names, banners, license
# plates, captions in source photos) is left untouched — blurring them looks
# amateur and hides newsworthy information.
VISUAL_SAFETY_BLUR_CORNER_LOGOS = _env(
    "VISUAL_SAFETY_BLUR_CORNER_LOGOS", "1"
) not in ("0", "false", "False")
VISUAL_SAFETY_BLUR_TEXT = _env(
    "VISUAL_SAFETY_BLUR_TEXT", "0"
) not in ("0", "false", "False")
# Pre-render candidate-image rejection threshold (DIFFERENT from blur — this
# rejects screenshot/infographic/meme images entirely). 0.0 disables.
VISUAL_TEXT_REJECT_RATIO = float(_env("VISUAL_TEXT_REJECT_RATIO", "0.18"))

# Hard floor: require every accepted segment image's caption to mention at
# least one story anchor (country, leader, location). Defends against the
# "LLM-hint relaxed path" letting through generic Middle East images for
# a Pakistan→Iran story (Trump-effigy regression, 2026-05-20). Set
# ``VISUAL_REQUIRE_STORY_ANCHOR=0`` to disable for celebrity / domestic
# stories where story entities are empty by design.
VISUAL_REQUIRE_STORY_ANCHOR = _env("VISUAL_REQUIRE_STORY_ANCHOR", "1") not in {"0", "false", "False"}

# ─── Template registry (style differs; colors unified at render layer) ─────
TEMPLATES: dict = {
    "breaking_news": {
        "duration_range": (85, 110),
        "segments_range": (5, 7),
        "style": "urgent_fast",
        "color": PRIMARY_RED,
        "motion_profile": "high_energy",
        "tts_provider": "elevenlabs",
    },
    "explainer": {
        "duration_range": (300, 420),
        "segments_range": (6, 10),
        "style": "educational_cinematic",
        "color": PRIMARY_RED,
        "motion_profile": "high_energy",
        "tts_provider": "elevenlabs",
    },
    "deep_dive": {
        "duration_range": (480, 720),
        "segments_range": (8, 15),
        "style": "dark_investigative",
        "color": PRIMARY_RED,
        "motion_profile": "high_energy",
        "tts_provider": "elevenlabs",
    },
    "daily_roundup": {
        "duration_range": (360, 480),
        "segments_range": (10, 14),
        "style": "newsroom_fast",
        "color": PRIMARY_RED,
        "motion_profile": "high_energy",
    },
}

# Legacy alias — morning_brief merged into daily_roundup (2026).
TEMPLATES["morning_brief"] = TEMPLATES["daily_roundup"]

# User-facing Studio labels (internal keys unchanged for backward compat).
TEMPLATE_DISPLAY_NAMES: dict[str, str] = {
    "breaking_news": "NEWS BRIEF",
    "explainer": "EXPLAINER",
    "deep_dive": "DEEP DIVE",
    "daily_roundup": "DAILY ROUNDUP",
    "morning_brief": "DAILY ROUNDUP",
}


def normalize_template_type(template_type: str | None) -> str:
    """Map legacy keys to canonical template ids."""
    key = (template_type or "breaking_news").strip().lower()
    if key == "morning_brief":
        return "daily_roundup"
    if key in TEMPLATES:
        return key
    return "breaking_news"


def template_display_name(template_type: str | None) -> str:
    key = normalize_template_type(template_type)
    return TEMPLATE_DISPLAY_NAMES.get(key, key.replace("_", " ").upper())


def resolve_tts_provider(template_type: str | None = None) -> str:
    """Primary TTS provider — template override, else ``TTS_PROVIDER`` env default."""
    tpl = normalize_template_type(template_type)
    override = (TEMPLATES.get(tpl) or {}).get("tts_provider")
    if isinstance(override, str) and override.strip():
        return override.strip().lower()
    return (TTS_PROVIDER or "gtts").strip().lower()


# ─── Per-template image fetch policy ────────────────────────────────────────
# Shared strict baseline for every template; per-template entries only override
# what genuinely differs (article pool depth, morning-brief title overlap, etc.).
STRICT_IMAGE_POLICY_BASE: dict[str, object] = {
    "max_queries_per_segment": 3,
    "max_candidates_per_query": 10,
    "article_pool_max_segment_index": 2,
    "article_pool_story_wide_fallback": True,
    "require_visual_query": True,
    "visual_query_must_overlap_story_title": False,
    "reject_abstract_visual_query": True,
    "allow_relaxed_pass": False,
    "allow_reuse_prior_segment": True,
    "reuse_requires_entity_overlap": True,
    "allow_backfill_reuse": False,
    "skip_search_without_visual_query": True,
    "hybrid_default_route": "scene_first",
}

TEMPLATE_IMAGE_POLICY: dict[str, dict[str, object]] = {
    "breaking_news": {
        **STRICT_IMAGE_POLICY_BASE,
        # Breaking should be query-driven (not story-wide article photo reuse).
        "article_pool_max_segment_index": 2,
        "article_pool_story_wide_fallback": False,
    },
    "explainer": {
        **STRICT_IMAGE_POLICY_BASE,
        "article_pool_story_wide_fallback": False,
    },
    "deep_dive": {
        **STRICT_IMAGE_POLICY_BASE,
        "article_pool_max_segment_index": 1,
        "article_pool_story_wide_fallback": False,
    },
    "daily_roundup": {
        **STRICT_IMAGE_POLICY_BASE,
        "article_pool_max_segment_index": 1,
        "article_pool_story_wide_fallback": False,
        "allow_reuse_prior_segment": False,
        "hybrid_default_route": "scene_first",
    },
}
TEMPLATE_IMAGE_POLICY["morning_brief"] = TEMPLATE_IMAGE_POLICY["daily_roundup"]

# ─── YouTube ───────────────────────────────────────────────────────────────
YOUTUBE_CATEGORY_ID = "25"
YOUTUBE_PRIVACY_STATUS = _env("YOUTUBE_PRIVACY_STATUS", "public")
YOUTUBE_TAGS = [
    "news",
    "breaking news",
    "world news",
    "geopolitics",
    "frontlinewatch",
    "news analysis",
    "current affairs",
]

# ─── SEO / trends ───────────────────────────────────────────────────────────
# When ``SEO_ENABLED`` is true (default), the upload step calls
# core.seo.build_youtube_metadata() to rewrite the LLM title/description
# /tags with trends-aware versions before pushing to YouTube. Trends
# fetching is fully optional — without these keys the SEO builder still
# runs, just without the YouTube/Google Trends signal.
SEO_ENABLED = _env("SEO_ENABLED", "true").lower() not in ("0", "false", "no")
# Mine top relevant YouTube videos for the same topic and mirror their tags/title patterns.
SEO_COMPETITOR_ENABLED = _env("SEO_COMPETITOR_ENABLED", "true").lower() not in (
    "0",
    "false",
    "no",
)
SEO_COMPETITOR_MAX_VIDEOS = int(_env("SEO_COMPETITOR_MAX_VIDEOS", "10"))
# DeepSeek synthesis pass for title/description/tags (uses competitor signals when available).
SEO_DEEPSEEK_ENABLED = _env("SEO_DEEPSEEK_ENABLED", "true").lower() not in (
    "0",
    "false",
    "no",
)
YOUTUBE_DATA_API_KEY = _env("YOUTUBE_DATA_API_KEY")
# Your channel — used for channel analysis + growth sync (public id or @handle).
YOUTUBE_CHANNEL_ID = _env("YOUTUBE_CHANNEL_ID", "UCX8zSO6dQXuUOvSmLi6i1CA")
YOUTUBE_CHANNEL_HANDLE = _env("YOUTUBE_CHANNEL_HANDLE", "FRONTLINEWATCHOFFICIAL")
TRENDS_REGION = _env("TRENDS_REGION", "US")
TRENDS_CACHE_TTL_HOURS = float(_env("TRENDS_CACHE_TTL_HOURS", "4"))
CACHE_DIR = _ROOT / "data" / "cache"

# ─── Daily Roundup (multi-story digest video) ───────────────────────────────
DAILY_ROUNDUP_ENABLED = _env("DAILY_ROUNDUP_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
DAILY_ROUNDUP_STORY_COUNT = int(_env("DAILY_ROUNDUP_STORY_COUNT", "5"))
# Default publish hour (PKT) when scheduling roundups from the studio.
DAILY_ROUNDUP_PUBLISH_HOUR = int(_env("DAILY_ROUNDUP_PUBLISH_HOUR", "20"))
DAILY_ROUNDUP_PUBLISH_MINUTE = int(_env("DAILY_ROUNDUP_PUBLISH_MINUTE", "30"))

# ─── Scheduler ───────────────────────────────────────────────────────────────
MAX_VIDEOS_PER_DAY = int(_env("MAX_VIDEOS_PER_DAY", "1"))
AUTOPILOT_INTERVAL_HOURS = float(_env("AUTOPILOT_INTERVAL_HOURS", "4"))
UPLOAD_SCHEDULE_HOURS = [6, 12, 18, 24]
DEFAULT_NEWS_TOPIC = _env(
    "DEFAULT_NEWS_TOPIC",
    "geopolitics conflict diplomacy politics",
)

# Story pick must match a custom --topic / dashboard query (not the broad default).
STORY_TOPIC_GATE_ENABLED = _env("STORY_TOPIC_GATE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
# Stop before render when visuals are unusable (see VISUAL_BLOCK_MODE).
BLOCK_RENDER_ON_VISUAL_FAIL = _env("BLOCK_RENDER_ON_VISUAL_FAIL", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
# zero_only = block only when no segment has a usable image (render uses fallbacks for gaps).
# all_segments = block when any segment is missing a usable image (strict QA).
VISUAL_BLOCK_MODE = _env("VISUAL_BLOCK_MODE", "zero_only").strip().lower()
# Multi-still segments in Remotion (2+ images inside one narration beat).
SEGMENT_MULTI_VISUAL_ENABLED = _env("SEGMENT_MULTI_VISUAL_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
SEGMENT_MULTI_VISUAL_MIN_DURATION_SEC = float(
    _env("SEGMENT_MULTI_VISUAL_MIN_DURATION_SEC", "8.0")
)
SEGMENT_MULTI_VISUAL_MIN_PER_SEGMENT = int(_env("SEGMENT_MULTI_VISUAL_MIN_PER_SEGMENT", "3"))
SEGMENT_MULTI_VISUAL_HIGH_IMPORTANCE_SLOTS = int(
    _env("SEGMENT_MULTI_VISUAL_HIGH_IMPORTANCE_SLOTS", "3")
)
SEGMENT_MULTI_VISUAL_LOW_IMPORTANCE_SLOTS = int(
    _env("SEGMENT_MULTI_VISUAL_LOW_IMPORTANCE_SLOTS", "3")
)
SEGMENT_MULTI_VISUAL_MAX_PER_SEGMENT = int(_env("SEGMENT_MULTI_VISUAL_MAX_PER_SEGMENT", "3"))
# One or two public-domain clips (4–8s) inside a breaking video. Never YouTube or Twitter.
NEWS_CLIP_ENABLED = _env("NEWS_CLIP_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
NEWS_CLIP_MAX = int(_env("NEWS_CLIP_MAX", "2"))
NEWS_CLIP_SECONDS = float(_env("NEWS_CLIP_SECONDS", "3.5"))
DVIDS_API_KEY = _env("DVIDS_API_KEY", "")
# Branded slide when article/search/portrait all miss (Phase 2).
CATEGORY_SLIDE_ENABLED = _env("CATEGORY_SLIDE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
# Ranking boost for RSS/API articles that already ship a thumbnail URL.
STORY_IMAGE_RANK_BOOST = float(_env("STORY_IMAGE_RANK_BOOST", "1.12"))

# ─── FFmpeg post-process ─────────────────────────────────────────────────────
# Defaults tuned for speed vs quality on news footage (Batch 3 / P2-A1).
FFMPEG_PRESET = _env("FFMPEG_PRESET", "medium")
FFMPEG_CRF = _env("FFMPEG_CRF", "20")
# Final YouTube upload renders (preview keeps FFMPEG_CRF / RENDER_JPEG_QUALITY above).
FFMPEG_CRF_PRODUCTION = _env("FFMPEG_CRF_PRODUCTION", "18")
RENDER_JPEG_QUALITY_PRODUCTION = int(_env("RENDER_JPEG_QUALITY_PRODUCTION", "88"))
FFMPEG_PRODUCTION_MIN_BITRATE = _env("FFMPEG_PRODUCTION_MIN_BITRATE", "8M")
# Block breaking_news final render when punch overlays / pacing fail QA.
BREAKING_STRICT_RENDER_GATE = _env("BREAKING_STRICT_RENDER_GATE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Block final render when on-screen quote overlays fail QA (all templates).
OVERLAY_STRICT_RENDER_GATE = _env("OVERLAY_STRICT_RENDER_GATE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Premium News Packaging Engine — pre-production scoring and production_package.json
PACKAGING_ENABLED = _env("PACKAGING_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
PACKAGING_STRICT_GATE = _env("PACKAGING_STRICT_GATE", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
DEEP_DIVE_SMART_PREPARE = _env("DEEP_DIVE_SMART_PREPARE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

# Reusable CTA outro — ``frontline_watch_cta_outro`` (~5.8s, appended after every render).
OUTRO_ENABLED = _env("OUTRO_ENABLED", "1").strip().lower() in ("1", "true", "yes", "on")
AUTO_APPEND_OUTRO = _env("AUTO_APPEND_OUTRO", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
OUTRO_TEMPLATE = _env("OUTRO_TEMPLATE", "frontline_watch_cta_outro").strip()
OUTRO_TRANSITION_DURATION = float(_env("OUTRO_TRANSITION_DURATION", "0.3"))
OUTRO_DURATION_SECONDS = float(_env("OUTRO_DURATION_SECONDS", "5.8"))
# Legacy alias — breaking uses the same unified outro duration now.
OUTRO_BREAKING_SECONDS = OUTRO_DURATION_SECONDS
# Default package target (gate + script hints); Breaking Flash may be shorter.
BREAKING_TARGET_DURATION = (85, 95)

# Inject high-CTR YouTube packaging rules into script LLM system prompts (core/editorial.py).
EDITORIAL_YOUTUBE_PACKAGING = _env("EDITORIAL_YOUTUBE_PACKAGING", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Pakistan editorial lens in script LLM (core/editorial_narrative_engine.py).
# Legacy env name EDITORIAL_PAKISTAN_ALIGNED kept for backward compatibility.
EDITORIAL_PAKISTAN_ALIGNED = _env("EDITORIAL_PAKISTAN_ALIGNED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

# ─── Upload quality gate (B8) ────────────────────────────────────────────
# Pre-upload ffprobe check. A video that fails any of these thresholds is
# blocked from being published. Set ``UPLOAD_REQUIRE_AUDIO=0`` to allow
# silent test renders to pass when iterating locally.
BREAKING_ALERT_AUTO_PUBLISH_ENABLED = _env("BREAKING_ALERT_AUTO_PUBLISH_ENABLED", "0").strip() not in ("0", "false", "no", "")
UPLOAD_THUMBNAIL_REQUIRED = _env("UPLOAD_THUMBNAIL_REQUIRED", "1").strip() not in ("0", "false", "no", "")
UPLOAD_MIN_DURATION_S = float(_env("UPLOAD_MIN_DURATION_S", "60"))
UPLOAD_MIN_SIZE_MB = float(_env("UPLOAD_MIN_SIZE_MB", "1.0"))
UPLOAD_REQUIRE_AUDIO = _env("UPLOAD_REQUIRE_AUDIO", "1").strip() not in (
    "0",
    "false",
    "False",
    "no",
)

# ─── Stage timeouts (B7) — Windows-safe ThreadPoolExecutor-based ──────────
# Each stage of the pipeline can be wrapped in ``run_with_timeout`` so a
# hung newspaper download / unreachable LLM / stuck render never freezes
# autopilot. Values are seconds.
STAGE_TIMEOUT_NEWS_S = int(_env("STAGE_TIMEOUT_NEWS_S", "90"))
STAGE_TIMEOUT_ARTICLE_SCRAPE_S = int(_env("STAGE_TIMEOUT_ARTICLE_SCRAPE_S", "30"))
STAGE_TIMEOUT_SCRIPT_S = int(_env("STAGE_TIMEOUT_SCRIPT_S", "180"))
STAGE_TIMEOUT_IMAGE_FETCH_S = int(_env("STAGE_TIMEOUT_IMAGE_FETCH_S", "240"))

# ─── Visual Guard (self-aware image relevance) ─────────────────────────────
# off = legacy; smart = vision only when caption score uncertain; strict = always vision
VISUAL_GUARD_MODE = _env("VISUAL_GUARD_MODE", "smart").strip().lower()
VISUAL_GUARD_ACCEPT_SCORE = float(_env("VISUAL_GUARD_ACCEPT_SCORE", "0.68"))
VISUAL_GUARD_REJECT_SCORE = float(_env("VISUAL_GUARD_REJECT_SCORE", "0.42"))
VISUAL_GUARD_HEAL_MAX_QUERIES = int(_env("VISUAL_GUARD_HEAL_MAX_QUERIES", "2"))

# Q9 — rank multiple valid candidates per query instead of first-valid-wins.
VISUAL_SCORE_ENABLED = _env("VISUAL_SCORE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
VISUAL_SCORE_MAX_CANDIDATES = int(_env("VISUAL_SCORE_MAX_CANDIDATES", "3"))
# Minimum phash Hamming distance vs prior segments (lower = stricter diversity).
VISUAL_SCORE_MIN_PHASH_HAMMING = int(_env("VISUAL_SCORE_MIN_PHASH_HAMMING", "8"))
VISUAL_SCORE_FACE_BONUS = _env("VISUAL_SCORE_FACE_BONUS", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Minimum visual_query ↔ caption token overlap for stock/search hits (0–1).
VISUAL_QUERY_MIN_MATCH_SCORE = float(_env("VISUAL_QUERY_MIN_MATCH_SCORE", "0.25"))
# Final (non-preview) runs: diversity + needs_visual_review flags on weak segment images.
VISUAL_STRICT_PUBLISH_DIVERSITY = _env("VISUAL_STRICT_PUBLISH_DIVERSITY", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
VISUAL_PUBLISH_MIN_QUERY_MATCH = float(_env("VISUAL_PUBLISH_MIN_QUERY_MATCH", "0.28"))

# Visual Expert — Claude vision on top candidate photos (needs ANTHROPIC_API_KEY).
VISUAL_EXPERT_ENABLED = _env("VISUAL_EXPERT_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# smart = vision only when rule scores ambiguous; always = every multi-candidate segment; off = rules only
VISUAL_EXPERT_MODE = _env("VISUAL_EXPERT_MODE", "smart").strip().lower()
VISUAL_EXPERT_MAX_CANDIDATES = int(_env("VISUAL_EXPERT_MAX_CANDIDATES", "3"))
VISUAL_EXPERT_RULE_WEIGHT = float(_env("VISUAL_EXPERT_RULE_WEIGHT", "0.45"))
VISUAL_EXPERT_VISION_WEIGHT = float(_env("VISUAL_EXPERT_VISION_WEIGHT", "0.55"))
VISUAL_EXPERT_AMBIGUITY_GAP = float(_env("VISUAL_EXPERT_AMBIGUITY_GAP", "0.08"))
VISUAL_EXPERT_MIN_QUERY_SCORE = float(_env("VISUAL_EXPERT_MIN_QUERY_SCORE", "0.45"))
# Visual Research Editor — LLM plans primary_query + fallbacks per segment (Mode A).
VISUAL_RESEARCH_EDITOR_ENABLED = _env("VISUAL_RESEARCH_EDITOR_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
VISUAL_RESEARCH_BATCH_SIZE = int(_env("VISUAL_RESEARCH_BATCH_SIZE", "8"))

VISUAL_EXPERT_BATCH_VISION = _env("VISUAL_EXPERT_BATCH_VISION", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Wikipedia infobox photos before Serper for detected leaders (free, often correct person).
WIKIPEDIA_SEGMENT_IMAGES = _env("WIKIPEDIA_SEGMENT_IMAGES", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Pull photos from other wires covering the same headline cluster (Phase 3).
WIRE_ALTERNATE_POOL_ENABLED = _env("WIRE_ALTERNATE_POOL_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
WIRE_ALTERNATE_MAX = int(_env("WIRE_ALTERNATE_MAX", "3"))

# W2 — related-article cluster index for image pool enrichment.
CLUSTER_INDEX_ENABLED = _env("CLUSTER_INDEX_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
CLUSTER_MATE_MAX = int(_env("CLUSTER_MATE_MAX", "5"))
CLUSTER_MATE_SCRAPE_MAX = int(_env("CLUSTER_MATE_SCRAPE_MAX", "4"))

# W3 — auto-disable RSS feeds after repeated fetch failures.
FEED_HEALTH_ENABLED = _env("FEED_HEALTH_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
FEED_HEALTH_DISABLE_AFTER = int(_env("FEED_HEALTH_DISABLE_AFTER", "5"))
FEED_HEALTH_RETRY_HOURS = int(_env("FEED_HEALTH_RETRY_HOURS", "24"))

# Wire photo super-scraper (Reuters/AP/AFP/Getty embeds from article pages).
WIRE_PHOTO_SCRAPER_ENABLED = _env("WIRE_PHOTO_SCRAPER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
WIRE_PHOTO_SCRAPER_TIMEOUT = float(_env("WIRE_PHOTO_SCRAPER_TIMEOUT", "15"))
WIRE_PHOTO_MAX_IMAGES = int(_env("WIRE_PHOTO_MAX_IMAGES", "10"))

# Cloudflare-aware HTTP for article/page scraping (newspaper4k + wire scraper HTML).
CLOUDSCRAPER_ENABLED = _env("CLOUDSCRAPER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)

# Resolve news.google.com RSS links to publisher URLs (reuters.com, apnews.com, etc.).
GOOGLE_NEWS_URL_DECODE_ENABLED = _env("GOOGLE_NEWS_URL_DECODE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
STAGE_TIMEOUT_AUDIO_S = int(_env("STAGE_TIMEOUT_AUDIO_S", "300"))
STAGE_TIMEOUT_RENDER_S = int(_env("STAGE_TIMEOUT_RENDER_S", "3600"))
STAGE_TIMEOUT_UPLOAD_S = int(_env("STAGE_TIMEOUT_UPLOAD_S", "600"))

# ─── Script quality gate (B6) ─────────────────────────────────────────────
# Lower-bound score (0-10). Below this we retry the LLM once at higher
# temperature. Banned phrases are case-insensitive substrings.
SCRIPT_QUALITY_MIN_SCORE = float(_env("SCRIPT_QUALITY_MIN_SCORE", "6.0"))
SCRIPT_QUALITY_RETRY_TEMP = float(_env("SCRIPT_QUALITY_RETRY_TEMP", "0.92"))

# ─── B12 · Optional script refinement pass ────────────────────────────────
# When enabled, after the quality-gated draft is selected we run *one* extra
# LLM pass at a low temperature with a strict "editor" prompt that tightens
# sentences, removes filler, and locks the hook to <= 18 words. Off by
# default because it adds ~3-6s per script; switch on once the rest of the
# pipeline is stable. The pass is *best-effort*: any error keeps the
# original script untouched.
SCRIPT_REFINEMENT_PASS = _env("SCRIPT_REFINEMENT_PASS", "false").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SCRIPT_REFINEMENT_TEMP = float(_env("SCRIPT_REFINEMENT_TEMP", "0.25"))
SCRIPT_BANNED_PHRASES: list[str] = [
    "in conclusion",
    "as we conclude",
    "in summary,",
    "to summarize,",
    "i hope you enjoyed",
    "thanks for watching",
    "this is just my opinion",
    "do not take this as advice",
    "as an ai language model",
    "i'm just an ai",
    "i don't have personal opinions",
    "i can't speculate",
    "stay tuned for more",
    "stay tuned for next",
    "subscribe to our channel",
    "like and subscribe",
    "smash that like button",
    "in this video,",
    "in today's video,",
    "growing conversation",
    "remains to be seen",
    "analysts say this reflects",
    "fans are divided",
    "reactions online",
    "social media erupted",
    "the internet is",
    "today we will discuss",
    "join me as",
    "join me to",
    "let me explain",
    "my take on",
    "hey guys",
    "welcome back to",
    "talking to you today",
]

# ─── Render reliability ───────────────────────────────────────────────────
RENDER_MAX_RETRIES = 1
RENDER_TIMEOUT_SECONDS = int(_env("RENDER_TIMEOUT_SECONDS", "3600"))

# Remotion CLI parallelism — cap at 4 to avoid RAM spikes on large comps.
# Resolution order (most specific wins):
#   1. REMOTION_RENDER_CONCURRENCY env (force override)
#   2. data/render_concurrency.json (R3 — written by tune script)
#   3. min(4, cpu_count) fallback
_RENDER_CONC_RAW = _env("REMOTION_RENDER_CONCURRENCY", "").strip()


def _tuned_render_concurrency() -> int | None:
    """Read the cached benchmark result, if the tune script has been run."""
    try:
        import json as _json

        p = DATA_DIR / "render_concurrency.json"
        if not p.is_file():
            return None
        payload = _json.loads(p.read_text(encoding="utf-8"))
        n = int(payload.get("concurrency", 0))
        return n if 1 <= n <= 32 else None
    except Exception:  # noqa: BLE001
        return None


if _RENDER_CONC_RAW.isdigit():
    RENDER_CONCURRENCY = int(_RENDER_CONC_RAW)
else:
    _tuned = _tuned_render_concurrency()
    RENDER_CONCURRENCY = (
        _tuned if _tuned is not None else min(4, max(1, (os.cpu_count() or 4)))
    )
    # Windows + high parallel frame workers → Remotion delayRender races
    # ("Set changed size during iteration") under CPU/RAM pressure.
    if os.name == "nt":
        _win_cap = int(_env("RENDER_CONCURRENCY_WINDOWS_CAP", "1"))
        RENDER_CONCURRENCY = min(RENDER_CONCURRENCY, max(1, _win_cap))

# Legacy bundle cache directory (kept for existing installs). Renders now
# bundle from source on each run so ``--public-dir`` stays in sync with
# freshly-copied per-job assets — see ``core/render.py``.
REMOTION_BUNDLE_DIR = DATA_DIR / "remotion_bundle"

# ── R1 · Windows GPU acceleration via ANGLE ──────────────────────────────
# Remotion accepts `--gl=<backend>`; on Windows the ANGLE backend offloads
# GPU-accelerated CSS (gradients, drop-shadow, blur) to the host GPU,
# typically 2-4× faster on this hardware. On Linux / CI we leave it unset
# so Remotion picks `swangle` (software) which is more predictable on
# headless boxes. Override with RENDER_GL_BACKEND="" to disable entirely
# or RENDER_GL_BACKEND="swangle" for headless.
_DEFAULT_GL = "angle" if os.name == "nt" else ""
RENDER_GL_BACKEND = "angle"

# ── R4 · JPEG quality floor for Remotion's per-frame screenshots ─────────
# Remotion screenshots each frame as JPEG before piping through FFmpeg.
# 75 is the sweet spot: slightly faster encode, no visible loss because
# the FFmpeg post-pass re-encodes everything anyway. Tune via env.
RENDER_JPEG_QUALITY = int(_env("RENDER_JPEG_QUALITY", "75"))

# ── R2 · Preview render scale (only used when --preview is passed) ───────
# 0.5 cuts raster compositing work roughly in half; vector content (text,
# logos) still renders at full detail. Production renders ignore this.
RENDER_PREVIEW_SCALE = float(_env("RENDER_PREVIEW_SCALE", "0.5"))
RENDER_PREVIEW_JPEG_QUALITY = int(_env("RENDER_PREVIEW_JPEG_QUALITY", "70"))

# ── R7 · Cache rendered Outro stings ───────────────────────────────────────
# When enabled, the Python pipeline pre-renders one OutroSting MP4 per
# template (cached under data/sting_cache/) and FFmpeg-concats it onto the
# body render. The body composition skips its inline Outro Sequence via the
# ``manifest.use_external_stings`` flag. Intro stings were removed 2026-05-13.
# Default OFF — explicit opt-in until smoke-tested.
RENDER_USE_STING_CACHE = _env("RENDER_USE_STING_CACHE", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
STING_CACHE_DIR = DATA_DIR / "sting_cache"

# Dedicated outro bed (narration plays on top at full level in Remotion).
OUTRO_BGM_VOLUME = float(_env("OUTRO_BGM_VOLUME", "0.22"))

# ── B1 · Persistent Remotion render microservice ──────────────────────────
# When enabled, the Python pipeline talks to a long-running Node.js
# service (remotion/render-server.js) over HTTP instead of spawning
# ``npx remotion render`` per job. Saves ~10-30s of Node cold start +
# webpack rebundle per render after the first call.
#
# To enable:
#   1. cd remotion && npm install        (one time, picks up @remotion/bundler + @remotion/renderer)
#   2. npm run server                    (in a separate terminal — keep it alive)
#   3. set RENDER_SERVICE_ENABLED=1      (or export on bash)
#
# The client (core/render_service.py) probes /healthz first and falls back
# to the subprocess path on any error — there is no scenario where this
# flag makes rendering *less* reliable.
RENDER_SERVICE_ENABLED = _env("RENDER_SERVICE_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
RENDER_SERVICE_URL = _env("RENDER_SERVICE_URL", "http://127.0.0.1:7860").strip().rstrip("/")
RENDER_SERVICE_TIMEOUT_S = int(_env("RENDER_SERVICE_TIMEOUT_S", "3600"))

# Per-segment parallel I/O (images + TTS). Cap keeps API rate limits sane.
_SEGMENT_W_RAW = _env("SEGMENT_PARALLEL_WORKERS", "").strip()
SEGMENT_PARALLEL_WORKERS = (
    int(_SEGMENT_W_RAW)
    if _SEGMENT_W_RAW.isdigit()
    else min(4, max(2, (os.cpu_count() or 4)))
)

# ─── Startup ───────────────────────────────────────────────────────────────
FRONTLINE_STRICT_CONFIG = _env("FRONTLINE_STRICT_CONFIG", "0").strip() in (
    "1",
    "true",
    "True",
    "yes",
)

# Queue worker: default subprocess + isolated FRONTLINE_JOB_WORKSPACE per job (set `1` for in-process debug).
QUEUE_INPROCESS = _env("FRONTLINE_QUEUE_INPROCESS", "0").strip() in ("1", "true", "True", "yes")


def ensure_directories() -> None:
    job_ws_parent = DATA_DIR / "job_workspaces"
    for p in (
        OUTPUT_DIR,
        VIDEO_OUTPUT_DIR,
        THUMBNAIL_OUTPUT_DIR,
        METADATA_OUTPUT_DIR,
        REMOTION_PUBLIC,
        SEGMENTS_DIR,
        AUDIO_PUBLIC_DIR,
        TEMPLATES_DIR,
        DATA_DIR,
        job_ws_parent,
        QUEUE_DIR,
        QUEUE_PENDING,
        QUEUE_PROCESSING,
        QUEUE_DONE,
        QUEUE_FAILED,
        TTS_CACHE_DIR,
        REMOTION_BUNDLE_DIR,
    ):
        p.mkdir(parents=True, exist_ok=True)


ensure_directories()
