<script setup lang="ts">
/** 统一线性图标；与文字共同使用时为装饰内容，不重复朗读。 */
defineProps<{ name: string }>()
const paths: Record<string, string> = {
  book: 'M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1Zm0 0v14',
  message: 'M6 19l-3 2V6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3ZM8 9h8M8 13h5',
  project: 'M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2M3 7h18v13H3ZM3 12q9 4 18 0M12 13v3',
  document: 'M6 3h8l5 5v13H5V3Zm8 0v6h5M9 13h6M9 17h4',
  home: 'M3 10 12 3l9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1Z',
  accounts: 'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M16 3a4 4 0 0 1 0 8M22 21v-2a4 4 0 0 0-3-3.87M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z',
  roles: 'M12 3 3 7v5c0 5 9 9 9 9s9-4 9-9V7ZM8 12l3 3 5-6',
  departments: 'M9 3h6v5H9ZM3 16h6v5H3ZM15 16h6v5h-6ZM12 8v4M6 16v-4h12v4',
  modules: 'M3 3h7v7H3ZM14 3h7v7h-7ZM3 14h7v7H3ZM14 14h7v7h-7Z',
  lock: 'M6 10V7a6 6 0 0 1 12 0v3M4 10h16v11H4ZM12 14v3',
  arrow: 'M5 12h14M13 6l6 6-6 6',
  check: 'm5 12 4 4L19 6',
  plus: 'M12 5v14M5 12h14',
  upload: 'M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5',
  download: 'M12 3v13m-5-5 5 5 5-5M4 15v5h16v-5',
  schemes: 'm3 7 9-4 9 4-9 4-9-4Zm0 5 9 4 9-4M3 17l9 4 9-4',
  chevron: 'm9 5 7 7-7 7',
  panelClose: 'M3 4h18v16H3zM9 4v16m8-11-3 3 3 3',
  panelOpen: 'M3 4h18v16H3zM9 4v16m5-11 3 3-3 3',
  close: 'm6 6 12 12M18 6 6 18',
  search: 'M20 20l-5-5M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Z',
  refresh: 'M20 10a8 8 0 1 0-1 6M20 4v6h-6',
  columns: 'M4 4h16v16H4zM9 4v16M15 4v16',
  menu: 'M3 6h18M3 12h18M3 18h18',
  signOut: 'M10 4H4v16h6m5-12 4 4-4 4m-7-4h11',
}
</script>

<template>
  <svg class="ui-icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path :d="paths[name] || paths.modules" /></svg>
</template>
