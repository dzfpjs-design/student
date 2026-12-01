import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import type { DocumentVisionCommand } from '../../shared/documentVisionSettings'

const bridge = vi.hoisted(() => ({ api: null as unknown, invoke: vi.fn() }))
vi.mock('electron', () => ({
  app: { getPath: () => '' },
  contextBridge: { exposeInMainWorld: (_: string, api: unknown) => { bridge.api = api } },
  ipcRenderer: { invoke: (...args: unknown[]) => bridge.invoke(...args) },
  safeStorage: { isEncryptionAvailable: () => true, encryptString: (value: string) => Buffer.from(value).reverse(),
    decryptString: (value: Buffer) => Buffer.from(value).reverse().toString() },
}))
import '../../preload/index'
import { handleDocumentVisionSettings } from '../../main/document-vision-settings'
import { deriveDocumentVisionEnvironment } from '../../main/document-vision-route'
import { localApi, resetRuntimeCache } from './api'
import { DocumentVisionSettingsPanel } from './DocumentVisionSettingsPanel'

it('routes a parent save through preload and the durable handler, retires the old parent token, then reopens from disk', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'hsc-document-vision-ui-'))
  let runtime = { status: 'ready', localApiUrl: 'http://127.0.0.1:13001', sessionToken: 'fixture-session-1', runtimeEpoch: 1 }
  let route: NodeJS.ProcessEnv = {}
  let notice = ''
  const onRestart = (event: Event) => { notice = (event as CustomEvent).detail.notice }
  window.addEventListener('hsc-runtime-restarted', onRestart)
  try {
    window.desktop = bridge.api as NonNullable<Window['desktop']>
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (!url.endsWith('/v1/parent/unlock')) throw Error('UNEXPECTED_NETWORK')
      return Response.json({ parent_token: 'fixture-parent' })
    }))
    bridge.invoke.mockImplementation(async (channel: string, token: string, command: DocumentVisionCommand) => {
      if (channel === 'runtime:get-config') return runtime
      if (channel !== 'document-vision:settings') throw Error('UNEXPECTED_IPC')
      return handleDocumentVisionSettings({ directory, loadAsr: async () => null,
        authorize: async () => { if (token !== 'fixture-parent') throw Error('PARENT_REQUIRED') },
        apply: async selection => {
          route = deriveDocumentVisionEnvironment(null, { selection })
          runtime = { ...runtime, localApiUrl: 'http://127.0.0.1:13002', sessionToken: 'fixture-session-2', runtimeEpoch: 2 }
          return runtime.runtimeEpoch
        } }, command)
    })
    await localApi.parentUnlock('2468', false)
    render(<DocumentVisionSettingsPanel />)
    fireEvent.click(screen.getByRole('button', { name: '查看补读服务与授权' }))
    fireEvent.change(await screen.findByRole('combobox'), { target: { value: 'openai_compatible' } })
    fireEvent.change(screen.getByLabelText('视觉服务 API 地址（HTTPS）'), { target: { value: 'https://vision.example.test' } })
    fireEvent.change(screen.getByLabelText('视觉模型名称'), { target: { value: 'fixture-model' } })
    fireEvent.change(screen.getByLabelText('视觉专用密钥'), { target: { value: 'fixture-vision-key' } })
    fireEvent.click(screen.getByRole('checkbox', { name: /允许 vision.example.test 接收/ }))
    fireEvent.click(screen.getByRole('button', { name: '保存并允许页面补读' }))
    expect(await screen.findByText('补读设置已保存并应用。')).toBeVisible()
    expect(route).toMatchObject({ HSC_DOCUMENT_VISION_PROVIDER: 'openai_compatible', HSC_DOCUMENT_VISION_BASE_URL: 'https://vision.example.test/v1',
      HSC_DOCUMENT_VISION_MODEL: 'fixture-model', HSC_DOCUMENT_VISION_API_KEY: 'fixture-vision-key', HSC_DOCUMENT_VISION_ENABLED: '1' })
    expect(notice).toContain('高拍仪补读服务配置已保存并应用')
    cleanup()
    render(<DocumentVisionSettingsPanel />)
    fireEvent.click(screen.getByRole('button', { name: '查看补读服务与授权' }))
    expect(await screen.findByText(/解锁家长中心后重试/)).toBeVisible()
    await localApi.parentUnlock('2468', false)
    fireEvent.click(screen.getByRole('button', { name: '重新读取补读设置' }))
    await screen.findByText(/当前允许 vision.example.test 接收/)
    expect(screen.getByLabelText('视觉服务 API 地址（HTTPS）')).toHaveValue('https://vision.example.test/v1')
    expect(screen.getByLabelText('视觉模型名称')).toHaveValue('fixture-model')
    expect(screen.getByLabelText('视觉专用密钥')).toHaveValue('')
    expect(screen.getByRole('checkbox')).toBeChecked()
  } finally {
    cleanup()
    window.removeEventListener('hsc-runtime-restarted', onRestart)
    resetRuntimeCache()
    vi.unstubAllGlobals()
    bridge.invoke.mockReset()
    delete window.desktop
    await rm(directory, { recursive: true, force: true })
  }
})
