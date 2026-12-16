type Owner = {sessionId: string; childId: string}
const pending = new Set<{owner: Owner; cancel: () => void}>()

// Cover the gap before an IPC reservation has produced a playback lease.
// A later connection for this child can start new replies normally.
export function watchPublicReply(owner: Owner, cancel: () => void): () => void {
  const entry = {owner, cancel}
  pending.add(entry)
  return () => { pending.delete(entry) }
}

export function interruptPublicReplies(owner: Owner): void {
  for (const entry of [...pending]) {
    if (entry.owner.sessionId !== owner.sessionId || entry.owner.childId !== owner.childId) continue
    pending.delete(entry)
    entry.cancel()
  }
}
