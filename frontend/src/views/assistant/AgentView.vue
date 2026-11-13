<script setup>
import { ElMessage } from 'element-plus'
import { computed, onMounted, ref } from 'vue'

import AgentArchitectureFlow from '@/components/AgentArchitectureFlow.vue'
import MarkdownLite from '@/components/MarkdownLite.vue'
import PageCard from '@/components/PageCard.vue'
import { agentApi } from '@/api'
import { useAgentStreamStore } from '@/stores/agentStream'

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
  alert_report_reject: '驳回待分诊报障',
  alert_report_triage: '转为正式告警',
  alert_resolve: '关闭告警',
  capacity_request: '创建容量扩容申请单',
  reconciliation_ticket: '创建对账异常单',
  resource_optimization: '生成绿色算力优化建议书',
  shift_handover: '创建值班交接单',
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
const PROPOSAL_TOOL_NAMES = new Set([
  'create_action_proposal',
  'create_optimization_proposal',
  'create_handover_proposal',
])

const agents = ref([])
const selectedKey = ref('')
const question = ref('')
const actionLoading = ref(null)
const actionDocumentLoading = ref(null)
const actionResults = ref({})
const actionRecords = ref({ items: [], total: 0, page: 1, page_size: 20 })
const actionRecordLoading = ref(false)
const stream = useAgentStreamStore()

const selected = computed(() => agents.value.find((item) => item.key === selectedKey.value))
const loading = computed(() => stream.isRunning)
const result = computed(() => stream.result)
const activeRun = computed(() => stream.run)
const resultAgent = computed(() =>
  agents.value.find((agent) => agent.key === result.value?.agent_key),
)
const actionRecordMap = computed(() =>
  Object.fromEntries((actionRecords.value.items ?? []).map((action) => [action.id, action])),
)
const proposedActions = computed(() =>
  (result.value?.steps ?? [])
    .filter((step) => PROPOSAL_TOOL_NAMES.has(step.tool_name) && step.result?.action_no)
    .map((step) => resolvedAction(step.result)),
)
const capacityForecast = computed(() => {
  const steps = [...(result.value?.steps ?? [])].reverse()
  return (
    steps.find(
      (step) =>
        step.kind === 'tool_result' &&
        step.tool_name === 'forecast_capacity_demand' &&
        step.success,
    )?.result ?? null
  )
})

function chooseAgent(agent) {
  selectedKey.value = agent.key
  if (!loading.value) {
    stream.clear()
    actionResults.value = {}
  }
  question.value = agent.sample_questions?.[0] ?? ''
}

function resolvedAction(action) {
  return actionResults.value[action.id] ?? actionRecordMap.value[action.id] ?? action
}

async function confirmAction(action) {
  actionLoading.value = action.id
  try {
    const updated = await agentApi.confirmAction(action.id, action.action_no)
    actionResults.value = { ...actionResults.value, [action.id]: updated }
    ElMessage.success(`${updated.action_no} 已执行并完成结果验证`)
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
    await loadActionRecords()
  } finally {
    actionLoading.value = null
  }
}

async function downloadActionDocument(action) {
  actionDocumentLoading.value = action.id
  try {
    const blob = await agentApi.downloadActionDocument(action.id)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${action.action_no}.md`
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
  } finally {
    actionDocumentLoading.value = null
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
    alert_report_reject: '报障进入驳回状态，不创建正式告警。',
    alert_report_triage: '使用核实的设备与故障现象创建正式告警，进入告警处置流程。',
    alert_resolve: '仅在有真实处置依据时关闭告警，并记录验证结果。',
    capacity_request: '只创建扩容申请单，不会直接扩容资源池或上架服务器。',
    reconciliation_ticket: '只创建对账异常单，不会修改订单金额或退款结果。',
    resource_optimization:
      '只生成绿色算力优化建议书和待确认处置单，不会迁移任务或修改资源池。',
    shift_handover: '保存 Dify 生成的交接正文与待办，不会关闭告警或修改任务。',
  }
  return impacts[action?.action_type] ?? '将修改对应业务记录，请核对目标和参数。'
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
  actionResults.value = {}
  const started = await stream.start({
    agentKey: selected.value.key,
    agentName: selected.value.name,
    architecture: selected.value.architecture,
    question: text,
  })
  if (!started) {
    ElMessage.warning('上一轮 Agent 还在执行，请等它结束或先停止')
    return
  }
  await loadActionRecords()
  if (stream.run?.status === 'stopped') {
    ElMessage.warning('Agent 已按执行边界停止')
  } else if (stream.run?.status === 'failed') {
    ElMessage.error(stream.run.error || 'Agent 执行失败')
  }
}

function stopAgent() {
  stream.stop()
}

function statusLabel(status) {
  return (
    {
      running: '执行中',
      succeeded: '已完成',
      failed: '执行失败',
      stopped: '已停止',
    }[status] ?? status
  )
}

function statusType(status) {
  if (status === 'succeeded') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'stopped') return 'info'
  return 'warning'
}

function stepIcon(step) {
  if (step.kind === 'route') return '↗'
  if (step.kind === 'plan') return '≡'
  if (step.kind === 'tool_call') return '⚙'
  if (step.kind === 'tool_result') {
    if (!step.success) return '!'
    return step.result?.status === 'pending_confirmation' ? '○' : '✓'
  }
  if (step.kind === 'replan') return '↻'
  if (step.kind === 'decision') return '◇'
  if (step.kind === 'observe') return '✓'
  if (step.kind === 'final') return '■'
  return '·'
}

function stepLabel(step) {
  if (step.kind === 'tool_call') return '模型决策'
  if (step.kind === 'tool_result') {
    if (!step.success) return '执行失败'
    return step.result?.status === 'pending_confirmation' ? '待确认' : '执行成功'
  }
  if (step.kind === 'route') return '模型路由'
  if (step.kind === 'plan') return '计划生成'
  if (step.kind === 'replan') return '调整计划'
  if (step.kind === 'decision') return '模型决策'
  if (step.kind === 'observe') return '业务观测'
  if (step.kind === 'final') return '执行结束'
  return step.kind
}

function stepTone(step) {
  if (step.kind === 'tool_result' && !step.success) return 'danger'
  if (step.kind === 'tool_result' && step.result?.status === 'pending_confirmation') return 'warning'
  if (step.kind === 'tool_result' || step.kind === 'observe') return 'success'
  if (step.kind === 'final') return 'primary'
  return 'muted'
}

function compactJson(value, maxLength = 260) {
  if (value === null || value === undefined) return ''
  const text = JSON.stringify(value)
  return text.length > maxLength ? `${text.slice(0, maxLength)}…` : text
}

function stepSummary(step) {
  if (step.error_message) return step.error_message
  if (step.kind === 'final') return 'Agent 已生成最终答复，真实结果与停止原因见上方'
  if (step.kind === 'tool_call') {
    return `模型选择调用 ${step.tool_name}，参数由模型根据当前任务生成`
  }
  if (step.kind === 'tool_result' && step.success) {
    if (step.tool_name === 'forecast_capacity_demand') {
      return `预测未来 ${step.result?.horizon_days ?? '-'} 天 GPU 峰值为 ${step.result?.forecast_peak_gpu ?? '-'}，置信度 ${step.result?.confidence ?? '-'}`
    }
    if (step.result?.action_no) {
      return `已生成处置单 ${step.result.action_no}，尚需人工确认后才执行`
    }
    if (step.result?.retrieval) return `混合检索返回 ${step.result.retrieval.length} 条资料`
    if (Array.isArray(step.result?.items)) return `返回 ${step.result.items.length} 条真实业务记录`
    if (step.result?.job_no && step.result?.status) {
      return `任务 ${step.result.job_no} 当前状态：${step.result.status}`
    }
  }
  return step.detail || ''
}

function shouldShowStep(step) {
  return (
    !['final', 'graph_node'].includes(step.kind) &&
    !(step.kind === 'observe' && step.node === 'inspect')
  )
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
          <div class="run-row__buttons">
            <el-button v-if="loading" @click="stopAgent">停止执行</el-button>
            <el-button
              type="primary"
              :loading="loading"
              :disabled="loading || !question.trim()"
              @click="runAgent"
            >
              {{ loading ? '执行中' : '执行 Agent' }}
            </el-button>
          </div>
        </div>
      </div>
    </PageCard>

    <PageCard
      v-if="result"
      :title="`${activeRun?.agentName || selected?.name || 'Agent'} · 执行结果`"
      :subtitle="`Run #${result.id ?? '创建中'} · Trace ${result.trace_id || '连接中'}`"
    >
      <template #extra>
        <el-button v-if="loading" @click="stopAgent">停止执行</el-button>
      </template>
      <div class="result-meta">
        <el-tag :type="statusType(result.status)">
          {{ statusLabel(result.status) }}
        </el-tag>
        <el-tag effect="plain">{{ ARCH_LABELS[result.architecture] }}</el-tag>
        <el-tag effect="plain">工具 {{ result.tool_call_count }} 次</el-tag>
        <el-tag v-if="result.route_skill" effect="plain">Skill {{ result.route_skill }}</el-tag>
        <el-tag v-if="result.replan_count" effect="plain">重规划 {{ result.replan_count }} 次</el-tag>
        <el-tag v-if="result.stop_reason" effect="plain">结束原因 {{ result.stop_reason }}</el-tag>
      </div>

      <div class="agent-output">
        <div v-if="loading && !result.final_answer" class="running-answer">
          <span class="running-answer__pulse" />
          Agent 正在执行工具与知识检索，执行轨迹会在下方实时出现；此时可以切换 Agent 或查看处置单台账。
        </div>
        <MarkdownLite
          v-else
          :text="result.final_answer || result.error_message || '没有最终答复'"
        />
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
    </PageCard>

    <PageCard
      v-if="result"
      title="执行轨迹与人工确认"
      subtitle="展示模型可观察的选工具、参数、真实结果与停止原因，不展示内部思维过程"
    >
      <AgentArchitectureFlow
        :architecture="result.architecture"
        :status="result.status"
        :steps="result.steps"
        :skills="resultAgent?.skills ?? []"
        :route-skill="result.route_skill ?? ''"
      />

      <section v-if="capacityForecast" class="forecast-panel">
        <div class="forecast-panel__head">
          <div>
            <strong>订单驱动容量预测</strong>
            <span>
              分析 {{ capacityForecast.history_days }} 天订单，预测未来
              {{ capacityForecast.horizon_days }} 天
            </span>
          </div>
          <div class="forecast-panel__tags">
            <el-tag size="small" effect="plain">
              置信度 {{ capacityForecast.confidence }}
            </el-tag>
            <el-tag v-if="capacityForecast.simulation" size="small" type="warning" effect="dark">
              演示数据
            </el-tag>
          </div>
        </div>
        <div class="forecast-grid">
          <div>
            <span>历史订单</span>
            <strong>{{ capacityForecast.order_count }} 笔</strong>
          </div>
          <div>
            <span>最近周趋势</span>
            <strong>
              {{ capacityForecast.weekly_growth_rate >= 0 ? '+' : ''
              }}{{ (capacityForecast.weekly_growth_rate * 100).toFixed(1) }}%
            </strong>
          </div>
          <div>
            <span>预测 GPU 峰值</span>
            <strong>{{ capacityForecast.forecast_peak_gpu }} GPU</strong>
          </div>
          <div>
            <span>当前总容量</span>
            <strong>{{ capacityForecast.current_total_gpu }} GPU</strong>
          </div>
          <div :class="{ 'forecast-gap': capacityForecast.capacity_gap > 0 }">
            <span>预计容量缺口</span>
            <strong>{{ capacityForecast.capacity_gap }} GPU</strong>
          </div>
        </div>
        <p class="forecast-disclaimer">{{ capacityForecast.disclaimer }}</p>
      </section>

      <div v-if="result.steps?.length" class="execution-trace">
        <article
          v-for="step in result.steps.filter(shouldShowStep)"
          :key="step.id ?? step.seq"
          class="trace-node"
          :class="`trace-node--${stepTone(step)}`"
        >
          <div class="trace-node__rail">
            <span class="trace-node__dot">{{ stepIcon(step) }}</span>
          </div>
          <div class="trace-node__body">
            <div class="trace-node__head">
              <el-tag size="small" effect="plain" :class="`trace-kind trace-kind--${stepTone(step)}`">
                {{ stepLabel(step) }}
              </el-tag>
              <code v-if="step.tool_name">{{ step.tool_name }}</code>
              <span v-if="step.node">节点 {{ step.node }}</span>
              <span v-if="step.elapsed_ms !== null && step.elapsed_ms !== undefined">
                {{ step.elapsed_ms }} ms
              </span>
              <span>#{{ step.seq }}</span>
            </div>
            <p v-if="stepSummary(step)" class="trace-node__summary">{{ stepSummary(step) }}</p>
            <div v-if="step.arguments" class="trace-node__command">
              <code>{{ compactJson(step.arguments) }}</code>
            </div>
            <el-collapse v-if="step.result" class="trace-node__result">
              <el-collapse-item title="查看工具原始返回" :name="`result-${step.seq}`">
                <pre>{{ pretty(step.result) }}</pre>
              </el-collapse-item>
            </el-collapse>
            <p v-if="step.error_message" class="trace-node__error">{{ step.error_message }}</p>
          </div>
        </article>
      </div>
      <div v-else class="trace-empty">
        <span class="running-answer__pulse" />
        {{
          loading
            ? '正在等待第一个可观察步骤…'
            : result.status === 'succeeded'
              ? '本次任务无需工具调用，模型已直接完成回答。'
              : '本次运行没有可展示的执行步骤'
        }}
      </div>

      <div v-if="loading" class="trace-live-hint">
        轨迹按事件实时增长；连接断开、工具失败或达到 5 次上限时，本轮会如实停止。
      </div>

      <section v-if="proposedActions.length" class="confirmation-zone">
        <div class="confirmation-zone__title">
          <div>
            <strong>人工确认</strong>
            <p>以下动作只创建了处置单，尚未修改业务数据。管理员确认后系统才会执行并回查验证。</p>
          </div>
          <el-tag type="warning" effect="dark">需要管理员决策</el-tag>
        </div>
        <article v-for="action in proposedActions" :key="action.id" class="action-card">
          <div class="action-card__head">
            <div>
              <strong>{{ actionLabel(action) }}</strong>
              <p>{{ action.action_no }} · {{ action.summary }}</p>
            </div>
            <el-tag :type="actionStatusType(action.status)">
              {{ ACTION_STATUS_LABELS[action.status] ?? action.status }}
            </el-tag>
          </div>
          <div class="action-impact">
            <span>影响范围</span>
            <strong>{{ actionImpact(action) }}</strong>
          </div>
          <p>{{ action.reason }}</p>
          <el-collapse>
            <el-collapse-item title="查看完整动作参数" name="payload">
              <pre>{{ pretty(action.payload) }}</pre>
            </el-collapse-item>
          </el-collapse>
          <div v-if="action.result" class="action-card__result">
            <strong>{{ action.result.business_status || action.result.status }}</strong>
            <pre>{{ pretty(action.result) }}</pre>
          </div>
          <div v-if="action.verification" class="action-card__verify">
            执行后验证：{{ action.verification.verified ? '通过' : '未通过' }}
            <pre>{{ pretty(action.verification) }}</pre>
          </div>
          <div
            v-if="['resource_optimization', 'shift_handover'].includes(action.action_type)"
            class="action-card__document"
          >
            <el-button
              type="success"
              plain
              :loading="actionDocumentLoading === action.id"
              @click="downloadActionDocument(action)"
            >
              下载 Markdown 文件
            </el-button>
          </div>
          <div v-if="action.status === 'pending_confirmation'" class="action-card__buttons">
            <el-button
              type="primary"
              :loading="actionLoading === action.id"
              @click="confirmAction(action)"
            >
              确认执行并验证
            </el-button>
            <el-button :loading="actionLoading === action.id" @click="rejectAction(action)">
              撤销，不修改业务数据
            </el-button>
          </div>
        </article>
      </section>
      <div v-else-if="result.status === 'succeeded' && !loading" class="no-confirmation">
        本次任务没有产生需要人工确认的写操作。
      </div>
    </PageCard>

    <PageCard
      title="Agent 处置单台账"
      subtitle="扩容申请、对账异常单、绿色优化建议书以及任务/告警动作都在这里追踪"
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
        <el-table-column label="文档" width="120">
          <template #default="{ row }">
            <el-button
              v-if="['resource_optimization', 'shift_handover'].includes(row.action_type)"
              link
              type="primary"
              :loading="actionDocumentLoading === row.id"
              @click="downloadActionDocument(row)"
            >
              下载 Markdown
            </el-button>
            <span v-else>-</span>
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
.result-meta {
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

.action-card__document {
  display: flex;
  justify-content: flex-end;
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

.run-row__buttons {
  display: flex;
  gap: 8px;
  align-items: center;
}

.result-meta {
  justify-content: flex-start;
}

.agent-output {
  margin: 18px 0;
  line-height: 1.8;
}

.running-answer {
  display: flex;
  gap: 10px;
  align-items: center;
  padding: 13px 15px;
  color: var(--el-text-color-regular);
  background: var(--el-color-primary-light-9);
  border: 1px solid var(--el-color-primary-light-7);
  border-radius: 9px;
}

.running-answer__pulse {
  flex: 0 0 auto;
  width: 9px;
  height: 9px;
  background: var(--el-color-primary);
  border-radius: 50%;
  box-shadow: 0 0 0 0 rgb(64 158 255 / 45%);
  animation: agent-pulse 1.5s infinite;
}

@keyframes agent-pulse {
  0% {
    box-shadow: 0 0 0 0 rgb(64 158 255 / 42%);
  }

  70% {
    box-shadow: 0 0 0 8px rgb(64 158 255 / 0%);
  }

  100% {
    box-shadow: 0 0 0 0 rgb(64 158 255 / 0%);
  }
}

.citation-list {
  align-items: center;
  margin-top: 18px;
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

.execution-trace {
  display: grid;
  gap: 0;
}

.trace-node {
  display: grid;
  grid-template-columns: 42px minmax(0, 1fr);
  min-width: 0;
}

.trace-node__rail {
  position: relative;
  display: flex;
  justify-content: center;
  padding-top: 2px;
}

.trace-node__rail::after {
  position: absolute;
  top: 34px;
  bottom: -2px;
  left: 20px;
  width: 2px;
  content: '';
  background: var(--el-border-color-lighter);
}

.trace-node:last-child .trace-node__rail::after {
  display: none;
}

.trace-node__dot {
  z-index: 1;
  display: grid;
  width: 30px;
  height: 30px;
  place-items: center;
  color: var(--el-text-color-secondary);
  background: var(--el-fill-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 50%;
}

.trace-node--success .trace-node__dot {
  color: var(--el-color-success);
  background: var(--el-color-success-light-9);
  border-color: var(--el-color-success-light-5);
}

.trace-node--warning .trace-node__dot {
  color: var(--el-color-warning-dark-2);
  background: var(--el-color-warning-light-9);
  border-color: var(--el-color-warning-light-5);
}

.trace-node--danger .trace-node__dot {
  color: var(--el-color-danger);
  background: var(--el-color-danger-light-9);
  border-color: var(--el-color-danger-light-5);
}

.trace-node--primary .trace-node__dot {
  color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
  border-color: var(--el-color-primary-light-5);
}

.trace-node__body {
  min-width: 0;
  padding: 0 0 22px 8px;
}

.trace-node__head {
  display: flex;
  flex-wrap: wrap;
  gap: 9px;
  align-items: center;
  min-height: 30px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.trace-node__head code {
  color: var(--el-text-color-primary);
  font-size: 12px;
  font-weight: 600;
}

.trace-node__summary {
  margin: 7px 0 0;
  color: var(--el-text-color-regular);
  line-height: 1.65;
}

.trace-node__command {
  margin-top: 8px;
  padding: 8px 10px;
  overflow: hidden;
  color: var(--el-text-color-regular);
  background: var(--el-fill-color-light);
  border-left: 3px solid var(--el-border-color);
  border-radius: 5px;
}

.trace-node__command code {
  display: block;
  overflow: hidden;
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.trace-node__result {
  margin-top: 6px;
}

.trace-node__result pre,
.action-card pre {
  max-height: 220px;
  margin: 6px 0 0;
  overflow: auto;
  font-size: 12px;
  white-space: pre-wrap;
}

.trace-node__error {
  margin: 7px 0 0;
  color: var(--el-color-danger);
  font-size: 13px;
}

.trace-kind--muted {
  color: var(--el-text-color-secondary);
}

.trace-kind--success {
  color: var(--el-color-success);
}

.trace-kind--warning {
  color: var(--el-color-warning-dark-2);
}

.trace-kind--danger {
  color: var(--el-color-danger);
}

.trace-kind--primary {
  color: var(--el-color-primary);
}

.trace-empty {
  display: flex;
  gap: 10px;
  align-items: center;
  padding: 16px;
  color: var(--el-text-color-secondary);
  background: var(--el-fill-color-lighter);
  border-radius: 8px;
}

.trace-live-hint {
  margin-top: 4px;
  padding: 9px 12px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  background: var(--el-fill-color-lighter);
  border-radius: 7px;
}

.forecast-panel {
  display: grid;
  gap: 14px;
  margin-bottom: 20px;
  padding: 16px;
  background: linear-gradient(135deg, rgb(230 162 60 / 10%), rgb(64 158 255 / 6%));
  border: 1px solid var(--el-color-warning-light-5);
  border-radius: 12px;
}

.forecast-panel__head {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: flex-start;
  justify-content: space-between;
}

.forecast-panel__head > div:first-child {
  display: grid;
  gap: 4px;
}

.forecast-panel__head span,
.forecast-disclaimer {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.forecast-panel__tags {
  display: flex;
  gap: 6px;
}

.forecast-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
}

.forecast-grid > div {
  display: grid;
  gap: 5px;
  padding: 10px 11px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
}

.forecast-grid span {
  color: var(--el-text-color-secondary);
  font-size: 11px;
}

.forecast-grid strong {
  color: var(--el-text-color-primary);
  font-size: 16px;
}

.forecast-grid .forecast-gap {
  border-color: var(--el-color-warning);
}

.forecast-grid .forecast-gap strong {
  color: var(--el-color-warning-dark-2);
}

.forecast-disclaimer {
  margin: 0;
}

.confirmation-zone {
  display: grid;
  gap: 12px;
  margin-top: 20px;
  padding-top: 20px;
  border-top: 1px solid var(--el-border-color-lighter);
}

.confirmation-zone__title {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: flex-start;
  justify-content: space-between;
}

.confirmation-zone__title p {
  margin: 5px 0 0;
  color: var(--el-text-color-secondary);
  font-size: 13px;
}

.action-impact {
  display: grid;
  grid-template-columns: 70px 1fr;
  gap: 10px;
  padding: 9px 11px;
  background: rgb(255 255 255 / 62%);
  border-radius: 7px;
}

.action-impact span {
  color: var(--el-text-color-secondary);
}

.no-confirmation {
  margin-top: 18px;
  padding: 12px 14px;
  color: var(--el-text-color-secondary);
  font-size: 13px;
  background: var(--el-fill-color-lighter);
  border-radius: 8px;
}

@media (max-width: 900px) {
  .agent-grid {
    grid-template-columns: 1fr;
  }

  .skill-card-grid {
    grid-template-columns: 1fr;
  }

  .forecast-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .trace-node {
    grid-template-columns: 34px minmax(0, 1fr);
  }

  .trace-node__rail::after {
    left: 16px;
  }

  .trace-node__dot {
    width: 28px;
    height: 28px;
  }
}
</style>
