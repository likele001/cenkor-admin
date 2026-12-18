<script setup lang="ts">
/**
 * GEO 覆盖度体检：内容能不能被 AI 答案引擎直接引用。
 *
 * 只盘点站内已发布内容里答案卡（摘要 / 问答对 / 实体 / 引用提示）备齐了多少，
 * 不做外部抓取。答案卡在条目编辑页的 AI 面板生成，这里给出覆盖率、完整度和
 * 待补缺口，按分数从低到高排，最该补的先看到。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '@/lib/api'

interface GeoEntry {
  entry_id: number
  title: string
  slug: string
  category_name: string
  published_at: string | null
  score: number
  faq_count: number
  missing: string[]
}

interface Gap {
  entry_id: number
  title: string
  slug: string
  category_name: string
  published_at: string | null
}

interface GeoSummary {
  published: number
  with_geo: number
  coverage: number
  faq_total: number
  avg_faq: number
  with_answer: number
  faq_enough: number
  with_entities: number
  with_citation: number
  score_avg: number
}

interface GeoHealth {
  summary: GeoSummary
  entries: GeoEntry[]
  gaps: Gap[]
  field_labels: string[]
}

const data = ref<GeoHealth | null>(null)
const loading = ref(false)
const error = ref('')

const metrics = computed(() => {
  const s = data.value?.summary
  if (!s) return []
  const base = s.published || 1
  return [
    { label: '答案摘要', ok: s.with_answer, total: s.published, pct: Math.round(s.with_answer / base * 100) },
    { label: '问答对 ≥2', ok: s.faq_enough, total: s.published, pct: Math.round(s.faq_enough / base * 100) },
    { label: '关键实体', ok: s.with_entities, total: s.published, pct: Math.round(s.with_entities / base * 100) },
    { label: '引用提示', ok: s.with_citation, total: s.published, pct: Math.round(s.with_citation / base * 100) },
  ]
})

function scoreClass(score: number): string {
  if (score >= 80) return 'text-emerald-600'
  if (score >= 50) return 'text-amber-600'
  return 'text-rose-600'
}

function barClass(score: number): string {
  if (score >= 80) return 'bg-emerald-500'
  if (score >= 50) return 'bg-amber-500'
  return 'bg-rose-400'
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const { data: d } = await api.get('/api/v1/cms/ai/geo-health', { params: { limit: 50 } })
    data.value = d as GeoHealth
  } catch (e: any) {
    error.value = e?.response?.data?.detail || '加载 GEO 体检失败'
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="space-y-4">
    <div class="card">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div class="text-[14px] font-medium text-ink-900">AI 检索准备度（GEO）</div>
          <p class="mt-1 max-w-2xl text-[12px] leading-5 text-ink-400">
            盘点已发布内容里，哪些已经备齐「答案摘要 + 问答对 + 关键实体」，能被 AI 答案引擎直接复述。
          </p>
        </div>
      </div>

      <div v-if="error" class="mt-3 text-[12px] text-rose-600">{{ error }}</div>
      <div v-else-if="loading && !data" class="mt-3 text-[12px] text-ink-400">加载中…</div>

      <template v-if="data">
        <div class="mt-4 grid grid-cols-2 gap-4 lg:grid-cols-4">
          <div class="col-span-2 card">
            <div class="text-[12px] text-ink-500">答案卡覆盖率</div>
            <div class="mt-1 text-2xl font-medium text-ink-900">
              {{ data.summary.with_geo }}<span class="text-[14px] text-ink-400"> / {{ data.summary.published }} 篇</span>
            </div>
            <div class="mt-2 h-2 rounded bg-ink-100">
              <div class="h-2 rounded bg-emerald-500" :style="{ width: `${data.summary.coverage}%` }" />
            </div>
            <div class="mt-1 text-[12px] text-ink-400">{{ data.summary.coverage }}% · 平均完整度 {{ data.summary.score_avg }} 分</div>
          </div>
          <div v-for="m in metrics" :key="m.label" class="card">
            <div class="text-[12px] text-ink-500">{{ m.label }}</div>
            <div class="mt-1 text-xl font-medium text-ink-900">{{ m.ok }}</div>
            <div class="mt-1 text-[12px] text-ink-400">{{ m.pct }}% 达标</div>
          </div>
        </div>
      </template>
    </div>

    <template v-if="data">
      <!-- 已配答案卡：完整度明细，低分在前 -->
      <div v-if="data.entries.length" class="card">
        <div class="mb-3 flex items-center justify-between">
          <div class="text-[14px] font-medium text-ink-900">已配答案卡 · 完整度</div>
          <span class="text-[12px] text-ink-400">{{ data.entries.length }} 篇</span>
        </div>
        <ul class="space-y-3">
          <li v-for="it in data.entries" :key="it.entry_id">
            <RouterLink
              :to="`/cms/entries/${it.entry_id}`"
              class="block truncate text-[13px] text-ink-900 hover:underline"
              :title="it.title"
            >
              {{ it.title }}
            </RouterLink>
            <div class="mt-1 flex items-center gap-3">
              <div class="h-1.5 flex-1 rounded bg-ink-100">
                <div class="h-1.5 rounded" :class="barClass(it.score)" :style="{ width: `${it.score}%` }" />
              </div>
              <span class="text-[12px] tabular-nums" :class="scoreClass(it.score)">{{ it.score }} 分</span>
              <span class="text-[11px] text-ink-400">{{ it.faq_count }} 组问答</span>
              <span v-for="m in it.missing" :key="m" class="rounded bg-ink-50 px-1.5 py-0.5 text-[11px] text-ink-500">
                缺 {{ m }}
              </span>
            </div>
          </li>
        </ul>
      </div>

      <!-- 缺口：还没配答案卡 -->
      <div class="card">
        <div class="mb-3 flex items-center justify-between">
          <div class="text-[14px] font-medium text-ink-900">待补答案卡</div>
          <span class="text-[12px] text-ink-400">最近发布的 {{ data.gaps.length }} 篇</span>
        </div>
        <div v-if="!data.gaps.length" class="py-3 text-center text-[12px] text-ink-400">
          已发布内容都配好了答案卡
        </div>
        <ul v-else class="grid grid-cols-1 gap-2 md:grid-cols-2">
          <li
            v-for="g in data.gaps"
            :key="g.entry_id"
            class="flex items-center justify-between gap-2 rounded-lg bg-ink-50 px-3 py-2"
          >
            <RouterLink
              :to="`/cms/entries/${g.entry_id}`"
              class="min-w-0 flex-1 truncate text-[12px] text-ink-700 hover:text-ink-900"
              :title="g.title"
            >
              {{ g.title }}
            </RouterLink>
            <span v-if="g.category_name" class="shrink-0 text-[11px] text-ink-400">{{ g.category_name }}</span>
          </li>
        </ul>
      </div>
    </template>
  </div>
</template>