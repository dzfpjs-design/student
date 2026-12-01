import { useEffect, useRef, useState } from 'react'
import { requestParentLocal } from './api'
import { bookSubjects } from './MistakeBookBrowse'
import type { ChildProfile } from './types'

type Request = typeof requestParentLocal
type Session = { session_id: string; started_at: string; status: string }
type Preview = { preview_id: string; anchor_id: string; created_at: string; text: string; question_count: number }
type FormalPage = { artifact_id: string; created_at: string; text: string | null }
type PaperRecord = Preview | FormalPage
const recordId = (record: PaperRecord) => 'artifact_id' in record ? record.artifact_id : record.preview_id
type Helper = 'mother' | 'father' | 'guardian'
type Page = {
  page_id: string; child_id: string; session_id: string; subject: string; helper: Helper
  expected_count: number | null; recognized_count: number; complete: boolean; created_at: string
  needs_independent_retest: boolean; observation: string
  preview_ids?: string[]; artifact_id?: string | null; expected_question_numbers?: number[]; parent_confirms_same_page?: boolean
  sources?: { source_id: string; created_at: string }[]
  questions: { mistake_id: string; number: number | null; section: string; question_text: string; corroborating_preview_ids?: string[]; source_ids?: string[] }[]
  pending: { reason: string; number?: number | null; section?: string }[]
  partial_questions?: { partial_id: string; observed_text: string; missing: string[]; number?: number | null
    possible_printed_reading?: { number: number; question_text: string; source_ids: string[]; page_association: 'unconfirmed' } }[]
  written_response_candidates?: {
    text: string; basis: string; binding: string; binding_basis?: string; authorship?: string; number?: number | null
    reading_conflict?: boolean; notation_uncertain?: boolean; agreed_equation?: string; disputed_component?: 'unit'
    region_question?: { number: number; section: string }; alternative_readings?: { text: string }[]
    source_line_readings?: { text: string }[]
    notation_reread?: { text: string; original_symbol: string; alternate_symbol: string; review_required: boolean }
    operator_reread?: { original_symbol: string; alternate_symbols: string[]; review_required: boolean }
  }[]
}
const helpers = { mother: '妈妈', father: '爸爸', guardian: '家长' }
const time = (value: string): string => new Date(value).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })

// The path is part of the state so a previous child's or session's result never flashes during a new read.
function useRead<T>(request: Request, path: string, revision = 0) {
  const [result, setResult] = useState<{ path: string; revision: number; data?: T; failed?: boolean }>()
  const [attempt, retry] = useState(0)
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    setResult(old => old?.path === path && old.data ? { path, revision, data: old.data } : { path, revision })
    void request<T>(path, { cache: 'no-store', signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setResult({ path, revision, data }) })
      .catch(() => { if (!controller.signal.aborted) setResult({ path, revision, failed: true }) })
    return () => controller.abort()
  }, [request, path, revision, attempt])
  return { ...(result?.path === path ? result : {}), retry: () => retry(n => n + 1) }
}

function Retry({ children, onClick }: { children: string; onClick: () => void }) {
  return <div role="alert">{children} <button type="button" className="secondary-button" onClick={onClick}>重试读取</button></div>
}

const pendingReasons: Record<string, string> = {
  ambiguous_course_reference: '无法确定题目对应的课程练习', unverified_course_reference: '还需核对与课程练习的对应关系',
  incomplete_course_question: '课程练习的题文不完整', structured_reading_unavailable: '采集记录里还没有可核对的完整题目',
  orphan_subquestion: '小问缺少对应的大题题干', shared_exercise_boundary: '相邻题目的分界需要核对',
  unresolved_fragment: '有一段文字尚未匹配到题目', unconfirmed_fragment: '有一段题文缺少足够的来源支持',
  historical_support_unavailable: '先前补入的题干需要重新核对，已暂停复测',
  conflicting_readings: '不同采集记录的题文有出入', conflicting_question: '新读到的题文与已入本内容有出入',
  incomplete_question: '题干有缺失', expected_question_unresolved: '还缺完整的题目文字',
  expected_count_mismatch: '已识别数量与本页总题数不符', expected_numbers_mismatch: '已识别题号与原卷不符',
  question_total_unconfirmed: '请核对原卷并补充全页题数或题号'
}

const missingParts: Record<string, string> = {
  question_start_unconfirmed: '请将题号和第一行题干一并拍入', missing_givens: '缺已知条件', question_end_not_seen: '缺问题末尾', layout_unresolved: '行的位置待核对',
  low_ocr_confidence: '部分字迹读不清', frame_edge: '文字在画面边缘', independent_frame_needed: '还需另一帧核对',
  ambiguous_boundary: '题目分界待核对', conflicting_readings: '不同帧的文字有出入', incomplete_question: '题干待补全',
  question_structure_unconfirmed: '数量和问句已读到，题意待核对', layout_gap_unconfirmed: '此处有较大留白，分题待核对'
}

function PageReceipt({ page }: { page: Page }) {
  const sources = new Map(page.sources?.map(s => [s.source_id, time(s.created_at)]))
  return <article className="assisted-page-receipt" aria-label="错题本入本结果">
    <h4>{page.subject || '纸面作业'} · 已入错题本 {page.recognized_count} 道{page.expected_count != null && ` / 全页 ${page.expected_count} 道`}</h4>
    <p>{page.observation === 'completed_with_parent_explanation' && `${helpers[page.helper] || '家长'}讲解后完成`}{page.needs_independent_retest && ' · 待独立复测'}</p>
    {page.questions.length > 0 && <ol>{page.questions.map(q => <li key={q.mistake_id}>{q.section && `${q.section} `}{q.number != null && `第 ${q.number} 题　`}{q.question_text}
      {!!q.corroborating_preview_ids?.length && <small className="assisted-page-source">从同次采集的 {q.corroborating_preview_ids.length} 张画面找回了完整题干。</small>}
      {!!q.source_ids?.some(id => sources.has(id)) && <small className="assisted-page-source">采集时间　{q.source_ids.map(id => sources.get(id)).filter(Boolean).join('、')}</small>}</li>)}</ol>}
    {!!page.partial_questions?.length && <section aria-label="读到的题干片段"><h5>读到的题干片段</h5>
      <ul>{page.partial_questions.map(p => <li key={p.partial_id}>{p.number != null && `第 ${p.number} 题　`}{p.observed_text}
        <small className="assisted-page-source">{p.missing.map(code => missingParts[code] || '待核对原卷').join(' · ')}</small>
        {p.possible_printed_reading && <details><summary>其他画面读到了相似题文，点开与原卷核对</summary>
          <p>{p.possible_printed_reading.question_text}</p>
          <small>{p.possible_printed_reading.source_ids.length} 张画面的读值一致，是否属于本页仍待核对。</small>
        </details>}</li>)}</ul></section>}
    {!!page.written_response_candidates?.length && <section aria-label="纸面作答待核对"><h5>纸面作答待核对</h5>
      <ul>{page.written_response_candidates.map((line, index) => <li key={index}>{line.text}
        <small className="assisted-page-source">{line.binding === 'question' && line.number != null ? `第 ${line.number} 题` : line.region_question ? `位于第 ${line.region_question.number} 题下方，读数待核对` : '所属题目待核对'}
          {line.binding === 'question' && line.binding_basis === 'same_frame_print_and_work_region' && '下方的算式'}
          {line.binding_basis === 'same_frame_reread_segment' && '下方的算式（已按笔迹区域复读）'}
          {line.binding_basis === 'corroborated_print_and_work_region' && '下方的算式（多帧核对）'}
          {line.authorship === 'unverified' && ' · 书写者待核对'}
          {' · '}{line.basis === 'separate_ink' ? '按笔迹颜色识别' : '按书写位置识别'}
          {line.reading_conflict && ' · 同一处笔迹有不同读数'}
          {line.notation_uncertain && ' · 算式符号待核对'}</small>
        {line.agreed_equation && line.disputed_component === 'unit' && <small className="assisted-page-source">数与算符复读一致　{line.agreed_equation} · 单位待核对</small>}
        {line.notation_reread?.review_required && <small className="assisted-page-source">局部复读为 {line.notation_reread.text}，其中「{line.notation_reread.original_symbol}」也可能是「{line.notation_reread.alternate_symbol}」，请对照原卷确认。</small>}
        {line.operator_reread?.review_required && <small className="assisted-page-source">运算符待核对，同一处笔迹读作「{[line.operator_reread.original_symbol, ...line.operator_reread.alternate_symbols].join('」「')}」。</small>}
        {line.alternative_readings?.map(r => <small key={r.text} className="assisted-page-source">其他帧读作　{r.text}</small>)}
        {line.source_line_readings?.map(r => <small key={r.text} className="assisted-page-source">原图整行读作　{r.text}</small>)}</li>)}</ul></section>}
    {page.complete ? <p>已核齐本页题目。</p> : <><strong>待补录</strong>
      {page.pending.length > 0 ? <ul>{page.pending.map((p, i) => <li key={i}>{p.section && `${p.section} `}{p.number != null && `第 ${p.number} 题 · `}{pendingReasons[p.reason] ?? '请核对原卷，补充能看清题干和题号的采集记录'}</li>)}</ul> : <p>请核对原卷，补充清晰的采集记录。</p>}</>}
  </article>
}

function numbered(raw: string): number[] | null {
  if (!raw.trim()) return []
  const words = raw.trim().split(/[\s,，、]+/)
  const numbers = words.map(Number)
  return words.every(w => /^[1-9]\d{0,2}$/.test(w)) && numbers.every(n => n <= 100) && new Set(numbers).size === numbers.length
    ? numbers.sort((a, b) => a - b) : null
}

// Same acknowledged page and options produce one idempotent request even after renderer restart.
async function actionId(childId: string, payload: object): Promise<string> {
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify([childId, payload]))))
  digest[6] = (digest[6] & 15) | 80
  digest[8] = (digest[8] & 63) | 128
  const h = Array.from(digest.slice(0, 16), byte => byte.toString(16).padStart(2, '0')).join('')
  return [h.slice(0, 8), h.slice(8, 12), h.slice(12, 16), h.slice(16, 20), h.slice(20)].join('-')
}

function PageForm({ child, session, base, request, onSaved }: {
  child: ChildProfile; session: string; base: string; request: Request; onSaved: (page: string) => void
}) {
  const [offsets, setOffsets] = useState([0])
  const offset = offsets[offsets.length - 1]
  const frames = useRead<{ items: PaperRecord[]; has_more: boolean }>(request, `${base}/assisted-page-previews?session_id=${encodeURIComponent(session)}&offset=${offset}&include_published=true`)
  const [selected, setSelected] = useState<PaperRecord[]>([])
  const [subject, setSubject] = useState('')
  const [helper, setHelper] = useState<Helper>('guardian')
  const [count, setCount] = useState('')
  const [numbers, setNumbers] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [samePage, setSamePage] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef(false)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  const wanted = numbered(numbers)
  const countValid = !count || (/^[1-9]\d{0,2}$/.test(count) && Number(count) <= 100 && (wanted?.length ?? 0) <= Number(count))
  const anchor = (p: Preview) => p.anchor_id || p.preview_id
  function toggle(frame: PaperRecord) {
    setSelected(old => old.some(p => recordId(p) === recordId(frame)) ? old.filter(p => recordId(p) !== recordId(frame)) : [...old, frame])
    setSamePage(false)
    setConfirmed(false)
    setError('')
  }
  async function save() {
    if (pending.current || !confirmed || !samePage || !selected.length || !wanted || !countValid) return
    pending.current = true
    setSaving(true)
    setError('')
    const formal = selected.find((p): p is FormalPage => 'artifact_id' in p)
    const payload = { session_id: session, preview_ids: selected.filter((p): p is Preview => 'preview_id' in p).map(p => p.preview_id).sort(),
      ...(formal ? { artifact_id: formal.artifact_id } : {}), whole_page_assisted: true, parent_confirms_same_page: true,
      helper, ...(subject ? { subject } : {}), ...(count ? { expected_count: Number(count) } : {}), ...(wanted.length ? { expected_question_numbers: wanted } : {}) }
    try {
      const client_action_id = await actionId(child.child_id, payload)
      if (!mounted.current) return
      const page = await request<Page>(`${base}/assisted-pages`, { method: 'POST', body: JSON.stringify({ ...payload, client_action_id }) })
      if (!mounted.current) return
      if (page.child_id !== child.child_id || page.session_id !== session || !page.page_id) throw Error('scope')
      onSaved(page.page_id)
      setSelected([])
      setSamePage(false)
      setConfirmed(false)
    } catch (e) {
      if (mounted.current) setError((e as { code?: string })?.code === 'ASSISTED_PAGE_SOURCE_MISMATCH'
        ? '这些记录来自不同的采集时段或纸页。请保留能够共同核对的记录，也可先提交一张最清楚的。' : (e as { code?: string })?.code === 'ASSISTED_PAGE_CONTEXT_CONFLICT'
          ? '请先查看下方已入本记录，核对这页之前登记的讲解人和学科，再补充采集记录。'
          : '暂时无法确认保存结果。可以重试同一组记录，或刷新下方的入本记录。')
    } finally {
      pending.current = false
      if (mounted.current) setSaving(false)
    }
  }
  const items = frames.data?.items ?? []
  return <form onSubmit={e => { e.preventDefault(); void save() }}>
    <fieldset disabled={saving}><legend>选择同一面的纸面记录</legend>
      {frames.failed ? <Retry onClick={frames.retry}>该次作业的采集记录读取失败。</Retry> : !frames.data ? <p role="status">正在读取纸面文字…</p> :
        items.length ? <div className="assisted-page-frames">{items.map(frame => {
          const first = selected[0]
          const checked = selected.some(p => recordId(p) === recordId(frame))
          const formal = 'artifact_id' in frame
          const standalone = first && (formal || 'artifact_id' in first)
          const otherAnchor = first && 'preview_id' in first && !formal && anchor(frame) !== anchor(first)
          return <label key={recordId(frame)} className="assisted-page-frame"><input type="checkbox" checked={checked}
            disabled={!checked && (selected.length >= 32 || Boolean(standalone))} onChange={() => toggle(frame)} /><span><strong>{time(frame.created_at)}</strong> · {formal ? '已保存的纸页（单独选用）' : `初识 ${frame.question_count} 道`}
            {otherAnchor && ' · 请与已选记录核对是否同一面'}<span className="assisted-page-excerpt">{frame.text?.trim() || '此记录暂无可读文字'}</span></span></label>
        })}</div> : <p>此次作业还没有纸面文字记录。</p>}
      <div className="assisted-page-actions">
        {offsets.length > 1 && <button type="button" className="secondary-button" onClick={() => setOffsets(old => old.slice(0, -1))}>较新记录</button>}
        {frames.data?.has_more && items.length > 0 && <button type="button" className="secondary-button" onClick={() => setOffsets(old => [...old, offset + items.length])}>较早记录</button>}
        <button type="button" className="secondary-button" onClick={frames.retry}>刷新纸面记录</button>
        {selected.length > 0 && <button type="button" className="secondary-button" onClick={() => { setSelected([]); setSamePage(false); setConfirmed(false) }}>清除已选 {selected.length} 条</button>}
      </div>
    </fieldset>
    <fieldset disabled={saving}><legend>本页作业</legend>
      <div className="assisted-page-fields">
        <label>学科<select value={subject} onChange={e => setSubject(e.target.value)}><option value="">暂不指定</option>{bookSubjects(child.grade, []).map(s => <option key={s}>{s}</option>)}</select></label>
        <label>讲解人<select value={helper} onChange={e => { setHelper(e.target.value as Helper); setConfirmed(false) }}>{Object.entries(helpers).map(([v, label]) => <option key={v} value={v}>{label}</option>)}</select></label>
        <label>原卷本页共几道题（选填）<input type="number" min="1" max="100" value={count} onChange={e => setCount(e.target.value)}/></label>
        <label>原卷题号（选填）<input value={numbers} onChange={e => setNumbers(e.target.value)} placeholder="如 12、13、14"/></label>
      </div>
      {!count && !numbers.trim() && <p>填写全页题数或题号，便于核对还有哪些题需要补录。</p>}
      {(!countValid || !wanted) && <p role="alert">请输入 1 至 100 的整题数和题号。题号用顿号分隔，题号个数不能超过全页题数。</p>}
      <label className="assisted-page-attest"><input type="checkbox" checked={samePage} disabled={!selected.length} onChange={e => setSamePage(e.target.checked)}/>我已比对所选 {selected.length} 条采集记录，确认来自同一张纸的同一面。</label>
      <label className="assisted-page-attest"><input type="checkbox" checked={confirmed} disabled={!selected.length} onChange={e => setConfirmed(e.target.checked)}/>孩子在{helpers[helper]}讲解后完成本页，需要独立复测。</label>
      <button type="submit" className="primary-button" disabled={saving || !selected.length || !samePage || !confirmed || !countValid || !wanted}>{saving ? '正在保存…' : '录入错题本并安排复测'}</button>
      {error && <p role="alert">{error}</p>}
    </fieldset>
  </form>
}

function RecheckPaper({ page, base, request, onSaved }: { page: Page; base: string; request: Request; onSaved: () => void }) {
  const [status, setStatus] = useState<'idle' | 'saving' | 'failed'>('idle')
  const pending = useRef(false)
  const action = useRef<string | undefined>(undefined)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  if (!page.preview_ids?.length && !page.artifact_id) return null
  async function recheck() {
    if (pending.current) return
    pending.current = true
    setStatus('saving')
    try {
      action.current ??= crypto.randomUUID()
      const body = { session_id: page.session_id, preview_ids: page.preview_ids ?? [], artifact_id: page.artifact_id,
        expected_count: page.expected_count, expected_question_numbers: page.expected_question_numbers ?? [],
        whole_page_assisted: true, parent_confirms_same_page: page.parent_confirms_same_page === true,
        helper: page.helper, subject: page.subject, client_action_id: action.current }
      const saved = await request<Page>(`${base}/assisted-pages`, { method: 'POST', body: JSON.stringify(body) })
      if (saved.page_id !== page.page_id || saved.child_id !== page.child_id || saved.session_id !== page.session_id) throw Error('scope')
      if (mounted.current) {
        action.current = undefined
        setStatus('idle')
        onSaved()
      }
    } catch {
      if (mounted.current) setStatus('failed')
    } finally {
      pending.current = false
    }
  }
  return <><button type="button" className="secondary-button" disabled={status === 'saving'} onClick={recheck}>
    {status === 'saving' ? '正在核对已保存的采集…' : '用已保存的采集重新核对本页'}
  </button>{status === 'failed' && <p role="alert">核对结果暂未读回，可以重试。</p>}</>
}

function PageDesk({ child, request, today }: { child: ChildProfile; request: Request; today?: Session }) {
  const base = `/v1/parent/children/${encodeURIComponent(child.child_id)}/mistake-learning`
  const [revision, refresh] = useState(0)
  const sessions = useRead<{ sessions: Session[] }>(request, `${base}/assisted-page-previews?include_published=true`, revision)
  const history = useRead<{ items: Page[] }>(request, `${base}/assisted-pages`, revision)
  const [session, setSession] = useState('')
  const [page, setPage] = useState('')
  const receipt = useRead<Page>(request, page ? `${base}/assisted-pages/${encodeURIComponent(page)}` : '', revision)
  const available = [...(sessions.data?.sessions ?? [])]
  if (today && !available.some(s => s.session_id === today.session_id)) available.unshift(today)
  const selectedSession = available.find(s => s.session_id === session)?.session_id ?? available[0]?.session_id ?? ''
  const receiptInScope = receipt.data?.child_id === child.child_id && receipt.data?.page_id === page
  return <div className="assisted-page-desk">
    {sessions.failed && <Retry onClick={sessions.retry}>作业日期列表读取失败。</Retry>}
    {selectedSession ? <><label>选择作业日期<select value={selectedSession} onChange={e => setSession(e.target.value)}>
      {available.map(s => <option key={s.session_id} value={s.session_id}>{time(s.started_at)}{s.status === 'active' ? ' · 进行中' : ''}</option>)}</select></label>
      <PageForm key={selectedSession} child={child} base={base} session={selectedSession} request={request} onSaved={id => { setPage(id); refresh(n => n + 1) }}/></>
    : sessions.data ? <p>还没有可录入的纸面作业。</p> : !sessions.failed && <p role="status">正在读取作业日期…</p>}
    <h4>已提交的纸面作业</h4>
    {history.failed ? <Retry onClick={history.retry}>入本记录读取失败。</Retry> : !history.data ? <p role="status">正在读取入本记录…</p> :
      history.data.items.length ? <div className="assisted-page-actions">{history.data.items.filter(p => p.child_id === child.child_id).map(p =>
        <button type="button" className="secondary-button" aria-pressed={p.page_id === page} key={p.page_id} onClick={() => setPage(p.page_id)}>{time(p.created_at)} · {p.subject || '纸面作业'} · 已入 {p.recognized_count} 道</button>)}</div> : <p>尚未提交过纸面作业。</p>}
    {page && (receipt.failed || (receipt.data && !receiptInScope) ? <Retry onClick={receipt.retry}>暂时无法核对保存结果。</Retry> : receipt.data && receiptInScope ?
      <><PageReceipt page={receipt.data}/><RecheckPaper key={page} page={receipt.data} base={base} request={request} onSaved={() => refresh(n => n + 1)}/></> : <p role="status">正在从错题本核对题目…</p>)}
    <button className="secondary-button" type="button" onClick={() => refresh(n => n + 1)}>刷新入本记录</button>
  </div>
}

export function ParentAssistedPage({ child, today, request = requestParentLocal }: { child: ChildProfile; today?: Session; request?: Request }) {
  const [open, setOpen] = useState(false)
  return <section className="parent-panel assisted-page-panel" aria-label="纸面作业入错题本">
    <h2>纸面作业入错题本</h2><button className="secondary-button" type="button" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? '收起纸面作业' : '核对纸面作业'}</button>
    {open && <PageDesk key={child.child_id} child={child} today={today} request={request}/>}
  </section>
}
