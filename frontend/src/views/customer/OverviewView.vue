<script setup>
import { ElMessage } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import { billingApi, labelOf, userApi, WALLET_TXN_KINDS, WALLET_TXN_KIND_TAGS } from '@/api'
import { useCustomerScope } from '@/composables/useCustomerScope'
import { usePermission } from '@/composables/usePermission'
import PageCard from '@/components/PageCard.vue'
import { formatAmount, formatDateTime } from '@/utils/format'

/**
 * 消费概览：订单金额汇总 + 钱包余额与流水。
 *
 * 钱包是「提交任务先扣钱」这套预付口径的入口：余额为 0 就提交不了任务，
 * 所以这一页必须能就地充值，而不是让人去找管理员代录一笔。
 * 后台角色（admin/operator）也能看和代客充值，但接口要求指名 customer_id，
 * 没选客户时（"全部客户"）余额这一栏没有对应主体，直接不查。
 */
const EMPTY_PAGE = { items: [], total: 0, page: 1, page_size: 10 }

const { isCustomer, selfId, selfName, canPickCustomer } = useCustomerScope()
const { has } = usePermission()
const canPay = computed(() => has('billing:pay'))
const customers = ref([])
const customerId = ref(null)
const summary = ref(null)
const wallet = ref(null)
const txns = ref({ ...EMPTY_PAGE })
const loading = ref(false)

const txnQuery = reactive({ page: 1, page_size: 10 })

const rechargeVisible = ref(false)
const recharging = ref(false)
const rechargeForm = reactive({ amount: 1000, remark: '线上充值' })

/** 后台角色查的是"别人"的钱包，必须把 customer_id 带上；客户带了也会被后端改回本人 */
function targetParams() {
  return isCustomer.value ? {} : { customer_id: customerId.value }
}

async function loadTxns() {
  if (!customerId.value) return
  txns.value = await billingApi.walletTransactions({
    page: txnQuery.page,
    page_size: txnQuery.page_size,
    ...targetParams(),
  })
}

async function loadWallet() {
  if (!customerId.value) {
    wallet.value = null
    txns.value = { ...EMPTY_PAGE }
    return
  }
  wallet.value = await billingApi.wallet(targetParams().customer_id)
  await loadTxns()
}

async function load() {
  loading.value = true
  try {
    summary.value = await billingApi.summary(customerId.value ?? undefined)
    await loadWallet()
  } finally {
    loading.value = false
  }
}

function onPickCustomer() {
  txnQuery.page = 1
  load()
}

function openRecharge() {
  rechargeVisible.value = true
}

async function onRecharge() {
  recharging.value = true
  try {
    wallet.value = await billingApi.recharge({ ...rechargeForm, ...targetParams() })
    ElMessage.success(`充值成功，当前余额 ¥ ${formatAmount(wallet.value.balance)}`)
    rechargeVisible.value = false
    txnQuery.page = 1
    await loadTxns()
  } finally {
    recharging.value = false
  }
}

onMounted(async () => {
  if (isCustomer.value) {
    customerId.value = selfId.value
  } else if (canPickCustomer.value) {
    customers.value = await userApi.customerOptions()
  }
  await load()
})
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="消费概览" subtitle="客户订单与金额汇总">
      <template #extra>
        <el-select
          v-if="canPickCustomer"
          v-model="customerId"
          clearable
          filterable
          placeholder="全部客户"
          style="width: 200px"
          @change="onPickCustomer"
        >
          <el-option v-for="item in customers" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
        <span v-else class="overview__who">{{ selfName }}</span>
        <el-button type="primary" style="margin-left: 8px" @click="load">查询</el-button>
      </template>

      <el-descriptions v-if="summary" :column="2" border>
        <el-descriptions-item label="订单数">{{ summary.order_count }}</el-descriptions-item>
        <el-descriptions-item label="累计消费">
          ¥ {{ formatAmount(summary.total_amount) }}
        </el-descriptions-item>
        <el-descriptions-item label="已付">¥ {{ formatAmount(summary.paid_amount) }}</el-descriptions-item>
        <el-descriptions-item label="待付">
          ¥ {{ formatAmount(summary.unpaid_amount) }}
        </el-descriptions-item>
      </el-descriptions>
      <el-empty v-else description="暂无消费数据" />
    </PageCard>

    <PageCard
      v-if="wallet"
      title="钱包余额"
      subtitle="提交任务时按运行时长上限从这里预付，提前结束退差额回余额"
    >
      <template #extra>
        <el-button v-if="canPay" type="primary" @click="openRecharge">充值</el-button>
      </template>

      <div class="overview__balance">
        <span class="overview__balance-label">可用余额</span>
        <span class="overview__balance-value">¥ {{ formatAmount(wallet.balance) }}</span>
        <span class="overview__balance-unit">{{ wallet.currency }}</span>
      </div>

      <el-table :data="txns.items" border stripe>
        <el-table-column label="类型" width="100">
          <template #default="{ row }">
            <el-tag :type="WALLET_TXN_KIND_TAGS[row.kind] || 'info'" size="small">
              {{ labelOf(WALLET_TXN_KINDS, row.kind) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="金额" min-width="110">
          <template #default="{ row }">¥ {{ formatAmount(row.amount) }}</template>
        </el-table-column>
        <el-table-column label="变动后余额" min-width="120">
          <template #default="{ row }">¥ {{ formatAmount(row.balance_after) }}</template>
        </el-table-column>
        <el-table-column prop="order_no" label="订单号" min-width="160">
          <template #default="{ row }">{{ row.order_no || '-' }}</template>
        </el-table-column>
        <el-table-column prop="remark" label="说明" min-width="220" show-overflow-tooltip />
        <el-table-column label="时间" min-width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="txnQuery.page"
        :page-size="txnQuery.page_size"
        :total="txns.total"
        layout="total, prev, pager, next"
        class="overview__pager"
        @current-change="loadTxns"
      />
      <el-empty v-if="!txns.items.length" description="暂无流水" />
    </PageCard>

    <el-dialog v-model="rechargeVisible" title="钱包充值" width="420px" append-to-body>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="平台内模拟入账，不接支付网关；充值逐笔留痕，可在流水里核对"
        class="overview__tip"
      />
      <el-form :model="rechargeForm" label-width="88px">
        <el-form-item label="充值金额">
          <el-input-number v-model="rechargeForm.amount" :min="1" :max="1000000" :precision="2" />
          <span class="overview__hint">元</span>
        </el-form-item>
        <el-form-item label="入账说明">
          <el-input v-model="rechargeForm.remark" maxlength="255" placeholder="如 线上充值 / 线下汇款" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="rechargeVisible = false">取消</el-button>
        <el-button type="primary" :loading="recharging" @click="onRecharge">确认充值</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.overview__who {
  color: var(--acc-text-secondary);
  font-size: 13px;
}

.overview__balance {
  align-items: baseline;
  display: flex;
  margin-bottom: var(--acc-gap-base);
}

.overview__balance-label {
  color: var(--acc-text-secondary);
  font-size: 13px;
  margin-right: 8px;
}

.overview__balance-value {
  color: var(--acc-color-primary);
  font-size: 28px;
  font-weight: 600;
}

.overview__balance-unit {
  color: var(--acc-text-secondary);
  font-size: 12px;
  margin-left: 6px;
}

.overview__pager {
  justify-content: flex-end;
  margin-top: var(--acc-gap-base);
}

.overview__tip {
  margin-bottom: var(--acc-gap-base);
}

.overview__hint {
  color: var(--acc-text-secondary);
  font-size: 12px;
  margin-left: var(--acc-gap-sm);
}
</style>
