import type { QwenRealtimeInputCapture } from './qwenRealtimeVoice'

// This only reserves an admitted manual utterance for the host. It cannot
// choose a revision or an exercise. The server rechecks the original ASR,
// child, session, current answer owner and frozen-document proof.
const digits = '[0-9零〇一二两三四五六七八九十百]+'
const locator = new RegExp('^(?:小知)?(?:能不能|可以|能)?(?:请)?(?:帮我|给我|帮忙)?'
  + '(?:讲解|讲讲|讲|读读|读|念|看看|看|教我|说说)?(?:一下|一讲|一遍|下)?'
  + '(?:这张|这份|这页|这本|这道)?(?:试卷|卷子|作业|练习册|纸|书|题目)?(?:上的|上|里的|的)?'
  + `(?:第${digits}(?:道|个)?题|例(?:题)?${digits})(?:的)?`
  + `(?:第${digits}(?:小题|小问|问)|(?:第)?\\(${digits}\\)(?:小题|小问|问)?)?`
  + '(?:怎么做|怎么解|怎么算|怎么写|怎么讲|怎么想|是什么意思|我不会做|我不会|我没看懂|讲一下|讲讲)?'
  + '(?:吧|吗|呢|可以吗)?$')

export function numberedPageVoiceRequest(text: string, capture: QwenRealtimeInputCapture): boolean {
  const ref = capture.reference
  return capture.source === 'accepted_onset' && !capture.carryoverConfirmationId
    && (!ref.question_reference || ref.question_reference.kind === 'document') && !ref.mistake_learning
    && !ref.activity_reference && !ref.task_choice_reference && !ref.pending_evaluation_turn_id
    && !ref.local_recovery_only && locator.test(text.normalize('NFKC').replace(/[\s,。.!?、]/gu, ''))
}
