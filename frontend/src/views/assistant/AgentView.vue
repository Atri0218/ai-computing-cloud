<script setup>
import { ElMessage } from 'element-plus'
import { computed, onMounted, ref } from 'vue'

import MarkdownLite from '@/components/MarkdownLite.vue'
import PageCard from '@/components/PageCard.vue'
import { agentApi } from '@/api'

const ARCH_LABELS = {
  react: 'ReAct 循环',
  plan_execute: 'Plan & Execute',
  router_skill: 'Router + Skill',
}
const ACTION_LABELS = {
  job_cancel: '取消算力任务',
  job_priority: '调整排队优先级',
  job_hold: '暂停调度并保留排队',
  job_resume: '恢复任务调度',
  job_migrate: '迁移到其他资源池并恢复',
}
const ACTION_STATUS_LABELS = {
  pending_confirmation: '待确认',
  executing: '执行中',
  submitted: '已提交',
  succeeded: '已完成',
  rejected: '已撤销',
  failed: '失败',
  expired: '已过期',
}

const agents = ref([])
const selectedKey = ref('')
const question = ref('')
const loading = ref(false)
const result = ref(null)
const actionLoading = ref(null)
const actionResults = ref({})
const approvalVisible = ref(false)
const approvalAction = ref(null)
const actionRecords = ref({ items: [], total: 0, page: 1, page_size: 20 })
const actionRecordLoading = ref(false)

const selected = computed(() => agents.value.find((item) => item.key === selectedKey.value))
const proposedActions = computed(() =>
  (result.value?.steps ?? [])
    .filter((step) => step.tool_name === 'create_action_proposal' && step.result?.action_no)
    .map((step) => actionResults.value[step.result.id] ?? step.result),
)

function chooseAgent(agent) {
  selectedKey.value = agent.key
  result.value = null
  actionResults.value = {}
  approvalAction.value = null
  approvalVisible.value = false
  question.value = agent.sample_questions?.[0] ?? ''
}

async function confirmAction(action) {
  actionLoading.value = action.id
  try {
    const updated = await agentApi.confirmAction(action.id, action.action_no)
    actionResults.value = { ...actionResults.value, [action.id]: updated }
    ElMessage.success(`${updated.action_no} 已执行并完成结果验证`)
    approvalVisible.value = false
    await loadActionRecords()
  } finally {
    actionLoading.value = null
  }
}

async function rejectAction(action) {
  actionLoading.value = action.id
  try {
    const updated = await agentApi.rejectAction(action.id, action.action_no)
    actionResults.value = { ...actionResults.value, [action.id]: updated }
    ElMessage.info('已撤销该处置动作，未修改业务数据')
    approvalVisible.value = false
    await loadActionRecords()
  } finally {
    actionLoading.value = null
  }
}

function actionLabel(action) {
  return ACTION_LABELS[action?.action_type] ?? action?.action_type ?? '业务动作'
}

function actionImpact(action) {
  const impacts = {
    job_cancel: '任务进入取消终态，并释放已占用的 GPU/CPU。',
    job_priority: '只改变排队顺序，不改变当前资源配置。',
    job_hold: '解除当前资源占用，任务保留在真实排队队列，恢复前不会自动起调。',
    job_resume: '重新校验资源池余量，占用 GPU/CPU 并进入运行中。',
    job_migrate: '解除当前池的排队关系，迁移到目标池，校验余量后在目标池运行。',
  }
  return impacts[action?.action_type] ?? '将修改对应业务记录，请核对目标和参数。'
}

function openApproval(action) {
  approvalAction.value = action
  approvalVisible.value = true
}

function proposedFromRun(run) {
  return (run?.steps ?? [])
    .filter((step) => step.tool_name === 'create_action_proposal' && step.result?.action_no)
    .map((step) => actionResults.value[step.result.id] ?? step.result)
    .filter((action) => action.status === 'pending_confirmation')
}

async function loadActionRecords(page = 1) {
  actionRecordLoading.value = true
  try {
    actionRecords.value = await agentApi.actions({ page, page_size: 20 })
  } finally {
    actionRecordLoading.value = false
  }
}

function actionStatusType(status) {
  if (['succeeded', 'submitted'].includes(status)) return 'success'
  if (status === 'failed') return 'danger'
  if (['rejected', 'expired'].includes(status)) return 'info'
  return 'warning'
}

async function loadCatalog() {
  agents.value = await agentApi.catalog()
  if (agents.value.length) chooseAgent(agents.value[0])
}

async function runAgent() {
  const text = question.value.trim()
  if (!text || !selected.value) return
  loading.value = true
  result.value = null
  try {
    result.value = await agentApi.run(selected.value.key, { question: text, top_k: 5 })
    const pending = proposedFromRun(result.value)
    if (pending.length) openApproval(pending[0])
    if (result.value.status === 'stopped') {
      ElMessage.warning('Agent 已按执行边界停止')
    }
  } catch {
    // 请求层已经展示后端返回的具体原因
  } finally {
    loading.value = false
  }
}

function stepIcon(step) {
  if (step.kind === 'route') return '↗'
  if (step.kind === 'plan') return '≡'
  if (step.kind === 'tool_call') return '⚙'
  if (step.kind === 'tool_result') return step.success ? '✓' : '!'
  if (step.kind === 'replan') return '↻'
  if (step.kind === 'final') return '■'
  return '·'
}

function pretty(value) {
  if (value === null || value === undefined) return ''
  return JSON.stringify(value, null, 2)
}

onMounted(() => {
  loadCatalog()
  loadActionRecords()
})
</script>

<template>
  <div class="agent-page">
    <PageCard title="业务智能体" subtitle="模型真实选择工具；每一步参数、结果和停止原因都可审计">
      <div class="agent-grid">
        <button
          v-for="agent in agents"
          :key="agent.key"
          class="agent-card"
          :class="{ 'agent-card--active': selectedKey === agent.key }"
          type="button"
          @click="chooseAgent(agent)"
        >
          <span class="agent-card__arch">{{ ARCH_LABELS[agent.architecture] }}</span>
          <strong>{{ agent.name }}</strong>
          <span>{{ agent.description }}</span>
          <small>{{ agent.tools.length }} 个可见工具</small>
        </button>
      </div>

      <div v-if="selected" class="agent-workbench">
        <div class="agent-workbench__head">
          <div>
            <h3>{{ selected.name }}</h3>
            <p>{{ selected.description }}</p>
          </div>
          <el-tag>{{ ARCH_LABELS[selected.architecture] }}</el-tag>
        </div>

        <div v-if="selected.skills?.length" class="skill-card-grid">
          <article v-for="skill in selected.skills" :key="skill.key" class="skill-card">
            <div class="skill-card__head">
              <strong>{{ skill.name }}</strong>
              <el-tag size="small" effect="plain">独立 Skill</el-tag>
            </div>
            <p>{{ skill.description }}</p>
            <div class="skill-card__meta">
              <span>知识范围：{{ skill.knowledge_scope }}</span>
              <span>{{ skill.tools.length }} 个工具</span>
            </div>
          </article>
        </div>

        <div class="sample-row">
          <button
            v-for="sample in selected.sample_questions"
            :key="sample"
            type="button"
            class="sample-chip"
            @click="question = sample"
          >
            {{ sample }}
          </button>
        </div>

        <el-input
          v-model="question"
          type="textarea"
          :rows="3"
          maxlength="2000"
          resize="none"
          placeholder="描述任务。工具参数不足时 Agent 会先向你追问。"
        />
        <div class="run-row">
          <span>硬边界：最多 5 次工具调用，失败和超时会如实终止。</span>
          <el-button type="primary" :loading="loading" :disabled="!question.trim()" @click="runAgent">
            执行 Agent
          </el-button>
        </div>
      </div>
    </PageCard>

    <PageCard v-if="result" title="执行结果" :subtitle="`Run #${result.id} · Trace ${result.trace_id}`">
      <div class="result-meta">
        <el-tag :type="result.status === 'succeeded' ? 'success' : 'warning'">
          {{ result.status }}
        </el-tag>
        <el-tag effect="plain">工具 {{ result.tool_call_count }} 次</el-tag>
        <el-tag v-if="result.route_skill" effect="plain">Skill {{ result.route_skill }}</el-tag>
        <el-tag v-if="result.replan_count" effect="plain">重规划 {{ result.replan_count }} 次</el-tag>
      </div>

      <div class="agent-output">
        <MarkdownLite :text="result.final_answer || result.error_message || '没有最终答复'" />
      </div>

      <div v-if="proposedActions.length" class="action-list">
        <div class="action-list__title">Agent 已完成判断，以下业务动作等待管理员确认</div>
        <article v-for="action in proposedActions" :key="action.id" class="action-card">
          <div class="action-card__head">
            <div>
              <strong>{{ actionLabel(action) }}</strong>
              <p>{{ action.action_no }} · {{ action.summary }}</p>
            </div>
            <el-tag :type="action.status === 'succeeded' ? 'success' : action.status === 'submitted' ? 'primary' : action.status === 'rejected' ? 'info' : 'warning'">
              {{ action.status }}
            </el-tag>
          </div>
          <p>{{ action.reason }}</p>
          <pre>{{ pretty(action.payload) }}</pre>
          <div v-if="action.result" class="action-card__result">
            <strong>{{ action.result.business_status || action.result.status }}</strong>
            <pre>{{ pretty(action.result) }}</pre>
          </div>
          <div v-if="action.verification" class="action-card__verify">
            执行后验证：{{ action.verification.verified ? '通过' : '未通过' }}
            <pre>{{ pretty(action.verification) }}</pre>
          </div>
          <div v-if="action.status === 'pending_confirmation'" class="action-card__buttons">
            <el-button type="primary" :loading="actionLoading === action.id" @click="openApproval(action)">
              查看并确认
            </el-button>
            <el-button :loading="actionLoading === action.id" @click="rejectAction(action)">
              撤销
            </el-button>
          </div>
        </article>
      </div>

      <div v-if="result.citations?.length" class="citation-list">
        <span class="citation-list__title">知识库出处</span>
        <el-tag v-for="cite in result.citations" :key="`${cite.chunk_id}-${cite.ref_no}`" effect="plain">
          [{{ cite.ref_no }}] {{ cite.document_name }} · {{ cite.section_title || cite.chunk_id }}
          <span class="citation-list__ranks">
            · 向量 {{ cite.vector_rank ? `#${cite.vector_rank}` : '-' }}
            · BM25 {{ cite.keyword_rank ? `#${cite.keyword_rank}` : '-' }}
            · RRF {{ Number(cite.rrf_score ?? 0).toFixed(6) }}
          </span>
        </el-tag>
      </div>

      <el-collapse class="step-collapse">
        <el-collapse-item title="查看工具选择与执行步骤" name="steps">
          <div class="step-list">
            <div v-for="step in result.steps" :key="step.id" class="step-item">
              <span class="step-item__icon" :class="{ 'step-item__icon--bad': step.success === false }">
                {{ stepIcon(step) }}
              </span>
              <div class="step-item__body">
                <div class="step-item__head">
                  <strong>{{ step.kind }}</strong>
                  <span v-if="step.node">节点 {{ step.node }}</span>
                  <span v-if="step.tool_name">工具 {{ step.tool_name }}</span>
                  <span v-if="step.elapsed_ms !== null">{{ step.elapsed_ms }} ms</span>
                </div>
                <p v-if="step.detail">{{ step.detail }}</p>
                <pre v-if="step.arguments">{{ pretty(step.arguments) }}</pre>
                <pre v-if="step.result" class="step-item__result">{{ pretty(step.result) }}</pre>
                <p v-if="step.error_message" class="step-item__error">{{ step.error_message }}</p>
              </div>
            </div>
          </div>
        </el-collapse-item>
      </el-collapse>
    </PageCard>

    <PageCard
      title="Agent 处置单台账"
      subtitle="扩容申请、对账异常单、值班交接单以及任务/告警动作都在这里追踪"
    >
      <template #extra>
        <el-button :loading="actionRecordLoading" @click="loadActionRecords(actionRecords.page)">
          刷新
        </el-button>
      </template>
      <el-table v-loading="actionRecordLoading" :data="actionRecords.items" border stripe>
        <el-table-column type="expand">
          <template #default="{ row }">
            <div class="record-detail">
              <p><strong>判断摘要：</strong>{{ row.summary }}</p>
              <p><strong>判断依据：</strong>{{ row.reason }}</p>
              <p><strong>动作参数：</strong></p>
              <pre>{{ pretty(row.payload) }}</pre>
              <template v-if="row.result">
                <p><strong>真实执行结果：</strong></p>
                <pre>{{ pretty(row.result) }}</pre>
              </template>
              <template v-if="row.verification">
                <p><strong>执行后验证：</strong></p>
                <pre>{{ pretty(row.verification) }}</pre>
              </template>
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="action_no" label="处置单号" min-width="190" />
        <el-table-column label="业务动作" min-width="150">
          <template #default="{ row }">{{ actionLabel(row) }}</template>
        </el-table-column>
        <el-table-column label="业务单据" min-width="150">
          <template #default="{ row }">
            {{ row.result?.document_type ?? row.summary }}
          </template>
        </el-table-column>
        <el-table-column label="业务状态" min-width="170">
          <template #default="{ row }">
            {{ row.result?.business_status ?? '-' }}
          </template>
        </el-table-column>
        <el-table-column label="处置状态" width="110">
          <template #default="{ row }">
            <el-tag :type="actionStatusType(row.status)">
              {{ ACTION_STATUS_LABELS[row.status] ?? row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" min-width="170">
          <template #default="{ row }">
            {{ new Date(row.created_at).toLocaleString('zh-CN', { hour12: false }) }}
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!actionRecords.items.length" description="还没有 Agent 处置单" />
      <el-pagination
        v-if="actionRecords.total > actionRecords.page_size"
        v-model:current-page="actionRecords.page"
        :page-size="actionRecords.page_size"
        :total="actionRecords.total"
        layout="total, prev, pager, next"
        class="record-pager"
        @current-change="loadActionRecords"
      />
    </PageCard>

    <el-dialog
      v-model="approvalVisible"
      title="Agent 请求管理员确认"
      width="680px"
      :close-on-click-modal="false"
    >
      <template v-if="approvalAction">
        <el-alert
          type="warning"
          :closable="false"
          show-icon
          title="Agent 已完成真实数据判断，但尚未修改业务数据。"
          :description="`处置单 ${approvalAction.action_no}`"
        />
        <div class="approval-detail">
          <div>
            <span>建议动作</span>
            <strong>{{ actionLabel(approvalAction) }}</strong>
          </div>
          <div>
            <span>影响范围</span>
            <strong>{{ actionImpact(approvalAction) }}</strong>
          </div>
          <div>
            <span>判断摘要</span>
            <strong>{{ approvalAction.summary }}</strong>
          </div>
          <div>
            <span>判断依据</span>
            <strong>{{ approvalAction.reason }}</strong>
          </div>
        </div>
        <el-collapse>
          <el-collapse-item title="查看工具生成的完整参数" name="payload">
            <pre class="approval-payload">{{ pretty(approvalAction.payload) }}</pre>
          </el-collapse-item>
        </el-collapse>
      </template>
      <template #footer>
        <el-button :loading="actionLoading === approvalAction?.id" @click="rejectAction(approvalAction)">
          不执行
        </el-button>
        <el-button
          type="primary"
          :loading="actionLoading === approvalAction?.id"
          @click="confirmAction(approvalAction)"
        >
          确认执行并验证
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.agent-page {
  display: grid;
  gap: var(--acc-gap-base);
}

.agent-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
}

.agent-card {
  display: grid;
  gap: 9px;
  padding: 18px;
  text-align: left;
  color: var(--el-text-color-primary);
  cursor: pointer;
  background: var(--el-fill-color-blank);
  border: 1px solid var(--el-border-color);
  border-radius: 12px;
}

.agent-card:hover,
.agent-card--active {
  border-color: var(--el-color-primary);
  box-shadow: 0 6px 20px rgb(64 158 255 / 12%);
}

.agent-card span {
  color: var(--el-text-color-secondary);
  line-height: 1.55;
}

.agent-card small,
.agent-card__arch {
  font-size: 12px;
}

.agent-card__arch {
  color: var(--el-color-primary) !important;
}

.agent-workbench {
  display: grid;
  gap: 14px;
  margin-top: 20px;
  padding-top: 20px;
  border-top: 1px solid var(--el-border-color-lighter);
}

.agent-workbench__head,
.run-row,
.result-meta,
.step-item__head {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
}

.agent-workbench__head h3 {
  margin: 0;
}

.agent-workbench__head p {
  margin: 5px 0 0;
  color: var(--el-text-color-secondary);
}

.sample-row,
.citation-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.skill-card-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
}

.skill-card {
  display: grid;
  align-content: start;
  gap: 12px;
  min-height: 156px;
  padding: 18px;
  background: var(--el-fill-color-lighter);
  border: 1px dashed var(--el-border-color);
  border-radius: 10px;
}

.skill-card__head {
  display: flex;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
}

.skill-card__head strong {
  color: var(--el-color-primary);
  font-size: 17px;
}

.skill-card p {
  margin: 0;
  color: var(--el-text-color-regular);
  line-height: 1.65;
}

.skill-card__meta {
  display: grid;
  gap: 6px;
  margin-top: auto;
  padding-top: 10px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  border-top: 1px solid var(--el-border-color-lighter);
}

.action-list {
  display: grid;
  gap: 12px;
  margin: 18px 0;
}

.action-list__title {
  font-weight: 700;
}

.action-card {
  display: grid;
  gap: 10px;
  padding: 16px;
  background: var(--el-color-warning-light-9);
  border: 1px solid var(--el-color-warning-light-5);
  border-radius: 10px;
}

.action-card__head,
.action-card__buttons {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
}

.action-card__head p {
  margin: 4px 0 0;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.action-card__result,
.action-card__verify {
  padding: 10px;
  background: var(--el-bg-color);
  border-radius: 8px;
}

.approval-detail {
  display: grid;
  gap: 12px;
  margin: 18px 0;
}

.approval-detail > div {
  display: grid;
  grid-template-columns: 90px 1fr;
  gap: 12px;
}

.approval-detail span {
  color: var(--el-text-color-secondary);
}

.approval-payload {
  max-height: 260px;
  margin: 0;
  overflow: auto;
  font-size: 12px;
  white-space: pre-wrap;
}

.record-detail {
  padding: 8px 16px;
}

.record-detail pre {
  max-height: 220px;
  padding: 10px;
  overflow: auto;
  font-size: 12px;
  white-space: pre-wrap;
  background: var(--el-fill-color-light);
}

.record-pager {
  margin-top: 16px;
  justify-content: flex-end;
}

.action-card pre {
  max-height: 220px;
  margin: 6px 0 0;
  overflow: auto;
  font-size: 12px;
  white-space: pre-wrap;
}

.sample-chip {
  padding: 7px 11px;
  color: var(--el-text-color-regular);
  cursor: pointer;
  background: var(--el-fill-color-light);
  border: 0;
  border-radius: 16px;
}

.run-row > span {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}

.result-meta {
  justify-content: flex-start;
}

.agent-output {
  margin: 18px 0;
  line-height: 1.8;
}

.citation-list {
  align-items: center;
  margin-bottom: 18px;
}

.citation-list__title {
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.citation-list__ranks {
  margin-left: 6px;
  color: var(--el-text-color-secondary);
  font-size: 11px;
}

.step-list {
  display: grid;
  gap: 12px;
}

.step-item {
  display: grid;
  grid-template-columns: 30px 1fr;
  gap: 10px;
}

.step-item__icon {
  display: grid;
  width: 28px;
  height: 28px;
  place-items: center;
  color: var(--el-color-success);
  background: var(--el-color-success-light-9);
  border-radius: 50%;
}

.step-item__icon--bad {
  color: var(--el-color-danger);
  background: var(--el-color-danger-light-9);
}

.step-item__body {
  min-width: 0;
  padding: 12px;
  background: var(--el-fill-color-lighter);
  border-radius: 8px;
}

.step-item__head {
  justify-content: flex-start;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.step-item pre {
  max-height: 220px;
  padding: 10px;
  overflow: auto;
  font-size: 12px;
  white-space: pre-wrap;
  background: var(--el-bg-color);
  border-radius: 6px;
}

.step-item__error {
  color: var(--el-color-danger);
}

@media (max-width: 900px) {
  .agent-grid {
    grid-template-columns: 1fr;
  }

  .skill-card-grid {
    grid-template-columns: 1fr;
  }
}
</style>
