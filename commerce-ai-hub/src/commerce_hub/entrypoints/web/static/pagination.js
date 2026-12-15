(() => {
  'use strict';
  const states=new WeakMap();
  const node=(tag,text)=>{const el=document.createElement(tag);if(text!=null)el.textContent=text;return el;};
  function controls(root,{page=1,pageSize=10,total=0,disabled=false,label='查询结果分页'},change){
    const pages=Math.max(1,Math.ceil(total/pageSize));
    root.className='query-pagination';root.setAttribute('aria-label',label);root.replaceChildren();
    const summary=node('span',`共 ${total} 条 · 第 ${page} / ${pages} 页`);summary.className='query-page-summary';summary.setAttribute('role','status');root.append(summary);
    const sizeLabel=node('label','每页');const select=node('select');select.setAttribute('aria-label','每页条数');
    for(const size of [...new Set([5,10,20,50,pageSize])].sort((a,b)=>a-b)){const option=node('option',`${size} 条`);option.value=String(size);select.append(option);}select.value=String(pageSize);select.disabled=disabled;select.onchange=()=>change(1,Number(select.value));sizeLabel.append(select);root.append(sizeLabel);
    for(const [text,target,blocked] of [['上一页',page-1,page<=1],['下一页',page+1,page>=pages]]){const button=node('button',text);button.type='button';button.disabled=disabled||blocked;button.onclick=()=>change(target,pageSize);root.append(button);}
  }
  function clear(root){if(!root)return;const state=states.get(root);if(state){state.items=[];state.nav.remove();states.delete(root);}}
  function apply(root,{pageSize=10,label='查询结果分页',reset=true}={}){
    if(!root)return;
    const prior=states.get(root),nav=prior?.nav||node('nav');
    const state={items:[...root.children],page:reset?1:prior?.page||1,pageSize:prior?.pageSize||pageSize,nav};states.set(root,state);
    const render=()=>{const pages=Math.max(1,Math.ceil(state.items.length/state.pageSize));state.page=Math.min(pages,state.page);root.replaceChildren(...state.items.slice((state.page-1)*state.pageSize,state.page*state.pageSize));root.after(nav);controls(nav,{page:state.page,pageSize:state.pageSize,total:state.items.length,label},(page,size)=>{state.page=page;state.pageSize=size;render();});};render();
  }
  window.hubPagination={apply,clear,controls};
})();
