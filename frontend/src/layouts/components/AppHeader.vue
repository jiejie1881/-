<script setup lang="ts">
import { ArrowRight, Expand, Fold, Key, SwitchButton } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'

import { useAppStore } from '@/stores/app'
import { useAuthStore } from '@/stores/auth'
import { useRouter } from 'vue-router'
import { changePassword } from '@/api/auth'
import ChangePasswordDialog from '@/layouts/components/ChangePasswordDialog.vue'

const route = useRoute()
const appStore = useAppStore()
const authStore = useAuthStore()
const router = useRouter()

const currentGroup = computed(() => String(route.meta.group || ''))
const currentTitle = computed(() => String(route.meta.title || ''))
defineProps<{ compactNavigation: boolean; mobileNavigationOpen: boolean }>()
const emit = defineEmits<{ toggleMobileNavigation: [] }>()
const passwordDialogVisible = ref(false)
const passwordSubmitting = ref(false)

function logout() {
  authStore.logout()
  router.replace({ name: 'login' })
}

async function submitPassword(currentPassword: string, newPassword: string) {
  passwordSubmitting.value = true
  try {
    await changePassword(currentPassword, newPassword)
    ElMessage.success('密码修改成功，请重新登录')
    passwordDialogVisible.value = false
    logout()
  } catch {
    // Axios interceptor displays the backend error.
  } finally {
    passwordSubmitting.value = false
  }
}
</script>

<template>
  <header class="app-header" :class="{ 'has-compact-navigation': compactNavigation }">
    <div class="app-header__left">
      <el-button
        class="collapse-button desktop-navigation-toggle"
        text
        :icon="appStore.sidebarCollapsed ? Expand : Fold"
        aria-label="切换侧边栏"
        @click="appStore.toggleSidebar"
      />
      <el-button
        v-if="compactNavigation"
        class="collapse-button mobile-navigation-toggle"
        text
        :icon="Expand"
        aria-label="打开侧边栏"
        aria-controls="admin-navigation"
        :aria-expanded="mobileNavigationOpen"
        @click="emit('toggleMobileNavigation')"
      />
      <el-breadcrumb :separator-icon="ArrowRight">
        <el-breadcrumb-item v-if="currentGroup">{{ currentGroup }}</el-breadcrumb-item>
        <el-breadcrumb-item>{{ currentTitle }}</el-breadcrumb-item>
      </el-breadcrumb>
    </div>
    <div class="app-header__right">
      <span class="environment-dot" />
      <span class="app-header__username">{{ authStore.user?.username }}</span>
      <el-tag size="small" effect="plain">{{ authStore.user?.role }}</el-tag>
      <el-button link :icon="Key" @click="passwordDialogVisible = true">修改密码</el-button>
      <el-button link type="danger" :icon="SwitchButton" @click="logout">退出</el-button>
    </div>
    <ChangePasswordDialog v-model="passwordDialogVisible" :submitting="passwordSubmitting" @submit="submitPassword" />
  </header>
</template>

<style scoped>
.app-header {
  position: sticky;
  top: 0;
  z-index: 20;
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 64px;
  padding: 0 24px 0 12px;
  background: rgba(255, 255, 255, 0.96);
  border-bottom: 1px solid #e8edf4;
  backdrop-filter: blur(10px);
}

.app-header__left,
.app-header__right {
  display: flex;
  align-items: center;
}

.app-header__left {
  gap: 12px;
}

.app-header__right {
  gap: 8px;
  color: #5f6b7a;
  font-size: 14px;
}

.collapse-button {
  width: 40px;
  height: 40px;
  font-size: 20px;
}

.mobile-navigation-toggle { display: none; }

.environment-dot {
  width: 8px;
  height: 8px;
  background: #22a06b;
  border-radius: 50%;
  box-shadow: 0 0 0 4px rgba(34, 160, 107, 0.12);
}

@media (max-width: 900px) {
  .has-compact-navigation { padding: 0 12px; }
  .has-compact-navigation .desktop-navigation-toggle { display: none; }
  .has-compact-navigation .mobile-navigation-toggle { display: inline-flex; margin-left: 0; }
}

@media (max-width: 600px) {
  .has-compact-navigation .el-breadcrumb,
  .has-compact-navigation .environment-dot { display: none; }
  .has-compact-navigation .app-header__right { min-width: 0; gap: 6px; }
  .has-compact-navigation .app-header__right .el-button + .el-button { margin-left: 0; }
  .has-compact-navigation .app-header__username {
    max-width: 74px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}
</style>
