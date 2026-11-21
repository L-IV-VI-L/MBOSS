<script setup lang="ts">
/** 同一行的补充命令收入更多菜单，破坏性命令仍须在确认表单提交。 */
import { Dropdown as ADropdown, Menu as AMenu, MenuItem as AMenuItem } from 'ant-design-vue'
import { computed } from 'vue'
import UiIcon from '../shared/UiIcon.vue'
type Button = {key:string;label:string;danger?:boolean}
const props=defineProps<{buttons:Button[]; compact:boolean}>()
const emit=defineEmits<{ select:[key:string] }>()
// 窄内容区将多个动作合在同一个入口；只有一项时仍可直接点击。
const inlineCount=computed(()=>props.compact && props.buttons.length>1 ? 0 : props.buttons.length>4 ? 2 : props.buttons.length)
</script>
<template>
  <div class="row-actions" :class="{'compact-actions':compact}">
    <a-button v-for="item in buttons.slice(0,inlineCount)" :key="item.key" type="link" size="small"
      :danger="item.danger" @click="emit('select',item.key)">{{ item.label }}</a-button>
    <a-dropdown v-if="buttons.length>inlineCount" :trigger="['click']" placement="bottomRight">
      <a-button type="link" size="small" aria-haspopup="menu">{{ compact ? '操作' : '更多操作' }} <UiIcon v-if="compact" name="chevron" class="menu-chevron" /></a-button>
      <template #overlay><a-menu @click="({key}: {key:string|number})=>emit('select',String(key))">
        <a-menu-item v-for="item in buttons.slice(inlineCount)" :key="item.key" :danger="item.danger">{{ item.label }}</a-menu-item>
      </a-menu></template>
    </a-dropdown>
  </div>
</template>
<style scoped>
.compact-actions .ant-btn { min-height:44px; min-width:44px; max-width:5.25rem; white-space:normal; height:auto; line-height:1.35 }
.menu-chevron { width:12px; height:12px; vertical-align:middle; transform:rotate(90deg) }
</style>
