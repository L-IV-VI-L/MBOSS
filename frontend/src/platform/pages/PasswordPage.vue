<script setup lang="ts">
/** 本人改密只提交当前和新凭证；后端负责密码规则、会话轮换及旧会话撤销。 */
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { errorMessage, request } from '../api'
import { refreshSession, session } from '../session'
const oldPassword = ref(''), password = ref(''), confirmation = ref(''), error = ref('')
const busy = ref(false)
// 按 Unicode 字符计数，与后端一致，避免把一个表情符号当作两个字符。
const minimum = 8
const canSave = computed(() => !!oldPassword.value && Array.from(password.value).length >= minimum && !!confirmation.value)
const router = useRouter()
async function save() {
  if (busy.value || !canSave.value) return
  if (password.value !== confirmation.value) { error.value = '两次输入的新密码不一致。'; return }
  if (password.value === oldPassword.value) { error.value = '新密码必须与当前密码不同。'; return }
  busy.value = true; error.value = ''
  try { await request('/api/core/auth/password/', 'POST', { old_password: oldPassword.value, password: password.value }); await refreshSession(); await router.replace('/') }
  catch (reason) { error.value = errorMessage(reason) }
  finally { oldPassword.value = ''; password.value = ''; confirmation.value = ''; busy.value = false }
}
</script>
<template>
  <div class="page-heading"><div><div class="eyebrow"><span class="desktop-only">账号安全</span><span class="security-en">ACCOUNT SECURITY</span></div><h1>设置你的新密码</h1><p>更新密码后，其他已登录会话将失效。</p></div></div>
  <section class="panel narrow-panel">
    <a-alert v-if="session.user?.must_change_password" type="warning" show-icon message="请先完成密码修改，再进入工作台。" class="form-alert" />
    <a-alert v-if="error" type="error" :message="error" show-icon class="form-alert" role="alert" />
    <a-form :model="{ oldPassword, password, confirmation }" layout="vertical" @finish="save">
      <a-form-item label="当前密码"><a-input-password v-model:value="oldPassword" aria-label="当前密码" autocomplete="current-password" required /></a-form-item>
      <a-form-item label="新密码" :help="`至少 ${minimum} 位，须与当前密码不同。`"><a-input-password v-model:value="password" aria-label="新密码" autocomplete="new-password" :maxlength="256" required /></a-form-item>
      <a-form-item label="确认新密码"><a-input-password v-model:value="confirmation" aria-label="确认新密码" autocomplete="new-password" :maxlength="256" required /></a-form-item>
      <a-button type="primary" html-type="submit" :loading="busy" :disabled="!canSave">保存新密码</a-button>
    </a-form>
  </section>
</template>
