<script setup lang="ts">
/**
 * 外部平台效果（抖音 / 小红书 / 公众号）。
 *
 * 和上面「访问趋势」不是一回事：那边是自建埋点采的站内 PV/UV，这边是平台
 * 后台给的曝光、播放、点赞、评论、收藏。两边口径不同，所以不做加总，只在
 * 这一块里单独说清楚「哪个平台值得继续投」。
 *
 * 数据靠补录进来 —— 平台没有统一 API，运营从后台复制那张表格粘进来最快，
 * 所以这里接受 tab 或逗号分隔、中文表头、1.2万 这种写法。解析交给后端做
 * （别名和单位换算只维护一份），前端只管切行。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '@/lib/api'

const props = defineProps<{ days: number }>()

interface PlatformRow {
  platform: string
  label: string
  posts: number
  impressions: number
  views: number
  clicks: number
  engagement: number
  follows: number
  conversions: number
  engagement_rate: number
}

interface EntryRow {
  entry_id: number
  title: string
  platform: string
  platform_label: string
  external_url: string
  last_date: string
  impressions: number
  views: number
  engagement: number
  follows: number
  conversions: number
  engagement_rate: number
}

interface Overview {
  days: number
  since: string
  has_data: boolean
  totals: {
    impressions: number
    views: number
    clicks: number
    engagement: number
    follows: number
    conversions: number
    posts: number
    engagement_rate: number
  }
  platforms: PlatformRow[]
  entries: EntryRow[]
  platform_options: { key: string; label: string }[]
  hint: string
}

const data = ref<Overview | null>(null)
const loading = ref(false)
const error = ref('')

const showImport = ref(false)
const importText = ref('')
const importSource = ref('manual')
const importing = ref(false)
const importMsg = ref('')
const importErr = ref('')

const SAMPLE = [
  '平台\t日期\t标题\t曝光\t播放\t点赞\t评论\t分享\t收藏\t涨粉',
  '抖音\t2026-12-14\t你的文章标题\t1.2万\t3400\t320\t45\t12\t60\t8',
].join('\n')

const hasData = computed(() => !!data.value?.has_data)

function fmt(n: number | undefined | null): string {
  const v = Number(n || 0)
  if (!v) return '0'
  if (v >= 10000) {
    const w = v / 10000
    return `${w >= 10 ? Math.round(w) : w.toFixed(1)}万`
  }
  return v.toLocaleString()
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const { data: d } = await api.get('/api/v1/cms/ai/stats/channel-metrics', {
      params: { days: props.days },
    })
    data.value = d as Overview
  } catch (e: any) {
    error.value = e?.response?.data?.detail || '加载外部平台效果失败'
  } finally {
    loading.value = false
  }
}

watch(() => props.days, load)
onMounted(load)

function parseTable(text: string): Record<string, string>[] {
  const lines = text
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean)
  if (lines.length < 2) return []
  const sep = lines[0].includes('\t') ? '\t' : ','
  const head = lines[0].split(sep).map((h) => h.trim().replace(/^"|"$/g, ''))
  const rows: Record<string, string>[] = []
  for (const line of lines.slice(1)) {
    const cells = line.split(sep).map((c) => c.trim().replace(/^"|"$/g, ''))
    const row: Record<string, string> = {}
    head.forEach((h, i) => {
      if (h) row[h] = cells[i] ?? ''
    })
    rows.push(row)
  }
  return rows
}

async function submitImport() {
  importErr.value = ''
  importMsg.value = ''
  const rows = parseTable(importText.value)
  if (!rows.length) {
    importErr.value = '至少要有表头和一行数据'
    return
  }
  importing.value = true
  try {
    const { data: r } = await api.post('/api/v1/cms/ai/stats/channel-metrics', {
      source: importSource.value,
      rows,
    })
    const parts = [`已写入 ${r.imported} 行`]
    if (r.unresolved_count) {
      parts.push(`${r.unresolved_count} 行标题没对上已有内容，已记为账号整体数据`)
    }
    if (r.skipped?.length) parts.push(`${r.skipped.length} 行被跳过：${r.skipped[0]}`)
    importMsg.value = parts.join('；')
    importText.value = ''
    await load()
  } catch (e: any) {
    importErr.value = e?.response?.data?.detail || '写入失败'
  } finally {
    importing.value = false
  }
}
</script>

<template>
  <div class="space-y-4">
    <div class="card">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div class="text-[14px] font-medium text-ink-900">外部平台效果</div>
          <p class="mt-1 max-w-2xl text-[12px] leading-5 text-ink-400">
            抖音、小红书、公众号后台的曝光与互动。这是站外口径，不和上面的站内 PV 相加 ——
            两边去重方式和口径本来就不同。
          </p>
        </div>
        <button class="btn btn-secondary" type="button" @click="showImport = !showImport">
          {{ showImport ? '收起' : '补录数据' }}
        </button>
      </div>

      <div v-if="showImport" class="mt-3 rounded-lg border border-ink-100 p-3">
        <div class="mb-2 flex flex-wrap items-center gap-3 text-[12px] text-ink-500">
          <span>从平台后台把那张表复制粘贴进来，tab 或逗号分隔都行，中文表头、1.2万 都能识别。</span>
          <select v-model="importSource" class="input h-8 w-36 text-[12px]">
            <option value="manual">后台补录</option>
            <option value="import">批量导入</option>
            <option value="api">平台接口</option>
          </select>
        </div>
        <textarea
          v-model="importText"
          class="input h-32 w-full font-mono text-[12px]"
          :placeholder="SAMPLE"
        />
        <div class="mt-2 flex flex-wrap items-center gap-3">
          <button class="btn btn-primary" type="button" :disabled="importing" @click="submitImport">
            {{ importing ? '写入中…' : '写入' }}
          </button>
          <button
            class="text-[12px] text-ink-500 underline"
            type="button"
            @click="importText = SAMPLE"
          >
            填入示例
          </button>
          <span v-if="importMsg" class="text-[12px] text-emerald-600">{{ importMsg }}</span>
          <span v-if="importErr" class="text-[12px] text-rose-600">{{ importErr }}</span>
        </div>
        <p class="mt-2 text-[11px] text-ink-400">
          同一天、同一平台、同一条内容重复导入会整行覆盖，不会翻倍。标题对不上内容时记为账号整体数据。
        </p>
      </div>

      <div v-if="error" class="mt-3 text-[12px] text-rose-600">{{ error }}</div>
      <div v-else-if="loading && !data" class="mt-3 text-[12px] text-ink-400">加载中…</div>
      <div v-else-if="!hasData" class="mt-3 rounded-lg bg-ink-50 px-3 py-4 text-[12px] leading-6 text-ink-500">
        还没有外部平台数据。点右上角「补录数据」，把抖音或小红书后台那张表粘进来就能看到效果。
      </div>
    </div>

    <template v-if="hasData">
      <div class="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <div class="card">
          <div class="text-[12px] text-ink-500">总曝光</div>
          <div class="mt-1 text-2xl font-medium text-ink-900">
            {{ fmt(data?.totals.impressions) }}
          </div>
          <div class="mt-1 text-[12px] text-ink-400">播放 {{ fmt(data?.totals.views) }}</div>
        </div>
        <div class="card">
          <div class="text-[12px] text-ink-500">总互动</div>
          <div class="mt-1 text-2xl font-medium text-ink-900">
            {{ fmt(data?.totals.engagement) }}
          </div>
          <div class="mt-1 text-[12px] text-ink-400">点赞+评论+分享+收藏</div>
        </div>
        <div class="card">
          <div class="text-[12px] text-ink-500">互动率</div>
          <div class="mt-1 text-2xl font-medium text-ink-900">
            {{ data?.totals.engagement_rate ?? 0 }}%
          </div>
          <div class="mt-1 text-[12px] text-ink-400">互动 / 曝光</div>
        </div>
        <div class="card">
          <div class="text-[12px] text-ink-500">涨粉 / 转化</div>
          <div class="mt-1 text-2xl font-medium text-ink-900">
            {{ fmt(data?.totals.follows) }}
          </div>
          <div class="mt-1 text-[12px] text-ink-400">
            转化 {{ fmt(data?.totals.conversions) }}
          </div>
        </div>
      </div>

      <div class="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        <div v-for="p in data?.platforms" :key="p.platform" class="card">
          <div class="flex items-center justify-between">
            <span class="text-[14px] font-medium text-ink-900">{{ p.label }}</span>
            <span class="text-[12px] text-ink-400">{{ p.posts }} 条内容</span>
          </div>
          <div class="mt-3 flex items-end gap-4">
            <div>
              <div class="text-[11px] text-ink-400">曝光</div>
              <div class="text-lg font-medium tabular-nums text-ink-900">
                {{ fmt(p.impressions) }}
              </div>
            </div>
            <div>
              <div class="text-[11px] text-ink-400">互动</div>
              <div class="text-lg font-medium tabular-nums text-ink-900">
                {{ fmt(p.engagement) }}
              </div>
            </div>
            <div>
              <div class="text-[11px] text-ink-400">互动率</div>
              <div
                class="text-lg font-medium tabular-nums"
                :class="p.engagement_rate >= 3 ? 'text-emerald-600' : 'text-ink-900'"
              >
                {{ p.engagement_rate }}%
              </div>
            </div>
          </div>
          <div class="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[12px] text-ink-400">
            <span>播放 {{ fmt(p.views) }}</span>
            <span>涨粉 {{ fmt(p.follows) }}</span>
            <span>转化 {{ fmt(p.conversions) }}</span>
          </div>
        </div>
      </div>

      <div class="card overflow-x-auto">
        <div class="mb-3 flex items-center justify-between">
          <div class="text-[14px] font-medium text-ink-900">内容 × 平台效果</div>
          <span class="text-[12px] text-ink-400">近 {{ data?.days }} 天 · 按曝光排序</span>
        </div>
        <table class="w-full text-[13px]">
          <thead>
            <tr class="border-b border-ink-100 text-left text-[12px] text-ink-500">
              <th class="py-2 pr-3 font-normal">内容</th>
              <th class="px-2 py-2 font-normal">平台</th>
              <th class="px-2 py-2 text-right font-normal">曝光</th>
              <th class="px-2 py-2 text-right font-normal">播放</th>
              <th class="px-2 py-2 text-right font-normal">互动</th>
              <th class="px-2 py-2 text-right font-normal">互动率</th>
              <th class="px-2 py-2 text-right font-normal">转化</th>
              <th class="px-2 py-2 font-normal">最近</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="(r, i) in data?.entries"
              :key="`${r.entry_id}-${r.platform}-${i}`"
              class="border-b border-ink-50 last:border-0"
            >
              <td class="max-w-[280px] py-2.5 pr-3">
                <a
                  v-if="r.external_url"
                  :href="r.external_url"
                  target="_blank"
                  rel="noopener"
                  class="block truncate text-ink-900 underline decoration-ink-200 hover:decoration-ink-900"
                  :title="r.title"
                >
                  {{ r.title || '（无标题）' }}
                </a>
                <span v-else class="block truncate text-ink-700" :title="r.title">
                  {{ r.title || '（无标题）' }}
                </span>
              </td>
              <td class="px-2 py-2.5 text-ink-500">{{ r.platform_label }}</td>
              <td class="px-2 py-2.5 text-right tabular-nums">{{ fmt(r.impressions) }}</td>
              <td class="px-2 py-2.5 text-right tabular-nums text-ink-600">{{ fmt(r.views) }}</td>
              <td class="px-2 py-2.5 text-right tabular-nums text-ink-600">{{ fmt(r.engagement) }}</td>
              <td
                class="px-2 py-2.5 text-right tabular-nums"
                :class="r.engagement_rate >= 3 ? 'text-emerald-600' : 'text-ink-600'"
              >
                {{ r.engagement_rate }}%
              </td>
              <td class="px-2 py-2.5 text-right tabular-nums text-ink-600">
                {{ fmt(r.conversions) }}
              </td>
              <td class="px-2 py-2.5 text-[12px] text-ink-400">{{ r.last_date }}</td>
            </tr>
          </tbody>
        </table>
        <p class="mt-3 text-[12px] text-ink-400">{{ data?.hint }}</p>
      </div>
    </template>
  </div>
</template>