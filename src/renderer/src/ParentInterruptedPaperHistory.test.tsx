import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ParentAssistedPage } from './ParentAssistedPage'
import { ParentInterruptedPaperHistory } from './ParentInterruptedPaperHistory'

const child = { child_id: 'child-a', nickname: '星星', grade: '四年级', curriculum_region: '南京', status: 'active' }
const base = '/v1/parent/children/child-a/mistake-learning'
const url = base + '/assisted-page-history'
const item = { history_id: 'reading-1', created_at: '2026-11-29T18:31:42+00:00', text: '纸上读到的第一行',
  quality_warning: true, review_only: true, history_reason: 'interrupted' }
const latest = { child_id: child.child_id, items: [item], next_before: null }
const openLabel = '中断时读到的纸面'
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const panel = () => within(screen.getByRole('region', { name: openLabel }))

function parentRequest(history: (path: string, init?: RequestInit) => unknown) {
  return async function request<T>(path: string, init?: RequestInit): Promise<T> {
    if (path.includes('/assisted-page-history')) return await history(path, init) as T
    if (path.includes('session_id=s1')) return { items: [{preview_id:'p', anchor_id:'anchor',
      text:'可以单独选择的原题', created_at:item.created_at, question_count:1}], has_more:false } as T
    if (path.includes('/assisted-page-previews')) return { sessions:[
      { session_id:'s1', status:'completed', started_at:item.created_at }
    ] } as T
    if (path.endsWith('worksheet-photo-review')) return { child_id: child.child_id, enabled:false, available:false } as T
    return { items: [] } as T
  }
}

afterEach(() => { cleanup(); vi.useRealTimers() })

it('reads only when opened, separates interrupted text from the selected paper and navigates with an opaque cursor', async () => {
  const long = '这里是较早的一段正文。'.repeat(28) + '这一行也保留。'
  const history = vi.fn((path: string, _init?: RequestInit) => path === url
    ? { ...latest, next_before: 'older+token/a?=' }
    : { ...latest, items:[{ ...item, history_id:'reading-2', text:long, quality_warning:false }] })
  render(<ParentAssistedPage request={parentRequest(history)} child={child}/>)
  click('核对纸面作业')
  const selection = await screen.findByRole('checkbox', {name:/可以单独选择的原题/})
  fireEvent.click(selection)
  expect(history).not.toHaveBeenCalled()
  click(openLabel)
  expect(await panel().findByText(item.text)).toBeVisible()
  expect(history).toHaveBeenCalledWith(url, expect.objectContaining({cache:'no-store'}))
  expect(panel().getByText(/画质欠佳/)).toBeVisible()
  expect(panel().getByText(/不能用来补题或评分/)).toBeVisible()
  expect(panel().getByText(/02:31:42/)).toHaveAttribute('datetime', item.created_at)
  expect(panel().queryByRole('checkbox')).toBeNull()
  click('更早的记录')
  expect(await panel().findByText(/查看全文/)).toBeVisible()
  expect(history.mock.calls[1][0]).toBe(url + '?before=older%2Btoken%2Fa%3F%3D')
  fireEvent.click(panel().getByText(/查看全文/))
  expect(panel().getByText(long)).toBeVisible()
  expect(panel().queryByText(item.text)).toBeNull()
  click('返回上一页')
  expect(await panel().findByText(item.text)).toBeVisible()
  expect(history.mock.calls[2][0]).toBe(url)
  click('收起中断记录')
  expect(screen.queryByText(item.text)).toBeNull()
  expect(selection).toBeChecked()
  expect(history.mock.calls.every(([,init]) => !init?.method || init.method === 'GET')).toBe(true)
})

it.each(['收起中断记录','收起纸面作业','privacy','child','刷新中断记录'])('drops a late response after %s', async boundary => {
  let resolve!: (result: unknown) => void
  let signal: AbortSignal | undefined
  const pending = new Promise(done => { resolve=done })
  const history = vi.fn().mockImplementationOnce((_path, init) => { signal = init.signal; return pending })
    .mockResolvedValue({ ...latest, items: [] })
  const request = parentRequest(history)
  const view = render(<ParentAssistedPage request={request} child={child}/>)
  click('核对纸面作业')
  click(openLabel)
  expect(panel().getByRole('status')).toHaveTextContent('正在读取')
  if (boundary === 'privacy') act(() => { window.dispatchEvent(new Event('hsc-privacy-pause')) })
  else if (boundary === 'child') view.rerender(<ParentAssistedPage request={request} child={{...child, child_id:'child-b'}}/>)
  else click(boundary)
  expect(signal?.aborted).toBe(true)
  await act(async () => resolve(latest))
  expect(screen.queryByText(item.text)).toBeNull()
  if (boundary === '刷新中断记录') expect(panel().getByText(/还没有中断/)).toBeVisible()
  else expect(screen.queryByRole('region',{name:openLabel})).toBeNull()
})

it.each([
  { ...latest, child_id:'someone-else' },
  { ...latest, items:[{...item, child_id:'someone-else'}] },
  { ...latest, items:[{...item, review_only:false}] },
  { ...latest, items:[{...item, history_reason:'other'}] },
  { ...latest, items:[{...item, created_at:'not a date'}] },
  { ...latest, items:[item,item] },
  { ...latest, items:Array.from({length:11},(_,n)=>({...item,history_id:'row'+n})) },
  { ...latest, next_before:42 },
  { items:[] },
])('rejects foreign, selectable and malformed history without exposing its text (%#)', async bad => {
  render(<ParentInterruptedPaperHistory childId={child.child_id} base={base} request={parentRequest(() => bad)}/>)
  click(openLabel)
  expect(await panel().findByRole('alert')).toHaveTextContent('暂时无法读取')
  expect(screen.queryByText(item.text)).toBeNull()
})

it('can retry an unavailable endpoint and refresh without keeping a stale page', async () => {
  const history = vi.fn().mockRejectedValueOnce(new Error('missing endpoint')).mockResolvedValueOnce(latest)
    .mockResolvedValue({ ...latest, items: [] })
  render(<ParentInterruptedPaperHistory childId={child.child_id} base={base} request={parentRequest(history)}/>)
  click(openLabel)
  expect(await panel().findByRole('alert')).toBeVisible()
  click('重试读取中断记录')
  expect(await panel().findByText(item.text)).toBeVisible()
  click('刷新中断记录')
  expect(panel().queryByText(item.text)).toBeNull()
  expect(await panel().findByText(/还没有中断/)).toBeVisible()
})

it('stops a stalled read and ignores its eventual result', async () => {
  vi.useFakeTimers()
  let resolve!: (result: unknown) => void
  const pending = new Promise(done => { resolve=done })
  render(<ParentInterruptedPaperHistory childId={child.child_id} base={base} request={parentRequest(() => pending)}/>)
  click(openLabel)
  act(() => { vi.advanceTimersByTime(12_000) })
  expect(panel().getByRole('alert')).toBeVisible()
  await act(async () => resolve(latest))
  expect(panel().queryByText(item.text)).toBeNull()
})

it('offers a return to fresh records if the previous page was withdrawn', async () => {
  const history = vi.fn().mockResolvedValueOnce({ ...latest, next_before:'withdrawn' })
    .mockRejectedValueOnce({code:'ASSISTED_PAGE_HISTORY_CURSOR_CHANGED'})
    .mockResolvedValue({ ...latest, items: [] })
  render(<ParentInterruptedPaperHistory childId={child.child_id} base={base} request={parentRequest(history)}/>)
  click(openLabel)
  fireEvent.click(await panel().findByRole('button',{name:'更早的记录'}))
  expect(await panel().findByRole('alert')).toHaveTextContent('记录已变化')
  expect(screen.queryByText(item.text)).toBeNull()
  click('刷新中断记录')
  expect(await panel().findByText(/还没有中断/)).toBeVisible()
  expect(history.mock.calls[2][0]).toBe(url)
})
