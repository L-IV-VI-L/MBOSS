<script setup lang="ts">
import { computed, ref } from 'vue'
import { ApiError, errorMessage, request } from './api'

const props = defineProps<{assignment:number; employee:string; number:string}>()
const emit = defineEmits<{close:[]; saved:[]}>()
const password = ref(''), reason = ref(''), error = ref(''), saving = ref(false), used = ref(false)
const ready = computed(()=>!!reason.value.trim() && !!password.value && !saving.value && !used.value)

async function save() {
  if (!ready.value) return
  saving.value=true
  error.value=''
  try {
    await request('/api/hr/employees/'+props.assignment+'/withdraw_hire/', 'POST',
      {password:password.value, change_reason:reason.value.trim()})
    emit('saved')
  } catch (cause) {
    if (cause instanceof ApiError && cause.status===409) {
      used.value=true
      error.value='这份档案已有后续业务或任用发生过变化，无法撤销。'
    } else if (cause instanceof ApiError && cause.status===400) {
      error.value='校验未通过，请核对管理员当前密码及撤销原因。'
    } else {
      error.value=errorMessage(cause)
    }
  } finally {
    password.value=''
    saving.value=false
  }
}
</script>
<template>
  <a-modal open title="撤销误建入职" :width="480" :mask-closable="false" :closable="!saving" :keyboard="!saving"
    ok-text="确认撤销" cancel-text="取消" :ok-button-props="{danger:true,disabled:!ready}" :confirm-loading="saving"
    :cancel-button-props="{disabled:saving}" @cancel="emit('close')" @ok="save">
    <p class="withdraw-identity"><strong>{{employee}}</strong> · {{number}}</p>
    <p>仅可撤销尚无后续业务的首次入职。撤销后，员工将移出花名册，原工号和操作记录永久保留。</p>
    <div class="withdraw-fields">
      <label for="withdraw-reason">撤销原因</label>
      <a-textarea id="withdraw-reason" v-model:value="reason" :rows="2" :maxlength="4000" :disabled="saving || used" />
      <label for="withdraw-password">管理员当前密码</label>
      <a-input id="withdraw-password" v-model:value="password" type="password" autocomplete="current-password" :maxlength="256"
        :disabled="saving || used" @press-enter="save" />
      <a-alert v-if="error" role="alert" show-icon type="error" :message="error" />
    </div>
  </a-modal>
</template>
<style scoped>
.withdraw-identity{overflow-wrap:anywhere}
.withdraw-fields{display:grid;gap:8px}
.withdraw-fields label:not(:first-child){margin-top:8px}
</style>
