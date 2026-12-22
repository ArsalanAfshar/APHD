from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest

from processor.downloader import (
    DEFAULT_MAX_MEDIA_BYTES,
    GIB,
    _choose_format,
    _encode_capped,
    create_midpoint_thumbnail,
    create_source_thumbnail,
    prepare_streamable_media,
    require_disk_space,
)
from processor.ranking import rank_media
from processor.source.pornhub import MediaMetadata
from processor.verification import verify_file


def test_sha256_and_size_verification(tmp_path: Path):
    path = tmp_path / "fixture.mp4"
    data = b"authorized fixture" * 100
    path.write_bytes(data)
    size, digest = verify_file(path, max_bytes=10_000)
    assert size == len(data)
    assert digest == hashlib.sha256(data).hexdigest()


def test_verification_rejects_oversize_and_missing_file(tmp_path: Path):
    path = tmp_path / "file.bin"
    path.write_bytes(b"123456")
    with pytest.raises(ValueError, match="exceeds"):
        verify_file(path, max_bytes=5)
    with pytest.raises(ValueError, match="missing"):
        verify_file(tmp_path / "absent", max_bytes=10)


def test_disk_budget_requires_three_copies_plus_reserve(tmp_path: Path, monkeypatch):
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr("processor.downloader.shutil.disk_usage", lambda _: usage._replace(free=3 * GIB + 3 * 1024))
    assert require_disk_space(tmp_path, 1024) >= 3 * 1024
    monkeypatch.setattr("processor.downloader.shutil.disk_usage", lambda _: usage._replace(free=3 * GIB + 3 * 1024 - 1))
    with pytest.raises(OSError, match="Insufficient runner disk"):
        require_disk_space(tmp_path, 1024)


def _metadata(formats: list[dict]) -> MediaMetadata:
    return MediaMetadata(
        external_id="video-1", canonical_url="https://www.pornhub.com/view_video.php?viewkey=video-1",
        title="fixture", creator_id="creator-1", description=None, published_at=None,
        duration_seconds=600, quality=None, mime_type=None, estimated_size=500 * 1024**2,
        raw={"duration": 600, "formats": formats},
    )


def test_format_selection_prioritizes_quality_that_fits_cap():
    metadata = _metadata([
        {"format_id": "720", "height": 720, "vcodec": "avc1", "acodec": "none", "filesize": 350 * 1024**2, "tbr": 4000},
        {"format_id": "480", "height": 480, "vcodec": "avc1", "acodec": "none", "filesize": 180 * 1024**2, "tbr": 2000},
        {"format_id": "360", "height": 360, "vcodec": "avc1", "acodec": "none", "filesize": 100 * 1024**2, "tbr": 1000},
        {"format_id": "audio", "vcodec": "none", "acodec": "aac", "filesize": 10 * 1024**2, "abr": 128},
    ])
    selected, estimate = _choose_format(
        metadata, max_bytes=200 * 1024**2, source_max_bytes=GIB, fallback="fallback",
    )
    assert selected == "480+audio"
    assert estimate == 190 * 1024**2


def test_format_selection_falls_back_to_source_for_360p_transcode():
    metadata = _metadata([
        {"format_id": "1080", "height": 1080, "vcodec": "avc1", "acodec": "aac", "filesize": 700 * 1024**2, "tbr": 9000},
        {"format_id": "720", "height": 720, "vcodec": "avc1", "acodec": "aac", "filesize": 500 * 1024**2, "tbr": 6000},
    ])
    selected, estimate = _choose_format(
        metadata, max_bytes=DEFAULT_MAX_MEDIA_BYTES, source_max_bytes=GIB, fallback="fallback",
    )
    assert selected == "1080"
    assert estimate == 700 * 1024**2


def test_unknown_format_sizes_use_size_filtered_quality_fallback():
    metadata = _metadata([
        {"format_id": "720", "height": 720, "vcodec": "avc1", "acodec": "aac"},
        {"format_id": "480", "height": 480, "vcodec": "avc1", "acodec": "aac"},
    ])
    selected, estimate = _choose_format(
        metadata, max_bytes=DEFAULT_MAX_MEDIA_BYTES, source_max_bytes=GIB, fallback="fallback",
    )
    assert estimate is None
    assert "best[height<=720][height>480][filesize<=419430400]" in selected
    assert "best[height<=480][height>360][filesize<=419430400]" in selected


def test_format_selection_rejects_sources_above_download_ceiling():
    metadata = _metadata([
        {"format_id": "720", "height": 720, "vcodec": "avc1", "acodec": "aac", "filesize": GIB + 1},
    ])
    with pytest.raises(ValueError, match="download ceiling"):
        _choose_format(metadata, max_bytes=DEFAULT_MAX_MEDIA_BYTES, source_max_bytes=GIB, fallback="fallback")


def test_encode_retries_with_lower_bitrate_until_under_hard_cap(tmp_path: Path, monkeypatch):
    source, output = tmp_path / "source.webm", tmp_path / "output.mp4"
    source.write_bytes(b"source")
    calls = []

    def fake_ffmpeg(args: list[str]) -> None:
        calls.append(args)
        output.write_bytes(b"x" * (120 if len(calls) == 1 else 80))

    monkeypatch.setattr("processor.downloader._run_ffmpeg", fake_ffmpeg)
    _encode_capped(source, output, max_bytes=100, duration=600, target_height=360)
    assert len(calls) == 2
    assert output.stat().st_size == 80
    video_filter = calls[0][calls[0].index("-vf") + 1]
    assert "scale=-2:360:force_original_aspect_ratio=decrease" in video_filter
    assert "pad=ceil(iw/2)*2:ceil(ih/2)*2" in video_filter
    assert "2" in calls[0]


def test_source_thumbnail_is_downloaded_and_normalized_locally(tmp_path: Path, monkeypatch):
    output = tmp_path / "source-thumbnail.jpg"
    seen_request = {}
    seen_ffmpeg = {}

    class Response:
        status_code = 200
        headers = {"Content-Type": "image/jpeg", "Content-Length": "8"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size):
            assert chunk_size == 64 * 1024
            yield b"original"

    def fake_get(url, **kwargs):
        seen_request.update(url=url, **kwargs)
        return Response()

    def fake_ffmpeg(args, **kwargs):
        seen_ffmpeg.update(args=args, **kwargs)
        seen_ffmpeg["source_bytes"] = Path(args[args.index("-i") + 1]).read_bytes()
        Path(args[-1]).write_bytes(b"normalized-jpeg")

    monkeypatch.setattr("processor.downloader.requests.get", fake_get)
    monkeypatch.setattr("processor.downloader.subprocess.run", fake_ffmpeg)
    assert create_source_thumbnail(
        "https://pix-cdn77.phncdn.com/thumb.jpg?signature=abc", output,
    ) == output
    assert output.read_bytes() == b"normalized-jpeg"
    assert seen_request["allow_redirects"] is False
    assert seen_request["timeout"] == (5, 20)
    assert seen_ffmpeg["source_bytes"] == b"original"
    assert seen_ffmpeg["args"][-1] == str(output)
    assert seen_ffmpeg["timeout"] == 30


def test_source_thumbnail_rejects_untrusted_redirect(tmp_path: Path, monkeypatch):
    class Response:
        status_code = 302
        headers = {"Location": "https://example.com/image.jpg"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    calls = []
    monkeypatch.setattr("processor.downloader.requests.get", lambda url, **kwargs: (calls.append(url), Response())[1])
    with pytest.raises(ValueError, match="redirect left"):
        create_source_thumbnail("https://phncdn.com/image.jpg", tmp_path / "thumb.jpg")
    assert calls == ["https://phncdn.com/image.jpg"]


def test_missing_thumbnail_is_captured_from_video_midpoint(tmp_path: Path, monkeypatch):
    video = tmp_path / "video.mp4"
    output = tmp_path / "frame.jpg"
    video.write_bytes(b"video")
    calls = []

    def fake_ffmpeg(args: list[str]) -> None:
        calls.append(args)
        output.write_bytes(b"x" * (600_000 if len(calls) == 1 else 200_000))

    monkeypatch.setattr("processor.downloader._run_ffmpeg", fake_ffmpeg)
    assert create_midpoint_thumbnail(video, output, duration_seconds=120) == output
    assert output.stat().st_size == 200_000
    assert calls[0][calls[0].index("-ss") + 1] == "60.000"
    assert "-threads" in calls[0] and calls[0][calls[0].index("-threads") + 1] == "1"


def test_prepare_streamable_transcodes_unsupported_video_to_h264_mp4(tmp_path: Path, monkeypatch):
    source = tmp_path / "source.webm"
    source.write_bytes(b"webm")
    from processor.downloader import VideoFileInfo

    probes = iter([
        VideoFileInfo(120, 1920, 1080, "vp9", "opus", "matroska,webm"),
        VideoFileInfo(120, 640, 360, "h264", "aac", "mov,mp4,m4a,3gp,3g2,mj2"),
    ])
    monkeypatch.setattr("processor.downloader.probe_video", lambda path: next(probes))

    def fake_encode(src: Path, dst: Path, *, max_bytes: int, duration: int, target_height: int) -> None:
        assert target_height == 360
        dst.write_bytes(b"prepared")

    monkeypatch.setattr("processor.downloader._encode_capped", fake_encode)
    result = prepare_streamable_media(source, tmp_path, max_bytes=DEFAULT_MAX_MEDIA_BYTES, force_360=True)
    assert result.suffix == ".mp4"
    assert result.stat().st_size == len(b"prepared")


def test_ranking_prefers_popular_recent_items():
    low = rank_media({"view_count": 1, "upload_date": "20000101"}, reliability=0.7)
    high = rank_media({"view_count": 1_000_000, "upload_date": "20991231"}, reliability=0.9)
    assert 0 <= low <= 1
    assert 0 <= high <= 1
    assert high > low
