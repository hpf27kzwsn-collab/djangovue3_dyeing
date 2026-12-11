<script setup lang="ts">
import OaFileUpload from './OaFileUpload.vue'
import RemoteSelect from '../../components/RemoteSelect.vue'

defineProps<{fields: any[]; data: Record<string, any>; lookup: any; attachments?: {id: number; name: string}[]}>()
</script>

<template>
  <div class="oa-fields">
    <el-form-item v-for="field in fields" :key="field.key" :label="field.label" :required="field.required">
      <el-input v-if="['text','textarea','money','number'].includes(field.kind)" v-model="data[field.key]"
                :type="field.kind==='textarea'?'textarea':'text'" :inputmode="['money','number'].includes(field.kind)?'decimal':undefined"/>
      <el-date-picker v-else-if="['date','datetime','daterange'].includes(field.kind)" v-model="data[field.key]" :type="field.kind"
                      :value-format="field.kind==='datetime'?'YYYY-MM-DDTHH:mm:ss':'YYYY-MM-DD'" start-placeholder="开始" end-placeholder="结束"/>
      <el-select v-else-if="field.kind==='select'" v-model="data[field.key]" clearable>
        <el-option v-for="entry in (field.dictionary ? lookup.dictionaries?.[field.dictionary] : field.options) || []" :key="entry.value??entry" :label="entry.label??entry" :value="entry.value??entry"/>
      </el-select>
      <el-select v-else-if="['user','dept'].includes(field.kind)" v-model="data[field.key]" filterable clearable>
        <el-option v-for="entry in lookup[field.kind==='user'?'users':'depts']" :key="entry.id" :label="entry.name" :value="entry.id"/>
      </el-select>
      <RemoteSelect v-else-if="field.kind==='erp_ref'" v-model="data[field.key]" :entity="field.entity" :label="field.remote_label || 'name'"/>
      <OaFileUpload v-else-if="field.kind==='attachment'" v-model="data[field.key]" :existing="attachments"/>
      <div v-else-if="field.kind==='table'" class="oa-stack" style="width:100%">
        <el-card v-for="(row, index) in (data[field.key] || [])" :key="index" shadow="never">
          <FormFields :fields="field.fields || []" :data="row" :lookup="lookup" :attachments="attachments"/>
          <el-button text type="danger" @click="data[field.key].splice(index,1)">删除此行</el-button>
        </el-card>
        <el-button @click="(data[field.key] ||= []).push({})">添加明细</el-button>
      </div>
    </el-form-item>
  </div>
</template>
