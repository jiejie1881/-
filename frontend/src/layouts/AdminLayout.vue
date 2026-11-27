<script setup lang="ts">
import { storeToRefs } from 'pinia'
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import AppHeader from '@/layouts/components/AppHeader.vue'
import AppSidebar from '@/layouts/components/AppSidebar.vue'
import { useAppStore } from '@/stores/app'

const appStore = useAppStore()
const { sidebarCollapsed } = storeToRefs(appStore)
const route = useRoute()
const compactNavigation = computed(() => route.name === 'agent-chat')
const mobileNavigationOpen = ref(false)
watch(() => route.path, () => { mobileNavigationOpen.value = false })
</script>

<template>
  <div class="admin-layout" :class="{ 'has-compact-navigation': compactNavigation }"
    @keydown.esc="mobileNavigationOpen = false">
    <button
      v-if="mobileNavigationOpen"
      class="navigation-backdrop"
      type="button"
      aria-label="关闭侧边栏"
      @click="mobileNavigationOpen = false"
    />
    <AppSidebar
      id="admin-navigation"
      :expanded="mobileNavigationOpen"
      :class="{ 'mobile-navigation-open': mobileNavigationOpen }"
    />
    <div class="admin-layout__body" :class="{ 'is-collapsed': sidebarCollapsed }">
      <AppHeader
        :compact-navigation="compactNavigation"
        :mobile-navigation-open="mobileNavigationOpen"
        @toggle-mobile-navigation="mobileNavigationOpen = !mobileNavigationOpen"
      />
      <main class="admin-layout__main">
        <RouterView v-slot="{ Component }">
          <Transition name="page-fade" mode="out-in">
            <component :is="Component" />
          </Transition>
        </RouterView>
      </main>
    </div>
  </div>
</template>

<style scoped>
.admin-layout {
  min-height: 100vh;
  background: #f4f7fb;
}

.admin-layout:not(.has-compact-navigation) { min-width: 1180px; }
.navigation-backdrop { display: none; }

.admin-layout__body {
  min-height: 100vh;
  margin-left: 232px;
  transition: margin-left 0.2s ease;
}

.admin-layout__body.is-collapsed {
  margin-left: 72px;
}

.admin-layout__main {
  min-width: 0;
  padding: 24px;
}

@media (max-width: 900px) {
  .has-compact-navigation .admin-layout__body { margin-left: 0; }
  .has-compact-navigation .admin-layout__main { padding: 12px; }
  .has-compact-navigation .app-sidebar { visibility: hidden; transform: translateX(-100%); }
  .has-compact-navigation .app-sidebar.mobile-navigation-open {
    visibility: visible;
    transform: translateX(0);
  }
  .has-compact-navigation .navigation-backdrop {
    position: fixed;
    z-index: 25;
    inset: 0;
    display: block;
    width: 100%;
    border: 0;
    background: rgb(13 28 51 / 40%);
  }
}

.page-fade-enter-active,
.page-fade-leave-active {
  transition: opacity 0.15s ease;
}

.page-fade-enter-from,
.page-fade-leave-to {
  opacity: 0;
}
</style>
