<script setup lang="ts">
/** 由登记表管理待提交的文件；打开已留存图片时再次使用当前权限取回。 */
import { onBeforeUnmount, ref, watch } from 'vue'
import { ApiError, errorMessage, selfGsvScreenshot } from '../api'
import GsvRecognition from './GsvRecognition.vue'
import type { ReadingTarget, RecognitionContext } from './selfGsv'
const props=defineProps<{label:string; path?:string|null; file:File|null; editable:boolean; disabled:boolean; recognition?:RecognitionContext; camera?:boolean}>()
const emit=defineEmits<{change:[file:File|null]; readable:[value:boolean]; checking:[value:boolean]; fill:[target:ReadingTarget,amount:string]; unavailable:[status:403|409]}>()
const input=ref<HTMLInputElement|null>(null), url=ref(''), error=ref(''), loading=ref(false), zoom=ref(false)
const cameraInput=ref<HTMLInputElement|null>(null)
const selectionError=ref(''), checking=ref(false)
let generation=0, selection=0
function clearPreview() {
  if(url.value) URL.revokeObjectURL(url.value)
  url.value=''
  zoom.value=false
}
/** 图片头和扩展名均可能正常而像素已损坏。浏览器完成实际解码后才能用于本次复核。 */
async function decodedUrl(blob:Blob) {
  const src=URL.createObjectURL(blob)
  try {
    const image=new Image()
    image.src=src
    await image.decode()
    if(!image.naturalWidth || !image.naturalHeight) throw new Error('empty image')
    return src
  } catch(reason) {URL.revokeObjectURL(src); throw reason}
}
async function load() {
  const token=++generation
  clearPreview()
  error.value=''; selectionError.value=''
  loading.value=false
  emit('readable',false)
  // 新选择已在 select 中解码；已有截图必须经当前会话取回并再次验证。
  if(props.file) {url.value=URL.createObjectURL(props.file); emit('readable',true); return}
  if(!props.path) return
  loading.value=true
  try {
    const blob=await selfGsvScreenshot(props.path)
    if(token!==generation) return
    const src=await decodedUrl(blob)
    if(token===generation) {url.value=src; emit('readable',true)}
    else URL.revokeObjectURL(src)
  } catch(reason) {
    if(token===generation) error.value=(reason instanceof ApiError?errorMessage(reason):'留存截图无法打开。')+'请重新读取。若仍无法查看，请由登记人更正截图。'
  }
  finally { if(token===generation) loading.value=false }
}
watch(()=>[props.file,props.path],load,{immediate:true})
onBeforeUnmount(()=>{generation++; selection++; clearPreview()})
async function select(event:Event) {
  const el=event.target as HTMLInputElement
  const candidate=el.files?.[0]
  el.value=''
  if(!candidate) return
  const token=++selection
  selectionError.value=''
  checking.value=false; emit('checking',false)
  if(!['image/jpeg','image/png'].includes(candidate.type) || candidate.size>4*1024*1024 || !candidate.size) {
    selectionError.value='请选择 4 MiB 以内的 PNG 或 JPG 图片。'
    return
  }
  checking.value=true; emit('checking',true)
  try {
    const src=await decodedUrl(candidate)
    URL.revokeObjectURL(src)
    if(token===selection) emit('change',candidate)
  } catch {
    if(token===selection) selectionError.value='所选图片无法打开，请重新选择可显示的 PNG 或 JPG。'
  } finally {if(token===selection) {checking.value=false; emit('checking',false)}}
}
</script>
<template>
  <div class="proof">
    <div class="proof-body">
      <button v-if="url" type="button" class="thumb" :aria-label="'放大'+label" @click="zoom=true">
        <img :src="url" :alt="label+'预览'" />
      </button>
      <div class="proof-text">
        <strong>{{label}}</strong>
        <small v-if="checking" role="status">正在检查图片…</small>
        <small v-else-if="file">{{file.name}}</small>
        <small v-else-if="loading" role="status">正在读取截图…</small>
        <small v-else-if="path">已留存</small>
        <small v-else>{{editable?'PNG 或 JPG，单张不超过 4 MiB':'未上传'}}</small>
      </div>
      <template v-if="editable&&camera">
        <input ref="cameraInput" type="file" accept="image/png,image/jpeg" capture="environment" aria-label="拍照" :disabled="disabled" hidden @change="select" />
        <a-button class="pick" size="small" :disabled="disabled" @click="cameraInput?.click()">拍照</a-button>
      </template>
      <input ref="input" type="file" accept="image/png,image/jpeg" :aria-label="camera?'相册选图':label" :disabled="disabled" hidden @change="select" />
      <a-button v-if="editable&&camera" class="pick" size="small" :disabled="disabled" @click="input?.click()">相册选图</a-button>
      <a-button v-else-if="editable" class="pick" size="small" :aria-label="(file||path?'更换':'选择')+label" :disabled="disabled" @click="input?.click()">
        {{file||path?'更换':'选择图片'}}
      </a-button>
    </div>
    <button v-if="editable&&file" type="button" class="link" :disabled="disabled||checking" @click="emit('change',null)">撤回本次选择</button>
    <GsvRecognition v-if="editable&&recognition&&url" :key="url" :source="recognition" :file="file" :disabled="disabled||checking"
      @fill="(target,amount)=>emit('fill',target,amount)" @unavailable="emit('unavailable',$event)" />
    <p v-if="selectionError" role="alert">{{selectionError}}</p>
    <p v-if="error" role="alert">{{error}} <button v-if="path&&!url&&!file" type="button" class="link" @click="load">重新读取</button></p>
    <a-modal v-model:open="zoom" :title="label" :footer="null" :width="780">
      <img v-if="url&&zoom" :src="url" :alt="label+'原图'" class="full" />
    </a-modal>
  </div>
</template>
<style scoped>
.proof{min-width:0;border:1px solid var(--line);border-radius:8px;padding:12px}
.proof-body{display:flex;align-items:center;gap:10px}.proof-text{display:grid;gap:3px;min-width:0;flex:1}
small{color:var(--muted);overflow-wrap:anywhere}.thumb{cursor:zoom-in;border:1px solid var(--line);border-radius:6px;background:var(--surface);padding:0;overflow:hidden;flex:none}
.thumb img{display:block;width:44px;height:44px;object-fit:cover}.full{display:block;max-width:100%;max-height:70vh;object-fit:contain;margin:auto}
.link{border:0;background:none;color:var(--primary,#165dff);padding:4px 0;cursor:pointer}
.proof p{margin:6px 0 0;color:#aa3526}
@media(max-width:640px){.pick{min-height:32px}}
</style>
