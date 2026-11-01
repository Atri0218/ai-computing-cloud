<script setup>
import { ElMessage } from 'element-plus'
import { onMounted, reactive, ref } from 'vue'

import { labelOf, poolApi, POOL_TYPES, userApi } from '@/api'
import PageCard from '@/components/PageCard.vue'

/**
 * 配额分配：后端用 SELECT ... FOR UPDATE 锁行保证并发安全，
 * 前端只提交“给谁、在哪个池、预留多少”，不需要先读余量再自己算。
 * 池与客户都做成下拉：手填 ID 等于把「选错客户」这种事故留给用户。
 */
const pools = ref([])
const customers = ref([])
const submitting = ref(false)
const form = reactive({ pool_id: null, customer_id: null, gpu_num: 0, cpu_num: 0 })

async function load() {
  const [poolPage, customerList] = await Promise.all([
    poolApi.list({ page: 1, page_size: 200, status: 'active' }),
    userApi.customerOptions(),
  ])
  pools.value = poolPage.items
  customers.value = customerList
  // 默认选第一项，省一次「先选池再提交」的空跑
  form.pool_id = pools.value[0]?.id ?? null
  form.customer_id = customers.value[0]?.id ?? null
}

async function onSubmit() {
  if (!form.pool_id || !form.customer_id) {
    ElMessage.warning('请选择资源池与客户')
    return
  }
  if (form.gpu_num === 0 && form.cpu_num === 0) {
    ElMessage.warning('GPU 与 CPU 分配量不能同时为 0')
    return
  }
  submitting.value = true
  try {
    const pool = await poolApi.allocate(form)
    ElMessage.success(`分配成功，${pool.pool_name} 当前 GPU 占用 ${pool.used_gpu}`)
  } finally {
    submitting.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="acc-page">
    <PageCard title="配额分配" subtitle="为客户在指定资源池预留算力">
      <el-form :model="form" label-width="110px" style="max-width: 480px">
        <el-form-item label="资源池">
          <el-select v-model="form.pool_id" placeholder="选择资源池" style="width: 100%">
            <el-option
              v-for="item in pools"
              :key="item.id"
              :label="`${item.pool_name}（${labelOf(POOL_TYPES, item.pool_type)} · GPU ${item.used_gpu}/${item.total_gpu}）`"
              :value="item.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="客户">
          <el-select
            v-model="form.customer_id"
            filterable
            placeholder="选择客户"
            style="width: 100%"
          >
            <el-option
              v-for="item in customers"
              :key="item.id"
              :label="item.name"
              :value="item.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="GPU 数量">
          <el-input-number v-model="form.gpu_num" :min="0" />
        </el-form-item>
        <el-form-item label="CPU 核数">
          <el-input-number v-model="form.cpu_num" :min="0" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="submitting" @click="onSubmit">确认分配</el-button>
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
  </div>
</template>

<style scoped></style>
