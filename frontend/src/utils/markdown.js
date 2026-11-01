/**
 * 答案正文的轻量 Markdown 解析。
 *
 * 只认提示词真正会让模型用到的语法：# 标题、- 与 1. 列表、**加粗**、`行内代码`、
 * ``` 围栏代码块、> 引用、| 竖线表格、--- 分隔线。输出结构化块，由组件铺成元素，
 * 全程不产出 HTML 字符串——大模型会把知识库原文回显进答案，那里出现的尖括号
 * 必须是文字，不能是标签。
 *
 * 认不出的行按普通段落原样显示：宁可少一层排版，也不能把内容吃掉。
 */

const HEADING = /^(#{1,4})\s+(.+)$/
const UL_ITEM = /^\s*[-*+]\s+(.*)$/
const OL_ITEM = /^\s*(\d+)[.)]\s+(.*)$/
const FENCE = /^\s*(?:```|~~~)\s*(\S*)\s*$/
const QUOTE = /^\s*>\s?(.*)$/
const RULE = /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/
const TABLE_ROW = /^\s*\|.*\|\s*$/
const TABLE_SEPARATOR = /^[\s|:-]+$/

/** 行内三件套：加粗、行内代码、[编号] 出处角标 */
const INLINE = /\*\*([^*]+)\*\*|`([^`]+)`|\[(\d{1,2})\]/g

export function parseInline(text) {
  const nodes = []
  let cursor = 0
  for (const match of String(text).matchAll(INLINE)) {
    if (match.index > cursor) nodes.push({ text: text.slice(cursor, match.index) })
    const [, strong, code, ref] = match
    // 加粗里还会再扫一遍：模型常写 **告警等级（`level`）**，
    // 不再递归的话反引号会原样露在加粗文字里
    if (strong !== undefined) nodes.push({ strong: true, children: parseInline(strong) })
    else if (code !== undefined) nodes.push({ text: code, code: true })
    else nodes.push({ text: `[${ref}]`, ref: true })
    cursor = match.index + match[0].length
  }
  if (cursor < text.length) nodes.push({ text: text.slice(cursor) })
  return nodes.length ? nodes : [{ text: '' }]
}

function isSeparatorRow(line) {
  // 必须同时有竖线和短横：只判短横会把 --- 分隔线当成表头下的分割行
  return TABLE_SEPARATOR.test(line) && line.includes('|') && line.includes('-')
}

function splitRow(line) {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((cell) => parseInline(cell.trim()))
}

export function parseMarkdown(raw) {
  const lines = String(raw ?? '').replace(/\r\n?/g, '\n').split('\n')
  const blocks = []
  let paragraph = []
  let index = 0

  const flush = () => {
    if (!paragraph.length) return
    blocks.push({ type: 'paragraph', lines: paragraph.map(parseInline) })
    paragraph = []
  }

  while (index < lines.length) {
    const line = lines[index]

    if (FENCE.test(line)) {
      const lang = FENCE.exec(line)[1] || ''
      const body = []
      index += 1
      // 收尾围栏缺失时读到文末：答案被 max_tokens 截断是常态，
      // 此时把已生成的代码原样显示，比丢掉整段或让后半篇都变代码好。
      while (index < lines.length && !FENCE.test(lines[index])) {
        body.push(lines[index])
        index += 1
      }
      index += 1
      flush()
      blocks.push({ type: 'code', lang, text: body.join('\n') })
      continue
    }

    if (!line.trim()) {
      flush()
      index += 1
      continue
    }

    const heading = HEADING.exec(line)
    if (heading) {
      flush()
      blocks.push({ type: 'heading', level: heading[1].length, inline: parseInline(heading[2]) })
      index += 1
      continue
    }

    if (RULE.test(line)) {
      flush()
      blocks.push({ type: 'rule' })
      index += 1
      continue
    }

    if (TABLE_ROW.test(line) && isSeparatorRow(lines[index + 1] ?? '')) {
      const head = splitRow(line)
      index += 2
      const rows = []
      while (index < lines.length && TABLE_ROW.test(lines[index])) {
        rows.push(splitRow(lines[index]))
        index += 1
      }
      flush()
      blocks.push({ type: 'table', head, rows })
      continue
    }

    const quote = QUOTE.exec(line)
    if (quote) {
      const items = [quote[1].trim()]
      index += 1
      while (index < lines.length) {
        const next = QUOTE.exec(lines[index])
        if (!next || FENCE.test(lines[index])) break
        items.push(next[1].trim())
        index += 1
      }
      flush()
      blocks.push({ type: 'quote', lines: items.map(parseInline) })
      continue
    }

    const unordered = UL_ITEM.exec(line)
    const ordered = unordered ? null : OL_ITEM.exec(line)
    if (unordered || ordered) {
      // UL_ITEM 只有一个捕获组，OL_ITEM 的第一个是序号、第二个才是正文
      const contentOf = (match) => (ordered ? match[2] : match[1])
      const items = [contentOf(unordered ?? ordered)]
      const start = ordered ? Number(ordered[1]) : undefined
      index += 1
      // 只收同一种列表：紧接着换项目符号说明是两段内容，合并会把语义压平
      while (index < lines.length) {
        const nextUnordered = UL_ITEM.exec(lines[index])
        const nextOrdered = nextUnordered ? null : OL_ITEM.exec(lines[index])
        if (ordered ? !nextOrdered : !nextUnordered) break
        items.push(contentOf(nextUnordered ?? nextOrdered))
        index += 1
      }
      flush()
      blocks.push({ type: 'list', ordered: Boolean(ordered), start, items: items.map(parseInline) })
      continue
    }

    paragraph.push(line.trim())
    index += 1
  }

  flush()
  return blocks
}
