<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import {
  JOB_CANCELABLE_STATUSES,
  JOB_PRIORITIES,
  JOB_STATUSES,
  JOB_STATUS_TAGS,
  JOB_TYPES,
  jobApi,
  labelOf,
} from '@/api'
import PageCard from '@/components/PageCard.vue'
import { usePermission } from '@/composables/usePermission'
import { formatDuration } from '@/utils/format'

const router = useRouter()
const { has } = usePermission()

/**
 * 状态流转动作表，与后端两处口径对齐：
 * - `FINAL_STATUSES`（succeeded/failed/canceled）是终态，不给任何后续动作；
 * - `queued` 的资源在提交时已预占，置 running 只是正式开始使用；
 * - 只有后端 `_release` 覆盖到的分支（canceled/failed）才在文案里承诺"释放算力"。
 *
 * 平时这两组按钮都用不上：后端 auto_schedule 打开时提交即起调、到期自动结单，
 * 它们只留给运维纠偏（比如任务实际挂了要提前置 failed）。
 */
const TRANSITIONS = {
  queued: [
    {
      to: 'running',
      label: '置为运行中',
      type: 'primary',
      hint: '提交时已预占的算力将正式开始使用',
    },
  ],
  running: [
    { to: 'succeeded', label: '置为已完成', type: 'success', hint: '标记为成功，进入终态后不可再流转' },
    { to: 'failed', label: '置为失败', type: 'danger', hint: '已占用的算力会立即释放' },
  ],
}

// 与后端 SCHEDULER_TICK_SECONDS 同量级：扫描周期 5 秒，页面慢一秒显示无所谓，
// 但必须能自己变——否则"自动结单"看起来就像没生效。
const REFRESH_MS = 5000

const queue = ref([])
const jobOptions = ref([])
const loading = ref(false)
const keyword = ref('')
const sweeping = ref(false)
let timer = null

const canManage = computed(() => has('job:manage'))

function actionsOf(row) {
  if (!has('job:manage')) return []
  if (row.queue_hold) return [{ kind: 'resume', label: '恢复调度', type: 'success' }]
  return [
    ...(TRANSITIONS[row.status] ?? []),
    ...(['queued', 'running'].includes(row.status)
      ? [{ kind: 'hold', label: '暂停排队', type: 'warning' }]
      : []),
  ]
}

/** 队列时长口径：运行中看"已运行"（自 start_time），排队中看"已等待"（自提交）。
 *  两个数都来自后端，前端不再拿提交时间硬算——同一列里混两种起点最容易读错。 */
function elapsedLabel(row) {
  if (row.queue_hold) {
    return `暂停排队 · 累计运行 ${formatDuration(row.accumulated_run_seconds ?? 0)}`
  }
  if (row.run_seconds !== null && row.run_seconds !== undefined) {
    return formatDuration(row.run_seconds)
  }
  return `排队中 · 已等待 ${formatDuration(row.wait_seconds)}`
}

/**
 * 拉取队列。silent=true 用于定时器：转圈遮罩每 5 秒闪一次会让人以为页面在坏。
 * 传参写成对象而不是位置参数，是因为模板里 @click="load" 会把 MouseEvent 传进来。
 */
async function load({ silent = false } = {}) {
  if (!silent) loading.value = true
  try {
    // 空关键字不发给后端：/jobs/queue 把空白当"未筛选"，但少一个参数少一分歧义。
    // 下拉清空给的是 undefined 而不是 ''，所以这里判空不能只判 ''
    const trimmed = keyword.value?.trim() ?? ''
    queue.value = await jobApi.queue(trimmed ? { keyword: trimmed } : {})
  } finally {
    if (!silent) loading.value = false
  }
}

/**
 * 任务号候选取全部任务（后端按角色自动收窄），而不是当前队列：
 * 提交即起调、到期自动结单，队列常态是空的，拿队列当候选会让人以为下拉坏了。
 * 选中一个已经结单的任务号，得到的是"队列为空"——这也是真答案。
 */
async function loadJobOptions() {
  const page = await jobApi.list({ page: 1, page_size: 200 })
  jobOptions.value = page.items ?? []
}

/** 手动催一轮扫描：不想等下一个周期、或想确认后台循环还活着时用 */
async function onSweep() {
  sweeping.value = true
  try {
    const report = await jobApi.runScheduler()
    ElMessage.success(`调度扫描完成：自动结单 ${report.finished} 个，排队起调 ${report.started} 个`)
    await load({ silent: true })
  } finally {
    sweeping.value = false
  }
}

/** 取消任务：仅排队中/运行中可取消，与后端 CANCELABLE_STATUSES 同一口径 */
async function onCancel(row) {
  try {
    await ElMessageBox.confirm(`确认取消任务 ${row.job_no}？已占用的算力会立即释放。`, '取消确认', {
      type: 'warning',
      confirmButtonText: '确认取消',
      cancelButtonText: '再想想',
    })
  } catch {
    return
  }
  await jobApi.cancel(row.id)
  ElMessage.success('任务已取消')
  await load()
}

async function onTransition(row, action) {
  if (action.kind === 'hold') {
    let value
    try {
      const result = await ElMessageBox.prompt(
        `任务 ${row.job_no} 将释放当前算力并保留在调度队列，恢复前不会自动起调。`,
        '暂停排队',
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
    await jobApi.hold(row.id, value.trim())
    ElMessage.success('任务已暂停调度并保留在排队队列')
    await load()
    return
  }
  if (action.kind === 'resume') {
    try {
      await ElMessageBox.confirm(
        `确认恢复任务 ${row.job_no}？系统会重新校验资源池余量后占用算力。`,
        '恢复调度',
        { type: 'warning', confirmButtonText: '确认恢复', cancelButtonText: '取消' },
      )
    } catch {
      return
    }
    await jobApi.resume(row.id)
    ElMessage.success('任务已恢复运行')
    await load()
    return
  }
  try {
    await ElMessageBox.confirm(
      `确认把任务 ${row.job_no} 置为「${labelOf(JOB_STATUSES, action.to)}」？${action.hint}。`,
      '调度确认',
      { type: 'warning', confirmButtonText: '确认流转', cancelButtonText: '再想想' },
    )
  } catch {
    return
  }
  await jobApi.updateStatus(row.id, action.to)
  ElMessage.success(`任务已置为${labelOf(JOB_STATUSES, action.to)}`)
  await load()
}

/** 跳转调度详情：详情页读取 ?id= 深链 */
function onDetail(row) {
  void router.push({ name: 'JobDetail', query: { id: row.id } })
}

onMounted(() => {
  void load()
  void loadJobOptions()
  // 自动刷新：结单/起调是后台循环做的，页面不刷就看不到它在工作
  timer = setInterval(() => void load({ silent: true }), REFRESH_MS)
})

onBeforeUnmount(() => {
  clearInterval(timer)
})
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard
      title="调度队列"
      subtitle="按优先级（3 高优先）与提交顺序排列；提交即自动起调，到期自动结单"
    >
      <template #extra>
        <el-select
          v-model="keyword"
          clearable
          filterable
          placeholder="任务号"
          style="width: 200px"
          @change="load()"
        >
          <el-option
            v-for="item in jobOptions"
            :key="item.id"
            :label="item.job_no"
            :value="item.job_no"
          />
        </el-select>
        <el-button style="margin-left: 8px" @click="load">刷新</el-button>
        <el-button
          v-if="canManage"
          type="primary"
          style="margin-left: 8px"
          :loading="sweeping"
          @click="onSweep"
        >
          立即调度
        </el-button>
      </template>

      <el-table :data="queue" border stripe>
        <el-table-column prop="job_no" label="任务编号" min-width="150" />
        <el-table-column prop="pool_name" label="资源池" min-width="140" />
        <el-table-column label="类型" width="110">
          <template #default="{ row }">{{ labelOf(JOB_TYPES, row.job_type) }}</template>
        </el-table-column>
        <el-table-column label="优先级" width="90">
          <template #default="{ row }">{{ labelOf(JOB_PRIORITIES, row.priority) }}</template>
        </el-table-column>
        <el-table-column prop="gpu_num" label="GPU" width="80" />
        <el-table-column prop="cpu_num" label="CPU" width="80" />
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag :type="row.queue_hold ? 'warning' : (JOB_STATUS_TAGS[row.status] ?? 'info')">
              {{ row.queue_hold ? '已暂停排队' : labelOf(JOB_STATUSES, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="queue_hold_reason" label="暂停原因" min-width="150">
          <template #default="{ row }">{{ row.queue_hold_reason ?? '-' }}</template>
        </el-table-column>
        <el-table-column label="已运行" min-width="170">
          <template #default="{ row }">{{ elapsedLabel(row) }}</template>
        </el-table-column>
        <el-table-column label="剩余时长" min-width="130">
          <template #default="{ row }">
            {{ row.remain_seconds === null ? '待起调' : formatDuration(row.remain_seconds) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="280" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="onDetail(row)">详情</el-button>
            <el-button
              v-for="action in actionsOf(row)"
              :key="action.to"
              link
              :type="action.type"
              @click="onTransition(row, action)"
            >
              {{ action.label }}
            </el-button>
            <el-button
              v-if="JOB_CANCELABLE_STATUSES.includes(row.status)"
              v-permission="'job:submit'"
              link
              type="danger"
              @click="onCancel(row)"
            >
              取消
            </el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!queue.length" description="队列为空" />
    </PageCard>
  </div>
</template>

<style scoped></style>
