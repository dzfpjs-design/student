// @vitest-environment node
import { spawnSync } from 'node:child_process'
import { mkdtemp, realpath, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest'
import { CloudAsrSettingsStore } from './asr-settings'
import { handleDocumentVisionSettings } from './document-vision-settings'
import { loadHouseholdRoutes, saveHouseholdChannel } from './household-deepseek-routing'
import { suppressHouseholdProvisioningSlots } from './household-provisioning'
import { buildLocalServiceChildEnvironment } from './local-service'
import { cloudProviderSettingsFingerprint } from './runtime-provider-refresh'
import { createTutorExplanationHandler } from './tutor-explanation-handler'
import { VoiceSettingsStore } from './voice-settings'

vi.mock('electron', () => ({ app: {}, safeStorage: {
  isEncryptionAvailable: () => true,
  encryptString: (plain: string) => Buffer.from(plain).reverse(),
  decryptString: (bytes: Buffer) => Buffer.from(bytes).reverse().toString('utf8'),
} }))

const profile = { version: 1, model: 'deepseek-fixture', baseUrl: 'https://family.example.test/v1', apiKey: 'synthetic-family-model-key' }
const asr = { provider: 'dashscope', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-asr-fixture', apiKey: 'synthetic-only-for-asr' } as const
const tts = { provider: 'qwen_audio_tts', relayUrl: '', apiKey: 'synthetic-only-for-tts', voiceId: 'longanlingxin', workspaceId: 'speech-fixture', model: 'qwen-audio-3.0-tts-plus', region: 'cn-beijing' } as const
const stale = 'synthetic-stale-credential'
const inherited = {
  home_study_unified_deepseek: '0', QWEN_API_KEY: stale, HSC_MODEL_API_KEY: stale, HSC_MODEL_PROVIDER: 'qwen',
  HSC_VOICE_INTENT_MODEL_NAME: 'qwen-fixture', Hsc_Voice_Intent_Api_Key: stale,
  HSC_FALLBACK_MODEL_API_KEY: stale, HSC_TUTOR_EXPLANATION_BASE_URL: 'https://previous.example.test/v1',
  HSC_DOCUMENT_VISION_API_KEY: stale, HSC_TTS_API_KEY: stale, HSC_ASR_API_KEY: stale,
}
let root: string, resources: string, directory: string
beforeAll(async () => {
  root = await realpath(await mkdtemp(join(tmpdir(), 'household-routing-')))
  resources = join(root, 'resources')
  const sealed = spawnSync(process.execPath, ['scripts/seal-household-deepseek.cjs', resources], {
    input: JSON.stringify(profile), encoding: 'utf8', timeout: 15000,
  })
  expect(sealed.status, sealed.stderr).toBe(0)
})
beforeEach(async () => { directory = await mkdtemp(join(root, 'account-')) })
afterEach(async () => { await rm(directory, { recursive: true, force: true }) })
afterAll(async () => { await rm(root, { recursive: true, force: true }) })

async function routes() {
  const result = await loadHouseholdRoutes(directory, resources)
  if (!result) throw Error('Synthetic household profile must load')
  return result
}
async function environment() {
  const [managed, asrConfig, voiceConfig] = await Promise.all([
    routes(), new CloudAsrSettingsStore(directory).load(), new VoiceSettingsStore(directory).loadEffective(null),
  ])
  return buildLocalServiceChildEnvironment(inherited, {
    sessionToken: 'synthetic-session', dataEncryptionKey: 'synthetic-data', dataDir: directory,
    localModelDir: join(root, 'model'), databasePath: join(directory, 'fixture.db'),
    unifiedHouseholdModel: true, modelConfig: managed.modelConfig, tutorExplanationConfig: managed.tutorExplanationConfig,
    documentVisionConfig: { selection: managed.documentVisionSelection }, asrConfig, voiceConfig,
  })
}
function visionDependencies() {
  return {
    directory, householdRoutes: routes, authorize: vi.fn(async () => {}), loadAsr: vi.fn(async () => asr),
    apply: vi.fn(async () => 3),
    setHouseholdVisionEnabled: vi.fn(async (enabled: boolean) => {
      await saveHouseholdChannel(directory, 'vision', enabled)
      return routes()
    }),
  }
}

it('keeps one model route and independently stored speech providers across restart, pause and resume', async () => {
  await Promise.all([new CloudAsrSettingsStore(directory).save(asr), new VoiceSettingsStore(directory).save(tts)])
  const env = await environment()
  const speech = { HSC_ASR_MODEL: asr.model, HSC_ASR_BASE_URL: asr.baseUrl, HSC_ASR_API_KEY: asr.apiKey,
    HSC_TTS_PROVIDER: tts.provider, HSC_TTS_API_KEY: tts.apiKey, HSC_TTS_VOICE_ID: tts.voiceId, HSC_TTS_MODEL: tts.model }
  expect(env).toMatchObject({
    ...speech, HOME_STUDY_UNIFIED_DEEPSEEK: '1', HSC_MODEL_PROVIDER: 'deepseek',
    HSC_MODEL_NAME: profile.model, HSC_VOICE_INTENT_MODEL_NAME: profile.model, HSC_TUTOR_EXPLANATION_MODEL: profile.model, HSC_DOCUMENT_VISION_MODEL: profile.model,
    HSC_MODEL_BASE_URL: profile.baseUrl, HSC_TUTOR_EXPLANATION_BASE_URL: profile.baseUrl, HSC_DOCUMENT_VISION_BASE_URL: profile.baseUrl,
    HSC_MODEL_API_KEY: profile.apiKey, HSC_TUTOR_EXPLANATION_API_KEY: profile.apiKey, HSC_DOCUMENT_VISION_API_KEY: profile.apiKey, HSC_DOCUMENT_VISION_ENABLED: '1',
  })
  expect(Object.values(env)).not.toContain(stale)
  expect(Object.keys(env).filter(k => /VOICE_INTENT_API_KEY|FALLBACK|^QWEN_API_KEY$/i.test(k))).toEqual([])
  const before = await cloudProviderSettingsFingerprint(directory)
  await saveHouseholdChannel(directory, 'model', false)
  expect(await cloudProviderSettingsFingerprint(directory)).not.toBe(before)
  const paused = await environment()
  expect(paused).toMatchObject({ ...speech, HOME_STUDY_UNIFIED_DEEPSEEK: '1', HSC_DOCUMENT_VISION_ENABLED: '0' })
  expect(Object.values(paused)).not.toContain(profile.apiKey)
  expect(Object.values(paused)).not.toContain(stale)
  expect(Object.keys(paused).filter(k => /HSC_(?:MODEL_|FALLBACK_|VOICE_INTENT_|TUTOR_EXPLANATION_)/i.test(k))).toEqual([])
  await saveHouseholdChannel(directory, 'model', true)
  expect(await environment()).toEqual(env)
})

it('respects existing model suppression and prior page-image opt-out until each is explicitly changed', async () => {
  await suppressHouseholdProvisioningSlots(directory, ['model'])
  const legacy = { ...visionDependencies(), householdRoutes: undefined }
  await handleDocumentVisionSettings(legacy, { action: 'save', confirmed: true, provider: 'openai_compatible',
    apiKey: 'synthetic-previous-vision', baseUrl: 'https://previous.example.test/v1', model: 'old-vision', pageInkEnabled: false })
  expect(await routes()).toMatchObject({ modelEnabled: false, modelConfig: null, tutorExplanationConfig: null, vision: { pageInkEnabled: false } })
  await saveHouseholdChannel(directory, 'model', true)
  expect(await routes()).toMatchObject({ modelEnabled: true, modelConfig: { model: profile.model }, vision: { pageInkEnabled: false } })
  expect((await environment()).HSC_DOCUMENT_VISION_ENABLED).toBe('0')
  await saveHouseholdChannel(directory, 'vision', true)
  expect((await environment()).HSC_DOCUMENT_VISION_API_KEY).toBe(profile.apiKey)
  await writeFile(join(directory, 'household-deepseek-vision.enabled'), 'corrupt')
  await expect(routes()).rejects.toThrow('HOUSEHOLD_MODEL_PREFERENCE_UNREADABLE')
})

it('authorizes managed vision inspection and toggling, and denies recipient and credential changes', async () => {
  const deps = visionDependencies()
  const command = { action: 'save', confirmed: true, provider: 'openai_compatible', baseUrl: profile.baseUrl,
    model: profile.model, apiKey: '', pageInkEnabled: false } as const
  const summary = await handleDocumentVisionSettings(deps, { action: 'get' })
  expect(summary).toMatchObject({ householdManaged: true, modelEnabled: true, pageInkEnabled: true, keyConfigured: true, baseUrl: profile.baseUrl, model: profile.model })
  expect(JSON.stringify(summary)).not.toContain(profile.apiKey)
  deps.authorize.mockRejectedValueOnce(Error('PARENT_LOCKED'))
  await expect(handleDocumentVisionSettings(deps, command)).rejects.toThrow('PARENT_LOCKED')
  for (const change of [{ model: 'different-model' }, { apiKey: 'attempted-new-key' }, { baseUrl: 'https://other.example.test/v1' }]) {
    await expect(handleDocumentVisionSettings(deps, { ...command, ...change })).rejects.toThrow('HOUSEHOLD_MODEL_MANAGED')
  }
  await expect(handleDocumentVisionSettings(deps, { action: 'save', confirmed: true, provider: 'dashscope' })).rejects.toThrow('HOUSEHOLD_MODEL_MANAGED')
  expect(deps.setHouseholdVisionEnabled).not.toHaveBeenCalled()
  expect(await handleDocumentVisionSettings(deps, command)).toMatchObject({ pageInkEnabled: false, runtimeApplied: true })
  expect(await handleDocumentVisionSettings(visionDependencies(), { action: 'get' })).toMatchObject({ householdManaged: true, pageInkEnabled: false, model: profile.model })
  expect((await environment()).HSC_DOCUMENT_VISION_ENABLED).toBe('0')
  expect(deps.apply).not.toHaveBeenCalled()
})

it('reports managed tutor settings without the key, checks parental authority and denies independent redirects', async () => {
  const authorize = vi.fn(async (_sender: number, _token: string) => {})
  const apply = vi.fn(async () => 9)
  const handle = createTutorExplanationHandler({ userData: directory, householdRoutes: routes, authorize, apply })
  authorize.mockRejectedValueOnce(Error('PARENT_LOCKED'))
  await expect(handle(14, 'token', { action: 'get' })).rejects.toThrow('PARENT_LOCKED')
  const summary = await handle(14, 'token', { action: 'get' })
  expect(summary).toMatchObject({ householdManaged: true, configured: true, baseUrl: profile.baseUrl, model: profile.model, keyConfigured: true })
  expect(authorize).toHaveBeenCalledWith(14, 'token')
  expect(JSON.stringify(summary)).not.toContain(profile.apiKey)
  await expect(handle(14, 'token', { action: 'save', confirmed: true, baseUrl: 'https://other.example.test/v1',
    model: 'deepseek-other', apiKey: 'synthetic-other-value' })).rejects.toThrow('HOUSEHOLD_MODEL_MANAGED')
  expect(apply).not.toHaveBeenCalled()
  await saveHouseholdChannel(directory, 'model', false)
  expect(await handle(14, 'token', { action: 'get' })).toMatchObject({ householdManaged: true, configured: false })
})
