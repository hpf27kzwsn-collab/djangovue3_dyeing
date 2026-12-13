<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { isAxiosError } from 'axios'
import { ElMessageBox } from 'element-plus'
import { useRoute } from 'vue-router'
import { api, download } from '../../api'
import { useAccount } from '../../store'
import { namedMaterial } from '../erp/source-form'

const route = useRoute()
const account = useAccount()
const kind = computed(() => route.path.endsWith('/opening') ? 'opening' : 'count')
const title = computed(() => kind.value === 'opening' ? '切换期初' : '库存盘点')
const root = computed(() => '/api/plugins/erp/inventory/' + kind.value + '/')
const can = (action: string) => account.can('erp_inventory_' + kind.value + ':' + action)
const configuration = ref<any>({ documents: [], families: [], warehouses: [] })
const form = reactive<{ family: string; warehouse: string; location: string; material: string; baseline_at: Date | undefined }>({
  family: 'stuff', warehouse: '', location: '', material: '', baseline_at: undefined,
})
const selected = ref<any>()
const balances = ref<any>()
const pending = ref(false)
const upload = ref<HTMLInputElement>()
const empty = ref(false)
const edit = computed(() => selected.value?.status === 'draft' && can('update'))
const adjustmentLink = computed(() => {
  const adjustment = selected.value?.adjustment
  if (!adjustment || !account.can(adjustment.entity + ':list')) return undefined
  const menu = account.menus.find(menu => menu.resource === adjustment.entity)
  return {path: menu?.web_path || '/system/' + adjustment.entity, query: {id: adjustment.object_id}}
})
const when = (time: string) => time ? new Date(time).toLocaleString('zh-CN', {hour12: false}) : ''

async function refresh() {
  configuration.value = (await api(root.value)).data
  if (!form.baseline_at) form.baseline_at = new Date(configuration.value.as_of)
}

watch(kind, async () => {
  selected.value = undefined
  balances.value = undefined
  form.location = ''
  form.material = ''
  await refresh()
}, { immediate: true })

async function create() {
  pending.value = true
  try {
    selected.value = (await api(root.value, {method: 'POST', data: {
      ...form, baseline_at: form.baseline_at?.toISOString(),
    }})).data
    empty.value = false
    await refresh()
  } finally { pending.value = false }
}

async function open(id: number) {
  selected.value = (await api(root.value + id + '/')).data
  empty.value = false
}

function addLine() {
  selected.value.lines.push({ dimensions: {}, book: {}, actual: {}, adopted: {}, notes: '' })
}

async function saveLines() {
  selected.value = (await api(root.value + selected.value.id + '/', {method: 'PUT', data: selected.value.lines})).data
}

async function save(review = false) {
  if (pending.value) return
  pending.value = true
  try {
    if (review) {
      const accepted = await ElMessageBox.confirm(
        kind.value === 'opening' ? '确认用本单实盘数启用该仓期初？' : '确认本单实盘数量并生成有差异的调整单？',
        title.value, {type: 'warning'},
      ).then(() => true, () => false)
      if (!accepted) return
    }
    if (edit.value) await saveLines()
    if (!review) return
    selected.value = (await api(root.value + selected.value.id + '/confirm/', {
      method: 'POST', data: {empty: empty.value},
    })).data
    await refresh()
  } catch (error) {
    // 校验原因已由共享请求层展示。保存失败时保留输入，不继续复核。
    if (!isAxiosError(error) || error.response?.status !== 400) throw error
  } finally { pending.value = false }
}

async function importCounts() {
  const file = upload.value?.files?.[0]
  if (!file) return
  const data = new FormData()
  data.append('file', file)
  pending.value = true
  try {
    selected.value = (await api(root.value + selected.value.id + '/excel/', {method: 'POST', data})).data
  } finally {
    pending.value = false
    if (upload.value) upload.value.value = ''
  }
}

async function loadBalances() {
  const {family, warehouse, location, material} = form
  balances.value = (await api(root.value + 'balances/', {params: {family, warehouse, location, material}})).data
}
</script>

<template>
  <section class="inventory">
    <h2>{{ title }}</h2>
    <el-alert v-if="configuration.as_of && !configuration.warehouses.length" type="info" :closable="false"
              title="暂无可选仓库，请先核对仓库注册资料。"/>
    <el-form inline>
      <el-form-item label="仓类">
        <el-select v-model="form.family" style="width: 130px">
          <el-option v-for="option in configuration.families" :key="option.value" v-bind="option"/>
        </el-select>
      </el-form-item>
      <el-form-item label="仓库">
        <el-select v-model="form.warehouse" filterable style="width: 220px">
          <el-option v-for="option in configuration.warehouses" :key="option.old_ware_house_id + option.old_name"
            :value="option.old_ware_house_id" :label="option.old_ware_house_id + ' ' + (option.old_name || '')"/>
        </el-select>
      </el-form-item>
      <el-form-item v-if="kind === 'count'" label="库位"><el-input v-model="form.location" clearable/></el-form-item>
      <el-form-item v-if="kind === 'count'" label="物料"><el-input v-model="form.material" clearable/></el-form-item>
      <el-form-item v-if="can('create')" label="基准时点">
        <el-date-picker v-model="form.baseline_at" type="datetime" :clearable="false"/>
      </el-form-item>
      <el-form-item>
        <el-button v-if="can('create')" type="primary" :disabled="!form.warehouse" :loading="pending" @click="create">新建{{ title }}</el-button>
        <el-button v-if="can('balance')" :disabled="!form.warehouse" @click="loadBalances">查看现存量</el-button>
      </el-form-item>
    </el-form>

    <el-table :data="configuration.documents" border>
      <el-table-column prop="number" label="单号" min-width="190"/>
      <el-table-column label="仓类"><template #default="{row}">{{ configuration.families.find((x: any) => x.value === row.family)?.label }}</template></el-table-column>
      <el-table-column prop="warehouse" label="仓库"/>
      <el-table-column label="基准时点" min-width="165"><template #default="{row}">{{ when(row.baseline_at) }}</template></el-table-column>
      <el-table-column label="状态"><template #default="{row}">{{ row.status === 'confirmed' ? '已复核' : '待复核' }}</template></el-table-column>
      <el-table-column v-if="can('detail')" label="操作" width="90">
        <template #default="{row}"><el-button link type="primary" :disabled="pending" @click="open(row.id)">查看</el-button></template>
      </el-table-column>
    </el-table>

    <template v-if="selected">
      <h3>{{ selected.number }}</h3>
      <p v-if="selected.adjustment">
        <router-link v-if="adjustmentLink" :to="adjustmentLink">查看库存调整单 {{ selected.number }}</router-link>
        <span v-else>库存调整单 {{ selected.number }}</span>
        需在调整单审核后生效。
      </p>
      <p v-if="edit">空白表示未盘，无货填 0。复盘时填写采用数量。</p>
      <div class="actions">
        <el-button v-if="edit" :disabled="pending" @click="addLine">增加账外实物</el-button>
        <el-button v-if="edit" :loading="pending" @click="save()">保存实盘</el-button>
        <el-button v-if="can('template')" @click="download(root + selected.id + '/excel/', selected.number + '.xlsx')">下载盘点 Excel</el-button>
        <el-button v-if="selected.status === 'draft' && can('import')" :loading="pending" @click="upload?.click()">导入实盘 Excel</el-button>
        <input ref="upload" type="file" accept=".xlsx" hidden @change="importCounts"/>
        <el-checkbox v-if="kind === 'opening' && selected.status === 'draft' && !selected.lines.length" v-model="empty">确认空仓</el-checkbox>
        <el-button v-if="selected.status === 'draft' && can('confirm')" type="primary" :loading="pending" @click="save(true)">复核{{ kind === 'opening' ? '并启用' : '' }}</el-button>
      </div>
      <el-table :data="selected.lines" border>
        <el-table-column v-for="field in selected.dimensions" :key="field.name" :label="field.title" min-width="115">
          <template #default="{row}">
            <el-input v-if="edit && !row.id" v-model="row.dimensions[field.name]"/>
            <span v-else>{{ namedMaterial(row.dimensions[field.name], field.name === selected.dimensions[0].name ? row.material_name : undefined) }}</span>
          </template>
        </el-table-column>
        <el-table-column v-for="field in selected.quantities" :key="field.name" :label="field.title">
          <el-table-column align="right" label="账面" min-width="88"><template #default="{row}">{{ row.book[field.name] }}</template></el-table-column>
          <el-table-column align="right" label="实盘" min-width="102">
            <template #default="{row}"><el-input v-if="edit" v-model="row.actual[field.name]" :aria-label="'实盘 ' + field.title" inputmode="decimal"/>
              <span v-else>{{ row.actual[field.name] }}</span></template>
          </el-table-column>
          <el-table-column align="right" label="复盘" min-width="102">
            <template #default="{row}"><el-input v-if="edit" v-model="row.adopted[field.name]" :aria-label="'复盘 ' + field.title" inputmode="decimal"/>
              <span v-else>{{ row.adopted[field.name] }}</span></template>
          </el-table-column>
        </el-table-column>
        <el-table-column label="备注" min-width="180">
          <template #default="{row}"><el-input v-if="edit" v-model="row.notes"/><span v-else>{{ row.notes }}</span></template>
        </el-table-column>
      </el-table>
    </template>

    <el-dialog :model-value="!!balances" title="现存量" width="90%" @close="balances = undefined">
      <template v-if="balances">
        <p>{{ balances.opening_number ? '期初单 ' + balances.opening_number + ' · ' + when(balances.opening_at) : '该仓尚未启用期初，显示现有收发结存' }}</p>
        <el-table :data="balances.rows" border max-height="560">
          <el-table-column v-for="field in balances.dimensions" :key="field.name" :label="field.title" min-width="105">
            <template #default="{row}">{{ namedMaterial(row.dimensions[field.name], field.name === balances.dimensions[0].name ? row.material_name : undefined) }}</template>
          </el-table-column>
          <el-table-column v-for="field in balances.quantities" :key="field.name" :label="field.title" min-width="105">
            <template #default="{row}">{{ row.amounts[field.name] }}</template>
          </el-table-column>
        </el-table>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.inventory { padding: 16px; }
.actions { display: flex; gap: 8px; flex-wrap: wrap; margin: 12px 0; }
.actions .el-button + .el-button { margin-left: 0; }
</style>
