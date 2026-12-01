'use strict'
const path = require('node:path')
const Module = require('node:module')

// Publisher and afterPack validate against the same TypeScript as the installed app.
module.exports = function loadProjectModule(projectDir, relativePath) {
  const entry = path.join(projectDir, relativePath)
  const projectRequire = Module.createRequire(path.join(projectDir, 'package.json'))
  const { outputFiles } = projectRequire('esbuild').buildSync({
    entryPoints: [entry],
    bundle: true,
    platform: 'node',
    format: 'cjs',
    external: ['electron'],
    write: false,
    logLevel: 'silent',
  })
  const loaded = new Module(entry, module)
  loaded.filename = entry
  loaded.paths = Module._nodeModulePaths(path.dirname(entry))
  loaded._compile(outputFiles[0].text, entry)
  return loaded.exports
}
