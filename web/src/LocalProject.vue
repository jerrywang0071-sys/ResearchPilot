<script setup lang="ts">
import { computed, onMounted, ref, shallowRef } from 'vue'
import { FilePlus2, Files, FolderOpen, HardDrive, LoaderCircle, X } from 'lucide-vue-next'
import type { Client, Entity } from './client'
import { message } from './labels'

type Project=Entity & {root:string; local?:boolean}
const props=defineProps<{api:Client}>()
const emit=defineEmits<{close:[]; imported:[project:Project]}>()
const modal=ref<HTMLDialogElement>()
const mode=ref<'folder'|'files'>('folder')
const path=ref('')
const name=ref('')
const files=shallowRef<File[]>([])
const pending=ref<'browse'|'import'>()
const error=ref('')
// Windows Explorer's “Copy as path” adds double quotes around the selected path.
const directory=computed(()=>path.value.trim().replace(/^"(.+)"$/,'$1'))
const ready=computed(()=>mode.value==='folder' ? !!directory.value : !!name.value.trim() && files.value.length>0)

function changeMode(value:typeof mode.value) {
  mode.value=value
  error.value=''
}

async function browse() {
  if (pending.value) return
  pending.value='browse'
  error.value=''
  try {
    const result=await props.api.post<{path:string}>('/projects/browse',{})
    if (result.path) path.value=result.path
  } catch (e) {
    error.value=message(e)+'。也可以直接粘贴文件夹的绝对路径。'
  } finally { pending.value=undefined }
}

function choose(event:Event) {
  const picker=event.target as HTMLInputElement
  const selected=Array.from(picker.files ?? [])
  picker.value=''
  if (!selected.length) return
  files.value=[]
  error.value=''
  if (selected.length>32) error.value='一次最多导入 32 个文件。'
  else if (selected.some(f=>f.name.startsWith('.'))) error.value='请选择非隐藏文件，不要导入凭证或密钥。'
  else if (new Set(selected.map(f=>f.name.toLowerCase())).size!==selected.length) {
    error.value='文件会放在同一目录，请避免重名。'
  } else if (selected.some(f=>f.size>1024*1024)) error.value='单个文件不能超过 1 MiB。'
  else if (selected.reduce((n,f)=>n+f.size,0)>8*1024*1024) error.value='合计不能超过 8 MiB。'
  else {
    files.value=selected
    if (!name.value.trim()) name.value=selected[0].name.replace(/\.[^.]+$/,'').slice(0,80)
  }
}

async function read(file:File) {
  const data=await file.arrayBuffer().catch(()=>{throw new Error('无法读取 '+file.name+'，请重新选择。')})
  const decoder=new TextDecoder('utf-8',{fatal:true})
  let content:string
  try { content=decoder.decode(data) }
  catch { throw new Error(file.name+' 不是有效的 UTF-8 文本。') }
  if (content.includes('\0')) throw new Error(file.name+' 含空字节，请选择纯文本文件。')
  return {name:file.name,content}
}

async function submit() {
  if (pending.value || !ready.value) return
  pending.value='import'
  error.value=''
  try {
    const project=mode.value==='folder'
      ? await props.api.post<Project>('/projects/import',{path:directory.value})
      : await props.api.post<Project>('/projects/files',{
          name:name.value.trim(),files:await Promise.all(files.value.map(read))
        })
    emit('imported',project)
  } catch (e) { error.value=message(e) }
  finally { pending.value=undefined }
}

onMounted(()=>modal.value?.showModal())
</script>

<template>
  <dialog ref="modal" aria-labelledby="import-title" @cancel.prevent="!pending && emit('close')">
    <header>
      <HardDrive/><h2 id="import-title">导入本地项目</h2>
      <button class="icon right" :disabled="!!pending" aria-label="关闭" @click="emit('close')"><X/></button>
    </header>
    <form class="management" :aria-busy="!!pending" @submit.prevent="submit">
      <div class="modes" role="group" aria-label="导入方式">
        <button type="button" :aria-pressed="mode==='folder'" :disabled="!!pending" @click="changeMode('folder')">
          <FolderOpen/>连接文件夹
        </button>
        <button type="button" :aria-pressed="mode==='files'" :disabled="!!pending" @click="changeMode('files')">
          <Files/>导入文件
        </button>
      </div>
      <template v-if="mode==='folder'">
        <div>
          <label for="project-path">文件夹路径</label>
          <div class="row directory">
            <input id="project-path" v-model="path" aria-label="文件夹路径" aria-describedby="folder-help"
              placeholder="例如 E:\Projects\demo" spellcheck="false" autofocus required
              :disabled="!!pending" @input="error=''">
            <button type="button" class="secondary" :disabled="!!pending" @click="browse">
              <LoaderCircle v-if="pending==='browse'" class="spinner"/><FolderOpen v-else/>
              {{pending==='browse'?'等待选择…':'浏览文件夹'}}
            </button>
          </div>
        </div>
        <p id="folder-help">连接后，工具会直接读写原文件夹，修改会保存在本机。请只选择你信任的项目目录。</p>
      </template>
      <template v-else>
        <div>
          <label for="project-name">项目名称</label>
          <input id="project-name" v-model="name" aria-label="项目名称" placeholder="默认使用首个文件的名称"
            maxlength="80" required :disabled="!!pending">
        </div>
        <div>
          <label class="picker" :class="{locked:pending}">
            <FilePlus2/>{{files.length ? '重新选择文件' : '选择文件'}}
            <input type="file" aria-label="选择文件" aria-describedby="file-help" multiple
              :disabled="!!pending" @change="choose">
          </label>
          <div aria-live="polite">
            <ul v-if="files.length" aria-label="待导入文件">
              <li v-for="file in files" :key="file.name">{{file.name}}</li>
            </ul>
          </div>
        </div>
        <p id="file-help">将 UTF-8 文本复制到新项目的根目录，原文件保持不变。最多 32 个文件，每个不超过 1 MiB，合计不超过 8 MiB。</p>
      </template>
      <p v-if="error" role="alert" class="error">{{error}}</p>
      <footer class="row">
        <button type="button" class="secondary right" :disabled="!!pending" @click="emit('close')">取消</button>
        <button type="submit" class="primary" :disabled="!!pending || !ready">
          <LoaderCircle v-if="pending==='import'" class="spinner"/>
          {{mode==='folder' ? '连接项目' : '导入到新项目'}}
        </button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog { width:min(94vw,540px) }
.modes { display:grid; grid-template-columns:1fr 1fr; border-radius:11px; background:var(--panel); padding:4px }
.modes button { padding:9px; justify-content:center; color:var(--text) }
.modes button[aria-pressed=true] { background:white; color:var(--accent-dark); box-shadow:0 1px 5px #182d551a; font-weight:550 }
label[for] { display:block; font-weight:550; margin-bottom:8px }
.directory button { flex-shrink:0 }
.picker {
  position:relative; display:flex; gap:9px; align-items:center; justify-content:center;
  padding:19px 12px; color:var(--accent); background:var(--panel);
  border:1px dashed #b9bef3; border-radius:11px; overflow:hidden;
}
.picker input { position:absolute; inset:0; width:100%; height:100%; opacity:0; cursor:pointer }
.picker:focus-within,.picker:hover:not(.locked) { border-color:var(--accent); background:var(--tint) }
ul { padding:0; margin:10px 0 0; list-style:none; max-height:130px; overflow:auto; font-size:13px }
li { padding:5px 2px; overflow-wrap:anywhere }
p:not(.error) { color:var(--text); font-size:13px }
@media(max-width:440px) {
  .directory { flex-direction:column; align-items:stretch }
  .modes button { padding:9px 4px; gap:6px }
}
</style>
