<script setup lang="ts">
/** 所有入口都以打开弹窗时的记录和版本提交，避免列表刷新后误删新版本。 */
import { ref } from 'vue'
import { message } from 'ant-design-vue'
import { request } from './api'
import { maintenanceError } from './commissionSchemes'

const props = defineProps<{
  family:'performance-schemes'|'custom-commission-rules'|'special-reward-templates'
  id:number; name:string; revision:number; projectId?:number; disabled?:boolean
}>()
const emit = defineEmits<{removed:[]}>()
const target = ref<typeof props>()
const busy = ref(false), error = ref('')
function confirm() {
  error.value = ''
  target.value = {...props}
}
async function remove() {
  const row = target.value
  if (!row || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await request('/api/hr/'+row.family+'/'+row.id+'/archive/','POST',{
      revision:row.revision, ...(row.projectId ? {project_id:row.projectId} : {}),
    })
    target.value = undefined
    message.success(row.projectId ? '已删除草稿' : '已删除方案')
    emit('removed')
  } catch (reason) {
    error.value = maintenanceError(reason)
  } finally { busy.value = false }
}
</script>

<template>
  <a-button type="link" danger :disabled="disabled || busy" @click="confirm">{{ projectId ? '删除草稿' : '删除方案' }}</a-button>
  <a-modal v-if="target" open :title="target.projectId ? '删除草稿' : '删除方案'" ok-text="确认删除" cancel-text="取消"
    :ok-button-props="{danger:true}" :confirm-loading="busy" :cancel-button-props="{disabled:busy}"
    :keyboard="!busy" :mask-closable="false" :closable="!busy" @cancel="target=undefined" @ok="remove">
    <p class="target">确认删除「{{target.name}}」吗？</p>
    <p>编号 {{ target.id }} · 第 {{ target.revision }} 版</p>
    <p v-if="target.family==='special-reward-templates'">此方案的所有版本将从列表移除。已确认的个人奖扣保持不变。</p>
    <p v-else-if="target.projectId">仅移除此份草稿，已发布的版本保持不变。</p>
    <p v-else>删除后无法再选择此方案，已复制出的项目草稿保持不变。</p>
    <a-alert v-if="error" type="error" role="alert" :message="error" />
  </a-modal>
</template>

<style scoped>
.target{overflow-wrap:anywhere;font-weight:var(--fw-medium)}
</style>
