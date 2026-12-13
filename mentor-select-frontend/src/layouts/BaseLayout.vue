<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Close, Menu } from '@element-plus/icons-vue'
import { useSystemStateStore } from '@/stores/systemState'

const systemStateStore = useSystemStateStore()
const route = useRoute()
const headerElement = ref<HTMLElement | null>(null)
const isMobileNavOpen = ref(false)
const isMobileViewport = ref(false)
const headerHeight = ref(56)
let mobileViewportQuery: MediaQueryList | undefined
let headerResizeObserver: ResizeObserver | undefined

function updateMobileViewport(event?: MediaQueryListEvent) {
  isMobileViewport.value = event?.matches ?? mobileViewportQuery?.matches ?? false
  if (!isMobileViewport.value) isMobileNavOpen.value = false
}

onMounted(() => {
  mobileViewportQuery = window.matchMedia('(max-width: 1024px)')
  updateMobileViewport()
  mobileViewportQuery.addEventListener('change', updateMobileViewport)

  if (typeof ResizeObserver !== 'undefined' && headerElement.value) {
    headerResizeObserver = new ResizeObserver(([entry]) => {
      headerHeight.value = Math.ceil(
        headerElement.value?.getBoundingClientRect().height ?? entry.contentRect.height,
      )
    })
    headerResizeObserver.observe(headerElement.value)
  }
})

onBeforeUnmount(() => {
  mobileViewportQuery?.removeEventListener('change', updateMobileViewport)
  headerResizeObserver?.disconnect()
})

const stateLabel = computed(() => systemStateStore.label)

watch(() => route.fullPath, () => {
  isMobileNavOpen.value = false
})
</script>

<template>
  <div class="layout" :style="{ '--app-header-height': `${headerHeight}px` }">
    <div class="layout-body">
      <button
        v-if="isMobileNavOpen"
        class="sidebar-backdrop"
        type="button"
        aria-label="关闭导航菜单"
        @click="isMobileNavOpen = false"
      />
      <!-- 侧边栏 — 白底 -->
      <aside
        id="role-navigation"
        class="sidebar"
        :class="{ 'sidebar-open': isMobileNavOpen }"
        :aria-hidden="isMobileViewport && !isMobileNavOpen ? 'true' : undefined"
        :inert="isMobileViewport && !isMobileNavOpen"
      >
        <nav class="sidebar-nav">
          <slot name="sidebar" />
        </nav>
      </aside>

      <div class="workspace-main">
        <!-- 顶栏只覆盖主工作区，桌面端侧栏从页面顶部贯穿全高。 -->
        <header ref="headerElement" class="app-header">
          <div class="header-content">
            <div class="header-left">
              <button
                class="mobile-menu-toggle"
                type="button"
                :aria-expanded="isMobileNavOpen"
                aria-controls="role-navigation"
                :aria-label="isMobileNavOpen ? '关闭导航菜单' : '打开导航菜单'"
                @click="isMobileNavOpen = !isMobileNavOpen"
              >
                <el-icon><Close v-if="isMobileNavOpen" /><Menu v-else /></el-icon>
              </button>
              <span class="phase-chip"><span class="banner-indicator" /><span class="banner-text">{{ stateLabel }}</span></span>
            </div>
            <div class="header-right">
              <slot name="header" />
            </div>
          </div>
        </header>

        <main class="main-content">
          <slot />
        </main>
      </div>
    </div>
  </div>
</template>

<style scoped>
.layout {
  display: flex;
  height: 100%;
  min-width: 0;
  overflow: hidden;
}

.layout-body {
  display: flex;
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

.workspace-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

/* Header — 白色半透明 + backdrop blur */
.app-header {
  height: 68px;
  background: var(--color-topbar);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  border-bottom: 1px solid var(--color-hairline);
  position: relative;
  z-index: 10;
}

.header-content {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  height: 100%;
  padding: 0 var(--spacing-lg);
  min-width: 0;
  gap: clamp(12px, 2vw, 26px);
}

.header-left {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
  min-width: 0;
  flex: 0 0 auto;
}

.phase-chip {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  padding: 8px 14px;
  border: 1px solid var(--color-primary-border);
  border-radius: var(--rounded-pill);
  background: var(--color-primary-soft);
}

.mobile-menu-toggle {
  display: none;
  flex: 0 0 40px;
  width: 40px;
  height: 40px;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: var(--rounded-md);
  background: transparent;
  color: var(--color-ink);
  font-size: 20px;
  cursor: pointer;
}

.mobile-menu-toggle:hover {
  background: var(--color-surface-2);
}

.banner-indicator {
  width: 8px;
  height: 8px;
  flex: 0 0 8px;
  border-radius: 50%;
  background: var(--color-primary);
  box-shadow: 0 0 0 3px rgb(23 104 179 / 10%);
}

.banner-text {
  min-width: 0;
  font-size: var(--text-body-sm);
  color: var(--color-primary-strong);
  font-weight: 650;
  white-space: nowrap;
}

/* Sidebar — full-height brand rail */
.sidebar {
  width: 248px;
  flex-shrink: 0;
  background: var(--color-sidebar);
  border-right: 1px solid var(--color-hairline);
  overflow-y: auto;
}

.sidebar-nav {
  padding: var(--spacing-sm);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-xxs);
}

/* Main content — 浅灰背景 */
.main-content {
  flex: 1;
  overflow-y: auto;
  overflow-x: hidden;
  min-width: 0;
  padding: var(--spacing-lg);
  background: var(--color-canvas);
}

@media (max-width: 1024px) {
  .layout-body {
    display: block;
    width: 100%;
  }

  .workspace-main {
    width: 100%;
    height: 100%;
  }

  .header-content {
    gap: var(--spacing-sm);
    padding: 0 var(--spacing-sm);
  }

  .mobile-menu-toggle {
    display: inline-flex;
  }

  .header-right {
    flex: 0 1 58%;
    min-width: 0;
    max-width: 58%;
  }

  .sidebar {
    position: fixed;
    z-index: 1001;
    top: var(--app-header-height, 56px);
    bottom: 0;
    left: 0;
    width: min(300px, 86vw);
    transform: translateX(-105%);
    transition: transform 0.2s ease;
    box-shadow: var(--shadow-lg);
  }

  .sidebar.sidebar-open {
    transform: translateX(0);
  }

  .sidebar-backdrop {
    position: fixed;
    z-index: 1000;
    inset: var(--app-header-height, 56px) 0 0;
    border: 0;
    background: rgb(18 24 40 / 42%);
  }

  .main-content {
    width: 100%;
    height: calc(100dvh - var(--app-header-height, 56px));
    padding: var(--spacing-md);
  }
}

@media (max-width: 600px) {
  .app-header {
    height: auto;
    flex: 0 0 auto;
  }

  .header-content {
    display: flex;
    align-items: center;
    justify-content: space-between;
    min-height: 60px;
    height: auto;
    padding: 6px 10px;
    gap: 8px;
  }

  .header-left {
    flex: 1 1 auto;
    min-width: 0;
    gap: 5px;
  }

  .mobile-menu-toggle {
    flex-basis: 32px;
    width: 32px;
    height: 36px;
    font-size: 18px;
  }

  .phase-chip {
    flex: 0 1 auto;
    gap: 7px;
    max-width: 100%;
    padding: 6px 9px;
  }

  .banner-text {
    min-width: 0;
    flex: 0 1 auto;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    line-height: 1.2;
  }

  .header-right {
    flex: 0 1 auto;
    width: auto;
    justify-content: flex-end;
    max-width: 66%;
    min-width: 0;
    padding-left: 0;
  }

  .header-right :deep(.year-selector) {
    width: clamp(82px, 24vw, 112px);
    max-width: 100%;
  }

  .header-right :deep(.year-display) {
    max-width: clamp(82px, 24vw, 112px);
    white-space: nowrap;
  }

  .header-right :deep(.year-display-text) {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .header-right :deep(.header-context) {
    width: auto;
    gap: 6px;
  }

  .header-right :deep(.user-identity) {
    gap: 4px;
  }

  .header-right :deep(.user-avatar) {
    flex-basis: 28px;
    width: 28px;
    height: 28px;
  }

  .header-right :deep(.user-identity-copy strong) {
    max-width: 52px;
    font-size: 10px;
  }

  .header-right :deep(.user-identity-copy small) {
    font-size: 9px;
  }

  .sidebar {
    top: var(--app-header-height, 56px);
  }

  .sidebar-backdrop {
    inset: var(--app-header-height, 56px) 0 0;
  }

  .main-content {
    height: calc(100dvh - var(--app-header-height, 56px));
    padding: var(--spacing-sm);
  }
}

@media (max-width: 375px) {
  .header-content { gap: 5px; padding-inline: 7px; }
  .header-left { gap: 3px; }
  .mobile-menu-toggle { flex-basis: 29px; width: 29px; }
  .phase-chip { gap: 5px; padding-inline: 7px; }
  .banner-text { font-size: 11px; }
  .header-right :deep(.year-selector),
  .header-right :deep(.year-display) { max-width: 84px; }
  .header-right :deep(.user-identity-copy strong) { max-width: 42px; }
}

@media (prefers-reduced-motion: reduce) {
  .sidebar {
    transition: none;
  }
}
</style>
