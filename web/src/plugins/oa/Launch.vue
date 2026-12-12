<script setup lang="ts">
import {computed, onMounted, ref} from 'vue'
import {useRouter} from 'vue-router'
import EquipmentDetail from './EquipmentDetail.vue'
import {oa} from './client'
import './oa.css'

const router = useRouter()
const templates = ref<any[]>([])
const categories = computed(() => [...new Set(templates.value.map(item => item.category))])
const loading = ref(true)
const showOrders = ref(false)
const query = ref({search:'',stage:'',page:1})
const orders = ref<any>({rows:[],total:0})
async function refresh(reset=false) {
  if(reset)query.value.page=1
  orders.value=(await oa('equipment/',{params:query.value})).data
}
onMounted(async () => {
  try { templates.value = (await oa('templates/available/')).data }
  finally { loading.value = false }
})
</script>

<template>
  <div class="page oa-page" v-loading="loading">
    <div class="page-heading"><h2>发起申请</h2>
      <el-button @click="showOrders=true;refresh(true)">设备验收与财务确认</el-button>
    </div>
    <el-drawer v-model="showOrders" title="设备验收与财务确认" size="min(980px,96vw)">
      <div class="oa-actions">
        <el-select v-model="query.stage" style="width:155px" @change="refresh(true)">
          <el-option value="" label="全部已批采购"/><el-option value="remaining" label="待验收"/><el-option value="submitted" label="待财务确认"/>
        </el-select>
        <el-input v-model="query.search" style="width:220px" placeholder="采购单号或设备名称" @keyup.enter="refresh(true)"/>
        <el-button @click="refresh(true)">查询</el-button>
      </div>
      <el-empty v-if="!orders.total" description="暂无可办理的设备采购"/>
      <EquipmentDetail v-for="order in orders.rows" :key="order.id" :order="order" @change="refresh()"/>
      <el-pagination v-model:current-page="query.page" :total="orders.total" layout="prev,pager,next,total" @current-change="refresh()"/>
    </el-drawer>
    <el-empty v-if="!loading && !templates.length" description="暂无可发起的流程"/>
    <section v-for="category in categories" :key="category">
      <h3>{{category}}</h3>
      <div class="oa-grid">
        <el-card v-for="item in templates.filter(row => row.category===category)" :key="item.id" shadow="never">
          <div class="page-heading"><strong>{{item.name}}</strong>
            <el-button link type="primary" @click="router.push('/oa/apply/'+item.id)">发起</el-button>
          </div>
        </el-card>
      </div>
    </section>
  </div>
</template>
