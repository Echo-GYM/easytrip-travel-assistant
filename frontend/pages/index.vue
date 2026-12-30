<script setup>
// EasyTrip 前端：对话 + 行程卡 + 记忆面板 + token 花费
const config = useRuntimeConfig()
const API = config.public.apiBase
const USER = 'demo-user'

const thread = ref('t-' + Date.now().toString(36))
const memMode = ref('persist')
const input = ref('')
const busy = ref(false)
const messages = ref([])
const profile = ref({})
const usage = ref({ calls_24h: 0, prompt_tokens_24h: 0, completion_tokens_24h: 0, cost_24h: 0, budget_used_ratio: 0, daily_token_budget: 0 })
const health = ref(null)
const plans = ref([])
const shortMem = ref(0)

const chips = [
  '南京玩两天，预算500，轻松一点',
  '北京3天，历史+拍照，预算1500',
  '成都2天亲子，别太累',
  '南京周一哪些馆闭馆'
]

async function get(path) {
  const res = await fetch(API + path)
  if (!res.ok) throw new Error('HTTP ' + res.status)
  return res.json()
}

async function refresh() {
  try {
    const [p, u, pl] = await Promise.all([
      get('/api/profiles?user_id=' + USER),
      get('/api/usage?user_id=' + USER),
      get('/api/plans?user_id=' + USER + '&limit=5')
    ])
    profile.value = p.profile
    usage.value = u
    plans.value = pl.plans
  } catch (e) { /* 后端未启动时静默 */ }
}

async function send(text) {
  const msg = (text ?? input.value).trim()
  if (!msg || busy.value) return
  busy.value = true
  input.value = ''
  messages.value.push({ role: 'user', text: msg })
  const placeholder = { role: 'bot', text: '正在排行程…', loading: true }
  messages.value.push(placeholder)
  try {
    const res = await fetch(API + '/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: msg, thread_id: thread.value, user_id: USER, memory_mode: memMode.value })
    })
    if (!res.ok) throw new Error('HTTP ' + res.status)
    const data = await res.json()
    const idx = messages.value.indexOf(placeholder)
    messages.value[idx] = { role: 'bot', text: data.reply, plan: data.plan, mode: data.mode, usage: data.usage }
    shortMem.value = data.memory?.short_messages ?? 0
    await refresh()
  } catch (e) {
    const idx = messages.value.indexOf(placeholder)
    messages.value[idx] = { role: 'bot', text: '请求失败：' + e.message + '。请确认后端已启动：.\\run.ps1' }
  } finally {
    busy.value = false
  }
}

async function newThread() {
  thread.value = 't-' + Date.now().toString(36)
  messages.value = []
  await refresh()
}

async function clearShort() {
  await fetch(API + '/api/memory/clear?thread_id=' + thread.value, { method: 'POST' })
  shortMem.value = 0
}

onMounted(async () => {
  try {
    health.value = await get('/api/health')
    messages.value.push({
      role: 'bot',
      text: '你好，我是 EasyTrip。说城市、天数、预算和偏好，我用本地景点库排一份能直接执行的行程。'
    })
  } catch (e) {
    messages.value.push({ role: 'bot', text: '连不上后端，请先在项目根目录运行 .\\run.ps1' })
  }
  await refresh()
})
</script>

<template>
  <div class="page">
    <header>
      <h1>EasyTrip · 轻量行程助手</h1>
      <span class="tag">{{ health?.config?.api_ready ? '大模型 API · ' + health.config.model : '本地规则模式' }}</span>
      <span class="spacer" />
      <span class="stat" v-if="health">{{ health.attractions }} 个景点 · {{ health.rag.chunks }} 条攻略切片 · {{ health.cities.length }} 个城市</span>
    </header>

    <main>
      <section class="card chat">
        <div class="msgs">
          <div v-for="(m, i) in messages" :key="i" :class="['msg', m.role]">
            <div class="av">{{ m.role === 'user' ? '我' : 'AI' }}</div>
            <div class="bubble">
              <span :class="{ typing: m.loading }">{{ m.text }}</span>
              <span v-if="m.mode" :class="['badge', m.mode]">{{ m.mode === 'api' ? 'API' : '本地规则' }}</span>
              <span v-if="m.usage && m.usage.cost" class="badge api">
                {{ m.usage.prompt_tokens }}+{{ m.usage.completion_tokens }} tok
              </span>
              <div v-if="m.plan && m.plan.ok" class="plan">
                <div class="plan-head">
                  <span>{{ m.plan.city }} · {{ m.plan.days }} 天 · 人均 ¥{{ m.plan.total.per_person }}<template v-if="(m.plan.total.people || 1) > 1">（{{ m.plan.total.people }} 人合计 ¥{{ m.plan.total.per_person * m.plan.total.people }}）</template></span>
                  <em v-if="m.plan.total.budget_total">
                    <template v-if="(m.plan.total.people || 1) > 1 && m.plan.total.budget_input">预算 {{ m.plan.total.people }} 人共 ¥{{ m.plan.total.budget_input }} → 人均 ¥{{ m.plan.total.budget_total }} · {{ m.plan.total.budget_ok ? '没超' : '超了' }}</template>
                    <template v-else>预算人均 ¥{{ m.plan.total.budget_total }} · {{ m.plan.total.budget_ok ? '没超' : '超了' }}</template>
                  </em>
                </div>
                <div v-if="m.plan.weather?.length" class="wx">
                  <em>{{ m.plan.weather[0].source === 'api' ? '接口实况' : '季节性常识' }}</em>
                  <span v-for="w in m.plan.weather" :key="w.date" :class="{ rain: w.rainy }">
                    D{{ w.day }} {{ w.text }} {{ w.low }}~{{ w.high }}℃
                  </span>
                </div>
                <div v-for="d in m.plan.days_plan" :key="d.day" class="day">
                  <div class="day-title">D{{ d.day }} {{ d.weekday }} · 当天 ¥{{ d.subtotal }}</div>
                  <div v-for="s in d.items" :key="s.name" class="spot">
                    <b>{{ s.time }}</b>
                    <span>{{ s.name }} <small>{{ s.price ? '¥' + s.price : '免费' }} · {{ s.hours }}h · {{ s.area }}</small></span>
                  </div>
                </div>
                <div class="plan-foot">
                  门票 ¥{{ m.plan.total.ticket }} · 餐饮 ¥{{ m.plan.total.meal }} · 市内交通 ¥{{ m.plan.total.transport }}
                </div>
                <div v-if="m.plan.warnings?.length" class="warn">
                  <div v-for="w in m.plan.warnings.slice(0, 4)" :key="w">· {{ w }}</div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div class="chips">
          <span v-for="c in chips" :key="c" class="chip" @click="send(c)">{{ c }}</span>
        </div>

        <div class="composer">
          <textarea v-model="input" placeholder="说城市、天数、预算，例如：南京两天 预算500 想看清真建筑" @keydown.enter.exact.prevent="send()" />
          <button class="send" :disabled="busy" @click="send()">发送</button>
        </div>
      </section>

      <aside>
        <div class="card panel">
          <h3>记忆面板</h3>
          <div class="kv"><span>会话 thread</span><span>{{ thread }}</span></div>
          <div class="kv"><span>短记忆（本次运行）</span><span>{{ shortMem }} 条</span></div>
          <div class="kv"><span>记忆模式</span><span>{{ memMode === 'persist' ? '持续记忆' : '仅短记忆' }}</span></div>
          <div class="prof">
            <i v-if="!Object.keys(profile).length">暂无画像</i>
            <i v-for="(v, k) in profile" :key="k">{{ k }}：{{ v }}</i>
          </div>
          <div class="row">
            <button class="ghost" @click="newThread">开新会话</button>
            <button class="ghost" @click="clearShort">清空短记忆</button>
          </div>
          <div class="row">
            <button class="ghost" @click="memMode = memMode === 'persist' ? 'short' : 'persist'">
              切换为「{{ memMode === 'persist' ? '仅短记忆' : '持续记忆' }}」
            </button>
          </div>
        </div>

        <div class="card panel">
          <h3>Token 与花费</h3>
          <div class="kv"><span>近 24h 调用</span><span>{{ usage.calls_24h }} 次</span></div>
          <div class="kv"><span>输入 / 输出 token</span><span>{{ usage.prompt_tokens_24h }} / {{ usage.completion_tokens_24h }}</span></div>
          <div class="kv"><span>累计花费</span><span>¥{{ (usage.cost_24h || 0).toFixed(4) }}</span></div>
          <div class="bar"><i :style="{ width: Math.min(100, (usage.budget_used_ratio || 0) * 100) + '%' }" /></div>
          <div class="hint">日预算 {{ usage.daily_token_budget }} token，已用 {{ ((usage.budget_used_ratio || 0) * 100).toFixed(1) }}%</div>
        </div>

        <div class="card panel">
          <h3>最近的行程</h3>
          <div v-if="!plans.length" class="hint">还没有生成记录</div>
          <div v-for="p in plans" :key="p.id" class="kv">
            <span>{{ p.city }} {{ p.days }}天</span><span>¥{{ p.plan.total.per_person }}</span>
          </div>
        </div>
      </aside>
    </main>
  </div>
</template>

<style>
:root { --bg:#f4f6f8; --card:#fff; --ink:#16232e; --sub:#6b7c8c; --line:#e3e9ee; --brand:#0f9d8a; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--ink);
  font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; }
header { background:linear-gradient(120deg,#0f9d8a,#12b8a0 55%,#39c6b3); color:#fff;
  padding:18px 26px; display:flex; align-items:center; gap:14px; flex-wrap:wrap; }
header h1 { font-size:19px; margin:0; }
header .tag { font-size:12px; background:rgba(255,255,255,.18); padding:4px 10px; border-radius:999px; }
header .spacer { flex:1; }
header .stat { font-size:12px; opacity:.92; }
main { display:grid; grid-template-columns:1fr 330px; gap:16px; padding:16px; max-width:1240px; margin:0 auto; }
@media (max-width:900px) { main { grid-template-columns:1fr; } }
.card { background:var(--card); border:1px solid var(--line); border-radius:14px; }
.chat { display:flex; flex-direction:column; height:calc(100vh - 120px); min-height:520px; }
.msgs { flex:1; overflow-y:auto; padding:18px; display:flex; flex-direction:column; gap:14px; }
.msg { display:flex; gap:10px; }
.av { width:30px; height:30px; border-radius:9px; flex:0 0 30px; display:grid; place-items:center; font-size:13px;
  background:#e8f0f4; color:#3c5567; }
.msg.bot .av { background:#dff5f1; color:#0d7d6e; }
.bubble { background:#f7f9fb; border:1px solid var(--line); border-radius:12px; padding:11px 13px;
  font-size:14px; line-height:1.65; white-space:pre-wrap; word-break:break-word; }
.msg.user .bubble { background:#eef4f8; }
.chips { display:flex; gap:8px; flex-wrap:wrap; padding:0 18px 8px; }
.chip { font-size:12.5px; padding:6px 11px; border-radius:999px; border:1px solid #cfe3df;
  background:#f2fbf9; color:#0d7d6e; cursor:pointer; }
.composer { display:flex; gap:10px; padding:12px 14px; border-top:1px solid var(--line); }
textarea { flex:1; resize:none; height:52px; border:1px solid var(--line); border-radius:10px;
  padding:10px 12px; font-size:14px; font-family:inherit; outline:none; }
button { font-family:inherit; cursor:pointer; }
.send { background:var(--brand); color:#fff; border:none; border-radius:10px; padding:0 20px; font-size:14px; }
.send:disabled { opacity:.55; }
aside { display:flex; flex-direction:column; gap:14px; }
.panel { padding:14px; }
.panel h3 { margin:0 0 10px; font-size:13px; color:var(--sub); font-weight:600; }
.kv { display:flex; justify-content:space-between; font-size:13px; padding:5px 0; border-bottom:1px dashed #eef2f5; }
.kv span:last-child { color:#0d7d6e; font-weight:600; }
.prof { display:flex; flex-wrap:wrap; gap:6px; margin-top:6px; }
.prof i { font-style:normal; font-size:12px; background:#eef7f5; border:1px solid #d6ece7; color:#146c60;
  padding:3px 8px; border-radius:8px; }
.bar { height:7px; background:#eef1f4; border-radius:99px; overflow:hidden; margin-top:8px; }
.bar > i { display:block; height:100%; background:linear-gradient(90deg,#12b8a0,#f2a33c); }
.hint { font-size:12px; color:var(--sub); line-height:1.6; margin-top:6px; }
.row { display:flex; gap:8px; margin-top:10px; }
.ghost { flex:1; background:#fff; border:1px solid var(--line); border-radius:9px; padding:7px 0; font-size:12.5px; color:#3c5567; }
.plan { margin-top:10px; border:1px solid #d9ece8; border-radius:12px; overflow:hidden; background:#fbfefd; }
.plan-head { background:#eefaf6; padding:9px 12px; font-size:13.5px; font-weight:600; color:#0d7d6e;
  display:flex; justify-content:space-between; flex-wrap:wrap; gap:6px; }
.plan-head em { font-style:normal; font-weight:500; font-size:12px; color:#6b8c85; }
.wx { display:flex; flex-wrap:wrap; gap:6px 10px; align-items:center; padding:6px 12px; font-size:12px; color:#456; background:#f2f8f7; border-top:1px solid #e8f3f0; }
.wx em { font-style:normal; background:#e3efec; color:#2f6b5f; border-radius:6px; padding:1px 6px; font-size:11px; }
.day { padding:9px 12px; border-top:1px solid #e8f3f0; }
.day-title { font-size:12.5px; color:#7b8f99; margin-bottom:5px; }
.spot { display:flex; gap:8px; font-size:13.5px; line-height:1.75; }
.spot b { color:#0d7d6e; font-weight:600; min-width:44px; }
.spot small { color:#8c9aa5; }
.plan-foot { padding:9px 12px; border-top:1px solid #e8f3f0; font-size:12.5px; color:#5b6f7c; background:#f6fbfa; }
.warn { padding:4px 12px 10px; font-size:12px; color:#a06a18; background:#fffbf3; }
.badge { font-size:11px; padding:2px 7px; border-radius:6px; margin-left:6px; }
.badge.api { background:#e6f3ff; color:#2c6bb3; }
.badge.rule { background:#fff2df; color:#a06a18; }
.typing { color:var(--sub); }
</style>