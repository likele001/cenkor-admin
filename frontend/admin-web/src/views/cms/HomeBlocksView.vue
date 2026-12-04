<script setup lang="ts">
/**
 * 首页装修：按区块编排站点首页。
 *
 * 区块渲染在后端（复用落地页渲染器），这里只负责配置 JSON，所以保存后
 * 必须刷新右侧预览 —— 不刷新的话用户会以为没生效。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '@/lib/api'
import { getSiteId } from '@/lib/site'

interface Block {
  type: string
  data: Record<string, any>
}

const BLOCK_LABELS: Record<string, string> = {
  hero: '主视觉',
  features: '卖点卡片',
  steps: '流程步骤',
  stats: '数据统计',
  testimonial: '客户评价',
  faq: '常见问题',
  cta: '行动号召',
  text: '文字段落',
  image: '图片',
  list: '列表',
}

const ADD_TYPES = ['hero', 'features', 'steps', 'stats', 'testimonial', 'faq', 'cta', 'text', 'image', 'list']

const blocks = ref<Block[]>([])
const loading = ref(true)
const saving = ref(false)
const errorMsg = ref('')
const okMsg = ref('')
const previewUrl = ref('')
const previewKey = ref(0)
const addType = ref('hero')

const previewSrc = computed(() => (previewUrl.value ? `${previewUrl.value}?t=${previewKey.value}` : ''))

function blank(type: string): Block {
  switch (type) {
    case 'hero':
      return {
        type,
        data: {
          eyebrow: '',
          title: '',
          subtitle: '',
          bullets: [],
          primary: { label: '', href: '' },
          secondary: { label: '', href: '' },
          image: '',
          image_alt: '',
        },
      }
    case 'features':
      return { type, data: { title: '', desc: '', items: [{ icon: '✦', title: '', desc: '' }] } }
    case 'steps':
      return { type, data: { title: '', desc: '', items: [{ title: '', desc: '' }] } }
    case 'stats':
      return { type, data: { title: '', desc: '', items: [{ value: '', label: '' }] } }
    case 'testimonial':
      return { type, data: { title: '', desc: '', items: [{ quote: '', name: '', company: '' }] } }
    case 'faq':
      return { type, data: { title: '', desc: '', items: [{ q: '', a: '' }] } }
    case 'cta':
      return { type, data: { title: '', desc: '', primary: { label: '', href: '' } } }
    case 'text':
      return { type, data: { text: '' } }
    case 'image':
      return { type, data: { src: '', alt: '' } }
    case 'list':
      return { type, data: { items: [] } }
    default:
      return { type, data: {} }
  }
}

async function load() {
  loading.value = true
  errorMsg.value = ''
  try {
    const { data } = await api.get('/api/v1/cms/home-blocks')
    blocks.value = data.blocks || []
    await loadPreview()
  } catch (e: any) {
    errorMsg.value = e?.response?.data?.detail || '读取首页区块失败'
  } finally {
    loading.value = false
  }
}

async function loadPreview() {
  try {
    const { data } = await api.get('/api/v1/cms/sites')
    const sid = getSiteId()
    const site = (data || []).find((s: any) => s.id === sid) || (data || [])[0]
    const domain = site?.domain
    if (domain) {
      previewUrl.value = `https://${String(domain).replace(/^https?:\/\//, '').replace(/\/$/, '')}/`
    }
  } catch {
    // 预览失败不影响编辑
  }
}

async function save() {
  saving.value = true
  errorMsg.value = ''
  okMsg.value = ''
  try {
    const { data } = await api.put('/api/v1/cms/home-blocks', { blocks: blocks.value })
    blocks.value = data.blocks || []
    okMsg.value = '已保存，前台首页将立即生效'
    previewKey.value += 1
  } catch (e: any) {
    errorMsg.value = e?.response?.data?.detail || '保存失败'
  } finally {
    saving.value = false
  }
}

async function reset() {
  if (!window.confirm('恢复默认为三块示例内容，当前配置会被覆盖，确定继续？')) return
  saving.value = true
  errorMsg.value = ''
  try {
    const { data } = await api.post('/api/v1/cms/home-blocks/reset')
    blocks.value = data.blocks || []
    okMsg.value = '已恢复默认区块'
    previewKey.value += 1
  } catch (e: any) {
    errorMsg.value = e?.response?.data?.detail || '恢复默认失败'
  } finally {
    saving.value = false
  }
}

function addBlock() {
  blocks.value.push(blank(addType.value))
}

function removeBlock(i: number) {
  blocks.value.splice(i, 1)
}

function moveBlock(i: number, dir: number) {
  const j = i + dir
  if (j < 0 || j >= blocks.value.length) return
  const arr = blocks.value
  ;[arr[i], arr[j]] = [arr[j], arr[i]]
}

function addItem(b: Block, item: Record<string, any>) {
  b.data.items = [...(b.data.items || []), item]
}

function itemsOf(b: Block): Record<string, any>[] {
  return Array.isArray(b.data.items) ? b.data.items : []
}

function removeItem(b: Block, i: number) {
  b.data.items.splice(i, 1)
}

onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-start justify-between mb-6">
      <div>
        <h1 class="text-2xl font-semibold tracking-tight mb-2">首页装修</h1>
        <p class="text-ink-500">用区块编排站点首页。保存后立即生效，右侧可预览。</p>
      </div>
      <div class="flex gap-2">
        <button class="px-4 py-2 rounded-lg border border-ink-200 text-sm" :disabled="saving" @click="reset">
          恢复默认
        </button>
        <button class="px-4 py-2 rounded-lg bg-blue-600 text-white text-sm" :disabled="saving" @click="save">
          {{ saving ? '保存中…' : '保存' }}
        </button>
      </div>
    </div>

    <p v-if="errorMsg" class="mb-4 text-sm text-red-600">{{ errorMsg }}</p>
    <p v-if="okMsg" class="mb-4 text-sm text-green-600">{{ okMsg }}</p>

    <div class="grid grid-cols-1 xl:grid-cols-5 gap-6">
      <div class="xl:col-span-2 space-y-3">
        <div class="flex gap-2 items-center">
          <select v-model="addType" class="border border-ink-200 rounded-lg px-3 py-2 text-sm">
            <option v-for="t in ADD_TYPES" :key="t" :value="t">{{ BLOCK_LABELS[t] }}</option>
          </select>
          <button class="px-3 py-2 rounded-lg border border-ink-200 text-sm" @click="addBlock">+ 添加区块</button>
        </div>

        <p v-if="loading" class="text-sm text-ink-400">加载中…</p>
        <p v-else-if="blocks.length === 0" class="text-sm text-ink-400">
          还没有区块。先添加一个「主视觉」，或点右上角恢复默认。
        </p>

        <div
          v-for="(b, i) in blocks"
          :key="i"
          class="border border-ink-200 rounded-xl p-4 bg-white space-y-3"
        >
          <div class="flex items-center justify-between">
            <strong class="text-sm">{{ i + 1 }}. {{ BLOCK_LABELS[b.type] || b.type }}</strong>
            <div class="flex gap-1">
              <button class="px-2 py-1 text-xs border rounded" @click="moveBlock(i, -1)">上移</button>
              <button class="px-2 py-1 text-xs border rounded" @click="moveBlock(i, 1)">下移</button>
              <button class="px-2 py-1 text-xs border rounded text-red-600" @click="removeBlock(i)">删除</button>
            </div>
          </div>

          <!-- hero -->
          <template v-if="b.type === 'hero'">
            <label class="block text-xs text-ink-500">眉标<input v-model="b.data.eyebrow" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
            <label class="block text-xs text-ink-500">主标题<input v-model="b.data.title" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
            <label class="block text-xs text-ink-500">副标题<input v-model="b.data.subtitle" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
            <div class="grid grid-cols-2 gap-2">
              <label class="block text-xs text-ink-500">主按钮文字<input v-model="b.data.primary.label" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
              <label class="block text-xs text-ink-500">主按钮链接<input v-model="b.data.primary.href" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
              <label class="block text-xs text-ink-500">次按钮文字<input v-model="b.data.secondary.label" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
              <label class="block text-xs text-ink-500">次按钮链接<input v-model="b.data.secondary.href" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
            </div>
            <label class="block text-xs text-ink-500">配图地址<input v-model="b.data.image" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
          </template>

          <!-- 带标题 + 子项的区块 -->
          <template v-else-if="['features', 'steps', 'stats', 'testimonial', 'faq'].includes(b.type)">
            <label class="block text-xs text-ink-500">区块标题<input v-model="b.data.title" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
            <label class="block text-xs text-ink-500">区块说明<input v-model="b.data.desc" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
          </template>

          <!-- features -->
          <template v-if="b.type === 'features'">
            <div v-for="(it, j) in itemsOf(b)" :key="j" class="border rounded-lg p-2 space-y-1">
              <div class="flex justify-between">
                <span class="text-xs text-ink-400">卡片 {{ j + 1 }}</span>
                <button class="text-xs text-red-600" @click="removeItem(b, j)">移除</button>
              </div>
              <input v-model="it.icon" placeholder="图标" class="w-full border rounded px-2 py-1 text-sm" />
              <input v-model="it.title" placeholder="标题" class="w-full border rounded px-2 py-1 text-sm" />
              <input v-model="it.desc" placeholder="描述" class="w-full border rounded px-2 py-1 text-sm" />
            </div>
            <button class="text-sm text-blue-600" @click="addItem(b, { icon: '✦', title: '', desc: '' })">+ 添加卡片</button>
          </template>

          <!-- steps -->
          <template v-if="b.type === 'steps'">
            <div v-for="(it, j) in itemsOf(b)" :key="j" class="border rounded-lg p-2 space-y-1">
              <div class="flex justify-between">
                <span class="text-xs text-ink-400">步骤 {{ j + 1 }}</span>
                <button class="text-xs text-red-600" @click="removeItem(b, j)">移除</button>
              </div>
              <input v-model="it.title" placeholder="步骤标题" class="w-full border rounded px-2 py-1 text-sm" />
              <input v-model="it.desc" placeholder="步骤说明" class="w-full border rounded px-2 py-1 text-sm" />
            </div>
            <button class="text-sm text-blue-600" @click="addItem(b, { title: '', desc: '' })">+ 添加步骤</button>
          </template>

          <!-- stats -->
          <template v-if="b.type === 'stats'">
            <div v-for="(it, j) in itemsOf(b)" :key="j" class="flex gap-2">
              <input v-model="it.value" placeholder="数值（如 1200+）" class="flex-1 border rounded px-2 py-1 text-sm" />
              <input v-model="it.label" placeholder="说明" class="flex-1 border rounded px-2 py-1 text-sm" />
              <button class="text-xs text-red-600" @click="removeItem(b, j)">移除</button>
            </div>
            <button class="text-sm text-blue-600" @click="addItem(b, { value: '', label: '' })">+ 添加数据</button>
          </template>

          <!-- testimonial -->
          <template v-if="b.type === 'testimonial'">
            <div v-for="(it, j) in itemsOf(b)" :key="j" class="border rounded-lg p-2 space-y-1">
              <div class="flex justify-between">
                <span class="text-xs text-ink-400">评价 {{ j + 1 }}</span>
                <button class="text-xs text-red-600" @click="removeItem(b, j)">移除</button>
              </div>
              <input v-model="it.quote" placeholder="评价内容" class="w-full border rounded px-2 py-1 text-sm" />
              <input v-model="it.name" placeholder="姓名" class="w-full border rounded px-2 py-1 text-sm" />
              <input v-model="it.company" placeholder="公司" class="w-full border rounded px-2 py-1 text-sm" />
            </div>
            <button class="text-sm text-blue-600" @click="addItem(b, { quote: '', name: '', company: '' })">+ 添加评价</button>
          </template>

          <!-- faq -->
          <template v-if="b.type === 'faq'">
            <div v-for="(it, j) in itemsOf(b)" :key="j" class="border rounded-lg p-2 space-y-1">
              <div class="flex justify-between">
                <span class="text-xs text-ink-400">问答 {{ j + 1 }}</span>
                <button class="text-xs text-red-600" @click="removeItem(b, j)">移除</button>
              </div>
              <input v-model="it.q" placeholder="问题" class="w-full border rounded px-2 py-1 text-sm" />
              <input v-model="it.a" placeholder="回答" class="w-full border rounded px-2 py-1 text-sm" />
            </div>
            <button class="text-sm text-blue-600" @click="addItem(b, { q: '', a: '' })">+ 添加问答</button>
          </template>

          <!-- cta -->
          <template v-if="b.type === 'cta'">
            <label class="block text-xs text-ink-500">标题<input v-model="b.data.title" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
            <label class="block text-xs text-ink-500">说明<input v-model="b.data.desc" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
            <div class="grid grid-cols-2 gap-2">
              <label class="block text-xs text-ink-500">按钮文字<input v-model="b.data.primary.label" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
              <label class="block text-xs text-ink-500">按钮链接<input v-model="b.data.primary.href" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
            </div>
          </template>

          <!-- text -->
          <template v-if="b.type === 'text'">
            <label class="block text-xs text-ink-500">文字内容
              <textarea v-model="b.data.text" rows="4" class="mt-1 w-full border rounded px-2 py-1.5 text-sm"></textarea>
            </label>
          </template>

          <!-- image -->
          <template v-if="b.type === 'image'">
            <label class="block text-xs text-ink-500">图片地址<input v-model="b.data.src" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
            <label class="block text-xs text-ink-500">替代文字<input v-model="b.data.alt" class="mt-1 w-full border rounded px-2 py-1.5 text-sm" /></label>
          </template>

          <!-- list -->
          <template v-if="b.type === 'list'">
            <label class="block text-xs text-ink-500">列表项（每行一条）
              <textarea
                :value="(b.data.items || []).join('\n')"
                rows="5"
                class="mt-1 w-full border rounded px-2 py-1.5 text-sm"
                @input="b.data.items = ($event.target as HTMLTextAreaElement).value.split('\n').filter((x) => x.trim())"
              ></textarea>
            </label>
          </template>
        </div>
      </div>

      <div class="xl:col-span-3">
        <div class="border border-ink-200 rounded-xl overflow-hidden bg-white">
          <div class="px-3 py-2 text-xs text-ink-500 border-b border-ink-200">前台预览</div>
          <iframe
            v-if="previewSrc"
            :key="previewKey"
            :src="previewSrc"
            class="w-full"
            style="height: 720px"
          ></iframe>
          <div v-else class="p-10 text-sm text-ink-400">
            站点未绑定域名，无法预览。保存后直接访问前台站点查看。
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
