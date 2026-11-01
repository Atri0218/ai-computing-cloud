<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import {
  DEVICE_STATUSES,
  DEVICE_STATUS_TAGS,
  DEVICE_TYPES,
  deviceApi,
  labelOf,
  toOptions,
} from '@/api'
import PageCard from '@/components/PageCard.vue'
import { usePermission } from '@/composables/usePermission'
import { formatDateTime } from '@/utils/format'

/** 设备列表：分页 + 条件筛选，所有请求走 api 层 */
const query = reactive({ page: 1, page_size: 20, keyword: '' })
const result = ref({ items: [], total: 0, page: 1, page_size: 20 })
const loading = ref(false)

const typeOptions = toOptions(DEVICE_TYPES)
const statusOptions = toOptions(DEVICE_STATUSES)

const { has } = usePermission()
const canManage = computed(() => has('device:manage'))

/** 纳管表单：editingId 为空表示新增 */
const dialogVisible = ref(false)
const submitting = ref(false)
const editingId = ref(null)
const form = reactive({
  device_code: '',
  device_type: 'server',
  model: '',
  rack_id: '',
  cpu_cores: 0,
  memory_gb: 0,
  gpu_model: '',
  status: 'idle',
})

const formRef = ref(null)
// 长度门槛抄自后端 schemas/device.py 的 min_length=2：不一致时长编码会跑到后端才 422，
// 报错气泡会叠在对话框上方正好盖住这个输入框
const rules = {
  device_code: [
    { required: true, whitespace: true, message: '请输入设备编码', trigger: 'blur' },
    { min: 2, max: 64, message: '设备编码长度需在 2–64 个字符之间', trigger: 'blur' },
  ],
}

async function load() {
  loading.value = true
  try {
    result.value = await deviceApi.list(query)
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
    device_code: row?.device_code ?? '',
    device_type: row?.device_type ?? 'server',
    model: row?.model ?? '',
    rack_id: row?.rack_id ?? '',
    cpu_cores: row?.cpu_cores ?? 0,
    memory_gb: row?.memory_gb ?? 0,
    gpu_model: row?.gpu_model ?? '',
    status: row?.status ?? 'idle',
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

/** 提交设备纳管/变更（设计文档 3.2：POST /devices） */
async function onSubmit() {
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return
  submitting.value = true
  try {
    if (editingId.value) {
      await deviceApi.update(editingId.value, { ...form, device_code: undefined })
      ElMessage.success('设备已更新')
    } else {
      await deviceApi.create({ ...form })
      ElMessage.success('设备已纳管')
    }
    dialogVisible.value = false
    await load()
  } finally {
    submitting.value = false
  }
}

/** 删除设备：涉及机柜台账，二次确认 */
async function onRemove(row) {
  try {
    await ElMessageBox.confirm(
      `确认删除设备 ${row.device_code}？该设备的历史指标与告警会一并清除。`,
      '删除确认',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await deviceApi.remove(row.id)
  ElMessage.success('设备已删除')
  await load()
}

onMounted(load)
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="设备列表" subtitle="算力设备纳管总览">
      <template #extra>
        <!-- 占位文案写的是后端 /devices keyword 真正命中的四列，写多了是骗人 -->
        <el-input
          v-model="query.keyword"
          clearable
          placeholder="编码 / 型号 / GPU 型号 / 机柜"
          style="width: 220px"
          @keyup.enter="onSearch"
          @clear="onSearch"
        />
        <el-select
          v-model="query.device_type"
          clearable
          placeholder="设备类型"
          style="width: 140px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option v-for="item in typeOptions" :key="item.value" :label="item.label" :value="item.value" />
        </el-select>
        <el-select
          v-model="query.status"
          clearable
          placeholder="运行状态"
          style="width: 140px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option v-for="item in statusOptions" :key="item.value" :label="item.label" :value="item.value" />
        </el-select>
        <el-button v-if="canManage" type="primary" style="margin-left: 8px" @click="onCreate">
          纳管设备
        </el-button>
      </template>

      <el-table :data="result.items" border stripe>
        <el-table-column prop="device_code" label="设备编码" min-width="140" />
        <el-table-column label="类型" width="110">
          <template #default="{ row }">{{ labelOf(DEVICE_TYPES, row.device_type) }}</template>
        </el-table-column>
        <el-table-column prop="model" label="型号" min-width="140" />
        <el-table-column prop="rack_id" label="机柜" width="100" />
        <el-table-column prop="cpu_cores" label="CPU 核数" width="100" />
        <el-table-column prop="memory_gb" label="内存(GB)" width="100" />
        <el-table-column prop="gpu_model" label="GPU 型号" min-width="140" />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="DEVICE_STATUS_TAGS[row.status] ?? 'info'">
              {{ labelOf(DEVICE_STATUSES, row.status) }}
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
        class="device-list__pager"
        @current-change="load"
        @size-change="onSearch"
      />
      <el-empty v-if="!result.items.length" description="暂无设备" />
    </PageCard>

    <el-dialog v-model="dialogVisible" :title="editingId ? '编辑设备' : '纳管设备'" width="520px">
      <el-form ref="formRef" :model="form" :rules="rules" label-width="96px">
        <el-form-item v-if="!editingId" label="设备编码" prop="device_code">
          <el-input
            v-model="form.device_code"
            maxlength="64"
            placeholder="如 SRV-001，提交后自动转大写"
          />
        </el-form-item>
        <el-form-item label="设备类型">
          <el-select v-model="form.device_type" style="width: 100%">
            <el-option v-for="item in typeOptions" :key="item.value" :label="item.label" :value="item.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="型号">
          <el-input v-model="form.model" placeholder="如 PowerEdge R750" />
        </el-form-item>
        <el-form-item label="机柜编号">
          <el-input v-model="form.rack_id" placeholder="如 RACK-A01" />
        </el-form-item>
        <el-form-item label="CPU 核数">
          <el-input-number v-model="form.cpu_cores" :min="0" :max="1024" />
        </el-form-item>
        <el-form-item label="内存(GB)">
          <el-input-number v-model="form.memory_gb" :min="0" :max="65536" />
        </el-form-item>
        <el-form-item label="GPU 型号">
          <el-input v-model="form.gpu_model" placeholder="如 A100-80G，无则留空" />
        </el-form-item>
        <el-form-item label="运行状态">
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
.device-list__pager {
  justify-content: flex-end;
  margin-top: var(--acc-gap-base);
}
</style>
