"""3 TB Sharded Broadcast MAM Vault (`FrontlineWatch_Vault`) with compressed SQLite catalog.

Features:
  - 100% non-blocking when ``GOOGLE_DRIVE_SERVICE_ACCOUNT_B64`` is unset or offline.
  - Enforces a strict ``2,850 GB`` safe storage cap (for a 3 TB Drive archive) so Drive
    never hits a 100% quota lock.
  - Sharded Google Drive directory layout (keeping every Drive folder under ~1,000 files):
      * ``broll_vault/{category}/{YYYY-QN}/``
      * ``image_vault/{category}/{region_or_shard}/``
  - Compact compressed SQLite catalog (``vault_catalog.sqlite.gz``) at Drive root with:
    id, drive_file_id, filename, asset_type, source_platform, source_url, category,
    entities (JSON), tags (JSON), shot_type, duration_sec, suggested_cuts, sha256,
    size_mb, evergreen, usage_count, last_used_at, last_used_run.
  - Broadcast naming convention:
    ``{CATEGORY}__{ENTITY}__{SUBJECT}__{SHOT}__{YEAR}__{SEQ}.{ext}``
  - SHA-256 deduplication before upload & 10-run cooldown ranking so recently used
    footage is automatically deprioritized.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import config  # noqa: E402

logger = logging.getLogger(__name__)

VAULT_ROOT_NAME = "FrontlineWatch_Vault"
CATALOG_GZ_FILENAME = "vault_catalog.sqlite.gz"
INDEX_FILENAME = "vault_index.json"  # Legacy fallback kept for backward compatibility

# 3 TB archive with 150 GB headroom -> 2,850 GB hard upload cap
VAULT_MAX_STORAGE_GB: float = 2850.0
VAULT_MAX_STORAGE_MB: float = VAULT_MAX_STORAGE_GB * 1024.0
COOLDOWN_RUNS: int = 10

DEFAULT_SUGGESTED_CUTS: list[list[float]] = [
    [0.0, 3.5],
    [4.5, 8.0],
    [9.0, 12.5],
]

BROLL_SUBFOLDERS: tuple[str, ...] = (
    "leaders",
    "military_air",
    "military_naval",
    "diplomacy",
    "cyber_finance",
    "protests_crisis",
)

IMAGE_SUBFOLDERS: tuple[str, ...] = (
    "leaders",
    "maps_borders",
    "flags_emblems",
    "landmarks_hq",
    "weapons_tech",
    "economy_charts",
)

VALID_SHOT_TYPES: tuple[str, ...] = ("wide", "closeup", "map", "document", "chart")
VALID_PLATFORMS: tuple[str, ...] = ("youtube", "twitter", "reddit", "official")

_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "leaders": ("president", "minister", "trump", "putin", "netanyahu", "biden", "xi", "modi", "un", "official", "leader", "summit", "speech", "podium"),
    "military_air": ("airstrike", "jet", "fighter", "drone", "missile", "bomb", "airspace", "radar", "strike", "rocket", "f-16", "f-35", "aviation", "bomber"),
    "military_naval": ("navy", "warship", "carrier", "submarine", "destroyer", "tanker", "hormuz", "strait", "red sea", "port", "fleet", "blockade", "usni"),
    "diplomacy": ("ceasefire", "talks", "treaty", "embassy", "diplomat", "nato", "g7", "security council", "united nations", "agreement"),
    "cyber_finance": ("sanctions", "oil", "dollar", "bank", "inflation", "market", "tariff", "cyber", "hack", "ai", "chip", "economy", "trade"),
    "protests_crisis": ("gaza", "refugee", "protest", "rally", "evacuation", "humanitarian", "aid", "famine", "collapse", "earthquake", "flood", "hospital"),
    "maps_borders": ("map", "border", "strait", "corridor", "territory", "frontline", "region", "satellite"),
    "flags_emblems": ("flag", "emblem", "crest", "banner", "un flag", "nato"),
    "landmarks_hq": ("kremlin", "pentagon", "white house", "capitol", "parliament", "knesset", "tehran", "jerusalem", "kyiv", "beijing"),
    "weapons_tech": ("radar", "tank", "artillery", "satellite", "missile", "hypersonic", "drone", "carrier", "fighter"),
    "economy_charts": ("gdp", "chart", "inflation", "oil", "barrel", "stock", "tariff", "debt", "trade", "dollar"),
}

_REGION_SHARD_KEYWORDS: dict[str, tuple[str, ...]] = {
    "middle_east": ("gaza", "israel", "iran", "tehran", "lebanon", "syria", "yemen", "red sea", "hormuz", "saudi", "qatar", "uae", "iraq"),
    "south_asia": ("pakistan", "india", "kashmir", "islamabad", "delhi", "afghanistan", "bangladesh", "sri lanka"),
    "europe": ("ukraine", "russia", "nato", "kyiv", "moscow", "kremlin", "brussels", "poland", "germany", "france", "uk", "britain", "arctic"),
    "indo_pacific": ("china", "taiwan", "beijing", "japan", "korea", "south china sea", "philippines", "australia"),
    "americas": ("usa", "united states", "pentagon", "washington", "white house", "trump", "congress", "canada", "venezuela"),
}

_LOCAL_CATALOG_PATH = _REPO_ROOT / "data" / "vault_catalog.sqlite"


# ─── Broadcast Naming, Sharding & Hashing ──────────────────────────────────


def _slug_token(raw: str, fallback: str = "GEN", max_len: int = 24) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", (raw or "").strip()).strip("_").upper()
    return (cleaned[:max_len] or fallback).strip("_") or fallback


def build_broadcast_filename(
    category: str,
    entity: str,
    subject: str,
    shot_type: str = "wide",
    year: int | None = None,
    seq: int = 1,
    ext: str = "mp4",
) -> str:
    """Build deterministic broadcast MAM filename:
    ``{CATEGORY}__{ENTITY}__{SUBJECT}__{SHOT}__{YEAR}__{SEQ}.{ext}``.
    """
    yr = int(year or datetime.now(timezone.utc).year)
    cat_tok = _slug_token(category, "GENERAL", 20)
    ent_tok = _slug_token(entity, "GLOBAL", 22)
    sub_tok = _slug_token(subject, "SCENE", 26)
    shot_clean = shot_type.strip().lower() if shot_type else "wide"
    if shot_clean not in VALID_SHOT_TYPES:
        shot_clean = "wide"
    shot_tok = shot_clean.upper()
    ext_clean = ext.lstrip(".").lower() or "mp4"
    return f"{cat_tok}__{ent_tok}__{sub_tok}__{shot_tok}__{yr}__{int(seq):04d}.{ext_clean}"


def current_quarter_shard(dt: datetime | None = None) -> str:
    now = dt or datetime.now(timezone.utc)
    quarter = ((now.month - 1) // 3) + 1
    return f"{now.year}-Q{quarter}"


def infer_region_shard(text: str) -> str:
    blob = (text or "").lower()
    best_region = "global"
    best_hits = 0
    for region, kws in _REGION_SHARD_KEYWORDS.items():
        hits = sum(1 for kw in kws if kw in blob)
        if hits > best_hits:
            best_hits = hits
            best_region = region
    return best_region


def compute_sha256(path: Path | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def default_suggested_cuts(duration_sec: float) -> list[list[float]]:
    """Return non-overlapping 3.5s play + 1.0s jump-cut windows for 10-15s master clips."""
    dur = float(duration_sec or 0.0)
    if dur >= 12.5:
        return [[0.0, 3.5], [4.5, 8.0], [9.0, 12.5]]
    if dur >= 8.0:
        return [[0.0, 3.5], [4.5, min(round(dur, 2), 8.0)]]
    if dur > 0.5:
        return [[0.0, round(min(dur, 3.5), 2)]]
    return [list(c) for c in DEFAULT_SUGGESTED_CUTS]


def classify_vault_category(text: str, *, kind: str = "image") -> str:
    """Classify a story or asset caption into the best Drive Vault subfolder."""
    blob = (text or "").lower()
    allowed = BROLL_SUBFOLDERS if kind == "broll" else IMAGE_SUBFOLDERS
    best_cat = allowed[0]
    best_score = 0
    for cat in allowed:
        kws = _CATEGORY_KEYWORDS.get(cat, ())
        score = sum(1 for kw in kws if kw in blob)
        if score > best_score:
            best_score = score
            best_cat = cat
    return best_cat


def score_index_entry(entry: dict[str, Any], story_tokens: set[str], target_cat: str) -> int:
    """Deterministic relevance score for selective asset download."""
    score = 0
    if entry.get("category") == target_cat:
        score += 4
    tags = entry.get("tags") or []
    entities = entry.get("entities") or []
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except Exception:  # noqa: BLE001
            tags = [tags]
    if isinstance(entities, str):
        try:
            entities = json.loads(entities)
        except Exception:  # noqa: BLE001
            entities = [entities]
    name_blob = f"{entry.get('name') or entry.get('filename') or ''} {' '.join(tags)} {' '.join(entities)}".lower()
    entry_tokens = {t for t in re.split(r"[^a-z0-9]+", name_blob) if len(t) > 2}
    score += len(story_tokens & entry_tokens) * 3
    return score


# ─── Compressed SQLite MAM Catalog (`vault_catalog.sqlite.gz`) ─────────────


_CATALOG_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS vault_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_file_id TEXT DEFAULT '',
    filename TEXT NOT NULL,
    asset_type TEXT NOT NULL,
    source_platform TEXT NOT NULL DEFAULT 'official',
    source_url TEXT DEFAULT '',
    category TEXT NOT NULL,
    shard TEXT DEFAULT '',
    entities TEXT DEFAULT '[]',
    tags TEXT DEFAULT '[]',
    shot_type TEXT DEFAULT 'wide',
    duration_sec REAL DEFAULT 0.0,
    suggested_cuts TEXT DEFAULT '[[0.0, 3.5], [4.5, 8.0], [9.0, 12.5]]',
    sha256 TEXT UNIQUE,
    size_mb REAL DEFAULT 0.0,
    evergreen INTEGER DEFAULT 1,
    usage_count INTEGER DEFAULT 0,
    last_used_at TEXT DEFAULT '',
    last_used_run INTEGER DEFAULT 0,
    local_path TEXT DEFAULT '',
    created_at TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_assets_type_cat ON assets(asset_type, category);
CREATE INDEX IF NOT EXISTS idx_assets_sha256 ON assets(sha256);
CREATE INDEX IF NOT EXISTS idx_assets_platform ON assets(source_platform);
"""


def open_catalog(db_path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else _LOCAL_CATALOG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(_CATALOG_SCHEMA_SQL)
    conn.execute("INSERT OR IGNORE INTO vault_meta(key, value) VALUES('current_run_seq', '1')")
    conn.commit()
    return conn


def get_current_run_seq(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT value FROM vault_meta WHERE key = 'current_run_seq'").fetchone()
    try:
        return max(1, int(row["value"])) if row else 1
    except Exception:  # noqa: BLE001
        return 1


def advance_run_seq(db_path: Path | str | None = None) -> int:
    with open_catalog(db_path) as conn:
        nxt = get_current_run_seq(conn) + 1
        conn.execute("INSERT OR REPLACE INTO vault_meta(key, value) VALUES('current_run_seq', ?)", (str(nxt),))
        conn.commit()
        return nxt


def export_catalog_gz(db_path: Path | str | None = None, gz_path: Path | str | None = None) -> Path:
    src = Path(db_path) if db_path else _LOCAL_CATALOG_PATH
    if not src.is_file():
        with open_catalog(src):
            pass
    dest = Path(gz_path) if gz_path else src.with_suffix(".sqlite.gz")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as f_in, gzip.open(dest, "wb", compresslevel=6) as f_out:
        shutil.copyfileobj(f_in, f_out)
    return dest


def import_catalog_gz(gz_path: Path | str, db_path: Path | str | None = None) -> Path:
    dest = Path(db_path) if db_path else _LOCAL_CATALOG_PATH
    dest.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(Path(gz_path), "rb") as f_in, dest.open("wb") as f_out:
        shutil.copyfileobj(f_in, f_out)
    with open_catalog(dest):
        pass
    return dest


def _row_to_asset_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for jf, default in (("entities", []), ("tags", []), ("suggested_cuts", DEFAULT_SUGGESTED_CUTS)):
        raw = d.get(jf)
        if isinstance(raw, str):
            try:
                d[jf] = json.loads(raw)
            except Exception:  # noqa: BLE001
                d[jf] = default
    d["evergreen"] = bool(d.get("evergreen", 1))
    return d


def catalog_storage_stats(
    db_path: Path | str | None = None,
    *,
    cap_gb: float = VAULT_MAX_STORAGE_GB,
) -> dict[str, Any]:
    """Return total stored MB/GB vs the 2,850 GB safe storage cap."""
    with open_catalog(db_path) as conn:
        row = conn.execute(
            """
            SELECT
                COALESCE(SUM(size_mb), 0.0) AS total_mb,
                COUNT(*) AS total_count,
                SUM(CASE WHEN asset_type = 'broll' THEN 1 ELSE 0 END) AS broll_count,
                SUM(CASE WHEN asset_type = 'image' THEN 1 ELSE 0 END) AS image_count
            FROM assets
            """
        ).fetchone()
    total_mb = float(row["total_mb"] or 0.0)
    total_gb = round(total_mb / 1024.0, 3)
    remaining_gb = round(max(0.0, float(cap_gb) - total_gb), 3)
    return {
        "total_mb": round(total_mb, 2),
        "total_gb": total_gb,
        "cap_gb": float(cap_gb),
        "remaining_gb": remaining_gb,
        "cap_reached": total_gb >= float(cap_gb),
        "asset_count": int(row["total_count"] or 0),
        "broll_count": int(row["broll_count"] or 0),
        "image_count": int(row["image_count"] or 0),
    }


def register_catalog_asset(
    *,
    filename: str,
    asset_type: str,
    category: str,
    sha256: str,
    size_mb: float,
    drive_file_id: str = "",
    source_platform: str = "official",
    source_url: str = "",
    shard: str = "",
    entities: list[str] | None = None,
    tags: list[str] | None = None,
    shot_type: str = "wide",
    duration_sec: float = 0.0,
    suggested_cuts: list[list[float]] | None = None,
    evergreen: bool = True,
    local_path: str = "",
    db_path: Path | str | None = None,
    cap_gb: float = VAULT_MAX_STORAGE_GB,
) -> dict[str, Any]:
    """Insert an asset into `vault_catalog.sqlite`, enforcing SHA-256 dedup and the 2,850 GB cap."""
    atype = "broll" if str(asset_type).lower() in ("broll", "video", "clip") else "image"
    platform = source_platform.lower().strip()
    if platform not in VALID_PLATFORMS:
        platform = "official"
    shot = shot_type.lower().strip()
    if shot not in VALID_SHOT_TYPES:
        shot = "wide"
    cuts = suggested_cuts if suggested_cuts is not None else (default_suggested_cuts(duration_sec) if atype == "broll" else [])

    with open_catalog(db_path) as conn:
        # 1) SHA-256 deduplication check
        existing = conn.execute("SELECT * FROM assets WHERE sha256 = ?", (sha256,)).fetchone()
        if existing is not None:
            return {
                "ok": True,
                "inserted": False,
                "duplicate": True,
                "cap_blocked": False,
                "asset": _row_to_asset_dict(existing),
            }

        # 2) Enforce 2,850 GB safe storage cap
        row_sum = conn.execute("SELECT COALESCE(SUM(size_mb), 0.0) AS s FROM assets").fetchone()
        used_mb = float(row_sum["s"] or 0.0)
        cap_mb = float(cap_gb) * 1024.0
        if used_mb + float(size_mb) > cap_mb:
            logger.warning(
                "Drive Vault cap reached (%.2f GB + %.2f MB > %.1f GB cap) — skipping %s",
                used_mb / 1024.0,
                size_mb,
                cap_gb,
                filename,
            )
            return {
                "ok": False,
                "inserted": False,
                "duplicate": False,
                "cap_blocked": True,
                "error": f"Vault storage cap ({cap_gb} GB) reached.",
                "asset": None,
            }

        now_iso = datetime.now(timezone.utc).isoformat()
        cur = conn.execute(
            """
            INSERT INTO assets (
                drive_file_id, filename, asset_type, source_platform, source_url,
                category, shard, entities, tags, shot_type, duration_sec,
                suggested_cuts, sha256, size_mb, evergreen, usage_count,
                last_used_at, last_used_run, local_path, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', 0, ?, ?)
            """,
            (
                drive_file_id,
                filename,
                atype,
                platform,
                source_url,
                category,
                shard or (current_quarter_shard() if atype == "broll" else infer_region_shard(filename)),
                json.dumps(entities or [], ensure_ascii=False),
                json.dumps(tags or [], ensure_ascii=False),
                shot,
                round(float(duration_sec or 0.0), 2),
                json.dumps(cuts),
                sha256,
                round(float(size_mb or 0.0), 3),
                1 if evergreen else 0,
                local_path,
                now_iso,
            ),
        )
        conn.commit()
        created = conn.execute("SELECT * FROM assets WHERE id = ?", (cur.lastrowid,)).fetchone()
        return {
            "ok": True,
            "inserted": True,
            "duplicate": False,
            "cap_blocked": False,
            "asset": _row_to_asset_dict(created),
        }


def mark_assets_used(asset_ids: list[int], db_path: Path | str | None = None) -> None:
    if not asset_ids:
        return
    now_iso = datetime.now(timezone.utc).isoformat()
    with open_catalog(db_path) as conn:
        run_seq = get_current_run_seq(conn)
        for aid in asset_ids:
            conn.execute(
                """
                UPDATE assets
                SET usage_count = usage_count + 1,
                    last_used_at = ?,
                    last_used_run = ?
                WHERE id = ?
                """,
                (now_iso, run_seq, int(aid)),
            )
        conn.commit()


def search_catalog(
    *,
    query: str = "",
    asset_type: str = "",
    category: str = "",
    platform: str = "",
    shot_type: str = "",
    limit: int = 24,
    apply_cooldown: bool = True,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Search the 3 TB MAM SQLite catalog with relevance + 10-run cooldown ranking."""
    clauses: list[str] = []
    params: list[Any] = []
    if asset_type:
        atype = "broll" if asset_type.lower() in ("broll", "video", "clip") else "image"
        clauses.append("asset_type = ?")
        params.append(atype)
    if category:
        clauses.append("category = ?")
        params.append(category.strip().lower())
    if platform:
        clauses.append("source_platform = ?")
        params.append(platform.strip().lower())
    if shot_type:
        clauses.append("shot_type = ?")
        params.append(shot_type.strip().lower())

    sql = "SELECT * FROM assets"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)

    story_tokens = {t for t in re.split(r"[^a-z0-9]+", (query or "").lower()) if len(t) > 2}
    target_cat = category.strip().lower() if category else (
        classify_vault_category(query, kind="broll" if asset_type == "broll" else "image") if query else ""
    )

    with open_catalog(db_path) as conn:
        run_seq = get_current_run_seq(conn)
        rows = conn.execute(sql, params).fetchall()

    scored: list[tuple[float, dict[str, Any]]] = []
    for row in rows:
        item = _row_to_asset_dict(row)
        rel = float(score_index_entry(item, story_tokens, target_cat)) if (story_tokens or target_cat) else 1.0
        if story_tokens and rel <= 0.0:
            continue

        last_run = int(item.get("last_used_run") or 0)
        in_cooldown = bool(apply_cooldown and last_run > 0 and (run_seq - last_run) < COOLDOWN_RUNS)
        cooldown_penalty = -100.0 if in_cooldown else 0.0
        # Slight freshness bonus for unused/evergreen clips
        freshness = 1.5 if int(item.get("usage_count") or 0) == 0 else -0.25 * min(10, int(item.get("usage_count") or 0))
        final_score = rel + freshness + cooldown_penalty
        item["in_cooldown"] = in_cooldown
        item["rank_score"] = round(final_score, 2)
        scored.append((final_score, item))

    scored.sort(key=lambda pair: (pair[0], -int(pair[1].get("usage_count") or 0)), reverse=True)
    return [item for _, item in scored[: max(1, int(limit))]]


# ─── Google Drive API Authentication & Sharded Sync (100% Non-Blocking) ────

DRIVE_OAUTH_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/drive.file",
)


def _decode_b64_json(raw_b64: str) -> dict[str, Any] | None:
    s = (raw_b64 or "").strip()
    if not s:
        return None
    try:
        compact = "".join(s.split())
        pad = (-len(compact)) % 4
        decoded = base64.b64decode((compact + ("=" * pad)).encode("ascii")).decode("utf-8")
        parsed = json.loads(decoded)
        return parsed if isinstance(parsed, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _token_has_drive_scope(token_dict: dict[str, Any] | None) -> bool:
    if not isinstance(token_dict, dict):
        return False
    scopes = token_dict.get("scopes") or []
    if isinstance(scopes, str):
        scopes = scopes.split()
    return any(str(sc).strip() in DRIVE_OAUTH_SCOPES for sc in scopes)


def _load_user_drive_oauth_token() -> tuple[dict[str, Any] | None, str]:
    """Return ``(token_dict, source)`` for user OAuth Drive credentials.

    Priority:
      1. ``DRIVE_TOKEN_B64`` (env or ``config.DRIVE_TOKEN_B64``)
      2. ``YOUTUBE_TOKEN_B64`` (env or ``config.YOUTUBE_TOKEN_B64``) when it carries Drive scope
    """
    drive_b64 = (
        os.getenv("DRIVE_TOKEN_B64", "").strip()
        or getattr(config, "DRIVE_TOKEN_B64", "").strip()
    )
    if drive_b64:
        tok = _decode_b64_json(drive_b64)
        if tok and (tok.get("token") or tok.get("access_token") or tok.get("refresh_token")):
            return tok, "DRIVE_TOKEN_B64"
        logger.warning("Drive Vault: invalid DRIVE_TOKEN_B64")

    yt_b64 = (
        os.getenv("YOUTUBE_TOKEN_B64", "").strip()
        or getattr(config, "YOUTUBE_TOKEN_B64", "").strip()
    )
    if yt_b64:
        tok = _decode_b64_json(yt_b64)
        if tok and (tok.get("token") or tok.get("access_token") or tok.get("refresh_token")):
            if _token_has_drive_scope(tok):
                return tok, "YOUTUBE_TOKEN_B64"

    token_path = getattr(config, "YOUTUBE_TOKEN_JSON", None)
    if token_path and Path(token_path).is_file():
        try:
            tok = json.loads(Path(token_path).read_text(encoding="utf-8"))
            if isinstance(tok, dict) and (tok.get("token") or tok.get("access_token") or tok.get("refresh_token")):
                if _token_has_drive_scope(tok):
                    return tok, "token.json"
        except Exception:  # noqa: BLE001
            pass

    return None, ""


def has_drive_oauth_credentials() -> bool:
    """Return True when user OAuth Drive credentials (DRIVE_TOKEN_B64 or Drive-scoped YOUTUBE_TOKEN_B64) are present."""
    tok, _ = _load_user_drive_oauth_token()
    return tok is not None


def _decode_service_account_info() -> dict[str, Any] | None:
    raw_b64 = (
        os.getenv("GOOGLE_DRIVE_SERVICE_ACCOUNT_B64", "").strip()
        or getattr(config, "GOOGLE_DRIVE_SERVICE_ACCOUNT_B64", "").strip()
    )
    if not raw_b64:
        return None
    try:
        info = _decode_b64_json(raw_b64)
        if isinstance(info, dict) and info.get("client_email") and info.get("private_key"):
            return info
    except Exception as exc:  # noqa: BLE001
        logger.warning("Drive Vault: invalid GOOGLE_DRIVE_SERVICE_ACCOUNT_B64 (%s)", exc)
    return None


def drive_auth_mode() -> str:
    """Return ``'user_oauth'``, ``'service_account_readonly'``, or ``'unconfigured'``."""
    if has_drive_oauth_credentials():
        return "user_oauth"
    if _decode_service_account_info() is not None:
        return "service_account_readonly"
    return "unconfigured"


def is_drive_vault_configured() -> bool:
    return bool(
        has_drive_oauth_credentials()
        or os.getenv("GOOGLE_DRIVE_SERVICE_ACCOUNT_B64", "").strip()
        or getattr(config, "GOOGLE_DRIVE_SERVICE_ACCOUNT_B64", "").strip()
    )


def vault_status(db_path: Path | str | None = None) -> dict[str, Any]:
    """Return non-sensitive Drive Vault + 3 TB MAM catalog stats for Dashboard UI."""
    tok, tok_source = _load_user_drive_oauth_token()
    info = _decode_service_account_info()
    mode = drive_auth_mode()
    folder_id = (
        os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
        or getattr(config, "GOOGLE_DRIVE_FOLDER_ID", "").strip()
    )
    stats = catalog_storage_stats(db_path)
    return {
        "configured": is_drive_vault_configured(),
        "valid_json": bool(tok is not None or info is not None),
        "auth_mode": mode,
        "write_enabled": tok is not None,
        "oauth_source": tok_source or None,
        "service_account": info.get("client_email") if info else None,
        "folder_id": folder_id or VAULT_ROOT_NAME,
        "storage": stats,
    }


def _build_user_oauth_drive_credentials() -> tuple[Any | None, str]:
    """Build & auto-refresh Google Drive user OAuth credentials from DRIVE_TOKEN_B64 / YOUTUBE_TOKEN_B64."""
    tok, source = _load_user_drive_oauth_token()
    if not tok:
        return None, ""

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from core.youtube_uploader import (
        DRIVE_OAUTH_SCOPE,
        load_oauth_client_config,
        persist_env_file_tokens,
        persist_youtube_token_local,
        sync_render_env_tokens,
    )

    client_cfg = load_oauth_client_config() or {}
    client_id = str(tok.get("client_id") or client_cfg.get("client_id") or "").strip()
    client_secret = str(tok.get("client_secret") or client_cfg.get("client_secret") or "").strip()
    token_uri = str(
        tok.get("token_uri")
        or client_cfg.get("token_uri")
        or "https://oauth2.googleapis.com/token"
    ).strip()

    raw_scopes = tok.get("scopes")
    if isinstance(raw_scopes, str):
        scopes = [s for s in raw_scopes.split() if s]
    elif isinstance(raw_scopes, list) and raw_scopes:
        scopes = [str(s).strip() for s in raw_scopes if str(s).strip()]
    else:
        scopes = [DRIVE_OAUTH_SCOPE]
    if DRIVE_OAUTH_SCOPE not in scopes and "https://www.googleapis.com/auth/drive.file" not in scopes:
        scopes.append(DRIVE_OAUTH_SCOPE)

    access_token = str(tok.get("token") or tok.get("access_token") or "").strip() or None
    refresh_token = str(tok.get("refresh_token") or "").strip() or None

    expiry_dt = None
    raw_expiry = str(tok.get("expiry") or "").strip()
    if raw_expiry:
        try:
            iso = raw_expiry[:-1] + "+00:00" if raw_expiry.endswith("Z") else raw_expiry
            parsed_dt = datetime.fromisoformat(iso)
            if parsed_dt.tzinfo is not None:
                parsed_dt = parsed_dt.astimezone(timezone.utc).replace(tzinfo=None)
            expiry_dt = parsed_dt
        except ValueError:
            expiry_dt = None

    creds = Credentials(
        token=access_token,
        refresh_token=refresh_token,
        token_uri=token_uri,
        client_id=client_id or None,
        client_secret=client_secret or None,
        scopes=scopes,
        expiry=expiry_dt,
    )

    needs_refresh = (not creds.valid) or (creds.expired) or (not creds.token)
    if needs_refresh:
        if not creds.refresh_token:
            logger.warning("Drive Vault: OAuth token from %s has no refresh_token and is invalid.", source)
            return None, source
        from google.auth.exceptions import RefreshError

        try:
            creds.refresh(Request())
        except RefreshError as exc:
            logger.warning("Drive Vault: OAuth RefreshError from %s (reconnect required): %s", source, exc)
            return None, source
        refreshed_dict = {
            "token": creds.token,
            "refresh_token": creds.refresh_token,
            "token_uri": creds.token_uri or token_uri,
            "client_id": creds.client_id or client_id,
            "client_secret": creds.client_secret or client_secret,
            "scopes": list(creds.scopes or scopes),
        }
        if creds.expiry is not None:
            refreshed_dict["expiry"] = creds.expiry.isoformat() + "Z"
        try:
            has_yt = any("youtube" in str(s).lower() for s in (refreshed_dict.get("scopes") or []))
            if has_yt:
                tok_b64 = persist_youtube_token_local(refreshed_dict)
                persist_env_file_tokens(tok_b64, include_youtube=True, include_drive=True)
                sync_render_env_tokens(tok_b64, include_youtube=True, include_drive=True)
            else:
                tok_b64 = base64.b64encode(json.dumps(refreshed_dict, indent=2).encode("utf-8")).decode("ascii")
                os.environ["DRIVE_TOKEN_B64"] = tok_b64
                config.DRIVE_TOKEN_B64 = tok_b64
                persist_env_file_tokens(tok_b64, include_youtube=False, include_drive=True)
                sync_render_env_tokens(tok_b64, include_youtube=False, include_drive=True)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Drive Vault: refreshed OAuth token persistence skipped (%s)", exc)

    return creds, source


def _build_drive_service(*, write: bool = True):
    """Build Google Drive v3 API client.

    Uses the user's OAuth credentials (``DRIVE_TOKEN_B64`` / Drive-scoped ``YOUTUBE_TOKEN_B64``)
    as the primary auth source so uploads into ``FrontlineWatch_Vault`` use the user's own
    Drive storage quota (never hitting ``403 storageQuotaExceeded``).

    Falls back to ``GOOGLE_DRIVE_SERVICE_ACCOUNT_B64`` ONLY for read-only calls (``write=False``)
    when user OAuth credentials are completely absent.
    """
    from googleapiclient.discovery import build

    # 1. Primary: User OAuth credentials (supports both reads and writes with user's Drive quota)
    try:
        creds, source = _build_user_oauth_drive_credentials()
        if creds is not None:
            return build("drive", "v3", credentials=creds, cache_discovery=False)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Drive Vault: user OAuth Drive client init failed (%s)", exc)

    # 2. Fallback: Service Account ONLY for read-only operations when user OAuth is absent
    info = _decode_service_account_info()
    if not info:
        return None

    if write:
        logger.warning(
            "Drive Vault: skipping write with Service Account to prevent 403 storageQuotaExceeded. "
            "Authorize Google Drive OAuth via 'Drive: Connect' or 'python scripts/auto_provision.py' "
            "to populate DRIVE_TOKEN_B64."
        )
        return None

    try:
        from google.oauth2 import service_account

        creds = service_account.Credentials.from_service_account_info(
            info,
            scopes=["https://www.googleapis.com/auth/drive.readonly"],
        )
        return build("drive", "v3", credentials=creds, cache_discovery=False)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Drive Vault: read-only Service Account client init failed (%s)", exc)
        return None


def _find_or_create_folder(service, name: str, parent_id: str | None = None) -> str:
    safe_name = name.replace("'", "\\'")
    q = f"mimeType = 'application/vnd.google-apps.folder' and name = '{safe_name}' and trashed = false"
    if parent_id:
        q += f" and '{parent_id}' in parents"
    res = service.files().list(q=q, spaces="drive", fields="files(id, name)", pageSize=5).execute()
    files = res.get("files") or []
    if files:
        return str(files[0]["id"])
    body: dict[str, Any] = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
    if parent_id:
        body["parents"] = [parent_id]
    created = service.files().create(body=body, fields="id").execute()
    return str(created["id"])


def ensure_vault_structure(service) -> dict[str, Any]:
    """Ensure ``FrontlineWatch_Vault`` + ``broll_vault/`` & ``image_vault/`` category folders exist."""
    root_id = (
        os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
        or getattr(config, "GOOGLE_DRIVE_FOLDER_ID", "").strip()
    )
    if not root_id:
        root_id = _find_or_create_folder(service, VAULT_ROOT_NAME, None)

    broll_id = _find_or_create_folder(service, "broll_vault", root_id)
    image_id = _find_or_create_folder(service, "image_vault", root_id)

    broll_cats = {cat: _find_or_create_folder(service, cat, broll_id) for cat in BROLL_SUBFOLDERS}
    image_cats = {cat: _find_or_create_folder(service, cat, image_id) for cat in IMAGE_SUBFOLDERS}

    return {
        "root_id": root_id,
        "broll_id": broll_id,
        "image_id": image_id,
        "broll_cats": broll_cats,
        "image_cats": image_cats,
    }


def ensure_sharded_folder(service, folders: dict[str, Any], *, asset_type: str, category: str, shard: str) -> str:
    """Resolve ``broll_vault/{category}/{YYYY-QN}/`` or ``image_vault/{category}/{region_or_shard}/``."""
    cat_map = folders["broll_cats"] if asset_type == "broll" else folders["image_cats"]
    parent_cat_id = cat_map.get(category) or next(iter(cat_map.values()))
    return _find_or_create_folder(service, shard, parent_cat_id)


def _sync_catalog_from_drive(service, root_id: str, db_path: Path | None = None) -> tuple[Path, str | None]:
    local_db = db_path or _LOCAL_CATALOG_PATH
    q = f"name = '{CATALOG_GZ_FILENAME}' and '{root_id}' in parents and trashed = false"
    res = service.files().list(q=q, spaces="drive", fields="files(id, name)", pageSize=2).execute()
    files = res.get("files") or []
    if not files:
        with open_catalog(local_db):
            pass
        return local_db, None
    file_id = str(files[0]["id"])
    gz_tmp = local_db.with_suffix(".sqlite.gz")
    if _download_drive_file(service, file_id, gz_tmp):
        try:
            import_catalog_gz(gz_tmp, local_db)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Drive Vault: failed to decompress catalog (%s)", exc)
    return local_db, file_id


_LAST_CATALOG_SYNC_TS: float = 0.0


def ensure_catalog_synced(
    *,
    ttl_s: float = 60.0,
    force: bool = False,
    db_path: Path | None = None,
) -> Path:
    """Hydrate local ``vault_catalog.sqlite`` from Google Drive ``vault_catalog.sqlite.gz`` (TTL-cached, non-blocking)."""
    global _LAST_CATALOG_SYNC_TS
    target = db_path or _LOCAL_CATALOG_PATH
    now = time.monotonic()
    if not force and target.is_file() and (now - _LAST_CATALOG_SYNC_TS) < float(ttl_s):
        return target
    if not is_drive_vault_configured():
        return target
    try:
        service = _build_drive_service(write=False)
        if service is None:
            return target
        root_id = (
            os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
            or getattr(config, "GOOGLE_DRIVE_FOLDER_ID", "").strip()
        )
        if not root_id:
            q_root = f"mimeType = 'application/vnd.google-apps.folder' and name = '{VAULT_ROOT_NAME}' and trashed = false"
            res_root = service.files().list(q=q_root, spaces="drive", fields="files(id, name)", pageSize=2).execute()
            roots = res_root.get("files") or []
            if not roots:
                return target
            root_id = str(roots[0]["id"])
        _sync_catalog_from_drive(service, root_id, db_path=target)
        _LAST_CATALOG_SYNC_TS = time.monotonic()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Drive Vault: ensure_catalog_synced skipped (%s)", exc)
    return target


def _push_catalog_to_drive(service, root_id: str, file_id: str | None, db_path: Path | None = None) -> str:
    from googleapiclient.http import MediaFileUpload

    gz_path = export_catalog_gz(db_path)
    media = MediaFileUpload(str(gz_path), mimetype="application/gzip", resumable=False)
    if file_id:
        service.files().update(fileId=file_id, media_body=media).execute()
        return file_id
    created = (
        service.files()
        .create(body={"name": CATALOG_GZ_FILENAME, "parents": [root_id]}, media_body=media, fields="id")
        .execute()
    )
    return str(created["id"])


def _load_vault_index(service, root_id: str) -> tuple[dict[str, Any], str | None]:
    """Backward-compatible wrapper returning dict view from SQLite catalog (or legacy JSON)."""
    local_db, _ = _sync_catalog_from_drive(service, root_id)
    broll = search_catalog(asset_type="broll", limit=500, apply_cooldown=False, db_path=local_db)
    images = search_catalog(asset_type="image", limit=500, apply_cooldown=False, db_path=local_db)
    return (
        {
            "broll": [{"id": x.get("drive_file_id"), "name": x.get("filename"), "category": x.get("category"), "tags": x.get("tags")} for x in broll],
            "images": [{"id": x.get("drive_file_id"), "name": x.get("filename"), "category": x.get("category"), "tags": x.get("tags")} for x in images],
        },
        None,
    )


def _download_drive_file(service, file_id: str, dest: Path) -> bool:
    try:
        from googleapiclient.http import MediaIoBaseDownload

        dest.parent.mkdir(parents=True, exist_ok=True)
        request = service.files().get_media(fileId=file_id)
        with dest.open("wb") as fh:
            downloader = MediaIoBaseDownload(fh, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()
        return dest.is_file() and dest.stat().st_size > 100
    except Exception as exc:  # noqa: BLE001
        logger.debug("Drive Vault: download failed for %s (%s)", file_id, exc)
        return False


def upload_asset_to_vault(
    local_file: Path | str,
    *,
    asset_type: str = "broll",
    category: str = "",
    entity: str = "GLOBAL",
    subject: str = "SCENE",
    shot_type: str = "wide",
    source_platform: str = "official",
    source_url: str = "",
    entities: list[str] | None = None,
    tags: list[str] | None = None,
    duration_sec: float = 0.0,
    evergreen: bool = True,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Deduplicate by SHA-256, enforce 2,850 GB cap, apply broadcast filename, register in SQLite & upload to sharded Drive folder."""
    src = Path(local_file)
    if not src.is_file():
        return {"ok": False, "error": f"File not found: {src}"}

    atype = "broll" if asset_type in ("broll", "video", "clip") else "image"
    cat = category or classify_vault_category(f"{entity} {subject} {' '.join(tags or [])}", kind=atype)
    ext = src.suffix.lstrip(".").lower() or ("mp4" if atype == "broll" else "jpg")
    sha = compute_sha256(src)
    size_mb = src.stat().st_size / (1024.0 * 1024.0)
    shard = current_quarter_shard() if atype == "broll" else infer_region_shard(f"{entity} {subject} {' '.join(tags or [])}")

    with open_catalog(db_path) as conn:
        cnt_row = conn.execute("SELECT COUNT(*) AS c FROM assets WHERE category = ?", (cat,)).fetchone()
        seq = int(cnt_row["c"] or 0) + 1

    bcast_name = build_broadcast_filename(cat, entity, subject, shot_type=shot_type, seq=seq, ext=ext)

    # First check dedup + 2,850 GB cap locally before hitting Drive network
    reg = register_catalog_asset(
        filename=bcast_name,
        asset_type=atype,
        category=cat,
        sha256=sha,
        size_mb=size_mb,
        source_platform=source_platform,
        source_url=source_url,
        shard=shard,
        entities=entities or [entity],
        tags=tags or [cat, entity.lower(), subject.lower()],
        shot_type=shot_type,
        duration_sec=duration_sec,
        evergreen=evergreen,
        local_path=str(src),
        db_path=db_path,
    )
    if not reg.get("inserted"):
        return reg

    # Upload to sharded Drive folder when user OAuth Drive credentials are configured (non-blocking)
    if is_drive_vault_configured():
        service = _build_drive_service(write=True)
        if service is not None:
            try:
                from googleapiclient.http import MediaFileUpload

                folders = ensure_vault_structure(service)
                _, cat_file_id = _sync_catalog_from_drive(service, folders["root_id"], db_path=Path(db_path) if db_path else None)
                shard_folder_id = ensure_sharded_folder(service, folders, asset_type=atype, category=cat, shard=shard)
                mime = "video/mp4" if atype == "broll" else ("image/png" if ext == "png" else "image/jpeg")
                media = MediaFileUpload(str(src), mimetype=mime, resumable=True)
                created = (
                    service.files()
                    .create(body={"name": bcast_name, "parents": [shard_folder_id]}, media_body=media, fields="id")
                    .execute()
                )
                drive_id = str(created["id"])
                with open_catalog(db_path) as conn:
                    conn.execute("UPDATE assets SET drive_file_id = ? WHERE sha256 = ?", (drive_id, sha))
                    conn.commit()
                reg["asset"]["drive_file_id"] = drive_id
                _push_catalog_to_drive(service, folders["root_id"], cat_file_id, db_path=Path(db_path) if db_path else None)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Drive Vault: upload skipped (%s); asset still indexed locally.", exc)

    return reg


def pull_matching_assets(
    story_text: str,
    *,
    max_broll: int = 4,
    max_images: int = 9,
    broll_dest_root: Path | None = None,
    image_dest_root: Path | None = None,
) -> dict[str, Any]:
    """Selectively download ONLY the top cooldown-ranked 3-4 B-roll clips & 6-9 images for a story."""
    if not is_drive_vault_configured():
        logger.warning("Drive Vault: no DRIVE_TOKEN_B64 / Drive credentials set — skipping Drive sync (non-blocking).")
        return {"ok": False, "skipped": True, "broll": [], "images": []}

    can_write = has_drive_oauth_credentials()
    service = _build_drive_service(write=False)
    if service is None:
        return {"ok": False, "skipped": True, "broll": [], "images": []}

    try:
        root_id = (
            os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
            or getattr(config, "GOOGLE_DRIVE_FOLDER_ID", "").strip()
        )
        if can_write:
            folders = ensure_vault_structure(service)
            root_id = folders["root_id"]
        elif not root_id:
            q_root = f"mimeType = 'application/vnd.google-apps.folder' and name = '{VAULT_ROOT_NAME}' and trashed = false"
            res_root = service.files().list(q=q_root, spaces="drive", fields="files(id, name)", pageSize=2).execute()
            roots = res_root.get("files") or []
            if not roots:
                return {"ok": False, "skipped": True, "broll": [], "images": []}
            root_id = str(roots[0]["id"])
        local_db, cat_file_id = _sync_catalog_from_drive(service, root_id)
        advance_run_seq(local_db)

        broll_root = broll_dest_root or (_REPO_ROOT / "broll_vault")
        image_root = image_dest_root or (_REPO_ROOT / "data" / "vault_images")

        broll_hits = search_catalog(query=story_text, asset_type="broll", limit=max_broll, apply_cooldown=True, db_path=local_db)
        image_hits = search_catalog(query=story_text, asset_type="image", limit=max_images, apply_cooldown=True, db_path=local_db)

        pulled_broll: list[str] = []
        used_ids: list[int] = []
        for entry in broll_hits:
            fid = str(entry.get("drive_file_id") or "")
            name = Path(str(entry.get("filename") or "clip.mp4")).name
            cat = str(entry.get("category") or "military_air")
            dest = broll_root / cat / name
            if dest.is_file() and dest.stat().st_size > 2048:
                pulled_broll.append(str(dest))
                used_ids.append(int(entry["id"]))
                continue
            if fid and _download_drive_file(service, fid, dest):
                pulled_broll.append(str(dest))
                used_ids.append(int(entry["id"]))

        pulled_images: list[str] = []
        for entry in image_hits:
            fid = str(entry.get("drive_file_id") or "")
            name = Path(str(entry.get("filename") or "img.jpg")).name
            cat = str(entry.get("category") or "leaders")
            dest = image_root / cat / name
            if dest.is_file() and dest.stat().st_size > 2048:
                pulled_images.append(str(dest))
                used_ids.append(int(entry["id"]))
                continue
            if fid and _download_drive_file(service, fid, dest):
                pulled_images.append(str(dest))
                used_ids.append(int(entry["id"]))

        if used_ids:
            mark_assets_used(used_ids, db_path=local_db)
            if can_write:
                _push_catalog_to_drive(service, root_id, cat_file_id, db_path=local_db)

        logger.info("Drive Vault: pulled %d B-roll clip(s) and %d image(s).", len(pulled_broll), len(pulled_images))
        return {"ok": True, "skipped": False, "broll": pulled_broll, "images": pulled_images}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Drive Vault: pull_matching_assets failed safely (%s)", exc)
        return {"ok": False, "skipped": True, "error": str(exc), "broll": [], "images": []}


def push_new_images(
    image_paths: list[Path | str],
    *,
    story_text: str = "",
    max_upload: int = 8,
) -> dict[str, Any]:
    """Upload newly scraped clean images into sharded ``image_vault/{cat}/{region}/`` & update SQLite catalog."""
    if not is_drive_vault_configured():
        return {"ok": False, "skipped": True, "uploaded": 0}

    uploaded = 0
    tags = sorted({t for t in re.split(r"[^a-z0-9]+", (story_text or "").lower()) if len(t) > 3})[:8]
    cat = classify_vault_category(story_text, kind="image")
    entity = tags[0] if tags else "GLOBAL"

    for raw_p in image_paths:
        if uploaded >= max_upload:
            break
        p = Path(raw_p)
        if not p.is_file() or p.stat().st_size < 15_000 or p.stat().st_size > 12 * 1024 * 1024:
            continue
        res = upload_asset_to_vault(
            p,
            asset_type="image",
            category=cat,
            entity=entity,
            subject=p.stem[:20],
            shot_type="wide",
            source_platform="official",
            tags=tags,
        )
        if res.get("inserted"):
            uploaded += 1
        elif res.get("cap_blocked"):
            break

    return {"ok": True, "skipped": False, "uploaded": uploaded}


def push_new_event_clips(
    clip_entries: list[dict[str, Any]],
    *,
    story_text: str = "",
    max_upload: int = 3,
    trusted_only: bool = True,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Archive verified real news event MP4 clips into ``broll_vault/{category}/{YYYY-QN}/`` for future reuse.

    When ``trusted_only=True`` (default), only clips from verified news broadcasters
    (``is_trusted=True``) are archived so sensational/text-card channels never pollute
    the permanent Drive Vault library.
    """
    if not is_drive_vault_configured():
        return {"ok": False, "skipped": True, "uploaded": 0, "skipped_untrusted": 0}

    uploaded = 0
    skipped_untrusted = 0
    for entry in clip_entries or []:
        if uploaded >= max_upload:
            break
        if not isinstance(entry, dict):
            continue
        if trusted_only and not entry.get("is_trusted"):
            skipped_untrusted += 1
            continue
        p = Path(str(entry.get("path") or ""))
        if not p.is_file() or p.stat().st_size < 30_000 or p.stat().st_size > 50 * 1024 * 1024:
            continue
        clip_title = str(entry.get("title") or "").strip()
        story_title = str(entry.get("story_title") or story_text or "").strip()
        blob = f"{clip_title} {story_title}".strip()
        cat = classify_vault_category(blob, kind="broll")
        raw_entities = [str(e).strip() for e in (entry.get("entities") or []) if str(e).strip()]
        tags = sorted({t for t in re.split(r"[^a-z0-9]+", blob.lower()) if len(t) > 3})[:10]
        entity = raw_entities[0] if raw_entities else (tags[0] if tags else "GLOBAL")
        subject = clip_title[:26] or p.stem[:26]
        res = upload_asset_to_vault(
            p,
            asset_type="broll",
            category=cat,
            entity=entity,
            subject=subject,
            shot_type="wide",
            source_platform="official",
            entities=raw_entities or [entity],
            tags=tags or [cat, entity.lower()],
            duration_sec=float(entry.get("duration_sec") or 4.0),
            evergreen=False,
            db_path=db_path,
        )
        if res.get("inserted"):
            uploaded += 1
        elif res.get("cap_blocked"):
            break

    logger.info(
        "Drive Vault: archived %d trusted event clip(s) (skipped_untrusted=%d).",
        uploaded,
        skipped_untrusted,
    )
    return {
        "ok": True,
        "skipped": False,
        "uploaded": uploaded,
        "skipped_untrusted": skipped_untrusted,
    }


def push_rendered_video(
    video_path: Path | str,
    *,
    title: str = "",
) -> dict[str, Any]:
    """Non-blocking upload of a finished rendered MP4 into ``FrontlineWatch_Vault/rendered_videos/``."""
    src = Path(video_path)
    if not src.is_file() or src.stat().st_size < 100_000:
        return {"ok": False, "skipped": True, "reason": "missing_or_tiny_video"}
    if not is_drive_vault_configured():
        return {"ok": False, "skipped": True, "reason": "vault_unconfigured"}

    service = _build_drive_service(write=True)
    if service is None:
        return {"ok": False, "skipped": True, "reason": "drive_service_unavailable"}

    try:
        from googleapiclient.http import MediaFileUpload

        root_id = (
            os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
            or getattr(config, "GOOGLE_DRIVE_FOLDER_ID", "").strip()
            or _find_or_create_folder(service, VAULT_ROOT_NAME, None)
        )
        rendered_folder_id = _find_or_create_folder(service, "rendered_videos", root_id)
        safe_stem = _slug_token(title or src.stem, "FRONTLINE_VIDEO", 48)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
        remote_name = f"{ts}__{safe_stem}.mp4"
        media = MediaFileUpload(str(src), mimetype="video/mp4", resumable=True)
        created = (
            service.files()
            .create(body={"name": remote_name, "parents": [rendered_folder_id]}, media_body=media, fields="id")
            .execute()
        )
        logger.info("Drive Vault: archived rendered MP4 %s (id=%s)", remote_name, created.get("id"))
        return {"ok": True, "skipped": False, "file_id": str(created.get("id") or ""), "name": remote_name}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Drive Vault: rendered video archive skipped (non-blocking): %s", exc)
        return {"ok": False, "skipped": True, "error": str(exc)}


def pull_rendered_videos_for_livestream(
    dest_dir: Path | str,
    *,
    max_videos: int = 12,
) -> list[Path]:
    """Pull up to ``max_videos`` latest rendered ``.mp4`` files from ``FrontlineWatch_Vault`` for 24/7 Live Loop.

    100% non-blocking: returns ``[]`` if Drive Vault is unconfigured, empty, or unreachable.
    """
    if not is_drive_vault_configured():
        return []

    service = _build_drive_service(write=False)
    if service is None:
        return []

    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    limit = max(1, min(20, int(max_videos)))

    try:
        root_id = (
            os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
            or getattr(config, "GOOGLE_DRIVE_FOLDER_ID", "").strip()
        )
        if not root_id:
            q_root = f"mimeType = 'application/vnd.google-apps.folder' and name = '{VAULT_ROOT_NAME}' and trashed = false"
            res_root = service.files().list(q=q_root, spaces="drive", fields="files(id, name)", pageSize=2).execute()
            roots = res_root.get("files") or []
            if not roots:
                return []
            root_id = str(roots[0]["id"])

        # Prefer FrontlineWatch_Vault/rendered_videos/, then fall back to MP4s directly in root_id
        candidate_files: list[dict[str, Any]] = []
        q_rv = f"mimeType = 'application/vnd.google-apps.folder' and name = 'rendered_videos' and '{root_id}' in parents and trashed = false"
        rv_res = service.files().list(q=q_rv, spaces="drive", fields="files(id)", pageSize=2).execute()
        rv_folders = rv_res.get("files") or []
        search_parent_ids = [str(rv_folders[0]["id"])] if rv_folders else []
        search_parent_ids.append(root_id)

        seen_ids: set[str] = set()
        for parent_id in search_parent_ids:
            if len(candidate_files) >= limit:
                break
            q_mp4 = (
                f"'{parent_id}' in parents and trashed = false and "
                "(mimeType = 'video/mp4' or name contains '.mp4')"
            )
            res = (
                service.files()
                .list(
                    q=q_mp4,
                    spaces="drive",
                    orderBy="modifiedTime desc",
                    fields="files(id, name, size)",
                    pageSize=limit,
                )
                .execute()
            )
            for item in res.get("files") or []:
                fid = str(item.get("id") or "")
                fname = str(item.get("name") or "")
                if not fid or fid in seen_ids or not fname.lower().endswith(".mp4"):
                    continue
                if fname.lower().endswith("_raw.mp4"):
                    continue
                seen_ids.add(fid)
                candidate_files.append(item)
                if len(candidate_files) >= limit:
                    break

        downloaded: list[Path] = []
        for idx, item in enumerate(candidate_files, 1):
            fid = str(item["id"])
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(str(item["name"])).name)
            dest = out_dir / f"vault_{idx:02d}_{safe_name}"
            if _download_drive_file(service, fid, dest) and dest.stat().st_size > 100_000:
                downloaded.append(dest)

        logger.info("Drive Vault livestream pull: %d MP4 file(s) ready.", len(downloaded))
        return downloaded
    except Exception as exc:  # noqa: BLE001
        logger.warning("Drive Vault livestream pull skipped (non-blocking): %s", exc)
        return []


YOUTUBE_PUBLISHED_FOLDER = "youtube_published"


def push_published_youtube_video(
    video_path: Path | str,
    *,
    video_id: str,
    title: str = "",
    sequence_prefix: str = "",
) -> dict[str, Any]:
    """Upload a public YouTube-verified MP4 into ``FrontlineWatch_Vault/youtube_published/`` (deduped by video_id)."""
    src = Path(video_path)
    vid = re.sub(r"[^A-Za-z0-9_-]", "", str(video_id or "").strip())
    if not vid or not src.is_file() or src.stat().st_size < 100_000:
        return {"ok": False, "skipped": True, "reason": "invalid_video_or_id"}
    if not is_drive_vault_configured():
        return {"ok": False, "skipped": True, "reason": "vault_unconfigured"}

    service = _build_drive_service(write=True)
    if service is None:
        return {"ok": False, "skipped": True, "reason": "drive_service_unavailable"}

    try:
        from googleapiclient.http import MediaFileUpload

        root_id = (
            os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
            or getattr(config, "GOOGLE_DRIVE_FOLDER_ID", "").strip()
            or _find_or_create_folder(service, VAULT_ROOT_NAME, None)
        )
        pub_folder_id = _find_or_create_folder(service, YOUTUBE_PUBLISHED_FOLDER, root_id)

        q_exists = (
            f"'{pub_folder_id}' in parents and trashed = false and name contains '{vid}'"
        )
        existing = (
            service.files().list(q=q_exists, spaces="drive", fields="files(id, name)", pageSize=1).execute()
        ).get("files") or []
        if existing:
            return {
                "ok": True,
                "skipped": True,
                "reason": "already_exists",
                "file_id": str(existing[0].get("id") or ""),
                "name": str(existing[0].get("name") or ""),
            }

        safe_stem = _slug_token(title or src.stem, "FRONTLINE_VIDEO", 48)
        prefix = sequence_prefix or f"{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M')}_"
        remote_name = f"{prefix}{vid}__{safe_stem}.mp4"
        media = MediaFileUpload(str(src), mimetype="video/mp4", resumable=True)
        created = (
            service.files()
            .create(body={"name": remote_name, "parents": [pub_folder_id]}, media_body=media, fields="id")
            .execute()
        )
        logger.info("Drive Vault: archived published YouTube MP4 %s (id=%s)", remote_name, created.get("id"))
        return {"ok": True, "skipped": False, "file_id": str(created.get("id") or ""), "name": remote_name}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Drive Vault: published YouTube MP4 upload skipped (non-blocking): %s", exc)
        return {"ok": False, "skipped": True, "error": str(exc)}


def pull_published_youtube_videos_for_livestream(
    dest_dir: Path | str,
    *,
    max_videos: int = 20,
) -> list[Path]:
    """Pull up to ``max_videos`` clean public YouTube MP4s from ``FrontlineWatch_Vault/youtube_published/``."""
    if not is_drive_vault_configured():
        return []

    service = _build_drive_service(write=False)
    if service is None:
        return []

    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    limit = max(1, min(30, int(max_videos)))

    try:
        root_id = (
            os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
            or getattr(config, "GOOGLE_DRIVE_FOLDER_ID", "").strip()
        )
        if not root_id:
            q_root = f"mimeType = 'application/vnd.google-apps.folder' and name = '{VAULT_ROOT_NAME}' and trashed = false"
            roots = (service.files().list(q=q_root, spaces="drive", fields="files(id)", pageSize=1).execute()).get("files") or []
            if not roots:
                return []
            root_id = str(roots[0]["id"])

        q_pub = (
            f"mimeType = 'application/vnd.google-apps.folder' and name = '{YOUTUBE_PUBLISHED_FOLDER}' "
            f"and '{root_id}' in parents and trashed = false"
        )
        pub_folders = (service.files().list(q=q_pub, spaces="drive", fields="files(id)", pageSize=1).execute()).get("files") or []
        if not pub_folders:
            return []
        pub_folder_id = str(pub_folders[0]["id"])

        q_mp4 = f"'{pub_folder_id}' in parents and trashed = false and (mimeType = 'video/mp4' or name contains '.mp4')"
        res = (
            service.files()
            .list(q=q_mp4, spaces="drive", orderBy="modifiedTime desc", fields="files(id, name, size)", pageSize=limit)
            .execute()
        )
        downloaded: list[Path] = []
        for idx, item in enumerate(res.get("files") or [], 1):
            fid = str(item.get("id") or "")
            fname = str(item.get("name") or "")
            if not fid or not fname.lower().endswith(".mp4"):
                continue
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(fname).name)
            dest = out_dir / f"pub_{idx:02d}_{safe_name}"
            if _download_drive_file(service, fid, dest) and dest.stat().st_size > 100_000:
                downloaded.append(dest)
        logger.info("Drive Vault youtube_published pull: %d MP4 file(s) ready.", len(downloaded))
        return downloaded
    except Exception as exc:  # noqa: BLE001
        logger.warning("Drive Vault youtube_published pull skipped (non-blocking): %s", exc)
        return []


if __name__ == "__main__":
    print(json.dumps(vault_status(), indent=2))
