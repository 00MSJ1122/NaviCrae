import {onBeforeUnmount,ref} from 'vue'

type SnapshotWindow = Window & {hubSnapshots?:{current?:{completedAt?:string|null}}}

export function useWorkspaceSnapshots(onRefresh?:()=>void){
  const updatedAt=ref((window as SnapshotWindow).hubSnapshots?.current?.completedAt||'')
  const status=(event:Event)=>{updatedAt.value=(event as CustomEvent).detail?.completedAt||''}
  const refreshed=()=>onRefresh?.()
  const invalid=()=>{updatedAt.value=''}
  window.addEventListener('hub-snapshot-status',status)
  window.addEventListener('hub-snapshots-refreshed',refreshed)
  window.addEventListener('hub-session-invalid',invalid)
  onBeforeUnmount(()=>{
    window.removeEventListener('hub-snapshot-status',status)
    window.removeEventListener('hub-snapshots-refreshed',refreshed)
    window.removeEventListener('hub-session-invalid',invalid)
  })
  return {updatedAt}
}
