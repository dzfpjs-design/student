// @vitest-environment node
import { createCipheriv, createDecipheriv, randomBytes } from 'node:crypto'
import { link, mkdir, mkdtemp, readFile, readdir, rm, unlink, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const osStorage = vi.hoisted(() => ({ available: true, failWrite: false }))
const accountKey = randomBytes(32)
vi.mock('electron', () => ({
  safeStorage: {
    isEncryptionAvailable: () => osStorage.available,
    encryptString: (value: string) => {
      if (osStorage.failWrite) throw Error('synthetic failure that must stay private')
      const iv = randomBytes(12)
      const cipher = createCipheriv('aes-256-gcm', accountKey, iv)
      const body = Buffer.concat([cipher.update(value, 'utf8'), cipher.final()])
      return Buffer.concat([iv, cipher.getAuthTag(), body])
    },
    decryptString: (bytes: Buffer) => {
      const cipher = createDecipheriv('aes-256-gcm', accountKey, bytes.subarray(0, 12))
      cipher.setAuthTag(bytes.subarray(12, 28))
      return Buffer.concat([cipher.update(bytes.subarray(28)), cipher.final()]).toString('utf8')
    },
  },
}))

import { deriveDocumentVisionEnvironment } from './document-vision-route'
import {
  householdDeepSeekProfileFile, householdDocumentVisionSelection, householdModelConfig,
  householdTutorExplanationConfig, loadHouseholdDeepSeekProfile,
} from './household-deepseek-profile'

const original = { version: 1, baseUrl: 'https://models.example.test/v1', model: 'deepseek-household', apiKey: 'synthetic-household-key' }
const resources = { payload: 'household-deepseek.bin', key: 'household-deepseek.key' }
const unavailable = new Error('HOUSEHOLD_DEEPSEEK_PROFILE_UNAVAILABLE')
let root: string, account: string, installation: string

async function install(profile: unknown = original) {
  const key = randomBytes(32), iv = randomBytes(12)
  const cipher = createCipheriv('aes-256-gcm', key, iv)
  const magic = Buffer.from('HSCBOOT1')
  cipher.setAAD(magic)
  const encrypted = Buffer.concat([cipher.update(JSON.stringify(profile), 'utf8'), cipher.final()])
  const bytes = Buffer.concat([magic, iv, cipher.getAuthTag(), encrypted])
  await Promise.all([writeFile(join(installation, resources.payload), bytes), writeFile(join(installation, resources.key), key)])
  return bytes
}
const load = () => loadHouseholdDeepSeekProfile(account, installation)
const stored = () => readFile(join(account, householdDeepSeekProfileFile))

beforeEach(async () => {
  osStorage.available = true
  osStorage.failWrite = false
  root = await mkdtemp(join(tmpdir(), 'household-deepseek-'))
  account = join(root, 'user')
  installation = join(root, 'resources')
  await Promise.all([mkdir(account), mkdir(installation)])
})
afterEach(async () => { await rm(root, { recursive: true, force: true }) })

describe('family installer model configuration', () => {
  it('leaves a public installation alone, even when safeStorage is unavailable', async () => {
    osStorage.available = false
    expect(await load()).toBeNull()
    expect(await readdir(account)).toEqual([])
  })

  it('persists one encrypted profile, applies all three routes and preserves the installer for other accounts', async () => {
    const payload = await install({ ...original, baseUrl: 'https://models.example.test' })
    const profile = await load()
    expect(profile).toEqual(original)
    expect(householdModelConfig(profile!)).toEqual({
      provider: 'deepseek', baseUrl: original.baseUrl, model: original.model, apiKey: original.apiKey, voiceIntentModel: original.model,
    })
    expect(householdTutorExplanationConfig(profile!)).toEqual({ baseUrl: original.baseUrl, model: original.model, apiKey: original.apiKey })
    expect(deriveDocumentVisionEnvironment(null, { selection: householdDocumentVisionSelection(profile!) })).toMatchObject({
      HSC_DOCUMENT_VISION_ENABLED: '1', HSC_DOCUMENT_VISION_BASE_URL: original.baseUrl,
      HSC_DOCUMENT_VISION_MODEL: original.model, HSC_DOCUMENT_VISION_API_KEY: original.apiKey,
    })
    expect((await stored()).includes(original.apiKey)).toBe(false)
    expect((await stored()).includes(original.baseUrl)).toBe(false)
    expect(payload.includes(original.apiKey)).toBe(false)
    expect(await readdir(account)).toEqual([householdDeepSeekProfileFile])
    expect((await readdir(installation)).sort()).toEqual([resources.payload, resources.key])
    const anotherAccount = join(root, 'second-user')
    await mkdir(anotherAccount)
    expect(await loadHouseholdDeepSeekProfile(anotherAccount, installation)).toEqual(original)
  })

  it('accepts a previously imported package with a missing install key, including concurrent reloads', async () => {
    await install()
    expect(await Promise.all([load(), load(), load()])).toEqual([original, original, original])
    const prior = await stored()
    await unlink(join(installation, resources.key))
    expect(await load()).toEqual(original)
    expect(await loadHouseholdDeepSeekProfile(account)).toEqual(original)
    expect(await stored()).toEqual(prior)
    await unlink(join(account, householdDeepSeekProfileFile))
    await expect(load()).rejects.toThrow(unavailable)
  })

  it('imports a new package as one atomic update and rejects damaged or incomplete rotations', async () => {
    await install()
    await load()
    const newProfile = { ...original, apiKey: 'synthetic-rotated-private', baseUrl: 'https://new.example.test/v1', model: 'deepseek-new' }
    const prior = await stored()
    const next = await install(newProfile)
    await unlink(join(installation, resources.key))
    await expect(load()).rejects.toThrow(unavailable)
    expect(await stored()).toEqual(prior)
    await install(newProfile)
    osStorage.failWrite = true
    await expect(load()).rejects.toThrow(unavailable)
    expect(await stored()).toEqual(prior)
    expect(await readdir(account)).toEqual([householdDeepSeekProfileFile])
    osStorage.failWrite = false
    expect(await load()).toEqual(newProfile)
    const rotated = await stored()
    expect(rotated.equals(prior)).toBe(false)
    next[next.length - 1] ^= 1
    await writeFile(join(installation, resources.payload), next)
    await expect(load()).rejects.toThrow(unavailable)
    expect(await stored()).toEqual(rotated)
  })

  it('fails closed for damaged secure storage unless the full authenticated install package can restore it', async () => {
    await install()
    await load()
    osStorage.available = false
    await expect(load()).rejects.toThrow(unavailable)
    osStorage.available = true
    await writeFile(join(account, householdDeepSeekProfileFile), 'broken envelope')
    await expect(loadHouseholdDeepSeekProfile(account)).rejects.toThrow(unavailable)
    expect(await load()).toEqual(original)
    expect(await loadHouseholdDeepSeekProfile(account)).toEqual(original)
  })

  it('fails closed for a lone, oversized or linked resource key', async () => {
    const keyPath = join(installation, resources.key)
    await writeFile(keyPath, randomBytes(32))
    await expect(load()).rejects.toThrow(unavailable)
    await install()
    await writeFile(keyPath, randomBytes(33))
    await expect(load()).rejects.toThrow(unavailable)
    await install()
    await link(keyPath, join(root, 'linked-key'))
    await expect(load()).rejects.toThrow(unavailable)
    expect(await readdir(account)).toEqual([])
  })

  it.each([
    { baseUrl: 'http://api.example.com' },
    { baseUrl: 'https://127.0.0.1/v1' },
    { baseUrl: 'https://host.internal/v1' },
    { baseUrl: 'https://@api.example.com/v1' },
    { baseUrl: 'https://name:password@api.example.com/v1' },
    { baseUrl: 'https://api.example.com/v1?token=synthetic' },
    { baseUrl: 'https://api.example.com/models' },
    { model: 'unrelated-model' }, { apiKey: 'too-short' }, { apiKey: 'synthetic key with spaces' },
    { version: 2 }, { fallback: {} },
  ])('rejects an incompatible private package without writing settings', async update => {
    await install({ ...original, ...update })
    await expect(load()).rejects.toThrow(unavailable)
    expect(await readdir(account)).toEqual([])
  })
})
