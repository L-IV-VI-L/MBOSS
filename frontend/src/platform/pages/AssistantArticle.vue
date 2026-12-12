<script setup lang="ts">
/** 只解析手册约定的序号和提示，所有内容由 Vue 按纯文本转义。 */
import { computed } from 'vue'

const props = defineProps<{ body: string; citedTitle?: string }>()
const parts = computed(() => {
  const blocks: Array<{ kind: 'steps' | 'list' | 'note' | 'meta' | 'text'; lines: string[] }> = []
  for (const line of props.body.split('\n').map(s => s.trim()).filter(Boolean)) {
    // 章节名在回答下面已作为来源提供，无需在同一条消息里复述。
    if (props.citedTitle && line === props.citedTitle) continue
    const kind = /^\d+\.\s+/.test(line) ? 'steps' : /^-\s/.test(line) ? 'list'
      : /^(适用岗位|页面)：/.test(line) ? 'meta' : /^[^：。]{2,18}：/.test(line) && blocks.length ? 'note' : 'text'
    const value = line.replace(/^(?:\d+\.|-)\s+/, '')
    const previous = blocks[blocks.length - 1]
    if ((kind === 'steps' || kind === 'list') && previous?.kind === kind) previous.lines.push(value)
    else blocks.push({ kind, lines: [value] })
  }
  return blocks
})
</script>

<template>
  <div class="assistant-article">
    <template v-for="(block, index) in parts" :key="index">
      <component :is="block.kind==='steps' ? 'ol' : 'ul'" v-if="block.kind==='steps' || block.kind==='list'">
        <li v-for="(line, i) in block.lines" :key="i">{{ line }}</li>
      </component>
      <p v-else :class="'article-'+block.kind">{{ block.lines[0] }}</p>
    </template>
  </div>
</template>

<style scoped>
.assistant-article { display:grid; gap:var(--space-3); line-height:var(--line-height-loose); overflow-wrap:anywhere; }
.assistant-article p { margin:0; }
.assistant-article :is(ol,ul) { display:grid; gap:var(--space-3); margin:0; padding-inline-start:var(--space-5); }
.assistant-article li { padding-inline-start:var(--space-1); }
.assistant-article li::marker { color:var(--el-color-primary-dark-2); font-weight:var(--fw-medium); }
.assistant-article .article-meta { color:var(--muted); font-size:var(--el-font-size-small); }
.assistant-article .article-note { padding:var(--space-3) var(--space-4); border-radius:var(--radius-md); background:var(--el-fill-color-light); }
</style>
