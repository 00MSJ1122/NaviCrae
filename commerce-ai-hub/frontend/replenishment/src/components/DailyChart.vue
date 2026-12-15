<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import type {DailyRow} from '../types'
import {compactNumber,numberText} from '../numberFormat'
const props=defineProps<{rows:DailyRow[]}>()
const W=760,H=240,L=58,R=18,T=16,B=34
const data=computed(()=>props.rows.filter(r=>Number.isFinite(Number(r.balance))))
const selected=ref<number|null>(null)
watch(()=>props.rows,()=>{selected.value=null})
const range=computed(()=>{const v=data.value.map(r=>Number(r.balance));const lo=Math.min(0,...v),hi=Math.max(0,...v);const span=hi-lo||1;return {min:lo<0?lo-span*.12:0,max:hi>0?hi+span*.12:span*.08}})
const y=(v:number)=>T+(range.value.max-v)/(range.value.max-range.value.min)*(H-T-B)
const step=computed(()=>(W-L-R)/Math.max(data.value.length,1))
const ticks=computed(()=>[...new Set(Array.from({length:5},(_,i)=>Math.round(range.value.min+(range.value.max-range.value.min)*i/4)))].filter(v=>v!==0))
const active=computed(()=>data.value.find(r=>r.day===selected.value)??data.value.at(-1))
const firstShortage=computed(()=>data.value.find(r=>r.isShortage))
const interval=computed(()=>Math.max(1,Math.ceil(data.value.length/12)))
const arrivalNote=computed(()=>data.value.some(row=>row.inflow===null)?'逐日到货资料待核对':data.value.some(row=>Number(row.inflow)>0)?'已计入逐日列明的到货':'按现有可售库存测算，未计入在途到货')
</script>
<template>
  <section class="card chart">
    <header><div><h3>逐日余量</h3><p>未来 {{ data.length }} 天 · {{arrivalNote}}</p></div><div class="legend"><span><i class="blue"/>剩余可售</span><span><i class="red"/>预计缺口</span></div></header>
    <div v-if="data.length" class="plot">
      <svg :viewBox="'0 0 '+W+' '+H" role="img" :aria-label="'未来'+data.length+'天逐日库存余量，零线下方为预计缺口'">
        <g v-for="(tick,i) in ticks" :key="i"><line :x1="L" :x2="W-R" :y1="y(tick)" :y2="y(tick)" stroke="#e9eef5" stroke-dasharray="3 4"/><text :x="L-9" :y="y(tick)+4" text-anchor="end">{{compactNumber(tick,1)}}</text></g>
        <line :x1="L" :x2="W-R" :y1="y(0)" :y2="y(0)" stroke="#8a9fb7" stroke-width="1.3"/><text :x="L-9" :y="y(0)+4" text-anchor="end">0</text>
        <g v-for="(row,i) in data" :key="row.day" tabindex="0" :aria-label="'第'+row.day+'天，余量'+numberText(row.balance)+'，需求'+numberText(row.demand,4)" @mouseenter="selected=row.day" @focus="selected=row.day">
          <rect :x="L+i*step+1" :y="T" :width="step-2" :height="H-T-B" fill="transparent"/>
          <rect class="balance-bar" :x="L+i*step+step*.17" :y="Math.min(y(Number(row.balance)),y(0))" :width="step*.66" :height="Math.max(Math.abs(y(0)-y(Number(row.balance))),1.5)" :fill="row.isShortage?'#e66c68':'#3786da'" :opacity="selected===row.day?1:.85" rx="2"><title>第{{row.day}}天：余量 {{numberText(row.balance)}}；需求 {{numberText(row.demand,4)}}；到货 {{numberText(row.inflow)}}</title></rect>
          <text v-if="i%interval===0||i===data.length-1" :x="L+i*step+step/2" :y="H-12" text-anchor="middle">{{row.day}}</text>
        </g>
        <text :x="W-R" :y="H-1" text-anchor="end" class="axis-title">第几天</text>
      </svg>
      <div class="chart-detail"><span v-if="active">第 {{active.day}} 天：余量 <b>{{numberText(active.balance)}}</b> · 需求 {{numberText(active.demand,4)}} · 到货 {{numberText(active.inflow)}}</span><span>{{firstShortage?'第 '+firstShortage.day+' 天起有缺口':'预测期间未出现缺口'}}</span></div>
    </div>
    <p v-else class="empty">来源不足，暂不能生成逐日预测。</p>
    <p class="note">单位：件。零线以下表示预计短缺数量；累计预测需求按整件向上取整，再分配到每天；日均销量仍保留小数。</p>
  </section>
</template>
<style scoped>
.chart{padding:16px;min-width:0}header{display:flex;justify-content:space-between;align-items:start;gap:14px}h3{font-size:14px;margin:0 0 5px}header p,.note{font-size:13px;color:var(--muted);margin:0}.legend{display:flex;gap:12px;font-size:13px;color:var(--muted);flex-wrap:wrap}.legend span{display:flex;align-items:center;gap:4px}i{display:inline-block;width:9px;height:9px;border-radius:2px}.blue{background:#3786da}.red{background:#e66c68}svg{width:100%;height:auto;min-height:210px;max-height:280px;display:block;margin-top:10px}svg text{font-size:13px;fill:#71859e}.axis-title{font-size:13px}.chart-detail{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;font-size:13px;color:#667b94;border-top:1px solid #edf1f6;padding:9px 0}.chart-detail b{color:#24547f}.note{line-height:1.6}.empty{font-size:13px;color:var(--muted);padding:24px 0}
</style>
