import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { agentApi } from '@/api'

/**
 * 当前 Agent 执行。
 *
 * 放在 Pinia 而不是 AgentView 局部状态，原因与聊天流一致：Agent 可能连续调用多个
 * MCP / RAG 工具，执行期间用户应当能切换菜单、查看处置单台账。组件卸载不能把连接
 * 和已收到的轨迹一起丢掉；回到页面后从 store 接回同一轮执行。
 */
export const useAgentStreamStore = defineStore('agentStream', () => {
  const run = ref(null)
  let controller = null

  const isRunning = computed(() => run.value?.status === 'running')

  const result = computed(() => {
    const current = run.value
    if (!current) return null
    if (current.out) return current.out
    return {
      id: current.runId,
      agent_key: current.agentKey,
      architecture: current.architecture,
      question: current.question,
      status: current.status,
      route_skill: null,
      plan: null,
      final_answer: null,
      citations: [],
      trace_id: current.traceId,
      tool_call_count: current.steps.filter((step) => step.kind === 'tool_call').length,
      replan_count: current.steps.filter((step) => step.kind === 'replan').length,
      stop_reason: current.stopReason,
      error_code: current.errorCode,
      error_message: current.error,
      started_at: current.startedAt,
      finished_at: null,
      created_at: current.startedAt,
      steps: current.steps,
    }
  })

  async function start({ agentKey, agentName, architecture, question }) {
    if (isRunning.value) return false
    run.value = {
      agentKey,
      agentName,
      architecture,
      question,
      runId: null,
      traceId: null,
      status: 'running',
      steps: [],
      out: null,
      error: null,
      errorCode: null,
      stopReason: null,
      startedAt: new Date().toISOString(),
    }
    const current = run.value
    controller = new AbortController()
    const signal = controller.signal
    try {
      const final = await agentApi.streamRun(
        agentKey,
        { question, top_k: 5 },
        {
          signal,
          onEvent: (name, data) => {
            if (name === 'started') {
              current.runId = data.run_id
              current.traceId = data.trace_id
              current.architecture = data.architecture
              current.status = data.status === 'running' ? 'running' : data.status
              return
            }
            if (name === 'step') {
              const exists = current.steps.some((step) => step.seq === data.seq)
              if (!exists) current.steps.push(data)
              return
            }
            if (name === 'final') {
              current.out = data
              current.runId = data.id
              current.traceId = data.trace_id
              current.status = data.status
              current.error = data.error_message
              current.errorCode = data.error_code
              current.stopReason = data.stop_reason
            }
          },
        },
      )
      if (signal.aborted) return true
      current.out = final
      current.runId = final.id
      current.traceId = final.trace_id
      current.status = final.status
      current.error = final.error_message
      current.errorCode = final.error_code
      current.stopReason = final.stop_reason
    } catch (error) {
      // 没有收到 done 的流不能把此前 final 快照继续显示成“成功”：连接中断、
      // 服务端错误和流尾部丢失都属于未完整交付，界面必须落到失败/停止状态。
      current.out = null
      if (signal.aborted) {
        current.status = 'stopped'
        current.stopReason = 'user_cancelled'
        current.error = '本次执行已停止，未把未完成结果当作成功'
      } else {
        current.status = 'failed'
        current.error = error?.message || 'Agent 执行失败，请稍后重试'
      }
    } finally {
      if (controller?.signal === signal) controller = null
    }
    return true
  }

  function stop() {
    if (!isRunning.value || !controller) return
    currentStop('user_cancelled', '用户已停止本次 Agent 执行')
  }

  function currentStop(reason, message) {
    if (!run.value) return
    run.value.stopReason = reason
    run.value.error = message
    controller?.abort()
    controller = null
    run.value.status = 'stopped'
  }

  function clear() {
    if (isRunning.value) return false
    run.value = null
    return true
  }

  return {
    run,
    result,
    isRunning,
    start,
    stop,
    clear,
  }
})
