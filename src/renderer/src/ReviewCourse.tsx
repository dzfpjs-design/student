import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { reviewCourseApi as api, type CoursePractice, type CourseTimeBudget, type PaperCapture, type PaperRecognition, type ReviewCourse, type ReviewDay, type CourseList } from './reviewCourseApi'
import type { TutorTurn } from './types'
import { CourseWorksheetPrint } from './CourseWorksheetPrint'
import { SubjectText } from './SubjectNotation'
import {useCourseOperation} from './useCourseOperation'
import {ApiError} from './api'
import './ReviewCourse.css'

const topics = (goals:ReviewDay['goals']) => goals.map(goal=>goal.title).join('、')

function resultLabel(item:CoursePractice) {
  if(item.judgement!=='correct')return item.judgement==='partial'?'部分正确':'需要巩固'
  if(item.independent==null)return '答对了，待独立复测'
  return item.independent?'独立答对':'提示后答对'
}

function Schedule({plan}:{plan:ReviewCourse}) {
  return <details><summary>查看 {plan.days.length} 天安排</summary>
    <ol className="course-days">{plan.days.map(day=><li key={day.day_number}>
      {topics(day.goals)}{day.review_goals.length>0 && <span> · 巩固{topics(day.review_goals)}</span>}
      {day.teaching_focus?.map(item=><small key={item.title}>{item.title} · {item.instruction}</small>)}
      {day.status==='completed' && <small>已完成</small>}
    </li>)}</ol>
  </details>
}

export type CourseVoiceCommand = 'start'|'practice'|'paper'|{startCourse:string}
export function courseVoiceCommand(words:string,wakeWord?:string):CourseVoiceCommand|null {
  let text=words.replace(/[\s，。！？、,.!?]/g,'')
  if(wakeWord && text.startsWith(wakeWord)) text=text.slice(wakeWord.length)
  if(/^(?:请|帮我|我们)?(?:开始|继续)(?:今天的?|今日的?)?(?:复习课|上课|计划课程)$/.test(text)) return 'start'
  if(/^(?:请|帮我|我们)?(?:开始|继续)(?:今天的?|课后|本课|这节课的)(?:练习|习题)$/.test(text)) return 'practice'
  if(/^(?:请|帮我)?(?:用高拍仪)?(?:拍下|识别|检查)(?:这道练习的|这道题的|我的)纸上答案$/.test(text)) return 'paper'
  const named=text.match(/^(?:小知)?(?:请|帮我|我们)?(?:开始上|先上|开始今天的)(.{1,40}?)(?:的课|复习课|课)$/)
  return named?{startCourse:named[1]}:null
}

type CourseSessionProps={
  sessionId:string; childId:string; captureRef:RefObject<PaperCapture|null>
  voiceRef:RefObject<((command:CourseVoiceCommand)=>boolean)|null>
  onPresent:(turn:TutorTurn,signal:AbortSignal)=>Promise<boolean>;onPracticeActive:(active:boolean)=>void
}
export function ChildReviewCourse(props:CourseSessionProps) {
  const [data,setData]=useState<CourseList|null>(null)
  const [choice,setChoice]=useState<{id:string;day:number;play:boolean}|null>(null)
  const [notice,setNotice]=useState('')
  const {run,pending,error}=useCourseOperation()
  const load=()=>run('读取课表','load',async(signal)=>{
    const next=await api.active(props.sessionId,signal);signal.throwIfAborted();setData(next)
  })
  useEffect(()=>{void load()},[props.sessionId])
  const selected=data?.plans.find(p=>p.plan_id===choice?.id)
  const rows=(data?.agenda.scheduled??[]).flatMap(row=>{
    const plan=data?.plans.find(p=>p.plan_id===row.plan_id)
    const day=plan?.days.find(d=>d.day_number===row.day_number)
    return plan && day ? [{row,plan,day}] : []
  })
  const mayStart=(p:ReviewCourse,d:ReviewDay)=>p.status==='active' && d.status==='current' && !!data && d.scheduled_date<=data.agenda.date
  useLayoutEffect(()=>{
    if(selected && choice)return
    const claim=(command:CourseVoiceCommand)=>{
      if(command!=='start' && typeof command!=='object')return false
      const due=rows.filter(({plan,day})=>mayStart(plan,day) &&
        (command==='start' || [plan.title,plan.subject].includes(command.startCourse)))
      if(due.length===1){setChoice({id:due[0].plan.plan_id,day:due[0].day.day_number,play:true});return true}
      if(due.length>1){setNotice('今天有多节课，请先选课程，也可以说“先上数学课”。');return true}
      return false
    }
    props.voiceRef.current=claim
    return ()=>{if(props.voiceRef.current===claim)props.voiceRef.current=null}
  })
  if(selected && choice && data)return <Lesson key={selected.plan_id+'/'+choice.day} {...props} plan={selected}
    date={data.agenda.date} dayNumber={choice.day} play={choice.play} onRefresh={setData}
    onBack={()=>{setChoice(null);setNotice('');void load()}}/>
  if(!data && !error || data && !data.plans.length && !error)return null
  return <section className="review-course" aria-label="今日课表"><header className="course-header"><h2>今日课表</h2><span>{data?.agenda.date}</span></header>
    {rows.length?<><p>{rows.length} 节 · 共 {data!.agenda.total_minutes} 分钟</p>{rows.map(({row,plan,day})=>
      <article key={plan.plan_id+'/'+day.day_number} className="course-card"><small>{plan.subject} · {row.minutes_per_lesson} 分钟{day.status==='completed'?' · 已上完':day.scheduled_date<data!.agenda.date?' · 待补课':''}</small>
        <h3>{plan.title} · 第 {day.day_number} 课</h3><p>{topics(day.goals)}</p>
        <div className="course-controls">{mayStart(plan,day)&&<button className="course-primary" disabled={!!pending}
          onClick={()=>setChoice({id:plan.plan_id,day:day.day_number,play:true})}>开始上课</button>}
        <button disabled={!!pending} onClick={()=>setChoice({id:plan.plan_id,day:day.day_number,play:false})}>查看课程</button></div>
      </article>)}</>:data&&<p>今天没有待上的复习课。</p>}
    {error&&<p role="alert">{error} <button disabled={!!pending} onClick={()=>void load()}>重试</button></p>}{notice&&<p role="status">{notice}</p>}
  </section>
}

function Lesson({sessionId,childId,captureRef,voiceRef,onPresent,onPracticeActive,plan,dayNumber,date,play,onRefresh,onBack}:
  CourseSessionProps & {plan:ReviewCourse;dayNumber:number;date:string;play:boolean;onRefresh:(data:CourseList)=>void;onBack:()=>void}) {
  const [assisted,setAssisted]=useState<boolean|null>(null)
  const [retryNeedsConsent,setRetryNeedsConsent]=useState(false)
  const lecture=useRef<AbortController|null>(null)
  useLayoutEffect(()=>()=>lecture.current?.abort(),[])
  const [items,setItems]=useState<CoursePractice[]>([])
  const [timeBudget,setTimeBudget]=useState<CourseTimeBudget|null>(null)
  const [selected,setSelected]=useState<string|null>(null)
  const [answer,setAnswer]=useState('')
  const [capture,setCapture]=useState<PaperRecognition|null>(null)
  const [notice,setNotice]=useState('')
  const {run,pending,error}=useCourseOperation()
  const day=plan.days.find(d=>d.day_number===dayNumber)
  const canStart=!!day && plan.status==='active' && day.status==='current' && day.scheduled_date<=date
  const item=items.find(i=>i.item_id===selected)
  const select=(next?:CoursePractice)=>{
    setAssisted(next?.pending_assisted??null);setSelected(next?.item_id??null);setAnswer(next?.pending_answer??next?.pending_capture?.recognized_text??'')
    setCapture(next?.pending_capture??null)
  }
  const show=(rows:CoursePractice[],budget?:CourseTimeBudget|null)=>{
    setItems(rows);setTimeBudget(budget??null);select(rows.find(i=>i.status!=='answered'))
  }
  async function readDay(p:ReviewCourse,n:number,signal:AbortSignal) {
    const value=await api.items(sessionId,p.plan_id,n,signal);signal.throwIfAborted()
    show(value.items,value.time_budget)
  }
  async function teach(signal:AbortSignal,id:string,confirmUnknown=false) {
    if(!canStart)return
    let turn:TutorTurn
    try { turn=await api.start(sessionId,plan.plan_id,dayNumber,id,signal,confirmUnknown) }
    catch(error) {if(!signal.aborted && error instanceof ApiError && (error.code==='TUTOR_RESULT_UNCONFIRMED' || error.recoveryAction==='confirm_retry_may_repeat_model'))setRetryNeedsConsent(true);throw error}
    signal.throwIfAborted();setRetryNeedsConsent(false)
    const source=turn.output_envelope?.review_course_lesson
    if(turn.session_id!==sessionId || turn.child_id!==childId || turn.subject!==plan.subject ||
       source?.plan_id!==plan.plan_id || source.day_number!==dayNumber)
      throw Error('课程已切换，请重新打开当天的课。')
    lecture.current?.abort()
    lecture.current=new AbortController()
    const playbackSignal=AbortSignal.any([signal,lecture.current.signal])
    if (!await onPresent(turn,playbackSignal)) throw Error('讲解已经保存，当前未能播放。可以重新点击开始上课。')
    signal.throwIfAborted();setNotice('本课讲解已打开，可以看板书、听讲，再开始课后练习。')
  }
  const start=()=>void run('准备讲解','start:'+plan.plan_id+'/'+dayNumber,teach)
  useEffect(()=>{void run(play?'准备讲解':'读取练习','open:'+plan.plan_id+'/'+dayNumber,async(signal,id)=>{
    await readDay(plan,dayNumber,signal)
    if(play)await teach(signal,id)
  })},[plan.plan_id,dayNumber])
  useEffect(()=>{onPracticeActive(Boolean(item)&&canStart);return ()=>onPracticeActive(false)},[item?.item_id,canStart,onPracticeActive])
  const practice=()=>{if(!day||!canStart)return
    lecture.current?.abort()
    if(items.length){select(items.find(i=>i.status!=='answered'));return}
    void run('准备练习','generate:'+day.day_number,async(signal,id)=>{
      const result=await api.generate(sessionId,plan.plan_id,day.day_number,id,signal);signal.throwIfAborted()
      show(result.items,result.time_budget);setNotice('')
    })
  }
  const readPaper=()=>{if(!canStart||!day||!item)return
    void run('识别纸面作答','capture:'+item.item_id,async(signal,id)=>{
      const reader=captureRef.current
      if(!reader)throw Error('高拍仪尚未就绪。请连接设备、放稳纸张再拍，也可以输入作答。')
      const result=await reader((lease,image)=>api.capture(sessionId,plan.plan_id,day.day_number,item.item_id,lease,image,id,signal),signal)
      signal.throwIfAborted()
      setCapture(result);setAnswer(result.recognized_text)
      setNotice(result.quality_warning?'纸面有未读清的内容。请逐项核对，只留下本题答案，必要时重新拍摄。':result.recognized_text?'请对照纸面核对识别文字，只提交这道题的作答。':'没有读清作答，请调整光线重新拍摄，或直接输入。')
    })
  }
  useLayoutEffect(()=>{
    const claim=(command:CourseVoiceCommand)=>{
      if(!canStart||(command==='paper'&&!item)) return false
      if(retryNeedsConsent && (command==='start'||typeof command==='object'))return false
      if(typeof command==='object'){
        if(![plan.title,plan.subject].includes(command.startCourse))return false
        start();return true
      }
      if(command==='start')start();else if(command==='practice')practice();else readPaper()
      return true
    }
    voiceRef.current=claim
    return ()=>{if(voiceRef.current===claim)voiceRef.current=null}
  })
  function submit(){
    if(!canStart||!day||!item||!answer.trim())return
    void run('核对作答',JSON.stringify(['answer',item.item_id,answer,capture?.artifact_id,assisted]),async(signal,id)=>{
      const grade=await api.answer(sessionId,plan.plan_id,day.day_number,item.item_id,answer.trim(),capture?.artifact_id,assisted,id,signal)
      signal.throwIfAborted()
      if(grade.item_id!==item.item_id)throw Error('练习已变化，请重新读取。')
      if(grade.judgement==='needs_review'){
        const savedHelp=grade.pending_assisted===undefined?assisted:grade.pending_assisted
        setAssisted(savedHelp)
        setItems(rows=>rows.map(row=>row.item_id===item.item_id
          ? {...row,pending_assisted:savedHelp,pending_answer:answer.trim(),pending_capture:capture} : row))
        setNotice(grade.feedback || '这道题还要核对，可以补充步骤再提交。')
        return
      }
      setNotice(grade.feedback)
      await readDay(plan,day.day_number,signal)
      const next=await api.active(sessionId,signal);signal.throwIfAborted();onRefresh(next)
    })
  }
  return <section className="review-course" aria-label="计划复习课"><header className="course-header"><h2>{plan.title}</h2>
    <button onClick={onBack}>返回今日课表</button></header>
    <p>{day?.scheduled_date} · {plan.subject} · 第 {dayNumber} / {plan.total_days} 课 · 已完成 {plan.completed_days} 课</p>
    {day && <><h3>第 {day.day_number} 天 · {topics(day.goals)}</h3>
      {day.review_goals.length>0 && <p>这节课再练一练 · {topics(day.review_goals)}</p>}
      {day.teaching_focus?.map(item=><p key={item.title}>{item.title} · {item.instruction}</p>)}</>}
    <div className="course-controls">
      {canStart && <><button className="course-primary" disabled={!!pending || retryNeedsConsent} onClick={start}>开始上课</button>
        {retryNeedsConsent&&<button disabled={!!pending} onClick={()=>void run('重试讲解','start:'+plan.plan_id+'/'+dayNumber,(signal,id)=>teach(signal,id,true))}>确认重新请求讲解</button>}
        {!items.length && <button disabled={!!pending} onClick={practice}>开始课后练习</button>}</>}
    </div>
    {timeBudget && <p>本课 {timeBudget.lesson_minutes} 分钟 · 讲解 {timeBudget.teaching_minutes} 分钟 · 练习预留 {timeBudget.practice_minutes} 分钟</p>}
    <Schedule plan={plan}/>
    {items.length>0 && <p>共 {items.length} 题{timeBudget && <> · 建议练习 {timeBudget.planned_minutes} 分钟</>}</p>}
    {items.length>0 && day && <CourseWorksheetPrint timeBudget={timeBudget??undefined} title={plan.title} subject={plan.subject} dayNumber={day.day_number} items={items}/>}
    {items.map((row,index)=><div key={row.item_id} className="course-exercise">
      <strong>练习 {index+1} · {row.level}</strong>{row.estimated_minutes!=null && <span> · 预计 {row.estimated_minutes} 分钟</span>}<small>纸上题号 {row.worksheet_ref}</small><div><SubjectText text={row.question}/></div>
      {row.status==='answered'? <p>{resultLabel(row)} · {row.feedback}
        {row.reviewed_answer&&<small> · {row.answer_source==='paper'?'已核对的纸面作答':'已提交作答'}：{row.reviewed_answer}</small>}</p>
      : !canStart?<p>请按课表完成当日练习。</p>: selected!==row.item_id?<div><button disabled={!!pending} onClick={()=>{lecture.current?.abort();select(row);setNotice('')}}>作答第 {index+1} 题</button></div>
      : <><label>{capture?'核对纸面识别结果':'我的作答'}<textarea value={answer} maxLength={4000}
        disabled={!!pending} onFocus={()=>lecture.current?.abort()} onChange={event=>setAnswer(event.target.value)}/></label>
        <div className="course-controls" role="group" aria-label="这道题怎么做的">
          <button aria-pressed={assisted===false} disabled={!!pending||row.pending_assisted===true}
            onClick={()=>setAssisted(false)}>我自己做的</button>
          <button aria-pressed={assisted===true} disabled={!!pending} onClick={()=>setAssisted(true)}>我用过提示</button>
          <button aria-pressed={assisted===null} disabled={!!pending||row.pending_assisted===true}
            onClick={()=>setAssisted(null)}>暂不确定</button>
        </div>
        <div className="course-controls"><button disabled={!!pending} onClick={readPaper}>用高拍仪读取作答</button>
          <button className="course-primary" disabled={!answer.trim()||!!pending} onClick={submit}>{capture?'确认纸面作答并提交':'提交作答'}</button></div></>}
    </div>)}
    {plan.status==='completed' && <p>计划中的练习已完成。</p>}
    {pending && <p role="status">正在{pending}…</p>}
    {notice && <p role="status">{notice}</p>}{error && <p role="alert">{error}</p>}
  </section>
}
