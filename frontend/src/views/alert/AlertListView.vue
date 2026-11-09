<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import {
  ALERT_LEVELS,
  ALERT_STATUSES,
  ALERT_TYPES,
  REPORT_STATUSES,
  REPORT_STATUS_TAGS,
  alertApi,
  alertReportApi,
  deviceApi,
  labelOf,
  toOptions,
} from '@/api'
import PageCard from '@/components/PageCard.vue'
import { usePermission } from '@/composables/usePermission'
import { formatDateTime } from '@/utils/format'

/**
 * 告警管理：列表 + 闭环处理，外加客户报障的分诊台。
 * 处理动作需要 alert:handle 权限（后端 deps.py 只给 admin/operator），
 * 这里用 usePermission 而不是 v-permission 控制整列按钮，
 * 避免无权限角色看到一列空白操作区。
 */
const query = reactive({ page: 1, page_size: 20, keyword: '' })
const result = ref({ items: [], total: 0, page: 1, page_size: 20 })
const stats = ref({ open_count: 0, by_level: {} })
const loading = ref(false)
const handling = ref(0)

// 报障工单：默认停在「待分诊」，运维进这一屏看到的是待办而不是历史
const reportQuery = reactive({ page: 1, page_size: 10, status: 'pending', keyword: '' })
const reports = ref({ items: [], total: 0 })
const reportLoading = ref(false)
const triaging = ref(0)
const devices = ref([])
const triageDialog = ref(false)
const triageForm = reactive({
  id: null,
  job_no: '',
  device_id: null,
  alert_type: 'load',
  level: 'warning',
  note: '',
})

const { has } = usePermission()
const canHandle = computed(() => has('alert:handle'))

const levelOptions = toOptions(ALERT_LEVELS)
const statusOptions = toOptions(ALERT_STATUSES)
const typeOptions = toOptions(ALERT_TYPES)
const reportStatusOptions = toOptions(REPORT_STATUSES)

/** 顶部统计条：未闭环总数 + 按级别拆分，级别取值为文档 4.8 的 info/warning/critical */
const summaryCards = computed(() => [
  { label: '未闭环告警', value: stats.value.open_count, tone: 'danger' },
  ...levelOptions.map((item) => ({
    label: item.label,
    value: stats.value.by_level?.[item.value] ?? 0,
    tone: item.value,
  })),
])

async function load() {
  loading.value = true
  try {
    const [page, counters] = await Promise.all([alertApi.list(query), alertApi.stats()])
    result.value = page
    stats.value = counters
  } finally {
    loading.value = false
  }
}

function onSearch() {
  query.page = 1
  load()
}

/** 闭环告警：后端把 handler_id 记为当前登录用户，前端不传处理人 */
async function onResolve(row) {
  handling.value = row.id
  try {
    await alertApi.handle(row.id, 'resolved')
    ElMessage.success('告警已闭环')
    await load()
  } finally {
    handling.value = 0
  }
}

/** 分诊台：把客户报障转成一条定性后的告警，或直接驳回 */
async function loadReports() {
  reportLoading.value = true
  try {
    reports.value = await alertReportApi.list(reportQuery)
  } finally {
    reportLoading.value = false
  }
}

function onReportSearch() {
  reportQuery.page = 1
  loadReports()
}

async function openTriage(row) {
  triageForm.id = row.id
  triageForm.job_no = row.job_no
  triageForm.device_id = row.device_id ?? null
  triageForm.alert_type = row.alert?.alert_type ?? 'load'
  triageForm.level = row.alert?.level ?? 'warning'
  triageForm.note = ''
  triageDialog.value = true
  if (!devices.value.length) {
    devices.value = (await deviceApi.list({ page: 1, page_size: 200 })).items
  }
}

async function onTriage() {
  if (!triageForm.device_id) {
    ElMessage.warning('先认定是哪台设备，告警台账要落到具体机器')
    return
  }
  triaging.value = triageForm.id
  try {
    await alertReportApi.triage(triageForm.id, {
      device_id: triageForm.device_id,
      alert_type: triageForm.alert_type,
      level: triageForm.level,
      note: triageForm.note.trim() || null,
    })
    ElMessage.success('已生成告警，可在下方告警列表继续闭环')
    triageDialog.value = false
    await Promise.all([loadReports(), load()])
  } finally {
    triaging.value = 0
  }
}

/** 驳回必须给理由：只留一个「已驳回」，客户看到的就是「没人理」 */
async function onReject(row) {
  let reason
  try {
    const input = await ElMessageBox.prompt(
      `驳回任务 ${row.job_no} 的报障，理由会回给客户：`,
      '驳回报障',
      {
        confirmButtonText: '确认驳回',
        cancelButtonText: '取消',
        inputPattern: /^.{2,255}$/s,
        inputErrorMessage: '请写 2-255 字的驳回理由',
      },
    )
    reason = input.value
  } catch {
    return
  }
  triaging.value = row.id
  try {
    await alertReportApi.reject(row.id, reason)
    ElMessage.success('报障已驳回，未生成告警')
    await loadReports()
  } finally {
    triaging.value = 0
  }
}

onMounted(() => {
  load()
  loadReports()
})
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="告警统计" subtitle="未闭环告警与级别分布">
      <div class="alert__stats">
        <div v-for="card in summaryCards" :key="card.label" class="alert__stat" :data-tone="card.tone">
          <span class="alert__stat-value">{{ card.value }}</span>
          <span class="alert__stat-label">{{ card.label }}</span>
        </div>
      </div>
    </PageCard>

    <PageCard v-loading="reportLoading" title="报障分诊" subtitle="客户在任务详情里报障，运维在这里认定设备、类型与级别">
      <template #extra>
        <!-- 报障表只存 job_id/device_id：编号与编码由后端跨表批查补出，关键字两边都能命中 -->
        <el-input
          v-model="reportQuery.keyword"
          clearable
          placeholder="报障内容 / 任务编号 / 设备编码"
          style="width: 220px"
          @keyup.enter="onReportSearch"
          @clear="onReportSearch"
        />
        <el-select
          v-model="reportQuery.status"
          clearable
          placeholder="工单状态"
          style="width: 140px; margin-left: 8px"
          @change="onReportSearch"
        >
          <el-option
            v-for="item in reportStatusOptions"
            :key="item.value"
            :label="item.label"
            :value="item.value"
          />
        </el-select>
        <el-button style="margin-left: 8px" @click="onReportSearch">查询</el-button>
      </template>

      <el-table :data="reports.items" border stripe>
        <el-table-column prop="id" label="报障 ID" width="90" />
        <el-table-column label="报障时间" min-width="160">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="job_no" label="任务编号" min-width="150" />
        <el-table-column prop="customer_name" label="报障客户" min-width="120" />
        <el-table-column prop="content" label="客户描述的现象" min-width="220" show-overflow-tooltip />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="REPORT_STATUS_TAGS[row.status] ?? 'info'">
              {{ labelOf(REPORT_STATUSES, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="认定设备" min-width="120">
          <template #default="{ row }">{{ row.device_code ?? '-' }}</template>
        </el-table-column>
        <el-table-column label="生成的告警" min-width="170">
          <template #default="{ row }">
            <span v-if="row.alert">
              {{ labelOf(ALERT_TYPES, row.alert.alert_type) }} /
              <el-tag :type="row.alert.level === 'critical' ? 'danger' : row.alert.level === 'warning' ? 'warning' : 'info'">
                {{ labelOf(ALERT_LEVELS, row.alert.level) }}
              </el-tag>
              {{ labelOf(ALERT_STATUSES, row.alert.status) }}
            </span>
            <span v-else>{{ row.handle_note ?? '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="分诊人" min-width="100">
          <template #default="{ row }">{{ row.handler_name ?? '-' }}</template>
        </el-table-column>
        <el-table-column v-if="canHandle" label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <template v-if="row.status === 'pending'">
              <el-button link type="primary" @click="openTriage(row)">分诊</el-button>
              <el-button link type="danger" :loading="triaging === row.id" @click="onReject(row)">
                驳回
              </el-button>
            </template>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="reportQuery.page"
        :page-size="reportQuery.page_size"
        :total="reports.total"
        layout="total, prev, pager, next"
        class="alert__pager"
        @current-change="loadReports"
      />
      <el-empty v-if="!reports.items.length" description="没有符合条件的报障" />
    </PageCard>

    <PageCard title="告警管理" subtitle="运行告警列表与闭环处理">
      <template #extra>
        <!-- 告警表只存 device_id：编码由后端跨 t_device 给出（搜索走子查询命中，列表列整页批查补齐） -->
        <el-input
          v-model="query.keyword"
          clearable
          placeholder="告警内容 / 设备编码"
          style="width: 200px"
          @keyup.enter="onSearch"
          @clear="onSearch"
        />
        <el-select
          v-model="query.level"
          clearable
          placeholder="告警级别"
          style="width: 140px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option v-for="item in levelOptions" :key="item.value" :label="item.label" :value="item.value" />
        </el-select>
        <el-select
          v-model="query.status"
          clearable
          placeholder="处理状态"
          style="width: 140px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option v-for="item in statusOptions" :key="item.value" :label="item.label" :value="item.value" />
        </el-select>
      </template>

      <el-table :data="result.items" border stripe>
        <el-table-column prop="id" label="告警 ID" width="90" />
        <el-table-column prop="device_code" label="设备编码" min-width="120" />
        <el-table-column label="类型" width="110">
          <template #default="{ row }">{{ labelOf(ALERT_TYPES, row.alert_type) }}</template>
        </el-table-column>
        <el-table-column label="级别" width="100">
          <template #default="{ row }">
            <el-tag :type="row.level === 'critical' ? 'danger' : row.level === 'warning' ? 'warning' : 'info'">
              {{ labelOf(ALERT_LEVELS, row.level) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="content" label="内容" min-width="240" show-overflow-tooltip />
        <el-table-column label="发生时间" min-width="170">
          <template #default="{ row }">{{ formatDateTime(row.alert_time) }}</template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="row.status === 'open' ? 'danger' : 'success'">
              {{ labelOf(ALERT_STATUSES, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="canHandle" label="操作" width="110" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="row.status === 'open'"
              link
              type="primary"
              :loading="handling === row.id"
              @click="onResolve(row)"
            >
              标记闭环
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="query.page"
        :page-size="query.page_size"
        :total="result.total"
        layout="total, prev, pager, next"
        class="alert__pager"
        @current-change="load"
      />
      <el-empty v-if="!result.items.length" description="暂无告警" />
    </PageCard>

    <el-dialog v-model="triageDialog" title="分诊报障" width="520px">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="客户看不到具体设备。请运维结合内部台账、监控或日志认定设备；无法核实时不要猜测。"
        style="margin-bottom: var(--acc-gap-base)"
      />
      <el-form label-width="88px">
        <el-form-item label="任务">
          <!-- 客户描述只是现象，分诊时要连着任务编号一起看，否则判完不知道对应哪条报障 -->
          <span class="alert__triage-job">{{ triageForm.job_no }}</span>
        </el-form-item>
        <el-form-item label="认定设备">
          <el-select v-model="triageForm.device_id" filterable placeholder="选择设备">
            <el-option
              v-for="item in devices"
              :key="item.id"
              :label="`${item.device_code} · ${item.model ?? item.device_type}`"
              :value="item.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="告警类型">
          <el-select v-model="triageForm.alert_type" placeholder="选择类型">
            <el-option
              v-for="item in typeOptions"
              :key="item.value"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="级别">
          <el-select v-model="triageForm.level" placeholder="选择级别">
            <el-option
              v-for="item in levelOptions"
              :key="item.value"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="分诊说明">
          <el-input
            v-model="triageForm.note"
            type="textarea"
            :rows="2"
            :maxlength="255"
            show-word-limit
            placeholder="会回给客户，例如：已定位到 3 号节点负载打满"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="triageDialog = false">取消</el-button>
        <el-button type="primary" :loading="triaging === triageForm.id" @click="onTriage">
          生成告警
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.alert__stats {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: var(--acc-gap-base);
}

.alert__stat {
  display: flex;
  flex-direction: column;
  gap: var(--acc-gap-xs);
  padding: var(--acc-gap-base);
  background-color: var(--acc-bg-layout);
  border-radius: var(--acc-radius-base);
}

.alert__stat-value {
  font-size: 26px;
  font-weight: 600;
  color: var(--acc-text-primary);
}

.alert__stat[data-tone='danger'] .alert__stat-value {
  color: var(--acc-color-danger);
}

.alert__stat[data-tone='warning'] .alert__stat-value {
  color: var(--acc-color-warning);
}

.alert__stat[data-tone='info'] .alert__stat-value {
  color: var(--acc-text-secondary);
}

.alert__stat-label {
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.alert__pager {
  justify-content: flex-end;
  margin-top: var(--acc-gap-base);
}

.alert__triage-job {
  color: var(--acc-text-regular);
}
</style>
