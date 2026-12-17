import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { localApi, resetRuntimeCache } from './api'

const prepared = (url: string) => new Response(JSON.stringify({ session_id: 'synthetic-session',
  client_action_id: url.split('/').at(-2), operation: url.includes('/receipts/ocr/') ? 'ocr' : 'revision', status: 'prepared' }))

beforeEach(() => { resetRuntimeCache(); vi.useFakeTimers() })
afterEach(() => { resetRuntimeCache(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers() })

const paper = { page_token: '12345678-1234-4321-8234-123456789abc', expected_lease_id: 'lease-private', expected_generation: 0 }

it('sends only the bound paper fields on the single formal image POST, never on recovery or receipt requests', async () => {
  const fetcher = vi.fn(async (url: string, _init: RequestInit) => {
    if (url.endsWith('/prepare')) return prepared(url)
    if (url.endsWith('/result')) return Response.json({
      session_id: 'synthetic-session', client_action_id: url.split('/').at(-2), operation: 'ocr',
      local_only: true, replay_allowed: false, status: 'saved', artifact_id: 'original-artifact', revision_id: null,
      result: { session_id: 'synthetic-session', artifact_id: 'original-artifact' }
    })
    if (url.endsWith('/acknowledge')) return Response.json({})
    return new Response('{')
  })
  vi.stubGlobal('fetch', fetcher)
  const privateContext = { ...paper, nickname: 'synthetic-child', text: 'private-answer', pixels: [1, 2, 3] }
  await localApi.runDocumentMonitorOcr('synthetic-session', 'cGFnZQ==', undefined, privateContext)
  expect(fetcher.mock.calls.map(([url]) => url.split('/').at(-1))).toEqual(['prepare', 'ocr', 'result', 'acknowledge'])
  for (const [url, init] of fetcher.mock.calls) {
    expect(url).not.toMatch(/lease-private|12345678|private-answer|cGFnZQ/)
    if (url.endsWith('/ocr')) expect(JSON.parse(String(init.body))).toEqual({
      client_action_id: expect.any(String), image_base64: 'cGFnZQ==', paper_context: paper
    })
    else expect(init.body).toBeUndefined()
  }
})

it('keeps legacy and diagnostic uploads free of paper context', async () => {
  const bodies: Array<Record<string, unknown>> = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/prepare')) return prepared(url)
    if (url.endsWith('/ocr')) bodies.push(JSON.parse(String(init.body)))
    return Response.json({ artifact_id: 'captured' })
  }))
  await localApi.runDocumentMonitorOcr('synthetic-session', 'cGFnZQ==')
  await localApi.runDocumentMonitorOcr('synthetic-session', 'cGFnZQ==', 'diagnostic-frame', paper)
  expect(bodies).toEqual([
    { image_base64: 'cGFnZQ==', client_action_id: expect.any(String) },
    { image_base64: 'cGFnZQ==', client_action_id: expect.any(String), trial_frame_id: 'diagnostic-frame' }
  ])
})

it('does not dispatch old pixels when the camera changes during receipt preparation', async () => {
  let active = true
  const fetcher = vi.fn(async (url: string) => { active = false; return prepared(url) })
  vi.stubGlobal('fetch', fetcher)
  await expect(localApi.runDocumentMonitorOcr('synthetic-session', 'cGFnZQ==', undefined, paper, () => active))
    .rejects.toMatchObject({ code: 'DOCUMENT_PREVIEW_SOURCE_CHANGED' })
  expect(fetcher).toHaveBeenCalledOnce()
})

it.each(['ocr', 'revision'])('bounds a hung %s mutation without replaying an unknown outcome', async stage => {
  let signal!: AbortSignal
  const fetcher = vi.fn((url, init) => url.endsWith('/prepare') ? Promise.resolve(prepared(url))
    : url.endsWith('/result') ? Promise.resolve(new Response('{}', { status: 409 })) : new Promise((_resolve, reject) => {
    signal = init.signal
    signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
  }))
  vi.stubGlobal('fetch', fetcher)
  const result = stage === 'ocr' ? localApi.runDocumentMonitorOcr('synthetic-session', 'cGFnZQ==')
    : localApi.recordDocumentMonitorRevision('synthetic-session', 'synthetic-page', 'signature')
  const assertion = expect(result).rejects.toMatchObject({ code: 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED' })
  await vi.advanceTimersByTimeAsync(1)
  expect(signal).toBeInstanceOf(AbortSignal)
  await vi.advanceTimersByTimeAsync((stage === 'ocr' ? 180_000 : 30_000) - 2)
  expect(signal.aborted).toBe(false)
  await vi.advanceTimersByTimeAsync(2)
  await assertion
  expect(fetcher).toHaveBeenCalledTimes(3)
  expect(fetcher.mock.calls.at(-1)?.[0]).toMatch(/\/result$/)
  expect(vi.getTimerCount()).toBe(0)
})

it('clears the deadline after a successful saved version', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/prepare') ? prepared(url) : new Response('{"revision_id":"saved-version"}')))
  await expect(localApi.recordDocumentMonitorRevision('synthetic-session', 'synthetic-page', 'signature'))
    .resolves.toMatchObject({ revision_id: 'saved-version' })
  expect(vi.getTimerCount()).toBe(0)
})

it('does not send an image when its durable preparation was not confirmed', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response('{}'))
  vi.stubGlobal('fetch', fetcher)
  await expect(localApi.runDocumentMonitorOcr('synthetic-session', 'cGFnZQ==')).rejects.toMatchObject({ code: 'DOCUMENT_RECOVERY_NOT_PREPARED' })
  expect(fetcher).toHaveBeenCalledOnce()
  expect(fetcher.mock.calls[0][1].body).toBeUndefined()
})

it('does not send an image after privacy stop during durable preparation', async () => {
  let resolve!: (value: Response) => void
  const fetcher = vi.fn().mockReturnValue(new Promise<Response>(yes => { resolve = yes }))
  vi.stubGlobal('fetch', fetcher)
  const result = expect(localApi.runDocumentMonitorOcr('synthetic-session', 'cGFnZQ==')).rejects.toMatchObject({ code: 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED' })
  await vi.advanceTimersByTimeAsync(1)
  window.dispatchEvent(new Event('hsc-privacy-pause'))
  resolve(prepared(fetcher.mock.calls[0][0]))
  await result
  expect(fetcher).toHaveBeenCalledOnce()
})

it('retains an unknown server failure rather than retrying a possibly saved image', async () => {
  const fetcher = vi.fn(async (url: string) => url.endsWith('/prepare') ? prepared(url) : new Response('{"detail":"save response lost"}', { status: 500 }))
  vi.stubGlobal('fetch', fetcher)
  await expect(localApi.runDocumentMonitorOcr('synthetic-session', 'cGFnZQ==')).rejects.toMatchObject({ code: 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED' })
  expect(fetcher).toHaveBeenCalledTimes(3)
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/ocr'))).toHaveLength(1)
})

it.each(['ocr', 'revision'] as const)('reads the original saved %s after response loss without a second mutation', async operation => {
  const artifact = 'original-artifact'
  const response = { session_id: 'synthetic-session', artifact_id: artifact, ...(operation === 'revision' ? { revision_id: 'original-page' } : {}) }
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/prepare')) return prepared(url)
    if (url.endsWith('/result')) {
      expect(init.method ?? 'GET').toBe('GET')
      expect(init.body).toBeUndefined()
      return Response.json({ session_id: 'synthetic-session', client_action_id: url.split('/').at(-2), operation,
        local_only: true, replay_allowed: false, status: 'saved', artifact_id: artifact,
        revision_id: response.revision_id ?? null, result: response })
    }
    if (url.endsWith('/acknowledge')) return Response.json({})
    return new Response('{')
  })
  vi.stubGlobal('fetch', fetcher)
  const result = operation === 'ocr' ? await localApi.runDocumentMonitorOcr('synthetic-session', 'cGFnZQ==')
    : await localApi.recordDocumentMonitorRevision('synthetic-session', artifact, 'signature')
  expect(result).toEqual(response)
  expect(fetcher.mock.calls.map(([url]) => url.split('/').at(-1))).toEqual(['prepare', operation === 'ocr' ? 'ocr' : 'revisions', 'result', 'acknowledge'])
})

it('scopes the next capture to its own unresolved action and rejects a receipt carrying another page', async () => {
  const requests: string[][] = []
  let first = ''
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/prepare')) {
      first ||= url.split('/').at(-2)!
      requests.push(init.body ? JSON.parse(String(init.body)).supersedes : [])
      return prepared(url)
    }
    if (url.endsWith('/result')) return Response.json({
      session_id: 'synthetic-session', client_action_id: first, operation: 'revision', status: 'saved',
      local_only: true, replay_allowed: false, artifact_id: 'unrelated', revision_id: 'another-page',
      result: { session_id: 'synthetic-session', artifact_id: 'unrelated', revision_id: 'another-page' }
    })
    if (requests.length === 1) return Response.json({detail: 'DOCUMENT_OCR_RESULT_UNCONFIRMED'}, {status: 409})
    return Response.json({revision_id: 'fresh-page'})
  })
  vi.stubGlobal('fetch', fetcher)
  await expect(localApi.recordDocumentMonitorRevision('synthetic-session', 'first-frame', 'one'))
    .rejects.toMatchObject({code: 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED'})
  await localApi.runDocumentMonitorOcr('synthetic-session', 'bmV3')
  await expect(localApi.recordDocumentMonitorRevision('synthetic-session', 'fresh-artifact', 'two')).resolves.toMatchObject({revision_id: 'fresh-page'})
  expect(requests).toEqual([[], [], [first]])
})

it.each(['privacy', 'lookup timeout'] as const)('stops a pending original-result lookup on %s', async trigger => {
  const fetcher = vi.fn((url: string, init: RequestInit) => {
    if (url.endsWith('/prepare')) return Promise.resolve(prepared(url))
    if (!url.endsWith('/result')) return Promise.resolve(new Response('{'))
    return new Promise<Response>((_, reject) => init.signal!.addEventListener('abort',
      () => reject(new DOMException('Aborted', 'AbortError')), { once: true }))
  })
  vi.stubGlobal('fetch', fetcher)
  const outcome = expect(localApi.runDocumentMonitorOcr('synthetic-session', 'b2xk')).rejects
    .toMatchObject({ code: 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED' })
  await vi.advanceTimersByTimeAsync(1)
  expect(fetcher.mock.calls.at(-1)?.[0]).toMatch(/\/result$/)
  if (trigger === 'privacy') window.dispatchEvent(new Event('hsc-privacy-pause'))
  else await vi.advanceTimersByTimeAsync(3_000)
  await outcome
  expect(fetcher).toHaveBeenCalledTimes(3)
  expect(vi.getTimerCount()).toBe(0)
})

it.each([false, true])('recovers an identical frame only by an explicitly superseded original ID (wrong ID %s)', async wrongId => {
  const root = '/receipts/ocr/'
  const id = 'earlier-attempt'
  const receipt = { session_id: 'synthetic-session', client_action_id: id, operation: 'ocr', local_only: true, replay_allowed: false }
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    calls.push(url)
    if (url.endsWith('/receipts')) return Response.json([{ ...receipt, status: 'unconfirmed' }])
    if (url.endsWith('/prepare')) {
      expect(JSON.parse(String(init.body)).supersedes).toEqual([id])
      return prepared(url)
    }
    if (url.endsWith('/ocr')) return Response.json({ detail: { code: 'DOCUMENT_OCR_FRAME_ALREADY_SUBMITTED',
      details: { original_action_id: wrongId ? 'another-attempt' : id } } }, { status: 409 })
    if (url.endsWith(root + id + '/result')) return Response.json({ ...receipt, status: 'saved', artifact_id: 'first', revision_id: null,
      result: { session_id: 'synthetic-session', artifact_id: 'first' } })
    if (url.endsWith(root + id + '/acknowledge')) return Response.json({})
    throw Error('Unexpected request')
  }))
  await localApi.pendingDocumentReceipts('synthetic-session')
  const result = localApi.runDocumentMonitorOcr('synthetic-session', 'aWRlbnRpY2Fs')
  if (wrongId) await expect(result).rejects.toMatchObject({code: 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED'})
  else await expect(result).resolves.toMatchObject({artifact_id: 'first'})
  expect(calls.filter(url => url.endsWith('/ocr'))).toHaveLength(1)
  expect(calls.filter(url => url.endsWith('/result'))).toHaveLength(wrongId ? 0 : 1)
  expect(calls.filter(url => url.endsWith('/acknowledge'))).toHaveLength(wrongId ? 0 : 1)
})

it('exposes only the original lookup ID while OCR is in flight and reads it after completion', async () => {
  let id = ''
  let complete = false
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    calls.push(url)
    if (url.endsWith('/prepare')) {
      id = url.split('/').at(-2)!
      return prepared(url)
    }
    if (url.endsWith('/ocr')) return new Response('{')
    if (!complete) return Response.json({detail: 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED'}, {status: 409})
    return Response.json({ session_id: 'synthetic-session', operation: 'ocr', client_action_id: id, status: 'saved',
      local_only: true, replay_allowed: false, artifact_id: 'original', revision_id: null,
      result: { session_id: 'synthetic-session', artifact_id: 'original', extracted_text: '合成题干' } })
  }))
  const failure = await localApi.runDocumentMonitorOcr('synthetic-session', 'cGFnZQ==').catch(error => error)
  expect(failure).toMatchObject({code: 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED', details: {document_action_id: id}})
  expect(id).toBeTruthy()
  complete = true
  await expect(localApi.readSavedDocumentOcr('synthetic-session', id, new AbortController().signal))
    .resolves.toMatchObject({artifact_id: 'original', extracted_text: '合成题干'})
  expect(calls.map(url => url.split('/').at(-1))).toEqual(['prepare','ocr','result','result'])
})

it('does not save a recovered page when its owner changes during preparation', async () => {
  const scope = new AbortController()
  let finishPrepare!: (response: Response) => void
  const fetcher = vi.fn((_url: string) => new Promise<Response>(resolve => { finishPrepare = resolve }))
  vi.stubGlobal('fetch', fetcher)
  const outcome = expect(localApi.recordDocumentMonitorRevision('synthetic-session', 'first-frame', 'first', scope.signal))
    .rejects.toMatchObject({code: 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED', details: undefined})
  await vi.advanceTimersByTimeAsync(1)
  scope.abort()
  finishPrepare(prepared(fetcher.mock.calls[0][0]))
  await outcome
  expect(fetcher).toHaveBeenCalledOnce()
})
