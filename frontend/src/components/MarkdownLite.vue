<script setup>
import { computed } from 'vue'

import MarkdownNodes from './MarkdownNodes.vue'
import { parseMarkdown } from '@/utils/markdown'

/**
 * 助手答案的正文渲染。提示词要求模型"简体中文，Markdown"，
 * 用纯文本铺出来就是满屏的 **加粗星号** 和竖线表格，可读性等于没有。
 *
 * 解析规则见 utils/markdown.js：只认答案里真会出现的语法，其余按段落原样显示。
 */
const props = defineProps({
  text: { type: String, default: '' },
})

const blocks = computed(() => parseMarkdown(props.text))
</script>

<template>
  <div class="md">
    <template v-for="(block, index) in blocks" :key="index">
      <component
        :is="`h${block.level}`"
        v-if="block.type === 'heading'"
        class="md__heading"
        :class="`md__heading-${block.level}`"
      >
        <MarkdownNodes :nodes="block.inline" />
      </component>

      <ul v-else-if="block.type === 'list' && !block.ordered" class="md__list">
        <li v-for="(item, i) in block.items" :key="i">
          <MarkdownNodes :nodes="item" />
        </li>
      </ul>

      <ol v-else-if="block.type === 'list'" class="md__list" :start="block.start ?? 1">
        <li v-for="(item, i) in block.items" :key="i">
          <MarkdownNodes :nodes="item" />
        </li>
      </ol>

      <pre v-else-if="block.type === 'code'" class="md__code-block"><code>{{ block.text }}</code></pre>

      <div v-else-if="block.type === 'table'" class="md__table-scroll">
        <table class="md__table">
          <thead>
            <tr>
              <th v-for="(cell, i) in block.head" :key="i">
                <MarkdownNodes :nodes="cell" />
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(row, r) in block.rows" :key="r">
              <td v-for="(cell, c) in row" :key="c">
                <MarkdownNodes :nodes="cell" />
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <blockquote v-else-if="block.type === 'quote'" class="md__quote">
        <span v-for="(line, i) in block.lines" :key="i" class="md__line">
          <MarkdownNodes :nodes="line" />
        </span>
      </blockquote>

      <hr v-else-if="block.type === 'rule'" class="md__rule" />

      <p v-else class="md__para">
        <span v-for="(line, i) in block.lines" :key="i" class="md__line">
          <MarkdownNodes :nodes="line" />
        </span>
      </p>
    </template>
  </div>
</template>

<style scoped>
.md {
  font-size: 14px;
  line-height: 1.8;
  color: var(--acc-text-primary);
  word-break: break-word;
}

.md__heading {
  margin: var(--acc-gap-base) 0 var(--acc-gap-sm);
  font-weight: 600;
  line-height: 1.5;
}

.md__heading:first-child {
  margin-top: 0;
}

.md__heading-1 {
  font-size: 17px;
}

.md__heading-2 {
  font-size: 16px;
}

.md__heading-3,
.md__heading-4 {
  font-size: 15px;
}

.md__para {
  margin: 0 0 var(--acc-gap-sm);
}

/** 模型常在一段里用单个换行分点；段落内部保住这些换行 */
.md__line {
  display: block;
}

.md__list {
  padding-left: var(--acc-gap-lg);
  margin: 0 0 var(--acc-gap-sm);
}

.md__list li {
  margin-bottom: 2px;
}

.md__code-block {
  padding: var(--acc-gap-sm) var(--acc-gap-base);
  margin: 0 0 var(--acc-gap-sm);
  overflow-x: auto;
  font-family: monospace;
  font-size: 13px;
  line-height: 1.6;
  background-color: var(--acc-bg-layout);
  border: 1px solid var(--acc-border-color);
  border-radius: var(--acc-radius-sm);
}

.md__table-scroll {
  margin-bottom: var(--acc-gap-sm);
  overflow-x: auto;
}

.md__table {
  width: 100%;
  font-size: 13px;
  border-collapse: collapse;
}

.md__table th,
.md__table td {
  padding: var(--acc-gap-xs) var(--acc-gap-sm);
  text-align: left;
  border: 1px solid var(--acc-border-color);
}

.md__table th {
  font-weight: 600;
  background-color: var(--acc-bg-layout);
  white-space: nowrap;
}

.md__quote {
  padding-left: var(--acc-gap-sm);
  margin: 0 0 var(--acc-gap-sm);
  color: var(--acc-text-regular);
  border-left: 2px solid var(--acc-color-primary-light);
}

.md__rule {
  margin: var(--acc-gap-base) 0;
  border: 0;
  border-top: 1px solid var(--acc-border-color);
}
</style>
