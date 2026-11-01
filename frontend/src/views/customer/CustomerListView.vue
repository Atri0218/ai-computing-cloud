<script setup>
import { onMounted, reactive, ref } from 'vue'

import { labelOf, USER_ROLES, USER_STATUSES, userApi } from '@/api'
import PageCard from '@/components/PageCard.vue'
import { formatDateTime } from '@/utils/format'

/**
 * 客户列表：复用 t_user（role=customer），后端没有独立客户表。
 * 之前这里写着「演示用静态数据」永远渲染空表，等于把已就绪的 /users 接口浪费掉了。
 */
const EMPTY_PAGE = { items: [], total: 0, page: 1, page_size: 20 }

const query = reactive({ page: 1, page_size: 20, role: 'customer', keyword: null, status: null })
const result = ref({ ...EMPTY_PAGE })
const loading = ref(false)

async function load() {
  loading.value = true
  try {
    const params = Object.fromEntries(
      Object.entries(query).filter(([, value]) => value !== null && value !== undefined && value !== ''),
    )
    result.value = await userApi.list(params)
  } finally {
    loading.value = false
  }
}

function onSearch() {
  query.page = 1
  load()
}

onMounted(load)
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="客户列表" subtitle="算力服务客户档案">
      <template #extra>
        <el-input
          v-model="query.keyword"
          clearable
          placeholder="账号 / 姓名"
          style="width: 180px"
          @keyup.enter="onSearch"
          @clear="onSearch"
        />
        <el-select
          v-model="query.status"
          clearable
          placeholder="状态"
          style="width: 120px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option
            v-for="(label, value) in USER_STATUSES"
            :key="value"
            :label="label"
            :value="value"
          />
        </el-select>
        <el-button type="primary" style="margin-left: 8px" @click="onSearch">查询</el-button>
      </template>

      <el-table :data="result.items" border stripe>
        <el-table-column prop="id" label="ID" width="80" />
        <el-table-column prop="username" label="客户账号" min-width="140" />
        <el-table-column label="客户名称" min-width="140">
          <template #default="{ row }">{{ row.real_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="联系电话" min-width="140">
          <template #default="{ row }">{{ row.phone || '-' }}</template>
        </el-table-column>
        <el-table-column label="角色" width="130">
          <template #default="{ row }">{{ labelOf(USER_ROLES, row.role) }}</template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="row.status === 'enabled' ? 'success' : 'info'" size="small">
              {{ labelOf(USER_STATUSES, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="注册时间" min-width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="query.page"
        :page-size="query.page_size"
        :total="result.total"
        layout="total, prev, pager, next"
        class="customer__pager"
        @current-change="load"
      />
      <el-empty v-if="!result.items.length" description="暂无客户，可在登录页注册" />
    </PageCard>
  </div>
</template>

<style scoped>
.customer__pager {
  justify-content: flex-end;
  margin-top: var(--acc-gap-base);
}
</style>
