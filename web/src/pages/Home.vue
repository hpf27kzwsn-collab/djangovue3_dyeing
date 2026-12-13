<script setup lang="ts">
import MenuIcon from '../components/MenuIcon.vue'
import DyeThreads from '../components/DyeThreads.vue'
import {computed} from 'vue'
import {useAccount} from '../store'
import {useRouter} from 'vue-router'
import {navigateMenu} from '../navigation'
import {businessMenus,managementMenus,commonKeys,moduleKeys,descendants,preferredEntries} from '../erp-workspace'
import type {Menu} from '../store'
const router=useRouter(),account=useAccount()
const menus=computed(()=>businessMenus(account.menus))
const common=computed(()=>commonKeys.map(key=>menus.value.find(menu=>menu.component_name===key)).filter((menu):menu is Menu=>Boolean(menu)))
const modules=computed(()=>moduleKeys.map(key=>menus.value.find(menu=>menu.component_name===key)).filter((menu):menu is Menu=>Boolean(menu)))
const descriptions:Record<string,string>={oa:'处理审批、费用申请与出纳付款',erp_base:'维护组织、人员、往来单位、物料与业务分类',erp_sales:'办理染整订单、染整报价与客户交付',erp_purchase:'办理采购申请、订单、到货与退回',erp_sampling:'办理打样、对色、配方与色卡流转',erp_technology:'编制工艺路线、标准与生产配方、技术参数',erp_scheduling:'办理工卡、分缸合卡、机台与工序排程',erp_production:'办理现场报工、称料、产量、返修与外协执行',erp_warehouse:'办理坯料、成品、染化料及机物料收发',erp_quality:'办理检验、异常、返修与质量放行'}
function links(module:Menu){
  const pages=descendants(module,menus.value),preferred=preferredEntries[module.component_name]??[]
  const selected=preferred.map(key=>pages.find(menu=>menu.component_name===key)).filter((menu):menu is Menu=>Boolean(menu))
  return selected.length?selected:pages.slice(0,3)
}
const routeKeys=['erp_sales','erp_sampling','erp_technology','erp_scheduling','erp_production','erp_quality','erp_warehouse']
const workflow=computed(()=>routeKeys.map(key=>modules.value.find(item=>item.component_name===key)).filter((item):item is Menu=>!!item))
const ordered=computed(()=>[...workflow.value,...modules.value.filter(item=>!routeKeys.includes(item.component_name))])
const shortcuts=computed(()=>[
  'erp_sales_sourcedyeordermain','erp_production_sourcedyejobsheet','erp_process_swipe',
  'erp_kanban_board','erp_scanning','erp_production_sourcedyestuffweight',
  'erp_warehouse_sourcedyeprodout','oa_workbench',
].map(key=>menus.value.find(item=>!item.is_catalog&&item.component_name===key)).filter((item):item is Menu=>!!item))
</script>

<template>
  <div class="page business-home">
    <header class="home-heading">
      <DyeThreads/>
      <h1>染色业务工作台</h1>
      <p>{{ account.user.name || account.user.username }}，欢迎回来</p>
    </header>
    <section v-if="shortcuts.length">
      <h2>常用业务</h2>
      <div class="work-grid">
        <a v-for="item in shortcuts" :key="item.id" :href="item.web_path" @click.prevent="navigateMenu(item,router)">
          <span class="work-icon"><MenuIcon :name="item.icon" :menu="item"/></span>{{ item.name }}
        </a>
      </div>
    </section>
    <section v-if="ordered.length">
      <h2>业务导航</h2>
      <nav v-if="workflow.length>1" aria-label="业务环节">
        <template v-for="(item,index) in workflow" :key="item.id">
          <span v-if="index" aria-hidden="true">›</span>
          <a v-for="entry in links(item).slice(0,1)" :key="entry.id" :href="entry.web_path"
            @click.prevent="navigateMenu(entry,router)">{{item.name}}</a>
        </template>
      </nav>
      <div class="business-modules">
        <article v-for="item in ordered" :key="item.id">
          <h3><MenuIcon :name="item.icon" :menu="item"/>{{ item.name }}</h3>
          <p>{{ descriptions[item.component_name] }}</p>
          <div class="module-links">
            <a v-for="entry in links(item)" :key="entry.id" :href="entry.web_path"
              @click.prevent="navigateMenu(entry,router)">{{entry.name}}</a>
          </div>
        </article>
      </div>
    </section>
    <section v-if="common.length">
      <h2>常用基础资料</h2>
      <div class="work-grid">
        <a v-for="item in common" :key="item.id" :href="item.web_path" @click.prevent="navigateMenu(item,router)">
          <MenuIcon :name="item.icon" :menu="item"/>{{ item.name }}
        </a>
      </div>
    </section>
    <a v-if="managementMenus(account.menus).length" class="admin-entry" href="/management" @click.prevent="router.push('/management')">
      <MenuIcon name="tabler:settings"/> 系统管理
    </a>
  </div>
</template>

<style scoped>
.business-home {
  gap: 20px;
  font-size: 14px;
}
.home-heading {
  position: relative;
  isolation: isolate;
  background: linear-gradient(110deg, var(--dye-indigo), #27568c);
  color: white;
  padding: 21px 26px;
  border-radius: var(--dye-radius-lg);
  overflow: hidden;
}
.home-heading .dye-threads {
  width: 60%;
  height: 155%;
  bottom: -34%;
  z-index: -1;
  color: var(--dye-thread);
}
h1, h2, h3, p {
  margin: 0;
}
h1 {
  font-size: 23px;
  letter-spacing: .04em;
}
.home-heading p {
  margin-top: 6px;
  color: #dfedff;
}
h2 {
  font-size: 16px;
  margin-bottom: 12px;
}
h3, .work-grid a, .admin-entry {
  display: flex;
  gap: 10px;
  align-items: center;
}
h3 {
  font-size: 15px;
}
.work-grid, .business-modules {
  display: grid;
  gap: 12px;
  grid-template-columns: repeat(auto-fit,minmax(min(100%,260px),1fr));
}
.work-grid {
  grid-template-columns: repeat(4,minmax(0,1fr));
}
article, .work-grid a {
  background: var(--dye-surface);
  border: 1px solid var(--dye-cloth-line);
  box-shadow: var(--dye-shadow-card);
  border-radius: var(--dye-radius);
  padding: 16px;
}
.work-grid a {
  color: var(--dye-ink);
  padding: 12px;
  font-weight: 600;
  overflow-wrap: anywhere;
}
.work-grid a:hover {
  border-color: var(--dye-primary-text);
  color: var(--dye-primary-text);
}
.work-icon {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  flex: none;
  border-radius: var(--dye-radius);
  background: var(--dye-selected-bg);
}
.business-home :deep(svg:not(.dye-threads)) {
  color: var(--dye-primary-text);
  font-size: 20px;
  flex: none;
}
article p {
  margin: 9px 0;
  line-height: 1.65;
  color: var(--dye-ink-2);
  font-size: 13px;
}
.module-links, nav {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 16px;
  line-height: 1.8;
}
nav {
  margin-bottom: 12px;
  color: var(--dye-ink-3);
}
nav a:hover, .module-links a:hover {
  text-decoration: underline;
}
.admin-entry {
  justify-self: start;
  align-self: start;
}
@media (max-width: 900px) {
  .work-grid {
    grid-template-columns: repeat(2,minmax(0,1fr));
    gap: 8px;
  }
  .work-grid a {
    padding: 10px;
    gap: 6px;
  }
  nav {
    display: none;
  }
}
</style>
