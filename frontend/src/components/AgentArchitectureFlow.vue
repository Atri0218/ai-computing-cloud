<script setup>
import { computed } from 'vue'

const props = defineProps({
  architecture: { type: String, required: true },
  status: { type: String, default: 'running' },
  steps: { type: Array, default: () => [] },
  skills: { type: Array, default: () => [] },
  routeSkill: { type: String, default: '' },
})

const ALERT_NODES = [
  { key: 'plan', label: '规划', short: 'Plan' },
  { key: 'execute', label: '执行', short: 'Execute' },
  { key: 'replan', label: '重规划', short: 'Replan' },
  { key: 'assess', label: '评估', short: 'Assess' },
  { key: 'propose', label: '提议', short: 'Propose' },
  { key: 'summarize', label: '汇总', short: 'Summarize' },
]

const toolCalls = computed(() => props.steps.filter((step) => step.kind === 'tool_call').length)
const toolResults = computed(() =>
  props.steps.filter((step) => step.kind === 'tool_result' && step.success).length,
)
const failedResults = computed(() =>
  props.steps.filter((step) => step.kind === 'tool_result' && step.success === false).length,
)
const pendingActions = computed(
  () =>
    props.steps.filter(
      (step) => step.kind === 'tool_result' && step.result?.status === 'pending_confirmation',
    ).length,
)
const selectedSkill = computed(() => props.routeSkill || '等待模型选择')
const routerSkills = computed(() =>
  props.skills.map((skill) => ({
    ...skill,
    active: skill.key === props.routeSkill,
  })),
)

const reactCurrentStage = computed(() => {
  if (props.status !== 'running') return 'finished'
  const last = [...props.steps]
    .reverse()
    .find((step) => ['tool_call', 'tool_result', 'decision'].includes(step.kind))
  if (last?.kind === 'tool_call') return 'execute'
  if (last?.kind === 'tool_result') return 'observe'
  return 'decision'
})

const graphNodes = computed(() => {
  const graphSteps = props.steps.filter((step) => step.kind === 'graph_node')
  return ALERT_NODES.map((node) => {
    const nodeSteps = graphSteps.filter((step) => step.node === node.key)
    let state = 'idle'
    for (const step of nodeSteps) {
      const phase = step.result?.phase
      if (phase === 'started') state = 'active'
      if (phase === 'completed') state = 'completed'
      if (phase === 'failed' || step.success === false) state = 'failed'
    }
    if (!nodeSteps.length) state = legacyNodeState(node.key)
    return { ...node, state }
  })
})

function legacyNodeState(key) {
  const legacy = props.steps.filter((step) => step.kind !== 'graph_node')
  if (key === 'plan' && legacy.some((step) => step.kind === 'plan')) return 'completed'
  if (key === 'execute' && legacy.some((step) => step.kind === 'tool_call')) return 'completed'
  if (key === 'replan' && legacy.some((step) => step.kind === 'replan')) return 'completed'
  if (key === 'assess' && legacy.some((step) => step.kind === 'decision')) return 'completed'
  if (
    key === 'propose' &&
    legacy.some((step) => step.tool_name === 'create_action_proposal')
  ) {
    return 'completed'
  }
  if (key === 'summarize' && legacy.some((step) => step.kind === 'final')) return 'completed'
  return props.status === 'running' ? 'pending' : 'idle'
}

function graphStateLabel(state) {
  return (
    {
      active: '执行中',
      completed: '已完成',
      pending: '等待',
      failed: '失败',
      idle: '未执行',
    }[state] ?? state
  )
}

function runStatusLabel() {
  return (
    {
      running: '实时运行',
      succeeded: '已完成',
      failed: '执行失败',
      stopped: '已停止',
    }[props.status] ?? props.status
  )
}

function runStatusType() {
  if (props.status === 'succeeded') return 'success'
  if (props.status === 'failed') return 'danger'
  if (props.status === 'stopped') return 'info'
  return 'warning'
}
</script>

<template>
  <section class="arch-flow" :class="`arch-flow--${architecture}`">
    <div class="arch-flow__head">
      <div>
        <span class="arch-flow__eyebrow">架构执行视图</span>
        <strong v-if="architecture === 'react'">ReAct 思考与行动循环</strong>
        <strong v-else-if="architecture === 'plan_execute'">LangGraph 节点流转</strong>
        <strong v-else>Router + Skill 路由</strong>
      </div>
      <el-tag
        size="small"
        effect="plain"
        :type="runStatusType()"
      >
        {{ runStatusLabel() }}
      </el-tag>
    </div>

    <div v-if="architecture === 'react'" class="react-loop">
      <div class="loop-node" :class="{ 'is-active': reactCurrentStage === 'decision' }">
        <span>01</span>
        <strong>模型判断</strong>
        <small>选择下一步或回答</small>
      </div>
      <i>→</i>
      <div class="loop-node" :class="{ 'is-active': reactCurrentStage === 'execute' }">
        <span>02</span>
        <strong>调用工具</strong>
        <small>{{ toolCalls }} 次模型选择</small>
      </div>
      <i>→</i>
      <div class="loop-node" :class="{ 'is-active': reactCurrentStage === 'observe' }">
        <span>03</span>
        <strong>观察结果</strong>
        <small>{{ toolResults }} 次有效返回</small>
      </div>
      <i>↻</i>
      <div
        class="loop-node"
        :class="{
          'is-active': reactCurrentStage === 'finished' && status === 'running',
          'is-finished': reactCurrentStage === 'finished' && status === 'succeeded',
        }"
      >
        <span>04</span>
        <strong>再判断</strong>
        <small>{{ failedResults }} 次失败 · {{ pendingActions }} 个待确认</small>
      </div>
    </div>

    <template v-else-if="architecture === 'plan_execute'">
      <div class="graph-flow">
        <div
          v-for="(node, index) in graphNodes"
          :key="node.key"
          class="graph-node-wrap"
        >
          <div class="graph-node" :class="`graph-node--${node.state}`">
            <span class="graph-node__dot" />
            <strong>{{ node.short }}</strong>
            <small>{{ node.label }} · {{ graphStateLabel(node.state) }}</small>
          </div>
          <span v-if="index < graphNodes.length - 1" class="graph-arrow">→</span>
        </div>
      </div>
      <p class="graph-branch-note">
        Execute 可根据真实观测回到 Replan；Assess 可跳过 Propose，直接进入 Summarize。
      </p>
    </template>

    <template v-else>
      <div class="router-flow">
        <div class="router-node">
          <small>用户任务</small>
          <strong>意图识别</strong>
        </div>
        <span>→</span>
        <div class="router-node router-node--router">
          <small>Router</small>
          <strong>选择业务 Skill</strong>
        </div>
        <span>→</span>
        <div class="router-node router-node--selected">
          <small>当前路由</small>
          <strong>{{ selectedSkill }}</strong>
        </div>
      </div>
      <div class="skill-switches">
        <div
          v-for="skill in routerSkills"
          :key="skill.key"
          class="skill-switch"
          :class="{ 'skill-switch--active': skill.active }"
        >
          <span>{{ skill.active ? '已选择' : '隔离范围' }}</span>
          <strong>{{ skill.name }}</strong>
          <small>{{ skill.knowledge_scope }}</small>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.arch-flow {
  margin-bottom: 20px;
  padding: 16px;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 12px;
}

.arch-flow--react {
  background: linear-gradient(135deg, rgb(64 158 255 / 9%), rgb(103 194 58 / 6%));
}

.arch-flow--plan_execute {
  background: linear-gradient(135deg, rgb(103 87 227 / 9%), rgb(64 158 255 / 5%));
}

.arch-flow--router_skill {
  background: linear-gradient(135deg, rgb(230 162 60 / 10%), rgb(64 158 255 / 5%));
}

.arch-flow__head {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 14px;
}

.arch-flow__head > div {
  display: flex;
  gap: 10px;
  align-items: baseline;
}

.arch-flow__head strong {
  color: var(--el-text-color-primary);
  font-size: 15px;
}

.arch-flow__eyebrow {
  color: var(--el-text-color-secondary);
  font-size: 11px;
  letter-spacing: 0.08em;
}

.react-loop,
.router-flow {
  display: flex;
  gap: 10px;
  align-items: stretch;
}

.react-loop > i {
  display: grid;
  width: 24px;
  place-items: center;
  color: var(--el-color-primary);
  font-style: normal;
  font-weight: 700;
}

.loop-node {
  flex: 1;
  min-width: 0;
  padding: 12px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 9px;
}

.loop-node.is-active {
  border-color: var(--el-color-primary);
  box-shadow: 0 0 0 2px rgb(64 158 255 / 10%);
}

.loop-node.is-finished {
  border-color: var(--el-color-success-light-5);
}

.loop-node > span {
  color: var(--el-color-primary);
  font-size: 11px;
  font-weight: 700;
}

.loop-node strong,
.loop-node small,
.router-node strong,
.router-node small,
.skill-switch strong,
.skill-switch small,
.skill-switch span {
  display: block;
}

.loop-node strong {
  margin: 5px 0;
}

.loop-node small,
.graph-node small,
.router-node small,
.skill-switch small {
  color: var(--el-text-color-secondary);
  font-size: 11px;
}

.graph-flow {
  display: flex;
  gap: 6px;
  align-items: center;
}

.graph-node-wrap {
  display: flex;
  flex: 1;
  min-width: 0;
  align-items: center;
}

.graph-node {
  display: grid;
  flex: 1;
  gap: 4px;
  min-width: 0;
  padding: 10px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 9px;
}

.graph-node__dot {
  width: 8px;
  height: 8px;
  background: var(--el-border-color);
  border-radius: 50%;
}

.graph-node--active {
  border-color: var(--el-color-warning);
  box-shadow: 0 0 0 2px rgb(230 162 60 / 12%);
}

.graph-node--active .graph-node__dot {
  background: var(--el-color-warning);
  box-shadow: 0 0 0 4px rgb(230 162 60 / 15%);
}

.graph-node--completed {
  border-color: var(--el-color-success-light-5);
}

.graph-node--completed .graph-node__dot {
  background: var(--el-color-success);
}

.graph-node--failed {
  border-color: var(--el-color-danger-light-5);
}

.graph-node--failed .graph-node__dot {
  background: var(--el-color-danger);
}

.graph-node--pending .graph-node__dot {
  background: var(--el-color-primary-light-5);
}

.graph-arrow {
  flex: 0 0 18px;
  color: var(--el-text-color-secondary);
  text-align: center;
}

.graph-branch-note {
  margin: 11px 0 0;
  color: var(--el-text-color-secondary);
  font-size: 11px;
}

.router-flow {
  align-items: center;
}

.router-flow > span {
  color: var(--el-color-warning-dark-2);
  font-size: 20px;
  font-weight: 700;
}

.router-node {
  flex: 1;
  padding: 11px 13px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 9px;
}

.router-node--router {
  border-color: var(--el-color-primary-light-5);
}

.router-node--selected {
  border-color: var(--el-color-warning);
  box-shadow: 0 0 0 2px rgb(230 162 60 / 10%);
}

.router-node strong {
  margin-top: 4px;
}

.skill-switches {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  margin-top: 10px;
}

.skill-switch {
  padding: 9px 11px;
  background: var(--el-bg-color);
  border: 1px dashed var(--el-border-color);
  border-radius: 8px;
  opacity: 0.66;
}

.skill-switch--active {
  border-color: var(--el-color-warning);
  border-style: solid;
  opacity: 1;
}

.skill-switch span {
  margin-bottom: 4px;
  color: var(--el-text-color-secondary);
  font-size: 10px;
}

.skill-switch strong {
  margin-bottom: 3px;
  font-size: 12px;
}

.skill-switch small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (max-width: 1200px) {
  .react-loop,
  .graph-flow,
  .router-flow {
    display: grid;
  }

  .graph-node-wrap {
    display: grid;
    grid-template-columns: 1fr;
    width: 100%;
  }

  .react-loop > i,
  .graph-arrow,
  .router-flow > span {
    transform: rotate(90deg);
    justify-self: center;
  }

  .router-node {
    width: 100%;
  }

  .skill-switches {
    grid-template-columns: 1fr;
  }
}
</style>
