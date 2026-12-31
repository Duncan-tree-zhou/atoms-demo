"""Bounded image (Pillow) and MP4 (ffprobe/ffmpeg) validation and variant processor.

Runs synchronously in worker threads (invoked via ``asyncio.to_thread`` under a
bounded global concurrency semaphore) so FastAPI's asyncio event loop never
blocks. Produces sanitized variants in an isolated temp directory and computes
exact SHA-256 digests and pixel/duration metadata.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

from atoms_backend.db.models.media_model import MediaVariantName
from atoms_backend.errors import ErrorCode
from atoms_backend.services.media_validation import (
    AGENT_PREVIEW_MAX_BYTES,
    AGENT_PREVIEW_MAX_EDGE,
    ANIMATED_IMAGE_MAX_EDGE,
    IMAGE_WEB_MAX_EDGE,
    MAX_IMAGE_PIXELS,
    MAX_VIDEO_DURATION_MS,
    THUMB_MAX_EDGE,
    VIDEO_POSTER_MAX_EDGE,
    detect_magic_mime,
)

FFPROBE_TIMEOUT_SECONDS = 20.0
FFMPEG_REMUX_TIMEOUT_SECONDS = 90.0
FFMPEG_POSTER_TIMEOUT_SECONDS = 30.0
MAX_ANIMATED_GIF_FRAMES = 120
MAX_ANIMATED_GIF_TOTAL_PIXELS = 48_000_000

# Configure Pillow's decompression-bomb limit once at import time so concurrent
# processing worker threads never race mutating global state.
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

_PIL_FORMAT_TO_MIME: dict[str, str] = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
}


class MediaProcessingError(RuntimeError):
    """Sanitized media validation or processing error mapped to contract codes."""

    def __init__(
        self,
        *,
        status_code: int,
        code: ErrorCode,
        message: str,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message[:300]


@dataclass(frozen=True, slots=True)
class ProcessedVariant:
    """One generated variant file awaiting BlobStore persistence."""

    variant_name: MediaVariantName
    mime_type: str
    path: Path
    size_bytes: int
    sha256: str
    width: int | None
    height: int | None
    duration_ms: int | None = None


@dataclass(frozen=True, slots=True)
class ProcessedMediaResult:
    """Full output of processing one image or MP4 upload."""

    mime_type: str
    source_size_bytes: int
    source_sha256: str
    width: int
    height: int
    duration_ms: int | None
    variants: tuple[ProcessedVariant, ...]


@dataclass(frozen=True, slots=True)
class VideoProbeInfo:
    """Validated metadata extracted by ``ffprobe`` for an MP4 file."""

    width: int
    height: int
    duration_ms: int
    video_codec: str
    audio_codecs: tuple[str, ...]
    fps: float | None


def _hash_file(path: Path) -> tuple[str, int]:
    """Compute lowercase SHA-256 hex digest and exact byte size of ``path``."""
    hasher = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65_536)
            if not chunk:
                break
            hasher.update(chunk)
            size += len(chunk)
    return hasher.hexdigest(), size


def _read_magic_header(path: Path) -> bytes:
    with path.open("rb") as handle:
        return handle.read(512)


def validate_magic_bytes_match(path: Path, declared_mime: str) -> str:
    """Inspect magic bytes and verify they match ``declared_mime``."""
    header = _read_magic_header(path)
    detected = detect_magic_mime(header)
    if detected is None or detected != declared_mime:
        raise MediaProcessingError(
            status_code=415,
            code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            message="File content does not match an allowed media type.",
        )
    return detected


def _resize_to_max_edge(img: Image.Image, max_edge: int) -> Image.Image:
    """Downscale an image proportionally if its longest edge exceeds ``max_edge``."""
    width, height = img.size
    longest = max(width, height)
    if longest <= max_edge:
        return img.copy()
    scale = max_edge / float(longest)
    new_w = max(1, round(width * scale))
    new_h = max(1, round(height * scale))
    return img.resize((new_w, new_h), Image.Resampling.LANCZOS)


def _to_rgb_for_jpeg(img: Image.Image) -> Image.Image:
    """Flatten transparency onto a white background and convert to RGB."""
    if img.mode == "RGB":
        return img.copy()
    if img.mode in {"RGBA", "LA"} or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[3])
        return background
    return img.convert("RGB")


def _to_clean_rgb_or_rgba(img: Image.Image) -> Image.Image:
    """Convert to a metadata-stripped RGB (opaque) or RGBA (transparent) copy."""
    if type(img) is Image.Image and img.mode in {"RGB", "RGBA"} and not img.info:
        return img
    has_alpha = "A" in img.mode or "a" in img.mode or "transparency" in img.info
    target_mode = "RGBA" if has_alpha else "RGB"
    converted = img if img.mode == target_mode else img.convert(target_mode)
    clean = Image.new(target_mode, converted.size)
    clean.paste(converted)
    return clean


def _save_agent_preview_jpeg(
    img: Image.Image,
    dest_path: Path,
) -> ProcessedVariant:
    """Write a bounded JPEG preview (<=1024px longest edge, <=150 KiB)."""
    rgb = _to_rgb_for_jpeg(img)
    edge_candidates = (AGENT_PREVIEW_MAX_EDGE, 800, 640, 512, 384, 256)
    quality_candidates = (82, 72, 62, 52, 42, 32, 24)
    chosen_size = (rgb.width, rgb.height)
    for max_edge in edge_candidates:
        resized = _resize_to_max_edge(rgb, max_edge)
        chosen_size = resized.size
        for quality in quality_candidates:
            resized.save(
                dest_path,
                format="JPEG",
                quality=quality,
                optimize=True,
                progressive=True,
            )
            digest, size_bytes = _hash_file(dest_path)
            if size_bytes <= AGENT_PREVIEW_MAX_BYTES:
                return ProcessedVariant(
                    variant_name=MediaVariantName.AGENT_PREVIEW,
                    mime_type="image/jpeg",
                    path=dest_path,
                    size_bytes=size_bytes,
                    sha256=digest,
                    width=chosen_size[0],
                    height=chosen_size[1],
                )
    digest, size_bytes = _hash_file(dest_path)
    return ProcessedVariant(
        variant_name=MediaVariantName.AGENT_PREVIEW,
        mime_type="image/jpeg",
        path=dest_path,
        size_bytes=size_bytes,
        sha256=digest,
        width=chosen_size[0],
        height=chosen_size[1],
    )


def _save_static_webp(
    img: Image.Image,
    dest_path: Path,
    *,
    variant_name: MediaVariantName,
    max_edge: int,
    quality: int,
) -> ProcessedVariant:
    """Write a metadata-stripped static WebP variant bounded to ``max_edge``."""
    clean = _to_clean_rgb_or_rgba(img)
    resized = _resize_to_max_edge(clean, max_edge)
    resized.save(dest_path, format="WEBP", quality=quality, method=4)
    digest, size_bytes = _hash_file(dest_path)
    return ProcessedVariant(
        variant_name=variant_name,
        mime_type="image/webp",
        path=dest_path,
        size_bytes=size_bytes,
        sha256=digest,
        width=resized.width,
        height=resized.height,
    )


def _is_multi_frame_animated(img: Image.Image, actual_mime: str) -> bool:
    """Return True for multi-frame animated GIF or animated WebP images."""
    return (
        actual_mime in {"image/gif", "image/webp"}
        and bool(getattr(img, "is_animated", False))
        and int(getattr(img, "n_frames", 1)) > 1
    )


def _check_animated_frame_limits(img: Image.Image) -> None:
    """Reject animated images exceeding bounded frame count or total decoded pixels."""
    n_frames = int(getattr(img, "n_frames", 1))
    if n_frames > MAX_ANIMATED_GIF_FRAMES:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message=(
                f"Animated image exceeds the {MAX_ANIMATED_GIF_FRAMES}-frame "
                "safety limit."
            ),
        )
    width, height = img.size
    if width * height * max(1, n_frames) > MAX_ANIMATED_GIF_TOTAL_PIXELS:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="Animated image total decoded pixels exceed the safety limit.",
        )


def _parse_frame_duration_ms(raw_duration: object) -> int:
    """Return a positive integer frame duration in milliseconds (default 100 ms)."""
    if (
        isinstance(raw_duration, (int, float))
        and not isinstance(raw_duration, bool)
        and math.isfinite(raw_duration)
        and raw_duration > 0
    ):
        return round(raw_duration)
    return 100


def _extract_animated_frames(
    img: Image.Image,
) -> tuple[list[Image.Image], list[int], int]:
    """Extract bounded metadata-stripped RGBA frames, durations, and loop count."""
    _check_animated_frame_limits(img)
    frames: list[Image.Image] = []
    durations: list[int] = []
    raw_loop = img.info.get("loop", 0)
    loop = (
        max(0, int(raw_loop))
        if isinstance(raw_loop, (int, float)) and not isinstance(raw_loop, bool)
        else 0
    )
    total_pixels = 0
    for frame_index, frame in enumerate(ImageSequence.Iterator(img), start=1):
        if frame_index > MAX_ANIMATED_GIF_FRAMES:
            raise MediaProcessingError(
                status_code=422,
                code=ErrorCode.MEDIA_VALIDATION_FAILED,
                message=(
                    f"Animated image exceeds the {MAX_ANIMATED_GIF_FRAMES}-frame "
                    "safety limit."
                ),
            )
        fw, fh = frame.size
        if fw < 1 or fh < 1 or (fw * fh) > MAX_IMAGE_PIXELS:
            raise MediaProcessingError(
                status_code=422,
                code=ErrorCode.MEDIA_VALIDATION_FAILED,
                message="Image dimensions exceed the 40 megapixel safety limit.",
            )
        total_pixels += fw * fh
        if total_pixels > MAX_ANIMATED_GIF_TOTAL_PIXELS:
            raise MediaProcessingError(
                status_code=422,
                code=ErrorCode.MEDIA_VALIDATION_FAILED,
                message="Animated image total decoded pixels exceed the safety limit.",
            )
        # Convert to RGBA first so Pillow loads the frame (populating WebP
        # per-frame duration in frame.info), strip metadata, and downscale
        # immediately to <= ANIMATED_IMAGE_MAX_EDGE to bound peak memory.
        rgba = frame.convert("RGBA")
        durations.append(_parse_frame_duration_ms(frame.info.get("duration")))
        clean = Image.new("RGBA", rgba.size)
        clean.paste(rgba)
        frames.append(_resize_to_max_edge(clean, ANIMATED_IMAGE_MAX_EDGE))
    if not frames:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="Image file could not be decoded safely.",
        )
    return frames, durations, loop


def _process_animated_gif(
    img: Image.Image,
    work_dir: Path,
) -> ProcessedMediaResult:
    """Process a multi-frame animated GIF bounded to <=1280px on source & web."""
    resized_frames, durations, loop = _extract_animated_frames(img)
    first = resized_frames[0]
    width, height = first.size

    source_path = work_dir / "source.gif"
    palette_frames = [
        frame.convert("P", palette=Image.Palette.ADAPTIVE) for frame in resized_frames
    ]
    palette_frames[0].save(
        source_path,
        format="GIF",
        save_all=True,
        append_images=palette_frames[1:],
        duration=durations,
        loop=loop,
        disposal=2,
    )
    src_sha, src_size = _hash_file(source_path)
    source_variant = ProcessedVariant(
        variant_name=MediaVariantName.SOURCE,
        mime_type="image/gif",
        path=source_path,
        size_bytes=src_size,
        sha256=src_sha,
        width=width,
        height=height,
    )

    web_path = work_dir / "web.webp"
    resized_frames[0].save(
        web_path,
        format="WEBP",
        save_all=True,
        append_images=resized_frames[1:],
        duration=durations,
        loop=loop,
        quality=80,
        method=4,
    )
    web_sha, web_size = _hash_file(web_path)
    web_variant = ProcessedVariant(
        variant_name=MediaVariantName.WEB,
        mime_type="image/webp",
        path=web_path,
        size_bytes=web_size,
        sha256=web_sha,
        width=width,
        height=height,
    )

    thumb_variant = _save_static_webp(
        first,
        work_dir / "thumb.webp",
        variant_name=MediaVariantName.THUMB,
        max_edge=THUMB_MAX_EDGE,
        quality=80,
    )
    preview_variant = _save_agent_preview_jpeg(first, work_dir / "agent_preview.jpg")
    return ProcessedMediaResult(
        mime_type="image/gif",
        source_size_bytes=src_size,
        source_sha256=src_sha,
        width=width,
        height=height,
        duration_ms=None,
        variants=(thumb_variant, web_variant, source_variant, preview_variant),
    )


def _process_animated_webp(
    img: Image.Image,
    work_dir: Path,
) -> ProcessedMediaResult:
    """Process a multi-frame animated WebP bounded to <=1280px (shared source & web)."""
    resized_frames, durations, loop = _extract_animated_frames(img)
    first = resized_frames[0]
    width, height = first.size

    web_path = work_dir / "web.webp"
    resized_frames[0].save(
        web_path,
        format="WEBP",
        save_all=True,
        append_images=resized_frames[1:],
        duration=durations,
        loop=loop,
        quality=80,
        method=4,
    )
    web_sha, web_size = _hash_file(web_path)
    web_variant = ProcessedVariant(
        variant_name=MediaVariantName.WEB,
        mime_type="image/webp",
        path=web_path,
        size_bytes=web_size,
        sha256=web_sha,
        width=width,
        height=height,
    )
    source_variant = ProcessedVariant(
        variant_name=MediaVariantName.SOURCE,
        mime_type="image/webp",
        path=web_path,
        size_bytes=web_size,
        sha256=web_sha,
        width=width,
        height=height,
    )

    thumb_variant = _save_static_webp(
        first,
        work_dir / "thumb.webp",
        variant_name=MediaVariantName.THUMB,
        max_edge=THUMB_MAX_EDGE,
        quality=80,
    )
    preview_variant = _save_agent_preview_jpeg(first, work_dir / "agent_preview.jpg")
    return ProcessedMediaResult(
        mime_type="image/webp",
        source_size_bytes=web_size,
        source_sha256=web_sha,
        width=width,
        height=height,
        duration_ms=None,
        variants=(thumb_variant, web_variant, source_variant, preview_variant),
    )


def validate_image_file_sync(
    input_path: Path,
    *,
    declared_mime: str,
) -> None:
    """Validate magic bytes, format match, pixel cap, and animated frame budget."""
    validate_magic_bytes_match(input_path, declared_mime)
    try:
        with Image.open(input_path) as opened:
            detected_format = (opened.format or "").upper()
            actual_mime = _PIL_FORMAT_TO_MIME.get(detected_format)
            if actual_mime is None or actual_mime != declared_mime:
                raise MediaProcessingError(
                    status_code=415,
                    code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
                    message="Image content does not match declared MIME type.",
                )
            width, height = opened.size
            if width < 1 or height < 1 or (width * height) > MAX_IMAGE_PIXELS:
                raise MediaProcessingError(
                    status_code=422,
                    code=ErrorCode.MEDIA_VALIDATION_FAILED,
                    message="Image dimensions exceed the 40 megapixel safety limit.",
                )
            if _is_multi_frame_animated(opened, actual_mime):
                _check_animated_frame_limits(opened)
            opened.load()
    except MediaProcessingError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="Image dimensions exceed the 40 megapixel safety limit.",
        ) from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="Image file could not be decoded safely.",
        ) from exc


def process_image_file(
    input_path: Path,
    *,
    declared_mime: str,
    work_dir: Path,
) -> ProcessedMediaResult:
    """Validate, EXIF-normalize/strip, and generate all variants for an image."""
    validate_magic_bytes_match(input_path, declared_mime)
    try:
        with Image.open(input_path) as opened:
            detected_format = (opened.format or "").upper()
            actual_mime = _PIL_FORMAT_TO_MIME.get(detected_format)
            if actual_mime is None or actual_mime != declared_mime:
                raise MediaProcessingError(
                    status_code=415,
                    code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
                    message="Image format does not match the declared media type.",
                )
            width, height = opened.size
            if width < 1 or height < 1 or (width * height) > MAX_IMAGE_PIXELS:
                raise MediaProcessingError(
                    status_code=422,
                    code=ErrorCode.MEDIA_VALIDATION_FAILED,
                    message="Image dimensions exceed the 40 megapixel safety limit.",
                )
            is_animated = _is_multi_frame_animated(opened, actual_mime)
            if is_animated:
                _check_animated_frame_limits(opened)
            opened.load()
            if is_animated:
                if actual_mime == "image/gif":
                    return _process_animated_gif(opened, work_dir)
                return _process_animated_webp(opened, work_dir)
            normalized = ImageOps.exif_transpose(opened)
            norm_w, norm_h = normalized.size
            if norm_w < 1 or norm_h < 1 or (norm_w * norm_h) > MAX_IMAGE_PIXELS:
                raise MediaProcessingError(
                    status_code=422,
                    code=ErrorCode.MEDIA_VALIDATION_FAILED,
                    message="Image dimensions exceed the 40 megapixel safety limit.",
                )
            clean = _to_clean_rgb_or_rgba(normalized)
            canonical = _resize_to_max_edge(clean, IMAGE_WEB_MAX_EDGE)
            web_variant = _save_static_webp(
                canonical,
                work_dir / "web.webp",
                variant_name=MediaVariantName.WEB,
                max_edge=IMAGE_WEB_MAX_EDGE,
                quality=85,
            )
            source_variant = ProcessedVariant(
                variant_name=MediaVariantName.SOURCE,
                mime_type=web_variant.mime_type,
                path=web_variant.path,
                size_bytes=web_variant.size_bytes,
                sha256=web_variant.sha256,
                width=web_variant.width,
                height=web_variant.height,
            )
            thumb_variant = _save_static_webp(
                canonical,
                work_dir / "thumb.webp",
                variant_name=MediaVariantName.THUMB,
                max_edge=THUMB_MAX_EDGE,
                quality=80,
            )
            preview_variant = _save_agent_preview_jpeg(
                canonical,
                work_dir / "agent_preview.jpg",
            )
            return ProcessedMediaResult(
                mime_type=source_variant.mime_type,
                source_size_bytes=source_variant.size_bytes,
                source_sha256=source_variant.sha256,
                width=source_variant.width or norm_w,
                height=source_variant.height or norm_h,
                duration_ms=None,
                variants=(
                    thumb_variant,
                    web_variant,
                    source_variant,
                    preview_variant,
                ),
            )
    except MediaProcessingError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="Image dimensions exceed the 40 megapixel safety limit.",
        ) from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="Image file could not be decoded safely.",
        ) from exc


def _parse_fps(raw_rate: object) -> float | None:
    if not isinstance(raw_rate, str) or "/" not in raw_rate:
        return None
    num_str, den_str = raw_rate.split("/", 1)
    try:
        num = float(num_str)
        den = float(den_str)
    except ValueError:
        return None
    if den <= 0 or num <= 0:
        return None
    return num / den


def _extract_rotation_degrees(stream: dict[str, Any]) -> int:
    """Inspect tags and side_data_list for display rotation angle."""
    tags = stream.get("tags")
    if isinstance(tags, dict):
        raw_rot = tags.get("rotate")
        if raw_rot is not None:
            try:
                return abs(int(float(raw_rot))) % 360
            except (TypeError, ValueError):
                pass
    side_data = stream.get("side_data_list")
    if isinstance(side_data, list):
        for entry in side_data:
            if isinstance(entry, dict) and "rotation" in entry:
                try:
                    return abs(int(float(entry["rotation"]))) % 360
                except (TypeError, ValueError):
                    pass
    return 0


def _parse_duration_ms(
    fmt: dict[str, Any],
    video_stream: dict[str, Any],
) -> int:
    raw = fmt.get("duration") or video_stream.get("duration")
    try:
        seconds = float(raw) if raw is not None else 0.0
    except (TypeError, ValueError):
        seconds = 0.0
    if not math.isfinite(seconds) or seconds <= 0:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="MP4 video duration could not be determined.",
        )
    duration_ms = max(1, round(seconds * 1000.0))
    if duration_ms > MAX_VIDEO_DURATION_MS:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="MP4 video duration exceeds the 5-minute limit.",
        )
    return duration_ms


def _require_tool_binary(name: str, message: str) -> str:
    """Resolve an external binary path or raise a safe 500 error."""
    resolved = shutil.which(name)
    if not resolved:
        raise MediaProcessingError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message=message,
        )
    return resolved


def probe_mp4_video(input_path: Path) -> VideoProbeInfo:
    """Run ``ffprobe`` on ``input_path`` and validate MP4 H.264/AAC constraints."""
    ffprobe_bin = _require_tool_binary(
        "ffprobe",
        "Video inspection tool is unavailable.",
    )
    try:
        proc = subprocess.run(  # noqa: S603
            [
                ffprobe_bin,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(input_path),
            ],
            capture_output=True,
            check=False,
            timeout=FFPROBE_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        raise MediaProcessingError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="Video inspection tool is unavailable.",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="Video inspection timed out.",
        ) from exc
    if proc.returncode != 0:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="MP4 file could not be decoded.",
        )
    try:
        payload = json.loads(proc.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="MP4 metadata could not be parsed.",
        ) from exc
    return _validate_probe_payload(payload)


def _validate_probe_payload(payload: object) -> VideoProbeInfo:
    """Validate parsed ``ffprobe`` JSON against MVP H.264/AAC MP4 rules."""
    if not isinstance(payload, dict):
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="MP4 metadata is invalid.",
        )
    fmt = payload.get("format")
    streams = payload.get("streams")
    if not isinstance(fmt, dict) or not isinstance(streams, list):
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="MP4 streams are missing.",
        )
    format_names = {
        part.strip().lower()
        for part in str(fmt.get("format_name", "")).split(",")
        if part.strip()
    }
    if "mp4" not in format_names:
        raise MediaProcessingError(
            status_code=415,
            code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            message="Only MP4 video containers are supported.",
        )
    video_streams = [
        s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"
    ]
    audio_streams = [
        s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"
    ]
    if not video_streams:
        raise MediaProcessingError(
            status_code=415,
            code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            message="MP4 file must contain an H.264 video stream.",
        )
    primary_video = video_streams[0]
    video_codec = str(primary_video.get("codec_name", "")).lower()
    if video_codec != "h264":
        raise MediaProcessingError(
            status_code=415,
            code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            message="MP4 video codec must be H.264.",
        )
    audio_codecs: list[str] = []
    for audio in audio_streams:
        acodec = str(audio.get("codec_name", "")).lower()
        if acodec != "aac":
            raise MediaProcessingError(
                status_code=415,
                code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
                message="MP4 audio codec must be AAC (or silent).",
            )
        audio_codecs.append(acodec)
    width = int(primary_video.get("width") or 0)
    height = int(primary_video.get("height") or 0)
    if width < 1 or height < 1:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="MP4 video dimensions are invalid.",
        )
    rotation = _extract_rotation_degrees(primary_video)
    if rotation in {90, 270}:
        width, height = height, width
    duration_ms = _parse_duration_ms(fmt, primary_video)
    fps = _parse_fps(primary_video.get("avg_frame_rate"))
    return VideoProbeInfo(
        width=width,
        height=height,
        duration_ms=duration_ms,
        video_codec=video_codec,
        audio_codecs=tuple(audio_codecs),
        fps=fps,
    )


def _run_ffmpeg_faststart(input_path: Path, output_path: Path) -> None:
    """Losslessly remux MP4 with ``+faststart`` and strip container metadata."""
    ffmpeg_bin = _require_tool_binary(
        "ffmpeg",
        "Video processing tool is unavailable.",
    )
    try:
        proc = subprocess.run(  # noqa: S603
            [
                ffmpeg_bin,
                "-y",
                "-v",
                "error",
                "-i",
                str(input_path),
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
                "-c",
                "copy",
                "-map_metadata",
                "-1",
                "-movflags",
                "+faststart",
                str(output_path),
            ],
            capture_output=True,
            check=False,
            timeout=FFMPEG_REMUX_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        raise MediaProcessingError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="Video processing tool is unavailable.",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="MP4 faststart processing timed out.",
        ) from exc
    if (
        proc.returncode != 0
        or not output_path.is_file()
        or output_path.stat().st_size == 0
    ):
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="MP4 video could not be prepared for streaming playback.",
        )


def _extract_poster_png(
    video_path: Path,
    poster_png: Path,
    *,
    duration_ms: int,
) -> None:
    """Extract one opening video frame to ``poster_png``."""
    ffmpeg_bin = _require_tool_binary(
        "ffmpeg",
        "Video processing tool is unavailable.",
    )
    seek_seconds = min(1.0, (duration_ms / 1000.0) * 0.1)
    for seek in (seek_seconds, 0.0):
        try:
            proc = subprocess.run(  # noqa: S603
                [
                    ffmpeg_bin,
                    "-y",
                    "-v",
                    "error",
                    "-ss",
                    f"{seek:.3f}",
                    "-i",
                    str(video_path),
                    "-frames:v",
                    "1",
                    str(poster_png),
                ],
                capture_output=True,
                check=False,
                timeout=FFMPEG_POSTER_TIMEOUT_SECONDS,
            )
        except FileNotFoundError as exc:
            raise MediaProcessingError(
                status_code=500,
                code=ErrorCode.INTERNAL_ERROR,
                message="Video processing tool is unavailable.",
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise MediaProcessingError(
                status_code=422,
                code=ErrorCode.MEDIA_VALIDATION_FAILED,
                message="MP4 poster frame extraction timed out.",
            ) from exc
        if (
            proc.returncode == 0
            and poster_png.is_file()
            and poster_png.stat().st_size > 0
        ):
            return
    raise MediaProcessingError(
        status_code=422,
        code=ErrorCode.MEDIA_VALIDATION_FAILED,
        message="Could not extract a poster frame from the MP4 video.",
    )


def process_video_file(
    input_path: Path,
    *,
    declared_mime: str,
    work_dir: Path,
) -> ProcessedMediaResult:
    """Validate an MP4 (H.264/AAC, <=5 min), remux faststart, and build poster/thumb."""
    validate_magic_bytes_match(input_path, declared_mime)
    info = probe_mp4_video(input_path)
    source_path = work_dir / "source.mp4"
    _run_ffmpeg_faststart(input_path, source_path)
    src_sha, src_size = _hash_file(source_path)

    poster_png = work_dir / "poster_raw.png"
    _extract_poster_png(source_path, poster_png, duration_ms=info.duration_ms)

    prev_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(poster_png) as opened:
            opened.load()
            poster_variant = _save_static_webp(
                opened,
                work_dir / "poster.webp",
                variant_name=MediaVariantName.POSTER,
                max_edge=VIDEO_POSTER_MAX_EDGE,
                quality=82,
            )
            thumb_variant = _save_static_webp(
                opened,
                work_dir / "thumb.webp",
                variant_name=MediaVariantName.THUMB,
                max_edge=THUMB_MAX_EDGE,
                quality=80,
            )
            preview_variant = _save_agent_preview_jpeg(
                opened,
                work_dir / "agent_preview.jpg",
            )
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise MediaProcessingError(
            status_code=422,
            code=ErrorCode.MEDIA_VALIDATION_FAILED,
            message="MP4 poster frame could not be encoded.",
        ) from exc
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max

    source_variant = ProcessedVariant(
        variant_name=MediaVariantName.SOURCE,
        mime_type="video/mp4",
        path=source_path,
        size_bytes=src_size,
        sha256=src_sha,
        width=info.width,
        height=info.height,
        duration_ms=info.duration_ms,
    )
    return ProcessedMediaResult(
        mime_type="video/mp4",
        source_size_bytes=src_size,
        source_sha256=src_sha,
        width=info.width,
        height=info.height,
        duration_ms=info.duration_ms,
        variants=(thumb_variant, poster_variant, source_variant, preview_variant),
    )
