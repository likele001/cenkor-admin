<script setup lang="ts">
import { useI18n } from 'vue-i18n'
const { t } = useI18n()
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '@/lib/api'

interface Comment {
  id: number; site_id: number; content_type_key: string; object_id: number
  parent_id: number | null; author_name: string; author_email: string | null
  content: string; status: string; origin: string | null; ip: string | null; created_at: string | null
}
interface Site { id: number; name: string; domain: string | null }

const items = ref<Comment[]>([])
const sites = ref<Site[]>([])
const statusFilter = ref('')
const siteFilter = ref('')
const search = ref('')
const stats = ref<Record<string, number>>({})
const loading = ref(false)
const page = ref(1)
const pageSize = 20
const total = ref(0)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
const siteName = (id: number) => sites.value.find((s) => s.id === id)?.name || `站点 ${id}`

let timer: ReturnType<typeof setTimeout> | null = null
watch(search, () => {
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => { page.value = 1; load() }, 300)
})

async function load() {
  loading.value = true
  try {
    const params: Record<string, any> = { page: page.value, page_size: pageSize }
    if (statusFilter.value) params.status = statusFilter.value
    if (siteFilter.value) params.site_id = siteFilter.value
    if (search.value.trim()) params.search = search.value.trim()
    const { data } = await api.get('/api/v1/comments', { params })
    items.value = data.items || []
    total.value = data.total || 0
    const s = await api.get('/api/v1/comments/stats', {
      params: siteFilter.value ? { site_id: siteFilter.value } : {},
    })
    stats.value = s.data.by_status || {}
  } catch (e: any) { alert(e?.response?.data?.detail || t("dashboard.loadFailed")) } finally { loading.value = false }
}
async function act(c: Comment, status: string) {
  await api.patch(`/api/v1/comments/${c.id}`, { status })
  await load()
}
async function remove(c: Comment) {
  if (!window.confirm(t("comments.确认删除_1hy5af"))) return
  await api.delete(`/api/v1/comments/${c.id}`)
  await load()
}
function statusLabel(s: string) {
  return ({ pending: t("comments.待审核_eftvg"), approved: t("comments.已通过_ego67"), spam: t("comments.垃圾_fd3v"), deleted: t("comments.已删除_e65yu") } as Record<string, string>)[s] || s
}
function statusColor(s: string) {
  return ({ pending: 'bg-yellow-50 text-yellow-600', approved: 'bg-green-50 text-green-600', spam: 'bg-red-50 text-red-600', deleted: 'bg-ink-50 text-ink-400' } as Record<string, string>)[s] || 'bg-ink-50'
}
function onFilterChange() { page.value = 1; load() }
function onPageChange(p: number) { page.value = p; load() }

onMounted(async () => {
  try {
    const { data } = await api.get('/api/v1/cms/sites')
    sites.value = data.items || data || []
  } catch { /* ignore */ }
  await load()
})
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6 gap-3 flex-wrap">
      <div class="flex items-center gap-3">
        <h1 class="text-2xl font-semibold tracking-tight">{{ t("comments.text_1ct9fq") }}</h1>
        <span v-if="stats.pending" class="text-xs px-2 py-1 bg-yellow-50 text-yellow-600 rounded">{{ stats.pending }} {{ $t('comments.条待审核_dfudq3') }}</span>
        <span class="text-xs text-ink-400">共 {{ total }} 条</span>
      </div>
      <div class="flex items-center gap-2 flex-wrap">
        <input v-model="search" class="input w-full sm:w-48" placeholder="搜索评论内容" />
        <select v-model="siteFilter" class="input w-full sm:w-36" @change="onFilterChange">
          <option value="">全部站点</option>
          <option v-for="s in sites" :key="s.id" :value="String(s.id)">{{ s.name }}</option>
        </select>
        <select v-model="statusFilter" class="input w-full sm:w-36" @change="onFilterChange">
          <option value="">{{ t("entryList.全部状态_avez63") }}</option>
          <option value="pending">{{ t("comments.待审核_eftvg") }}</option>
          <option value="approved">{{ t("comments.已通过_ego67") }}</option>
          <option value="spam">{{ t("comments.垃圾_fd3v") }}</option>
          <option value="deleted">{{ t("comments.已删除_e65yu") }}</option>
        </select>
      </div>
    </div>

    <div class="card overflow-hidden">
      <div v-if="loading" class="text-ink-500 p-6">{{ t("apiKeys.加载中_b0k5km") }}</div>
      <table v-else class="w-full text-sm">
        <thead>
          <tr class="text-left text-ink-400 border-b">
            <th class="p-3">站点</th>
            <th class="p-3">{{ t("comments.content") }}</th>
            <th class="p-3">{{ t("comments.作者_e78p") }}</th>
            <th class="p-3">{{ t("comments.status") }}</th>
            <th class="p-3">{{ t("comments.time") }}</th>
            <th class="p-3 text-right">{{ t("comments.actions") }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="c in items" :key="c.id" class="border-b last:border-0 align-top">
            <td class="p-3 text-xs text-ink-500 whitespace-nowrap">{{ siteName(c.site_id) }}</td>
            <td class="p-3">
              <div class="text-ink-500 text-xs mb-1">{{ c.content_type_key }} / #{{ c.object_id }}<span v-if="c.parent_id" class="ml-1 text-ink-400">{{ $t('comments.回复_bbh3ci') }}{{ c.parent_id }}</span></div>
              <div class="line-clamp-2">{{ c.content }}</div>
            </td>
            <td class="p-3">
              <div class="font-medium">{{ c.author_name }}<span v-if="c.origin === 'member'" class="ml-1 text-xs px-1.5 py-0.5 rounded bg-blue-50 text-blue-600">会员</span></div>
              <div v-if="c.author_email" class="text-xs text-ink-400">{{ c.author_email }}</div>
            </td>
            <td class="p-3"><span class="text-xs px-1.5 py-0.5 rounded" :class="statusColor(c.status)">{{ statusLabel(c.status) }}</span></td>
            <td class="p-3 text-xs text-ink-400">{{ c.created_at ? new Date(c.created_at).toLocaleString() : '' }}</td>
            <td class="p-3 text-right space-x-2 whitespace-nowrap">
              <template v-if="c.status === 'pending'">
                <button class="btn-ghost text-sm text-green-600" @click="act(c, 'approved')">{{ t("comments.通过_past") }}</button>
                <button class="btn-ghost text-sm text-red-600" @click="act(c, 'reject')">{{ t("comments.驳回_qqx7") }}</button>
              </template>
              <button v-if="c.status === 'approved'" class="btn-ghost text-sm text-red-600" @click="act(c, 'spam')">{{ t("comments.垃圾_fd3v") }}</button>
              <button class="btn-ghost text-sm text-ink-500" @click="remove(c)">{{ t("comments.delete") }}</button>
            </td>
          </tr>
          <tr v-if="!items.length"><td colspan="6" class="p-6 text-center text-ink-400">{{ t("comments.暂无评论_dd1vv8") }}</td></tr>
        </tbody>
      </table>
    </div>

    <div v-if="totalPages > 1" class="mt-4 flex items-center gap-2 text-sm">
      <button class="btn-ghost" :disabled="page <= 1" @click="onPageChange(page - 1)">上一页</button>
      <span>{{ page }} / {{ totalPages }} · 共 {{ total }} 条</span>
      <button class="btn-ghost" :disabled="page >= totalPages" @click="onPageChange(page + 1)">下一页</button>
    </div>
  </div>
</template>
