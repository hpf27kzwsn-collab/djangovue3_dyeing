<script setup lang="ts">
import {ref} from 'vue'
import {api} from '../../api'
const props=defineProps<{path:string;id:number}>()
const result=ref<any>(),busy=ref(false),visible=ref(false)
async function show(){
  busy.value=true
  const id=props.id
  try{
    const {data}=await api(props.path,{params:{history:id}})
    if(id===props.id){result.value=data;visible.value=true}
  }finally{busy.value=false}
}
</script>
<template>
  <el-button link type="primary" :loading="busy" @click="show">核销明细</el-button>
  <el-dialog append-to-body v-model="visible" title="核销与后续处理" width="min(860px,96vw)">
    <el-empty v-if="!result?.groups?.length" :description="result?.notice||'暂无可查看的核销记录'"/>
    <section v-for="(group,i) in result?.groups" :key="i">
      <h4>{{ group.date }} · {{group.partner}} {{group.reference}} · {{group.status}}</h4>
      <p>原金额 {{group.amount}}　原预收／预付 {{group.advance}}　<span v-if="group.remaining!=null">当前可抵 {{group.remaining}}</span></p>
      <el-table :data="group.items" border empty-text="没有分配明细">
        <el-table-column label="办理日期" prop="date" width="112"/>
        <el-table-column label="业务" prop="action" width="95"/>
        <el-table-column label="依据" min-width="200"><template #default="{row}">{{row.reference}}　{{row.source}}</template></el-table-column>
        <el-table-column label="发生额" align="right" prop="amount" width="120"/>
        <el-table-column label="状态" prop="status" width="90"/>
      </el-table>
    </section>
  </el-dialog>
</template>
