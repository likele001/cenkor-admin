<script setup lang="ts">
import { useI18n } from 'vue-i18n'
const { t } = useI18n()
/**
 * 编辑页侧栏 AI 面板：摘要 / SEO / 翻译 / 内链建议 / 多渠道再分发
 *
 * 五件事都在条目级，都需要「已有内容」：
 *  - 摘要：用当前表单正文（不落库也算），生成后可一键填进摘要字段
 *  - SEO：需要已保存的条目 id（后端要读库里的完整条目）
 *  - 翻译：需要已保存的条目 id，写 cms_entry_translations（状态 draft）
 *  - 内链建议：需要已保存的条目 id（后端用条目向量召回相似内容，LLM 精选）
 *  - 再分发：需要已保存的条目 id，只产出各渠道成品文本，不推送平台
 *
 * 所有结果先展示，由用户决定是否应用；不自动覆盖任何已有内容。
 */
import { computed, onUnmounted, ref } from 'vue'
import { api } from '@/lib/api'
import EntryLinkManager from '@/components/cms/EntryLinkManager.vue'
import RichTextContent from '@/components/RichTextContent.vue'

interface Lang {
  code: string
  name: string
  flag?: string | null
}

type RedistChannel = 'wechat' | 'xiaohongshu' | 'linkedin'

interface RedistResult {
  channel: RedistChannel
  channel_label: string
  title: string
  hook: string
  body: string
  tags: string[]
  notes: string
  chars: number
  limit: number
  over_limit: boolean
  too_short: boolean
  full_text: string
}

interface Illustration {
  media_id: number
  url: string
  mime: string
  width: number | null
  height: number | null
  size: number
  alt: string
  prompt: string
  applied: string
  model: string
  latency_ms: number
}

/** 视频任务。status 由后端归一：queued / running / succeeded / failed / canceled */
interface VideoJob {
  id: number
  entry_id: number | null
  mode: string
  mode_label: string
  status: string
  model: string
  prompt: string
  duration: number | null
  ratio: string | null
  error: string | null
  media_id: number | null
  url: string | null
  mime: string | null
  size: number | null
  width: number | null
  height: number | null
  cover_url: string | null
  og_image: string | null
}

/** GEO 答案卡：会被 AI 答案引擎原样引用，所以必须可人工编辑后再保存 */
interface GeoFaq {
  q: string
  a: string
}

interface GeoCard {
  answer: string
  faq: GeoFaq[]
  entities: string[]
  citation_hint: string
}

const props = withDefaults(
  defineProps<{
    entryId: number | null
    title: string
    bodyText: string
    slug: string
    summaryKey?: string | null
    translatableLangs?: Lang[]
    lang?: string
  }>(),
  {
    summaryKey: null,
    translatableLangs: () => [],
    lang: 'zh-CN',
  },
)

const emit = defineEmits<{
  (e: 'apply-slug', v: string): void
  (e: 'apply-summary', v: string): void
  (e: 'apply-seo', v: Record<string, any>): void
  (e: 'translated'): void
  (e: 'apply-link', v: { anchorText: string; url: string; title: string }): void
}>()

const busy = ref('')
const errorMsg = ref('')
const notice = ref('')
const aiUnavailable = ref(false)

const summary = ref('')
const seo = ref<Record<string, any> | null>(null)
// GEO：答案卡 + 问答对，独立于 SEO。生成后必须人工确认再保存 —— 这段文字
// 会被 AI 引擎原样引用，比 meta 描述容错空间小得多。
const geo = ref<GeoCard | null>(null)
const geoSaved = ref(false)
const targetLangs = ref<string[]>([])

const REDIST_CHANNELS: { key: RedistChannel; label: string; hint: string }[] = [
  { key: 'wechat', label: '公众号', hint: '长文 + 小标题' },
  { key: 'xiaohongshu', label: '小红书', hint: '短句 + 话题标签' },
  { key: 'linkedin', label: 'LinkedIn', hint: '专业视角' },
]
const redistChannel = ref<RedistChannel>('wechat')
const redistResult = ref<RedistResult | null>(null)
const copied = ref(false)

// 配图：一次生成、多次决策。生图按张计价，不该为了「试试看」反复重生
const ILL_ASPECTS = [
  { key: 'wide', label: '横图' },
  { key: 'square', label: '方图' },
  { key: 'portrait', label: '竖图' },
] as const
const ILL_STYLES = [
  { key: 'photo', label: '写实' },
  { key: 'render', label: '渲染' },
  { key: 'flat', label: '插画' },
] as const
const illAspect = ref<string>('wide')
const illStyle = ref<string>('photo')
const illustration = ref<Illustration | null>(null)
const illAttached = ref<string>('')

// 视频：提交后要轮询 1~3 分钟，所以不放在 busy 里等 —— busy 一挂整个面板就锁死，
// 用户连别的按钮都点不了。视频自己的状态用 vidBusy 单独表达。
const VID_MODES = [
  { key: 't2v', label: '文生' },
  { key: 'i2v', label: '图生' },
] as const
const VID_RATIOS = [
  { key: '16:9', label: '横屏' },
  { key: '9:16', label: '竖屏' },
  { key: '1:1', label: '方图' },
] as const
const VID_DURATIONS = [5, 10] as const
const vidMode = ref<string>('t2v')
const vidRatio = ref<string>('16:9')
const vidDuration = ref<number>(5)
const videoJob = ref<VideoJob | null>(null)
const vidAttached = ref<string>('')
let vidTimer: number | null = null

const vidRunning = computed(
  () => !!videoJob.value && ['queued', 'running'].includes(videoJob.value.status),
)
const vidStatusText = computed(() => {
  switch (videoJob.value?.status) {
    case 'queued':
      return t("entryAiPanel.已提交_4dz1o4")
    case 'running':
      return t("entryAiPanel.生成中_194djy")
    case 'succeeded':
      return t("entryAiPanel.已完成_u4e3dj")
    case 'failed':
      return t("aiWorkbench.生成失败_f6lwo5")
    case 'canceled':
      return t("entryAiPanel.已取消_e68dg")
    default:
      return ''
  }
})

const hasBody = computed(() => props.bodyText.trim().length > 20)
const canEntryOp = computed(() => !!props.entryId && !busy.value)

function errText(e: any): string {
  if (e?.response?.status === 503) {
    aiUnavailable.value = true
    return e.response?.data?.detail || t("aiWorkbench.text_wcg8s3")
  }
  if (e?.response?.status === 404) {
    return t("entryAiPanel.text_1eb9uw")
  }
  const d = e?.response?.data?.detail
  if (Array.isArray(d)) return d.map((x: any) => x.msg || JSON.stringify(x)).join('; ')
  return d || e?.message || '请求失败'
}

function reset() {
  errorMsg.value = ''
  notice.value = ''
}

async function makeSummary() {
  if (!hasBody.value || busy.value) return
  reset()
  busy.value = 'summary'
  summary.value = ''
  try {
    const { data } = await api.post('/api/v1/cms/ai/text/rewrite', {
      text: props.bodyText.slice(0, 6000),
      action: 'summary',
      lang: props.lang,
      context: props.title ? `标题：${props.title}` : undefined,
    }, { timeout: 120_000 })
    summary.value = data.text || ''
    if (!summary.value) errorMsg.value = '没有生成摘要，稍后再试'
  } catch (e: any) {
    errorMsg.value = errText(e)
  } finally {
    busy.value = ''
  }
}

async function makeSeo() {
  if (!canEntryOp.value) return
  reset()
  busy.value = 'seo'
  seo.value = null
  try {
    const { data } = await api.post(`/api/v1/cms/ai/entries/${props.entryId}/seo`, { lang: props.lang }, { timeout: 180_000 })
    seo.value = data.seo || data
  } catch (e: any) {
    errorMsg.value = errText(e)
  } finally {
    busy.value = ''
  }
}

async function makeGeo() {
  if (!canEntryOp.value) return
  reset()
  busy.value = 'geo'
  geo.value = null
  geoSaved.value = false
  try {
    const { data } = await api.post(
      `/api/v1/cms/ai/entries/${props.entryId}/geo`,
      { lang: props.lang },
      { timeout: 180_000 },
    )
    const g = data.geo || data
    geo.value = {
      answer: String(g.answer || ''),
      faq: Array.isArray(g.faq) ? g.faq.map((f: any) => ({ q: f.q || '', a: f.a || '' })) : [],
      entities: Array.isArray(g.entities) ? g.entities : [],
      citation_hint: String(g.citation_hint || ''),
    }
    if (!geo.value.answer) errorMsg.value = '没有生成答案卡，稍后再试'
  } catch (e: any) {
    errorMsg.value = errText(e)
  } finally {
    busy.value = ''
  }
}

/**
 * 保存 GEO 到条目。
 *
 * 成功后必须把 geo 回写给父组件的 seo 对象：父组件保存条目时是整体提交
 * seo 的，内存里没有 geo 就会把它刚存好的值覆盖掉 —— 表现为「刷新后 GEO
 * 消失」，且不报错，最难查。
 */
async function saveGeo() {
  if (!geo.value || !canEntryOp.value || busy.value) return
  busy.value = 'geo-save'
  try {
    const payload = {
      answer: geo.value.answer,
      faq: geo.value.faq.filter((f) => f.q.trim() && f.a.trim()),
      entities: geo.value.entities,
      citation_hint: geo.value.citation_hint,
    }
    const { data } = await api.put(
      `/api/v1/cms/ai/entries/${props.entryId}/geo`,
      payload,
      { timeout: 60_000 },
    )
    emit('apply-seo', { geo: data.geo || payload })
    geoSaved.value = true
  } catch (e: any) {
    errorMsg.value = errText(e)
  } finally {
    busy.value = ''
  }
}

function addFaq() {
  if (!geo.value || geo.value.faq.length >= 8) return
  geo.value.faq.push({ q: '', a: '' })
}

function removeFaq(i: number) {
  geo.value?.faq.splice(i, 1)
}

async function doTranslate() {
  if (!canEntryOp.value || !targetLangs.value.length) return
  reset()
  busy.value = 'translate'
  try {
    const { data } = await api.post(`/api/v1/cms/ai/entries/${props.entryId}/translate`, {
      langs: targetLangs.value,
      overwrite: false,
    }, { timeout: 600_000 })
    const results = (data.results || {}) as Record<string, any>
    const ok = Object.values(results).filter((r) => r.ok).length
    const bad = Object.values(results).filter((r) => !r.ok)
    notice.value = `翻译完成 ${ok} 种语言${bad.length ? `，${bad.length} 种失败` : ''}`
    if (bad.length) errorMsg.value = bad.map((b: any) => b.error).filter(Boolean).join('; ').slice(0, 300)
    targetLangs.value = []
    emit('translated')
  } catch (e: any) {
    errorMsg.value = errText(e)
  } finally {
    busy.value = ''
  }
}

function toggleLang(code: string) {
  const i = targetLangs.value.indexOf(code)
  if (i >= 0) targetLangs.value.splice(i, 1)
  else targetLangs.value.push(code)
}

async function makeRedist() {
  if (!canEntryOp.value) return
  reset()
  busy.value = 'redist'
  redistResult.value = null
  copied.value = false
  try {
    // 公众号长文在推理模型下要 30~60s，axios 默认超时撑不住
    const { data } = await api.post(
      `/api/v1/cms/ai/entries/${props.entryId}/redistribute`,
      { channel: redistChannel.value, lang: props.lang || 'zh-CN' },
      { timeout: 300000 },
    )
    redistResult.value = data as RedistResult
    if (data.over_limit) notice.value = `超出该渠道字数上限（${data.chars}/${data.limit}），建议精简后再用`
    else if (data.too_short) notice.value = '产物偏短，可再生成一次或手工补充'
  } catch (e: any) {
    errorMsg.value = errText(e)
  } finally {
    busy.value = ''
  }
}

async function makeIllustration() {
  if (!canEntryOp.value) return
  reset()
  busy.value = 'illustration'
  illustration.value = null
  illAttached.value = ''
  try {
    // 一次生图 + 一次图 prompt 提炼，实测 15~40s；默认不应用，先让人看
    const { data } = await api.post(
      `/api/v1/cms/ai/entries/${props.entryId}/illustration`,
      { aspect: illAspect.value, style: illStyle.value, apply: 'none' },
      { timeout: 300000 },
    )
    illustration.value = data as Illustration
  } catch (e: any) {
    errorMsg.value = errText(e)
  } finally {
    busy.value = ''
  }
}

async function attachIllustration(mode: 'og_image' | 'body_head') {
  if (!illustration.value || !props.entryId) return
  reset()
  busy.value = 'attach'
  try {
    await api.post(`/api/v1/cms/ai/media/${illustration.value.media_id}/attach`, {
      entry_id: props.entryId,
      mode,
    })
    illAttached.value = mode
    notice.value =
      mode === 'og_image'
        ? '已设为分享图（og_image），记得保存条目'
        : '已插入正文首图，记得保存条目'
  } catch (e: any) {
    errorMsg.value = errText(e)
  } finally {
    busy.value = ''
  }
}

async function makeVideo() {
  if (!canEntryOp.value) return
  reset()
  stopVidPoll()
  videoJob.value = null
  vidAttached.value = ''
  // 图生视频的首帧就取刚生成的那张配图 —— 不让人再上传一次，
  // 也不让后端凭空猜用哪张，链路最短且意图明确
  if (vidMode.value === 'i2v' && !illustration.value) {
    errorMsg.value = t("entryAiPanel.图生视频_q0kcf1")
    return
  }
  busy.value = 'video'
  try {
    const body: Record<string, any> = {
      mode: vidMode.value,
      ratio: vidRatio.value,
      duration: vidDuration.value,
    }
    if (vidMode.value === 'i2v' && illustration.value) {
      body.source_media_id = illustration.value.media_id
    }
    // 只负责提交，几秒内就返回；产物靠下面的轮询去取
    const { data } = await api.post(
      `/api/v1/cms/ai/entries/${props.entryId}/video`,
      body,
      { timeout: 120000 },
    )
    videoJob.value = data as VideoJob
    if (videoJob.value.status === 'failed') {
      errorMsg.value = videoJob.value.error || t("quality.提交失败_cx66zs")
    } else {
      startVidPoll()
    }
  } catch (e: any) {
    errorMsg.value = errText(e)
  } finally {
    busy.value = ''
  }
}

function startVidPoll() {
  stopVidPoll()
  vidTimer = window.setInterval(async () => {
    if (!videoJob.value) {
      stopVidPoll()
      return
    }
    try {
      const { data } = await api.get(`/api/v1/cms/ai/video/jobs/${videoJob.value.id}`)
      videoJob.value = data as VideoJob
      if (!['queued', 'running'].includes(videoJob.value.status)) {
        stopVidPoll()
        if (videoJob.value.status === 'failed') {
          errorMsg.value = videoJob.value.error || t("aiWorkbench.生成失败_f6lwo5")
        }
      }
    } catch {
      // 单次查询失败不该中断轮询：网络抖一下而已，下一个 tick 继续
    }
  }, 5000)
}

function stopVidPoll() {
  if (vidTimer !== null) {
    window.clearInterval(vidTimer)
    vidTimer = null
  }
}

// 面板关闭后不能还在后台每 5 秒打一次接口
onUnmounted(stopVidPoll)

async function attachVideo(mode: 'og_image' | 'body_head') {
  if (!videoJob.value || !props.entryId) return
  reset()
  busy.value = 'video-attach'
  try {
    await api.post(`/api/v1/cms/ai/video/jobs/${videoJob.value.id}/attach`, {
      entry_id: props.entryId,
      mode,
    })
    vidAttached.value = mode
    notice.value =
      mode === 'og_image'
        ? '已用封面帧设为分享图，记得保存条目'
        : '已插入正文视频，记得保存条目'
  } catch (e: any) {
    errorMsg.value = errText(e)
  } finally {
    busy.value = ''
  }
}

async function copyRedist() {
  if (!redistResult.value) return
  try {    await navigator.clipboard.writeText(redistResult.value.full_text)
    copied.value = true
    setTimeout(() => (copied.value = false), 2000)
  } catch {
    notice.value = '复制失败，请手动全选复制'
  }
}

function applySummary() {
  if (!summary.value) return
  emit('apply-summary', summary.value)
  notice.value = t("entryAiPanel.已填入摘_eyq403")
  summary.value = ''
}

function applySlug() {
  const v = String(seo.value?.title || '').trim()
  if (!v) return
  emit('apply-slug', slugify(v))
  notice.value = t("entryAiPanel.已按_1qjzpl")
}

/** 把整份 SEO 建议（标题/描述/关键词/OG/JSON-LD 类型）回写到条目 */
function applySeo() {
  if (!seo.value) return
  emit('apply-seo', { ...seo.value })
  notice.value = 'SEO 已应用到条目，保存后生效'
}

/** 中文标题也能转出可用 slug：保留字母数字，其余压成连字符 */
function slugify(s: string): string {
  const ascii = s
    .toLowerCase()
    .replace(/[^a-z0-9\u4e00-\u9fa5]+/g, '-')
    .replace(/^-+|-+$/g, '')
  return ascii || props.slug
}
</script>

<template>
  <div class="card space-y-3">
    <div class="flex items-center justify-between">
      <h3 class="font-medium text-sm">{{ $t('entryAiPanel.text_14bxay') }}</h3>
      <span v-if="busy" class="text-xs text-ink-400">{{ $t('entryAiPanel.处理中_bpjyjf') }}</span>
    </div>

    <p v-if="aiUnavailable" class="text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-2">
      {{ $t('entryAiPanel.text_1uf9iq') }}
      <router-link to="/cms/ai-settings" class="font-medium underline">{{ $t('entryAiPanel.去设置_1pekgm') }}</router-link>
    </p>
    <p v-if="errorMsg" class="text-xs text-red-600 bg-red-50 border border-red-200 rounded-lg px-2.5 py-2">
      {{ errorMsg }}
    </p>
    <p v-if="notice" class="text-xs text-emerald-700 bg-emerald-50 border border-emerald-200 rounded-lg px-2.5 py-2">
      {{ notice }}
    </p>

    <!-- 摘要 -->
    <div class="border-t border-ink-100 pt-3">
      <div class="flex items-center justify-between">
        <span class="text-xs font-medium text-ink-700">{{ $t('entryAiPanel.生成摘要_f6ns8q') }}</span>
        <button
          class="text-xs text-violet-600 hover:text-violet-800 disabled:text-ink-300"
          :disabled="!hasBody || !!busy"
          :aria-label="$t('entryAiPanel.生成摘要_f6ns8q')"
          :title="$t('entryAiPanel.生成摘要_f6ns8q')"
          @click="makeSummary"
        >
          {{ busy === 'summary' ? $t('entryAiPanel.生成中_f6jfoq') : $t('entryAiPanel.生成_kgk1') }}
        </button>
      </div>
      <p v-if="!hasBody" class="mt-1 text-xs text-ink-400">{{ $t('entryAiPanel.正文写下_13bi4c') }}</p>
      <div v-if="summary" class="mt-1.5 space-y-1.5">
        <p class="text-xs text-ink-700 bg-ink-50 border border-ink-200 rounded-lg px-2.5 py-2 leading-relaxed">
          {{ summary }}
        </p>
        <div class="flex gap-2">
          <button v-if="summaryKey" class="btn-ghost text-xs px-2 py-0.5" @click="applySummary">
            {{ $t('entryAiPanel.填入_fhi2') }} {{ summaryKey }}
          </button>
          <button v-else class="btn-ghost text-xs px-2 py-0.5" @click="applySummary">{{ $t('entryAiPanel.用作文本_xnhyuv') }}</button>
          <button class="text-xs text-ink-400 hover:text-ink-700 px-1" @click="summary = ''">{{ $t('entryAiPanel.丢弃_dt7l') }}</button>
        </div>
      </div>
    </div>

    <!-- SEO -->
    <div class="border-t border-ink-100 pt-3">
      <div class="flex items-center justify-between">
        <span class="text-xs font-medium text-ink-700">{{ $t('entryAiPanel.text_14ekgj') }}</span>
        <button
          class="text-xs text-violet-600 hover:text-violet-800 disabled:text-ink-300"
          :disabled="!canEntryOp"
          :aria-label="$t('entryAiPanel.生成_7eeaxy')"
          :title="$t('entryAiPanel.生成_7eeaxy')"
          @click="makeSeo"
        >
          {{ busy === 'seo' ? $t('entryAiPanel.生成中_f6jfoq') : $t('entryAiPanel.生成_kgk1') }}
        </button>
      </div>
      <p v-if="!entryId" class="mt-1 text-xs text-ink-400">{{ $t('entryAiPanel.先保存一_1xb2jj') }}</p>
      <div v-if="seo" class="mt-1.5 space-y-2 text-xs">
        <div>
          <div class="text-ink-400">{{ $t('entryAiPanel.标题_ij5d') }}</div>
          <div class="text-ink-800 leading-relaxed">{{ seo.title || '—' }}</div>
        </div>
        <div>
          <div class="text-ink-400">{{ $t('entryAiPanel.描述_hrlt') }}</div>
          <div class="text-ink-800 leading-relaxed">{{ seo.description || '—' }}</div>
        </div>
        <div v-if="seo.keywords?.length">
          <div class="text-ink-400">{{ $t('entryAiPanel.关键词_cnmdu') }}</div>
          <div class="mt-1 flex flex-wrap gap-1">
            <span
              v-for="k in seo.keywords"
              :key="k"
              class="px-1.5 py-0.5 rounded bg-ink-100 text-ink-600"
            >{{ k }}</span>
          </div>
        </div>
        <div class="flex gap-2 pt-0.5">
          <button class="btn-ghost text-xs px-2 py-0.5" @click="applySlug">{{ $t('entryAiPanel.按_nw5dsf') }}</button>
          <button class="btn-ghost text-xs px-2 py-0.5" @click="applySeo">应用到条目</button>
          <button class="text-xs text-ink-400 hover:text-ink-700 px-1" @click="seo = null">{{ $t('entryAiPanel.收起_hzpd') }}</button>
        </div>
      </div>
    </div>

    <!-- GEO：给 AI 答案引擎的答案卡（会被原样引用，必须人工过一眼再保存） -->
    <div class="border-t border-ink-100 pt-3">
      <div class="flex items-center justify-between">
        <span class="text-xs font-medium text-ink-700">GEO 答案卡</span>
        <button
          class="text-xs text-violet-600 hover:text-violet-800 disabled:text-ink-300"
          :disabled="!canEntryOp"
          aria-label="AI 生成 GEO 答案卡"
          title="AI 生成 GEO 答案卡"
          @click="makeGeo"
        >
          {{ busy === 'geo' ? '生成中…' : 'AI 生成' }}
        </button>
      </div>
      <p class="mt-0.5 text-[11px] text-ink-400">
        面向 AI 搜索与答案引擎：一段可被直接引用的答案 + 3~5 组问答
      </p>
      <p v-if="!entryId" class="mt-1 text-xs text-ink-400">先保存一次再生成</p>
      <div v-if="geo" class="mt-1.5 space-y-2 text-xs">
        <textarea
          v-model="geo.answer"
          rows="4"
          class="input w-full"
          placeholder="一句话答案，脱离上下文也要能读懂"
        ></textarea>
        <div class="space-y-1.5">
          <div class="flex items-center justify-between">
            <span class="text-ink-400">问答（{{ geo.faq.length }}）</span>
            <button class="text-xs text-ink-500 hover:text-ink-800" @click="addFaq">+ 加一条</button>
          </div>
          <div
            v-for="(f, i) in geo.faq"
            :key="i"
            class="rounded border border-ink-100 p-1.5 space-y-1"
          >
            <div class="flex gap-1">
              <input v-model="f.q" class="input flex-1" placeholder="用户会怎么问" />
              <button class="text-ink-300 hover:text-red-500 px-1" @click="removeFaq(i)">×</button>
            </div>
            <textarea
              v-model="f.a"
              rows="2"
              class="input w-full"
              placeholder="直接回答，正文里要有依据"
            ></textarea>
          </div>
        </div>
        <div v-if="geo.entities.length" class="flex flex-wrap gap-1">
          <span
            v-for="e in geo.entities"
            :key="e"
            class="px-1.5 py-0.5 rounded bg-ink-100 text-ink-600"
          >{{ e }}</span>
        </div>
        <div v-if="geoSaved" class="text-emerald-600">已保存到条目，发布后答案引擎可见</div>
        <div class="flex gap-2 pt-0.5">
          <button
            class="btn-ghost text-xs px-2 py-0.5"
            :disabled="busy === 'geo-save'"
            @click="saveGeo"
          >
            {{ busy === 'geo-save' ? '保存中…' : '保存到条目' }}
          </button>
          <button class="text-xs text-ink-400 hover:text-ink-700 px-1" @click="geo = null">收起</button>
        </div>
      </div>
    </div>

    <!-- 翻译 -->
    <div v-if="translatableLangs.length" class="border-t border-ink-100 pt-3">
      <div class="flex items-center justify-between">
        <span class="text-xs font-medium text-ink-700">{{ $t('entryAiPanel.翻译成其_femlil') }}</span>
        <button
          class="text-xs text-violet-600 hover:text-violet-800 disabled:text-ink-300"
          :disabled="!canEntryOp || !targetLangs.length"
          :aria-label="$t('entryAiPanel.翻译到选_w97tm9')"
          :title="$t('entryAiPanel.翻译到选_w97tm9')"
          @click="doTranslate"
        >
          {{ busy === 'translate' ? $t('entryAiPanel.翻译中_gpyp8v') : `翻译 ${targetLangs.length || ''}` }}
        </button>
      </div>
      <div class="mt-1.5 flex flex-wrap gap-1.5">
        <button
          v-for="l in translatableLangs"
          :key="l.code"
          class="px-2 py-0.5 rounded text-xs border transition-colors"
          :class="
            targetLangs.includes(l.code)
              ? 'bg-ink-900 text-white border-ink-900'
              : 'bg-white text-ink-600 border-ink-200 hover:border-ink-400'
          "
          @click="toggleLang(l.code)"
        >
          {{ l.flag || '🌍' }} {{ l.name }}
        </button>
      </div>
      <p v-if="!entryId" class="mt-1 text-xs text-ink-400">{{ $t('entryAiPanel.先保存一_1yxlxv') }}</p>
      <p v-else class="mt-1 text-xs text-ink-400">{{ $t('entryAiPanel.译文写入_1ilwtc') }}</p>
    </div>

    <!-- 内链管理：建议、保存、审核交给独立组件 -->
    <div class="border-t border-ink-100 pt-3">
      <EntryLinkManager
        :entry-id="entryId"
        :disabled="!canEntryOp"
        @apply-link="(v) => emit('apply-link', v)"
      />
    </div>

    <!-- 多渠道再分发 -->
    <div class="border-t border-ink-200 pt-3 mt-3">
      <div class="flex items-center justify-between gap-2">
        <span class="text-xs font-medium text-ink-700">{{ $t('entryAiPanel.多渠道再_q6qdij') }}</span>
        <div class="flex gap-1">
          <button
            v-for="ch in REDIST_CHANNELS"
            :key="ch.key"
            class="px-2 py-0.5 text-xs rounded-md border transition-colors"
            :class="redistChannel === ch.key
              ? 'bg-ink-900 text-white border-ink-900'
              : 'bg-white text-ink-600 border-ink-200 hover:border-ink-400'"
            :title="ch.hint"
            @click="redistChannel = ch.key"
          >{{ ch.label }}</button>
        </div>
        <button
          class="btn-ghost text-xs px-2 py-0.5"
          :disabled="!canEntryOp"
          :aria-label="$t('entryAiPanel.生成渠道_18laeb')"
          @click="makeRedist"
        >
          {{ busy === 'redist' ? $t('entryAiPanel.改写中_d3xtll') : $t('entryAiPanel.生成_kgk1') }}
        </button>
      </div>

      <p v-if="!entryId" class="mt-1 text-xs text-ink-400">{{ $t('entryAiPanel.先保存一_1yxh2i') }}</p>
      <p v-else-if="!redistResult" class="mt-1 text-xs text-ink-400">
        {{ $t('entryAiPanel.改写成各_38kmee') }}
      </p>
      <p v-if="busy === 'redist'" class="mt-1 text-xs text-ink-400">
        {{ $t('entryAiPanel.公众号长_taenq1') }}
      </p>

      <div v-if="redistResult" class="mt-2 text-xs border border-ink-200 rounded-lg p-2.5 bg-ink-50">
        <div class="flex items-start justify-between gap-2">
          <div class="min-w-0">
            <div class="text-ink-800 font-medium break-words">{{ redistResult.title }}</div>
            <div class="text-ink-400 mt-0.5">
              {{ redistResult.channel_label }} · {{ redistResult.chars }} {{ $t('entryAiPanel.字_1pyye6') }} {{ redistResult.limit }}
            </div>
          </div>
          <button class="btn-ghost text-xs px-2 py-0.5 shrink-0" @click="copyRedist">
            {{ copied ? $t('entryAiPanel.已复制_e6ywr') : $t('entryAiPanel.复制全文_bkscdk') }}
          </button>
        </div>

        <p v-if="redistResult.over_limit" class="mt-1.5 text-red-600">
          {{ $t('entryAiPanel.超出字数_1g8fqa') }}
        </p>

        <div class="mt-1.5 max-h-56 overflow-auto text-ink-700 leading-relaxed">
          <RichTextContent :content="redistResult.body" format="markdown" />
        </div>

        <div v-if="redistResult.tags.length" class="mt-1.5 flex flex-wrap gap-1">
          <span
            v-for="t in redistResult.tags"
            :key="t"
            class="px-1.5 py-0.5 rounded bg-white border border-ink-200 text-ink-600"
          >#{{ t }}</span>
        </div>

        <p v-if="redistResult.notes" class="mt-1.5 text-ink-500 leading-relaxed">
          {{ $t('entryAiPanel.改动说明_1fmsam') }}{{ redistResult.notes }}
        </p>
      </div>
    </div>

    <!-- AI 配图 -->
    <div class="border-t border-ink-200 pt-3 mt-3">
      <div class="flex items-center justify-between gap-2">
        <span class="text-xs font-medium text-ink-700">{{ $t('entryAiPanel.text_11r39l') }}</span>
        <div class="flex gap-1">
          <button
            v-for="a in ILL_ASPECTS"
            :key="a.key"
            class="px-2 py-0.5 text-xs rounded-md border transition-colors"
            :class="illAspect === a.key
              ? 'bg-ink-900 text-white border-ink-900'
              : 'bg-white text-ink-600 border-ink-200 hover:border-ink-400'"
            @click="illAspect = a.key"
          >{{ a.label }}</button>
        </div>
        <div class="flex gap-1">
          <button
            v-for="st in ILL_STYLES"
            :key="st.key"
            class="px-2 py-0.5 text-xs rounded-md border transition-colors"
            :class="illStyle === st.key
              ? 'bg-ink-900 text-white border-ink-900'
              : 'bg-white text-ink-600 border-ink-200 hover:border-ink-400'"
            @click="illStyle = st.key"
          >{{ st.label }}</button>
        </div>
        <button
          class="btn-ghost text-xs px-2 py-0.5"
          :disabled="!canEntryOp"
          :aria-label="$t('entryAiPanel.生成配图_f6v5k2')"
          @click="makeIllustration"
        >
          {{ busy === 'illustration' ? $t('entryAiPanel.生成中_f6jfoq') : $t('entryAiPanel.生成_kgk1') }}
        </button>
      </div>

      <p v-if="!entryId" class="mt-1 text-xs text-ink-400">{{ $t('entryAiPanel.先保存一_1yxolh') }}</p>
      <p v-else-if="!illustration" class="mt-1 text-xs text-ink-400">
        {{ $t('entryAiPanel.读正文语_wz3vgy') }}
      </p>
      <p v-if="busy === 'illustration'" class="mt-1 text-xs text-ink-400">
        {{ $t('entryAiPanel.生图约_ncui7q') }}
      </p>

      <div v-if="illustration" class="mt-2 text-xs border border-ink-200 rounded-lg p-2.5 bg-ink-50">
        <img :src="illustration.url" :alt="illustration.alt"
             class="w-full rounded-md border border-ink-200 mb-2" />
        <div class="text-ink-400">
          {{ illustration.width }}×{{ illustration.height }} ·
          {{ Math.round(illustration.size / 1024) }} KB · {{ illustration.model }}
        </div>
        <div class="mt-1 text-ink-600 break-words">alt：{{ illustration.alt }}</div>
        <div class="mt-2 flex flex-wrap gap-1">
          <button class="btn-ghost text-xs px-2 py-0.5" :disabled="busy === 'attach'"
                  @click="attachIllustration('og_image')">
            {{ illAttached === 'og_image' ? $t('entryAiPanel.已设为分_agaqbv') : $t('entryAiPanel.设为分享_1ndsxo') }}
          </button>
          <button class="btn-ghost text-xs px-2 py-0.5" :disabled="busy === 'attach'"
                  @click="attachIllustration('body_head')">
            {{ illAttached === 'body_head' ? $t('entryAiPanel.已插入正_p3sjux') : $t('entryAiPanel.插入正文_yx8n3') }}
          </button>
          <a :href="illustration.url" target="_blank" class="btn-ghost text-xs px-2 py-0.5">{{ $t('entryAiPanel.看原图_huetm') }}</a>
        </div>
      </div>
    </div>
    <!-- AI 视频 -->
    <div class="border-t border-ink-200 pt-3 mt-3">
      <div class="flex items-center justify-between gap-2">
        <span class="text-xs font-medium text-ink-700">{{ $t('entryAiPanel.text_11q64j') }}</span>
        <div class="flex gap-1">
          <button
            v-for="m in VID_MODES"
            :key="m.key"
            class="px-2 py-0.5 text-xs rounded-md border transition-colors"
            :class="vidMode === m.key
              ? 'bg-ink-900 text-white border-ink-900'
              : 'bg-white text-ink-600 border-ink-200 hover:border-ink-400'"
            @click="vidMode = m.key"
          >{{ m.label }}</button>
        </div>
      </div>

      <div class="flex items-center gap-1 mt-1.5">
        <button
          v-for="r in VID_RATIOS"
          :key="r.key"
          class="px-2 py-0.5 text-xs rounded-md border transition-colors"
          :class="vidRatio === r.key
            ? 'bg-ink-900 text-white border-ink-900'
            : 'bg-white text-ink-600 border-ink-200 hover:border-ink-400'"
          @click="vidRatio = r.key"
        >{{ r.label }}</button>
        <span class="text-xs text-ink-300 mx-0.5">|</span>
        <button
          v-for="d in VID_DURATIONS"
          :key="d"
          class="px-2 py-0.5 text-xs rounded-md border transition-colors"
          :class="vidDuration === d
            ? 'bg-ink-900 text-white border-ink-900'
            : 'bg-white text-ink-600 border-ink-200 hover:border-ink-400'"
          @click="vidDuration = d"
        >{{ d }}s</button>
        <button
          class="btn-ghost text-xs px-2 py-0.5 ml-auto"
          :disabled="!canEntryOp"
          :aria-label="$t('entryAiPanel.生成视频_f6u8f0')"
          @click="makeVideo"
        >
          {{ busy === 'video' ? $t('entryAiPanel.提交中_cx3q0d') : $t('entryAiPanel.生成_kgk1') }}
        </button>
      </div>

      <p v-if="!entryId" class="mt-1 text-xs text-ink-400">{{ $t('entryAiPanel.先保存一_1b0xlk') }}</p>
      <p v-else-if="!videoJob" class="mt-1 text-xs text-ink-400">
        {{ vidMode === 'i2v'
          ? $t('entryAiPanel.拿上面那_l0yktb')
          : $t('entryAiPanel.按正文语_1jx87l') }}
      </p>
      <p v-if="vidRunning" class="mt-1 text-xs text-ink-400">
        {{ vidStatusText }}{{ $t('entryAiPanel.text_1o709s') }}
      </p>

      <div v-if="videoJob" class="mt-2 text-xs border border-ink-200 rounded-lg p-2.5 bg-ink-50">
        <video
          v-if="videoJob.url"
          :src="videoJob.url"
          :poster="videoJob.cover_url || undefined"
          controls
          preload="metadata"
          class="w-full rounded-md border border-ink-200 mb-2"
        ></video>
        <div class="text-ink-400">
          {{ videoJob.mode_label }}
          <template v-if="videoJob.ratio"> · {{ videoJob.ratio }}</template>
          <template v-if="videoJob.duration"> · {{ videoJob.duration }}s</template>
          <template v-if="videoJob.size"> · {{ Math.round(videoJob.size / 1024) }} KB</template>
          <template v-if="videoJob.status !== 'succeeded'"> · {{ vidStatusText }}</template>
        </div>
        <div v-if="videoJob.error" class="mt-1 text-red-600 break-words">
          {{ videoJob.error }}
        </div>
        <div v-if="videoJob.status === 'succeeded'" class="mt-2 flex flex-wrap gap-1">
          <button
            class="btn-ghost text-xs px-2 py-0.5"
            :disabled="busy === 'video-attach' || !videoJob.cover_url"
            @click="attachVideo('og_image')"
          >
            {{ vidAttached === 'og_image' ? $t('entryAiPanel.已设为分_agaqbv') : $t('entryAiPanel.设为分享_1ndsxo') }}
          </button>
          <button
            class="btn-ghost text-xs px-2 py-0.5"
            :disabled="busy === 'video-attach'"
            @click="attachVideo('body_head')"
          >
            {{ vidAttached === 'body_head' ? $t('entryAiPanel.已插入正_p3sjux') : $t('entryAiPanel.插入正文_cxovbr') }}
          </button>
          <a
            v-if="videoJob.url"
            :href="videoJob.url"
            target="_blank"
            class="btn-ghost text-xs px-2 py-0.5"
          >{{ $t('entryAiPanel.看原片_huk7n') }}</a>
        </div>
      </div>
    </div>
  </div>
</template>
