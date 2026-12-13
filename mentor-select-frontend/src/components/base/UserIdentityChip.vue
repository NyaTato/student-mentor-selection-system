<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ name: string; role: string }>()
const initial = computed(() => props.name.trim().slice(0, 1) || '用')
const roleLabel = computed(() => ({ STUDENT: '学生', TEACHER: '导师', ADMIN: '管理员' }[props.role] ?? '用户'))
</script>

<template>
  <div class="user-identity" :aria-label="`${name}，${roleLabel}`">
    <span class="user-avatar" aria-hidden="true">{{ initial }}</span>
    <span class="user-identity-copy"><strong>{{ name || '当前用户' }}</strong><small>{{ roleLabel }}</small></span>
  </div>
</template>

<style scoped>
.user-identity { display:inline-flex; align-items:center; gap:9px; min-width:0; }
.user-avatar { display:grid; flex:0 0 34px; width:34px; height:34px; place-items:center; border:1px solid var(--color-primary-border); border-radius:50%; background:var(--color-primary-soft); color:var(--color-primary-strong); font-size:13px; font-weight:700; }
.user-identity-copy { display:grid; min-width:0; gap:2px; line-height:1.15; }
.user-identity-copy strong { overflow:hidden; max-width:112px; color:var(--color-ink); font-size:12px; font-weight:630; text-overflow:ellipsis; white-space:nowrap; }
.user-identity-copy small { color:var(--color-ink-subtle); font-size:10px; }
@media (max-width:520px) { .user-identity { gap:6px; } .user-avatar { flex-basis:30px; width:30px; height:30px; } .user-identity-copy strong { max-width:64px; font-size:11px; } }
</style>
