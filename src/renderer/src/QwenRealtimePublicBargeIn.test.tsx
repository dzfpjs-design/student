import { act, cleanup, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { QwenRealtimeVoiceInput, resetPermanentQwenRecoveryForTests } from './QwenRealtimeVoiceInput'
import type { QwenRealtimeSessionCallbacks, QwenRealtimeVoiceSession } from './qwenRealtimeVoice'
import { resetVoiceCaptureCoordinatorForTests } from './voiceCaptureCoordinator'
import { clearVoiceCaptureContext, setVoiceQuestionCapture } from './voiceCaptureContext'
import { createNativeRuntimeBridge } from './nativeRuntimeBridge'
import { QwenNativeConversation } from './qwenNativeConversation'
import { playPublicReply } from './publicReplyPlayback'
import { interruptPublicReplies } from './publicReplyLifetime'
import type { NativeRealtimeForward } from '../../shared/nativeRealtimeCapability'

type TransportOptions = ConstructorParameters<typeof QwenRealtimeVoiceSession>[0]
const mock = vi.hoisted(() => ({
  callbacks: [] as QwenRealtimeSessionCallbacks[],
  sessions: [] as TransportOptions[],
  listeners: new Set<(state: string) => void>(), voice: 'idle', localOnly: true,
  gates: vi.fn(), stop: vi.fn(), queue: vi.fn(), cancel: vi.fn(), legacy: vi.fn(),
  forward: vi.fn(async (request: NativeRealtimeForward) => {
    if (request.operation === 'input') return { voice_input_id: 'voice-' + request.body?.local_input_id }
    throw Error('unexpected bridge operation')
  }),
}))
vi.mock('./qwenRealtimeVoice', () => ({ QwenRealtimeVoiceSession: class {
  constructor(options: TransportOptions) { mock.sessions.push(options); mock.callbacks.push(options.callbacks) }
  connect = async () => { mock.callbacks.at(-1)?.onStatus({ runtime: 'qwen_omni_realtime', phase: 'listening', speechActive: false, pendingUtterances: 0, recoverable: true }) }
  close = vi.fn(); interrupt = vi.fn(); setExternalPlaybackActive = mock.gates
  syncNativeAuthority = vi.fn(); syncConversationActivation = vi.fn(); enterLocalWakeRecovery = vi.fn(() => false)
  takePendingInputsForReconnect = () => []
  resumePendingInputs = vi.fn()
} }))
vi.mock('./companionVoice', async importOriginal => ({
  ...await importOriginal<typeof import('./companionVoice')>(), getCompanionVoiceState: () => mock.voice,
  getCompanionPlaybackLocalOnly: () => mock.localOnly, stopCompanionSpeech: mock.stop,
  subscribeCompanionVoice: (fn: (state: string) => void) => { mock.listeners.add(fn); return () => mock.listeners.delete(fn) },
}))
vi.mock('./LocalInputs', () => ({ queueManagedReply: mock.queue, cancelLocalSpeech: mock.cancel }))
vi.mock('./api', () => ({ localApi: { releaseDeviceLease: vi.fn().mockResolvedValue({}) } }))

const source = { sessionId: 'trial', childId: 'synthetic', agentTurnId: 'turn' }
const eligible = {status: 'eligible', leaseId: 'lease'}
const desktop = {
  openPublicReplySpeech: vi.fn(async () => eligible),
  generatePublicReplySpeech: vi.fn(async () => ({leaseId: 'lease', sampleRate: 24000,
    generationCompleted: true, renderedCompleted: false, frameCount: 1, sampleCount: 2, pcmBase64: 'AAAAAA=='})),
  settlePublicReplySpeech: vi.fn(async () => undefined),
  cancelPublicReplySpeech: vi.fn(async () => undefined),
  onPublicReplySpeechRetired: vi.fn(() => vi.fn()),
}
beforeEach(() => {
  vi.useFakeTimers(); vi.setSystemTime(100_000); vi.clearAllMocks()
  mock.callbacks.length = 0; mock.sessions.length = 0; mock.listeners.clear(); mock.voice = 'idle'; mock.localOnly = true
  resetVoiceCaptureCoordinatorForTests(); resetPermanentQwenRecoveryForTests()
  vi.stubGlobal('desktop',desktop)
})
afterEach(() => { cleanup(); clearVoiceCaptureContext('trial'); vi.useRealTimers(); resetVoiceCaptureCoordinatorForTests(); vi.unstubAllGlobals() })
const advance = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms) }) }
function mount(onPublicSpeechInterrupt = vi.fn(), onCurriculumTutor = vi.fn(), visibleLearningSource = false) {
  const nativeRuntime = createNativeRuntimeBridge({sessionId:source.sessionId,childId:source.childId,
    current:()=>true,forward:mock.forward})
  return render(<QwenRealtimeVoiceInput active audioAllowed nativeRuntime={nativeRuntime}
    sessionId={source.sessionId} childId={source.childId} childName="测试"
    wakeWord="小知" initialConversationActive onTurn={mock.legacy} onStatus={vi.fn()}
    onPublicSpeechInterrupt={onPublicSpeechInterrupt} onCurriculumTutor={onCurriculumTutor} visibleLearningSource={visibleLearningSource} />)
}

// Exercise the real native admission and the same public speech lease player
// as the workspace. Only the transport, IPC and final audio sink are doubles.
async function admit(text: string) {
  const session = mock.sessions[0], {callbacks} = session
  const ledger = new QwenNativeConversation('provider', {...session.nativeRuntime!,
    catalog:{version:1,protocol:'qwen_runtime_capability_v1',capabilities:[{
      name:'workspace.navigate',tool_name:'workspace_navigate',description:'Navigate.',
      required_arguments:[],arguments_schema:{type:'object',properties:{}},
    }]}},
    () => session.nativeAudioAllowed?.() === true,'host-1')
  const capture = {...callbacks.captureInputContext!(), localInputId:'input',capturedAt:Date.now(),source:'accepted_onset' as const}
  expect(ledger.startInput('input',capture)).toBe(true)
  const receipt = await ledger.completeInput('input',text)
  expect(receipt).toBeTruthy()
  callbacks.onInputCompleted?.(text,capture)
  expect(mock.forward).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    operation:'input',body:expect.objectContaining({transcript:text})}))
  expect(mock.legacy).not.toHaveBeenCalled()
  return {capture, receipt, callbacks}
}
function play() {
  const abandoned=vi.fn(), end=vi.fn(), started=vi.fn(), nativeEnd=vi.fn(), result=vi.fn()
  const done=playPublicReply(source,'运行时的公开回复',{onNotDelivered:abandoned,onPlaybackEnd:end},result,started,nativeEnd)
  return {done,abandoned,end,started,nativeEnd,result}
}
async function queueReply() {
  let finish!: (result: string) => void
  const queued = new Promise<string>(resolve => {finish = resolve})
  mock.queue.mockImplementationOnce(async provider => {
    for await (const chunk of provider.stream({signal:new AbortController().signal})) expect(chunk.pcm16.byteLength).toBe(4)
    return queued
  })
  const reply=play()
  await advance(1)
  expect(mock.queue).toHaveBeenCalledOnce()
  expect(desktop.generatePublicReplySpeech).toHaveBeenCalledExactlyOnceWith('lease')
  const [, , , start, options] = mock.queue.mock.calls[0]
  return {...reply,finish,start,options}
}
async function interrupt(mode: string, mounted: ReturnType<typeof mount>) {
  const callback=mock.callbacks[0]
  await act(async () => {
    if (mode === 'speech') callback.onUserSpeechStart?.()
    if (mode === 'stop') window.dispatchEvent(new Event('hsc-stop-realtime-speech'))
    if (mode === 'unmount') mounted.unmount()
    if (mode === 'privacy') window.dispatchEvent(new Event('hsc-privacy-pause'))
    if (mode === 'reconnect') callback.onStatus({runtime:'qwen_omni_realtime',phase:'error',
      speechActive:false,pendingUtterances:0,recoverable:true,detail:'连接已关闭'})
  })
}
describe('public local reply and realtime input integration', () => {
  it.each(['speech','stop','unmount','privacy','reconnect'])('cancels its preparing recovery playback after %s without accepting late audio receipts', async mode => {
    const mounted=mount(); await advance(1); await admit('帮我复习今天的错题')
    const reply=await queueReply()
    await interrupt(mode,mounted)
    expect(reply.options.speechKey).toEqual('runtime-public-turn')
    expect(mock.cancel).toHaveBeenCalledExactlyOnceWith(reply.options.speechKey)
    expect(reply.abandoned).toHaveBeenCalledOnce()
    reply.start(); reply.options.onPlaybackEnd()
    reply.finish('managed'); await reply.done
    expect(reply.started).not.toHaveBeenCalled()
    expect(reply.nativeEnd).not.toHaveBeenCalled()
    expect(reply.end).not.toHaveBeenCalled()
    expect(reply.abandoned).toHaveBeenCalledOnce()
    expect(desktop.settlePublicReplySpeech).toHaveBeenCalledExactlyOnceWith('lease','interrupted')
    expect(desktop.cancelPublicReplySpeech).not.toHaveBeenCalled()
  })
  it.each(['speech','stop','unmount','privacy','reconnect'])('never starts a late recovery voice after %s', async mode => {
    let finish!: (value: typeof eligible) => void
    desktop.openPublicReplySpeech.mockImplementationOnce(() => new Promise(resolve => {finish=resolve}))
    const mounted=mount(); await advance(1); await admit('打开高拍仪')
    const reply=play()
    await interrupt(mode,mounted)
    if(mode==='reconnect') await advance(1001)
    finish(eligible); await reply.done
    expect(mock.forward).toHaveBeenCalledOnce()
    expect(desktop.openPublicReplySpeech).toHaveBeenCalledExactlyOnceWith(source)
    expect(desktop.cancelPublicReplySpeech).toHaveBeenCalledExactlyOnceWith('lease')
    expect(desktop.generatePublicReplySpeech).not.toHaveBeenCalled()
    expect(mock.queue).not.toHaveBeenCalled()
    expect(reply.abandoned).toHaveBeenCalledOnce()
    expect(reply.end).not.toHaveBeenCalled()
  })
  it.each(['speech','stop','unmount','privacy','reconnect','question'])('invalidates a slow native Tutor result before playback after %s', async mode => {
    const dispatch={version:1 as const,subject:'数学',action_id:'curriculum-tutor-'+'a'.repeat(64)}
    const admission={voice_input_id:'voice-input',curriculum_tutor:dispatch}
    const onTutor = vi.fn().mockReturnValue(true)
    mock.forward.mockResolvedValueOnce(admission)
    const mounted=mount(vi.fn(),onTutor); await advance(1)
    const text='这道题该怎么做？'
    const {callbacks,capture,receipt}=await admit(text)
    expect(receipt?.curriculum_tutor).toEqual(dispatch)
    expect(callbacks.onCurriculumTutor?.(text,capture,receipt!.curriculum_tutor!,()=>true)).toBe(true)
    expect(onTutor).toHaveBeenCalledExactlyOnceWith(text,dispatch,expect.any(Function),expect.any(AbortSignal))
    const current = vi.mocked(onTutor).mock.calls[0][2]
    expect(current()).toBe(true)
    if (mode==='question') {
      await act(async () => {
        setVoiceQuestionCapture('trial','synthetic',{kind:'diagnostic',binding:{prompt_id:'next',item_version:'v1'}})
        setVoiceQuestionCapture('trial','synthetic',null)
      })
    } else await interrupt(mode,mounted)
    expect(onTutor.mock.calls[0][3].aborted).toBe(true)
    expect(current()).toBe(false)
    expect(mock.forward).toHaveBeenCalledOnce()
    expect(mock.queue).not.toHaveBeenCalled()
  })
  it('consumes a delayed curriculum admission after a topic change without replay or supplier fallback', async () => {
    const dispatch={version:1 as const,subject:'数学',action_id:'curriculum-tutor-'+'b'.repeat(64)}
    const admission={voice_input_id:'voice-input',curriculum_tutor:dispatch}
    mock.forward.mockResolvedValueOnce(admission)
    const onTutor=vi.fn().mockReturnValue(true)
    mount(vi.fn(),onTutor,true); await advance(1)
    const text='这题怎么列式？'
    const {callbacks,capture,receipt}=await admit(text)
    await act(async () => {
      setVoiceQuestionCapture('trial','synthetic',{kind:'diagnostic',binding:{prompt_id:'next',item_version:'v1'}})
    })
    expect(callbacks.onCurriculumTutor?.(text,capture,receipt!.curriculum_tutor!,()=>true)).toBe(true)
    expect(onTutor).not.toHaveBeenCalled()
    expect(mock.forward).toHaveBeenCalledOnce()
  })
  it.each([true, false])('preserves protected=%s across playback notification and reconnection', async localOnly => {
    const interrupt = vi.fn()
    mount(interrupt); await advance(1)
    await act(async () => {
      mock.voice = 'speaking'; mock.localOnly = localOnly
      mock.listeners.forEach(fn => fn('speaking'))
    })
    expect(mock.gates).toHaveBeenLastCalledWith(true, localOnly)
    mock.callbacks[0].onUserSpeechStart?.()
    expect(interrupt).toHaveBeenCalledTimes(localOnly ? 0 : 1)
    expect(mock.stop).toHaveBeenCalledTimes(localOnly ? 0 : 1)
    await act(async () => mock.callbacks[0].onStatus({ runtime: 'qwen_omni_realtime', phase: 'error', speechActive: false, pendingUtterances: 0, recoverable: true, detail: '连接已关闭' }))
    await advance(45_000)
    expect(mock.callbacks).toHaveLength(2)
    expect(mock.gates).toHaveBeenLastCalledWith(true, localOnly)
  })

  it('preserves an active reply on retirement of a different child or session', async () => {
    mount(); await advance(1); await admit('这里为什么要除？')
    const reply=await queueReply()
    interruptPublicReplies({sessionId:source.sessionId, childId:'other-child'})
    interruptPublicReplies({sessionId:'other-session', childId:source.childId})
    expect(mock.cancel).not.toHaveBeenCalled()
    expect(reply.options.isCurrent()).toBe(true)
    reply.start(); reply.options.onPlaybackEnd(); reply.finish('managed')
    await reply.done; await advance(1)
    expect(desktop.settlePublicReplySpeech.mock.calls).toEqual([['lease','started'],['lease','rendered']])
    expect(reply.end).toHaveBeenCalledOnce()
    expect(reply.abandoned).not.toHaveBeenCalled()
  })
  it('retires a generating lease without claiming that ungenerated audio was rendered', async () => {
    const mounted=mount(); await advance(1); await admit('换一道题')
    let finish!: () => void
    mock.queue.mockImplementationOnce(() => new Promise(resolve => {finish=()=>resolve('text_only')}))
    const reply=play()
    await advance(1); await interrupt('stop',mounted)
    finish(); await reply.done
    expect(mock.cancel).toHaveBeenCalledExactlyOnceWith('runtime-public-turn')
    expect(desktop.cancelPublicReplySpeech).toHaveBeenCalledExactlyOnceWith('lease')
    expect(desktop.settlePublicReplySpeech).not.toHaveBeenCalled()
    expect(reply.abandoned).toHaveBeenCalledExactlyOnceWith('cancelled')
    expect(reply.end).not.toHaveBeenCalled()
  })
  it.each(['cancelled','unavailable','delivered'])('settles recovery reply %s exactly once without late delivery', async mode => {
    mount(); await advance(1); await admit('帮我检查这道题')
    const reply=await queueReply()
    if(mode==='delivered') reply.options.onPlaybackEnd()
    else reply.options.onNotDelivered(mode)
    reply.finish(mode==='delivered'?'managed':'text_only'); await reply.done
    reply.options.onPlaybackEnd(); reply.options.onNotDelivered('cancelled'); reply.start()
    await advance(1)
    expect(reply.end).toHaveBeenCalledTimes(mode==='delivered'?1:0)
    expect(reply.nativeEnd).toHaveBeenCalledTimes(mode==='delivered'?1:0)
    expect(reply.abandoned).toHaveBeenCalledTimes(mode==='delivered'?0:1)
    expect(reply.started).not.toHaveBeenCalled()
    expect(desktop.settlePublicReplySpeech).toHaveBeenCalledExactlyOnceWith('lease',
      mode==='delivered'?'rendered':mode==='cancelled'?'interrupted':'unconfirmed')
  })
})
