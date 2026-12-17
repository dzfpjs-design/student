import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { requestParentLocal } from './api'
import { GeometryReview } from './GeometryReview'
import { ParentWorksheetReadings } from './ParentWorksheetReadings'
import { ParentInterruptedPaperHistory } from './ParentInterruptedPaperHistory'
import { bookSubjects } from './MistakeBookBrowse'
import type { ChildProfile, SuggestedPaperWork } from './types'
import { checkedWorkSuggestion, suggestedWorkText } from './DocumentPageDraft'

type Request = typeof requestParentLocal
type Session = { session_id: string; started_at: string; status: string }
type Preview = { preview_id: string; anchor_id: string; created_at: string; text: string; question_count: number
  review_only?: false
  suggested_work?: SuggestedPaperWork
  printed_pair?: {previous_preview_id: string; question_count: number; recovered_numbers: number[]} }
type FormalPage = { artifact_id: string; created_at: string; text: string | null; suggested_work?: SuggestedPaperWork }
type SelectablePaper = (Preview | FormalPage) & { geometry?: unknown; review_only?: false }
type PaperSection = { figure: string; lines: string[]; parts: { number: number; lines: string[] }[]; numeric_conflict_with?: string }
type WarningPage = FormalPage & {
  question_count: number | null; review_only: true; history_reason?: string; paper_sections?: PaperSection[]; unread_boundary_ink?: boolean
  boundary_sign_review?: { whole: string; crop: string }[]
}
type HistoricalPreview = Omit<Preview, 'review_only'> & { review_only: true; history_reason?: string }
type PaperRecord = (SelectablePaper | WarningPage | HistoricalPreview) & { session_id?: string; child_id?: string }
const recordId = (record: PaperRecord) => 'artifact_id' in record ? record.artifact_id : record.preview_id
function historyReason(reason?: string, formal = false) {
  switch (reason) {
    case 'fixed_flicker': return formal ? '画面闪动时保存的纸页' : '画面闪动时的预览'
    case 'interrupted': return '采集曾中断，文字可能不完整'
    case 'quarantined': return '这条记录已被隔离，暂不能使用'
    case 'source_unverified': return '暂时无法核实原始记录'
    default: return formal ? (reason === undefined ? '画质警告' : '历史纸页') : '历史预览'
  }
}
const inScope = (record: PaperRecord, session: string, child: string) =>
  (record.session_id === undefined || record.session_id === session)
    && (record.child_id === undefined || record.child_id === child)
const isPreview = (record: PaperRecord): record is Preview =>
  (record.review_only === undefined || record.review_only === false) && !('artifact_id' in record)
    && !('history_reason' in record) && typeof record.preview_id === 'string' && !!record.preview_id
type Helper = 'mother' | 'father' | 'guardian'
type CloudReading = { status: 'agrees' | 'conflicts' | 'partial' | 'unreadable'; reading: string }
type ReviewFocus = { component: 'unit' | 'closing_parenthesis' | 'operator'; stroke_observation?: 'same_line_closing_parenthesis' | 'shorter_than_same_line_digit' | 'separate_lower_mark'; supported_unit?: string; pixel_reading?: {text: string}; frame_region?: {x: number; y: number; width: number; height: number} }

type ParentRow = {text: string; question_mistake_id: string | null; number: number | null; section: string; updated_at: string}
type RowRevision = {line_key?: string; parent_review_revision?: number; parent_review?: ParentRow | null
  same_frame_reread?: {text: string}
  inline_kind?: 'after_question' | 'label' | 'possible_label'
  operator_reread?: { index?: number; original_symbol: string; alternate_symbols: string[]; review_required: boolean }}
type Page = {
  page_id: string; child_id: string; session_id: string; subject: string; helper: Helper
  expected_count: number | null; recognized_count: number; complete: boolean; created_at: string
  needs_independent_retest: boolean; observation: string
  preview_ids?: string[]; artifact_id?: string | null; expected_question_numbers?: number[]; parent_confirms_same_page?: boolean
  sources?: { source_id: string; created_at: string }[]
  questions: { mistake_id: string; number: number | null; section: string; question_text: string; corroborating_preview_ids?: string[]; source_ids?: string[]; selected_text_spans?: { source_id: string; role: string }[] }[]
  pending: { reason: string; number?: number | null; section?: string }[]
  partial_questions?: { partial_id: string; observed_text: string; missing: string[]; number?: number | null; region_source_id?: string; cloud_readings?: CloudReading[]
    full_recapture?: { expected_number: number; overlap: string }
    possible_printed_reading?: { number: number; question_text: string; source_ids: string[]; page_association: 'unconfirmed'; recapture_overlap?: string; missing_prefix_length?: number } }[]
  unmatched_cloud_work?: {source_id: string; count: number}[]
  unread_ink_regions?: {zone: string}[]
  cloud_only_candidates?: {source_id: string; reading: string; prepared_region: {x:number; y:number; width:number; height:number}}[]
  detached_parent_reviews?: RowRevision[]
  written_response_candidates?: (RowRevision & {
    text: string; basis: string; binding: string; binding_basis?: string; authorship?: string; number?: number | null
    reading_conflict?: boolean; notation_uncertain?: boolean; agreed_equation?: string; disputed_component?: 'unit'
    reading_review_reason?: 'changed_between_frames' | 'cloud_disagreement'
    boundary_review?: { preceding_number: number; following_number: number }; region_question?: { number: number; section: string }; alternative_readings?: { text: string }[]
    source_line_readings?: { text: string }[]; region_source_id?: string; review_focus?: ReviewFocus; cloud_readings?: CloudReading[]; source_line_cloud_readings?: CloudReading[]
    notation_reread?: { text: string; original_symbol: string; alternate_symbol: string; review_required: boolean }
  })[]
}
const helpers = { mother: '妈妈', father: '爸爸', guardian: '家长' }
const time = (value: string): string => new Date(value).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })

// The path is part of the state so a previous child's or session's result never flashes during a new read.
function useRead<T>(request: Request, path: string, revision: string | number = 0) {
  const [result, setResult] = useState<{ path: string; revision: string | number; data?: T; failed?: boolean }>()
  const [attempt, retry] = useState(0)
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    // Re-reading the same path under another permission must drop the old response immediately.
    setResult(old => typeof revision !== 'string' && old?.path === path && old.data ? { path, revision, data: old.data } : { path, revision })
    void request<T>(path, { cache: 'no-store', signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setResult({ path, revision, data }) })
      .catch(() => { if (!controller.signal.aborted) setResult({ path, revision, failed: true }) })
    return () => controller.abort()
  }, [request, path, revision, attempt])
  return { ...(result?.path === path && (typeof revision !== 'string' || result.revision === revision) ? result : {}), retry: () => retry(n => n + 1) }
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
  orphan_subquestion: '缺大题题干，请把题号、已知条件和这条小问一起拍入',
  question_start_unconfirmed: '请将题号和第一行题干一并拍入', missing_givens: '缺已知条件', question_end_not_seen: '缺问题末尾', layout_unresolved: '行的位置待核对',
  low_ocr_confidence: '部分字迹读不清', frame_edge: '文字在画面边缘', independent_frame_needed: '还需另一帧核对',
  ambiguous_boundary: '题目分界待核对', conflicting_readings: '不同帧的文字有出入', incomplete_question: '题干待补全',
  question_structure_unconfirmed: '数量和问句已读到，题意待核对', layout_gap_unconfirmed: '此处有较大留白，分题待核对'
}

function CloudReadings({ readings }: { readings?: CloudReading[] }) {
  return <>{readings?.map(({ status, reading }, i) => <small className="assisted-page-source" key={i}>
    {status === 'unreadable' ? '云端也未读清这处笔迹，请补拍。' : status === 'agrees' ? '云端与本地读法一致' :
      status === 'conflicts' ? '云端与本地读法有分歧' : '云端只读清了一部分'}{status !== 'unreadable' && reading && `　${reading}`}
  </small>)}</>
}

function FocusHint({ focus }: { focus?: ReviewFocus }) {
  if (!focus) return null
  const r = focus.frame_region
  const horizontal = r && r.x + r.width / 2
  const vertical = r && r.y + r.height / 2
  const where = horizontal !== undefined && vertical !== undefined && horizontal >= 0 && horizontal <= 1 && vertical >= 0 && vertical <= 1
    ? `（原画面${vertical < 1/3 ? '上' : vertical > 2/3 ? '下' : '中'}部${horizontal < 1/3 ? '偏左' : horizontal > 2/3 ? '偏右' : '中央'}）` : ''
  const observation = focus.stroke_observation === 'same_line_closing_parenthesis' ? '与同一行清晰的笔迹比较，这里更像右括号。' :
    focus.stroke_observation === 'shorter_than_same_line_digit' ? '单位末尾的竖笔比这一行写的数字 1 短。' :
    focus.stroke_observation === 'separate_lower_mark' ? '运算符下方可见一笔分开的墨迹。' : ''
  return <small className="assisted-page-source">{observation}{focus.supported_unit && `另一张画面的读法也支持单位「${focus.supported_unit}」。`}补拍时请对准{focus.component === 'unit' ? '算式末尾的单位和括号' :
    focus.component === 'operator' ? '运算符和两侧数字' : '括号、等号和相邻题号'}{where}。</small>
}

type InkScopeRow = {role: 'work' | 'printed'; local_text: string; line_index: number; focus_component?: string}
type InkScope = {status:'ready'; preview_id:string; source_frame_sha256:string; source_ocr_sha256:string; manifest_sha256:string; skipped_regions?:number; rows:InkScopeRow[]}
type InkReceipt = {request_id:string; region_review?: {source_frame_sha256?:string; source_ocr_sha256?:string; manifest_sha256?:string; skipped_regions?:number; rows?:{status:string}[]}}

function CloudPaperRecheck({ childId, sourceId, label, request, refresh }: {
  childId: string; sourceId: string; label: string; request: Request; refresh: () => void
}) {
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [scope, setScope] = useState<InkScope | null>(null)
  const active = useRef<AbortController | null>(null)
  useEffect(() => () => active.current?.abort(), [childId, sourceId])
  async function run(approved?: InkScope) {
    if (active.current) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    setMessage('')
    const route = `/v1/parent/children/${encodeURIComponent(childId)}/document-previews/${encodeURIComponent(sourceId)}/cloud-review`
    try {
      let receipt: InkReceipt
      if (approved) {
        receipt = await request<InkReceipt>(route,{method:'POST',signal:controller.signal,
          body:JSON.stringify({manifest_sha256:approved.manifest_sha256})})
      } else {
        const item = await request<InkScope | {status:'reviewed'; preview_id:string; result:InkReceipt}>(route,{signal:controller.signal})
        if (controller.signal.aborted) return
        if (item.preview_id !== sourceId) throw Error('scope')
        if (item.status === 'ready') {
          if (!/^[a-f0-9]{64}$/.test(item.manifest_sha256) || !item.rows?.length ||
              !item.rows.every(r => r.local_text && (r.role === 'work' || r.role === 'printed'))) throw Error('scope')
          setScope(item)
          return
        }
        if (item.status !== 'reviewed') throw Error('scope')
        receipt = item.result
      }
      if (controller.signal.aborted) return
      const review = receipt?.region_review
      if (!review?.rows?.length || ![`preview:${sourceId}`, `preview:${sourceId}:retry1`, `preview:${sourceId}:retry2`].includes(receipt.request_id) ||
          (approved && (review.manifest_sha256 !== approved.manifest_sha256 || review.rows.length !== approved.rows.length ||
            review.source_frame_sha256 !== approved.source_frame_sha256 || review.source_ocr_sha256 !== approved.source_ocr_sha256))) throw Error('scope')
      const labels: Record<string,string> = {agrees:'与本地一致',conflicts:'两种读法有分歧',partial:'只读清部分',unreadable:'未读清'}
      if (!review.rows.every(r => Object.prototype.hasOwnProperty.call(labels,r.status))) throw Error('scope')
      const counts = Object.entries(labels).flatMap(([code,label]) => {
        const n = review.rows!.filter(r=>r.status===code).length
        return n ? [`${n} 处${label}`] : []
      })
      const skipped = review.skipped_regions ? `另有 ${review.skipped_regions} 处未发送，仍需补拍。` : ''
      setMessage(`云端复读了 ${review.rows.length} 处，${counts.join('，')}。${skipped}`)
      setScope(null)
      refresh()
    } catch (error) {
      if (!controller.signal.aborted) {
        setScope(null)
        const code = (error as {code?: string})?.code
        setMessage(code === 'DOCUMENT_VISION_RECAPTURE_REQUIRED' || code === 'DOCUMENT_VISION_SCOPE_CHANGED' || code === 'DOCUMENT_VISION_CANCELLED'
          ? '笔迹范围已变化或采集已结束。请重新查看范围，必要时补拍原卷。'
          : code === 'DOCUMENT_VISION_UPSTREAM_REJECTED' ? '服务商未处理这次复读，已保留本地读数。可以稍后重试。'
          : code === 'DOCUMENT_VISION_RESPONSE_TRUNCATED' ? '云端在输出完整读数前已停止。请重新查看范围后重试。'
          : code === 'DOCUMENT_VISION_NOT_CONFIGURED' || code === 'DOCUMENT_VISION_CLOUD_NOT_ALLOWED' || code === 'DOCUMENT_VISION_PERMISSION_REQUIRED'
            ? '请在家长设置中检查云端纸面识别及墨迹授权。' : '本次复读结果待核对。请重新查看这张采集记录。')
      }
    } finally { active.current = null; if (!controller.signal.aborted) setBusy(false) }
  }
  return <div>{scope ? <section aria-label="待发送笔迹区域">
    <p>确认后将发送以下 {scope.rows.length} 个区域的黑白笔迹图。下列文字是本机对各区域的读数。</p>
    {!!scope.skipped_regions && <p>另有 {scope.skipped_regions} 处未取得可发送的笔迹区域，仍需补拍。</p>}
    <ol>{scope.rows.map((r,i)=><li key={i}>{r.role === 'work' ? '作答笔迹' : '印刷题文'} · {r.local_text}
      {!!r.focus_component && <small>（含局部放大）</small>}</li>)}</ol>
    <button type="button" className="secondary-button" disabled={busy} onClick={()=>void run(scope)}>确认发送这 {scope.rows.length} 个区域</button>
    <button type="button" className="secondary-button" disabled={busy} onClick={()=>setScope(null)}>取消</button>
    </section> : <button className="secondary-button" type="button" onClick={()=>void run()} disabled={busy}>
      查看云端复读范围（{label}）</button>}
    {message && <p role="status">{message}</p>}</div>
}


type QuestionFragment = NonNullable<Page['partial_questions']>[number]
// Never infer a missing question from the count, fragment or handwriting.
function wholeQuestionHint(part: QuestionFragment) {
  const full = part.full_recapture
  if (!full || part.possible_printed_reading || (part.number != null && part.number !== full.expected_number)
    || part.missing.some(code => code === 'orphan_subquestion' || code === 'question_end_not_seen')
    || !Number.isSafeInteger(full.expected_number) || full.expected_number < 1 || full.expected_number > 999
    || typeof full.overlap !== 'string' || !full.overlap.trim()) return undefined
  return full
}

function PrintedRecapture({ page, partialId, whole, request, refresh }: {
  page: Page; partialId: string; whole?: QuestionFragment['full_recapture']; request: Request; refresh: () => void
}) {
  const [open, setOpen] = useState(false)
  const [session, setSession] = useState('')
  const [preview, setPreview] = useState('')
  const [offset, setOffset] = useState(0)
  const [confirmed, setConfirmed] = useState(false)
  const [feedback, setFeedback] = useState('')
  const [busy, setBusy] = useState(false)
  const flight = useRef<AbortController | null>(null)
  useEffect(() => () => flight.current?.abort(), [])
  const base = `/v1/parent/children/${encodeURIComponent(page.child_id)}/mistake-learning`
  const list = `${base}/assisted-page-previews`
  const sessions = useRead<{sessions: Session[]}>(request,open ? list : '')
  const selectedSession = session || sessions.data?.sessions[0]?.session_id || ''
  const captures = useRead<{items: PaperRecord[]; has_more: boolean}>(request,open && selectedSession ?
    `${list}?session_id=${encodeURIComponent(selectedSession)}&offset=${offset}` : '')
  const batch = captures.data?.items ?? []
  const options = batch.filter(f => inScope(f, selectedSession, page.child_id)).filter(isPreview)
    .filter(f => f.text?.trim() && batch.filter(other => recordId(other) === f.preview_id).length === 1
      && !page.preview_ids?.includes(f.preview_id) && Date.parse(f.created_at) >= Date.parse(page.created_at))
  const chosen = options.find(f => f.preview_id === preview)
  function change() { setPreview(''); setConfirmed(false); setFeedback('') }
  async function submit() {
    if (!chosen || !confirmed || flight.current) return
    const controller = new AbortController()
    flight.current = controller
    setBusy(true)
    setFeedback('')
    try {
      const payload = {partial_id: partialId, source_session_id: selectedSession, preview_id:chosen.preview_id, parent_confirms_original_page:true}
      const client_action_id = await actionId(page.child_id, {page_id:page.page_id,...payload})
      const saved = await request<Page>(`${base}/assisted-pages/${encodeURIComponent(page.page_id)}/printed-recapture`,
        {method:'POST',body:JSON.stringify({...payload,client_action_id}),signal:controller.signal})
      if (saved.child_id !== page.child_id || saved.page_id !== page.page_id || saved.session_id !== page.session_id
        || (whole && !saved.questions.some(q => q.number === whole.expected_number && q.question_text.trim()))) throw Error('scope')
      if (!controller.signal.aborted) { setFeedback('已保存本题，正在读回题卡。'); refresh() }
    } catch (err) {
      const mismatch = (err as {code?:string})?.code === 'ASSISTED_PAGE_RECAPTURE_UNCONFIRMED'
      if (!controller.signal.aborted) setFeedback(whole
        ? (mismatch ? '这张补拍和原片段还对不上。请把题号、完整题干和题尾一起拍全，刷新补拍记录后重试。'
          : '暂未读回补拍结果，可以重试同一张。若题目不全，请将题号和整道题拍全后刷新。')
        : mismatch ? '这张补拍和原片段还对不上。请把题号、题首和上面引号中的文字一起拍入。' : '暂未读回补拍结果，可以重试同一张。')
    } finally { flight.current=null; if (!controller.signal.aborted) setBusy(false) }
  }
  return <div>
    {whole && <p>还缺第 {whole.expected_number} 题。若这段是该题结尾，请把带题号的整道题拍清，画面需含「{whole.overlap}」。</p>}
    <button type="button" className="secondary-button" disabled={busy} aria-expanded={open} onClick={() => setOpen(!open)}>
    {open ? '收起补拍' : whole ? '用新拍的整道题补全题干' : '用新拍的题首补全这道题'}</button>{open && <fieldset className="printed-recapture" disabled={busy}>
    <legend>核对原卷补拍</legend>
    {sessions.failed ? <Retry onClick={sessions.retry}>作业日期读取失败。</Retry> : sessions.data?.sessions.length ?
      <label>补拍作业日期<select value={selectedSession} onChange={e=>{setSession(e.target.value);setOffset(0);change()}}>
        {sessions.data.sessions.map(item=><option key={item.session_id} value={item.session_id}>{time(item.started_at)}</option>)}</select></label>
      : <p>{sessions.data ? '还没有保存的作业采集。' : '正在读取作业日期…'}</p>}
    {captures.failed ? <Retry onClick={captures.retry}>补拍记录读取失败。</Retry> : captures.data &&
      (options.length ? <label>选择补拍画面<select value={preview} onChange={e=>{change();setPreview(e.target.value)}}>
        <option value="">请选择</option>{options.map(f=><option key={f.preview_id} value={f.preview_id}>{time(f.created_at)}　{f.text.slice(0,60)}</option>)}</select></label>
       : <p>这一组里没有新补拍。{whole ? '请将题号和整道题拍全后刷新。' : '拍好题首后可刷新。'}</p>)}
    {chosen && <p>{chosen.text}</p>}
    <div className="assisted-page-actions">
      {offset > 0 && <button type="button" onClick={()=>{change();setOffset(Math.max(0,offset-20))}}>较新的补拍</button>}
      {captures.data?.has_more && <button type="button" onClick={()=>{change();setOffset(offset+20)}}>较早的补拍</button>}
      <button type="button" className="secondary-button" onClick={()=>{change();setSession('');setOffset(0);sessions.retry();captures.retry()}}>刷新补拍记录</button>
    </div>
    <label className="assisted-page-attest"><input type="checkbox" disabled={!chosen} checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>
      我已对照原卷，{whole ? '补拍画面包含同一题的题号、完整题干和上面的题尾。' : '补拍的是上面这道题。'}</label>
    <button type="button" className="primary-button" disabled={!confirmed || !chosen} onClick={submit}>{busy ? '正在核对…' : '核对并补全题干'}</button>
    {feedback && <p role="status">{feedback}</p>}</fieldset>}</div>
}

function operatorOptions(initial: string, review: RowRevision['operator_reread']) {
  if (!review?.review_required || review.index == null || review.original_symbol !== '÷') return []
  // OCR counts normalized non-space code points. Never rewrite digits or a second operator.
  const symbols = Array.from(initial)
  let offset = 0
  for (const [i, ch] of symbols.entries()) {
    if (offset === review.index && ch === review.original_symbol) {
      const allowed = new Set(['÷', '+', '×', '*', '/', '−', '-'])
      return [...new Set([ch, ...review.alternate_symbols])].filter(s => allowed.has(s)).map(symbol =>
        ({ symbol, answer: [...symbols.slice(0, i), symbol, ...symbols.slice(i + 1)].join('') }))
    }
    offset += Array.from(ch.normalize('NFKC').replace(/\s/g, '')).length
  }
  return []
}

function ReadingPair({whole, local}: {whole: string; local: string}) {
  const a=Array.from(whole), b=Array.from(local)
  const limit=Math.min(a.length,b.length)
  let start=0, end=0
  while(start<limit && a[start]===b[start]) start++
  while(end<limit-start && a[a.length-1-end]===b[b.length-1-end]) end++
  function reading(chars:string[]) {
    const stop=chars.length-end
    return <span>{chars.slice(0,start).join('')}{stop>start &&
      <mark>{chars.slice(start,stop).join('')}</mark>}{chars.slice(stop).join('')}</span>
  }
  return <div className="assisted-reading-pair" role="group" aria-label="同一行的两种读数">
    <div><small>整行识别</small>{reading(a)}</div>
    <div><small>同一行局部复读</small>{reading(b)}</div>
  </div>
}

function ParentRowReview({ row, page, initial, detached, request, refresh, onReviewed }: {
  row: RowRevision; page: Page; initial: string; detached?: boolean; request: Request; refresh: () => void
  onReviewed: (lineKey: string) => void
}) {
  const [open,setOpen] = useState(false)
  const [answer,setAnswer] = useState(row.parent_review?.text ?? initial)
  const [question,setQuestion] = useState(row.parent_review?.question_mistake_id ?? '')
  const [feedback,setFeedback] = useState('')
  const [busy,setBusy] = useState(false)
  const flight = useRef<AbortController | null>(null)
  useEffect(() => () => flight.current?.abort(), [])
  if (!row.line_key) return null
  async function save(action: 'save'|'revoke') {
    if (flight.current || !row.line_key || (action === 'save' && !answer.trim())) return
    const controller = new AbortController()
    flight.current=controller
    setBusy(true)
    setFeedback('')
    try {
      const body = {line_key:row.line_key,expected_revision:row.parent_review_revision ?? 0,action,
        ...(action === 'save' ? {text:answer.trim(),question_mistake_id:question || null} : {})}
      const client_action_id=await actionId(page.child_id,{page_id:page.page_id,...body})
      const saved=await request<Page>(`/v1/parent/children/${encodeURIComponent(page.child_id)}/mistake-learning/assisted-pages/${encodeURIComponent(page.page_id)}/handwriting-reviews`,
        {method:'POST',body:JSON.stringify({...body,client_action_id}),signal:controller.signal})
      if (saved.child_id !== page.child_id || saved.page_id !== page.page_id) throw Error('scope')
      const current=(saved.written_response_candidates ?? []).filter(r=>r.line_key===body.line_key)
      const old=(saved.detached_parent_reviews ?? []).filter(r=>r.line_key===body.line_key)
      // Revoking a detached correction removes it from the active list. A
      // current line stays visible and must acknowledge this exact revision.
      if (detached && action==='revoke') {
        if (!Array.isArray(saved.detached_parent_reviews) || current.length || old.length) throw Error('review')
      } else {
        if (old.length || current.length!==1 || current[0].parent_review_revision!==body.expected_revision+1)
          throw Error('review')
        const decision=current[0].parent_review
        if (action==='save'
          ? !decision || decision.text!==body.text || decision.question_mistake_id!==body.question_mistake_id
          : decision!==null) throw Error('review')
      }
      if (!controller.signal.aborted) { onReviewed(row.line_key); setOpen(false); refresh() }
    } catch (err) {
      if (!controller.signal.aborted) {
        if ((err as {status?:number})?.status === 409) {
          setFeedback('记录已有更新，请先刷新再核对。')
        } else setFeedback('暂未读回核对记录，可以重试。')
      }
    } finally {flight.current=null;if (!controller.signal.aborted) setBusy(false)}
  }
  const saved=row.parent_review
  const options=operatorOptions(initial, row.operator_reread)
  const localReading=row.same_frame_reread?.text
  return <div data-review-line={detached ? row.line_key : undefined}>{saved && <p>家长对照原卷记录　{saved.text} · {saved.number == null ? '题号待核对' : `${saved.section || ''}第 ${saved.number} 题`}</p>}
    {!detached && <button type="button" className="secondary-button" aria-expanded={open} disabled={busy} onClick={()=>setOpen(!open)}>
      {open ? '收起核对' : '对照原卷核对这行'}</button>}
    {open && <fieldset disabled={busy}><legend>按原卷记录，不计入孩子独立作答</legend>
      <label>原卷上的笔迹<input maxLength={300} value={answer} onChange={e=>setAnswer(e.target.value)}/></label>
      {localReading && (answer===initial || answer===localReading) &&
        <button type="button" className="secondary-button" onClick={()=>setAnswer(answer===initial ? localReading : initial)}>
          {answer===initial ? '试填局部读数' : '试填整行读数'}
        </button>}
      {options.length > 1 && options.some(o=>o.answer === answer) && <div className="assisted-page-actions">
        <span>对照原卷选择符号，核对整行后再保存。</span>
        {options.map(o=><button type="button" key={o.symbol} aria-pressed={answer===o.answer}
          className="secondary-button" onClick={()=>setAnswer(o.answer)}>试填「{o.symbol}」</button>)}
      </div>}
      <label>这行属于哪道题<select value={question} onChange={e=>setQuestion(e.target.value)}><option value="">暂时无法确定</option>
        {page.questions.filter(q=>q.number!=null).map(q=><option key={q.mistake_id} value={q.mistake_id}>{q.section}第 {q.number} 题　{q.question_text.slice(0,35)}</option>)}
      </select></label><button type="button" className="primary-button" disabled={!answer.trim()} onClick={()=>save('save')}>保存家长核对</button></fieldset>}
    {saved && <button type="button" className="secondary-button" disabled={busy} onClick={()=>save('revoke')}>撤销这条家长核对</button>}
    {feedback && <p role="status">{feedback}<button type="button" className="secondary-button" onClick={refresh}>刷新核对记录</button></p>}</div>
}

function questionLabel(number: number | null | undefined, text: string) {
  if (number == null) return text
  const marker = /^\s*(?:(\d{1,3})[.．、](?!\d)|第\s*(\d{1,3})\s*题)\s*/.exec(text)
  const prompt = marker && Number(marker[1] || marker[2]) === number ? text.slice(marker[0].length) : text
  return `第 ${number} 题　${prompt}`
}

function PageReceipt({ page, request, refresh, onReviewed }: { page: Page; request: Request; refresh: () => void; onReviewed: (lineKey: string) => void }) {
  const supplement = useRef<HTMLLIElement>(null)
  const missingQuestion = page.partial_questions?.map(wholeQuestionHint).find(hint => hint !== undefined)
  const showJump = missingQuestion && (page.partial_questions?.length ?? 0) > 3
  const pendingNotes = !missingQuestion ? page.pending : page.pending.filter(item =>
    !['expected_count_mismatch', 'expected_numbers_mismatch'].includes(item.reason)
    && !(item.reason === 'expected_question_unresolved' && item.number === missingQuestion.expected_number)
    && !(item.reason === 'unresolved_fragment' && page.partial_questions?.length === 1))
  const pending = new Map<string, {work:number[]; printed:number[]}>()
  function mark(id:string, role:'work'|'printed', index:number) {
    const entry = pending.get(id) ?? {work:[],printed:[]}
    entry[role].push(index + 1)
    pending.set(id,entry)
  }
  page.partial_questions?.forEach((part,index) => {
    const id = part.region_source_id
    if (id && page.preview_ids?.includes(id) && !part.cloud_readings?.length && !part.missing.includes('orphan_subquestion')) mark(id,'printed',index)
  })
  page.written_response_candidates?.forEach((line, index) => {
    const id = line.region_source_id
    if (id && page.preview_ids?.includes(id) && !line.cloud_readings?.length && !line.source_line_cloud_readings?.length && !page.unmatched_cloud_work?.some(r=>r.source_id===id) &&
        (line.reading_conflict || line.notation_uncertain || line.operator_reread || line.disputed_component || line.review_focus)) {
      mark(id,'work',index)
    }
  })

  const sources = new Map(page.sources?.map(s => [s.source_id, time(s.created_at)]))
  return <article className="assisted-page-receipt" aria-label="错题本入本结果">
    <h4>{page.subject || '纸面作业'} · 已入错题本 {page.recognized_count} 道{page.expected_count != null && ` / 全页 ${page.expected_count} 道`}</h4>
    <p>{page.observation === 'completed_with_parent_explanation' && `${helpers[page.helper] || '家长'}讲解后完成`}{page.needs_independent_retest && ' · 待独立复测'}</p>
    {showJump && <button type="button" className="secondary-button" onClick={() => {
      const target = supplement.current?.querySelector('button')
      target?.focus({ preventScroll: true })
      supplement.current?.scrollIntoView?.({ block: 'center' })
    }}>查看第 {missingQuestion.expected_number} 题的补拍提示</button>}
    {page.questions.length > 0 && <ol className="paper-confirmed-questions">{page.questions.map(q => <li key={q.mistake_id}>{q.section && `${q.section} `}{questionLabel(q.number, q.question_text)}
      {q.selected_text_spans?.length ? <small className="assisted-page-source">已在所选原页画面中核对题号、开头和后半题文。</small> : !!q.corroborating_preview_ids?.length && <small className="assisted-page-source">从同次采集的 {q.corroborating_preview_ids.length} 张画面找回了完整题干。</small>}
      {!!q.source_ids?.some(id => sources.has(id)) && <small className="assisted-page-source">采集时间　{q.source_ids.map(id => sources.get(id)).filter(Boolean).join('、')}</small>}</li>)}</ol>}
    {!!page.partial_questions?.length && <section aria-label="读到的题干片段"><h5>读到的题干片段</h5>
      <ul>{page.partial_questions.map(p => {
        const whole = wholeQuestionHint(p)
        return <li key={p.partial_id} ref={whole && whole === missingQuestion ? supplement : undefined}>{whole ? p.observed_text : questionLabel(p.number, p.observed_text)}
        {!whole && <small className="assisted-page-source">{p.missing.map(code => missingParts[code] || '待核对原卷').join(' · ')}</small>}
        {p.possible_printed_reading?.recapture_overlap && <p>{!!p.possible_printed_reading.missing_prefix_length &&
          `题首可能少了约 ${p.possible_printed_reading.missing_prefix_length} 个字。`}请补拍原卷第 {p.possible_printed_reading.number} 题的题号和开头，并在同一画面带上「{p.possible_printed_reading.recapture_overlap}」。</p>}
        {(p.possible_printed_reading?.recapture_overlap || whole) &&
          <PrintedRecapture key={whole ? `full-${whole.expected_number}-${whole.overlap}` : 'prefix'}
            page={page} partialId={p.partial_id} whole={whole} request={request} refresh={refresh}/>}
        <CloudReadings readings={p.cloud_readings}/>{p.possible_printed_reading && <details><summary>其他画面读到了相似题文，点开与原卷核对</summary>
          <p>{p.possible_printed_reading.question_text}</p>
          <small>{p.possible_printed_reading.source_ids.length} 张画面的读值一致，是否属于本页仍待核对。</small>
        </details>}</li>})}</ul></section>}
    {!!page.written_response_candidates?.length && <section aria-label="纸面作答待核对"><h5>纸面作答待核对</h5>
      <ul className="assisted-work-rows">{page.written_response_candidates.map((line, index) => <li key={line.line_key ?? index} data-review-line={line.line_key}>
        {line.same_frame_reread ? <ReadingPair whole={line.text} local={line.same_frame_reread.text}/> : line.text}
        <small className="assisted-page-source">{line.binding === 'question' && line.number != null ? `第 ${line.number} 题` : line.region_question ? `位于第 ${line.region_question.number} 题下方，读数待核对` : '所属题目待核对'}
          {line.binding === 'question' && line.binding_basis === 'same_frame_print_and_work_region' && '下方的算式'}
          {line.binding_basis === 'same_frame_reread_segment' && '下方的算式（已按笔迹区域复读）'}
          {line.binding_basis === 'corroborated_print_and_work_region' && '下方的算式（多帧核对）'}
          {line.binding_basis === 'corroborated_work_sequence' && '的连续作答（多张画面的算式顺序、行位置和题目单位相符）'}
          {line.authorship === 'unverified' && ' · 书写者待核对'}
          {' · '}{line.basis === 'separate_ink' ? '按笔迹颜色识别' : '按书写位置识别'}
          {line.reading_conflict && (line.reading_review_reason === 'changed_between_frames'
            ? ' · 同一位置前后读数不同，可能有改写，请对照原卷确认最后的写法'
            : line.reading_review_reason === 'cloud_disagreement' ? ' · 云端和本机读数不同，请核对算式和题号'
            : line.inline_kind === 'possible_label' ? ' · 行首可能是标记，请核对第一个数从哪里开始'
            : line.inline_kind === 'after_question' ? ' · 题干后紧接算式，请核对书写内容和单位'
            : line.inline_kind === 'label' ? ' · 行首带标记，请核对算式和单位'
            : ' · 同一处笔迹有不同读数')}
          {line.notation_uncertain && ' · 算式符号待核对'}</small>
        {line.agreed_equation && line.disputed_component === 'unit' && <small className="assisted-page-source">数与算符复读一致　{line.agreed_equation} · 单位待核对</small>}
        {line.notation_reread?.review_required && <small className="assisted-page-source">局部复读为 {line.notation_reread.text}，其中「{line.notation_reread.original_symbol}」也可能是「{line.notation_reread.alternate_symbol}」，请对照原卷确认。</small>}
        {line.operator_reread?.review_required && <small className="assisted-page-source">运算符待核对，同一处笔迹读作「{[line.operator_reread.original_symbol, ...line.operator_reread.alternate_symbols].join('」「')}」。</small>}
        {line.boundary_review && <small className="assisted-page-source">这行位于第 {line.boundary_review.preceding_number}、{line.boundary_review.following_number} 题交界，补拍时请带上两道题的题号。</small>}
        {line.review_focus?.pixel_reading && <small className="assisted-page-source">本机整行与局部笔迹复读一致　{line.review_focus.pixel_reading.text}</small>}
        <CloudReadings readings={line.cloud_readings}/><FocusHint focus={line.review_focus}/>
        {line.source_line_cloud_readings?.map((r,i) => <small key={i} className="assisted-page-source">
          同一原行的云端读数（含其他算式）　{r.status === 'unreadable' ? '这行未读清' : r.reading}</small>)}
        {line.alternative_readings?.map(r => <small key={r.text} className="assisted-page-source">其他帧读作　{r.text}</small>)}
        {line.source_line_readings?.map(r => <small key={r.text} className="assisted-page-source">原图整行读作　{r.text}</small>)}
        {(line.parent_review || line.review_focus || line.reading_conflict || line.notation_uncertain || line.operator_reread || line.binding === 'page_only') &&
          <ParentRowReview key={`${line.line_key}:${line.parent_review_revision}`} row={line} page={page} initial={line.text} request={request} refresh={refresh} onReviewed={onReviewed}/>}
      </li>)}</ul></section>}
    {[...pending].map(([id,entry]) => {
      const label = [entry.work.length ? `作答第 ${entry.work.join('、')} 行` : '',
        entry.printed.length ? `题干片段 ${entry.printed.join('、')}` : ''].filter(Boolean).join('和')
      return <CloudPaperRecheck key={id} childId={page.child_id} sourceId={id} label={label} request={request} refresh={refresh}/>
    })}
    {!!page.unread_ink_regions?.length && <section aria-label="未读清的笔迹">
      <h5>未读清的笔迹</h5>
      <p>在纸面{[...new Set(page.unread_ink_regions.map(region => region.zone))].join('、')}检测到笔迹。请露出这些位置再拍一次。</p>
    </section>}
    {!!page.cloud_only_candidates?.length && <section aria-label="云端新读到的笔迹，题号待核对">
      <h5>云端新读到的笔迹，题号待核对</h5>
      <ul>{page.cloud_only_candidates.map((r,i) => <li key={i}>{r.reading}</li>)}</ul>
    </section>}
    {!!page.unmatched_cloud_work?.length && <p>还有 {page.unmatched_cloud_work.reduce((sum,r)=>sum+r.count,0)} 处云端读值无法与单行笔迹对齐。请单独补拍有分歧的算式。</p>}
    {!!page.detached_parent_reviews?.length && <section aria-label="较早笔迹的家长核对"><h5>较早笔迹的家长核对</h5>
      {page.detached_parent_reviews.map(r=><ParentRowReview key={`${r.line_key}:${r.parent_review_revision}`} row={r} page={page} initial="" detached request={request} refresh={refresh} onReviewed={onReviewed}/>)}</section>}
    {page.complete ? <p>已核齐本页题目。</p> : (pendingNotes.length > 0 || !missingQuestion) && <><strong>待补录</strong>
      {pendingNotes.length > 0 ? <ul>{pendingNotes.map((p, i) => <li key={i}>{p.section && `${p.section} `}{p.number != null && `第 ${p.number} 题 · `}{pendingReasons[p.reason] ?? '请核对原卷，补充能看清题干和题号的采集记录'}</li>)}</ul> : <p>请核对原卷，补充清晰的采集记录。</p>}</>}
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

// Only navigate between lines of this saved page. Never infer a question ID from a figure.
function readableSections(frame: WarningPage): PaperSection[] {
  const sections = frame.paper_sections
  if (!frame.text || !Array.isArray(sections) || !sections.length) return []
  const source = new Set(frame.text.split(/\r?\n/))
  const counts = new Map<string, number>()
  for (const section of sections) {
    if (typeof section?.figure === 'string') counts.set(section.figure, (counts.get(section.figure) ?? 0) + 1)
  }
  const present = (lines: string[]) => Array.isArray(lines) && lines.length > 0 &&
    lines.every(line => typeof line === 'string' && line.trim() && source.has(line))
  return sections.filter(section =>
    typeof section?.figure === 'string' && /^图\d{1,3}(?:[-–—−‐]\d{1,3})?$/.test(section.figure) &&
    counts.get(section.figure) === 1 &&
    present(section.lines) && Array.isArray(section.parts) &&
    section.parts.every((part, i) => part?.number === i + 1 && present(part.lines)))
}

type FigureLocation = { frame: WarningPage; figure: string }
type Comparison = { stamp: string; lines: string[] }

function indexPaperFigures(items: PaperRecord[]) {
  const sections = new Map<WarningPage, PaperSection[]>()
  const latest = new Map<string, WarningPage>()
  const byId = new Map<string, WarningPage | null>()
  for (const frame of items) {
    if (!frame.review_only || !('artifact_id' in frame)) continue
    byId.set(frame.artifact_id, byId.has(frame.artifact_id) ? null : frame)
    const readable = readableSections(frame)
    sections.set(frame, readable)
    for (const { figure } of readable) {
      const previous = latest.get(figure)
      if (Number.isFinite(Date.parse(frame.created_at)) &&
        (!previous || Date.parse(frame.created_at) > Date.parse(previous.created_at))) latest.set(figure, frame)
    }
  }
  const comparisons = new Map<PaperSection, Comparison>()
  for (const [frame, group] of sections) {
    for (const section of group) {
      const other = section.numeric_conflict_with && byId.get(section.numeric_conflict_with)
      if (!other || other === frame || !Number.isFinite(Date.parse(other.created_at))) continue
      const match = sections.get(other)?.find(candidate => candidate.figure === section.figure)
      if (match) comparisons.set(section, {stamp: time(other.created_at), lines: match.lines})
    }
  }
  const figures = [...latest].sort(([a], [b]) => a.localeCompare(b, 'zh-CN', { numeric: true }))
  return { sections, figures, comparisons }
}

const readingButton = (active: boolean) => ({
  minHeight: '2.125rem', paddingInline: '.625rem',
  ...(active && { background: '#126653', borderColor: '#126653', color: '#fff' })
})

function PaperSectionText({ section, stamp, comparison }: { section: PaperSection; stamp: string; comparison?: Comparison }) {
  const [partNumber, setPartNumber] = useState<number | null>(null)
  const [compare, setCompare] = useState(false)
  const otherId = useId()
  return <section aria-label={`${section.figure} 附近的题面文字`}>
    <strong>{section.figure} · 题干</strong> <small style={{ whiteSpace: 'nowrap' }}>仅供核对 · {stamp}</small>
    {typeof section.numeric_conflict_with === 'string' && section.numeric_conflict_with && <div>
      <small style={{ color:'#874610' }}>相似题干的数字或符号读法不一致，请对照原卷。</small>
      {comparison && <button type="button" className="secondary-button" aria-expanded={compare} aria-controls={otherId}
        style={readingButton(compare)} onClick={() => setCompare(!compare)}>{compare ? '收起对照' : '对照另一条'}</button>}
    </div>}
    <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(min(100%, 13rem), 1fr))',gap:'.5rem'}}>
      <div>{compare && comparison && <small className="assisted-page-source">本条 · {stamp}</small>}{section.lines.join('\n')}</div>
      {comparison && <div id={otherId} hidden={!compare} style={{borderLeft:'3px solid #cc985d',paddingLeft:'.5rem'}}>
        {compare && <><small className="assisted-page-source">另一条 · {comparison.stamp}</small>{comparison.lines.join('\n')}</>}
      </div>}
    </div>
    {section.parts.length > 1 && <div role="group" aria-label="选读小问" className="assisted-page-actions">
      {[null, ...section.parts.map(part => part.number)].map(number =>
        <button key={number ?? 'all'} type="button" className="secondary-button" style={readingButton(number === partNumber)}
          aria-pressed={number === partNumber} onClick={() => setPartNumber(number)}>
          {number === null ? '全部小问' : `第 ${number} 问`}
        </button>)}
    </div>}
    {section.parts.map(part => (partNumber === null || partNumber === part.number) &&
      <div key={part.number} style={{ marginTop: '.5rem' }}>{part.lines.join('\n')}</div>)}
  </section>
}

function ReadOnlyPaper({ frame, index, location }: {
  frame: WarningPage; index: ReturnType<typeof indexPaperFigures>; location?: FigureLocation
}) {
  const id = useId()
  const sections = index.sections.get(frame) ?? []
  const activeButton = useRef<HTMLButtonElement>(null)
  const [view, setView] = useState<{figure: string}>()
  const selected = sections.find(section => section.figure === view?.figure)
  const expanded = view?.figure === 'all'
  useLayoutEffect(() => {
    if (location) setView(location)
  }, [location])
  useLayoutEffect(() => {
    // Only explicit jumps from the batch index should move focus or scroll the list.
    const button = activeButton.current
    const list = button?.closest('.assisted-page-frames')
    if (!location || location !== view || !button || !list) return
    button.focus({preventScroll:true})
    const card = button.closest('article')
    const top = card && card.offsetHeight <= list.clientHeight ? card.getBoundingClientRect().top : button.getBoundingClientRect().top - 8
    list.scrollTop += top - list.getBoundingClientRect().top
    list.scrollIntoView?.({block:'nearest'})
  }, [location, view])
  const text = frame.text ?? ''
  const excerpt = text.trim()
  const stamp = time(frame.created_at)
  const suggestion = !frame.history_reason && checkedWorkSuggestion(frame.suggested_work, frame)
  return <article className="assisted-page-frame" aria-label={`仅供核对的纸页 · ${stamp}`}>
    <div style={{ minWidth: 0, width: '100%' }}>
      <strong id={`${id}-stamp`}>{stamp} · 已保存整页</strong>
      <span className="assisted-page-source" style={{ color: '#874610' }}>{historyReason(frame.history_reason, true)} · 仅供核对</span>
      {suggestion && <small className="assisted-page-source">{suggestedWorkText(suggestion)}请对照原纸，当前记录不能入本。</small>}
      {frame.unread_boundary_ink && <strong style={{ color: '#874610' }}>页边有未核实的笔迹，请对照原卷检查正负号、数字和单位。</strong>}
      {frame.boundary_sign_review?.map((pair, i) =>
        <div key={i} style={{ overflowWrap: 'anywhere' }}>
          <span>整页识别 <b>{pair.whole}</b></span>{' · '}
          <span>局部复读 <b>{pair.crop}</b></span>
        </div>)}
      {sections.length > 0 ? <>
        <small>只含识别文字，分组可能有误，不能入本或安排复测。</small>
        <div><strong>按图号选读</strong> <small>图号不代表题号。图形请看原卷，答案未经核实。</small></div>
      </> : <small>识别文字可能有遗漏或误读，不能作为完整题目入本或安排复测。</small>}
      {excerpt ? <>
        <div className="assisted-page-actions">
          {sections.map(section => <button key={section.figure} type="button" className="secondary-button" ref={section === selected ? activeButton : null}
            aria-expanded={section === selected} aria-controls={id} aria-describedby={`${id}-stamp`} style={readingButton(section === selected)}
            onClick={() => setView(section === selected ? undefined : {figure:section.figure})}>{section.figure}</button>)}
          <button type="button" className="secondary-button" aria-expanded={expanded} aria-controls={id}
            aria-label={`${expanded ? '收起' : '查看'}识别全文 · ${stamp}`}
            onClick={() => setView(expanded ? undefined : {figure:'all'})}>{expanded ? '收起识别全文' : '查看识别全文'}</button>
        </div>
        {!expanded && !selected && <span className="assisted-page-excerpt">{excerpt.slice(0, 64)}{excerpt.length > 64 && '…'}</span>}
        <div id={id} hidden={!expanded && !selected} style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', marginTop: '.5rem' }}>
          {expanded ? text : selected && <PaperSectionText key={selected.figure} section={selected} stamp={stamp} comparison={index.comparisons.get(selected)}/>}
        </div>
      </> : <p>这一页没有可读文字，请对照原卷或重新拍摄。</p>}
    </div>
  </article>
}

function PageForm({ child, session, base, request, onSaved, photoScope }: {
  photoScope: string
  child: ChildProfile; session: string; base: string; request: Request; onSaved: (page: string) => void
}) {
  const [offsets, setOffsets] = useState([0])
  const offset = offsets[offsets.length - 1]
  const frames = useRead<{ items: PaperRecord[]; has_more: boolean }>(request, `${base}/assisted-page-previews?session_id=${encodeURIComponent(session)}&offset=${offset}&include_published=true`, photoScope)
  const items = useMemo(() => (frames.data?.items ?? []).filter(p => inScope(p, session, child.child_id)),
    [frames.data, session, child.child_id])
  const index = useMemo(() => indexPaperFigures(items), [items])
  const [location, locate] = useState<FigureLocation>()
  useLayoutEffect(() => locate(undefined), [frames.data])
  const [selected, setSelected] = useState<SelectablePaper[]>([])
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
  const batch = frames.data?.items ?? []
  const reviewIds = new Set(batch.filter(p => p.review_only || 'history_reason' in p || !inScope(p, session, child.child_id)
    || ('preview_id' in p && !isPreview(p)) || batch.filter(other => recordId(other) === recordId(p)).length !== 1).map(recordId))
  const eligible = new Map(items.filter(isPreview).filter(p => !reviewIds.has(p.preview_id)).map(p => [p.preview_id, p]))
  function suggestedGroup(frame: SelectablePaper) {
    const hint = checkedWorkSuggestion(frame.suggested_work, frame)
    if (!hint) return null
    const group: SelectablePaper[] = 'artifact_id' in frame ? [frame] : []
    for (const id of hint.source_preview_ids) {
      const preview = eligible.get(id)
      if (!preview) return null
      group.push(preview)
    }
    return { hint, group }
  }
  // A formal page can only be joined to its complete, still-visible suggestion.
  const combined = selected.length > 1 && 'artifact_id' in selected[0]
  const currentPage = combined && items.find((p): p is FormalPage =>
    'artifact_id' in p && !p.review_only && p.artifact_id === recordId(selected[0]))
  const linked = currentPage && suggestedGroup(currentPage)
  const selectionInvalid = selected.some(p => reviewIds.has(recordId(p))) || (combined && !!frames.data
    && (!linked || linked.group.length !== selected.length
      || linked.group.some((p, i) => recordId(p) !== recordId(selected[i]))))
  const ready = !!frames.data && !selectionInvalid && !!selected.length && samePage && confirmed && countValid && !!wanted
  useLayoutEffect(() => {
    if (!selectionInvalid) return
    setSelected([])
    setSamePage(false)
    setConfirmed(false)
    setError('此前选中的记录或合看建议已变化，已取消选择。请重新核对。')
  }, [selectionInvalid])
  function changeSelection(next: SelectablePaper[]) {
    setSelected(next)
    setSamePage(false)
    setConfirmed(false)
    setError('')
  }
  function toggle(frame: SelectablePaper) {
    if (reviewIds.has(recordId(frame))) return
    if (combined) return changeSelection([])
    const partner = 'preview_id' in frame && frame.printed_pair &&
      frame.printed_pair.previous_preview_id !== frame.preview_id && eligible.get(frame.printed_pair.previous_preview_id)
    if (!selected.length && partner) changeSelection([frame, partner])
    else changeSelection(selected.some(p => recordId(p) === recordId(frame))
      ? selected.filter(p => recordId(p) !== recordId(frame)) : [...selected, frame])
  }
  function workSelection(frame: SelectablePaper) {
    const plan = suggestedGroup(frame)
    if (!plan) return null
    const { hint, group } = plan
    // Never extend printed-pair suggestions transitively, or replace a
    // different manual selection (including records on another list page).
    const compatible = selected.every(p => group.some(member =>
      ('artifact_id' in p) === ('artifact_id' in member) && recordId(p) === recordId(member)))
    const allSelected = compatible && selected.length === group.length
    return <div>
      <small className="assisted-page-source">{suggestedWorkText(hint)}</small>
      {compatible && <div className="assisted-page-actions">
        <button type="button" className="secondary-button" onClick={() => changeSelection(allSelected ? [] : group)}>
          {'artifact_id' in frame ? (allSelected ? '取消合看' : `合看本页和 ${hint.source_preview_ids.length} 条预览`)
            : `${allSelected ? '取消选择这组' : '选择这组'} ${group.length} 条记录`}
        </button>
        <small>仍需比对原卷，确认是同一面。</small>
      </div>}
    </div>
  }
  async function save() {
    if (pending.current || !ready || !wanted) return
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
  return <form onSubmit={e => { e.preventDefault(); void save() }}>
    <fieldset disabled={saving}><legend>选择同一面的纸面记录</legend>
      {index.figures.length > 0 && <details style={{marginBottom:'.5rem'}}>
        <summary style={{cursor:'pointer', paddingBlock:'.375rem', fontWeight:650}}>按图号定位 · 本批 {index.figures.length} 个图号</summary>
        <small>打开本批最近一条可读记录。相同图号的记录分别保留。</small>
        <div className="assisted-page-actions">
          {index.figures.map(([figure, frame]) => <button type="button" key={figure} className="secondary-button"
            style={readingButton(false)} aria-label={`定位${figure} · ${time(frame.created_at)}`} onClick={event => {
              const menu = event.currentTarget.closest('details')
              if (menu) menu.open = false
              locate({frame, figure})
            }}>{figure}</button>)}
        </div>
      </details>}
      {frames.failed ? <Retry onClick={frames.retry}>该次作业的采集记录读取失败。</Retry> : !frames.data ? <p role="status">正在读取纸面文字…</p> :
        items.length ? <div className="assisted-page-frames">{items.map((frame, position) => {
          if ('preview_id' in frame && !isPreview(frame)) {
            return <article key={`history-${frame.preview_id}-${position}`} className="assisted-page-frame" aria-label="仅供回看的纸面预览">
              <span><strong>{time(frame.created_at)}</strong> · {historyReason('history_reason' in frame ? frame.history_reason : undefined)}
                <small className="assisted-page-source">仅供回看，不能选入错题本或用于判分。</small>
                <span className="assisted-page-excerpt">{frame.text?.trim() || '此记录暂无可读文字'}</span>
              </span>
            </article>
          }
          if (frame.review_only && 'artifact_id' in frame) return <ReadOnlyPaper key={frame.artifact_id} frame={frame}
            index={index} location={location?.frame === frame ? location : undefined}/>
          if (frame.review_only || reviewIds.has(recordId(frame))) return null
          const first = selected[0]
          const checked = selected.some(p => recordId(p) === recordId(frame))
          const formal = 'artifact_id' in frame
          const standalone = first && (formal || 'artifact_id' in first)
          const otherAnchor = first && 'preview_id' in first && !formal && anchor(frame) !== anchor(first)
          return <div key={recordId(frame)}><label className="assisted-page-frame"><input type="checkbox" checked={checked}
            disabled={!checked && (selected.length >= 32 || Boolean(standalone))} onChange={() => toggle(frame)} /><span><strong>{time(frame.created_at)}</strong> · {formal ? (combined && checked ? '已保存的纸页（合看中）' : '已保存的纸页（勾选则单独使用）') : `初识 ${frame.question_count} 道`}
            {!formal && frame.printed_pair && frame.preview_id !== frame.printed_pair.previous_preview_id
              && eligible.has(frame.printed_pair.previous_preview_id) && <small className="assisted-page-source">
              相邻画面题文对齐，合看有 {frame.printed_pair.question_count} 道完整题干。{!selected.length && '先选这条会一起选中前一张，可取消。'}
            </small>}
            {otherAnchor && ' · 请与已选记录核对是否同一面'}<span className="assisted-page-excerpt">{frame.text?.trim() || '此记录暂无可读文字'}</span>
            {photoScope && <GeometryReview geometry={frame.geometry}/>}</span></label>
            {workSelection(frame)}
          </div>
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
      <button type="submit" className="primary-button" disabled={saving || !ready}>{saving ? '正在保存…' : '录入错题本并安排复测'}</button>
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

type WorksheetPhotoSetting = {
  child_id: string; available: boolean; enabled: boolean; recipient_host: string | null
  model: string | null; recipient: string | null; version: string
}

type ReadingLock = { session?: string; setSession: (session?: string) => void }

function WorksheetPhotoReview({child, request, open, today, readingLock}: {
  child: ChildProfile; request: Request; open: boolean; today?: Session; readingLock: ReadingLock
}) {
  const path = `/v1/parent/children/${encodeURIComponent(child.child_id)}/worksheet-photo-review`
  const [revision, setRevision] = useState(0)
  const {data, failed, retry} = useRead<WorksheetPhotoSetting>(request, path, `${open}-${revision}`)
  const [saved, setSaved] = useState<WorksheetPhotoSetting>()
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const active = useRef<AbortController | null>(null)
  useEffect(() => () => active.current?.abort(), [])
  useEffect(() => { setSaved(undefined); setMessage('') }, [open])
  const state = saved ?? data
  const inScope = state?.child_id === child.child_id && typeof state.enabled === 'boolean'
    && typeof state.available === 'boolean' && typeof state.version === 'string' && /^(0|[a-f0-9]{32})$/.test(state.version)
    && (!state.available || (typeof state.recipient === 'string' && /^[a-f0-9]{64}$/.test(state.recipient)
      && typeof state.recipient_host === 'string' && !!state.recipient_host && typeof state.model === 'string' && !!state.model))
  const enabled = !!(inScope && !busy && state.available && state.enabled && state.version !== '0')
  async function change() {
    if (!open || !inScope || !state.available || !state.recipient || active.current) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    setMessage('')
    try {
      const wanted = !state.enabled
      const result = await request<WorksheetPhotoSetting>(path, {
        method: 'PUT', signal: controller.signal,
        body: JSON.stringify({enabled: wanted, recipient: state.recipient, version: state.version}),
      })
      if (result.child_id !== child.child_id || result.enabled !== wanted || result.recipient !== state.recipient || !result.available
        || result.model !== state.model || result.recipient_host !== state.recipient_host || !/^[a-f0-9]{32}$/.test(result.version)) throw Error('scope')
      if (!controller.signal.aborted) setSaved(result)
    } catch {
      if (!controller.signal.aborted) {
        setSaved(undefined)
        setRevision(n => n + 1)
        setMessage('正在重新核对已保存的设置。请查看当前开关状态。')
      }
    } finally {
      active.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  return <>
    <section className="assisted-photo-setting" aria-label="作业题区照片复读">
      {failed && !saved || (state && !inScope) ? <Retry onClick={retry}>未能核对题区照片复读设置。</Retry> :
        inScope ? <>
          <p className="photo-status" role="status" data-enabled={enabled}>
            {child.nickname}的题区照片复读 · {busy ? '保存中…' : !state.available ? '服务不可用' : enabled ? '已开启' : '未开启'}
          </p>
          {open && <>
            <label><input type="checkbox" checked={state.enabled && state.available} disabled={busy || !state.available}
              onChange={change}/>允许自动用题区照片复读这位孩子的作业</label>
            {state.recipient_host && state.model && <p>接收服务　{state.recipient_host} · {state.model}</p>}
            <p>{state.available ? '高拍仪会转正照片，遮去题区以外的内容和检测到的身份栏，再发送题文、笔迹与几何图的照片。关闭后恢复已有墨迹复读设置。'
              : '请在家长设置中启用 DeepSeek 视觉服务及云端识别，再开启照片复读。'}</p>
          </>}
        </> : <p role="status">正在读取照片复读设置…</p>}
      {message && <p role="status">{message}</p>}
    </section>
    {open && <PageDesk child={child} request={request} today={today} readingLock={readingLock}
      photoScope={enabled ? `${state.recipient}:${state.version}` : ''}/>}
  </>
}

function PageDesk({ child, request, today, photoScope, readingLock }: {
  child: ChildProfile; request: Request; today?: Session; photoScope: string; readingLock: ReadingLock
}) {
  const base = `/v1/parent/children/${encodeURIComponent(child.child_id)}/mistake-learning`
  const [revision, refresh] = useState(0)
  const sessions = useRead<{ sessions: Session[] }>(request, `${base}/assisted-page-previews?include_published=true`, revision)
  const history = useRead<{ items: Page[] }>(request, `${base}/assisted-pages`, revision)
  const [session, setSession] = useState('')
  const [page, setPage] = useState('')
  const desk = useRef<HTMLDivElement>(null)
  const reviewedLines = useRef(new Map<string, string>())
  const returnToLine = useRef<{pageId: string; lineKey: string} | null>(null)
  function selectReceipt(id: string) {
    if (page === id) return
    const lineKey = reviewedLines.current.get(id)
    returnToLine.current = page && lineKey ? {pageId: id, lineKey} : null
    setPage(id)
  }
  const receipt = useRead<Page>(request, page ? `${base}/assisted-pages/${encodeURIComponent(page)}` : '', revision)
  const available = [...(sessions.data?.sessions ?? [])]
  if (today && !available.some(s => s.session_id === today.session_id)) available.unshift(today)
  const selectedSession = readingLock.session ?? available.find(s => s.session_id === session)?.session_id ?? available[0]?.session_id ?? ''
  useLayoutEffect(() => {
    if (readingLock.session) setSession(readingLock.session)
  }, [readingLock.session])
  const receiptInScope = receipt.data?.child_id === child.child_id && receipt.data?.page_id === page
  useLayoutEffect(() => {
    const destination = returnToLine.current
    if (!receiptInScope || destination?.pageId !== page) return
    returnToLine.current = null
    const row = Array.from(desk.current?.querySelectorAll<HTMLElement>('[data-review-line]') ?? [])
      .find(node => node.dataset.reviewLine === destination.lineKey)
    if (!row) return
    const rect = row.getBoundingClientRect()
    if (rect.top < 0 || rect.bottom > window.innerHeight) row.scrollIntoView({block:'center',behavior:'auto'})
  }, [page, receiptInScope, receipt.data])
  return <div className="assisted-page-desk" ref={desk}>
    <ParentInterruptedPaperHistory key={child.child_id} base={base} childId={child.child_id} request={request}/>
    {sessions.failed && <Retry onClick={sessions.retry}>作业日期列表读取失败。</Retry>}
    {selectedSession ? <><label>选择作业日期<select value={selectedSession} disabled={!!readingLock.session} onChange={e => setSession(e.target.value)}>
      {available.map(s => <option key={s.session_id} value={s.session_id}>{time(s.started_at)}{s.status === 'active' ? ' · 进行中' : ''}</option>)}</select></label>
      <ParentWorksheetReadings key={JSON.stringify([child.child_id, selectedSession])} onLockedSession={readingLock.setSession}
        session={selectedSession} childId={child.child_id} base={base} request={request} actionId={actionId}/>
      <PageForm photoScope={photoScope} key={selectedSession} child={child} base={base} session={selectedSession} request={request} onSaved={id => { returnToLine.current = null; setPage(id); refresh(n => n + 1) }}/></>
    : sessions.data ? <p>还没有可录入的纸面作业。</p> : !sessions.failed && <p role="status">正在读取作业日期…</p>}
    <h4>已提交的纸面作业</h4>
    {history.failed ? <Retry onClick={history.retry}>入本记录读取失败。</Retry> : !history.data ? <p role="status">正在读取入本记录…</p> :
      history.data.items.length ? <div className="assisted-page-actions">{history.data.items.filter(p => p.child_id === child.child_id).map(p =>
        <button type="button" className="secondary-button" aria-pressed={p.page_id === page} key={p.page_id} onClick={() => selectReceipt(p.page_id)}>{time(p.created_at)} · {p.subject || '纸面作业'} · 已入 {p.recognized_count} 道</button>)}</div> : <p>尚未提交过纸面作业。</p>}
    {page && (receipt.failed || (receipt.data && !receiptInScope) ? <Retry onClick={receipt.retry}>暂时无法核对保存结果。</Retry> : receipt.data && receiptInScope ?
      <><PageReceipt page={receipt.data} request={request} refresh={() => refresh(n => n + 1)}
        onReviewed={lineKey => reviewedLines.current.set(page, lineKey)}/><RecheckPaper key={page} page={receipt.data} base={base} request={request} onSaved={() => refresh(n => n + 1)}/></> : <p role="status">正在从错题本核对题目…</p>)}
    <button className="secondary-button" type="button" onClick={() => refresh(n => n + 1)}>刷新入本记录</button>
  </div>
}

export function ParentAssistedPage({ child, today, request = requestParentLocal }: { child: ChildProfile; today?: Session; request?: Request }) {
  const [open, setOpen] = useState(false)
  const [lockedSession, setLockedSession] = useState<string>()
  return <section className="parent-panel assisted-page-panel" aria-label="纸面作业入错题本">
    <h2>纸面作业入错题本</h2><button className="secondary-button" type="button" aria-expanded={open} disabled={!!lockedSession}
      onClick={() => setOpen(!open)}>{open ? '收起纸面作业' : '核对纸面作业'}</button>
    <WorksheetPhotoReview key={child.child_id} child={child} today={today} request={request} open={open}
      readingLock={{session:lockedSession, setSession:setLockedSession}}/>
  </section>
}
