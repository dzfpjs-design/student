import { safeStorage } from 'electron'
import { createDecipheriv, createHash, randomUUID } from 'node:crypto'
import { constants } from 'node:fs'
import { lstat, open, rename, unlink } from 'node:fs/promises'
import { dirname, join, resolve } from 'node:path'
import { validateHouseholdDeepSeekProfile, type HouseholdDeepSeekProfile } from '../shared/householdDeepSeek'
import type { TutorExplanationConfig } from '../shared/tutorExplanation'
import type { DedicatedDocumentVision } from './document-vision-route'
import type { ModelConfig } from './model-settings'

export type { HouseholdDeepSeekProfile } from '../shared/householdDeepSeek'
export const householdDeepSeekProfileFile = 'household-deepseek-profile.bin'

const magic = Buffer.from('HSCBOOT1')
const maxPayload = 8192
const maxStored = 16384

type StoredProfile = { packageSha256: string; profile: HouseholdDeepSeekProfile }

export function householdModelConfig(profile: HouseholdDeepSeekProfile): ModelConfig {
  const { baseUrl, model, apiKey } = profile
  return { provider: 'deepseek', baseUrl, model, apiKey, voiceIntentModel: model }
}

export function householdTutorExplanationConfig(profile: HouseholdDeepSeekProfile): TutorExplanationConfig {
  const { baseUrl, model, apiKey } = profile
  return { baseUrl, model, apiKey }
}

export function householdDocumentVisionSelection(profile: HouseholdDeepSeekProfile): DedicatedDocumentVision {
  const { baseUrl, model, apiKey } = profile
  return { provider: 'openai_compatible', baseUrl, model, apiKey, pageInkEnabled: true }
}

async function readOptional(path: string, limit: number): Promise<Buffer | null> {
  const before = await lstat(path).catch(error => {
    if (error.code === 'ENOENT') return null
    throw error
  })
  if (!before) return null
  if (!before.isFile() || before.nlink !== 1 || before.size > limit) throw Error()
  const handle = await open(path, constants.O_RDONLY | (constants.O_NOFOLLOW || 0))
  try {
    const held = await handle.stat()
    if (!held.isFile() || held.nlink !== 1 || held.ino !== before.ino || held.dev !== before.dev || held.size !== before.size) throw Error()
    const bytes = Buffer.alloc(held.size + 1)
    let size = 0
    while (size < bytes.length) {
      const { bytesRead } = await handle.read(bytes, size, bytes.length - size, size)
      if (!bytesRead) break
      size += bytesRead
    }
    if (size !== held.size) throw Error()
    return bytes.subarray(0, size)
  } finally { await handle.close() }
}

function decryptPackage(payload: Buffer, key: Buffer): HouseholdDeepSeekProfile {
  let plain: Buffer | undefined
  try {
    if (payload.length <= 36 || key.length !== 32 || !payload.subarray(0, 8).equals(magic)) throw Error()
    const decrypt = createDecipheriv('aes-256-gcm', key, payload.subarray(8, 20))
    decrypt.setAAD(magic)
    decrypt.setAuthTag(payload.subarray(20, 36))
    plain = Buffer.concat([decrypt.update(payload.subarray(36)), decrypt.final()])
    const json = new TextDecoder('utf-8', { fatal: true }).decode(plain)
    const value: unknown = JSON.parse(json)
    if (JSON.stringify(value) !== json) throw Error()
    return validateHouseholdDeepSeekProfile(value)
  } finally { plain?.fill(0) }
}

function decryptStored(bytes: Buffer): StoredProfile {
  const value = JSON.parse(safeStorage.decryptString(bytes))
  if (!value || typeof value !== 'object' || Object.keys(value).sort().join(',') !== 'packageSha256,profile'
      || typeof value.packageSha256 !== 'string' || !/^[a-f0-9]{64}$/.test(value.packageSha256)) throw Error()
  return { packageSha256: value.packageSha256, profile: validateHouseholdDeepSeekProfile(value.profile) }
}

async function storeProfile(path: string, value: StoredProfile): Promise<void> {
  const json = JSON.stringify(value)
  const encrypted = safeStorage.encryptString(json)
  if (!encrypted.length || encrypted.length > maxStored || JSON.stringify(decryptStored(encrypted)) !== json) throw Error()
  const temporary = path + '.' + randomUUID() + '.tmp'
  const handle = await open(temporary, 'wx', 0o600)
  try {
    try { await handle.writeFile(encrypted); await handle.sync() } finally { await handle.close() }
    const staged = await readOptional(temporary, maxStored)
    if (!staged?.equals(encrypted)) throw Error()
    await rename(temporary, path)
    if (process.platform !== 'win32') {
      const directory = await open(dirname(path), 'r')
      try { await directory.sync() } finally { await directory.close() }
    }
  } finally { await unlink(temporary).catch(() => undefined) }
}

async function loadProfile(userData: string, installedResources?: string): Promise<HouseholdDeepSeekProfile | null> {
  let key: Buffer | null = null
  try {
    const path = join(userData, householdDeepSeekProfileFile)
    const stored = await readOptional(path, maxStored)
    const payload = installedResources ? await readOptional(join(installedResources, 'household-deepseek.bin'), maxPayload) : null
    key = installedResources ? await readOptional(join(installedResources, 'household-deepseek.key'), 32) : null
    if (!stored && !payload && !key) return null
    if (!safeStorage.isEncryptionAvailable() || (process.platform === 'linux' && safeStorage.getSelectedStorageBackend?.() === 'basic_text')) throw Error()
    const packageSha256 = payload && createHash('sha256').update(payload).digest('hex')

    // Keep installer resources read-only. Other Windows accounts need to protect
    // their own copy with their own OS user key on first launch.
    if (payload && key && packageSha256) {
      const profile = decryptPackage(payload, key)
      const next = { packageSha256, profile }
      if (stored) {
        let previous: StoredProfile | undefined
        try { previous = decryptStored(stored) } catch { /* A complete authenticated package can repair this copy. */ }
        if (previous && JSON.stringify(previous) === JSON.stringify(next)) return previous.profile
      }
      await storeProfile(path, next)
      return profile
    }

    if (key || !stored) throw Error()
    const current = decryptStored(stored)
    if (payload && current.packageSha256 !== packageSha256) throw Error()
    return current.profile
  } catch {
    // Crypto, JSON, filesystem and validation errors can contain input bytes or paths.
    throw new Error('HOUSEHOLD_DEEPSEEK_PROFILE_UNAVAILABLE')
  } finally { key?.fill(0) }
}

// Serialize imports and simultaneous runtime reloads within the single-instance app.
const imports = new Map<string, Promise<void>>()

export function loadHouseholdDeepSeekProfile(userData: string, installedResources?: string): Promise<HouseholdDeepSeekProfile | null> {
  const path = resolve(userData)
  const previous = imports.get(path) ?? Promise.resolve()
  const next = previous.then(() => loadProfile(path, installedResources))
  const settled = next.then(() => undefined, () => undefined)
  imports.set(path, settled)
  void settled.then(() => { if (imports.get(path) === settled) imports.delete(path) })
  return next
}
