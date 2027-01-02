import {
  appendReferenceToDraft,
  buildAssetChatReference,
  buildMediaAssetContentUrl,
  computeQuotaFromAssets,
  formatBytes,
  formatDimensions,
  formatDurationMs,
  getAssetPreviewUrl,
  getAssetThumbnailUrl,
  getVideoPosterUrl,
  MEDIA_MAX_IMAGE_BYTES,
  MEDIA_MAX_VIDEO_BYTES,
  parseAssetChatMessage,
  parseMediaAsset,
  parseMediaAssetListResponse,
  parseMediaDeleteResult,
  parseMediaUploadInit,
  parseMediaUploadPartResult,
  resolveMediaVariantUrl,
  serializeComposerMessage,
  validateAssetMetadataEdit,
  validateMediaFileForUpload,
} from './media-assets';
import type { MediaAsset } from './types';

const sampleAsset: MediaAsset = {
  id: '4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d',
  session_id: '8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f',
  kind: 'image',
  status: 'ready',
  display_name: 'Hero Coffee Pour',
  original_filename: 'hero-coffee.jpg',
  mime_type: 'image/jpeg',
  size_bytes: 1_398_400,
  sha256: 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
  width: 2400,
  height: 1600,
  duration_ms: null,
  alt_text: 'Barista pouring latte art',
  tags: ['hero', 'coffee'],
  error_code: null,
  error_message: null,
  variants: [
    {
      name: 'thumb',
      mime_type: 'image/webp',
      size_bytes: 24_510,
      width: 480,
      height: 320,
      duration_ms: null,
      content_url:
        '/api/sessions/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/assets/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d/content?variant=thumb',
    },
    {
      name: 'web',
      mime_type: 'image/webp',
      size_bytes: 184_320,
      width: 2048,
      height: 1365,
      duration_ms: null,
      content_url:
        '/api/sessions/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/assets/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d/content?variant=web',
    },
  ],
  created_at: '2026-12-30T10:00:00Z',
  updated_at: '2026-12-30T10:00:03Z',
};

describe('Media asset client validation and helpers', () => {
  test('Should accept allowed image and MP4 files and reject SVG, unsupported MIME, empty and oversize files', () => {
    expect(
      validateMediaFileForUpload({
        name: 'hero.jpg',
        size: 1024,
        type: 'image/jpeg',
      }),
    ).toEqual({ ok: true, kind: 'image', mimeType: 'image/jpeg' });
    expect(
      validateMediaFileForUpload({
        name: 'clip.mp4',
        size: 2048,
        type: 'video/mp4',
      }),
    ).toEqual({ ok: true, kind: 'video', mimeType: 'video/mp4' });
    expect(
      validateMediaFileForUpload({
        name: 'inferred.webp',
        size: 512,
        type: '',
      }),
    ).toEqual({ ok: true, kind: 'image', mimeType: 'image/webp' });

    expect(
      validateMediaFileForUpload({
        name: 'logo.svg',
        size: 256,
        type: 'image/svg+xml',
      }),
    ).toMatchObject({ ok: false, code: 'unsupported_media_type' });
    expect(
      validateMediaFileForUpload({
        name: 'sneaky.svg',
        size: 256,
        type: 'image/png',
      }),
    ).toMatchObject({ ok: false, code: 'unsupported_media_type' });
    expect(
      validateMediaFileForUpload({
        name: 'movie.webm',
        size: 1024,
        type: 'video/webm',
      }),
    ).toMatchObject({ ok: false, code: 'unsupported_media_type' });
    expect(
      validateMediaFileForUpload({
        name: 'empty.png',
        size: 0,
        type: 'image/png',
      }),
    ).toMatchObject({ ok: false, code: 'invalid_request' });
    expect(
      validateMediaFileForUpload({
        name: 'huge.png',
        size: MEDIA_MAX_IMAGE_BYTES + 1,
        type: 'image/png',
      }),
    ).toMatchObject({ ok: false, code: 'payload_too_large' });
    expect(
      validateMediaFileForUpload({
        name: 'huge.mp4',
        size: MEDIA_MAX_VIDEO_BYTES + 1,
        type: 'video/mp4',
      }),
    ).toMatchObject({ ok: false, code: 'payload_too_large' });
  });

  test('Should format bytes, durations, dimensions and chat references cleanly', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(512)).toBe('512 B');
    expect(formatBytes(24_576)).toBe('24.0 KiB');
    expect(formatBytes(314_572_800)).toBe('300 MiB');
    expect(formatBytes(1_572_864)).toBe('1.5 MiB');

    expect(formatDurationMs(null)).toBeNull();
    expect(formatDurationMs(0)).toBeNull();
    expect(formatDurationMs(5200)).toBe('00:05');
    expect(formatDurationMs(95_000)).toBe('01:35');
    expect(formatDurationMs(300_000)).toBe('05:00');

    expect(formatDimensions(2400, 1600)).toBe('2400×1600');
    expect(formatDimensions(null, 1600)).toBeNull();

    const ref = buildAssetChatReference(sampleAsset);
    expect(ref).toBe(
      `Use uploaded image "Hero Coffee Pour" (asset_id: ${sampleAsset.id})`,
    );
    expect(appendReferenceToDraft('', ref)).toBe(ref);
    expect(appendReferenceToDraft('Build a cafe hero.', ref)).toBe(
      `Build a cafe hero.\n${ref}`,
    );
  });

  test('Should resolve only safe contract content URLs for thumbnails, previews and posters', () => {
    expect(buildMediaAssetContentUrl('s/1', 'a/2', 'thumb', '/api')).toBe(
      '/api/sessions/s%2F1/assets/a%2F2/content?variant=thumb',
    );
    expect(getAssetThumbnailUrl(sampleAsset, '/api')).toBe(
      sampleAsset.variants[0]?.content_url,
    );
    expect(getAssetPreviewUrl(sampleAsset, '/api')).toBe(
      sampleAsset.variants[1]?.content_url,
    );
    expect(getVideoPosterUrl(sampleAsset, '/api')).toBeNull();
    expect(
      resolveMediaVariantUrl(
        {
          name: 'web',
          mime_type: 'image/webp',
          size_bytes: 10,
          width: 10,
          height: 10,
          duration_ms: null,
          content_url: 'https://evil.example.com/x.png',
        },
        '/api',
      ),
    ).toBeNull();
  });

  test('Should validate and normalize inline metadata edits per contract rules', () => {
    expect(
      validateAssetMetadataEdit({
        displayName: '  Main Hero  ',
        altText: '  Steamed milk  ',
        tagsText: ' Hero , hero,  coffee   shop , ',
      }),
    ).toEqual({
      ok: true,
      value: {
        display_name: 'Main Hero',
        alt_text: 'Steamed milk',
        tags: ['Hero', 'coffee shop'],
      },
    });

    expect(
      validateAssetMetadataEdit({
        displayName: '   ',
        altText: '',
        tagsText: '',
      }),
    ).toMatchObject({ ok: false });

    expect(
      validateAssetMetadataEdit({
        displayName: 'Bad\u0007Name',
        altText: '',
        tagsText: '',
      }),
    ).toMatchObject({ ok: false });

    expect(
      validateAssetMetadataEdit({
        displayName: 'Valid',
        altText: '',
        tagsText: Array.from({ length: 17 }, (_, i) => `tag${i}`).join(','),
      }),
    ).toMatchObject({ ok: false });
  });

  test('Should parse contract payloads and compute session quota accurately', () => {
    expect(parseMediaAsset(sampleAsset)).toEqual(sampleAsset);
    expect(parseMediaAsset({ ...sampleAsset, kind: 'audio' })).toBeNull();
    expect(
      parseMediaAssetListResponse({
        assets: [sampleAsset],
        quota: {
          used_bytes: 1_398_400,
          limit_bytes: 314_572_800,
          asset_count: 1,
          max_assets: 100,
        },
      }),
    ).not.toBeNull();
    expect(
      parseMediaUploadInit({
        upload_id: 'u1',
        asset_id: 'a1',
        part_size_bytes: 4_194_304,
        max_parts: 2,
        expires_at: '2026-12-30T11:00:00Z',
      }),
    ).not.toBeNull();
    expect(
      parseMediaUploadPartResult({
        part_no: 1,
        size_bytes: 1024,
        sha256: sampleAsset.sha256,
      }),
    ).not.toBeNull();
    expect(
      parseMediaDeleteResult({
        deleted: true,
        asset_id: sampleAsset.id,
        still_used_by_published: true,
      }),
    ).toEqual({
      deleted: true,
      asset_id: sampleAsset.id,
      still_used_by_published: true,
    });

    const quota = computeQuotaFromAssets([
      sampleAsset,
      { ...sampleAsset, id: 'failed-1', status: 'failed', size_bytes: 0 },
    ]);
    expect(quota).toEqual({
      used_bytes: 1_398_400,
      limit_bytes: 314_572_800,
      asset_count: 2,
      max_assets: 100,
    });
  });

  test('Should serialize and parse Composer asset references cleanly with round-trip parity, special chars, deduplication, and ReDoS safety', () => {
    const videoAsset: MediaAsset = {
      ...sampleAsset,
      id: '9b8c7d6e-5f4a-4b3c-8d2e-1f0a9b8c7d6e',
      kind: 'video',
      display_name: 'Chef "Special" (2026) <script>alert(1)</script>',
      original_filename: 'promo.mp4',
      mime_type: 'video/mp4',
    };

    // Chips-only serialization & round-trip (deduplicates repeated asset)
    const chipsOnly = serializeComposerMessage('   ', [
      sampleAsset,
      videoAsset,
      sampleAsset,
    ]);
    expect(chipsOnly).toBe(
      `Use uploaded image "Hero Coffee Pour" (asset_id: ${sampleAsset.id})\nUse uploaded video "Chef "Special" (2026) <script>alert(1)</script>" (asset_id: ${videoAsset.id})`,
    );
    expect(parseAssetChatMessage(chipsOnly)).toEqual({
      references: [
        {
          kind: 'image',
          filename: 'Hero Coffee Pour',
          assetId: sampleAsset.id,
        },
        {
          kind: 'video',
          filename: 'Chef "Special" (2026) <script>alert(1)</script>',
          assetId: videoAsset.id,
        },
      ],
      text: '',
    });

    // Chips + multiline prompt text serialization & round-trip
    const withText = serializeComposerMessage(
      '  Update the hero banner.\n\nKeep warm tones.  ',
      [sampleAsset],
    );
    expect(withText).toBe(
      `Update the hero banner.\n\nKeep warm tones.\nUse uploaded image "Hero Coffee Pour" (asset_id: ${sampleAsset.id})`,
    );
    expect(parseAssetChatMessage(withText)).toEqual({
      references: [
        {
          kind: 'image',
          filename: 'Hero Coffee Pour',
          assetId: sampleAsset.id,
        },
      ],
      text: 'Update the hero banner.\n\nKeep warm tones.',
    });

    // Inline reference inside prose + unclosed prefix before a real reference
    const inline = `Please put Use uploaded image "Hero Coffee Pour" (asset_id: ${sampleAsset.id}) in the header.`;
    expect(parseAssetChatMessage(inline)).toEqual({
      references: [
        {
          kind: 'image',
          filename: 'Hero Coffee Pour',
          assetId: sampleAsset.id,
        },
      ],
      text: 'Please put in the header.',
    });

    const nestedPrefix = `Note Use uploaded image "broken and Use uploaded image "Hero Coffee Pour" (asset_id: ${sampleAsset.id})`;
    expect(parseAssetChatMessage(nestedPrefix)).toEqual({
      references: [
        {
          kind: 'image',
          filename: 'Hero Coffee Pour',
          assetId: sampleAsset.id,
        },
      ],
      text: 'Note Use uploaded image "broken and',
    });

    // Plain text message with no asset references stays verbatim untouched
    const untouched = '  Keep spacing\n\n  and **markdown** verbatim.  ';
    expect(parseAssetChatMessage(untouched)).toEqual({
      references: [],
      text: untouched,
    });

    // ReDoS safety: pathological repeated prefixes/quotes must finish in linear time
    const malicious = `${'Use uploaded image "'.repeat(2000)}${'"'.repeat(50_000)} (asset_id: `;
    const start = performance.now();
    const parsedMalicious = parseAssetChatMessage(malicious);
    expect(performance.now() - start).toBeLessThan(200);
    expect(parsedMalicious).toEqual({ references: [], text: malicious });
  });
});
