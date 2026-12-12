<script setup lang="ts">
/** 档案只亮一盏灯。屏幕阅读器仍能读出状态和操作，缺失或脱敏的字段不能当作未标记。 */
import { computed } from 'vue'
import { display, healthColors } from './businessResources'

const props = defineProps<{ value:unknown; actionable?:boolean }>()
const emit = defineEmits<{ open:[] }>()
const tone = computed(() => {
  if (props.value === null) return 'unmarked'
  return typeof props.value === 'string' && Object.hasOwn(healthColors, props.value) ? props.value : undefined
})
const label = computed(() => display('health_code', props.value))
</script>

<template>
  <button v-if="tone && actionable" type="button" class="light-button" aria-haspopup="dialog"
    aria-label="标记与复核" :aria-description="label" @click="emit('open')">
    <span class="health-light" :data-tone="tone" aria-hidden="true"></span>
  </button>
  <span v-else-if="tone" class="health-light" :data-tone="tone" role="img" :aria-label="label"></span>
  <span v-else-if="value==='***'" aria-label="健康灯受限" role="img">***</span>
</template>

<style scoped>
.health-light {
  display:inline-block;
  width:12px;
  height:12px;
  vertical-align:middle;
  border-radius:50%;
  color:var(--el-color-neutral);
  background:currentColor;
  box-shadow:0 0 0 3px color-mix(in srgb,currentColor 14%,transparent);
}
.health-light[data-tone="GREEN"] {color:var(--el-color-success)}
.health-light[data-tone="YELLOW"] {color:var(--el-color-warning);border:1px solid color-mix(in srgb,currentColor 70%,var(--el-color-warning-text))}
.health-light[data-tone="RED"] {color:var(--el-color-danger)}
.light-button {
  display:inline-grid;
  place-items:center;
  vertical-align:middle;
  width:36px;
  height:36px;
  padding:0;
  border:0;
  border-radius:50%;
  background:transparent;
  cursor:pointer;
}
.light-button:hover {background:var(--el-color-primary-light-9)}
.light-button:focus-visible {outline:2px solid var(--primary);outline-offset:-2px}
@media(max-width:760px){.light-button {width:44px;height:44px}}
</style>
