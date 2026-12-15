import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { requestParentLocal } from './api'

type Reading = {
  revision_id: string; source_key: string; created_at: string; figure: string
  lines: string[]; parts: { number: number; lines: string[] }[]
  wording: string; numbers: string; version: number; correction: string | null
}
type Scope = { child_id: string; session_id: string }
type Batch = Scope & { items: Reading[]; before: string | null }
type Receipt = Scope & { item: Reading }
type Props = {
  childId: string; session: string; base: string; request: typeof requestParentLocal
  actionId: (child: string, payload: object) => Promise<string>
}
const clock = (r: Reading) => new Date(r.created_at).toLocaleString('zh-CN', {
  month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false
})
const original = (r: Reading) => [...r.lines, ...r.parts.flatMap(p => p.lines)].join('\n')
const validLines = (lines: string[]) => Array.isArray(lines) && lines.length && lines.every(s => typeof s === 'string' && s.trim())
function valid(r: Reading) {
  return r && typeof r.figure === 'string' && /^图\d{1,3}(?:-\d{1,3})?$/.test(r.figure) &&
    [r.source_key, r.wording, r.numbers].every(s => typeof s === 'string' && /^[a-f0-9]{64}$/.test(s)) &&
    typeof r.revision_id === 'string' && !!r.revision_id && Number.isFinite(Date.parse(r.created_at)) &&
    Number.isInteger(r.version) && r.version >= 0 && (r.correction === null || typeof r.correction === 'string') &&
    validLines(r.lines) && Array.isArray(r.parts) && r.parts.every((p, i) => p?.number === i+1 && validLines(p.lines))
}

function figureIndex(rows: Reading[]) {
  const figures = new Map<string, Reading[]>()
  for (const row of rows) {
    const existing = figures.get(row.figure)
    if (existing) existing.push(row)
    else figures.set(row.figure, [row])
  }
  return Array.from(figures, ([figure, frames]) => {
    const variants = new Map<string, Map<string, Reading>>()
    for (const frame of frames) {
      const options = variants.get(frame.wording) ?? new Map<string, Reading>()
      if (!options.has(frame.numbers)) options.set(frame.numbers, frame)
      variants.set(frame.wording, options)
    }
    const conflicts = frames.filter(f => (variants.get(f.wording)?.size ?? 0) > 1)
    const first = frames.find(r => r.correction) ?? conflicts[0] ?? frames[0]
    return { figure, frames, variants, first, conflict: !!conflicts.length, corrected: frames.some(r => r.correction) }
  }).sort((a, b) => a.figure.localeCompare(b.figure, 'zh-CN', { numeric: true }))
}

// Compare tokens in the same prompt or the same subquestion. Preserve the
// actual source characters; the highlighted value is never a proposed answer.
function highlight(text: string, other?: string) {
  if (!other || other === text) return text
  const numbers = /(\d+(?:\.\d+)?|[+÷×−*/=<>≤≥%\-])/g
  const tokens = text.split(numbers), against = other.split(numbers)
  const a = tokens.filter((_, i) => i%2), b = against.filter((_, i) => i%2)
  let start = 0, end = a.length, tail = b.length
  while (start < end && start < tail && a[start] === b[start]) start++
  while (end > start && tail > start && a[end-1] === b[tail-1]) { end--; tail-- }
  return tokens.map((token, i) => {
    const position = (i-1)/2
    if (i%2 && position >= start && position < end && (a.length !== b.length || token !== b[position]))
      return <mark key={i}>{token}</mark>
    return token
  })
}

function OriginalReading({ reading, label, comparison }: { reading: Reading; label: string; comparison?: Reading }) {
  return <div className="worksheet-original">
    <small>{label} · {clock(reading)}</small>
    <div>{highlight(reading.lines.join('\n'), comparison?.lines.join('\n'))}</div>
    {reading.parts.map((p, i) => <div key={p.number}>{highlight(p.lines.join('\n'), comparison?.parts[i]?.lines.join('\n'))}</div>)}
  </div>
}

function Reader({ base, childId, session, request, actionId, onBusy }: Props & { onBusy: (busy: boolean) => void }) {
  const [rows, setRows] = useState<Reading[]>()
  const [failed, setFailed] = useState(false)
  const [revision, retry] = useState(0)
  const [key, select] = useState('')
  const [otherKey, compare] = useState('')
  const [draft, setDraft] = useState<string>()
  const [saving, setSaving] = useState(false)
  const active = useRef<AbortController | null>(null)
  useLayoutEffect(() => () => active.current?.abort(), [])
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const path = base + '/worksheet-readings'
  useEffect(() => {
    const controller = new AbortController()
    const load = async () => {
      const cursors = new Set<string>()
      const items = new Map<string, Reading>()
      let before: string | null = null
      do {
        const query = new URLSearchParams({ session_id:session })
        if (before) query.set('before', before)
        const batch: Batch = await request<Batch>(path + '?' + query, {cache:'no-store', signal:controller.signal})
        if (controller.signal.aborted) return
        if (batch.child_id !== childId || batch.session_id !== session || !Array.isArray(batch.items)) throw Error()
        for (const row of batch.items) {
          if (!valid(row) || items.has(row.source_key)) throw Error()
          items.set(row.source_key, row)
        }
        before = batch.before
        if (before !== null) {
          if (!before || typeof before !== 'string' || cursors.has(before)) throw Error()
          cursors.add(before)
        }
      } while (before)
      setRows(Array.from(items.values()))
    }
    void load().catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [path, request, childId, session, revision])

  const index = useMemo(() => figureIndex(rows ?? []), [rows])
  const selected = rows?.find(r => r.source_key === key) ?? (index.find(i => i.conflict) ?? index[0])?.first
  const group = index.find(i => i.figure === selected?.figure)
  const options = selected ? [...(group?.variants.get(selected.wording)?.values() ?? [])].filter(r => r.numbers !== selected.numbers) : []
  const other = options.find(r => r.source_key === otherKey) ?? options[0]
  const editing = draft !== undefined
  useLayoutEffect(() => onBusy(editing || saving), [editing, saving, onBusy])
  function navigate(next: string) {
    select(next); compare(''); setNotice(''); setError('')
  }
  function refresh() {
    setRows(undefined); setFailed(false); setError(''); setNotice(''); compare(''); retry(n => n+1)
  }
  async function submit(row: Reading, action: 'save' | 'revoke') {
    if (active.current) return
    const controller = new AbortController()
    active.current = controller
    setSaving(true); setError(''); setNotice('')
    try {
      const text = action === 'save' ? draft?.trim() : undefined
      const body = {session_id:session, revision_id:row.revision_id, source_key:row.source_key,
        expected_version:row.version, action, text}
      const client_action_id = await actionId(childId, body)
      if (controller.signal.aborted) return
      const receipt = await request<Receipt>(path, {method:'POST', signal:controller.signal, body:JSON.stringify({...body, client_action_id})})
      if (controller.signal.aborted) return
      const saved = receipt.item
      if (receipt.child_id !== childId || receipt.session_id !== session || !valid(saved) ||
          saved.revision_id !== row.revision_id || saved.source_key !== row.source_key || saved.version !== row.version+1 ||
          saved.correction !== (text ?? null) || original(saved) !== original(row)) throw Error()
      setRows(previous => previous?.map(r => r.source_key === saved.source_key ? saved : r))
      select(row.source_key); setDraft(undefined)
      setNotice(action === 'save' ? '已保存这张纸面的更正。' : '更正已撤销，原始读数保留。')
    } catch (e) {
      if (controller.signal.aborted) return
      const status = (e as {status?: number})?.status
      setError(status === 409 || status === 404 ? '原记录有变化，请退出编辑并刷新后核对。' :
        '未确认保存结果，请重试或刷新核对。')
    } finally {
      active.current = null
      if (!controller.signal.aborted) setSaving(false)
    }
  }

  if (failed) return <div role="alert">这次作业没有读完。<button type="button" onClick={refresh}>重试读取</button></div>
  if (!rows) return <p role="status">正在逐页核对本次作业…</p>
  if (!selected || !group) return <div>没有同时读清图号和题干的纸页。仍可在下方查看原始记录。
    <button type="button" className="secondary-button" onClick={refresh}>重新查找</button></div>
  return <div className="worksheet-reader-body">
    <div className="worksheet-reader-bar">
      <strong>{index.length} 个图号 · {index.filter(i => i.conflict).length} 个有不同读数</strong>
      <button type="button" className="secondary-button" onClick={refresh} disabled={saving || editing}>刷新读数</button>
    </div>
    <div className="assisted-page-actions" role="group" aria-label="整次作业图号">
      {index.map(i => <button key={i.figure} type="button" className="secondary-button"
        disabled={editing || saving} aria-pressed={i===group} onClick={() => navigate(i.first.source_key)}>
        {i.figure}{i.conflict && ' · 有分歧'}{i.corrected && ' · 有更正'}</button>)}
    </div>
    <small>图号可能重复，请对照原卷。每条记录只显示一次拍摄的文字。</small>
    <div className="assisted-page-fields">
      <label>当前记录<select disabled={editing || saving} value={selected.source_key} onChange={e => navigate(e.target.value)}>
        {group.frames.map((r, i) => <option key={r.source_key} value={r.source_key}>
          {clock(r)} · 第 {group.frames.length-i} 次{r.correction ? ' · 已更正' : ''}</option>)}
      </select></label>
      {other && <label>对照读数<select value={other.source_key} onChange={e => compare(e.target.value)}>
        {options.map((r, i) => <option key={r.source_key} value={r.source_key}>{clock(r)} · 对照 {i+1}</option>)}
      </select></label>}
    </div>
    {other && <div className="worksheet-notice">相似题干有 {options.length+1} 种数字或符号读法，请核对原卷。</div>}
    <div className="worksheet-comparison">
      <OriginalReading reading={selected} label="当前原文" comparison={other}/>
      {other && <OriginalReading reading={other} label="另一条原文" comparison={selected}/>}
    </div>
    {selected.correction && <div className="worksheet-corrected"><strong>家长更正</strong><div>{selected.correction}</div></div>}
    {editing && <label>按原卷更正当前题干和小问
      <textarea rows={5} maxLength={1500} disabled={saving} value={draft} onChange={e => setDraft(e.target.value)}/>
    </label>}
    <small>更正只保存在本机这条记录里。原始识别文字保留，不会自动判题或入本。</small>
    <div className="assisted-page-actions">
      {editing ? <>
        <button className="primary-button" type="button" disabled={saving || !draft?.trim() || draft.length>1500}
          onClick={() => void submit(selected, 'save')}>{saving ? '保存中…' : '保存更正'}</button>
        <button type="button" className="secondary-button" disabled={saving}
          onClick={() => { setDraft(undefined); setError('') }}>取消编辑</button>
      </> : <>
        <button type="button" className="secondary-button" disabled={saving} onClick={() => {
          setNotice(''); setError(''); setDraft(selected.correction ?? original(selected))
        }}>{selected.correction ? '修改更正' : '更正题面'}</button>
        {selected.correction && <button type="button" className="secondary-button" disabled={saving}
          onClick={() => void submit(selected, 'revoke')}>{saving ? '撤销中…' : '撤销更正'}</button>}
      </>}
    </div>
    {notice && <div role="status">{notice}</div>}
    {error && <div role="alert">{error}</div>}
  </div>
}

export function ParentWorksheetReadings({ onLockedSession, ...props }: Props & { onLockedSession?: (session?: string) => void }) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  useLayoutEffect(() => {
    if (!busy) return
    onLockedSession?.(props.session)
    return () => onLockedSession?.(undefined)
  }, [busy, onLockedSession, props.session])
  const id = useId()
  return <section className="worksheet-reader">
    <button type="button" className="secondary-button" aria-controls={id} aria-expanded={open}
      disabled={busy} onClick={() => setOpen(!open)}>{open ? '收起整次作业对照' : '按图号核对整次作业'}</button>
    {busy && <small>更正处理完或取消编辑后，可收起或切换作业。</small>}
    <div id={id}>{open && <Reader {...props} onBusy={setBusy}/>}</div>
  </section>
}
