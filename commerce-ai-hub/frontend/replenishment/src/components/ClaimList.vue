<script setup lang="ts">
import {label,readable,timeText} from '../presentation'
import {computed,ref} from 'vue'
import ResultPagination from './ResultPagination.vue'
import {usePagination} from '../composables/usePagination'
import type {Claim,EvidenceView,Gap,RuleBasis} from '../types'
const props=defineProps<{claims:Claim[];gaps:Gap[];evidence:EvidenceView[];basis?:RuleBasis[];rulesOnly?:boolean}>()
const {page:claimPage,pageSize:claimSize,rows:claimRows,change:changeClaimPage}=usePagination(computed(()=>props.claims),5)
const {page:gapPage,pageSize:gapSize,rows:gapRows,change:changeGapPage}=usePagination(computed(()=>props.gaps),5)
const {page:evidencePage,pageSize:evidenceSize,rows:evidenceRows,change:changeEvidencePage}=usePagination(computed(()=>props.evidence),5)
const {page:basisPage,pageSize:basisSize,rows:basisRows,change:changeBasisPage}=usePagination(computed(()=>props.basis??[]),5)
const open=ref(false)
const active=ref<string|null>(null)
const selectEvidence=(ids:string[])=>{open.value=true;active.value=ids[0]??null;const index=props.evidence.findIndex(item=>item.id===active.value);if(index>=0)changeEvidencePage(Math.floor(index/evidenceSize.value)+1,evidenceSize.value)}
</script>
<template>
  <section class="card claims">
    <header><h3>补货分析</h3><button v-if="evidence.length" class="link" @click="open=!open">{{open?'收起来源':'查看来源（'+evidence.length+'）'}}</button></header>
    <p v-if="rulesOnly" class="scope-note">已按本次保存的库存、销量和采购条件完成测算。下面说明建议是怎么得出的，可展开数据来源核对。</p>
    <div class="basis-list" v-if="basis?.length" data-testid="rule-basis">
      <article v-for="(item,i) in basisRows" :key="item.title" class="basis-row">
        <div class="step">{{(basisPage-1)*basisSize+i+1}}</div>
        <div class="basis-body">
          <div class="basis-title"><h4>{{item.title}}</h4><button v-if="item.evidenceIds.length" class="link" @click="selectEvidence(item.evidenceIds)">查看依据</button></div>
          <p class="explanation">{{readable(item.explanation||item.calculation)}}</p>
          <p class="source-detail">{{readable(item.sourceDetail||('数据来源：'+item.source))}}</p>
        </div>
      </article>
    </div>
    <ResultPagination v-if="basis?.length" :page="basisPage" :page-size="basisSize" :total="basis.length" label="补货分析分页" @change="changeBasisPage"/>
    <div v-if="claims.length" class="supplement"><h4 v-if="basis?.length">补充说明</h4><ul class="list"><li v-for="(claim,i) in claimRows" :key="i"><span>{{readable(claim.text)}}</span><button v-if="claim.evidenceIds.length" class="link" @click="selectEvidence(claim.evidenceIds)">查看依据</button></li></ul></div>
    <ResultPagination v-if="claims.length" :page="claimPage" :page-size="claimSize" :total="claims.length" label="分析结论分页" @change="changeClaimPage"/>
    <p v-if="!claims.length&&!basis?.length&&!gaps.length" class="muted">当前没有可用的补货分析，请核对数据来源后重新测算。</p>
    <div v-if="gaps.length" class="gaps"><h4>待处理问题</h4><div v-for="gap in gapRows" :key="gap.code" class="gap"><strong>{{label(gap.code,'资料待补充')}}</strong><span>{{readable(gap.detail)}}</span><small>{{label(gap.ownerSystem,'业务数据负责人')}}</small></div></div>
    <ResultPagination v-if="gaps.length" :page="gapPage" :page-size="gapSize" :total="gaps.length" label="待补充资料分页" @change="changeGapPage"/>
    <div v-if="open" class="evidence"><article v-for="item in evidenceRows" :key="item.id" :class="{active:active===item.id}"><strong>{{item.source}}</strong><p>{{readable(item.note)}}</p><small>数据观察时间 {{timeText(item.asOf)}}</small></article><ResultPagination v-if="evidence.length" :page="evidencePage" :page-size="evidenceSize" :total="evidence.length" label="分析依据分页" @change="changeEvidencePage"/></div>
  </section>
</template>
<style scoped>
.claims{padding:16px;min-width:0}header{display:flex;justify-content:space-between;align-items:center;gap:8px}h3{font-size:15px;margin:0}h4{font-size:14px;margin:0;color:#284e74}.link{border:0!important;background:transparent!important;color:#2476c4;font-size:13px!important;padding:0!important;cursor:pointer;flex-shrink:0}.scope-note{font-size:13px;line-height:1.7;background:#f4f8fe;color:#546f8d;padding:9px 11px;margin:12px 0 0;border-radius:4px}.list{font-size:14px;line-height:1.8;list-style:none;padding:0;margin:8px 0}.list li{display:flex;justify-content:space-between;gap:8px}.supplement{margin-top:16px}.basis-row{display:flex;align-items:start;gap:10px;padding:14px 0;border-bottom:1px solid #edf1f6}.step{display:grid;place-items:center;border-radius:50%;background:#edf5ff;color:#337ab9;flex:0 0 22px;height:22px;font-size:13px}.basis-body{flex:1;min-width:0}.basis-title{display:flex;justify-content:space-between;align-items:center;gap:8px;min-height:22px}.explanation{font-size:14px;line-height:1.85;color:#304f70;margin:7px 0;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}.source-detail,.muted{font-size:13px;line-height:1.75;color:#607893;margin:5px 0 0;overflow-wrap:anywhere}.gap{display:flex;flex-direction:column;gap:4px;margin-top:8px;padding:9px;background:#fff6ed;font-size:13px}.gaps{margin-top:12px}.gap small{color:#65788f}.evidence{margin-top:12px}.evidence article{padding:10px;background:#f7faff;border:1px solid #e4ebf5;border-radius:4px;font-size:13px;overflow-wrap:anywhere}.evidence article.active{border-color:#86b7ea}.evidence p,.evidence small{font-size:13px;color:#607893}.evidence p{margin:6px 0}
</style>
