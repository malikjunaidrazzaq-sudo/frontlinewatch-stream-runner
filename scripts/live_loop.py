"""24/7 Cloud Live News Streamer for FrontlineWatch (GitHub Actions / Linux).

Resilient 3-tier video source strategy — NEVER crashes when yt-dlp is blocked on
GitHub Actions IPs or when the channel has 0 videos:

  1. Pull rendered ``.mp4`` videos from the 3 TB Google Drive Vault
     (``GOOGLE_DRIVE_SERVICE_ACCOUNT_B64`` -> ``FrontlineWatch_Vault``) first.
  2. Fall back to ``yt-dlp`` from ``@FRONTLINEWATCHOFFICIAL`` wrapped in ``try/except``.
  3. If 0 videos exist yet, stream a clean 1080p
     ``"FRONTLINEWATCH 24/7 LIVE — STAND BY"`` FFmpeg slate loop so the RTMP
     stream stays live instead of exiting with code 1.

Stops gracefully at 5h 45m (20,700s) before GitHub Actions' 6-hour job limit.
Never logs or prints ``YOUTUBE_STREAM_KEY``.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_MAX_SECONDS = 5 * 3600 + 45 * 60  # 5h 45m (20,700s)
SLATE_TITLE = "FRONTLINEWATCH 24/7 LIVE — STAND BY"


def build_ffmpeg_stream_cmd(playlist_path: Path, rtmp_url: str) -> list[str]:
    """Build YouTube-compliant RTMP stream command (2s keyframes via -g 60, AAC 48kHz)."""
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-re",
        "-stream_loop",
        "-1",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(playlist_path),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-tune",
        "zerolatency",
        "-g",
        "60",
        "-keyint_min",
        "60",
        "-sc_threshold",
        "0",
        "-b:v",
        "4000k",
        "-maxrate",
        "4500k",
        "-bufsize",
        "9000k",
        "-pix_fmt",
        "yuv420p",
        "-r",
        "30",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-f",
        "flv",
        rtmp_url,
    ]


def generate_standby_slate_image(dest_path: Path, slate_text: str = SLATE_TITLE) -> Path | None:
    """Render a clean 1920x1080 dark broadcast slate PNG with Pillow (no FFmpeg drawtext font issues)."""
    try:
        from PIL import Image, ImageDraw, ImageFont

        w, h = 1920, 1080
        img = Image.new("RGB", (w, h), (11, 15, 23))
        draw = ImageDraw.Draw(img)

        # Subtle dark newsroom gradient & tactical grid
        for y in range(0, h, 4):
            t = y / float(h)
            r = int(11 + 14 * t)
            g = int(15 + 10 * t)
            b = int(23 + 18 * t)
            draw.rectangle([(0, y), (w, y + 4)], fill=(r, g, b))

        grid_col = (28, 38, 56)
        for gx in range(0, w, 120):
            draw.line([(gx, 0), (gx, h)], fill=grid_col, width=1)
        for gy in range(0, h, 120):
            draw.line([(0, gy), (w, gy)], fill=grid_col, width=1)

        # Broadcast red top & left accent bars
        draw.rectangle([(0, 0), (w, 12)], fill=(220, 38, 38))
        draw.rectangle([(0, h - 12), (w, h)], fill=(220, 38, 38))

        # Center LIVE badge + main slate text
        font_lg = None
        font_sm = None
        for fp in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "DejaVuSans-Bold.ttf",
            "arialbd.ttf",
        ):
            try:
                font_lg = ImageFont.truetype(fp, 66)
                font_sm = ImageFont.truetype(fp, 30)
                break
            except OSError:
                continue
        if font_lg is None:
            font_lg = ImageFont.load_default()
            font_sm = ImageFont.load_default()

        # Red LIVE pill
        draw.rounded_rectangle([(820, 360), (1100, 424)], radius=32, fill=(220, 38, 38))
        draw.text((882, 376), "● LIVE STREAM", fill=(255, 255, 255), font=font_sm)

        bbox = draw.textbbox((0, 0), slate_text, font=font_lg)
        tw = bbox[2] - bbox[0]
        draw.text(((w - tw) // 2, 480), slate_text, fill=(248, 250, 252), font=font_lg)

        sub = "GLOBAL GEOPOLITICS • BREAKING INTELLIGENCE • BROADCAST RESUMING SHORTLY"
        sb = draw.textbbox((0, 0), sub, font=font_sm)
        sw = sb[2] - sb[0]
        draw.text(((w - sw) // 2, 588), sub, fill=(250, 204, 21), font=font_sm)

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(str(dest_path), format="PNG")
        return dest_path
    except Exception as exc:  # noqa: BLE001
        print(f"[livestream] Warning: Pillow slate image skipped ({exc}); using pure FFmpeg lavfi slate.")
        return None


def build_standby_slate_cmd(
    rtmp_url: str,
    *,
    slate_image: Path | None = None,
    slate_text: str = SLATE_TITLE,
) -> list[str]:
    """Build a clean 1080p 30fps H.264/AAC FFmpeg RTMP standby slate loop command."""
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-re",
    ]
    if slate_image is not None and slate_image.is_file():
        cmd.extend(["-loop", "1", "-framerate", "30", "-i", str(slate_image)])
    else:
        cmd.extend(["-f", "lavfi", "-i", "color=c=#0b0f17:s=1920x1080:r=30"])

    # Silent stereo 48 kHz AAC bed required by YouTube Live RTMP ingest
    cmd.extend(["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"])

    if slate_image is None or not slate_image.is_file():
        safe_txt = slate_text.replace(":", "\\:").replace("'", "")
        cmd.extend(
            [
                "-vf",
                f"drawtext=text='{safe_txt}':fontcolor=white:fontsize=56:x=(w-text_w)/2:y=(h-text_h)/2",
            ]
        )

    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-tune",
            "stillimage",
            "-b:v",
            "2500k",
            "-maxrate",
            "3000k",
            "-bufsize",
            "6000k",
            "-pix_fmt",
            "yuv420p",
            "-g",
            "60",
            "-r",
            "30",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ar",
            "48000",
            "-f",
            "flv",
            rtmp_url,
        ]
    )
    return cmd


def write_concat_playlist(video_files: list[Path], playlist_path: Path) -> Path:
    lines: list[str] = []
    for vf in video_files:
        escaped = str(vf.resolve()).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    playlist_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return playlist_path


def pull_vault_videos(out_dir: Path, count: int) -> list[Path]:
    """Tier 1: Pull rendered .mp4 videos from 3 TB Google Drive Vault (FrontlineWatch_Vault)."""
    try:
        from scripts.drive_vault import is_drive_vault_configured, pull_rendered_videos_for_livestream

        if not is_drive_vault_configured():
            print("[livestream] Drive Vault not configured — skipping Tier 1 Drive pull.")
            return []
        print(f"[livestream] Tier 1: Checking 3 TB Google Drive Vault for up to {count} rendered MP4(s)…")
        files = pull_rendered_videos_for_livestream(out_dir, max_videos=count)
        print(f"[livestream] Tier 1 Drive Vault returned {len(files)} playable MP4 file(s).")
        return files
    except Exception as exc:  # noqa: BLE001
        print(f"[livestream] Warning: Drive Vault pull skipped ({exc}); trying yt-dlp fallback.")
        return []


def download_channel_videos(channel_handle: str, count: int, out_dir: Path) -> list[Path]:
    """Download latest ``count`` H.264/AAC MP4 videos from YouTube channel via yt-dlp (never raises)."""
    import base64

    out_dir.mkdir(parents=True, exist_ok=True)
    handle = channel_handle.strip().lstrip("@") or "FRONTLINEWATCHOFFICIAL"
    url = f"https://www.youtube.com/@{handle}/videos"
    yt_dlp = shutil.which("yt-dlp") or shutil.which("yt-dlp.exe")
    if not yt_dlp:
        print("[livestream] Warning: yt-dlp not installed on PATH — skipping YouTube download.")
        return []

    cookies_path: Path | None = None
    cookies_b64 = (os.getenv("YOUTUBE_COOKIES_B64") or "").strip()
    if cookies_b64:
        try:
            raw_cookies = base64.b64decode(cookies_b64)
            cookies_path = out_dir / "yt_cookies.txt"
            cookies_path.write_bytes(raw_cookies)
            print("[livestream] Loaded YOUTUBE_COOKIES_B64 for authenticated yt-dlp download.")
        except Exception as exc:  # noqa: BLE001
            print(f"[livestream] Warning: could not decode YOUTUBE_COOKIES_B64 ({exc}).")
            cookies_path = None

    cmd = [
        yt_dlp,
        "--ignore-errors",
        "--no-warnings",
        "--playlist-end",
        str(max(1, min(20, int(count)))),
        "-f",
        "bestvideo[ext=mp4][vcodec^=avc1][height<=1080]+bestaudio[ext=m4a]/best[ext=mp4][height<=1080]/best[ext=mp4]",
        "--merge-output-format",
        "mp4",
        "-o",
        str(out_dir / "%(playlist_index)02d_%(id)s.%(ext)s"),
    ]
    if shutil.which("deno"):
        cmd.extend(["--js-runtimes", "deno", "--remote-components", "ejs:github"])
    elif shutil.which("node"):
        cmd.extend(["--js-runtimes", "node", "--remote-components", "ejs:github"])
    if cookies_path is not None and cookies_path.is_file():
        cmd.extend(["--cookies", str(cookies_path)])
    cmd.append(url)

    print(f"[livestream] Downloading latest {count} videos from @{handle} via yt-dlp…")
    try:
        subprocess.run(cmd, check=False, timeout=600)
    except Exception as exc:  # noqa: BLE001
        print(f"[livestream] Warning: yt-dlp failed ({exc}) — will try fallback.")
    finally:
        if cookies_path is not None and cookies_path.is_file():
            try:
                cookies_path.unlink()
            except OSError:
                pass

    files = sorted(
        [p for p in out_dir.glob("*.mp4") if p.is_file() and p.stat().st_size > 100_000],
        key=lambda p: p.name,
    )
    if not files:
        # Fallback pass without cookies using android_vr client
        fb_cmd = [
            yt_dlp,
            "--ignore-errors",
            "--no-warnings",
            "--playlist-end",
            str(max(1, min(20, int(count)))),
            "--extractor-args",
            "youtube:player_client=android_vr",
            "-f",
            "bestvideo[ext=mp4][height<=1080]+bestaudio[ext=m4a]/best[ext=mp4][height<=1080]/best[ext=mp4]",
            "--merge-output-format",
            "mp4",
            "-o",
            str(out_dir / "%(playlist_index)02d_%(id)s.%(ext)s"),
            url,
        ]
        print(f"[livestream] Trying android_vr fallback for @{handle}…")
        try:
            subprocess.run(fb_cmd, check=False, timeout=600)
        except Exception as exc:  # noqa: BLE001
            print(f"[livestream] Warning: android_vr fallback failed ({exc}).")
        files = sorted(
            [p for p in out_dir.glob("*.mp4") if p.is_file() and p.stat().st_size > 100_000],
            key=lambda p: p.name,
        )

    print(f"[livestream] yt-dlp returned {len(files)} playable MP4 file(s).")
    return files


def fetch_published_youtube_records(count: int = 20) -> list[dict[str, str]]:
    """Fetch public YouTube videos on the authenticated channel via YouTube Data API (never bot-blocked)."""
    import base64
    import json

    token_b64 = (os.getenv("YOUTUBE_TOKEN_B64") or "").strip()
    if not token_b64:
        return []
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        info = json.loads(base64.b64decode(token_b64).decode("utf-8"))
        creds = Credentials.from_authorized_user_info(info)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
        yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
        ch = yt.channels().list(part="contentDetails", mine=True).execute()
        items = ch.get("items") or []
        if not items:
            return []
        uploads_id = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        pl = yt.playlistItems().list(part="contentDetails", playlistId=uploads_id, maxResults=min(50, max(12, count * 2))).execute()
        vids = [it["contentDetails"]["videoId"] for it in (pl.get("items") or []) if it.get("contentDetails", {}).get("videoId")]
        if not vids:
            return []
        vresp = yt.videos().list(part="snippet,status", id=",".join(vids[:50])).execute()
        published: list[dict[str, str]] = []
        for v in vresp.get("items") or []:
            if (v.get("status") or {}).get("privacyStatus") != "public":
                continue
            published.append({
                "video_id": str(v.get("id") or ""),
                "title": str((v.get("snippet") or {}).get("title") or ""),
            })
        return published
    except Exception as exc:  # noqa: BLE001
        print(f"[livestream] Warning: YouTube API public list skipped ({exc}).")
        return []


def _filter_published_vault_videos(vault_files: list[Path], published: list[dict[str, str]]) -> list[Path]:
    """Keep ONLY Drive Vault MP4s that match a public YouTube video on the channel."""
    import json
    import re

    if not vault_files or not published:
        return []
    pub_ids = {p["video_id"] for p in published if p.get("video_id")}
    pub_titles = [p["title"].lower() for p in published if p.get("title")]

    # Map public youtube_video_id -> story_id from data/phase2/video_analytics.jsonl
    story_ids: set[str] = set()
    analytics_path = REPO_ROOT / "data" / "phase2" / "video_analytics.jsonl"
    if analytics_path.is_file():
        for line in analytics_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if str(row.get("youtube_video_id") or "") in pub_ids and row.get("story_id"):
                story_ids.add(str(row["story_id"]).lower())

    kept: list[Path] = []
    for p in vault_files:
        name_low = p.name.lower()
        if any(sid in name_low for sid in story_ids) or any(vid.lower() in name_low for vid in pub_ids):
            kept.append(p)
            continue
        name_tokens = {w for w in re.findall(r"[a-z0-9]{4,}", name_low) if w not in {"vault", "video", "preview"}}
        if name_tokens and any(len(name_tokens & set(re.findall(r"[a-z0-9]{4,}", t))) >= 2 for t in pub_titles):
            kept.append(p)
    return kept


def pull_published_vault_videos(out_dir: Path, count: int) -> list[Path]:
    """Pull clean YouTube-published MP4s from ``FrontlineWatch_Vault/youtube_published/`` (zero cookies)."""
    try:
        from scripts.drive_vault import is_drive_vault_configured, pull_published_youtube_videos_for_livestream

        if not is_drive_vault_configured():
            return []
        print(f"[livestream] Checking Drive Vault youtube_published/ for up to {count} MP4(s)…")
        files = pull_published_youtube_videos_for_livestream(out_dir, max_videos=count)
        print(f"[livestream] Drive youtube_published/ returned {len(files)} playable MP4 file(s).")
        return files
    except Exception as exc:  # noqa: BLE001
        print(f"[livestream] Warning: Drive youtube_published/ pull skipped ({exc}).")
        return []


def collect_livestream_videos(
    channel_handle: str,
    count: int,
    work_dir: Path,
) -> tuple[list[Path], str]:
    """Resolve playable MP4s from YouTube/Drive (yt-dlp -> youtube_published Drive -> YouTube-API-verified Drive -> Standby Slate)."""
    yt_videos = download_channel_videos(channel_handle, count, work_dir / "yt_videos")
    if yt_videos:
        return yt_videos, "yt_dlp"

    published_vault = pull_published_vault_videos(work_dir / "published_vault", count)
    if published_vault:
        return published_vault, "youtube_published_drive"

    published = fetch_published_youtube_records(count)
    if published:
        vault_videos = pull_vault_videos(work_dir / "vault_videos", max(count * 2, 20))
        verified = _filter_published_vault_videos(vault_videos, published)[:count]
        if verified:
            print(f"[livestream] Verified {len(verified)} Drive MP4(s) against public YouTube uploads.")
            return verified, "youtube_verified_drive"

    return [], "standby_slate"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FrontlineWatch 24/7 Cloud Live News Streamer")
    parser.add_argument(
        "--channel",
        default=os.getenv("YOUTUBE_CHANNEL_HANDLE", "FRONTLINEWATCHOFFICIAL"),
        help="YouTube channel handle without @ (default: FRONTLINEWATCHOFFICIAL).",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=12,
        help="Number of latest channel videos to loop (default: 12).",
    )
    parser.add_argument(
        "--max-seconds",
        type=int,
        default=DEFAULT_MAX_SECONDS,
        help="Graceful stop duration in seconds (default: 20700 = 5h 45m).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify dependencies, 3-tier fallback, and playlist builder without streaming.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    stream_key = (os.getenv("YOUTUBE_STREAM_KEY") or "").strip()

    if args.dry_run:
        print(
            f"[livestream] Dry run OK: channel=@{args.channel} count={args.count} "
            f"max_seconds={args.max_seconds} key_set={bool(stream_key)}"
        )
        return 0

    if not stream_key:
        print("[livestream] ERROR: YOUTUBE_STREAM_KEY secret is not set.", file=sys.stderr)
        return 2

    work_dir = Path(tempfile.gettempdir()) / "fw_livestream"
    work_dir.mkdir(parents=True, exist_ok=True)
    rtmp_url = f"rtmps://a.rtmps.youtube.com:443/live2/{stream_key}"

    videos, source_mode = collect_livestream_videos(args.channel, args.count, work_dir)
    if videos:
        playlist_path = write_concat_playlist(videos, work_dir / "playlist.txt")
        cmd = build_ffmpeg_stream_cmd(playlist_path, rtmp_url)
        print(
            f"[livestream] Starting zero-CPU RTMP loop ({len(videos)} videos from {source_mode}) — "
            f"auto-stopping cleanly after {args.max_seconds // 60} minutes."
        )
    else:
        print(
            "[livestream] Tier 3: 0 videos available from Drive Vault or YouTube — "
            f"streaming 1080p '{SLATE_TITLE}' standby slate loop."
        )
        slate_png = generate_standby_slate_image(work_dir / "standby_slate.png", SLATE_TITLE)
        cmd = build_standby_slate_cmd(rtmp_url, slate_image=slate_png, slate_text=SLATE_TITLE)

    started = time.monotonic()
    stop_requested = False
    active_proc: subprocess.Popen | None = None

    def _stop_handler(signum, _frame):
        nonlocal stop_requested
        stop_requested = True
        print(f"[livestream] Received signal {signum} — stopping FFmpeg cleanly.")
        if active_proc is not None and active_proc.poll() is None:
            active_proc.terminate()

    signal.signal(signal.SIGTERM, _stop_handler)
    signal.signal(signal.SIGINT, _stop_handler)

    consecutive_fast_fails = 0
    try:
        while not stop_requested:
            remaining = args.max_seconds - (time.monotonic() - started)
            if remaining <= 10:
                print("[livestream] Reached graceful cycle limit — exiting cleanly.")
                return 0

            attempt_start = time.monotonic()
            active_proc = subprocess.Popen(cmd)
            while active_proc.poll() is None:
                if stop_requested or (time.monotonic() - started >= args.max_seconds):
                    print("[livestream] Reached 5h 45m graceful limit — terminating FFmpeg cleanly.")
                    active_proc.terminate()
                    try:
                        active_proc.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        active_proc.kill()
                    return 0
                time.sleep(5)

            rc = int(active_proc.returncode or 0)
            if stop_requested or (time.monotonic() - started >= args.max_seconds):
                return 0

            attempt_dur = time.monotonic() - attempt_start
            if attempt_dur < 30.0:
                consecutive_fast_fails += 1
            else:
                consecutive_fast_fails = 0

            if consecutive_fast_fails >= 5:
                print(
                    f"[livestream] FFmpeg failed {consecutive_fast_fails} times in a row "
                    f"(<30s each, last exit code {rc}) — aborting.",
                    file=sys.stderr,
                )
                return rc or 1

            print(
                f"[livestream] FFmpeg exited with code {rc} after {attempt_dur:.0f}s — "
                "reconnecting RTMP stream in 5s…"
            )
            time.sleep(5)
        return 0
    finally:
        if active_proc is not None and active_proc.poll() is None:
            active_proc.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
