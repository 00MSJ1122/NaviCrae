<script setup lang="ts">
import type {InventoryRow} from '../inventoryTypes'
import {metricText,riskLabel} from '../inventoryTypes'
defineProps<{rows:InventoryRow[]}>()
const emit=defineEmits<{pick:[row:InventoryRow]}>()
</script>
<template>
  <div class="inventory-table table-scroll">
      <table>
        <thead><tr><th>产品 / 货号</th><th>颜色 / 尺码</th><th>仓库 / 店铺</th><th>库存 / 可用（件）</th><th>冻结 / 在途（件）</th><th>销量 / 预测（件）</th><th>覆盖天数 / 预计售罄</th><th>建议件数 / 下单日</th><th>风险 / 详情</th></tr></thead>
        <tbody><tr v-for="row in rows" :key="row.id" :class="row.riskLevel" data-testid="inventory-leaf" :data-row-id="row.id">
          <td><strong>{{ row.productName||'未知产品' }}</strong><span class="sku">{{ row.sku }}</span></td>
          <td>{{ row.color||'未知' }} / {{ row.size||'未知' }}</td>
          <td>{{ row.warehouseName||'仓库名称待确认' }}<span>{{ row.storeName||'店铺名称待确认' }}</span></td>
          <td>{{ metricText(row.metrics.stock) }}<span>{{ metricText(row.metrics.available) }}</span></td>
          <td>{{ metricText(row.metrics.frozen) }}<span>{{ metricText(row.metrics.inTransit) }}</span></td>
          <td>{{ metricText(row.metrics.salesQty) }}<span>{{ metricText(row.metrics.forecastQty) }}</span></td>
          <td>{{ metricText(row.metrics.coverDays,1) }}<span>{{ metricText(row.metrics.stockoutDate) }}</span></td>
          <td>{{ metricText(row.metrics.replenishmentQty) }}<span>{{ metricText(row.metrics.suggestedOrderDate) }}</span></td>
          <td><b class="risk">{{ riskLabel[row.riskLevel]||row.riskLevel }}</b><button :aria-label="`查看 ${row.sku} ${row.warehouseId} ${row.storeId}`" @click="emit('pick',row)">查看详情</button></td>
        </tr></tbody>
      </table>
  </div>
</template>
<style scoped>
.table-scroll{overflow-x:auto;scrollbar-width:thin}table{border-collapse:collapse;width:100%;table-layout:fixed;font-size:13px;text-align:left}th{font-size:13px;background:#f2f6fc;color:#6b829e;font-weight:500}th,td{padding:10px 8px;border-bottom:1px solid #e6edf6;vertical-align:top;overflow-wrap:anywhere;line-height:1.6}th:first-child{width:16%}th:nth-child(2){width:8%}th:nth-child(3){width:14%}th:last-child{width:10%}td strong{color:#31577f;font-weight:500}td span{display:block;margin-top:3px;color:#536a85;font-size:13px}td .sku{color:#567aa4}td small{color:#8a9cb2;font-size:13px}td button{display:block;margin-top:6px;padding:4px 8px;font-size:13px;white-space:nowrap}.DANGER{background:#fff6f6}.DANGER .risk{color:#b44d59}.REPLENISH{background:#fffcf4}.REPLENISH .risk{color:#af8439}.UNKNOWN .risk{color:#8190a3}.risk{font-size:13px;font-weight:500}
</style>
