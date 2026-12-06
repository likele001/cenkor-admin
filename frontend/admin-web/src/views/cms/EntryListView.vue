<script setup lang="ts">
import { useI18n } from 'vue-i18n'
const { t } = useI18n()
import { ref, onMounted, computed, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { api } from '@/lib/api'

interface Entry {
  id: number; content_type_id: number; slug: string | null
  title: string; content: Record<string, any>; custom_fields: Record<string, any>
  category_id: number | null; status: string; author_id: number | null
  published_at: string | null; sort: number; view_count: number
  is_top: boolean; is_recommended: boolean; public_url?: string
  /** 定时发布：UTC ISO；有值且未来 = 已通过审核、等排期 */
  scheduled_at?: string | null
  created_at: string; updated_at: string
  /** AI 来源标记：null=人工；draft/rewrite/translate=AI 产出 */
  ai_origin: string | null
  /** SEO 元信息：keywords / description 等 */
  seo?: Record<string, any> | null
}
interface ContentType { id: number; key: string; name: string; icon: string | null; supports_category: boolean; supports_tags: boolean }
interface Category { id: number; name: string; slug: string; parent_id: number | null }
interface Tag { id: number; name: string; slug: string; color: string | null }

const router = useRouter()
const route = useRoute()
const contentTypes = ref<ContentType[]>([])
const selectedCtKey = ref('')
const categories = ref<Category[]>([])
const tags = ref<Tag[]>([])
const entries = ref<Entry[]>([])
const total = ref(0)
const loading = ref(true)
const search = ref('')
const statusFilter = ref('')
const categoryFilter = ref<number | null>(null)
const aiFilter = ref<'ai' | 'human' | ''>('')
const page = ref(1)
const pageSize = 20
const selected = ref<number[]>([])

const selectedCt = computed(() => contentTypes.value.find(c => c.key === selectedCtKey.value))

async function loadContentTypes() {
  const { data } = await api.get('/api/v1/cms/content-types')
  contentTypes.value = data.items
  // 默认「全部类型」：仅当 URL 带 ct 参数时才预选
  if (data.items.length && !selectedCtKey.value && route.query.ct) {
    selectedCtKey.value = route.query.ct as string
  }
}

async function loadCategories() {
  // 全部类型时拉全量分类；选中类型时按类型过滤
  if (selectedCtKey.value && !selectedCt.value?.supports_category) {
    categories.value = []
    return
  }
  const qs = selectedCtKey.value ? `?content_type_key=${selectedCtKey.value}` : ''
  const { data } = await api.get(`/api/v1/cms/categories${qs}`)
  categories.value = data.items || []
}

async function loadTags() {
  if (selectedCtKey.value && !selectedCt.value?.supports_tags) {
    tags.value = []
    return
  }
  const qs = selectedCtKey.value ? `?content_type_key=${selectedCtKey.value}` : ''
  const { data } = await api.get(`/api/v1/cms/tags${qs}`)
  tags.value = data.items || []
}

async function loadEntries() {
  loading.value = true
  try {
    const params = new URLSearchParams({
      page: String(page.value),
      page_size: String(pageSize),
    })
    // 不选类型 = 跨类型列全部
    if (selectedCtKey.value) params.set('content_type_key', selectedCtKey.value)
    if (search.value) params.set('search', search.value)
    if (statusFilter.value) params.set('status', statusFilter.value)
    if (categoryFilter.value) params.set('category_id', String(categoryFilter.value))
    if (aiFilter.value) params.set('ai_origin', aiFilter.value)
    const { data } = await api.get(`/api/v1/cms/entries?${params}`)
    entries.value = data.items || []
    total.value = data.total || 0
    selected.value = []
  } finally { loading.value = false }
}

async function onCtChange() {
  page.value = 1
  categoryFilter.value = null
  await loadCategories()
  await loadTags()
  await loadEntries()
}

function onSearch() {
  page.value = 1
  loadEntries()
}

function onStatusChange() {
  page.value = 1
  loadEntries()
}

function onPageChange(p: number) {
  page.value = p
  loadEntries()
}

function newEntry(mode: 'ai' | 'manual' = 'ai') {
  const ct = selectedCtKey.value || contentTypes.value[0]?.key || ''
  router.push({
    name: 'cms-entry-new',
    query: mode === 'manual' ? { ct, manual: '1' } : { ct, ai: '1' },
  })
}

function editEntry(e: Entry) {
  router.push({ name: 'cms-entry-edit', params: { id: e.id }, query: { ct: selectedCtKey.value } })
}

/** 列表缩略图：优先 OG 图，其次正文封面图 */
function coverOf(e: Entry): string {
  const seo = (e.seo || {}) as Record<string, any>
  const content = (e.content || {}) as Record<string, any>
  return seo.og_image || content.cover_image || ''
}

// ---- 发布工作流（M2·P1 2.4）----
async function submitReview(e: Entry) {
  await api.post(`/api/v1/cms/entries/${e.id}/submit-review`)
  await loadEntries()
}
async function reviewEntry(e: Entry, action: 'approve' | 'reject') {
  if (action === 'reject' && !window.confirm(t("entryList.驳回后内_1woet4"))) return
  await api.post(`/api/v1/cms/entries/${e.id}/review`, { action })
  await loadEntries()
}
/** AI 来源徽章 */
const AI_META: Record<string, { label: string; cls: string }> = {
  draft: { label: 'AI 起草', cls: 'bg-violet-50 text-violet-700 border border-violet-200' },
  rewrite: { label: 'AI 改写', cls: 'bg-sky-50 text-sky-700 border border-sky-200' },
  translate: { label: 'AI 翻译', cls: 'bg-teal-50 text-teal-700 border border-teal-200' },
}

/** 排期展示：库里存的是 UTC，列表必须按本地时区显示，否则差 8 小时。 */
function fmtSchedule(iso?: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/** 通用时间展示：本地时区 MM-DD HH:mm */
function fmtTime(iso?: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/** 类型名：跨类型列表时按 content_type_id 反查 */
function ctName(id: number): string {
  const ct = contentTypes.value.find(c => c.id === id)
  return ct ? `${ct.icon || ''} ${ct.name}`.trim() : `#${id}`
}

/** 来源列：采集来源 > AI 产出 > 人工 */
function sourceMeta(e: Entry): { text: string; cls: string; title: string } {
  const cf: any = e.custom_fields || {}
  const collect = cf.collect || {}
  if (collect.source_name) {
    return { text: `采集 · ${collect.source_name}`, cls: 'bg-amber-50 text-amber-700 border border-amber-200', title: collect.source_url || t("entryList.采集来源_j0ibca") }
  }
  if (e.ai_origin && AI_META[e.ai_origin]) {
    return { text: AI_META[e.ai_origin].label, cls: AI_META[e.ai_origin].cls, title: t("entryList.text_1j31a0") }
  }
  if (e.ai_origin) {
    return { text: `AI · ${e.ai_origin}`, cls: 'bg-violet-50 text-violet-700 border border-violet-200', title: t("entryList.text_11mcw9") }
  }
  return { text: '人工', cls: 'bg-ink-100 text-ink-500', title: e.author_id ? `作者 ID ${e.author_id}` : '人工创建' }
}

function clickSource(e: Entry) {
  const sm = sourceMeta(e)
  if (sm.title.includes('筛选')) {
    aiFilter.value = aiFilter.value === 'ai' ? '' : 'ai'
    onStatusChange()
  }
}

/** 关键词：seo.keywords 数组或逗号分隔字符串 */
function kwList(e: Entry): string[] {
  const seo: any = e.seo || {}
  const kw = seo.keywords ?? seo.keyword
  if (Array.isArray(kw)) return kw.filter(Boolean).map(String)
  if (typeof kw === 'string' && kw.trim()) return kw.split(/[,，\s]+/).filter(Boolean)
  return []
}

/** 权重内联编辑：change 即保存，失败回滚显示 */
async function saveSort(e: Entry, ev: Event) {
  const input = ev.target as HTMLInputElement
  const v = Number(input.value) || 0
  if (v === e.sort) return
  try {
    await api.put(`/api/v1/cms/entries/${e.id}`, { sort: v })
    e.sort = v
  } catch (err: any) {
    alert(err?.response?.data?.detail || t("entryList.权重保存_r4m5ax"))
    input.value = String(e.sort)
  }
}

const STATUS_META: Record<string, { label: string; cls: string }> = {
  draft: { label: '草稿', cls: 'bg-yellow-50 text-yellow-700' },
  published: { label: '已发布', cls: 'bg-green-50 text-green-700' },
  archived: { label: '已归档', cls: 'bg-ink-100 text-ink-500' },
  pending_review: { label: '待审核', cls: 'bg-blue-50 text-blue-700' },
  approved: { label: '已通过', cls: 'bg-purple-50 text-purple-700' },
}

async function batchAction(action: 'delete' | 'publish' | 'draft' | 'archive' | 'top' | 'untop' | 'recommend' | 'unrecommend') {
  if (!selected.value.length) return
  const statusMap: Record<string, string> = { publish: 'published', draft: 'draft', archive: 'archived' }
  const flagMap: Record<string, Record<string, boolean>> = {
    top: { is_top: true }, untop: { is_top: false },
    recommend: { is_recommended: true }, unrecommend: { is_recommended: false },
  }
  try {
    if (action === 'delete') {
      if (!confirm(`确定删除选中的 ${selected.value.length} 条内容吗？`)) return
      await api.post('/api/v1/cms/entries/batch-delete', { ids: selected.value })
    } else if (flagMap[action]) {
      await api.post('/api/v1/cms/entries/batch-status', { ids: selected.value, ...flagMap[action] })
    } else {
      await api.post('/api/v1/cms/entries/batch-status', { ids: selected.value, status: statusMap[action] })
    }
    await loadEntries()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t("entryList.操作失败"))
  }
}

/** 单条切换置顶 / 推荐 */
async function toggleFlag(e: Entry, key: 'is_top' | 'is_recommended') {
  const next = !e[key]
  try {
    await api.patch(`/api/v1/cms/entries/${e.id}`, { [key]: next })
    e[key] = next
  } catch (err: any) {
    alert(err?.response?.data?.detail || t("entryList.操作失败"))
  }
}

function toggleSelect(id: number) {
  const idx = selected.value.indexOf(id)
  if (idx >= 0) selected.value.splice(idx, 1)
  else selected.value.push(id)
}

function toggleSelectAll() {
  if (selected.value.length === entries.value.length) selected.value = []
  else selected.value = entries.value.map(e => e.id)
}

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))

onMounted(async () => {
  // 从 URL 参数读取 content_type_key；不带则默认「全部类型」
  if (route.query.ct) {
    selectedCtKey.value = route.query.ct as string
  }
  await loadContentTypes()
  await loadCategories()
  await loadTags()
  await loadEntries()
})
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-4">
      <div>
        <h1 class="text-2xl font-semibold tracking-tight">{{ t('entryList.通用内容_invaua') }}</h1>
        <p class="text-ink-500">{{ t('entryList.管理各内_1vsukx') }}</p>
      </div>
      <div class="flex gap-2">
        <select v-model="selectedCtKey" class="input w-full sm:w-40" @change="onCtChange">
          <option value="">{{ t("entryList.全部类型_avglbk") }}</option>
          <option v-for="ct in contentTypes" :key="ct.key" :value="ct.key">{{ ct.icon }} {{ ct.name }}</option>
        </select>
        <button class="btn-ghost" @click="newEntry('manual')">{{ t('entryList.text_y2oa4s') }}</button>
        <button class="btn-primary" @click="newEntry('ai')">✨ {{ t('entryList.aiDraftNew') }}</button>
      </div>
    </div>

    <!-- Filters -->
    <div class="card mb-4 flex flex-wrap gap-3 items-center">
      <input v-model="search" type="text" class="input w-full sm:w-60" :placeholder="t('entryList.按标题搜_1z0o89')" @keyup.enter="onSearch" />
      <select v-if="(!selectedCtKey || selectedCt?.supports_category) && categories.length" v-model.number="categoryFilter" class="input w-full sm:w-40" @change="onStatusChange">
        <option :value="null">{{ t('entryList.全部分类_av9kmt') }}</option>
        <option v-for="c in categories" :key="c.id" :value="c.id">{{ c.name }}</option>
      </select>
      <select v-model="aiFilter" class="input w-full sm:w-32" @change="onStatusChange">
        <option value="">{{ t("entryList.全部来源_avd4qz") }}</option>
        <option value="ai">{{ t("entryList.text_11fq5n") }}</option>
        <option value="human">{{ t("entryList.人工创建_abmewa") }}</option>
      </select>
      <select v-model="statusFilter" class="input w-full sm:w-32" @change="onStatusChange">
        <option value="">{{ t('portalUsersList.全部状态_avez63') }}</option>
        <option value="draft">{{ t('productEdit.草稿_n02e') }}</option>
        <option value="pending_review">{{ t("entryList.待审核_eftvg") }}</option>
        <option value="approved">{{ t("entryList.已通过_ego67") }}</option>
        <option value="published">{{ t('productEdit.已发布_e656s') }}</option>
        <option value="archived">{{ t('productEdit.已归档_e85oj') }}</option>
      </select>
      <button class="btn-ghost" @click="onSearch">{{ t('portalUsersList.搜索_hpqe') }}</button>
      <span class="text-ink-400 text-sm ml-auto">{{ $t('entryList.共_g35') }} {{ total }} {{ $t('entryList.条_kf5') }}</span>
    </div>

    <!-- Batch actions：常驻显示，未选中时置灰，避免用户以为没有批量功能 -->
    <div class="mb-2 p-2 bg-ink-50 rounded flex flex-wrap items-center gap-2 text-sm">
      <span class="text-ink-500">已选 {{ selected.length }} 条</span>
      <button class="btn-ghost text-xs" :disabled="!selected.length" @click="batchAction('publish')">{{ t('entryList.发布_erte') }}</button>
      <button class="btn-ghost text-xs" :disabled="!selected.length" @click="batchAction('draft')">{{ t('entryList.转草稿_ln9fm') }}</button>
      <button class="btn-ghost text-xs" :disabled="!selected.length" @click="batchAction('archive')">{{ t('entryList.归档_gsb5') }}</button>
      <span class="text-ink-300">|</span>
      <button class="btn-ghost text-xs" :disabled="!selected.length" @click="batchAction('top')">置顶</button>
      <button class="btn-ghost text-xs" :disabled="!selected.length" @click="batchAction('untop')">取消置顶</button>
      <button class="btn-ghost text-xs" :disabled="!selected.length" @click="batchAction('recommend')">推荐</button>
      <button class="btn-ghost text-xs" :disabled="!selected.length" @click="batchAction('unrecommend')">取消推荐</button>
      <button class="btn-ghost text-xs text-red-600" :disabled="!selected.length" @click="batchAction('delete')">{{ t('usersList.删除_eslg') }}</button>
      <button v-if="selected.length" class="btn-ghost text-xs ml-auto" @click="selected = []">{{ t('entryList.取消选择_b1em0i') }}</button>
    </div>

    <!-- Table -->
    <div v-if="loading" class="card text-ink-500">{{ t('usersList.加载中_b0k5km') }}</div>
    <div v-else-if="entries.length === 0" class="card text-center text-ink-400 py-12">
      {{ t('entryList.暂无内容点击新建条目创建第一个') }}
    </div>
    <div v-else class="card overflow-x-auto">
      <table class="w-full text-sm">
        <thead class="text-left text-ink-500 border-b">
          <tr>
            <th class="py-2 px-2 w-8">
              <input type="checkbox" :checked="selected.length === entries.length" @change="toggleSelectAll" />
            </th>
            <th class="py-2 px-2 w-12">ID</th>
            <th class="py-2 px-2">{{ t('newsList.标题_ij5d') }}</th>
            <th class="py-2 px-2">{{ t("entryList.type") }}</th>
            <th class="py-2 px-2">{{ t('entryList.分类_emut') }}</th>
            <th class="py-2 px-2">{{ t('usersList.状态_k1e3') }}</th>
            <th class="py-2 px-2 whitespace-nowrap">运营位</th>
            <th class="py-2 px-2" :title="t('entryList.数值越小_1ooqwg')">{{ t("entryList.权重_id4a") }}</th>
            <th class="py-2 px-2">{{ t('entryList.浏览_jck9') }}</th>
            <th class="py-2 px-2">{{ t("entryList.来源_i6yz") }}</th>
            <th class="py-2 px-2">{{ t("entryList.关键词_cnmdu") }}</th>
            <th class="py-2 px-2">{{ t("entryList.发布时间_ayuphs") }}</th>
            <th class="py-2 px-2">{{ t('entryList.更新时间_devbay') }}</th>
            <th class="py-2 px-2 w-20">{{ t('usersList.操作_hkxb') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="e in entries" :key="e.id" class="border-b hover:bg-ink-50">
            <td class="py-2 px-2">
              <input type="checkbox" :checked="selected.includes(e.id)" @change="toggleSelect(e.id)" />
            </td>
            <td class="py-2 px-2 text-ink-400 text-xs">{{ e.id }}</td>
            <td class="py-2 px-2 max-w-[320px]">
              <div class="flex items-start gap-2">
                <img
                  v-if="coverOf(e)"
                  :src="coverOf(e)"
                  class="w-9 h-9 rounded object-cover border border-ink-200 shrink-0"
                  loading="lazy"
                  alt=""
                />
                <div class="min-w-0">
                  <a
                    v-if="e.public_url && e.status === 'published'"
                    :href="e.public_url"
                    target="_blank"
                    rel="noopener"
                    class="text-blue-600 hover:underline"
                    title="打开前台文章页"
                  >{{ e.title }}</a>
                  <span v-else class="font-medium">{{ e.title }}</span>
                  <div class="mt-0.5 flex items-center gap-2">
                    <a
                      v-if="e.public_url && e.status === 'published'"
                      :href="e.public_url"
                      target="_blank"
                      rel="noopener"
                      class="text-[11px] text-ink-400 hover:text-blue-600 truncate max-w-[200px]"
                    >{{ e.public_url }}</a>
                    <code v-else-if="e.slug" class="text-xs text-ink-400">{{ e.slug }}</code>
                    <button class="text-xs text-blue-600 hover:underline shrink-0" @click="editEntry(e)">修改</button>
                  </div>
                </div>
              </div>
            </td>
            <td class="py-2 px-2 text-ink-500 whitespace-nowrap">{{ ctName(e.content_type_id) }}</td>
            <td class="py-2 px-2 text-ink-500">
              {{ e.category_id ? categories.find(c => c.id === e.category_id)?.name || `#${e.category_id}` : '—' }}
            </td>
            <td class="py-2 px-2">
              <span
                class="text-xs px-1.5 py-0.5 rounded whitespace-nowrap"
                :class="STATUS_META[e.status]?.cls || 'bg-ink-100 text-ink-500'"
              >{{ STATUS_META[e.status]?.label || e.status }}</span>
              <!-- 审核通过但排期在未来：让审核的人一眼看到「不是没生效，是等到点才发」 -->
              <div v-if="e.status === 'approved' && e.scheduled_at" class="mt-0.5 text-[11px] text-ink-400 whitespace-nowrap">
                ⏰ {{ fmtSchedule(e.scheduled_at) }} {{ $t('entryList.自动发布_gqenyo') }}
              </div>
            </td>
            <td class="py-2 px-2 whitespace-nowrap">
              <button
                class="text-xs px-1.5 py-0.5 rounded mr-1 border"
                :class="e.is_top ? 'bg-red-600 text-white border-red-600' : 'text-ink-400 border-ink-200 hover:border-red-300 hover:text-red-600'"
                :title="e.is_top ? '点击取消置顶' : '点击置顶'"
                @click="toggleFlag(e, 'is_top')"
              >置顶</button>
              <button
                class="text-xs px-1.5 py-0.5 rounded border"
                :class="e.is_recommended ? 'bg-emerald-600 text-white border-emerald-600' : 'text-ink-400 border-ink-200 hover:border-emerald-300 hover:text-emerald-700'"
                :title="e.is_recommended ? '点击取消推荐' : '点击设为推荐'"
                @click="toggleFlag(e, 'is_recommended')"
              >推荐</button>
            </td>
            <td class="py-2 px-2">
              <input
                type="number"
                class="input w-16 px-1.5 py-0.5 text-xs"
                :value="e.sort"
                :title="t('entryList.权重_18pvjx')"
                @change="saveSort(e, $event)"
              />
            </td>
            <td class="py-2 px-2 text-ink-500">{{ e.view_count }}</td>
            <td class="py-2 px-2">
              <span
                class="text-xs px-1.5 py-0.5 rounded whitespace-nowrap cursor-pointer"
                :class="sourceMeta(e).cls"
                :title="sourceMeta(e).title"
                @click="clickSource(e)"
              >{{ sourceMeta(e).text }}</span>
            </td>
            <td class="py-2 px-2 max-w-[140px]">
              <template v-if="kwList(e).length">
                <span class="text-xs text-ink-500">{{ kwList(e).slice(0, 2).join('、') }}</span>
                <span v-if="kwList(e).length > 2" class="text-xs text-ink-400" :title="kwList(e).join('、')">+{{ kwList(e).length - 2 }}</span>
              </template>
              <span v-else class="text-ink-300">—</span>
            </td>
            <td class="py-2 px-2 text-ink-500 text-xs whitespace-nowrap">{{ fmtTime(e.published_at) }}</td>
            <td class="py-2 px-2 text-ink-500 text-xs whitespace-nowrap">{{ fmtTime(e.updated_at) }}</td>
            <td class="py-2 px-2 whitespace-nowrap">
              <button v-if="e.status === 'draft' || e.status === 'approved'" class="text-purple-600 text-xs" @click="submitReview(e)">{{ t("entryList.提交审核_cx6emj") }}</button>
              <button v-if="e.status === 'pending_review'" class="text-green-600 text-xs ml-2" @click="reviewEntry(e, 'approve')">{{ t("entryList.通过_past") }}</button>
              <button v-if="e.status === 'pending_review'" class="text-red-500 text-xs ml-2" @click="reviewEntry(e, 'reject')">{{ t("entryList.驳回_qqx7") }}</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- Pagination -->
    <div v-if="totalPages > 1" class="mt-4 flex items-center gap-2 text-sm">
      <button class="btn-ghost" :disabled="page <= 1" @click="onPageChange(page - 1)">{{ t('portalUsersList.上一页_btlof') }}</button>
      <span>{{ page }} / {{ totalPages }}</span>
      <button class="btn-ghost" :disabled="page >= totalPages" @click="onPageChange(page + 1)">{{ t("entryList.下一页_btmf4") }}</button>
    </div>
  </div>
</template>
