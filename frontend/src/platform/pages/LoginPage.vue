<script setup lang="ts">
/** 真实登录表单，凭证只在组件内驻留，提交后清空，不写浏览器存储。 */
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { ApiError, errorMessage } from '../api'
import { login, session } from '../session'
import UiIcon from '../../shared/UiIcon.vue'

const router = useRouter()
const username = ref('')
const password = ref('')
const busy = ref(false)
const error = ref('')
async function signIn() {
  if (busy.value) return
  busy.value = true; error.value = ''
  try { await login(username.value, password.value); await router.replace(session.user?.must_change_password ? '/password' : '/') }
  catch (reason) { error.value = reason instanceof ApiError && reason.status === 401 ? '登录名或密码不正确，请重试。' : errorMessage(reason) }
  finally { password.value = ''; busy.value = false }
}
</script>

<template>
  <div class="login-page">
    <section class="login-story">
      <div class="brand"><span class="brand-icon" aria-hidden="true">M</span><span translate="no">MBOSS<small>企业业务支撑平台</small></span></div>
      <div class="story-copy"><span class="story-caption">专注团队的每一天</span><h1>让管理更清晰。<br>让工作更从容。</h1><p>统一登录人力资源、项目管理、财务管理和平台设置。</p><div class="login-diagram" aria-hidden="true"><div class="diagram-heading"><span class="diagram-dot"></span>团队工作空间<span class="diagram-lines"></span></div><div class="diagram-content"><span class="diagram-core">M</span><div class="diagram-items"><span><UiIcon name="accounts" />统一账号<UiIcon name="check" /></span><span><UiIcon name="departments" />组织归属<UiIcon name="check" /></span><span><UiIcon name="roles" />访问权限<UiIcon name="check" /></span></div></div></div></div>
      <div class="story-footer">MBOSS <span>企业管理工作台 / 0.1.0</span></div>
    </section>
    <section class="login-form-region">
      <div class="login-card"><span class="login-symbol"><UiIcon name="lock" /></span><h2>登录工作台</h2><p class="muted">欢迎回来，使用你的账号继续。</p>
        <a-alert v-if="error" class="form-alert" :message="error" type="error" show-icon role="alert" />
        <a-form :model="{ username, password }" layout="vertical" @finish="signIn">
          <a-form-item label="登录名" html-for="username"><a-input id="username" v-model:value="username" name="username" aria-label="登录名" autocomplete="username" :spellcheck="false" :maxlength="64" size="large" placeholder="请输入员工手机号或原登录名" required /></a-form-item>
          <a-form-item label="密码" html-for="password"><a-input-password id="password" v-model:value="password" name="password" aria-label="密码" autocomplete="current-password" :maxlength="256" size="large" placeholder="请输入密码" required /></a-form-item>
          <a-button type="primary" html-type="submit" size="large" block :loading="busy">登录</a-button>
        </a-form>
        <p class="login-help">首次登录或密码重置后，需要先设置新密码。<br>无法登录时，请联系平台管理员。</p>
      </div><div class="login-footnote">MBOSS · 企业管理工作台</div>
    </section>
  </div>
</template>
