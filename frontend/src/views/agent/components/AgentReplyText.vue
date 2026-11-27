<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ content: string }>()
const lines = computed(() => {
  // Some providers return serialized tool calls as text, including in old conversations.
  const marker = '<｜DSML｜'
  const index = props.content.indexOf(marker)
  let visible = index < 0 ? props.content : props.content.slice(0, index)
  const tail = visible.lastIndexOf('<')
  if (tail >= 0 && marker.startsWith(visible.slice(tail))) visible = visible.slice(0, tail)
  if (index >= 0 && !visible.trim()) visible = '本次未生成业务答复，请重新发起请求。'
  return visible.split(/\r?\n/).map(line => {
  const heading = line.match(/^#{1,6}\s+(.+)$/)
  const bullet = line.match(/^\s*[-*]\s+(.+)$/)
  const text = heading?.[1] ?? bullet?.[1] ?? line
  return {
    heading: Boolean(heading), bullet: Boolean(bullet),
    parts: text.split(/(\*\*[^*]+\*\*|`[^`]+`)/).filter(Boolean),
  }
  })
})
</script>

<template>
  <div v-for="(line, index) in lines" :key="index"
    :class="{ heading: line.heading, bullet: line.bullet, blank: !line.parts.length }">
    <template v-for="(part, partIndex) in line.parts" :key="partIndex">
      <strong v-if="part.startsWith('**') && part.endsWith('**')">{{ part.slice(2, -2) }}</strong>
      <code v-else-if="part.startsWith('`') && part.endsWith('`')">{{ part.slice(1, -1) }}</code>
      <template v-else>{{ part }}</template>
    </template>
  </div>
</template>

<style scoped>
.heading { font-weight: 700; }
.bullet { padding-left: 1em; }
.bullet::before { content: '• '; }
.blank { height: 0.65em; }
code { padding: 0 0.2em; background: #e8eff8; border-radius: 3px; }
</style>
