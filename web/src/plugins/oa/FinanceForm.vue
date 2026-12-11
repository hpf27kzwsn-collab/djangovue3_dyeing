<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import {oa} from './client'
import FinanceLineFields from './FinanceLineFields.vue'

const props=defineProps<{data:any; template:number; kind:string; instance?:number; depts:any[]}>()
const options=ref<any>({})
const expense=computed(()=>props.kind==='expense'||(props.kind==='payment'&&!props.data.partner))
async function load() {
  options.value=(await oa('finance/options/',{params:{template:props.template,instance:props.instance,book:props.data.book}})).data
  if(!props.data.book && options.value.books.length===1) props.data.book=options.value.books[0].id
}
function changeBook(){
  props.data.partner=undefined
  props.data.lines=[]
  props.data.offsets=[]
}
watch(()=>[props.template,props.instance,props.data.book],load,{immediate:true})
</script>

<template>
  <el-form-item label="账套" required>
    <el-select v-model="data.book" @change="changeBook"><el-option v-for="book in options.books || []" :key="book.id" :value="book.id" :label="book.name"/></el-select>
  </el-form-item>
  <template v-if="kind==='payment' && data.book">
    <el-form-item label="供应商"><el-select v-model="data.partner" clearable filterable placeholder="非采购付款可留空">
      <el-option v-for="item in options.partners || []" :key="item.id" :value="item.id" :label="item.code+' '+item.name"/>
    </el-select></el-form-item>
    <el-form-item v-if="!data.partner" label="收款方" required><el-input v-model="data.payee"/></el-form-item>
    <el-form-item label="相关单据或付款依据"><el-input v-model="data.reference"/></el-form-item>
  </template>
  <el-form-item v-if="kind==='loan'||data.partner" label="申请金额" required><el-input v-model="data.amount" inputmode="decimal"/></el-form-item>
  <el-form-item v-if="kind==='loan'" label="预计还款日"><el-date-picker v-model="data.due_date" type="date" value-format="YYYY-MM-DD"/></el-form-item>
  <el-form-item v-if="expense && data.book" label="费用明细">
    <FinanceLineFields :lines="data.lines" :choices="options" :depts="depts" style="width:100%"/>
  </el-form-item>
  <div v-if="kind==='expense' && data.book">
    <h3>冲借款</h3>
    <div v-for="(offset,index) in data.offsets" :key="index" class="oa-actions">
      <el-select v-model="offset.loan" placeholder="选择本人借款" style="width:240px">
        <el-option v-for="loan in options.loans || []" :key="loan.id" :value="loan.id" :label="loan.number+' · 可冲 '+loan.balance"/>
      </el-select>
      <el-input v-model="offset.amount" inputmode="decimal" placeholder="冲借款金额" style="width:140px"/>
      <el-button text type="danger" @click="data.offsets.splice(index,1)">移除</el-button>
    </div>
    <el-button v-if="options.loans?.length" @click="data.offsets.push({})">添加冲借款</el-button>
  </div>
</template>
