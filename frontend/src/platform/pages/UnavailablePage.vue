<script setup lang="ts">
/** 服务异常独立页，不把网络故障误判为无权限。 */
import UiIcon from '../../shared/UiIcon.vue'
import { useRouter } from 'vue-router'
const router = useRouter()
</script>
<template><main class="unavailable panel"><div class="eyebrow"><UiIcon class="desktop-only" name="refresh" />MBOSS</div><h1>暂时无法连接工作台</h1><p>请确认服务已启动，稍后重试。你的操作不会自动重复提交。</p><a-button type="primary" @click="router.replace('/')">重新连接</a-button></main></template>
