<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import {oa} from './client'
const props=defineProps<{data:any;depts:any[];template:number;instance?:number}>()
const options=ref<any>({})
function add(){
  props.data.lines.push({name:'',spec:'',quantity:1,price:'',tax:'0',unit:'台',installation:false})
}
if(!props.data.lines.length)add()
watch(()=>[props.template,props.instance,props.data.book],async ([template,instance,book],_,onCleanup)=>{
  let current=true
  onCleanup(()=>{current=false})
  const result=await oa('equipment/options/',{params:{template,instance,book}})
  if(!current)return
  options.value=result.data
  if(!book&&options.value.books.length===1)props.data.book=options.value.books[0].id
},{immediate:true})
const total=computed(()=>props.data.lines.reduce((sum:number,row:any)=>
  sum+Math.round(row.quantity*Number(row.price)*100)+Math.round(Number(row.tax)*100),0)/100)
</script>
<template>
  <div class="oa-grid">
    <el-form-item label="账套" required><el-select v-model="data.book" @change="data.supplier=undefined">
      <el-option v-for="b in options.books" :key="b.id" :value="b.id" :label="b.name+' · '+b.currency"/>
    </el-select></el-form-item>
    <el-form-item label="设备供应商" required><el-select v-model="data.supplier" filterable>
      <el-option v-for="s in options.suppliers" :key="s.id" :value="s.id" :label="s.code+' '+s.name"/>
    </el-select></el-form-item>
    <el-form-item label="使用部门" required><el-select v-model="data.department" filterable>
      <el-option v-for="d in depts" :key="d.id" :value="d.id" :label="d.name"/>
    </el-select></el-form-item>
    <el-form-item label="合同号"><el-input v-model="data.contract"/></el-form-item>
    <el-form-item label="预计到货日"><el-date-picker v-model="data.expected" type="date" value-format="YYYY-MM-DD"/></el-form-item>
  </div>
  <div v-for="(row,index) in data.lines" :key="index">
    <el-divider content-position="left">设备 {{Number(index)+1}}</el-divider>
    <div class="oa-grid">
      <el-form-item label="设备名称" required><el-input v-model="row.name"/></el-form-item>
      <el-form-item label="型号规格"><el-input v-model="row.spec"/></el-form-item>
      <el-form-item label="单位" required><el-input v-model="row.unit"/></el-form-item>
      <el-form-item label="采购数量" required><el-input-number v-model="row.quantity" :min="1" :precision="0"/></el-form-item>
      <el-form-item label="不含税单价" required><el-input v-model="row.price" inputmode="decimal"/></el-form-item>
      <el-form-item label="预计税额"><el-input v-model="row.tax" inputmode="decimal"/></el-form-item>
      <el-checkbox v-model="row.installation">需安装</el-checkbox>
      <el-button link type="danger" @click="data.lines.splice(index,1)">移除设备</el-button>
    </div>
  </div>
  <div class="page-heading"><el-button @click="add">添加设备</el-button><strong>含税合计 {{total.toFixed(2)}}</strong></div>
</template>
