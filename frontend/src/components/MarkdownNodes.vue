<script setup>
import { parseInline } from '@/utils/markdown'

/**
 * 行内片段渲染：给一段文本或已解析的节点数组，铺成 strong/code/纯文本。
 *
 * 只用插值输出，绝不 v-html：答案正文里可能回显文档原文中的尖括号，
 * 那些必须是文字而不是标签。
 */
defineProps({
  nodes: { type: Array, default: null },
  text: { type: String, default: '' },
})
</script>

<template>
  <template v-for="(node, index) in nodes ?? parseInline(text)" :key="index">
    <strong v-if="node.strong"><MarkdownNodes :nodes="node.children" /></strong>
    <code v-else-if="node.code" class="mdn__code">{{ node.text }}</code>
    <span v-else-if="node.ref" class="mdn__ref">{{ node.text }}</span>
    <template v-else>{{ node.text }}</template>
  </template>
</template>

<style scoped>
.mdn__code {
  padding: 1px 5px;
  margin: 0 1px;
  font-family: monospace;
  font-size: 13px;
  background-color: var(--acc-bg-layout);
  border: 1px solid var(--acc-border-color);
  border-radius: var(--acc-radius-sm);
}

.mdn__ref {
  margin-left: 2px;
  font-size: 12px;
  font-weight: 600;
  color: var(--acc-color-primary);
}
</style>
