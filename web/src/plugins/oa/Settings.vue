<script setup lang="ts">
import {onMounted, ref} from 'vue'
import {ElMessage} from 'element-plus'
import {oa} from './client'
import './oa.css'

const lookup = ref<any>({})
const assignment = ref<Record<number, number | null>>({})
onMounted(async () => {
  const [available, leaders] = await Promise.all([oa('lookup/'), oa('settings/dept-leaders/')])
  lookup.value = available.data
  assignment.value = Object.fromEntries(leaders.data.map((item: any) => [item.dept_id,item.leader_id]))
})
async function save(dept: number) {
  await oa('settings/dept-leaders/', {method: 'PUT', data: {dept, leader: assignment.value[dept] ?? null}})
  ElMessage.success('已保存负责人')
}
</script>

<template>
  <div class="page oa-page">
    <h2>部门负责人</h2>
    <el-table :data="lookup.depts || []" row-key="id" empty-text="暂无部门">
      <el-table-column prop="name" label="部门"/>
      <el-table-column label="负责人" min-width="220">
        <template #default="{row}">
          <el-select v-model="assignment[row.id]" clearable filterable placeholder="选择负责人">
            <el-option v-for="user in lookup.users" :key="user.id" :label="user.name" :value="user.id"/>
          </el-select>
        </template>
      </el-table-column>
      <el-table-column width="85"><template #default="{row}"><el-button link type="primary" @click="save(row.id)">保存</el-button></template></el-table-column>
    </el-table>
  </div>
</template>
