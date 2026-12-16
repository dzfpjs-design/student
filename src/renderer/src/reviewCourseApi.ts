import { request, requestParentLocal } from './api'
import type { TutorTurn } from './types'

export type ReviewGoal = { node_id: string; title: string }
export type ReviewDay = {
  teaching_focus?: { title: string; instruction: string; basis: string }[]
  practice_progress?: {total:number; checked:number; awaiting_review:number; paper_positions?:number[]; resubmit_positions?:number[]}
  assisted_review?: {level:'基础题'|'变式题'|'提高题'|'未分层练习';incorrect:number;partial:number}[]
  original_date:string; scheduled_date:string; completed_at:string|null; completed_minutes_planned?:number|null;outcome_counts?:{correct_independent:number;correct_assisted:number;correct_unconfirmed?:number;incorrect:number;partial?:number}; day_number: number; status: 'upcoming' | 'current' | 'completed'; goals: ReviewGoal[]; review_goals: ReviewGoal[]
}
export type ReviewCourse = {
  plan_id: string; grade: string; subject: string; semester: string; edition: string; title: string
  coverage?:{chapters:number;matched_chapters:number;unmatched_chapters:string[]};version:number; start_date:string; end_date:string; weekdays:number[]; minutes_per_lesson:number; total_days:number; completed_days:number; weak_goals:ReviewGoal[]
  current_day: number; status: 'active' | 'paused' | 'completed'; days: ReviewDay[]
}
export type PaperRecognition = { artifact_id: string; recognized_text: string; quality_warning?:boolean }
export type CoursePractice = {
  estimated_minutes?:number;answer_lines?:number;worksheet_ref:string;level:'基础题'|'变式题'|'提高题';position:number;item_id: string; node_id: string; question: string; status: 'ready' | 'answered'
  judgement: 'correct' | 'incorrect' | 'partial' | 'needs_review' | null; feedback?: string | null
  pending_capture?: PaperRecognition | null;pending_answer?:string;pending_assisted?:boolean|null;reviewed_answer?:string;independent?:boolean|null;answer_source?:'paper'|'typed'
}
export type PaperCapture = <T extends {artifact_id:string}>(read:(lease:string, image:string)=>Promise<T>, signal:AbortSignal)=>Promise<T>

const e = encodeURIComponent
const parent = (child:string) => '/v1/parent/children/'+e(child)+'/review-course'
const active = (session:string) => '/v1/sessions/'+e(session)+'/review-course'
const day = (session:string, plan:string, number:number) => active(session)+'/'+e(plan)+'/days/'+number
const post = (data:unknown,signal:AbortSignal) => ({ method:'POST', signal, body:JSON.stringify(data) })
export type CourseAgenda = {date:string;total_minutes:number;scheduled:{plan_id:string;title:string;subject:string;day_number:number;status:string;minutes_per_lesson:number;scheduled_date:string}[]}
export type CourseList = {plans:ReviewCourse[];plan:ReviewCourse|null;agenda:CourseAgenda}
export type CourseSettings = {edition?:string;request?:string;title?:string;subject?:string;semester?:string;days?:number;start_date?:string;end_date?:string;weekdays?:number[];minutes_per_lesson?:number}
export type CourseChange = CourseSettings & {operation:'edit'|'pause'|'resume'|'reschedule';day_number?:number;scheduled_date?:string}
type PlanResult = {plan:ReviewCourse|null}
export type CourseTimeBudget = {lesson_minutes:number; teaching_minutes:number; practice_minutes:number; planned_minutes:number}
type Exercises = {items:CoursePractice[]; day_completed:boolean; time_budget?:CourseTimeBudget|null}

export const reviewCourseApi = {
  textbooks: (child:string,subject:string,semester:string,signal:AbortSignal) =>
    requestParentLocal<{textbooks:{edition:string;semester:string;topic_count:number;selected:boolean}[]}>(
      parent(child)+'/textbooks?'+new URLSearchParams({subject,semester}),{signal}),
  parent: (child:string,signal:AbortSignal,date?:string) => requestParentLocal<CourseList>(parent(child)+(date?'?date='+e(date):''),{signal}),
  create: (child:string,settings:CourseSettings,key:string,signal:AbortSignal) =>
    requestParentLocal<PlanResult>(parent(child),post({...settings,client_action_id:key},signal)),
  change: (child:string,plan:ReviewCourse,change:CourseChange,key:string,signal:AbortSignal) =>
    requestParentLocal<PlanResult>(parent(child)+'/'+e(plan.plan_id),{...post({...change,expected_version:plan.version,client_action_id:key},signal),method:'PATCH'}),
  active: (session:string,signal:AbortSignal) => request<CourseList>(active(session),{signal}),
  start: (session:string,plan:string,n:number,key:string,signal:AbortSignal,confirmUnknown=false) =>
    request<TutorTurn>(day(session,plan,n)+'/start',post({client_action_id:key,confirm_unknown_outcome_retry:confirmUnknown},signal),false,true),
  items: (session:string,plan:string,n:number,signal:AbortSignal) =>
    request<Exercises>(day(session,plan,n)+'/practice',{signal}),
  generate: (session:string,plan:string,n:number,key:string,signal:AbortSignal) =>
    request<Exercises>(day(session,plan,n)+'/practice',post({client_action_id:key},signal),false,true),
  capture: (session:string,plan:string,n:number,item:string,lease:string,image:string,key:string,signal:AbortSignal) =>
    request<PaperRecognition>(day(session,plan,n)+'/practice/'+e(item)+'/capture',
      post({lease_id:lease,image_base64:image,client_action_id:key},signal),false,true),
  answer: (session:string,plan:string,n:number,item:string,answer:string,artifact:string|undefined,assisted:boolean|null,key:string,signal:AbortSignal) =>
    request<{item_id:string;judgement:'correct'|'incorrect'|'partial'|'needs_review';feedback:string;day_completed:boolean;independent?:boolean|null;pending_assisted?:boolean|null}>(
      day(session,plan,n)+'/practice/'+e(item)+'/answer',post({answer,artifact_id:artifact,assisted,
        independent_confirmed:assisted===false,client_action_id:key},signal),false,true)
}
