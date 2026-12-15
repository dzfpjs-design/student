import { act, cleanup, render } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QwenRealtimeVoiceInput as CurrentVoiceInput, QWEN_REALTIME_SESSION_REFRESH_MS, resetPermanentQwenRecoveryForTests } from './QwenRealtimeVoiceInput'
import { createNativeRuntimeBridge } from './nativeRuntimeBridge'
import type { QwenRealtimeSessionCallbacks, QwenRealtimeQueuedInput, QwenRealtimeVoiceSession } from './qwenRealtimeVoice'
import type { NativeRealtimeForward } from '../../shared/nativeRealtimeCapability'
import { QwenNativeConversation } from './qwenNativeConversation'
import { LocalStandbyWakeControl } from './localStandbyWakeControl'
import { claimVoiceCapture, releaseVoiceCapture, resetVoiceCaptureCoordinatorForTests } from './voiceCaptureCoordinator'
import { clearVoiceCaptureContext, setVoiceQuestionCapture } from './voiceCaptureContext'

type TransportOptions = ConstructorParameters<typeof QwenRealtimeVoiceSession>[0]
// Native input admission goes through the session bridge. Never reinstall the
// legacy callbacks here: a second dispatch would execute the same input twice.
const mock = vi.hoisted(() => ({
  transports: [] as { options: TransportOptions; callbacks: QwenRealtimeSessionCallbacks; close: ReturnType<typeof vi.fn>; pending: string[]; resumed: string[][] }[],
  forward: vi.fn(async (request: NativeRealtimeForward) => {
    if (request.operation === 'input') return { voice_input_id: 'voice-' + request.body?.local_input_id }
    if (request.operation === 'dialogue') return {}
    throw new Error('unexpected native bridge request')
  }),
  register: vi.fn(), release: vi.fn(), renew: vi.fn(), diagnostic: vi.fn(), connect: vi.fn(),
}))
vi.mock('./qwenRealtimeVoice', () => ({ QwenRealtimeVoiceSession: class {
  pending: string[] = []
  resumed: string[][] = []
  close = vi.fn(() => { this.pending = [] }); interrupt = vi.fn(); setExternalPlaybackActive = vi.fn()
  syncNativeAuthority = vi.fn(); syncConversationActivation = vi.fn(); enterLocalWakeRecovery = vi.fn(() => false)
  readPlannedRefreshState = vi.fn().mockResolvedValue({ current: true, known: true, fresh: true, pending: false })
  takePendingInputsForReconnect = () => this.pending.splice(0)
  resumePendingInputs = (values: string[]) => { this.resumed.push([...values]); this.pending.push(...values) }
  constructor(public options: TransportOptions) {
    mock.transports.push(this)
  }
  get callbacks() { return this.options.callbacks }
  async connect() {
    await mock.connect()
    await this.options.callbacks.onMicrophoneOpen?.({} as MediaStreamTrack)
    this.options.callbacks.onStatus({ runtime: 'qwen_omni_realtime', phase: 'listening', speechActive: false, pendingUtterances: 0, recoverable: true })
  }
} }))

// Exercise the current native Runtime admission path, while retaining a fake
// transport so the tests never open audio hardware or contact a cloud service.
function QwenRealtimeVoiceInput(props: ComponentProps<typeof CurrentVoiceInput>) {
  const nativeRuntime = createNativeRuntimeBridge({
    sessionId: props.sessionId, childId: props.childId, current: () => true,
    forward: mock.forward,
  })
  return <CurrentVoiceInput visibleLearningSource {...props} audioAllowed nativeRuntime={nativeRuntime} />
}
vi.mock('./mediaDevices', () => ({ mediaDeviceRegistration: vi.fn().mockResolvedValue({ systemIdHash: 'synthetic', capabilities: {} }) }))
vi.mock('./api', () => ({ localApi: { registerDevice: mock.register, releaseDeviceLease: mock.release, renewDeviceLease: mock.renew } }))
vi.mock('./companionVoice', async importOriginal => ({
  ...await importOriginal<typeof import('./companionVoice')>(), getCompanionVoiceState: () => 'idle', getCompanionPlaybackLocalOnly: () => true,
  stopCompanionSpeech: vi.fn(), subscribeCompanionVoice: () => () => {}, speakCompanion: vi.fn() }))

beforeEach(() => {
  resetPermanentQwenRecoveryForTests()
  mock.forward.mockClear()
  vi.useFakeTimers(); vi.setSystemTime(100_000); mock.transports.length = 0
  mock.register.mockReset(); mock.release.mockReset().mockResolvedValue({}); mock.renew.mockReset().mockResolvedValue({})
  mock.connect.mockReset().mockResolvedValue(undefined); mock.diagnostic.mockReset().mockResolvedValue(undefined)
  Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: mock.diagnostic } })
  resetVoiceCaptureCoordinatorForTests()
})
afterEach(() => { cleanup(); vi.useRealTimers(); resetVoiceCaptureCoordinatorForTests(); clearVoiceCaptureContext(); vi.unstubAllGlobals() })
const advance = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms) }) }
const status = (phase: 'error' | 'listening') => ({ runtime: 'qwen_omni_realtime' as const, phase, speechActive: false, pendingUtterances: 0, recoverable: true, detail: phase === 'error' ? '连接已关闭' : undefined })

it.each(['input_loss', 'connection', 'standby', 'busy', 'healthy_while_busy', 'privacy', 'throwing'] as const)('requests re-speaking only after an owned idle recovery: %s', async scenario => {
  mock.register.mockResolvedValue({ lease_id: 'cue-lease' })
  const cue = vi.fn(() => { if (scenario === 'throwing') throw Error('cue consumer failed') })
  const props = { active: true, sessionId: 'trial', childId: 'synthetic', childName: '测试',
    onTurn: vi.fn(), onStatus: vi.fn(), onRepeatRequired: cue,
    interactionBusy: ['busy', 'healthy_while_busy'].includes(scenario), ...(scenario === 'standby' ? { wakeWord: '小知' } : {}) }
  const view = render(<QwenRealtimeVoiceInput {...props} />)
  await advance(1); expect(cue).not.toHaveBeenCalled()
  const retired = mock.transports[0]
  await act(async () => retired.callbacks.onStatus({ ...status('error'), detail: scenario === 'connection'
    ? '连接已关闭' : '音频活动后30秒仍未取得完整转写。恢复后请重说。' }))
  expect(cue).not.toHaveBeenCalled()
  if (scenario === 'privacy') await act(async () => window.dispatchEvent(new CustomEvent('hsc-privacy-pause')))
  await advance(1001)
  if (['busy', 'healthy_while_busy'].includes(scenario)) {
    expect(cue).not.toHaveBeenCalled()
    if (scenario === 'healthy_while_busy') await act(async () => mock.transports[1].callbacks.onInputCompleted?.('已经识别的新输入', {
      localInputId: 'new-healthy-input', sessionId: 'trial', source: 'accepted_onset', capturedAt: Date.now(),
      carryoverConfirmationId: null, reference: mock.transports[1].callbacks.captureInputContext!().reference }))
    view.rerender(<QwenRealtimeVoiceInput {...props} interactionBusy={false} />)
    await advance(1001)
  }
  const expected = ['connection', 'standby', 'privacy', 'healthy_while_busy'].includes(scenario) ? 0 : 1
  expect(cue).toHaveBeenCalledTimes(expected)
  await act(async () => retired.callbacks.onStatus(status('listening')))
  if (mock.transports[1]) await act(async () => mock.transports[1].callbacks.onStatus(status('listening')))
  await advance(10_000)
  expect(cue).toHaveBeenCalledTimes(expected)
  expect(mock.transports).toHaveLength(scenario === 'privacy' ? 1 : 2)
  expect(props.onTurn).not.toHaveBeenCalled()
})

it.each(['stored', 'failed', 'timeout', 'unmounted', 'privacy'] as const)('keeps terminal originals until an owned durable handoff is confirmed: %s', async result => {
  mock.register.mockResolvedValue({ lease_id: 'terminal-handoff' })
  let settle!: (stored: boolean) => void
  const handoff = vi.fn(() => new Promise<boolean>(resolve => { settle = resolve }))
  const onStatus = vi.fn(), onTurn = vi.fn(), permanent = vi.fn()
  const view = render(<QwenRealtimeVoiceInput active sessionId="trial" childId="synthetic" childName="测试"
    initialConversationActive onTurn={onTurn} onStatus={onStatus} onPermanentFailure={permanent}
    onPendingInputHandoff={handoff} />)
  await advance(1)
  const original: QwenRealtimeQueuedInput = { utterance: '原话必须先保存', capture: {
    localInputId: 'terminal-input-1', sessionId: 'trial', source: 'accepted_onset', capturedAt: Date.now(),
    reference: { child_id: 'synthetic', question_reference: null }, carryoverConfirmationId: null,
  } }
  ;(mock.transports[0].pending as unknown as QwenRealtimeQueuedInput[]).push(original)
  for (const [index, delay] of [1000, 3000, 8000].entries()) {
    await act(async () => mock.transports[index].callbacks.onStatus(status('error')))
    await advance(delay + 1)
  }
  await act(async () => mock.transports[3].callbacks.onStatus(status('error')))
  expect(handoff).toHaveBeenCalledExactlyOnceWith([original], expect.any(AbortSignal), false)
  expect(onStatus.mock.calls.at(-1)![0]).toMatchObject({ phase: 'error', recoverable: false, pendingUtterances: 1 })
  expect(onTurn).not.toHaveBeenCalled()
  if (result === 'unmounted') view.unmount()
  if (result === 'privacy') await act(async () => window.dispatchEvent(new Event('hsc-privacy-pause')))
  if (result === 'timeout') await advance(20_001)
  await act(async () => settle(result !== 'failed'))
  expect(onStatus.mock.calls.at(-1)![0].pendingUtterances).toBe(result === 'stored' ? 0 : 1)
  if (result === 'stored') {
    // Successful durable handoff permits a new background transport, but it
    // must not replay any input whose ownership has already been transferred.
    await advance(29_999)
    expect(mock.transports).toHaveLength(4)
    await advance(2)
    expect(mock.transports).toHaveLength(5)
    expect(mock.transports[4].resumed).toEqual([])
    expect(onTurn).not.toHaveBeenCalled()
  } else {
    await advance(300_000)
    expect(mock.transports).toHaveLength(4)
  }
  expect(permanent).toHaveBeenCalledTimes(result === 'stored' ? 2 : 1)
  if (result === 'stored') expect(permanent).toHaveBeenLastCalledWith(expect.stringContaining('已保存'), 'input_saved')
})

it('exhausts speech failures after successful handshakes, retaining pending input and never reviving through rotation', async () => {
  mock.register.mockResolvedValue({ lease_id: 'bounded-lease' })
  const permanent = vi.fn(), onTurn = vi.fn(), onStatus = vi.fn(value => {
    if (value.recoverable === false) throw Error('terminal UI notification failed')
  })
  render(<QwenRealtimeVoiceInput active sessionId="trial" childId="synthetic" childName="测试"
    initialConversationActive onTurn={onTurn} onStatus={onStatus} onPermanentFailure={permanent} />)
  await advance(1)
  mock.transports[0].pending.push('原话仍待接续')
  for (const [index, delay] of [1000, 3000, 8000].entries()) {
    await act(async () => mock.transports[index].callbacks.onStatus(status('error')))
    await advance(delay - 1)
    expect(mock.transports).toHaveLength(index + 1)
    await advance(2)
    expect(mock.transports).toHaveLength(index + 2)
    expect(mock.transports[index + 1].resumed).toEqual([['原话仍待接续']])
  }
  await act(async () => expect(() => mock.transports[3].callbacks.onStatus(status('error')))
    .toThrow('terminal UI notification failed'))
  expect(permanent).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('还有1句已识别的话尚未交给运行时'))
  expect(onStatus).toHaveBeenCalledWith(expect.objectContaining({ phase: 'error', recoverable: false, pendingUtterances: 1 }))
  expect(mock.transports[3].close).toHaveBeenCalledWith('retry_exhausted')
  expect(mock.release).toHaveBeenCalledWith('bounded-lease', 'qwen_realtime_retry_exhausted')
  const fallbackOwner = 'fallback-after-exhaustion'
  expect(claimVoiceCapture(fallbackOwner)).toBe(true)
  releaseVoiceCapture(fallbackOwner)
  await act(async () => mock.transports[3].callbacks.onStatus(status('error')))
  await advance(300_000)
  expect(mock.transports).toHaveLength(4)
  expect(permanent).toHaveBeenCalledTimes(1)
  expect(onTurn).not.toHaveBeenCalled()
})

it('restores the reconnect budget only after a newly accepted source-bound transcript, not an unbound completion', async () => {
  mock.register.mockResolvedValue({ lease_id: 'healthy-lease' })
  const accepted = vi.fn(), permanent = vi.fn()
  render(<QwenRealtimeVoiceInput active sessionId="trial" childId="synthetic" childName="测试"
    initialConversationActive onTurn={vi.fn()} onStatus={vi.fn()} onInputCompleted={accepted} onPermanentFailure={permanent} />)
  await advance(1)
  await act(async () => mock.transports[0].callbacks.onStatus(status('error')))
  await advance(1001)
  const context = mock.transports[1].callbacks.captureInputContext!()
  await act(async () => mock.transports[1].callbacks.onInputCompleted?.('来源未绑定', {
    ...context, source: 'unbound', localInputId: 'unbound-input', capturedAt: Date.now(),
  }))
  await act(async () => mock.transports[1].callbacks.onInputCompleted?.('不是当前孩子的来源', {
    ...context, reference: { child_id: 'another-child' }, source: 'accepted_onset', localInputId: 'foreign-input', capturedAt: Date.now(),
  }))
  await act(async () => mock.transports[1].callbacks.onStatus(status('error')))
  await advance(1001)
  expect(mock.transports).toHaveLength(2)
  await advance(2000)
  expect(mock.transports).toHaveLength(3)
  const validContext = mock.transports[2].callbacks.captureInputContext!()
  await act(async () => mock.transports[2].callbacks.onInputCompleted?.('重新说完整的一句', {
    ...validContext, source: 'accepted_onset', localInputId: 'fresh-input', capturedAt: Date.now(),
  }))
  await act(async () => mock.transports[2].callbacks.onStatus(status('error')))
  await advance(1001)
  expect(mock.transports).toHaveLength(4)
  expect(permanent).not.toHaveBeenCalled()
})

function conversation(index=0) {
  const { options, callbacks } = mock.transports[index]
  const catalog = { version: 1 as const, protocol: 'qwen_runtime_capability_v1' as const, capabilities: [{
    name: 'workspace.navigate', tool_name: 'workspace_navigate', description: 'Navigate.',
    required_arguments: [], arguments_schema: { type: 'object', properties: {} },
  }] }
  const ledger = new QwenNativeConversation('provider', { ...options.nativeRuntime!, catalog },
    () => options.nativeAudioAllowed?.() === true, 'host-' + index)
  function capture(id: string) {
    return { ...callbacks.captureInputContext!(), localInputId: id, capturedAt: Date.now(), source: 'accepted_onset' as const }
  }
  async function admit(text: string, input = capture('input')) {
    const item = input.localInputId
    if (!ledger.startInput(item, input)) return false
    const receipt = await ledger.completeInput(item, text)
    if (!receipt) return false
    callbacks.onInputCompleted?.(text, input)
    return true
  }
  return { ledger, capture, admit, callbacks, activation: options.nativeActivation! }
}

async function standby(text: string) {
  const { activation } = conversation()
  const source = { inputKind: 'realtime' as const, sessionId: 'trial', childId: 'synthetic',
    localTrack: { readyState: 'live', enabled: true } as MediaStreamTrack,
    cloudTrack: { readyState: 'live', enabled: false } as MediaStreamTrack }
  let now=1000
  const tap = new LocalStandbyWakeControl({
    capture: () => source, word: activation.word, eligible: () => !activation.isActive(), now: () => now,
    recognize: async (_wav, _signal, key) => ({client_action_id:key, transcript:text, duration_ms:2400,
      status:'completed', model_version:'synthetic', cloud_used:false, persisted:false}),
    onWake: () => activation.onWake(), onWakeAudio: () => activation.onWake(false)
  })
  await act(async () => {
    for(let n=0;n<38;n++) { tap.processFrame(new Float32Array(1024).fill(.04),16000); now+=64 }
  })
  tap.dispose()
}

async function mountedNative(standbyMode=false) {
  mock.register.mockResolvedValue({ lease_id: 'native-source-lease' })
  const onTurn = vi.fn(), onInputCompleted=vi.fn(), onWake=vi.fn()
  render(<QwenRealtimeVoiceInput active sessionId="trial" childId="synthetic" childName="测试"
    initialConversationActive={!standbyMode} wakeWord={standbyMode?'小知':undefined}
    onTurn={onTurn} onStatus={vi.fn()} onInputCompleted={onInputCompleted} onWake={onWake} />)
  await advance(1)
  return { ...conversation(), onTurn, onWake, onInputCompleted }
}

const requests = (op: NativeRealtimeForward['operation']) =>
  mock.forward.mock.calls.map(([request]) => request).filter(r => r.operation===op).map(r=>r.body)

it('passes the captured local source to Runtime instead of reading a later page', async () => {
  const f=await mountedNative()
  setVoiceQuestionCapture('trial', 'synthetic', { kind: 'diagnostic', binding: { prompt_id: 'original', item_version: 'v1' } })
  const input=f.capture('same-input')
  setVoiceQuestionCapture('trial', 'synthetic', { kind: 'diagnostic', binding: { prompt_id: 'new-page', item_version: 'v1' } })
  expect(await f.admit('这道题选B', input)).toBe(true)
  expect(requests('input')).toEqual([expect.objectContaining({ transcript:'这道题选B',capture_reference:input.reference })])
  expect(input.reference.question_reference?.binding).toMatchObject({ prompt_id: 'original' })
  expect(f.onTurn).not.toHaveBeenCalled()
})

it('records interrupted native delivery once without acknowledging teaching or replaying the original turn', async () => {
  const f=await mountedNative()
  expect(await f.admit('原问题')).toBe(true)
  expect(f.ledger.bindResponse('response', 'input')).toBe(true)
  expect(f.ledger.replaceDialogue('response', '保留原结果')).toBe(true)
  expect(await f.ledger.finishDialogue('response', 'interrupted')).toBe(true)
  expect(await f.ledger.finishDialogue('response', 'interrupted')).toBe(false)
  expect(await f.ledger.finishDialogue('response', 'completed')).toBe(false)
  await advance(1000)
  expect(requests('dialogue')).toEqual([expect.objectContaining({text:'保留原结果',status:'unverified',terminal:'interrupted'})])
  expect(await f.admit('新的问题', f.capture('next'))).toBe(true)
  expect(requests('input').map(body=>body?.transcript)).toEqual(['原问题', '新的问题'])
  expect(requests('proposal')).toEqual([])
  expect(f.onTurn).not.toHaveBeenCalled()
})

it('does not promote a retired native reply into complete or unconfirmed delivery after replacement', async () => {
  const f=await mountedNative()
  await f.admit('原问题')
  expect(f.ledger.bindResponse('response','input')).toBe(true)
  expect(f.ledger.replaceDialogue('response','原结果')).toBe(true)
  await act(async () => f.callbacks.onStatus(status('error')))
  await advance(1001)
  expect(mock.transports).toHaveLength(2)
  expect(f.ledger.ownsResponse('response')).toBe(false)
  expect(await f.ledger.finishDialogue('response','failed')).toBe(false)
  expect(await f.ledger.finishDialogue('response','completed')).toBe(false)
  expect(requests('dialogue')).toEqual([])
  expect(f.onTurn).not.toHaveBeenCalled()
})

it('uses the wake word for activation without deleting the child original ASR text', async () => {
  const f=await mountedNative(true)
  expect(f.activation.isActive()).toBe(false)
  await standby('小知，原题我选B。')
  expect(f.activation.isActive()).toBe(true)
  await f.admit('小知，原题我选B。',f.capture('wake-input'))
  expect(requests('input')).toEqual([expect.objectContaining({transcript:'小知，原题我选B。'})])
  expect(f.onTurn).not.toHaveBeenCalled()
})

it('admits the original before a supplier tool, without a second dispatch on duplicate completion', async () => {
  const f=await mountedNative()
  const original='小知，第一句还有第二句。'
  expect(f.callbacks.onCommittedTurn).toBeUndefined()
  await f.admit(original)
  await f.ledger.completeInput('input',original)
  expect(requests('input')).toEqual([expect.objectContaining({transcript:original})])
  expect(requests('proposal')).toEqual([])
  expect(mock.transports[0].resumed).toEqual([])
  expect(f.onTurn).not.toHaveBeenCalled()
})

it('local standby ignores ambient input and a bare wake only activates the next request', async () => {
  const f=await mountedNative(true)
  await standby('电视里正在说话')
  expect(f.activation.isActive()).toBe(false)
  await standby('小知')
  expect(f.activation.isActive()).toBe(true)
  expect(mock.forward).not.toHaveBeenCalled()
  await f.admit('第二句和第一句都保留。')
  expect(requests('input')).toEqual([expect.objectContaining({transcript:'第二句和第一句都保留。'})])
  expect(f.onTurn).not.toHaveBeenCalled()
})

it('a retired connection cannot activate or admit an input after replacement', async () => {
  const f=await mountedNative(true)
  await act(async () => f.callbacks.onStatus(status('error')))
  await advance(1001)
  expect(mock.transports).toHaveLength(2)
  const active=conversation(1)
  f.activation.onWake()
  f.activation.onExplicit?.()
  expect(active.activation.isActive()).toBe(false)
  expect(await f.admit('旧连接迟到原话')).toBe(false)
  active.activation.onWake()
  expect(await active.admit('新连接原话')).toBe(true)
  expect(requests('input')).toEqual([expect.objectContaining({transcript:'新连接原话'})])
  expect(f.onTurn).not.toHaveBeenCalled()
})

it('saves final native ASR once before tool selection, never promoting standby or wake-only input', async () => {
  const f=await mountedNative(true)
  await standby('这是待机闲话')
  await standby('小知')
  expect(mock.forward).not.toHaveBeenCalled()
  expect(f.onWake).toHaveBeenCalledOnce()
  const input=f.capture('next-input')
  await f.admit('原题我选B。',input)
  expect(requests('input')).toEqual([expect.objectContaining({transcript:'原题我选B。',capture_reference:input.reference})])
  expect(requests('proposal')).toEqual([])
  expect(f.onInputCompleted).not.toHaveBeenCalled()
  expect(f.onTurn).not.toHaveBeenCalled()
  expect(f.onWake).toHaveBeenCalledOnce()
})

it.each(['late_success', 'late_failure'])('preserves the new connection after old microphone registration %s', async mode => {
  let resolve: ((lease: { lease_id: string }) => void) | undefined, reject: ((error: Error) => void) | undefined
  mock.register.mockImplementationOnce(() => new Promise((yes, no) => { resolve = yes; reject = no }))
    .mockResolvedValueOnce({ lease_id: 'new-lease' })
  const onStatus = vi.fn(), onTurn = vi.fn(), onTranscript = vi.fn(), failure = vi.fn()
  const mounted = render(<QwenRealtimeVoiceInput active sessionId="trial" childId="synthetic" childName="测试"
    initialConversationActive onTurn={onTurn} onStatus={onStatus} onUserTranscript={onTranscript} onPermanentFailure={failure} />)
  await advance(1)
  await act(async () => mock.transports[0].callbacks.onStatus(status('error')))
  await advance(1001)
  expect(mock.transports).toHaveLength(2)
  await act(async () => {
    if (mode === 'late_success') resolve?.({ lease_id: 'old-lease' })
    else reject?.(new Error('old registration failed'))
    await Promise.resolve(); await Promise.resolve()
  })
  expect(mock.transports[1].close).not.toHaveBeenCalled()
  if (mode === 'late_success') expect(mock.release).toHaveBeenCalledWith('old-lease', expect.any(String))
  const previousStatusCount = onStatus.mock.calls.length
  await act(async () => {
    mock.transports[0].callbacks.onStatus(status('error'))
    mock.transports[0].callbacks.onUserTranscript?.('旧连接迟到的内容')
    await mock.transports[0].callbacks.onToolCall?.('旧连接迟到的动作')
  })
  expect(onStatus).toHaveBeenCalledTimes(previousStatusCount)
  expect(onTurn).not.toHaveBeenCalled(); expect(onTranscript).not.toHaveBeenCalled()
  await advance(30_000)
  expect(mock.renew).toHaveBeenCalledWith('new-lease')
  expect(mock.renew).not.toHaveBeenCalledWith('old-lease')
  expect(mock.transports).toHaveLength(2); expect(failure).not.toHaveBeenCalled()
  mounted.unmount()
  expect(mock.release).toHaveBeenCalledWith('new-lease', 'qwen_realtime_unmounted')
})

it('ignores a rejected renewal from the released connection instead of retrying the new one', async () => {
  let reject: ((error: Error) => void) | undefined
  mock.register.mockResolvedValueOnce({ lease_id: 'old-lease' }).mockResolvedValueOnce({ lease_id: 'new-lease' })
  mock.renew.mockImplementationOnce(() => new Promise((_resolve, no) => { reject = no })).mockResolvedValue({})
  render(<QwenRealtimeVoiceInput active sessionId="trial" childId="synthetic" childName="测试"
    onTurn={vi.fn()} onStatus={vi.fn()} />)
  await advance(30_001)
  expect(mock.renew).toHaveBeenCalledWith('old-lease')
  await act(async () => mock.transports[0].callbacks.onStatus(status('error')))
  await advance(1001)
  expect(mock.transports).toHaveLength(2)
  const beforeLateRenewal = retryEvents()
  await act(async () => { reject?.(new Error('old renewal failed')); await Promise.resolve() })
  expect(retryEvents()).toEqual(beforeLateRenewal)
  expect(retryEvents().map(value => value.details.trigger)).toEqual(['status_error'])
  expect(mock.transports[1].close).not.toHaveBeenCalled()
  await advance(30_000)
  expect(mock.transports).toHaveLength(2)
  expect(mock.renew).toHaveBeenCalledWith('new-lease')
})

it('returns waiting input to its owner before closing a failed reconnect', async () => {
  mock.register.mockResolvedValue({ lease_id: 'reconnect-failure' })
  render(<QwenRealtimeVoiceInput active sessionId="trial" childId="synthetic" childName="测试"
    initialConversationActive onTurn={vi.fn()} onStatus={vi.fn()} />)
  await advance(1)
  mock.transports[0].pending.push('没处理的第二句话')
  mock.connect.mockRejectedValueOnce(new Error('transport failed before accepting input'))
  await act(async () => mock.transports[0].callbacks.onStatus(status('error')))
  await advance(4_001)
  expect(mock.transports[1].close).toHaveBeenCalledWith('connect_failed')
  expect(mock.transports[2].resumed).toEqual([['没处理的第二句话']])
})

it('retains complete waiting input through two failures without replaying an already-dispatched turn', async () => {
  mock.register.mockResolvedValue({ lease_id: 'current-lease' })
  const onTurn = vi.fn().mockResolvedValue({ responseText: '', speak: false }), onStatus = vi.fn()
  render(<QwenRealtimeVoiceInput active sessionId="trial" childId="synthetic" childName="测试"
    initialConversationActive onTurn={onTurn} onStatus={onStatus} />)
  await advance(1)
  mock.transports[0].pending.push('第二句', '第三句')
  await act(async () => mock.transports[0].callbacks.onStatus(status('error')))
  expect(onStatus.mock.calls.at(-1)![0].pendingUtterances).toBe(2)
  await advance(1001)
  expect(mock.transports[1].resumed).toEqual([['第二句', '第三句']])
  await act(async () => mock.transports[1].callbacks.onStatus(status('error')))
  await advance(3001)
  expect(mock.transports[2].resumed).toEqual([['第二句', '第三句']])
  const restored = mock.transports[2].pending.shift()!
  expect(await conversation(2).admit(restored)).toBe(true)
  expect(requests('input')).toEqual([expect.objectContaining({transcript:'第二句'})])
  expect(onTurn).not.toHaveBeenCalled()
  await act(async () => mock.transports[2].callbacks.onStatus(status('error')))
  await advance(8001)
  expect(mock.transports[3].resumed).toEqual([['第三句']])
})

it('arms bounded reconnection and transfers waiting input even when error and recovery UI notifications throw', async () => {
  mock.register.mockResolvedValue({ lease_id: 'notification-lease' })
  const onStatus = vi.fn(value => {
    if (value.phase === 'error' || value.phase === 'recovering') throw Error('synthetic UI notification failed')
  })
  const onTurn = vi.fn()
  render(<QwenRealtimeVoiceInput active sessionId="trial" childId="synthetic" childName="测试"
    initialConversationActive onTurn={onTurn} onStatus={onStatus} />)
  await advance(1)
  mock.transports[0].pending.push('原话必须接续')
  // The transport failure boundary owns the exception. UI notification is
  // not allowed to prevent the independent internal recovery transaction.
  await act(async () => { expect(() => mock.transports[0].callbacks.onStatus(status('error'))).toThrow('notification failed') })
  await advance(1001)
  expect(mock.transports).toHaveLength(2)
  expect(mock.transports[0].close).toHaveBeenCalledWith('retry_scheduled')
  expect(mock.transports[1].resumed).toEqual([['原话必须接续']])
  expect(onTurn).not.toHaveBeenCalled()
})

it.each(['privacy', 'child', 'session'])('never replays pending input after %s scope cancellation', async mode => {
  mock.register.mockResolvedValue({ lease_id: 'scope-lease' })
  const onTurn = vi.fn(), props = { active: true, sessionId: 'trial', childId: 'synthetic', childName: '测试', onTurn, onStatus: vi.fn() }
  const mounted = render(<QwenRealtimeVoiceInput {...props} />)
  await advance(1)
  mock.transports[0].pending.push('不能跨作用域恢复')
  await act(async () => mock.transports[0].callbacks.onStatus(status('error')))
  await act(async () => {
    if (mode === 'privacy') window.dispatchEvent(new Event('hsc-privacy-pause'))
    else mounted.rerender(<QwenRealtimeVoiceInput {...props} {...(mode === 'child' ? { childId: 'another' } : { sessionId: 'another' })} />)
  })
  await advance(8001)
  expect(onTurn).not.toHaveBeenCalled()
  if (mode === 'privacy') expect(mock.transports).toHaveLength(1)
  else expect(mock.transports[1].resumed).toEqual([])
})


const retryEvents = () => mock.diagnostic.mock.calls.map(([value]) => value).filter(value => value.event === 'voice.realtime.retry_scheduled')
const mountRetryObserver = () => render(<QwenRealtimeVoiceInput active sessionId="private-session-not-for-diagnostics" childId="private-child-not-for-diagnostics" childName="测试" onTurn={vi.fn()} onStatus={vi.fn()} />)
it('records one finite retry event on the real current lease-renewal rejection path', async () => {
  mock.register.mockResolvedValue({ lease_id: 'private-lease-not-for-diagnostics' })
  mock.renew.mockRejectedValueOnce(new Error('private renewal error not for diagnostics'))
  mountRetryObserver(); await advance(30_001)
  expect(mock.renew).toHaveBeenCalledWith('private-lease-not-for-diagnostics')
  expect(mock.transports[0].close).toHaveBeenCalledWith('retry_scheduled')
  expect(retryEvents()).toEqual([{ event: 'voice.realtime.retry_scheduled', level: 'warn', details: {
    trigger: 'lease_renewal', reason_code: 'QWEN_REALTIME_MICROPHONE', attempt: 1,
    retry_delay_ms: 1000, connection_generation: 1,
  } }])
  await advance(1000); expect(mock.transports).toHaveLength(2)
})


it.each(['status_error', 'connect_failed'] as const)('projects exact finite retry metadata for %s without error message or identifiers', async trigger => {
  mock.register.mockResolvedValue({ lease_id: 'private-lease-not-for-diagnostics' })
  const message = 'connection private-error-ID https://private.example child spoken words'
  if (trigger === 'connect_failed') mock.connect.mockRejectedValueOnce(new Error(message))
  mountRetryObserver(); await advance(1)
  if (trigger === 'status_error') await act(async () => mock.transports[0].callbacks.onStatus({ ...status('error'), detail: message }))
  expect(retryEvents()).toEqual([{ event: 'voice.realtime.retry_scheduled', level: 'warn', details: {
    trigger, reason_code: 'QWEN_REALTIME_CONNECTION_FAILED', attempt: 1, retry_delay_ms: 1000, connection_generation: 1,
  } }])
  expect(JSON.stringify(retryEvents())).not.toMatch(/private|spoken|https|error-ID/)
  await advance(1000); expect(mock.transports).toHaveLength(2)
})

it('does not duplicate scheduled events for repeated errors from the retired connection', async () => {
  mock.register.mockResolvedValue({ lease_id: 'duplicate-error-lease' })
  mountRetryObserver(); await advance(1)
  const retired = mock.transports[0]
  await act(async () => { retired.callbacks.onStatus(status('error')); retired.callbacks.onStatus(status('error')); retired.callbacks.onStatus(status('error')) })
  expect(retryEvents()).toHaveLength(1)
  expect(retired.close).toHaveBeenCalledTimes(1)
  await advance(1000); expect(mock.transports).toHaveLength(2)
})

it.each(['sync_throw', 'async_rejection'] as const)('diagnostic %s cannot prevent bounded reconnect or UI recovery', async mode => {
  mock.register.mockResolvedValue({ lease_id: 'diagnostic-failure-lease' })
  mock.diagnostic.mockImplementation(value => {
    if (value.event !== 'voice.realtime.retry_scheduled') return Promise.resolve()
    if (mode === 'sync_throw') throw Error('synthetic diagnostic failure')
    return Promise.reject(Error('synthetic diagnostic failure'))
  })
  const onStatus = vi.fn()
  render(<QwenRealtimeVoiceInput active sessionId="trial" childId="synthetic" childName="测试" onTurn={vi.fn()} onStatus={onStatus} />)
  await advance(1)
  for (const [index, delay] of [1000, 3000, 8000].entries()) {
    await act(async () => mock.transports[index].callbacks.onStatus(status('error')))
    expect(onStatus.mock.calls.at(-1)![0].phase).toBe('recovering')
    await advance(delay - 1); expect(mock.transports).toHaveLength(index + 1)
    await advance(1); expect(mock.transports).toHaveLength(index + 2)
  }
  expect(retryEvents()).toHaveLength(3)
  await act(async () => mock.transports[3].callbacks.onStatus(status('error')))
  expect(retryEvents()).toHaveLength(3)
  expect(mock.transports[3].close).toHaveBeenCalledWith('retry_exhausted')
  await advance(20_000); expect(mock.transports).toHaveLength(4)
})

it('reports only three actual retry timers with original 1s/3s/8s delays, attempts and failed connection generations', async () => {
  mock.register.mockResolvedValue({ lease_id: 'bounded-retry-lease' })
  mountRetryObserver(); await advance(1)
  for (const [index, delay] of [1000, 3000, 8000].entries()) {
    await act(async () => mock.transports[index].callbacks.onStatus(status('error')))
    expect(retryEvents()).toHaveLength(index + 1)
    expect(retryEvents()[index].details).toEqual({ trigger: 'status_error', reason_code: 'QWEN_REALTIME_CONNECTION_FAILED',
      attempt: index + 1, retry_delay_ms: delay, connection_generation: index * 2 + 1 })
    await advance(delay - 1); expect(mock.transports).toHaveLength(index + 1)
    await advance(1); expect(mock.transports).toHaveLength(index + 2)
  }
  await act(async () => mock.transports[3].callbacks.onStatus(status('error')))
  expect(retryEvents()).toHaveLength(3)
  expect(mock.transports[3].close).toHaveBeenCalledWith('retry_exhausted')
  await advance(20_000); expect(mock.transports).toHaveLength(4)
})


it.each(['privacy', 'unmount'] as const)('cancels an armed timer without another retry event after %s', async mode => {
  mock.register.mockResolvedValue({ lease_id: 'cancelled-retry-lease' })
  const view = mountRetryObserver(); await advance(1)
  await act(async () => mock.transports[0].callbacks.onStatus(status('error')))
  expect(retryEvents()).toHaveLength(1)
  await act(async () => {
    if (mode === 'privacy') window.dispatchEvent(new Event('hsc-privacy-pause'))
    else view.unmount()
    mock.transports[0].callbacks.onStatus(status('error'))
  })
  await advance(10_000)
  expect(mock.transports).toHaveLength(1)
  expect(retryEvents()).toHaveLength(1)
})

it('keeps genuine planned rotation distinct from retry scheduling', async () => {
  mock.register.mockResolvedValue({ lease_id: 'planned-refresh-lease' })
  mountRetryObserver(); await advance(QWEN_REALTIME_SESSION_REFRESH_MS)
  expect(mock.transports).toHaveLength(2)
  expect(mock.diagnostic.mock.calls.map(([value]) => value.event)).toContain('voice.realtime.session_rotated')
  expect(retryEvents()).toEqual([])
})
