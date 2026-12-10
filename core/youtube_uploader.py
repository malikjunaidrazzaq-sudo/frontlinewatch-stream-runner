"""
YouTube Data API v3 — OAuth desktop flow; credentials.json / token.json in project root.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

_SYS_ROOT = Path(__file__).resolve().parents[1]
if str(_SYS_ROOT) not in sys.path:
    sys.path.insert(0, str(_SYS_ROOT))
import config  # noqa: E402

logger = logging.getLogger(__name__)

DEFAULT_OAUTH_REDIRECT_URI = "https://frontlinewatch-studio.onrender.com/api/youtube/oauth/callback"
DRIVE_YOUTUBE_TOKEN_FILENAME = "youtube_oauth_token.json"
TMP_YOUTUBE_TOKEN_PATH = Path(tempfile.gettempdir()) / "youtube_token.json"

DRIVE_OAUTH_SCOPE = "https://www.googleapis.com/auth/drive"

# Drive OAuth must stay decoupled from YouTube Brand Account OAuth:
# Google rejects Brand Accounts with "Service unavailable for your account"
# when Drive scope is requested in the same consent transaction as YouTube scopes.
DRIVE_ONLY_SCOPES = [
    DRIVE_OAUTH_SCOPE,
]

WEB_OAUTH_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

UNIFIED_OAUTH_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    DRIVE_OAUTH_SCOPE,
]

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    # Playlists (Threads tab — create playlist + add episodes).
    "https://www.googleapis.com/auth/youtube.force-ssl",
    DRIVE_OAUTH_SCOPE,
]

_VALID_PRIVACY = frozenset({"public", "unlisted", "private"})

REAUTH_GUIDE = (
    "YouTube OAuth token expired or missing. Tap 'YT: Connect' in the top bar to "
    "re-authorize in 1 tap (automatically refreshes YOUTUBE_TOKEN_B64 in Render & GitHub Actions)."
)

# Short cache for verified-good OAuth refresh checks (avoids hitting Google OAuth every 8s poll)
# Maps token_mtime_key -> (monotonic_ts, valid, error, channel_title, channel_id)
_AUTH_VERIFY_CACHE: dict[str, tuple[float, bool, str | None, str | None, str | None]] = {}
_AUTH_VERIFY_TTL_S = 60.0


class YouTubeAuthError(RuntimeError):
    """Raised when YouTube OAuth credentials are missing, expired, or revoked in headless mode."""


class YouTubeUploadError(RuntimeError):
    """Raised when the YouTube Data API rejects an upload with an actionable API error."""


def _is_headless_env() -> bool:
    if os.getenv("FRONTLINE_HEADLESS", "").strip() == "1":
        return True
    if os.getenv("GITHUB_ACTIONS", "").strip().lower() == "true":
        return True
    if os.getenv("RENDER", "").strip().lower() == "true":
        return True
    if os.name != "nt" and not os.getenv("DISPLAY", "").strip():
        return True
    return False


def _format_youtube_api_error(exc: Exception) -> str:
    """Turn Google HttpError / RefreshError exceptions into concise, actionable messages."""
    raw = str(exc or "").strip()
    low = raw.lower()
    if "invalid_grant" in low or "token has been expired or revoked" in low:
        return f"YouTube OAuth token expired or revoked (invalid_grant). {REAUTH_GUIDE}"
    if "invalid_client" in low or "unauthorized_client" in low:
        return "YouTube OAuth client secret mismatch (invalid_client). Re-check YOUTUBE_CLIENT_SECRET_B64."
    # Extract structured Google API error JSON if present (HttpError)
    content = getattr(exc, "content", None)
    if content:
        try:
            payload = json.loads(content.decode("utf-8", errors="replace") if isinstance(content, (bytes, bytearray)) else str(content))
            err = payload.get("error") or {}
            msg = str(err.get("message") or "").strip()
            reasons = [str(e.get("reason") or "") for e in (err.get("errors") or []) if isinstance(e, dict)]
            reason_str = ", ".join(r for r in reasons if r)
            status_code = getattr(getattr(exc, "resp", None), "status", "")
            if msg:
                prefix = f"YouTube API HTTP {status_code}" if status_code else "YouTube API error"
                return f"{prefix} ({reason_str}): {msg}" if reason_str else f"{prefix}: {msg}"
        except Exception:  # noqa: BLE001
            pass
    if "quotaexceeded" in low:
        return "YouTube API daily upload quota exceeded. Try again after quota reset (midnight Pacific)."
    if "uploadlimitexceeded" in low:
        return "YouTube channel daily upload limit reached. Try again in 24 hours."
    return raw or exc.__class__.__name__


def normalize_privacy_status(value: str | None, *, default: str | None = None) -> str:
    """Return a YouTube-safe privacyStatus value."""
    raw = str(value or default or config.YOUTUBE_PRIVACY_STATUS or "public").strip().lower()
    if raw not in _VALID_PRIVACY:
        raise ValueError(f"Invalid privacy status {value!r} — use public, unlisted, or private.")
    return raw


def format_publish_at_rfc3339(value: datetime) -> str:
    """Format a UTC datetime for YouTube ``status.publishAt``."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def get_oauth_redirect_uri() -> str:
    """Return the Web Application OAuth callback redirect URI."""
    return (
        os.getenv("YOUTUBE_OAUTH_REDIRECT_URI", "").strip()
        or getattr(config, "YOUTUBE_OAUTH_REDIRECT_URI", "").strip()
        or DEFAULT_OAUTH_REDIRECT_URI
    )


def load_oauth_client_config(raw_b64: str | None = None) -> dict[str, Any] | None:
    """Load Web Application or Installed OAuth client credentials from YOUTUBE_CLIENT_SECRET_B64 or disk.

    Supports both ``{"web": {...}}`` and ``{"installed": {...}}`` (and flat dict) root shapes:
    ``cfg = raw.get("web") or raw.get("installed") or raw``.
    """
    raw_dict: dict[str, Any] | None = None

    sec_b64 = (
        (raw_b64 or "").strip()
        or os.getenv("YOUTUBE_CLIENT_SECRET_B64", "").strip()
        or getattr(config, "YOUTUBE_CLIENT_SECRET_B64", "").strip()
    )
    if sec_b64:
        try:
            compact = "".join(sec_b64.split())
            pad = (-len(compact)) % 4
            decoded = base64.b64decode((compact + ("=" * pad)).encode("ascii")).decode("utf-8")
            parsed = json.loads(decoded)
            if isinstance(parsed, dict):
                raw_dict = parsed
        except Exception as exc:  # noqa: BLE001
            logger.warning("YouTube OAuth: invalid YOUTUBE_CLIENT_SECRET_B64 (%s)", exc)

    if raw_dict is None and not raw_b64:
        for candidate in (
            getattr(config, "YOUTUBE_CLIENT_SECRET_JSON", Path()),
            getattr(config, "YOUTUBE_CREDENTIALS_JSON", Path()),
        ):
            try:
                if candidate and candidate.is_file():
                    parsed = json.loads(candidate.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict):
                        raw_dict = parsed
                        break
            except Exception:  # noqa: BLE001
                continue

    if isinstance(raw_dict, dict):
        client_type = (
            "web"
            if isinstance(raw_dict.get("web"), dict)
            else ("installed" if isinstance(raw_dict.get("installed"), dict) else "flat")
        )
        cfg = raw_dict.get("web") or raw_dict.get("installed") or raw_dict
        if isinstance(cfg, dict) and cfg.get("client_id") and cfg.get("client_secret"):
            return {
                "client_type": client_type,
                "client_id": str(cfg["client_id"]).strip(),
                "client_secret": str(cfg["client_secret"]).strip(),
                "auth_uri": str(cfg.get("auth_uri") or "https://accounts.google.com/o/oauth2/auth").strip(),
                "token_uri": str(cfg.get("token_uri") or "https://oauth2.googleapis.com/token").strip(),
                "redirect_uris": list(cfg.get("redirect_uris") or []),
            }

    if raw_b64:
        return None

    cid = (os.getenv("YOUTUBE_CLIENT_ID", "").strip() or getattr(config, "YOUTUBE_CLIENT_ID", "").strip())
    csec = (os.getenv("YOUTUBE_CLIENT_SECRET", "").strip() or getattr(config, "YOUTUBE_CLIENT_SECRET", "").strip())
    if cid and csec:
        return {
            "client_type": "web",
            "client_id": cid,
            "client_secret": csec,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [get_oauth_redirect_uri()],
        }
    return None


def _normalize_token_dict(token_dict: dict[str, Any]) -> dict[str, Any]:
    """Ensure token payload carries the complete OAuth fields required by google-auth."""
    client = load_oauth_client_config() or {}
    scopes = token_dict.get("scopes")
    if not isinstance(scopes, list) or not scopes:
        scopes = list(WEB_OAUTH_SCOPES)
    out: dict[str, Any] = {
        "token": str(token_dict.get("token") or token_dict.get("access_token") or "").strip(),
        "refresh_token": str(token_dict.get("refresh_token") or "").strip(),
        "token_uri": str(
            token_dict.get("token_uri")
            or client.get("token_uri")
            or "https://oauth2.googleapis.com/token"
        ).strip(),
        "client_id": str(token_dict.get("client_id") or client.get("client_id") or "").strip(),
        "client_secret": str(token_dict.get("client_secret") or client.get("client_secret") or "").strip(),
        "scopes": [str(s) for s in scopes if str(s).strip()],
    }
    if token_dict.get("expiry"):
        out["expiry"] = str(token_dict["expiry"]).strip()
    return out


def token_has_drive_scope(token_dict: dict[str, Any] | None) -> bool:
    """Return True if token_dict carries full Drive (or drive.file) scope."""
    if not isinstance(token_dict, dict):
        return False
    scopes = token_dict.get("scopes") or []
    if isinstance(scopes, str):
        scopes = scopes.split()
    return any(
        str(s).strip() in (DRIVE_OAUTH_SCOPE, "https://www.googleapis.com/auth/drive.file")
        for s in scopes
    )


def _atomic_write_text(target: Path, content: str, *, mode: int | None = 0o600) -> None:
    """Write ``content`` to a sibling temp file and atomically replace ``target`` via ``os.replace``."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        if mode is not None:
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def persist_youtube_token_local(token_dict: dict[str, Any]) -> str:
    """Atomically persist token JSON to config.YOUTUBE_TOKEN_JSON, tmp token path, and runtime env.

    Updates both ``YOUTUBE_TOKEN_B64`` and (when Drive scope is granted) ``DRIVE_TOKEN_B64``.
    """
    normalized = _normalize_token_dict(token_dict)
    token_json_str = json.dumps(normalized, indent=2)
    token_b64 = base64.b64encode(token_json_str.encode("utf-8")).decode("ascii")

    for target in (config.YOUTUBE_TOKEN_JSON, TMP_YOUTUBE_TOKEN_PATH):
        try:
            _atomic_write_text(target, token_json_str, mode=0o600)
        except OSError as exc:
            logger.warning("Could not write YouTube token to %s (%s)", target, exc)

    os.environ["YOUTUBE_TOKEN_B64"] = token_b64
    config.YOUTUBE_TOKEN_B64 = token_b64
    if token_has_drive_scope(normalized):
        os.environ["DRIVE_TOKEN_B64"] = token_b64
        config.DRIVE_TOKEN_B64 = token_b64
    return token_b64


def persist_env_file_tokens(
    token_b64: str,
    *,
    env_path: Path | None = None,
    include_youtube: bool = True,
    include_drive: bool = True,
) -> bool:
    """Upsert ``YOUTUBE_TOKEN_B64`` and/or ``DRIVE_TOKEN_B64`` into local ``.env`` without altering ``GOOGLE_DRIVE_FOLDER_ID``."""
    if env_path is None and os.getenv("PYTEST_CURRENT_TEST"):
        return False
    target = Path(env_path) if env_path else (config.REPO_ROOT / ".env")
    updates: dict[str, str] = {}
    if include_youtube:
        updates["YOUTUBE_TOKEN_B64"] = token_b64
    if include_drive:
        updates["DRIVE_TOKEN_B64"] = token_b64
    if not updates:
        return False
    try:
        lines: list[str] = []
        if target.is_file():
            lines = target.read_text(encoding="utf-8").splitlines()
        remaining = dict(updates)
        new_lines: list[str] = []
        for ln in lines:
            stripped = ln.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                k = stripped.split("=", 1)[0].strip()
                if k in remaining:
                    new_lines.append(f"{k}={remaining.pop(k)}")
                    continue
            new_lines.append(ln)
        for k, v in remaining.items():
            new_lines.append(f"{k}={v}")
        _atomic_write_text(target, "\n".join(new_lines) + "\n", mode=0o600)
        return True
    except OSError as exc:
        logger.debug("Could not update %s with refreshed OAuth tokens (%s)", target, exc)
        return False


def sync_render_env_tokens(
    token_b64: str,
    *,
    include_youtube: bool = True,
    include_drive: bool = True,
) -> tuple[bool, str]:
    """Sync ``YOUTUBE_TOKEN_B64`` and/or ``DRIVE_TOKEN_B64`` to Render service env vars when RENDER_API_KEY is configured."""
    api_key = (os.getenv("RENDER_API_KEY", "").strip() or getattr(config, "RENDER_API_KEY", "").strip())
    service_id = (os.getenv("RENDER_SERVICE_ID", "").strip() or getattr(config, "RENDER_SERVICE_ID", "").strip())
    if not (api_key and service_id):
        return False, "RENDER_API_KEY / RENDER_SERVICE_ID unset (skipped)."
    try:
        import requests

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        keys: list[str] = []
        if include_youtube:
            keys.append("YOUTUBE_TOKEN_B64")
        if include_drive:
            keys.append("DRIVE_TOKEN_B64")
        for key in keys:
            url = f"https://api.render.com/v1/services/{service_id}/env-vars/{key}"
            r = requests.put(url, headers=headers, json={"value": token_b64}, timeout=12)
            if r.status_code not in (200, 201, 204):
                return False, f"Render env PUT {key} HTTP {r.status_code}"
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def save_youtube_token_to_drive(token_dict: dict[str, Any]) -> bool:
    """Persist OAuth token JSON to Google Drive Vault (``FrontlineWatch_Vault/youtube_oauth_token.json``)."""
    try:
        from scripts import drive_vault, project_store

        if not drive_vault.is_drive_vault_configured():
            return False
        service = project_store._safe_drive_service(write=True)
        if service is None:
            return False
        root_id = project_store._resolve_vault_root_id(service)
        normalized = _normalize_token_dict(token_dict)
        tmp_path = TMP_YOUTUBE_TOKEN_PATH
        tmp_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(json.dumps(normalized, indent=2), encoding="utf-8")
        project_store._upload_or_update_drive_file(
            service,
            parent_id=root_id,
            local_path=tmp_path,
            remote_name=DRIVE_YOUTUBE_TOKEN_FILENAME,
            mimetype="application/json",
            resumable=False,
        )
        logger.info("YouTube OAuth token saved to Google Drive Vault (%s).", DRIVE_YOUTUBE_TOKEN_FILENAME)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("YouTube OAuth Drive Vault save skipped (non-blocking): %s", exc)
        return False


def load_youtube_token_from_drive() -> dict[str, Any] | None:
    """Hydrate ``FrontlineWatch_Vault/youtube_oauth_token.json`` from Google Drive Vault into local stores."""
    try:
        from scripts import drive_vault, project_store

        if not drive_vault.is_drive_vault_configured():
            return None
        service = project_store._safe_drive_service(write=False)
        if service is None:
            return None
        root_id = project_store._resolve_vault_root_id(service)
        file_id = project_store._find_drive_file_in_parent(service, DRIVE_YOUTUBE_TOKEN_FILENAME, root_id)
        if not file_id:
            return None
        dl_tmp = Path(tempfile.gettempdir()) / "_fw_drive_youtube_token.json"
        if not project_store._download_drive_file_any_size(service, file_id, dl_tmp):
            return None
        parsed = json.loads(dl_tmp.read_text(encoding="utf-8"))
        try:
            dl_tmp.unlink(missing_ok=True)
        except OSError:
            pass
        if not isinstance(parsed, dict) or not (parsed.get("token") or parsed.get("refresh_token")):
            return None
        normalized = _normalize_token_dict(parsed)
        persist_youtube_token_local(normalized)
        logger.info("YouTube OAuth token hydrated from Google Drive Vault (%s).", DRIVE_YOUTUBE_TOKEN_FILENAME)
        return normalized
    except Exception as exc:  # noqa: BLE001
        logger.warning("YouTube OAuth Drive Vault hydration skipped (non-blocking): %s", exc)
        return None


def _hydrate_local_token_from_tmp_if_needed() -> bool:
    """Copy /tmp/youtube_token.json to config.YOUTUBE_TOKEN_JSON if the latter is missing."""
    token_path = config.YOUTUBE_TOKEN_JSON
    if token_path.is_file():
        return True
    if TMP_YOUTUBE_TOKEN_PATH.is_file():
        try:
            raw = json.loads(TMP_YOUTUBE_TOKEN_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and (raw.get("token") or raw.get("refresh_token")):
                persist_youtube_token_local(raw)
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


def _fetch_connected_channel_info(creds) -> tuple[str | None, str | None]:
    """Fetch the authenticated YouTube channel title & ID using live OAuth credentials."""
    try:
        from googleapiclient.discovery import build

        yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
        resp = yt.channels().list(part="snippet", mine=True).execute()
        items = resp.get("items") or []
        if items:
            item = items[0]
            title = str((item.get("snippet") or {}).get("title") or "").strip() or None
            cid = str(item.get("id") or "").strip() or None
            return title, cid
    except Exception as exc:  # noqa: BLE001
        logger.debug("YouTube channel title lookup skipped: %s", exc)
    return None, None


def build_oauth_authorization_url(
    *,
    redirect_uri: str | None = None,
    state: str = "",
    scopes: list[str] | None = None,
) -> str:
    """Build the Google OAuth 2.0 Web Application consent URL for 1-tap mobile authorization."""
    client = load_oauth_client_config()
    if not client:
        raise YouTubeAuthError(
            "YOUTUBE_CLIENT_SECRET_B64 is not configured. Add the Web Application client secret JSON first."
        )
    redir = (redirect_uri or get_oauth_redirect_uri()).strip()
    scope_list = list(scopes or UNIFIED_OAUTH_SCOPES)
    params: dict[str, str] = {
        "client_id": client["client_id"],
        "redirect_uri": redir,
        "response_type": "code",
        "scope": " ".join(scope_list),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    if state:
        params["state"] = state
    sep = "&" if "?" in client["auth_uri"] else "?"
    return f"{client['auth_uri']}{sep}{urlencode(params)}"


def exchange_oauth_code_for_token(
    code: str,
    *,
    redirect_uri: str | None = None,
    scopes: list[str] | None = None,
    service: str = "youtube",
) -> dict[str, Any]:
    """Exchange an OAuth authorization code for fresh YouTube or Google Drive tokens and persist locally & in runtime env."""
    import requests

    svc = "drive" if str(service or "").strip().lower() == "drive" else "youtube"
    clean_code = str(code or "").strip()
    if not clean_code:
        raise YouTubeAuthError("Missing OAuth authorization code.")

    client = load_oauth_client_config()
    if not client:
        raise YouTubeAuthError(
            "YOUTUBE_CLIENT_SECRET_B64 is not configured. Cannot complete OAuth callback."
        )

    redir = (redirect_uri or get_oauth_redirect_uri()).strip()
    resp = requests.post(
        client["token_uri"],
        data={
            "code": clean_code,
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "redirect_uri": redir,
            "grant_type": "authorization_code",
        },
        timeout=20,
    )
    if resp.status_code != 200:
        err_detail = resp.text[:300]
        try:
            err_json = resp.json()
            err_code = err_json.get("error") or ""
            err_desc = err_json.get("error_description") or ""
            if err_code or err_desc:
                err_detail = f"{err_code}: {err_desc}".strip(": ")
        except Exception:  # noqa: BLE001
            pass
        logger.error("OAuth (%s) token exchange failed (HTTP %s): %s", svc, resp.status_code, err_detail)
        raise YouTubeAuthError(f"Google OAuth token exchange failed (HTTP {resp.status_code}): {err_detail}")

    tok_payload = resp.json()
    access_token = str(tok_payload.get("access_token") or "").strip()
    refresh_token = str(tok_payload.get("refresh_token") or "").strip()
    if not access_token:
        raise YouTubeAuthError("Google OAuth response did not include an access_token.")

    token_path = config.YOUTUBE_TOKEN_JSON
    if svc == "youtube" and not refresh_token and token_path.is_file():
        try:
            prev = json.loads(token_path.read_text(encoding="utf-8"))
            if isinstance(prev, dict) and prev.get("refresh_token"):
                refresh_token = str(prev["refresh_token"]).strip()
        except Exception:  # noqa: BLE001
            pass

    expires_in = int(tok_payload.get("expires_in") or 3599)
    expiry_iso = (datetime.now(timezone.utc) + timedelta(seconds=max(60, expires_in - 30))).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    default_scopes = DRIVE_ONLY_SCOPES if svc == "drive" else UNIFIED_OAUTH_SCOPES
    granted_raw = str(tok_payload.get("scope") or "").strip()
    granted_scopes = [s for s in granted_raw.split() if s] if granted_raw else list(scopes or default_scopes)

    token_dict: dict[str, Any] = _normalize_token_dict(
        {
            "token": access_token,
            "refresh_token": refresh_token,
            "token_uri": client["token_uri"],
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "scopes": granted_scopes,
            "expiry": expiry_iso,
        }
    )

    if svc == "drive":
        token_b64 = base64.b64encode(json.dumps(token_dict, indent=2).encode("utf-8")).decode("ascii")
        os.environ["DRIVE_TOKEN_B64"] = token_b64
        config.DRIVE_TOKEN_B64 = token_b64
        return {
            "ok": True,
            "service": "drive",
            "token_json": token_dict,
            "token_b64": token_b64,
            "drive_saved": True,
            "has_refresh_token": bool(refresh_token),
            "scopes": granted_scopes,
        }

    # Save YouTube token locally & to Drive Vault (when Drive OAuth is configured)
    token_b64 = persist_youtube_token_local(token_dict)
    drive_saved = save_youtube_token_to_drive(token_dict)
    _AUTH_VERIFY_CACHE.clear()

    return {
        "ok": True,
        "service": "youtube",
        "token_json": token_dict,
        "token_b64": token_b64,
        "token_path": str(token_path),
        "tmp_token_path": str(TMP_YOUTUBE_TOKEN_PATH),
        "drive_saved": drive_saved,
        "has_refresh_token": bool(refresh_token),
        "scopes": granted_scopes,
    }


def youtube_auth_status(*, verify_refresh: bool = True, force_refresh: bool = False) -> dict[str, Any]:
    """Validate YouTube OAuth readiness with automatic Drive Vault hydration, token refresh, and channel title lookup.

    If ``YOUTUBE_TOKEN_B64`` is missing or stale in memory (e.g., after a Render spin-down or
    multi-worker page refresh), automatically loads ``FrontlineWatch_Vault/youtube_oauth_token.json``
    from Google Drive, refreshes the access token if expired, re-saves if rotated, and returns
    the real connected YouTube channel title.
    """
    if hasattr(config, "hydrate_youtube_credentials_from_env"):
        try:
            env_tok = os.getenv("YOUTUBE_TOKEN_B64", "").strip() or getattr(config, "YOUTUBE_TOKEN_B64", "").strip()
            needs_force = bool(force_refresh and env_tok)
            config.hydrate_youtube_credentials_from_env(force=needs_force)
        except Exception:  # noqa: BLE001
            pass

    token_path = config.YOUTUBE_TOKEN_JSON
    client_path = config.YOUTUBE_CREDENTIALS_JSON
    if not client_path.is_file() and getattr(config, "YOUTUBE_CLIENT_SECRET_JSON", Path()).is_file():
        client_path = config.YOUTUBE_CLIENT_SECRET_JSON

    token_source = "local"
    if not token_path.is_file():
        if _hydrate_local_token_from_tmp_if_needed():
            token_source = "tmp"
        elif load_youtube_token_from_drive() is not None:
            token_source = "drive_vault"

    has_token = token_path.is_file()
    token_has_client = False
    token_mtime_key = ""
    raw_tok: dict[str, Any] = {}

    def _read_local_token() -> tuple[dict[str, Any], bool, str]:
        if not token_path.is_file():
            return {}, False, ""
        try:
            parsed_tok = json.loads(token_path.read_text(encoding="utf-8"))
            if not isinstance(parsed_tok, dict):
                return {}, False, ""
            has_cli = bool(parsed_tok.get("client_id") and parsed_tok.get("client_secret"))
            st = token_path.stat()
            return parsed_tok, has_cli, f"{token_path}:{st.st_mtime_ns}:{st.st_size}"
        except Exception:  # noqa: BLE001
            return {}, False, ""

    raw_tok, token_has_client, token_mtime_key = _read_local_token()
    oauth_client = load_oauth_client_config()
    has_client = bool(
        oauth_client
        or client_path.is_file()
        or token_has_client
        or (bool(config.YOUTUBE_CLIENT_ID) and bool(config.YOUTUBE_CLIENT_SECRET))
    )

    token_valid = False
    token_error: str | None = None
    needs_reauth = False
    channel_title: str | None = None
    channel_id: str | None = None

    def _verify_creds_file(tok_dict: dict[str, Any]) -> tuple[bool, str | None, bool, str | None, str | None, bool]:
        """Return (valid, err, needs_reauth, channel_title, channel_id, rotated)."""
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        tok_scopes = (
            tok_dict.get("scopes")
            if isinstance(tok_dict.get("scopes"), list) and tok_dict.get("scopes")
            else UNIFIED_OAUTH_SCOPES
        )
        creds = Credentials.from_authorized_user_file(str(token_path), tok_scopes)
        prev_access = getattr(creds, "token", None)
        prev_refresh = getattr(creds, "refresh_token", None)
        should_refresh = bool(
            creds.refresh_token
            and (force_refresh or verify_refresh or creds.expired or not creds.valid)
        )
        rotated = False
        if should_refresh:
            try:
                creds.refresh(Request())
                rotated = (getattr(creds, "token", None) != prev_access) or (
                    getattr(creds, "refresh_token", None) != prev_refresh
                )
                try:
                    refreshed_dict = json.loads(creds.to_json())
                    if isinstance(refreshed_dict, dict):
                        persist_youtube_token_local(refreshed_dict)
                        if rotated:
                            save_youtube_token_to_drive(refreshed_dict)
                except Exception:  # noqa: BLE001
                    try:
                        _atomic_write_text(token_path, creds.to_json(), mode=0o600)
                    except OSError:
                        pass
            except RefreshError as exc:
                err_msg = _format_youtube_api_error(exc)
                return False, err_msg, True, None, None, False
            except Exception as exc:  # noqa: BLE001
                err_msg = _format_youtube_api_error(exc)
                low_err = str(exc).lower()
                reauth_flag = any(
                    k in low_err for k in ("invalid_grant", "expired", "revoked", "invalid_client", "unauthorized")
                )
                return False, err_msg, reauth_flag, None, None, False
            if not bool(creds.valid):
                return False, "YouTube OAuth token refresh did not produce a valid token.", True, None, None, rotated
        elif not bool(creds.valid):
            return False, "YouTube OAuth token is expired and has no refresh_token.", True, None, None, False

        ch_title, ch_id = _fetch_connected_channel_info(creds)
        return True, None, False, ch_title, ch_id, rotated

    if has_client and has_token:
        now = time.monotonic()
        cached = _AUTH_VERIFY_CACHE.get(token_mtime_key)
        if not force_refresh and cached and (now - cached[0]) < _AUTH_VERIFY_TTL_S:
            token_valid, token_error, channel_title, channel_id = cached[1], cached[2], cached[3], cached[4]
            if not token_valid and token_error:
                needs_reauth = True
        else:
            try:
                token_valid, token_error, needs_reauth, channel_title, channel_id, _ = _verify_creds_file(raw_tok)
            except Exception as exc:  # noqa: BLE001
                token_error = _format_youtube_api_error(exc)
                logger.warning("YouTube OAuth validation error: %s", token_error)
                needs_reauth = True
                token_valid = False

            # If local/env token was stale or invalid, auto-hydrate from Google Drive Vault and retry once
            if not token_valid and token_source != "drive_vault":
                drive_tok = load_youtube_token_from_drive()
                if drive_tok is not None:
                    token_source = "drive_vault"
                    raw_tok, token_has_client, token_mtime_key = _read_local_token()
                    try:
                        token_valid, token_error, needs_reauth, channel_title, channel_id, _ = _verify_creds_file(raw_tok)
                    except Exception as exc:  # noqa: BLE001
                        token_error = _format_youtube_api_error(exc)
                        needs_reauth = True
                        token_valid = False

            if not token_valid and needs_reauth:
                logger.warning("YouTube OAuth refresh check failed: %s", token_error)
                if not (os.getenv("YOUTUBE_TOKEN_B64", "").strip() or getattr(config, "YOUTUBE_TOKEN_B64", "").strip()):
                    try:
                        token_path.unlink(missing_ok=True)
                    except OSError:
                        pass

            _, _, token_mtime_key = _read_local_token()
            if token_mtime_key:
                _AUTH_VERIFY_CACHE[token_mtime_key] = (now, token_valid, token_error, channel_title, channel_id)

    ready = bool(has_client and token_valid and not needs_reauth)
    if ready:
        status = "connected"
        status_label = "YT: Connected"
    elif needs_reauth:
        status = "expired"
        status_label = "YT: Connect"
    elif not has_client:
        status = "missing_client"
        status_label = "YT: Connect"
    else:
        status = "missing_token"
        status_label = "YT: Connect"

    return {
        "configured": has_client,
        "authorized": has_token and token_valid,
        "ready": ready,
        "status": status,
        "status_label": status_label,
        "channel_title": channel_title,
        "channel_id": channel_id,
        "token_source": token_source if has_token else None,
        "has_token": has_token,
        "has_client_secret": has_client,
        "can_web_oauth": bool(oauth_client),
        "needs_reauth": needs_reauth,
        "token_error": token_error,
        "token_path": str(token_path),
        "credentials_path": str(client_path),
        "reauth_hint": REAUTH_GUIDE if (needs_reauth or not ready) else None,
    }


def authorize_youtube(*, force: bool = False) -> None:
    """Open browser OAuth flow and save token.json."""
    token_path = config.YOUTUBE_TOKEN_JSON
    if force and token_path.is_file():
        token_path.unlink(missing_ok=True)
    get_youtube_service()


_YT_EXISTS_CACHE: dict[str, tuple[float, bool]] = {}
_YT_EXISTS_TTL_S = 300.0


def youtube_video_exists(video_id: str) -> bool:
    """Best-effort public check — no extra OAuth scopes required."""
    vid = str(video_id or "").strip()
    if not vid or len(vid) < 6:
        return False
    now = time.time()
    cached = _YT_EXISTS_CACHE.get(vid)
    if cached and now - cached[0] < _YT_EXISTS_TTL_S:
        return cached[1]
    live = False
    try:
        from core.http_safe import safe_get

        r = safe_get(
            "https://www.youtube.com/oembed",
            params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"},
            timeout=(4.0, 8.0),
            max_retries=0,
        )
        live = r.status_code == 200
    except Exception as exc:  # noqa: BLE001
        logger.debug("YouTube oembed check failed for %s: %s", vid, exc)
    _YT_EXISTS_CACHE[vid] = (now, live)
    return live


def silent_refresh_oauth_on_startup() -> dict[str, Any]:
    """Silently validate and refresh unified YouTube + Drive OAuth credentials on app startup.

    Never raises and never triggers interactive browser login. Only flags ``needs_reauth=True``
    if ``google.auth.exceptions.RefreshError`` occurs (e.g. revoked or 7-day Testing expiry)
    or no ``refresh_token`` exists on an expired token.
    """
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if hasattr(config, "hydrate_youtube_credentials_from_env"):
        try:
            config.hydrate_youtube_credentials_from_env()
        except Exception:  # noqa: BLE001
            pass

    token_path = config.YOUTUBE_TOKEN_JSON
    if not token_path.is_file():
        if not _hydrate_local_token_from_tmp_if_needed():
            load_youtube_token_from_drive()

    if not token_path.is_file():
        return {
            "ok": False,
            "refreshed": False,
            "needs_reauth": False,
            "reason": "no_token",
            "youtube_connected": False,
            "drive_connected": False,
        }

    try:
        raw_tok = json.loads(token_path.read_text(encoding="utf-8"))
        if not isinstance(raw_tok, dict):
            raise ValueError("Invalid token JSON structure")
        tok_scopes = (
            raw_tok.get("scopes")
            if isinstance(raw_tok.get("scopes"), list) and raw_tok.get("scopes")
            else UNIFIED_OAUTH_SCOPES
        )
        creds = Credentials.from_authorized_user_file(str(token_path), tok_scopes)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "refreshed": False,
            "needs_reauth": False,
            "error": _format_youtube_api_error(exc),
            "youtube_connected": False,
            "drive_connected": False,
        }

    refreshed = False
    if creds.expired or not creds.valid or not creds.token:
        if not creds.refresh_token:
            return {
                "ok": False,
                "refreshed": False,
                "needs_reauth": True,
                "error": "OAuth token expired and has no refresh_token.",
                "youtube_connected": False,
                "drive_connected": False,
            }
        try:
            creds.refresh(Request())
            refreshed = True
            refreshed_dict = json.loads(creds.to_json())
            if isinstance(refreshed_dict, dict):
                tok_b64 = persist_youtube_token_local(refreshed_dict)
                persist_env_file_tokens(
                    tok_b64,
                    include_youtube=True,
                    include_drive=token_has_drive_scope(refreshed_dict),
                )
                save_youtube_token_to_drive(refreshed_dict)
                _AUTH_VERIFY_CACHE.clear()
        except RefreshError as exc:
            err_msg = _format_youtube_api_error(exc)
            logger.warning("Startup OAuth RefreshError (reconnect required): %s", err_msg)
            return {
                "ok": False,
                "refreshed": False,
                "needs_reauth": True,
                "error": err_msg,
                "youtube_connected": False,
                "drive_connected": False,
            }
        except Exception as exc:  # noqa: BLE001
            # Transient network/timeout error — do NOT falsely mark needs_reauth
            err_msg = _format_youtube_api_error(exc)
            logger.warning("Startup OAuth transient refresh error: %s", err_msg)
            return {
                "ok": False,
                "refreshed": False,
                "needs_reauth": False,
                "error": err_msg,
                "youtube_connected": False,
                "drive_connected": False,
            }

    try:
        latest_tok = json.loads(token_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        latest_tok = {}
    has_drive = token_has_drive_scope(latest_tok)
    if has_drive and not os.getenv("DRIVE_TOKEN_B64", "").strip():
        persist_youtube_token_local(latest_tok)

    return {
        "ok": bool(creds.valid),
        "refreshed": refreshed,
        "needs_reauth": False,
        "youtube_connected": bool(creds.valid),
        "drive_connected": bool(creds.valid and has_drive),
    }


def get_credentials():
    """Load (or interactively obtain on desktop) OAuth credentials covering UNIFIED_OAUTH_SCOPES."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if hasattr(config, "hydrate_youtube_credentials_from_env"):
        try:
            config.hydrate_youtube_credentials_from_env()
        except Exception:  # noqa: BLE001
            pass

    creds = None
    refresh_err: str | None = None
    token_path = config.YOUTUBE_TOKEN_JSON
    client_path = config.YOUTUBE_CREDENTIALS_JSON
    if not client_path.is_file() and getattr(config, "YOUTUBE_CLIENT_SECRET_JSON", Path()).is_file():
        client_path = config.YOUTUBE_CLIENT_SECRET_JSON

    if not token_path.exists():
        if not _hydrate_local_token_from_tmp_if_needed():
            load_youtube_token_from_drive()

    def _load_and_refresh_from_disk():
        nonlocal refresh_err
        loaded = None
        if token_path.exists():
            try:
                raw_tok_data = json.loads(token_path.read_text(encoding="utf-8"))
                tok_scopes = (
                    raw_tok_data.get("scopes")
                    if isinstance(raw_tok_data, dict)
                    and isinstance(raw_tok_data.get("scopes"), list)
                    and raw_tok_data.get("scopes")
                    else WEB_OAUTH_SCOPES
                )
                loaded = Credentials.from_authorized_user_file(str(token_path), tok_scopes)
            except Exception as e:  # noqa: BLE001
                refresh_err = _format_youtube_api_error(e)
                logger.warning("Failed to parse token.json: %s", refresh_err)
                loaded = None

        if loaded and loaded.refresh_token and (loaded.expired or not loaded.valid):
            prev_access = getattr(loaded, "token", None)
            prev_refresh = getattr(loaded, "refresh_token", None)
            try:
                loaded.refresh(Request())
                rotated = (getattr(loaded, "token", None) != prev_access) or (
                    getattr(loaded, "refresh_token", None) != prev_refresh
                )
                try:
                    refreshed_dict = json.loads(loaded.to_json())
                    if isinstance(refreshed_dict, dict):
                        persist_youtube_token_local(refreshed_dict)
                        if rotated:
                            save_youtube_token_to_drive(refreshed_dict)
                except Exception:  # noqa: BLE001
                    try:
                        _atomic_write_text(token_path, loaded.to_json(), mode=0o600)
                    except OSError:
                        pass
            except RefreshError as e:
                refresh_err = _format_youtube_api_error(e)
                logger.warning("Token RefreshError: %s", refresh_err)
                if token_path.is_file() and not (
                    os.getenv("YOUTUBE_TOKEN_B64", "").strip() or getattr(config, "YOUTUBE_TOKEN_B64", "").strip()
                ):
                    try:
                        token_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                loaded = None
            except Exception as e:  # noqa: BLE001
                refresh_err = _format_youtube_api_error(e)
                logger.warning("Token refresh failed: %s", refresh_err)
                loaded = None
        return loaded

    creds = _load_and_refresh_from_disk()
    if not creds or not creds.valid:
        # Automatic Drive Vault fallback when in-memory/env token is stale or missing
        if load_youtube_token_from_drive() is not None:
            creds = _load_and_refresh_from_disk()

    if not creds or not creds.valid:
        if _is_headless_env():
            raise YouTubeAuthError(
                refresh_err
                or f"YouTube OAuth token is missing or expired in cloud/headless mode. {REAUTH_GUIDE}"
            )
        from google_auth_oauthlib.flow import InstalledAppFlow

        if not client_path.exists():
            cid, csec = config.YOUTUBE_CLIENT_ID, config.YOUTUBE_CLIENT_SECRET
            if not cid or not csec:
                raise YouTubeAuthError(
                    "Place credentials.json from Google Console, or set YOUTUBE_CLIENT_ID/SECRET."
                )
            flow = InstalledAppFlow.from_client_config(
                {
                    "installed": {
                        "client_id": cid,
                        "client_secret": csec,
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": "https://oauth2.googleapis.com/token",
                        "redirect_uris": ["http://localhost", "urn:ietf:wg:oauth:2.0:oob"],
                    }
                },
                SCOPES,
            )
            creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(client_path), SCOPES)
            creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
        try:
            persist_youtube_token_local(json.loads(creds.to_json()))
        except Exception:  # noqa: BLE001
            _atomic_write_text(token_path, creds.to_json(), mode=0o600)

    return creds


def has_analytics_scope() -> bool:
    """True when the stored token already granted the Analytics read scope."""
    return _token_has_scope("https://www.googleapis.com/auth/yt-analytics.readonly")


def has_playlist_scope() -> bool:
    """True when the stored token can create playlists and add videos."""
    return _token_has_scope("https://www.googleapis.com/auth/youtube.force-ssl")


def _token_has_scope(scope_url: str) -> bool:
    try:
        token_path = config.YOUTUBE_TOKEN_JSON
        if not token_path.is_file():
            return False
        data = json.loads(token_path.read_text(encoding="utf-8"))
        granted = set(data.get("scopes") or [])
        return scope_url in granted
    except Exception:  # noqa: BLE001
        return False


def playlist_reauth_hint() -> str:
    return (
        "Playlist permission missing. Stop the dashboard, then run: "
        "python main.py --youtube-auth — pick FRONTLINE WATCH when Google asks."
    )


def get_youtube_service():
    from googleapiclient.discovery import build

    return build("youtube", "v3", credentials=get_credentials())


def get_youtube_analytics_service():
    """YouTube Analytics API v2 — CTR, impressions, retention, avg view duration."""
    from googleapiclient.discovery import build

    return build("youtubeAnalytics", "v2", credentials=get_credentials())


DEFAULT_NEWS_HASHTAGS: tuple[str, ...] = ("#Geopolitics", "#WorldNews", "#FrontlineWatch")


def format_youtube_chapters(
    segments: list[dict[str, Any]] | None,
    *,
    segment_durations: list[float] | None = None,
) -> list[str]:
    """Generate YouTube chapter timestamps starting at 00:00 (>=3 chapters, >=10s each when runtime permits)."""
    segs = [s for s in (segments or []) if isinstance(s, dict)]
    if not segs:
        return []

    durations: list[float] = []
    for idx, seg in enumerate(segs):
        dur = 0.0
        if segment_durations and idx < len(segment_durations):
            try:
                dur = float(segment_durations[idx] or 0.0)
            except (TypeError, ValueError):
                dur = 0.0
        if dur <= 0.0:
            for k in ("duration_seconds", "duration", "estimated_duration"):
                val = seg.get(k)
                if val is not None:
                    try:
                        dur = float(val)
                        break
                    except (TypeError, ValueError):
                        pass
        if dur <= 0.0:
            words = max(1, len(str(seg.get("text") or "").split()))
            dur = max(4.0, words / 2.83)  # ~170 WPM newsroom delivery
        durations.append(max(1.0, dur))

    def _label_for(idx: int) -> str:
        seg = segs[idx]
        raw_label = str(
            seg.get("chapter_title")
            or seg.get("headline")
            or seg.get("overlay_text")
            or seg.get("text")
            or f"Part {idx + 1}"
        ).strip()
        first_clause = raw_label.split(".")[0].split("?")[0].split("!")[0].strip()
        label = first_clause if first_clause else raw_label
        if len(label) > 64:
            label = label[:61].rsplit(" ", 1)[0].rstrip(",;:-") + "..."
        return label or f"Part {idx + 1}"

    lines: list[str] = []
    elapsed = 0.0
    last_chap_sec = -10
    for idx in range(len(segs)):
        sec_int = max(0, int(round(elapsed)))
        if idx == 0 or (sec_int - last_chap_sec >= 10):
            mm, ss = divmod(sec_int, 60)
            lines.append(f"{mm:02d}:{ss:02d} {_label_for(idx)}")
            last_chap_sec = sec_int
        elapsed += durations[idx]

    if len(lines) < 3 and elapsed >= 30.0:
        lines = []
        span = elapsed / 3.0
        for ci in range(3):
            sec_int = int(round(ci * span))
            mm, ss = divmod(sec_int, 60)
            seg_idx = min(len(segs) - 1, int(ci * len(segs) / 3))
            lines.append(f"{mm:02d}:{ss:02d} {_label_for(seg_idx)}")

    return lines


def build_news_seo_tags(
    tags: list[str] | None,
    *,
    title: str = "",
    description: str = "",
    story: dict[str, Any] | None = None,
    min_tags: int = 12,
    max_tags: int = 18,
    max_total_chars: int = 475,
) -> list[str]:
    """Build 12–18 entity-extracted, time-anchored YouTube news search tags in the 400–480 char band."""
    import re

    out: list[str] = []
    seen: set[str] = set()
    total_chars = 0
    current_year = str(datetime.now(timezone.utc).year)

    def _try_add(raw: str) -> bool:
        nonlocal total_chars
        cleaned = re.sub(r"[^A-Za-z0-9\s\-']", " ", str(raw or "")).strip()
        cleaned = re.sub(r"\s+", " ", cleaned).lower()
        if len(cleaned) < 3 or len(cleaned) > 42 or cleaned in seen:
            return False
        cost = len(cleaned) + (1 if out else 0)
        if total_chars + cost > max_total_chars:
            return False
        seen.add(cleaned)
        out.append(cleaned)
        total_chars += cost
        return True

    # 1. Explicit caller tags first
    for t in (tags or []):
        if len(out) >= max_tags:
            break
        _try_add(t)

    # 2. Story entities (or dynamically extracted from title/description) + 2026 time-anchored queries
    entities: list[str] = []
    ent_map = (story or {}).get("entities") if isinstance(story, dict) else {}
    if isinstance(ent_map, dict):
        for bucket in ("countries", "leaders", "organizations", "locations"):
            for item in (ent_map.get(bucket) or []):
                s = str(item).strip()
                if s and s.lower() not in {e.lower() for e in entities}:
                    entities.append(s)
    if len(entities) < 2:
        try:
            from core.story_analyzer import extract_entities

            extracted = extract_entities(f"{title} {description}")
            for bucket in ("countries", "leaders", "organizations", "locations"):
                for item in (extracted.get(bucket) or []):
                    s = str(item).strip()
                    if s and s.lower() not in {e.lower() for e in entities}:
                        entities.append(s)
        except Exception:  # noqa: BLE001
            pass

    for ent in entities:
        if len(out) >= max_tags:
            break
        _try_add(ent)
    for ent in entities[:5]:
        if len(out) >= max_tags:
            break
        _try_add(f"{ent} news {current_year}")
        if len(out) < max_tags:
            _try_add(f"{ent} crisis update")
        if len(out) < max_tags:
            _try_add(f"{ent} geopolitics {current_year}")

    # 3. Title/description meaningful bigrams and keywords
    blob = f"{title} {description}"
    stop = {
        "the", "and", "for", "with", "from", "that", "this", "into", "over", "after",
        "before", "about", "what", "when", "where", "will", "have", "has", "are", "was",
        "were", "their", "they", "them", "its", "but", "not", "just", "now", "more", "than",
    }
    words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9\-']{2,}", blob) if w.lower() not in stop]
    for i in range(len(words) - 1):
        if len(out) >= max_tags:
            break
        _try_add(f"{words[i]} {words[i + 1]}")
    for w in words:
        if len(out) >= max_tags:
            break
        _try_add(w)

    # 4. Evergreen geopolitical news long-tail backstop so we always reach 12-15 high-intent tags
    long_tail_backstop = (
        "geopolitics news today",
        "global conflict analysis",
        "world news briefing",
        "international relations update",
        "defense intelligence report",
        "foreign policy news",
        "global security crisis",
        "strategic geopolitics explained",
        "frontline watch analysis",
        "middle east geopolitics",
        "global economy impact",
        "breaking geopolitics report",
        "diplomacy and sanctions",
        "military strategy update",
        "world affairs today",
    )
    for phrase in long_tail_backstop:
        if len(out) >= min_tags:
            break
        _try_add(phrase)

    return out[:max_tags]


def build_full_news_seo_description(
    title: str,
    description: str,
    *,
    segments: list[dict[str, Any]] | None = None,
    segment_durations: list[float] | None = None,
    story: dict[str, Any] | None = None,
    hashtags: tuple[str, ...] | list[str] = DEFAULT_NEWS_HASHTAGS,
) -> str:
    """Assemble full YouTube News SEO description:
    - Top 2 lines: natural search-query-rich summary of the news event
    - Auto-generated YouTube Chapters starting at 0:00 from actual segment durations
    - Exactly 3 relevant hashtags at the bottom (#Geopolitics #WorldNews #FrontlineWatch)
    """
    raw_lines = [ln.strip() for ln in str(description or "").splitlines() if ln.strip()]
    clean_body_lines = [ln for ln in raw_lines if not ln.startswith("#")]

    # Build top 2 search-rich summary lines (primary entities in first 150 chars)
    lead_line_1 = ""
    lead_line_2 = ""
    if clean_body_lines:
        first_para = clean_body_lines[0]
        sentences = [s.strip() for s in first_para.replace("?", "?|").replace("!", "!|").replace(". ", ".|").split("|") if s.strip()]
        lead_line_1 = sentences[0] if sentences else first_para
        if len(sentences) >= 2:
            lead_line_2 = sentences[1]
        elif len(clean_body_lines) >= 2 and not clean_body_lines[1].lower().startswith("chapters"):
            lead_line_2 = clean_body_lines[1]
    if not lead_line_1:
        lead_line_1 = f"{title.strip()} — full geopolitical breakdown and strategic consequences."
    if isinstance(story, dict):
        ent_map = story.get("entities") or {}
        ent_names = [
            str(x).strip()
            for b in ("countries", "leaders", "organizations", "locations")
            for x in (ent_map.get(b) or [])
            if str(x).strip()
        ]
        if ent_names and not any(e.lower() in lead_line_1[:150].lower() for e in ent_names[:3]):
            if ent_names[0].lower() not in lead_line_1.lower():
                lead_line_1 = f"{ent_names[0]}: {lead_line_1}"
    if not lead_line_2:
        story_desc = str((story or {}).get("description") or "").strip() if isinstance(story, dict) else ""
        lead_line_2 = (
            story_desc[:220]
            if story_desc and story_desc.lower() != lead_line_1.lower()
            else "Key players, real-world impact, and what happens next from FrontlineWatch."
        )

    parts: list[str] = [lead_line_1[:240], lead_line_2[:240]]

    # Preserve extra body context (excluding duplicate chapters / trailing hashtags)
    already_has_chapters = any(ln.lower().startswith("0:00") or ln.lower().startswith("00:00") for ln in clean_body_lines)
    chapters = format_youtube_chapters(segments, segment_durations=segment_durations)
    if chapters:
        parts.append("")
        parts.append("Chapters:")
        parts.extend(chapters)
    elif already_has_chapters:
        parts.append("")
        for ln in clean_body_lines:
            if ln.lower().startswith(("chapters", "0:", "00:", "1:", "01:", "2:", "02:", "3:", "03:", "4:", "04:", "5:", "05:")):
                parts.append(ln)

    # Source line if present in story
    if isinstance(story, dict) and story.get("url"):
        src_name = str(story.get("source") or "Source").strip()
        parts.append("")
        parts.append(f"Source: {src_name} — {str(story['url']).strip()}")

    # 3-5 fresh topic-specific hashtags at the very bottom
    ht_list: list[str] = []
    if isinstance(story, dict):
        ent_map = story.get("entities") or {}
        for b in ("countries", "leaders", "organizations"):
            for item in (ent_map.get(b) or [])[:2]:
                clean_e = "".join(ch for ch in str(item) if ch.isalnum())
                if len(clean_e) >= 3:
                    tag_h = f"#{clean_e}"
                    if tag_h.lower() not in {x.lower() for x in ht_list}:
                        ht_list.append(tag_h)
                if len(ht_list) >= 2:
                    break
            if len(ht_list) >= 2:
                break
    for h in hashtags:
        s = str(h or "").strip()
        if not s:
            continue
        if not s.startswith("#"):
            s = "#" + s.replace(" ", "")
        if s.lower() not in {x.lower() for x in ht_list}:
            ht_list.append(s)
    for fallback_h in DEFAULT_NEWS_HASHTAGS:
        if len(ht_list) >= 3:
            break
        if fallback_h.lower() not in {x.lower() for x in ht_list}:
            ht_list.append(fallback_h)
    ht_list = ht_list[:5]
    parts.append("")
    parts.append(" ".join(ht_list))

    out = "\n".join(parts).strip()
    if len(out) > 5000:
        footer = "\n\n" + " ".join(ht_list)
        out = out[: 5000 - len(footer) - 3].rstrip() + "..." + footer
    return out


def upload_video(
    video_path: str,
    title: str,
    description: str,
    tags: list[str] | None = None,
    thumbnail_path: str | None = None,
    *,
    privacy_status: str | None = None,
    publish_at: datetime | None = None,
    segments: list[dict[str, Any]] | None = None,
    segment_durations: list[float] | None = None,
    story: dict[str, Any] | None = None,
) -> str | None:
    from googleapiclient.http import MediaFileUpload

    seo_tags = build_news_seo_tags(
        tags if tags is not None else list(config.YOUTUBE_TAGS),
        title=title,
        description=description,
        story=story,
    )
    seo_description = (
        build_full_news_seo_description(
            title,
            description,
            segments=segments,
            segment_durations=segment_durations,
            story=story,
        )
        if (segments or segment_durations or "#FrontlineWatch" not in (description or ""))
        else description
    )

    yt = get_youtube_service()
    privacy = normalize_privacy_status(privacy_status)
    status: dict[str, Any] = {
        "privacyStatus": privacy,
        "selfDeclaredMadeForKids": False,
    }
    if publish_at is not None:
        # YouTube requires private + publishAt for scheduled publishing.
        status["privacyStatus"] = "private"
        status["publishAt"] = format_publish_at_rfc3339(publish_at)
    body = {
        "snippet": {
            "title": title[:100],
            "description": seo_description[:5000],
            "tags": seo_tags,
            "categoryId": "25",
            "defaultAudioLanguage": "en",
            "defaultLanguage": "en",
        },
        "status": status,
    }
    media = MediaFileUpload(video_path, chunksize=10 * 1024 * 1024, resumable=True)
    try:
        req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            st, response = req.next_chunk()
            if st:
                logger.info("Upload %d%%", int(st.progress() * 100))
    except YouTubeAuthError as auth_exc:
        logger.error("YouTube upload auth error for %r: %s", title[:60], auth_exc)
        raise
    except Exception as exc:  # noqa: BLE001
        formatted = _format_youtube_api_error(exc)
        logger.error("YouTube API upload error for %r: %s (raw=%r)", title[:60], formatted, exc)
        raise YouTubeUploadError(formatted) from exc
    vid = response["id"]
    if thumbnail_path and os.path.exists(thumbnail_path):
        try:
            yt.thumbnails().set(
                videoId=vid,
                media_body=MediaFileUpload(thumbnail_path),
            ).execute()
        except Exception as e:
            logger.error("YouTube API thumbnail upload error for %s: %s", vid, _format_youtube_api_error(e))
    try:
        config.UPLOAD_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(config.UPLOAD_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {
                        "t": time.time(),
                        "id": vid,
                        "title": title,
                        "privacy": status.get("privacyStatus"),
                        "publish_at": status.get("publishAt"),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    except OSError:
        pass
    if status.get("privacyStatus") == "public":
        _refresh_running_livestream_if_active()
    return vid


def _refresh_running_livestream_if_active() -> None:
    """If the 24/7 cloud live stream is currently running, re-dispatch it to pick up the new upload."""
    if os.getenv("PYTEST_CURRENT_TEST"):
        return
    token = (getattr(config, "GITHUB_TOKEN", "") or os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "").strip()
    repo = (getattr(config, "GITHUB_REPO", "") or os.getenv("GITHUB_REPO") or "").strip()
    if not token or not repo or "/" not in repo:
        return
    try:
        import requests

        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        runs_url = f"https://api.github.com/repos/{repo}/actions/workflows/live_stream.yml/runs?per_page=3"
        resp = requests.get(runs_url, headers=headers, timeout=8)
        if not resp.ok:
            return
        runs = resp.json().get("workflow_runs") or []
        if not any(r.get("status") in {"in_progress", "queued"} for r in runs):
            return
        disp_url = f"https://api.github.com/repos/{repo}/actions/workflows/live_stream.yml/dispatches"
        d = requests.post(disp_url, headers=headers, json={"ref": "main"}, timeout=8)
        if d.status_code in {200, 201, 204}:
            logger.info("Re-dispatched active live_stream.yml so the new public upload joins the 24/7 loop.")
    except Exception as exc:  # noqa: BLE001
        logger.debug("Live stream auto-refresh skipped: %s", exc)


def set_video_thumbnail(video_id: str, thumbnail_path: str) -> bool:
    """Replace the custom thumbnail on an existing YouTube video."""
    from googleapiclient.http import MediaFileUpload

    if not video_id or not thumbnail_path or not os.path.exists(thumbnail_path):
        return False
    try:
        yt = get_youtube_service()
        yt.thumbnails().set(
            videoId=video_id,
            media_body=MediaFileUpload(thumbnail_path),
        ).execute()
        return True
    except Exception as e:
        logger.warning("Thumbnail upload: %s", e)
        return False
