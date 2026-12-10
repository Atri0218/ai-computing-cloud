<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'

import { labelOf, poolApi, POOL_TYPES, userApi } from '@/api'
import PageCard from '@/components/PageCard.vue'

/**
 * 配额分配：一行 = 某客户在某资源池的算力**上限**。
 *
 * 与旧版的区别（这一页曾经是假的）：旧版提交只把 pool.used_gpu 加上去，
 * 客户归属校验完就丢了，于是"谁分了多少"查不到、也没法回收，
 * 而任务提交时还会再扣一次，池子越用越满。
 * 现在分配落一张配额表，池占用只由任务驱动；已用/剩余由后端按任务实时聚合。
 */
const pools = ref([])
const customers = ref([])
const result = ref({ items: [], total: 0, page: 1, page_size: 20 })
const loading = ref(false)
const submitting = ref(false)
const query = reactive({ page: 1, page_size: 20, pool_id: null })

const form = reactive({ pool_id: null, customer_id: null, gpu_limit: 0, cpu_limit: 0, note: '' })

/** 当前选中池的已分配额度，用于提示"还能再分多少" */
const allocated = ref({ gpu: 0, cpu: 0 })

const selectedPool = computed(() => pools.value.find((item) => item.id === form.pool_id) ?? null)
const poolOptionsHint = computed(() => {
  if (!selectedPool.value) return ''
  const { total_gpu: totalGpu, total_cpu: totalCpu } = selectedPool.value
  const gpuLeft = Math.max(0, totalGpu - allocated.value.gpu)
  const cpuLeft = Math.max(0, totalCpu - allocated.value.cpu)
  return `已分配 ${allocated.value.gpu}/${totalGpu} 卡、${allocated.value.cpu}/${totalCpu} 核，还可分配 ${gpuLeft} 卡 / ${cpuLeft} 核`
})

async function loadBase() {
  const [poolPage, customerList] = await Promise.all([
    poolApi.list({ page: 1, page_size: 200, status: 'active' }),
    userApi.customerOptions(),
  ])
  pools.value = poolPage.items
  customers.value = customerList
  // 默认选第一项，省一次"先选池再提交"的空跑
  form.pool_id ??= pools.value[0]?.id ?? null
  form.customer_id ??= customers.value[0]?.id ?? null
}

async function loadQuotas() {
  loading.value = true
  try {
    result.value = await poolApi.quotaList(query)
  } finally {
    loading.value = false
  }
}

/** 整池已分配额度：单独取一次全量配额再累加，避免只统计当前分页而算小 */
async function loadCapacity() {
  if (!form.pool_id) {
    allocated.value = { gpu: 0, cpu: 0 }
    return
  }
  const page = await poolApi.quotaList({ pool_id: form.pool_id, page: 1, page_size: 200 })
  allocated.value = page.items.reduce(
    (acc, item) => ({ gpu: acc.gpu + item.gpu_limit, cpu: acc.cpu + item.cpu_limit }),
    { gpu: 0, cpu: 0 },
  )
}

watch(() => form.pool_id, loadCapacity)

onMounted(async () => {
  await loadBase()
  await Promise.all([loadQuotas(), loadCapacity()])
})

async function refresh() {
  await Promise.all([loadQuotas(), loadCapacity()])
}

async function onSubmit() {
  if (!form.pool_id || !form.customer_id) {
    ElMessage.warning('请选择资源池与客户')
    return
  }
  if (form.gpu_limit === 0 && form.cpu_limit === 0) {
    ElMessage.warning('GPU 与 CPU 上限不能同时为 0')
    return
  }
  submitting.value = true
  try {
    await poolApi.allocateQuota({ ...form, note: form.note || null })
    ElMessage.success('配额已分配')
    form.gpu_limit = 0
    form.cpu_limit = 0
    form.note = ''
    await refresh()
  } finally {
    submitting.value = false
  }
}

// ---------------- 调整 ----------------
const editDialog = ref(false)
const editing = ref(null)
const editForm = reactive({ gpu_limit: 0, cpu_limit: 0, note: '' })

function openEdit(row) {
  editing.value = row
  Object.assign(editForm, {
    gpu_limit: row.gpu_limit,
    cpu_limit: row.cpu_limit,
    note: row.note ?? '',
  })
  editDialog.value = true
}

async function onSubmitEdit() {
  if (editForm.gpu_limit < editing.value.gpu_used || editForm.cpu_limit < editing.value.cpu_used) {
    // 后端也会拦，这里先说清楚是哪一维不够，省一次往返
    ElMessage.warning(
      `上限不能低于已用量（GPU 已用 ${editing.value.gpu_used} 卡 / CPU 已用 ${editing.value.cpu_used} 核）`,
    )
    return
  }
  submitting.value = true
  try {
    await poolApi.updateQuota(editing.value.id, { ...editForm, note: editForm.note || null })
    ElMessage.success('配额已调整')
    editDialog.value = false
    await refresh()
  } finally {
    submitting.value = false
  }
}

async function onRemove(row) {
  try {
    await ElMessageBox.confirm(
      `回收 ${row.customer_name} 在「${row.pool_name}」的配额（${row.gpu_limit} 卡 / ${row.cpu_limit} 核）？` +
        '回收后该客户在此池不再受额度限制，正在排队或运行的任务必须先结单。',
      '回收配额',
      { type: 'warning', confirmButtonText: '确认回收', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await poolApi.removeQuota(row.id)
  ElMessage.success('配额已回收')
  await refresh()
}

function onPoolFilterChange() {
  query.page = 1
  void loadQuotas()
}
</script>

<template>
  <div class="acc-page">
    <PageCard title="配额分配" subtitle="为客户在指定资源池设置算力上限">
      <el-form :model="form" label-width="110px" style="max-width: 520px">
        <el-form-item label="资源池">
          <el-select v-model="form.pool_id" placeholder="选择资源池" style="width: 100%">
            <el-option
              v-for="item in pools"
              :key="item.id"
              :label="`${item.pool_name}（${labelOf(POOL_TYPES, item.pool_type)} · 总量 ${item.total_gpu} 卡 / ${item.total_cpu} 核）`"
              :value="item.id"
            />
          </el-select>
          <div v-if="poolOptionsHint" class="quota__hint">{{ poolOptionsHint }}</div>
        </el-form-item>
        <el-form-item label="客户">
          <el-select v-model="form.customer_id" filterable placeholder="选择客户" style="width: 100%">
            <el-option v-for="item in customers" :key="item.id" :label="item.name" :value="item.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="GPU 上限">
          <el-input-number v-model="form.gpu_limit" :min="0" :max="selectedPool?.total_gpu ?? 0" />
          <span class="quota__unit">卡</span>
        </el-form-item>
        <el-form-item label="CPU 上限">
          <el-input-number v-model="form.cpu_limit" :min="0" :max="selectedPool?.total_cpu ?? 0" />
          <span class="quota__unit">核</span>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="form.note" maxlength="255" placeholder="选填，例如：2026Q4 训练合同" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="submitting" @click="onSubmit">确认分配</el-button>
          <el-button @click="refresh">刷新列表</el-button>
        </el-form-item>
      </el-form>
      <el-alert
        v-if="!pools.length || !customers.length"
        type="warning"
        :closable="false"
        show-icon
        title="缺少可分配对象"
        description="需要先有启用状态的资源池，以及至少一个启用状态的客户账号（可在注册页自助注册）。"
      />
    </PageCard>

    <PageCard title="已分配配额" subtitle="一行代表某客户在某池的算力上限；已用量按任务实时统计">
      <template #extra>
        <el-select
          v-model="query.pool_id"
          clearable
          placeholder="按资源池筛选"
          class="quota__filter"
          @change="onPoolFilterChange"
        >
          <el-option v-for="item in pools" :key="item.id" :label="item.pool_name" :value="item.id" />
        </el-select>
      </template>

      <el-table v-loading="loading" :data="result.items" border stripe>
        <el-table-column prop="pool_name" label="资源池" min-width="180" show-overflow-tooltip />
        <el-table-column prop="customer_name" label="客户" min-width="140" />
        <el-table-column label="GPU（上限 / 已用 / 剩余）" width="210">
          <template #default="{ row }">
            <span class="quota__used">{{ row.gpu_limit }} / {{ row.gpu_used }} / </span>
            <el-tag
              :type="row.gpu_available === 0 ? 'danger' : row.gpu_available < row.gpu_limit ? 'warning' : 'success'"
              size="small"
            >
              {{ row.gpu_available }} 卡
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="CPU（上限 / 已用 / 剩余）" width="210">
          <template #default="{ row }">
            <span class="quota__used">{{ row.cpu_limit }} / {{ row.cpu_used }} / </span>
            <el-tag type="info" size="small">{{ row.cpu_available }} 核</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="note" label="备注" min-width="160" show-overflow-tooltip />
        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openEdit(row)">调整</el-button>
            <el-button link type="danger" @click="onRemove(row)">回收</el-button>
          </template>
        </el-table-column>
        <template #empty>还没有分配过配额，先在上方表单分配一条</template>
      </el-table>

      <el-pagination
        v-model:current-page="query.page"
        v-model:page-size="query.page_size"
        class="quota__pager"
        :total="result.total"
        :page-sizes="[10, 20, 50]"
        layout="total, sizes, prev, pager, next"
        background
        @current-change="loadQuotas"
        @size-change="loadQuotas"
      />
    </PageCard>

    <el-dialog v-model="editDialog" title="调整配额" width="480px">
      <div class="quota__dialog-title">
        {{ editing?.pool_name }} · {{ editing?.customer_name }}
      </div>
      <el-form :model="editForm" label-width="100px">
        <el-form-item label="GPU 上限">
          <el-input-number v-model="editForm.gpu_limit" :min="editing?.gpu_used ?? 0" />
          <span class="quota__unit">卡（已用 {{ editing?.gpu_used ?? 0 }} 卡）</span>
        </el-form-item>
        <el-form-item label="CPU 上限">
          <el-input-number v-model="editForm.cpu_limit" :min="editing?.cpu_used ?? 0" />
          <span class="quota__unit">核（已用 {{ editing?.cpu_used ?? 0 }} 核）</span>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="editForm.note" maxlength="255" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editDialog = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="onSubmitEdit">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.quota__hint {
  margin-top: 4px;
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.quota__unit {
  margin-left: 8px;
  color: var(--acc-text-secondary);
  font-size: 13px;
}

.quota__used {
  color: var(--acc-text-secondary);
}

.quota__filter {
  width: 200px;
}

.quota__pager {
  margin-top: var(--acc-gap-base);
  justify-content: flex-end;
}

.quota__dialog-title {
  margin-bottom: var(--acc-gap-sm);
  color: var(--acc-text-secondary);
}
</style>
