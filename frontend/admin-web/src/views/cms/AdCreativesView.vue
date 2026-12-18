<script setup lang="ts">
/**
 * 广告创意（Creative）管理：挂在某个坑位下的一条投放内容。
 *
 * 内容类型用枚举 + JSON：content_type 存类型，content 存该类型专属结构；
 * 跳转、尺寸、权重、排序、状态、排期作为通用列。排期内嵌在创意行上。
 * 第三方内容只走 iframe sandbox 隔离，不开放裸 JS 输入。
 * 曝光、点击来自公开侧上报，后台只读展示。
 */
import { onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '@/lib/api'
import MediaPicker from '@/components/cms/MediaPicker.vue'

interface AdCreative {
  id: number
  slotId: number
  title: string
  contentType: string
  content: Record<string, any>
  linkUrl: string
  linkTarget: string
  width: number | null
  height: number | null
  weight: number
  sort: number
  status: string
  showFrom: string | null
  showTo: string | null
  impressions: number
  clicks: number
}

const CONTENT_TYPES: Record<string, string> = {
  image: '图片',
  rich_html: '富媒体 HTML',
  video: '视频',
  text_link: '文字链接',
  third_party: '第三方 iframe',
  structured_json: '结构化 JSON',
}

const SANDBOX_OPTIONS: Record<string, string> = {
  '': '不授任何权限（最严）',
  'allow-scripts': '允许脚本',
  'allow-same-origin': '允许同源',
  'allow-scripts allow-same-origin': '脚本 + 同源',
  'allow-popups': '允许弹窗',
  'allow-scripts allow-popups': '脚本 + 弹窗',
}

const route = useRoute()
const router = useRouter()
const slotId = Number(route.params.slotId)

const items = ref<AdCreative[]>([])
const slotName = ref('')
const slotWidth = ref<number | null>(null)
const slotHeight = ref<number | null>(null)
const loading = ref(true)
const errorMsg = ref('')
const okMsg = ref('')

const dialogOpen = ref(false)
const saving = ref(false)
const editingId = ref<number | null>(null)
const pickerVisible = ref(false)
const jsonText = ref('')

const form = reactive({
  title: '',
  contentType: 'image',
  // image
  url: '',
  alt: '',
  caption: '',
  // rich_html
  html: '',
  css: '',
  // video
  videoUrl: '',
  poster: '',
  autoplay: false,
  muted: true,
  // text_link
  text: '',
  color: '',
  // third_party
  iframeUrl: '',
  sandbox: '',
  iframeHeight: 300,
  iframeTitle: '',
  // 通用
  linkUrl: '',
  linkTarget: '_self',
  width: '',
  height: '',
  weight: 0,
  sort: 0,
  status: 'enabled',
  showFrom: '',
  showTo: '',
})

function blankForm() {
  Object.assign(form, {
    title: '',
    contentType: 'image',
    url: '', alt: '', caption: '',
    html: '', css: '',
    videoUrl: '', poster: '', autoplay: false, muted: true,
    text: '', color: '',
    iframeUrl: '', sandbox: '', iframeHeight: 300, iframeTitle: '',
    linkUrl: '', linkTarget: '_self',
    width: '', height: '',
    weight: 0, sort: 0, status: 'enabled',
    showFrom: '', showTo: '',
  })
  jsonText.value = ''
}

async function load() {
  loading.value = true
  errorMsg.value = ''
  try {
    const [{ data: slotData }, { data: itemData }] = await Promise.all([
      api.get('/api/v1/cms/ads/slots'),
      api.get(`/api/v1/cms/ads/slots/${slotId}/creatives`),
    ])
    const slot = (slotData.items || []).find((s: any) => s.id === slotId)
    slotName.value = slot?.name || slot?.code || ''
    slotWidth.value = slot?.width ?? null
    slotHeight.value = slot?.height ?? null
    items.value = itemData.items || []
  } catch (e: any) {
    errorMsg.value = e?.response?.data?.detail || '读取创意失败'
  } finally {
    loading.value = false
  }
}

function openCreate() {
  editingId.value = null
  blankForm()
  dialogOpen.value = true
}

function openEdit(it: AdCreative) {
  editingId.value = it.id
  const c = it.content || {}
  jsonText.value = it.contentType === 'structured_json'
    ? JSON.stringify(c.data ?? {}, null, 2) : ''
  Object.assign(form, {
    title: it.title,
    contentType: it.contentType,
    url: c.url || '',
    alt: c.alt || '',
    caption: c.caption || '',
    html: c.html || '',
    css: c.css || '',
    videoUrl: c.url || '',
    poster: c.poster || '',
    autoplay: !!c.autoplay,
    muted: c.muted !== false,
    text: c.text || '',
    color: c.color || '',
    iframeUrl: c.iframe_url || '',
    sandbox: c.sandbox || '',
    iframeHeight: c.height ?? 300,
    iframeTitle: c.title || '',
    linkUrl: it.linkUrl,
    linkTarget: it.linkTarget,
    width: it.width ?? '',
    height: it.height ?? '',
    weight: it.weight,
    sort: it.sort,
    status: it.status,
    showFrom: it.showFrom ? it.showFrom.slice(0, 16) : '',
    showTo: it.showTo ? it.showTo.slice(0, 16) : '',
  })
  dialogOpen.value = true
}

function onMediaSelected(urls: string[]) {
  if (urls.length) form.url = urls[0]
  pickerVisible.value = false
}

function buildContent(): Record<string, any> {
  switch (form.contentType) {
    case 'image':
      return { url: form.url, alt: form.alt, width: form.width || null, height: form.height || null, caption: form.caption }
    case 'rich_html':
      return { html: form.html, css: form.css }
    case 'video':
      return { url: form.videoUrl, poster: form.poster, autoplay: form.autoplay, muted: form.muted }
    case 'text_link':
      return { text: form.text, color: form.color || null }
    case 'third_party':
      return { iframe_url: form.iframeUrl, sandbox: form.sandbox, height: Number(form.iframeHeight) || 300, title: form.iframeTitle }
    case 'structured_json': {
      try {
        return { data: jsonText.value.trim() ? JSON.parse(jsonText.value) : {} }
      } catch {
        throw new Error('结构化 JSON 格式不正确，请检查 JSON 语法')
      }
    }
    default:
      return {}
  }
}

async function save() {
  saving.value = true
  errorMsg.value = ''
  okMsg.value = ''
  let content: Record<string, any>
  try {
    content = buildContent()
  } catch (e: any) {
    errorMsg.value = e.message || '内容格式不正确'
    saving.value = false
    return
  }
  const payload = {
    title: form.title,
    content_type: form.contentType,
    content,
    link_url: form.linkUrl,
    link_target: form.linkTarget,
    width: form.width === '' ? null : Number(form.width),
    height: form.height === '' ? null : Number(form.height),
    weight: Number(form.weight) || 0,
    sort: Number(form.sort) || 0,
    status: form.status,
    show_from: form.showFrom || null,
    show_to: form.showTo || null,
  }
  try {
    if (editingId.value == null) {
      await api.post(`/api/v1/cms/ads/slots/${slotId}/creatives`, payload)
      okMsg.value = '创意已创建'
    } else {
      await api.put(`/api/v1/cms/ads/creatives/${editingId.value}`, payload)
      okMsg.value = '创意已更新'
    }
    dialogOpen.value = false
    await load()
  } catch (e: any) {
    errorMsg.value = e?.response?.data?.detail || '保存失败'
  } finally {
    saving.value = false
  }
}

async function remove(it: AdCreative) {
  if (!window.confirm('删除这条创意？')) return
  try {
    await api.delete(`/api/v1/cms/ads/creatives/${it.id}`)
    okMsg.value = '已删除'
    await load()
  } catch (e: any) {
    errorMsg.value = e?.response?.data?.detail || '删除失败'
  }
}

onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-start justify-between mb-6">
      <div>
        <button class="text-sm text-ink-500 mb-2" @click="router.push('/cms/ads')">← 返回坑位</button>
        <h1 class="text-2xl font-semibold tracking-tight mb-2">创意 · {{ slotName }}</h1>
        <p class="text-ink-500">坑位下可挂多条创意，按权重降序、顺序升序取前 N 条；同权重随机分配展示。</p>
      </div>
      <div class="flex gap-2">
        <button class="px-4 py-2 rounded-lg bg-blue-600 text-white text-sm" @click="openCreate">+ 新建创意</button>
      </div>
    </div>

    <p v-if="errorMsg" class="mb-4 text-sm text-red-600">{{ errorMsg }}</p>
    <p v-if="okMsg" class="mb-4 text-sm text-green-600">{{ okMsg }}</p>

    <p v-if="loading" class="text-sm text-ink-400">加载中…</p>
    <p v-else-if="items.length === 0" class="text-sm text-ink-400">还没有创意，点「新建创意」添加第一条。</p>

    <div v-else class="border border-ink-200 rounded-xl overflow-hidden bg-white">
      <table class="w-full text-sm">
        <thead>
          <tr class="border-b border-ink-200 text-ink-500 text-left">
            <th class="px-4 py-3 font-medium">预览</th>
            <th class="px-4 py-3 font-medium">标题</th>
            <th class="px-4 py-3 font-medium">类型</th>
            <th class="px-4 py-3 font-medium">权重</th>
            <th class="px-4 py-3 font-medium">链接</th>
            <th class="px-4 py-3 font-medium">状态</th>
            <th class="px-4 py-3 font-medium">曝光 / 点击</th>
            <th class="px-4 py-3 font-medium text-right">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="it in items" :key="it.id" class="border-b border-ink-100 last:border-0">
            <td class="px-4 py-3 w-24">
              <img v-if="it.contentType === 'image' && it.content?.url" :src="it.content.url" class="h-12 w-20 object-cover rounded" />
              <video v-else-if="it.contentType === 'video' && it.content?.url" :src="it.content.url" class="h-12 w-20 object-cover rounded" />
              <span v-else class="text-xs text-ink-400">{{ CONTENT_TYPES[it.contentType] }}</span>
            </td>
            <td class="px-4 py-3 font-medium">{{ it.title || '—' }}</td>
            <td class="px-4 py-3">{{ CONTENT_TYPES[it.contentType] || it.contentType }}</td>
            <td class="px-4 py-3">{{ it.weight }}</td>
            <td class="px-4 py-3 max-w-[180px] truncate">{{ it.linkUrl || '—' }}</td>
            <td class="px-4 py-3">
              <span :class="it.status === 'enabled' ? 'text-green-600' : 'text-ink-400'">
                {{ it.status === 'enabled' ? '上架' : '下架' }}
              </span>
            </td>
            <td class="px-4 py-3">{{ it.impressions }} / {{ it.clicks }}</td>
            <td class="px-4 py-3">
              <div class="flex gap-2 justify-end">
                <button class="px-2.5 py-1 text-xs border rounded" @click="openEdit(it)">编辑</button>
                <button class="px-2.5 py-1 text-xs border rounded text-red-600" @click="remove(it)">删除</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 创意编辑弹窗 -->
    <div v-if="dialogOpen" class="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4" @click.self="dialogOpen = false">
      <div class="bg-white rounded-2xl w-full max-w-2xl p-6 space-y-4 max-h-[90vh] overflow-y-auto">
        <h2 class="text-lg font-semibold">{{ editingId == null ? '新建创意' : '编辑创意' }}</h2>
        <p v-if="slotWidth && slotHeight" class="text-xs text-ink-400">
          所属坑位建议尺寸：{{ slotWidth }} × {{ slotHeight }} px
        </p>

        <div class="grid grid-cols-2 gap-3">
          <label class="block text-xs text-ink-500">标题
            <input v-model="form.title" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
          <label class="block text-xs text-ink-500">内容类型
            <select v-model="form.contentType" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm">
              <option v-for="(label, key) in CONTENT_TYPES" :key="key" :value="key">{{ label }}</option>
            </select>
          </label>
        </div>

        <!-- 图片 -->
        <template v-if="form.contentType === 'image'">
          <label class="block text-xs text-ink-500">图片地址
            <div class="mt-1 flex gap-2">
              <input v-model="form.url" class="flex-1 border rounded-lg px-3 py-2 text-sm" />
              <button type="button" class="px-3 py-2 rounded-lg border border-ink-200 text-sm" @click="pickerVisible = true">选图</button>
            </div>
          </label>
          <div class="grid grid-cols-2 gap-3">
            <label class="block text-xs text-ink-500">替代文字
              <input v-model="form.alt" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
            </label>
            <label class="block text-xs text-ink-500">图注
              <input v-model="form.caption" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
            </label>
          </div>
          <div class="grid grid-cols-2 gap-3">
            <label class="block text-xs text-ink-500">素材宽（px，可选）
              <input v-model.number="form.width" type="number" min="0" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
            </label>
            <label class="block text-xs text-ink-500">素材高（px，可选）
              <input v-model.number="form.height" type="number" min="0" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
            </label>
          </div>
        </template>

        <!-- 富媒体 -->
        <template v-else-if="form.contentType === 'rich_html'">
          <label class="block text-xs text-ink-500">HTML 内容
            <textarea v-model="form.html" rows="6" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm font-mono"></textarea>
            <span class="text-ink-400">脚本、事件属性与危险协议会在保存时自动剥离。</span>
          </label>
          <label class="block text-xs text-ink-500">样式（可选，一期留存不全局注入）
            <textarea v-model="form.css" rows="3" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm font-mono"></textarea>
          </label>
        </template>

        <!-- 视频 -->
        <template v-else-if="form.contentType === 'video'">
          <label class="block text-xs text-ink-500">视频地址
            <input v-model="form.videoUrl" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
          <label class="block text-xs text-ink-500">封面图地址
            <input v-model="form.poster" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
          <div class="flex gap-6 text-xs text-ink-500">
            <label class="flex items-center gap-1.5"><input type="checkbox" v-model="form.autoplay" /> 自动播放</label>
            <label class="flex items-center gap-1.5"><input type="checkbox" v-model="form.muted" /> 静音</label>
          </div>
        </template>

        <!-- 文字链接 -->
        <template v-else-if="form.contentType === 'text_link'">
          <div class="grid grid-cols-2 gap-3">
            <label class="block text-xs text-ink-500">文案
              <input v-model="form.text" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
            </label>
            <label class="block text-xs text-ink-500">文字颜色（可选 #hex）
              <input v-model="form.color" placeholder="#061b31" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
            </label>
          </div>
        </template>

        <!-- 第三方 iframe -->
        <template v-else-if="form.contentType === 'third_party'">
          <label class="block text-xs text-ink-500">iframe 地址（仅 http/https）
            <input v-model="form.iframeUrl" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
          <div class="grid grid-cols-2 gap-3">
            <label class="block text-xs text-ink-500">sandbox 隔离权限
              <select v-model="form.sandbox" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm">
                <option v-for="(label, key) in SANDBOX_OPTIONS" :key="key" :value="key">{{ label }}</option>
              </select>
            </label>
            <label class="block text-xs text-ink-500">框高（px）
              <input v-model.number="form.iframeHeight" type="number" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
            </label>
          </div>
          <label class="block text-xs text-ink-500">无障碍标题
            <input v-model="form.iframeTitle" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
          <p class="text-xs text-ink-400">第三方内容只在 sandbox iframe 内运行，不提供裸 JS 输入。</p>
        </template>

        <!-- 结构化 JSON -->
        <template v-else-if="form.contentType === 'structured_json'">
          <label class="block text-xs text-ink-500">JSON 对象
            <textarea v-model="jsonText" rows="6" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm font-mono"
              placeholder='{"title": "…", "items": []}'></textarea>
          </label>
        </template>

        <div class="grid grid-cols-2 gap-3">
          <label class="block text-xs text-ink-500">跳转链接
            <input v-model="form.linkUrl" placeholder="https://… 或 /news/x.html" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
          <label class="block text-xs text-ink-500">打开方式
            <select v-model="form.linkTarget" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm">
              <option value="_self">当前页</option>
              <option value="_blank">新窗口</option>
            </select>
          </label>
          <label class="block text-xs text-ink-500">权重（越大越靠前）
            <input v-model.number="form.weight" type="number" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
          <label class="block text-xs text-ink-500">同权重顺序
            <input v-model.number="form.sort" type="number" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
          <label class="block text-xs text-ink-500">状态
            <select v-model="form.status" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm">
              <option value="enabled">上架</option>
              <option value="disabled">下架</option>
            </select>
          </label>
          <label class="block text-xs text-ink-500">投放开始
            <input v-model="form.showFrom" type="datetime-local" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
          <label class="block text-xs text-ink-500">投放结束
            <input v-model="form.showTo" type="datetime-local" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
        </div>

        <div class="flex gap-2 justify-end pt-2">
          <button class="px-4 py-2 rounded-lg border border-ink-200 text-sm" @click="dialogOpen = false">取消</button>
          <button class="px-4 py-2 rounded-lg bg-blue-600 text-white text-sm" :disabled="saving" @click="save">
            {{ saving ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>
    </div>

    <MediaPicker :visible="pickerVisible" :multiple="false" @select="onMediaSelected" @close="pickerVisible = false" />
  </div>
</template>
