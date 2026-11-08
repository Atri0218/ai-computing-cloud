<script setup>
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, nextTick, onMounted, ref, watch } from 'vue'

import MarkdownLite from '@/components/MarkdownLite.vue'
import PageCard from '@/components/PageCard.vue'
import { chatApi, kbApi } from '@/api'
import { useChatStreamStore } from '@/stores/chatStream'
import { useUserStore } from '@/stores/user'

/**
 * 智能问答：中间一整条对话流，会话历史收到右侧。
 *
 * 四个和后端约定相关的实现点：
 * 1. 会话是懒创建的 —— 进页面不建会话，第一次提问才建。否则每个点开菜单的人
 *    都会在 t_chat_session 留一条空会话，列表被自己的误点塞满；
 * 2. 历史分页取的是「最后一页」：接口按 id 正序返回，page=1 是最早的消息，
 *    直接拿第一页会把开场白当成最近对话显示出来；
 * 3. 出处是 assistant 行的 citations 快照，不是实时检索结果：
 *    源文档改版或删除后，老答案仍要对得上当时看到的资料；
 * 4. 答案是流式的：delta 事件逐段累加到这一轮的 text 上，done 事件带着「出处闸门
 *    清洗并落库后的定稿」整段替换。闸门只能在正文全部到手后逐字核对，
 *    所以流里下发的是模型原文，收尾那一下可能有个别字句变化——那不是重打一遍，
 *    是「资料里没有的页面路径」被降级掉了；
 * 5. 生成中的那一轮存在 useChatStreamStore 里，不在这个组件里：切到别的菜单不会
 *    把连接掐掉（见 store 的说明），回到本页时按会话 id 接回来继续显示。
 */
const PAGE_SIZE = 200

const userStore = useUserStore()
const chatStream = useChatStreamStore()
const sessions = ref([])
const currentId = ref(null)
const messages = ref([])
const draft = ref('')
const loadingMessages = ref(false)
const pageNo = ref(1)
const scrollRef = ref(null)
// 收录篇数只有能读知识库台账的角色拿得到（/kb/stats 要 kb:view），
// 客户问同一个页面时这块直接不显示，而不是报 403 或显示 0 骗人
const documentCount = ref(null)

const current = computed(() => sessions.value.find((item) => item.id === currentId.value) ?? null)
const hasEarlier = computed(() => pageNo.value > 1)
const canReadKbLedger = computed(() => userStore.hasPermission('kb:view'))
/** 挂在这会话上的那一轮：不在本页生成时是 null，所以切会话不会串内容 */
const pending = computed(() => (chatStream.belongsTo(currentId.value) ? chatStream.turn : null))

/** 右侧列表要窄，日期用 M/D HH:mm；跨年时补上年份 */
function formatSessionTime(value) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  const pad = (n) => String(n).padStart(2, '0')
  const clock = `${pad(date.getHours())}:${pad(date.getMinutes())}`
  const sameYear = date.getFullYear() === new Date().getFullYear()
  return sameYear
    ? `${date.getMonth() + 1}/${date.getDate()} ${clock}`
    : `${date.getFullYear()}/${date.getMonth() + 1}/${date.getDate()} ${clock}`
}

async function loadSessions() {
  const page = await chatApi.listSessions({ page: 1, page_size: 100 })
  sessions.value = page.items
  if (currentId.value === null && page.items.length) {
    await selectSession(page.items[0].id)
  }
}

async function selectSession(id) {
  currentId.value = id
  await loadMessages(id)
  // 生成期间切走过又切回来：这一轮可能已经结束了，库里现在有它的两行
  await finishTurn()
}

async function loadMessages(id) {
  loadingMessages.value = true
  try {
    const first = await chatApi.listMessages(id, { page: 1, page_size: PAGE_SIZE })
    if (first.total > PAGE_SIZE) {
      const lastPage = Math.ceil(first.total / PAGE_SIZE)
      const tail = await chatApi.listMessages(id, { page: lastPage, page_size: PAGE_SIZE })
      messages.value = tail.items
      pageNo.value = lastPage
    } else {
      messages.value = first.items
      pageNo.value = 1
    }
    await scrollToBottom()
  } finally {
    loadingMessages.value = false
  }
}

/** 往前翻一页：正序列表里"更早"意味着页码更小，所以直接前插 */
async function loadEarlier() {
  const prev = await chatApi.listMessages(currentId.value, {
    page: pageNo.value - 1,
    page_size: PAGE_SIZE,
  })
  messages.value = [...prev.items, ...messages.value]
  pageNo.value -= 1
}

async function scrollToBottom() {
  await nextTick()
  const box = scrollRef.value
  if (box) box.scrollTop = box.scrollHeight
}

async function createSession() {
  const session = await chatApi.createSession({})
  sessions.value = [session, ...sessions.value]
  await selectSession(session.id)
  return session
}

async function ensureSession() {
  if (currentId.value !== null) return currentId.value
  const created = await createSession()
  return created.id
}

async function onSend() {
  const question = draft.value.trim()
  if (!question) return
  if (chatStream.isGenerating) {
    ElMessage.warning('上一条回答还在生成，等它结束再问')
    return
  }
  const sessionId = await ensureSession()
  draft.value = ''
  // 故意不 await：生成要几秒到几十秒，这期间用户可能切到别的菜单，那个组件都已卸载，
  // 把收尾绑在这次调用的 then 里就会丢。收尾统一走 finishTurn ——
  // 还在本页由下面的 status 监听立刻触发，回来的时候由 selectSession 补上。
  void chatStream.start({ sessionId, question })
  await scrollToBottom()
}

/** 收掉已经结束的那一轮：定稿从库里重取，不让界面留一份和库里不一致的副本 */
async function finishTurn() {
  const turn = chatStream.turn
  if (!turn || turn.status === 'generating' || turn.sessionId !== currentId.value) return
  chatStream.consume(turn.sessionId)
  if (turn.status === 'done') {
    await loadMessages(turn.sessionId)
    await refreshSessionCard(turn.sessionId)
    if (turn.out.history_dropped > 0) {
      ElMessage.info(`上下文超出记忆窗口，本轮未送入最早 ${turn.out.history_dropped} 条消息`)
    }
    return
  }
  if (turn.status === 'failed') {
    // 整轮没落库（后端保证），问题还回去让用户改一改重问；
    // 但生成期间输入框是空的着的——现在切页不再打断生成，人可能已经在打下一句了，
    // 拿旧问题把人家的草稿盖掉比丢答案更让人恼火
    ElMessage.error(turn.error)
    if (!draft.value.trim()) draft.value = turn.question
  } else {
    ElMessage.info('已停止生成，这一轮没有保存')
  }
}

/** 提问会改标题与统计列，重取列表而不是本地猜 */
async function refreshSessionCard(id) {
  const page = await chatApi.listSessions({ page: 1, page_size: 100 })
  sessions.value = page.items
  currentId.value = id
}

async function onRename(session) {
  try {
    const { value } = await ElMessageBox.prompt('新的会话标题', '重命名', {
      inputValue: session.title,
      inputValidator: (text) => (text && text.trim() ? true : '标题不能为空'),
    })
    const updated = await chatApi.rename(session.id, value.trim())
    sessions.value = sessions.value.map((item) => (item.id === session.id ? updated : item))
  } catch {
    /* 用户取消 */
  }
}

async function onRemove(session) {
  try {
    await ElMessageBox.confirm(
      `删除「${session.title}」及其 ${session.message_count} 条消息？`,
      '删除会话',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await chatApi.remove(session.id)
  ElMessage.success('会话已删除')
  chatStream.dropFor(session.id)
  if (currentId.value === session.id) {
    currentId.value = null
    messages.value = []
  }
  await loadSessions()
}

function onEnter(event) {
  // Shift+Enter 换行，单独 Enter 发送：与常见聊天工具一致
  if (event.shiftKey) return
  event.preventDefault()
  void onSend()
}

onMounted(async () => {
  await loadSessions()
  if (!canReadKbLedger.value) return
  try {
    const stats = await kbApi.stats()
    documentCount.value = stats.document_ready
  } catch {
    // 状态面板拿不到就少一句"已连接 N 份资料"，问答本身不受影响，
    // 更不能因为一个装饰性数字把整个对话页挂在错误提示上
    documentCount.value = null
  }
})

// 生成结束（或失败/被停止）就收场。这里不监听组件卸载——离开页面时连接要留着继续跑，
// 那正是把这一轮搬进 store 的目的。
watch(() => chatStream.turn?.status, () => void finishTurn())
// 每来一段正文滚到底：用户手动往上翻历史时也会被带着走，但答案在底下，
// 不滚的话看上去像卡住了
watch(() => (pending.value ? chatStream.turn.text.length : 0), () => void scrollToBottom())
</script>

<template>
  <div class="acc-page qa">
    <PageCard
      class="qa__main"
      :title="current?.title ?? '智能问答'"
      subtitle="答案按知识库资料生成，[编号] 对应下方参考资料"
    >
      <template #extra>
        <el-button type="primary" plain size="small" @click="createSession">新对话</el-button>
      </template>

      <!-- 消息流用原生滚动容器而不是 el-scrollbar：自动滚到底要直接写 scrollTop，
           组件把可滚动的那层包在里面，跨版本取法不稳定 -->
      <div ref="scrollRef" class="qa__stream" v-loading="loadingMessages">
        <div class="qa__column">
          <div class="qa__earlier">
            <el-button v-if="hasEarlier" text size="small" @click="loadEarlier">
              加载更早的消息
            </el-button>
          </div>

          <div v-for="(item, index) in messages" :key="item.id ?? `pending-${index}`" class="qa__turn">
            <div v-if="item.role === 'user'" class="qa__user">
              <p class="qa__user-text">{{ item.content }}</p>
              <span class="qa__avatar qa__avatar--me">我</span>
            </div>

            <div v-else class="qa__answer">
              <span class="qa__avatar">智</span>
              <div class="qa__answer-body">
                <div class="qa__answer-head">
                  <span class="qa__who">智算云助手</span>
                  <span v-if="item.elapsed_ms" class="qa__elapsed">{{ item.elapsed_ms }} ms</span>
                </div>

                <MarkdownLite class="qa__markdown" :text="item.content" />

                <div v-if="item.citations?.length" class="qa__refs">
                  <span class="qa__refs-label">参考资料 {{ item.citations.length }}</span>
                  <div class="qa__refs-list">
                    <div
                      v-for="cite in item.citations"
                      :key="cite.ref_no"
                      class="qa__ref-chip"
                      :title="`chunk_id：${cite.chunk_id}`"
                    >
                      <span class="qa__ref-title">
                        [{{ cite.ref_no }}] {{ cite.document_name || `文档 ${cite.document_id}` }}
                      </span>
                      <span class="qa__ref-sub">
                        <template v-if="cite.chunk_index !== null && cite.chunk_index !== undefined">
                          片段 #{{ cite.chunk_index }}
                        </template>
                        <template v-if="cite.section_title"> · {{ cite.section_title }}</template>
                        <template v-if="cite.page_no"> · 第 {{ cite.page_no }} 页</template>
                        <template v-if="cite.similarity !== null && cite.similarity !== undefined">
                          · {{ (cite.similarity * 100).toFixed(1) }}%
                        </template>
                      </span>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <!-- 生成中的那一轮读的是 store，不是 messages：这一轮还没落库，
               切走再回来时历史会重取，它不能冒充成历史里的一行 -->
          <template v-if="pending">
            <div class="qa__turn">
              <div class="qa__user">
                <p class="qa__user-text">{{ pending.question }}</p>
                <span class="qa__avatar qa__avatar--me">我</span>
              </div>
            </div>
            <div class="qa__turn">
              <div class="qa__answer">
                <span class="qa__avatar">智</span>
                <div class="qa__answer-body">
                  <div class="qa__answer-head">
                    <span class="qa__who">智算云助手</span>
                  </div>
                  <!-- 第一个字之前只能给一句话；正文一开始流进就当场渲染，
                       出处闸门要等全文到手才能核对，所以这一段个别字句会在收尾时被替换 -->
                  <MarkdownLite v-if="pending.text" class="qa__markdown" :text="pending.text" />
                  <p v-else class="qa__pending">正在检索知识库并生成答案…</p>
                </div>
              </div>
            </div>
          </template>

          <el-empty
            v-if="!messages.length && !pending"
            description="问点什么，答案会带上知识库里的出处"
            :image-size="80"
          />
        </div>
      </div>

      <div class="qa__composer">
        <div class="qa__column qa__composer-inner">
          <el-input
            v-model="draft"
            type="textarea"
            :rows="2"
            resize="none"
            maxlength="2000"
            placeholder="向你的知识库提问…"
            @keydown.enter="onEnter"
          />
          <div class="qa__composer-bar">
            <span class="qa__hint">
              回车发送 · Shift + Enter 换行
              <template v-if="documentCount !== null"> · 已连接 {{ documentCount }} 份资料</template>
            </span>
            <span class="qa__actions">
              <el-button v-if="chatStream.isGenerating" size="small" @click="chatStream.stop()">
                停止生成
              </el-button>
              <el-button
                type="primary"
                size="small"
                :disabled="!draft.trim() || chatStream.isGenerating"
                :loading="chatStream.isGenerating"
                @click="onSend"
              >
                发送问题
              </el-button>
            </span>
          </div>
          <p class="qa__disclaimer">AI 生成的内容请结合原始资料核对。</p>
        </div>
      </div>
    </PageCard>

    <PageCard class="qa__side" title="会话历史" subtitle="随时回顾，接着上次继续聊">
      <template #extra>
        <el-button size="small" @click="createSession">新建对话</el-button>
      </template>

      <el-scrollbar class="qa__side-scroll">
        <div
          v-for="item in sessions"
          :key="item.id"
          class="qa__session"
          :data-active="item.id === currentId"
          @click="selectSession(item.id)"
        >
          <div class="qa__session-main">
            <span class="qa__session-title">{{ item.title }}</span>
            <span class="qa__session-meta">
              <span v-if="chatStream.isGenerating && chatStream.turn.sessionId === item.id">
                正在生成 ·
              </span>
              {{ item.turn_count }} 轮 ·
              {{ formatSessionTime(item.last_message_at ?? item.created_at) }}
            </span>
          </div>
          <el-dropdown
            trigger="click"
            @command="(cmd) => (cmd === 'rename' ? onRename(item) : onRemove(item))"
          >
            <span class="qa__session-more" @click.stop>···</span>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="rename">重命名</el-dropdown-item>
                <el-dropdown-item command="remove" divided>删除</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
        <el-empty v-if="!sessions.length" description="还没有会话，直接提问即可新建" :image-size="60" />
      </el-scrollbar>

      <div class="qa__side-foot">
        <div v-if="documentCount !== null" class="qa__overview">
          <div class="qa__overview-body">
            <span class="qa__overview-num">{{ documentCount }}</span>
            <span class="qa__overview-unit">份资料</span>
          </div>
          <p class="qa__overview-note">
            回答基于知识库里的平台资料
            <router-link to="/knowledge/documents">管理 →</router-link>
          </p>
        </div>
        <p class="qa__side-note">会话仅对当前账号可见</p>
      </div>
    </PageCard>
  </div>
</template>

<style scoped>
/**
 * 版式：左侧对话流 + 右侧会话历史，整页占满一屏（消息流自己滚，输入框钉在底部）。
 *
 * `flex-direction: row` 必须显式写：公共类 .acc-page 是 column，
 * 只写 display:flex 时方向会被公共类盖走，两张卡片竖着堆叠。
 */
.qa {
  display: flex;
  flex-direction: row;
  gap: var(--acc-gap-base);
  align-items: stretch;
  height: calc(100vh - var(--acc-header-height) - var(--acc-gap-base) * 2);
  min-height: 460px;
}

.qa :deep(.page-card__body) {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
}

.qa__main {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-width: 0;
}

.qa__side {
  display: flex;
  flex: 0 0 280px;
  flex-direction: column;
  min-width: 0;
}

.qa__side-scroll {
  flex: 1;
  min-height: 0;
}

.qa__session {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--acc-gap-sm) var(--acc-gap-xs);
  border-radius: var(--acc-radius-sm);
  cursor: pointer;
}

.qa__session:hover,
.qa__session[data-active='true'] {
  background-color: var(--acc-bg-layout);
}

.qa__session-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.qa__session-title {
  overflow: hidden;
  font-size: 14px;
  color: var(--acc-text-primary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.qa__session-meta {
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.qa__session-more {
  color: var(--acc-text-secondary);
}

.qa__side-foot {
  flex: 0 0 auto;
  padding-top: var(--acc-gap-sm);
  border-top: 1px solid var(--acc-border-color);
}

.qa__overview-body {
  display: flex;
  gap: var(--acc-gap-xs);
  align-items: baseline;
}

.qa__overview-num {
  font-size: 20px;
  font-weight: 600;
  color: var(--acc-text-primary);
}

.qa__overview-unit {
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.qa__overview-note,
.qa__side-note {
  margin: var(--acc-gap-xs) 0 0;
  font-size: 12px;
  line-height: 1.7;
  color: var(--acc-text-secondary);
}

.qa__overview-note a {
  margin-left: var(--acc-gap-xs);
  color: var(--acc-color-primary);
  text-decoration: none;
}

.qa__stream {
  flex: 1;
  padding: 0 var(--acc-gap-sm);
  overflow-y: auto;
}

/** 正文列宽上限 + 居中：宽屏上长行不会横贯全屏 */
.qa__column {
  width: 100%;
  max-width: 860px;
  margin: 0 auto;
}

.qa__earlier {
  display: flex;
  justify-content: center;
  min-height: 8px;
}

.qa__turn {
  margin-bottom: var(--acc-gap-lg);
}

.qa__avatar {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  font-size: 12px;
  color: #fff;
  background-color: var(--acc-color-primary);
  border-radius: 50%;
}

.qa__avatar--me {
  background-color: var(--acc-text-secondary);
}

.qa__user {
  display: flex;
  gap: var(--acc-gap-sm);
  align-items: flex-start;
  justify-content: flex-end;
}

.qa__user-text {
  max-width: 72%;
  padding: var(--acc-gap-sm) var(--acc-gap-base);
  margin: 0;
  font-size: 14px;
  line-height: 1.75;
  color: #fff;
  word-break: break-word;
  white-space: pre-wrap;
  background-color: var(--acc-color-primary);
  border-radius: var(--acc-radius-base);
}

.qa__answer {
  display: flex;
  gap: var(--acc-gap-sm);
  align-items: flex-start;
}

.qa__answer-body {
  min-width: 0;
  flex: 1;
}

.qa__answer-head {
  display: flex;
  gap: var(--acc-gap-sm);
  align-items: baseline;
  justify-content: space-between;
  margin-bottom: var(--acc-gap-xs);
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.qa__who {
  font-weight: 600;
}

.qa__pending {
  margin: 0;
  font-size: 14px;
  color: var(--acc-text-secondary);
}

.qa__refs {
  padding-top: var(--acc-gap-sm);
  margin-top: var(--acc-gap-sm);
  border-top: 1px dashed var(--acc-border-color);
}

.qa__refs-label {
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.qa__refs-list {
  display: flex;
  flex-wrap: wrap;
  gap: var(--acc-gap-xs);
  margin-top: var(--acc-gap-xs);
}

.qa__ref-chip {
  display: flex;
  flex-direction: column;
  padding: var(--acc-gap-xs) var(--acc-gap-sm);
  background-color: var(--acc-bg-layout);
  border: 1px solid var(--acc-border-color);
  border-radius: var(--acc-radius-sm);
}

.qa__ref-title {
  font-size: 12px;
  color: var(--acc-color-primary);
}

.qa__ref-sub {
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.qa__composer {
  flex: 0 0 auto;
  padding-top: var(--acc-gap-base);
  border-top: 1px solid var(--acc-border-color);
}

.qa__composer-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: var(--acc-gap-sm);
}

.qa__hint {
  font-size: 12px;
  color: var(--acc-text-secondary);
}

.qa__actions {
  display: inline-flex;
  gap: var(--acc-gap-xs);
  align-items: center;
}

.qa__disclaimer {
  margin: var(--acc-gap-xs) 0 0;
  font-size: 12px;
  color: var(--acc-text-secondary);
}

/* 窄窗口下先让会话历史让出宽度；再窄就上下堆叠，
   否则 280px 的面板会把正文挤成看不见的一条。 */
@media (max-width: 1280px) {
  .qa__side {
    flex: 0 0 220px;
  }
}

@media (max-width: 900px) {
  .qa {
    flex-direction: column;
    height: auto;
  }

  .qa__side {
    flex: 0 0 auto;
  }

  .qa__side-scroll {
    max-height: 180px;
  }

  .qa__main {
    min-height: 70vh;
  }
}
</style>
