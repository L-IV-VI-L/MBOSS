<script setup lang="ts">
/** 灯色与文字同时表达含义，未登记及受限值沿用当前字段的显示口径。 */
import { display } from './businessResources'

defineProps<{value:unknown}>()
const tones:Record<string,string> = {GREEN:'success',YELLOW:'warning',RED:'error'}
</script>
<template>
  <a-tag v-if="typeof value==='string' && tones[value]" :color="tones[value]">{{display('health_code',value)}}</a-tag>
  <span v-else>{{display('health_code',value)}}</span>
</template>
