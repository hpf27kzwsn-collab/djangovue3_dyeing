<script setup lang="ts">
import StatusBadge from '../../components/StatusBadge.vue'
import {computed, onMounted, ref} from 'vue'
import {useRouter} from 'vue-router'
import {oa, oaTime, onOaReturn, statuses} from './client'
import './oa.css'

const router = useRouter()
const box = ref('todo')
const status = ref('')
const search = ref('')
const dates = ref<string[]>([])
const page = ref(1)
const total = ref(0)
const count = ref(0)
const loading = ref(false)
const rows = ref<any[]>([])
const selectedTemplate = ref('')
const templates = ref<any[]>([])
const tabs = computed(() => [
  ['todo', count.value ? '待我审批（' + count.value + '）' : '待我审批'],
  ['done', '我已审批'], ['mine', '我发起的'], ['cc', '抄送我的'],
])
let sequence = 0

async function load(reset = false) {
  if (reset) page.value = 1
  const current = ++sequence
  loading.value = true
  try {
    const {data} = await oa('instances/', {params: {
      box: box.value, status: status.value, search: search.value, page: page.value,
      from: dates.value?.[0], to: dates.value?.[1], template: selectedTemplate.value,
    }})
    if (current !== sequence) return
    rows.value = data.rows
    total.value = data.total
    count.value = data.counts.todo
  } finally {
    if (current === sequence) loading.value = false
  }
}

onMounted(async () => {
  await Promise.all([load(), oa('templates/available/').then(result => { templates.value = result.data })])
})
onOaReturn(() => load())
</script>

<template>
  <div class="page oa-page">
    <div class="page-heading"><h2>审批工作台</h2><el-button type="primary" @click="router.push('/oa/launch')">发起申请</el-button></div>
    <el-tabs v-model="box" @tab-change="load(true)">
      <el-tab-pane v-for="[key, label] in tabs" :key="key" :name="key" :label="label"/>
    </el-tabs>
    <div class="oa-actions">
      <el-input v-model="search" placeholder="标题或单号" clearable style="width: 190px" @keyup.enter="load(true)" @clear="load(true)"/>
      <el-select v-model="status" aria-label="状态" placeholder="全部状态" clearable style="width: 145px" @change="load(true)">
        <el-option v-for="(label, key) in statuses" :key="key" :label="label" :value="key"/>
      </el-select>
      <el-select filterable v-model="selectedTemplate" aria-label="模板" placeholder="全部模板" clearable style="width: 145px" @change="load(true)">
        <el-option v-for="template in templates" :key="template.id" :label="template.name" :value="template.id"/>
      </el-select>
      <el-date-picker v-model="dates" type="daterange" start-placeholder="开始日期" end-placeholder="结束日期" value-format="YYYY-MM-DD" @change="load(true)"/>
      <el-button @click="load(true)">查询</el-button>
    </div>
    <el-table v-loading="loading" :data="rows" row-key="id" empty-text="暂无审批记录">
      <el-table-column label="申请" min-width="210">
        <template #default="{row}"><router-link :to="'/oa/detail/'+row.id">{{row.title}}</router-link>
          <div class="muted">{{row.number || '草稿'}} · {{row.template}}</div>
          <small v-for="entry in row.summary" :key="entry.label">{{entry.label}} {{String(entry.value)}} </small>
        </template>
      </el-table-column>
      <el-table-column prop="initiator" label="发起人" min-width="90"/>
      <el-table-column label="状态" min-width="132"><template #default="{row}"><StatusBadge domain="approval" :status="row.status" :label="row.status_label"/></template></el-table-column>
      <el-table-column prop="submitted_at" label="提交时间" min-width="175">
        <template #default="{row}">{{oaTime(row.submitted_at)}}</template>
      </el-table-column>
    </el-table>
    <el-pagination v-model:current-page="page" :total="total" layout="prev,pager,next,total" @current-change="load()"/>
  </div>
</template>
