<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import { KB_EVAL_EXPECT_MODES, KB_EVAL_KINDS, kbApi, labelOf, toOptions } from '@/api'
import PageCard from '@/components/PageCard.vue'
import { usePermission } from '@/composables/usePermission'

/**
 * 评估用例管理：题目就是跑批要考的那一份，存在表里而不是代码里。
 *
 * 改这里只影响之后的跑批：已经跑完的那些行交的是当时的题面与关键词快照。
 * 后端把这个规则写死在两处（题号不可改、结果行不引用用例主键），
 * 所以页面上不必提醒"改完记得重跑"，历史本来就不会跟着变。
 *
 * 校验口径与 app/schemas/kb.py 逐条对齐（题号字符集、关键词个数与长度、可回答题必须有词）：
 * 前端先拦一道是为了少一次往返和一句红色 Toast，不是为了替代后端。
 * 真正定生死的仍是后端——命令行 scripts/kb_eval.py 走的是同一套 Schema。
 */
const CASE_NO_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,15}$/
const KEYWORD_MAX_LENGTH = 64
const KEYWORD_TOTAL_MAX = 20
const EMPTY_FORM = {
  case_no: '',
  kind: 'direct',
  question: '',
  expected_knowledge: '',
  expect_keywords: [],
  expect_mode: 'any',
  review_note: '',
}

const cases = ref([])
const loading = ref(false)
const filterKind = ref('')
const keyword = ref('')

const dialogVisible = ref(false)
const editingId = ref(null)
const submitting = ref(false)
const form = reactive({ ...EMPTY_FORM, expect_keywords: [] })

const { has } = usePermission()
const canManage = computed(() => has('kb:manage'))

const kindOptions = toOptions(KB_EVAL_KINDS)
const modeOptions = toOptions(KB_EVAL_EXPECT_MODES)

async function load() {
  loading.value = true
  try {
    const params = {}
    if (filterKind.value) params.kind = filterKind.value
    if (keyword.value.trim()) params.keyword = keyword.value.trim()
    cases.value = await kbApi.evalCases(params).catch(() => [])
  } finally {
    loading.value = false
  }
}

function openCreate() {
  editingId.value = null
  Object.assign(form, EMPTY_FORM, { expect_keywords: [] })
  dialogVisible.value = true
}

function openEdit(row) {
  editingId.value = row.id
  Object.assign(form, {
    case_no: row.case_no,
    kind: row.kind,
    question: row.question,
    expected_knowledge: row.expected_knowledge ?? '',
    expect_keywords: [...row.expect_keywords],
    expect_mode: row.expect_mode,
    review_note: row.review_note ?? '',
  })
  dialogVisible.value = true
}

function validate() {
  const caseNo = form.case_no.trim()
  const question = form.question.trim()
  if (!CASE_NO_PATTERN.test(caseNo)) {
    ElMessage.warning('题号只能是字母数字开头、由字母数字下划线点横线组成，不超过 16 位')
    return null
  }
  if (!question) {
    ElMessage.warning('题干不能为空')
    return null
  }
  const words = []
  for (const raw of form.expect_keywords) {
    const word = String(raw).trim()
    if (!word || words.includes(word)) continue
    if (word.length > KEYWORD_MAX_LENGTH) {
      ElMessage.warning(`判定关键词「${word.slice(0, 12)}…」超过 ${KEYWORD_MAX_LENGTH} 字：过长的词永远搜不到`)
      return null
    }
    words.push(word)
  }
  if (words.length > KEYWORD_TOTAL_MAX) {
    ElMessage.warning(`判定关键词最多 ${KEYWORD_TOTAL_MAX} 个`)
    return null
  }
  if (form.kind !== 'uncovered' && !words.length) {
    ElMessage.warning(
      '可回答题至少要给一个判定关键词：命中只看召回片段原文是否含这些词，没有关键词的题永远判未命中',
    )
    return null
  }
  return {
    case_no: caseNo,
    kind: form.kind,
    question,
    expected_knowledge: form.expected_knowledge.trim() || null,
    expect_keywords: words,
    expect_mode: form.expect_mode,
    review_note: form.review_note.trim() || null,
  }
}

async function onSubmit() {
  const payload = validate()
  if (!payload) return
  submitting.value = true
  try {
    if (editingId.value) {
      await kbApi.updateEvalCase(editingId.value, payload)
      ElMessage.success(`题目 ${payload.case_no} 已更新，下一次跑批生效`)
    } else {
      await kbApi.createEvalCase(payload)
      ElMessage.success(`题目 ${payload.case_no} 已加入问题集`)
    }
    dialogVisible.value = false
    await load()
  } finally {
    submitting.value = false
  }
}

async function onRemove(row) {
  try {
    await ElMessageBox.confirm(
      `删除题目 ${row.case_no}？历次跑批的结果不会跟着消失，但下一次跑批不再考这道题。`,
      '删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await kbApi.deleteEvalCase(row.id)
  ElMessage.success(`题目 ${row.case_no} 已删除`)
  await load()
}

onMounted(load)
</script>

<template>
  <PageCard title="评估用例" subtitle="跑批要考的题面、判定关键词与复核要点，按建号顺序出题">
    <template #extra>
      <el-select v-model="filterKind" placeholder="全部题型" clearable size="small" style="width: 130px" @change="load">
        <el-option v-for="item in kindOptions" :key="item.value" :label="item.label" :value="item.value" />
      </el-select>
      <el-input
        v-model="keyword"
        clearable
        placeholder="题号 / 题干 / 依据"
        size="small"
        style="width: 200px; margin-left: 8px"
        @keyup.enter="load"
        @clear="load"
      />
      <el-button v-if="canManage" type="primary" size="small" style="margin-left: 8px" @click="openCreate">
        新建题目
      </el-button>
    </template>

    <el-table v-loading="loading" :data="cases" border stripe size="small">
      <el-table-column prop="case_no" label="题号" width="90" />
      <el-table-column label="题型" width="110">
        <template #default="{ row }">
          <el-tag size="small" :type="row.kind === 'uncovered' ? 'warning' : 'info'">
            {{ labelOf(KB_EVAL_KINDS, row.kind) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="question" label="题干" min-width="240" show-overflow-tooltip />
      <el-table-column label="预期依据" min-width="180" show-overflow-tooltip>
        <template #default="{ row }">{{ row.expected_knowledge || '-' }}</template>
      </el-table-column>
      <el-table-column label="判定关键词" min-width="220">
        <template #default="{ row }">
          <el-tag v-for="word in row.expect_keywords" :key="word" size="small" class="case__keyword">
            {{ word }}
          </el-tag>
          <span v-if="!row.expect_keywords.length" class="case__muted">（不设：只看未覆盖）</span>
        </template>
      </el-table-column>
      <el-table-column label="口径" width="90">
        <template #default="{ row }">{{ labelOf(KB_EVAL_EXPECT_MODES, row.expect_mode) }}</template>
      </el-table-column>
      <el-table-column label="复核要点" min-width="180" show-overflow-tooltip>
        <template #default="{ row }">{{ row.review_note || '-' }}</template>
      </el-table-column>
      <el-table-column v-if="canManage" label="操作" width="120" fixed="right">
        <template #default="{ row }">
          <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
          <el-button link type="danger" @click="onRemove(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-empty v-if="!loading && !cases.length" description="用例表是空的，跑批会直接失败" />
    <p v-if="!cases.length" class="case__hint">
      可执行 <code>uv run python scripts/kb_eval_seed.py</code> 导入初始问题集（按题号幂等，改过的题不会被盖掉），也可在这里逐题新建。
    </p>

    <el-alert
      type="info"
      :closable="false"
      show-icon
      title="改了题面，历史结果会跟着变吗"
      description="不会。每次跑批把当时的题干与关键词一起存进逐题结果，题号又是不可改的，所以半年前那份报表说的仍是当时那道题。改动只从这里往下生效。"
      class="case__note"
    />

    <el-dialog
      v-model="dialogVisible"
      :title="editingId ? `编辑题目 ${form.case_no}` : '新建题目'"
      width="640px"
      append-to-body
    >
      <el-form :model="form" label-width="92px">
        <el-form-item label="题号">
          <el-input v-model="form.case_no" :disabled="Boolean(editingId)" placeholder="如 Q11，建后不可改" />
        </el-form-item>
        <el-form-item label="题型">
          <el-select v-model="form.kind" style="width: 180px">
            <el-option v-for="item in kindOptions" :key="item.value" :label="item.label" :value="item.value" />
          </el-select>
          <span class="case__muted case__after">「资料未覆盖」用来验证会不会如实说资料不足</span>
        </el-form-item>
        <el-form-item label="题干">
          <el-input v-model="form.question" type="textarea" :rows="2" maxlength="2000" placeholder="要问的那句话" />
        </el-form-item>
        <el-form-item label="预期依据">
          <el-input v-model="form.expected_knowledge" maxlength="512" placeholder="资料里的小节标题或要点" />
        </el-form-item>
        <el-form-item label="判定关键词">
          <el-select
            v-model="form.expect_keywords"
            multiple
            filterable
            tag-type="success"
            allow-create
            default-first-option
            placeholder="输入后回车添加，如 4090"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="命中口径">
          <el-radio-group v-model="form.expect_mode">
            <el-radio v-for="item in modeOptions" :key="item.value" :value="item.value">{{ item.label }}</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="复核要点">
          <el-input
            v-model="form.review_note"
            type="textarea"
            :rows="2"
            maxlength="512"
            show-word-limit
            placeholder="人工核对时该盯什么"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="onSubmit">保存</el-button>
      </template>
    </el-dialog>
  </PageCard>
</template>

<style scoped>
.case__keyword {
  margin: 0 var(--acc-gap-xs) var(--acc-gap-xs) 0;
}

.case__muted {
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.case__after {
  margin-left: var(--acc-gap-sm);
}

.case__hint {
  margin: var(--acc-gap-sm) 0 0;
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.case__note {
  margin-top: var(--acc-gap-base);
}
</style>
