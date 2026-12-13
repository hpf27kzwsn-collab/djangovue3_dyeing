<script setup lang="ts">
import {onMounted,ref} from 'vue'
import {ElMessage} from 'element-plus'
import {oa} from './client'
import './oa.css'

const lookup=ref<any>({})
const refs=ref<any>({})
const book=ref<number>()
const loan=ref<number>()
const expense=ref<any>({enabled:true})
const employee=ref<any>({})
const department=ref<any>({})

async function load(){
  refs.value=(await oa('settings/finance/',{params:{book:book.value}})).data
  if(!book.value && refs.value.books.length===1){book.value=refs.value.books[0].id;await load()}
  loan.value=refs.value.loan_account
}
async function save(section:string,data:any){
  await oa('settings/finance/',{method:'PUT',data:{section,book:book.value,...data}})
  await load()
  ElMessage.success('已保存配置')
}
function selectedEmployee(user:number){employee.value.aux_item=refs.value.employees.find((row:any)=>row.user_id===user)?.aux_item_id}
function selectedDept(dept:number){department.value.aux_item=refs.value.departments.find((row:any)=>row.dept_id===dept)?.aux_item_id}
onMounted(async()=>{lookup.value=(await oa('lookup/')).data;await load()})
</script>

<template>
  <div class="page oa-page">
    <div class="page-heading"><h2>OA 财务设置</h2></div>
    <div class="oa-actions">
      <el-select filterable v-model="book" placeholder="选择账套" style="width:235px" @change="load">
        <el-option v-for="item in refs.books || []" :key="item.id" :value="item.id" :label="item.name"/>
      </el-select>
    </div>
    <div v-if="book" class="oa-stack">
      <el-card shadow="never">
        <template #header>借款科目</template>
        <div class="oa-actions">
          <el-select v-model="loan" placeholder="已启用职员辅助核算的明细科目" filterable style="width:320px">
            <el-option v-for="item in refs.accounts || []" :key="item.id" :value="item.id" :label="item.code+' '+item.name"/>
          </el-select>
          <el-button :disabled="!loan" @click="save('loan',{account:loan})">保存</el-button>
        </div>
      </el-card>
      <el-card shadow="never">
        <template #header>费用类型</template>
        <el-table :data="refs.expenses || []">
          <el-table-column prop="code" label="编码"/><el-table-column prop="name" label="名称"/>
          <el-table-column label="科目"><template #default="{row}">{{refs.accounts.find((a:any)=>a.id===row.account_id)?.name}}</template></el-table-column>
          <el-table-column label="操作"><template #default="{row}"><el-button link type="primary" @click="expense={...row,account:row.account_id}">编辑</el-button></template></el-table-column>
        </el-table>
        <div class="oa-actions">
          <el-input v-model="expense.code" :disabled="!!expense.id" placeholder="编码" style="width:130px"/>
          <el-input v-model="expense.name" placeholder="费用名称" style="width:155px"/>
          <el-select v-model="expense.account" placeholder="科目" filterable style="width:225px">
            <el-option v-for="item in refs.accounts || []" :key="item.id" :value="item.id" :label="item.code+' '+item.name"/>
          </el-select>
          <el-checkbox v-model="expense.require_dept">部门必填</el-checkbox><el-checkbox v-model="expense.enabled">启用</el-checkbox>
          <el-button @click="save('expenses',expense)">保存</el-button><el-button text @click="expense={enabled:true}">新增</el-button>
        </div>
      </el-card>
      <el-card shadow="never">
        <template #header>职员核算映射</template>
        <div class="oa-actions">
          <el-select v-model="employee.user" placeholder="系统人员" filterable style="width:205px" @change="selectedEmployee">
            <el-option v-for="user in lookup.users || []" :key="user.id" :value="user.id" :label="user.name"/>
          </el-select>
          <el-select v-model="employee.aux_item" placeholder="选择或留空创建职员项目" filterable clearable style="width:250px">
            <el-option v-for="item in (refs.items || []).filter((row:any)=>row.category__code==='employee')" :key="item.id" :value="item.id" :label="item.code+' '+item.name"/>
          </el-select>
          <el-button :disabled="!employee.user" @click="save('employees',employee)">保存映射</el-button>
        </div>
      </el-card>
      <el-card shadow="never">
        <template #header>部门核算映射</template>
        <div class="oa-actions">
          <el-select v-model="department.dept" placeholder="系统部门" filterable style="width:205px" @change="selectedDept">
            <el-option v-for="item in lookup.depts || []" :key="item.id" :value="item.id" :label="item.name"/>
          </el-select>
          <el-select v-model="department.aux_item" placeholder="财务部门项目" filterable style="width:250px">
            <el-option v-for="item in (refs.items || []).filter((row:any)=>row.category__code==='department')" :key="item.id" :value="item.id" :label="item.code+' '+item.name"/>
          </el-select>
          <el-button :disabled="!department.dept || !department.aux_item" @click="save('departments',department)">保存映射</el-button>
        </div>
      </el-card>
    </div>
  </div>
</template>
