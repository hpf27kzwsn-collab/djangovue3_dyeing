<script setup lang="ts">
defineProps<{lines:any[]; choices:any; depts:any[]; review?:boolean}>()
</script>

<template>
  <div class="oa-stack">
    <el-card v-for="(line,index) in lines" :key="line.id||index" shadow="never">
      <div class="oa-grid">
        <el-form-item label="费用类型" required>
          <el-select v-model="line.expense_type" filterable>
            <el-option v-if="review && line.expense_type_name && !choices.expenses?.some((option:any) => option.id === line.expense_type)"
                       :label="line.expense_type_name" :value="line.expense_type" disabled/>
            <el-option v-for="option in choices.expenses || []" :key="option.id" :label="option.name" :value="option.id"/>
          </el-select>
        </el-form-item>
        <el-form-item label="部门">
          <el-select v-model="line.dept" filterable clearable>
            <el-option v-if="review && line.dept && line.dept_name && !depts.some(dept => dept.id === line.dept)"
                       :value="line.dept" :label="line.dept_name" disabled/>
            <el-option v-for="dept in depts" :key="dept.id" :value="dept.id" :label="dept.name"/>
          </el-select>
        </el-form-item>
        <el-form-item label="申报含税额" required><el-input v-model="line.amount" inputmode="decimal" :disabled="review"/></el-form-item>
        <template v-if="review">
          <el-form-item label="核定含税额"><el-input v-model="line.approved_amount" inputmode="decimal"/></el-form-item>
          <el-form-item label="进项税额"><el-input v-model="line.tax_amount" inputmode="decimal"/></el-form-item>
          <el-form-item label="进项税科目"><el-select filterable v-model="line.tax_account" clearable><el-option v-for="tax in choices.taxes || []" :key="tax.id" :value="tax.id" :label="tax.code+' '+tax.name"/></el-select></el-form-item>
        </template>
        <template v-else>
          <el-form-item label="费用日期"><el-date-picker v-model="line.occur_date" type="date" value-format="YYYY-MM-DD"/></el-form-item>
          <el-form-item label="发票号"><el-input v-model="line.invoice_no" maxlength="80"/></el-form-item>
          <el-form-item label="摘要"><el-input v-model="line.summary" maxlength="160"/></el-form-item>
        </template>
      </div>
      <el-button v-if="!review" text type="danger" @click="lines.splice(index,1)">移除此行</el-button>
    </el-card>
    <el-button v-if="!review" @click="lines.push({})">添加费用明细</el-button>
  </div>
</template>
