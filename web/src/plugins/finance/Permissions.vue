<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../../api'
import { useAccount } from '../../store'

type AccessRole = { code: string; name: string; permissions: string[]; cash_account_ids: number[] | null }
type User = { id: number; name: string; username: string; dept__name?: string; user_active?: boolean }
type Member = User & { role: string; is_active: boolean }
type Action = { code: string; group: string; name: string }

const root = '/api/plugins/finance/', session = useAccount()
const tab = ref('members'), roles = ref<AccessRole[]>([]), members = ref<Member[]>([])
const available = ref<Action[]>([]), templates = ref<Omit<AccessRole, 'code'>[]>([])
const cash = ref<{ id: number; name: string; code: string }[]>([])
const editingRole = ref<AccessRole>(), editingMember = ref<{ id?: number; role: string; is_active: boolean }>()
const editCode = ref(''), roleReason = ref(''), memberReason = ref(''), users = ref<User[]>([])
const busy = ref(false)
const groups = computed(() => {
  const result = new Map<string, Action[]>()
  for (const action of available.value) {
    const group = result.get(action.group)
    if (group) group.push(action)
    else result.set(action.group, [action])
  }
  return result
})
const activeRoles = computed(() => new Map(roles.value.map(role => [role.code, role.name])))

async function load() {
  const [roleReply, memberReply] = await Promise.all([api(root + 'roles/'), api<Member[]>(root + 'members/')])
  roles.value = roleReply.data.roles
  available.value = roleReply.data.actions
  templates.value = roleReply.data.templates
  cash.value = roleReply.data.cash_accounts
  members.value = memberReply.data
}
function roleEditor(role?: AccessRole) {
  editCode.value = role?.code || ''
  roleReason.value = ''
  editingRole.value = role ? { ...role, permissions: [...role.permissions] } :
    { code: '', name: '', permissions: [], cash_account_ids: [] }
}
function allCash(value: unknown) {
  if (editingRole.value) editingRole.value.cash_account_ids = value ? null : []
}
function templateAt(index: number) {
  const template = templates.value[index]
  if (template && editingRole.value) Object.assign(editingRole.value, { ...template, permissions: [...template.permissions] })
}
async function saveRole() {
  if (!editingRole.value || !roleReason.value.trim()) return
  busy.value = true
  try {
    await api(root + 'roles/' + (editCode.value ? editCode.value + '/' : ''), {
      method: editCode.value ? 'PUT' : 'POST',
      data: { ...editingRole.value, reason: roleReason.value },
    })
    editingRole.value = undefined
    ElMessage.success('角色已保存')
    await session.load()
    if (session.can('finance_permissions:manage')) await load()
  } finally { busy.value = false }
}
async function removeRole(role: AccessRole) {
  let reason: string
  try {
    reason = (await ElMessageBox.prompt('请输入删除原因', '删除角色', {
      inputValidator: value => !!value?.trim() || '请填写原因',
    })).value
  } catch { return }
  await api(root + 'roles/' + role.code + '/', { method: 'DELETE', data: { reason } })
  await load()
}
function memberEditor(member?: Member) {
  editingMember.value = { id: member?.id, role: member?.role || '', is_active: member?.is_active ?? true }
  memberReason.value = ''
  users.value = member ? [member] : []
}
async function searchUsers(search: string) {
  if (search.trim()) users.value = (await api<User[]>(root + 'members/', { params: { search } })).data
}
async function saveMember() {
  if (!editingMember.value?.id || !editingMember.value.role || !memberReason.value.trim()) return
  busy.value = true
  try {
    const { id, ...member } = editingMember.value
    await api(root + 'members/' + id + '/', { method: 'PUT', data: { ...member, reason: memberReason.value } })
    editingMember.value = undefined
    ElMessage.success('账套成员已保存')
    await session.load()
    if (session.can('finance_permissions:manage')) await load()
  } finally { busy.value = false }
}
onMounted(load)
</script>

<template>
  <section class="finance-permissions">
    <h2>财务权限</h2>
    <el-tabs v-model="tab">
      <el-tab-pane label="账套成员" name="members">
        <el-button type="primary" @click="memberEditor()">授权用户</el-button>
        <el-table :data="members">
          <el-table-column prop="name" label="姓名"/>
          <el-table-column prop="username" label="账号"/>
          <el-table-column prop="dept__name" label="部门"/>
          <el-table-column label="角色"><template #default="{ row }">{{ activeRoles.get(row.role) }}</template></el-table-column>
          <el-table-column label="状态"><template #default="{ row }">{{ row.is_active && row.user_active ? '启用' : '停用' }}</template></el-table-column>
          <el-table-column label="操作"><template #default="{ row }"><el-button link @click="memberEditor(row)">调整授权</el-button></template></el-table-column>
        </el-table>
      </el-tab-pane>
      <el-tab-pane label="财务角色" name="roles">
        <el-button type="primary" @click="roleEditor()">新增角色</el-button>
        <el-table :data="roles">
          <el-table-column prop="code" label="编码"/>
          <el-table-column prop="name" label="角色"/>
          <el-table-column label="授权动作"><template #default="{ row }">{{ row.permissions.length }}</template></el-table-column>
          <el-table-column label="资金账户"><template #default="{ row }">{{ row.cash_account_ids === null ? '全部' : row.cash_account_ids.length }}</template></el-table-column>
          <el-table-column label="操作"><template #default="{ row }">
            <el-button link @click="roleEditor(row)">编辑</el-button>
            <el-button link type="danger" :disabled="members.some(member => member.role === row.code)" @click="removeRole(row)">删除</el-button>
          </template></el-table-column>
        </el-table>
      </el-tab-pane>
    </el-tabs>
    <el-dialog :model-value="!!editingRole" :title="editCode ? '编辑角色' : '新增角色'" width="min(850px, 94vw)" @close="editingRole = undefined">
      <el-form v-if="editingRole" label-position="top">
        <el-form-item v-if="!editCode" label="从模板开始">
          <el-select placeholder="选择模板" @change="templateAt">
            <el-option v-for="(item, index) in templates" :key="item.name" :label="item.name" :value="index"/>
          </el-select>
        </el-form-item>
        <el-form-item label="角色编码"><el-input v-model="editingRole.code" :disabled="!!editCode" maxlength="64"/></el-form-item>
        <el-form-item label="名称"><el-input v-model="editingRole.name" maxlength="80"/></el-form-item>
        <el-form-item label="资金账户">
          <el-checkbox :model-value="editingRole.cash_account_ids === null"
                       @change="allCash">账套内全部资金账户</el-checkbox>
          <el-select v-if="editingRole.cash_account_ids !== null" v-model="editingRole.cash_account_ids" multiple filterable placeholder="选择可访问的账户">
            <el-option v-for="item in cash" :key="item.id" :value="item.id" :label="item.code + ' ' + item.name"/>
          </el-select>
        </el-form-item>
        <el-form-item label="财务操作权限">
          <el-checkbox-group v-model="editingRole.permissions" class="action-list">
            <div v-for="[group, actions] in groups" :key="group">
              <strong>{{ group }}</strong>
              <div><el-checkbox v-for="action in actions" :key="action.code" :value="action.code">{{ action.name }}</el-checkbox></div>
            </div>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item label="变更原因"><el-input v-model="roleReason" maxlength="255"/></el-form-item>
      </el-form>
      <template #footer><el-button type="primary" :loading="busy" :disabled="!editingRole?.code || !editingRole?.name || !roleReason.trim()" @click="saveRole">保存角色</el-button></template>
    </el-dialog>
    <el-dialog :model-value="!!editingMember" title="账套成员授权" width="min(500px, 94vw)" @close="editingMember = undefined">
      <el-form v-if="editingMember" label-position="top">
        <el-form-item label="ERP 用户">
          <el-select v-model="editingMember.id" remote filterable :remote-method="searchUsers" placeholder="输入姓名或账号" :disabled="members.some(member => member.id === editingMember?.id)">
            <el-option v-for="user in users" :key="user.id" :value="user.id" :label="user.name + ' (' + user.username + ')'"/>
          </el-select>
        </el-form-item>
        <el-form-item label="财务角色">
          <el-select filterable v-model="editingMember.role"><el-option v-for="role in roles" :key="role.code" :value="role.code" :label="role.name"/></el-select>
        </el-form-item>
        <el-form-item label="访问状态"><el-switch v-model="editingMember.is_active" active-text="启用" inactive-text="停用"/></el-form-item>
        <el-form-item label="变更原因"><el-input v-model="memberReason" maxlength="255"/></el-form-item>
      </el-form>
      <template #footer><el-button type="primary" :loading="busy" :disabled="!editingMember?.id || !editingMember?.role || !memberReason.trim()" @click="saveMember">保存授权</el-button></template>
    </el-dialog>
  </section>
</template>

<style scoped>
.finance-permissions { padding: 16px; font-variant-numeric: tabular-nums; }
.finance-permissions .el-table { margin-top: 12px; }
.finance-permissions .el-select { width: 100%; }
.action-list { max-height: 340px; width: 100%; overflow: auto; }
.action-list > div { margin-bottom: 8px; }
</style>
