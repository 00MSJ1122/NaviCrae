<script setup lang="ts">
import { computed } from 'vue'
import type { InventoryRow } from '../inventoryTypes'
import InventoryTable from './InventoryTable.vue'
import { numberText } from '../numberFormat'
defineOptions({name:'InventoryTree'})
const props=withDefaults(defineProps<{rows:InventoryRow[];groupBy:'product'|'warehouse';depth?:number;expanded?:boolean}>(),{depth:0,expanded:false})
const emit=defineEmits<{pick:[row:InventoryRow]}>()
const dimensions=computed(() => props.groupBy==='warehouse'?['warehouse','product','color','size']:['product','color','size','warehouse'])
const groups=computed(()=>{
  const groups=new Map<string,{name:string;rows:InventoryRow[]}>()
  for(const row of props.rows){
    const dim=dimensions.value[props.depth]
    const id=dim==='product'?row.productId:dim==='warehouse'?row.warehouseId:dim==='color'?row.color:row.size
    const name=dim==='product'?row.productName:dim==='warehouse'?row.warehouseName: id
    const key=id??'__unknown'
    if(!groups.has(key))groups.set(key,{name:name||'未知',rows:[]})
    groups.get(key)!.rows.push(row)
  }
  return [...groups.entries()]
})
// Quantity-only page-group total. BigInt avoids rounding source Decimal strings.
function quantity(rows:InventoryRow[],key:string){
  const units=new Set(rows.map(r=>r.metrics[key]?.unit))
  if(units.size>1)return '未知（单位不同）'
  if(rows.length>1&&units.has('quantity'))return '未知（单位未核实）'
  const values=rows.map(r=>r.metrics[key]?.value)
  if(values.some(v=>v==null))return '未知'
  const decimals=values as string[],scale=Math.max(0,...decimals.map(v=>(v.split('.')[1]||'').length))
  if(decimals.some(v=>!/^\d+(\.\d+)?$/.test(v)))return '未知'
  const sum=decimals.reduce((n,v)=>{const [whole,frac='']=v.split('.');return n+BigInt(whole+frac.padEnd(scale,'0'))},0n).toString().padStart(scale+1,'0')
  return numberText(scale?sum.slice(0,-scale)+'.'+sum.slice(-scale):sum)
}
</script>
<template>
  <div class="inventory-tree">
    <template v-if="depth<4">
      <details v-for="[id,group] in groups" :key="id" :open="expanded" class="group">
        <summary>{{ group.name }} <span>{{ group.rows.length }} 行 · 本页库存 {{ quantity(group.rows,'stock') }} · 可用 {{ quantity(group.rows,'available') }}</span></summary>
        <InventoryTree :rows="group.rows" :group-by="groupBy" :depth="depth+1" :expanded="expanded" @pick="emit('pick',$event)" />
      </details>
    </template>
    <InventoryTable v-else :rows="rows" @pick="emit('pick',$event)" />
  </div>
</template>
<style scoped>
.group{margin:5px 0 5px 10px;border-left:2px solid #e1eaf5;padding-left:10px}summary{cursor:pointer;padding:7px 0;color:#284f79;font-weight:500;font-size:14px;line-height:1.5}summary:hover{background:#f5f9ff}summary span{font-size:13px;color:#60758f;font-weight:400;margin-left:12px}.group .inventory-table{padding:4px 0 8px}
</style>
