<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import { KB_DOC_STATUSES, KB_DOC_STATUS_TAGS, kbApi, labelOf, toOptions } from '@/api'
import PageCard from '@/components/PageCard.vue'
import { usePermission } from '@/composables/usePermission'

/**
 * 知识库文档列表：台账、分块预览、入库、重新入库与删除。
 *
 * 预览走 GET /kb/documents/{id}/chunks，读的是分块正文表 t_kb_chunk，并同时带回向量库的条数——
 * 台账的分块数只是个数，"切得对不对、有没有把句子切断"必须看到原文才能判断。
 * 入库带内容级查重：同一份资料换个文件名再传会被 10009 拦下，由本页弹框问「覆盖 / 沿用旧记录 /
 * 什么都不做」，而不是默默往索引里灌第二份一模一样的块。
 * 写操作（入库/重灌/删除）要 kb:manage：调度员能核对资料有没有那句话，但不能把索引删掉。
 */
const query = reactive({ page: 1, page_size: 20, keyword: '', status: '' })
const result = ref({ items: [], total: 0, page: 1, page_size: 20 })
const stats = ref(null)
const loading = ref(false)

const importDialog = ref(false)
const uploading = ref(false)
const ingestPath = ref('')
const ingesting = ref(false)
const reprocessingId = ref(null)

const drawer = ref(false)
const chunksOf = ref(emptyChunks())
const chunkLoading = ref(false)

const { has } = usePermission()
const canManage = computed(() => has('kb:manage'))
const statusOptions = toOptions(KB_DOC_STATUSES)

/** 与后端 SUPPORTED_SUFFIXES / MAX_UPLOAD_BYTES 同口径，别把拒绝挪到服务器上做 */
const UPLOAD_SUFFIXES = ['.pdf', '.md', '.markdown', '.txt']
const MAX_UPLOAD_MB = 32

function emptyChunks(documentId = null, documentName = '') {
  return {
    document_id: documentId,
    document_name: documentName,
    status: '',
    expected_chunk_count: 0,
    vector_chunk_count: 0,
    chunks: [],
    quality: null,
  }
}

function suffixOf(name) {
  const dot = String(name || '').lastIndexOf('.')
  return dot > 0 ? name.slice(dot).toLowerCase() : ''
}

/**
 * 上传前本地预检。
 *
 * el-upload 的 accept 只过滤文件选择对话框，拖拽进来的文件绕得过去；不预检的话，
 * 一个 300MB 的误传会先完整上传几十秒，再由后端拒绝并返回 422。
 */
function beforeUpload(file) {
  const suffix = suffixOf(file.name)
  if (!UPLOAD_SUFFIXES.includes(suffix)) {
    ElMessage.error(`不支持的文件类型 ${suffix || '（无扩展名）'}，可用：${UPLOAD_SUFFIXES.join(' / ')}`)
    return false
  }
  if (file.size > MAX_UPLOAD_MB * 1024 * 1024) {
    ElMessage.error(
      `文件 ${(file.size / 1024 / 1024).toFixed(1)}MB 超过 ${MAX_UPLOAD_MB}MB 上限，请先在服务器上准备好再按路径入库`,
    )
    return false
  }
  return true
}

/** 台账与向量库两个数放一起看：不等就说明索引写了一半或被外部清过，页面直说不猜 */
const indexDrift = computed(() => {
  if (!stats.value) return null
  if (stats.value.chunk_total === stats.value.vector_count) return null
  return { ledger: stats.value.chunk_total, vector: stats.value.vector_count }
})

/** 分块长度分布：判定口径全在后端算，这里只负责说出来 */
const quality = computed(() => chunksOf.value.quality)

const qualitySummary = computed(() => {
  const q = quality.value
  if (!q || !q.total) return ''
  return `共 ${q.total} 块 · 最短 ${q.min_chars} / 中位 ${q.median_chars} / 平均 ${q.avg_chars} / 最长 ${q.max_chars} 字 · 落在 ${q.band_start}–${q.band_end} 字区间内的 ${q.healthy}/${q.total}`
})

/**
 * 单块标记。两类越界的语气必须不同：
 * 超过上限只可能是旧口径灌进来的存量，是要动手的；低于下限往往就是一句话小节
 * （"知识点：X 是什么？"清洗后本来就不足 200 字），报成故障只会让人去改坏好好的语料。
 */
function chunkTag(charCount) {
  const q = quality.value
  if (!q) return null
  if (charCount > q.band_end) return { type: 'danger', text: '超上限' }
  if (charCount < q.band_start) return { type: 'info', text: '偏短' }
  return null
}

const summaryCards = computed(() => {
  const data = stats.value
  if (!data) return []
  const readyTone = data.document_ready === data.document_total ? 'success' : 'warning'
  const driftTone = data.vector_count === data.chunk_total ? 'success' : 'warning'
  return [
    { label: '文档总数', value: data.document_total, tone: 'default' },
    { label: '已就绪', value: data.document_ready, tone: readyTone },
    { label: '分块数', value: data.chunk_total, tone: 'default' },
    { label: '向量条数', value: data.vector_count, tone: driftTone },
    {
      label: '嵌入服务',
      value: data.embedding_reachable ? (data.embedding_model_installed ? '正常' : '缺模型') : '不可达',
      tone: data.embedding_reachable ? (data.embedding_model_installed ? 'success' : 'warning') : 'danger',
    },
    { label: '生成端', value: data.llm_ready ? '已配置' : '缺密钥', tone: data.llm_ready ? 'success' : 'warning' },
  ]
})

async function load() {
  loading.value = true
  try {
    const params = { page: query.page, page_size: query.page_size }
    if (query.keyword.trim()) params.keyword = query.keyword.trim()
    if (query.status) params.status = query.status
    const [page, counters] = await Promise.all([kbApi.listDocuments(params), kbApi.stats()])
    result.value = page
    stats.value = counters
  } finally {
    loading.value = false
  }
}

function onSearch() {
  query.page = 1
  load()
}

/**
 * 一篇文档的三个落点放在一起看：台账记的分块数、t_kb_chunk 的正文行数、向量库里的条数。
 * 三处应当相等；不等多半是入库或重灌中途失败（向量写完了正文没写完，或反过来），
 * 对这篇小说重灌即可对齐。这里只报数，不猜原因。
 */
const chunkReconcile = computed(() => {
  const data = chunksOf.value
  if (!data.document_id) return null
  const stored = data.chunks.length
  const vector = data.vector_chunk_count
  if (data.expected_chunk_count === stored && stored === vector) return null
  return `台账记 ${data.expected_chunk_count} 块，分块正文 ${stored} 行，向量库 ${vector} 条。` +
    '三处是同一批内容的三个落点，数目不等说明其中一处没写完；对这篇重新入库即可对齐。'
})

async function openPreview(row) {
  drawer.value = true
  chunkLoading.value = true
  try {
    chunksOf.value = await kbApi.chunks(row.id)
  } catch {
    // 失败提示已由请求层统一弹出，这里把抽屉清空，避免继续显示上一篇的正文
    chunksOf.value = emptyChunks(row.id, row.name)
  } finally {
    chunkLoading.value = false
  }
}

/**
 * 后端 10009（内容与库里另一篇逐字节相同）三选一。
 *
 * 默认让后端拒绝，而不是自动覆盖或自动跳过：覆盖会删掉另一篇的台账与向量，
 * 跳过则用户以为传了两份、实际库里只有一份 —— 两个都是"做了用户没要求的事"，
 * 所以把选择权交回去。关闭弹框（X / Esc）= 什么都不做，库里保持原样。
 */
async function askConflict(message) {
  try {
    await ElMessageBox.confirm(message, '内容与库里另一篇重复', {
      type: 'warning',
      confirmButtonText: '覆盖那一篇',
      cancelButtonText: '沿用旧记录',
      distinguishCancelAndClose: true,
    })
    return 'overwrite'
  } catch (action) {
    return action === 'cancel' ? 'skip' : null
  }
}

/**
 * 入库 + 查重处置重发，两个入口共用。
 *
 * 第一次总是带 error：只有真的撞上重复才弹框，弹一次问完就带用户选的口径重发，
 * 不轮询"到底有几种冲突"。返回 null 表示这次入库没发生（被拒绝、且用户选择不处理）。
 */
async function runIngest(send) {
  try {
    return await send('error')
  } catch (error) {
    if (error?.response?.data?.code !== 10009) return null
    const mode = await askConflict(error.response.data.message)
    if (!mode) return null
    return await send(mode)
  }
}

function reportIngest(out) {
  if (out.deduped) {
    ElMessage.info(`「${out.document.name}」的内容与库里已有记录相同，沿用旧台账，没有重新向量化`)
    return
  }
  ElMessage.success(
    `已入库「${out.document.name}」：${out.chunk_count} 个分块，耗时 ${(out.elapsed_ms / 1000).toFixed(1)} 秒`,
  )
}

async function onSubmitFile(options) {
  uploading.value = true
  try {
    const out = await runIngest((mode) => kbApi.upload(options.file, mode))
    if (!out) return
    reportIngest(out)
    importDialog.value = false
    await load()
  } catch {
    // 422/503 的原文提示由请求层负责，这里只负责把"上传中"状态收掉
  } finally {
    uploading.value = false
  }
}

/** 按服务器绝对路径入库：大文件先在服务器上放好，省一次几十 MB 的上传 */
async function onIngestPath() {
  const sourcePath = ingestPath.value.trim()
  if (!sourcePath) {
    ElMessage.warning('请填写服务器上的文件绝对路径')
    return
  }
  ingesting.value = true
  try {
    const out = await runIngest((mode) =>
      kbApi.ingest({ source_path: sourcePath, on_conflict: mode }),
    )
    if (!out) return
    reportIngest(out)
    ingestPath.value = ''
    importDialog.value = false
    await load()
  } catch {
    // 路径不存在 / 嵌入服务没起，都由请求层原样报出来
  } finally {
    ingesting.value = false
  }
}

/**
 * 重新入库：按台账里的原路径重解析、重向量化。
 *
 * 分块口径（CHUNK_SIZE 等）是配置，改了只影响之后的入库，向量库里的存量还是旧切法。
 * 没有这个入口，唯一的补救是先删台账再重导 —— 而按路径入库的原件在用户自己机器上，
 * 删了不一定灌得回来。
 */
async function onReprocess(row) {
  try {
    await ElMessageBox.confirm(
      `按台账路径「${row.source_path}」重新解析并向量化「${row.name}」？` +
        `现有的 ${row.chunk_count} 个分块会先整体清掉再重写，这几秒里这篇查不到内容。`,
      '重新入库确认',
      { type: 'warning', confirmButtonText: '重新入库', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  reprocessingId.value = row.id
  try {
    const out = await kbApi.reprocess(row.id)
    ElMessage.success(
      `已重新入库「${out.document.name}」：${out.chunk_count} 个分块，耗时 ${(out.elapsed_ms / 1000).toFixed(1)} 秒`,
    )
  } catch {
    // 重灌失败会留下 failed 台账与空向量，列表要如实反映，所以失败也要 load()
  } finally {
    reprocessingId.value = null
    await load()
    if (drawer.value && chunksOf.value.document_id === row.id) await openPreview(row)
  }
}

async function onRemove(row) {
  try {
    await ElMessageBox.confirm(
      `删除「${row.name}」及其 ${row.chunk_count} 个向量分块？删除后这些内容立刻不再被检索到，不可恢复。` +
        '上传进来的副本会一并清理；按路径入库的原件仍留在服务器上。',
      '删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  const out = await kbApi.remove(row.id)
  ElMessage.success(out?.removed_file ? '文档、向量与上传副本已删除' : '文档及其向量已删除')
  if (chunksOf.value.document_id === row.id) drawer.value = false
  await load()
}

onMounted(load)
</script>

<template>
  <div class="acc-page">
    <PageCard title="知识库状态" subtitle="台账、向量库与外部服务（Embedding / 生成端）的可达性">
      <div v-loading="loading && !stats" class="kb__stats">
        <div v-for="card in summaryCards" :key="card.label" class="kb__stat" :data-tone="card.tone">
          <span class="kb__stat-value">{{ card.value }}</span>
          <span class="kb__stat-label">{{ card.label }}</span>
        </div>
      </div>
      <el-alert
        v-if="stats && !stats.embedding_reachable"
        type="error"
        :closable="false"
        show-icon
        title="嵌入服务不可达"
        :description="`本地 Ollama 未启动或模型 ${stats.embedding_model} 未拉取，现在入库会失败、检索也会报错。${stats.message || ''}`"
        class="kb__note"
      />
      <el-alert
        v-else-if="stats && !stats.llm_ready"
        type="warning"
        :closable="false"
        show-icon
        title="生成端未配置"
        description="缺少 DASHSCOPE_API_KEY：检索仍可用，但「知识库问答」与评估跑批的生成段会直接报 503。"
        class="kb__note"
      />
      <el-alert
        v-if="indexDrift"
        type="warning"
        :closable="false"
        show-icon
        title="索引与台账漂移"
        :description="`台账累计 ${indexDrift.ledger} 个分块，向量库里实际有 ${indexDrift.vector} 条。多半是入库中途失败或向量目录被手工清理过，建议把有差异的文档删掉重灌。`"
        class="kb__note"
      />
    </PageCard>

    <PageCard title="知识库文档" subtitle="已入库文档的台账、分块预览与导入删除">
      <template #extra>
        <el-input
          v-model="query.keyword"
          clearable
          placeholder="文档名 / 来源路径"
          style="width: 200px"
          @keyup.enter="onSearch"
          @clear="onSearch"
        />
        <el-select
          v-model="query.status"
          clearable
          placeholder="状态"
          style="width: 140px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option
            v-for="item in statusOptions"
            :key="item.value"
            :label="item.label"
            :value="item.value"
          />
        </el-select>
        <el-button style="margin-left: 8px" @click="onSearch">查询</el-button>
        <el-button v-if="canManage" type="primary" @click="importDialog = true">导入文档</el-button>
      </template>

      <el-table v-loading="loading" :data="result.items" border stripe>
        <el-table-column prop="name" label="文档名称" min-width="200" show-overflow-tooltip />
        <el-table-column prop="file_type" label="类型" width="90" />
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag :type="KB_DOC_STATUS_TAGS[row.status] ?? 'info'">
              {{ labelOf(KB_DOC_STATUSES, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="chunk_count" label="分块数" width="90" />
        <el-table-column prop="char_count" label="字符数" width="100" />
        <el-table-column label="嵌入模型" min-width="160">
          <template #default="{ row }">{{ row.embed_model }} · {{ row.embed_dim }} 维</template>
        </el-table-column>
        <el-table-column label="来源路径" min-width="240" show-overflow-tooltip>
          <template #default="{ row }">{{ row.source_path }}</template>
        </el-table-column>
        <el-table-column label="失败原因" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">{{ row.error_message || '-' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="210" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openPreview(row)">预览分块</el-button>
            <el-button
              v-if="canManage"
              link
              type="primary"
              :loading="reprocessingId === row.id"
              :disabled="uploading || ingesting"
              @click="onReprocess(row)"
            >
              {{ row.status === 'failed' ? '重试入库' : '重新入库' }}
            </el-button>
            <el-button v-if="canManage" link type="danger" @click="onRemove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="query.page"
        :page-size="query.page_size"
        :total="result.total"
        layout="total, prev, pager, next"
        class="kb__pager"
        @current-change="load"
      />
      <el-empty v-if="!result.items.length" description="没有符合条件的文档" />
    </PageCard>

    <el-drawer v-model="drawer" size="60%" :title="`分块预览 - ${chunksOf.document_name}`">
      <div v-loading="chunkLoading" class="kb__chunks">
        <el-alert
          v-if="chunksOf.status && chunksOf.status !== 'ready'"
          type="warning"
          :closable="false"
          show-icon
          title="该文档未处于就绪状态"
          :description="`当前状态「${labelOf(KB_DOC_STATUSES, chunksOf.status)}」，下面看到的是已经写进分块正文表的部分。`"
          class="kb__note"
        />
        <el-alert
          v-else-if="chunkReconcile"
          type="warning"
          :closable="false"
          show-icon
          title="台账、分块正文与向量库三数不符"
          :description="chunkReconcile"
          class="kb__note"
        />
        <el-alert
          v-if="quality && quality.too_large"
          type="warning"
          :closable="false"
          show-icon
          :title="`有 ${quality.too_large} 个分块超过 ${quality.band_end} 字`"
          :description="`当前的切块上限是 ${quality.band_end} 字，超过它的块只可能是旧口径灌进来的存量（第 ${quality.large_indexes.join('、')} 块）。点这一行的「重新入库」按原路径重灌一次就会收敛。`"
          class="kb__note"
        />
        <el-alert
          v-else-if="quality && quality.too_small"
          type="info"
          :closable="false"
          show-icon
          :title="`有 ${quality.too_small} 个分块不足 ${quality.band_start} 字`"
          description="这类通常是「知识点：X 是什么？」这种一句话小节，原文本身就短；分块刻意不跨小节合并（会把页码和小节名弄乱），所以这不是故障，不需要动手。"
          class="kb__note"
        />
        <p v-if="chunksOf.chunks.length" class="kb__quality">
          分块正文 {{ chunksOf.chunks.length }} 行 · 向量库 {{ chunksOf.vector_chunk_count }} 条 ·
          台账 {{ chunksOf.expected_chunk_count }} 块
        </p>
        <p v-if="qualitySummary" class="kb__quality">{{ qualitySummary }}</p>
        <div v-for="chunk in chunksOf.chunks" :key="chunk.chunk_id" class="kb__chunk">
          <div class="kb__chunk-head">
            <span class="kb__chunk-index">#{{ chunk.chunk_index }}</span>
            <el-tag v-if="chunkTag(chunk.char_count)" :type="chunkTag(chunk.char_count).type" size="small">
              {{ chunkTag(chunk.char_count).text }}
            </el-tag>
            <span class="kb__chunk-src">
              {{ chunk.section_title || '（无小节名）' }}
              <template v-if="chunk.page_no"> · 第 {{ chunk.page_no }} 页</template>
              · {{ chunk.char_count }} 字
            </span>
            <span class="kb__chunk-id">{{ chunk.chunk_id }}</span>
          </div>
          <p class="kb__chunk-text">{{ chunk.text }}</p>
        </div>
        <el-empty
          v-if="!chunkLoading && !chunksOf.chunks.length"
          description="分块正文表里还没有这篇的块"
        />
      </div>
    </el-drawer>

    <el-dialog v-model="importDialog" title="导入文档" width="560px">
      <el-upload
        drag
        :show-file-list="false"
        :before-upload="beforeUpload"
        :http-request="onSubmitFile"
        :disabled="uploading || ingesting"
        accept=".pdf,.md,.markdown,.txt"
      >
        <div class="el-upload__text">
          <template v-if="uploading">上传并向量化中，大文件要几十秒，请不要关闭本弹窗…</template>
          <template v-else>拖拽文件到此，或<em>点击选择</em></template>
        </div>
        <template #tip>
          <div class="el-upload__tip">
            支持 pdf / md / markdown / txt，单个不超过 {{ MAX_UPLOAD_MB }}MB；上传后立即向量化入库。
            内容与库里某篇逐字节相同时会被拦下，由你选覆盖那一篇还是沿用旧记录。
          </div>
        </template>
      </el-upload>
      <el-progress
        v-if="uploading"
        :percentage="100"
        :indeterminate="true"
        :duration="2"
        :show-text="false"
        class="kb__progress"
      />

      <el-divider>或在服务器上按绝对路径入库</el-divider>
      <div class="kb__path-row">
        <el-input v-model="ingestPath" placeholder="如 D:\data\kb\平台知识库.md" :disabled="ingesting || uploading" />
        <el-button :loading="ingesting" :disabled="uploading" @click="onIngestPath">按路径入库</el-button>
      </div>
      <template #footer>
        <el-button :disabled="uploading || ingesting" @click="importDialog = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.kb__stats {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: var(--acc-gap-base);
}

.kb__stat {
  display: flex;
  flex-direction: column;
  gap: var(--acc-gap-xs);
  padding: var(--acc-gap-base);
  background-color: var(--acc-bg-layout);
  border-radius: var(--acc-radius-base);
}

.kb__stat-value {
  font-size: 24px;
  font-weight: 600;
  color: var(--acc-text-primary);
}

.kb__stat[data-tone='success'] .kb__stat-value {
  color: var(--acc-color-success);
}

.kb__stat[data-tone='warning'] .kb__stat-value {
  color: var(--acc-color-warning);
}

.kb__stat[data-tone='danger'] .kb__stat-value {
  color: var(--acc-color-danger);
}

.kb__stat-label {
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.kb__pager {
  justify-content: flex-end;
  margin-top: var(--acc-gap-base);
}

.kb__note {
  margin-top: var(--acc-gap-base);
}

.kb__chunk {
  padding: var(--acc-gap-base) 0;
  border-bottom: 1px solid var(--acc-border-color);
}

.kb__chunk-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--acc-gap-sm);
  margin-bottom: var(--acc-gap-xs);
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.kb__chunk-index {
  font-weight: 600;
  color: var(--acc-text-primary);
}

.kb__chunk-id {
  margin-left: auto;
}

.kb__chunk-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.7;
  color: var(--acc-text-regular);
  white-space: pre-wrap;
  word-break: break-word;
}

.kb__path-row {
  display: flex;
  gap: var(--acc-gap-sm);
}

.kb__quality {
  margin: var(--acc-gap-sm) 0 0;
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.kb__progress {
  margin-top: var(--acc-gap-sm);
}
</style>
