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
    ANIMATED_IMAGE_MAX_EDGE,
    IMAGE_WEB_MAX_EDGE,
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
    """Option 1A: EXIF-transposed, metadata-stripped WebP shared by source & web."""
    src = tmp_path / "rotated.jpg"
    _create_exif_rotated_jpeg(src, width=320, height=160)
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    result = process_image_file(src, declared_mime="image/jpeg", work_dir=work_dir)
    assert result.mime_type == "image/webp"
    # EXIF Orientation=6 rotates 320x160 -> 160x320 (<= 2560px, never upscaled).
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
    web_var = by_name[MediaVariantName.WEB]
    src_var = by_name[MediaVariantName.SOURCE]
    assert web_var.mime_type == "image/webp"
    assert src_var.mime_type == "image/webp"
    assert src_var.sha256 == web_var.sha256
    assert src_var.size_bytes == web_var.size_bytes
    assert src_var.path == web_var.path
    assert src_var.width == 160
    assert src_var.height == 320
    assert result.source_sha256 == src_var.sha256
    assert result.source_size_bytes == src_var.size_bytes
    assert by_name[MediaVariantName.THUMB].mime_type == "image/webp"
    assert by_name[MediaVariantName.AGENT_PREVIEW].mime_type == "image/jpeg"
    assert by_name[MediaVariantName.AGENT_PREVIEW].size_bytes <= AGENT_PREVIEW_MAX_BYTES

    # Verify ALL EXIF/GPS metadata is stripped from source and variants.
    for variant in result.variants:
        with Image.open(variant.path) as out:
            assert len(out.getexif()) == 0
            assert "exif" not in out.info


def test_static_image_2560px_cap_no_upscale_and_single_frame_formats(
    tmp_path: Path,
) -> None:
    """Static >2560px downscales to 2560px WebP; <=2560px keeps exact size."""
    assert IMAGE_WEB_MAX_EDGE == 2560
    assert ANIMATED_IMAGE_MAX_EDGE == 1280

    # 1. Large static JPEG (3200x1800) -> 2560x1440 canonical shared WebP.
    large_jpg = tmp_path / "large.jpg"
    Image.new("RGB", (3200, 1800), (45, 110, 195)).save(
        large_jpg,
        format="JPEG",
        quality=90,
    )
    work_large = tmp_path / "work_large"
    work_large.mkdir()
    res_large = process_image_file(
        large_jpg,
        declared_mime="image/jpeg",
        work_dir=work_large,
    )
    assert res_large.mime_type == "image/webp"
    assert (res_large.width, res_large.height) == (2560, 1440)
    by_name = {v.variant_name: v for v in res_large.variants}
    assert (
        by_name[MediaVariantName.SOURCE].sha256 == by_name[MediaVariantName.WEB].sha256
    )
    assert (
        by_name[MediaVariantName.SOURCE].width,
        by_name[MediaVariantName.SOURCE].height,
    ) == (
        2560,
        1440,
    )
    assert (
        by_name[MediaVariantName.THUMB].width,
        by_name[MediaVariantName.THUMB].height,
    ) == (
        480,
        270,
    )
    assert by_name[MediaVariantName.AGENT_PREVIEW].width == 1024
    assert by_name[MediaVariantName.AGENT_PREVIEW].height == 576
    assert by_name[MediaVariantName.AGENT_PREVIEW].size_bytes <= AGENT_PREVIEW_MAX_BYTES

    # 2. Small static PNG (1800x1000 <= 2560px) -> NOT upscaled.
    small_png = tmp_path / "small.png"
    Image.new("RGB", (1800, 1000), (120, 180, 60)).save(small_png, format="PNG")
    work_small = tmp_path / "work_small"
    work_small.mkdir()
    res_small = process_image_file(
        small_png,
        declared_mime="image/png",
        work_dir=work_small,
    )
    assert res_small.mime_type == "image/webp"
    assert (res_small.width, res_small.height) == (1800, 1000)
    small_map = {v.variant_name: v for v in res_small.variants}
    assert (
        small_map[MediaVariantName.SOURCE].sha256
        == small_map[MediaVariantName.WEB].sha256
    )

    # 3. Single-frame GIF (n_frames == 1) -> Option 1A shared static WebP.
    static_gif = tmp_path / "single.gif"
    Image.new("RGB", (300, 200), (200, 50, 150)).save(static_gif, format="GIF")
    work_gif = tmp_path / "work_single_gif"
    work_gif.mkdir()
    res_gif = process_image_file(
        static_gif,
        declared_mime="image/gif",
        work_dir=work_gif,
    )
    assert res_gif.mime_type == "image/webp"
    assert (res_gif.width, res_gif.height) == (300, 200)
    gif_map = {v.variant_name: v for v in res_gif.variants}
    assert gif_map[MediaVariantName.SOURCE].mime_type == "image/webp"
    assert (
        gif_map[MediaVariantName.SOURCE].sha256 == gif_map[MediaVariantName.WEB].sha256
    )

    # 4. Single-frame WebP > 2560px -> downscaled Option 1A shared static WebP.
    static_webp = tmp_path / "single.webp"
    Image.new("RGB", (3000, 1500), (70, 90, 210)).save(static_webp, format="WEBP")
    work_webp = tmp_path / "work_single_webp"
    work_webp.mkdir()
    res_webp = process_image_file(
        static_webp,
        declared_mime="image/webp",
        work_dir=work_webp,
    )
    assert res_webp.mime_type == "image/webp"
    assert (res_webp.width, res_webp.height) == (2560, 1280)
    webp_map = {v.variant_name: v for v in res_webp.variants}
    assert (
        webp_map[MediaVariantName.SOURCE].sha256
        == webp_map[MediaVariantName.WEB].sha256
    )


def test_transparent_png_preserves_alpha_in_shared_webp(tmp_path: Path) -> None:
    """RGBA and palette-transparent PNGs preserve 8-bit Alpha in shared WebP."""
    # 1. RGBA PNG > 2560px with both semi-transparent and transparent regions.
    rgba_path = tmp_path / "alpha_large.png"
    rgba = Image.new("RGBA", (2800, 1400), (20, 140, 220, 128))
    rgba.paste(Image.new("RGBA", (700, 700), (0, 0, 0, 0)), (0, 0))
    rgba.save(rgba_path, format="PNG")
    work_rgba = tmp_path / "work_rgba"
    work_rgba.mkdir()

    res_rgba = process_image_file(
        rgba_path,
        declared_mime="image/png",
        work_dir=work_rgba,
    )
    assert res_rgba.mime_type == "image/webp"
    assert (res_rgba.width, res_rgba.height) == (2560, 1280)
    by_name = {v.variant_name: v for v in res_rgba.variants}
    assert (
        by_name[MediaVariantName.SOURCE].sha256 == by_name[MediaVariantName.WEB].sha256
    )
    with Image.open(by_name[MediaVariantName.SOURCE].path) as out:
        out.load()
        assert out.mode == "RGBA"
        assert out.size == (2560, 1280)
        # Transparent corner stays alpha=0; semi-transparent area keeps ~128 alpha.
        corner_px = out.getpixel((10, 10))
        mid_px = out.getpixel((2000, 1000))
        assert isinstance(corner_px, tuple) and corner_px[3] == 0
        assert isinstance(mid_px, tuple) and 115 <= mid_px[3] <= 140

    # 2. Palette (P) PNG with tRNS transparency index -> preserves alpha too!
    pal_path = tmp_path / "palette_trns.png"
    pal = Image.new("P", (400, 200), 0)
    pal.putpalette([255, 0, 0, 0, 200, 100] + [0] * 762)
    pal.paste(1, (200, 0, 400, 200))
    pal.save(pal_path, format="PNG", transparency=0)
    work_pal = tmp_path / "work_pal"
    work_pal.mkdir()

    res_pal = process_image_file(
        pal_path,
        declared_mime="image/png",
        work_dir=work_pal,
    )
    assert res_pal.mime_type == "image/webp"
    pal_map = {v.variant_name: v for v in res_pal.variants}
    with Image.open(pal_map[MediaVariantName.SOURCE].path) as out:
        out.load()
        assert out.mode == "RGBA"
        trans_px = out.getpixel((10, 10))
        opaque_px = out.getpixel((300, 100))
        assert isinstance(trans_px, tuple) and trans_px[3] == 0
        assert isinstance(opaque_px, tuple) and opaque_px[3] == 255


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


def test_animated_gif_bounded_1280px_and_no_upscale(tmp_path: Path) -> None:
    """Animated GIF >1280px resizes both source & web to <=1280px; <=1280px stays."""
    # 1. Animated GIF > 1280px (1600x900, 3 frames) -> 1280x720 on source & web.
    large_gif = tmp_path / "large_anim.gif"
    gif_frames = [
        Image.new("RGB", (1600, 900), (240, 40, 40)),
        Image.new("RGB", (1600, 900), (40, 220, 40)),
        Image.new("RGB", (1600, 900), (40, 60, 240)),
    ]
    gif_frames[0].save(
        large_gif,
        format="GIF",
        save_all=True,
        append_images=gif_frames[1:],
        duration=[80, 120, 160],
        loop=2,
    )
    work_gif = tmp_path / "work_large_gif"
    work_gif.mkdir()
    res_gif = process_image_file(
        large_gif,
        declared_mime="image/gif",
        work_dir=work_gif,
    )
    assert res_gif.mime_type == "image/gif"
    assert (res_gif.width, res_gif.height) == (1280, 720)
    gif_map = {v.variant_name: v for v in res_gif.variants}
    assert gif_map[MediaVariantName.SOURCE].mime_type == "image/gif"
    assert gif_map[MediaVariantName.WEB].mime_type == "image/webp"
    assert (
        gif_map[MediaVariantName.SOURCE].sha256 != gif_map[MediaVariantName.WEB].sha256
    )
    with Image.open(gif_map[MediaVariantName.SOURCE].path) as out_gif:
        assert out_gif.size == (1280, 720)
        assert bool(getattr(out_gif, "is_animated", False))
        assert int(getattr(out_gif, "n_frames", 1)) == 3
    with Image.open(gif_map[MediaVariantName.WEB].path) as out_web:
        assert out_web.size == (1280, 720)
        assert bool(getattr(out_web, "is_animated", False))
        assert int(getattr(out_web, "n_frames", 1)) == 3
    with Image.open(gif_map[MediaVariantName.THUMB].path) as out_thumb:
        assert out_thumb.size == (480, 270)
        assert not bool(getattr(out_thumb, "is_animated", False))

    # 2. Small animated GIF (640x360 <= 1280px) -> NOT upscaled.
    small_gif = tmp_path / "small_anim.gif"
    small_frames = [
        Image.new("RGB", (640, 360), (200, 100, 50)),
        Image.new("RGB", (640, 360), (50, 100, 200)),
    ]
    small_frames[0].save(
        small_gif,
        format="GIF",
        save_all=True,
        append_images=small_frames[1:],
        duration=100,
        loop=0,
    )
    work_small = tmp_path / "work_small_gif"
    work_small.mkdir()
    res_small = process_image_file(
        small_gif,
        declared_mime="image/gif",
        work_dir=work_small,
    )
    assert (res_small.width, res_small.height) == (640, 360)


def test_animated_webp_bounded_1280px_shared_blob_and_limits(
    tmp_path: Path,
) -> None:
    """Animated WebP >1280px resizes to <=1280px, shares source/web, enforces caps."""
    from PIL import ImageSequence

    from atoms_backend.services.media_processor import validate_image_file_sync

    # 1. Animated WebP > 1280px (1600x900, 3 frames, EXIF injected) ->
    #    1280x720 shared animated WebP on source & web, durations/loop kept.
    large_webp = tmp_path / "large_anim.webp"
    webp_frames = [
        Image.new("RGBA", (1600, 900), (220, 30, 30, 255)),
        Image.new("RGBA", (1600, 900), (30, 200, 80, 200)),
        Image.new("RGBA", (1600, 900), (30, 90, 230, 140)),
    ]
    exif = Image.Exif()
    exif[0x010F] = "AnimatedCamera"
    webp_frames[0].save(
        large_webp,
        format="WEBP",
        save_all=True,
        append_images=webp_frames[1:],
        duration=[90, 150, 210],
        loop=3,
        exif=exif.tobytes(),
    )
    work_webp = tmp_path / "work_large_webp"
    work_webp.mkdir()
    validate_image_file_sync(large_webp, declared_mime="image/webp")
    res_webp = process_image_file(
        large_webp,
        declared_mime="image/webp",
        work_dir=work_webp,
    )
    assert res_webp.mime_type == "image/webp"
    assert (res_webp.width, res_webp.height) == (1280, 720)
    webp_map = {v.variant_name: v for v in res_webp.variants}
    assert webp_map[MediaVariantName.SOURCE].mime_type == "image/webp"
    assert webp_map[MediaVariantName.WEB].mime_type == "image/webp"
    assert (
        webp_map[MediaVariantName.SOURCE].sha256
        == webp_map[MediaVariantName.WEB].sha256
    )
    assert (
        webp_map[MediaVariantName.SOURCE].size_bytes
        == webp_map[MediaVariantName.WEB].size_bytes
    )
    with Image.open(webp_map[MediaVariantName.SOURCE].path) as out_anim_webp:
        assert out_anim_webp.size == (1280, 720)
        assert bool(getattr(out_anim_webp, "is_animated", False))
        assert int(getattr(out_anim_webp, "n_frames", 1)) == 3
        assert out_anim_webp.info.get("loop") == 3
        assert len(out_anim_webp.getexif()) == 0
        out_durations: list[int] = []
        for frame in ImageSequence.Iterator(out_anim_webp):
            frame.load()
            out_durations.append(int(frame.info.get("duration", 0)))
        assert out_durations == [90, 150, 210]
    with Image.open(webp_map[MediaVariantName.THUMB].path) as out_wthumb:
        assert out_wthumb.size == (480, 270)
        assert not bool(getattr(out_wthumb, "is_animated", False))
    assert webp_map[MediaVariantName.AGENT_PREVIEW].mime_type == "image/jpeg"
    assert (
        webp_map[MediaVariantName.AGENT_PREVIEW].size_bytes <= AGENT_PREVIEW_MAX_BYTES
    )


def test_animated_webp_rejects_excess_frames_and_pixel_bomb(
    tmp_path: Path,
) -> None:
    """Animated WebPs exceeding frame count or 48M total pixels reject with 422."""
    from atoms_backend.services.media_processor import validate_image_file_sync

    # 1. Animated WebP exceeding 120 frames -> rejected with 422 in sync & process.
    too_many_webp = tmp_path / "too_many_frames.webp"
    tiny_frames = [
        Image.new("RGB", (8, 8), ((i * 37) % 256, (i * 73) % 256, (i * 19) % 256))
        for i in range(125)
    ]
    tiny_frames[0].save(
        too_many_webp,
        format="WEBP",
        save_all=True,
        append_images=tiny_frames[1:],
        duration=20,
        loop=0,
    )
    with pytest.raises(MediaProcessingError) as exc_webp_sync:
        validate_image_file_sync(too_many_webp, declared_mime="image/webp")
    assert exc_webp_sync.value.status_code == 422
    assert exc_webp_sync.value.code == ErrorCode.MEDIA_VALIDATION_FAILED
    work_bad_webp = tmp_path / "work_bad_webp"
    work_bad_webp.mkdir()
    with pytest.raises(MediaProcessingError) as exc_webp_proc:
        process_image_file(
            too_many_webp,
            declared_mime="image/webp",
            work_dir=work_bad_webp,
        )
    assert exc_webp_proc.value.status_code == 422
    assert exc_webp_proc.value.code == ErrorCode.MEDIA_VALIDATION_FAILED

    # 3. Animated WebP exceeding 48M total decoded pixels -> rejected with 422.
    pixel_bomb_webp = tmp_path / "pixel_bomb.webp"
    big_webp_frames = [
        Image.new("RGB", (1500, 1500), ((i * 41) % 256, (i * 83) % 256, (i * 29) % 256))
        for i in range(25)
    ]
    big_webp_frames[0].save(
        pixel_bomb_webp,
        format="WEBP",
        save_all=True,
        append_images=big_webp_frames[1:],
        duration=20,
        loop=0,
    )
    with pytest.raises(MediaProcessingError) as exc_webp_px:
        validate_image_file_sync(pixel_bomb_webp, declared_mime="image/webp")
    assert exc_webp_px.value.status_code == 422
    assert exc_webp_px.value.code == ErrorCode.MEDIA_VALIDATION_FAILED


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
