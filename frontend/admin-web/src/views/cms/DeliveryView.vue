<script setup lang="ts">
import { useI18n } from 'vue-i18n'
const { t } = useI18n()
/**
 * CMS → 发布与分发
 *
 * 三块能力合一页（都属于「内容出去之后的最后一公里」）：
 * 1. 静态化：缓存现状 / 按 sitemap 预热 / 导出 zip（可直接丢 CDN、对象存储）
 * 2. CDN：Cloudflare 官方 API 或通用 webhook 中转，支持按 URL / 全站刷新
 * 3. 收录推送：IndexNow / 百度主动推送队列状态与手动补推
 *
 * 安全取舍：CDN token / webhook secret 保存后永不回显，留空表示沿用旧值。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '@/lib/api'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()

interface StaticStats {
  enabled: boolean
  root: string
  domain: string | null
  files: number
  bytes: number
  mounted: boolean
}

interface CdnConf {
  provider: string
  zone_id: string
  has_token: boolean
  webhook_url: string
  has_webhook_secret: boolean
}

interface PushStats {
  by_status: Record<string, number>
  recent_failed: { id: number; url: string; engine: string; attempts: number; error: string | null }[]
}

const stats = ref<StaticStats | null>(null)
const cdn = ref<CdnConf | null>(null)
const push = ref<PushStats | null>(null)
const loading = ref(false)
const warming = ref(false)
const warmResult = ref<{ ok: boolean; message?: string } | null>(null)
const downloading = ref(false)
const purgeUrls = ref('')
const purging = ref(false)
const savingCdn = ref(false)

const cdnForm = ref({
  provider: 'off',
  zone_id: '',
  token: '',
  webhook_url: '',
  webhook_secret: '',
})

const pushDraft = ref('')
const pushEngine = ref<'indexnow' | 'baidu'>('indexnow')
const pushing = ref(false)

const prettyBytes = computed(() => {
  const b = stats.value?.bytes || 0
  if (b < 1024) return `${b} B`
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`
  return `${(b / 1024 / 1024).toFixed(1)} MB`
})

const pushTotal = computed(() => {
  const s = push.value?.by_status || {}
  return Object.values(s).reduce((a, b) => a + b, 0)
})

async function load() {
  loading.value = true
  try {
    const [sRes, cRes, pRes] = await Promise.all([
      api.get('/api/v1/cms/delivery/static/stats'),
      api.get('/api/v1/cms/delivery/cdn/config'),
      api.get('/api/v1/cms/seo/push/stats'),
    ])
    stats.value = sRes.data
    cdn.value = cRes.data
    cdnForm.value = {
      provider: cRes.data?.provider || 'off',
      zone_id: cRes.data?.zone_id || '',
      token: '',
      webhook_url: cRes.data?.webhook_url || '',
      webhook_secret: '',
    }
    push.value = pRes.data
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('delivery.loadFailed'))
  } finally {
    loading.value = false
  }
}

async function warm() {
  warming.value = true
  warmResult.value = null
  try {
    const { data } = await api.post('/api/v1/cms/delivery/static/warm', {}, { timeout: 260_000 })
    warmResult.value = { ok: !!data?.ok, message: String(data?.output || data?.message || '').slice(-500) }
    await load()
  } catch (e: any) {
    warmResult.value = { ok: false, message: String(e?.response?.data?.detail || e?.message || '') }
  } finally {
    warming.value = false
  }
}

async function downloadPackage() {
  downloading.value = true
  try {
    const res = await api.get('/api/v1/cms/delivery/static/package', {
      responseType: 'blob',
      headers: { Authorization: `Bearer ${auth.token}` },
    })
    const cd = String(res.headers?.['content-disposition'] || '')
    const m = cd.match(/filename="([^"]+)"/)
    const blob = new Blob([res.data], { type: 'application/zip' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = m?.[1] || 'site-static.zip'
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  } catch (e: any) {
    // blob 响应里 detail 也是 blob，读出来再提示
    const data = e?.response?.data
    if (data instanceof Blob) {
      try {
        const j = JSON.parse(await data.text())
        alert(j?.detail || t('delivery.downloadFailed'))
      } catch {
        alert(t('delivery.downloadFailed'))
      }
    } else {
      alert(data?.detail || t('delivery.downloadFailed'))
    }
  } finally {
    downloading.value = false
  }
}

async function saveCdn() {
  savingCdn.value = true
  try {
    const { data } = await api.put('/api/v1/cms/delivery/cdn/config', {
      provider: cdnForm.value.provider,
      zone_id: cdnForm.value.zone_id.trim(),
      // 留空 = 不改旧密钥（keep_token 默认 true）
      token: cdnForm.value.token.trim(),
      webhook_url: cdnForm.value.webhook_url.trim(),
      webhook_secret: cdnForm.value.webhook_secret.trim(),
      keep_token: !cdnForm.value.token.trim(),
      keep_webhook_secret: !cdnForm.value.webhook_secret.trim(),
    })
    cdn.value = data
    cdnForm.value.token = ''
    cdnForm.value.webhook_secret = ''
    alert(t('delivery.cdnSaved'))
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('delivery.cdnSaveFailed'))
  } finally {
    savingCdn.value = false
  }
}

async function purge(all: boolean) {
  const urls = purgeUrls.value
    .split(/[\n,，\s]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  if (!all && !urls.length) return alert(t('delivery.purgeUrlsRequired'))
  if (all && !window.confirm(t('delivery.purgeAllConfirm'))) return
  purging.value = true
  try {
    const { data } = await api.post('/api/v1/cms/delivery/cdn/purge', {
      urls: all ? [] : urls,
      purge_all: all,
    })
    alert(t('delivery.purgeDone', { provider: data?.provider || '', n: data?.purged ?? 0 }))
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('delivery.purgeFailed'))
  } finally {
    purging.value = false
  }
}

async function pushNow() {
  const urls = pushDraft.value
    .split(/[\n,，\s]+/)
    .map((s) => s.trim())
    .filter((s) => s.startsWith('http'))
  if (!urls.length) return alert(t('delivery.pushUrlsRequired'))
  if (urls.length > 200) return alert(t('delivery.pushTooMany'))
  pushing.value = true
  try {
    const { data } = await api.post('/api/v1/cms/seo/push', {
      urls,
      engine: pushEngine.value,
      run_now: true,
    })
    pushDraft.value = ''
    alert(
      t('delivery.pushDone', {
        queued: data?.queued ?? 0,
        dup: data?.skipped_duplicate ?? 0,
        ok: data?.run?.success ?? 0,
        fail: data?.run?.failed ?? 0,
      }),
    )
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('delivery.pushFailed'))
  } finally {
    pushing.value = false
  }
}

onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-2xl font-semibold tracking-tight">{{ t('delivery.title') }}</h1>
        <p class="text-ink-500">{{ t('delivery.subtitle') }}</p>
      </div>
      <button class="btn-ghost" :disabled="loading" @click="load">{{ t('delivery.refresh') }}</button>
    </div>

    <div v-if="loading && !stats" class="card p-6 text-ink-500">{{ t('delivery.loading') }}</div>

    <template v-else>
      <!-- 静态化 -->
      <div class="card p-4 mb-4">
        <h2 class="font-semibold mb-1">{{ t('delivery.staticTitle') }}</h2>
        <p class="text-xs text-ink-400 mb-3">{{ t('delivery.staticHint') }}</p>
        <div class="grid grid-cols-2 md:grid-cols-4 gap-3 text-sm mb-3">
          <div class="p-3 rounded-lg bg-ink-50">
            <div class="text-xs text-ink-400">{{ t('delivery.statEnabled') }}</div>
            <div :class="stats?.enabled ? 'text-green-600 font-medium' : 'text-amber-600 font-medium'">
              {{ stats?.enabled ? t('delivery.on') : t('delivery.off') }}
            </div>
          </div>
          <div class="p-3 rounded-lg bg-ink-50">
            <div class="text-xs text-ink-400">{{ t('delivery.statDomain') }}</div>
            <div class="font-medium truncate" :title="stats?.domain || ''">{{ stats?.domain || '—' }}</div>
          </div>
          <div class="p-3 rounded-lg bg-ink-50">
            <div class="text-xs text-ink-400">{{ t('delivery.statFiles') }}</div>
            <div class="font-medium">{{ stats?.files ?? 0 }}</div>
          </div>
          <div class="p-3 rounded-lg bg-ink-50">
            <div class="text-xs text-ink-400">{{ t('delivery.statSize') }}</div>
            <div class="font-medium">{{ prettyBytes }}</div>
          </div>
        </div>
        <div v-if="!stats?.enabled" class="text-xs text-amber-600 mb-3">{{ t('delivery.staticDisabledHint') }}</div>
        <div class="flex items-center gap-2">
          <button class="btn-ghost" :disabled="warming" @click="warm">
            {{ warming ? t('delivery.warming') : t('delivery.warm') }}
          </button>
          <button class="btn-primary" :disabled="downloading || !stats?.files" @click="downloadPackage">
            {{ downloading ? t('delivery.downloading') : t('delivery.download') }}
          </button>
        </div>
        <div v-if="warmResult" class="mt-3 text-xs">
          <span :class="warmResult.ok ? 'text-green-600' : 'text-red-600'">
            {{ warmResult.ok ? t('delivery.warmOk') : t('delivery.warmFail') }}
          </span>
          <pre v-if="warmResult.message" class="mt-1 p-2 bg-ink-50 rounded whitespace-pre-wrap break-all max-h-40 overflow-auto">{{ warmResult.message }}</pre>
        </div>
      </div>

      <!-- CDN -->
      <div class="card p-4 mb-4">
        <h2 class="font-semibold mb-1">{{ t('delivery.cdnTitle') }}</h2>
        <p class="text-xs text-ink-400 mb-3">{{ t('delivery.cdnHint') }}</p>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('delivery.cdnProvider') }}</label>
            <select v-model="cdnForm.provider" class="input">
              <option value="off">{{ t('delivery.cdnOff') }}</option>
              <option value="cloudflare">Cloudflare</option>
              <option value="webhook">{{ t('delivery.cdnWebhook') }}</option>
            </select>
          </div>
          <template v-if="cdnForm.provider === 'cloudflare'">
            <div>
              <label class="block text-sm font-medium mb-1">Zone ID</label>
              <input v-model="cdnForm.zone_id" class="input" placeholder="9a7806061c889161210898a127734f48" />
            </div>
            <div>
              <label class="block text-sm font-medium mb-1">API Token</label>
              <input
                v-model="cdnForm.token" type="password" class="input"
                :placeholder="cdn?.has_token ? t('delivery.tokenKept') : ''"
              />
            </div>
          </template>
          <template v-if="cdnForm.provider === 'webhook'">
            <div>
              <label class="block text-sm font-medium mb-1">Webhook URL</label>
              <input v-model="cdnForm.webhook_url" class="input" placeholder="https://your-cdn-bridge/purge" />
            </div>
            <div>
              <label class="block text-sm font-medium mb-1">Secret</label>
              <input
                v-model="cdnForm.webhook_secret" type="password" class="input"
                :placeholder="cdn?.has_webhook_secret ? t('delivery.tokenKept') : ''"
              />
            </div>
          </template>
        </div>
        <div class="flex items-center gap-2 mt-3">
          <button class="btn-primary" :disabled="savingCdn" @click="saveCdn">
            {{ savingCdn ? t('delivery.saving') : t('delivery.save') }}
          </button>
        </div>

        <div v-if="cdnForm.provider !== 'off'" class="mt-4 pt-4 border-t">
          <label class="block text-sm font-medium mb-1">{{ t('delivery.purgeUrls') }}</label>
          <textarea
            v-model="purgeUrls" class="input font-mono text-sm" rows="3"
            :placeholder="t('delivery.purgePlaceholder')"
          ></textarea>
          <div class="flex items-center gap-2 mt-2">
            <button class="btn-ghost" :disabled="purging" @click="purge(false)">{{ t('delivery.purgeSelected') }}</button>
            <button class="btn-ghost text-red-600" :disabled="purging" @click="purge(true)">{{ t('delivery.purgeAll') }}</button>
          </div>
        </div>
      </div>

      <!-- 收录推送 -->
      <div class="card p-4">
        <h2 class="font-semibold mb-1">{{ t('delivery.pushTitle') }}</h2>
        <p class="text-xs text-ink-400 mb-3">{{ t('delivery.pushHint') }}</p>
        <div class="flex flex-wrap gap-2 text-sm mb-3">
          <span class="px-2 py-1 rounded bg-ink-50">{{ t('delivery.pushTotal') }}: {{ pushTotal }}</span>
          <span v-for="(n, st) in push?.by_status || {}" :key="st"
            class="px-2 py-1 rounded"
            :class="st === 'success' ? 'bg-green-50 text-green-700' : st === 'failed' ? 'bg-red-50 text-red-700' : 'bg-amber-50 text-amber-700'">
            {{ st }}: {{ n }}
          </span>
        </div>
        <div class="grid grid-cols-1 md:grid-cols-4 gap-3 items-end">
          <div class="md:col-span-3">
            <label class="block text-sm font-medium mb-1">{{ t('delivery.pushUrls') }}</label>
            <textarea
              v-model="pushDraft" class="input font-mono text-sm" rows="3"
              :placeholder="t('delivery.pushPlaceholder')"
            ></textarea>
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('delivery.pushEngine') }}</label>
            <select v-model="pushEngine" class="input">
              <option value="indexnow">IndexNow</option>
              <option value="baidu">{{ t('delivery.pushBaidu') }}</option>
            </select>
            <button class="btn-primary w-full mt-2" :disabled="pushing" @click="pushNow">
              {{ pushing ? t('delivery.pushing') : t('delivery.pushRun') }}
            </button>
          </div>
        </div>
        <div v-if="push?.recent_failed?.length" class="mt-4 pt-3 border-t">
          <h3 class="text-sm font-medium text-red-600 mb-2">{{ t('delivery.pushFailedTitle') }}</h3>
          <table class="w-full text-xs">
            <thead>
              <tr class="text-left text-ink-400 border-b">
                <th class="p-2">URL</th>
                <th class="p-2">{{ t('delivery.pushEngine') }}</th>
                <th class="p-2">{{ t('delivery.pushAttempts') }}</th>
                <th class="p-2">{{ t('delivery.pushError') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="f in push.recent_failed" :key="f.id" class="border-b last:border-0">
                <td class="p-2 max-w-[16rem] truncate" :title="f.url">{{ f.url }}</td>
                <td class="p-2">{{ f.engine }}</td>
                <td class="p-2">{{ f.attempts }}</td>
                <td class="p-2 max-w-[14rem] truncate text-red-500" :title="f.error || ''">{{ f.error || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </template>
  </div>
</template>
