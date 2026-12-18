<script setup lang="ts">
/**
 * 广告坑位（Slot）管理：页面上可投放的一个位置。
 *
 * 对外只用 code（如 home_carousel），前端模板写死 code，后端重建数据不影响页面；
 * code 上线后不可修改。坑位定义版式、最多几条、允许哪些内容类型、建议尺寸与兜底策略，
 * 具体内容在「创意」页挂到坑位下。
 */
import { onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '@/lib/api'

interface AdSlot {
  id: number
  code: string
  name: string
  description: string
  layout: string
  maxItems: number
  allowedTypes: string[]
  width: number | null
  height: number | null
  fallbackType: string
  fallbackContent: Record<string, any>
  status: string
  sort: number
  itemCount: number
  impressions: number
  clicks: number
}

const LAYOUTS: Record<string, string> = {
  single_image: '单图（取一条）',
  carousel: '轮播（多条）',
  banner: '横幅',
  rich_html: '富媒体区块',
  video: '视频位',
  text_links: '文字链接组',
}

const CONTENT_TYPES: Record<string, string> = {
  image: '图片',
  rich_html: '富媒体 HTML',
  video: '视频',
  text_link: '文字链接',
  third_party: '第三方 iframe',
  structured_json: '结构化 JSON',
}

const FALLBACK_TYPES: Record<string, string> = {
  hidden: '无素材时隐藏',
  default_image: '显示默认图',
  rich_html: '显示固定富媒体',
}

const router = useRouter()
const slots = ref<AdSlot[]>([])
const loading = ref(true)
const errorMsg = ref('')
const okMsg = ref('')

const dialogOpen = ref(false)
const saving = ref(false)
const editingId = ref<number | null>(null)
const form = reactive({
  code: '',
  name: '',
  description: '',
  layout: 'banner',
  maxItems: 1,
  allowedTypes: [] as string[],
  width: '' as string | number | null,
  height: '' as string | number | null,
  fallbackType: 'hidden',
  fallbackImageUrl: '',
  fallbackHtml: '',
  status: 'enabled',
  sort: 0,
})

function blankForm() {
  Object.assign(form, {
    code: '',
    name: '',
    description: '',
    layout: 'banner',
    maxItems: 1,
    allowedTypes: [],
    width: '',
    height: '',
    fallbackType: 'hidden',
    fallbackImageUrl: '',
    fallbackHtml: '',
    status: 'enabled',
    sort: 0,
  })
}

async function load() {
  loading.value = true
  errorMsg.value = ''
  try {
    const { data } = await api.get('/api/v1/cms/ads/slots')
    slots.value = data.items || []
  } catch (e: any) {
    errorMsg.value = e?.response?.data?.detail || '读取坑位失败'
  } finally {
    loading.value = false
  }
}

function openCreate() {
  editingId.value = null
  blankForm()
  dialogOpen.value = true
}

function openEdit(s: AdSlot) {
  editingId.value = s.id
  Object.assign(form, {
    code: s.code,
    name: s.name,
    description: s.description,
    layout: s.layout,
    maxItems: s.maxItems,
    allowedTypes: [...(s.allowedTypes || [])],
    width: s.width ?? '',
    height: s.height ?? '',
    fallbackType: s.fallbackType,
    fallbackImageUrl: s.fallbackContent?.url || '',
    fallbackHtml: s.fallbackContent?.html || '',
    status: s.status,
    sort: s.sort,
  })
  dialogOpen.value = true
}

function toggleType(t: string) {
  const i = form.allowedTypes.indexOf(t)
  if (i >= 0) form.allowedTypes.splice(i, 1)
  else form.allowedTypes.push(t)
}

function buildPayload() {
  const fallbackContent: Record<string, any> = {}
  if (form.fallbackType === 'default_image') fallbackContent.url = form.fallbackImageUrl
  if (form.fallbackType === 'rich_html') fallbackContent.html = form.fallbackHtml
  return {
    code: form.code.trim(),
    name: form.name,
    description: form.description,
    layout: form.layout,
    max_items: Number(form.maxItems) || 1,
    allowed_types: form.allowedTypes,
    width: form.width === '' ? null : Number(form.width),
    height: form.height === '' ? null : Number(form.height),
    fallback_type: form.fallbackType,
    fallback_content: fallbackContent,
    status: form.status,
    sort: Number(form.sort) || 0,
  }
}

async function save() {
  saving.value = true
  errorMsg.value = ''
  okMsg.value = ''
  try {
    const payload = buildPayload()
    if (editingId.value == null) {
      await api.post('/api/v1/cms/ads/slots', payload)
      okMsg.value = '坑位已创建'
    } else {
      await api.put(`/api/v1/cms/ads/slots/${editingId.value}`, payload)
      okMsg.value = '坑位已更新'
    }
    dialogOpen.value = false
    await load()
  } catch (e: any) {
    errorMsg.value = e?.response?.data?.detail || '保存失败'
  } finally {
    saving.value = false
  }
}

async function remove(s: AdSlot) {
  if (!window.confirm(`删除坑位「${s.name || s.code}」会一并删掉其下所有创意，确定继续？`)) return
  try {
    await api.delete(`/api/v1/cms/ads/slots/${s.id}`)
    okMsg.value = '已删除'
    await load()
  } catch (e: any) {
    errorMsg.value = e?.response?.data?.detail || '删除失败'
  }
}

function goCreatives(s: AdSlot) {
  router.push(`/cms/ads/${s.id}/creatives`)
}

onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-start justify-between mb-6">
      <div>
        <h1 class="text-2xl font-semibold tracking-tight mb-2">广告坑位</h1>
        <p class="text-ink-500">
          页面上可投放的位置。坑位定义版式、条数上限与允许的创意类型；具体图片、视频、富媒体等内容在「创意」中挂到坑位下。
        </p>
      </div>
      <div class="flex gap-2">
        <button class="px-4 py-2 rounded-lg bg-blue-600 text-white text-sm" @click="openCreate">
          + 新建坑位
        </button>
      </div>
    </div>

    <p v-if="errorMsg" class="mb-4 text-sm text-red-600">{{ errorMsg }}</p>
    <p v-if="okMsg" class="mb-4 text-sm text-green-600">{{ okMsg }}</p>

    <p v-if="loading" class="text-sm text-ink-400">加载中…</p>
    <p v-else-if="slots.length === 0" class="text-sm text-ink-400">
      还没有坑位。点「新建坑位」创建，例如首页幻灯 code <code>home_carousel</code>。
    </p>

    <div v-else class="border border-ink-200 rounded-xl overflow-hidden bg-white">
      <table class="w-full text-sm">
        <thead>
          <tr class="border-b border-ink-200 text-ink-500 text-left">
            <th class="px-4 py-3 font-medium">code</th>
            <th class="px-4 py-3 font-medium">名称</th>
            <th class="px-4 py-3 font-medium">版式</th>
            <th class="px-4 py-3 font-medium">条数</th>
            <th class="px-4 py-3 font-medium">建议尺寸</th>
            <th class="px-4 py-3 font-medium">允许类型</th>
            <th class="px-4 py-3 font-medium">状态</th>
            <th class="px-4 py-3 font-medium">曝光 / 点击</th>
            <th class="px-4 py-3 font-medium text-right">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="s in slots" :key="s.id" class="border-b border-ink-100 last:border-0">
            <td class="px-4 py-3"><code class="text-xs bg-ink-50 rounded px-1.5 py-0.5">{{ s.code }}</code></td>
            <td class="px-4 py-3">
              <div class="font-medium">{{ s.name || '—' }}</div>
              <div v-if="s.description" class="text-xs text-ink-400">{{ s.description }}</div>
            </td>
            <td class="px-4 py-3">{{ LAYOUTS[s.layout] || s.layout }}</td>
            <td class="px-4 py-3">{{ s.maxItems }}</td>
            <td class="px-4 py-3">
              <span v-if="s.width && s.height" class="text-xs">{{ s.width }}×{{ s.height }}</span>
              <span v-else class="text-ink-400">—</span>
            </td>
            <td class="px-4 py-3">
              <span v-if="!s.allowedTypes?.length" class="text-ink-400">不限</span>
              <span v-else class="text-xs">{{ s.allowedTypes.map(t => CONTENT_TYPES[t] || t).join('、') }}</span>
            </td>
            <td class="px-4 py-3">
              <span :class="s.status === 'enabled' ? 'text-green-600' : 'text-ink-400'">
                {{ s.status === 'enabled' ? '上架' : '下架' }}
              </span>
            </td>
            <td class="px-4 py-3">{{ s.impressions }} / {{ s.clicks }}</td>
            <td class="px-4 py-3">
              <div class="flex gap-2 justify-end">
                <button class="px-2.5 py-1 text-xs border rounded" @click="goCreatives(s)">创意</button>
                <button class="px-2.5 py-1 text-xs border rounded" @click="openEdit(s)">编辑</button>
                <button class="px-2.5 py-1 text-xs border rounded text-red-600" @click="remove(s)">删除</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 新建 / 编辑弹窗 -->
    <div v-if="dialogOpen" class="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4" @click.self="dialogOpen = false">
      <div class="bg-white rounded-2xl w-full max-w-lg p-6 space-y-4 max-h-[90vh] overflow-y-auto">
        <h2 class="text-lg font-semibold">{{ editingId == null ? '新建坑位' : '编辑坑位' }}</h2>

        <label class="block text-xs text-ink-500">code（对外标识，上线后不可改）
          <input v-model="form.code" :disabled="editingId != null" placeholder="如 home_carousel"
            class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          <span class="text-ink-400">小写字母、数字、下划线、短横线；前台模板按 code 取素材。</span>
        </label>
        <label class="block text-xs text-ink-500">名称
          <input v-model="form.name" placeholder="后台显示名" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
        </label>
        <label class="block text-xs text-ink-500">说明
          <textarea v-model="form.description" rows="2" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm"></textarea>
        </label>

        <div class="grid grid-cols-2 gap-3">
          <label class="block text-xs text-ink-500">版式
            <select v-model="form.layout" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm">
              <option v-for="(label, key) in LAYOUTS" :key="key" :value="key">{{ label }}</option>
            </select>
          </label>
          <label class="block text-xs text-ink-500">最多条数
            <input v-model.number="form.maxItems" type="number" min="1" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
          <label class="block text-xs text-ink-500">建议宽（px）
            <input v-model="form.width" type="number" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
          <label class="block text-xs text-ink-500">建议高（px）
            <input v-model="form.height" type="number" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
          </label>
          <label class="block text-xs text-ink-500">兜底策略
            <select v-model="form.fallbackType" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm">
              <option v-for="(label, key) in FALLBACK_TYPES" :key="key" :value="key">{{ label }}</option>
            </select>
          </label>
          <label class="block text-xs text-ink-500">状态
            <select v-model="form.status" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm">
              <option value="enabled">上架</option>
              <option value="disabled">下架</option>
            </select>
          </label>
        </div>

        <div v-if="form.fallbackType === 'default_image'" class="text-xs text-ink-500">
          默认图地址
          <input v-model="form.fallbackImageUrl" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
        </div>
        <div v-if="form.fallbackType === 'rich_html'" class="text-xs text-ink-500">
          固定富媒体 HTML
          <textarea v-model="form.fallbackHtml" rows="3" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm font-mono"></textarea>
        </div>

        <fieldset class="text-xs text-ink-500">
          <legend>允许的创意类型（不勾选 = 不限）</legend>
          <div class="flex flex-wrap gap-3 mt-2">
            <label v-for="(label, key) in CONTENT_TYPES" :key="key" class="flex items-center gap-1.5">
              <input type="checkbox" :checked="form.allowedTypes.includes(key)" @change="toggleType(key)" />
              {{ label }}
            </label>
          </div>
        </fieldset>

        <label class="block text-xs text-ink-500">排序
          <input v-model.number="form.sort" type="number" class="mt-1 w-full border rounded-lg px-3 py-2 text-sm" />
        </label>

        <div class="flex gap-2 justify-end pt-2">
          <button class="px-4 py-2 rounded-lg border border-ink-200 text-sm" @click="dialogOpen = false">取消</button>
          <button class="px-4 py-2 rounded-lg bg-blue-600 text-white text-sm" :disabled="saving" @click="save">
            {{ saving ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
