import { describe, expect, it } from 'vitest'
import { isPrimaryRendererUrl, resolvePrimaryRendererUrl, runtimeWebPreferences } from './window-config'

describe('runtimeWebPreferences', () => {
  it('keeps camera observation and qualification running while the window is backgrounded', () => {
    expect(runtimeWebPreferences.backgroundThrottling).toBe(false)
    expect(runtimeWebPreferences).toMatchObject({
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
    })
  })
})

describe('native parent settings trusted page', () => {
  const file = '/synthetic/App Resources/renderer/index.html'
  const url = 'file:///synthetic/App%20Resources/renderer/index.html'
  it('accepts the exact bundle entry in development without a server and in packaged builds', () => {
    for (const expected of [resolvePrimaryRendererUrl(false, undefined, file), resolvePrimaryRendererUrl(true, 'https://dev.example.test/', file)]) {
      expect(expected).toBe(url)
      expect(isPrimaryRendererUrl(url + '#parent', expected)).toBe(true)
      for (const other of [url + '?other=1', url + '.old', 'file:///tmp/renderer/index.html', 'file://remote.invalid/synthetic/App%20Resources/renderer/index.html']) {
        expect(isPrimaryRendererUrl(other, expected)).toBe(false)
      }
    }
  })
  it('checks the selected development URL including its origin, path, credentials and query', () => {
    const expected = resolvePrimaryRendererUrl(false, 'http://127.0.0.1:4173/parent?dev=1', file)
    expect(isPrimaryRendererUrl(expected + '#parent', expected)).toBe(true)
    for (const other of [expected + '0', expected.replace(':4173', ':4174'), expected.replace('/parent', '/child'), expected.replace('127.', 'user@127.'), url]) {
      expect(isPrimaryRendererUrl(other, expected)).toBe(false)
    }
  })
})
