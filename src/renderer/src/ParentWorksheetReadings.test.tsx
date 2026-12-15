import { webcrypto } from 'node:crypto'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ParentAssistedPage } from './ParentAssistedPage'
import { ParentWorksheetReadings } from './ParentWorksheetReadings'

const child = { child_id:'child-one', nickname:'同学', grade:'四年级', curriculum_region:'南京', status:'active' }
const stamp='2026-12-01T15:30:00Z'
const session = {session_id:'one', started_at:stamp, status:'active'}
const latest = { figure:'图3-2', wording:'a'.repeat(64), numbers:'b'.repeat(64), source_key:'1'.repeat(64),
  revision_id:'first', created_at:stamp, lines:['一块长方形草坪宽3米。'], parts:[{number:1,lines:['（1）面积是多少？']}], version:0, correction:null as string|null }
const older = {...latest,source_key:'2'.repeat(64), revision_id:'old',created_at:'2026-12-01T15:10:00Z',numbers:'c'.repeat(64),lines:['一块长方形草坪宽8米。']}
function fake(mode='normal') {
  const posts: Record<string, unknown>[]=[]
  let saved = latest
  async function request<T>(path:string,init?: RequestInit): Promise<T> {
    if (!path.includes('/worksheet-readings')) {
      return (path.includes('worksheet-photo-review') ? {child_id:child.child_id, available:false, enabled:false, version:'0'}
        : path.endsWith('assisted-page-previews?include_published=true') ? {sessions:[session]} : {items:[]}) as T
    }
    const scope = {child_id:child.child_id, session_id:'one'}
    if (init?.method==='POST') {
      const action = JSON.parse(String(init.body))
      posts.push(action)
      if (posts.length===1 && mode==='lost') throw Error()
      saved = {...saved,version:saved.version+1,correction:action.text??null}
      return {...scope, item:saved} as T
    }
    return (path.includes('before=') ? {...scope, session_id:mode==='foreign'?'other':'one',
      items:[older], before:mode==='repeated'?'again':null} : {...scope,items:[saved],before:'again'}) as T
  }
  return {request,posts}
}
beforeEach(() => vi.stubGlobal('crypto',webcrypto))
afterEach(() => {cleanup();vi.unstubAllGlobals()})
const tap = async (text:string)=>fireEvent.click(await screen.findByRole('button',{name:text}))

it('keeps the draft and the same session through delayed save and revoke, unlocking only on receipt or cancel', async () => {
  const backend = fake()
  const pending: (() => void)[] = []
  async function request<T>(path:string, init?: RequestInit): Promise<T> {
    if (path.endsWith('assisted-page-previews?include_published=true')) return {sessions:[
      session, {...session, session_id:'two', started_at:'2026-11-29T11:00:00Z'}
    ]} as T
    if (init?.method === 'POST') await new Promise<void>(resolve => pending.push(resolve))
    return backend.request<T>(path,init)
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  await tap('核对纸面作业')
  await tap('按图号核对整次作业')
  await tap('更正题面')
  const date = screen.getByLabelText('选择作业日期')
  const outer = screen.getByRole('button',{name:'收起纸面作业'})
  const inner = screen.getByRole('button',{name:'收起整次作业对照'})
  function checkLocked() {
    expect(date).toBeDisabled()
    expect(date).toHaveValue('one')
    for (const button of [inner,outer]) {
      expect(button).toBeDisabled()
      fireEvent.click(button)
      expect(button).toHaveAttribute('aria-expanded','true')
    }
  }
  const area = screen.getByRole('textbox',{name:'按原卷更正当前题干和小问'})
  fireEvent.change(area,{target:{value:'原卷宽6米。'}})
  checkLocked()
  expect(area).toHaveValue('原卷宽6米。')
  await tap('保存更正')
  await waitFor(() => expect(pending).toHaveLength(1))
  checkLocked()
  expect(area).toBeDisabled()
  pending.shift()!()
  await screen.findByText('已保存这张纸面的更正。')
  expect(screen.getByText('原卷宽6米。')).toBeVisible()
  expect(date).toBeEnabled()
  await tap('撤销更正')
  await waitFor(() => expect(pending).toHaveLength(1))
  checkLocked()
  expect(screen.getByText('原卷宽6米。')).toBeVisible()
  pending.shift()!()
  expect(await screen.findByText('更正已撤销，原始读数保留。')).toBeVisible()
  expect(screen.queryByText('原卷宽6米。')).toBeNull()
  await tap('更正题面')
  await tap('取消编辑')
  for (const control of [inner,outer,date]) expect(control).toBeEnabled()
  fireEvent.change(date,{target:{value:'two'}})
  expect(date).toHaveValue('two')
  expect(backend.posts.map(p=>p.action)).toEqual(['save','revoke'])
})

it('does not dispatch a correction if the parent leaves before its action ID is ready', async () => {
  const {request,posts}=fake()
  let finish!: (result:string) => void
  const actionId = () => new Promise<string>(resolve => { finish = resolve })
  const view = render(<ParentWorksheetReadings childId={child.child_id} session="one" base="/test"
    request={request} actionId={actionId}/>)
  await tap('按图号核对整次作业')
  await tap('更正题面')
  await tap('保存更正')
  view.unmount()
  await act(async () => finish('pending-action'))
  expect(posts).toHaveLength(0)
})

it('compares across batches, keeps a failed edit, reads it back and revokes without registering a mistake', async () => {
  const {request,posts}=fake('lost')
  render(<ParentAssistedPage child={child} request={request}/>)
  await tap('核对纸面作业')
  await tap('按图号核对整次作业')
  await screen.findByText(/有 2 种数字/)
  expect(Array.from(document.querySelectorAll('.worksheet-original mark'),el=>el.textContent)).toEqual(['3','8'])
  expect(document.querySelectorAll('.worksheet-original')[1]).toHaveTextContent(older.lines[0])
  await tap('更正题面')
  const area = screen.getByRole('textbox',{name:'按原卷更正当前题干和小问'})
  expect(area).toHaveValue([latest.lines[0],latest.parts[0].lines[0]].join('\n'))
  fireEvent.change(area,{target:{value:'原卷宽6米，求面积。'}})
  await tap('保存更正')
  await screen.findByText(/未确认保存结果/)
  expect(area).toHaveValue('原卷宽6米，求面积。')
  await tap('保存更正')
  await screen.findByText('原卷宽6米，求面积。')
  expect(posts[0]).toEqual(posts[1])
  expect(posts[0]).toMatchObject({source_key:latest.source_key,expected_version:0,action:'save'})
  await tap('收起整次作业对照')
  await tap('按图号核对整次作业')
  await screen.findByText('原卷宽6米，求面积。')
  expect(document.querySelectorAll('.worksheet-original')[0]).toHaveTextContent(latest.lines[0])
  fireEvent.change(screen.getByLabelText('当前记录'),{target:{value:older.source_key}})
  expect(screen.queryByText('原卷宽6米，求面积。')).toBeNull()
  fireEvent.change(screen.getByLabelText('当前记录'),{target:{value:latest.source_key}})
  await tap('撤销更正')
  await waitFor(()=>expect(screen.queryByText('原卷宽6米，求面积。')).toBeNull())
  expect(posts[2]).toMatchObject({action:'revoke',expected_version:1})
  expect(screen.getByRole('button',{name:'录入错题本并安排复测'})).toBeDisabled()
})

it.each(['foreign','repeated'])('rejects an inconsistent batch (%s) without showing a partial comparison', async mode => {
  const {request,posts}=fake(mode)
  render(<ParentAssistedPage child={child} request={request}/>)
  await tap('核对纸面作业')
  await tap('按图号核对整次作业')
  await screen.findByText(/这次作业没有读完/)
  expect(screen.queryByText(latest.lines[0])).toBeNull()
  expect(posts).toHaveLength(0)
})
