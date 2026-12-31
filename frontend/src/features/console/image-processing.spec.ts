import {
  buildProcessedFilename,
  clampToCanvasMemoryLimit,
  classifyMediaFileForIntake,
  computeTargetDimensions,
  estimateProcessedImageBytes,
  getRotatedDimensions,
  IMAGE_CLIENT_PRELOAD_MAX_BYTES,
  IMAGE_UPLOAD_MAX_BYTES,
  IOS_SAFE_CANVAS_MAX_EDGE,
  IOS_SAFE_CANVAS_MAX_PIXELS,
  isAnimatedGifBytes,
  isAnimatedWebpBytes,
  processStaticImage,
  rotateClockwise,
  rotateCounterClockwise,
} from './image-processing';
import { MEDIA_MAX_VIDEO_BYTES } from './media-assets';

function buildGifBytes(
  frameCount: number,
  version: '87a' | '89a' = '89a',
): Uint8Array {
  const chunks: number[] = [
    // Header "GIF89a" or "GIF87a"
    0x47,
    0x49,
    0x46,
    0x38,
    version === '87a' ? 0x37 : 0x39,
    0x61,
    // Logical Screen Descriptor: 1x1, GCT flag = 1 (2 entries -> 6 bytes)
    0x01,
    0x00,
    0x01,
    0x00,
    0x80,
    0x00,
    0x00,
    // Global Color Table (2 RGB entries)
    0x00,
    0x00,
    0x00,
    0xff,
    0xff,
    0xff,
  ];

  for (let frame = 0; frame < frameCount; frame += 1) {
    if (version === '89a') {
      // Graphic Control Extension (0x21 0xF9, 4-byte sub-block, terminator 0x00)
      chunks.push(0x21, 0xf9, 0x04, 0x00, 0x0a, 0x00, 0x00, 0x00);
    }
    // Image Descriptor (0x2C, 9 bytes, no LCT)
    chunks.push(0x2c, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00, 0x01, 0x00, 0x00);
    // LZW minimum code size + 1 data sub-block (2 bytes) + block terminator
    chunks.push(0x02, 0x02, 0x4c, 0x01, 0x00);
  }
  // Trailer
  chunks.push(0x3b);
  return new Uint8Array(chunks);
}

function buildWebpBytes(options: {
  vp8xAnimFlag?: boolean;
  includeAnimChunk?: boolean;
  includeIccpPrefix?: boolean;
}): Uint8Array {
  const bodyChunks: number[] = [];

  const pushChunk = (fourCC: string, payload: number[]) => {
    for (let index = 0; index < 4; index += 1) {
      bodyChunks.push(fourCC.charCodeAt(index));
    }
    const len = payload.length;
    bodyChunks.push(
      len & 0xff,
      (len >>> 8) & 0xff,
      (len >>> 16) & 0xff,
      (len >>> 24) & 0xff,
    );
    bodyChunks.push(...payload);
    if (len % 2 === 1) bodyChunks.push(0x00);
  };

  if (options.vp8xAnimFlag !== undefined) {
    const flags = options.vp8xAnimFlag ? 0x02 : 0x00;
    pushChunk('VP8X', [flags, 0, 0, 0, 0, 0, 0, 0, 0, 0]);
  }
  if (options.includeIccpPrefix) {
    pushChunk('ICCP', [1, 2, 3, 4, 5, 6]);
  }
  if (options.includeAnimChunk) {
    pushChunk('ANIM', [0, 0, 0, 0, 0, 0]);
  } else {
    pushChunk('VP8 ', [0, 0, 0, 0]);
  }

  const riffSize = 4 + bodyChunks.length;
  return new Uint8Array([
    0x52,
    0x49,
    0x46,
    0x46, // RIFF
    riffSize & 0xff,
    (riffSize >>> 8) & 0xff,
    (riffSize >>> 16) & 0xff,
    (riffSize >>> 24) & 0xff,
    0x57,
    0x45,
    0x42,
    0x50, // WEBP
    ...bodyChunks,
  ]);
}

function makeSizedFile(
  name: string,
  size: number,
  type: string,
  bytes?: Uint8Array,
): File {
  const payload = bytes ?? new Uint8Array(Math.min(size, 32)).fill(0x41);
  const file = new File([payload.slice().buffer], name, { type });
  if (size !== payload.byteLength) {
    Object.defineProperty(file, 'size', { value: size });
  }
  return file;
}

describe('Client-side image processing and animation detection', () => {
  test('Should detect multi-frame GIF87a/GIF89a and ignore single-frame or corrupt GIFs', () => {
    expect(isAnimatedGifBytes(buildGifBytes(2, '89a'))).toBe(true);
    expect(isAnimatedGifBytes(buildGifBytes(3, '87a'))).toBe(true);
    expect(isAnimatedGifBytes(buildGifBytes(1, '89a'))).toBe(false);
    expect(isAnimatedGifBytes(buildGifBytes(1, '87a'))).toBe(false);
    expect(isAnimatedGifBytes(new Uint8Array([0x89, 0x50, 0x4e, 0x47]))).toBe(
      false,
    );
    expect(isAnimatedGifBytes(new Uint8Array(0))).toBe(false);
    // Truncated GIF must exit cleanly without throwing
    expect(isAnimatedGifBytes(buildGifBytes(2, '89a').slice(0, 18))).toBe(
      false,
    );
  });

  test('Should detect animated WebP via VP8X animation bit or ANIM chunk and ignore static WebP', () => {
    expect(isAnimatedWebpBytes(buildWebpBytes({ vp8xAnimFlag: true }))).toBe(
      true,
    );
    expect(
      isAnimatedWebpBytes(
        buildWebpBytes({
          vp8xAnimFlag: false,
          includeIccpPrefix: true,
          includeAnimChunk: true,
        }),
      ),
    ).toBe(true);
    expect(isAnimatedWebpBytes(buildWebpBytes({ vp8xAnimFlag: false }))).toBe(
      false,
    );
    expect(isAnimatedWebpBytes(buildWebpBytes({}))).toBe(false);
    expect(isAnimatedWebpBytes(new Uint8Array([1, 2, 3, 4]))).toBe(false);
  });

  test('Should classify static (<=40 MiB), animated (<=15 MiB), MP4 (<=100 MiB) and reject SVG/oversize files', async () => {
    // 25 MiB static JPEG allowed into editor (<= 40 MiB pre-selection)
    const bigStatic = makeSizedFile(
      'camera.jpg',
      25 * 1024 * 1024,
      'image/jpeg',
    );
    expect(await classifyMediaFileForIntake(bigStatic)).toEqual({
      action: 'editor',
      kind: 'image',
      mimeType: 'image/jpeg',
    });

    // > 40 MiB static JPEG rejected immediately
    const tooBigStatic = makeSizedFile(
      'raw-giant.png',
      IMAGE_CLIENT_PRELOAD_MAX_BYTES + 1,
      'image/png',
    );
    expect(await classifyMediaFileForIntake(tooBigStatic)).toMatchObject({
      action: 'reject',
      code: 'payload_too_large',
    });

    // Animated GIF <= 15 MiB passes through directly
    const animGifBytes = buildGifBytes(2, '89a');
    const animGif = makeSizedFile(
      'spinner.gif',
      animGifBytes.byteLength,
      'image/gif',
      animGifBytes,
    );
    expect(await classifyMediaFileForIntake(animGif)).toEqual({
      action: 'passthrough',
      kind: 'image',
      mimeType: 'image/gif',
      reason: 'animated',
    });

    // Animated GIF > 15 MiB rejected immediately
    const hugeAnimGif = makeSizedFile(
      'huge-anim.gif',
      IMAGE_UPLOAD_MAX_BYTES + 1,
      'image/gif',
      animGifBytes,
    );
    expect(await classifyMediaFileForIntake(hugeAnimGif)).toMatchObject({
      action: 'reject',
      code: 'payload_too_large',
    });

    // Single-frame GIF goes to editor
    const staticGifBytes = buildGifBytes(1, '89a');
    const staticGif = makeSizedFile(
      'badge.gif',
      staticGifBytes.byteLength,
      'image/gif',
      staticGifBytes,
    );
    expect(await classifyMediaFileForIntake(staticGif)).toEqual({
      action: 'editor',
      kind: 'image',
      mimeType: 'image/gif',
    });

    // Animated WebP <= 15 MiB passes through directly
    const animWebpBytes = buildWebpBytes({
      vp8xAnimFlag: true,
      includeAnimChunk: true,
    });
    const animWebp = makeSizedFile(
      'loop.webp',
      animWebpBytes.byteLength,
      'image/webp',
      animWebpBytes,
    );
    expect(await classifyMediaFileForIntake(animWebp)).toEqual({
      action: 'passthrough',
      kind: 'image',
      mimeType: 'image/webp',
      reason: 'animated',
    });

    // Animated WebP > 15 MiB rejected
    const hugeAnimWebp = makeSizedFile(
      'huge-loop.webp',
      IMAGE_UPLOAD_MAX_BYTES + 1,
      'image/webp',
      animWebpBytes,
    );
    expect(await classifyMediaFileForIntake(hugeAnimWebp)).toMatchObject({
      action: 'reject',
      code: 'payload_too_large',
    });

    // MP4 <= 100 MiB passes through; > 100 MiB rejected
    const okMp4 = makeSizedFile('clip.mp4', 1024, 'video/mp4');
    expect(await classifyMediaFileForIntake(okMp4)).toEqual({
      action: 'passthrough',
      kind: 'video',
      mimeType: 'video/mp4',
      reason: 'video',
    });
    const hugeMp4 = makeSizedFile(
      'huge.mp4',
      MEDIA_MAX_VIDEO_BYTES + 1,
      'video/mp4',
    );
    expect(await classifyMediaFileForIntake(hugeMp4)).toMatchObject({
      action: 'reject',
      code: 'payload_too_large',
    });

    // SVG and empty rejected immediately
    const svgFile = makeSizedFile('logo.svg', 120, 'image/svg+xml');
    expect(await classifyMediaFileForIntake(svgFile)).toMatchObject({
      action: 'reject',
      code: 'unsupported_media_type',
    });
    const emptyFile = makeSizedFile('empty.png', 0, 'image/png');
    expect(await classifyMediaFileForIntake(emptyFile)).toMatchObject({
      action: 'reject',
      code: 'invalid_request',
    });
  });

  test('Should enforce never-upscale, aspect crop, 90-degree rotation, and iOS 16.7 MP memory guard math', () => {
    // Rotation helpers
    expect(rotateClockwise(0)).toBe(90);
    expect(rotateClockwise(270)).toBe(0);
    expect(rotateCounterClockwise(0)).toBe(270);
    expect(rotateCounterClockwise(90)).toBe(0);
    expect(getRotatedDimensions(4000, 3000, 90)).toEqual({
      width: 3000,
      height: 4000,
    });
    expect(getRotatedDimensions(4000, 3000, 180)).toEqual({
      width: 4000,
      height: 3000,
    });

    // Large landscape downscaled proportionally to 2560px
    expect(
      computeTargetDimensions({
        sourceWidth: 4000,
        sourceHeight: 3000,
        rotation: 0,
        crop: null,
        maxEdge: 2560,
      }),
    ).toMatchObject({
      outputWidth: 2560,
      outputHeight: 1920,
      wasCropped: false,
      wasDownscaled: true,
      originalSizeKept: false,
    });

    // Smaller image strictly never upscaled
    expect(
      computeTargetDimensions({
        sourceWidth: 1200,
        sourceHeight: 800,
        rotation: 0,
        crop: null,
        maxEdge: 2560,
      }),
    ).toMatchObject({
      outputWidth: 1200,
      outputHeight: 800,
      wasCropped: false,
      wasDownscaled: false,
      originalSizeKept: true,
    });

    // Rotation + crop + downscale
    expect(
      computeTargetDimensions({
        sourceWidth: 4000,
        sourceHeight: 2000,
        rotation: 90,
        crop: { x: 0, y: 25, width: 100, height: 50 },
        maxEdge: 1024,
      }),
    ).toMatchObject({
      rotatedWidth: 2000,
      rotatedHeight: 4000,
      cropRect: { x: 0, y: 1000, width: 2000, height: 2000 },
      outputWidth: 1024,
      outputHeight: 1024,
      wasCropped: true,
      wasDownscaled: true,
      originalSizeKept: false,
    });

    // Crop smaller than maxEdge keeps exact cropped pixels (never upscaled)
    expect(
      computeTargetDimensions({
        sourceWidth: 4000,
        sourceHeight: 2000,
        rotation: 0,
        crop: { x: 25, y: 25, width: 50, height: 50 },
        maxEdge: 2560,
      }),
    ).toMatchObject({
      cropRect: { x: 1000, y: 500, width: 2000, height: 1000 },
      outputWidth: 2000,
      outputHeight: 1000,
      wasCropped: true,
      wasDownscaled: false,
      originalSizeKept: true,
    });

    // iOS 16.7 MP memory guard clamps 6000x6000
    const clamped = clampToCanvasMemoryLimit(6000, 6000);
    expect(clamped.clamped).toBe(true);
    expect(clamped.width * clamped.height).toBeLessThanOrEqual(
      IOS_SAFE_CANVAS_MAX_PIXELS,
    );
    expect(Math.max(clamped.width, clamped.height)).toBeLessThanOrEqual(
      IOS_SAFE_CANVAS_MAX_EDGE,
    );

    // Filenames & size estimate
    expect(buildProcessedFilename('Hero Photo.JPG', 'image/webp')).toBe(
      'Hero Photo.webp',
    );
    expect(buildProcessedFilename('noext', 'image/png')).toBe('noext.png');
    expect(
      estimateProcessedImageBytes({
        originalBytes: 4_000_000,
        originalWidth: 4000,
        originalHeight: 3000,
        outputWidth: 2560,
        outputHeight: 1920,
        sourceMime: 'image/png',
      }),
    ).toBeGreaterThan(0);
  });

  test('Should export normalized WebP, fall back to PNG/JPEG when WebP unsupported, and enforce 15 MiB post-resize & Canvas failure rules', async () => {
    const closeSpy = vi.fn();
    const createMockCanvas = () => {
      const ctx = {
        save: vi.fn(),
        restore: vi.fn(),
        scale: vi.fn(),
        translate: vi.fn(),
        rotate: vi.fn(),
        drawImage: vi.fn(),
        imageSmoothingEnabled: true,
        imageSmoothingQuality: 'high',
      };
      return {
        width: 0,
        height: 0,
        getContext: () => ctx,
      } as unknown as HTMLCanvasElement;
    };

    // 1. Happy path: exports WebP and closes bitmap + zeros canvas
    const mockCanvas = createMockCanvas();
    const rawPhoto = makeSizedFile(
      'hero-coffee.jpg',
      22 * 1024 * 1024,
      'image/jpeg',
    );
    const webpResult = await processStaticImage(
      rawPhoto,
      { rotation: 0, crop: null, maxEdge: 2560 },
      {
        decode: async () => ({
          source: {} as CanvasImageSource,
          width: 4000,
          height: 3000,
          close: closeSpy,
        }),
        createCanvas: () => mockCanvas,
        exportBlob: async (_canvas, mimeType) =>
          mimeType === 'image/webp'
            ? new Blob([new Uint8Array(2048)], { type: 'image/webp' })
            : null,
      },
    );
    expect(webpResult.ok).toBe(true);
    if (webpResult.ok) {
      expect(webpResult.mimeType).toBe('image/webp');
      expect(webpResult.file.name).toBe('hero-coffee.webp');
      expect(webpResult.file.type).toBe('image/webp');
      expect(webpResult.width).toBe(2560);
      expect(webpResult.height).toBe(1920);
      expect(webpResult.usedFallback).toBe(false);
    }
    expect(closeSpy).toHaveBeenCalledTimes(1);
    expect(mockCanvas.width).toBe(0);
    expect(mockCanvas.height).toBe(0);

    // 2. WebP unsupported + transparent PNG -> PNG fallback
    const transparentPng = makeSizedFile('logo-art.png', 1024, 'image/png');
    const pngFallback = await processStaticImage(
      transparentPng,
      { rotation: 0, crop: null, maxEdge: 2560 },
      {
        decode: async () => ({
          source: {} as CanvasImageSource,
          width: 800,
          height: 600,
          close: () => {},
        }),
        createCanvas: createMockCanvas,
        detectTransparency: () => true,
        exportBlob: async (_canvas, mimeType) =>
          mimeType === 'image/png'
            ? new Blob([new Uint8Array(512)], { type: 'image/png' })
            : new Blob([new Uint8Array(512)], { type: 'image/png' }), // simulates Safari returning PNG for WebP request
      },
    );
    expect(pngFallback.ok).toBe(true);
    if (pngFallback.ok) {
      expect(pngFallback.mimeType).toBe('image/png');
      expect(pngFallback.file.name).toBe('logo-art.png');
    }

    // 3. WebP unsupported + opaque image -> JPEG fallback
    const jpegFallback = await processStaticImage(
      makeSizedFile('banner.png', 1024, 'image/png'),
      { rotation: 0, crop: null, maxEdge: 2560 },
      {
        decode: async () => ({
          source: {} as CanvasImageSource,
          width: 1200,
          height: 800,
          close: () => {},
        }),
        createCanvas: createMockCanvas,
        detectTransparency: () => false,
        exportBlob: async (_canvas, mimeType) =>
          mimeType === 'image/jpeg'
            ? new Blob([new Uint8Array(512)], { type: 'image/jpeg' })
            : null,
      },
    );
    expect(jpegFallback.ok).toBe(true);
    if (jpegFallback.ok) {
      expect(jpegFallback.mimeType).toBe('image/jpeg');
      expect(jpegFallback.file.name).toBe('banner.jpg');
    }

    // 4. Final exported blob > 15 MiB even after quality retries -> blocked
    const oversizedBlob = new Blob([new Uint8Array(16)], {
      type: 'image/webp',
    });
    Object.defineProperty(oversizedBlob, 'size', {
      value: IMAGE_UPLOAD_MAX_BYTES + 1024,
    });
    const tooLargeExport = await processStaticImage(
      rawPhoto,
      { rotation: 0, crop: null, maxEdge: 2560 },
      {
        decode: async () => ({
          source: {} as CanvasImageSource,
          width: 2560,
          height: 2560,
          close: () => {},
        }),
        createCanvas: createMockCanvas,
        exportBlob: async () => oversizedBlob,
      },
    );
    expect(tooLargeExport).toMatchObject({
      ok: false,
      code: 'payload_too_large',
    });

    // 5. Canvas decode failure on <= 15 MiB raw file -> clean raw fallback
    const smallRaw = makeSizedFile('small.jpg', 5 * 1024 * 1024, 'image/jpeg');
    const rawFallbackOk = await processStaticImage(
      smallRaw,
      { rotation: 0, crop: null, maxEdge: 2560 },
      {
        decode: async () => {
          throw new Error('decode failed');
        },
      },
    );
    expect(rawFallbackOk).toEqual({
      ok: true,
      file: smallRaw,
      width: null,
      height: null,
      mimeType: 'image/jpeg',
      usedFallback: true,
    });

    // 6. Canvas decode failure on > 15 MiB raw file -> blocked with clear error
    const bigRaw = makeSizedFile('giant.jpg', 25 * 1024 * 1024, 'image/jpeg');
    const rawFallbackBlocked = await processStaticImage(
      bigRaw,
      { rotation: 0, crop: null, maxEdge: 2560 },
      {
        decode: async () => {
          throw new Error('decode failed');
        },
      },
    );
    expect(rawFallbackBlocked).toMatchObject({
      ok: false,
      code: 'payload_too_large',
    });
  });
});
