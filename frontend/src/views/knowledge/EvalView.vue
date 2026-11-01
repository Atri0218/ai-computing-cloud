<script setup>
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

import { KB_EVAL_EXPECT_MODES, KB_EVAL_KINDS, kbApi, labelOf } from '@/api'
import PageCard from '@/components/PageCard.vue'
import { usePermission } from '@/composables/usePermission'
import { formatDateTime } from '@/utils/format'
import EvalCasePanel from '@/views/knowledge/EvalCasePanel.vue'

/**
 * 知识库评估：批量跑固定问题集，出命中率、K 参数对比与逐题记录，
 * 逐题回填人工评价，并把两次运行摆在一起比。
 *
 * 判定口径由后端 services/kb_eval.py 给出，与 scripts/kb_eval.py 命令行完全同一份代码，
 * 所以页面上的数字和报表文件里的数字必然一致——这里只负责展示，不在前端重算任何判定。
 * 唯一的例外是"回填评价之后的数字"：那一栏由后端用同一套 metrics() 重算，
 * 所以评价接口只返回改过的那一行，页面必须重新取整份快照，不能只动本地这一行。
 *
 * 跑批是"发起 + 轮询"：带生成的一轮要 40–70 秒，超过 axios 的 20 秒超时，
 * 同步等只会出现"前端报错、后端还在继续花钱"。
 *
 * 权限与后端一一对齐：读本页的 GET /kb/evaluate* 与 /kb/eval/cases 只要 kb:view，
 * 发起 POST /kb/evaluate、改用例、回填评价才要 kb:manage。整页卡在 kb:manage 会让有读取权的
 * 调度员连结果都看不到，而后端明明白白允许他调这些接口。
 */
const POLL_INTERVAL_MS = 2000
const HISTORY_SIZE = 20
const SWEEP_OPTIONS = [1, 2, 3, 4, 5, 8, 10, 15, 20]
const STATUS_LABELS = { running: '跑批中', succeeded: '已完成', failed: '失败' }
const STATUS_TAGS = { running: 'primary', succeeded: 'success', failed: 'danger' }
/** 对比面板的两个方向：key 就是接口返回的字段名，title 是给人看的"早的那次/晚的那次" */
const SIDES = [
  { key: 'left', title: '先跑' },
  { key: 'right', title: '后跑' },
]

const form = reactive({ k: 5, k_sweep: [3, 5, 10], retrieval_only: false, write_file: false })
const starting = ref(false)
const runId = ref(null)
const run = ref(null)
const history = ref([])
const llmReady = ref(true)
const showReport = ref(false)
/** 评价备注：按逐题行 ID 存，改哪题只动那一格 */
const comments = ref({})
const selection = ref([])
const compare = ref(null)
const compareVisible = ref(false)
const comparing = ref(false)
let timer = null

const { has } = usePermission()
const canManage = computed(() => has('kb:manage'))

const progress = computed(() => {
  const data = run.value
  if (!data || !data.total) return 0
  return Math.round((data.done / data.total) * 100)
})

const summary = computed(() => run.value?.summary ?? null)

const hitRate = computed(() => {
  const data = summary.value
  if (!data || !data.answerable_total) return '-'
  return `${data.hits}/${data.answerable_total} = ${pct(data.hits, data.answerable_total)}`
})

const sweepColumns = computed(() => run.value?.k_sweep ?? [])

/** 未命中题：只算可回答题，未覆盖题本来就不该召回到东西 */
const misses = computed(() =>
  (run.value?.rows ?? []).filter((row) => row.kind !== 'uncovered' && !row.hit),
)

/** 只比对两次都跑完的运行：中断的那一次只有前半截结果，摆在一起比会得出假结论 */
const comparable = computed(() => history.value.filter((item) => item.status === 'succeeded'))

function pct(part, whole) {
  return whole ? `${Math.round((part / whole) * 100)}%` : '-'
}

/**
 * 逐题标签：可回答题按后端算好的 hit 上色；未覆盖题不在前端判"是否拒答"——
 * 拒答口径是一条正则，只在 services/kb_eval.py 有一份，这里重复实现就会两处各说各话。
 * 未覆盖题只看闸门前的无出处指针数量，那是接口直接给的数字。
 */
function rowTag(row) {
  if (row.kind !== 'uncovered') {
    return row.hit ? { type: 'success', text: '命中' } : { type: 'danger', text: '未命中' }
  }
  if (row.answer === null) return { type: 'info', text: '只测召回' }
  return row.draft_leaks.length
    ? { type: 'danger', text: `出现 ${row.draft_leaks.length} 处无出处指针` }
    : { type: 'warning', text: '未覆盖，回答待人工核对' }
}

/** 人工评价的措辞：未覆盖题要判的是"有没有如实说资料不足"，不是"答得对不对" */
function reviewWord(row) {
  return row.kind === 'uncovered'
    ? { ok: '如实说明了不足', bad: '没有说明不足' }
    : { ok: '回答有依据', bad: '回答无依据' }
}

function reviewTag(row) {
  if (row.answer === null) return { type: 'info', text: '本轮没有回答可评' }
  const word = reviewWord(row)
  if (row.review_ok === true) return { type: 'success', text: word.ok }
  if (row.review_ok === false) return { type: 'danger', text: word.bad }
  return { type: 'info', text: '待人工填写' }
}

/** 对比表里一题的变化：两边都是机器判的 hit，评价另起一列，不混成一格 */
function compareShift(row) {
  if (!row.left || !row.right) return { type: 'info', text: row.left ? '只在先跑那次' : '只在后跑那次' }
  if (row.left.kind === 'uncovered' || row.right.kind === 'uncovered') {
    return { type: 'info', text: '未覆盖题不比命中' }
  }
  if (row.left.hit === row.right.hit) return { type: 'info', text: '持平' }
  return row.right.hit
    ? { type: 'success', text: '转为命中' }
    : { type: 'danger', text: '转为未命中' }
}

/** 未覆盖题的 hit 恒为否（它本来就没有预期依据可召回），所以那一格要说"不比"而不是"未命中" */
function hitWord(row) {
  if (row.kind === 'uncovered') return '不比'
  return row.hit ? '命中' : '未命中'
}

/** 后跑那一侧没这道题（删了或没跑到）时，题干退回先跑那一侧 */
function latestQuestion(row) {
  return (row.right ?? row.left)?.question ?? '-'
}

function questionChanged(row) {
  return Boolean(row.left && row.right && row.left.question !== row.right.question)
}

function hitText(brief) {
  const data = brief.summary
  if (!data || !data.answerable_total) return '-'
  return `${data.hits}/${data.answerable_total} = ${pct(data.hits, data.answerable_total)}`
}

function refuseText(brief) {
  const data = brief.summary
  if (!data || !brief.generate) return '—'
  return `${data.refused}/${data.uncovered_total}`
}

/** 只测召回的那一次没有回答：凡看回答质量的指标都写"—"，报 0 会被读成"评过、全不合格" */
function reviewText(brief) {
  const data = brief.summary
  if (!data || !brief.generate) return '—'
  return `${data.review_ok}/${data.review_total}`
}

function leakText(brief) {
  const data = brief.summary
  if (!data || !brief.generate) return '—'
  return `${data.draft_leaks} 处`
}

function stopPolling() {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
}

async function fetchRun(id) {
  return kbApi.evaluation(id).catch(() => null)
}

async function pollOnce() {
  if (!runId.value) return
  // 轮询失败要说"取进度失败"：任务本身可能仍在正常跑，
  // 把失败提示写成"评估失败"会让人以为要重发一次，于是白花一轮 token。
  const data = await fetchRun(runId.value)
  if (!data) {
    stopPolling()
    ElMessage.error('取评估进度失败，请刷新页面重试')
    return
  }
  run.value = data
  if (data.status !== 'running') {
    stopPolling()
    await loadHistory()
  }
}

function startPolling() {
  stopPolling()
  timer = setInterval(pollOnce, POLL_INTERVAL_MS)
}

async function loadHistory() {
  history.value = await kbApi.listEvaluations({ limit: HISTORY_SIZE }).catch(() => [])
}

/**
 * 重新取整份快照。回填评价之后必须走这里：
 * 后端会用同一批行重算那一次的指标与报表，只改本地那一行会让命中率停在评价前的数字。
 */
async function refreshCurrent() {
  if (!runId.value) return
  const data = await fetchRun(runId.value)
  if (data) run.value = data
}

async function onStart() {
  if (!form.k_sweep.length) {
    ElMessage.warning('至少选一个对比 K 值')
    return
  }
  starting.value = true
  try {
    const data = await kbApi.startEvaluation({ ...form })
    run.value = data
    runId.value = data.run_id
    showReport.value = false
    startPolling()
  } catch (error) {
    // 409 = 已有任务在跑（后端消息里带了它的进度）：直接跟上那一个，而不是让人重复发起
    if (error?.response?.status === 409) await resumeRunning()
  } finally {
    starting.value = false
  }
}

async function onResume(row) {
  await selectRun(row.run_id)
  if (row.status === 'running') startPolling()
}

/** 页面刷新/重新进入时接回正在跑的任务，否则进度条只能看历史 */
async function resumeRunning() {
  const running = history.value.find((item) => item.status === 'running')
  if (!running) return
  await selectRun(running.run_id)
  startPolling()
}

async function selectRun(id) {
  const data = await fetchRun(id)
  if (!data) {
    // 逐题结果与运行头部都在表里，重启不会清空；查不到只剩两种可能：
    // 这一条被人为删过，或者任务号是从别处（别的库）抄来的。
    ElMessage.warning('查不到这条评估记录，可能已被删除或任务号不属于当前数据库')
    await loadHistory()
    return
  }
  run.value = data
  runId.value = id
  showReport.value = false
}

/** 回填评价。verdict 传 null 表示撤销、把这道题退回待人工核对 */
async function onReview(row, verdict) {
  const comment = String(comments.value[row.item_id] ?? '').trim() || null
  const data = await kbApi
    .reviewEvalItem(row.item_id, {
      review_ok: verdict,
      review_comment: verdict === null ? null : comment,
    })
    .catch(() => null)
  if (!data) return
  ElMessage.success(verdict === null ? `题目 ${row.id} 已退回待人工核对` : `题目 ${row.id} 的评价已记录`)
  await refreshCurrent()
  // 历史列表里的命中率也跟着重算变了，不刷一次会出现"列表和详情两个数字"
  await loadHistory()
}

function onSelect(rows) {
  selection.value = rows
}

async function onCompare() {
  if (selection.value.length !== 2) {
    ElMessage.warning('勾选两条已完成的评估再对比')
    return
  }
  // 按开始时间排：左边必须是先跑的那一次，否则"转为命中/转为未命中"会说反
  const [first, second] = [...selection.value].sort(
    (a, b) => new Date(a.created_at) - new Date(b.created_at),
  )
  comparing.value = true
  try {
    const data = await kbApi.compareEvaluations(first.run_id, second.run_id).catch(() => null)
    if (!data) return
    compare.value = data
    compareVisible.value = true
  } finally {
    comparing.value = false
  }
}

watch(
  () => run.value?.rows,
  (rows) => {
    const next = {}
    for (const row of rows ?? []) {
      if (row.review_comment) next[row.item_id] = row.review_comment
    }
    comments.value = next
  },
  { immediate: true },
)

function downloadReport() {
  const data = run.value
  if (!data?.report) return
  const blob = new Blob([data.report], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `知识库评估记录-${data.run_id}.md`
  // 必须挂进文档里再点：不入 DOM 的 a[download] 在部分浏览器会被忽略；
  // object URL 也不能点完立刻 revoke，下载还没真正开始就会被回收。
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

onMounted(async () => {
  const [stats] = await Promise.all([kbApi.stats().catch(() => null), loadHistory()])
  if (stats) llmReady.value = stats.llm_ready
  await resumeRunning()
})

onBeforeUnmount(stopPolling)
</script>

<template>
  <div class="acc-page">
    <el-alert
      v-if="!canManage"
      type="info"
      :closable="false"
      show-icon
      title="当前为只读权限"
      description="你可以查看历次跑批的结果、报表与评估用例，但发起评估、改题目、回填人工评价都需要 kb:manage：跑批会逐题调用生成端（按 token 计费），还可能覆盖报表文件。"
      class="eval__note"
    />
    <PageCard
      v-if="canManage"
      title="发起评估"
      subtitle="对「评估用例」里的问题集跑一遍检索（可选生成），产出命中率与逐题记录"
    >
      <el-alert
        v-if="!llmReady"
        type="warning"
        :closable="false"
        show-icon
        title="生成端未配置"
        description="缺少 DASHSCOPE_API_KEY，带生成的评估会直接报错。勾上「只测召回」可以先看检索质量，那条路径不需要密钥也不花 token。"
        class="eval__note"
      />
      <div class="eval__form">
        <div class="eval__field">
          <span class="eval__label">检索 K</span>
          <el-input-number v-model="form.k" :min="1" :max="20" size="small" />
        </div>
        <div class="eval__field">
          <span class="eval__label">K 对比列</span>
          <el-select v-model="form.k_sweep" multiple size="small" style="width: 220px">
            <el-option v-for="item in SWEEP_OPTIONS" :key="item" :label="`K=${item}`" :value="item" />
          </el-select>
        </div>
        <div class="eval__field">
          <el-checkbox v-model="form.retrieval_only">只测召回（不调生成）</el-checkbox>
        </div>
        <div class="eval__field">
          <el-checkbox v-model="form.write_file">跑完覆盖写报表文件</el-checkbox>
        </div>
        <el-button type="primary" :loading="starting" @click="onStart">发起评估跑批</el-button>
      </div>
      <p class="eval__hint">
        写报表文件会覆盖 <code>eval/检索评估报告.md</code>，不勾选时结果只在页面上，可自行下载。
        那份文件是跑批收尾当时的快照：之后回填评价只重算页面与接口里的报表，不会去盖文件。
        运行记录与逐题结果都写在库里，后端重启不会清空历史。
      </p>
    </PageCard>

    <PageCard
      v-if="run"
      title="本次评估"
      :subtitle="`任务 ${run.run_id} · K=${run.k} · ${run.generate ? '含生成' : '只测召回'} · 发起于 ${formatDateTime(run.created_at)}`"
    >
      <template #extra>
        <el-tag :type="STATUS_TAGS[run.status]">{{ STATUS_LABELS[run.status] }}</el-tag>
        <el-button
          v-if="run.report"
          size="small"
          style="margin-left: 8px"
          @click="showReport = !showReport"
        >
          {{ showReport ? '收起报表' : '看报表原文' }}
        </el-button>
        <el-button v-if="run.report" size="small" @click="downloadReport">下载 .md</el-button>
      </template>

      <el-progress
        v-if="run.status === 'running'"
        :percentage="progress"
        :stroke-width="10"
        class="eval__progress"
      />
      <p v-if="run.status === 'running'" class="eval__hint">
        已完成 {{ run.done }}/{{ run.total }} 题<span v-if="run.current">，正在跑 {{ run.current }}</span>
      </p>
      <el-alert
        v-if="run.status === 'failed'"
        type="error"
        :closable="false"
        show-icon
        title="跑批失败"
        :description="run.error || '未知错误'"
      />

      <template v-if="summary">
        <div class="eval__stats">
          <div class="eval__stat">
            <span class="eval__stat-value">{{ hitRate }}</span>
            <span class="eval__stat-label">检索命中率（目标 ≥75%）</span>
          </div>
          <div class="eval__stat">
            <span class="eval__stat-value">{{ summary.answerable_total }}</span>
            <span class="eval__stat-label">可回答题数（共 {{ summary.question_total }} 题）</span>
          </div>
          <div class="eval__stat">
            <span
              class="eval__stat-value"
              :class="{ 'eval__stat-value--bad': run.generate && summary.refused < summary.uncovered_total }"
            >
              {{ run.generate ? `${summary.refused}/${summary.uncovered_total}` : '—' }}
            </span>
            <span class="eval__stat-label">未覆盖题说明资料不足</span>
          </div>
          <div class="eval__stat">
            <span
              class="eval__stat-value"
              :class="{ 'eval__stat-value--bad': run.generate && summary.draft_leaks > 0 }"
            >
              {{ run.generate ? summary.draft_leaks : '—' }}
            </span>
            <span class="eval__stat-label">
              模型原文里的无出处指针<template v-if="run.generate">（发送前已拦截 {{ summary.guarded_leaks }} 处）</template>
            </span>
          </div>
          <div class="eval__stat">
            <span class="eval__stat-value">{{ (summary.elapsed_ms / 1000).toFixed(1) }}s</span>
            <span class="eval__stat-label">总耗时</span>
          </div>
          <div class="eval__stat">
            <span
              class="eval__stat-value"
              :class="{
                'eval__stat-value--bad': run.generate && summary.review_done < summary.review_total,
              }"
            >
              {{ run.generate ? `${summary.review_ok}/${summary.review_total}` : '—' }}
            </span>
            <span class="eval__stat-label">
              人工判为「回答有依据」<template v-if="run.generate">
                · 已评 {{ summary.review_done }} 题（在逐题记录里填）</template
              ><template v-else> · 本轮只测召回，逐题没有回答可评</template>
            </span>
          </div>
        </div>
        <p v-if="!run.generate" class="eval__hint">
          本轮只测召回，未调用生成端：「未覆盖题说明资料不足」「无出处指针」与人工评价三项都不计量，
          逐题行上也因此不给填写入口（后端会退回「这一轮只测了召回」）。
          要看这三项请取消勾选「只测召回」再跑一次。
        </p>

        <el-table :data="sweepColumns" border size="small" class="eval__sweep">
          <el-table-column label="K">
            <template #default="{ row }">K={{ row }}</template>
          </el-table-column>
          <el-table-column label="命中">
            <template #default="{ row }">
              {{ summary.recall_by_k[String(row)] ?? 0 }}/{{ summary.answerable_total }} =
              {{ pct(summary.recall_by_k[String(row)] ?? 0, summary.answerable_total) }}
            </template>
          </el-table-column>
        </el-table>

        <pre v-if="showReport && run.report" class="eval__report">{{ run.report }}</pre>
      </template>
    </PageCard>

    <PageCard
      v-if="run && run.rows.length"
      title="逐题记录"
      subtitle="命中只看召回片段原文是否含预期依据；回答到底有没有依据要人工在这一题下方回填"
    >
      <el-collapse class="eval__rows">
        <el-collapse-item v-for="row in run.rows" :key="row.id" :name="row.id">
          <template #title>
            <span class="eval__row-title">
              {{ row.id }} · {{ labelOf(KB_EVAL_KINDS, row.kind) }} ·
              <el-tag :type="rowTag(row).type" size="small">{{ rowTag(row).text }}</el-tag>
              <span class="eval__row-question">{{ row.question }}</span>
            </span>
          </template>

          <p class="eval__row-line">
            预期依据：{{ row.expected_knowledge || '（资料未覆盖，无预期依据）' }}
          </p>
          <p v-if="row.expect_keywords.length" class="eval__row-line">
            判定关键词：
            <el-tag
              v-for="word in row.expect_keywords"
              :key="word"
              size="small"
              class="eval__keyword"
            >
              {{ word }}
            </el-tag>
            <span class="eval__row-muted">（{{ labelOf(KB_EVAL_EXPECT_MODES, row.expect_mode) }}）</span>
          </p>
          <p class="eval__row-line eval__row-muted">
            各 K 命中：<span v-for="(value, key) in row.recall_by_k" :key="key">K={{ key }}
            {{ value ? '✅' : '❌' }}　</span>
            耗时 {{ row.elapsed_ms }}ms
          </p>

          <div v-for="hit in row.retrieved" :key="hit.chunk_id" class="eval__hit">
            <div class="eval__hit-head">
              <span class="eval__hit-score">{{ hit.similarity.toFixed(4) }}</span>
              <span>{{ hit.document_name || '-' }} / {{ hit.section_title || '（无小节名）' }}</span>
              <el-tag v-if="hit.expected" type="success" size="small">← 预期依据</el-tag>
            </div>
            <p class="eval__hit-snippet">{{ hit.snippet }}</p>
          </div>

          <div v-if="row.answer" class="eval__answer">
            <p class="eval__row-line">回答（发给用户的版本，已过出处校验）：</p>
            <blockquote class="eval__answer-text">{{ row.answer }}</blockquote>
            <p class="eval__row-line eval__row-muted">
              模型原文里的无出处指针：{{ row.draft_leaks.length }} 处
              <span v-if="row.draft_leaks.length">（{{ row.draft_leaks.join('；') }}）</span>
            </p>
          </div>
          <p v-if="row.review_note" class="eval__row-line eval__row-muted">
            复核要点：{{ row.review_note }}
          </p>

          <div class="eval__review">
            <p class="eval__row-line">
              人工评价：
              <el-tag :type="reviewTag(row).type" size="small">{{ reviewTag(row).text }}</el-tag>
              <span v-if="row.reviewed_at" class="eval__row-muted">
                {{ formatDateTime(row.reviewed_at) }} · 评价人
                {{ row.reviewed_by_name ?? `用户 ${row.reviewed_by ?? '-'}` }}
              </span>
            </p>
            <p v-if="row.review_comment" class="eval__row-line">备注：{{ row.review_comment }}</p>
            <div v-if="canManage && run.status === 'succeeded' && row.answer !== null" class="eval__review-form">
              <el-input
                v-model="comments[row.item_id]"
                size="small"
                maxlength="512"
                placeholder="评价备注（可留空）"
                class="eval__review-input"
              />
              <el-button
                size="small"
                :type="row.review_ok === true ? 'success' : 'default'"
                @click="onReview(row, true)"
              >
                {{ reviewWord(row).ok }}
              </el-button>
              <el-button
                size="small"
                :type="row.review_ok === false ? 'danger' : 'default'"
                @click="onReview(row, false)"
              >
                {{ reviewWord(row).bad }}
              </el-button>
              <el-button v-if="row.review_ok !== null" size="small" @click="onReview(row, null)">
                撤销评价
              </el-button>
            </div>
          </div>
        </el-collapse-item>
      </el-collapse>
    </PageCard>

    <PageCard v-if="misses.length" title="未命中与问题分析" subtitle="召回没对上预期依据的题，需要补语料或改写问法">
      <ul class="eval__misses">
        <li v-for="row in misses" :key="row.id">
          {{ row.id }}「{{ row.question }}」未召回到预期依据，当轮实际召回：
          {{ row.retrieved.map((item) => item.section_title || item.chunk_id).join('、') || '（空）' }}
        </li>
      </ul>
    </PageCard>

    <PageCard title="最近评估任务" :subtitle="`库里保留全部历史，这里列最近 ${HISTORY_SIZE} 次；勾选两条已完成的可对比`">
      <template #extra>
        <el-button
          size="small"
          :disabled="selection.length !== 2"
          :loading="comparing"
          @click="onCompare"
        >
          对比所选两次（已选 {{ selection.length }}）
        </el-button>
      </template>
      <el-table :data="history" border stripe @selection-change="onSelect">
        <el-table-column type="selection" width="46" :selectable="(row) => row.status === 'succeeded'" />
        <el-table-column prop="run_id" label="任务号" min-width="120" />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="STATUS_TAGS[row.status] ?? 'info'">
              {{ STATUS_LABELS[row.status] ?? row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="发起时间" min-width="160">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="k" label="K" width="70" />
        <el-table-column label="生成段" width="90">
          <template #default="{ row }">{{ row.generate ? '跑' : '跳过' }}</template>
        </el-table-column>
        <el-table-column label="进度" width="100">
          <template #default="{ row }">{{ row.done }}/{{ row.total }}</template>
        </el-table-column>
        <el-table-column label="命中率" min-width="110">
          <template #default="{ row }">
            {{ row.summary ? `${row.summary.hits}/${row.summary.answerable_total}` : '-' }}
          </template>
        </el-table-column>
        <el-table-column label="失败原因" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">{{ row.error || '-' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="onResume(row)">查看</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!history.length" description="还没有跑过评估" />
      <el-alert
        v-if="history.length && comparable.length < 2"
        type="info"
        :closable="false"
        show-icon
        title="对比需要两条已完成的记录"
        description="跑批中或失败的记录勾不上：前者还没有全部逐题行，后者只跑到中途就停了，摆在一起比会得出假结论。"
        class="eval__note eval__note--tail"
      />
    </PageCard>

    <EvalCasePanel />

    <el-dialog v-model="compareVisible" title="两次评估对比" width="980px" append-to-body>
      <template v-if="compare">
        <div class="eval__compare-head">
          <div v-for="side in SIDES" :key="side.key" class="eval__compare-side">
            <p class="eval__compare-run">{{ side.title }} · {{ compare[side.key].run_id }}</p>
            <p class="eval__row-muted">
              {{ formatDateTime(compare[side.key].created_at) }} · K={{ compare[side.key].k }} ·
              {{ compare[side.key].generate ? '含生成' : '只测召回' }}
            </p>
            <ul class="eval__compare-metrics">
              <li>命中率 {{ hitText(compare[side.key]) }}</li>
              <li>未覆盖题如实说明不足 {{ refuseText(compare[side.key]) }}</li>
              <li>人工判有依据 {{ reviewText(compare[side.key]) }}</li>
              <li>
                无出处指针 {{ leakText(compare[side.key]) }} · 总耗时
                {{ ((compare[side.key].summary?.elapsed_ms ?? 0) / 1000).toFixed(1) }}s
              </li>
            </ul>
          </div>
        </div>

        <el-table :data="compare.rows" border size="small">
          <el-table-column prop="case_no" label="题号" width="80" />
          <el-table-column label="题干" min-width="280">
            <template #default="{ row }">
              <span>{{ latestQuestion(row) }}</span>
              <el-tag v-if="questionChanged(row)" type="warning" size="small">题面有改动</el-tag>
              <p v-if="questionChanged(row)" class="eval__row-muted">
                先跑那一次问的是：{{ row.left.question }}
              </p>
            </template>
          </el-table-column>
          <el-table-column label="先跑" width="90">
            <template #default="{ row }">{{ row.left ? hitWord(row.left) : '—' }}</template>
          </el-table-column>
          <el-table-column label="后跑" width="90">
            <template #default="{ row }">{{ row.right ? hitWord(row.right) : '—' }}</template>
          </el-table-column>
          <el-table-column label="变化" width="110">
            <template #default="{ row }">
              <el-tag :type="compareShift(row).type" size="small">{{ compareShift(row).text }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="先跑评价" min-width="130">
            <template #default="{ row }">{{ row.left ? reviewTag(row.left).text : '—' }}</template>
          </el-table-column>
          <el-table-column label="后跑评价" min-width="130">
            <template #default="{ row }">{{ row.right ? reviewTag(row.right).text : '—' }}</template>
          </el-table-column>
        </el-table>
        <p class="eval__hint">
          命中列取的是各次运行时留下的快照，所以"改了关键词之后同一题的命中变了"这件事会显出来，
          而不是被当前用例覆盖掉。删掉的题只出现在它跑过的那一侧。
        </p>
      </template>
      <template #footer>
        <el-button @click="compareVisible = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.eval__form {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--acc-gap-base);
}

.eval__field {
  display: flex;
  align-items: center;
  gap: var(--acc-gap-sm);
}

.eval__label {
  font-size: 13px;
  color: var(--acc-text-regular);
}

.eval__hint {
  margin: var(--acc-gap-sm) 0 0;
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.eval__note {
  margin-bottom: var(--acc-gap-base);
}

.eval__progress {
  margin-bottom: var(--acc-gap-sm);
}

.eval__stats {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: var(--acc-gap-base);
  margin-bottom: var(--acc-gap-base);
}

.eval__stat {
  display: flex;
  flex-direction: column;
  gap: var(--acc-gap-xs);
  padding: var(--acc-gap-base);
  background-color: var(--acc-bg-layout);
  border-radius: var(--acc-radius-base);
}

.eval__stat-value {
  font-size: 22px;
  font-weight: 600;
  color: var(--acc-text-primary);
}

.eval__stat-value--bad {
  color: var(--acc-color-danger);
}

.eval__stat-label {
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.eval__sweep {
  max-width: 520px;
}

.eval__report {
  max-height: 420px;
  margin: 0;
  overflow: auto;
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

.eval__row-title {
  display: flex;
  align-items: center;
  gap: var(--acc-gap-sm);
  font-size: 13px;
}

.eval__row-question {
  color: var(--acc-text-secondary);
}

.eval__row-line {
  margin: var(--acc-gap-xs) 0;
  font-size: 13px;
  color: var(--acc-text-regular);
}

.eval__row-muted {
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.eval__keyword {
  margin-right: var(--acc-gap-xs);
}

.eval__hit {
  padding: var(--acc-gap-sm) 0;
  border-top: 1px dashed var(--acc-border-color);
}

.eval__hit-head {
  display: flex;
  align-items: center;
  gap: var(--acc-gap-sm);
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.eval__hit-score {
  font-weight: 600;
  color: var(--acc-text-primary);
}

.eval__hit-snippet {
  margin: var(--acc-gap-xs) 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--acc-text-regular);
}

.eval__answer {
  margin-top: var(--acc-gap-sm);
}

.eval__answer-text {
  margin: 0;
  padding: var(--acc-gap-sm) var(--acc-gap-base);
  font-size: 13px;
  line-height: 1.7;
  color: var(--acc-text-primary);
  background-color: var(--acc-bg-layout);
  border-left: 3px solid var(--acc-color-primary, var(--acc-border-color));
  border-radius: var(--acc-radius-sm);
  white-space: pre-wrap;
  word-break: break-word;
}

.eval__misses {
  margin: 0;
  padding-left: var(--acc-gap-base);
  font-size: 13px;
  line-height: 1.8;
  color: var(--acc-text-regular);
}

.eval__note--tail {
  margin-top: var(--acc-gap-base);
  margin-bottom: 0;
}

.eval__review {
  padding-top: var(--acc-gap-sm);
  margin-top: var(--acc-gap-sm);
  border-top: 1px dashed var(--acc-border-color);
}

.eval__review-form {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--acc-gap-sm);
}

.eval__review-input {
  max-width: 360px;
}

.eval__compare-head {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: var(--acc-gap-base);
  margin-bottom: var(--acc-gap-base);
}

.eval__compare-side {
  padding: var(--acc-gap-base);
  background-color: var(--acc-bg-layout);
  border-radius: var(--acc-radius-base);
}

.eval__compare-run {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--acc-text-primary);
}

.eval__compare-metrics {
  margin: var(--acc-gap-xs) 0 0;
  padding-left: var(--acc-gap-base);
  font-size: 12px;
  line-height: 1.8;
  color: var(--acc-text-regular);
}
</style>
