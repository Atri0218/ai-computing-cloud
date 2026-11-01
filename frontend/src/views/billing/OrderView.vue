<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import {
  BILLING_TYPES,
  JOB_STATUSES,
  billingApi,
  jobApi,
  labelOf,
  ORDER_SOURCES,
  ORDER_STATUSES,
  ORDER_STATUS_TAGS,
  userApi,
} from '@/api'
import { useCustomerScope } from '@/composables/useCustomerScope'
import { usePermission } from '@/composables/usePermission'
import PageCard from '@/components/PageCard.vue'
import { formatAmount, formatDateTime } from '@/utils/format'

/**
 * 订单管理：列表 + 建单 + 状态流转。
 * 计费方式与状态取值都来自 enums.js，早期这里硬编码过 on_demand/monthly/refunded，
 * 后端 BILLING_TYPES=(hourly,metered,package)、ORDER_STATUSES=(unpaid,paid,settled)
 * 根本不认，筛选永远空、建单永远 422。
 * 客户角色进来只看得见自己的订单（后端按 customer_scope 过滤），因此不显示客户下拉。
 */
const EMPTY_PAGE = { items: [], total: 0, page: 1, page_size: 20 }

const { isCustomer, canPickCustomer } = useCustomerScope()
// el-table-column 上没有真实 DOM，v-permission 的 removeChild 对它不可靠，
// 列的显隐一律走 v-if + usePermission
const { has } = usePermission()
const canManage = computed(() => has('billing:manage') && !isCustomer.value)
// 客户自助付款：只能付自己的单，后端已按 customer_scope 把列表锁到本人，
// 所以这里只需判断"这一行还欠着钱"
const canPay = computed(() => has('billing:pay') && isCustomer.value)
const showActions = computed(() => canManage.value || canPay.value)
const query = reactive({
  page: 1,
  page_size: 20,
  status: null,
  billing_type: null,
  customer_id: null,
  keyword: '',
})
const result = ref({ ...EMPTY_PAGE })
const customers = ref([])
const orderOptions = ref([])
const loading = ref(false)
const paying = ref(0)

const createVisible = ref(false)
const creating = ref(false)
const jobs = ref([])
const jobsLoading = ref(false)
const createForm = reactive({
  customer_id: null,
  job_id: null,
  billing_type: 'hourly',
  unit_price: 12.5,
  total_amount: 0,
})

/**
 * 订单必须绑定任务（设计文档 4.6：t_billing_order.job_id NOT NULL），
 * 所以建单表单里任务不是"选填"，而是必须先能选到。
 * 客户角色不显示客户下拉，/jobs 由后端 customer_scope 自动锁到本人。
 */
async function loadJobs() {
  jobsLoading.value = true
  try {
    const params = { page_size: 200 }
    if (canPickCustomer.value && createForm.customer_id) {
      params.customer_id = createForm.customer_id
    }
    const page = await jobApi.list(params)
    jobs.value = page.items ?? []
  } finally {
    jobsLoading.value = false
  }
}

function openCreate() {
  createForm.job_id = null
  createVisible.value = true
  loadJobs()
}

async function onCustomerChange() {
  createForm.job_id = null
  await loadJobs()
}

/** 状态流转按钮：只给出后端允许的下一步，避免把 settled 改回 unpaid */
const NEXT_STATUS = { unpaid: 'paid', paid: 'settled' }
const NEXT_LABEL = { paid: '标记已支付', settled: '结算' }

function nextStatus(status) {
  return NEXT_STATUS[status] ?? null
}

const customerName = computed(() => (id) => {
  const hit = customers.value.find((item) => item.id === id)
  return hit ? hit.name : `客户 ${id}`
})

function cleanQuery() {
  return Object.fromEntries(
    Object.entries(query).filter(
      ([, value]) => value !== null && value !== undefined && value !== '',
    ),
  )
}

async function load() {
  loading.value = true
  try {
    result.value = await billingApi.orders(cleanQuery())
  } finally {
    loading.value = false
  }
}

/**
 * 订单号候选：一次拉 200 条（后端分页上限），不跟着列表的筛选结果收缩，
 * 否则选中一条之后就换不到别的单号了。
 */
async function loadOrderOptions() {
  const page = await billingApi.orders({ page: 1, page_size: 200 })
  orderOptions.value = page.items ?? []
}

function onSearch() {
  query.page = 1
  load()
}

async function onCreate() {
  if (!createForm.customer_id) {
    ElMessage.warning('请选择客户')
    return
  }
  if (!createForm.job_id) {
    ElMessage.warning('请选择关联任务，订单必须绑定任务')
    return
  }
  try {
    await ElMessageBox.confirm(
      `确认为客户 ${customerName.value(createForm.customer_id)} 创建${labelOf(BILLING_TYPES, createForm.billing_type)}订单？金额 ¥ ${formatAmount(createForm.total_amount)}。`,
      '创建确认',
      { type: 'warning', confirmButtonText: '确认创建', cancelButtonText: '取消' },
    )
  } catch {
    return
  }

  creating.value = true
  try {
    await billingApi.createOrder({ ...createForm })
    ElMessage.success('订单已创建')
    createVisible.value = false
    await Promise.all([load(), loadOrderOptions()])
  } finally {
    creating.value = false
  }
}

async function onAdvance(row) {
  const target = nextStatus(row.status)
  if (!target) return
  try {
    await ElMessageBox.confirm(
      `订单 ${row.order_no}：${labelOf(ORDER_STATUSES, row.status)} → ${labelOf(ORDER_STATUSES, target)}？`,
      NEXT_LABEL[target],
      { type: 'warning', confirmButtonText: '确认', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await billingApi.updateOrder(row.id, { status: target })
  ElMessage.success('状态已更新')
  await load()
}

async function onPay(row) {
  // 付款是花真钱的一步，不能单击就走：确认框里把单号和金额摆明，扣完再回显余额
  try {
    await ElMessageBox.confirm(
      `订单 ${row.order_no}：从钱包余额支付 ¥ ${formatAmount(row.total_amount)}？`,
      '支付确认',
      { type: 'warning', confirmButtonText: '确认支付', cancelButtonText: '再想想' },
    )
  } catch {
    return
  }
  paying.value = row.id
  try {
    const receipt = await billingApi.payOrder(row.id)
    ElMessage.success(
      `已支付 ¥ ${formatAmount(receipt.amount)}，余额剩 ¥ ${formatAmount(receipt.balance_after)}`,
    )
    await load()
  } finally {
    paying.value = 0
  }
}

onMounted(async () => {
  if (canPickCustomer.value) {
    customers.value = await userApi.customerOptions()
    createForm.customer_id = customers.value[0]?.id ?? null
  }
  await Promise.all([load(), loadOrderOptions()])
})
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="订单管理" subtitle="算力服务订单列表">
      <template #extra>
        <el-select
          v-model="query.keyword"
          clearable
          filterable
          placeholder="订单号"
          style="width: 200px"
          @change="onSearch"
        >
          <el-option
            v-for="item in orderOptions"
            :key="item.id"
            :label="item.order_no"
            :value="item.order_no"
          />
        </el-select>
        <el-select
          v-if="canPickCustomer"
          v-model="query.customer_id"
          clearable
          filterable
          placeholder="客户"
          style="width: 170px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option v-for="item in customers" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
        <el-select
          v-model="query.billing_type"
          clearable
          placeholder="计费方式"
          style="width: 130px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option
            v-for="(label, value) in BILLING_TYPES"
            :key="value"
            :label="label"
            :value="value"
          />
        </el-select>
        <el-select
          v-model="query.status"
          clearable
          placeholder="订单状态"
          style="width: 130px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option
            v-for="(label, value) in ORDER_STATUSES"
            :key="value"
            :label="label"
            :value="value"
          />
        </el-select>
        <el-button v-if="canManage" type="primary" style="margin-left: 8px" @click="openCreate">
          新建订单
        </el-button>
      </template>

      <el-alert
        v-if="isCustomer"
        type="info"
        :closable="false"
        show-icon
        title="当前仅展示本账号的订单；提交任务时已自动出单并从余额扣款，待支付的订单可直接用余额支付，余额请到「客户中心 - 消费概览」充值"
        class="order__scope"
      />

      <el-table :data="result.items" border stripe>
        <el-table-column prop="order_no" label="订单号" min-width="160" />
        <el-table-column v-if="!isCustomer" label="客户" min-width="140">
          <template #default="{ row }">{{ customerName(row.customer_id) }}</template>
        </el-table-column>
        <el-table-column label="计费方式" width="110">
          <template #default="{ row }">{{ labelOf(BILLING_TYPES, row.billing_type) }}</template>
        </el-table-column>
        <el-table-column label="来源" width="100">
          <template #default="{ row }">{{ labelOf(ORDER_SOURCES, row.source) }}</template>
        </el-table-column>
        <el-table-column label="单价" min-width="110">
          <template #default="{ row }">¥ {{ formatAmount(row.unit_price) }}</template>
        </el-table-column>
        <el-table-column label="金额" min-width="120">
          <template #default="{ row }">¥ {{ formatAmount(row.total_amount) }}</template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="ORDER_STATUS_TAGS[row.status] || 'info'" size="small">
              {{ labelOf(ORDER_STATUSES, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" min-width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column v-if="showActions" label="操作" width="120" fixed="right">
          <template #default="{ row }">
            <template v-if="canManage">
              <el-button v-if="nextStatus(row.status)" link type="primary" @click="onAdvance(row)">
                {{ NEXT_LABEL[nextStatus(row.status)] }}
              </el-button>
              <span v-else class="order__done">已结清</span>
            </template>
            <template v-else>
              <el-button
                v-if="row.status === 'unpaid'"
                link
                type="primary"
                :loading="paying === row.id"
                @click="onPay(row)"
              >
                余额支付
              </el-button>
              <span v-else class="order__done">已付清</span>
            </template>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="query.page"
        :page-size="query.page_size"
        :total="result.total"
        layout="total, prev, pager, next"
        class="order__pager"
        @current-change="load"
      />
      <el-empty v-if="!result.items.length" description="暂无订单" />
    </PageCard>

    <el-dialog v-model="createVisible" title="新建订单" width="460px" append-to-body>
      <el-form :model="createForm" label-width="96px">
        <el-form-item label="客户" required>
          <el-select
            v-model="createForm.customer_id"
            filterable
            placeholder="选择客户"
            style="width: 100%"
            @change="onCustomerChange"
          >
            <el-option v-for="item in customers" :key="item.id" :label="item.name" :value="item.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="关联任务" required>
          <el-select
            v-model="createForm.job_id"
            filterable
            :loading="jobsLoading"
            placeholder="选择该客户的任务"
            style="width: 100%"
          >
            <el-option
              v-for="item in jobs"
              :key="item.id"
              :label="`${item.job_no}（${labelOf(JOB_STATUSES, item.status)}）`"
              :value="item.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="计费方式">
          <el-select v-model="createForm.billing_type" style="width: 100%">
            <el-option
              v-for="(label, value) in BILLING_TYPES"
              :key="value"
              :label="label"
              :value="value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="单价">
          <el-input-number v-model="createForm.unit_price" :min="0" :precision="4" />
        </el-form-item>
        <el-form-item label="总金额">
          <el-input-number v-model="createForm.total_amount" :min="0" :precision="4" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="onCreate">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.order__scope {
  margin-bottom: var(--acc-gap-base);
}

.order__pager {
  justify-content: flex-end;
  margin-top: var(--acc-gap-base);
}

.order__done {
  color: var(--acc-text-secondary);
  font-size: 12px;
}
</style>
