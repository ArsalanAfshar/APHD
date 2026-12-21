from __future__ import annotations

import shutil
from pathlib import Path

from processor.source.cookies import cookiefile_from_env
from processor.source.pornhub import MediaMetadata

GIB = 1024**3


def require_disk_space(work_dir: Path, input_bytes: int) -> int:
    """Budget three media-sized copies plus a 3 GiB free-space reserve."""
    free = shutil.disk_usage(work_dir).free
    required = 3 * input_bytes + 3 * GIB
    if free < required:
        raise OSError(f"Insufficient runner disk: need {required} free bytes, have {free}")
    return free


def download_media(metadata: MediaMetadata, output_dir: Path, *, max_bytes: int, quality_format: str) -> Path:
    try:
        import yt_dlp
    except ImportError as error:
        raise RuntimeError("yt-dlp is required for metadata inspection and downloads") from error
    output_dir.mkdir(parents=True, exist_ok=True)
    estimated = metadata.estimated_size or max_bytes
    if estimated > max_bytes:
        raise ValueError(f"Estimated media size {estimated} exceeds cap {max_bytes}")
    require_disk_space(output_dir, min(estimated, max_bytes))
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
        "format": quality_format,
        "max_filesize": max_bytes,
        "retries": 3,
        "fragment_retries": 3,
        "continuedl": True,
        "progress_hooks": [report_progress],
        "overwrites": False,
        "ignoreerrors": False,
        "cookiefile": cookiefile_from_env(),
        "cookiesfrombrowser": None,
        # Cookie-file support is optional; proxy, certificate bypass, and DRM options remain disabled.
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        result = ydl.extract_info(metadata.canonical_url, download=True)
        if not isinstance(result, dict):
            raise RuntimeError("yt-dlp did not return a completed media record")
        prepared = Path(ydl.prepare_filename(result))
        if prepared.exists():
            return prepared
        # A postprocessor may change the extension. Select exactly one resulting media file.
        candidates = [p for p in output_dir.iterdir() if p.is_file() and p.stat().st_size > 0]
        if len(candidates) != 1:
            raise RuntimeError(f"Expected exactly one downloaded media file, found {len(candidates)}")
        return candidates[0]
