<script setup lang="ts">
import { useI18n } from 'vue-i18n'
const { t } = useI18n()
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '@/lib/api'
import UrlPatternInput from '@/components/UrlPatternInput.vue'

// 标签页规则可用变量（与后端 permalink.py 对齐）
const TAG_RULE_VARS = [
  { name: 'slug', desc: '标签别名' },
  { name: 'id', desc: '标签 ID' },
  { name: 'type', desc: '内容类型标识' },
]
const TAG_RULE_PRESETS = [
  { label: '按别名', pattern: 'tag/{slug}/' },
  { label: '短路径', pattern: 't/{slug}/' },
  { label: '按 ID', pattern: 'tag/{id}/' },
]

interface Tag { id: number; content_type_id: number; slug: string; name: string; color: string | null; url_pattern?: string | null }
interface ContentType { id: number; key: string; name: string; icon: string | null }

interface Site { id: number; name: string; domain: string | null }

const sites = ref<Site[]>([])
const selectedSiteId = ref('') // 空 = 全部站点
const contentTypes = ref<ContentType[]>([])
const selectedCtKey = ref('') // 空 = 全部内容类型
const tags = ref<Tag[]>([])
const loading = ref(true)
const saving = ref(false)
const showModal = ref(false)
const editing = ref<Tag | null>(null)
const search = ref('')
const page = ref(1)
const pageSize = 30
const total = ref(0)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
const form = ref({ name: '', slug: '', color: '#6366f1', url_pattern: '', content_type_key: '' })

const COLORS = [
  '#ef4444', '#f97316', '#f59e0b', '#eab308', '#84cc16', '#22c55e',
  '#14b8a6', '#06b6d4', '#0ea5e9', '#3b82f6', '#6366f1', '#8b5cf6',
  '#a855f7', '#d946ef', '#ec4899', '#f43f5e',
]

let searchTimer: ReturnType<typeof setTimeout> | null = null
watch(search, () => {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => { page.value = 1; loadTags() }, 300)
})

async function loadSites() {
  try {
    const { data } = await api.get('/api/v1/cms/sites')
    sites.value = Array.isArray(data) ? data : (data.items || [])
  } catch { /* ignore */ }
}

async function loadContentTypes() {
  try {
    const { data } = await api.get('/api/v1/cms/content-types')
    contentTypes.value = data.items || []
  } catch { /* ignore */ }
}

async function loadTags() {
  loading.value = true
  try {
    const params = new URLSearchParams({
      page: String(page.value),
      page_size: String(pageSize),
    })
    if (selectedCtKey.value) params.set('content_type_key', selectedCtKey.value)
    if (selectedSiteId.value) params.set('site_id', selectedSiteId.value)
    if (search.value.trim()) params.set('search', search.value.trim())
    const { data } = await api.get(`/api/v1/cms/tags?${params}`)
    tags.value = data.items || []
    total.value = data.total || 0
  } catch { /* ignore */ }
  finally { loading.value = false }
}

function openCreate() {
  editing.value = null
  form.value = {
    name: '', slug: '', color: COLORS[Math.floor(Math.random() * COLORS.length)],
    url_pattern: '',
    content_type_key: selectedCtKey.value || contentTypes.value[0]?.key || '',
  }
  showModal.value = true
}

function openEdit(tag: Tag) {
  editing.value = tag
  const ct = contentTypes.value.find((c) => c.id === tag.content_type_id)
  form.value = {
    name: tag.name, slug: tag.slug, color: tag.color || '#6366f1',
    url_pattern: tag.url_pattern || '', content_type_key: ct?.key || '',
  }
  showModal.value = true
}

async function save() {
  if (!form.value.name.trim() || !form.value.slug.trim() || !form.value.content_type_key) {
    alert('请填写名称、Slug 并选择内容类型')
    return
  }
  saving.value = true
  try {
    if (editing.value) {
      await api.patch(`/api/v1/cms/tags/${editing.value.id}`, {
        name: form.value.name, slug: form.value.slug, color: form.value.color,
        url_pattern: form.value.url_pattern.trim() || null,
      })
    } else {
      await api.post('/api/v1/cms/tags', {
        content_type_key: form.value.content_type_key,
        name: form.value.name, slug: form.value.slug, color: form.value.color,
        url_pattern: form.value.url_pattern.trim() || null,
      })
    }
    showModal.value = false
    await loadTags()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t("caseEdit.saveFailed"))
  } finally { saving.value = false }
}

async function remove(tag: Tag) {
  if (!confirm(`确定删除标签「${tag.name}」？`)) return
  try {
    await api.delete(`/api/v1/cms/tags/${tag.id}`)
    await loadTags()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t("categories.删除失败"))
  }
}

function onCtChange() { page.value = 1; loadTags() }
function onSiteChange() { page.value = 1; loadTags() }
function onPageChange(p: number) { page.value = p; loadTags() }

onMounted(async () => {
  await Promise.all([loadSites(), loadContentTypes()])
  await loadTags()
})
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-2xl font-semibold tracking-tight">{{ t('tags.标签管理_dn1dss') }}</h1>
        <p class="text-ink-500">{{ t('tags.管理各内_2f5syy') }} · 共 {{ total }} 个标签</p>
      </div>
      <div class="flex gap-2">
        <input v-model="search" class="input w-full sm:w-52" placeholder="搜索标签名称 / Slug" />
        <select v-model="selectedSiteId" class="input w-full sm:w-36" @change="onSiteChange">
          <option value="">全部站点</option>
          <option v-for="s in sites" :key="s.id" :value="String(s.id)">{{ s.name }}</option>
        </select>
        <select v-model="selectedCtKey" class="input w-full sm:w-40" @change="onCtChange">
          <option value="">全部内容类型</option>
          <option v-for="ct in contentTypes" :key="ct.key" :value="ct.key">{{ ct.name }}</option>
        </select>
        <button class="btn-primary" @click="openCreate">{{ t('tags.text_y2of06') }}</button>
      </div>
    </div>

    <div v-if="loading" class="card text-ink-500">{{ t('usersList.加载中_b0k5km') }}</div>
    <div v-else-if="tags.length === 0" class="card text-center text-ink-400 py-12">
      {{ search ? '没有匹配的标签' : t('tags.暂无标签点击新建标签创建第一个') }}
    </div>
    <div v-else class="flex flex-wrap gap-2">
      <div
        v-for="tag in tags"
        :key="tag.id"
        class="card flex items-center gap-2 py-2 px-3 hover:shadow-md transition-shadow"
      >
        <span class="w-3 h-3 rounded-full shrink-0" :style="{ backgroundColor: tag.color || '#6b7280' }"></span>
        <span class="font-medium">{{ tag.name }}</span>
        <code class="text-xs text-ink-400">{{ tag.slug }}</code>
        <code v-if="tag.url_pattern" class="text-xs text-green-700">{{ tag.url_pattern }}</code>
        <div class="flex gap-1 ml-2">
          <button class="text-ink-400 hover:text-ink-600 text-xs" @click="openEdit(tag)">&#9998;</button>
          <button class="text-ink-400 hover:text-red-600 text-xs" @click="remove(tag)">&times;</button>
        </div>
      </div>
    </div>

    <div v-if="totalPages > 1" class="mt-4 flex items-center gap-2 text-sm">
      <button class="btn-ghost" :disabled="page <= 1" @click="onPageChange(page - 1)">上一页</button>
      <span>{{ page }} / {{ totalPages }} · 共 {{ total }} 条</span>
      <button class="btn-ghost" :disabled="page >= totalPages" @click="onPageChange(page + 1)">下一页</button>
    </div>

    <!-- Modal -->
    <div v-if="showModal" class="fixed inset-0 bg-black/40 flex items-center justify-center z-50" @click.self="showModal = false">
      <div class="bg-white rounded-lg shadow-xl w-full max-w-md p-6">
        <h2 class="text-lg font-semibold mb-4">{{ editing ? $t('tags.编辑标签_gml5g2') : $t('tags.新建标签_d85929') }}</h2>
        <div class="space-y-3">
          <div v-if="!editing">
            <label class="block text-sm font-medium mb-1">内容类型</label>
            <select v-model="form.content_type_key" class="input">
              <option v-for="ct in contentTypes" :key="ct.key" :value="ct.key">{{ ct.name }}</option>
            </select>
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('tags.名称_eyrn') }}</label>
            <input v-model="form.name" class="input" :placeholder="t('tags.标签名称_dmuom2')" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">Slug</label>
            <input v-model="form.slug" class="input" placeholder="tag-slug" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">{{ t("tags.标签页地_ul7b8q") }}</label>
            <UrlPatternInput
              v-model="form.url_pattern"
              :vars="TAG_RULE_VARS"
              :presets="TAG_RULE_PRESETS"
              placeholder="留空 = 用站点默认，例如 tag/{slug}/"
            />
            <p class="text-xs text-ink-500 mt-1">
              {{ t("tags.决定这个_l1h4u2") }}
            </p>
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('tags.颜色_qo9i') }}</label>
            <div class="flex flex-wrap gap-2 mb-2">
              <button
                v-for="c in COLORS"
                :key="c"
                class="w-6 h-6 rounded-full border-2 transition-transform"
                :class="form.color === c ? 'border-ink-800 scale-110' : 'border-transparent hover:scale-105'"
                :style="{ backgroundColor: c }"
                @click="form.color = c"
              ></button>
            </div>
            <input v-model="form.color" type="color" class="input h-10 p-1 w-full" />
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button class="btn-ghost" @click="showModal = false">{{ t('usersList.取消_ev02') }}</button>
          <button class="btn-primary" :disabled="saving" @click="save">{{ saving ? $t('tags.保存中_agdrec') : $t('tags.保存_e32z') }}</button>
        </div>
      </div>
    </div>
  </div>
</template>
