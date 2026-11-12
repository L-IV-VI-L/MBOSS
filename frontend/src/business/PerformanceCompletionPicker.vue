<script lang="ts">
/** 一个档位规则只采用一个明确选择的品牌完成率系数。 */
export type CompletionCode = 'project_gsv_completion' | 'project_settlement_completion'
export const completionNames: Record<CompletionCode, string> = {
  project_gsv_completion: '品牌 GSV 完成率', project_settlement_completion: '品牌结款完成率',
}
export const completionInputs: Record<CompletionCode, string[]> = {
  project_gsv_completion: ['project_gsv', 'target_gsv'], project_settlement_completion: ['project_settlement', 'target_settlement'],
}
</script>

<script setup lang="ts">
defineProps<{ code?: CompletionCode; settlementAllowed: boolean }>()
const emit = defineEmits<{ change: [code: CompletionCode | undefined] }>()
</script>

<template>
  <fieldset class="completion-options">
    <legend>完成率系数</legend>
    <div class="business-actions">
      <a-checkbox :checked="code === 'project_gsv_completion'"
        @change="emit('change', $event.target.checked ? 'project_gsv_completion' : undefined)">乘以品牌 GSV 完成率</a-checkbox>
      <a-checkbox :checked="code === 'project_settlement_completion'" :disabled="!settlementAllowed && code !== 'project_settlement_completion'"
        @change="emit('change', $event.target.checked ? 'project_settlement_completion' : undefined)">乘以品牌结款完成率</a-checkbox>
    </div>
    <p v-if="code === 'project_settlement_completion'" class="muted">采用同一品牌完整业务月的确认结款和正数结款目标。</p>
    <p v-else-if="code === 'project_gsv_completion'" class="muted">采用已确认的同期间品牌 GSV 与目标。目标为零时结果待处理。</p>
    <p v-else class="muted">可选一项。品牌结款完成率用于单品牌整月方案。</p>
    <p v-if="!settlementAllowed" class="muted">选用个人 GSV 或实播区间 ROI 时，品牌结款完成率不可用。</p>
  </fieldset>
</template>

<style scoped>
.completion-options { min-width: 0; margin: 0 0 12px; padding: 0; border: 0; }
.completion-options legend { margin-bottom: 4px; font-weight: 600; }
.completion-options p { margin: 4px 0 0; }
</style>
