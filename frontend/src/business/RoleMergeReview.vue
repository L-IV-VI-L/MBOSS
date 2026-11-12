<script setup lang="ts">
/** 展示拟采用或已冻结的角色组结果与各角色依据。 */
import { type RoleMergeRun, roleMergeLabels, roleMergeModes } from './role-merge'

withDefaults(defineProps<{ groups: RoleMergeRun[]; label?: string }>(), { label: '角色组采用明细' })
</script>

<template>
  <section v-if="groups.length" :aria-label="label">
    <ul class="business-list">
      <li v-for="group in groups" :key="group.group_key" class="role-group-summary">
        <div class="business-actions role-group-header">
          <strong>{{ group.policy_code }} · V{{ group.policy_revision }} · {{ roleMergeModes[group.mode] }}</strong>
          <strong>采用 ¥{{ group.adopted_amount }}</strong>
        </div>
        <p class="muted">{{ group.business_period_start }} 至 {{ group.business_period_end }}（不含）</p>
        <ul class="business-list">
          <li v-for="candidate in group.candidates" :key="candidate.id" class="business-actions role-group-candidate">
            <span>{{ roleMergeLabels[candidate.role_code] ?? candidate.role_code }} · {{ candidate.label }} · ¥{{ candidate.amount }}</span>
            <a-tag :color="candidate.selected ? 'success' : undefined">{{ candidate.selected ? '已采用' : '互斥排除' }}</a-tag>
          </li>
        </ul>
        <p v-if="group.basis" class="muted">{{ group.basis }}</p>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.role-group-summary { overflow-wrap: anywhere; }
.role-group-header, .role-group-candidate { justify-content: space-between; }
.role-group-header strong:last-child { font-variant-numeric: tabular-nums; }
.role-group-summary p { margin: 4px 0; }
</style>
