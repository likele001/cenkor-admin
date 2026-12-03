<script setup lang="ts">
/**
 * CMS → 会员管理
 *
 * 每个站点一套会员（按 site_id 隔离），本页只管理当前站点。
 * 前台入口是站点域名下的 /account，后台在这里管人、管积分、管等级。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '@/lib/api'

interface MemberLevel {
  id: number
  name: string
  slug: string
  sort: number
  min_points: number
  price_cents: number
  discount_percent: number
  benefits: string[]
  is_default: boolean
  status: string
  members?: number
}

interface Member {
  id: number
  username: string
  nickname: string
  avatar: string | null
  gender: string | null
  birthday: string | null
  bio: string | null
  phone: string | null
  email: string | null
  points: number
  status: string
  level_id: number | null
  level: MemberLevel | null
  last_login_at: string | null
  created_at: string | null
  remark: string | null
  last_login_ip: string | null
}

interface PointLog {
  id: number
  change: number
  balance: number
  kind: string
  reason: string | null
  created_at: string | null
}

interface LoginLog {
  id: number
  ip: string | null
  user_agent: string | null
  action: string | null
  status: string | null
  created_at: string | null
}

const tab = ref<'members' | 'levels'>('members')
const loading = ref(false)
const error = ref('')

const stats = ref({ total: 0, new_today: 0, active_week: 0, disabled: 0 })
const members = ref<Member[]>([])
const levels = ref<MemberLevel[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const keyword = ref('')
const statusFilter = ref('')
const levelFilter = ref<number | ''>('')
const selected = ref<number[]>([])
const exporting = ref(false)

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
const allChecked = computed(() => members.value.length > 0 && selected.value.length === members.value.length)

// 详情抽屉
const detailOpen = ref(false)
const detailLoading = ref(false)
const detail = ref<{
  member: Member
  points_logs: PointLog[]
  login_logs: LoginLog[]
  favorites: number
} | null>(null)
const remarkDraft = ref('')

// 调整积分
const pointsOpen = ref(false)
const pointsTarget = ref<Member | null>(null)
const pointsForm = ref({ change: 0, reason: '' })

// 发送站内信
const messageOpen = ref(false)
const messageTarget = ref<Member | null>(null)
const messageForm = ref({ title: '', body: '', category: 'system', link: '' })

// 等级编辑
const levelOpen = ref(false)
const levelEditing = ref<MemberLevel | null>(null)
const levelForm = ref({
  name: '', slug: '', sort: 0, min_points: 0, price_cents: 0,
  discount_percent: 100, benefits: '', is_default: false, status: 'active',
})
const saving = ref(false)

function errMsg(e: any) {
  const d = e?.response?.data?.detail
  return typeof d === 'string' ? d : JSON.stringify(d || e?.message || '操作失败')
}

async function loadStats() {
  const { data } = await api.get('/api/v1/cms/member-admin/stats')
  stats.value = data
}

async function loadLevels() {
  const { data } = await api.get('/api/v1/cms/member-admin/levels')
  levels.value = data.items
}

async function loadMembers() {
  loading.value = true
  error.value = ''
  try {
    const params = new URLSearchParams({ page: String(page.value), page_size: String(pageSize) })
    if (keyword.value) params.set('keyword', keyword.value)
    if (statusFilter.value) params.set('status', statusFilter.value)
    if (levelFilter.value) params.set('level_id', String(levelFilter.value))
    const { data } = await api.get(`/api/v1/cms/member-admin/members?${params}`)
    members.value = data.items
    total.value = data.total
    selected.value = []
  } catch (e: any) {
    error.value = errMsg(e)
  } finally {
    loading.value = false
  }
}

async function loadAll() {
  try {
    await Promise.all([loadStats(), loadLevels(), loadMembers()])
  } catch (e: any) {
    error.value = errMsg(e)
  }
}

function search() {
  page.value = 1
  loadMembers()
}

function toggleAll() {
  selected.value = allChecked.value ? [] : members.value.map((m) => m.id)
}

async function bulk(action: 'enable' | 'disable' | 'delete') {
  if (!selected.value.length) return
  const label = { enable: '启用', disable: '禁用', delete: '删除' }[action]
  if (!confirm(`确定${label}选中的 ${selected.value.length} 个会员？`)) return
  try {
    await api.post('/api/v1/cms/member-admin/members/bulk', { ids: selected.value, action })
    await loadAll()
  } catch (e: any) {
    alert(errMsg(e))
  }
}

async function changeStatus(m: Member) {
  const next = m.status === 'active' ? 'disabled' : 'active'
  if (!confirm(`确定将 ${m.username} ${next === 'active' ? '启用' : '禁用'}？`)) return
  try {
    await api.patch(`/api/v1/cms/member-admin/members/${m.id}`, { status: next })
    await loadAll()
  } catch (e: any) {
    alert(errMsg(e))
  }
}

async function changeLevel(m: Member, levelId: number) {
  try {
    await api.patch(`/api/v1/cms/member-admin/members/${m.id}`, { level_id: levelId })
    await loadMembers()
  } catch (e: any) {
    alert(errMsg(e))
  }
}

async function openDetail(m: Member) {
  detailOpen.value = true
  detailLoading.value = true
  detail.value = null
  try {
    const { data } = await api.get(`/api/v1/cms/member-admin/members/${m.id}`)
    detail.value = data
    remarkDraft.value = data.member.remark || ''
  } catch (e: any) {
    alert(errMsg(e))
    detailOpen.value = false
  } finally {
    detailLoading.value = false
  }
}

async function saveRemark() {
  if (!detail.value) return
  try {
    await api.patch(`/api/v1/cms/member-admin/members/${detail.value.member.id}`, {
      remark: remarkDraft.value,
    })
    detail.value.member.remark = remarkDraft.value
    alert('备注已保存')
    await loadMembers()
  } catch (e: any) {
    alert(errMsg(e))
  }
}

function openPoints(m: Member) {
  pointsTarget.value = m
  pointsForm.value = { change: 0, reason: '' }
  pointsOpen.value = true
}

async function submitPoints() {
  if (!pointsTarget.value) return
  if (!pointsForm.value.change) {
    alert('调整值不能为 0（正数增加、负数扣减）')
    return
  }
  saving.value = true
  try {
    await api.post(`/api/v1/cms/member-admin/members/${pointsTarget.value.id}/points`, {
      change: Number(pointsForm.value.change),
      reason: pointsForm.value.reason || '后台调整',
    })
    pointsOpen.value = false
    await loadAll()
    if (detailOpen.value && detail.value) await openDetail(detail.value.member)
  } catch (e: any) {
    alert(errMsg(e))
  } finally {
    saving.value = false
  }
}

function openMessage(m: Member) {
  messageTarget.value = m
  messageForm.value = { title: '', body: '', category: 'system', link: '' }
  messageOpen.value = true
}

async function submitMessage() {
  if (!messageTarget.value) return
  if (!messageForm.value.title.trim()) {
    alert('请填写消息标题')
    return
  }
  saving.value = true
  try {
    await api.post(`/api/v1/cms/member-admin/members/${messageTarget.value.id}/message`, messageForm.value)
    messageOpen.value = false
    alert('消息已发送')
  } catch (e: any) {
    alert(errMsg(e))
  } finally {
    saving.value = false
  }
}

function openLevel(l: MemberLevel | null) {
  levelEditing.value = l
  if (l) {
    levelForm.value = {
      name: l.name, slug: l.slug, sort: l.sort, min_points: l.min_points,
      price_cents: l.price_cents, discount_percent: l.discount_percent,
      benefits: (l.benefits || []).join('\n'), is_default: l.is_default, status: l.status,
    }
  } else {
    levelForm.value = {
      name: '', slug: '', sort: 0, min_points: 0, price_cents: 0,
      discount_percent: 100, benefits: '', is_default: false, status: 'active',
    }
  }
  levelOpen.value = true
}

async function submitLevel() {
  if (!levelForm.value.name.trim() || !levelForm.value.slug.trim()) {
    alert('等级名称和标识必填')
    return
  }
  const payload = {
    ...levelForm.value,
    price_cents: Number(levelForm.value.price_cents),
    min_points: Number(levelForm.value.min_points),
    sort: Number(levelForm.value.sort),
    discount_percent: Number(levelForm.value.discount_percent),
    benefits: levelForm.value.benefits
      .split('\n')
      .map((s) => s.trim())
      .filter(Boolean),
  }
  saving.value = true
  try {
    if (levelEditing.value) {
      await api.patch(`/api/v1/cms/member-admin/levels/${levelEditing.value.id}`, payload)
    } else {
      await api.post('/api/v1/cms/member-admin/levels', payload)
    }
    levelOpen.value = false
    await loadLevels()
  } catch (e: any) {
    alert(errMsg(e))
  } finally {
    saving.value = false
  }
}

async function deleteLevel(l: MemberLevel) {
  if (!confirm(`确定删除等级「${l.name}」？`)) return
  try {
    await api.delete(`/api/v1/cms/member-admin/levels/${l.id}`)
    await loadLevels()
  } catch (e: any) {
    alert(errMsg(e))
  }
}

async function exportCsv() {
  exporting.value = true
  try {
    const res = await api.get('/api/v1/cms/member-admin/export', { responseType: 'blob' })
    const url = URL.createObjectURL(res.data)
    const a = document.createElement('a')
    a.href = url
    a.download = `members-${new Date().toISOString().slice(0, 10)}.csv`
    a.click()
    URL.revokeObjectURL(url)
  } catch (e: any) {
    alert(errMsg(e))
  } finally {
    exporting.value = false
  }
}

function statusLabel(s: string) {
  return { active: '正常', disabled: '禁用', pending: '待审核' }[s] || s
}

onMounted(loadAll)
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-2xl font-semibold tracking-tight">会员管理</h1>
        <p class="text-ink-500">管理当前站点的前台会员、积分与等级权益</p>
      </div>
      <button class="btn-ghost" :disabled="exporting" @click="exportCsv">
        {{ exporting ? '导出中…' : '导出 CSV' }}
      </button>
    </div>

    <!-- 数据概览 -->
    <div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
      <div class="card py-3">
        <div class="text-xs text-ink-500">会员总数</div>
        <div class="text-2xl font-semibold">{{ stats.total }}</div>
      </div>
      <div class="card py-3">
        <div class="text-xs text-ink-500">今日新增</div>
        <div class="text-2xl font-semibold text-blue-600">{{ stats.new_today }}</div>
      </div>
      <div class="card py-3">
        <div class="text-xs text-ink-500">近 7 天活跃</div>
        <div class="text-2xl font-semibold text-green-600">{{ stats.active_week }}</div>
      </div>
      <div class="card py-3">
        <div class="text-xs text-ink-500">禁用</div>
        <div class="text-2xl font-semibold text-amber-600">{{ stats.disabled }}</div>
      </div>
    </div>

    <!-- Tab -->
    <div class="flex gap-2 mb-4">
      <button
        class="px-3 py-1.5 rounded-lg text-sm"
        :class="tab === 'members' ? 'bg-ink-900 text-white' : 'bg-white border border-ink-200 text-ink-600'"
        @click="tab = 'members'"
      >会员列表</button>
      <button
        class="px-3 py-1.5 rounded-lg text-sm"
        :class="tab === 'levels' ? 'bg-ink-900 text-white' : 'bg-white border border-ink-200 text-ink-600'"
        @click="tab = 'levels'"
      >等级配置</button>
    </div>

    <p v-if="error" class="text-sm text-red-600 mb-3">{{ error }}</p>

    <!-- 会员列表 -->
    <template v-if="tab === 'members'">
      <div class="card mb-4 flex flex-wrap gap-3 items-center">
        <input
          v-model="keyword"
          type="text"
          class="input w-full sm:w-60"
          placeholder="用户名 / 昵称 / 手机 / 邮箱"
          @keyup.enter="search"
        />
        <select v-model="statusFilter" class="input w-full sm:w-32" @change="search">
          <option value="">全部状态</option>
          <option value="active">正常</option>
          <option value="disabled">禁用</option>
          <option value="pending">待审核</option>
        </select>
        <select v-model="levelFilter" class="input w-full sm:w-40" @change="search">
          <option value="">全部等级</option>
          <option v-for="l in levels" :key="l.id" :value="l.id">{{ l.name }}</option>
        </select>
        <button class="btn-ghost" @click="search">搜索</button>
      </div>

      <div v-if="selected.length" class="card mb-3 py-2 flex items-center gap-3 text-sm">
        <span class="text-ink-500">已选 {{ selected.length }} 个</span>
        <button class="text-green-600" @click="bulk('enable')">批量启用</button>
        <button class="text-amber-600" @click="bulk('disable')">批量禁用</button>
        <button class="text-red-600" @click="bulk('delete')">批量删除</button>
      </div>

      <div v-if="loading" class="card text-ink-500">加载中…</div>
      <table v-else class="w-full text-sm">
        <thead class="text-left text-ink-500 border-b">
          <tr>
            <th class="py-2 px-2 w-8">
              <input type="checkbox" :checked="allChecked" @change="toggleAll" />
            </th>
            <th class="py-2 px-2">ID</th>
            <th class="py-2 px-2">会员</th>
            <th class="py-2 px-2">等级</th>
            <th class="py-2 px-2">积分</th>
            <th class="py-2 px-2">状态</th>
            <th class="py-2 px-2">最后登录</th>
            <th class="py-2 px-2">注册时间</th>
            <th class="py-2 px-2 w-full sm:w-56">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="m in members" :key="m.id" class="border-b hover:bg-ink-50">
            <td class="py-2 px-2">
              <input v-model="selected" type="checkbox" :value="m.id" />
            </td>
            <td class="py-2 px-2 text-ink-500">{{ m.id }}</td>
            <td class="py-2 px-2">
              <div class="flex items-center gap-2">
                <img v-if="m.avatar" :src="m.avatar" class="w-8 h-8 rounded-full object-cover" />
                <div v-else class="w-8 h-8 rounded-full bg-ink-200 flex items-center justify-center text-xs text-ink-500">
                  {{ (m.nickname || m.username || '?')[0].toUpperCase() }}
                </div>
                <div>
                  <div class="font-medium">{{ m.nickname || m.username }}</div>
                  <div class="text-xs text-ink-400">@{{ m.username }}<span v-if="m.phone"> · {{ m.phone }}</span></div>
                </div>
              </div>
            </td>
            <td class="py-2 px-2">
              <select
                class="input text-xs"
                :value="m.level_id || ''"
                @change="changeLevel(m, Number(($event.target as HTMLSelectElement).value))"
              >
                <option value="" disabled>未分配</option>
                <option v-for="l in levels" :key="l.id" :value="l.id">{{ l.name }}</option>
              </select>
            </td>
            <td class="py-2 px-2">{{ m.points }}</td>
            <td class="py-2 px-2">
              <span
                class="text-xs px-1.5 py-0.5 rounded"
                :class="m.status === 'active' ? 'bg-green-50 text-green-700' : 'bg-amber-50 text-amber-700'"
              >{{ statusLabel(m.status) }}</span>
            </td>
            <td class="py-2 px-2 text-ink-500 text-xs">
              <div>{{ m.last_login_at?.slice(0, 16) || '-' }}</div>
              <div class="text-ink-400">{{ m.last_login_ip || '' }}</div>
            </td>
            <td class="py-2 px-2 text-ink-500 text-xs">{{ m.created_at?.slice(0, 10) }}</td>
            <td class="py-2 px-2 space-x-2 whitespace-nowrap">
              <button class="text-xs text-blue-600" @click="openDetail(m)">详情</button>
              <button class="text-xs text-indigo-600" @click="openPoints(m)">调积分</button>
              <button class="text-xs text-teal-600" @click="openMessage(m)">发消息</button>
              <button
                class="text-xs"
                :class="m.status === 'active' ? 'text-amber-600' : 'text-green-600'"
                @click="changeStatus(m)"
              >{{ m.status === 'active' ? '禁用' : '启用' }}</button>
            </td>
          </tr>
          <tr v-if="!members.length">
            <td colspan="9" class="py-6 text-center text-ink-400">暂无会员</td>
          </tr>
        </tbody>
      </table>

      <div v-if="totalPages > 1" class="mt-4 flex items-center justify-center gap-2 text-sm">
        <button class="btn-ghost" :disabled="page <= 1" @click="page--; loadMembers()">上一页</button>
        <span>{{ page }} / {{ totalPages }}（共 {{ total }} 人）</span>
        <button class="btn-ghost" :disabled="page >= totalPages" @click="page++; loadMembers()">下一页</button>
      </div>
    </template>

    <!-- 等级配置 -->
    <template v-else>
      <div class="card mb-4 flex items-center justify-between">
        <p class="text-sm text-ink-500">等级按积分自动升级；勾选「默认」的等级用于新注册会员。</p>
        <button class="btn-primary" @click="openLevel(null)">新建等级</button>
      </div>
      <table class="w-full text-sm">
        <thead class="text-left text-ink-500 border-b">
          <tr>
            <th class="py-2 px-2">名称</th>
            <th class="py-2 px-2">标识</th>
            <th class="py-2 px-2">升级积分</th>
            <th class="py-2 px-2">价格</th>
            <th class="py-2 px-2">折扣</th>
            <th class="py-2 px-2">会员数</th>
            <th class="py-2 px-2">默认</th>
            <th class="py-2 px-2">状态</th>
            <th class="py-2 px-2 w-full sm:w-32">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="l in levels" :key="l.id" class="border-b hover:bg-ink-50">
            <td class="py-2 px-2 font-medium">{{ l.name }}</td>
            <td class="py-2 px-2 text-ink-500">{{ l.slug }}</td>
            <td class="py-2 px-2">{{ l.min_points }}</td>
            <td class="py-2 px-2">{{ l.price_cents ? `¥${(l.price_cents / 100).toFixed(2)}` : '免费' }}</td>
            <td class="py-2 px-2">{{ (l.discount_percent / 10).toFixed(1) }} 折</td>
            <td class="py-2 px-2">{{ l.members ?? 0 }}</td>
            <td class="py-2 px-2">{{ l.is_default ? '是' : '-' }}</td>
            <td class="py-2 px-2">
              <span class="text-xs px-1.5 py-0.5 rounded" :class="l.status === 'active' ? 'bg-green-50 text-green-700' : 'bg-ink-100 text-ink-500'">
                {{ l.status === 'active' ? '启用' : '停用' }}
              </span>
            </td>
            <td class="py-2 px-2 space-x-2">
              <button class="text-xs text-blue-600" @click="openLevel(l)">编辑</button>
              <button class="text-xs text-red-600" @click="deleteLevel(l)">删除</button>
            </td>
          </tr>
          <tr v-if="!levels.length">
            <td colspan="9" class="py-6 text-center text-ink-400">还没有等级，先新建一个默认等级</td>
          </tr>
        </tbody>
      </table>
    </template>

    <!-- 会员详情 -->
    <div v-if="detailOpen" class="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4" @click.self="detailOpen = false">
      <div class="bg-white rounded-lg shadow-xl w-full max-w-3xl max-h-[90vh] overflow-y-auto p-6">
        <div class="flex items-start justify-between mb-4">
          <h2 class="text-lg font-semibold">会员详情</h2>
          <button class="text-ink-400" @click="detailOpen = false">关闭</button>
        </div>
        <div v-if="detailLoading" class="text-ink-500">加载中…</div>
        <template v-else-if="detail">
          <div class="flex items-center gap-3 mb-4">
            <img v-if="detail.member.avatar" :src="detail.member.avatar" class="w-12 h-12 rounded-full object-cover" />
            <div v-else class="w-12 h-12 rounded-full bg-ink-200 flex items-center justify-center">
              {{ (detail.member.nickname || detail.member.username || '?')[0].toUpperCase() }}
            </div>
            <div>
              <div class="font-semibold">{{ detail.member.nickname }} <span class="text-ink-400 text-sm">@{{ detail.member.username }}</span></div>
              <div class="text-xs text-ink-500">
                {{ detail.member.level?.name || '无等级' }} · 积分 {{ detail.member.points }} · 收藏 {{ detail.favorites }} · {{ statusLabel(detail.member.status) }}
              </div>
            </div>
          </div>

          <div class="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-4 text-sm">
            <div><div class="text-xs text-ink-400">手机</div>{{ detail.member.phone || '-' }}</div>
            <div><div class="text-xs text-ink-400">邮箱</div>{{ detail.member.email || '-' }}</div>
            <div><div class="text-xs text-ink-400">注册时间</div>{{ detail.member.created_at?.slice(0, 16) || '-' }}</div>
            <div><div class="text-xs text-ink-400">最后登录</div>{{ detail.member.last_login_at?.slice(0, 16) || '-' }}</div>
          </div>

          <div class="mb-4">
            <label class="block text-sm font-medium mb-1">CRM 备注</label>
            <textarea v-model="remarkDraft" rows="2" class="input w-full" placeholder="仅后台可见，例如来源、意向、沟通记录"></textarea>
            <button class="btn-ghost mt-2 text-sm" @click="saveRemark">保存备注</button>
          </div>

          <h3 class="font-medium mb-2">积分流水（最近 30 条）</h3>
          <table class="w-full text-xs mb-4">
            <thead class="text-left text-ink-500 border-b">
              <tr><th class="py-1">时间</th><th class="py-1">变动</th><th class="py-1">余额</th><th class="py-1">类型</th><th class="py-1">说明</th></tr>
            </thead>
            <tbody>
              <tr v-for="p in detail.points_logs" :key="p.id" class="border-b">
                <td class="py-1 text-ink-500">{{ p.created_at?.slice(0, 16) }}</td>
                <td class="py-1" :class="p.change >= 0 ? 'text-green-600' : 'text-red-600'">{{ p.change >= 0 ? '+' : '' }}{{ p.change }}</td>
                <td class="py-1">{{ p.balance }}</td>
                <td class="py-1">{{ p.kind }}</td>
                <td class="py-1 text-ink-500">{{ p.reason || '-' }}</td>
              </tr>
              <tr v-if="!detail.points_logs.length"><td colspan="5" class="py-3 text-center text-ink-400">暂无记录</td></tr>
            </tbody>
          </table>

          <h3 class="font-medium mb-2">登录记录（最近 20 条）</h3>
          <table class="w-full text-xs">
            <thead class="text-left text-ink-500 border-b">
              <tr><th class="py-1">时间</th><th class="py-1">行为</th><th class="py-1">IP</th><th class="py-1">状态</th><th class="py-1">设备</th></tr>
            </thead>
            <tbody>
              <tr v-for="l in detail.login_logs" :key="l.id" class="border-b">
                <td class="py-1 text-ink-500">{{ l.created_at?.slice(0, 16) }}</td>
                <td class="py-1">{{ l.action || '-' }}</td>
                <td class="py-1">{{ l.ip || '-' }}</td>
                <td class="py-1">{{ l.status || '-' }}</td>
                <td class="py-1 text-ink-400 truncate max-w-xs">{{ l.user_agent || '-' }}</td>
              </tr>
              <tr v-if="!detail.login_logs.length"><td colspan="5" class="py-3 text-center text-ink-400">暂无记录</td></tr>
            </tbody>
          </table>
        </template>
      </div>
    </div>

    <!-- 调整积分 -->
    <div v-if="pointsOpen" class="fixed inset-0 bg-black/40 flex items-center justify-center z-50" @click.self="pointsOpen = false">
      <div class="bg-white rounded-lg shadow-xl w-full max-w-md p-6">
        <h2 class="text-lg font-semibold mb-1">调整积分</h2>
        <p class="text-sm text-ink-500 mb-4">{{ pointsTarget?.nickname }}（当前 {{ pointsTarget?.points }} 分）</p>
        <div class="space-y-3">
          <div>
            <label class="block text-sm font-medium mb-1">变动值（正数增加 / 负数扣减）</label>
            <input v-model.number="pointsForm.change" type="number" class="input w-full" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">原因</label>
            <input v-model="pointsForm.reason" class="input w-full" placeholder="默认：后台调整" />
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button class="btn-ghost" @click="pointsOpen = false">取消</button>
          <button class="btn-primary" :disabled="saving" @click="submitPoints">确定</button>
        </div>
      </div>
    </div>

    <!-- 发送消息 -->
    <div v-if="messageOpen" class="fixed inset-0 bg-black/40 flex items-center justify-center z-50" @click.self="messageOpen = false">
      <div class="bg-white rounded-lg shadow-xl w-full max-w-md p-6">
        <h2 class="text-lg font-semibold mb-1">发送站内信</h2>
        <p class="text-sm text-ink-500 mb-4">发给 {{ messageTarget?.nickname }}</p>
        <div class="space-y-3">
          <div>
            <label class="block text-sm font-medium mb-1">标题</label>
            <input v-model="messageForm.title" class="input w-full" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">内容</label>
            <textarea v-model="messageForm.body" rows="3" class="input w-full"></textarea>
          </div>
          <div class="grid grid-cols-2 gap-3">
            <div>
              <label class="block text-sm font-medium mb-1">分类</label>
              <select v-model="messageForm.category" class="input w-full">
                <option value="system">系统通知</option>
                <option value="order">业务通知</option>
                <option value="activity">活动通知</option>
                <option value="audit">审核通知</option>
              </select>
            </div>
            <div>
              <label class="block text-sm font-medium mb-1">跳转链接（可选）</label>
              <input v-model="messageForm.link" class="input w-full" placeholder="/account" />
            </div>
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button class="btn-ghost" @click="messageOpen = false">取消</button>
          <button class="btn-primary" :disabled="saving" @click="submitMessage">发送</button>
        </div>
      </div>
    </div>

    <!-- 等级编辑 -->
    <div v-if="levelOpen" class="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4" @click.self="levelOpen = false">
      <div class="bg-white rounded-lg shadow-xl w-full max-w-lg max-h-[90vh] overflow-y-auto p-6">
        <h2 class="text-lg font-semibold mb-4">{{ levelEditing ? '编辑等级' : '新建等级' }}</h2>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block text-sm font-medium mb-1">名称</label>
            <input v-model="levelForm.name" class="input w-full" placeholder="如：黄金会员" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">标识 slug</label>
            <input v-model="levelForm.slug" class="input w-full" placeholder="gold" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">升级所需积分</label>
            <input v-model.number="levelForm.min_points" type="number" class="input w-full" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">价格（分，付费等级填）</label>
            <input v-model.number="levelForm.price_cents" type="number" class="input w-full" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">折扣（100 = 原价）</label>
            <input v-model.number="levelForm.discount_percent" type="number" class="input w-full" />
          </div>
          <div>
            <label class="block text-sm font-medium mb-1">排序</label>
            <input v-model.number="levelForm.sort" type="number" class="input w-full" />
          </div>
        </div>
        <div class="mt-3">
          <label class="block text-sm font-medium mb-1">权益清单（每行一条）</label>
          <textarea v-model="levelForm.benefits" rows="3" class="input w-full" placeholder="会员价\n专属内容\n优先审核"></textarea>
        </div>
        <div class="flex items-center gap-4 mt-3 text-sm">
          <label class="flex items-center gap-1"><input v-model="levelForm.is_default" type="checkbox" /> 设为默认等级</label>
          <label class="flex items-center gap-1">
            <input v-model="levelForm.status" type="checkbox" true-value="active" false-value="disabled" /> 启用
          </label>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button class="btn-ghost" @click="levelOpen = false">取消</button>
          <button class="btn-primary" :disabled="saving" @click="submitLevel">保存</button>
        </div>
      </div>
    </div>
  </div>
</template>