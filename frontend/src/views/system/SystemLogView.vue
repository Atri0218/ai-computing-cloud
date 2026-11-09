<script setup>
import { onMounted, reactive, ref } from 'vue'

import { logApi } from '@/api'
import PageCard from '@/components/PageCard.vue'
import { formatDateTime } from '@/utils/format'

const activeTab = ref('audit')
const auditLoading = ref(false)
const systemLoading = ref(false)
const auditPage = ref({ items: [], total: 0, page: 1, page_size: 20 })
const systemLogs = ref([])

const auditQuery = reactive({
  page: 1,
  page_size: 20,
  module: '',
  action: '',
  success: null,
  keyword: '',
  request_id: '',
  trace_id: '',
  time_range: [],
})

const systemQuery = reactive({
  level: '',
  event: '',
  keyword: '',
  request_id: '',
  limit: 100,
})

function clean(params) {
  return Object.fromEntries(
    Object.entries(params).filter(([, value]) => value !== '' && value !== null && value !== undefined),
  )
}

async function loadAudit(page = 1) {
  auditLoading.value = true
  try {
    const query = clean({ ...auditQuery, page })
    if (auditQuery.time_range?.length === 2) {
      query.start_time = auditQuery.time_range[0]
      query.end_time = auditQuery.time_range[1]
    }
    delete query.time_range
    auditPage.value = await logApi.audit(query)
  } finally {
    auditLoading.value = false
  }
}

async function loadSystem() {
  systemLoading.value = true
  try {
    systemLogs.value = await logApi.system(clean(systemQuery))
  } finally {
    systemLoading.value = false
  }
}

function searchAudit() {
  auditQuery.page = 1
  void loadAudit(1)
}

function resetAudit() {
  Object.assign(auditQuery, {
    module: '',
    action: '',
    success: null,
    keyword: '',
    request_id: '',
    trace_id: '',
    time_range: [],
  })
  void searchAudit()
}

function pretty(value) {
  return value ? JSON.stringify(value, null, 2) : '-'
}

function levelType(level) {
  if (level === 'ERROR' || level === 'CRITICAL') return 'danger'
  if (level === 'WARNING') return 'warning'
  return 'success'
}

onMounted(() => {
  void loadAudit()
  void loadSystem()
})
</script>

<template>
  <div class="acc-page">
    <PageCard title="日志中心" subtitle="按 request_id / trace_id 串联用户行为、系统事件和 Agent 执行">
      <el-tabs v-model="activeTab">
        <el-tab-pane label="用户行为日志" name="audit">
          <div class="log-filters">
            <el-input v-model="auditQuery.keyword" clearable placeholder="用户 / 路径 / 资源 / 摘要" />
            <el-input v-model="auditQuery.module" clearable placeholder="模块，如 jobs" />
            <el-input v-model="auditQuery.action" clearable placeholder="动作，如 jobs.hold" />
            <el-select v-model="auditQuery.success" clearable placeholder="结果">
              <el-option label="成功" :value="true" />
              <el-option label="失败" :value="false" />
            </el-select>
            <el-date-picker
              v-model="auditQuery.time_range"
              type="datetimerange"
              value-format="YYYY-MM-DDTHH:mm:ss"
              range-separator="至"
              start-placeholder="开始时间"
              end-placeholder="结束时间"
            />
            <el-input v-model="auditQuery.request_id" clearable placeholder="request_id" />
            <el-input v-model="auditQuery.trace_id" clearable placeholder="trace_id" />
            <el-button type="primary" :loading="auditLoading" @click="searchAudit">查询</el-button>
            <el-button @click="resetAudit">重置</el-button>
          </div>

          <el-table v-loading="auditLoading" :data="auditPage.items" border stripe>
            <el-table-column type="expand">
              <template #default="{ row }">
                <div class="log-detail">
                  <p><strong>请求编号：</strong>{{ row.request_id }}</p>
                  <p><strong>Trace ID：</strong>{{ row.trace_id || '-' }}</p>
                  <p><strong>User-Agent：</strong>{{ row.user_agent || '-' }}</p>
                  <p><strong>变更前：</strong></p>
                  <pre>{{ pretty(row.before_data) }}</pre>
                  <p><strong>变更后：</strong></p>
                  <pre>{{ pretty(row.after_data) }}</pre>
                  <p><strong>元数据：</strong></p>
                  <pre>{{ pretty(row.metadata) }}</pre>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="时间" min-width="170">
              <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
            </el-table-column>
            <el-table-column label="用户" min-width="130">
              <template #default="{ row }">{{ row.username || '-' }} / {{ row.role || '-' }}</template>
            </el-table-column>
            <el-table-column prop="module" label="模块" min-width="100" />
            <el-table-column prop="action" label="动作" min-width="150" />
            <el-table-column prop="summary" label="操作摘要" min-width="220" show-overflow-tooltip />
            <el-table-column label="资源" min-width="150">
              <template #default="{ row }">
                {{ row.resource_type || '-' }} / {{ row.resource_no || row.resource_id || '-' }}
              </template>
            </el-table-column>
            <el-table-column label="结果" width="100">
              <template #default="{ row }">
                <el-tag :type="row.success ? 'success' : 'danger'">
                  {{ row.status_code }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="duration_ms" label="耗时" width="90">
              <template #default="{ row }">{{ row.duration_ms }} ms</template>
            </el-table-column>
            <el-table-column prop="ip_address" label="IP" min-width="120" />
          </el-table>
          <el-pagination
            v-model:current-page="auditPage.page"
            :page-size="auditPage.page_size"
            :total="auditPage.total"
            layout="total, prev, pager, next"
            class="log-pager"
            @current-change="loadAudit"
          />
          <el-empty v-if="!auditPage.items.length" description="暂无用户行为日志" />
        </el-tab-pane>

        <el-tab-pane label="系统运行日志" name="system">
          <div class="log-filters">
            <el-select v-model="systemQuery.level" clearable placeholder="级别">
              <el-option label="INFO" value="INFO" />
              <el-option label="WARNING" value="WARNING" />
              <el-option label="ERROR" value="ERROR" />
            </el-select>
            <el-input v-model="systemQuery.event" clearable placeholder="事件，如 request.failed" />
            <el-input v-model="systemQuery.keyword" clearable placeholder="消息 / logger" />
            <el-input v-model="systemQuery.request_id" clearable placeholder="request_id" />
            <el-button type="primary" :loading="systemLoading" @click="loadSystem">查询</el-button>
          </div>

          <el-table v-loading="systemLoading" :data="systemLogs" border stripe>
            <el-table-column type="expand">
              <template #default="{ row }">
                <pre class="log-exception">{{ row.exception || '无异常堆栈' }}</pre>
              </template>
            </el-table-column>
            <el-table-column prop="timestamp" label="时间" min-width="190" />
            <el-table-column label="级别" width="100">
              <template #default="{ row }">
                <el-tag :type="levelType(row.level)">{{ row.level }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="event" label="事件" min-width="170" />
            <el-table-column prop="component" label="组件" min-width="110" />
            <el-table-column prop="logger" label="Logger" min-width="150" />
            <el-table-column prop="message" label="消息" min-width="260" show-overflow-tooltip />
            <el-table-column prop="request_id" label="请求 ID" min-width="150" />
          </el-table>
          <el-empty v-if="!systemLogs.length" description="暂无系统日志" />
        </el-tab-pane>
      </el-tabs>
    </PageCard>
  </div>
</template>

<style scoped>
.log-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: var(--acc-gap-base);
}

.log-filters > .el-input,
.log-filters > .el-select {
  width: 190px;
}

.log-detail {
  padding: 6px 18px;
}

.log-detail pre,
.log-exception {
  max-height: 260px;
  padding: 10px;
  overflow: auto;
  font-size: 12px;
  white-space: pre-wrap;
  background: var(--el-fill-color-light);
  border-radius: 6px;
}

.log-pager {
  margin-top: 16px;
  justify-content: flex-end;
}
</style>
