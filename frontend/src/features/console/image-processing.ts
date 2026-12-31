import {
  type AllowedMediaMime,
  formatBytes,
  MEDIA_ALLOWED_MIMES,
  MEDIA_MAX_IMAGE_BYTES,
  MEDIA_MAX_VIDEO_BYTES,
} from './media-assets';
import type { MediaAssetKind } from './types';

export const IMAGE_CLIENT_PRELOAD_MAX_BYTES = 40 * 1024 * 1024; // 40 MiB (41,943,040)
export const IMAGE_UPLOAD_MAX_BYTES = MEDIA_MAX_IMAGE_BYTES; // 15 MiB (15,728,640)
export const IMAGE_DEFAULT_MAX_EDGE = 2560;
export const IMAGE_MAX_EDGE_PRESETS = [2560, 2048, 1920, 1024] as const;
export type ImageMaxEdgePreset = (typeof IMAGE_MAX_EDGE_PRESETS)[number];

export const IMAGE_WEBP_QUALITY = 0.85;
export const IMAGE_JPEG_QUALITY = 0.88;
export const IMAGE_PREVIEW_MAX_EDGE = 1600;

/**
 * iOS Safari enforces a ~16.7 MP (4096 x 4096) Canvas backing-store limit and
 * silently fails or crashes tabs above it.
 */
export const IOS_SAFE_CANVAS_MAX_PIXELS = 16_777_216;
export const IOS_SAFE_CANVAS_MAX_EDGE = 4096;

export type ImageAspectPresetId = 'free' | '16:9' | '4:3' | '1:1' | '9:16';

export interface ImageAspectPreset {
  id: ImageAspectPresetId;
  label: string;
  aspect: number | undefined;
}

export const IMAGE_ASPECT_PRESETS: readonly ImageAspectPreset[] = [
  { id: 'free', label: 'Free', aspect: undefined },
  { id: '16:9', label: '16:9', aspect: 16 / 9 },
  { id: '4:3', label: '4:3', aspect: 4 / 3 },
  { id: '1:1', label: '1:1', aspect: 1 },
  { id: '9:16', label: '9:16', aspect: 9 / 16 },
] as const;

export type RotationDegrees = 0 | 90 | 180 | 270;

export interface PercentCropRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface PixelCropRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface ImageEditSettings {
  aspectPreset: ImageAspectPresetId;
  maxEdge: ImageMaxEdgePreset;
  rotation: RotationDegrees;
  crop: PercentCropRect | null;
}

export const DEFAULT_IMAGE_EDIT_SETTINGS: ImageEditSettings = {
  aspectPreset: 'free',
  maxEdge: IMAGE_DEFAULT_MAX_EDGE,
  rotation: 0,
  crop: null,
};

export interface TargetImageDimensions {
  rotatedWidth: number;
  rotatedHeight: number;
  cropRect: PixelCropRect;
  outputWidth: number;
  outputHeight: number;
  wasCropped: boolean;
  wasDownscaled: boolean;
  originalSizeKept: boolean;
}

export interface DecodedImageSource {
  source: CanvasImageSource;
  width: number;
  height: number;
  close: () => void;
}

export type MediaFileIntakeResult =
  | {
      action: 'passthrough';
      kind: MediaAssetKind;
      mimeType: AllowedMediaMime;
      reason: 'video' | 'animated';
    }
  | {
      action: 'editor';
      kind: 'image';
      mimeType: Exclude<AllowedMediaMime, 'video/mp4'>;
    }
  | {
      action: 'reject';
      code: 'unsupported_media_type' | 'payload_too_large' | 'invalid_request';
      message: string;
    };

export type ProcessStaticImageResult =
  | {
      ok: true;
      file: File;
      width: number | null;
      height: number | null;
      mimeType: AllowedMediaMime;
      usedFallback: boolean;
    }
  | {
      ok: false;
      code: 'payload_too_large' | 'media_validation_failed';
      message: string;
    };

const EXTENSION_MIME_MAP: Record<string, AllowedMediaMime> = {
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.png': 'image/png',
  '.webp': 'image/webp',
  '.gif': 'image/gif',
  '.mp4': 'video/mp4',
};

const MIME_EXTENSION_MAP: Record<AllowedMediaMime, string> = {
  'image/jpeg': '.jpg',
  'image/png': '.png',
  'image/webp': '.webp',
  'image/gif': '.gif',
  'video/mp4': '.mp4',
};

const WEBP_HEADER_SCAN_BYTES = 256 * 1024;
const GIF_HEADER_SCAN_BYTES = IMAGE_UPLOAD_MAX_BYTES;

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function extractExtension(filename: string): string {
  const trimmed = filename.trim().toLowerCase();
  const lastDot = trimmed.lastIndexOf('.');
  if (lastDot <= 0 || lastDot === trimmed.length - 1) return '';
  return trimmed.slice(lastDot);
}

export function normalizeRotation(degrees: number): RotationDegrees {
  const snapped = Math.round(degrees / 90) * 90;
  const mod = ((snapped % 360) + 360) % 360;
  if (mod === 90 || mod === 180 || mod === 270) return mod;
  return 0;
}

export function rotateClockwise(rotation: RotationDegrees): RotationDegrees {
  return normalizeRotation(rotation + 90);
}

export function rotateCounterClockwise(
  rotation: RotationDegrees,
): RotationDegrees {
  return normalizeRotation(rotation - 90);
}

export function getRotatedDimensions(
  width: number,
  height: number,
  rotation: RotationDegrees,
): { width: number; height: number } {
  if (rotation === 90 || rotation === 270) {
    return { width: height, height: width };
  }
  return { width, height };
}

export function clampToCanvasMemoryLimit(
  width: number,
  height: number,
  maxPixels: number = IOS_SAFE_CANVAS_MAX_PIXELS,
  maxEdge: number = IOS_SAFE_CANVAS_MAX_EDGE,
): { width: number; height: number; clamped: boolean } {
  const safeW = Math.max(1, Math.round(width));
  const safeH = Math.max(1, Math.round(height));
  let scale = 1;
  const longest = Math.max(safeW, safeH);
  if (longest > maxEdge) {
    scale = Math.min(scale, maxEdge / longest);
  }
  const pixels = safeW * safeH;
  if (pixels > maxPixels) {
    scale = Math.min(scale, Math.sqrt(maxPixels / pixels));
  }
  if (scale >= 1) {
    return { width: safeW, height: safeH, clamped: false };
  }
  return {
    width: Math.max(1, Math.floor(safeW * scale)),
    height: Math.max(1, Math.floor(safeH * scale)),
    clamped: true,
  };
}

/**
 * Pure binary parser for GIF87a / GIF89a streams.
 * Returns true if and only if the file contains at least 2 Image Descriptors
 * (0x2C), meaning it is a multi-frame animated GIF that must bypass Canvas.
 */
export function isAnimatedGifBytes(bytes: Uint8Array): boolean {
  if (bytes.length < 14) return false;
  // "GIF87a" or "GIF89a"
  if (
    bytes[0] !== 0x47 ||
    bytes[1] !== 0x49 ||
    bytes[2] !== 0x46 ||
    bytes[3] !== 0x38 ||
    (bytes[4] !== 0x37 && bytes[4] !== 0x39) ||
    bytes[5] !== 0x61
  ) {
    return false;
  }

  const lsdPacked = bytes[10] ?? 0;
  const hasGct = (lsdPacked & 0x80) !== 0;
  const gctSize = hasGct ? 3 * (1 << ((lsdPacked & 0x07) + 1)) : 0;
  let offset = 13 + gctSize;
  let imageDescriptors = 0;

  while (offset < bytes.length) {
    const introducer = bytes[offset];
    if (introducer === 0x3b) {
      // GIF Trailer
      break;
    }
    if (introducer === 0x2c) {
      // Image Descriptor (10 bytes)
      imageDescriptors += 1;
      if (imageDescriptors >= 2) return true;
      if (offset + 10 > bytes.length) break;
      const localPacked = bytes[offset + 9] ?? 0;
      const hasLct = (localPacked & 0x80) !== 0;
      const lctSize = hasLct ? 3 * (1 << ((localPacked & 0x07) + 1)) : 0;
      offset += 10 + lctSize;
      // LZW minimum code size byte
      if (offset >= bytes.length) break;
      offset += 1;
      // Skip data sub-blocks
      while (offset < bytes.length) {
        const subBlockSize = bytes[offset] ?? 0;
        offset += 1;
        if (subBlockSize === 0) break;
        offset += subBlockSize;
      }
      continue;
    }
    if (introducer === 0x21) {
      // Extension block: introducer (1) + label (1) + sub-blocks
      if (offset + 2 > bytes.length) break;
      offset += 2;
      while (offset < bytes.length) {
        const subBlockSize = bytes[offset] ?? 0;
        offset += 1;
        if (subBlockSize === 0) break;
        offset += subBlockSize;
      }
      continue;
    }
    // Unexpected or corrupt byte: bail safely.
    break;
  }

  return imageDescriptors >= 2;
}

function readFourCC(bytes: Uint8Array, offset: number): string {
  return String.fromCharCode(
    bytes[offset] ?? 0,
    bytes[offset + 1] ?? 0,
    bytes[offset + 2] ?? 0,
    bytes[offset + 3] ?? 0,
  );
}

function readUint32LE(bytes: Uint8Array, offset: number): number {
  return (
    ((bytes[offset] ?? 0) |
      ((bytes[offset + 1] ?? 0) << 8) |
      ((bytes[offset + 2] ?? 0) << 16) |
      ((bytes[offset + 3] ?? 0) << 24)) >>>
    0
  );
}

/**
 * Pure binary parser for RIFF...WEBP containers.
 * Returns true when either the VP8X extended header's animation flag (bit 1)
 * is set or an ANIM / ANMF chunk is present.
 */
export function isAnimatedWebpBytes(bytes: Uint8Array): boolean {
  if (bytes.length < 16) return false;
  if (readFourCC(bytes, 0) !== 'RIFF' || readFourCC(bytes, 8) !== 'WEBP') {
    return false;
  }

  let offset = 12;
  while (offset + 8 <= bytes.length) {
    const fourCC = readFourCC(bytes, offset);
    const chunkSize = readUint32LE(bytes, offset + 4);
    const payloadOffset = offset + 8;

    if (fourCC === 'VP8X' && chunkSize >= 10 && payloadOffset < bytes.length) {
      const flags = bytes[payloadOffset] ?? 0;
      if ((flags & 0x02) !== 0) return true;
    }
    if (fourCC === 'ANIM' || fourCC === 'ANMF') {
      return true;
    }

    const paddedSize = chunkSize + (chunkSize % 2);
    const nextOffset = payloadOffset + paddedSize;
    if (nextOffset <= offset || nextOffset > bytes.length) break;
    offset = nextOffset;
  }

  return false;
}

async function readBlobPrefix(
  blob: Blob,
  maxBytes: number,
): Promise<Uint8Array> {
  const slice = blob.slice(0, Math.min(blob.size, maxBytes));
  if (typeof slice.arrayBuffer === 'function') {
    return new Uint8Array(await slice.arrayBuffer());
  }
  return new Uint8Array(0);
}

export async function detectAnimatedImage(
  file: Blob,
  mimeType: AllowedMediaMime,
): Promise<boolean> {
  try {
    if (mimeType === 'image/gif') {
      const bytes = await readBlobPrefix(file, GIF_HEADER_SCAN_BYTES);
      return isAnimatedGifBytes(bytes);
    }
    if (mimeType === 'image/webp') {
      const bytes = await readBlobPrefix(file, WEBP_HEADER_SCAN_BYTES);
      return isAnimatedWebpBytes(bytes);
    }
  } catch {
    return false;
  }
  return false;
}

/**
 * Classifies a selected/dropped/pasted media file before upload:
 * - Rejects SVG, unsupported MIME types, empty files, MP4 > 100 MiB,
 *   animated GIF/WebP > 15 MiB, and static images > 40 MiB immediately.
 * - Routes MP4 videos and animated GIF/WebP directly to passthrough upload.
 * - Routes static images (<= 40 MiB) into the crop/resize editor or batch queue.
 */
export async function classifyMediaFileForIntake(
  file: File,
): Promise<MediaFileIntakeResult> {
  const rawType = (file.type ?? '').split(';')[0]?.trim().toLowerCase() ?? '';
  const ext = extractExtension(file.name ?? '');

  if (
    rawType === 'image/svg+xml' ||
    rawType === 'image/svg' ||
    ext === '.svg' ||
    ext === '.svgz'
  ) {
    return {
      action: 'reject',
      code: 'unsupported_media_type',
      message:
        'SVG files are not supported. Upload JPEG, PNG, WebP, GIF images or MP4 videos.',
    };
  }

  let resolvedMime: AllowedMediaMime | null = null;
  if (rawType !== '') {
    if ((MEDIA_ALLOWED_MIMES as readonly string[]).includes(rawType)) {
      resolvedMime = rawType as AllowedMediaMime;
    } else {
      return {
        action: 'reject',
        code: 'unsupported_media_type',
        message:
          'Unsupported file type. Upload JPEG, PNG, WebP, GIF images or MP4 videos (SVG is not supported).',
      };
    }
  } else if (ext !== '' && Object.hasOwn(EXTENSION_MIME_MAP, ext)) {
    resolvedMime = EXTENSION_MIME_MAP[ext] ?? null;
  }

  if (resolvedMime === null) {
    return {
      action: 'reject',
      code: 'unsupported_media_type',
      message:
        'Unsupported file type. Upload JPEG, PNG, WebP, GIF images or MP4 videos (SVG is not supported).',
    };
  }

  if (!Number.isFinite(file.size) || file.size <= 0) {
    return {
      action: 'reject',
      code: 'invalid_request',
      message: 'This file is empty and cannot be uploaded.',
    };
  }

  if (resolvedMime === 'video/mp4') {
    if (file.size > MEDIA_MAX_VIDEO_BYTES) {
      return {
        action: 'reject',
        code: 'payload_too_large',
        message: `MP4 video "${file.name}" exceeds the 100 MiB limit (${formatBytes(file.size)}).`,
      };
    }
    return {
      action: 'passthrough',
      kind: 'video',
      mimeType: 'video/mp4',
      reason: 'video',
    };
  }

  if (file.size > IMAGE_CLIENT_PRELOAD_MAX_BYTES) {
    return {
      action: 'reject',
      code: 'payload_too_large',
      message: `Image "${file.name}" exceeds the 40 MiB pre-upload limit (${formatBytes(file.size)}).`,
    };
  }

  if (resolvedMime === 'image/gif' || resolvedMime === 'image/webp') {
    const animated = await detectAnimatedImage(file, resolvedMime);
    if (animated) {
      if (file.size > IMAGE_UPLOAD_MAX_BYTES) {
        return {
          action: 'reject',
          code: 'payload_too_large',
          message: `Animated image "${file.name}" exceeds the 15 MiB limit (${formatBytes(file.size)}).`,
        };
      }
      return {
        action: 'passthrough',
        kind: 'image',
        mimeType: resolvedMime,
        reason: 'animated',
      };
    }
  }

  return {
    action: 'editor',
    kind: 'image',
    mimeType: resolvedMime,
  };
}

export function isFullFrameCrop(crop: PercentCropRect | null): boolean {
  if (!crop) return true;
  if (crop.width <= 0 || crop.height <= 0) return true;
  return (
    Math.abs(crop.x) < 0.05 &&
    Math.abs(crop.y) < 0.05 &&
    Math.abs(crop.width - 100) < 0.05 &&
    Math.abs(crop.height - 100) < 0.05
  );
}

/**
 * Computes exact crop pixel bounds and final downscaled dimensions with strict
 * never-upscale semantics and iOS Safari 16.7 MP Canvas safety clamping.
 */
export function computeTargetDimensions(input: {
  sourceWidth: number;
  sourceHeight: number;
  rotation: RotationDegrees;
  crop: PercentCropRect | null;
  maxEdge: number;
}): TargetImageDimensions {
  const safeW = Math.max(1, Math.round(input.sourceWidth));
  const safeH = Math.max(1, Math.round(input.sourceHeight));
  const rotated = getRotatedDimensions(safeW, safeH, input.rotation);

  let cropX = 0;
  let cropY = 0;
  let cropW = rotated.width;
  let cropH = rotated.height;
  let wasCropped = false;

  if (input.crop && !isFullFrameCrop(input.crop)) {
    const pctX = clamp(input.crop.x, 0, 100);
    const pctY = clamp(input.crop.y, 0, 100);
    const pctW = clamp(input.crop.width, 0, 100 - pctX);
    const pctH = clamp(input.crop.height, 0, 100 - pctY);
    cropX = clamp(
      Math.round((pctX / 100) * rotated.width),
      0,
      rotated.width - 1,
    );
    cropY = clamp(
      Math.round((pctY / 100) * rotated.height),
      0,
      rotated.height - 1,
    );
    cropW = clamp(
      Math.round((pctW / 100) * rotated.width),
      1,
      rotated.width - cropX,
    );
    cropH = clamp(
      Math.round((pctH / 100) * rotated.height),
      1,
      rotated.height - cropY,
    );
    wasCropped =
      cropX !== 0 ||
      cropY !== 0 ||
      cropW !== rotated.width ||
      cropH !== rotated.height;
  }

  const maxEdge = Math.max(1, Math.round(input.maxEdge));
  const longestEdge = Math.max(cropW, cropH);

  let outputWidth = cropW;
  let outputHeight = cropH;
  let wasDownscaled = false;

  if (longestEdge > maxEdge) {
    const scale = maxEdge / longestEdge;
    outputWidth = clamp(Math.round(cropW * scale), 1, maxEdge);
    outputHeight = clamp(Math.round(cropH * scale), 1, maxEdge);
    wasDownscaled = true;
  }

  const guarded = clampToCanvasMemoryLimit(outputWidth, outputHeight);
  if (guarded.clamped) {
    outputWidth = guarded.width;
    outputHeight = guarded.height;
    wasDownscaled = true;
  }

  return {
    rotatedWidth: rotated.width,
    rotatedHeight: rotated.height,
    cropRect: { x: cropX, y: cropY, width: cropW, height: cropH },
    outputWidth,
    outputHeight,
    wasCropped,
    wasDownscaled,
    originalSizeKept: !wasDownscaled,
  };
}

/**
 * Fast, deterministic estimate of normalized WebP output byte size for live UI
 * feedback while dragging crop handles or switching presets.
 */
export function estimateProcessedImageBytes(input: {
  originalBytes: number;
  originalWidth: number;
  originalHeight: number;
  outputWidth: number;
  outputHeight: number;
  sourceMime: string;
}): number {
  const safeOriginalBytes = Math.max(1, input.originalBytes);
  const originalPixels = Math.max(
    1,
    input.originalWidth * input.originalHeight,
  );
  const outputPixels = Math.max(1, input.outputWidth * input.outputHeight);
  const pixelRatio = Math.min(1, outputPixels / originalPixels);

  const mime = input.sourceMime.trim().toLowerCase();
  const formatFactor =
    mime === 'image/png'
      ? 0.35
      : mime === 'image/gif'
        ? 0.55
        : mime === 'image/webp'
          ? 0.85
          : 0.72;

  const estimated = Math.round(safeOriginalBytes * pixelRatio * formatFactor);
  // Keep a sensible lower bound so tiny crops never report 0 B.
  return Math.max(Math.min(safeOriginalBytes, 512), estimated);
}

/**
 * Replaces the file extension to match the actual exported MIME type while
 * preserving the original filename stem so backend `display_name` derivation
 * remains identical.
 */
export function buildProcessedFilename(
  originalFilename: string,
  outputMime: AllowedMediaMime,
): string {
  const targetExt = MIME_EXTENSION_MAP[outputMime] ?? '.webp';
  const trimmed = originalFilename.trim() || 'image';
  const lastSlash = Math.max(
    trimmed.lastIndexOf('/'),
    trimmed.lastIndexOf('\\'),
  );
  const base = lastSlash >= 0 ? trimmed.slice(lastSlash + 1) : trimmed;
  const lastDot = base.lastIndexOf('.');
  const stem = lastDot > 0 ? base.slice(0, lastDot) : base;
  const safeStem = stem.trim() || 'image';
  return `${safeStem}${targetExt}`;
}

/**
 * Decodes an image file with EXIF orientation applied into pixel coordinates.
 * Prefers `createImageBitmap(file, { imageOrientation: 'from-image' })` and
 * falls back cleanly to `HTMLImageElement` when unavailable.
 */
export async function decodeImageFile(file: Blob): Promise<DecodedImageSource> {
  if (typeof createImageBitmap === 'function') {
    try {
      const bitmap = await createImageBitmap(file, {
        imageOrientation: 'from-image',
      });
      if (bitmap.width > 0 && bitmap.height > 0) {
        return {
          source: bitmap,
          width: bitmap.width,
          height: bitmap.height,
          close: () => {
            try {
              bitmap.close();
            } catch {
              // Ignore already-closed bitmap.
            }
          },
        };
      }
      bitmap.close();
    } catch {
      // Fall through to HTMLImageElement fallback (e.g. environments without
      // ImageBitmapOptions support or specific codec quirks).
    }
  }

  if (typeof Image === 'undefined' || typeof URL === 'undefined') {
    throw new Error('Image decoding is unavailable in this environment.');
  }

  const objectUrl = URL.createObjectURL(file);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const element = new Image();
      element.decoding = 'async';
      element.onload = () => resolve(element);
      element.onerror = () => reject(new Error('Could not decode image.'));
      element.src = objectUrl;
    });
    const width = img.naturalWidth || img.width;
    const height = img.naturalHeight || img.height;
    if (width <= 0 || height <= 0) {
      URL.revokeObjectURL(objectUrl);
      throw new Error('Decoded image has invalid dimensions.');
    }
    return {
      source: img,
      width,
      height,
      close: () => {
        try {
          URL.revokeObjectURL(objectUrl);
        } catch {
          // Ignore revoke errors.
        }
      },
    };
  } catch (error) {
    try {
      URL.revokeObjectURL(objectUrl);
    } catch {
      // Ignore revoke errors.
    }
    throw error;
  }
}

function drawTransformedImage(
  ctx: CanvasRenderingContext2D,
  source: CanvasImageSource,
  sourceWidth: number,
  sourceHeight: number,
  rotation: RotationDegrees,
  cropRect: PixelCropRect,
  outputWidth: number,
  outputHeight: number,
): void {
  const scaleX = outputWidth / Math.max(1, cropRect.width);
  const scaleY = outputHeight / Math.max(1, cropRect.height);

  ctx.save();
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = 'high';
  ctx.scale(scaleX, scaleY);
  ctx.translate(-cropRect.x, -cropRect.y);

  if (rotation === 90) {
    ctx.translate(sourceHeight, 0);
    ctx.rotate(Math.PI / 2);
  } else if (rotation === 180) {
    ctx.translate(sourceWidth, sourceHeight);
    ctx.rotate(Math.PI);
  } else if (rotation === 270) {
    ctx.translate(0, sourceWidth);
    ctx.rotate((3 * Math.PI) / 2);
  }

  ctx.drawImage(source, 0, 0, sourceWidth, sourceHeight);
  ctx.restore();
}

function canvasToBlob(
  canvas: HTMLCanvasElement,
  mimeType: string,
  quality?: number,
): Promise<Blob | null> {
  return new Promise((resolve) => {
    try {
      canvas.toBlob((blob) => resolve(blob), mimeType, quality);
    } catch {
      resolve(null);
    }
  });
}

function canvasHasTransparency(canvas: HTMLCanvasElement): boolean {
  try {
    const sampleMax = 128;
    const scale = Math.min(
      1,
      sampleMax / Math.max(canvas.width, canvas.height),
    );
    const sw = Math.max(1, Math.round(canvas.width * scale));
    const sh = Math.max(1, Math.round(canvas.height * scale));
    const sample = document.createElement('canvas');
    sample.width = sw;
    sample.height = sh;
    const ctx = sample.getContext('2d');
    if (!ctx) return false;
    ctx.drawImage(canvas, 0, 0, sw, sh);
    const data = ctx.getImageData(0, 0, sw, sh).data;
    sample.width = 0;
    sample.height = 0;
    for (let index = 3; index < data.length; index += 4) {
      if ((data[index] ?? 255) < 255) return true;
    }
    return false;
  } catch {
    return false;
  }
}

/**
 * Renders a memory-safe rotated preview Blob URL for the interactive crop
 * editor so `ReactCrop` always operates on upright pixels without exceeding
 * mobile Canvas limits. Caller owns and MUST revoke the returned object URL.
 */
export async function renderRotatedPreviewUrl(
  decoded: DecodedImageSource,
  rotation: RotationDegrees,
  maxPreviewEdge: number = IMAGE_PREVIEW_MAX_EDGE,
): Promise<string> {
  const dims = computeTargetDimensions({
    sourceWidth: decoded.width,
    sourceHeight: decoded.height,
    rotation,
    crop: null,
    maxEdge: maxPreviewEdge,
  });
  const canvas = document.createElement('canvas');
  canvas.width = dims.outputWidth;
  canvas.height = dims.outputHeight;
  try {
    const ctx = canvas.getContext('2d');
    if (!ctx) {
      throw new Error('Canvas 2D context is unavailable.');
    }
    drawTransformedImage(
      ctx,
      decoded.source,
      decoded.width,
      decoded.height,
      rotation,
      dims.cropRect,
      dims.outputWidth,
      dims.outputHeight,
    );
    const blob =
      (await canvasToBlob(canvas, 'image/webp', 0.9)) ??
      (await canvasToBlob(canvas, 'image/png'));
    if (!blob) {
      throw new Error('Failed to generate preview blob.');
    }
    return URL.createObjectURL(blob);
  } finally {
    canvas.width = 0;
    canvas.height = 0;
  }
}

export interface ProcessStaticImageDependencies {
  decode?: (file: Blob) => Promise<DecodedImageSource>;
  createCanvas?: () => HTMLCanvasElement;
  exportBlob?: (
    canvas: HTMLCanvasElement,
    mimeType: string,
    quality?: number,
  ) => Promise<Blob | null>;
  detectTransparency?: (canvas: HTMLCanvasElement) => boolean;
}

function resolveRawImageMime(
  file: Pick<File, 'name' | 'type'>,
): AllowedMediaMime {
  const rawType = (file.type ?? '').split(';')[0]?.trim().toLowerCase() ?? '';
  if ((MEDIA_ALLOWED_MIMES as readonly string[]).includes(rawType)) {
    return rawType as AllowedMediaMime;
  }
  const ext = extractExtension(file.name ?? '');
  return EXTENSION_MIME_MAP[ext] ?? 'image/jpeg';
}

function fallbackOrRejectOnCanvasFailure(file: File): ProcessStaticImageResult {
  if (file.size <= IMAGE_UPLOAD_MAX_BYTES) {
    return {
      ok: true,
      file,
      width: null,
      height: null,
      mimeType: resolveRawImageMime(file),
      usedFallback: true,
    };
  }
  return {
    ok: false,
    code: 'payload_too_large',
    message: `Could not optimize "${file.name}" in the browser and the original file exceeds the 15 MiB upload limit (${formatBytes(file.size)}). Please resize it or choose a smaller file (≤ 15 MiB).`,
  };
}

/**
 * Crops, rotates, and downscales a static image file into normalized WebP
 * (quality 0.85, preserving 8-bit Alpha) with PNG/JPEG fallback when WebP
 * encoding is unsupported and safe raw-file fallback (<= 15 MiB only) when
 * Canvas decode/export fails.
 */
export async function processStaticImage(
  file: File,
  settings: Pick<ImageEditSettings, 'rotation' | 'crop' | 'maxEdge'>,
  deps: ProcessStaticImageDependencies = {},
): Promise<ProcessStaticImageResult> {
  const decode = deps.decode ?? decodeImageFile;
  const createCanvas =
    deps.createCanvas ??
    (() => {
      if (typeof document === 'undefined') {
        throw new Error('Canvas is unavailable.');
      }
      return document.createElement('canvas');
    });
  const exportBlob = deps.exportBlob ?? canvasToBlob;
  const detectTransparency = deps.detectTransparency ?? canvasHasTransparency;

  let decoded: DecodedImageSource | null = null;
  let canvas: HTMLCanvasElement | null = null;

  try {
    decoded = await decode(file);
    const target = computeTargetDimensions({
      sourceWidth: decoded.width,
      sourceHeight: decoded.height,
      rotation: settings.rotation,
      crop: settings.crop,
      maxEdge: settings.maxEdge,
    });

    canvas = createCanvas();
    canvas.width = target.outputWidth;
    canvas.height = target.outputHeight;
    const ctx = canvas.getContext('2d');
    if (!ctx) {
      return fallbackOrRejectOnCanvasFailure(file);
    }

    drawTransformedImage(
      ctx,
      decoded.source,
      decoded.width,
      decoded.height,
      settings.rotation,
      target.cropRect,
      target.outputWidth,
      target.outputHeight,
    );

    let blob = await exportBlob(canvas, 'image/webp', IMAGE_WEBP_QUALITY);
    let actualMime: AllowedMediaMime | null =
      blob && blob.type === 'image/webp' ? 'image/webp' : null;

    // If WebP exceeded 15 MiB (rare for 2560px), retry with slightly lower quality.
    if (
      blob &&
      actualMime === 'image/webp' &&
      blob.size > IMAGE_UPLOAD_MAX_BYTES
    ) {
      for (const retryQuality of [0.72, 0.58]) {
        const smaller = await exportBlob(canvas, 'image/webp', retryQuality);
        if (smaller && smaller.type === 'image/webp') {
          blob = smaller;
          if (blob.size <= IMAGE_UPLOAD_MAX_BYTES) break;
        }
      }
    }

    // Fallback when browser Canvas cannot encode WebP.
    if (!blob || actualMime === null) {
      const rawMime = resolveRawImageMime(file);
      const mayHaveAlpha = rawMime !== 'image/jpeg';
      const hasAlpha = mayHaveAlpha && detectTransparency(canvas);
      const fallbackMime: AllowedMediaMime = hasAlpha
        ? 'image/png'
        : 'image/jpeg';
      const fallbackBlob = await exportBlob(
        canvas,
        fallbackMime,
        fallbackMime === 'image/jpeg' ? IMAGE_JPEG_QUALITY : undefined,
      );
      if (fallbackBlob && fallbackBlob.size > 0) {
        blob = fallbackBlob;
        actualMime =
          fallbackBlob.type === 'image/png' ||
          fallbackBlob.type === 'image/jpeg'
            ? (fallbackBlob.type as AllowedMediaMime)
            : fallbackMime;
      } else {
        return fallbackOrRejectOnCanvasFailure(file);
      }
    }

    if (blob.size <= 0) {
      return fallbackOrRejectOnCanvasFailure(file);
    }

    if (blob.size > IMAGE_UPLOAD_MAX_BYTES) {
      return {
        ok: false,
        code: 'payload_too_large',
        message: `Optimized image "${file.name}" is still ${formatBytes(blob.size)}, exceeding the 15 MiB upload limit. Try a smaller max edge or tighter crop.`,
      };
    }

    const outputName = buildProcessedFilename(file.name, actualMime);
    const processedFile = new File([blob], outputName, {
      type: actualMime,
      lastModified: file.lastModified,
    });

    return {
      ok: true,
      file: processedFile,
      width: target.outputWidth,
      height: target.outputHeight,
      mimeType: actualMime,
      usedFallback: false,
    };
  } catch {
    return fallbackOrRejectOnCanvasFailure(file);
  } finally {
    if (decoded) {
      decoded.close();
    }
    if (canvas) {
      canvas.width = 0;
      canvas.height = 0;
    }
  }
}
