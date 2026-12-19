import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { registerHooks } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

// Inject Vite's `import.meta.env` per test module URL so the dev fallback can
// be tested under plain Node without a Vite runtime.
registerHooks({
  load(url, context, nextLoad) {
    if (url.includes('/src/lib/atomsData.js') && url.includes('?')) {
      const parsed = new URL(url)
      const envValue = parsed.searchParams.get('viteSessionId')
      const source = readFileSync(fileURLToPath(parsed), 'utf8').replaceAll(
        'import.meta.env',
        `({ VITE_SESSION_ID: ${JSON.stringify(envValue)} })`,
      )
      return { format: 'module', source, shortCircuit: true }
    }
    return nextLoad(url, context)
  },
})

const MODULE_URL = new URL('../src/lib/atomsData.js', import.meta.url).href
const SESSION_ID = '8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f'

async function loadHelper({ viteSessionId = null } = {}) {
  const url =
    viteSessionId === null
      ? MODULE_URL
      : `${MODULE_URL}?viteSessionId=${encodeURIComponent(viteSessionId)}`
  return import(url)
}

function jsonResponse(status, payload) {
  return {
    status,
    async json() {
      return payload
    },
  }
}

function setPathname(pathname) {
  globalThis.window = { location: { pathname } }
}

function installFetch(t, impl) {
  const original = globalThis.fetch
  const calls = []
  globalThis.fetch = async (...args) => {
    calls.push(args)
    return impl(...args)
  }
  t.after(() => {
    globalThis.fetch = original
    delete globalThis.window
  })
  return calls
}

test('submits to root-relative session URL from /p/<uuid>/ pathname', async (t) => {
  const { submitFormData } = await loadHelper()
  setPathname(`/p/${SESSION_ID}/`)
  const calls = installFetch(t, () =>
    Promise.resolve(
      jsonResponse(201, {
        ok: true,
        id: 'record-id',
        collection: 'submissions',
        submitted_at: '2026-12-19T08:00:00.000000Z',
      }),
    ),
  )

  const result = await submitFormData('submissions', {
    name: 'Ada',
    email: 'ada@example.com',
  })

  assert.deepEqual(result, {
    ok: true,
    id: 'record-id',
    collection: 'submissions',
    submitted_at: '2026-12-19T08:00:00.000000Z',
  })
  assert.equal(calls.length, 1)
  const [url, options] = calls[0]
  assert.equal(url, `/api/public/sessions/${SESSION_ID}/data/submissions`)
  assert.ok(url.startsWith('/api/'))
  assert.equal(options.method, 'POST')
  assert.deepEqual(options.headers, { 'Content-Type': 'application/json' })
  assert.deepEqual(JSON.parse(options.body), {
    name: 'Ada',
    email: 'ada@example.com',
  })
})

test('matches nested paths under /p/<uuid>/ but rejects non-exact paths', async (t) => {
  const { resolveSessionId, submitFormData } = await loadHelper()
  assert.equal(
    resolveSessionId(`/p/${SESSION_ID}/thank-you`, ''),
    SESSION_ID,
  )
  setPathname(`/p/${SESSION_ID}/thank-you`)
  const calls = installFetch(t, () =>
    Promise.resolve(
      jsonResponse(201, {
        ok: true,
        id: '1',
        collection: 'submissions',
        submitted_at: '2026-12-19T08:00:00Z',
      }),
    ),
  )
  await submitFormData('submissions', { ok: true })
  assert.equal(
    calls[0][0],
    `/api/public/sessions/${SESSION_ID}/data/submissions`,
  )

  for (const bad of [
    `/p/${SESSION_ID}`,
    `/p/${SESSION_ID.toUpperCase()}/`,
    `/p/not-a-uuid/`,
    `/somewhere/p/${SESSION_ID}/`,
  ]) {
    assert.throws(
      () => resolveSessionId(bad, ''),
      /Could not determine the Aether session id/,
    )
  }
  setPathname(`/p/${SESSION_ID}`)
  await assert.rejects(
    () => submitFormData('submissions', { ok: true }),
    (error) => error.code === 'session_id_unavailable',
  )
})

test('uses VITE_SESSION_ID dev fallback when the pathname is not /p/<uuid>/', async (t) => {
  const { submitFormData } = await loadHelper({ viteSessionId: SESSION_ID })
  setPathname('/')
  const calls = installFetch(t, () =>
    Promise.resolve(
      jsonResponse(201, {
        ok: true,
        id: '1',
        collection: 'submissions',
        submitted_at: '2026-12-19T08:00:00Z',
      }),
    ),
  )
  await submitFormData('submissions', { name: 'Dev' })
  assert.equal(
    calls[0][0],
    `/api/public/sessions/${SESSION_ID}/data/submissions`,
  )
})

test('throws a clear error when no session id is available', async (t) => {
  const { submitFormData } = await loadHelper()
  setPathname('/')
  const calls = installFetch(t, () => {
    throw new Error('fetch must not run')
  })
  await assert.rejects(
    () => submitFormData('submissions', { name: 'Nobody' }),
    (error) =>
      error instanceof Error &&
      error.code === 'session_id_unavailable' &&
      /Could not determine the Aether session id/.test(error.message),
  )
  assert.equal(calls.length, 0)
})

test('rejects invalid collection slugs and non-object data without fetching', async (t) => {
  const { submitFormData } = await loadHelper()
  setPathname(`/p/${SESSION_ID}/`)
  const calls = installFetch(t, () => {
    throw new Error('fetch must not run')
  })
  for (const slug of ['', 'Submissions', '../etc', 'a'.repeat(33), '-bad', 'bad slug']) {
    await assert.rejects(
      () => submitFormData(slug, { ok: true }),
      (error) => error.code === 'invalid_request' && error.status === 400,
    )
  }
  for (const data of [null, [], 'text', 1]) {
    await assert.rejects(
      () => submitFormData('submissions', data),
      (error) => error.code === 'invalid_request' && error.status === 400,
    )
  }
  assert.equal(calls.length, 0)
})

test('throws contract error details for 400/404/413/429/500 without retry', async (t) => {
  const { submitFormData } = await loadHelper()
  setPathname(`/p/${SESSION_ID}/`)
  const cases = [
    [400, 'invalid_request', 'The request is invalid.'],
    [404, 'session_not_found', 'Session not found.'],
    [413, 'storage_quota_exceeded', 'Website data storage quota exceeded.'],
    [429, 'rate_limited', 'Too many submissions. Please try again later.'],
    [500, 'internal_error', 'Internal server error.'],
  ]
  for (const [status, code, message] of cases) {
    let count = 0
    const original = globalThis.fetch
    globalThis.fetch = async () => {
      count += 1
      return jsonResponse(status, { error: { code, message } })
    }
    try {
      await assert.rejects(
        () => submitFormData('submissions', { name: 'Ada' }),
        (error) =>
          error instanceof Error &&
          error.status === status &&
          error.code === code &&
          error.message === message,
      )
      assert.equal(count, 1)
    } finally {
      globalThis.fetch = original
    }
  }
  t.after(() => {
    delete globalThis.window
  })
})

test('handles network failures and malformed responses without retry', async (t) => {
  const { submitFormData } = await loadHelper()
  setPathname(`/p/${SESSION_ID}/`)

  let networkCalls = 0
  const original = globalThis.fetch
  globalThis.fetch = async () => {
    networkCalls += 1
    throw new TypeError('offline')
  }
  try {
    await assert.rejects(
      () => submitFormData('submissions', { name: 'Ada' }),
      (error) =>
        error instanceof Error &&
        error.status === 0 &&
        error.code === 'network_error' &&
        /Network error/.test(error.message),
    )
    assert.equal(networkCalls, 1)

    let malformedCalls = 0
    globalThis.fetch = async () => {
      malformedCalls += 1
      return {
        status: 201,
        async json() {
          throw new SyntaxError('bad json')
        },
      }
    }
    await assert.rejects(
      () => submitFormData('submissions', { name: 'Ada' }),
      (error) =>
        error instanceof Error &&
        error.status === 201 &&
        error.code === 'invalid_response',
    )
    assert.equal(malformedCalls, 1)

    globalThis.fetch = async () => ({
      status: 201,
      async json() {
        return { ok: true }
      },
    })
    await assert.rejects(
      () => submitFormData('submissions', { name: 'Ada' }),
      (error) => error.status === 201 && error.code === 'invalid_response',
    )

    globalThis.fetch = async () => ({
      status: 500,
      async json() {
        throw new SyntaxError('bad json')
      },
    })
    await assert.rejects(
      () => submitFormData('submissions', { name: 'Ada' }),
      (error) =>
        error.status === 500 &&
        error.code === 'request_failed' &&
        error.message === 'The request could not be completed.',
    )
  } finally {
    globalThis.fetch = original
  }
  t.after(() => {
    delete globalThis.window
  })
})
