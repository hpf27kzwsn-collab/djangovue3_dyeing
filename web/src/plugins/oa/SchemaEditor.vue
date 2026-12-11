<script setup lang="ts">
defineProps<{fields: any[]; dictionaries?: Record<string,any[]>; nested?: boolean}>()
const kinds = [['text','文本'],['textarea','多行文本'],['number','数字'],['money','金额'],['date','日期'],['datetime','时间'],
  ['daterange','日期范围'],['select','下拉选项'],['user','人员'],['dept','部门'],['attachment','附件'],['table','明细'],['erp_ref','ERP 资料']]
</script>

<template>
  <div class="oa-stack">
    <el-card v-for="(field, index) in fields" :key="index" shadow="never">
      <div class="oa-actions">
        <el-input v-model="field.key" placeholder="字段编码" style="width:140px"/>
        <el-input v-model="field.label" placeholder="字段名称" style="width:150px"/>
        <el-select v-model="field.kind" aria-label="字段类型" style="width:125px">
          <el-option v-for="[key, label] in kinds.filter(([key])=>!nested || key!=='table')" :key="key" :value="key" :label="label"/>
        </el-select>
        <el-button text type="danger" @click="fields.splice(index,1)">删除</el-button>
      </div>
      <div class="oa-actions">
        <el-checkbox v-model="field.required">必填</el-checkbox>
        <el-checkbox v-if="!nested" v-model="field.summary">列表摘要</el-checkbox>
        <el-checkbox v-if="!nested && !['table','attachment'].includes(field.kind)" v-model="field.condition">参与条件</el-checkbox>
        <el-checkbox v-if="!nested && ['money','number'].includes(field.kind)" v-model="field.amount">单据金额</el-checkbox>
      </div>
      <div v-if="field.kind==='select'" class="oa-actions">
        <el-select v-model="field.dictionary" clearable filterable placeholder="系统字典" style="width:155px">
          <el-option v-for="key in Object.keys(dictionaries || {})" :key="key" :label="key" :value="key"/>
        </el-select>
        <el-select v-if="!field.dictionary" v-model="field.options" multiple filterable allow-create default-first-option placeholder="输入固定选项后按回车"/>
      </div>
      <div v-if="field.kind==='erp_ref'" class="oa-actions">
        <el-input v-model="field.entity" placeholder="ERP 资源编码" style="width:220px"/>
        <el-input v-model="field.remote_label" placeholder="显示字段" style="width:160px"/>
      </div>
      <SchemaEditor v-if="field.kind==='table'" :fields="field.fields ||= []" :dictionaries="dictionaries" nested/>
    </el-card>
    <el-button @click="fields.push({key:'',label:'',kind:'text'})">添加{{nested?'明细':''}}字段</el-button>
  </div>
</template>
