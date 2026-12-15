<script setup lang="ts">
import {computed} from 'vue'
const props=withDefaults(defineProps<{page:number;pageSize:number;total:number;label?:string;disabled?:boolean}>(),{label:'查询结果分页',disabled:false})
const emit=defineEmits<{change:[page:number,size:number]}>()
const pages=computed(()=>Math.max(1,Math.ceil(props.total/props.pageSize)))
const sizes=computed(()=>[...new Set([5,10,20,50,props.pageSize])].sort((a,b)=>a-b))
</script>
<template>
  <nav class="result-pagination" :aria-label="label">
    <span role="status">共 {{ total }} 条 · 第 {{ page }} / {{ pages }} 页</span>
    <label>每页<select :value="pageSize" aria-label="每页条数" :disabled="disabled" @change="emit('change',1,Number(($event.target as HTMLSelectElement).value))"><option v-for="size in sizes" :key="size" :value="size">{{ size }} 条</option></select></label>
    <button type="button" :disabled="disabled||page<=1" @click="emit('change',page-1,pageSize)">上一页</button>
    <button type="button" :disabled="disabled||page>=pages" @click="emit('change',page+1,pageSize)">下一页</button>
  </nav>
</template>
<style scoped>
.result-pagination{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-top:12px;padding-top:11px;border-top:1px solid #e5edf7;font-size:13px;color:#7b91ad}.result-pagination>span{margin-right:auto;white-space:nowrap}.result-pagination label{white-space:nowrap;display:flex;align-items:center;gap:5px;font-size:13px}.result-pagination select{min-height:29px;padding:4px 6px;border:1px solid #dce7f4;background:#fff;border-radius:4px;font:inherit;color:#5277a5}.result-pagination button{padding:5px 9px;border:1px solid #dce7f4;background:#fff;color:#5277a5;border-radius:4px;font:inherit}.result-pagination button:disabled{opacity:.4;cursor:default}
</style>
