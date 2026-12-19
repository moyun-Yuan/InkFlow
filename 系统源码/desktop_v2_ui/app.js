"use strict";

const byId = (id) => document.getElementById(id);
const parts = {
    left: byId("left"),
    center: byId("center"),
    breadcrumb: byId("breadcrumb"),
    connection: byId("connection"),
    theme: document.querySelector('[data-action="theme"]'),
    notice: byId("notice"),
    drawerScrim: byId("drawer-scrim"),
};
const route = new URLSearchParams(location.search);
const httpBridge = route.get("bridge") === "http" || /^https?:$/.test(location.protocol);
const browserMode = () => httpBridge && !window.pywebview?.api?.call;
const scoreFormat = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });
const names = new Intl.NumberFormat("zh-CN");
const format = (value) => names.format(Number(value) || 0);
function formatCooldown(value) {
    const seconds = Math.max(0, Math.ceil(Number(value) || 0));
    const minutes = Math.floor(seconds / 60);
    if (minutes >= 60) return `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分`;
    if (minutes) return `${minutes} 分 ${seconds % 60} 秒`;
    return `${seconds} 秒`;
}
const SERIAL_PLANNING_WORDS = 2100;
const workType = item => item?.work_type === "short_story" ? "short_story" : "novel";
const isStory = item => workType(item) === "short_story";
const allChapters = (project) => Array.isArray(project?.chapters) ? project.chapters : [];
const list = (value) => Array.isArray(value) ? value : [];
const written = (chapter) => Boolean(chapter?.body?.trim());
const statusOf = (chapter) => chapter?.plot_audit?.manual_release ? "人工放行" : chapter?.plot_audit?.passed === true ? "已验收" : written(chapter) ? "有正文" : "未写";
const asText = (value) => typeof value === "string" ? value : "";
const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (letter) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[letter]);
const short = (value, count = 120) => {
    const text = asText(value);
    return text.length > count ? text.slice(0, count) + "…" : text;
};
const volumeOf = (project) => list(project?.master_outline?.volumes || project?.volumes);
function platformDefaults(channel = "女频") {
    const isMale = channel === "男频";
    return {
        goal: isMale ? 1000000 : 800000,
        chapter_size: SERIAL_PLANNING_WORDS,
    };
}

const state = {
    loaded: false,
    books: [],
    shelfType: "novel",
    bookQuery: "",
    storyDraft: null,
    trash: [],

    wizardCatalog: null,
    models: [],
    mock: false,
    configured: false,
    resumeToFinish: false,
    settings: {},
    project: null,
    activeChapter: null,
    immersive: false,
    page: "quick",
    workspace: "writing",
    editor: "monitor",
    openingChannel: "女频",
    hub: { providers: [], routes: {}, fallback_pool: [] },
    selectedProvider: "gemini",
    providerFeedback: null,
    spec: null,
    wizardSpec: null,
    projectSpec: null,
    specBase: null,
    specOpen: false,
    dirty: false,
    specDirty: false,
    text: null,
    job: null,
    shelfJobs: new Map(),
    busyHint: "",
    pollingJobs: false,
    delivery: null,
    chat: newConversation(),
    bookEdit: newBookEdit(),
    bookEdits: new Map(),
    background: new Map(),
    ideas: newIdeas(),
    wizard: newWizard(),
    pending: false,
    polling: false,
    writingStyle: "",
    serialNotes: "",
    chapterQuery: "",
    reader: { focus: false, reading: false, size: 18 },
    factsFilter: "hooks",
    logsFilter: "key",
    storyLookup: null,
    submissionDrafts: new Map(),
    projectDetails: new Map(),
    publishLockOpen: false,
    drawer: "",
};
let viewEnterTimer;
let noticeTimer;
let noticeHideTimer;
let noticeUndoHandler = null;
let editorPointer = null;
let renderAfterEditorPointer = false;
let isComposing = false;
const armedTimers = new WeakMap();
const numberTweens = new WeakMap();
const prefersReducedMotion = () => window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ?? false;
let aiQueue = Promise.resolve();
let diagnosticsRequest = 0;
let viewRevision = 0;
let diagnosticPage = null;
let errorPage = null;
let errorRequest = 0;
const editorKey = (pid = state.project?.id) => "editor:" + pid;
const reviewKey = (pid = state.project?.id) => "review:" + pid;
const submissionKey = (pid = state.project?.id) => "submission:" + pid;
const fanqieKey = (pid = state.project?.id) => "fanqie:" + pid;
const planIsStale = draft => draft.plan_basis && state.project.editor_basis
    ? draft.plan_basis !== state.project.editor_basis
    : (draft.plan_revision ?? draft.base_revision) !== state.project.revision;
const inBackground = key => state.background.has(key);
const onOpening = page => !state.project && state.page === page;
const PROJECT_WORKSPACES = [
    ["writing", "写作"],
    ["assessment", "评估"],
    ["facts", "跨章事实"],
    ["logs", "日志"],
];
const OPENING_SAMPLE_CHAPTERS = 10;
const inWriting = () => state.project && state.workspace === "writing";
const inModels = () => state.workspace === "models";
const onEditor = pid => state.project?.id === pid && inWriting() && state.editor === "edit";
const viewKey = () => JSON.stringify([state.project?.id,state.activeChapter,state.page,state.workspace,state.editor]);

function newIdeas() {
    return { channel: "女频", goal: "", genre: "", prompt: "", results: [] };
}

function newConversation(channel = "女频") {
    return { sid: null, messages: [], framework: null, composer: "", plan: null, retry: false,
        channel, goal: "", changed: false };
}

function newBookEdit() {
    return {
        draft: null, composer: "", question: "", auditScope: "", auditChapter: null, restart: false,
        batchReplace: { find: "", replace: "", start: 1, end: "", includeTitles: false, includeOutlines: false, syncNames: false, preview: null },
    };
}

function newWizard() {
    return { index: 0, answers: {}, options: [], plan: null, token: null, custom: "", tagGroups: new Set() };
}

const WIZARD = [
    ["world", "故事背景", "故事发生在哪儿？"],
    ["hero", "开篇变故", "第一章出什么事？"],
    ["power", "第一次反击", "主角怎么扳回来？"],
];
const LOCAL_WIZARD = {
    world: [
        ["身份与资源的错位", "主角被剥夺原有的优渥条件或正当席位，却握有一项对手急需、只有自己能兑现的底牌。"],
        ["带代价的逆天机制", "危机降临前激活专属能力或信息差，每次动用都能撬动高额收益，但会引来更强窥探或倒计时压力。"],
        ["利益捆绑的高压关系", "原本对立或疏远的双方因一场突发变故被迫绑在同一条船上，谁先违约谁就要承担全盘出局的代价。"],
    ],
    hero: [
        ["开局被逼当众退让", "第一章开场对手就带着既成事实逼主角交出核心利益或名分，主角当场掀桌并亮出反制底线。"],
        ["生存危机倒计时开启", "距离剧变、断供或清算只剩最后期限，身边人还在争夺蝇头小利，主角已开始抢占最关键的生存筹码。"],
        ["契约与立场的突发翻转", "一场众人看笑话的公开场合里，最不被看好的主角直接换掉合作对象，令原主谋措手不及。"],
    ],
    power: [
        ["当场兑现首次硬核收益", "不靠口头辩解，直接用能力、先知或实力拿下一笔肉眼可见的利益，让对手当场咽下苦果。"],
        ["精准掐住对手命门反将一军", "利用对手最想掩盖的把柄或最依赖的渠道反手设局，迫使对方在众目睽睽下低头认栽。"],
        ["借势破局并锁定下一轮猎物", "用一次漂亮的绝地反击赢下关键盟友或新身份，同时顺藤摸瓜锁定幕后真正的利益大鱼。"],
    ],
};

function currentModel() {
    // All operations follow Model Center's per-role routing; no global "main model" override.
    return "";
}

function cleanBookTitleInput(raw) {
    let s = String(raw || "").trim();
    if (!s) return { cleaned: "", autoFixed: false };
    const before = s;
    s = s.replace(/[《》〈〉【】\[\]「」『』()（）<>""“”'']/gu, "");
    s = s.replace(/,/g, "，").replace(/\?/g, "？").replace(/!/g, "！");
    s = s.replace(/[！]{2,}/gu, "！").replace(/[？]{2,}/gu, "？").replace(/[，、；;]{2,}/gu, "，");
    s = s.replace(/[。．·—\-]+/gu, " ").replace(/[:：]+/gu, "，");
    s = s.replace(/\s+/gu, "").replace(/^，+|，+$/gu, "");
    // Keep at most 1 allowed punctuation mark by trimming trailing/extra commas
    let punctSeen = 0;
    s = Array.from(s).filter((ch) => {
        if ("，？！".includes(ch)) {
            punctSeen += 1;
            return punctSeen <= 1;
        }
        return true;
    }).join("");
    return { cleaned: s, autoFixed: s !== before };
}

function applyGenreIntelligence(genre, spec, { isNewBook = true } = {}) {
    if (isStory(spec)) return { era: "", channelSwitched: "" };
    const g = String(genre || "").trim();
    const meta = state.wizardCatalog?.genre_meta?.[g];
    if (!meta || !spec) return { era: "", channelSwitched: "" };
    let channelSwitched = "";
    if (isNewBook && meta.exclusive_channel && spec.channel !== meta.exclusive_channel) {
        spec.channel = meta.exclusive_channel;
        applyChannelDefaults(spec);
        state.openingChannel = meta.exclusive_channel;
        channelSwitched = meta.exclusive_channel;
    }
    let appliedEra = "";
    if (meta.era) {
        const eras = mainEraTags();
        const tags = tagValues(spec.tags).filter((t) => !eras.includes(t));
        tags.unshift(meta.era);
        spec.tags = [...new Set(tags)].join("、");
        appliedEra = meta.era;
    }
    return { era: appliedEra, channelSwitched };
}

const BASIC_CATALOG = {
    book_channels: ["男频", "女频"],
    channels: ["AI 推荐", "男频", "女频"],
    tracks: {
        "现言甜宠": ["先婚后爱", "双向暗恋", "破镜重圆", "欢喜冤家"],
        "豪门职场": ["真假千金", "协议婚约", "律政职场", "商战继承"],
        "都市生活": ["职业成长", "邻里生活", "小城经营"],
        "女频悬疑": ["女主刑侦", "民俗异闻", "宅门旧案"],
        "悬疑灵异": ["规则怪谈", "小城旧案", "密室推理"],
        "玄幻仙侠": ["宗门修行", "凡人流", "御兽"],
        "科幻末世": ["极寒封城", "末日囤货", "机械叛乱"],
        "历史架空": ["王朝权谋", "古代经商", "基建种田"],
    },
    tags: {
        "主时空": ["现代", "古代", "未来", "异世界", "民国"],
        "地点与场景": ["校园", "职场", "县城", "宗门", "庙堂", "边地"],
        "常用标签": ["重生", "穿越", "系统", "无系统", "复仇", "开局打脸", "经营", "成长", "先婚后爱", "甜宠", "快节奏", "悬疑", "无感情线"],
    },
};
const categoryNames = {
    continuity: "连续性", knowledge: "角色知情", causality: "因果",
    beats: "章纲节拍", progression: "章节推进", resolution: "收束",
    payoff: "情绪兑现", hook: "章尾钩子", rules: "作者硬规则", setting: "设定", opening: "开篇盲测",
};
const gradeNames = { pass: "合理", strong: "成立", setup: "有效蓄势", weak: "偏弱", missing: "缺失", blocking: "阻断" };

function showNotice(message, optsOrError = false) {
    if (!message) return;
    const opts = typeof optsOrError === "boolean" ? { error: optsOrError } : (optsOrError || {});
    const isError = Boolean(opts.error);
    clearTimeout(noticeTimer);
    clearTimeout(noticeHideTimer);
    noticeUndoHandler = typeof opts.onUndo === "function" ? opts.onUndo : null;
    const undoBtn = noticeUndoHandler
        ? ` <button type="button" class="notice-undo" data-action="notice-undo">${escape(opts.undoLabel || "撤销")}</button>`
        : "";
    parts.notice.innerHTML = `<span class="notice-text">${escape(String(message))}</span>${undoBtn}`;
    tagEmojiGlyphs(parts.notice);
    parts.notice.classList.toggle("error", isError);
    parts.notice.hidden = false;
    parts.notice.dataset.state = "open";
    const duration = opts.duration || (noticeUndoHandler ? 6000 : isError ? 6500 : 3200);
    noticeTimer = setTimeout(() => dismissNotice(), duration);
}

function dismissNotice() {
    clearTimeout(noticeTimer);
    clearTimeout(noticeHideTimer);
    if (parts.notice.hidden) return;
    if (prefersReducedMotion()) {
        parts.notice.hidden = true;
        delete parts.notice.dataset.state;
        noticeUndoHandler = null;
        return;
    }
    parts.notice.dataset.state = "closing";
    noticeHideTimer = setTimeout(() => {
        parts.notice.hidden = true;
        delete parts.notice.dataset.state;
        noticeUndoHandler = null;
    }, 220);
}

function showOperationError(label, detail, pid, key = "") {
    const panel = byId("operation-error");
    if (!panel) return;
    panel.dataset.operation = key;
    panel.querySelector("[data-error-title]").textContent = label;
    panel.querySelector("[data-error-detail]").textContent = detail || "操作失败，请重试。";
    panel.querySelector("details").open = false;
    panel.querySelector("[data-action='open-diagnostics']").dataset.pid = pid || "";
    panel.hidden = false;
}

function disarmButton(el) {
    if (!el || !el.isConnected) return;
    clearTimeout(armedTimers.get(el));
    armedTimers.delete(el);
    if (el.dataset.origHtml !== undefined) {
        el.innerHTML = el.dataset.origHtml;
        delete el.dataset.origHtml;
    }
    delete el.dataset.armed;
    el.classList.remove("is-armed");
}

function disarmAllButtons() {
    for (const el of document.querySelectorAll("[data-armed]")) disarmButton(el);
}

function requireArm(el, confirmLabel = "再点确认") {
    if (!el) return true;
    if (el.dataset.armed === "true") {
        disarmButton(el);
        return true;
    }
    disarmAllButtons();
    el.dataset.armed = "true";
    el.dataset.origHtml = el.innerHTML;
    el.textContent = confirmLabel;
    el.classList.add("is-armed");
    const t = setTimeout(() => disarmButton(el), 3600);
    armedTimers.set(el, t);
    return false;
}

function tweenNumber(el, nextValue) {
    if (!el) return;
    const target = Number(nextValue) || 0;
    const prevRaw = el.dataset.numVal !== undefined ? Number(el.dataset.numVal) : Number(String(el.textContent || "").replace(/[^\d.-]/g, ""));
    el.dataset.numVal = String(target);
    const prevCancel = numberTweens.get(el);
    if (prevCancel) prevCancel();
    if (!Number.isFinite(prevRaw) || prevRaw === target || prefersReducedMotion()) {
        el.textContent = format(target);
        return;
    }
    const start = performance.now();
    const dur = 260;
    let rafId = 0;
    const step = (now) => {
        const p = Math.min(1, (now - start) / dur);
        const eased = 1 - Math.pow(1 - p, 3);
        const cur = Math.round(prevRaw + (target - prevRaw) * eased);
        el.textContent = format(cur);
        if (p < 1 && el.isConnected) {
            rafId = requestAnimationFrame(step);
        } else {
            el.textContent = format(target);
            numberTweens.delete(el);
        }
    };
    rafId = requestAnimationFrame(step);
    numberTweens.set(el, () => cancelAnimationFrame(rafId));
}

// Text that changes in place (status lines, badges, step counters) morphs for a
// beat so the reader notices *that* it changed. Interruptible by design.
function swapText(el, text) {
    if (!el) return;
    const next = String(text ?? "");
    if (el.textContent === next) return;
    if (prefersReducedMotion() || typeof el.animate !== "function") {
        el.textContent = next;
        return;
    }
    for (const anim of el.getAnimations()) anim.cancel();
    const out = el.animate(
        [{ opacity: 1 }, { opacity: 0 }],
        { duration: 110, easing: "cubic-bezier(0.4, 0, 1, 1)" },
    );
    out.finished.then(() => {
        el.textContent = next;
        el.animate(
            [{ opacity: 0 }, { opacity: 1 }],
            { duration: 190, easing: "cubic-bezier(0.22, 1, 0.36, 1)" },
        );
    }).catch(() => { el.textContent = next; });
}

// Page change inside the workbench: the reading pane morphs instead of snapping,
// so a switch reads as "this became that" rather than a repaint.
// 节点状态一变，就让一股墨流从节点上走过：读起来是「流过来了」，不是「突然变色」。
function markNodeFlip(nodeEl, stateName) {
    if (!nodeEl) return;
    const prev = nodeEl.dataset.wfState || "";
    nodeEl.dataset.wfState = stateName;
    if (prev === stateName || prefersReducedMotion()) return;
    nodeEl.classList.remove("is-flip");
    void nodeEl.getBoundingClientRect();
    nodeEl.classList.add("is-flip");
    clearTimeout(nodeEl.flipTimer);
    nodeEl.flipTimer = setTimeout(() => nodeEl.classList.remove("is-flip"), 1100);
}

// 全局沉浸阅读：把书架、面板、顶栏全部让开，只留一页纸。
function applyImmersive() {
    const eligible = Boolean(inWriting() && state.editor === "body");
    const on = Boolean(state.immersive && eligible);
    if (state.immersive && !eligible) state.immersive = false;
    document.body.classList.toggle("immersive", on);
    const btn = parts.center?.querySelector("[data-immersive-btn]");
    if (btn) swapText(btn, on ? "退出沉浸" : "沉浸阅读");
    if (on && parts.center) parts.center.scrollTop = 0;
}

function syncTabPills(root = document) {
    // 先读完所有标签条的几何，再统一写入变量，避免读写交错引发多次强制回流。
    const plans = [];
    for (const bar of root.querySelectorAll(".tabs")) {
        const active = bar.querySelector('.tab[aria-selected="true"]');
        const tabs = bar.querySelectorAll(".tab");
        if (!active || tabs.length <= 1) {
            plans.push({ bar, drop: true });
            continue;
        }
        const w = active.offsetWidth;
        const h = active.offsetHeight;
        if (w <= 0 || h <= 0) continue;
        plans.push({ bar, x: active.offsetLeft, y: active.offsetTop, w, h });
    }
    for (const plan of plans) {
        const { bar } = plan;
        if (plan.drop) {
            delete bar.dataset.hasPill;
            continue;
        }
        const firstMount = !bar.dataset.hasPill;
        if (firstMount) bar.classList.add("no-pill-transition");
        bar.style.setProperty("--pill-x", `${plan.x}px`);
        bar.style.setProperty("--pill-y", `${plan.y}px`);
        bar.style.setProperty("--pill-w", `${plan.w}px`);
        bar.style.setProperty("--pill-h", `${plan.h}px`);
        bar.dataset.hasPill = "1";
        if (firstMount) requestAnimationFrame(() => bar.classList.remove("no-pill-transition"));
    }
}

function button(label, action, { tone = "", attrs = "", disabled = false } = {}) {
    return `<button type="button" class="button ${tone}" data-action="${action}" ${attrs} ${disabled ? "disabled" : ""}>${escape(label)}</button>`;
}

function cancelButton(key, tone = "compact quiet") {
    return button("停止生成", "cancel-ai", {tone, attrs: `data-key="${escape(key)}"`});
}

function tab(label, action, val, active) {
    return `<button type="button" class="tab" role="tab" data-action="${action}" data-val="${val}" aria-selected="${active}">${escape(label)}</button>`;
}

const iconPaths = {
    plus: '<path d="M8 3.5v9m-4.5-4.5h9"/>',
    wizard: '<path d="M3 2.5h10a.8.8 0 0 1 .8.8v2.1l-5 5v2l-2 2v-4l-5-5V3.3a.8.8 0 0 1 .8-.8z"/>',
    chat: '<path d="M3.2 3.1h9.6c.8 0 1.4.6 1.4 1.4v5.7c0 .8-.6 1.4-1.4 1.4H7l-3.8 2.5v-2.5c-.8 0-1.4-.6-1.4-1.4V4.5c0-.8.6-1.4 1.4-1.4zM5 7.4h6"/>',
    quick: '<path d="M8 1.8 9.7 6.3 14.2 8 9.7 9.7 8 14.2 6.3 9.7 1.8 8 6.3 6.3 8 1.8z"/>',
    trash: '<path d="M2.6 4.2h10.8M6 4.2V2.5h4v1.7m2.3 0-.7 9.3H4.4l-.7-9.3M6.5 7v3.7M9.5 7v3.7"/>',
    sun: '<circle cx="8" cy="8" r="3"/><path d="M8 1.5v1m0 11v1m-6.5-6.5h1m11 0h1M3.4 3.4l.7.7m7.8 7.8.7.7m0-9.2-.7.7m-7.8 7.8-.7.7"/>',
    moon: '<path d="M13.8 9.8A5.9 5.9 0 0 1 6.2 2.2a6 6 0 1 0 7.6 7.6z"/>',
    writing: '<path d="m9.8 3.2 3 3M2.5 13.5l3.3-.7 7.4-7.4a1.5 1.5 0 0 0-2.1-2.1l-7.4 7.4-.7 2.8ZM8 13.5h5.5"/>',
    assessment: '<path d="M3 2.5h10v11H3zM5.5 9.5l1.5 1.4 3.5-3.6M5.5 5.5h5"/>',
    facts: '<path d="M4 3h8v10H4zM2 5h3m-3 3h3m-3 3h3M7 6h3M7 9h3"/>',
    logs: '<path d="M4 3h8v10H4zM6 6h4M6 8h4m-4 2h4"/>',
};

function icon(name) {
    return `<svg class="icon" viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${iconPaths[name]}</svg>`;
}

function applyTheme(dark) {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    const label = dark ? "白天" : "夜间";
    parts.theme.innerHTML = icon(dark ? "sun" : "moon") + '<span class="theme-label">' + label + '</span>';
    parts.theme.title = "切换到" + label + "模式";
    parts.theme.setAttribute("aria-pressed", String(dark));
    document.querySelector('meta[name="theme-color"]').content = dark ? "#0B0D12" : "#F2F4F7";
}

function restoreTheme() {
    applyTheme(document.documentElement.dataset.theme === "dark");
}

function input(label, name, value, { wide = false, type = "text", attrs = "", placeholder = "" } = {}) {
    return `<label class="field${wide ? " wide" : ""}"><span>${escape(label)}</span>
        <input type="${type}" name="${name}" value="${escape(value)}" placeholder="${escape(placeholder)}" ${attrs}>
    </label>`;
}

function area(label, name, value, placeholder = "", attrs = "") {
    return `<label class="field wide"><span>${escape(label)}</span>
        <textarea name="${name}" placeholder="${escape(placeholder)}" ${attrs}>${escape(value)}</textarea>
    </label>`;
}

async function call(method, args = {}, opts = {}) {
    if (opts.signal?.aborted) throw new DOMException("操作已取消", "AbortError");
    const payloadArgs = opts.opId ? { ...args, op_id: opts.opId } : args;
    let result;
    if (window.pywebview?.api?.call) {
        result = await window.pywebview.api.call(method, payloadArgs);
    } else if (httpBridge) {
        const response = await fetch("/api", {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-OneClick-Client": "browser" },
            body: JSON.stringify({ method, args: payloadArgs }),
            signal: opts.signal,
        });
        result = await response.json();
    } else {
        throw new Error("桌面连接尚未就绪。");
    }
    if (opts.signal?.aborted) throw new DOMException("操作已取消", "AbortError");
    if (!result?.ok) {
        const detail = result?.error || "操作失败，请重试。";
        const hint = hardStopHint(result?.error_info, "");
        const error = new Error(hint ? hint + " " + detail : detail);
        error.error_info = result?.error_info;
        throw error;
    }
    return result.data;
}

function downloadFile(name, blob) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function fileContents(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
        reader.onerror = () => reject(new Error("无法读取选中的作品文件。"));
        reader.readAsDataURL(file);
    });
}

function proposalSpec(project) {
    const specs = project?.master_outline || {};
    const genre = project?.genre || "";
    const ch = project?.channel || (genre.startsWith("女频") ? "女频" : genre.startsWith("男频") ? "男频" : (state.openingChannel || "女频"));
    const defs = platformDefaults(ch);
    return {
        work_type: workType(project),
        viewpoint: project?.viewpoint || "auto",
        idea_id: project?.idea_id || "",
        title: project?.title || "",
        genre,
        seed: project?.seed || project?.premise || "",
        goal: project?.goal || (isStory(project) ? 12000 : defs.goal),
        chapter_size: project?.chapter_size || defs.chapter_size,
        rules: typeof project?.rules === "string" ? project.rules : asText(project?.prose_rules?.guidance),
        canon_locks: asText(project?.canon_locks),
        blocked_words: list(project?.prose_rules?.blocked).join("\n"),
        throughline: project?.throughline || specs.throughline || "",
        threads: project?.threads || specs.threads || "",
        ending: project?.ending || specs.ending || "",
        volumes: structuredClone(volumeOf(project)),
        channel: ch,
        subgenre: project?.subgenre || "",
        writing_style: project?.writing_style || "",
        tags: Array.isArray(project?.tags || project?.launch?.tags)
            ? (project.tags || project.launch.tags).join("、") : asText(project?.tags),
    };
}

function resetIdeas() {
    cancelAI("ideas");
    state.ideas = newIdeas();
    // 灵感选中态保存在开书表单中，错误由公共错误面板显示。
    state.spec = proposalSpec(null);
    state.specOpen = false;
    const panel = byId("operation-error");
    if (panel?.dataset.operation === "ideas") panel.hidden = true;
}

function chooseIdea(id) {
    const item = state.ideas.results.find(entry => entry.id === id);
    if (!item) return;
    const base = proposalSpec({ channel: state.ideas.channel, ...item, goal: state.ideas.goal || item.goal });
    state.spec = { ...base, idea_id: id };
    if (state.ideas.goal) customGoals.add(state.spec);
    resizeOpeningVolumes(state.spec);

    state.specOpen = false;
    render();
    parts.center.querySelector('.idea-spec')?.scrollIntoView({block:"start"});
}

function absorbBootstrap(data) {
    state.rubrics = data?.rubrics || {};
    state.editorReview = data?.editor_review === true;
    state.books = list(data?.books);
    state.trash = list(data?.trash);

    state.wizardCatalog = data?.wizard_catalog || BASIC_CATALOG;
    state.models = list(data?.models);
    state.mock = Boolean(data?.mock);
    state.configured = Boolean(data?.configured ?? data?.settings?.configured);
    state.resumeToFinish = data?.resume_to_finish === true;
    state.settings = data?.settings || {};
    if (data?.hub) state.hub = data.hub;
    if (!state.spec) state.spec = proposalSpec(null);
    if (!state.wizardSpec) state.wizardSpec = proposalSpec(null);
}

function labelForBook(project) {
    const title=project?.title || "未命名作品";
    const isClone = Boolean(project?.is_revision || (project?.edit_revision?.source_id && project.edit_revision.source_id !== project.id));
    return isClone ? title + "（修订版）" : title;
}

function makeProject(raw, opts = {}) {
    const project = raw?.project || raw;
    if (!project?.id) throw new Error("没有收到有效作品。");
    viewRevision++;
    const sameProject = project.id === state.project?.id;
    const wasPlanReady=sameProject && state.project?.task?.action==="plan_only" && state.project?.task?.state==="done";
    state.project = project;
    if (!sameProject || opts.switchChapter) {
        const content = allChapters(project);
        state.activeChapter = (content.find(written) || content[0])?.uid ?? null;
        state.editor = "monitor";
        state.toolOrigin = null;
        if (state.workspace === "models") state.workspace = "writing";
    } else if (!allChapters(project).some((chapter) => chapter.uid === state.activeChapter)) {
        state.activeChapter = allChapters(project)[0]?.uid ?? null;
    }
    if (!sameProject) {
        errorRequest++;
        errorPage = null;
        state.logsFilter = "key";
        state.shelfType = workType(project);
        state.workspace = "writing";
        state.chapterQuery = "";
        state.reader.focus = false;
        state.bookEdit = state.bookEdits.get(project.id) || newBookEdit();
        state.bookEdits.set(project.id,state.bookEdit);
        state.serialNotes = "";
        state.delivery = project.delivery || project.delivery_status || null;
        state.job = null;
        state.specOpen = false;
        state.publishLockOpen = false;
    }
    if (!wasPlanReady && project.task?.action==="plan_only" && project.task?.state==="done") state.editor="master";
    if (!sameProject || !state.specDirty || opts.replaceDraft) {
        resetProjectSpec(project);
    }
    if (!sameProject || !state.dirty || opts.replaceDraft) {
        setChapterDraft();
    }
    const receipt = raw?.task || project.task || project.task_checkpoint;
    if (receipt && (!sameProject || !state.job)) state.job = raw?.task ? raw : { task: receipt };
    updateBook(project);
}

function updateBook(project) {
    const summary = { id: project.id, title: project.title, genre: project.genre,
        work_type: workType(project), is_revision: Boolean(project.edit_revision) };
    const entry = state.books.findIndex((book) => book.id === summary.id);
    if (entry === -1) state.books = [summary, ...state.books];
    else state.books = state.books.map((book, index) => index === entry ? { ...book, ...summary } : book);
}

function chapterOf() {
    return allChapters(state.project).find((chapter) => chapter.uid === state.activeChapter);
}

function setChapterDraft() {
    const chapter = chapterOf();
    state.text = chapter ? {
        uid: chapter.uid,
        title: chapter.title || "",
        outline: chapter.outline || "",
        body: chapter.body || "",
        revision: state.project.revision,
        base: { title: chapter.title, outline: chapter.outline, body: chapter.body, status: chapter.status },
    } : null;
    state.dirty = false;
}

function confirmNavigation() {
    return !(state.dirty || state.specDirty) || window.confirm("当前输入还未保存。确认离开并丢弃未保存的修改？");
}

function missingRoleConnection(roles = ["plan","write","utility","review"]) {
    if (state.mock || !state.hub?.routes) return null;
    const titles = {plan:"规划", write:"写作", utility:"质检", review:"审读"};
    for (const role of roles) {
        const id = state.hub.routes[role]?.provider;
        if (!id) continue;
        const provider = list(state.hub.providers).find(row => row.id === id);
        if (!provider?.configured) return {id, role:titles[role], label:provider?.name || id};
    }
    return null;
}

function modelSetupNeeded(roles) {
    if (state.mock) return false;
    const gap = missingRoleConnection(roles);
    if (state.configured && !gap) return false;
    if (gap) state.selectedProvider = gap.id;
    openModelCenterForConnection();
    if (gap) showNotice(gap.role + "所选的 " + gap.label + " 未连接，请连接该服务商或更换角色路由。", true);
    return true;
}

function shell() {
    parts.breadcrumb.textContent = inModels()
        ? "工作台 / 模型中心"
        : state.project
            ? labelForBook(state.project) + " / " + PROJECT_WORKSPACES.find(([mode]) => mode === state.workspace)[1]
            : "工作台 / 新建作品";
    const modelsBtn = byId("nav-models-btn");
    if (modelsBtn) modelsBtn.classList.toggle("active-nav", Boolean(inModels()));
    const gap = missingRoleConnection();
    parts.connection.textContent = !state.loaded ? "正在连接" : state.mock ? "模拟模式" : gap ? `${gap.role}未连接` : state.configured ? "模型已配置" : "待配置模型";
    parts.connection.title = gap ? `${gap.role} · ${gap.label} 未连接` : "";
    parts.connection.className = "connection " + (state.mock ? "demo" : state.configured && !gap ? "connected" : "");
    renderBackgroundStatus();
    document.querySelectorAll(".top-actions > button:not(.theme-button)").forEach((item) => {
        item.disabled = !state.loaded;
    });
}

function renderBackgroundStatus() {
    const status = byId("background-status");
    const entries = [...state.background.entries()];
    if (state.busyHint) {
        status.hidden = false;
        status.textContent = state.busyHint;
        status.title = state.busyHint;
        return;
    }
    status.hidden = !entries.length;
    if (!entries.length) {
        status.innerHTML = "";
        status.title = "";
        return;
    }
    const [activeKey, activeTask] = entries.find(([, t]) => t.running) || entries[0];
    status.innerHTML = `<span>${escape(activeTask.label)}中${entries.length > 1 ? `（共 ${entries.length} 项）` : ""}</span>`
        + ` <button type="button" class="bg-cancel-btn" data-action="cancel-ai" data-key="${escape(activeKey)}" title="立即停止当前 AI 请求">停止生成</button>`;
    status.title = entries.map(([, task]) => task.label + (task.running ? "（处理中）" : "（排队中）")).join("\n");
}

function chapterLink(chapter) {
    const selected = chapter.uid === state.activeChapter;
    const title = chapter.title || ("第 " + chapter.number + " 章");
    return `<li><button type="button" class="nav-button chapter-button" data-action="chapter" data-uid="${escape(chapter.uid)}"
        ${selected ? 'aria-current="true"' : ""} title="${escape(title + " · " + statusOf(chapter))}">
        <span class="chapter-number">${escape(chapter.number)}</span>
        <span class="chapter-name">${escape(title)}</span>
        <span class="chapter-mark" aria-hidden="true">${chapter?.plot_audit?.passed === true ? "✓" : written(chapter) ? "•" : ""}</span>
    </button></li>`;
}

function catalog(project) {
    if (!project) return "";
    const catalogTitle=isStory(project) ? "正文目录" : "卷章目录";
    const chapters = allChapters(project);
    const volumes = volumeOf(project);
    const assigned = new Set();
    const groups = volumes.map((volume, index) => {
        const selected = chapters.filter((chapter) => chapter.number >= volume.start && chapter.number <= volume.end);
        selected.forEach((chapter) => assigned.add(chapter.uid));
        const current = selected.some((chapter) => chapter.uid === state.activeChapter);
        return `<details class="chapter-group" data-volume="${index}" ${current || (!state.activeChapter && index === 0) ? "open" : ""}>
            <summary>${escape(isStory(project) ? "正文分段" : volume.title || "分卷")} · ${escape(volume.start)}–${escape(volume.end)}</summary>
            ${selected.length ? `<ul class="chapter-list">${selected.map(chapterLink).join("")}</ul>` : '<p class="small-empty">待生成章纲</p>'}
        </details>`;
    }).join("");
    const loose = chapters.filter((chapter) => !assigned.has(chapter.uid));
    return `<section class="chapter-nav" aria-label="${catalogTitle}" data-catalog="${escape(project.id)}">
        <div class="catalog-heading"><h2 class="section-label">${catalogTitle}</h2>
            ${chapters.length >= 8 ? `<input class="chapter-search" aria-label="搜索章号或章名" type="search" placeholder="搜索章号或章名" value="${escape(state.chapterQuery)}">` : ""}</div>${groups}
        ${loose.length ? `<ul class="chapter-list">${loose.map(chapterLink).join("")}</ul>`
        : !volumes.length ? '<p class="small-empty">待生成总纲与目录</p>' : ""}
        <p class="small-empty" data-no-chapters hidden>没有匹配的章节</p>
    </section>`;
}

function fitCatalogHeading(heading) {
    heading.parentElement?.style.setProperty("--catalog-sticky-top", `${heading.offsetHeight + 4}px`);
}

const catalogObserver = new ResizeObserver(entries => {
    for (const { target } of entries) fitCatalogHeading(target);
});

function bookshelf() {
    const books=state.books.filter(book=>workType(book)===state.shelfType);
    const rows = books.map((book) => `<li class="book-row" data-book-title="${escape(book.title || "")}"><button type="button" class="nav-button book-button" data-action="book" data-pid="${escape(book.id)}"
            ${book.id === state.project?.id ? 'aria-current="true"' : ""}>
            <span class="book-title" title="${escape(labelForBook(book))}">${escape(labelForBook(book))}</span>
            <span class="book-subtitle"><span class="book-genre">${escape(book.genre || "未定题材")}</span>
                <span class="book-task" data-book-task="${escape(book.id)}" hidden></span></span>
        </button><button type="button" class="button quiet shelf-delete" data-action="delete-book"
            data-pid="${escape(book.id)}" title="移到最近删除" aria-label="将${escape(labelForBook(book))}移到最近删除">${icon("trash")}</button></li>`).join("");
    const deleted = state.trash.map((book) => `<li class="book-row trash-row">
        <span class="book-title" title="${escape(labelForBook(book))}">${escape(labelForBook(book))}</span>
        <div class="trash-actions">
            ${button("恢复", "restore-book", { tone: "link shelf-action", attrs: `data-pid="${escape(book.id)}" aria-label="恢复${escape(labelForBook(book))}"` })}
            ${button("彻底删除", "purge-book", { tone: "link shelf-action danger", attrs: `data-pid="${escape(book.id)}" aria-label="彻底删除${escape(labelForBook(book))}"` })}
        </div>
    </li>`).join("");
    return `<div class="shelves">
        <div class="row" role="group" aria-label="作品类型">
            ${[["novel","小说"],["short_story","短故事"]].map(([type,label]) =>
                `<button type="button" class="button compact${state.shelfType===type ? "" : " quiet"}" data-action="shelf-type"
                    data-val="${type}" aria-pressed="${state.shelfType===type}">${label} <span class="book-task" data-shelf-count="${type}" hidden></span></button>`).join("")}
        </div>
        <details class="shelf" data-shelf="books" open>
            <summary><span class="shelf-total">本地作品 <span>${format(books.length)}</span></span><span data-job-count hidden></span></summary>
            ${books.length ? `<input type="search" name="book-query" value="${escape(state.bookQuery)}" placeholder="搜索作品名" aria-label="搜索作品名">` : ""}
            ${rows ? `<ul class="book-list">${rows}</ul>` : '<p class="small-empty">还没有作品</p>'}
        </details>
        ${deleted ? `<details class="shelf" data-shelf="trash">
            <summary>最近删除 <span>${format(state.trash.length)}</span></summary>
            <ul class="book-list">${deleted}</ul>
        </details>` : ""}
    </div>`;
}

function renderLeft() {
    const oldCatalog = parts.left.querySelector("[data-catalog]");
    const oldShelves = parts.left.querySelector(".shelves");
    const catalogScroll = oldCatalog?.scrollTop ?? 0;
    const shelfScroll = oldShelves?.scrollTop ?? 0;
    const sameCatalog = oldCatalog?.dataset.catalog === state.project?.id;
    const openVolumes = new Map(Array.from(oldCatalog?.querySelectorAll("[data-volume]") || [], (row) => [row.dataset.volume, row.open]));
    const openShelves = new Map(Array.from(oldShelves?.querySelectorAll("[data-shelf]") || [], (row) => [row.dataset.shelf, row.open]));
    const oldChapter = oldCatalog?.querySelector('[aria-current="true"]')?.dataset.uid;
    parts.left.classList.toggle("reading", Boolean(state.project));
    const switcher = state.project && state.books.length > 1
        ? `<label class="book-switch"><span>切换作品</span><select id="book-switch">
            ${state.books.map((book) => `<option value="${escape(book.id)}" ${state.project.id === book.id ? "selected" : ""}>
            ${escape(labelForBook(book))}</option>`).join("")}</select></label>` : "";
    const hasLogAlert = list(state.project?.recent_events).some((row) =>
        /task_failed|task_interrupted|delivery_failed/.test(row.event || ""));
    const workspaces = state.project ? `<nav class="workspace-navigation" aria-label="作品工作区">
        ${PROJECT_WORKSPACES.map(([mode,label]) => `
            <button type="button" class="workspace-link" data-action="workspace" data-val="${mode}"
                ${state.workspace === mode ? 'aria-current="page"' : ""}>${icon(mode)}<span>${label}</span>
                ${mode === "logs" && hasLogAlert ? '<span class="workspace-alert" title="有异常日志" aria-label="有异常日志">•</span>' : ""}</button>
        `).join("")}
    </nav>` : "";
    parts.left.innerHTML = `<div class="library-toolbar">
        <h2 class="section-label">作品库</h2>
        <button type="button" class="button compact quiet" data-action="new" aria-label="新建作品" ${!state.project && !inModels() ? 'aria-current="page"' : ""}>${icon("plus")}新建</button>
        </div>
        ${switcher}
        ${workspaces}
        ${catalog(state.project)}
        ${bookshelf()}`;
    renderShelfJobs();
    const newCatalog = parts.left.querySelector("[data-catalog]");
    catalogObserver.disconnect();
    const heading = newCatalog?.querySelector(".catalog-heading");
    if (heading) {
        fitCatalogHeading(heading);
        catalogObserver.observe(heading);
    }
    const newShelves = parts.left.querySelector(".shelves");
    if (oldShelves && sameCatalog) {
        for (const shelf of newShelves.querySelectorAll("[data-shelf]")) {
            if (openShelves.has(shelf.dataset.shelf)) shelf.open = openShelves.get(shelf.dataset.shelf);
        }
        newShelves.scrollTop = shelfScroll;
    }
    if (newCatalog && sameCatalog) {
        for (const group of newCatalog.querySelectorAll("[data-volume]")) {
            if (oldChapter !== state.activeChapter && group.querySelector('[aria-current="true"]')) continue;
            if (openVolumes.has(group.dataset.volume)) group.open = openVolumes.get(group.dataset.volume);
        }
        newCatalog.scrollTop = catalogScroll;
    }
    if (newCatalog && (!sameCatalog || oldChapter !== state.activeChapter)) {
        const active = newCatalog.querySelector('[aria-current="true"]');
        const view = newCatalog.getBoundingClientRect();
        const chapterBounds = active?.getBoundingClientRect();
        if (chapterBounds && chapterBounds.bottom > view.bottom) newCatalog.scrollTop += chapterBounds.bottom - view.bottom + 5;
        else if (chapterBounds) {
            const pinnedHeight = heading.offsetHeight + (active.closest(".chapter-group")?.querySelector("summary").offsetHeight || 0);
            if (chapterBounds.top < view.top + pinnedHeight) {
                newCatalog.scrollTop += chapterBounds.top - view.top - pinnedHeight - 4;
            }
        }
    }
    filterChapters();
    filterBooks();
}

function filterBooks() {
    const query=state.bookQuery.trim().toLocaleLowerCase();
    for (const row of parts.left.querySelectorAll("[data-book-title]")) {
        row.hidden=!row.dataset.bookTitle.toLocaleLowerCase().includes(query);
    }
}

function filterChapters() {
    const catalog = parts.left.querySelector("[data-catalog]");
    if (!catalog) return;
    const query = state.chapterQuery.trim().toLocaleLowerCase();
    const chapterNo = query.match(/^(?:第\s*)?(\d+)\s*章?$/u)?.[1];
    for (const row of catalog.querySelectorAll(".chapter-button")) {
        const title = row.querySelector(".chapter-name").textContent.toLocaleLowerCase();
        const number = row.querySelector(".chapter-number").textContent;
        const match = chapterNo ? Number(number) === Number(chapterNo) : title.includes(query);
        row.parentElement.hidden = !match;
    }
    for (const group of catalog.querySelectorAll(".chapter-group")) {
        group.hidden = Boolean(query && !group.querySelector(".chapter-list li:not([hidden])"));
        if (query && !group.hidden) group.open = true;
    }
    const empty = catalog.querySelector("[data-no-chapters]");
    if (empty) empty.hidden = !query || Boolean(catalog.querySelector(".chapter-list li:not([hidden])"));
}

function renderShelfJobs() {
    const counts = { novel: 0, short_story: 0 };
    for (const job of state.shelfJobs.values()) counts[workType(job)] += 1;
    for (const badge of parts.left.querySelectorAll("[data-shelf-count]")) {
        const n = counts[badge.dataset.shelfCount];
        badge.hidden = !n;
        badge.textContent = n ? format(n) : "";
    }
    const count = parts.left.querySelector("[data-job-count]");
    if (count) {
        count.hidden = !counts[state.shelfType];
        count.textContent = `${format(counts[state.shelfType])} 本进行中`;
        count.title = count.textContent;
    }
    for (const label of parts.left.querySelectorAll("[data-book-task]")) {
        const job = state.shelfJobs.get(label.dataset.bookTask);
        label.hidden = !job;
        if (job) {
            const progress = job.chapter_number ? ` · 第 ${format(job.chapter_number)} ${isStory(job) ? "段" : "章"}` : "";
            const step = job.message || job.step_kind || "";
            label.textContent = (job.state === "stopping" ? "暂停中" : job.state === "finalizing" ? "结算中" : "进行中")
                + progress + (step ? ` · ${step}` : "");
        }
    }
}

async function readStatus(method, args = {}, timeout = 15000) {
    const controller = new AbortController();
    let timer;
    try {
        return await Promise.race([
            call(method, args, { signal: controller.signal }),
            new Promise((_, reject) => {
                timer = setTimeout(() => {
                    controller.abort();
                    reject(new Error("读取工作台状态超时"));
                }, timeout);
            }),
        ]);
    } finally {
        clearTimeout(timer);
    }
}

async function refreshShelfJobs() {
    if (!state.loaded || state.pollingJobs || state.pending) return;
    const observed = viewRevision;
    state.pollingJobs = true;
    try {
        const data = await readStatus("jobs", {}, 5000);
        if (observed !== viewRevision || state.pending) return;
        const hadJobs = state.shelfJobs.size > 0;
        state.shelfJobs = new Map(list(data?.jobs).map((job) => [job.pid, job]));
        renderShelfJobs();
        if (!hadJobs && state.shelfJobs.size) refreshStatusNow();
    } catch {
        // Keep the last visible job indicators if the bridge is momentarily busy.
    } finally {
        state.pollingJobs = false;
    }
}

const volumeDetailFields = [
    ["preconditions", "入卷前置状态"],
    ["antagonists", "核心反派 / 阻力与退场"],
    ["beats", "四幕推进与爽点 / 代价节点"],
    ["trump_card_uses", "底牌 / 金手指兑现点"],
    ["thread_ops", "伏笔埋收清单"],
];
const hasVolumeDetails = volume => volumeDetailFields.some(([key]) => volume[key]?.trim());

const openingVolumeBounds = new WeakMap();

function openingChapterCount(spec) {
    const goal = Number(spec.goal);
    const size = Number(spec.chapter_size);
    if (!Number.isInteger(goal) || !Number.isInteger(size) || goal < 1000 || goal > 2000000 || size < 500 || size > 6000) return 0;
    const total = Math.ceil(goal / size);
    return total <= 1000 ? total : 0;
}

function resizeOpeningVolumes(spec, total = openingChapterCount(spec), form) {
    const rows = spec.volumes;
    if (!rows.length || total < rows.length) return;
    const basis = openingVolumeBounds.get(spec) || rows.map(row => Number(row.end));
    const originalTotal = basis.at(-1);
    if (basis.some(end => !Number.isInteger(end) || end < 1)) return;
    openingVolumeBounds.set(spec, basis);
    let start = 1;
    rows.forEach((row, index) => {
        const maxEnd = total - (rows.length - 1 - index);
        const end = index === rows.length - 1 ? total
            : Math.max(start, Math.min(maxEnd, Math.round(basis[index] * total / originalTotal)));
        Object.assign(row, { start, end });
        const fields = form?.querySelector(`[data-volume-row="${index}"]`);
        if (fields) {
            fields.querySelector('[name="start"]').value = start;
            fields.querySelector('[name="end"]').value = end;
        }
        start = end + 1;
    });
}

function volumesMarkup(spec) {
    return spec.volumes.map((volume, index) => `<div class="volume-row" data-volume-row="${index}">
        ${input("卷名", "title", volume.title, { attrs: "data-volume required maxlength=80" })}
        ${input("起始章", "start", volume.start, { type: "number", attrs: "data-volume min=1 max=1000 required" })}
        ${input("结束章", "end", volume.end, { type: "number", attrs: "data-volume min=1 max=1000 required" })}
        ${button("移除", "remove-volume", { tone: "quiet compact", attrs: `data-index="${index}"` })}
        ${area("卷内目标", "arc", volume.arc, "本卷主角要做到什么？", "data-volume")}
        ${area("卷末兑现", "outcome", volume.outcome, "本卷结尾会发生什么变化？", "data-volume")}
        <details class="volume-details" ${hasVolumeDetails(volume) ? "open" : ""}>
            <summary>本卷结构细节</summary>
            <div class="volume-detail-fields">${volumeDetailFields.map(([key, label]) =>
                area(label, key, volume[key], "", "data-volume maxlength=2400")).join("")}</div>
        </details>
    </div>`).join("");
}

function duplicateBookTitle(title, excludePid = "") {
    const clean = String(title || "").trim();
    if (!clean) return null;
    return list(state.books).find((b) => b && b.id !== excludePid && String(b.title || "").trim() === clean) || null;
}

function profilesTitleHasError(title) {
    const fb = specTitleFeedback(String(title || ""), state.project?.id || "");
    return Boolean(fb.message && !fb.duplicate);
}

function specTitleFeedback(value, excludePid = "") {
    const title = value.trim();
    const length = Array.from(title).length;
    const warnings = [];
    if (length > 15) warnings.push("书名含标点最多 15 字");
    if (/[《》<>:：()（）\[\]【】·—\-。．；;、]|[!！?？]{2,}/u.test(title)) {
        warnings.push("请移除禁用符号，例如冒号、书名号、括号或连续感叹号");
    }
    if ((title.match(/[，,？?！!]/gu) || []).length > 1) warnings.push("最多保留 1 个逗号、问号或感叹号");
    const dup = duplicateBookTitle(title, excludePid);
    if (dup) warnings.push(`书库中已有同名作品《${title}》（保存前将提示确认）`);
    return { length, message: warnings.join("。"), duplicate: Boolean(dup) };
}

function updateTitleFeedback(form, title, fallback = "") {
    const excludePid = form.dataset.form === "save-spec" ? (state.project?.id || "") : "";
    const feedback = specTitleFeedback(title, excludePid);
    const counter = form.querySelector("[data-title-count]");
    const message = form.querySelector("[data-title-feedback]");
    if (counter) {
        counter.textContent = `${feedback.length}/15 字`;
        counter.classList.toggle("issue", Boolean(feedback.message));
    }
    if (message) message.textContent = feedback.message || fallback;
}

function specForForm(form) {
    if (form.dataset.form === "save-spec") return state.projectSpec;
    if (form.dataset.form === "wizard") return state.wizardSpec;
    return state.page === "short_story" ? state.storyDraft : state.spec;
}

function minimumGoal(channel) {
    const configured = Number(state.wizardCatalog?.channel_min_goals?.[channel]);
    return configured > 0 ? configured : channel === "男频" ? 300000 : channel === "女频" ? 150000 : 1000;
}

const customGoals = new WeakSet();

function applyChannelDefaults(spec) {
    if (!customGoals.has(spec)) spec.goal = platformDefaults(spec.channel).goal;
    resizeOpeningVolumes(spec);
}

function goalField(spec, scope, disabled = false) {
    const story = isStory(spec);
    const optional = scope === "ideas" || scope === "chat";
    const min = story ? 6000 : scope === "project" ? 1000 : minimumGoal(spec.channel);
    const options = story ? [6000, 12000, 20000, 30000, 45000] : [300000, 500000, 800000, 1000000];
    const id = `goal-${scope}`;
    return input("目标字数", "goal", spec.goal ?? "", {
        type: "number", placeholder: optional ? String(platformDefaults(spec.channel).goal) : "",
        attrs: `list="${id}" min="${min}" max="${story ? 45000 : 2000000}" step="1" ${optional ? "" : "required"} ${disabled ? "disabled" : ""}`,
    }) + `<datalist id="${id}">${options.map(n => `<option value="${n}">${n / 10000} 万</option>`).join("")}</datalist>`;
}

function specForm(spec, project = false) {
    const story=isStory(spec);
    const titleFeedback = specTitleFeedback(String(spec.title || ""), project ? (state.project?.id || "") : "");
    const card = !project && spec.idea_id && state.ideas.results.find(item => item.id === spec.idea_id);
    return `<form class="spec-form ${project ? "project-spec" : "idea-spec"}" data-form="${project ? "save-spec" : "create"}">
        ${card?.protagonist || card?.description ? `<div class="hint">
            ${card.protagonist ? `<strong>主角</strong> ${escape(card.protagonist)}<br>` : ""}
            ${card.description ? `<strong>开篇钩子</strong> ${escape(card.description)}<br>` : ""}
        </div>` : ""}
        <div class="spec-toolbar">
        ${project ? `<span class="hint" data-spec-status></span>
            <button id="save-spec" type="submit" class="button primary" ${state.pending || inFlight() ? "disabled" : ""}>保存作品规格</button>
        ` : story ? `
            <button type="submit" class="button quiet" name="action" value="create" ${state.pending ? "disabled" : ""}>仅保存草稿</button>
            <button type="submit" class="button primary" name="action" value="finish_work" ${state.pending ? "disabled" : ""}>开始写完整故事</button>
        ` : `
            <button type="submit" class="button quiet" name="action" value="create" ${state.pending ? "disabled" : ""}>仅保存草稿</button>
            <button type="submit" class="button" name="action" value="plan" ${state.pending ? "disabled" : ""}>先看总纲再写</button>
            <button type="submit" class="button primary" name="action" value="daily_serial" ${state.pending ? "disabled" : ""}>开始写前 2 章</button>
        `}
        </div>
        <div class="form-grid">
            <label class="field"><span>作品名${story && !project ? "（选填）" : ""} <strong data-title-count class="${titleFeedback.message ? "issue" : ""}">${titleFeedback.length}/15 字</strong><small class="hint" data-title-feedback aria-live="polite">${escape(titleFeedback.message)}</small></span>
                <input type="text" name="title" value="${escape(spec.title || "")}" ${story && !project ? "" : "required"} maxlength="80" placeholder="${story && !project ? "留空由 AI 起名" : "请输入作品名"}">
            </label>
            ${input(story && !project ? "题材类型（选填）" : "题材", "genre", spec.genre, { attrs: `${story && !project ? "" : "required "}maxlength=80`, placeholder: "输入题材" })}
            ${story ? `<label class="field"><span>叙事视角</span><select name="viewpoint">
                ${[["auto","按构思自动选择"],["first","第一人称"],["third","第三人称"]].map(([id,label])=>
                    `<option value="${id}" ${spec.viewpoint===id ? "selected" : ""}>${label}</option>`).join("")}</select></label>` :
                !project ? wizardSelect("频道", "channel", spec.channel, (state.wizardCatalog?.book_channels || BASIC_CATALOG.book_channels)) : ""}
            ${goalField(spec, project ? "project" : "create")}
            ${area(story && !project ? "故事梗概（选填）" : "故事梗概", "seed", spec.seed, "输入故事方向或粘贴大纲", `${story && !project ? "" : "required "}maxlength=40000`)}
            ${project || story ? "" : input("作品标签（选填）", "tags", spec.tags, { wide: true, placeholder: "用顿号或逗号分隔" })}
        </div>
        <details class="spec-section" data-details="spec" ${state.specOpen || (project && !story && spec.volumes.some(hasVolumeDetails)) ? "open" : ""}>
            <summary>${story ? "故事设定（选填）" : "高级设定与分卷规划"}</summary>
            ${area("核心口径锁（选填）", "canon_locks", spec.canon_locks || "", "不可更改的世界规则", "maxlength=420")}
            ${area("写作特别要求（选填）", "rules", spec.rules, "文风或情节要求", "maxlength=6000")}
            ${project ? area("正文禁用词（选填）", "blocked_words", spec.blocked_words || "", "每行一个词", "maxlength=8100") : ""}
            ${area("主线与关键转折", "throughline", spec.throughline, "", "maxlength=16000")}
            ${area("支线与伏笔", "threads", spec.threads, "", "maxlength=16000")}
            ${area("大结局走向", "ending", spec.ending, "", "maxlength=16000")}
            ${story ? "" : `<div class="volume-list">${volumesMarkup(spec)}</div>${button("添加分卷", "add-volume", { tone: "compact" })}`}
        </details>
    </form>`;
}

const autoAreaSelector = "[data-form] textarea:not([hidden], .manuscript textarea)";
const nativeAutoArea = CSS.supports("field-sizing", "content");

function fitArea(field) {
    if (nativeAutoArea || !field.clientWidth) return;
    field.style.height = "auto";
    field.style.height = `${field.scrollHeight + field.offsetHeight - field.clientHeight}px`;
}

function fitAreas(root) {
    if (nativeAutoArea || !root) return;
    // 读写分离：先统一写 auto，再统一读 scrollHeight，最后统一写回高度。
    // N 个文本框只触发 1 次同步布局，而不是 N 次交错回流（layout thrashing）。
    const fields = [...root.querySelectorAll(autoAreaSelector)];
    if (!fields.length) return;
    const visible = fields.filter(field => field.clientWidth);
    for (const field of visible) field.style.height = "auto";
    const heights = visible.map(field => field.scrollHeight + field.offsetHeight - field.clientHeight);
    visible.forEach((field, index) => { field.style.height = `${heights[index]}px`; });
}

function updateSpecControls() {
    const save = byId("save-spec");
    if (!save) return;
    save.disabled = state.pending || inFlight();
    const status = parts.center.querySelector("[data-spec-status]");
    if (status) status.textContent = inFlight() ? "暂停本书任务后可保存规格。" : state.specDirty ? "有未保存的修改" : "";
}

function intro() {
    if (state.page === "short_story") return `<div class="landing">
        <header class="landing-header">
            <div class="landing-copy">
                <h1>新建<span>短故事</span></h1>
            </div>
        </header>
        <div class="opening-content stack">
            ${specForm(state.storyDraft ??= proposalSpec({work_type:"short_story"}))}
        </div>
    </div>`;
    const quick = state.page === "quick";
    const title = quick ? "AI 灵感直开" : state.page === "chat" ? "AI 对话构思" : "高级定制";
    const content = { wizard: wizardForm, chat: conversationMarkup, quick: ideaPreview }[state.page]();
    return `<div class="landing">
        <header class="landing-header">
            <div class="landing-copy">
                ${quick ? "" : button("← 返回 AI 灵感直开", "mode", {tone:"back-to-ideas", attrs:'data-val="quick"'})}
                <h1>${title}</h1>
            </div>
        </header>
        ${quick ? `<div class="row justify">
            ${button("AI 对话构思", "mode", {tone:"link", attrs:'data-val="chat"'})}
            <details class="task-detail" data-details="opening-custom">
                <summary>高级定制</summary>
                ${button("标签与三步向导", "mode", {tone:"quiet compact", attrs:'data-val="wizard"'})}
            </details>
        </div>` : ""}
        <div class="opening-content stack">
            ${content}
            <div class="opening-panel stack${state.page === "wizard" ? " proposal-card" : ""}" data-opening-panel="${state.page}">${openingPanelMarkup()}</div>
        </div>
    </div>`;
}

function wizardForm() {
    const spec = state.wizardSpec;
    const wizard = state.wizard;
    const catalog = state.wizardCatalog || BASIC_CATALOG;
    const channels = catalog.book_channels || BASIC_CATALOG.book_channels;
    const tracks = catalog.tracks || {};
    const genres = list(catalog.by_channel?.[spec.channel]);
    const subgenres = list(tracks[spec.genre]);
    return `<form class="spec-form wizard-form" data-form="wizard" data-spec>
        <h2 class="form-heading">作品定位</h2>
        <div class="form-grid">
            ${wizardSelect("频道", "channel", spec.channel, channels)}
            ${wizardChoiceField("题材", "genre", spec.genre, genres.length ? genres : Object.keys(tracks), 80)}
            ${wizardChoiceField("细分题材", "subgenre", spec.subgenre, subgenres, 45)}
            ${goalField(spec, "wizard")}
            ${area("一句话灵感（选填）", "seed", spec.seed, "输入故事方向", "maxlength=40000")}
            ${area("全书正文限制（选填）", "rules", spec.rules || "", "例如全书无感情线", "maxlength=6000")}
        </div>
        ${wizardTags(spec.tags,catalog.tags || BASIC_CATALOG.tags)}
        <div class="spec-section wizard-steps" data-wizard-steps>${wizardStepsMarkup(wizard)}</div>
        <div class="form-actions" data-wizard-actions>${wizardActionsMarkup()}</div>
    </form>`;
}

function wizardStepsMarkup(wizard) {
    return WIZARD.map(([key, label], index) => {
        const answer = wizard.answers[key];
        return `<div class="wizard-step ${answer ? "done" : ""}" ${index === wizard.index ? 'aria-current="step"' : ""}>
            <span class="wizard-step-number" aria-hidden="true">${answer ? "✓" : index + 1}</span>
            <div><strong>${escape(label)}</strong>${answer ? `<p class="hint">${escape(short(answer, 60))}</p>` : ""}</div>
        </div>`;
    }).join("");
}

function wizardActionsMarkup() {
    const wizard = state.wizard;
    return wizard.index ? button("重做上一步", "wizard-back", { tone: "quiet", disabled: state.pending }) : "";
}

function wizardSelect(label, name, value, values, allowCustom = false) {
    const clean = entry => typeof entry === "string" ? entry.trim() : "";
    const selected = clean(value);
    const options = [...new Set([selected, ...list(values).map(clean)].filter(entry => entry && entry !== "__custom__"))];
    return `<label class="field"><span>${label}</span><select name="${name}">
        ${name !== "channel" ? '<option value="">请选择</option>' : ""}
        ${options.map((option) => `<option value="${escape(option)}" ${option === selected ? "selected" : ""}>${escape(option)}</option>`).join("")}
        ${allowCustom ? `<option value="__custom__" ${selected === "__custom__" ? "selected" : ""}>自定义…</option>` : ""}
    </select></label>`;
}

function wizardChoiceField(label, name, value, options, maximum) {
    const custom = state.wizard.customFields?.[name];
    return wizardSelect(label, name + "-choice", custom ? "__custom__" : value, options, true)
        + (custom ? input("自定义" + label, name, value, { attrs: "maxlength=" + maximum, placeholder: "输入" + label }) : "");
}

function tagValues(value) {
    return asText(value).split(/[、,，\s]+/u).map((entry) => entry.trim()).filter(Boolean);
}

function mainEraTags() {
    return list((state.wizardCatalog?.tags || BASIC_CATALOG.tags)["主时空"]);
}

function wizardTags(tags, groups) {
    const selected = new Set(tagValues(tags));
    const openGroups = state.wizard.tagGroups || new Set();
    const eras = mainEraTags();
    const currentEra = eras.find((name) => selected.has(name)) || "";
    const ordered = ["主时空", "地点与场景", ...Object.keys(groups).filter((group) => !["主时空", "地点与场景"].includes(group))];
    return `<section class="wizard-tags spec-section" aria-label="作品标签">
        <p class="row justify"><strong>创作标签（选填）</strong><span class="hint" data-tag-count>${selected.size ? `已选 ${selected.size} 个` : "自动匹配"}</span></p>
        ${ordered.filter((group) => list(groups[group]).length).map((group) => {
            const era = group === "主时空";
            const names = list(groups[group]);
            const choices = era ? ["", ...names] : names;
            const groupHits = names.filter((n) => selected.has(n));
            const summaryNote = era
                ? ` · 当前：${currentEra || "随题材自动匹配"}`
                : groupHits.length ? ` · 已选 ${groupHits.length} 项` : "";
            return `<details data-tag-group="${escape(group)}" ${openGroups.has(group) ? "open" : ""}>
                <summary>${escape(group)}${escape(summaryNote)}</summary>
                <div class="tag-choices">${choices.map((name) => {
                    const checked = name ? selected.has(name) : !names.some((choice) => selected.has(choice));
                    return `<label class="tag-choice"><input type="${era ? "radio" : "checkbox"}"
                        name="${era ? "wizard-era" : "wizard-tag"}" value="${escape(name)}" ${checked ? "checked" : ""}>
                        <span>${escape(name || "随题材自动匹配")}</span></label>`;
                }).join("")}</div>
            </details>`;
        }).join("")}
        ${input("补充标签（可选）", "tags", tags, { attrs: "maxlength=120", placeholder: "用顿号或逗号隔开" })}
    </section>`;
}

function syncWizardTags(form, tags) {
    const selected = new Set(tagValues(tags));
    const era = mainEraTags().find((name) => selected.has(name)) || "";
    for (const choice of form.querySelectorAll('input[name="wizard-tag"]')) choice.checked = selected.has(choice.value);
    for (const choice of form.querySelectorAll('input[name="wizard-era"]')) choice.checked = choice.value === era;
    form.querySelector("[data-tag-count]").textContent = `已选 ${selected.size} 个`;
}

function invalidateWizardOptions({ clearAnswers = false } = {}) {
    if (clearAnswers && state.wizard.index > 0) {
        state.wizard.index = 0;
        state.wizard.answers = {};
        state.wizard.custom = "";
        const steps = parts.center.querySelector("[data-wizard-steps]");
        if (steps) steps.innerHTML = wizardStepsMarkup(state.wizard);
    }
    state.wizard.options=[];
    state.wizard.plan=null;
    state.wizard.token=null;
    const actions = parts.center.querySelector("[data-wizard-actions]");
    if (actions) actions.innerHTML = wizardActionsMarkup();
}

function projectInfo(project) {
    const details = { ...project.completion, ...state.job?.summary, ...state.job?.completion };
    const current = state.job?.task?.progress || {};
    const goal = Number(project.goal) || 0;
    const size = Number(project.chapter_size) || 1;
    const planned = Number(details.planned || current.planned || project.planned || project.chapter_count_override || 0)
        || Math.ceil(goal / size);
    const stored = allChapters(project).filter(written).length;
    return {
        planned,
        written: Number(details.written ?? current.written ?? stored),
        words: Number(details.words ?? current.words ?? details.word_count ?? allChapters(project).reduce((n, c) => n + asText(c.body).length, 0)),
        bodyComplete: details.body_complete === true,
        duplicateTitles: Number(details.duplicate_titles) || 0,
        ending: Boolean(details.ending_passed ?? details.ending_accepted ?? details.accepted ?? details.ready),
        delivery: details.delivery || state.job?.delivery || project.delivery || state.delivery || null,
        message: typeof state.job?.completion === "string" ? state.job.completion : asText(details.status || details.message),
    };
}

function outlineOverview(project) {
    const outline = project.master_outline || {};
    const volumes = volumeOf(project);
    const fields = [
        ["全书主线与关键转折", outline.throughline],
        ["支线与伏笔", outline.threads],
        ["最终结局", outline.ending],
    ];
    const paragraph = (value) => `<p class="outline-text">${escape(value || "暂无。")}</p>`;
    const hasOutline = fields.some(([, value]) => value) || volumes.length;
    if (!hasOutline) return `<section class="proposal-card outline-overview"><h2>还没有总纲</h2>
        ${button("填写作品规格", "editor", { attrs: 'data-val="spec"' })}</section>`;
    return `<section class="proposal-card outline-overview">
        <div class="row justify"><h2>全书总纲</h2><div class="row">
            ${button("AI 改稿 · 改总纲", "open-book-editor", { tone:"compact", attrs:'data-edit-target="master"' })}
            ${button("编辑作品规格", "editor", { tone:"compact", attrs: 'data-val="spec"' })}
        </div></div>
        ${fields.map(([label, value])=>`<section class="outline-part"><h3>${label}</h3>${paragraph(value)}</section>`).join("")}
        ${volumes.length ? `<section class="outline-part"><h3>分卷安排 · ${format(volumes.length)} 卷</h3>
            ${volumes.map((volume) => `<section class="outline-volume">
                <h4>${escape(volume.title || "分卷")} <span>第 ${format(volume.start)}–${format(volume.end)} 章</span></h4>
                <p class="outline-label">卷内目标</p>${paragraph(volume.arc)}
                <p class="outline-label">卷末结果</p>${paragraph(volume.outcome)}
                ${volumeDetailFields
                    .filter(([key]) => volume[key]).map(([key, label]) =>
                        `<p class="outline-label">${label}</p>${paragraph(volume[key])}`).join("")}
                ${volume.budget ? `<p class="hint">主线进度 ${escape(volume.budget)}</p>` : ""}
            </section>`).join("")}
        </section>` : ""}
    </section>`;
}

const revisionChips = ["放大打脸爽感与围观反应", "强化章尾追读钩子", "增强对话火药味", "压缩铺垫提快节奏"];

function bookEditMarkup() {
    if (!state.editorReview) return '<section class="proposal-card stack"><h2>AI 改稿</h2><p class="hint">请重启工作台以启用改稿。</p></section>';
    const edit=state.bookEdit;
    const turns=list(edit.draft?.turns);
    const busy=inFlight();
    const replying=inBackground(editorKey());
    return `${bookEditReviewMarkup()}<section class="proposal-card book-edit">
        <div class="row justify"><h2>AI 改稿</h2>
        ${edit.draft ? button("重新拟稿", "reset-book-editor", { tone:"quiet", disabled:state.pending || replying }) : ""}</div>
        ${state.project?.revision_direction ? `<details class="task-detail">
            <summary>已保存的后续设定</summary><p>${escape(state.project.revision_direction)}</p></details>` : ""}
        ${replying ? `<div class="edit-turn author"><strong>我</strong><p>${escape(edit.sending || "使用选中的审核意见")}</p></div>
            <p class="hint" role="status">正在处理…</p>` : ""}
        ${busy ? `<div class="row"><p class="hint">请先暂停写作。</p>
            ${button("暂停后续步骤","pause",{disabled:state.pending || taskOf()?.state==="stopping"})}</div>` : ""}
        <form class="stack" data-form="book-editor">
                ${edit.auditScope || edit.draft?.plan?.audit_source && !edit.clearAudit ? `<div class="row"><span class="hint">${edit.auditScope==="book" ? "已选全书审核证据" : edit.auditScope==="ending" ? "已选完本核对报告" :
                    edit.auditScope==="chapter" ? "已选第 "+format(edit.auditChapter)+"章审核意见" :
                    edit.auditScope==="submission" ? "已选签约预审" :
                    edit.auditScope==="health" ? "已选本地体检" :
                    edit.auditScope ? "已选当前评估报告" :
                    "沿用"+escape(edit.draft.plan.audit_source)+"的审核意见"}</span>
                    ${button("移除","clear-edit-audit",{tone:"quiet",disabled:state.pending || replying})}</div>` : ""}
                ${area(edit.target || "改稿要求","edit-message",edit.composer,
                "输入改稿要求",
                    edit.auditScope ? "maxlength=6000" : `required maxlength=${6000 - (edit.target ? edit.target.length + 1 : 0)}`)}
                <div class="row revision-chips" role="group" aria-label="段落精修指令">
                    ${revisionChips.map(label => button(label, "append-revision-chip", {
                        tone: "quiet compact revision-chip", disabled: state.pending || replying,
                        attrs: `data-instruction="${label}" aria-pressed="${(edit.composer || "").split("\n").includes(label)}"`,
                    })).join("")}
                </div>
                <div class="row">
                    <button class="button primary" type="submit" ${state.pending || replying ? "disabled" : ""}>${replying ? "处理中…" : edit.auditScope ? "根据报告拟方案" : "拟改稿方案"}</button>
                    ${replying ? cancelButton(editorKey(), "quiet") : ""}
                </div>
            </form>
    </section>
    ${edit.draft?.plan ? `<section class="proposal-card stack">
        ${editPlanMarkup()}
        ${editPlanToolbar()}
    </section>` : ""}
    <details class="proposal-card task-detail" data-details="edit-questions">
        <summary>AI 剧情问答 · 查看往来记录</summary>
        <form class="stack" data-form="book-editor">
            ${area("剧情问题", "edit-question", edit.question, "例如 第 25 章她为什么改变主意？", "maxlength=6000 required")}
            <div><button class="button quiet" type="submit" value="answer" ${state.pending || replying ? "disabled" : ""}>只问剧情</button></div>
        </form>
        ${turns.length ? `<div class="book-edit-turns" role="log">${turns.map(turn=>
            `<article class="edit-turn ${turn.role==="user" ? "author" : ""}" data-copy-reply>
                <div class="row justify"><strong>${turn.role==="user" ? "我" : "AI 改稿"}</strong>
                    ${turn.role==="user" ? "" : button("复制","copy-reply",{tone:"quiet compact"})}</div>
                <p data-copy-content>${escape(turn.text)}</p>
                ${turn.audit ? `<small>已选${escape(turn.audit)}</small>` : ""}</article>`).join("")}</div>`
            : ""}
    </details>`;
}

function bookEditReviewMarkup() {
    const revision = state.project?.edit_revision;
    if (!revision?.review_before_commit || revision.status !== "pending") return "";
    const task = taskOf();
    if (task?.action === "edit_book" && task.finalization_pending) {
        return inFlight() ? '<p class="hint" role="status">正在最终结算…</p>'
            : button("继续最终结算", "resume", { tone:"primary", disabled: state.pending });
    }
    const candidate = revision.review;
    const completed = list(revision.completed);
    const skipped = Array.isArray(revision.skipped) ? revision.skipped : Object.keys(revision.skipped || {});
    const chapter = allChapters(state.project).find(row => revision.changes?.[row.uid]
        && !completed.includes(row.uid) && !skipped.includes(row.uid));
    if (!chapter) return "";
    const busy = inFlight();
    const failed = task?.action === "edit_book" && task?.state === "error";
    const attrs = `data-uid="${escape(chapter.uid)}"${candidate ? ` data-review-id="${escape(candidate.id)}"` : ""}`;
    let content;
    if (candidate?.uid === chapter.uid) {
        const comparisons = list(candidate.result?.local_patch_diff);
        const changes = comparisons.length ? comparisons : [{ before: chapter.body, after: candidate.result?.body }];
        content = `${changes.map(change => `<div class="form-grid revision-compare">
            <div><strong>原文</strong><p class="outline-text">${escape(change.before)}</p></div>
            <div><strong>拟改稿</strong><p class="outline-text">${escape(change.after)}</p></div>
        </div>`).join("")}
        <div class="row">
            ${button("采用此稿", "review-editor-chapter", { tone:"primary", attrs: `${attrs} data-decision="adopt"`, disabled: state.pending || busy })}
            ${button("保留原正文", "review-editor-chapter", { tone:"quiet", attrs: `${attrs} data-decision="keep"`, disabled: state.pending || busy })}
        </div>`;
    } else if (busy) {
        content = `<p class="hint" role="status">${escape(task?.message || "正在生成修订对照…")}</p>`;
    } else {
        content = `${failed ? `<p class="issue">${escape(list(task.problems).find(row=>!row.blocked)?.reason || task.message)}</p>` : ""}
        <div class="row">
            ${task?.action === "edit_book" && blocksResume()
                ? button("继续生成对照", "resume", { tone:"quiet", disabled: state.pending })
                : button("生成修订对照", "start", { tone:"primary", attrs:'data-mode="edit_book"', disabled: state.pending })}
            ${failed && revision.changes[chapter.uid]?.local_patch ? button("授权按章修订", "review-editor-chapter", { tone:"quiet", attrs:`${attrs} data-decision="expand"`, disabled:state.pending }) : ""}
            ${failed ? button("保留原正文", "review-editor-chapter", { tone:"quiet", attrs:`${attrs} data-decision="keep"`, disabled:state.pending }) : ""}
        </div>`;
    }
    return `<section class="proposal-card stack">
        <div class="row justify"><h2>第 ${format(chapter.number)} 章修订对照</h2>
            <span class="hint">已确认 ${format(completed.length)} / ${format(Object.keys(revision.changes).length)} 章</span></div>
        ${content}
    </section>`;
}

// 执行时只从后端已确认的预览读取同一组字段，忽略预览中的统计和正文片段。
function replacementOptions(source, fromPreview = false) {
    const fields = {
        find_text:"find", replace_text:"replace", start_chapter:"start", end_chapter:"end",
        include_titles:"includeTitles", include_outlines:"includeOutlines", sync_names:"syncNames",
    };
    return Object.fromEntries(Object.entries(fields).map(([key, field]) => [key, source[fromPreview ? key : field]]));
}

function batchReplaceMarkup() {
    const p = state.project;
    if (!p || !list(p.chapters).length) return "";
    const br = state.bookEdit.batchReplace || (state.bookEdit.batchReplace = newBookEdit().batchReplace);
    const total = list(p.chapters).length;
    const busy = inFlight() || state.pending;
    const pv = br.preview;
    return `<section class="proposal-card batch-replace-card">
        <h2>全书批量替换</h2>
        <form class="stack" data-form="batch-replace-preview">
            <div class="form-grid">
                <label class="field"><span>查找</span>
                    <input type="text" name="br-find" value="${escape(br.find || "")}" maxlength="80">
                </label>
                <label class="field"><span>替换为</span>
                    <input type="text" name="br-replace" value="${escape(br.replace || "")}" maxlength="80">
                </label>
                <label class="field"><span>起始章</span>
                    <input type="number" name="br-start" value="${escape(String(br.start || 1))}" min="1" max="${total}">
                </label>
                <label class="field"><span>结束章</span>
                    <input type="number" name="br-end" value="${escape(String(br.end || total))}" min="1" max="${total}">
                </label>
            </div>
            <div class="row">
                <label class="check-inline"><input type="checkbox" name="br-titles" ${br.includeTitles ? "checked" : ""}> 同步替换章名</label>
                <label class="check-inline"><input type="checkbox" name="br-outlines" ${br.includeOutlines ? "checked" : ""}> 同步替换章纲</label>
                <label class="check-inline"><input type="checkbox" name="br-sync" ${br.syncNames ? "checked" : ""}> 联动改名（含章纲、人物及全书设定）</label>
                <button class="button" type="submit" ${busy ? "disabled" : ""}>预览替换效果</button>
                ${pv ? button("收起预览", "batch-replace-clear", { tone: "quiet", disabled: busy }) : ""}
            </div>
        </form>
        ${pv ? `<div class="batch-replace-preview">
            <p class="hint">跳过锁定章节 ${format(pv.skipped_count)} 章 ${pv.sync_names ? `全书资料命中 ${format(pv.metadata_matches)} 处。` : ""}</p>
            ${pv.total_matches ? `
                <p><strong>找到 ${format(pv.total_matches)} 处</strong> · ${format(list(pv.affected_chapters).length)} 章</p>
                ${list(pv.warnings).length ? `<p class="issue">⚠️ ${escape(list(pv.warnings).join("；"))}</p>` : ""}
                ${list(pv.invalidates).length ? `<p class="hint">替换后建议复核：${escape(list(pv.invalidates).join("；"))}</p>` : ""}
                <div class="batch-replace-diff">
                    ${list(pv.entries).map((e) => `<div class="diff-row">
                        <span class="diff-loc">${e.chapter ? `第 ${format(e.chapter)} 章` : "全书资料"} · ${escape(e.field_label)}</span>
                        <div class="diff-before">- ${escape(e.before)}</div>
                        <div class="diff-after">+ ${escape(e.after)}</div>
                    </div>`).join("")}
                    ${pv.truncated ? `<p class="hint">仅展示前 ${format(list(pv.entries).length)} 条片段，确认后将替换全部 ${format(pv.total_matches)} 处。</p>` : ""}
                </div>
                <div class="row">
                    ${button(`确认替换全部 ${format(pv.total_matches)} 处（自动存快照）`, "batch-replace-apply", { tone: "primary", disabled: busy })}
                </div>
            ` : `<p class="hint">本次可编辑范围内没有可替换的「${escape(pv.find_text)}」。</p>`}
        </div>` : ""}
    </section>`;
}

function editPlanToolbar() {
    const draft = state.bookEdit.draft;
    if (!draft?.plan?.can_apply || draft.applied_to) return "";
    const locked = planIsStale(draft) || inFlight() || state.pending || inBackground(editorKey())
        || state.project?.edit_revision?.status === "pending" && state.project.edit_revision.review_before_commit;
    return `<div class="edit-plan-toolbar">
        ${button(draft.plan.target_count ? "确认方案并生成对照" : "确认并保存方案","apply-book-editor",
            {tone:"primary full",disabled:locked})}
    </div>`;
}

function editPlanMarkup() {
    const draft=state.bookEdit.draft;
    const plan=draft?.plan;
    if (!plan) return "";
    const stale=planIsStale(draft);
    const original=state.project.master_outline || {};
    const layout=plan.layout || {};
    const fields=[["throughline","主线与关键转折"],["threads","支线与伏笔"],["ending","最终结局"]];
    const targetCount = Number(plan.target_count || 0);
    return `<section class="stack edit-preview">
        <h2 class="panel-heading">待确认的改法</h2>
        ${targetCount && plan.can_apply && !draft.applied_to ? `<p class="profile-pill" style="justify-self:start;">修订范围 · ${format(targetCount)} 章</p>` : ""}
        ${plan.summary ? `<p>${escape(plan.summary)}</p>` : ""}
        ${plan.title && plan.title!==state.project.title ? `<p>新书名 · ${escape(plan.title)}</p>` : ""}
        ${plan.notice ? `<p class="issue">${escape(plan.notice)}</p>` : ""}
        ${plan.audit_source ? `<p class="hint">来源 · ${escape(plan.audit_source)}</p>` : ""}
        ${draft.applied_to ? '<p class="hint">已应用</p>' :
            stale ? '<p class="issue">作品已经更新，请根据现稿重新拟定方案。</p>' : ""}
        ${draft.applied_to && draft.applied_to!==state.project.id ? button("打开已创建的修订版","open-source-book",
            {tone:"full",attrs:`data-pid="${escape(draft.applied_to)}"`}) : ""}
        ${fields.filter(([key])=>layout[key] && layout[key]!==original[key]).map(([key,label])=>
            `<div class="outline-part"><strong>${label}</strong><p class="outline-text">${escape(layout[key])}</p></div>`).join("")}
        ${JSON.stringify(layout.volumes || [])!==JSON.stringify(original.volumes || []) && list(layout.volumes).length
            ? `<details class="task-detail" data-details="revision-volumes" open><summary>修订后的分卷</summary>
                ${layout.volumes.map(v=>`<div class="outline-volume"><strong>${escape(v.title)} · ${format(v.start)}–${format(v.end)} 章</strong>
                    <p>${escape(v.arc)}</p><p>${escape(v.outcome)}</p></div>`).join("")}</details>` : ""}
        ${plan.future ? `<div class="outline-part"><strong>待写部分</strong><p class="outline-text">${escape(plan.future)}</p></div>` : ""}
        ${targetCount ? `<div class="outline-part"><strong>涉及 ${format(targetCount)} 章已写正文</strong>
            ${list(plan.changes).map(row=>`<details class="task-detail" data-details="edit-chapter-${Number(row.chapter)}">
                <summary>第 ${format(row.chapter)} 章 · ${escape(row.title || "未命名")} · ${row.local_patch ? "拟按段落修订" : "按章修订"}</summary>
                <p>${escape(row.reason)}</p><p>${escape(row.instruction)}</p>${row.outline ? `<p>${escape(row.outline)}</p>` : ""}
                ${list(row.local_patch?.spans).map(span=>`<blockquote class="outline-text">${escape(span.text)}</blockquote>`).join("")}
            </details>`).join("")}</div>` : ""}
        ${plan.can_apply && !draft.applied_to && list(plan.changes).some(row=>row.local_patch)
            ? '<p class="hint">整章修改需另行确认。</p>' : ""}
        ${targetCount && !draft.applied_to ? '<p class="hint">确认后保存书名和章纲等改动，采用后才替换正文。</p>' : ""}
    </section>`;
}

function chapterEndFinding(row) {
    return row.kind === "missing_ending_beat" && row.edit_anchor === "chapter_end" && !row.quote && row.chapter > 0;
}

function selectableFinding(row) {
    return !row.shared_duplicate && !row.patch_unavailable && (!row.patch_state || row.patch_state === "current")
        && row.chapter > 0 && !["risk", "advisory"].includes(row.severity)
        && !["title","originality","safety","empty","duplicate_chapter"].includes(row.kind)
        && (chapterEndFinding(row) || (row.quote_verified !== false && Boolean(row.quote)));
}

const reviewSourceLabels = {opening3:"前3章",opening10:"前10章",signing:"申签",debut:"首秀",
    submission:"投稿",macro_submission:"宏观",full_submission:"通读",health:"本地预检"};
function issueSources(row) {
    return row.sources?.length ? '<p class="hint">来源 · '+row.sources.map(key=>escape(reviewSourceLabels[key] || key)).join("、")+'</p>' : "";
}
function assessmentFindingAction(row, index, scope, disabled) {
    if (row.patch_state && row.patch_state !== "current") {
        const message = {revised:"本章已修订（原意见待复评确认）", unverified:"原报告版本待核实"}[row.patch_state];
        return message ? `<p class="hint">${escape(message)}</p>` : "";
    }
    const attrs = `data-audit-scope="${escape(scope)}"`;
    if (row.patch_unavailable) return `<p class="hint">${escape(row.patch_unavailable)}，请核对章节和原句。</p>`;
    return !selectableFinding(row) ? button("AI 改稿 · 拟修订方案", "open-book-editor", {tone:"compact quiet",attrs,disabled}) :
        button(chapterEndFinding(row) ? "章末补位" : "定点修补", "apply-one-finding", {
            tone:"compact quiet",attrs:`${attrs} data-index="${index}"${chapterEndFinding(row) ? ' data-anchor="chapter_end"' : ""}`,disabled,
        });
}

function healthRepairAction(project, flag) {
    if (["ending_hook_monotony", "beat_template_repetition"].includes(flag.code)) return "";
    const busy = inFlight();
    const fixing = inBackground("health-fix:" + project.id);
        const code = String(flag.code || "");
        const chs = list(flag.chapters);
        if (code === "title_length") {
            return button("去建书卡保真缩名", "open-fanqie-card", { tone: "compact primary" });
        }
        if (code === "split_titles") {
            return fixing
                ? cancelButton("health-fix:" + project.id)
                : button(`✨ 一键重拟章名${chs.length ? `（${format(chs.length)}章）` : ""}`, "fix-health-flag", {
                    tone: "compact primary", attrs: `data-code="split_titles" data-count="${chs.length}"`, disabled: state.pending || busy,
                });
        }
        if (!chs.length) return button("AI 改稿 · 拟修订方案", "open-book-editor", {
            tone:"compact quiet",attrs:'data-audit-scope="health"',disabled:state.pending,
        });
        const direct = ["first_person_slip", "nanny_parenthetical", "hook_tail_overlap"].includes(code);
        return button(`${direct ? "定点修补" : "定位后修补"}（${format(chs.length)} 章）`, "fix-health-flag", {
            tone: "compact quiet", attrs: `data-code="${escape(code)}" data-count="${chs.length}"`,
            disabled: state.pending || busy || fixing,
        });
}

function healthFlagsMarkup(project, mh) {
    if (!mh || !mh.stats?.written) return "";
    const reds = list(mh.red_flags);
    const yellows = list(mh.yellow_flags);
    const tone = mh.verdict === "not_recommended" ? "is-bad" : mh.verdict === "warn" ? "is-warn" : "is-ok";
    const chapters = allChapters(project);
    const renderFlag = (flag, kind) => {
        const chButtons = list(flag.chapters).slice(0, 12).map((n) => {
            const uid = chapters.find((c) => c.number === n)?.uid || "";
            return uid ? button(`第${format(n)}章`, "chapter", { tone: "link compact", attrs: `data-uid="${escape(uid)}"` }) : `<span>第${format(n)}章</span>`;
        }).join(" ");
        const fixBtn = healthRepairAction(project, flag);
        return `<div class="health-flag-row is-${kind}">
            <div class="row justify" style="align-items:center;gap:8px;">
                <strong>${kind === "red" ? "🔴" : "🟡"} ${escape(flag.title)}</strong>
                ${fixBtn ? `<div class="row" style="flex-shrink:0;">${fixBtn}</div>` : ""}
            </div>
            <p class="hint">${escape(flag.detail)}</p>
            ${chButtons ? `<div class="health-flag-chs">${chButtons}</div>` : ""}
        </div>`;
    };
    const bodyHtml = [...reds.map((f) => renderFlag(f, "red")), ...yellows.map((f) => renderFlag(f, "yellow"))].join("");
    return `<details class="health-verdict-box ${tone}" data-details="health-verdict-assess" ${reds.length ? "open" : ""}>
        <summary>
            <span class="health-verdict-summary">
                <strong>${escape((mh.verdict_label || "投稿前基础体检").replace(/零\s*Token\s*签约体检/gi, "投稿前基础体检"))}</strong>
                <span class="hint">红灯 ${format(reds.length)} · 黄灯 ${format(yellows.length)} · 均对白 ${Math.round((mh.stats.avg_dialogue_ratio || 0) * 100)}%</span>
            </span>
        </summary>
        ${bodyHtml ? `<div class="health-flag-list">${bodyHtml}</div>` : ""}
    </details>`;
}

function formatLocalTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(11, 19);
    return d.toLocaleTimeString("zh-CN", { hour12: false });
}

function revealFanqieCard() {
    const cross = parts.center.querySelector('[data-details="cross-platform-tools"]');
    if (cross) cross.open = true;
    const box = parts.center.querySelector('[data-details="fanqie-card"]');
    if (box) box.open = true;
    return box;
}

function copyCardValue(value, el) {
    const text = String(value || "").trim();
    return text ? copyText(text, el) : showNotice("该项当前为空，请先填写或点击「AI 润色」。", true);
}

function copyCardField(id, label) {
    return button(label, "copy-fanqie-field", { tone: "compact quiet", attrs: `data-target="${id}"` });
}

function cardTextField(id, label, value, maxLength, placeholder, copyLabel = "复制") {
    return `<div class="fc-row">
        <div class="fc-head"><label for="${id}">${label}</label></div>
        <div class="fc-copy-line">
            <input type="text" id="${id}" name="${id}" value="${escape(value)}" maxlength="${maxLength}" placeholder="${placeholder}">
            ${copyCardField(id, copyLabel)}
        </div>
    </div>`;
}

function cardCoverField(value, placeholder = "") {
    return `<div class="fc-row">
        <div class="fc-head">
            <label for="fc-cover">封面提示词</label>
            ${copyCardField("fc-cover", "复制生图词")}
        </div>
        <textarea id="fc-cover" name="fc-cover" rows="3" maxlength="1000"${placeholder ? ` placeholder="${placeholder}"` : ""}>${escape(value)}</textarea>
    </div>`;
}

function cardCopyButton(label) {
    return button(label, "copy-fanqie-all", { tone: "compact quiet" });
}

function cardToolbar(pid, polishing, label, copyLabel) {
    return `<div class="fc-toolbar">
        <div class="row">
            ${button(label, "polish-fanqie-card", { tone: "compact primary", disabled: state.pending || polishing })}
            ${polishing ? cancelButton(fanqieKey(pid)) : ""}
            ${cardCopyButton(copyLabel)}
        </div>
    </div>`;
}

function cardFooter(saveLabel, copyLabel) {
    return `<div class="fc-footer"><div class="row">
        <button type="submit" class="button compact primary" ${state.pending ? "disabled" : ""}>${saveLabel}</button>
        ${cardCopyButton(copyLabel)}
    </div></div>`;
}

function fanqieCardMarkup(p, stats) {
    const card = p.fanqie_card || {};
    const polishing = inBackground(fanqieKey(p.id));
    const fb = state.fanqieFeedback?.pid === p.id ? state.fanqieFeedback : null;
    const feedback = fb ? `<div class="fc-feedback is-${escape(fb.tone || "ok")}" role="status">${escape(fb.text)}</div>` : "";
    if (isStory(p)) {
        const storyCat = String(card.category || p.genre || "").trim();
        const storyCover = String(card.cover_prompt || "").trim();
        return `<details class="golden-preview fanqie-card" data-details="fanqie-card" open>
            <summary>📋 短故事建书卡（题材类型：${escape(storyCat || "待补")} · ${storyCover ? "已配封面提示词" : "待生成封面提示词"}）</summary>
            ${cardToolbar(p.id, polishing, polishing ? "AI 生成中…" : "✨ AI 生成题材与封面提示词",
                "📋 复制建书卡")}
            ${feedback}
            <form class="fc-form" data-form="save-fanqie-card">
                ${cardTextField("fc-category", "题材类型", storyCat, 30, "例如：悬疑反转 / 都市逆袭 / 现代言情", "复制题材")}
                ${cardCoverField(storyCover, "输入封面提示词")}
                ${cardFooter("保存建书卡", "📋 复制建书卡")}
            </form>
        </details>`;
    }
    const subTags = list(card.sub_tags);
    const subTagsText = subTags.map((r) => `${r.slot}：${r.tag}`).join(" · ");
    const titleOpts = list(card.title_options);
    const blurbLen = Number(card.blurb_len || 0);
    const blurbTone = blurbLen >= 50 && blurbLen <= 500 ? "is-ok" : (blurbLen > 500 ? "is-bad" : "is-warn");
    const defaultOpen = stats.written >= stats.planned && stats.planned > 0;
    const busy = inFlight();
    const polishLabel = polishing
        ? "AI 润色中…"
        : (!card.title_ok ? "✨ AI 润色简介与 15 字精简书名" : "✨ AI 润色简介与封面提示词");
    return `<details class="golden-preview fanqie-card" data-details="fanqie-card" ${defaultOpen ? "open" : ""}>
        <summary>📋 作品建书信息卡（书名 ${format(card.title_len || 0)}/15 字 · 简介 ${format(blurbLen)}/500 字${card.ai_generated ? " · ✨ 已润色" : ""}）</summary>
        ${cardToolbar(p.id, polishing, polishLabel,
            "📋 复制整套信息卡")}
        ${feedback}
        <form class="fc-form" data-form="save-fanqie-card">
            <div class="fc-row">
                <div class="fc-head">
                    <label for="fc-title">书名（上限 15 字，含标点）</label>
                    <span class="fc-badge ${card.title_ok ? "is-ok" : "is-bad"}">${format(card.title_len || 0)}/15 字 · ${card.title_ok ? "合规" : "超标"}</span>
                </div>
                <div class="fc-copy-line">
                    <input type="text" id="fc-title" name="fc-title" value="${escape(card.title || "")}" readonly class="fc-readonly">
                    ${button("复制书名", "copy-fanqie-val", { tone: "compact quiet", attrs: `data-val="${escape(card.title || "")}"` })}
                </div>
                ${!card.title_ok && list(card.title_issues).length ? `<p class="hint" style="color:var(--error);margin:3px 0 0;">${escape(list(card.title_issues).join("；"))}</p>` : ""}
                ${titleOpts.length ? `<div class="fc-title-opts">
                    <span class="hint">备选书名</span>
                    ${titleOpts.map((opt) => `<button type="button" class="fc-title-opt" data-action="apply-fanqie-title" data-title="${escape(opt)}" ${state.pending || busy ? "disabled" : ""}>${escape(opt)} <small>(${opt.length}字)</small></button>`).join("")}
                </div>` : ""}
            </div>
            <div class="fc-grid">
                <div class="fc-row">
                    <div class="fc-head"><label for="fc-channel">目标频道</label></div>
                    <div class="fc-copy-line">
                        <input type="text" id="fc-channel" name="fc-channel" value="${escape(card.channel || "")}" readonly class="fc-readonly">
                        ${button("复制", "copy-fanqie-val", { tone: "compact quiet", attrs: `data-val="${escape(card.channel || "")}"` })}
                    </div>
                </div>
                ${cardTextField("fc-category", "主分类（必选 1 个 · 签约后不可改）", card.category || "", 30, "如：宫斗宅斗 / 科幻末世")}
            </div>
            <div class="fc-grid">
                ${cardTextField("fc-p1", "主角 1（必填 · ≤5 字）", card.protagonist_1 || "", 5, "2–5字主角名")}
                ${cardTextField("fc-p2", "主角 2（选填 · ≤5 字）", card.protagonist_2 || "", 5, "单主角可留空")}
            </div>
            <div class="fc-row">
                <div class="fc-head">
                    <label for="fc-tags">副标签（最多 2 个）</label>
                </div>
                ${subTags.length ? `<div class="fc-tag-chips">
                    ${subTags.map((r) => `<button type="button" class="fc-tag-chip" data-action="copy-fanqie-val" data-val="${escape(r.tag)}" title="点击复制标签名「${escape(r.tag)}」"><small>${escape(r.slot)}：</small>${escape(r.tag)}</button>`).join("")}
                </div>` : ""}
                <div class="fc-copy-line">
                    <input type="text" id="fc-tags" name="fc-tags" value="${escape(subTagsText)}" maxlength="40" placeholder="主题：重生 · 情节：打脸">
                    ${copyCardField("fc-tags", "复制全部")}
                </div>
            </div>
            <div class="fc-row">
                <div class="fc-head">
                    <label for="fc-blurb">作品简介</label>
                    <div class="row" style="gap:6px;">
                        <span class="fc-badge ${blurbTone}" data-fc-count="fc-blurb" data-fc-min="50" data-fc-max="500">${format(blurbLen)}/500 字</span>
                        ${copyCardField("fc-blurb", "复制简介")}
                    </div>
                </div>
                <textarea id="fc-blurb" name="fc-blurb" rows="5" maxlength="500" placeholder="输入简介">${escape(card.blurb || "")}</textarea>
            </div>
            ${cardCoverField(card.cover_prompt || "")}
            ${cardFooter("保存卡片修改", "📋 一键复制全套建书卡")}
        </form>
    </details>`;
}

function currentCompletion(project) {
    const job = state.job;
    return job?.completion && Number(job.project_revision ?? job.revision) >= Number(project.revision)
        ? job.completion : project.completion;
}

function readinessItem(project, key) {
    return list(currentCompletion(project)?.readiness?.items).find((item) => item.key === key);
}

function openAssessmentDetail(key) {
    if (!state.project) return;
    const selectors = {
        preflight:'[data-details="health-verdict-assess"]', macro_blocking:'[data-details="macro_submission-review"]',
        full_blocking:'[data-details="full_submission-findings"], [data-details="full_submission-review"]',
        submission:'[data-details="submission-review"], [data-details="submission-history"]'
    };
    state.workspace = "assessment";
    render();
    if (key === "needs_verification") {
        const scope = parts.center.querySelector("#manuscript-scope");
        if (scope?.querySelector('option[value="final"]:enabled')) {
            scope.value = "final";
            scope.focus();
            return;
        }
    }
    const target = parts.center.querySelector(selectors[key] || '[data-details="full-assessment"]');
    for (let box = target; box; box = box.parentElement?.closest("details")) box.open = true;
    target?.scrollIntoView({behavior:"smooth",block:"start"});
}

function readinessChecklistMarkup(p, readiness, busy) {
    if (!readiness || !list(readiness.items).length) return "";
    const passed = Number(readiness.passed_count || 0);
    const total = Number(readiness.total || 3);
    const allOk = Boolean(readiness.ready);
    const subBusy = inBackground(submissionKey(p.id));
    const actionBtn = (item) => {
        if (item.passed) return `<span class="fc-badge is-ok">已通过</span>`;
        if (item.action === "manuscript_audit") {
            return button("重新复核完本", "start", { tone: "compact primary", attrs: 'data-mode="manuscript_audit"', disabled: state.pending || busy });
        }
        if (item.key === "submission" && ["review_submission", "fix_submission"].includes(item.action)) {
            const nFix = item.action === "fix_submission" ? Number(item.fixable_count || 0) : 0;
            const hasReport = item.status !== "none";
            return [
                nFix ? button(`🔧 一键原地修复这 ${format(nFix)} 处硬伤`, "fix-submission-hard", { tone: "compact primary", disabled: state.pending || busy || subBusy }) : "",
                hasReport ? button(item.expired ? "查看上次预审报告" : "查看预审报告", "open-submission-report", { tone: "compact quiet" }) : "",
                button(subBusy ? "⏳ 预审中（1–3分钟）…" : hasReport ? "重新预审" : "执行签约预审", "review-submission",
                    { tone: nFix ? "compact quiet" : "compact primary", disabled: state.pending || busy || subBusy }),
                subBusy ? cancelButton(submissionKey(p.id)) : "",
            ].filter(Boolean).join("");
        }
        if (item.action === "assessment") {
            return button(item.key === "preflight" ? "查看体检阻断项" : "查看全书评估", "open-review-check", {tone:"compact quiet",attrs:`data-gate="${escape(item.key === "preflight" ? "preflight" : item.status)}"`});
        }
        return "";
    };
    return `<section class="monitor-section readiness-box ${allOk ? "is-ready" : ""}" tabindex="-1">
                <h3 class="section-label" style="margin:0;">正式交付稿 · 投稿就绪度（${format(passed)} / ${format(total)}）</h3>
        <div class="readiness-list">
            ${list(readiness.items).map((item) => `<div class="readiness-row ${item.passed ? "is-ok" : "is-pending"}">
                <div class="readiness-info">
                    <strong>${item.passed ? "✅" : "⏳"} ${escape(item.label)}</strong>
                    <span class="hint">${escape(item.detail || "")}</span>
                </div>
                <div class="row">${actionBtn(item)}</div>
            </div>`).join("")}
        </div>
    </section>`;
}

function serialControlsMarkup(project, switching = false) {
    const story=isStory(project);
    const disabled = state.pending ? "disabled" : "";
    return `<form class="serial-controls stack" data-form="daily-serial">
        <div class="row monitor-actions">
            ${story ? "" : `<button type="submit" class="button ${switching ? "" : "primary"}" name="count" value="2" ${disabled}>续写 2 章</button>
            <button type="submit" class="button" name="count" value="6" ${disabled}>续写 6 章</button>`}
            <button type="submit" class="button ${story ? "primary" : ""}" name="count" value="finish" ${disabled}>${story ? "写完整故事" : "一键完本"}</button>
        </div>
        <details class="task-detail" data-details="serial-notes" ${state.serialNotes ? "open" : ""}>
            <summary>续写要求（选填）</summary>
            ${area("本次写作要求", "serial-notes", state.serialNotes, "输入续写要求", "maxlength=3000")}
        </details>
    </form>`;
}

function canSwitchSerialBatch(project, stats) {
    return !inFlight() && blocksResume() && !taskOf()?.finalization_pending
        && ["finish_work", "autobook", "daily_serial"].includes(taskOf()?.action)
        && project.edit_revision?.status !== "pending" && !isStory(project)
        && !currentCompletion(project)?.body_complete && (stats.written < stats.planned || project.pacing_mode === "flexible");
}

function monitorBanner(title, detail, actions, tone = "info") {
    return `<section class="monitor-banner is-${tone}" role="status">
        <div class="row justify">
            <div><strong>${escape(title)}</strong>${detail ? `<p class="hint">${escape(detail)}</p>` : ""}</div>
            ${actions}
        </div>
    </section>`;
}

function monitorDashboardMarkup(p, stats) {
    const story=isStory(p);
    const task = taskOf();
    const busy = inFlight();
    const canResume = blocksResume();
    const planned = Math.max(1, stats.planned || 1);
    const pct = Math.min(100, Math.round((stats.written / planned) * 100));

    const completion = currentCompletion(p);
    const planExists = Boolean(p.master_outline && Object.values(p.master_outline).some(Boolean));
    const endingState = completion?.ending_state || (completion?.ending_audit_current ? (p.ending_audit?.status || "none") : (p.ending_audit?.status ? "stale" : "none"));
    const readiness = completion?.readiness || null;
    const finalReady = Boolean(readinessItem(p, "ending")?.passed);
    const nextGate = list(readiness?.items).find((item) => !item.passed);
    const subBusy = inBackground(submissionKey(p.id));
    const pendingEdit = p.edit_revision?.status === "pending";
    const failed = task?.state === "error" || task?.state === "failed";
    const finalize = canResume && task.finalization_pending;
    const halt = !busy && hardStopHint(task?.error_info);
    const oversize = !finalize && canResume ? task?.oversize_candidate : null;
    const plotCandidate = !busy && !finalize && canResume && !oversize && task?.plot_candidate;
    const artifact = p.chapter_artifact;
    const chapters = allChapters(p);
    const chapterWithCandidate = chapters.find(row => artifact && row.uid === artifact.chapter_uid
        && (artifact.status !== "committed" || row.proposed_edit?.action === "oversize"))
        || chapters.find(row => row.proposed_edit?.action === "oversize");
    const lengthRewrite = artifact?.chapter_uid === chapterWithCandidate?.uid && artifact?.length_redraft;
    const continuePatch = !finalize && canResume && artifact?.task_id === task.id && lengthRewrite?.resume_local;
    const rewriteOnResume = !finalize && canResume && !continuePatch && (oversize ||
        (artifact?.task_id === task.id && ["failed", "oversize"].includes(lengthRewrite?.state)));
    const rewriteOriginal = lengthRewrite && list(artifact.previous).find(row => ["length_redraft", "unsplittable"].includes(row.reason))?.candidate?.body;
    const candidate = (plotCandidate && chapterWithCandidate?.plot_rejected?.body) || (lengthRewrite && artifact.candidate?.body) || chapterWithCandidate?.proposed_edit?.body
        || (artifact?.status !== "committed" ? artifact?.candidate?.body : "");
    const primaryAction = task?.state === "finalizing"
        ? '<strong role="status">正在最终结算…</strong>'
        : busy
            ? button(task?.state === "stopping" ? "正在暂停…" : "暂停写作", "pause", { tone: "primary", disabled: state.pending || task?.state === "stopping" })
        : finalize
            ? button("继续最终结算", "resume", { tone: "primary", disabled: state.pending })
        : rewriteOnResume
            ? button("继续写作（重新写稿）", "resume", { tone: "primary", disabled: state.pending })
        : continuePatch
            ? button("继续补写候选稿", "resume", { tone: "primary", disabled: state.pending })
        : pendingEdit && p.edit_revision.review_before_commit
            ? button(p.edit_revision.review ? "查看修订对照" : "查看修订进度", "editor", { tone:"primary", attrs:'data-val="edit"' })
        : canResume
            ? button("继续当前任务 · " + (task?.action==="finish_work" ? "继续完本" : "继续写作"), "resume", { tone: "primary", disabled: state.pending })
            : pendingEdit
                ? button("执行待修订章节", "start", { tone: "primary", attrs: 'data-mode="edit_book"', disabled: state.pending })
            : completion?.body_complete
                ? (story ? button(completion.ending_passed ? "导出完整稿 TXT" : "整篇审核", completion.ending_passed ? "export-short" : "start", {
                    tone:"primary",attrs:completion.ending_passed ? 'data-format="txt"' : 'data-mode="short_story_review"',disabled:state.pending})
                : readiness?.ready
                    ? ""
                    : (!finalReady
                        ? button("🔄 重新复核全书", "start", { tone: "primary", attrs: 'data-mode="manuscript_audit"', disabled: state.pending })
                        : nextGate?.action === "assessment"
                            ? button("查看待处理项", "open-review-check", {tone:"primary",attrs:`data-gate="${escape(nextGate.key === "preflight" ? "preflight" : nextGate.status)}"`})
                        : nextGate?.action === "fix_submission" && !subBusy
                            ? button("🔧 一键修复签约硬伤", "fix-submission-hard", { tone: "primary", disabled: state.pending })
                            : button(subBusy ? "⏳ 签约预审中…" : nextGate?.expired ? "重新预审" : "执行签约预审", "review-submission", { tone: "primary", disabled: state.pending || subBusy })))
                : "";

    const interrupted = canResume && !finalize && !halt && task?.state === "interrupted";
    const checkEnding = !story && !busy && !finalize && completion?.body_complete;
    const endingIssues = list(p.ending_audit?.issues);
    const endingFixableCount = endingIssues.filter(selectableFinding).length;
    const endingNotice = !story && !busy && !finalize && endingState === "passed" && !finalReady
        ? "终审报告已有通过结论，整体验收待确认"
        : checkEnding && {needs_verification:"完本终审存在待核实项", none:"正文已写齐，尚未完成完本终审"}[endingState];
    const volumeReview = p.volume_review;
    const stageReview = p.serial_stage_review;
    const volumeHistory = Object.values(p.volume_reviews || {}).filter((report) => report.end !== volumeReview?.end)
        .sort((left, right) => right.end - left.end);

    const legacyStale = Number(p.legacy_stale_count || 0);
    const showLegacyLock = !busy && legacyStale >= 3 && stats.written >= 3 && p.edit_revision?.status !== "pending";
    return `<section class="monitor-dashboard" aria-label="生产监控台">
        <section class="monitor-hero">
            ${!busy && !canResume && !pendingEdit && stats.written < stats.planned ? serialControlsMarkup(p) : ""}
            ${busy ? `<p class="hint" data-task-activity>${escape(taskActivity(task))}</p>` : ""}
            ${halt ? `<p class="hint" role="status">${escape(halt)}</p>` : ""}
            ${oversize ? `<p class="hint">第 ${format(oversize.chapter)} 章候选稿超长，采用后仍需剧情验收。</p>` : ""}
            ${plotCandidate ? `<p class="hint">第 ${format(plotCandidate.chapter)} 章剧情验收未通过。选用后将写入正文，保留审核意见并标记为人工放行。</p>` : ""}
            ${rewriteOnResume ? '<p class="hint">重新写稿会归档原候选。</p>' : ""}
            <div class="row monitor-actions">
                ${oversize && !story ? button("继续精简原候选稿", "trim-oversize-candidate", { tone: "primary", disabled: state.pending }) : ""}
                ${plotCandidate ? button("一键选用此候选稿并继续", "resolve-plot", {tone:"primary", attrs:'data-decision="accept"', disabled:state.pending})
                    + button("按意见自动重改", "resolve-plot", {attrs:'data-decision="repair"', disabled:state.pending}) : primaryAction}
                ${oversize ? button("采用超长稿并继续", "accept-oversize-candidate", { disabled: state.pending }) : ""}
                ${story && !oversize && !finalize && !busy && canResume && !pendingEdit && task?.action==="daily_serial" && !completion?.body_complete
                    ? button(story ? "写完整故事" : "一键完本", "resume-to-finish", { disabled: state.pending }) : ""}
                ${!busy && !canResume && !pendingEdit && !planExists && !completion?.body_complete
                    ? button("先看总纲再写", "start", { tone: "compact quiet", attrs: 'data-mode="plan_only"', disabled: state.pending }) : ""}
                ${!busy && p.edit_revision?.status === "pending" ? button("退出本次修订", "abandon-revision", { tone: "quiet", disabled: state.pending }) : ""}
                ${stats.written ? button("阅览正文", "editor", { tone: "quiet", attrs: 'data-val="body"' }) : ""}
                ${stats.written ? button("作品评估", "workspace", { tone: "quiet", attrs: 'data-val="assessment"' }) : ""}
            </div>
            ${canSwitchSerialBatch(p, stats) ? serialControlsMarkup(p, true) : ""}
            <div class="monitor-progress" style="--progress:${pct / 100}">
                <div class="row justify">
                    <strong>已写 <span data-monitor-written>${format(stats.written)}</span> ${story ? "段" : "章"}${p.published_through ? ` · 🔒 已锁定已发前 ${format(p.published_through)} 章` : ""}</strong>
                    <span class="hint">累计 <span data-monitor-words>${format(stats.words)}</span> 字</span>
                </div>
                <div class="monitor-progress-bar progress-track" role="progressbar" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100" aria-label="写作进度">
                    <span class="progress-fill"></span>
                </div>
            </div>
        </section>
        <section class="monitor-wf-wrap">
            ${workflowGraphMarkup(p, stats)}
        </section>
        ${failed ? `<section class="monitor-banner is-warn" role="status">
            <div class="row justify monitor-actions">
                <strong>${escape(list(task.problems).find(row => !row.blocked)?.reason || task.message || "任务待处理")}</strong>
                ${button("查看异常日志", "open-logs", { tone: "compact quiet" })}
            </div>
        </section>` : ""}
        ${!busy && canResume && chapterWithCandidate && candidate ? `<details class="task-detail" data-details="monitor-candidate">
            <summary>未提交候选稿 · 第 ${format(chapterWithCandidate.number)} 章</summary>
            ${button("复制候选稿", "copy-length-candidate", { tone: "compact quiet" })}
            <p class="candidate-prose" data-length-candidate>${escape(candidate)}</p>
        </details>` : ""}
        ${!busy && canResume && rewriteOriginal && rewriteOriginal !== candidate ? `<details class="task-detail" data-details="monitor-original-candidate">
            <summary>篇幅调整前的候选稿</summary>
            ${button("复制原候选稿", "copy-length-candidate", { tone: "compact quiet" })}
            <p class="candidate-prose" data-length-candidate>${escape(rewriteOriginal)}</p>
        </details>` : ""}
        ${checkEnding && endingState === "needs_revision" && endingIssues.length ? `<section class="monitor-banner is-warn" role="status">
            <div class="row justify" style="align-items:flex-start;">
                <div style="flex:1;min-width:240px;">
                    <strong>完本终审发现 ${format(endingIssues.length)} 处待修硬伤</strong>
                    <div class="stack" style="gap:4px;margin-top:6px;">
                        ${endingIssues.map((item) => `<p class="hint" style="margin:0;line-height:1.55;">
                            <strong>${item.chapter ? `第 ${format(item.chapter)} 章` : "全书"}：</strong>${escape(item.reason || "")}
                        </p>`).join("")}
                    </div>
                </div>
                <div class="row" style="flex-shrink:0;">
                    ${endingFixableCount ? button(`一键局部修复这 ${format(endingFixableCount)} 处硬伤`, "fix-ending-hard", { tone: "primary compact", disabled: state.pending }) : ""}
                    ${button("查看终审报告", "workspace", { tone: "quiet compact", attrs: 'data-val="assessment"' })}
                </div>
            </div>
        </section>` : ""}
        ${checkEnding && endingState === "stale" ? monitorBanner(
            "终审报告已过期",
            "复核预计约 ¥0.5。",
            `<div class="row">${button("🔄 重新复核完本", "start", { tone: "primary compact", attrs: 'data-mode="manuscript_audit"', disabled: state.pending })}
                ${button("查看原终审报告", "workspace", { tone: "quiet compact", attrs: 'data-val="assessment"' })}</div>`) : ""}
        ${endingNotice ? monitorBanner(endingNotice, "",
            button("开始完本核对", "start", { tone: "primary compact", attrs: 'data-mode="manuscript_audit"', disabled: state.pending })) : ""}
        ${interrupted ? monitorBanner(
            "上次任务因程序关闭或重启中断", task?.message || "断点与前序章节已保存，可继续执行。",
            `<div class="row">${button("查看停机原因", "open-logs", { tone: "quiet compact" })}
                ${button("立即续跑", "resume", { tone: "primary compact", disabled: state.pending })}</div>`, "warn") : ""}
        ${showLegacyLock ? monitorBanner(
            `检测到 ${format(legacyStale)} 章${p.has_plan_audit === false ? "因总纲账本缺失而失配的" : "待复核的"}存量正文`,
            p.has_plan_audit === false ? "正文完好，可锁定基线或回滚历史快照。"
                : "锁定后将跳过旧稿复审。",
            button("锁定基线并解除阻塞", "freeze-legacy", { tone: "compact", disabled: state.pending })) : ""}
        ${submissionLightsMarkup(p)}
        ${completion?.body_complete ? readinessChecklistMarkup(p, readiness, busy || finalize) : ""}
        ${stageReview?.reason ? `<details class="task-detail" data-details="serial-stage-review">
            <summary>连载阶段检查 · 第 ${list(stageReview.chapters).map(format).join("、")} 章 · ${stageReview.status === "adjust" ? "已调整章纲" : stageReview.status === "observe" ? "待留意" : "已核对"}</summary>
            <p>${escape(stageReview.reason)}</p>
            ${list(stageReview.adjusted).length ? `<p class="hint">调整了第 ${list(stageReview.adjusted).map(format).join("、")} 章的章纲。</p>` : ""}
        </details>` : ""}
        ${volumeReview ? `<details class="task-detail" data-details="volume-progress-review" ${!volumeReview.stale && list(volumeReview.warnings).length ? "open" : ""}>
            <summary>卷末审读 · ${escape(volumeReview.title)}（第 ${format(volumeReview.start)}–${format(volumeReview.end)} 章）${volumeReview.stale ? " · 已失效" : ""}</summary>
            ${volumeReview.stale
                ? '<p class="hint">卷末审读已过期</p>'
                : `${readerDetailMarkup(volumeReview.retention)}<p class="hint">归档时的账本覆盖 ${format(volumeReview.covered)} 章，其中 ${format(volumeReview.tagged)} 章有剧情功能标签。</p>
                ${volumeReview.previous_overdue_count ? `<p class="hint">归档时另有 ${format(volumeReview.previous_overdue_count)} 条历史超期伏笔。</p>` : ""}
                ${list(volumeReview.warnings).map((warning) => `<p>${escape(warning)}</p>`).join("")
                    || (volumeReview.covered ? '<p class="hint">未发现异常</p>'
                        : '<p class="hint">本卷缺少可用的逐章验收记录，暂无法判断。</p>')}`}
        </details>` : ""}
        ${volumeHistory.length ? `<details class="task-detail" data-details="volume-review-history">
            <summary>历史卷末审读（${format(volumeHistory.length)} 卷）</summary>
            ${volumeHistory.map((report) => `<p><strong>${escape(report.title)} · 第 ${format(report.end)} 章归档</strong>
                · 覆盖 ${format(report.covered)} 章</p>${list(report.warnings).map((warning) => `<p>${escape(warning)}</p>`).join("")}`).join("")}
        </details>` : ""}

    </section>`;
}

function submissionLightsMarkup(p) {
    const lights = list(p.submission_lights);
    if (!lights.length) return "";
    const labels = {pass: "达标", fail: "待处理", pending: "待完善"};
    return `<section class="monitor-section"><h3 class="section-label">投稿就绪度</h3>
        <ul class="submission-lights">${lights.map(item => `<li>
            <strong>${escape(item.label)}</strong><span class="submission-lamp lamp-${escape(item.state)}">${escape(labels[item.state])}</span>
            <small>${escape(item.detail)}</small></li>`).join("")}</ul>
    </section>`;
}

function novelExportActions(p, stats, disabled) {
    if (!stats.written) return "";
    return `<div class="row monitor-actions export-actions">
        ${button("分章全书 Word (.docx)", "export-fanqie-docx", { tone: "compact", disabled })}
        ${button("分章全书 TXT", "export-reader", { tone: "compact quiet", disabled })}
        ${button("前 10 章 Word (.docx)", "export-fanqie-docx", { tone: "compact quiet", attrs: 'data-max-chapters="10"', disabled })}
        ${button("前 10 章 TXT", "export-reader", { tone: "compact quiet", attrs: 'data-max-chapters="10"', disabled })}
    </div>`;
}
function storyExportActions(p, stats, disabled) {
    if (!stats.written) return "";
    return `<div class="row monitor-actions export-actions">
        ${button("导出完整稿 TXT", "export-short", { tone: "compact", attrs: 'data-format="txt"', disabled })}
    </div>`;
}

function exportFanqieDocx(el) {
        void perform(async () => {
            const saved = await call("exportFanqieDocx", {...exportArgs(el), signing:el.dataset.signing==="true"});
            if (saved?.contents) {
                const bytes = Uint8Array.from(atob(saved.contents), c => c.charCodeAt(0));
                downloadFile(saved.name, new Blob([bytes], { type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document" }));
            }
            if (saved) showNotice(`分章 Word（.docx）已导出（共 ${format(saved.chapters || 0)} 章）。请按投稿页面要求选择格式。`);
        });
    }

function exportArgs(el) {
    const max = Number(el.dataset.maxChapters);
    return { pid: state.project.id, ...(max > 0 ? { max_chapters: max } : {}) };
}

function formalDeliveryMarkup(p, disabled) {
    const cp = currentCompletion(p);
    if (!cp?.body_complete || isStory(p)) return "";
    const delivery = cp.delivery || {};
    const ready = cp.readiness?.ready === true;
    const verified = ready && cp.delivery_verified === true;
    const checking = delivery.state === "verifying";
    const dirty = state.dirty || state.specDirty;
    const reasons = list(cp.readiness?.missing_reasons).filter(Boolean);
    const status = !ready ? "暂未就绪" : checking ? "核验中" : verified ? "已核验" : delivery.state === "error" ? "核验失败" : "可生成";
    const locked = disabled || dirty || checking || !ready;
    return `<section class="task-detail" data-formal-delivery>
        <h2 class="panel-heading">正式交付包 · ${escape(status)}</h2>
        ${!ready ? `<p class="hint">交付前还需完成 · ${escape(reasons.join("；") || "现稿审核")}</p>` : ""}
        ${dirty ? '<p class="hint">请先保存修改，再按现稿核验。</p>' : ""}
        ${delivery.state === "error" ? `<p class="issue">${escape(delivery.reason || "交付稿校验失败。")}</p>` : ""}
        <div class="row monitor-actions">
            ${button(verified ? "重新生成交付包" : "生成正式交付包","generate-delivery",{tone:"compact",disabled:locked})}
            ${verified || delivery.state === "error" ? button("复验交付包","verify-delivery",{tone:"compact quiet",disabled:locked}) : ""}
            ${verified ? button(browserMode() ? "下载已核验主稿" : "打开交付目录","open-delivery",{tone:"compact",disabled:locked}) : ""}
        </div>
        <p class="hint">仅保存到本机。${verified && delivery.path ? "主稿 · " + escape(delivery.path) : ""}</p>
    </section>`;
}

function handleFormalDelivery(method) {
    const p = state.project;
    if (!p || state.pending || inFlight()) return;
    if (state.dirty || state.specDirty) return showNotice("请先保存修改。", true);
    const cp = currentCompletion(p);
    if (!cp?.readiness?.ready || cp.delivery?.state === "verifying" || (method === "openDelivery" && !cp.delivery_verified)) {
        return showNotice("请先完成现稿审核和交付核验。",true);
    }
    const pid = p.id;
    return perform(async () => {
        let result;
        try {
            result = await call(method, {pid});
        } finally {
            if (state.project?.id === pid) {
                const fresh = await call("open", {pid});
                if (state.project?.id === pid && fresh.revision >= state.project.revision) {
                    state.job = null;
                    acceptCurrentProject(pid, fresh);
                }
            }
        }
        if (method === "openDelivery") {
            if (result?.contents) {
                const bytes = Uint8Array.from(atob(result.contents), c => c.charCodeAt(0));
                downloadFile(result.name, new Blob([bytes], {type:"application/octet-stream"}));
            }
            return showNotice(result?.contents ? "已下载核验通过的主稿。" : "已打开本地交付目录。");
        }
        if (result?.state !== "verified") throw new Error("交付包尚未核验通过。");
        showNotice(method === "export" ? "交付包已生成并核验。" : "交付包复验通过。");
    });
}

function projectExportsMarkup(p, stats) {
    const synopsis = p.fanqie_card?.blurb || p.launch?.pitch || p.bible?.premise || p.seed || "";
    if (isStory(p)) return `${submissionLightsMarkup(p)}<section class="monitor-section">
        ${synopsis ? `<h2 class="panel-heading">故事梗概</h2><p class="monitor-pitch">${escape(synopsis)}</p>` : ""}
        ${p.completion?.body_complete ? storyExportActions(p, stats, state.pending) : ""}
        ${fanqieCardMarkup(p, stats)}
    </section>`;
    const busy = inFlight();
    const disabled = state.pending || busy;
    return `${submissionLightsMarkup(p)}${formalDeliveryMarkup(p, disabled)}<section class="monitor-section">
        ${synopsis ? `<h2 class="panel-heading">作品简介</h2><p class="monitor-pitch">${escape(synopsis)}</p>` : ""}
        ${stats.written ? `<details class="golden-preview" data-details="cross-platform-tools">
            <summary>送审、导出与作品建书信息卡</summary>
            ${novelExportActions(p, stats, disabled)}
            ${fanqieCardMarkup(p, stats)}
        </details>
        <div class="row monitor-actions">
            ${button(p.published_through ? `已锁定 1–${format(p.published_through)} 章` : "锁定已发布章节",
                "mark-published-through", { tone: "compact quiet", disabled })}
            ${stats.duplicateTitles ? button("修复重复章名", "fix-duplicate-titles", { tone: "compact quiet", disabled }) : ""}
        </div>
            ${state.publishLockOpen && !busy && stats.written > 0 ? `<form class="publish-lock-bar" data-form="save-published-lock">
                <span class="hint">将前</span>
                <input type="number" name="pub-upto" required min="0" max="${stats.written}" value="${escape(String(p.published_through || stats.written))}" aria-label="截止发布章号">
                <span class="hint">章设为只读（填 0 解锁）</span>
                <div class="row" style="margin-left:auto;gap:6px;">
                    <button type="submit" class="button compact primary" ${state.pending ? "disabled" : ""}>保存锁定</button>
                    ${p.published_through ? button("解除全部锁定", "unlock-published-all", { tone: "compact quiet", disabled: state.pending }) : ""}
                    ${button("收起", "close-published-lock", { tone: "compact quiet" })}
                </div>
            </form>` : ""}
        ` : ""}
    </section>`;
}

function openModelPicker(target, discovery, manual = false) {
    const catalog = [...list(discovery.catalog)];
    const selected = new Set(discovery.enabled_models ?? catalog.filter(m => m.already_added).map(m => m.id));
    const remote = new Set(catalog.map(m => m.id));
    // A partial catalog must not silently drop previously enabled or manually added IDs.
    for (const id of selected) {
        if (!remote.has(id)) catalog.push({id, already_added:true, missing:true, likely_chat:true});
    }
    state.modelDiscovery = {target, catalog, selected, manual, initialCount:selected.size, query:"", onlyChat:true};
}

function pickerLabel(disc) {
    return `${disc.target === "__new__" ? "填入已选模型" : "确认保留"}（${format(disc.selected.size)}）`;
}

function pickerDisabled(disc) {
    return state.pending || (!disc.selected.size && !disc.initialCount);
}

function visibleModels(disc) {
    const q = String(disc.query || "").trim().toLowerCase();
    return list(disc.catalog).filter(item =>
        (disc.onlyChat === false || item.likely_chat) &&
        (!q || item.id.toLowerCase().includes(q) || (item.name && item.name.toLowerCase().includes(q))));
}

function renderDiscoveryPanel(targetId) {
    const disc = state.modelDiscovery;
    if (!disc || disc.target !== targetId || !list(disc.catalog).length) return "";
    const filtered = new Set(visibleModels(disc));
    const selected = disc.selected;
    return `<div class="proposal-card" data-discovery-panel="${escape(targetId)}" style="margin-top:8px;padding:12px;border:1px solid var(--ring);">
        <div class="row justify" style="flex-wrap:wrap;gap:8px;">
            <div>
                <strong>勾选要保留的模型</strong>
                ${disc.initialCount ? '<p class="hint">确认后将移除未勾选的模型及其角色和备用路由。</p>' : ""}
            </div>
            <div class="row" style="gap:6px;">
                ${button(pickerLabel(disc), "apply-discovered-models", { tone: "compact primary", attrs: `data-target="${escape(targetId)}"`, disabled: pickerDisabled(disc) })}
                ${button("收起", "close-discovered-models", { tone: "compact quiet" })}
            </div>
        </div>
        <div class="row" style="gap:8px;margin:8px 0;flex-wrap:wrap;">
            <input type="search" name="discovery-search" data-discovery-search="${escape(targetId)}" value="${escape(disc.query || "")}"
                placeholder="搜索模型" style="flex:1;min-width:200px;padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--surface);color:var(--ink);">
            <label class="checkbox" style="margin:0;"><input type="checkbox" data-discovery-only-chat="${escape(targetId)}" ${disc.onlyChat !== false ? "checked" : ""}>仅显示文本对话模型</label>
            ${button("全选可见项", "discovery-select-visible", { tone: "compact quiet", attrs: `data-target="${escape(targetId)}"` })}
            ${button("清空勾选", "discovery-clear-selected", { tone: "compact quiet", attrs: `data-target="${escape(targetId)}"` })}
        </div>
        <div style="max-height:230px;overflow:auto;display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:6px;padding:4px 2px;">
            ${disc.catalog.map((item) => {
                const checked = selected.has(item.id);
                return `<label class="row" data-discovery-row data-model-id="${escape(item.id)}" ${filtered.has(item) ? "" : "hidden"}
                    style="gap:6px;padding:5px 8px;border:1px solid ${checked ? "var(--ring)" : "var(--line)"};border-radius:6px;cursor:pointer;background:${checked ? "var(--accent-soft)" : "var(--surface)"};">
                    <input type="checkbox" data-discovery-check="${escape(targetId)}" value="${escape(item.id)}" ${checked ? "checked" : ""}>
                    <code style="font-size:12px;word-break:break-all;flex:1;">${escape(item.id)}</code>
                    ${item.missing ? '<span class="hint">本次未返回</span>' : item.already_added ? '<span class="fc-badge is-ok" style="font-size:10px;">已启用</span>' : !item.likely_chat ? '<span class="fc-badge is-warn" style="font-size:10px;">非对话</span>' : ""}
                </label>`;
            }).join("")}
            <p class="hint" data-discovery-empty ${filtered.size ? "hidden" : ""}>没有匹配的模型</p>
        </div>
    </div>`;
}

function modelsHubMarkup() {
    const hub = state.hub || { providers: [], routes: {}, fallback_pool: [] };
    const providers = list(hub.providers);
    const active = providers.find((p) => p.id === state.selectedProvider) || providers[0];
    const routes = hub.routes || {};
    const gap = missingRoleConnection();
    const poolStr = list(hub.fallback_pool).map((x) => (x.provider ? `${x.provider}:${x.model}` : x.model)).join(", ");
    const roleDefs = [
        ["plan", "对话、立项与大纲"],
        ["write", "正文写作与修订"],
        ["utility", "单章质检与精简"],
        ["review", "独立审读"],
    ];
    const cooldowns = list(hub.cooldowns);
    const allProviderModels = [...new Set([
        ...state.models,
        ...providers.filter((p) => p.configured).flatMap((p) => list(p.models)),
    ])];

    return `<section class="models-hub" aria-label="模型中心">
        <header class="hub-header">
            <div>
                ${cooldowns.length ? `<p class="hint">限流冷却中 · ${cooldowns.map((c) => `${escape(c.model)}（${formatCooldown(c.remaining_seconds)}）`).join(" · ")}</p>` : ""}
                <h1>模型中心</h1><p class="hint">在线 AI 会将相关稿件发往所选服务商，费用自理。请使用可信接口，审校后按要求声明 AI 使用情况。</p>
                ${gap ? `<p class="issue">${escape(gap.role)} · ${escape(gap.label)} 未连接。请连接服务商或调整角色路由。</p>` : ""}
            </div>
            <div class="row">
                ${cooldowns.length ? button(`恢复限流模型（${cooldowns.length}）`, "clear-cooldowns", { tone: "quiet", disabled: state.pending }) : ""}
                ${button("运行诊断", "open-diagnostics", { tone: "quiet" })}
                ${button(state.project ? "← 返回作品" : "← 返回新建页", "close-models", { tone: "quiet" })}
            </div>
        </header>

        <div class="hub-grid">
            <aside class="provider-list" aria-label="模型供应商列表">
                ${providers.map((p) => `<button type="button" class="provider-item ${p.id === active?.id ? "is-selected" : ""}"
                    data-action="select-provider" data-provider="${escape(p.id)}">
                    <div class="row justify">
                        <strong><span class="prov-dot ${p.configured ? "is-on" : ""}"></span>${escape(p.name)}</strong>
                        <span class="hint">${format(list(p.models).length)} 个模型</span>
                    </div>
                </button>`).join("")}
                <details class="task-detail" data-details="add-custom-provider" ${state.modelDiscovery?.target === "__new__" ? "open" : ""} style="margin-top:8px;">
                    <summary>+ 添加自定义服务商 / 中转站</summary>
                    <form class="stack" data-form="add-provider" style="margin-top:8px;">
                        ${input("服务商名称", "new-provider-name", "", { attrs: "maxlength=60 required", placeholder: "例如 我的中转站 / 本地服务" })}
                        ${input("接口地址", "new-provider-url", "", { attrs: "maxlength=300 required", placeholder: "https://api.example.com/v1" })}
                        <label class="field"><span>接口密钥</span>
                            <div class="row" style="gap:6px;">
                                <input type="password" name="new-provider-key" value="" autocomplete="new-password" maxlength="4000" style="flex:1;" placeholder="粘贴 API Key（本地免密服务可留空）">
                                ${button("👁", "toggle-key-visibility", { tone: "compact quiet", attrs: 'data-target="new-provider-key" title="显示或隐藏密钥"' })}
                            </div>
                        </label>
                        <div class="row" style="gap:6px;flex-wrap:wrap;">
                            ${button("🔍 在线获取模型并勾选", "discover-provider-models", { tone: "compact", attrs: 'data-provider="__new__"', disabled: state.pending })}
                        </div>
                        ${renderDiscoveryPanel("__new__")}
                        ${input("初始启用模型（逗号分隔）", "new-provider-models", "", { attrs: "maxlength=1200", placeholder: "输入模型 ID" })}
                        <button type="submit" class="button primary compact" ${state.pending ? "disabled" : ""}>添加并保存</button>
                    </form>
                </details>
            </aside>

            <section class="provider-detail">
                ${active ? `<form class="stack" data-form="save-provider" data-provider="${escape(active.id)}">
                    <div class="row justify">
                        <div>
                            <h2>${escape(active.name)}</h2>
                            ${active.synced_at ? `<span class="hint">上次刷新 ${escape(active.synced_at.replace("T", " ").replace("Z", ""))}</span>` : ""}
                        </div>
                        <div class="row">
                            <span class="connection ${active.configured ? "connected" : ""}">${active.configured ? "已连接" : "未连接"}</span>
                            ${!active.key_optional && active.configured ? button("断开连接", "disconnect-provider", { tone: "compact quiet", attrs: `data-provider="${escape(active.id)}"`, disabled: state.pending }) : ""}
                        </div>
                    </div>
                    ${input("接口地址", "provider-base-url", active.base_url || active.default_base_url, {
                        wide: true, attrs: "maxlength=300 required", placeholder: active.default_base_url,
                    })}
                    ${active.key_optional ? '<p class="hint">无需密钥</p>' : `<div class="stack" style="gap:6px;">
                        <label class="field wide"><span>接口密钥（${active.configured ? "✅ 已存密钥" : "尚未配置"}）</span>
                            <div class="row" style="gap:8px;">
                                <input type="password" name="provider-key" value="" autocomplete="new-password" maxlength="4000" style="flex:1;"
                                    placeholder="${active.configured ? "留空沿用原密钥" : "输入 API Key"}">
                                ${button("👁", "toggle-key-visibility", { tone: "quiet", attrs: 'data-target="provider-key" title="显示或隐藏密钥"' })}
                            </div>
                        </label>
                    </div>`}
                    ${input("置顶常用模型 ID（选填，逗号分隔）", "provider-custom-models", list(active.custom_models).join(", "), {
                        wide: true, attrs: "maxlength=600", placeholder: "例如 gemini-4-neon, deepseek-chat",
                    })}
                    <div class="row" style="flex-wrap:wrap;gap:8px;">
                        ${button("保存并测试连接", "test-provider", { tone: "primary", attrs: `data-provider="${escape(active.id)}"`, disabled: state.pending })}
                        ${button("🔍 在线勾选模型", "discover-provider-models", { attrs: `data-provider="${escape(active.id)}"`, disabled: state.pending })}
                        <button type="submit" class="button quiet" ${state.pending ? "disabled" : ""}>仅保存</button>
                        ${active.custom ? button("删除此服务商", "delete-provider", { tone: "quiet danger-text", attrs: `data-provider="${escape(active.id)}"`, disabled: state.pending }) : ""}
                    </div>
                    ${state.providerFeedback?.provider === active.id ? `<div class="log-card is-${state.providerFeedback.tone === "ok" ? "ok" : state.providerFeedback.tone === "bad" ? "bad" : "warn"}" role="status" style="margin-top:4px;">
                        <strong>${escape(state.providerFeedback.text)}</strong>
                    </div>` : ""}
                    ${renderDiscoveryPanel(active.id)}
                </form>
                <div class="provider-models-box">
                    <div class="row justify">
                        <span class="section-label">已启用模型（${format(list(active.models).length)} 个）</span>
                    </div>
                    <div class="model-chips">
                        ${list(active.models).slice(0, 60).map((m) => `<span class="model-chip" style="display:inline-flex;align-items:center;gap:4px;">
                            <button type="button" class="model-chip-action" data-action="add-to-pool" data-entry="${escape(`${active.id}:${m}`)}" title="点击加入备用模型顺序">${escape(m)}</button>
                            <button type="button" class="model-chip-action" data-action="test-single-model" data-provider="${escape(active.id)}" data-model="${escape(m)}" title="单独测试此模型连通性">⚡</button>
                            <button type="button" class="model-chip-action" data-action="remove-provider-model" data-provider="${escape(active.id)}" data-model="${escape(m)}" title="移除此模型">×</button>
                        </span>`).join("") || '<span class="hint">暂无启用模型</span>'}
                        ${list(active.models).length > 60 ? `<span class="hint">…共 ${format(list(active.models).length)} 个模型</span>` : ""}
                    </div>
                </div>` : '<p class="hint">暂无可用服务商。</p>'}
            </section>
        </div>

        <section class="hub-routes">
            <details class="hub-routes-details" open>
                <summary>按环节分配模型与备用顺序</summary>
                <form class="stack" data-form="save-role-routes">
                    <div class="row justify">
                        <button type="submit" class="button primary" ${state.pending ? "disabled" : ""}>保存分配方案</button>
                    </div>
                    <div class="route-grid">
                        ${roleDefs.map(([role, title]) => {
                            const rcfg = routes[role] || { provider: "", model: "", thinking: role === "plan" || role === "review" };
                            const activeProviders = providers.filter((p) => p.configured || rcfg.provider === p.id);
                            const provObj = providers.find((p) => p.id === rcfg.provider && p.configured);
                            const poolModels = provObj ? list(provObj.models) : allProviderModels;
                            const opts = [...new Set([...(rcfg.model ? [rcfg.model] : []), ...poolModels])];
                            return `<div class="route-row" data-role-row="${role}">
                                <div class="route-info"><strong>${title}</strong></div>
                                <select name="route-${role}-provider" data-route-provider="${role}" aria-label="${title}服务商">
                                    <option value="">自动选择服务商</option>
                                     ${activeProviders.map((p) => `<option value="${escape(p.id)}" ${rcfg.provider === p.id ? "selected" : ""}>${escape(p.name)}${p.configured ? "" : "（已断开）"}</option>`).join("")}
                                </select>
                                <select name="route-${role}-model" data-route-model="${role}" aria-label="${title}模型">
                                    <option value="">自动选择模型</option>
                                    ${opts.map((m) => `<option value="${escape(m)}" ${rcfg.model === m ? "selected" : ""}>${escape(m)}</option>`).join("")}
                                </select>
                            </div>`;
                        }).join("")}
                    </div>
                    ${input("备用模型顺序", "hub-fallback-pool", poolStr, {
                        wide: true, attrs: "maxlength=600",
                        placeholder: "例如 gemini:gemini-3.8-flash, openai:gpt-4o",
                    })}
                </form>
            </details>
            ${state.settings.settings_warning ? `<form class="stack" data-form="repair-model-settings">
                <p class="issue" role="alert">${escape(state.settings.settings_warning)}</p>
                <div class="row"><button type="submit" class="button compact" ${state.pending ? "disabled" : ""}>恢复默认模型设置</button></div>
            </form>` : ""}
        </section>
    </section>`;
}

function projectMarkup() {
    const p = state.project;
    const stats = projectInfo(p);
    const chapter = chapterOf();
    const hasChapters = allChapters(p).length > 0;
    const tabItems = [
        ["monitor", "生产监控台"],
        ...(hasChapters ? [["body", "正文阅览"], ["outline", "章纲"]] : state.editor === "body" ? [["body", "正文阅览"]] : []),
        ["master", "总纲"],
        ["spec", "作品规格"],
    ];
    const tabs = tabItems.map(([mode, label]) => tab(label, "editor", mode, mode === state.editor)).join("");
    let content;
    const monitoring = state.editor === "monitor" || (!hasChapters && state.editor === "outline");
    if (monitoring) {
        content = monitorDashboardMarkup(p, stats);
    } else if (state.editor === "spec") {
        content = `<div class="stack">${specForm(state.projectSpec, true)}<div class="stack" data-wf-delivery tabindex="-1">
            ${projectExportsMarkup(p, stats)}</div></div>`;
    } else if (state.editor === "master") {
        content = outlineOverview(p);
    } else if (state.editor === "edit" || state.editor === "replace") {
        content = `<section class="stack" aria-label="${state.editor === "edit" ? "AI 改稿" : "全书批量替换"}">
            <div>${button("返回工作台", "close-book-tool", {tone:"quiet compact"})}</div>
            ${state.editor === "edit" ? bookEditMarkup() : batchReplaceMarkup()}
            ${versionHistoryMarkup(p)}
        </section>`;
    } else if (chapter && state.text) {
        const field = state.editor === "outline" ? "outline" : "body";
        const label = field === "body" ? "正文" : "章纲";
        const body = field === "body";
        const reading = body && state.reader.reading;
        const locked = chapter.status === "final" || chapter.publication?.state === "published";
        const chapters = allChapters(p);
        const index = chapters.findIndex(row => row.uid === chapter.uid);
        const chapterTurn = (label, row) => button(label, "chapter", {
            tone:"compact quiet", disabled:!row, attrs: `data-uid="${escape(row?.uid || "")}"`,
        });
        content = `<form class="manuscript" data-form="save-chapter" data-reader-size="${state.reader.size}">
            <div class="manuscript-head">
                <span class="chapter-number">第 ${chapter.number} 章</span>
                <input name="chapter-title" aria-label="章节标题" value="${escape(state.text.title)}" placeholder="章节标题" maxlength="120" ${reading || locked ? "readonly" : ""}>
                ${body ? `<div class="reader-tools">
                    ${button("全书批量替换", "open-replace", {tone:"compact quiet", attrs:'title="本地替换，不消耗 Token"'})}
                    ${button("AI 改稿", "open-book-editor", {tone:"compact", attrs:'data-edit-target="body"'})}
                    ${button(reading ? "编辑" : "阅读","reader-mode",{tone:"compact quiet"})}
                    ${button(state.immersive ? "退出沉浸" : "沉浸阅读","immersive",{tone:"compact quiet", attrs:'data-immersive-btn'})}
                    ${button(state.reader.focus ? "退出专注" : "专注","reader-focus",{tone:"compact quiet", attrs: 'data-focus-btn'})}
                    <select class="reader-size" aria-label="正文字号" data-reader-font>
                        ${[[16,"小字"],[18,"中字"],[21,"大字"]].map(([size,text]) => `<option value="${size}" ${size===state.reader.size ? "selected" : ""}>${text}</option>`).join("")}
                    </select>
                </div>` : ""}
            </div>
            ${reading && body
                ? `<article class="reader-sheet" aria-label="${label}">${escape(state.text[field] || "").split(/\n+/)
                    .map((line) => line.trim()).filter(Boolean)
                    .map((line) => `<p>${line}</p>`).join("")}</article>
                   <textarea name="chapter-content" hidden aria-hidden="true">${escape(state.text[field])}</textarea>`
                : `<textarea name="chapter-content" aria-label="${label}" ${locked ? "readonly" : ""} placeholder="${field === "body" ? "这章正文还没写。" : "这章还没有章纲。"}">${escape(state.text[field])}</textarea>`}
            <div class="manuscript-foot row justify">
                <span id="manuscript-state">${locked ? "已锁定" : state.dirty ? "未保存（Ctrl+S 保存）" : escape(statusOf(chapter))}</span>
                <div class="row reader-paging">
                    ${chapterTurn("上一章",chapters[index-1])}${chapterTurn("下一章",chapters[index+1])}
                    <button id="save-chapter" type="submit" class="button compact primary" ${!locked && state.dirty && !state.pending ? "" : "disabled"} ${reading || locked ? "hidden" : ""}>保存修改</button>
                </div>
            </div>
        </form>`;
    } else {
        content = `<section class="empty-manuscript"><h2>还没有章节</h2>
            <div class="form-actions">
                ${button("前往生产监控台", "editor", { tone: "primary", attrs: 'data-val="monitor"' })}
            </div>
        </section>`;
    }
    return `<div class="project"><header class="project-head"><div class="row justify"><h1 class="project-title">${escape(labelForBook(p))}</h1>
        ${state.editor !== "edit" && p.edit_revision?.status === "pending" && p.edit_revision.review_before_commit
            ? button(p.edit_revision.review ? "待确认修订 · 查看对照" : "AI 改稿 · 查看修订进度", "open-book-editor", {tone:"compact primary"})
            : state.editor !== "edit" && state.bookEdit.draft?.plan?.can_apply && !state.bookEdit.draft.applied_to
                && !planIsStale(state.bookEdit.draft)
                ? button("待确认修订 · 查看方案", "open-book-editor", {tone:"compact"}) : ""}</div>
        ${monitoring ? "" : `<p class="hint">已写 <span data-monitor-written>${format(stats.written)}</span> ${isStory(p) ? "段" : "章"} · 累计 <span data-monitor-words>${format(stats.words)}</span> 字</p>`}
        ${p.edit_revision?.source_id ? button("查看原稿","open-source-book",{tone:"link",attrs:`data-pid="${escape(p.edit_revision.source_id)}"`}) : ""}
    </header>
    <nav class="tabs section-tabs" role="tablist" aria-label="编辑区域">${tabs}</nav>${content}</div>`;
}

function taskOf() {
    return state.job?.task || null;
}

function phaseOf() {
    const task = taskOf() || {};
    const raw = state.job?.phase || task.phase || task.chapter_step;
    if (!raw) return {};
    if (typeof raw === "string") return { step: raw, chapter: task.chapter, message: task.message };
    return raw;
}

function inFlight() {
    return ["running", "finalizing", "stopping", "starting", "pausing"].includes(taskOf()?.state);
}

function taskActivity(task) {
    if (!task) return "";
    const phases = { starting: "启动任务", step_started: "执行步骤", model_connecting: "连接模型",
        model_headers: "等待模型输出", model_streaming: "接收模型输出", model_response: "已收到模型响应",
        model_failed: "模型请求失败", checkpoint_saved: "已保存断点", finalizing: "核对结果并保存最终状态" };
    const time = Date.parse(task.heartbeat_at);
    const activity = task.state === "finalizing" ? phases.finalizing : phases[task.activity_phase];
    return [activity || task.message, Number.isFinite(time) ? "最近活动 " + new Date(time).toLocaleTimeString("zh-CN") : ""]
        .filter(Boolean).join(" · ");
}

function hardStopHint(info, fallback = "任务已停止，请先核对停机原因。") {
    if (!info) return "";
    switch (info.code) {
        case "budget_limit": return "旧版任务因费用设置暂停，请核对服务商计费后继续。";
        case "request_limit": return "旧版任务因请求次数达到上限而暂停，请核对服务商计费后继续。";
        case "long_rate_limit": return "模型长时间限流，请等限流解除或更换模型。";
        case "provider_config_error": return "请先在模型中心检查服务商、密钥和模型配置。";
        case "model_access_denied": return "HTTP 403，当前账号无权调用该模型。请在模型中心更换模型，或将它从备用顺序移除。";
        case "user_stopped": return "任务已按要求暂停。";
        case "transient_network":
        case "interrupted":
            return info.retryable === true && info.requires_user_action === false ? "" : fallback;
        default: return fallback;
    }
}

// Bind commands to the same snapshot the author saw, including while the editor is dirty.
function taskVersion(task) {
    return { action: task.action, project_revision: state.job?.project_revision ?? state.project.revision };
}

function recoveryOptions(task, { switching = false } = {}) {
    if (!state.project || !task?.id || !task.action || !blocksResume() || (switching && task.finalization_pending)) return null;
    const options = taskVersion(task);
    const hint = hardStopHint(task.error_info);
    if (hint && task.error_info.code !== "user_stopped") {
        if (!window.confirm(hint + " 确认已处理并继续？后续模型请求可能产生费用。")) return null;
        options.confirm_hard_stop = true;
    }
    return options;
}

function blocksResume() {
    const task = taskOf();
    if (!task || inFlight() || task.state === "done") return false;
    if (task.finalization_pending) return true;
    if (task.action === "trial_20k") return false;
    const allowed = task.resume_available ?? task.can_resume ?? state.job?.resume_available;
    if (typeof allowed === "boolean") return allowed;
    return Boolean(task) && !inFlight() && (
        list(task.remaining).length > 0
        || ["paused", "interrupted", "error", "failed", "stopped", "waiting"].includes(task.state)
    );
}

function phaseClass(raw) {
    const step = String(raw || "").toLowerCase();
    if (/deliver|export|package/.test(step)) return "delivery";
    if (/submission|opening_check/.test(step)) return "submission";
    if (/stage_review/.test(step)) return "stage_review";
    if (/compress|split/.test(step)) return "compress";
    if (/ending|final|book_audit|manuscript_audit/.test(step)) return "ending";
    if (/master|plan_audit|shelf_(re)?plan|structur|volume|spec/.test(step)) return "plan";
    if (/outline|chapter_plan/.test(step)) return "outline";
    if (/repair|revis/.test(step)) return "repair";
    if (/commit|save_official|publish/.test(step)) return "commit";
    if (/audit|verify|recheck|review/.test(step)) return "audit";
    if (/draft|write|body|generate/.test(step)) return "draft";
    return "";
}

function phaseState() {
    const phase = phaseOf();
    const task = taskOf();
    if (["error", "failed", "interrupted"].includes(task?.state) || ["error", "failed", "blocked", "stale"].includes(phase.state)) return "error";
    if (["stopped", "paused", "waiting"].includes(task?.state) || ["paused", "waiting"].includes(phase.state)) return "warning";
    return inFlight() ? "working" : "pending";
}

function issueEntry(issue) {
    if (typeof issue === "string") return `<div class="issue">${escape(issue)}</div>`;
    if (!issue) return "";
    const category = categoryNames[issue.category] || issue.label || "问题";
    const block = issue.severity === "blocking" || issue.status === "blocking";
    let summary = issue.reason || issue.message || issue.description || issue.text;
    if (issue.kind === "para" && summary === "不同章节重复出现这段文字，请核对是否为有意引用。") {
        const current = Number(issue.chapter);
        const others = [...new Set(list(issue.chapters).map(Number))]
            .filter(number => Number.isSafeInteger(number) && number > 0 && number !== current)
            .sort((a, b) => a - b);
        if (current > 0 && others.length) summary = `与第 ${others.join("、")} 章重复出现这段文字，请核对是否为有意引用。`;
    }
    return `<article class="issue ${block ? "blocking" : ""}">
        <strong>${block ? "阻断 · " : ""}${escape(category)}</strong>
        ${escape(summary || (issue.quote ? "" : "未提供说明"))}
        ${issue.reader_effect ? `<p>读者感受 · ${escape(issue.reader_effect)}</p>` : ""}
        ${issue.quote ? `<blockquote>${escape(issue.quote)}</blockquote>` : ""}
    </article>`;
}

function endingAuditMarkup(project) {
    const result = project?.ending_audit;
    if (!result?.report) return "";
    const status = endingStatusLabel(project);
    const canRevise = currentCompletion(project)?.ending_state === "needs_revision";
    const checks = [
        ["main_conflict", "主线冲突"], ["core_promises", "核心承诺"],
        ["relationships", "人物关系"], ["loose_ends", "伏笔收束"],
    ].filter(([key]) => typeof result.checks?.[key] === "boolean");
    return `<details class="task-detail ending-report" data-details="ending-audit" open>
        <summary>最近一次完本核对 · ${escape(status)}</summary>
        ${canRevise ? button("AI 改稿 · 用这份报告拟修订方案","open-book-editor",{tone:"compact",attrs:'data-audit-scope="ending"'}) : ""}
        <p>${escape(result.report)}</p>
        ${checks.length ? `<ul class="ending-checks">${checks.map(([key, label]) =>
            `<li>${label} · ${result.checks[key] ? "已核对" : "待处理"}</li>`).join("")}</ul>` : ""}
        ${list(result.issues).map((issue) => issueEntry({ ...issue, label: "第 " + issue.chapter + " 章 · 待处理" })).join("")}
        ${list(result.promise_results).filter((promise) => promise.status === "fulfilled" && promise.quote)
            .map((promise) => issueEntry({ label: "第 " + promise.chapter + " 章 · 兑现证据", quote: promise.quote })).join("")}
    </details>`;
}

function verifiedReceipts(project) {
    const stale = new Set(list(project.stale_audits));
    return allChapters(project).filter(c => c.plot_audit?.passed && !stale.has(c.number));
}

const dropTypeLabel = key => ({poison:"毒点", cost:"主角受损", pacifier:"憋气", confusion:"难以理解", slow:"节奏慢", logic:"逻辑", cringe:"说教", other:"其他"})[key] || "其他";
const skimKindLabel = key => ({dragging:"拖沓", filler:"冗余", lecture:"说教", repeat:"重复", recap:"回顾"})[key] || "其他";
const fixActionLabel = key => ({cut:"删减", merge:"合并", move_up:"提前", amplify:"加重", rehook:"换钩子", rewrite:"重写", reorder:"调序"})[key] || "修改";
const uidOfChapter = number => allChapters(state.project).find(c => c.number === number)?.uid || "";

function reviewStatus(report, scope) {
    if (report?.historical) return "上次评估 · 待更新";
    if (state.project?.review_passes?.[scope] === true) return "正文达标";
    return report?.status === "needs_revision" ? "正文待修订" : "正文待核实";
}

function historyMarkupForReview(project, scope) {
    const old = project.assessment_history?.[scope];
    if (!old?.report) return "";
    return `<details class="task-detail" data-details="${scope}-history"><summary>历史报告 · 已过期</summary>
        <p class="hint">稿件、材料或量表已更新。请重新评估现稿。</p>
        ${Number.isFinite(old.score) ? `<p>历史评分 ${scoreFormat.format(old.score)} / 100</p>` : ""}
        <p>${escape(old.report)}</p></details>`;
}

function materialMarkup(report) {
    const coverage = report?.coverage_note ? `<p class="hint">${escape(report.coverage_note)}</p>` : "";
    if (!report?.material_status) return coverage;
    const status = {missing:"缺材料", available:"评审资料已提供", needs_revision:"材料待修改", needs_verification:"材料待核实", ready:"申签材料已核对"}[report.material_status] || "材料待核实";
    const gaps = list(report.material_gaps);
    return coverage + `<p class="hint"><strong>${status}</strong>${gaps.map(gap => ` · ${escape(gap)}`).join("")}</p>
        ${report.applicability?.has_outline === false && !gaps.some(gap => String(gap).includes("总纲")) ? '<p class="hint">未提供总纲，按正文中已出现的承诺核对。</p>' : ""}
        ${report.blurb_suggestion ? `<details class="task-detail"><summary>简介草案 · 待作者确认</summary><p>${escape(report.blurb_suggestion)}</p></details>` : ""}`;
}

const reviewFields = {
    opening: "opening_review", opening3: "opening_review_three", opening10: "opening_review_ten",
    ending: "ending_audit", health: "submission_preflight", submission: "submission_review",
    full_submission: "full_submission_review", macro_submission: "macro_submission_review",
    short_story: "short_story_review", signing: "signing_review", debut: "debut_review",
};

function reportFor(project, scope) {
    return project?.[reviewFields[scope]];
}

function readerDetailMarkup(r, unit = "章", original = row => row?.quote_verified === true) {
    const read = r?.read_on;
    if (!read) return "";
    const quote = text => text ? `<blockquote>${escape(text)}</blockquote>` : "";
    const where = row => [row?.chapter && `第 ${format(row.chapter)} ${unit}`, row?.quote_ref].filter(Boolean).join(" · ");
    return `<div class="reader-detail">
        <p>追读意愿 · ${Number.isFinite(read.score) && !r.score_unverified && read.detail_verified !== false ? format(read.score) + " / 100" : "待核实"}</p>
        ${list(r.verification_gaps).length ? `<p class="hint">待核实 · ${escape(r.verification_gaps.join("、"))}</p>` : ""}
        <p>${escape(read.reader_voice || "")} ${escape(where(read))}</p>${original(read) ? quote(read.quote) : ""}
        ${read.detail_verified === false ? '<p class="hint">追读理由或兑现拆解缺少完整证据。</p>' : ""}
        ${[["翻页期待",read.hook],["已得回报",read.reward],["兑现落差",read.gap]].filter(([,v])=>v).map(([k,v])=>`<p>${k} · ${escape(v)}</p>`).join("")}
        <p>跳读风险 · ${escape(!r.skim_unverified && ({none:"无",mild:"低",moderate:"中",strong:"高"})[r.skim?.urge] || "待核实")}${Number.isFinite(r.skim?.score) ? " · " + format(r.skim.score) + " / 100" : ""}</p>
        ${list(r.skim?.spots).filter(original).map(s=>`<p>${escape(where(s))} ${s.end_ref ? "至 " + escape(s.end_ref) : ""} · ${escape(s.why)}</p>${quote(s.quote)}${s.end_quote !== s.quote && original({...s,quote:s.end_quote}) ? quote(s.end_quote) : ""}<p>精简时保留 · ${escape(s.keep || "待核实")}</p>`).join("")}
        ${list(r.fixes).filter(original).slice(0,2).map(f=>`<p>改法 · ${escape(where(f))} · ${escape(f.detail)}</p>${quote(f.quote)}<p>${escape(f.expected_gain || "")}</p>`).join("")}
    </div>`;
}

function retentionMarkup(r, scope) {
    if (!r || !r.read_on) return "";
    const auditScope = scope === "full_book" ? "full_submission" : scope;
    const report = reportFor(state.project, auditScope);
    const unit = scope === "short_story" ? "段" : "章";
    const original = row => row?.quote_verified !== false && row?.quote && allChapters(state.project).some(ch => ch.number === row.chapter && ch.body?.includes(row.quote));
    const chapterLink = row => button(`第 ${format(row.chapter)} ${unit}`, "chapter", {
        tone:"link", attrs:`data-uid="${escape(uidOfChapter(row.chapter))}"`});
    const drops = list(r.drop_reasons), spots = list(r.skim?.spots), fixes = list(r.fixes);
    const drop = drops.find(original), spot = spots.find(original);
    const fixIndex = fixes.findIndex(row => selectableFinding(row) && original(row) && row.detail);
    const issues = list(report?.issues);
    const issueIndex = issues.findIndex(row => !row.issue_id && selectableFinding(row) && (original(row) || chapterEndFinding(row)) && row.fix);
    const fix = fixIndex >= 0 ? fixes[fixIndex] : issueIndex >= 0 ? issues[issueIndex] : null;
    const read = r.read_on.detail_verified !== false && !r.score_unverified && Number.isFinite(r.read_on.score)
        ? {continue:"愿意翻页", hesitate:"翻页犹豫", stop:"想划走"}[r.read_on.verdict] : "";
    const windows = list(report?.window_ranges);
    const curve = list(r.curve);
    const urge = {none:"未报出想跳读的位置", mild:"偶尔想跳读", moderate:"有些段落想跳读", strong:"强烈想跳读"}[r.skim?.urge];
    return `<section class="retention-panel" aria-label="模拟读者判断">
        ${readerDetailMarkup(r, unit, original)}
        <p><strong>会不会翻页</strong> · ${escape(read || "待核实")}</p>
        <p><strong>哪里想划走</strong> · ${drop ? `${chapterLink(drop)} ${escape(drop.reason)}` : "尚无可定位的原文"}</p>
        ${drop ? `<blockquote>${escape(drop.quote)}</blockquote>` : r.stop_unverified ? '<p class="hint">弃读判断缺少可核对的原文原因。</p>' : ""}
        <p><strong>哪里想跳读</strong> · ${spot ? `${chapterLink(spot)} ${escape(spot.why)}` : escape(r.skim_unverified || !urge ? "待核实" : urge)}</p>

        <p><strong>先改一处</strong> · ${fix ? `${chapterLink(fix)} ${fix.action ? escape(fixActionLabel(fix.action))+" · " : ""}${escape(fix.detail || fix.fix)}` : "暂无有原文依据的改法"}</p>
        ${fix ? `${fix.quote ? `<blockquote>${escape(fix.quote)}</blockquote>` : '<p class="hint">在本章末尾补写缺少的兑现或回应。</p>'}${fix.expected_gain ? `<p class="hint">修改目标 · ${escape(fix.expected_gain)}</p>` : ""}${assessmentFindingAction(fix,
            fixIndex >= 0 ? issues.length + drops.length + spots.length + fixIndex : issueIndex, auditScope, inFlight() || state.pending)}` : ""}
        ${windows.length > 1 && windows.length === curve.length ? `<details class="task-detail"><summary>各段模拟追读判断</summary>
            ${windows.map(([start,end],i)=>`<p>第 ${format(start)}–${format(end)} 章 · ${Number.isFinite(curve[i]) ? scoreFormat.format(curve[i])+" 分" : "待核实"}</p>`).join("")}</details>` : ""}
    </section>`;
}

function scoreMarkup(score, status, macro = false) {
    if (!score) return '<p class="hint">综合分待核实，请重新评估现稿。</p>';
    const rows = list(score.dimensions);
    const number = value => Number.isFinite(value) ? scoreFormat.format(value) : "证据不足";
    const total = macro ? score.total : score.final_score;
    const labels = ids => list(ids).map(id => rows.find(row => row.id === id)?.label || id).join("、");
    const mixes = score.mix_weights;
    return `<section class="score-panel" aria-label="评分明细">
        <div class="row justify"><strong>${macro ? "骨架编辑分" : "综合分"} · ${escape(status)}</strong>
            <span class="score-total">${Number.isFinite(total) ? `${number(total)} / 100` : "待核实"}</span></div>
        <details class="task-detail"><summary>评分依据</summary>
        ${!macro ? `<p>编辑结构 ${number(score.editorial_score)} · 模拟读者 ${number(score.retention_score)}
            ${mixes ? `（权重 ${number(mixes.editorial)}% / ${number(mixes.retention)}%）` : ""}</p>` : ""}
        <p class="hint">量表 v${escape(score.version)}${Number.isFinite(score.coverage_percent) ? ` · 证据覆盖权重 ${number(score.coverage_percent)}%` : ""}
            ${list(score.missing_dimensions).length ? ` · 缺证维度 ${escape(labels(score.missing_dimensions))}` : ""}
            ${list(score.missing_core).length ? ` · 核心待核实 ${escape(labels(score.missing_core))}` : ""}</p>
        ${list(score.cap_reasons).map(row => `<p>上限 ${number(row.limit)} 分 · ${escape(row.reason)}</p>${row.quote ? `<blockquote>第 ${format(row.chapter)} ${isStory(state.project) ? "段" : "章"} · ${escape(row.quote)}</blockquote>` : ""}`).join("")}
        ${rows.map(row => `<details class="score-dimension"><summary>${escape(row.label)} · ${number(row.points)} / ${number(row.max)}</summary>
            ${row.required_batches != null ? `<p class="hint">有效评分 ${format(row.reviewed_batches)}/${format(row.required_batches)} 批</p>` : ""}
            ${list(row.unverified_windows).map(w => `<p>第 ${format(w.start)} 章起 · ${escape(w.reason)}</p>`).join("")}
            ${(Array.isArray(row.evidence) ? row.evidence : row.reason ? [row] : []).map(item =>
                `<p>${escape(item.reason)}</p>${item.quote ? `<blockquote>第 ${format(item.chapter)} ${isStory(state.project) ? "段" : "章"} · ${escape(item.quote)}</blockquote>` : ""}`).join("")}
        </details>`).join("")}</details></section>`;
}

function coverageMarkup(coverage) {
    const groups = [];
    for (const {chapter, note, quote} of list(coverage)) {
        const number = Number(chapter);
        let group = groups.at(-1);
        if (group && Number.isSafeInteger(number) && number === group.end + 1 && note === group.note) {
            group.end = number;
        } else {
            group = {start: number, end: number, note, quotes: new Set()};
            groups.push(group);
        }
        if (quote) group.quotes.add(quote);
    }
    return groups.map(({start, end, note, quotes}) => {
        const chapters = start === end ? format(start) : `${format(start)}–${format(end)}`;
        return `<li>第 ${chapters} 章 · ${escape(note)}
            ${[...quotes].map(quote => `<blockquote>${escape(quote)}</blockquote>`).join("")}</li>`;
    }).join("");
}

function fullAssessmentMarkup(project, disabled, macro = false) {
    const scope=macro ? "macro_submission" : "full_submission";
    if (!project.commercial_gates?.chapters) return historyMarkupForReview(project,scope);
    const label=macro ? "全书骨架预审" : "全书通读";
    const report = reportFor(project, scope);
    const read=macro ? report?.summary_coverage || 0 : project.full_submission_progress?.read || 0;
    const active=taskOf()?.action===scope || taskOf()?.step_kind?.startsWith(scope+"_");
    const status=macro ? {passed:"骨架核对通过",needs_revision:"骨架待修订",needs_verification:"骨架待核实"}[report?.status] : reviewStatus(report,scope);
    return `<section class="full-review" data-audit-findings>
        <div class="row justify"><h3>${label}</h3><span class="hint">${macro ? "已核对账本" : "正文覆盖"} ${format(read)} 章</span></div>
        ${active && inFlight() ? `<p class="hint" role="status">${label}进行中…</p>` :
            active && blocksResume() ? button(taskOf().finalization_pending ? "继续最终结算" : "继续"+label,"resume",{tone:"full",disabled}) :
            button(report?.report ? "更新"+label+"报告" : macro ? "骨架预审并评分" : "通读全书并评分","start",
                {tone:"full",attrs:`data-mode="${scope}"`,disabled})}
        ${report?.report ? `<details class="task-detail" data-details="${scope}-review" open>
            <summary>${label}报告 · ${escape(status || "已保存")}</summary>
            ${report.historical ? '<p class="hint">历史报告 · 待更新</p>' : ""}
            <p>${escape(report.report)}</p>
            <p class="hint">${macro ? `原文抽看 ${list(report.sampled).join("、")} 章。
                ${list(report.confirmations).length ? "已复核 "+format(report.confirmations.length)+" 条跨章线索。" : ""}
                ${list(report.pending).length ? "还有 "+format(report.pending.length)+" 条跨章线索待复核。" : ""}
                ${report.legacy_scope ? "旧版记录" : ""}
                ${report.unverified_count ? format(report.unverified_count)+" 条意见缺少充分证据。" : ""}` :
                `有效逐章剧情验收 ${format(report.continuity_receipts)}/${format(report.chapters)} 章。`}
                </p>
            ${report.score_kind === "deep_read" ? "" : scoreMarkup(report.score,status || "待核实", macro)}${materialMarkup(report)}
            ${macro ? "" : retentionMarkup(report.retention, "full_book")}
            ${list(report.arc_findings).length ? `<details class="task-detail" data-details="book-arc-findings"><summary>前后章变化与读者感受</summary>
                ${report.arc_findings.map(row=>`<p>${escape(row.change)} · ${escape(row.reader_effect)}</p>
                    ${[row,...list(row.related)].filter(item=>item.quote).map(item=>`<blockquote>第 ${format(item.chapter)} 章 · ${escape(item.quote)}</blockquote>`).join("")}`).join("")}</details>` : ""}
            ${macro ? "" : `<details class="task-detail" data-details="full-review-coverage"><summary>逐章覆盖记录</summary>
                <ul>${coverageMarkup(report.coverage)}</ul>
            </details>`}
            ${checkableFindingsMarkup(report, scope, disabled)}
        </details>` : historyMarkupForReview(project,scope)}
    </section>`;
}

function endingStatusLabel(project) {
    const completion = currentCompletion(project);
    if (completion?.ending_passed) return "已通过";
    return { passed: "报告有通过结论，整体验收待确认", needs_revision: "待修订",
        needs_verification: "待核实", stale: "已过期" }[completion?.ending_state] || "需重新核对";
}


function checkableFindingsMarkup(report, scope, disabled) {
    const full = scope === "macro_submission" || scope === "full_submission";
    const issues = list(report.issues);
    // 先保留报告原始索引，再跳过跨报告重复项。局部修订按原始索引定位。
    const rows = issues.map((row, index) => {
        if (row.shared_duplicate) return "";
        const chapter = `第 ${format(row.chapter)} 章`;
        const pick = selectableFinding(row)
            ? `<label class="checkbox"><input type="checkbox" data-full-finding="${index}"> ${full ? chapter : "选这条"}</label>`
            : full ? `<strong>${chapter}</strong>` : "";
        const severity = row.severity === "risk" ? "风险待核实" : row.severity === "blocking" ? "需先修" : "建议修";
        return `<div class="finding-row">${issueSources(row)}
            ${full ? `<div class="row justify">${pick}<span class="hint">${severity}</span></div>` : pick}
            ${issueEntry(full ? {...row, label:state.rubrics?.full?.维度?.[row.category]?.名称} : row)}
            ${full && row.impact ? `<p>读者影响 · ${escape(row.impact)}</p>` : ""}
            ${scope !== "submission" && row.fix ? `<p>建议改法 · ${escape(row.fix)}</p>` : ""}
            ${full ? list(row.related).filter(item => item.quote).map(item =>
                `<p class="hint">关联原文 · 第 ${format(item.chapter)} 章 · ${escape(item.quote)}</p>`).join("") : ""}
            ${full && list(row.related).length && selectableFinding(row) ? `<p class="hint">仅修改${chapter}所选位置，关联章节需另行核对。</p>` : ""}
            ${selectableFinding(row) || (row.patch_state && row.patch_state !== "current") || row.patch_unavailable ? assessmentFindingAction(row, index, scope, disabled) : ""}</div>`;
    }).filter(Boolean);
    const attrs = `data-audit-scope="${scope}"`;
    const canApply = issues.some(selectableFinding);
    const propose = button("AI 改稿 · 根据报告拟方案", "open-book-editor", {tone:"compact", attrs, disabled});
    const actions = !canApply ? propose : propose + button("修改已选段落", "apply-full-findings", {tone:full ? "full" : "compact", attrs, disabled})
        + (full ? button("按场景修订", "apply-full-findings", {tone:"quiet", attrs:attrs + ' data-edit-scope="scene"', disabled})
            : button("修补可定位意见", "apply-all-audit-fixes", {tone:"compact quiet", attrs, disabled}));
    if (!full) return rows.join("") + actions;
    return rows.length ? `<details class="task-detail" data-details="${scope}-findings">
        <summary>修改意见与风险 · ${format(rows.length)} 条</summary>
        <div class="full-review-findings">${rows.join("")}</div>${actions}</details>` : propose;
}

function openingAssessmentMarkup(project, sampleSize, applyDisabled) {
    const quick = sampleSize === 3;
    const scope = quick ? "opening3" : "opening10";
    const opening = reportFor(project, scope);
    const chapters = openingSample(project, sampleSize);
    const ready = chapters.length === sampleSize && chapters.every((ch, i) => ch.number === i + 1 && ch.chapter_kind !== "extra" && written(ch));
    const title = quick ? "前 3 章" : "前 10 章";
    return `<details class="task-detail" data-details="opening-module-${sampleSize}" ${quick ? "open" : ""}><summary>${title}</summary>
        ${project.review_attempts?.[scope]?.status === "unavailable" ? `<p class="hint" role="status">${title}评估失败，已保留原报告。${escape(project.review_attempts[scope].report || "")}</p>` : ""}
        ${ready ? button(opening?.report ? `重评${title}` : `评估${title}`, "review-opening",
            {tone:"compact",attrs:`data-sample-size="${sampleSize}"`,disabled:state.pending || inFlight() || inBackground(reviewKey())})
            : `<p class="hint">需要连续写齐${title}正文。</p>`}
        ${opening?.report ? `<div data-audit-findings>${scoreMarkup(opening.score, reviewStatus(opening, scope))}
            ${opening.historical ? `<p class="hint">历史报告 · 待更新</p>` : ""}
            ${materialMarkup(opening)}${retentionMarkup(opening.retention, scope)}
            <details class="task-detail" data-details="opening-review-${sampleSize}"><summary>查看完整报告与修订意见</summary>
                <p>${escape(opening.report)}</p>
                ${opening.unverified_count ? `<p>${format(opening.unverified_count)} 条意见缺少可定位原文。</p>` : ""}
                ${checkableFindingsMarkup(opening, scope, applyDisabled)}
            </details></div>` : historyMarkupForReview(project,scope)}
        </details>`;
}

function commercialAssessment(project, disabled) {
    const gates = project.commercial_gates || {};
    return [["signing","申签预审"],["debut","首秀追读预审"]].map(([stage,label]) => {
        const report = reportFor(project, stage);
        const present = Boolean(report?.report);
        const canSign = project.review_passes?.signing === true && report?.material_status === "ready";
        return `<details class="task-detail" data-details="${stage}-stage"><summary>${label}</summary>
            ${gates[stage] ? button(present ? "重新评审" : "开始评审","start",{attrs:`data-mode="${stage}_review"`,disabled}) :
                `<p class="hint">暂未达到评估条件 · 已写 ${format(gates.words)} 字</p>`}
            ${present ? `<p class="hint">实际结果以作家后台为准。</p>
                ${scoreMarkup(report.score,reviewStatus(report,stage))}${materialMarkup(report)}
                ${retentionMarkup(report.retention,stage)}<p>${escape(report.report)}</p>
                ${list(report.issues).map((row,i)=>row.shared_duplicate ? "" : issueSources(row)+issueEntry(row)+assessmentFindingAction(row,i,stage,disabled)).join("")}`
                : historyMarkupForReview(project,stage)}
            ${stage === "signing" && present ? `<p class="hint">简介前 50 字 · ${report.blurb_hook?.verified ? "已定位" : "待补核"}
                ${escape(report.blurb_hook?.quote)}</p>
                ${button("查看建书信息卡","open-fanqie-card",{tone:"compact quiet",disabled})}
                ${canSign ? button("导出申签稿 DOCX","export-signing",{attrs:'data-signing="true"',disabled}) : ""}` : ""}
        </details>`;
    }).join("");
}

function continuationMarkup(project) {
    const n=project.commercial_gates?.chapters || 0;
    if (!project.imported_origin || project.is_completed || !n || n>=1000) return "";
    if (blocksResume()) {
        const task = taskOf();
        return task.action === "daily_serial" && project.continuation_target
            ? button(task.finalization_pending ? "继续最终结算" : "继续当前续写任务", "resume", { disabled: state.pending })
            : '<p class="hint">请先在生产监控台处理未完成的任务。</p>';
    }
    return `<div class="row"><label>计划完结章 <input type="number" id="continuation-target" min="${n+1}" max="1000"
        value="${Math.min(1000,Math.max(n+1,project.continuation_target || n+10))}"></label>
        ${button("从现稿提取总纲、角色卡并续写一章","continue-imported",{disabled:inFlight() || state.pending})}</div>`;
}

function assessmentMarkup(project) {
    const applyDisabled = state.pending || inFlight() || inBackground(editorKey(project.id));
    if (isStory(project)) {
        const review = project.short_story_review;
        const complete = currentCompletion(project)?.body_complete || project.imported_origin && project.commercial_gates?.chapters;
        return `<section class="insight-panel"><div class="row justify"><h2 class="panel-heading">短篇整篇审核</h2>
            ${complete ? button(review?.report ? "重新审核" : "审核整篇","start",{
                tone:"compact",attrs:'data-mode="short_story_review"',disabled:applyDisabled}) : ""}</div>
            ${review?.report ? `${scoreMarkup(review.score,reviewStatus(review,"short_story"))}${materialMarkup(review)}
                ${retentionMarkup(review.retention,"short_story")}
                <details class="task-detail" data-details="story-findings"><summary>整篇报告与试读点</summary>
                <p>${escape(review.report)}</p>
                ${list(review.issues).map((row,index)=>`<div class="finding-row">
                    ${row.chapter ? `<strong>第 ${format(row.chapter)} 段</strong>` : ""}${issueEntry(row)}
                    ${list(row.related).map(item=>`<p class="hint">第 ${format(item.chapter)} 段 · ${escape(item.quote)}</p>`).join("")}
                    ${assessmentFindingAction(row,index,"short_story",applyDisabled)}</div>`).join("")}
                ${review.trial ? `<p>建议试读点 · 正文约 ${format(review.trial.percent)}%（第 ${format(review.trial.chapter)} 段）</p>
                    <blockquote>${escape(review.trial.quote)}</blockquote>` : ""}</details>`
            : `${historyMarkupForReview(project,"short_story")}${complete ? "" : '<p class="hint">待完稿</p>'}`}
        </section>`;
    }
    const submission = project.submission_review;
    const subGate = readinessItem(project,"submission");
    const options = list(project.assessment_scopes);
    return `<section class="insight-panel">
        ${options.length ? `<label>稿件评估范围 <select id="manuscript-scope">${options.map(o=>
            `<option value="${escape(o.scope)}" ${o.available ? "" : "disabled"}>${escape(o.label)}</option>`).join("")}</select></label>
        ${button("按所选范围评估","assess-manuscript",{disabled:applyDisabled || !options.some(o=>o.available)})}` : ""}
        ${inBackground(reviewKey()) ? `<div class="row justify"><p class="hint" role="status">正在后台评估。</p>${cancelButton(reviewKey())}</div>` : ""}
        ${openingAssessmentMarkup(project, 3, applyDisabled)}
        ${openingAssessmentMarkup(project, OPENING_SAMPLE_CHAPTERS, applyDisabled)}
        <details class="task-detail assessment-full" data-details="full-assessment"><summary>全文评估</summary>
        ${fullAssessmentMarkup(project,applyDisabled)}
        ${commercialAssessment(project,applyDisabled)}
        <details class="task-detail" data-details="book-checks"><summary>全书骨架、完本与投稿检查</summary>
        ${fullAssessmentMarkup(project,applyDisabled,true)}
        ${endingAuditMarkup(project)}
        ${healthFlagsMarkup(project,project.manuscript_health)}
        ${project.completion?.body_complete ? button(submission?.report ? "重新做完本抽检" : "快速完本抽检","review-submission",
            {tone:"compact",disabled:applyDisabled || inBackground(submissionKey())}) : ""}
        ${inBackground(submissionKey()) ? `<div class="row justify"><p role="status">正在后台做签约预审。</p>${cancelButton(submissionKey())}</div>` : ""}
        ${submission?.report ? `<details class="task-detail" data-details="submission-review" data-audit-findings><summary>完本抽检报告</summary>
            ${scoreMarkup(submission.score,reviewStatus(submission,"submission"))}${materialMarkup(submission)}
            ${subGate ? `<p>正式交付预审 · ${escape(subGate.detail)}</p>` : ""}
            ${retentionMarkup(submission.retention,"submission")}
            <p>${escape(submission.report)}</p><p class="hint">正文抽检 ${list(submission.sampled).map(n=>`第 ${format(n)} 章`).join("、")}</p>
            ${Object.entries(submission.checks || {}).map(([label,finding])=>`<p>${escape(label)} · ${escape(finding)}</p>`).join("")}
            ${checkableFindingsMarkup(submission, "submission", applyDisabled)}
        </details>` : historyMarkupForReview(project,"submission")}
        ${continuationMarkup(project)}
        </details></details></section>`;
}

function castCardsMarkup(project) {
    const rows = list(project.cast_cards);
    if (!rows.length) return "";
    return `<section class="cast-cards" aria-label="主要角色动态人设卡">
        <h3 class="section-label">主要角色</h3>
        ${Object.keys(project.fact_state?.ledger_balances || {}).length ? `<p class="hint">主角资源余额 · ${Object.entries(project.fact_state.ledger_balances).map(([asset, value]) => escape(asset) + " " + escape(value)).join("、")}</p>` : ""}
        <div class="cast-grid">${rows.map(row => `<article class="cast-card ${row.locked ? "is-locked" : ""}">
            <header class="row justify">
                <strong>${escape(row.name)}</strong>
                ${row.stance ? `<span class="cast-stance">${escape(row.stance)}</span>` : ""}
            </header>
            <dl class="cast-fields">
                ${row.role ? `<div><dt>定位</dt><dd>${escape(row.role)}</dd></div>` : ""}
                ${row.identity ? `<div><dt>身份</dt><dd>${escape(row.identity)}</dd></div>` : ""}
                ${row.location ? `<div><dt>位置</dt><dd>${escape(row.location)}</dd></div>` : ""}
                ${row.condition ? `<div><dt>状态</dt><dd>${escape(row.condition)}</dd></div>` : ""}
                ${row.assets ? `<div><dt>筹码</dt><dd>${escape(row.assets)}</dd></div>` : ""}
                ${row.relation ? `<div><dt>关系</dt><dd>${escape(row.relation)}</dd></div>` : ""}
            </dl>
            <footer class="row justify">
                <span class="hint">${row.last_chapter ? "最近变动 · 第 " + format(row.last_chapter) + " 章" : "设定档案"}</span>
                ${row.last_chapter ? button("定位本章", "chapter", { tone: "link",
                    attrs: `data-uid="${escape(uidOfChapter(row.last_chapter))}"` }) : ""}
            </footer>
            ${row.last_summary ? `<p class="hint">${escape(row.last_summary)}</p>` : ""}
        </article>`).join("")}</div>
    </section>`;
}

function threadActions(row, report) {
    const attrs = `data-id="${escape(row.id)}"`;
    const control = (label, op) => button(label, "thread-action", {tone:"compact quiet", attrs:attrs + ` data-op="${op}"`});
    const next = Math.max(report.through, row.due || 0) + 1;
    const active = !["resolved", "dropped"].includes(row.status);
    return `<div class="row thread-actions">
        ${active ? control("标记已回收", "resolve") + control("标记已废弃", "drop") : ""}
        ${active && next <= report.planned ? `<label>顺延至 <input type="number" data-postpone-due min="${next}" max="${report.planned}" value="${next}"></label>${control("顺延到期章", "postpone")}` : ""}
        ${row.manual ? control("撤销人工操作", "reopen") : ""}
    </div>`;
}

function factsMarkup() {
    const report = state.project.thread_report;
    const verified = verifiedReceipts(state.project);
    const facts = new Map();
    const hooks = new Map();
    for (const chapter of verified) {
        for (const row of list(chapter.plot_audit.facts)) {
            facts.set(JSON.stringify([row.kind,row.holder,row.subject,row.field]), row);
        }
        if (!report) for (const row of list(chapter.plot_audit.threads)) hooks.set(row.id, row);
    }
    const allHooks = report?.threads ?? [...hooks.values()];
    const latestCh = report?.through ?? allChapters(state.project).filter(written).reduce((m, c) => Math.max(m, c.number), 0);
    const active = allHooks.filter(row => !["resolved", "dropped"].includes(row.status)).sort((a,b) =>
        (a.due || Infinity) - (b.due || Infinity) || b.chapter - a.chapter);
    const overdue = active.filter(row => row.due && row.due <= latestCh);
    const dueSoon = active.filter(row => row.due && row.due > latestCh && row.due <= latestCh + 5);
    const filters = [
        ["hooks", "待兑现", active],
        ["overdue", "已逾期", overdue],
        ["due_soon", "将到期", dueSoon],
        ["closed", "已回收", allHooks.filter(row => row.status === "resolved").reverse()],
        ["dropped", "已废弃", allHooks.filter(row => row.status === "dropped")],
        ["facts", "已验收事实", [...facts.values()].sort((a,b) => b.chapter-a.chapter)],
    ];
    const rows = filters.find(([id]) => id === state.factsFilter)?.[2] || active;
    const source = new Map(allChapters(state.project).map(c => [c.number,c]));
    const result=state.storyLookup?.pid===state.project.id &&
        state.storyLookup?.revision===state.project.revision ? state.storyLookup : null;
    return `<section class="stack">
        <h2 class="panel-heading">跨章事实与伏笔</h2>
        ${castCardsMarkup(state.project)}
        ${report?.stale?.length ? `<p class="hint">待重新验收的章节 · ${report.stale.map(format).join("、")}</p>` : ""}
        ${report ? button("一键重校准", "recalibrate-threads", {tone:"compact quiet"}) : ""}
        <details class="task-detail" data-details="story-lookup" ${result ? "open" : ""}>
            <summary>按章查剧情账本</summary>
            <form class="stack" data-form="story-lookup">
                ${input("人物、物品或伏笔编号","entity",result?.entity || "",{placeholder:"留空查全部"})}
                ${input("查看哪一章结束时的状态","chapter",result?.chapter || chapterOf()?.number || 1,
                    {type:"number",attrs:"min=1 max=1000 required"})}
                <button class="button compact" type="submit">查询</button>
            </form>
            ${result ? `<p class="hint">已验收记录 ${format(result.count)} 条</p>
                ${list(result.records).map(r=>`<article class="issue"><strong>${escape(r.entity)} · ${escape(r.attribute)}</strong>
                    <p>来源第 ${format(r.from_chapter)} 章 ${escape(r.data?.value || r.data?.desc || r.data?.type || "")}</p>
                    ${r.evidence ? `<blockquote>${escape(r.evidence)}</blockquote>` : ""}</article>`).join("")}` : ""}
        </details>
        <nav class="fact-filters tabs" role="tablist" aria-label="证据分类">
            ${filters.map(([id,label,items]) => tab(label+" "+format(report?.counts?.[({hooks:"open",closed:"resolved"})[id] || id] ?? items.length),"facts-filter",id,state.factsFilter===id)).join("")}
        </nav>
        ${rows.length ? rows.slice(0, state.factPageSize || 30).map(row => `<article class="issue">
            <div class="row justify"><strong>${escape(row.desc || [row.subject,row.field].join(" · "))}</strong>
                ${source.has(row.chapter) ? button("第 "+format(row.chapter)+" 章","chapter",{tone:"link",
                    attrs:`data-uid="${escape(source.get(row.chapter).uid)}"`}) : ""}</div>
            ${row.tier && row.status !== "resolved" ? `<p class="hint">${{chapter:"章尾追问",volume:"卷内悬念",book:"全书悬念"}[row.tier]}
                · 埋于第 ${format(row.planted)} 章 · 第 ${format(row.due)} 章回应</p>` : ""}
            ${row.value ? `<div>${escape(row.value)}</div>` : ""}
            ${row.quote ? `<blockquote>${escape(row.quote)}</blockquote>` : ""}
            ${row.status && report ? threadActions(row, report) : ""}
        </article>`).join("") : '<p class="hint">暂时没有这一类已验收证据。</p>'}
        ${rows.length > (state.factPageSize || 30) ? button("显示更多 · 共 " + format(rows.length) + " 条", "facts-more", {tone:"compact quiet"}) : ""}
    </section>`;
}

function chapterAuditMarkup() {
    const chapter = chapterOf();
    const phase = phaseOf();
    const matching = !chapter || Number(phase.chapter || phase.number) === chapter.number;
    const artifact = state.project?.chapter_artifact;
    const relevantArtifact = (chapter ? artifact?.chapter_uid === chapter.uid : matching) ? artifact : null;
    const actual = chapter?.plot_audit || relevantArtifact?.receipt || (matching ? phase.audit ?? phase.review : null) || chapter?.plot_rejected?.receipt;
    const warnings = list(actual?.issues || (matching ? phase.issues : null));
    const omissions = list(actual?.unproven_extractions);
    const quality = actual?.quality || {};
    const payoff = actual?.reader_response;
    const artifacts = list(phase.artifacts);
    const candidate = relevantArtifact?.status !== "committed"
        ? relevantArtifact?.candidate?.body || (matching && (phase.candidate_preview || phase.candidate_text || phase.draft_excerpt)) : "";
    if (!chapter && !phase.chapter) return "";
    return `<div class="report">
        <div><div class="row justify"><h2 class="panel-heading">第 ${escape(chapter?.number || phase.chapter)} 章 · 剧情审核</h2>
            ${chapter ? button("查看正文","assessment-chapter",{tone:"link"}) : ""}</div>
            <p class="hint">${actual?.manual_release ? "人工放行 · 保留原审核意见" : actual?.passed === true ? "已记录通过结果" : actual ? "本次审核待处理" : "等待审核结果"}</p></div>
        ${chapter && (chapter.plot_audit || chapter.review || relevantArtifact?.receipt) ?
            button("AI 改稿 · 用本章审核意见拟方案","open-book-editor",{tone:"compact",
                attrs:`data-audit-scope="chapter" data-chapter="${Number(chapter.number)}"`}) : ""}
        ${chapter && warnings.some(issue=>issue.quote) ? button("按本章意见局部改稿","apply-audit-revision",
            {tone:"compact",attrs:`data-audit-scope="chapter" data-chapter="${Number(chapter.number)}"`,
             disabled:state.pending || inFlight()}) : ""}
        ${list(chapter?.local_patch_diff).length ? `<details class="task-detail" data-details="local-patch-diff">
            <summary>局部修订对照</summary>
            ${chapter.local_patch_diff.map(item=>`<p>${item.scope === "window" ? "相邻段落 · 修改前" : "修改前"}</p><blockquote>${escape(item.before)}</blockquote>
                <p>修改后</p><blockquote>${escape(item.after)}</blockquote>`).join("")}
        </details>` : ""}
        ${actual?.summary ? `<p class="report-tip">${escape(actual.summary)}</p>` : ""}
        ${payoff ? `<article class="issue">
            <strong>${escape(payoff.label)} · ${escape(gradeNames[payoff.grade] || "待核实")}</strong>
            <p>${escape(payoff.reason)}</p>${readerDetailMarkup(payoff.retention)}
            ${payoff.trigger ? `<p class="hint">${escape(payoff.trigger)}</p>` : ""}
            ${payoff.action ? `<blockquote>${escape(payoff.action)}</blockquote>` : ""}
            ${payoff.outcome && payoff.outcome !== payoff.action ? `<blockquote>${escape(payoff.outcome)}</blockquote>` : ""}
            ${payoff.revision_status === "adopted" ? '<p class="hint">已自动补强并复核原有情节。</p>' :
                payoff.revision_status === "kept" ? '<p class="hint">已尝试补强，采用通过剧情审核的原稿。</p>' : ""}
        </article>` : ""}
        ${warnings.map(issueEntry).join("")}
        ${omissions.length ? `<details class="task-detail" data-details="audit-omissions">
            <summary>未记入剧情档案的提取项 · ${format(omissions.length)} 条</summary>
            <ul>${omissions.map((note) => `<li>${escape(note)}</li>`).join("")}</ul>
        </details>` : ""}
        ${Object.entries(quality).map(([key, result]) => {
            if (!result || typeof result !== "object") return "";
            return `<article class="issue">
                <strong>${escape(categoryNames[key] || key)}${result.grade ? " · " + escape(gradeNames[result.grade] || result.grade) : ""}</strong>
                ${escape(result.reason || result.note || "")}
                ${result.question ? `<p class="hint">读者在等 · ${escape(result.question)}</p>` : ""}
                ${result.quote ? `<blockquote>${escape(result.quote)}</blockquote>` : ""}
            </article>`;
        }).join("")}
        ${candidate ? `<details class="task-detail" data-details="candidate">
            <summary>未提交的候选稿</summary><p>${escape(candidate)}</p>
        </details>` : ""}
    </div>`;
}

function openingSample(p, sampleSize = OPENING_SAMPLE_CHAPTERS) {
    return allChapters(p).slice(0, sampleSize);
}

function projectWorkspaceMarkup() {
    const p = state.project;
    const [, label] = PROJECT_WORKSPACES.find(([mode]) => mode === state.workspace);
    const content = state.workspace === "assessment"
        ? assessmentMarkup(p)
        : state.workspace === "facts" ? factsMarkup() : historyMarkup(p) + logsMarkup();
    return `<section class="project">
        <header class="project-head">
            <h1 class="project-title">${label}</h1>
            <p class="hint">${escape(labelForBook(p))}</p>
        </header>
        <div class="project-workspace-content">${content}</div>
    </section>`;
}

function deliveryPassed(info) {
    const verified = state.project ? currentCompletion(state.project)?.delivery_verified : state.job?.completion?.delivery_verified;
    if (typeof verified === "boolean") return verified;
    return info?.verified === true || info?.state === "verified" || info?.status === "verified" || state.job?.completion?.delivery_verified === true;
}

const WF_NODES = [
    { id: "plan", title: "总纲与卷纲", route: "spec" },
    { id: "outline", title: "分章细纲", route: "master" },
    { id: "stage_review", title: "阶段复盘", branch: true, route: "master" },
    { id: "draft", title: "章节撰写", route: "body" },
    { id: "compress", title: "篇幅调整", branch: true, route: "body" },
    { id: "audit", title: "剧情验收", route: "facts" },
    { id: "repair", title: "自动返修", branch: true, route: "facts" },
    { id: "commit", title: "正式入库", route: "body" },
    { id: "submission", title: "开篇/签约预审", route: "assessment" },
    { id: "ending", title: "全书终审", route: "assessment" },
    { id: "delivery", title: "稿件交付", route: "delivery" },
];
// 写作主线按展示顺序排列。侧栏预审可独立执行，不是终审的前置步骤。
const WF_STEPS = [
    { id: "plan" },
    { id: "outline", side: "stage_review" },
    { id: "draft", side: "compress", resume: "audit" },
    { id: "audit", side: "repair", resume: "audit" },
    { id: "commit", side: "submission", loops: [
        { to: "draft", label: "逐章续写" }, { to: "outline", label: "跨批续纲" },
    ] },
    { id: "ending" },
    { id: "delivery" },
];
const WF_EDGES = WF_STEPS.flatMap(({ id, side, resume, loops = [] }, i) => {
    const edges = [];
    if (i) edges.push({ from: WF_STEPS[i - 1].id, to: id });
    if (side) edges.push({ from: id, to: side, branch: WF_NODES.find(n => n.id === side).branch });
    if (resume) edges.push({ from: side, to: resume, branch: true });
    for (const loop of loops) edges.push({ from: id, to: loop.to });
    return edges;
});

const WF_EDIT_NODES = [
    { id: "tier", title: "改动定级", x: 56, y: 42, route: "edit" },
    { id: "scope", title: "计划改稿", x: 165, y: 42, route: "edit" },
    { id: "revise", title: "定点改稿", x: 274, y: 42, route: "edit" },
    { id: "recheck", title: "后文复核", x: 274, y: 128, route: "facts" },
    { id: "eval", title: "评估刷新", x: 165, y: 128, route: "assessment" },
    { id: "done", title: "写回完成", x: 56, y: 128, route: "body" },
];
const WF_EDIT_EDGES = [
    { from: "tier", to: "scope", d: "M99 42 H120" },
    { from: "scope", to: "revise", d: "M208 42 H229" },
    { from: "revise", to: "recheck", d: "M274 62 V108" },
    { from: "recheck", to: "revise", d: "M252 112 Q238 85 252 58", branch: true },
    { from: "recheck", to: "eval", d: "M231 128 H210" },
    { from: "eval", to: "done", d: "M122 128 H101" },
];

const workflowRoutes = { spec: "作品规格", master: "全书总纲", body: "正文阅览", facts: "跨章事实",
    assessment: "评估", delivery: "投稿就绪度与导出", edit: "AI 改稿" };
let workflowSelection = { pid: "", id: "" };

function submissionProgress(project) {
    const gate = readinessItem(project, "submission");
    if (gate?.passed) return "预审通过";
    // 未完本时硬门禁清单为空，公开作品数据仍提供通过指纹校验的现稿报告。
    if (!gate && project.review_passes?.submission === true &&
        project.macro_submission_review?.status !== "needs_revision") return "预审通过";
    if (gate?.expired || project.macro_submission_review?.status === "needs_revision" || ["needs_revision","needs_verification"].includes(project.submission_review?.status)) return "";
    // A current ten-chapter verdict supersedes the earlier three-chapter sample.
    const longer = reportFor(project, "opening10");
    if (longer?.status && !longer.historical) {
        return longer.status === "passed" && project.review_passes?.opening10 === true ? "开篇达标" : "";
    }
    if (["opening3","opening10"].some(key => project.review_passes?.[key] === true)
        || list(project.submission_lights).some(item => item.key === "opening" && item.state === "pass")) return "开篇达标";
    return "";
}

function workflowGraphState(project, info) {
    const task = taskOf();
    const retries = task?.total_retries ?? (Number(task?.retries || 0) + Number(task?.format_retries || 0));
    const retryHint = retries ? `本任务累计自动重试 ${format(retries)} 次${task?.format_retries ? `（含格式纠正 ${format(task.format_retries)} 次）` : ""}` : "";
    const trace = task?.workflow_trace || {};
    const subBusy = inBackground(submissionKey(project.id));
    const busy = inFlight() || subBusy;
    const step = phaseClass(phaseOf().step || task?.step_kind || task?.step || task?.phase);
    const active = subBusy ? "submission" : busy ? (trace.active_node || step) : "";
    const error = !busy && phaseState() === "error" ? (trace.error_node || trace.last_node || step) : "";
    const chapter = trace.active_chapter || task?.chapter_number || task?.chapter_step?.chapter_number;
    const chapterLabel = chapter ? `（第 ${format(chapter)} 章）` : "";
    const model = trace.active_model || currentModel();
    const rev = project.edit_revision || {};
    if (task?.action === "edit_book" || rev.status === "pending") {
        const progress = task?.revision_progress || project.revision_progress || {};
        const total = progress.planned ?? Object.keys(rev.changes || {}).length;
        const completed = progress.revised ?? list(rev.completed).length;
        const pending = list(progress.pending_rechecks);
        const checks = `已完成 ${progress.completed_rechecks ?? 0} 章，待复核 ${pending.length} 章`;
        const details = pending.map(item => `第 ${item.chapter} 章 · ${list(item.reasons).map(r =>
            `源章 ${r.source}「${r.change}」；${r.reason}「${r.quote}」`).join("；") || "旧队列缺少入队引文"}`).join("。");
        const editNode = id => ({ audit: "recheck", repair: "recheck", ending: "eval", submission: "eval", plan: "scope" }[id] || "revise");
        const current = active && editNode(active);
        const nodes = WF_EDIT_NODES.map(n => {
            const done = ["tier", "scope"].includes(n.id) || (n.id === "revise" ? total > 0 && completed >= total : rev.status === "done");
            const status = n.id === current ? "active" : error && n.id === editNode(error) ? "error" : done ? "done" : "pending";
            const sub = status === "active" ? "处理中" : status === "error" ? "已暂停"
                : n.id === "tier" ? (total <= 3 ? "小范围" : "跨章联动")
                : ["scope", "revise"].includes(n.id) ? `${completed}/${total}` : n.id === "recheck" ? `待核 ${pending.length}` : workflowStatus[status];
            const detail = n.id === "recheck" ? [checks, details].filter(Boolean).join("。") : "";
            return { ...n, status, sub, detail };
        });
        return { mode: "edit", nodes, edges: WF_EDIT_EDGES, active: current, model, busy,
            badge: busy ? "改稿中" : rev.review ? "待确认" : "修订",
            line: current ? `正在处理 · ${nodes.find(n => n.id === current).title}${chapterLabel}`
                : rev.review ? `第 ${format(rev.review.chapter)} 章候选稿已复核，待采用` : list(progress.remaining_targets).length ? `剩余计划改稿 · 第 ${progress.remaining_targets.join("、")} 章` : "计划改稿已处理",
            progress: [`计划改稿 ${completed}/${total} · 后文复核${checks}`, retryHint].filter(Boolean).join(" · ") };
    }
    const delivery = currentCompletion(project)?.delivery || info.delivery || state.delivery;
    const cp = currentCompletion(project);
    const delivered = cp?.delivery_verified ?? deliveryPassed(delivery);
    const complete = cp?.body_complete ?? (info.planned > 0 && info.written >= info.planned);
    const submission = submissionProgress(project);
    const gateInfo = readinessItem(project, "submission");
    const reports = ["submission","macro_submission","opening3","opening10"].map(key => reportFor(project,key)).filter(row => row?.status && !row.historical);
    const needsReview = reports.some(row => row.status === "needs_revision") ? "待修订"
        : gateInfo?.expired ? "待复评" : reports.length || gateInfo ? "待核实" : "";
    const passed = {
        plan: Boolean(project.master_outline?.throughline || volumeOf(project).length),
        outline: allChapters(project).length > 0, stage_review: Boolean(project.serial_stage_review?.status),
        draft: complete, audit: complete, commit: info.written > 0, ending: readinessItem(project, "ending")?.passed || currentCompletion(project)?.ending_passed === true,
        submission, delivery: delivered,
    };
    const nodes = WF_NODES.map(n => {
        const gate = ["ending", "submission", "delivery"].includes(n.id);
        const visits = Number(trace.node_visits?.[n.id] || 0);
        const status = n.id === active || (n.id === "delivery" && delivery?.state === "verifying") ? "active"
            : n.id === error && !(gate && passed[n.id]) ? "error"
            : passed[n.id] || (!gate && visits > 0) ? "done" : n.branch ? "branch" : "pending";
        const sub = n.id === "commit" && status === "done" && info.written ? `已存 ${format(info.written)} 章`
            : status === "pending" && n.id === "delivery" && complete ? (cp?.readiness?.ready ? (delivery?.state === "error" ? "核验失败" : "可生成") : "待审核")
            : status === "pending" && n.id === "submission" && needsReview ? needsReview
            : status === "done" && n.id === "submission" ? submission
            : status === "done" && gate ? "已通过" : status === "done" && visits ? `${visits} 次`
            : status === "pending" && n.id === "ending" && currentCompletion(project)?.ending_state === "passed" ? "待确认"
            : workflowStatus[status];
        return { ...n, status, sub };
    });
    const current = nodes.find(n => n.status === "active" || n.status === "error");
    const line = current ? `${workflowStatus[current.status]} · ${current.title}${chapterLabel}`
        : active ? `正在执行 · ${active}${chapterLabel}` : "";
    return { mode: "write", nodes, edges: WF_EDGES, active, last: trace.last_node, visits: trace.edge_visits, model, busy,
        badge: !line && busy ? "运行中" : delivered && !line ? "已交付" : "",
        line,
        progress: retryHint };
}

const workflowStatus = { active: "运行中", error: "已暂停", done: "已完成", branch: "按需触发", pending: "待执行" };
const workflowFollowing = (graph, edge) => graph.active === edge.to && (graph.mode === "edit" || graph.last === edge.from);
const workflowLabel = n => [n.title, workflowStatus[n.status], n.sub !== workflowStatus[n.status] && n.sub, n.detail].filter(Boolean).join("，");

function writingFlowMarkup(graph, selected) {
    const nodes = new Map(graph.nodes.map(n => [n.id, n]));
    const links = new Map(graph.edges.map(e => [`${e.from}:${e.to}`, e]));
    const link = (from, to, kind, label = "") => {
        const key = `${from}:${to}`;
        const edge = links.get(key);
        const following = workflowFollowing(graph, edge);
        return `<span data-edge-key="${key}" class="wf-link ${kind}${edge.branch ? " is-branch" : ""}${graph.visits?.[key] ? " is-travelled" : ""}${following ? " is-following" : ""}">
            <i data-edge-flow="${key}" ${following ? "" : 'style="display:none"'}></i>${label}</span>`;
    };
    const node = (id, number) => {
        const n = nodes.get(id);
        return `<button type="button" class="wf-node ${number ? "wf-main" : "wf-side"} is-${n.status}"
            data-node-id="${id}" data-wf-state="${n.status}" aria-label="${escape(workflowLabel(n))}"
            aria-pressed="${n === selected}" title="固定或取消状态预览">
            ${number ? `<span class="wf-index">${number}</span>` : ""}
            <span class="wf-title">${escape(n.title)}</span><span class="wf-sub">${escape(n.sub)}</span>
        </button>`;
    };
    return `<div class="wf-track" role="group" aria-label="写作流程图">${WF_STEPS.map(({ id, side, resume, loops }, i) =>
        `<div class="wf-step">
            ${i ? link(WF_STEPS[i - 1].id, id, "wf-stem") : ""}
            ${node(id, i + 1)}
            ${side ? link(id, side, "wf-out") + node(side) : ""}
            ${resume ? link(side, resume, "wf-return", resume === id ? "回到验收" : "进入验收") : ""}
            ${loops ? `<div class="wf-loops">${loops.map(loop => link(id, loop.to, "wf-loop", loop.label)).join("")}</div>` : ""}
        </div>`).join("")}</div>`;
}

function workflowNodeMarkup(n, graph, selected) {
    const width = 86;
    const half = width / 2;
    return `<g transform="translate(${n.x},${n.y})"><g class="wf-node is-${n.status}${selected ? " is-selected" : ""}"
        data-node-id="${n.id}" data-wf-state="${n.status}"
        tabindex="0" aria-label="${escape(workflowLabel(n))}">
        <g class="wf-node-face"><rect class="wf-halo" x="${-half - 3}" y="-22" width="${width + 6}" height="44" rx="10"/>
            <rect class="wf-box" x="${-half}" y="-19" width="${width}" height="38" rx="7"/>
            <rect class="wf-flag" x="${-half + 5}" y="-11" width="2.5" height="22" rx="1.25"/>
            <text x="${-half + 13}" y="-2" class="wf-title">${escape(n.title)}</text>
            <text x="${-half + 13}" y="11" class="wf-sub">${escape(n.sub)}</text>
        </g></g></g>`;
}

function workflowInspectorMarkup(n) {
    if (!n) return "";
    return `<div class="wf-inspector-head"><strong>${escape(n.title)}</strong>
        <span class="wf-inspector-badge is-${n.status}">${workflowStatus[n.status]}</span></div>
        ${n.detail ? `<p>${escape(n.detail)}</p>` : ""}`;
}

function workflowGraphMarkup(project, info, graph = workflowGraphState(project, info)) {
    const write = graph.mode === "write";
    const title = write ? "写作流程状态" : "本轮改稿进度";
    const selected = graph.nodes.find(n => workflowSelection.pid === project.id && workflowSelection.id === n.id);
    const focus = selected || (write && graph.nodes.find(n => n.status === "active" || n.status === "error"));
    const edges = write ? "" : graph.edges.map(e => {
        const key = `${e.from}:${e.to}`;
        const following = workflowFollowing(graph, e);
        return `<path d="${e.d}" data-edge-key="${key}" class="wf-edge${e.branch ? " is-branch" : ""}${graph.visits?.[key] ? " is-travelled" : ""}${following ? " is-following" : ""}" marker-end="url(#wf-arrow)"/>
            <path d="${e.d}" data-edge-flow="${key}" class="wf-edge-flow" ${following ? "" : 'style="display:none"'}/>`;
    }).join("");
    return `<div class="workflow-card wf-graph-card" data-wf-mode="${graph.mode}">
        <div class="row justify"><h2 class="panel-heading">${title}</h2>
            <span data-wf-badge class="${graph.busy ? "live-status" : "status-label"}" ${graph.badge ? "" : "hidden"}>${graph.badge}</span></div>
        <p class="hint wf-status-line" data-wf-status aria-live="polite">${escape(graph.line)}</p>
        <div class="wf-canvas">${write ? writingFlowMarkup(graph, selected) : `<svg viewBox="0 0 330 172" class="wf-svg" role="group" aria-label="${title}图">
            <defs><linearGradient id="wf-active-grad" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0" style="stop-color:var(--wf-active-start)"/><stop offset="1" style="stop-color:var(--wf-active-end)"/></linearGradient>
                <marker id="wf-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="4" markerHeight="4" orient="auto">
                <path d="M1 1 L7.5 4 L1 7 z" fill="context-stroke"/></marker></defs>
            ${edges}${graph.nodes.map(n => workflowNodeMarkup(n, graph, n === selected)).join("")}</svg>`}</div>
        <div class="wf-inspector" data-wf-inspector>${workflowInspectorMarkup(focus)}</div>
        <div class="wf-meta hint"><span>当前模型 · <strong data-wf-model>${escape(graph.model)}</strong></span>
            <span data-wf-progress>${escape(graph.progress)}</span></div>
    </div>`;
}

function planSections(plan) {
    if (typeof plan === "string") return `<div class="plan-draft"><p>${escape(plan)}</p></div>`;
    if (!plan || typeof plan !== "object") return "";
    const labels = {
        title: "书名", genre: "题材", hook: "开篇冲突", synopsis: "故事梗概", pitch: "投稿简介", strategy: "写作方向",
        premise: "核心设定", outline: "开书框架", theme: "主题", world: "故事背景", hero: "开篇变故", power: "第一次反击",
        story_rule: "世界规则", protagonist: "主角与处境", leverage: "破局筹码", ending: "终局",
        main_characters: "人物", conflict: "核心冲突", selling_point: "卖点", chapters: "开篇章纲", volumes: "分卷",
        tags: "标签", bible: "作品设定", opening: "开篇章纲", position: "读者定位", risk: "写作风险",
    };
    const hiddenFields = new Set([
        "chapter_size", "chapter_count", "chapter_count_override", "planned", "target_words",
        "words_per_chapter", "estimated_chapters", "目标字数", "预计章数", "单章字数", "预计章均字数",
    ]);
    // 人物卡的 goal 是剧情目标，仅过滤用作篇幅的数值。
    const visibleField = ([key, value]) => !hiddenFields.has(key)
        && !(key === "goal" && Number.isFinite(Number(value)));
    const entries = [["title", plan.title], ["genre", plan.genre]];
    for (const [key, value] of Object.entries(plan).filter(visibleField)) {
        if (!["title", "genre", "goal", "chapter_titles", "titles", "metadata"].includes(key)) entries.push([key, value]);
    }
    const valueHTML = (value, depth = 0) => {
        if (value === null || value === undefined || depth > 3) return "";
        if (typeof value !== "object") return `<p>${escape(value)}</p>`;
        if (Array.isArray(value)) {
            return `<ol>${value.slice(0, 18).map((entry) => `<li>${valueHTML(entry, depth + 1)}</li>`).join("")}</ol>`;
        }
        return Object.entries(value).filter(visibleField).slice(0, 18).map(([key, nested]) => {
            const name = { title: "标题", summary: "梗概", outline: "章纲", arc: "卷内目标", outcome: "卷末兑现" }[key] || "";
            if (typeof nested === "string") return `<p>${name ? escape(name) + " · " : ""}${escape(nested)}</p>`;
            return valueHTML(nested, depth + 1);
        }).join("");
    };
    return `<div class="plan-draft">${entries.filter(([, value]) => value).map(([key, value]) => `<section>
        ${labels[key] ? `<h3>${labels[key]}</h3>` : ""}
        ${valueHTML(value)}
    </section>`).join("")}</div>`;
}

function ideaCards(items, action, selected, fallback, opts = {}) {
    return `<div class="presets">${items.map((item) => `<div class="preset-wrap">
        <button type="button" class="preset" data-action="${action}" data-id="${escape(item.id)}"
            aria-pressed="${selected === item.id}">
            <span class="preset-genre">${escape([item.channel, (typeof item.tag === "string" && item.tag) || item.genre || fallback].filter(Boolean).join(" · "))}</span>
            <span class="preset-title">${escape(item.title)}</span>
            ${item.title_warning ? `<span class="fc-badge is-warn">${escape(item.title_warning)} · 开书前请调整</span>` : ""}
            ${item.channel_warning ? `<span class="fc-badge is-warn">${escape(item.channel_warning)}</span>` : ""}
            <span class="preset-description">${escape(short(item.description || item.premise || item.seed, 110))}</span>
            <span class="preset-bead" aria-hidden="true"></span>
        </button>
        ${opts.dismissible ? `<button type="button" class="preset-dismiss" data-action="dismiss-idea" data-id="${escape(item.id)}" aria-label="删除此灵感" title="移除此灵感">×</button>` : ""}
    </div>`).join("")}</div>`;
}

function ideaMarkup() {
    const ideas = state.ideas;
    const catalog = state.wizardCatalog || BASIC_CATALOG;
    const generating = inBackground("ideas");

    const cooldowns = list(state.hub?.cooldowns);
    const activeM = currentModel();
    const activeCooling = cooldowns.find((c) => activeM && (c.model === activeM || c.model.endsWith(":" + activeM)));
    const allChannelWarn = ideas.results.length > 0 && ideas.results.every((item) => Boolean(item.channel_warning));
    const altModel = allChannelWarn ? (
        list(state.models).find((m) => m !== activeM && /gemini-3\.8-flash|deepseek-flash|deepseek-chat/i.test(m))
        || list(state.models).find((m) => m !== activeM)
        || ""
    ) : "";
    return `<form class="idea-form proposal-card stack" data-form="generate-ideas">
        ${activeCooling ? `<p class="hint">${escape(activeCooling.model)} 限流中 · ${formatCooldown(activeCooling.remaining_seconds)} 后恢复</p>` : ""}
        ${area("故事方向（选填）", "prompt", ideas.prompt, "输入想写的故事方向，或留空由 AI 自由发挥", "maxlength=3000")}
        <details class="task-detail" data-details="idea-advanced">
            <summary>频道、题材与目标字数（选填）</summary>
            <div class="form-grid" style="margin-top:8px;">
                ${wizardSelect("频道", "channel", ideas.channel, catalog.channels)}
                ${input("偏好题材", "genre", ideas.genre, { attrs: "maxlength=80", placeholder: "输入题材" })}
                ${goalField(ideas, "ideas")}
            </div>
        </details>
        ${state.configured || state.mock
            ? `<div class="row" style="gap:8px;">
                <button type="submit" class="button primary" style="flex:1;" ${state.pending || generating ? "disabled" : ""}>${generating ? "正在生成 6 条灵感…" : ideas.results.length ? "换一批灵感（6 条）" : "一键生成 6 个创意"}</button>
                ${generating ? cancelButton("ideas", "quiet") : ""}
            </div>`
            : button("配置模型", "open-models", { tone: "full" })}
    </form>
    ${ideas.results.length ? `<section class="idea-results"><h2 class="panel-heading">创意</h2>
        ${allChannelWarn ? `<div class="stack" style="gap:6px;margin:0 0 10px;">
            <p class="hint" style="color:var(--warning);margin:0;">⚠️ 本批创意可能偏离${escape(ideas.channel)}主角设定。</p>
            ${altModel ? button(`🔄 切用 ${altModel} 重刷灵感`, "retry-ideas-model", { tone: "compact", disabled: state.pending || generating, attrs: `data-model="${escape(altModel)}"` }) : ""}
        </div>` : ""}
        ${ideaCards(ideas.results, "pick-idea", state.spec.idea_id, "AI 灵感", { dismissible: true })}</section>` : ""}
    `;
}

function ideaPreview() {
    return state.spec.idea_id ? specForm(state.spec) : "";
}

function conversationMarkup() {
    const chat = state.chat;
    const pending = state.pending || inBackground("chat");
    return `<div class="conversation proposal-card">
        <div class="row justify">
            <div class="row" role="group" aria-label="频道">
                ${["女频", "男频"].map(channel => button(channel, "chat-channel", {
                    tone: channel === chat.channel ? "primary compact" : "quiet compact",
                    attrs: `data-channel="${channel}" aria-pressed="${channel === chat.channel}"`, disabled: pending,
                })).join("")}
            </div>
            ${chat.messages.length ? button("重新开始对话", "new-chat", { tone: "quiet",disabled:pending }) : ""}
        </div>
        ${chat.messages.length ? `<div class="conversation-log" aria-label="对话记录">${chat.messages.map((m) => `<div class="bubble ${m.author ? "author" : ""}" data-copy-reply>
            <div class="row justify"><strong>${m.author ? "你" : "创作助手"}</strong>
                ${m.author ? "" : button("复制","copy-reply",{tone:"quiet compact"})}</div><p data-copy-content>${escape(m.text)}</p>
         </div>`).join("")}
         ${chat.error ? `<div class="bubble issue blocking" role="alert" style="border-color:var(--error);">
             <strong>⚠️ 本轮回复未完成：${escape(chat.error)}</strong>
             ${chat.retry ? button("🔄 重试上次回复", "chat-retry", { tone: "compact primary", disabled: pending }) : ""}
        </div>` : ""}</div>` : ""}
        <form class="chat-form stack" data-form="chat">
            ${goalField(chat, "chat", pending)}
            ${area("你的构思", "chat-message", chat.composer, "输入构思或粘贴大纲", "required maxlength=4000")}
            ${state.configured || state.mock ? `<div class="row" style="gap:8px;flex-wrap:wrap;">
                <button type="submit" class="button primary" ${pending ? "disabled" : ""}>${inBackground("chat") ? "正在思考…" : "发送"}</button>
                <button type="submit" class="button" name="fast_propose" value="1" ${pending ? "disabled" : ""} title="发送本轮构思并一步生成完整开书方案">⚡ 发送并直出立项书</button>
                ${inBackground("chat") ? cancelButton("chat", "quiet") : ""}
                ${chat.retry && !inBackground("chat") ? button("🔄 重试上次回复", "chat-retry", { tone: "quiet", disabled: pending }) : ""}
            </div>`
                : button("前往配置模型", "open-models")}
        </form>
    </div>`;
}

function conversationFramework() {
    const chat = state.chat;
    if (!chat.plan && !chat.framework) return "";
    const pending = state.pending || inBackground("chat");
    const actions = chat.plan ? `<div class="stack">
        ${button("开始写前 2 章", "adopt-chat", { tone: "primary full", attrs: 'data-start-mode="daily_serial"', disabled: pending })}
        ${button("先看总纲再写","adopt-chat",{tone:"full",attrs:'data-start-mode="plan_only"',disabled:pending})}
        ${button("仅保存草稿", "adopt-chat", { tone: "quiet full", disabled: pending })}
    </div>` : chat.sid && chat.framework
        ? button("确认框架并生成开书方案", "preview-chat", { tone: "primary full", disabled: pending }) : "";
    return `<section class="proposal-card stack">
        <h2 class="panel-heading">${chat.plan ? "开书方案" : "开书框架"}</h2>
        ${chat.plan ? actions : ""}${planSections(chat.plan || chat.framework)}
        ${chat.plan ? "" : actions}</section>`;
}

function wizardMarkup() {
    const wizard = state.wizard;
    const step = WIZARD[wizard.index];
    if (wizard.plan) return `<section class="stack">
        <h2 class="panel-heading">开书方案</h2>
        ${button("开始写前 2 章", "wizard-adopt", { tone: "primary full", attrs: 'data-start-mode="daily_serial"', disabled: state.pending })}
        ${button("先看总纲再写","wizard-adopt",{tone:"full",attrs:'data-start-mode="plan_only"',disabled:state.pending})}
        ${button("仅保存草稿", "wizard-adopt", { tone: "quiet full", disabled: state.pending })}
        ${planSections(wizard.plan)}
    </section>`;
    if (!step) return `<section class="stack">
        <div class="row">
            ${button(inBackground("wizard") ? "正在生成开书方案…" : "✨ 生成开书方案", "wizard-plan", { tone: "primary full", disabled: state.pending || inBackground("wizard") })}
            ${inBackground("wizard") ? cancelButton("wizard", "quiet full") : ""}
        </div>
    </section>`;
    const canGenerate=state.configured || state.mock;
    const hasGenerated=wizard.options.length > 0;
    const options = wizardChoices(step[0]).map((option, index) => {
        const title = option?.title || option?.label || `候选 ${index + 1}`;
        const text = wizardOptionText(option);
        return `<button type="button" class="wizard-option" data-action="wizard-pick" data-index="${index}" ${state.pending || !text ? "disabled" : ""}>
            <strong>${escape(title)}<span>选用</span></strong><span class="wizard-option-text">${escape(text)}</span>
        </button>`;
    }).join("");
    return `<h2 class="panel-heading">第 ${wizard.index + 1} / 3 步 · ${step[2]}</h2>
        <div class="wizard-generate row" style="gap:6px;">
            ${canGenerate ? button(inBackground("wizard") ? "正在定制候选…" : hasGenerated ? "换一批 AI 候选（9 个）" : "✨ AI 按题材定制 9 个候选", "wizard-options", { tone: "full", disabled: state.pending || inBackground("wizard") })
                : button("前往配置模型", "open-models", { tone: "full", disabled: state.pending })}
            ${inBackground("wizard") ? cancelButton("wizard") : ""}
        </div>
        <div class="wizard-options opening-options">${options}</div>
        <details class="wizard-custom" data-details="wizard-custom" ${wizard.custom ? "open" : ""}>
          <summary>自定义设定</summary>
          <form class="wizard-options" data-form="wizard-custom">
            ${area("自定义设定", "wizard-custom", wizard.custom, "输入设定", "maxlength=1200 required")}
            <button type="submit" class="button" ${state.pending ? "disabled" : ""}>采用自定义设定</button>
          </form>
        </details>`;
}

function wizardOptionText(option) {
    return typeof option === "string" ? option : option?.text || option?.description || option?.value || option?.title;
}

function wizardChoices(stage) {
    if (state.wizard.options.length) return state.wizard.options;
    const defaults = LOCAL_WIZARD[stage].map(([title,text])=>({title,text}));

    return defaults;
}

function diagnosticHints(row) {
    const elapsed = Date.now() - Date.parse(row.at);
    const remaining = (duration) => Number.isFinite(elapsed) ? Math.max(0, Math.ceil(duration - Math.max(0, elapsed) / 1000)) : null;
    const cooldown = remaining(row.cooldown_seconds);
    const blockers = Array.isArray(row.blockers) ? row.blockers.map(item =>
        item.rule_id + (item.chapters?.length ? "（第 " + item.chapters.join("、") + " 章）" : "")).join("；") : "";
    const fields = row.bad_fields || row.fields;
    return [row.display_name, row.detail, blockers, Array.isArray(fields) ? fields.join("、") : "", row.rule,
        [row.error_layer, row.error_code].filter(Boolean).join(" / "),
        row.merged_count ? `合并 ${format(row.merged_count)} 次断点通知` : "",
        row.retry_after_seconds == null ? "" : `上游建议等待 ${format(row.retry_after_seconds)} 秒`,
        row.cooldown_seconds == null ? "" : `本次模型冷却 ${format(row.cooldown_seconds)} 秒` +
            (cooldown == null ? "" : `（按记录推算剩余 ${format(cooldown)} 秒）`),
        row.advice].filter(Boolean).join(" · ");
}

function humanLogEntry(row) {
    const ev = row.event || "";
    const ch = row.chapter ? `第 ${row.chapter} 章` : "";
    const secs = row.elapsed_ms ? ` · ${Math.round(row.elapsed_ms / 1000)}s` : "";
    const words = row.result_words ? ` · ${format(row.result_words)} 字` : "";
    if (ev === "step_saved") {
        const stepLabels = {
            write: ch ? `${ch}初稿已完成` : "章节初稿已完成",
            redraft: ch ? `${ch}重写稿已完成` : "章节重写已完成",
            review: ch ? `${ch}优化审阅已完成` : "单章优化审阅已完成",
            revise: ch ? `${ch}优化改稿已保存` : "章节优化改稿已保存",
            plot_recheck: ch ? `${ch}前后衔接复核已通过` : "前后衔接复核已通过",
            fill_outline: ch ? `${ch}章纲已补齐` : "章纲已补齐",
            redraft_outline: ch ? `${ch}章纲已重拟` : "章纲已重拟",
            outline: row.detail || "分章章纲已生成",
            master_outline: "全书总纲已生成",
            complete_master: "总纲与分卷已完善",
            bible: "全书设定档案已生成",
            plan_audit: "总纲交叉验收已完成",
            opening_check: "开篇盲测已完成",
            submission_preflight: "投稿前本地体检已完成",
            ending_audit: "完本终审核对已完成",
            submission_audit: "作品签约预审已完成",
        };
        const titleTxt = row.detail || stepLabels[row.step] || `${ch || "步骤"}已完成`;
        return { icon: "✅", tone: "ok", title: `${titleTxt}${words}${secs}`, detail: row.model ? `模型 ${row.model}` : "" };
    }
    if (ev === "provider_fallback") {
        const arrow = row.from_model && row.to_model ? `${row.from_model} → ${row.to_model}` : (row.phase || "");
        return { icon: "⚠️", tone: "warn", title: `自动切换模型${ch ? `（${ch}）` : ""}`, detail: [row.message || arrow, diagnosticHints(row)].filter(Boolean).join(" · ") };
    }
    if (ev === "split_rejected" || ev === "oversize_saved" || ev === "outline_length_warning") {
        return { icon: "⚠️", tone: "warn", title: `${ch ? ch + " · " : ""}${row.message}${words}`, detail: row.detail || "" };
    }
    if (ev === "task_interrupted") {
        return { icon: "⏸️", tone: "warn", title: `任务因重启中断${ch ? `（${ch}）` : ""}`, detail: "断点已自动保留，点击「继续写作」即可无缝续跑。" };
    }
    if (ev === "delivery_pending") {
        return { icon: "📌", tone: "warn", title: "正文任务已完成，交付仍有阻断项", detail: diagnosticHints(row) };
    }
    if (ev.endsWith("_failed")) {
        return { icon: "🛑", tone: "bad", title: `${ch ? ch + " · " : ""}${row.message || ev}`, detail: diagnosticHints(row) };
    }
    if (ev === "task_finished" || ev === "delivery_saved") {
        return { icon: "🎉", tone: "ok", title: row.message || "任务完成", detail: "" };
    }
    if (ev === "task_started" || ev === "task_resumed") {
        return { icon: "🚀", tone: "neutral", title: row.message || "任务启动", detail: "" };
    }
    return { icon: "•", tone: "neutral", title: `${ch ? ch + " · " : ""}${row.message || ev}`, detail: diagnosticHints(row) || row.phase || "" };
}

function traceButton(row) {
    const job = row.job_id || row.task_id;
    if (!row.trace_id && !job) return "";
    return button(row.trace_id ? "查看调用链" : "查看历史任务", "trace-diagnostics", { tone: "link",
        attrs: row.trace_id ? `data-trace="${escape(row.trace_id)}" data-step="${escape(row.step_id)}"` : `data-job="${escape(job)}"` });
}

// next_seq tracks ingestion. History seeks from the last visible indexed row in time order.
async function readDiagnosticPage(filters, previous, older = false) {
    let cursor = previous?.next_seq;
    const lastCursor = rows => rows.reduce((last, row) => row.seq ?? last, null);
    const before = previous?.next_cursor ?? (previous ? lastCursor(previous.events) : null);
    if (older && before == null) older = false;
    // SQLite compares UTC microseconds. Date.parse alone would tie sub-millisecond attempts.
    const time = row => {
        const ms = Date.parse(row.at);
        const fraction = /\.(\d+)/.exec(row.at)?.[1] || "";
        return Number.isFinite(ms) ? ms * 1000 + Number(fraction.slice(3, 6).padEnd(3, "0")) : -1;
    };
    let events = [];
    for (;;) {
        const seek = older ? { before_seq: before } : { after_seq: cursor };
        const page = await call("diagnostics", { ...filters, ...seek });
        const rows = list(page.events).filter(row => row && typeof row === "object");
        if (cursor == null || page.reset || page.next_seq == null) return { ...page, events: rows };
        if (older) {
            const seen = new Set(previous.events.map(row => row.seq));
            return { ...page, next_seq: previous.next_seq,
                events: previous.events.concat(rows.filter(row => !seen.has(row.seq))) };
        }
        events = rows.concat(events);
        if (!page.has_more || page.next_seq <= cursor) {
            if (!events.length) return { ...page, next_cursor: before, has_more: previous.has_more, events: previous.events };
            const updated = new Set(events.map(row => row.task_id).filter(Boolean));
            // History can already contain a late insert above the last sync watermark.
            const seen = new Set(events.map(row => row.seq));
            const merged = events.concat(previous.events.filter(row => row.event === "saved_task"
                ? !updated.has(row.task_id) : !seen.has(row.seq)));
            merged.sort((a, b) => time(b) - time(a) || (b.seq ?? 0) - (a.seq ?? 0));
            const limit = Math.max(filters.limit || 60, previous.events.length);
            const visible = merged.slice(0, limit);
            return { ...page, next_cursor: lastCursor(visible),
                has_more: previous.has_more || merged.length > limit, events: visible };
        }
        cursor = page.next_seq;
    }
}

async function refreshLogErrors(older = false) {
    if (!state.project || state.workspace !== "logs" || state.logsFilter !== "errors") return;
    const request = ++errorRequest;
    try {
        const page = await readDiagnosticPage({ pid: state.project.id, limit: 80, errors_only: true }, errorPage, older);
        if (request !== errorRequest) return;
        const changed = page.events !== errorPage?.events;
        errorPage = page;
        const logs = parts.center.querySelector("[data-run-logs]");
        if (logs && changed && state.logsFilter === "errors") {
            const focused = logs.contains(document.activeElement);
            logs.outerHTML = logsMarkup();
            if (focused) parts.center.querySelector('[data-action="logs-filter"][aria-selected="true"]')?.focus({ preventScroll: true });
        }
    } catch (error) {
        if (request === errorRequest) showNotice(error.message || "读取历史异常失败，请重新点击异常筛选。");
    }
}

function logsMarkup() {
    const raw = list(state.project?.recent_events);
    const NOISY = new Set(["checkpoint_saved", "step_started", "app_opened", "candidate_reused"]);
    const keyRows = raw.filter((r) => !NOISY.has(r.event));
    const errRows = errorPage?.events || [];
    const listRows = state.logsFilter === "errors" ? errRows : state.logsFilter === "all" ? raw : keyRows;
    return `<section class="stack" data-run-logs>
        <div class="row justify">
            <h2 class="panel-heading">运行日志（本机时间）</h2>
            <div class="row">
                ${button("打开日志文件夹", "open-diagnostics-folder", { tone: "link" })}
                ${button("诊断详情", "open-diagnostics", { tone: "link", attrs: 'data-val="project"' })}
            </div>
        </div>
        <nav class="fact-filters tabs" role="tablist" aria-label="日志筛选">
            ${tab("关键记录 " + format(keyRows.length), "logs-filter", "key", state.logsFilter === "key")}
            ${tab("异常与切换" + (errorPage ? " " + format(errRows.length) + (errorPage.has_more ? "+" : "") : ""), "logs-filter", "errors", state.logsFilter === "errors")}
            ${tab("全部明细 " + format(raw.length), "logs-filter", "all", state.logsFilter === "all")}
        </nav>
        ${listRows.length ? `<ul class="log-cards">
            ${listRows.map((row) => {
                const item = humanLogEntry(row);
                return `<li class="log-card is-${item.tone}">
                    <div class="row justify">
                        <strong>${item.icon} ${escape(item.title)}</strong>
                        <span class="timeline-time">${escape(formatLocalTime(row.at))}</span>
                    </div>
                    ${item.detail ? `<small>${escape(item.detail)}</small>` : ""}
                    ${traceButton(row)}
                </li>`;
            }).join("")}
        </ul>` : `<p class="hint">${state.logsFilter === "errors" && !errorPage ? "正在读取历史异常…" : "暂无符合条件的运行记录。"}</p>`}
        ${state.logsFilter === "errors" && errorPage?.has_more ? button("加载更早的异常", "older-errors", { tone: "quiet" }) : ""}
    </section>`;
}

function historyMarkup(p) {
    const busy = inFlight();
    const draft = state.submissionDrafts.get(p.id);
    return `
        <section class="monitor-section">
            <details class="golden-preview" data-details="submission-logs">
                <summary>投稿与过稿记录（${format(list(p.submission_logs).length)} 条）</summary>
                <form class="submission-form" data-form="save-submission-log">
                    <label class="field"><span>投稿状态</span>
                        <select name="sub-status">
                            ${["已投稿", "内投过稿", "签约通过", "首秀测试中", "拒签待改"].map(status =>
                                `<option ${draft?.["sub-status"] === status ? "selected" : ""}>${status}</option>`).join("")}
                        </select>
                    </label>
                    ${input("平台/频道", "sub-channel", draft?.["sub-channel"] ?? "网文连载平台", { attrs: "maxlength=40" })}
                    ${area("备注", "sub-note", draft?.["sub-note"] ?? "", "记录编辑反馈、过稿意见或测试数据…", "maxlength=1000")}
                    <div class="wide">
                        <button type="submit" class="button compact primary" ${state.pending ? "disabled" : ""}>添加记录</button>
                    </div>
                </form>
                ${list(p.submission_logs).length ? `<div class="golden-list">
                    ${list(p.submission_logs).slice(0, 8).map((row) => `<article class="golden-item">
                        <div class="row justify">
                            <strong>${escape(row.status)} · ${escape(row.channel || "平台")}</strong>
                            <span class="hint">${format(row.words || 0)} 字 · ${escape((row.at || "").replace("T", " ").slice(0, 16))}</span>
                        </div>
                        ${row.note ? `<p class="hint submission-note">${escape(row.note)}</p>` : ""}
                    </article>`).join("")}
                </div>` : '<p class="hint" style="margin-top:8px;">暂无反馈</p>'}
            </details>
        </section>

        ${versionHistoryMarkup(p)}
    `;
}

function versionHistoryMarkup(p) {
    const busy = inFlight();
    if (!(Number(p.versions_count) > 0)) return "";
    return `<section class="monitor-section">
            <details class="golden-preview" data-details="project-versions">
                <summary>历史快照与一键回滚（已自动备份 ${format(p.versions_count || 0)} 份）</summary>
                <div class="row justify" style="margin-top:8px;">
                    ${button("刷新列表", "load-versions", { tone: "compact quiet", disabled: state.pending || busy })}
                </div>
                ${state.versionsPid === p.id && list(state.versions).length ? `<div class="golden-list" style="margin-top:8px;">
                    ${list(state.versions).slice(0, 15).map((v) => `<article class="golden-item">
                        <div class="row justify">
                            <div>
                                <strong>${escape(v.label || v.name)}</strong>
                                <span class="hint"> · ${format(v.written)} ${isStory(p) ? "段" : "章"} · ${format(v.words)} 字</span>
                            </div>
                            ${button("回滚到此快照", "restore-version", { tone: "compact quiet", attrs: `data-version="${escape(v.name)}"`, disabled: state.pending || busy })}
                        </div>
                        <small class="hint">${escape((v.updated || v.name).replace("T", " ").slice(0, 19))}</small>
                    </article>`).join("")}
                </div>` : state.versionsPid === p.id ? '<p class="hint" style="margin-top:8px;">暂无历史快照。</p>' : '<p class="hint" style="margin-top:8px;">正在加载历史快照…</p>'}
            </details>
        </section>`;
}

function openingPanelMarkup() {
    return { wizard: wizardMarkup, chat: conversationFramework, quick: ideaMarkup }[state.page]();
}

function renderOpeningPanel() {
    const panel = parts.center.querySelector("[data-opening-panel]");
    if (!panel || panel.dataset.openingPanel !== state.page) return;
    const expanded = new Map([...panel.querySelectorAll("[data-details]")].map(detail => [detail.dataset.details, detail.open]));
    panel.innerHTML = openingPanelMarkup();
    for (const detail of panel.querySelectorAll("[data-details]")) {
        if (expanded.has(detail.dataset.details)) detail.open = expanded.get(detail.dataset.details);
    }
    fitAreas(panel);
}

function syncDrawerState() {
    const d = state.drawer || "";
    document.body.dataset.drawer = d;
    if (parts.drawerScrim) parts.drawerScrim.hidden = !d;
}

const FINDING_SEVERITY = { "风险待核实": "risk", "需先修": "blocking", "建议修": "suggest" };
function tagFindingSeverity(root) {
    for (const node of root.querySelectorAll(".finding-row .hint")) {
        const tone = FINDING_SEVERITY[node.textContent.trim()];
        if (tone && !node.dataset.sev) node.dataset.sev = tone;
    }
    for (const node of root.querySelectorAll(".cast-stance")) {
        const text = node.textContent.trim();
        const tone = /反派|敌人|恶/.test(text) ? "foe" : /配角|路人|群像/.test(text) ? "side" : "lead";
        if (!node.dataset.stance) node.dataset.stance = tone;
    }
}

/* 界面 emoji 统一换成单色矢量字形：彩色 emoji 会破坏纸墨质感 */
const GLYPH_ICONS = {
    ok: '<path d="M2.6 7.4 5.6 10.3 11.4 3.9" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>',
    bad: '<path d="M3.4 3.4l7.2 7.2M10.6 3.4l-7.2 7.2" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>',
    warn: '<path d="M7 1.9 12.6 11.9H1.4L7 1.9Z" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/><path d="M7 5.6v3.2" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/><circle cx="7" cy="10.3" r=".85" fill="currentColor"/>',
    stop: '<rect x="2" y="2" width="10" height="10" rx="2.2" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M4.7 7h4.6" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>',
    pause: '<path d="M5 3.2v7.6M9 3.2v7.6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
    wait: '<circle cx="7" cy="7" r="5" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M7 4.2V7l2 1.6" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/>',
    go: '<path d="M3.6 10.4 10.4 3.6M5.4 3.6h5v5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>',
    retry: '<path d="M11.6 7a4.6 4.6 0 1 1-1.5-3.4" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/><path d="M10.6 1.4v2.7H7.9" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>',
    search: '<circle cx="6.1" cy="6.1" r="3.9" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M9.1 9.1 12 12" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>',
    eye: '<path d="M1.4 7S3.8 3.4 7 3.4 12.6 7 12.6 7 10.2 10.6 7 10.6 1.4 7 1.4 7Z" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/><circle cx="7" cy="7" r="1.8" fill="currentColor"/>',
    bolt: '<path d="M8.1 1.4 3.2 8h3.4l-.7 4.6L10.8 6H7.4l.7-4.6Z" fill="currentColor"/>',
    lock: '<rect x="2.8" y="6.2" width="8.4" height="6.2" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M4.6 6.2V4.6a2.4 2.4 0 0 1 4.8 0v1.6" fill="none" stroke="currentColor" stroke-width="1.3"/>',
    book: '<path d="M1.6 3.4c1.8-.9 3.6-.9 5.4 0v8.2c-1.8-.9-3.6-.9-5.4 0V3.4Zm10.8 0c-1.8-.9-3.6-.9-5.4 0v8.2c1.8-.9 3.6-.9 5.4 0V3.4Z" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/>',
    clip: '<rect x="2.6" y="2.6" width="8.8" height="9.8" rx="1.6" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M5 1.6h4v2H5z" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"/><path d="M4.9 7h4.2M4.9 9.4h2.8" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/>',
    tool: '<path d="M11.9 4.6a3.1 3.1 0 0 1-4.1 3.5L3.2 12.7a1.3 1.3 0 0 1-1.9-1.9l4.6-4.6a3.1 3.1 0 0 1 3.5-4.1L7.6 3.9l.6 1.9 1.9.6 1.8-1.8Z" fill="none" stroke="currentColor" stroke-width="1.25" stroke-linejoin="round"/>',
    spark: '<path d="M7 1.2 8.4 5.6 12.8 7 8.4 8.4 7 12.8 5.6 8.4 1.2 7 5.6 5.6Z" fill="currentColor"/>',
    dot: '<circle cx="7" cy="7" r="4.2" fill="currentColor"/>',
};
const EMOJI_GLYPHS = {
    "✅": ["ok", "ok"], "❌": ["bad", "bad"], "⚠️": ["warn", "warn"], "⚠": ["warn", "warn"],
    "🛑": ["stop", "bad"], "⏸️": ["pause", "warn"], "⏸": ["pause", "warn"], "⏳": ["wait", ""],
    "🚀": ["go", ""], "🎉": ["spark", "ok"], "✨": ["spark", ""],
    "🔍": ["search", ""], "👁️": ["eye", ""], "👁": ["eye", ""], "⚡": ["bolt", ""],
    "🔴": ["dot", "bad"], "🟡": ["dot", "warn"],
    "📖": ["book", ""], "📋": ["clip", ""], "🔧": ["tool", ""], "🔄": ["retry", ""], "🔒": ["lock", ""],
};
const EMOJI_RE = /(✅|❌|⚠️|⚠|🛑|⏸️|⏸|⏳|🚀|🎉|✨|🔍|👁️|👁|⚡|🔴|🟡|📖|📋|🔧|🔄|🔒)/;
const GLYPH_HOSTS = ".button, .model-chip-action, .log-card strong, .hint, .section-label, .issue, .preset-genre, .fc-badge, .health-flag-row strong, .readiness-info strong, .proposal-card strong, .monitor-section strong, .bubble strong, summary, .notice-text, .field > span, .tab, .entry-tab, .status-label, .timeline-row strong";

function glyphizeText(node) {
    const value = node.nodeValue;
    if (!EMOJI_RE.test(value)) return;
    const parts = value.split(EMOJI_RE);
    const frag = document.createDocumentFragment();
    let changed = false;
    for (let i = 0; i < parts.length; i++) {
        const part = parts[i];
        if (!part) continue;
        const map = EMOJI_GLYPHS[part];
        if (!map) { frag.appendChild(document.createTextNode(part)); continue; }
        const span = document.createElement("span");
        span.className = `glyph glyph-${map[0]}${map[1] ? ` is-${map[1]}` : ""}`;
        span.setAttribute("aria-hidden", "true");
        span.innerHTML = `<svg viewBox="0 0 14 14">${GLYPH_ICONS[map[0]]}</svg>`;
        frag.appendChild(span);
        if (parts[i + 1] && parts[i + 1][0] === " ") parts[i + 1] = parts[i + 1].slice(1);
        changed = true;
    }
    if (changed) node.parentNode.replaceChild(frag, node);
}

function tagEmojiGlyphs(root) {
    if (!root || !root.querySelectorAll) return;
    const hosts = [...root.querySelectorAll(GLYPH_HOSTS)];
    if (root.matches && root.matches(GLYPH_HOSTS)) hosts.unshift(root);
    for (const host of hosts) {
        if (host.querySelector(".glyph") || !EMOJI_RE.test(host.textContent)) continue;
        const walker = document.createTreeWalker(host, NodeFilter.SHOW_TEXT);
        const nodes = [];
        while (walker.nextNode()) nodes.push(walker.currentNode);
        for (const node of nodes) glyphizeText(node);
    }
}

function render({ freshOpening = false } = {}) {
    if (editorPointer !== null) {
        renderAfterEditorPointer = true;
        return;
    }
    renderAfterEditorPointer = false;
    shell();
    syncDrawerState();
    document.body.classList.toggle("reader-focus", Boolean(inWriting() && state.editor === "body" && state.reader.focus));
    applyImmersive();
    if (!state.loaded) {
        parts.center.innerHTML = `<div class="loading"><h1>墨韵 InkFlow</h1>
            <p class="hint">正在连接本地写作工作台。</p>${button("重新连接", "bootstrap", { tone: "quiet" })}</div>`;
        return;
    }
    renderLeft();
    const transcriptScroll = parts.center.querySelector(".conversation-log")?.scrollTop;
    const openingPanel = !freshOpening && !state.project && !inModels()
        ? parts.center.querySelector(`[data-opening-panel="${state.page}"]`) : null;
    const openingDetails = new Map(Array.from(openingPanel?.querySelectorAll("[data-details]") || [],
        detail => [detail.dataset.details, detail.open]));
    const mountedPid = parts.center.dataset.projectId;
    if (mountedPid) {
        const details = state.projectDetails.get(mountedPid) || new Map();
        for (const detail of parts.center.querySelectorAll("[data-details]")) {
            details.set(detail.dataset.details, detail.open);
        }
        state.projectDetails.set(mountedPid, details);
    }
    const pid = !inModels() ? state.project?.id : null;
    const view = inModels() ? "models" : pid ? state.workspace : state.page;
    const viewChanged = view !== parts.center.dataset.view || (mountedPid || "") !== (pid || "");
    parts.center.dataset.projectId = pid || "";
    parts.center.dataset.view = view;
    if (viewChanged) {
        parts.center.classList.remove("view-enter");
        void parts.center.offsetWidth;
        parts.center.classList.add("view-enter");
        clearTimeout(viewEnterTimer);
        viewEnterTimer = setTimeout(() => parts.center.classList.remove("view-enter"), 1200);
    }
    // Keep unsaved form values across manual picker redraws without storing keys in state or markup.
    const picker = inModels() && state.modelDiscovery;
    const draftForm = picker?.manual && parts.center.querySelector(providerFormSelector(picker.target));
    const draft = draftForm && new FormData(draftForm);
    try {
        parts.center.innerHTML = inModels() ? modelsHubMarkup()
            : state.project ? (inWriting() ? projectMarkup() : projectWorkspaceMarkup()) : intro();
        if (draft) {
            const form = parts.center.querySelector(providerFormSelector(picker.target));
            for (const [name, value] of draft) {
                if (name !== "discovery-search" && form?.elements.namedItem(name)) form.elements.namedItem(name).value = value;
            }
        }
    } catch {
        parts.center.innerHTML = `<section class="loading"><h2>页面渲染遇到异常</h2>
            <div class="row">${button("切换至正文阅览", "editor", { tone: "primary", attrs: 'data-val="body"' })}
            ${button("重新加载", "bootstrap", { tone: "quiet" })}</div></section>`;
    }
    const preservedDetails = pid ? state.projectDetails.get(pid) : openingDetails;
    for (const detail of parts.center.querySelectorAll("[data-details]")) {
        if (preservedDetails?.has(detail.dataset.details)) detail.open = preservedDetails.get(detail.dataset.details);
    }
    fitAreas(parts.center);
    updateSpecControls();
    syncTabPills(parts.center);
    tagFindingSeverity(parts.center);
    tagEmojiGlyphs(parts.center);
    const transcript = parts.center.querySelector(".conversation-log");
    if (transcript) {
        transcript.scrollTop = state.chat.changed ? transcript.scrollHeight : (transcriptScroll ?? transcript.scrollHeight);
        state.chat.changed = false;
    }
    if (viewChanged || freshOpening) {
        parts.center.scrollTo(0, 0);
        window.scrollTo(0, 0);
    }
}

async function boot() {
    try {
        absorbBootstrap(await call("bootstrap"));
        state.loaded = true;
        render();
        refreshStatusNow();
    } catch (error) {
        parts.center.innerHTML = `<div class="loading"><h1>本地连接未就绪</h1>
            <p class="hint">${escape(error.message)}</p>${button("重新连接", "bootstrap", { tone: "primary" })}</div>`;
    }
}

async function perform(operation, onError) {
    if (state.pending) return;
    viewRevision++;
    state.pending = true;
    const clicked = document.activeElement;
    const trigger = clicked?.matches("button") ? clicked : null;
    let completed = false;
    if (trigger) {
        trigger.disabled = true;
        trigger.setAttribute("aria-busy", "true");
    }
    try {
        await operation();
        completed = true;
    } catch (error) {
        onError?.(error);
        showNotice(error.message || "操作失败，请重试。", true);
    } finally {
        state.pending = false;
        if (trigger) {
            trigger.disabled = false;
            trigger.removeAttribute("aria-busy");
        }
        state.busyHint = "";
        if (state.loaded) {
            refreshStatusNow();
            render();
            if (completed && trigger) {
                const same = Array.from(document.querySelectorAll("button[data-action]")).find(el =>
                    el.dataset.action === trigger.dataset.action && el.textContent === trigger.textContent &&
                    Object.entries(trigger.dataset).every(([key, value]) => el.dataset[key] === value));
                if (same) {
                    same.classList.add("is-done");
                    setTimeout(() => same.classList.remove("is-done"), 800);
                }
            }
        }
    }
}

function performRequest(method, args, onSuccess) {
    return perform(async () => onSuccess(await call(method, args)));
}

function refreshBackgroundView(visible) {
    renderBackgroundStatus();
    if (!state.loaded || state.pending || !visible()) return;
    const active = document.activeElement;
    const container = parts.center.contains(active) ? parts.center : null;
    const name = active?.matches("textarea, input[type=text], input[type=search]") ? active.name : "";
    const form = active?.closest("[data-form]")?.dataset.form;
    const selection = name ? [active.selectionStart,active.selectionEnd] : null;
    render();
    if (name && container) {
        const scope = form ? container.querySelector(`[data-form="${CSS.escape(form)}"]`) : container;
        const field = scope?.querySelector(`[name="${CSS.escape(name)}"]`);
        field?.focus({preventScroll:true});
        if (selection?.[0] !== null) field?.setSelectionRange(...selection);
    }
}

function cancelAI(key) {
    const task = state.background.get(key);
    if (!task) return;
    task.cancelled = true;
    try { task.controller?.abort(); } catch { /* ignore */ }
    state.background.delete(key);
    refreshStatusNow();
    if (task.running) void call("cancelInteractive", { op_id: task.opId }).catch(() => {});
    showNotice(`已取消「${task.label}」。`);
    renderBackgroundStatus();
    if (state.loaded && !state.pending) render();
}

function runAI(key, label, visible, operation) {
    if (inBackground(key)) return;
    const controller = new AbortController();
    const opId = "op_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 8);
    const pid = state.project?.id;
    const task = { key, label, running: false, opId, controller, cancelled: false };
    state.background.set(key, task);
    refreshStatusNow();
    refreshBackgroundView(visible);
    const scheduled = aiQueue.then(async () => {
        if (task.cancelled) return;
        task.running = true;
        renderBackgroundStatus();
        try {
            await operation({ signal: controller.signal, opId });
            if (!task.cancelled && !visible()) showNotice(label + "已完成。");
        } catch (error) {
            if (task.cancelled || error?.name === "AbortError" || /操作已取消/.test(String(error?.message || ""))) return;
            showOperationError(label + "失败", error.message, pid, key);
        } finally {
            if (state.background.get(key) === task) {
                state.background.delete(key);
            }
            refreshStatusNow();
            refreshBackgroundView(visible);
        }
    });
    aiQueue = scheduled.catch(() => {});
    return scheduled;
}

function snapshot(spec) {
    const blank = value => value == null || String(value).trim() === "";
    const parsed = {
        ...spec,
        title: spec.title.trim(),
        genre: spec.genre.trim(),
        seed: spec.seed.trim(),
        goal: blank(spec.goal) ? null : Number(spec.goal),
        chapter_size: blank(spec.chapter_size) ? null : Number(spec.chapter_size),
        tags: tagValues(spec.tags),
        volumes: spec.volumes.map((row) => ({ ...row, start: Number(row.start), end: Number(row.end) })),
    };

    if (!parsed.idea_id) delete parsed.idea_id;
    return parsed;
}

function resetProjectSpec(project) {
    state.projectSpec = proposalSpec(project);
    state.specBase = { pid: project.id, revision: project.revision, fields: snapshot(state.projectSpec) };
    state.specDirty = false;
}

function specChanges() {
    const base = state.specBase;
    if (!base || base.pid !== state.project.id) throw new Error("未找到规格原始版本，请重新打开作品。");
    const patch = { pid: base.pid, revision: base.revision, base_revision: base.revision };
    for (const [key, value] of Object.entries(snapshot(state.projectSpec))) {
        if (JSON.stringify(value) !== JSON.stringify(base.fields[key])) patch[key] = value;
    }
    return patch;
}

function clearProject({ freshOpening = false } = {}) {
    state.project = null;
    state.specBase = null;
    state.projectSpec = null;
    state.job = null;
    state.activeChapter = null;
    state.text = null;
    state.bookEdit = newBookEdit();
    state.dirty = false;
    state.specDirty = false;
    state.page = state.shelfType === "short_story" ? "short_story" : "quick";
    state.workspace = "writing";
    state.specOpen = false;
    if (freshOpening && state.page === "quick") resetIdeas();
    render({ freshOpening });
}

function showProject(raw) {
    makeProject(raw, { replaceDraft: true });
    const project = raw?.project || raw;
    if (project?.start_error) showNotice("作品已保存。启动失败：" + project.start_error, true);
}

function selectBook(pid) {
    if (!pid || state.pending || pid === state.project?.id || !confirmNavigation()) return;
    state.drawer = "";
    void perform(async () => {
        showProject(await call("open", { pid }));
        parts.center.scrollTop = 0;
    });
}

function rememberToolOrigin() {
    if (!inWriting() || !["edit", "replace"].includes(state.editor)) {
        state.toolOrigin = {workspace:state.workspace, editor:["edit", "replace"].includes(state.editor) ? "monitor" : state.editor, scroll:parts.center.scrollTop};
    }
}

async function openBookEditor(scope="", chapter=null, trigger=null) {
    if (!confirmNavigation()) return;
    const edit = state.bookEdit;
    const pid = state.project.id;
    rememberToolOrigin();
    // 场景提示单独保存，切换入口时不把上一次的提示当作用户输入。
    delete edit.target;
    if (trigger?.dataset?.editTarget === "master") edit.target = "全书总纲";
    if (trigger?.dataset?.editTarget === "body" && chapterOf()) edit.target = `第 ${chapterOf().number} 章局部精修`;
    edit.auditScope = scope;
    edit.auditChapter = chapter;
    if (edit.target) edit.clearAudit = true;
    if (state.dirty) setChapterDraft();
    if (state.specDirty) {
        resetProjectSpec(state.project);
    }
    state.editor = "edit";
    state.workspace = "writing";
    editorPointer = null;
    render();
    parts.center.scrollTop = 0;
    if (edit.loaded || inBackground(editorKey(pid))) return;
    await perform(async () => {
        const response = await call("editorDraft", { pid });
        edit.draft = response.draft;
        edit.loaded = true;
    });
}

function confirmBulkInPlaceEdit(chapterCount) {
    const n = Number(chapterCount || 0);
    if (n <= 5) return true;
    const estMin = Math.max(2, Math.round(n * 0.65));
    const estCost = (n * 0.35).toFixed(1);
    return window.confirm(
        `原地修补 ${n} 章（预计约 ${estMin} 分钟 / 约 ¥${estCost}）。\n`
        + `执行前自动备份。确认修补？`
    );
}

function repairAuditFindings(scope) {
    const project = state.project;
    const ending = scope === "ending";
    if (!project || (ending ? currentCompletion(project)?.ending_state !== "needs_revision"
        : readinessItem(project, "submission")?.action !== "fix_submission")) return;
    const issues = list(reportFor(project, scope)?.issues);
    const indices = issues.flatMap((item, index) =>
        (ending || item?.severity === "blocking") && selectableFinding(item) ? [index] : []);
    if (!indices.length) return showNotice(`${ending ? "终审" : "签约预审"}报告中没有可定位章节的硬伤。`, true);
    applyAuditRevision(scope, {issue_indices:indices, edit_scope:"paragraph", locate:true});
}

function applyAuditRevision(scope, selection={}) {
    const project = state.project;
    if (!project || inFlight() || inBackground(editorKey(project.id))) return;
    if (scope === "submission" && (!project.submission_review?.report || readinessItem(project, "submission")?.expired)) {
        return showNotice("请按当前稿件重新预审后再引用报告。", true);
    }
    if (!state.configured && !state.mock) return openModelCenterForConnection();
    if (state.dirty || state.specDirty) return showNotice("请先保存当前修改，再按审核意见改稿。", true);
    // Estimate unique affected chapters for transparent >5-chapter confirmation (ISS-052).
    const rawPool = ["signing", "debut"].includes(scope) ? [] : list(reportFor(project, scope)?.issues);
    const pickedIdx = selection.issue_indices || selection.findings;
    const pickedIssues = Array.isArray(pickedIdx) ? pickedIdx.map((i) => rawPool[i]).filter(Boolean) : rawPool;
    const uniqChs = new Set(pickedIssues.map((i) => Number(i?.chapter)).filter((n) => Number.isInteger(n) && n > 0));
    if (!confirmBulkInPlaceEdit(uniqChs.size)) return;
    let revisionId;
    void runAI(editorKey(project.id), "原地定点修补",
        () => state.project?.id === project.id || Boolean(revisionId && state.project?.id === revisionId), async () => {
            const result = await call("editorApplyAudit", { pid: project.id, revision: project.revision, audit_scope: scope, ...selection });
            const revised = result?.project || result;
            if (!revised?.id) throw new Error("没有收到有效的修补任务。");
            revisionId = revised.id;
            const sourceEdit = state.bookEdits.get(project.id);
            if (sourceEdit) {
                sourceEdit.loaded = false;
                sourceEdit.draft = null;
            }
            if (state.project?.id === project.id && !state.dirty && !state.specDirty && !state.pending) {
                showProject(result);
                render();
                parts.center.scrollTop = 0;
            } else {
                updateBook(revised);
                renderLeft();
            }
            if (revised.start_error) throw new Error("修补方案已保存。启动失败：" + revised.start_error);
            const skipped=revised.edit_revision?.unlocated_findings || 0;
            if (state.project?.id === revised.id) showNotice("已自动备份版本快照，正在原地定点修补目标章节。" +
                (skipped ? " 有 " + format(skipped) + " 条意见需要确认原文位置。" : ""));
            else if (state.project?.id === project.id) showNotice("定点修补已启动。");
        });
}

function userInteractingIn(root) {
    if (isComposing) return true;
    const sel = window.getSelection();
    if (sel?.type === "Range" && (!root || root.contains(sel.anchorNode))) return true;
    const active = document.activeElement;
    if (!active || (root && !root.contains(active))) return false;
    return active.matches("input, textarea, select, [contenteditable]");
}

function refreshWorkflowInspector(card, graph) {
    const definitions = card.dataset.wfMode === "write" ? WF_NODES :
        (graph || workflowGraphState(state.project, projectInfo(state.project))).nodes;
    const selectedId = card.dataset.wfMode === "write" && workflowSelection.pid === state.project?.id ? workflowSelection.id : "";
    const current = card.dataset.wfMode === "write" && card.querySelector(".wf-node.is-active, .wf-node.is-error");
    const id = card.dataset.wfPreview || selectedId || current?.dataset.nodeId;
    const n = definitions.find(row => row.id === id);
    const el = n && card.querySelector(`[data-node-id="${n.id}"]`);
    const selected = Boolean(n && id === selectedId);
    const inspector = card.querySelector("[data-wf-inspector]");
    const key = el ? `${id}:${el.dataset.wfState}:${selected}:${n.detail}` : "";
    if ((inspector.dataset.key ?? null) === key) return;
    inspector.dataset.key = key;
    inspector.innerHTML = workflowInspectorMarkup(el && { ...n, status: el.dataset.wfState }, selected);
}

function patchWorkflowCards() {
    const project = state.project;
    const cards = document.querySelectorAll(".wf-graph-card");
    if (!project || !cards.length) return false;
    const info = projectInfo(project);
    const graph = workflowGraphState(project, info);
    for (const card of cards) {
        if (card.dataset.wfMode !== graph.mode) {
            card.outerHTML = workflowGraphMarkup(project, info, graph);
            continue;
        }
        swapText(card.querySelector("[data-wf-model]"), graph.model);
        swapText(card.querySelector("[data-wf-status]"), graph.line);
        swapText(card.querySelector("[data-wf-progress]"), graph.progress);
        const badge = card.querySelector("[data-wf-badge]");
        badge.hidden = !graph.badge;
        badge.className = graph.busy ? "live-status" : "status-label";
        swapText(badge, graph.badge);
        for (const e of graph.edges) {
            const key = `${e.from}:${e.to}`;
            const edge = card.querySelector(`[data-edge-key="${key}"]`);
            const following = workflowFollowing(graph, e);
            edge.classList.toggle("is-following", following);
            edge.classList.toggle("is-travelled", Boolean(graph.visits?.[key]));
            card.querySelector(`[data-edge-flow="${key}"]`).style.display = following ? "" : "none";
        }
        for (const n of graph.nodes) {
            const el = card.querySelector(`[data-node-id="${n.id}"]`);
            if (el.dataset.wfState !== n.status) {
                el.classList.remove("is-" + el.dataset.wfState);
                el.classList.add("is-" + n.status);
                markNodeFlip(el, n.status);
            }
            el.setAttribute("aria-label", workflowLabel(n));
            swapText(el.querySelector(".wf-sub"), n.sub);
        }
        refreshWorkflowInspector(card, graph);
    }
    return true;
}

function previewWorkflowNode(event) {
    const node = event.target.closest?.(".wf-node");
    if (!node || node.contains(event.relatedTarget)) return;
    const card = node.closest(".wf-graph-card");
    card.dataset.wfPreview = node.dataset.nodeId;
    refreshWorkflowInspector(card);
}

function leaveWorkflowCard(event) {
    const card = event.target.closest?.(".wf-graph-card");
    if (!card || card.contains(event.relatedTarget)) return;
    const focused = event.type === "pointerout" && card.contains(document.activeElement) && document.activeElement.closest(".wf-node");
    card.dataset.wfPreview = focused?.dataset?.nodeId || "";
    refreshWorkflowInspector(card);
}

function toggleWorkflowPin(node) {
    if (!state.project) return;
    const card = node.closest(".wf-graph-card");
    const pin = node.getAttribute("aria-pressed") !== "true";
    workflowSelection = { pid: state.project.id, id: pin ? node.dataset.nodeId : "" };
    card.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
    node.setAttribute("aria-pressed", String(pin));
    card.dataset.wfPreview = "";
    refreshWorkflowInspector(card);
}
document.addEventListener("pointerover", previewWorkflowNode);
document.addEventListener("focusin", previewWorkflowNode);
document.addEventListener("pointerout", leaveWorkflowCard);
document.addEventListener("focusout", leaveWorkflowCard);

function patchLiveJobUI(prevTaskState) {
    const p = state.project;
    if (!p) return;
    const task = taskOf();
    const curState = task?.state || "idle";
    // Refresh task controls when the task starts, stops, or fails.
    if (prevTaskState !== curState && inWriting() && state.editor === "monitor"
        && !authorFieldFocused()) {
        const scroll = parts.center.scrollTop;
        render();
        parts.center.scrollTop = scroll;
        return;
    }
    const info = projectInfo(p);
    const planned = Math.max(1, info.planned || 1);
    const pct = Math.min(100, Math.round((info.written / planned) * 100));

    // Patch center Monitor Dashboard in-place (preserving CSS transitions & SVG animations!)
    const monWritten = parts.center.querySelector("[data-monitor-written]");
    const monWords = parts.center.querySelector("[data-monitor-words]");

    const monBar = parts.center.querySelector(".monitor-progress-bar");
    const activity = parts.center.querySelector("[data-task-activity]");
    if (activity) activity.textContent = taskActivity(task);
    if (monWritten) tweenNumber(monWritten, info.written);
    if (monWords) tweenNumber(monWords, info.words);
    if (monBar) {
        monBar.parentElement.style.setProperty("--progress", String(pct / 100));
        monBar.setAttribute("aria-valuenow", String(pct));
    }

    if (state.workspace === "logs") {
        const logs = parts.center.querySelector("[data-run-logs]");
        if (logs && !logs.contains(document.activeElement) && !userInteractingIn(logs)) {
            logs.outerHTML = logsMarkup();
        }
    }
    patchWorkflowCards();
}

function mergeRecentEvents(previous, update) {
    const rows = list(update.recent_events);
    if (previous.next_seq == null || update.next_seq == null || update.reset) return rows;
    return rows.length ? rows.concat(list(previous.recent_events)).slice(0, 80) : previous.recent_events;
}

async function refresh() {
    if (state.polling || state.pending || !state.project) return;
    const pid = state.project.id;
    const revision = state.project.revision;
    const observed = viewRevision;
    const prevTaskState = taskOf()?.state || "idle";
    state.polling = true;
    try {
        const est = state.project.cost_estimate;
        const estimate_routes = est?.remaining_chapters > 0 && state.editor === "monitor" && inWriting()
            ? [est.write_model, est.utility_model] : undefined;
        const update = await readStatus("job", { pid, revision, after_seq: state.project.next_seq, estimate_routes });
        if (observed !== viewRevision) return;
        state.pollFailures = 0;
        if (state.project?.id !== pid || state.pending || state.project.revision !== revision) return;
        const changed = update.project_revision !== undefined && update.project_revision !== revision;
        const { recent_events, next_seq, reset, cost_estimate, ...job } = update;
        if (cost_estimate) state.project.cost_estimate = cost_estimate;
        const logChanged = recent_events?.length || reset;
        const newJob = cost_estimate || logChanged || JSON.stringify(job) !== JSON.stringify(state.job);
        state.job = job;
        state.project.recent_events = mergeRecentEvents(state.project, update);
        state.project.next_seq = next_seq;
        if (reset) errorPage = null;
        if (logChanged) void refreshLogErrors();
        if (prevTaskState !== "error" && update.task?.state === "error") {
            const hint = hardStopHint(update.task.error_info, "");
            showOperationError("写作任务已中断", [hint, update.task.message].filter(Boolean).join(" "), pid);
        }
        updateSpecControls();
        if (changed && !state.dirty && !state.specDirty && !authorFieldFocused()) {
            const data = await readStatus("open", { pid, after_seq: state.project.next_seq }, 120000);
            if (observed !== viewRevision) return;
            if (state.project?.id !== pid || state.pending || state.project.revision !== revision || state.dirty || state.specDirty) return;
            if (authorFieldFocused()) {
                if (newJob) patchLiveJobUI(prevTaskState);
                return;
            }
            data.recent_events = mergeRecentEvents(state.project, data);
            makeProject(data);
            if (data.next_seq !== next_seq) void refreshLogErrors();
            const scroll = parts.center.scrollTop;
            const viewport = parts.center.querySelector("textarea")?.scrollTop;
            render();
            parts.center.scrollTop = scroll;
            const current = parts.center.querySelector("textarea");
            if (current && viewport) current.scrollTop = viewport;
        } else if (newJob) {
            patchLiveJobUI(prevTaskState);
        }
    } catch (error) {
        if (observed !== viewRevision || state.project?.id !== pid) return;
        state.pollFailures = (state.pollFailures || 0) + 1;
        if (state.pollFailures === 3) {
            showOperationError("本地服务连接暂时中断", error.message, pid);
        }
    } finally {
        state.polling = false;
    }
}

function authorFieldFocused() {
    return editorPointer !== null || userInteractingIn(parts.center) || userInteractingIn(parts.left);
}

function releaseEditorPointer() {
    editorPointer = null;
    if (renderAfterEditorPointer) render();
}

function wizardArgs() {
    const spec = state.wizardSpec;
    const selected = Object.fromEntries(WIZARD.slice(0, state.wizard.index)
        .map(([key]) => [key, state.wizard.answers[key]]).filter(([, value]) => value));
    return {
        brief: {
            channel: spec.channel,
            genre: spec.genre,
            subgenre: spec.subgenre,
            tags: tagValues(spec.tags),
            idea: spec.seed,
            rules: spec.rules || "",
            goal: Number(spec.goal),
            chapter_size: Number(spec.chapter_size),
            writing_style: state.writingStyle,
        },
        selected,
    };
}

// 侧栏按钮不会触发表单自身的校验。
function validOpeningGoal(scope) {
    return document.querySelector(`input[list="goal-${scope}"]`)?.reportValidity() ?? true;
}

function requestWizard(plan) {
    if (!validOpeningGoal("wizard")) return;
    if (!state.configured && !state.mock) return openModelCenterForConnection();
    const wizard = state.wizard;
    const stage = WIZARD[wizard.index]?.[0];
    if (!plan && !stage) return;
    const brief = wizardArgs();
    void runAI("wizard", plan ? "开书方案" : "向导候选", () => onOpening("wizard"), async () => {
        const args = plan ? brief : {...brief, stage};
        const response = await call(plan ? "wizardPlan" : "wizardOptions", {...args, model:currentModel()});
        if (state.wizard !== wizard || JSON.stringify(brief) !== JSON.stringify(wizardArgs())) return;
        if (plan) {
            wizard.plan = response.plan || response;
            wizard.token = response.token;
        } else if (stage === WIZARD[wizard.index]?.[0]) {
            wizard.options = list(response.options || response);
        }
    });
}

function pickWizard(text) {
    const key = WIZARD[state.wizard.index]?.[0];
    if (!key || !text?.trim()) return;
    state.wizard.answers[key] = text.trim();
    state.wizard.index += 1;
    state.wizard.options = [];
    state.wizard.plan = null;
    state.wizard.token = null;
    state.wizard.custom = "";
    render();
}

async function sendChat(chat, message, retry, goal, style, ctx = {}, fastPropose = false) {
    const response = await call("chat", { sid: chat.sid, message, goal, retry, writing_style:style, model: currentModel() }, ctx);
    chat.sid = response.sid;
    chat.framework = response.framework || chat.framework;
    chat.retry = Boolean(response.failed && response.sid);
    chat.error = response.failed ? (response.error || "这次对话没有收到完整回复。") : "";
    if (response.reply) {
        chat.messages.push({ author: false, text: response.reply });
        chat.changed = true;
    }
    if (response.failed) throw new Error(chat.error);
    if (fastPropose && chat.sid) {
        const planRes = await call("adoptChat", { sid: chat.sid, goal, preview: true, writing_style: style, model: currentModel() }, ctx);
        if (state.writingStyle === style) chat.plan = planRes.plan;
    }
}

function chatGoal(chat) {
    return Number(chat.goal || platformDefaults(chat.channel).goal);
}

function queueChat(message, retry = false, fastPropose = false) {
    const chat = state.chat;
    if (!validOpeningGoal("chat")) return;
    const goal = chatGoal(chat);
    const style = state.writingStyle;
    if (inBackground("chat")) return;
    if (!state.configured && !state.mock) return openModelCenterForConnection();
    chat.error = "";
    if (!retry) {
        chat.messages.push({author:true,text:message});
        chat.composer="";
        chat.plan=null;
        chat.changed=true;
    }
    return runAI("chat", fastPropose ? "直出立项书" : "AI 对话", () => onOpening("chat") && state.chat===chat,
        (ctx) => sendChat(chat,message,retry,goal,style,ctx,fastPropose));
}

function openModelCenterForConnection() {
    if (!inModels()) clickActions["open-models"]();
}

function updateModelCatalog(data) {
    if (data?.hub) state.hub = data.hub;
    if (data?.models) state.models = list(data.models);
    if (data?.cost_estimate && state.project && data.pid === state.project.id) {
        state.project.cost_estimate = data.cost_estimate;
    }
}

function catalogRequest(method, args, onSuccess) {
    return performRequest(method, args, result => {
        updateModelCatalog(result);
        onSuccess(result);
    });
}

function updateModelConnection(data) {
    updateModelCatalog(data);
    if (data?.settings) {
        state.settings = data.settings;
        state.configured = Boolean(data.settings.configured);
    }
}

function diagnosticEvent(row, showTrace = false) {
    const eventLabels = {
        task_start: "任务开始", task_started: "任务开始", task_resume: "断点继续", task_resumed: "断点继续",
        step_start: "开始步骤", step_started: "开始步骤", step_saved: "保存进度", step_completed: "步骤完成",
        step_failed: "步骤失败", task_failed: "任务停止", task_finished: "任务结束", task_completed: "任务完成",
        retry: "自动重试", step_retry: "自动重试", delivery_failed: "导出失败", api_error: "操作失败",
        retry_scheduled: "自动重试", checkpoint_saved: "保存断点", expansion_attempt: "扩充偏短正文", compression_attempt: "调整正文长度",
        candidate_reused: "沿用已保存候选", api_failed: "模型请求失败", saved_task: "作品库断点",
        repair_scheduled: "安排返修", operation_failed: "操作未完成", app_opened: "启动",
        provider_fallback: "切换备用服务", secondary_review: "第二模型复核",
        delivery_pending: "正文已完成，交付受阻", delivery_saved: "交付已完成", api_attempt: "AI 调用账本",
    };
    const stepLabels = {
        complete_master: "总纲与分卷", plan_audit: "总纲交叉验收", outline: "章纲", write: "正文",
        plot_audit: "剧情审核", plot_recheck: "剧情复核", draft: "草稿", repair: "返修",
        ending_audit: "完结核对", submission_audit: "签约预审", delivery: "导出",
    };
    const date = new Date(row.at || "");
    const time = Number.isNaN(date.getTime()) ? asText(row.at) : date.toLocaleString("zh-CN", { hour12: false });
    const note = [time, Number(row.chapter) > 0 ? "第 " + format(row.chapter) + " 章" : "",
        stepLabels[row.step] || (row.display_name ? "" : asText(row.step)), Number(row.attempt) > 0 ? "第 " + format(row.attempt) + " 次" : "",
        row.task_id ? "任务 " + asText(row.task_id).slice(0,8) : ""].filter(Boolean).join(" · ");
    const timings = [["响应头",row.response_headers_ms],["首段正文",row.first_content_ms],
        ["流式传输",row.stream_ms],["总耗时",row.total_ms]];
    const metrics = [
        row.fit_mode || "",
        !row.fit_mode || row.min_words == null || row.max_words == null ? "" : "验收 " + format(row.min_words) + "–" + format(row.max_words) + " 字",
        row.source_words == null ? "" : "输入 " + format(row.source_words) + " 字",
        row.target_words == null ? "" : "目标 " + format(row.target_words) + " 字",
        row.planned_words == null ? "" : (row.event === "expansion_attempt" ? "预计补写 " : "预计删减 ") + format(row.planned_words) + " 字",
        !row.fit_mode || row.result_words == null ? "" : (row.result_words >= row.source_words ? "实际增加 " : "实际减少 ") + format(Math.abs(row.result_words - row.source_words)) + " 字",
        row.edited_paragraphs == null ? "" : "调整 " + format(row.edited_paragraphs) + " 段",
        row.fit_mode ? (row.code ? "本轮未通过" : "字数通过") : "",
        row.result_words == null ? "" : "结果 " + format(row.result_words) + " 字",
        row.elapsed_ms == null ? "" : "耗时 " + scoreFormat.format(row.elapsed_ms / 1000) + " 秒",
        row.delay_seconds == null ? "" : format(row.delay_seconds) + " 秒后重试",
        ...timings.filter(([,value]) => value != null).map(([key,value]) => key + " " + format(value) + " ms"),
        row.event === "api_attempt" ? [
            { response_received:"已收到响应", failed:"失败", cancelled:"取消" }[row.status] || row.status,
            row.model, row.usage_estimated ? "用量估算" : row.usage_known ? "已返回用量" : "用量未知",
            `输入 ${format(row.input)} / 输出 ${format(row.output)} Token`,
            row.cached_input == null ? "" : `输入缓存命中 ${format(row.cached_input)} Token`,
            row.pricing_unknown ? "模型无定价" : row.cost_cny == null ? "费用未记录" : `估算 ¥${row.cost_cny}`
        ].filter(Boolean).join(" · ") : "",
    ].filter(Boolean).join(" · ");
    const ids = ["trace_id","job_id","run_id","step_id","request_id","attempt_id"]
        .filter(key => row[key]).map(key => key + " " + row[key]);
    return `<article class="issue">
        <strong>${escape(eventLabels[row.event] || asText(row.event) || "诊断事件")}</strong>
        ${note ? `<p class="hint">${escape(note)}</p>` : ""}
        ${row.message ? `<p>${escape(row.message)}</p>` : ""}
        ${diagnosticHints(row) ? `<p>${escape(diagnosticHints(row))}</p>` : ""}
        ${metrics ? `<p>${escape(metrics)}</p>` : ""}
        ${ids.length ? `<details><summary>关联编号</summary><p class="hint" style="overflow-wrap:anywhere">${ids.map(escape).join("<br>")}</p></details>` : ""}
        ${showTrace ? traceButton(row) : ""}
        ${row.candidate_saved ? '<p class="hint">候选稿已保存在断点。</p>' : ""}
        ${row.trace?.length ? `<details><summary>异常位置</summary><ul>${row.trace.map(frame =>
            `<li>${escape(frame.file)}:${format(frame.line)} ${escape(frame.function)}</li>`).join("")}</ul></details>` : ""}
    </article>`;
}

function diagnosticIncident(rows) {
    const failure = rows.find(row => ["task_failed","step_failed","saved_task","operation_failed","api_failed"].includes(row.event));
    if (!failure) return "";
    const related = failure.step_id ? rows.filter(row => row.step_id === failure.step_id
        && row.at <= failure.at && (!failure.run_id || row.run_id === failure.run_id))
        : failure.task_id ? rows.filter(row => row.task_id === failure.task_id
        && row.chapter === failure.chapter && row.step === failure.step && row.at <= failure.at) : [];
    const lengthAttempts = related.filter(row => ["expansion_attempt", "compression_attempt"].includes(row.event)
        && row.result_words != null).reverse();
    const specific = row => row.code && !["step_failure","unexpected"].includes(row.code);
    const stepStart = related.find(row => row.event === "step_started");
    const thisAttempt = row => !stepStart || row.at >= stepStart.at;
    // API accounting has the task and operation, but may not have a chapter number.
    const api = !failure.step_id && stepStart && rows.find(row => row.event === "api_failed" && specific(row)
        && row.task_id === failure.task_id && row.step === failure.step && row.chapter == null
        && row.at <= failure.at && thisAttempt(row));
    const cause = specific(failure) ? failure : (related.find(row => specific(row) && thisAttempt(row)
        && (!failure.attempt_id || row.attempt_id === failure.attempt_id)) || api || failure);
    const first = lengthAttempts[0], last = lengthAttempts.at(-1);
    const size = last ? [first.source_words,...lengthAttempts.map(row => row.result_words)]
        .filter(value => value != null).map(format).join(" → ") + " 字" : "";
    return `<article class="issue blocking">
        <strong>最近异常${failure.chapter ? " · 第 " + format(failure.chapter) + " 章" : ""}</strong>
        <p>${escape(cause.message)}</p>
        ${diagnosticHints(cause) ? `<p>${escape(diagnosticHints(cause))}</p>` : ""}
        ${size ? `<p>正文长度 ${escape(size)}</p>` : ""}
        ${failure.done != null && failure.total != null ? `<p>已完成 ${format(failure.done)}/${format(failure.total)} 步</p>` : ""}
        ${failure.can_resume ? '<p>可从断点继续。</p>' : ""}
    </article>`;
}

async function showDiagnostics(pid = "", { trace = "", step = "", job = "" } = {}, older = false) {
    let dialog = byId("diagnostics-dialog");
    if (!dialog) {
        dialog = document.createElement("dialog");
        dialog.id = "diagnostics-dialog";
        dialog.setAttribute("aria-labelledby", "diagnostics-title");
        dialog.innerHTML = `<section class="stack">
            <h2 id="diagnostics-title">诊断日志</h2>
            <p class="hint" data-diagnostics-path style="overflow-wrap:anywhere"></p>
            <div data-diagnostics-scope></div>
            <div class="stack" data-diagnostics-events style="max-height:48vh;overflow:auto"></div>
            <div class="form-actions">${button("刷新", "refresh-diagnostics", { tone: "quiet" })}
                ${button("复制诊断", "copy-diagnostics")}
                ${button("打开日志文件夹", "open-diagnostics-folder")}
                ${button("关闭", "close-diagnostics", { tone: "primary" })}</div>
        </section>`;
        document.body.append(dialog);
    }
    const request = ++diagnosticsRequest;
    const target = dialog.querySelector("[data-diagnostics-events]");
    const path = dialog.querySelector("[data-diagnostics-path]");
    const scope = dialog.querySelector("[data-diagnostics-scope]");
    const refresh = dialog.querySelector('[data-action="refresh-diagnostics"]');
    if (pid !== dialog.dataset.project || trace !== dialog.dataset.trace || step !== dialog.dataset.step || job !== dialog.dataset.job) {
        diagnosticPage = null;
        Object.assign(dialog.dataset, { project: pid, trace, step, job });
    }
    dialog.querySelector("h2").textContent = job ? "历史任务日志" : trace ? (step ? "本步骤调用链" : "整条任务调用链") : pid ? "当前作品的诊断日志" : "诊断日志";
    scope.innerHTML = step ? button("查看整个任务", "trace-diagnostics", { tone: "link", attrs: `data-trace="${escape(trace)}"` }) : "";
    if (!diagnosticPage) {
        path.textContent = "";
        target.innerHTML = '<p class="hint" role="status">正在读取日志…</p>';
    }
    refresh.disabled = true;
    if (!dialog.open) dialog.showModal();
    try {
        const filters = { limit: trace || job ? 200 : 60, pid: pid || undefined, job_id: job || undefined,
            trace_id: trace || undefined, step_id: step || undefined };
        const log = await readDiagnosticPage(filters, diagnosticPage, older);
        if (!dialog.open || request !== diagnosticsRequest) return;
        path.textContent = asText(log?.path);
        const changed = log.events !== diagnosticPage?.events;
        diagnosticPage = log;
        if (!changed) return;
        const events = log.events;
        const more = log.has_more ? button("加载更早的记录", "older-diagnostics", { tone: "quiet" }) : "";
        const eventMarkup = row => diagnosticEvent(row, !step && !job && (!trace || row.step_id));
        target.innerHTML = events.length ? diagnosticIncident(events) + events.map(eventMarkup).join("") + more :
            '<p class="hint">暂无诊断记录。</p>';
    } catch (error) {
        if (dialog.open && request === diagnosticsRequest) {
            path.textContent = error.message || "无法读取诊断日志。";
            if (!diagnosticPage) target.innerHTML = "";
        }
    } finally {
        if (request === diagnosticsRequest) refresh.disabled = false;
    }
}

const copyTimers = new WeakMap();

async function copyText(text, triggerEl = null) {
    try {
        if (!navigator.clipboard) throw new Error("clipboard");
        await navigator.clipboard.writeText(text);
    } catch {
        const fallback=document.createElement("textarea");
        fallback.value=text;
        fallback.className="clipboard-field";
        (document.querySelector("dialog:modal") || document.body).append(fallback);
        fallback.select();
        const copied=document.execCommand("copy");
        fallback.remove();
        if (!copied) return showNotice("剪贴板暂不可用，可选中文字后按 Ctrl+C。",true);
    }
    if (triggerEl && triggerEl.isConnected && triggerEl.matches("button:not(.fc-tag-chip)")) {
        clearTimeout(copyTimers.get(triggerEl));
        if (triggerEl.dataset.copyOrig === undefined) triggerEl.dataset.copyOrig = triggerEl.innerHTML;
        triggerEl.textContent = "✓ 已复制";
        triggerEl.classList.add("is-copied");
        copyTimers.set(triggerEl, setTimeout(() => {
            if (triggerEl.isConnected && triggerEl.dataset.copyOrig !== undefined) {
                triggerEl.innerHTML = triggerEl.dataset.copyOrig;
                delete triggerEl.dataset.copyOrig;
            }
            triggerEl.classList.remove("is-copied");
        }, 1500));
    }
    showNotice("已复制到剪贴板。");
}

function providerCredentials(values, isNew = false) {
    return {
        base_url: String(values?.get(isNew ? "new-provider-url" : "provider-base-url") || "").trim(),
        key: String(values?.get(isNew ? "new-provider-key" : "provider-key") || ""),
    };
}

function saveProviderConfig(provider, values) {
    return call("saveProvider", {
        provider, ...providerCredentials(values),
        custom_models: String(values.get("provider-custom-models") || "").trim(),
        remember: true,
    });
}

function providerFormSelector(provider) {
    return provider === "__new__" ? 'form[data-form="add-provider"]'
        : `form[data-form="save-provider"][data-provider="${CSS.escape(provider)}"]`;
}

function providerFormValues(provider) {
    const form = parts.center.querySelector(providerFormSelector(provider));
    return form ? new FormData(form) : null;
}

function providerOperation(provider, pending, failure, operation) {
    if (pending) {
        state.providerFeedback = { provider, tone: "info", text: pending };
        render();
    }
    return perform(operation, error => {
        if (failure) state.providerFeedback = { provider, tone: "bad", text: failure(error) };
    });
}

function testProviderConnection(el, single = false) {
    const provider = el.dataset.provider || state.selectedProvider;
    const model = single ? String(el.dataset.model || "").trim() : "";
    if (single && (!provider || !model)) return;
    const values = single ? null : providerFormValues(provider);
    const pending = single ? `⏳ 正在测试模型 ${model} 的连通性…` : "⏳ 正在保存配置并测试连通，请稍候…";
    const failure = error => single
        ? `❌ 模型 ${model} 连通失败：${error?.message || "请检查上游渠道"}`
        : `❌ 连通失败：${error?.message || "请检查接口地址、模型 ID 与 API Key"}`;
    if (!single) state.modelDiscovery = null;
    return providerOperation(provider, pending, failure, async () => {
        if (values) updateModelConnection(await saveProviderConfig(provider, values));
        const res = await call("testProvider", single ? { provider, model } : { provider });
        const elapsed = format(res.latency_ms);
        if (!single && res.discovery) {
            updateModelCatalog(res);
            openModelPicker(provider, res.discovery);
            const text = `目录连接成功，找到 ${format(res.discovery.chat_count)} 个对话模型。请勾选并确认保留。`;
            state.providerFeedback = { provider, tone: "ok", text };
            showNotice(text);
            return;
        }
        const text = single ? `模型 ${res.model} 连通成功（耗时 ${elapsed} ms）`
            : `模型 ${res.model} 连通成功（耗时 ${elapsed} ms），已保留原选择。` +
                (res.discovery_error || (res.chat_count != null ? `目录中有 ${format(res.chat_count)} 个对话模型。` : ""));
        state.providerFeedback = { provider, tone: res.discovery_error ? "info" : "ok", text };
        showNotice(single ? `模型 ${res.model} 连通成功（${elapsed} ms）` : text);
    });
}

function acceptCurrentProject(pid, project) {
    if (state.project?.id === pid && state.project.revision <= project.revision) makeProject(project);
}

function startProjectTask(method, selection) {
    const {id:pid, revision} = state.project;
    return performRequest(method, {pid, revision, ...selection, model:currentModel()}, job => {
        state.job = job;
    });
}

function runProjectReview(project, key, label, method, extraArgs, onResult) {
    return runAI(key, label,
        () => state.project?.id === project.id && (state.workspace === "assessment" || inWriting() && state.editor === "monitor"),
        async (ctx) => {
            const { id: pid, revision } = project;
            const result = await call(method, { pid, revision, ...extraArgs, model: currentModel() }, ctx);
            acceptCurrentProject(pid, result);
            onResult?.(result);
        });
}

const clickActions = {
    "thread-action": el => void perform(async () => {
        const op = el.dataset.op;
        let due;
        if (op === "postpone") {
            const field = el.closest(".thread-actions")?.querySelector("[data-postpone-due]");
            due = Number(field?.value || 0);
            if (!Number.isInteger(due) || due < 1) return showNotice("请输入有效章号。");
        }
        const saved = await call("threadAction", { pid: state.project.id, id: el.dataset.id, action: op, ...(due ? { due } : {}) });
        if (saved) { makeProject(saved); render(); showNotice("伏笔状态已更新。"); }
    }),
    "recalibrate-threads": () => void perform(async () => {
        const {id: pid, revision} = state.project;
        const preview = await call("recalibrateThreads", {pid, apply:false, revision});
        const lines = preview.planned.map(item => item.desc + " · " + item.reason);
        lines.push(...preview.orphans.map(id => "清理失效覆盖 · " + id));
        if (!lines.length) return showNotice("当前伏笔无需重校准。");
        if (!window.confirm(lines.join("\n") + "\n确认应用本次重校准？")) return;
        await call("recalibrateThreads", {pid, apply:true, revision});
        if (state.project?.id === pid) makeProject(await call("open", {pid}));
    }),
    "facts-more": () => { state.factPageSize = (state.factPageSize || 30) + 30; render(); },
    "copy-length-candidate": (el) => copyText(el.closest("details").querySelector("[data-length-candidate]").textContent, el),
    bootstrap: () => { void boot(); },
    "notice-undo": () => {
        const fn = noticeUndoHandler;
        noticeUndoHandler = null;
        dismissNotice();
        if (typeof fn === "function") fn();
    },
    "toggle-left-drawer": () => {
        state.drawer = state.drawer === "left" ? "" : "left";
        syncDrawerState();
    },
    "close-drawers": () => {
        state.drawer = "";
        syncDrawerState();
    },
    theme: () => {
        const dark = document.documentElement.dataset.theme !== "dark";
        inkflowFx.revealTheme(() => applyTheme(dark));
        try { localStorage.setItem("appearance", dark ? "dark" : "light"); } catch { /* Storage may be disabled. */ }
    },
    new: () => { if (confirmNavigation()) { state.drawer = ""; clearProject({ freshOpening: true }); } },
    "shelf-type": (el) => {
        state.shelfType=el.dataset.val;
        if (!state.project && !inModels()) {
            state.page=state.shelfType==="short_story" ? "short_story" : "quick";
            render();
        } else renderLeft();
    },
    "copy-reply": async (el) => {
        const reply=el.closest("[data-copy-reply]");
        const selection=window.getSelection();
        const selected=selection?.type==="Range" && reply.contains(selection.anchorNode)
            && reply.contains(selection.focusNode) ? selection.toString().trim() : "";
        const text=selected || reply.querySelector("[data-copy-content]").textContent;
        await copyText(text, el);
    },
    "reader-mode": () => { state.reader.reading = !state.reader.reading; render(); },
    "reader-focus": (el) => {
        state.reader.focus = !state.reader.focus;
        const active = Boolean(inWriting() && state.editor === "body" && state.reader.focus);
        document.body.classList.toggle("reader-focus", active);
        const btn = el || parts.center.querySelector("[data-focus-btn]");
        if (btn) btn.textContent = state.reader.focus ? "退出专注" : "专注";
        syncTabPills(parts.center);
    },
    immersive: (el) => {
        const turningOn = !state.immersive;
        state.immersive = turningOn;
        if (turningOn) {
            // 沉浸就是来读的：顺手把源码切到排好版的正文页。
            state.immersivePrevReading = state.reader.reading;
            if (state.editor === "body" && !state.reader.reading) {
                state.reader.reading = true;
                render();
            }
        } else if (typeof state.immersivePrevReading === "boolean") {
            const restore = state.immersivePrevReading;
            state.immersivePrevReading = null;
            if (state.editor === "body" && state.reader.reading !== restore) {
                state.reader.reading = restore;
                render();
            }
        }
        applyImmersive();
        if (el) swapText(el, state.immersive ? "退出沉浸" : "沉浸阅读");
    },
    "facts-filter": (el) => {
        state.factsFilter = el.dataset.val;
        render();
        parts.center.querySelector('[data-action="facts-filter"][aria-selected="true"]')?.focus({ preventScroll: true });
    },
    "logs-filter": (el) => {
        state.logsFilter = el.dataset.val;
        const logs = el.closest("[data-run-logs]");
        logs.outerHTML = logsMarkup();
        void refreshLogErrors();
        parts.center.querySelector('[data-action="logs-filter"][aria-selected="true"]')?.focus({ preventScroll: true });
    },
    "older-errors": () => void refreshLogErrors(true),
    "open-logs": (el) => {
        state.logsFilter = "errors";
        clickActions.workspace(el, "logs");
    },
    "freeze-legacy": () => {
        if (!state.project || state.pending || inFlight()) return;
        void performRequest("freezeLegacyChapters", { pid: state.project.id }, res => {
            if (res?.project) makeProject(res.project);
            showNotice(`已锁定前 ${format(res?.frozen || 0)} 章旧版存量基线，现在可直接点击「继续写作」从下一章续写。`);
        });
    },
    "abandon-revision": (el) => {
        const p = state.project;
        const task = taskOf();
        if (!p || state.pending || inFlight() || p.edit_revision?.status !== "pending") return;
        const edit_revision_id = p.edit_revision.id;
        const owned = task?.edit_revision_id === edit_revision_id;
        const task_id = owned ? task?.id : p.edit_revision.task_id;
        if (!asText(edit_revision_id).trim() || !asText(task_id).trim() || !Number.isSafeInteger(p.revision)) {
            return showNotice("缺少修订或任务标识，请刷新后重试。", true);
        }
        if (!requireArm(el, "确认退出修订？")) return;
        void performRequest("abandonRevision", {
            pid: p.id, project_revision: p.revision, edit_revision_id, task_id,
        }, proj => {
            state.job = null;
            makeProject(proj);
            showNotice("已退出修订模式，保留已完成修改并解锁作品。");
        });
    },
    "assess-manuscript": () => {
        if (state.dirty || state.specDirty) return showNotice("请先保存当前修改。",true);
        if (blocksResume() && !window.confirm("新的评估将替换当前未完成任务的断点。继续？")) return;
        const scope = parts.center.querySelector("#manuscript-scope")?.value;
        if (scope) void startProjectTask("assessManuscript", {scope});
    },
    "review-opening": (el) => {
        if (!state.configured && !state.mock) return openModelCenterForConnection();
        const p = state.project;
        const sampleSize = Number(el.dataset.sampleSize) === 3 ? 3 : OPENING_SAMPLE_CHAPTERS;
        void runProjectReview(p, reviewKey(p.id), `前 ${sampleSize} 章开篇评估`, "reviewOpening",
            { sample_size: sampleSize });
    },
    "review-submission": () => {
        if (!state.configured && !state.mock) return openModelCenterForConnection();
        const p = state.project;
        showNotice("已启动当前稿件的抽检，可在后台评估时停止生成。");
        void runProjectReview(p, submissionKey(p.id), "作品签约预审", "reviewSubmission", {}, result => {
            const report = result?.submission_review;
            const final = report?.score?.final_score;
            const label = result?.review_passes?.submission ? "正文达标" : report?.status === "needs_revision" ? "正文待修订" : "正文待核实";
            showNotice(`完本抽检 · ${label}${Number.isFinite(final) ? "（"+scoreFormat.format(final)+" 分）" : ""}`);
        });
    },
    "cancel-ai": (el) => {
        const key = String(el.dataset.key || "").trim();
        if (key) cancelAI(key);
    },
    "clear-cooldowns": () => void catalogRequest("clearCooldowns", {}, res => {
        showNotice(res?.cleared ? `已清空 ${format(res.cleared)} 个冷却中的模型，立刻恢复首选路由。` : "当前无冷却模型，所有通道已就绪。");
    }),
    "dismiss-idea": (el) => {
        const id = String(el.dataset.id || "").trim();
        if (!id) return;
        const batch = state.ideas;
        const idx = batch.results.findIndex((item) => item.id === id);
        const removed = idx >= 0 ? batch.results[idx] : null;
        batch.results = batch.results.filter((item) => item.id !== id);
        const wasSelected = state.spec?.idea_id === id;
        if (wasSelected) state.spec = proposalSpec(null);
        void call("dismissIdea", { idea_id: id }).catch(() => {});
        render();
        if (removed) {
            showNotice(`已移除灵感「${short(removed.title, 14)}」`, {
                undoLabel: "撤销",
                onUndo: () => {
                    if (state.ideas !== batch) return;
                    batch.results.splice(Math.min(idx, batch.results.length), 0, removed);
                    if (wasSelected) chooseIdea(removed.id);
                    else render();
                },
            });
        }
    },
    "retry-ideas-model": (el) => {
        const model = String(el.dataset.model || "").trim();
        if (!model || inBackground("ideas") || state.pending) return;
        const form = parts.center.querySelector('form[data-form="generate-ideas"]');
        const picker = form?.querySelector('select[name="call-model"]');
        if (picker) picker.value = model;
        if (form) form.requestSubmit();
        else render();
    },
    "fix-health-flag": (el) => {
        const p = state.project;
        if (!p || state.pending || inFlight()) return;
        if (!state.configured && !state.mock) return openModelCenterForConnection();
        const code = String(el.dataset.code || "").trim();
        const cap = Number(el.dataset.cap || 0);
        const count = Number(el.dataset.count || 0);
        if (!code) return;
        if (code === "split_titles") {
            void runAI("health-fix:" + p.id, "重写独立章名", () => state.project?.id === p.id, async (ctx) => {
                const res = await call("fixHealthFlag", { pid: p.id, code, model: currentModel() }, ctx);
                if (state.project?.id !== p.id) return;
                if (res?.project) makeProject(res.project);
                showNotice(`✨ 已为 ${format(res?.count || 0)} 章重写独立网文章名（已自动备份快照，零正文改动）。`);
            });
            return;
        }
        if (!confirmBulkInPlaceEdit(count)) return;
        void runAI("health-fix:" + p.id, "定位评估问题", () => state.project?.id === p.id, async (ctx) => {
            const res = await call("fixHealthFlag", { pid: p.id, code, cap: cap || undefined, model: currentModel() }, ctx);
            if (res?.project && state.project?.id === p.id) showProject(res.project);
            if (res?.project?.start_error) throw new Error(res.project.start_error);
            const skipped = res?.skipped ? `另有 ${format(res.skipped)} 章未定位或已锁定。` : "";
            if (state.project?.id === p.id) showNotice(`已备份快照并启动 ${format(res?.count || 0)} 章定点修补。${skipped}`);
        });
    },
    "export-short": el => void perform(async () => {
        const saved=await call("exportShortStory",{pid:state.project.id,format:"txt"});
        if (saved?.contents) {
            const bytes=Uint8Array.from(atob(saved.contents),c=>c.charCodeAt(0));
            downloadFile(saved.name,new Blob([bytes],{type:"text/plain;charset=utf-8"}));
        }
        if (saved) showNotice("整篇稿件已导出。");
    }),
    "continue-imported": () => {
        const project=state.project;
        if (!project || inFlight() || blocksResume()) return;
        if (state.dirty || state.specDirty) return showNotice("请先保存当前修改。",true);
        const target=Number(document.getElementById("continuation-target").value);
        void runAI(editorKey(project.id),"逆向建档续写",()=>state.project?.id===project.id,async ctx=>{
            await call("continueImported",{pid:project.id,revision:project.revision,target,model:currentModel()},ctx);
            showNotice("续写已开始，可在写作任务中查看。");
        });
    },
    "generate-delivery": () => handleFormalDelivery("export"),
    "verify-delivery": () => handleFormalDelivery("verifyDelivery"),
    "open-delivery": () => handleFormalDelivery("openDelivery"),
    "export-reader": (el) => {
        void perform(async () => {
            const saved = await call("exportReader", exportArgs(el));
            if (saved?.text) downloadFile(saved.name, new Blob([saved.text], { type: "text/plain;charset=utf-8" }));
            if (saved) showNotice("TXT 已导出，可作本地备份。请按投稿页面要求另存所需格式。");
        });
    },
    "export-fanqie-docx": exportFanqieDocx,
    "export-signing": exportFanqieDocx,
    "mark-published-through": () => {
        const p = state.project;
        if (!p || inFlight() || state.pending) return;
        const writtenCount = projectInfo(p).written;
        if (!writtenCount) return showNotice("当前还没有已写正文，暂无需锁定已发布章节。", true);
        state.publishLockOpen = !state.publishLockOpen;
        render();
        if (state.publishLockOpen) {
            const inp = parts.center.querySelector('input[name="pub-upto"]');
            inp?.focus();
            inp?.select();
        }
    },
    "close-published-lock": () => {
        state.publishLockOpen = false;
        render();
    },
    "unlock-published-all": () => {
        const p = state.project;
        if (!p || inFlight() || state.pending) return;
        void performRequest("markPublishedThrough", { pid: p.id, revision: p.revision, chapter_number: 0 }, res => {
            state.publishLockOpen = false;
            if (res?.project) makeProject(res.project);
            showNotice("已解除已发布章节只读锁定。");
        });
    },
    "chat-channel": (el) => {
        const channel = el.dataset.channel;
        if (channel === state.chat.channel) return;
        Object.assign(state.chat, { channel, plan: null });
        render();
    },
    "open-fanqie-card": () => {
        if (!inWriting() || state.editor !== "spec") {
            if (state.dirty && !confirmNavigation()) return;
            if (state.dirty) setChapterDraft();
            state.workspace = "writing";
            state.editor = "spec";
            render();
        }
        revealFanqieCard()?.scrollIntoView({behavior:"smooth", block:"start"});
    },
    "copy-fanqie-val": el => copyCardValue(el.dataset.val, el),
    "copy-fanqie-field": el => {
        const target = el.dataset.target;
        const form = parts.center.querySelector('[data-form="save-fanqie-card"]');
        return copyCardValue(target && form?.querySelector(`[name="${CSS.escape(target)}"]`)?.value, el);
    },
    "copy-fanqie-all": async (el) => {
        const card = state.project?.fanqie_card || {};
        const form = parts.center.querySelector('[data-form="save-fanqie-card"]');
        const read = (name, fallback) => {
            const el = form?.querySelector(`[name="${name}"]`);
            return el ? String(el.value || "").trim() : String(fallback || "").trim();
        };
        const title = read("fc-title", card.title || state.project?.title);
        const channel = read("fc-channel", card.channel);
        const category = read("fc-category", card.category || state.project?.genre);
        const cover = read("fc-cover", card.cover_prompt);
        if (isStory(state.project)) {
            const storyText = [
                `【短故事书名】${title}`,
                `【题材类型】${category}`,
                `【封面生图提示词（竖版3:4 · 600×800）】\n${cover}`,
            ].join("\n");
            await copyText(storyText, el);
            return;
        }
        const defaultTags = list(card.sub_tags).map((r) => `${r.slot}：${r.tag}`).join(" · ");
        const tags = read("fc-tags", defaultTags);
        const p1 = read("fc-p1", card.protagonist_1);
        const p2 = read("fc-p2", card.protagonist_2);
        const blurb = read("fc-blurb", card.blurb);
        const leads = [p1, p2].filter(Boolean).join(" / ") || "（请补充）";
        const fullText = [
            `【书名】${title}（${title.length}/15字）`,
            `【目标频道】${channel}`,
            `【主分类（签约后不可改）】${category}`,
            `【副标签（最多2个）】${tags}`,
            `【主角名（≤5字）】${leads}`,
            `【作品简介（${blurb.length}/500字）】\n${blurb}`,
            `【封面生图提示词（竖版3:4 · 600×800）】\n${cover}`,
        ].join("\n");
        await copyText(fullText, el);
    },
    "polish-fanqie-card": () => {
        if (!state.configured && !state.mock) return openModelCenterForConnection();
        const p = state.project;
        if (!p) return;
        revealFanqieCard();
        state.fanqieFeedback = { pid: p.id, tone: "info", text: "⏳ 正在生成简介、副标签与封面提示词…" };
        void runAI(
            fanqieKey(p.id),
            "建书卡 AI 润色",
            () => state.project?.id === p.id && inWriting() && state.editor === "spec",
            async (ctx) => {
                try {
                    const updated = await call("polishFanqieCard", { pid: p.id, model: currentModel() }, ctx);
                    acceptCurrentProject(p.id, updated);
                    state.fanqieFeedback = { pid: p.id, tone: "ok", text: "✅ 建书信息卡已完成 AI 润色，并已同步更新作品简介。" };
                    showNotice("建书信息卡已完成 AI 润色。");
                } catch (err) {
                    if (err?.name !== "AbortError" && !/操作已取消/.test(String(err?.message || ""))) {
                        state.fanqieFeedback = { pid: p.id, tone: "bad", text: `❌ 建书卡 AI 润色失败：${err?.message || "请重试或切换模型"}` };
                    } else {
                        state.fanqieFeedback = null;
                    }
                    throw err;
                }
            },
        );
    },
    "apply-fanqie-title": (el) => {
        const newTitle = String(el.dataset.title || "").trim();
        if (!state.project || !newTitle || inFlight()) return;
        const prevTitle = state.project.title;
        const pid = state.project.id;
        void performRequest("applyFanqieTitle", {pid, title:newTitle}, updated => {
            if (updated) {
                makeProject(updated);
                state.fanqieFeedback = { pid: updated.id, tone: "ok", text: `✅ 书名已更新为「${newTitle}」（${newTitle.length}/15 字）。` };
                showNotice(`书名已更新为「${newTitle}」`, prevTitle && prevTitle !== newTitle && !profilesTitleHasError(prevTitle) ? {
                    undoLabel: "恢复原名",
                    onUndo: () => void performRequest("applyFanqieTitle", {pid, title:prevTitle}, reverted => {
                        if (reverted) makeProject(reverted);
                        showNotice(`已恢复原书名「${prevTitle}」。`);
                    }),
                } : false);
            }
        });
    },
    "load-versions": () => {
        if (!state.project) return;
        const pid = state.project.id;
        void call("projectVersions", { pid }).then((res) => {
            state.versionsPid = pid;
            state.versions = list(res?.versions);
            if (state.project?.id === pid && !userInteractingIn(parts.center)) render();
        }).catch(() => {});
    },
    "restore-version": (el) => {
        const name = el.dataset.version;
        if (!state.project || !name || inFlight()) return;
        if (!requireArm(el, "再点确认回滚")) return;
        void perform(async () => {
            const restored = await call("restoreVersion", { pid: state.project.id, revision: state.project.revision, name });
            if (restored) {
                state.versionsPid = null;
                state.versions = [];
                state.job = null;
                showProject(restored);
                void refreshShelfJobs();
                showNotice("已回滚到所选历史快照（回滚前版本已自动存档）。");
            }
        });
    },
    "fix-ending-hard": () => repairAuditFindings("ending"),
    "fix-submission-hard": () => repairAuditFindings("submission"),
    "open-submission-report": () => openAssessmentDetail("submission"),
    "open-review-check": el => openAssessmentDetail(el.dataset.gate),
    "apply-all-audit-fixes": (el) => {
        const scope = el.dataset.auditScope;
        const container = el.closest("[data-audit-findings]");
        if (!container) return;
        const opening = ["opening", "opening3", "opening10"].includes(scope);
        const issues = opening || scope === "submission" ? list(reportFor(state.project, scope)?.issues) : [];
        const all = [...container.querySelectorAll('input[type="checkbox"][data-full-finding]')]
            .map(box => Number(box.dataset.fullFinding)).filter(i => issues[i]);
        const hard = all.filter(i => issues[i].severity === "blocking");
        const indices = hard.length ? hard : all.filter(i => opening || Number(issues[i].chapter || 999) <= 10);
        if (!indices.length) return showNotice("没有可自动定位的局部建议（阻断项或前 10 章建议）。");
        applyAuditRevision(scope, { issue_indices: indices, edit_scope: "paragraph" });
    },
    import: () => {
        if (!confirmNavigation()) return;
        const dialog = byId("import-file-dialog");
        if (!dialog.open) dialog.showModal();
    },
    "open-models": () => {
        state.modelDiscovery = null;
        if (inModels()) {
            state.workspace = "writing";
            render();
            return;
        }
        if (!confirmNavigation()) return;
        state.drawer = "";
        state.workspace = "models";
        render();
        void call("providerHub").then((res) => {
            updateModelCatalog(res);
            if (inModels() && !userInteractingIn(parts.center)) render();
        }).catch(() => {});
    },
    "close-models": () => {
        state.modelDiscovery = null;
        state.workspace = "writing";
        render();
    },
    "select-provider": (el) => {
        state.selectedProvider = el.dataset.provider || "gemini";
        state.providerFeedback = null;
        state.modelDiscovery = null;
        render();
    },
    "toggle-key-visibility": (el) => {
        const target = el.dataset.target;
        const form = el.closest("form");
        const inputEl = target && form ? form.querySelector(`input[name="${CSS.escape(target)}"]`) : null;
        if (!inputEl) return;
        inputEl.type = inputEl.type === "password" ? "text" : "password";
    },
    "discover-provider-models": (el) => {
        const provider = el.dataset.provider || state.selectedProvider;
        const isNew = provider === "__new__";
        const credentials = providerCredentials(providerFormValues(provider), isNew);
        const failure = error => `❌ 探测模型目录失败：${error?.message || "请检查接口地址与 API Key"}`;
        state.modelDiscovery = null;
        return providerOperation(provider, "", !isNew && failure, async () => {
            const res = await call("discoverProviderModels", {provider:isNew ? "" : provider, ...credentials});
            const current = providerCredentials(providerFormValues(provider), isNew);
            if (credentials.base_url !== current.base_url || credentials.key !== current.key) {
                throw new Error("连接信息已更改，请重新获取模型目录。");
            }
            openModelPicker(provider, res, true);
            if (!isNew) {
                state.providerFeedback = {
                    provider, tone: "ok",
                    text: `已获取 ${format(res.chat_count)} 个对话模型，确认后保存连接和选择。`,
                };
            }
            showNotice("模型目录已更新，请勾选需要保留的模型。");
        });
    },
    "close-discovered-models": (el) => {
        state.modelDiscovery = null;
        el.closest("[data-discovery-panel]")?.remove();
    },
    "discovery-select-visible": (el) => {
        const target = el.dataset.target;
        const disc = state.modelDiscovery;
        if (!disc || disc.target !== target) return;
        for (const item of visibleModels(disc)) disc.selected.add(item.id);
        render();
    },
    "discovery-clear-selected": (el) => {
        const target = el.dataset.target;
        const disc = state.modelDiscovery;
        if (!disc || disc.target !== target) return;
        disc.selected.clear();
        render();
    },
    "apply-discovered-models": (el) => {
        const target = el.dataset.target;
        const disc = state.modelDiscovery;
        if (!disc || disc.target !== target) return;
        const picked = [...disc.selected];
        if (pickerDisabled(disc)) return;
        if (picked.length > (target === "__new__" ? 60 : 200)) return showNotice("所选模型数量超出上限，请减少勾选。", true);
        if (target === "__new__") {
            const form = parts.center.querySelector('form[data-form="add-provider"]');
            const inputEl = form?.querySelector('input[name="new-provider-models"]');
            if (inputEl) {
                const existing = inputEl.value.split(/[\s,;，、]+/).map((s) => s.trim()).filter(Boolean);
                inputEl.value = [...new Set([...existing, ...picked])].join(", ");
            }
            state.modelDiscovery = null;
            form?.querySelector("[data-discovery-panel]")?.remove();
            showNotice(`已将 ${format(picked.length)} 个勾选模型填入新供应商表单。`);
            return;
        }
        const values = disc.manual && providerFormValues(target);
        return perform(async () => {
            if (values) updateModelConnection(await saveProviderConfig(target, values));
            const res = await call("updateProviderModels", {provider:target, replace_models:picked});
            updateModelCatalog(res);
            state.modelDiscovery = null;
            state.providerFeedback = {
                provider: target,
                tone: "ok",
                text: `✅ 已保留 ${format(picked.length)} 个模型`,
            };
            showNotice(state.providerFeedback.text);
        });
    },
    "remove-provider-model": (el) => {
        const provider = el.dataset.provider || state.selectedProvider;
        const model = String(el.dataset.model || "").trim();
        if (!provider || !model) return;
        void catalogRequest("updateProviderModels", {provider, remove_model:model}, () => {
            state.modelDiscovery = null;
            showNotice(`已从该供应商移除模型 ${model}。`);
        });
    },
    "test-single-model": el => void testProviderConnection(el, true),
    "test-provider": el => testProviderConnection(el),
    "disconnect-provider": (el) => {
        const provider = el.dataset.provider || state.selectedProvider;
        if (!state.settings.provider_disconnect_supported) return showNotice("请重启本地工作台，再断开此服务商。", true);
        if (!requireArm(el, "确认断开并清除密钥？")) return;
        void perform(async () => {
            updateModelConnection(await call("disconnectProvider", { provider }));
            state.modelDiscovery = null;
            state.providerFeedback = { provider, tone: "info", text: "已断开连接。保存新密钥可重新连接。" };
        });
    },
    "delete-provider": (el) => {
        const provider = el.dataset.provider || state.selectedProvider;
        if (!requireArm(el, "确认删除服务商？")) return;
        void catalogRequest("deleteProvider", {provider}, () => {
            state.modelDiscovery = null;
            state.selectedProvider = list(state.hub?.providers)[0]?.id || "deepseek";
            showNotice("自定义服务商已删除。");
        });
    },
    "add-to-pool": (el) => {
        const entry = el.dataset.entry;
        const poolInput = parts.center.querySelector('[name="hub-fallback-pool"]');
        if (!entry || !poolInput) return;
        const items = poolInput.value.split(/[\s,;，、]+/).map((s) => s.trim()).filter(Boolean);
        if (items.includes(entry)) return showNotice(`${entry} 已在降级池中。`);
        items.push(entry);
        poolInput.value = items.join(", ");
        void perform(async () => {
            const res = await call("saveRoleRoutes", { pid: state.project?.id, fallback_pool: poolInput.value });
            updateModelCatalog(res);
            showNotice(`已将 ${entry} 加入降级池并自动保存。`);
        });
    },
    "open-diagnostics": (el) => void showDiagnostics(el.dataset.pid || (el.dataset.val === "project" ? state.project?.id : "")),
    "trace-diagnostics": (el) => void showDiagnostics("", el.dataset),
    "refresh-diagnostics": (el) => {
        const scope = el.closest("dialog").dataset;
        void showDiagnostics(scope.project, scope);
    },
    "older-diagnostics": (el) => {
        const scope = el.closest("dialog").dataset;
        void showDiagnostics(scope.project, scope, true);
    },
    "copy-diagnostics": (el) => {
        const diagnosticRows = diagnosticPage?.events || [];
        if (!diagnosticRows.length) return showNotice("暂无可复制的诊断记录。");
        void copyText(diagnosticRows.map(row => JSON.stringify(row)).join("\n"), el);
    },
    "close-diagnostics": () => byId("diagnostics-dialog")?.close(),
    "dismiss-operation-error": () => { byId("operation-error").hidden = true; },
    "open-diagnostics-folder": async () => {
        try {
            await call("openDiagnostics");
        } catch (error) {
            const path = byId("diagnostics-dialog")?.querySelector("[data-diagnostics-path]");
            if (path) path.textContent = error.message || "无法打开日志文件夹。";
        }
    },
    "pick-idea": (el) => chooseIdea(el.dataset.id),
    "new-chat": () => {
        state.chat = newConversation(state.chat.channel);
        render();
        parts.center.querySelector('textarea[name="chat-message"]')?.focus();
    },
    mode: (el) => {
        if (state.page === el.dataset.val) return;
        state.page = el.dataset.val;
        state.specOpen = false;
        render();
    },
    workspace: (el,mode=el.dataset.val) => {
        if (!state.project || !PROJECT_WORKSPACES.some(([id]) => id === mode)) return;
        state.drawer = "";
        if (mode === state.workspace) {
            syncDrawerState();
            if (mode === "logs") void refreshLogErrors();
            return;
        }
        state.workspace = mode;
        const restoreFocus = el.closest("#left") && parts.left.offsetWidth && window.innerWidth > 680;
        render();
        if (mode === "logs") void refreshLogErrors();
        if (restoreFocus) parts.left.querySelector('.workspace-link[aria-current="page"]')?.focus({ preventScroll: true });
    },
    "assessment-chapter": (el) => {
        state.editor="body";
        clickActions.workspace(el,"writing");
    },
    book: (el) => selectBook(el.dataset.pid),
    "open-source-book": (el) => selectBook(el.dataset.pid),
    "open-replace": () => {
        if (state.dirty) return showNotice("请先保存正文修改，再打开全书批量替换。", true);
        rememberToolOrigin();
        clickActions.editor(null, "replace");
    },
    "close-book-tool": () => {
        const origin = state.toolOrigin;
        state.workspace = origin?.workspace || "writing";
        state.editor = origin?.editor || "monitor";
        state.toolOrigin = null;
        render();
        parts.center.scrollTop = origin?.scroll || 0;
    },
    "open-book-editor": (el) => void openBookEditor(el.dataset.auditScope, Number(el.dataset.chapter) || null, el),
    "apply-audit-revision": (el) => applyAuditRevision(el.dataset.auditScope,
        el.dataset.chapter ? { chapter:Number(el.dataset.chapter) } : {}),
    "apply-one-finding": (el) => applyAuditRevision(el.dataset.auditScope,
        {issue_indices:[Number(el.dataset.index)],locate:el.dataset.anchor !== "chapter_end",model:currentModel()}),
    "apply-full-findings": (el) => {
        const chosen=[...el.closest("[data-audit-findings]").querySelectorAll("[data-full-finding]:checked")]
            .map(item=>Number(item.dataset.fullFinding));
        if (!chosen.length) return showNotice("请先勾选要修改的意见。");
        applyAuditRevision(el.dataset.auditScope,{issue_indices:chosen,edit_scope:el.dataset.editScope || "paragraph"});
    },
    "clear-edit-audit": () => {
        state.bookEdit.auditScope="";
        state.bookEdit.auditChapter=null;
        state.bookEdit.clearAudit=true;
        render();
    },
    "reset-book-editor": () => {
        if (inBackground(editorKey())) return;
        state.bookEdit={...newBookEdit(),target:state.bookEdit.target,batchReplace:state.bookEdit.batchReplace,loaded:true};
        state.bookEdits.set(state.project.id,state.bookEdit);
        state.bookEdit.restart=true;
        render();
    },
    "apply-book-editor": () => {
        const draft=state.bookEdit.draft;
        if (!draft?.plan?.can_apply || planIsStale(draft) || inFlight() || inBackground(editorKey())) return;
        if (!state.configured && !state.mock) return openModelCenterForConnection();
        void perform(async () => {
            const pid=state.project.id;
            const result=await call("editorPrepareReview",{pid,draft_id:draft.id});
            state.bookEdits.delete(pid);
            showProject(result);
            state.bookEdit=newBookEdit();
            state.bookEdits.set(result.id,state.bookEdit);
            state.editor=result.edit_revision?.review_before_commit ? "edit" : "master";
            parts.center.scrollTop=0;
        });
    },
    "review-editor-chapter": el => {
        if (!state.project || state.pending || inFlight()) return;
        const { uid, reviewId, decision } = el.dataset;
        if (decision === "expand" && !requireArm(el, "确认扩大到整章？")) return;
        void performRequest("editorReviewChapter", {pid:state.project.id, uid, review_id:reviewId, decision}, showProject);
    },
    "append-revision-chip": (el) => {
        const input = el.form.elements.namedItem("edit-message");
        const instruction = el.dataset.instruction;
        if (!input.value.split("\n").includes(instruction)) {
            const next = [input.value.trimEnd(), instruction].filter(Boolean).join("\n");
            if (next.length > input.maxLength) return showNotice("改稿指令已达字数上限。", true);
            input.value = next;
            input.dispatchEvent(new Event("input", {bubbles: true}));
        }
        input.focus({preventScroll: true});
        input.setSelectionRange(input.value.length, input.value.length);
    },
    "batch-replace-clear": () => {
        if (state.bookEdit.batchReplace) state.bookEdit.batchReplace.preview = null;
        render();
    },
    "batch-replace-apply": () => {
        const p = state.project;
        const br = state.bookEdit.batchReplace;
        const pv = br?.preview;
        if (!p || !pv || !pv.total_matches || inFlight() || state.pending) return;
        if (state.dirty || state.specDirty) return showNotice("请先保存当前未保存的修改，再执行批量替换。", true);
        void perform(async () => {
            const res = await call("batchReplaceApply", {pid:p.id, revision:pv.revision, ...replacementOptions(pv, true)});
            br.preview = null;
            if (res?.project) showProject(res.project);
            showNotice(`已替换 ${format(res.summary.total_matches)} 处，跳过 ${format(res.summary.skipped_count)} 个已发布或冻结章节。替换前快照已保存。`);
        });
    },
    "delete-book": (el) => {
        const pid = el.dataset.pid;
        const book = state.books.find((entry) => entry.id === pid);
        if (!book || (pid === state.project?.id && !confirmNavigation())) return;
        const bookLabel = labelForBook(book);
        const wasCurrent = pid === state.project?.id;
        void performRequest("deleteProject", { pid }, data => {
            absorbBootstrap(data);
            if (wasCurrent) clearProject();
            showNotice(`「${short(bookLabel, 14)}」已移入最近删除`, {
                undoLabel: "撤销",
                onUndo: () => {
                    void perform(async () => {
                        absorbBootstrap(await call("restoreProject", { pid }));
                        if (wasCurrent) showProject(await call("open", { pid }));
                        showNotice("已恢复作品。");
                    });
                },
            });
        });
    },
    "restore-book": el => void performRequest("restoreProject", { pid: el.dataset.pid }, result => {
        absorbBootstrap(result);
        showNotice("作品已恢复到书库。");
    }),
    "purge-book": (el) => {
        const pid = el.dataset.pid;
        const book = state.trash.find((entry) => entry.id === pid);
        if (!book) return;
        if (!requireArm(el, "再点彻底删除")) return;
        void performRequest("purgeProject", { pid }, result => {
            absorbBootstrap(result);
            showNotice("作品已彻底删除。");
        });
    },
    chapter: (el) => {
        const chooseForAssessment = state.workspace === "assessment" && parts.left.contains(el);
        if ((el.dataset.uid === state.activeChapter && inWriting() && ["body", "outline"].includes(state.editor)) || !confirmNavigation()) return;
        const wasWriting = inWriting();
        state.drawer = "";
        state.activeChapter = el.dataset.uid;
        if (!chooseForAssessment) {
            state.workspace = "writing";
            if (!wasWriting || !["body", "outline"].includes(state.editor)) state.editor = "body";
        }
        resetProjectSpec(state.project);
        setChapterDraft();
        render();
        if (!wasWriting && !chooseForAssessment) parts.center.scrollTop = 0;
    },
    editor: (el, mode = el.dataset.val, afterRender) => {
        if (mode === "edit") return openBookEditor();
        if (state.editor === mode) return;
        if (state.editor === "spec" && mode !== "spec" && state.specDirty) {
            if (!confirmNavigation()) return;
            resetProjectSpec(state.project);
        }
        if (state.dirty && state.editor !== mode) {
            if (!confirmNavigation()) return;
            setChapterDraft();
        }
        state.editor = mode;
        const restoreFocus = el?.matches(".tab") && document.activeElement === el;
        editorPointer = null;
        render();
        parts.center.scrollTop = 0;
        if (restoreFocus) parts.center.querySelector('.tab[aria-selected="true"]')?.focus({ preventScroll: true });
        afterRender?.();
    },
    "add-volume": () => {
        const spec = state.project ? state.projectSpec : state.spec;
        let start = Number(spec.volumes.at(-1)?.end || 0) + 1;
        let end = Math.max(start, Math.ceil(Number(spec.goal) / Number(spec.chapter_size)) || start);
        if (!state.project) {
            end = openingChapterCount(spec);
            const newCount = spec.volumes.length + 1;
            if (end < newCount) return showNotice("分卷数量已达上限。", true);
            if (start > end) {
                const newLength = Math.min(Math.floor(end / newCount), end - spec.volumes.length);
                resizeOpeningVolumes(spec, end - newLength);
                start = end - newLength + 1;
            }
            openingVolumeBounds.delete(spec);
        }
        spec.volumes.push({ title: "第 " + (spec.volumes.length + 1) + " 卷", start, end, arc: "", outcome: "" });
        state.specOpen = true;
        if (state.project) state.specDirty = true;
        render();
    },
    "remove-volume": (el) => {
        const isProj = Boolean(state.project);
        const spec = isProj ? state.projectSpec : state.spec;
        const idx = Number(el.dataset.index);
        const [removed] = spec.volumes.splice(idx, 1);
        openingVolumeBounds.delete(spec);
        if (isProj) state.specDirty = true;
        render();
        if (removed) {
            showNotice(`已移除分卷「${short(removed.title || "分卷", 12)}」`, {
                undoLabel: "撤销",
                onUndo: () => {
                    spec.volumes.splice(Math.min(idx, spec.volumes.length), 0, removed);
                    openingVolumeBounds.delete(spec);
                    if (isProj) state.specDirty = true;
                    render();
                },
            });
        }
    },
    start: (el) => {
        const mode = el.dataset.mode;
        if (!mode) return;
        const assessment = ["full_submission","macro_submission","signing_review","debut_review","short_story_review"].includes(mode);
        if (assessment && (state.dirty || state.specDirty)) return showNotice("请先保存当前修改，再通读全书。", true);
        if ((assessment || mode === "manuscript_audit") && blocksResume()
            && !window.confirm("开始新的复核会替换当前未完成任务的断点。已保存的正文会保留。继续开始？")) return;
        void startProjectTask("start", {mode});
    },
    "fix-duplicate-titles": () => {
        if (inFlight() || !confirmNavigation()) return;
        void perform(async () => {
            const result = await call("fixDuplicateTitles", { pid: state.project.id });
            makeProject(result, { replaceDraft: true });
            const project = state.project;
            state.job = {
                task: project.task,
                phase: project.task?.phase,
                project_revision: project.revision,
                completion: project.completion,
            };
            const changes = list(result.changes);
            const locked = list(result.skipped_locked);
            const summary = changes.length ? "已修复 " + format(changes.length) + " 个重复章名。"
                : locked.length ? "重复章名均已锁定。" : "没有待修复的重复章名。";
            if (locked.length) showNotice(summary + "已跳过锁定章节（第 " + locked.join("、") + " 章）。", { duration: 8000 });
            else showNotice(summary);
        });
    },
    pause: () => void perform(async () => {
        const task = taskOf();
        if (!task?.id || task.state !== "running") return;
        state.job = await call("pause", { pid: state.project.id, task_id: task.id, ...taskVersion(task) });
        showNotice("已请求暂停，当前这一步完成后立即停止并保存断点。");
    }),
    resume: () => void perform(async () => {
        const task = taskOf();
        const options = recoveryOptions(task);
        if (!options) return;
        state.job = await call("resume", { pid: state.project.id, task_id: task.id, ...options, model: currentModel() });
    }),
    "trim-oversize-candidate": () => void perform(async () => {
        const task = taskOf();
        if (!task?.oversize_candidate?.hash || task.finalization_pending) return;
        const options = recoveryOptions(task);
        if (!options) return;
        state.job = await call("resume", { pid: state.project.id, task_id: task.id,
            trim_candidate_hash: task.oversize_candidate.hash, ...options, model: currentModel() });
    }),
    "resolve-plot": (el) => void perform(async () => {
        const task = taskOf();
        const options = recoveryOptions(task);
        if (!options || !task.plot_candidate?.hash || task.finalization_pending) return;
        state.job = await call("resolvePlotCandidate", {pid:state.project.id, task_id:task.id,
            candidate_hash:task.plot_candidate.hash, decision:el.dataset.decision, ...options, model:currentModel()});
    }),
    "accept-oversize-candidate": () => void perform(async () => {
        const task = taskOf();
        if (!task?.oversize_candidate?.hash || task.finalization_pending) return;
        const options = recoveryOptions(task);
        if (!options) return;
        state.job = await call("acceptOversizeCandidate", { pid: state.project.id, task_id: task.id,
            candidate_hash: task.oversize_candidate.hash, ...options, model: currentModel() });
    }),
    "resume-to-finish": () => {
        if (!state.project || taskOf()?.action !== "daily_serial" || inFlight() || !confirmNavigation()) return;
        if (!state.resumeToFinish) return showNotice("请关闭旧工作台，再用 start-web.cmd 启动新版后重试。",true);
        if (!state.configured && !state.mock) return openModelCenterForConnection();
        void perform(async () => {
            const task = taskOf();
            const options = recoveryOptions(task, { switching: true });
            if (!options) return;
            state.job=await call("resumeToFinish",{pid:state.project.id,task_id:task.id, ...options,
                revision:options.project_revision,notes:state.serialNotes.trim(),model:currentModel()});
            state.serialNotes="";
            showNotice("已从当前断点接着写，任务将继续到完本。");
        });
    },
    "chat-retry": () => void queueChat("",true),
    "preview-chat": () => {
        if (!validOpeningGoal("chat")) return;
        const chat=state.chat;
        const style=state.writingStyle;
        void runAI("chat","立项书",() => onOpening("chat") && state.chat===chat,async () => {
            const response = await call("adoptChat", { sid:chat.sid, goal:chatGoal(chat), preview:true, writing_style:style, model:currentModel() });
            if (state.writingStyle===style) chat.plan=response.plan;
        });
    },
    "adopt-chat": (el) => {
        if (!validOpeningGoal("chat")) return;
        const chat=state.chat;
        const origin=viewKey();
        const visible=() => onOpening("chat") && state.chat===chat;
        const style=state.writingStyle;
        const start_mode=el.dataset.startMode;
        if (start_mode && !state.configured && !state.mock) return openModelCenterForConnection();
        void runAI("chat","对话开书",visible,async () => {
            const result=await call("adoptChat",{sid:chat.sid,goal:chatGoal(chat),start_mode,platform_mode:"serial",writing_style:style,model:currentModel()});
            if (!state.pending && viewKey()===origin && state.chat===chat) showProject(result);
            else { updateBook(result); renderLeft(); }
            if (state.chat===chat) state.chat=newConversation(chat.channel);
            if (state.project?.id===result.id) render();
        });
    },
    "wizard-options": () => requestWizard(false),
    "wizard-pick": (el) => {
        const stage=WIZARD[state.wizard.index]?.[0];
        if(stage) pickWizard(wizardOptionText(wizardChoices(stage)[Number(el.dataset.index)]));
    },
    "wizard-back": () => {
        if (!state.wizard.index) return;
        state.wizard.index -= 1;
        const step = WIZARD[state.wizard.index][0];
        state.wizard.custom = state.wizard.answers[step] || "";
        for (const [key] of WIZARD.slice(state.wizard.index)) delete state.wizard.answers[key];
        state.wizard.options = [];
        state.wizard.plan = null;
        state.wizard.token = null;
        render();
    },
    "wizard-plan": () => requestWizard(true),
    "wizard-adopt": (el) => void perform(async () => {
        const start_mode=el.dataset.startMode;
        if (start_mode && !state.configured && !state.mock) return openModelCenterForConnection();
        showProject(await call("adoptPlan", { token: state.wizard.token, start_mode, platform_mode: "serial", model: currentModel() }));
        state.wizard = newWizard();
    }),
};

const submitActions = {
    create: (_form, _values, submitter) => perform(async () => {
        if (state.dirty && !confirmNavigation()) return;
        const draft=state.page==="short_story" ? state.storyDraft : state.spec;
        if (!isStory(draft) && Number(draft?.goal) < minimumGoal(draft?.channel)) {
            return showNotice(`当前创意不符合${draft.channel}要求，请重新选择频道。`, true);
        }
        const start_mode=submitter?.value==="plan" ? "plan_only" : ["daily_serial","finish_work"].includes(submitter?.value) ? submitter.value : undefined;
        const storyNeedsAI = isStory(draft) && (!String(draft?.title || "").trim() || !String(draft?.genre || "").trim() || !String(draft?.seed || "").trim());
        if ((start_mode || storyNeedsAI) && modelSetupNeeded(!start_mode || start_mode === "plan_only" ? ["plan"] : undefined)) return;
        const dup = duplicateBookTitle(draft?.title || "");
        if (dup && !window.confirm(`书库中已存在同名作品《${draft.title.trim()}》，确认再新建一本同名作品吗？`)) return;

        if (storyNeedsAI) {
            state.busyHint = "正在补全作品信息…";
            render();
        }
        const created = await call("create", { ...snapshot(draft), start_mode, platform_mode: "serial", writing_style:isStory(draft) ? "" : state.writingStyle, model: currentModel() });
        if (isStory(draft)) state.storyDraft=null;
        else if (draft.idea_id) resetIdeas();
        else state.spec = proposalSpec(null);
        showProject(created);
    }),
    "daily-serial": (form, values, submitter) => {
        const p = state.project;
        const finish=submitter?.value==="finish";
        const switching = blocksResume();
        if (!p || inFlight() || (switching && !canSwitchSerialBatch(p, projectInfo(p))) || !confirmNavigation()) return;
        if (modelSetupNeeded()) return;
        const task = taskOf();
        const options = switching ? recoveryOptions(task, { switching: true }) : {};
        if (!options) return;
        const checkpoint = switching ? { task_id: task.id, ...options } : {};
        const revision = options.project_revision ?? p.revision;
        const count = Number(submitter?.value || 2);
        const notes = String(values.get("serial-notes") || "").trim();
        return perform(async () => {
            state.job = finish && switching ? await call("resumeToFinish", {pid:p.id, ...checkpoint, revision, notes, model:currentModel()})
                : finish ? await call("start",{pid:p.id,revision:p.revision,mode:"finish_work",notes,model:currentModel()})
                : await call("startDailySerial", { pid: p.id, revision, count, notes, model: currentModel(), ...checkpoint });
            state.serialNotes = "";
            const details = form.querySelector("details");
            if (details) details.open = false;
            showNotice(finish ? (isStory(p) ? "已开始写完整故事。" : "已启动一键完本。")
                : `已启动连载批次（第 ${format(state.job.start)}–${format(state.job.end)} 章）。`);
        });
    },
    "batch-replace-preview": (_form, values) => perform(async () => {
        const p = state.project;
        if (!p) return;
        const br = state.bookEdit.batchReplace || (state.bookEdit.batchReplace = {});
        br.find = String(values.get("br-find") || "");
        br.replace = String(values.get("br-replace") || "");
        br.start = Number(values.get("br-start") || 1);
        br.end = Number(values.get("br-end") || list(p.chapters).length);
        br.includeTitles = values.has("br-titles");
        br.includeOutlines = values.has("br-outlines");
        br.syncNames = values.has("br-sync");
        const request = Symbol();
        br.previewRequest = request;
        br.preview = null;
        const preview = await call("batchReplacePreview", {pid:p.id, ...replacementOptions(br)});
        if (br.previewRequest === request) br.preview = preview;
    }),
    "book-editor": (_form,values,submitter) => {
        const edit=state.bookEdit;
        const pid=state.project.id;
        if (inBackground(editorKey(pid))) return;
        if (!state.configured && !state.mock) return openModelCenterForConnection();
        const answerOnly=submitter?.value === "answer" || values.get("edit-question") != null;
        const field=answerOnly ? "question" : "composer";
        const message=String(values.get("edit-question") ?? values.get("edit-message") ?? "").trim();
        if (!message && (answerOnly || !edit.auditScope)) return;
        const target = edit.target;
        const chosenModel = String(values.get("call-model") || "").trim() || currentModel();
        const args={pid,revision:state.project.revision,
            message:!answerOnly && edit.target ? `${edit.target}：${message}` : message,
            audit_scope:edit.auditScope,chapter:edit.auditChapter,restart:edit.restart,clear_audit:edit.clearAudit,
             model:chosenModel,answer_only:answerOnly};
        edit.sending=message;
        edit[field]="";
        return runAI(editorKey(pid),"AI 改稿",() => onEditor(pid),async (ctx) => {
            try {
                const response=await call("editorSuggest",args,ctx);
                if (response.applied_project) {
                    state.bookEdits.delete(pid);
                    if (state.project?.id === pid) {
                        showProject(response.applied_project);
                        showNotice(response.applied_project.start_error || (response.applied_project.edit_revision?.review_before_commit
                            ? "已确认方案，正在生成改稿对照。"
                            : "修订方案已保存。"), Boolean(response.applied_project.start_error));
                    }
                    return;
                }
                edit.draft=response.draft;
                if (!answerOnly && !edit.draft?.plan && onEditor(pid)) {
                    const history = parts.center.querySelector('[data-details="edit-questions"]');
                    if (history) history.open = true;
                }
                if (!answerOnly && edit.target === target) delete edit.target;
                edit.loaded=true;
                edit.restart=false;
                if (!answerOnly && edit.auditScope===args.audit_scope && edit.auditChapter===args.chapter) {
                    edit.clearAudit=false;
                    edit.auditScope="";
                    edit.auditChapter=null;
                }
            } catch (error) {
                if (!edit[field]) edit[field]=message;
                throw error;
            } finally {
                delete edit.sending;
            }
        });
    },
    "generate-ideas": (_form, values) => {
        if (!state.configured && !state.mock) return openModelCenterForConnection();
        const chosenModel = String(values.get("call-model") || "").trim() || currentModel();
        const channel = String(values.get("channel") || state.ideas.channel);
        const goal = values.get("goal") ?? state.ideas.goal;
        Object.assign(state.ideas, { channel, goal });
        const options = {
            count: 6,
            channel,
            genre: String(values.get("genre") || "").trim(),
            prompt: String(values.get("prompt") || "").trim(),
            goal: Number(goal || platformDefaults(channel).goal),
            chapter_size: SERIAL_PLANNING_WORDS,
            platform_mode: "serial",
            writing_style:state.writingStyle,
            model: chosenModel,
        };
        return runAI("ideas","灵感生成",() => onOpening("quick"),async (ctx) => {
            const response = await call("generateIdeas", options, ctx);
            const ideas = list(response.ideas);
            if (!ideas.length) throw new Error("这次没有收到可用灵感，请重试。");
            if (state.spec.idea_id && onOpening("quick")) {
                state.spec = proposalSpec(null);
                state.specOpen = false;
            }
            state.ideas.results = ideas;
            if (Array.isArray(response.cooldowns) && state.hub) state.hub.cooldowns = response.cooldowns;
            const modelId = name => String(name || "").trim().toLowerCase().split(":").pop();
            if (response.actual_model && chosenModel && modelId(response.actual_model) !== modelId(chosenModel)) {
                const cooling = list(response.cooldowns).some(item => modelId(item?.model) === modelId(chosenModel));
                const source = cooling ? "所选模型冷却中，本次已自动切由" : "本次实际由";
                showNotice(`已生成 ${ideas.length} 条灵感（${source} ${response.actual_model} 完成）。`);
            }
            if (ideas.length < options.count) showNotice(`本次收到 ${ideas.length} 条有效灵感，可直接选用或换一批。`);
        });
    },
    "story-lookup": (_form, values) => perform(async () => {
        const p=state.project;
        const entity=String(values.get("entity") || "").trim();
        const result=await call("storyRecords",{pid:p.id,entity,chapter:Number(values.get("chapter"))});
        if (state.project?.id===p.id) state.storyLookup={...result,pid:p.id,revision:p.revision,entity};
    }),
    "save-submission-log": (_form, values) => perform(async () => {
        if (!state.project) return;
        const pid = state.project.id;
        const result = await call("saveSubmissionLog", {
            pid,
            status: String(values.get("sub-status") || "已投稿").trim(),
            channel: String(values.get("sub-channel") || "网文连载平台").trim(),
            note: String(values.get("sub-note") || "").trim(),
        });
        makeProject(result);
        state.submissionDrafts.delete(pid);
        showNotice("投稿记录已保存。");
    }),
    "save-fanqie-card": (_form, values) => perform(async () => {
        if (!state.project) return;
        const pid = state.project.id;
        const storyMode = isStory(state.project);
        const card = state.project.fanqie_card || {};
        try {
            const result = await call("saveFanqieCard", {
                pid,
                category: String(values.get("fc-category") || "").trim(),
                tags: storyMode ? (list(card.sub_tags).map((r) => `${r.slot}：${r.tag}`).join(" · ")) : String(values.get("fc-tags") || "").trim(),
                protagonist_1: storyMode ? String(card.protagonist_1 || "").trim() : String(values.get("fc-p1") || "").trim(),
                protagonist_2: storyMode ? String(card.protagonist_2 || "").trim() : String(values.get("fc-p2") || "").trim(),
                blurb: storyMode ? String(card.blurb || "").trim() : String(values.get("fc-blurb") || "").trim(),
                cover_prompt: String(values.get("fc-cover") || "").trim(),
            });
            makeProject(result);
            state.fanqieFeedback = { pid, tone: "ok", text: storyMode ? "✅ 短故事建书卡已保存。" : "✅ 作品建书信息卡已保存。" };
            showNotice(storyMode ? "短故事建书卡已保存。" : "作品建书信息卡已保存。");
        } catch (err) {
            state.fanqieFeedback = { pid, tone: "bad", text: `❌ 保存失败：${err?.message || "请检查字段长度"}` };
            throw err;
        }
    }),
    "save-provider": (form, values) => {
        const provider = form.dataset.provider || state.selectedProvider;
        const failure = error => `❌ 保存失败：${error?.message || "请检查输入"}`;
        return providerOperation(provider, "", failure, async () => {
            updateModelConnection(await saveProviderConfig(provider, values));
            state.modelDiscovery = null;
            state.providerFeedback = { provider, tone: "ok", text: "供应商配置已保存。" };
            showNotice("供应商配置已保存。");
        });
    },
    "add-provider": (form, values) => catalogRequest("addProvider", {
        name: String(values.get("new-provider-name") || "").trim(),
        protocol: "openai",
        ...providerCredentials(values, true),
        custom_models: String(values.get("new-provider-models") || "").trim(),
        remember: true,
    }, res => {
        if (res?.id) state.selectedProvider = res.id;
        state.modelDiscovery = null;
        form.reset();
        showNotice("自定义 OpenAI 兼容供应商已添加并保存。");
    }),
    "save-role-routes": (_form, values) => {
        const routes = {};
        for (const role of ["plan", "write", "utility", "review"]) {
            routes[role] = {
                provider: String(values.get(`route-${role}-provider`) || "").trim(),
                model: String(values.get(`route-${role}-model`) || "").trim(),
                thinking: false,
            };
        }
        const fallback_pool = String(values.get("hub-fallback-pool") || "").trim();
        return catalogRequest("saveRoleRoutes", {pid: state.project?.id, routes, fallback_pool}, () => {
            showNotice("角色路由与降级池已保存并立即生效。");
        });
    },
    "repair-model-settings": () => perform(async () => {
        if (!state.settings.settings_warning || !window.confirm("恢复默认模型设置会覆盖损坏的设置文件，是否继续？")) return;
        const data = await call("settings", {repair_settings: true});
        state.settings = data;
        state.configured = Boolean(data.configured);
        showNotice("模型设置已恢复，请核对服务商和模型。");
    }),
    chat: (_form, values, submitter) => {
        const value = String(values.get("chat-message") || "").trim();
        const fastPropose = submitter?.name === "fast_propose";
        if (value) return queueChat(value, false, fastPropose);
    },
    "wizard-custom": (_form, values) => pickWizard(String(values.get("wizard-custom") || "")),
    "save-published-lock": (_form, values) => perform(async () => {
        const p = state.project;
        if (!p || inFlight()) return;
        const writtenCount = projectInfo(p).written;
        const raw = String(values.get("pub-upto") ?? "").trim();
        const num = Number(raw);
        if (!raw || !Number.isInteger(num) || num < 0 || num > writtenCount) {
            throw new Error(`请输入 0 到 ${writtenCount} 之间的整数章号。`);
        }
        const res = await call("markPublishedThrough", { pid: p.id, revision: p.revision, chapter_number: num });
        state.publishLockOpen = false;
        if (res?.project) makeProject(res.project);
        showNotice(num > 0 ? `🔒 已将前 ${format(num)} 章设为已发布只读保护（AI 改稿与替换将自动跳过）。` : "已解除已发布章节只读锁定。");
    }),
    "save-chapter": () => {
        if (!state.dirty || !state.text) return;
        return performRequest("saveChapter", { pid: state.project.id, ...state.text }, result => {
            showProject(result);
            showNotice("章节已保存。");
        });
    },
    "save-spec": () => {
        if (!state.projectSpec || !state.project || inFlight()) return;
        return perform(async () => {
            const next = specChanges();
            const impact = await call("previewSpec", next);
            const pending = list(impact.affected?.pending_outlines);
            const recheck = list(impact.affected?.body_review);
            const candidate = impact.affected?.candidate;
            if (impact.changed && (pending.length || recheck.length || candidate)) {
                const explanations = [];
                if (pending.length) explanations.push("重拟未写正文的章纲 " + pending.length + " 章");
                if (recheck.length) explanations.push("重新审核现有正文 " + recheck.length + " 章");
                if (candidate) explanations.push("复查第 " + candidate + " 章的候选稿");
                if (!window.confirm("采用新的作品规格后，需要" + explanations.join("、") + "。继续保存？")) return;
            }
            const saved = await call("saveSpec", next);
            showProject(saved);
            state.job = null;
            showNotice("作品规格已保存。");
        });
    },
};

parts.center.addEventListener("pointerdown", (event) => {
    if (event.target.closest('.tab[data-action="editor"]')) {
        editorPointer = { id: event.pointerId };
    }
});
for (const type of ["pointerup", "pointercancel"]) {
    window.addEventListener(type, (event) => {
        const pressed = editorPointer;
        if (pressed?.id === event.pointerId) {
            setTimeout(() => { if (editorPointer === pressed) releaseEditorPointer(); }, 0);
        }
    });
}
window.addEventListener("blur", releaseEditorPointer);

document.addEventListener("click", (event) => {
    const workflowNode = event.target.closest(".wf-track .wf-node");
    if (workflowNode) return toggleWorkflowPin(workflowNode);
    const summary = event.target.closest("details > summary");
    if (summary && !event.target.closest("button, a, input, select")) {
        const details = summary.parentElement;
        if (details.matches(".chapter-group")) {
            event.preventDefault();
            const catalog = details.closest("[data-catalog]");
            const top = summary.getBoundingClientRect().top;
            details.open = !details.open;
            if (!details.open) catalog.scrollTop += summary.getBoundingClientRect().top - top;
            return;
        }
    }
    const clicked = event.target.closest("[data-action]");
    if (!clicked) {
        disarmAllButtons();
        return;
    }
    if (!clicked.dataset.armed) disarmAllButtons();
    if (clicked === parts.theme && !clicked.disabled) return clickActions.theme();
    if (clicked.disabled) return;
    if (state.pending && !["workspace", "editor", "copy-reply", "open-diagnostics", "refresh-diagnostics",
        "trace-diagnostics", "older-diagnostics", "logs-filter", "older-errors",
        "close-diagnostics", "open-diagnostics-folder", "copy-diagnostics", "notice-undo", "toggle-left-drawer",
        "shelf-type", "close-drawers", "dismiss-operation-error"].includes(clicked.dataset.action)) return;
    clickActions[clicked.dataset.action]?.(clicked);
});

document.addEventListener("mousedown", (event) => {
    if (event.target.closest('[data-action="copy-reply"]')) event.preventDefault();
});

document.addEventListener("submit", (event) => {
    const form = event.target.closest("[data-form]");
    if (!form) return;
    event.preventDefault();
    if (state.pending) return;
    submitActions[form.dataset.form]?.(form, new FormData(form), event.submitter);
});

document.addEventListener("change", (event) => {
    const field = event.target;
    if (field.name === "channel" && field.form?.dataset.form === "generate-ideas") {
        state.ideas.channel = field.value;
        const goal = field.form.elements.namedItem("goal");
        goal.min = minimumGoal(field.value);
        goal.placeholder = platformDefaults(field.value).goal;
        return;
    }
    if (field.matches("[data-discovery-check]")) {
        const target = field.dataset.discoveryCheck;
        const disc = state.modelDiscovery;
        if (disc && disc.target === target) {
            if (field.checked) disc.selected.add(field.value);
            else disc.selected.delete(field.value);
            const applyBtn = parts.center.querySelector(`[data-action="apply-discovered-models"][data-target="${CSS.escape(target)}"]`);
            if (applyBtn) {
                applyBtn.textContent = pickerLabel(disc);
                applyBtn.disabled = pickerDisabled(disc);
            }
        }
        return;
    }
    if (field.matches("[data-discovery-only-chat]")) {
        const target = field.dataset.discoveryOnlyChat;
        const disc = state.modelDiscovery;
        if (disc && disc.target === target) {
            disc.onlyChat = field.checked;
            render();
        }
        return;
    }
    if (field.matches("[data-route-provider]")) {
        const role = field.dataset.routeProvider;
        const pid = field.value;
        const modelSel = parts.center.querySelector(`[data-route-model="${role}"]`);
        if (modelSel) {
            const providers = list(state.hub?.providers);
            const prov = providers.find((p) => p.id === pid);
            const models = prov ? list(prov.models) : [...new Set([...state.models, ...providers.flatMap((p) => list(p.models))])];
            const prev = modelSel.value;
            modelSel.innerHTML = `<option value="">自动选用该服务商首个可用模型</option>`
                + models.map((m) => `<option value="${escape(m)}" ${m === prev ? "selected" : ""}>${escape(m)}</option>`).join("");
        }
        return;
    }
    if (field.id === "quick-model-select" || field.matches("[data-model-picker]")) {
        const chosen = field.value;
        if (!chosen) return;
        for (const sel of document.querySelectorAll("#quick-model-select, [data-model-picker]")) {
            if (sel !== field) sel.value = chosen;
        }
        return;
    }
    if (field.id !== "book-switch") return;
    const pid = field.value;
    field.value = state.project?.id || "";
    selectBook(pid);
});

document.addEventListener("input", (event) => {
    const item = event.target;
    if (item.matches('[name="book-query"]')) {
        state.bookQuery=item.value;
        filterBooks();
        return;
    }
    if (item.matches(autoAreaSelector)) fitArea(item);
    if (item.matches("[data-discovery-search]")) {
        const target = item.dataset.discoverySearch;
        const disc = state.modelDiscovery;
        if (disc && disc.target === target) {
            disc.query = item.value;
            const visible = new Set(visibleModels(disc).map(m => m.id));
            const panel = item.closest("[data-discovery-panel]");
            if (panel) {
                for (const row of panel.querySelectorAll("[data-discovery-row]")) {
                    row.hidden = !visible.has(row.dataset.modelId);
                }
                panel.querySelector("[data-discovery-empty]").hidden = visible.size > 0;
            }
        }
        return;
    }
    if (item.matches(".chapter-search")) {
        state.chapterQuery = item.value;
        filterChapters();
        return;
    }
    if (item.matches("[data-reader-font]")) {
        const manuscript = item.closest(".manuscript");
        const areaEl = manuscript?.querySelector("textarea");
        const ratio = areaEl && areaEl.scrollHeight > areaEl.clientHeight
            ? areaEl.scrollTop / (areaEl.scrollHeight - areaEl.clientHeight) : 0;
        state.reader.size = Number(item.value);
        if (manuscript) manuscript.dataset.readerSize = item.value;
        if (areaEl && ratio > 0) {
            requestAnimationFrame(() => {
                areaEl.scrollTop = ratio * Math.max(0, areaEl.scrollHeight - areaEl.clientHeight);
            });
        }
        return;
    }
    const form = item.closest("[data-form]");
    const name = item.name;
    if (state.modelDiscovery && ["provider-key", "provider-base-url", "new-provider-key", "new-provider-url"].includes(name)) {
        const panel = form?.querySelector("[data-discovery-panel]");
        if (panel) {
            state.modelDiscovery = null;
            panel.remove();
            showNotice("连接信息已更改，请重新获取模型目录。");
        }
        return;
    }
    if (form?.dataset.form === "daily-serial" && name === "serial-notes") {
        state.serialNotes = item.value;
        return;
    }
    if (form?.dataset.form === "save-submission-log") {
        state.submissionDrafts.set(state.project.id, Object.fromEntries(new FormData(form)));
        return;
    }
    if (form && ["create", "save-spec", "wizard"].includes(form.dataset.form)) {
        const spec = specForForm(form);
        if (form.dataset.form === "wizard") {
            if (["genre-choice", "subgenre-choice"].includes(name)) {
                const fieldName=name.replace("-choice","");
                state.wizard.customFields ??= {};
                state.wizard.customFields[fieldName]=item.value==="__custom__";
                spec[fieldName]=state.wizard.customFields[fieldName] ? "" : item.value;
                if (fieldName==="genre") {
                    spec.subgenre="";
                    delete state.wizard.customFields.subgenre;
                    if (spec.genre) applyGenreIntelligence(spec.genre, spec, { isNewBook: true });
                }
                invalidateWizardOptions({ clearAnswers: true });
                render();
                if(state.wizard.customFields[fieldName]) parts.center.querySelector(`input[name="${fieldName}"]`)?.focus();
                return;
            }
            if (name === "wizard-tag" || name === "wizard-era") {
                const chosen = new Set(tagValues(spec.tags));
                if (name === "wizard-era") for (const era of mainEraTags()) chosen.delete(era);
                if (item.checked && item.value) chosen.add(item.value);
                else chosen.delete(item.value);
                spec.tags = [...chosen].join("、");
                form.querySelector('input[name="tags"]').value = spec.tags;
                syncWizardTags(form, spec.tags);
                invalidateWizardOptions({ clearAnswers: true });
                renderOpeningPanel();
                return;
            }
            if (name === "tags") {
                const eras = mainEraTags();
                const tags = tagValues(item.value);
                const selectedEras = tags.filter((tag) => eras.includes(tag));
                if (selectedEras.length > 1) {
                    item.value = [...tags.filter((tag) => !eras.includes(tag)), selectedEras.at(-1)].join("、");
                }
                syncWizardTags(form, item.value);
            }
        }
        const volume = item.closest("[data-volume-row]");
        if (volume) {
            const entry = spec.volumes[Number(volume.dataset.volumeRow)];
            entry[name] = item.type === "number" ? (item.value === "" ? 0 : item.valueAsNumber) : item.value;
            if (name === "start" || name === "end") openingVolumeBounds.delete(spec);
        } else if (Object.hasOwn(spec, name)) {
            spec[name] = item.value;
            if (name === "goal" && form.dataset.form !== "save-spec") {
                if (item.value) customGoals.add(spec);
                else customGoals.delete(spec);
                if (form.dataset.form === "create") resizeOpeningVolumes(spec, openingChapterCount(spec), form);
            }
            if (name === "title") updateTitleFeedback(form, item.value);
        }
        if (form.dataset.form === "save-spec") {
            state.specDirty = true;
            updateSpecControls();
        }
        if (form.dataset.form === "create" && name === "channel") {
            applyChannelDefaults(spec);
            render();
        }
        if (form.dataset.form === "wizard") {
            invalidateWizardOptions({ clearAnswers: ["channel", "genre", "subgenre", "tags", "seed"].includes(name) });
            if (name==="channel") {
                applyChannelDefaults(spec);
                render();
            }
            else renderOpeningPanel();
        }
    } else if (name === "edit-question") {
        state.bookEdit.question=item.value;
    } else if (name === "edit-message") {
        state.bookEdit.composer=item.value;
        for (const chip of form.querySelectorAll("[data-instruction]")) {
            chip.setAttribute("aria-pressed", String(item.value.split("\n").includes(chip.dataset.instruction)));
        }
    } else if (form?.dataset.form === "batch-replace-preview") {
        const br = state.bookEdit.batchReplace || (state.bookEdit.batchReplace = {});
        if (name === "br-find") br.find = item.value;
        else if (name === "br-replace") br.replace = item.value;
        else if (name === "br-start") br.start = item.value;
        else if (name === "br-end") br.end = item.value;
        else if (name === "br-titles") br.includeTitles = item.checked;
        else if (name === "br-outlines") br.includeOutlines = item.checked;
        else if (name === "br-sync") br.syncNames = item.checked;
        br.previewRequest = null;
        br.preview = null;
        form.parentElement.querySelector(".batch-replace-preview")?.remove();
        form.querySelector('[data-action="batch-replace-clear"]')?.remove();
    } else if (form?.dataset.form === "chat" && name === "goal") {
        state.chat.goal = item.value;
        if (state.chat.plan) {
            state.chat.plan = null;
            renderOpeningPanel();
        }
    } else if (name === "chat-message") {
        state.chat.composer = item.value;
    } else if (form?.dataset.form === "generate-ideas" && ["genre", "prompt", "goal"].includes(name)) {
        state.ideas[name] = item.value;
    } else if (name === "wizard-custom") {
        state.wizard.custom = item.value;
    } else if (form?.dataset.form === "save-fanqie-card" && name === "fc-blurb") {
        const badge = form.querySelector(`[data-fc-count="${name}"]`);
        if (badge) {
            const n = item.value.trim().length;
            const max = Number(badge.dataset.fcMax || 500);
            const min = Number(badge.dataset.fcMin || 50);
            badge.textContent = `${n}/${max} 字`;
            badge.classList.remove("is-ok", "is-warn", "is-bad");
            if (n > max) badge.classList.add("is-bad");
            else if (n < min) badge.classList.add("is-warn");
            else badge.classList.add("is-ok");
        }
    } else if (form?.dataset.form === "save-chapter" && (name === "chapter-title" || name === "chapter-content")) {
        const draft = state.text;
        const field = state.editor === "outline" ? "outline" : "body";
        draft[name === "chapter-title" ? "title" : field] = item.value;
        state.dirty = ["body", "outline", "title"].some((key) => draft[key] !== (draft.base[key] || ""));
        byId("save-chapter").disabled = !state.dirty || state.pending;
        byId("manuscript-state").textContent = (state.dirty ? "未保存（Ctrl+S 保存）" : statusOf(chapterOf()));
    }
});

document.addEventListener("compositionstart", () => { isComposing = true; });
document.addEventListener("compositionend", () => { isComposing = false; });

document.addEventListener("focusout", (event) => {
    const item = event.target;
    const form = item?.closest?.('[data-form="create"], [data-form="save-spec"]');
    if (!form) return;
    const spec = specForForm(form);
    if (!spec) return;
    if (item.name === "title" && item.value) {
        const { cleaned, autoFixed } = cleanBookTitleInput(item.value);
        if (autoFixed && cleaned) {
            item.value = cleaned;
            spec.title = cleaned;
            if (form.dataset.form === "save-spec") {
                state.specDirty = true;
                updateSpecControls();
            }
            updateTitleFeedback(form, cleaned, "✓ 已自动去除书名号与多余符号");
        }
    } else if (item.name === "genre" && item.value && form.dataset.form === "create") {
        const { channelSwitched } = applyGenreIntelligence(item.value, spec, { isNewBook: true });
        const tagsField = form.querySelector('input[name="tags"]');
        if (tagsField) tagsField.value = spec.tags || "";
        if (channelSwitched) render();
    }
});

document.addEventListener("keydown", (event) => {
    if (event.isComposing || isComposing) return;
    const mod = event.ctrlKey || event.metaKey;
    if (mod && event.key.toLowerCase() === "s") {
        if (inWriting()) {
            const fcForm = event.target?.closest?.('[data-form="save-fanqie-card"]');
            if (fcForm) {
                event.preventDefault();
                fcForm.requestSubmit();
                return;
            }
            if (["body", "outline"].includes(state.editor)) {
                event.preventDefault();
                if (state.dirty) parts.center.querySelector('[data-form="save-chapter"]')?.requestSubmit();
                else showNotice("当前章节内容已是最新。");
                return;
            }
            if (state.editor === "spec") {
                event.preventDefault();
                if (state.specDirty) parts.center.querySelector('[data-form="save-spec"]')?.requestSubmit();
                else showNotice("作品规格已是最新。");
                return;
            }
        }
    }
    if (mod && event.key === "Enter") {
        const areaEl = event.target?.closest?.("textarea");
        const form = areaEl?.closest?.('[data-form="chat"], [data-form="book-editor"], [data-form="generate-ideas"], [data-form="wizard-custom"]');
        if (form && !state.pending) {
            event.preventDefault();
            form.requestSubmit();
            return;
        }
    }
    if (event.key === "Escape") {
        if (document.querySelector("[data-armed]")) {
            disarmAllButtons();
            return;
        }
        if (state.drawer) {
            state.drawer = "";
            syncDrawerState();
            return;
        }
        if (inWriting() && ["edit", "replace"].includes(state.editor) && !state.publishLockOpen) {
            clickActions["close-book-tool"]();
            return;
        }
        if (state.publishLockOpen) {
            state.publishLockOpen = false;
            render();
            return;
        }
        if (state.reader.focus && document.body.classList.contains("reader-focus")) {
            clickActions["reader-focus"]();
        }
    }
});

document.addEventListener("toggle", (event) => {
    const panel = event.target;
    if (!panel.isConnected) return;
    if (panel.open) fitAreas(panel);
    if (panel.dataset?.details === "spec") state.specOpen = panel.open;
    if (panel.dataset?.details === "project-versions" && panel.open && state.project && state.versionsPid !== state.project.id) {
        clickActions["load-versions"]();
    }
    if (panel.dataset?.tagGroup !== undefined && panel.isConnected) {
        state.wizard.tagGroups ??= new Set();
        if (panel.open) state.wizard.tagGroups.add(panel.dataset.tagGroup);
        else state.wizard.tagGroups.delete(panel.dataset.tagGroup);
    }
}, true);

// 120fps Interruptible Pane Resizers (with double-click to reset)
(function initLibraryResizer() {
    try {
        const savedRail = Number(localStorage.getItem("pane_rail_px") || 0);
        if (savedRail >= 170 && savedRail <= 360) document.documentElement.style.setProperty("--rail", `${savedRail}px`);
    } catch { /* ignore */ }

    const handle = document.querySelector(".pane-resizer");
    handle.addEventListener("dblclick", () => {
        document.documentElement.style.removeProperty("--rail");
        try { localStorage.removeItem("pane_rail_px"); } catch { /* ignore */ }
        fitAreas(parts.center);
        syncTabPills();
    });
    handle.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        handle.setPointerCapture(e.pointerId);
        handle.classList.add("is-dragging");
        document.body.classList.add("is-resizing-pane");
        let raf = 0;
        let latestX = e.clientX;
        const bench = byId("workbench");
        const leftEdge = bench.getBoundingClientRect().left + (parseFloat(getComputedStyle(bench).paddingLeft) || 0);
        const applyWidth = () => {
            raf = 0;
            const width = Math.round(Math.max(170, Math.min(360, latestX - leftEdge)));
            document.documentElement.style.setProperty("--rail", `${width}px`);
            try { localStorage.setItem("pane_rail_px", String(width)); } catch { /* ignore */ }
        };
        const onMove = (event) => {
            latestX = event.clientX;
            if (!raf) raf = requestAnimationFrame(applyWidth);
        };
        const onEnd = () => {
            if (raf) {
                cancelAnimationFrame(raf);
                applyWidth();
            }
            handle.classList.remove("is-dragging");
            document.body.classList.remove("is-resizing-pane");
            handle.removeEventListener("pointermove", onMove);
            handle.removeEventListener("pointerup", onEnd);
            handle.removeEventListener("pointercancel", onEnd);
            fitAreas(parts.center);
            syncTabPills();
        };
        handle.addEventListener("pointermove", onMove);
        handle.addEventListener("pointerup", onEnd);
        handle.addEventListener("pointercancel", onEnd);
    });
})();

window.addEventListener("beforeunload", (event) => {
    if (!state.dirty && !state.specDirty) return;
    event.preventDefault();
    event.returnValue = "";
});

function selectManuscriptScope() {
    const dialog = byId("import-scope");
    dialog.querySelector("form").reset();
    dialog.returnValue = "";
    return new Promise(resolve => {
        dialog.addEventListener("close", () => {
            if (dialog.returnValue !== "import") return resolve(null);
            const fields = new FormData(dialog.querySelector("form"));
            const completion = fields.get("completion");
            resolve({work_type:fields.get("work_type"), ...(completion === "auto" ? {} : {is_completed:completion === "complete"})});
        }, {once:true});
        dialog.showModal();
    });
}

byId("browser-import").addEventListener("change", (event) => {
    const file = event.target.files[0];
    event.target.value = "";
    if (!file) return;
    byId("import-file-dialog").close();
    void perform(async () => {
        if (file.size > 20000000) throw new Error("文件超过 20 MB，请先分卷。");
        if (/\.(txt|md)$/i.test(file.name)) {
            const scope = await selectManuscriptScope();
            if (!scope) return;
            const result = await call("smartImportTxt", {title:file.name.replace(/\.[^.]+$/,""), contents_b64:await fileContents(file), ...scope});
            if (result?.project) showProject(result.project);
        } else {
            const result = await call("import", {name:file.name, contents:await fileContents(file)});
            if (result) showProject(result);
        }
    });
});
window.addEventListener("pywebviewready", () => { if (!state.loaded) void boot(); }, { once: true });
let resizeFrame = 0;
window.addEventListener("resize", () => {
    // 窗口拖拽时每帧最多量一次，避免 resize 事件风暴里反复同步回流。
    if (resizeFrame) return;
    resizeFrame = requestAnimationFrame(() => {
        resizeFrame = 0;
        fitAreas(parts.center);
        syncTabPills();
    });
}, { passive: true });
// Delegated touch feedback and the existing InkFlow reading and theme effects.
const inkflowFx = (() => {
    const root = document.documentElement;
    let lastPointer = { x: window.innerWidth - 40, y: 32 };
    const tapHosts = "button, .btn, a[href], [data-action], [role=button], [role=tab], [role=switch], details > summary, select, label, input, textarea";
    const tapTimers = new WeakMap();
    const spotHosts = ".entry-tab, .preset, .wizard-option, .provider-item, .proposal-card, .monitor-section, .workflow-card, .readiness-row, .route-row, .cast-card, .golden-item";

    const rippleHosts = ".button, .preset, .wizard-option, .entry-tab, .tab, .workspace-link, .chapter-button, .library-home, .golden-item, .readiness-row, .fc-tag-chip";

    function ripple(host, x, y) {
        if (prefersReducedMotion()) return;
        const rect = host.getBoundingClientRect();
        const size = Math.max(rect.width, rect.height);
        const span = document.createElement("span");
        span.className = "ink-ripple";
        span.style.setProperty("--rx", `${x - rect.left - size / 2}px`);
        span.style.setProperty("--ry", `${y - rect.top - size / 2}px`);
        span.style.setProperty("--rs", `${size}px`);
        span.setAttribute("aria-hidden", "true");
        host.classList.add("has-ripple");
        host.appendChild(span);
        setTimeout(() => span.remove(), 550);
        span.addEventListener("animationend", () => span.remove(), { once: true });
    }

    function tapFeedback(target) {
        const host = target.closest?.(tapHosts);
        if (!host || prefersReducedMotion() || host.closest(":disabled, [aria-disabled=true], [inert]")) return;
        if (host.tagName === "LABEL" && (!host.control || host.control.disabled)) return;
        clearTimeout(tapTimers.get(host));
        host.classList.add("is-tapped");
        tapTimers.set(host, setTimeout(() => {
            host.classList.remove("is-tapped");
            tapTimers.delete(host);
        }, 260));
    }
    document.addEventListener("pointerdown", (event) => {
        lastPointer = { x: event.clientX, y: event.clientY };
        if (event.button === 0) {
            tapFeedback(event.target);
            const host = event.target.closest?.(rippleHosts);
            if (host && !host.closest(":disabled, [aria-disabled=true], [inert]")) ripple(host, event.clientX, event.clientY);
        }
    }, { capture: true, passive: true });
    document.addEventListener("click", event => {
        if (event.detail === 0) tapFeedback(event.target);
    }, {capture: true, passive: true});

    const topbar = document.querySelector(".topbar");

    // 光标处的一点水墨晕：独立合成层，只写它自己的 transform。
    // 绝不在 :root 上写自定义属性——那会让整棵树重算样式、整屏重绘。
    const glow = document.createElement("div");
    glow.className = "ink-spot";
    glow.setAttribute("aria-hidden", "true");
    document.body.appendChild(glow);

    let spotFrame = 0;
    let spotEvent = null;
    let spotOn = false;
    let topbarBottom = 0;
    const measureTopbar = () => { topbarBottom = topbar ? topbar.getBoundingClientRect().bottom : 64; };
    window.addEventListener("resize", () => { topbarBottom = 0; }, { passive: true });
    document.addEventListener("pointermove", (event) => {
        if (event.pointerType === "touch") return;
        spotEvent = event;
        if (spotFrame) return;
        spotFrame = requestAnimationFrame(() => {
            spotFrame = 0;
            const point = spotEvent;
            if (!point) return;
            // 读：一次性取完所有几何信息（不穿插任何写入，避免强制同步回流）。
            if (!topbarBottom) measureTopbar();
            const host = point.target?.closest?.(spotHosts);
            const rect = host ? host.getBoundingClientRect() : null;
            const x = Math.round(point.clientX);
            const y = Math.round(point.clientY);
            // 写：只改局部宿主的变量与光晕层自身的 transform。
            if (host && rect) {
                host.style.setProperty("--mx", `${x - Math.round(rect.left)}px`);
                host.style.setProperty("--my", `${y - Math.round(rect.top)}px`);
            }
            if (prefersReducedMotion()) return;
            glow.style.transform = `translate3d(${x}px, ${y}px, 0)`;
            const on = y > topbarBottom - 8;
            if (on !== spotOn) {
                spotOn = on;
                glow.classList.toggle("is-on", on);
            }
        });
    }, { passive: true });
    document.documentElement.addEventListener("pointerleave", () => {
        spotOn = false;
        glow.classList.remove("is-on");
    }, { passive: true });

    // 顶栏底部的一根阅读进度细线 + 沉浸阅读顶沿的墨线：
    // 两者都只写自身 transform: scaleX()，纯合成层驱动，不触发回流与全树样式重算。
    const meter = document.createElement("div");
    meter.className = "topbar-scroll";
    meter.setAttribute("aria-hidden", "true");
    topbar?.appendChild(meter);
    const readerMeter = document.createElement("div");
    readerMeter.className = "reader-progress";
    readerMeter.setAttribute("aria-hidden", "true");
    document.body.appendChild(readerMeter);
    let scrollIdle = 0;
    let scrollFrame = 0;
    let scrolledFlag = false;
    let scrollingFlag = false;
    const paintScroll = () => {
        scrollFrame = 0;
        const pane = parts.center;
        if (!pane) return;
        // 读
        const top = pane.scrollTop;
        const travel = pane.scrollHeight - pane.clientHeight;
        // 写
        const ratio = travel > 8 ? Math.min(1, Math.max(0, top / travel)) : 0;
        const scale = `scaleX(${ratio.toFixed(4)})`;
        meter.style.transform = scale;
        readerMeter.style.transform = scale;
        const scrolled = top > 4;
        if (scrolled !== scrolledFlag) {
            scrolledFlag = scrolled;
            topbar?.classList.toggle("is-scrolled", scrolled);
        }
        if (!scrollingFlag) {
            scrollingFlag = true;
            document.body.classList.add("is-scrolling");
        }
    };
    document.addEventListener("scroll", (event) => {
        if (event.target !== parts.center) return;
        if (!scrollFrame) scrollFrame = requestAnimationFrame(paintScroll);
        clearTimeout(scrollIdle);
        scrollIdle = setTimeout(() => {
            scrollingFlag = false;
            document.body.classList.remove("is-scrolling");
        }, 900);
    }, { capture: true, passive: true });

    function revealTheme(commit) {
        if (!document.startViewTransition || prefersReducedMotion()) {
            commit();
            return;
        }
        const { x, y } = lastPointer;
        const radius = Math.hypot(Math.max(x, window.innerWidth - x), Math.max(y, window.innerHeight - y));
        const transition = document.startViewTransition(commit);
        transition.ready.then(() => {
            root.animate(
                { clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`] },
                { duration: 650, easing: "cubic-bezier(0.22, 1, 0.36, 1)", pseudoElement: "::view-transition-new(root)" },
            );
        }).catch(() => { /* Transition skipped; theme already committed. */ });
    }

    return { revealTheme };
})();

document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !state.immersive) return;
    if (document.querySelector("dialog[open]")) return;
    state.immersive = false;
    applyImmersive();
});

restoreTheme();
if (window.pywebview?.api?.call || httpBridge) void boot();
else {
    render();
    setTimeout(() => { if (!state.loaded) void boot(); }, 4500);
}
const statusPolls = [
    { read: refresh, activeDelay: 1250 },
    { read: refreshShelfJobs, activeDelay: 2500 },
];

function scheduleStatusPoll(poll, immediate = false) {
    clearTimeout(poll.timer);
    if (document.hidden || !state.loaded) return;
    const active = inFlight() || state.shelfJobs.size > 0 || state.background.size > 0 ||
        (state.job?.completion || state.project?.completion)?.delivery?.state === "verifying";
    poll.timer = setTimeout(() => {
        if (!document.hidden) void poll.read();
        scheduleStatusPoll(poll);
    }, immediate ? 0 : active ? poll.activeDelay : 30000);
}

function refreshStatusNow() {
    for (const poll of statusPolls) scheduleStatusPoll(poll, true);
}

document.addEventListener("visibilitychange", refreshStatusNow);

/* ---------- 命令面板（Ctrl / ⌘ + K）与磁吸按钮 ---------- */
const commandPalette = (() => {
    const dialog = byId("command-palette");
    const input = byId("palette-input");
    const listEl = byId("palette-list");
    if (!dialog || !input || !listEl) return { open() {}, close() {} };

    let items = [];
    let active = 0;

    const fire = (action, data = {}) => {
        const el = document.createElement("button");
        el.type = "button";
        el.dataset.action = action;
        for (const [key, value] of Object.entries(data)) el.dataset[key] = value;
        el.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0;pointer-events:none";
        document.body.append(el);
        el.click();
        el.remove();
    };

    const buildItems = () => {
        const out = [];
        const push = (group, label, sub, run, keys = "") => out.push({ group, label, sub: sub || "", run, keys });
        push("命令", "新建作品", "工作台", () => fire("new"));
        push("命令", "导入作品", "JSON · TXT · Markdown", () => fire("import"));
        push("命令", "模型中心", "供应商与路由", () => fire("open-models"));
        push("命令", "运行诊断", "本机日志", () => fire("open-diagnostics"));
        push("命令", "切换夜间 / 白天模式", "外观", () => fire("theme"));
        const project = state.project;
        if (project) {
            const title = labelForBook(project);
            for (const [val, label] of [["monitor", "生产监控台"], ["body", "正文阅览"], ["outline", "章纲"],
                ["master", "总纲"], ["spec", "作品规格"]]) {
                push("当前作品", label, title, () => fire("editor", { val }));
            }
            for (const [val, label] of PROJECT_WORKSPACES) {
                if (val !== "writing") push("当前作品", label, title, () => fire("workspace", { val }));
            }
        }
        for (const book of list(state.books)) {
            push("作品库", labelForBook(book), book.genre || "未定题材", () => fire("book", { pid: book.id }));
        }
        if (project) {
            const chapters = allChapters(project);
            const current = chapters.findIndex((chapter) => chapter.uid === state.activeChapter);
            const start = Math.max(0, current - 40);
            for (const chapter of chapters.slice(start, start + 120)) {
                push("章节", `第 ${chapter.number} 章 ${chapter.title || ""}`.trim(), statusOf(chapter),
                    () => fire("chapter", { uid: chapter.uid }), `${chapter.number} ${chapter.title || ""}`);
            }
        }
        return out;
    };

    const squash = (text) => String(text || "").toLowerCase().replace(/\s+/g, "");
    const paint = () => {
        const query = squash(input.value);
        items = buildItems()
            .filter((item) => !query || squash(item.group + item.label + item.sub + item.keys).includes(query))
            .slice(0, 240);
        if (active >= items.length) active = 0;
        if (!items.length) {
            listEl.innerHTML = '<p class="palette-empty">没有匹配的结果</p>';
            return;
        }
        let html = "";
        let group = "";
        items.forEach((item, index) => {
            if (item.group !== group) {
                group = item.group;
                html += `<div class="palette-group">${escape(group)}</div>`;
            }
            html += `<button type="button" class="palette-item${index === active ? " is-active" : ""}" role="option"
                aria-selected="${index === active}" data-index="${index}">
                <span class="palette-item-main">${escape(item.label)}</span>
                <span class="palette-item-sub">${escape(item.sub)}</span>
            </button>`;
        });
        listEl.innerHTML = html;
        listEl.querySelector(".is-active")?.scrollIntoView({ block: "nearest" });
    };

    const setActive = (next) => {
        if (!items.length) return;
        active = (next + items.length) % items.length;
        for (const node of listEl.querySelectorAll(".palette-item")) {
            const on = Number(node.dataset.index) === active;
            node.classList.toggle("is-active", on);
            node.setAttribute("aria-selected", String(on));
            if (on) node.scrollIntoView({ block: "nearest" });
        }
    };

    const run = (index) => {
        const item = items[index];
        if (!item) return;
        dialog.close();
        item.run();
    };

    const open = () => {
        if (dialog.open) return;
        input.value = "";
        active = 0;
        paint();
        dialog.showModal();
        requestAnimationFrame(() => input.focus());
    };

    input.addEventListener("input", () => { active = 0; paint(); });
    input.addEventListener("keydown", (event) => {
        if (event.key === "ArrowDown") { event.preventDefault(); setActive(active + 1); }
        else if (event.key === "ArrowUp") { event.preventDefault(); setActive(active - 1); }
        else if (event.key === "Enter") { event.preventDefault(); run(active); }
    });
    listEl.addEventListener("click", (event) => {
        const node = event.target.closest(".palette-item");
        if (node) run(Number(node.dataset.index));
    });
    dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
    document.addEventListener("keydown", (event) => {
        if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "k") return;
        event.preventDefault();
        if (dialog.open) dialog.close(); else open();
    });
    clickActions["open-palette"] = () => open();
    return { open, close: () => dialog.close() };
})();

const magneticButtons = (() => {
    if (prefersReducedMotion()) return;
    let host = null;
    let frame = 0;
    let point = null;
    const release = () => {
        if (host) host.style.transform = "";
        host = null;
    };
    document.addEventListener("pointermove", (event) => {
        if (event.pointerType === "touch") return;
        point = event;
        if (frame) return;
        frame = requestAnimationFrame(() => {
            frame = 0;
            const next = point?.target?.closest?.(".button.primary, .command-trigger") || null;
            if (next !== host) {
                release();
                host = next;
            }
            if (!host) return;
            const rect = host.getBoundingClientRect();
            const dx = (point.clientX - (rect.left + rect.width / 2)) / rect.width;
            const dy = (point.clientY - (rect.top + rect.height / 2)) / rect.height;
            host.style.transform = `translate3d(${(dx * 7).toFixed(2)}px, ${(dy * 5).toFixed(2)}px, 0)`;
        });
    }, { passive: true });
    document.addEventListener("pointerleave", release);
})();



if (browserMode() && byId("exit-inkflow")) {
    const exitButton = byId("exit-inkflow");
    exitButton.hidden = false;
    exitButton.onclick = async () => {
        if (state.dirty || state.specDirty || state.pending) {
            alert("请先保存修改，等待当前操作完成。");
            return;
        }
        if (!confirm("退出墨韵会关闭本机服务。请确认其他标签页也已保存。")) return;
        try {
            await call("exitInkFlow");
            location.replace("about:blank");
        } catch (error) { alert(error.message); }
    };
}
