import {computed,ref,watch,type Ref} from 'vue'
export function usePagination<T>(items:Readonly<Ref<T[]>>,initialSize=10){
  const page=ref(1),pageSize=ref(initialSize)
  const pages=computed(()=>Math.max(1,Math.ceil(items.value.length/pageSize.value)))
  const offset=computed(()=>(page.value-1)*pageSize.value)
  const rows=computed(()=>items.value.slice(offset.value,offset.value+pageSize.value))
  watch(items,()=>{page.value=1})
  function change(next:number,size:number){pageSize.value=size;page.value=Math.max(1,Math.min(next,pages.value))}
  return {page,pageSize,offset,rows,change}
}
