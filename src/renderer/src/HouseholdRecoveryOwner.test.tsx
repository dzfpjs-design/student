// @vitest-environment jsdom
import {act,cleanup,fireEvent,render,screen} from '@testing-library/react'
import {afterEach,beforeEach,expect,it,vi} from 'vitest'
import {QwenRealtimeVoiceInput} from './QwenRealtimeVoiceInput'
import {resetVoiceCaptureCoordinatorForTests} from './voiceCaptureCoordinator'
import type {QwenNativeBoundRuntime,QwenNativeRuntimeContext} from './qwenNativeProtocol'
const h=vi.hoisted(()=>({instances:[] as any[],register:vi.fn(),release:vi.fn(),renew:vi.fn(),sent:[] as any[]}))
vi.mock('./qwenRealtimeVoice',async original=>{const actual=await original<typeof import('./qwenRealtimeVoice')>();return {...actual,QwenRealtimeVoiceSession:class extends actual.QwenRealtimeVoiceSession{
 currentOptions:ConstructorParameters<typeof actual.QwenRealtimeVoiceSession>[0]
 root={readyState:'live',enabled:true,getSettings:()=>({echoCancellation:true}),stop:vi.fn()}
 constructor(options:ConstructorParameters<typeof actual.QwenRealtimeVoiceSession>[0]){super(options);this.currentOptions=options;h.instances.push(this)}
 async connect(){
  const state=this as any,options=this.currentOptions,runtime=options.nativeRuntime!
  state.localSourceTrack=this.root;state.stream={getTracks:()=>[this.root]};state.audioTrack={...this.root,enabled:false,stop:vi.fn()}
  state.nativeHostConnectionId='host-'+h.instances.length;state.nativeSocketOpen=true;state.nativeSocketReady=true;state.microphoneReleased=true;state.sessionReady=true
  state.nativeCatalog=await runtime.loadCatalog(state.nativeHostConnectionId);state.nativeContext=await runtime.loadContext(state.nativeHostConnectionId)
  state.prepareNativeSession('supplier-'+h.instances.length)
  await options.callbacks.onMicrophoneOpen?.(this.root as unknown as MediaStreamTrack)
  options.callbacks.onStatus({runtime:'qwen_omni_realtime',phase:'listening',speechActive:false,pendingUtterances:0,recoverable:true})
 }
}}})
vi.mock('./mediaDevices',()=>({mediaDeviceRegistration:vi.fn(async()=>({systemIdHash:'public-synthetic',capabilities:{}}))}))
vi.mock('./api',()=>({localApi:{registerDevice:h.register,releaseDeviceLease:h.release,renewDeviceLease:h.renew}}))
vi.mock('./companionVoice',async original=>({...await original<typeof import('./companionVoice')>(),getCompanionVoiceState:()=> 'idle',getCompanionPlaybackLocalOnly:()=>true,subscribeCompanionVoice:()=>()=>{},stopCompanionSpeech:vi.fn(),speakCompanion:vi.fn()}))
const catalog={version:1 as const,protocol:'qwen_runtime_capability_v1' as const,capabilities:[{name:'workspace.navigate',tool_name:'workspace_navigate',description:'Navigate the existing workspace.',required_arguments:[],arguments_schema:{type:'object',properties:{}}}]}
const entry={entry_receipt:{version:1 as const,origin_scope:'unassigned_household' as const,storage_generation:'public-storage',receipt_id:'public-receipt',client_action_id:'local-asr',issued_at_ms:12345,transcript_sha256:'a'.repeat(64),model_version:'local',source_kind:'household_local_transcript' as const},transcript:'小知帮我打开错题本'}
const context:QwenNativeRuntimeContext={version:1,revision:1,recent_dialogue:[],runtime_facts:{},pending_calls:[],pending_inputs:[{voice_input_id:'canonical-original',client_action_id:'original-asr-action',created_at:'2026-10-29T00:00:00Z',text:entry.transcript,source_kind:'household_local_transcript'}]}
const advance=async(ms:number)=>act(async()=>{await vi.advanceTimersByTimeAsync(ms)})
beforeEach(()=>{vi.useFakeTimers();vi.setSystemTime(100000);h.instances=[];h.sent=[];h.register.mockReset().mockResolvedValue({lease_id:'actual-component-lease'});h.release.mockReset().mockResolvedValue({});h.renew.mockReset().mockResolvedValue({});vi.stubGlobal('desktop',{closeQwenNativeSocket:vi.fn(async()=>undefined),sendQwenNativeSocket:vi.fn(async(_host:string,raw:string)=>{h.sent.push(JSON.parse(raw))}),recordRendererDiagnostic:vi.fn(async()=>undefined)});resetVoiceCaptureCoordinatorForTests()})
afterEach(()=>{cleanup();resetVoiceCaptureCoordinatorForTests();vi.useRealTimers();vi.restoreAllMocks();vi.unstubAllGlobals()})
function props(){
 const runtime:QwenNativeBoundRuntime={catalog,loadCatalog:vi.fn(async()=>catalog),loadContext:vi.fn(async()=>context),admit:vi.fn(),admitHousehold:vi.fn<NonNullable<QwenNativeBoundRuntime['admitHousehold']>>(async()=>({voice_input_id:'canonical-original',source_kind:'household_local_transcript',raw_audio_available:false,entry_state:'unprocessed'})),propose:vi.fn(),readReceipt:vi.fn(),recordDialogue:vi.fn()}
 return {active:true,audioAllowed:true,sessionId:'session',childId:'child',childName:'Synthetic',wakeWord:'小知',initialConversationActive:true,householdEntry:entry,nativeRuntime:runtime,onTurn:vi.fn(),onStatus:vi.fn(),onHouseholdEntryConsumed:vi.fn()}
}
it('actual canonical household consumption preserves current recovery authority across a real component transport replacement without a fabricated onset or manual witness',async()=>{
 const p=props();render(<QwenRealtimeVoiceInput {...p}/>);await advance(0)
 const first=h.instances[0]
 expect(first.currentOptions.nativeActivation.canRecoverPersisted()).toBe(false)
 await act(async()=>{await first.maybeStartHouseholdInput()})
 expect(p.nativeRuntime.admitHousehold).toHaveBeenCalledTimes(1)
 expect(p.onHouseholdEntryConsumed).toHaveBeenCalledTimes(1)
 expect(first.currentOptions.nativeActivation.canRecoverPersisted()).toBe(true)
 expect(h.sent.some(e=>e.type==='conversation.item.create')).toBe(false)
 await act(async()=>first.currentOptions.callbacks.onStatus({runtime:'qwen_omni_realtime',phase:'error',speechActive:false,pendingUtterances:0,recoverable:true,detail:'连接失败'}));await advance(1001)
 const next=h.instances[1];expect(next.currentOptions.householdEntry).toBeUndefined()
 await act(async()=>{await next.maybeRestorePersistedInput();await next.nativeSendTail})
 expect(h.sent.filter(e=>e.type==='conversation.item.create')).toEqual([{type:'conversation.item.create',item:{type:'message',role:'user',content:[{type:'input_text',text:entry.transcript}]}}])
 expect(p.nativeRuntime.admitHousehold).toHaveBeenCalledTimes(1);expect(p.nativeRuntime.admit).not.toHaveBeenCalled();expect(p.nativeRuntime.propose).not.toHaveBeenCalled()
})
it.each(['child','session','consent','connection'] as const)('old consumed callback cannot grant recovery after %s changes',async change=>{
 const p=props(),view=render(<QwenRealtimeVoiceInput {...p}/>);await advance(0);const old=h.instances[0]
 if(change==='child')view.rerender(<QwenRealtimeVoiceInput {...p} childId='other-child'/>);if(change==='session')view.rerender(<QwenRealtimeVoiceInput {...p} sessionId='other-session'/>);if(change==='consent')view.rerender(<QwenRealtimeVoiceInput {...p} audioAllowed={false}/>);
 if(change==='connection'){await act(async()=>old.currentOptions.callbacks.onStatus({runtime:'qwen_omni_realtime',phase:'error',speechActive:false,pendingUtterances:0,recoverable:true,detail:'连接失败'}));await advance(1001)}else await advance(0)
 await act(async()=>old.currentOptions.onHouseholdEntryConsumed(true))
 expect(p.onHouseholdEntryConsumed).not.toHaveBeenCalled();expect(h.instances.at(-1).currentOptions.nativeActivation.canRecoverPersisted()).toBe(false)
})
it('safety/processed/readonly consumption does not turn into a new recovery execution grant',async()=>{
 const p=props();render(<QwenRealtimeVoiceInput {...p}/>);await advance(0);const current=h.instances[0]
 await act(async()=>current.currentOptions.onHouseholdEntryConsumed(false))
 expect(current.currentOptions.nativeActivation.canRecoverPersisted()).toBe(false);expect(p.onHouseholdEntryConsumed).toHaveBeenCalledTimes(1)
 expect(h.sent).toEqual([]);expect(p.nativeRuntime.propose).not.toHaveBeenCalled()
})

it('restores only the witnessed household entry when an older pending write is first, at most once across connections', async () => {
  const p=props()
  const earlier = {voice_input_id:'older-input',client_action_id:'older-action',created_at:'2026-10-28T00:00:00Z',text:'写入另一份记录'}
  vi.mocked(p.nativeRuntime.loadContext).mockResolvedValue({...context,pending_inputs:[earlier,...context.pending_inputs!]})
  render(<QwenRealtimeVoiceInput {...p}/>); await advance(0)
  await act(async () => h.instances[0].maybeStartHouseholdInput())
  for (const [index,delay] of [1000,3000].entries()) {
    await act(async()=>h.instances[index].fail(Error('QWEN_NATIVE_SOCKET_POLICY_UNCONFIRMED')))
    await advance(delay+1)
    const next=h.instances[index+1]
    await act(async()=>{await next.maybeRestorePersistedInput();await next.nativeSendTail})
  }
  expect(h.sent.filter(e=>e.type==='conversation.item.create').map(e=>e.item.content[0].text)).toEqual([entry.transcript])
  expect(p.nativeRuntime.propose).not.toHaveBeenCalled()
})

const space = { key:' ', code:'Space' }
const disconnect = (session: any) => act(async () => session.receiveNativePacket({
  hostConnectionId:session.nativeHostConnectionId,closed:true,error:'QWEN_NATIVE_SOCKET_POLICY_UNCONFIRMED',
}))
it.each(['held','long dictation','released','awaiting ASR','timeout','muted','paused','stopped','switched','returned','cancelled','silence'] as const)(
  'requests one fresh reading only for the current unfinished gesture after reconnect (%s)', async scenario => {
    const cue=vi.fn()
    const p={...props(),householdEntry:undefined,initialConversationActive:false,onRepeatRequired:cue}
    const view=render(<QwenRealtimeVoiceInput {...p}/>);await advance(0)
    const first=h.instances[0]
    const screenInput=scenario==='long dictation'
    const released=!['held','long dictation','silence','cancelled'].includes(scenario)
    if(screenInput)fireEvent.click(screen.getByTestId('realtime-talk'))
    else fireEvent.keyDown(window,space)
    expect(screen.getByTestId('realtime-voice-controls')).toHaveAttribute('data-capture-state','ready')
    await act(async()=>{
      for(let i=0;i<(screenInput?160:8);i++)first.manualAudio.processFrame(
        new Float32Array(1024).fill(scenario==='silence'?0:.04),16000,'explicit')
      await first.nativeSendTail
    })
    if(released)fireEvent.keyUp(window,space)
    if(scenario==='cancelled') fireEvent.blur(window)
    await act(async()=>{await first.nativeSendTail})
    expect(h.sent.filter(e=>e.type==='input_audio_buffer.commit')).toHaveLength(released?1:0)
    if(released && scenario!=='released')await act(async()=>{
      first.receive(JSON.stringify({type:'input_audio_buffer.committed',item_id:'reading'}))
    })
    if(scenario==='returned'){
      view.rerender(<QwenRealtimeVoiceInput {...p} visibleLearningSource={false}/>)
      view.rerender(<QwenRealtimeVoiceInput {...p}/>)
    }
    const sentBeforeFailure=h.sent.length
    if(scenario==='timeout')await advance(30001)
    else await disconnect(first)
    if(scenario==='paused')await act(async()=>window.dispatchEvent(new CustomEvent('hsc-privacy-pause')))
    if(scenario==='stopped')await act(async()=>window.dispatchEvent(new Event('hsc-stop-realtime-speech')))
    if(scenario==='muted')view.rerender(<QwenRealtimeVoiceInput {...p} audioAllowed={false}/>)
    if(scenario==='switched')view.rerender(<QwenRealtimeVoiceInput {...p} visibleLearningSource={false}/>)
    const shouldCue=['held','long dictation','released','awaiting ASR','timeout'].includes(scenario)
    if(shouldCue)expect(p.onStatus).toHaveBeenLastCalledWith(expect.objectContaining({
      phase:'recovering',detail:expect.stringContaining('可能没收全')}))
    expect(cue).not.toHaveBeenCalled()
    await advance(1001)
    if(!screenInput && !released)fireEvent.keyUp(window,space)
    await advance(3000)
    if(shouldCue)expect(cue).toHaveBeenCalledExactlyOnceWith({sessionId:'session',childId:'child',incompleteQuestion:true})
    else expect(cue).not.toHaveBeenCalled()
    expect(h.sent.slice(sentBeforeFailure).filter(e=>['input_audio_buffer.append','input_audio_buffer.commit',
      'conversation.item.create','response.create'].includes(e.type))).toHaveLength(0)
    expect(p.nativeRuntime.admit).not.toHaveBeenCalled()
    expect(p.nativeRuntime.propose).not.toHaveBeenCalled()
    expect(p.onTurn).not.toHaveBeenCalled()
  })
it.each(['unanswered','scheduled','screen','workspace','tutor','empty reply','topic changed','privacy'] as const)(
  'keeps a saved PTT question isolated through a socket interruption at 3.3 seconds (%s)', async scenario => {
    const cue=vi.fn()
    const p={...props(), householdEntry:undefined, visibleLearningSource:false, onRepeatRequired:cue,
      onWorkspaceInput:vi.fn(()=>scenario==='workspace'), onAssistantTranscript:vi.fn(), onCurriculumTutor:vi.fn(()=>true)}
    const transcript='这道题为什么要用除法？'
    vi.mocked(p.nativeRuntime.admit).mockResolvedValue({voice_input_id:'current-input',...(scenario==='tutor'?{
      curriculum_tutor:{version:1 as const,subject:'数学',action_id:'curriculum-tutor-'+'a'.repeat(64)},
    }:{})})
    const question={voice_input_id:'current-input',client_action_id:'current-action',created_at:new Date().toISOString(),text:transcript}
    vi.mocked(p.nativeRuntime.loadContext).mockResolvedValue({...context,pending_inputs:[...context.pending_inputs!,question]})
    const view=render(<QwenRealtimeVoiceInput {...p}/>);await advance(0)
    const first=h.instances[0]
    first.nativeDownlink={begin:vi.fn(),append:vi.fn(()=>true),cancel:vi.fn(),dispose:vi.fn()}
    const receive=(event:unknown)=>first.receive(JSON.stringify(event))
    fireEvent.keyDown(window,space)
    await act(async()=>{
      for(let i=0;i<8;i++) first.manualAudio.processFrame(new Float32Array(1024).fill(.04),16000,'explicit')
      fireEvent.keyUp(window,space)
      await first.nativeSendTail
      receive({type:'input_audio_buffer.committed',item_id:'input'})
      receive({type:'conversation.item.input_audio_transcription.completed',item_id:'input',transcript})
    })
    await advance(0)
    expect(p.nativeRuntime.admit).toHaveBeenCalledOnce()
    expect(p.onWorkspaceInput).toHaveBeenCalledOnce()
    expect(p.onCurriculumTutor).toHaveBeenCalledTimes(scenario==='tutor'?1:0)
    if (scenario==='scheduled'||scenario==='screen'||scenario==='empty reply') await act(async()=>{
      receive({type:'response.created',response:{id:'answer'}})
      if(scenario==='empty reply')receive({type:'response.done',response:{id:'answer',status:'completed'}})
      else if(scenario==='screen')receive({type:'response.text.delta',response_id:'answer',delta:'已经开始回答'})
      else for(let i=0;i<13;i++)receive({type:'response.audio.delta',response_id:'answer',delta:'AAAAAAAA'})
    })
    if(scenario==='scheduled')expect(first.nativeDownlink.append).toHaveBeenCalledTimes(13)
    if(scenario==='screen')expect(p.onAssistantTranscript).toHaveBeenCalledWith('已经开始回答')
    await advance(3300)
    await disconnect(first)
    if(scenario==='privacy')await act(async()=>window.dispatchEvent(new CustomEvent('hsc-privacy-pause')))
    if(scenario==='topic changed')view.rerender(<QwenRealtimeVoiceInput {...p} visibleLearningSource/>)
    if(scenario==='unanswered')expect(p.onStatus).toHaveBeenLastCalledWith(expect.objectContaining({
      phase:'recovering',detail:expect.stringContaining('刚才的话已保存')}))
    expect(cue).toHaveBeenCalledTimes(scenario==='empty reply'?1:0)
    await advance(1001)
    if (scenario!=='privacy') {
      const next=h.instances[1]
      await act(async()=>{await next.maybeRestorePersistedInput();await next.nativeSendTail})
      expect(next.currentOptions.nativeActivation.canRecoverPersisted()).toBe(false)
    }
    await advance(3000)
    if(scenario==='unanswered'||scenario==='empty reply')expect(cue).toHaveBeenCalledExactlyOnceWith({sessionId:'session',childId:'child',savedNoReply:true})
    else expect(cue).not.toHaveBeenCalled()
    expect(h.sent.some(e=>e.type==='conversation.item.create')).toBe(false)
    expect(p.nativeRuntime.admit).toHaveBeenCalledOnce()
    expect(p.nativeRuntime.propose).not.toHaveBeenCalled()
    expect(p.onTurn).not.toHaveBeenCalled()
  })
