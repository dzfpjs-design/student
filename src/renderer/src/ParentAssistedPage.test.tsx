import { webcrypto } from 'node:crypto'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { GeometryReview } from './GeometryReview'
import { ParentAssistedPage } from './ParentAssistedPage'

it('reads the per-child photo grant, persists the selected recipient and restores its switch on reopening', async () => {
  const recipient = '1'.repeat(64)
  const changes: unknown[] = []
  let enabled = false
  let version = '0'
  const route = '/v1/parent/children/grade-four/worksheet-photo-review'
  async function request<T>(path: string, options?: RequestInit): Promise<T> {
    if (path === route) {
      if (options?.method === 'PUT') {
        const body = JSON.parse(String(options.body))
        changes.push(body)
        expect(body.recipient).toBe(recipient)
        expect(body.version).toBe(version)
        enabled = body.enabled
        version = enabled ? 'a'.repeat(32) : 'b'.repeat(32)
      }
      return {child_id:child.child_id, enabled, available:true, recipient, recipient_host:'vision.example.org',
        model:'deepseek-test', version} as T
    }
    return (path.includes('assisted-page-previews') ? {sessions:[]} : {items:[]}) as T
  }
  const view = render(<ParentAssistedPage child={child} request={request}/>)
  expect(await screen.findByText('果果的题区照片复读 · 未开启')).toBeVisible()
  expect(screen.queryByRole('checkbox')).toBeNull()
  click('核对纸面作业')
  const toggle = await screen.findByRole('checkbox',{name:/允许自动用题区照片复读/})
  expect(toggle).not.toBeChecked()
  expect(screen.getByText(/vision.example.org · deepseek-test/)).toBeVisible()
  fireEvent.click(toggle)
  await waitFor(() => expect(toggle).toBeChecked())
  view.unmount()
  render(<ParentAssistedPage child={child} request={request}/>)
  expect(await screen.findByText('果果的题区照片复读 · 已开启')).toBeVisible()
  expect(screen.queryByRole('checkbox')).toBeNull()
  click('核对纸面作业')
  const restored = await screen.findByRole('checkbox',{name:/允许自动用题区照片复读/})
  expect(restored).toBeChecked()
  fireEvent.click(restored)
  await waitFor(() => expect(restored).not.toBeChecked())
  expect(changes).toHaveLength(2)
})

const child = { child_id: 'grade-four', nickname: '果果', grade: '四年级', curriculum_region: '南京', status: 'active' }
const now = '2026-11-30T11:00:07Z'
const frame = (id: string, text: string, anchor = 'paper') => ({ preview_id: id, anchor_id: anchor, created_at: now, text, question_count: 1 })
const warning = { artifact_id: 'quality-only', created_at: now, question_count: null, review_only: true,
  unread_boundary_ink: true,
  boundary_sign_review: [{whole:'26+74=48', crop:'-26+74=48'}],
  text: '几何练习 · 第一部分\n' + '请根据题图写出算式。'.repeat(65) + '\n  末行  3 × 4 = 12' }
const receipt = {
  unread_ink_regions: [{zone:'下部'}],
  cloud_only_candidates: [{source_id:'photo',reading:'14+15=30',prepared_region:{x:22,y:60,width:120,height:19}}],
  page_id: 'sheet-1', session_id: 'session-1', child_id: child.child_id, subject: '数学', helper: 'mother',
  observation: 'completed_with_parent_explanation', needs_independent_retest: true, expected_count: 3, recognized_count: 1,
  complete: false, created_at: now, questions: [{ mistake_id: 'mistake-1', number: 12, section: '应用题', question_text: '服务端核对后的完整题干', corroborating_preview_ids: ['prev-1','prev-2'] }],
  pending: [{ reason: 'expected_question_unresolved', number: 13 }],
  partial_questions: [{ partial_id: 'f1', observed_text: '还要走多少米？', missing: ['missing_givens'], possible_printed_reading: {number:13, question_text:'其他拍摄记录中完整的一道题',source_ids:['prev-1','prev-2'],page_association:'unconfirmed',recapture_overlap:'还要走多少米'} },
    {partial_id:'f2', observed_text:'（2）还剩几个？',missing:['orphan_subquestion']}],
  written_response_candidates: [
    { text: '24+18=42', binding: 'page_only', basis: 'response_layout', notation_reread: { text: '(24+18)=42', original_symbol:'8', alternate_symbol:')', review_required:true },
      review_focus: {component:'closing_parenthesis', pixel_reading:{text:'(24+18)=42'}} },
    { text: '63÷7=9', binding: 'page_only', basis: 'response_layout', reading_conflict: true,
      reading_review_reason: 'changed_between_frames',
      region_question: { number: 12, section: '' }, alternative_readings: [{ text: '63÷7=8' }] },
    { text: '56÷8=7', number: 12, binding: 'question', basis: 'response_layout',
      binding_basis: 'same_frame_print_and_work_region', authorship: 'unverified',
      operator_reread: {original_symbol:'÷', alternate_symbols:['+'], review_required:true} }
  ]
}
beforeEach(() => vi.stubGlobal('crypto', webcrypto))
afterEach(() => { cleanup(); vi.unstubAllGlobals() })
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))

const suggestion = { review_required: true, source_preview_ids: ['a', 'b', 'c'],
  groups: [{ number: 4, line_count: 3, conflict_count: 1 }] }
const suggestionTarget = { ...frame('c', '最近的记录'), suggested_work: suggestion }

function showGroup(items: () => unknown[]) {
  const posts: { preview_ids: string[]; session_id: string }[] = []
  async function request<T>(path: string, options?: RequestInit): Promise<T> {
    if (path.endsWith('/assisted-page-previews?include_published=true')) return {sessions:[
      {session_id: 'session-1', started_at: now, status: 'active'},
      {session_id: 'session-2', started_at: now, status: 'completed'},
    ]} as T
    if (path.includes('session_id=session-1')) return {items: items()} as T
    if (path.includes('session_id=session-2')) return {items: [suggestionTarget, frame('b', '另一堂课')]} as T
    if (options?.method === 'POST') { posts.push(JSON.parse(String(options.body))); return receipt as T }
    if (path.endsWith('/sheet-1')) return receipt as T
    return {items: []} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  return posts
}

const formalHint = { artifact_id: 'formal', created_at: now, text: '保存的高清题干',
  suggested_work: { ...suggestion, source_preview_ids: ['a', 'b'] } }

it('only joins a formal page to its complete suggestion on explicit request and cancels as one group', async () => {
  const posts = showGroup(() => [formalHint, { ...frame('a', '左边作答'),
    printed_pair: {previous_preview_id:'other',question_count:4,recovered_numbers:[2]} },
    frame('b', '右边作答'), frame('other', '旁边的预览'),
    {artifact_id:'another',created_at:now,text:'另一页纸'}])
  const checkbox = (name: RegExp) => screen.getByRole('checkbox', {name})
  const pick = '合看本页和 2 条预览'
  await screen.findByRole('button', {name:pick})
  expect(screen.getByText(/作答可能对应第 4 题/)).toHaveTextContent('有 1 行的符号或读数待核对，未判分')
  fireEvent.click(checkbox(/旁边的预览/))
  expect(checkbox(/保存的高清题干/)).toBeDisabled()
  expect(screen.queryByRole('button', {name:pick})).toBeNull()
  fireEvent.click(checkbox(/旁边的预览/))
  fireEvent.click(checkbox(/保存的高清题干/))
  expect(checkbox(/左边作答/)).toBeDisabled()
  fireEvent.click(checkbox(/确认来自同一张纸/))
  fireEvent.click(checkbox(/孩子在家长讲解后完成/))
  click(pick)
  for (const label of [/保存的高清题干/, /左边作答/, /右边作答/]) expect(checkbox(label)).toBeChecked()
  for (const label of [/旁边的预览/, /另一页纸/]) {
    expect(checkbox(label)).not.toBeChecked()
    expect(checkbox(label)).toBeDisabled()
  }
  expect(checkbox(/已比对所选 3 条/)).not.toBeChecked()
  expect(checkbox(/孩子在家长讲解后完成/)).not.toBeChecked()
  expect(screen.getByRole('button', {name:'录入错题本并安排复测'})).toBeDisabled()
  click('取消合看')
  expect(screen.queryByRole('button', {name:/清除已选/})).toBeNull()
  click(pick)
  fireEvent.click(checkbox(/右边作答/))
  expect(screen.queryByRole('button', {name:/清除已选/})).toBeNull()
  expect(posts).toEqual([])
  click(pick)
  fireEvent.click(checkbox(/确认来自同一张纸/))
  fireEvent.click(checkbox(/孩子在家长讲解后完成/))
  click('录入错题本并安排复测')
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]).toMatchObject({artifact_id:'formal', preview_ids:['a','b'], parent_confirms_same_page:true})
  expect(posts[0]).not.toHaveProperty('suggested_work')
})

it('clears a confirmed mixed selection if the visible suggestion changes on refresh', async () => {
  let source_preview_ids = ['a','b']
  const posts = showGroup(() => [{...formalHint, suggested_work:{...suggestion,source_preview_ids}},
    frame('a','第一条'),frame('b','第二条')])
  fireEvent.click(await screen.findByRole('button',{name:'合看本页和 2 条预览'}))
  fireEvent.click(screen.getByRole('checkbox',{name:/确认来自同一张纸/}))
  fireEvent.click(screen.getByRole('checkbox',{name:/孩子在家长讲解后完成/}))
  source_preview_ids = ['b']
  click('刷新纸面记录')
  expect(await screen.findByText(/已取消选择/)).toBeVisible()
  expect(screen.getByRole('button',{name:'录入错题本并安排复测'})).toBeDisabled()
  click('合看本页和 1 条预览')
  expect(screen.getByRole('checkbox',{name:/第一条/})).not.toBeChecked()
  expect(screen.getByRole('checkbox',{name:/已比对所选 2 条/})).not.toBeChecked()
  expect(posts).toEqual([])
})

it('rejects missing, duplicate, stale, historical or oversized formal joins and never uses printed pairs to form one', async () => {
  const ids = ['a','b','c','d','e','f','g','h']
  const groups = [[], ['a','a'], ['other-session'], ['other-child'], ['history'], ['formal-5'], ['missing'], ids]
  showGroup(() => [...groups.map((source_preview_ids,i) => ({...formalHint,artifact_id:'formal-'+i,
    printed_pair:{previous_preview_id:'a', question_count:1,recovered_numbers:[1]},
    suggested_work:{...suggestion,source_preview_ids},text:'单独选页'+i})),
    ...ids.map(id => frame(id,'可选预览'+id)),
    {...frame('other-session','另一节课'),session_id:'session-2'},
    {...frame('other-child','其他学生'),child_id:'other'},
    {...frame('history','以往预览'),review_only:true,history_reason:'interrupted'}])
  fireEvent.click(await screen.findByRole('checkbox',{name:/单独选页0/}))
  expect(screen.getByRole('checkbox',{name:/可选预览a/})).not.toBeChecked()
  expect(screen.getByRole('button',{name:'清除已选 1 条'})).toBeVisible()
  click('清除已选 1 条')
  expect(screen.queryByRole('button',{name:/合看/})).toBeNull()
  expect(screen.queryByText(/作答可能对应/)).toBeNull()
})

it.each([['fixed_flicker','画面闪动'],['interrupted','采集曾中断'],['quarantined','已被隔离'],
  ['source_unverified','暂时无法核实原始记录']])('explains read-only records of both kinds (%s)', async (history_reason, reason) => {
  showGroup(() => [{...formalHint,review_only:true,history_reason},
    {...frame('a','已存预览文字'),review_only:true,history_reason}, frame('b','其他预览')])
  const formal = await screen.findByRole('article',{name:/仅供核对的纸页/})
  const preview = screen.getByRole('article',{name:'仅供回看的纸面预览'})
  for (const card of [formal, preview]) {
    expect(card).toHaveTextContent(reason)
    expect(card).not.toHaveTextContent('画质警告')
    expect(within(card).queryByRole('checkbox')).toBeNull()
  }
  expect(formal).toHaveTextContent(formalHint.text)
  expect(preview).toHaveTextContent('已存预览文字')
  expect(screen.queryByRole('button',{name:/合看/})).toBeNull()
})

it('selects exactly the suggested visible set, preserves other manual choices, requires fresh confirmation and allows cancellation', async () => {
  const posts = showGroup(() => [suggestionTarget, frame('b', '中间的记录'),
    { ...frame('a', '前面的记录'), printed_pair:{previous_preview_id:'other',question_count:4,recovered_numbers:[2]} },
    frame('other', '别处的记录')])
  expect(await screen.findByText(/作答可能对应第 4 题 3 行/)).toHaveTextContent('待核对，未判分')
  expect(screen.getByText(/仍需比对原卷/)).toBeVisible()
  const pick = '选择这组 3 条记录'
  const manually = (name: RegExp) => fireEvent.click(screen.getByRole('checkbox', {name}))
  manually(/别处的记录/)
  expect(screen.queryByRole('button', {name: pick})).toBeNull()
  manually(/别处的记录/)
  manually(/中间的记录/)
  manually(/确认来自同一张纸/)
  manually(/孩子在家长讲解后完成/)
  click(pick)
  expect(screen.getByRole('checkbox', {name:/别处的记录/})).not.toBeChecked()
  expect(screen.getByRole('checkbox', {name:/已比对所选 3 条/})).not.toBeChecked()
  expect(screen.getByRole('checkbox', {name:/孩子在家长讲解后完成/})).not.toBeChecked()
  expect(screen.getByRole('button', {name:'录入错题本并安排复测'})).toBeDisabled()
  click('取消选择这组 3 条记录')
  expect(screen.queryByRole('button', {name:/清除已选/})).toBeNull()
  click(pick)
  manually(/前面的记录/)
  expect(screen.getByRole('checkbox', {name:/已比对所选 2 条/})).not.toBeChecked()
  click(pick)
  expect(posts).toEqual([])
  manually(/确认来自同一张纸/)
  manually(/孩子在家长讲解后完成/)
  click('录入错题本并安排复测')
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]).toMatchObject({session_id:'session-1', preview_ids:['a','b','c']})
})

it.each(['missing','duplicate','ambiguous','formal','wrong-session','wrong-child','wrong-last','bad-number','bad-conflict','unverified'])(
  'does not offer or apply an unsafe set (%s)', async kind => {
    const subset: unknown[] = [frame('b','普通记录')]
    const first = frame('a', '其他孩子或其他课的内容')
    if (kind === 'ambiguous') subset.push(first, first)
    else if (kind === 'formal') subset.push({artifact_id:'a', created_at:now, text:'正式页'})
    else if (kind === 'wrong-session') subset.push({...first,session_id:'session-2'})
    else if (kind === 'wrong-child') subset.push({...first,child_id:'other'})
    else if (kind !== 'missing') subset.push(first)
    const hint = { ...suggestion }
    if (kind === 'duplicate') hint.source_preview_ids = ['b','b','c']
    if (kind === 'wrong-last') hint.source_preview_ids = ['a','c','b']
    if (kind === 'bad-number') hint.groups = [{number:0, line_count:1, conflict_count:0}]
    if (kind === 'bad-conflict') hint.groups = [{number:2, line_count:1, conflict_count:2}]
    if (kind === 'unverified') hint.review_required = false
    showGroup(() => [{...suggestionTarget, suggested_work:hint}, ...subset])
    fireEvent.click(await screen.findByRole('checkbox',{name:/最近的记录/}))
    expect(screen.getByRole('button', {name:'清除已选 1 条'})).toBeVisible()
    expect(screen.queryByRole('button', {name:/选择这组/})).toBeNull()
    expect(screen.queryByText(/作答可能对应/)).toBeNull()
    if (kind.startsWith('wrong-') && kind !== 'wrong-last') expect(screen.queryByText(first.text)).toBeNull()
  })

it('keeps a flickering preview readable but outside selection, figure lookup and printed-pair linking after refresh', async () => {
  let history = false
  const a = frame('a', '保留闪动时读到的文字')
  const posts = showGroup(() => [
    {...suggestionTarget, printed_pair:{previous_preview_id:'a',question_count:4,recovered_numbers:[1]}},
    frame('b', '普通记录'), history ? {...a,review_only:true,history_reason:'fixed_flicker'} : a, warning,
  ])
  fireEvent.click(await screen.findByRole('button', {name:'选择这组 3 条记录'}))
  history = true
  click('刷新纸面记录')
  const preview = await screen.findByRole('article', {name:'仅供回看的纸面预览'})
  expect(preview).toHaveTextContent(a.text)
  expect(preview).toHaveTextContent('画面闪动')
  expect(within(preview).queryByRole('checkbox')).toBeNull()
  expect(screen.getByRole('article',{name:/仅供核对的纸页/})).toHaveTextContent('画质警告')
  expect(screen.queryByRole('button', {name:/选择这组/})).toBeNull()
  expect(screen.queryByText(/相邻画面题文对齐/)).toBeNull()
  expect(screen.getByRole('checkbox', {name:/已比对所选 0 条/})).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox', {name:/最近的记录/}))
  expect(screen.getByRole('button', {name:'清除已选 1 条'})).toBeVisible()
  fireEvent.change(screen.getByRole('combobox', {name:'选择作业日期'}), {target:{value:'session-2'}})
  await screen.findByText('另一堂课')
  expect(screen.queryByRole('button', {name:/选择这组|清除已选/})).toBeNull()
  expect(screen.queryByText(a.text)).toBeNull()
  expect(posts).toEqual([])
})

it('links the adjacent complementary pair only, keeps opt-out and requires paper confirmation', async()=>{
  async function request<T>(path:string): Promise<T> {
    if(path.endsWith('/assisted-page-previews?include_published=true')) return {sessions:[{session_id:'s',started_at:now,status:'completed'}]} as T
    if(path.includes('&offset=0')) return {items:[
      {...frame('c','后半题目'),printed_pair:{previous_preview_id:'b',question_count:4,recovered_numbers:[2]}},
      {...frame('b','前半题目'),printed_pair:{previous_preview_id:'a',question_count:3,recovered_numbers:[1]}},
      frame('a','更早的一帧')
    ]} as T
    return {items:[]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('checkbox',{name:/后半题目/}))
  expect(screen.getByRole('checkbox',{name:/前半题目/})).toBeChecked()
  expect(screen.getByRole('checkbox',{name:/更早的一帧/})).not.toBeChecked()
  expect(screen.getByRole('checkbox',{name:/已比对所选 2 条/})).not.toBeChecked()
  fireEvent.click(screen.getByRole('checkbox',{name:/前半题目/}))
  expect(screen.getByRole('checkbox',{name:/已比对所选 1 条/})).not.toBeChecked()
})

it('keeps the two readings next to one editor and never saves a guessed answer', async()=>{
  const page={...receipt,written_response_candidates:[{text:'36÷6=60）',line_key:'f'.repeat(64),binding:'page_only',
    reading_conflict:true,same_frame_reread:{text:'36÷6=6（个）'}}]}
  let writes=0
  async function request<T>(path:string, init?:RequestInit):Promise<T>{
    if (init?.method==='POST') writes++
    if (path.endsWith('include_published=true')) return {sessions:[]} as T
    if (path.endsWith('/sheet-1')) return page as T
    return {items:[page]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('button',{name:/已入 1 道/}))
  const pair=await screen.findByRole('group',{name:'同一行的两种读数'})
  expect(pair).toHaveTextContent('整行识别36÷6=60）同一行局部复读36÷6=6（个）')
  expect([...pair.querySelectorAll('mark')].map(el=>el.textContent)).toEqual(['0','（个'])
  fireEvent.click(screen.getByRole('button',{name:'对照原卷核对这行'}))
  click('试填局部读数')
  expect(screen.getByLabelText('原卷上的笔迹')).toHaveValue('36÷6=6（个）')
  fireEvent.change(screen.getByLabelText('原卷上的笔迹'),{target:{value:'手动核对'}})
  expect(screen.queryByText('试填整行读数')).toBeNull()
  expect(writes).toBe(0)
})

it('prefills only the disputed symbol in the original row and never overwrites manual edits', async()=>{
  const page={...receipt,written_response_candidates:[{text:'８ ÷ 2 ÷ 3',line_key:'d'.repeat(64),binding:'page_only',
    operator_reread:{original_symbol:'÷',index:3,alternate_symbols:['+','#'],review_required:true}}]}
  let writes=0
  async function request<T>(path:string, init?:RequestInit):Promise<T>{
    if (init?.method==='POST') writes++
    if (path.endsWith('include_published=true')) return {sessions:[]} as T
    if (path.endsWith('/sheet-1')) return page as T
    return {items:[page]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('button',{name:/已入 1 道/}))
  fireEvent.click(await screen.findByRole('button',{name:'对照原卷核对这行'}))
  click('试填「+」')
  expect(screen.getByLabelText('原卷上的笔迹')).toHaveValue('８ ÷ 2 + 3')
  expect(screen.queryByText('试填「#」')).toBeNull()
  fireEvent.change(screen.getByLabelText('原卷上的笔迹'),{target:{value:'8-2+3'}})
  expect(screen.queryByText('试填「÷」')).toBeNull()
  expect(writes).toBe(0)
})

it('confirms the paper, selects complementary frames, retries the same action and reads questions back from the parent endpoint', async () => {
  const attempts: Record<string, unknown>[] = []
  let persisted = false
  const seen: string[] = []
  async function request<T>(path: string, options?: RequestInit): Promise<T> {
    seen.push(path)
    if (!path.startsWith('/v1/parent/children/grade-four/')) throw Error('wrong child')
    if (path.endsWith('/assisted-page-previews?include_published=true')) return { sessions: [{ session_id: 'session-1', started_at: now, status: 'completed' }] } as T
    if (path.includes('&offset=0')) return { items: [frame('a', '左半页题目'), frame('other', '另一组题目', 'other')], has_more: true } as T
    if (path.includes('&offset=2')) return { items: [frame('b', '右半页题目', 'independent-anchor')], has_more: false } as T
    if (options?.method === 'POST') {
      attempts.push(JSON.parse(options.body as string))
      persisted = true
      if (attempts.length === 1) throw Error('reply lost after commit')
      return { ...receipt, questions: [] } as T
    }
    if (path.endsWith('/sheet-1')) return receipt as T
    return { items: persisted ? [receipt] : [] } as T
  }
  const view = render(<ParentAssistedPage child={child} request={request}/>)
  expect(seen).toEqual(['/v1/parent/children/grade-four/worksheet-photo-review'])
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('checkbox', { name: /左半页题目/ }))
  expect(screen.getByRole('checkbox', { name: /另一组题目/ })).toHaveAccessibleName(/请与已选记录核对是否同一面/)
  click('较早记录')
  fireEvent.click(await screen.findByRole('checkbox', { name: /右半页题目/ }))
  fireEvent.change(screen.getByLabelText('学科'), { target: { value: '数学' } })
  fireEvent.change(screen.getByLabelText('讲解人'), { target: { value: 'mother' } })
  fireEvent.change(screen.getByLabelText(/原卷本页共几道题/), { target: { value: '3' } })
  fireEvent.change(screen.getByLabelText(/原卷题号/), { target: { value: '14、13、12' } })
  expect(screen.getByRole('button', { name: /录入错题本并安排复测/ })).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox', { name: /孩子在妈妈讲解后完成/ }))
  expect(screen.getByRole('button', { name: /录入错题本并安排复测/ })).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox', { name: /确认来自同一张纸/ }))
  click('录入错题本并安排复测')
  await screen.findByText(/暂时无法确认保存结果/)
  click('录入错题本并安排复测')
  const shown = await screen.findByRole('article', { name: '错题本入本结果' })
  expect(within(shown).getByText(/服务端核对后的完整题干/)).toBeInTheDocument()
  expect(within(shown).getByText('妈妈讲解后完成 · 待独立复测')).toBeInTheDocument()
  expect(within(shown).getByText(/第 13 题 · 还缺完整的题目文字/)).toBeInTheDocument()
  expect(within(shown).getByText(/请补拍原卷第 13 题的题号和开头，并在同一画面带上「还要走多少米」/)).toBeInTheDocument()
  expect(within(shown).getByText(/是否属于本页仍待核对/)).toBeInTheDocument()
  expect(within(shown).getByRole('region', { name: '读到的题干片段' })).toHaveTextContent('还要走多少米？缺已知条件')
  expect(within(shown).getByRole('region', { name: '读到的题干片段' })).toHaveTextContent('（2）还剩几个？缺大题题干，请把题号、已知条件和这条小问一起拍入')
  const work = within(shown).getByRole('region', { name: '纸面作答待核对' })
  expect(within(shown).getByRole('region',{name:'云端新读到的笔迹，题号待核对'})).toHaveTextContent('14+15=30')
  expect(within(shown).getByRole('region',{name:'未读清的笔迹'})).toHaveTextContent('纸面下部')
  expect(work).not.toHaveTextContent('14+15=30')
  expect(work).toHaveTextContent('24+18=42所属题目待核对')
  expect(work).toHaveTextContent('63÷7=9位于第 12 题下方，读数待核对')
  expect(work).toHaveTextContent('同一位置前后读数不同，可能有改写，请对照原卷确认最后的写法')
  expect(work).toHaveTextContent('其他帧读作 63÷7=8')
  expect(work).toHaveTextContent('运算符待核对，同一处笔迹读作「÷」「+」')
  expect(work).toHaveTextContent('局部复读为 (24+18)=42')
  expect(work).toHaveTextContent('本机整行与局部笔迹复读一致 (24+18)=42')
  expect(within(shown).getByText(/从同次采集的 2 张画面找回/)).toBeTruthy()
  expect(within(shown).getByRole('region', { name: '纸面作答待核对' })).toHaveTextContent('56÷8=7第 12 题下方的算式 · 书写者待核对')
  expect(attempts).toHaveLength(2)
  expect(attempts[0]).toEqual(attempts[1])
  expect(attempts[0]).toEqual({ session_id: 'session-1', preview_ids: ['a', 'b'], expected_count: 3, expected_question_numbers: [12, 13, 14],
    subject: '数学', helper: 'mother', whole_page_assisted: true, parent_confirms_same_page: true, client_action_id: expect.stringMatching(/^[a-f0-9-]{36}$/) })
  view.unmount()
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('button', { name: /已入 1 道/ }))
  await screen.findByText(/服务端核对后的完整题干/)
  expect(attempts).toHaveLength(2)
})

it('expands the complete saved OCR locally without selecting, uploading or submitting a warning page', async () => {
  const calls: string[] = []
  const submitted: Record<string, unknown>[] = []
  async function request<T>(path: string, options?: RequestInit): Promise<T> {
    calls.push(path)
    if (path.endsWith('/worksheet-photo-review')) return {child_id: child.child_id, enabled:false, available:false, version:'0'} as T
    if (path.endsWith('/assisted-page-previews?include_published=true')) return {sessions:[
      {session_id:'session-1',started_at:now}, {session_id:'other', started_at:'2026-11-28T12:00:00Z'},
    ]} as T
    if (path.includes('session_id=session-1')) return {items:[warning,
      {...frame('clean', '清晰的预览题干'), printed_pair:{previous_preview_id:warning.artifact_id,question_count:2,recovered_numbers:[1]}},
    ]} as T
    if (path.includes('session_id=other')) return {items:[{...warning,artifact_id:'empty',text:null}]} as T
    if (options?.method === 'POST') { submitted.push(JSON.parse(String(options.body))); return receipt as T }
    if (path.endsWith('/sheet-1')) return receipt as T
    return {items:[]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  const card = await screen.findByRole('article',{name:/仅供核对的纸页/})
  expect(card).toHaveTextContent('画质警告')
  expect(card).toHaveTextContent('页边有未核实的笔迹')
  expect(card).toHaveTextContent('整页识别 26+74=48 · 局部复读 -26+74=48')
  expect(card).toHaveTextContent('不能作为完整题目入本或安排复测')
  expect(within(card).queryByRole('checkbox')).toBeNull()
  expect(card).not.toHaveTextContent('末行')
  const requests = calls.length
  const view = within(card).getByRole('button',{name:/查看识别全文/})
  expect(view).toHaveAttribute('type','button')
  expect(view).toHaveAttribute('aria-expanded','false')
  fireEvent.click(view)
  expect(view).toHaveAttribute('aria-expanded','true')
  expect(document.getElementById(view.getAttribute('aria-controls')!)?.textContent).toBe(warning.text)
  expect(screen.getByRole('button',{name:'录入错题本并安排复测'})).toBeDisabled()
  fireEvent.click(within(card).getByRole('button',{name:/收起识别全文/}))
  expect(card).not.toHaveTextContent('末行')
  expect(calls).toHaveLength(requests)
  fireEvent.click(view)
  fireEvent.change(screen.getByLabelText('选择作业日期'),{target:{value:'other'}})
  expect(await screen.findByText(/这一页没有可读文字/)).toBeVisible()
  expect(screen.queryByText(/末行/)).toBeNull()
  expect(screen.queryByRole('button',{name:/查看识别全文/})).toBeNull()
  expect(submitted).toHaveLength(0)
  fireEvent.change(screen.getByLabelText('选择作业日期'),{target:{value:'session-1'}})
  fireEvent.click(await screen.findByRole('checkbox', {name:/清晰的预览题干/}))
  expect(screen.getByRole('button',{name:'清除已选 1 条'})).toBeVisible()
  fireEvent.click(screen.getByRole('checkbox',{name:/确认来自同一张纸/}))
  fireEvent.click(screen.getByRole('checkbox',{name:/孩子在家长讲解后完成/}))
  click('录入错题本并安排复测')
  await screen.findByRole('article',{name:'错题本入本结果'})
  expect(submitted).toHaveLength(1)
  expect(submitted[0].preview_ids).toEqual(['clean'])
  expect(submitted[0]).not.toHaveProperty('artifact_id')
  expect(JSON.stringify(submitted)).not.toMatch(/quality-only|几何练习|末行/)
  expect(calls.some(path => path.includes('/cloud-review'))).toBe(false)
})

it('reads interleaved printed lines by figure and subpart locally, independently of the selected work', async () => {
  const first = {figure:'图4-9', lines:['如图4-9，长方形的长是8厘米，','宽是5厘米。'], parts:[
    {number:1, lines:['（1）长方形的周长是','多少？']},
    {number:2, lines:['（2）长方形的面积是','多少？']}
  ]}
  const second = {figure:'图4-10', lines:['如图4-10，画出对称轴。'], parts:[]}
  const text = [first.lines[0], ...second.lines, first.lines[1], first.figure, ...first.parts[0].lines,
    second.figure, ...first.parts[1].lines, '页尾保留在全文'].join('\n')
  const calls: string[] = []
  async function request<T>(path:string): Promise<T> {
    calls.push(path)
    if (path.endsWith('/assisted-page-previews?include_published=true')) return {sessions:[{session_id:'s',started_at:now}]} as T
    if (path.includes('&offset=0')) return {items:[
      {...warning, text, paper_sections:[first, second]}, frame('clean','可选的普通题干')
    ], has_more:true} as T
    if (path.includes('&offset=2')) return {items:[{...warning, artifact_id:'older', text:'另一张纸', paper_sections:[first]}]} as T
    return {items:[]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  const clean = await screen.findByRole('checkbox',{name:/可选的普通题干/})
  fireEvent.click(clean)
  const card = within(screen.getByRole('article',{name:/仅供核对的纸页/}))
  expect(card.getByText(/图号不代表题号/)).toBeVisible()
  expect(card.queryByRole('checkbox')).toBeNull()
  const requestCount = calls.length
  const figure = card.getByRole('button',{name:first.figure})
  fireEvent.click(figure)
  expect(figure).toHaveAttribute('aria-expanded','true')
  const region = card.getByRole('region',{name:/图4-9/})
  expect(region.textContent).toContain(first.lines.join('\n'))
  expect(region).not.toHaveTextContent('对称轴')
  for (const part of first.parts) expect(region.textContent).toContain(part.lines.join('\n'))
  click('第 2 问')
  expect(region).toHaveTextContent('面积')
  expect(region).not.toHaveTextContent('周长')
  expect(region).toHaveTextContent('宽是5厘米')
  click('第 1 问')
  expect(region).toHaveTextContent('周长')
  expect(region).not.toHaveTextContent('面积')
  click(second.figure)
  expect(figure).toHaveAttribute('aria-expanded','false')
  expect(card.getByText(second.lines[0])).toBeVisible()
  expect(card.queryByRole('group',{name:'选读小问'})).toBeNull()
  fireEvent.click(figure)
  expect(card.getByRole('button',{name:'全部小问'})).toHaveAttribute('aria-pressed','true')
  const full = card.getByRole('button',{name:/查看识别全文/})
  fireEvent.click(full)
  expect(document.getElementById(full.getAttribute('aria-controls')!)?.textContent).toBe(text)
  expect(figure).toHaveAttribute('aria-expanded','false')
  fireEvent.click(figure)
  expect(full).toHaveAttribute('aria-expanded','false')
  expect(card.queryByText(/页尾保留在全文/)).toBeNull()
  expect(card.getAllByRole('button').every(button => button.getAttribute('type') === 'button')).toBe(true)
  expect(clean).toBeChecked()
  expect(screen.getByRole('button',{name:'清除已选 1 条'})).toBeVisible()
  expect(calls).toHaveLength(requestCount)
  click('较早记录')
  expect(await screen.findByText('另一张纸')).toBeVisible()
  expect(screen.queryByRole('button',{name:first.figure})).toBeNull()
  click('较新记录')
  expect(await screen.findByRole('button',{name:first.figure})).toHaveAttribute('aria-expanded','false')
  expect(screen.queryByRole('group',{name:'选读小问'})).toBeNull()
})

it('distinguishes two captures of the same figure by their own timestamp and OCR', async () => {
  async function request<T>(path:string): Promise<T> {
    if (path.endsWith('/assisted-page-previews?include_published=true')) return {sessions:[{session_id:'s',started_at:now}]} as T
    if (path.includes('&offset=0')) return {items:[7,3].map(i => {
      const text = `如图4-9，边长是${i}厘米。`
      return {...warning, artifact_id:`snapshot-${i}`, created_at:`2026-11-30T11:00:0${i}Z`, text,
        paper_sections:[{figure:'图4-9', lines:[text], parts:[]}]}
    })} as T
    return {items:[]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  const [latest, older] = await screen.findAllByRole('button',{name:'图4-9'})
  expect(latest).toHaveAccessibleDescription(/:07 · 已保存整页/)
  expect(older).toHaveAccessibleDescription(/:03 · 已保存整页/)
  fireEvent.click(latest)
  expect(older).toHaveAttribute('aria-expanded','false')
  fireEvent.click(older)
  const [first, second] = screen.getAllByRole('region',{name:/图4-9/})
  expect(first).toHaveTextContent(/:07.*7厘米/)
  expect(second).toHaveTextContent(/:03.*3厘米/)
  fireEvent.click(latest)
  expect(second).toBeVisible()
})

it('jumps to the latest readable capture in this batch and replaces the index on paging, refresh and session change', async () => {
  function capture(figure:string, i:number) {
    const text = `如${figure}，求边长为${i}厘米的正方形的面积。`
    return {...warning, artifact_id:`snapshot-${i}`, created_at:`2026-11-30T11:00:${i}Z`, text,
      paper_sections:[{figure, lines:[text], parts:[]}]}
  }
  const batch = [...Array.from({length:14}, (_,i) => frame(String(i),'普通预览')),
    capture('图4-9',11), capture('图4-9',19), capture('图4-10',17), {...capture('图4-9',22), text:'文字有差异'}]
  const calls: string[] = []
  let refreshed = false
  async function request<T>(path:string): Promise<T> {
    calls.push(path)
    if (path.endsWith('/assisted-page-previews?include_published=true')) return {sessions:[
      {session_id:'s',started_at:now}, {session_id:'other',started_at:'2026-11-29T11:00:00Z'}
    ]} as T
    if (path.includes('session_id=other')) return {items:[frame('no-figures','没有图号')]} as T
    if (path.includes('&offset=0')) return {items:refreshed ? [capture('图6',41)] : batch, has_more:true} as T
    if (path.includes('&offset=18')) return {items:[capture('图5',31)]} as T
    return {items:[]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  const summary = await screen.findByText('按图号定位 · 本批 2 个图号')
  const menu = summary.closest('details')!
  expect(menu.closest('.assisted-page-frames')).toBeNull()
  const before = calls.length
  fireEvent.click(summary)
  expect(menu.open).toBe(true)
  const shortcuts = within(menu).getAllByRole('button')
  expect(shortcuts.map(button => button.textContent)).toEqual(['图4-9','图4-10'])
  expect(shortcuts[0]).toHaveAccessibleName(/定位图4-9.*:19/)
  fireEvent.click(shortcuts[0])
  expect(menu.open).toBe(false)
  const [older, newer] = screen.getAllByRole('button',{name:'图4-9'})
  expect(newer).toHaveFocus()
  expect(newer).toHaveAttribute('aria-expanded','true')
  expect(older).toHaveAttribute('aria-expanded','false')
  expect(screen.getByRole('region',{name:/图4-9/})).toHaveTextContent('19厘米')
  fireEvent.click(summary)
  fireEvent.click(shortcuts[0])
  expect(newer).toHaveFocus()
  expect(newer).toHaveAttribute('aria-expanded','true')
  expect(calls).toHaveLength(before)
  expect(screen.queryByRole('button',{name:/清除已选/})).toBeNull()
  click('较早记录')
  fireEvent.click(await screen.findByText('按图号定位 · 本批 1 个图号'))
  expect(screen.getByRole('button',{name:/定位图5/})).toBeVisible()
  expect(screen.queryByRole('button',{name:/定位图4/})).toBeNull()
  click('较新记录')
  expect(await screen.findByText('按图号定位 · 本批 2 个图号')).toBeVisible()
  expect(screen.queryByRole('region',{name:/图4-9/})).toBeNull()
  refreshed = true
  click('刷新纸面记录')
  fireEvent.click(await screen.findByText('按图号定位 · 本批 1 个图号'))
  expect(screen.getByRole('button',{name:/定位图6/})).toBeVisible()
  expect(screen.queryByRole('button',{name:/定位图4/})).toBeNull()
  fireEvent.change(screen.getByLabelText('选择作业日期'),{target:{value:'other'}})
  expect(await screen.findByText('没有图号')).toBeVisible()
  expect(screen.queryByText(/按图号定位/)).toBeNull()
})

it('compares only the other validated stem for this figure in this batch and resets when switching figures', async () => {
  const sections = ['peer', 'missing', 'not-same-figure', 'invalid-lines', 'selectable'].map((id,i) => ({
    figure:`图${i+1}`, lines:[`如图${i+1}，正方形的边长是8厘米。`], parts:[], numeric_conflict_with:id
  }))
  const peerText = '如图1，正方形的边长是3厘米。'
  const peer = {...warning, artifact_id:'peer', created_at:'2026-11-30T11:00:01Z',
    text:peerText+'\n（1）计算面积。\n另一张纸的作答', paper_sections:[
      {figure:'图1', lines:[peerText], parts:[{number:1,lines:['（1）计算面积。']}]}
    ]}
  const calls: string[] = []
  async function request<T>(path:string): Promise<T> {
    calls.push(path)
    if (path.endsWith('/assisted-page-previews?include_published=true')) return {sessions:[{session_id:'s',started_at:now}]} as T
    if (path.includes('&offset=0')) return {items:[
      {...warning, text:sections.flatMap(s=>s.lines).join('\n'), paper_sections:sections}, peer,
      {...peer, artifact_id:'not-same-figure'}, {...peer, artifact_id:'invalid-lines', text:'另一条文字',
        paper_sections:[{figure:'图4', lines:['错误的来源'], parts:[]}]},
      {artifact_id:'selectable',created_at:now,text:'普通页',paper_sections:[{figure:'图5',lines:['普通页'],parts:[]}]}
    ]} as T
    return {items:[]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  const card = within((await screen.findAllByRole('article',{name:/仅供核对的纸页/}))[0])
  const before = calls.length
  fireEvent.click(card.getByRole('button',{name:'图1'}))
  const region = card.getByRole('region',{name:/图1/})
  expect(region).toHaveTextContent('数字或符号读法不一致')
  expect(region).not.toHaveTextContent(peerText)
  const compare = card.getByRole('button',{name:'对照另一条'})
  expect(compare).toHaveAttribute('type','button')
  fireEvent.click(compare)
  expect(region).toHaveTextContent(/本条.*:07.*8厘米.*另一条.*:01.*3厘米/)
  expect(region).not.toHaveTextContent(/计算面积|另一张纸的作答/)
  for (const figure of ['图2','图3','图4','图5']) {
    fireEvent.click(card.getByRole('button',{name:figure}))
    expect(card.getByText(/相似题干的数字或符号读法不一致/)).toBeVisible()
    expect(card.queryByRole('button',{name:/对照另一条|收起对照/})).toBeNull()
    expect(card.queryByText(/3厘米/)).toBeNull()
  }
  fireEvent.click(card.getByRole('button',{name:'图1'}))
  expect(card.getByRole('button',{name:'对照另一条'})).toHaveAttribute('aria-expanded','false')
  fireEvent.click(card.getByRole('button',{name:/查看识别全文/}))
  expect(card.queryByText(/3厘米/)).toBeNull()
  expect(calls).toHaveLength(before)
})

it('retains original OCR when figure groups are empty, ambiguous or malformed', async () => {
  const text = '如图3，看图作答。'
  const section = {figure:'图3', lines:[text], parts:[]}
  const invalid = [[], {}, [null, {...section, parts:[null]}, {...section, figure:'图4', parts:[{number:1,lines:['不同的纸']}]},
    {...section, figure:'图5', lines:[]}], [section, section]]
  async function request<T>(path:string): Promise<T> {
    if (path.endsWith('/assisted-page-previews?include_published=true')) return {sessions:[{session_id:'s',started_at:now}]} as T
    if (path.includes('&offset=0')) return {items:invalid.map((paper_sections,i) => ({
      ...warning, artifact_id:`page-${i}`, text, paper_sections
    }))} as T
    return {items:[]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  const buttons = await screen.findAllByRole('button',{name:/查看识别全文/})
  expect(buttons).toHaveLength(invalid.length)
  expect(screen.queryByText('按图号选读')).toBeNull()
  for (const button of buttons) {
    fireEvent.click(button)
    expect(document.getElementById(button.getAttribute('aria-controls')!)?.textContent).toBe(text)
  }
})

it('clears a stale formal selection when a refreshed page is marked review only', async () => {
  let changed = false
  const mutations: string[] = []
  async function request<T>(path: string, options?: RequestInit): Promise<T> {
    if (options?.method === 'POST') mutations.push(path)
    if (path.endsWith('/assisted-page-previews?include_published=true')) return {sessions:[{session_id:'session-1',started_at:now}]} as T
    if (path.includes('session_id=')) return {items:[changed ? warning :
      {artifact_id:warning.artifact_id,created_at:now,text:'前次显示的整页'}]} as T
    return {items:[]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('checkbox',{name:/前次显示的整页/}))
  fireEvent.click(screen.getByRole('checkbox',{name:/确认来自同一张纸/}))
  fireEvent.click(screen.getByRole('checkbox',{name:/孩子在家长讲解后完成/}))
  expect(screen.getByRole('button',{name:'录入错题本并安排复测'})).toBeEnabled()
  changed = true
  click('刷新纸面记录')
  expect(await screen.findByText(/已取消选择/)).toBeVisible()
  expect(screen.getByRole('checkbox',{name:/确认来自同一张纸/})).not.toBeChecked()
  expect(screen.getByRole('button',{name:'录入错题本并安排复测'})).toBeDisabled()
  expect(mutations).toEqual([])
})

it('records a saved page from a session without previews and reads its receipt', async () => {
  let submitted: Record<string, unknown> | undefined
  async function request<T>(path: string, options?: RequestInit): Promise<T> {
    if (path.endsWith('/assisted-page-previews?include_published=true')) return { sessions: [{ session_id: 'session-1', started_at: now, status: 'completed' }] } as T
    if (path.includes('?session_id=')) return { items: [{ artifact_id: 'saved-paper', created_at: now, text: '合成几何练习' }] } as T
    if (options?.method === 'POST') { submitted = JSON.parse(options.body as string); return receipt as T }
    if (path.endsWith('/sheet-1')) return receipt as T
    return { items: [] } as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('checkbox', { name: /已保存的纸页.*合成几何练习/ }))
  fireEvent.click(screen.getByRole('checkbox', { name: /确认来自同一张纸/ }))
  fireEvent.click(screen.getByRole('checkbox', { name: /孩子在家长讲解后完成/ }))
  click('录入错题本并安排复测')
  await screen.findByRole('article', { name: '错题本入本结果' })
  expect(submitted).toMatchObject({ session_id: 'session-1', preview_ids: [], artifact_id: 'saved-paper' })
})

it('ignores delayed results after switching children and binds the empty view to the selected child', async () => {
  let deliver!: (value: unknown) => void
  const seen: string[] = []
  function request<T>(path: string): Promise<T> {
    seen.push(path)
    if (path.includes('grade-four') && path.includes('?session_id=')) return new Promise(resolve => { deliver = value => resolve(value as T) })
    if (path.endsWith('/assisted-page-previews?include_published=true')) return Promise.resolve({ sessions: path.includes('grade-four')
      ? [{ session_id: 'session-1', started_at: now, status: 'active' }] : [] } as T)
    return Promise.resolve({ items: [] } as T)
  }
  const view = render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  await waitFor(() => expect(deliver).toBeTypeOf('function'))
  view.rerender(<ParentAssistedPage child={{ ...child, child_id: 'sibling' }} request={request}/>)
  await screen.findByText('还没有可录入的纸面作业。')
  await act(async () => deliver({ items: [frame('private', '上一名孩子的题干')], has_more: false }))
  expect(screen.queryByText('上一名孩子的题干')).not.toBeInTheDocument()
  expect(seen.some(path => path.includes('/sibling/'))).toBe(true)
})

it('rechecks a persisted partial page with its original consent and preserves the action across a lost reply', async () => {
  const old = { ...receipt, preview_ids: ['source'], expected_question_numbers: [12,13,14], parent_confirms_same_page: false }
  const attempts: Record<string,unknown>[] = []
  let result = old
  async function request<T>(path: string, options?: RequestInit): Promise<T> {
    if (options?.method === 'POST') {
      attempts.push(JSON.parse(options.body as string))
      result = { ...old, recognized_count: 3, complete:true }
      if (attempts.length === 1) throw Error('lost reply')
      return result as T
    }
    if (path.endsWith('include_published=true')) return { sessions: [] } as T
    if (path.endsWith('/sheet-1')) return result as T
    return {items:[result]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('button', {name:/已入 1 道/}))
  const recheck = await screen.findByRole('button', {name:'用已保存的采集重新核对本页'})
  fireEvent.click(recheck)
  await screen.findByText('核对结果暂未读回，可以重试。')
  fireEvent.click(recheck)
  await screen.findByText('已核齐本页题目。')
  expect(attempts).toHaveLength(2)
  expect(attempts[1]).toEqual(attempts[0])
  expect(attempts[1]).toMatchObject({preview_ids:['source'],helper:'mother',parent_confirms_same_page:false,
    expected_question_numbers:[12,13,14],expected_count:3})
})

it('compares a new session capture with an old fragment and reads the amended page', async () => {
  const paper = {...receipt,preview_ids:['older-frame']}
  const newer = {...frame('newer','补拍题号及需要比对的文字'),created_at:'2026-12-02T12:00:00Z'}
  let partial = true
  const attempts: Record<string,unknown>[] = []
  async function request<T>(path:string,init?:RequestInit):Promise<T> {
    if (path.endsWith('/printed-recapture')) {
      attempts.push(JSON.parse(init?.body as string))
      if (attempts.length === 1) throw {code:'ASSISTED_PAGE_RECAPTURE_UNCONFIRMED'}
      partial=false
      return {...paper,recognized_count:2} as T
    }
    if (path.endsWith('/assisted-page-previews')) return {sessions:[{session_id:'new-session',started_at:newer.created_at}]} as T
    if (path.includes('session_id=new-session')) return {items:[{...warning,created_at:newer.created_at},newer],has_more:false} as T
    if (path.endsWith('include_published=true')) return {sessions:[]} as T
    if (path.endsWith('/sheet-1')) return {...paper,partial_questions:partial ? paper.partial_questions : [],recognized_count:partial ? 1 : 2} as T
    return {items:[paper]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('button',{name:/已入 1 道/}))
  fireEvent.click(await screen.findByRole('button',{name:'用新拍的题首补全这道题'}))
  fireEvent.change(await screen.findByLabelText('选择补拍画面'),{target:{value:'newer'}})
  expect(screen.queryByRole('option',{name:/几何练习/})).toBeNull()
  expect(screen.getByText('补拍题号及需要比对的文字')).toBeTruthy()
  expect(screen.getByRole('button',{name:'核对并补全题干'})).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox',{name:/我已对照原卷/}))
  click('核对并补全题干')
  await screen.findByText(/这张补拍和原片段还对不上/)
  click('核对并补全题干')
  await screen.findByText(/已入错题本 2 道/)
  expect(attempts[0]).toEqual(attempts[1])
  expect(attempts[0]).toMatchObject({partial_id:'f1',source_session_id:'new-session',preview_id:'newer',parent_confirms_original_page:true})
})

const tail = {
  partial_id:'tail', observed_text:'剩下的图书平均分给四个班级，每个班级还能分到多少本图书？',
  missing:['question_start_unconfirmed'], full_recapture:{expected_number:13,overlap:'剩下的图书平均分给四个班级'}
}

it('requests a complete original question for a possible tail, retries safely and reads the resulting page without sending text', async () => {
  const fragments = [1,2,3].map(i=>({partial_id:'part'+i, observed_text:'片段'+i, missing:['layout_unresolved']}))
  const paper = {...receipt,expected_question_numbers:[12,13],expected_count:2,preview_ids:['already-used'],
    questions:[{...receipt.questions[0],question_text:'12. 1.5 米长的绳子'}], partial_questions:[...fragments,tail]}
  const unavailable = [
    frame('already-used','已经选入的画面'),{...frame('history','历史回看'),review_only:true,history_reason:'interrupted'},
    {...frame('foreign','其他学生的画面'),child_id:'another'}, {...frame('stale','过早画面'),created_at:'2026-11-29T00:00:00Z'}]
  const complete = {...frame('new','13. 图书馆新到 80 本书，借出 20 本。'+tail.observed_text),created_at:'2026-12-02T12:00:00Z'}
  const amended = {...paper,partial_questions:[],pending:[],recognized_count:2,complete:true,
    questions:[...paper.questions,{mistake_id:'second',number:13,question_text:'图书馆新到 80 本书，借出 20 本。'+tail.observed_text}]}
  const posts:Record<string,unknown>[] = []
  let captured = false
  let saved = false
  async function request<T>(path:string,init?:RequestInit):Promise<T> {
    if (path.endsWith('/printed-recapture')) {
      posts.push(JSON.parse(init?.body as string))
      if (posts.length === 1) throw {code:'ASSISTED_PAGE_RECAPTURE_UNCONFIRMED'}
      if (posts.length === 2) return paper as T
      saved = true
      return amended as T
    }
    if (path.endsWith('/assisted-page-previews')) return {sessions:[{session_id:'later',started_at:complete.created_at}]} as T
    if (path.includes('session_id=later')) return {items:captured ? [...unavailable,complete] : unavailable} as T
    if (path.endsWith('include_published=true')) return {sessions:[]} as T
    if (path.endsWith('/sheet-1')) return (saved ? amended : paper) as T
    return {items:[saved ? amended : paper]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('button',{name:/已入 1 道/}))
  expect(await screen.findByText(/还缺第 13 题。若这段是该题结尾/)).toHaveTextContent('画面需含「'+tail.full_recapture.overlap+'」')
  expect(screen.getByText(/第 12 题\s+1\.5 米长的绳子/)).toBeVisible()
  click('查看第 13 题的补拍提示')
  expect(screen.getByRole('button',{name:'用新拍的整道题补全题干'})).toHaveFocus()
  expect(screen.queryByText(/请将题号和第一行/)).toBeNull()
  click('用新拍的整道题补全题干')
  expect(await screen.findByText(/这一组里没有新补拍/)).toHaveTextContent('整道题拍全')
  captured = true
  click('刷新补拍记录')
  const select = await screen.findByLabelText('选择补拍画面')
  expect(within(select).getAllByRole('option')).toHaveLength(2)
  fireEvent.change(select,{target:{value:'new'}})
  expect(screen.getByRole('button',{name:'核对并补全题干'})).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox',{name:/我已对照原卷.*完整题干/}))
  click('核对并补全题干')
  expect(await screen.findByText(/这张补拍和原片段还对不上/)).toHaveTextContent('题号、完整题干和题尾一起拍全')
  click('核对并补全题干')
  expect(await screen.findByText(/暂未读回补拍结果/)).toHaveTextContent('可以重试同一张')
  expect(screen.queryByText(/已入错题本 2 道/)).toBeNull()
  click('核对并补全题干')
  await screen.findByText(/已入错题本 2 道/)
  expect(screen.queryByText(/若这段是该题结尾/)).toBeNull()
  expect(posts[0]).toEqual({partial_id:'tail',source_session_id:'later',preview_id:'new',parent_confirms_original_page:true,
    client_action_id:expect.any(String)})
  expect(posts).toEqual([posts[0],posts[0],posts[0]])
})

it('never invents a recapture target, labels a tail from another number, or replaces a possible historical reading', async () => {
  const fragments = [ {...tail,full_recapture:undefined}, {...tail,number:14}, {...tail,missing:['orphan_subquestion']},
    {...tail,full_recapture:{expected_number:0,overlap:'题尾'}}, {...tail,full_recapture:{expected_number:13,overlap:' '}},
    {...tail,possible_printed_reading:receipt.partial_questions[0].possible_printed_reading} ]
  const paper = {...receipt,partial_questions:fragments.map((part,i) => ({...part,partial_id:String(i)}))}
  async function request<T>(path:string):Promise<T> {
    if (path.endsWith('include_published=true')) return {sessions:[]} as T
    return (path.endsWith('/sheet-1') ? paper : {items:[paper]}) as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('button',{name:/已入 1 道/}))
  expect(await screen.findByRole('button',{name:'用新拍的题首补全这道题'})).toBeVisible()
  expect(screen.queryByRole('button',{name:'用新拍的整道题补全题干'})).toBeNull()
  expect(screen.queryByText(/若这段是该题结尾/)).toBeNull()
})

it.each(['previous','other-line','text','question','no-row'])('keeps an unsaved correction open on a mismatched %s receipt',async mismatch=>{
  const row={...receipt.written_response_candidates[0],line_key:'a'.repeat(64),parent_review_revision:2}
  const page={...receipt,written_response_candidates:[row]}
  async function request<T>(path:string,init?:RequestInit):Promise<T> {
    if (path.endsWith('/handwriting-reviews')) {
      const body=JSON.parse(init?.body as string)
      return {...page,written_response_candidates:mismatch==='no-row'?[]:[{...row,
        line_key:mismatch==='other-line'?'b'.repeat(64):row.line_key,
        parent_review_revision:mismatch==='previous'?2:3,
        parent_review:{text:mismatch==='text'?'旧记录':body.text,question_mistake_id:mismatch==='question'?'mistake-1':null}
      }]} as T
    }
    if (path.endsWith('include_published=true')) return {sessions:[]} as T
    if (path.endsWith('/sheet-1')) return page as T
    return {items:[page]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('button',{name:/已入 1 道/}))
  fireEvent.click(await screen.findByRole('button',{name:'对照原卷核对这行'}))
  fireEvent.change(screen.getByLabelText('原卷上的笔迹'),{target:{value:'我刚刚改的内容'}})
  click('保存家长核对')
  expect(await screen.findByText(/暂未读回核对记录/)).toBeVisible()
  expect(screen.getByLabelText('原卷上的笔迹')).toHaveValue('我刚刚改的内容')
})

it('shows scoped cloud evidence and keeps parent corrections separate from machine readings', async () => {
  const baseRow = {...receipt.written_response_candidates[1],line_key:'a'.repeat(64),region_source_id:'one',
    parent_review_revision:0,parent_review:null}
  let version=0, reviewed=false, cloud=false
  const row = () => ({...baseRow,parent_review_revision:version,parent_review:reviewed ?
    {text:'63÷7=8',number:12,section:'应用题',question_mistake_id:'mistake-1'} : null,
    cloud_readings:cloud ? [{status:'conflicts',reading:'63÷7=8'}] : [],
    source_line_cloud_readings:cloud ? [{status:'conflicts',reading:'63÷7=8（支） 17+5=22（支）'}] : []})
  const page=()=>({...receipt,preview_ids:['one'],written_response_candidates:[row()]})
  async function request<T>(path:string,init?:RequestInit):Promise<T> {
    if (path.endsWith('/one/cloud-review')) {
      const bound={manifest_sha256:'a'.repeat(64),source_frame_sha256:'b'.repeat(64),source_ocr_sha256:'c'.repeat(64)}
      if (init?.method!=='POST') return {status:'ready',preview_id:'one',...bound,
        rows:[{role:'work',local_text:'63÷7=9',line_index:1},{role:'printed',local_text:'一共有多少支铅笔？',line_index:2}]} as T
      expect(JSON.parse(init.body as string)).toEqual({manifest_sha256:bound.manifest_sha256})
      cloud=true
      return {request_id:'preview:one', region_review:{...bound,rows:[{status:'conflicts'},{status:'unreadable'}]}} as T
    }
    if (path.endsWith('/handwriting-reviews')) {
      const body=JSON.parse(init?.body as string)
      expect(body.expected_revision).toBe(version)
      expect(body.line_key).toBe(baseRow.line_key)
      reviewed=body.action==='save'
      if (reviewed) expect(body).toMatchObject({text:'63÷7=8',question_mistake_id:'mistake-1'})
      version++;return page() as T
    }
    if (path.endsWith('include_published=true')) return {sessions:[]} as T
    if (path.endsWith('/sheet-1')) return page() as T
    return {items:[page()]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('button',{name:/已入 1 道/}))
  fireEvent.click(await screen.findByRole('button',{name:'查看云端复读范围（作答第 1 行）'}))
  expect(await screen.findByText(/印刷题文 · 一共有多少支铅笔/)).toBeVisible()
  expect(cloud).toBe(false)
  fireEvent.click(screen.getByRole('button',{name:'确认发送这 2 个区域'}))
  await screen.findByText(/云端与本地读法有分歧/)
  expect(screen.getByText(/同一原行的云端读数（含其他算式）/)).toHaveTextContent('17+5=22（支）')
  click('对照原卷核对这行')
  fireEvent.change(screen.getByLabelText('原卷上的笔迹'),{target:{value:'63÷7=8'}})
  fireEvent.change(screen.getByLabelText('这行属于哪道题'),{target:{value:'mistake-1'}})
  click('保存家长核对')
  await screen.findByText(/家长对照原卷记录/)
  click('撤销这条家长核对')
  await waitFor(()=>expect(screen.queryByText(/家长对照原卷记录/)).toBeNull())
  expect(screen.getByText(/云端与本地读法有分歧/)).toBeTruthy()
})

it('offers a source-scoped preflight for a printed fragment without handwriting',async()=>{
  const page={...receipt,preview_ids:['one'],written_response_candidates:[],
    partial_questions:receipt.partial_questions.map(p=>({...p,region_source_id:'one'}))}
  const calls:string[]=[]
  async function request<T>(path:string,init?:RequestInit):Promise<T>{
    if(path.endsWith('/cloud-review')){
      calls.push(init?.method ?? 'GET')
      return {status:'ready',preview_id:'one',manifest_sha256:'a'.repeat(64),
        rows:[{role:'printed',line_index:0,local_text:'工人已完成第一段路程。'}]} as T
    }
    if(path.endsWith('include_published=true'))return {sessions:[]} as T
    if(path.endsWith('/sheet-1'))return page as T
    return {items:[page]} as T
  }
  render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  fireEvent.click(await screen.findByRole('button',{name:/已入 1 道/}))
  fireEvent.click(await screen.findByRole('button',{name:'查看云端复读范围（题干片段 1）'}))
  expect(await screen.findByText(/印刷题文 · 工人已完成第一段路程/)).toBeVisible()
  click('取消')
  expect(calls).toEqual(['GET'])
})

const figure = {
  figure_label: '图4-9', question_number: null, printed_conditions: ['两个正方形'],
  marks: [{ kind: 'segment', origin: 'uncertain' }, { kind: 'partition', origin: 'possible_added' }],
  visibility: 'readable', status: 'needs_review',
}

it('shows only reviewable geometry for the active child and hides it during or after withdrawal', async () => {
  const setting = { child_id: child.child_id, enabled: true, available: true, recipient: '1'.repeat(64),
    recipient_host: 'vision.example.org', model: 'deepseek-test', version: 'a'.repeat(32) }
  let revoke!: () => void
  async function request<T>(path: string, options?: RequestInit): Promise<T> {
    if (path.endsWith('/worksheet-photo-review')) {
      if (options?.method === 'PUT') {
        await new Promise<void>(resolve => { revoke = resolve })
        setting.enabled = false
        setting.version = 'b'.repeat(32)
      }
      return { ...setting } as T
    }
    if (path.includes('session_id=')) return { items: [
      { ...frame('one','预览记录'), geometry: [figure] },
      { artifact_id: 'two', text: '正式记录', created_at: now, geometry: [{ ...figure, figure_label: '图4-10' }] },
    ] } as T
    if (path.endsWith('include_published=true')) return { sessions: [{ session_id: 's', started_at: now }] } as T
    return { items: [] } as T
  }
  const view = render(<ParentAssistedPage child={child} request={request}/>)
  click('核对纸面作业')
  expect(await screen.findByText(/图4-9 · 图形可见/)).toBeVisible()
  expect(screen.getByText(/图4-10 · 图形可见/)).toBeVisible()
  const groups = screen.getAllByRole('group', {name:'图面线索待核对'})
  expect(groups).toHaveLength(2)
  expect(groups[0]).toHaveTextContent('题干条件 · 两个正方形')
  expect(groups[0]).toHaveTextContent('可能后添 · 1 条分割线')
  expect(groups[0]).toHaveTextContent('来源待核对 · 1 条线段')
  expect(groups[0]).toHaveTextContent('无法判断谁画了线，不评分，也不更新掌握情况')
  fireEvent.click(screen.getByRole('checkbox',{name:/预览记录/}))
  fireEvent.click(screen.getByRole('checkbox',{name:/允许自动用题区照片复读/}))
  expect(screen.queryByText(/图4-9/)).toBeNull()
  await act(async () => revoke())
  expect(await screen.findByText(/果果的题区照片复读 · 未开启/)).toBeVisible()
  expect(await screen.findByRole('checkbox',{name:/预览记录/})).toBeChecked()
  expect(screen.queryByText(/图4-9/)).toBeNull()
  setting.enabled = true
  view.rerender(<ParentAssistedPage child={{...child, child_id:'sibling', nickname:'另一位'}} request={request}/>)
  expect(await screen.findByText(/未能核对题区照片复读设置/)).toBeVisible()
  expect(screen.queryByText(/图4-9|vision.example.org|果果的题区照片复读/)).toBeNull()
  expect(screen.queryByRole('checkbox',{name:/允许自动用题区照片复读/})).toBeNull()
})

it('excludes invalid, ambiguous and unfiltered figures or attributed strokes', () => {
  const {rerender, container} = render(<GeometryReview geometry={null}/>)
  for (const data of [
    undefined, [null], [figure, figure], [{...figure, panel_sha256:'not-for-display'}],
    [{...figure, status:'approved'}], [{...figure, visibility:'unreadable'}], [{...figure, figure_label:'原始文字'}],
    [{...figure, question_number:'1'}], [{...figure, printed_conditions:['答案是三角形']}],
    [{...figure, marks:[{kind:'segment', origin:'child'}]}],
    [{...figure, marks:[{kind:'segment', origin:'uncertain', points:[[1, 2]]}]}],
  ]) {
    rerender(<GeometryReview geometry={data}/>)
    expect(container).toBeEmptyDOMElement()
  }
  rerender(<GeometryReview geometry={[{...figure, visibility:'unreadable', marks:[], printed_conditions:[]}]}/>)
  expect(screen.getByText(/图形看不清，请对照原卷/)).toBeVisible()
})
