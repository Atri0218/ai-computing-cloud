<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, ref } from 'vue'

import { labelOf, roleApi, USER_ROLES } from '@/api'
import PageCard from '@/components/PageCard.vue'
import { useUserStore } from '@/stores/user'

/**
 * 角色权限矩阵（可编辑）。
 *
 * 数据全部来自后端：GET /api/v1/roles/permissions 回「码表 + 每个角色的勾选」，
 * 保存按角色整体 PUT /api/v1/roles/{role}/permissions。矩阵存在 t_role_permission 里，
 * 勾完保存就生效，不用改代码、不用重启——这一页就是那个矩阵的编辑界面。
 *
 * 页面上只有"格子能不能勾"是受控的：码表本身（有哪些格）仍由后端代码维护，
 * 每个码都对应真实的接口声明，凭空造一个码没有任何接口会认它。
 */
const loading = ref(false)
const saving = ref(false)
const items = ref([])
const modules = ref([])
const roles = ref([])
const protectedCodes = ref([])
const seeded = ref(true)
/** 勾选状态：`${角色}|${权限码}` -> boolean，是页面上唯一的编辑中状态 */
const grid = ref({})
/** 服务端确认过的同一份状态，用来算哪几列被改过、以及"放弃修改"回滚到什么 */
const saved = ref({})

const userStore = useUserStore()

const cellKey = (role, code) => `${role}|${code}`

/** 按模块分组的行：同一模块只在第一行显示名字，其余行靠 rowspan 合并 */
const rows = computed(() => {
  const order = new Map(modules.value.map((name, index) => [name, index]))
  const sorted = [...items.value].sort(
    (a, b) =>
      (order.get(a.module) ?? 99) - (order.get(b.module) ?? 99) || a.code.localeCompare(b.code)
  )
  const out = []
  let start = 0
  while (start < sorted.length) {
    let end = start
    while (end < sorted.length && sorted[end].module === sorted[start].module) end += 1
    out.push({ ...sorted[start], moduleSpan: end - start })
    for (let index = start + 1; index < end; index += 1) {
      out.push({ ...sorted[index], moduleSpan: 0 })
    }
    start = end
  }
  return out
})

function spanMethod({ row, columnIndex }) {
  if (columnIndex !== 0) return
  return row.moduleSpan > 0 ? { rowspan: row.moduleSpan, colspan: 1 } : { rowspan: 0, colspan: 0 }
}

function codesOf(state, role) {
  return items.value
    .filter((item) => state[cellKey(role, item.code)])
    .map((item) => item.code)
    .sort()
}

const checkedCount = (role) => codesOf(grid.value, role).length

/** 被改过的角色列：只有这些需要在保存时 PUT */
const dirtyRoles = computed(() =>
  roles.value.filter((role) => {
    const current = codesOf(grid.value, role.role).join()
    return current !== codesOf(saved.value, role.role).join()
  })
)

/** 受保护的码只锁管理员那一格：它是用户管理与本页唯一的写入口，摘掉就再也改不回来了 */
function isProtected(role, code) {
  return role === 'admin' && protectedCodes.value.includes(code)
}

function applyMatrix(data) {
  items.value = data.permissions
  modules.value = data.modules
  roles.value = data.roles
  protectedCodes.value = data.protected_codes
  seeded.value = data.seeded
  const next = {}
  for (const role of data.roles) {
    for (const item of data.permissions) {
      next[cellKey(role.role, item.code)] = role.codes.includes(item.code)
    }
  }
  grid.value = next
  saved.value = { ...next }
}

async function load() {
  loading.value = true
  try {
    applyMatrix(await roleApi.matrix())
  } finally {
    loading.value = false
  }
}

function onReset() {
  grid.value = { ...saved.value }
}

async function onSave() {
  const dirty = dirtyRoles.value
  if (!dirty.length) return

  const emptied = dirty.filter((role) => checkedCount(role.role) === 0)
  if (emptied.length) {
    const names = emptied.map((role) => role.label).join('、')
    try {
      await ElMessageBox.confirm(
        `${names} 一个权限码都不留：这些账号登录后没有任何业务页面可用，只能由管理员重新勾选恢复。确认保存？`,
        '确认清空授权',
        { type: 'warning', confirmButtonText: '确认清空', cancelButtonText: '返回修改' }
      )
    } catch {
      return
    }
  }

  saving.value = true
  try {
    for (const role of dirty) {
      await roleApi.replacePermissions(role.role, codesOf(grid.value, role.role))
    }
    ElMessage.success(`已保存 ${dirty.length} 个角色的权限，下一个请求就按新矩阵鉴权`)
    if (dirty.some((role) => role.role === userStore.role)) {
      // 改的是自己这一列：菜单和按钮要跟着新码表走，不然留着已经 403 的入口
      await userStore.fetchProfile()
    }
  } finally {
    // 中途失败时前面几个角色已经落库，一律以服务端返回的状态为准重刷一遍勾选
    await load()
    saving.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="acc-page">
    <PageCard title="角色管理" subtitle="角色与权限码矩阵，勾选后保存即生效">
      <div v-loading="loading" class="role__body">
        <el-descriptions :column="2" border>
          <el-descriptions-item label="当前角色">
            {{ labelOf(USER_ROLES, userStore.role) }}
          </el-descriptions-item>
          <el-descriptions-item label="用户">
            {{ userStore.profile?.username ?? '-' }}
          </el-descriptions-item>
        </el-descriptions>

        <el-alert
          v-if="!seeded"
          type="warning"
          :closable="false"
          show-icon
          title="当前显示的是代码里的默认矩阵"
          description="t_role_permission 还没有数据（迁移未播种）。保存任意一次修改都会先把默认矩阵写进库，再应用这次的勾选。"
          class="role__note"
        />

        <el-table :data="rows" border class="role__matrix" :span-method="spanMethod">
          <el-table-column label="模块" width="110" prop="module" />
          <el-table-column label="权限码" min-width="190">
            <template #default="{ row }">
              <div class="role__code">
                <span>{{ row.label }}</span>
                <code class="role__key">{{ row.code }}</code>
              </div>
            </template>
          </el-table-column>
          <el-table-column
            v-for="role in roles"
            :key="role.role"
            :label="role.label"
            width="130"
            align="center"
          >
            <template #header>
              <div class="role__head">
                <span>{{ role.label }}</span>
                <em class="role__count">{{ checkedCount(role.role) }} 项</em>
              </div>
            </template>
            <template #default="{ row }">
              <el-checkbox
                v-model="grid[`${role.role}|${row.code}`]"
                :disabled="isProtected(role.role, row.code)"
              />
              <span v-if="isProtected(role.role, row.code)" class="role__lock">锁定</span>
            </template>
          </el-table-column>
        </el-table>

        <div class="role__footer">
          <span v-if="dirtyRoles.length" class="role__dirty">
            待保存：{{ dirtyRoles.map((role) => role.label).join('、') }}
          </span>
          <span v-else class="role__clean">没有未保存的修改</span>
          <div>
            <el-button :disabled="!dirtyRoles.length || saving" @click="onReset">放弃修改</el-button>
            <el-button type="primary" :loading="saving" :disabled="!dirtyRoles.length" @click="onSave">
              保存权限
            </el-button>
          </div>
        </div>

        <el-alert
          type="info"
          :closable="false"
          show-icon
          title="勾选即授权，保存后无需重启"
          description="改的是角色，影响的是该角色所有账号的下一个请求；已登录的账号不需要重新登录，但接口鉴权与页面菜单都要刷新一次才读到新码。管理员必须保留「用户管理」这一格，它是本页唯一的写入口。"
          class="role__note"
        />

        <el-alert
          v-if="userStore.role === 'customer'"
          type="info"
          :closable="false"
          show-icon
          title="客户角色为行级隔离"
          description="上表表示能调用哪些接口；账单与任务列表还会由后端 customer_scope 强制只返回本账号数据。"
          class="role__note"
        />
      </div>
    </PageCard>
  </div>
</template>

<style scoped>
.role__body {
  display: flex;
  flex-direction: column;
  gap: var(--acc-gap-base);
}

.role__matrix {
  margin-top: 0;
}

.role__code {
  display: flex;
  flex-direction: column;
}

.role__key {
  color: var(--acc-text-secondary);
  font-size: 12px;
}

.role__head {
  display: flex;
  flex-direction: column;
}

.role__count {
  color: var(--acc-text-secondary);
  font-size: 12px;
  font-style: normal;
}

.role__lock {
  margin-left: 4px;
  color: var(--acc-text-secondary);
  font-size: 12px;
}

.role__footer {
  align-items: center;
  display: flex;
  justify-content: space-between;
}

.role__dirty {
  color: var(--acc-color-warning);
}

.role__clean {
  color: var(--acc-text-secondary);
}

.role__note {
  margin-top: 0;
}
</style>
