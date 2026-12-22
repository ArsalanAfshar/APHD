from __future__ import annotations

import json
import math
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests

from processor.source.cookies import cookiefile_from_env
from processor.source.pornhub import MediaMetadata

MIB = 1024**2
GIB = 1024**3
DEFAULT_MAX_MEDIA_BYTES = 400 * MIB
MAX_SOURCE_MEDIA_BYTES = GIB
QUALITY_TIERS = (720, 480, 360)


@dataclass(frozen=True)
class VideoFileInfo:
    duration_seconds: int
    width: int
    height: int
    video_codec: str
    audio_codec: str | None
    format_name: str

    @property
    def quality(self) -> str:
        return f"{self.height}p"

    @property
    def mime_type(self) -> str:
        return "video/mp4"


def require_disk_space(work_dir: Path, input_bytes: int) -> int:
    """Budget three media-sized copies plus a 3 GiB free-space reserve."""
    free = shutil.disk_usage(work_dir).free
    required = 3 * input_bytes + 3 * GIB
    if free < required:
        raise OSError(f"Insufficient runner disk: need {required} free bytes, have {free}")
    return free


def _estimated_format_bytes(fmt: dict, duration: float | None) -> int | None:
    for key in ("filesize", "filesize_approx"):
        value = fmt.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    bitrate = fmt.get("tbr") or fmt.get("vbr") or fmt.get("abr")
    if duration and isinstance(bitrate, (int, float)) and bitrate > 0:
        # yt-dlp bitrates are in kbit/s; include a small muxing/estimate margin.
        return math.ceil(duration * float(bitrate) * 1000 / 8 * 1.08)
    return None


def _quality_tier(height: int) -> int | None:
    if 480 < height <= 720:
        return 720
    if 360 < height <= 480:
        return 480
    if height == 360:
        return 360
    return None


def _format_candidates(metadata: MediaMetadata) -> list[dict]:
    raw_formats = metadata.raw.get("formats") or []
    formats = [item for item in raw_formats if isinstance(item, dict) and item.get("format_id")]
    duration_value = metadata.duration_seconds or metadata.raw.get("duration")
    duration = float(duration_value) if isinstance(duration_value, (int, float)) and duration_value > 0 else None
    audio_formats = [item for item in formats if item.get("acodec") not in (None, "none") and item.get("vcodec") == "none"]
    audio_formats.sort(
        key=lambda item: (
            int(item.get("abr") or item.get("tbr") or 0),
            _estimated_format_bytes(item, duration) or 0,
        ),
        reverse=True,
    )
    best_audio = audio_formats[0] if audio_formats else None
    candidates: list[dict] = []
    for item in formats:
        height = item.get("height")
        if not isinstance(height, (int, float)) or int(height) < 360:
            continue
        height = int(height)
        video_codec = item.get("vcodec")
        if video_codec in (None, "none"):
            continue
        fmt_size = _estimated_format_bytes(item, duration)
        audio_codec = item.get("acodec")
        if audio_codec not in (None, "none"):
            if fmt_size is not None:
                candidates.append({
                    "selector": str(item["format_id"]), "height": height, "size": fmt_size,
                    "bitrate": float(item.get("tbr") or 0), "video_codec": str(video_codec),
                })
        elif best_audio is not None:
            audio_size = _estimated_format_bytes(best_audio, duration)
            if fmt_size is not None and audio_size is not None:
                candidates.append({
                    "selector": f"{item['format_id']}+{best_audio['format_id']}",
                    "height": height, "size": fmt_size + audio_size,
                    "bitrate": float(item.get("tbr") or item.get("vbr") or 0),
                    "video_codec": str(video_codec),
                })
    # Some extractors omit audio-only representations from `formats`; yt-dlp's
    # bestvideo+bestaudio selector still resolves that pair, and the combined
    # estimate is conservatively approximated from the selected video size.
    return candidates


def _bounded_format_fallback(max_bytes: int, fallback: str) -> str:
    size_filter = f"[filesize<={max_bytes}]"
    tiers = ((720, 480), (480, 360))
    selectors: list[str] = []
    for upper, lower in tiers:
        band = f"[height<={upper}][height>{lower}]"
        selectors.extend((
            f"best{band}{size_filter}",
            f"bestvideo{band}{size_filter}+bestaudio",
        ))
    selectors.extend((f"best[height=360]{size_filter}", f"bestvideo[height=360]{size_filter}+bestaudio"))
    selectors.extend(("bestvideo[height>=360]+bestaudio", "best[height>=360]", fallback))
    return "/".join(selectors)


def _choose_format(metadata: MediaMetadata, *, max_bytes: int, source_max_bytes: int, fallback: str) -> tuple[str, int | None]:
    candidates = _format_candidates(metadata)
    if not candidates:
        return _bounded_format_fallback(max_bytes, fallback), None
    for tier in QUALITY_TIERS:
        eligible = [item for item in candidates if _quality_tier(item["height"]) == tier and item["size"] <= max_bytes]
        if eligible:
            selected = max(
                eligible,
                key=lambda item: (
                    item["height"],
                    item["video_codec"].startswith(("avc1", "h264")),
                    item["bitrate"],
                ),
            )
            return selected["selector"], selected["size"]

    # No pre-encoded rendition fits the final budget. Download the highest-quality source
    # rendition within the temporary source ceiling, then encode it to 360p under the final cap.
    source_candidates = [item for item in candidates if item["size"] <= source_max_bytes]
    if not source_candidates:
        raise ValueError(f"No available source format fits the {source_max_bytes}-byte download ceiling")
    selected = max(source_candidates, key=lambda item: (item["height"], -item["size"]))
    return selected["selector"], selected["size"]


def probe_video(path: Path) -> VideoFileInfo:
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries",
                "format=duration,format_name:stream=codec_type,codec_name,width,height,duration",
                "-of", "json", str(path),
            ],
            check=True, capture_output=True, text=True,
        )
    except FileNotFoundError as error:
        raise RuntimeError("ffprobe is required to validate duration and Telegram streaming metadata") from error
    except subprocess.CalledProcessError as error:
        raise ValueError(f"ffprobe could not read downloaded video: {error.stderr[-500:]}") from error
    try:
        data = json.loads(result.stdout)
        streams = data.get("streams") or []
        video = next(item for item in streams if item.get("codec_type") == "video")
        audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
        duration_value = (data.get("format") or {}).get("duration") or video.get("duration")
        duration = float(duration_value)
        width, height = int(video["width"]), int(video["height"])
        codec = str(video.get("codec_name") or "")
        audio_codec = str(audio.get("codec_name") or "") if audio else None
        format_name = str((data.get("format") or {}).get("format_name") or "")
    except (ValueError, TypeError, KeyError, StopIteration) as error:
        raise ValueError("Downloaded file has incomplete or invalid video metadata") from error
    if duration <= 0 or width <= 0 or height <= 0 or not codec:
        raise ValueError("Downloaded file is missing a positive duration or video dimensions")
    return VideoFileInfo(max(1, round(duration)), width, height, codec, audio_codec, format_name)


def _run_ffmpeg(args: list[str]) -> None:
    try:
        subprocess.run(args, check=True, capture_output=True, text=True)
    except FileNotFoundError as error:
        raise RuntimeError("ffmpeg is required to make videos streamable and enforce the 400 MiB limit") from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "").strip()[-1200:]
        raise RuntimeError(f"ffmpeg media preparation failed: {detail}") from error


def _remux_faststart(source: Path, output: Path) -> None:
    _run_ffmpeg([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart",
        "-f", "mp4", str(output),
    ])


def _encode_capped(source: Path, output: Path, *, max_bytes: int, duration: int, target_height: int) -> None:
    audio_bitrate = 96_000
    total_bitrate = max(160_000, int(max_bytes * 8 / duration * 0.88))
    video_bitrate = max(64_000, total_bitrate - audio_bitrate)
    for attempt in range(3):
        _run_ffmpeg([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
            "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
            "-vf", (
                f"scale=-2:{target_height}:force_original_aspect_ratio=decrease,"
                "pad=ceil(iw/2)*2:ceil(ih/2)*2"
            ),
            "-filter_threads", "2", "-threads", "2",
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-b:v", str(video_bitrate), "-maxrate", str(video_bitrate), "-bufsize", str(video_bitrate * 2),
            "-c:a", "aac", "-b:a", str(audio_bitrate), "-movflags", "+faststart", "-f", "mp4", str(output),
        ])
        size = output.stat().st_size
        if 0 < size <= max_bytes:
            return
        if size <= 0:
            raise ValueError("ffmpeg produced an empty output file")
        video_bitrate = max(48_000, int(video_bitrate * max_bytes / size * 0.88))
        if attempt < 2:
            print(f"stage=transcode_retry output_bytes={size} cap_bytes={max_bytes}", flush=True)
    raise ValueError(f"Could not encode video under the configured {max_bytes}-byte cap")


def create_midpoint_thumbnail(path: Path, output: Path, *, duration_seconds: int) -> Path:
    """Capture a compact JPEG from the midpoint for media without a source thumbnail."""
    seek_seconds = max(0.1, duration_seconds / 2)
    for quality in (7, 11, 15):
        _run_ffmpeg([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{seek_seconds:.3f}",
            "-i", str(path), "-frames:v", "1", "-vf", "scale='min(960,iw)':-2",
            "-threads", "1", "-q:v", str(quality), "-f", "image2", str(output),
        ])
        size = output.stat().st_size if output.is_file() else 0
        if 0 < size <= 512 * 1024:
            print(f"stage=thumbnail_frame bytes={size} at_seconds={seek_seconds:.1f}", flush=True)
            return output
    raise ValueError("Could not create a compact midpoint thumbnail under 512 KiB")


def _trusted_thumbnail_url(raw: str) -> bool:
    try:
        parsed = urlparse(raw)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and not parsed.username and not parsed.password and (
        host == "pornhub.com" or host.endswith(".pornhub.com")
        or host == "phncdn.com" or host.endswith(".phncdn.com")
    )


def create_source_thumbnail(raw_url: str, output: Path, *, max_download_bytes: int = 8 * MIB) -> Path:
    """Fetch a trusted source thumbnail and normalize it to a compact JPEG for Telegram."""
    if not _trusted_thumbnail_url(raw_url):
        raise ValueError("Source thumbnail URL is not an allowed HTTPS Pornhub/CDN URL")
    output.parent.mkdir(parents=True, exist_ok=True)
    source_path = output.with_name(f".{output.stem}.source-image")
    current_url = raw_url
    try:
        for _ in range(4):
            if not _trusted_thumbnail_url(current_url):
                raise ValueError("Source thumbnail redirect left the trusted HTTPS host allowlist")
            with requests.get(current_url, stream=True, timeout=(5, 20), allow_redirects=False) as response:
                if 300 <= response.status_code < 400:
                    location = response.headers.get("Location")
                    if not location:
                        raise ValueError("Source thumbnail redirect had no Location header")
                    current_url = urljoin(current_url, location)
                    continue
                response.raise_for_status()
                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if not content_type.startswith("image/"):
                    raise ValueError(f"Source thumbnail was not an image ({content_type or 'unknown content type'})")
                declared_size = response.headers.get("Content-Length")
                if declared_size and int(declared_size) > max_download_bytes:
                    raise ValueError("Source thumbnail exceeds the download size limit")
                total = 0
                with source_path.open("wb") as source:
                    for chunk in response.iter_content(chunk_size=64 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_download_bytes:
                            raise ValueError("Source thumbnail exceeds the download size limit")
                        source.write(chunk)
                if total == 0:
                    raise ValueError("Source thumbnail download was empty")
                break
        else:
            raise ValueError("Source thumbnail redirected too many times")

        for quality in (7, 11, 15):
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source_path),
                "-frames:v", "1", "-vf", "scale='min(960,iw)':-2", "-threads", "1",
                "-q:v", str(quality), "-f", "image2", str(output),
            ], check=True, capture_output=True, text=True, timeout=30)
            size = output.stat().st_size if output.is_file() else 0
            if 0 < size <= 512 * 1024:
                print(f"stage=source_thumbnail_ready bytes={size}", flush=True)
                return output
        raise ValueError("Could not normalize the source thumbnail under 512 KiB")
    finally:
        source_path.unlink(missing_ok=True)


def prepare_streamable_media(
    path: Path, output_dir: Path, *, max_bytes: int, force_360: bool = False,
) -> Path:
    if not 0 < max_bytes <= DEFAULT_MAX_MEDIA_BYTES:
        raise ValueError(f"Final media cap must be between 1 and {DEFAULT_MAX_MEDIA_BYTES} bytes")
    if not path.is_file() or path.stat().st_size <= 0:
        raise ValueError("Downloaded media is missing or empty")
    info = probe_video(path)
    if path.stat().st_size > MAX_SOURCE_MEDIA_BYTES:
        raise ValueError(f"Source rendition exceeds the {MAX_SOURCE_MEDIA_BYTES}-byte download ceiling")

    is_mp4 = any(token in info.format_name.split(",") for token in ("mp4", "mov"))
    telegram_codecs = info.video_codec == "h264" and info.audio_codec in (None, "aac")
    output = output_dir / f"{path.stem}.streamable.mp4"
    remux_ok = False
    if is_mp4 and telegram_codecs and info.height <= 720:
        try:
            _remux_faststart(path, output)
            remux_ok = output.is_file() and 0 < output.stat().st_size <= max_bytes
        except RuntimeError:
            remux_ok = False
    if remux_ok:
        print(f"stage=media_remuxed bytes={output.stat().st_size} duration={info.duration_seconds}s", flush=True)
        return output

    target_height = 360 if force_360 or path.stat().st_size > max_bytes else min(720, info.height)
    target_height = max(360, target_height)
    _encode_capped(path, output, max_bytes=max_bytes, duration=info.duration_seconds, target_height=target_height)
    final_info = probe_video(output)
    if final_info.duration_seconds <= 0 or output.stat().st_size > max_bytes:
        raise ValueError("Prepared MP4 failed duration/size validation")
    print(
        f"stage=media_transcoded bytes={output.stat().st_size} quality={final_info.quality} "
        f"duration={final_info.duration_seconds}s streaming=faststart",
        flush=True,
    )
    return output


def download_media(
    metadata: MediaMetadata,
    output_dir: Path,
    *,
    max_bytes: int,
    quality_format: str,
    source_max_bytes: int = MAX_SOURCE_MEDIA_BYTES,
    resource_multiplier: int = 1,
) -> Path:
    try:
        import yt_dlp
    except ImportError as error:
        raise RuntimeError("yt-dlp is required for metadata inspection and downloads") from error
    if not 0 < max_bytes <= DEFAULT_MAX_MEDIA_BYTES:
        raise ValueError(f"MAX_MEDIA_BYTES must be between 1 and {DEFAULT_MAX_MEDIA_BYTES}")
    source_max_bytes = min(max(1, source_max_bytes), MAX_SOURCE_MEDIA_BYTES)
    output_dir.mkdir(parents=True, exist_ok=True)
    selected_format, selected_size = _choose_format(
        metadata, max_bytes=max_bytes, source_max_bytes=source_max_bytes, fallback=quality_format,
    )
    estimate = selected_size or min(metadata.estimated_size or source_max_bytes, source_max_bytes)
    require_disk_space(output_dir, min(estimate, source_max_bytes) * max(1, min(resource_multiplier, 4)))
    output = str(output_dir / "%(id)s.%(ext)s")
    last_progress = {"percent": -1}

    def report_progress(status: dict) -> None:
        if status.get("status") == "finished":
            print(f"stage=download_complete bytes={status.get('total_bytes') or status.get('downloaded_bytes', 0)}", flush=True)
            return
        if status.get("status") != "downloading":
            return
        total = status.get("total_bytes") or status.get("total_bytes_estimate")
        downloaded = int(status.get("downloaded_bytes") or 0)
        percent = int(downloaded * 100 / total) if total else -1
        if percent >= 0 and (percent == 100 or percent // 5 > last_progress["percent"] // 5):
            last_progress["percent"] = percent
            print(f"stage=download progress={percent}% downloaded_bytes={downloaded} total_bytes={int(total)}", flush=True)

    options = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "outtmpl": output,
        "format": selected_format,
        "max_filesize": source_max_bytes,
        "retries": 3,
        "fragment_retries": 3,
        "continuedl": True,
        "progress_hooks": [report_progress],
        "overwrites": False,
        "ignoreerrors": False,
        "cookiefile": cookiefile_from_env(),
        "cookiesfrombrowser": None,
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        result = ydl.extract_info(metadata.canonical_url, download=True)
        if not isinstance(result, dict):
            raise RuntimeError("yt-dlp did not return a completed media record")
        prepared = Path(ydl.prepare_filename(result))
        if not prepared.exists():
            candidates = [p for p in output_dir.iterdir() if p.is_file() and p.stat().st_size > 0]
            if len(candidates) != 1:
                raise RuntimeError(f"Expected exactly one resulting media file, found {len(candidates)}")
            prepared = candidates[0]
    return prepare_streamable_media(
        prepared, output_dir, max_bytes=max_bytes,
        force_360=selected_size is not None and selected_size > max_bytes,
    )
