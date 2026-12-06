<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import RichTextEditor from '@/components/RichTextEditor.vue'
const { t } = useI18n()
import { ref, onMounted, computed, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '@/lib/api'
import { useAuthStore } from '@/stores/auth'
import DynamicFieldRenderer from '@/components/cms/DynamicFieldRenderer.vue'
import AiRewriteDialog from '@/components/cms/AiRewriteDialog.vue'
import EntryAiPanel from '@/components/cms/EntryAiPanel.vue'
import VersionDiffDialog from '@/components/cms/VersionDiffDialog.vue'
import FactCheckDialog from '@/components/cms/FactCheckDialog.vue'

interface FieldDef {
  id: number; field_key: string; label: string; field_type: string
  required: boolean; default_value: string | null
  options: Record<string, any> | null; validation: Record<string, any> | null
  group_id: number | null; sort: number; status: string
  field_options: { id: number; value: string; label: string; color: string | null; sort: number }[]
}
interface FieldGroup { id: number; key: string; label: string; sort: number; icon: string | null }
interface ContentType {
  id: number; key: string; name: string; icon: string | null
  supports_category: boolean; supports_tags: boolean
  translatable?: boolean
  field_groups: FieldGroup[]; field_definitions: FieldDef[]
}
interface Category { id: number; name: string; slug: string; parent_id: number | null }
interface Tag { id: number; name: string; slug: string; color: string | null }

const route = useRoute()
const router = useRouter()
const isNew = computed(() => !route.params.id)

const contentTypes = ref<ContentType[]>([])
const selectedCtKey = ref((route.query.ct as string) || '')
const ct = ref<ContentType | null>(null)
const categories = ref<Category[]>([])
const allTags = ref<Tag[]>([])
const entry = ref<any>(null)
const entrySiteId = ref<number | null>(null)
const form = ref({
  title: (route.query.title as string) || '', slug: '', content: {} as Record<string, any>,
  custom_fields: {} as Record<string, any>,
  category_id: null as number | null, status: 'draft', sort: 0,
  is_top: false, is_recommended: false,
  tag_ids: [] as number[],
  // 发布时间：datetime-local 的字符串，保存时转成带时区的 ISO
  published_at: '',
  // SEO 元信息（摘要/关键词/OG/JSON-LD 类型），随条目一起保存
  seo: {} as Record<string, any>,
  // 定时发布时间：datetime-local 的字符串，保存时转成带时区的 ISO
  scheduled_at: '',
  // 自定义固定地址：填了就用它，不再跟规则走（优先级最高）
  url_path: '',
})

// 规范地址实时预览：按当前规则算出这条内容最终会以什么地址对外
const resolvedUrl = ref('')
const resolvedRuleUrl = ref('')
const resolvingUrl = ref(false)

// 分发渠道选择弹窗
const showPublish = ref(false)
const publishChannels = ref<{ key: string; name: string; enabled: boolean }[]>([])
const publishPicked = ref<string[]>([])
const publishing = ref(false)
const publishResults = ref<{ channel: string; ok: boolean; error: string | null; external_url: string | null; payload?: Record<string, any> }[]>([])

const activeGroup = ref<number | null>(null)
const saving = ref(false)
const error = ref('')

// ---- M1·P0 多语言 i18n ----
const languages = ref<{ code: string; name: string; flag: string | null; is_default: boolean }[]>([])
const drafts = ref<Record<string, any>>({})       // lang -> 翻译草稿 {title,slug,content,custom_fields}
const activeLang = ref<'default' | string>('default') // 'default' 表示主语言
const canI18n = computed(() => !!ct.value?.translatable && languages.value.length > 0)

// 当前激活语言的编辑对象：主语言用 form，其它语言用草稿
const activeForm = computed(() => {
  if (activeLang.value === 'default') return form.value
  if (!drafts.value[activeLang.value]) {
    drafts.value[activeLang.value] = { title: '', slug: '', content: {}, custom_fields: {} }
  }
  return drafts.value[activeLang.value]
})

// ---- M1·P0 版本控制 ----
const versions = ref<any[]>([])
const previewVersion = ref<any>(null)
const showVersionPreview = ref(false)

// 版本对比：diffTo 为空则由弹层自己选「最新 vs 上一版」
const diffOpen = ref(false)
const diffTo = ref<number | null>(null)

// 事实核验：只对已保存的内容跑，草稿没落库时按钮不出现
const factCheckOpen = ref(false)

function openDiff(toVersion?: number) {
  diffTo.value = toVersion ?? null
  diffOpen.value = true
}

async function loadLanguages() {
  try {
    const { data } = await api.get('/api/v1/cms/languages')
    languages.value = data.items || []
  } catch { languages.value = [] }
}

async function loadTranslations(id: number) {
  const { data } = await api.get(`/api/v1/cms/entries/${id}/translations`)
  for (const tr of data.items || []) {
    drafts.value[tr.lang] = tr.field_values || {}
  }
}

async function loadVersions(id: number) {
  try {
    const { data } = await api.get(`/api/v1/cms/entries/${id}/versions`)
    versions.value = data.items || []
  } catch { versions.value = [] }
}

async function previewVersionFn(v: any) {
  const { data } = await api.get(`/api/v1/cms/entries/${route.params.id}/versions/${v.version}`)
  previewVersion.value = data.data || {}
  showVersionPreview.value = true
}

async function restoreVersion(v: any) {
  if (!window.confirm(`确认回滚到 v${v.version}？回滚前当前内容会自动保存为新快照。`)) return
  await api.post(`/api/v1/cms/entries/${route.params.id}/restore/${v.version}`)
  await loadEntryDetail(Number(route.params.id))
  await loadVersions(Number(route.params.id))
  error.value = ''
}

// ---- AI 内嵌（标题/正文改写 + 侧栏助手） ----
// 只改表单，保存才落库；模型不直接写内容，人要过一眼。
const rewriteTarget = ref<'title' | 'content' | null>(null)
const rewriteOpen = computed({
  get: () => rewriteTarget.value !== null,
  set: (v: boolean) => {
    if (!v) rewriteTarget.value = null
  },
})
const rewriteValue = computed(() => {
  if (rewriteTarget.value === 'title') return activeForm.value.title || ''
  if (rewriteTarget.value === 'content') return activeForm.value.content?.text || ''
  return ''
})
const rewriteTitle = computed(() =>
  rewriteTarget.value === 'content' ? 'AI 改写正文' : 'AI 改写标题',
)
// 正文纯文本：给摘要与 SEO 当输入，避免把 HTML 标签喂给模型
const bodyText = computed(() => {
  const html = activeForm.value.content?.text || ''
  if (!html) return ''
  const el = document.createElement('div')
  el.innerHTML = html
  return (el.textContent || '').replace(/\s+/g, ' ').trim()
})
// 内容类型里有「摘要」类字段就填它，没有就让用户自己贴
const summaryFieldKey = computed(() => {
  const fields = ct.value?.field_definitions || []
  const hit = fields.find(
    (f) => /^(summary|excerpt|digest|abstract|description)$/i.test(f.field_key) || /摘要|简介|导语/.test(f.label),
  )
  return hit?.field_key || null
})

// 摘要：有独立摘要字段就写它，否则落到 seo.description
const summaryText = computed({
  get: () =>
    summaryFieldKey.value
      ? (form.value.custom_fields?.[summaryFieldKey.value] || '')
      : (form.value.seo?.description || ''),
  set: (v: string) => {
    if (summaryFieldKey.value) form.value.custom_fields[summaryFieldKey.value] = v
    else form.value.seo = { ...(form.value.seo || {}), description: v }
  },
})

// 关键词：seo.keywords 数组 <-> 逗号分隔文本
const keywordsText = computed({
  get: () => (form.value.seo?.keywords || []).join(', '),
  set: (v: string) => {
    form.value.seo = {
      ...(form.value.seo || {}),
      keywords: v.split(/[,，;；]/).map((s) => s.trim()).filter(Boolean),
    }
  },
})
const rewriteContext = computed(() => {
  const parts: string[] = []
  if (ct.value?.name) parts.push(`内容类型：${ct.value.name}`)
  if (activeForm.value.title && rewriteTarget.value === 'content') {
    parts.push(`当前标题：${activeForm.value.title}`)
  }
  // 拟标题/改标题时把正文一起给模型。只送一句标题过去的话，模型没有任何素材，
  // 很容易把原标题原样返回（「改写结果」和「修改前」一模一样）。
  if (rewriteTarget.value === 'title' && bodyText.value) {
    parts.push(`正文（拟标题的依据）：${bodyText.value.slice(0, 800)}`)
  }
  return parts.join('；')
})
const translatableLangs = computed(() =>
  languages.value.filter((l) => !l.is_default).map((l) => ({ code: l.code, name: l.name, flag: l.flag })),
)
const savedEntryId = computed(() => {
  const id = Number(route.params.id)
  return Number.isFinite(id) && id > 0 ? id : null
})

// ---- AI 起草（仅新建）：一句话 → 整篇草稿 → 落库为 draft → 进入编辑器 ----
// 起草结果统一交给服务端 create_entry_from_draft 落库，字段映射与校验只有后端一份，
// 前端不做二次映射，避免内容字段规则两处漂移。
const aiDraftOpen = ref(false)
const aiDraftBrief = ref('')
const aiDraftBusy = ref(false)
const aiDraftErr = ref('')
const aiDraftPreview = ref({ title: '', body: '' })
const authStore = useAuthStore()

function openAiDraft() {
  aiDraftBrief.value = ''
  aiDraftErr.value = ''
  aiDraftPreview.value = { title: '', body: '' }
  aiDraftOpen.value = true
}

async function runAiDraft() {
  const brief = aiDraftBrief.value.trim()
  if (!brief || !ct.value || aiDraftBusy.value) return
  aiDraftBusy.value = true
  aiDraftErr.value = ''
  aiDraftPreview.value = { title: '', body: '' }
  const base = import.meta.env.VITE_API_BASE_URL || ''
  try {
    const resp = await fetch(`${base}/api/v1/cms/ai/entries/draft/stream`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(authStore.token ? { Authorization: `Bearer ${authStore.token}` } : {}),
      },
      body: JSON.stringify({
        content_type_id: ct.value.id,
        brief,
        lang: activeLang.value === 'default' ? 'zh-CN' : activeLang.value,
      }),
    })
    if (!resp.ok || !resp.body) {
      let detail = `HTTP ${resp.status}`
      try {
        const j = await resp.json()
        detail = j.detail || detail
      } catch {
        /* 非 JSON 错误体 */
      }
      throw new Error(detail)
    }
    const reader = resp.body.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    let finalDraft: Record<string, any> | null = null
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      let idx: number
      while ((idx = buf.indexOf('\n\n')) >= 0) {
        const raw = buf.slice(0, idx)
        buf = buf.slice(idx + 2)
        let ev = 'message'
        let dataStr = ''
        for (const line of raw.split('\n')) {
          if (line.startsWith('event:')) ev = line.slice(6).trim()
          else if (line.startsWith('data:')) dataStr += line.slice(5).trim()
        }
        if (!dataStr) continue
        let data: any
        try {
          data = JSON.parse(dataStr)
        } catch {
          continue
        }
        if (ev === 'meta') {
          aiDraftPreview.value.title = data.title || aiDraftPreview.value.title
        } else if (ev === 'delta') {
          aiDraftPreview.value.body += data.t || ''
        } else if (ev === 'done') {
          finalDraft = data
        } else if (ev === 'error') {
          throw new Error(data.detail || 'AI 生成失败')
        }
      }
    }
    if (!finalDraft) throw new Error('未收到完整草稿')
    const { data: saved } = await api.post('/api/v1/cms/ai/entries/draft/save', finalDraft)
    aiDraftOpen.value = false
    // 整页跳转而非 router.replace：让编辑器重新挂载并按 id 拉取刚落库的草稿
    window.location.assign(`/cms/entries/${saved.entry_id}/edit`)
  } catch (e: any) {
    aiDraftErr.value = e?.message || 'AI 生成失败'
  } finally {
    aiDraftBusy.value = false
  }
}

const REWRITE_PRESETS = [
  { key: 'polish', label: '润色' },
  { key: 'shorten', label: '精简' },
  { key: 'expand', label: '扩写' },
  { key: 'formal', label: '正式' },
  { key: 'plain', label: '口语' },
  { key: 'custom', label: '自定义' },
]

const TITLE_PRESETS = [
  { key: 'title', label: '拟标题' },
  { key: 'polish', label: '润色' },
  { key: 'shorten', label: '缩短' },
  { key: 'formal', label: '正式' },
  { key: 'custom', label: '自定义' },
]

function applyRewrite(v: string) {
  const target = rewriteTarget.value
  if (!target) return
  if (target === 'title') activeForm.value.title = v
  else activeForm.value.content.text = v
  rewriteTarget.value = null
}

function applySummary(v: string) {
  if (summaryFieldKey.value) {
    form.value.custom_fields[summaryFieldKey.value] = v
    return
  }
  // 没有摘要字段时退化成正文导语，仍由用户保存决定
  const cur = activeForm.value.content?.text || ''
  const esc = v.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  activeForm.value.content.text = `<p>${esc}</p>${cur}`
}

function applySlug(v: string) {
  activeForm.value.slug = v
}

/** AI 生成的 SEO 建议回写到条目；保存时随 PATCH/POST 一起提交 */
function applySeo(v: Record<string, any>) {
  form.value.seo = { ...(form.value.seo || {}), ...v }
}

/** HTML 转义：AI 产出的锚文本/标题不能直接进正文（防存储型 XSS） */
function escHtml(s: string): string {
  return String(s || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

/**
 * 插入内链：追加到正文末尾的「相关阅读」段落。
 *
 * 为什么不插到光标处 —— 机器猜的插入点经常落在句子中间，读起来别扭，
 * 而且撤销麻烦。追加到末尾是内容运营最常见也最可控的做法，
 * 位置不满意用户自己拖一下就行。
 */
function applyLink(v: { anchorText: string; url: string; title: string }) {
  const cur = activeForm.value.content?.text || ''
  const anchor = escHtml(v.anchorText)
  const url = escHtml(v.url)
  const title = escHtml(v.title)
  const block = `<p><strong>相关阅读：</strong><a href="${url}" title="${title}" rel="noopener noreferrer" target="_blank">${anchor}</a></p>`
  // 已有「相关阅读」段落就并进去，避免每次插入都多一段
  const re = /<p><strong>相关阅读：<\/strong>(.*?)<\/p>/s
  if (re.test(cur)) {
    activeForm.value.content.text = cur.replace(
      re,
      (_m: string, inner: string) =>
        `<p><strong>相关阅读：</strong>${inner} · <a href="${url}" title="${title}" rel="noopener noreferrer" target="_blank">${anchor}</a></p>`,
    )
    return
  }
  activeForm.value.content.text = `${cur}${cur ? '\n' : ''}${block}`
}

async function onAiTranslated() {
  if (isNew.value) return
  await loadTranslations(Number(route.params.id))
}

// ---- M2·P1 发布工作流 ----
async function submitReview() {
  await api.post(`/api/v1/cms/entries/${route.params.id}/submit-review`, { comment: '提交审核' })
  await loadEntryDetail(Number(route.params.id))
}
async function reviewEntry(action: 'approve' | 'reject') {
  if (action === 'reject' && !window.confirm('驳回后内容将退回草稿，确认？')) return
  await api.post(`/api/v1/cms/entries/${route.params.id}/review`, { action, comment: action === 'approve' ? '审核通过' : '审核驳回' })
  await loadEntryDetail(Number(route.params.id))
}
// ---- M4·P3 staging 暂存预览 ----
async function previewEntry() {
  try {
    const { data } = await api.post(`/api/v1/cms/entries/${route.params.id}/preview`)
    window.open(data.url, '_blank')
  } catch (e: any) {
    alert(e?.response?.data?.detail || '生成预览失败')
  }
}

const visibleFields = computed(() => {
  if (!ct.value) return []
  if (activeGroup.value === null) return ct.value.field_definitions
  return ct.value.field_definitions.filter(f => f.group_id === activeGroup.value || f.group_id === null)
})

const groups = computed(() => {
  if (!ct.value) return []
  return [...ct.value.field_groups].sort((a, b) => a.sort - b.sort)
})

async function loadContentTypes() {
  // 列表接口已返回完整的 field_groups / field_definitions（含选项），
  // 没必要再逐个拉详情。原来那套 N+1 要发 6 个请求，跨境网络下就是十几秒白屏。
  // 这里不设默认类型——由 onMounted 决定：有条目就按条目类型，没有才取第一个。
  const { data } = await api.get('/api/v1/cms/content-types?page=1&page_size=200')
  contentTypes.value = (data.items || []).filter((c: any) => c.status !== 'archived')
}

/** 只取条目原始数据，不写表单（类型还没定之前没法补默认字段） */
async function fetchEntry(id: number): Promise<any | null> {
  try {
    const { data } = await api.get(`/api/v1/cms/entries/${id}`)
    return data
  } catch (e: any) {
    error.value = e?.response?.data?.detail || '条目加载失败'
    return null
  }
}

/** 把条目数据写进表单，用当前内容类型的字段定义补默认值 */
function applyEntry(data: any) {
  if (!data) return
  const defaults: Record<string, any> = {
    text: '', longtext: '', richtext: '', markdown: '', url: '', email: '', phone: '',
    image: '', file: '', select: '', color: '#000000', json: null,
    number: null, boolean: false, date: null, datetime: null,
    images: [], files: [], multiselect: [], repeater: [], relation: null,
  }
  const cf = { ...(data.custom_fields || {}) }
  if (ct.value) {
    for (const fd of ct.value.field_definitions) {
      if (!(fd.field_key in cf)) {
        cf[fd.field_key] = fd.default_value ?? defaults[fd.field_type] ?? ''
      }
    }
  }
  form.value = {
    title: data.title || '',
    slug: data.slug || '',
    content: data.content || {},
    custom_fields: cf,
    category_id: data.category_id,
    status: data.status || 'draft',
    sort: data.sort || 0,
    is_top: !!data.is_top,
    is_recommended: !!data.is_recommended,
    tag_ids: (data.tag_ids as number[]) || [],
    published_at: toLocalInput(data.published_at),
    seo: { ...(data.seo || {}) },
    scheduled_at: toLocalInput(data.scheduled_at),
    url_path: data.url_path || '',
  }
  entry.value = data
}

async function loadEntryDetail(id: number) {
  const data = await fetchEntry(id)
  entrySiteId.value = data?.site_id ?? null
  applyEntry(data)
}

async function loadCtAndOptions() {
  if (!selectedCtKey.value) return
  const found = contentTypes.value.find((c) => c.key === selectedCtKey.value)
  if (!found) {
    error.value = `内容类型 ${selectedCtKey.value} 不存在或已归档`
    return
  }
  ct.value = found

  // 分类与标签互不依赖，并行拉
  const [catRes, tagRes] = await Promise.all([
    api.get('/api/v1/cms/categories', { params: { content_type_key: selectedCtKey.value } }).catch(() => null),
    api.get('/api/v1/cms/tags', { params: { content_type_key: selectedCtKey.value } }).catch(() => null),
  ])
  categories.value = catRes?.data?.items || []
  allTags.value = tagRes?.data?.items || []

  // 初始化 custom_fields：确保所有字段 key 存在，方便 v-model 绑定
  const defaults: Record<string, any> = {
    text: '', longtext: '', richtext: '', markdown: '', url: '', email: '', phone: '',
    image: '', file: '', select: '', color: '#000000', json: null,
    number: null, boolean: false, date: null, datetime: null,
    images: [], files: [], multiselect: [], repeater: [], relation: null,
  }
  const cf = { ...form.value.custom_fields }
  for (const fd of ct.value.field_definitions) {
    if (!(fd.field_key in cf)) {
      cf[fd.field_key] = fd.default_value ?? defaults[fd.field_type] ?? ''
    }
  }
  form.value.custom_fields = cf

  if (groups.value.length) activeGroup.value = groups.value[0].id
}

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

function toLocalInput(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`
}

// datetime-local 给的是本地时间字符串，直接发后端会被当成 UTC，差 8 小时。
function toIso(local: string): string {
  const d = new Date(local)
  return Number.isNaN(d.getTime()) ? local : d.toISOString()
}

async function openPublish() {
  showPublish.value = true
  publishResults.value = []
  if (!publishChannels.value.length) {
    const { data } = await api.get('/api/v1/cms/ai/publish/channels')
    publishChannels.value = (data.items || []).map((c: any) => ({
      key: c.key, name: c.name, enabled: c.enabled,
    }))
    publishPicked.value = publishChannels.value.filter((c) => c.enabled).map((c) => c.key)
  }
}

function togglePublishChannel(key: string) {
  const i = publishPicked.value.indexOf(key)
  if (i >= 0) publishPicked.value.splice(i, 1)
  else publishPicked.value.push(key)
}

async function doPublish() {
  if (!entry.value?.id || !publishPicked.value.length) return
  publishing.value = true
  try {
    const { data } = await api.post(`/api/v1/cms/ai/entries/${entry.value.id}/publish`, {
      channels: publishPicked.value,
    })
    publishResults.value = data.results || []
  } catch (e: any) {
    publishResults.value = [{ channel: '—', ok: false, error: e?.message || '发布失败', external_url: null }]
  } finally {
    publishing.value = false
  }
}

/* ---- 复制到其他站点（MS3） ---- */
const copyOpen = ref(false)
const copySites = ref<{ id: number; name: string; key: string }[]>([])
const copyTarget = ref<number | null>(null)
const copyTranslate = ref(false)
const copyBusy = ref(false)
const copyErr = ref('')
const copyDone = ref('')

async function openCopyToSite() {
  copyOpen.value = true
  copyErr.value = ''
  copyDone.value = ''
  if (!copySites.value.length) {
    try {
      const { data } = await api.get('/api/v1/cms/sites')
      copySites.value = (data || [])
        .filter((s: any) => s.id !== entrySiteId.value)
        .map((s: any) => ({ id: s.id, name: s.name || s.key, key: s.key }))
      copyTarget.value = copySites.value[0]?.id ?? null
    } catch (e: any) {
      copyErr.value = e?.response?.data?.detail || '站点列表加载失败'
    }
  }
}

async function doCopyToSite() {
  if (!copyTarget.value) return
  copyBusy.value = true
  copyErr.value = ''
  copyDone.value = ''
  try {
    const body: Record<string, any> = { site_id: copyTarget.value, translate: copyTranslate.value }
    const langs = (drafts.value && Object.keys(drafts.value).length ? Object.keys(drafts.value) : [])
    if (copyTranslate.value && langs.length) body.langs = langs
    const { data } = await api.post(
      `/api/v1/cms/entries/${route.params.id}/copy-to-site`,
      body,
    )
    copyDone.value = `已复制为草稿 #${data.copied_id}（${data.entry.title}）`
  } catch (e: any) {
    const detail = e?.response?.data?.detail
    copyErr.value = typeof detail === 'string' ? detail : (e?.message || '复制失败')
  } finally {
    copyBusy.value = false
  }
}

async function save() {
  saving.value = true
  error.value = ''
  try {
    const payload: Record<string, any> = {
      title: form.value.title,
      slug: form.value.slug || null,
      content: form.value.content,
      custom_fields: form.value.custom_fields,
      category_id: form.value.category_id,
      status: form.value.status,
      sort: form.value.sort,
      is_top: form.value.is_top,
      is_recommended: form.value.is_recommended,
      tag_ids: form.value.tag_ids,
      scheduled_at: form.value.scheduled_at ? toIso(form.value.scheduled_at) : null,
      published_at: form.value.published_at ? toIso(form.value.published_at) : null,
      seo: Object.keys(form.value.seo || {}).length ? form.value.seo : null,
      url_path: form.value.url_path.trim() || null,
    }
    let savedId: number | null = null
    if (isNew.value) {
      const { data } = await api.post('/api/v1/cms/entries', {
        content_type_key: selectedCtKey.value,
        ...payload,
      })
      savedId = data.id
      router.replace({ name: 'cms-entry-edit', params: { id: data.id }, query: { ct: selectedCtKey.value } })
    } else {
      savedId = Number(route.params.id)
      await api.patch(`/api/v1/cms/entries/${route.params.id}`, payload)
    }

    // 多语言：保存各语言草稿（主语言以外）
    if (canI18n.value && savedId) {
      for (const lang of Object.keys(drafts.value)) {
        if (lang === 'default') continue
        const d = drafts.value[lang] || {}
        await api.put(`/api/v1/cms/entries/${savedId}/translations/${lang}`, {
          field_values: { title: d.title || '', slug: d.slug || '', content: d.content || {}, custom_fields: d.custom_fields || {} },
          status: form.value.status === 'published' ? 'published' : 'draft',
        })
      }
    }
    await router.push({ name: 'cms-entries' })
  } catch (e: any) {
    error.value = e?.response?.data?.detail || t("caseEdit.saveFailed")
  } finally { saving.value = false }
}

function toggleTag(tid: number) {
  const idx = form.value.tag_ids.indexOf(tid)
  if (idx >= 0) form.value.tag_ids.splice(idx, 1)
  else form.value.tag_ids.push(tid)
}

// 启动阶段会自己设一次 selectedCtKey，别让 watch 再跑一遍（会重复拉分类/标签）
let bootstrapping = true

watch(selectedCtKey, async () => {
  if (bootstrapping) return
  // 切换内容类型时重置多语言草稿
  drafts.value = {}
  activeLang.value = 'default'
  await loadCtAndOptions()
  // 新建模式下重置表单
  if (isNew.value) {
    form.value = {
      title: '', slug: '', content: {}, custom_fields: {},
      category_id: null, status: 'draft', sort: 0, tag_ids: [], published_at: '',
      is_top: false, is_recommended: false,
      seo: {},
      scheduled_at: '',
      url_path: '',
    }
    // 重新初始化 custom_fields（loadCtAndOptions 已加载 ct）
    if (ct.value) {
      const defaults: Record<string, any> = {
        text: '', longtext: '', richtext: '', markdown: '', url: '', email: '', phone: '',
        image: '', file: '', select: '', color: '#000000', json: null,
        number: null, boolean: false, date: null, datetime: null,
        images: [], files: [], multiselect: [], repeater: [], relation: null,
      }
      const cf: Record<string, any> = {}
      for (const fd of ct.value.field_definitions) {
        cf[fd.field_key] = fd.default_value ?? defaults[fd.field_type] ?? ''
      }
      form.value.custom_fields = cf
    }
  }
})

/** 按当前规则算出这条内容的规范地址（实时预览）。 */
async function resolveUrl() {
  if (!selectedCtKey.value) return
  resolvingUrl.value = true
  try {
    const { data } = await api.post('/api/v1/cms/url-rules/resolve', {
      kind: selectedCtKey.value,
      slug: form.value.slug || null,
      category_id: form.value.category_id,
      entry_id: route.params.id ? Number(route.params.id) : null,
      published: entry.value?.published_at || null,
      url_path: form.value.url_path || null,
    })
    resolvedUrl.value = data.url || ''
    resolvedRuleUrl.value = data.rule_url || ''
  } catch {
    resolvedUrl.value = ''
    resolvedRuleUrl.value = ''
  } finally {
    resolvingUrl.value = false
  }
}

// slug / 栏目 / 自定义路径任一变化都重算地址。
// 防抖是为了避免连续打字时每个字符都打一次接口。
let urlResolveTimer: ReturnType<typeof setTimeout> | null = null
watch(
  () => [form.value.slug, form.value.category_id, form.value.url_path],
  () => {
    if (urlResolveTimer) clearTimeout(urlResolveTimer)
    urlResolveTimer = setTimeout(resolveUrl, 400)
  },
)

onMounted(async () => {
  try {
    await loadLanguages()

    // 条目数据先拿到手（同时用于反查内容类型），类型定了之后才补默认字段
    const rawEntry = isNew.value ? null : await fetchEntry(Number(route.params.id))

    await loadContentTypes()

    // URL 没带 ?ct= 时（直接访问、刷新、从工作台跳来），用条目自己的类型；
    // 都没有才退回第一个类型。
    if (!selectedCtKey.value && rawEntry?.content_type_id) {
      const hit = contentTypes.value.find((c) => c.id === rawEntry.content_type_id)
      if (hit) selectedCtKey.value = hit.key
    }
    if (!selectedCtKey.value && contentTypes.value.length) {
      selectedCtKey.value = contentTypes.value[0].key
    }

    await loadCtAndOptions()
    if (rawEntry) applyEntry(rawEntry)

    // 从列表页「AI 起草新建」进入时直接弹出起草框；?manual=1 则跳过
    if (isNew.value && ct.value && route.query.ai === '1') {
      openAiDraft()
    }

    if (!isNew.value) {
      await loadTranslations(Number(route.params.id))
      await loadVersions(Number(route.params.id))
    }
  } catch (e: any) {
    // 初始化任何一步挂了都要让人看见原因，而不是永远转圈
    console.error('[cms.entry_edit.init_failed]', e)
    error.value = `页面初始化失败：${e?.message || e}`
  } finally {
    bootstrapping = false
  }
})
</script>

<template>
  <div>
    <div class="flex items-center justify-between gap-2 mb-6">
      <div class="flex items-center gap-2">
        <router-link to="/cms/entries" class="text-ink-400 hover:text-ink-600 text-sm">{{ t('fieldDefinitions.text_1aztzu') }}</router-link>
        <h1 class="text-2xl font-semibold tracking-tight">
          {{ isNew ? $t('entryEdit.新建_htfu') : $t('entryEdit.编辑_mekb') }} {{ ct?.icon }} {{ ct?.name || $t('entryEdit.内容_edas') }}
        </h1>
      </div>
      <button v-if="isNew && ct" class="btn-primary text-sm" @click="openAiDraft">
        ✨ {{ $t('entryEdit.AI起草_k2m9p') }}
      </button>
    </div>

    <div v-if="!ct" class="card text-ink-500">{{ t('usersList.加载中_b0k5km') }}</div>
    <div v-else class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
      <!-- Main column: dynamic fields -->
      <div class="col-span-2 space-y-4">
        <div class="card space-y-3">
          <!-- 多语言 Tab（内容类型开启翻译且存在≥1语言时显示） -->
          <div v-if="canI18n" class="flex flex-wrap items-center gap-1 mb-1 border-b pb-2">
            <button
              class="px-3 py-1 text-sm border-b-2"
              :class="activeLang === 'default' ? 'border-blue-500 text-blue-600 font-medium' : 'border-transparent text-ink-400'"
              @click="activeLang = 'default'"
            >{{ $t('entryEdit.text_jd2z4y') }}</button>
            <button
              v-for="l in languages"
              :key="l.code"
              class="px-3 py-1 text-sm border-b-2"
              :class="activeLang === l.code ? 'border-blue-500 text-blue-600 font-medium' : 'border-transparent text-ink-400'"
              @click="activeLang = l.code"
            >{{ l.flag || '🌍' }} {{ l.name }}<span v-if="l.is_default" class="text-xs text-ink-400 ml-1">{{ $t('entryEdit.text_omvg5') }}</span></button>
          </div>
          <div>
            <div class="flex items-center justify-between mb-1">
              <label class="text-sm font-medium">{{ t('newsList.标题_ij5d') }} <span class="text-red-500">*</span></label>
              <button
                type="button"
                class="text-xs text-violet-600 hover:text-violet-800 disabled:text-ink-300"
                :disabled="!activeForm.title?.trim()"
                :title="$t('entryEdit.用_126nso')"
                @click="rewriteTarget = 'title'"
              >✨ AI</button>
            </div>
            <input v-model="activeForm.title" type="text" class="input" :placeholder="t('newsList.标题_ij5d')" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('entryEdit.text_k755t5') }}</label>
            <input v-model="activeForm.slug" type="text" class="input" placeholder="url-friendly-key" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">{{ $t('entryEdit.自定义地_1lycwd') }}</label>
            <input
              v-model="form.url_path"
              type="text"
              class="input font-mono text-sm"
              :placeholder="$t('entryEdit.留空_1na2as')"
            />
            <p class="text-xs text-ink-500 mt-1">
              {{ $t('entryEdit.填了就以_18c386') }}
            </p>
            <div v-if="resolvedUrl" class="mt-2 text-xs">
              <div class="text-ink-500">
                {{ $t('entryEdit.最终地址_1rxipf') }}
                <code class="text-ink-800">{{ resolvedUrl }}</code>
              </div>
              <div v-if="form.url_path && resolvedRuleUrl && resolvedRuleUrl !== resolvedUrl" class="text-ink-500 mt-0.5">
                {{ $t('entryEdit.若不填自_rvsq5w') }}<code class="text-ink-700">{{ resolvedRuleUrl }}</code>
              </div>
            </div>
            <div v-else-if="resolvingUrl" class="mt-2 text-xs text-ink-400">{{ $t('entryEdit.计算中_i4h7vz') }}</div>
          </div>
          <div>
            <div class="flex items-center justify-between mb-1">
              <label class="text-sm font-medium">{{ t('entryEdit.内容_aduoyw') }}</label>
              <button
                type="button"
                class="text-xs text-violet-600 hover:text-violet-800 disabled:text-ink-300"
                :disabled="!activeForm.content?.text?.trim()"
                :title="$t('entryEdit.用_bsa37k')"
                @click="rewriteTarget = 'content'"
              >✨ AI</button>
            </div>
            <RichTextEditor v-model="activeForm.content.text" :placeholder="t('entryEdit.富文本内_72xjm1')" />
          </div>
        </div>

        <!-- Dynamic field groups -->
        <div v-if="ct.field_definitions.length > 0" class="card">
          <div v-if="groups.length > 0" class="flex gap-1 border-b mb-3">
            <button
              class="px-3 py-1 text-sm border-b-2"
              :class="activeGroup === null ? 'border-blue-500 text-blue-600' : 'border-transparent text-ink-400'"
              @click="activeGroup = null"
            >{{ t('media.全部_en40') }}</button>
            <button
              v-for="g in groups"
              :key="g.id"
              class="px-3 py-1 text-sm border-b-2"
              :class="activeGroup === g.id ? 'border-blue-500 text-blue-600' : 'border-transparent text-ink-400'"
              @click="activeGroup = g.id"
            >{{ g.label }}</button>
          </div>
          <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <DynamicFieldRenderer
              v-for="fd in visibleFields"
              :key="fd.id"
              :definition="fd"
              v-model="form.custom_fields[fd.field_key]"
            />
          </div>
        </div>
      </div>

      <!-- Side column: meta -->
      <div class="space-y-4">
        <div class="card space-y-3">
          <h3 class="font-medium text-sm">{{ t('entryList.发布_erte') }}</h3>
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('usersList.状态_k1e3') }}</label>
            <select v-model="form.status" class="input">
              <option value="draft">{{ t('productEdit.草稿_n02e') }}</option>
              <option value="published">{{ t('entryList.发布_erte') }}</option>
              <option value="archived">{{ t('entryList.归档_gsb5') }}</option>
            </select>
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('productEdit.排序_hge5') }}</label>
            <input v-model.number="form.sort" type="number" class="input" />
          </div>
          <div class="flex items-center gap-4 text-sm">
            <label class="inline-flex items-center gap-1.5">
              <input v-model="form.is_top" type="checkbox" /> 置顶
            </label>
            <label class="inline-flex items-center gap-1.5">
              <input v-model="form.is_recommended" type="checkbox" /> 推荐
            </label>
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">发布时间</label>
            <input v-model="form.published_at" type="datetime-local" class="input" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">修改时间</label>
            <input :value="formatDateTime(entry?.updated_at)" type="text" class="input" disabled />
          </div>
          <div v-if="!summaryFieldKey">
            <label class="block text-sm font-medium mb-1">摘要</label>
            <textarea v-model="summaryText" rows="3" class="input" placeholder="列表/SEO 摘要"></textarea>
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">关键词</label>
            <input v-model="keywordsText" type="text" class="input" placeholder="逗号分隔，如：AI, 内容营销" />
          </div>
        </div>

        <!-- AI 助手：摘要 / SEO / 翻译 / 内链建议 -->
        <EntryAiPanel
          :entry-id="savedEntryId"
          :title="activeForm.title || ''"
          :body-text="bodyText"
          :slug="activeForm.slug || ''"
          :summary-key="summaryFieldKey"
          :translatable-langs="translatableLangs"
          @apply-slug="applySlug"
          @apply-summary="applySummary"
          @apply-seo="applySeo"
          @apply-link="applyLink"
          @translated="onAiTranslated"
        />

        <!-- 版本历史（M1·P0） -->
        <div v-if="!isNew" class="card space-y-2">
          <div class="flex items-center justify-between">
            <h3 class="font-medium text-sm">{{ $t('entryEdit.text_1w65t8') }}</h3>
            <button
              v-if="versions.length >= 2"
              class="btn-ghost px-2 py-0.5 text-xs"
              @click="openDiff()"
            >
              {{ $t('entryEdit.对比最新_4xa11r') }}
            </button>
          </div>
          <div v-if="!versions.length" class="text-xs text-ink-400">{{ $t('entryEdit.暂无版本_1gig95') }}</div>
          <div v-for="v in versions" :key="v.version" class="flex items-center justify-between gap-2 text-xs border-b pb-1.5 last:border-0">
            <div class="min-w-0">
              <span class="font-mono font-semibold text-blue-600">v{{ v.version }}</span>
              <span class="text-ink-500 ml-1">{{ v.note || '' }}</span>
              <div class="text-ink-400">{{ new Date(v.created_at).toLocaleString() }}</div>
            </div>
            <div class="flex gap-1 shrink-0">
              <button class="btn-ghost px-2 py-0.5 text-xs" @click="previewVersionFn(v)">{{ $t('entryEdit.查看_ibpi') }}</button>
              <button
                v-if="versions.length >= 2"
                class="btn-ghost px-2 py-0.5 text-xs"
                @click="openDiff(v.version)"
              >
                {{ $t('entryEdit.对比_g8hn') }}
              </button>
              <button class="text-red-500 hover:underline px-1" @click="restoreVersion(v)">{{ $t('entryEdit.回滚_fdto') }}</button>
            </div>
          </div>
        </div>

        <div v-if="ct.supports_category && categories.length" class="card space-y-3">
          <h3 class="font-medium text-sm">{{ t('entryList.分类_emut') }}</h3>
          <select v-model.number="form.category_id" class="input">
            <option :value="null">{{ t('entryEdit.text_1qwl48') }}</option>
            <option v-for="c in categories" :key="c.id" :value="c.id">
              {{ c.parent_id ? '  └ ' : '' }}{{ c.name }}
            </option>
          </select>
        </div>

        <div v-if="ct.supports_tags && allTags.length" class="card space-y-3">
          <h3 class="font-medium text-sm">{{ t('productsList.标签_idef') }}</h3>
          <div class="flex flex-wrap gap-1.5">
            <label
              v-for="t in allTags"
              :key="t.id"
              class="flex items-center gap-1 px-2 py-1 rounded text-xs cursor-pointer border"
              :class="form.tag_ids.includes(t.id) ? 'bg-blue-50 border-blue-300' : 'bg-white border-ink-200'"
            >
              <input type="checkbox" :checked="form.tag_ids.includes(t.id)" @change="toggleTag(t.id)" class="w-3 h-3" />
              <span v-if="t.color" class="w-2 h-2 rounded-full" :style="{ backgroundColor: t.color }"></span>
              {{ t.name }}
            </label>
          </div>
        </div>

        <!-- 发布工作流（M2·P1）+ 暂存预览（M4·P3） -->
        <div v-if="!isNew" class="card space-y-2">
          <h3 class="font-medium text-sm">{{ $t('entryEdit.text_1dopa5') }}</h3>
          <div v-if="form.status !== 'published'" class="space-y-1">
            <label class="text-xs text-ink-500">{{ $t('entryEdit.定时发布_et50tv') }}</label>
            <input v-model="form.scheduled_at" type="datetime-local" class="input w-full text-sm" />
            <div class="text-[11px] text-ink-400">
              {{ $t('entryEdit.到点自动_1llsns') }}
            </div>
          </div>
          <button v-if="form.status === 'published'" class="btn-ghost text-sm text-emerald-600 w-full" @click="openPublish">
            {{ $t('entryEdit.text_1fuaid') }}
          </button>
          <button class="btn-ghost text-sm text-blue-600 w-full" @click="previewEntry">{{ $t('entryEdit.text_k1g9r7') }}</button>
          <button class="btn-ghost text-sm text-amber-600 w-full" @click="factCheckOpen = true">
            {{ $t('entryEdit.text_qih2us') }}
          </button>
          <button v-if="!isNew" class="btn-ghost text-sm text-sky-600 w-full" @click="openCopyToSite">
            复制到站点…
          </button>
          <div v-if="form.status === 'draft' || form.status === 'approved'" class="flex gap-2">
            <button class="btn-ghost text-sm text-purple-600 w-full" @click="submitReview">{{ $t('entryEdit.提交审核_cx6emj') }}</button>
          </div>
          <div v-if="form.status === 'pending_review'" class="flex gap-2">
            <button class="btn-ghost text-sm text-green-600 flex-1" @click="reviewEntry('approve')">{{ $t('entryEdit.通过并发_dpsunv') }}</button>
            <button class="btn-ghost text-sm text-red-600 flex-1" @click="reviewEntry('reject')">{{ $t('entryEdit.驳回_qqx7') }}</button>
          </div>
          <div class="text-xs text-ink-400">
            {{ $t('entryEdit.当前状态_sf6q51') }}{{ { draft: $t('entryEdit.草稿_n02e'), published: $t('entryEdit.已发布_e656s'), archived: $t('entryEdit.已归档_e85oj'), pending_review: $t('entryEdit.待审核_eftvg'), approved: $t('entryEdit.已通过_ego67') }[form.status] || form.status }}
          </div>
        </div>

        <div v-if="showPublish" class="card space-y-3 border-emerald-200 bg-emerald-50/40">
          <div class="flex items-center justify-between">
            <h3 class="font-medium text-sm">{{ $t('entryEdit.text_1fuaid') }}</h3>
            <button class="text-ink-400 hover:text-ink-600" @click="showPublish = false">✕</button>
          </div>
          <div class="space-y-1.5">
            <label
              v-for="c in publishChannels"
              :key="c.key"
              class="flex cursor-pointer items-center gap-2 rounded px-2 py-1 text-sm hover:bg-white/60"
            >
              <input
                type="checkbox"
                :checked="publishPicked.includes(c.key)"
                @change="togglePublishChannel(c.key)"
              />
              <span class="text-ink-800">{{ c.name }}</span>
              <span v-if="!c.enabled" class="text-[11px] text-ink-400">{{ $t('entryEdit.text_z7mjse') }}</span>
            </label>
          </div>
          <button class="btn-primary text-sm w-full" :disabled="publishing || !publishPicked.length" @click="doPublish">
            {{ publishing ? $t('entryEdit.发布中_ayq0kr') : `发布到 ${publishPicked.length} 个渠道` }}
          </button>
          <div v-if="publishResults.length" class="space-y-1.5 border-t border-emerald-200 pt-2">
            <div v-for="r in publishResults" :key="r.channel" class="text-[12px]">
              <span :class="r.ok ? 'text-emerald-700' : 'text-red-600'">
                {{ r.ok ? '✓' : '✕' }} {{ r.channel }}
              </span>
              <span v-if="r.error" class="ml-1 text-ink-500">{{ r.error }}</span>
              <a v-else-if="r.external_url" :href="r.external_url" target="_blank" class="ml-1 text-blue-600 hover:underline">{{ $t('entryEdit.查看_ibpi') }}</a>
            </div>
            <div v-if="publishResults.some((r) => r.payload?.html)" class="text-[11px] text-ink-500">
              {{ $t('entryEdit.导出渠道_y7llis') }}
            </div>
          </div>
        </div>

        <div v-if="error" class="card text-red-600 text-sm">{{ error }}</div>

        <div class="card">
          <button class="btn-primary w-full" :disabled="saving" @click="save">
            {{ saving ? $t('entryEdit.保存中_agdrec') : (isNew ? $t('entryEdit.创建_ehj3') : $t('entryEdit.保存_e32z')) }}
          </button>
          <router-link to="/cms/entries" class="btn-ghost w-full mt-2 text-center">{{ t('usersList.取消_ev02') }}</router-link>
        </div>
      </div>
    </div>

    <!-- 复制到站点弹层 -->
    <div v-if="copyOpen" class="fixed inset-0 bg-black/40 z-50 flex items-center justify-center p-4" @click.self="copyOpen = false">
      <div class="bg-white rounded-lg shadow-xl max-w-md w-full p-5 space-y-3">
        <div class="flex items-center justify-between mb-1">
          <h3 class="font-medium">复制到其他站点</h3>
          <button @click="copyOpen = false" class="text-ink-400 hover:text-ink-600 text-lg leading-none">✕</button>
        </div>
        <p class="text-xs text-ink-400">
          复制正文 / 标题 / 封面 / SEO 到目标站，生成独立草稿（不联动编辑）。目标站可开启翻译。
        </p>

        <label class="block text-sm text-ink-600">目标站点
          <select v-model="copyTarget" class="input mt-1 w-full text-sm">
            <option v-for="s in copySites" :key="s.id" :value="s.id">{{ s.name }}（{{ s.key }}）</option>
          </select>
        </label>

        <label class="flex items-center gap-2 text-sm text-ink-600 pt-1">
          <input type="checkbox" v-model="copyTranslate" class="accent-ink-900" />
          复制后翻译成目标语言草稿
        </label>

        <div v-if="copyDone" class="text-xs text-emerald-600 bg-emerald-50 border border-emerald-200 rounded px-3 py-2">{{ copyDone }}</div>
        <div v-if="copyErr" class="text-xs text-red-600">{{ copyErr }}</div>

        <div class="flex justify-end gap-2 pt-1">
          <button class="btn text-sm" @click="copyOpen = false">取消</button>
          <button class="btn-primary text-sm" :disabled="copyBusy || !copyTarget" @click="doCopyToSite">
            {{ copyBusy ? '复制中…' : '复制到目标站' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 版本快照预览弹层 -->
    <div v-if="showVersionPreview" class="fixed inset-0 bg-black/40 z-50 flex items-center justify-center p-4" @click.self="showVersionPreview = false">
      <div class="bg-white rounded-lg shadow-xl max-w-lg w-full max-h-[80vh] overflow-auto p-5">
        <div class="flex items-center justify-between mb-3">
          <h3 class="font-medium">{{ $t('entryEdit.版本快照_1pqxr4') }}</h3>
          <button @click="showVersionPreview = false" class="text-ink-400 hover:text-ink-600 text-lg leading-none">✕</button>
        </div>
        <div class="space-y-2 text-sm">
          <div><span class="text-ink-400">{{ $t('entryEdit.标题_fzw09') }}</span><span class="font-medium">{{ previewVersion.title }}</span></div>
          <div><span class="text-ink-400">Slug：</span>{{ previewVersion.slug || '-' }}</div>
          <div>
            <span class="text-ink-400">{{ $t('entryEdit.正文_g8x06') }}</span>
            <div class="whitespace-pre-wrap border rounded p-2 mt-1 bg-ink-50/50">{{ previewVersion.content?.text || $t('entryEdit.text_dws0a5') }}</div>
          </div>
        </div>
      </div>
    </div>
    <VersionDiffDialog
      v-if="!isNew"
      v-model:open="diffOpen"
      :entry-id="Number(route.params.id)"
      :versions="versions"
      :initial-to="diffTo"
    />
    <!-- 事实核验：把 AI 稿子里没依据的具体说法指出来，只提示不阻断 -->
    <FactCheckDialog
      v-if="!isNew"
      v-model:open="factCheckOpen"
      :entry-id="Number(route.params.id)"
    />
    <!-- AI 改写弹层：标题用纯文本模式，正文用 HTML 分块模式 -->
    <AiRewriteDialog
      v-model:open="rewriteOpen"
      :value="rewriteValue"
      :html="rewriteTarget === 'content'"
      :title="rewriteTitle"
      :context="rewriteContext"
      :presets="rewriteTarget === 'title' ? TITLE_PRESETS : REWRITE_PRESETS"
      @apply="applyRewrite"
    />

    <!-- AI 起草：新建时从一句话生成整篇草稿，落库后直接进入编辑器继续改 -->
    <div v-if="aiDraftOpen" class="fixed inset-0 bg-black/40 z-50 flex items-center justify-center p-4" @click.self="!aiDraftBusy && (aiDraftOpen = false)">
      <div class="bg-white rounded-lg shadow-xl max-w-lg w-full max-h-[80vh] overflow-auto p-5 space-y-3">
        <div class="flex items-center justify-between">
          <h3 class="font-medium">✨ {{ $t('entryEdit.AI起草_k2m9p') }}</h3>
          <button :disabled="aiDraftBusy" class="text-ink-400 hover:text-ink-600 text-lg leading-none" @click="aiDraftOpen = false">✕</button>
        </div>
        <p class="text-xs text-ink-500">{{ $t('entryEdit.一句话生_3nq7r') }}</p>
        <textarea
          v-model="aiDraftBrief"
          rows="4"
          class="input"
          :disabled="aiDraftBusy"
          :placeholder="$t('entryEdit.比如写一_5tv8u')"
        ></textarea>
        <div v-if="aiDraftErr" class="text-sm text-red-600">{{ aiDraftErr }}</div>
        <div v-if="aiDraftPreview.title || aiDraftPreview.body" class="border rounded p-3 text-sm space-y-2 max-h-48 overflow-auto bg-ink-50/40">
          <div v-if="aiDraftPreview.title" class="font-medium">{{ aiDraftPreview.title }}</div>
          <div class="whitespace-pre-wrap text-ink-600">{{ aiDraftPreview.body }}</div>
        </div>
        <button class="btn-primary w-full" :disabled="aiDraftBusy || !aiDraftBrief.trim()" @click="runAiDraft">
          {{ aiDraftBusy ? $t('entryEdit.生成中_7bz4x') : $t('entryEdit.开始生成_2hk6y') }}
        </button>
        <button class="btn-ghost w-full" :disabled="aiDraftBusy" @click="aiDraftOpen = false">
          {{ $t('entryEdit.先手动填写') }}
        </button>
      </div>
    </div>
  </div>
</template>
