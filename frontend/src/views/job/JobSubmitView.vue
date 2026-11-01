<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { onMounted, reactive, ref } from 'vue'

import {
  JOB_STATUSES,
  JOB_TYPES,
  jobApi,
  labelOf,
  poolApi,
  PRIORITY_OPTIONS,
  userApi,
} from '@/api'
import { useCustomerScope } from '@/composables/useCustomerScope'
import { usePermission } from '@/composables/usePermission'
import PageCard from '@/components/PageCard.vue'
import { formatAmount, formatDateTime } from '@/utils/format'

/**
 * 任务提交（设计文档 3.3.1）。
 * framework 只参与入参、不落库。运行时长（分钟）会落库成 time_limit_minutes：
 * 它是"到期自动结单"的唯一依据，所以表单必须能填，且默认值要与后端配置一致。
 * estimated_hours 仍然被后端接受（文档示例的口径），但页面不再单独问一遍——
 * 两个时长输入框只会让客户填出互相矛盾的两个数，费用一律按运行时长折算。
 * 优先级取值 1 低 / 2 中 / 3 高：后端 Field(ge=1, le=3)，
 * 早先用 1-9 的滑块，默认值 5 会被直接 422 拒掉。
 *
 * 三个下拉都是"有才显示"：客户没有 customer:read，所以看不到客户下拉
 * （后端把任务强制锁到本人名下）。资源池下拉对四种角色都开放——客户也要能选池，
 * 池的读接口只回总量与占用，没有他人数据。留空则交给后端调度侧自动挑池。
 */
const { isCustomer, selfId, selfName, canPickCustomer } = useCustomerScope()
const { has } = usePermission()

const pools = ref([])
const customers = ref([])
const submitting = ref(false)
const result = ref(null)

const form = reactive({
  pool_id: null,
  job_type: 'training',
  customer_id: null,
  gpu_num: 1,
  cpu_num: 0,
  priority: 2,
  framework: 'PyTorch',
  // 与后端 JOB_DEFAULT_TIME_LIMIT_MINUTES 同一个默认值（60 分钟）
  time_limit_minutes: 60,
})

async function load() {
  const [poolPage, customerList] = await Promise.all([
    has('pool:view') ? poolApi.list({ page: 1, page_size: 200, status: 'active' }) : null,
    canPickCustomer.value && has('customer:read') ? userApi.customerOptions() : null,
  ])

  pools.value = poolPage?.items ?? []
  customers.value = customerList ?? []
  // 默认留空 = 交给后端挑一个有余量的池（与本页副标题同一口径）。
  // 预置第一个池会让没动过下拉的客户直接撞进可能已满的池，收到"GPU 余量不足"。
  form.pool_id = null
  if (isCustomer.value) form.customer_id = selfId.value
  else form.customer_id = customers.value[0]?.id ?? null
}

/** 选池标签把两个维度的余量都摊开：任务可以同时申请 GPU 与 CPU，
 *  只报 GPU 会让人挑到一个 CPU 早就占满的池，然后收到一句"CPU 余量不足"。 */
function poolOptionLabel(item) {
  const freeGpu = item.total_gpu - item.used_gpu
  const freeCpu = item.total_cpu - item.used_cpu
  return `${item.pool_name}（GPU 余 ${freeGpu} · CPU 余 ${freeCpu}）`
}

/** 确认框必须说清池是谁挑的：指定了池还写"系统自动挑选"，客户会以为
 *  自己刚才那一选没生效。 */
function poolAssignmentText() {
  const picked = pools.value.find((item) => item.id === form.pool_id)
  return picked ? `在你指定的「${picked.pool_name}」上立即开始运行` : '系统会自动挑一个有余量的资源池立即开始运行'
}

async function onSubmit() {
  if (!form.customer_id) {
    ElMessage.warning('请选择客户')
    return
  }
  if (form.gpu_num === 0 && form.cpu_num === 0) {
    ElMessage.warning('GPU 与 CPU 申请量不能同时为 0')
    return
  }

  try {
    await ElMessageBox.confirm(
      `确认提交「${labelOf(JOB_TYPES, form.job_type)}」任务？将申请 ${form.gpu_num} 卡 GPU、${form.cpu_num} 核 CPU，` +
        `${poolAssignmentText()}，跑满 ${form.time_limit_minutes} 分钟后自动结单并释放算力。` +
        `本单按「卡数 × 时长 × 单价」从钱包余额预付，提前结束退差额；余额不足会被拒绝，请先充值。`,
      '提交确认',
      { type: 'warning', confirmButtonText: '确认提交', cancelButtonText: '再想想' },
    )
  } catch {
    // 用户取消确认：静默返回，不再弹错误提示
    return
  }

  submitting.value = true
  try {
    const job = await jobApi.submit({ ...form, pool_id: form.pool_id || null })
    result.value = job
    ElMessage.success(
      `任务 ${job.job_no} 已提交，本单从余额扣 ¥ ${formatAmount(job.paid_amount)}` +
        (job.status === 'running' ? '，已分配算力并开始运行' : '，排队等待调度'),
    )
  } finally {
    submitting.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="acc-page">
    <PageCard title="任务提交" subtitle="自动挑选有余量的资源池并立即起调，到期自动结单">
      <el-form :model="form" label-width="110px" style="max-width: 520px">
        <el-form-item v-if="has('pool:view')" label="资源池">
          <el-select
            v-model="form.pool_id"
            clearable
            placeholder="留空则由调度侧自动挑选有余量的池"
            style="width: 100%"
          >
            <el-option
              v-for="item in pools"
              :key="item.id"
              :label="poolOptionLabel(item)"
              :value="item.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="任务类型">
          <el-radio-group v-model="form.job_type">
            <el-radio v-for="(label, value) in JOB_TYPES" :key="value" :value="value">
              {{ label }}
            </el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="客户">
          <el-select
            v-if="canPickCustomer"
            v-model="form.customer_id"
            filterable
            placeholder="选择客户"
            style="width: 100%"
          >
            <el-option v-for="item in customers" :key="item.id" :label="item.name" :value="item.id" />
          </el-select>
          <el-input v-else :model-value="selfName" disabled />
        </el-form-item>
        <el-form-item label="GPU 数量">
          <el-input-number v-model="form.gpu_num" :min="0" />
        </el-form-item>
        <el-form-item label="CPU 核数">
          <el-input-number v-model="form.cpu_num" :min="0" />
        </el-form-item>
        <el-form-item label="优先级">
          <el-select v-model="form.priority" style="width: 100%">
            <el-option
              v-for="item in PRIORITY_OPTIONS"
              :key="item.value"
              :label="item.label"
              :value="Number(item.value)"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="框架">
          <el-input v-model="form.framework" placeholder="如 PyTorch / TensorFlow" />
        </el-form-item>
        <el-form-item label="运行时长">
          <el-input-number v-model="form.time_limit_minutes" :min="1" :max="10080" :step="10" />
          <span class="job-submit__hint">分钟，到期自动结单并释放算力（预估费用按此时长折算）</span>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="submitting" @click="onSubmit">提交任务</el-button>
        </el-form-item>
      </el-form>
    </PageCard>

    <PageCard v-if="result" title="提交结果" subtitle="提交即自动出单并从钱包余额预付，提前结束退差额">
      <el-descriptions :column="3" border>
        <el-descriptions-item label="任务编号">{{ result.job_no }}</el-descriptions-item>
        <el-descriptions-item label="资源池">
          {{ pools.find((p) => p.id === result.pool_id)?.pool_name ?? result.pool_id }}
        </el-descriptions-item>
        <el-descriptions-item label="状态">
          {{ labelOf(JOB_STATUSES, result.status) }}
        </el-descriptions-item>
        <el-descriptions-item label="开始时间">
          {{ result.start_time ? formatDateTime(result.start_time) : '排队中' }}
        </el-descriptions-item>
        <el-descriptions-item label="运行时长">
          {{ result.time_limit_minutes }} 分钟
        </el-descriptions-item>
        <el-descriptions-item label="预计结单">
          {{ result.expected_end_time ? formatDateTime(result.expected_end_time) : '待起调' }}
        </el-descriptions-item>
        <el-descriptions-item label="本单已扣">
          ¥ {{ formatAmount(result.paid_amount) }} {{ result.unit }}
        </el-descriptions-item>
        <el-descriptions-item label="扣款后余额">
          ¥ {{ formatAmount(result.balance_after) }}
        </el-descriptions-item>
        <el-descriptions-item label="自动出单">{{ result.order_no }}</el-descriptions-item>
        <el-descriptions-item label="申请资源">
          {{ result.gpu_num }} 卡 GPU / {{ result.cpu_num }} 核 CPU
        </el-descriptions-item>
      </el-descriptions>
    </PageCard>
  </div>
</template>

<style scoped>
.job-submit__hint {
  margin-left: var(--acc-gap-sm);
  font-size: 12px;
  color: var(--acc-text-secondary);
}
</style>
