<script setup lang="ts">
import {computed,ref} from 'vue'
const props=defineProps<{id:string;title:string;options:{id:string;name:string}[];modelValue:string[]}>()
const emit=defineEmits<{'update:modelValue':[value:string[]]}>()
const search=ref('')
const shown=computed(()=>props.options.filter(o=>(o.name+' '+o.id).toLowerCase().includes(search.value.toLowerCase())))
const selectedText=computed(()=>props.modelValue.length?props.options.filter(o=>props.modelValue.includes(o.id)).map(o=>o.name).join('、'):'全部'+props.title)
function toggle(id:string){emit('update:modelValue',props.modelValue.includes(id)?props.modelValue.filter(x=>x!==id):[...props.modelValue,id])}
</script>
<template>
  <div class="picker-field"><label :for="id">{{ title }}</label><details class="inventory-picker">
    <summary :id="id" :title="selectedText">{{ selectedText }}<span>⌄</span></summary>
    <div class="picker-menu"><input v-if="options.length>8" v-model="search" :aria-label="'查找'+title" placeholder="输入关键词筛选" /><button type="button" class="picker-clear" @click="emit('update:modelValue',[])">清除选择</button><div class="picker-options"><label v-for="option in shown" :key="option.id"><input type="checkbox" :checked="modelValue.includes(option.id)" @change="toggle(option.id)" :value="option.id" /><span>{{ option.name }}</span></label><p v-if="!shown.length">没有匹配选项</p></div></div>
  </details></div>
</template>
<style scoped>
.picker-field{min-width:0}.picker-field>label{display:block;font-size:13px;color:#566a83;margin-bottom:7px}.inventory-picker{position:relative}summary{height:36px;border:1px solid #dce5f0;border-radius:5px;background:#f9fbfe;padding:8px 12px;cursor:pointer;list-style:none;white-space:nowrap;text-overflow:ellipsis;overflow:hidden;font-size:13px;color:#29415f}summary span{float:right;color:#287bd4;margin-left:6px}summary::-webkit-details-marker{display:none}.inventory-picker[open]>summary{border-color:#72acf0}.picker-menu{position:absolute;top:42px;left:0;z-index:24;min-width:100%;width:250px;padding:10px;background:white;border:1px solid #d8e4f2;border-radius:6px;box-shadow:0 8px 24px #24456522}.picker-menu>input{width:100%;min-height:32px;font-size:13px}.picker-clear{padding:4px 0;margin:0 0 6px;border:0;background:none;color:#237ee8;font-size:13px}.picker-options{max-height:220px;overflow:auto}.picker-options label{display:flex;align-items:center;gap:8px;padding:7px 3px;font-size:13px;cursor:pointer}.picker-options label:hover{background:#f0f6ff}.picker-options input{width:14px;height:14px;min-height:0;margin:0;accent-color:#237ee8}.picker-options p{font-size:13px;color:#7c8ba2}
</style>
