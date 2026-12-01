'use strict'
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { createHash } = require('node:crypto')
const { spawnSync } = require('node:child_process')

const files = ['household-deepseek.bin', 'household-deepseek.key']
const digest = bytes => createHash('sha256').update(bytes).digest('hex')
const fail = () => { throw Error('HOUSEHOLD_DEEPSEEK_PACKAGE_CHECK_FAILED') }

function fileDigest(filename) {
  const stat = fs.lstatSync(filename)
  if (!stat.isFile() || stat.isSymbolicLink() || stat.nlink !== 1 || stat.size > 4096) fail()
  const bytes = fs.readFileSync(filename)
  try { return digest(bytes) } finally { bytes.fill(0) }
}

function expectedDigests() {
  const dir = process.env.HSC_HOUSEHOLD_DEEPSEEK_BUILD_RESOURCES_DIR
  if (process.env.HSC_PRIVATE_BUILD !== '1' || !dir || !path.isAbsolute(dir)
      || path.relative(fs.realpathSync(dir), path.resolve(dir)) !== '') fail()
  const names = fs.readdirSync(dir).sort()
  if (JSON.stringify(names) !== JSON.stringify(files)) fail()
  return files.map(name => fileDigest(path.join(dir, name)))
}

function verifyResources(dir) {
  if (!fs.lstatSync(dir).isDirectory()) fail()
  if (!process.env.HSC_HOUSEHOLD_DEEPSEEK_BUILD_RESOURCES_DIR) {
    for (const name of files) {
      try { fs.lstatSync(path.join(dir, name)); fail() }
      catch (error) { if (error.code !== 'ENOENT') throw error }
    }
    return
  }
  const expected = expectedDigests()
  for (const [index, name] of files.entries()) {
    if (fileDigest(path.join(dir, name)) !== expected[index]) fail()
  }
}

function runSeven(binary, args, stdout = 'pipe') {
  const child = spawnSync(binary, args, {
    stdio: ['ignore', stdout, 'ignore'], windowsHide: true, timeout: 15 * 60_000,
    maxBuffer: args[0] === 'l' ? 1024 * 1024 : 8192,
  })
  if (child.error || child.status !== 0) fail()
  return child.stdout
}

function sevenZip() {
  const supplied = process.env.HSC_NSIS_7ZIP_PATH
  if (supplied) {
    if (!path.isAbsolute(supplied) || !fs.statSync(supplied).isFile()) fail()
    return supplied
  }
  return process.platform === 'win32'
    ? path.join(process.env.ProgramFiles || 'C:\\Program Files', '7-Zip', '7z.exe') : '7zz'
}

// Check the final NSIS executable, including a build using --prepackaged which
// can bypass the normal afterPack hook. Extract only the two selected files.
function verifyInstaller(installer) {
  const expected = expectedDigests()
  const binary = sevenZip()
  const listing = runSeven(binary, ['l', '-tNsis', '-slt', '-ba', '-sccUTF-8', '--', path.resolve(installer)]).toString('utf8')
  const matches = listing.split(/\r?\n/).filter(line => line.startsWith('Path = '))
    .map(line => line.slice(7)).filter(name => /^(?:\$PLUGINSDIR[\\/])?app-64\.7z$/i.test(name))
  if (matches.length !== 1) fail()
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'hsc-nsis-check-'))
  const archive = path.join(temp, 'application.7z')
  try {
    const fd = fs.openSync(archive, 'wx', 0o600)
    try { runSeven(binary, ['x', '-tNsis', '-so', '-bd', '-bsp0', '--', path.resolve(installer), matches[0]], fd) }
    finally { fs.closeSync(fd) }
    for (const [index, name] of files.entries()) {
      const bytes = runSeven(binary, ['x', '-so', '-bd', '-bsp0', '--', archive, 'resources/' + name])
      try { if (!bytes.length || digest(bytes) !== expected[index]) fail() }
      finally { bytes.fill(0) }
    }
  } finally { fs.rmSync(temp, { recursive: true, force: true }) }
}
module.exports = { expectedDigests, verifyResources, verifyInstaller, sevenZip }
if (require.main === module) {
  try {
    if (process.argv.length !== 4) fail()
    if (process.argv[2] === '--installer') verifyInstaller(process.argv[3])
    else if (process.argv[2] === '--resources') verifyResources(process.argv[3])
    else fail()
    process.stdout.write('HOUSEHOLD_DEEPSEEK_PACKAGE_CHECK_PASSED\n')
  } catch {
    process.stderr.write('HOUSEHOLD_DEEPSEEK_PACKAGE_CHECK_FAILED\n')
    process.exitCode = 1
  }
}
