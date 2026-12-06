<script setup lang="ts">
import { useI18n } from 'vue-i18n'
const { t } = useI18n()
import { ref, onMounted, onBeforeUnmount, computed } from 'vue'
import { api } from '@/lib/api'
import { productLabel, devMethodLabel, PRODUCT_KEYS } from '@/lib/products'
import { appIconText } from '@/lib/appIcons'
import { getSiteId, onSiteChange } from '@/lib/site'

interface AppItem {
  key: string
  name: string
  version: string
  code_version: string | null
  db_version: string | null
  status: 'installed' | 'not_installed' | 'needs_upgrade' | 'missing'
  description: string
  icon: string
  category?: string
  permissions_required: string[]
  content_types: { key: string; name: string; icon?: string }[]
  field_groups: any[]
  field_definitions: any[]
  categories_seed: any[]
  public_routes_prefix: string
  permissions_grants: Record<string, string[]>
  /** 启用状态：后端未返回时为 undefined（旧版本），此时不渲染启停入口 */
  enabled?: boolean
  /** 内置能力（底座功能）：归入「内置功能」分组，不提供卸载 / 停用入口 */
  builtin?: boolean
  uninstallable?: boolean
  registered_counts: {
    content_types?: number
    field_definitions?: number
    categories?: number
    tags?: number
    entries?: number
  }
}

/** 付费应用授权状态（GET /store/cloud/licenses/status） */
interface LicenseStatus {
  status: string
  valid: boolean
  reason: string
  expires_at: string | null
  license_key: string | null
  seats: number
}

interface PendingApp {
  id: number
  app_key: string
  name: string
  version: string
  description: string
  author: string
  status: string
  created_at: string
  product?: string
  dev_method?: 'platform' | 'extension' | 'standalone'
  schema_version?: string | null
  min_core_version?: string | null
  published_at?: string | null
  changelog?: string | null
}

interface StoreApp {
  id: number
  key: string
  app_key: string
  name: string
  version: string
  description: string
  icon: string
  category: string
  author: string
  download_count: number
  updated_at?: string | null
  dev_method?: string
  installed?: boolean
  installed_version?: string | null
  has_update?: boolean
}

const apps = ref<AppItem[]>([])
const pendingApps = ref<PendingApp[]>([])
/** 待审核多选（批量审核用）：存 submission id；仅 status==='pending' 可入集 */
const selectedIds = ref<Set<number>>(new Set())
const batchActing = ref(false)

/** 是否平台内置（安装按钮条件）：优先 dev_method，缺省回退旧 product 规则 */
function isPlatform(app: PendingApp): boolean {
  if (app.dev_method) return app.dev_method === 'platform'
  return !app.product || app.product === 'cenkor-admin'
}
function isStandalone(app: PendingApp): boolean {
  return app.dev_method === 'standalone'
}
const loading = ref(true)
const error = ref('')
const acting = ref<string | null>(null)
const expanded = ref<string | null>(null)
const showGrantsModal = ref(false)
const editingGrants = ref<{ key: string; grants: Record<string, string[]> }>({ key: '', grants: {} })
const newRoleKey = ref('')
const newPermCode = ref('')
const activeTab = ref<'installed' | 'store' | 'pending' | 'cloud'>('installed')
const subTab = ref<'pending' | 'approved' | 'published' | 'installed' | 'yanked'>('pending')
/** 审核包：manifest 契约 / 权限清单 / 迁移静态扫描 / 包 SHA（按需拉取） */
const bundle = ref<any | null>(null)
const showBundle = ref(false)
const bundleLoading = ref(false)
const categoryFilter = ref('')
const storeCatalog = ref<StoreApp[]>([])
const storeLoaded = ref(false)

const statusLabel: Record<string, string> = {
  installed: t('apps.status_installed'),
  not_installed: t('apps.status_not_installed'),
  needs_upgrade: t('apps.status_needs_upgrade'),
  missing: t('apps.status_missing'),
}

const licenseMap = ref<Record<string, LicenseStatus>>({})

async function loadLicenseStatus() {
  try {
    const { data } = await api.get('/api/v1/store/cloud/licenses/status')
    licenseMap.value = data.items || {}
  } catch {
    // 授权状态只是辅助信息，接口不可用时静默降级，不影响应用管理主流程
    licenseMap.value = {}
  }
}

function licenseDaysLeft(ls: LicenseStatus): number | null {
  if (!ls.expires_at) return null
  const t = new Date(ls.expires_at).getTime()
  if (Number.isNaN(t)) return null
  return Math.ceil((t - Date.now()) / 86_400_000)
}

function licenseText(key: string): string {
  const ls = licenseMap.value[key]
  if (!ls) return ''
  if (!ls.valid) return ls.status === 'expired' ? '授权已过期' : '未授权'
  if (ls.status === 'grace') return '离线宽限期'
  const d = licenseDaysLeft(ls)
  if (d !== null && d <= 30) return `${d} 天后到期`
  return '已授权'
}

function licenseClass(key: string): string {
  const ls = licenseMap.value[key]
  if (!ls) return ''
  if (!ls.valid) return 'bg-red-50 text-red-600'
  const d = licenseDaysLeft(ls)
  if (d !== null && d <= 30) return 'bg-amber-50 text-amber-700'
  return 'bg-emerald-50 text-emerald-700'
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const { data } = await api.get('/api/v1/system/apps')
    apps.value = data.items
  } catch (e: any) {
    error.value = e?.response?.data?.detail || t('apps.loadFailed')
  } finally {
    loading.value = false
  }
  void loadLicenseStatus()
}

async function install(key: string) {
  acting.value = key
  try {
    const r = await api.post(`/api/v1/system/apps/${key}/install`)
    if (!r.data.ok) throw new Error(r.data.detail || t('apps.installFailed'))
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || e?.message || t('apps.installFailed'))
  } finally {
    acting.value = null
  }
}

async function uninstall(key: string) {
  if (!confirm(t('apps.confirmUninstall', { key }))) return
  acting.value = key
  try {
    await api.post(`/api/v1/system/apps/${key}/uninstall`)
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('apps.uninstallFailed'))
  } finally {
    acting.value = null
  }
}

/** 启用 / 停用应用。停用是软停：菜单隐藏 + API 门禁，业务数据与角色授权保留。 */
async function toggleEnable(app: AppItem) {
  const turnOn = app.enabled === false
  if (!turnOn && !confirm(t('apps.confirmDisable', { key: app.key }))) return
  acting.value = app.key
  try {
    await api.post(`/api/v1/system/apps/${app.key}/${turnOn ? 'enable' : 'disable'}`)
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t(turnOn ? 'apps.enableFailed' : 'apps.disableFailed'))
  } finally {
    acting.value = null
  }
}

function openGrants(app: AppItem) {
  editingGrants.value = {
    key: app.key,
    grants: JSON.parse(JSON.stringify(app.permissions_grants || {})),
  }
  showGrantsModal.value = true
}

function addRole() {
  if (!newRoleKey.value || editingGrants.value.grants[newRoleKey.value]) return
  editingGrants.value.grants[newRoleKey.value] = []
  newRoleKey.value = ''
}

function removeRole(role: string) {
  delete editingGrants.value.grants[role]
}

function addPerm(role: string) {
  if (!newPermCode.value) return
  if (!editingGrants.value.grants[role].includes(newPermCode.value)) {
    editingGrants.value.grants[role].push(newPermCode.value)
  }
  newPermCode.value = ''
}

function removePerm(role: string, perm: string) {
  editingGrants.value.grants[role] = editingGrants.value.grants[role].filter(p => p !== perm)
}

async function saveGrants() {
  try {
    await api.put(`/api/v1/system/apps/${editingGrants.value.key}/permissions-grants`, editingGrants.value.grants)
    showGrantsModal.value = false
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('apps.saveFailed'))
  }
}

/** 逐页拉全某个状态的全部提交（后端 page_size 上限 100）。
 *  只取第一页时列表永远停在 20 条：上架一条后下一页补位，计数看起来不变。 */
async function fetchAllSubmissions(status: string, extra: Record<string, any> = {}) {
  const items: PendingApp[] = []
  const pageSize = 100
  let page = 1
  for (;;) {
    const { data } = await api.get('/api/v1/store/submissions', {
      params: { status, page, page_size: pageSize, ...extra },
    })
    const batch = data.items || []
    items.push(...batch)
    if (batch.length < pageSize || items.length >= (data.total || 0)) break
    page += 1
  }
  return items
}

async function loadPending() {
  selectedIds.value = new Set()
  try {
    // pending/approved 不能用 only_active：那是给「商店目录」设计的，要求 app_key 在 platform_apps 已 installed 才放行；
    // 新提交的应用从未安装过，会被过滤掉导致审核列表为空。
    // installed 保留 only_active=true：去重 + 隐藏已卸载。
    // 上架与审核是两条状态：approved=审核通过未上架，published=已上架可分发，
    // yanked=撤回上架（只拦新下载，已装实例不受影响）。
    const [pending, approved, published, installed, yanked] = await Promise.all([
      fetchAllSubmissions('pending'),
      fetchAllSubmissions('approved'),
      fetchAllSubmissions('published'),
      fetchAllSubmissions('installed', { only_active: true }),
      fetchAllSubmissions('yanked'),
    ])
    pendingApps.value = [
      ...pending,
      ...approved,
      ...published,
      ...installed,
      ...yanked,
    ]
  } catch (e: any) {
    console.error('load pending submissions fail', e)
  }
}

async function reviewSubmission(id: number, action: 'approve' | 'reject') {
  acting.value = `review-${id}`
  try {
    await api.post(`/api/v1/store/submissions/${id}/review`, { action })
    await loadPending()
  } catch (e: any) {
    alert(e?.response?.data?.detail || '操作失败')
  } finally {
    acting.value = null
  }
}

async function publishSubmission(id: number, republish = false) {
  acting.value = `publish-${id}`
  try {
    const { data } = await api.post(`/api/v1/store/submissions/${id}/publish`, { republish })
    alert(`已上架 ${data.app_key || ''}${data.version ? ' @ ' + data.version : ''}`)
    await loadPending()
  } catch (e: any) {
    alert(e?.response?.data?.detail || '上架失败')
  } finally {
    acting.value = null
  }
}

async function yankSubmission(id: number) {
  const reason = prompt('撤回上架原因（可选；只阻止新下载，已安装实例不受影响）') || ''
  acting.value = `yank-${id}`
  try {
    await api.post(`/api/v1/store/submissions/${id}/yank`, { reason })
    await loadPending()
  } catch (e: any) {
    alert(e?.response?.data?.detail || '撤回失败')
  } finally {
    acting.value = null
  }
}

async function openBundle(id: number) {
  bundleLoading.value = true
  showBundle.value = true
  bundle.value = null
  try {
    const { data } = await api.get(`/api/v1/store/submissions/${id}/review-bundle`)
    bundle.value = data
  } catch (e: any) {
    bundle.value = { error: e?.response?.data?.detail || '加载审核材料失败' }
  } finally {
    bundleLoading.value = false
  }
}

/** 当前可被批量操作的待审核项（仅 status==='pending'） */
const selectablePending = computed(() =>
  pendingApps.value.filter(s => s.status === 'pending'),
)
/** 已选中且仍为 pending 的 id（自动剔除已审核 / 不存在的陈旧选中项） */
const selectedPendingIds = computed(() =>
  selectablePending.value.filter(s => selectedIds.value.has(s.id)).map(s => s.id),
)
const allSelected = computed(() =>
  selectablePending.value.length > 0 &&
  selectablePending.value.every(s => selectedIds.value.has(s.id)),
)
function toggleSelect(id: number) {
  const s = new Set(selectedIds.value)
  if (s.has(id)) s.delete(id)
  else s.add(id)
  selectedIds.value = s
}
function toggleSelectAll() {
  selectedIds.value = allSelected.value
    ? new Set()
    : new Set(selectablePending.value.map(s => s.id))
}
async function batchReview(action: 'approve' | 'reject') {
  const ids = Array.from(selectedPendingIds.value)
  if (!ids.length) return
  const verb = action === 'approve' ? '通过' : '驳回'
  if (!confirm(`确认批量${verb}选中的 ${ids.length} 个应用？`)) return
  batchActing.value = true
  try {
    const { data } = await api.post('/api/v1/store/submissions/batch-review', { ids, action })
    const skipped = data.skipped || []
    if (skipped.length) {
      alert(`已${verb} ${data.updated} 个，跳过 ${skipped.length} 个：\n` +
        skipped.map((s: any) => `#${s.id} ${s.reason}`).join('\n'))
    }
    selectedIds.value = new Set()
    await loadPending()
  } catch (e: any) {
    alert(e?.response?.data?.detail || '批量操作失败')
  } finally {
    batchActing.value = false
  }
}

/** 已通过（待上架）列表：支持多选批量上架 */
const selectableApproved = computed(() =>
  pendingApps.value.filter(s => s.status === 'approved'),
)
const selectedApprovedIds = computed(() =>
  selectableApproved.value.filter(s => selectedIds.value.has(s.id)).map(s => s.id),
)
const allApprovedSelected = computed(() =>
  selectableApproved.value.length > 0 &&
  selectableApproved.value.every(s => selectedIds.value.has(s.id)),
)
function toggleSelectAllApproved() {
  selectedIds.value = allApprovedSelected.value
    ? new Set()
    : new Set(selectableApproved.value.map(s => s.id))
}
async function batchPublish() {
  const ids = Array.from(selectedApprovedIds.value)
  if (!ids.length) return
  if (!confirm(`确认批量上架选中的 ${ids.length} 个应用？`)) return
  batchActing.value = true
  try {
    const { data } = await api.post('/api/v1/store/submissions/batch-publish', { ids })
    const skipped = data.skipped || []
    alert(`已上架 ${data.updated} 个${skipped.length ? `，跳过 ${skipped.length} 个：\n` +
      skipped.map((s: any) => `#${s.id} ${s.reason}`).join('\n') : ''}`)
    selectedIds.value = new Set()
    await loadPending()
  } catch (e: any) {
    alert(e?.response?.data?.detail || '批量上架失败')
  } finally {
    batchActing.value = false
  }
}

async function installSubmission(id: number) {
  acting.value = `install-${id}`
  try {
    const { data } = await api.post(`/api/v1/store/submissions/${id}/install`)
    if (data?.mode === 'theme') {
      alert(`主题「${data.app_key}」已安装到站点 #${data.site_id ?? 1}，请到 CMS → 站点配置中切换生效主题`)
    }
    await loadPending()
  } catch (e: any) {
    alert(e?.response?.data?.detail || '安装失败')
  } finally {
    acting.value = null
  }
}

/** 商店安装入口：本地已有代码（内置 / 已发布应用）直接走系统安装，
 *  避免走「提交包」链路解压 ZIP 覆盖本地源码、或被审核状态卡住。 */
async function storeInstall(app: StoreApp) {
  if (localAppKeys.value.has(app.key)) {
    await install(app.key)
    await loadStore()
    return
  }
  await installSubmission(app.id)
  await loadStore()
}

/** 商店卸载：主题删 cms_templates，应用走系统卸载 */
async function storeUninstall(app: StoreApp) {
  if (!confirm(t('apps.confirmUninstall', { key: app.key }))) return
  acting.value = app.key
  try {
    if (app.dev_method === 'theme') {
      await api.post('/api/v1/cms/theme-market/uninstall', {
        app_key: app.key,
        site_id: getSiteId() ?? undefined,
      })
    } else {
      await api.post(`/api/v1/system/apps/${app.key}/uninstall`)
    }
    await Promise.all([load(), loadStore()])
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('apps.uninstallFailed'))
  } finally {
    acting.value = null
  }
}

async function loadStore() {
  try {
    // 商店只展示当前产品（cenkor-admin）的应用，其他产品走各自实例
    const { data } = await api.get('/api/v1/store/apps', {
      params: { product: 'cenkor-admin' },
    })
    storeCatalog.value = data.items || []
  } catch (e: any) {
    console.error('load store catalog fail', e)
  } finally {
    storeLoaded.value = true
  }
}

// ============================================================
// 官方应用市场（客户实例专属：连官方云账号 → 浏览 → 装已购）
// ============================================================

interface CloudPrice {
  model: string
  enabled: boolean
  unit_price: string
  list_price: string
  price_cents?: number | null
  list_price_cents?: number | null
  is_discounted: boolean
  discount_label: string | null
  promo_state: string
  promo_label: string | null
}

interface CloudApp {
  app_key: string
  name: string
  version: string
  description: string
  icon: string
  category: string
  author: string
  /** 归属产品（分发隔离）：cenkor-admin / cenkormes / lightmes / cenkor-process */
  product: string
  product_label?: string
  price: CloudPrice | null
  /** 免费应用（官方价格未启用）——免费且本地有代码时无需授权码 */
  is_free: boolean
  /** 本实例是否已自带该应用代码：有代码走系统安装，不下载授权包 */
  has_local_code: boolean
  install_mode: 'system' | 'package'
  installed: boolean
  installed_version: string | null
  needs_upgrade: boolean
  has_update?: boolean
  /** 手填的授权码（仅前端内存态，不落库） */
  license_input?: string
}

interface CloudPurchase {
  license_key: string
  app_key: string
  app_name: string
  model: string
  seats: number
  status: string
  expires_at: string | null
  permanent: boolean
}

const cloudRole = ref<'hub' | 'spoke'>('hub')
/** 官方市场是否可用：走开源层 /store/official，不再依赖闭源 commerce 的角色判定 */
const marketReady = ref(false)
const BIND_TOKEN_KEY = 'cenkor.market.instance_token'
const BIND_ACCOUNT_KEY = 'cenkor.market.account'
const instanceToken = ref<string>(localStorage.getItem(BIND_TOKEN_KEY) || '')
const boundAccount = ref<string>(localStorage.getItem(BIND_ACCOUNT_KEY) || '')
const cloudStatus = ref<any>({})
const cloudApps = ref<CloudApp[]>([])
const cloudPurchases = ref<CloudPurchase[]>([])
/** 官方应用市场筛选：程序（产品）→ 应用类型（分类） */
const cloudProduct = ref('cenkor-admin')
const cloudCategory = ref('')
const cloudProducts = ref<{ value: string; label: string; count: number }[]>([])
const cloudCategories = ref<{ value: string; label: string; count: number }[]>([])
const cloudLoaded = ref(false)
const cloudError = ref('')
const bindCode = ref<any>(null)
const bindPolling = ref(false)
const installing = ref<string | null>(null)
let bindTimer: number | null = null

/** 离线安装：上传本地 ZIP 应用包（如从官方门户「我的应用」下载的授权包） */
const zipInput = ref<HTMLInputElement | null>(null)
const uploading = ref(false)

async function onZipPicked(e: Event) {
  const input = e.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = '' // 清空以便重复选择同一个文件
  if (!f) return
  if (!f.name.toLowerCase().endsWith('.zip')) {
    alert('只支持 .zip 应用包')
    return
  }
  uploading.value = true
  try {
    const fd = new FormData()
    fd.append('file', f)
    const { data } = await api.post('/api/v1/system/apps/install-zip', fd, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 300_000,
    })
    alert(`已安装 ${data.key}${data.version ? ' @ ' + data.version : ''}`)
    await load()
  } catch (err: any) {
    alert(err?.response?.data?.detail || '安装失败')
  } finally {
    uploading.value = false
  }
}

// 授权中心（官方实例）自己就是货源，不需要这个 tab
const isSpoke = computed(() => cloudRole.value === 'spoke')

const purchasedMap = computed(() => {
  const m = new Map<string, CloudPurchase>()
  for (const p of cloudPurchases.value) if (!m.has(p.app_key)) m.set(p.app_key, p)
  return m
})

function purchaseOf(key: string): CloudPurchase | undefined {
  return purchasedMap.value.get(key)
}

async function loadCloudStatus() {
  // 官方市场走开源层 /store/official（全新部署即可用，不依赖闭源 commerce）
  try {
    const { data } = await api.get('/api/v1/store/official/status')
    marketReady.value = true
    cloudStatus.value = {
      ...data,
      gateway_url: data.portal_url || data.hub,
      bound: Boolean(instanceToken.value),
      account: boundAccount.value,
    }
    await loadCloud()
  } catch {
    // 极老部署没有这个接口：隐藏该 tab
    marketReady.value = false
  }
}

async function loadCloud() {
  cloudLoaded.value = false
  cloudError.value = ''
  let categoryReset = false
  try {
    const { data } = await api.get('/api/v1/store/official/catalog', {
      params: {
        page_size: 100,
        product: cloudProduct.value || undefined,
        category: cloudCategory.value || undefined,
      },
    })
    cloudApps.value = (data.items || []).map((a: any) => ({
      ...a,
      app_key: a.key,
      description: a.summary || a.description || '',
      needs_upgrade: Boolean(a.has_update),
      license_input: a.license_input || '',
    }))
    cloudProducts.value = data.products || []
    cloudCategories.value = data.categories || []
    // 切换程序后原分类可能不存在：自动回退到「全部」
    if (cloudCategory.value && !cloudCategories.value.some((c) => c.value === cloudCategory.value)) {
      cloudCategory.value = ''
      categoryReset = true
    }
    if (!categoryReset && instanceToken.value) {
      try {
        const pur = await api.post('/api/v1/store/official/purchases', {
          instance_token: instanceToken.value,
        })
        cloudPurchases.value = pur.data.items || []
      } catch {
        cloudPurchases.value = []
      }
    } else if (!categoryReset) {
      cloudPurchases.value = []
    }
  } catch (e: any) {
    cloudError.value = e?.response?.data?.detail || '官方应用市场不可达'
    cloudApps.value = []
  } finally {
    cloudLoaded.value = true
  }
  if (categoryReset) await loadCloud()
}

/** 切换程序：重置应用类型并重新加载 */
function setCloudProduct(p: string) {
  if (cloudProduct.value === p) return
  cloudProduct.value = p
  cloudCategory.value = ''
  void loadCloud()
}

/** 切换应用类型：重新加载 */
function setCloudCategory(c: string) {
  if (cloudCategory.value === c) return
  cloudCategory.value = c
  void loadCloud()
}

/** 程序的固定选项（全部产品 + 各产品），计数来自后端 products */
const cloudProductOptions = computed(() => {
  const counts = new Map(cloudProducts.value.map((p) => [p.value, p.count]))
  const total = cloudProducts.value.reduce((sum, p) => sum + (p.count || 0), 0)
  return [
    { value: '', label: t('apps.productAll'), count: total },
    ...PRODUCT_KEYS.map((k) => ({
      value: k as string,
      label: productLabel(k),
      count: counts.get(k) || 0,
    })),
  ]
})

async function startBind() {
  try {
    const { data } = await api.post('/api/v1/store/official/bind/start', {})
    bindCode.value = data
    startBindPolling(data.device_code)
  } catch (e: any) {
    alert(e?.response?.data?.detail || '申请绑定码失败')
  }
}

function startBindPolling(deviceCode: string) {
  stopBindPolling()
  bindPolling.value = true
  bindTimer = window.setInterval(async () => {
    try {
      const { data } = await api.post('/api/v1/store/official/bind/poll', {
        device_code: deviceCode,
      })
      if (data.status === 'approved') {
        stopBindPolling()
        bindCode.value = null
        if (data.instance_token) {
          instanceToken.value = data.instance_token
          boundAccount.value = data.account || ''
          localStorage.setItem(BIND_TOKEN_KEY, data.instance_token)
          localStorage.setItem(BIND_ACCOUNT_KEY, boundAccount.value)
          alert(`已连接官方账号：${boundAccount.value || '——'}`)
        }
        await loadCloudStatus()
      } else if (data.status === 'denied' || data.status === 'expired') {
        stopBindPolling()
        bindCode.value = null
        alert(data.status === 'denied' ? '门户拒绝了本次绑定' : '绑定码已过期，请重新发起绑定')
      }
    } catch (e: any) {
      stopBindPolling()
      alert(e?.response?.data?.detail || '轮询绑定结果失败')
    }
  }, 3000)
}

function stopBindPolling() {
  bindPolling.value = false
  if (bindTimer !== null) {
    window.clearInterval(bindTimer)
    bindTimer = null
  }
}

function unbind() {
  if (!confirm('解绑后本实例将无法查看已购应用，确认解绑？')) return
  instanceToken.value = ''
  boundAccount.value = ''
  localStorage.removeItem(BIND_TOKEN_KEY)
  localStorage.removeItem(BIND_ACCOUNT_KEY)
  cloudPurchases.value = []
  cloudStatus.value = { ...cloudStatus.value, bound: false, account: '' }
}

/** 免费应用、或本实例已自带代码的应用，都不需要授权码 */
function needsLicense(app: CloudApp): boolean {
  return !app.is_free && !app.has_local_code && !purchaseOf(app.app_key)
}

async function installCloud(app: CloudApp) {
  let lic = purchaseOf(app.app_key)?.license_key || app.license_input || ''

  if (needsLicense(app) && !lic) {
    const input = window.prompt(
      `「${app.name}」是付费应用。\n请粘贴官方门户购买后获得的授权码：`,
      '',
    )
    if (!input || !input.trim()) return
    lic = input.trim().toUpperCase()
    app.license_input = lic
  }

  installing.value = app.app_key
  try {
    const { data } = await api.post('/api/v1/store/official/install', {
      app_key: app.app_key,
      license_key: lic,
    })
    const mode = data.mode === 'package' ? '（授权包）' : ''
    alert(`已安装 ${data.app_key || app.app_key}${data.version ? ' @ ' + data.version : ''}${mode}`)
    await Promise.all([load(), loadCloud()])
  } catch (e: any) {
    alert(e?.response?.data?.detail || '安装失败')
  } finally {
    installing.value = null
  }
}

function cloudPriceText(app: CloudApp): string {
  if (app.is_free) return '免费'
  const p = app.price
  if (!p || p.enabled === false) return '免费'
  const unit =
    p.unit_price || (p.price_cents != null ? (p.price_cents / 100).toFixed(2) : '0.00')
  return p.model === 'seat' ? `¥${unit} / 席` : `¥${unit}`
}

function cloudListPriceText(app: CloudApp): string {
  const p = app.price
  if (!p || !p.is_discounted) return ''
  const lp =
    p.list_price || (p.list_price_cents != null ? (p.list_price_cents / 100).toFixed(2) : '')
  return parseFloat(lp) > 0 ? `¥${lp}` : ''
}

let offSiteChange: (() => void) | null = null
onBeforeUnmount(() => {
  stopBindPolling()
  offSiteChange?.()
})


onMounted(() => {
  load()
  loadPending()
  loadStore()
  loadCloudStatus()
  // 顶栏切换站点后，主题的「已装 / 可升级」状态要按新站点重取
  offSiteChange = onSiteChange(() => {
    void loadStore()
  })
})

// 应用管理列表：含「未安装」（代码已存在但被卸载、或从未安装）——未安装项提供安装入口
const installedApps = computed(() =>
  apps.value
    .filter(
      (a) => a.status === 'installed' || a.status === 'needs_upgrade' || a.status === 'not_installed',
    )
    // 内置能力排前面：它们是底座，不属于「我装了什么」
    .sort((a, b) => Number(!!b.builtin) - Number(!!a.builtin)),
)
// 分组只为让「哪些是底座、哪些是业务应用」一眼可辨，
// 两者的代码位置没有区别 —— 都靠 manifest 自动注册。
const builtinApps = computed(() => installedApps.value.filter((a) => a.builtin))
const businessApps = computed(() => installedApps.value.filter((a) => !a.builtin))
// 本地已有代码的应用 key：安装时无需 ZIP 包，直接走 /system/apps/{key}/install
const localAppKeys = computed(() => new Set(apps.value.map((a) => a.key)))
const filteredSubmissions = computed(() => pendingApps.value.filter(s => s.status === subTab.value))

// 已安装应用的 key -> 当前版本（用于比对商店版本，得出「可升级」）
const installedMap = computed(() => {
  const m = new Map<string, string>()
  for (const a of apps.value) {
    if (a.status === 'installed' || a.status === 'needs_upgrade') m.set(a.key, a.version)
  }
  return m
})

// 商店目录 = 后端已审核通过/已安装的最新版本（与 dev.cenkor.cn/store 同源）
const storeApps = computed(() => {
  let list = storeCatalog.value
  if (categoryFilter.value) list = list.filter(a => a.category === categoryFilter.value)
  return list
})

type StoreState = 'installed' | 'upgradable' | 'installable'
function storeState(app: StoreApp): StoreState {
  // 主题的已装状态来自 cms_templates（后端 installed_version），
  // 应用的已装状态仍在 platform_apps（installedMap）。
  const cur = app.installed_version || installedMap.value.get(app.key)
  if (!cur) return 'installable'
  return cur === app.version ? 'installed' : 'upgradable'
}

// 用 key 映射 + 调用时求值，保证切换语言时标签跟着变
const CATEGORY_KEYS: Record<string, string> = {
  business: 'apps.filterBusiness',
  productivity: 'apps.filterProductivity',
  system: 'apps.filterSystem',
  content: 'apps.filterContent',
}
function categoryLabel(c: string): string {
  const k = CATEGORY_KEYS[c]
  return k ? t(k) : c
}
</script>

<template>
  <div>
    <h1 class="text-2xl font-semibold tracking-tight mb-2">{{ t('apps.title') }}</h1>
    <p class="text-ink-500 mb-6">{{ t('apps.subtitle') }}</p>

    <div class="flex gap-1 mb-6 border-b border-ink-200">
      <button
        class="px-4 py-2 text-sm font-medium border-b-2 transition-colors"
        :class="activeTab === 'installed' ? 'border-ink-900 text-ink-900' : 'border-transparent text-ink-500 hover:text-ink-700'"
        @click="activeTab = 'installed'"
      >{{ t('apps.tabInstalled') }} ({{ installedApps.length }})</button>
      <button
        class="px-4 py-2 text-sm font-medium border-b-2 transition-colors"
        :class="activeTab === 'store' ? 'border-ink-900 text-ink-900' : 'border-transparent text-ink-500 hover:text-ink-700'"
        @click="activeTab = 'store'"
      >{{ t('apps.tabStore') }} ({{ storeApps.length }})</button>
      <button
        class="px-4 py-2 text-sm font-medium border-b-2 transition-colors"
        :class="activeTab === 'pending' ? 'border-ink-900 text-ink-900' : 'border-transparent text-ink-500 hover:text-ink-700'"
        @click="activeTab = 'pending'; subTab = 'pending'"
      >{{ t('apps.tabSubmissions') }} ({{ pendingApps.length }})</button>
      <button
        v-if="marketReady"
        class="px-4 py-2 text-sm font-medium border-b-2 transition-colors"
        :class="activeTab === 'cloud' ? 'border-ink-900 text-ink-900' : 'border-transparent text-ink-500 hover:text-ink-700'"
        @click="activeTab = 'cloud'; loadCloud()"
      >{{ $t('apps.官方应用_1kg8c1') }}{{ cloudApps.length }})</button>
    </div>

    <div v-if="activeTab === 'installed'" class="mb-4 flex flex-wrap items-center gap-2">
      <input ref="zipInput" type="file" accept=".zip" class="hidden" @change="onZipPicked" />
      <button
        class="btn-ghost text-xs"
        :disabled="uploading"
        @click="zipInput?.click()"
      >{{ uploading ? $t('apps.安装中_c41791') : $t('apps.上传安装_1lvfap') }}</button>
      <span class="text-xs text-ink-400">{{ t("apps.离线安装_10kaur") }}</span>
    </div>

    <div v-if="activeTab === 'store'" class="mb-4 flex gap-2">
      <button class="btn-ghost text-xs" :class="!categoryFilter && 'bg-ink-100'" @click="categoryFilter = ''">{{ t('apps.filterAll') }}</button>
      <button class="btn-ghost text-xs" :class="categoryFilter === 'business' && 'bg-ink-100'" @click="categoryFilter = 'business'">{{ t('apps.filterBusiness') }}</button>
      <button class="btn-ghost text-xs" :class="categoryFilter === 'content' && 'bg-ink-100'" @click="categoryFilter = 'content'">{{ t('apps.filterContent') }}</button>
      <button class="btn-ghost text-xs" :class="categoryFilter === 'productivity' && 'bg-ink-100'" @click="categoryFilter = 'productivity'">{{ t('apps.filterProductivity') }}</button>
      <button class="btn-ghost text-xs" :class="categoryFilter === 'system' && 'bg-ink-100'" @click="categoryFilter = 'system'">{{ t('apps.filterSystem') }}</button>
    </div>

    <div v-if="loading" class="card text-ink-500">{{ t('apps.loading') }}</div>
    <div v-else-if="error" class="card text-red-600">{{ error }}</div>
    <div v-else class="space-y-3">

      <div v-if="activeTab === 'installed' && installedApps.length === 0" class="card text-ink-500 text-center py-12">
        {{ t('apps.emptyInstalled') }}
      </div>
      <template v-if="activeTab === 'installed'">
      <template v-for="(app, idx) in installedApps" :key="app.key">
      <h3
        v-if="activeTab === 'installed' && idx === 0 && app.builtin"
        class="text-[11px] font-semibold uppercase tracking-wider text-ink-400 pt-1"
      >{{ t('apps.groupBuiltin') }}</h3>
      <h3
        v-if="activeTab === 'installed' && !app.builtin && app.key === businessApps[0]?.key"
        class="text-[11px] font-semibold uppercase tracking-wider text-ink-400 pt-4"
      >{{ t('apps.groupBusiness') }}</h3>
      <div class="card">
        <div class="flex items-start gap-3">
          <span class="text-2xl">{{ appIconText(app.icon) }}</span>
          <div class="flex-1 min-w-0">
            <div class="flex items-center gap-2">
              <h3 class="font-semibold">{{ app.name }}</h3>
              <code class="text-xs text-ink-400">{{ app.key }} @ {{ app.version }}</code>
              <span
                class="text-xs px-2 py-0.5 rounded-full"
                :class="{
                  'bg-green-50 text-green-700': app.status === 'installed',
                  'bg-yellow-50 text-yellow-700': app.status === 'needs_upgrade',
                }"
              >{{ statusLabel[app.status] }}</span>
              <span
                v-if="app.builtin"
                class="text-xs px-2 py-0.5 rounded-full bg-ink-100 text-ink-600"
                :title="t('apps.builtinHint')"
              >{{ t('apps.builtin') }}</span>
              <span
                v-if="app.enabled === false"
                class="text-xs px-2 py-0.5 rounded-full bg-gray-100 text-gray-500"
              >{{ t('apps.disabled') }}</span>
              <span
                v-if="licenseMap[app.key]"
                class="text-xs px-2 py-0.5 rounded-full"
                :class="licenseClass(app.key)"
                :title="licenseMap[app.key].reason || ''"
              >{{ licenseText(app.key) }}</span>
            </div>
            <p class="text-sm text-ink-600 mt-1">{{ app.description }}</p>
            <div v-if="app.registered_counts" class="flex flex-wrap gap-2 mt-2 text-xs">
              <span v-if="app.registered_counts.content_types" class="px-1.5 py-0.5 bg-blue-50 text-blue-600 rounded">
                {{ app.registered_counts.content_types }} {{ t('apps.countContentTypes') }}
              </span>
              <span v-if="app.registered_counts.field_definitions" class="px-1.5 py-0.5 bg-purple-50 text-purple-600 rounded">
                {{ app.registered_counts.field_definitions }} {{ t('apps.countFields') }}
              </span>
              <span v-if="app.registered_counts.categories" class="px-1.5 py-0.5 bg-green-50 text-green-600 rounded">
                {{ app.registered_counts.categories }} {{ t('apps.countCategories') }}
              </span>
              <span v-if="app.registered_counts.entries" class="px-1.5 py-0.5 bg-amber-50 text-amber-600 rounded">
                {{ app.registered_counts.entries }} {{ t('apps.countEntries') }}
              </span>
            </div>
          </div>
        </div>
        <div class="mt-3 flex gap-2 flex-wrap border-t pt-3">
          <button
            v-if="app.status === 'needs_upgrade'"
            class="btn-primary text-sm"
            :disabled="acting === app.key"
            @click="install(app.key)"
          >{{ t('apps.upgrade') }}</button>
          <button
            v-else-if="app.status === 'not_installed'"
            class="btn-primary text-sm"
            :disabled="acting === app.key"
            @click="install(app.key)"
          >{{ t('apps.install') }}</button>
          <button
            v-if="!app.builtin && app.status === 'installed' && typeof app.enabled === 'boolean' && app.enabled"
            class="btn-ghost text-sm text-amber-600"
            :disabled="acting === app.key"
            @click="toggleEnable(app)"
          >{{ t('apps.disable') }}</button>
          <button
            v-else-if="!app.builtin && app.status === 'installed' && app.enabled === false"
            class="btn-primary text-sm"
            :disabled="acting === app.key"
            @click="toggleEnable(app)"
          >{{ t('apps.enable') }}</button>
          <button
            v-if="app.status === 'installed' && !app.builtin"
            class="btn-ghost text-sm text-red-600"
            :disabled="acting === app.key"
            @click="uninstall(app.key)"
          >{{ t('apps.uninstall') }}</button>
          <button
            class="btn-ghost text-sm"
            @click="expanded = expanded === app.key ? null : app.key"
          >{{ expanded === app.key ? t('apps.collapse') : t('apps.details') }}</button>
          <button
            v-if="app.status === 'installed'"
            class="btn-ghost text-sm"
            @click="openGrants(app)"
          >{{ t('apps.permissions') }}</button>
        </div>
        <div v-if="expanded === app.key" class="mt-3 pt-3 border-t space-y-3 text-sm">
          <div v-if="app.content_types?.length">
            <h4 class="font-medium text-ink-500 mb-1">{{ t('apps.contentTypes') }}</h4>
            <div class="flex flex-wrap gap-1">
              <span v-for="ct in app.content_types" :key="ct.key" class="text-xs px-1.5 py-0.5 bg-blue-50 text-blue-600 rounded">
                {{ ct.icon }} {{ ct.name }} ({{ ct.key }})
              </span>
            </div>
          </div>
          <div v-if="app.permissions_required?.length">
            <h4 class="font-medium text-ink-500 mb-1">{{ t('apps.requiredPermissions') }}</h4>
            <div class="flex flex-wrap gap-1">
              <code v-for="p in app.permissions_required" :key="p" class="text-xs px-1.5 py-0.5 bg-ink-50 rounded">{{ p }}</code>
            </div>
          </div>
          <div v-if="Object.keys(app.permissions_grants || {}).length">
            <h4 class="font-medium text-ink-500 mb-1">{{ t('apps.permissionGrants') }}</h4>
            <div v-for="(perms, role) in app.permissions_grants" :key="role" class="text-xs mb-1">
              <code class="bg-ink-50 px-1 rounded">{{ role }}</code>:
              <code v-for="p in perms" :key="p" class="ml-1 bg-purple-50 text-purple-600 px-1 rounded">{{ p }}</code>
            </div>
          </div>
        </div>
      </div>
      </template>
      </template>

      <div v-if="activeTab === 'store' && storeApps.length === 0" class="card text-ink-500 text-center py-12">
        {{ storeLoaded ? t('apps.emptyStoreCatalog') : t('apps.loading') }}
      </div>
      <div v-for="app in storeApps" v-if="activeTab === 'store'" :key="app.key" class="card">
        <div class="flex items-start gap-3">
          <span class="text-2xl">{{ appIconText(app.icon) }}</span>
          <div class="flex-1 min-w-0">
            <div class="flex items-center gap-2 flex-wrap">
              <h3 class="font-semibold">{{ app.name }}</h3>
              <code class="text-xs text-ink-400">{{ app.key }} @ {{ app.version }}</code>
              <span
                class="text-xs px-2 py-0.5 rounded-full"
                :class="storeState(app) === 'installed' ? 'bg-green-50 text-green-700'
                       : storeState(app) === 'upgradable' ? 'bg-amber-50 text-amber-700'
                       : 'bg-ink-100 text-ink-500'"
              >{{ storeState(app) === 'installed' ? t('apps.status_installed')
                  : storeState(app) === 'upgradable' ? t('apps.status_upgradable')
                  : t('apps.status_not_installed') }}</span>
              <span class="text-xs px-2 py-0.5 rounded-full bg-blue-50 text-blue-600">{{ categoryLabel(app.category) }}</span>
            </div>
            <p class="text-sm text-ink-600 mt-1">{{ app.description }}</p>
            <p class="text-xs text-ink-400 mt-1">{{ t('apps.author') }}: {{ app.author }}</p>
          </div>
        </div>
        <div class="mt-3 flex gap-2 border-t pt-3">
          <button
            v-if="storeState(app) !== 'installed'"
            class="btn-primary text-sm"
            :disabled="acting === `install-${app.id}` || acting === app.key"
            @click="storeInstall(app)"
          >{{ storeState(app) === 'upgradable'
              ? t('apps.upgradeTo', { version: app.version })
              : t('apps.install') }}</button>
          <button
            v-else
            class="btn-ghost text-sm text-red-600"
            :disabled="acting === app.key"
            @click="storeUninstall(app)"
          >{{ t('apps.uninstall') }}</button>
          <button
            class="btn-ghost text-sm"
            @click="expanded = expanded === app.key ? null : app.key"
          >{{ expanded === app.key ? t('apps.collapse') : t('apps.details') }}</button>
        </div>
        <div v-if="expanded === app.key" class="mt-3 pt-3 border-t space-y-2 text-sm">
          <div class="flex flex-wrap gap-4 text-xs text-ink-500">
            <span>{{ t('apps.category') }}: <code class="bg-ink-50 px-1 rounded">{{ app.category }}</code></span>
            <span>{{ t('apps.downloads') }}: {{ app.download_count }}</span>
            <span v-if="app.installed_version || installedMap.get(app.key)">
              {{ t('apps.installedVersion') }}: <code class="bg-ink-50 px-1 rounded">{{ app.installed_version || installedMap.get(app.key) }}</code>
            </span>
          </div>
          <p class="text-xs text-ink-400">{{ t('apps.packageHint') }}</p>
        </div>
      </div>
    </div>

    <div v-if="activeTab === 'pending'">
      <div class="flex gap-1 mb-4 border-b border-ink-200">
        <button class="px-3 py-1.5 text-xs font-medium border-b-2 transition-colors"
          :class="subTab === 'pending' ? 'border-ink-900 text-ink-900' : 'border-transparent text-ink-500 hover:text-ink-700'"
          @click="subTab = 'pending'">{{ t('apps.subPending') }} ({{ pendingApps.filter(s => s.status === 'pending').length }})</button>
        <button class="px-3 py-1.5 text-xs font-medium border-b-2 transition-colors"
          :class="subTab === 'approved' ? 'border-ink-900 text-ink-900' : 'border-transparent text-ink-500 hover:text-ink-700'"
          @click="subTab = 'approved'">{{ t('apps.subApproved') }} ({{ pendingApps.filter(s => s.status === 'approved').length }})</button>
        <button class="px-3 py-1.5 text-xs font-medium border-b-2 transition-colors"
          :class="subTab === 'published' ? 'border-ink-900 text-ink-900' : 'border-transparent text-ink-500 hover:text-ink-700'"
          @click="subTab = 'published'">{{ $t('apps.已上架_mfn0fa') }}{{ pendingApps.filter(s => s.status === 'published').length }})</button>
        <button class="px-3 py-1.5 text-xs font-medium border-b-2 transition-colors"
          :class="subTab === 'installed' ? 'border-ink-900 text-ink-900' : 'border-transparent text-ink-500 hover:text-ink-700'"
          @click="subTab = 'installed'">{{ t('apps.subInstalled') }} ({{ pendingApps.filter(s => s.status === 'installed').length }})</button>
        <button class="px-3 py-1.5 text-xs font-medium border-b-2 transition-colors"
          :class="subTab === 'yanked' ? 'border-ink-900 text-ink-900' : 'border-transparent text-ink-500 hover:text-ink-700'"
          @click="subTab = 'yanked'">{{ $t('apps.已撤回_p7sp4k') }}{{ pendingApps.filter(s => s.status === 'yanked').length }})</button>
      </div>

      <div
        v-if="subTab === 'pending' && selectablePending.length"
        class="card flex items-center gap-3 flex-wrap py-3 mb-3"
      >
        <label class="flex items-center gap-2 text-sm cursor-pointer select-none">
          <input type="checkbox" class="accent-ink-900" :checked="allSelected" @change="toggleSelectAll" />
          {{ $t('apps.全选_le5b85') }} {{ selectablePending.length }}）
        </label>
        <span class="text-xs text-ink-500">{{ $t('apps.已选_grpz') }} {{ selectedPendingIds.length }} {{ $t('apps.个_ffu') }}</span>
        <div class="flex-1"></div>
        <button class="btn-ghost text-sm text-green-600" :disabled="!selectedPendingIds.length || batchActing" @click="batchReview('approve')">{{ batchActing ? $t('apps.处理中_bpjyjf') : $t('apps.批量通过_d16pk3') }}</button>
        <button class="btn-ghost text-sm text-red-600" :disabled="!selectedPendingIds.length || batchActing" @click="batchReview('reject')">{{ batchActing ? $t('apps.处理中_bpjyjf') : $t('apps.批量驳回_d185oh') }}</button>
      </div>

      <div
        v-if="subTab === 'approved' && selectableApproved.length"
        class="card flex items-center gap-3 flex-wrap py-3 mb-3"
      >
        <label class="flex items-center gap-2 text-sm cursor-pointer select-none">
          <input type="checkbox" class="accent-ink-900" :checked="allApprovedSelected" @change="toggleSelectAllApproved" />
          {{ t('apps.selectAll') }}（{{ selectableApproved.length }}）
        </label>
        <span class="text-xs text-ink-500">{{ $t('apps.已选_grpz') }} {{ selectedApprovedIds.length }} {{ $t('apps.个_ffu') }}</span>
        <div class="flex-1"></div>
        <button class="btn-primary text-sm" :disabled="!selectedApprovedIds.length || batchActing" @click="batchPublish">{{ batchActing ? $t('apps.处理中_bpjyjf') : t('apps.batchPublish') }}</button>
      </div>

      <div v-if="filteredSubmissions.length === 0" class="card text-ink-500 text-center py-12">
        {{ t('apps.emptyPending') }}
      </div>
      <div v-for="app in filteredSubmissions" :key="app.id" class="card">
        <div class="flex items-start gap-3">
          <input
            v-if="app.status === 'pending' || app.status === 'approved'"
            type="checkbox"
            class="mt-1.5 accent-ink-900"
            :checked="selectedIds.has(app.id)"
            @change="toggleSelect(app.id)"
          />
          <div class="flex-1 min-w-0">
            <div class="flex items-center gap-2">
              <h3 class="font-semibold">{{ app.name }}</h3>
              <code class="text-xs text-ink-400">{{ app.app_key }} @ {{ app.version }}</code>
              <span class="text-xs px-2 py-0.5 rounded-full"
                :class="app.status === 'pending' ? 'bg-yellow-50 text-yellow-700'
                  : app.status === 'approved' ? 'bg-blue-50 text-blue-700'
                  : app.status === 'yanked' ? 'bg-red-50 text-red-700'
                  : 'bg-green-50 text-green-700'">{{ app.status }}</span>
            </div>
            <p class="text-sm text-ink-600 mt-1">{{ app.description }}</p>
            <p class="text-xs text-ink-400 mt-1">{{ t('apps.author') }}: {{ app.author }} · {{ app.created_at }}</p>
            <div class="flex items-center gap-2 mt-1.5">
              <span class="text-xs px-2 py-0.5 rounded bg-ink-100 text-ink-600">{{ productLabel(app.product) || app.product || $t('apps.text_i7icwr') }}</span>
              <span v-if="app.dev_method" class="text-xs px-2 py-0.5 rounded bg-ink-50 text-ink-500">{{ $t('apps.开发方式_1sou02') }} {{ devMethodLabel(app.dev_method) }}</span>
              <span class="text-xs px-2 py-0.5 rounded bg-ink-50 text-ink-500">schema v{{ app.schema_version ?? '-' }}</span>
              <span class="text-xs px-2 py-0.5 rounded bg-ink-50 text-ink-500">{{ $t('apps.最低宿主_dbqtka') }} {{ app.min_core_version || '-' }}</span>
              <span v-if="app.published_at" class="text-xs px-2 py-0.5 rounded bg-ink-50 text-ink-500">{{ $t('apps.上架_ducs') }} {{ app.published_at.slice(0, 10) }}</span>
            </div>
            <p v-if="app.changelog" class="text-xs text-ink-500 mt-1 whitespace-pre-line">{{ app.changelog }}</p>
          </div>
        </div>
        <div class="mt-3 flex gap-2 border-t pt-3">
          <template v-if="app.status === 'pending'">
            <button class="btn-ghost text-sm text-green-600" :disabled="acting === `review-${app.id}`" @click="reviewSubmission(app.id, 'approve')">{{ t('apps.approve') }}</button>
            <button class="btn-ghost text-sm text-red-600" :disabled="acting === `review-${app.id}`" @click="reviewSubmission(app.id, 'reject')">{{ t('apps.reject') }}</button>
          </template>
          <button v-else-if="app.status === 'approved' && isPlatform(app)" class="btn-primary text-sm" :disabled="acting === `install-${app.id}`" @click="installSubmission(app.id)">{{ t('apps.install') }}</button>
          <template v-else-if="app.status === 'approved' && isStandalone(app)">
            <span class="text-sm text-ink-500">{{ t("apps.已通过_tvgntw") }}</span>
            <button class="btn-primary text-sm" :disabled="acting === `publish-${app.id}`" @click="publishSubmission(app.id)">{{ t("apps.上架_ducs") }}</button>
            <button class="btn-ghost text-sm" @click="openBundle(app.id)">{{ t("apps.审核材料_bztjk0") }}</button>
          </template>
          <template v-else-if="app.status === 'approved'">
            <span class="text-sm text-blue-600">{{ $t('apps.已通过_1afz40') }} {{ productLabel(app.product) || $t('apps.对应产品_bzum0l') }} {{ $t('apps.实例安装_bw3pah') }}</span>
            <button class="btn-primary text-sm" :disabled="acting === `publish-${app.id}`" @click="publishSubmission(app.id)">{{ t("apps.上架_ducs") }}</button>
            <button class="btn-ghost text-sm" @click="openBundle(app.id)">{{ t("apps.审核材料_bztjk0") }}</button>
          </template>
          <template v-else-if="app.status === 'published'">
            <button class="btn-ghost text-sm text-red-600" :disabled="acting === `yank-${app.id}`" @click="yankSubmission(app.id)">{{ t("apps.撤回上架_d22u5i") }}</button>
            <button class="btn-ghost text-sm" @click="openBundle(app.id)">{{ t("apps.审核材料_bztjk0") }}</button>
          </template>
          <template v-else-if="app.status === 'yanked'">
            <button class="btn-ghost text-sm text-green-600" :disabled="acting === `publish-${app.id}`" @click="publishSubmission(app.id, true)">{{ t("apps.重新上架_itaysv") }}</button>
            <button class="btn-ghost text-sm" @click="openBundle(app.id)">{{ t("apps.审核材料_bztjk0") }}</button>
          </template>
          <span v-else-if="app.status === 'installed'" class="text-sm text-green-600">{{ t('apps.status_installed') }}</span>
        </div>
      </div>
    </div>

    <div v-if="showBundle" class="fixed inset-0 z-50 flex items-center justify-center bg-black/40" @click.self="showBundle = false">
      <div class="bg-white rounded-xl shadow-xl w-full max-w-2xl max-h-[85vh] overflow-auto p-6">
        <div class="flex items-center justify-between mb-4">
          <h3 class="font-semibold">{{ t("apps.审核材料_bztjk0") }}</h3>
          <button class="btn-ghost text-sm" @click="showBundle = false">{{ t("apps.close") }}</button>
        </div>
        <p v-if="bundleLoading" class="text-sm text-ink-500">{{ t("apps.加载中_b0k5km") }}</p>
        <p v-else-if="bundle?.error" class="text-sm text-red-600">{{ bundle.error }}</p>
        <div v-else-if="bundle" class="space-y-4 text-sm">
          <div class="grid grid-cols-2 gap-x-6 gap-y-1 text-ink-600">
            <span>key：{{ bundle.app_key }}</span>
            <span>{{ $t('apps.版本_h9jue') }}{{ bundle.version }}</span>
            <span>{{ $t('apps.产品_byjq8') }}{{ bundle.product }}</span>
            <span>{{ $t('apps.状态_halin') }}{{ bundle.status }}</span>
            <span>schema_version：{{ bundle.schema_version ?? '-' }}</span>
            <span>{{ $t('apps.最低宿主_1lykkz') }}{{ bundle.min_core_version || '-' }}</span>
            <span>{{ $t('apps.上架时间_yiuvn4') }}{{ bundle.published_at || '-' }}</span>
            <span>{{ $t('apps.撤回时间_1dqn3f') }}{{ bundle.yanked_at || '-' }}</span>
            <span class="col-span-2 break-all">SHA256：{{ bundle.file_sha256 }}</span>
            <span class="col-span-2" :class="bundle.file_hash_ok ? 'text-green-700' : 'text-red-600'">
              {{ $t('apps.盘上包体_19j7py') }}{{ bundle.file_hash_ok ? $t('apps.与提交一_xzkwye') : $t('apps.不一致_1ab23q') }} · {{ bundle.file_size }} {{ $t('apps.字节_g93f') }}
            </span>
          </div>
          <div>
            <p class="font-medium mb-1">{{ $t('apps.权限清单_1w0j4a') }}{{ (bundle.permissions || []).length }}）</p>
            <ul class="text-ink-600 space-y-0.5">
              <li v-for="p in bundle.permissions" :key="p.code"><code class="text-xs">{{ p.code }}</code> · {{ p.name }}</li>
              <li v-if="!(bundle.permissions || []).length" class="text-ink-400">{{ t("apps.无_k4g") }}</li>
            </ul>
          </div>
          <div>
            <p class="font-medium mb-1">{{ t("apps.数据策略_d7r499") }}</p>
            <p class="text-ink-600">{{ $t('apps.保留策略_17gj24') }}{{ bundle.data?.retention || 'keep' }}{{ $t('apps.text_juixgs') }}{{ (bundle.data?.tables || []).filter((t: any) => t.mode === 'own').map((t: any) => t.name).join(', ') || $t('apps.无_k4g') }}</p>
          </div>
          <div>
            <p class="font-medium mb-1">{{ t("apps.迁移静态_kye8rq") }}</p>
            <p class="text-ink-600">{{ $t('apps.文件_fa6jv') }}{{ (bundle.scan?.migrations || []).join(', ') || $t('apps.无_k4g') }}</p>
            <p v-if="(bundle.scan?.blocked || []).length" class="text-red-600">{{ $t('apps.阻断项_jdsheb') }}{{ (bundle.scan.blocked || []).join('；') }}</p>
            <p v-else class="text-green-700">{{ t("apps.未发现破_qqnrgv") }}</p>
            <p v-if="(bundle.scan?.dirty_files || []).length" class="text-amber-700">{{ $t('apps.脏文件_gpae64') }}{{ (bundle.scan.dirty_files || []).join(', ') }}</p>
          </div>
          <div>
            <p class="font-medium mb-1">{{ $t('apps.与上一版_1ek70f') }}{{ bundle.manifest_diff?.prev_version || $t('apps.无_k4g') }}）</p>
            <p class="text-ink-600">{{ $t('apps.新增权限_1i24xp') }}{{ (bundle.manifest_diff?.added_permissions || []).join(', ') || $t('apps.无_k4g') }}</p>
            <p class="text-ink-600">{{ $t('apps.移除权限_1y5xot') }}{{ (bundle.manifest_diff?.removed_permissions || []).join(', ') || $t('apps.无_k4g') }}</p>
          </div>
        </div>
      </div>
    </div>

    <template v-if="activeTab === 'cloud'">
      <!-- 绑定状态 -->
      <div class="card">
        <div v-if="!cloudStatus.bound">
          <h3 class="font-semibold mb-1">{{ t("apps.连接_7fjy9i") }}</h3>
          <p class="text-sm text-ink-600 mb-3">
            {{ t("apps.浏览目录_dayf1m") }}<strong>{{ t("apps.不需要绑_14oato") }}</strong>{{ $t('apps.text_1wt12z') }}
            <a
              :href="(cloudStatus.gateway_url || 'https://portal.cenkor.cn') + '/apps'"
              target="_blank"
              class="text-blue-600 underline"
            >{{ cloudStatus.gateway_url || 'portal.cenkor.cn' }}</a>。
          </p>

          <div v-if="bindCode" class="rounded border border-ink-200 bg-ink-50 p-3 mb-3">
            <p class="text-sm text-ink-600 mb-1">{{ t("apps.请在浏览_wq2wzp") }}</p>
            <p class="text-xl font-mono font-semibold tracking-widest mb-1">{{ bindCode.user_code }}</p>
            <a
              :href="bindCode.verification_uri_complete || bindCode.verification_uri"
              target="_blank"
              class="text-sm text-blue-600 underline break-all"
            >{{ bindCode.verification_uri }}</a>
            <p class="text-xs text-ink-400 mt-2">
              {{ bindPolling ? $t('apps.正在等待_g3e9zu') : $t('apps.已停止等_1iuiw8') }}
            </p>
          </div>

          <button class="btn-primary text-sm" @click="startBind">{{ t("apps.连接_7fjy9i") }}</button>
        </div>

        <div v-else class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <h3 class="font-semibold mb-1">{{ t("apps.已连接_c7l4q0") }}</h3>
            <p class="text-sm text-ink-600">
              {{ t("apps.账号_l3ycp") }}<code class="bg-ink-50 px-1 rounded">{{ cloudStatus.account || '—' }}</code>
              <span class="mx-2 text-ink-300">|</span>
              {{ t("apps.官方云_bz79my") }}<code class="bg-ink-50 px-1 rounded break-all">{{ cloudStatus.hub || '—' }}</code>
            </p>
          </div>
          <button class="btn-ghost text-sm text-red-600 shrink-0" @click="unbind">{{ t("apps.解绑_o5e6") }}</button>
        </div>
      </div>

      <!-- 两级筛选：程序（产品）→ 应用类型 -->
      <div class="flex flex-wrap items-center gap-2">
        <span class="text-xs text-ink-400">{{ t('apps.filterProduct') }}</span>
        <button
          v-for="p in cloudProductOptions"
          :key="p.value || 'all'"
          class="btn-ghost text-xs"
          :class="cloudProduct === p.value && 'bg-ink-100'"
          @click="setCloudProduct(p.value)"
        >{{ p.label }} ({{ p.count }})</button>
      </div>
      <div v-if="cloudCategories.length" class="flex flex-wrap items-center gap-2">
        <span class="text-xs text-ink-400">{{ t('apps.filterCategory') }}</span>
        <button
          class="btn-ghost text-xs"
          :class="!cloudCategory && 'bg-ink-100'"
          @click="setCloudCategory('')"
        >{{ t('apps.filterAll') }}</button>
        <button
          v-for="c in cloudCategories"
          :key="c.value"
          class="btn-ghost text-xs"
          :class="cloudCategory === c.value && 'bg-ink-100'"
          @click="setCloudCategory(c.value)"
        >{{ c.label }} ({{ c.count }})</button>
      </div>

      <div v-if="cloudError" class="card text-red-600">{{ cloudError }}</div>

      <div v-if="cloudLoaded && !cloudError && cloudApps.length === 0" class="card text-ink-500 text-center py-12">
        {{ t("apps.官方应用_15t2wo") }}
      </div>
      <div v-else-if="!cloudLoaded && !cloudError" class="card text-ink-500">{{ t("apps.加载中_b0k5km") }}</div>

      <div v-for="app in cloudApps" :key="app.app_key" class="card">
        <div class="flex items-start gap-3">
          <span class="text-2xl">{{ appIconText(app.icon) }}</span>
          <div class="flex-1 min-w-0">
            <div class="flex items-center gap-2 flex-wrap">
              <h3 class="font-semibold">{{ app.name }}</h3>
              <code class="text-xs text-ink-400">{{ app.app_key }} @ {{ app.version }}</code>
              <span
                v-if="app.is_free"
                class="text-xs px-2 py-0.5 rounded-full bg-ink-100 text-ink-600"
              >{{ t("apps.免费_elqk") }}</span>
              <span
                v-if="purchaseOf(app.app_key)"
                class="text-xs px-2 py-0.5 rounded-full bg-green-50 text-green-700"
              >{{ t("apps.已购_gr5n") }}</span>
              <span
                v-if="app.installed"
                class="text-xs px-2 py-0.5 rounded-full"
                :class="app.needs_upgrade ? 'bg-amber-50 text-amber-700' : 'bg-blue-50 text-blue-700'"
              >{{ app.needs_upgrade ? $t('apps.可升级_cpfu7') : $t('apps.已安装_e7owe') }}</span>
            </div>
            <p class="text-sm text-ink-600 mt-1">{{ app.description }}</p>
            <p class="mt-1.5 text-sm">
              <span class="font-semibold text-ink-900">{{ cloudPriceText(app) }}</span>
              <span v-if="cloudListPriceText(app)" class="ml-2 text-xs text-ink-400 line-through">
                {{ cloudListPriceText(app) }}
              </span>
              <span
                v-if="app.price && app.price.promo_state === 'active'"
                class="ml-2 text-xs px-1.5 py-0.5 rounded bg-red-50 text-red-600"
              >{{ $t('apps.促销中_cecs0') }}{{ app.price.discount_label ? ' · ' + app.price.discount_label : '' }}</span>
              <span v-else-if="app.price && app.price.discount_label" class="ml-2 text-xs text-red-600">
                {{ app.price.discount_label }}
              </span>
            </p>
          </div>
        </div>

        <div class="mt-3 flex gap-2 border-t pt-3 flex-wrap">
          <button
            class="btn-primary text-sm"
            :disabled="installing === app.app_key"
            @click="installCloud(app)"
          >{{ installing === app.app_key ? $t('apps.安装中_c41791')
              : app.installed ? (app.needs_upgrade ? $t('apps.升级到最_1lt7xy') : $t('apps.重新安装_itdfz3'))
              : (needsLicense(app) ? $t('apps.填授权码_12y53a') : $t('apps.一键安装_aggzyi')) }}</button>
          <a
            v-if="needsLicense(app)"
            :href="(cloudStatus.gateway_url || 'https://portal.cenkor.cn') + '/apps/' + app.app_key"
            target="_blank"
            class="btn-ghost text-sm"
          >{{ t("apps.去官方门_wffury") }}</a>
          <button
            class="btn-ghost text-sm"
            @click="expanded = expanded === app.app_key ? null : app.app_key"
          >{{ expanded === app.app_key ? t('apps.collapse') : t('apps.details') }}</button>
        </div>

        <div v-if="expanded === app.app_key" class="mt-3 pt-3 border-t space-y-2 text-sm">
          <div class="flex flex-wrap gap-4 text-xs text-ink-500">
            <span>{{ t("apps.分类_cn2x1") }}<code class="bg-ink-50 px-1 rounded">{{ app.category }}</code></span>
            <span>{{ $t('apps.作者_c9mvl') }}{{ app.author }}</span>
            <span v-if="app.installed_version">
              {{ t("apps.已装版本_twdw3n") }}<code class="bg-ink-50 px-1 rounded">{{ app.installed_version }}</code>
            </span>
          </div>
          <div v-if="purchaseOf(app.app_key)" class="text-xs text-ink-500">
            {{ t("apps.授权码_cznwvo") }}<code class="bg-ink-50 px-1 rounded">{{ purchaseOf(app.app_key)?.license_key }}</code>
            <span class="ml-2">
              {{ purchaseOf(app.app_key)?.permanent ? $t('apps.永久有效_dzch7w') : $t('apps.有效期至_df6o2b') + purchaseOf(app.app_key)?.expires_at }}
            </span>
          </div>
          <p v-else-if="app.is_free" class="text-xs text-ink-400">
            {{ t("apps.免费应用_vfng2w") }}
          </p>
          <p v-else-if="app.has_local_code" class="text-xs text-ink-400">
            {{ t("apps.本实例已_1t90tb") }}
          </p>
          <p v-else class="text-xs text-ink-400">
            {{ $t('apps.付费应用_1prgsj') }}
          </p>
        </div>
      </div>
    </template>

    <div v-if="showGrantsModal" class="fixed inset-0 bg-black/40 flex items-center justify-center z-50" @click.self="showGrantsModal = false">
      <div class="bg-white rounded-lg shadow-xl w-full max-w-2xl p-6 max-h-[90vh] overflow-y-auto">
        <h2 class="text-lg font-semibold mb-4">{{ t('apps.grantsTitle') }} — {{ editingGrants.key }}</h2>
        <p class="text-sm text-ink-500 mb-4">
          {{ t('apps.grantsDesc') }}
        </p>
        <div class="space-y-3">
          <div v-for="(perms, role) in editingGrants.grants" :key="role" class="card">
            <div class="flex items-center justify-between mb-2">
              <code class="text-sm bg-ink-50 px-2 py-0.5 rounded font-medium">{{ role }}</code>
              <button class="text-red-500 text-xs" @click="removeRole(role)">{{ t('apps.removeRole') }}</button>
            </div>
            <div class="flex flex-wrap gap-1 mb-2">
              <span v-for="p in perms" :key="p" class="text-xs px-1.5 py-0.5 bg-purple-50 text-purple-600 rounded flex items-center gap-1">
                {{ p }}
                <button class="text-red-400 hover:text-red-600" @click="removePerm(role, p)">&times;</button>
              </span>
            </div>
            <div class="flex gap-1">
              <input v-model="newPermCode" class="input text-xs flex-1" placeholder="permission_code" @keyup.enter="addPerm(role)" />
              <button class="btn-ghost text-xs" @click="addPerm(role)">{{ t('apps.add') }}</button>
            </div>
          </div>
          <div class="flex gap-2">
            <input v-model="newRoleKey" class="input flex-1" placeholder="role_code" @keyup.enter="addRole" />
            <button class="btn-ghost" @click="addRole">{{ t('apps.addRole') }}</button>
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button class="btn-ghost" @click="showGrantsModal = false">{{ t('apps.cancel') }}</button>
          <button class="btn-primary" @click="saveGrants">{{ t('apps.save') }}</button>
        </div>
      </div>
    </div>
  </div>
</template>
