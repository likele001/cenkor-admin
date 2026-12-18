<script setup lang="ts">
/**
 * 内容排期日历。
 *
 * 只做时间轴上的回看：哪些日子已定稿、哪些日子排了定时发布、还有哪些草稿
 * 没安排时间。改期、发布都在条目编辑页完成，这里不提供写操作。
 *
 * 归日口径由后端给好：scheduled_at 归「排期」，published_at 归「已发布」，
 * 两个都没有的进未排期草稿桶。前端只按返回的 days 分组渲染。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '@/lib/api'

interface CalendarItem {
  entry_id: number
  title: string
  slug: string
  status: string
  kind: 'scheduled' | 'published' | 'draft'
  scheduled_at: string | null
  published_at: string | null
  category_name: string
  ai_origin: string | null
  channels: string[]
}

interface CalendarData {
  month: string
  today: string
  first: string
  last: string
  days: Record<string, CalendarItem[]>
  unscheduled: CalendarItem[]
  summary: { scheduled: number; published: number; unscheduled: number }
}

const CHANNEL_LABEL: Record<string, string> = {
  douyin: '抖音',
  xiaohongshu: '小红书',
  wechat_mp: '公众号',
  shipinhao: '视频号',
  bilibili: 'B站',
  linkedin: 'LinkedIn',
  webhook: 'Webhook',
}

const data = ref<CalendarData | null>(null)
const month = ref('')
const loading = ref(false)
const error = ref('')

const WEEK = ['一', '二', '三', '四', '五', '六', '日']

function dateKey(y: number, m: number, d: number): string {
  return `${y}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}`
}

interface Cell {
  key: string
  day: number
  inMonth: boolean
  items: CalendarItem[]
  isToday: boolean
}

const cells = computed<Cell[]>(() => {
  if (!month.value) return []
  const [y, m] = month.value.split('-').map(Number)
  const first = new Date(y, m - 1, 1)
  const daysInMonth = new Date(y, m, 0).getDate()
  // 周一为一周起点：getDay 周日=0，换算成周一=0
  const lead = (first.getDay() + 6) % 7
  const list: Cell[] = []
  for (let i = 0; i < lead; i++) list.push({ key: '', day: 0, inMonth: false, items: [], isToday: false })
  for (let d = 1; d <= daysInMonth; d++) {
    const key = dateKey(y, m, d)
    list.push({
      key,
      day: d,
      inMonth: true,
      items: data.value?.days[key] || [],
      isToday: key === data.value?.today,
    })
  }
  return list
})

function kindClass(kind: string): string {
  if (kind === 'scheduled') return 'border-blue-200 bg-blue-50 text-blue-700'
  if (kind === 'published') return 'border-emerald-200 bg-emerald-50 text-emerald-700'
  return 'border-ink-100 bg-ink-50 text-ink-600'
}

function shift(delta: number) {
  const [y, m] = month.value.split('-').map(Number)
  const dt = new Date(y, m - 1 + delta, 1)
  load(`${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}`)
}

async function load(m?: string) {
  loading.value = true
  error.value = ''
  try {
    const { data: d } = await api.get('/api/v1/cms/ai/calendar', {
      params: m ? { month: m } : {},
    })
    data.value = d as CalendarData
    month.value = d.month
  } catch (e: any) {
    error.value = e?.response?.data?.detail || '加载排期日历失败'
  } finally {
    loading.value = false
  }
}

onMounted(() => load())
</script>

<template>
  <div class="card">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <div class="text-[15px] font-medium text-ink-900">内容排期日历</div>
        <div class="mt-1 text-[12px] text-ink-400">
          定在什么日子发什么；点条目可直接进入编辑页调整。
        </div>
      </div>
      <div class="flex items-center gap-2">
        <span class="text-[12px] text-ink-500">
          排期 {{ data?.summary.scheduled ?? 0 }} · 已发 {{ data?.summary.published ?? 0 }} ·
          待安排 {{ data?.summary.unscheduled ?? 0 }}
        </span>
        <button class="btn btn-ghost h-8 px-2 text-[12px]" type="button" @click="shift(-1)">‹ 上月</button>
        <span class="min-w-[72px] text-center text-[13px] font-medium text-ink-900">{{ month }}</span>
        <button class="btn btn-ghost h-8 px-2 text-[12px]" type="button" @click="shift(1)">下月 ›</button>
      </div>
    </div>

    <div v-if="error" class="mt-3 text-[12px] text-rose-600">{{ error }}</div>
    <div v-else-if="loading && !data" class="mt-3 text-[12px] text-ink-400">加载中…</div>

    <template v-if="data">
      <div class="mt-3 grid grid-cols-7 gap-1.5">
        <div
          v-for="w in WEEK"
          :key="w"
          class="pb-1 text-center text-[12px] text-ink-400"
        >
          {{ w }}
        </div>

        <div
          v-for="(cell, i) in cells"
          :key="i"
          class="min-h-[72px] rounded-lg border p-1.5"
          :class="cell.inMonth ? 'border-ink-100' : 'border-transparent bg-transparent'"
          :title="cell.isToday ? '今天' : ''"
        >
          <div
            v-if="cell.inMonth"
            class="mb-1 text-[11px] tabular-nums"
            :class="cell.isToday ? 'font-medium text-brand-600' : 'text-ink-400'"
          >
            {{ cell.day }}
          </div>
          <div class="space-y-1">
            <RouterLink
              v-for="it in cell.items.slice(0, 3)"
              :key="it.entry_id"
              :to="`/cms/entries/${it.entry_id}`"
              class="block truncate rounded border px-1.5 py-0.5 text-[11px] leading-4"
              :class="kindClass(it.kind)"
              :title="it.title"
            >
              {{ it.title }}
            </RouterLink>
            <div v-if="cell.items.length > 3" class="px-1 text-[11px] text-ink-400">
              +{{ cell.items.length - 3 }} 条
            </div>
          </div>
        </div>
      </div>

      <div class="mt-4 border-t border-ink-50 pt-3">
        <div class="mb-2 flex items-center justify-between">
          <div class="text-[13px] font-medium text-ink-900">未排期草稿</div>
          <span class="text-[12px] text-ink-400">共 {{ data.unscheduled.length }} 条</span>
        </div>
        <div v-if="!data.unscheduled.length" class="py-3 text-center text-[12px] text-ink-400">
          所有草稿都已安排时间
        </div>
        <ul v-else class="grid grid-cols-1 gap-2 md:grid-cols-2">
          <li
            v-for="it in data.unscheduled.slice(0, 10)"
            :key="it.entry_id"
            class="flex items-center justify-between gap-2 rounded-lg bg-ink-50 px-3 py-2"
          >
            <RouterLink
              :to="`/cms/entries/${it.entry_id}`"
              class="min-w-0 flex-1 truncate text-[12px] text-ink-700 hover:text-ink-900"
              :title="it.title"
            >
              {{ it.title }}
            </RouterLink>
            <span v-if="it.category_name" class="shrink-0 text-[11px] text-ink-400">
              {{ it.category_name }}
            </span>
            <span v-if="it.ai_origin" class="shrink-0 text-[11px] text-ink-300">AI</span>
          </li>
        </ul>
      </div>
    </template>
  </div>
</template>