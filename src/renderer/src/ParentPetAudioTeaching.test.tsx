import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ParentPetAudioTeaching } from './ParentPetAudioTeaching'
import { parentPetPendingPrefix, clearParentPetMaterialPending } from './petMaterialSupplyTypes'

beforeEach(() => localStorage.clear())
afterEach(() => { cleanup(); vi.restoreAllMocks() })

function api() {
  let grant: Record<string, unknown> | null = null
  let loss = false
  let items: unknown[] = []
  const request = vi.fn(async (path: string, init?: RequestInit): Promise<unknown> => {
    if (init?.method === 'POST') {
      const body = JSON.parse(String(init.body))
      grant = { ...body, revision: body.expected_revision + 1 }
      if (loss) throw new Error('synthetic response loss after committed grant')
      return { child_id: 'child-a', grant }
    }
    if (path.includes('/authorization/actions/')) return { child_id: 'child-a', state: grant ? 'applied' : 'missing', grant }
    if (path.endsWith('/authorization')) return { child_id: 'child-a', configured: true, current: grant?.allowed ?? false, grant }
    return { child_id: 'child-a', items }
  })
  return { request: request as unknown as <T>(path: string, init?: RequestInit) => Promise<T>, spy: request,
    lose: () => { loss = true }, work: (value: unknown[]) => { items = value } }
}

describe('parent original-audio purpose', () => {
  it.each(['revision','allowed','expires_at','day_limit_micros','request_limit_micros'])('keeps the intent if %s does not match even with the same action', async field => {
    const backend = api()
    const request = async <T,>(path:string, init?: RequestInit) => {
      const result = await backend.request<any>(path, init)
      if (result.grant && (init?.method==='POST' || path.includes('/authorization/actions/'))) {
        const bad = {revision: 9, allowed:false, expires_at:'2022-01-01T00:00:00+00:00',day_limit_micros:10, request_limit_micros:5}
        return {...result,grant:{...result.grant,[field]:bad[field as keyof typeof bad]}} as T
      }
      return result as T
    }
    render(<ParentPetAudioTeaching childId="child-a" request={request}/>)
    await screen.findByText('此用途尚未获得当前许可')
    fireEvent.click(screen.getByLabelText('允许原音练习建议'))
    fireEvent.click(screen.getByText('保存授权'))
    await waitFor(()=>expect(screen.getByText('保存授权')).toBeDisabled())
    await waitFor(()=>expect(screen.getByRole('status')).toBeVisible())
    expect(screen.getByText('上次操作待核对')).toBeVisible()
    fireEvent.click(screen.getByText('核对原操作'))
    await screen.findByText(/尚未找到原操作/)
    expect(screen.getByText('上次操作待核对')).toBeVisible()
    expect(backend.spy.mock.calls.filter(([, init])=>init?.method==='POST')).toHaveLength(1)
  })

  it('retains an acknowledged grant through failure to reload status and recovers without a second POST', async () => {
    const backend = api()
    let offline=false
    const request = async <T,>(path:string, init?: RequestInit) => {
      if (offline && path.endsWith('/work')) throw new Error('temporary failure')
      const response = await backend.request<any>(path,init)
      if (init?.method==='POST') offline=true
      if (response.grant) return {...response,grant:{...response.grant,expires_at:response.grant.expires_at.replace('Z','000+00:00')}} as T
      return response as T
    }
    render(<ParentPetAudioTeaching childId="child-a" request={request}/>)
    await screen.findByText('此用途尚未获得当前许可')
    fireEvent.click(screen.getByLabelText('允许原音练习建议'))
    fireEvent.click(screen.getByText('保存授权'))
    await screen.findByText(/操作结果尚未确认/)
    expect(localStorage.getItem(parentPetPendingPrefix('child-a')+'original-audio-purpose')).not.toBeNull()
    offline=false
    fireEvent.click(screen.getByText('核对原操作'))
    await screen.findByText('原操作已找到，没有补发请求。')
    expect(screen.getByText('此用途已获许可')).toBeVisible()
    expect(backend.spy.mock.calls.filter(([, init])=>init?.method==='POST')).toHaveLength(1)
  })

  it('ignores a late pre-grant read instead of overwriting the newer permission', async () => {
    const backend=api()
    let waiting=false, release!:()=>void
    const gate = new Promise<void>(r=>{ release=r })
    const request = async <T,>(path:string, init?:RequestInit) => {
      const stall=waiting
      const result=await backend.request<T>(path,init)
      if (stall) await gate
      return result
    }
    render(<ParentPetAudioTeaching childId="child-a" request={request}/>)
    await screen.findByText('此用途尚未获得当前许可')
    waiting=true
    fireEvent.click(screen.getByLabelText('刷新原音教学状态'))
    waiting=false
    fireEvent.click(screen.getByLabelText('允许原音练习建议'))
    fireEvent.click(screen.getByText('保存授权'))
    await screen.findByText('此用途已获许可')
    await act(async()=>{release();await gate})
    expect(screen.getByText('此用途已获许可')).toBeVisible()
  })

  it('refreshing work requires fresh charge consent for the next retry generation', async () => {
    const backend=api()
    const failed={child_id:'child-a',work_id:'one',state:'failed',generation:0,question:'Describe a park.',created_at:new Date().toISOString()}
    backend.work([failed])
    render(<ParentPetAudioTeaching childId="child-a" request={backend.request}/>)
    await screen.findByText('此用途尚未获得当前许可')
    fireEvent.click(screen.getByLabelText('允许原音练习建议'))
    fireEvent.click(screen.getByText('保存授权'))
    await screen.findByText('此用途已获许可')
    fireEvent.click(screen.getByLabelText(/确认重新发送同一原音/))
    expect(screen.getByText('确认重新发送')).toBeEnabled()
    backend.work([{...failed,generation:1,question:'Describe a garden.'}])
    fireEvent.click(screen.getByLabelText('刷新原音教学状态'))
    await screen.findByText('Describe a garden.')
    expect(screen.getByLabelText(/确认重新发送同一原音/)).not.toBeChecked()
    expect(screen.getByText('确认重新发送')).toBeDisabled()
  })

  it('does not mistake a later work generation for the exact lost retry receipt', async () => {
    const key = parentPetPendingPrefix('child-a') + 'original-audio-purpose'
    localStorage.setItem(key, JSON.stringify({ childId: 'child-a', kind: 'retry', workId: 'work-a',
      body: { action_id: 'old-action', expected_generation: 0, acknowledge_possible_charge: true } }))
    const backend = api()
    const request = vi.fn(async (path: string, init?: RequestInit): Promise<unknown> => {
      if (path.includes('/retry/actions/')) return { child_id: 'child-a', work_id: 'work-a', action_id: 'other-action', state: 'applied', generation: 1 }
      if (path.endsWith('/work/work-a')) return { child_id: 'child-a', work_id: 'work-a', generation: 2 }
      return backend.request(path, init)
    })
    render(<ParentPetAudioTeaching childId="child-a" request={request as <T>(path: string, init?: RequestInit) => Promise<T>} />)
    await screen.findByText('上次操作待核对')
    fireEvent.click(screen.getByText('核对原操作'))
    await screen.findByText('尚未找到原操作。已保持暂停；可放弃本机操作后重新确认。')
    expect(localStorage.getItem(key)).not.toBeNull()
    expect(request.mock.calls.every(([, init]) => init?.method !== 'POST')).toBe(true)
  })

  it('blocks new sends with damaged local intent until explicitly cleared', async () => {
    localStorage.setItem(parentPetPendingPrefix('child-a') + 'original-audio-purpose', '{broken')
    const backend = api()
    render(<ParentPetAudioTeaching childId="child-a" request={backend.request} />)
    await screen.findByText('此用途尚未获得当前许可')
    fireEvent.click(screen.getByLabelText('允许原音练习建议'))
    fireEvent.click(screen.getByText('保存授权'))
    expect(backend.spy.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(0)
    fireEvent.click(screen.getByText('清除本机损坏记录'))
    expect(localStorage.getItem(parentPetPendingPrefix('child-a') + 'original-audio-purpose')).toBeNull()
  })

  it('preserves fractional budgets exactly through save and reload without rounding up', async () => {
    const backend = api()
    const view = render(<ParentPetAudioTeaching childId="child-a" request={backend.request} />)
    await screen.findByText('此用途尚未获得当前许可')
    fireEvent.click(screen.getByLabelText('允许原音练习建议'))
    fireEvent.change(screen.getByLabelText('原音每日预算'), { target: { value: '0.015001' } })
    fireEvent.change(screen.getByLabelText('原音单次上限'), { target: { value: '0.005001' } })
    fireEvent.click(screen.getByText('保存授权'))
    await screen.findByText('此用途已获许可')
    view.unmount()
    render(<ParentPetAudioTeaching childId="child-a" request={backend.request} />)
    await screen.findByText('此用途已获许可')
    expect(screen.getByLabelText('原音每日预算')).toHaveValue(0.015001)
    expect(screen.getByLabelText('原音单次上限')).toHaveValue(0.005001)
    fireEvent.change(screen.getByLabelText('原音单次上限'), { target: { value: '0.0050017' } })
    expect(screen.getByText('保存授权')).toBeDisabled()
    expect(screen.getByText('撤销用途许可')).toBeEnabled()
    expect(backend.spy.mock.calls.filter(([,init]) => init?.method === 'POST')).toHaveLength(1)
  })

  it('allows revocation even when unsaved budget fields are invalid', async () => {
    const backend = api()
    render(<ParentPetAudioTeaching childId="child-a" request={backend.request} />)
    await screen.findByText('此用途尚未获得当前许可')
    fireEvent.click(screen.getByLabelText('允许原音练习建议')); fireEvent.click(screen.getByText('保存授权'))
    await screen.findByText('此用途已获许可')
    fireEvent.change(screen.getByLabelText('原音每日预算'), { target: { value: '-3' } })
    fireEvent.click(screen.getByText('撤销用途许可'))
    await screen.findByText('此用途尚未获得当前许可')
    const posts = backend.spy.mock.calls.filter(([, init]) => init?.method === 'POST')
    expect(posts).toHaveLength(2)
    expect(JSON.parse(String(posts[1][1]?.body)).allowed).toBe(false)
  })

  it('loads without granting or dispatching and saves explicit child-scoped permission', async () => {
    const backend = api()
    render(<ParentPetAudioTeaching childId="child-a" request={backend.request} />)
    await screen.findByText('此用途尚未获得当前许可')
    expect(backend.spy.mock.calls.every(([, init]) => init?.method !== 'POST')).toBe(true)
    fireEvent.click(screen.getByLabelText('允许原音练习建议'))
    fireEvent.click(screen.getByText('保存授权'))
    await screen.findByText('此用途已获许可')
    expect(backend.spy.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
    expect(localStorage.getItem(parentPetPendingPrefix('child-a') + 'original-audio-purpose')).toBeNull()
  })

  it('retains response-loss intent across remount and only reads the original action receipt', async () => {
    const backend = api(); backend.lose()
    const first = render(<ParentPetAudioTeaching childId="child-a" request={backend.request} />)
    await screen.findByText('此用途尚未获得当前许可')
    fireEvent.click(screen.getByLabelText('允许原音练习建议')); fireEvent.click(screen.getByText('保存授权'))
    await screen.findByText('上次操作待核对')
    expect(localStorage.getItem(parentPetPendingPrefix('child-a') + 'original-audio-purpose')).not.toBeNull()
    first.unmount()
    render(<ParentPetAudioTeaching childId="child-a" request={backend.request} />)
    await screen.findByText('上次操作待核对')
    fireEvent.click(screen.getByText('核对原操作'))
    await screen.findByText('原操作已找到，没有补发请求。')
    expect(backend.spy.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
  })

  it('cannot post when local persistence fails', async () => {
    const backend = api()
    render(<ParentPetAudioTeaching childId="child-a" request={backend.request} />)
    await screen.findByText('此用途尚未获得当前许可')
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('full') })
    fireEvent.click(screen.getByLabelText('允许原音练习建议')); fireEvent.click(screen.getByText('保存授权'))
    await screen.findByText('本机存储不可用，未发送授权或重试。')
    expect(backend.spy.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(0)
  })

  it('rejects cross-child response and child-scoped existing privacy cleanup removes only its pending intent', async () => {
    const backend = api()
    localStorage.setItem(parentPetPendingPrefix('child-a') + 'original-audio-purpose', 'a')
    localStorage.setItem(parentPetPendingPrefix('child-b') + 'original-audio-purpose', 'b')
    clearParentPetMaterialPending('child-a')
    expect(localStorage.getItem(parentPetPendingPrefix('child-a') + 'original-audio-purpose')).toBeNull()
    expect(localStorage.getItem(parentPetPendingPrefix('child-b') + 'original-audio-purpose')).toBe('b')
    render(<ParentPetAudioTeaching childId="child-b" request={backend.request} />)
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('暂不可用'))
    expect(screen.queryByText('此用途已获许可')).toBeNull()
    expect(backend.spy.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(0)
  })
})
