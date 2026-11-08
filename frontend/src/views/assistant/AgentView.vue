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

const agents = ref([])
const selectedKey = ref('')
const question = ref('')
const loading = ref(false)
const result = ref(null)
const actionLoading = ref(null)
const actionResults = ref({})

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
  question.value = agent.sample_questions?.[0] ?? ''
}

async function confirmAction(action) {
  actionLoading.value = action.id
  try {
    const updated = await agentApi.confirmAction(action.id, action.action_no)
    actionResults.value = { ...actionResults.value, [action.id]: updated }
    ElMessage.success(`${updated.action_no} 已执行并完成结果验证`)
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
  } finally {
    actionLoading.value = null
  }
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

onMounted(loadCatalog)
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

        <div v-if="selected.skills?.length" class="skill-row">
          <el-tag v-for="skill in selected.skills" :key="skill.key" effect="plain">
            {{ skill.name }} · {{ skill.knowledge_scope }}
          </el-tag>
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
        <div class="action-list__title">待人工确认的业务动作</div>
        <article v-for="action in proposedActions" :key="action.id" class="action-card">
          <div class="action-card__head">
            <div>
              <strong>{{ action.summary }}</strong>
              <p>{{ action.action_no }} · {{ action.action_type }}</p>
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
            <el-button type="primary" :loading="actionLoading === action.id" @click="confirmAction(action)">
              确认并执行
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

.skill-row,
.sample-row,
.citation-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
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
}
</style>
