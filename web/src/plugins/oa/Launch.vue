<script setup lang="ts">
import {computed, onMounted, ref} from 'vue'
import {useRouter} from 'vue-router'
import {oa} from './client'
import './oa.css'

const router = useRouter()
const templates = ref<any[]>([])
const categories = computed(() => [...new Set(templates.value.map(item => item.category))])
const loading = ref(true)
onMounted(async () => {
  try { templates.value = (await oa('templates/available/')).data }
  finally { loading.value = false }
})
</script>

<template>
  <div class="page oa-page" v-loading="loading">
    <div class="page-heading"><h2>发起申请</h2></div>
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
