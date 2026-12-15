(() => {
  'use strict';
  let current=null, invalid=false, checking=false, submitting=false, timer=null, generation=0;
  const channel=typeof BroadcastChannel==='function'?new BroadcastChannel('hub-workspace-snapshots'):null;
  const active=()=>['PENDING','RUNNING'].includes(current?.state);
  function show(){
    const button=document.getElementById('hub-refresh'), time=document.getElementById('hub-overview-time');
    if(button){button.disabled=submitting||active();button.setAttribute('aria-busy',String(submitting||active()));button.title='刷新所有店铺及整个工作空间的数据快照，每两小时自动刷新';const label=button.querySelector('[data-refresh-label]');if(label)label.textContent=submitting||active()?'刷新中…':'刷新';}
    if(time&&current){time.textContent=active()?current.progress:current.state==='FAILED'?(current.completedAt?'上次更新于 '+window.hubPresentation.time(current.completedAt)+' · ':'')+'刷新未完成，可点击刷新重试':current.completedAt?'更新于 '+window.hubPresentation.time(current.completedAt):'正在准备最新数据';time.title=current.completedAt?'上次全部更新：'+window.hubPresentation.time(current.completedAt)+'；每两小时自动刷新':current.progress||'';}
  }
  function accept(value){
    const initialized=Boolean(current), previous=current?.completedAt;
    current=value;show();
    window.dispatchEvent(new CustomEvent('hub-snapshot-status',{detail:value}));
    if(value.completedAt&&initialized&&value.completedAt!==previous){
      window.dispatchEvent(new CustomEvent('hub-snapshots-refreshed',{detail:value}));
      channel?.postMessage({type:'updated'});
    }
  }
  async function status(){
    if(invalid||checking||submitting)return;
    const serial=generation;
    checking=true;
    try{
      const r=await fetch('/api/v1/workspace/snapshots',{credentials:'same-origin',cache:'no-store'});
      if(r.status===401){window.dispatchEvent(new Event('hub-session-invalid'));return;}
      const value=r.ok?await r.json():null;
      if(value&&!invalid&&serial===generation)accept(value);
    }catch{}finally{checking=false;}
  }
  async function refresh(){
    if(invalid||submitting||active())return;
    generation++;submitting=true;show();
    const notice=document.getElementById('hub-overview-error');if(notice)notice.hidden=true;
    try{
      const s=await fetch('/auth/session',{credentials:'same-origin',cache:'no-store'});
      if(!s.ok)throw new Error('登录已失效，请重新登录。');
      const auth=await s.json();
      const r=await fetch('/api/v1/workspace/snapshots/refresh',{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'X-CSRF-Token':auth.csrfToken}});
      const value=await r.json();
      if(!r.ok)throw new Error(r.status===403?'当前账号无法刷新全部店铺，请使用有权限的账号。':'暂时无法安排刷新，请稍后重试。');
      if(!invalid)accept(value);
    }catch(e){if(notice){notice.hidden=false;notice.textContent=e.message;}}
    finally{submitting=false;show();schedule();}
  }
  window.hubSnapshots={get current(){return current;},refresh,check:status,render:show};
  function schedule(){clearTimeout(timer);if(invalid)return;timer=setTimeout(async()=>{await status();schedule();},active()?1500:15000);}
  window.addEventListener('hub-session-invalid',()=>{invalid=true;current=null;clearTimeout(timer);});
  window.addEventListener('focus',()=>status());
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)status();});
  channel?.addEventListener('message',()=>status());
  window.addEventListener('pagehide',()=>clearTimeout(timer));
  window.addEventListener('pageshow',()=>{status();schedule();});
  status().finally(schedule);
})();
