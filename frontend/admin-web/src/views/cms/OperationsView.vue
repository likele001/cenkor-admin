<script setup lang="ts">
/**
 * 运营看板：一屏看「机器今天干了多少活」。
 *
 * 与「内容效果」页分工：
 * - 本页：产量 / AI 用量 / 采集 / 收录推送 / 工作流
 * - 内容效果：PV / UV / 停留 / 转化
 * 两种口径不混在一起，避免用一个数字解释两类问题。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '@/lib/api'
import CalendarPanel from '@/components/cms/CalendarPanel.vue'

interface AiRow {
  kind: string
  count: number
  cost: number
}

interface Production {
  days: number
  entries: Record<string, number>
  new_in_window: number
  push: Record<string, number>
  ai: AiRow[]
  workflow: Record<string, number>
  collect_pending: number
}

interface Overview {
  overview?: {
    pv?: number
    uv?: number
    conversions?: number
    has_data?: boolean
  }
}

interface PublishJob {
  id: number
  entry_id: number
  channel: string
  channel_name: string
  status: string
  error: string | null
  created_at: string | null
}

const loading = ref(false)
const error = ref('')
const days = ref(7)
const prod = ref<Production | null>(null)
const overview = ref<Overview | null>(null)
const jobs = ref<PublishJob[]>([])

const statusText: Record<string, string> = {
  draft: '草稿',
  pending_review: '待审核',
  approved: '已通过',
  published: '已发布',
  archived: '已下线',
  success: '成功',
  pending: '待处理',
  failed: '失败',
  running: '运行中',
  halted: '已叫停',
  ok: '成功',
}

const entryRows = computed(() => {
  const data = prod.value?.entries || {}
  return Object.keys(data).map((k) => ({ key: k, label: statusText[k] || k, n: data[k] }))
})

const pushRows = computed(() => {
  const data = prod.value?.push || {}
  return Object.keys(data).map((k) => ({ key: k, label: statusText[k] || k, n: data[k] }))
})

const workflowRows = computed(() => {
  const data = prod.value?.workflow || {}
  return Object.keys(data).map((k) => ({ key: k, label: statusText[k] || k, n: data[k] }))
})

const aiTotal = computed(() =>
  (prod.value?.ai || []).reduce((sum, r) => sum + r.count, 0),
)
const aiCost = computed(() =>
  (prod.value?.ai || []).reduce((sum, r) => sum + r.cost, 0),
)

const socialJobs = computed(() =>
  jobs.value.filter((j) => ['douyin', 'xiaohongshu'].includes(j.channel)),
)

function maxOf(rows: { n: number }[]): number {
  return Math.max(1, ...rows.map((r) => r.n))
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [p, o, j] = await Promise.all([
      api.get('/api/v1/cms/ai/stats/production', { params: { days: days.value } }),
      api.get('/api/v1/cms/ai/stats/overview', { params: { days: days.value } }),
      api.get('/api/v1/cms/ai/publish/jobs', { params: { limit: 50 } }),
    ])
    prod.value = p.data
    overview.value = o.data
    jobs.value = j.data.items || []
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="space-y-5">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 class="text-lg font-medium text-ink-900">运营看板</h1>
        <p class="mt-1 text-[13px] text-ink-500">
          内容生产、AI 用量、收录推送与多平台分发一屏查看。
        </p>
      </div>
      <div class="flex items-center gap-2">
        <select v-model.number="days" class="input text-[13px]" @change="load">
          <option :value="7">近 7 天</option>
          <option :value="30">近 30 天</option>
          <option :value="90">近 90 天</option>
        </select>
        <button class="btn btn-ghost" :disabled="loading" @click="load">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
      </div>
    </div>

    <div v-if="error" class="card border-red-200 bg-red-50 text-[13px] text-red-700">{{ error }}</div>

    <div class="grid grid-cols-2 gap-4 lg:grid-cols-4">
      <div class="card">
        <div class="text-[12px] text-ink-500">窗口内新增内容</div>
        <div class="mt-1 text-2xl font-medium text-ink-900">{{ prod?.new_in_window ?? '—' }}</div>
      </div>
      <div class="card">
        <div class="text-[12px] text-ink-500">已发布总量</div>
        <div class="mt-1 text-2xl font-medium text-ink-900">{{ prod?.entries?.published ?? '—' }}</div>
      </div>
      <div class="card">
        <div class="text-[12px] text-ink-500">AI 调用次数</div>
        <div class="mt-1 text-2xl font-medium text-ink-900">{{ aiTotal }}</div>
      </div>
      <div class="card">
        <div class="text-[12px] text-ink-500">AI 成本（元）</div>
        <div class="mt-1 text-2xl font-medium text-ink-900">{{ aiCost.toFixed(2) }}</div>
      </div>
    </div>

    <div class="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <div class="card space-y-3">
        <div class="flex items-center justify-between">
          <h2 class="text-[15px] font-medium text-ink-900">内容状态</h2>
          <RouterLink to="/cms/entries" class="text-[12px] text-brand-600 hover:underline">去内容库</RouterLink>
        </div>
        <div v-if="!entryRows.length" class="text-[13px] text-ink-400">暂无数据</div>
        <div v-for="r in entryRows" :key="r.key" class="space-y-1">
          <div class="flex items-center justify-between text-[12px] text-ink-600">
            <span>{{ r.label }}</span>
            <span>{{ r.n }}</span>
          </div>
          <div class="h-2 rounded bg-ink-100">
            <div class="h-2 rounded bg-brand-500" :style="{ width: (r.n / maxOf(entryRows)) * 100 + '%' }"></div>
          </div>
        </div>
      </div>

      <div class="card space-y-3">
        <div class="flex items-center justify-between">
          <h2 class="text-[15px] font-medium text-ink-900">收录推送队列</h2>
          <RouterLink to="/cms/delivery" class="text-[12px] text-brand-600 hover:underline">去推送管理</RouterLink>
        </div>
        <div v-if="!pushRows.length" class="text-[13px] text-ink-400">暂无推送记录</div>
        <div v-for="r in pushRows" :key="r.key" class="space-y-1">
          <div class="flex items-center justify-between text-[12px] text-ink-600">
            <span>{{ r.label }}</span>
            <span>{{ r.n }}</span>
          </div>
          <div class="h-2 rounded bg-ink-100">
            <div
              class="h-2 rounded"
              :class="r.key === 'failed' ? 'bg-red-500' : r.key === 'success' ? 'bg-emerald-500' : 'bg-amber-500'"
              :style="{ width: (r.n / maxOf(pushRows)) * 100 + '%' }"
            ></div>
          </div>
        </div>
      </div>

      <div class="card space-y-3">
        <div class="flex items-center justify-between">
          <h2 class="text-[15px] font-medium text-ink-900">AI 调用分布</h2>
          <RouterLink to="/cms/ai-usage" class="text-[12px] text-brand-600 hover:underline">去 AI 用量</RouterLink>
        </div>
        <div v-if="!prod?.ai?.length" class="text-[13px] text-ink-400">窗口内暂无 AI 调用</div>
        <div v-for="r in prod?.ai || []" :key="r.kind" class="flex items-center justify-between text-[12px] text-ink-600">
          <span>{{ r.kind }}</span>
          <span>{{ r.count }} 次 · ¥{{ r.cost.toFixed(2) }}</span>
        </div>
      </div>

      <div class="card space-y-3">
        <div class="flex items-center justify-between">
          <h2 class="text-[15px] font-medium text-ink-900">工作流与采集</h2>
          <RouterLink to="/cms/ai-workflow" class="text-[12px] text-brand-600 hover:underline">去工作流</RouterLink>
        </div>
        <div class="flex items-center justify-between text-[12px] text-ink-600">
          <span>采集箱待处理</span>
          <span>{{ prod?.collect_pending ?? '—' }}</span>
        </div>
        <div v-for="r in workflowRows" :key="r.key" class="flex items-center justify-between text-[12px] text-ink-600">
          <span>工作流 · {{ r.label }}</span>
          <span>{{ r.n }}</span>
        </div>
      </div>
    </div>

    <CalendarPanel />

    <div class="card space-y-3">
      <div class="flex items-center justify-between">
        <h2 class="text-[15px] font-medium text-ink-900">多平台分发</h2>
        <RouterLink to="/cms/publish-channels" class="text-[12px] text-brand-600 hover:underline">去分发渠道</RouterLink>
      </div>
      <p class="text-[12px] text-ink-500">
        抖音 / 小红书 / 快手只生成成品文案，不代登录、不代发；公众号走草稿箱接口，发布前人工确认。
      </p>
      <div v-if="!socialJobs.length" class="text-[13px] text-ink-400">暂无社交平台分发任务</div>
      <div v-for="j in socialJobs" :key="j.id" class="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-ink-50 px-3 py-2 text-[12px] text-ink-600">
        <span>#{{ j.entry_id }} · {{ j.channel_name }}</span>
        <span class="rounded px-1.5 py-0.5" :class="j.status === 'success' ? 'bg-emerald-50 text-emerald-700' : j.status === 'failed' ? 'bg-red-50 text-red-700' : 'bg-amber-50 text-amber-700'">
          {{ statusText[j.status] || j.status }}
        </span>
        <span v-if="j.error" class="w-full text-red-600">{{ j.error }}</span>
      </div>
    </div>
  </div>
</template>
