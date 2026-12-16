import {cleanup,fireEvent,render,screen,waitFor,within} from '@testing-library/react'
import {createRef} from 'react'
import {afterEach,beforeEach,expect,it,vi} from 'vitest'
import {ParentReviewCourse} from './ParentReviewCourse'
import {ChildReviewCourse,courseVoiceCommand,type CourseVoiceCommand} from './ReviewCourse'
import {reviewCourseApi as api,type CoursePractice,type CourseList,type PaperCapture,type ReviewCourse} from './reviewCourseApi'
import type {TutorTurn} from './types'

const today='2026-11-29'
function course(id:string,subject:string):ReviewCourse {
  return {plan_id:id,version:1,grade:'小学四年级',title:subject+'复习',subject,semester:'上册',edition:'苏教版',
    current_day:1,start_date:today,end_date:today,weekdays:[7],minutes_per_lesson:25,total_days:1,completed_days:0,status:'active',
    weak_goals:[],days:[{day_number:1,scheduled_date:today,original_date:today,completed_at:null,status:'current',
      goals:[{node_id:id+'-n',title:subject+'教材目标'}],review_goals:[]}]}
}
const math=course('math-plan','数学'),eng=course('eng-plan','英语')
const list=(plans:ReviewCourse[]):CourseList=>({plans,plan:plans[0]??null,agenda:{date:today,total_minutes:plans.length*25,
  scheduled:plans.map(p=>({plan_id:p.plan_id,subject:p.subject,scheduled_date:today,title:p.title,day_number:1,status:'current',minutes_per_lesson:25}))}})
const item:CoursePractice={item_id:'x1',node_id:'m1',question:'计算 670 ÷ 67',level:'基础题',position:1,worksheet_ref:'XZ-A1',status:'ready',judgement:null}
const turn={session_id:'s1',child_id:'c1',turn_id:'t1',subject:'英语',
  output_envelope:{review_course_lesson:{plan_id:'eng-plan',day_number:1,source_key:'course-english'}}} as TutorTurn
function child(){
  const voiceRef=createRef<((cmd:CourseVoiceCommand)=>boolean)|null>()
  const onPresent=vi.fn(async(_turn:TutorTurn,_signal:AbortSignal)=>true)
  const captureRef=createRef<PaperCapture|null>()
  captureRef.current=async(save,signal)=>{signal.throwIfAborted();return save('live-lease','paper-image')}
  const props={sessionId:'s1',childId:'c1',voiceRef,captureRef,onPresent,onPracticeActive:vi.fn()}
  return {...render(<ChildReviewCourse {...props}/>),props}
}
beforeEach(()=>{
  vi.spyOn(api,'active').mockResolvedValue(list([math,eng]))
  vi.spyOn(api,'parent').mockResolvedValue(list([math,eng]))
  vi.spyOn(api,'items').mockResolvedValue({items:[],day_completed:false})
  vi.spyOn(api,'start').mockResolvedValue(turn)
})
afterEach(()=>{cleanup();vi.restoreAllMocks()})

it('shows the family why this lesson will start differently',async()=>{
  const adapted=course('guided','数学')
  adapted.days[0].teaching_focus=[{title:'等份除法',basis:'在帮助下作答 1 次。',instruction:'先看一小步，再独立试一道。'}]
  vi.mocked(api.parent).mockResolvedValue(list([adapted]))
  render(<ParentReviewCourse childId="c1"/>)
  const card=(await screen.findByRole('heading',{name:'数学复习'})).closest('article')!
  fireEvent.click(within(card).getByRole('button',{name:'管理课程'}))
  expect(await screen.findByText('等份除法 · 在帮助下作答 1 次。先看一小步，再独立试一道。')).toBeInTheDocument()
})

it('starts exactly the selected plan with its board, rather than the first of two due courses',async()=>{
  const {props}=child()
  const card=(await screen.findByRole('heading',{name:'英语复习 · 第 1 课'})).closest('article')!
  fireEvent.click(within(card).getByRole('button',{name:'开始上课'}))
  await waitFor(()=>expect(props.onPresent).toHaveBeenCalledWith(turn,expect.any(AbortSignal)))
  expect(api.start).toHaveBeenCalledWith('s1','eng-plan',1,expect.any(String),expect.any(AbortSignal),false)
  expect(courseVoiceCommand('小知，先上英语课。','小知')).toEqual({startCourse:'英语'})
  const signal=props.onPresent.mock.calls[0][1]
  await screen.findByText(/本课讲解已打开/)
  expect(signal.aborted).toBe(false)
  fireEvent.click(screen.getByRole('button',{name:'返回今日课表'}))
  expect(signal.aborted).toBe(true)
  await screen.findByRole('heading',{name:'数学复习 · 第 1 课'})
})
it('rejects a stale lesson receipt from a different plan or day of the same student',async()=>{
  vi.mocked(api.start).mockResolvedValue({...turn,subject:'数学'})
  const {props}=child()
  const card=(await screen.findByRole('heading',{name:'数学复习 · 第 1 课'})).closest('article')!
  fireEvent.click(within(card).getByRole('button',{name:'开始上课'}))
  expect(await screen.findByRole('alert')).toHaveTextContent('课程已切换')
  expect(props.onPresent).not.toHaveBeenCalled()
})
it('shows the saved lesson and worksheet timing without inventing estimates for older worksheets',async()=>{
  vi.mocked(api.items).mockResolvedValueOnce({items:[{...item,estimated_minutes:5,answer_lines:3}],day_completed:false,
    time_budget:{lesson_minutes:25,teaching_minutes:9,practice_minutes:16,planned_minutes:5}})
    .mockResolvedValueOnce({items:[item],day_completed:false})
  child()
  for(const subject of ['数学','英语']){
    const card=(await screen.findByRole('heading',{name:subject+'复习 · 第 1 课'})).closest('article')!
    fireEvent.click(within(card).getByRole('button',{name:'查看课程'}))
    await screen.findByText(/共 1 题/)
    if(subject==='数学'){
      expect(screen.getByText(/建议练习 5 分钟/)).toBeVisible()
      expect(screen.getByText(/讲解 9 分钟 · 练习预留 16 分钟/)).toBeVisible()
      expect(screen.getByText(/预计 5 分钟/)).toBeVisible()
      fireEvent.click(screen.getByRole('button',{name:'返回今日课表'}))
    }else{
      expect(screen.queryByText(/建议练习|练习预留|预计.*分钟/)).not.toBeInTheDocument()
    }
  }
})
it('requires confirmation of the selected paper answer and shows feedback on the same course after marking',async()=>{
  vi.mocked(api.items).mockResolvedValueOnce({items:[item],day_completed:false})
    .mockResolvedValueOnce({items:[{...item,status:'answered',judgement:'correct',reviewed_answer:'10',answer_source:'paper'}],day_completed:true})
  const capture=vi.spyOn(api,'capture').mockResolvedValue({artifact_id:'artifact',recognized_text:'1O',quality_warning:true})
  const answer=vi.spyOn(api,'answer').mockResolvedValue({item_id:'x1',judgement:'correct',feedback:'可以用乘法核对。',day_completed:true})
  child()
  const card=(await screen.findByRole('heading',{name:'数学复习 · 第 1 课'})).closest('article')!
  fireEvent.click(within(card).getByRole('button',{name:'查看课程'}))
  fireEvent.click(await screen.findByRole('button',{name:'用高拍仪读取作答'}))
  const field=await screen.findByLabelText('核对纸面识别结果')
  expect(field).toHaveValue('1O');expect(capture).toHaveBeenCalledWith('s1','math-plan',1,'x1','live-lease','paper-image',expect.any(String),expect.any(AbortSignal))
  expect(answer).not.toHaveBeenCalled()
  fireEvent.change(field,{target:{value:'10'}})
  expect(screen.getByRole('button',{name:'暂不确定',pressed:true})).toBeVisible()
  fireEvent.click(screen.getByRole('button',{name:'我用过提示'}))
  fireEvent.click(screen.getByRole('button',{name:'确认纸面作答并提交'}))
  await waitFor(()=>expect(answer).toHaveBeenCalledWith('s1','math-plan',1,'x1','10','artifact',true,expect.any(String),expect.any(AbortSignal)))
  expect(await screen.findByText(/已核对的纸面作答：10/)).toBeInTheDocument()
})
it('keeps a saved help disclosure while correcting or switching away from an unresolved answer',async()=>{
  vi.mocked(api.items).mockResolvedValue({items:[item,{...item,item_id:'x2'}],day_completed:false})
  vi.spyOn(api,'answer').mockResolvedValue({item_id:'x1',judgement:'needs_review',feedback:'请核对作答。',day_completed:false,pending_assisted:true})
  child()
  const card=(await screen.findByRole('heading',{name:'数学复习 · 第 1 课'})).closest('article')!
  fireEvent.click(within(card).getByRole('button',{name:'查看课程'}))
  fireEvent.change(await screen.findByLabelText('我的作答'),{target:{value:'妈妈告诉我答案。'}})
  fireEvent.click(screen.getByRole('button',{name:'提交作答'}))
  expect(await screen.findByText('请核对作答。')).toBeVisible()
  expect(screen.getByRole('button',{name:'我自己做的'})).toBeDisabled()
  fireEvent.click(screen.getByRole('button',{name:'作答第 2 题'}))
  expect(screen.getByRole('button',{name:'暂不确定',pressed:true})).toBeEnabled()
  fireEvent.click(screen.getByRole('button',{name:'作答第 1 题'}))
  expect(screen.getByLabelText('我的作答')).toHaveValue('妈妈告诉我答案。')
  expect(screen.getByRole('button',{name:'我用过提示',pressed:true})).toBeVisible()
})
it('recovers an unresolved answer and prevents a different child’s Tutor response from playing',async()=>{
  vi.mocked(api.items).mockResolvedValue({items:[{...item,pending_answer:'修改后的草稿',pending_assisted:true}],day_completed:false})
  vi.mocked(api.start).mockResolvedValue({...turn,child_id:'someone-else'})
  const {props}=child()
  const card=(await screen.findByRole('heading',{name:'数学复习 · 第 1 课'})).closest('article')!
  fireEvent.click(within(card).getByRole('button',{name:'开始上课'}))
  expect(await screen.findByRole('alert')).toHaveTextContent('课程已切换')
  expect(props.onPresent).not.toHaveBeenCalled()
  expect(screen.getByLabelText('我的作答')).toHaveValue('修改后的草稿')
  expect(screen.getByRole('button',{name:'我用过提示',pressed:true})).toBeVisible()
  expect(screen.getByRole('button',{name:'我自己做的'})).toBeDisabled()
})
it.each([null,false] as const)('submits the selected independence status %s and shows the saved judgment',async assisted=>{
  const independent=assisted===false ? true : null
  vi.mocked(api.items).mockResolvedValueOnce({items:[item],day_completed:false})
    .mockResolvedValueOnce({items:[{...item,status:'answered',judgement:'correct',independent,reviewed_answer:'10'}],day_completed:true})
  const answer=vi.spyOn(api,'answer').mockResolvedValue({item_id:'x1',judgement:'correct',feedback:'计算正确。',day_completed:true,independent})
  child()
  const card=(await screen.findByRole('heading',{name:'数学复习 · 第 1 课'})).closest('article')!
  fireEvent.click(within(card).getByRole('button',{name:'查看课程'}))
  fireEvent.change(await screen.findByLabelText('我的作答'),{target:{value:'10'}})
  if(independent)fireEvent.click(screen.getByRole('button',{name:'我自己做的'}))
  fireEvent.click(screen.getByRole('button',{name:'提交作答'}))
  await waitFor(()=>expect(answer).toHaveBeenCalledWith('s1','math-plan',1,'x1','10',undefined,assisted,expect.any(String),expect.any(AbortSignal)))
  expect(await screen.findByText(independent?/独立答对/:/答对了，待独立复测/)).toBeVisible()
})
it('shows partial practice on the active course and keeps unfinished work out of completed history',async()=>{
  const plan=course('partial','数学')
  plan.days[0].practice_progress={checked:2,total:4,awaiting_review:1}
  plan.days[0].outcome_counts={correct_independent:0,correct_assisted:1,correct_unconfirmed:1,incorrect:0}
  vi.mocked(api.parent).mockResolvedValue(list([plan]))
  render(<ParentReviewCourse childId="c1"/>)
  expect(await screen.findByText(/本课练习已判 2 \/ 4 题/)).toHaveTextContent('待核对 1 题')
  expect(screen.getByText(/已完成 0 \/ 1 课/)).toBeVisible()
  fireEvent.click(screen.getByRole('button',{name:'管理课程'}))
  expect(screen.getByText(/独立答对 0 题 · 提示后答对 1 题 · 答对但独立性待核对 1 题/)).toBeVisible()
  fireEvent.click(screen.getByRole('button',{name:'返回我的课程'}))
  fireEvent.click(screen.getByRole('button',{name:'完成记录'}))
  expect(screen.queryByText(/独立答对/)).toBeNull()
})
it('points parents to captured and unresolved work without treating either as an incorrect answer',async()=>{
  const plan=course('photographed','数学')
  plan.days[0].practice_progress={checked:0,total:3,awaiting_review:2,paper_positions:[1],resubmit_positions:[3]}
  vi.mocked(api.parent).mockResolvedValue(list([plan]))
  render(<ParentReviewCourse childId="c1"/>)
  expect(await screen.findByText(/本课练习已判 0 \/ 3 题/)).toHaveTextContent('待核对 2 题')
  expect(screen.getByText(/第 1 题.*核对纸面/)).toBeVisible()
  expect(screen.getByText(/第 3 题.*重新提交/)).toBeVisible()
  fireEvent.click(screen.getByRole('button',{name:'管理课程'}))
  expect(screen.getByText(/第 3 题.*重新提交/)).toBeVisible()
  expect(screen.queryByText(/独立答对|需巩固/)).toBeNull()
})
it('separates correct work awaiting independent confirmation in the parent history',async()=>{
  const plan=course('history','数学')
  plan.days[0].completed_at='2026-11-29T08:00:00Z'
  plan.days[0].outcome_counts={correct_independent:0,correct_assisted:1,correct_unconfirmed:2,incorrect:2,partial:1}
  plan.days[0].assisted_review=[{level:'变式题',incorrect:0,partial:1},{level:'提高题',incorrect:1,partial:0}]
  vi.mocked(api.parent).mockResolvedValue(list([plan]))
  render(<ParentReviewCourse childId="c1"/>)
  fireEvent.click(await screen.findByRole('button',{name:'管理课程'}))
  expect(await screen.findByText(/独立答对 0 题 · 提示后答对 1 题 · 答对但独立性待核对 2 题/)).toBeVisible()
  expect(screen.getByText(/需巩固 3 题/)).toBeVisible()
  expect(screen.getByText(/变式题提示后部分答对 1 题/)).toBeVisible()
  expect(screen.getByText(/提高题提示后仍有误 1 题/)).toBeVisible()
})
it('requires the parent to choose an unbound installed edition and submits the confirmed calendar',async()=>{
  vi.spyOn(api,'textbooks').mockResolvedValue({textbooks:[{edition:'苏教版',semester:'上册',topic_count:50,selected:false}]})
  const create=vi.spyOn(api,'create').mockResolvedValue({plan:math})
  render(<ParentReviewCourse childId="c1"/>)
  fireEvent.click(await screen.findByRole('button',{name:'＋ 新建课程'}))
  fireEvent.change(screen.getByLabelText('复习要求'),{target:{value:'从明天起为四年级孩子安排十天数学上册，每次二十分钟'}})
  await screen.findByRole('option',{name:/苏教版/})
  expect(screen.getByRole('button',{name:'生成并保存课程'})).toBeDisabled()
  fireEvent.change(screen.getByLabelText('教材'),{target:{value:'苏教版'}})
  fireEvent.click(screen.getByRole('button',{name:'生成并保存课程'}))
  await waitFor(()=>expect(create).toHaveBeenCalledWith('c1',expect.objectContaining({edition:'苏教版',days:10,start_date:'2026-11-30',minutes_per_lesson:20}),expect.any(String),expect.any(AbortSignal)))
})
it('can reschedule one lesson with the original course version',async()=>{
  const change=vi.spyOn(api,'change').mockResolvedValue({plan:eng})
  render(<ParentReviewCourse childId="c1"/>)
  const card=(await screen.findByRole('heading',{name:'英语复习'})).closest('article')!
  fireEvent.click(within(card).getByRole('button',{name:'管理课程'}))
  fireEvent.click(screen.getByRole('button',{name:'调整第 1 课日期'}))
  fireEvent.change(screen.getByLabelText('新的上课日期'),{target:{value:'2026-11-30'}})
  fireEvent.click(screen.getByRole('button',{name:'保存调课'}))
  await waitFor(()=>expect(change).toHaveBeenCalledWith('c1',expect.objectContaining({plan_id:'eng-plan',version:1}),
    {operation:'reschedule',day_number:1,scheduled_date:'2026-11-30'},expect.any(String),expect.any(AbortSignal)))
})
