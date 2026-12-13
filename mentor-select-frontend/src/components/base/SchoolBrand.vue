<template>
  <div class="school-brand" aria-label="阳江职业技术学院学生选导师管理系统">
    <img class="school-brand-emblem" src="/images/yangjiang-vocational-college-emblem-transparent.png" alt="阳江职业技术学院校徽" width="58" height="58" />
    <strong>阳江职业技术学院</strong>
    <span>学生选导师管理系统</span>
  </div>
</template>

<style scoped>
.school-brand { display:flex; flex-direction:column; align-items:center; gap:8px; min-width:0; padding:28px 14px 24px; margin:0 3px 14px; border-bottom:1px solid var(--color-hairline-strong); text-align:center; }
.school-brand-emblem { display:block; flex:0 0 58px; width:58px; height:58px; object-fit:contain; object-position:center; }
.school-brand strong { max-width:100%; overflow:hidden; color:var(--color-ink); font-size:16px; font-weight:700; letter-spacing:-.03em; line-height:1.25; text-overflow:ellipsis; white-space:nowrap; }
.school-brand span { max-width:100%; overflow:hidden; color:var(--color-ink-muted); font-size:12px; line-height:1.35; text-overflow:ellipsis; white-space:nowrap; }
</style>
