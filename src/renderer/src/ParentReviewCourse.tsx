import {useEffect,useState} from 'react'
import {reviewCourseApi as api,type CourseAgenda,type CourseChange,type CourseList,type CourseSettings,type ReviewCourse,type ReviewDay} from './reviewCourseApi'
import {useCourseOperation} from './useCourseOperation'
import './ReviewCourse.css'

const names=['一','二','三','四','五','六','日']
const labels={active:'进行中',upcoming:'待开始',paused:'已暂停',completed:'已完成'}
const title=(day:ReviewDay)=>day.goals.map(g=>g.title).join('、')
const status=(p:ReviewCourse,today:string)=>p.status==='active'&&p.start_date>today?'upcoming':p.status
const next=(p:ReviewCourse)=>p.days.find(d=>d.day_number===p.current_day && !d.completed_at)
const dateValue=(actual:string)=>{const d=new Date(actual); return Number.isNaN(d.getTime())?actual.slice(0,10):d.toLocaleDateString('zh-CN')}

function addDay(value:string,n:number){
  const t=new Date(value+'T12:00:00Z');t.setUTCDate(t.getUTCDate()+n);return t.toISOString().slice(0,10)
}
function parseCount(token:string){
  if(/^\d+$/.test(token))return Number(token)
  const digits='零一二三四五六七八九'
  const normalized=token.replace(/两/g,'二')
  const [tens,units]=normalized.split('十')
  return units===undefined?digits.indexOf(tens):(tens?digits.indexOf(tens):1)*10+(units?digits.indexOf(units):0)
}
function Weekdays({value,onChange}:{value:number[];onChange:(days:number[])=>void}){
  return <fieldset className="course-weekdays"><legend>每周上课日</legend>{names.map((name,index)=><label key={name}>
    <input type="checkbox" checked={value.includes(index+1)}
      onChange={e=>onChange(e.target.checked?[...value,index+1].sort():value.filter(n=>n!==index+1))}/>周{name}</label>)}</fieldset>
}

function SettingsForm({childId,today,plan,pending,onSave,onCancel}:{childId:string;today:string;plan?:ReviewCourse;pending:string
  onSave:(settings:CourseSettings)=>void;onCancel:()=>void}){
  const [goal,setGoal]=useState(''),[name,setName]=useState(plan?.title??'')
  const [subject,setSubject]=useState(plan?.subject??'数学'),[semester,setSemester]=useState(plan?.semester??'上册')
  const [days,setDays]=useState(plan?.total_days??10),[minutes,setMinutes]=useState(plan?.minutes_per_lesson??25)
  const [start,setStart]=useState(plan?.start_date??today),[end,setEnd]=useState(plan?.end_date??'')
  const [weekdays,setWeekdays]=useState(plan?.weekdays??[1,2,3,4,5,6,7]),[edition,setEdition]=useState('')
  const [inventory,setInventory]=useState<Awaited<ReturnType<typeof api.textbooks>>['textbooks']|null>(null)
  const [bookError,setBookError]=useState(''),[reload,setReload]=useState(0)
  useEffect(()=>{
    if(plan)return
    const scope=new AbortController();setInventory(null);setEdition('');setBookError('')
    if(subject.trim())void api.textbooks(childId,subject.trim(),semester,scope.signal).then(({textbooks})=>{
      if(scope.signal.aborted)return
      setInventory(textbooks)
      const bound=textbooks.filter(b=>b.selected);if(bound.length===1)setEdition(bound[0].edition)
    }).catch(e=>{if(!scope.signal.aborted)setBookError(e instanceof Error?e.message:'教材目录读取失败。')})
    return ()=>scope.abort()
  },[childId,subject,semester,plan,reload])
  const readGoal=(value:string)=>{
    setGoal(value)
    const s=value.match(/数学|英语|语文|物理|化学|地理|生物|历史|道德与法治|科学/)
    const length=value.match(/([\d一二两三四五六七八九十]+)\s*(?:天|节|课时)/), term=value.match(/上册|下册/)
    const duration=value.match(/([\d一二两三四五六七八九十]+)\s*分钟/)
    if(duration)setMinutes(parseCount(duration[1]))
    const relative=value.match(/后天|明天|今天/)
    if(relative)setStart(addDay(today,relative[0]==='今天'?0:relative[0]==='明天'?1:2))
    if(value.includes('工作日'))setWeekdays([1,2,3,4,5]);else if(value.includes('周末'))setWeekdays([6,7])
    if(s)setSubject(s[0]);if(length)setDays(parseCount(length[1]));if(term)setSemester(term[0])
  }
  return <form className="course-edit" onSubmit={e=>{
    e.preventDefault()
    const dates={start_date:start,...(end?{end_date:end}:{}),minutes_per_lesson:minutes,weekdays}
    onSave(plan?{title:name.trim(),...dates}:{request:goal.trim()||undefined,title:name.trim()||undefined,subject:subject.trim(),semester,edition,days,...dates})
  }}><h3>{plan?'编辑剩余课次':'新建复习课程'}</h3>
    {!plan&&<label>复习要求<textarea value={goal} onChange={e=>readGoal(e.target.value)} placeholder="为四年级孩子制定一个 10 天的数学上册复习计划"/></label>}
    <label>课程名称<input value={name} maxLength={80} required={!!plan} placeholder="按年级、学科与册次命名" onChange={e=>setName(e.target.value)}/></label>
    {!plan&&<><div className="course-form-grid"><label>学科<input value={subject} required maxLength={16} onChange={e=>setSubject(e.target.value)}/></label>
      <label>册次<select value={semester} onChange={e=>setSemester(e.target.value)}><option>上册</option><option>下册</option></select></label>
      <label>教材<select value={edition} onChange={e=>setEdition(e.target.value)} required disabled={!inventory?.length}>
        <option value="">选择实际使用的教材</option>{inventory?.map(b=><option key={b.edition} value={b.edition}>{b.edition} · {b.topic_count} 条教材目录{b.selected?' · 已绑定':''}</option>)}</select></label>
      <label>总课次<input type="number" min={1} max={90} value={days} required onChange={e=>setDays(e.target.valueAsNumber||0)}/></label></div>
      {bookError&&<p role="alert">{bookError} <button type="button" onClick={()=>setReload(n=>n+1)}>重新读取教材</button></p>}
      {subject.trim() && inventory===null && !bookError && <p>正在读取该档案的教材目录…</p>}
      {inventory?.length===0&&<p role="status">这门学科与册次暂无可用教材目录，请核对学科、册次或补充教材。</p>}</>}
    <div className="course-form-grid">
      <label>开始日期<input type="date" required value={start} onChange={e=>setStart(e.target.value)}/></label>
      <label>最晚结束日期<input type="date" min={start} value={end} onChange={e=>setEnd(e.target.value)}/></label>
      <label>每节分钟数<input type="number" min={5} max={120} value={minutes} required onChange={e=>setMinutes(e.target.valueAsNumber||0)}/></label>
    </div><Weekdays value={weekdays} onChange={setWeekdays}/>
    <div className="course-controls"><button className="course-primary" disabled={!!pending||!weekdays.length||(!plan&&!edition)}>{plan?'保存修改':'生成并保存课程'}</button>
    <button type="button" onClick={onCancel} disabled={!!pending}>取消</button></div>
  </form>
}

function PracticeCount({day}:{day?:ReviewDay}){
  const progress=day?.practice_progress
  if(!progress)return null
  return <>
    <p>本课练习已判 {progress.checked} / {progress.total} 题
      {progress.awaiting_review>0&&<> · 待核对 {progress.awaiting_review} 题</>}</p>
    {!!progress.paper_positions?.length&&<p>第 {progress.paper_positions.join('、')} 题请先核对纸面识别结果，再提交作答。</p>}
    {!!progress.resubmit_positions?.length&&<p>第 {progress.resubmit_positions.join('、')} 题上次未判分，请回到原练习重新提交。</p>}
  </>
}

function Outcomes({day}:{day:ReviewDay}){
  const counts=day.outcome_counts
  if(!counts || (!day.completed_at && !day.practice_progress?.checked))return null
  const review=(day.assisted_review??[]).flatMap(({level,incorrect,partial})=>[
    incorrect && level+'提示后仍有误 '+incorrect+' 题',
    partial && level+'提示后部分答对 '+partial+' 题'
  ]).filter(Boolean)
  return <small>独立答对 {counts.correct_independent} 题 · 提示后答对 {counts.correct_assisted} 题
    {!!counts.correct_unconfirmed&&<> · 答对但独立性待核对 {counts.correct_unconfirmed} 题</>}
    {' · '}需巩固 {counts.incorrect+(counts.partial??0)} 题
    {review.length>0&&<><br/>其中{review.join('、')}</>}
  </small>
}

function History({plans}:{plans:ReviewCourse[]}){
  const rows=plans.flatMap(plan=>plan.days.filter(d=>!!d.completed_at).map(day=>({plan,day})))
    .sort((a,b)=>(b.day.completed_at??'').localeCompare(a.day.completed_at??''))
  return <section><h3>完成记录</h3>{rows.length?<ul className="course-log">{rows.map(({plan,day})=><li key={plan.plan_id+'/'+day.day_number}>
    <strong>{dateValue(day.completed_at!)} · {plan.title} · 第 {day.day_number} 课</strong><p>{title(day)}</p>
    <small>原排 {day.original_date}{day.completed_minutes_planned?' · 当时安排 '+day.completed_minutes_planned+' 分钟':''}</small>
    <Outcomes day={day}/>
  </li>)}</ul>:<p>上完课并提交练习后，可以在这里看到实际完成日期。</p>}</section>
}

function Agenda({agenda,openCalendar}:{agenda:CourseAgenda;openCalendar?:()=>void}){
  return <aside className="course-agenda"><h3>{agenda.date} 课表</h3>
    <p>{agenda.scheduled.length?agenda.scheduled.length+' 节课 · 共 '+agenda.total_minutes+' 分钟':'当天没有已排课程。'}</p>
    {agenda.scheduled.map(row=><div key={row.plan_id+'/'+row.day_number}><b>{row.subject} · 第 {row.day_number} 课</b><p>{row.title} · {row.minutes_per_lesson} 分钟 · {row.status==='completed'?'已上完':row.scheduled_date<agenda.date?'待补课':'已排课'}</p></div>)}
    {openCalendar&&<button onClick={openCalendar}>查看本周排课</button>}</aside>
}

export function ParentReviewCourse({childId}:{childId:string}){
  const [data,setData]=useState<CourseList|null>(null),[today,setToday]=useState('')
  const [tab,setTab]=useState<'list'|'calendar'|'history'>('list'),[filter,setFilter]=useState('全部')
  const [form,setForm]=useState<'create'|'edit'|null>(null),[detail,setDetail]=useState('')
  const [date,setDate]=useState(''),[move,setMove]=useState<ReviewDay|null>(null),[target,setTarget]=useState('')
  const {run,pending,error}=useCourseOperation()
  const plan=data?.plans.find(c=>c.plan_id===detail)
  async function reload(signal:AbortSignal,selected?:string){const read=await api.parent(childId,signal,selected);signal.throwIfAborted()
    setData(read);setDate(read.agenda.date);if(!selected)setToday(read.agenda.date)}
  const fetchDate=(value?:string)=>run('读取课程','list',signal=>reload(signal,value))
  useEffect(()=>{void fetchDate()},[childId])
  function change(c:ReviewCourse,update:CourseChange){
    void run('保存安排',JSON.stringify([c.plan_id,c.version,update]),async(signal,id)=>{
      await api.change(childId,c,update,id,signal);signal.throwIfAborted()
      await reload(signal,date);setMove(null);setForm(null)
    })
  }
  const reset=()=>{setForm(null);setDetail('');setMove(null)}
  const visible=data?.plans.filter(p=>filter==='全部'||labels[status(p,today)]===filter)??[]
  return <section className="review-course" aria-label="课程管理"><header className="course-header"><h2>课程管理</h2>
    {data&&!form&&<button className="course-primary" onClick={()=>{setForm('create');setMove(null)}}>＋ 新建课程</button>}</header>
    {data&&!form&&!plan&&<><nav className="course-controls" aria-label="课程管理导航">{(['list','calendar','history'] as const).map((v,i)=>
      <button key={v} aria-pressed={tab===v} onClick={()=>setTab(v)}>{['我的课程','进度计划','完成记录'][i]}</button>)}</nav>
      {tab==='list'&&<div className="course-layout"><section><div className="course-controls">{['全部','进行中','待开始','已暂停','已完成'].map(f=>
        <button key={f} aria-pressed={filter===f} onClick={()=>setFilter(f)}>{f}</button>)}</div>
        {visible.length?visible.map(c=><article key={c.plan_id} className="course-card"><p>{c.subject} · {labels[status(c,today)]}</p>
          <h3>{c.title}</h3><p>{c.start_date} 至 {c.end_date} · 每课 {c.minutes_per_lesson} 分钟</p>
          <progress value={c.completed_days} max={c.total_days} aria-label="已完成课次"/><p>已完成 {c.completed_days} / {c.total_days} 课{next(c)?' · 下一课 '+title(next(c)!):''}</p>
          <PracticeCount day={next(c)}/>
          <button onClick={()=>{setDetail(c.plan_id);setMove(null)}}>管理课程</button></article>):<p>当前筛选下没有课程。</p>}</section>
        <Agenda agenda={data.agenda} openCalendar={()=>setTab('calendar')}/></div>}
      {tab==='calendar'&&<><div className="course-controls"><button disabled={!!pending} onClick={()=>void fetchDate(addDay(date,-7))}>上一周</button>
        <button disabled={!!pending} onClick={()=>void fetchDate(today)}>今天</button><button disabled={!!pending} onClick={()=>void fetchDate(addDay(date,7))}>下一周</button></div>
        <div className="course-week">{names.map((name,index)=>{
          const dt=addDay(date,index-(new Date(date+'T12:00:00Z').getUTCDay()+6)%7)
          const count=data.plans.flatMap(p=>p.days.filter(d=>p.status!=='paused'||d.completed_at)).filter(d=>d.scheduled_date===dt).length
          return <button aria-pressed={dt===date} key={dt} disabled={!!pending} onClick={()=>void fetchDate(dt)}>周{name} · {dt.slice(5)}<small>{count} 节</small></button>
        })}</div><label>查看日期<input type="date" value={date} disabled={!!pending}
        onChange={e=>{if(e.target.value)void fetchDate(e.target.value)}}/></label><Agenda agenda={data.agenda}/>
        {data.plans.filter(c=>c.days.some(d=>d.scheduled_date===date)).map(c=><div key={c.plan_id}><button onClick={()=>setDetail(c.plan_id)}>管理{c.title}</button></div>)}</>}
      {tab==='history'&&<History plans={data.plans}/>}
    </>}
    {data&&form&&<SettingsForm key={form+(plan?.plan_id??'')} childId={childId} today={today} plan={form==='edit'?plan:undefined} pending={pending}
      onCancel={()=>setForm(null)} onSave={values=>{if(form==='edit'&&plan){change(plan,{operation:'edit',...values});return}
        void run('保存课程',JSON.stringify(values),async(signal,id)=>{const result=await api.create(childId,values,id,signal);signal.throwIfAborted()
          if(!result.plan)throw Error('尚未取得新课程的保存结果。')
          await reload(signal,date);setDetail(result.plan.plan_id);setForm(null)})
      }}/>}
    {plan&&!form&&<><div className="course-controls"><button onClick={reset}>返回我的课程</button>
      {plan.status!=='completed'&&<><button onClick={()=>setForm('edit')}>编辑课程</button>
        <button disabled={!!pending} onClick={()=>change(plan,{operation:plan.status==='paused'?'resume':'pause'})}>{plan.status==='paused'?'恢复课程':'暂停课程'}</button></>}</div>
      <h3>{plan.title}</h3><p>{plan.edition} · {plan.subject}{plan.semester} · {labels[status(plan,today)]} · 已完成 {plan.completed_days}/{plan.total_days} 课</p>
      {plan.weak_goals?.length>0&&<p>下次再试 · {plan.weak_goals.map(g=>g.title).join('、')}</p>}
      <p>截至今天应上 {plan.days.filter(d=>d.scheduled_date<=today).length} 课 · 实际上完 {plan.completed_days} 课。</p>
      {!!plan.coverage?.unmatched_chapters.length && <p>以下单元已排入课表，讲解与练习的知识点仍待匹配：{plan.coverage.unmatched_chapters.join('、')}。</p>}
      <ol className="course-log">{plan.days.map(d=><li key={d.day_number}><b>{d.scheduled_date} · 第 {d.day_number} 课 · {title(d)}</b>
        <PracticeCount day={d}/>
        {!d.completed_at&&<Outcomes day={d}/>}
        {d.original_date!==d.scheduled_date&&<small> 原排 {d.original_date}</small>}
        {d.review_goals.length>0&&<p>再巩固 · {topicsForDay(d)}</p>}
        {d.teaching_focus?.map(item=><p key={item.title}>{item.title} · {item.basis}{item.instruction}</p>)}
        {d.completed_at?<p>完成于 {dateValue(d.completed_at)}</p>:<button disabled={!!pending} onClick={()=>{setMove(d);setTarget(d.scheduled_date)}}>调整第 {d.day_number} 课日期</button>}
        {move?.day_number===d.day_number&&<form onSubmit={e=>{e.preventDefault();change(plan,{operation:'reschedule',day_number:d.day_number,scheduled_date:target})}}>
          <label>新的上课日期<input type="date" required value={target} onChange={e=>setTarget(e.target.value)}/></label>
          <div className="course-controls"><button disabled={!!pending||!target}>保存调课</button><button type="button" onClick={()=>setMove(null)}>取消</button></div></form>}
      </li>)}</ol><History plans={[plan]}/></>}
    {pending&&<p role="status">正在{pending}…</p>}{error&&<div role="alert">{error} <button disabled={!!pending} onClick={()=>void fetchDate(date||undefined)}>重新读取</button></div>}
  </section>
}
function topicsForDay(day:ReviewDay){return day.review_goals.map(g=>g.title).join('、')}
