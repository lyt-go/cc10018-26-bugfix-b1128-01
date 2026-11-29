<template>
  <section class="page" data-module="pipeline">
    <header class="page-head">
      <div>
        <h2>跨模块数据流分析</h2>
        <p class="page-desc">
          按站号核实站点归属：站点观测与低氧样本只取本站，赤潮与海域证据独立关联，回执可回查。
        </p>
      </div>
    </header>

    <form class="filter-bar" @submit.prevent="runAnalysis">
      <label class="filter-item">
        <span>监测站点（站号或站名）</span>
        <input v-model="station" data-testid="pipeline-station" placeholder="如：BH-001 / 黄海监测站" style="min-width:300px" />
      </label>
      <button class="btn primary" data-testid="pipeline-analyze" type="submit" :disabled="loading">
        {{ loading ? '分析中…' : '执行跨模块分析' }}
      </button>
    </form>

    <div v-if="errorMessage" class="error-banner" data-testid="pipeline-error">{{ errorMessage }}</div>

    <template v-if="result">
      <div class="stat-row">
        <article class="stat-card" data-testid="pipeline-severity">
          <span class="stat-label">综合判定</span>
          <strong class="stat-value" :class="severityClass">{{ result.summary_severity }}</strong>
        </article>
        <article class="stat-card" data-testid="pipeline-alerts">
          <span class="stat-label">告警数</span>
          <strong class="stat-value">{{ result.alert_count }}</strong>
        </article>
        <article class="stat-card" data-testid="pipeline-low-oxygen">
          <span class="stat-label">本站低氧样本</span>
          <strong class="stat-value">{{ result.low_oxygen?.count ?? 0 }}</strong>
        </article>
        <article class="stat-card" data-testid="pipeline-receipt">
          <span class="stat-label">站点分析回执</span>
          <strong class="stat-value small">{{ result.receipt_id }}</strong>
        </article>
      </div>

      <div class="attribution-panel" data-testid="pipeline-attribution">
        <div>
          <span class="attr-label">归属站点</span>
          <strong data-testid="pipeline-station-code">{{ result.station_resolution?.station?.code || '—' }}</strong>
          <span>{{ result.station_resolution?.station?.name || '未识别' }}</span>
        </div>
        <div>
          <span class="attr-label">解析依据</span>
          <strong>{{ result.station_resolution?.matched_by || result.station_resolution?.status }}</strong>
        </div>
        <div>
          <span class="attr-label">所属海域 / 辖区</span>
          <strong>{{ result.sea_area || '—' }} / {{ result.station_resolution?.station?.jurisdiction || '—' }}</strong>
        </div>
        <div>
          <span class="attr-label">本站观测 / 全海域赤潮证据</span>
          <strong>{{ result.attribution?.observation_count ?? 0 }} / {{ result.attribution?.red_tide_evidence_count ?? 0 }}</strong>
        </div>
      </div>

      <ul v-if="result.warnings?.length" class="warning-list" data-testid="pipeline-warnings">
        <li v-for="(warning, idx) in result.warnings" :key="idx">{{ warning }}</li>
      </ul>

      <section v-if="result.pending_review?.length" class="sub-section" data-testid="pipeline-pending-review">
        <h3>简称待核记录（未归属任何单一站点）</h3>
        <table class="data-table">
          <thead><tr><th>模块</th><th>记录</th><th>站名字段值</th><th>原因</th><th>候选站点</th></tr></thead>
          <tbody>
            <tr v-for="item in result.pending_review" :key="`${item.module}-${item.record_id}`">
              <td>{{ item.module_name }}</td>
              <td>{{ item.record_id }}</td>
              <td>{{ item.station_value }}</td>
              <td>{{ item.reason }}</td>
              <td>{{ item.candidates.map((c: any) => `${c.code} ${c.name}`).join('；') }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section v-if="result.low_oxygen?.samples?.length" class="sub-section" data-testid="pipeline-low-oxygen-samples">
        <h3>低氧计数与样本（同一已核实站点范围）</h3>
        <table class="data-table">
          <thead><tr><th>水质记录</th><th>站号</th><th>站点</th><th>溶解氧</th><th>监测时间</th></tr></thead>
          <tbody>
            <tr v-for="sample in result.low_oxygen.samples" :key="sample.record_id">
              <td>{{ sample.record_id }}</td>
              <td>{{ sample.station_code }}</td>
              <td>{{ sample.station_name }}</td>
              <td>{{ sample['溶解氧'] }}</td>
              <td>{{ sample['监测时间'] }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section v-if="result.red_tide_evidence?.length" class="sub-section" data-testid="pipeline-red-tide">
        <h3>赤潮证据（按事件范围/所属海域独立关联）</h3>
        <div v-for="item in result.red_tide_evidence" :key="item.event_id" class="evidence-card">
          <div class="evidence-head">
            <strong>事件 {{ item.event_id }} · {{ item.event_snapshot?.['发生海域'] }}</strong>
            <span class="chain-badge" :class="item.association === 'event_coverage' ? 'badge-ok' : 'badge-danger'">
              {{ item.association === 'event_coverage' ? '事件覆盖本站' : '全海域关联' }}
            </span>
          </div>
          <div class="evidence-body">
            优势藻种 {{ item.species }}，藻密度 {{ item.density }}，分析时覆盖站号
            {{ (item.scope_codes_at_analysis || []).join('、') }}
          </div>
          <button class="btn" type="button" :data-testid="`open-red-tide-${item.event_id}`" @click="openRedTide(item.event_id)">
            打开赤潮详情 / 发起现场复查
          </button>
        </div>
      </section>

      <div v-if="result.alerts?.length" class="alerts-section">
        <h3>数据流告警</h3>
        <ul data-testid="pipeline-alert-list">
          <li v-for="(alert, idx) in result.alerts" :key="idx" class="alert-item">{{ alert }}</li>
        </ul>
      </div>

      <div v-if="result.chain?.length" class="chain-section">
        <h3>分析链路</h3>
        <div class="chain-list">
          <div
            v-for="(node, idx) in result.chain"
            :key="`${node.module}-${node.record_id}-${idx}`"
            class="chain-node"
            :data-testid="`chain-node-${node.module}`"
            :class="{ 'has-issues': node.issues && node.issues.length }"
          >
            <div class="chain-node-header">
              <span class="chain-module">
                {{ node.name }}
                <em class="scope-tag">{{ node.scope === 'station' ? '本站观测' : '海域证据' }}</em>
              </span>
              <span class="chain-status">{{ node.status }}</span>
            </div>
            <div class="chain-node-data" v-if="node.data">
              <span v-for="(value, key) in node.data" :key="key" class="data-item">
                <em>{{ key }}:</em> {{ value }}
              </span>
            </div>
            <div v-if="node.eutrophication_risk" class="chain-badge" :class="node.eutrophication_risk === '高' ? 'badge-danger' : 'badge-ok'">
              富营养化风险: {{ node.eutrophication_risk }}
            </div>
            <div v-if="node.active" class="chain-badge badge-danger">赤潮活跃中</div>
            <div v-if="node.issues && node.issues.length" class="chain-issues">
              <span v-for="(issue, i) in node.issues" :key="i" class="issue-tag">{{ issue }}</span>
            </div>
          </div>
        </div>
      </div>
    </template>

    <section v-if="redTide" class="red-tide-detail" data-testid="red-tide-detail">
      <header class="detail-head">
        <h3>赤潮详情 · 事件 {{ redTide.event_id }}</h3>
        <button class="btn ghost" type="button" @click="closeRedTide">关闭</button>
      </header>

      <div class="detail-grid">
        <div>
          <span class="attr-label">原事件（分析时）</span>
          <strong>{{ redTide.event_at_analysis?.event_snapshot?.['发生海域'] || '—' }}</strong>
          <p class="detail-note">
            {{ redTide.event_at_analysis?.species }} · 分析时覆盖站号
            {{ (redTide.event_at_analysis?.scope_codes_at_analysis || []).join('、') || '—' }}
            · 当时海域 {{ redTide.receipt?.sea_area_at_analysis || '—' }}
          </p>
        </div>
        <div>
          <span class="attr-label">当前事件范围</span>
          <strong>{{ redTide.sea_area_now }}</strong>
          <p class="detail-note">
            覆盖站号 {{ (redTide.scope_now?.station_codes || []).join('、') || '—' }}
            · 实际辖区 {{ redTide.scope_now?.actual_jurisdiction || '—' }}
            · 版本 {{ redTide.scope_now?.version }}
          </p>
        </div>
        <div>
          <span class="attr-label">本次复查受理状态</span>
          <strong :data-testid="'red-tide-acceptance-state'">{{ redTide.acceptance_state }}</strong>
          <p class="detail-note">{{ redTide.active_recheck?.message || '尚无有效受理' }}</p>
        </div>
      </div>

      <form class="analysis-form" @submit.prevent="submitRecheck">
        <label>
          <span>发起人</span>
          <input v-model="recheckForm.actor" data-testid="recheck-actor" />
        </label>
        <label>
          <span>申请辖区</span>
          <input v-model="recheckForm.jurisdiction" data-testid="recheck-jurisdiction" />
        </label>
        <label>
          <span>备注</span>
          <input v-model="recheckForm.note" data-testid="recheck-note" placeholder="现场复查说明" />
        </label>
        <button class="btn primary" type="submit" data-testid="recheck-submit" :disabled="recheckSubmitting">
          {{ recheckSubmitting ? '提交中…' : '发起本次现场复查' }}
        </button>
      </form>
      <p v-if="recheckMessage" class="ok-text" data-testid="recheck-message">{{ recheckMessage }}</p>

      <form class="analysis-form" @submit.prevent="acceptRecheck(null)">
        <label>
          <span>办理辖区（受理/交接）</span>
          <input v-model="handleForm.jurisdiction" data-testid="recheck-handle-jurisdiction" />
        </label>
        <label>
          <span>办理人</span>
          <input v-model="handleForm.actor" data-testid="recheck-handle-actor" />
        </label>
        <button class="btn" type="submit" data-testid="recheck-accept-default">受理待办申请</button>
        <span class="detail-note">
          当前事件实际辖区：{{ redTide.scope_now?.actual_jurisdiction || '—' }}
        </span>
      </form>

      <table v-if="redTide.rechecks?.length" class="data-table">
        <thead>
          <tr><th>申请</th><th>状态</th><th>发起站号</th><th>申请辖区</th><th>受理辖区</th><th>结论</th><th>操作</th></tr>
        </thead>
        <tbody>
          <tr v-for="item in redTide.rechecks" :key="item.recheck_id" :data-testid="`recheck-row-${item.recheck_id}`">
            <td>{{ item.recheck_id }}</td>
            <td>{{ item.status }}</td>
            <td>{{ item.station_code }}</td>
            <td>{{ item.jurisdiction_at_request }}</td>
            <td>{{ item.handling_jurisdiction }}</td>
            <td>{{ item.message }}</td>
            <td class="row-actions">
              <button
                class="link"
                type="button"
                :data-testid="`recheck-accept-${item.recheck_id}`"
                @click="acceptRecheck(item)"
              >受理</button>
              <button
                v-if="item.status === 'accepted' || item.status === 'handover'"
                class="link"
                type="button"
                :data-testid="`recheck-handover-${item.recheck_id}`"
                @click="handoverRecheck(item)"
              >交接</button>
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <div class="deps-section" v-if="deps">
      <h3>跨模块依赖关系</h3>
      <table class="data-table">
        <thead><tr><th>源模块</th><th>目标模块</th><th>数据关系</th><th>关联字段</th></tr></thead>
        <tbody>
          <tr v-for="(dep, idx) in deps.dependencies" :key="idx" :data-testid="`dep-${idx}`">
            <td>{{ getModuleName(dep.source) }}</td>
            <td>{{ getModuleName(dep.target) }}</td>
            <td>{{ dep.relation }}</td>
            <td>{{ dep.artifact }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { fetchJson } from '@/api/client'
import { moduleMeta } from '@/data/modules'

const station = ref('黄海监测站')
const loading = ref(false)
const errorMessage = ref('')
const result = ref<any>(null)
const deps = ref<any>(null)
const redTide = ref<any>(null)
const recheckSubmitting = ref(false)
const recheckMessage = ref('')
const recheckForm = ref({ actor: '值班员', jurisdiction: '', note: '' })
const handleForm = ref({ actor: '值班员', jurisdiction: '' })

const severityClass = computed(() => {
  const s = result.value?.summary_severity
  if (s === '严重') return 'text-danger'
  if (s === '关注') return 'text-warning'
  return 'text-ok'
})

function getModuleName(key: string): string {
  try {
    return moduleMeta(key).name
  } catch {
    return key
  }
}

async function runAnalysis() {
  loading.value = true
  errorMessage.value = ''
  result.value = null
  redTide.value = null
  try {
    result.value = await fetchJson<any>(
      `/api/pipeline/analysis-chain?station=${encodeURIComponent(station.value)}`,
    )
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '跨模块分析失败'
  } finally {
    loading.value = false
  }
}

async function openRedTide(eventId: number) {
  if (!result.value?.receipt_id) return
  recheckMessage.value = ''
  recheckForm.value = {
    actor: '值班员',
    jurisdiction: result.value.station_resolution?.station?.jurisdiction ?? '',
    note: '',
  }
  handleForm.value = {
    actor: '值班员',
    jurisdiction: redTide.value?.scope_now?.actual_jurisdiction ?? '',
  }
  try {
    redTide.value = await fetchJson<any>(
      `/api/pipeline/red-tide/${eventId}?receipt_id=${encodeURIComponent(result.value.receipt_id)}`,
    )
    handleForm.value = {
      actor: '值班员',
      jurisdiction: redTide.value.scope_now?.actual_jurisdiction ?? '',
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '赤潮详情读取失败'
  }
}

function closeRedTide() {
  redTide.value = null
  recheckMessage.value = ''
  recheckForm.value = { actor: '值班员', jurisdiction: '', note: '' }
  handleForm.value = { actor: '值班员', jurisdiction: '' }
}

async function acceptRecheck(item: any | null) {
  if (!redTide.value) return
  const recheckId = item?.recheck_id
    ?? redTide.value.rechecks?.find((x: any) => x.status === 'pending' || x.status === 'reassigned')?.recheck_id
  if (!recheckId) {
    recheckMessage.value = '没有可办理的现场复查申请'
    return
  }
  try {
    const response = await fetchJson<any>(`/api/pipeline/rechecks/${recheckId}/accept`, {
      method: 'POST',
      body: JSON.stringify({
        jurisdiction: handleForm.value.jurisdiction,
        actor: handleForm.value.actor,
      }),
    })
    const notice = `${response.recheck_id}：${response.message}`
    await reloadRedTide()
    recheckMessage.value = notice
    return
  } catch (error) {
    recheckMessage.value = error instanceof Error ? error.message : '受理失败'
  }
  await reloadRedTide()
}

async function handoverRecheck(item: any) {
  if (!redTide.value) return
  try {
    const response = await fetchJson<any>(`/api/pipeline/rechecks/${item.recheck_id}/handover`, {
      method: 'POST',
      body: JSON.stringify({
        to_jurisdiction: handleForm.value.jurisdiction,
        actor: handleForm.value.actor,
      }),
    })
    const notice = `${response.recheck_id}：${response.message}`
    await reloadRedTide()
    recheckMessage.value = notice
    return
  } catch (error) {
    recheckMessage.value = error instanceof Error ? error.message : '交接失败'
  }
  await reloadRedTide()
}

async function reloadRedTide() {
  if (!redTide.value) return
  const eventId = redTide.value.event_id
  const handleActor = handleForm.value.actor
  const requestActor = recheckForm.value.actor
  const notice = recheckMessage.value
  await openRedTide(eventId)
  handleForm.value.actor = handleActor
  recheckForm.value.actor = requestActor
  recheckMessage.value = notice
}

async function submitRecheck() {
  if (!redTide.value) return
  recheckSubmitting.value = true
  recheckMessage.value = ''
  try {
    const response = await fetchJson<any>(`/api/pipeline/red-tide/${redTide.value.event_id}/rechecks`, {
      method: 'POST',
      body: JSON.stringify({
        report_id: result.value?.receipt_id,
        station: result.value?.station_resolution?.station?.code,
        actor: recheckForm.value.actor,
        jurisdiction: recheckForm.value.jurisdiction,
        note: recheckForm.value.note,
      }),
    })
    const notice = `已登记复查申请 ${response.recheck_id}：${response.message}`
    await reloadRedTide()
    recheckMessage.value = notice
  } catch (error) {
    recheckMessage.value = error instanceof Error ? error.message : '现场复查发起失败'
  } finally {
    recheckSubmitting.value = false
  }
}

async function loadDeps() {
  try {
    deps.value = await fetchJson<any>('/api/pipeline/module-dependencies')
  } catch {
    // silently ignore
  }
}

onMounted(() => {
  loadDeps()
  runAnalysis()
})
</script>

<style scoped>
.alerts-section { margin-top: 1.5rem; }
.alerts-section h3 { margin-bottom: 0.5rem; color: #c0392b; }
.alert-item { padding: 0.25rem 0; color: #c0392b; }
.stat-value.small { font-size: 15px; }
.attribution-panel {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px;
  background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 12px; margin-bottom: 12px;
}
.attribution-panel > div { display: flex; flex-direction: column; gap: 2px; font-size: 13px; }
.attr-label { color: var(--muted); font-size: 12px; }
.warning-list { background: #fff8e6; border: 1px solid #f0c36d; border-radius: 6px; padding: 8px 8px 8px 24px; font-size: 13px; }
.sub-section { margin-top: 1.25rem; }
.sub-section h3 { margin-bottom: 0.5rem; }
.evidence-card { background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin-bottom: 8px; }
.evidence-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px; }
.evidence-body { font-size: 13px; color: var(--muted); margin-bottom: 8px; }
.chain-section { margin-top: 1.5rem; }
.chain-section h3 { margin-bottom: 0.75rem; }
.chain-list { display: flex; flex-direction: column; gap: 8px; }
.chain-node { padding: 0.75rem; background: #fff; border: 1px solid var(--border); border-radius: 6px; }
.chain-node.has-issues { border-color: #c0392b; }
.chain-node-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 0.5rem; }
.chain-module { font-weight: 600; }
.scope-tag { font-style: normal; font-weight: 400; font-size: 11px; color: var(--muted); margin-left: 6px; }
.chain-status { font-size: 0.85rem; color: var(--muted); }
.chain-node-data { display: flex; flex-wrap: wrap; gap: 0.5rem; margin-bottom: 0.25rem; }
.data-item { font-size: 0.85rem; }
.data-item em { font-style: normal; color: var(--muted); }
.chain-badge { display: inline-block; padding: 0.15rem 0.5rem; border-radius: 4px; font-size: 0.8rem; margin-bottom: 0.25rem; }
.badge-danger { background: #fde8e8; color: #c0392b; }
.badge-ok { background: #e8f5e9; color: #2e7d32; }
.chain-issues { margin-top: 0.25rem; }
.issue-tag { display: inline-block; background: #fef3e2; color: #e67e22; padding: 0.1rem 0.4rem; border-radius: 3px; font-size: 0.8rem; margin-right: 0.25rem; }
.text-danger { color: #c0392b; }
.text-warning { color: #e67e22; }
.text-ok { color: #2e7d32; }
.error-banner { padding: 0.75rem; background: #fde8e8; color: #c0392b; border-radius: 6px; margin-top: 0.75rem; }
.ok-text { color: #2e7d32; font-size: 13px; }
.deps-section { margin-top: 2rem; }
.deps-section h3 { margin-bottom: 0.75rem; }
.red-tide-detail { margin-top: 1.5rem; background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 14px; }
.detail-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }
.detail-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-bottom: 12px; }
.detail-grid > div { display: flex; flex-direction: column; gap: 2px; font-size: 13px; }
.detail-note { margin: 0; color: var(--muted); font-size: 12px; }
</style>
