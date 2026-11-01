<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'

import {
  labelOf,
  POOL_STATUSES,
  POOL_TYPES,
  poolApi,
  toOptions,
} from '@/api'
import PageCard from '@/components/PageCard.vue'
import { usePermission } from '@/composables/usePermission'
import { formatDateTime, formatPercent } from '@/utils/format'

/**
 * 资源池列表：走设计文档 3.2 的 GET /pools（分页台账）。
 * 之前这一页调的是 /pools/utilization，那份响应只有 pool_id/pool_name/两个利用率，
 * 所以池编码、类型、总量列全是空白——利用率接口不能当台账用。
 */
const query = reactive({ page: 1, page_size: 20, keyword: '' })
const result = ref({ items: [], total: 0, page: 1, page_size: 20 })
const loading = ref(false)

const typeOptions = toOptions(POOL_TYPES)
const statusOptions = toOptions(POOL_STATUSES)

const { has } = usePermission()
const canManage = computed(() => has('pool:manage'))

const dialogVisible = ref(false)
const submitting = ref(false)
const editingId = ref(null)
const form = reactive({
  pool_code: '',
  pool_name: '',
  pool_type: 'gpu',
  total_gpu: 0,
  total_cpu: 0,
  status: 'active',
})

/**
 * 池类型决定哪一维总量可维护：GPU 池与 CPU 池是单维池，只有混合池两种算力都卖，
 * 这条绑定在服务端同样成立（POST 带矛盾总量 422，PATCH 按合并结果校验）。
 *
 * 只有新建时锁输入框：那时清零不会碰任何已有数据，而且能少填一个 0。
 * 编辑态不锁——锁了就死：把混合池改成 GPU 池必须亲手把 CPU 总量清零（有占用时服务端
 * 本来也会先 409 拦住），而字段禁用就等于让人无法提交一个合法结果；上一版在这里静默
 * 清零，结果既触发"两维不能同时为 0"，输入框又还挂着旧数字，看着像没生效。
 */
const gpuLocked = computed(() => !editingId.value && form.pool_type === 'cpu')
const cpuLocked = computed(() => !editingId.value && form.pool_type === 'gpu')

watch(
  () => form.pool_type,
  (type) => {
    if (editingId.value) return
    if (type === 'gpu') form.total_cpu = 0
    if (type === 'cpu') form.total_gpu = 0
  },
)

async function load() {
  loading.value = true
  try {
    result.value = await poolApi.list(query)
  } finally {
    loading.value = false
  }
}

function onSearch() {
  query.page = 1
  void load()
}

function resetForm(row) {
  Object.assign(form, {
    pool_code: row?.pool_code ?? '',
    pool_name: row?.pool_name ?? '',
    pool_type: row?.pool_type ?? 'gpu',
    total_gpu: row?.total_gpu ?? 0,
    total_cpu: row?.total_cpu ?? 0,
    status: row?.status ?? 'active',
  })
}

function onCreate() {
  editingId.value = null
  resetForm(null)
  dialogVisible.value = true
}

function onEdit(row) {
  editingId.value = row.id
  resetForm(row)
  dialogVisible.value = true
}

/** 设计文档 3.2：POST /pools */
async function onSubmit() {
  if (!form.pool_code.trim() || !form.pool_name.trim()) {
    ElMessage.warning('池编码与池名称必填')
    return
  }
  if (!form.total_gpu && !form.total_cpu) {
    ElMessage.warning('GPU 与 CPU 总量不能同时为 0')
    return
  }
  submitting.value = true
  try {
    if (editingId.value) {
      await poolApi.update(editingId.value, {
        pool_name: form.pool_name,
        pool_type: form.pool_type,
        total_gpu: form.total_gpu,
        total_cpu: form.total_cpu,
        status: form.status,
      })
      ElMessage.success('资源池已更新')
    } else {
      await poolApi.create({ ...form })
      ElMessage.success('资源池已创建')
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
      `确认删除资源池 ${row.pool_name}？池内若仍有排队任务，后端会拒绝删除。`,
      '删除确认',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await poolApi.remove(row.id)
  ElMessage.success('资源池已删除')
  await load()
}

onMounted(load)
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="资源池列表" subtitle="GPU / CPU 总量与占用">
      <template #extra>
        <el-input
          v-model="query.keyword"
          clearable
          placeholder="池编码 / 池名称"
          style="width: 200px"
          @keyup.enter="onSearch"
          @clear="onSearch"
        />
        <el-select
          v-model="query.pool_type"
          clearable
          placeholder="池类型"
          style="width: 140px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option v-for="item in typeOptions" :key="item.value" :label="item.label" :value="item.value" />
        </el-select>
        <el-select
          v-model="query.status"
          clearable
          placeholder="状态"
          style="width: 140px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option v-for="item in statusOptions" :key="item.value" :label="item.label" :value="item.value" />
        </el-select>
        <el-button v-if="canManage" type="primary" style="margin-left: 8px" @click="onCreate">
          新建资源池
        </el-button>
      </template>

      <el-table :data="result.items" border stripe>
        <el-table-column prop="pool_code" label="池编码" min-width="130" />
        <el-table-column prop="pool_name" label="池名称" min-width="160" />
        <el-table-column label="类型" width="110">
          <template #default="{ row }">{{ labelOf(POOL_TYPES, row.pool_type) }}</template>
        </el-table-column>
        <el-table-column label="GPU" min-width="200">
          <template #default="{ row }">
            <span>{{ row.used_gpu }} / {{ row.total_gpu }}</span>
            <el-progress :percentage="Number(row.gpu_usage_rate)" :show-text="false" />
          </template>
        </el-table-column>
        <el-table-column label="CPU(核)" min-width="200">
          <template #default="{ row }">
            <span>{{ row.used_cpu }} / {{ row.total_cpu }}</span>
            <el-progress
              :percentage="Number(row.cpu_usage_rate)"
              status="success"
              :show-text="false"
            />
          </template>
        </el-table-column>
        <el-table-column label="GPU 利用率" min-width="110">
          <template #default="{ row }">{{ formatPercent(row.gpu_usage_rate) }}</template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="row.status === 'active' ? 'success' : 'info'">
              {{ labelOf(POOL_STATUSES, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" min-width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column v-if="canManage" label="操作" width="130" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="onEdit(row)">编辑</el-button>
            <el-button link type="danger" @click="onRemove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="query.page"
        v-model:page-size="query.page_size"
        :total="result.total"
        layout="total, sizes, prev, pager, next"
        class="pool__pager"
        @current-change="load"
        @size-change="onSearch"
      />
      <el-empty v-if="!result.items.length" description="暂无资源池" />
    </PageCard>

    <el-dialog v-model="dialogVisible" :title="editingId ? '编辑资源池' : '新建资源池'" width="480px">
      <el-form :model="form" label-width="96px">
        <el-form-item v-if="!editingId" label="池编码">
          <el-input v-model="form.pool_code" placeholder="如 POOL-GPU-A" />
        </el-form-item>
        <el-form-item label="池名称">
          <el-input v-model="form.pool_name" placeholder="如 A 区 GPU 池" />
        </el-form-item>
        <el-form-item label="池类型">
          <el-select v-model="form.pool_type" style="width: 100%">
            <el-option v-for="item in typeOptions" :key="item.value" :label="item.label" :value="item.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="GPU 总量">
          <el-input-number v-model="form.total_gpu" :min="0" :max="100000" :disabled="gpuLocked" />
          <span v-if="gpuLocked" class="pool__hint">
            CPU 池不提供 GPU 算力，已锁为 0；两种都要请选混合池
          </span>
        </el-form-item>
        <el-form-item label="CPU 总量">
          <el-input-number v-model="form.total_cpu" :min="0" :max="1000000" :disabled="cpuLocked" />
          <span v-if="cpuLocked" class="pool__hint">
            GPU 池不提供 CPU 算力，已锁为 0；两种都要请选混合池
          </span>
          <span v-else-if="editingId && form.pool_type !== 'hybrid'" class="pool__hint">
            {{
              form.pool_type === 'gpu'
                ? '要把这个池改成 CPU 池，得把 GPU 总量填成 0；有占用时服务端会先拦住改类型'
                : 'CPU 池的 GPU 总量必须是 0；要同时提供两种算力请把类型改成混合池'
            }}
          </span>
        </el-form-item>
        <el-form-item label="状态">
          <el-select v-model="form.status" style="width: 100%">
            <el-option v-for="item in statusOptions" :key="item.value" :label="item.label" :value="item.value" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="onSubmit">提交</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.pool__pager {
  justify-content: flex-end;
  margin-top: var(--acc-gap-base);
}
.pool__hint {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  margin-left: var(--acc-gap-base);
}
</style>
