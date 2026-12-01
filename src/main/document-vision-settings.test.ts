// @vitest-environment node
import { mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { type DocumentVisionCommand, normalizeDocumentVisionBaseUrl } from '../shared/documentVisionSettings'
import { handleDocumentVisionSettings, loadDocumentVisionSelection } from './document-vision-settings'
import { type DocumentVisionSelection, deriveDocumentVisionEnvironment } from './document-vision-route'
import { type CloudAsrConfig } from './asr-settings'

const store = vi.hoisted(() => ({ available: true }))
vi.mock('electron', () => ({
  safeStorage: {
    isEncryptionAvailable: () => store.available,
    encryptString: (value: string) => Buffer.from(value).reverse(),
    decryptString: (value: Buffer) => Buffer.from(value).reverse().toString('utf8'),
  },
}))

let directory: string
const filename = 'document-vision-settings.bin'
const asr: CloudAsrConfig = { provider: 'dashscope', apiKey: 'synthetic-speech-key',
  documentVisionApiKey: 'synthetic-original-image-key', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'speech-test' }
const custom = { action: 'save', confirmed: true, provider: 'openai_compatible',
  baseUrl: 'https://vision.example.test:7741/v1', model: 'vendor/model-test', apiKey: 'synthetic-dedicated-vision-key', pageInkEnabled: true } as const
function dependencies() {
  return { directory, loadAsr: vi.fn(async (): Promise<CloudAsrConfig | null> => asr), authorize: vi.fn(async () => {}),
    apply: vi.fn(async (_selection: DocumentVisionSelection) => 7) }
}
beforeEach(async () => { directory = await mkdtemp(join(tmpdir(), 'document-vision-fixture-')); store.available = true })
afterEach(async () => { await rm(directory, { recursive: true, force: true }) })

it('preserves the legacy route, roundtrips the independent encrypted selection, and applies only the separately enabled page data', async () => {
  const deps = dependencies()
  expect(await handleDocumentVisionSettings(deps, { action: 'get' })).toMatchObject({ provider: 'dashscope', dashscopeHost: new URL(asr.baseUrl).host })
  const disabled = await handleDocumentVisionSettings(deps, { ...custom, pageInkEnabled: false })
  expect(disabled).toMatchObject({ provider: 'openai_compatible', keyConfigured: true, pageInkEnabled: false, runtimeApplied: true, appliedRuntimeEpoch: 7 })
  expect(JSON.stringify(disabled)).not.toContain(custom.apiKey)
  const encrypted = await readFile(join(directory, filename))
  for (const value of [custom.apiKey, custom.baseUrl, custom.model]) expect(encrypted.includes(Buffer.from(value))).toBe(false)
  expect(deriveDocumentVisionEnvironment(asr, { selection: await loadDocumentVisionSelection(directory) })).toEqual({ HSC_DOCUMENT_VISION_ENABLED: '0' })
  const fresh = dependencies()
  const reopened = await handleDocumentVisionSettings(fresh, { action: 'get' })
  expect(reopened).toEqual({ provider: 'openai_compatible', baseUrl: custom.baseUrl, model: custom.model, keyConfigured: true, pageInkEnabled: false, dashscopeHost: new URL(asr.baseUrl).host })
})

it('uses only the dedicated key at an explicitly selected recipient, then resumes the original Alibaba credential and explicit options', async () => {
  const deps = dependencies()
  await handleDocumentVisionSettings(deps, { ...custom, pageInkEnabled: false })
  const receipt = await handleDocumentVisionSettings(deps, { ...custom, baseUrl: 'https://vision.example.test:7741', apiKey: '' })
  expect(receipt).toMatchObject({ keyConfigured: true, pageInkEnabled: true, runtimeApplied: true })
  const selection = await loadDocumentVisionSelection(directory)
  const expected = { HSC_DOCUMENT_VISION_PROVIDER: 'openai_compatible', HSC_DOCUMENT_VISION_CREDENTIAL_SOURCE: 'dedicated_vision',
    HSC_DOCUMENT_VISION_API_KEY: custom.apiKey, HSC_DOCUMENT_VISION_MODEL: custom.model, HSC_DOCUMENT_VISION_BASE_URL: custom.baseUrl }
  expect(deriveDocumentVisionEnvironment(null, { selection })).toMatchObject(expected)
  expect(deriveDocumentVisionEnvironment(asr, { selection, dailyRequestLimit: 17 })).toMatchObject({ ...expected, HSC_DOCUMENT_VISION_DAILY_REQUEST_LIMIT: '17' })
  expect(deriveDocumentVisionEnvironment(asr, { selection, enabled: false })).toEqual({ HSC_DOCUMENT_VISION_ENABLED: '0' })
  await handleDocumentVisionSettings(deps, { action: 'save', provider: 'dashscope', confirmed: true })
  expect(await readdir(directory)).toEqual([])
  expect(deriveDocumentVisionEnvironment(asr, { selection: await loadDocumentVisionSelection(directory), model: 'qwen3-vl-flash' })).toMatchObject({
    HSC_DOCUMENT_VISION_BASE_URL: asr.baseUrl, HSC_DOCUMENT_VISION_CREDENTIAL_SOURCE: 'asr_same_origin',
    HSC_DOCUMENT_VISION_API_KEY: asr.documentVisionApiKey, HSC_DOCUMENT_VISION_MODEL: 'qwen3-vl-flash',
  })
})

it('denies fresh-recipient key reuse, ASR/legacy key copies, unconsented changes and invalid inputs without touching the saved choice', async () => {
  const deps = dependencies()
  await handleDocumentVisionSettings(deps, custom)
  const before = await readFile(join(directory, filename))
  for (const update of [{ baseUrl: 'https://second.example.test/v1', apiKey: '' }, { apiKey: asr.apiKey }, { apiKey: asr.documentVisionApiKey },
    { pageInkEnabled: 'yes' }, { confirmed: false }, { provider: 'unknown' }, { model: '\nA/B' }]) {
    await expect(handleDocumentVisionSettings(deps, { ...custom, ...update } as DocumentVisionCommand)).rejects.toThrow()
  }
  expect(deps.apply).toHaveBeenCalledTimes(1)
  expect(await readFile(join(directory, filename))).toEqual(before)
  expect(deriveDocumentVisionEnvironment({ ...asr, apiKey: custom.apiKey }, { selection: await loadDocumentVisionSelection(directory) }))
    .toEqual({ HSC_DOCUMENT_VISION_ENABLED: '0' })
  deps.loadAsr.mockResolvedValue({ ...asr, documentVisionApiKey: custom.apiKey })
  expect(await handleDocumentVisionSettings(deps, { action: 'get' })).toMatchObject({ keyConfigured: false, pageInkEnabled: false, dedicatedKeyConflict: true })

})

it.each(['http://vision.example.test/v1', 'https://name:pw@vision.example.test/v1', 'https://127.0.0.1/v1', 'https://vault.internal/v1',
  'https://device.home.arpa/v1', 'https://box.localdomain/v1', 'https://vision.example.test/v1?token=secret'])('rejects non-public or credential-bearing destinations %s', baseUrl => {
  expect(() => normalizeDocumentVisionBaseUrl(baseUrl)).toThrow('DOCUMENT_VISION_URL_INVALID')
})

it('rejects before reading when locked and before publishing or applying when the parent session expires during a save', async () => {
  const deps = dependencies()
  deps.authorize.mockRejectedValueOnce(Error('locked'))
  await expect(handleDocumentVisionSettings(deps, { action: 'get' })).rejects.toThrow('locked')
  expect(deps.loadAsr).not.toHaveBeenCalled()
  deps.authorize.mockResolvedValueOnce(undefined).mockRejectedValueOnce(Error('expired'))
  await expect(handleDocumentVisionSettings(deps, custom)).rejects.toThrow('expired')
  expect(await readdir(directory)).toEqual([])
  expect(deps.apply).not.toHaveBeenCalled()
})

it('keeps corrupted or inaccessible settings offline until the parent explicitly repairs them and reports a failed restart honestly', async () => {
  const deps = dependencies()
  await writeFile(join(directory, filename), 'unreadable ciphertext')
  expect(await handleDocumentVisionSettings(deps, { action: 'get' })).toMatchObject({ configurationUnreadable: true, pageInkEnabled: false, keyConfigured: false })
  expect(deriveDocumentVisionEnvironment(asr, { selection: await loadDocumentVisionSelection(directory) })).toEqual({ HSC_DOCUMENT_VISION_ENABLED: '0' })
  store.available = false
  await expect(handleDocumentVisionSettings(deps, custom)).rejects.toThrow('DOCUMENT_VISION_STORAGE_UNAVAILABLE')
  expect(await readFile(join(directory, filename), 'utf8')).toBe('unreadable ciphertext')
  store.available = true
  deps.apply.mockRejectedValueOnce(Error('shutdown unconfirmed'))
  const failed = await handleDocumentVisionSettings(deps, custom)
  expect(failed).toMatchObject({ runtimeApplied: false, previousRuntimeMayStillRun: true, keyConfigured: true })
  expect(await loadDocumentVisionSelection(directory)).toMatchObject({ baseUrl: custom.baseUrl, apiKey: custom.apiKey })
})
