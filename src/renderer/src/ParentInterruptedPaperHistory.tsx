import { useEffect, useId, useState } from 'react'
import type { requestParentLocal } from './api'

type Props = { base: string; childId: string; request: typeof requestParentLocal }
type Reading = {
  history_id: string; created_at: string; text: string; quality_warning: boolean
  review_only: true; history_reason: 'interrupted'
}
type History = { child_id: string; items: Reading[]; next_before: string | null }
const beijing = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hourCycle: 'h23', hour: '2-digit', minute: '2-digit', second: '2-digit'
})

function validHistory(data: History, childId: string, cursors: string[]) {
  if (data?.child_id !== childId || !Array.isArray(data.items) || data.items.length > 10) return false
  const next = data.next_before
  if (next !== null && (typeof next !== 'string' || !next.trim() || next.length > 64
      || cursors.includes(next) || !data.items.length)) return false
  const ids = new Set<string>()
  for (const item of data.items) {
    if (!item || item.review_only !== true || item.history_reason !== 'interrupted'
        || ('child_id' in item && item.child_id !== childId)
        || typeof item.history_id !== 'string' || !item.history_id.trim() || ids.has(item.history_id)
        || typeof item.text !== 'string' || !item.text.trim() || typeof item.quality_warning !== 'boolean'
        || typeof item.created_at !== 'string' || !/(Z|[+-]\d\d:\d\d)$/.test(item.created_at)
        || !Number.isFinite(Date.parse(item.created_at))) return false
    ids.add(item.history_id)
  }
  return true
}

// Separate read-only scope across the child's sessions. Never pass these rows
// to PageForm, the current camera, a suggested correction, or a grading action.
export function ParentInterruptedPaperHistory(props: Props) {
  const [open, setOpen] = useState(false)
  const id = useId()
  useEffect(() => {
    const close = () => setOpen(false)
    window.addEventListener('hsc-privacy-pause', close)
    return () => window.removeEventListener('hsc-privacy-pause', close)
  }, [])
  return <div>
    <button type="button" className="secondary-button" aria-expanded={open} aria-controls={open ? id : undefined}
      onClick={() => setOpen(!open)}>{open ? '收起中断记录' : '中断时读到的纸面'}</button>
    {open && <HistoryList {...props} id={id}/>}
  </div>
}

function HistoryList({ base, childId, request, id }: Props & { id: string }) {
  const [cursors, setCursors] = useState<string[]>([])
  const [page, setPage] = useState<History | 'failed' | 'expired'>()
  const openPage = (next: string[]) => { setPage(undefined); setCursors(next) }
  useEffect(() => {
    const controller = new AbortController()
    const timeout = window.setTimeout(() => { controller.abort(); setPage('failed') }, 12_000)
    const before = cursors.at(-1)
    const route = base + '/assisted-page-history' + (before ? '?' + new URLSearchParams({before}) : '')
    void request<History>(route, { signal: controller.signal, cache: 'no-store', redirect: 'error' })
      .then(data => {
        if (!controller.signal.aborted) setPage(validHistory(data, childId, cursors) ? data : 'failed')
      })
      .catch(error => {
        if (!controller.signal.aborted) setPage(error?.code === 'ASSISTED_PAGE_HISTORY_CURSOR_CHANGED' ? 'expired' : 'failed')
      })
      .finally(() => window.clearTimeout(timeout))
    return () => { controller.abort(); window.clearTimeout(timeout) }
  }, [base, childId, cursors, request])

  const next = typeof page === 'object' ? page.next_before : null
  return <section id={id} aria-label="中断时读到的纸面">
    <h4>中断时读到的纸面</h4>
    <p>按开始识别的北京时间排列，包含这位孩子各次学习的记录。文字可能有缺漏，仅供回看，不能用来补题或评分。</p>
    <div className="assisted-page-actions">
      <button type="button" className="secondary-button" onClick={() => openPage([])}>刷新中断记录</button>
      {cursors.length > 0 && <button type="button" className="secondary-button"
        onClick={() => openPage(cursors.slice(0, -1))}>返回上一页</button>}
      {next && <button type="button" className="secondary-button"
        onClick={() => openPage([...cursors, next])}>更早的记录</button>}
    </div>
    {!page ? <p role="status">正在读取中断记录…</p>
      : page === 'expired' ? <p role="alert">记录已变化。请点「刷新中断记录」回到最新一页。</p>
      : page === 'failed' ? <div role="alert">中断记录暂时无法读取。可以重试，或收起后继续核对作业。
        <button type="button" className="secondary-button" onClick={() => openPage([...cursors])}>重试读取中断记录</button>
      </div>
        : !page.items.length ? <p role="status">{cursors.length ? '没有更早的中断记录。' : '还没有中断时读到的纸面文字。'}</p>
          : <>
            <p role="status">第 {cursors.length + 1} 页 · 本页 {page.items.length} 条，可能多次拍到同一页。</p>
            <div className="assisted-page-frames">
              {page.items.map(item => <article key={item.history_id} className="assisted-page-frame">
                <span>
                  <strong><time dateTime={item.created_at}>{beijing.format(Date.parse(item.created_at))}</time></strong>
                  {item.quality_warning ? ' · 画质欠佳，请对照原纸' : ' · 文字待核对'}
                  {item.text.length <= 120 ? <span className="assisted-page-excerpt">{item.text}</span>
                    : <details className="assisted-page-excerpt">
                      <summary>查看全文 · {item.text.slice(0, 64).replace(/\s+/g, ' ')}…</summary>
                      <span className="assisted-page-excerpt">{item.text}</span>
                    </details>}
                </span>
              </article>)}
            </div>
          </>}
  </section>
}
