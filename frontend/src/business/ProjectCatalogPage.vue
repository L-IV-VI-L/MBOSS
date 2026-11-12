<script setup lang="ts">
/** 管理项目建档需要的客户和独立直播间。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { errorMessage, request } from '../platform/api'
import './records.css'

interface Client { id: number; client_code: string; name: string; short_name: string | null; status_code: string }
interface Room {
  id: number; room_code: string; name: string; platform_code: string | null;
  external_room_key: string | null; is_active: boolean;
}
type Kind = 'clients' | 'rooms'
const sections = [{ key: 'clients', label: '客户' }, { key: 'rooms', label: '直播间' }] as const
const titles: Record<Kind, string> = { clients: '新增客户', rooms: '新增直播间' }
const paths: Record<Kind, string> = { clients: '/api/preview/catalog-clients/', rooms: '/api/preview/catalog-rooms/' }
const columns = {
  clients: [
    { key: 'code', title: '客户编号', dataIndex: 'client_code', width: 175 },
    { key: 'name', title: '客户名称', dataIndex: 'name' },
    { key: 'short', title: '客户简称', dataIndex: 'short_name', width: 180 },
    { key: 'status', title: '状态', width: 100 },
  ],
  rooms: [
    { key: 'code', title: '直播间编号', dataIndex: 'room_code', width: 115 },
    { key: 'name', title: '直播间名称', dataIndex: 'name' },
    { key: 'platform', title: '直播平台', dataIndex: 'platform_code', width: 145 },
    { key: 'external', title: '外部直播间标识', dataIndex: 'external_room_key', width: 190 },
    { key: 'status', title: '状态', width: 100 },
  ],
}

const activeTab = ref<Kind>('clients')
const clients = ref<Client[]>([])
const rooms = ref<Room[]>([])
const roomCodes = ref<string[]>([])
const busy = reactive({ clients: false, rooms: false })
const errors = reactive({ clients: '', rooms: '' })
const editor = ref<Kind>()
const saving = ref(false)
const formError = ref('')
const notice = ref('')
const draft = reactive({ name: '', shortName: '', roomCode: undefined as string | undefined, platform: '', external: '' })
const codeOptions = computed(() => roomCodes.value.map(code => ({ value: code, label: code + ' 号' })))
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
let requestKey = ''

async function load(kind: Kind) {
  if (busy[kind]) return
  busy[kind] = true
  errors[kind] = ''
  try {
    if (kind === 'clients') {
      clients.value = (await request<{ items: Client[] }>(paths.clients)).items
    } else {
      const data = await request<{ items: Room[]; available_codes: string[] }>(paths.rooms)
      rooms.value = data.items
      roomCodes.value = data.available_codes
    }
  } catch (failure) {
    errors[kind] = errorMessage(failure)
  } finally {
    busy[kind] = false
  }
}

function open(kind: Kind) {
  Object.assign(draft, { name: '', shortName: '', roomCode: undefined, platform: '', external: '' })
  formError.value = ''
  notice.value = ''
  if (kind === 'clients') requestKey = crypto.randomUUID()
  editor.value = kind
}

function status(row: Client | Room) {
  return 'is_active' in row ? row.is_active : row.status_code === 'ACTIVE'
}

async function save() {
  const kind = editor.value
  if (!kind || saving.value) return
  formError.value = ''
  const name = draft.name.trim()
  const platform = draft.platform.trim()
  const external = draft.external.trim()
  if (!name || (kind === 'rooms' && !draft.roomCode)) {
    formError.value = kind === 'clients' ? '请填写客户名称。' : '请选择编号并填写直播间名称。'
    return
  }
  saving.value = true
  try {
    if (kind === 'clients') {
      const saved = await request<Client>(paths.clients, 'POST', {
        name, request_key: requestKey, short_name: draft.shortName.trim() || undefined,
      })
      notice.value = '客户已登记 · ' + saved.client_code
    } else {
      const saved = await request<Room>(paths.rooms, 'POST', {
        name, room_code: draft.roomCode, platform_code: platform || undefined, external_room_key: external || undefined,
      })
      notice.value = '直播间已登记 · ' + saved.room_code + ' 号'
    }
    editor.value = undefined
    await load(kind)
  } catch (failure) {
    formError.value = errorMessage(failure)
  } finally {
    saving.value = false
  }
}

onMounted(() => { void load('clients'); void load('rooms') })
</script>

<template>
  <header class="page-heading"><h1>客户与直播间</h1></header>
  <a-alert v-if="notice" class="business-alert" type="success" role="status" show-icon :message="notice" />
  <section class="business-panel business-table" aria-label="客户和直播间目录">
    <a-tabs v-model:active-key="activeTab">
      <a-tab-pane v-for="section in sections" :key="section.key" :tab="section.label">
        <a-alert v-if="errors[section.key]" class="business-alert" type="error" role="alert" show-icon :message="errors[section.key]">
          <template #action><a-button size="small" @click="load(section.key)">重试</a-button></template>
        </a-alert>
        <div class="business-actions catalog-actions">
          <a-button type="primary" :disabled="busy[section.key] || (section.key === 'rooms' && !roomCodes.length)" @click="open(section.key)">
            {{ titles[section.key] }}
          </a-button>
          <a-button :loading="busy[section.key]" @click="load(section.key)">刷新</a-button>
          <span v-if="section.key === 'rooms' && !busy.rooms && !errors.rooms && !roomCodes.length" class="muted">1 至 20 号均已登记。</span>
        </div>
        <a-table row-key="id" :data-source="section.key === 'clients' ? clients : rooms" :columns="columns[section.key]" size="middle"
          :loading="busy[section.key]" :pagination="{ pageSize: 20, showSizeChanger: false }" :scroll="{ x: 720 }"
          :locale="{ emptyText: busy[section.key] ? '正在加载…' : '暂无' + section.label }">
          <template #bodyCell="{ column, record, text }">
            <a-tag v-if="column.key === 'status'" :color="status(record) ? 'success' : 'default'">{{ status(record) ? '启用' : '停用' }}</a-tag>
            <template v-else>{{ text ?? '—' }}</template>
          </template>
        </a-table>
      </a-tab-pane>
    </a-tabs>
  </section>
  <a-modal :open="!!editor" :title="editor && titles[editor]" ok-text="保存" :confirm-loading="saving"
    :mask-closable="false" :keyboard="!saving" wrap-class-name="business-dialog" @ok="save" @cancel="!saving && (editor = undefined)">
    <a-alert v-if="formError" class="business-alert" type="error" role="alert" show-icon :message="formError" />
    <a-form v-if="editor" layout="vertical" :colon="false" :disabled="saving" @finish="save">
      <template v-if="editor === 'clients'">
        <a-form-item label="客户名称" html-for="catalog-client-name" required>
          <a-input id="catalog-client-name" v-model:value="draft.name" :maxlength="128" />
        </a-form-item>
        <a-form-item label="客户简称" html-for="catalog-client-short">
          <a-input id="catalog-client-short" v-model:value="draft.shortName" :maxlength="64" />
        </a-form-item>
      </template>
      <template v-else>
        <a-form-item label="直播间编号" html-for="catalog-room-code" required>
          <a-select id="catalog-room-code" v-model:value="draft.roomCode" aria-label="直播间编号" :options="codeOptions" :get-popup-container="popup"
            placeholder="选择未使用的编号" />
        </a-form-item>
        <a-form-item label="直播间名称" html-for="catalog-room-name" required>
          <a-input id="catalog-room-name" v-model:value="draft.name" :maxlength="64" />
        </a-form-item>
        <a-form-item label="直播平台" html-for="catalog-room-platform">
          <a-input id="catalog-room-platform" v-model:value="draft.platform" :maxlength="32" />
        </a-form-item>
        <a-form-item label="外部直播间标识" html-for="catalog-room-external">
          <a-input id="catalog-room-external" v-model:value="draft.external" :maxlength="128" />
        </a-form-item>
      </template>
    </a-form>
  </a-modal>
</template>

<style scoped>
.catalog-actions { margin-bottom: 12px; }
</style>
