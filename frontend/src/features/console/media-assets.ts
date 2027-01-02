import { env } from '@/shared/config/env';
import {
  isMediaAssetKind,
  isMediaAssetStatus,
  isMediaAssetVariantName,
  type MediaAsset,
  type MediaAssetKind,
  type MediaAssetListResponse,
  type MediaAssetVariant,
  type MediaAssetVariantName,
  type MediaDeleteResult,
  type MediaQuota,
  type MediaUploadInit,
  type MediaUploadPartResult,
} from './types';
import { buildApiUrl } from './urls';

export const MEDIA_ALLOWED_IMAGE_MIMES = [
  'image/jpeg',
  'image/png',
  'image/webp',
  'image/gif',
] as const;

export const MEDIA_ALLOWED_VIDEO_MIMES = ['video/mp4'] as const;

export const MEDIA_ALLOWED_MIMES = [
  ...MEDIA_ALLOWED_IMAGE_MIMES,
  ...MEDIA_ALLOWED_VIDEO_MIMES,
] as const;

export type AllowedMediaMime = (typeof MEDIA_ALLOWED_MIMES)[number];

export const MEDIA_MAX_IMAGE_BYTES = 15 * 1024 * 1024; // 15 MiB (15,728,640)
export const MEDIA_MAX_VIDEO_BYTES = 100 * 1024 * 1024; // 100 MiB (104,857,600)
export const MEDIA_MAX_VIDEO_DURATION_MS = 300_000; // 5 minutes
export const MEDIA_MAX_PART_BYTES = 8 * 1024 * 1024; // 8 MiB (8,388,608)
export const MEDIA_DEFAULT_PART_BYTES = 4 * 1024 * 1024; // 4 MiB (4,194,304)
export const MEDIA_SESSION_QUOTA_BYTES = 300 * 1024 * 1024; // 300 MiB (314,572,800)
export const MEDIA_SESSION_MAX_ASSETS = 100;

export const MEDIA_DISPLAY_NAME_MAX = 200;
export const MEDIA_ALT_TEXT_MAX = 500;
export const MEDIA_MAX_TAGS = 16;
export const MEDIA_TAG_MAX_LENGTH = 32;

export const MEDIA_ACCEPT_ATTRIBUTE =
  'image/jpeg,image/png,image/webp,image/gif,video/mp4,.jpg,.jpeg,.png,.webp,.gif,.mp4';

export const MEDIA_FORMAT_HINTS =
  'JPEG / PNG / WebP / GIF ≤ 15 MiB (up to 40 MiB before resize); MP4 ≤ 100 MiB, ≤ 5 min; SVG unsupported';

const SHA256_HEX_PATTERN = /^[0-9a-f]{64}$/;
const ISO_UTC_PATTERN =
  /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$/;
const CONTENT_URL_PATTERN =
  /^\/api\/sessions\/[^/?#]+\/assets\/[^/?#]+\/content(?:\?variant=(?:source|web|thumb|poster|agent_preview))?$/;

const EXTENSION_MIME_MAP: Record<string, AllowedMediaMime> = {
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.png': 'image/png',
  '.webp': 'image/webp',
  '.gif': 'image/gif',
  '.mp4': 'video/mp4',
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isNonNegativeInt(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0;
}

function isPositiveInt(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1;
}

function isIsoUtcTimestamp(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    ISO_UTC_PATTERN.test(value) &&
    !Number.isNaN(Date.parse(value))
  );
}

export function codePointLength(value: string): number {
  return Array.from(value).length;
}

export function hasAsciiControlChars(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code < 0x20 || code === 0x7f) return true;
  }
  return false;
}

function extractExtension(filename: string): string {
  const trimmed = filename.trim().toLowerCase();
  const lastDot = trimmed.lastIndexOf('.');
  if (lastDot <= 0 || lastDot === trimmed.length - 1) return '';
  return trimmed.slice(lastDot);
}

export type MediaFileValidationResult =
  | {
      ok: true;
      kind: MediaAssetKind;
      mimeType: AllowedMediaMime;
    }
  | {
      ok: false;
      code: 'unsupported_media_type' | 'payload_too_large' | 'invalid_request';
      message: string;
    };

/**
 * Client-side pre-validation matching the frozen MVP media contract:
 * immediately rejects SVG (.svg/.svgz/image/svg+xml), unsupported MIME types,
 * empty files, images > 15 MiB, and MP4 videos > 100 MiB before hitting the
 * network.
 */
export function validateMediaFileForUpload(
  file: Pick<File, 'name' | 'size' | 'type'>,
): MediaFileValidationResult {
  const rawType = (file.type ?? '').split(';')[0]?.trim().toLowerCase() ?? '';
  const ext = extractExtension(file.name ?? '');

  if (
    rawType === 'image/svg+xml' ||
    rawType === 'image/svg' ||
    ext === '.svg' ||
    ext === '.svgz'
  ) {
    return {
      ok: false,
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
        ok: false,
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
      ok: false,
      code: 'unsupported_media_type',
      message:
        'Unsupported file type. Upload JPEG, PNG, WebP, GIF images or MP4 videos (SVG is not supported).',
    };
  }

  if (!Number.isFinite(file.size) || file.size <= 0) {
    return {
      ok: false,
      code: 'invalid_request',
      message: 'This file is empty and cannot be uploaded.',
    };
  }

  const kind: MediaAssetKind = resolvedMime === 'video/mp4' ? 'video' : 'image';
  if (kind === 'image' && file.size > MEDIA_MAX_IMAGE_BYTES) {
    return {
      ok: false,
      code: 'payload_too_large',
      message: `Image "${file.name}" exceeds the 15 MiB limit (${formatBytes(file.size)}).`,
    };
  }
  if (kind === 'video' && file.size > MEDIA_MAX_VIDEO_BYTES) {
    return {
      ok: false,
      code: 'payload_too_large',
      message: `MP4 video "${file.name}" exceeds the 100 MiB limit (${formatBytes(file.size)}).`,
    };
  }

  return { ok: true, kind, mimeType: resolvedMime };
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const kib = bytes / 1024;
  if (kib < 1024) {
    return kib >= 100 ? `${Math.round(kib)} KiB` : `${kib.toFixed(1)} KiB`;
  }
  const mib = kib / 1024;
  if (mib >= 100 || Number.isInteger(mib)) {
    return `${Math.round(mib)} MiB`;
  }
  return `${mib.toFixed(1)} MiB`;
}

export function formatDurationMs(durationMs: number | null): string | null {
  if (
    typeof durationMs !== 'number' ||
    !Number.isFinite(durationMs) ||
    durationMs <= 0
  ) {
    return null;
  }
  const totalSeconds = Math.max(1, Math.round(durationMs / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
}

export function formatDimensions(
  width: number | null,
  height: number | null,
): string | null {
  if (
    typeof width !== 'number' ||
    typeof height !== 'number' ||
    width <= 0 ||
    height <= 0
  ) {
    return null;
  }
  return `${width}×${height}`;
}

export function buildMediaAssetContentUrl(
  sessionId: string,
  assetId: string,
  variant?: MediaAssetVariantName,
  apiBase: string = env.API_URL,
): string {
  const basePath = `/sessions/${encodeURIComponent(sessionId)}/assets/${encodeURIComponent(assetId)}/content`;
  const path =
    variant !== undefined
      ? `${basePath}?variant=${encodeURIComponent(variant)}`
      : basePath;
  return buildApiUrl(apiBase, path);
}

/**
 * Resolves a variant `content_url` from the backend against the configured API
 * base, strictly allowing only contract-shaped `/api/sessions/.../assets/.../content`
 * paths so untrusted URLs can never leak into `<img>`/`<video>`.
 */
export function resolveMediaVariantUrl(
  variant: MediaAssetVariant | undefined,
  apiBase: string = env.API_URL,
): string | null {
  if (!variant) return null;
  const raw = variant.content_url.trim();
  if (!CONTENT_URL_PATTERN.test(raw)) return null;
  if (apiBase === '/api' || apiBase === '/api/') return raw;
  const withoutApiPrefix = raw.replace(/^\/api/, '');
  return buildApiUrl(apiBase, withoutApiPrefix);
}

export function getAssetVariant(
  asset: MediaAsset,
  name: MediaAssetVariantName,
): MediaAssetVariant | undefined {
  return asset.variants.find((variant) => variant.name === name);
}

export function getAssetThumbnailUrl(
  asset: MediaAsset,
  apiBase: string = env.API_URL,
): string | null {
  if (asset.status !== 'ready') return null;
  if (asset.kind === 'video') {
    const poster =
      getAssetVariant(asset, 'poster') ?? getAssetVariant(asset, 'thumb');
    return resolveMediaVariantUrl(poster, apiBase);
  }
  const thumb =
    getAssetVariant(asset, 'thumb') ??
    getAssetVariant(asset, 'web') ??
    getAssetVariant(asset, 'source');
  return resolveMediaVariantUrl(thumb, apiBase);
}

export function getAssetPreviewUrl(
  asset: MediaAsset,
  apiBase: string = env.API_URL,
): string | null {
  if (asset.status !== 'ready') return null;
  if (asset.kind === 'video') {
    const source = getAssetVariant(asset, 'source');
    return resolveMediaVariantUrl(source, apiBase);
  }
  const preview =
    getAssetVariant(asset, 'web') ??
    getAssetVariant(asset, 'source') ??
    getAssetVariant(asset, 'thumb');
  return resolveMediaVariantUrl(preview, apiBase);
}

export function getVideoPosterUrl(
  asset: MediaAsset,
  apiBase: string = env.API_URL,
): string | null {
  if (asset.status !== 'ready' || asset.kind !== 'video') return null;
  const poster =
    getAssetVariant(asset, 'poster') ?? getAssetVariant(asset, 'thumb');
  return resolveMediaVariantUrl(poster, apiBase);
}

/**
 * Builds a clean, plain-text reference for inserting a ready asset into the
 * chat Composer so the AI builder can locate it unambiguously in
 * `<<<ATOMS_TASK_DATA_JSON>>>` and `aetherAssets.js` on initial or rebuild turns.
 */
export function buildAssetChatReference(asset: MediaAsset): string {
  const safeName = asset.display_name.replace(/[\r\n]+/g, ' ').trim();
  const label = safeName !== '' ? safeName : asset.original_filename;
  const kindLabel = asset.kind === 'video' ? 'video' : 'image';
  return `Use uploaded ${kindLabel} "${label}" (asset_id: ${asset.id})`;
}

export function appendReferenceToDraft(
  draft: string,
  reference: string,
): string {
  if (draft.trim() === '') return reference;
  const separator = draft.endsWith('\n') ? '' : '\n';
  return `${draft}${separator}${reference}`;
}

export interface ParsedAssetChatReference {
  kind: MediaAssetKind;
  filename: string;
  assetId: string;
}

export interface ParsedAssetChatMessage {
  references: ParsedAssetChatReference[];
  text: string;
}

const IMAGE_REF_PREFIX = 'Use uploaded image "';
const VIDEO_REF_PREFIX = 'Use uploaded video "';
const ASSET_ID_MARKER = '" (asset_id: ';
const ASSET_ID_TOKEN_PATTERN = /^[A-Za-z0-9_-]{1,128}$/;

function nextIndexFrom(
  line: string,
  needle: string,
  current: number,
  fromIndex: number,
): number {
  if (current === -1 || current >= fromIndex) return current;
  return line.indexOf(needle, fromIndex);
}

function nextPrefixFrom(
  imageIndex: number,
  videoIndex: number,
): { index: number; kind: MediaAssetKind; prefixLength: number } | null {
  if (imageIndex === -1 && videoIndex === -1) return null;
  if (imageIndex !== -1 && (videoIndex === -1 || imageIndex < videoIndex)) {
    return {
      index: imageIndex,
      kind: 'image',
      prefixLength: IMAGE_REF_PREFIX.length,
    };
  }
  return {
    index: videoIndex,
    kind: 'video',
    prefixLength: VIDEO_REF_PREFIX.length,
  };
}

function joinRemainingLineSegments(parts: readonly string[]): string {
  let acc = '';
  for (const part of parts) {
    if (part === '') continue;
    if (acc === '') {
      acc = part;
      continue;
    }
    const left = acc.replace(/[ \t]+$/, '');
    const right = part.replace(/^[ \t]+/, '');
    if (left === '') {
      acc = right;
    } else if (right === '') {
      acc = left;
    } else {
      acc = `${left} ${right}`;
    }
  }
  return acc.trim();
}

/**
 * Serializes Composer text + visual attached asset chips into the exact
 * backend/agent-compatible prompt string (`buildAssetChatReference` per asset,
 * newline-separated) with deduplication by `asset.id`.
 */
export function serializeComposerMessage(
  draft: string,
  attachedAssets: readonly MediaAsset[],
): string {
  const trimmedDraft = draft.trim();
  const seenIds = new Set<string>();
  const references: string[] = [];
  for (const asset of attachedAssets) {
    if (seenIds.has(asset.id)) continue;
    seenIds.add(asset.id);
    references.push(buildAssetChatReference(asset));
  }
  if (references.length === 0) return trimmedDraft;
  let result = trimmedDraft;
  for (const reference of references) {
    result = appendReferenceToDraft(result, reference);
  }
  return result;
}

/**
 * Linear-time, ReDoS-safe parser extracting structured uploaded asset
 * references (`Use uploaded (image|video) "<label>" (asset_id: <id>)`) and
 * remaining user prose from a chat message. Messages without valid asset
 * references are returned completely untouched.
 */
export function parseAssetChatMessage(content: string): ParsedAssetChatMessage {
  if (
    !content.includes(IMAGE_REF_PREFIX) &&
    !content.includes(VIDEO_REF_PREFIX)
  ) {
    return { references: [], text: content };
  }

  const lines = content.split(/\r?\n/);
  const references: ParsedAssetChatReference[] = [];
  const seenAssetIds = new Set<string>();
  const keptLines: string[] = [];
  let droppedRefLineSinceLastText = false;

  for (const line of lines) {
    if (!line.includes(IMAGE_REF_PREFIX) && !line.includes(VIDEO_REF_PREFIX)) {
      if (
        line.trim() === '' &&
        droppedRefLineSinceLastText &&
        keptLines.length > 0 &&
        keptLines[keptLines.length - 1]?.trim() === ''
      ) {
        droppedRefLineSinceLastText = false;
        continue;
      }
      droppedRefLineSinceLastText = false;
      keptLines.push(line);
      continue;
    }

    let pos = 0;
    const textParts: string[] = [];
    let lineHadRef = false;
    let nextImageIdx = line.indexOf(IMAGE_REF_PREFIX, 0);
    let nextVideoIdx = line.indexOf(VIDEO_REF_PREFIX, 0);
    let nextMarkerIdx = line.indexOf(ASSET_ID_MARKER, 0);

    while (pos < line.length) {
      nextImageIdx = nextIndexFrom(line, IMAGE_REF_PREFIX, nextImageIdx, pos);
      nextVideoIdx = nextIndexFrom(line, VIDEO_REF_PREFIX, nextVideoIdx, pos);
      const prefix = nextPrefixFrom(nextImageIdx, nextVideoIdx);
      if (!prefix) {
        textParts.push(line.slice(pos));
        break;
      }

      const labelStart = prefix.index + prefix.prefixLength;
      nextMarkerIdx = nextIndexFrom(
        line,
        ASSET_ID_MARKER,
        nextMarkerIdx,
        labelStart,
      );
      if (nextMarkerIdx === -1) {
        textParts.push(line.slice(pos));
        break;
      }

      nextImageIdx = nextIndexFrom(
        line,
        IMAGE_REF_PREFIX,
        nextImageIdx,
        labelStart,
      );
      nextVideoIdx = nextIndexFrom(
        line,
        VIDEO_REF_PREFIX,
        nextVideoIdx,
        labelStart,
      );
      const nestedPrefix = nextPrefixFrom(nextImageIdx, nextVideoIdx);
      if (nestedPrefix !== null && nestedPrefix.index < nextMarkerIdx) {
        textParts.push(line.slice(pos, nestedPrefix.index));
        pos = nestedPrefix.index;
        continue;
      }

      const idStart = nextMarkerIdx + ASSET_ID_MARKER.length;
      const closeParenIndex = line.indexOf(')', idStart);
      if (closeParenIndex === -1) {
        textParts.push(line.slice(pos));
        break;
      }

      const filename = line.slice(labelStart, nextMarkerIdx);
      const assetId = line.slice(idStart, closeParenIndex);
      if (filename.trim() !== '' && ASSET_ID_TOKEN_PATTERN.test(assetId)) {
        if (prefix.index > pos) {
          textParts.push(line.slice(pos, prefix.index));
        }
        if (!seenAssetIds.has(assetId)) {
          seenAssetIds.add(assetId);
          references.push({
            kind: prefix.kind,
            filename,
            assetId,
          });
        }
        lineHadRef = true;
        pos = closeParenIndex + 1;
      } else {
        textParts.push(line.slice(pos, labelStart));
        pos = labelStart;
      }
    }

    if (!lineHadRef) {
      droppedRefLineSinceLastText = false;
      keptLines.push(line);
    } else {
      const remaining = joinRemainingLineSegments(textParts);
      if (remaining !== '') {
        droppedRefLineSinceLastText = false;
        keptLines.push(remaining);
      } else {
        droppedRefLineSinceLastText = true;
      }
    }
  }

  if (references.length === 0) {
    return { references: [], text: content };
  }

  while (keptLines.length > 0 && keptLines[0]?.trim() === '') {
    keptLines.shift();
  }
  while (
    keptLines.length > 0 &&
    keptLines[keptLines.length - 1]?.trim() === ''
  ) {
    keptLines.pop();
  }

  return {
    references,
    text: keptLines.join('\n'),
  };
}

export interface NormalizedAssetMetadata {
  display_name: string;
  alt_text: string | null;
  tags: string[];
}

export type AssetMetadataValidationResult =
  { ok: true; value: NormalizedAssetMetadata } | { ok: false; error: string };

export function parseTagsText(raw: string): string[] {
  if (raw.trim() === '') return [];
  return raw
    .split(',')
    .map((part) => part.trim().replace(/\s+/g, ' '))
    .filter((part) => part !== '');
}

export function validateAssetMetadataEdit(input: {
  displayName: string;
  altText: string;
  tagsText: string;
}): AssetMetadataValidationResult {
  const displayName = input.displayName.trim();
  if (displayName === '') {
    return { ok: false, error: 'Display name is required.' };
  }
  if (hasAsciiControlChars(displayName)) {
    return {
      ok: false,
      error: 'Display name cannot contain control characters.',
    };
  }
  if (codePointLength(displayName) > MEDIA_DISPLAY_NAME_MAX) {
    return {
      ok: false,
      error: `Display name must be at most ${MEDIA_DISPLAY_NAME_MAX} characters.`,
    };
  }

  const trimmedAlt = input.altText.trim();
  if (hasAsciiControlChars(trimmedAlt)) {
    return {
      ok: false,
      error: 'Alt text cannot contain control characters.',
    };
  }
  if (codePointLength(trimmedAlt) > MEDIA_ALT_TEXT_MAX) {
    return {
      ok: false,
      error: `Alt text must be at most ${MEDIA_ALT_TEXT_MAX} characters.`,
    };
  }

  const rawTokens = input.tagsText
    .split(',')
    .map((part) => part.trim().replace(/\s+/g, ' '))
    .filter((part) => part !== '');
  if (rawTokens.length > MEDIA_MAX_TAGS) {
    return {
      ok: false,
      error: `At most ${MEDIA_MAX_TAGS} tags are allowed.`,
    };
  }

  const dedupedTags: string[] = [];
  const seenLower = new Set<string>();
  for (const tag of rawTokens) {
    if (hasAsciiControlChars(tag)) {
      return {
        ok: false,
        error: 'Tags cannot contain control characters.',
      };
    }
    if (codePointLength(tag) > MEDIA_TAG_MAX_LENGTH) {
      return {
        ok: false,
        error: `Each tag must be at most ${MEDIA_TAG_MAX_LENGTH} characters.`,
      };
    }
    const lower = tag.toLowerCase();
    if (!seenLower.has(lower)) {
      seenLower.add(lower);
      dedupedTags.push(tag);
    }
  }

  return {
    ok: true,
    value: {
      display_name: displayName,
      alt_text: trimmedAlt === '' ? null : trimmedAlt,
      tags: dedupedTags,
    },
  };
}

export function sortMediaAssets(assets: readonly MediaAsset[]): MediaAsset[] {
  return assets.slice().sort((a, b) => {
    const timeA = Date.parse(a.created_at);
    const timeB = Date.parse(b.created_at);
    if (Number.isFinite(timeA) && Number.isFinite(timeB) && timeA !== timeB) {
      return timeB - timeA;
    }
    if (a.created_at !== b.created_at) {
      return b.created_at.localeCompare(a.created_at);
    }
    return b.id.localeCompare(a.id);
  });
}

export function computeQuotaFromAssets(
  assets: readonly MediaAsset[],
  base?: MediaQuota | null,
): MediaQuota {
  let usedBytes = 0;
  let assetCount = 0;
  for (const asset of assets) {
    if (asset.status === 'deleted' || asset.status === 'deleting') continue;
    assetCount += 1;
    if (asset.status !== 'failed') {
      usedBytes += asset.size_bytes;
    }
  }
  return {
    used_bytes: usedBytes,
    limit_bytes: base?.limit_bytes ?? MEDIA_SESSION_QUOTA_BYTES,
    asset_count: assetCount,
    max_assets: base?.max_assets ?? MEDIA_SESSION_MAX_ASSETS,
  };
}

export function parseMediaAssetVariant(
  value: unknown,
): MediaAssetVariant | null {
  if (!isRecord(value)) return null;
  if (
    !isMediaAssetVariantName(value.name) ||
    typeof value.mime_type !== 'string' ||
    value.mime_type.trim() === '' ||
    !isNonNegativeInt(value.size_bytes) ||
    typeof value.content_url !== 'string' ||
    value.content_url.trim() === ''
  ) {
    return null;
  }
  if (value.width !== null && !isPositiveInt(value.width)) return null;
  if (value.height !== null && !isPositiveInt(value.height)) return null;
  if (value.duration_ms !== null && !isPositiveInt(value.duration_ms)) {
    return null;
  }
  return {
    name: value.name,
    mime_type: value.mime_type,
    size_bytes: value.size_bytes,
    width: value.width,
    height: value.height,
    duration_ms: value.duration_ms,
    content_url: value.content_url,
  };
}

export function parseMediaAsset(value: unknown): MediaAsset | null {
  if (!isRecord(value)) return null;
  if (
    typeof value.id !== 'string' ||
    value.id.trim() === '' ||
    typeof value.session_id !== 'string' ||
    value.session_id.trim() === '' ||
    !isMediaAssetKind(value.kind) ||
    !isMediaAssetStatus(value.status) ||
    typeof value.display_name !== 'string' ||
    typeof value.original_filename !== 'string' ||
    typeof value.mime_type !== 'string' ||
    !isNonNegativeInt(value.size_bytes) ||
    !isIsoUtcTimestamp(value.created_at) ||
    !isIsoUtcTimestamp(value.updated_at)
  ) {
    return null;
  }
  if (
    value.sha256 !== null &&
    (typeof value.sha256 !== 'string' || !SHA256_HEX_PATTERN.test(value.sha256))
  ) {
    return null;
  }
  if (value.width !== null && !isPositiveInt(value.width)) return null;
  if (value.height !== null && !isPositiveInt(value.height)) return null;
  if (value.duration_ms !== null && !isPositiveInt(value.duration_ms)) {
    return null;
  }
  if (value.alt_text !== null && typeof value.alt_text !== 'string') {
    return null;
  }
  if (
    !Array.isArray(value.tags) ||
    !value.tags.every((tag) => typeof tag === 'string')
  ) {
    return null;
  }
  if (value.error_code !== null && typeof value.error_code !== 'string') {
    return null;
  }
  if (value.error_message !== null && typeof value.error_message !== 'string') {
    return null;
  }
  if (!Array.isArray(value.variants)) return null;
  const variants: MediaAssetVariant[] = [];
  for (const rawVariant of value.variants) {
    const parsed = parseMediaAssetVariant(rawVariant);
    if (!parsed) return null;
    variants.push(parsed);
  }
  return {
    id: value.id,
    session_id: value.session_id,
    kind: value.kind,
    status: value.status,
    display_name: value.display_name,
    original_filename: value.original_filename,
    mime_type: value.mime_type,
    size_bytes: value.size_bytes,
    sha256: value.sha256,
    width: value.width,
    height: value.height,
    duration_ms: value.duration_ms,
    alt_text: value.alt_text,
    tags: [...value.tags],
    error_code: value.error_code,
    error_message: value.error_message,
    variants,
    created_at: value.created_at,
    updated_at: value.updated_at,
  };
}

export function parseMediaQuota(value: unknown): MediaQuota | null {
  if (!isRecord(value)) return null;
  if (
    !isNonNegativeInt(value.used_bytes) ||
    !isPositiveInt(value.limit_bytes) ||
    !isNonNegativeInt(value.asset_count) ||
    !isPositiveInt(value.max_assets)
  ) {
    return null;
  }
  return {
    used_bytes: value.used_bytes,
    limit_bytes: value.limit_bytes,
    asset_count: value.asset_count,
    max_assets: value.max_assets,
  };
}

export function parseMediaAssetListResponse(
  value: unknown,
): MediaAssetListResponse | null {
  if (!isRecord(value) || !Array.isArray(value.assets)) return null;
  const quota = parseMediaQuota(value.quota);
  if (!quota) return null;
  const assets: MediaAsset[] = [];
  for (const rawAsset of value.assets) {
    const parsed = parseMediaAsset(rawAsset);
    if (!parsed) return null;
    assets.push(parsed);
  }
  return { assets, quota };
}

export function parseMediaUploadInit(value: unknown): MediaUploadInit | null {
  if (!isRecord(value)) return null;
  if (
    typeof value.upload_id !== 'string' ||
    value.upload_id.trim() === '' ||
    typeof value.asset_id !== 'string' ||
    value.asset_id.trim() === '' ||
    !isPositiveInt(value.part_size_bytes) ||
    !isPositiveInt(value.max_parts) ||
    !isIsoUtcTimestamp(value.expires_at)
  ) {
    return null;
  }
  return {
    upload_id: value.upload_id,
    asset_id: value.asset_id,
    part_size_bytes: value.part_size_bytes,
    max_parts: value.max_parts,
    expires_at: value.expires_at,
  };
}

export function parseMediaUploadPartResult(
  value: unknown,
): MediaUploadPartResult | null {
  if (!isRecord(value)) return null;
  if (
    !isPositiveInt(value.part_no) ||
    !isPositiveInt(value.size_bytes) ||
    typeof value.sha256 !== 'string' ||
    !SHA256_HEX_PATTERN.test(value.sha256)
  ) {
    return null;
  }
  return {
    part_no: value.part_no,
    size_bytes: value.size_bytes,
    sha256: value.sha256,
  };
}

export function parseMediaDeleteResult(
  value: unknown,
): MediaDeleteResult | null {
  if (!isRecord(value)) return null;
  if (
    value.deleted !== true ||
    typeof value.asset_id !== 'string' ||
    value.asset_id.trim() === '' ||
    typeof value.still_used_by_published !== 'boolean'
  ) {
    return null;
  }
  return {
    deleted: true,
    asset_id: value.asset_id,
    still_used_by_published: value.still_used_by_published,
  };
}
