// Platform-managed helper for resolving custom session image and MP4 assets
// from ./aetherAssets.json. Always reference media by logical assetId via
// these exports; never hardcode /api/sessions/.../content, CDN hosts, or
// bucket names in site components.

import manifest from './aetherAssets.json' with { type: 'json' }

function getAssetsMap() {
  if (
    manifest &&
    typeof manifest === 'object' &&
    manifest.assets &&
    typeof manifest.assets === 'object' &&
    !Array.isArray(manifest.assets)
  ) {
    return manifest.assets
  }
  return {}
}

function isValidUrlString(value) {
  return typeof value === 'string' && value.length > 0
}

/**
 * Return the manifest entry for a logical assetId, or null when missing.
 *
 * @param {string} assetId
 * @returns {{id: string, kind: string, displayName: string, altText: string | null, tags: string[], width: number | null, height: number | null, durationMs: number | null, variants: Record<string, string>} | null}
 */
export function getAsset(assetId) {
  if (typeof assetId !== 'string' || !assetId) return null
  const assets = getAssetsMap()
  if (!Object.prototype.hasOwnProperty.call(assets, assetId)) return null
  const entry = assets[assetId]
  if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return null
  return entry
}

/**
 * Resolve a logical assetId to its URL for the requested variant.
 * Defaults to "web" (with "source" fallback) for images and "source" for videos.
 * Never throws during render; returns "" when missing.
 *
 * @param {string} assetId
 * @param {string} [variant]
 * @returns {string}
 */
export function getAssetUrl(assetId, variant) {
  const entry = getAsset(assetId)
  if (!entry || !entry.variants || typeof entry.variants !== 'object') {
    return ''
  }
  const variants = entry.variants
  if (typeof variant === 'string' && variant) {
    return isValidUrlString(variants[variant]) ? variants[variant] : ''
  }
  if (entry.kind === 'video') {
    return isValidUrlString(variants.source) ? variants.source : ''
  }
  if (isValidUrlString(variants.web)) return variants.web
  if (isValidUrlString(variants.source)) return variants.source
  return ''
}

/**
 * Return the poster image URL ("poster" with "thumb" fallback) for a video asset,
 * or "" when unavailable.
 *
 * @param {string} assetId
 * @returns {string}
 */
export function getVideoPosterUrl(assetId) {
  const entry = getAsset(assetId)
  if (!entry || !entry.variants || typeof entry.variants !== 'object') {
    return ''
  }
  const variants = entry.variants
  if (isValidUrlString(variants.poster)) return variants.poster
  if (isValidUrlString(variants.thumb)) return variants.thumb
  return ''
}

/**
 * List manifest assets optionally filtered by {kind?: "image" | "video", tag?: string}.
 * Tag matching is trimmed and case-insensitive.
 *
 * @param {{kind?: string, tag?: string}} [filter]
 * @returns {Array<object>}
 */
export function listAssets(filter) {
  const assets = getAssetsMap()
  const entries = Object.values(assets).filter(
    (item) => item && typeof item === 'object' && !Array.isArray(item),
  )
  if (!filter || typeof filter !== 'object') {
    return entries
  }
  const wantedKind =
    typeof filter.kind === 'string' && filter.kind.trim()
      ? filter.kind.trim().toLowerCase()
      : null
  const wantedTag =
    typeof filter.tag === 'string' && filter.tag.trim()
      ? filter.tag.trim().replace(/\s+/gu, ' ').toLowerCase()
      : null

  return entries.filter((entry) => {
    if (wantedKind && entry.kind !== wantedKind) return false
    if (wantedTag) {
      const tags = Array.isArray(entry.tags) ? entry.tags : []
      const hasMatch = tags.some(
        (tag) =>
          typeof tag === 'string' &&
          tag.trim().replace(/\s+/gu, ' ').toLowerCase() === wantedTag,
      )
      if (!hasMatch) return false
    }
    return true
  })
}
