<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import {
  ALERT_LEVELS,
  ALERT_TYPES,
  JOB_CANCELABLE_STATUSES,
  JOB_PRIORITIES,
  JOB_STATUSES,
  JOB_STATUS_TAGS,
  JOB_TYPES,
  REPORT_STATUSES,
  REPORT_STATUS_TAGS,
  alertReportApi,
  jobApi,
  labelOf,
} from '@/api'
import PageCard from '@/components/PageCard.vue'
import { formatDateTime, formatDuration } from '@/utils/format'

const route = useRoute()
/**
 * 任务 id 不连续（演示库是 6..19），写死 1 会让页面一进来就撞 404「任务[1]不存在」，
 * 于是只剩下空状态——看起来就是「这个页面用不了」。所以先拉真实任务列表再选第一个，
 * 同时保留 /job/detail?id=12 深链：队列视图的「详情」按钮就是这样跳过来的。
 */
const jobId = ref(Number(route.query.id) || null)
const jobs = ref([])
const job = ref(null)
const loading = ref(false)
const cancelling = ref(false)
const holdLoading = ref(false)

/**
 * 报障：客户在这张任务详情里发现异常，运维在「运行告警 > 报障分诊」定性。
 * 入参只有 job_id + 现象——类型、级别、归因设备是运维的判断，这里连字段都不给，
 * 免得有人以为"我选了过温，就等于报了一条过温告警"。
 */
const reports = ref([])
const reportDialog = ref(false)
const reportContent = ref('')
const reporting = ref(false)

/** 待分诊期间不再让重复报：后端同任务只留一条待办（409），这里先把按钮收起来 */
const hasPendingReport = computed(() => reports.value.some((item) => item.status === 'pending'))

async function loadOptions() {
  // 下拉列表拉不到不该拖累下面的详情：失败时留一个空下拉，详情仍按 route.query.id 加载
  try {
    const result = await jobApi.list({ page: 1, page_size: 200 })
    jobs.value = result.items
    if (jobId.value === null && result.items.length) jobId.value = result.items[0].id
  } catch (error) {
    console.warn('[调度详情] 任务下拉列表加载失败', error)
  }
}

async function load() {
  if (!jobId.value) return
  loading.value = true
  try {
    job.value = await jobApi.detail(jobId.value)
    await loadReports()
  } catch (error) {
    // ID 不存在是用户手输/深链过期时的正常情况：退回空状态即可，
    // 让它从 onMounted 里冒出去只会得到一条未捕获异常告警。
    // 其余原因（403/500/超时）在拦截器已经弹过提示，这里至少留一条控制台线索，
    // 否则表现永远是"下拉有值、主体空白"，从界面上完全看不出哪里坏了。
    console.warn('[调度详情] 任务详情加载失败', jobId.value, error)
    job.value = null
  } finally {
    loading.value = false
  }
}

/** 本任务的报障记录：读失败不影响任务详情本身，换任务或点刷新会再试一次 */
async function loadReports() {
  if (!jobId.value) {
    reports.value = []
    return
  }
  try {
    const page = await alertReportApi.list({ job_id: jobId.value, page: 1, page_size: 20 })
    reports.value = page.items
  } catch {
    reports.value = []
  }
}

function openReportDialog() {
  reportContent.value = ''
  reportDialog.value = true
}

async function onSubmitReport() {
  const content = reportContent.value.trim()
  if (content.length < 2) {
    ElMessage.warning('请把现象写清楚一些（至少 2 个字）')
    return
  }
  reporting.value = true
  try {
    await alertReportApi.create({ job_id: job.value.id, content })
    ElMessage.success('报障已提交，运维分诊后结果会回显在这里')
    reportDialog.value = false
    await loadReports()
  } finally {
    reporting.value = false
  }
}

/** 取消为破坏性操作：二次确认 + 说明后果（立即释放占用资源） */
async function onCancel() {
  if (!job.value) return
  try {
    await ElMessageBox.confirm(
      `确认取消任务 ${job.value.job_no}？取消后任务立即终止，占用的算力资源会被释放。`,
      '取消确认',
      { type: 'warning', confirmButtonText: '确认取消', cancelButtonText: '保留任务' },
    )
  } catch {
    return
  }

  cancelling.value = true
  try {
    job.value = await jobApi.cancel(job.value.id)
    ElMessage.success('任务已取消')
  } finally {
    cancelling.value = false
  }
}

async function onHold() {
  if (!job.value) return
  let value
  try {
    const result = await ElMessageBox.prompt(
      '暂停后任务会释放算力并保持排队，恢复前调度器不会自动起调。',
      '暂停调度',
      {
        inputPlaceholder: '请输入暂停原因',
        inputValidator: (text) => (text?.trim().length >= 2 ? true : '至少填写 2 个字'),
        confirmButtonText: '确认暂停',
        cancelButtonText: '取消',
      },
    )
    value = result.value
  } catch {
    return
  }
  holdLoading.value = true
  try {
    job.value = await jobApi.hold(job.value.id, value.trim())
    ElMessage.success('任务已暂停调度并保留排队')
  } finally {
    holdLoading.value = false
  }
}

async function onResume() {
  if (!job.value) return
  try {
    await ElMessageBox.confirm(
      '恢复时会重新检查资源池余量并占用算力，确认继续？',
      '恢复调度',
      { type: 'warning', confirmButtonText: '确认恢复', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  holdLoading.value = true
  try {
    job.value = await jobApi.resume(job.value.id)
    ElMessage.success('任务已恢复运行')
  } finally {
    holdLoading.value = false
  }
}

/** 预计自动结单时刻 = 开始时间 + 时长上限，与后端 ComputeJob.expires_at() 同一口径。
 * 已结束的显示"-"：结束时间那一行给的是真实时刻，两个数同时出现只会让人怀疑哪个作数。 */
const expectedEnd = computed(() => {
  const row = job.value
  if (!row?.start_time || row.end_time) return '-'
  const start = new Date(row.start_time)
  if (Number.isNaN(start.getTime())) return '-'
  return formatDateTime(start.getTime() + row.time_limit_minutes * 60_000)
})

onMounted(async () => {
  await loadOptions()
  await load()
})

// 队列视图里连续点两个任务的「详情」时，路由复用同一个组件实例，onMounted 不会再跑；
// 不监听 query 的话页面会停在上一个任务上。
watch(
  () => route.query.id,
  (id) => {
    const next = Number(id)
    if (!next || next === jobId.value) return
    jobId.value = next
    void load()
  },
)
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="调度详情" subtitle="任务状态与资源占用">
      <template #extra>
        <el-select
          v-model="jobId"
          class="job-detail__picker"
          placeholder="选择任务"
          filterable
          @change="load"
        >
          <el-option
            v-for="item in jobs"
            :key="item.id"
            :label="`${item.job_no} · ${labelOf(JOB_STATUSES, item.status)}`"
            :value="item.id"
          />
        </el-select>
        <el-button type="primary" style="margin-left: 8px" @click="load">刷新</el-button>
      </template>

      <el-descriptions v-if="job" :column="2" border>
        <el-descriptions-item label="任务编号">{{ job.job_no }}</el-descriptions-item>
        <el-descriptions-item label="状态">
          <el-tag :type="job.queue_hold ? 'warning' : (JOB_STATUS_TAGS[job.status] ?? 'info')">
            {{ job.queue_hold ? '已暂停排队' : labelOf(JOB_STATUSES, job.status) }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="暂停原因">
          {{ job.queue_hold_reason ?? '-' }}
        </el-descriptions-item>
        <el-descriptions-item label="累计运行">
          {{ formatDuration(job.accumulated_run_seconds ?? 0) }}
        </el-descriptions-item>
        <el-descriptions-item label="任务类型">
          {{ labelOf(JOB_TYPES, job.job_type) }}
        </el-descriptions-item>
        <el-descriptions-item label="优先级">
          {{ labelOf(JOB_PRIORITIES, job.priority) }}
        </el-descriptions-item>
        <el-descriptions-item label="资源池 ID">{{ job.pool_id }}</el-descriptions-item>
        <el-descriptions-item label="客户 ID">{{ job.customer_id }}</el-descriptions-item>
        <el-descriptions-item label="GPU">{{ job.gpu_num }} 卡</el-descriptions-item>
        <el-descriptions-item label="CPU">{{ job.cpu_num }} 核</el-descriptions-item>
        <el-descriptions-item label="开始时间">
          {{ formatDateTime(job.start_time) }}
        </el-descriptions-item>
        <el-descriptions-item label="运行时长">{{ job.time_limit_minutes }} 分钟</el-descriptions-item>
        <el-descriptions-item label="结束时间">
          {{ formatDateTime(job.end_time) }}
        </el-descriptions-item>
        <el-descriptions-item label="预计结单">{{ expectedEnd }}</el-descriptions-item>
        <el-descriptions-item label="提交时间">
          {{ formatDateTime(job.created_at) }}
        </el-descriptions-item>
      </el-descriptions>

      <el-button
        v-if="job && ['queued', 'running'].includes(job.status) && !job.queue_hold"
        v-permission="'job:manage'"
        type="warning"
        style="margin-top: var(--acc-gap-base)"
        :loading="holdLoading"
        @click="onHold"
      >
        暂停调度
      </el-button>
      <el-button
        v-if="job && job.queue_hold"
        v-permission="'job:manage'"
        type="success"
        style="margin-top: var(--acc-gap-base)"
        :loading="holdLoading"
        @click="onResume"
      >
        恢复调度
      </el-button>
      <el-button
        v-if="job && JOB_CANCELABLE_STATUSES.includes(job.status)"
        v-permission="'job:submit'"
        type="danger"
        style="margin-top: var(--acc-gap-base)"
        :loading="cancelling"
        @click="onCancel"
      >
        取消任务
      </el-button>
      <el-empty v-if="!job" description="从上方下拉选择任务，或从「队列视图」进入" />
    </PageCard>

    <PageCard v-if="job" title="报障记录" subtitle="发现异常先在这里报障，运维分诊后回显处理结果">
      <template #extra>
        <el-button
          v-permission="'alert:report'"
          type="primary"
          :disabled="hasPendingReport"
          @click="openReportDialog"
        >
          {{ hasPendingReport ? '待运维分诊' : '报障' }}
        </el-button>
      </template>

      <el-alert
        v-if="hasPendingReport"
        type="warning"
        :closable="false"
        show-icon
        title="该任务已有一条待分诊报障，运维处理完成后才能再报，避免重复排队。"
        style="margin-bottom: var(--acc-gap-base)"
      />

      <el-table v-if="reports.length" :data="reports" border stripe>
        <el-table-column label="报障时间" min-width="160">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="content" label="我描述的现象" min-width="220" show-overflow-tooltip />
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag :type="REPORT_STATUS_TAGS[row.status] ?? 'info'">
              {{ labelOf(REPORT_STATUSES, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="运维处理" min-width="220">
          <template #default="{ row }">
            <span v-if="row.status === 'pending'">-</span>
            <span v-else>
              {{ row.handler_name ?? '-' }}：{{ row.handle_note ?? '（未填写说明）' }}
              <template v-if="row.alert">
                · 已生成告警 {{ labelOf(ALERT_TYPES, row.alert.alert_type) }} /
                {{ labelOf(ALERT_LEVELS, row.alert.level) }}（{{ row.alert.device_code ?? '-' }}）
              </template>
            </span>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-else description="还没有报障记录" />
    </PageCard>

    <el-dialog v-model="reportDialog" title="提交报障" width="520px">
      <div class="job-detail__report-job">
        任务 {{ job?.job_no }} · {{ labelOf(JOB_TYPES, job?.job_type) }}
      </div>
      <el-input
        v-model="reportContent"
        type="textarea"
        :rows="4"
        :maxlength="512"
        show-word-limit
        placeholder="描述现象即可，例如：训练到 3000 步后 loss 不再下降，怀疑节点异常"
      />
      <div class="job-detail__report-hint">
        告警类型、级别和归因设备由运维分诊时认定，你只要说清楚看到了什么。
      </div>
      <template #footer>
        <el-button @click="reportDialog = false">取消</el-button>
        <el-button type="primary" :loading="reporting" @click="onSubmitReport">提交报障</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.job-detail__picker {
  width: 280px;
}

.job-detail__report-job {
  margin-bottom: var(--acc-gap-sm);
  color: var(--acc-text-secondary);
}

.job-detail__report-hint {
  margin-top: var(--acc-gap-sm);
  font-size: 12px;
  color: var(--acc-text-secondary);
}
</style>
