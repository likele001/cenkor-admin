<script setup lang="ts">
import { useI18n } from 'vue-i18n'
const { t } = useI18n()
/**
 * CMS → 站点巡检
 *
 * 一个页面管两件事：
 * 1. 巡检目标：URL 可用性探测（连续 3 次失败才告警，恢复时推「已恢复」）
 * 2. 故障事件：open / closed 历史，note 里是失败原因
 *
 * 告警通道本身在「系统 → 通知渠道」页管理，这里只做订阅事件的说明跳转。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '@/lib/api'

interface Target {
  id: number
  site_id: number
  name: string
  url: string
  method: 'GET' | 'HEAD'
  expect_status: number
  timeout_ms: number
  interval_seconds: number
  enabled: boolean
}

interface Probe {
  id: number
  ok: boolean
  status_code: number | null
  latency_ms: number
  error: string | null
  checked_at: string | null
}

interface Incident {
  id: number
  target_id: number
  target_name: string
  state: 'open' | 'closed'
  first_fail_at: string | null
  last_fail_at: string | null
  fail_count: number
  closed_at: string | null
  note: string | null
}

const targets = ref<Target[]>([])
const incidents = ref<Incident[]>([])
const loading = ref(false)
const showModal = ref(false)
const editing = ref<Target | null>(null)
const saving = ref(false)
const running = ref<number | null>(null)

const probeOpen = ref(false)
const probeTarget = ref<Target | null>(null)
const probes = ref<Probe[]>([])
const probesLoading = ref(false)

const tab = ref<'targets' | 'incidents'>('targets')

const form = ref({
  name: '',
  url: '',
  method: 'GET' as 'GET' | 'HEAD',
  expect_status: 200,
  timeout_ms: 5000,
  interval_seconds: 300,
  enabled: true,
})

const openCount = computed(() => incidents.value.filter((i) => i.state === 'open').length)

// 间隔档位：秒级探测对目标站是压力，默认 5 分钟起步
const INTERVAL_OPTIONS = [60, 300, 900, 3600, 21600, 86400]

function intervalLabel(sec: number) {
  const key: Record<number, string> = {
    60: 'iv1m', 300: 'iv5m', 900: 'iv15m', 3600: 'iv1h', 21600: 'iv6h', 86400: 'iv24h',
  }
  return key[sec] ? t(`monitor.${key[sec]}`) : `${sec}s`
}

function fmt(ts: string | null) {
  if (!ts) return '—'
  const d = new Date(ts)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

async function load() {
  loading.value = true
  try {
    const [tRes, iRes] = await Promise.all([
      api.get('/api/v1/monitor/targets'),
      api.get('/api/v1/monitor/incidents', { params: { state: 'all' } }),
    ])
    targets.value = Array.isArray(tRes.data) ? tRes.data : []
    incidents.value = Array.isArray(iRes.data) ? iRes.data : []
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('monitor.loadFailed'))
  } finally {
    loading.value = false
  }
}

function openCreate() {
  editing.value = null
  form.value = {
    name: '', url: '', method: 'GET',
    expect_status: 200, timeout_ms: 5000, interval_seconds: 300, enabled: true,
  }
  showModal.value = true
}

function openEdit(row: Target) {
  editing.value = row
  form.value = {
    name: row.name, url: row.url, method: row.method,
    expect_status: row.expect_status, timeout_ms: row.timeout_ms,
    interval_seconds: row.interval_seconds, enabled: row.enabled,
  }
  showModal.value = true
}

async function save() {
  const f = form.value
  if (!f.name.trim()) return alert(t('monitor.nameRequired'))
  if (!/^https?:\/\//i.test(f.url.trim())) return alert(t('monitor.urlRequired'))
  saving.value = true
  try {
    const payload = {
      name: f.name.trim(),
      url: f.url.trim(),
      method: f.method,
      expect_status: Number(f.expect_status) || 200,
      timeout_ms: Number(f.timeout_ms) || 5000,
      interval_seconds: Number(f.interval_seconds) || 300,
      enabled: f.enabled,
    }
    if (editing.value) {
      await api.put(`/api/v1/monitor/targets/${editing.value.id}`, payload)
    } else {
      await api.post('/api/v1/monitor/targets', payload)
    }
    showModal.value = false
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('monitor.saveFailed'))
  } finally {
    saving.value = false
  }
}

async function remove(row: Target) {
  if (!window.confirm(t('monitor.deleteConfirm', { name: row.name }))) return
  try {
    await api.delete(`/api/v1/monitor/targets/${row.id}`)
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('monitor.saveFailed'))
  }
}

async function runNow(row: Target) {
  running.value = row.id
  try {
    const { data } = await api.post(`/api/v1/monitor/targets/${row.id}/run`)
    const ok = data?.ok
    const detail = ok
      ? `${t('monitor.runOk')}（HTTP ${data.status_code ?? '—'} · ${data.latency_ms}ms）`
      : `${t('monitor.runFail')}: ${data?.error || t('monitor.runFail')}`
    const events: string[] = data?.events || []
    if (events.includes('open')) alert(`${detail}\n${t('monitor.incidentOpened')}`)
    else if (events.includes('closed')) alert(`${detail}\n${t('monitor.incidentClosed')}`)
    else alert(detail)
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('monitor.runFailed'))
  } finally {
    running.value = null
  }
}

async function toggleEnabled(row: Target) {
  try {
    await api.put(`/api/v1/monitor/targets/${row.id}`, {
      name: row.name, url: row.url, method: row.method,
      expect_status: row.expect_status, timeout_ms: row.timeout_ms,
      interval_seconds: row.interval_seconds, enabled: !row.enabled,
    })
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('monitor.saveFailed'))
  }
}

async function openProbes(row: Target) {
  probeTarget.value = row
  probeOpen.value = true
  probesLoading.value = true
  try {
    const { data } = await api.get(`/api/v1/monitor/targets/${row.id}/probes`, {
      params: { limit: 50 },
    })
    probes.value = Array.isArray(data) ? data : []
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('monitor.loadFailed'))
  } finally {
    probesLoading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-2xl font-semibold tracking-tight">{{ t('monitor.title') }}</h1>
        <p class="text-ink-500">{{ t('monitor.subtitle') }}</p>
      </div>
      <div class="flex items-center gap-2">
        <button class="btn-ghost" :disabled="loading" @click="load">{{ t('monitor.refresh') }}</button>
        <button v-if="tab === 'targets'" class="btn-primary" @click="openCreate">{{ t('monitor.add') }}</button>
      </div>
    </div>

    <!-- Tab -->
    <div class="flex gap-1 mb-4">
      <button
        class="px-3 py-1.5 rounded-lg text-sm border"
        :class="tab === 'targets' ? 'bg-ink-900 text-white border-ink-900' : 'bg-white text-ink-600 border-ink-200 hover:bg-ink-50'"
        @click="tab = 'targets'"
      >
        {{ t('monitor.tabTargets') }}（{{ targets.length }}）
      </button>
      <button
        class="px-3 py-1.5 rounded-lg text-sm border"
        :class="tab === 'incidents' ? 'bg-ink-900 text-white border-ink-900' : 'bg-white text-ink-600 border-ink-200 hover:bg-ink-50'"
        @click="tab = 'incidents'"
      >
        {{ t('monitor.tabIncidents') }}
        <span v-if="openCount" class="ml-1 px-1.5 py-0.5 rounded-full bg-red-500 text-white text-xs">{{ openCount }}</span>
      </button>
    </div>

    <!-- 巡检目标 -->
    <div v-if="tab === 'targets'" class="card overflow-hidden">
      <div v-if="loading" class="p-6 text-ink-500">{{ t('monitor.loading') }}</div>
      <table v-else class="w-full text-sm">
        <thead>
          <tr class="text-left text-ink-400 border-b">
            <th class="p-3">{{ t('monitor.colName') }}</th>
            <th class="p-3">{{ t('monitor.colUrl') }}</th>
            <th class="p-3">{{ t('monitor.colInterval') }}</th>
            <th class="p-3">{{ t('monitor.colExpect') }}</th>
            <th class="p-3">{{ t('monitor.colStatus') }}</th>
            <th class="p-3 text-right">{{ t('monitor.colActions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in targets" :key="row.id" class="border-b last:border-0">
            <td class="p-3 font-medium">{{ row.name }}</td>
            <td class="p-3 max-w-[18rem]">
              <a :href="row.url" target="_blank" rel="noopener" class="text-blue-600 hover:underline truncate block" :title="row.url">
                {{ row.url }}
              </a>
            </td>
            <td class="p-3 text-ink-500">{{ intervalLabel(row.interval_seconds) }}</td>
            <td class="p-3 text-ink-500">{{ row.method }} · {{ row.expect_status }}</td>
            <td class="p-3">
              <span :class="row.enabled ? 'text-green-600' : 'text-ink-300'">
                {{ row.enabled ? t('monitor.enabled') : t('monitor.disabled') }}
              </span>
            </td>
            <td class="p-3 text-right space-x-2 whitespace-nowrap">
              <button class="btn-ghost text-sm" :disabled="running === row.id" @click="runNow(row)">
                {{ running === row.id ? t('monitor.running') : t('monitor.runNow') }}
              </button>
              <button class="btn-ghost text-sm" @click="openProbes(row)">{{ t('monitor.probes') }}</button>
              <button class="btn-ghost text-sm" @click="toggleEnabled(row)">
                {{ row.enabled ? t('monitor.disable') : t('monitor.enable') }}
              </button>
              <button class="btn-ghost text-sm" @click="openEdit(row)">{{ t('monitor.edit') }}</button>
              <button class="btn-ghost text-sm text-red-600" @click="remove(row)">{{ t('monitor.delete') }}</button>
            </td>
          </tr>
          <tr v-if="!targets.length">
            <td colspan="6" class="p-6 text-center text-ink-400">{{ t('monitor.empty') }}</td>
          </tr>
        </tbody>
      </table>
      <p class="px-4 py-3 text-xs text-ink-400 border-t">
        {{ t('monitor.thresholdHint') }}
        <router-link to="/system/notification-channels" class="text-blue-600 hover:underline">{{ t('monitor.channelLink') }}</router-link>
      </p>
    </div>

    <!-- 故障事件 -->
    <div v-else class="card overflow-hidden">
      <div v-if="loading" class="p-6 text-ink-500">{{ t('monitor.loading') }}</div>
      <table v-else class="w-full text-sm">
        <thead>
          <tr class="text-left text-ink-400 border-b">
            <th class="p-3">{{ t('monitor.colTarget') }}</th>
            <th class="p-3">{{ t('monitor.colState') }}</th>
            <th class="p-3">{{ t('monitor.colFails') }}</th>
            <th class="p-3">{{ t('monitor.colFirstFail') }}</th>
            <th class="p-3">{{ t('monitor.colLastFail') }}</th>
            <th class="p-3">{{ t('monitor.colClosedAt') }}</th>
            <th class="p-3">{{ t('monitor.colNote') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="inc in incidents" :key="inc.id" class="border-b last:border-0">
            <td class="p-3 font-medium">{{ inc.target_name }}</td>
            <td class="p-3">
              <span
                class="text-xs px-1.5 py-0.5 rounded"
                :class="inc.state === 'open' ? 'bg-red-50 text-red-700' : 'bg-green-50 text-green-700'"
              >
                {{ inc.state === 'open' ? t('monitor.stateOpen') : t('monitor.stateClosed') }}
              </span>
            </td>
            <td class="p-3">{{ inc.fail_count }}</td>
            <td class="p-3 text-ink-500">{{ fmt(inc.first_fail_at) }}</td>
            <td class="p-3 text-ink-500">{{ fmt(inc.last_fail_at) }}</td>
            <td class="p-3 text-ink-500">{{ fmt(inc.closed_at) }}</td>
            <td class="p-3 max-w-[16rem] truncate text-ink-500" :title="inc.note || ''">{{ inc.note || '—' }}</td>
          </tr>
          <tr v-if="!incidents.length">
            <td colspan="7" class="p-6 text-center text-ink-400">{{ t('monitor.incidentsEmpty') }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 新建 / 编辑 -->
    <div v-if="showModal" class="fixed inset-0 bg-black/40 flex items-center justify-center z-50" @click.self="showModal = false">
      <div class="bg-white rounded-lg shadow-xl w-full max-w-lg p-6 max-h-[90vh] overflow-auto">
        <h2 class="text-lg font-semibold mb-4">
          {{ editing ? t('monitor.editTitle') : t('monitor.createTitle') }}
        </h2>
        <div class="space-y-3">
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('monitor.name') }}</label>
            <input v-model="form.name" class="input" maxlength="120" :placeholder="t('monitor.namePlaceholder')" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">URL</label>
            <input v-model="form.url" class="input" maxlength="500" placeholder="https://example.com/health" />
          </div>
          <div class="grid grid-cols-2 gap-3">
            <div>
              <label class="block text-sm font-medium mb-1">{{ t('monitor.method') }}</label>
              <select v-model="form.method" class="input">
                <option value="GET">GET</option>
                <option value="HEAD">HEAD</option>
              </select>
            </div>
            <div>
              <label class="block text-sm font-medium mb-1">{{ t('monitor.expectStatus') }}</label>
              <input v-model.number="form.expect_status" type="number" min="100" max="599" class="input" />
            </div>
          </div>
          <div class="grid grid-cols-2 gap-3">
            <div>
              <label class="block text-sm font-medium mb-1">{{ t('monitor.interval') }}</label>
              <select v-model.number="form.interval_seconds" class="input">
                <option v-for="iv in INTERVAL_OPTIONS" :key="iv" :value="iv">{{ intervalLabel(iv) }}</option>
              </select>
            </div>
            <div>
              <label class="block text-sm font-medium mb-1">{{ t('monitor.timeout') }}</label>
              <input v-model.number="form.timeout_ms" type="number" min="500" max="30000" step="500" class="input" />
              <p class="text-xs text-ink-400 mt-1">{{ t('monitor.timeoutHint') }}</p>
            </div>
          </div>
          <label class="flex items-center gap-2 text-sm">
            <input v-model="form.enabled" type="checkbox" class="rounded border-ink-300" />
            {{ t('monitor.enabled') }}
          </label>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button class="btn-ghost" @click="showModal = false">{{ t('monitor.cancel') }}</button>
          <button class="btn-primary" :disabled="saving" @click="save">
            {{ saving ? t('monitor.saving') : t('monitor.save') }}
          </button>
        </div>
      </div>
    </div>

    <!-- 探测记录 -->
    <div v-if="probeOpen" class="fixed inset-0 bg-black/40 flex items-center justify-center z-50" @click.self="probeOpen = false">
      <div class="bg-white rounded-lg shadow-xl w-full max-w-2xl p-6 max-h-[90vh] overflow-auto">
        <div class="flex items-center justify-between mb-4">
          <h2 class="text-lg font-semibold">
            {{ t('monitor.probesTitle') }} · {{ probeTarget?.name }}
          </h2>
          <button class="btn-ghost text-sm" @click="probeOpen = false">{{ t('monitor.close') }}</button>
        </div>
        <div v-if="probesLoading" class="text-ink-500">{{ t('monitor.loading') }}</div>
        <table v-else class="w-full text-sm">
          <thead>
            <tr class="text-left text-ink-400 border-b">
              <th class="p-2">{{ t('monitor.probeTime') }}</th>
              <th class="p-2">{{ t('monitor.probeResult') }}</th>
              <th class="p-2">{{ t('monitor.probeStatus') }}</th>
              <th class="p-2">{{ t('monitor.probeLatency') }}</th>
              <th class="p-2">{{ t('monitor.probeError') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="p in probes" :key="p.id" class="border-b last:border-0">
              <td class="p-2 whitespace-nowrap">{{ fmt(p.checked_at) }}</td>
              <td class="p-2">
                <span :class="p.ok ? 'text-green-600' : 'text-red-600'">{{ p.ok ? '✓' : '✗' }}</span>
              </td>
              <td class="p-2">{{ p.status_code ?? '—' }}</td>
              <td class="p-2">{{ p.latency_ms }}ms</td>
              <td class="p-2 max-w-[14rem] truncate text-ink-500" :title="p.error || ''">{{ p.error || '—' }}</td>
            </tr>
            <tr v-if="!probes.length">
              <td colspan="5" class="p-4 text-center text-ink-400">{{ t('monitor.probesEmpty') }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>
