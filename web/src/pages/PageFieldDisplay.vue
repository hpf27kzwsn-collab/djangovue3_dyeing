<script setup lang="ts">
import PageHeader from '../components/PageHeader.vue'
import {onMounted, ref} from 'vue'
import {ElMessage} from 'element-plus'
import {countBy} from 'lodash-es'
import {api} from '../api'
import {businessFieldTitle} from '../erp-workspace'
import {sourceFieldTitle} from '../plugins/erp/source-form'
import type {DisplayField, FieldDisplayRule} from '../plugins/erp/field-display'

type FieldOption = Pick<DisplayField, 'key' | 'title'>
type Region = FieldDisplayRule & {page_title: string; region_title: string; fields: FieldOption[]}
const endpoint = '/api/management/page-field-display/'
const regions = ref<Region[]>([])
const loading = ref(true)
const loadFailed = ref(false)
const saving = ref<string>()

function displayOptions(region: Region): FieldOption[] {
  const entity = region.region === 'head' ? region.entry : region.region
  const originalCounts = countBy(region.fields, 'title')
  const fields = region.fields.map(field => ({
    ...field, title: sourceFieldTitle({entity}, field.key, businessFieldTitle(field.title)),
  }))
  const displayCounts = countBy(fields, 'title')
  return fields.map((field, index) => originalCounts[region.fields[index].title] > 1 || displayCounts[field.title] > 1
    ? {...field, title: `${field.title}（${field.key}）`} : field)
}

async function load() {
  loading.value = true
  loadFailed.value = false
  try {
    const {data} = await api<Region[]>(endpoint)
    regions.value = data.map(region => ({...region, fields: displayOptions(region)}))
  } catch {
    loadFailed.value = true
  } finally {
    loading.value = false
  }
}

async function save(region: Region) {
  saving.value = region.region
  try {
    const {entry, mode, region: key, enabled, required_fields} = region
    await api(endpoint, {method: 'PUT', data: {entry, mode, region: key, enabled, required_fields}})
    ElMessage.success('页面字段显示已保存')
  } finally {
    saving.value = undefined
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading" class="page page-field-display">
    <PageHeader title="页面字段显示" description="超级管理员可按页面区域开放字段自选。必须显示的字段始终遵循用户的字段权限。"/>
    <el-alert v-if="loadFailed" title="页面字段配置读取失败" type="error" :closable="false">
      <el-button text @click="load">重试</el-button>
    </el-alert>
    <el-card v-for="region in regions" :key="[region.entry, region.mode, region.region].join('/')"
      :header="region.page_title + ' · ' + region.region_title">
      <el-form label-position="top" :disabled="!!saving">
        <el-form-item label="允许自由勾选">
          <el-switch v-model="region.enabled" aria-label="允许自由勾选" />
        </el-form-item>
        <el-form-item label="必须显示字段">
          <el-select v-model="region.required_fields" placeholder="选择字段" multiple filterable clearable collapse-tags :max-collapse-tags="3">
            <el-option v-for="field in region.fields" :key="field.key" :label="field.title" :value="field.key" />
          </el-select>
        </el-form-item>
        <el-button type="primary" :loading="saving === region.region" @click="save(region)">保存</el-button>
      </el-form>
    </el-card>
  </div>
</template>

<style scoped>
.page-field-display { gap: 12px; }
.page-field-display h1, .page-field-display p { margin: 0; }
.page-field-display .el-select { width: min(100%, 520px); }
</style>
