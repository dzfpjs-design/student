import { useEffect, useState } from 'react'
import {
  normalizeDocumentVisionBaseUrl, validateDocumentVisionModel, type DocumentVisionSummary
} from '../../shared/documentVisionSettings'
import { requestDocumentVisionSettings } from './api'

function normalizedEndpoint(value: string): string {
  try { return normalizeDocumentVisionBaseUrl(value.trim()) } catch { return '' }
}

function validModel(value: string): boolean {
  try { validateDocumentVisionModel(value.trim()); return true } catch { return false }
}

type Provider = DocumentVisionSummary['provider']

export function DocumentVisionSettingsPanel(): React.JSX.Element {
  const [open, setOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  return <section className="document-vision-settings" aria-label="高拍仪页面补读">
    <h3>高拍仪页面补读</h3>
    <button type="button" className="secondary-button" aria-expanded={open} disabled={saving}
      onClick={() => setOpen(!open)}>{open ? '收起补读设置' : '查看补读服务与授权'}</button>
    {open && <DocumentVisionEditor onSaving={setSaving} />}
  </section>
}

function DocumentVisionEditor({ onSaving }: { onSaving: (value: boolean) => void }): React.JSX.Element {
  const [summary, setSummary] = useState<DocumentVisionSummary | null>(null)
  const [provider, setProvider] = useState<Provider>('dashscope')
  const [baseUrl, setBaseUrl] = useState('')
  const [model, setModel] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [pageInk, setPageInk] = useState(false)
  const [busy, setBusy] = useState(true)
  const [read, setRead] = useState(0)
  const [message, setMessage] = useState('')
  const [needsRead, setNeedsRead] = useState(false)

  function showSaved(value: DocumentVisionSummary): void {
    setSummary(value)
    setProvider(value.provider)
    setBaseUrl(value.baseUrl)
    setModel(value.model)
    setApiKey('')
    setPageInk(value.provider === 'openai_compatible' && value.pageInkEnabled)
  }

  useEffect(() => {
    let active = true
    setBusy(true)
    setMessage('')
    void requestDocumentVisionSettings({ action: 'get' }).then(value => {
      if (!active) return
      showSaved(value)
      setNeedsRead(false)
    }).catch(() => {
      if (!active) return
      setSummary(null)
      setNeedsRead(true)
      setMessage('未能读取配置，请在桌面客户端解锁家长中心后重试。')
    }).finally(() => { if (active) setBusy(false) })
    return () => { active = false }
  }, [read])

  const endpoint = normalizedEndpoint(baseUrl)
  const host = endpoint ? new URL(endpoint).host : ''
  const sameEndpoint = Boolean(endpoint && summary?.provider === 'openai_compatible'
    && !summary.configurationUnreadable && normalizedEndpoint(summary.baseUrl) === endpoint)
  const canKeepKey = sameEndpoint && Boolean(summary?.keyConfigured)
  const dirty = Boolean(summary && (summary.configurationUnreadable || provider !== summary.provider
    || (provider === 'openai_compatible' && (!sameEndpoint || model.trim() !== summary.model
      || pageInk !== summary.pageInkEnabled || apiKey.trim() !== ''))))
  const canSave = !busy && !needsRead && dirty && (provider === 'dashscope'
    || (Boolean(endpoint) && validModel(model) && Boolean(apiKey.trim() || canKeepKey)))

  function selectProvider(next: Provider): void {
    setProvider(next)
    setBaseUrl(next === summary?.provider ? summary.baseUrl : '')
    setModel(next === summary?.provider ? summary.model : '')
    setApiKey('')
    setPageInk(false)
    setMessage('')
  }

  async function save(): Promise<void> {
    if (!canSave) return
    onSaving(true)
    setBusy(true)
    setMessage('')
    try {
      const result = await requestDocumentVisionSettings(provider === 'dashscope'
        ? { action: 'save', provider, confirmed: true }
        : { action: 'save', provider, baseUrl: endpoint, model: model.trim(), apiKey: apiKey.trim(),
          pageInkEnabled: pageInk, confirmed: true })
      showSaved(result)
      setMessage(!result.runtimeApplied
        ? '补读设置的应用结果待核对。原服务可能仍在运行，请重启本地服务并核对设置。'
        : result.configurationUnreadable ? '本机无法读回补读设置，本次已暂停云端补读。' : '补读设置已保存并应用。')
    } catch (error) {
      const reason = error instanceof Error ? error.message : ''
      if (reason.includes('DOCUMENT_VISION_DEDICATED_KEY_REQUIRED')) {
        setMessage('请输入为此视觉服务单独签发的密钥。')
      } else if (reason.includes('DOCUMENT_VISION_KEY_INVALID')) {
        setMessage('视觉专用密钥格式无效，请重新输入。')
      } else {
        setNeedsRead(true)
        setMessage('保存结果待核对。请重新读取配置后再操作。')
      }
    } finally {
      onSaving(false)
      setApiKey('')
      setBusy(false)
    }
  }

  if (summary?.householdManaged && !needsRead) return <>
    <p>高拍仪使用家庭版模型 {summary.model}。补读时，在本机处理过的页内墨迹会发送至 {host}。</p>
    <label><input type="checkbox" checked={pageInk} disabled={busy || !summary.modelEnabled}
      onChange={event => setPageInk(event.target.checked)} />允许发送页内墨迹补读</label>
    {summary.modelEnabled ? <button type="button" className="secondary-button" disabled={!canSave} onClick={() => void save()}>保存补读设置</button>
      : <p>家庭版学习模型已暂停。</p>}
    {message && <p role="status">{message}</p>}
  </>
  return <>
    {summary && !needsRead && <>
      <p>{summary.configurationUnreadable ? '原有补读配置无法读取，云端补读已暂停。请重新配置服务或恢复阿里云。'
        : summary.provider === 'dashscope' ? (summary.dashscopeHost
          ? `当前使用阿里云百炼。补读时，${summary.dashscopeHost} 接收在本机处理过的页内墨迹。`
          : '当前使用阿里云百炼，尚未配置可用的接收地址。')
        : summary.pageInkEnabled ? `当前允许 ${new URL(summary.baseUrl).host} 接收在本机处理过的页内墨迹。`
          : '当前已暂停向兼容服务发送页内墨迹。'}</p>
      <label>补读供应商<select value={provider} disabled={busy}
        onChange={event => selectProvider(event.target.value as Provider)}>
        <option value="dashscope">阿里云百炼</option>
        <option value="openai_compatible">OpenAI 兼容服务</option>
      </select></label>
      {provider === 'openai_compatible' ? <>
        <label>视觉服务 API 地址（HTTPS）<input type="url" autoComplete="off" spellCheck={false} value={baseUrl}
          disabled={busy} onChange={event => { setBaseUrl(event.target.value); setPageInk(false); setApiKey(''); setMessage('') }} /></label>
        {baseUrl && !endpoint && <p>请填写 HTTPS 服务域名，可带 /v1。</p>}
        <label>视觉模型名称<input value={model} autoComplete="off" spellCheck={false} disabled={busy}
          onChange={event => { setModel(event.target.value); setPageInk(false); setMessage('') }} /></label>
        {model && !validModel(model) && <p>请核对服务商提供的模型名称。</p>}
        <label>视觉专用密钥<input type="password" autoComplete="new-password" value={apiKey} disabled={busy}
          placeholder={canKeepKey ? '已保存，留空保留本地址的视觉密钥' : '输入此服务的视觉专用密钥'}
          onChange={event => { setApiKey(event.target.value); setMessage('') }} /></label>
        <label className="document-vision-consent"><input type="checkbox" checked={pageInk} disabled={busy || !host}
          onChange={event => { setPageInk(event.target.checked); setMessage('') }} />
          {host ? `允许 ${host} 接收高拍仪在本机处理过的页内墨迹` : '请先填写有效地址以确认页内墨迹的接收方'}</label>
        <button type="button" className="primary-button" disabled={!canSave} onClick={() => void save()}>
          {pageInk ? '保存并允许页面补读' : '保存并暂停页面补读'}</button>
      </> : (summary.provider !== 'dashscope' || summary.configurationUnreadable) && <>
        <p>{summary.dashscopeHost
          ? `恢复后将按原有授权向 ${summary.dashscopeHost} 发送在本机处理过的页内墨迹。`
          : '尚未配置可用的阿里云接收地址，恢复后需先配置阿里云才能补读。'}</p>
        <button type="button" className="primary-button" disabled={!canSave} onClick={() => void save()}>恢复使用阿里云</button>
      </>}
    </>}
    {message && <p role="status">{message}</p>}
    {busy && <p role="status">{summary ? '正在处理补读设置…' : '正在读取补读设置…'}</p>}
    {needsRead && <button type="button" className="secondary-button" disabled={busy} onClick={() => setRead(read + 1)}>重新读取补读设置</button>}
  </>
}
