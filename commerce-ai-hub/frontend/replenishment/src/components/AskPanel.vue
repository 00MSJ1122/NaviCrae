<script setup lang="ts">
import {readable} from '../presentation'
import {ref} from 'vue'
import type {DomainResult,Trace} from '../types'
defineProps<{result:DomainResult|null;trace:Trace|null;busy:boolean}>()
const emit=defineEmits<{ask:[question:string]}>()
const question=ref('')
const send=()=>{if(!question.value.trim())return;emit('ask',question.value);question.value=''}
const presets=['为什么是这个数量','这批货什么时候能到','质量数据够吗']
</script>
<template><section class="card ask"><h3>继续追问</h3><div class="presets"><button v-for="item in presets" :key="item" class="chip" @click="question=item">{{item}}</button></div><div class="row"><input v-model="question" placeholder="输入补货问题" @keyup.enter="!busy&&send()"/><button class="primary" :disabled="busy||!question.trim()" @click="send">发送</button></div><details v-if="result?.limitations?.length"><summary>查看本次分析范围</summary><p v-for="item in result.limitations.filter(s=>!s.includes('快照'))" :key="item">{{readable(item)}}</p></details></section></template>
<style scoped>.ask{padding:16px;display:flex;flex-direction:column;gap:10px;min-width:0}h3{font-size:14px;margin:0}.presets{display:flex;flex-wrap:wrap;gap:5px}.chip{font-size:13px!important;padding:4px 8px!important;border-radius:4px!important;color:#6585a7}.row{display:flex;gap:6px}.row input{min-width:0;font-size:13px}.row button{flex-shrink:0}details{font-size:13px;color:var(--muted)}summary{cursor:pointer}details p{line-height:1.7;margin:7px 0 0}</style>
