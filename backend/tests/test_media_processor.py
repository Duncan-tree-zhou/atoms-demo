"""Unit & real-tool tests for Pillow image and ffmpeg/ffprobe MP4 processing."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from atoms_backend.db.models.media_model import MediaVariantName
from atoms_backend.errors import ErrorCode
from atoms_backend.services.media_processor import (
    MediaProcessingError,
    process_image_file,
    process_video_file,
)
from atoms_backend.services.media_validation import (
    AGENT_PREVIEW_MAX_BYTES,
    RangeNotSatisfiableError,
    parse_http_range,
)


def _create_exif_rotated_jpeg(
    path: Path, *, width: int = 320, height: int = 160
) -> None:
    """Create a JPEG with EXIF Orientation=6 (90° CW) and GPS tags."""
    img = Image.new("RGB", (width, height), (210, 90, 40))
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: Rotate 90 CW -> transposed size (160, 320)
    exif[0x010F] = "TestCameraMake"
    exif[0x8825] = {1: "N", 2: (37.0, 46.0, 30.0)}  # GPSInfo
    img.save(path, format="JPEG", exif=exif.tobytes(), quality=90)


def test_process_image_normalizes_exif_strips_metadata_and_builds_variants(
    tmp_path: Path,
) -> None:
    """Images normalize EXIF orientation, strip EXIF/GPS, and build 4 variants."""
    src = tmp_path / "rotated.jpg"
    _create_exif_rotated_jpeg(src, width=320, height=160)
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    result = process_image_file(src, declared_mime="image/jpeg", work_dir=work_dir)
    assert result.mime_type == "image/jpeg"
    # EXIF Orientation=6 rotates 320x160 -> 160x320.
    assert result.width == 160
    assert result.height == 320
    assert result.duration_ms is None

    by_name = {v.variant_name: v for v in result.variants}
    assert set(by_name.keys()) == {
        MediaVariantName.THUMB,
        MediaVariantName.WEB,
        MediaVariantName.SOURCE,
        MediaVariantName.AGENT_PREVIEW,
    }
    assert by_name[MediaVariantName.WEB].mime_type == "image/webp"
    assert by_name[MediaVariantName.THUMB].mime_type == "image/webp"
    assert by_name[MediaVariantName.AGENT_PREVIEW].mime_type == "image/jpeg"
    assert by_name[MediaVariantName.AGENT_PREVIEW].size_bytes <= AGENT_PREVIEW_MAX_BYTES

    # Verify ALL EXIF/GPS metadata is stripped from source and variants.
    for variant in result.variants:
        with Image.open(variant.path) as out:
            assert len(out.getexif()) == 0
            assert "exif" not in out.info


def test_process_image_rejects_svg_disguised_as_png(tmp_path: Path) -> None:
    """SVG bytes disguised with declared image/png are rejected with 415."""
    svg = tmp_path / "evil.png"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        encoding="utf-8",
    )
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    with pytest.raises(MediaProcessingError) as exc_info:
        process_image_file(svg, declared_mime="image/png", work_dir=work_dir)
    assert exc_info.value.status_code == 415
    assert exc_info.value.code == ErrorCode.UNSUPPORTED_MEDIA_TYPE


def test_process_image_rejects_over_40mp_bomb(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Images exceeding the pixel limit fail with 422 media_validation_failed."""
    src = tmp_path / "large.png"
    Image.new("RGB", (200, 200), (10, 20, 30)).save(src, format="PNG")
    monkeypatch.setattr(
        "atoms_backend.services.media_processor.MAX_IMAGE_PIXELS",
        10_000,
    )
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    with pytest.raises(MediaProcessingError) as exc_info:
        process_image_file(src, declared_mime="image/png", work_dir=work_dir)
    assert exc_info.value.status_code == 422
    assert exc_info.value.code == ErrorCode.MEDIA_VALIDATION_FAILED


def test_process_animated_gif_builds_variants(tmp_path: Path) -> None:
    """Animated GIF produces sanitized source GIF, web WebP, static thumb & preview."""
    src = tmp_path / "anim.gif"
    f1 = Image.new("RGB", (64, 64), (255, 0, 0))
    f2 = Image.new("RGB", (64, 64), (0, 255, 0))
    f1.save(src, format="GIF", save_all=True, append_images=[f2], duration=100, loop=0)
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    result = process_image_file(src, declared_mime="image/gif", work_dir=work_dir)
    assert result.mime_type == "image/gif"
    by_name = {v.variant_name: v for v in result.variants}
    assert by_name[MediaVariantName.SOURCE].mime_type == "image/gif"
    assert by_name[MediaVariantName.WEB].mime_type == "image/webp"
    assert by_name[MediaVariantName.THUMB].mime_type == "image/webp"
    assert by_name[MediaVariantName.AGENT_PREVIEW].mime_type == "image/jpeg"


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed locally",
)
def test_process_video_real_mp4_h264_aac_faststart_and_poster(tmp_path: Path) -> None:
    """Real H.264/AAC MP4 is validated, faststart-remuxed, and gets poster/thumb."""
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    raw_mp4 = tmp_path / "sample.mp4"
    proc = subprocess.run(  # noqa: S603
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=320x180:d=1",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono",
            "-t",
            "1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(raw_mp4),
        ],
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    result = process_video_file(raw_mp4, declared_mime="video/mp4", work_dir=work_dir)
    assert result.mime_type == "video/mp4"
    assert result.width == 320
    assert result.height == 180
    assert result.duration_ms is not None and 500 <= result.duration_ms <= 2000

    by_name = {v.variant_name: v for v in result.variants}
    assert set(by_name.keys()) == {
        MediaVariantName.THUMB,
        MediaVariantName.POSTER,
        MediaVariantName.SOURCE,
        MediaVariantName.AGENT_PREVIEW,
    }
    assert by_name[MediaVariantName.POSTER].mime_type == "image/webp"
    assert by_name[MediaVariantName.THUMB].mime_type == "image/webp"
    assert by_name[MediaVariantName.AGENT_PREVIEW].mime_type == "image/jpeg"
    assert by_name[MediaVariantName.AGENT_PREVIEW].size_bytes <= AGENT_PREVIEW_MAX_BYTES

    # +faststart places 'moov' box before 'mdat' box.
    remuxed = by_name[MediaVariantName.SOURCE].path.read_bytes()
    assert remuxed.find(b"moov") < remuxed.find(b"mdat")


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed locally",
)
def test_process_video_rejects_non_h264_codec(tmp_path: Path) -> None:
    """MP4 with non-H.264 codec (mpeg4) is rejected with 415 unsupported_media_type."""
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    bad_mp4 = tmp_path / "mpeg4.mp4"
    proc = subprocess.run(  # noqa: S603
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=160x120:d=1",
            "-c:v",
            "mpeg4",
            str(bad_mp4),
        ],
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    with pytest.raises(MediaProcessingError) as exc_info:
        process_video_file(bad_mp4, declared_mime="video/mp4", work_dir=work_dir)
    assert exc_info.value.status_code == 415
    assert exc_info.value.code == ErrorCode.UNSUPPORTED_MEDIA_TYPE


def test_parse_http_range_rfc_9110_cases() -> None:
    """RFC 9110 single-range specs parse cleanly; multi/bad ranges raise 416."""
    assert parse_http_range("bytes=0-9", 100) == (0, 9)
    assert parse_http_range("bytes=50-", 100) == (50, 99)
    assert parse_http_range("bytes=-10", 100) == (90, 99)
    assert parse_http_range("bytes=-500", 100) == (0, 99)
    assert parse_http_range("bytes=90-500", 100) == (90, 99)

    for bad in (
        "bytes=0-10, 20-30",
        "bytes=100-110",
        "bytes=50-40",
        "bytes=-0",
        "bytes=-",
        "items=0-5",
        "bytes=abc-def",
        "bytes=\u0660-\u0665",
        "bytes=\u00b2-\u00b3",
    ):
        with pytest.raises(RangeNotSatisfiableError):
            parse_http_range(bad, 100)


def test_adversarial_json_nesting_unicode_digits_and_49mp_warning(
    tmp_path: Path,
) -> None:
    """Deep JSON nesting -> 400, Unicode digits -> 400, 49 MP PNG -> 422."""
    import warnings

    from atoms_backend.errors import ApiError
    from atoms_backend.services.media_processor import validate_image_file_sync
    from atoms_backend.services.media_service import (
        _parse_optional_content_length,
        _parse_part_no,
    )
    from atoms_backend.services.media_validation import parse_strict_json_object

    # Deeply nested JSON (previously raised unhandled RecursionError -> 500).
    deep_json = b'{"a":' + b"[" * 1200 + b"]" * 1200 + b"}"
    with pytest.raises(ApiError) as exc_deep:
        parse_strict_json_object(deep_json, content_type="application/json")
    assert exc_deep.value.status_code == 400
    assert exc_deep.value.code == ErrorCode.INVALID_REQUEST

    # Moderately nested JSON exceeding max depth (64) also maps to 400.
    nested_80 = b'{"a":' + b"[" * 80 + b"]" * 80 + b"}"
    with pytest.raises(ApiError) as exc_80:
        parse_strict_json_object(nested_80, content_type="application/json")
    assert exc_80.value.status_code == 400

    # Unicode superscript & Arabic-Indic digits rejected with 400 (never ValueError).
    for bad_digit in ("\u00b2", "\u0665", "1\u00b2", "\u0660"):
        with pytest.raises(ApiError) as exc_part:
            _parse_part_no(bad_digit, 10)
        assert exc_part.value.status_code == 400
        with pytest.raises(ApiError) as exc_cl:
            _parse_optional_content_length(bad_digit)
        assert exc_cl.value.status_code == 400

    # 49 MP PNG (between MAX_IMAGE_PIXELS and 2 * MAX_IMAGE_PIXELS) triggers
    # Pillow DecompressionBombWarning; must map cleanly to 422 even under
    # strict warning-as-error filters.
    png_49mp = tmp_path / "bomb_49mp.png"
    prev_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = None
    try:
        Image.new("L", (7000, 7000), 0).save(png_49mp, format="PNG")
    finally:
        Image.MAX_IMAGE_PIXELS = prev_limit

    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with pytest.raises(MediaProcessingError) as exc_val:
            validate_image_file_sync(png_49mp, declared_mime="image/png")
        assert exc_val.value.status_code == 422
        assert exc_val.value.code == ErrorCode.MEDIA_VALIDATION_FAILED

        work_dir = tmp_path / "work_49mp"
        work_dir.mkdir()
        with pytest.raises(MediaProcessingError) as exc_proc:
            process_image_file(png_49mp, declared_mime="image/png", work_dir=work_dir)
        assert exc_proc.value.status_code == 422
        assert exc_proc.value.code == ErrorCode.MEDIA_VALIDATION_FAILED


def test_animated_gif_rejects_excess_frames_and_cumulative_pixel_bomb(
    tmp_path: Path,
) -> None:
    """Animated GIFs exceeding frame count or total decoded pixels reject with 422."""
    from atoms_backend.services.media_processor import validate_image_file_sync

    # 125 distinct frames > MAX_ANIMATED_GIF_FRAMES (120).
    many_frames_gif = tmp_path / "too_many_frames.gif"
    tiny_frames = [
        Image.new("RGB", (8, 8), ((i * 37) % 256, (i * 73) % 256, (i * 19) % 256))
        for i in range(125)
    ]
    tiny_frames[0].save(
        many_frames_gif,
        format="GIF",
        save_all=True,
        append_images=tiny_frames[1:],
        duration=20,
        loop=0,
    )
    work1 = tmp_path / "work_gif_frames"
    work1.mkdir()
    with pytest.raises(MediaProcessingError) as exc_frames:
        validate_image_file_sync(many_frames_gif, declared_mime="image/gif")
    assert exc_frames.value.status_code == 422
    assert exc_frames.value.code == ErrorCode.MEDIA_VALIDATION_FAILED
    with pytest.raises(MediaProcessingError) as exc_frames_proc:
        process_image_file(many_frames_gif, declared_mime="image/gif", work_dir=work1)
    assert exc_frames_proc.value.status_code == 422

    # 25 distinct frames of 1500x1500 = 56.25 MP cumulative > 48 MP budget.
    pixel_bomb_gif = tmp_path / "pixel_bomb.gif"
    big_frames = [
        Image.new(
            "RGB",
            (1500, 1500),
            ((i * 41) % 256, (i * 83) % 256, (i * 29) % 256),
        )
        for i in range(25)
    ]
    big_frames[0].save(
        pixel_bomb_gif,
        format="GIF",
        save_all=True,
        append_images=big_frames[1:],
        duration=20,
        loop=0,
    )
    work2 = tmp_path / "work_gif_pixels"
    work2.mkdir()
    with pytest.raises(MediaProcessingError) as exc_pixels:
        process_image_file(pixel_bomb_gif, declared_mime="image/gif", work_dir=work2)
    assert exc_pixels.value.status_code == 422
    assert exc_pixels.value.code == ErrorCode.MEDIA_VALIDATION_FAILED
