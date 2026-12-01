'use strict'
const fs = require('node:fs')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const { createHash } = require('node:crypto')
const { expectedDigests, sevenZip, verifyResources, verifyInstaller } = require('./verify-household-deepseek-package.cjs')
const project = fs.realpathSync(path.resolve(__dirname, '..'))

async function pack() {
  if (process.argv.length !== 3 || process.platform !== 'win32' || !path.isAbsolute(process.argv[2])) throw Error('ARGUMENT_OR_PLATFORM')
  const initialDigests = expectedDigests()
  const formats = spawnSync(sevenZip(), ['i'], { encoding: 'utf8', windowsHide: true })
  if (formats.status !== 0 || !/\bNsis\b/i.test(formats.stdout)) throw Error('FULL_7ZIP_REQUIRED')
  const output = path.resolve(process.argv[2])
  const parent = fs.realpathSync(path.dirname(output))
  if (parent.toLowerCase() !== path.dirname(output).toLowerCase()) throw Error('OUTPUT_MUST_BE_CANONICAL')
  for (let dir = parent; ; dir = path.dirname(dir)) {
    if (dir.toLowerCase() === project.toLowerCase() || fs.existsSync(path.join(dir, '.git'))) throw Error('OUTPUT_INSIDE_SOURCE')
    if (dir === path.dirname(dir)) break
  }
  // Use a new directory. Previous installers cannot pass the checks on a retry.
  fs.mkdirSync(output, { mode: 0o700 })
  const build = path.join(output, 'build')
  const npm = process.env.npm_execpath
  if (!npm || !path.isAbsolute(npm)) throw Error('NPM_ENTRY_REQUIRED')
  const result = spawnSync(process.execPath, [npm, 'run', 'pack:win', '--', '--x64', '--publish', 'never',
    '--config.directories.output=' + build], { cwd: project, stdio: 'inherit' })
  if (result.error || result.status !== 0) throw Error('WINDOWS_PACK_FAILED')
  verifyResources(path.join(build, 'win-unpacked', 'resources'))
  const installers = fs.readdirSync(build, { withFileTypes: true }).filter(f => f.isFile() && f.name.toLowerCase().endsWith('.exe'))
  if (installers.length !== 1) throw Error('INSTALLER_COUNT')
  const name = installers[0].name, installer = path.join(build, name)
  verifyInstaller(installer)
  if (expectedDigests().some((digest, index) => digest !== initialDigests[index])) throw Error('PUBLISHER_INPUT_CHANGED')
  const hash = createHash('sha256')
  for await (const chunk of fs.createReadStream(installer)) hash.update(chunk)
  fs.renameSync(installer, path.join(output, name))
  fs.writeFileSync(path.join(output, 'SHA256SUMS.txt'), hash.digest('hex') + '  ' + name + '\n', { flag: 'wx', mode: 0o600 })
  process.stdout.write('HOUSEHOLD_WINDOWS_INSTALLER_VERIFIED\n')
}
pack().catch(error => {
  const codes = ['ARGUMENT_OR_PLATFORM', 'FULL_7ZIP_REQUIRED', 'OUTPUT_MUST_BE_CANONICAL', 'OUTPUT_INSIDE_SOURCE',
    'NPM_ENTRY_REQUIRED', 'PUBLISHER_INPUT_CHANGED', 'WINDOWS_PACK_FAILED', 'INSTALLER_COUNT', 'HOUSEHOLD_DEEPSEEK_PACKAGE_CHECK_FAILED']
  process.stderr.write('HOUSEHOLD_WINDOWS_BUILD_FAILED ' + (codes.includes(error.message) ? error.message : 'PRIVATE_INPUT_OR_OUTPUT') + '\n')
  process.exitCode = 1
})
