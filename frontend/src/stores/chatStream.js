import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { chatApi } from '@/api'

/**
 * 正在生成的那一轮问答。
 *
 * 放在 store 而不是组件里，是为了"切走不丢"：对话页一卸载就会销毁组件的全部局部状态，
 * 而一轮答案要几秒到几十秒才生成完，用户在等的路上顺手点了别的菜单，
 * 按原来的写法连接一断、后端在下一个分片处收到取消，整轮既没生成完也没落库，
 * 等于白白问了一次（还白烧了一次大模型的钱）。
 *
 * 只存一轮。界面上只有一个输入框，同时问两轮没有入口，硬做并发队列属于自己给自己加需求。
 */
export const useChatStreamStore = defineStore('chatStream', () => {
  /**
   * 当前这一轮：`{ sessionId, question, text, status, out, error }`，空闲时为 null。
   *
   * status 四个值：
   * - generating：正文还在逐段到达，`text` 是已收到的部分；
   * - done：`out` 是 done 事件带回来的整轮结果（提问行 + 回答行都已落库），等页面来消费；
   * - failed：这一轮没落库，`error` 是给用户看的一句原因；
   * - stopped：用户按了停止，同样没落库。
   */
  const turn = ref(null)
  let controller = null

  const isGenerating = computed(() => turn.value?.status === 'generating')

  /** 这个会话正被这一轮占着：页面据此决定气泡挂在哪、发送按钮开不开 */
  function belongsTo(sessionId) {
    return turn.value?.sessionId === sessionId
  }

  /**
   * 发起一轮提问。返回 false 表示上一轮还在生成，被拒了。
   *
   * 页面卸载不影响这里：闭包攥着这一轮的对象，delta 到了照样往 `text` 上追加，
   * 谁在看谁负责把 finished 的状态取走（见 consume）。
   */
  async function start({ sessionId, question }) {
    if (isGenerating.value) return false
    turn.value = {
      sessionId,
      question,
      text: '',
      status: 'generating',
      out: null,
      error: null,
    }
    // 必须拿代理对象来写：`ref` 赋值时会把普通对象包成 reactive 代理，
    // 直接改上面那个字面量的话代理收不到任何通知——正文不涨、状态变了也没人知道，
    // 页面会永远停在"正在生成"，停止按钮也跟着失效（实测踩过）。
    const current = turn.value
    controller = new AbortController()
    const signal = controller.signal
    try {
      const out = await chatApi.askStream(sessionId, { question }, {
        signal,
        onEvent: (name, data) => {
          if (name === 'delta') current.text += data.text
        },
      })
      if (signal.aborted) return true
      current.out = out
      current.status = 'done'
    } catch (error) {
      // 停止是用户主动的，不算失败；其余文案由 streamPost 给出，这里只负责存下来
      if (signal.aborted) return true
      current.status = 'failed'
      current.error = error?.message || '回答失败，请稍后重试'
    } finally {
      if (controller?.signal === signal) controller = null
    }
    return true
  }

  /** 用户按"停止生成"：先就地标记状态，再断连接——连接一断 streamPost 会 reject，
   *  但那一轮已经归用户放弃了，不该再弹一次错误 */
  function stop() {
    if (!isGenerating.value || !controller) return
    controller.abort()
    controller = null
    turn.value.status = 'stopped'
  }

  /** 会话被删掉：这一轮没有归属了，连接留着只会继续生成一篇没人要的答案 */
  function dropFor(sessionId) {
    if (!belongsTo(sessionId)) return
    controller?.abort()
    controller = null
    turn.value = null
  }

  /** 页面把 finished 的一轮取走之后清场，让发送按钮和空态回到正常样子 */
  function consume(sessionId) {
    if (belongsTo(sessionId) && turn.value?.status !== 'generating') turn.value = null
  }

  return { turn, isGenerating, belongsTo, start, stop, dropFor, consume }
})
