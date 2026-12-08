<script setup lang="ts">
/** 在原图和识别值之间人工核对，只有点击采用才将所选行带回当前表单。 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError, errorMessage, previewMetricScreenshot, type ScreenMetric } from './api'
const props=defineProps<{path:string; interval?:boolean; existing?:Record<string,unknown>}>()
const emit=defineEmits<{adopt:[rows:ScreenMetric[],reference:string]}>()
const rows=ref<(ScreenMetric & {selected:boolean})[]>([]),note=ref(''),image=ref(''),reference=ref(''),busy=ref(false)
const acknowledged=ref(false)
const conflicts=computed(()=>rows.value.filter(r=>r.selected && props.existing?.[r.key]!=null
  && String(props.existing[r.key]).trim()!=='' && String(props.existing[r.key])!==String(r.value))
  .map(r=>r.label+' '+String(props.existing![r.key])+' → '+String(r.value??'')).join('，'))
watch(conflicts,()=>{acknowledged.value=false})
let generation=0
function clear() {
  ++generation
  if(image.value)URL.revokeObjectURL(image.value)
  image.value='';reference.value='';rows.value=[];busy.value=false;note.value='';acknowledged.value=false
}
async function preview(file?:File) {
  if(!file)return
  clear()
  if(!['image/png','image/jpeg'].includes(file.type) || file.size>4*1024*1024) {
    note.value='请选择 4 MiB 以内的 PNG 或 JPEG 图片。';return
  }
  const id=generation
  image.value=URL.createObjectURL(file);busy.value=true
  try {
    const reply=await previewMetricScreenshot(props.path,file)
    if(id!==generation)return
    reference.value=reply.filename.slice(0,178)+' · SHA256 '+reply.sha256
    rows.value=reply.rows.map(row=>({...row,selected:row.value!==null}))
    if(!rows.value.length)note.value='未找到能对应的指标，请核对图片或在下方手工填写。'
  } catch(e) {
    if(id===generation)note.value=e instanceof ApiError && [503,422].includes(e.status)
      ? '图片暂未识别成功，请换清晰原图重试，或在表单手工填写。':errorMessage(e)
  } finally {if(id===generation)busy.value=false}
}
function paste(event:ClipboardEvent){
  const file=Array.from(event.clipboardData?.files??[]).find(f=>f.type.startsWith('image/'))
  if(file){event.preventDefault();void preview(file)}
}
function apply(){
  const picked=rows.value.filter(row=>row.selected)
  if(!picked.length || (conflicts.value && !acknowledged.value))return
  if(picked.some(row=>!row.value?.trim()) || (props.interval && (new Set(picked.map(r=>r.key)).size!==picked.length ||
    picked.some(r=>!/^\d{1,16}(\.\d{1,6})?$/.test(r.value!))))){
    note.value='请核对采用值，同一金额只选择一行。';return
  }
  emit('adopt',picked,reference.value)
  clear()
  note.value='已带入表单，可继续核对后保存。'
}
watch(()=>props.path,clear)
onBeforeUnmount(clear)
</script>
<template>
  <section class="ocr-entry" aria-label="截图解析" tabindex="0" @paste="paste">
    <label>粘贴或选择指标截图 <input type="file" accept="image/png,image/jpeg" @change="e=>{const el=e.target as HTMLInputElement;preview(el.files?.[0]);el.value=''}"></label>
    <p>点此区域后可粘贴图片。{{interval?'只采用所选经营区间本身的金额；累计读数请用累计模式。':'核对原始标签、数值和单位，再选择对应的指标口径。'}}</p>
    <img v-if="image" :src="image" alt="待核对原始截图">
    <p v-if="busy" role="status">正在本机识别截图…</p>
    <p v-if="note" role="status">{{note}}</p>
    <div v-if="rows.length" class="ocr-scroll"><table><thead><tr><th>采用</th><th>指标</th><th>图片读数</th><th>采用值{{interval?'（元）':''}}</th></tr></thead>
      <tbody><tr v-for="(row,i) in rows" :key="i"><td><input v-model="row.selected" type="checkbox" :aria-label="'采用'+row.label"></td>
        <td>{{row.label}}</td><td>{{row.raw??'待核对'}} {{row.unit}}</td><td><input v-model="row.value" :aria-label="row.label+'采用值'" placeholder="人工核对"></td></tr></tbody></table></div>
    <label v-if="conflicts"><input type="checkbox" v-model="acknowledged">确认更新表内已有值（{{conflicts}}）</label>
    <a-button v-if="rows.length" :disabled="!rows.some(r=>r.selected) || (!!conflicts && !acknowledged)" @click="apply">确认回填所选指标</a-button>
  </section>
</template>
<style scoped>
.ocr-entry{border:1px solid var(--line);border-radius:var(--radius-md);padding:var(--space-3);margin:var(--space-3) 0;color:var(--ink)}
.ocr-entry p{color:var(--muted);font-size:var(--el-font-size-small);margin:var(--space-2) 0}
.ocr-entry img{max-height:12rem;max-width:100%;object-fit:contain}.ocr-entry label{display:flex;flex-wrap:wrap;gap:var(--space-2)}
.ocr-scroll{overflow:auto}.ocr-scroll table{width:100%;border-collapse:collapse}.ocr-scroll th,.ocr-scroll td{text-align:left;padding:var(--space-2);border-bottom:1px solid var(--line)}
.ocr-scroll td input:not([type=checkbox]){max-width:9rem}
</style>
