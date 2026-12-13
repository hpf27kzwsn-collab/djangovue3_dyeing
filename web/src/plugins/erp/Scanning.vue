<script setup lang="ts">
import {computed, onBeforeUnmount, ref, watch} from 'vue'
import {api} from '../../api'
import BusinessPane from './BusinessPane.vue'
const kind=ref('workcard'),employeeKey=ref('card_identifier'),value=ref(''),matches=ref<any[]>([]),entity=ref(''),selected=ref<any>(),loading=ref(false)
const packageStates: Record<string, string> = {
  active: '有效',
  replaced: '已替换留档',
  replacement_undone: '已撤回',
  cancelled: '已撤销',
}
const placeholder = computed(() => kind.value === 'workcard' ? '扫描或录入工卡号'
  : kind.value === 'package' ? '扫描或录入包装条码'
  : employeeKey.value === 'code' ? '录入员工代码' : '扫描或录入员工卡号')
const searched = ref(false)
let request: AbortController | undefined

function resetResult() {
  request?.abort()
  request = undefined
  loading.value=false
  searched.value=false
  selected.value=null
  matches.value=[]
}
watch([kind, employeeKey, value], resetResult, {flush:'sync'})
onBeforeUnmount(() => request?.abort())

async function identify(){
  if (!value.value || loading.value) return
  resetResult()
  const current = request = new AbortController()
  loading.value=true
  try {
    const result=(await api('/api/plugins/erp/identify/'+kind.value+'/',{
      params:{key:kind.value==='employee'?employeeKey.value:kind.value==='package'?'barcode':'number',value:value.value},
      signal:current.signal,
    })).data
    if (current.signal.aborted) return
    matches.value=result.matches
    searched.value=true
  } catch {
    // 取消旧查询无需提示，其余错误由共享请求层显示。
  } finally {
    if (request === current) {
      loading.value=false
      request=undefined
    }
  }
}
function canOpen(row:any) {
  return kind.value!=='employee' && (!row.record_state || row.record_state==='active')
}
function openResult(row:any) {
  selected.value=row
  entity.value=row.entity
}
function batchSource(source:any):string {
  return [
    ['收料明细',source.receipt_number],['原料批号',source.lot_no],
    ['供应商批号',source.supplier_lot_no],['供应商',source.supplier],
  ].filter(([,value])=>value).map(([label,value])=>label+' '+value).join(' / ')
}
</script>
<template>
  <section class="scan-workspace">
  <el-alert title="扫描或录入现有员工卡、工卡号及包装条码，识别后继续对应业务。识别本身不会产生报工、称量、库存或打印成功记录。" type="info" :closable="false"/>
  <div class="scan-input">
    <el-select v-model="kind" aria-label="识别类型" style="width:180px"><el-option label="工卡识别" value="workcard"/><el-option label="包装识别" value="package"/><el-option label="员工识别" value="employee"/></el-select>
    <el-select v-if="kind==='employee'" v-model="employeeKey" style="width:140px"><el-option label="员工卡号" value="card_identifier"/><el-option label="员工代码" value="code"/></el-select>
    <el-input v-model="value" :placeholder="placeholder" style="width:330px" @keyup.enter="identify"/><el-button type="primary" :disabled="!value" :loading="loading" @click="identify">识别</el-button>
  </div>
  <article v-if="matches.length===1 && !loading" class="scan-result">
    <template v-for="row in matches" :key="row.id">
      <div>
        <span>{{ row.source }}</span>
        <h2>{{ row.number ?? row.code }}</h2>
        <p>{{ row.name ?? row.barcode }}</p>
        <p v-if="row.lot_no">成品批号 {{ row.lot_no }}</p>
        <p v-if="row.material_source">{{ batchSource(row.material_source) }}</p>
        <div v-else-if="row.job_material_lots">工卡领用单
          <p v-for="source in row.job_material_lots" :key="batchSource(source)">{{ batchSource(source) }}</p>
        </div>
        <el-tag v-if="row.record_state" :type="row.record_state==='active'?'success':'info'">
          {{ packageStates[row.record_state] || row.record_state }}
        </el-tag>
      </div>
      <el-button v-if="canOpen(row)"
        @click="openResult(row)">查看业务操作</el-button>
    </template>
  </article>
  <el-table v-else-if="matches.length || loading" v-loading="loading" :data="matches" border>
    <el-table-column prop="source" label="资料类别" min-width="104"/><el-table-column label="代码或单号" min-width="148"><template #default="{row}">{{row.number??row.code}}</template></el-table-column>
    <el-table-column label="名称或条码" min-width="160"><template #default="{row}">{{row.name??row.barcode}}</template></el-table-column>
    <el-table-column v-if="matches.some(row=>row.lot_no)" prop="lot_no" label="成品批号"/>
    <el-table-column v-if="matches.some(row=>row.material_source||row.job_material_lots)" label="用料来源" min-width="200">
      <template #default="{row}">
        <span v-if="row.material_source">{{batchSource(row.material_source)}}</span>
        <div v-else-if="row.job_material_lots">工卡领用单
          <div v-for="source in row.job_material_lots" :key="batchSource(source)">{{batchSource(source)}}</div>
        </div>
      </template>
    </el-table-column>
    <el-table-column v-if="matches.some(row => row.record_state)" label="包装状态">
      <template #default="{row}">
        <el-tag v-if="row.record_state" :type="row.record_state === 'active' ? 'success' : 'info'">
          {{ packageStates[row.record_state] }}
        </el-tag>
      </template>
    </el-table-column>
    <el-table-column v-if="kind!=='employee'" label="继续办理" min-width="160">
      <template #default="{row}">
        <el-button v-if="canOpen(row)" @click="openResult(row)">查看业务操作</el-button>
      </template>
    </el-table-column>
  </el-table>
  <el-empty v-else :description="searched ? '当前没有匹配资料' : placeholder"/>
  </section>
  <BusinessPane v-if="selected" :key="entity+selected.id" :entity="entity" :context="{id:selected.id}"/>
</template>
<style scoped>
.scan-input {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  padding: 16px;
  border-radius: var(--dye-radius);
  background: var(--dye-surface);
  margin-block: 14px;
}
.scan-result {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 16px;
  padding: 18px;
  background: var(--dye-surface);
  border-left: 4px solid var(--dye-state-info-border);
  border-radius: var(--dye-radius);
  overflow-wrap: anywhere;
}
.scan-result h2, .scan-result p {
  margin: 6px 0;
}
.scan-workspace > .el-alert {
  color: var(--dye-ink-2);
}
.scan-input > * {
  max-width: 100%;
}
.scan-workspace :deep(.el-table__body .cell) {
  font-size: 16px;
  overflow-wrap: anywhere;
}
</style>
