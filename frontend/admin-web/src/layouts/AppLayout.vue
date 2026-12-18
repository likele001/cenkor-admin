<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useAuthStore } from '@/stores/auth'
import { api } from '@/lib/api'
import { pluginMenus } from '@/core/plugin'
import NotificationBell from '@/components/NotificationBell.vue'
import LocaleSwitcher from '@/components/LocaleSwitcher.vue'
import SiteSwitcher from '@/components/SiteSwitcher.vue'
import WsStatus from '@/components/WsStatus.vue'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()
const { t } = useI18n()
const me = ref(auth.user)
const sidebarOpen = ref(true)
const expandedGroup = ref<string | null>(null)
// 核心平台版本号（来自公开 /api/health）
const appVersion = ref('')

// 使用手册：手册站由仓库 docs/05-用户手册/ 同步而来，顶栏常驻入口，
// 按当前所在模块直达对应那本（否则客户得凭空记住域名，等于没有）。
const MANUAL_BASE = 'https://docs.user.023ent.net/cenkor-admin/05-用户手册'
const MANUAL_MAP: Record<string, string> = {
  '/cms': 'cms',
  '/builder': 'cms',
  '/crm': 'crm',
  '/erp': 'erp',
  '/mes': 'mes',
  '/workflow': 'workflow',
  '/payment': 'payment',
  '/tickets': 'tickets',
  '/cloud_storage': 'cloud_storage',
  '/cloud-storage': 'cloud_storage',
  '/announcements': 'announcements',
  '/notifications': 'notification',
  '/system/notifications': 'notification',
  '/links': 'links',
  '/quick_notes': 'quick_notes',
  '/quick-notes': 'quick_notes',
  '/my_todo': 'my_todo',
  '/my-todo': 'my_todo',
}
const MANUAL_LABEL: Record<string, string> = {
  cms: '内容管理',
  crm: 'CRM 销售管理',
  erp: 'ERP 管理',
  mes: 'MES 制造执行',
  workflow: '工作流审批',
  payment: '支付中心',
  tickets: '工单管理',
  cloud_storage: '云存储',
  announcements: '公告管理',
  notification: '通知管理',
  links: '链接收藏',
  quick_notes: 'Quick Notes',
  my_todo: 'My Todo',
}
// 最长前缀优先，避免短前缀误命中
const manualKey = computed(() => {
  const p = route.path
  const hit = Object.keys(MANUAL_MAP)
    .filter((k) => p === k || p.startsWith(k + '/'))
    .sort((a, b) => b.length - a.length)[0]
  return (hit && MANUAL_MAP[hit]) || ''
})
const manualUrl = computed(() =>
  manualKey.value ? `${MANUAL_BASE}/${manualKey.value}_操作手册` : `${MANUAL_BASE}/`,
)
const manualLabel = computed(() => {
  const k = manualKey.value
  if (!k) return t('appLayout.用户手册总目录')
  const mk = Object.keys(MANUAL_MAP).find((p) => MANUAL_MAP[p] === k)
  const dbKey = k === 'notification' ? 'system:notifications' : k.replace(/_/g, ':')
  const tk = `nav.menu.${dbKey.replace(/:/g, '__')}`
  const tv = t(tk)
  if (tv !== tk) return tv
  return MANUAL_LABEL[k] || t('appLayout.用户手册总目录')
})

interface MenuItem {
  id: number
  key: string
  title: string
  path: string | null
  parent_id: number | null
  icon: string | null
  sort?: number
}

// 首页装修：新功能，老库的菜单表里没有这条记录，前端兜底一个入口。
const HOME_BLOCKS_MENU: MenuItem = {
  id: 9997,
  key: 'cms:home-blocks',
  title: '首页装修',
  path: '/cms/home-blocks',
  parent_id: null,
  icon: 'layout',
  sort: 79,
}

// 广告位：新功能，老库菜单表无记录，前端兜底入口。
const ADS_MENU: MenuItem = {
  id: 9996,
  key: 'cms:ads',
  title: '广告位',
  path: '/cms/ads',
  parent_id: null,
  icon: 'megaphone',
  sort: 78,
}

// 会员管理菜单由后端按站点动态生成，老库可能还没有这条记录。
// 这里做一次性兜底，保证升级后不用先去菜单表里手动加才能看到入口。
const MEMBER_MENU: MenuItem = {
  id: 9998,
  key: 'cms:members',
  title: '会员管理',
  path: '/cms/members',
  parent_id: null,
  icon: 'users',
  sort: 80,
}
function withMemberMenu(items: MenuItem[]): MenuItem[] {
  let out = items.some((m) => m.path === '/cms/home-blocks')
    ? items
    : [...items, HOME_BLOCKS_MENU]
  if (!out.some((m) => m.path === '/cms/ads')) out = [...out, ADS_MENU]
  if (!out.some((m) => m.path === '/cms/members')) out = [...out, MEMBER_MENU]
  return out
}

const flatMenus = computed(() => {
  const backend = me.value?.menus ?? []
  const plugins = pluginMenus.value
  if (!plugins.length) return withMemberMenu(backend)
  // 将插件菜单转换为与后端菜单相同的格式合并
  // 按 (key, path) 去重：后端优先（已绑定角色权限），插件仅作补充
  const seen = new Set<string>()
  for (const m of backend) seen.add(`${m.key}::${m.path ?? ''}`)
  const pluginItems: MenuItem[] = []
  for (let i = 0; i < plugins.length; i++) {
    const m = plugins[i]
    const dedup = `${m.key}::${m.path ?? ''}`
    if (seen.has(dedup)) continue
    seen.add(dedup)
    pluginItems.push({
      id: 9999 + i,
      key: m.key,
      title: m.title,
      path: m.path,
      parent_id: m.parentId ?? null,
      icon: m.icon ?? null,
      sort: m.sort ?? 90,
    })
  }
  return withMemberMenu([...backend, ...pluginItems])
})

const navKeyMap: Record<string, string> = {
  '/': 'nav.dashboard',
  '/cms/content-types': 'nav.contentTypes',
  '/cms/categories': 'nav.categories',
  '/cms/tags': 'nav.tags',
  '/cms/entries': 'nav.entries',
  '/cms/products': 'nav.products',
  '/cms/cases': 'nav.cases',
  '/cms/news': 'nav.news',
  '/cms/site': 'nav.site',
  '/cms/url-rules': 'nav.urlRules',
  '/cms/media': 'nav.media',
  '/cms/members': 'nav.members',
  '/cms/templates': 'nav.templates',
  '/cms/theme-market': 'nav.themeMarket',
  '/system/users': 'nav.users',
  '/system/portal-users': 'nav.portalUsers',
  '/system/roles': 'nav.roles',
  '/system/menus': 'nav.menus',
  '/system/apps': 'nav.apps',
  '/system/audit': 'nav.audit',
  '/system/api-keys': 'nav.apiKeys',
  '/system/tasks': 'nav.tasks',
  '/system/settings': 'nav.settings',
  '/system/notifications': 'nav.notifications',
  '/announcements': 'nav.announcements',
  '/tickets': 'nav.tickets',
  '/links': 'nav.links',
}

// 菜单标题：数据库里存的是中文 title，翻译走 nav.menu.<key>（key 里的 ':' 换成 '__'）。
// 找不到译文时回退数据库 title，保证新增菜单不会显示成裸 key。
function resolveTitle(item: { title?: string; key?: string; path?: string | null }) {
  if (item.key) {
    const mk = `nav.menu.${item.key.replace(/:/g, '__')}`
    const mt = t(mk)
    if (mt !== mk) return mt
  }
  if (item.key && item.path && navKeyMap[item.path]) {
    const nk = t(navKeyMap[item.path])
    if (nk !== navKeyMap[item.path]) return nk
  }
  if (item.key) {
    const k = `nav.${item.key.replace(/^cms:|^system:|^announcements:|^tickets:|^links:/, '')}`
    const translated = t(k)
    if (translated !== k) return translated
  }
  return item.title || ''
}

// 图标解析：优先按 emoji / 字符串直接渲染；lucide 风格名 → emoji 映射
const ICON_MAP: Record<string, string> = {
  'newspaper': '📄',
  'settings-2': '⚙️',
  'settings': '⚙️',
  'megaphone': '📢',
  'ticket': '🎫',
  'link': '🔗',
  'sticky-note': '📝',
  'list-todo': '✅',
  'database': '🗄️',
  'layout-dashboard': '📊',
  'users': '👥',
  'shield': '🛡️',
  'activity': '📈',
  'upload-cloud': '☁️',
  'bell': '🔔',
  'key': '🔑',
  'cog': '⚙️',
  'folder': '📁',
  'tag': '🏷️',
  'package': '📦',
  'puzzle': '🧩',
  'globe': '🌐',
  'image': '🖼️',
  'shopping-bag': '🛍️',
}
function resolveIcon(icon: string | null | undefined): string {
  if (!icon) return ''
  // 已经是 emoji（包含非 ASCII 字符）就直接显示
  if (icon.length <= 4 || /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u.test(icon)) {
    return icon
  }
  return ICON_MAP[icon] || '📋'
}

// 构建侧边栏菜单树
const sidebarMenus = computed(() => {
  const menus = flatMenus.value
  if (menus.length === 0) return []

  const groups: { key: string; title: string; icon: string; items: MenuItem[] }[] = []
  const orphans: MenuItem[] = []

  // 找出分组（无 path 的父级）
  const groupMap: Record<number, { key: string; title: string; icon: string; items: MenuItem[] }> = {}

  for (const m of menus) {
    if (!m.path && m.parent_id === null) {
      // 可能是分组
      groupMap[m.id] = { key: m.key, title: resolveTitle(m), icon: m.icon || '', items: [] }
    }
  }

  for (const m of menus) {
    if (m.path) {
      if (m.parent_id && groupMap[m.parent_id]) {
        groupMap[m.parent_id].items.push(m)
      } else {
        orphans.push(m)
      }
    }
  }

  // 按 sort 排序分组
  for (const g of Object.values(groupMap)) {
    if (g.items.length > 0) {
      groups.push(g)
    }
  }

  // 没有分组的孤儿子项
  if (orphans.length > 0) {
    groups.unshift({ key: '_home', title: '', icon: '', items: orphans })
  }

  return groups
})

function isActive(path: string) {
  if (path === '/') return route.path === '/'
  return route.path.startsWith(path)
}

function isGroupActive(items: MenuItem[]) {
  return items.some(i => isActive(i.path!))
}

function closeIfMobile() {
  if (typeof window !== 'undefined' && window.matchMedia('(max-width: 767px)').matches) {
    sidebarOpen.value = false
  }
}

onMounted(async () => {
  try {
    const { data } = await api.get('/api/health')
    appVersion.value = data?.version || ''
  } catch { /* ignore */ }
  if (!auth.isAuthed) return
  try {
    const { data } = await api.get('/api/v1/auth/me')
    me.value = data
    auth.setToken(auth.token, data)
    // 自动展开当前所在分组
    for (const group of sidebarMenus.value) {
      if (isGroupActive(group.items)) {
        expandedGroup.value = group.key
        break
      }
    }
  } catch { /* ignore */ }
})

async function logout() {
  try { await api.post('/api/v1/auth/logout') } catch { /* ignore */ }
  auth.logout()
  router.push('/login')
}
</script>

<template>
  <div class="min-h-screen bg-ink-50 flex">
    <!-- Mobile overlay -->
    <div v-if="sidebarOpen" @click="sidebarOpen = false" class="fixed inset-0 bg-black/40 z-30 md:hidden"></div>
    <!-- Sidebar -->
    <aside
      class="bg-white border-r border-ink-200 flex flex-col shrink-0 z-40 md:z-30 fixed inset-y-0 left-0 w-full sm:w-64 max-w-[82%] transform transition-transform duration-200 md:static md:translate-x-0"
      :class="sidebarOpen ? 'translate-x-0 md:w-56' : '-translate-x-full md:w-0 md:overflow-hidden'"
    >
      <!-- Logo -->
      <div class="h-14 flex items-center gap-2 px-4 border-b border-ink-200 shrink-0">
        <img src="/logo.svg" :alt="t('app.name')" class="w-7 h-7 rounded-lg" width="28" height="28">
        <span class="font-semibold text-sm">{{ t('app.name') }}</span>
      </div>

      <!-- Menu -->
      <nav class="flex-1 overflow-y-auto py-2 px-2">
        <template v-for="group in sidebarMenus" :key="group.key">
          <!-- 无分组的顶级菜单 -->
          <template v-if="group.key === '_home'">
            <router-link
              v-for="item in group.items"
              :key="item.path!"
              :to="item.path!"
              @click="closeIfMobile"
              class="flex items-center gap-2 px-3 py-2 rounded-lg text-sm transition-colors mb-0.5"
              :class="isActive(item.path!) ? 'bg-ink-100 text-ink-900 font-medium' : 'text-ink-600 hover:bg-ink-50'"
            >
              <span v-if="resolveIcon(item.icon)" class="text-base">{{ resolveIcon(item.icon) }}</span>
              {{ resolveTitle(item) }}
            </router-link>
          </template>

          <!-- 有分组的菜单 -->
          <template v-else>
            <button
              class="w-full flex items-center justify-between px-3 py-2 rounded-lg text-sm font-medium transition-colors mb-0.5"
              :class="isGroupActive(group.items) ? 'text-ink-900 bg-ink-50' : 'text-ink-700 hover:bg-ink-50'"
              @click="expandedGroup = expandedGroup === group.key ? null : group.key"
            >
              <span class="flex items-center gap-2">
                <span v-if="resolveIcon(group.icon)" class="text-base">{{ resolveIcon(group.icon) }}</span>
                {{ group.title }}
              </span>
              <svg class="w-4 h-4 transition-transform" :class="{ 'rotate-90': expandedGroup === group.key }" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7" />
              </svg>
            </button>
            <div v-show="expandedGroup === group.key" class="ml-2">
              <router-link
                v-for="item in group.items"
                :key="item.path!"
                :to="item.path!"
                @click="closeIfMobile"
                class="flex items-center gap-2 px-3 py-1.5 rounded-lg text-sm transition-colors mb-0.5"
                :class="isActive(item.path!) ? 'bg-ink-100 text-ink-900 font-medium' : 'text-ink-500 hover:text-ink-700 hover:bg-ink-50'"
              >
                <span v-if="resolveIcon(item.icon)" class="text-base">{{ resolveIcon(item.icon) }}</span>
                {{ resolveTitle(item) }}
              </router-link>
            </div>
          </template>
        </template>
      </nav>

      <!-- 版本信息 -->
      <div v-if="appVersion" class="px-4 py-2.5 border-t border-ink-200 shrink-0 text-xs text-ink-400 flex items-center justify-between">
        <span>Cenkor Admin</span>
        <span class="font-mono">v{{ appVersion }}</span>
      </div>
    </aside>

    <!-- Main -->
    <div class="flex-1 min-w-0 flex flex-col">
      <!-- Top bar -->
      <header class="bg-white border-b border-ink-200 sticky top-0 z-20">
        <div class="h-14 flex items-center px-4 gap-3">
          <button @click="sidebarOpen = !sidebarOpen" class="p-1.5 rounded-md hover:bg-ink-100 text-ink-500">
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 6h16M4 12h16M4 18h16" />
            </svg>
          </button>
          <div class="flex-1" />
          <div class="hidden sm:block w-56 mr-2">
            <input
              class="input text-sm py-1.5"
              :placeholder="t('appLayout.搜索内容_1geb5a')"
              @keyup.enter="(e: any) => { const v = (e.target.value || '').trim(); if (v) router.push({ name: 'cms-search', query: { q: v } }); }"
            />
          </div>
          <div class="flex items-center gap-2 sm:gap-3 flex-wrap justify-end">
            <!-- 使用手册：顶栏常驻，按当前模块直达对应那本（侧栏是可滚动长列表，放底部会被挤出去） -->
            <a
              :href="manualUrl"
              target="_blank"
              rel="noopener noreferrer"
              :title="t('appLayout.打开使用手册', { name: manualLabel })"
              class="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-sm text-ink-500 hover:text-ink-900 hover:bg-ink-50 border border-ink-200 shrink-0"
            >
              <svg class="w-4 h-4 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 6.25v13m0-13C10.83 5.48 9.25 5 7.5 5S4.17 5.48 3 6.25v13C4.17 18.48 5.75 18 7.5 18s3.33.48 4.5 1.25m0-13C13.17 5.48 14.75 5 16.5 5c1.75 0 3.33.48 4.5 1.25v13c-1.17-.77-2.75-1.25-4.5-1.25-1.75 0-3.33.48-4.5 1.25" />
              </svg>
              <span class="hidden md:inline">{{ t('nav.manual', '使用手册') }}</span>
            </a>
            <SiteSwitcher />
            <NotificationBell v-if="me" />
            <LocaleSwitcher />
            <span v-if="me" class="text-sm text-ink-500 hidden sm:inline">{{ me.nickname || me.username }}</span>
            <button @click="logout" class="text-sm text-ink-500 hover:text-ink-900">{{ t('nav.logout', '登出') }}</button>
          </div>
        </div>
      </header>

      <!-- Content -->
      <main class="flex-1 p-4 sm:p-6">
        <div class="max-w-7xl mx-auto">
          <RouterView />
        </div>
      </main>
    </div>

    <WsStatus />
  </div>
</template>
