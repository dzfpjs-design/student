import {useLayoutEffect,useRef,useState} from 'react'

function message(error:unknown) { return error instanceof Error ? error.message : '结果尚未确认，请重试。' }

export function useCourseOperation() {
  const controller = useRef<AbortController|null>(null)
  const keys = useRef(new Map<string,string>())
  const [pending,setPending] = useState('')
  const [error,setError] = useState('')
  useLayoutEffect(()=>()=>{controller.current?.abort(); controller.current=null},[])
  async function run(label:string, key:string, task:(signal:AbortSignal, actionId:string)=>Promise<void>) {
    if (controller.current) return
    const current = new AbortController()
    controller.current=current
    const id=keys.current.get(key) ?? crypto.randomUUID()
    keys.current.set(key,id)
    setPending(label); setError('')
    try {
      await task(current.signal,id)
      if (!current.signal.aborted) keys.current.delete(key)
    } catch (cause) {
      if (!current.signal.aborted) setError(message(cause))
    } finally {
      if (controller.current===current) { controller.current=null; setPending('') }
    }
  }
  return {run,pending,error}
}
