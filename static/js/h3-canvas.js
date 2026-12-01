/* 分镜画布 · 极简无限画布
 * 与旧版 canvas.html 共用同一份画布数据（/api/canvases/:id）。
 * 节点约定沿用 canvas.js：132 时长 / 138 提示词 / 129 种子 / 115 比例·像素 / 136 参考。
 */
(() => {
'use strict';

/* ---------------------------------- 常量 ---------------------------------- */
const QS = new URLSearchParams(location.search);
/* 兼容旧链接：曾出现 /h3.html?v=...?id=xxx 这种参数错位，URLSearchParams 取不到 id */
function queryValue(key) {
  const direct = QS.get(key);
  if (direct) return direct;
  const m = location.search.match(new RegExp('[?&]' + key + '=([^&?]+)'));
  return m ? decodeURIComponent(m[1]) : '';
}
/* 分镜台路由：/h3/<canvasId> 直接定位到某一台，?id= 保持向后兼容 */
function pathCanvasId() {
  const m = location.pathname.match(/^\/h3\/([^/?#]+)\/?$/);
  return m ? decodeURIComponent(m[1]) : '';
}
const CANVAS_ID = queryValue('id') || pathCanvasId();
const CLIENT_ID = 'h3_' + Math.random().toString(36).slice(2, 10);

/* 以下这些「事实」不在前端写死，启动时由 loadUiSpec() 从
 * GET /api/canvas/resources/ui 灌进来（画幅来自 H3 契约，档位/分类在
 * workflows/_spec/canvas_ui.json）。改档位、加分类、换默认模板都不用动前端。
 *
 * 声明成 let + 空值：接口挂了就明确报错，不悄悄用一份迟早会过期的副本。 */
let MAX_REF_IMAGE = 0;
let MAX_REF_VIDEO = 0;
let MAX_REF_AUDIO = 0;
let MAX_REF_TOTAL = 0;
let H3_FPS = 24;

let ASPECTS = [];              // ['16:9', ...]
let IMAGE_ASPECTS = [];        // 图片面板的排列顺序（视频用 ASPECTS）
let ASPECT_LABEL = {};         // 短名 → 契约里的枚举全文
let ASPECT_ICON = {};          // 短名 → [宽, 高]（比例图标，不是像素）
let MP_OPTIONS = [];           // [{ v: 0.7, t: '640P', d: true }]
/* 清晰度默认档：由 canvas_ui.json 标记（`"default": true`），拿不到就用 0.7。
   以前这里至少两套兜底（面板读 0.7、生成读 MP_OPTIONS[0]=0.4），新建节点
   面板显示 720p、实际出 480p —— 用户看到的和拿到的不一样（2026-11-25 实测）。 */
let MP_DEFAULT = 0.7;
let IMG_OPTIONS = [];          // [{ v: '1024', t: '1K' }]
let IMG_COUNTS = [1, 2, 4];
/* 时长口径：标准档 5 / 10 / 15 秒，滑块与数字框覆盖 1–30s 的自定义值。
   canvas_ui.json 的 video.duration 会整份覆盖这里（applyUiSpec），这份只是
   接口没回来时的兜底，两处口径必须一致。 */
let DURATION_UI = { min: 1, max: 30, step: 1, default: 5, options: [5, 10, 15], clamp: [1, 30] };

/* 默认工具（视频模板 / 音色模板 / 图片工具）也由接口给：这三处以前各有一份
 * 工作流文件名的副本，换默认模板要改好几个文件。 */
let VIDEO_TPL = '';
let VOICE_TPL = '';
/* 音色工具的门面（短名 / 全名）：面板胶囊要显示「这是哪个工具」，
 * 以前写死了 LongCat 3.5B，换成 Qwen3 之后那句话就成了假话。 */
let VOICE_TOOL = { label: '', short: '' };
let VOICE_SEED_MAX = 2147483647;
let VIDEO_SEED_MAX = 4294967295;

/* 图片节点的模型选择：全部是本地 ComfyUI 工作流
 * mode: t2i = 文生图，edit = 图生图（需要一张底图）
 *
 * 清单是空的，启动时 syncImageTools() 用 /api/canvas/resources/tools?class=image
 * 的目录条目填进来。参数落点见 app/gen_catalog.py 每个条目的 request 声明。 */
const IMAGE_MODELS = [];

/* 按 id 在目录里取条目：查不到就如实说查不到，绝不换成列表里的第一个。
 * 换成别的模型跑出来的产物会带着错的 modelKey 写进版本池，事后查不出是哪一步换的
 * （2026-11-29 用户口径：通用方案不按具体值兜底）。返回 {model, key, missing}：
 *   missing=true            → 节点上存着一个目录里没有的 id（下架 / 改过 id / 老画布）
 *   model=null, missing=false → 根本没指定（新建节点走默认） */
function modelByKey(list, key) {
  const id = String(key == null ? '' : key);
  if (!id) return { model: null, key: '', missing: false };
  const hit = (Array.isArray(list) ? list : []).find(m => m && m.key === id);
  return hit ? { model: hit, key: id, missing: false } : { model: null, key: id, missing: true };
}
/* 目录里没有这个 id 时的占位：label 用原值，卡片与角标照实说「目录里没有 X」，
 * 不要显示成另一个模型的名字 —— 那会让人以为选中的就是它。 */
function unknownModel(key) {
  const id = String(key == null ? '' : key);
  return { key: id, label: id, missing: true };
}
/* 取图片节点的模型：显式指定优先，没指定才用默认。指定了但目录里没有 → 返回
 * missing 占位（提交前会被挡住），不静默替换。 */
function pickImageModel(key) {
  const hit = modelByKey(IMAGE_MODELS, key);
  if (hit.missing) return unknownModel(hit.key);
  /* hardcode-ok: model 为 null 表示「节点上压根没指定」，走默认；「指定了但查不到」在上面已拦掉 */
  return hit.model || defaultImageModel();
}
function imageModelOf(n) {
  return pickImageModel(n && n.imageModel);
}
const isEditModel = m => !!m && m.mode === 'edit';
/* 要不要底图。目录下发的条目带 needsSource（来自工具 request 里的 source 落点），
   没有这个字段时按 mode 判断 —— 两种说法在这里收口，别处不再各猜各的。 */
function needsSourceOf(m) {
  if (!m) return false;
  return m.needsSource === undefined ? isEditModel(m) : !!m.needsSource;
}
function defaultImageModel() {
  return IMAGE_MODELS.find(m => m.default)
    || IMAGE_MODELS.find(m => !needsSourceOf(m))
    || IMAGE_MODELS[0] || {};   // hardcode-ok: 清单没声明默认时才取首项，这里不存在「指定了 id 却查不到」
}
/* 节点此刻的资源状态（模式 / 工具 / 冲突）由服务端算一份：/api/canvas/resources/resolve，
 * 补丁层 canvas-node-standard.js 把它存在 __nodeStd 里。卡片上的字必须跟着它说 ——
 * 「模型能干什么」是一回事，「这个节点现在在干什么、缺什么」是另一回事，自己按模型
 * 再猜一遍就会打架（角标写「文生图」、卡上写「待编辑」）。 */
function resolvedOf(n) {
  const std = window.__nodeStd;
  if (!n || !std || std.off || typeof std.resourceOf !== 'function') return null;
  try { return std.resourceOf(n.id) || null; } catch (e) { return null; }
}
/* 图片节点空态文案，顺序是「能不能跑 → 缺什么 → 下一步该做什么」：
 * 选了只做编辑的模型又没接底图时，服务端算出来的是「文生图 + 工具不支持」，
 * 这时候在卡上写「待编辑 · 需一张底图」是自说自话；写「先接一张底图」才是能动的手。 */
function imageEmptyHint(n) {
  const res = resolvedOf(n);
  if (!res) return isEditModel(imageModelOf(n)) ? '待编辑 · 需一张底图' : '待生成图片';
  const ready = Number((res.refs && res.refs.ready && res.refs.ready.images) || 0) > 0;
  if (res.mode === 'edit') return ready ? '待编辑 · 底图已就绪' : '待编辑 · 需一张底图';
  const bad = (res.conflicts || []).some(c => c.code === 'tool_mode_unsupported');
  const modes = (res.tool && res.tool.modes) || [];
  const onlyEdit = modes.length > 0 && modes.every(m => m === 'edit' || m === 'i2i');
  if (bad && onlyEdit) return '先接一张底图 · 该模型只做编辑';
  if (bad) return '换一个模型 · 它不支持文生图';
  return '待生成图片';
}
/* 图片工具单一来源：/api/canvas/resources/tools?class=image。加一个图片工具 =
 * 目录加一条 + 声明 request，前端不用改：下拉、默认项、是否需要底图、能不能挂
 * 基座/LoRA 都按目录渲染。返回 false 表示目录没有可用条目 —— 这时候画布会报错，
 * 不再退回一份内置副本（副本改一次就和目录对不上一次）。 */
function applyImageTools(rows) {
  const list = [];
  const seen = new Set();
  (rows || []).forEach(r => {
    if (!r || !r.runnable || !r.workflow || !r.key) return;
    // 已接入的云端工作流可能和内置撞短名（都叫 krea2）：先到先得，别覆盖内置
    if (seen.has(r.key)) return;
    seen.add(r.key);
    const modes = Array.isArray(r.modes) ? r.modes : [];
    list.push({
      key: r.key, label: r.name || r.id, workflow: r.workflow,
      type: r.id, steps: Number(r.steps || 0),
      mode: (modes.indexOf('edit') >= 0 && modes.indexOf('t2i') < 0) ? 'edit' : 't2i',
      modes, needsSource: !!r.needs_source,
      // 契约声明了 batch_size → 张数一次进工作流；没声明 → 仍按老口径循环出图
      batchSupported: !!r.batch_supported,
      catalogId: r.id, default: !!r.default, fromCatalog: true,
      // 4K 等档位是否超出模型声明能力（WxH → over_cap）：与应用页同一份数据层口径
      sizeOverCap: r.size_over_cap || {},
      // 能不能挂基座 / LoRA 由目录的 request.base_lora 决定，前端不再按短名分支
      baseLora: !!r.base_lora, baseLoraMatch: r.base_lora_match || {}
    });
  });
  if (!list.length) return false;
  IMAGE_MODELS.splice(0, IMAGE_MODELS.length, ...list);
  return true;
}
async function syncImageTools() {
  try {
    const res = await jsonFetch('/api/canvas/resources/tools', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ class: 'image' })
    });
    return applyImageTools(res && res.ok ? res.tools : []);
  } catch (e) {
    return false;
  }
}

/* 本地 ComfyUI 的基座（UNET）/ LoRA 候选：首次从 object_info 枚举约 3-5 秒，随后走服务端 60 秒缓存 */
let comfyUnetOptions = null;
let comfyLoraOptions = null;
let comfyOptionsLoading = false;
/* 基座 / LoRA 写进哪个节点号，是「这个工具」的事，声明在目录的 request.base_lora
 * 里，由服务端组装时应用。前端只负责把用户选的基座 / LoRA 写进节点字段。 */
function supportsBaseLora(model) {
  return !!model && !!model.baseLora;
}
function shortModelName(v) {
  return String(v || '').split(/[\\/]/).pop().replace(/\.(safetensors|ckpt|pt|bin)$/i, '');
}
/* 不同模型族只列自家基座 / LoRA，避免把 Krea2 的 LoRA 挂到 Qwen 上。
 * 「哪个族的模型配哪个族的权重」是目录里 base_lora.match 声明的正则，
 * 前端不再按短名前缀猜。 */
function baseLoraCandidates(model) {
  const match = (model && model.baseLoraMatch) || {};
  const unetRe = match.unet ? new RegExp(match.unet, 'i') : null;
  const loraRe = match.lora ? new RegExp(match.lora, 'i') : null;
  return {
    unet: (comfyUnetOptions || []).filter(v => (unetRe ? unetRe.test(v) : true)),
    lora: (comfyLoraOptions || []).filter(v => (loraRe ? loraRe.test(v) : true))
  };
}
function loadComfyImageOptions() {
  if (comfyOptionsLoading) return;
  if (comfyUnetOptions && comfyLoraOptions) return;
  comfyOptionsLoading = true;
  Promise.all([
    fetch('/api/comfy-options?class_type=UNETLoader&input_name=unet_name').then(r => r.json()).catch(() => ({})),
    fetch('/api/comfy-options?class_type=LoraLoader&input_name=lora_name').then(r => r.json()).catch(() => ({}))
  ]).then(([unet, lora]) => {
    comfyUnetOptions = unet.options || [];
    comfyLoraOptions = lora.options || [];
    const pop = $('#popover');
    const cur = nodeById(state.panelId);
    if (pop && !pop.hidden && cur && cardKind(cur) === 'image') renderPopover(cur);
  }).finally(() => { comfyOptionsLoading = false; });
}

/* 视频模板清单：以前是 5 条写死的 {name, short, label, title}，和 gen_catalog 的
 * h3/* 条目是同一批东西的副本。现在从 /api/gen/models/presets 取本地工作流，
 * 短名与说明也由目录给（`short` / `note`）。 */
let H3_VIDEO_WORKFLOWS = [];
let videoToolsLoading = null;
async function loadVideoTools() {
  if (H3_VIDEO_WORKFLOWS.length) return H3_VIDEO_WORKFLOWS;
  if (videoToolsLoading) return videoToolsLoading;
  videoToolsLoading = (async () => {
    try {
      const res = await jsonFetch('/api/gen/models/presets');
      const rows = [];
      const seen = new Set();
      ((res && res.groups) || []).forEach(g => (g.models || []).forEach(m => {
        if (!m || !m.workflow || !m.local || seen.has(m.workflow)) return;
        seen.add(m.workflow);
        rows.push({ name: m.workflow, short: m.short || m.label || '', label: m.label || m.workflow,
                    title: m.description || '', id: m.id || '', purpose: m.purpose || '' });
      }));
      if (rows.length) H3_VIDEO_WORKFLOWS = rows;
      else toast('视频模板清单是空的：目录里没有可本地执行的工作流', true);
    } catch (e) {
      toast('取视频模板清单失败：' + e.message, true);
    } finally {
      videoToolsLoading = null;
    }
    return H3_VIDEO_WORKFLOWS;
  })();
  return videoToolsLoading;
}

/* 面板形态数据：画幅、清晰度档、尺寸档、分类、布局、默认工具、参考槽上限。
 * 接口不可用就明确报错 —— 这些值没有本地副本。 */
let UI_SPEC = null;
async function loadUiSpec() {
  if (UI_SPEC) return UI_SPEC;
  const spec = await jsonFetch('/api/canvas/resources/ui');
  applyUiSpec(spec || {});
  UI_SPEC = spec || {};
  return UI_SPEC;
}
function applyUiSpec(spec) {
  const aspects = Array.isArray(spec.aspects) ? spec.aspects : [];
  ASPECTS = aspects.map(a => a.value);
  ASPECT_LABEL = {};
  ASPECT_ICON = {};
  aspects.forEach(a => { ASPECT_LABEL[a.value] = a.label; ASPECT_ICON[a.value] = a.icon || [28, 16]; });
  MP_OPTIONS = (spec.megapixels || []).map(o => ({ v: Number(o.value), t: o.label || String(o.value),
                                                    d: !!o.default }));
  /* 只认 spec 标了 default 的那一档；没标就 0.7，**不回退到第一档**——
     档位顺序是给人看的（从低到高），不该顺手决定默认画质。 */
  MP_DEFAULT = (MP_OPTIONS.find(o => o.d) || {}).v || 0.7;
  IMG_OPTIONS = (spec.image_long_edges || []).map(o => ({ v: String(o.value), t: o.label || String(o.value) }));
  IMG_COUNTS = (spec.image_counts && spec.image_counts.length) ? spec.image_counts : [1];
  if (spec.duration) DURATION_UI = { ...DURATION_UI, ...spec.duration };
  if (spec.fps) H3_FPS = Number(spec.fps) || H3_FPS;
  const refs = spec.refs || {};
  MAX_REF_IMAGE = Number(refs.images || 0);
  MAX_REF_VIDEO = Number(refs.videos || 0);
  MAX_REF_AUDIO = Number(refs.audios || 0);
  MAX_REF_TOTAL = MAX_REF_IMAGE + MAX_REF_VIDEO + MAX_REF_AUDIO;
  // 图片面板的画幅排列只影响顺序，取值仍然来自契约
  IMAGE_ASPECTS = (Array.isArray(spec.image_aspects) && spec.image_aspects.length)
    ? spec.image_aspects.slice() : ASPECTS.slice();
  const defaults = spec.defaults || {};
  if (defaults.video && defaults.video.workflow) VIDEO_TPL = defaults.video.workflow;
  if (defaults.audio && defaults.audio.workflow) VOICE_TPL = defaults.audio.workflow;
  VOICE_TOOL = { label: String((defaults.audio || {}).label || ''),
                 short: String((defaults.audio || {}).short || '') };
  const seedMax = spec.seed_max || {};
  if (seedMax.audio) VOICE_SEED_MAX = Number(seedMax.audio);
  if (seedMax.video) VIDEO_SEED_MAX = Number(seedMax.video);
  if (Array.isArray(spec.node_categories) && spec.node_categories.length) {
    NODE_CATEGORIES.splice(0, NODE_CATEGORIES.length,
      ...spec.node_categories.map(c => ({ key: c.key, label: c.label, color: c.color })));
    CATEGORY_MAP = NODE_CATEGORIES.reduce((m, c) => { m[c.key] = c; return m; }, {});
  }
  if (Array.isArray(spec.layout_presets) && spec.layout_presets.length) {
    LAYOUT_PRESETS.splice(0, LAYOUT_PRESETS.length,
      ...spec.layout_presets.map(p => ({ key: p.key, name: p.name, tip: p.tip })));
  }
}
let h3WorkflowCache = null;
async function h3WorkflowList() {
  if (h3WorkflowCache) return h3WorkflowCache;
  await loadVideoTools();
  let names = [];
  try {
    const d = await jsonFetch('/api/workflows');
    names = (d.workflows || []).map(w => w.name || '');
  } catch (e) { }
  h3WorkflowCache = H3_VIDEO_WORKFLOWS.filter(w => !names.length || names.includes(w.name));
  // 一个都没有就返回空：调用方按空清单提示，别硬塞一个可能不存在的模板
  return h3WorkflowCache;
}
function shortWorkflowLabel(w) {
  const raw = String(w.title || w.name || '');
  const m = raw.match(/FXN-[A-Z0-9-]+[^（(]*/);
  if (m) return m[0].trim();
  return raw.replace(/^canvas\//, '').replace(/\.json$/, '');
}

const SIX_SECTION = `subject_definitions:
<Subject 1>（角色名）：外貌、年龄、发型、服装、体态与标志物。
<Subject 2>（角色名）：同上；没有第二主体就删掉这一行。

summary:
一句话：任务类型 + 主体锁定 + 镜头流。

retention_analysis:
<Subject 1>（出现在 [镜头 1]、[镜头 2]）：完全保留 - 哪些特征必须跨镜一致。
<Subject 2>（出现在 [镜头 2]）：完全保留 - ...

detailed_description:
镜头 1（0.0–2.5s）：景别、机位、人物动作、场景细节、光线。
镜头 2（2.5–5.0s）：...

overall_soundscape:
环境声、动作音效、对白与语气，按时间顺序写。

non_diegetic_music:
无配乐，或写明乐器、节奏、情绪与进出点。`;

/* ---------------------------------- 工具 ---------------------------------- */
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const sleep = ms => new Promise(r => setTimeout(r, ms));
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
/* 节点/连线 ID 一律 UUIDv4（保留 `img_` 这类前缀便于肉眼认类型）。
 * 旧实现是「时间戳 36 进制 + 4 位随机」：同一毫秒里连造十几个节点时时间戳全同，
 * 只剩 36^4 的碰撞空间 —— 2026-11-22 真撞出过同 ID 两条节点，画布上表现为
 * 「卡片在一处、端口在另一处」的断头线。randomUUID 要安全上下文（localhost 有、
 * 局域网 IP 走 HTTP 没有），所以留一条 getRandomValues 的退路。 */
const uuid4 = () => {
  const c = window.crypto || {};
  if (typeof c.randomUUID === 'function') return c.randomUUID().replace(/-/g, '');
  const b = new Uint8Array(16);
  if (typeof c.getRandomValues === 'function') c.getRandomValues(b);
  else for (let i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256);
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  return Array.from(b, x => x.toString(16).padStart(2, '0')).join('');
};
const uid = p => (p ? p + '_' : '') + uuid4();
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function toast(msg, isErr) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.toggle('err', !!isErr);
  t.classList.add('show');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.remove('show'), isErr ? 4200 : 2200);
}

/* 默认请求超时。**必须存在**：boot() 是串行 await，浏览器侧任何一个请求被挂住
 * （连接池被视频 range 占满、杀软/代理拦截、服务半死）都会让页面永久停在
 * 「载入中… 同步画布…」，而且因为 fetch 不 reject，连 catch 都进不去 —— 表现就是
 * 「画布加载中」无限转。超时把这种情况变成可 catch 的失败，boot 才能给出可见提示。
 * 可覆盖：window.__apiTimeoutMs，或每次调用传 opt.timeoutMs。 */
const API_TIMEOUT_MS = Number(window.__apiTimeoutMs) || 20000;
async function jsonFetch(url, opt = {}) {
  const ms = Number(opt.timeoutMs) > 0 ? Number(opt.timeoutMs) : API_TIMEOUT_MS;
  /* 调用方自己给了 signal 就不抢：那是有意取消（例如切画布），不该被超时掩盖 */
  const ctl = (opt.signal || typeof AbortController === 'undefined') ? null : new AbortController();
  const timer = ctl ? setTimeout(() => ctl.abort(), ms) : null;
  const init = ctl ? { ...opt, signal: ctl.signal } : opt;
  let res;
  try {
    res = await fetch(url, init);
  } catch (e) {
    if (e && e.name === 'AbortError' && ctl) {
      const t = new Error(`请求超时 ${Math.round(ms / 1000)}s：${url}`);
      t.timeout = true;
      throw t;
    }
    throw e;
  } finally {
    if (timer) clearTimeout(timer);
  }
  if (!res.ok) {
    let detail = '';
    try { const d = await res.json(); detail = typeof d.detail === 'string' ? d.detail : JSON.stringify(d.detail || d); } catch (_) { }
    const err = new Error(detail || `HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

/* ---------------------------------- 状态 ---------------------------------- */
const state = {
  canvas: null,
  nodes: [],
  connections: [],
  title: '',
  view: { x: 90, y: 90, s: 1 },
  selId: '',
  panelId: '',
  segId: '',
  wireSel: '',
  imgIndex: {},          // nodeId -> 当前显示第几张
  running: {},           // nodeId -> { startedAt }
  dirty: false,
  saving: false,
  baseUpdatedAt: 0,
  // 左侧节点列表的类型筛选（all / video / image / audio / text），记住上次选择
  sideFilter: (() => {
    try {
      const v = localStorage.getItem('h3.sideFilter');
      return ['all', 'video', 'image', 'audio', 'text'].includes(v) ? v : 'all';
    } catch (e) { return 'all'; }
  })()
};

const nodeById = id => state.nodes.find(n => id && n.id === id);
/* 同 ID 两条节点是数据事故：renderNodes() 用 getElementById 复用同一个 DOM（后者覆盖
 * 前者），而连线端口走 nodeById() 的 find（永远第一条），两边算出来的坐标不一致 ——
 * 卡片被搬到一处、端口留在另一处，画面上就剩「一个端口 + 一根线」的断头。
 * 载入时按 ID 合并，保留第一次出现的那条（与 nodeById 的语义一致），合并后端口、
 * 卡片、下游解析全指同一个位置。 */
function dedupeNodeIds(list) {
  const seen = new Set();
  const nodes = [];
  for (const n of list) {
    const id = n && n.id;
    if (!id) { nodes.push(n); continue; }
    if (seen.has(id)) continue;
    seen.add(id);
    nodes.push(n);
  }
  return { nodes, dropped: list.length - nodes.length };
}
const isGen = n => !!n && ['minimax', 'comfy', 'video', 'generator', 'rh', 'voice'].includes(n.type);
const isVideoGen = n => !!n && (n.type === 'minimax');
const isVoiceGen = n => !!n && (n.type === 'voice');
const connFrom = id => state.connections.filter(c => c.from === id);
const connTo = id => state.connections.filter(c => c.to === id);

/* 节点 vs 素材（用户 2026-11-08 口径：上传的图片/音频/视频是素材，由提示词生成的才是节点）。
   n.nodeKind：'asset'=素材 / 'gen'=生成节点 / 空=老数据，走启发式推断（migrateNodeKinds 会补写落盘）。
   判定优先级：显式 nodeKind > 结构特征（图片生成节点必有 imageModel / prompt / history）。 */
function nodeKindOf(n) {
  if (!n) return '';
  if (n.nodeKind === 'asset' || n.nodeKind === 'gen') return n.nodeKind;
  if (n.type === 'minimax' || n.type === 'voice' || n.type === 'prompt') return 'gen';
  if (n.type === 'output') return 'asset';
  /* type:'image'：有生成语义字段的是生成节点，只装媒体的是素材 */
  if (n.imageModel || String(n.prompt || '').trim() || (Array.isArray(n.history) && n.history.length)) return 'gen';
  if (Array.isArray(n.images) && n.images.length) return 'asset';
  return 'gen';   // 空的 image 卡按「待生成的节点」看待（右键新建图片生成就是这个形状）
}
const isAssetNode = n => nodeKindOf(n) === 'asset';

/* ------------------------------- 节点工具函数 ------------------------------ */
function nodeImages(n) {
  if (!n) return [];
  const out = [];
  if (Array.isArray(n.images)) n.images.forEach(i => { const u = mediaUrl(i); if (u) out.push({ ...i, url: u }); });
  if (n.url && !out.length) out.push({ url: n.url, kind: guessKind(n.url), name: n.name || '' });
  return out;
}
function mediaUrl(it) {
  if (!it) return '';
  if (typeof it === 'string') return it;
  return it.url || it.path || it.src || '';
}
function guessKind(url) {
  const u = String(url || '').split('?')[0].toLowerCase();
  if (/\.(mp4|webm|mov|m4v)$/.test(u)) return 'video';
  if (/\.(mp3|wav|m4a|aac|ogg|flac)$/.test(u)) return 'audio';
  return 'image';
}
function fileKindOf(file) {
  if (!file) return '';
  const type = String(file.type || '').toLowerCase();
  const name = String(file.name || '').toLowerCase();
  if (type.startsWith('video/') || /\.(mp4|webm|mov|m4v)$/.test(name)) return 'video';
  if (type.startsWith('audio/') || /\.(mp3|wav|m4a|aac|ogg|flac)$/.test(name)) return 'audio';
  if (type.startsWith('image/') || /\.(png|jpe?g|webp|gif|bmp|avif)$/.test(name)) return 'image';
  return '';
}
/* ---- 图片节点版本池 ----
   n.images 是唯一真相：第 1 张通常是导入的「最初版本」，之后每次生成/编辑往后追加，
   旧版不删。n.finalUrl 记「最终版」：卡片显示、下游连线只认它。
  旧画布的 n.history 由 migrateImageVersions() 一次性并进来（并完打标记，不会把删掉的图拉回来）。 */
function versionOrigin(m, i) {
  if (m && m.origin) return m.origin;
  return (i === 0 && !(m && m.ts)) ? 'import' : 'gen';
}
function imageVersions(n) {
  if (!n) return [];
  const seen = new Set();
  const list = [];
  nodeImages(n).forEach((m, i) => {
    const u = mediaUrl(m);
    if (!u || seen.has(u)) return;
    seen.add(u);
    list.push({ ...m, url: u, origin: versionOrigin(m, i) });
  });
  return list;
}
/* 没手动指定过最终版时，认最新一版（和「刚生成完看到的那张」一致） */
function finalImageUrl(n) {
  const list = imageVersions(n);
  if (!list.length) return '';
  if (n.finalUrl) {
    const hit = list.find(v => v.url === n.finalUrl);
    if (hit) return hit.url;
  }
  return list[list.length - 1].url;
}
function versionLabel(v, i) {
  return 'v' + (i + 1);
}
function setFinalImage(n, url) {
  if (!n || !url) return;
  if (!imageVersions(n).some(v => v.url === url)) return;
  n.finalUrl = url;
  n.finalPicked = true;   // 手动指定过就不让后续新版本顶掉
  render();
  if (state.panelId === n.id) renderPanel();
  scheduleSave();
  toast('已设为最终版：画布显示与下游连线都用这一张');
}
/* 导入画布里可能把 segments[].result / results[] 写成裸 URL 字符串（不是 {url,kind}）。
   统一成对象，列表封面、合成、版本池才都认；返回是否改过，改过就存盘。 */
function migrateSegmentResults(n) {
  if (!n || !Array.isArray(n.segments)) return false;
  let changed = false;
  n.segments.forEach(s => {
    if (!s || typeof s !== 'object') return;
    if (typeof s.result === 'string') {
      const url = s.result;
      s.result = { url, kind: guessKind(url) || 'video', name: '' };
      changed = true;
    }
    if (Array.isArray(s.results)) {
      let hit = false;
      const fixed = s.results.map(r => {
        if (typeof r !== 'string') return r;
        hit = true;
        return { url: r, kind: guessKind(r) || 'video', name: '', prompt: s.prompt || '' };
      });
      if (hit) { s.results = fixed; changed = true; }
    }
  });
  return changed;
}

/* 节点/素材区分（2026-11-08）：老画布按 nodeKindOf 的启发式补写 n.nodeKind 落盘，
   新数据在创建时就带这个字段。显式字段优先，启发式只补空，天然幂等。 */
function migrateNodeKinds(n) {
  if (!n || !n.id) return false;
  const k = nodeKindOf(n);
  if (n.nodeKind === k) return false;
  n.nodeKind = k;
  return true;
}

/*旧画布升级：history 里的生成记录并进 images、补来源标记、补最终版指针。
   只跑一次（n.versionsMigrated 落盘），之后手删的版本不会被历史拉回来。 */
function migrateImageVersions(n) {
  if (!n || n.versionsMigrated) return false;
  if (n.type !== 'output' && n.type !== 'image') return false;
  if (!Array.isArray(n.images)) n.images = [];
  const seen = new Set(n.images.map(m => mediaUrl(m)).filter(Boolean));
  const hist = Array.isArray(n.history) ? n.history.filter(h => h && h.url) : [];
  const byUrl = new Map(hist.map(h => [h.url, h]));
  n.images.forEach((m, i) => {
    const u = mediaUrl(m);
    if (!u || typeof m !== 'object') return;
    const h = byUrl.get(u);
    if (h) {
      if (!m.ts && h.ts) m.ts = h.ts;
      if (!m.prompt && h.prompt) m.prompt = h.prompt;
      if (!m.model && h.model) m.model = h.model;
      if (m.seed == null && h.seed != null) m.seed = h.seed;
      m.origin = 'gen';
    } else if (!m.origin) {
      m.origin = i === 0 ? 'import' : 'gen';
    }
  });
  hist.forEach(h => {
    const u = String(h.url);
    if (seen.has(u)) return;
    seen.add(u);
    n.images.push({
      url: u, kind: 'image', name: h.name || '', ts: h.ts || 0,
      prompt: h.prompt || '', model: h.model || '', seed: h.seed, origin: 'gen'
    });
  });
  // 之前没有最终版概念：一段时间的卡片显示的是最后一张，就沿用这个默认
  if (!n.finalUrl && n.images.length > 1) n.finalUrl = mediaUrl(n.images[n.images.length - 1]);
  n.versionsMigrated = true;
  return true;
}
function primaryMedia(n) {
  const list = nodeImages(n);
  if (!list.length) return null;
  if (n.finalUrl) {
    const fin = list.find(m => mediaUrl(m) === n.finalUrl);
    if (fin) return fin;
  }
  const idx = clamp(state.imgIndex[n.id] || 0, 0, list.length - 1);
  return list[idx];
}
function segOf(n, create) {
  if (!n) return null;
  if (!Array.isArray(n.segments) || !n.segments.length) {
    if (!create) return null;
    n.segments = [{
      id: 'seg_' + (n.id || uid('n')).slice(-8), start: 0,
      duration: Number(n.duration || 5) || 5,
      prompt: '', aspectRatio: n.aspectRatio || '16:9',
      megapixels: Number(n.megapixels || MP_DEFAULT) || MP_DEFAULT,
      refs: [], result: null, results: [], trimIn: 0, trimOut: Number(n.duration || 5) || 5
    }];
    n.selectedSegmentId = n.segments[0].id;
  }
  const id = state.segId && n.segments.some(s => s.id === state.segId) ? state.segId : '';
  return n.segments.find(s => s.id === (id || n.selectedSegmentId)) || n.segments[0];
}
function promptOf(n) {
  if (!n) return '';
  if (isVideoGen(n)) return segOf(n, false)?.prompt || n.prompt || '';
  return n.prompt || n.text || '';
}
function setPromptOf(n, text) {
  if (!n) return;
  if (isVideoGen(n)) { const s = segOf(n, true); s.prompt = text; }
  else if (n.type === 'prompt') n.text = text;
  else n.prompt = text;
}

/* ------------- 富文本提示框：<Picture N> / <Video N> / <Audio N> 行内 chip ------------- */
const REF_TOKEN_RE = /<(Picture|Video|Audio)\s+(\d+)>/gi;

/* 当前节点可用的参考素材：<Picture 1> = 第 1 张连线图片，<Audio 1> = 第 1 条参考音频 */
const promptRefSig = new Map();
function promptRefUrls(n, kind) {
  if (!n) return [];
  try {
    // 与 upstreamMedia() 同序：图片=非视频/非音频，其余按 kind 精确匹配
    const hit = kind === 'video' || kind === 'audio'
      ? (r => r.kind === kind)
      : (r => r.kind !== 'video' && r.kind !== 'audio');
    return upstreamRefList(n.id).filter(hit).map(r => r.url).filter(Boolean);
  } catch (e) {
    return [];
  }
}
function promptImageThumbs(n) { return promptRefUrls(n, 'picture'); }
/* 这段提示词里有几处引用是「悬空」的：编号超过节点实际接到的素材数。
 * 只数旧画布写法（{{Mixed N}} / (Mixed N)）—— <Picture 9> 是引擎原生语法，
 * 用户可能就想先写编号、稍后再接图，那种不该在这里被判成缺。 */
function refLackCount(n, text) {
  if (!n || typeof text !== 'string' || !text) return 0;
  const urls = {
    picture: promptRefUrls(n, 'picture'),
    video: promptRefUrls(n, 'video'),
    audio: promptRefUrls(n, 'audio')
  };
  let lack = 0;
  promptTokens(text).forEach(tk => {
    if (tk.text == null && tk.src && !(urls[tk.ref] || [])[tk.idx - 1]) lack++;
  });
  return lack;
}
/* 走服务端 webp 预览（带磁盘缓存）的两类地址：
   /assets/...  本地素材库
   /api/view     ComfyUI 导入的图 —— 服务端会先在本地资源库/ComfyUI 安装目录里找同名文件，
                 找到就直接缩，找不到才回源下载；这里不做额外判断，回源那种情况由
                 卡片上的 data-src 兜底换回原图。
   外部 http 图一律原样返回。 */
function thumbUrlFor(url, w) {
  if (!url) return '';
  return /^\/assets\//.test(url) || /^\/api\/view(\b|$)/.test(url)
    ? `/api/media-preview?url=${encodeURIComponent(url)}&w=${w}`
    : url;
}
/* src 是这枚 chip 在用户原文里的写法（旧画布的 `{{Mixed 1}}`）。带上它以后，
 * 序列化时原样写回去 —— 转换只是「显示 + 提交」两件事，不该顺手改掉画布上的原文。 */
function promptChipHtml(kind, index, url, src, missing) {
  const k = kind === 'audio' || kind === 'video' ? kind : 'picture';
  const keep = src ? ` data-ref-src="${esc(src)}"` : '';
  /* 缺素材分支：这段提示词引用了第 N 份素材，节点上却没有第 N 份（少连线 / 编号写大了）。
   * 原来这种情况退回纯文本 {{Mixed 3}}，混在一排缩略图 chip 中间根本看不出谁缺；
   * 给一枚虚线 chip，缺几处一眼能数出来。原文照样靠 data-ref-src 原样写回。 */
  if (missing) {
    const lack = k === 'audio' ? '缺音' : k === 'video' ? '缺片' : '缺图';
    return `<span class="h3-pchip is-missing" contenteditable="false" data-ref="${index}"`
      + ` data-ref-kind="${k}" data-ref-url="" data-ref-missing="1"${keep}`
      + ` title="第 ${index} 份${k === 'audio' ? '参考音频' : k === 'video' ? '参考视频' : '参考图'}不存在：这个节点接的素材不够 ${index} 份">`
      + `<em>P${index}</em><u>${lack}</u></span>`;
  }
  if (k === 'picture') {
    const thumb = thumbUrlFor(url, 96);
    return `<span class="h3-pchip" contenteditable="false" data-ref="${index}" data-ref-kind="picture" data-ref-url="${esc(url)}"${keep}>`
      + `<img src="${esc(thumb)}" data-src="${esc(url)}" alt=""><em>P${index}</em></span>`;
  }
  const ico = k === 'audio' ? ICON.audio : ICON.video;
  return `<span class="h3-pchip ${k === 'audio' ? 'h3-achip' : 'h3-vchip'}" contenteditable="false"`
    + ` data-ref="${index}" data-ref-kind="${k}" data-ref-url="${esc(url)}"${keep}>`
    + `<i class="h3-pchip-ico">${ico}</i><em>${k === 'audio' ? 'A' : 'V'}${index}</em></span>`;
}
/* 一次扫完两种写法：H3 的 <Picture 1>，以及旧画布的 {{Mixed 1}}（开关关掉时只认前者）。
   返回 [{text}] 与 [{ref, idx, src, raw}] 混排的数组，两个渲染入口共用，
   免得「正则扫一遍」这件事在编辑器/粘贴两条路上各写一份、慢慢走样。 */
const PROMPT_TOKEN_RE = /<(Picture|Video|Audio)\s+(\d{1,3})>|\{\{\s*(Mixed|Image|Img|Picture|Ref|Video|Audio|Voice)\s*(\d{1,3})\s*\}\}|[（(]\s*(Mixed|Image|Img|Picture|Ref|Video|Audio|Voice)\s*(\d{1,3})\s*[)）]/gi;
function promptTokens(text) {
  const src = typeof text === 'string' ? text : '';
  const conv = refConvertOn();
  const re = new RegExp(PROMPT_TOKEN_RE.source, 'gi');
  const out = [];
  let last = 0, m;
  while ((m = re.exec(src))) {
    if (m.index > last) out.push({ text: src.slice(last, m.index) });
    const raw = m[0];
    if (m[1]) {
      out.push({ ref: m[1].toLowerCase(), idx: Number(m[2]), src: '', raw });
    } else {
      /* 两种旧写法共用一套处理：{{Mixed 1}} 在第 3/4 组，(Mixed 1) 在第 5/6 组 */
      const tagName = m[3] || m[5];
      const idx = Number(m[4] || m[6]);
      if (conv && tagName && idx >= 1 && idx <= 32) {
        out.push({
          ref: PROMPT_REF_ALIAS[tagName.toLowerCase()].toLowerCase(),
          idx, src: raw, raw
        });
      } else {
        out.push({ text: raw });      // 开关关掉 / 编号越界：原样留着
      }
    }
    last = m.index + raw.length;
  }
  if (last < src.length) out.push({ text: src.slice(last) });
  return out;
}

function serializePromptNode(root) {
  let out = '';
  [...root.childNodes].forEach((ch, i) => {
    if (ch.nodeType === 3) out += ch.textContent;
    else if (ch.nodeType !== 1) return;
    else if (ch.classList && ch.classList.contains('h3-pchip')) {
      // 有原文就写原文：用户写的 {{Mixed 1}} 不该因为「显示成缩略图」就被改掉
      if (ch.dataset.refSrc) { out += ch.dataset.refSrc; return; }
      const k = ch.dataset.refKind;
      const tag = k === 'audio' ? 'Audio' : k === 'video' ? 'Video' : 'Picture';
      out += `<${tag} ${ch.dataset.ref}>`;
    }
    else if (ch.tagName === 'BR') out += '\n';
    else {
      if (i > 0 && out && !out.endsWith('\n')) out += '\n';
      const inner = serializePromptNode(ch);
      // 回车产生的空块（<div><br></div>）只算一个换行，别叠成两个
      if (!(i > 0 && !inner.replace(/\n/g, ''))) out += inner;
    }
  });
  return out;
}
function promptTextOf(box) {
  if (!box) return '';
  if ('value' in box) return box.value;
  return serializePromptNode(box);
}

/* 浏览器复制 chip 时只会留下可见文本（P1 / V2 / A1），而且常常被塞成单独一行。
   粘贴时把这些「裸引用」按目标节点的参考图还原成 <Picture n>；只有该编号确实
   指向一张图时才换，避免把正文里正常的 P1 吃掉。 */
function normalizePlainRefs(text, urls) {
  const tagOf = { P: 'Picture', V: 'Video', A: 'Audio' };
  const kindOf = { P: 'picture', V: 'video', A: 'audio' };
  return String(text).replace(/(^|\n)[ \t]*([PVA])(\d{1,2})[ \t]*(?=\n|$)/g,
    (all, lead, ch, num) => {
      const kind = kindOf[ch];
      const idx = Number(num);
      return (urls[kind] || [])[idx - 1] ? `${lead}<${tagOf[ch]} ${idx}>` : all;
    });
}

/* 纯文本 → 提示词节点树：<Picture 3> 这类引用要还原成行内 chip（缩略图），
   否则从别的画布/节点复制过来只会剩一串 P1。
   目标节点没有第 n 张参考图时保留字面量，别造一个点不开的空 chip。 */
function promptTextNodes(n, text) {
  const urls = {
    picture: promptRefUrls(n, 'picture'),
    video: promptRefUrls(n, 'video'),
    audio: promptRefUrls(n, 'audio')
  };
  text = normalizePlainRefs(text, urls);
  const nodes = [];
  const pushText = s => {
    if (!s) return;
    String(s).split(/\r?\n/).forEach((part, i) => {
      if (i) nodes.push(document.createElement('br'));
      if (part) nodes.push(document.createTextNode(part));
    });
  };
  promptTokens(text).forEach(tk => {
    if (tk.text != null) { pushText(tk.text); return; }
    const url = urls[tk.ref][tk.idx - 1];
    if (!url) { pushText(tk.raw); return; }
    const tpl = document.createElement('template');
    tpl.innerHTML = promptChipHtml(tk.ref, tk.idx, url, tk.src);
    nodes.push(tpl.content.firstChild);
  });
  return nodes;
}
function togglePromptEmpty(box) {
  if (!box) return;
  const empty = !serializePromptNode(box).trim() && !box.querySelector('.h3-pchip');
  box.classList.toggle('is-empty', empty);
}
function renderPromptEditor(n, text) {
  const box = $('#promptBox');
  if (!box) return;
  const src = String(text ?? '');
  if ('value' in box) { box.value = src; return; }
  const urls = {
    picture: promptRefUrls(n, 'picture'),
    video: promptRefUrls(n, 'video'),
    audio: promptRefUrls(n, 'audio')
  };
  let html = '';
  promptTokens(src).forEach(tk => {
    if (tk.text != null) { html += esc(tk.text); return; }
    const url = urls[tk.ref][tk.idx - 1];
    if (url) html += promptChipHtml(tk.ref, tk.idx, url, tk.src);
    else if (tk.src) html += promptChipHtml(tk.ref, tk.idx, '', tk.src, true);
    else html += esc(tk.raw);
  });
  box.innerHTML = html;
  togglePromptEmpty(box);
}
function setPromptText(n, text) {
  const box = $('#promptBox');
  if (!box) return;
  const val = String(text ?? '');
  if ('value' in box) box.value = val;
  else renderPromptEditor(n, val);
  togglePromptEmpty(box);
}
function currentRange() {
  const sel = window.getSelection();
  return sel && sel.rangeCount ? sel.getRangeAt(0) : null;
}
function textBeforeRange(range, root) {
  try {
    const pre = range.cloneRange();
    pre.selectNodeContents(root);
    pre.setEnd(range.startContainer, range.startOffset);
    return pre.toString();
  } catch (e) {
    return '';
  }
}
function insertNodesAtCaret(nodes) {
  const box = $('#promptBox');
  const sel = window.getSelection();
  if (!box || !sel) return;
  let range;
  if (!sel.rangeCount || !box.contains(sel.anchorNode)) {
    range = document.createRange();
    range.selectNodeContents(box);
    range.collapse(false);
    sel.removeAllRanges();
    sel.addRange(range);
  } else {
    range = sel.getRangeAt(0);
  }
  range.deleteContents();
  const frag = document.createDocumentFragment();
  nodes.forEach(nd => nd && frag.appendChild(nd));
  const lastNode = frag.lastChild;
  range.insertNode(frag);
  if (lastNode) {
    const after = document.createRange();
    after.setStartAfter(lastNode);
    after.collapse(true);
    sel.removeAllRanges();
    sel.addRange(after);
  }
}

/* @ 选择参考图（像 seedance / 即梦那样直接选图） */
let mentionEl = null;
let mentionItems = [];
let mentionIndex = 0;
let mentionLen = 0;

function closeMention() {
  if (mentionEl) mentionEl.hidden = true;
  mentionItems = [];
  mentionIndex = 0;
  mentionLen = 0;
}
function mentionOpen() {
  return !!(mentionEl && !mentionEl.hidden && mentionItems.length);
}
function ensureMentionEl() {
  if (mentionEl) return mentionEl;
  mentionEl = document.createElement('div');
  mentionEl.className = 'h3-mention';
  mentionEl.hidden = true;
  // mousedown 而不是 click：别让输入框先失焦，选区丢了就插不进去
  mentionEl.addEventListener('mousedown', e => {
    const it = e.target.closest('[data-mention-index]');
    if (!it) return;
    e.preventDefault();
    insertMentionRef(Number(it.dataset.mentionIndex));
  });
  document.body.appendChild(mentionEl);
  return mentionEl;
}
function mentionAtCaret() {
  const box = $('#promptBox');
  const sel = window.getSelection();
  if (!box || !sel || !sel.rangeCount || !box.contains(sel.anchorNode)) return null;
  const range = sel.getRangeAt(0);
  if (!range.collapsed) return null;
  const before = textBeforeRange(range, box);
  // 中文标点后面紧跟 @ 也要能弹（所以不要求 @ 前是空白）
  const m = /@([^\s@]{0,10})$/.exec(before);
  if (!m) return null;
  return { query: m[1] || '', len: 1 + (m[1] || '').length, range };
}
function maybeOpenMention(n) {
  const hit = mentionAtCaret();
  if (!hit) { closeMention(); return; }
  const thumbs = promptImageThumbs(n);
  if (!thumbs.length) { closeMention(); return; }
  const q = hit.query.trim();
  const items = thumbs.map((url, i) => ({ index: i + 1, url }))
    .filter(it => !/^\d+$/.test(q) || String(it.index).startsWith(q));
  if (!items.length) { closeMention(); return; }
  mentionItems = items;
  mentionIndex = 0;
  mentionLen = hit.len;
  const el = ensureMentionEl();
  el.innerHTML = `<div class="h3-mention-head">插入参考图 · ↑↓ 选择 / Enter 确认</div>`
    + items.map((it, i) => `<div class="h3-mention-item${i === 0 ? ' on' : ''}" data-mention-index="${it.index}">
        <img src="${esc(thumbUrlFor(it.url, 96))}" data-src="${esc(it.url)}" alt="">
        <b>Picture ${it.index}</b><small>P${it.index}</small>
      </div>`).join('');
  el.hidden = false;
  const boxRect = $('#promptBox').getBoundingClientRect();
  const caret = hit.range.getBoundingClientRect();
  // 光标滚出可视区时 rect 会跑到屏幕外，这时退回到输入框左下角锚定
  const inView = caret && caret.bottom > boxRect.top && caret.bottom <= boxRect.bottom + 1;
  const ax = inView ? caret.left : boxRect.left;
  const ay = inView ? caret.bottom : boxRect.bottom;
  const left = clamp(ax, 8, innerWidth - el.offsetWidth - 8);
  let top = ay + 6;
  if (top + el.offsetHeight > innerHeight - 8) top = Math.max(8, ay - el.offsetHeight - 10);
  el.style.left = left + 'px';
  el.style.top = top + 'px';
}
function moveMention(delta) {
  if (!mentionItems.length) return;
  mentionIndex = (mentionIndex + delta + mentionItems.length) % mentionItems.length;
  mentionEl.querySelectorAll('.h3-mention-item').forEach((el, i) => el.classList.toggle('on', i === mentionIndex));
  const on = mentionEl.querySelector('.h3-mention-item.on');
  if (on) on.scrollIntoView({ block: 'nearest' });
}
/* 删掉光标前的 @query 这几个字符 */
function deleteBackChars(len) {
  const sel = window.getSelection();
  if (!sel || !sel.rangeCount) return;
  const r = sel.getRangeAt(0);
  if (!r.collapsed) { r.deleteContents(); return; }
  const node = r.startContainer;
  if (node.nodeType === 3 && r.startOffset > 0) {
    const n = Math.min(len, r.startOffset);
    const del = document.createRange();
    del.setStart(node, r.startOffset - n);
    del.setEnd(node, r.startOffset);
    del.deleteContents();
    del.collapse(true);
    sel.removeAllRanges();
    sel.addRange(del);
  }
}
function insertMentionRef(index) {
  const n = nodeById(state.panelId);
  const box = $('#promptBox');
  if (!n || !box) { closeMention(); return; }
  const url = promptImageThumbs(n)[index - 1];
  if (!url) { closeMention(); return; }
  const len = mentionLen;
  closeMention();
  box.focus();
  deleteBackChars(len);
  const before = textBeforeRange(currentRange(), box);
  const pad = before && !/\s$/.test(before) ? ' ' : '';
  const tpl = document.createElement('template');
  tpl.innerHTML = promptChipHtml('picture', index, url);
  const nodes = [];
  if (pad) nodes.push(document.createTextNode(pad));
  nodes.push(tpl.content.firstChild, document.createTextNode(' '));
  insertNodesAtCaret(nodes);
  togglePromptEmpty(box);
  setPromptOf(n, promptTextOf(box));
  updatePromptFoot();
  scheduleSave();
  toast(`已插入 Picture ${index}`);
}

/* chip 悬停大图预览 */
let refPeekEl = null;
let refPeekTimer = null;
function ensurePeekEl() {
  if (refPeekEl) return refPeekEl;
  refPeekEl = document.createElement('div');
  refPeekEl.className = 'h3-ref-peek';
  refPeekEl.hidden = true;
  document.body.appendChild(refPeekEl);
  return refPeekEl;
}
function showRefPeek(chip, x, y) {
  const url = chip.dataset.refUrl || '';
  if (!url) return;
  const kind = chip.dataset.refKind === 'audio' || chip.dataset.refKind === 'video' ? chip.dataset.refKind : 'picture';
  const el = ensurePeekEl();
  if (kind === 'picture') {
    el.innerHTML = `<img src="${esc(thumbUrlFor(url, 720))}" data-src="${esc(url)}" alt="">`
      + `<span>Picture ${esc(chip.dataset.ref)} · 输入 @ 可换一张</span>`;
  } else {
    const tag = kind === 'audio' ? 'Audio' : 'Video';
    el.innerHTML = `<div class="h3-peek-ref">${kind === 'audio' ? ICON.audio : ICON.video}`
      + `<b>${tag} ${esc(chip.dataset.ref)}</b><span>参考${kind === 'audio' ? '音频' : '视频'}</span></div>`;
  }
  el.hidden = false;
  const w = el.offsetWidth, h = el.offsetHeight;
  el.style.left = clamp(x + 14, 8, innerWidth - w - 8) + 'px';
  el.style.top = clamp(y - h - 12, 8, innerHeight - h - 8) + 'px';
}
function hideRefPeek() {
  clearTimeout(refPeekTimer);
  if (refPeekEl) refPeekEl.hidden = true;
}
function aspectOf(n) {
  const s = isVideoGen(n) ? segOf(n, false) : null;
  return s?.aspectRatio || n.aspectRatio || '16:9';
}
function mpOf(n) {
  const s = isVideoGen(n) ? segOf(n, false) : null;
  return Number(s?.megapixels || n.megapixels || MP_DEFAULT) || MP_DEFAULT;
}
function durationOf(n) {
  const s = isVideoGen(n) ? segOf(n, false) : null;
  return Number(s?.duration || n.duration || 5) || 5;
}
function h3Pixels(mp) {
  const t = MP_OPTIONS.find(o => Math.abs(o.v - Number(mp)) < 0.001);
  return t ? t.t : Math.round(Number(mp) * 1000) + 'P';
}
/* 按比例 + 长边换算 latent 宽高（短边对齐 8 像素）。
   「保持原图比例」是个非 W:H 的特殊值：它不在这里算（要用底图真实尺寸），
   这里只兜底成方形，避免 NaN 顺着 width/height 传到 compose。真正的换算在
   runImage 里量到底图后走 sourceDims()。 */
function fitDims(r, L) {
  return r >= 1
    ? { w: L, h: Math.round(L / r / 8) * 8 }
    : { w: Math.round(L * r / 8) * 8, h: L };
}
function imgDims(ratio, longSide) {
  const L = Number(longSide) || 1024;
  const [rw, rh] = String(ratio).split(':').map(Number);
  if (!rw || !rh) return { w: L, h: L };
  return fitDims(rw / rh, L);
}
/* 保持原图比例：用底图真实像素宽高比 + 当前清晰度档（长边）算 latent 宽高。
   与 imgDims 同一套短边对齐规则，-only 比例来源不同（实测像素 vs 枚举字符串）。
   longSide 传 0 表示清晰度也是「原图」：直接用底图自己的长边（不缩放），
   只夹到目录声明的 4096 上限，避免 8K 原图把显存撑爆。 */
function sourceDims(w, h, longSide) {
  const sw = Number(w), sh = Number(h);
  if (!sw || !sh) return null;
  const L = Number(longSide) > 0 ? Number(longSide) : Math.max(sw, sh);
  return fitDims(sw / sh, Math.min(L, 4096));
}
function rectOf(n) {
  return { x: Number(n.x || 0), y: Number(n.y || 0), w: cardSize(n).w, h: cardSize(n).h + 24 };
}
function cardSize(n) {
  const kind = cardKind(n);
  if (kind === 'video') return sized(n, 430, 242);
  if (kind === 'text') return { w: 300, h: 110 };
  if (kind === 'audio') return sized(n, 332, 168);
  return sized(n, 332, 220);
}
/* 手动拖过右下角缩放柄就用节点自己的尺寸（cardW/cardH），否则用默认卡片尺寸 */
function sized(n, w, h) {
  const cw = Number(n && n.cardW), ch = Number(n && n.cardH);
  return {
    w: Math.round(clamp(cw > 0 ? cw : w, 160, 1600)),
    h: Math.round(clamp(ch > 0 ? ch : h, 100, 1600))
  };
}
function cardKind(n) {
  if (!n) return 'image';
  if (isVideoGen(n)) return 'video';
  if (isVoiceGen(n)) return 'audio';
  if (n.type === 'prompt') return 'text';
  const m = primaryMedia(n);
  if (m && (m.kind === 'video' || guessKind(m.url) === 'video')) return 'video';
  if (m && (m.kind === 'audio' || guessKind(m.url) === 'audio')) return 'audio';
  return 'image';
}

/* 视频节点的成片来源：优先自己 segment 的结果，其次下游 output 节点 */
function videoResultOf(n) {
  if (!n) return null;
  if (isVideoGen(n)) {
    const s = segOf(n, false);
    const r = s?.result || (Array.isArray(s?.results) ? s.results[0] : null);
    if (r) { const u = mediaUrl(r); if (u) return { url: u, kind: 'video', name: r.name || '' }; }
    const out = downstreamOutput(n.id);
    // 共享汇总节点（多个生成节点都连同一个 output）不属于任何单个节点，
    // 否则一个单元出片后，所有还没出片的单元都会显示这条视频。
    if (out) {
      const fanIn = connTo(out.id).filter(c => { const f = nodeById(c.from); return f && isGen(f); }).length;
      const m = fanIn <= 1 ? nodeImages(out).find(i => (i.kind || guessKind(i.url)) === 'video') : null;
      if (m) return m;
    }
    return null;
  }
  const m = primaryMedia(n);
  return m;
}
/* 生成节点的「成片」下游：还被别的节点引用的 output 是素材，不能当成这一镜的结果。
   否则从生成节点误连到一张图片后，下一次出片会把生成的视频直接覆盖到那张素材上。 */
function downstreamOutput(genId) {
  const c = connFrom(genId).find(c => {
    const t = nodeById(c.to);
    if (!t || t.type !== 'output') return false;
    return !state.connections.some(x => x.from === t.id);
  });
  return c ? nodeById(c.to) : null;
}

/* ----------------------------- 单镜头生成历史 ----------------------------- */
/* 该镜头所有版本，新的在前（全部保留，不做条数截断） */
function segVersions(n) {
  const s = segOf(n, false);
  if (!s) return [];
  const list = Array.isArray(s.results) ? s.results.filter(r => r && (r.url || r.path)) : [];
  if (!list.length && s.result && (s.result.url || s.result.path)) list.push(s.result);
  return list;
}
function versionName(n, index) {
  return 'v' + (segVersions(n).length - index);
}
/* 当前最终输出的 url（历史里可能只是其中一个版本） */
function finalVideoUrl(n) {
  const s = segOf(n, false);
  const r = s && (s.result || (Array.isArray(s.results) ? s.results[0] : null));
  return r ? mediaUrl(r) : '';
}
function setFinalVersion(n, url) {
  const seg = segOf(n, true);
  const hit = segVersions(n).find(r => mediaUrl(r) === url);
  if (!hit) return;
  seg.result = { url: hit.url, kind: 'video', name: hit.name || '' };
  seg.finalPicked = true;
  const out = downstreamOutput(n.id);
  if (out) out.images = [{ url: hit.url, kind: 'video', name: `${n.id} · ${seg.duration || n.duration || ''}s` }];
  render();
  if (state.panelId === n.id) renderPanel();
  saveNow();
  toast('已设为最终输出');
}

/* 上游参考素材明细：按连线顺序铺开，每张图/每条视频音频一条，
   带上「来自哪条连线、哪个素材节点的第几张」——换顺序就是改这两层顺序 */
function upstreamRefList(genId) {
  const out = [];
  connTo(genId).forEach(c => {
    const src = nodeById(c.from);
    if (!src) return;
    // 版本化节点（生成/编辑过多次）：下游只吃「最终版」这一张，
    // 历史版本不该变成 P1..Pn 多张参考图（同一个提示词会突然多出几张图）
    const fin = src.finalUrl ? finalImageUrl(src) : '';
    const picked = fin ? nodeImages(src).filter(m => mediaUrl(m) === fin) : [];
    (picked.length ? picked : nodeImages(src)).forEach((m, idx) => {
      const url = mediaUrl(m);
      if (!url) return;
      out.push({
        url,
        kind: m.kind || guessKind(url),
        name: m.name || m.label || '',
        connId: c.id,
        srcId: src.id,
        imgIndex: idx,
        media: m
      });
    });
  });
  return out;
}

/* 上游参考素材（按连线顺序，不在读取时截断：超限由生成前统一报错，避免静默丢素材） */
function upstreamMedia(genId) {
  const res = { images: [], videos: [], audios: [] };
  upstreamRefList(genId).forEach(r => {
    if (r.kind === 'video') res.videos.push(r.media);
    else if (r.kind === 'audio') res.audios.push(r.media);
    else res.images.push(r.media);
  });
  res.total = res.images.length + res.videos.length + res.audios.length;
  res.over = overRefLimit(res);
  return res;
}

function overRefLimit(up) {
  const over = [];
  if (up.images.length > MAX_REF_IMAGE) over.push(`图 ${up.images.length}/${MAX_REF_IMAGE}`);
  if (up.videos.length > MAX_REF_VIDEO) over.push(`视频 ${up.videos.length}/${MAX_REF_VIDEO}`);
  if (up.audios.length > MAX_REF_AUDIO) over.push(`音频 ${up.audios.length}/${MAX_REF_AUDIO}`);
  if (up.total > MAX_REF_TOTAL) over.push(`合计 ${up.total}/${MAX_REF_TOTAL}`);
  return over;
}

/* H3 帧网格：每镜必须是 17k+5 帧（24fps），把秒数换算成实际帧与时长。
   必须**向上**补到网格：模板 224 的表达式是 n + (5 - n%17)%17，向下取整会显示
   比实际短的时长（14s 显示 13.67s，实际 345 帧 14.38s），用户按显示对不上片子。 */
function h3FramePlan(sec) {
  const target = Math.max(5, Math.round((Number(sec) || 5) * H3_FPS));
  const frames = 17 * Math.ceil((target - 5) / 17) + 5;
  return { frames, seconds: +(frames / H3_FPS).toFixed(2) };
}

/* 提示词里的 <Picture n> / <Video n> / <Audio n> 引用检查 */
/* 提示词里的参考素材引用：旧画布的 {{Mixed N}} 与 H3 的 <Picture N> 是同一件事。
   画布上保留用户原文，只在提交前改写 —— 这里先把两种写法统一认出来，
   否则 `{{Mixed 2}}` 会被当成「没引用任何参考图」，既不校验越界也会误报。
   服务端 resource_spec / h3_engine 还会再转一次（前端只负责显示与拦截）。 */
const PROMPT_REF_ALIAS = {
  mixed: 'Picture', image: 'Picture', img: 'Picture',
  picture: 'Picture', ref: 'Picture', video: 'Video',
  audio: 'Audio', voice: 'Audio'
};
/* 旧画布引用改写成 H3 写法。两种写法都认：
     {{Mixed 1}}（双花括号，旧画布原生）与 (Mixed 1) / （Mixed 1）（圆括号，
     多半是粘贴时被转掉的）—— 语义一样，都是「第 N 张参考图」。 */
function promptRefNormalize(text) {
  if (typeof text !== 'string') return '';
  if (text.indexOf('{{') < 0 && text.indexOf('(') < 0 && text.indexOf('（') < 0) return text;
  const swap = (all, tag, num) => {
    const i = Number(num);
    if (!(i >= 1 && i <= 32)) return all;
    return '<' + PROMPT_REF_ALIAS[String(tag).toLowerCase()] + ' ' + i + '>';
  };
  return text
    .replace(/\{\{\s*(mixed|image|img|picture|ref|video|audio|voice)\s*(\d{1,3})\s*\}\}/gi, swap)
    .replace(/[（(]\s*(mixed|image|img|picture|ref|video|audio|voice)\s*(\d{1,3})\s*[)）]/gi, swap);
}
/* 「H3 转换」开关（面板工具栏上那颗按钮，记在本机）：
   开 —— 提示框里 {{Mixed 1}} 显示成 P1 缩略图，提交给 ComfyUI 前改写成 <Picture 1>；
   关 —— 认不出也不改，原文一个字不动地进去。
   默认开：画布上多数提示词是从旧画布搬过来的，不转就是一堆 {{...}} 直送工作流。
   关掉是有正经用处的：外部接口模板里的 {{prompt}} / {{refs.images.0}} 长得像，
   虽然白名单已经挡住，但有人就是想让原文原样过去。 */
const REF_CONVERT_KEY = 'h3.refConvert';
function refConvertOn() {
  try { return localStorage.getItem(REF_CONVERT_KEY) !== '0'; } catch (e) { return true; }
}
function setRefConvert(on) {
  try { localStorage.setItem(REF_CONVERT_KEY, on ? '1' : '0'); } catch (e) { }
}
/* 提交前的唯一入口：开关关掉时一个字都不动 */
function promptForEngine(text) {
  const src = typeof text === 'string' ? text : '';
  return refConvertOn() ? promptRefNormalize(src) : src;
}
/* 面板脚注用：这段提示词里有几处待转换的旧画布引用 */
function mixedRefCount(text) {
  /* 双花括号和圆括号都是旧画布引用：{{Mixed 1}} 与 (Mixed 1) 语义一样 */
  if (typeof text !== 'string') return 0;
  if (text.indexOf('{{') < 0 && text.indexOf('(') < 0 && text.indexOf('（') < 0) return 0;
  const re = /\{\{\s*(?:mixed|image|img|picture|ref|video|audio|voice)\s*\d{1,3}\s*\}\}|[（(]\s*(?:mixed|image|img|picture|ref|video|audio|voice)\s*\d{1,3}\s*[)）]/gi;
  return (text.match(re) || []).length;
}

function h3RefUsage(text) {
  const src = promptRefNormalize(text);
  const pick = tag => {
    const out = [];
    const re = new RegExp('<' + tag + '\\s*(\\d+)>', 'gi');
    let m;
    while ((m = re.exec(src))) out.push(Number(m[1]));
    return out;
  };
  return { images: pick('Picture'), videos: pick('Video'), audios: pick('Audio') };
}

/* 上传到 ComfyUI 前先让后端确认 input 里真有这份素材。
 *
 * 以前这里看到 /api/view?filename=...&type=input 就直接把文件名交给 ComfyUI，
 * 假定它一定在 input 目录里。实际两种情况都会失败：ComfyUI 清理过 input，
 * 或者画布是从别处导入的（素材只落在本项目 assets/）。报错信息是
 * `LoadImage: Custom validation failed（Invalid image file）`，看着像图片坏了，
 * 其实文件好好的，只是 ComfyUI 那边没有。
 * 后端 /api/upload/ensure 按「同名 + 同大小」复用，否则覆盖上传（overwrite=true），
 * 返回真正可用的 ComfyUI 文件名；本地文件读流式上传，不整读进内存。 */
async function uploadToComfy(url, n) {
  const data = await jsonFetch('/api/upload/ensure', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    /* 带上渠道：上传发生在建任务之前，后端不能靠任务反推该传到哪台机器。
       不给（老调用点）就是跟随全局默认渠道，与后端 `channel_keys('')` 同口径。 */
    body: JSON.stringify({ url: url, channel_id: channelOf(n) })
  });
  const got = data && data.comfy_name;
  if (!got) throw new Error('素材上传失败');
  return got;
}

/* 节点上选的执行渠道；空 = 跟随全局默认渠道（与 app_exec.channel_keys 同口径）。 */
function channelOf(n) {
  return String((n && n.channelId) || '').trim();
}

/* ---------------------------------- 渲染 ---------------------------------- */
const nodeLayer = $('#nodeLayer');
const wireLayer = $('#wireLayer');

let wfScale = -1;
function applyView() {
  const v = state.view;
  $('#world').style.transform = `translate3d(${v.x}px,${v.y}px,0) scale(${v.s})`;
  /* 连线层已经移出 #world（铺满视口），得自己复刻同一套变换，
     否则线和节点会错位；坐标仍是世界坐标，path 的 d 不用动。 */
  if (wireLayer) {
    wireLayer.setAttribute('transform', `translate(${v.x} ${v.y}) scale(${v.s})`);
  }
  $('#zoomLabel').textContent = Math.round(v.s * 100) + '%';
  /* 看全景时，卡片标题/角标/播放条全被缩成 2px 高的白点，一片卡片就是一片雪花噪点。
     缩到 34% 以下才整体淡出这些细字（节点少的小画布本来就在 35–40%，不能误伤）。 */
  const far = v.s < 0.34;
  if (far !== state.farView) { state.farView = far; $('#board').classList.toggle('h3-far', far); }
  // 网格走 transform（合成层），只在平移时移动，不因缩放重绘整屏
  $('#grid').style.transform = `translate3d(${v.x}px,${v.y}px,0)`;
  // 连线是 SVG，线宽/虚线长度会跟着 scale 一起缩，缩到 20% 以下高亮线就成了亚像素。
  // 按 1/缩放 反补成 px 写在 CSS 变量里，让"选中态"在全景下也看得见（静止态仍走上游/主题线宽）
  // 只在缩放真的变了才写：平移时每帧重写 5 个自定义属性会牵动整棵连线层的样式重算
  if (wireLayer && Math.abs(v.s - wfScale) > 0.002) {
    wfScale = v.s;
    const k = clamp(1 / Math.max(v.s, 0.01), 1, 8);
    const st = wireLayer.style;
    st.setProperty('--wf-lit-w', (1.35 * k).toFixed(2) + 'px');
    st.setProperty('--wf-w', (0.95 * k).toFixed(2) + 'px');
    st.setProperty('--wf-a', (3.5 * k).toFixed(1) + 'px');
    st.setProperty('--wf-b', (24 * k).toFixed(1) + 'px');
    st.setProperty('--wf-off', (27.5 * k).toFixed(1) + 'px');
  }
}

function render() {
  renderNodes();
  renderWires();
  applyView();
  $('#canvasMeta').textContent = `${displayNodes().length} 个节点 · ${videoNodes().length} 段`;
  $('#emptyState').hidden = state.nodes.length > 0;
  renderSide();
  // 面板开着时，连线/素材一变（增删、换序、删节点）参考条立刻跟上
  if (state.panelId) renderRefStrip(nodeById(state.panelId));
  placePanel();
}

/* ------------------------------ 左侧菜单 · 镜头 ----------------------------- */
/* 无集 / 无镜号的节点统一沉到最后，不能抢在「第 1 集」前面 */
const NO_EPISODE = 1e6;
function episodeRank(n) {
  const v = Number(n && n.episode);
  return Number.isFinite(v) && v > 0 ? v : NO_EPISODE;
}
/* 分集标题常是两列排版（1-5 一列、6-10 一列），旧写法 y 优先会排成
   1、6、2、7……，跟视频片段的集序对不上；按「第 N 集」抽集号排。 */
function chapterRank(n) {
  const label = [n && n.name, n && n.title, n && n.text]
    .map(v => String(v || '')).join(' ');
  const m = label.match(/第\s*(\d{1,3})\s*集/);
  return m ? Number(m[1]) : NO_EPISODE;
}
function clipIndexOf(n) {
  /* 镜号优先级：显式字段 → 标题「#N」→ id 里的 H3-12 / C3 → 段落 start。
     复刻 / 导入画布的节点 id 是随机 v-xxxx，标题才带 #N；旧写法只认 id，
     整批返回 999，集内顺序退化成导入顺序（#16 排在 #1 前面）。
     id 匹配必须带边界，否则随机 id 里碰巧的 "C8" 会被当成第 8 镜。 */
  if (!n) return 999;
  const explicit = Number(n.clipIndex ?? n.shotIndex);
  if (Number.isFinite(explicit) && explicit > 0) return explicit;
  const label = String(n.title || n.name || '');
  const hash = label.match(/#\s*(\d{1,3})(?!\d)/);
  if (hash) return Number(hash[1]);
  const id = String(n.id || '');
  let m = id.match(/(?:^|[-_])H3[-_]?(\d{1,3})(?=$|[-_])/i);
  if (!m) m = id.match(/(?:^|[-_])C(\d{1,2})(?=$|[-_])/i);
  if (m) return Number(m[1]);
  const seg = (Array.isArray(n.segments) ? n.segments : [])[0];
  const start = Number(seg && seg.start);
  if (Number.isFinite(start) && start > 0) return start;
  return 999;
}
let sideHTML = '';
const SIDE_FILTERS = ['all', 'video', 'image', 'audio', 'text'];
const SIDE_KIND_RANK = { video: 0, image: 1, audio: 2, text: 3 };
const SIDE_CAT_ORDER = ['character', 'scene', 'prop', 'other'];
const SIDE_GROUP_TITLE = { video: '视频镜头', image: '图片', audio: '音频', text: '文本' };

function sideFilter() {
  const f = String(state.sideFilter || 'all');
  return SIDE_FILTERS.includes(f) ? f : 'all';
}
function sideKind(n) {
  if (!n) return 'image';
  if (n.type === 'prompt') return 'text';
  const k = cardKind(n);
  return SIDE_KIND_RANK[k] === undefined ? 'image' : k;
}
/* 复刻画布的排版辅助标头（素材区 / 分镜带）是纯排版用的，不进节点列表；章节标题保留 */
function isSideHelperText(n) {
  const st = ((n && n.libtv) || {}).sourceType;
  return st === 'zone_header' || st === 'band_header';
}
function sideNodes(f) {
  const want = f || sideFilter();
  return displayNodes().filter(n => {
    const k = sideKind(n);
    if (k === 'text' && isSideHelperText(n)) return false;
    return want === 'all' ? true : k === want;
  });
}
function sideSort(a, b) {
  const ka = sideKind(a), kb = sideKind(b);
  if (ka !== kb) return SIDE_KIND_RANK[ka] - SIDE_KIND_RANK[kb];
  if (ka === 'video') return shotOrder(a, b);
  if (ka === 'image') {
    const ia = SIDE_CAT_ORDER.indexOf(a.category), ib = SIDE_CAT_ORDER.indexOf(b.category);
    if (ia !== ib) return (ia < 0 ? 9 : ia) - (ib < 0 ? 9 : ib);
  }
  if (ka === 'text') {
    const ca = chapterRank(a), cb = chapterRank(b);
    if (ca !== cb) return ca - cb;
    return (Number(a.x || 0) - Number(b.x || 0)) || (Number(a.y || 0) - Number(b.y || 0));
  }
  return (Number(a.y || 0) - Number(b.y || 0)) || (Number(a.x || 0) - Number(b.x || 0));
}
function sideClipHTML(n) {
  const k = sideKind(n);
  const name = nodeTitle(n);
  const sel = state.selId === n.id ? ' sel' : '';
  const open = `<button class="h3-clip`;
  if (k === 'image') {
    const m = primaryMedia(n);
    const pic = m && m.url
      ? `<img class="h3-clip-thumb" src="${esc(thumbUrlFor(m.url, 88))}" alt="" loading="lazy" decoding="async">`
      : `<span class="h3-clip-ico">${ICON.image}</span>`;
    const cat = CATEGORY_MAP[n.category];
    const cnt = nodeImages(n).length;
    const tail = cat ? cat.label : (cnt > 1 ? cnt + ' 版' : '');
    return `${open}${sel}" data-clip="${esc(n.id)}" title="${esc(name)}${cat ? ' · ' + esc(cat.label) : ''}">`
      + `${pic}<b>${esc(name)}</b>${tail ? `<em>${esc(tail)}</em>` : ''}</button>`;
  }
  if (k === 'audio') {
    return `${open}${sel}" data-clip="${esc(n.id)}" title="${esc(name)}">`
      + `<span class="h3-clip-ico">${ICON.audio}</span><b>${esc(name)}</b><em>音轨</em></button>`;
  }
  if (k === 'text') {
    const len = (promptOf(n) || '').length;
    return `${open}${sel}" data-clip="${esc(n.id)}" title="${esc(name)}">`
      + `<span class="h3-clip-ico">${ICON.text}</span><b>${esc(name)}</b>${len ? `<em>${len} 字</em>` : ''}</button>`;
  }
  const seg = (n.segments || [])[0] || {};
  const has = !!((seg.result || {}).url || ((seg.results || [])[0] || {}).url);
  const cls = state.running[n.id] ? ' run' : has ? ' done' : '';
  const dur = Number(seg.duration || 0);
  const t = dur ? (Number.isInteger(dur) ? dur : dur.toFixed(1)) + 's' : '';
  return `${open}${cls}${sel}" data-clip="${esc(n.id)}" title="${esc(name)} · ${has ? '已出片' : '未生成'}">`
    + `<i></i><b>${esc(name)}</b>${t ? `<em>${t}</em>` : ''}</button>`;
}
function syncSideFilterUI(f) {
  const row = $('#sideFilter');
  if (!row) return;
  row.querySelectorAll('[data-side]').forEach(b => b.classList.toggle('on', b.dataset.side === f));
}
function setSideFilter(f) {
  const v = SIDE_FILTERS.includes(f) ? f : 'all';
  if (state.sideFilter === v) return;
  state.sideFilter = v;
  try { localStorage.setItem('h3.sideFilter', v); } catch (e) { }
  sideHTML = '';
  renderSide();
}
function renderSide() {
  const box = $('#sideClips');
  if (!box) return;
  const f = sideFilter();
  syncSideFilterUI(f);
  const list = sideNodes(f).sort(sideSort);
  const countEl = $('#sideCount');
  if (countEl) countEl.textContent = list.length ? String(list.length) : '';
  if (!list.length) {
    const tip = { video: '还没有视频镜头', image: '还没有图片节点', audio: '还没有音频节点', text: '还没有文本节点' }[f] || '这个画布还没有节点';
    const empty = `<div class="h3-clip muted" style="cursor:default"><i></i>${tip}</div>`;
    if (empty !== sideHTML) { box.innerHTML = empty; sideHTML = empty; }
    return;
  }
  const parts = [];
  let lastGroup = null;
  list.forEach(n => {
    let group = '';
    if (f === 'all') group = SIDE_GROUP_TITLE[sideKind(n)] || '';
    else if (f === 'video') { const ep = Number(n.episode || 0); group = ep > 0 ? `第 ${ep} 集` : '未分集'; }
    else if (f === 'image') group = (CATEGORY_MAP[n.category] || {}).label || '未分类';
    if (group && group !== lastGroup) {
      parts.push(`<div class="h3-clip-group">${esc(group)}</div>`);
      lastGroup = group;
    }
    parts.push(sideClipHTML(n));
  });
  const html = parts.join('');
  if (html !== sideHTML) { box.innerHTML = html; sideHTML = html; }
}
function selectClip(id) {
  const n = nodeById(id);
  if (!n) return;
  state.selId = id;
  render();
  focusNode(id);
  openPanel(id);
}
function focusNode(id) {
  const n = nodeById(id);
  if (!n) return;
  const r = rectOf(n);
  const b = boardRect();
  const s = clamp(Math.min((b.width - 200) / r.w, (b.height - 220) / r.h), 0.28, 0.82);
  state.view = {
    s,
    x: b.width / 2 - (r.x + r.w / 2) * s,
    y: b.height * 0.38 - (r.y + r.h / 2) * s
  };
  applyView();
  placePanel();
}

/* 被生成节点吞掉的 output 只限「成片」：它必须没有下游连线。
   图片/视频素材一旦还被别的镜头引用（有出边），就不是这一镜的结果，
   不能被隐藏——否则从生成节点连一条线到图片，图片会直接从画布上消失（2026-11-07 踩过）。 */
function absorbedOutputIds() {
  const hasDown = new Set(state.connections.map(c => c.from));
  const ids = new Set();
  state.connections.forEach(c => {
    const from = nodeById(c.from), to = nodeById(c.to);
    if (!from || !to) return;
    if (isGen(from) && to.type === 'output' && !hasDown.has(to.id)) ids.add(to.id);
  });
  return ids;
}
/* 参与显示：被生成节点吞掉的 output 节点不再单独成卡 */
function displayNodes() {
  const absorbed = absorbedOutputIds();
  return state.nodes.filter(n => !absorbed.has(n.id));
}
function videoNodes() {
  return state.nodes.filter(n => isVideoGen(n));
}

const KIND_LABEL = { video: '视频节点', image: '图片节点', audio: '音频', text: '提示词' };

/* 素材分类：条目在 workflows/_spec/canvas_ui.json，启动时由 loadUiSpec() 灌入。
 * 这里只留一个空容器 —— 分类是用户可见的业务分组，不该焊在 JS 里。 */
let NODE_CATEGORIES = [];
let CATEGORY_MAP = {};

function nodeTitle(n) {
  const custom = String(n.title || '').trim();
  if (custom) return custom.slice(0, 24);
  /* 素材卡：显示文件名而不是裸 id（img_mw75… 这种 id 对用户没意义），也不落「图片生成 N」 */
  if (isAssetNode(n)) {
    const pool = Array.isArray(n.images) ? n.images : [];
    const it = pool[0];
    const fname = String((it && typeof it === 'object' ? it.name : '') || n.name || '').trim();
    if (fname) return fname.slice(0, 24);
  }
  const kind = cardKind(n);
  let label = KIND_LABEL[kind];
  if (isVoiceGen(n)) label = '音频生成';
  if (isVideoGen(n)) {
    const id = String(n.id || '');
    const ep = Number(n.episode || 0);
    const h3 = id.match(/(?:^|[-_])H3[-_]?(\d{1,3})(?=$|[-_])/i);
    if (h3) {
      const tag = `H3-${h3[1].padStart(3, '0')}`;
      return ep > 0 ? `第${ep}集 · ${tag}` : `视频节点 · ${tag}`;
    }
    const m = id.match(/(?:^|[-_])C(\d{1,2})(?=$|[-_])/i) || (n.clip ? [null, n.clip] : null);
    if (m) {
      const tag = `C${String(m[1]).padStart(2, '0')}`;
      return ep > 0 ? `第${ep}集 · ${tag}` : `视频节点 · ${tag}`;
    }
    return ep > 0 ? `第${ep}集 · 视频` : '视频节点';
  }
  const raw = String(n.name || '').trim();
  if (raw && raw.length <= 24) return raw;
  // 未出图的图片节点：区分「生成」与「编辑」两种入口
  if (kind === 'image' && !nodeImages(n).length) {
    label = isEditModel(imageModelOf(n)) ? '图片编辑' : '图片生成';
  }
  const pid = String(n.id || '').match(/[pP](\d{1,2})$/);
  if (pid) return `${label} ${Number(pid[1])}`;
  return `${label} ${displayNodes().indexOf(n) + 1}`;
}

function renderNodes() {
  const keep = new Set();
  const list = displayNodes();
  list.forEach(n => {
    keep.add(n.id);
    let el = document.getElementById('n_' + n.id);
    if (!el) {
      el = document.createElement('div');
      el.className = 'h3-node';
      el.id = 'n_' + n.id;
      el.dataset.id = n.id;
      nodeLayer.appendChild(el);
    }
    el.style.transform = `translate3d(${Number(n.x || 0)}px,${Number(n.y || 0)}px,0)`;
    const html = nodeHTML(n);
    if (el._html !== html) { el.innerHTML = html; el._html = html; }
    el.classList.toggle('sel', state.selId === n.id);
    el.classList.toggle('running', !!state.running[n.id]);
  });
  [...nodeLayer.children].forEach(el => { if (!keep.has(el.dataset.id)) el.remove(); });
  nudgeVideoFrames();
  stampImageSizes();
}

/* 只刷新选中态，不重建节点内容（点击/关面板时用） */
function paintSelection() {
  nodeLayer.querySelectorAll('.h3-node').forEach(el => {
    el.classList.toggle('sel', state.selId === el.dataset.id);
  });
  renderWires();   // 选中节点的连线流光跟着亮/灭
}

/* 图片原始尺寸：服务端只读文件头，按 url 缓存，避免每次渲染都问一遍 */
const imageSizeCache = new Map();     // url -> {w,h} | null
const imageSizePending = new Map();   // url -> Promise
function imageSizeText(v) {
  return v && v.w ? `${v.w} × ${v.h}` : '';
}
function probeImageElementSize(url) {
  return new Promise(resolve => {
    const im = new Image();
    im.onload = () => resolve(im.naturalWidth ? { w: im.naturalWidth, h: im.naturalHeight } : null);
    im.onerror = () => resolve(null);
    im.src = url;
  });
}
function fetchImageSize(url) {
  if (!url) return Promise.resolve(null);
  if (imageSizeCache.has(url)) return Promise.resolve(imageSizeCache.get(url));
  if (imageSizePending.has(url)) return imageSizePending.get(url);
  const task = fetch('/api/media-size?url=' + encodeURIComponent(url))
    .then(r => (r.ok ? r.json() : null))
    .then(d => (d && d.width ? { w: d.width, h: d.height } : null))
    .catch(() => null)
    // 外部图片 / 接口不可用时退回浏览器解码
    .then(v => v || probeImageElementSize(url))
    .then(v => { imageSizeCache.set(url, v || null); imageSizePending.delete(url); return v || null; })
    .catch(() => { imageSizePending.delete(url); return null; });
  imageSizePending.set(url, task);
  return task;
}
/* 给任意容器里带 data-size-for 的角标填分辨率 */
function stampSizes(root) {
  const scope = root || document;
  scope.querySelectorAll('[data-size-for]').forEach(el => {
    const url = el.dataset.sizeFor;
    if (!url) return;
    const known = imageSizeCache.get(url);
    if (known) { el.textContent = imageSizeText(known); return; }
    fetchImageSize(url).then(v => {
      if (v && el.isConnected) el.textContent = imageSizeText(v);
    });
  });
}

/* 图片卡片右上角写真实像素 */
function stampImageSizes() {
  nodeLayer.querySelectorAll('.h3-media img').forEach(img => {
    const tag = img.parentElement.querySelector('[data-size]');
    if (!tag) return;
    // 卡片里放的是缩略图，角标要写原图分辨率
    const url = img.dataset.full || img.getAttribute('src') || '';
    // naturalWidth 现在拿到的是缩略图边长，不能再拿来当原图分辨率
    if (url && !img.dataset.full) {
      const done = () => { if (img.naturalWidth) tag.textContent = `${img.naturalWidth} × ${img.naturalHeight}`; };
      if (img.complete && img.naturalWidth) done();
      else img.addEventListener('load', done, { once: true });
    }
    if (url) fetchImageSize(url).then(v => { if (v && tag.isConnected) tag.textContent = imageSizeText(v); });
  });
}

/* 视频卡片停在首帧而不是黑屏 */
function nudgeVideoFrames() {
  requestAnimationFrame(() => {
    nodeLayer.querySelectorAll('video[data-nudge]').forEach(v => {
      if (v.dataset.nudged) return;
      v.dataset.nudged = '1';
      if (v.getAttribute('poster')) return;   // 有封面就不必再拉视频头去取首帧
      const seek = () => { try { v.currentTime = Math.min(0.12, (v.duration || 1) / 8); } catch (_) { } };
      if (v.readyState >= 1) seek();
      else v.addEventListener('loadedmetadata', seek, { once: true });
    });
  });
}

function nodeHTML(n) {
  const kind = cardKind(n);
  const size = cardSize(n);
  const running = state.running[n.id];
  const media = kind === 'video' ? videoResultOf(n) : primaryMedia(n);

  let body = '';
  if (kind === 'text') {
    body = `<div class="h3-card" style="width:${size.w}px"><div class="h3-node-text">${esc(promptOf(n) || '空提示词')}</div></div>`;
  } else if (kind === 'video') {
    const url = media?.url || '';
    const dims = isVideoGen(n) ? `${h3Pixels(mpOf(n))}` : '';
    const verCount = isVideoGen(n) ? segVersions(n).length : 0;
    /* 封面用 webp 预览图（几十 KB），视频本身 preload="none"：
       一张画布动辄上百个镜头节点，全量拉 metadata 时每个 video 都要发一次 range 请求，
       首屏能拖到三四秒；有了封面就不必先把所有视频的头部读一遍。 */
    const poster = url ? thumbUrlFor(url, 420) : '';
    body = `<div class="h3-card">
      <div class="h3-media" style="width:${size.w}px;height:${size.h}px">
        ${url ? `<div class="h3-fit-bg" style="background-image:url(&quot;${esc(poster || url)}&quot;)"></div>` : ''}
        ${url ? `<video src="${esc(url)}"${poster && poster !== url ? ` poster="${esc(poster)}"` : ''} loop playsinline preload="none" data-nudge></video>`
        : `<div class="h3-ph">${ICON.video}<span>待生成视频</span></div>`}
        <span class="h3-tag tl">${esc(aspectOf(n))}</span>
        <span class="h3-tag tr">${esc(dims || '—')}</span>
        ${verCount > 0 ? `<button class="h3-tag br h3-ver-badge${verCount > 1 ? '' : ' single'}" data-hist="${esc(n.id)}" title="${verCount > 1 ? `查看 ${verCount} 个版本` : '当前 1 个版本，再出片会自动保留为新版本'}">${verCount} 版</button>` : ''}
        ${url ? `<div class="h3-playbar">
          <button data-play><svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg></button>
          <div class="h3-scrub"><i></i><b></b></div>
          <span data-time>0.0s</span>
          <button data-expand><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg></button>
          <button data-save-node title="立即保存这个镜头">${ICON.save}</button>
        </div>` : ''}
      </div></div>`;
  } else if (kind === 'audio') {
    const url = media?.url || '';
    const voice = isVoiceGen(n);
    const verCount = voice && Array.isArray(n.history) ? n.history.length : 0;
    body = `<div class="h3-card">
      <div class="h3-media h3-audio" style="width:${size.w}px;height:${size.h}px">
        ${url
        ? `<div class="h3-audio-ico">${ICON.audio}</div><audio src="${esc(url)}" controls preload="metadata"></audio>`
        : `<div class="h3-ph">${ICON.audio}<span>${voice ? '待生成语音 · 先接一条参考音色' : '空音频节点'}</span></div>`}
        <span class="h3-tag tl">${voice ? '音色克隆' : '音频'}</span>
        ${verCount > 1 ? `<span class="h3-tag br">${verCount} 版</span>` : ''}
      </div></div>`;
  } else {
    const url = media?.url || '';
    const vers = imageVersions(n);
    const finIdx = vers.findIndex(v => v.url === url);
    // 卡片永远显示「最终版」；多版本时角标点开生成历史去换最终版
    /* 非清单比例落档后 contain 两侧露 #08080a 边（2026-11-29 用户反馈）。
       框尺寸仍走 __nodeSpec 常用比例清单（11-15 整齐口径不变）；清单里的比例
       已零留白，这层模糊底只兜清单外比例。用同一张缩略图放大模糊铺底，
       主体照旧完整 contain；缩略图 img 已经请求过，背景层零额外请求。 */
    body = `<div class="h3-card">
      <div class="h3-media" style="width:${size.w}px;height:${size.h}px">
        ${url ? `<div class="h3-fit-bg" style="background-image:url(&quot;${esc(thumbUrlFor(url, 640))}&quot;)"></div>` : ''}
        ${url ? `<img src="${esc(thumbUrlFor(url, 640))}" data-full="${esc(url)}" data-src="${esc(url)}" alt="" loading="lazy" decoding="async">` : `<div class="h3-ph">${ICON.image}<span>${esc(imageEmptyHint(n))}</span></div>`}
        ${url ? `<span class="h3-tag tr" data-size>—</span>` : ''}
        ${vers.length > 1 ? `<button class="h3-tag br h3-ver-badge" data-hist="${esc(n.id)}" title="${vers.length} 个版本 · 当前显示最终版 ${finIdx >= 0 ? versionLabel(vers[finIdx], finIdx) : ''}，点开可换">${vers.length} 版 ›</button>` : ''}
      </div></div>`;
  }

  const cat = CATEGORY_MAP[n.category];
  /* 素材 / 生成 角标（用户 2026-11-08：上传的是素材、提示词生成的才是节点，要一眼可分） */
  const isAsset = isAssetNode(n);
  const kindTag = isAsset
    ? `<span class="h3-cat h3-cat-asset" style="--cat:#4fc39b">素材</span>`
    : (kind === 'video' || kind === 'image' || kind === 'audio')
      ? `<span class="h3-cat" style="--cat:#6f9dff">生成</span>`
      : '';
  return `<div class="h3-node-head">
      <b>${esc(nodeTitle(n))}</b>
      ${kindTag}
      ${cat ? `<span class="h3-cat" style="--cat:${cat.color}">${cat.label}</span>` : ''}
      <span class="h3-info">${ICON.info}</span>
      <div class="h3-node-head-actions">
        <button class="h3-mini" data-fit title="适配视图">${ICON.fit}</button>
        <button class="h3-mini" data-del title="删除节点">${ICON.trash}</button>
      </div>
    </div>
    ${body}
    ${kind === 'text' ? '' : '<span class="h3-resize" data-resize title="拖动调整大小"></span>'}
    <span class="h3-port in" data-port="in"></span>
    <span class="h3-port out" data-port="out"></span>
    ${running ? `<div class="h3-badge-run" style="border-radius:14px"><div class="h3-spin"></div><span>生成中 ${Math.round((Date.now() - running.startedAt) / 1000)}s</span></div>` : ''}`;
}

const ICON = {
  image: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="M4 17l5-4 4 3 3-2 4 3"/></svg>',
  video: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M10 9.5l5 2.5-5 2.5z"/></svg>',
  audio: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M9 18V6l10-2v12"/><circle cx="6.5" cy="18" r="2.6"/><circle cx="16.5" cy="16" r="2.6"/></svg>',
  text: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M4 6h16M4 12h10M4 18h13"/></svg>',
  camera: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="2.5" y="7" width="13" height="10" rx="2"/><path d="M15.5 11l6-3v8l-6-3z"/></svg>',
  plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M12 5v14M5 12h14"/></svg>',
  x: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><path d="M6 6l12 12M18 6L6 18"/></svg>',
  info: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8v.01"/></svg>',
  fit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg>',
  trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M4 7h16M9 7V5h6v2M6 7l1 13h10l1-13"/></svg>',
  sparkle: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M12 3l1.8 4.9 4.9 1.8-4.9 1.8L12 16.4l-1.8-4.9L5.3 9.7l4.9-1.8z"/><path d="M18.4 15.4l.7 2 2 .7-2 .7-.7 2-.7-2-2-.7 2-.7z"/></svg>',
  save: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M5 4h11l3 3v13H5z"/><path d="M8 4v5h7V4M8 20v-6h8v6"/></svg>'
};

/* 连线 */
function portPoint(n, side) {
  const r = rectOf(n);
  return { x: side === 'out' ? r.x + r.w : r.x, y: r.y + r.h / 2 - 12 };
}
/* 连线增量渲染：每条连接复用固定 path，只改 d（避免每帧重建 SVG 导致掉帧） */
const SVGNS = 'http://www.w3.org/2000/svg';
const wireEls = new Map();
let wireGhost = null;
let wireDots = null;
let wireInited = false;
/* 流光是**一条**合并 path（所有 lit 线拼成一个 d，一次 dashoffset 动画）。
   早先是每条线挂一个流光线：15 条并联时 15 个动画元素同时重绘，且线宽比主线还粗，
   叠在一起就是一团刺眼的白毛线。合并后只有一个动画元素，重叠处也只是几颗光点。 */
let flowEl = null;
let flowD = null;
const FLOW_MAX = 8;      // 同屏最多几条线带流光；超过只保留最短的几条，避免"光墙"

function wirePathD(p1, p2) {
  const dx = Math.max(46, Math.abs(p2.x - p1.x) * 0.45);
  return `M${p1.x},${p1.y} C${p1.x + dx},${p1.y} ${p2.x - dx},${p2.y} ${p2.x},${p2.y}`;
}

function renderWires() {
  if (!wireInited) { wireLayer.innerHTML = ''; wireInited = true; flowEl = null; flowD = null; }
  const shown = new Set(displayNodes().map(n => n.id));
  const seen = new Set();
  /* 选中节点时它的连线走「流光」：亮起来 + 一道光沿连线流向对端，其余线压暗。
     选中的节点一条线都没有（孤立素材卡）时不做压暗，否则整屏突然变空。 */
  const focusId = state.selId || '';
  const litCount = focusId
    ? state.connections.reduce((k, c) => k + (c.from === focusId || c.to === focusId ? 1 : 0), 0)
    : 0;
  const focusOn = litCount > 0;
  // 枢纽节点（人物卡连几十条）不挂发光滤镜，只走虚线动画，省得拖画布掉帧
  const heavy = litCount > 12;
  const litD = [];
  state.connections.forEach(c => {
    if (!shown.has(c.from) || !shown.has(c.to)) return;
    const a = nodeById(c.from), b = nodeById(c.to);
    if (!a || !b) return;
    seen.add(c.id);
    const d = wirePathD(portPoint(a, 'out'), portPoint(b, 'in'));
    const sel = state.wireSel === c.id;
    const lit = focusOn && (c.from === focusId || c.to === focusId);
    const dim = focusOn && !lit;
    if (lit) litD.push(d);
    let pair = wireEls.get(c.id);
    if (!pair) {
      const line = document.createElementNS(SVGNS, 'path');
      line.setAttribute('class', 'h3-wire');
      const hit = document.createElementNS(SVGNS, 'path');
      hit.setAttribute('class', 'h3-wire-hit');
      hit.setAttribute('data-wire', c.id);
      hit.addEventListener('mouseenter', () => line.classList.add('hover'));
      hit.addEventListener('mouseleave', () => line.classList.remove('hover'));
      wireLayer.appendChild(line);
      wireLayer.appendChild(hit);
      pair = { line, hit, d: null, lit: false, dim: false, sel: false };
      wireEls.set(c.id, pair);
    }
    if (pair.d !== d) {
      pair.line.setAttribute('d', d);
      pair.hit.setAttribute('d', d);
      pair.d = d;
    }
    if (pair.sel !== sel) { pair.line.classList.toggle('active', sel); pair.sel = sel; }
    if (pair.dim !== dim) { pair.line.classList.toggle('dim', dim); pair.dim = dim; }
    if (pair.lit !== lit) { pair.line.classList.toggle('lit', lit); pair.lit = lit; }
  });
  /* 一群线往同一个方向走时，短的那几条才能看清"光在跑"，长的只会糊成一片 */
  if (litD.length > FLOW_MAX) {
    litD.sort((x, y) => x.length - y.length);
    litD.length = FLOW_MAX;
  }
  const nextFlowD = litD.length ? litD.join(' ') : '';
  if (nextFlowD !== flowD) {
    if (!nextFlowD) {
      if (flowEl) flowEl.setAttribute('display', 'none');
    } else {
      if (!flowEl) {
        flowEl = document.createElementNS(SVGNS, 'path');
        flowEl.setAttribute('class', 'h3-wire-flow');
        flowEl.setAttribute('pointer-events', 'none');
        wireLayer.appendChild(flowEl);
      }
      flowEl.setAttribute('d', nextFlowD);
      flowEl.removeAttribute('display');
      flowEl.classList.toggle('lite', heavy);
    }
    flowD = nextFlowD;
  }
  [...wireEls.entries()].forEach(([id, pair]) => {
    if (seen.has(id)) return;
    pair.line.remove(); pair.hit.remove();
    wireEls.delete(id);
  });

  /* 选中线端点圆点 */
  if (!wireDots) {
    wireDots = [0, 1].map(() => {
      const c = document.createElementNS(SVGNS, 'circle');
      c.setAttribute('class', 'h3-wire-dot');
      c.setAttribute('r', '3.4');
      wireLayer.appendChild(c);
      return c;
    });
  }
  const selPair = state.wireSel ? wireEls.get(state.wireSel) : null;
  if (selPair) {
    const conn = state.connections.find(c => c.id === state.wireSel);
    const a = conn && nodeById(conn.from), b = conn && nodeById(conn.to);
    if (a && b) {
      const p1 = portPoint(a, 'out'), p2 = portPoint(b, 'in');
      wireDots[0].setAttribute('cx', p1.x); wireDots[0].setAttribute('cy', p1.y);
      wireDots[1].setAttribute('cx', p2.x); wireDots[1].setAttribute('cy', p2.y);
    } else { wireDots.forEach(d => d.setAttribute('cx', -99)); }
  } else {
    wireDots.forEach(d => { d.setAttribute('cx', -99); d.setAttribute('cy', -99); });
  }

  /* 拖拽中的临时线 */
  if (dragWire) {
    if (!wireGhost) {
      wireGhost = document.createElementNS(SVGNS, 'path');
      wireGhost.setAttribute('class', 'h3-wire active');
      wireGhost.setAttribute('stroke-dasharray', '4 4');
      wireLayer.appendChild(wireGhost);
    }
    wireGhost.setAttribute('d', dragWire.d);
    wireGhost.removeAttribute('display');
  } else if (wireGhost) {
    wireGhost.setAttribute('display', 'none');
  }

  /* 流光层在创建时就 append 到末尾；之后新建的 ghost/dots 自然压在它上面，不用每帧挪节点 */
}

/* -------------------------- 提示词任务（扩写/适配） -------------------------- */
const PROMPT_SOURCE_KEY = 'h3.promptSource';
const PROMPT_SOURCE_OPTIONS = [
  ['auto', '来源 自动'],
  ['libtv', '来源 外部'],
  ['sd25', '来源 SD2.5'],
  ['sd2', '来源 SD2'],
  ['doubao', '来源 豆包'],
  ['generic', '来源 通用']
];
/* nodeId -> { act, label }：同一节点同时只跑一个提示词任务 */
const promptTaskRunning = new Map();

function promptSourceValue() {
  let saved = 'auto';
  try { saved = localStorage.getItem(PROMPT_SOURCE_KEY) || 'auto'; } catch (e) { }
  return PROMPT_SOURCE_OPTIONS.some(item => item[0] === saved) ? saved : 'auto';
}

/* 来源只影响“改写口径”，选完记在 localStorage，重开面板还在 */
function promptSourceSelect() {
  const cur = promptSourceValue();
  const opts = PROMPT_SOURCE_OPTIONS
    .map(item => `<option value="${item[0]}"${item[0] === cur ? ' selected' : ''}>${item[1]}</option>`)
    .join('');
  return `<select class="h3-tool h3-tool-select" id="promptSource" title="原始提示词来自哪个模型；自动识别不准时手动指定">${opts}</select>`;
}

/* -------------------------------- 面板渲染 -------------------------------- */
let panelOpenTimer = null;
let panelH = 0;   // 面板高度缓存，避免每帧 offsetHeight 强制布局

function openPanel(nodeId) {
  const n = nodeById(nodeId);
  if (!n) return;
  state.panelId = nodeId;
  state.selId = nodeId;
  state.segId = '';
  panelH = 0;
  $('#panel').hidden = false;
  applyPanelSizing();
  renderPanel();
  paintSelection();
  placePanel();
}
function closePanel() {
  state.panelId = '';
  $('#panel').hidden = true;
  $('#popover').hidden = true;
  paintSelection();
}

function renderPanel() {
  const n = nodeById(state.panelId);
  if (!n) return;
  const kind = cardKind(n);
  const prompt = promptOf(n);

  /* 工具栏 */
  const tools = [];
  if (kind === 'video') {
    tools.push(toolBtn('upload', ICON.video, '上传参考'));
    tools.push(toolBtn('pick', ICON.image, '画布参考'));
    tools.push(toolBtn('audio', ICON.audio, '参考音频'));
    tools.push(toolBtn('template', ICON.text, '六段式'));
    tools.push(promptSourceSelect());
    tools.push(toolBtn('expand', ICON.sparkle, '扩写'));
    tools.push(toolBtn('adapt', ICON.sparkle, 'H3 适配'));
    tools.push(toolBtn('camera', ICON.camera, '运镜'));
  } else if (kind === 'image') {
    tools.push(toolBtn('upload', ICON.image, '上传'));
    tools.push(toolBtn('pick', ICON.image, '画布参考'));
    tools.push(toolBtn('template', ICON.text, '提示词模板'));
    tools.push(toolBtn('expand', ICON.sparkle, '扩写'));
    tools.push(toolBtn('style', ICON.camera, '风格'));
  } else if (isVoiceGen(n)) {
    tools.push(toolBtn('audio', ICON.audio, '上传音色'));
    tools.push(toolBtn('pick', ICON.image, '画布参考'));
  } else {
    tools.push(toolBtn('template', ICON.text, '六段式'));
  }
  $('#panelTools').innerHTML = tools.join('');
  const busy = promptTaskRunning.get(n.id);
  if (busy) {
    const busyBtn = $('#panelTools [data-tool="' + busy.act + '"]');
    if (busyBtn) {
      busyBtn.disabled = true;
      const label = busyBtn.querySelector('span');
      if (label) label.textContent = busy.label;
    }
  }
  const panelLabel = isAssetNode(n) ? '素材 · ' : '';
  $('#panelTitle').textContent = panelLabel + nodeTitle(n);
  $('#panelTitle').title = $('#panelTitle').textContent;

  /* 参考缩略图 */
  const up = upstreamMedia(n.id);
  renderRefStrip(n, true);

  /* 生成历史（视频镜头才有） */
  renderHistory(n, kind);

  /* 上一次失败原因：留一条可点击复制的记录 */
  const errBox = $('#panelError');
  if (errBox) {
    if (n.runError) {
      errBox.hidden = false;
      errBox.textContent = '生成失败：' + n.runError;
      errBox.title = '点击复制错误信息';
    } else {
      errBox.hidden = true;
      errBox.textContent = '';
      errBox.title = '';
    }
  }

  /* 提示词（<Picture N> / <Video N> / <Audio N> 在框内渲染成 chip） */
  const box = $('#promptBox');
  const sig = ['picture', 'video', 'audio'].map(k => promptRefUrls(n, k).join('|')).join('#');
  const sigChanged = promptRefSig.has(n.id) && promptRefSig.get(n.id) !== sig;
  promptRefSig.set(n.id, sig);
  if (promptTextOf(box) !== prompt || sigChanged) setPromptText(n, prompt);
  const undoBtn = $('#undoAdapt');
  if (undoBtn) {
    undoBtn.hidden = !(n._promptBeforeAdapt && n._promptBeforeAdapt !== prompt);
    /* 同一个按钮兜住扩写和适配，文案跟着最后一次任务走 */
    undoBtn.textContent = n._promptBeforeTask === 'expand' ? '撤销扩写' : '撤销适配';
  }
  if ($('#panel').classList.contains('sized')) {
    // 面板被手动缩放后，输入框撑满剩余空间（内部滚动）
    box.style.height = '';
  } else {
    box.style.height = 'auto';
    box.style.height = Math.min(Math.max(box.scrollHeight + 4, 118), innerHeight * 0.36) + 'px';
  }
  updatePromptFoot();

  /* 底部胶囊 */
  const modelPill = $('#modelPill');
  const paramPill = $('#paramPill');
  if (kind === 'video') {
    const wfMeta = H3_VIDEO_WORKFLOWS.find(w => w.name === (n.workflow || VIDEO_TPL));
    const wfShort = wfMeta ? wfMeta.short : String(n.workflow || VIDEO_TPL).replace(/^canvas\//, '').replace(/\.json$/, '');
    modelPill.innerHTML = `<b>MiniMax H3</b><span style="opacity:.55">${esc(wfShort)} · 本地</span><span class="h3-caret">▾</span>`;
    modelPill.title = `本地 H3 工作流：${n.workflow || VIDEO_TPL}`;
    paramPill.textContent = `${aspectOf(n)} · ${h3Pixels(mpOf(n))} · ${durationOf(n)}s`;
    renderRefPill(n, up);
  } else if (isVoiceGen(n)) {
    modelPill.innerHTML = `<b>${esc(VOICE_TOOL.short || '音色克隆')}</b><span style="opacity:.55">本地 · 参考音色</span>`;
    modelPill.title = VOICE_TOOL.label || (n.workflow || VOICE_TPL);
    paramPill.textContent = up.audios.length ? `参考音色 ${up.audios.length} 条` : '未接参考音色';
    renderRefPill(n, up);
  } else if (kind === 'image') {
    const im = imageModelOf(n);
    const editing = isEditModel(im);
    modelPill.innerHTML = `<b>${esc(im.label)}</b><span class="h3-caret">▾</span>`;
    modelPill.title = `${im.workflow} · ${editing ? '图生图（需要一张底图）' : '文生图'} · ComfyUI 工作流（执行端在提交时选，可能是本机或云端）`;
    const ar = aspectOf(n);
    const longNow = imgLongOf(n);
    const d = imgDims(ar, longNow);
    paramPill.textContent = `${ar} · ${d.w}×${d.h}`;
    if (editing && (ar === '原图' || !longNow)) {
      /* 「保持原图比例」/「清晰度原图」的 d 要量底图真实像素才算得出（见 runImage），
         这里先把 pill 标成「随底图」，异步量到后回填真实换算尺寸——不能显示
         imgDims 的兜底 1024×1024，否则用户以为原图档没生效（2026-11-28 用户截图）。 */
      const target = paramPill;
      target.textContent = ar === '原图'
        ? (longNow > 0 ? `原图 · 长边 ${longNow}` : '原图 · 随底图')
        : `${ar} · 随底图`;
      const upSrc = upstreamMedia(n.id);
      const src = (upSrc.images[0] && upSrc.images[0].url) || finalImageUrl(n) || '';
      fetchImageSize(src).then(size => {
        if (!size || !size.w || !size.h || !target.isConnected) return;
        // 用户可能已经又改了比例/清晰度，别拿旧值覆盖
        if (aspectOf(n) !== ar || imgLongOf(n) !== longNow) return;
        let r = size.w / size.h;
        if (ar !== '原图') {
          const [rw, rh] = String(ar).split(':').map(Number);
          if (rw && rh) r = rw / rh;
        }
        const L = longNow > 0 ? longNow : Math.min(Math.max(size.w, size.h), 4096);
        const real = fitDims(r, L);
        if (real) target.textContent = `${ar} · ${real.w}×${real.h}`;
      });
    }
    renderRefPill(n, up);
  } else {
    modelPill.innerHTML = `<b>提示词节点</b>`;
    paramPill.textContent = '纯文本';
    const refPill = $('#refPill');
    if (refPill) {
      refPill.style.color = '';
      refPill.title = '';
      refPill.style.display = 'none';
    }
  }
  $('#runBtn').disabled = kind === 'text' || (isVoiceGen(n) && !up.audios.length);
  $('#runBtn').classList.toggle('busy', !!(state.running[n.id]));
  paintPanelRun(n.id);
  panelH = 0;
  placePanel();
  /* 画面风格一行归 canvas-style.js 管（弹窗、词表都在那边）；这里只喊一声，
     让它自己决定显示/隐藏与当前生效值。组件没加载是正常情况（测试页没有它）。 */
  try { if (window.__styleKit) window.__styleKit.syncPanel(n, kind); } catch (e) { /* 组件缺失 */ }
}

/* 参考计数胶囊：增删参考后要跟着变，抽出来给 renderRefStrip 复用 */
function renderRefPill(n, up) {
  const pill = $('#refPill');
  if (!pill || !n) return;
  const kind = cardKind(n);
  if (kind === 'video') {
    const parts = [];
    if (up.images.length) parts.push(`${up.images.length}图`);
    if (up.videos.length) parts.push(`${up.videos.length}视`);
    if (up.audios.length) parts.push(`${up.audios.length}音`);
    const over = overRefLimit(up);
    pill.textContent = over.length
      ? `参考超限 ${over.join(' ')}`
      : `参考 ${up.total}${parts.length ? ' · ' + parts.join('/') : ''}`;
    // 纯红 #ff5c5c 在暗底小字号上刺眼得厉害，换柔和的珊瑚色，语义还是"超限"
    pill.style.color = over.length ? 'var(--h3-warn)' : '';
    pill.title = over.length ? 'H3 上限：图 9 / 视频 3 / 音频 3，合计 15' : '';
    pill.style.display = '';
    return;
  }
  if (isVoiceGen(n)) {
    const ok = up.audios.length > 0;
    pill.style.color = ok ? '' : 'var(--h3-warn)';
    pill.title = '音色克隆需要一条参考音频（3-15 秒；本节点只用第一条）';
    pill.textContent = ok ? `参考音色 · ${up.audios.length} 条` : '参考音色 · 缺失';
    pill.style.display = '';
    return;
  }
  if (kind === 'image') {
    const editing = isEditModel(imageModelOf(n));
    pill.style.color = '';
    pill.title = '';
    if (!editing) { pill.style.display = 'none'; return; }
    const hasUp = up.images.length > 0;
    const hasOwn = nodeImages(n).length > 0;
    pill.textContent = hasUp ? '底图 · 已连线' : hasOwn ? '底图 · 本节点图片' : '底图 · 缺失';
    pill.style.color = (hasUp || hasOwn) ? '' : 'var(--h3-danger)';
    pill.title = '图片编辑需要一张底图：连线一张图片，或先上传';
    pill.style.display = '';
    return;
  }
  pill.style.display = 'none';
}

/* 参考缩略图条：新增 / 删除 / 拖动换序后立刻重画，不用关掉面板再打开。
   内容没变就跳过重建（面板打开时每帧都会调到，避免白折腾 DOM、打断拖拽） */
let lastRefSig = '';
function renderRefStrip(n, force) {
  const el = $('#panelRefs');
  if (!el) return;
  if (!n) { el.innerHTML = ''; lastRefSig = ''; return; }
  const up = upstreamMedia(n.id);
  const sig = n.id + '|' + upstreamRefList(n.id).map(r => `${r.kind}:${r.url}:${r.name}`).join('|');
  renderRefPill(n, up);
  if (!force && sig === lastRefSig) return;
  lastRefSig = sig;
  const chips = [];
  up.images.forEach((m, i) => chips.push(refChip(m, i + 1, 'image')));
  up.videos.forEach((m, i) => chips.push(refChip(m, i + 1, 'video')));
  up.audios.forEach((m, i) => chips.push(refChip(m, i + 1, 'audio')));
  chips.push(`<button class="h3-ref h3-ref-add" data-act="add-ref" title="添加参考（也能直接把图片拖到这个面板里）">${ICON.plus}</button>`);
  el.innerHTML = chips.join('');
}

/* ------------------------- 生成历史 / 多版本对比 -------------------------- */
let cmpNodeId = '';

function renderHistory(n, kind) {
  const box = $('#panelHistory');
  if (!box) return;
  if (isVoiceGen(n)) {
    const list = Array.isArray(n.history) ? n.history : [];
    if (!list.length) { box.hidden = true; box.innerHTML = ''; return; }
    const cur = (nodeImages(n)[0] || {}).url || '';
    box.hidden = false;
    box.innerHTML = `
      <div class="h3-hist-head"><b>生成历史</b><em>${list.length} 条语音 · 选中一条设为当前</em></div>
      <div class="h3-voice-list">
        ${list.slice().reverse().map(h => `<div class="h3-voice-item${h.url === cur ? ' on' : ''}">
          <div class="h3-voice-top"><b>${esc(h.name || '语音')}</b><span>${h.ts ? new Date(h.ts).toLocaleString('zh-CN', { hour12: false }) : ''}</span></div>
          <audio src="${esc(h.url)}" controls preload="none"></audio>
          <div class="h3-voice-foot">
            <em title="${esc(h.prompt || '')}">${esc(String(h.prompt || '').slice(0, 70))}</em>
            <button data-voice-rerun="${esc(h.url)}" title="用这条的台词再生成一版">重新生成</button>
            <button data-voice-use="${esc(h.url)}"${h.url === cur ? ' disabled' : ''}>${h.url === cur ? '当前' : '设为当前'}</button>
          </div>
        </div>`).join('')}
      </div>`;
    return;
  }
  if (kind === 'image') {
    const vers = imageVersions(n);
    // 只有一版（没生成过）就不用摆历史，等出第二张再显示
    if (vers.length < 2) { box.hidden = true; box.innerHTML = ''; return; }
    const fin = finalImageUrl(n);
    const finIdx = vers.findIndex(v => v.url === fin);
    const order = vers.map((v, i) => ({ v, i })).reverse();   // 最新排前面，v 编号仍按生成顺序
    box.hidden = false;
    box.innerHTML = `
      <div class="h3-hist-head">
        <b>生成历史</b><em>共 ${vers.length} 版${finIdx >= 0 ? ' · 最终 ' + versionLabel(vers[finIdx], finIdx) : ''} · ★ 换最终版</em>
        <button class="h3-hist-cmp" data-img-compare disabled>对比</button>
      </div>
      <div class="h3-hist-list wrap">
        ${order.map(({ v, i }) => {
      const on = v.url === fin;
      const meta = [
        versionLabel(v, i) + (v.origin === 'import' ? '（最初版本，导入自原始项目）' : ''),
        v.model || '',
        v.seed !== '' && v.seed != null ? `seed ${v.seed}` : '',
        v.ts ? new Date(v.ts).toLocaleString('zh-CN', { hour12: false }) : '',
        String(v.prompt || '').slice(0, 160)
      ].filter(Boolean).join(' · ');
      // 缩略图走服务端 webp 预览（原图动辄 10MB+，直接塞 <img> 会白半天）
      const thumb = thumbUrlFor(v.url, 256);
      return `<div class="h3-hist-item${on ? ' on final' : ''}" data-img-hist="${esc(v.url)}" title="${esc(meta)}">
          <img src="${esc(thumb)}" data-src="${esc(v.url)}" loading="lazy" alt="">
          <span class="h3-hist-no">${esc(v.origin === 'import' ? 'v1 原图' : 'v' + (i + 1))}</span>
          <span class="h3-hist-px" data-size-for="${esc(v.url)}" title="分辨率"></span>
          ${on ? '<span class="h3-hist-final">最终</span>'
        : `<button class="h3-hist-star" data-img-set="${esc(v.url)}" title="设为最终版：画布显示与下游连线都用这张">★</button>`}
          <button class="h3-hist-ask" data-img-hist-prompt="${esc(v.url)}" title="查看/套用这版提示词">文</button>
          <label class="h3-hist-check" title="勾选用于对比"><input type="checkbox" data-img-check="${esc(v.url)}"></label>
        </div>`;
    }).join('')}
      </div>`;
    syncCompareBtn();
    stampSizes(box);
    return;
  }
  if (kind !== 'video') { box.hidden = true; box.innerHTML = ''; return; }
  const list = segVersions(n);
  if (!list.length) { box.hidden = true; box.innerHTML = ''; return; }
  const fin = finalVideoUrl(n);
  box.hidden = false;
  box.innerHTML = `
    <div class="h3-hist-head">
      <b>生成历史</b><em>${list.length} 个版本 · 勾 2 条以上可对比</em>
      <button class="h3-hist-cmp" data-hist-compare disabled>对比播放</button>
    </div>
    <div class="h3-hist-list">
      ${list.map((r, i) => {
        const u = mediaUrl(r);
        const on = !!u && u === fin;
        const meta = [
          r.name || versionName(n, i),
          r.createdAt ? new Date(r.createdAt).toLocaleString('zh-CN', { hour12: false }) : '',
          r.seed !== '' && r.seed != null ? `seed ${r.seed}` : ''
        ].filter(Boolean).join(' · ');
        return `<div class="h3-hist-item${on ? ' on' : ''}" data-ver-url="${esc(u)}" title="${esc(meta)}">
          <video src="${esc(u)}" muted loop playsinline preload="metadata"></video>
          <span class="h3-hist-no">${esc(versionName(n, i))}</span>
          ${on ? '<span class="h3-hist-final">最终</span>'
            : `<button class="h3-hist-star" data-ver-set="${esc(u)}" title="设为最终输出">★</button>`}
          <button class="h3-hist-ask" data-ver-prompt="${esc(u)}" title="查看这版提示词">文</button>
          <label class="h3-hist-check" title="勾选用于对比"><input type="checkbox" data-ver-check="${esc(u)}"></label>
        </div>`;
      }).join('')}
    </div>`;
  syncCompareBtn();
}

function selectedVersionUrls() {
  const box = $('#panelHistory');
  if (!box) return [];
  return [...box.querySelectorAll('[data-ver-check]')]
    .filter(x => x.checked)
    .map(x => x.dataset.verCheck);
}

function selectedImageUrls() {
  const box = $('#panelHistory');
  if (!box) return [];
  return [...box.querySelectorAll('[data-img-check]')]
    .filter(x => x.checked)
    .map(x => x.dataset.imgCheck);
}

function syncCompareBtn() {
  const imgBtn = $('#panelHistory [data-img-compare]');
  if (imgBtn) {
    const cnt = selectedImageUrls().length;
    imgBtn.disabled = cnt < 2;
    imgBtn.textContent = cnt >= 2 ? `对比 (${cnt})` : '对比';
  }
  const btn = $('#panelHistory [data-hist-compare]');
  if (!btn) return;
  const cnt = selectedVersionUrls().length;
  btn.disabled = cnt < 2;
  btn.textContent = cnt >= 2 ? `对比播放 (${cnt})` : '对比播放';
}

/* 图片历史：把某版提示词载回输入框（图片没有 seg.results 结构，统一走版本池） */
function loadImageHistoryPrompt(n, url) {
  const h = imageVersions(n).find(x => x.url === url);
  if (!h) return false;
  setPromptText(n, h.prompt || '');
  setPromptOf(n, h.prompt || '');
  updatePromptFoot();
  scheduleSave();
  return true;
}

/* 图片多版本对比：并排看构图/细节，点图放大 */
function openImageCompare(n, urls) {
  if (!n) return;
  const all = imageVersions(n);
  let pick = Array.isArray(urls) && urls.length ? all.filter(h => urls.includes(h.url)) : all;
  if (pick.length < 2) { toast('至少选 2 张图片才能对比', true); return; }
  const at = h => all.findIndex(v => v.url === h.url);
  // 和面板里的版本条同序：最新的排前面
  pick = pick.slice().sort((a, b) => at(b) - at(a)).slice(0, 6);
  cmpNodeId = n.id;
  cmpMode = 'image';
  const cur = finalImageUrl(n);
  const more = all.length > pick.length ? `（共 ${all.length} 版，显示 ${pick.length} 版）` : '';
  $('#compareTitle').textContent = `${nodeTitle(n)} · ${pick.length} 版图片对比${more}`;
  $('#compareModal').classList.add('img-mode');
  $('#compareGrid').innerHTML = pick.map(h => {
    const idx = all.findIndex(v => v.url === h.url);
    const meta = [
      versionLabel(h, idx),
      h.model || '图片',
      h.seed !== '' && h.seed != null ? `seed ${h.seed}` : '',
      h.ts ? new Date(h.ts).toLocaleString('zh-CN', { hour12: false }) : ''
    ].filter(Boolean).join(' · ');
    return `<div class="h3-cmp-item">
      <img src="${esc(thumbUrlFor(h.url, 1280))}" data-src="${esc(h.url)}" alt="" data-cmp-img="${esc(h.url)}" title="点击放大">
      <div class="h3-cmp-foot">
        <span title="${esc(meta)}">${esc(meta)}</span>
        <span class="h3-cmp-px" data-size-for="${esc(h.url)}"></span>
        <span class="h3-cmp-btns">
          ${h.url === cur ? '<b>最终</b>' : `<button data-cmp-img-set="${esc(h.url)}">设为最终</button>`}
          <button data-cmp-img-prompt="${esc(h.url)}">提示词</button>
        </span>
      </div>
    </div>`;
  }).join('');
  $('#compareModal').hidden = false;
  stampSizes($('#compareGrid'));
}

function openCompare(n, urls) {
  if (!n) return;
  const list = segVersions(n);
  let pick = Array.isArray(urls) && urls.length ? list.filter(r => urls.includes(mediaUrl(r))) : list;
  if (pick.length < 2) { toast('至少要有 2 个版本才能对比', true); return; }
  pick = pick.slice(0, 6);
  cmpNodeId = n.id;
  cmpMode = 'video';          // 图片对比 openImageCompare 里会设 'image'
  const fin = finalVideoUrl(n);
  const more = list.length > pick.length ? `（共 ${list.length} 版，显示最新 ${pick.length} 版）` : '';
  $('#compareTitle').textContent = `${nodeTitle(n)} · ${pick.length} 个版本对比${more}`;
  $('#compareModal').classList.remove('img-mode');
  cmpSound = 'mute';          // 每次打开重置为静音，避免上一轮的全局出声吓到人
  $('#compareGrid').innerHTML = pick.map(r => {
    const u = mediaUrl(r);
    const idx = list.indexOf(r);
    const dur = Number(r.duration || 0);
    return `<div class="h3-cmp-item" data-cmp-item="${esc(u)}">
      <video src="${esc(u)}" muted playsinline preload="metadata" data-cmp-vid="${esc(u)}"></video>
      <div class="h3-cmp-foot">
        <span>${esc(versionName(n, idx))} · ${dur ? dur.toFixed(1) + 's' : '—'}</span>
        <span class="h3-cmp-btns">
          <button class="h3-cmp-solo" data-cmp-solo="${esc(u)}" title="只听这一版的声音">🔊</button>
          ${u === fin ? '<b>最终输出</b>' : `<button data-cmp-set="${esc(u)}">设为最终</button>`}
          <button data-cmp-prompt="${esc(u)}">提示词</button>
        </span>
      </div>
    </div>`;
  }).join('');
  paintSoundBtn();
  $('#comparePrompts').hidden = false;   // 视频版有逐版 prompt 记录，给逐行对比
  $('#comparePrompts').textContent = '提示词对比';
  $('#comparePrompts').classList.remove('on');
  $('#compareNote').textContent = '默认静音同步播放。点「声音：静音」循环切换：全部出声 → 只听某一条 → 回到静音；或点某一条的 🔊 直接单听。点「提示词对比」逐行比对各版提示词，相同行淡化、改动行标色。';
  $('#compareModal').hidden = false;
  setTimeout(playAllCompare, 80);
}

/* ---- 声音选项：mute=全静音（默认）/ all=各版同时出声 / 单选某条=只听它 ---- */
let cmpSound = 'mute';
let cmpMode = 'video';   // 'video' | 'image'（提示词对比/声音按钮只对视频版有意义）

function cmpVideos() { return [...$('#compareGrid').querySelectorAll('video')]; }

function applyCmpSound() {
  const modal = $('#compareModal');
  const soloing = cmpSound !== 'mute' && cmpSound !== 'all';
  cmpVideos().forEach(v => {
    const u = v.dataset.cmpVid || v.getAttribute('src') || '';
    const solo = soloing && u === cmpSound;
    v.muted = cmpSound === 'mute' || (soloing && !solo);
    v.volume = 1;
    const item = v.closest('.h3-cmp-item');
    if (item) item.classList.toggle('soloing', solo);
  });
  if (modal) modal.classList.toggle('soloing', soloing);
  paintSoundBtn();
}

function paintSoundBtn() {
  const btn = $('#compareSound');
  if (!btn) return;
  if (cmpMode !== 'video') { btn.hidden = true; return; }
  btn.hidden = false;
  if (cmpSound === 'mute') btn.textContent = '声音：静音';
  else if (cmpSound === 'all') btn.textContent = '声音：全部出声';
  else {
    // 单选态显示版本号
    const n = nodeById(cmpNodeId);
    const list = n ? segVersions(n) : [];
    const idx = list.findIndex(r => mediaUrl(r) === cmpSound);
    btn.textContent = '声音：只听 ' + (idx >= 0 ? versionName(n, idx) : '该版');
  }
}

function cycleCmpSound() {
  const vids = cmpVideos();
  if (!vids.length) return;
  const urls = vids.map(v => v.dataset.cmpVid || '');
  if (cmpSound === 'mute') cmpSound = 'all';
  else if (cmpSound === 'all') cmpSound = urls[0] || 'mute';
  else {
    const i = urls.indexOf(cmpSound);
    if (i >= 0 && i < urls.length - 1) cmpSound = urls[i + 1];
    else cmpSound = 'mute';
  }
  applyCmpSound();
  // 切到出声时把没播的都播起来，听感连贯
  if (cmpSound !== 'mute') playAllCompare();
}

function playAllCompare() {
  const vids = cmpVideos();
  vids.forEach(v => { try { v.currentTime = 0; } catch (e) { } });
  vids.forEach(v => { const p = v.play(); if (p && p.catch) p.catch(() => { }); });
  if (cmpMode === 'video') applyCmpSound();   // 重播后音量态可能被浏览器重置，重新贴
}
function pauseAllCompare() {
  cmpVideos().forEach(v => v.pause());
}
function closeCompare() {
  pauseAllCompare();
  $('#compareModal').classList.remove('img-mode');
  $('#compareModal').hidden = true;
  $('#compareGrid').innerHTML = '';
  $('#comparePrompts').hidden = true;
  cmpNodeId = '';
  cmpSound = 'mute';
  cmpMode = 'video';
}

/* ---- 提示词逐行对比：相同行淡化，独有行高亮 ----
   算法：以「其他版都有的行」做公共行集合——某版里与公共行相同的行降透明度，
   只在某版出现的行整行标色（绿=这版新增，红点=其余版没有）。 */
function cmpPromptsOf(n, grid) {
  return [...grid.querySelectorAll('.h3-cmp-item')].map(item => {
    const u = item.dataset.cmpItem || '';
    const list = segVersions(n);
    const r = list.find(x => mediaUrl(x) === u);
    return { url: u, item, lines: String((r && r.prompt) || '').split('\n') };
  });
}

function openComparePrompts() {
  const n = nodeById(cmpNodeId);
  const grid = $('#compareGrid');
  if (!n || !grid) return;
  const entries = cmpPromptsOf(n, grid).filter(e => e.lines.some(l => l.trim()));
  if (entries.length < 2) { toast('这些版本没有可对比的提示词记录', true); return; }
  // 公共行：所有版都出现的「非空行原文」
  const lineSets = entries.map(e => new Set(e.lines.map(l => l.trim()).filter(Boolean)));
  const common = new Set();
  const first = lineSets[0];
  first.forEach(l => { if (lineSets.every(s => s.has(l))) common.add(l); });
  const body = entries.map((e, ei) => {
    const rows = e.lines.map(l => {
      const t = l.trim();
      if (!t) return '<div class="h3-pd-row empty">&nbsp;</div>';
      if (common.has(t)) return `<div class="h3-pd-row same">${esc(l)}</div>`;
      return `<div class="h3-pd-row diff" data-pd-ver="${ei}">${esc(l)}</div>`;
    }).join('');
    const list = segVersions(n);
    const idx = list.findIndex(x => mediaUrl(x) === e.url);
    return `<div class="h3-pd-col" data-pd-col="${ei}">
      <div class="h3-pd-head">${esc(versionName(n, idx))}</div>
      <div class="h3-pd-body">${rows || '<div class="h3-pd-row empty">（无提示词记录）</div>'}</div>
    </div>`;
  }).join('');
  grid.innerHTML = `<div class="h3-pd-wrap">${body}</div>`;
  pauseAllCompare();
  $('#comparePrompts').textContent = '返回画面对比';
  $('#comparePrompts').classList.add('on');
  $('#compareNote').textContent = '逐行对比：淡色 = 各版相同的行；高亮 = 只有该版改动的行。点「返回画面对比」回到视频。';
}

function closeComparePrompts() {
  // 重建画面对比视图（直接重开，声音态由 openCompare 重置为静音）
  const n = nodeById(cmpNodeId);
  if (!n) return;
  openCompare(n);   // 不带 urls = 全部版本
}

/* ------------------------------ 操作日志 -------------------------------- */
/* 与 static/js/canvas.js 的 addGenerationLog 同结构。差异点：这里连
   「脚本 / 接口提交」的记录也一起读——run_v73_units.py 提交时会往 canvas.logs
   写一条 running、完成时改成 success/failed，提示词全文都在里面。 */
const LOG_STATUS_TEXT = { running: '运行中', success: '完成', failed: '失败', done: '完成' };

function openOpLog() {
  renderOpLog();
  $('#opLogModal').hidden = false;
}
function closeOpLog() { $('#opLogModal').hidden = true; }

function renderOpLog() {
  const box = $('#opLogList');
  if (!box) return;
  const logs = (state.canvas && Array.isArray(state.canvas.logs)) ? state.canvas.logs : [];
  $('#opLogTitle').textContent = `画布操作日志 · ${logs.length} 条`;
  if (!logs.length) {
    box.innerHTML = `<div class="h3-oplog-empty">还没有记录。画布上点「生成」或脚本接口提交后，这里会留下时间、模型、seed 与该次提交的完整提示词。</div>`;
    return;
  }
  box.innerHTML = logs.map((l, i) => {
    const st = String(l.status || 'success');
    const cls = ['running', 'success', 'failed', 'done'].includes(st)
      ? (st === 'done' ? 'success' : st) : 'success';
    const t = l.createdAt ? new Date(l.createdAt).toLocaleString('zh-CN', { hour12: false }) : '';
    const req = l.request || {};
    const seed = req.seed ?? l.seed ?? '';
    const taskId = req.task_id || req.taskId || req.prompt_id || '';
    const out = (l.outputs || []).map(o => (typeof o === 'string' ? o : o.url || o.value || '')).filter(Boolean)[0] || '';
    const refs = Array.isArray(l.refs) ? l.refs.filter(r => typeof r === 'string') : [];
    const unit = l.unit || (l.nodeType || '').replace('H3-', '') || '—';
    const ms = Number(l.runMs || 0);
    const meta = [l.model || l.platform || '', seed !== '' ? `seed ${seed}` : '', taskId ? 'task ' + String(taskId).slice(0, 8) : '']
      .filter(Boolean).join(' · ');
    return `<div class="h3-oplog-item" data-open="0" data-idx="${i}">
      <div class="h3-oplog-row" data-oplog-toggle>
        <span class="h3-oplog-dot s-${cls}"></span>
        <span class="h3-oplog-unit">${esc(unit)}</span>
        <span class="h3-oplog-meta">${esc(LOG_STATUS_TEXT[st] || st)} · ${esc(meta)}</span>
        <span class="h3-oplog-time">${esc(t)}</span>
      </div>
      <div class="h3-oplog-body">
        <div class="h3-oplog-kv">
          <span><b>用时</b> ${ms ? (ms / 1000).toFixed(1) + 's' : '—'}</span>
          <span><b>参考图</b> ${refs.length ? esc(refs.join(' / ')) : '—'}</span>
          <span><b>提示词</b> ${(l.prompt || '').length} 字</span>
        </div>
        ${l.error ? `<div class="h3-oplog-kv" style="color:var(--h3-danger)"><span>${esc(String(l.error).slice(0, 400))}</span></div>` : ''}
        <pre class="h3-oplog-prompt">${esc(l.prompt || '(无提示词)')}</pre>
        <div class="h3-oplog-acts">
          <button data-oplog-copy="${i}">复制提示词</button>
          ${out ? `<button data-oplog-pick="${i}">载入到提示词框</button>` : ''}
          ${out ? `<button data-oplog-open="${esc(out)}">播放输出</button>` : ''}
        </div>
      </div>
    </div>`;
  }).join('');
}

function opLogIndexFromEvent(e) {
  const el = e.target.closest('[data-idx]');
  return el ? Number(el.dataset.idx) : -1;
}

/* ---------------------------- 画布命名版本 ------------------------------ */
/* 与 _backups 的区别：那套是「每次保存前自动留一份，只留 30 份」用来撤销手滑；
   这里是手动打点、永久保留，用来「三个月后回到这一版」。版本里存了每段提示词
   的指纹，因此能看出恢复后到底哪几段变了。 */

function openVerHist() {
  $('#verHistModal').hidden = false;
  renderVerHist();
}

function closeVerHist() { $('#verHistModal').hidden = true; }

async function renderVerHist() {
  const box = $('#verHistList');
  if (!box) return;
  box.innerHTML = '<div class="h3-oplog-empty">读取中…</div>';
  let rows = [];
  try {
    const data = await jsonFetch(`/api/canvases/${encodeURIComponent(CANVAS_ID)}/versions`);
    rows = data.versions || [];
  } catch (err) {
    box.innerHTML = `<div class="h3-oplog-empty">读取失败：${esc(err.message)}</div>`;
    return;
  }
  $('#verHistTitle').textContent = `画布版本 · ${rows.length} 个`;
  if (!rows.length) {
    box.innerHTML = '<div class="h3-oplog-empty">还没打过版本。点右上「打一个版本」，把当前提示词、参考图与连线完整固化下来。</div>';
    return;
  }
  box.innerHTML = rows.map(v => {
    const t = v.created_at ? new Date(v.created_at).toLocaleString('zh-CN', { hour12: false }) : '';
    return `<div class="h3-oplog-item">
      <div class="h3-oplog-row">
        <span class="h3-oplog-dot s-success"></span>
        <span class="h3-oplog-unit">${esc(v.label || '未命名')}</span>
        <span class="h3-oplog-meta">${v.node_count || 0} 节点 · ${v.unit_count || 0} 单元 · ${esc(v.prompt_sha256 || '')}</span>
        <span class="h3-oplog-time">${esc(t)}</span>
      </div>
      <div class="h3-oplog-body" style="display:block">
        ${v.note ? `<div class="h3-oplog-kv"><span>${esc(v.note)}</span></div>` : ''}
        <div class="h3-oplog-acts">
          <button data-ver-restore="${esc(v.version_id)}">恢复到这一版</button>
        </div>
      </div>
    </div>`;
  }).join('');
}

async function createCanvasVersion() {
  /* 站内输入弹窗（基线偏移 #4）：原生 window.prompt 是浏览器顶部一条白条，压在深色
     画布上很割裂；补丁层 canvas-dialog.js 没加载时退回原生，语义一致（取消返回 null）。 */
  const label = window.sitePrompt
    ? await window.sitePrompt({
      title: '打一个版本', label: '版本名称',
      placeholder: '例如：v9 补脸后 / 全量跑完',
      note: '把当前提示词、参考图与连线完整固化一份，之后能一键恢复。',
      okText: '留档'
    })
    : window.prompt('给这一版起个名字（例如：v9 补脸后 / 全量跑完）');
  if (!label) return;
  try {
    const data = await jsonFetch(`/api/canvases/${encodeURIComponent(CANVAS_ID)}/versions`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ label })
    });
    const v = data.version || {};
    toast(`已留档「${v.label || label}」· ${v.node_count || 0} 节点`);
    if (!$('#verHistModal').hidden) renderVerHist();
  } catch (err) {
    toast('留档失败：' + err.message, true);
  }
}

async function restoreCanvasVersion(versionId) {
  if (!versionId) return;
  if (!window.confirm('恢复到这一版会覆盖当前画布。当前状态会先自动留一版，确认恢复？')) return;
  try {
    await jsonFetch(`/api/canvases/${encodeURIComponent(CANVAS_ID)}/versions/${encodeURIComponent(versionId)}/restore`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ keep_current: true })
    });
    toast('已恢复，正在重新载入…');
    setTimeout(() => location.reload(), 600);
  } catch (err) {
    toast('恢复失败：' + err.message, true);
  }
}

/* ------------------------------ 单版提示词 ------------------------------- */
let verCtx = { nodeId: '', url: '' };

function openVersionPrompt(n, url) {
  if (!n) return;
  const list = segVersions(n);
  const v = list.find(r => mediaUrl(r) === url);
  if (!v) return;
  verCtx = { nodeId: n.id, url };
  const idx = list.indexOf(v);
  const meta = [
    versionName(n, idx),
    v.createdAt ? new Date(v.createdAt).toLocaleString('zh-CN', { hour12: false }) : '',
    v.seed !== '' && v.seed != null ? `seed ${v.seed}` : '',
    Number(v.duration) ? `${Number(v.duration).toFixed(1)}s` : ''
  ].filter(Boolean).join(' · ');
  $('#verTitle').textContent = `${nodeTitle(n)} · ${versionName(n, idx)}`;
  $('#verMeta').textContent = meta;
  const prompt = String(v.prompt || '');
  const pre = $('#verPrompt');
  pre.textContent = prompt || '这版没有记录提示词（功能上线前的旧版本）';
  pre.classList.toggle('empty', !prompt);
  $('#verApply').disabled = !prompt;
  $('#verModal').hidden = false;
}
function closeVersionPrompt() {
  $('#verModal').hidden = true;
  verCtx = { nodeId: '', url: '' };
}
function applyVersionPrompt() {
  const n = nodeById(verCtx.nodeId);
  const v = n ? segVersions(n).find(r => mediaUrl(r) === verCtx.url) : null;
  if (!n || !v || !v.prompt) return;
  if (state.panelId !== n.id) openPanel(n.id);
  setPromptText(n, v.prompt);
  setPromptOf(n, v.prompt);
  updatePromptFoot();
  scheduleSave();
  closeVersionPrompt();
  toast('已套用这版提示词');
}

function toolBtn(act, icon, label) {
  return `<button class="h3-tool" data-tool="${act}">${icon}<span>${label}</span></button>`;
}
/* 「H3 转换」开关放在提示框脚注（#refConvBtn），不放工具栏。
   2026-11-15 实测：工具栏单行 nowrap，内容宽 736px、可视只有 424px，
   第 7 颗按钮（95px）被推到横向滚动区外（按钮左 1224 > 工具栏右 1219），
   用户打开面板根本看不见 —— 放到提示词框下面，永远可见，语义也更贴：
   它切的就是「这段提示词的引用怎么处理」。 */
function syncRefConvBtn() {
  const btn = $('#refConvBtn');
  if (!btn) return;
  const on = refConvertOn();
  const cnt = mixedRefCount(promptTextOf($('#promptBox')));
  btn.classList.toggle('on', on);
  btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  btn.textContent = `引用转换 ${on ? '开' : '关'}`;
  btn.title = on
    ? (cnt ? `${cnt} 处 {{Mixed N}}：框里显示成 P1，提交时写成 <Picture N>。点一下关掉（原文原样提交）。`
           : '开：{{Mixed 1}} 这类引用显示成 P1 图，提交时写成 <Picture 1>。点一下关掉。')
    : '关：{{Mixed 1}} 这类引用不识别、不改写，原文原样提交。点一下打开。';
}

function toggleRefConvert() {
  /* 只动「这台机器上的显示与提交口径」，不碰提示词一个字：
     关掉后 {{Mixed 1}} 退回纯文本；再打开又变回缩略图。 */
  const on = !refConvertOn();
  setRefConvert(on);
  const n = nodeById(state.panelId);
  renderPanel();
  /* 开关只改「怎么显示」，提示词字符一个没变 —— renderPanel 里「文本没变就不重绘」
     会把编辑器留在旧状态（关掉后还挂着一排 chip）。这里显式重画一次。 */
  if (n) { setPromptText(n, promptOf(n)); syncRefConvBtn(); }
  const cnt = n ? mixedRefCount(promptOf(n)) : 0;
  toast(on
    ? (cnt ? `H3 转换已开 · 这 ${cnt} 处引用提交时写成 <Picture N>` : 'H3 转换已开')
    : 'H3 转换已关 · 提示词原样提交');
}
function refTagOf(kind, index) {
  const tag = kind === 'image' ? 'Picture' : kind === 'audio' ? 'Audio' : 'Video';
  return `<${tag} ${index}>`;
}

/* 点参考缩略图：把 <Picture N> 插到提示词光标处（图片直接变成行内小图） */
function insertRefTag(n, kind, index) {
  const box = $('#promptBox');
  if (!box || !n || !index) return;
  const text = refTagOf(kind, index);
  if ('value' in box) {
    const start = box.selectionStart ?? box.value.length;
    const end = box.selectionEnd ?? start;
    const before = box.value.slice(0, start);
    const after = box.value.slice(end);
    const pad = before && !/\s$/.test(before) ? ' ' : '';
    box.value = before + pad + text + after;
    const caret = start + pad.length + text.length;
    box.selectionStart = box.selectionEnd = caret;
    setPromptOf(n, box.value);
    updatePromptFoot();
    box.focus();
    scheduleSave();
    toast('已插入 ' + text);
    return;
  }
  const refKind = kind === 'image' ? 'picture' : kind === 'audio' ? 'audio' : 'video';
  const url = promptRefUrls(n, refKind)[index - 1] || '';
  const before = textBeforeRange(currentRange(), box);
  const pad = before && !/\s$/.test(before) ? ' ' : '';
  const nodes = [];
  if (pad) nodes.push(document.createTextNode(pad));
  if (url) {
    const tpl = document.createElement('template');
    tpl.innerHTML = promptChipHtml(refKind, index, url);
    nodes.push(tpl.content.firstChild);
  } else {
    nodes.push(document.createTextNode(text));
  }
  nodes.push(document.createTextNode(' '));
  box.focus();
  insertNodesAtCaret(nodes);
  togglePromptEmpty(box);
  setPromptOf(n, promptTextOf(box));
  updatePromptFoot();
  scheduleSave();
  toast('已插入 ' + text);
}

function refChip(m, i, kind) {
  const url = mediaUrl(m);
  const inner = kind === 'audio'
    ? `<div style="display:grid;place-items:center;height:100%">${ICON.audio}</div>`
    : `<img src="${esc(thumbUrlFor(url, 168))}" data-src="${esc(url)}" alt="" draggable="false">`;
  const label = m.name || m.label || `参考 ${i}`;
  const tag = refTagOf(kind, i);
  return `<div class="h3-ref" draggable="true" data-ref="${esc(url)}" data-kind="${kind}" data-ref-index="${i}"
    title="拖动能换顺序 · 点击插入 ${esc(tag)} · Shift+点击预览 · ${esc(label)}">
    ${inner}<i>${kind === 'image' ? 'P' : kind === 'audio' ? 'A' : 'V'}${i}</i>
    <button class="h3-ref-x" data-ref-del="${esc(url)}" title="移除这条参考">${ICON.x}</button>
  </div>`;
}

/* <Picture n> 等引用越界是硬错误；有参考但没引用只做轻提示 */
function h3RefIssue(n, text) {
  const up = upstreamMedia(n.id);
  const use = h3RefUsage(text);
  const overflow = (ids, count, label, tag) => {
    const bad = [...new Set(ids.filter(i => i < 1 || i > count))];
    return bad.length ? `<${tag} ${bad[0]}> 超出当前 ${count} 个${label}` : '';
  };
  const hard = [
    overflow(use.images, up.images.length, '参考图', 'Picture'),
    overflow(use.videos, up.videos.length, '参考视频', 'Video'),
    overflow(use.audios, up.audios.length, '参考音频', 'Audio')
  ].find(Boolean);
  if (hard) return { level: 'warn', text: hard, hard: true };
  const unused = [];
  if (up.images.length && !new Set(use.images).size) unused.push(`${up.images.length} 张图`);
  if (up.videos.length && !new Set(use.videos).size) unused.push(`${up.videos.length} 段视频`);
  if (up.audios.length && !new Set(use.audios).size) unused.push(`${up.audios.length} 段音频`);
  const samples = [];
  if (up.images.length) samples.push('<Picture 1>');
  if (up.videos.length) samples.push('<Video 1>');
  if (up.audios.length) samples.push('<Audio 1>');
  return unused.length ? { level: 'info', text: `还没引用 ${unused.join('、')}（用 ${samples.join(' / ')} 这类写法）` } : null;
}

function updatePromptFoot() {
  const n = nodeById(state.panelId);
  const val = promptTextOf($('#promptBox'));
  $('#undoAdapt').addEventListener('click', () => undoAdapt(nodeById(state.panelId)));
  /* 字数和旧画布引用一起报：转换开着的时候，用户得知道「这几处会变成 <Picture N>」 */
  const refs = refConvertOn() ? mixedRefCount(val) : 0;
  const lack = refs ? refLackCount(n, val) : 0;
  const count = $('#promptCount');
  count.textContent = `${val.length} 字` + (refs ? ` · 引用 ${refs} 处` : '') + (lack ? ` · 缺 ${lack} 处` : '');
  count.classList.toggle('warn', !!lack);
  count.title = lack
    ? `${lack} 处引用没有对应素材（这个节点接的素材不够）：框里虚线那几枚就是，接上素材或把编号改小`
    : refs
      ? `${refs} 处 {{Mixed N}} 这类引用：框里显示成 P1，提交时写成 <Picture N>（脚注「引用转换」可关）`
      : '';
  syncRefConvBtn();
  const hint = $('#promptHint');
  if (!n) return;
  if (isVideoGen(n)) {
    if (val.trim() === SIX_SECTION.trim()) {
      hint.className = 'h3-hint';
      hint.textContent = '六段式骨架已插入，把占位内容换成中文描述';
      return;
    }
    const miss = SECTIONS.filter(k => !new RegExp('(^|\\n)\\s*' + k + '\\s*:', 'i').test(val));
    const dur = durationOf(n);
    // 只看「」里的台词口播速度，描述性文字不算
    const spoken = (val.match(/「[^」]*」/g) || []).join('');
    const zh = (spoken.match(/[\u4e00-\u9fa5]/g) || []).length;
    const ref = val ? h3RefIssue(n, val) : null;
    if (val && miss.length) {
      hint.className = 'h3-hint warn';
      hint.textContent = `缺 ${miss.length} 段`;
      hint.title = '缺少：' + miss.join(' / ') + '（点上方「六段式」补齐）';
    } else if (ref && ref.level === 'warn') {
      hint.className = 'h3-hint warn';
      hint.textContent = ref.text;
    } else if (val && zh > dur * 5) {
      hint.className = 'h3-hint warn';
      hint.textContent = `台词 ${zh} 字 / ${dur}s 偏快（上限约 ${dur * 5} 字）`;
    } else if (ref) {
      hint.className = 'h3-hint';
      hint.textContent = `六段式完整 · ${ref.text}`;
    } else if (val) {
      hint.className = 'h3-hint ok';
      hint.textContent = '六段式完整';
    } else {
      hint.className = 'h3-hint';
      hint.textContent = '';
    }
  } else {
    hint.className = 'h3-hint';
    hint.textContent = '';
  }
}
const SECTIONS = ['subject_definitions', 'summary', 'retention_analysis', 'detailed_description', 'overall_soundscape', 'non_diegetic_music'];

/* 面板位置/大小记忆：拖动后固定在原位，双击标题栏复位 */
const PANEL_BOX_KEY = 'h3.panelBox';
const PANEL_POS_KEY = 'h3.panelPos';
const PANEL_MIN_W = 360, PANEL_MIN_H = 240;

function loadPanelJson(key) {
  try { return JSON.parse(localStorage.getItem(key) || 'null'); } catch (e) { return null; }
}
function savePanelJson(key, val) {
  try {
    if (val == null) localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify(val));
  } catch (e) { }
}
function panelBox() {
  const b = loadPanelJson(PANEL_BOX_KEY);
  return b && b.w > 0 && b.h > 0 ? b : null;
}
/* 把记住的尺寸套到面板上；必须在 renderPanel 之前调用，输入框才能正确撑满 */
function applyPanelSizing() {
  const p = $('#panel');
  if (!p) return;
  const box = panelBox();
  if (box) {
    p.style.width = clamp(box.w, PANEL_MIN_W, innerWidth - 16) + 'px';
    p.style.height = clamp(box.h, PANEL_MIN_H, innerHeight - 16) + 'px';
    p.classList.add('sized');
  } else {
    p.classList.remove('sized');
    p.style.height = '';
  }
}

/* 面板定位：用户拖过就固定在拖到的位置，否则贴在节点下方 */
function placePanel() {
  const p = $('#panel');
  if (!p || p.hidden) return;
  const n = nodeById(state.panelId);
  if (!n) return;
  const box = panelBox();
  const saved = loadPanelJson(PANEL_POS_KEY);
  const pw = clamp(box ? box.w : 640, PANEL_MIN_W, innerWidth - 16);
  const ph = clamp(box ? box.h : (panelH || (panelH = p.offsetHeight || 380)), PANEL_MIN_H, innerHeight - 16);

  applyPanelSizing();

  let left, top;
  if (saved && Number.isFinite(saved.x) && Number.isFinite(saved.y)) {
    left = clamp(saved.x, 8, Math.max(8, innerWidth - pw - 8));
    top = clamp(saved.y, 56, Math.max(56, innerHeight - ph - 8));
  } else {
    const r = rectOf(n);
    const scale = state.view.s;
    const sx = state.view.x + r.x * scale;
    const sy = state.view.y + r.y * scale;
    const sw = r.w * scale, sh = r.h * scale;
    left = clamp(sx + sw / 2 - pw / 2, 16, Math.max(16, innerWidth - pw - 16));
    top = sy + sh + 14;
    if (top + ph > innerHeight - 16) {
      const above = sy - ph - 14;
      if (above >= 64) {
        top = above;
      } else {
        // 上下都放不下：挪到节点右侧/左侧，纵向对齐，尽量不压住节点
        const rightSide = sx + sw + 16;
        if (rightSide + pw <= innerWidth - 16) left = rightSide;
        else if (sx - pw - 16 >= 16) left = sx - pw - 16;
        else left = clamp(innerWidth - pw - 16, 16, innerWidth);
        top = clamp(sy + sh / 2 - ph / 2, 64, innerHeight - ph - 16);
      }
    }
  }
  p.style.left = left + 'px';
  p.style.top = top + 'px';
  p.style.width = pw + 'px';
}

/* 拖动面板：抓手是顶部标题栏，双击复位到自动位置 */
function bindPanelDrag() {
  const p = $('#panel');
  const head = p.querySelector('.h3-panel-head');
  let drag = null;

  head.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    if (e.target.closest('button, input, textarea, .h3-panel-close')) return;
    const r = p.getBoundingClientRect();
    drag = { dx: e.clientX - r.left, dy: e.clientY - r.top };
    p.classList.add('dragging');
    try { head.setPointerCapture(e.pointerId); } catch (err) { }
    e.preventDefault();
  });

  head.addEventListener('pointermove', e => {
    if (!drag) return;
    const w = p.offsetWidth, h = p.offsetHeight;
    p.style.left = clamp(e.clientX - drag.dx, 8, Math.max(8, innerWidth - w - 8)) + 'px';
    p.style.top = clamp(e.clientY - drag.dy, 56, Math.max(56, innerHeight - h - 8)) + 'px';
  });

  const stopDrag = () => {
    if (!drag) return;
    drag = null;
    p.classList.remove('dragging');
    savePanelJson(PANEL_POS_KEY, { x: p.offsetLeft, y: p.offsetTop });
    panelH = 0;
  };
  head.addEventListener('pointerup', stopDrag);
  head.addEventListener('pointercancel', stopDrag);

  head.addEventListener('dblclick', e => {
    if (e.target.closest('button')) return;
    savePanelJson(PANEL_POS_KEY, null);
    savePanelJson(PANEL_BOX_KEY, null);
    p.classList.remove('sized');
    p.style.width = '';
    p.style.height = '';
    panelH = 0;
    renderPanel();
    placePanel();
    toast('面板位置和大小已复位');
  });
}

/* 缩放面板：右下角手柄 */
function bindPanelResize() {
  const p = $('#panel');
  const grip = $('#panelResize');
  let start = null;

  grip.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    const r = p.getBoundingClientRect();
    start = { w: r.width, h: r.height, x: e.clientX, y: e.clientY };
    p.classList.add('resizing', 'sized');
    $('#promptBox').style.height = '';
    try { grip.setPointerCapture(e.pointerId); } catch (err) { }
    e.preventDefault();
    e.stopPropagation();
  });

  grip.addEventListener('pointermove', e => {
    if (!start) return;
    const w = clamp(start.w + (e.clientX - start.x), PANEL_MIN_W, innerWidth - 16);
    const h = clamp(start.h + (e.clientY - start.y), PANEL_MIN_H, innerHeight - 16);
    p.style.width = w + 'px';
    p.style.height = h + 'px';
    p.style.left = clamp(p.offsetLeft, 8, Math.max(8, innerWidth - w - 8)) + 'px';
    p.style.top = clamp(p.offsetTop, 56, Math.max(56, innerHeight - h - 8)) + 'px';
  });

  const stopResize = () => {
    if (!start) return;
    start = null;
    p.classList.remove('resizing');
    savePanelJson(PANEL_BOX_KEY, { w: p.offsetWidth, h: p.offsetHeight });
    if (!loadPanelJson(PANEL_POS_KEY)) savePanelJson(PANEL_POS_KEY, { x: p.offsetLeft, y: p.offsetTop });
    panelH = 0;
  };
  grip.addEventListener('pointerup', stopResize);
  grip.addEventListener('pointercancel', stopResize);
}

/* --------------------------------- 坐标 --------------------------------- */
function screenToWorld(cx, cy) {
  const b = boardRect();
  return {
    x: (cx - b.left - state.view.x) / state.view.s,
    y: (cy - b.top - state.view.y) / state.view.s
  };
}

/* --------------------------------- 存盘 --------------------------------- */
let saveTimer = null;
let saveQueued = false;
function scheduleSave() {
  state.dirty = true;
  $('#saveState').textContent = '未保存';
  $('#saveState').className = 'dirty';
  /* 撤销快照：防抖到与存盘同节奏，一次连续编辑（打一段提示词/拖一步）只记一步 */
  clearTimeout(undoPush._t);
  undoPush._t = setTimeout(undoPush, 500);
  saveTimer = setTimeout(saveNow, 650);
}
async function saveNow(retry) {
  if (!state.canvas || !CANVAS_ID) return false;
  // 正在保存时不要丢改动：排队并在当前这次结束后补存
  if (state.saving) {
    saveQueued = true;
    for (let i = 0; i < 60 && state.saving; i++) await sleep(100);
    if (state.saving) return false;
    if (!state.dirty) return true;
  }
  state.saving = true;
  clearTimeout(saveTimer);
  try {
    const body = {
      title: state.title || '未命名画布',
      icon: state.canvas.icon || '🎬',
      nodes: state.nodes,
      connections: state.connections,
      viewport: state.view,
      logs: Array.isArray(state.canvas.logs) ? state.canvas.logs : [],
      settings: state.canvas.settings || {},
      client_id: CLIENT_ID,
      base_updated_at: state.baseUpdatedAt || 0
    };
    const data = await jsonFetch('/api/canvases/' + encodeURIComponent(CANVAS_ID), {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    });
    state.baseUpdatedAt = Number(data.canvas?.updated_at || 0);
    state.canvas.updated_at = state.baseUpdatedAt;
    state.dirty = false;
    $('#saveState').textContent = '已同步';
    $('#saveState').className = 'saved';
    return true;
  } catch (err) {
    if (err.status === 409 && !retry) {
      state.baseUpdatedAt = 0;
      state.saving = false;
      return saveNow(true);
    }
    $('#saveState').textContent = '保存失败';
    $('#saveState').className = 'dirty';
    toast('保存失败：' + err.message, true);
    return false;
  } finally {
    state.saving = false;
    if (saveQueued) {
      saveQueued = false;
      if (state.dirty) setTimeout(() => saveNow(), 150);
    }
  }
}

/* 单个视频节点立即落盘：生成完/手动点保存都走这里 */
async function saveVideoNode(n) {
  if (!n) return;
  const ok = await saveNow();
  if (ok) toast(`已保存 · ${nodeTitle(n)}`);
  else if (state.saving) toast('保存进行中，稍后再试', true);
}

/* --------------------------------- 视图 --------------------------------- */
function quantileOf(values, p) {
  const v = values.slice().sort((a, b) => a - b);
  return v[Math.min(v.length - 1, Math.max(0, Math.floor((v.length - 1) * p)))];
}
/* 缩到下限还装不下时的取景锚点：优先连线最多的节点，全都没连线就取节点坐标中位数。
   一个被拖到远空的游离节点能把包围盒撑到几十屏，按包围盒居中会让首屏落进空白区。 */
function fitAnchor(list) {
  const deg = new Map();
  state.connections.forEach(c => {
    deg.set(c.from, (deg.get(c.from) || 0) + 1);
    deg.set(c.to, (deg.get(c.to) || 0) + 1);
  });
  let hub = null, best = 0;
  list.forEach(n => {
    const d = deg.get(n.id) || 0;
    if (d > best) { best = d; hub = n; }
  });
  if (hub) {
    const r = rectOf(hub);
    return { x: r.x + r.w / 2, y: r.y + r.h / 2 };
  }
  const cx = list.map(n => rectOf(n).x + rectOf(n).w / 2);
  const cy = list.map(n => rectOf(n).y + rectOf(n).h / 2);
  return { x: quantileOf(cx, 0.5), y: quantileOf(cy, 0.5) };
}
function fitView() {
  const list = displayNodes();
  if (!list.length) { state.view = { x: 90, y: 90, s: 1 }; applyView(); return; }
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  list.forEach(n => {
    const r = rectOf(n);
    x0 = Math.min(x0, r.x); y0 = Math.min(y0, r.y);
    x1 = Math.max(x1, r.x + r.w); y1 = Math.max(y1, r.y + r.h);
  });
  const b = boardRect();
  const pad = 90;
  const raw = Math.min((b.width - pad * 2) / (x1 - x0 || 1), (b.height - pad * 2) / (y1 - y0 || 1));
  const s = clamp(raw, 0.1, 1.1);
  if (raw < s) {
    // 装不下：包围盒居中会停在节点稀疏的空白带（151 个节点的画布曾因 1 个远空节点整屏全空）
    const a = fitAnchor(list);
    state.view = { x: b.width / 2 - a.x * s, y: b.height / 2 - a.y * s, s };
  } else {
    state.view = {
      x: pad + (b.width - pad * 2 - (x1 - x0) * s) / 2 - x0 * s,
      y: pad + (b.height - pad * 2 - (y1 - y0) * s) / 2 - y0 * s,
      s
    };
  }
  applyView();
  placePanel();
}
/* board 尺寸缓存：避免每次缩放/换算都强制 layout */
let boardRectCache = null;
function boardRect() {
  if (!boardRectCache) boardRectCache = $('#board').getBoundingClientRect();
  return boardRectCache;
}
function invalidateBoardRect() { boardRectCache = null; }

function zoomAt(cx, cy, factor) {
  const b = boardRect();
  const s0 = state.view.s;
  const s1 = clamp(s0 * factor, 0.1, 2.4);
  if (s1 === s0) return;
  const wx = (cx - b.left - state.view.x) / s0;
  const wy = (cy - b.top - state.view.y) / s0;
  state.view.x = cx - b.left - wx * s1;
  state.view.y = cy - b.top - wy * s1;
  state.view.s = s1;
  scheduleFrame({ view: true, panel: true });
}

/* ------------------------------- 布局整理 -------------------------------- */
function tidyLayout() {
  const gens = state.nodes.filter(isGen);
  const absorbed = absorbedOutputIds();
  const placed = new Set();
  let cursorY = 0;
  const ids = gens.map(g => g.id);
  ids.sort((a, b) => {
    const na = Number((String(a).match(/C(\d{1,2})/i) || [])[1] || 999);
    const nb = Number((String(b).match(/C(\d{1,2})/i) || [])[1] || 999);
    return na - nb;
  });
  ids.forEach(gid => {
    const g = nodeById(gid); if (!g) return;
    const refs = connTo(gid).map(c => nodeById(c.from)).filter(Boolean);
    const cols = Math.max(1, Math.min(refs.length, 4));
    refs.forEach((ref, i) => {
      ref.x = (i % cols) * 364;
      ref.y = cursorY + Math.floor(i / cols) * 272;
      ref.w = 332; ref.h = 244;
      placed.add(ref.id);
    });
    const rows = Math.max(1, Math.ceil(refs.length / cols));
    const rowW = refs.length ? cols * 364 - 32 : 0;
    const gy = cursorY + 26;
    // 生成节点放在参考区右侧，连线自然从左往右流
    g.x = rowW + 46; g.y = gy;
    g.w = 430; g.h = 266;
    placed.add(g.id);
    const out = downstreamOutput(gid);
    if (out) { out.x = g.x + 470; out.y = gy; out.w = 430; out.h = 266; placed.add(out.id); }
    cursorY = Math.max(gy + 266, cursorY + rows * 272) + 120;
  });
  // 剩余未被吸收的节点单独一行
  let ox = 0;
  state.nodes.forEach(n => {
    if (placed.has(n.id) || absorbed.has(n.id)) return;
    n.x = ox; n.y = cursorY; ox += 364;
    if (!n.w) n.w = 332;
    if (!n.h) n.h = 244;
  });
  // 被吸收的 output 放回生成节点右侧，保证旧画布打开也整齐
  absorbed.forEach(id => {
    const g = state.nodes.find(x => isGen(x) && connFrom(x.id).some(c => c.to === id));
    const out = nodeById(id);
    if (g && out) { out.x = Number(g.x || 0) + 470; out.y = Number(g.y || 0); out.w = 430; out.h = 266; }
  });
  state.canvas.settings = { ...(state.canvas.settings || {}), h3Tidy: true };
  render();
  fitView();
  scheduleSave();
}

/* ------------------------------- 排版模板 -------------------------------- */
/* 布局预设：条目在 workflows/_spec/canvas_ui.json，动作仍按 key 分派 */
let LAYOUT_PRESETS = [];

function openLayoutMenu(cx, cy) {
  openContextMenu(cx, cy, LAYOUT_PRESETS.map(t => ({
    label: t.name,
    title: t.tip,
    onClick: () => applyLayout(t.key)
  })));
}

function applyLayout(key) {
  if (key === 'category') layoutCategory();
  else if (key === 'grid') layoutShotGrid();
  else if (key === 'review') layoutShotReview();
  else return;
  state.canvas.settings = { ...(state.canvas.settings || {}), layout: key };
  render();
  fitView();
  scheduleSave();
  const preset = LAYOUT_PRESETS.find(t => t.key === key);
  toast('已应用「' + (preset ? preset.name : key) + '」');
}

function shotOrder(a, b) {
  return (episodeRank(a) - episodeRank(b)) || (clipIndexOf(a) - clipIndexOf(b));
}

function groupedShots() {
  const map = new Map();
  state.nodes.filter(isVideoGen).forEach(n => {
    const ep = episodeRank(n);
    if (!map.has(ep)) map.set(ep, []);
    map.get(ep).push(n);
  });
  return [...map.entries()].sort((a, b) => a[0] - b[0]).map(([ep, list]) => [ep, list.sort(shotOrder)]);
}

const isEpisodeTitle = n => !!n && n.type === 'prompt'
  && /第\s*\d+\s*集/.test(String(n.name || '') + ' ' + String(n.text || ''));

function findEpisodeTitle(ep) {
  if (!(ep > 0) || ep === NO_EPISODE) return null;
  return state.nodes.find(n => isEpisodeTitle(n) && new RegExp('第\\s*' + ep + '\\s*集').test(String(n.name || '') + ' ' + String(n.text || ''))) || null;
}

/* 排版基准不能用「所有节点的最远边」：一个被拖到远空的游离节点就能把分镜网格
   挤到 38000px 之外（实测 64 个镜头的线长中位数因此从 4.2k 涨到 48.5k）。
   先用中位数 + 6×MAD 去掉离群边，再取剩余最大值。 */
function robustMax(values) {
  if (!values.length) return 0;
  const v = values.slice().sort((a, b) => a - b);
  const med = quantileOf(v, 0.5);
  const mad = quantileOf(v.map(x => Math.abs(x - med)), 0.5) || 1;
  const keep = v.filter(x => x <= med + 6 * mad);
  return keep.length ? keep[keep.length - 1] : v[v.length - 1];
}
function layoutContentBounds(exclude) {
  const xs = [], ys = [];
  state.nodes.forEach(n => {
    if (exclude && exclude(n)) return;
    const r = rectOf(n);
    xs.push(r.x + r.w);
    ys.push(r.y + r.h);
  });
  return { x1: robustMax(xs), y1: robustMax(ys) };
}

/* 一个分镜引用素材的横向重心（取中位数，避免单张远端素材带偏） */
function shotRefCenterX(n) {
  const xs = connTo(n.id).map(c => nodeById(c.from)).filter(Boolean).map(o => {
    const r = rectOf(o);
    return r.x + r.w / 2;
  });
  return xs.length ? quantileOf(xs, 0.5) : 0;
}

/* 分类总览：场景上 / 人物左 / 音频跟人物 / 道具右 / 分镜按集网格 */
function layoutCategory() {
  const G = 30;
  const IMG = { w: 332, h: 220 }, AUD = { w: 332, h: 168 };
  const assets = state.nodes.filter(n => !isVideoGen(n) && n.type !== 'prompt' && nodeImages(n).length);
  const prompts = state.nodes.filter(n => n.type === 'prompt');
  const kindOf = n => { const m = nodeImages(n)[0]; return m ? (m.kind || guessKind(m.url)) : 'image'; };
  const nameOf = n => String(n.name || (nodeImages(n)[0] || {}).name || '');

  const audio = assets.filter(n => kindOf(n) === 'audio');
  const imgs = assets.filter(n => kindOf(n) !== 'audio');
  // 显式分类优先，未标注的按文件名猜（兼容老画布）
  const autoName = n => /场景|环境|外景/.test(nameOf(n)) ? 'scene'
    : /四视图|人物|角色|主角/.test(nameOf(n)) ? 'character' : '';
  const catOf = n => n.category || autoName(n);
  const scenes = imgs.filter(n => catOf(n) === 'scene');
  const chars = imgs.filter(n => catOf(n) === 'character');
  const rest = imgs.filter(n => !scenes.includes(n) && !chars.includes(n));
  const hasRoles = scenes.length > 0 || chars.length > 0;
  const props = hasRoles ? rest.filter(n => catOf(n) !== 'other') : [];
  const loose = hasRoles ? rest.filter(n => catOf(n) === 'other') : rest;

  // 大资产库：每列最多 6 个，超出换列，避免拉成 7000px 长条
  const stack = (list, x0, y0, w, h, per) => {
    list.forEach((n, i) => {
      n.x = x0 + Math.floor(i / per) * (w + G);
      n.y = y0 + (i % per) * (h + G);
      n.w = w; n.h = h;
    });
    return list.length ? Math.ceil(list.length / per) * (w + G) - G : 0;
  };

  scenes.forEach((n, i) => { n.x = i * (IMG.w + G); n.y = 0; n.w = IMG.w; n.h = IMG.h; });
  const sceneW = scenes.length ? scenes.length * (IMG.w + G) - G : 0;
  const leftY = scenes.length ? IMG.h + 80 : 0;

  const charsW = stack(chars, 0, leftY, IMG.w, IMG.h, 6);
  const looseW = stack(loose, chars.length ? charsW + G : 0, leftY, IMG.w, IMG.h, 6);
  const audioX = (chars.length ? charsW + G : 0) + (loose.length ? looseW + G : 0);
  const audioW = stack(audio, audioX, leftY, AUD.w, AUD.h, 8);

  const propX = Math.max(sceneW ? sceneW + 200 : 0, audioX + (audio.length ? audioW + 120 : 0), IMG.w + 400);
  const propsW = stack(props, propX, 0, IMG.w, IMG.h, 6);

  const shotX = Math.max(sceneW, audioX + audioW, propX + propsW, IMG.w) + 80;
  const usedTitles = new Set();
  let cursorY = scenes.length ? IMG.h + 20 : 0;

  groupedShots().forEach(([ep, list]) => {
    const title = findEpisodeTitle(ep);
    if (title) {
      title.x = shotX; title.y = cursorY; title.w = 300; title.h = 110;
      usedTitles.add(title.id);
      cursorY += 110 + 24;
    }
    list.forEach((n, i) => {
      n.x = shotX + (i % 5) * 460;
      n.y = cursorY + Math.floor(i / 5) * 280;
      n.w = 430; n.h = 266;
    });
    cursorY += Math.ceil(list.length / 5) * 280 + 100;
  });

  let px = 0;
  prompts.filter(n => !usedTitles.has(n.id)).forEach(n => {
    n.x = px; n.y = cursorY; n.w = 300; n.h = 110;
    px += 330;
  });
}

/* 只排分镜：素材原位不动，分镜按集 5 列网格。
   分集块不再固定从 x=0 起往下堆，而是按「引用素材的横向重心」从左到右排成一排，
   排满一行再换下一行——镜头落在自己素材的下方，连线不再横穿整张画布。 */
function layoutShotGrid() {
  if (!state.nodes.some(isVideoGen)) return;
  const b = layoutContentBounds(n => isVideoGen(n) || isEpisodeTitle(n));
  const COLS = 5, COL = 460, ROW = 280, GAP_TITLE = 134, GAP_BLOCK = 60, GAP_ROW = 40;
  const blocks = groupedShots().map(([ep, list]) => {
    const title = findEpisodeTitle(ep);
    return {
      list, title,
      w: Math.min(list.length, COLS) * COL - (COL - 430),
      h: (title ? GAP_TITLE : 0) + Math.ceil(list.length / COLS) * ROW,
      cx: quantileOf(list.map(shotRefCenterX), 0.5)
    };
  }).sort((a, c) => (a.cx - c.cx));
  const limit = Math.max(b.x1, COLS * COL);
  let sx = 0, sy = b.y1 + 140, sh = 0;
  blocks.forEach(blk => {
    const want = clamp(blk.cx - blk.w / 2, 0, Math.max(0, limit - blk.w));
    let x = Math.max(sx, want);
    if (x + blk.w > limit && sx > 0) {
      sy += sh + GAP_ROW;
      sx = 0; sh = 0; x = 0;
    }
    if (blk.title) {
      blk.title.x = x; blk.title.y = sy; blk.title.w = 300; blk.title.h = 110;
    }
    const top = sy + (blk.title ? GAP_TITLE : 0);
    blk.list.forEach((n, i) => {
      n.x = x + (i % COLS) * COL;
      n.y = top + Math.floor(i / COLS) * ROW;
      n.w = 430; n.h = 266;
    });
    sx = x + blk.w + GAP_BLOCK;
    sh = Math.max(sh, blk.h);
  });
}

/* 只排分镜：素材右侧一列，逐镜一行；分集标题跟着一起排，逐镜检查时知道在第几集 */
function layoutShotReview() {
  const shots = state.nodes.filter(isVideoGen).sort(shotOrder);
  if (!shots.length) return;
  const b = layoutContentBounds(n => isVideoGen(n) || isEpisodeTitle(n));
  const x = b.x1 ? b.x1 + 120 : 0;
  let y = 0, lastEp = null;
  shots.forEach(n => {
    const ep = Number(n.episode || 0);
    if (ep !== lastEp) {
      const title = findEpisodeTitle(ep);
      if (title) { title.x = x; title.y = y; title.w = 300; title.h = 110; y += 134; }
      lastEp = ep;
    }
    n.x = x; n.y = y; n.w = 430; n.h = 266;
    y += 292;
  });
}

/* -------------------------------- 交互 ----------------------------------- */
let drag = null;
let dragWire = null;
let cardResize = null;      // 右下角缩放柄的拖拽状态

/* 交互更新合并到帧末，避免一帧内多次 layout / SVG 重建 */
let frameQueued = false;
let pendView = false, pendWires = false, pendPanel = false;
function scheduleFrame(o) {
  if (!o) o = {};
  if (o.view) pendView = true;
  if (o.wires) pendWires = true;
  if (o.panel) pendPanel = true;
  if (frameQueued) return;
  frameQueued = true;
  requestAnimationFrame(() => {
    frameQueued = false;
    if (pendView) applyView();
    if (pendWires) renderWires();
    if (pendPanel) placePanel();
    pendView = pendWires = pendPanel = false;
  });
}

function bindBoard() {
  const board = $('#board');

  /* 手势收尾只认 window 的 mouseup —— 但 mouseup 会丢：Alt+Tab / 点开别的窗口 /
     系统弹窗（选文件、确认框）/ 拖到窗口外松手。丢一次之后 drag 永远非空，
     接下来鼠标**不按键**也照样平移画布、拖节点，用户看到的就是「画布卡死/自己乱飘」，
     怎么点都不对（2026-11-29 用户：「画布经常卡死」；实测 blur 后 view 被一路拖走，
     #board 的 .panning 也一直挂着）。
     三个来源都要收：窗口失焦、页面切到后台、以及「mousemove 报 buttons=0 却还挂着拖拽」。 */
  function releaseGestures() {
    const wasMoved = !!(drag && drag.moved);
    if (dragWire) {
      dragWire = null;
      document.querySelectorAll('.h3-node.h3-drop-target').forEach(el => el.classList.remove('h3-drop-target'));
      renderWires();
    }
    cardResize = null;
    drag = null;
    board.classList.remove('panning');
    if (wasMoved) scheduleSave();    // 已经拖到新位置了，别让它留在内存里
  }
  window.addEventListener('blur', releaseGestures);
  document.addEventListener('visibilitychange', () => { if (document.hidden) releaseGestures(); });

  board.addEventListener('mousedown', e => {
    if (e.button !== 0) return;
    const nodeEl = e.target.closest('.h3-node');
    const port = e.target.closest('.h3-port');
    const wireHit = e.target.closest('[data-wire]');

    if (wireHit) {
      state.wireSel = state.wireSel === wireHit.dataset.wire ? '' : wireHit.dataset.wire;
      renderWires();
      return;
    }
    if (port && nodeEl) {
      e.preventDefault();
      const n = nodeById(nodeEl.dataset.id);
      if (!n) return;
      dragWire = { from: n.id, reverse: port.dataset.port === 'in', d: '' };
      return;
    }
    if (e.target.closest('[data-resize]') && nodeEl) {
      e.preventDefault();
      const n = nodeById(nodeEl.dataset.id);
      if (!n) return;
      const size = cardSize(n);
      cardResize = { id: n.id, sx: e.clientX, sy: e.clientY, w: size.w, h: size.h, moved: false };
      return;
    }
    if (nodeEl) {
      const n = nodeById(nodeEl.dataset.id);
      if (!n) return;
      const p0 = screenToWorld(e.clientX, e.clientY);
      drag = { id: n.id, dx: p0.x - n.x, dy: p0.y - n.y, moved: false, isBtn: !!e.target.closest('button') };
      return;
    }
    if (e.target.closest('.h3-fab') || e.target.closest('.h3-empty-in')) return;
    state.wireSel = '';
    drag = { pan: true, sx: e.clientX, sy: e.clientY, ox: state.view.x, oy: state.view.y, moved: false };
    board.classList.add('panning');
  });

  window.addEventListener('mousemove', e => {
    /* 没有按键却还挂着拖拽 = 收尾那次 mouseup 丢了（见 releaseGestures 的注释）。
       真拖拽时 buttons 一定非 0，所以这里不会误伤正常拖动。 */
    if ((drag || dragWire || cardResize) && e.buttons === 0) releaseGestures();
    lastWorld = screenToWorld(e.clientX, e.clientY);
    if (dragWire) {
      const n = nodeById(dragWire.from);
      if (!n) { dragWire = null; return; }
      const anchor = portPoint(n, dragWire.reverse ? 'in' : 'out');
      const w = lastWorld;
      dragWire.d = dragWire.reverse ? wirePathD(w, anchor) : wirePathD(anchor, w);
      const hoverEl = e.target.closest('.h3-node');
      const hoverId = hoverEl && hoverEl.dataset.id !== dragWire.from ? hoverEl.dataset.id : '';
      if (hoverId !== (dragWire.hover || '')) {
        document.querySelectorAll('.h3-node.h3-drop-target').forEach(el => el.classList.remove('h3-drop-target'));
        if (hoverId) { const el = document.getElementById('n_' + hoverId); if (el) el.classList.add('h3-drop-target'); }
        dragWire.hover = hoverId;
      }
      scheduleFrame({ wires: true });
      return;
    }
    if (cardResize) {
      const n = nodeById(cardResize.id);
      if (!n) { cardResize = null; return; }
      const s = state.view.s || 1;
      const w = clamp(cardResize.w + (e.clientX - cardResize.sx) / s, 160, 1600);
      const h = clamp(cardResize.h + (e.clientY - cardResize.sy) / s, 100, 1600);
      n.cardW = Math.round(w);
      n.cardH = Math.round(h);
      cardResize.moved = true;
      // 只改当前卡片的内联尺寸，够跟手；松手再整卡重绘（角标/播放条要重新定位）
      const el = document.getElementById('n_' + n.id);
      const media = el && el.querySelector('.h3-media');
      if (media) { media.style.width = n.cardW + 'px'; media.style.height = n.cardH + 'px'; }
      scheduleFrame({ wires: true, panel: true });
      return;
    }
    if (!drag) return;
    if (drag.pan) {
      drag.moved = drag.moved || Math.abs(e.clientX - drag.sx) + Math.abs(e.clientY - drag.sy) > 3;
      state.view.x = drag.ox + (e.clientX - drag.sx);
      state.view.y = drag.oy + (e.clientY - drag.sy);
      scheduleFrame({ view: true, panel: true });
      return;
    }
    const n = nodeById(drag.id);
    if (!n) return;
    const p = screenToWorld(e.clientX, e.clientY);
    n.x = Math.round(p.x - drag.dx);
    n.y = Math.round(p.y - drag.dy);
    drag.moved = true;
    const el = document.getElementById('n_' + n.id);
    if (el) el.style.transform = `translate3d(${n.x}px,${n.y}px,0)`;
    scheduleFrame({ wires: true, panel: true });
  });

  window.addEventListener('mouseup', e => {
    if (cardResize) {
      const moved = cardResize.moved;
      const n = nodeById(cardResize.id);
      cardResize = null;
      if (moved && n) {
        // n.w/n.h 是含标题栏的整框尺寸，排版器按它占位；同步一份避免再排版时错位
        n.w = n.cardW;
        n.h = n.cardH + 24;
        renderNodes();
        scheduleSave();
      }
      return;
    }
    if (dragWire) {
      const wire = dragWire;
      dragWire = null;
      document.querySelectorAll('.h3-node.h3-drop-target').forEach(el => el.classList.remove('h3-drop-target'));
      renderWires();
      const tgt = e.target.closest('.h3-node');
      if (tgt) {
        if (tgt.dataset.id !== wire.from) {
          if (wire.reverse) connect(tgt.dataset.id, wire.from);
          else connect(wire.from, tgt.dataset.id);
        }
        return;
      }
      // 松手在空白：就地新建并自动连上
      if (e.target.closest('.h3-panel, .h3-pop, .h3-ctx, .h3-createmenu, .h3-fab, .h3-top, .h3-side')) return;
      openWireDropMenu(e.clientX, e.clientY, wire);
      return;
    }
    if (!drag) return;
    const wasPan = drag.pan;
    const moved = drag.moved;
    const isBtn = !!drag.isBtn;
    const id = drag.id;
    drag = null;
    $('#board').classList.remove('panning');
    if (wasPan) {
      if (!moved) { closePanel(); state.selId = ''; paintSelection(); }
      return;
    }
    if (!moved && id && !isBtn) { openPanel(id); }
    else if (moved) scheduleSave();
  });

  board.addEventListener('wheel', e => {
    if (e.target.closest('.h3-panel') || e.target.closest('.h3-pop')) return;
    e.preventDefault();
    // 连续缩放（对数步长），比固定 1.1/0.9 更跟手
    const dy = e.ctrlKey ? e.deltaY * 3 : e.deltaY;
    const k = clamp(Math.exp(-dy * 0.0012), 0.82, 1.22);
    zoomAt(e.clientX, e.clientY, k);
  }, { passive: false });

  board.addEventListener('dblclick', e => {
    const wireHit = e.target.closest('[data-wire]');
    if (wireHit) { removeConnection(wireHit.dataset.wire); return; }
    if (e.target.closest('.h3-node') || e.target.closest('.h3-panel')) return;
    if (e.target.closest('.h3-fab') || e.target.closest('.h3-empty-in')) return;
    openCreateMenu(e.clientX, e.clientY);
  });

  board.addEventListener('contextmenu', e => {
    if (e.target.closest('input, textarea, .h3-panel, .h3-pop')) return;
    e.preventDefault();
    closeCreateMenu();
    const wireHit = e.target.closest('[data-wire]');
    if (wireHit) { wireContextMenu(wireHit.dataset.wire, e.clientX, e.clientY); return; }
    const nodeEl = e.target.closest('.h3-node');
    if (nodeEl) { nodeContextMenu(nodeEl.dataset.id, e.clientX, e.clientY); return; }
    boardContextMenu(e.clientX, e.clientY);
  });

  // 节点内交互
  nodeLayer.addEventListener('click', e => {
    const el = e.target.closest('.h3-node'); if (!el) return;
    const n = nodeById(el.dataset.id); if (!n) return;
    e.stopPropagation();
    if (e.target.closest('[data-resize]')) return;
    if (e.target.closest('[data-del]')) { deleteNode(n.id); return; }
    if (e.target.closest('[data-fit]')) { state.selId = n.id; renderNodes(); fitTo(n); return; }
    if (e.target.closest('[data-expand]')) { const m = videoResultOf(n); if (m) openLightbox(m.url, 'video'); return; }
    if (e.target.closest('[data-hist]')) {
      // 图片节点：直接开面板的「生成历史」，在一排缩略图里换最终版
      if (cardKind(n) === 'image') {
        openPanel(n.id);
        setTimeout(() => {
          const box = $('#panelHistory');
          if (box && !box.hidden) box.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        }, 80);
        return;
      }
      // 只有 1 个版本时没有可比对的，直接打开面板看生成历史
      if (segVersions(n).length > 1) openCompare(n, []);
      else { openPanel(n.id); toast('当前只有 1 个版本，再出片会保留成新版本'); }
      return;
    }
    if (e.target.closest('[data-save-node]')) { saveVideoNode(n); return; }
    if (e.target.closest('[data-play]')) { playInline(el, n); return; }
    if (e.target.closest('[data-port]')) return;
    openPanel(n.id);
  });

  nodeLayer.addEventListener('dblclick', e => {
    if (e.target.closest('[data-resize]')) return;
    const el = e.target.closest('.h3-node'); if (!el) return;
    const n = nodeById(el.dataset.id); if (!n) return;
    const m = cardKind(n) === 'video' ? videoResultOf(n) : primaryMedia(n);
    if (m) openLightbox(m.url, cardKind(n) === 'video' ? 'video' : 'image');
  });
}

function playInline(el, n) {
  const v = el.querySelector('video');
  if (!v) return;
  if (v.paused) { v.play(); } else { v.pause(); }
  v.onpause = () => { };
  v.ontimeupdate = () => {
    const bar = el.querySelector('.h3-scrub i'); const dot = el.querySelector('.h3-scrub b');
    const t = el.querySelector('[data-time]');
    const pct = (v.currentTime / (v.duration || 1)) * 100;
    if (bar) bar.style.width = pct + '%';
    if (dot) dot.style.left = pct + '%';
    if (t) t.textContent = v.currentTime.toFixed(1) + 's';
  };
}

function fitTo(n) {
  const b = boardRect();
  const r = rectOf(n);
  const s = clamp(Math.min((b.width - 160) / r.w, (b.height - 200) / r.h), 0.3, 1.6);
  state.view.s = s;
  state.view.x = b.width / 2 - (r.x + r.w / 2) * s;
  state.view.y = b.height / 2 - (r.y + r.h / 2) * s;
  applyView(); placePanel();
}

function connect(from, to) {
  if (!from || !to || from === to) return;
  if (state.connections.some(c => c.from === from && c.to === to)) { toast('这条连线已存在'); return; }
  state.connections.push({ id: uid('conn'), from, to });
  render(); scheduleSave();
  toast('已连接');
}
function removeConnection(id) {
  state.connections = state.connections.filter(c => c.id !== id);
  state.wireSel = '';
  render(); scheduleSave();
}
function deleteNode(id) {
  const n = nodeById(id);
  if (!n) return;
  const title = nodeTitle(n);
  /* 站内确认框（补丁层 canvas-dialog.js 提供 siteConfirm）。原生 confirm 是浅色
     系统框，压在深色画布上很割裂；补丁层没加载时仍退回 confirm，不会点了没反应。 */
  const ask = window.siteConfirm
    ? window.siteConfirm({
      title: '删除节点',
      message: `删除节点「${title}」？相关连线会一起移除。`,
      note: '删除后可用 Ctrl+Z 撤销。',
      okText: '确定删除', danger: true
    })
    : Promise.resolve(confirm(`删除节点「${title}」？相关连线会一起移除。`));
  ask.then(ok => { if (ok) removeNodeAt(id); });
}
function removeNodeAt(id) {
  state.nodes = state.nodes.filter(x => x.id !== id);
  state.connections = state.connections.filter(c => c.from !== id && c.to !== id);
  if (state.panelId === id) closePanel();
  if (state.selId === id) state.selId = '';
  render(); scheduleSave();
}

/* ------------------------------- 右键菜单 -------------------------------- */
let ctxEl = null;
let nodeClipboard = null;
let lastWorld = null;   // 鼠标最后一次的世界坐标；没动过鼠标时粘贴落到画布中心
let pendingConnectFrom = '';

function closeContextMenu() { if (ctxEl) ctxEl.hidden = true; }

function openContextMenu(cx, cy, items) {
  if (!items || !items.length) return;
  if (!ctxEl) {
    ctxEl = document.createElement('div');
    ctxEl.className = 'h3-ctx';
    ctxEl.hidden = true;
    document.body.appendChild(ctxEl);
    ctxEl.addEventListener('mousedown', e => e.stopPropagation());
    ctxEl.addEventListener('click', e => {
      const b = e.target.closest('[data-ctx-i]');
      if (!b) return;
      const item = (ctxEl._items || [])[Number(b.dataset.ctxI)];
      closeContextMenu();
      if (item && item.onClick) item.onClick();
    });
  }
  ctxEl._items = items;
  ctxEl.innerHTML = items.map((it, i) => it.sep
    ? '<div class="h3-ctx-sep"></div>'
    : `<button class="h3-ctx-item${it.danger ? ' danger' : ''}" data-ctx-i="${i}" title="${esc(it.title || it.label)}" ${it.disabled ? 'disabled' : ''}><span>${esc(it.label)}</span>${it.kbd ? `<em>${esc(it.kbd)}</em>` : ''}</button>`
  ).join('');
  ctxEl.hidden = false;
  ctxEl._openedAt = Date.now();
  const w = ctxEl.offsetWidth, h = ctxEl.offsetHeight;
  ctxEl.style.left = clamp(cx, 8, innerWidth - w - 8) + 'px';
  ctxEl.style.top = clamp(cy, 8, innerHeight - h - 8) + 'px';
}

function boardContextMenu(cx, cy) {
  const p = screenToWorld(cx, cy);
  /* 顶部工具条：上传 / 保存到我的资产 / 添加节点 /
     撤销 Ctrl+Z / 重做 Shift+Ctrl+Z / 粘贴 Ctrl+V。画布特有项收进「添加节点」分组。 */
  openContextMenu(cx, cy, [
    { label: '上传', title: '上传图片/音频/视频素材（走文件选择器，按类型落素材卡）', onClick: () => { pendingUploadPos = p; addImageNode(); } },
    { label: '保存到我的资产', title: '把选中节点的最终媒体入资产库（按内容去重）', onClick: () => saveNodeToAssets() },
    { sep: true },
    { label: '添加节点', title: '新建各类节点', onClick: () => openCreateMenu(cx, cy) },
    { sep: true },
    { label: '撤销', kbd: 'Ctrl Z', disabled: undoStack.length < 2, onClick: () => canvasUndo() },
    { label: '重做', kbd: 'Shift+Ctrl Z', disabled: !redoStack.length, onClick: () => canvasRedo() },
    { label: '粘贴', kbd: 'Ctrl V', disabled: !hasClipNode(), onClick: () => pasteNodeAt(p) },
    { sep: true },
    { label: '整理布局', onClick: () => tidyLayout() },
    { label: '适配视图', kbd: '0', onClick: () => fitView() },
    { label: '保存', kbd: 'Ctrl S', onClick: () => saveNow() }
  ]);
}

function openNodeMetaDialog(nodeId) {
  const n = nodeById(nodeId);
  if (!n) return;
  const prev = document.getElementById('h3MetaDlg');
  if (prev) prev.remove();

  const btnCss = 'padding:6px 12px;border-radius:9px;border:1px solid #2a2f37;background:#0f1216;color:#c9ced6;cursor:pointer;font:12px system-ui';
  const dlg = document.createElement('div');
  dlg.id = 'h3MetaDlg';
  dlg.style.cssText = 'position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,.45);display:grid;place-items:center';
  dlg.innerHTML = `<div style="width:380px;background:#15181d;border:1px solid #2a2f37;border-radius:14px;padding:18px;color:#e8eaed;font:13px/1.6 system-ui">
    <div style="font-weight:600;margin-bottom:12px">重命名 / 分类</div>
    <input id="h3MetaName" maxlength="24" value="${esc(String(n.title || ''))}" placeholder="节点名称（留空用默认名）"
      style="width:100%;box-sizing:border-box;background:#0f1216;border:1px solid #2a2f37;border-radius:9px;color:#e8eaed;padding:9px 11px;outline:none">
    <div style="margin:14px 0 8px;opacity:.65">分类（用于「分类总览」排版）</div>
    <div id="h3MetaCats" style="display:flex;gap:8px;flex-wrap:wrap">
      <button data-cat="" style="${btnCss}">无</button>
      ${NODE_CATEGORIES.map(c => `<button data-cat="${c.key}" style="${btnCss}">${c.label}</button>`).join('')}
    </div>
    <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:18px">
      <button id="h3MetaCancel" style="${btnCss}">取消</button>
      <button id="h3MetaOk" style="${btnCss};border-color:#4a7dff;background:#24406e;color:#dce6ff">保存</button>
    </div>
  </div>`;

  const paint = () => {
    dlg.querySelectorAll('[data-cat]').forEach(b => {
      const on = (b.dataset.cat || '') === (n._metaCat || '');
      b.style.borderColor = on ? '#4a7dff' : '#2a2f37';
      b.style.background = on ? '#24406e' : '#0f1216';
      b.style.color = on ? '#dce6ff' : '#c9ced6';
    });
  };
  n._metaCat = n.category || '';
  paint();

  dlg.querySelectorAll('[data-cat]').forEach(b => {
    b.onclick = () => { n._metaCat = b.dataset.cat || ''; paint(); };
  });
  dlg.querySelector('#h3MetaCancel').onclick = () => { delete n._metaCat; dlg.remove(); };
  dlg.querySelector('#h3MetaOk').onclick = () => {
    const name = dlg.querySelector('#h3MetaName').value.trim();
    if (name) n.title = name.slice(0, 24); else delete n.title;
    if (n._metaCat) n.category = n._metaCat; else delete n.category;
    delete n._metaCat;
    dlg.remove();
    render();
    scheduleSave();
    toast('已更新节点信息');
  };
  dlg.addEventListener('mousedown', e => { if (e.target === dlg) { delete n._metaCat; dlg.remove(); } });
  document.body.appendChild(dlg);
  const input = dlg.querySelector('#h3MetaName');
  input.focus();
  input.select();
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter') dlg.querySelector('#h3MetaOk').click();
    if (e.key === 'Escape') dlg.querySelector('#h3MetaCancel').click();
  });
}

/* VOSR2 放大拆成「提交」与「收尾」两段：
   - runVosr2：菜单入口，两段连跑，行为与以前完全一致；
   - submitVosr2：上传 → compose 组装 → 提交任务 → 记 pending，返回 {taskId,...}；
   - finishVosr2：等任务 → 落新节点 → 清 pending → 重绘存盘。
   agent 通道（canvas-agent.js 的 media.upscale）用后两个：提交立刻回 task_id，
   收尾放页面后台跑（localStorage pending 兜底，刷新也能接回）。

   2026-11-25 目录重整：旧工具 id（up/ 前缀那三个，随 608d9ab 模板占位化删除）
   已全部失效，现行目录唯一的放大条目是
   builtin/upscale-vosr2-seedvr2 —— 只吃图片，唯一的旋钮是输出长边 c_long_side
   （1024–8192，step 64），放大倍数由模板里的数学节点按「长边 ÷ 原图长边」现算。
   所以提交前先量原图，把 scale 换算成目标长边；视频没有放大条目，如实报错。 */

/* scale → 目标长边：原图长边 × 倍数，按 64 步长取整后夹进目录允许的区间 */
function upscaleLongSide(w, h, scale) {
  const base = Math.max(Number(w) || 0, Number(h) || 0);
  if (!base) return 4096;                       // 量不到尺寸吃模板默认（4K）
  const step = 64;
  const target = Math.round(base * Number(scale) / step) * step;
  return Math.min(8192, Math.max(1024, target));
}

/* 量原图 → 组装放大请求体（右键「放大图片…」与画布工具 media.upscale 共用一份） */
/* 量原图 → 组装放大请求体（右键「放大图片…」与画布工具 media.upscale 共用一份）
   `n` 只是用来取节点上选的渠道：放大是新任务，得跟原节点打同一台机器。 */
async function composeUpscaleBody(url, scale, n) {
  const comfyName = await uploadToComfy(url, n);
  let size = null;
  try { size = await fetchImageSize(url); } catch (e) { /* 量不到吃默认长边 */ }
  const longSide = upscaleLongSide(size && size.w, size && size.h, scale);
  const plan = await jsonFetch('/api/canvas/resources/compose', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      class: 'image', tool: 'builtin/upscale-vosr2-seedvr2',
      values: { source: comfyName, c_long_side: longSide }
    })
  });
  if (!plan || !plan.body) throw new Error('放大工具没有组装出请求');
  if (plan.body) plan.body.channel_id = channelOf(n);
  return plan;
}

async function submitVosr2(nodeId, scale, url) {
  const n = nodeById(nodeId);
  if (!n || !url) throw new Error('这个节点还没有可放大的素材');
  const kind = guessKind(url);
  if (kind === 'video') throw new Error('视频放大暂无工具（目录里的放大模板只支持图片）');
  if (kind === 'audio') throw new Error('音频不支持分辨率放大');
  // 放大只认 ×2 / ×3：菜单与 agent 同口径，越界落 2
  const factor = Number(scale) === 3 ? 3 : 2;
  const plan = await composeUpscaleBody(url, factor, n);
  plan.body.client_id = CLIENT_ID;
  const task = await jsonFetch('/api/canvas-comfy-tasks', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(plan.body)
  });
  addVosr2Pending({
    taskId: task.task_id, nodeId: n.id, scale: factor,
    kind: 'image', startedAt: Date.now()
  });
  return { taskId: task.task_id, nodeId: n.id, scale: factor,
           kind: 'image', done: !!task.done };
}

async function finishVosr2(taskId, onDone) {
  const list = loadVosr2Pending();
  const info = list.find(x => x.taskId === taskId);
  const nodeId = info ? info.nodeId : '';
  const factor = info ? info.scale : 2;
  const isVideo = info ? (info.kind === 'video') : false;
  const n = info ? nodeById(info.nodeId) : null;
  const showRun = n && isVideoGen(n);
  if (showRun) setRunning(n.id, true);
  try {
    const st = await jsonFetch('/api/canvas-comfy-tasks/' + encodeURIComponent(taskId));
    if (st.status === 'failed') throw new Error(st.error || '放大失败');
    const result = st.status === 'succeeded' ? (st.result || {}) : await waitTask(taskId);
    if (!n) throw new Error('放大任务的原节点已经不在画布上');
    placeVosr2Result(n, result, factor, isVideo);
    if (typeof onDone === 'function') { try { onDone(n.id); } catch (e) { } }
    toast(`放大完成（×${factor}）`);
  } finally {
    clearVosr2Pending(taskId);
    if (showRun) setRunning(n.id, false);
    render();
    scheduleSave();
  }
}

async function runVosr2(nodeId, scale, url) {
  const n = nodeById(nodeId);
  if (!n || !url) return toast('这个节点还没有可放大的素材', true);
  const kind = guessKind(url);
  if (kind === 'video') return toast('视频放大暂无工具（目录里的放大模板只支持图片）', true);
  if (kind === 'audio') return toast('音频不支持分辨率放大', true);
  const factor = Number(scale) === 3 ? 3 : 2;
  toast(`VOSR2 图片放大 ×${factor}（目标长边按原图现算）…`);
  const showRun = isVideoGen(n);
  let taskId = '';
  if (showRun) setRunning(n.id, true);
  try {
    const submitted = await submitVosr2(nodeId, scale, url);
    taskId = submitted.taskId;
    const result = await waitTask(taskId);
    placeVosr2Result(n, result, factor, false);
    clearVosr2Pending(taskId);
    render();
    scheduleSave();
    toast(`放大完成（×${factor}）`);
  } catch (err) {
    if (taskId) clearVosr2Pending(taskId);
    toast('放大失败：' + err.message, true);
  } finally {
    if (showRun) setRunning(n.id, false);
  }
}

function nodeContextMenu(id, cx, cy) {
  const n = nodeById(id);
  if (!n) return;
  const items = [];
  const kind = cardKind(n);
  const media = nodeImages(n)[0];
  if (kind === 'video' || n.type === 'prompt') {
    items.push({ label: '打开编辑', onClick: () => openPanel(id) });
  } else if (media) {
    items.push({ label: '预览素材', onClick: () => openLightbox(media.url, media.kind || guessKind(media.url)) });
  }
  if (isVideoGen(n)) {
    items.push({
      label: '复制提示词',
      onClick: () => {
        const text = promptOf(n) || '';
        if (navigator.clipboard?.writeText) navigator.clipboard.writeText(text).then(() => toast('提示词已复制'), () => toast('复制失败', true));
        else toast('浏览器不允许写剪贴板', true);
      }
    });
  }
  if (media && !isVideoGen(n)) {
    items.push({
      label: '复制素材链接',
      onClick: () => {
        const url = location.origin + media.url;
        if (navigator.clipboard?.writeText) navigator.clipboard.writeText(url).then(() => toast('素材链接已复制'), () => toast('复制失败', true));
      }
    });
  }
  /* 2026-11-29 用户「生成节点以及素材增加下载或打开文件夹，方便快速找到资源」。
     生成节点的成片在 videoResultOf（视频）/ primaryMedia（图片），不在 nodeImages[0]；
     统一取一次，两处入口共用。下载走 TingyinSave（系统另存为），定位走 /api/reveal。 */
  const resultMedia = (kind === 'video' && isVideoGen(n)) ? videoResultOf(n) : (media || primaryMedia(n));
  if (resultMedia && resultMedia.url) {
    items.push({ sep: true });
    items.push({
      label: '下载素材',
      title: '把这条节点的结果存到本地（弹系统另存为）',
      onClick: () => {
        const ext = (resultMedia.kind || guessKind(resultMedia.url)) === 'video' ? '.mp4'
          : (resultMedia.kind || guessKind(resultMedia.url)) === 'audio' ? '.mp3' : '.png';
        const name = (nodeTitle(n) || 'media').replace(/[\\/:*?"<>|]/g, '_') + ext;
        if (window.TingyinSave) window.TingyinSave.url(resultMedia.url, name);
        else toast('下载能力未加载，请刷新页面', true);
      }
    });
    items.push({
      label: '打开文件夹',
      title: '在本机文件管理器里定位这个素材文件',
      onClick: () => {
        if (window.TingyinSave && window.TingyinSave.reveal) window.TingyinSave.reveal(resultMedia.url);
        else toast('打开文件夹能力未加载，请刷新页面', true);
      }
    });
  }
  /* 放大入口只挂图片：目录里的放大模板（builtin/upscale-vosr2-seedvr2 /
     builtin/upscale-esrgan）都只吃图片，视频没有放大工具，菜单不给假入口。 */
  const upMedia = (kind === 'video' && isVideoGen(n)) ? videoResultOf(n) : (media || null);
  if (upMedia && (upMedia.kind || guessKind(upMedia.url)) === 'image') {
    items.push({ sep: true });
    items.push({
      label: '图片放大 ×2（VOSR2）',
      onClick: () => runVosr2(id, 2, upMedia.url)
    });
    items.push({ label: '图片放大 ×3（VOSR2）', onClick: () => runVosr2(id, 3, upMedia.url) });
  }
  items.push({ label: '重命名 / 分类…', onClick: () => openNodeMetaDialog(id) });
  items.push({ label: '复制节点', kbd: 'Ctrl C', onClick: () => copyNode(id) });
  items.push({ label: '粘贴到此处', kbd: 'Ctrl V', disabled: !hasClipNode(), onClick: () => pasteNodeAt(screenToWorld(cx, cy)) });
  items.push({ label: '保存到我的资产', title: '把这条节点的最终媒体入资产库（按内容去重）', disabled: !((cardKind(n) === 'video' ? videoResultOf(n) : primaryMedia(n))?.url), onClick: () => saveNodeToAssets(id) });
  items.push({ label: '单独适配', onClick: () => fitTo(n) });
  items.push({ sep: true });
  items.push({ label: '删除节点', danger: true, onClick: () => deleteNode(id) });
  openContextMenu(cx, cy, items);
}

function wireContextMenu(id, cx, cy) {
  const conn = state.connections.find(c => c.id === id);
  if (!conn) return;
  const a = nodeById(conn.from), b = nodeById(conn.to);
  openContextMenu(cx, cy, [
    { label: '选中这条连线', onClick: () => { state.wireSel = id; renderWires(); } },
    { label: '删除连线', danger: true, kbd: 'Del', onClick: () => removeConnection(id) },
    { sep: true },
    { label: a && b ? `${nodeTitle(a)} → ${nodeTitle(b)}` : '这条连线', disabled: true }
  ]);
}

function openWireDropMenu(cx, cy, wire) {
  const p = screenToWorld(cx, cy);
  openContextMenu(cx, cy, wire.reverse
    ? [
      {
        label: '上传参考图并连接', onClick: () => {
          pendingConnectFrom = wire.from;
          pendingUploadPos = p;
          $('#fileImage').click();
        }
      },
      { label: '新建视频片段', onClick: () => addVideoNodeAt(p.x, p.y) }
    ]
    : [
      {
        label: '新建视频片段并连接', onClick: () => {
          const n = addVideoNodeAt(p.x, p.y);
          if (n) connect(wire.from, n.id);
        }
      },
      { label: '新建提示词节点', onClick: () => addPromptNodeAt(p.x, p.y) }
    ]);
}

const NODE_CLIP_KEY = 'h3.nodeClipboard';
const NODE_CLIP_API = '/api/clipboard';
let nodeClipAt = 0;       // 内存副本的时间戳，用来和 localStorage / 服务端比新旧
let serverClip = null;    // 最近一次从服务端读到的剪贴板（右键菜单可用性用）

/* ------------------------------ 撤销 / 重做 ------------------------------ */
/* 内存快照版：节点 + 连线的深拷贝，右键菜单 / Ctrl+Z / Shift+Ctrl+Z 触发。
   覆盖建删节点、连线、拖动、改提示词等一切 state 变化；不入 _versions（那是
   手动永久留档），也不依赖 _backups（那是保存前自动留的服务端备份）。
   上限 40 步，够覆盖一次排版/整理的全部中间态。 */
const undoStack = [];
const redoStack = [];
const UNDO_LIMIT = 40;

function snapState() {
  return JSON.stringify({ nodes: state.nodes, connections: state.connections });
}
function undoPush() {
  const snap = snapState();
  if (undoStack[undoStack.length - 1] === snap) return;
  undoStack.push(snap);
  if (undoStack.length > UNDO_LIMIT) undoStack.shift();
  redoStack.length = 0;
}
function undoApply(snap) {
  const data = JSON.parse(snap);
  state.nodes = data.nodes;
  state.connections = data.connections;
  if (state.panelId && !nodeById(state.panelId)) { state.panelId = ''; $('#panel').hidden = true; }
  if (state.selId && !nodeById(state.selId)) state.selId = '';
  render(); scheduleSave();
}
function canvasUndo() {
  if (undoStack.length < 2) return toast(undoStack.length ? '已经退到最早一步' : '没有可撤销的操作', true);
  redoStack.push(undoStack.pop());              // 当前态进重做栈
  undoApply(undoStack[undoStack.length - 1]);   // 回到上一步
  toast('已撤销（Ctrl+Z 继续 / Shift+Ctrl+Z 重做）');
}
function canvasRedo() {
  if (!redoStack.length) return toast('没有可重做的操作', true);
  const snap = redoStack.pop();
  undoStack.push(snap);
  undoApply(snap);
  toast('已重做');
}

/* --------------------------- 保存到我的资产 ------------------------------ */
/* 生成参数快照：入库时随提示词一起带走，资产页能按模型/尺寸/种子回看这一版。
   只收标量（模型 / 尺寸 / 步数 / 种子 / 时长 / 工作流名）；整份 workflow JSON
   留在画布与跑片快照里，不往资产库塞。 */
function genParamsOf(n, media) {
  const gen = { kind: cardKind(n) };
  const seed = media && media.seed != null ? media.seed : '';
  if (isVideoGen(n)) {
    const seg = segOf(n, false) || {};
    Object.assign(gen, {
      model: 'H3 视频', engine: n.minimaxEngine || 'comfyui',
      workflow: n.workflow || VIDEO_TPL, seed,
      duration: Number(seg.duration || n.duration || 0) || 0,
      aspect_ratio: seg.aspectRatio || n.aspectRatio || '',
      megapixels: Number(seg.megapixels || n.megapixels || 0) || 0
    });
  } else if (isVoiceGen(n)) {
    const last = (Array.isArray(n.history) ? n.history[n.history.length - 1] : null) || {};
    Object.assign(gen, {
      model: last.model || voiceToolName(),
      workflow: n.workflow || VOICE_TPL,
      seed: last.seed != null ? last.seed : seed
    });
  } else {
    const model = imageModelOf(n);
    const d = imgDims(aspectOf(n), imgLongOf(n));
    Object.assign(gen, {
      model: (media && media.model) || model.label,
      model_key: (media && media.modelKey) || model.key,
      workflow: model.workflow, steps: model.steps,
      width: d.w, height: d.h,
      aspect_ratio: aspectOf(n),
      count: clamp(Number(n.imgCount || 1), 1, 4),
      seed
    });
    /* 跑片快照里不再记放大倍数：出图链路已经没有这一步（2026-11-29 撤掉自动放大）。
       历史快照里留着的 upscale 字段不动，它记录的是当时真发生过的事。 */
  }
  Object.keys(gen).forEach(k => {
    const v = gen[k];
    if (v === '' || v === null || v === undefined) delete gen[k];
  });
  return gen;
}

/* 同一地址在版本池 / 历史里记着更完整的信息（这版的提示词、种子、模型），
   封面对象往往只有 url/kind/name；取富记录，别把「当前提示词」当成这一版的。 */
function richMediaOf(n, media) {
  const url = mediaUrl(media);
  if (!url) return media || {};
  const seg = segOf(n, false);
  const pool = []
    .concat(imageVersions(n))
    .concat(Array.isArray(n.history) ? n.history : [])
    .concat(seg && Array.isArray(seg.results) ? seg.results : []);
  const hit = pool.find(m => mediaUrl(m) === url && (m.prompt || m.seed != null || m.model));
  return hit ? { ...media, ...hit, url } : media;
}

/* 「保存到我的资产」：把选中节点（或面板正开着的节点）的最终媒体入资产库。
   走 /api/hooks/capture：服务端按 sha1 去重，重复保存不产生第二条记录。
   入库会带上这一版的提示词与生成参数（meta.gen），资产页可直接回看。
   url 用 /api/view 或 /assets 前缀，服务端 resolve_local_media 都能解析到磁盘文件。 */
async function saveNodeToAssets(nodeId) {
  const n = nodeById(nodeId || state.selId || state.panelId);
  if (!n) return toast('先选中一个节点，再保存到我的资产', true);
  const raw = cardKind(n) === 'video' ? videoResultOf(n) : primaryMedia(n);
  const url = mediaUrl(raw);
  if (!url) return toast(`「${nodeTitle(n)}」还没有可保存的媒体`, true);
  const media = richMediaOf(n, raw);
  const name = String(media.name || n.name || n.title || nodeTitle(n)) || '未命名素材';
  const prompt = String(media.prompt || promptOf(n) || '').trim();
  toast('正在保存到我的资产…');
  try {
    const data = await jsonFetch('/api/hooks/capture', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        url, source: 'canvas', name,
        prompt,
        tags: ['画布'],
        gen: genParamsOf(n, media)
      })
    });
    const a = data.asset || {};
    toast(a.id ? `已入资产库「${a.name || name}」` : '已保存到我的资产');
  } catch (err) {
    toast('保存失败：' + err.message, true);
  }
}

/* 复制一个节点时把它的一级上游素材一起带走：分镜节点的图片都挂在上游 output 上，
   只复制节点本身的话，粘到另一块画布就只剩提示词、图全丢。 */
function clipGraph(id) {
  const root = nodeById(id);
  if (!root) return null;
  const ids = new Set([id]);
  if (isGen(root)) {
    connTo(id).forEach(c => {
      const src = nodeById(c.from);
      if (src && !isGen(src)) ids.add(src.id);
    });
  }
  const nodes = state.nodes.filter(n => ids.has(n.id)).map(clipboardPayload);
  const connections = state.connections
    .filter(c => ids.has(c.from) && ids.has(c.to))
    .map(c => JSON.parse(JSON.stringify(c)));
  return { v: 2, at: Date.now(), from: CANVAS_ID, anchor: id, nodes, connections };
}

/* 复制要「完整」：提示词、图片/视频版本池、工作流与参数都跟着走；
   _pending / running / 进度这类运行期字段不带，粘过来是干净的待生成节点。 */
function clipboardPayload(n) {
  const copy = JSON.parse(JSON.stringify(n));
  ['_pending', 'running', 'error', 'progress', 'taskId'].forEach(k => { delete copy[k]; });
  return copy;
}

function clipNodeCount(box) {
  if (!box) return 0;
  if (Array.isArray(box.nodes)) return box.nodes.filter(n => n && n.type).length;
  return box.node && box.node.type ? 1 : 0;
}
function localClipBox() {
  try {
    const raw = localStorage.getItem(NODE_CLIP_KEY);
    if (!raw) return null;
    const box = JSON.parse(raw);
    return clipNodeCount(box) ? box : null;
  } catch (e) { return null; }
}
function memoryClipBox() {
  if (!nodeClipboard) return null;
  return {
    v: 2, at: nodeClipAt, from: CANVAS_ID, anchor: nodeClipboard.id,
    nodes: [nodeClipboard], connections: []
  };
}
function newestClip(list) {
  return list.filter(Boolean).sort((a, b) => (Number(b.at) || 0) - (Number(a.at) || 0))[0] || null;
}
function hasClipNode() {
  return !!(localClipBox() || memoryClipBox() || (serverClip && clipNodeCount(serverClip)));
}

/* 服务端副本：两个窗口分别用 127.0.0.1 / localhost、或一个在无痕窗口里时，
   localStorage 根本不同源，只有走服务端才拿得到对方刚复制的节点。 */
async function refreshClipPresence() {
  try {
    const res = await fetch(NODE_CLIP_API, { cache: 'no-store' });
    if (!res.ok) return;
    const box = (await res.json()).clipboard;
    serverClip = clipNodeCount(box) ? box : null;
  } catch (e) { }
}
async function readClipBox() {
  let best = newestClip([localClipBox(), memoryClipBox()]);
  try {
    const res = await fetch(NODE_CLIP_API, { cache: 'no-store' });
    if (res.ok) {
      const box = (await res.json()).clipboard;
      if (clipNodeCount(box)) {
        serverClip = box;
        if (!best || (Number(box.at) || 0) >= (Number(best.at) || 0)) best = box;
      }
    }
  } catch (e) { }
  return best;
}

function copyNode(id) {
  const box = clipGraph(id);
  if (!box) return;
  nodeClipboard = box.nodes[0];   // localStorage 写失败时的兜底
  nodeClipAt = box.at;
  try {
    localStorage.setItem(NODE_CLIP_KEY, JSON.stringify(box));
  } catch (e) { }
  // 双写服务端；失败不影响本地粘贴
  fetch(NODE_CLIP_API, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(box)
  }).catch(() => { });
  const root = box.nodes[0];
  const refs = box.nodes.length - 1;
  const media = box.nodes.reduce((sum, n) => sum + nodeImages(n).length, 0);
  const text = String(promptOf(root) || root.text || '').trim();
  const bits = [];
  if (refs) bits.push('带 ' + refs + ' 个上游素材');
  if (media) bits.push(media + ' 张素材');
  if (text) bits.push(text.length + ' 字提示词');
  toast('已复制' + (KIND_LABEL[cardKind(root)] || '节点')
    + (bits.length ? ' · ' + bits.join(' · ') : '') + '（可粘贴到其他窗口/画布）');
}

async function pasteNodeAt(p) {
  const box = await readClipBox();
  const list = box
    ? (Array.isArray(box.nodes) && box.nodes.length ? box.nodes : (box.node ? [box.node] : []))
    : [];
  if (!list.length) return toast('剪贴板里没有节点：先点中节点按 Ctrl+C', true);
  const at = p || boardCenter();
  const anchorId = box.anchor || list[0].id;
  const anchorOld = list.find(n => n.id === anchorId) || list[0];
  const ax = Number(anchorOld.x || 0), ay = Number(anchorOld.y || 0);
  const map = new Map();
  const added = [];
  let clipNo = Number(nextClipNo());
  let voiceNo = Number(nextVoiceId().slice(4));
  list.forEach(src => {
    const n = clipboardPayload(src);
    if (n.type === 'minimax') {
      n.id = 'H3-C' + String(clipNo++).padStart(2, '0');
      (n.segments || []).forEach(s => { s.id = uid('seg'); s.result = null; s.results = []; });
      if (n.segments?.length) n.selectedSegmentId = n.segments[0].id;
    } else if (n.type === 'prompt') {
      n.id = uid('prompt');
    } else if (n.type === 'voice') {
      n.id = 'tts-' + String(voiceNo++).padStart(2, '0');
    } else {
      n.id = uid('img');
    }
    n.x = Math.round(at.x + (Number(n.x || 0) - ax));
    n.y = Math.round(at.y + (Number(n.y || 0) - ay));
    if (!n.w) n.w = 332;
    if (!n.h) n.h = 244;
    map.set(src.id, n.id);
    added.push(n);
  });
  // 整组一起避开已有节点：反复粘贴同一份不会叠在原来的位置
  for (let i = 0; i < 50 && added.some(n => state.nodes.some(o =>
    Math.abs(Number(o.x || 0) - n.x) < 8 && Math.abs(Number(o.y || 0) - n.y) < 8)); i++) {
    added.forEach(n => { n.x += 34; n.y += 34; });
  }
  state.nodes.push(...added);
  (box.connections || []).forEach(c => {
    const from = map.get(c.from), to = map.get(c.to);
    if (!from || !to) return;
    state.connections.push({ ...c, id: uid('c'), from, to });
  });
  const rootNew = map.get(anchorId) || added[0].id;
  state.selId = rootNew;
  render(); scheduleSave(); openPanel(rootNew);
  const refs = added.length - 1;
  toast('已粘贴' + (KIND_LABEL[cardKind(nodeById(rootNew))] || '节点')
    + (refs ? ' 和 ' + refs + ' 个上游素材' : ''));
}

window.addEventListener('focus', () => { refreshClipPresence(); });

/* -------------------------------- 键盘 ----------------------------------- */
window.addEventListener('keydown', e => {
  // 正在输入时不抢快捷键：input/textarea、contenteditable（提示词框就是可编辑 div）
  // 以及它们的任何子节点都算「在输入框里」
  const ae = document.activeElement;
  const inField = !!ae && (
    /^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName || '')
    || ae.isContentEditable
    || !!ae.closest?.('[contenteditable="true"], .h3-prompt-editor')
  );
  if (e.key === 'Escape') {
    if (ctxEl && !ctxEl.hidden) { closeContextMenu(); return; }
    if (dragWire) {
      dragWire = null;
      document.querySelectorAll('.h3-node.h3-drop-target').forEach(el => el.classList.remove('h3-drop-target'));
      renderWires();
      return;
    }
    if (!$('#verModal').hidden) { closeVersionPrompt(); return; }
    if (!$('#compareModal').hidden) { closeCompare(); return; }
    if (!$('#opLogModal').hidden) { closeOpLog(); return; }
    if (!$('#verHistModal').hidden) { closeVerHist(); return; }
    if (!$('#popover').hidden) { $('#popover').hidden = true; return; }
    if (!$('#lightbox').hidden) { closeLightbox(); return; }
    if (state.panelId) { closePanel(); return; }
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') { e.preventDefault(); saveNow(); return; }
  if (inField) return;
  // 撤销 / 重做（右键菜单也有这两项）
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
    e.preventDefault();
    e.shiftKey ? canvasRedo() : canvasUndo();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'y') { e.preventDefault(); canvasRedo(); return; }
  // 页面上有选中文字时让浏览器照常复制，别抢成「复制节点」
  const selectedText = String((window.getSelection && window.getSelection().toString()) || '');
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'c' && state.selId && !selectedText) {
    e.preventDefault();
    copyNode(state.selId);
    return;
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'v') {
    e.preventDefault();
    pasteNodeAt(lastWorld || boardCenter());
    return;
  }
  // 节点删除只走右键菜单 / 卡片按钮：键盘 Delete、Backspace 一律不删节点
  if ((e.key === 'Delete' || e.key === 'Backspace') && state.wireSel) { removeConnection(state.wireSel); return; }
  if (e.key === '=' || e.key === '+') { zoomAt(innerWidth / 2, innerHeight / 2, 1.15); }
  if (e.key === '-') { zoomAt(innerWidth / 2, innerHeight / 2, 0.87); }
  if (e.key === '0') { fitView(); }
  const step = e.shiftKey ? 10 : 1;
  const cur = nodeById(state.selId);
  if (cur && ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(e.key)) {
    e.preventDefault();
    if (e.key === 'ArrowLeft') cur.x -= step;
    if (e.key === 'ArrowRight') cur.x += step;
    if (e.key === 'ArrowUp') cur.y -= step;
    if (e.key === 'ArrowDown') cur.y += step;
    renderNodes(); renderWires(); placePanel(); scheduleSave();
  }
});

/* ------------------------------ 面板行为 --------------------------------- */
function bindPanel() {
  const box = $('#promptBox');
  box.addEventListener('input', () => {
    const n = nodeById(state.panelId);
    if (!n) return;
    setPromptOf(n, promptTextOf(box));
    togglePromptEmpty(box);
    updatePromptFoot();
    if (cardKind(n) === 'text') renderNodes();
    maybeOpenMention(n);
    scheduleSave();
  });
  // 粘贴一律按纯文本进（避免把网页样式带进提示词），但 <Picture n> 要还原成缩略图 chip：
  // 从别的画布/节点复制提示词时，浏览器只会把 chip 复制成 P1 文本，直接插就是坏的。
  box.addEventListener('paste', e => {
    if ('value' in box) return;
    const cd = e.clipboardData || window.clipboardData || {};
    const text = cd.getData ? cd.getData('text/plain') : '';
    if (text == null) return;
    const n = nodeById(state.panelId);
    if (!n) return;
    e.preventDefault();
    const nodes = promptTextNodes(n, text);
    if (nodes.length) insertNodesAtCaret(nodes);
    togglePromptEmpty(box);
    if (nodes.length) {
      setPromptOf(n, promptTextOf(box));
      updatePromptFoot();
      scheduleSave();
    }
    closeMention();
  });
  // 复制/剪切：把 chip 序列化回 <Picture n>，别让浏览器只复制出 P1
  box.addEventListener('copy', e => {
    if ('value' in box || !e.clipboardData) return;
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount || sel.isCollapsed) return;
    const text = serializePromptNode(sel.getRangeAt(0).cloneContents());
    if (!text) return;
    e.preventDefault();
    e.clipboardData.setData('text/plain', text);
  });
  box.addEventListener('cut', e => {
    if ('value' in box || !e.clipboardData) return;
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount || sel.isCollapsed) return;
    const text = serializePromptNode(sel.getRangeAt(0).cloneContents());
    if (!text) return;
    e.preventDefault();
    e.clipboardData.setData('text/plain', text);
    sel.deleteFromDocument();
    const n = nodeById(state.panelId);
    if (n) {
      togglePromptEmpty(box);
      setPromptOf(n, promptTextOf(box));
      updatePromptFoot();
      scheduleSave();
    }
  });
  // @ 选图 / Ctrl+Enter 开跑
  box.addEventListener('keydown', e => {
    if (mentionOpen()) {
      if (e.key === 'ArrowDown') { e.preventDefault(); moveMention(1); return; }
      if (e.key === 'ArrowUp') { e.preventDefault(); moveMention(-1); return; }
      if (e.key === 'Enter') { e.preventDefault(); insertMentionRef(mentionItems[mentionIndex].index); return; }
      if (e.key === 'Escape') { e.preventDefault(); closeMention(); return; }
    }
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); runCurrent(); }
  });
  // chip 悬停看大图
  box.addEventListener('mousemove', e => {
    const chip = e.target.closest && e.target.closest('.h3-pchip');
    if (!chip) { hideRefPeek(); return; }
    clearTimeout(refPeekTimer);
    refPeekTimer = setTimeout(() => showRefPeek(chip, e.clientX, e.clientY), 180);
  });
  // 点一下虚线 chip：把「缺几份、怎么补」说清楚，别让人对着一个灰框猜
  box.addEventListener('click', e => {
    const chip = e.target.closest && e.target.closest('.h3-pchip[data-ref-missing]');
    if (!chip) return;
    const n = nodeById(state.panelId);
    if (!n) return;
    const k = chip.dataset.refKind;
    const label = k === 'audio' ? '参考音频' : k === 'video' ? '参考视频' : '参考图';
    const own = promptRefUrls(n, k).length;
    toast(`${chip.dataset.ref} 号${label}不存在：这个节点只接了 ${own} 份，接够素材或把编号改小`, true);
  });
  box.addEventListener('mouseleave', hideRefPeek);
  box.addEventListener('scroll', hideRefPeek);
  box.addEventListener('blur', () => setTimeout(closeMention, 120));

  $('#panelClose').addEventListener('click', closePanel);
  /* 脚注上的「引用转换」开关：一次绑定，不随 updatePromptFoot 反复挂钩 */
  const refConvBtn = $('#refConvBtn');
  if (refConvBtn) refConvBtn.addEventListener('click', e => { e.preventDefault(); toggleRefConvert(); });

  $('#panelTools').addEventListener('click', e => {
    const btn = e.target.closest('[data-tool]');
    if (!btn) return;
    const act = btn.dataset.tool;
    const n = nodeById(state.panelId); if (!n) return;
    if (act === 'upload') $('#fileImage').click();
    if (act === 'audio') $('#fileAudio').click();
    if (act === 'template') insertTemplate(n);
    if (act === 'expand') { runPromptTask(n, 'expand'); return; }
    if (act === 'adapt') { runPromptTask(n, 'adapt'); return; }
    if (act === 'pick') openPicker(n);
    if (act === 'camera') insertText(n, '镜头运动：缓慢推近（dolly in），35mm 手持轻微呼吸感，浅景深，人物锁定在画面中央偏左。');
    if (act === 'style') {
      /* 有风格组件就开选择器（项目/单节点两档），没有就退回旧行为：
         往提示词里插一段固定质感词——老页面、离线包都还是这个语义。 */
      if (window.__styleKit && window.__styleKit.openNode) { window.__styleKit.openNode(n); return; }
      insertText(n, '质感：35mm 胶片颗粒，柔和电影级布光，低饱和，浅景深。');
    }
  });
  $('#panelTools').addEventListener('change', e => {
    if (!e.target || e.target.id !== 'promptSource') return;
    try { localStorage.setItem(PROMPT_SOURCE_KEY, e.target.value); } catch (err) { }
    e.target.blur();
  });

  $('#panelRefs').addEventListener('click', e => {
    const del = e.target.closest('[data-ref-del]');
    if (del) { e.stopPropagation(); removeRefByUrl(state.panelId, del.dataset.refDel); return; }
    if (e.target.closest('[data-act="add-ref"]')) { openPicker(nodeById(state.panelId)); return; }
    const chip = e.target.closest('.h3-ref[data-ref]');
    if (!chip) return;
    if (e.shiftKey) { openLightbox(chip.dataset.ref, chip.dataset.kind === 'audio' ? 'audio' : 'image'); return; }
    insertRefTag(nodeById(state.panelId), chip.dataset.kind, Number(chip.dataset.refIndex));
  });

  /* 参考缩略图：拖动换顺序 + 直接把文件拖进来当参考 */
  bindRefDrag($('#panelRefs'));

  /* 失败原因点击复制 */
  $('#panelError').addEventListener('click', async () => {
    const text = $('#panelError').textContent || '';
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      toast('错误信息已复制');
    } catch (e) {
      toast('复制失败，请手动选中', true);
    }
  });

  /* 生成历史：预览 / 设为最终 / 勾选对比 */
  $('#panelHistory').addEventListener('click', e => {
    const n = nodeById(state.panelId);
    if (!n) return;
    const setBtn = e.target.closest('[data-ver-set]');
    if (setBtn) { e.stopPropagation(); setFinalVersion(n, setBtn.dataset.verSet); return; }
    const askBtn = e.target.closest('[data-ver-prompt]');
    if (askBtn) { e.stopPropagation(); openVersionPrompt(n, askBtn.dataset.verPrompt); return; }
    // 语音历史：用这一版的台词重跑
    const voiceRerun = e.target.closest('[data-voice-rerun]');
    if (voiceRerun) {
      e.stopPropagation();
      const hit = (n.history || []).find(x => x.url === voiceRerun.dataset.voiceRerun);
      if (!hit) return;
      setPromptOf(n, hit.prompt || '');
      renderPanel(); scheduleSave();
      runVoice(n);
      return;
    }
    // 语音历史：切换当前版本
    const voiceUse = e.target.closest('[data-voice-use]');
    if (voiceUse) {
      e.stopPropagation();
      const hit = (n.history || []).find(x => x.url === voiceUse.dataset.voiceUse);
      if (hit) {
        n.images = [{ url: hit.url, kind: 'audio', name: hit.name || '语音' }];
        render(); scheduleSave(); renderPanel();
        toast('已切到这一版语音');
      }
      return;
    }
    // 图片历史：★ 设最终版 / 勾选对比 / 点图预览 / 「文」载入提示词
    const imgSet = e.target.closest('[data-img-set]');
    if (imgSet) { e.stopPropagation(); setFinalImage(n, imgSet.dataset.imgSet); return; }
    if (e.target.closest('[data-img-compare]')) { openImageCompare(n, selectedImageUrls()); return; }
    if (e.target.closest('.h3-hist-check')) return;
    const imgAsk = e.target.closest('[data-img-hist-prompt]');
    if (imgAsk) {
      e.stopPropagation();
      const url = imgAsk.dataset.imgHistPrompt;
      if (loadImageHistoryPrompt(n, url)) {
        openLightbox(url, 'image');
        toast('已载入该版提示词');
      }
      return;
    }
    const imgItem = e.target.closest('[data-img-hist]');
    if (imgItem) { e.stopPropagation(); openLightbox(imgItem.dataset.imgHist, 'image'); return; }
    if (e.target.closest('[data-hist-compare]')) {
      openCompare(n, selectedVersionUrls());
      return;
    }
    if (e.target.closest('.h3-hist-check')) return;
    const item = e.target.closest('[data-ver-url]');
    if (item) openLightbox(item.dataset.verUrl, 'video');
  });
  $('#panelHistory').addEventListener('change', syncCompareBtn);
  // 历史缩略图悬停即播，扫一眼比点开快
  $('#panelHistory').addEventListener('mouseover', e => {
    const v = e.target.closest('.h3-hist-item')?.querySelector('video');
    if (v && v.paused) { const p = v.play(); if (p && p.catch) p.catch(() => { }); }
  });
  $('#panelHistory').addEventListener('mouseout', e => {
    const v = e.target.closest('.h3-hist-item')?.querySelector('video');
    if (v) { v.pause(); try { v.currentTime = 0; } catch (err) { } }
  });

  /* 预览图失败（外部链接 / 非本地输出）时回退到原图 */
  document.addEventListener('error', e => {
    const img = e.target;
    if (!img || img.tagName !== 'IMG' || !img.dataset || !img.dataset.src || img.dataset.fallback) return;
    img.dataset.fallback = '1';
    img.src = img.dataset.src;
  }, true);

  /* 对比弹窗 */
  $('#comparePlay').addEventListener('click', playAllCompare);
  $('#comparePause').addEventListener('click', pauseAllCompare);
  $('#compareClose').addEventListener('click', closeCompare);
  const cmpSoundBtn = $('#compareSound');
  if (cmpSoundBtn) cmpSoundBtn.addEventListener('click', cycleCmpSound);
  const cmpPromptBtn = $('#comparePrompts');
  if (cmpPromptBtn) cmpPromptBtn.addEventListener('click', () => {
    // 两种态互切：当前是逐行对比 → 返回画面；否则进逐行对比
    if (cmpPromptBtn.classList.contains('on')) closeComparePrompts();
    else openComparePrompts();
  });
  $('#compareModal').addEventListener('click', e => { if (e.target === $('#compareModal')) closeCompare(); });
  $('#compareGrid').addEventListener('click', e => {
    const n = nodeById(cmpNodeId);
    if (!n) return;
    const solo = e.target.closest('[data-cmp-solo]');
    if (solo) { cmpSound = (cmpSound === solo.dataset.cmpSolo) ? 'mute' : solo.dataset.cmpSolo; applyCmpSound(); return; }
    const ask = e.target.closest('[data-cmp-prompt]');
    if (ask) { closeCompare(); openVersionPrompt(n, ask.dataset.cmpPrompt); return; }
    const imgSet = e.target.closest('[data-cmp-img-set]');
    if (imgSet) { setFinalImage(n, imgSet.dataset.cmpImgSet); closeCompare(); return; }
    const img = e.target.closest('[data-cmp-img]');
    if (img) { openLightbox(img.dataset.cmpImg, 'image'); return; }
    const imgAsk = e.target.closest('[data-cmp-img-prompt]');
    if (imgAsk) { closeCompare(); loadImageHistoryPrompt(n, imgAsk.dataset.cmpImgPrompt); toast('已载入该版提示词'); return; }
    const btn = e.target.closest('[data-cmp-set]');
    if (!btn) return;
    setFinalVersion(n, btn.dataset.cmpSet);
    closeCompare();
  });

  /* 操作日志弹窗 */
  const opLogBtn = $('#btnOpLog');
  if (opLogBtn) opLogBtn.addEventListener('click', openOpLog);
  const opLogClose = $('#opLogClose');
  if (opLogClose) opLogClose.addEventListener('click', closeOpLog);
  const verHistClose = $('#verHistClose');
  if (verHistClose) verHistClose.addEventListener('click', closeVerHist);
  const verHistCreate = $('#verHistCreate');
  if (verHistCreate) verHistCreate.addEventListener('click', createCanvasVersion);
  const verHistList = $('#verHistList');
  if (verHistList) {
    verHistList.addEventListener('click', e => {
      const btn = e.target.closest('[data-ver-restore]');
      if (btn) restoreCanvasVersion(btn.dataset.verRestore);
    });
  }
  const opLogModal = $('#opLogModal');
  if (opLogModal) opLogModal.addEventListener('click', e => { if (e.target === opLogModal) closeOpLog(); });
  const opLogList = $('#opLogList');
  if (opLogList) opLogList.addEventListener('click', e => {
    const logs = (state.canvas && Array.isArray(state.canvas.logs)) ? state.canvas.logs : [];
    const copyBtn = e.target.closest('[data-oplog-copy]');
    if (copyBtn) {
      const l = logs[Number(copyBtn.dataset.oplogCopy)];
      const txt = (l && l.prompt) || '';
      if (txt && navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(txt).then(() => toast('提示词已复制'), () => toast('复制失败', true));
      }
      return;
    }
    const pickBtn = e.target.closest('[data-oplog-pick]');
    if (pickBtn) {
      const l = logs[Number(pickBtn.dataset.oplogPick)];
      const n = l && nodeById(l.nodeType);
      if (!n) { toast('找不到对应节点', true); return; }
      closeOpLog();
      openPanel(n.id);
      const box = $('#promptBox');
      if (box) {
        n._promptBeforeAdapt = (n.segments?.[0]?.prompt) || '';
        setPromptText(n, l.prompt || '');
        setPromptOf(n, l.prompt || '');
        updatePromptFoot();
        box.focus();
        toast(`已载入 ${l.unit || n.id} 的提示词，记得点「适配」或「运行」`);
      }
      return;
    }
    const openBtn = e.target.closest('[data-oplog-open]');
    if (openBtn) { openLightbox(openBtn.dataset.oplogOpen); return; }
    const row = e.target.closest('[data-oplog-toggle]');
    if (!row) return;
    const item = row.parentElement;
    item.dataset.open = item.dataset.open === '1' ? '0' : '1';
  });

  /* 单版提示词弹窗 */
  $('#verApply').addEventListener('click', applyVersionPrompt);  $('#verClose').addEventListener('click', closeVersionPrompt);
  $('#verModal').addEventListener('click', e => { if (e.target === $('#verModal')) closeVersionPrompt(); });

  $('#paramPill').addEventListener('click', togglePopover);
  $('#refPill').addEventListener('click', () => openPicker(nodeById(state.panelId)));
  $('#runBtn').addEventListener('click', () => runCurrent());

  bindPanelDrag();
  bindPanelResize();

  $('#fileImage').addEventListener('change', e => onFilesPicked(e, 'image'));
  $('#fileAudio').addEventListener('change', e => onFilesPicked(e, 'audio'));
}

function insertText(n, text) {
  const box = $('#promptBox');
  const cur = promptTextOf(box).trimEnd();
  const next = cur ? cur + '\n\n' + text : text;
  setPromptText(n, next);
  setPromptOf(n, next);
  updatePromptFoot();
  box.focus();
  scheduleSave();
}
async function insertTemplate(n) {
  const box = $('#promptBox');
  if (promptTextOf(box).trim()) {
    /* 站内确认框（基线偏移 #4）：同上，补丁层未加载时退回原生 confirm。 */
    const ok = window.siteConfirm
      ? await window.siteConfirm({
        title: '插入六段式骨架',
        message: '提示词里已经有内容了。',
        note: '插入会覆盖当前提示词；想留着可以先全选复制一份。',
        okText: '覆盖插入', danger: true
      })
      : confirm('提示词里已有内容，仍要插入六段式骨架吗？');
    if (!ok) return;
  }
  setPromptText(n, SIX_SECTION);
  setPromptOf(n, SIX_SECTION);
  updatePromptFoot();
  box.focus();
  scheduleSave();
}

/* ============ 提示词任务：扩写 / 多来源转 H3（提示词模板全在后端 prompt_tasks.py） ============ */
let h3ChatProviderCache = null;
/* 本页会话内已失败的模型：下次点击直接跳过，不再重复等它超时 */
const failedAdaptModels = new Set();

async function h3ChatProviders() {
  if (h3ChatProviderCache) return h3ChatProviderCache;
  try {
    const d = await jsonFetch('/api/providers');
    const list = Array.isArray(d.providers) ? d.providers : [];
    h3ChatProviderCache = list.filter(p => p && p.enabled !== false && (p.chat_models || []).length);
  } catch (e) {
    h3ChatProviderCache = [];
  }
  return h3ChatProviderCache;
}

/* 候选顺序：上次成功的 → GPT/codex → 其它对话模型；某个模型不可用时自动换下一个 */
async function adaptCandidates() {
  const list = await h3ChatProviders();
  if (!list.length) throw new Error('没有可用的对话模型，请先在「设置 → 模型」里配置');
  const savedProvider = localStorage.getItem('h3.adaptProvider') || '';
  const savedModel = localStorage.getItem('h3.adaptModel') || '';
  const ordered = [];
  const push = p => { if (p && !ordered.some(x => x.id === p.id)) ordered.push(p); };
  push(list.find(p => p.id === savedProvider));
  push(list.find(p => /codex|gpt/i.test(String(p.id) + ' ' + String(p.name || ''))));
  list.forEach(push);

  const picks = [];
  for (const p of ordered) {
    const models = (p.chat_models || []).filter(m => !/vision|vl\b|image/i.test(m));
    const chosen = (p.id === savedProvider && savedModel && models.includes(savedModel))
      ? [savedModel]
      : models.slice(0, 2);
    (chosen.length ? chosen : (p.chat_models || []).slice(0, 1))
      .forEach(m => picks.push({ provider: p.id, model: m }));
  }
  const fresh = picks.filter(c => !failedAdaptModels.has(c.provider + '/' + c.model));
  return (fresh.length ? fresh : picks).slice(0, 3);
}

/* 模型偶尔会带前言/代码块，这里只保留六段正文并把冒号统一成半角 */
function cleanAdaptedText(raw) {
  let text = String(raw || '').trim();
  text = text.replace(/^```[a-z]*\s*/i, '').replace(/```\s*$/, '').trim();
  const first = text.search(/(^|\n)\s*subject_definitions\s*[:：]/i);
  if (first > 0) text = text.slice(first).trim();
  text = text.replace(/^\s*(subject_definitions|summary|retention_analysis|detailed_description|overall_soundscape|non_diegetic_music)\s*[:：]/gim, (m, k) => k + ':');
  return text.trim();
}

/* 上游连线上的参考素材：编号交给后端按 kind 排，前端只报“这里有什么” */
function promptRefLabels(n, target) {
  const up = upstreamMedia(n.id);
  const refs = [];
  (up.images || []).forEach((m, i) => refs.push({ kind: 'picture', name: m.name || ('参考图 ' + (i + 1)) }));
  if (target === 'image') return refs.slice(0, 12);
  (up.videos || []).forEach((m, i) => refs.push({ kind: 'video', name: m.name || ('参考视频 ' + (i + 1)) }));
  (up.audios || []).forEach((m, i) => refs.push({ kind: 'audio', name: m.name || ('参考音频 ' + (i + 1)) }));
  return refs.slice(0, 12);
}

/* 提示词任务统一入口：task='expand' 扩写；task='adapt' 把来源提示词改写成 H3 六段式 */
async function runPromptTask(n, task) {
  if (!n || promptTaskRunning.has(n.id)) return;
  const box = $('#promptBox');
  if (!box) return;
  const isAdapt = task === 'adapt';
  const src = promptTextOf(box).trim();
  if (!src) { toast(isAdapt ? '先写一版提示词，再点「H3 适配」' : '先写一句想法，再点「扩写」', true); return; }
  /* 来源适配只产 H3；扩写在图片节点上产图片提示词 */
  const target = isAdapt ? 'h3' : (cardKind(n) === 'image' ? 'image' : 'h3');
  const source = isAdapt ? promptSourceValue() : 'auto';

  const t0 = Date.now();
  const dur = durationOf(n);
  const limit = target === 'image' ? 320 : Math.max(120, Math.round(dur * 40));
  const speechLimit = Math.max(10, Math.round(dur * 5));
  const act = isAdapt ? 'adapt' : 'expand';
  const title = isAdapt ? 'H3 适配' : '扩写';

  promptTaskRunning.set(n.id, { act, label: (isAdapt ? '适配中…' : '扩写中…') });
  renderPanel();

  const payload = {
    task,
    target,
    source,
    prompt: src,
    seconds: dur,
    aspect: aspectOf(n),
    refs: promptRefLabels(n, target)
  };

  let lastError = null;
  let used = null;
  try {
    const candidates = await adaptCandidates();
    toast(`${title}中 · ${candidates[0].model}${candidates.length > 1 ? '（失败会自动换模型）' : ''}`);
    for (const cand of candidates) {
      try {
        const res = await jsonFetch('/api/prompt-tasks', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(Object.assign({}, payload, { model: cand.model }))
        });
        const text = target === 'h3'
          ? cleanAdaptedText(res && res.text)
          : String((res && res.text) || '').trim();
        if (target === 'h3') {
          const missing = SECTIONS.filter(k => !new RegExp('(^|\\n)\\s*' + k + '\\s*:', 'i').test(text));
          if (!text || missing.length) throw new Error(`返回缺少 ${missing.join(' / ') || '内容'}`);
        } else if (!text) {
          throw new Error('模型没有返回内容');
        }
        used = cand;
        /* 面板可能已经不属于这个节点：扩写/适配是异步任务，等待期间用户点别的节点
           会 openPanel(新节点)，#promptBox 就换主人了。数据照常写回任务节点，
           但输入框只有还停在本节点时才碰——否则就是把 A 的结果画在 B 的框里
           （实测：panelId=B、box 里是 A 的扩写内容，正是「没有提示词的节点显示
           上一个节点的提示词」的来源）。 */
        const stillOnPanel = state.panelId === n.id;
        n._promptBeforeAdapt = stillOnPanel ? promptTextOf(box) : promptOf(n);
        n._promptBeforeTask = act;
        setPromptOf(n, text);
        if (stillOnPanel) {
          setPromptText(n, text);
          updatePromptFoot();
          box.scrollTop = 0;
        }
        scheduleSave();
        try {
          localStorage.setItem('h3.adaptProvider', cand.provider);
          localStorage.setItem('h3.adaptModel', cand.model);
        } catch (e) { }
        break;
      } catch (err) {
        failedAdaptModels.add(cand.provider + '/' + cand.model);
        lastError = err;
        if (cand !== candidates[candidates.length - 1]) {
          toast(`${title} · ${cand.model} 不可用，换下一个模型重试…`);
        }
      }
    }
    if (!used) throw lastError || new Error('所有候选模型都不可用');
    const secs = Math.round((Date.now() - t0) / 1000);
    const outText = promptTextOf(box);
    const zh = (outText.match(/[\u4e00-\u9fa5]/g) || []).length;
    const spoken = (outText.match(/「[^」]*」/g) || []).join('');
    const speech = (spoken.match(/[\u4e00-\u9fa5]/g) || []).length;
    const over = (target === 'h3' && speech > speechLimit)
      ? ` · 台词 ${speech} 字超 ${speechLimit}`
      : (zh > limit ? ` · ${zh} 字偏长` : '');
    toast(`${title}完成 · ${secs}s · ${used.model}${over}`);
  } catch (err) {
    toast(`${title}失败：` + err.message, true);
  } finally {
    promptTaskRunning.delete(n.id);
    if (state.panelId === n.id) renderPanel();
  }
}

function undoAdapt(n) {
  if (!n || !n._promptBeforeAdapt) return;
  const prev = n._promptBeforeAdapt;
  const wasExpand = n._promptBeforeTask === 'expand';
  setPromptText(n, prev);
  setPromptOf(n, prev);
  delete n._promptBeforeAdapt;
  delete n._promptBeforeTask;
  updatePromptFoot();
  renderPanel();
  scheduleSave();
  toast(wasExpand ? '已还原到扩写前的提示词' : '已还原到适配前的提示词');
}

/* 参数弹层 */
function togglePopover() {
  const pop = $('#popover');
  if (!pop.hidden) { pop.hidden = true; return; }
  const n = nodeById(state.panelId); if (!n) return;
  renderPopover(n);
  pop.hidden = false;
  if (cardKind(n) === 'image' && supportsBaseLora(imageModelOf(n))) loadComfyImageOptions();
  const pill = $('#paramPill').getBoundingClientRect();
  const pw = pop.offsetWidth, ph = pop.offsetHeight;
  let left = clamp(pill.left, 16, innerWidth - pw - 16);
  let top = pill.top - ph - 10;
  if (top < 64) top = pill.bottom + 10;
  pop.style.left = left + 'px';
  pop.style.top = top + 'px';
}

/* 标准时长档（5 / 10 / 15 秒，来自 canvas_ui.json 的 video.duration.options）。
   面板上只摆真能选到的档：声明值越界就过滤掉，滑块负责 1–30s 的自定义值。 */
function durPresets() {
  const rows = Array.isArray(DURATION_UI.options) && DURATION_UI.options.length
    ? DURATION_UI.options : [5, 10, 15];
  const lo = Number(DURATION_UI.min) || 1;
  const hi = Number(DURATION_UI.max) || 30;
  return rows.map(Number).filter(v => Number.isFinite(v) && v >= lo && v <= hi);
}

function renderPopover(n) {
  const kind = cardKind(n);
  const pop = $('#popover');
  if (kind === 'video') {
    const mp = mpOf(n), dur = durationOf(n), ar = aspectOf(n);
    pop.innerHTML = `
      <div class="h3-pop-sec"><label>比例</label>
        <div class="h3-pop-grid" style="grid-template-columns:repeat(4,1fr)">
          ${ASPECTS.map(a => {
      const [w, h] = ASPECT_ICON[a];
      return `<button class="h3-opt h3-ratio${a === ar ? ' on' : ''}" data-ar="${a}">
              <i style="width:${Math.min(w, 22)}px;height:${Math.min(h, 22)}px"></i><span>${a}</span></button>`;
    }).join('')}
        </div>
      </div>
      <div class="h3-pop-sec"><label>清晰度</label>
        <div class="h3-pop-grid" style="grid-template-columns:repeat(4,1fr)">
          ${MP_OPTIONS.map(o => `<button class="h3-opt${Math.abs(o.v - mp) < 0.001 ? ' on' : ''}" data-mp="${o.v}">${o.t}</button>`).join('')}
        </div>
      </div>
      <div class="h3-pop-sec"><label>视频时长</label>
        <div class="h3-pop-grid" style="grid-template-columns:repeat(3,1fr)">
          ${durPresets().map(v => `<button class="h3-opt${Math.abs(v - dur) < 0.001 ? ' on' : ''}" data-dur-preset="${v}">${v}s</button>`).join('')}
        </div>
        <input class="h3-slider" type="range" min="${DURATION_UI.min}" max="${DURATION_UI.max}" step="${DURATION_UI.step || 1}" value="${dur}" data-dur>
        <div class="h3-slider-row"><span>${DURATION_UI.min}s</span><b>${dur}s</b><span>${DURATION_UI.max}s</span></div>
        <div class="h3-frame-note" data-frame-note>H3 实际 ${h3FramePlan(dur).frames} 帧 · ${h3FramePlan(dur).seconds}s（17k+5 网格）</div>
      </div>
      <div class="h3-pop-sec"><label>声音</label>
        <div class="h3-slider-row"><span style="color:var(--h3-text-2)">H3 原生音画（对白与环境同出）</span><b style="color:var(--h3-ok)">开启</b></div>
      </div>`;
  } else {
    const ar = aspectOf(n), long = imgLongOf(n);
    const im = imageModelOf(n);
    const cand = baseLoraCandidates(im);
    /* 4K 不是所有模型都能真出：只认 megapixels 的模板会被目录上限夹回去。
       用服务端按模型算好的 over_cap 表提示，按钮照旧可点（用户口径：全档列出）。 */
    const sizeOverCap = im.sizeOverCap || {};
    const longOver = v => {
      const d = imgDims(ar, Number(v));
      return !!sizeOverCap[d.w + 'x' + d.h];
    };
    /* 「保持原图比例」不是契约里的数值画幅（不进 IMAGE_ASPECTS / gen_presets），
       只在前端多摆一颗：出图时量底图真实宽高、按清晰度档等比换算，仍走 445 latent。
       ASPECT_ICON 里没有它，图标用等号示意「跟原图一样」。 */
    const sourceRatioOpt = `<button class="h3-opt h3-ratio${ar === '原图' ? ' on' : ''}" data-ar="原图"
      title="保持底图的宽高比（只改长边，不裁切）"><i style="width:18px;height:14px;border:1px dashed currentColor;background:none"></i><span>原图</span></button>`;
    /* 清晰度也有一档「原图」：按底图原始分辨率出图（长边跟随底图，夹 4096 上限）。
       同样不进契约白名单，值用 0 表示「跟随底图」，出图时量底图现算。 */
    const sourceLongOpt = `<button class="h3-opt${long === 0 ? ' on' : ''}" data-long="0"
      title="按底图原始分辨率出图（长边跟随底图，最多 4096）">原图</button>`;
    pop.innerHTML = `
      <div class="h3-pop-sec"><label>比例</label>
        <div class="h3-pop-grid" style="grid-template-columns:repeat(3,1fr)">
          ${sourceRatioOpt}
          ${IMAGE_ASPECTS.map(a => {
      const ic = ASPECT_ICON[a] || [28, 16];
      const w = ic[0], h = ic[1];
      return `<button class="h3-opt h3-ratio${a === ar ? ' on' : ''}" data-ar="${a}">
              <i style="width:${Math.min(w, 20)}px;height:${Math.min(h, 20)}px"></i><span>${a}</span></button>`;
    }).join('')}
        </div>
      </div>
      <div class="h3-pop-sec"><label>清晰度</label>
        <div class="h3-pop-grid" style="grid-template-columns:repeat(4,1fr)">
          ${sourceLongOpt}
          ${IMG_OPTIONS.map(o => {
      const over = longOver(o.v);
      return `<button class="h3-opt${String(long) === o.v ? ' on' : ''}${over ? ' h3-opt-over' : ''}" data-long="${o.v}"${over ? ' title="超出这个模型声明的档位：更吃显存，可能失败或画质下降"' : ''}>${o.t}</button>`;
    }).join('')}
        </div>
        ${long >= 4096 ? '<div class="h3-frame-note">4K 长边 4096（16:9 约 9MP），耗时和显存明显增加</div>' : ''}
      </div>
      <div class="h3-pop-sec"><label>生成数量</label>
        <div class="h3-pop-grid" style="grid-template-columns:repeat(3,1fr)">
          ${IMG_COUNTS.map(c => `<button class="h3-opt${Number(n.imgCount || 1) === c ? ' on' : ''}" data-count="${c}">${c} 张</button>`).join('')}
        </div>
      </div>
      ${supportsBaseLora(im) ? `
      <div class="h3-pop-sec"><label>基座模型（UNET）</label>
        <select class="h3-select" data-base title="留空则沿用工作流里的 ${esc(im.workflow)}">
          <option value="">工作流默认</option>
          ${cand.unet.map(v => `<option value="${esc(v)}" title="${esc(v)}"${n.baseModel === v ? ' selected' : ''}>${esc(shortModelName(v))}</option>`).join('')}
        </select>
      </div>
      <div class="h3-pop-sec"><label>LoRA（可留空）</label>
        <select class="h3-select" data-lora>
          <option value="">不使用 LoRA</option>
          ${cand.lora.map(v => `<option value="${esc(v)}" title="${esc(v)}"${n.loraName === v ? ' selected' : ''}>${esc(shortModelName(v))}</option>`).join('')}
        </select>
        <select class="h3-select" data-lora-strength${n.loraName ? '' : ' disabled'}>
          ${[0.5, 0.6, 0.8, 1].map(s => `<option value="${s}"${Number(n.loraStrength || 0.8) === s ? ' selected' : ''}>强度 ${s}</option>`).join('')}
        </select>
      </div>` : ''}`;
  }

  pop.onclick = e => {
    const btn = e.target.closest('.h3-opt');
    if (!btn) return;
    if (btn.dataset.durPreset) {
      /* 标准档只写秒数，帧数换算交给引擎（与滑块同一条落点） */
      const v = Number(btn.dataset.durPreset);
      if (Number.isFinite(v)) {
        const s = segOf(n, true);
        s.duration = v; s.trimOut = v; n.duration = v;
      }
    }
    if (btn.dataset.ar) {
      const ar = btn.dataset.ar;
      if (isVideoGen(n)) { const s = segOf(n, true); s.aspectRatio = ar; }
      n.aspectRatio = ar;
    }
    if (btn.dataset.mp) {
      const v = Number(btn.dataset.mp);
      if (isVideoGen(n)) { const s = segOf(n, true); s.megapixels = v; }
      n.megapixels = v;
    }
    if (btn.dataset.long) n.imgLong = Number(btn.dataset.long);
    if (btn.dataset.count) n.imgCount = Number(btn.dataset.count);
    renderPopover(n); renderPanel(); renderNodes(); scheduleSave();
  };
  const baseSel = pop.querySelector('[data-base]');
  if (baseSel) {
    baseSel.onclick = e => e.stopPropagation();
    baseSel.onchange = () => {
      n.baseModel = baseSel.value || '';
      scheduleSave();
      toast(n.baseModel ? `基座已切换：${shortModelName(n.baseModel)}` : '基座已恢复工作流默认');
    };
  }
  const loraSel = pop.querySelector('[data-lora]');
  if (loraSel) {
    loraSel.onclick = e => e.stopPropagation();
    loraSel.onchange = () => {
      n.loraName = loraSel.value || '';
      renderPopover(n);
      scheduleSave();
    };
  }
  const loraStrSel = pop.querySelector('[data-lora-strength]');
  if (loraStrSel) {
    loraStrSel.onclick = e => e.stopPropagation();
    loraStrSel.onchange = () => {
      n.loraStrength = Number(loraStrSel.value) || 0.8;
      scheduleSave();
    };
  }
  const slider = pop.querySelector('[data-dur]');
  if (slider) slider.addEventListener('input', () => {
    const v = Number(slider.value);
    const s = segOf(n, true);
    s.duration = v; s.trimOut = v; n.duration = v;
    slider.nextElementSibling.querySelector('b').textContent = v + 's';
    const note = pop.querySelector('[data-frame-note]');
    if (note) {
      const plan = h3FramePlan(v);
      note.textContent = `H3 实际 ${plan.frames} 帧 · ${plan.seconds}s（17k+5 网格）`;
    }
    $('#paramPill').textContent = `${aspectOf(n)} · ${h3Pixels(mpOf(n))} · ${v}s`;
    updatePromptFoot();
    scheduleSave();
  });
}

/* 长边档位。0 / '原图' 是前端专用值：清晰度也跟随底图，出图时量底图真实长边
   （见 sourceDims），不是这里能算的数值——调用方要按 0 单独处理。 */
function imgLongOf(n) {
  const v = n.imgLong;
  if (v === 0 || v === '0' || v === '原图') return 0;
  return Number(v || 1024);
}

/* ---------------------------- 参考素材增删改 ------------------------------ */
/* 移除一条参考：素材节点里只有这一张就断连线；一个节点挂多张时只摘这一张。
   删完把后面顺位的 <Picture n> 一起前移，提示词不会指错 */
function removeRefByUrl(genId, url) {
  const n = nodeById(genId);
  const before = upstreamRefList(genId);
  const hit = before.find(r => r.url === url);
  if (!hit) { toast('这条参考不是连线来的，无法移除', true); return; }
  const src = nodeById(hit.srcId);
  let done = false;
  // 版本化节点（有最终版）下游只出一条参考，移除就是断开连线，不能删掉它的某一版
  if (src && !src.finalUrl && Array.isArray(src.images) && src.images.length > 1) {
    const k = src.images.findIndex(i => mediaUrl(i) === url);
    if (k >= 0) { src.images.splice(k, 1); done = true; }
  }
  if (!done) {
    state.connections = state.connections.filter(c => c.id !== hit.connId);
    state.wireSel = '';
  }

  const kindOrder = before.filter(r => r.kind === hit.kind);
  const afterOrder = upstreamRefList(genId).filter(r => r.kind === hit.kind).map(r => r.url);
  const newNum = new Map(afterOrder.map((u, i) => [u, i + 1]));
  const map = {};
  kindOrder.forEach((r, i) => { map[i + 1] = newNum.get(r.url) || 0; });
  const { lost } = n ? remapRefTags(n, hit.kind, map) : { lost: [] };

  render();
  scheduleSave();
  if (lost.length) {
    const tag = hit.kind === 'image' ? 'Picture' : hit.kind === 'video' ? 'Video' : 'Audio';
    toast(`已移除；提示词里有 ${lost.length} 处 <${tag} n> 原来指着它，已标成 <${tag} 99> 提醒你改（生成前会拦下）`, true);
  } else {
    toast(done ? `已从「${nodeTitle(src)}」里摘掉这张图` : '已移除这条参考');
  }
}

/* 提示词里的 <Picture n> / <Video n> / <Audio n> 按 oldNum -> newNum 改写，
   拖换顺序或删掉一张之后，标签仍然指着原来那张素材。
   map[n] === 0 表示这张素材已经被删：改成一个明显越界的编号（99），
   生成前的引用检查会直接拦下来，而不是悄悄指到别人身上 */
function remapRefTags(n, kind, map) {
  const tag = kind === 'image' ? 'Picture' : kind === 'video' ? 'Video' : 'Audio';
  const text = promptOf(n);
  if (!text) return { changed: false, lost: [] };
  const re = new RegExp('<' + tag + '\\s*(\\d+)>', 'gi');
  const lost = [];
  let changed = false;
  const out = text.replace(re, (m, num) => {
    const from = Number(num);
    const to = map[from];
    if (to === undefined) return m;
    if (to === 0) {
      if (!lost.includes(from)) lost.push(from);
      changed = true;
      return `<${tag} 99>`;
    }
    if (to === from) return m;
    changed = true;
    return `<${tag} ${to}>`;
  });
  if (changed) {
    setPromptOf(n, out);
    // 面板正开着就别让用户看到旧编号：直接把输入框一起换掉
    if (state.panelId === n.id) {
      const box = $('#promptBox');
      if (box && promptTextOf(box) !== out) {
        setPromptText(n, out);
        updatePromptFoot();
      }
    }
  }
  return { changed, lost };
}

/* 把某个生成单元的「入边」按给定顺序重排；没素材的连线（比如文本提示词）保持在最后，
   其它节点的连线位置一概不动 */
function applyConnOrder(genId, orderedIds) {
  const slots = [];
  state.connections.forEach((c, i) => { if (c.to === genId) slots.push(i); });
  const cur = slots.map(i => state.connections[i]);
  const pool = new Map(cur.map(c => [c.id, c]));
  const next = [];
  orderedIds.forEach(id => { const c = pool.get(id); if (c) { next.push(c); pool.delete(id); } });
  pool.forEach(c => next.push(c));
  if (next.length !== slots.length) return;
  slots.forEach((ci, k) => { state.connections[ci] = next[k]; });
}

/* 拖动换顺序：把 dragUrl 挪到 targetUrl 的前面/后面。
   顺序落在两处：素材节点内部的 images 顺序（一个节点挂多张时）+ 该类素材所在连线的先后 */
function moveRefOrder(genId, dragUrl, targetUrl, after) {
  const n = nodeById(genId);
  if (!n || !dragUrl || !targetUrl || dragUrl === targetUrl) return false;
  const all = upstreamRefList(genId);
  const drag = all.find(r => r.url === dragUrl);
  const tgt = all.find(r => r.url === targetUrl);
  if (!drag || !tgt) return false;
  if (drag.kind !== tgt.kind) {
    toast('图片、视频、音频各自排序，不能混着拖', true);
    return false;
  }
  const items = all.filter(r => r.kind === drag.kind);
  const beforeOrder = items.map(r => r.url);       // 拖动前：url -> 原编号
  const from = items.findIndex(r => r.url === drag.url);
  if (from < 0) return false;
  const [moved] = items.splice(from, 1);
  let to = items.findIndex(r => r.url === tgt.url);
  if (to < 0) to = items.length - 1;
  items.splice(after ? to + 1 : to, 0, moved);

  /* 1) 同一素材节点内的多张图：按新顺序重排 images（面板里的 P 编号才跟着动） */
  const byNode = new Map();
  items.forEach(r => {
    if (!byNode.has(r.srcId)) byNode.set(r.srcId, []);
    byNode.get(r.srcId).push(r.url);
  });
  byNode.forEach((urls, srcId) => {
    const src = nodeById(srcId);
    if (!src || !Array.isArray(src.images) || src.images.length < 2) return;
    const cur = src.images.slice();
    const next = [];
    urls.forEach(u => {
      const k = cur.findIndex(i => !next.includes(i) && mediaUrl(i) === u);
      if (k >= 0) next.push(cur[k]);
    });
    cur.forEach(i => { if (!next.includes(i)) next.push(i); });
    src.images = next;
  });

  /* 2) 连线顺序：按该节点在本类素材里第一次出现的位置排 */
  const seq = [];
  items.forEach(r => { if (!seq.includes(r.connId)) seq.push(r.connId); });
  const rest = connTo(genId).map(c => c.id).filter(id => !seq.includes(id));
  applyConnOrder(genId, seq.concat(rest));

  /* 3) 提示词里的 <Picture n> 跟着改写：编号变了，但每个标签仍指着原来那张素材 */
  const oldNum = new Map(beforeOrder.map((u, i) => [u, i + 1]));
  const newNum = new Map(items.map((r, i) => [r.url, i + 1]));
  const map = {};
  oldNum.forEach((num, url) => { map[num] = newNum.get(url) || num; });
  remapRefTags(n, drag.kind, map);
  return true;
}

/* 参考条拖拽：HTML5 DnD，同类素材内换位置；顺带支持把本地文件直接拖进来 */
function bindRefDrag(el) {
  if (!el || el._refDragBound) return;
  el._refDragBound = true;
  let dragUrl = '';
  let dragKind = '';
  const clearMarks = () => {
    el.querySelectorAll('.h3-ref').forEach(c => c.classList.remove('dragging', 'drop-before', 'drop-after'));
  };
  const clearSide = () => {
    el.querySelectorAll('.h3-ref').forEach(c => c.classList.remove('drop-before', 'drop-after'));
  };
  const mark = (chip, after) => {
    clearSide();
    chip.classList.add(after ? 'drop-after' : 'drop-before');
  };
  /* 缩略图条是横向排列，按横向中线判前后 */
  const sideOf = (chip, e) => {
    const r = chip.getBoundingClientRect();
    return e.clientX >= r.left + r.width / 2;
  };
  const isFileDrag = e => !!(e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files'));

  el.addEventListener('dragstart', e => {
    const chip = e.target.closest('.h3-ref[data-ref]');
    if (!chip) return;
    dragUrl = chip.dataset.ref;
    dragKind = chip.dataset.kind;
    clearMarks();
    chip.classList.add('dragging');
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = 'move';
      try { e.dataTransfer.setData('text/plain', dragUrl); } catch (_) { }
    }
  });

  el.addEventListener('dragover', e => {
    if (!dragUrl) {
      if (isFileDrag(e)) {
        e.preventDefault();
        e.dataTransfer.dropEffect = 'copy';
        el.classList.add('drop-file');
      }
      return;
    }
    const chip = e.target.closest('.h3-ref[data-ref]');
    if (!chip) {
      // 空白处 / 「+」上 = 放到该类素材最后
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
      clearSide();
      const last = [...el.querySelectorAll('.h3-ref[data-ref]')]
        .filter(c => c.dataset.kind === dragKind).pop();
      if (last && last.dataset.ref !== dragUrl) mark(last, true);
      return;
    }
    if (chip.dataset.kind !== dragKind || chip.dataset.ref === dragUrl) {
      clearSide();
      if (chip) e.preventDefault();
      return;
    }
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    mark(chip, sideOf(chip, e));
  });

  el.addEventListener('dragleave', e => {
    if (!el.contains(e.relatedTarget)) { clearMarks(); el.classList.remove('drop-file'); }
  });

  el.addEventListener('drop', async e => {
    el.classList.remove('drop-file');
    const files = e.dataTransfer && e.dataTransfer.files ? [...e.dataTransfer.files] : [];
    if (files.length) {
      e.preventDefault();
      clearMarks();
      if (!state.panelId) { toast('先选中一个视频或图片节点，再把文件拖进来', true); return; }
      await uploadFiles(files, '');
      return;
    }
    const chip = e.target.closest('.h3-ref[data-ref]');
    const from = dragUrl;
    const fromKind = dragKind;
    dragUrl = '';
    dragKind = '';
    clearMarks();
    if (!from || !state.panelId) return;
    e.preventDefault();
    // 拖到空白处 / 「+」上 = 挪到该类素材的最后
    const target = chip || [...el.querySelectorAll('.h3-ref[data-ref]')]
      .filter(c => c.dataset.kind === fromKind).pop();
    if (!target) return;
    if (target.dataset.ref === from) return;
    if (moveRefOrder(state.panelId, from, target.dataset.ref, chip ? sideOf(chip, e) : true)) {
      render();
      scheduleSave();
      toast('参考顺序已更新：P 编号按新顺序重排，提示词里的 <Picture n> 已自动跟着改写');
    }
  });

  el.addEventListener('dragend', () => {
    dragUrl = '';
    dragKind = '';
    clearMarks();
    el.classList.remove('drop-file');
  });
}

function openPicker(n) {
  if (!n) return;
  const others = displayNodes().filter(x => x.id !== n.id && nodeImages(x).length);
  const exist = new Set(connTo(n.id).map(c => c.from));
  const html = others.length
    ? `<div class="h3-picker-grid">${others.map(x => {
      const m = primaryMedia(x);
      const kind = (m.kind || guessKind(m.url));
      const disabled = exist.has(x.id);
      return `<button class="h3-picker-item" data-pick="${x.id}" ${disabled ? 'disabled style="opacity:.35"' : ''}>
          ${kind === 'audio' ? `<div style="display:grid;place-items:center;height:100%">${ICON.audio}</div>` : `<img src="${esc(thumbUrlFor(m.url, 260))}" data-src="${esc(m.url)}" alt="" loading="lazy" decoding="async">`}
          <span>${esc(nodeTitle(x))}</span></button>`;
    }).join('')}</div>`
    : `<div class="h3-ref-empty">画布上还没有其它素材，先上传一张吧。</div>`;
  const el = document.createElement('div');
  el.className = 'h3-picker';
  el.innerHTML = `<h4>从画布选参考</h4>${html}
    <div style="display:flex;gap:8px;margin-top:12px">
      <button class="h3-primary" data-up>本地上传</button>
      <button class="h3-ghost" data-close>关闭</button>
    </div>`;
  document.body.appendChild(el);
  const r = $('#panel').getBoundingClientRect();
  el.style.left = clamp(r.left, 16, innerWidth - 540) + 'px';
  el.style.top = clamp(r.top + 40, 70, innerHeight - 320) + 'px';

  const close = () => el.remove();
  el.addEventListener('click', e => {
    if (e.target.closest('[data-close]')) { close(); return; }
    if (e.target.closest('[data-up]')) { close(); $('#fileImage').click(); return; }
    const b = e.target.closest('[data-pick]');
    if (b) { connect(b.dataset.pick, n.id); close(); }
  });
  setTimeout(() => document.addEventListener('mousedown', function h(ev) {
    if (!el.contains(ev.target)) { close(); document.removeEventListener('mousedown', h); }
  }), 0);
}

let pendingUploadPos = null;   // 双击空白新建参考图时的落点

async function onFilesPicked(e, kind) {
  const files = [...(e.target.files || [])];
  e.target.value = '';
  await uploadFiles(files, kind);
}

async function uploadFiles(files, kind) {
  if (!files.length) return;
  const genId = state.panelId;
  const linkTo = genId || pendingConnectFrom;
  pendingConnectFrom = '';
  let baseX = 0, baseY = -320;
  if (pendingUploadPos) {
    baseX = Math.round(pendingUploadPos.x - 166);
    baseY = Math.round(pendingUploadPos.y - 122);
    pendingUploadPos = null;
  } else if (linkTo) {
    const g = nodeById(linkTo);
    baseX = Number(g?.x || 0) + 60;
    baseY = Number(g?.y || 0) - 300;
  } else {
    const c = boardCenter();
    baseX = Math.round(c.x - 166);
    baseY = Math.round(c.y - 122);
  }
  const counts = linkTo
    ? (() => { const u = upstreamMedia(linkTo); return { image: u.images.length, video: u.videos.length, audio: u.audios.length }; })()
    : { image: 0, video: 0, audio: 0 };
  let lastId = '';
  for (let i = 0; i < files.length; i++) {
    const f = files[i];
    const fk = fileKindOf(f) || (kind === 'audio' ? 'audio' : 'image');
    if (linkTo) {
      const cap = fk === 'video' ? MAX_REF_VIDEO : fk === 'audio' ? MAX_REF_AUDIO : MAX_REF_IMAGE;
      if (counts[fk] >= cap) {
        toast(`参考${fk === 'video' ? '视频' : fk === 'audio' ? '音频' : '图'}最多 ${cap} 个，已跳过 ${f.name}`, true);
        continue;
      }
      counts[fk]++;
    }
    try {
      const fd = new FormData();
      fd.append('files', f, f.name);
      const data = await jsonFetch('/api/upload', { method: 'POST', body: fd });
      const name = data.files?.[0]?.comfy_name;
      if (!name) throw new Error('上传失败');
      const url = `/api/view?filename=${encodeURIComponent(name)}&type=input`;
      const node = {
        id: uid(fk === 'audio' ? 'aud' : fk === 'video' ? 'vid' : 'img'),
        type: 'image', x: baseX + i * 340, y: baseY,
        w: 332, h: 244,
        nodeKind: 'asset',   // 上传的就是素材，不是生成节点（用户口径 2026-11-08）
        images: [{ url, kind: fk, name: f.name, origin: 'upload' }],
        name: f.name
      };
      state.nodes.push(node);
      lastId = node.id;
      if (linkTo) state.connections.push({ id: uid('conn'), from: node.id, to: linkTo });
      render(); scheduleSave();
    } catch (err) {
      toast('上传失败：' + err.message, true);
    }
  }
  // 没有正在编辑的节点时，上传完直接选中；图片可继续写提示词，音频只作为参考
  const last = lastId ? nodeById(lastId) : null;
  if (!linkTo && last) {
    state.selId = last.id;
    if (cardKind(last) === 'audio') render();
    else openPanel(last.id);
  }
}

/* ------------------------------- 生成链路 -------------------------------- */
async function runCurrent() {
  const n = nodeById(state.panelId);
  if (!n) return;
  if (isVoiceGen(n)) return runVoice(n);
  if (cardKind(n) === 'video') return runVideo(n);
  if (cardKind(n) === 'text') return;
  return runImage(n);
}

function setRunning(id, on) {
  if (on) state.running[id] = { startedAt: Date.now() };
  else delete state.running[id];
  const el = document.getElementById('n_' + id);
  renderNodes();
  $('#runBtn').classList.toggle('busy', !!on);
  paintPanelRun(id);
  if (on) {
    clearInterval(setRunning._t);
    setRunning._t = setInterval(() => {
      const r = state.running[id]; if (!r) return clearInterval(setRunning._t);
      updateRunBadge(id);
      paintPanelRun(id);
    }, 1000);
  }
}

function fmtClock(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
}

/* 节点上的角标文案：排队 / 执行中 */
function runStatusText(id) {
  const r = state.running[id];
  if (!r) return '';
  const p = r.progress;
  /* 第三方（外部 API / 云端）没有本机队列：同一句「排队中」会让用户去查
     ComfyUI 队列，那里根本没有这条任务。这里分开说。 */
  if (p && p.remote) {
    if (p.state === 'queued') return '等第三方受理';
    return `第三方生成中 ${Math.round(((p.elapsed > 0) ? p.elapsed : (Date.now() - r.startedAt) / 1000))}s`;
  }
  if (p && p.state === 'queued') {
    return p.queue_position > 0 ? `排队第 ${p.queue_position} 位` : '排队中';
  }
  const secs = (p && p.elapsed > 0) ? p.elapsed : (Date.now() - r.startedAt) / 1000;
  return `生成中 ${Math.round(secs)}s`;
}
function updateRunBadge(id) {
  const b = document.querySelector(`#n_${CSS.escape(id)} .h3-badge-run span`);
  if (b) b.textContent = runStatusText(id);
}

/* 面板里的生成进度：以 ComfyUI 队列的真实状态与执行耗时为数据源 */
function paintPanelRun(id) {
  const row = $('#panelRun');
  if (!row) return;
  const r = state.running[id];
  if (!r || state.panelId !== id) { row.hidden = true; return; }
  const n = nodeById(id);
  const seg = n ? segOf(n, false) : null;
  const est = Number(seg && seg.lastRunSecs || 0);
  const p = r.progress || null;
  const wall = (Date.now() - r.startedAt) / 1000;

  let width = '32%';
  let text = `已提交 · ${fmtClock(wall)}`;

  if (p && p.remote) {
    /* 第三方渠道：没有百分比也没有队列位，能给的只有「等了多久」。
       超过 3 分钟就把「慢」说出来，否则用户会把「对方在跑」当成「这边卡死」。 */
    width = '40%';
    text = (p.state === 'queued')
      ? '已提交，等第三方受理 · ' + fmtClock(wall)
      : ((p.text || (p.remote_label || '第三方') + '生成中') +
         (p.elapsed > 0 ? ' · 已等待 ' + fmtClock(p.elapsed) : ''));
    if (p.remote === 'external' && wall > 180 && text.indexOf('缓慢') < 0) {
      text += ' · 外部服务响应缓慢，仍在等待';
    }
  } else if (p && p.state === 'queued') {
    width = '6%';
    text = p.queue_position > 0 ? `排队中 · 前面还有 ${Math.max(0, p.queue_position - 1)} 个` : '排队中';
    if (p.queue_total > 1) text += ` · 队列 ${p.queue_total}`;
  } else if (p && p.state === 'running') {
    const used = Number(p.elapsed) || 0;
    width = est > 0 ? Math.min(98, (used / est) * 100) + '%' : '48%';
    text = est > 0 ? `${fmtClock(used)} / 上次 ${fmtClock(est)}` : `已执行 ${fmtClock(used)}`;
    if (p.queue_total > 1) text += ` · 队列 ${p.queue_total}`;
  } else if (p && p.state === 'finished') {
    width = '100%';
    text = '已完成';
  } else if (p && p.offline) {
    text = `已提交 · ${fmtClock(wall)}（ComfyUI 无响应）`;
  }

  row.hidden = false;
  $('#runTrack').style.width = width;
  const label = $('#runText');
  label.textContent = text;
  label.title = p && p.prompt_id ? `ComfyUI prompt: ${p.prompt_id}` : '';
}

async function waitTask(taskId, onProgress) {
  /* 服务重启 / 网络抖动时不要立刻判失败：任务还在 ComfyUI 队列里跑，后端下次被
     问到时会把结果补收尾（tasks.get 有这条逻辑）。连续 60 秒都连不上才放弃——
     否则用户看到的是「生成失败」，其实成片已经出来了。 */
  let offline = 0;
  for (let i = 0; i < 4000; i++) {
    let r;
    try {
      r = await jsonFetch('/api/canvas-comfy-tasks/' + encodeURIComponent(taskId));
      offline = 0;
    } catch (err) {
      if (++offline > 60) throw err;
      await sleep(1000);
      continue;
    }
    // progress 来自 ComfyUI 队列：排队位置 / 是否在执行 / 真实执行耗时
    if (typeof onProgress === 'function') {
      try { onProgress(r.progress || null, r); } catch (e) { }
    }
    if (r.status === 'succeeded') return r.result || {};
    if (r.status === 'failed') throw new Error(r.error || '生成失败');
    await sleep(1000);
  }
  throw new Error('生成超时');
}

function pickOutputs(result, kind) {
  const items = Array.isArray(result.items) ? result.items : [];
  const fromItems = items.filter(it => (it.kind || guessKind(it.url)) === kind).map(it => it.url).filter(Boolean);
  if (fromItems.length) return fromItems;
  const direct = kind === 'video' ? result.videos : kind === 'audio' ? result.audios : result.images;
  return Array.isArray(direct) ? direct.filter(Boolean) : [];
}

function audioDurationOf(url) {
  return new Promise(resolve => {
    if (!url) return resolve(0);
    const a = new Audio();
    let done = false;
    const finish = v => { if (!done) { done = true; resolve(v); } };
    a.preload = 'metadata';
    a.onloadedmetadata = () => finish(Number(a.duration) || 0);
    a.onerror = () => finish(0);
    setTimeout(() => finish(0), 8000);
    a.src = url;
  });
}

/* 音色工具的名字：面板胶囊、运行日志、历史条目都从这里取一份，
 * 不在各处写死某个具体模型的型号（换工具时整片文案要跟着变）。 */
function voiceToolName() {
  return VOICE_TOOL.short || VOICE_TOOL.label || '音色克隆';
}

/* 语音结果落节点：当前版本 + 历史列表 + 运行日志（首次生成与刷新恢复共用） */
function applyVoiceResult(n, result, started, seed, prompt, refUrl) {
  const outs = pickOutputs(result, 'audio');
  if (!outs.length) throw new Error('工作流没有返回音频');
  const url = outs[0];
  const runMs = Math.max(0, Date.now() - (started || Date.now()));
  const secs = Math.round(runMs / 1000);
  const ref = refUrl || (upstreamMedia(n.id).audios[0] || {}).url || '';
  n.images = [{ url, kind: 'audio', name: `音色克隆 · ${secs}s` }];
  n.history = Array.isArray(n.history) ? n.history : [];
  n.history.push({
    url, prompt: prompt || '', seed, ts: Date.now(),
    name: `语音 v${n.history.length + 1}`,
    model: voiceToolName(), ref, runMs
  });
  n.runStatus = 'succeeded';
  n.lastRunSecs = secs;

  if (!Array.isArray(state.canvas.logs)) state.canvas.logs = [];
  state.canvas.logs.unshift({
    status: 'success', createdAt: Date.now(), prompt: prompt || '',
    model: voiceToolName(), seed, outputs: [url],
    refs: ref ? [ref] : [], runMs,
    nodeType: 'voice', unit: nodeTitle(n)
  });
  state.canvas.logs = state.canvas.logs.slice(0, 500);
  return { url, secs };
}

async function runVoice(n) {
  if (state.running[n.id]) return toast('这条语音正在生成中');
  const prompt = String(promptOf(n) || '').trim();
  if (!prompt) return toast('先写要念的台词', true);
  const up = upstreamMedia(n.id);
  const ref = up.audios[0];
  if (!ref) return toast('先把一条参考音色（3-15 秒）连到这个节点', true);

  n.runError = '';
  n.runStatus = 'running';
  setRunning(n.id, true);
  const startedAt = Date.now();
  try {
    const comfyName = await uploadToComfy(ref.url, n);
    const dur = await audioDurationOf(ref.url);
    const end = dur > 0.5 ? fmtClock(Math.min(6, Math.max(1, Math.round(dur)))) : '0:06';
    // seed 上限跟着工具走（音色克隆是 int32，超了 ComfyUI 直接 400）
    const seed = Math.floor(Math.random() * (VOICE_SEED_MAX || 2147483647));
    /* 节点号与固定参数都在目录的 request 里（1.audio / 2.end_time / 4.seed …），
       前端只递「参考音色的文件名 + 要念的台词 + 种子 + 裁剪终点」。
       裁剪长度用契约声明的参数名递（c_ref_seconds → 2.end_time）；
       不递裸 end_time，那个名字没有落点，算出来也会被静默丢掉。 */
    const plan = await jsonFetch('/api/canvas/resources/compose', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        class: 'audio', tool: n.workflow || VOICE_TPL, node: n,
        /* ref_convert：H3 转换开关（工具栏）。开着服务端把 {{Mixed 1}} 写成 <Picture 1>，关着原文不动 */
        ref_convert: refConvertOn(),
        values: { source: comfyName, c_ref_seconds: end, prompt, seed }
      })
    });
    const res = plan || {};
    if (res.missing && res.missing.length) {
      throw new Error('缺少参数：' + res.missing.join('、'));
    }
    if (!res.body) throw new Error('没有组装出请求（工具声明可能不完整）');
    const body = res.body;
    body.client_id = CLIENT_ID;
    body.prompt = promptForEngine(prompt);
    /* 语义名回执：补丁层改写请求时优先用它，不按节点号猜（口径同 buildImageBody） */
    body.filled = res.filled || {};
    /* 与视频/图片同口径：带节点号，补丁层才能把这条请求换成接入的音频模型 */
    body.snapshot = { canvas_id: CANVAS_ID, node_id: n.id, label: nodeTitle(n), seed };
    body.channel_id = channelOf(n);
    const task = await jsonFetch('/api/canvas-comfy-tasks', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    addPending(n.id, task.task_id, { prompt, seed });
    const result = await waitTask(task.task_id, p => {
      const st = state.running[n.id];
      if (st) { st.progress = p; paintPanelRun(n.id); updateRunBadge(n.id); }
    });
    const { secs } = applyVoiceResult(n, result, startedAt, seed, prompt, ref.url);
    toast(`语音生成完成 · ${secs}s`);
  } catch (err) {
    n.runStatus = 'failed';
    n.runError = err.message;
    toast('语音生成失败：' + err.message, true);
  } finally {
    clearPending(n.id);
    setRunning(n.id, false);
    render(); scheduleSave();
    if (state.panelId === n.id) renderPanel();
  }
}

async function runVideo(n) {
  if (state.running[n.id]) return toast('这一段正在生成中');
  const seg = segOf(n, true);
  const prompt = String(seg.prompt || '').trim();
  if (!prompt) return toast('提示词是空的，先写这一镜要发生什么', true);

  const up = upstreamMedia(n.id);
  const over = overRefLimit(up);
  if (over.length) return toast(`参考素材超出 H3 上限：${over.join('，')}`, true);
  // 删过参考之后提示词里可能留着 <Picture 99> 这类悬空编号，先拦住别白跑一次
  const refIssue = h3RefIssue(n, prompt);
  if (refIssue && refIssue.hard) {
    const el = $('#promptBox');
    if (el) { el.focus(); el.classList.add('h3-flash'); setTimeout(() => el.classList.remove('h3-flash'), 900); }
    return toast(`提示词里的 ${refIssue.text}，改完再跑`, true);
  }

  const wf = n.workflow || VIDEO_TPL;
  const aspect = ASPECT_LABEL[aspectOf(n)] || ASPECT_LABEL[ASPECTS[0]] || '';
  const bounds = Array.isArray(DURATION_UI.clamp) ? DURATION_UI.clamp : [1, 60];
  const duration = clamp(Number(seg.duration || n.duration || DURATION_UI.default || 5), bounds[0], bounds[1]);
  const megapixels = Number(seg.megapixels || n.megapixels || MP_DEFAULT) || MP_DEFAULT;

  n.runError = '';
  setRunning(n.id, true);
  const started = Date.now();
  try {
    const seed = Math.floor(Math.random() * (VIDEO_SEED_MAX || 4294967295));
    /* 参考素材先传进 ComfyUI 换成文件名，再交给服务端按目录声明组装：
     * 哪张图进 136 的哪个槽、第一条音频是不是当 drive_audio、拆帧节点用几号，
     * 全在 gen_catalog 的 request 里。这里不再出现 136 / 9000 / 9040 这些节点号。 */
    const refs = { images: [], videos: [], audios: [] };
    for (const item of up.images) refs.images.push(await uploadToComfy(item.url, n));
    for (const item of up.videos) refs.videos.push(await uploadToComfy(item.url, n));
    for (const item of up.audios) refs.audios.push(await uploadToComfy(item.url, n));
    const plan = await jsonFetch('/api/canvas/resources/compose', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        class: 'video', tool: wf, node: n,
        ref_convert: refConvertOn(),
        values: { prompt: withStyle(n, prompt), aspect_ratio: aspect, duration, megapixels, seed }, refs
      })
    });
    const res = plan || {};
    if (res.missing && res.missing.length) {
      throw new Error(`这个模板缺少参数：${res.missing.join('、')}`);
    }
    if (!res.body) throw new Error('没有组装出请求（工具声明可能不完整）');
    const body = res.body;
    body.client_id = CLIENT_ID;
    body.prompt = promptForEngine(prompt);
    /* 语义名回执：补丁层改写请求时优先用它，不按节点号猜（口径同 buildImageBody） */
    body.filled = res.filled || {};
    /* 接了外部/自定义模型的节点：把**已上传的 ComfyUI 文件名**原样随 body 带走。
     * 为什么不能只靠 compose 的 params：画布模板的 136 号是 AudioConditioning，
     * 只有 ref_images / drive_audio，没有 ref_audios 槽，补丁层从 params 反推时
     * 只能拿到参考图、拿不到驱动音频 —— 口型会对着模板自带示例音频跑。
     * 只对接入的外部/自定义模型生效（builtin/* 的内置模板一个字都不改）：内置
     * 模板的 drive_audio 是模板里已有的连线，多塞一份文件名反而可能顶掉它。 */
    if (n.customModel && String(n.customModel.id || '').indexOf('builtin/') !== 0) {
      body.refs = refs;
    }
    /* snapshot 字段是给后端落「跑片快照」用的：谁、哪一段、哪一版。后端会连同
     * 最终 workflow 副本与素材指纹一起存下来，之后可以按字节原样重跑。 */
    body.snapshot = {
      canvas_id: CANVAS_ID,
      node_id: n.id,
      segment_id: seg.id,
      label: `${n.id}${n.title ? ' · ' + String(n.title).slice(0, 40) : ''}`,
      seed
    };
    /* 静音出片（显式开关）：节点开了 muteAudio 就补顶层字段，由后端在组图收尾
     * 摘掉输出节点的 audio 可选输入，出纯画面（画面与不静音完全一致）。 */
    if (n.muteAudio) body.mute_audio = true;
    /* 执行渠道：节点上选了就钉这台（后端展开成 exec_targets），没选跟随全局。
     * 画布旧契约没有 model_id，不带这个字段后端就只能按「执行池随便挑」跑。 */
    body.channel_id = channelOf(n);
    const task = await jsonFetch('/api/canvas-comfy-tasks', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    addPending(n.id, task.task_id, { prompt, seed });
    const result = await waitTask(task.task_id, p => {
      const st = state.running[n.id];
      if (!st) return;
      st.progress = p;
      paintPanelRun(n.id);
      updateRunBadge(n.id);
    });
    applyVideoResult(n, result, started, seed, prompt);
  } catch (err) {
    n.runStatus = 'failed';
    n.runError = err.message;
    toast('生成失败：' + err.message, true);
  } finally {
    clearPending(n.id);
    setRunning(n.id, false);
    render();
    // 出片结果立刻落盘，不等防抖计时器
    state.dirty = true;
    saveNow();
  }
}

/* 任务记录：刷新/关闭页面后还能把已完成的结果接回来 */
function pendingKey() { return 'h3.pending.' + (CANVAS_ID || 'none'); }
function loadPending() {
  try { return JSON.parse(localStorage.getItem(pendingKey()) || '{}'); } catch (e) { return {}; }
}
function addPending(nodeId, taskId, meta) {
  const p = loadPending();
  // 记下提交时的提示词/种子：刷新后接回结果时也能把这一版的提示词写进历史
  p[nodeId] = {
    taskId, startedAt: Date.now(),
    prompt: (meta && typeof meta.prompt === 'string') ? meta.prompt : '',
    seed: meta && Number.isFinite(meta.seed) ? meta.seed : undefined
  };
  try { localStorage.setItem(pendingKey(), JSON.stringify(p)); } catch (e) { }
}
function clearPending(nodeId) {
  const p = loadPending();
  delete p[nodeId];
  try { localStorage.setItem(pendingKey(), JSON.stringify(p)); } catch (e) { }
}

function applyVideoResult(n, result, started, seed, prompt) {
  const seg = segOf(n, true);
  const videos = pickOutputs(result, 'video');
  if (!videos.length) throw new Error('工作流没有返回视频');
  const url = videos[0];
  const prev = Array.isArray(seg.results) ? seg.results.filter(r => r && mediaUrl(r)) : [];
  //旧画布可能只有单条 result：先并进历史，避免第一次出新片时把老版本顶掉
  if (!prev.length && seg.result && mediaUrl(seg.result)) prev.push(seg.result);
  const now = Date.now();
  const next = [];
  videos.forEach((u, i) => {
    const vurl = mediaUrl(u);
    if (!vurl || next.some(r => r.url === vurl) || prev.some(r => mediaUrl(r) === vurl)) return;
    next.push({
      url: vurl, kind: 'video',
      createdAt: now + i,
      duration: Number(seg.duration || n.duration || 0) || 0,
      seed: Number.isFinite(seed) ? seed : (seg.lastSeed ?? seg.seed ?? n.seed ?? ''),
      // 这版出片时用的提示词快照：之后改提示词也不会覆盖历史
      prompt: typeof prompt === 'string' ? prompt : (seg.prompt || '')
    });
  });
  if (Number.isFinite(seed)) seg.lastSeed = seed;
  // 每次出片都进历史，全部保留；同一条视频再次回来（刷新接回）不重复入列
  seg.results = [...next, ...prev];
  // 用户手动选过最终版就保留他的选择，不被新版本顶掉
  if (!seg.finalPicked || !seg.result) seg.result = { url, kind: 'video' };
  n.running = false;
  n.runStatus = 'done';
  n.runError = '';
  const out = downstreamOutput(n.id) || createOutputFor(n);
  out.images = [{
    url: (seg.result && seg.result.url) || url,
    kind: 'video',
    name: `${n.id} · ${seg.duration || n.duration || ''}s`
  }];
  const secs = ((Date.now() - (started || Date.now())) / 1000).toFixed(0);
  seg.lastRunSecs = Number(secs) || 0;   // 下次生成时用来估进度
  toast(`C 段出片完成 · ${secs}s · 共 ${seg.results.length} 个版本`);
  if (state.panelId === n.id) renderPanel();
}

async function resumePendingTasks() {
  const entries = Object.entries(loadPending());
  for (const [nodeId, info] of entries) {
    const n = nodeById(nodeId);
    if (!n || !info || !info.taskId) { clearPending(nodeId); continue; }
    setRunning(nodeId, true);
    try {
      const st = await jsonFetch('/api/canvas-comfy-tasks/' + encodeURIComponent(info.taskId));
      if (st.status === 'failed') throw new Error(st.error || '生成失败');
      const result = st.status === 'succeeded' ? (st.result || {}) : await waitTask(info.taskId, p => {
        const cur = state.running[nodeId];
        if (!cur) return;
        cur.progress = p;
        paintPanelRun(nodeId);
        updateRunBadge(nodeId);
      });
      if (isVoiceGen(n)) applyVoiceResult(n, result, info.startedAt, info.seed, info.prompt);
      else applyVideoResult(n, result, info.startedAt, info.seed, info.prompt);
    } catch (err) {
      const gone = /不存在|404/.test(err.message || '');
      if (!gone) toast('恢复 ' + nodeId + ' 失败：' + err.message, true);
    } finally {
      clearPending(nodeId);
      setRunning(nodeId, false);
      render();
      scheduleSave();
    }
  }
}

/* VOSR2 放大任务持久化：刷新后继续显示进度并接回结果 */
function vosr2PendingKey() { return 'h3.vosr2.' + (CANVAS_ID || 'none'); }
function loadVosr2Pending() {
  try {
    const list = JSON.parse(localStorage.getItem(vosr2PendingKey()) || '[]');
    return Array.isArray(list) ? list : [];
  } catch (e) { return []; }
}
function saveVosr2Pending(list) {
  try { localStorage.setItem(vosr2PendingKey(), JSON.stringify(list)); } catch (e) { }
}
function addVosr2Pending(info) {
  const list = loadVosr2Pending().filter(x => x.taskId !== info.taskId);
  list.push(info);
  saveVosr2Pending(list);
}
function clearVosr2Pending(taskId) {
  saveVosr2Pending(loadVosr2Pending().filter(x => x.taskId !== taskId));
}

function placeVosr2Result(n, result, factor, isVideo) {
  const outUrl = pickOutputs(result, isVideo ? 'video' : 'image')[0];
  if (!outUrl) throw new Error('工作流没有返回结果');
  const out = {
    id: uid(isVideo ? 'vid' : 'img'),
    type: 'image',
    x: Number(n.x || 0) + (Number(n.w) || 430) + 60,
    y: Number(n.y || 0),
    w: isVideo ? 430 : 332,
    h: isVideo ? 242 : 220,
    images: [{ url: outUrl, kind: isVideo ? 'video' : 'image', name: `VOSR2 ×${factor}` }],
    name: `VOSR2 ×${factor}`
  };
  state.nodes.push(out);
  state.connections.push({ id: uid('conn'), from: n.id, to: out.id });
  state.selId = out.id;
  return out;
}

async function resumeVosr2Pending() {
  const list = loadVosr2Pending();
  for (const info of list) {
    const n = nodeById(info.nodeId);
    if (!n) { clearVosr2Pending(info.taskId); continue; }
    const isVideo = info.kind === 'video';
    if (isVideoGen(n)) setRunning(n.id, true);
    try {
      const st = await jsonFetch('/api/canvas-comfy-tasks/' + encodeURIComponent(info.taskId));
      if (st.status === 'failed') throw new Error(st.error || '放大失败');
      const result = st.status === 'succeeded' ? (st.result || {}) : await waitTask(info.taskId);
      placeVosr2Result(n, result, info.scale, isVideo);
      toast(`放大完成（×${info.scale}）`);
    } catch (err) {
      const gone = /不存在|404/.test(err.message || '');
      if (!gone) toast('恢复放大任务失败：' + err.message, true);
    } finally {
      clearVosr2Pending(info.taskId);
      if (isVideoGen(n)) setRunning(n.id, false);
      render();
      scheduleSave();
    }
  }
}

function createOutputFor(gen) {
  const o = {
    id: uid('out'), type: 'output',
    x: Number(gen.x || 0) + 470, y: Number(gen.y || 0),
    w: 430, h: 266, images: [], _pending: []
  };
  state.nodes.push(o);
  state.connections.push({ id: uid('conn'), from: gen.id, to: o.id });
  return o;
}

/* 一次生成的请求体：优先按目录声明组装（/api/canvas/resources/compose），
 * 目录拉不到的离线场景走内置工作流的老分支。
 *
 * 为什么要走服务端：参数落在工作流哪个节点哪个输入，是「这个工具」的属性，
 * 不是画布的属性。以前 4 个 if/else 写在这里，目录里的新工具前端根本不认；
 * 现在前端只递 prompt / 尺寸 / 种子 / 底图，落点由 app/gen_catalog.py 的
 * request 声明决定，服务端组装不出来就如实报 missing，不会静默丢参数。
 */
async function buildImageBody(n, model, ctx) {
  const { prompt, seed, d, editSource, count, refPics } = ctx;
  if (model.fromCatalog) {
    /* 组装用哪个工具，必须和「实际会执行的那个」一致：节点上接了内置/本地导入的
       模型（customModel）时，执行链是补丁层按 customModel 重写的，参数落点也只能
       按它的声明算。旧数据里 imageModel 可能还停在上一套模板（qwen），照它组装会
       把提示词写到 500.value，补丁层按 MOSS 的契约（6.text）翻译时整批丢参数，
       最后跑的是模板默认值（2026-11-22 实测：一个时尚美女 → 老汉、16:9 2K → 1024²）。 */
    const cmId = String((n && n.customModel && n.customModel.id) || '');
    const local = /^(builtin|imported|local)\//.test(cmId);
    const toolId = local ? cmId : (model.catalogId || model.key);
    // 张数是画布的标准量（1/2/4），契约落到哪一号 latent 由服务端决定。
    // 没声明 batch_size 的工具会忽略这个值，行为与改造前完全一致。
    const values = { prompt, seed, width: d.w, height: d.h,
                     batch_size: clamp(Number(count || 1), 1, 4) };
    /* 上游素材全部走 refs 通道，第几张落哪个槽由契约的 request.refs 声明
       （和视频 runVideo 同一条路，那边从一开始就是全送）。以前这里只送
       values.source 一张，模板里另外几个图片槽（431/447）就永远留着模板自带
       样图：用户明明连了脸源图，提示词里的 <image2> 指的却是一张样图，
       「人物替换怎么都不生效」（2026-11-29 实测）。这里不认模型名、不数张数：
       模板声明几个槽就铺几个，只连一张时剩下的槽连同加载链一起摘掉。 */
    const pics = Array.isArray(refPics) ? refPics.filter(Boolean) : [];
    let refs = null;
    if (pics.length) {
      refs = { images: await Promise.all(pics.map(url => uploadToComfy(url, n))) };
    } else if (needsSourceOf(model)) {
      // 没有上游素材：节点自己上传过 / 有最终版的，仍按底图送（单图编辑的老路径）
      if (!editSource) throw new Error(`${model.label} 需要一张底图（先连线或上传）`);
      values.source = await uploadToComfy(editSource, n);
    }
    const compose = { class: 'image', tool: toolId, node: n,
                      ref_convert: refConvertOn(), values };
    if (refs) compose.refs = refs;
    const out = await jsonFetch('/api/canvas/resources/compose', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(compose)
    });
    const res = out || {};
    if (res.missing && res.missing.length) {
      throw new Error(`${model.label} 缺少参数：${res.missing.join('、')}`);
    }
    if (!res.body) throw new Error(`${model.label} 没有组装出请求（工具声明可能不完整）`);
    res.body.client_id = CLIENT_ID;
    /* 把「语义名 → 真正填进去的值」随 body 带走（filled 是服务端组装时的回执）。
     * 补丁层（接了「接入模型」时把请求改写成 /api/gen/tasks）以前只能按节点号
     * 猜提示词/尺寸，猜不到就整批丢参数——MOSS 的提示词在 6.text、尺寸在 8，
     * 不在它的名单里，结果「一个时尚美女」跑成了模板默认的老汉、16:9 2K 跑成
     * 1024×1024（2026-11-22 实测）。有 filled 就不再猜节点号。 */
    res.body.filled = res.filled || {};
    /* 执行渠道：与视频/语音同口径（节点没选 = 跟随全局默认渠道） */
    res.body.channel_id = channelOf(n);
    return res.body;
  }
  throw new Error('生成目录不可用：拉不到图片工具清单，先在服务端 /api/canvas/resources/tools 看错误');
}

/* 画面风格：只影响「发出去的那一段」，不改提示词框里的正文。
   组件没加载（测试页、老页面）就原样返回，行为与之前一个字节都不差。 */
function withStyle(n, text) {
  try {
    return window.__styleKit ? window.__styleKit.wrap(n, text) : text;
  } catch (e) {
    return text;
  }
}

async function runImage(n) {
  if (state.running[n.id]) return toast('正在生成中');
  const prompt = promptOf(n).trim();
  if (!prompt) return toast('提示词是空的', true);
  /* 引用了第 N 份素材、节点上却没有第 N 份 —— 发下去只会拿错图或者直接报错。
   * 与视频段同口径拦截；只在「确实接了素材」时拦，避免把故意先写编号的空节点挡住。 */
  const up0 = upstreamMedia(n.id);
  const refIssue0 = h3RefIssue(n, prompt);
  if (refIssue0 && refIssue0.hard && (up0.images.length || up0.videos.length || up0.audios.length)) {
    const el = $('#promptBox');
    if (el) { el.focus(); el.classList.add('h3-flash'); setTimeout(() => el.classList.remove('h3-flash'), 900); }
    return toast(`提示词里的 ${refIssue0.text}，改完再跑`, true);
  }
  let d = imgDims(aspectOf(n), imgLongOf(n));
  const count = clamp(Number(n.imgCount || 1), 1, 4);
  n.runError = '';
  /* 节点上存的模型 id 目录里没有（下架 / 改过 id / 老画布）时不许换一个跑：
   * 产物会带着错的 modelKey，界面与结果对不上。如实报，让用户自己选一个存在的。 */
  const model = imageModelOf(n);
  if (model.missing) {
    n.runError = `目录里没有「${model.key}」，换一个模型再跑`;
    toast(n.runError, true);
    return;
  }
  setRunning(n.id, true);
  /* 工作流契约认 batch_size 时，张数一次交给它（真张数、真分辨率一次出齐）；
   * 不认的老模板保持「循环 N 次、每次 1 张」，别因为前端改造反而少出图。 */
  const batchInWorkflow = !!model.batchSupported;
  const runs = batchInWorkflow ? 1 : count;
  const startedAt = Date.now();
  const seeds = [];
  try {
    // 编辑模式需要一张底图：优先上游参考，其次节点自己当前的「最终版」
    let editSource = '';
    /* 上游图片顺序 = 提示词里的 P1..Pn（面板缩略图编号同序），整体交给 refs 通道，
       前端不再截成一张：截断的那一下就是「多图编辑永远只有第一张生效」的根因。 */
    const refPics = up0.images.map(item => item.url);
    if (needsSourceOf(model)) {
      const own = finalImageUrl(n);
      editSource = refPics[0] || own || '';
      if (!editSource) throw new Error(`${model.label} 需要一张底图（先连线或上传）`);
      /* 「保持原图比例」/「清晰度原图」：量底图真实像素，比例取底图宽高比
         （比例选了具体画幅就按那个画幅），长边取底图本身（清晰度选了档位就按档位）。
         仍走 445 latent 那条通道（426 on_true），契约/工作流不动；量不到尺寸
         就回退到 imgDims 的兜底并提示，不让 NaN 传下去。 */
      const arNow = aspectOf(n), longNow = imgLongOf(n);
      if (arNow === '原图' || !longNow) {
        const size = await fetchImageSize(editSource);
        if (size && size.w && size.h) {
          let r = size.w / size.h;
          if (arNow !== '原图') {
            const [rw, rh] = String(arNow).split(':').map(Number);
            if (rw && rh) r = rw / rh;
          }
          const L = longNow > 0 ? longNow : Math.min(Math.max(size.w, size.h), 4096);
          d = fitDims(r, L);
        } else {
          toast('量不到底图尺寸，已按默认尺寸出图', true);
        }
      }
    }
    for (let i = 0; i < runs; i++) {
      // 所有图片模型都走 params 通道（旧的 Z-Image 专用分支已移除）
      /* seed 必须在循环体作用域声明：下面的 body.snapshot 要用它把节点号/种子
       * 带给补丁层（接了「接入模型」时据此改写成 /api/gen/tasks）。此前它写在
       * 内层 `{}` 里，snapshot 引用时抛 ReferenceError「seed is not defined」，
       * 画布上所有图片节点一点生成就失败。 */
      const seed = Math.floor(Math.random() * (VIDEO_SEED_MAX || 4294967295));
      seeds.push(seed);
      const body = await buildImageBody(n, model,
        { prompt: withStyle(n, prompt), seed, d, editSource, refPics,
          count: batchInWorkflow ? count : 1 });
      /* 节点号给补丁层认人：接了「接入模型」就靠它把请求改写成 /api/gen/tasks，
         不接时 snapshot 只是落一份跑片快照，与原行为一致 */
      body.snapshot = {
        canvas_id: CANVAS_ID, node_id: n.id, label: nodeTitle(n), seed
      };
      const task = await jsonFetch('/api/canvas-comfy-tasks', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      });
      const result = await waitTask(task.task_id);
      let imgs = pickOutputs(result, 'image');
      if (!imgs.length) throw new Error('没有返回图片');
      // 一次批量只收用户要的张数：工作流多挂了并行保存路也不该把版本池撑爆
      if (batchInWorkflow) imgs = imgs.slice(0, count);
      /* 出图就是成品，链路里没有任何「再放大一遍」的步骤（2026-11-29 用户：
         「去掉默认放大开关，一律不自己放大」）。要放大走右键「放大图片…」，
         那是用户当场看着图点的，同一条 builtin/upscale-vosr2-seedvr2。
         历史：2026-11-28 从「文生图默认开」改成「节点显式开」；今天连开关一起撤掉——
         旧画布上残留的 upscale 字段照旧被忽略（不迁移、不改用户数据），
         否则接一张放大过的底图当输入，每轮都再 ×2，编辑端顶到 4096 上限、成片 8192。 */
      n.images = Array.isArray(n.images) ? n.images : [];
      n.history = Array.isArray(n.history) ? n.history : [];
      const ts = Date.now();
      imgs.forEach((u, idx) => {
        const seed = seeds[idx] ?? seeds[seeds.length - 1] ?? '';
        const nm = `${model.label} · ${d.w}×${d.h}`;
        // 版本池：旧版一张都不删，新的一版往后追加（卡片显示「最终版」，历史里都在）
        n.images.push({
          url: u, kind: 'image', name: nm, ts, prompt,
          model: model.label, modelKey: model.key, seed, origin: 'gen'
        });
        // 图片历史：每次出图都留一份 url + 提示词，便于回看与复用
        n.history.push({ url: u, prompt, model: model.label, modelKey: model.key, seed, ts });
      });
      delete n.url;
      // 新版本默认当最终版；手动钉过最终版就不被顶掉
      if (!n.finalPicked) n.finalUrl = imgs[imgs.length - 1];
      state.imgIndex[n.id] = n.images.length - 1;
      // 同步写画布操作日志，让「操作日志」也能按图 + 提示词 review
      if (!Array.isArray(state.canvas.logs)) state.canvas.logs = [];
      state.canvas.logs.unshift({
        status: 'success',
        createdAt: ts,
        prompt,
        model: model.label,
        seed: seeds[0] ?? '',
        outputs: imgs.slice(),
        // 日志里的参考素材：上游连了几张就是几张（不再只记第一张）
        refs: refPics.length ? refPics.slice() : (editSource ? [editSource] : []),
        runMs: ts - startedAt,
        nodeType: 'image',
        unit: '图片'
      });
      state.canvas.logs = state.canvas.logs.slice(0, 500);
    }
    const versN = imageVersions(n).length;
    toast(`${isEditModel(model) ? '图片编辑完成' : '图片生成完成'} · 共 ${versN} 版`
      + (n.finalPicked ? '（最终版仍是你指定的那张，想换点角标）' : ''));
  } catch (err) {
    toast('生成失败：' + err.message, true);
  } finally {
    setRunning(n.id, false);
    render();
    // 面板开着就别让它停在旧内容：新版本要立刻出现在「生成历史」里
    if (state.panelId === n.id) renderPanel();
    scheduleSave();
  }
}

/* -------------------------------- 新建节点 ------------------------------- */
function boardCenter() {
  const b = boardRect();
  return screenToWorld(b.left + b.width / 2, b.top + b.height / 2);
}

function nextClipNo() {
  let max = 0;
  state.nodes.forEach(n => {
    const m = String(n.id || '').match(/C(\d{1,2})/i);
    if (m) max = Math.max(max, Number(m[1]));
  });
  return String(max + 1).padStart(2, '0');
}

/* 音频节点沿用 tts-NN 的编号：粘贴出来的节点也要能和新建的排在一起 */
function nextVoiceId() {
  let max = 0;
  state.nodes.forEach(n => {
    const m = String(n.id || '').match(/^tts-(\d+)$/);
    if (m) max = Math.max(max, Number(m[1]));
  });
  return 'tts-' + String(max + 1).padStart(2, '0');
}

/* 新分镜沿用画布已有集数；没有集数标识就保持原样 */
function currentEpisode() {
  const eps = state.nodes.map(n => Number(n.episode || 0)).filter(v => v > 0);
  return eps.length ? Math.max(...eps) : 0;
}

function nextVideoId() {
  const h3max = state.nodes.reduce((m, n) => {
    const hit = String(n.id || '').match(/H3[-_]?(\d{1,3})/i);
    return hit ? Math.max(m, Number(hit[1])) : m;
  }, 0);
  if (h3max) return 'H3-' + String(h3max + 1).padStart(3, '0');
  return 'H3-C' + nextClipNo();
}

function addVideoNode() {
  const c = boardCenter();
  addVideoNodeAt(c.x, c.y);
}

function addVideoNodeAt(wx, wy) {
  const ep = currentEpisode();
  const n = {
    id: nextVideoId(), type: 'minimax',
    x: Math.round(wx - 215), y: Math.round(wy - 133),
    w: 430, h: 266,
    nodeKind: 'gen',   // 由提示词驱动的生成节点
    minimaxEngine: 'comfyui',
    workflow: VIDEO_TPL,
    duration: 5, aspectRatio: '16:9', megapixels: 0.7,
    selectedSegmentId: '', playhead: 0,
    segments: [], materials: [], inputs: [], running: false,
    ...(ep > 0 ? { episode: ep } : {})
  };
  n.segments = [{
    id: uid('seg'), start: 0, duration: 5, prompt: '', aspectRatio: '16:9', megapixels: 0.7,
    refs: [], result: null, results: [], trimIn: 0, trimOut: 5
  }];
  n.selectedSegmentId = n.segments[0].id;
  state.nodes.push(n);
  state.selId = n.id;
  render(); scheduleSave(); openPanel(n.id);
  return n;
}

function addImageNode() { $('#fileImage').click(); }
function addAudioNode() { $('#fileAudio').click(); }

/* 图片生成 / 图片编辑节点：都是本地 ComfyUI 工作流，生成前不需要先上传素材 */
function addImageGenNodeAt(wx, wy, modelKey) {
  /* 传了 id 就按它建（目录里没有也照原样存，卡片会照实报缺），不传才用默认 */
  const model = pickImageModel(modelKey);
  const n = {
    id: uid(isEditModel(model) ? 'edit' : 'img'),
    type: 'image',
    x: Math.round(wx - 166), y: Math.round(wy - 122),
    w: 332, h: 244,
    nodeKind: 'gen',
    images: [], prompt: '',
    imageModel: model.key,
    /* 图片编辑默认「保持原图比例 + 原图分辨率」：编辑是按底图改，画幅和清晰度
       都跟着底图走才不裁切、不降质（2026-11-28 用户口径）。文生图没有底图，
       仍用 16:9 / 1024。用户显式选过的节点不受影响。 */
    aspectRatio: isEditModel(model) ? '原图' : '16:9',
    imgLong: isEditModel(model) ? 0 : 1024, imgCount: 1
  };
  state.nodes.push(n);
  state.selId = n.id;
  render(); scheduleSave(); openPanel(n.id);
  return n;
}
function addImageGenNode() {
  const c = boardCenter();
  return addImageGenNodeAt(c.x, c.y, 'krea2');
}
function addImageEditNode() {
  const c = boardCenter();
  return addImageGenNodeAt(c.x, c.y, 'krea2-edit');
}

/* 音频生成节点：参考一条音色 + 提示词（台词） */
function addVoiceNode() {
  const c = boardCenter();
  return addVoiceNodeAt(c.x, c.y);
}
function addVoiceNodeAt(wx, wy) {
  const node = {
    id: nextVoiceId(),
    type: 'voice',
    x: Math.round(wx - 166), y: Math.round(wy - 122),
    w: 332, h: 168,
    nodeKind: 'gen',
    prompt: '',
    workflow: VOICE_TPL,
    images: [],
    history: [],
    name: ''
  };
  state.nodes.push(node);
  state.selId = node.id;
  render(); scheduleSave(); openPanel(node.id);
  return node;
}

function addPromptNode() {
  const c = boardCenter();
  addPromptNodeAt(c.x, c.y);
}

function addPromptNodeAt(wx, wy) {
  const n = { id: uid('prompt'), type: 'prompt', x: Math.round(wx - 150), y: Math.round(wy - 60), text: '', nodeKind: 'gen' };
  state.nodes.push(n);
  state.selId = n.id;
  render(); scheduleSave(); openPanel(n.id);
  return n;
}

/* ----------------------------- 双击原地新建 ------------------------------ */
let createMenuEl = null;
let createAt = { x: 0, y: 0 };

function openCreateMenu(cx, cy) {
  if (!createMenuEl) {
    createMenuEl = document.createElement('div');
    createMenuEl.className = 'h3-createmenu';
    createMenuEl.hidden = true;
    createMenuEl.innerHTML = '<div class="h3-cm-hint">添加节点</div>'
      + `<button data-new="video">${ICON.video}<span>视频片段</span></button>`
      + `<button data-new="image-gen">${ICON.image}<span>图片生成</span></button>`
      + `<button data-new="image-edit">${ICON.image}<span>图片编辑</span></button>`
      + `<button data-new="prompt">${ICON.text}<span>提示词</span></button>`
      + `<button data-new="audio">${ICON.audio}<span>音频生成</span></button>`
      + `<button data-new="upload">${ICON.plus}<span>上传素材…</span></button>`;
    document.body.appendChild(createMenuEl);
    createMenuEl.addEventListener('click', e => {
      const b = e.target.closest('[data-new]');
      if (!b) return;
      const kind = b.dataset.new;
      const p = createAt;
      closeCreateMenu();
      if (kind === 'video') addVideoNodeAt(p.x, p.y);
      else if (kind === 'image-gen') addImageGenNodeAt(p.x, p.y, 'krea2');
      else if (kind === 'image-edit') addImageGenNodeAt(p.x, p.y, 'qwen21-edit');
      else if (kind === 'prompt') addPromptNodeAt(p.x, p.y);
      else if (kind === 'audio') addVoiceNodeAt(p.x, p.y);
      else { pendingUploadPos = p; addImageNode(); }   // 上传素材：文件选择器，按类型落素材卡
    });
  }
  const w = createWorld(cx, cy);
  createAt = { x: w.x, y: w.y };
  const mw = 190, mh = 260;
  createMenuEl.style.left = clamp(cx, 8, innerWidth - mw - 8) + 'px';
  createMenuEl.style.top = clamp(cy, 8, innerHeight - mh - 8) + 'px';
  createMenuEl.hidden = false;
}
function closeCreateMenu() {
  if (createMenuEl) createMenuEl.hidden = true;
}
function createWorld(cx, cy) {
  return screenToWorld(cx, cy);
}

/* -------------------------------- 预览层 --------------------------------- */
function openLightbox(url, kind) {
  const lb = $('#lightbox'), inner = $('#lbInner');
  inner.innerHTML = kind === 'video'
    ? `<video src="${esc(url)}" controls autoplay loop playsinline></video>`
    : kind === 'audio'
      ? `<audio src="${esc(url)}" controls autoplay></audio>`
      : `<img src="${esc(url)}" alt="">`;
  if (kind === 'image' || kind === undefined) {
    const name = decodeURIComponent(String(url || '').split('?')[0].split('/').pop() || '');
    inner.insertAdjacentHTML('beforeend',
      `<div class="h3-lb-meta"><span>${esc(name)}</span><b data-size-for="${esc(url)}"></b></div>`);
    stampSizes(inner);
  }
  lb.hidden = false;
}
function closeLightbox() {
  $('#lightbox').hidden = true;
  $('#lbInner').innerHTML = '';
}

/* 分镜台有独立的画布管理：只在 kind=h3 的列表里进出 */
function h3ListUrl() {
  const pj = (state.canvas && state.canvas.project) || queryValue('project') || '';
  return '/canvases?kind=h3' + (pj ? '&project=' + encodeURIComponent(pj) : '');
}

/* 每台分镜台一个 URL：独立页 /h3/<id>，套在外壳里则写成 /#h3/<id>，方便定位与分享 */
function canvasUrl(id, project) {
  return '/h3/' + encodeURIComponent(id) + (project ? '?project=' + encodeURIComponent(project) : '');
}
async function duplicateCanvas() {
  if (!CANVAS_ID) return;
  try {
    const data = await jsonFetch('/api/canvases/' + encodeURIComponent(CANVAS_ID) + '/duplicate', { method: 'POST' });
    const nc = data && data.canvas;
    if (!nc || !nc.id) throw new Error('返回数据异常');
    toast(`已复制为「${nc.title}」`);
    try { localStorage.setItem('h3.lastCanvas', nc.id); } catch (e) { }
    setTimeout(() => { location.href = canvasUrl(nc.id, nc.project); }, 500);
  } catch (err) {
    toast('复制失败：' + err.message, true);
  }
}

/* ---------------------- 画布导入导出（标准格式 v1） ---------------------- */
/* 导出文件是一个自描述文档：format/version 固定，canvas 只放元信息，
   nodes / connections 为规范化后的画布数据，assets 汇总所有引用的素材地址。
   导入时同样走一遍规范化，旧版裸画布 JSON 也能读。 */
const CANVAS_DOC_FORMAT = 'infinite-canvas';
const CANVAS_DOC_VERSION = 1;
const CANVAS_DOC_MAX_NODES = 5000;
const CANVAS_DOC_MAX_BYTES = 32 * 1024 * 1024;

const asNum = (v, d) => { const n = Number(v); return Number.isFinite(n) ? n : d; };
const asStr = (v, d = '') => (typeof v === 'string' ? v : (v == null ? d : String(v)));

function normalizeCanvasNode(raw, usedIds) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const node = { ...raw };
  let base = asStr(node.id).trim() || uid('node');
  let id = base, i = 2;
  while (usedIds.has(id)) id = base + '-' + i++;
  usedIds.add(id);
  node.id = id;
  if (typeof node.type !== 'string' || !node.type.trim()) node.type = 'image';
  node.x = asNum(node.x, 0);
  node.y = asNum(node.y, 0);
  node.w = Math.max(60, asNum(node.w, 332));
  node.h = Math.max(50, asNum(node.h, 244));
  if (!Array.isArray(node.images)) node.images = [];
  if (Array.isArray(node.history)) node.history = node.history.filter(h => h && typeof h === 'object');
  if (Array.isArray(node.segments)) {
    node.segments = node.segments.filter(s => s && typeof s === 'object');
    node.segments.forEach(s => { if (!Array.isArray(s.results)) s.results = []; });
  }
  return node;
}

function normalizeCanvasConnections(raw, ids) {
  const out = [];
  const seen = new Set();
  const usedIds = new Set();
  (Array.isArray(raw) ? raw : []).forEach((c, i) => {
    if (!c || typeof c !== 'object') return;
    const from = asStr(c.from), to = asStr(c.to);
    if (!ids.has(from) || !ids.has(to) || from === to) return;
    const key = from + '>' + to;
    if (seen.has(key)) return;
    let id = asStr(c.id).trim();
    if (!id || usedIds.has(id)) id = 'conn_' + (i + 1);
    while (usedIds.has(id)) id += '_';
    usedIds.add(id);
    seen.add(key);
    out.push({ ...c, id, from, to });
  });
  return out;
}

function normalizeCanvasViewport(raw) {
  const v = raw && typeof raw === 'object' ? raw : {};
  return { x: asNum(v.x, 90), y: asNum(v.y, 90), s: clamp(asNum(v.s, 1), 0.1, 4) };
}

/* 汇总节点里引用的素材地址，导出后能一眼看出这份文档依赖哪些文件 */
function collectCanvasAssets(nodes) {
  const map = new Map();
  const add = (url, kind, name) => {
    const u = String(url || '').trim();
    if (!u || /^data:/i.test(u)) return;
    if (!map.has(u)) map.set(u, { url: u, kind: kind || guessKind(u), name: String(name || '') });
  };
  (nodes || []).forEach(n => {
    (n.images || []).forEach(m => { if (m && typeof m === 'object') add(mediaUrl(m), m.kind, m.name); });
    (n.history || []).forEach(m => { if (m && typeof m === 'object') add(m.url, m.kind, m.name); });
    (n.segments || []).forEach(s => {
      const list = Array.isArray(s.results) ? s.results.slice() : [];
      if (s.result) list.unshift(s.result);
      list.forEach(r => { if (r && typeof r === 'object') add(r.url || r.path, r.kind, r.name); });
    });
  });
  return [...map.values()];
}

function buildCanvasDocument() {
  const usedIds = new Set();
  const nodes = [];
  (Array.isArray(state.nodes) ? state.nodes : []).forEach(n => {
    const item = normalizeCanvasNode(n, usedIds);
    if (item) nodes.push(item);
  });
  const ids = new Set(nodes.map(n => n.id));
  const canvas = state.canvas || {};
  return {
    format: CANVAS_DOC_FORMAT,
    version: CANVAS_DOC_VERSION,
    kind: 'h3',
    exported_at: new Date().toISOString(),
    generator: { app: 'yunhai-canvas', surface: 'h3' },
    canvas: {
      title: String(state.title || canvas.title || '未命名画布').trim() || '未命名画布',
      icon: String(canvas.icon || '🎬'),
      viewport: normalizeCanvasViewport(state.view),
      settings: (canvas.settings && typeof canvas.settings === 'object') ? canvas.settings : {}
    },
    nodes,
    connections: normalizeCanvasConnections(state.connections, ids),
    assets: collectCanvasAssets(nodes)
  };
}

function canvasExportName(title) {
  const base = String(title || 'canvas').trim()
    .replace(/[\\/:*?"<>|\s]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 60) || 'canvas';
  const d = new Date();
  const p = n => String(n).padStart(2, '0');
  return `${base}-${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}.canvas.json`;
}

function exportCanvasFile() {
  try {
    const doc = buildCanvasDocument();
    const blob = new Blob([JSON.stringify(doc, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = canvasExportName(doc.canvas.title);
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
    toast(`已导出 ${doc.nodes.length} 个节点 · ${doc.connections.length} 条连线`);
  } catch (err) {
    toast('导出失败：' + err.message, true);
  }
}

/* 读取并规范化导入文件；不依赖导入文件里可能被改坏的坐标/连线 */
function parseCanvasDocument(raw) {
  let src = raw;
  // 兼容后端原始画布：{ canvas: { nodes, connections, ... } }
  if (src && typeof src === 'object' && !Array.isArray(src)
    && src.canvas && typeof src.canvas === 'object' && Array.isArray(src.canvas.nodes)) {
    src = src.canvas;
  }
  if (!src || typeof src !== 'object' || Array.isArray(src)) throw new Error('不是有效的画布 JSON');
  if (src.format && src.format !== CANVAS_DOC_FORMAT) throw new Error(`不支持的格式：${src.format}`);
  if (src.format && asNum(src.version, 0) > CANVAS_DOC_VERSION) {
    throw new Error(`文件版本 ${src.version} 高于当前支持的 v${CANVAS_DOC_VERSION}`);
  }
  const rawNodes = Array.isArray(src.nodes) ? src.nodes : null;
  if (!rawNodes) throw new Error('缺少 nodes 数组');
  if (rawNodes.length > CANVAS_DOC_MAX_NODES) throw new Error(`节点过多（${rawNodes.length} > ${CANVAS_DOC_MAX_NODES}）`);

  const usedIds = new Set();
  const nodes = rawNodes.map(n => normalizeCanvasNode(n, usedIds)).filter(Boolean);
  if (!nodes.length) throw new Error('文件里没有可导入的节点');

  const ids = new Set(nodes.map(n => n.id));
  const meta = (src.canvas && typeof src.canvas === 'object') ? src.canvas : {};
  const title = String(meta.title || src.title || '导入的画布').trim() || '导入的画布';
  const icon = String(meta.icon || src.icon || '🎬');
  return {
    title: title.slice(0, 60),
    icon,
    viewport: normalizeCanvasViewport(meta.viewport || src.viewport),
    settings: (meta.settings && typeof meta.settings === 'object') ? meta.settings : {},
    nodes,
    connections: normalizeCanvasConnections(src.connections, ids)
  };
}

async function importCanvasFile(file) {
  if (!file) return;
  if (file.size > CANVAS_DOC_MAX_BYTES) return toast('文件太大（>32MB），不像画布 JSON', true);
  let doc;
  try {
    const text = await file.text();
    doc = parseCanvasDocument(JSON.parse(text));
  } catch (err) {
    toast('导入失败：' + (err instanceof SyntaxError ? 'JSON 解析失败，文件可能损坏' : err.message), true);
    return;
  }
  /* 站内确认框（基线偏移 #4）：导入是「新建一块画布」的不可逆动作，说明里把节点数与
     连线数讲清楚；补丁层未加载时退回原生 confirm。 */
  const okImport = window.siteConfirm
    ? await window.siteConfirm({
      title: '导入画布',
      message: `导入「${doc.title}」？`,
      note: `将新建一块画布（${doc.nodes.length} 个节点 · ${doc.connections.length} 条连线），不会覆盖当前画布。`,
      okText: '导入'
    })
    : confirm(`导入「${doc.title}」？\n将新建一块画布（${doc.nodes.length} 个节点 · ${doc.connections.length} 条连线），不会覆盖当前画布。`);
  if (!okImport) return;
  const project = (state.canvas && state.canvas.project) || queryValue('project') || undefined;
  try {
    const created = await jsonFetch('/api/canvases', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: doc.title, icon: doc.icon, kind: 'h3', project })
    });
    const nc = created && created.canvas;
    if (!nc || !nc.id) throw new Error('创建画布失败');
    await jsonFetch('/api/canvases/' + encodeURIComponent(nc.id), {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        title: doc.title,
        icon: doc.icon,
        nodes: doc.nodes,
        connections: doc.connections,
        viewport: doc.viewport,
        logs: [],
        settings: doc.settings,
        client_id: CLIENT_ID,
        base_updated_at: 0
      })
    });
    try { localStorage.setItem('h3.lastCanvas', nc.id); } catch (e) { }
    toast(`已导入 ${doc.nodes.length} 个节点，正在打开…`);
    setTimeout(() => { location.href = canvasUrl(nc.id, nc.project || project || ''); }, 500);
  } catch (err) {
    toast('导入失败：' + err.message, true);
  }
}
function syncRoute() {
  const id = CANVAS_ID || '';
  const hash = '#h3' + (id ? '/' + encodeURIComponent(id) : '');
  try {
    const top = window.top;
    if (top && top !== window && top.location.origin === location.origin) {
      top.history.replaceState(null, '', '/' + hash);
      return;
    }
  } catch (e) { }
  try { history.replaceState(null, '', '/h3/' + encodeURIComponent(id)); } catch (e) { }
}
/* 回到画布管理时把外壳地址退回 #h3（不再指向某一台画布） */
function clearRouteHash() {
  try {
    const top = window.top;
    if (top && top !== window && top.location.origin === location.origin) {
      top.history.replaceState(null, '', '/#h3');
    }
  } catch (e) { }
}

/* --------------------------------- 启动 ---------------------------------- */
async function boot() {
  bindBoard();
  bindPanel();
  refreshClipPresence();   // 别的窗口刚复制过：菜单里的「粘贴节点」要能点

  /* 导入画布：选 JSON 后新建一块画布，不动当前画布 */
  const importInput = $('#importCanvasFile');
  if (importInput) {
    importInput.addEventListener('change', e => {
      const file = e.target.files && e.target.files[0];
      e.target.value = '';
      importCanvasFile(file);
    });
  }

  /* 左侧菜单：折叠状态记忆 */
  const SIDE_KEY = 'h3.sideMin';
  try { if (localStorage.getItem(SIDE_KEY) === '1') $('#h3app').classList.add('side-min'); } catch (e) {}
  $('#sideToggle').onclick = () => {
    const app = $('#h3app');
    app.classList.toggle('side-min');
    try { localStorage.setItem(SIDE_KEY, app.classList.contains('side-min') ? '1' : '0'); } catch (e) {}
    setTimeout(() => { invalidateBoardRect(); placePanel(); }, 210);
  };

  $('#btnBack').onclick = () => location.href = h3ListUrl();
  $('#btnZoomIn').onclick = () => zoomAt(innerWidth / 2, innerHeight / 2, 1.15);
  $('#btnZoomOut').onclick = () => zoomAt(innerWidth / 2, innerHeight / 2, 0.87);
  $('#btnHelp').onclick = () => $('#helpModal').hidden = false;
  $('#helpClose').onclick = () => $('#helpModal').hidden = true;
  $('#helpModal').addEventListener('click', e => { if (e.target.id === 'helpModal') $('#helpModal').hidden = true; });
  $('#lightbox').addEventListener('click', closeLightbox);

  $('#canvasTitle').addEventListener('input', e => { state.title = e.target.value; scheduleSave(); });

  $('#moreMenu').parentElement.querySelector('[data-act="more"]').onclick = () => $('#moreMenu').classList.toggle('open');
  document.addEventListener('click', e => {
    // 拖线松手会紧跟着触发一次 click，别把刚弹出的新建菜单立刻关掉
    const justOpened = ctxEl && Date.now() - (ctxEl._openedAt || 0) < 350;
    if (!justOpened && !e.target.closest('.h3-ctx')) closeContextMenu();
    /* 点右键菜单里的「添加节点」时，click 会从 ctx 按钮冒泡到这里，而 createmenu
       刚在 ctx 的 handler 里被 openCreateMenu 弹出——不加 .h3-ctx 排除的话，
       弹出的同一瞬间就被这里关掉（实测：cmHidden 同步读即 true）。 */
    if (!e.target.closest('.h3-createmenu') && !e.target.closest('.h3-ctx') && !e.target.closest('#board')) closeCreateMenu();
    if (!e.target.closest('.h3-more')) $('#moreMenu').classList.remove('open');
    if (!e.target.closest('.h3-fab')) $('#fabMenu').classList.remove('open');
    if (!e.target.closest('#popover') && !e.target.closest('#paramPill')) $('#popover').hidden = true;
  });

  document.addEventListener('click', e => {
    const clip = e.target.closest('[data-clip]');
    if (clip) { selectClip(clip.dataset.clip); return; }
  });

  document.addEventListener('click', e => {
    const chip = e.target.closest('[data-side]');
    if (chip) { setSideFilter(chip.dataset.side); return; }
  });

  document.addEventListener('click', e => {
    const btn = e.target.closest('[data-act]');
    if (!btn) return;
    const act = btn.dataset.act;
    if (act === 'add-image') addImageNode();
    if (act === 'add-audio') addAudioNode();
    if (act === 'add-video') addVideoNode();
    if (act === 'add-prompt') addPromptNode();
    if (act === 'add-imagegen') addImageGenNode();
    if (act === 'add-imageedit') addImageEditNode();
    if (act === 'add-voice' || act === 'nav-voice') addVoiceNode();
    if (act === 'export-canvas') exportCanvasFile();
    if (act === 'import-canvas') { const el = $('#importCanvasFile'); if (el) el.click(); }
    if (act === 'tidy') {
      const r = btn.getBoundingClientRect();
      openLayoutMenu(r.left, r.bottom + 8);
    }
    if (act === 'fit') fitView();
    if (act === 'save') {
      const box = $('#saveState');
      if (box) { box.textContent = '保存中…'; box.className = 'dirty'; }
      saveNow().then(ok => { if (ok) toast('已保存'); });
    }
    if (act === 'nav-here') {
      const app = $('#h3app');
      app.classList.remove('side-min');
      try { localStorage.setItem('h3.sideMin', '0'); } catch (e) {}
      setTimeout(() => { invalidateBoardRect(); placePanel(); }, 210);
    }
    if (act === 'nav-list') { clearRouteHash(); location.href = h3ListUrl(); }
    if (act === 'nav-image') addImageGenNode();
    if (act === 'nav-edit') addImageEditNode();
    if (act === 'nav-assets') location.href = '/assets-library';
    if (act === 'nav-prompts') location.href = '/assets-library?tab=prompts';
    if (act === 'open-classic') toast('本地版只保留分镜台');
    if (act === 'template') { const n = nodeById(state.panelId); if (n) insertTemplate(n); }
    if (act === 'expand') { runPromptTask(nodeById(state.panelId), 'expand'); }
    if (act === 'adapt') { runPromptTask(nodeById(state.panelId), 'adapt'); }
    if (act === 'duplicate') duplicateCanvas();
    if (act === 'save-version') createCanvasVersion();
    if (act === 'versions') openVerHist();
    if (act === 'reload') location.reload();
    if (act === 'help') $('#helpModal').hidden = false;
    // 「更多」按钮自己也是 data-act，别在它的点击里把刚打开的菜单又关掉
    if (act !== 'more') $('#moreMenu').classList.remove('open');
    $('#fabMenu').classList.remove('open');
  });

  $('#modelPill').onclick = async e => {
    const n = nodeById(state.panelId);
    if (!n) return;
    e.stopPropagation();
    const r = e.currentTarget.getBoundingClientRect();
    // 视频节点：只给通用 H3 工作流（旧 FXN-C01..C18 标段不再上菜单）
    if (isVideoGen(n)) {
      const list = await h3WorkflowList();
      const cur = n.workflow || VIDEO_TPL;
      const items = list.map(w => ({
        label: (w.name === cur ? '✓ ' : '') + w.label,
        title: (w.title ? w.title + ' · ' : '') + w.name,
        onClick: () => {
          n.workflow = w.name;
          renderPanel();
          scheduleSave();
          // 模板之间的差别由目录的 note 说明，不在这里按文件名分支
          toast('视频工作流：' + w.label);
        }
      }));
      if (!list.some(w => w.name === cur)) {
        items.unshift({
          label: '✓ 当前 · ' + shortWorkflowLabel({ name: cur }),
          title: cur + '（旧单元工作流，建议切到通用）',
          onClick: () => { }
        }, { sep: true });
      }
      openContextMenu(r.left, r.bottom + 6, items);
      return;
    }
    if (cardKind(n) !== 'image') return;
    /* 当前模型：目录里没有时 cur 保留节点上存的原 id（不换成清单首项），清单里没有
       一条会带 ✓，所以下面单独补一行把「目录里没有」说出来，别让人以为已经选中了谁。 */
    const pickedCur = pickImageModel(n.imageModel);
    const cur = pickedCur.key || '';
    const head = pickedCur.missing
      ? [{ label: `⚠ 当前 · ${cur}（目录里没有，选一个替换）`, onClick: () => { } }, { sep: true }]
      : [];
    /* 清单来自目录（syncImageTools），这里只标「当前 / 要不要底图 / 能不能跑」，
       不再自己判断模型能力 —— 判断散在两边迟早对不上。 */
    openContextMenu(r.left, r.bottom + 6, head.concat(IMAGE_MODELS.map(m => ({
      label: (m.key === cur ? '✓ ' : '') + m.label
        + (needsSourceOf(m) ? ' · 需底图' : ''),
      title: `${m.workflow} · ${needsSourceOf(m) ? '图生图（需要一张底图）' : '文生图'} · ComfyUI 工作流（执行端在提交时选）`,
      onClick: () => {
        if (n.imageModel !== m.key) {
          // 换模型族后旧的基座 / LoRA 可能不属于新工作流，直接清掉
          delete n.baseModel; delete n.loraName; delete n.loraStrength;
          /* 画幅 + 清晰度都跟着模型族走：编辑默认保持底图比例与原图分辨率，
             文生图默认 16:9 / 1024（2026-11-28 用户口径）。同族内切换不动用户已选的。 */
          const fromEdit = isEditModel(IMAGE_MODELS.find(x => x.key === n.imageModel));
          const toEdit = isEditModel(m);
          if (fromEdit !== toEdit) {
            n.aspectRatio = toEdit ? '原图' : '16:9';
            n.imgLong = toEdit ? 0 : 1024;
          }
        }
        n.imageModel = m.key;
        renderPanel();
        scheduleSave();
        toast((needsSourceOf(m) ? '图片编辑：' : '图片生成：') + m.label);
      }
    }))));
  };

  $('#fabBtn').onclick = e => { e.stopPropagation(); $('#fabMenu').classList.toggle('open'); };

  if (!CANVAS_ID) {
    // 分镜台有独立的画布空间：只挑 kind=h3；一块都没有就自动建一块
    const project = queryValue('project') || '';
    try {
      const remembered = localStorage.getItem('h3.lastCanvas') || '';
      const data = await jsonFetch('/api/canvases?kind=h3');
      const list = Array.isArray(data.canvases) ? data.canvases : (Array.isArray(data) ? data : []);
      const pick = list.find(c => c && c.id === remembered)
        || list.slice().sort((a, b) => Number(b.updated_at || 0) - Number(a.updated_at || 0))[0];
      if (pick && pick.id) {
        location.replace(canvasUrl(pick.id, project));
        return;
      }
      const created = await jsonFetch('/api/canvases', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: '画布', icon: 'clapperboard', kind: 'h3', project: project || undefined })
      });
      const nc = created && created.canvas;
      if (nc && nc.id) {
        location.replace(canvasUrl(nc.id, project));
        return;
      }
    } catch (e) { }
    $('#canvasTitle').value = '缺少画布参数';
    toast('请从画布管理页选择一个画布（?id=）', true);
    return;
  }
  try { localStorage.setItem('h3.lastCanvas', CANVAS_ID); } catch (e) { }

  /* 首帧之前把这些数据准备好：面板档位、默认模板、参考槽上限、图片工具清单。
   * 它们没有本地副本可退，拉不到就明确报错（而不是画出一个空下拉让人以为没模型）。
   *
   * 三个接口互不依赖（loadUiSpec 灌 ASPECTS/MAX_REF，syncImageTools 只填
   * IMAGE_MODELS，loadVideoTools 只填 H3_VIDEO_WORKFLOWS），所以并发发出：
   * 串行时用户要等前一个往返完全结束才开始下一个，实测这一串是打开画布时
   * 除画布 JSON 之外的全部等待。任一失败仍各自 toast，不因为并行而吞掉提示。 */
  await Promise.all([
    loadUiSpec().catch(e => toast('画布规格接口不可用：' + e.message, true)),
    syncImageTools()
      .then(ok => { if (!ok) toast('图片工具清单是空的：看 /api/canvas/resources/tools 的报错', true); })
      .catch(e => toast('取图片工具清单失败：' + e.message, true)),
    loadVideoTools()
  ]);

  try {
    const data = await jsonFetch('/api/canvases/' + encodeURIComponent(CANVAS_ID));
    const c = data.canvas || {};
    state.canvas = c;
    const deduped = dedupeNodeIds(Array.isArray(c.nodes) ? c.nodes : []);
    state.nodes = deduped.nodes;
    state.connections = Array.isArray(c.connections) ? c.connections : [];
    //旧画布：把 n.history 并进版本池、补最终版指针（只跑一次，随画布存盘）
    let migrated = deduped.dropped;   // 重复 ID 合并也要落盘，否则下次打开又冒出来
    if (deduped.dropped) toast(`画布里有 ${deduped.dropped} 个重复节点 ID，已合并`);
    state.nodes.forEach(n => {
      if (migrateNodeKinds(n)) migrated++;
      if (migrateImageVersions(n)) migrated++;
      if (migrateSegmentResults(n)) migrated++;
    });
    if (migrated) scheduleSave();   // 升级结果落盘，避免每次打开都重算
    state.title = c.title || '未命名画布';
    state.baseUpdatedAt = Number(c.updated_at || 0);
    // 从旧版链接打开的画布，自动归入 分镜台（独立画布列表）
    if ((c.kind || 'classic') !== 'h3') {
      jsonFetch('/api/canvases/' + encodeURIComponent(CANVAS_ID) + '/meta', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: 'h3' })
      }).catch(() => { });
    }
    $('#canvasTitle').value = state.title;
    document.title = state.title || '分镜台';
    syncRoute();

    // 首次打开自动整理成紧凑布局
    const tidy = c.settings?.h3Tidy;
    render();
    if (!tidy && state.nodes.length) { tidyLayout(); }
    else { fitView(); }
    resumePendingTasks();
    resumeVosr2Pending();
    landFromAppPage();
  } catch (err) {
    /* 画布 JSON 没拿到：顶栏必须给结论，不能留在「载入中…」让人以为还在转。
     * 这里的 err 现在包含超时（见 jsonFetch），所以「服务半死」也有机会走到这。 */
    showBootFailure(err);
  }
}

/* 载入失败的可见态：顶栏写结果 + 点击整页重试。
 * 不做自动重试——服务半死时自动重试只会刷一串失败，用户反而看不出该修什么。 */
function showBootFailure(err) {
  const meta = $('#canvasMeta');
  const title = $('#canvasTitle');
  const save = $('#saveState');
  const msg = (err && err.message) ? String(err.message) : String(err || '未知错误');
  if (title) title.value = '画布载入失败';
  if (save) save.textContent = '';
  if (meta) {
    meta.textContent = '载入失败 · 点击重试';
    meta.style.cursor = 'pointer';
    meta.title = msg;
    meta.onclick = () => location.reload();
  }
  toast('画布载入失败：' + msg, true);
}

/* 应用页「去画布使用」深链（/h3/<id>?model=<model_id>）的落点引导：
   具体的「新建节点并绑定 / 选中已有节点」逻辑在 canvas-model-menu.js（它持有
   模型目录缓存）；这里只在画布数据就绪后调一次入口，时序稳、不发第二个请求。 */
function landFromAppPage() {
  const modelId = queryValue('model');
  if (!modelId) return;
  try { history.replaceState(null, '', location.pathname); } catch (e) { }
  /* 落点引导是异步链（模型目录 → 新建节点），出问题只会静默不落点；
     留一条最小轨迹，排障时 __landTrace 一看就知道卡在哪步 */
  window.__landTrace = ['canvas:' + modelId, '__cmmLand=' + (typeof window.__cmmLand)];
  try {
    if (window.__cmmLand) window.__cmmLand(String(modelId));
    else {
      /* 补丁层是 defer 脚本，画布 boot 的 await 可能先恢复：先挂起，
         等它的 boot 来取（谁先就绪都不漏落点） */
      window.__pendingLand = String(modelId);
      window.__landTrace.push('pending');
    }
  } catch (err) {
    window.__landTrace.push('threw:' + (err && err.message || err));
    toast('落点引导失败：' + (err && err.message || err), true);
  }
}

window.addEventListener('resize', () => { invalidateBoardRect(); placePanel(); });
window.addEventListener('beforeunload', () => { if (state.dirty) saveNow(); });

/* 排障 / 自动化测试钩子 */
window.__h3 = {
  state, nodeById, promptOf, promptTextOf, setPromptText, setPromptOf,
  updatePromptFoot, scheduleSave, promptImageThumbs, serializePromptNode,
  // 节点 vs 素材：追加组件（dock/agent/资产桥）用统一判定，别各猜各的
  nodeKindOf, isAssetNode,
  // 图片版本池：排障/自动化测试要看「哪几版、哪一版是最终版」
  imageVersions, finalImageUrl, setFinalImage,
  // 素材派生任务：dock「派生任务」调 VOSR2 放大（结果落新节点 + 自动连线）。
  // submit/finish 拆给 agent 通道（media.upscale）：提交回 task_id，收尾在页面后台。
  runVosr2, submitVosr2, finishVosr2,
  // 手动入库：补丁层（图片右键菜单 / dock「存资产」）复用同一条 capture 通道
  saveNodeToAssets,
  // 重命名 / 分类：图片节点的右键菜单被补丁层接管，那条入口要能回到同一个弹窗
  openNodeMetaDialog,
  // 复制节点：图片节点右键菜单被补丁层接管，上游 Ctrl+C /「复制节点」到不了那儿；
  // 菜单里补的那条复用这同一份实现（含上游素材、写 localStorage + 服务端）
  copyNode,
  // 视图/连线：自动化验收要把镜头对准某个节点看流光
  fitTo, focusNode, applyView, renderWires,
  // 应用页「去画布使用」落点引导：无生成节点时一键新建并绑定模型
  //（绑定后要立刻重绘，否则卡片上的模型徽标要等下一次 render 才出现）
  addImageGenNodeAt, addVideoNodeAt, addVoiceNodeAt, boardCenter, render,
  // 图片工具：清单以目录为准（imageModels 就是被替换过的那一份），
  // 执行靠服务端 compose 组装 —— 补丁层/测试要能直接看当前清单。
  // pickImageModel 也导出去：排障时要能直接验证「未知 id 返回 missing 而不是换一个」
  imageModels: IMAGE_MODELS, imageModelOf, pickImageModel, needsSourceOf, defaultImageModel,
  syncImageTools, applyImageTools, buildImageBody,
  // 卡片空态文案读服务端算出的模式/冲突（__nodeStd），不按模型再猜一遍
  resolvedOf, imageEmptyHint,
  // 面板形态数据与默认工具：dock / 资产桥 / 补丁层都读这一份，不再各存一份模板名
  uiSpec: () => UI_SPEC, loadUiSpec, applyUiSpec,
  defaults: () => ({ video: VIDEO_TPL, audio: VOICE_TPL }),
  limits: () => ({ fps: H3_FPS, duration: DURATION_UI,
                   refs: { images: MAX_REF_IMAGE, videos: MAX_REF_VIDEO, audios: MAX_REF_AUDIO },
                   seedMax: { video: VIDEO_SEED_MAX, audio: VOICE_SEED_MAX } }),
  videoTools: () => H3_VIDEO_WORKFLOWS, loadVideoTools,
  aspects: () => ({ list: ASPECTS, image: IMAGE_ASPECTS, label: ASPECT_LABEL, icon: ASPECT_ICON,
                    megapixels: MP_OPTIONS, longEdges: IMG_OPTIONS, counts: IMG_COUNTS }),
  // dock 要给超档的清晰度角标算真实 WxH，尺寸换算只留这一份
  imgDims,
  // 自定义节点运行时（canvas-custom-node.js）复用同一条提交/回写通道：
  // 拿上游素材、传 ComfyUI、等任务、取产物、写运行态，都只有一份实现
  waitTask, pickOutputs, uploadToComfy, setRunning, upstreamMedia, nodeTitle,
  openPanel, closePanel, renderPanel,
  // 引用计数：dock 的字数后面要跟着「· 引用 N 处」，别再各写一份正则
  refCount: mixedRefCount,
  // dock 的提示词是 textarea（塞不进 chip）：它要自己画「引用预览条」，
  // 分词 / 开关状态都从这里取，别在 canvas-node-dock.js 里再抄一份正则
  promptTokens, refConvertOn, setRefConvert, promptRefUrls,
  // 补丁层（独立 IIFE）拿不到这里的 toast，统一从这里转
  toast,
  /* 刚提交的任务号（节点 → taskId，存在 localStorage 的那一份）：
     实时桥的 node_generate 把 task_id 回给 MCP，外部 agent 才能用
     generation_status{task_id} 精确跟这一条，而不是翻全量任务猜。 */
  pendingTaskOf: (nodeId) => {
    const p = loadPending();
    return String((p && p[String(nodeId)] && p[String(nodeId)].taskId) || '');
  }
};

/* 清单在 boot() 里加载（首帧之前），这里不再抢跑一份：两处并发拉同一份清单
 * 只会让「谁先到谁生效」变得不可预测。 */
boot();
})();
