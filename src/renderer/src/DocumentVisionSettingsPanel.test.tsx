import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { DocumentVisionSummary } from '../../shared/documentVisionSettings'
import { DocumentVisionSettingsPanel } from './DocumentVisionSettingsPanel'

const port = vi.hoisted(() => vi.fn())
vi.mock('./api', () => ({ requestDocumentVisionSettings: port }))
const original: DocumentVisionSummary = { provider: 'dashscope', baseUrl: '', model: '', keyConfigured: false,
  pageInkEnabled: false, dashscopeHost: 'previous.example.test' }
const custom: DocumentVisionSummary = { ...original, provider: 'openai_compatible', baseUrl: 'https://vision.example.test/v1',
  model: 'fixture-model', keyConfigured: true, pageInkEnabled: true }

beforeEach(() => port.mockReset())
afterEach(cleanup)

async function open(value: DocumentVisionSummary): Promise<void> {
  port.mockResolvedValueOnce(value)
  render(<DocumentVisionSettingsPanel />)
  expect(port).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '查看补读服务与授权' }))
  await screen.findByRole('combobox', { name: '补读供应商' })
}

function change(label: string, value: string): void {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

it('a parent can select a destination, explicitly allow only its page ink, then see the saved route', async () => {
  await open(original)
  expect(screen.getByText(/previous.example.test 接收在本机处理过的页内墨迹/)).toBeVisible()
  change('补读供应商', 'openai_compatible')
  change('视觉服务 API 地址（HTTPS）', 'http://vision.example.test')
  expect(screen.getByRole('checkbox')).toBeDisabled()
  change('视觉服务 API 地址（HTTPS）', 'https://vision.example.test')
  change('视觉模型名称', custom.model)
  change('视觉专用密钥', 'fixture-only-visual-key')
  const consent = screen.getByRole('checkbox', { name: /允许 vision.example.test 接收/ })
  expect(consent).not.toBeChecked()
  fireEvent.click(consent)
  port.mockResolvedValueOnce({ ...custom, runtimeApplied: true })
  fireEvent.click(screen.getByRole('button', { name: '保存并允许页面补读' }))
  expect(await screen.findByText('补读设置已保存并应用。')).toBeVisible()
  expect(port).toHaveBeenLastCalledWith({ action: 'save', provider: 'openai_compatible',
    baseUrl: custom.baseUrl, model: custom.model, apiKey: 'fixture-only-visual-key', pageInkEnabled: true, confirmed: true })
  expect(screen.getByLabelText('视觉专用密钥')).toHaveValue('')
  expect(screen.getByText(/当前允许 vision.example.test 接收/)).toBeVisible()
})

it('changing address drops typed and saved credentials and clears the previous consent; changing model also clears consent', async () => {
  await open(custom)
  const consent = screen.getByRole('checkbox')
  expect(consent).toBeChecked()
  expect(screen.getByLabelText('视觉专用密钥')).toHaveValue('')
  change('视觉模型名称', 'alternate-fixture-model')
  expect(consent).not.toBeChecked()
  fireEvent.click(consent)
  change('视觉专用密钥', 'draft-only-visual-key')
  change('视觉服务 API 地址（HTTPS）', 'https://second.example.test/v1')
  expect(screen.getByLabelText('视觉专用密钥')).toHaveValue('')
  expect(consent).not.toBeChecked()
  fireEvent.click(consent)
  expect(screen.getByRole('button', { name: '保存并允许页面补读' })).toBeDisabled()
  expect(port).toHaveBeenCalledTimes(1)
})

it('can pause an existing recipient without re-entering its key and explicitly restore the original route', async () => {
  await open(custom)
  fireEvent.click(screen.getByRole('checkbox'))
  port.mockResolvedValueOnce({ ...custom, pageInkEnabled: false, runtimeApplied: true })
  fireEvent.click(screen.getByRole('button', { name: '保存并暂停页面补读' }))
  expect(await screen.findByText('当前已暂停向兼容服务发送页内墨迹。')).toBeVisible()
  expect(port).toHaveBeenLastCalledWith({ action: 'save', provider: 'openai_compatible', baseUrl: custom.baseUrl,
    model: custom.model, apiKey: '', pageInkEnabled: false, confirmed: true })
  change('补读供应商', 'dashscope')
  expect(screen.getByText(/恢复后将按原有授权向 previous.example.test/)).toBeVisible()
  expect(port).toHaveBeenCalledTimes(2)
  port.mockResolvedValueOnce({ ...original, runtimeApplied: true })
  fireEvent.click(screen.getByRole('button', { name: '恢复使用阿里云' }))
  expect(await screen.findByText(/当前使用阿里云百炼/)).toBeVisible()
  expect(port).toHaveBeenLastCalledWith({ action: 'save', provider: 'dashscope', confirmed: true })
})

it('reads back after an uncertain save and can recover an unreadable configuration', async () => {
  await open(custom)
  change('补读供应商', 'dashscope')
  port.mockRejectedValueOnce(Error('UNCERTAIN_RESULT'))
  fireEvent.click(screen.getByRole('button', { name: '恢复使用阿里云' }))
  expect(await screen.findByText(/保存结果待核对/)).toBeVisible()
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
  port.mockResolvedValueOnce({ ...original, configurationUnreadable: true })
  fireEvent.click(screen.getByRole('button', { name: '重新读取补读设置' }))
  expect(await screen.findByText(/原有补读配置无法读取/)).toBeVisible()
  expect(screen.getByRole('button', { name: '恢复使用阿里云' })).toBeEnabled()
  expect(port).toHaveBeenCalledTimes(3)
})

it('lets a parent pause household page transmission while keeping the assigned model', async () => {
  port.mockResolvedValueOnce({...custom, householdManaged:true, modelEnabled:true})
  render(<DocumentVisionSettingsPanel />)
  fireEvent.click(screen.getByRole('button',{name:'查看补读服务与授权'}))
  fireEvent.click(await screen.findByRole('checkbox',{name:'允许发送页内墨迹补读'}))
  expect(screen.queryByRole('combobox',{name:'补读供应商'})).toBeNull()
  port.mockResolvedValueOnce({...custom, householdManaged:true, modelEnabled:true, pageInkEnabled:false, runtimeApplied:true})
  fireEvent.click(screen.getByRole('button',{name:'保存补读设置'}))
  await screen.findByText('补读设置已保存并应用。')
  expect(port).toHaveBeenLastCalledWith({action:'save',provider:'openai_compatible',baseUrl:custom.baseUrl,model:custom.model,
    apiKey:'',pageInkEnabled:false,confirmed:true})
})
