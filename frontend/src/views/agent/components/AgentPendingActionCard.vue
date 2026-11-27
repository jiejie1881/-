<script setup lang="ts">
import { computed, ref } from 'vue'
import { getDispatchPlan } from '@/api/dispatch-plans'
import type { DispatchPlanDetail } from '@/types/dispatch-plan'

import type { AgentPendingAction } from '@/types/agent'

const props = defineProps<{
  action: AgentPendingAction
  loading: boolean
  canOperate: boolean
}>()

defineEmits<{
  confirm: [action: AgentPendingAction]
  cancel: [action: AgentPendingAction]
  requestPublish: [planId: number]
}>()

const labels: Record<string, string> = {
  move_delivery_demand: '移动配送需求',
  cancel_dispatch_plan: '取消派车方案',
  propose_create_delivery_demand: '创建配送需求',
  create_delivery_demands: '批量创建配送需求',
  generate_dispatch_draft: '派车草稿',
  publish_dispatch_plan: '正式发布派车方案',
}

const statusType = computed(() => ({
  PENDING: 'warning', EXECUTED: 'success', CANCELLED: 'info', EXPIRED: 'info', FAILED: 'danger', CONFIRMED: 'primary',
}[props.action.status] as 'warning' | 'success' | 'info' | 'danger' | 'primary'))

// This fingerprint is an internal consistency check, not a business field or
// an authorization decision. The backend still validates it on confirmation.
const displayData = computed(() => Object.fromEntries(
  Object.entries(props.action.display_data).filter(([key]) => !['approval_fingerprint', 'business_result'].includes(key)),
))

const result = computed(() => props.action.display_data.business_result as Record<string, unknown> | undefined)
const planId = computed(() => typeof result.value?.plan_id === 'number' ? result.value.plan_id : null)
const demandIds = computed(() => {
  const data = result.value
  if (Array.isArray(data?.delivery_demand_ids)) return data.delivery_demand_ids.filter(id => typeof id === 'number')
  return typeof data?.delivery_demand_id === 'number' ? [data.delivery_demand_id] : []
})
const statusLabels = {
  PENDING: '待确认', EXECUTED: '已提交', CANCELLED: '已取消',
  EXPIRED: '已过期', FAILED: '失败', CONFIRMED: '已确认',
}

const progress = ref<DispatchPlanDetail | null>(null)
const loadingProgress = ref(false)
const progressError = ref('')
const stopLabels = { PENDING: '待配送', ARRIVED: '已到店', SIGNED: '已签收', FAILED: '配送异常' }

async function loadProgress() {
  const id = planId.value
  if (id === null || loadingProgress.value) return
  loadingProgress.value = true
  progressError.value = ''
  try {
    const { data } = await getDispatchPlan(id)
    if (planId.value === id) progress.value = data
  } catch {
    progressError.value = '暂时无法读取配送进度'
  } finally {
    loadingProgress.value = false
  }
}

function displayValue(value: unknown) {
  return value === null || value === undefined ? '-' : String(value)
}
</script>

<template>
  <el-card class="action-card" shadow="never" :class="{ 'is-high-risk': action.risk_level === 'HIGH' }">
    <template #header>
      <div class="action-card__header">
        <strong>{{ labels[action.tool_name] ?? action.tool_name }}</strong>
        <el-tag :type="statusType" effect="dark">{{ statusLabels[action.status] }}</el-tag>
      </div>
    </template>
    <p class="action-card__summary">{{ action.summary }}</p>
    <dl>
      <template v-for="(value, key) in displayData" :key="key">
        <dt>{{ key }}</dt>
        <dd v-if="Array.isArray(value)">
          <details v-if="value.length"><summary>展开 {{ value.length }} 项</summary>
            <ul><li v-for="(item, index) in value" :key="index">{{ displayValue(item) }}</li></ul>
          </details>
          <span v-else>无</span>
        </dd>
        <dd v-else>{{ displayValue(value) }}</dd>
      </template>
    </dl>
    <div v-if="action.status === 'EXECUTED' && (planId || demandIds.length)" class="action-card__result">
      <template v-if="demandIds.length">
        <p>已创建需求 {{ demandIds.map(id => `#${id}`).join('、') }}</p>
        <router-link :to="{ name: 'delivery-demands' }">查看需求列表</router-link>
      </template>
      <template v-if="planId">
        <p>方案 #{{ planId }} · {{ action.tool_name === 'publish_dispatch_plan' ? '已发布' : '草稿已保存' }}</p>
        <router-link :to="{ name: 'dispatch-plan-detail', params: { planId } }">
          {{ action.tool_name === 'publish_dispatch_plan' ? '查看配送与签收进度' : '查看方案与路线' }}
        </router-link>
        <el-button v-if="action.tool_name === 'generate_dispatch_draft' && canOperate" text
          @click="$emit('requestPublish', planId)">申请发布</el-button>
        <template v-if="action.tool_name === 'publish_dispatch_plan'">
          <el-button text :loading="loadingProgress" @click="loadProgress">
            {{ progress ? '刷新签收结果' : '查看签收结果' }}
          </el-button>
          <p v-if="progressError" role="status">{{ progressError }}</p>
          <div v-if="progress" class="task-progress">
            <article v-for="task in progress.orders" :key="task.id">
              <strong>任务 #{{ task.id }} · {{ task.route.name }} · {{ task.driver_name || '司机 #' + task.actual_driver_id }}</strong>
              <ul>
                <li v-for="stop in task.details" :key="stop.id">
                  {{ stop.store_name }} · {{ stopLabels[stop.delivery_status] }} · {{ stop.proofs.length }} 张回单
                  <span v-if="stop.signed_at"> · {{ new Date(stop.signed_at).toLocaleString() }}</span>
                </li>
              </ul>
            </article>
          </div>
        </template>
      </template>
    </div>
    <el-alert v-if="action.status === 'PENDING'"
      :title="action.risk_message"
      :type="action.risk_level === 'HIGH' ? 'error' : 'warning'"
      :closable="false"
      show-icon
    />
    <div v-if="action.status === 'PENDING'" class="action-card__actions">
      <el-button :disabled="loading || !canOperate" @click="$emit('cancel', action)">取消</el-button>
      <el-button type="primary" :loading="loading" :disabled="!canOperate" @click="$emit('confirm', action)">
        确认执行
      </el-button>
    </div>
  </el-card>
</template>

<style scoped>
.action-card { margin: 0 0 16px; border-color: #e6a23c; }
.action-card.is-high-risk { border-color: #f56c6c; }
.action-card__header { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.action-card__summary { margin: 0 0 14px; color: #243b5a; font-weight: 600; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: 7px 14px; margin: 0 0 14px; font-size: 13px; }
dt { color: #8993a4; }
.task-progress article { margin: 8px 0; padding: 10px 12px; background: #f4f7fb; border-radius: 8px; }
.task-progress ul { margin: 4px 0 0; padding-left: 20px; }
dd ul { margin: 4px 0; padding-left: 17px; }
.action-card__result p { margin: 0 0 6px; font-weight: 650; }
dd { margin: 0; color: #344563; overflow-wrap: anywhere; }
.action-card__actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 14px; }
</style>
