<script setup lang="ts">
import { useI18n } from 'vue-i18n'
const { t } = useI18n()
/**
 * CMS → 敏感词库
 *
 * 两级处置：
 * - block：内容保存/发布时命中即拒绝
 * - warn：允许保存，审核页标红提醒
 *
 * 词表分「本站」与「全站通用」两个作用域，全站词在所有站点生效。
 * 匹配做归一化（全半角/大小写/分隔符），写「敏 感 词」也能命中「敏感词」。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '@/lib/api'

interface Word {
  id: number
  word: string
  level: 'block' | 'warn'
  scope: 'site' | 'global'
  site_id: number | null
}

const items = ref<Word[]>([])
const loading = ref(false)
const saving = ref(false)
const filter = ref<'all' | 'block' | 'warn' | 'global'>('all')
const search = ref('')
const draft = ref('')

const form = ref({ word: '', level: 'warn' as 'block' | 'warn', scope: 'site' as 'site' | 'global' })

// 文本预检：粘一段内容看命中什么，不用真去保存草稿试
const checkText = ref('')
const checkResult = ref<{ blocked: boolean; hits: { word: string; level: string; scope: string }[] } | null>(null)
const checking = ref(false)

const visible = computed(() => {
  let rows = items.value
  if (filter.value === 'block') rows = rows.filter((w) => w.level === 'block')
  else if (filter.value === 'warn') rows = rows.filter((w) => w.level === 'warn')
  else if (filter.value === 'global') rows = rows.filter((w) => w.scope === 'global')
  const q = search.value.trim().toLowerCase()
  if (q) rows = rows.filter((w) => w.word.toLowerCase().includes(q))
  return rows
})

const blockCount = computed(() => items.value.filter((w) => w.level === 'block').length)
const warnCount = computed(() => items.value.filter((w) => w.level === 'warn').length)

async function load() {
  loading.value = true
  try {
    const { data } = await api.get('/api/v1/cms/sensitive-words')
    items.value = Array.isArray(data) ? data : []
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('sensitive.loadFailed'))
  } finally {
    loading.value = false
  }
}

/** 批量录入：一行一词，可带前缀 block:/warn: 指定级别，默认 warn。 */
async function addBatch() {
  const lines = draft.value
    .split(/[\n,，;；]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  if (!lines.length) return
  saving.value = true
  let ok = 0
  const dups: string[] = []
  try {
    for (const line of lines) {
      let level: 'block' | 'warn' = 'warn'
      let word = line
      const m = line.match(/^(block|warn)\s*[:：]\s*(.+)$/i)
      if (m) {
        level = m[1].toLowerCase() as 'block' | 'warn'
        word = m[2].trim()
      }
      if (!word) continue
      try {
        await api.post('/api/v1/cms/sensitive-words', {
          word, level, scope: form.value.scope,
        })
        ok += 1
      } catch (e: any) {
        if (e?.response?.status === 409) dups.push(word)
        else throw e
      }
    }
    draft.value = ''
    await load()
    const parts = [t('sensitive.added', { n: ok })]
    if (dups.length) parts.push(t('sensitive.dups', { n: dups.length, list: dups.slice(0, 5).join('、') }))
    alert(parts.join('\n'))
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('sensitive.saveFailed'))
  } finally {
    saving.value = false
  }
}

async function addOne() {
  const word = form.value.word.trim()
  if (!word) return alert(t('sensitive.wordRequired'))
  saving.value = true
  try {
    await api.post('/api/v1/cms/sensitive-words', {
      word, level: form.value.level, scope: form.value.scope,
    })
    form.value.word = ''
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('sensitive.saveFailed'))
  } finally {
    saving.value = false
  }
}

async function remove(w: Word) {
  if (!window.confirm(t('sensitive.deleteConfirm', { word: w.word }))) return
  try {
    await api.delete(`/api/v1/cms/sensitive-words/${w.id}`)
    await load()
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('sensitive.saveFailed'))
  }
}

async function runCheck() {
  if (!checkText.value.trim()) return
  checking.value = true
  try {
    const { data } = await api.post('/api/v1/cms/sensitive-words/check', { text: checkText.value })
    checkResult.value = data
  } catch (e: any) {
    alert(e?.response?.data?.detail || t('sensitive.checkFailed'))
  } finally {
    checking.value = false
  }
}

onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-2xl font-semibold tracking-tight">{{ t('sensitive.title') }}</h1>
        <p class="text-ink-500">{{ t('sensitive.subtitle') }}</p>
      </div>
      <button class="btn-ghost" :disabled="loading" @click="load">{{ t('sensitive.refresh') }}</button>
    </div>

    <!-- 录入 -->
    <div class="card p-4 mb-4">
      <div class="grid grid-cols-1 md:grid-cols-4 gap-3 items-end">
        <div class="md:col-span-2">
          <label class="block text-sm font-medium mb-1">{{ t('sensitive.word') }}</label>
          <input
            v-model="form.word"
            class="input"
            maxlength="120"
            :placeholder="t('sensitive.wordPlaceholder')"
            @keyup.enter="addOne"
          />
        </div>
        <div>
          <label class="block text-sm font-medium mb-1">{{ t('sensitive.level') }}</label>
          <select v-model="form.level" class="input">
            <option value="warn">{{ t('sensitive.levelWarn') }}</option>
            <option value="block">{{ t('sensitive.levelBlock') }}</option>
          </select>
        </div>
        <div>
          <label class="block text-sm font-medium mb-1">{{ t('sensitive.scope') }}</label>
          <select v-model="form.scope" class="input">
            <option value="site">{{ t('sensitive.scopeSite') }}</option>
            <option value="global">{{ t('sensitive.scopeGlobal') }}</option>
          </select>
        </div>
      </div>
      <div class="flex items-center gap-2 mt-3">
        <button class="btn-primary" :disabled="saving" @click="addOne">{{ t('sensitive.add') }}</button>
        <span class="text-xs text-ink-400">{{ t('sensitive.levelHint') }}</span>
      </div>

      <div class="mt-4 pt-4 border-t">
        <label class="block text-sm font-medium mb-1">{{ t('sensitive.batchTitle') }}</label>
        <textarea
          v-model="draft"
          class="input font-mono text-sm"
          rows="4"
          :placeholder="t('sensitive.batchPlaceholder')"
        ></textarea>
        <div class="flex items-center gap-2 mt-2">
          <button class="btn-ghost" :disabled="saving || !draft.trim()" @click="addBatch">
            {{ saving ? t('sensitive.saving') : t('sensitive.batchAdd') }}
          </button>
          <span class="text-xs text-ink-400">{{ t('sensitive.batchHint', { scope: form.scope === 'global' ? t('sensitive.scopeGlobal') : t('sensitive.scopeSite') }) }}</span>
        </div>
      </div>
    </div>

    <!-- 预检 -->
    <div class="card p-4 mb-4">
      <h2 class="font-semibold mb-2">{{ t('sensitive.checkTitle') }}</h2>
      <textarea
        v-model="checkText"
        class="input text-sm"
        rows="3"
        :placeholder="t('sensitive.checkPlaceholder')"
      ></textarea>
      <div class="flex items-center gap-3 mt-2">
        <button class="btn-ghost" :disabled="checking || !checkText.trim()" @click="runCheck">
          {{ checking ? t('sensitive.checking') : t('sensitive.checkRun') }}
        </button>
        <span v-if="checkResult" class="text-sm">
          <span v-if="checkResult.blocked" class="text-red-600 font-medium">
            {{ t('sensitive.checkBlocked') }}
          </span>
          <span v-else-if="checkResult.hits.length" class="text-amber-600">
            {{ t('sensitive.checkWarned', { n: checkResult.hits.length }) }}
          </span>
          <span v-else class="text-green-600">{{ t('sensitive.checkClean') }}</span>
        </span>
      </div>
      <div v-if="checkResult && checkResult.hits.length" class="flex flex-wrap gap-1.5 mt-2">
        <span
          v-for="(h, i) in checkResult.hits"
          :key="i"
          class="text-xs px-2 py-0.5 rounded"
          :class="h.level === 'block' ? 'bg-red-50 text-red-700' : 'bg-amber-50 text-amber-700'"
        >
          {{ h.word }} · {{ h.level === 'block' ? t('sensitive.levelBlock') : t('sensitive.levelWarn') }}
          <template v-if="h.scope === 'global'"> · {{ t('sensitive.scopeGlobal') }}</template>
        </span>
      </div>
    </div>

    <!-- 词表 -->
    <div class="card overflow-hidden">
      <div class="flex items-center gap-2 p-3 border-b">
        <input v-model="search" class="input text-sm max-w-xs" :placeholder="t('sensitive.searchPlaceholder')" />
        <div class="flex gap-1 ml-auto">
          <button
            v-for="f in (['all', 'block', 'warn', 'global'] as const)"
            :key="f"
            class="px-2.5 py-1 rounded-lg text-xs border"
            :class="filter === f ? 'bg-ink-900 text-white border-ink-900' : 'bg-white text-ink-600 border-ink-200 hover:bg-ink-50'"
            @click="filter = f"
          >
            {{ t(`sensitive.filter_${f}`) }}
            <span v-if="f === 'block'">({{ blockCount }})</span>
            <span v-else-if="f === 'warn'">({{ warnCount }})</span>
            <span v-else-if="f === 'all'">({{ items.length }})</span>
          </button>
        </div>
      </div>
      <div v-if="loading" class="p-6 text-ink-500">{{ t('sensitive.loading') }}</div>
      <table v-else class="w-full text-sm">
        <thead>
          <tr class="text-left text-ink-400 border-b">
            <th class="p-3">{{ t('sensitive.colWord') }}</th>
            <th class="p-3">{{ t('sensitive.colLevel') }}</th>
            <th class="p-3">{{ t('sensitive.colScope') }}</th>
            <th class="p-3 text-right">{{ t('sensitive.colActions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="w in visible" :key="w.id" class="border-b last:border-0">
            <td class="p-3 font-medium">{{ w.word }}</td>
            <td class="p-3">
              <span
                class="text-xs px-1.5 py-0.5 rounded"
                :class="w.level === 'block' ? 'bg-red-50 text-red-700' : 'bg-amber-50 text-amber-700'"
              >
                {{ w.level === 'block' ? t('sensitive.levelBlock') : t('sensitive.levelWarn') }}
              </span>
            </td>
            <td class="p-3 text-ink-500">
              {{ w.scope === 'global' ? t('sensitive.scopeGlobal') : t('sensitive.scopeSite') }}
            </td>
            <td class="p-3 text-right">
              <button class="btn-ghost text-sm text-red-600" @click="remove(w)">{{ t('sensitive.delete') }}</button>
            </td>
          </tr>
          <tr v-if="!visible.length">
            <td colspan="4" class="p-6 text-center text-ink-400">{{ t('sensitive.empty') }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
