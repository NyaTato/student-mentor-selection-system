<script setup lang="ts">
import { ref } from 'vue'
import { ArrowDown } from '@element-plus/icons-vue'

export interface AdminRowAction {
  key: string
  label: string
  onSelect: () => void
  danger?: boolean
  divided?: boolean
  disabled?: boolean
}

const props = defineProps<{
  label: string
  items: AdminRowAction[]
}>()

const isOpen = ref(false)

function runAction(command: string | number | object) {
  props.items.find((item) => item.key === String(command))?.onSelect()
}
</script>

<template>
  <el-dropdown
    class="management-row-menu"
    trigger="click"
    placement="bottom-end"
    popper-class="management-action-popper"
    @visible-change="isOpen = $event"
    @command="runAction"
  >
    <button
      class="management-more-button"
      type="button"
      :aria-label="label"
      :aria-expanded="isOpen"
      aria-haspopup="menu"
    >
      <span>更多</span>
      <el-icon aria-hidden="true"><ArrowDown /></el-icon>
    </button>
    <template #dropdown>
      <el-dropdown-menu>
        <el-dropdown-item
          v-for="item in items"
          :key="item.key"
          :command="item.key"
          :divided="item.divided"
          :disabled="item.disabled"
          :class="{ 'management-action-danger': item.danger }"
        >
          {{ item.label }}
        </el-dropdown-item>
      </el-dropdown-menu>
    </template>
  </el-dropdown>
</template>
