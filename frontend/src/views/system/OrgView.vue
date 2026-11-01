<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import { labelOf, orgApi, USER_ROLES, userApi } from '@/api'
import PageCard from '@/components/PageCard.vue'
import { formatDateTime } from '@/utils/format'

/**
 * 机构管理：机构档案 + 成员归属。
 *
 * 后端只存档案，成员归属记在 t_user.org_id 上，所以"把人移过来"改的是用户而不是机构。
 * 成员数取接口返回的 member_count（数据库聚合），角色构成与成员名单则由本地用户列表算——
 * 用户一次拉满 200 条，超过这个量本地名单会不全，但 member_count 仍然是准的。
 */
const USER_FETCH_SIZE = 200
const EMPTY_FORM = { org_code: '', name: '', description: '' }

const orgs = ref([])
const users = ref([])
const loading = ref(false)
const keyword = ref('')

const dialogVisible = ref(false)
const editingId = ref(null)
const submitting = ref(false)
const form = reactive({ ...EMPTY_FORM })

const memberDialogVisible = ref(false)
const memberOrgId = ref(null)

const membersByOrg = computed(() => {
  const map = new Map()
  for (const user of users.value) {
    if (user.org_id === null || user.org_id === undefined) continue
    if (!map.has(user.org_id)) map.set(user.org_id, [])
    map.get(user.org_id).push(user)
  }
  return map
})

const memberOrg = computed(() => orgs.value.find((org) => org.id === memberOrgId.value) ?? null)

function membersOf(orgId) {
  return membersByOrg.value.get(orgId) ?? []
}

function rolesOf(orgId) {
  const counts = {}
  for (const user of membersOf(orgId)) counts[user.role] = (counts[user.role] ?? 0) + 1
  return counts
}

async function load() {
  loading.value = true
  try {
    const [orgList, userPage] = await Promise.all([
      orgApi.list(keyword.value ? { keyword: keyword.value } : {}),
      userApi.list({ page: 1, page_size: USER_FETCH_SIZE }),
    ])
    orgs.value = orgList
    users.value = userPage.items
  } finally {
    loading.value = false
  }
}

function openCreate() {
  editingId.value = null
  Object.assign(form, EMPTY_FORM)
  dialogVisible.value = true
}

function openEdit(row) {
  editingId.value = row.id
  Object.assign(form, {
    org_code: row.org_code,
    name: row.name,
    description: row.description ?? '',
  })
  dialogVisible.value = true
}

async function onSubmit() {
  const orgCode = form.org_code.trim()
  const name = form.name.trim()
  const description = form.description.trim()
  if (orgCode.length < 2) {
    ElMessage.warning('机构编码至少 2 位')
    return
  }
  if (name.length < 2) {
    ElMessage.warning('机构名称至少 2 位')
    return
  }

  submitting.value = true
  try {
    // PATCH 不接收 org_code：编码是成员归属的锚点，后端也从 Schema 里省掉了
    if (editingId.value) {
      await orgApi.update(editingId.value, { name, description })
      ElMessage.success('机构已更新')
    } else {
      await orgApi.create({ org_code: orgCode, name, description })
      ElMessage.success('机构已创建')
    }
    dialogVisible.value = false
    await load()
  } finally {
    submitting.value = false
  }
}

function openMembers(row) {
  memberOrgId.value = row.id
  memberDialogVisible.value = true
}

async function onMove(user, orgId) {
  const target = orgId === '' || orgId === undefined ? null : orgId
  await userApi.update(user.id, { org_id: target })
  ElMessage.success(
    target === null
      ? `已把 ${user.real_name || user.username} 移出机构`
      : `已把 ${user.real_name || user.username} 移到「${orgs.value.find((org) => org.id === target)?.name ?? target}」`,
  )
  await load()
}

async function onRemove(row) {
  if (row.member_count > 0) {
    ElMessage.warning(`「${row.name}」下还有 ${row.member_count} 名成员，请先把他们移到其他机构`)
    return
  }
  try {
    await ElMessageBox.confirm(
      `删除机构 ${row.name}（${row.org_code}）？该操作不可恢复。`,
      '删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await orgApi.remove(row.id)
  ElMessage.success('机构已删除')
  await load()
}

onMounted(load)
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="机构管理" subtitle="客户单位与运营机构的档案、成员归属">
      <template #extra>
        <el-input
          v-model="keyword"
          clearable
          placeholder="编码 / 名称 / 说明"
          style="width: 220px"
          @keyup.enter="load"
          @clear="load"
        />
        <el-button type="primary" style="margin-left: 8px" @click="openCreate">新建机构</el-button>
      </template>

      <el-table :data="orgs" border stripe>
        <el-table-column prop="org_code" label="机构编码" min-width="140" />
        <el-table-column prop="name" label="机构名称" min-width="150" />
        <el-table-column label="说明" min-width="200">
          <template #default="{ row }">{{ row.description || '-' }}</template>
        </el-table-column>
        <el-table-column prop="member_count" label="成员数" width="90" />
        <el-table-column label="角色构成" min-width="200">
          <template #default="{ row }">
            <el-tag
              v-for="(count, role) in rolesOf(row.id)"
              :key="role"
              size="small"
              class="org__tag"
            >
              {{ labelOf(USER_ROLES, role) }} × {{ count }}
            </el-tag>
            <span v-if="!membersOf(row.id).length">-</span>
          </template>
        </el-table-column>
        <el-table-column label="成员" min-width="220">
          <template #default="{ row }">
            {{ membersOf(row.id).map((item) => item.real_name || item.username).join('、') || '-' }}
          </template>
        </el-table-column>
        <el-table-column label="创建时间" min-width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="180" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button link type="primary" @click="openMembers(row)">成员</el-button>
            <el-button link type="danger" @click="onRemove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!orgs.length" description="暂无机构" />

      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="机构与成员"
        description="机构下有哪些人由用户的机构字段决定：可在「成员」里把人移到其他机构，也可在「用户管理」里给新建用户选机构。机构编码建后不可改，它是成员归属的锚点。"
        class="org__note"
      />
    </PageCard>

    <el-dialog
      v-model="dialogVisible"
      :title="editingId ? '编辑机构' : '新建机构'"
      width="480px"
      append-to-body
    >
      <el-form :model="form" label-width="90px">
        <el-form-item label="机构编码">
          <el-input
            v-model="form.org_code"
            :disabled="Boolean(editingId)"
            placeholder="如 ORG-ALIYUN，2-64 位"
          />
        </el-form-item>
        <el-form-item label="机构名称">
          <el-input v-model="form.name" placeholder="如 阿里云研科技" />
        </el-form-item>
        <el-form-item label="说明">
          <el-input
            v-model="form.description"
            type="textarea"
            :rows="3"
            maxlength="255"
            show-word-limit
            placeholder="客户单位 / 运营团队"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="onSubmit">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="memberDialogVisible"
      :title="`成员 - ${memberOrg?.name ?? ''}`"
      width="640px"
      append-to-body
    >
      <el-table :data="membersOf(memberOrgId)" border size="small">
        <el-table-column label="姓名" min-width="130">
          <template #default="{ row }">{{ row.real_name || '-' }}</template>
        </el-table-column>
        <el-table-column prop="username" label="登录名" min-width="120" />
        <el-table-column label="角色" width="110">
          <template #default="{ row }">
            <el-tag size="small">{{ labelOf(USER_ROLES, row.role) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="所属机构" min-width="170">
          <template #default="{ row }">
            <el-select
              :model-value="row.org_id"
              size="small"
              clearable
              placeholder="无机构"
              @change="(value) => onMove(row, value)"
            >
              <el-option v-for="org in orgs" :key="org.id" :label="org.name" :value="org.id" />
            </el-select>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!membersOf(memberOrgId).length" description="该机构下暂无成员" />
      <template #footer>
        <el-button @click="memberDialogVisible = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.org__tag {
  margin: 0 var(--acc-gap-sm) var(--acc-gap-sm) 0;
}

.org__note {
  margin-top: var(--acc-gap-base);
}
</style>
