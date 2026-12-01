/* hardcode-audit: ui-form —— 模型供应商预设（ollama/openai…）是连接配置模板；审计跳过，新增模型/模板清单不在此列 */
/* 画布右侧 AI Agent（补丁层 追加组件）
 *
 * 设计约束（AGENTS.md）：
 *   R3  h3.html / h3-canvas.js / h3-canvas.css 一行不改：只往 .h3-top-right 插一个 chip，
 *       侧栏 / 管理弹窗 append 到 body，全部样式在新文件 canvas-agent.css。
 *   R10 原生 ES，无构建链、无 CDN；R6 浏览器不直连模型服务，Key 只在服务端。
 *   画布状态只读 window.__h3.state，写操作只改 state + scheduleSave + __ab.renderBridge，
 *       不复制上游生成逻辑（生成入口复用 #runBtn）。
 *
 * 「自动加载本画布的 agent」：打开画布时 GET /api/agents/state 拿本画布绑定的助手与该画布的会话；
 * 绑定同时双写到画布 settings.agentId，导出画布也带着走。每次发消息自动注入画布上下文。
 * 工具调用是文本块协议；阶段 2 起由服务端（app/agent_protocol.py）从正文里切出来，
 * 前端只认 type=step 事件，本地不再切块（finishStream 保留一层兜底）。
 *
 * 消息模型：一条助手消息是 **blocks 序列**——{kind:'text'} 与
 * {kind:'step', tool, args, status, result, ms} 按发生顺序交错，
 * 所以「先说一句 → 调工具 → 再总结」的时序不会被压成上下两堆。
 * 工具块边流边出卡片，执行结果写回同一张卡，再以结构化 tool_results 回传下一轮。
 * 不要求模型支持 function calling：协议仍是正文里的 ```` ```agent-tool ```` 块。
 *
 * 「默认隐藏」（2026-11-10 用户口径）：打开画布不展开助手栏，也不在右缘挂悬浮 tab——
 * 唯一入口是顶栏的「AI 助手」chip。只有本会话里点开过（state.opened）之后，收起时才
 * 给右缘 tab 方便再展开；刷新后回到全隐藏。开合状态刻意不写 localStorage，
 * 否则上次开着 = 下次开机又弹出来，又变成「默认显示」。
 */
(() => {
  'use strict';

  const API = '/api';
  const CSS_HREF = '/static/css/canvas-agent.css?v=' + (window.__ASSET_V__ || '');
  const UI_KEY = 'libtvs.agent.ui.v1';
  const MAX_ROUNDS = 5;

  const PRESETS = [
    { key: '', name: '自定义', base: '', models: [], help: '' },
    // 2026-11-08 实测：新版 /models 返回 flash / v4-pro；旧名 chat 仍被网关兼容映射到 flash。
    { key: 'deepseek', name: 'DeepSeek', base: 'https://api.deepseek.com/v1',
      models: ['deepseek-chat', 'deepseek-flash', 'deepseek-v4-pro'],
      help: 'https://api-docs.deepseek.com/' },
    { key: 'openai', name: 'OpenAI', base: 'https://api.openai.com/v1',
      models: ['gpt-4o-mini', 'gpt-4o'], help: 'https://platform.openai.com/api-keys' },
    { key: 'qwen', name: '通义千问（兼容模式）',
      base: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
      models: ['qwen-plus', 'qwen-max'], help: 'https://help.aliyun.com/zh/dashscope/' },
    { key: 'zhipu', name: '智谱 GLM', base: 'https://open.bigmodel.cn/api/paas/v4',
      models: ['glm-4-flash', 'glm-4-plus'],
      help: 'https://open.bigmodel.cn/usercenter/apikeys' },
    { key: 'moonshot', name: 'Kimi', base: 'https://api.moonshot.cn/v1',
      models: ['moonshot-v1-8k', 'moonshot-v1-32k'],
      help: 'https://platform.moonshot.cn/console/api-keys' },
    { key: 'ollama', name: 'Ollama（本机）', base: 'http://127.0.0.1:11434/v1',
      models: ['qwen2.5:7b', 'llama3.1:8b'], help: 'https://ollama.com/' },
  ];

  /* 快捷指令是“交互借形”的最小集：不引入外部聊天库，先解决小白不知道能问什么。 */
  const QUICK_PROMPTS = [
    { title: '体检画布', prompt: '请检查当前画布结构，指出提示词、参考图和连线上最需要修的问题。' },
    { title: '优化选中提示词', prompt: '请把选中节点的提示词优化成分镜式描述，保留人物、动作和镜头主体。' },
    { title: '补一个分镜', prompt: '请根据当前画布内容新建一个视频片段节点，并给出一段可直接使用的提示词。' },
    { title: '梳理节点', prompt: '请列出当前节点和连线，说明哪里可能断链或缺参考。' },
  ];

  const state = {
    canvasId: '', agents: [], tools: {}, agentId: '', model: '', messages: [],
    /* 每个「画布 × 助手」记住自己上次选的模型：换模型不该把会话打回默认，
       刷新一次又变回第一个模型——用户会以为刚才那段对话被重置了。 */
    models: {},
    open: false, opened: false, ctxOn: true, autoRun: true, width: 380,
    /* 窗口化：rect = 自由位置与大小（视口坐标），null 表示「还没挪过」，
       按老样子贴右侧。ball = 已经缩成球；ballPos = 球停在哪；unread = 球上红点。 */
    rect: null, ball: false, ballPos: null, unread: 0,
    /* 任务台：把「画布右侧小面板」放大成「左栏会话 + 主区对话」的工作区。
       左栏按画布分组（画布 ≈ 项目），和 WorkBuddy 按项目分组是同一套信息结构。 */
    desk: false, threads: [], threadId: '', groups: [], railBusy: false,
    mention: { open: false, kind: 'node', query: '', index: 0, start: 0 },
    /* 技能挂载：pinned = 本轮起持续附着的技能 id（选择器勾选），
       skillBox = 选择器的开合 / 搜索 / 高亮；list 是 /api/agents/skills 的缓存。 */
    pinned: [],
    skillBox: { open: false, query: '', index: 0, rows: [], list: null, loading: false },
    busy: false, controller: null, runningMsg: null, aborted: false,
    configOpen: false, draft: null, selectedId: '', clearKey: false,
    /* 「设置 → 模型接入」的目录快照：只在打开配置弹窗时拉一次。
       助手可以关联其中一条连接，地址 / Key / 模型都从那边读。 */
    catalog: { providers: [], models: [] },
    hops: 0, deadTools: {}, error: '',
  };

  /* 面板宽度（变大变小）：默认 380，窄 380 / 宽 560 两档；拖动左缘可自由调 */
  const NARROW_W = 380;
  const WIDE_W = 560;
  const MIN_W = 320;
  const MAX_W = 760;
  const MIN_H = 240;
  const EDGE = 10;      // 贴边时留的呼吸位
  const SNAP = 20;      // 松手时离边多近算「吸附」
  const BALL = 54;      // 球的直径：和 CSS 里的 .ag-ball 必须一致

  function clampWidth(width) {
    const vw = Math.max(320, window.innerWidth);
    if (vw <= 720) return vw;
    const hardMax = Math.min(MAX_W, Math.max(MIN_W, Math.round(vw * 0.46)));
    const value = Number(width) || Math.min(NARROW_W, hardMax);
    return Math.round(Math.min(Math.max(value, MIN_W), hardMax));
  }

  const el = {};

  /* ------------------------------ 小工具 ------------------------------ */

  function esc(text) {
    return String(text == null ? '' : text).replace(/[&<>"']/g, (ch) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
  }

  /* UUIDv4：agent 一帧里可能连造十几条节点/连线，旧的「时间戳 + 5 位随机」会撞 */
  function uid() {
    const c = window.crypto || {};
    if (typeof c.randomUUID === 'function') return 'm' + c.randomUUID().replace(/-/g, '');
    const b = new Uint8Array(16);
    if (typeof c.getRandomValues === 'function') c.getRandomValues(b);
    else for (let i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256);
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    return 'm' + Array.from(b, x => x.toString(16).padStart(2, '0')).join('');
  }

  function isNearBottom() {
    const box = el.messages;
    if (!box) return true;
    return box.scrollHeight - box.scrollTop - box.clientHeight < 96;
  }

  function scrollMessages(force) {
    if (el.messages && (force || isNearBottom())) el.messages.scrollTop = el.messages.scrollHeight;
  }

  async function copyText(text) {
    const value = String(text || '');
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
    } catch (err) {
      const box = document.createElement('textarea');
      box.value = value;
      box.style.position = 'fixed';
      box.style.opacity = '0';
      document.body.appendChild(box);
      box.select();
      document.execCommand('copy');
      box.remove();
    }
  }

  function st() { return (window.__h3 && window.__h3.state) || null; }

  function h3() { return window.__h3 || null; }

  function ab() { return window.__ab || null; }

  function currentAgent() {
    return (state.agents || []).find((a) => a.id === state.agentId) || null;
  }

  function canvasIdFromUrl() {
    const hit = String(location.pathname || '').match(/\/h3\/([^/?#]+)/);
    return hit ? decodeURIComponent(hit[1]) : '';
  }

  async function apiJson(url, options) {
    const res = await fetch(url, options);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = data && data.detail;
      throw new Error(typeof detail === 'string' ? detail : `请求失败 ${res.status}`);
    }
    return data;
  }

  function postJson(url, body) {
    return apiJson(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}) });
  }

  function loadPrefs() {
    try {
      const saved = JSON.parse(localStorage.getItem(UI_KEY) || '{}');
      /* 开合状态不恢复（默认隐藏）；旧版本存过的 open=true 也一并忽略 */
      if (typeof saved.ctxOn === 'boolean') state.ctxOn = saved.ctxOn;
      if (typeof saved.autoRun === 'boolean') state.autoRun = saved.autoRun;
      if (typeof saved.width === 'number') state.width = clampWidth(saved.width);
      if (typeof saved.desk === 'boolean') state.desk = saved.desk;
      if (saved.models && typeof saved.models === 'object') state.models = saved.models;
      /* 位置 / 大小 / 球：存的是「上次的样子」。夹取放在 apply 里做——
         存的时候屏幕可能是 4K，读的时候是笔记本，越界要在这里重算。 */
      if (saved.rect && typeof saved.rect === 'object') state.rect = saved.rect;
      if (saved.ballPos && typeof saved.ballPos === 'object') state.ballPos = saved.ballPos;
    } catch (err) { /* 坏数据忽略 */ }
  }

  function savePrefs() {
    try {
      localStorage.setItem(UI_KEY, JSON.stringify({
        ctxOn: state.ctxOn, autoRun: state.autoRun, width: state.width,
        desk: state.desk, models: state.models,
        rect: state.rect, ballPos: state.ballPos,
      }));
    } catch (err) { /* 隐私模式写不进去 */ }
  }

  function injectCss() {
    if (document.querySelector('link[data-agent-css]')) return;
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_HREF;
    link.dataset.agentCss = '1';
    document.head.appendChild(link);
  }

  /* ------------------------------ 画布上下文 ------------------------------ */

  function promptOf(n) {
    if (!n) return '';
    if (n.type === 'minimax') {
      const segs = Array.isArray(n.segments) ? n.segments : [];
      const seg = segs.find((x) => x.id === n.selectedSegmentId) || segs[0];
      return (seg && seg.prompt) || n.prompt || '';
    }
    return n.prompt || n.text || '';
  }

  function nodeName(n) {
    /* 名字只有一份来源：画布卡片上那个 nodeTitle（自定义标题 > 素材文件名 >
       「图片生成 N」这类默认名），由 h3-canvas.js 挂在 window.__h3 上。
       以前这里先读 n.name：素材卡的 name 是 comfy_xxx.png 这种裸文件名、
       生成卡根本没有 name 就落到裸 id —— 卡片叫「现代女子」、@ 候选叫
       comfy_xxx.png，用户照着卡片名打 @ 永远搜不到（2026-11-21 用户实测）。 */
    const t = window.__h3 && window.__h3.nodeTitle;
    if (typeof t === 'function') {
      try { const s = String(t(n) || '').trim(); if (s) return s; }
      catch (e) { /* 怪节点让基线抛错就掉回下面的旧链 */ }
    }
    return String(n.title || n.name || (n.segments && n.segments[0] && n.segments[0].title) || '');
  }

  function nodeBrief(n) {
    const p = String(promptOf(n) || '').replace(/\s+/g, ' ').slice(0, 110);
    return `- ${n.id} [${n.type}] ${nodeName(n).slice(0, 40)} @(${Math.round(n.x || 0)},${Math.round(n.y || 0)})`
      + (p ? ` 提示词: ${p}` : '');
  }

  function urlOf(item) {
    if (!item) return '';
    return typeof item === 'string' ? item : String(item.url || item.path || item.src || '');
  }

  function nodeDetail(n, s) {
    const conns = s.connections || [];
    const nameOf = (id) => {
      const hit = (s.nodes || []).find((x) => x.id === id);
      return hit ? `${id} [${hit.type}] ${nodeName(hit)}` : id;
    };
    return {
      id: n.id, type: n.type, name: nodeName(n),
      x: Math.round(n.x || 0), y: Math.round(n.y || 0),
      prompt: promptOf(n),
      images: (n.images || []).map(urlOf).slice(0, 10),
      finalUrl: n.finalUrl || '',
      segments: (n.segments || []).map((g) => ({ id: g.id, start: g.start,
        duration: g.duration, prompt: String(g.prompt || '').slice(0, 600) })),
      upstream: conns.filter((c) => c.to === n.id).map((c) => nameOf(c.from)),
      downstream: conns.filter((c) => c.from === n.id).map((c) => nameOf(c.to)),
    };
  }

  function buildContext() {
    const s = st();
    if (!s) return '画布尚未载入';
    const nodes = s.nodes || [];
    const counts = {};
    nodes.forEach((n) => { counts[n.type] = (counts[n.type] || 0) + 1; });
    const lines = [
      `画布 id：${state.canvasId}`,
      `标题：${(s.canvas && s.canvas.title) || '(未命名)'}`,
      `节点总数 ${nodes.length}，连线 ${(s.connections || []).length}`,
      `类型分布：${Object.keys(counts).map((k) => `${k}=${counts[k]}`).join(', ') || '空画布'}`,
    ];
    const sel = nodes.find((n) => n.id === s.selId);
    if (sel) {
      lines.push(`【当前选中节点】${nodeBrief(sel)}`);
      lines.push(`选中节点提示词全文：\n${promptOf(sel) || '(空)'}`);
      const up = (s.connections || []).filter((c) => c.to === sel.id).map((c) => c.from);
      const down = (s.connections || []).filter((c) => c.from === sel.id).map((c) => c.to);
      lines.push(`选中节点上游：${up.join(', ') || '无'}；下游：${down.join(', ') || '无'}`);
    } else {
      lines.push('【当前选中节点】无');
    }
    lines.push('【节点清单（最多 50 条，按画布顺序）】');
    nodes.slice(0, 50).forEach((n) => lines.push(nodeBrief(n)));
    if (nodes.length > 50) lines.push(`…另有 ${nodes.length - 50} 个节点，可用 node.list 检索`);
    return lines.join('\n').slice(0, 12000);
  }

  /* ------------------------------ 画布工具执行 ------------------------------ */

  function resolveNode(args) {
    const s = st();
    if (!s) throw new Error('画布尚未载入');
    const id = String((args && args.node_id) || s.selId || '');
    const n = (s.nodes || []).find((x) => x.id === id);
    if (!n) throw new Error(`找不到节点 ${id || '(未选中任何节点)'}`);
    return n;
  }

  function commit(s) {
    try { if (h3()) h3().scheduleSave(); } catch (err) { /* 钩子缺失 */ }
    /* 整屏重画一次。只靠 renderBridge 补卡片时，标题栏的节点数、中间的
       「这块画布还是空的」都停在旧状态——实测 6 个节点建好了，画布中央
       还写着「还是空的」。live bridge 的 commit 也是这么收尾的。 */
    try { if (h3() && h3().render) h3().render(); } catch (err) { /* 兜底见下 */ }
    try { if (ab() && ab().renderBridge) ab().renderBridge(); } catch (err) { /* 兜底见下 */ }
  }

  function centerForNew(s) {
    const sel = (s.nodes || []).find((n) => n.id === s.selId);
    if (sel) return { x: (sel.x || 0) + 560, y: (sel.y || 0) };
    /* 空画布：直接放视口中央。
       原来那条 `maxX` 的初值是 1400，第一个节点会落在 x = 1880，
       而初始视口只到 950 左右 —— 用户点「新建」/「放上画布」之后，
       左侧节点列表多了一条，画布上却什么都没有，看起来就是没建上。 */
    if (!(s.nodes || []).length && h3() && typeof h3().boardCenter === 'function') {
      return h3().boardCenter();
    }
    const maxX = (s.nodes || []).reduce((m, n) => Math.max(m, Number(n.x || 0)), 1400);
    return { x: maxX + 480, y: 120 };
  }

  /* 素材卡按扩展名判类型：成片 mp4 放上画布时若被标成 image，下游
     upstreamRefList 直接采信 m.kind，会把视频当参考图塞进 136.ref_images。 */
  function mediaKindOf(url) {
    const u = String(url || '').split('?')[0].toLowerCase();
    if (/\.(mp4|webm|mov|m4v)$/.test(u)) return 'video';
    if (/\.(wav|mp3|m4a|aac|flac|ogg)$/.test(u)) return 'audio';
    return 'image';
  }

  function createNodeLocal(s, type, args) {
    const at = centerForNew(s);
    const text = String(args.text || '');
    let n = null;
    if (ab()) {
      /* 资产卡：把已有成片 / 音频放上画布当下游参考。没有这条通道，
         「上一段的成片喂给锚点接续节点」就只能手拖素材，AI 驱动断在这里。 */
      if (type === 'asset') {
        const first = Array.isArray(args.materials) ? String(args.materials[0] || '') : '';
        if (first && ab().addAssetNode) {
          n = ab().addAssetNode(s, { url: first, kind: mediaKindOf(first), name: String(args.name || '') }, at);
        }
      }
      if (!n && type === 'video') n = ab().addVideoNode(s, at);
      else if (!n && type === 'image') n = ab().addImageGenNode(s, at);
      else if (!n && type === 'audio') n = ab().addVoiceNode(s, at);
      else if (!n && type === 'prompt') n = ab().addPromptNode(s, at);
    }
    if (!n) {
      n = { id: uid() + '_n', type: 'prompt', x: Math.round(at.x - 150),
        y: Math.round(at.y - 60), text: '' };
      s.nodes.push(n);
    }
    if (text && h3()) h3().setPromptOf(n, text);
    else if (text) { if (n.type === 'prompt') n.text = text; else n.prompt = text; }
    if (args.name) n.name = String(args.name);
    if (type === 'image' && Array.isArray(args.materials) && args.materials.length) {
      n.images = args.materials.slice(0, 5).map((u) => ({ url: String(u), kind: 'image', name: '' }));
    }
    if (args.connect_from && ab() && ab().connectBridge) {
      ab().connectBridge(s, String(args.connect_from), n.id);
    }
    s.selId = n.id;
    return n;
  }

  function yArg(args) {
    return args && args.y !== undefined ? args.y : args && args.position && args.position.y;
  }

  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  /* 参数白名单。刻意不放开任意键：`params` 是模型写的自由对象，
     直接 `n[k] = v` 等于让模型能改 id / type / 坐标，一条写错整张画布就散了。 */
  const PARAM_KEYS = ['model', 'aspectRatio', 'duration', 'seed', 'megapixels',
    'resolution', 'imgCount', 'imgLong'];
  const NUMBER_PARAMS = ['duration', 'seed', 'megapixels', 'imgCount', 'imgLong'];

  function segmentsOf(n) {
    return n && Array.isArray(n.segments) ? n.segments : [];
  }

  /* 视频节点的参数是「一段一份」的：面板读写 seg，节点上那份只是兜底副本。
     只写一处会出现「界面显示 4 秒、实际按 5 秒生成」——所以两处一起写。 */
  function activeSegment(n) {
    const segs = segmentsOf(n);
    if (!segs.length) return null;
    return segs.find((x) => x.id === n.selectedSegmentId) || segs[0];
  }

  /* 模型字段在各节点上不叫同一个名字：图片读 `imageModel`，视频读 `customModel.id`。
     写在 `n.model` 上谁都不读——那是最坏的一种「成功」：卡片说改了，生成还是旧模型。 */
  /* 模型目录桥（canvas-video-models.js）把 presets 直接挂在 window.__canvasVideoModels
     上；早期版本套过一层 .state。两种都认——只认一种时读不到目录，校验会静默失效：
     编造的模型 id 也能写进节点，等生成才发现，用户对不上是哪一步干的。 */
  function videoModelGroups() {
    try {
      const bridge = window.__canvasVideoModels;
      const presets = bridge && (bridge.presets || (bridge.state && bridge.state.presets));
      return presets && Array.isArray(presets.groups) ? presets.groups : null;
    } catch (err) { return null; }
  }

  /* 目录原本只在用户点开模型下拉时才拉（canvas-video-models.js openMenu 里 fetch）。
     AI 改模型不走下拉，所以这里主动拉一次并写回同一个桥：校验和中文标签才有数据，
     下拉之后打开也不用再请求。失败返回 null，退回「不拦」的老行为。 */
  let _modelsInFlight = null;
  function ensureVideoModels() {
    const bridge = window.__canvasVideoModels;
    if (!bridge || videoModelGroups()) return Promise.resolve(null);
    if (_modelsInFlight) return _modelsInFlight;
    _modelsInFlight = fetch('/api/gen/models/presets', { cache: 'no-store' })
      .then((r) => r.json())
      .then((d) => { bridge.presets = d; return d; })
      .catch(() => null)
      .then((d) => { _modelsInFlight = null; return d; });
    return _modelsInFlight;
  }

  function videoModelLabel(id) {
    const groups = videoModelGroups();
    if (groups) {
      for (const group of groups) {
        for (const m of (group.models || [])) {
          if (m && m.id === id) return String(m.label || id);
        }
      }
    }
    return id;
  }

  function videoModelItem(id) {
    const groups = videoModelGroups();
    if (!groups) return null;
    for (const group of groups) {
      for (const m of (group.models || [])) {
        if (m && m.id === id) return m;
      }
    }
    return null;
  }

  /* 换模型必须同时换**工作流**：生成只认 n.workflow，只写 customModel 会出现
     「标签改了、实际还跑旧模板」——比完全不改更坏的假成功。目录里有 workflow
     的本地模板（builtin / imported）走原生通道，不写 customModel：一旦写了，
     参数条会整排让位，请求也会被改道到外部模型接口。 */
  function applyModel(n, value) {
    const id = String(value == null ? '' : value).trim();
    if (!id) return false;
    if (n.type === 'image') { n.imageModel = id; return true; }
    if (n.type === 'minimax' || n.type === 'video') {
      const item = videoModelItem(id);
      const wf = item && String(item.workflow || '').trim();
      if (wf) {
        n.workflow = wf;
        delete n.customModel;
      } else {
        n.customModel = { id, label: videoModelLabel(id), kind: 'video' };
      }
      return true;
    }
    return false;
  }

  /* 模型目录：用来挡住「编一个 id 写进去」——写进去不报错，等到生成才失败，
     而且失败在几秒之后，用户根本对不上是哪一步干的。目录没加载时返回 null
     （那种情况不拦，宁可让它试，也不要在页面刚起来时误伤）。 */
  function videoModelIds() {
    const groups = videoModelGroups();
    if (!groups) return null;
    const ids = [];
    groups.forEach((g) => (g.models || []).forEach((m) => { if (m && m.id) ids.push(String(m.id)); }));
    return ids.length ? ids : null;
  }

  function imageModelIds() {
    try {
      const list = window.__h3 && window.__h3.imageModels;
      if (!Array.isArray(list) || !list.length) return null;
      return list.map((m) => String((m && m.key) || m || '')).filter(Boolean);
    } catch (err) { return null; }
  }

  function modelIdsFor(n) {
    return n && n.type === 'image' ? imageModelIds() : videoModelIds();
  }

  function applyParams(n, params) {
    const seg = activeSegment(n);
    const applied = {};
    Object.keys(params || {}).forEach((key) => {
      if (!PARAM_KEYS.includes(key)) return;
      if (key === 'model') {
        if (applyModel(n, params[key])) applied.model = String(params[key]);
        return;
      }
      let value = params[key];
      if (NUMBER_PARAMS.includes(key)) {
        const num = Number(value);
        if (!Number.isFinite(num)) return;
        value = num;
      } else {
        value = String(value == null ? '' : value);
        if (!value) return;
      }
      n[key] = value;
      if (seg) seg[key] = value;
      applied[key] = value;
    });
    return applied;
  }

  function findNodeIn(s, id) {
    const n = (s.nodes || []).find((x) => x.id === String(id || ''));
    if (!n) {
      /* 同 node.connect：把「最近建的节点」带上，让模型下一轮能自己改对，
         不用用户替它翻 id。 */
      const last = (s.nodes || []).slice(-1)[0];
      throw new Error(`找不到节点 ${id}`
        + (last ? `；最近新建的节点是 ${last.id}（node.create 的返回值里就有）` : ''));
    }
    return n;
  }

  /* 连线一律走资产桥：它负责避免自环 / 去重 / 局部重画；
     桥没加载时才退回直接 push（沙箱与旧页面的兜底路径）。 */
  function linkNodes(s, from, to) {
    if (!from || !to || from === to) return false;
    if (ab() && ab().connectBridge) {
      try { ab().connectBridge(s, from, to); return true; } catch (err) { /* 退回下面 */ }
    }
    if ((s.connections || []).some((c) => c.from === from && c.to === to)) return false;
    s.connections.push({ id: uid() + '_c', from, to });
    return true;
  }

  /* ---------------------------- 媒体工具（media.*） ----------------------------
     旋转 / 翻转 / 裁剪 / 截帧 / 插帧 / 放大：界面上一整套能力，实现只有一份
     （canvas-media-tools.js 的 __mt 与 h3-canvas 的 submitVosr2/finishVosr2）。
     这里只做参数校验与转发——不要在助手层再画一次 canvas 或另拼一个工作流。 */
  const MEDIA_BRIDGE = () => window.__mt || null;

  function needMediaBridge() {
    const mt = MEDIA_BRIDGE();
    if (!mt || typeof mt.runImageOp !== 'function') {
      throw new Error('媒体工具层没就绪（页面可能还是旧版，刷新画布再试）');
    }
    return mt;
  }

  /* 节点的最终产物地址（和 media-tools 的 finalUrl 同源：资产桥 nodeFinalUrl） */
  function mediaUrlOf(n) {
    const bridge = ab();
    if (n && bridge && bridge.nodeFinalUrl) return String(bridge.nodeFinalUrl(n) || '');
    return '';
  }

  /* 媒体节点认这几类：minimax（视频生成）/ image / output（素材与产物卡）。
     其它类型（prompt / voice…）没有「最终产物」可派生。 */
  function mediaKindOfNode(n) {
    if (!n) return '';
    if (n.type === 'minimax') return 'video';
    if (n.type === 'image' || n.type === 'output') return 'image';
    return '';
  }

  const MEDIA_OPS = {
    'rot-l': '向左旋转 90°', 'rot-r': '向右旋转 90°',
    'flip-h': '水平翻转', 'flip-v': '垂直翻转',
  };

  /* 批量节点的落点。沿用「选中节点右侧」这条老规矩，但有一个例外：
     选中节点本身已经飘到视野外时（连着跑几次就会这样，实测能飘到 x=2757），
     还按老规矩落点等于「建在屏幕外」——用户看到的是「什么都没发生」。
     这种情况改落在当前视野中间，让新建的东西出现在眼前。 */
  function visibleWorld(s) {
    const view = s.view || { x: 0, y: 0, s: 1 };
    const scale = Number(view.s) || 1;
    const vw = Number(window.innerWidth) || 1280;
    const vh = Number(window.innerHeight) || 800;
    return {
      x0: (0 - (Number(view.x) || 0)) / scale,
      y0: (0 - (Number(view.y) || 0)) / scale,
      x1: (vw - (Number(view.x) || 0)) / scale,
      y1: (vh - (Number(view.y) || 0)) / scale,
    };
  }

  function batchAnchor(s, hasImage, count) {
    const spot = centerForNew(s);
    const box = visibleWorld(s);
    const inside = spot.x >= box.x0 && spot.x <= box.x1 && spot.y >= box.y0 && spot.y <= box.y1;
    if (inside) return spot;
    let center = null;
    try { if (h3() && h3().boardCenter) center = h3().boardCenter(); } catch (err) { /* 无钩子 */ }
    if (!center) center = { x: (box.x0 + box.x1) / 2, y: (box.y0 + box.y1) / 2 };
    /* 整链大致居中：有首帧时链条宽约 470 + 332 */
    const width = hasImage ? 802 : 332;
    const height = Math.max(240, count * 340);
    return { x: Math.round(center.x - width / 2), y: Math.round(center.y - height / 2) };
  }

  /* 建完把视图框到这一批身上。不做这一步，批量出来的卡片大多在视野外——
     「我让它建 4 个镜头，屏幕上什么都没有」比「没建」更让人怀疑。 */
  function frameNodes(s, list) {
    if (!list.length || !h3() || !h3().applyView) return null;
    const xs = list.map((n) => Number(n.x) || 0);
    const ys = list.map((n) => Number(n.y) || 0);
    const xe = list.map((n, i) => xs[i] + (Number(n.w) || 332));
    const ye = list.map((n, i) => ys[i] + (Number(n.h) || 240));
    const pad = 60;
    const minX = Math.min.apply(null, xs) - pad;
    const minY = Math.min.apply(null, ys) - pad;
    const width = Math.max(Math.max.apply(null, xe) - minX + pad, 420);
    const height = Math.max(Math.max.apply(null, ye) - minY + pad, 320);
    const vw = Math.max(640, (Number(window.innerWidth) || 1280) - 240);
    const vh = Math.max(480, (Number(window.innerHeight) || 800) - 150);
    const scale = Math.min(Math.min(vw / width, vh / height), 1);
    s.view = s.view || { x: 0, y: 0, s: 1 };
    s.view.s = Math.max(0.18, Number(scale.toFixed(3)));
    s.view.x = Math.round(vw / 2 - (minX + width / 2) * s.view.s);
    s.view.y = Math.round(vh / 2 - (minY + height / 2) * s.view.s);
    try { h3().applyView(); } catch (err) { /* 视图钩子缺失 */ }
    return { x: s.view.x, y: s.view.y, s: s.view.s };
  }

  /* 点一次生成并等它真的进队列。页面拦下（提示词空 / 上游素材对不上）时
     `state.running` 永远不会出现那条记录——只 click 不看结果，就会把
     「被拦下」报成「已提交」，这是最会骗人的一种成功。 */
  async function startOne(s, n) {
    if (s.running && s.running[n.id]) return { ok: false, note: '这个节点正在生成中' };
    const btn = document.getElementById('runBtn');
    if (!btn) return { ok: false, note: '找不到生成入口（runBtn）' };
    if (btn.disabled) return { ok: false, note: '生成按钮是灰的：提示词为空或缺上游素材' };
    s.panelId = n.id;
    s.selId = n.id;
    btn.click();
    for (let i = 0; i < 8; i += 1) {
      await wait(150);
      if (s.running && s.running[n.id]) return { ok: true };
    }
    return { ok: false, note: '点了生成但任务没起来（多半是页面拦下了）' };
  }

  /* ------------------------------ 等出片（自动回传） ------------------------------
     生成是异步的：点完按钮只能算「已提交」。要让助手能说「出片了，你看这条」，
     就必须在这里等产物真的落回节点上，再把结果当工具返回值带回去。
     不这么做的话，模型只能收到「已排队」，于是每轮都要用户催一句「生成了吗」。 */

  const WAIT_TICK = 900;        // 轮询间隔：比页面里 1s 的计时器略快，卡片不至于落后
  const WAIT_DEFAULT = 600;     // 默认等 10 分钟：5s 视频常见 3–6 分钟，图片 1–2 分钟
  const WAIT_MAX = 1800;        // 再长也不该由一个工具调用扛着，交给用户自己看

  /* 只读分段：activeSegment 在空节点上会补一段，探针只许看、不许改数据 */
  function segRead(n) {
    const segs = segmentsOf(n);
    if (!segs.length) return null;
    return segs.find((x) => x.id === n.selectedSegmentId) || segs[0];
  }

  /* 产物指纹。等生成时不能只看 `state.running` 消失：用户点取消、刷新把结果
     接回来、模板缺参数，都会让它提前消失。按「产物条数 + 最新地址」判，
     才分得清「出片了」和「跑完了但什么都没出来」。 */
  function probeOut(n) {
    const urls = [];
    const seg = segRead(n);
    if (seg) {
      if (Array.isArray(seg.results)) {
        seg.results.forEach((r) => { if (r && r.url) urls.push(r.url); });
      }
      if (seg.result && seg.result.url && urls.indexOf(seg.result.url) < 0) urls.push(seg.result.url);
    }
    if (h3() && h3().imageVersions) {
      try {
        h3().imageVersions(n).forEach((v) => {
          if (v && v.url && urls.indexOf(v.url) < 0) urls.push(v.url);
        });
      } catch (err) { /* 图片版本池钩子缺失 */ }
    }
    if (!urls.length && n.finalUrl) urls.push(n.finalUrl);
    return { count: urls.length, url: urls[urls.length - 1] || '',
      err: String(n.runError || '') };
  }

  /* `wait` 参数：不写 true/false，也可以直接给秒数。
     返回 0 表示「提交完就返回」（老行为）。 */
  function waitSeconds(args, fallback) {
    const v = args && args.wait;
    if (v === false || v === 0) return 0;
    if (v === true || v === undefined || v === null) return fallback;
    const n = Number(v);
    if (!Number.isFinite(n) || n <= 0) return fallback;
    return Math.min(WAIT_MAX, n);
  }

  /* 等一组任务落地。jobs: [{ id, name, base }]，base 是**提交前**的产物指纹。
     返回 { done, failed, pending, aborted, timedOut }——pending 是「还没好」，
     必须如实交回去，不能让模型把「还在跑」说成「已完成」。 */
  async function waitRuns(s, jobs, opts) {
    const limit = waitSeconds(opts, WAIT_DEFAULT) * 1000;
    const onTick = (opts && opts.onTick) || null;
    const t0 = Date.now();
    const out = new Map();
    const miss = new Map();   // running 消失但产物没涨的次数：连续几次才认失败

    for (;;) {
      let live = 0;
      jobs.forEach((job) => {
        if (out.has(job.id)) return;
        const n = findNodeIn(s, job.id);
        const busy = !!(s.running && s.running[job.id]);
        const pr = probeOut(n);
        if (busy) { live += 1; miss.delete(job.id); return; }
        if (pr.count > job.base.count || (pr.url && pr.url !== job.base.url)) {
          out.set(job.id, { node_id: job.id, name: job.name, ok: true, url: pr.url,
            added: Math.max(1, pr.count - job.base.count) });
          return;
        }
        if (pr.err) {
          out.set(job.id, { node_id: job.id, name: job.name, ok: false, error: pr.err });
          return;
        }
        /* 刚提交那一下 running 还没写进去属于正常抖动，连续几轮都「既不忙也没产物」
           才算失败——否则会把刚点下去的任务误判成失败。 */
        const m = (miss.get(job.id) || 0) + 1;
        miss.set(job.id, m);
        if (m >= 3) {
          out.set(job.id, { node_id: job.id, name: job.name, ok: false,
            error: '任务结束了但没有新产物（多半是页面拦下或生成失败）' });
        }
      });
      if (onTick) {
        const rowsNow = [...out.values()];
        onTick({ done: rowsNow.filter((r) => r.ok).length,
          failed: rowsNow.filter((r) => !r.ok).length,
          pending: jobs.length - rowsNow.length, total: jobs.length });
      }
      if (out.size >= jobs.length) break;
      if (state.aborted) break;
      const spent = Date.now() - t0;
      if (spent > limit) break;
      /* 前两秒快问、之后放慢：图片有时十几秒就回来，用 900ms 起步会让卡片
         每次都慢半拍；而几分钟的长任务没必要一直高频打转。 */
      await wait(spent < 2000 ? 300 : WAIT_TICK);
    }

    const rows = jobs.map((job) => out.get(job.id)).filter(Boolean);
    return {
      done: rows.filter((r) => r.ok),
      failed: rows.filter((r) => !r.ok),
      pending: jobs.filter((job) => !out.has(job.id)).map((job) => ({ node_id: job.id, name: job.name })),
      aborted: !!state.aborted,
      timedOut: Date.now() - t0 > limit,
    };
  }

  /* 等出片的进度回写：步骤卡片是异步等待期间唯一的反馈。
     没有它，用户看到的就只有「执行中」三个字，干等十分钟。 */
  let stepReport = null;

  function reportWait(text) {
    if (stepReport) stepReport(text);
  }

  /* 把一轮等待压成一句话：「等出片 · 2/5 好 · 3 个还在跑 · 12s」 */
  function waitLine(prefix, counts, t0) {
    const secs = Math.round((Date.now() - t0) / 1000);
    const parts = [prefix];
    if (counts.done) parts.push(`${counts.done}/${counts.total} 好`);
    const live = counts.pending || 0;
    if (live) parts.push(`${live} 个还在跑`);
    if (counts.failed) parts.push(`${counts.failed} 个失败`);
    parts.push(`${secs}s`);
    return parts.join(' · ');
  }

  /* ---- 流水线：执行在后端线程里，前端只负责「发起 / 查 / 表态」 ----------
     为什么工具不把 run 等到底：一步模型调用就可能几十秒，工具同步等会把
     整个对话卡住。等一小会儿只是为了「刚好停在确认点」时能当场把闸转述给用户。 */
  async function waitRun(id, ms) {
    const until = Date.now() + (ms || 0);
    let run = await apiJson(`${API}/pipeline-runs/${id}`);
    while (run.status === 'running' && Date.now() < until) {
      await new Promise((r) => setTimeout(r, 400));
      run = await apiJson(`${API}/pipeline-runs/${id}`);
    }
    return run;
  }

  /* 回给模型的是摘要，不是整份 run：产物正文可能几万字，塞进上下文就把
     后面的推理挤没了。要看产物让模型用 node.get / 前端面板去看。 */
  function runSummary(run) {
    const out = {
      ok: run.status !== 'failed',
      run_id: run.id,
      pipeline: run.pipeline_name || run.pipeline_id || '',
      status: run.status,
      cursor: run.cursor,
      total: (run.steps || []).length,
      error: run.error || '',
      steps: (run.steps || []).map((x) => ({
        id: x.id, name: x.name, status: x.status, waiting: x.waiting || '',
        error: x.error || '',
        chars: x.artifacts && x.artifacts.chars ? x.artifacts.chars : 0,
      })),
    };
    const wait = run.waiting_step;
    if (wait) {
      out.waiting = {
        step_id: wait.id, name: wait.name, why: wait.waiting,
        note: (wait.gate && wait.gate.note) || '',
        groups: (wait.gate && wait.gate.groups) || [],
      };
    }
    return out;
  }

  async function runTool(name, args) {
    args = args || {};
    const s = st();
    if (!s) throw new Error('画布尚未载入');
    switch (name) {
      case 'canvas.stats': {
        const counts = {};
        (s.nodes || []).forEach((n) => { counts[n.type] = (counts[n.type] || 0) + 1; });
        return { ok: true, title: (s.canvas && s.canvas.title) || '', nodes: (s.nodes || []).length,
          connections: (s.connections || []).length, counts, selected: s.selId || '' };
      }
      case 'node.list': {
        const q = String(args.query || '').toLowerCase();
        const limit = Math.min(60, Math.max(1, Number(args.limit) || 30));
        const list = (s.nodes || []).filter((n) => (!args.type || n.type === args.type)
          && (!q || `${n.id} ${nodeName(n)} ${promptOf(n)}`.toLowerCase().includes(q)));
        return { ok: true, total: list.length,
          nodes: list.slice(0, limit).map((n) => ({ id: n.id, type: n.type, name: nodeName(n),
            x: Math.round(n.x || 0), y: Math.round(n.y || 0),
            prompt: String(promptOf(n)).slice(0, 200) })) };
      }
      case 'node.get':
        return { ok: true, node: nodeDetail(resolveNode(args), s) };
      case 'asset.search': {
        const q = String(args.query || '').trim();
        if (!q) throw new Error('query 必填');
        const url = `${API}/assets?q=${encodeURIComponent(q)}&limit=${Math.min(30, Number(args.limit) || 12)}`
          + (args.kind ? `&kind=${encodeURIComponent(args.kind)}` : '');
        const data = await apiJson(url);
        return { ok: true, total: (data.assets || []).length,
          assets: (data.assets || []).map((a) => ({ id: a.id, name: a.name, kind: a.kind, url: a.url })) };
      }
      case 'prompt.set': {
        if (typeof args.text !== 'string') throw new Error('text 必填');
        const n = resolveNode(args);
        if (h3()) h3().setPromptOf(n, args.text);
        else if (n.type === 'prompt') n.text = args.text;
        else n.prompt = args.text;
        commit(s);
        return { ok: true, node_id: n.id, length: args.text.length };
      }
      case 'prompt.append': {
        if (typeof args.text !== 'string') throw new Error('text 必填');
        const n = resolveNode(args);
        const next = `${promptOf(n)}${promptOf(n) ? '\n' : ''}${args.text}`;
        if (h3()) h3().setPromptOf(n, next);
        else if (n.type === 'prompt') n.text = next;
        else n.prompt = next;
        commit(s);
        return { ok: true, node_id: n.id, length: next.length };
      }
      case 'node.create': {
        /* 自定义节点（视频合成台这类 runtime.driver=http 的类型）不在四类基线节点里，
           但它们是「往目录加一条就上架」的：助手要能建，否则合成台只能手点菜单，
           「AI 驱动画布」在拼接这一步就断链。type_id 优先，认不出来再退回基线四类。 */
        const typeId = String(args.type_id || '').trim();
        if (typeId) {
          const ext = window.__extNodes;
          if (!ext || typeof ext.create !== 'function') throw new Error('本机没有自定义节点能力');
          const made = ext.create(typeId, { x: Number(args.x), y: Number(args.y) });
          if (!made) throw new Error('建不出自定义节点：' + typeId);
          commit(s);
          return { ok: true, node_id: made.id, type: made.type, x: made.x, y: made.y };
        }
        const type = ['prompt', 'image', 'video', 'audio', 'asset'].includes(args.node_type)
          ? args.node_type : 'prompt';
        const n = createNodeLocal(s, type, args);
        const at = { x: Number(args.x ?? n.x), y: Number(args.y ?? n.y) };
        if (Number.isFinite(at.x)) n.x = Math.round(at.x);
        if (Number.isFinite(at.y)) n.y = Math.round(at.y);
        commit(s);
        return { ok: true, node_id: n.id, type: n.type, x: n.x, y: n.y };
      }
      case 'node.move': {
        const items = Array.isArray(args.nodes)
          ? args.nodes
          : [{ id: args.node_id, x: args.x, y: yArg(args), dx: args.dx, dy: args.dy }];
        if (!items.length) throw new Error('node.move 需要 node_id 或 nodes');
        const moved = [];
        for (const item of items) {
          const n = (s.nodes || []).find((x) => x.id === String(item.id));
          if (!n) throw new Error(`找不到节点 ${item.id}`);
          if (Number.isFinite(Number(item.x))) n.x = Math.round(Number(item.x));
          if (Number.isFinite(Number(item.y))) n.y = Math.round(Number(item.y));
          if (Number.isFinite(Number(item.dx))) n.x = Math.round(Number(n.x || 0) + Number(item.dx));
          if (Number.isFinite(Number(item.dy))) n.y = Math.round(Number(n.y || 0) + Number(item.dy));
          moved.push({ id: n.id, x: Math.round(n.x || 0), y: Math.round(n.y || 0) });
        }
        commit(s);
        return { ok: true, moved };
      }
      case 'node.rename': {
        const n = resolveNode(args);
        n.name = String(args.name || '');
        commit(s);
        return { ok: true, node_id: n.id, name: n.name };
      }
      case 'node.connect': {
        const from = String(args.from || '');
        const to = String(args.to || '');
        if (!from || !to) throw new Error('from / to 必填');
        const missing = [from, to].filter((id) => !(s.nodes || []).some((n) => n.id === id));
        /* 报错要能自愈：模型常在「建节点 + 连线」同一轮里把新节点 id 写成占位符
           （<新节点id> / new_node）。只说「不是画布上的节点」，它下一轮只能瞎猜；
           把最近建的 id 直接给它，一次就能改对。 */
        if (missing.length) {
          const last = (s.nodes || []).slice(-1)[0];
          throw new Error(`节点 ${missing.join(' / ')} 不在画布上`
            + (last ? `；最近新建的节点是 ${last.id}（node.create 的返回值里就有）` : ''));
        }
        if (!(s.connections || []).some((c) => c.from === from && c.to === to)) {
          s.connections.push({ id: uid() + '_c', from, to });
        }
        commit(s);
        return { ok: true, from, to };
      }
      case 'node.focus': {
        const n = resolveNode(args);
        s.selId = n.id;
        try { if (h3() && h3().focusNode) h3().focusNode(n.id); } catch (err) { /* 视图钩子缺失 */ }
        return { ok: true, node_id: n.id };
      }
      case 'node.generate': {
        const n = resolveNode(args);
        if (s.running && s.running[n.id]) throw new Error('该节点正在生成中');
        s.panelId = n.id;
        s.selId = n.id;
        const btn = document.getElementById('runBtn');
        if (!btn) throw new Error('找不到生成入口（runBtn）');
        const base = probeOut(n);
        btn.click();
        /* 默认**不等待**：live bridge 的 clickGenerate 内部就调这个工具，
           默认等会变成「它等它自己」，一路挂到超时。要产物就显式写 wait:true。 */
        const flag = args.wait;
        const secs = (flag === undefined || flag === null || flag === false || flag === 0)
          ? 0 : waitSeconds(args, WAIT_DEFAULT);
        if (!secs) return { ok: true, node_id: n.id, note: '已触发上游生成按钮' };
        const t0 = Date.now();
        const w = await waitRuns(s, [{ id: n.id, name: nodeName(n), base }],
          { wait: secs, onTick: (c) => reportWait(waitLine('等出片', c, t0)) });
        const hit = w.done[0];
        if (hit) {
          return { ok: true, node_id: n.id, status: 'done', url: hit.url,
            note: '出片了', aborted: w.aborted };
        }
        const bad = w.failed[0];
        if (bad) {
          return { ok: false, node_id: n.id, status: 'failed', error: bad.error,
            aborted: w.aborted };
        }
        return { ok: true, node_id: n.id, status: 'pending', aborted: w.aborted,
          timed_out: w.timedOut, note: '还在跑，先别声称已经出片' };
      }
      case 'node.delete': {
        const n = resolveNode(args);
        const id = n.id;
        s.nodes = (s.nodes || []).filter((x) => x.id !== id);
        s.connections = (s.connections || []).filter((c) => c.from !== id && c.to !== id);
        if (s.selId === id) s.selId = '';
        if (s.panelId === id) s.panelId = '';
        commit(s);
        return { ok: true, node_id: id, note: '已删除（画布有备份，可重新打开恢复）' };
      }
      /* ---------------- 批量编排 ----------------
         这 6 个工具在系统提示、TOOL_GROUPS、中文标签里挂了很久，但执行器一直
         没接线：模型照着「拆镜头 → 一次建链 → 统一参数 → 批量生图」走，
         第 2 步就撞「未知工具」。壳立好了肉没填，模型只会许下做不到的承诺。 */
      case 'node.set_params': {
        const ids = (Array.isArray(args.node_ids) && args.node_ids.length
          ? args.node_ids : [args.node_id]).map(String).filter(Boolean);
        if (!ids.length) throw new Error('node_ids 必填');
        const params = args.params && typeof args.params === 'object'
          ? Object.assign({}, args.params) : {};
        const unknown = Object.keys(params).filter((k) => !PARAM_KEYS.includes(k));
        // 换模型前把目录拉齐：否则 known 恒为 null，编造的 id 会被静默写进节点。
        if (params.model != null) await ensureVideoModels();
        const changed = [];
        ids.forEach((id) => {
          const n = findNodeIn(s, id);
          if (params.model != null) {
            const want = String(params.model).trim();
            const known = modelIdsFor(n);
            /* 短名要认：目录里的 id 带来源前缀（custom/h3-flf2v），而模型和用户
               嘴里说的都是 h3-flf2v。只认全长 id 时，助手一次消息里写的四个动作
               会卡在这一步，后面的连线与生成全都不发生（2026-11-23 现场）。 */
            const hit = !want ? '' : ((known && known.includes(want)) ? want
              : ((known && known.find((k) => String(k).split('/').pop() === want)) || ''));
            if (want && known && !hit) {
              throw new Error(`${n.type === 'image' ? '图片' : '视频'}模型目录里没有「${want}」，`
                + `可用：${known.slice(0, 6).join(' / ')}`);
            }
            if (hit) params.model = hit;
          }
          const applied = applyParams(n, params);
          if (Object.keys(applied).length) changed.push({ id: n.id, params: applied });
        });
        if (!changed.length) {
          throw new Error(`没有可改的字段：只认 ${PARAM_KEYS.join(' / ')}`
            + (unknown.length ? `（收到 ${unknown.join(', ')}）` : ''));
        }
        commit(s);
        return { ok: true, count: changed.length, changed, ignored: unknown };
      }
      case 'node.copy': {
        const ids = (Array.isArray(args.node_ids) && args.node_ids.length
          ? args.node_ids : [args.node_id]).map(String).filter(Boolean);
        if (!ids.length) throw new Error('node_ids 必填');
        const count = Math.min(8, Math.max(1, Number(args.count) || 1));
        const dx = Number.isFinite(Number(args.dx)) ? Number(args.dx) : 48;
        const dy = Number.isFinite(Number(args.dy)) ? Number(args.dy) : 48;
        const srcs = ids.map((id) => findNodeIn(s, id));
        const made = [];
        for (let round = 0; round < count; round += 1) {
          const map = {};
          srcs.forEach((src) => {
            /* 深拷一份：节点上挂着 segments / images / 参数，浅拷会让两份共用一个数组，
               改副本的时长连原件一起变。 */
            const clone = JSON.parse(JSON.stringify(src));
            clone.id = uid() + '_n';
            clone.x = Math.round((Number(src.x) || 0) + dx * (round + 1));
            clone.y = Math.round((Number(src.y) || 0) + dy * (round + 1));
            s.nodes.push(clone);
            map[src.id] = clone.id;
            made.push(clone.id);
          });
          /* 只复制「两端都在这一批里」的连线。把外部上游也连过来会凭空多出
             一串参考关系（复制出来的图突然以别人的素材为首帧），比不连更糟。 */
          (s.connections || []).slice().forEach((c) => {
            if (map[c.from] && map[c.to]) {
              s.connections.push({ id: uid() + '_c', from: map[c.from], to: map[c.to] });
            }
          });
        }
        commit(s);
        return { ok: true, copied: made.length, node_ids: made };
      }
      case 'node.group': {
        const ids = (Array.isArray(args.node_ids) && args.node_ids.length
          ? args.node_ids : [args.node_id]).map(String).filter(Boolean);
        if (!ids.length) throw new Error('node_ids 必填');
        ids.forEach((id) => findNodeIn(s, id));
        if (!s.canvas) throw new Error('画布还没载入，暂不能分组');
        /* 分组只写在 settings.canvasGroups 里（服务端 save_nodes 只透传 settings），
           节点对象一字不改——这是 canvas-groups.js 定的唯一真源，别另起一份。 */
        const settings = (s.canvas.settings = s.canvas.settings || {});
        const groups = Array.isArray(settings.canvasGroups)
          ? settings.canvasGroups : (settings.canvasGroups = []);
        const name = String(args.name || `分组 ${groups.length + 1}`);
        groups.forEach((g) => {
          g.nodeIds = (g.nodeIds || []).filter((id) => !ids.includes(id));
        });
        for (let i = groups.length - 1; i >= 0; i -= 1) {
          if (!(groups[i].nodeIds || []).length) groups.splice(i, 1);
        }
        const COLORS = ['#6f8dff', '#39b98a', '#e79a3c', '#b483ff', '#ef6b8a', '#3fb6d8'];
        const used = groups.map((g) => String(g.color || ''));
        const color = COLORS.find((c) => !used.includes(c)) || COLORS[groups.length % COLORS.length];
        const group = { id: uid(), name, color, nodeIds: ids.slice(), ts: Date.now() };
        groups.push(group);
        /* 组框的绘制归 canvas-groups.js：自己不画，只让它重算一次包围盒 */
        try { if (window.__grp && window.__grp.sync) window.__grp.sync(); } catch (err) { /* 组件未加载 */ }
        commit(s);
        return { ok: true, group_id: group.id, name, count: ids.length };
      }
      case 'assets.save': {
        const ids = (Array.isArray(args.node_ids) && args.node_ids.length
          ? args.node_ids : [args.node_id || s.selId]).map(String).filter(Boolean);
        if (!ids.length) throw new Error('node_ids 必填（或先选中一个节点）');
        const saved = [];
        const skipped = [];
        for (const id of ids) {
          const n = findNodeIn(s, id);
          /* 产物地址三种来源都认：最终产物 / 生成结果首图 / 节点上的 images。
             都没有就是「还没出东西」，如实跳过，不要入库一条空记录。 */
          const first = (n.images || [])[0];
          const url = String((ab() && ab().nodeFinalUrl ? ab().nodeFinalUrl(n) : '')
            || n.finalUrl || urlOf(first) || '');
          if (!url) { skipped.push({ node_id: id, reason: '还没有产物' }); continue; }
          const body = { url, prompt: promptOf(n).slice(0, 4000), source: 'canvas',
            name: nodeName(n) || undefined, tags: Array.isArray(args.tags) ? args.tags : [] };
          const data = await postJson(`${API}/hooks/capture`, body);
          const asset = data.asset || {};
          saved.push({ node_id: id, asset_id: data.id || asset.id || '', url: data.url || asset.url || url });
        }
        if (!saved.length) throw new Error('这些节点都还没有产物，没什么可存的');
        return { ok: true, saved, skipped };
      }
      case 'node.generate_many': {
        const ids = (Array.isArray(args.node_ids) && args.node_ids.length
          ? args.node_ids : [args.node_id]).map(String).filter(Boolean);
        if (!ids.length) throw new Error('node_ids 必填');
        const rows = [];
        const jobs = [];
        const t0 = Date.now();
        /* 一个个提交：生成入口读的是 state.panelId，同时点等于用同一个面板互相覆盖
           （页面上也只有 #runBtn 一个按钮）。提交完再统一等，别边提边等。 */
        for (const id of ids) {
          const n = findNodeIn(s, id);
          const base = probeOut(n);
          const out = await startOne(s, n);
          rows.push({ node_id: n.id, name: nodeName(n), ok: out.ok, note: out.note || '已排队' });
          if (out.ok) jobs.push({ id: n.id, name: nodeName(n), base });
        }
        commit(s);
        const queued = rows.filter((r) => r.ok).length;
        const secs = waitSeconds(args, WAIT_DEFAULT);
        if (!secs || !jobs.length) {
          return { ok: queued > 0, queued, failed: rows.length - queued, rows };
        }
        const w = await waitRuns(s, jobs, { wait: secs,
          onTick: (c) => reportWait(waitLine('等出片', c, t0)) });
        const byId = new Map(w.done.concat(w.failed).map((r) => [r.node_id, r]));
        rows.forEach((row) => {
          const hit = byId.get(row.node_id);
          if (hit && hit.ok) { row.status = 'done'; row.url = hit.url; }
          else if (hit) { row.status = 'failed'; row.error = hit.error; }
          else if (row.ok) row.status = 'pending';
        });
        return { ok: queued > 0, queued, failed: rows.length - queued, rows,
          done: w.done.length, missing: rows.length - w.done.length,
          timed_out: w.timedOut, aborted: w.aborted };
      }
      case 'flow.batch': {
        const shots = Array.isArray(args.shots) ? args.shots : [];
        if (!shots.length) throw new Error('shots 不能为空（每项至少要有 prompt）');
        if (shots.length > 24) throw new Error('一次最多 24 个镜头，多了请分两批');
        let stages = (Array.isArray(args.stages) ? args.stages : [])
          .map(String).filter((x) => x === 'image' || x === 'video');
        /* 没写 stages = 只建视频节点（老口径）；写 ['image','video'] 才是首帧 + 成片两段 */
        if (!stages.length) stages = ['video'];
        const hasImage = stages.includes('image');
        const spot = batchAnchor(s, hasImage, shots.length);
        const baseX = Math.round(Number.isFinite(Number(args.x)) ? Number(args.x) : spot.x);
        const baseY = Math.round(Number.isFinite(Number(args.y)) ? Number(args.y) : spot.y);
        const refs = (Array.isArray(args.reference_ids) ? args.reference_ids : [])
          .map(String).filter((id) => (s.nodes || []).some((n) => n.id === id));
        const made = [];
        shots.forEach((shot, i) => {
          const text = String((shot && shot.prompt) || '').trim();
          if (!text) throw new Error(`第 ${i + 1} 个镜头缺 prompt`);
          const name = String(shot.name || `镜头 ${i + 1}`);
          const rowY = Math.round(baseY + i * 340);
          let imageNode = null;
          if (hasImage) {
            imageNode = createNodeLocal(s, 'image', { text, name: `${name} · 首帧` });
            imageNode.x = baseX;
            imageNode.y = rowY;
          }
          /* 提示词必须写在生成节点自己身上：上游的提示词卡只是草稿，不参与生成。 */
          const videoNode = createNodeLocal(s, 'video', hasImage ? { name } : { text, name });
          if (hasImage) {
            if (h3()) h3().setPromptOf(videoNode, text);
            else videoNode.prompt = text;
          }
          videoNode.x = Math.round(baseX + (hasImage ? 470 : 0));
          videoNode.y = rowY;
          if (imageNode) linkNodes(s, imageNode.id, videoNode.id);
          refs.forEach((id) => linkNodes(s, id, (imageNode || videoNode).id));
          const params = {};
          if (shot.duration != null) params.duration = shot.duration;
          if (shot.aspectRatio) params.aspectRatio = shot.aspectRatio;
          if (Object.keys(params).length) {
            applyParams(videoNode, params);
            if (imageNode) applyParams(imageNode, { aspectRatio: params.aspectRatio });
          }
          made.push({ name, image_id: imageNode ? imageNode.id : '',
            video_id: videoNode.id, prompt: text.slice(0, 40) });
        });
        commit(s);
        const view = frameNodes(s, made.map((row) => findNodeIn(s, row.video_id))
          .concat(made.filter((row) => row.image_id).map((row) => findNodeIn(s, row.image_id))));
        let queued = 0;
        const t0 = Date.now();
        const secs = waitSeconds(args, WAIT_DEFAULT);
        let ran = null;
        const fails = [];   // 每条失败都要带原因：只说「有几个没出」等于没说
        if (args.auto_run) {
          /* 有首帧阶段就先跑首帧：视频节点此时还没有上游图，
             一起提交会被页面按「缺参考」拦掉。 */
          const stage1 = [];
          for (const row of made) {
            const node = findNodeIn(s, row.image_id || row.video_id);
            row.first_id = node.id;
            const base = probeOut(node);
            const out = await startOne(s, node);
            row.first_ok = !!out.ok;
            if (out.ok) { queued += 1; stage1.push({ id: node.id, name: row.name, base }); }
          }
          if (secs && stage1.length) {
            const w1 = await waitRuns(s, stage1, { wait: secs,
              onTick: (c) => reportWait(waitLine(hasImage ? '等首帧' : '等出片', c, t0)) });
            const hit1 = new Map(w1.done.map((r) => [r.node_id, r]));
            const bad1 = new Map(w1.failed.map((r) => [r.node_id, r]));
            made.forEach((row) => {
              const hit = hit1.get(row.first_id);
              const bad = bad1.get(row.first_id);
              if (hit) {
                if (row.image_id) row.image_url = hit.url; else row.video_url = hit.url;
                row.state = row.image_id ? '首帧好' : '出片';
              } else if (bad) {
                row.state = '没出片';
                row.error = bad.error;
                fails.push({ name: row.name, node_id: row.first_id, error: bad.error });
              } else if (row.first_ok) row.state = '没出片（还在跑）';
            });
            /* 首帧回来了就接着跑成片：整条链在**一次调用**里走完，
               否则用户还得再说一句「继续」，那就不算闭环。 */
            if (hasImage && stages.includes('video') && w1.done.length) {
              const stage2 = [];
              for (const hit of w1.done) {
                const row = made.find((r) => r.image_id === hit.node_id);
                if (!row) continue;
                const vnode = findNodeIn(s, row.video_id);
                const base = probeOut(vnode);
                const out = await startOne(s, vnode);
                if (out.ok) stage2.push({ id: vnode.id, name: row.name, base });
                else row.state = '成片没起来';
              }
              if (stage2.length) {
                const w2 = await waitRuns(s, stage2, { wait: secs,
                  onTick: (c) => reportWait(waitLine('等成片', c, t0)) });
                const hit2 = new Map(w2.done.map((r) => [r.node_id, r]));
                const bad2 = new Map(w2.failed.map((r) => [r.node_id, r]));
                made.forEach((row) => {
                  const hit = hit2.get(row.video_id);
                  const bad = bad2.get(row.video_id);
                  if (hit) { row.video_url = hit.url; row.state = '成片好'; }
                  else if (bad) {
                    row.state = '成片没出';
                    row.error = bad.error;
                    fails.push({ name: row.name, node_id: row.video_id, error: bad.error });
                  } else if (row.state === '首帧好') row.state = '成片还在跑';
                });
                ran = { first: w1.done.length, video: w2.done.length, queued,
                  pending: w1.pending.length + w2.pending.length,
                  timedOut: w1.timedOut || w2.timedOut, aborted: w1.aborted || w2.aborted };
              } else {
                ran = { first: w1.done.length, video: 0, queued,
                  pending: w1.pending.length, timedOut: w1.timedOut, aborted: w1.aborted };
              }
            } else {
              ran = { first: w1.done.length, video: 0, queued,
                pending: w1.pending.length, timedOut: w1.timedOut, aborted: w1.aborted };
            }
          }
        }
        const madeGood = made.filter((row) => row.state === '成片好' || row.state === '出片').length;
        return { ok: true, count: made.length, shots: made, stages, view,
          auto_run: queued, ran, made: madeGood, failed: fails,
          aborted: !!(ran && ran.aborted),
          note: !args.auto_run ? ''
            : (ran ? (ran.timedOut ? '等到超时，还没全出片；剩下的还在跑'
              : (madeGood >= made.length ? ''
                : (fails.length ? '有镜头没出片：' + fails[0].error
                  : '还有镜头在跑，没等到产物')))
              : (hasImage && stages.includes('video')
                ? '首帧已排队，视频等图回来再跑' : '')) };
      }
      case 'sys.check': {
        /* agent 自诊断（学 dsh 的 deploy_check）：后端聚合执行端状态 + 最近失败任务，
           每条问题带修法。生成异常时模型先调这个，不再空口道歉。 */
        const lim = Math.min(10, Math.max(1, Number(args.limit) || 3));
        return await apiJson(`${API}/agents/syscheck?limit=${lim}`);
      }
      case 'h3.lint': {
        /* 出稿后的确定性体检：不花模型 token，也不改画布。
           只回 FAIL/WARN 的条数与前若干条，整份 detail 太长约模型也读不完。 */
        const text = String(args.text || '');
        if (!text.trim()) throw new Error('text 必填');
        const body = { text };
        if (args.duration != null && args.duration !== '') body.duration = Number(args.duration);
        if (args.aspect) body.aspect = String(args.aspect);
        const data = await postJson(`${API}/h3/lint`, body);
        return { ok: data.ok !== false, title: data.headline || '机检完成',
          summary: data.headline || '', counts: data.counts || {},
          fails: (data.fails || []).slice(0, 12),
          warns: (data.warns || []).slice(0, 12) };
      }
      case 'pipeline.start': {
        /* 一次执行 = 从这一步跑到那一步：不填 = 整跑，填 only_step = 只跑一步，
           填 stop_after = 跑到这步为止。不另开「跑下一步」的工具，
           否则三种意图要三套停止条件，迟早长歪。 */
        const pid = String(args.pipeline_id || '').trim();
        if (!pid) throw new Error('pipeline_id 必填（取 /pipelines 里配好的流程 id）');
        if (!state.canvasId) throw new Error('当前没有画布：流水线必须挂在某张画布上');
        const made = await postJson(`${API}/pipeline-runs`, {
          pipeline_id: pid, canvas_id: state.canvasId,
          source: String(args.source || ''),
        });
        const only = String(args.only_step || '').trim();
        await postJson(`${API}/pipeline-runs/${made.run.id}/start`, {
          only_step: only,
          stop_after: only ? '' : String(args.stop_after || '').trim(),
        });
        // 把面板拉起来：执行在后端线程，用户能不能「看见过程」全靠这块面板。
        // 不自动打开的话，工具卡一收起，屏幕上就只剩「执行中」三个字。
        if (window.__runPanel) window.__runPanel.open(made.run.id);
        const run = await waitRun(made.run.id, 2500);
        return runSummary(run);
      }
      case 'pipeline.status': {
        const id = String(args.run_id || '').trim();
        if (id) {
          const run = await apiJson(`${API}/pipeline-runs/${id}`);
          if (window.__runPanel) window.__runPanel.open(id);
          return runSummary(run);
        }
        if (!state.canvasId) throw new Error('当前没有画布；要查具体执行请给 run_id');
        const lim = Math.min(20, Math.max(1, Number(args.limit) || 5));
        const data = await apiJson(
          `${API}/pipeline-runs?canvas_id=${encodeURIComponent(state.canvasId)}&limit=${lim}`);
        return { ok: true, runs: (data.runs || []).map((r) => ({
          run_id: r.id, pipeline: r.pipeline_name || '', status: r.status,
          cursor: r.cursor, total: r.total, error: r.error || '',
          waiting: r.waiting_step
            ? { step_id: r.waiting_step.id, why: r.waiting_step.waiting,
                note: (r.waiting_step.gate && r.waiting_step.gate.note) || '' }
            : null,
        })) };
      }
      case 'pipeline.confirm': {
        const id = String(args.run_id || '').trim();
        const sid = String(args.step_id || '').trim();
        if (!id || !sid) throw new Error('run_id 与 step_id 都必填');
        const act = String(args.action || 'approve');
        if (['approve', 'keep', 'rerun'].indexOf(act) < 0) {
          throw new Error('action 只能是 approve / keep / rerun');
        }
        const body = { step_id: sid, action: act };
        if (args.edits && typeof args.edits === 'object') body.edits = args.edits;
        await postJson(`${API}/pipeline-runs/${id}/confirm`, body);
        return runSummary(await waitRun(id, 2500));
      }
      /* ---------------- 媒体工具（界面同一套实现） ----------------
         全部走「产物 = 新派生节点 + 连线，原素材不动」的 R2 口径。
         旋转/翻转/裁剪/截帧在本地（canvas 烘焙或后端 ffmpeg）几秒内完成；
         插帧/放大是 ComfyUI 任务：这里只回 task_id，跟结果用 generation_status。 */
      case 'media.op': {
        const op = String(args.op || '').trim();
        if (!MEDIA_OPS[op]) {
          throw new Error(`op 只能是 ${Object.keys(MEDIA_OPS).join(' / ')}`);
        }
        const mt = needMediaBridge();
        const n = resolveNode(args);
        if (mediaKindOfNode(n) !== 'image') throw new Error('旋转 / 翻转只支持图片节点（image / output）');
        if (!mediaUrlOf(n)) throw new Error('这个节点还没有图片');
        const made = await mt.runImageOp(n, op);
        if (!made) throw new Error('图片处理没有产出节点（看页面上的报错提示）');
        commit(s);
        return { ok: true, op, node_id: n.id, new_node_id: made.id, name: nodeName(made) };
      }
      case 'media.crop': {
        const rect = args.rect && typeof args.rect === 'object' ? args.rect : null;
        if (!rect) throw new Error('rect 必填：{ x, y, w, h }（原图像素坐标）');
        const mt = needMediaBridge();
        const n = resolveNode(args);
        if (mediaKindOfNode(n) !== 'image') throw new Error('裁剪只支持图片节点（image / output）');
        if (!mediaUrlOf(n)) throw new Error('这个节点还没有图片');
        const made = await mt.runCropOp(n, rect);
        if (!made) throw new Error('裁剪没有产出节点（看页面上的报错提示）');
        commit(s);
        return { ok: true, rect, node_id: n.id, new_node_id: made.id, name: nodeName(made) };
      }
      case 'media.frame': {
        const at = ['first', 'last', 'time'].includes(String(args.at)) ? String(args.at) : 'first';
        const seconds = Number(args.seconds);
        if (at === 'time' && !(seconds >= 0)) {
          throw new Error('at="time" 时必须给 seconds（原片时间轴上的秒数）');
        }
        const mt = needMediaBridge();
        const n = resolveNode(args);
        if (mediaKindOfNode(n) !== 'video') throw new Error('截帧只支持视频节点（minimax）');
        if (!mediaUrlOf(n)) throw new Error('这个节点还没有视频');
        const made = await mt.runFrameOp(n, at, seconds || 0);
        if (!made) throw new Error('截帧没有产出节点（看页面上的报错提示）');
        commit(s);
        return { ok: true, at, seconds: at === 'time' ? seconds : null,
          node_id: n.id, new_node_id: made.id, name: nodeName(made) };
      }
      case 'media.interpolate': {
        /* 与 __mt.interpolate 同口径：只认 2 / 3，越界落 2（不是夹到 3） */
        const mult = Number(args.multiplier) === 3 ? 3 : 2;
        const mt = needMediaBridge();
        const n = resolveNode(args);
        if (mediaKindOfNode(n) !== 'video') throw new Error('插帧只支持视频节点（minimax）');
        if (!mediaUrlOf(n)) throw new Error('这个节点还没有视频');
        /* interpolate 自己建占位节点并开始轮询（占位卡上有进度）；任务号在
           ph.pending.taskId 上，提交失败时它把占位撤掉并抛错。 */
        const ph = await mt.interpolate(n, mult);
        if (!ph || !ph.pending || !ph.pending.taskId) {
          throw new Error('插帧任务没起来（看页面上的报错提示）');
        }
        commit(s);
        return { ok: true, multiplier: mult, node_id: n.id, new_node_id: ph.id,
          task_id: ph.pending.taskId, name: nodeName(ph),
          note: '插帧已提交，进度在占位卡上；结果用 generation_status{task_id} 查' };
      }
      case 'media.upscale': {
        const scale = Number(args.scale) === 3 ? 3 : 2;
        const h = h3();
        if (!h || typeof h.submitVosr2 !== 'function') {
          throw new Error('放大通道没就绪（页面可能还是旧版，刷新画布再试）');
        }
        const n = resolveNode(args);
        /* 目录里的放大模板（builtin/upscale-vosr2-seedvr2）只吃图片：
           视频没有放大工具，如实拒绝，不能让提交假装成功。 */
        if (mediaKindOfNode(n) === 'video') {
          throw new Error('视频放大暂无工具（目录里的放大模板只支持图片）');
        }
        const url = mediaUrlOf(n);
        if (!url) throw new Error('这个节点还没有可放大的产物');
        const submitted = await h.submitVosr2(n.id, scale, url);
        commit(s);
        /* 收尾放页面后台：finishVosr2 等任务 → 落新节点 → 清 pending。
           pending 队列里有记录，页面刷新后 resumeVosr2Pending 也能接回 ——
           与插帧的 trackPending 同一口径，agent 断开不影响出片。 */
        Promise.resolve(h.finishVosr2(submitted.taskId))
          .catch(() => { /* 失败细节 pending 恢复链与页面上已可见，这里不再重复 */ });
        return { ok: true, scale, node_id: n.id, task_id: submitted.taskId,
          kind: submitted.kind,
          note: '放大已提交（ComfyUI），结果用 generation_status{task_id} 查；'
            + '出片后新节点自动落在原节点旁' };
      }
      default:
        throw new Error(`未知工具 ${name}`);
    }
  }

  /* 工具名 → 能力分组（read / write / delete）。
     后端 `/api/agents` 与 `/api/agents/state` 下发的是**扁平表**
     `{ "node.get": "read" }`，而这里以前按 `{ read: ["node.get"] }` 去找，
     于是每个名字都匹配不上 —— 表现就是「连 node.get 都说未支持」，而且报错还
     建议它改用 node.get。两种形态都认：这种故障一旦复发是全体失灵，代价太大。 */
  function groupOf(name) {
    const groups = state.tools || {};
    const key = String(name || '');
    if (!key) return '';
    for (const group of Object.keys(groups)) {
      const value = groups[group];
      if (typeof value === 'string') {
        if (group === key) return value;
        continue;
      }
      if (Array.isArray(value) && value.includes(key)) return group;
    }
    return '';
  }

  /* 当前真正可用的工具名（错误提示要报「能用什么」，不能报一句猜的）。 */
  function toolNames() {
    const groups = state.tools || {};
    const names = [];
    for (const group of Object.keys(groups)) {
      const value = groups[group];
      if (typeof value === 'string') names.push(group);
      else if (Array.isArray(value)) names.push(...value.map(String));
    }
    return names;
  }

  function isAllowed(name) {
    const group = groupOf(name);
    if (!group) return false;
    const caps = (currentAgent() || {}).capabilities || { read: true, write: true, delete: false };
    return caps[group] !== false && !(group === 'delete' && !caps.delete);
  }

  /* ------------------------------ 消息与工具协议 ------------------------------ */

  /* 通用轻量代码着色：只处理安全转义后的 token，不引 Prism / highlight.js。 */
  function highlightCode(source, lang) {
    let text = String(source || '');
    if (String(lang || '').toLowerCase() === 'json') {
      try { text = JSON.stringify(JSON.parse(text), null, 2); } catch (err) { /* 原样显示 */ }
    }
    const rx = /((?:\/\/[^\n]*|#[^\n]*|\/\*[\s\S]*?\*\/))|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|\b(const|let|var|function|return|if|else|elif|for|while|class|new|await|async|import|from|export|def|try|except|catch|finally|type|interface)\b|\b(true|false|null|None|True|False|undefined)\b|\b(\d+(?:\.\d+)?)\b/g;
    let out = '';
    let last = 0;
    let match;
    while ((match = rx.exec(text)) !== null) {
      out += esc(text.slice(last, match.index));
      const cls = match[1] ? 'com' : match[2] ? 'str' : match[3] ? 'kw' : match[4] ? 'bool' : 'num';
      out += `<span class="tok-${cls}">${esc(match[0])}</span>`;
      last = match.index + match[0].length;
    }
    out += esc(text.slice(last));
    return out;
  }

  function codeBlockHtml(code, lang) {
    const type = String(lang || '').toLowerCase();
    const label = type || 'text';
    return '<figure class="ag-code"><figcaption><span>' + esc(label) + '</span></figcaption>'
      + '<pre><code class="lang-' + esc(label) + '">' + highlightCode(code, type) + '</code></pre></figure>';
  }

  function inlineMarkdown(text) {
    const parts = [];
    const marked = String(text || '').replace(/`([^`]+)`/g, (all, code) => {
      parts.push(`<code>${code}</code>`);
      return `\u0000C${parts.length - 1}\u0000`;
    });
    return marked
      .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
      .replace(/(^|[\s(（])\*([^*\n]+)\*/g, '$1<em>$2</em>')
      .replace(/\u0000C(\d+)\u0000/g, (all, idx) => parts[Number(idx)] || '');
  }

  function tableHtml(header, rows) {
    const cells = (line) => line.replace(/^\s*\|/, '').replace(/\|\s*$/, '')
      .split('|').map((cell) => inlineMarkdown(cell.trim()));
    const head = cells(header).map((cell) => `<th>${cell}</th>`).join('');
    const body = rows.map((row) => '<tr>' + cells(row).map((cell) => `<td>${cell}</td>`).join('') + '</tr>').join('');
    return '<div class="ag-table-wrap"><table><thead><tr>' + head
      + '</tr></thead><tbody>' + body + '</tbody></table></div>';
  }

  function pushLines(out, kind, lines, blocks) {
    if (!lines.length) return;
    if (kind === 'paragraph') {
      out.push('<p>' + lines.map(inlineMarkdown).join('<br>') + '</p>');
    } else if (kind === 'quote') {
      out.push('<blockquote>' + lines.map((line) => inlineMarkdown(line.replace(/^\s*>\s?/, ''))).join('<br>') + '</blockquote>');
    } else if (kind === 'code') {
      out.push(lines.map((line) => line.replace(/^\u0000B(\d+)\u0000$/, (all, idx) => blocks[Number(idx)] || '')).join(''));
    }
  }

  function mdToHtml(raw) {
    const blocks = [];
    let text = String(raw || '').replace(/```([A-Za-z0-9_-]*)\r?\n?([\s\S]*?)```/g, (all, lang, code) => {
      blocks.push(codeBlockHtml(code.replace(/^\r?\n/, ''), lang));
      return `\n\u0000B${blocks.length - 1}\u0000\n`;
    });
    const lines = esc(text).split(/\r?\n/);
    const out = [];
    for (let i = 0; i < lines.length;) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      if (/^\u0000B\d+\u0000$/.test(line.trim())) {
        pushLines(out, 'code', [line.trim()], blocks); i++; continue;
      }
      const heading = line.match(/^\s{0,3}(#{1,4})\s+(.+)$/);
      if (heading) {
        out.push(`<h${Math.min(4, heading[1].length + 1)}>${inlineMarkdown(heading[2])}</h${Math.min(4, heading[1].length + 1)}>`);
        i++; continue;
      }
      if ((line.includes('|') && i + 1 < lines.length && /^\s*\|?\s*:?-{3,}[^]*?\|/.test(lines[i + 1]))
        || (line.includes('|') && i + 1 < lines.length && /^\s*\|?\s*[-: |]+\|?\s*$/.test(lines[i + 1]))) {
        const rows = [line, lines[i + 1]];
        i += 2;
        while (i < lines.length && lines[i].includes('|') && lines[i].trim()) rows.push(lines[i++]);
        out.push(tableHtml(rows[0], rows.slice(2)));
        continue;
      }
      if (/^\s{0,3}>\s?/.test(line)) {
        const quote = [];
        while (i < lines.length && /^\s{0,3}>\s?/.test(lines[i])) quote.push(lines[i++]);
        pushLines(out, 'quote', quote, blocks); continue;
      }
      if (/^\s{0,3}[-*]\s+/.test(line)) {
        const list = [];
        while (i < lines.length && /^\s{0,3}[-*]\s+/.test(lines[i])) list.push(lines[i++].replace(/^\s{0,3}[-*]\s+/, ''));
        out.push('<ul>' + list.map((row) => `<li>${inlineMarkdown(row)}</li>`).join('') + '</ul>');
        continue;
      }
      if (/^\s{0,3}\d+\.\s+/.test(line)) {
        const list = [];
        while (i < lines.length && /^\s{0,3}\d+\.\s+/.test(lines[i])) list.push(lines[i++].replace(/^\s{0,3}\d+\.\s+/, ''));
        out.push('<ol>' + list.map((row) => `<li>${inlineMarkdown(row)}</li>`).join('') + '</ol>');
        continue;
      }
      const paragraph = [];
      while (i < lines.length && lines[i].trim() && !/^\s{0,3}(#{1,4}\s|[-*]\s|\d+\.\s|>\s?)/.test(lines[i])
        && !/^\u0000B\d+\u0000$/.test(lines[i].trim())) paragraph.push(lines[i++]);
      pushLines(out, 'paragraph', paragraph, blocks);
    }
    return out.join('');
  }
  /* 常见模型会按自然语言造工具名；这里先归一到协议名，避免被误报成“没权限”。 */
  const TOOL_ALIASES = {
    'get_node': 'node.get', 'read_node': 'node.get', 'list_nodes': 'node.list',
    'create_node': 'node.create', 'add_node': 'node.create',
    'move_node': 'node.move', 'update_node_position': 'node.move',
    'connect_nodes': 'node.connect', 'connect_node': 'node.connect',
    'generate': 'node.generate', 'delete_node': 'node.delete',
  };

  function parseToolCalls(text) {
    const re = /```agent-tool\s*([\s\S]*?)```/g;
    const calls = [];
    let hit;
    while ((hit = re.exec(text)) !== null) {
      try {
        const obj = JSON.parse(hit[1].trim());
        if (obj && typeof obj.tool === 'string') {
          const name = TOOL_ALIASES[obj.tool] || obj.tool;
          calls.push({ name, args: obj.args || {}, status: 'pending', result: null });
        }
      } catch (err) { /* 半个块 / 坏 JSON，忽略 */ }
    }
    return { text: text.replace(re, '').trim(), calls };
  }

  /* ------------------------- 步骤时间线（阶段 2） -------------------------
   * 步骤卡的价值不在组件，在**每一步都回答三件事**：
   *   做了什么（标题）、动到了谁（字段）、现在什么状态（徽标）。
   * 以前只有一张 JSON 卡，用户得自己从 {"ok":true,"node_id":"n3"} 里读结论，
   * 读一条回复等于读五段花括号。现在的规矩：默认只显示结论，原始参数与返回
   * 折在 <details> 里——要追责才展开。
   * 卡片按**发生顺序**和正文交错排在同一个气泡里（blocks 序列），
   * 所以「先说一句 → 调工具 → 再说结论」的时序不会被压成上下两堆。
   */

  const STATUS_TEXT = { pending: '待执行', confirm: '待确认', running: '执行中',
    done: '已执行', error: '失败', blocked: '未授权', skipped: '已跳过',
    server: '服务端' };

  const TOOL_LABEL = {
    'canvas.stats': '读取画布统计', 'node.list': '列出节点', 'node.get': '读取节点',
    'asset.search': '搜索资产', 'prompt.set': '替换提示词', 'prompt.append': '追加提示词',
    'node.create': '新建节点', 'node.move': '移动节点', 'node.rename': '重命名节点',
    'node.connect': '连接节点',
    'node.focus': '聚焦节点', 'node.generate': '触发生成', 'node.delete': '删除节点',
    /* 下面 6 个长期漏在标签表外，卡片标题直接显示协议名（node.set_params 原样怼用户
       脸上），看起来就像「工具坏了」。和 app/agent_protocol.LABELS 保持一致。 */
    'node.set_params': '改生成参数', 'node.copy': '复制节点',
    'node.generate_many': '批量生成', 'flow.batch': '批量建镜头',
    'node.group': '编组节点', 'assets.save': '存入资产库',
    /* 媒体工具：实现只在 canvas-media-tools / h3-canvas 一份，这里只是入口名 */
    'media.op': '图片旋转翻转', 'media.crop': '裁剪图片', 'media.frame': '视频截帧',
    'media.interpolate': '视频插帧', 'media.upscale': '分辨率放大',
    'sys.check': '执行端体检',
    'h3.lint': '提示稿机检',
    'pipeline.start': '开跑流水线',
    'pipeline.status': '查流水线进度',
    'pipeline.confirm': '确认这一步',
    /* 服务端工具（原生 function calling，后端 agent_server_tools）：标签与
       app/agent_protocol.LABELS 保持一致 */
    'listening_status': '执行端体检', 'models_list': '列模型目录',
    'generation_submit': '提交生成任务', 'task_get': '查任务详情',
    'task_list': '列最近任务', 'task_cancel': '取消任务',
    /* 确认卡：只渲染、不执行（见 agent_store.NON_EXECUTABLE_TOOLS）。
       它走的是 ask 事件而不是 step，标签表留着只是为了契约完整。 */
    'ui.ask': '向用户确认',
  };

  /* runTool 真正认的动作名（**不看**助手的能力位）：MCP 的 canvas_tools 报的是
     「画布能做什么」，「这个助手被允许做什么」是另一件事（state.tools + isAllowed），
     两者混用会让外部 agent 看到一份被某个助手配置裁过的清单。
     加 case 时把名字一起加进来；漏写只是清单少一项，工具本身照旧能用。 */
  const AGENT_TOOL_NAMES = [
    'canvas.stats', 'node.list', 'node.get', 'asset.search',
    'prompt.set', 'prompt.append', 'node.create', 'node.move', 'node.rename',
    'node.connect', 'node.focus', 'node.generate', 'node.delete', 'node.set_params',
    'node.copy', 'node.group', 'assets.save', 'node.generate_many', 'flow.batch',
    'media.op', 'media.crop', 'media.frame', 'media.interpolate', 'media.upscale',
    'sys.check', 'h3.lint', 'pipeline.start', 'pipeline.status', 'pipeline.confirm',
  ];
  const AGENT_TOOL_WRITE = new Set([
    'prompt.set', 'prompt.append', 'node.create', 'node.move', 'node.rename',
    'node.connect', 'node.focus', 'node.generate', 'node.delete', 'node.set_params',
    'node.copy', 'node.group', 'assets.save', 'node.generate_many', 'flow.batch',
    'media.op', 'media.crop', 'media.frame', 'media.interpolate', 'media.upscale',
    'pipeline.start', 'pipeline.confirm',
  ]);

  function stepsOf(msg) {
    return ((msg && msg.blocks) || []).filter((b) => b.kind === 'step');
  }

  function textOf(msg) {
    return ((msg && msg.blocks) || []).filter((b) => b.kind === 'text')
      .map((b) => b.text || '').join('');
  }

  /* 卡片上的 data-si 是**块下标**（步骤和正文交错，不能按步骤序号反查）。 */
  function stepAt(msg, index) {
    const block = (msg && msg.blocks || [])[Number(index)];
    return block && block.kind === 'step' ? block : null;
  }

  function nodeRef(id) {
    const s = st();
    const n = s && (s.nodes || []).find((x) => x.id === String(id || ''));
    if (!n) return String(id || '');
    const name = nodeName(n).slice(0, 16);
    return name ? `「${name}」` : String(id);
  }

  /* 每个工具「跑完」给人看的字段。取不到就不显示，绝不显示 undefined。 */

  /* 产物地址一长串塞进卡片会把整行挤爆：只留最后一段文件名，
     完整地址仍在「原始参数与返回」里，要查再展开。 */
  function fileOf(url) {
    const text = String(url || '');
    if (!text) return '';
    const tail = text.split(/[\\/]/).pop() || text;
    return tail.length > 34 ? tail.slice(0, 31) + '…' : tail;
  }
  function resultFields(step) {
    const r = step.result || {};
    const rows = [];
    const push = (label, value) => {
      if (value === undefined || value === null || value === '') return;
      rows.push([label, String(value)]);
    };
    if (step.status === 'error' || step.status === 'blocked') {
      push('原因', step.note || r.error || '未知错误');
      return rows;
    }
    /* 还没跑、等确认、被跳过的步骤没有结果可报。少了这一条，「触发生成」在
       还躺在待执行队列里的时候就会印一句「状态 已提交」——卡片说了谎。 */
    if (!step.result) return rows;
    switch (step.tool) {
      case 'canvas.stats':
        push('节点', r.nodes); push('连线', r.connections);
        push('选中', r.selected ? nodeRef(r.selected) : '无');
        break;
      case 'node.list': push('命中', `${r.total || 0} 个节点`); break;
      case 'node.get': push('节点', r.node ? `${nodeRef(r.node.id)} · ${r.node.type}` : ''); break;
      case 'asset.search': push('命中', `${r.total || 0} 个素材`); break;
      case 'prompt.set': push('节点', nodeRef(r.node_id)); push('字数', r.length); break;
      case 'prompt.append': push('节点', nodeRef(r.node_id)); push('总字数', r.length); break;
      case 'node.create':
        push('新节点', nodeRef(r.node_id));
        push('类型', r.type);
        push('位置', r.x === undefined ? '' : `${r.x}, ${r.y}`);
        break;
      case 'node.move': push('已移动', `${(r.moved || []).length} 个节点`); break;
      case 'node.rename': push('新名称', r.name); break;
      case 'node.connect': push('连线', `${nodeRef(r.from)} → ${nodeRef(r.to)}`); break;
      case 'node.focus': push('聚焦', nodeRef(r.node_id)); break;
      case 'node.generate': {
        /* 三种结局要分开说：出片了 / 还在跑 / 没出片。
           混成一句「已提交」，用户永远不知道要不要再等。 */
        if (r.status === 'done') {
          push('状态', '出片了');
          if (r.url) push('产物', fileOf(r.url));
        } else if (r.status === 'failed') push('原因', r.error || '生成失败');
        else if (r.status === 'pending') push('状态', '还在跑（没等到产物）');
        else push('状态', '已提交，等结果回来');
        break;
      }
      case 'node.delete': push('已删除', nodeRef(r.node_id)); break;
      case 'node.set_params': {
        push('已改', `${r.count || (r.changed || []).length} 个节点`);
        const first = (r.changed || [])[0];
        if (first) {
          push('参数', Object.keys(first.params || {})
            .map((k) => `${k}=${first.params[k]}`).join(' · '));
        }
        if ((r.ignored || []).length) push('未识别', r.ignored.join(', '));
        break;
      }
      case 'node.copy': push('已复制', `${r.copied || 0} 个节点`); break;
      case 'node.group':
        push('分组', r.name); push('成员', `${r.count || 0} 个节点`);
        break;
      case 'assets.save': {
        push('已入库', `${(r.saved || []).length} 条`);
        if ((r.skipped || []).length) push('跳过', `${r.skipped.length} 个（无产物）`);
        break;
      }
      /* 服务端工具：结果统一走 summary 一行，数据本体在「原始参数与返回」里 */
      case 'listening_status': case 'models_list': case 'generation_submit':
      case 'task_get': case 'task_list': case 'task_cancel':
        push('结果', r.summary || ''); break;
      case 'node.generate_many':
        push('已排队', `${r.queued || 0} 个`);
        if (r.failed) push('未起来', `${r.failed} 个`);
        if (r.done) push('出片', `${r.done} 个`);
        if (r.missing) push('没出', `${r.missing} 个`);
        const badRow = (r.rows || []).find((x) => x.status === 'failed');
        if (badRow && badRow.error) push('原因', badRow.error);
        break;
      case 'flow.batch': {
        push('镜头', `${r.count || 0} 个`);
        push('链路', (r.stages || []).join(' → ') || '视频');
        if (r.auto_run) push('已排队', `${r.auto_run} 个`);
        if (r.ran) {
          push('出片', `${r.ran.video || r.ran.first || 0} 个`);
          if (r.ran.pending) push('还在跑', `${r.ran.pending} 个`);
        }
        if ((r.failed || []).length) push('原因', r.failed[0].error);
        break;
      }
      case 'media.op':
        push('操作', MEDIA_OPS[r.op] || r.op || '');
        push('新节点', nodeRef(r.new_node_id));
        break;
      case 'media.crop':
        if (r.rect) push('裁剪', `${r.rect.w}×${r.rect.h}`);
        push('新节点', nodeRef(r.new_node_id));
        break;
      case 'media.frame':
        push('帧', r.at === 'time' ? `${r.seconds}s` : (r.at === 'last' ? '尾帧' : '首帧'));
        push('新节点', nodeRef(r.new_node_id));
        break;
      case 'media.interpolate':
        push('插帧', `×${r.multiplier}`);
        push('新节点', nodeRef(r.new_node_id));
        break;
      case 'media.upscale':
        push('放大', `×${r.scale}`);
        push('任务', r.task_id);
        break;
      default: break;
    }
    return rows;
  }

  const DIFF_LIMIT = 24;

  /* 提示词差异只对齐首尾相同行再做替换，不做 LCS：
     助手改提示词基本是「整段重写」或「末尾追加」，首尾对齐已经够读，
     而全文 LCS 在几千字的提示词上会明显卡顿。 */
  function diffLines(before, after) {
    const a = String(before || '').split(/\r?\n/);
    const b = String(after || '').split(/\r?\n/);
    const rows = [];
    let head = 0;
    while (head < a.length && head < b.length && a[head] === b[head]) {
      rows.push({ t: 'ctx', v: a[head] });
      head += 1;
    }
    let tailA = a.length;
    let tailB = b.length;
    while (tailA > head && tailB > head && a[tailA - 1] === b[tailB - 1]) {
      tailA -= 1;
      tailB -= 1;
    }
    for (let i = head; i < tailA; i += 1) rows.push({ t: 'del', v: a[i] });
    for (let i = head; i < tailB; i += 1) rows.push({ t: 'add', v: b[i] });
    for (let i = tailA; i < a.length; i += 1) rows.push({ t: 'ctx', v: a[i] });
    if (rows.length <= DIFF_LIMIT) return rows;
    return rows.slice(0, DIFF_LIMIT)
      .concat([{ t: 'ctx', v: `…还有 ${rows.length - DIFF_LIMIT} 行` }]);
  }

  /* 审批前就要看到「会改成什么样」——等执行完再显示差异等于没审批。 */
  function stepDiff(step) {
    if (step.tool !== 'prompt.set' && step.tool !== 'prompt.append') return [];
    if (step.status === 'skipped') return [];
    const s = st();
    if (!s) return [];
    const id = String((step.args && step.args.node_id) || s.selId || '');
    const n = (s.nodes || []).find((x) => x.id === id);
    if (!n) return [];
    const before = promptOf(n);
    const text = String((step.args && step.args.text) || '');
    const after = step.tool === 'prompt.set'
      ? text : (before ? `${before}\n${text}` : text);
    if (before === after) return [];
    return diffLines(before, after);
  }

  function jsonPreview(value, limit = 1800) {
    let text = '';
    try { text = JSON.stringify(value, null, 2) || ''; }
    catch (err) { text = String(value || ''); }
    if (text.length > limit) text = text.slice(0, limit) + '\n…已截断';
    return `<pre class="ag-json">${highlightCode(text, 'json')}</pre>`;
  }

  const STEP_ICON = { done: '✓', error: '!', blocked: '⊘', running: '◍',
    skipped: '–', confirm: '?' };

  function stepHtml(step, mi, si) {
    const status = step.status || 'pending';
    const failed = status === 'error' || status === 'blocked';
    /* 正在跑的时候优先显示实时进度：两者并排会在窄面板里互相挤，
       而「1/3 好 · 2 个还在跑」本来就比「3 个镜头」更该看。 */
    const brief = failed || step.live ? '' : (step.brief || '');
    const actions = status === 'confirm'
      ? `<span class="ag-step-acts">`
        + `<button class="ag-mini" data-ag="skipstep" data-mi="${mi}" data-si="${si}">跳过</button>`
        + `<button class="ag-tool-btn" data-ag="runstep" data-mi="${mi}" data-si="${si}">执行</button></span>`
      : '';
    const fields = resultFields(step);
    const diff = stepDiff(step);
    let body = '';
    if (fields.length) {
      body += '<dl class="ag-step-fields">' + fields.map(([k, v]) =>
        `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('') + '</dl>';
    }
    if (diff.length) {
      body += '<div class="ag-diff">' + diff.map((row) =>
        `<div class="ag-dline ${row.t}">${row.t === 'del' ? '−' : row.t === 'add' ? '+' : ' '} `
        + `${esc(row.v)}</div>`).join('') + '</div>';
    }
    /* 失败原因已经作为「原因」字段出现在上面时，不再重复一遍红块。 */
    if (failed && step.note && !fields.length) {
      body += `<div class="ag-step-note">${esc(step.note)}</div>`;
    }
    const hasRaw = (step.args && Object.keys(step.args).length) || step.result;
    const raw = hasRaw
      ? '<details class="ag-step-raw"><summary>原始参数'
        + `${step.result ? '与返回' : ''}</summary>`
        + jsonPreview(step.args || {}, 700)
        + (step.result ? jsonPreview(step.result, 1200) : '') + '</details>'
      : '';
    return `<div class="ag-step s-${esc(status)}" data-mi="${mi}" data-si="${si}">`
      + `<div class="ag-step-head"><i class="ag-step-ico">${STEP_ICON[status] || '·'}</i>`
      + `<b>${esc(step.label || step.tool || '工具')}</b>`
      + (brief ? `<span class="ag-step-brief">${esc(brief)}</span>` : '')
      + (step.live ? `<span class="ag-step-live">${esc(step.live)}</span>` : '')
      + (step.ms ? `<em class="ag-step-ms">${step.ms}ms</em>` : '')
      + `<span class="ag-step-state">${esc(STATUS_TEXT[status] || status)}</span>`
      + actions + '</div>' + body + raw + '</div>';
  }

  /* 只改这一张卡上的进度文字：整条消息 innerHTML 重排会把用户正在选中的
     文字、正在展开的 `<details>` 一起重置，等待期间每秒一次更明显。 */
  function paintStepLive(mi, si, text) {
    if (!el.messages) return;
    const root = el.messages.querySelector(`.ag-step[data-mi="${mi}"][data-si="${si}"]`);
    if (!root) return;
    const head = root.querySelector('.ag-step-head');
    if (!head) return;
    let node = head.querySelector('.ag-step-live');
    if (!node) {
      node = document.createElement('span');
      node.className = 'ag-step-live';
      const chip = head.querySelector('.ag-step-state');
      head.insertBefore(node, chip || null);
    }
    node.textContent = text;
  }

  function blocksHtml(msg, mi) {
    const blocks = msg.blocks || [];
    if (!blocks.length) return '';
    return blocks.map((b, bi) => (b.kind === 'step'
      ? stepHtml(b, mi, bi)
      : `<div class="ag-btext" data-blk="${bi}">${mdToHtml(b.text)}</div>`)).join('');
  }

  function actText(m) {
    const total = stepsOf(m).length;
    if (m.active) return `正在执行第 ${m.active} 步 · 共 ${total} 步`;
    if (m.phase === 'connecting') return '正在连接模型';
    if (m.phase === 'answering') return '正在作答';
    return '正在处理';
  }

  function msgHtml(m, index) {
    if (m.kind === 'tool') return `<div class="ag-note">${esc(m.content || '')}</div>`;
    const who = m.role === 'user' ? '我' : ((currentAgent() && currentAgent().name) || '助手');
    const act = (m.streaming || m.active)
      ? `<div class="ag-act"><span class="ag-act-dot"></span>${esc(actText(m))}</div>` : '';
    const err = m.error ? `<div class="ag-err">${esc(m.error)}</div>` : '';
    const caret = m.streaming ? '<span class="ag-caret" aria-hidden="true"></span>' : '';
    const waiting = stepsOf(m).filter((s) => s.status === 'confirm').length;
    const foot = waiting > 1
      ? '<div class="ag-stepfoot">' + `<span>${waiting} 步等待确认</span>`
        + `<button class="ag-mini" data-ag="skipall" data-mi="${index}">全部跳过</button>`
        + `<button class="ag-primary" data-ag="runall" data-mi="${index}">全部执行</button></div>`
      : '';
    const body = textOf(m);
    /* 挂载的技能：在气泡顶部挂一排小徽标，翻记录时看得出「这句是带着哪些技能发的」 */
    const skillTags = (m.role === 'user' && Array.isArray(m.skills) && m.skills.length)
      ? '<div class="ag-msg-skills">' + m.skills.map((sid) => {
          const hit = (state.skillBox.list || []).find((row) => row.id === sid);
          return `<span class="ag-msg-skill">⚡ ${esc(hit ? hit.name : String(sid).replace(/^skill\./, ''))}</span>`;
        }).join('') + '</div>'
      : '';
    const actions = (body && !m.streaming)
      ? '<div class="ag-msg-actions">'
        + `<button class="ag-action" data-ag="copy" data-mi="${index}">复制</button>`
        + `<button class="ag-action" data-ag="quote" data-mi="${index}">引用</button>`
        + (m.role === 'assistant'
          ? `<button class="ag-action" data-ag="reask" data-mi="${index}">重问</button>` : '')
        + '</div>'
      : '';
    return `<div class="ag-msg ${m.role}" data-mid="${esc(m.id)}">`
      + `<div class="ag-who">${esc(who)}</div>${act}`
      + skillTags
      + `<div class="ag-bubble"><div class="ag-bubble-text">${blocksHtml(m, index)}${caret}</div>`
      + foot + err + actions + '</div></div>';
  }

  function renderMessages() {
    if (!el.messages) return;
    if (el.quick) el.quick.hidden = state.messages.length > 0;
    const stick = isNearBottom() || el.messages.dataset.forceBottom === '1';
    if (!state.messages.length) {
      el.messages.innerHTML = state.agents.length
        ? '<div class="ag-empty"><b>可以从下面一个问题开始</b><br>'
          + '我可以读画布、改提示词、建节点、连线或触发生成。</div>'
        : '<div class="ag-empty"><b>还没有配置 AI 助手</b><br>点右上角齿轮，填一个 API 地址、Key 和模型就能用。'
          + '<br><button class="ag-primary" data-ag="manage">配置第一个助手</button></div>';
    } else {
      el.messages.innerHTML = state.messages.map(msgHtml).join('');
    }
    el.messages.dataset.forceBottom = '0';
    scrollMessages(stick);
  }

  /* 流式增量只补最后一个文本块，不重排整条消息——
     每来一个字就 innerHTML 整棵树，长回答会肉眼可见地卡。 */
  let flushRaf = 0;

  function scheduleFlush(msg, index) {
    if (flushRaf) return;
    flushRaf = requestAnimationFrame(() => {
      flushRaf = 0;
      patchStreaming(msg, index);
      scrollMessages();
    });
  }

  function patchStreaming(msg, index) {
    const host = el.messages && el.messages.querySelector(`[data-mid="${msg.id}"] .ag-bubble-text`);
    if (!host) { renderMessages(); return; }
    const last = msg.blocks[msg.blocks.length - 1];
    const bi = msg.blocks.length - 1;
    if (last && last.kind === 'text') {
      const cell = host.querySelector(`[data-blk="${bi}"]`);
      if (cell) {
        cell.innerHTML = mdToHtml(last.text);
        return;
      }
    }
    host.innerHTML = blocksHtml(msg, index)
      + (msg.streaming ? '<span class="ag-caret" aria-hidden="true"></span>' : '');
  }

  function autosizeInput() {
    if (!el.text) return;
    el.text.style.height = 'auto';
    el.text.style.height = `${Math.min(180, Math.max(62, el.text.scrollHeight))}px`;
  }

  function usePrompt(text) {
    if (!el.text) return;
    el.text.value = String(text || '');
    autosizeInput();
    el.text.focus();
  }

  /* ------------------------------ 消息与步骤执行 ------------------------------ */

  function pushText(msg, delta) {
    const text = String(delta || '');
    if (!text) return;
    const last = msg.blocks[msg.blocks.length - 1];
    if (last && last.kind === 'text') last.text += text;
    else msg.blocks.push({ kind: 'text', text });
    msg.content = (msg.content || '') + text;
  }

  function pushStep(msg, event) {
    msg.blocks.push({
      kind: 'step', tool: String(event.tool || ''), label: String(event.label || ''),
      brief: String(event.brief || ''), args: event.args || {},
      status: 'pending', result: null, ms: 0, note: String(event.error || ''),
      bad: !!event.bad,
    });
  }

  /* 服务端执行的工具（原生 function calling）：卡片到达时已经执行完。
     status 用 'server' —— 不进 runPending（前端没有这些工具的实现），
     也不进 sendResults（结果已在服务端回喂过模型，再传就是重复）。 */
  function pushServerStep(msg, event) {
    msg.blocks.push({
      kind: 'step', tool: String(event.tool || ''), label: String(event.label || ''),
      brief: String(event.brief || ''), args: event.args || {},
      status: 'server', result: { ok: event.ok !== false, summary: event.note || '' },
      ms: 0, note: String(event.note || ''), bad: false,
    });
  }

  function saveSession() {
    if (!state.agentId || !state.canvasId) return;
    const messages = state.messages.filter((m) => !m.kind && (m.role === 'user' || m.role === 'assistant')
      && !m.streaming).map((m) => ({ role: m.role, content: textOf(m) }));
    postJson(`${API}/agents/session`, { canvas_id: state.canvasId,
      agent_id: state.agentId, thread_id: state.threadId, messages })
      /* 标题跟着第一条消息走：存完把左栏刷一遍，不然新任务在侧栏里还叫「新会话」 */
      .then(() => { if (state.desk) loadOverview(); })
      .catch(() => { /* 会话没存上不打断对话 */ });
  }

  /* 一步的执行：权限、能力、异常都在这里收口，卡片状态就地更新。
     不抛给调用方——一轮里有 5 步，第 2 步失败不该让后 3 步全不跑。 */
  async function execStep(step, msg) {
    if (!groupOf(step.tool)) {
      step.status = 'error';
      /* 提示必须报「能用什么」。以前这里写死了「请改用 node.get / node.connect」，
         一旦 node.get 本身被判成未支持，这句话就变成自我矛盾，模型只能反复重试。 */
      const known = toolNames();
      /* 熔断：同一个名字这轮已经被拒过，就别再让模型试 —— 它没有新信息可用，
         重试只会刷出第二张一样的红卡，用户看到的就是「一直在报错」。 */
      const dead = state.deadTools || (state.deadTools = {});
      const repeats = Number(dead[step.tool] || 0);
      dead[step.tool] = repeats + 1;
      step.note = repeats
        ? `「${step.tool}」这一轮已被拒绝，不再重试。可选工具见下：`
          + (known.join(' / ') || '（当前没有可用的画布工具）')
        : `助手返回了未支持的画布工具：${step.tool}。这不是权限问题，`
          + (known.length ? `当前可用的工具是：${known.join(' / ')}` : '当前没有可用的画布工具');
      return;
    }
    if (!isAllowed(step.tool)) {
      step.status = 'blocked';
      step.note = '该助手未开启此工具权限（管理界面可开）';
      return;
    }
    const started = Date.now();
    step.status = 'running';
    renderMessages();
    /* 长任务（等出片）要把进度写回这张卡片：等待期间没有别的反馈，
       只显示「执行中」会让人以为卡死了。 */
    const mi = state.messages.indexOf(msg);
    const si = (msg.blocks || []).indexOf(step);
    step.live = '';
    stepReport = (text) => {
      if (step.live === text) return;
      step.live = text;
      paintStepLive(mi, si, text);
    };
    try {
      step.result = await runTool(step.tool, step.args || {});
      step.status = step.result && step.result.ok === false ? 'error' : 'done';
      /* 用户按了停止：这一步没跑完，但不是失败，别标红 */
      if (step.result && step.result.aborted) {
        step.status = 'skipped';
        step.note = '已停止：这一步没跑完';
      }
    } catch (err) {
      step.status = 'error';
      step.result = { ok: false, error: String((err && err.message) || err) };
    } finally {
      stepReport = null;
      step.live = '';
    }
    step.ms = Date.now() - started;
    renderMessages();
    saveSession();
  }

  function stepResultText(step) {
    const fields = resultFields(step)
      .filter(([label]) => label !== '原因')
      .map(([label, value]) => `${label} ${value}`);
    if (step.status === 'error' || step.status === 'blocked') {
      return step.note || (step.result && step.result.error) || '失败';
    }
    if (step.status === 'skipped') return '用户跳过';
    return fields.join('，') || step.brief || '完成';
  }

  /* 顺序执行待办步骤，每步都当场把卡片点亮——用户看得到「第 2 步在跑」，
     这正是以前那版最缺的东西（旧版一次只跑一步、跑完还要等模型回话）。 */
  async function runPending(msg) {
    if (state.runningMsg) return;
    const steps = stepsOf(msg);
    if (!steps.some((step) => step.status === 'pending')) return;
    state.runningMsg = msg;
    try {
      for (let i = 0; i < steps.length; i += 1) {
        if (state.aborted) break;
        if (steps[i].status !== 'pending') continue;
        msg.active = i + 1;
        renderMessages();
        await execStep(steps[i], msg);
      }
      if (state.aborted) {
        // 点了「停止」就把没跑的步骤标成跳过，别让卡片永远停在「待执行」——
        // 那会让用户以为助手还在后台干活。
        steps.forEach((step) => { if (step.status === 'pending') step.status = 'skipped'; });
      }
    } finally {
      msg.active = 0;
      state.runningMsg = null;
      renderMessages();
    }
    await sendResults(msg);
  }

  /* 把这一轮的执行结果结构化回传。改成传对象而不是把 JSON 贴进用户消息里：
     后端能把它整理成「第 2 步失败：找不到节点」这种人话，
     比让模型自己读嵌套 JSON 准，也不再污染会话正文。 */
  async function sendResults(msg) {
    const done = stepsOf(msg).filter((step) => ['done', 'error', 'blocked', 'skipped']
      .includes(step.status));
    if (!done.length) return;
    if (state.hops >= MAX_ROUNDS) {
      msg.blocks.push({ kind: 'text',
        text: `\n（已连跑 ${MAX_ROUNDS} 轮工具，先停在这里。要继续就再发一句。）` });
      renderMessages();
      return;
    }
    /* 结果带 data（工具返回的结构化数据）：模型跑完 node.list 要能
       看到节点 id、跑完 generate 要能看到产物 URL，否则它只能瞎猜或反问用户。
       摘要给人看，data 给模型用——两头都要。长字符串截 300 字，总量由后端
       result_digest 的 step/data 预算控制。 */
    const results = done.map((step) => {
      const row = { tool: step.tool,
        ok: step.status === 'done', summary: stepResultText(step) };
      if (step.result && typeof step.result === 'object'
        && step.status !== 'skipped') {
        try {
          row.data = JSON.parse(JSON.stringify(step.result, (key, value) =>
            (typeof value === 'string' && value.length > 300
              ? value.slice(0, 300) + '…' : value)));
        } catch (err) { row.data = null; }
      }
      return row;
    });
    state.hops += 1;
    await send('', { internal: true, results });
  }

  /* 流结束：把「待执行 / 待确认」的结论先落到卡片状态上。
     只读工具直接排进队列（读不会破坏画布）；write / delete 在「自动执行」关闭时
     停在待确认——审批要发生在动作之前，不是事后给个撤销按钮。 */
  function finishStream(msg) {
    msg.streaming = false;
    msg.phase = '';
    if (!textOf(msg) && !stepsOf(msg).length) {
      msg.blocks.push({ kind: 'text', text: '（没有收到回复）' });
    }
    /* 兜底：老后端 / 第三方 provider 不切块时，正文里还留着工具块。
       不兜这一下，升级顺序反过来（服务端未更新）就会变成「工具静默消失」。 */
    if (!stepsOf(msg).length && textOf(msg).indexOf('```agent-tool') >= 0) {
      const parsed = parseToolCalls(textOf(msg));
      msg.blocks = [{ kind: 'text', text: parsed.text }];
      parsed.calls.forEach((call) => msg.blocks.push({ kind: 'step', tool: call.name,
        label: TOOL_LABEL[call.name] || call.name, brief: '', args: call.args,
        status: 'pending', result: null, ms: 0, note: '', bad: false }));
      msg.content = parsed.text;
    }
    stepsOf(msg).forEach((step) => {
      if (step.status === 'server') return;   // 服务端工具已执行完，别改回待执行
      if (step.bad) {
        step.status = 'error';
        step.note = step.note || '工具块没读懂，已跳过';
        return;
      }
      const group = groupOf(step.tool);
      if (!group) { step.status = 'pending'; return; }
      step.status = (group === 'write' || group === 'delete') && !state.autoRun
        ? 'confirm' : 'pending';
    });
  }

  async function send(text, opts) {
    const options = opts || {};
    const results = Array.isArray(options.results) ? options.results : [];
    const body = String(text || '').trim();
    if (state.busy && !options.internal) return;
    if (!body && !results.length) return;
    const agent = currentAgent();
    if (!agent) { openConfig(); return; }
    if (!options.internal) state.hops = 0;
    if (!options.internal) state.aborted = false;
    /* 熔断计数按「用户发一句话」为一轮重置：上一句话里被拒的工具名不该连带
       影响下一句（用户可能正是改了问法来绕开它）。 */
    if (!options.internal) state.deadTools = {};
    state.messages.push({ id: uid(), role: 'user', kind: options.internal ? 'tool' : '',
      blocks: [], content: options.internal ? `已执行 ${results.length} 步 · 结果已回传` : body,
      skills: (!options.internal && state.pinned.length) ? state.pinned.slice() : undefined });
    const msg = { id: uid(), role: 'assistant', blocks: [], content: '',
      streaming: true, phase: 'connecting', active: 0, error: '' };
    state.messages.push(msg);
    const index = state.messages.length - 1;
    // 工具结果回传是「同一轮对话的续发」，不抢外层 send 的 busy/controller 所有权
    const ownsBusy = !options.internal;
    if (ownsBusy) state.busy = true;
    state.error = '';
    renderMessages();
    render();
    const controller = new AbortController();
    state.controller = controller;
    try {
      const history = state.messages.slice(0, index - 1)
        .filter((m) => !m.kind && (m.role === 'user' || m.role === 'assistant') && !m.streaming)
        .slice(-24)
        .map((m) => ({ role: m.role, content: textOf(m) }));
      const payload = { agent_id: state.agentId, model: state.model,
        message: body, messages: history, tool_results: results,
        skills: state.pinned.slice(),
        context: state.ctxOn ? buildContext() : '' };
      const res = await fetch(`${API}/agents/chat`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload), signal: controller.signal,
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(typeof data.detail === 'string' ? data.detail : `请求失败 ${res.status}`);
      }
      msg.phase = 'answering';
      renderMessages();
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      for (;;) {
        const chunk = await reader.read();
        if (chunk.done) break;
        buf += decoder.decode(chunk.value, { stream: true });
        let cut;
        while ((cut = buf.indexOf('\n')) >= 0) {
          const line = buf.slice(0, cut).trim();
          buf = buf.slice(cut + 1);
          if (!line.startsWith('data:')) continue;
          const raw = line.slice(5).trim();
          if (!raw || raw === '[DONE]') continue;
          let obj;
          try { obj = JSON.parse(raw); } catch (err) { continue; }
          if (obj.error) throw new Error(obj.error);
          if (obj.type === 'step') { pushStep(msg, obj); renderMessages(); continue; }
          if (obj.type === 'step_done') { pushServerStep(msg, obj); renderMessages(); continue; }
          if (obj.type === 'text') {
            pushText(msg, obj.delta);
            scheduleFlush(msg, index);
            continue;
          }
          if (obj.type === 'done') continue;
          // 老后端只发 choices：留着这条分支，前端能先升级、后升级服务端
          const delta = obj.choices && obj.choices[0] && obj.choices[0].delta;
          if (delta && delta.content) {
            pushText(msg, delta.content);
            scheduleFlush(msg, index);
          }
        }
      }
      finishStream(msg);
      renderMessages();
      saveSession();
      await runPending(msg);
    } catch (err) {
      msg.streaming = false;
      msg.phase = '';
      if (state.aborted) {
        /* 用户自己点了停止：这不是错误，别把 abort 的英文原文甩到脸上；
           没跑的步骤标成「已跳过」，否则卡片会永远停在「待执行」。 */
        stepsOf(msg).forEach((step) => {
          if (step.status === 'pending' || step.status === 'confirm') step.status = 'skipped';
        });
        if (!textOf(msg) && !stepsOf(msg).length) {
          msg.blocks.push({ kind: 'text', text: '（已停止）' });
        }
      } else {
        if (!textOf(msg) && !stepsOf(msg).length) {
          msg.blocks.push({ kind: 'text', text: '（没有收到回复）' });
        }
        msg.error = String((err && err.message) || err);
      }
      renderMessages();
    } finally {
      if (ownsBusy) state.busy = false;
      if (state.controller === controller) state.controller = null;
      /* 收在球里也在干活：这一轮结束给球挂个红点，别让用户以为它没动 */
      if (ownsBusy && state.ball) state.unread += 1;
      render();
    }
  }

  /* ------------------------------ 助手状态 ------------------------------ */

  async function loadAgents() {
    const data = await apiJson(`${API}/agents`);
    state.agents = data.agents || [];
    state.tools = data.tools || {};
  }

  /* 模型是「这条会话的偏好」，不是「新会话的开关」：记住它、换掉它，
     线程和消息都一动不动。键用「画布 × 助手」，同一块画布换助手各记各的。 */
  function modelKey() {
    return `${state.canvasId}#${state.agentId}`;
  }

  function restoreModel() {
    const agent = currentAgent();
    const list = (agent && agent.models) || [];
    const saved = state.models[modelKey()];
    state.model = list.indexOf(saved) >= 0 ? saved : (list[0] || '');
  }

  /* 模型下拉里的能力标签：把「设置 → 模型接入」里勾的领域压成单字（文 / 图 / 视 / 音）。
     用户要在「会写字的」和「能看图的」之间挑，只看到名字是挑不出来的。 */
  const MODALITY_SHORT = { text: '文', image: '图', video: '视', audio: '音' };

  function modelOptionLabel(name) {
    const agent = currentAgent();
    const row = ((agent && agent.model_options) || [])
      .filter((m) => m && m.name === name)[0];
    const tags = ((row && row.domains) || [])
      .map((key) => MODALITY_SHORT[key] || '').filter(Boolean).join('');
    return tags ? `${name} · ${tags}` : name;
  }

  function chooseModel(name) {    const agent = currentAgent();
    const list = (agent && agent.models) || [];
    if (!list.length) { state.model = ''; render(); return; }
    const next = String(name || '');
    /* 不在列表里的值一律忽略：宁可留在旧模型，也不要悄悄换成第一个 */
    if (list.indexOf(next) < 0) { syncSelects(); return; }
    if (next === state.model) return;
    state.model = next;
    state.models[modelKey()] = next;
    savePrefs();
    /* 只重画下拉与状态，**不碰** state.messages / state.threadId / 正在跑的流：
       换模型的意思就是「下一轮换个脑子接着说」，不是「重开一段」。 */
    render();
  }

  async function loadState() {
    try {
      const data = await apiJson(`${API}/agents/state?canvas_id=${encodeURIComponent(state.canvasId)}`);
      state.agents = data.agents || [];
      state.tools = data.tools || state.tools;
      state.agentId = data.agent_id || '';
      /* 这块画布还没绑助手时，后端会「退而取第一个可用助手」（见 _pick_agent），
         前端必须按同一套口径显示，否则面板上模型下拉永远是「（未设置模型）」，
         用户以为模型没配好，其实只是这里没选——2026-11-23 CDP 复现过。
         只改本地显示，不写绑定：用户没选过就还没选过，别偷偷改画布设置。 */
      if (!state.agentId && (state.agents || []).length) {
        state.agentId = state.agents[0].id;
      }
      state.threadId = data.thread_id || '';
      state.threads = data.threads || [];
      state.messages = toMessages(data.messages);
      restoreModel();
    } catch (err) {
      state.error = String((err && err.message) || err);
    }
    render();
  }

  function mirrorCanvasSetting(id) {
    try {
      const s = st();
      if (s && s.canvas) {
        s.canvas.settings = Object.assign({}, s.canvas.settings || {}, { agentId: id });
        if (h3()) h3().scheduleSave();
      }
    } catch (err) { /* 画布还没载入，服务端绑定仍然有效 */ }
  }

  async function switchAgent(id) {
    if (!id || id === state.agentId) return;
    state.agentId = id;
    restoreModel();
    try {
      await postJson(`${API}/agents/bind`, { canvas_id: state.canvasId, agent_id: id });
      mirrorCanvasSetting(id);
      await loadState();
      savePrefs();
    } catch (err) {
      state.error = String((err && err.message) || err);
      render();
    }
  }

  function reconcileCanvasBinding() {
    const s = st();
    const id = s && s.canvas && s.canvas.settings && s.canvas.settings.agentId;
    if (id && id !== state.agentId && (state.agents || []).some((a) => a.id === id)) {
      switchAgent(id);
    }
  }

  /* ------------------------------ 管理配置界面 ------------------------------ */

  function newDraft() {
    /* 新助手默认直接关联模型接入里第一个可用文本模型：已经配过接入的人
       不必再手填地址 / Key / 模型。没有接入时退回手工模式（下拉仍可切）。
       max_tokens=0 表示不传，由上游模型按自身默认上限输出。 */
    const linked = chatModels()[0];
    return { id: '', name: '新助手', type: 'openai-http', base_url: '', models: [],
      provider_ref: linked ? linked.provider : '',
      model_ref: linked ? linked.id : '',
      system_prompt: '', temperature: 0.7, max_tokens: 0, enabled: true,
      has_key: false, key_hint: '',
      capabilities: { read: true, write: true, delete: false } };
  }

  function cfgMsg(text, bad) {
    const box = el.cfg && el.cfg.querySelector('#agCfgMsg');
    if (box) { box.textContent = text || ''; box.className = bad ? 'bad' : ''; }
  }

  function presetOptions() {
    return PRESETS.map((p) => `<option value="${esc(p.key)}">${esc(p.name)}</option>`).join('');
  }

  function providerHelp(d) {
    if (String(d.type || 'openai-http').toLowerCase() !== 'openai-http') return '';
    const hit = PRESETS.find((p) => p.base && p.base === String(d.base_url || '').trim());
    if (!hit || !hit.help) return '';
    const label = hit.key === 'ollama' ? '查看本机安装说明' : '获取 Key / 查看文档';
    return `<div class="ag-provider-help"><span>服务商地址已按预设填好。</span>`
      + `<a href="${esc(hit.help)}" target="_blank" rel="noopener">${label}</a></div>`;
  }

  function providerKind(d) {
    return String(d.type || 'openai-http').trim().toLowerCase();
  }

  /* ---------------------------- 模型接入关联 ----------------------------
     「设置 → 模型接入」是连接 / Key / 模型目录的唯一来源。助手这边只存
     provider_ref / model_ref 两个 id，运行时由后端解引用；前端不碰明文 Key。
     只列 text / multimodal 且连接未停用的模型——图片 / 视频模型不能拿来聊天。 */
  function catalogProviderMap() {
    const map = {};
    ((state.catalog && state.catalog.providers) || []).forEach((p) => {
      if (p && p.id) map[p.id] = p;
    });
    return map;
  }

  function chatModels() {
    const provs = catalogProviderMap();
    return ((state.catalog && state.catalog.models) || []).filter((m) => {
      if (!m || !m.id) return false;
      const cap = String(m.capability || '').toLowerCase();
      if (cap !== 'text' && cap !== 'multimodal') return false;
      const provider = provs[String(m.provider || '')];
      return !!provider && provider.enabled !== false && m.enabled !== false;
    }).map((m) => {
      const provider = provs[String(m.provider || '')] || {};
      const short = String(m.id).split('/').pop();
      return { id: String(m.id), provider: String(m.provider || ''), name: short,
        label: `${provider.label || m.provider} / ${m.label || short}` };
    });
  }

  function linkModelsOf(pid) {
    return chatModels().filter((m) => m.provider === String(pid || ''));
  }

  function chatProviderOptions() {
    const ids = [];
    chatModels().forEach((m) => { if (ids.indexOf(m.provider) < 0) ids.push(m.provider); });
    const provs = catalogProviderMap();
    return ids.map((id) => {
      const provider = provs[id] || {};
      return `<option value="${esc(id)}">${esc(provider.label || id)}</option>`;
    }).join('');
  }

  function modelOptionsFor(pid, selected) {
    const rows = linkModelsOf(pid);
    if (!rows.length) return '<option value="">（这条连接没有文本模型）</option>';
    return rows.map((m) => `<option value="${esc(m.id)}"`
      + `${m.id === selected ? ' selected' : ''}>${esc(m.label)}</option>`).join('');
  }

  async function loadCatalog() {
    try {
      const data = await apiJson(`${API}/model-providers`);
      state.catalog = { providers: data.providers || [], models: data.models || [] };
    } catch (err) {
      /* 接入页打不开不该挡住助手配置：下拉空着，用户仍能手填地址与模型 */
      state.catalog = { providers: [], models: [] };
    }
  }

  /* 选了关联后，地址 / Key / 模型输入框改成只读展示：真正的值由服务端从
     模型接入读。这样界面上看得见用的是哪条连接，又不会误导用户去改一个
     根本不生效的字段。 */
  function syncLinkFields() {
    if (!el.cfg || !state.draft) return;
    const d = state.draft;
    const pid = String(d.provider_ref || '');
    const rows = linkModelsOf(pid);
    if (pid && !rows.some((m) => m.id === d.model_ref)) {
      d.model_ref = rows.length ? rows[0].id : '';
    }
    if (!pid) d.model_ref = '';
    const sel = el.cfg.querySelector('[name="provider_ref"]');
    if (sel) sel.value = pid;
    const msel = el.cfg.querySelector('[name="model_ref"]');
    if (msel) msel.innerHTML = modelOptionsFor(pid, d.model_ref);
    /* 没关联时这个下拉没有可选值，露出「（这条连接没有文本模型）」只会误导。 */
    const mrow = el.cfg.querySelector('#agModelRefRow');
    if (mrow) mrow.hidden = !pid;
    const provider = catalogProviderMap()[pid] || {};
    const hint = el.cfg.querySelector('#agLinkInfo');
    if (hint) {
      const linkable = chatModels().length;
      hint.textContent = pid
        ? `地址、Key 与模型都来自「设置 → 模型接入」的“${provider.label || pid}”，手工填写的地址与 Key 会忽略。`
        : (linkable
          ? `已检测到 ${linkable} 个可用文本模型；选一条连接后地址、Key、模型都会自动读取，不用手填。`
          : '还没有可用的文本模型，可先到「设置 → 模型接入」添加，或继续手工填写地址与 Key。');
    }
    ['base_url', 'api_key', 'models'].forEach((name) => {
      const node = el.cfg.querySelector(`[name="${name}"]`);
      if (node) node.readOnly = !!pid;
    });
    const clear = el.cfg.querySelector('[data-cfg="clearkey"]');
    if (clear) clear.disabled = !!pid;
    const base = el.cfg.querySelector('[name="base_url"]');
    if (base && pid) base.value = provider.base || '';
    const models = el.cfg.querySelector('[name="models"]');
    if (models && pid) models.value = rows.map((m) => m.name).join(', ');
  }

  function renderConfig() {
    if (!el.cfg) return;
    if (!state.draft) state.draft = newDraft();
    const d = state.draft;
    const caps = d.capabilities || {};
    const agents = state.agents || [];
    const kind = providerKind(d);
    const keyHint = d.has_key ? `已保存 ${esc(d.key_hint || '••••')}（留空不修改）` : '尚未设置';
    el.cfg.innerHTML = `<div class="ag-cfg-mask" data-cfg="close"></div>`
      + '<div class="ag-cfg-card">'
      + '<div class="ag-cfg-head"><div><b>AI 助手设置</b><span>配置只保存在本机服务端；API Key 不回传前端</span></div>'
      + '<button class="ag-x" data-cfg="close" title="关闭">×</button></div>'
      + '<div class="ag-cfg-body"><div class="ag-cfg-list"><div class="ag-cfg-list-head">'
      + '<b>我的助手</b><button class="ag-mini" data-cfg="new">＋ 新增</button></div><ul>'
      + (agents.length ? agents.map((a) => `<li data-cfg="pick" data-id="${esc(a.id)}" `
        + `class="${a.id === d.id ? 'on' : ''}"><span>${esc(a.name)}</span>`
        + `<small>${esc((a.models || [])[0] || '未设模型')}</small></li>`).join('')
        : '<li class="ag-cfg-none">还没有助手</li>')
      + '</ul><p class="ag-cfg-tip">切换助手前请先保存当前修改。</p></div>'
      + '<div class="ag-cfg-form">'
      + `<label>显示名<input name="name" value="${esc(d.name)}"></label>`
      + `<label>运行方式<select name="type">`
        + `<option value="openai-http" ${kind === 'openai-http' ? 'selected' : ''}>OpenAI 兼容 API</option>`
        + `<option value="codex-cli" ${kind === 'codex-cli' ? 'selected' : ''}>本机 Codex CLI</option>`
        + `<option value="workbuddy" ${kind === 'workbuddy' ? 'selected' : ''}>WorkBuddy 助理</option>`
        + `</select></label>`
      + (kind === 'openai-http'
        ? `<label>服务商<select name="preset">${presetOptions()}</select></label>` + providerHelp(d)
        : '')
      + (kind === 'codex-cli'
        ? '<div class="ag-provider-help"><span>使用本机已安装并登录的 Codex CLI；默认只读，开启写入权限后为工作区写模式。</span></div>'
        : '')
      + (kind === 'workbuddy'
        ? '<div class="ag-provider-help"><span>填写 WorkBuddy OpenAPI 地址与 Access Token；桌面端需保持在线。</span></div>'
        : '')
      + (kind !== 'codex-cli'
        ? `<label>API Key<input name="api_key" type="password" autocomplete="off" `
          + `placeholder="${esc(keyHint)}"></label>`
          + '<div class="ag-key-row"><span>Key / Token 只存服务端，列表只显示后四位。</span>'
          + '<button class="ag-mini" data-cfg="clearkey">清除已保存的 Key</button></div>'
        : '')
      + '<details class="ag-advanced"><summary>高级设置：地址 / 模型 / 人设 / 参数</summary>'
      + '<div class="ag-adv-body">'
      + (kind === 'openai-http'
        ? `<label>关联「模型接入」<select name="provider_ref">`
          + `<option value="">不关联（手工填写地址与 Key）</option>`
          + chatProviderOptions() + `</select></label>`
          + `<label id="agModelRefRow"${d.provider_ref ? '' : ' hidden'}>接入模型<select name="model_ref"></select></label>`
          + '<div id="agLinkInfo" class="ag-provider-help"></div>'
        : '')
      + `<label>${kind === 'codex-cli'
        ? '工作目录（可选，默认项目目录）' : kind === 'workbuddy'
        ? 'WorkBuddy API 地址（留空用官方默认）' : 'API 地址（OpenAI 兼容，到 /v1 为止）'}`
        + `<input name="base_url" value="${esc(d.base_url)}" placeholder="${kind === 'codex-cli'
          ? 'C:\\project\\canvas' : kind === 'workbuddy'
          ? 'https://www.workbuddy.cn' : 'https://api.deepseek.com/v1'}"></label>`
      + (kind !== 'workbuddy'
        ? `<label>${d.provider_ref
          ? '该连接的可用模型（只读，实际使用上面「接入模型」选中的那个）'
          : '模型（逗号或换行分隔，第一个为默认）'}<textarea name="models" rows="2">`
          + `${esc((d.models || []).join(', '))}</textarea></label>` : '')
      + `<label>系统提示词（留空用默认画布助手人设）<textarea name="system_prompt" rows="3">`
        + `${esc(d.system_prompt || '')}</textarea></label>`
      + (kind === 'openai-http'
        ? '<div class="ag-row">'
          + `<label>temperature<input name="temperature" type="number" step="0.1" min="0" max="2" `
          + `value="${Number(d.temperature || 0.7)}"></label>`
          + `<label>max_tokens（留空自动）<input name="max_tokens" type="number" step="128" min="0" `
          + `placeholder="留空 = 按模型默认" value="${Number(d.max_tokens) > 0 ? Number(d.max_tokens) : ''}"></label></div>`
          + '<div class="ag-provider-help"><span>留空表示不发送 max_tokens，由模型自身默认上限决定；'
          + '只有服务商要求固定长度时才需要填。</span></div>' : '')
      + '</div></details>'
      + '<div class="ag-caps"><b>画布操作权限</b>'
      + `<label><input type="checkbox" name="cap_read" ${caps.read === false ? '' : 'checked'}> 读取（列节点 / 读提示词 / 搜资产）</label>`
      + `<label><input type="checkbox" name="cap_write" ${caps.write === false ? '' : 'checked'}> 写入（改提示词 / 建节点 / 连线 / 生成）</label>`
      + `<label><input type="checkbox" name="cap_delete" ${caps.delete ? 'checked' : ''}> 删除节点（默认关闭）</label>`
      + `<label><input type="checkbox" name="enabled" ${d.enabled === false ? '' : 'checked'}> 启用此助手</label>`
      + '</div></div></div>'
      + '<div class="ag-cfg-foot"><span id="agCfgMsg"></span>'
      + '<button class="ag-mini danger" data-cfg="delete">删除</button>'
      + '<button class="ag-mini" data-cfg="bind">设为本画布默认</button>'
      + '<button class="ag-mini" data-cfg="test">测试连接</button>'
      + '<button class="ag-primary" data-cfg="save">保存</button></div></div>';
    const preset = el.cfg.querySelector('[name="preset"]');
    if (preset) {
      const hit = PRESETS.find((p) => p.base && p.base === String(d.base_url || '').trim());
      preset.value = hit ? hit.key : '';
    }
    syncLinkFields();
    cfgMsg('');
  }

  function collectForm() {
    const q = (name) => el.cfg.querySelector(`[name="${name}"]`);
    const val = (name) => (q(name) ? String(q(name).value || '').trim() : '');
    const checked = (name) => !!(q(name) && q(name).checked);
    const payload = {
      name: val('name') || '新助手',
      base_url: val('base_url'),
      models: val('models').split(/[,，\n]+/).map((s) => s.trim()).filter(Boolean),
      provider_ref: val('provider_ref'),
      model_ref: val('model_ref'),
      type: val('type') || 'openai-http',
      system_prompt: val('system_prompt'),
      temperature: Number(val('temperature')) || 0.7,
      // 留空 / 0 = 自动：后端不发 max_tokens，按模型默认上限输出
      max_tokens: Number(val('max_tokens')) > 0 ? Number(val('max_tokens')) : 0,
      enabled: checked('enabled'),
      capabilities: { read: checked('cap_read'), write: checked('cap_write'),
        delete: checked('cap_delete') },
    };
    const key = q('api_key') ? String(q('api_key').value || '').trim() : '';
    if (state.clearKey) payload.api_key = '__clear__';
    else if (key) payload.api_key = key;
    return payload;
  }

  async function saveConfig() {
    const payload = collectForm();
    const id = state.draft && state.draft.id;
    try {
      const data = id
        ? await apiJson(`${API}/agents/${encodeURIComponent(id)}`, {
          method: 'PUT', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload) })
        : await postJson(`${API}/agents`, payload);
      state.draft = Object.assign({}, state.draft || {}, data.agent);
      state.selectedId = data.agent.id;
      state.clearKey = false;
      await loadAgents();
      state.agentId = state.agentId || data.agent.id;
      renderConfig();
      render();
      cfgMsg(id ? '已保存，Key 未改动' : '已创建助手');
      return data.agent;
    } catch (err) {
      cfgMsg(String((err && err.message) || err), true);
      return null;
    }
  }

  async function openConfig(id) {
    state.configOpen = true;
    state.clearKey = false;
    if (el.cfg) el.cfg.hidden = false;
    try { await loadAgents(); } catch (err) { cfgMsg(String(err), true); }
    await loadCatalog();
    const wanted = id || state.agentId;
    const agent = (state.agents || []).find((a) => a.id === wanted);
    state.draft = agent ? Object.assign({}, agent) : newDraft();
    state.selectedId = state.draft.id;
    renderConfig();
  }

  function closeConfig() {
    state.configOpen = false;
    if (el.cfg) el.cfg.hidden = true;
  }

  async function onConfigAction(action, target) {
    if (action === 'close') { closeConfig(); return; }
    if (action === 'new') { state.draft = newDraft(); state.clearKey = false; renderConfig(); return; }
    if (action === 'pick') {
      const id = target.dataset.id;
      const agent = (state.agents || []).find((a) => a.id === id);
      if (agent) { state.draft = Object.assign({}, agent); state.clearKey = false; renderConfig(); }
      return;
    }
    if (action === 'clearkey') {
      state.clearKey = true;
      const input = el.cfg.querySelector('[name="api_key"]');
      if (input) input.value = '';
      cfgMsg('已标记清除，点保存生效');
      return;
    }
    if (action === 'save') { await saveConfig(); return; }
    if (action === 'delete') {
      const id = state.draft && state.draft.id;
      if (!id) { cfgMsg('这是新建草稿，还没有可删的助手', true); return; }
      const okDel = window.siteConfirm
        ? await window.siteConfirm({
          title: '删除助手',
          message: `删除助手「${state.draft.name}」？`,
          note: '会话与绑定会保留，只把配置做软删。',
          okText: '确定删除', danger: true
        })
        : window.confirm(`删除助手「${state.draft.name}」？会话与绑定会保留，配置做软删。`);
      if (!okDel) return;
      try {
        await apiJson(`${API}/agents/${encodeURIComponent(id)}`, { method: 'DELETE' });
        await loadAgents();
        state.draft = (state.agents[0] && Object.assign({}, state.agents[0])) || newDraft();
        state.clearKey = false;
        renderConfig();
        await loadState();
        cfgMsg('已删除');
      } catch (err) { cfgMsg(String((err && err.message) || err), true); }
      return;
    }
    if (action === 'bind') {
      const saved = await saveConfig();
      if (!saved) return;
      try {
        await postJson(`${API}/agents/bind`, { canvas_id: state.canvasId, agent_id: saved.id });
        mirrorCanvasSetting(saved.id);
        state.agentId = saved.id;
        await loadState();
        cfgMsg(`「${saved.name}」已设为本画布默认，打开画布自动加载`);
      } catch (err) { cfgMsg(String((err && err.message) || err), true); }
      return;
    }
    if (action === 'test') {
      cfgMsg('正在测试…');
      const saved = await saveConfig();
      if (!saved) return;
      try {
        const result = await postJson(`${API}/agents/${encodeURIComponent(saved.id)}/test`,
          { model: state.model || (saved.models || [])[0] });
        cfgMsg(result.ok
          ? `连接正常 · ${result.latency_ms}ms · ${result.model} ${result.preview || ''}`
          : `失败：${result.reason}`, !result.ok);
      } catch (err) { cfgMsg(String((err && err.message) || err), true); }
    }
  }

  /* ------------------------------ DOM 与渲染 ------------------------------ */

  function syncSelects() {
    if (!el.agentSel || !el.modelSel) return;
    const sig = (state.agents || []).map((a) => `${a.id}:${a.name}`).join('|') + '#' + state.agentId;
    if (el.agentSel.dataset.sig !== sig) {
      el.agentSel.innerHTML = (state.agents || []).length
        ? state.agents.map((a) => `<option value="${esc(a.id)}">${esc(a.name)}</option>`).join('')
        : '<option value="">（未配置助手）</option>';
      el.agentSel.value = state.agentId || '';
      el.agentSel.dataset.sig = sig;
    }
    const agent = currentAgent();
    const models = (agent && agent.models) || [];
    /* 只配了一个助手时，「换助手」是没有选项的下拉：藏掉，把整行让给模型 */
    el.agentSel.hidden = (state.agents || []).length <= 1;
    const msig = models.map(modelOptionLabel).join('|') + '#' + state.model;
    if (el.modelSel.dataset.sig !== msig) {
      el.modelSel.innerHTML = models.length
        ? models.map((m) => `<option value="${esc(m)}">${esc(modelOptionLabel(m))}</option>`).join('')
        : '<option value="">（未设置模型）</option>';
      el.modelSel.value = state.model || '';
      el.modelSel.dataset.sig = msig;
    }
  }

  /* ---------------- 窗口几何：位置 / 大小 / 贴边吸附 / 球 ----------------
   * 面板从「贴右侧的分栏」变成「可以随便放的一扇窗」。位置只记一个 {x,y,w,h}，
   * 全部用视口坐标：这样拖动、缩放、窗口 resize 都是同一套夹取逻辑，不会出现
   * 「拖到右下角，屏幕一缩小就跑没了」。窄屏（<=720）不做窗口化——那里铺满才合理。
   */

  function viewport() {
    return { vw: Math.max(320, window.innerWidth), vh: Math.max(360, window.innerHeight) };
  }

  /* 默认位置 = 改动前 CSS 的位置（贴右、上留 64、下留 10）。
     老用户升级后第一次打开，位置不该突然变。 */
  function defaultRect() {
    const { vw, vh } = viewport();
    const w = clampWidth(state.width);
    return { x: vw - w - EDGE, y: 64, w, h: Math.max(MIN_H, vh - 64 - EDGE) };
  }

  /* 夹取：宽高有上限，位置始终完整留在视口里。
     宁可「拖到边就停住」，也不让窗口探出去半截——拖丢一扇窗比拖不动更糟。 */
  function clampRect(raw) {
    const { vw, vh } = viewport();
    const src = raw || defaultRect();
    const w = Math.round(Math.min(Math.max(Number(src.w) || 0, MIN_W), Math.min(MAX_W, vw - EDGE * 2)));
    const h = Math.round(Math.min(Math.max(Number(src.h) || 0, MIN_H), vh - EDGE * 2));
    const x = Math.round(Math.min(Math.max(Number(src.x) || 0, EDGE), Math.max(EDGE, vw - w - EDGE)));
    const y = Math.round(Math.min(Math.max(Number(src.y) || 0, EDGE), Math.max(EDGE, vh - h - EDGE)));
    return { x, y, w, h };
  }

  function rectOrDefault() {
    return clampRect(state.rect || defaultRect());
  }

  /* 松手吸附：离边 20px 内就贴上去。窗口化之后，「差一点点对齐」是最常见的丑。 */
  function snapRect(rect) {
    const { vw, vh } = viewport();
    const out = { ...rect };
    if (Math.abs(out.x - EDGE) <= SNAP) out.x = EDGE;
    if (Math.abs((out.x + out.w) - (vw - EDGE)) <= SNAP) out.x = vw - EDGE - out.w;
    if (Math.abs(out.y - EDGE) <= SNAP) out.y = EDGE;
    if (Math.abs((out.y + out.h) - (vh - EDGE)) <= SNAP) out.y = vh - EDGE - out.h;
    return clampRect(out);
  }

  /* 把几何写到面板上（任务台 / 窄屏则清空内联样式，交给 CSS 排版） */
  function applyWidth() {
    if (!el.dock) return;
    const { vw } = viewport();
    if (state.desk || vw <= 720) {
      ['left', 'top', 'width', 'height', 'right', 'bottom']
        .forEach((key) => { el.dock.style[key] = ''; });
      el.dock.classList.remove('wide');
      el.dock.classList.toggle('compact', !state.desk);
      if (el.grip) el.grip.hidden = true;
      if (el.size) el.size.hidden = true;
      return;
    }
    const rect = rectOrDefault();
    state.rect = rect;
    state.width = rect.w;
    el.dock.classList.remove('compact');
    el.dock.classList.toggle('wide', rect.w >= 520);
    el.dock.style.left = rect.x + 'px';
    el.dock.style.top = rect.y + 'px';
    el.dock.style.right = 'auto';
    el.dock.style.bottom = 'auto';
    el.dock.style.width = rect.w + 'px';
    el.dock.style.height = rect.h + 'px';
    if (el.grip) el.grip.hidden = false;
    if (el.size) el.size.hidden = false;
  }

  /* 从标题栏拖动 = 整扇窗跟着走。指针拖出窗口边缘时提示「松手收成球」，
     松手即缩成球——这就是「拖到边上就藏起来」的手势，不用先找按钮。 */
  function bindMove(dock) {
    const head = dock.querySelector('.ag-head');
    if (!head) return;
    let drag = null;

    const move = (event) => {
      if (!drag || event.pointerId !== drag.id) return;
      const dx = event.clientX - drag.sx;
      const dy = event.clientY - drag.sy;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) > 4) {
        drag.moved = true;
        head.classList.add('is-drag');
        document.body.classList.add('ag-dragging');
      }
      if (!drag.moved) return;
      const { vw, vh } = viewport();
      /* 探出窗口 = 想收起来。上下左右都算，松手落点决定球停在哪条边 */
      drag.toBall = event.clientX <= 1 || event.clientX >= vw - 2
        || event.clientY <= 1 || event.clientY >= vh - 2;
      showDropHint(drag.toBall);
      state.rect = clampRect({ x: drag.ox + dx, y: drag.oy + dy, w: drag.w, h: drag.h });
      applyWidth();
    };

    const up = (event) => {
      if (!drag || event.pointerId !== drag.id) return;
      const done = drag;
      drag = null;
      head.classList.remove('is-drag');
      document.body.classList.remove('ag-dragging');
      showDropHint(false);
      head.removeEventListener('pointermove', move);
      head.removeEventListener('pointerup', up);
      head.removeEventListener('pointercancel', up);
      try { head.releasePointerCapture(done.id); } catch (err) { /* 已释放 */ }
      if (!done.moved) return;
      if (done.toBall) {
        const { vw } = viewport();
        toBall({ x: event.clientX < vw / 2 ? EDGE : vw - BALL - EDGE,
          y: Math.round(event.clientY - BALL / 2) });
        return;
      }
      state.rect = snapRect(rectOrDefault());
      applyWidth();
      savePrefs();
    };

    head.addEventListener('pointerdown', (event) => {
      if (event.button !== 0) return;
      /* 标题栏里的按钮、复选框该点就点，别被拖动吃掉 */
      if (event.target.closest('button, select, input, textarea, a, label')) return;
      if (state.desk || window.innerWidth <= 720) return;
      const rect = rectOrDefault();
      drag = { id: event.pointerId, sx: event.clientX, sy: event.clientY,
        ox: rect.x, oy: rect.y, w: rect.w, h: rect.h, moved: false, toBall: false };
      event.preventDefault();
      try { head.setPointerCapture(event.pointerId); } catch (err) { /* 不支持就算了 */ }
      head.addEventListener('pointermove', move);
      head.addEventListener('pointerup', up);
      head.addEventListener('pointercancel', up);
    });
    /* 双击标题栏 = 收 / 展：比去右上角找按钮快 */
    head.addEventListener('dblclick', (event) => {
      if (event.target.closest('button, select, input')) return;
      if (state.desk) return;
      toBall();
    });
  }

  /* 右下角缩放：同时改宽高（左下角那条只改宽，保持老手感） */
  function bindSize(dock) {
    const handle = dock.querySelector('.ag-size');
    if (!handle) return;
    let drag = null;

    const move = (event) => {
      if (!drag || event.pointerId !== drag.id) return;
      state.rect = clampRect({ x: drag.x, y: drag.y,
        w: drag.w + (event.clientX - drag.sx), h: drag.h + (event.clientY - drag.sy) });
      applyWidth();
    };
    const up = (event) => {
      if (!drag || event.pointerId !== drag.id) return;
      drag = null;
      handle.classList.remove('is-drag');
      try { handle.releasePointerCapture(event.pointerId); } catch (err) { /* 已释放 */ }
      savePrefs();
    };

    handle.addEventListener('pointerdown', (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      event.stopPropagation();
      const rect = rectOrDefault();
      drag = { id: event.pointerId, sx: event.clientX, sy: event.clientY,
        x: rect.x, y: rect.y, w: rect.w, h: rect.h };
      handle.classList.add('is-drag');
      try { handle.setPointerCapture(event.pointerId); } catch (err) { /* 不支持就算了 */ }
      handle.addEventListener('pointermove', move);
      handle.addEventListener('pointerup', up);
      handle.addEventListener('pointercancel', up);
    });
    handle.addEventListener('click', (event) => event.stopPropagation());
  }

  /* 左缘把手：拖动 = 自由调宽（右边界钉住不动）；单击 = 窄 / 宽两档切换。 */
  function bindGrip(dock) {
    const grip = dock.querySelector('.ag-grip');
    if (!grip) return;
    let drag = null;
    let moved = false;

    const move = (event) => {
      if (!drag || event.pointerId !== drag.id) return;
      if (Math.abs(event.clientX - drag.sx) > 3) moved = true;
      if (!moved) return;
      const w = clampWidth(drag.w + (drag.sx - event.clientX));
      state.rect = clampRect({ x: drag.x + drag.w - w, y: drag.y, w, h: drag.h });
      applyWidth();
    };
    const up = (event) => {
      if (!drag || event.pointerId !== drag.id) return;
      drag = null;
      grip.classList.remove('is-drag');
      grip.removeEventListener('pointermove', move);
      grip.removeEventListener('pointerup', up);
      grip.removeEventListener('pointercancel', up);
      try { grip.releasePointerCapture(event.pointerId); } catch (err) { /* 已释放 */ }
      if (!moved) {
        // 没拖动 = 单击：窄 / 宽两档切换（右边界仍钉住）
        const rect = rectOrDefault();
        const w = clampWidth(rect.w >= (NARROW_W + WIDE_W) / 2 ? NARROW_W : WIDE_W);
        state.rect = clampRect({ x: rect.x + rect.w - w, y: rect.y, w, h: rect.h });
        applyWidth();
      }
      savePrefs();
    };

    grip.addEventListener('pointerdown', (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      event.stopPropagation();
      const rect = rectOrDefault();
      drag = { id: event.pointerId, sx: event.clientX,
        x: rect.x, y: rect.y, w: rect.w, h: rect.h };
      moved = false;
      grip.classList.add('is-drag');
      try { grip.setPointerCapture(event.pointerId); } catch (err) { /* 不支持就算了 */ }
      grip.addEventListener('pointermove', move);
      grip.addEventListener('pointerup', up);
      grip.addEventListener('pointercancel', up);
    });
    /* 拖动结束的 click 不要漏给画布（dock 内本来也 stopPropagation，这里双保险） */
    grip.addEventListener('click', (event) => event.stopPropagation());
  }

  /* ---------------- 球：缩起来但还在，点一下原地长回来 ---------------- */

  function defaultBall() {
    const { vw, vh } = viewport();
    return { x: vw - BALL - EDGE, y: Math.round(vh * 0.42) };
  }

  function clampBall(raw) {
    const { vw, vh } = viewport();
    const src = raw || defaultBall();
    return {
      x: Math.round(Math.min(Math.max(Number(src.x) || 0, EDGE), vw - BALL - EDGE)),
      y: Math.round(Math.min(Math.max(Number(src.y) || 0, 52), vh - BALL - EDGE)),
    };
  }

  function applyBall() {
    if (!el.ball) return;
    const pos = clampBall(state.ballPos);
    state.ballPos = pos;
    el.ball.style.left = pos.x + 'px';
    el.ball.style.top = pos.y + 'px';
  }

  /* 收成球：面板不是「关掉」，而是缩成一个能拖的球（球上带未读点 / 忙动画）。
     右上角那颗「AI 助手」按钮仍然在，两条路都能回来。 */
  function toBall(at) {
    if (state.desk) setDesk(false);
    state.ball = true;
    state.open = false;
    state.opened = true;
    if (at) state.ballPos = clampBall(at);
    savePrefs();
    render();
  }

  function fromBall() {
    state.ball = false;
    state.open = true;
    state.opened = true;
    state.unread = 0;
    savePrefs();
    render();
    if (el.text) setTimeout(() => el.text.focus(), 80);
  }

  function bindBall(ball) {
    let drag = null;

    ball.addEventListener('pointerdown', (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      event.stopPropagation();
      const pos = clampBall(state.ballPos);
      drag = { id: event.pointerId, sx: event.clientX, sy: event.clientY,
        ox: pos.x, oy: pos.y, moved: false };
      ball.classList.add('is-drag');
      try { ball.setPointerCapture(event.pointerId); } catch (err) { /* 不支持就算了 */ }
    });
    ball.addEventListener('pointermove', (event) => {
      if (!drag || event.pointerId !== drag.id) return;
      const dx = event.clientX - drag.sx;
      const dy = event.clientY - drag.sy;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
      if (!drag.moved) return;
      state.ballPos = clampBall({ x: drag.ox + dx, y: drag.oy + dy });
      applyBall();
    });
    const up = (event) => {
      if (!drag || event.pointerId !== drag.id) return;
      const moved = drag.moved;
      drag = null;
      ball.classList.remove('is-drag');
      try { ball.releasePointerCapture(event.pointerId); } catch (err) { /* 已释放 */ }
      if (!moved) { fromBall(); return; }
      /* 球只认左右两侧：停在屏幕中间会一直挡着画布 */
      const pos = clampBall(state.ballPos);
      const { vw } = viewport();
      state.ballPos = { x: (pos.x + BALL / 2) < vw / 2 ? EDGE : vw - BALL - EDGE, y: pos.y };
      applyBall();
      savePrefs();
    };
    ball.addEventListener('pointerup', up);
    ball.addEventListener('pointercancel', up);
    ball.addEventListener('click', (event) => event.stopPropagation());
  }

  function showDropHint(on) {
    if (!el.drop) return;
    el.drop.hidden = !on;
    el.drop.classList.toggle('is-on', !!on);
  }

  /* -------------------------- 任务台：左栏会话 / 主区对话 --------------------------
   * 布局：左栏按项目分组的会话 + 主区可折叠步骤 + 底部输入区。
   * GitHub 上能找到同构的实现（hermes-webui: 零构建 + MIT + 三栏 + 会话分组，
   * PI-Desktop / claude-ui: 同一 IA），但没有一个能整包塞进来——它们都绑定自己的
   * 后端协议。所以这层只借信息结构，渲染沿用本文件已有的 blocks（见 AGENTS.md 记录）。
   */

  function relTime(ts) {
    const n = Number(ts) || 0;
    if (!n) return '';
    const gap = Math.max(0, Math.floor(Date.now() / 1000) - n);
    if (gap < 60) return '刚刚';
    if (gap < 3600) return `${Math.floor(gap / 60)} 分钟前`;
    if (gap < 86400) return `${Math.floor(gap / 3600)} 小时前`;
    if (gap < 86400 * 2) return '昨天';
    if (gap < 86400 * 30) return `${Math.floor(gap / 86400)} 天前`;
    const day = new Date(n * 1000);
    return `${day.getMonth() + 1} 月 ${day.getDate()} 日`;
  }

  function toMessages(rows) {
    return (rows || []).filter((m) => m && (m.role === 'user' || m.role === 'assistant'))
      .map((m) => ({ id: uid(), role: m.role, content: m.content || '', phase: '',
        blocks: [{ kind: 'text', text: m.content || '' }] }));
  }

  function currentThreadRow() {
    const group = (state.groups || []).find((g) => g.canvas_id === state.canvasId
      && g.agent_id === state.agentId);
    const hit = group ? (group.threads || []).find((t) => t.id === state.threadId) : null;
    return hit || (state.threads || []).find((t) => t.id === state.threadId) || null;
  }

  /* 总览里没有「一块消息都没有」的会话；但当前这块画布得在左栏里有个位置，
     否则刚打开任务台会看不见自己在哪。这一行用 /agents/state 带回的 threads 补。 */
  function railGroups() {
    const groups = (state.groups || []).map((group) => Object.assign({}, group));
    const has = groups.some((group) => group.canvas_id === state.canvasId
      && group.agent_id === state.agentId);
    if (!has && state.canvasId && state.agentId && (state.threads || []).length) {
      const canvas = st() && st().canvas;
      groups.unshift({
        canvas_id: state.canvasId,
        agent_id: state.agentId,
        canvas_title: String((canvas && canvas.title) || '本画布'),
        canvas_icon: String((canvas && canvas.icon) || '🎬'),
        updated_at: 0,
        threads: (state.threads || []).map((thread) => ({ id: thread.id,
          title: thread.title, updated_at: thread.updated_at,
          count: thread.count, current: !!thread.current })),
      });
    }
    return groups;
  }

  function railHtml() {
    const groups = railGroups();
    if (!groups.length) {
      return '<div class="ag-rail-empty"><b>还没有任务</b>'
        + '<span>下面直接提问，或者点上面的「新建任务」</span></div>';
    }
    return groups.map((group) => {
      const here = group.canvas_id === state.canvasId;
      const rows = (group.threads || []).map((thread) => {
        const on = here && group.agent_id === state.agentId && thread.id === state.threadId;
        const attrs = ` data-ag="openthread" data-cid="${esc(group.canvas_id)}"`
          + ` data-aid="${esc(group.agent_id)}" data-tid="${esc(thread.id)}"`;
        return `<div class="ag-thread${on ? ' is-on' : ''}"${attrs} title="${esc(thread.title)}">`
          + `<span class="ag-thread-t">${esc(thread.title)}</span>`
          + `<button class="ag-thread-x" type="button" data-ag="dropthread" data-cid="${esc(group.canvas_id)}"`
          + ` data-aid="${esc(group.agent_id)}" data-tid="${esc(thread.id)}"`
          + ` title="删除这条任务">✕</button>`
          + `<i class="ag-thread-n">${thread.count ? relTime(thread.updated_at) : '空'}</i></div>`;
      }).join('');
      return `<div class="ag-group${here ? ' is-here' : ''}">`
        + `<div class="ag-group-h"><span class="ag-group-i">${esc(group.canvas_icon || '🎬')}</span>`
        + `<span class="ag-group-t">${esc(group.canvas_title || '未命名画布')}</span>`
        + `<i>${here ? '本画布' : relTime(group.updated_at)}</i></div>${rows}</div>`;
    }).join('');
  }

  function renderRail() {
    if (el.railList) el.railList.innerHTML = railHtml();
    if (el.railFoot) {
      const agent = currentAgent();
      el.railFoot.innerHTML = agent
        ? `<span class="ag-rail-dot"></span>${esc(agent.name)}`
        : '<span class="ag-rail-dot is-off"></span>未配置助手';
    }
  }

  async function loadOverview() {
    try {
      const data = await apiJson(`${API}/agents/threads/overview?limit=24`);
      state.groups = data.groups || [];
    } catch (err) {
      /* 左栏取不到不该打断对话：留空比报错有用 */
    }
    renderRail();
  }

  async function openThread(canvasId, agentId, threadId) {
    if (!canvasId || !threadId) return;
    if (state.busy) { state.error = '正在回复中，先等这一轮结束或点停止'; render(); return; }
    if (canvasId !== state.canvasId || agentId !== state.agentId) {
      /* 别的画布：画布内容也得换，局部刷新做不到——切好线程再整页跳过去 */
      try {
        await postJson(`${API}/agents/threads/switch`,
          { canvas_id: canvasId, agent_id: agentId, thread_id: threadId });
      } catch (err) { /* 线程没了就按当前线程打开那块画布 */ }
      location.href = `/h3/${encodeURIComponent(canvasId)}`;
      return;
    }
    try {
      await postJson(`${API}/agents/threads/switch`,
        { canvas_id: canvasId, agent_id: agentId, thread_id: threadId });
      const query = `canvas_id=${encodeURIComponent(canvasId)}`
        + `&agent_id=${encodeURIComponent(agentId)}&thread_id=${encodeURIComponent(threadId)}`;
      const data = await apiJson(`${API}/agents/threads/messages?${query}`);
      state.threadId = threadId;
      state.messages = toMessages(data.messages);
      state.hops = 0;
      state.error = '';
      renderMessages();
      await loadOverview();
    } catch (err) {
      state.error = String((err && err.message) || err);
      render();
    }
  }

  async function newThread() {
    if (!state.agentId) { openConfig(); return; }
    try {
      const data = await postJson(`${API}/agents/threads`,
        { canvas_id: state.canvasId, agent_id: state.agentId });
      state.threadId = (data.thread && data.thread.id) || data.current || '';
      state.messages = [];
      state.hops = 0;
      state.error = '';
      renderMessages();
      await loadOverview();
      if (el.text) el.text.focus();
    } catch (err) {
      state.error = String((err && err.message) || err);
      render();
    }
  }

  /* 删除是两段式：第一次点亮成「删?」，三秒内再点才真删。
     项目里禁原生 confirm（c111 那条测试就是为这个立的规矩），也不值得为它开个弹窗。 */
  async function dropThread(btn, canvasId, agentId, threadId) {
    if (btn.dataset.sure !== '1') {
      btn.dataset.sure = '1';
      btn.classList.add('is-sure');
      setTimeout(() => {
        btn.dataset.sure = '';
        btn.classList.remove('is-sure');
      }, 3000);
      return;
    }
    try {
      await postJson(`${API}/agents/threads/delete`,
        { canvas_id: canvasId, agent_id: agentId, thread_id: threadId });
      if (threadId === state.threadId) {
        if (canvasId === state.canvasId) await loadState();
        else state.messages = [];
        renderMessages();
      }
      await loadOverview();
    } catch (err) {
      state.error = String((err && err.message) || err);
      render();
    }
  }

  function setDesk(on) {
    state.desk = !!on;
    if (state.desk) { state.open = true; state.opened = true; }
    savePrefs();
    applyWidth();
    render();
    if (state.desk) loadOverview();
  }

  /* ------------------------------ @ 引用 / 斜杠指令 ------------------------------ */
  /* 画布场景下「@ 第 3 镜」比一句文字描述准得多：模型不用猜你说的是哪个节点。
     指令集直接复用空态那几条（QUICK_PROMPTS），不另立一套词表。 */

  /* 节点类型的中文名：列表里直接印 "minimax" 对用户没有意义 */
  const NODE_KIND = { minimax: '视频', video: '视频', image: '图片', audio: '音频',
    text: '文本', group: '分组', comfy: '生成', asset: '素材' };

  function mentionRows(kind, query) {
    const q = String(query || '').trim().toLowerCase();
    if (kind === 'cmd') {
      return QUICK_PROMPTS.filter((item) => !q || item.title.toLowerCase().includes(q))
        .map((item) => ({ label: item.title, note: '指令', value: item.prompt }));
    }
    /* 节点在 `st().nodes`，画布对象在 `st().canvas`——和 buildContext / stepDiff 保持同一取法 */
    const s = st();
    const nodes = ((s && s.nodes) || []).filter((n) => n && n.type !== 'group');
    return nodes.filter((n) => {
      const label = nodeName(n) || n.id;
      /* 检索面比显示面宽：卡片名 + 改名前留着的裸文件名 + id 都算命中词，
         「@现代」能搜到改过名的卡，「@comfy_」也能捞回没改名的那张。 */
      const text = `${label} ${n.title || ''} ${n.name || ''} ${n.id || ''} ${n.type || ''} ${promptOf(n).slice(0, 40)}`.toLowerCase();
      return !q || text.includes(q);
    }).slice(0, 24).map((n) => ({ label: nodeName(n) || n.id,
      note: NODE_KIND[n.type] || String(n.type || '节点'), value: n.id }));
  }

  function closeMention() {
    state.mention.open = false;
    if (el.mention) el.mention.hidden = true;
  }

  function renderMention() {
    if (!el.mention) return;
    if (!state.mention.open) { el.mention.hidden = true; return; }
    const rows = mentionRows(state.mention.kind, state.mention.query);
    state.mention.rows = rows;
    if (!rows.length) {
      el.mention.innerHTML = '<div class="ag-mrow is-empty">'
        + (state.mention.kind === 'cmd' ? '没有匹配的指令'
          : (((st() && st().nodes) || []).length ? '没有匹配的节点' : '这块画布还没有节点'))
        + '</div>';
    } else {
      if (state.mention.index > rows.length - 1) state.mention.index = rows.length - 1;
      el.mention.innerHTML = rows.map((row, i) => (
        `<button type="button" class="ag-mrow${i === state.mention.index ? ' is-on' : ''}"`
        + ` data-ag="mention" data-mi="${i}"><em>${esc(row.note)}</em>`
        + `<span>${esc(row.label)}</span></button>`)).join('');
    }
    el.mention.hidden = false;
  }

  function syncMention() {
    const text = el.text ? el.text.value : '';
    const caret = el.text ? (el.text.selectionStart || 0) : 0;
    const head = text.slice(0, caret);
    const hit = /(^|\s)([@/])([^\s@/]{0,24})$/.exec(head);
    if (!hit) { closeMention(); return; }
    closeSkillBox();   // 两个浮层同锚一处，同时开会互相盖住
    state.mention.open = true;
    state.mention.kind = hit[2] === '@' ? 'node' : 'cmd';
    state.mention.query = hit[3];
    state.mention.start = hit.index + hit[1].length;
    state.mention.index = 0;
    renderMention();
  }

  function insertTrigger(ch) {
    if (!el.text) return;
    const text = el.text.value;
    const from = el.text.selectionStart || 0;
    const to = el.text.selectionEnd || from;
    el.text.value = text.slice(0, from) + ch + text.slice(to);
    el.text.selectionStart = from + 1;
    el.text.selectionEnd = from + 1;
    autosizeInput();
    syncMention();
    el.text.focus();
  }

  function pickMention(index) {
    const row = (state.mention.rows || [])[index];
    if (!row || !el.text) { closeMention(); return; }
    const kind = state.mention.kind;
    const start = state.mention.start;
    const caret = el.text.selectionStart || 0;
    const insert = kind === 'node' ? `@${row.label} ` : `${row.value} `;
    el.text.value = el.text.value.slice(0, start) + insert + el.text.value.slice(caret);
    el.text.selectionStart = start + insert.length;
    el.text.selectionEnd = start + insert.length;
    closeMention();
    autosizeInput();
    el.text.focus();
  }

  function mentionKey(event) {
    if (!state.mention.open) return false;
    const rows = state.mention.rows || [];
    if (event.key === 'Escape') { event.preventDefault(); closeMention(); return true; }
    if (!rows.length) return false;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const step = event.key === 'ArrowDown' ? 1 : -1;
      state.mention.index = (state.mention.index + step + rows.length) % rows.length;
      renderMention();
      return true;
    }
    if (event.key === 'Enter' || event.key === 'Tab') {
      event.preventDefault();
      pickMention(state.mention.index);
      return true;
    }
    return false;
  }

  /* ---- 技能选择器：挂载 = 本轮起持续附着，发送时随 payload.skills 带过去 ----
     后端 _with_named_skills 收到 id 后把该技能的完整配方注入系统提示，
     模型「按这份执行」。清单走 /api/agents/skills（含搜索），缓存一次即可。 */
  const MAX_PIN = 3;   // 与后端 wanted[:3] 对齐：挂多了上下文会爆

  async function loadSkills(force) {
    const box = state.skillBox;
    if (box.list && !force) return box.list;
    if (box.loading) return box.list || [];
    box.loading = true;
    try {
      const data = await apiJson(`${API}/agents/skills`);
      box.list = Array.isArray(data.skills) ? data.skills : [];
    } catch (err) {
      box.list = [];
    } finally {
      box.loading = false;
    }
    return box.list;
  }

  function skillRows(query) {
    const q = String(query || '').trim().toLowerCase();
    const list = state.skillBox.list || [];
    if (!q) return list;
    return list.filter((row) => (
      `${row.id} ${row.name} ${row.desc}`.toLowerCase().includes(q)));
  }

  function toggleSkill(id) {
    if (!id) return;
    const at = state.pinned.indexOf(id);
    if (at >= 0) { state.pinned.splice(at, 1); return; }
    if (state.pinned.length >= MAX_PIN) return;   // 满了不再加，chip 行会提示
    state.pinned.push(id);
  }

  function openSkillBox() {
    closeMention();   // 两个浮层同锚一处，同时开会互相盖住
    state.skillBox.open = true;
    state.skillBox.query = '';
    state.skillBox.index = 0;
    renderSkillBox();          // 先画缓存（秒开）
    // 后台刷新：导入新技能后不必重开页面；落地时若还开着才重画
    loadSkills(true).then(() => { if (state.skillBox.open) renderSkillBox(); });
  }

  function closeSkillBox() {
    state.skillBox.open = false;
    if (el.skillBox) el.skillBox.hidden = true;
  }

  function renderSkillBox() {
    if (!el.skillBox) return;
    if (!state.skillBox.open) { el.skillBox.hidden = true; return; }
    /* 重画会重建搜索框：把焦点与光标位置带过去。
       后台刷新（loadSkills 回来）正好落在用户打字的当口，
       不还原的话输入框失焦、半截拼音丢字——用户看到的是「搜索框自己跳走」。 */
    const prev = el.skillBox.querySelector('#agSkillQ');
    const wasFocused = prev && document.activeElement === prev;
    const caret = wasFocused ? (prev.selectionStart || 0) : 0;
    const rows = skillRows(state.skillBox.query);
    state.skillBox.rows = rows;
    const head = '<div class="ag-skill-search"><input id="agSkillQ" type="text"'
      + ` placeholder="搜索技能…" value="${esc(state.skillBox.query)}"></div>`;
    if (state.skillBox.loading && !rows.length) {
      el.skillBox.innerHTML = head + '<div class="ag-mrow is-empty">正在读取技能清单…</div>';
    } else if (!rows.length) {
      el.skillBox.innerHTML = head + '<div class="ag-mrow is-empty">没有匹配的技能</div>';
    } else {
      if (state.skillBox.index > rows.length - 1) state.skillBox.index = rows.length - 1;
      el.skillBox.innerHTML = head + rows.map((row, i) => {
        const on = state.pinned.includes(row.id);
        return `<button type="button" class="ag-mrow ag-srow${i === state.skillBox.index ? ' is-on' : ''}"`
          + ` data-ag="skill" data-sid="${esc(row.id)}">`
          + `<em>${row.auto ? '自动' : '点名'}</em><span>${esc(row.name)}</span>`
          + `<i class="ag-skill-check">${on ? '✓' : ''}</i></button>`;
      }).join('');
    }
    el.skillBox.hidden = false;
    const input = el.skillBox.querySelector('#agSkillQ');
    if (!input) return;
    input.addEventListener('input', () => {
      state.skillBox.query = input.value;
      state.skillBox.index = 0;
      renderSkillBox();
    });
    /* 搜索框里的方向键 / Enter 是「选技能」，不是「发消息」——
       这里不拦的话 Enter 会一路冒泡到面板，触发一次空发送。 */
    input.addEventListener('keydown', (event) => {
      event.stopPropagation();
      if (event.key === 'Enter' && event.isComposing) return;
      skillKey(event);
    });
    if (wasFocused) { input.focus(); input.setSelectionRange(caret, caret); }
    else input.focus();
  }

  function renderSkillChips() {
    if (!el.skillChips) return;
    const list = state.skillBox.list || [];
    const names = state.pinned.map((id) => {
      const hit = list.find((row) => row.id === id);
      return hit ? hit.name : id.replace(/^skill\./, '');
    });
    if (!names.length) { el.skillChips.hidden = true; el.skillChips.innerHTML = ''; return; }
    el.skillChips.hidden = false;
    el.skillChips.innerHTML = names.map((name, i) => (
      `<span class="ag-skill-chip"><b>${esc(name)}</b>`
      + `<button type="button" data-ag="unpin" data-sp="${i}" title="移除">×</button></span>`
    )).join('') + (state.pinned.length >= MAX_PIN
      ? '<span class="ag-skill-chip is-full">最多 ' + MAX_PIN + ' 个</span>' : '');
  }

  function skillKey(event) {
    if (!state.skillBox.open) return false;
    if (event.key === 'Escape') { event.preventDefault(); closeSkillBox(); return true; }
    const rows = state.skillBox.rows || [];
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const step = event.key === 'ArrowDown' ? 1 : -1;
      state.skillBox.index = (state.skillBox.index + step + rows.length) % Math.max(1, rows.length);
      renderSkillBox();
      return true;
    }
    if ((event.key === 'Enter' || event.key === 'Tab') && rows.length) {
      event.preventDefault();
      const row = rows[state.skillBox.index];
      if (row) { toggleSkill(row.id); renderSkillChips(); renderSkillBox(); }
      return true;
    }
    return false;
  }

  function render() {
    if (!el.dock) return;
    el.dock.hidden = !state.open || state.ball;
    el.dock.classList.toggle('is-desk', state.desk);
    renderRail();
    applyWidth();
    /* 球：本会话没打开过就什么都没有（入口只有顶栏那颗按钮），
       打开过后收起才有球可点；任务台里不挂球，那里已经有「回画布」。 */
    if (el.ball) {
      el.ball.hidden = state.desk || !state.opened || !state.ball;
      el.ball.classList.toggle('is-busy', !!state.busy);
      el.ball.classList.toggle('has-dot', state.unread > 0);
      el.ball.title = state.busy ? 'AI 助手正在回复 · 点击展开' : 'AI 助手 · 点击展开（可拖动）';
      if (!el.ball.hidden) applyBall();
    }
    const chip = document.getElementById('agentOpenBtn');
    if (chip) chip.classList.toggle('is-on', state.open && !state.ball);
    syncSelects();
    if (el.ctx) el.ctx.checked = state.ctxOn;
    if (el.auto) el.auto.checked = state.autoRun;
    if (el.status) {
      const agent = currentAgent();
      el.status.textContent = agent
        ? `已绑定本画布 · ${agent.name}`
        : '未配置助手';
    }
    if (el.title) {
      const row = currentThreadRow();
      el.title.textContent = state.desk
        ? (row && row.title) || '新任务'
        : ((currentAgent() && currentAgent().name) || 'AI 助手');
      el.title.title = state.desk ? '当前任务' : '';
    }
    if (el.deskBtn) {
      /* 任务台里这个按钮变成「回画布」：图标 ⇤ 太隐蔽，用户找不到出口 */
      el.deskBtn.textContent = state.desk ? '‹ 回画布' : '⤢';
      el.deskBtn.classList.toggle('is-wide', state.desk);
      el.deskBtn.title = state.desk
        ? '收起任务台，回到画布'
        : '展开成任务台（左栏会话 + 大对话区）';
    }
    if (el.collapseBtn) el.collapseBtn.hidden = state.desk;
    /* 上下文占用：让用户看见「这次模型会看到多少画布」。
       面板小，只报量级；真正在意的人可以把开关关掉对比效果。 */
    if (el.ctxBar) {
      const size = state.ctxOn ? buildContext().length : 0;
      el.ctxBar.hidden = !state.agentId;
      el.ctxBar.textContent = state.ctxOn ? `上下文 ${(size / 1000).toFixed(1)}k 字` : '上下文已关';
      el.ctxBar.classList.toggle('is-off', !state.ctxOn);
      el.ctxBar.title = state.ctxOn
        ? '每条消息都会把画布结构注入系统提示；超过 12k 字会被截断'
        : '不注入画布结构，助手只能按你的文字理解';
    }
    if (el.send) el.send.disabled = state.busy || !state.agentId;
    if (el.stop) el.stop.hidden = !state.busy;
    if (el.error) { el.error.textContent = state.error || ''; el.error.hidden = !state.error; }
  }

  function toggle(force) {
    const want = typeof force === 'boolean' ? force : !(state.open && !state.ball);
    state.ball = false;
    state.open = want;
    if (want) {
      state.opened = true;   // 本会话点开过：收起后才有球可点
      state.unread = 0;
      if (el.messages) el.messages.dataset.forceBottom = '1';
    }
    savePrefs();
    render();
  }

  function mount() {
    state.canvasId = canvasIdFromUrl();
    if (!state.canvasId) return;
    loadPrefs();
    /* 上次是任务台就还开任务台：这是工作区，不是临时弹层 */
    if (state.desk) { state.open = true; state.opened = true; }
    injectCss();

    const right = document.querySelector('.h3-top-right');
    if (right && !document.getElementById('agentOpenBtn')) {
      const btn = document.createElement('button');
      btn.className = 'h3-chip';
      btn.id = 'agentOpenBtn';
      btn.title = '画布右侧 AI 助手（可配置自己的 API / Key / 模型）';
      btn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">'
        + '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/>'
        + '<path d="M19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8z"/></svg>'
        + '<span>AI 助手</span>';
      btn.addEventListener('click', (event) => { event.stopPropagation(); toggle(); });
      right.insertBefore(btn, right.firstChild);
    }

    const dock = document.createElement('aside');
    dock.id = 'agentDock';
    dock.className = 'ag-dock';
    dock.hidden = true;
    dock.innerHTML = '<nav class="ag-rail" id="agRail">'
      + '<div class="ag-rail-top"><span class="ag-logo">✦</span><b>任务台</b>'
      + '<span class="ag-rail-sp"></span>'
      + '<button class="ag-icon" data-ag="newthread" title="新建任务">＋</button></div>'
      + '<div class="ag-rail-list" id="agRailList"></div>'
      + '<div class="ag-rail-foot" id="agRailFoot"></div></nav>'
      + '<div class="ag-maincol">'
      + '<div class="ag-head"><span class="ag-logo">✦</span>'
      + '<b class="ag-title" id="agTitle">AI 助手</b>'
      /* 标题栏不再放下拉：换助手、换模型都属于「这一轮怎么答」，全挪到输入框上方，
         标题栏只留标题和按钮。以前两个下拉挤在右上角，长得一样、职责不同，分不清。 */
      + '<button class="ag-icon" id="agDeskBtn" data-ag="desk" title="展开成任务台">⤢</button>'
      + '<button class="ag-icon" data-ag="manage" title="管理与配置">⚙</button>'
      + '<button class="ag-icon" data-ag="newthread" title="新建任务">＋</button>'
      + '<button class="ag-icon" id="agCollapseBtn" data-ag="collapse"'
      + ' title="收起成球：球可以拖着走，点一下就回来（双击标题栏同样）">›</button></div>'
      + '<div class="ag-sub"><span id="agStatus"></span>'
      + '<span class="ag-ctxbar" id="agCtxBar" hidden></span>'
      + '<label><input type="checkbox" id="agCtx">画布上下文</label>'
      + '<label><input type="checkbox" id="agAuto">自动执行</label></div>'
      + '<div class="ag-error" id="agError" hidden></div>'
      + '<div class="ag-quick" id="agQuick"></div>'
      + '<div class="ag-msgs" id="agMsgs"></div>'
      + '<div class="ag-input"><div class="ag-mention" id="agMention" hidden></div>'
      + '<div class="ag-skillbox" id="agSkillBox" hidden></div>'
      /* 助手 + 模型：都贴在输入框上方一行。换助手 = 换「谁在回答」，
         换模型 = 换「用哪个脑子」，都是发之前顺手改的事。 */
      + '<div class="ag-picks">'
      + '<select id="agAgentSel" class="ag-agent" title="切换助手（自动绑定本画布）"></select>'
      + '<select id="agModelSel" class="ag-model"'
      + ' title="模型：切换只影响下一轮，这段对话继续在"></select></div>'
      + '<div class="ag-skill-chips" id="agSkillChips" hidden></div>'
      + '<textarea id="agText" rows="3" '
      + 'placeholder="今天帮你做点什么？@ 引用节点，/ 调用指令，⚡ 挂载技能"></textarea>'
      + '<div class="ag-actions">'
      + '<button class="ag-mini ag-tool" type="button" data-ag="trigger" data-trigger="@" '
      + 'title="引用画布里的节点">@ 引用</button>'
      + '<button class="ag-mini ag-tool" type="button" data-ag="trigger" data-trigger="/" '
      + 'title="用一条现成指令起头">/ 指令</button>'
      + '<button class="ag-mini ag-tool" type="button" data-ag="skillbtn" '
      + 'title="挂载技能：助手按技能配方执行">⚡ 技能</button>'
      + '<span class="ag-hint">Enter 发送 · Shift+Enter 换行</span>'
      + '<button class="ag-mini" data-ag="stop" hidden>停止</button>'
      + '<button class="ag-primary" data-ag="send">发送</button></div></div>'
      /* 两个把手是「这扇窗」的，不是输入框的：必须挂在 .ag-input 外面。
         以前 grip 写在 ag-input 里，而 ag-input 是 position:sticky——把手就
         跟着粘在输入框左边，看着像输入区的一个装饰，拖起来也不跟面板边缘。 */
      + '<button class="ag-grip" type="button"'
      + ' title="拖动调整宽度：向左变大、向右变小；单击切换宽 / 窄">'
      + '<span>‹</span><span>›</span></button>'
      /* 右下角：一次调宽 + 调高（自由窗口才需要，任务台里自动藏掉） */
      + '<button class="ag-size" type="button" title="拖动缩放面板大小"></button></div>';
    document.body.appendChild(dock);

    /* 球：收起后的形态。能拖、贴边、带未读点，点一下原地长回面板。
       以前这里是右缘一条竖 tab：只能点、不能拖、还挡画布边缘。 */
    const ball = document.createElement('button');
    ball.id = 'agentBall';
    ball.className = 'ag-ball';
    ball.type = 'button';
    ball.hidden = true;
    ball.innerHTML = '<span class="ag-ball-core">✦</span><i class="ag-ball-dot"></i>';
    document.body.appendChild(ball);

    /* 拖出窗口时的提示：不给提示，「拖出去松手」没人猜得到 */
    const drop = document.createElement('div');
    drop.id = 'agDrop';
    drop.className = 'ag-drop';
    drop.hidden = true;
    drop.innerHTML = '<span>松手收成球</span>';
    document.body.appendChild(drop);

    const cfg = document.createElement('div');
    cfg.id = 'agentCfg';
    cfg.className = 'ag-cfg';
    cfg.hidden = true;
    document.body.appendChild(cfg);

    el.dock = dock;
    el.ball = ball;
    el.drop = drop;
    el.cfg = cfg;
    el.quick = dock.querySelector('#agQuick');
    el.messages = dock.querySelector('#agMsgs');
    el.text = dock.querySelector('#agText');
    el.agentSel = dock.querySelector('#agAgentSel');
    el.modelSel = dock.querySelector('#agModelSel');
    el.ctx = dock.querySelector('#agCtx');
    el.ctxBar = dock.querySelector('#agCtxBar');
    el.auto = dock.querySelector('#agAuto');
    el.status = dock.querySelector('#agStatus');
    el.send = dock.querySelector('[data-ag="send"]');
    el.stop = dock.querySelector('[data-ag="stop"]');
    el.error = dock.querySelector('#agError');
    el.railList = dock.querySelector('#agRailList');
    el.railFoot = dock.querySelector('#agRailFoot');
    el.mention = dock.querySelector('#agMention');
    el.skillBox = dock.querySelector('#agSkillBox');
    el.skillChips = dock.querySelector('#agSkillChips');
    el.title = dock.querySelector('#agTitle');
    el.deskBtn = dock.querySelector('#agDeskBtn');
    el.collapseBtn = dock.querySelector('#agCollapseBtn');
    el.grip = dock.querySelector('.ag-grip');
    el.size = dock.querySelector('.ag-size');
    el.quick.innerHTML = QUICK_PROMPTS.map((q) =>
      `<button class="ag-chip" type="button" data-ag="suggest" data-prompt="${esc(q.prompt)}"`
      + ` title="${esc(q.prompt)}">${esc(q.title)}</button>`).join('');
    applyWidth();
    applyBall();
    bindGrip(dock);
    bindSize(dock);
    bindMove(dock);
    bindBall(ball);
    autosizeInput();
    /* 窗口变了先夹几何：不然拖到右下的面板会跟着屏幕一起「出界」 */
    window.addEventListener('resize', () => { applyWidth(); applyBall(); });

    // 面板内的键盘/指针事件不能漏给上游（Delete 删节点、Ctrl+S 保存…）
    ['click', 'pointerdown'].forEach((type) => {
      dock.addEventListener(type, (event) => event.stopPropagation());
      cfg.addEventListener(type, (event) => event.stopPropagation());
    });
    dock.addEventListener('keydown', (event) => event.stopPropagation());
    cfg.addEventListener('keydown', (event) => event.stopPropagation());

    dock.addEventListener('click', async (event) => {
      const hit = event.target.closest('[data-ag]');
      if (!hit) {
        /* 点空白处收起 @ / 指令选择器；点选择器本身和输入框不算「外面」 */
        if (!event.target.closest('#agMention, #agText')) closeMention();
        if (!event.target.closest('#agSkillBox, #agText, [data-ag="skillbtn"]')) closeSkillBox();
        return;
      }
      const action = hit.dataset.ag;
      if (action === 'collapse') {
        /* 任务台里的「收起」= 退回画布上的面板，不是把助手整个关掉 */
        if (state.desk) { setDesk(false); return; }
        toBall();
        return;
      }
      if (action === 'desk') { setDesk(!state.desk); return; }
      if (action === 'manage') { openConfig(); return; }
      if (action === 'newthread') { await newThread(); return; }
      if (action === 'trigger') { insertTrigger(hit.dataset.trigger || '@'); return; }
      if (action === 'mention') { pickMention(Number(hit.dataset.mi)); return; }
      if (action === 'skillbtn') {
        if (state.skillBox.open) { closeSkillBox(); } else { openSkillBox(); }
        return;
      }
      if (action === 'skill') {
        toggleSkill(hit.dataset.sid || '');
        renderSkillChips();
        renderSkillBox();
        return;
      }
      if (action === 'unpin') {
        state.pinned.splice(Number(hit.dataset.sp), 1);
        renderSkillChips();
        renderSkillBox();
        return;
      }
      if (action === 'openthread') {
        await openThread(hit.dataset.cid, hit.dataset.aid, hit.dataset.tid);
        return;
      }
      if (action === 'dropthread') {
        event.stopPropagation();
        await dropThread(hit, hit.dataset.cid, hit.dataset.aid, hit.dataset.tid);
        return;
      }
      if (action === 'stop') {
        state.aborted = true;
        if (state.controller) state.controller.abort();
        return;
      }
      if (action === 'send') {
        const text = el.text.value.trim();
        el.text.value = '';
        send(text);
        return;
      }
      if (action === 'suggest') { usePrompt(hit.dataset.prompt); return; }
      if (action === 'copy') {
        const msg = state.messages[Number(hit.dataset.mi)];
        await copyText(textOf(msg || {}));
        return;
      }
      if (action === 'quote') {
        const msg = state.messages[Number(hit.dataset.mi)];
        usePrompt(textOf(msg || {}));
        return;
      }
      if (action === 'reask') {
        const index = Number(hit.dataset.mi);
        const source = [...state.messages.slice(0, index)].reverse()
          .find((m) => m.role === 'user' && !m.kind);
        if (source) usePrompt(source.content);
        return;
      }
      if (action === 'runstep' || action === 'skipstep') {
        const msg = state.messages[Number(hit.dataset.mi)];
        const step = stepAt(msg, hit.dataset.si);
        if (!step) return;
        if (action === 'skipstep') {
          step.status = 'skipped';
          renderMessages();
          if (!stepsOf(msg).some((row) => row.status === 'pending' || row.status === 'confirm')) {
            await sendResults(msg);
          }
          return;
        }
        step.status = 'pending';
        await runPending(msg);
        return;
      }
      if (action === 'runall' || action === 'skipall') {
        const msg = state.messages[Number(hit.dataset.mi)];
        if (!msg) return;
        stepsOf(msg).forEach((step) => {
          if (step.status === 'confirm') step.status = action === 'runall' ? 'pending' : 'skipped';
        });
        renderMessages();
        if (action === 'runall') await runPending(msg);
        else await sendResults(msg);
      }
    });

    dock.addEventListener('change', (event) => {
      if (event.target === el.agentSel) { switchAgent(el.agentSel.value); return; }
      if (event.target === el.modelSel) { chooseModel(el.modelSel.value); return; }
      if (event.target === el.ctx) { state.ctxOn = el.ctx.checked; savePrefs(); render(); return; }
      if (event.target === el.auto) { state.autoRun = el.auto.checked; savePrefs(); }
    });

    el.text.addEventListener('input', () => { autosizeInput(); syncMention(); });
    el.text.addEventListener('click', syncMention);
    el.text.addEventListener('blur', () => setTimeout(() => {
      /* 点选择器里的项时输入框会先 blur：留一点时间让 click 落地再收 */
      if (document.activeElement !== el.text) closeMention();
    }, 160));
    el.text.addEventListener('keydown', (event) => {
      if (mentionKey(event)) return;
      if (state.skillBox.open && event.key === 'Escape') {
        event.preventDefault(); closeSkillBox(); return;
      }
      if (event.key === 'Enter' && !event.shiftKey) {
        /* 中文输入法合成中按 Enter 是「选词」，不是「发送」。
           少这一条，打「yuyejie」会直接把半截拼音发出去。 */
        if (event.isComposing || event.keyCode === 229) return;
        event.preventDefault();
        const text = el.text.value.trim();
        el.text.value = '';
        autosizeInput();
        closeMention();
        send(text);
      }
    });

    cfg.addEventListener('click', (event) => {
      const hit = event.target.closest('[data-cfg]');
      if (!hit) return;
      onConfigAction(hit.dataset.cfg, hit);
    });
    cfg.addEventListener('change', (event) => {
      if (event.target.name === 'type') {
        state.draft.type = event.target.value;
        renderConfig();
        cfgMsg('已切换运行方式，请补齐对应配置');
        return;
      }
      if (event.target.name === 'provider_ref' || event.target.name === 'model_ref') {
        if (!state.draft) state.draft = newDraft();
        state.draft.provider_ref = String(
          (el.cfg.querySelector('[name="provider_ref"]') || {}).value || '');
        state.draft.model_ref = String(
          (el.cfg.querySelector('[name="model_ref"]') || {}).value || '');
        syncLinkFields();
        return;
      }
      if (event.target.name !== 'preset') return;
      const preset = PRESETS.find((p) => p.key === event.target.value);
      if (!preset || !preset.base) return;
      const base = cfg.querySelector('[name="base_url"]');
      const models = cfg.querySelector('[name="models"]');
      if (base) base.value = preset.base;
      if (models) models.value = preset.models.join(', ');
      cfgMsg(`已填入 ${preset.name} 的示例地址与模型，请按服务商文档核对并填写 Key`);
    });

    // Esc 只接管管理弹窗：上游自己也用 Esc 关面板，别抢
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && state.configOpen) {
        event.stopPropagation();
        closeConfig();
      }
    }, true);

    renderMessages();
    render();
    loadState().then(() => {
      renderMessages();
      if (state.desk) loadOverview();
    });
    // 画布是异步载入的，settings.agentId 可能晚到；到了就以「本画布的 agent」为准
    setTimeout(reconcileCanvasBinding, 1200);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount, { once: true });
  else mount();

  /* 画布编排的共享入口：实时桥（canvas-live-bridge.js）与外部 AI 都从这里改画布。
     「怎么建节点 / 怎么算落点 / 改完怎么落盘重绘」只有这一份实现，别在别处再写一遍。 */
  window.__cagent = { runTool, createNodeLocal, commit, canvasState: st, promptOf, nodeBrief,
    /* 实时桥（MCP 的 canvas_tools / canvas_agent_tool）报能力用：名字 + 中文标签 + 读写 */
    toolList: () => AGENT_TOOL_NAMES.map((name) => ({
      name, label: TOOL_LABEL[name] || name, write: AGENT_TOOL_WRITE.has(name) })) };

  /* 测试钩子（vm 回归用）：阶段 2 的纯函数（切块后的解析、差异、卡片）都在这里，
     浏览器里跑不了单测，但它们是「看得对不对」的全部依据。 */
  window.__agent = { state, buildContext, parseToolCalls, runTool, promptOf, nodeBrief,
    isAllowed, groupOf, renderMessages, render, renderConfig, mount, toggle,
    loadState, switchAgent, openConfig, closeConfig, send,
    diffLines, stepsOf, textOf, stepAt, stepHtml, finishStream, blocksHtml,
    /* 任务台：左栏分组与会话切换（渲染是纯函数，vm 里可断言） */
    railHtml, relTime, mentionRows, currentThreadRow, toMessages,
    setDesk, openThread, newThread, dropThread, loadOverview, insertTrigger,
    /* 模型：记住选择、换模型不动会话（e2e c189 锁这条） */
    chooseModel, restoreModel, modelKey,
    /* 窗口手势：几何夹取 / 吸附 / 球（c190 在 vm 里直接调这些） */
    clampRect, snapRect, clampBall, rectOrDefault, applyWidth, applyBall,
    toBall, fromBall };
})();
