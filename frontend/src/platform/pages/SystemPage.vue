<script setup lang="ts">
import { computed } from 'vue'
import { systemLinks, systems } from '../resourceMenus'
import UiIcon from '../../shared/UiIcon.vue'
const props = defineProps<{ systemKey: string }>()
const area = computed(() => systems.find(s => s.key === props.systemKey)!)
const links = computed(() => systemLinks(props.systemKey))
</script>
<template>
  <div class="page-heading"><h1>{{ area.name }}</h1></div>
  <section class="quick-grid" :aria-label="area.name + '功能'">
    <router-link v-for="entry in links" :key="entry.path" :to="entry.path" class="quick-card"><span class="quick-icon" :class="entry.icon"><UiIcon :name="entry.icon" /></span><div><h3>{{ entry.name }}</h3></div><UiIcon name="arrow" /></router-link>
  </section>
</template>
