'use strict'
const fs = require('node:fs/promises')
const path = require('node:path')
const { createCipheriv, randomBytes } = require('node:crypto')
const loadProjectModule = require('./load-project-build-module.cjs')
const project = path.resolve(__dirname, '..')
const magic = Buffer.from('HSCBOOT1')

async function createPair() {
  if (process.argv.length !== 3 || !path.isAbsolute(process.argv[2]) || process.stdin.isTTY) throw Error()
  const directory = path.resolve(process.argv[2])
  const parent = path.dirname(directory)
  if (path.relative(parent, await fs.realpath(parent)) !== '') throw Error()
  for (let current = parent; ; current = path.dirname(current)) {
    if (current === project) throw Error()
    try { await fs.lstat(path.join(current, '.git')); throw Error() }
    catch (error) { if (error.code !== 'ENOENT') throw error }
    if (path.dirname(current) === current) break
  }

  const { validateHouseholdDeepSeekProfile } = loadProjectModule(project, 'src/shared/householdDeepSeek.ts')
  const input = Buffer.alloc(4096)
  const key = randomBytes(32)
  let bytes = 0, plain, created = false
  try {
    for await (const chunk of process.stdin) {
      if (bytes + chunk.length > input.length) throw Error()
      chunk.copy(input, bytes)
      bytes += chunk.length
      chunk.fill(0)
    }
    const value = JSON.parse(new TextDecoder('utf8', { fatal: true }).decode(input.subarray(0, bytes)))
    const profile = validateHouseholdDeepSeekProfile(value)
    plain = Buffer.from(JSON.stringify(profile), 'utf8')
    if (plain.length + 36 > 4096) throw Error()
    const iv = randomBytes(12)
    const cipher = createCipheriv('aes-256-gcm', key, iv)
    cipher.setAAD(magic)
    const ciphertext = Buffer.concat([cipher.update(plain), cipher.final()])
    const envelope = Buffer.concat([magic, iv, cipher.getAuthTag(), ciphertext])
    await fs.mkdir(directory, { mode: 0o700 })
    created = true
    for (const [filename, contents] of [['household-deepseek.key', key], ['household-deepseek.bin', envelope]]) {
      const file = await fs.open(path.join(directory, filename), 'wx', 0o600)
      try { await file.writeFile(contents); await file.sync() } finally { await file.close() }
    }
  } catch (error) {
    if (created) {
      for (const file of ['household-deepseek.bin', 'household-deepseek.key']) {
        await fs.unlink(path.join(directory, file)).catch(() => {})
      }
      await fs.rmdir(directory).catch(() => {})
    }
    throw error
  } finally {
    key.fill(0)
    input.fill(0)
    plain?.fill(0)
  }
}
createPair().then(() => process.stdout.write('HOUSEHOLD_DEEPSEEK_PAIR_PREPARED\n'), () => {
  process.stderr.write('HOUSEHOLD_DEEPSEEK_PREPARE_FAILED\n')
  process.exitCode = 1
})
