<script setup lang="ts">
import { useI18n } from 'vue-i18n'
const { t } = useI18n()
/**
 * 系统 → 通知渠道
 *
 * 一个页面管三件事：
 * 1. 渠道列表：类型 / 订阅事件 / 启用状态 / 是否配置完整
 * 2. 新建与编辑：按 kind 动态显示 URL、企业微信 corpid/agentid、钉钉加签、邮件收件人
 * 3. 测试发送与最近投递：失败原因直接回显，不用去翻日志
 *
 * 安全取舍：已保存的 webhook 地址和 Secret 永不回显，编辑时留空表示沿用旧值。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '@/lib/api'

type Kind =
  | 'wecom'
  | 'wecom_robot'
  | 'wecom_app'
  | 'feishu_robot'
  | 'dingtalk'
  | 'dingtalk_robot'
  | 'webhook'
  | 'email'
  | 'sms'

interface Channel {
  id: number
  site_id: number | null
  name: string
  kind: Kind
  enabled: boolean
  silence_minutes: number
  events: string[] | null
  configured: boolean
  extra_keys: string[]
}

interface Delivery {
  id: number
  event: string
  title: string | null
  status: string
  attempts: number
  last_error: string | null
  created_at: string | null
  sent_at: string | null
}

// 短信后端只落 skipped，不给新建入口，避免建出永远发不出去的渠道
const CREATE_KINDS: Kind[] = [
  'wecom_robot', 'wecom_app', 'feishu_robot', 'dingtalk_robot', 'webhook', 'email',
]
const EVENTS = ['entry.submitted', 'entry.published', 'publish.failed', 'monitor.incident']
const URL_OPTIONAL: Kind[] = ['wecom_app', 'email']

const KIND_KEYS: Record<string, string> = {
  wecom: 'kind_wecom',
  wecom_robot: 'kind_wecom_robot',
  wecom_app: 'kind_wecom_app',
  feishu_robot: 'kind_feishu_robot',
  dingtalk: 'kind_dingtalk',
  dingtalk_robot: 'kind_dingtalk_robot',
  webhook: 'kind_webhook',
  email: 'kind_email',
  sms: 'kind_sms',
}
const EVENT_KEYS: Record<string, string> = {
  'entry.submitted': 'event_entry_submitted',
  'entry.published': 'event_entry_published',
  'publish.failed': 'event_publish_failed',
  'monitor.incident': 'event_monitor_incident',
}
const STATUS_KEYS: Record<string, string> = {
  pending: 'status_pending',
  sending: 'status_sending',
  sent: 'status_sent',
  skipped: 'status_skipped',
  failed: 'status_failed',
}
const STATUS_STYLE: Record<string, string> = {
  sent: 'bg-green-50 text-green-700',
  failed: 'bg-red-50 text-red-700',
  pending: 'bg-amber-50 text-amber-700',
  sending: 'bg-blue-50 text-blue-700',
  skipped: 'bg-ink-100 text-ink-500',
}

const items = ref<Channel[]>([])
const loading = ref(false)
const showModal = ref(false)
const editing = ref<Channel | null>(null)
const saving = ref(false)
const testing = ref<number | null>(null)

const deliveryOpen = ref(false)
const deliveryChannel = ref<Channel | null>(null)
const deliveries = ref<Delivery[]>([])
const deliveriesLoading = ref(false)

const form = ref({
  name: '',
  kind: 'wecom_robot' as Kind,
  url: '',
  enabled: true,
  silence_minutes: 30,
  subscribeAll: false,
  events: [] as string[],
  extra: {} as Record<string, string>,
})

// wecom_app 没有 URL，url 字段承载应用 Secret，另行校验
const needsUrl = computed(() => !URL_OPTIONAL.includes(form.value.kind))

function kindLabel(kind: string) {
  const key = KIND_KEYS[kind]
  return key ? t(`notificationChannels.${key}`) : kind
}
function eventLabel(ev: string) {
  const key = EVENT_KEYS[ev]
  return key ? t(`notificationChannels.${key}`) : ev
}
function statusLabel(status: string) {
  const key = STATUS_KEYS[status]
  return key ? t(`notificationChannels.${key}`) : status
}
function fmt(ts: string | null) {
  if (!ts) return '—'
  const d = new Date(ts)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

// email 用 extra.to，wecom_app 用 corpid/agentid + secret，其余看 secret 是否落库
function isConfigured(c: Channel) {
  if (c.kind === 'email') return c.extra_keys.includes('to')
  if (c.kind === 'wecom_app') {
    return c.configured && c.extra_keys.includes('corpid') && c.extra_keys.includes('agentid')
  }
  return c.configured
}

async function load() {
  loading.value = true
  try {
    const { data } = await api.get('/api/v1/monitor/channels')
    items.value = Array.isArray(data) ? data : []
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('notificationChannels.loadFailed'))
  } finally {
    loading.value = false
  }
}

function resetExtra() {
  form.value.extra = {}
}

function openCreate() {
  editing.value = null
  form.value = {
    name: '',
    kind: 'wecom_robot',
    url: '',
    enabled: true,
    silence_minutes: 30,
    subscribeAll: false,
    events: ['entry.submitted', 'entry.published', 'publish.failed'],
    extra: {},
  }
  showModal.value = true
}

function openEdit(c: Channel) {
  editing.value = c
  form.value = {
    name: c.name,
    kind: c.kind,
    url: '',
    enabled: c.enabled,
    silence_minutes: c.silence_minutes,
    subscribeAll: c.events === null,
    events: c.events ? [...c.events] : [...EVENTS],
    extra: {},
  }
  showModal.value = true
}

function toggleEvent(ev: string) {
  const i = form.value.events.indexOf(ev)
  if (i >= 0) form.value.events.splice(i, 1)
  else form.value.events.push(ev)
}

async function save() {
  const f = form.value
  if (!f.name.trim()) return alert(t('notificationChannels.nameRequired'))
  if (!editing.value && needsUrl.value && !/^https?:\/\//i.test(f.url.trim())) {
    return alert(t('notificationChannels.urlRequired'))
  }
  if (!editing.value && f.kind === 'wecom_app' && !f.url.trim()) {
    return alert(t('notificationChannels.wecomAppSecretRequired'))
  }
  if (!f.subscribeAll && f.events.length === 0 && !window.confirm(t('notificationChannels.noEventConfirm'))) {
    return
  }

  const payload: Record<string, any> = {
    name: f.name.trim(),
    enabled: f.enabled,
    silence_minutes: Number(f.silence_minutes) || 0,
    // 新建时后端把 null 当作“只接巡检事件”，所以全选要显式展开成当前四类
    events: f.subscribeAll ? (editing.value ? null : [...EVENTS]) : [...f.events],
  }
  if (!editing.value) payload.kind = f.kind
  if (f.url.trim()) payload.url = f.url.trim()

  // extra 为空就不提交，避免 PATCH 把已保存的配置整体覆盖成空
  const extra: Record<string, string> = {}
  if (f.kind === 'wecom_app') {
    for (const key of ['corpid', 'agentid', 'touser']) {
      const v = (f.extra[key] || '').trim()
      if (v) extra[key] = v
    }
    if ((extra.corpid || extra.agentid || extra.touser) && (!extra.corpid || !extra.agentid)) {
      return alert(t('notificationChannels.wecomAppRequired'))
    }
  } else if (f.kind === 'dingtalk' || f.kind === 'dingtalk_robot') {
    const v = (f.extra.sign_secret || '').trim()
    if (v) extra.sign_secret = v
  } else if (f.kind === 'email') {
    const v = (f.extra.to || '').trim()
    if (v) extra.to = v
    if (!editing.value && !v) return alert(t('notificationChannels.emailRequired'))
  }
  if (Object.keys(extra).length) payload.extra = extra

  saving.value = true
  try {
    if (editing.value) {
      await api.patch(`/api/v1/monitor/channels/${editing.value.id}`, payload)
    } else {
      await api.post('/api/v1/monitor/channels', payload)
    }
    showModal.value = false
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('notificationChannels.saveFailed'))
  } finally {
    saving.value = false
  }
}

async function remove(c: Channel) {
  if (!window.confirm(t('notificationChannels.deleteConfirm', { name: c.name }))) return
  try {
    await api.delete(`/api/v1/monitor/channels/${c.id}`)
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('notificationChannels.saveFailed'))
  }
}

async function sendTest(c: Channel) {
  testing.value = c.id
  try {
    const { data } = await api.post(`/api/v1/monitor/channels/${c.id}/test`)
    const detail = data?.detail && data.detail !== 'ok' ? `\n${data.detail}` : ''
    alert(`${t('notificationChannels.testResult')}: ${statusLabel(data?.status || '')}${detail}`)
    if (deliveryOpen.value && deliveryChannel.value?.id === c.id) await openDeliveries(c)
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('notificationChannels.testFailed'))
  } finally {
    testing.value = null
  }
}

async function openDeliveries(c: Channel) {
  deliveryChannel.value = c
  deliveryOpen.value = true
  deliveriesLoading.value = true
  try {
    const { data } = await api.get(`/api/v1/monitor/channels/${c.id}/deliveries`, {
      params: { limit: 20 },
    })
    deliveries.value = Array.isArray(data) ? data : []
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('notificationChannels.loadFailed'))
  } finally {
    deliveriesLoading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div class="flex items-center gap-2">
        <h1 class="text-2xl font-semibold tracking-tight">{{ t('notificationChannels.title') }}</h1>
        <span class="text-sm text-ink-400">{{ t('notificationChannels.subtitle') }}</span>
      </div>
      <div class="flex items-center gap-2">
        <button class="btn-ghost" :disabled="loading" @click="load">{{ t('notificationChannels.refresh') }}</button>
        <button class="btn-primary" @click="openCreate">{{ t('notificationChannels.add') }}</button>
      </div>
    </div>

    <div class="card overflow-hidden">
      <div v-if="loading" class="p-6 text-ink-500">{{ t('notificationChannels.loading') }}</div>
      <table v-else class="w-full text-sm">
        <thead>
          <tr class="text-left text-ink-400 border-b">
            <th class="p-3">{{ t('notificationChannels.colName') }}</th>
            <th class="p-3">{{ t('notificationChannels.colEvents') }}</th>
            <th class="p-3">{{ t('notificationChannels.colStatus') }}</th>
            <th class="p-3">{{ t('notificationChannels.colConfigured') }}</th>
            <th class="p-3 text-right">{{ t('notificationChannels.colActions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="c in items" :key="c.id" class="border-b last:border-0">
            <td class="p-3">
              <div class="font-medium">{{ c.name }}</div>
              <div class="text-xs text-ink-400">{{ kindLabel(c.kind) }}</div>
            </td>
            <td class="p-3">
              <span v-if="c.events === null" class="text-xs px-1.5 py-0.5 bg-blue-50 text-blue-600 rounded">
                {{ t('notificationChannels.allEvents') }}
              </span>
              <span v-else-if="!c.events.length" class="text-xs text-ink-300">
                {{ t('notificationChannels.noEvents') }}
              </span>
              <template v-else>
                <span v-for="ev in c.events" :key="ev" :title="ev"
                  class="text-xs px-1.5 py-0.5 bg-blue-50 text-blue-600 rounded mr-1 mb-1 inline-block">
                  {{ eventLabel(ev) }}
                </span>
              </template>
            </td>
            <td class="p-3">
              <span :class="c.enabled ? 'text-green-600' : 'text-ink-300'">
                {{ c.enabled ? t('notificationChannels.enabled') : t('notificationChannels.disabled') }}
              </span>
            </td>
            <td class="p-3">
              <span :class="isConfigured(c) ? 'text-green-600' : 'text-amber-600'">
                {{ isConfigured(c) ? t('notificationChannels.configured') : t('notificationChannels.notConfigured') }}
              </span>
            </td>
            <td class="p-3 text-right space-x-2 whitespace-nowrap">
              <button class="btn-ghost text-sm" :disabled="testing === c.id" @click="sendTest(c)">
                {{ testing === c.id ? t('notificationChannels.testSending') : t('notificationChannels.test') }}
              </button>
              <button class="btn-ghost text-sm" @click="openDeliveries(c)">{{ t('notificationChannels.records') }}</button>
              <button class="btn-ghost text-sm" @click="openEdit(c)">{{ t('notificationChannels.edit') }}</button>
              <button class="btn-ghost text-sm text-red-600" @click="remove(c)">{{ t('notificationChannels.delete') }}</button>
            </td>
          </tr>
          <tr v-if="!items.length">
            <td colspan="5" class="p-6 text-center text-ink-400">{{ t('notificationChannels.empty') }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 新建 / 编辑 -->
    <div v-if="showModal" class="fixed inset-0 bg-black/40 flex items-center justify-center z-50" @click.self="showModal = false">
      <div class="bg-white rounded-lg shadow-xl w-full max-w-lg p-6 max-h-[90vh] overflow-auto">
        <h2 class="text-lg font-semibold mb-4">
          {{ editing ? t('notificationChannels.editTitle') : t('notificationChannels.createTitle') }}
        </h2>
        <div class="space-y-3">
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('notificationChannels.name') }}</label>
            <input v-model="form.name" class="input" maxlength="80" />
          </div>

          <div v-if="!editing">
            <label class="block text-sm font-medium mb-1">{{ t('notificationChannels.kind') }}</label>
            <select v-model="form.kind" class="input" @change="resetExtra">
              <option v-for="k in CREATE_KINDS" :key="k" :value="k">{{ kindLabel(k) }}</option>
            </select>
          </div>
          <div v-else class="text-sm text-ink-500">
            {{ t('notificationChannels.kind') }}: {{ kindLabel(form.kind) }}
          </div>

          <div v-if="form.kind === 'email'">
            <label class="block text-sm font-medium mb-1">{{ t('notificationChannels.emailTo') }}</label>
            <input v-model="form.extra.to" class="input" :placeholder="t('notificationChannels.emailToPlaceholder')" />
            <p class="text-xs text-ink-400 mt-1">
              {{ t('notificationChannels.extraKeepHint') }} · {{ t('notificationChannels.emailNote') }}
            </p>
          </div>

          <template v-if="form.kind === 'wecom_app'">
            <div class="grid grid-cols-2 gap-3">
              <div>
                <label class="block text-sm font-medium mb-1">{{ t('notificationChannels.corpid') }}</label>
                <input v-model="form.extra.corpid" class="input" />
              </div>
              <div>
                <label class="block text-sm font-medium mb-1">{{ t('notificationChannels.agentid') }}</label>
                <input v-model="form.extra.agentid" class="input" />
              </div>
            </div>
            <div>
              <label class="block text-sm font-medium mb-1">{{ t('notificationChannels.touser') }}</label>
              <input v-model="form.extra.touser" class="input" placeholder="@all" />
            </div>
            <div>
              <label class="block text-sm font-medium mb-1">{{ t('notificationChannels.wecomAppSecret') }}</label>
              <input v-model="form.url" class="input" :placeholder="t('notificationChannels.wecomAppSecretPlaceholder')" />
              <p class="text-xs text-ink-400 mt-1">
                {{ t('notificationChannels.wecomAppNote') }} {{ editing ? t('notificationChannels.extraKeepHint') : '' }}
              </p>
            </div>
          </template>

          <div v-else-if="form.kind !== 'email'">
            <label class="block text-sm font-medium mb-1">{{ t('notificationChannels.url') }}</label>
            <input v-model="form.url" class="input" :placeholder="t('notificationChannels.urlPlaceholder')" />
            <p v-if="editing" class="text-xs text-ink-400 mt-1">{{ t('notificationChannels.urlKeepHint') }}</p>
          </div>

          <div v-if="form.kind === 'dingtalk' || form.kind === 'dingtalk_robot'">
            <label class="block text-sm font-medium mb-1">{{ t('notificationChannels.signSecret') }}</label>
            <input v-model="form.extra.sign_secret" class="input" />
            <p class="text-xs text-ink-400 mt-1">{{ t('notificationChannels.extraKeepHint') }}</p>
          </div>

          <div>
            <label class="block text-sm font-medium mb-1">{{ t('notificationChannels.events') }}</label>
            <label class="flex items-center gap-2 text-sm mb-2">
              <input v-model="form.subscribeAll" type="checkbox" />
              <span>{{ t('notificationChannels.subscribeAll') }}</span>
            </label>
            <div class="grid grid-cols-2 gap-1.5">
              <label v-for="ev in EVENTS" :key="ev"
                class="flex items-center gap-2 px-2 py-1.5 rounded text-xs border cursor-pointer"
                :class="form.events.includes(ev) && !form.subscribeAll ? 'bg-blue-50 border-blue-300' : 'bg-white border-ink-200'">
                <input type="checkbox" class="w-3 h-3" :checked="form.events.includes(ev)"
                  :disabled="form.subscribeAll" @change="toggleEvent(ev)" />
                <span>{{ eventLabel(ev) }}</span>
              </label>
            </div>
          </div>

          <div>
            <label class="block text-sm font-medium mb-1">{{ t('notificationChannels.silence') }}</label>
            <input v-model.number="form.silence_minutes" type="number" min="0" max="1440" class="input w-32" />
            <p class="text-xs text-ink-400 mt-1">{{ t('notificationChannels.silenceHint') }}</p>
          </div>

          <label class="flex items-center gap-2">
            <input v-model="form.enabled" type="checkbox" />
            <span class="text-sm">{{ t('notificationChannels.enabled') }}</span>
          </label>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button class="btn-ghost" @click="showModal = false">{{ t('notificationChannels.cancel') }}</button>
          <button class="btn-primary" :disabled="saving" @click="save">
            {{ saving ? t('notificationChannels.saving') : t('notificationChannels.save') }}
          </button>
        </div>
      </div>
    </div>

    <!-- 投递记录 -->
    <div v-if="deliveryOpen" class="fixed inset-0 bg-black/40 flex items-center justify-center z-50" @click.self="deliveryOpen = false">
      <div class="bg-white rounded-lg shadow-xl w-full max-w-3xl p-6 max-h-[85vh] overflow-auto">
        <div class="flex items-center justify-between mb-3">
          <h2 class="text-lg font-semibold">
            {{ t('notificationChannels.deliveriesTitle') }} · {{ deliveryChannel?.name }}
          </h2>
          <button class="btn-ghost" @click="deliveryOpen = false">{{ t('notificationChannels.close') }}</button>
        </div>
        <div v-if="deliveriesLoading" class="p-4 text-ink-500">{{ t('notificationChannels.loading') }}</div>
        <table v-else class="w-full text-sm">
          <thead>
            <tr class="text-left text-ink-400 border-b">
              <th class="p-3">{{ t('notificationChannels.deliveryTime') }}</th>
              <th class="p-3">{{ t('notificationChannels.deliveryEvent') }}</th>
              <th class="p-3">{{ t('notificationChannels.deliverySubject') }}</th>
              <th class="p-3">{{ t('notificationChannels.deliveryStatus') }}</th>
              <th class="p-3">{{ t('notificationChannels.deliveryAttempts') }}</th>
              <th class="p-3">{{ t('notificationChannels.deliveryError') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="d in deliveries" :key="d.id" class="border-b last:border-0">
              <td class="p-3 text-xs whitespace-nowrap">{{ fmt(d.created_at) }}</td>
              <td class="p-3 text-xs" :title="d.event">{{ eventLabel(d.event) }}</td>
              <td class="p-3 text-xs max-w-[180px] truncate" :title="d.title || ''">{{ d.title || '—' }}</td>
              <td class="p-3">
                <span class="px-1.5 py-0.5 rounded text-xs" :class="STATUS_STYLE[d.status] || 'bg-ink-100 text-ink-500'">
                  {{ statusLabel(d.status) }}
                </span>
              </td>
              <td class="p-3 text-xs">{{ d.attempts }}</td>
              <td class="p-3 text-xs text-ink-500 max-w-[240px] truncate" :title="d.last_error || ''">
                {{ d.last_error || '—' }}
              </td>
            </tr>
            <tr v-if="!deliveries.length">
              <td colspan="6" class="p-6 text-center text-ink-400">{{ t('notificationChannels.deliveriesEmpty') }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>