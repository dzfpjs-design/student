'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { spawnSync } = require('node:child_process')
const { randomBytes, createDecipheriv } = require('node:crypto')
const project = path.resolve(__dirname, '..')
const entry = path.join(project, 'scripts/seal-household-deepseek.cjs')
const verifier = path.join(project, 'scripts/verify-household-deepseek-package.cjs')
const packageMetadata = require('../package.json')
const hook = path.join(project, packageMetadata.build.afterPack)

function fixture(t) {
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'hsc-private-test-')))
  t.after(() => fs.rmSync(root, { recursive: true, force: true }))
  const stage = path.join(root, 'stage'), out = path.join(root, 'win-unpacked'), resources = path.join(out, 'resources')
  fs.mkdirSync(path.join(resources, 'local-agent'), { recursive: true })
  fs.writeFileSync(path.join(resources, 'local-agent/home-study-local-agent.exe'), 'synthetic')
  fs.writeFileSync(path.join(resources, 'app.asar'), 'synthetic')
  const env = { ...process.env }
  for (const name of ['HSC_PRIVATE_BUILD', 'HSC_PRIVATE_BUILD_RESOURCES_DIR', 'HSC_TUTOR_EXPLANATION_BUILD_RESOURCES_DIR', 'HSC_HOUSEHOLD_DEEPSEEK_BUILD_RESOURCES_DIR']) delete env[name]
  const profile = { version: 1, baseUrl: 'https://example.org/v1', model: 'deepseek-synthetic', apiKey: randomBytes(32).toString('hex') }
  return { root, stage, out, resources, profile, env, privateEnv: { ...env, HSC_PRIVATE_BUILD: '1', HSC_HOUSEHOLD_DEEPSEEK_BUILD_RESOURCES_DIR: stage } }
}
function runNode(args, env, input) {
  return spawnSync(process.execPath, args, { input, env, encoding: 'utf8' })
}
function seal(f, profile = f.profile, stage = f.stage) {
  const result = runNode([entry, stage], f.env, JSON.stringify(profile))
  assert.ok(!result.stdout.includes(f.profile.apiKey) && !result.stderr.includes(f.profile.apiKey))
  return result.status
}
function afterPack(f, env = f.privateEnv) {
  const context = { electronPlatformName: 'win32', appOutDir: f.out, packager: { projectDir: project, appInfo: { version: '0.1.1' } } }
  return runNode(['-e', 'require(process.argv[1])(JSON.parse(process.argv[2])).catch(()=>process.exitCode=1)', hook, JSON.stringify(context)], env).status
}

test('publisher, actual afterPack hook and installed-file check agree byte for byte', t => {
  const f = fixture(t)
  assert.equal(seal(f), 0)
  assert.notEqual(seal(f), 0)
  const bytes = fs.readFileSync(path.join(f.stage, 'household-deepseek.bin'))
  const key = fs.readFileSync(path.join(f.stage, 'household-deepseek.key'))
  assert.equal(bytes.subarray(0, 8).toString(), 'HSCBOOT1')
  assert.ok(!bytes.includes(f.profile.apiKey))
  const dec = createDecipheriv('aes-256-gcm', key, bytes.subarray(8, 20))
  dec.setAAD(bytes.subarray(0, 8))
  dec.setAuthTag(bytes.subarray(20, 36))
  assert.equal(Buffer.concat([dec.update(bytes.subarray(36)), dec.final()]).toString(), JSON.stringify(f.profile))
  assert.equal(afterPack(f), 0)
  assert.equal(runNode([verifier, '--resources', f.resources], f.privateEnv).status, 0)
  fs.writeFileSync(path.join(f.resources, 'household-deepseek.key'), randomBytes(32))
  assert.notEqual(runNode([verifier, '--resources', f.resources], f.privateEnv).status, 0)
  assert.notEqual(runNode([verifier, '--resources', f.resources], f.env).status, 0)
})

test('generic build excludes the pair; private mode, shape, stage and authenticated contents are enforced', t => {
  const f = fixture(t)
  assert.equal(afterPack(f, f.env), 0)
  assert.equal(fs.existsSync(path.join(f.resources, 'household-deepseek.bin')), false)
  fs.unlinkSync(path.join(f.resources, 'release-info.json'))
  assert.notEqual(seal(f, { ...f.profile, baseUrl: 'http://example.org/v1' }), 0)
  assert.equal(fs.existsSync(f.stage), false)
  assert.notEqual(seal(f, f.profile, path.join(project, 'build', 'synthetic-sealer-must-refuse')), 0)
  assert.equal(seal(f), 0)
  assert.notEqual(afterPack(f, { ...f.env, HSC_HOUSEHOLD_DEEPSEEK_BUILD_RESOURCES_DIR: f.stage }), 0)
  fs.writeFileSync(path.join(f.stage, 'household-deepseek.key'), randomBytes(32))
  assert.notEqual(afterPack(f), 0)
  assert.equal(fs.readdirSync(f.resources).length, 2)
})

test('scan a real x64 NSIS container and detect replacement of its publisher input', { skip: !process.env.HSC_TEST_MAKENSIS || !process.env.HSC_NSIS_7ZIP_PATH }, t => {
  const f = fixture(t)
  assert.equal(seal(f), 0)
  assert.equal(afterPack(f), 0)
  const archive = path.join(f.root, 'app-64.7z'), installer = path.join(f.root, 'fixture.exe')
  const seven = spawnSync(f.env.HSC_NSIS_7ZIP_PATH, ['a', '-t7z', archive, 'resources'], { cwd: f.out, stdio: 'ignore' })
  assert.equal(seven.status, 0)
  const script = path.join(f.root, 'test.nsi')
  // Match electron-builder's x64 payload member in extractAppPackage.nsh.
  fs.writeFileSync(script, ['Name "Synthetic"', 'RequestExecutionLevel user', 'OutFile "' + installer + '"', 'Section',
    'InitPluginsDir', 'File "/oname=$PLUGINSDIR\\app-64.7z" "' + archive + '"', 'SectionEnd'].join('\n'))
  const built = spawnSync(f.env.HSC_TEST_MAKENSIS, [process.platform === 'win32' ? '/V0' : '-V0', script], { stdio: 'ignore', env: f.env })
  assert.equal(built.status, 0)
  assert.equal(runNode([verifier, '--installer', installer], f.privateEnv).status, 0)
  fs.writeFileSync(path.join(f.stage, 'household-deepseek.key'), randomBytes(32))
  assert.notEqual(runNode([verifier, '--installer', installer], f.privateEnv).status, 0)
})
