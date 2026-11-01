<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import { BILLING_TYPES, billingApi, labelOf, toOptions } from '@/api'
import PageCard from '@/components/PageCard.vue'
import { usePermission } from '@/composables/usePermission'
import { formatAmount } from '@/utils/format'

/**
 * 算力服务套餐（价目表）。
 * 套餐存在 t_service_plan 里，管理员/运维可增改删；客户与只读角色只看价目。
 * 订单表存的是下单当时的单价快照，所以这里改价或下架套餐都不会动到已出的账单。
 */
const plans = ref([])
const loading = ref(false)

/** 不同计费方式的单价口径不同，展示单位要跟后端描述一致 */
const PRICE_UNIT = { hourly: '元/GPU·时', metered: '元/GB·时', package: '元/月' }

const { has } = usePermission()
const canManage = computed(() => has('billing:manage'))

const typeOptions = toOptions(BILLING_TYPES)
const dialogVisible = ref(false)
const submitting = ref(false)
const editingId = ref(null)
const form = reactive({
  code: '',
  name: '',
  billing_type: 'hourly',
  unit_price: 0,
  description: '',
})

async function load() {
  loading.value = true
  try {
    plans.value = await billingApi.plans()
  } finally {
    loading.value = false
  }
}

function resetForm(plan) {
  Object.assign(form, {
    code: plan?.code ?? '',
    name: plan?.name ?? '',
    billing_type: plan?.billing_type ?? 'hourly',
    unit_price: Number(plan?.unit_price ?? 0),
    description: plan?.description ?? '',
  })
}

function onCreate() {
  editingId.value = null
  resetForm(null)
  dialogVisible.value = true
}

function onEdit(plan) {
  editingId.value = plan.id
  resetForm(plan)
  dialogVisible.value = true
}

async function onSubmit() {
  if (!form.code.trim() || !form.name.trim()) {
    ElMessage.warning('套餐编码与名称必填')
    return
  }
  if (!form.description.trim()) {
    ElMessage.warning('请填写套餐说明')
    return
  }
  submitting.value = true
  try {
    if (editingId.value) {
      await billingApi.updatePlan(editingId.value, {
        name: form.name,
        billing_type: form.billing_type,
        unit_price: form.unit_price,
        description: form.description,
      })
      ElMessage.success('套餐已更新')
    } else {
      await billingApi.createPlan({ ...form })
      ElMessage.success('套餐已创建')
    }
    dialogVisible.value = false
    await load()
  } finally {
    submitting.value = false
  }
}

async function onRemove(plan) {
  try {
    await ElMessageBox.confirm(
      `确认下架套餐「${plan.name}」？历史订单保留下单时的单价快照，账单金额不受影响。`,
      '删除确认',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await billingApi.removePlan(plan.id)
  ElMessage.success('套餐已删除')
  await load()
}

onMounted(load)
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="算力服务套餐" subtitle="包时 / 按量 / 套餐三种计费方式">
      <template #extra>
        <el-button v-if="canManage" type="primary" @click="onCreate">新增套餐</el-button>
      </template>

      <div class="plan">
        <div v-for="plan in plans" :key="plan.code" class="plan__card">
          <div class="plan__head">
            <h4 class="plan__name">{{ plan.name }}</h4>
            <div v-if="canManage" class="plan__ops">
              <el-button link type="primary" @click="onEdit(plan)">编辑</el-button>
              <el-button link type="danger" @click="onRemove(plan)">删除</el-button>
            </div>
          </div>
          <p class="plan__price">
            ¥ {{ formatAmount(plan.unit_price) }}
            <span class="plan__unit">{{ PRICE_UNIT[plan.billing_type] || '元' }}</span>
          </p>
          <p class="plan__desc">{{ plan.description }}</p>
          <el-tag size="small">{{ labelOf(BILLING_TYPES, plan.billing_type) }}</el-tag>
          <span class="plan__code">{{ plan.code }}</span>
        </div>
        <el-empty v-if="!plans.length" description="暂无套餐" />
      </div>
    </PageCard>

    <el-dialog v-model="dialogVisible" :title="editingId ? '编辑套餐' : '新增套餐'" width="480px">
      <el-form :model="form" label-width="96px">
        <el-form-item label="套餐编码">
          <el-input
            v-model="form.code"
            :disabled="Boolean(editingId)"
            placeholder="如 gpu-hourly"
            maxlength="64"
          />
        </el-form-item>
        <el-form-item label="套餐名称">
          <el-input v-model="form.name" placeholder="如 GPU 按时计费" maxlength="128" />
        </el-form-item>
        <el-form-item label="计费方式">
          <el-select v-model="form.billing_type" style="width: 100%">
            <el-option
              v-for="item in typeOptions"
              :key="item.value"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="单价">
          <el-input-number v-model="form.unit_price" :min="0.0001" :max="1000000" :precision="4" />
          <span class="plan__priceunit">{{ PRICE_UNIT[form.billing_type] || '元' }}</span>
        </el-form-item>
        <el-form-item label="套餐说明">
          <el-input
            v-model="form.description"
            type="textarea"
            :rows="3"
            maxlength="255"
            show-word-limit
            placeholder="面向客户的价目说明，例如适用场景与计费口径"
          />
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
.plan {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: var(--acc-gap-base);
}

.plan__card {
  padding: var(--acc-gap-base);
  background-color: var(--acc-bg-layout);
  border: 1px solid var(--acc-border-color);
  border-radius: var(--acc-radius-base);
}

.plan__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.plan__name {
  margin: 0;
  font-size: 15px;
}

.plan__price {
  margin: var(--acc-gap-sm) 0;
  font-size: 22px;
  font-weight: 600;
  color: var(--acc-color-primary);
}

.plan__unit {
  margin-left: var(--acc-gap-sm);
  font-size: 12px;
  font-weight: 400;
  color: var(--acc-text-secondary);
}

.plan__desc {
  margin: 0 0 var(--acc-gap-sm);
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.plan__code {
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.plan__priceunit {
  margin-left: var(--acc-gap-sm);
  font-size: 12px;
  color: var(--acc-text-secondary);
}
</style>
