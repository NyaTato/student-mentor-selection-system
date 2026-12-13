<script setup lang="ts">
import { ref, reactive } from 'vue'
import { useRouter } from 'vue-router'
import { User, Lock } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { ElMessage } from 'element-plus'

const router = useRouter()
const authStore = useAuthStore()

const form = reactive({
  username: '',
  password: '',
})

const loading = ref(false)
const errorMsg = ref('')

function showPasswordHelp() {
  ElMessage.info('请联系管理员处理')
}

async function handleLogin() {
  if (!form.username || !form.password) {
    errorMsg.value = '请输入学号/工号和密码'
    return
  }

  loading.value = true
  errorMsg.value = ''

  try {
    await authStore.login(form.username, form.password)
    router.push(authStore.homePath)
  } catch (err) {
    errorMsg.value = (err as Error).message
  } finally {
    loading.value = false
  }
}

</script>

<template>
  <div class="login-page">
    <div class="login-layout">
      <section class="login-story" aria-label="系统介绍">
        <div class="story-topline"><span class="story-emblem-badge"><img class="story-emblem" src="/images/yangjiang-vocational-college-emblem-centered.png" alt="" /></span><span>阳江职业技术学院</span></div>
        <div class="story-copy">
          <p class="story-eyebrow">学生选导师管理系统</p>
          <h1>让每一次选择，<br />都更有方向。</h1>
          <p class="story-description">连接学生与导师，让双选过程清晰、有序、可追溯。</p>
        </div>
        <picture class="login-campus-art-frame" aria-hidden="true">
          <source
            type="image/webp"
            srcset="/images/campus-building-lineart-480.webp 480w, /images/campus-building-lineart-1024.webp 1024w, /images/campus-building-lineart-1440.webp 1440w"
            sizes="(max-width: 430px) 41vw, (max-width: 820px) 48vw, 78vw"
          />
          <img
            class="login-campus-art"
            src="/images/campus-building-lineart-detailed.png"
            alt=""
            decoding="async"
            fetchpriority="low"
          />
        </picture>
        <div class="story-footer"><span class="story-dot" /> 阳江职业技术学院 · 学生导师双选</div>
      </section>

      <div class="login-card">
        <div class="login-header">
          <img class="login-logo" src="/images/yangjiang-vocational-college-emblem-centered.png" alt="阳江职业技术学院校徽" />
          <p class="login-kicker">欢迎回来</p>
          <h2 class="login-title">登录你的工作台</h2>
          <p class="login-subtitle">使用学校分配的账号继续</p>
        </div>

        <form class="login-form" @submit.prevent="handleLogin">
          <div class="form-field">
            <label class="form-label" for="login-username">学号 / 工号</label>
            <el-input
              id="login-username"
              v-model="form.username"
              class="login-input"
              placeholder="请输入学号 / 工号"
              :prefix-icon="User"
              autocomplete="username"
            />
          </div>

          <div class="form-field">
            <label class="form-label" for="login-password">密码</label>
            <el-input
              id="login-password"
              v-model="form.password"
              class="login-input"
              type="password"
              show-password
              placeholder="请输入密码"
              :prefix-icon="Lock"
              autocomplete="current-password"
              @keyup.enter="handleLogin"
            />
          </div>

          <p v-if="errorMsg" class="form-error" role="alert">{{ errorMsg }}</p>

          <button type="submit" :disabled="loading" class="login-btn">
            {{ loading ? '正在进入…' : '登录' }}
            <span aria-hidden="true">→</span>
          </button>

          <div class="login-links">
            <a href="#" class="login-link" @click.prevent="showPasswordHelp">忘记密码？请联系管理员</a>
          </div>
        </form>
        <div class="login-security"><span class="security-lock"><el-icon><Lock /></el-icon></span><span>你的账号信息仅用于本系统身份验证</span></div>
      </div>
    </div>

  </div>
</template>

<style scoped>
.login-page {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100dvh;
  padding: clamp(18px, 5vw, 64px);
  background: var(--color-canvas);
  overflow: auto;
}

.login-layout {
  width: min(100%, 1120px);
  min-height: min(690px, calc(100dvh - 48px));
  display: grid;
  grid-template-columns: minmax(0, 1.12fr) minmax(380px, .88fr);
  align-items: stretch;
  overflow: hidden;
  border: 1px solid var(--color-hairline);
  border-radius: 24px;
  background: #fff;
  box-shadow: 0 18px 52px rgb(24 48 78 / 10%), 0 2px 8px rgb(24 48 78 / 4%);
}

.login-story {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  min-height: 600px;
  overflow: hidden;
  padding: clamp(32px, 5vw, 66px);
  color: #fff;
  background: #145a98;
}
.login-story::before, .login-story::after { content: ''; position: absolute; border: 1px solid rgb(255 255 255 / 20%); border-radius: 50%; pointer-events: none; }
.login-story::before { width: 550px; height: 550px; right: -135px; top: -95px; box-shadow: 0 0 0 40px rgb(255 255 255 / 3%), 0 0 0 90px rgb(255 255 255 / 2%); }
.login-story::after { width: 380px; height: 380px; right: -48px; top: -10px; }
.story-topline, .story-footer { position: relative; z-index: 1; display: flex; align-items: center; gap: 11px; font-size: 11px; letter-spacing: .08em; font-weight: 650; }
.story-emblem-badge { display:grid; place-items:center; flex:0 0 42px; width:42px; height:42px; overflow:hidden; border:1px solid rgb(255 255 255 / 72%); border-radius:50%; background:#fff; box-shadow:0 3px 12px rgb(7 42 78 / 16%); }
.story-emblem { display:block; width:40px; height:40px; object-fit:contain; object-position:center; transform:scale(1.12); transform-origin:center; }
.story-mark { display: grid; place-items: center; width: 36px; height: 36px; border: 1px solid rgb(255 255 255 / 30%); border-radius: 12px; background: rgb(255 255 255 / 14%); font-size: 18px; }
.story-copy { position: relative; z-index: 1; max-width: 510px; margin-top: auto; margin-bottom: auto; padding: 45px 0 68px; }
.story-eyebrow { margin-bottom: 22px; color: rgb(255 255 255 / 76%); font-size: 14px; letter-spacing: .08em; }
.story-copy h1 { font-size: clamp(32px, 3.2vw, 44px); line-height: 1.2; letter-spacing: -.055em; font-weight: 650; }
.story-description { max-width: 370px; margin-top: 23px; color: rgb(255 255 255 / 78%); font-size: 16px; line-height: 1.7; }
.login-campus-art { position: absolute; right: -2%; bottom: 31px; width: 78%; opacity: .28; pointer-events: none; }
.story-footer { color: rgb(255 255 255 / 76%); font-size: 12px; letter-spacing: .02em; font-weight: 500; }
.story-dot { width: 7px; height: 7px; border-radius: 50%; background: #8de5b0; box-shadow: 0 0 0 4px rgb(141 229 176 / 18%); }
.story-orbit { position: absolute; z-index: 0; width: 260px; height: 260px; right: 7%; top: 27%; border: 1px solid rgb(255 255 255 / 22%); border-radius: 50%; animation: orbit-float 8s ease-in-out infinite; }
.story-orbit::before, .story-orbit::after { content: ''; position: absolute; inset: 24px; border: 1px solid rgb(255 255 255 / 16%); border-radius: 50%; transform: rotateX(62deg) rotate(-25deg); }
.story-orbit::after { inset: -14px 34px; transform: rotateX(68deg) rotate(35deg); }
.orbit-core { position: absolute; inset: 0; margin: auto; display: grid; place-items: center; width: 66px; height: 66px; border: 1px solid rgb(255 255 255 / 58%); border-radius: 22px; background: rgb(255 255 255 / 20%); box-shadow: inset 0 1px 0 rgb(255 255 255 / 48%), 0 12px 34px rgb(10 49 112 / 20%); backdrop-filter: blur(12px); font-size: 29px; }
.orbit-node { position: absolute; width: 11px; height: 11px; border: 2px solid rgb(255 255 255 / 90%); border-radius: 50%; background: #83c8ff; box-shadow: 0 0 16px rgb(255 255 255 / 60%); }
.orbit-node-one { top: 28px; left: 49px; }.orbit-node-two { right: 16px; top: 115px; }.orbit-node-three { bottom: 34px; left: 38px; }

.login-card {
  align-self: center;
  width: 100%;
  max-width: 500px;
  margin-inline: auto;
  padding: clamp(34px, 5vw, 62px);
  background: #fff;
}

.login-header {
  text-align: left;
  margin-bottom: 36px;
}

.login-logo {
  display: block;
  width: 50px;
  height: 50px;
  object-fit: contain;
  object-position: center;
  margin-bottom: 22px;
}

.login-kicker { color: var(--color-primary); font-size: 13px; font-weight: 650; margin-bottom: 7px; }

.login-title {
  font-size: clamp(26px, 3vw, 32px);
  line-height: 1.2;
  letter-spacing: -.045em;
  font-weight: 680;
  color: var(--color-ink);
  margin-bottom: 9px;
}

.login-subtitle {
  font-size: var(--text-body-sm);
  color: var(--color-ink-muted);
}

.login-form {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.form-label {
  font-size: 13px;
  color: var(--color-ink);
  font-weight: 560;
}

/* el-input — 白底 + 灰边框 + Focus 蓝色描边 */
.login-input :deep(.el-input__wrapper) {
  background: var(--color-card);
  border: 1px solid var(--color-hairline);
  border-radius: 13px;
  box-shadow: none;
  transition: border-color var(--motion-fast) ease, box-shadow var(--motion-fast) ease, transform var(--motion-fast) ease;
}

.login-input :deep(.el-input__wrapper:hover) {
  border-color: var(--color-hairline-strong);
}

.login-input :deep(.el-input__wrapper.is-focus) {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-soft);
}

.login-input :deep(.el-input__inner) {
  color: var(--color-ink);
  font-size: var(--text-body);
}

.login-input :deep(.el-input__inner::placeholder) {
  color: var(--color-ink-subtle);
}

.form-error {
  color: var(--color-semantic-error);
  font-size: var(--text-caption);
}

/* Login button — 蓝色渐变 */
.login-btn {
  width: 100%;
  margin-top: var(--spacing-xs);
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 14px 18px;
  border-radius: 14px;
  border: none;
  background: var(--color-primary);
  color: var(--color-surface-1);
  font-size: var(--text-button);
  font-weight: var(--text-button-weight);
  cursor: pointer;
  box-shadow: 0 6px 16px rgb(16 75 130 / 18%);
  transition: transform var(--motion-fast) var(--ease-standard), box-shadow var(--motion-fast) ease;
}

.login-btn:hover {
  transform: translateY(-1px);
  box-shadow: 0 10px 22px rgb(16 75 130 / 23%);
}

.login-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.login-links {
  display: flex;
  justify-content: flex-start;
  gap: var(--spacing-sm);
  font-size: var(--text-caption);
}

.login-link {
  color: var(--color-ink-subtle);
  text-decoration: none;
}

.login-link:hover {
  color: var(--color-primary);
}

.login-link-divider {
  color: var(--color-hairline-strong);
}


.login-security { display: flex; gap: 9px; align-items: center; margin-top: 26px; color: var(--color-ink-subtle); font-size: 11px; line-height: 1.5; }
.security-lock { color: var(--color-ink-subtle); font-size: 13px; }

@keyframes orbit-float { 0%,100% { transform: translate3d(0,0,0) rotate(0deg); } 50% { transform: translate3d(0,-9px,0) rotate(5deg); } }

@media (max-width: 820px) {
  .login-page { align-items: flex-start; padding: 12px; }
  .login-layout { width: min(100%, 560px); min-height: auto; grid-template-columns: minmax(0,1fr); border-radius: 27px; }
  .login-story { min-height: 242px; padding: 22px 26px 18px; }
  .story-copy { padding: 22px 0 14px; }
  .story-copy h1 { font-size: clamp(28px, 7vw, 40px); }
  .story-description { max-width: 285px; font-size: 14px; margin-top: 12px; }
  .login-campus-art { right: -14%; bottom: 8px; width: 48%; opacity: .14; }
  .story-description { max-width: 240px; position: relative; z-index: 2; }
  .login-card { padding: 27px clamp(24px, 7vw, 42px); }
  .login-header { margin-bottom: 24px; }
  .login-form { gap: 16px; }
  .login-security { margin-top: 18px; }
  .login-logo { display: none; }
}

@media (max-width: 430px) {
  .login-page { align-items:flex-start; padding:8px; }
  .login-layout { border-radius:18px; }
  .login-story { min-height:218px; padding:16px 19px 14px; justify-content:flex-start; gap:12px; }
  .login-story::before, .login-story::after { display:none; }
  .story-topline { gap:8px; font-size:10px; letter-spacing:.04em; }
  .story-emblem-badge { flex-basis:36px; width:36px; height:36px; }
  .story-emblem { width:34px; height:34px; }
  .story-copy { margin:0; padding:0; max-width:70%; }
  .story-eyebrow { margin:0 0 5px; font-size:10px; letter-spacing:.04em; }
  .story-copy h1 { font-size:24px; line-height:1.13; letter-spacing:-.045em; }
  .story-description, .story-footer { display:none; }
  .login-campus-art { right:-2%; bottom:7px; width:41%; opacity:.18; }
  .login-card { padding:22px 20px 19px; }
  .login-header { margin-bottom:18px; }
  .login-kicker { margin-bottom:4px; font-size:12px; }
  .login-title { margin-bottom:5px; font-size:24px; }
  .login-subtitle { font-size:12px; }
  .login-form { gap:13px; }
  .form-field { gap:6px; }
  .login-input :deep(.el-input__wrapper) { min-height:42px; }
  .login-btn { min-height:44px; padding-block:12px; border-radius:12px; }
  .login-security { margin-top:14px; font-size:10px; }
}

@media (max-width: 360px) {
  .login-story { min-height:204px; }
  .story-copy { max-width:76%; }
  .story-copy h1 { font-size:22px; }
  .login-card { padding-inline:16px; }
}

@media (prefers-reduced-motion: reduce) { .story-orbit { animation: none; } }
</style>
