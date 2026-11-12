<script setup lang="ts">
/** 选择既有规则或明确登记新规则，随当前方案版本一起保存。 */
import { computed, ref, watch } from 'vue'
import { type RoleMergePolicy, roleMergeKey, roleMergeModes } from './role-merge'

const props = defineProps<{
  rooms: { id: number; label: string }[]
  roles: { code: string; label: string }[]
  policies: RoleMergePolicy[]
}>()
const emit = defineEmits<{ change: [policy: RoleMergePolicy | null | undefined] }>()
const source = ref<'INDIVIDUAL' | 'EXISTING' | 'NEW'>('INDIVIDUAL')
const reusedKey = ref<string>()
const code = ref('')
const revision = ref('1')
const roomId = ref<number>()
const mode = ref<RoleMergePolicy['mode']>()
const roleCodes = ref<string[]>([])

const rolesByCode = computed(() => new Map(props.roles.map(item => [item.code, item.label])))
const roomOptions = computed(() => props.rooms.map(item => ({ value: item.id, label: item.label })))
const roleOptions = computed(() => props.roles.map(item => ({ value: item.code, label: item.label })))
const policiesByKey = computed(() => new Map(props.policies.map(policy => [roleMergeKey(policy), policy])))
const reusableOptions = computed(() => [...policiesByKey.value].map(([value, policy]) => ({
  value, label: `${policy.policy_code} · V${policy.policy_revision} · ${props.rooms.find(room => room.id === policy.project_room_id)?.label ?? '品牌直播间 #' + policy.project_room_id}`,
})))
const chosen = computed(() => reusedKey.value ? policiesByKey.value.get(reusedKey.value) : undefined)
const value = computed<RoleMergePolicy | null | undefined>(() => {
  if (source.value === 'INDIVIDUAL') return null
  if (source.value === 'EXISTING') return chosen.value
  const number = Number(revision.value)
  if (!/^[A-Za-z][A-Za-z0-9_]{0,31}$/.test(code.value.trim()) || !/^[1-9]\d*$/.test(revision.value) || number > 2_147_483_647
    || !roomId.value || !mode.value || roleCodes.value.length < 2) return undefined
  return { policy_code: code.value.trim(), policy_revision: number, project_room_id: roomId.value,
    mode: mode.value, role_codes: [...roleCodes.value] }
})

watch(value, policy => emit('change', policy), { immediate: true })
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

function moveRole(index: number, delta: number) {
  const next = [...roleCodes.value]
  const current = next[index]
  const adjacent = next[index + delta]
  if (!current || !adjacent) return
  next[index] = adjacent
  next[index + delta] = current
  roleCodes.value = next
}
</script>

<template>
  <fieldset class="role-policy">
    <legend>角色汇总</legend>
    <a-form-item label="角色合并配置" html-for="role-policy-source">
      <a-select id="role-policy-source" v-model:value="source" aria-label="角色合并配置" :get-popup-container="popup"
        :options="[{ value: 'INDIVIDUAL', label: '按角色结果单独采用' }, { value: 'EXISTING', label: '沿用已登记规则' }, { value: 'NEW', label: '登记新规则' }]" />
    </a-form-item>
    <template v-if="source === 'EXISTING'">
      <a-form-item label="已登记角色规则" html-for="role-policy-existing" required>
        <a-select id="role-policy-existing" v-model:value="reusedKey" aria-label="已登记角色规则" :get-popup-container="popup"
          show-search option-filter-prop="label" :options="reusableOptions" not-found-content="暂无规则，可登记新规则" />
      </a-form-item>
      <p v-if="chosen" class="muted">{{ roleMergeModes[chosen.mode] }} · {{ chosen.role_codes.map(role => rolesByCode.get(role) ?? role).join(chosen.mode === 'MUTEX' ? ' → ' : '、') }}</p>
    </template>
    <template v-else-if="source === 'NEW'">
      <div class="business-grid">
        <a-form-item label="角色规则编号" html-for="role-policy-code" extra="英文字母开头，可用字母、数字和下划线。" required>
          <a-input id="role-policy-code" v-model:value="code" :maxlength="32" />
        </a-form-item>
        <a-form-item label="角色规则版本" html-for="role-policy-revision" required>
          <a-input id="role-policy-revision" v-model:value="revision" inputmode="numeric" :maxlength="10" />
        </a-form-item>
        <a-form-item label="角色合并直播间" html-for="role-policy-room" required>
          <a-select id="role-policy-room" v-model:value="roomId" aria-label="角色合并直播间" :get-popup-container="popup"
            show-search option-filter-prop="label" :options="roomOptions" not-found-content="请先在品牌项目登记直播间" />
        </a-form-item>
        <a-form-item label="角色合并方式" html-for="role-policy-mode" required>
          <a-select id="role-policy-mode" v-model:value="mode" aria-label="角色合并方式" :get-popup-container="popup"
            :options="Object.entries(roleMergeModes).map(([value, label]) => ({ value, label }))" />
        </a-form-item>
      </div>
      <a-form-item label="合并业务角色" html-for="role-policy-roles" extra="组内各角色使用同一规则版本。" required>
        <a-select id="role-policy-roles" v-model:value="roleCodes" aria-label="合并业务角色" :get-popup-container="popup"
          mode="multiple" show-arrow option-filter-prop="label" :options="roleOptions" placeholder="至少选择两个角色" />
      </a-form-item>
      <section v-if="mode === 'MUTEX' && roleCodes.length" aria-label="角色优先顺序">
        <p class="muted">从上到下确定优先顺序。</p>
        <ol class="business-list">
          <li v-for="(role, index) in roleCodes" :key="role" class="business-actions role-priority">
            <span>{{ rolesByCode.get(role) ?? role }}</span>
            <a-button size="small" :disabled="index === 0" :aria-label="`上移${rolesByCode.get(role) ?? role}`" @click="moveRole(index, -1)">上移</a-button>
            <a-button size="small" :disabled="index === roleCodes.length - 1" :aria-label="`下移${rolesByCode.get(role) ?? role}`" @click="moveRole(index, 1)">下移</a-button>
          </li>
        </ol>
      </section>
    </template>
  </fieldset>
</template>

<style scoped>
.role-policy { min-width: 0; border: 1px solid var(--line); border-radius: 8px; padding: 8px 12px 0; margin-top: 12px; }
.role-policy legend { float: none; width: auto; padding: 0 5px; font-size: 14px; font-weight: 600; }
.role-priority span { margin-inline-end: auto; }
</style>
