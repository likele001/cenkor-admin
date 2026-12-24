<script setup lang="ts">
/**
 * CMS → 内链管理
 * 查看/筛选正文级站内内链，按站点统计覆盖率，删除单条或补建缺失内链。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '@/lib/api'

interface LinkRow {
  id: number
  site_id: number
  source_entry_id: number
  target_entry_id: number
  anchor_text: string
  insert_after: string | null
  status: string
  created_at: string | null
  source_title: string
  target_title: string
  target_url: string
}
interface SiteStat {
  site_id: number
  site_name: string
  domain: string | null
  entries: number
  linked_entries: number
  links: number
}

const rows = ref<LinkRow[]>([])
const stats = ref<SiteStat[]>([])
const totalEntries = ref(0)
const totalLinked = ref(0)
const totalLinks = ref(0)
const loading = ref(false)
const rebuilding = ref(false)
const search = ref('')
const siteFilter = ref('')
const statusFilter = ref('')
const page = ref(1)
const pageSize = 20
const total = ref(0)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
const coverage = computed(() => totalEntries.value ? ((totalLinked.value / totalEntries.value) * 100).toFixed(1) : '0.0')

let timer: ReturnType<typeof setTimeout> | null = null
watch(search, () => {
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => { page.value = 1; load() }, 300)
})

async function loadStats() {
  try {
    const { data } = await api.get('/api/v1/cms/entry-links/stats')
    stats.value = data.items || []
    totalEntries.value = data.total_entries || 0
    totalLinked.value = data.total_linked_entries || 0
    totalLinks.value = data.total_links || 0
  } catch { /* ignore */ }
}

async function load() {
  loading.value = true
  try {
    const params = new URLSearchParams({ page: String(page.value), page_size: String(pageSize) })
    if (siteFilter.value) params.set('site_id', siteFilter.value)
    if (statusFilter.value) params.set('status', statusFilter.value)
    if (search.value.trim()) params.set('search', search.value.trim())
    const { data } = await api.get(`/api/v1/cms/entry-links?${params}`)
    rows.value = data.items || []
    total.value = data.total || 0
  } catch (e: any) {
    alert(e?.response?.data?.detail || '加载内链失败')
  } finally { loading.value = false }
}

async function rebuild() {
  if (!confirm('将为缺少内链的已发布文章补建正文内链（最多 50 篇），确定继续？')) return
  rebuilding.value = true
  try {
    const { data } = await api.post('/api/v1/cms/entry-links/rebuild', {
      site_id: siteFilter.value ? Number(siteFilter.value) : null,
      limit: 50,
    })
    alert(`补建完成：扫描 ${data.scanned} 篇，新增内链 ${data.inserted} 条（覆盖 ${data.linked} 篇）`)
    await Promise.all([loadStats(), load()])
  } catch (e: any) {
    alert(e?.response?.data?.detail || '补建失败')
  } finally { rebuilding.value = false }
}

async function remove(row: LinkRow) {
  if (!confirm(`删除内链「${row.anchor_text}」并从正文移除对应链接？`)) return
  try {
    await api.delete(`/api/v1/cms/entry-links/${row.id}`)
    await Promise.all([loadStats(), load()])
  } catch (e: any) {
    alert(e?.response?.data?.detail || '删除失败')
  }
}

function onFilterChange() { page.value = 1; load() }
function onPageChange(p: number) { page.value = p; load() }

onMounted(async () => { await Promise.all([loadStats(), load()]) })
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-2xl font-semibold tracking-tight">内链管理</h1>
        <p class="text-ink-500">正文级站内链接 · 同站已发布文章主题词共现自动插入</p>
      </div>
      <button class="btn-primary" :disabled="rebuilding" @click="rebuild">
        {{ rebuilding ? '补建中…' : '补建缺失内链' }}
      </button>
    </div>

    <!-- 覆盖率总览 -->
    <div class="grid grid-cols-2 lg:grid-cols-4 gap-3 mb-5">
      <div class="card p-4">
        <div class="text-xs text-ink-500">已发布文章</div>
        <div class="text-2xl font-semibold mt-1">{{ totalEntries }}</div>
      </div>
      <div class="card p-4">
        <div class="text-xs text-ink-500">有内链文章</div>
        <div class="text-2xl font-semibold mt-1">{{ totalLinked }}</div>
      </div>
      <div class="card p-4">
        <div class="text-xs text-ink-500">正文内链总数</div>
        <div class="text-2xl font-semibold mt-1">{{ totalLinks }}</div>
      </div>
      <div class="card p-4">
        <div class="text-xs text-ink-500">覆盖率</div>
        <div class="text-2xl font-semibold mt-1 text-emerald-600">{{ coverage }}%</div>
      </div>
    </div>

    <div class="flex flex-wrap gap-2 mb-4">
      <div v-for="s in stats" :key="s.site_id" class="card px-3 py-2 text-xs flex items-center gap-2">
        <span class="font-medium">{{ s.site_name }}</span>
        <span class="text-ink-500">{{ s.linked_entries }}/{{ s.entries }} 篇 · {{ s.links }} 条</span>
        <button class="text-blue-600 hover:underline" @click="siteFilter = String(s.site_id); onFilterChange()">只看此站</button>
      </div>
    </div>

    <!-- 筛选 -->
    <div class="flex flex-wrap gap-2 mb-4">
      <input v-model="search" class="input w-full sm:w-64" placeholder="搜索锚文本 / 源文章 / 目标文章" />
      <select v-model="siteFilter" class="input w-full sm:w-40" @change="onFilterChange">
        <option value="">全部站点</option>
        <option v-for="s in stats" :key="s.site_id" :value="String(s.site_id)">{{ s.site_name }}</option>
      </select>
      <select v-model="statusFilter" class="input w-full sm:w-32" @change="onFilterChange">
        <option value="">全部状态</option>
        <option value="inserted">已插入</option>
        <option value="pending">待审核</option>
        <option value="approved">已通过</option>
        <option value="rejected">已拒绝</option>
      </select>
      <span class="self-center text-sm text-ink-500">共 {{ total }} 条</span>
    </div>

    <div v-if="loading" class="card text-ink-500 p-6">加载中…</div>
    <div v-else-if="rows.length === 0" class="card text-center text-ink-400 py-12">暂无内链记录</div>
    <div v-else class="card overflow-x-auto">
      <table class="w-full text-sm">
        <thead>
          <tr class="border-b text-left text-ink-500">
            <th class="p-3 w-16">ID</th>
            <th class="p-3">源文章</th>
            <th class="p-3 w-32">锚文本</th>
            <th class="p-3">目标文章</th>
            <th class="p-3 w-24">状态</th>
            <th class="p-3 w-28">时间</th>
            <th class="p-3 w-16">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.id" class="border-b last:border-0 hover:bg-gray-50">
            <td class="p-3 text-ink-400">{{ r.id }}</td>
            <td class="p-3">
              <router-link :to="`/cms/entries/${r.source_entry_id}`" class="text-blue-600 hover:underline line-clamp-1">
                {{ r.source_title }}
              </router-link>
              <div class="text-xs text-ink-400">站点 {{ r.site_id }} · #{{ r.source_entry_id }}</div>
            </td>
            <td class="p-3 font-medium text-emerald-700">{{ r.anchor_text }}</td>
            <td class="p-3">
              <a v-if="r.target_url" :href="r.target_url" target="_blank" class="text-blue-600 hover:underline line-clamp-1">
                {{ r.target_title }}
              </a>
              <span v-else>{{ r.target_title }}</span>
              <div class="text-xs text-ink-400">#{{ r.target_entry_id }}</div>
            </td>
            <td class="p-3">
              <span class="px-2 py-0.5 rounded text-xs bg-emerald-50 text-emerald-700">{{ r.status }}</span>
            </td>
            <td class="p-3 text-xs text-ink-400">{{ r.created_at ? r.created_at.slice(0, 16).replace('T', ' ') : '' }}</td>
            <td class="p-3">
              <button class="text-red-500 hover:text-red-700 text-xs" @click="remove(r)">删除</button>
            </td>
          </tr>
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
