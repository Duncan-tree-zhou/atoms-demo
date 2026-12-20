// Trusted helper for submitting website form data to the Aether platform
// storage API. Never write storage files directly and never call any backend
// endpoint other than this documented public submission endpoint.

export const SESSION_PATH_PATTERN =
  /^\/p\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\//

export const COLLECTION_SLUG_PATTERN = /^[a-z0-9][a-z0-9_-]{0,31}$/

export const META_SESSION_ID_SELECTOR = 'meta[name="atoms-session-id"]'

const SESSION_UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/

function createRequestError(message, status, code) {
  const error = new Error(message)
  error.status = status
  error.code = code
  return error
}

function readDevSessionId() {
  try {
    const env = import.meta.env
    if (env && typeof env.VITE_SESSION_ID === 'string') {
      return env.VITE_SESSION_ID.trim()
    }
  } catch {
    // import.meta.env is not available outside Vite/Node dev tooling.
  }
  return ''
}

function resolveDocument(explicitDocument) {
  if (explicitDocument !== undefined) return explicitDocument
  try {
    if (typeof document !== 'undefined' && document) return document
  } catch {
    // Ignore environments where `document` is not readable.
  }
  try {
    if (typeof window !== 'undefined' && window && window.document) {
      return window.document
    }
  } catch {
    // Ignore environments where `window.document` is not readable.
  }
  return null
}

/**
 * Read the published page's `<meta name="atoms-session-id" content="...">`
 * tag. Only DOM attributes are read (never `innerHTML`); malformed, empty or
 * injected values are ignored so resolution can fall through to the UUID
 * pathname and then the dev `VITE_SESSION_ID` fallback. When multiple meta
 * tags exist, the first tag with a valid UUID content wins.
 *
 * @param {Document | null | undefined} explicitDocument optional document override
 * @returns {string} lowercase session UUID or ''
 */
export function readMetaSessionId(explicitDocument) {
  const doc = resolveDocument(explicitDocument)
  if (!doc || typeof doc.querySelectorAll !== 'function') return ''
  let metas
  try {
    metas = doc.querySelectorAll(META_SESSION_ID_SELECTOR)
  } catch {
    return ''
  }
  if (!metas) return ''
  for (const meta of metas) {
    if (!meta || typeof meta.getAttribute !== 'function') continue
    let raw
    try {
      raw = meta.getAttribute('content')
    } catch {
      continue
    }
    if (typeof raw !== 'string') continue
    const candidate = raw.trim().toLowerCase()
    if (SESSION_UUID_PATTERN.test(candidate)) return candidate
  }
  return ''
}

/**
 * Determine the Aether session UUID. Resolution order (contract):
 * (1) the published page's `<meta name="atoms-session-id">` tag (works under
 *     custom `/p/<route-name>/` aliases), (2) an exact anchored UUID pathname
 *     under `/p/<uuid>/`, (3) the `VITE_SESSION_ID` development fallback.
 *
 * @param {string} pathname current window.location.pathname
 * @param {string} devSessionId optional VITE_SESSION_ID fallback
 * @param {string} metaSessionId optional meta tag content (read from DOM by default)
 * @returns {string} lowercase session UUID
 */
export function resolveSessionId(
  pathname,
  devSessionId = readDevSessionId(),
  metaSessionId = readMetaSessionId(),
) {
  const metaCandidate =
    typeof metaSessionId === 'string'
      ? metaSessionId.trim().toLowerCase()
      : ''
  if (metaCandidate && SESSION_UUID_PATTERN.test(metaCandidate)) {
    return metaCandidate
  }
  const match = SESSION_PATH_PATTERN.exec(
    typeof pathname === 'string' ? pathname : '',
  )
  if (match) {
    return match[1]
  }
  const fallback = typeof devSessionId === 'string' ? devSessionId.trim() : ''
  if (fallback && SESSION_UUID_PATTERN.test(fallback)) {
    return fallback
  }
  throw createRequestError(
    'Could not determine the Aether session id. Open the site at /p/<session-id>/ or set VITE_SESSION_ID in development.',
    0,
    'session_id_unavailable',
  )
}

/**
 * Build the root-relative public submission URL for a session/collection.
 *
 * @param {string} sessionId session UUID
 * @param {string} collection collection slug
 * @returns {string} root-relative URL
 */
export function buildDataUrl(sessionId, collection) {
  if (typeof sessionId !== 'string' || !SESSION_UUID_PATTERN.test(sessionId)) {
    throw createRequestError(
      'Could not determine the Aether session id.',
      0,
      'session_id_unavailable',
    )
  }
  if (
    typeof collection !== 'string' ||
    !COLLECTION_SLUG_PATTERN.test(collection)
  ) {
    throw createRequestError(
      'Collection must be a lowercase slug (a-z, 0-9, _ or -).',
      400,
      'invalid_request',
    )
  }
  return `/api/public/sessions/${sessionId}/data/${collection}`
}

/**
 * Submit one form data object to the platform session storage API.
 *
 * Sends a single root-relative JSON POST (no retries) and returns the parsed
 * 201 envelope `{ok, id, collection, submitted_at}`. Non-201 responses, network
 * failures, and malformed responses throw an Error with status/code/message.
 *
 * @param {string} collection collection slug (for example "submissions")
 * @param {Record<string, unknown>} data JSON object payload
 * @returns {Promise<{ok: boolean, id: string, collection: string, submitted_at: string}>}
 */
export async function submitFormData(collection, data) {
  if (
    typeof collection !== 'string' ||
    !COLLECTION_SLUG_PATTERN.test(collection)
  ) {
    throw createRequestError(
      'Collection must be a lowercase slug (a-z, 0-9, _ or -).',
      400,
      'invalid_request',
    )
  }
  if (typeof data !== 'object' || data === null || Array.isArray(data)) {
    throw createRequestError(
      'Form data must be a JSON object.',
      400,
      'invalid_request',
    )
  }
  let body
  try {
    body = JSON.stringify(data)
  } catch {
    throw createRequestError(
      'Form data could not be serialized.',
      400,
      'invalid_request',
    )
  }
  const pathname =
    typeof window !== 'undefined' && window && window.location
      ? window.location.pathname
      : ''
  const sessionId = resolveSessionId(pathname, readDevSessionId())
  const url = buildDataUrl(sessionId, collection)
  let response
  try {
    response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body,
    })
  } catch {
    throw createRequestError(
      'Network error. Please check your connection and try again.',
      0,
      'network_error',
    )
  }
  let payload = null
  let parseFailed = false
  try {
    payload = await response.json()
  } catch {
    parseFailed = true
  }
  if (response.status === 201) {
    if (
      parseFailed ||
      !payload ||
      typeof payload !== 'object' ||
      Array.isArray(payload) ||
      payload.ok !== true ||
      typeof payload.id !== 'string' ||
      typeof payload.collection !== 'string' ||
      typeof payload.submitted_at !== 'string'
    ) {
      throw createRequestError(
        'Unexpected response from the server.',
        201,
        'invalid_response',
      )
    }
    return payload
  }
  if (!parseFailed) {
    const envelope =
      payload && typeof payload === 'object' && !Array.isArray(payload)
        ? payload.error
        : null
    if (
      envelope &&
      typeof envelope === 'object' &&
      !Array.isArray(envelope) &&
      typeof envelope.code === 'string' &&
      envelope.code &&
      typeof envelope.message === 'string' &&
      envelope.message
    ) {
      throw createRequestError(
        envelope.message,
        response.status,
        envelope.code,
      )
    }
  }
  throw createRequestError(
    'The request could not be completed.',
    response.status,
    'request_failed',
  )
}
