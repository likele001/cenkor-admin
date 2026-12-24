import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

import AppLayout from '@/layouts/AppLayout.vue'
import LoginView from '@/views/LoginView.vue'
import FeishuCallbackView from '@/views/FeishuCallbackView.vue'
import DashboardView from '@/views/DashboardView.vue'
import ProductsListView from '@/views/cms/ProductsListView.vue'
import ProductEditView from '@/views/cms/ProductEditView.vue'
import CasesListView from '@/views/cms/CasesListView.vue'
import CaseEditView from '@/views/cms/CaseEditView.vue'
import NewsListView from '@/views/cms/NewsListView.vue'
import NewsEditView from '@/views/cms/NewsEditView.vue'
import MediaView from '@/views/cms/MediaView.vue'
import SiteConfigView from '@/views/cms/SiteConfigView.vue'
import HomeBlocksView from '@/views/cms/HomeBlocksView.vue'
import SitesView from '@/views/cms/SitesView.vue'
import SitePlanView from '@/views/cms/SitePlanView.vue'
import UrlRulesView from '@/views/cms/UrlRulesView.vue'
import AiHomeView from '@/views/cms/AiHomeView.vue'
import AiBuilderView from '@/views/cms/AiBuilderView.vue'
import AiSettingsView from '@/views/cms/AiSettingsView.vue'
import AiPromptsView from '@/views/cms/AiPromptsView.vue'
import AiWorkbenchView from '@/views/cms/AiWorkbenchView.vue'
import ContentTypeListView from '@/views/cms/ContentTypeListView.vue'
import FieldDefinitionsView from '@/views/cms/FieldDefinitionsView.vue'
import CategoriesView from '@/views/cms/CategoriesView.vue'
import TagsView from '@/views/cms/TagsView.vue'
import EntryListView from '@/views/cms/EntryListView.vue'
import EntryEditView from '@/views/cms/EntryEditView.vue'
import LanguagesView from '@/views/cms/LanguagesView.vue'
import SearchResultsView from '@/views/cms/SearchResultsView.vue'
import WebhooksView from '@/views/system/WebhooksView.vue'
import RedirectsView from '@/views/system/RedirectsView.vue'
import CommentsView from '@/views/system/CommentsView.vue'
import FormsView from '@/views/system/FormsView.vue'
import BuilderPagesView from '@/views/builder/BuilderPagesView.vue'
import UsersListView from '@/views/system/UsersListView.vue'
import RolesView from '@/views/system/RolesView.vue'
import MenusView from '@/views/system/MenusView.vue'
import AuditView from '@/views/system/AuditView.vue'
import AppsView from '@/views/system/AppsView.vue'
import CodegenView from '@/views/system/CodegenView.vue'
import UpgradeView from '@/views/system/UpgradeView.vue'
import ApiKeysView from '@/views/system/ApiKeysView.vue'
import TasksView from '@/views/system/TasksView.vue'
import SettingsView from '@/views/system/SettingsView.vue'
import AnnouncementsView from '@/views/system/AnnouncementsView.vue'
import TicketsView from '@/views/system/TicketsView.vue'
import LinksView from '@/views/system/LinksView.vue'
import NotificationsView from '@/views/system/NotificationsView.vue'
import PortalUsersListView from '@/views/system/PortalUsersListView.vue'
import MarketOverviewView from '@/views/market/MarketOverviewView.vue'
import MarketPricingView from '@/views/market/MarketPricingView.vue'
import MarketDevelopersView from '@/views/market/MarketDevelopersView.vue'
import MarketWithdrawalsView from '@/views/market/MarketWithdrawalsView.vue'
import StoreOrdersView from '@/views/market/StoreOrdersView.vue'
import ForbiddenView from '@/views/ForbiddenView.vue'
import NotFoundView from '@/views/NotFoundView.vue'

const routes: RouteRecordRaw[] = [
  { path: '/login', name: 'login', component: LoginView, meta: { public: true } },
  { path: '/auth/feishu/callback', name: 'feishu-callback', component: FeishuCallbackView, meta: { public: true } },
  {
    path: '/',
    name: 'layout',
    component: AppLayout,
    children: [
      { path: '', name: 'dashboard', component: DashboardView },
      // CMS - 内容引擎
      { path: 'cms/content-types', name: 'cms-content-types', component: ContentTypeListView, meta: { permission: 'cms:content_types:read' } },
      { path: 'cms/content-types/:id/fields', name: 'cms-content-type-fields', component: FieldDefinitionsView, meta: { permission: 'cms:field_definitions:read' } },
      { path: 'cms/categories', name: 'cms-categories', component: CategoriesView, meta: { permission: 'cms:categories:read' } },
      { path: 'cms/tags', name: 'cms-tags', component: TagsView, meta: { permission: 'cms:tags:read' } },
      { path: 'cms/entry-links', name: 'cms-entry-links', component: () => import('@/views/cms/EntryLinksView.vue'), meta: { permission: 'cms:entries:read' } },
      // CMS - 通用内容
      { path: 'cms/entries', name: 'cms-entries', component: EntryListView, meta: { permission: 'cms:entries:read' } },
      { path: 'cms/entries/new', name: 'cms-entry-new', component: EntryEditView, meta: { permission: 'cms:entries:write' } },
      { path: 'cms/entries/:id', name: 'cms-entry-edit', component: EntryEditView, meta: { permission: 'cms:entries:write' } },
      { path: 'cms/templates', name: 'cms-templates', component: () => import('@/views/cms/TemplateStudioView.vue'), meta: { permission: 'cms:site:read' } },
      { path: 'cms/theme-market', name: 'cms-theme-market', component: () => import('@/views/cms/ThemeMarketView.vue'), meta: { permission: 'cms:site:read' } },
      { path: 'cms/languages', name: 'cms-languages', component: LanguagesView, meta: { permission: 'cms:entries:read' } },
      { path: 'cms/search', name: 'cms-search', component: SearchResultsView, meta: { permission: 'cms:entries:read' } },
      { path: 'builder/pages', name: 'builder-pages', component: BuilderPagesView, meta: { permission: 'settings:read' } },
      // CMS - 传统内容
      { path: 'cms/products', name: 'cms-products', component: ProductsListView, meta: { permission: 'cms:product:read' } },
      { path: 'cms/products/new', name: 'cms-product-new', component: ProductEditView, meta: { permission: 'cms:product:write' } },
      { path: 'cms/products/:id', name: 'cms-product-edit', component: ProductEditView, meta: { permission: 'cms:product:write' } },
      { path: 'cms/cases', name: 'cms-cases', component: CasesListView, meta: { permission: 'cms:case:read' } },
      { path: 'cms/cases/new', name: 'cms-case-new', component: CaseEditView, meta: { permission: 'cms:case:write' } },
      { path: 'cms/cases/:id', name: 'cms-case-edit', component: CaseEditView, meta: { permission: 'cms:case:write' } },
      { path: 'cms/news', name: 'cms-news', component: NewsListView, meta: { permission: 'cms:news:read' } },
      { path: 'cms/news/new', name: 'cms-news-new', component: NewsEditView, meta: { permission: 'cms:news:write' } },
      { path: 'cms/news/:id', name: 'cms-news-edit', component: NewsEditView, meta: { permission: 'cms:news:write' } },
      { path: 'cms/site', name: 'cms-site', component: SiteConfigView, meta: { permission: 'cms:site:read' } },
      { path: 'cms/home-blocks', name: 'cms-home-blocks', component: HomeBlocksView, meta: { permission: 'cms:site:read' } },
      { path: 'cms/ads', name: 'cms-ads', component: () => import('@/views/cms/AdSlotsView.vue'), meta: { permission: 'cms:site:read' } },
      { path: 'cms/ads/:slotId/creatives', name: 'cms-ads-creatives', component: () => import('@/views/cms/AdCreativesView.vue'), meta: { permission: 'cms:site:read' } },
      { path: 'cms/sites', name: 'cms-sites', component: SitesView, meta: { permission: 'cms:site:read' } },
      { path: 'cms/site-plans', name: 'cms-site-plans', component: SitePlanView, meta: { permission: 'cms:site:read' } },
      { path: 'cms/url-rules', name: 'cms-url-rules', component: UrlRulesView, meta: { permission: 'cms:site:read' } },
      // 运维闭环三页：巡检目标 / 敏感词库 / 发布分发。后端接口早已就位，此前无前端入口。
      { path: 'cms/monitor', name: 'cms-monitor', component: () => import('@/views/cms/MonitorView.vue'), meta: { permission: 'cms:site:read' } },
      { path: 'cms/sensitive-words', name: 'cms-sensitive-words', component: () => import('@/views/cms/SensitiveWordsView.vue'), meta: { permission: 'cms:site:read' } },
      { path: 'cms/delivery', name: 'cms-delivery', component: () => import('@/views/cms/DeliveryView.vue'), meta: { permission: 'cms:site:read' } },
      // AI 交互面板：建模向导（内容类型权限）+ 内容工作台（条目权限）
      { path: 'cms/ai', name: 'cms-ai-home', component: AiHomeView, meta: { permission: 'cms:ai:read' } },
      { path: 'cms/ai-builder', name: 'cms-ai-builder', component: AiBuilderView, meta: { permission: 'cms:content_types:write' } },
      { path: 'cms/ai-workbench', name: 'cms-ai-workbench', component: AiWorkbenchView, meta: { permission: 'cms:entries:write' } },
      { path: 'cms/ai-settings', name: 'cms-ai-settings', component: AiSettingsView, meta: { permission: 'cms:ai:read' } },
      { path: 'cms/ai-prompts', name: 'cms-ai-prompts', component: AiPromptsView, meta: { permission: 'cms:ai:read' } },
      { path: 'cms/ai-batch', name: 'cms-ai-batch', component: () => import('@/views/cms/AiBatchView.vue'), meta: { permission: 'cms:ai:read' } },
      { path: 'cms/ai-health', name: 'cms-ai-health', component: () => import('@/views/cms/ContentHealthView.vue'), meta: { permission: 'cms:entries:read' } },
      { path: 'cms/ai-knowledge', name: 'cms-ai-knowledge', component: () => import('@/views/cms/KnowledgeBaseView.vue'), meta: { permission: 'cms:entries:read' } },
      { path: 'cms/ai-landing', name: 'cms-ai-landing', component: () => import('@/views/cms/LandingStudioView.vue'), meta: { permission: 'cms:entries:read' } },
      { path: 'cms/ai-workflow', name: 'cms-ai-workflow', component: () => import('@/views/cms/WorkflowStudioView.vue'), meta: { permission: 'cms:entries:read' } },
      { path: 'cms/ai-ask', name: 'cms-ai-ask', component: () => import('@/views/cms/QaSearchView.vue'), meta: { permission: 'cms:ai:read' } },
      { path: 'cms/ai-gaps', name: 'cms-ai-gaps', component: () => import('@/views/cms/TopicGapView.vue'), meta: { permission: 'cms:ai:read' } },
      { path: 'cms/ai-quality', name: 'cms-ai-quality', component: () => import('@/views/cms/QualityView.vue'), meta: { permission: 'cms:ai:read' } },
      { path: 'cms/ai-usage', name: 'cms-ai-usage', component: () => import('@/views/cms/AiUsageView.vue'), meta: { permission: 'cms:ai:read' } },
      { path: 'cms/ai-memory', name: 'cms-ai-memory', component: () => import('@/views/cms/AiMemoryView.vue'), meta: { permission: 'cms:ai:read' } },
      { path: 'cms/analytics', name: 'cms-analytics', component: () => import('@/views/cms/AnalyticsView.vue'), meta: { permission: 'cms:ai:read' } },
      { path: 'cms/operations', name: 'cms-operations', component: () => import('@/views/cms/OperationsView.vue'), meta: { permission: 'cms:ai:read' } },
      { path: 'cms/publish-channels', name: 'cms-publish-channels', component: () => import('@/views/cms/PublishChannelsView.vue'), meta: { permission: 'cms:ai:read' } },
      { path: 'cms/media', name: 'cms-media', component: MediaView, meta: { permission: 'media:upload' } },
      // 站点会员管理（每站独立会员：账号、积分、等级权益）
      { path: 'cms/members', name: 'cms-members', component: () => import('@/views/cms/MemberManageView.vue'), meta: { permission: 'cms:site:read' } },
      // System
      { path: 'system/users', name: 'system-users', component: UsersListView, meta: { permission: 'rbac:user:read' } },
      { path: 'system/portal-users', name: 'system-portal-users', component: PortalUsersListView, meta: { permission: 'portal:users:read' } },
      { path: 'system/roles', name: 'system-roles', component: RolesView, meta: { permission: 'rbac:role:read' } },
      { path: 'system/menus', name: 'system-menus', component: MenusView, meta: { permission: 'rbac:menu:read' } },
      { path: 'system/apps', name: 'system-apps', component: AppsView, meta: { permission: 'rbac:role:read' } },
      { path: 'system/codegen', name: 'system-codegen', component: CodegenView, meta: { permission: 'system:codegen:read' } },
      { path: 'system/upgrade', name: 'system-upgrade', component: UpgradeView, meta: { permission: 'system:upgrade:read' } },
      // 第三方登录配置。用懒加载而不是顶部 import：这个页面只在配凭证时才打开，
      // 没必要进首屏包。
      { path: 'system/sso', name: 'system-sso', component: () => import('@/views/system/SystemSsoView.vue'), meta: { permission: 'sso:config:read' } },
      { path: 'system/audit', name: 'system-audit', component: AuditView, meta: { permission: 'system:audit:read' } },
      { path: 'system/notifications', name: 'system-notifications', component: NotificationsView, meta: { permission: 'notification:read' } },
      { path: 'system/api-keys', name: 'system-api-keys', component: ApiKeysView, meta: { permission: 'apikey:read' } },
      { path: 'system/tasks', name: 'system-tasks', component: TasksView, meta: { permission: 'task:read' } },
      { path: 'system/settings', name: 'system-settings', component: SettingsView, meta: { permission: 'settings:read' } },
      { path: 'system/webhooks', name: 'system-webhooks', component: WebhooksView, meta: { permission: 'settings:read' } },
      { path: 'system/notification-channels', name: 'system-notification-channels', component: () => import('@/views/system/NotificationChannelsView.vue'), meta: { permission: 'settings:read' } },
      { path: 'system/redirects', name: 'system-redirects', component: RedirectsView, meta: { permission: 'settings:read' } },
      { path: 'system/comments', name: 'system-comments', component: CommentsView, meta: { permission: 'settings:read' } },
      { path: 'system/forms', name: 'system-forms', component: FormsView, meta: { permission: 'settings:read' } },
      // 应用市场（平台侧）
      { path: 'market', name: 'market-overview', component: MarketOverviewView, meta: { permission: 'rbac:role:read' } },
      { path: 'market/pricing', name: 'market-pricing', component: MarketPricingView, meta: { permission: 'rbac:role:read' } },
      { path: 'market/developers', name: 'market-developers', component: MarketDevelopersView, meta: { permission: 'rbac:role:read' } },
      { path: 'market/withdrawals', name: 'market-withdrawals', component: MarketWithdrawalsView, meta: { permission: 'rbac:role:read' } },
      { path: 'market/orders', name: 'market-orders', component: StoreOrdersView, meta: { permission: 'rbac:role:read' } },
      // Apps
      { path: 'announcements', name: 'announcements', component: AnnouncementsView, meta: { permission: 'announcements:read' } },
      { path: 'tickets', name: 'tickets', component: TicketsView, meta: { permission: 'tickets:read' } },
      { path: 'links', name: 'links', component: LinksView, meta: { permission: 'links:read' } },
      { path: '403', name: 'forbidden', component: ForbiddenView },
    ],
  },
  { path: '/:pathMatch(.*)*', name: 'not-found', component: NotFoundView, meta: { public: true } },
]

export const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (to.meta.public) return true
  if (!auth.isAuthed) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  // token 还在但 user 对象丢失（换浏览器配置/清过缓存/刷新 token 后）时，
  // 先补拉身份再判权限，否则会误跳 403。
  if (!auth.user) {
    const ok = await auth.fetchMe()
    if (!ok) {
      return { name: 'login', query: { redirect: to.fullPath } }
    }
  }
  const perm = to.meta.permission as string | undefined
  if (perm && !auth.hasPermission(perm)) {
    return { name: 'forbidden' }
  }
  return true
})