<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { onMounted, reactive, ref } from 'vue'

import { labelOf, orgApi, USER_ROLES, USER_STATUSES, userApi } from '@/api'
import PageCard from '@/components/PageCard.vue'
import { formatDateTime } from '@/utils/format'

/**
 * 用户管理（系统管理，仅 admin）：
 * 页面级权限由路由 meta.permission 控制，这里不需要再判断按钮权限。
 * 手机号必须 11 位数字、密码至少 8 位——这两条是后端 UserBase/RegisterIn 的校验，
 * 前端先挡住可以避免提交后才收到 422。
 */
const EMPTY_PAGE = { items: [], total: 0, page: 1, page_size: 20 }

const query = reactive({ page: 1, page_size: 20, role: null, status: null, keyword: null })
const result = ref({ ...EMPTY_PAGE })
const loading = ref(false)
const orgs = ref([])

const dialogVisible = ref(false)
const editingId = ref(null)
const submitting = ref(false)
const form = reactive({
  username: '',
  password: '',
  real_name: '',
  role: 'customer',
  org_id: null,
  phone: '',
  status: 'enabled',
})

function openCreate() {
  editingId.value = null
  Object.assign(form, {
    username: '',
    password: '',
    real_name: '',
    role: 'customer',
    org_id: null,
    phone: '',
    status: 'enabled',
  })
  dialogVisible.value = true
}

function openEdit(row) {
  editingId.value = row.id
  Object.assign(form, {
    username: row.username,
    password: '',
    real_name: row.real_name ?? '',
    role: row.role,
    org_id: row.org_id,
    phone: row.phone ?? '',
    status: row.status,
  })
  dialogVisible.value = true
}

async function load() {
  loading.value = true
  try {
    const params = Object.fromEntries(
      Object.entries(query).filter(
        ([, value]) => value !== null && value !== undefined && value !== '',
      ),
    )
    // 机构下拉与列表同一批取：新建/编辑时选的是机构名，落到 org_id 上
    const [page, orgList] = await Promise.all([userApi.list(params), orgApi.list({})])
    result.value = page
    orgs.value = orgList
  } finally {
    loading.value = false
  }
}

function orgName(orgId) {
  if (orgId === null || orgId === undefined) return '-'
  return orgs.value.find((org) => org.id === orgId)?.name ?? String(orgId)
}

function onSearch() {
  query.page = 1
  load()
}

async function onSubmit() {
  if (!editingId.value && form.password.length < 8) {
    ElMessage.warning('密码至少 8 位')
    return
  }
  if (form.phone && !/^\d{11}$/.test(form.phone)) {
    ElMessage.warning('手机号必须是 11 位数字')
    return
  }

  submitting.value = true
  try {
    if (editingId.value) {
      // 改密走注册/重置流程，这里只更新档案字段（UserUpdate 也没有 password）
      await userApi.update(editingId.value, {
        real_name: form.real_name || null,
        role: form.role,
        org_id: form.org_id ?? null,
        phone: form.phone || null,
        status: form.status,
      })
      ElMessage.success('用户已更新')
    } else {
      await userApi.create({
        username: form.username,
        password: form.password,
        real_name: form.real_name || null,
        role: form.role,
        org_id: form.org_id ?? null,
        phone: form.phone || null,
        status: form.status,
      })
      ElMessage.success('用户已创建')
    }
    dialogVisible.value = false
    await load()
  } finally {
    submitting.value = false
  }
}

async function onRemove(row) {
  try {
    await ElMessageBox.confirm(
      `删除用户 ${row.username}？该操作不可恢复，其历史订单仍会保留。`,
      '删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await userApi.remove(row.id)
  ElMessage.success('用户已删除')
  await load()
}

onMounted(load)
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="用户管理" subtitle="平台用户与角色">
      <template #extra>
        <el-input
          v-model="query.keyword"
          clearable
          placeholder="登录名 / 姓名 / 手机号"
          style="width: 200px"
          @keyup.enter="onSearch"
          @clear="onSearch"
        />
        <el-select
          v-model="query.role"
          clearable
          placeholder="角色"
          style="width: 140px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option
            v-for="(label, value) in USER_ROLES"
            :key="value"
            :label="label"
            :value="value"
          />
        </el-select>
        <el-select
          v-model="query.status"
          clearable
          placeholder="状态"
          style="width: 110px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option
            v-for="(label, value) in USER_STATUSES"
            :key="value"
            :label="label"
            :value="value"
          />
        </el-select>
        <el-button type="primary" style="margin-left: 8px" @click="openCreate">新建用户</el-button>
      </template>

      <el-table :data="result.items" border stripe>
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column prop="username" label="登录名" min-width="140" />
        <el-table-column label="姓名" min-width="120">
          <template #default="{ row }">{{ row.real_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="角色" width="130">
          <template #default="{ row }">
            <el-tag :type="row.role === 'admin' ? 'danger' : 'info'" size="small">
              {{ labelOf(USER_ROLES, row.role) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="机构" min-width="150">
          <template #default="{ row }">{{ orgName(row.org_id) }}</template>
        </el-table-column>
        <el-table-column label="手机号" min-width="130">
          <template #default="{ row }">{{ row.phone || '-' }}</template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.status === 'enabled' ? 'success' : 'warning'" size="small">
              {{ labelOf(USER_STATUSES, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" min-width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="130" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button link type="danger" @click="onRemove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="query.page"
        :page-size="query.page_size"
        :total="result.total"
        layout="total, prev, pager, next"
        class="user__pager"
        @current-change="load"
      />
      <el-empty v-if="!result.items.length" description="暂无用户" />
    </PageCard>

    <el-dialog
      v-model="dialogVisible"
      :title="editingId ? '编辑用户' : '新建用户'"
      width="480px"
      append-to-body
    >
      <el-form :model="form" label-width="90px">
        <el-form-item label="登录名">
          <el-input v-model="form.username" :disabled="Boolean(editingId)" placeholder="3-64 位" />
        </el-form-item>
        <el-form-item v-if="!editingId" label="初始密码">
          <el-input v-model="form.password" type="password" show-password placeholder="至少 8 位" />
        </el-form-item>
        <el-form-item label="姓名">
          <el-input v-model="form.real_name" placeholder="姓名 / 企业名称" />
        </el-form-item>
        <el-form-item label="角色">
          <el-select v-model="form.role" style="width: 100%">
            <el-option
              v-for="(label, value) in USER_ROLES"
              :key="value"
              :label="label"
              :value="value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="机构">
          <el-select v-model="form.org_id" clearable placeholder="无机构" style="width: 100%">
            <el-option v-for="org in orgs" :key="org.id" :label="org.name" :value="org.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="手机号">
          <el-input v-model="form.phone" placeholder="11 位数字" />
        </el-form-item>
        <el-form-item label="状态">
          <el-radio-group v-model="form.status">
            <el-radio v-for="(label, value) in USER_STATUSES" :key="value" :value="value">
              {{ label }}
            </el-radio>
          </el-radio-group>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="onSubmit">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.user__pager {
  justify-content: flex-end;
  margin-top: var(--acc-gap-base);
}
</style>
