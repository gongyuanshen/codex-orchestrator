(() => {
  'use strict';

  const HEALTH_POLL_MS = 15000;
  const HEARTBEAT_TICK_MS = 1000;
  const GRAPH_PLAY_INTERVAL_MS = 700;
  const EMPTY_ACTIVE_RUN_WARN_SEC = 300;
  const THEME_STORAGE_KEY = 'tri-orch-theme';
  const BASE_CHANNELS = ['all', 'main', 'human'];
  const ALL_PROJECTS = '__all__';
  const ALL_PROJECTS_LABEL = '全部项目（跨项目并发）';
  const MODE_BADGES = { boost: 'Boost', teamwork: 'Teamwork', swarm: 'Swarm' };

  const MODE_LABELS = {
    boost: '极速模式',
    teamwork: '协同模式',
    swarm: '蜂窝模式',
  };
  const MODE_NAMES = { boost: 'Boost · 专注执行', teamwork: 'Teamwork · 分工协作', swarm: 'Swarm · 并行协作' };
  const MODE_DESCRIPTIONS = {
    boost: '围绕一个目标推进，按需委派，完成后独立验收。',
    teamwork: '明确需求和文件分工，再开发、验收与合并。',
    swarm: '多名执行者并行推进，通过消息板持续协调。',
  };
  const PAGE_MODE = window.location.pathname.replace(/^\/|\/$/g, '') || null;

  const RUN_STATUS_LABELS = {
    active: '进行中',
    completed: '已完成',
    failed: '已失败',
    archived: '已归档',
  };

  const WORKER_STATUS_LABELS = {
    waiting: '待命',
    working: '执行中',
    stopped: '已暂停',
    killed: '已终止',
  };

  const ROLE_LABELS = {
    coordinator: '主协调者',
    interviewer: '需求访谈',
    planner: '架构规划',
    investigator: '代码勘探',
    coder: '开发实现',
    verifier: '独立验收',
    swarm_worker: '蜂窝执行',
    human: '人工干预',
    watchdog: '监控看门狗',
    system: '系统看门狗',
    workflow: '工作流引擎',
  };

  const CHANNEL_LABELS = {
    all: '全部',
    main: '主频道',
    human: '人工',
  };

  const MSG_TYPE_LABELS = {
    info: '通知',
    handoff: '交接',
    diff: '差异',
    test: '测试',
    alert: '告警',
    human: '人工',
  };

  const WS_MODE_LABELS = {
    git_clone: 'Git 本地克隆',
    snapshot: '目录快照',
  };

  const WS_STATUS_LABELS = {
    active: '活跃',
    verified: '已验证',
    merged: '已合入',
    cleaned: '已清理',
    conflict: '有冲突',
  };

  const TP_STATUS_LABELS = {
    active: '已冻结',
    archived: '已归档',
    superseded: '已更新',
    draft: '草稿',
  };

  const CODEX_SOURCE_LABELS = { desktop: '桌面', cli: 'CLI' };

  const state = {
    theme: 'light',
    activeTab: 'overview',
    inspectorOpen: false,
    inspectorReturnFocus: null,
    sidebarOpen: typeof window !== 'undefined' ? window.innerWidth > 1080 : true,
    projectPopoverOpen: false,
    projectSearchQuery: '',
    projectFixturesOpen: false,
    runSearchQuery: '',
    runStatusFilter: 'all',
    runSource: 'all',
    allModes: false,
    sessionOpenOverrides: new Map(),
    codexProjectOpenOverrides: new Map(),
    codexCatalogAvailable: false,
    codexProjects: [],
    selectedSessionId: null,
    cmdPaletteOpen: false,
    cmdPaletteQuery: '',
    cmdPaletteIndex: 0,
    cmdPaletteKeys: [],
    cmdActiveOnly: false,
    globalSessions: [],
    globalActiveRuns: [],
    riskyProjectIds: new Set(),
    globalSessionsVersion: 0,
    globalEventSource: null,

    contextVersion: 0,
    snapshotVersion: 0,
    runListVersion: 0,
    loadState: 'idle',
    loadError: '',
    expandedMessages: new Set(),
    overviewExpanded: new Set(),
    diffErrors: new Map(),
    sending: false,
    projects: [],
    selectedProjectId: null,
    runs: [],
    selectedRunId: null,
    run: null,
    taskPacket: null,
    workflow: null,
    inbox: null,
    nativeActions: null,
    progressStatus: null,
    resumeContext: null,
    planReadiness: null,
    workers: [],
    helperSubagents: [],
    sessionSubagents: [],
    modelSummary: [],
    controlRequests: [],
    workspaces: [],
    messages: [],
    sessionTurns: [],
    channels: new Set(['main', 'human']),

    activeChannel: 'all',
    mentionFilter: '',
    searchQuery: '',
    autoScroll: true,

    selectedWorkerId: null,
    diffByWorkspace: new Map(),
    diffRequests: new Map(),
    mergePreviewByWorkspace: new Map(),
    inspectorBannerByWorkspace: new Map(),
    diffWrap: false,
    actionBusy: false,
    workerModelRetryTimer: null,

    healthOk: null,
    roleDrift: [],
    healthPort: null,
    healthPid: null,
    sseState: 'idle',
    eventSource: null,
    sseHadError: false,
    sseRunId: null,

    graphStep: null,
    graphPlaying: false,
    graphPlayTimer: null,
    graphHideInactive: false,
    graphExpandAll: true,
    graphShowHelpers: true,
    graphSelectedNode: null,
    graphHoverNode: null,

    storageModalOpen: false,
    storageReport: null,
    storageLoading: false,
    storageLoadError: '',
    storageRequestVersion: 0,
    storageRefreshQueued: false,
    storageGcBusy: false,
    storageGcResult: null,
    storageGcError: '',
    storageReturnFocus: null,

    runStatusModalOpen: false,
    runStatusTargetRunId: null,
    runStatusLoading: false,
    runStatusLoadError: '',
    runStatusSubmitting: false,
    runStatusSubmitError: '',
    runStatusSnapshot: null,
    runStatusNextStatus: 'archived',
    runStatusReason: '',
    runStatusForceResolveControls: false,
    runStatusConfirmWorkersStopped: false,
    runStatusDoubleConfirm: false,
    runStatusReturnFocus: null,
    runStatusRequestVersion: 0,
  };

  const el = {
    modeChooser: document.getElementById('modeChooser'),
    modeChooserStatus: document.getElementById('modeChooserStatus'),
    dashboardShell: document.getElementById('dashboardShell'),
    modeDescription: document.getElementById('modeDescription'),
    modeLinks: document.querySelectorAll('[data-mode-link]'),
    projectSelect: document.getElementById('projectSelect'),
    runSelect: document.getElementById('runSelect'),
    toggleSidebarBtn: document.getElementById('toggleSidebarBtn'),
    contextSidebar: document.getElementById('contextSidebar'),
    sidebarBackdrop: document.getElementById('sidebarBackdrop'),
    projectSwitcherBtn: document.getElementById('projectSwitcherBtn'),
    projectSwitcherName: document.getElementById('projectSwitcherName'),
    projectSwitcherPath: document.getElementById('projectSwitcherPath'),
    projectSwitcherKind: document.getElementById('projectSwitcherKind'),
    projectPopover: document.getElementById('projectPopover'),
    projectSearchInput: document.getElementById('projectSearchInput'),
    projectPopoverList: document.getElementById('projectPopoverList'),
    sidebarRunsCount: document.getElementById('sidebarRunsCount'),
    runSearchInput: document.getElementById('runSearchInput'),
    runFilterPills: Array.from(document.querySelectorAll('#runFilterPills [data-run-filter]')),
    runSourceToggle: document.getElementById('runSourceToggle'),
    runSidebarList: document.getElementById('runSidebarList'),
    runModeToggle: document.getElementById('runModeToggle'),
    runModeCurrentBtn: document.getElementById('runModeCurrentBtn'),
    runModeAllBtn: document.getElementById('runModeAllBtn'),
    globalActiveBadge: document.getElementById('globalActiveBadge'),
    cmdPaletteTrigger: document.getElementById('cmdPaletteTrigger'),
    topbarContextProject: document.getElementById('topbarContextProject'),
    topbarContextRun: document.getElementById('topbarContextRun'),
    cmdPaletteBackdrop: document.getElementById('cmdPaletteBackdrop'),
    cmdPaletteDialog: document.getElementById('cmdPaletteDialog'),
    cmdPaletteInput: document.getElementById('cmdPaletteInput'),
    cmdPaletteResults: document.getElementById('cmdPaletteResults'),
    runMetaPill: document.getElementById('runMetaPill'),
    runModelBadge: document.getElementById('runModelBadge'),
    modeBadge: document.getElementById('modeBadge'),
    runStatusBadge: document.getElementById('runStatusBadge'),
    healthBadge: document.getElementById('healthBadge'),
    toggleInspectorBtn: document.getElementById('toggleInspectorBtn'),
    themeToggleBtn: document.getElementById('themeToggleBtn'),
    themeIconSun: document.getElementById('themeIconSun'),
    themeIconMoon: document.getElementById('themeIconMoon'),
    refreshSnapshotBtn: document.getElementById('refreshSnapshotBtn'),
    exportDropdown: document.getElementById('exportDropdown'),
    exportMenuBtn: document.getElementById('exportMenuBtn'),
    exportMenu: document.getElementById('exportMenu'),
    exportMdBtn: document.getElementById('exportMdBtn'),
    exportJsonBtn: document.getElementById('exportJsonBtn'),

    overviewContent: document.getElementById('overviewContent'),
    runArchiveBtn: document.getElementById('runArchiveBtn'),
    runAlertsBanner: document.getElementById('runAlertsBanner'),
    contextStatus: document.getElementById('contextStatus'),
    runTitleHeading: document.getElementById('runTitleHeading'),
    projectPathSubtitle: document.getElementById('projectPathSubtitle'),
    sseBadge: document.getElementById('sseBadge'),
    tabButtons: Array.from(document.querySelectorAll('.tab-item')),
    tabBoardCount: document.getElementById('tabBoardCount'),
    tabMembersCount: document.getElementById('tabMembersCount'),
    tabPanels: {
      overview: document.getElementById('tab-overview'),
      board: document.getElementById('tab-board'),
      members: document.getElementById('tab-members'),
      graph: document.getElementById('tab-graph'),
    },

    channelTabs: document.getElementById('channelTabs'),
    boardStatsSubtitle: document.getElementById('boardStatsSubtitle'),
    mentionFilterSelect: document.getElementById('mentionFilterSelect'),
    boardSearchInput: document.getElementById('boardSearchInput'),
    jumpLatestBtn: document.getElementById('jumpLatestBtn'),
    autoScrollToggle: document.getElementById('autoScrollToggle'),
    boardFeed: document.getElementById('boardFeed'),

    humanMessageForm: document.getElementById('humanMessageForm'),
    humanMessageInput: document.getElementById('humanMessageInput'),
    humanChannelSelect: document.getElementById('humanChannelSelect'),
    humanChannelCustom: document.getElementById('humanChannelCustom'),
    humanMentionSelect: document.getElementById('humanMentionSelect'),
    humanMentionCustom: document.getElementById('humanMentionCustom'),
    humanSendBtn: document.getElementById('humanSendBtn'),

    taskPacketHeading: document.getElementById('taskPacketHeading'),
    taskPacketMeta: document.getElementById('taskPacketMeta'),
    taskPacketCriteriaCount: document.getElementById('taskPacketCriteriaCount'),
    taskPacketBody: document.getElementById('taskPacketBody'),
    workersSummaryMeta: document.getElementById('workersSummaryMeta'),
    workersList: document.getElementById('workersList'),

    graphPlayBtn: document.getElementById('graphPlayBtn'),
    graphPlayIcon: document.getElementById('graphPlayIcon'),
    graphPauseIcon: document.getElementById('graphPauseIcon'),
    graphSlider: document.getElementById('graphSlider'),
    graphReadout: document.getElementById('graphReadout'),
    graphHideInactiveToggle: document.getElementById('graphHideInactiveToggle'),
    graphExpandAllToggle: document.getElementById('graphExpandAllToggle'),
    graphShowHelpersToggle: document.getElementById('graphShowHelpersToggle'),
    graphCanvasHost: document.getElementById('graphCanvasHost'),
    graphDetailBar: document.getElementById('graphDetailBar'),

    drawerBackdrop: document.getElementById('drawerBackdrop'),
    inspectorDrawer: document.getElementById('inspectorDrawer'),
    inspectorBackground: Array.from(document.querySelectorAll('.mode-bar, .topbar, .main-pane')),
    inspectorTitle: document.getElementById('inspectorTitle'),
    inspectorSubtitle: document.getElementById('inspectorSubtitle'),
    refreshDiffBtn: document.getElementById('refreshDiffBtn'),
    closeDrawerBtn: document.getElementById('closeDrawerBtn'),
    inspectorBody: document.getElementById('inspectorBody'),

    storageManageBtn: document.getElementById('storageManageBtn'),
    storageManageBadge: document.getElementById('storageManageBadge'),
    storageModalBackdrop: document.getElementById('storageModalBackdrop'),
    storageModalDialog: document.getElementById('storageModalDialog'),
    storageModalTitle: document.getElementById('storageModalTitle'),
    storageTotalPill: document.getElementById('storageTotalPill'),
    storageRefreshBtn: document.getElementById('storageRefreshBtn'),
    storageCloseBtn: document.getElementById('storageCloseBtn'),
    storageModalBody: document.getElementById('storageModalBody'),
    storageGcBtn: document.getElementById('storageGcBtn'),

    runStatusModalBackdrop: document.getElementById('runStatusModalBackdrop'),
    runStatusModalDialog: document.getElementById('runStatusModalDialog'),
    runStatusModalTitle: document.getElementById('runStatusModalTitle'),
    runStatusModalSubtitle: document.getElementById('runStatusModalSubtitle'),
    runStatusCloseBtn: document.getElementById('runStatusCloseBtn'),
    runStatusModalBody: document.getElementById('runStatusModalBody'),
    runStatusFooterNote: document.getElementById('runStatusFooterNote'),
    runStatusCancelBtn: document.getElementById('runStatusCancelBtn'),
    runStatusConfirmBtn: document.getElementById('runStatusConfirmBtn'),

    toastContainer: document.getElementById('toastContainer'),
  };

  // ---------- 中文枚举与图标辅助 ----------

  function labelMode(mode) {
    const key = String(mode || '').toLowerCase();
    return MODE_LABELS[key] || (mode ? String(mode) : '—');
  }

  function labelRunStatus(status) {
    const key = String(status || '').toLowerCase();
    return RUN_STATUS_LABELS[key] || (status ? String(status) : '—');
  }

  function labelWorkerStatus(status) {
    const key = String(status || '').toLowerCase();
    return WORKER_STATUS_LABELS[key] || (status ? String(status) : '状态未记录');
  }

  // 任务已结束时仍登记为执行中/待命的成员只是登记残留，不代表宿主子代理仍在运行。
  const LEFTOVER_WORKER_STATUS_LABELS = {
    working: '残留：执行中（待核实）',
    waiting: '残留：待命',
  };
  const LEFTOVER_GRAPH_STATUS_LABELS = {
    working: '残留：执行中',
    waiting: '残留：待命',
  };

  function isRunEnded() {
    return ['completed', 'archived', 'failed'].includes(String(state.run?.status || '').toLowerCase());
  }

  function isLeftoverWorker(worker) {
    return isRunEnded() && Object.hasOwn(LEFTOVER_WORKER_STATUS_LABELS, String(worker?.status || '').toLowerCase());
  }

  // 任务结束后才确认派生（spawn）的成员：即使登记为已暂停，其工作区仍受守卫保护，需人工确认已停止。
  function isPostCloseSpawnUnconfirmed(worker) {
    return isRunEnded() && worker?.post_close_spawn_unconfirmed === true &&
      String(worker?.status || '').toLowerCase() !== 'killed';
  }

  function needsEndedStopConfirm(worker) {
    return isLeftoverWorker(worker) || isPostCloseSpawnUnconfirmed(worker);
  }

  function labelMemberStatus(status) {
    return isLeftoverWorker({ status })
      ? LEFTOVER_WORKER_STATUS_LABELS[String(status).toLowerCase()]
      : labelWorkerStatus(status);
  }

  function labelGraphMemberStatus(status) {
    return isLeftoverWorker({ status })
      ? LEFTOVER_GRAPH_STATUS_LABELS[String(status).toLowerCase()]
      : labelWorkerStatus(status);
  }

  function truncateVisual(text, maxUnits) {
    const str = String(text || '');
    const unitOf = (ch) => (ch.codePointAt(0) > 0xff ? 2 : 1);
    let total = 0;
    for (const ch of str) total += unitOf(ch);
    if (total <= maxUnits) return str;
    let used = 0;
    let out = '';
    const budget = Math.max(2, maxUnits - 2);
    for (const ch of str) {
      const w = unitOf(ch);
      if (used + w > budget) break;
      used += w;
      out += ch;
    }
    return `${out}…`;
  }

  function renderMemberStatusPill(status, stalled) {
    if (isLeftoverWorker({ status })) {
      return `<span class="pill-badge tint-warning leftover-status" title="任务已结束，登记未收尾；不代表宿主仍在运行">${escapeHtml(labelMemberStatus(status))}</span>`;
    }
    return `<span class="pill-badge ${getWorkerStatusTone(status, stalled)}">登记：${escapeHtml(labelWorkerStatus(status))}</span>`;
  }

  function labelRole(role) {
    const key = String(role || '').toLowerCase();
    return ROLE_LABELS[key] || (role && key !== 'unknown' ? `职责未知（${role}）` : '职责未知');
  }

  function labelChannel(ch) {
    const norm = normalizeChannel(ch);
    const key = norm.toLowerCase();
    return CHANNEL_LABELS[key] || norm;
  }

  function labelMsgType(msgType) {
    const key = String(msgType || 'info').toLowerCase();
    return MSG_TYPE_LABELS[key] || String(msgType || '通知');
  }

  function labelWsMode(mode) {
    const key = String(mode || '').toLowerCase();
    return WS_MODE_LABELS[key] || (mode ? String(mode) : '—');
  }

  function labelWsStatus(status) {
    const key = String(status || '').toLowerCase();
    return WS_STATUS_LABELS[key] || (status ? String(status) : '未知');
  }

  function labelTaskPacketStatus(status) {
    const key = String(status || 'active').toLowerCase();
    return TP_STATUS_LABELS[key] || String(status || '已冻结');
  }

  function getRoleTone(role) {
    const key = String(role || '').toLowerCase();
    switch (key) {
      case 'coordinator':
      case 'human':
        return 'tint-primary';
      case 'verifier':
        return 'tint-success';
      case 'coder':
        return 'tint-warning';
      case 'interviewer':
        return 'tint-violet';
      case 'investigator':
        return 'tint-cyan';
      case 'watchdog':
      case 'system':
        return 'tint-danger';
      case 'workflow':
        return 'tint-cyan';
      default:
        return 'tint-muted';
    }
  }

  function getRoleIconSvg(role) {
    const key = String(role || '').toLowerCase();
    const base = 'viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"';
    switch (key) {
      case 'coordinator':
        return `<svg ${base}><circle cx="12" cy="12" r="3"></circle><path d="M12 2v4M12 18v4M4.93 4.93l2.83 2.83M16.24 16.24l2.83 2.83M2 12h4M18 12h4M4.93 19.07l2.83-2.83M16.24 7.76l2.83-2.83"></path></svg>`;
      case 'interviewer':
        return `<svg ${base}><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path><path d="M8 9h8M8 13h5"></path></svg>`;
      case 'planner':
        return `<svg ${base}><rect x="4" y="3" width="16" height="18" rx="2"></rect><path d="M8 8h8M8 12h8M8 16h5"></path></svg>`;
      case 'investigator':
        return `<svg ${base}><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg>`;
      case 'coder':
        return `<svg ${base}><polyline points="16 18 22 12 16 6"></polyline><polyline points="8 6 2 12 8 18"></polyline></svg>`;
      case 'verifier':
        return `<svg ${base}><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path><path d="m9 12 2 2 4-4"></path></svg>`;
      case 'swarm_worker':
        return `<svg ${base}><polygon points="12 2 20 7 20 17 12 22 4 17 4 7 12 2"></polygon><circle cx="12" cy="12" r="2.5"></circle></svg>`;
      case 'human':
        return `<svg ${base}><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"></path><circle cx="12" cy="7" r="4"></circle></svg>`;
      case 'watchdog':
      case 'system':
        return `<svg ${base}><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"></polyline></svg>`;
      case 'workflow':
        return `<svg ${base}><path d="M6 3v12"></path><circle cx="18" cy="6" r="3"></circle><circle cx="6" cy="18" r="3"></circle><path d="M18 9a9 9 0 0 1-9 9"></path></svg>`;
      default:
        return `<svg ${base}><circle cx="12" cy="12" r="8"></circle><path d="M12 8v4l3 2"></path></svg>`;
    }
  }

  function renderRoleBadge(role, large = false) {
    const tone = getRoleTone(role);
    const sizeCls = large ? 'role-icon-badge role-icon-badge-lg' : 'role-icon-badge';
    return `<span class="${sizeCls} ${tone}" aria-hidden="true">${getRoleIconSvg(role)}</span>`;
  }

  function getWorkerStatusTone(status, stalled) {
    if (stalled) return 'tint-danger';
    const key = String(status || 'waiting').toLowerCase();
    if (key === 'working') return 'tint-warning';
    if (key === 'waiting') return 'tint-primary';
    if (key === 'killed') return 'tint-danger';
    return 'tint-muted';
  }

  function getWsStatusTone(status) {
    const key = String(status || 'active').toLowerCase();
    if (key === 'verified') return 'tint-success';
    if (key === 'merged') return 'tint-cyan';
    if (key === 'conflict') return 'tint-danger';
    if (key === 'active') return 'tint-primary';
    return 'tint-muted';
  }

  function getMsgTypeTone(msgType) {
    const key = String(msgType || 'info').toLowerCase();
    if (key === 'alert') return 'tint-danger';
    if (key === 'test') return 'tint-success';
    if (key === 'diff') return 'tint-violet';
    if (key === 'handoff') return 'tint-warning';
    if (key === 'human') return 'tint-primary';
    return 'tint-muted';
  }

  function getRunStatusTone(status) {
    const key = String(status || '').toLowerCase();
    if (key === 'active') return 'tint-success';
    if (key === 'completed') return 'tint-primary';
    if (key === 'failed') return 'tint-danger';
    return 'tint-muted';
  }

  function getModeTone(mode) {
    const key = String(mode || '').toLowerCase();
    if (key === 'boost') return 'tint-boost';
    if (key === 'teamwork') return 'tint-teamwork';
    if (key === 'swarm') return 'tint-swarm';
    return 'tint-muted';
  }

  // ---------- 工具函数 ----------

  function escapeHtml(value) {
    if (value === null || value === undefined) return '';
    return String(value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function safeJsonParse(value, fallback) {
    if (value === null || value === undefined || value === '') return fallback;
    if (typeof value !== 'string') return value;
    try {
      return JSON.parse(value);
    } catch {
      return fallback;
    }
  }

  function parseTimestampMs(raw) {
    if (raw === null || raw === undefined || raw === '') return null;
    if (typeof raw === 'number' && Number.isFinite(raw)) {
      return raw < 1e12 ? raw * 1000 : raw;
    }
    const str = String(raw).trim();
    if (!str) return null;
    if (/^\d+(\.\d+)?$/.test(str)) {
      const num = Number(str);
      return num < 1e12 ? num * 1000 : num;
    }
    if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(\.\d+)?$/.test(str)) {
      const parsed = Date.parse(str.replace(' ', 'T') + 'Z');
      return Number.isNaN(parsed) ? null : parsed;
    }
    if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?$/.test(str)) {
      const parsed = Date.parse(str + 'Z');
      return Number.isNaN(parsed) ? null : parsed;
    }
    const parsed = Date.parse(str);
    return Number.isNaN(parsed) ? null : parsed;
  }

  function getHeartbeatAgeSec(rawTimestamp) {
    const ms = parseTimestampMs(rawTimestamp);
    if (ms === null) return null;
    return Math.max(0, Math.floor((Date.now() - ms) / 1000));
  }

  function formatAge(ageSec) {
    if (ageSec === null || ageSec === undefined) return '无心跳';
    if (ageSec < 3) return '刚刚';
    if (ageSec < 60) return `${ageSec}秒前`;
    if (ageSec < 3600) {
      const m = Math.floor(ageSec / 60);
      return `${m}分钟前`;
    }
    const h = Math.floor(ageSec / 3600);
    const m = Math.floor((ageSec % 3600) / 60);
    return m > 0 ? `${h}小时${m}分前` : `${h}小时前`;
  }

  function formatLocalTime(raw) {
    const ms = parseTimestampMs(raw);
    if (ms === null) return String(raw || '');
    const d = new Date(ms);
    return d.toLocaleTimeString('zh-CN', {
      hour12: false,
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  }

  function shortId(id) {
    if (!id) return '';
    const s = String(id);
    return s.length > 12 ? s.slice(0, 8) : s;
  }

  const STORAGE_CATEGORY_META = {
    cleanable: { label: '可安全清理', tone: 'tint-success', order: 1 },
    discardable: { label: '已废弃（可安全作废）', tone: 'tint-cyan', order: 1 },
    dirty_review: { label: '需人工核查', tone: 'tint-warning', order: 0 },
    active: { label: '进行中', tone: 'tint-primary', order: 2 },
  };

  function formatBytes(rawBytes) {
    const num = Number(rawBytes);
    if (!Number.isFinite(num) || num < 0) return '—';
    if (num < 1024) return `${Math.round(num)} B`;
    if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
    if (num < 1024 * 1024 * 1024) return `${(num / (1024 * 1024)).toFixed(2)} MB`;
    return `${(num / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  }

  function formatBytesDetailed(rawBytes) {
    const num = Number(rawBytes);
    if (!Number.isFinite(num) || num < 0) return '—';
    const human = formatBytes(num);
    if (num < 1024) return human;
    return `${human}（${Math.round(num).toLocaleString('zh-CN')} B）`;
  }

  function getStorageCategoryMeta(category) {
    const key = String(category || '').toLowerCase();
    return STORAGE_CATEGORY_META[key] || {
      label: category ? String(category) : '未知状态',
      tone: 'tint-muted',
      order: 3,
    };
  }

  function normalizeChannel(ch) {
    const val = String(ch || 'main').trim();
    return val || 'main';
  }

  function normalizeHandle(name) {
    return String(name || '').trim().replace(/^@+/, '');
  }

  function normalizeMentions(msg) {
    const raw = msg.mentions !== undefined ? msg.mentions : msg.mentions_json;
    const parsed = safeJsonParse(raw, []);
    if (!Array.isArray(parsed)) return [];
    return parsed.map((m) => normalizeHandle(m)).filter(Boolean);
  }

  function inferSenderRole(msg) {
    if (msg.sender_role) return String(msg.sender_role).toLowerCase();
    const sender = normalizeHandle(msg.sender).toLowerCase();
    const worker = state.workers.find((w) => w.name && w.name.toLowerCase() === sender);
    return worker?.role ? String(worker.role).toLowerCase() : 'unknown';
  }


  function formatModelText(model, effort) {
    const m = String(model || '').trim();
    if (!m) return '';
    const e = String(effort || '').trim();
    return e ? `${m} · ${e}` : m;
  }

  function modelSourceLabel(source) {
    if (source === 'live') return 'Codex 实时';
    if (source === 'trigger_snapshot') return '触发快照';
    if (source === 'snapshot') return '历史快照';
    return '未观测';
  }

  const EFFORT_SOURCE_LABELS = {explicit: '显式参数', role_override: '角色配置覆盖', agents_default: '[agents] 默认', model_default: '模型默认', session_inheritance: '继承会话', unknown: '来源未确认'};

  function describeEffortPlan(worker) {
    const plan = worker?.effort_plan;
    const seen = worker?.effort_observation;
    if (!plan && !seen) return null;
    const planned = plan ? `计划 ${plan.target_effort}（${EFFORT_SOURCE_LABELS[plan.planned_source] || plan.planned_source}）` : '计划未登记';
    const observed = seen ? `实际 ${seen.observed_effort}（${EFFORT_SOURCE_LABELS[seen.observed_source] || seen.observed_source}${seen.evidence_kind === 'catalog_snapshot' ? '，目录快照' : seen.evidence_kind === 'first_turn' ? '，首轮记录' : ''}）` : '实际未观察';
    const mismatch = plan && seen && seen.observed_effort !== 'unverified' && plan.target_effort !== seen.observed_effort;
    return { text: `${planned} · ${observed}`, mismatch, reason: plan?.selection_reason || '' };
  }

  function renderEffortPlanChip(worker) {
    const info = describeEffortPlan(worker);
    if (!info) return '';
    return `<span class="chip-tag ${info.mismatch ? 'tint-warning' : 'tint-muted'}" title="${escapeHtml(info.reason)}">${escapeHtml(info.text)}${info.mismatch ? ' · 不一致' : ''}</span>`;
  }

  function renderModelBadge(model, effort, opts = {}) {
    const m = String(model || '').trim();
    const e = String(effort || '').trim();
    const compactCls = opts.compact ? ' model-badge-compact' : '';
    if (!m) {
      if (!opts.showEmpty) return '';
      const emptyTip = opts.extraTitle ? String(opts.extraTitle).trim() : '未观测到 Codex 模型元数据';
      return `<span class="chip-tag model-badge model-badge-empty${compactCls}" title="${escapeHtml(emptyTip)}">${escapeHtml(opts.emptyText || '模型未观测')}</span>`;
    }
    const cls = `chip-tag model-badge${compactCls}${opts.switched ? ' model-badge-mismatch' : ''}`;
    const titleParts = [
      `模型：${m}`,
      e ? `推理强度：${e}` : '',
      opts.provider ? `Provider：${String(opts.provider).trim()}` : '',
      `来源：${modelSourceLabel(opts.source)}`,
      opts.threadId ? `线程：${String(opts.threadId).trim()}` : '',
      opts.extraTitle ? String(opts.extraTitle).trim() : '',
    ].filter(Boolean);
    const effortHtml = e ? `<span class="model-badge-effort">· ${escapeHtml(e)}</span>` : '';
    const switchHtml = opts.switched ? '<span class="model-badge-switch-flag" title="会话中模型已切换">⇄</span>' : '';
    return `<span class="${cls}" title="${escapeHtml(titleParts.join(' · '))}"><span>${escapeHtml(m)}</span>${effortHtml}${switchHtml}</span>`;
  }

  function resolveRunModels(run) {
    if (!run || typeof run !== 'object') {
      return {
        primaryModel: null,
        primaryEffort: null,
        primarySource: null,
        liveModel: null,
        liveEffort: null,
        switched: false,
      };
    }
    const liveModel = run.codex_model || null;
    const liveEffort = run.codex_reasoning_effort || null;
    if (run.trigger_model) {
      const switched = Boolean(
        liveModel && (
          liveModel !== run.trigger_model ||
          (liveEffort && run.trigger_reasoning_effort && liveEffort !== run.trigger_reasoning_effort)
        )
      );
      return {
        primaryModel: run.trigger_model,
        primaryEffort: run.trigger_reasoning_effort || null,
        primarySource: 'trigger_snapshot',
        liveModel,
        liveEffort,
        switched,
      };
    }
    if (liveModel) {
      return {
        primaryModel: liveModel,
        primaryEffort: liveEffort,
        primarySource: 'live',
        liveModel,
        liveEffort,
        switched: false,
      };
    }
    return {
      primaryModel: null,
      primaryEffort: null,
      primarySource: null,
      liveModel: null,
      liveEffort: null,
      switched: false,
    };
  }

  function resolveSenderModel(msg) {
    if (!msg) return null;
    const sender = normalizeHandle(msg.sender).toLowerCase();
    const role = String(msg.sender_role || '').toLowerCase();
    if (
      ['human', 'system', 'watchdog', 'workflow'].includes(sender) ||
      ['human', 'system', 'watchdog', 'workflow'].includes(role)
    ) {
      return null;
    }
    if (sender === 'coordinator' || role === 'coordinator') {
      if (!state.run) return null;
      const rm = resolveRunModels(state.run);
      const model = rm.liveModel || rm.primaryModel;
      const effort = rm.liveModel ? rm.liveEffort : rm.primaryEffort;
      if (!model) return null;
      return {
        model,
        reasoning_effort: effort,
        model_provider: state.run.codex_model_provider || null,
        codex_thread_id: state.run.session_id || null,
        model_source: rm.liveModel ? 'live' : rm.primarySource,
      };
    }
    const worker = state.workers.find((w) => w.name && normalizeHandle(w.name).toLowerCase() === sender);
    if (!worker || !worker.model) return null;
    return {
      model: worker.model,
      reasoning_effort: worker.reasoning_effort || null,
      model_provider: worker.model_provider || null,
      codex_thread_id: worker.codex_thread_id || null,
      model_source: worker.model_source || (worker.codex_thread_id ? 'snapshot' : null),
    };
  }

  function subagentDisplayLabel(sub) {
    if (!sub) return 'helper';
    return sub.agent_path || sub.agent_nickname || shortId(sub.thread_id) || 'helper';
  }

  function labelSubagentRole(role) {
    if (!role) return '辅助子代理';
    const key = String(role).toLowerCase();
    return ROLE_LABELS[key] || String(role);
  }

  function renderSubagentTree(subagents, compact = false) {
    if (!Array.isArray(subagents) || subagents.length === 0) return '';
    const rows = subagents.map((sub) => {
      const depth = Number(sub.depth || 2);
      const label = subagentDisplayLabel(sub);
      const nickname = sub.agent_nickname && sub.agent_path && sub.agent_nickname !== sub.agent_path
        ? ` (${sub.agent_nickname})`
        : '';
      const roleText = labelSubagentRole(sub.agent_role);
      const edgeStatus = sub.edge_status || sub.status || '';
      const badge = renderModelBadge(sub.model, sub.reasoning_effort, {
        source: sub.model_source || (sub.model ? 'live' : null),
        provider: sub.model_provider,
        threadId: sub.thread_id,
        compact: true,
        showEmpty: true,
      });
      return `
        <div class="subagent-tree-item" data-subagent-thread="${escapeHtml(sub.thread_id || '')}">
          <div class="subagent-tree-left">
            <span class="subagent-depth-tag">L${escapeHtml(depth)} 辅助</span>
            <span class="subagent-path mono" title="${escapeHtml(sub.agent_path || sub.thread_id || '')}">${escapeHtml(label)}${escapeHtml(nickname)}</span>
            <span class="chip-tag tint-muted">${escapeHtml(roleText)}</span>
            ${edgeStatus ? `<span class="chip-tag tint-muted">${escapeHtml(edgeStatus)}</span>` : ''}
          </div>
          <div class="subagent-tree-right">${badge}</div>
        </div>
      `;
    }).join('');
    return `<div class="member-subagents-tree${compact ? ' is-compact' : ''}">${rows}</div>`;
  }

  function isWorkerStalled(worker) {
    if (!worker || worker.status !== 'working' || state.run?.status !== 'active') return false;
    const threshold = Number(worker.stall_threshold_sec || 300);
    const age = getHeartbeatAgeSec(worker.last_heartbeat_at);
    return age !== null && age > threshold;
  }

  function getWorkerWorkspace(worker) {
    if (!worker) return null;
    if (worker.workspace_id) {
      const byId = state.workspaces.find((ws) => String(ws.id) === String(worker.workspace_id));
      if (byId) return byId;
    }
    return state.workspaces.find((ws) => ws.worker_name && ws.worker_name === worker.name) || null;
  }

  function getWorkspaceUnmergedCount(ws, worker) {
    if (!ws) return null;
    const cachedDiff = state.diffByWorkspace.get(ws.id);
    if (cachedDiff) {
      const files = extractStatusFiles(cachedDiff);
      if (typeof cachedDiff.unmerged_count === 'number') return cachedDiff.unmerged_count;
      if (typeof cachedDiff.dirty_count === 'number') return cachedDiff.dirty_count;
      return files.length;
    }
    if (worker && typeof worker.unmerged_files_count === 'number') {
      return worker.unmerged_files_count;
    }
    if (typeof ws.unmerged_files_count === 'number') return ws.unmerged_files_count;
    if (typeof ws.unmerged_count === 'number') return ws.unmerged_count;
    if (typeof ws.changed_files_count === 'number') return ws.changed_files_count;
    return null;
  }

  function extractStatusFiles(source) {
    if (!source) return [];
    const raw =
      source.status_files ??
      source.git_status ??
      source.changed_files ??
      source.files ??
      [];
    const list = safeJsonParse(raw, []);
    if (!Array.isArray(list)) return [];
    return list
      .map((item) => {
        if (typeof item === 'string') {
          const trimmed = item.trimEnd();
          const m = trimmed.match(/^([ MADRCU?!]{1,2})\s+(.+)$/);
          if (m) return { code: m[1].trim() || 'M', path: m[2] };
          return { code: 'M', path: trimmed };
        }
        if (item && typeof item === 'object') {
          return {
            code: String(item.code || item.status || 'M').trim(),
            path: String(item.path || item.file || item.filename || ''),
          };
        }
        return null;
      })
      .filter((entry) => entry && entry.path);
  }

  function extractDiffText(diffPayload) {
    if (!diffPayload) return '';
    if (typeof diffPayload === 'string') return diffPayload;
    return (
      diffPayload.diff ??
      diffPayload.diff_text ??
      diffPayload.unified_diff ??
      diffPayload.patch ??
      ''
    );
  }

  // ---------- 主题切换 ----------

  function applyTheme(theme) {
    const normalized = theme === 'dark' ? 'dark' : 'light';
    state.theme = normalized;
    document.documentElement.setAttribute('data-theme', normalized);
    try {
      localStorage.setItem(THEME_STORAGE_KEY, normalized);
    } catch {
      // 忽略存储限制
    }
    const isDark = normalized === 'dark';
    el.themeIconSun.classList.toggle('hidden', !isDark);
    el.themeIconMoon.classList.toggle('hidden', isDark);
    el.themeToggleBtn.title = isDark ? '切换浅色主题' : '切换深色主题';
    el.themeToggleBtn.setAttribute('aria-pressed', isDark ? 'true' : 'false');
  }

  function initTheme() {
    let initial = 'light';
    try {
      if (localStorage.getItem(THEME_STORAGE_KEY) === 'dark') {
        initial = 'dark';
      }
    } catch {
      initial = 'light';
    }
    applyTheme(initial);
  }

  // ---------- XSS 安全 Markdown 渲染 ----------

  function renderInlineMarkdown(escapedLine) {
    const codeTokens = [];
    let text = escapedLine.replace(/`([^`\n]+)`/g, (_, code) => {
      const idx = codeTokens.length;
      codeTokens.push(`<code class="inline-code">${code}</code>`);
      return `\u0000ICODE${idx}\u0000`;
    });

    text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) => {
      return `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    });

    text = text.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
    text = text.replace(/__(.+?)__/g, '<strong>$1</strong>');
    text = text.replace(/\*([^*\n]+)\*/g, '<em>$1</em>');
    text = text.replace(/~~([^~]+)~~/g, '<del>$1</del>');

    text = text.replace(/(?<![A-Za-z0-9_:/])@([A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_-])?)/g, '<span class="inline-mention">@$1</span>');
    text = text.replace(/(^|[\s(])#(\d+)\b/g, '$1<span class="inline-seq-ref" data-jump-seq="$2" title="跳转至消息 #$2">#$2</span>');

    return text.replace(/\u0000ICODE(\d+)\u0000/g, (_, idx) => codeTokens[Number(idx)] || '');
  }

  function renderMarkdown(rawMarkdown) {
    const source = String(rawMarkdown || '').replace(/\u0000/g, '');
    if (!source.trim()) return '<p class="muted-caption">（无正文内容）</p>';

    const codeBlocks = [];
    const normalized = source.replace(/\r\n?/g, '\n');
    const withPlaceholders = normalized.replace(/```([a-zA-Z0-9_+-]*)[ \t]*\n([\s\S]*?)```/g, (_, lang, code) => {
      const idx = codeBlocks.length;
      const safeLang = lang ? `<span class="code-lang">${escapeHtml(lang)}</span>` : '';
      const safeCode = escapeHtml(code.replace(/\n$/, ''));
      codeBlocks.push(`<pre class="code-block">${safeLang}<code>${safeCode}</code></pre>`);
      return `\n\u0000CBLOCK${idx}\u0000\n`;
    });

    const lines = escapeHtml(withPlaceholders).split('\n');
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];
      const trimmed = line.trim();

      if (!trimmed) {
        i += 1;
        continue;
      }

      const blockMatch = trimmed.match(/^\u0000CBLOCK(\d+)\u0000$/);
      if (blockMatch) {
        out.push(codeBlocks[Number(blockMatch[1])] || '');
        i += 1;
        continue;
      }

      const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
      if (headingMatch) {
        const level = Math.min(4, Math.max(1, headingMatch[1].length));
        const tag = level <= 2 ? 'h3' : 'h4';
        out.push(`<${tag}>${renderInlineMarkdown(headingMatch[2])}</${tag}>`);
        i += 1;
        continue;
      }

      if (/^&gt;\s?/.test(trimmed)) {
        const quoteLines = [];
        while (i < lines.length && /^&gt;\s?/.test(lines[i].trim())) {
          quoteLines.push(renderInlineMarkdown(lines[i].trim().replace(/^&gt;\s?/, '')));
          i += 1;
        }
        out.push(`<blockquote>${quoteLines.join('<br>')}</blockquote>`);
        continue;
      }

      if (/^[-*+]\s+/.test(trimmed)) {
        const items = [];
        while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
          items.push(`<li>${renderInlineMarkdown(lines[i].trim().replace(/^[-*+]\s+/, ''))}</li>`);
          i += 1;
        }
        out.push(`<ul>${items.join('')}</ul>`);
        continue;
      }

      if (/^\d+\.\s+/.test(trimmed)) {
        const items = [];
        while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
          items.push(`<li>${renderInlineMarkdown(lines[i].trim().replace(/^\d+\.\s+/, ''))}</li>`);
          i += 1;
        }
        out.push(`<ol>${items.join('')}</ol>`);
        continue;
      }

      const paraLines = [];
      while (
        i < lines.length &&
        lines[i].trim() !== '' &&
        !/^\u0000CBLOCK\d+\u0000$/.test(lines[i].trim()) &&
        !/^#{1,4}\s+/.test(lines[i].trim()) &&
        !/^&gt;\s?/.test(lines[i].trim()) &&
        !/^[-*+]\s+/.test(lines[i].trim()) &&
        !/^\d+\.\s+/.test(lines[i].trim())
      ) {
        paraLines.push(renderInlineMarkdown(lines[i]));
        i += 1;
      }
      out.push(`<p>${paraLines.join('<br>')}</p>`);
    }

    return out.join('');
  }

  // ---------- 消息提示 ----------

  function showToast(title, message, variant = 'info', durationMs = 5000) {
    const toast = document.createElement('div');
    toast.className = `toast toast-${variant}`;
    toast.innerHTML = `
      <div class="toast-head">
        <span>${escapeHtml(title)}</span>
        <button type="button" class="toast-close" aria-label="关闭通知">&times;</button>
      </div>
      ${message ? `<div class="toast-body">${escapeHtml(message)}</div>` : ''}
    `;

    const closeBtn = toast.querySelector('.toast-close');
    const removeToast = () => {
      if (toast.parentNode) toast.parentNode.removeChild(toast);
    };
    closeBtn.addEventListener('click', removeToast);
    el.toastContainer.appendChild(toast);

    if (durationMs > 0) {
      setTimeout(removeToast, durationMs);
    }
  }

  // ---------- API 客户端 ----------

  async function apiRequest(url, options = {}) {
    const fetchOpts = {
      headers: {
        'Accept': 'application/json',
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...(options.headers || {}),
      },
      ...options,
    };

    const res = await fetch(url, fetchOpts);
    const contentType = res.headers.get('content-type') || '';
    let payload = null;
    if (contentType.includes('application/json')) {
      payload = await res.json();
    } else {
      const text = await res.text();
      payload = safeJsonParse(text, { message: text });
    }

    if (!res.ok) {
      const detail =
        (payload && (payload.detail || payload.error || payload.message)) ||
        `HTTP ${res.status} ${res.statusText}`;
      const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
      err.status = res.status;
      err.payload = payload;
      throw err;
    }

    return payload;
  }

  // ---------- 健康状态与 SSE 指示器 ----------

  function renderHealthPill() {
    const portPart = state.healthPort ? ` :${state.healthPort}` : '';
    const sseTextMap = {
      connected: 'SSE 实时连接中',
      connecting: 'SSE 连接中',
      reconnecting: 'SSE 重连中',
      error: 'SSE 连接断开',
      idle: 'SSE 空闲',
    };
    const sseLabel = sseTextMap[state.sseState] || 'SSE 空闲';

    if (state.healthOk === true) {
      const prefix = state.sseState === 'connected' ? '实时' : '在线';
      const dotClass = state.sseState === 'error' ? 'dot-pending' : 'dot-ok';
      const content = `
        <span class="status-dot ${dotClass}"></span>
        <span class="status-text tabular">${escapeHtml(`${prefix}${portPart}${state.roleDrift.length ? ' · 角色需同步' : ''}`)}</span>
      `;
      if (el.healthBadge.innerHTML !== content) el.healthBadge.innerHTML = content;
      const pidInfo = state.healthPid ? ` · PID ${state.healthPid}` : '';
      el.healthBadge.title = `守护进程运行中${portPart}${pidInfo} · ${sseLabel}` + (state.roleDrift.length ? ` · 从对应版本重跑安装脚本以同步：${state.roleDrift.join("、")}` : "");
    } else if (state.healthOk === false) {
      const content = `
        <span class="status-dot dot-error"></span>
        <span class="status-text">守护进程离线</span>
      `;
      if (el.healthBadge.innerHTML !== content) el.healthBadge.innerHTML = content;
      el.healthBadge.title = '无法连接守护进程 (/api/health)';
    } else {
      const content = `
        <span class="status-dot dot-pending"></span>
        <span class="status-text">检测中</span>
      `;
      if (el.healthBadge.innerHTML !== content) el.healthBadge.innerHTML = content;
      el.healthBadge.title = '正在检测守护进程状态...';
    }
  }

  function setSseBadge(mode, label) {
    state.sseState = mode;
    const dotMap = {
      connected: 'dot-ok',
      connecting: 'dot-pending',
      reconnecting: 'dot-pending',
      error: 'dot-error',
      idle: 'dot-muted',
    };
    const clsMap = {
      connected: 'sse-live',
      connecting: 'sse-pending',
      reconnecting: 'sse-pending',
      error: 'sse-error',
      idle: '',
    };
    const dotClass = dotMap[mode] || 'dot-muted';
    el.sseBadge.className = `sse-indicator ${clsMap[mode] || ''}`.trim();
    const content = `
      <span class="status-dot ${dotClass}"></span>
      <span class="status-text">${escapeHtml(label)}</span>
    `;
    if (el.sseBadge.innerHTML !== content) el.sseBadge.innerHTML = content;
    renderHealthPill();
  }

  async function checkHealth() {
    try {
      const data = await apiRequest('/api/health');
      const ok = data?.status ? data.status === 'ok' || data.ok === true : true;
      state.healthOk = ok;
      state.roleDrift = data?.stale_role_contracts || [];
      state.healthPort = data?.port || null;
      state.healthPid = data?.pid || null;
      renderHealthPill();
    } catch {
      state.healthOk = false;
      renderHealthPill();
    }
  }

  // ---------- 数据加载与水合 ----------

  function syncUrlParams() {
    const params = new URLSearchParams(window.location.search);
    if (state.selectedProjectId) params.set('project_id', state.selectedProjectId);
    else params.delete('project_id');
    if (state.selectedRunId) params.set('run_id', state.selectedRunId);
    else params.delete('run_id');
    if (state.allModes) params.set('mode', 'all');
    else params.delete('mode');
    if (state.runSource !== 'all') params.set('source', state.runSource);
    else params.delete('source');
    const qs = params.toString();
    const target = qs ? `${window.location.pathname}?${qs}` : window.location.pathname;
    window.history.replaceState(null, '', target);
    renderModeLinks();
  }

  function renderModeLinks() {
    const current = new URLSearchParams(window.location.search);
    const params = new URLSearchParams();
    const projectId = state.selectedProjectId || current.get('project_id');
    if (projectId) params.set('project_id', projectId);
    const source = current.get('source');
    if (Object.hasOwn(CODEX_SOURCE_LABELS, source)) params.set('source', source);
    const qs = params.toString();
    const query = qs ? `?${qs}` : '';
    for (const link of el.modeLinks) {
      const mode = link.dataset.modeLink;
      link.setAttribute('href', `/${mode}${query}`);
      if (mode === PAGE_MODE) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
  }

  function applyCodexCatalog(catalog) {
    if (!catalog || !catalog.available || !Array.isArray(catalog.projects)) {
      return false;
    }
    state.codexCatalogAvailable = true;
    state.codexProjects = catalog.projects;
    state.projects = catalog.projects;
    return true;
  }

  function codexThreadSource(thread) {
    return thread.client_kind === 'cli' ? 'cli' : 'desktop';
  }

  function matchesCodexSource(thread, source = state.runSource) {
    return source === 'all' || codexThreadSource(thread) === source;
  }

  function projectsForSource() {
    const projects = state.codexCatalogAvailable ? state.codexProjects : state.projects;
    if (state.runSource === 'desktop') return projects.filter((p) => p.project_origin !== 'cli');
    if (state.runSource === 'cli') {
      return projects.filter((p) => p.project_origin === 'cli' || p.threads?.some((t) => t.client_kind === 'cli'));
    }
    return projects;
  }

  function collectCodexRuns(projectId = ALL_PROJECTS, mode = null, source = 'all') {
    const runs = [];
    for (const proj of state.codexProjects) {
      if (projectId && projectId !== ALL_PROJECTS && String(proj.id) !== String(projectId)) {
        continue;
      }
      for (const thread of proj.threads || []) {
        if (!matchesCodexSource(thread, source)) continue;
        for (const run of thread.runs || []) {
          if (!mode || run.mode === mode) {
            runs.push(run);
          }
        }
      }
    }
    runs.sort((a, b) => Number(b.status === 'active') - Number(a.status === 'active') || runUpdatedMs(b) - runUpdatedMs(a));
    return runs;
  }

  function findCodexThread(sessionId) {
    if (!sessionId) return null;
    for (const proj of state.codexProjects) {
      for (const thread of proj.threads || []) {
        if (String(thread.session_id) === String(sessionId)) {
          return { project: proj, thread };
        }
      }
    }
    return null;
  }

  async function selectCodexThread(projectId, sessionId) {
    if (state.selectedProjectId !== ALL_PROJECTS && projectId && String(state.selectedProjectId) !== String(projectId)) {
      state.selectedProjectId = projectId;
    }
    state.selectedSessionId = sessionId;
    const mode = state.allModes ? null : PAGE_MODE;
    const scope = state.selectedProjectId === ALL_PROJECTS ? ALL_PROJECTS : (projectId || state.selectedProjectId || ALL_PROJECTS);
    const threadRuns = collectCodexRuns(scope, mode).filter((r) => String(r.session_id) === String(sessionId));
    if (threadRuns.length > 0) {
      await selectRun(threadRuns[0].id);
      return;
    }
    state.selectedRunId = null;
    clearRunState();
    state.loadState = 'idle';
    syncUrlParams();
    renderProjectSelector();
    renderRunSelector();
    updateTopRunControls();
    renderAll();
  }

  function projectFor(id) {
    return state.projects.find((p) => String(p.id) === String(id));
  }

  function canonicalRunProject(run) {
    return run.canonical_project_id || projectFor(run.project_id)?.canonical_project_id || run.project_id;
  }

  function inRunProject(run, projectId) {
    if (!projectId || projectId === ALL_PROJECTS) return true;
    if (String(run.project_id) === String(projectId) || String(canonicalRunProject(run)) === String(projectId)) {
      return true;
    }
    if (state.codexCatalogAvailable) {
      return collectCodexRuns(projectId, null).some((r) => String(r.id) === String(run.id));
    }
    return false;
  }

  function validateRunContext(run, runId = null, projectId = null, mode = PAGE_MODE) {
    if (!run?.id || !run.project_id || !Object.hasOwn(MODE_LABELS, run.mode)) {
      throw new Error('任务元数据不完整或模式无效');
    }
    if (runId && String(run.id) !== String(runId)) throw new Error('返回的任务与所选任务不匹配');
    if (mode && run.mode !== mode) throw new Error(`任务属于 ${MODE_NAMES[run.mode]}，请从对应入口打开`);
    if (!inRunProject(run, projectId)) throw new Error('所选任务不属于该项目');
  }

  async function resolveRun(runId, projectId = null, mode = PAGE_MODE) {
    const version = state.contextVersion;
    const data = await apiRequest(`/api/runs/${encodeURIComponent(runId)}`);
    if (version !== state.contextVersion) return null;
    validateRunContext(data.run, runId, null, mode);
    if (String(data.project?.id) !== String(data.run.project_id)) throw new Error('任务与项目元数据不匹配');
    const codexMatch = state.codexCatalogAvailable
      ? collectCodexRuns(ALL_PROJECTS, null).find((r) => String(r.id) === String(runId))
      : null;
    const run = {
      ...data.run,
      canonical_project_id: codexMatch?.canonical_project_id || data.project.canonical_project_id || data.run.project_id,
    };
    validateRunContext(run, runId, projectId, mode);
    return run;
  }

  async function loadProjects() {
    const params = new URLSearchParams(window.location.search);
    state.allModes = params.get('mode') === 'all';
    const source = params.get('source');
    state.runSource = Object.hasOwn(CODEX_SOURCE_LABELS, source) ? source : 'all';
    const requestedProject = state.selectedProjectId || params.get('project_id');
    const requestedRun = state.selectedRunId || params.get('run_id');
    const requestedSession = state.selectedSessionId;
    state.selectedProjectId = requestedProject || null;
    state.selectedRunId = requestedRun || null;
    state.runs = [];
    clearRunState();
    const version = state.contextVersion;
    state.loadState = 'loading';
    renderRunSelector();
    renderAll();
    try {
      const data = await apiRequest('/api/projects');
      if (version !== state.contextVersion) return;
      const usedCodex = applyCodexCatalog(data?.codex_catalog);
      if (usedCodex) {
        if (Array.isArray(data.codex_catalog.global_active_runs)) {
          state.globalActiveRuns = data.codex_catalog.global_active_runs;
          const activeIds = new Set(state.globalActiveRuns.map((r) => r.session_id).filter(Boolean));
          el.globalActiveBadge.textContent = `${activeIds.size} 个会话运行中`;
          el.globalActiveBadge.classList.remove('hidden');
          el.globalActiveBadge.classList.toggle('has-active', activeIds.size > 0);
        }
        if (Array.isArray(data.codex_catalog.concurrent_risks)) {
          state.riskyProjectIds = new Set(
            data.codex_catalog.concurrent_risks
              .filter((risk) => risk.concurrent_local_write_risk)
              .map((risk) => risk.canonical_project_id)
          );
        }
        renderProjectSelector();
        let projectId = requestedProject;
        let runId = requestedRun;
        let exactRun = null;
        if (requestedRun) {
          const catalogMatch = collectCodexRuns(ALL_PROJECTS, null).find((r) => String(r.id) === String(requestedRun));
          if (catalogMatch) {
            validateRunContext(catalogMatch, requestedRun, requestedProject, state.allModes ? null : PAGE_MODE);
            exactRun = catalogMatch;
            projectId = requestedProject || canonicalRunProject(catalogMatch);
          } else {
            exactRun = await resolveRun(requestedRun, requestedProject, state.allModes ? null : PAGE_MODE);
            if (!exactRun) return;
            projectId = requestedProject || canonicalRunProject(exactRun);
          }
        } else if (requestedProject) {
          projectId = requestedProject === ALL_PROJECTS || projectFor(requestedProject)
            ? requestedProject
            : ALL_PROJECTS;
          state.selectedSessionId = requestedSession && findCodexThread(requestedSession) ? requestedSession : null;
        } else {
          projectId = ALL_PROJECTS;
          const modeFilter = state.allModes ? null : PAGE_MODE;
          if (requestedSession && findCodexThread(requestedSession)) {
            state.selectedSessionId = requestedSession;
            const threadRuns = collectCodexRuns(ALL_PROJECTS, modeFilter)
              .filter((r) => String(r.session_id) === String(requestedSession));
            runId = (threadRuns.find((r) => r.status === 'active') || threadRuns[0])?.id || null;
          } else {
            const catalogRuns = collectCodexRuns(ALL_PROJECTS, modeFilter, state.runSource);
            const preferred = catalogRuns.find((r) => r.status === 'active') || catalogRuns[0] || null;
            runId = preferred?.id || null;
          }
        }
        await loadRuns(projectId, runId, exactRun);
        void refreshGlobalSessions().then((supported) => {
          if (supported) connectGlobalEvents();
        });
        return;
      }

      state.projects = Array.isArray(data) ? data : data.projects;
      renderProjectSelector();
      let projectId = requestedProject;
      let runId = requestedRun;
      let exactRun = null;
      if (requestedRun) {
        exactRun = await resolveRun(requestedRun, requestedProject, state.allModes ? null : PAGE_MODE);
        if (!exactRun) return;
        projectId = requestedProject || canonicalRunProject(exactRun);
      } else if (!projectId) {
        const mode = state.allModes ? 'all' : PAGE_MODE;
        const result = await apiRequest(`/api/runs?status=active&mode=${mode}`);
        if (version !== state.contextVersion) return;
        const runs = Array.isArray(result) ? result : result.runs;
        runs.forEach((run) => validateRunContext(run, null, null, state.allModes ? null : PAGE_MODE));
        let preferred = runs[0];
        if (!preferred) {
          const recent = await apiRequest(`/api/runs?mode=${mode}`);
          if (version !== state.contextVersion) return;
          const recentRuns = Array.isArray(recent) ? recent : recent.runs;
          recentRuns.forEach((run) => validateRunContext(run, null, null, state.allModes ? null : PAGE_MODE));
          preferred = recentRuns[0];
        }
        projectId = preferred ? canonicalRunProject(preferred) : (state.projects.find(isWorkspaceProject) || state.projects[0])?.id || null;
        runId = preferred?.id || null;
      }
      if (projectId && projectId !== ALL_PROJECTS && !projectFor(projectId)) {
        throw new Error('所选项目不存在，请重新选择项目');
      }
      await loadRuns(projectId, runId, exactRun);
      // Legacy responses have no S3 catalog fields; do not interleave optional I/O with the core load.
      if (state.projects.length === 0 || state.projects.some((p) => Object.hasOwn(p, 'project_kind'))) {
        void refreshGlobalSessions().then((supported) => {
          if (supported) connectGlobalEvents();
        });
      }
    } catch (err) {
      if (version !== state.contextVersion) return;
      state.loadState = 'error';
      state.loadError = err.message;
      renderProjectSelector();
      renderRunSelector();
      renderAll();
    }
  }


  async function loadRuns(projectId, preferredRunId = null, exactRun = null) {
    state.selectedProjectId = projectId;
    state.selectedRunId = preferredRunId;
    state.runs = [];
    clearRunState();
    const version = state.contextVersion;
    state.loadState = projectId ? 'loading' : 'idle';
    renderProjectSelector();
    renderRunSelector();
    renderAll();
    syncUrlParams();
    if (!projectId) return;
    try {
      if (state.codexCatalogAvailable) {
        const mode = state.allModes ? null : PAGE_MODE;
        const runs = collectCodexRuns(projectId, mode);
        if (preferredRunId && !runs.some((r) => String(r.id) === String(preferredRunId))) {
          const selectedRun = exactRun || await resolveRun(preferredRunId, projectId, mode);
          if (!selectedRun) return;
          validateRunContext(selectedRun, preferredRunId, projectId, mode);
          runs.push(selectedRun);
        }
        runs.sort((a, b) => Number(b.status === 'active') - Number(a.status === 'active') || runUpdatedMs(b) - runUpdatedMs(a));
        state.runs = runs;
        state.runListVersion += 1;
        renderRunSelector();
        let runId = preferredRunId;
        if (!runId && state.selectedSessionId && findCodexThread(state.selectedSessionId)) {
          const sessionRuns = runs.filter((r) => String(r.session_id) === String(state.selectedSessionId));
          runId = sessionRuns[0]?.id || null;
        } else if (!runId) {
          const matchingRuns = state.runSource === 'all' ? runs : collectCodexRuns(projectId, mode, state.runSource);
          runId = matchingRuns[0]?.id || null;
        }
        if (runId) {
          const picked = runs.find((r) => String(r.id) === String(runId));
          if (picked?.session_id) state.selectedSessionId = picked.session_id;
          await selectRun(runId);
        } else {
          state.loadState = 'idle';
          syncUrlParams();
          renderRunSelector();
          updateTopRunControls();
          renderAll();
        }
        return;
      }

      const mode = state.allModes ? null : PAGE_MODE;
      const scope = projectId === ALL_PROJECTS ? '' : `project_id=${encodeURIComponent(projectId)}&`;
      const data = await apiRequest(`/api/runs?${scope}mode=${mode || 'all'}`);
      if (version !== state.contextVersion) return;
      const runs = [...(Array.isArray(data) ? data : data.runs)];
      runs.forEach((run) => validateRunContext(run, null, projectId, mode));
      const freshIds = new Set(runs.map((run) => run.id));
      for (const { runs: cached } of state.globalSessions) {
        for (const run of cached) {
          if (!freshIds.has(run.id) && inRunProject(run, projectId) && (!mode || run.mode === mode)) {
            runs.push(run);
            freshIds.add(run.id);
          }
        }
      }
      if (preferredRunId && !runs.some((r) => String(r.id) === String(preferredRunId))) {
        const selectedRun = exactRun || await resolveRun(preferredRunId, projectId, mode);
        if (!selectedRun) return;
        validateRunContext(selectedRun, preferredRunId, projectId, mode);
        runs.push(selectedRun);
      }
      runs.sort((a, b) => Number(b.status === 'active') - Number(a.status === 'active') || runUpdatedMs(b) - runUpdatedMs(a));
      state.runs = runs;
      state.runListVersion += 1;
      renderRunSelector();
      const runId = preferredRunId || runs[0]?.id;
      if (runId) await selectRun(runId);
      else { state.loadState = 'idle'; syncUrlParams(); renderRunSelector(); renderAll(); }
    } catch (err) {
      if (version !== state.contextVersion) return;
      state.loadState = 'error';
      state.loadError = err.message;
      renderRunSelector();
      renderAll();
    }
  }


  function clearRunState() {
    state.contextVersion += 1;
    state.loadState = 'idle';
    state.loadError = '';
    state.sending = false;
    state.actionBusy = false;
    state.diffRequests.clear();
    state.diffByWorkspace.clear();
    state.diffErrors.clear();
    state.mergePreviewByWorkspace.clear();
    state.inspectorBannerByWorkspace.clear();
    closeEventSource();
    stopGraphReplay();
    if (state.workerModelRetryTimer !== null) {
      clearTimeout(state.workerModelRetryTimer);
      state.workerModelRetryTimer = null;
    }
    state.run = null;
    state.taskPacket = null;
    state.workflow = null;
    state.inbox = null;
    state.nativeActions = null;
    state.progressStatus = null;
    state.resumeContext = null;
    state.planReadiness = null;
    state.workers = [];
    state.helperSubagents = [];
    state.sessionSubagents = [];
    state.modelSummary = [];
    state.controlRequests = [];
    state.workspaces = [];
    state.messages = [];
    state.sessionTurns = [];
    state.channels = new Set(['main', 'human']);
    state.selectedWorkerId = null;
    state.graphStep = null;
    state.graphSelectedNode = null;
    updateTopRunControls();
    renderAll();
  }

  async function selectRun(runId) {
    if (String(state.selectedRunId) !== String(runId)) {
      state.expandedMessages.clear();
      state.overviewExpanded.clear();
    }
    state.selectedRunId = runId;
    clearRunState();
    if (state.codexCatalogAvailable) {
      const catalogRun = collectCodexRuns(ALL_PROJECTS, null).find((r) => String(r.id) === String(runId));
      if (catalogRun?.session_id) state.selectedSessionId = catalogRun.session_id;
    }
    const version = state.contextVersion;
    state.loadState = 'loading';
    syncUrlParams();
    renderRunSelector();
    renderAll();
    if (await refreshSnapshot(runId)) {
      if (version === state.contextVersion) connectEventSource(runId);
    }
  }


  async function refreshSnapshot(runId, opts = {}) {
    if (!runId) return false;
    const version = state.contextVersion;
    const request = ++state.snapshotVersion;
    try {
      const snap = await apiRequest(`/api/runs/${encodeURIComponent(runId)}/snapshot`);
      if (version !== state.contextVersion || request !== state.snapshotVersion) return false;
      const mode = state.run?.mode || (state.allModes ? state.runs.find((r) => r.id === runId)?.mode || null : PAGE_MODE);
      validateRunContext(snap.run, runId, state.selectedProjectId, mode);
      applySnapshot(snap);
      state.loadState = 'ready';
      state.loadError = '';
      renderAll();
      return true;
    } catch (err) {
      if (version !== state.contextVersion || request !== state.snapshotVersion) return false;
      clearRunState();
      state.loadState = 'error';
      state.loadError = err.message;
      renderRunSelector();
      renderAll();
      return false;
    }
  }


  function applySnapshot(snap) {
    let run = snap.run;
    if (state.codexCatalogAvailable && run?.id) {
      const catalogRun = collectCodexRuns(ALL_PROJECTS, null).find((r) => String(r.id) === String(run.id));
      if (catalogRun) {
        run = {
          ...run,
          canonical_project_id: catalogRun.canonical_project_id,
          codex_project_name: catalogRun.codex_project_name || run.codex_project_name,
          codex_thread_name: catalogRun.codex_thread_name || run.codex_thread_name,
          session_display_name: catalogRun.session_display_name || run.session_display_name,
        };
      }
    }
    state.run = run;
    if (run?.session_id) {
      state.selectedSessionId = run.session_id;
    }
    state.sessionTurns = snap.session_turns ?? [];
    state.workflow = snap.workflow ?? null;
    state.inbox = snap.inbox ?? null;
    state.nativeActions = snap.native_actions ?? null;
    state.progressStatus = snap.progress_status ?? null;
    state.resumeContext = snap.resume_context ?? null;
    state.planReadiness = snap.plan_readiness ?? null;

    if (Array.isArray(snap.task_packets) && snap.task_packets.length > 0) {
      const sorted = [...snap.task_packets].sort((a, b) => Number(b.version || 0) - Number(a.version || 0));
      state.taskPacket = sorted[0];
    } else {
      state.taskPacket = snap.task_packet || null;
    }

    state.controlRequests = Array.isArray(snap.control_requests) ? snap.control_requests : [];
    state.workers = Array.isArray(snap.workers) ? snap.workers : [];
    state.helperSubagents = Array.isArray(snap.helper_subagents) ? snap.helper_subagents : [];
    state.sessionSubagents = Array.isArray(snap.session_subagents) ? snap.session_subagents : [];
    state.modelSummary = Array.isArray(snap.model_summary) ? snap.model_summary : [];
    state.workspaces = Array.isArray(snap.workspaces) ? snap.workspaces : [];

    const rawMessages = Array.isArray(snap.messages)
      ? snap.messages
      : (Array.isArray(snap.board_messages) ? snap.board_messages : []);
    const bySeq = new Map();
    for (const msg of rawMessages) {
      if (msg && msg.seq !== undefined) {
        bySeq.set(Number(msg.seq), msg);
      }
    }
    state.messages = Array.from(bySeq.values()).sort((a, b) => Number(a.seq) - Number(b.seq));

    const chSet = new Set(['main', 'human']);
    if (Array.isArray(snap.channels)) {
      snap.channels.forEach((c) => chSet.add(normalizeChannel(c)));
    }
    for (const msg of state.messages) {
      chSet.add(normalizeChannel(msg.channel));
    }
    state.channels = chSet;

    if ((state.selectedWorkerId === null || state.selectedWorkerId === undefined) && state.workers.length > 0) {
      state.selectedWorkerId = state.workers[0].id;
    } else if (state.selectedWorkerId !== null && state.selectedWorkerId !== undefined) {
      const stillExists = state.workers.some((w) => String(w.id) === String(state.selectedWorkerId));
      if (!stillExists) {
        state.selectedWorkerId = state.workers.length > 0 ? state.workers[0].id : null;
      }
    }
  }

  // ---------- SSE 实时事件流 ----------

  function connectGlobalEvents() {
    if (state.globalEventSource) return;
    closeEventSource();
    const source = new EventSource('/api/events');
    state.globalEventSource = source;
    let pending = false;
    let refreshing = false;
    const refresh = async () => {
      pending = true;
      if (refreshing) return;
      refreshing = true;
      try {
        await Promise.resolve();
        while (pending) {
          pending = false;
          await refreshGlobalSessions();
        }
      } finally {
        refreshing = false;
      }
    };
    // Recheck after subscription so a write between the initial fetch and connect isn't lost.
    attachRunEvents(source, () => state.globalEventSource === source ? state.selectedRunId : null, refresh);
    source.onopen = () => {
      setSseBadge('connected', '实时流');
      if (state.run && state.loadState === 'ready') refreshSnapshot(state.selectedRunId, { silent: true });
      void refresh();
    };
    source.onerror = () => setSseBadge('reconnecting', '重连中...');
  }

  async function refreshGlobalSessions() {
    const version = ++state.globalSessionsVersion;
    const listVersion = state.runListVersion;
    let data;
    try {
      data = await apiRequest('/api/sessions');
    } catch {
      // Older daemons can still serve the project and run selectors.
      return;
    }
    if (version !== state.globalSessionsVersion) return;
    if (data?.codex_catalog?.available && applyCodexCatalog(data.codex_catalog)) {
      state.globalSessions = Array.isArray(data.sessions) ? data.sessions : [];
      state.globalActiveRuns = Array.isArray(data.codex_catalog.global_active_runs)
        ? data.codex_catalog.global_active_runs
        : (Array.isArray(data.global_active_runs) ? data.global_active_runs : []);
      const risks = Array.isArray(data.codex_catalog.concurrent_risks)
        ? data.codex_catalog.concurrent_risks
        : (Array.isArray(data.concurrent_risks) ? data.concurrent_risks : []);
      state.riskyProjectIds = new Set(
        risks.filter((risk) => risk.concurrent_local_write_risk).map((risk) => risk.canonical_project_id)
      );
      const activeIds = new Set(state.globalActiveRuns.map((run) => run.session_id).filter(Boolean));
      el.globalActiveBadge.textContent = `${activeIds.size} 个会话运行中`;
      el.globalActiveBadge.classList.remove('hidden');
      el.globalActiveBadge.classList.toggle('has-active', activeIds.size > 0);

      if (state.selectedProjectId && state.selectedProjectId !== ALL_PROJECTS && !projectFor(state.selectedProjectId)) {
        state.selectedProjectId = ALL_PROJECTS;
        syncUrlParams();
      }
      const selectedThreadId = state.selectedSessionId || state.run?.session_id || null;
      const threadStillExists = selectedThreadId ? Boolean(findCodexThread(selectedThreadId)) : true;
      let clearedSelection = false;

      if (listVersion === state.runListVersion && state.selectedProjectId &&
          (state.loadState === 'idle' || state.loadState === 'ready')) {
        const listed = collectCodexRuns(state.selectedProjectId, state.allModes ? null : PAGE_MODE);
        const current = state.run ? listed.find((run) => String(run.id) === String(state.run.id)) : null;
        if (state.run && !threadStillExists) {
          state.selectedRunId = null;
          state.selectedSessionId = null;
          clearRunState();
          syncUrlParams();
          clearedSelection = true;
        } else if (state.run && !current) {
          if (inRunProject(state.run, state.selectedProjectId) && (state.allModes || state.run.mode === PAGE_MODE)) {
            listed.push(state.run);
          }
        }
        state.runs = listed;
        if (current) {
          state.run = { ...state.run, ...current };
          renderOverview();
        } else if (!state.run && !threadStillExists) {
          state.selectedSessionId = null;
          state.selectedRunId = null;
          clearedSelection = true;
        }
      } else if (!threadStillExists) {
        state.selectedSessionId = null;
        clearedSelection = true;
      }

      renderProjectSelector();
      renderRunSelector();
      updateTopRunControls();
      renderProjectWriteRisk();
      if (clearedSelection || (!state.run && state.selectedSessionId)) {
        renderOverview();
      }
      if (state.cmdPaletteOpen) renderCommandPalette();
      return true;
    }

    if (!Array.isArray(data?.sessions) || !Array.isArray(data.global_active_runs)) return;
    const runs = data.sessions.flatMap((session) => session.runs);
    let projectsChanged = false;
    if (runs.some((run) => !projectFor(canonicalRunProject(run)))) {
      try {
        const catalog = await apiRequest('/api/projects');
        if (version !== state.globalSessionsVersion) return;
        const projects = Array.isArray(catalog) ? catalog : catalog?.projects;
        if (Array.isArray(projects)) {
          state.projects = projects;
          projectsChanged = true;
        }
      } catch {
        if (version !== state.globalSessionsVersion) return;
      }
    }
    state.globalSessions = data.sessions;
    state.globalActiveRuns = data.global_active_runs;
    state.riskyProjectIds = new Set((data.concurrent_risks || [])
      .filter((risk) => risk.concurrent_local_write_risk).map((risk) => risk.canonical_project_id));
    const activeIds = new Set(state.globalActiveRuns.map((run) => run.session_id).filter(Boolean));
    el.globalActiveBadge.textContent = `${activeIds.size} 个会话运行中`;
    el.globalActiveBadge.classList.remove('hidden');
    el.globalActiveBadge.classList.toggle('has-active', activeIds.size > 0);

    const activeByProject = new Map();
    const sessionsByProject = new Map();
    for (const run of state.globalActiveRuns) {
      const id = canonicalRunProject(run);
      activeByProject.set(id, (activeByProject.get(id) || 0) + 1);
      if (run.session_id) {
        if (!sessionsByProject.has(id)) sessionsByProject.set(id, new Set());
        sessionsByProject.get(id).add(run.session_id);
      }
    }
    for (const project of state.projects) {
      const id = project.canonical_project_id || project.id;
      const activeCount = activeByProject.get(id) || 0;
      const sessionCount = sessionsByProject.get(id)?.size || 0;
      if (project.active_run_count !== activeCount || project.active_session_count !== sessionCount) {
        project.active_run_count = activeCount;
        project.active_session_count = sessionCount;
        projectsChanged = true;
      }
    }
    if (projectsChanged) renderProjectSelector();

    if (listVersion === state.runListVersion && state.selectedProjectId &&
        (state.loadState === 'idle' || state.loadState === 'ready')) {
      const listed = runs.filter((run) =>
        inRunProject(run, state.selectedProjectId) && (state.allModes || run.mode === PAGE_MODE));
      const current = listed.find((run) => run.id === state.run?.id);
      if (state.run && !current) listed.push(state.run);
      state.runs = listed;
      renderRunSelector();
      if (current) {
        state.run = { ...state.run, ...current };
        renderOverview();
      }
    }
    if (projectsChanged || state.run) updateTopRunControls();
    renderProjectWriteRisk();
    renderRunAlertsBanner();
    if (state.cmdPaletteOpen) renderCommandPalette();
    return true;
  }

  function closeEventSource() {
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
    state.sseRunId = null;
    state.sseHadError = false;
    setSseBadge('idle', 'SSE 空闲');
  }

  function connectEventSource(runId) {
    if (state.globalEventSource) {
      const ready = state.globalEventSource.readyState === 1;
      setSseBadge(ready ? 'connected' : 'connecting', ready ? '实时流' : '连接实时流...');
      return;
    }
    closeEventSource();
    if (!runId) return;

    state.sseRunId = runId;
    state.sseHadError = false;
    setSseBadge('connecting', '连接实时流...');

    const version = state.contextVersion;
    const es = new EventSource(`/api/events?run_id=${encodeURIComponent(runId)}`);
    state.eventSource = es;

    const ownsStream = () => state.eventSource === es && version === state.contextVersion;
    es.onopen = () => {
      if (!ownsStream()) return;
      const wasReconnect = state.sseHadError;
      state.sseHadError = false;
      setSseBadge('connected', '实时流');
      if (wasReconnect) {
        refreshSnapshot(runId, { silent: true });
      }
    };

    es.onerror = () => {
      if (!ownsStream()) return;
      state.sseHadError = true;
      if (es.readyState === EventSource.CONNECTING) {
        setSseBadge('reconnecting', '重连中...');
      } else {
        setSseBadge('error', '连接断开');
      }
    };

    attachRunEvents(es, () => ownsStream() ? runId : null);
  }

  function attachRunEvents(es, currentRunId, refreshCatalog = null) {
    const handleEvent = (eventType, rawData) => {
      if (refreshCatalog && ['run_updated', 'session_updated', 'workspace_updated', 'codex_catalog_updated'].includes(eventType)) {
        void refreshCatalog();
      }
      if (eventType === 'storage_updated') {
        const parsedStorage = safeJsonParse(rawData, null);
        const storageData = parsedStorage && typeof parsedStorage === 'object'
          ? (parsedStorage.data && typeof parsedStorage.data === 'object' ? parsedStorage.data : parsedStorage)
          : null;
        const prunedNote = describePrunedUpgradeBackups(storageData?.pruned_upgrade_backups);
        if (prunedNote) {
          showToast('已删除过期的升级备份', prunedNote, 'warning', 8000);
        }
        if (storageData?.report && typeof storageData.report === 'object') {
          state.storageReport = storageData.report;
          state.storageLoadError = '';
          renderStorageBadge();
          if (state.storageModalOpen) renderStorageModal();
        } else {
          void loadStorageReport({ silent: true });
        }
        return;
      }
      if (eventType === 'workspace_updated' && state.storageModalOpen) {
        void loadStorageReport({ silent: true });
      }
      const runId = currentRunId();
      if (!runId) return;
      const payload = safeJsonParse(rawData, null);
      if (!payload || typeof payload !== 'object') return;
      const data = payload.data && typeof payload.data === 'object' ? payload.data : payload;
      const eventRunId = data.run_id || data.run?.id;
      if ((refreshCatalog || eventRunId) && String(eventRunId) !== String(runId)) return;

      switch (eventType) {
        case 'board_message':
          upsertBoardMessage(data.message || data);
          break;
        case 'worker_control_updated':
          upsertControlRequest(data.control_request);
          break;
        case 'worker_updated':
          upsertWorker(data.worker || data);
          break;
        case 'workspace_updated':
          upsertWorkspace(data.workspace || data);
          break;
        case 'run_updated':
          applyRunUpdate(data.run || data);
          break;
        case 'task_packet_updated':
          state.taskPacket = data.task_packet || data;
          renderTaskPacket();
          renderOverview();
          renderGraph();
          break;
        case 'workflow_updated':
        case 'inbox_updated':
        case 'native_action_updated':
        case 'session_updated':
          refreshSnapshot(runId, { silent: true });
          break;
        case 'stall_hint':
          handleStallHint(data, runId);
          break;
        case 'stall_alert':
          handleStallAlert(data);
          break;
        default:
          break;
      }
    };

    const namedEvents = [
      'board_message',
      'worker_updated',
      'worker_control_updated',
      'workspace_updated',
      'storage_updated',
      'run_updated',
      'session_updated',
      'codex_catalog_updated',
      'task_packet_updated',
      'stall_hint',
      'stall_alert',
      'workflow_updated',
      'inbox_updated',
      'native_action_updated',
    ];
    for (const evtName of namedEvents) {
      es.addEventListener(evtName, (evt) => handleEvent(evtName, evt.data));
    }

    es.onmessage = (evt) => {
      const parsed = safeJsonParse(evt.data, null);
      if (!parsed || typeof parsed !== 'object') return;
      const evtType = parsed.event || parsed.type;
      if (evtType) {
        handleEvent(evtType, parsed.data !== undefined ? parsed.data : parsed);
      }
    };
  }

  function upsertBoardMessage(msg) {
    if (!msg || msg.seq === undefined) return;
    const seqNum = Number(msg.seq);
    const idx = state.messages.findIndex((m) => Number(m.seq) === seqNum);
    if (idx >= 0) {
      state.messages[idx] = msg;
    } else {
      state.messages.push(msg);
      state.messages.sort((a, b) => Number(a.seq) - Number(b.seq));
    }

    const ch = normalizeChannel(msg.channel);
    if (!state.channels.has(ch)) {
      state.channels.add(ch);
      renderChannelControls();
    } else {
      renderChannelTabsOnly();
    }
    renderMentionFilterOptions();
    renderBoardFeed({ isLiveAppend: idx < 0 });
    renderTabCounts();
    renderOverview();
    renderGraph();
  }

  const WORKER_MODEL_PRESERVED_FIELDS = [
    'model',
    'reasoning_effort',
    'model_provider',
    'codex_thread_id',
    'agent_nickname',
    'model_source',
    'subagents',
  ];

  function mergeWorkerPreserveModel(existing, incoming) {
    const merged = { ...existing, ...incoming };
    for (const field of WORKER_MODEL_PRESERVED_FIELDS) {
      if ((incoming[field] === undefined || incoming[field] === null) && existing[field] !== undefined && existing[field] !== null) {
        merged[field] = existing[field];
      }
    }
    return merged;
  }

  function upsertWorker(worker) {
    if (!worker) return;
    const idx = state.workers.findIndex(
      (w) => (worker.id && String(w.id) === String(worker.id)) || (worker.name && w.name === worker.name)
    );
    let mergedWorker;
    if (idx >= 0) {
      mergedWorker = mergeWorkerPreserveModel(state.workers[idx], worker);
      state.workers[idx] = mergedWorker;
    } else {
      mergedWorker = worker;
      state.workers.push(mergedWorker);
    }
    renderWorkers();
    renderTaskPacket();
    renderMentionFilterOptions();
    renderTabCounts();
    renderOverview();
    renderGraph();
    if (String(state.selectedWorkerId) === String(mergedWorker.id)) {
      renderInspector();
    }
    if (worker.agent_id && !mergedWorker.model && state.run?.session_id && state.selectedRunId) {
      if (state.workerModelRetryTimer !== null) {
        clearTimeout(state.workerModelRetryTimer);
      }
      const targetRunId = state.selectedRunId;
      state.workerModelRetryTimer = setTimeout(() => {
        state.workerModelRetryTimer = null;
        if (state.selectedRunId === targetRunId) {
          void refreshSnapshot(targetRunId, { silent: true });
        }
      }, 1000);
    }
  }

  function upsertWorkspace(ws) {
    if (!ws || !ws.id) return;
    const idx = state.workspaces.findIndex((item) => String(item.id) === String(ws.id));
    if (idx >= 0) {
      state.workspaces[idx] = { ...state.workspaces[idx], ...ws };
    } else {
      state.workspaces.push(ws);
    }
    renderWorkers();

    const selectedWorker = state.workers.find((w) => String(w.id) === String(state.selectedWorkerId));
    const selectedWs = getWorkerWorkspace(selectedWorker);
    if (selectedWs && String(selectedWs.id) === String(ws.id)) {
      renderInspector();
      if (state.inspectorOpen && ws.status !== 'cleaned') {
        loadWorkspaceDiff(ws.id, { silent: true });
      }
    }
  }

  function applyRunUpdate(updatedRun) {
    try {
      validateRunContext(updatedRun, state.selectedRunId, state.selectedProjectId, state.run?.mode || PAGE_MODE);
    } catch (err) {
      state.runs = [];
      clearRunState();
      state.loadState = 'error';
      state.loadError = err.message;
      renderRunSelector();
      renderAll();
      return;
    }
    const prevEnded = isRunEnded();
    const prevStatus = String(state.run?.status || '').toLowerCase();
    state.run = { ...(state.run || {}), ...updatedRun };
    const idx = state.runs.findIndex((r) => String(r.id) === String(updatedRun.id));
    if (idx >= 0) {
      state.runs[idx] = { ...state.runs[idx], ...updatedRun };
    }
    renderRunSelector();
    updateTopRunControls();
    renderOverview();
    const nextStatus = String(state.run?.status || '').toLowerCase();
    if (prevEnded !== isRunEnded() || prevStatus !== nextStatus) {
      renderWorkers();
      renderGraph();
      renderInspector();
    }
  }

  function handleStallHint(data, runId) {
    if (data?.classification && typeof data.classification === 'object') {
      state.progressStatus = data.classification;
      renderOverview();
    }
    if (data?.worker) {
      upsertWorker(data.worker);
    }
    if (data?.message) {
      upsertBoardMessage(data.message);
    }
    if (runId) {
      refreshSnapshot(runId, { silent: true });
    }
    const summary = data?.message?.summary || '检测到心跳过期提示，请观察宿主子代理状态。';
    showToast('心跳观察提示', summary, 'info', 6000);
  }

  function handleStallAlert(data) {
    const worker = data.worker || null;
    if (worker) {
      upsertWorker({ ...worker, stalled_alerted: 1 });
    } else if (data.worker_id || data.worker_name) {
      const target = state.workers.find(
        (w) =>
          (data.worker_id && String(w.id) === String(data.worker_id)) ||
          (data.worker_name && w.name === data.worker_name)
      );
      if (target) {
        upsertWorker({ ...target, stalled_alerted: 1 });
      }
    }
    if (data.message) {
      upsertBoardMessage(data.message);
    }
    const label = data.worker_name || worker?.name || '成员';
    showToast('成员心跳告警', `@${label} 心跳已超过停滞阈值，请检查工作状态。`, 'warning', 7000);
  }

  // ---------- 顶部栏、侧边栏选择器与命令面板 ----------

  function setSidebarOpen(open) {
    state.sidebarOpen = Boolean(open);
    const isMobile = window.innerWidth <= 1080;
    el.contextSidebar.classList.toggle('is-collapsed', !state.sidebarOpen);
    el.toggleSidebarBtn.setAttribute('aria-expanded', state.sidebarOpen ? 'true' : 'false');
    el.sidebarBackdrop.classList.toggle('hidden', !(state.sidebarOpen && isMobile));
  }

  function setProjectPopoverOpen(open) {
    state.projectPopoverOpen = Boolean(open);
    el.projectPopover.classList.toggle('hidden', !state.projectPopoverOpen);
    el.projectSwitcherBtn.setAttribute('aria-expanded', state.projectPopoverOpen ? 'true' : 'false');
    if (state.projectPopoverOpen) {
      state.projectSearchQuery = '';
      el.projectSearchInput.value = '';
      renderProjectPopover();
      el.projectSearchInput.focus();
    }
  }

  function projectName(project) {
    return project?.display_name || project?.codex_project_name || project?.name || project?.root_path || '';
  }

  function isWorkspaceProject(project) {
    // Before S3, the project API did not distinguish fixture projects.
    return !project.canonical_project_id && (!Object.hasOwn(project, 'project_kind') || project.project_kind === 'workspace');
  }

  function sessionName(run) {
    return run.codex_thread_name || run.session_display_name || (run.session_id ? run.title || run.session_id : '');
  }

  function runTitle(run) {
    return run.title || `任务 ${shortId(run.id)}`;
  }

  function runContextLabel(run) {
    return run.session_id ? [sessionName(run), run.session_seq ? `#${run.session_seq}` : ''].filter(Boolean).join(' · ') : runTitle(run);
  }

  function replaceSelectorMarkup(container, html, keys, fallback) {
    if (container.innerHTML === html) return;
    const focused = document.activeElement;
    let selector = '';
    if (focused && container.contains(focused)) {
      selector = keys.map((key) => [key, focused.getAttribute(key)])
        .filter(([, value]) => value !== null)
        .map(([key, value]) => `[${key}="${CSS.escape(value)}"]`).join('');
      if (!selector && focused.tagName === 'SUMMARY') {
        const group = focused.closest('[data-session-group], [data-fixture-group], [data-codex-project]');
        if (group) {
          const sid = group.getAttribute('data-session-group');
          const cpid = group.getAttribute('data-codex-project');
          selector = sid !== null
            ? `[data-session-group="${CSS.escape(sid)}"] > summary`
            : cpid !== null
              ? `[data-codex-project="${CSS.escape(cpid)}"] > summary`
              : '[data-fixture-group] > summary';
        }
      }
    }
    container.innerHTML = html;
    if (selector) {
      const target = container.querySelector(selector);
      (target?.getClientRects().length ? target : fallback).focus({ preventScroll: true });
    }
  }

  function renderProjectPopover() {
    const q = state.projectSearchQuery.trim().toLowerCase();
    const projects = projectsForSource();
    if (state.codexCatalogAvailable) {
      const allLabel = '全部项目（Codex 目录）';
      const list = projects.filter((p) => [projectName(p), p.name, p.root_path, p.project_origin, CODEX_SOURCE_LABELS[p.project_origin]].join(' ').toLowerCase().includes(q));
      const renderCodexItem = (p, isAll = false) => {
        const selected = String(p.id) === String(state.selectedProjectId);
        const threadBadge = !isAll
          ? (p.thread_count > 0
              ? `<span class="chip-tag tabular tint-muted">${escapeHtml(p.thread_count)} 个对话</span>`
              : '<span class="chip-tag tint-muted">暂无聊天</span>')
          : '';
        return `
          <button type="button" class="popover-item ${selected ? 'is-selected' : ''}" aria-current="${selected}" data-select-project="${escapeHtml(p.id)}">
            <div class="popover-item-top">
              <span class="popover-item-title">${escapeHtml(projectName(p))}</span>
              ${p.active_run_count > 0 ? `<span class="chip-tag tabular tint-success">${escapeHtml(p.active_run_count)} 个活跃</span>` : ''}
              ${threadBadge}
              ${p.project_origin === 'cli' ? renderCodexSourceBadge('cli') : ''}
              ${p.is_git ? '<span class="chip-tag tint-primary">[Git]</span>' : ''}
            </div>
            ${p.root_path ? `<span class="popover-item-path mono" title="${escapeHtml(p.root_path)}">${escapeHtml(p.root_path)}</span>` : ''}
          </button>`;
      };
      const showAll = !q || allLabel.toLowerCase().includes(q) || ALL_PROJECTS_LABEL.toLowerCase().includes(q);
      replaceSelectorMarkup(
        el.projectPopoverList,
        (showAll ? renderCodexItem({ id: ALL_PROJECTS, name: allLabel }, true) : '') +
        list.map((p) => renderCodexItem(p, false)).join('') +
        (list.length === 0 ? `<div class="empty-state">${projects.length ? '未匹配到相关 Codex 项目' : '暂无此来源的 Codex 项目'}</div>` : ''),
        ['data-select-project'],
        el.projectSearchInput
      );
      return;
    }

    const list = projects.filter((p) => `${projectName(p)} ${p.name || ''} ${p.root_path || ''}`.toLowerCase().includes(q));
    const renderItem = (p) => {
      const selected = String(p.id) === String(state.selectedProjectId);
      return `
        <button type="button" class="popover-item ${selected ? 'is-selected' : ''}" aria-current="${selected}" data-select-project="${escapeHtml(p.id)}">
          <div class="popover-item-top">
            <span class="popover-item-title">${escapeHtml(projectName(p))}</span>
            ${p.active_run_count != null ? `<span class="chip-tag tabular ${p.active_run_count ? 'tint-success' : 'tint-muted'}">${escapeHtml(p.active_run_count)} 个活跃</span>` : ''}
            ${p.active_session_count ? `<span class="chip-tag tabular tint-muted">${escapeHtml(p.active_session_count)} 个会话</span>` : ''}
            ${p.is_git ? '<span class="chip-tag tint-primary">[Git]</span>' : ''}
          </div>
          ${p.root_path ? `<span class="popover-item-path mono" title="${escapeHtml(p.root_path)}">${escapeHtml(p.root_path)}</span>` : ''}
        </button>`;
    };
    const primary = list.filter(isWorkspaceProject);
    const fixtures = list.filter((p) => !isWorkspaceProject(p));
    replaceSelectorMarkup(el.projectPopoverList,
      (ALL_PROJECTS_LABEL.includes(q) ? renderItem({ id: ALL_PROJECTS, name: ALL_PROJECTS_LABEL }) : '') +
      primary.map(renderItem).join('') +
      (fixtures.length ? `<details class="selector-disclosure" data-fixture-group ${state.projectFixturesOpen || q ? 'open' : ''}>
        <summary>临时与验收夹具（${fixtures.length}）</summary>${fixtures.map(renderItem).join('')}</details>` : '') +
      (list.length === 0 ? `<div class="empty-state">${state.projects.length ? '未匹配到相关项目' : '暂无已注册项目'}</div>` : ''),
      ['data-select-project'], el.projectSearchInput);
  }

  function formatRelativeTimeShort(raw) {
    const ms = parseTimestampMs(raw);
    if (ms === null) return '';
    const sec = Math.max(0, Math.floor((Date.now() - ms) / 1000));
    if (sec < 60) return '刚刚';
    if (sec < 3600) return `${Math.floor(sec / 60)}分钟前`;
    if (sec < 86400) return `${Math.floor(sec / 3600)}小时前`;
    const d = new Date(ms);
    return `${String(d.getMonth() + 1).padStart(2, '0')}/${String(d.getDate()).padStart(2, '0')}`;
  }

  function runUpdatedMs(run) {
    return parseTimestampMs(run.updated_at ?? run.created_at) ?? 0;
  }

  function renderRunModeToggle() {
    const currentLabel = PAGE_MODE && MODE_BADGES[PAGE_MODE] ? `仅 ${MODE_BADGES[PAGE_MODE]}` : '仅本模式';
    if (el.runModeCurrentBtn) {
      el.runModeCurrentBtn.textContent = currentLabel;
      el.runModeCurrentBtn.classList.toggle('active', !state.allModes);
      el.runModeCurrentBtn.setAttribute('aria-pressed', String(!state.allModes));
    }
    if (el.runModeAllBtn) {
      el.runModeAllBtn.classList.toggle('active', state.allModes);
      el.runModeAllBtn.setAttribute('aria-pressed', String(state.allModes));
    }
    if (el.runModeToggle) {
      el.runModeToggle.setAttribute('data-all-modes', String(state.allModes));
    }
  }

  function renderCodexSourceBadge(source) {
    return `<span class="chip-tag tint-muted source-badge">${CODEX_SOURCE_LABELS[source]}</span>`;
  }

  function renderRunSidebarCard(r, withSession = false) {
    const selected = String(r.id) === String(state.selectedRunId);
    const status = String(r.status || 'unknown').toLowerCase();
    const updated = formatRelativeTimeShort(r.updated_at || r.created_at);
    const rm = resolveRunModels(r);
    const runModelHtml = rm.primaryModel
      ? renderModelBadge(rm.primaryModel, rm.primaryEffort, {
          source: rm.primarySource,
          provider: r.codex_model_provider,
          threadId: r.session_id,
          switched: rm.switched,
          compact: true,
          extraTitle: rm.switched ? `会话已切换为 ${formatModelText(rm.liveModel, rm.liveEffort)}` : undefined,
        })
      : '';
    const title = `
        <div class="run-sidebar-item-top">
          <span class="run-sidebar-title">${escapeHtml(runTitle(r))}</span>
          ${!withSession && status === 'active' ? '<span class="status-dot dot-ok" aria-hidden="true"></span>' : ''}
        </div>`;
    const metadata = `
        <div class="run-sidebar-meta">
          ${withSession && r.session_seq ? `<span class="mono tabular">#${escapeHtml(r.session_seq)}</span>` : ''}
          ${withSession && r.mode ? `<span class="chip-tag ${getModeTone(r.mode)}">${escapeHtml(MODE_BADGES[r.mode])}</span>` : ''}
          <span class="chip-tag ${getRunStatusTone(status)}">${escapeHtml(labelRunStatus(status))}</span>
          ${runModelHtml}
          <span class="mono tabular">${escapeHtml(updated || shortId(r.id))}</span>
        </div>`;
    return `
      <div class="run-sidebar-card ${selected ? 'is-selected' : ''} ${status === 'active' ? 'is-active-run' : ''}">
        <button type="button" class="run-sidebar-item ${selected ? 'is-selected' : ''}" aria-current="${selected}" data-select-run="${escapeHtml(r.id)}">
          ${withSession ? metadata + title : title + metadata}
          ${withSession && r.trigger_prompt ? `<span class="run-trigger-preview" title="${escapeHtml(r.trigger_prompt)}">触发：${escapeHtml(r.trigger_prompt)}</span>` : ''}
        </button>
        ${status === 'active' ? `<div class="run-sidebar-card-actions"><button type="button" class="btn btn-ghost btn-xs run-closeout-trigger" data-close-run="${escapeHtml(r.id)}" title="归档或标记失败结束该活跃任务">归档/结束</button></div>` : ''}
      </div>
    `;
  }

  function renderCodexSidebar(q, filter) {
    const replace = (html) => replaceSelectorMarkup(
      el.runSidebarList, html, ['data-select-run', 'data-close-run', 'data-select-thread'], el.runSearchInput
    );
    const targetProjects = projectsForSource().filter((p) =>
      state.selectedProjectId === ALL_PROJECTS || String(p.id) === String(state.selectedProjectId));

    if (targetProjects.length === 0) {
      el.sidebarRunsCount.textContent = '0';
      const msg = state.loadState === 'loading' ? '正在加载 Codex 目录…' : state.loadState === 'error' ? '目录未加载' : '暂无此范围和来源的 Codex 项目';
      replace(`<div class="empty-state">${escapeHtml(msg)}</div>`);
      return;
    }

    const mode = state.allModes ? null : PAGE_MODE;
    const folderSvg = '<svg class="codex-project-folder-icon" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path></svg>';
    const pinSvg = '<svg class="codex-pin-icon" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 17v5"></path><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"></path></svg>';

    const visibleProjects = [];
    let totalThreads = 0;

    for (const p of targetProjects) {
      const pName = projectName(p);
      const projectMatches = !q || [pName, p.name, p.root_path, p.project_origin, CODEX_SOURCE_LABELS[p.project_origin]].join(' ').toLowerCase().includes(q);
      const visibleThreads = [];

      for (const thread of p.threads || []) {
        if (!matchesCodexSource(thread)) continue;
        const source = codexThreadSource(thread);
        const modeRuns = mode
          ? (thread.runs || []).filter((r) => r.mode === mode)
          : [...(thread.runs || [])];
        const statusRuns = modeRuns.filter((r) => {
          const st = String(r.status || '').toLowerCase();
          if (filter === 'active') return st === 'active';
          if (filter === 'done') return st !== 'active';
          return true;
        });
        const threadHay = [
          thread.title, thread.session_id, thread.cwd, thread.model, thread.reasoning_effort, source, CODEX_SOURCE_LABELS[source],
        ].join(' ').toLowerCase();
        const threadMatches = !q || projectMatches || threadHay.includes(q);
        const matchedRuns = statusRuns.filter((r) => {
          if (!q || threadMatches) return true;
          const hay = [
            r.title, r.id, r.session_id, labelRunStatus(r.status), thread.title, r.trigger_prompt,
            r.codex_model, r.codex_reasoning_effort, r.trigger_model, r.trigger_reasoning_effort,
          ].join(' ').toLowerCase();
          return hay.includes(q);
        });

        const includeThread = filter === 'all'
          ? (!q || matchedRuns.length > 0 || (threadMatches && modeRuns.length === 0))
          : matchedRuns.length > 0;
        if (!includeThread) continue;

        visibleThreads.push({
          thread,
          runs: matchedRuns,
        });
      }

      const includeProject = filter === 'all'
        ? (!q || visibleThreads.length > 0 || projectMatches)
        : visibleThreads.length > 0;
      if (!includeProject) continue;

      totalThreads += visibleThreads.length;
      visibleProjects.push({ project: p, threads: visibleThreads });
    }

    el.sidebarRunsCount.textContent = String(totalThreads);
    if (visibleProjects.length === 0) {
      replace('<div class="empty-state">没有匹配的 Codex 项目或对话</div>');
      return;
    }

    const renderThread = (p, t) => {
      const sourceBadge = renderCodexSourceBadge(codexThreadSource(t.thread));
      if (t.runs.length === 0) {
        const isSelectedThread = String(state.selectedSessionId) === String(t.thread.session_id) && !state.selectedRunId;
        const badge = t.thread.model
          ? renderModelBadge(t.thread.model, t.thread.reasoning_effort, {
              source: 'live',
              provider: t.thread.model_provider,
              threadId: t.thread.session_id,
              compact: true,
            })
          : '';
        return `
          <button type="button" class="codex-thread-leaf ${isSelectedThread ? 'is-selected' : ''}" aria-current="${isSelectedThread}" data-select-thread="${escapeHtml(t.thread.session_id)}" data-thread-project="${escapeHtml(p.id)}">
            <span class="codex-thread-leaf-main">
              ${t.thread.is_pinned ? pinSvg : ''}
              <span class="codex-thread-leaf-title" title="${escapeHtml(t.thread.title)}">${escapeHtml(t.thread.title)}</span>
              ${sourceBadge}
            </span>
            ${badge ? `<span class="codex-thread-leaf-meta">${badge}</span>` : ''}
          </button>`;
      }

      const ordered = [...t.runs].sort((a, b) => Number(b.session_seq || 0) - Number(a.session_seq || 0) || runUpdatedMs(b) - runUpdatedMs(a));
      const groupKey = `${p.id}:${t.thread.session_id}`;
      const selected = ordered.some((r) => String(r.id) === String(state.selectedRunId)) ||
        String(state.selectedSessionId) === String(t.thread.session_id);
      const active = ordered.some((r) => r.status === 'active');
      const expanded = Boolean(q) || (state.sessionOpenOverrides.get(groupKey) ?? (active || selected));
      const modelRun = ordered.find((r) => r.codex_model) || ordered.find((r) => r.trigger_model) || ordered[0];
      const sessionModel = t.thread.model || modelRun?.codex_model || modelRun?.trigger_model || null;
      const sessionEffort = t.thread.model
        ? t.thread.reasoning_effort
        : (modelRun?.codex_model ? modelRun.codex_reasoning_effort : modelRun?.trigger_reasoning_effort);
      const sessionModelBadge = sessionModel
        ? renderModelBadge(sessionModel, sessionEffort, {
            source: (t.thread.model || modelRun?.codex_model) ? 'live' : 'trigger_snapshot',
            provider: t.thread.model_provider || modelRun?.codex_model_provider,
            threadId: t.thread.session_id,
            compact: true,
          })
        : '';

      return `<details class="selector-disclosure session-group codex-thread-group" data-session-group="${escapeHtml(groupKey)}" ${expanded ? 'open' : ''}>
        <summary>
          <span class="session-group-heading">
            <span class="session-group-title-row">
              ${active ? '<span class="status-dot dot-ok session-pulse" role="img" aria-label="有任务正在运行"></span>' : ''}
              ${t.thread.is_pinned ? pinSvg : ''}
              <span class="session-group-name" title="${escapeHtml(t.thread.title)}">${escapeHtml(t.thread.title)}</span>
              ${sourceBadge}
            </span>
            <span class="session-group-meta-row">
              ${sessionModelBadge}
              <span class="chip-tag tint-muted tabular">${ordered.length} 次</span>
            </span>
          </span>
        </summary>
        ${ordered.map((run) => renderRunSidebarCard(run, true)).join('')}
      </details>`;
    };

    if (state.selectedProjectId !== ALL_PROJECTS && visibleProjects.length === 1) {
      const { project: p, threads } = visibleProjects[0];
      const body = threads.length > 0
        ? threads.map((t) => renderThread(p, t)).join('')
        : '<div class="codex-empty-chats">暂无聊天</div>';
      replace(`<div class="codex-single-project-children">${body}</div>`);
      return;
    }

    replace(visibleProjects.map(({ project: p, threads }) => {
      const isOpen = Boolean(q) || (state.codexProjectOpenOverrides.get(p.id) ?? true);
      const body = threads.length > 0
        ? threads.map((t) => renderThread(p, t)).join('')
        : '<div class="codex-empty-chats">暂无聊天</div>';
      return `<details class="codex-project-group" data-codex-project="${escapeHtml(p.id)}" ${isOpen ? 'open' : ''}>
        <summary class="codex-project-summary">
          ${folderSvg}
          <span class="codex-project-name" title="${escapeHtml(p.root_path)}">${escapeHtml(projectName(p))}</span>
          ${p.project_origin === 'cli' ? renderCodexSourceBadge('cli') : ''}
          ${p.active_run_count > 0 ? `<span class="chip-tag tint-success tabular">${escapeHtml(p.active_run_count)}</span>` : ''}
        </summary>
        <div class="codex-project-children">${body}</div>
      </details>`;
    }).join(''));
  }

  function renderRunSidebar() {
    const q = state.runSearchQuery.trim().toLowerCase();
    const filter = state.runStatusFilter;
    renderRunModeToggle();
    for (const pill of el.runSourceToggle.querySelectorAll('[data-run-source]')) {
      const active = pill.dataset.runSource === state.runSource;
      pill.classList.toggle('active', active);
      pill.setAttribute('aria-pressed', String(active));
    }

    if (state.codexCatalogAvailable) {
      renderCodexSidebar(q, filter);
      return;
    }

    const replace = (html) => replaceSelectorMarkup(el.runSidebarList, html, ['data-select-run', 'data-close-run'], el.runSearchInput);
    if (state.runSource === 'cli') {
      el.sidebarRunsCount.textContent = '0';
      replace('<div class="empty-state">暂无 CLI 对话或任务</div>');
      return;
    }
    el.sidebarRunsCount.textContent = String(state.runs.length);

    if (state.runs.length === 0) {
      const msg = state.loadState === 'loading' ? '正在加载任务…' : state.loadState === 'error' ? '任务未加载' : `当前项目暂无 ${MODE_NAMES[PAGE_MODE] || ''} 任务`;
      replace(`<div class="empty-state">${escapeHtml(msg)}</div>`);
      return;
    }

    const filtered = state.runs.filter((r) => {
      const status = String(r.status || '').toLowerCase();
      if (filter === 'active' && status !== 'active') return false;
      if (filter === 'done' && status === 'active') return false;
      if (q) {
        const hay = [
          r.title, r.id, r.session_id, labelRunStatus(r.status), sessionName(r), r.trigger_prompt,
          r.codex_model, r.codex_reasoning_effort, r.trigger_model, r.trigger_reasoning_effort,
        ].join(' ').toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (filtered.length === 0) {
      replace('<div class="empty-state">没有匹配的对话或任务</div>');
      return;
    }

    if (state.runs.some((r) => Object.hasOwn(r, 'session_id'))) {
      const sessions = new Map();
      for (const run of filtered) {
        const projectId = canonicalRunProject(run);
        const id = state.selectedProjectId === ALL_PROJECTS ? `${projectId}:${run.session_id || ''}` : run.session_id || '';
        if (!sessions.has(id)) sessions.set(id, { id, projectId, runs: [], active: false, updated: 0 });
        const group = sessions.get(id);
        group.runs.push(run);
        group.active ||= run.status === 'active';
        group.updated = Math.max(group.updated, runUpdatedMs(run));
      }
      const groups = Array.from(sessions.values()).sort((a, b) => Number(b.active) - Number(a.active) || b.updated - a.updated);
      replace(groups.map(({ id, projectId, runs, active }) => {
        const ordered = runs.sort((a, b) => Number(b.session_seq || 0) - Number(a.session_seq || 0) || runUpdatedMs(b) - runUpdatedMs(a));
        const selected = ordered.some((r) => String(r.id) === String(state.selectedRunId));
        const expanded = Boolean(q) || (state.sessionOpenOverrides.get(id) ?? (active || selected));
        const head = ordered.find((r) => r.codex_thread_name) || ordered[0];
        const modelRun = ordered.find((r) => r.codex_model) || ordered.find((r) => r.trigger_model) || head;
        const sessionModel = modelRun?.codex_model || modelRun?.trigger_model || null;
        const sessionEffort = modelRun?.codex_model ? modelRun.codex_reasoning_effort : modelRun?.trigger_reasoning_effort;
        const sessionModelBadge = sessionModel
          ? renderModelBadge(sessionModel, sessionEffort, {
              source: modelRun?.codex_model ? 'live' : 'trigger_snapshot',
              provider: modelRun?.codex_model_provider,
              threadId: modelRun?.session_id,
              compact: true,
            })
          : '';
        const name = head.session_id ? sessionName(head) : '未绑定会话任务';
        const project = state.selectedProjectId === ALL_PROJECTS ? projectName(projectFor(projectId)) || head.codex_project_name : '';
        const title = project ? `${project} · ${name}` : name;
        return `<details class="selector-disclosure session-group" data-session-group="${escapeHtml(id)}" ${expanded ? 'open' : ''}>
          <summary><span class="session-group-heading">
            <span class="session-group-title-row">
              ${active ? '<span class="status-dot dot-ok session-pulse" role="img" aria-label="有任务正在运行"></span>' : ''}
              <span class="session-group-name" title="${escapeHtml(title)}">${escapeHtml(title)}</span>
            </span>
            <span class="session-group-meta-row">
              ${sessionModelBadge}
              <span class="chip-tag tint-muted tabular">${ordered.length} 次</span>
            </span>
          </span></summary>
          ${ordered.map((run) => renderRunSidebarCard(run, true)).join('')}
        </details>`;
      }).join(''));
      return;
    }

    const activeRuns = filtered.filter((r) => r.status === 'active');
    const otherRuns = filtered.filter((r) => r.status !== 'active');
    const groups = [];
    if (activeRuns.length > 0) {
      groups.push(`<div class="run-group"><div class="run-group-label"><span>进行中</span><span class="tabular">${activeRuns.length}</span></div>${activeRuns.map((run) => renderRunSidebarCard(run)).join('')}</div>`);
    }
    if (otherRuns.length > 0) {
      groups.push(`<div class="run-group"><div class="run-group-label"><span>历史任务</span><span class="tabular">${otherRuns.length}</span></div>${otherRuns.map((run) => renderRunSidebarCard(run)).join('')}</div>`);
    }
    replace(groups.join(''));
  }

  function getCommandPaletteEntries() {
    const q = state.cmdPaletteQuery.trim().toLowerCase();
    const items = [];
    const addRun = (r, group, source) => {
      const title = runTitle(r);
      const status = labelRunStatus(r.status);
      const project = projectFor(canonicalRunProject(r));
      const name = projectName(project) || r.codex_project_name;
      const rm = resolveRunModels(r);
      const modelLabel = formatModelText(rm.primaryModel, rm.primaryEffort);
      const liveLabel = rm.switched ? formatModelText(rm.liveModel, rm.liveEffort) : '';
      const terms = [
        title, r.id, r.session_id, status, sessionName(r), r.trigger_prompt,
        name, project?.name, project?.root_path, r.execution_root,
        r.codex_model, r.codex_reasoning_effort, r.trigger_model, r.trigger_reasoning_effort,
        source, CODEX_SOURCE_LABELS[source],
      ];
      if (!terms.join(' ').toLowerCase().includes(q)) return;
      const sub = [
        name,
        r.session_id ? runContextLabel(r) : shortId(r.id),
        MODE_BADGES[r.mode],
        modelLabel,
        liveLabel ? `已切换→${liveLabel}` : '',
      ].filter(Boolean).join(' · ');
      items.push({ kind: 'run', group, id: r.id, title, sub, source, tone: getRunStatusTone(r.status), badge: status, active: String(r.id) === String(state.selectedRunId) });
    };

    if (state.codexCatalogAvailable) {
      const projects = projectsForSource();
      const threads = projects.flatMap((p) => (p.threads || [])
        .filter((thread) => matchesCodexSource(thread))
        .map((thread) => ({ p, thread, source: codexThreadSource(thread) })));
      const activeRuns = threads.flatMap(({ thread, source }) => (thread.runs || [])
        .filter((r) => r.status === 'active')
        .map((r) => ({ r, source })));
      for (const { r, source } of activeRuns.sort((a, b) => runUpdatedMs(b.r) - runUpdatedMs(a.r))) {
        addRun(r, 'active', source);
      }
      if (state.cmdActiveOnly) return items;
      for (const { p, thread, source } of threads) {
        const runs = thread.runs || [];
        for (const r of runs) {
          if (r.status !== 'active') addRun(r, 'sessions', source);
        }
        if (runs.length) continue;
        const pName = projectName(p);
        const terms = [thread.title, thread.session_id, pName, p.root_path, thread.model, thread.reasoning_effort,
          source, CODEX_SOURCE_LABELS[source]];
        if (!terms.join(' ').toLowerCase().includes(q)) continue;
        const modelText = formatModelText(thread.model, thread.reasoning_effort);
        items.push({
          kind: 'thread',
          group: 'sessions',
          id: thread.session_id,
          projectId: p.id,
          title: thread.title,
          sub: [pName, 'Codex 对话', modelText || '暂无编排'].filter(Boolean).join(' · '),
          source,
          tone: 'tint-muted',
          badge: '对话',
          active: String(state.selectedSessionId) === String(thread.session_id) && !state.selectedRunId,
        });
      }
      for (const p of projects) {
        const name = projectName(p);
        const source = p.project_origin || 'desktop';
        const terms = [name, p.name, p.root_path, source, CODEX_SOURCE_LABELS[source]];
        if (!terms.join(' ').toLowerCase().includes(q)) continue;
        items.push({
          kind: 'project',
          group: 'projects',
          id: p.id,
          title: name,
          sub: p.root_path || '',
          source,
          tone: p.is_git ? 'tint-primary' : 'tint-muted',
          badge: p.is_git ? 'Git' : '目录',
          active: String(p.id) === String(state.selectedProjectId),
        });
      }
      return items;
    }

    if (state.runSource === 'cli') return items;
    const entries = new Map();
    const allRuns = [...state.globalSessions.flatMap((session) => session.runs), ...state.runs];
    for (const run of allRuns) entries.set(run.id, run);
    const active = new Map([...state.globalActiveRuns, ...state.runs].map((run) => [run.id, run]).filter(([, run]) => run.status === 'active'));
    for (const r of active.values()) addRun(r, 'active');
    if (!state.cmdActiveOnly) {
      for (const r of entries.values()) if (!active.has(r.id)) addRun(r, 'sessions');
      for (const p of state.projects.filter(isWorkspaceProject)) {
        const name = projectName(p);
        if (`${name} ${p.name || ''} ${p.root_path || ''}`.toLowerCase().includes(q)) {
          items.push({ kind: 'project', group: 'projects', id: p.id, title: name, sub: p.root_path || '', tone: p.is_git ? 'tint-primary' : 'tint-muted', badge: p.is_git ? 'Git' : '目录', active: String(p.id) === String(state.selectedProjectId) });
        }
      }
    }
    return items;
  }

  function renderCommandPalette() {
    const replace = (html) => replaceSelectorMarkup(el.cmdPaletteResults, html, ['data-cmd-kind', 'data-cmd-id'], el.cmdPaletteInput);
    const items = getCommandPaletteEntries();
    const selectedKey = state.cmdPaletteKeys[state.cmdPaletteIndex];
    state.cmdPaletteKeys = items.map((item) => `${item.kind}:${item.id}`);
    if (selectedKey !== undefined) {
      state.cmdPaletteIndex = Math.max(0, state.cmdPaletteKeys.indexOf(selectedKey));
    }
    if (items.length === 0) {
      replace('<div class="empty-state">无匹配的项目或运行任务</div>');
      return;
    }
    if (state.cmdPaletteIndex >= items.length) state.cmdPaletteIndex = 0;
    let idx = 0;
    const renderBtn = (item) => {
      const currentIdx = idx++;
      return `
        <button type="button" class="cmd-item ${currentIdx === state.cmdPaletteIndex ? 'is-active' : ''}" role="option" aria-selected="${currentIdx === state.cmdPaletteIndex ? 'true' : 'false'}" data-cmd-kind="${escapeHtml(item.kind)}" data-cmd-id="${escapeHtml(item.id)}">
          <div class="cmd-item-main">
            <span class="cmd-item-title">${escapeHtml(item.title)}</span>
            <span class="cmd-item-sub mono">${escapeHtml(item.sub)}</span>
          </div>
          ${item.source ? renderCodexSourceBadge(item.source) : ''}
          <span class="chip-tag ${item.tone}">${escapeHtml(item.active ? `${item.badge} · 当前` : item.badge)}</span>
        </button>
      `;
    };
    const groups = {
      active: '正在运行',
      sessions: 'Codex 会话与轮次',
      projects: state.codexCatalogAvailable ? 'Codex 项目' : '切换真实项目',
    };
    replace(Object.entries(groups).map(([key, label]) => {
      const matches = items.filter((item) => item.group === key);
      return matches.length ? `<div><div class="cmd-group-label">${label}</div>${matches.map(renderBtn).join('')}</div>` : '';
    }).join(''));
  }

  function openCommandPalette(activeOnly = false) {
    setProjectPopoverOpen(false);
    state.cmdPaletteOpen = true;
    state.cmdPaletteQuery = '';
    state.cmdPaletteIndex = 0;
    state.cmdPaletteKeys = [];
    state.cmdActiveOnly = activeOnly;
    el.cmdPaletteInput.value = '';
    el.cmdPaletteBackdrop.setAttribute('aria-hidden', 'false');
    el.cmdPaletteBackdrop.classList.remove('hidden');
    renderCommandPalette();
    el.cmdPaletteInput.focus();
  }

  function closeCommandPalette(returnFocus = true) {
    if (!state.cmdPaletteOpen) return;
    state.cmdPaletteOpen = false;
    el.cmdPaletteBackdrop.setAttribute('aria-hidden', 'true');
    el.cmdPaletteBackdrop.classList.add('hidden');
    if (returnFocus) (state.cmdActiveOnly ? el.globalActiveBadge : el.cmdPaletteTrigger).focus();
  }

  async function executeCommandEntry(kind, id) {
    closeCommandPalette(false);
    if (kind === 'project') {
      state.selectedSessionId = null;
      await loadRuns(id || null);
    } else if (kind === 'thread' && id) {
      const found = findCodexThread(id);
      if (found) await selectCodexThread(found.project.id, id);
    } else if (kind === 'run' && id) {
      const pool = state.codexCatalogAvailable
        ? collectCodexRuns(ALL_PROJECTS, null)
        : [...state.runs, ...state.globalActiveRuns, ...state.globalSessions.flatMap((session) => session.runs)];
      const run = pool.find((r) => String(r.id) === String(id));
      if (run?.mode && run.mode !== PAGE_MODE) state.allModes = true;
      if (run?.session_id) state.selectedSessionId = run.session_id;
      if (!run || state.runs.some((r) => String(r.id) === String(id))) await selectRun(id);
      else await loadRuns(state.selectedProjectId === ALL_PROJECTS ? ALL_PROJECTS : canonicalRunProject(run), id, run);
    }
  }

  function renderProjectSelector() {
    const visible = projectsForSource();
    el.projectSelect.disabled = state.projects.length === 0;
    if (state.projects.length === 0) {
      const emptyLabel = state.loadState === 'error' ? '项目未加载' : '暂无已注册项目';
      el.projectSelect.innerHTML = `<option value="">${emptyLabel}</option>`;
      el.projectPathSubtitle.textContent = '未选择项目';
      el.projectPathSubtitle.title = '';
      el.projectSwitcherName.textContent = emptyLabel;
      el.projectSwitcherPath.textContent = '';
      el.projectSwitcherKind.classList.add('hidden');
      el.topbarContextProject.textContent = emptyLabel;
      renderProjectPopover();
      return;
    }

    const allLabel = state.codexCatalogAvailable ? '全部项目（Codex 目录）' : ALL_PROJECTS_LABEL;
    const all = state.selectedProjectId === ALL_PROJECTS;
    const current = projectFor(state.selectedProjectId);
    const currentVisible = visible.includes(current);
    el.projectSelect.innerHTML = (currentVisible || all ? '' : '<option value="" selected>请选择项目</option>') +
      `<option value="${ALL_PROJECTS}" ${all ? 'selected' : ''}>${allLabel}</option>` + visible
      .map((p) => {
        const selected = String(p.id) === String(state.selectedProjectId) ? 'selected' : '';
        const kind = p.is_git ? 'Git' : '目录';
        const label = `${projectName(p)} [${kind}]`;
        return `<option value="${escapeHtml(p.id)}" ${selected} title="${escapeHtml(p.root_path)}">${escapeHtml(label)}</option>`;
      })
      .join('');

    el.projectPathSubtitle.textContent = all ? allLabel : current ? current.root_path : '未选择项目';
    el.projectPathSubtitle.title = current ? current.root_path : '';
    const displayName = all ? allLabel : current ? projectName(current) : '请选择项目';
    el.projectSwitcherName.textContent = displayName;
    el.projectSwitcherPath.textContent = current ? current.root_path : '';
    el.topbarContextProject.textContent = displayName;
    if (current) {
      el.projectSwitcherKind.textContent = current.is_git ? 'Git' : '目录';
      el.projectSwitcherKind.className = `chip-tag ${current.is_git ? 'tint-primary' : 'tint-muted'}`;
    } else {
      el.projectSwitcherKind.classList.add('hidden');
    }
    renderProjectPopover();
  }

  function renderRunSelector() {
    el.runSelect.disabled = state.runs.length === 0;
    if (state.runs.length === 0) {
      const foundThread = state.codexCatalogAvailable && state.selectedSessionId
        ? findCodexThread(state.selectedSessionId)
        : null;
      const label = state.loadState === 'loading'
        ? '正在加载任务…'
        : state.loadState === 'error'
          ? '任务未加载'
          : foundThread
            ? foundThread.thread.title
            : `该项目暂无 ${MODE_NAMES[PAGE_MODE]} 任务`;
      el.runSelect.innerHTML = `<option value="">${escapeHtml(label)}</option>`;
      el.topbarContextRun.textContent = label;
      renderRunSidebar();
      return;
    }

    el.runSelect.innerHTML = state.runs
      .map((r) => {
        const selected = String(r.id) === String(state.selectedRunId) ? 'selected' : '';
        const statusLabel = labelRunStatus(r.status);
        const title = r.title || `任务 ${shortId(r.id)}`;
        return `<option value="${escapeHtml(r.id)}" ${selected}>[${escapeHtml(statusLabel)}] ${escapeHtml(title)}</option>`;
      })
      .join('');

    const currentRun = state.runs.find((r) => String(r.id) === String(state.selectedRunId));
    el.topbarContextRun.textContent = currentRun ? runContextLabel(currentRun) : '选择任务';
    renderRunSidebar();
  }

  function renderProjectWriteRisk() {
    const warning = document.getElementById('projectWriteRisk');
    const project = projectFor(state.selectedProjectId);
    const id = project?.canonical_project_id || project?.id ||
      (state.run ? canonicalRunProject(state.run) : state.selectedProjectId);
    const risky = state.riskyProjectIds.has(id) ||
      (state.selectedProjectId === ALL_PROJECTS && state.riskyProjectIds.size > 0) ||
      state.run?.concurrent_local_write_risk;
    warning.textContent = risky ? '并发写冲突风险' : '';
    warning.classList.toggle('hidden', !risky);
  }

  function collectKnownActiveRuns() {
    const byId = new Map();
    const sources = [
      ...(Array.isArray(state.globalActiveRuns) ? state.globalActiveRuns : []),
      ...(Array.isArray(state.runs) ? state.runs : []),
      ...(state.codexCatalogAvailable ? collectCodexRuns(ALL_PROJECTS, null) : []),
      ...(state.run ? [state.run] : []),
    ];
    for (const run of sources) {
      if (!run || !run.id) continue;
      if (String(run.status || '').toLowerCase() !== 'active') continue;
      const key = String(run.id);
      const prev = byId.get(key);
      byId.set(key, prev ? { ...prev, ...run } : run);
    }
    return Array.from(byId.values());
  }

  function findKnownRunById(runId) {
    if (!runId) return null;
    const key = String(runId);
    if (state.run && String(state.run.id) === key) return state.run;
    const pools = [
      ...(Array.isArray(state.runs) ? state.runs : []),
      ...(Array.isArray(state.globalActiveRuns) ? state.globalActiveRuns : []),
      ...(Array.isArray(state.globalSessions) ? state.globalSessions.flatMap((s) => s.runs || []) : []),
      ...(state.codexCatalogAvailable ? collectCodexRuns(ALL_PROJECTS, null) : []),
    ];
    return pools.find((r) => r && String(r.id) === key) || null;
  }

  function renderRunAlertsBanner() {
    if (!el.runAlertsBanner) return;
    const alerts = [];
    const activeRuns = collectKnownActiveRuns();
    const bySession = new Map();
    for (const run of activeRuns) {
      if (!run.session_id) continue;
      const sid = String(run.session_id);
      if (!bySession.has(sid)) bySession.set(sid, []);
      bySession.get(sid).push(run);
    }

    const currentSid = state.run?.session_id ? String(state.run.session_id) : null;
    const multiSessions = Array.from(bySession.entries())
      .filter(([, runs]) => runs.length >= 2)
      .sort(([sidA], [sidB]) => Number(sidB === currentSid) - Number(sidA === currentSid));

    for (const [sid, runs] of multiSessions) {
      const ordered = [...runs].sort(
        (a, b) => Number(b.session_seq || 0) - Number(a.session_seq || 0) || runUpdatedMs(b) - runUpdatedMs(a)
      );
      const head = ordered[0];
      const label = sessionName(head) || shortId(sid);
      const runChips = ordered.map((r) => {
        const seqLabel = r.session_seq ? `#${r.session_seq} ` : '';
        const isCurrent = String(r.id) === String(state.selectedRunId);
        return `
          <span class="run-alert-actions">
            <button type="button" class="btn btn-ghost btn-xs" data-select-run="${escapeHtml(r.id)}" title="${escapeHtml(runTitle(r))}">
              ${escapeHtml(seqLabel + runTitle(r))}${isCurrent ? '（当前）' : ''}
            </button>
            <button type="button" class="btn btn-warning btn-xs" data-close-run="${escapeHtml(r.id)}" title="归档或结束该活跃任务">
              归档/结束
            </button>
          </span>
        `;
      }).join('');
      alerts.push(`
        <div class="run-alert-item is-danger" data-alert-kind="multi-active-session" data-session-id="${escapeHtml(sid)}">
          <div class="run-alert-main">
            <span class="run-alert-title">同会话多活跃任务告警：会话「${escapeHtml(label)}」同时存在 ${ordered.length} 个进行中任务</span>
            <span>建议核对旧任务进度并归档/结束不再推进的运行，避免主会话路由或交接混淆。</span>
            <div class="run-alert-runs">${runChips}</div>
          </div>
        </div>
      `);
    }

    const currentRun = state.run;
    if (
      currentRun &&
      String(currentRun.status || '').toLowerCase() === 'active' &&
      state.loadState === 'ready' &&
      Number(currentRun.workflow_version) !== 0 &&
      state.workflow &&
      Array.isArray(state.workflow.steps) &&
      state.workflow.steps.length === 0
    ) {
      const createdMs = parseTimestampMs(currentRun.created_at ?? currentRun.updated_at);
      const ageSec = createdMs !== null ? Math.max(0, Math.floor((Date.now() - createdMs) / 1000)) : 0;
      if (ageSec >= EMPTY_ACTIVE_RUN_WARN_SEC) {
        alerts.push(`
          <div class="run-alert-item" data-alert-kind="empty-active-run" data-run-id="${escapeHtml(currentRun.id)}">
            <div class="run-alert-main">
              <span class="run-alert-title">长期无步骤空任务提醒</span>
              <span>当前活跃任务「${escapeHtml(runTitle(currentRun))}」已持续 ${escapeHtml(formatStageSeconds(ageSec))} 且尚未创建任何工作流步骤。若任务已废弃或无需推进，建议立即归档结束。</span>
            </div>
            <div class="run-alert-actions">
              <button type="button" class="btn btn-warning btn-xs" data-close-run="${escapeHtml(currentRun.id)}">归档 / 结束此任务</button>
            </div>
          </div>
        `);
      }
    }

    if (alerts.length > 0) {
      el.runAlertsBanner.innerHTML = alerts.join('');
      el.runAlertsBanner.classList.remove('hidden');
    } else {
      el.runAlertsBanner.innerHTML = '';
      el.runAlertsBanner.classList.add('hidden');
    }
  }

  function updateTopRunControls() {
    renderProjectWriteRisk();
    renderRunAlertsBanner();
    const run = state.run || state.runs.find((r) => String(r.id) === String(state.selectedRunId));
    const effectiveMode = String(run?.mode || PAGE_MODE || '').toLowerCase();
    if (effectiveMode && el.dashboardShell?.setAttribute) {
      el.dashboardShell.setAttribute('data-mode', effectiveMode);
    }
    el.contextStatus.textContent = state.loadState === 'error' ? `加载失败：${state.loadError}。可切换项目或入口，也可点击「立即同步」重试。` : state.loadState === 'loading' ? '正在加载所选任务…' : '';
    el.contextStatus.classList.toggle('hidden', !el.contextStatus.textContent);
    el.contextStatus.classList.toggle('is-error', state.loadState === 'error');
    if (el.runArchiveBtn) {
      const canClose = Boolean(run && String(run.status || '').toLowerCase() === 'active');
      el.runArchiveBtn.classList.toggle('hidden', !canClose);
      el.runArchiveBtn.disabled = !canClose || state.runStatusSubmitting;
      if (canClose) {
        el.runArchiveBtn.setAttribute('data-close-run', String(run.id));
      } else {
        el.runArchiveBtn.removeAttribute('data-close-run');
      }
    }
    if (!run) {
      const foundThread = state.codexCatalogAvailable && state.selectedSessionId
        ? findCodexThread(state.selectedSessionId)
        : null;
      el.modeBadge.className = 'run-pill-mode badge-mode-none';
      el.modeBadge.textContent = '—';
      el.runStatusBadge.className = 'run-pill-status';
      el.runStatusBadge.textContent = '—';
      if (el.runModelBadge) {
        if (foundThread?.thread.model) {
          el.runModelBadge.className = 'chip-tag model-badge';
          el.runModelBadge.classList?.remove('hidden');
          el.runModelBadge.classList?.remove('model-badge-mismatch');
          el.runModelBadge.innerHTML = `${escapeHtml(foundThread.thread.model)}${foundThread.thread.reasoning_effort ? `<span class="model-badge-effort">· ${escapeHtml(foundThread.thread.reasoning_effort)}</span>` : ''}`;
          el.runModelBadge.title = [
            `模型：${foundThread.thread.model}`,
            foundThread.thread.reasoning_effort ? `推理强度：${foundThread.thread.reasoning_effort}` : '',
            '来源：Codex 实时',
          ].filter(Boolean).join(' · ');
        } else {
          el.runModelBadge.className = 'chip-tag model-badge hidden';
          el.runModelBadge.classList?.add('hidden');
          el.runModelBadge.classList?.remove('model-badge-mismatch');
          el.runModelBadge.innerHTML = '';
          el.runModelBadge.title = '当前任务使用的模型与推理强度';
        }
      }
      if (foundThread) {
        el.runTitleHeading.textContent = foundThread.thread.title;
        el.runTitleHeading.title = foundThread.thread.title;
        el.projectPathSubtitle.textContent = foundThread.project.root_path || projectName(foundThread.project);
        el.projectPathSubtitle.title = foundThread.project.root_path || '';
        el.topbarContextProject.textContent = projectName(foundThread.project);
        el.topbarContextRun.textContent = foundThread.thread.title;
      } else {
        el.runTitleHeading.textContent = '未选择运行任务';
        el.runTitleHeading.title = '';
      }
      el.exportMenuBtn.disabled = true;
      el.exportMdBtn.disabled = true;
      el.exportJsonBtn.disabled = true;
      el.humanSendBtn.disabled = true;
      closeExportMenu();
      return;
    }

    const mode = String(run.mode || 'unknown').toLowerCase();
    const status = String(run.status || 'unknown').toLowerCase();
    el.modeBadge.className = `run-pill-mode mode-${escapeHtml(mode)}`;
    el.modeBadge.textContent = labelMode(mode);

    el.runStatusBadge.className = `run-pill-status status-${escapeHtml(status)}`;
    el.runStatusBadge.textContent = labelRunStatus(status);

    if (el.runModelBadge) {
      const rm = resolveRunModels(run);
      if (rm.primaryModel) {
        el.runModelBadge.className = `chip-tag model-badge${rm.switched ? ' model-badge-mismatch' : ''}`;
        el.runModelBadge.classList?.remove('hidden');
        el.runModelBadge.classList?.toggle('model-badge-mismatch', Boolean(rm.switched));
        el.runModelBadge.innerHTML = `${escapeHtml(rm.primaryModel)}${rm.primaryEffort ? `<span class="model-badge-effort">· ${escapeHtml(rm.primaryEffort)}</span>` : ''}${rm.switched ? '<span class="model-badge-switch-flag" title="会话中模型已切换">⇄</span>' : ''}`;
        const titleParts = [
          `模型：${rm.primaryModel}`,
          rm.primaryEffort ? `推理强度：${rm.primaryEffort}` : '',
          run.codex_model_provider ? `Provider：${run.codex_model_provider}` : '',
          `来源：${modelSourceLabel(rm.primarySource)}`,
          rm.switched ? `当前会话已切换为 ${formatModelText(rm.liveModel, rm.liveEffort)}` : '',
        ].filter(Boolean);
        el.runModelBadge.title = titleParts.join(' · ');
      } else {
        el.runModelBadge.className = 'chip-tag model-badge hidden';
        el.runModelBadge.classList?.add('hidden');
        el.runModelBadge.classList?.remove('model-badge-mismatch');
        el.runModelBadge.innerHTML = '';
        el.runModelBadge.title = '当前任务使用的模型与推理强度';
      }
    }

    const title = runTitle(run);
    el.runTitleHeading.textContent = title;
    el.runTitleHeading.title = `${title} (${run.id})`;
    el.topbarContextRun.textContent = runContextLabel(run);
    if (run.session_id || state.selectedProjectId === ALL_PROJECTS) {
      el.topbarContextProject.textContent = projectName(projectFor(canonicalRunProject(run))) ||
        run.codex_project_name || el.projectSwitcherName.textContent;
    }

    const ready = state.loadState === 'ready';
    el.exportMenuBtn.disabled = !ready;
    el.exportMdBtn.disabled = !ready;
    el.exportJsonBtn.disabled = !ready;
    el.humanSendBtn.disabled = !ready || state.sending;
  }

  function renderTabCounts() {
    el.tabBoardCount.textContent = String(state.messages.length);
    el.tabMembersCount.textContent = String(state.workers.length);
  }

  function switchTab(tabName) {
    if (!el.tabPanels[tabName]) return;
    state.activeTab = tabName;
    for (const btn of el.tabButtons) {
      const isActive = btn.getAttribute('data-tab') === tabName;
      btn.classList.toggle('active', isActive);
      btn.setAttribute('aria-selected', isActive ? 'true' : 'false');
      btn.setAttribute('tabindex', isActive ? '0' : '-1');
    }
    for (const [key, panel] of Object.entries(el.tabPanels)) {
      panel.classList.toggle('hidden', key !== tabName);
    }

    if (tabName !== 'graph') stopGraphReplay();
    if (tabName === 'board' && state.autoScroll) {
      scrollFeedToBottom();
    } else if (tabName === 'members') {
      renderWorkers();
    } else if (tabName === 'graph') {
      renderGraph();
    }
    el.tabButtons.find((btn) => btn.getAttribute('data-tab') === tabName)?.focus();
  }

  function syncInspectorMode() {
    const modal = state.inspectorOpen && window.innerWidth <= 1080;
    for (const background of el.inspectorBackground) background.inert = modal;
    if (modal) {
      el.inspectorDrawer.setAttribute('role', 'dialog');
      el.inspectorDrawer.setAttribute('aria-modal', 'true');
      if (!el.inspectorDrawer.contains(document.activeElement)) el.inspectorTitle.focus();
    } else {
      el.inspectorDrawer.setAttribute('role', 'complementary');
      el.inspectorDrawer.removeAttribute('aria-modal');
    }
    el.drawerBackdrop.classList.toggle('hidden', !modal);
  }

  function setInspectorOpen(open) {
    const wasOpen = state.inspectorOpen;
    if (open && !wasOpen) {
      const trigger = document.activeElement;
      state.inspectorReturnFocus = { trigger, workerId: trigger?.closest('[data-worker-id]')?.getAttribute('data-worker-id') };
    }
    state.inspectorOpen = Boolean(open);
    el.inspectorDrawer.classList.toggle('hidden', !state.inspectorOpen);
    el.toggleInspectorBtn.classList.toggle('active', state.inspectorOpen);
    el.toggleInspectorBtn.setAttribute('aria-expanded', state.inspectorOpen ? 'true' : 'false');
    syncInspectorMode();
    if (open && !wasOpen) el.inspectorTitle.focus();
    if (!open && wasOpen) {
      const { trigger, workerId } = state.inspectorReturnFocus;
      let target = trigger?.isConnected ? trigger : workerId ? el.workersList.querySelector(`[data-worker-id="${CSS.escape(workerId)}"]`) : null;
      if (!target || target.closest('.hidden')) target = el.toggleInspectorBtn;
      target.focus();
      state.inspectorReturnFocus = null;
    }
  }

  // ---------- 页签 2：任务包、文件所有权矩阵与成员列表 ----------

  function lookupOwnerRoleLabel(ownerName) {
    const clean = normalizeHandle(ownerName);
    const lower = clean.toLowerCase();
    if (!clean) return '—';
    if (lower === 'shared') return '共享范围';
    if (lower === 'unassigned') return '未分配';
    const worker = state.workers.find((w) => w.name && w.name.toLowerCase() === lower);
    if (worker && worker.role) return labelRole(worker.role);
    return '职责未知';
  }

  function renderTaskPacket() {
    const tp = state.taskPacket;
    if (!tp) {
      el.taskPacketHeading.textContent = '任务包';
      el.taskPacketMeta.innerHTML = '';
      el.taskPacketCriteriaCount.textContent = '';
      el.taskPacketBody.innerHTML = '<div class="empty-state">当前运行任务尚未冻结任务包，选择已有任务包或等待主协调者下发。</div>';
      return;
    }

    const version = tp.version ? `v${tp.version}` : 'v1';
    const status = String(tp.status || 'active').toLowerCase();
    const statusTone = status === 'active' ? 'tint-success' : 'tint-muted';

    el.taskPacketHeading.textContent = tp.title ? `任务包 · ${tp.title}` : '任务包';
    el.taskPacketMeta.innerHTML = `
      <span class="pill-badge tint-muted mono">${escapeHtml(version)}</span>
      <span class="pill-badge ${statusTone}">${escapeHtml(labelTaskPacketStatus(status))}</span>
    `;

    const ownershipRaw = tp.file_ownership !== undefined ? tp.file_ownership : tp.file_ownership_json;
    const ownership = safeJsonParse(ownershipRaw, null);
    const criteriaRaw = tp.acceptance_criteria !== undefined ? tp.acceptance_criteria : tp.acceptance_criteria_json;
    const criteria = safeJsonParse(criteriaRaw, []);

    const criteriaLen = Array.isArray(criteria) ? criteria.length : (criteria ? 1 : 0);
    el.taskPacketCriteriaCount.textContent = criteriaLen > 0 ? `验收标准 ${criteriaLen} 项` : '';

    const ownershipHtml = renderFileOwnershipMatrix(ownership);
    const criteriaHtml = renderAcceptanceCriteria(criteria);

    el.taskPacketBody.innerHTML = `
      <div class="tp-two-col">
        <div>
          <div class="tp-field-label">核心目标</div>
          <p class="tp-goal-text">${escapeHtml(tp.goal || '（暂未填写核心目标）')}</p>
        </div>
        <div>
          <div class="tp-field-label">验收标准</div>
          ${criteriaHtml}
        </div>
      </div>
      <div>
        <div class="tp-field-label">文件所有权矩阵</div>
        ${ownershipHtml}
      </div>
    `;
  }

  function renderFileOwnershipMatrix(ownership) {
    if (!ownership) {
      return '<div class="muted-caption">暂未登记文件所有权矩阵。</div>';
    }

    if (typeof ownership === 'string') {
      return `<p class="tp-goal-text">${escapeHtml(ownership)}</p>`;
    }

    const rows = [];
    if (Array.isArray(ownership)) {
      for (const item of ownership) {
        if (typeof item === 'string') {
          rows.push({ owner: 'shared', roleLabel: '共享范围', files: [item] });
        } else if (item && typeof item === 'object') {
          const owner = item.owner || item.worker || item.agent || item.role || 'unassigned';
          const roleLabel = item.role && item.role !== owner ? labelRole(item.role) : lookupOwnerRoleLabel(owner);
          const filesVal = item.files || item.paths || item.patterns || (item.path ? [item.path] : []);
          const files = Array.isArray(filesVal) ? filesVal : [filesVal];
          rows.push({ owner, roleLabel, files });
        }
      }
    } else if (typeof ownership === 'object') {
      for (const [key, val] of Object.entries(ownership)) {
        if (val && typeof val === 'object' && !Array.isArray(val)) {
          const filesVal = val.files || val.paths || val.patterns || (val.path ? [val.path] : []);
          const files = Array.isArray(filesVal) ? filesVal : [filesVal];
          const roleLabel = val.role ? labelRole(val.role) : lookupOwnerRoleLabel(key);
          rows.push({ owner: key, roleLabel, files });
        } else {
          const files = Array.isArray(val) ? val : [val];
          rows.push({ owner: key, roleLabel: lookupOwnerRoleLabel(key), files });
        }
      }
    }

    if (rows.length === 0) {
      return '<div class="muted-caption">文件所有权矩阵为空。</div>';
    }

    return `
      <div class="ownership-table-wrap">
        <table class="ownership-table">
          <thead>
            <tr>
              <th class="ownership-col-member">成员</th>
              <th class="ownership-col-role">职责</th>
              <th>独占路径范围</th>
            </tr>
          </thead>
          <tbody>
            ${rows
              .map((r) => {
                const cleanOwner = normalizeHandle(r.owner);
                const ownerDisplay = cleanOwner && !['shared', 'unassigned'].includes(cleanOwner.toLowerCase())
                  ? `@${cleanOwner}`
                  : (cleanOwner.toLowerCase() === 'shared' ? '共享' : '未分配');
                return `
                  <tr>
                    <td class="ownership-col-member mono">${escapeHtml(ownerDisplay)}</td>
                    <td class="ownership-col-role">${escapeHtml(r.roleLabel)}</td>
                    <td>
                      <div class="ownership-paths">
                        ${r.files
                          .map((f) => `<span class="path-chip">${escapeHtml(typeof f === 'object' ? JSON.stringify(f) : f)}</span>`)
                          .join('')}
                      </div>
                    </td>
                  </tr>
                `;
              })
              .join('')}
          </tbody>
        </table>
      </div>
    `;
  }

  function renderAcceptanceCriteria(criteria) {
    if (!criteria || (Array.isArray(criteria) && criteria.length === 0)) {
      return '<div class="muted-caption">暂未设置验收标准。</div>';
    }
    if (typeof criteria === 'string') {
      return `<p class="tp-goal-text">${escapeHtml(criteria)}</p>`;
    }
    if (!Array.isArray(criteria)) {
      return `<pre class="code-block">${escapeHtml(JSON.stringify(criteria, null, 2))}</pre>`;
    }

    return `
      <ul class="criteria-list">
        ${criteria
          .map((item) => {
            if (typeof item === 'string') {
              return `<li class="criteria-item"><span class="criteria-mark">✓</span><span>${escapeHtml(item)}</span></li>`;
            }
            if (item && typeof item === 'object') {
              const passed = Boolean(item.done || item.passed);
              const text = item.criterion || item.description || item.text || item.title || JSON.stringify(item);
              return `<li class="criteria-item"><span class="criteria-mark ${passed ? '' : 'criteria-mark-pending'}">${passed ? '✓' : '○'}</span><span>${escapeHtml(text)}</span></li>`;
            }
            return `<li class="criteria-item"><span class="criteria-mark">○</span><span>${escapeHtml(String(item))}</span></li>`;
          })
          .join('')}
      </ul>
    `;
  }

  function renderSessionSubagentsSection() {
    if (!state.sessionSubagents.length) return '';
    return `
      <div class="member-group-block unregistered-subagents-wrap">
        <div class="member-group-label tabular">主会话未登记原生子代理 · ${state.sessionSubagents.length}</div>
        ${renderSubagentTree(state.sessionSubagents, false)}
      </div>
    `;
  }

  function renderMemberRow(w) {
    const isSelected = String(w.id) === String(state.selectedWorkerId);
    const stalled = isWorkerStalled(w);
    const ws = getWorkerWorkspace(w);
    const port = w.assigned_port ?? ws?.assigned_port ?? null;
    const ageSec = getHeartbeatAgeSec(w.last_heartbeat_at);
    const unmergedCount = getWorkspaceUnmergedCount(ws, w);
    const status = String(w.status || 'unknown').toLowerCase();
    const role = String(w.role || 'unknown').toLowerCase();
    const modelBadge = renderModelBadge(w.model, w.reasoning_effort, {
      source: w.model_source || (w.model ? 'snapshot' : null),
      provider: w.model_provider,
      threadId: w.codex_thread_id,
      compact: true,
    });
    const subTree = Array.isArray(w.subagents) && w.subagents.length > 0
      ? renderSubagentTree(w.subagents, false)
      : '';

    return `
      <div class="member-list-item" role="listitem">
      <button
        type="button"
        class="member-row ${isSelected ? 'selected' : ''} ${stalled ? 'stalled' : ''}"
        data-worker-id="${escapeHtml(w.id)}"
      >
        <div class="member-row-left">
          ${renderRoleBadge(role, true)}
          <div class="member-info">
            <div class="member-top-line">
              <span class="member-name">@${escapeHtml(normalizeHandle(w.name))}</span>
              <span class="member-role">${escapeHtml(labelRole(role))}</span>
              ${modelBadge}
              ${renderMemberStatusPill(status, false)}
              ${stalled ? '<span class="pill-badge tint-danger">心跳超时告警</span>' : ''}
            </div>
            <p class="member-responsibility">${escapeHtml(roleResponsibility(role))}</p>
            <p class="member-task">最近登记工作：${escapeHtml(w.current_task || '尚未记录')}</p>
            ${renderHostObservation(w)}
          </div>
        </div>
        <div class="member-row-right tabular">
          ${port ? `<span class="member-port" title="独立验证端口">:${escapeHtml(port)}</span>` : '<span class="member-port">未分配端口</span>'}
          <span
            class="pill-badge heartbeat-age ${stalled ? 'tint-danger' : 'tint-muted'}"
            data-heartbeat="${escapeHtml(w.last_heartbeat_at || '')}"
            data-threshold="${escapeHtml(w.stall_threshold_sec || 300)}"
            data-status="${escapeHtml(status)}"
            data-alerted="${w.stalled_alerted ? '1' : '0'}"
          >${escapeHtml(formatAge(ageSec))}</span>
          ${
            ws
              ? `<span class="pill-badge ${unmergedCount > 0 ? 'tint-warning' : 'tint-muted'}" title="未合入或待提交变更文件数">${unmergedCount === null ? '尚未检查变更' : unmergedCount > 0 ? `${unmergedCount} 处变更` : '上次检查无变更'}</span>`
              : '<span class="pill-badge tint-muted">无工作区</span>'
          }
          <span class="member-open-cue">检查 →</span>
        </div>
      </button>
      ${subTree}
      </div>
    `;
  }

  // 已结束任务的执行中/待命成员不是活跃成员：单独分组，提示核实后标记已停止。
  function renderLeftoverMembersBlock(workers) {
    return `
      <div class="member-group-block is-leftover">
        <div class="member-group-label tabular">任务已结束 · 登记未收尾 ${workers.length}</div>
        <p class="leftover-note">任务${escapeHtml(labelRunStatus(state.run?.status))}，以下成员仍登记为执行中 / 待命：这只是登记残留，不代表宿主子代理仍在运行。核实宿主已结束后，可在检查器中「标记已停止」——仅更新登记记录，不终止任何宿主进程，工作区文件保留。</p>
        <div class="member-list-card is-leftover" role="list">
          ${workers.map(renderMemberRow).join('')}
        </div>
      </div>
    `;
  }

  function renderWorkers() {
    const focusedWorker = el.workersList.contains(document.activeElement)
      ? document.activeElement.closest('.member-row')?.getAttribute('data-worker-id') : null;
    const workers = state.workers;
    const stalledCount = workers.filter(isWorkerStalled).length;
    const totalHelpers = state.helperSubagents.length + state.sessionSubagents.length;
    el.workersSummaryMeta.innerHTML = `
      <span class="pill-badge tint-muted tabular">共 ${workers.length} 名</span>
      ${totalHelpers > 0 ? `<span class="pill-badge tint-cyan tabular">辅助子代理 ${totalHelpers} 名</span>` : ''}
      ${stalledCount > 0 ? `<span class="pill-badge tint-danger tabular">${stalledCount} 名心跳异常</span>` : ''}
    `;

    if (workers.length === 0) {
      el.workersList.innerHTML = '<div class="empty-state">当前运行任务尚未注册成员。</div>' + renderSessionSubagentsSection();
      if (focusedWorker) el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'members').focus();
      return;
    }

    const activeWorkers = workers.filter((w) => ['waiting', 'working'].includes(String(w.status || 'unknown').toLowerCase()));
    const retiredWorkers = workers.filter((w) => ['stopped', 'killed'].includes(String(w.status || '').toLowerCase()));

    const activeSort = (a, b) => {
      const aStall = isWorkerStalled(a) ? 0 : 1;
      const bStall = isWorkerStalled(b) ? 0 : 1;
      if (aStall !== bStall) return aStall - bStall;
      const aWork = a.status === 'working' ? 0 : 1;
      const bWork = b.status === 'working' ? 0 : 1;
      if (aWork !== bWork) return aWork - bWork;
      return String(a.name || '').localeCompare(String(b.name || ''));
    };

    activeWorkers.sort(activeSort);

    const blocks = [];
    blocks.push(isRunEnded() && activeWorkers.length > 0 ? renderLeftoverMembersBlock(activeWorkers) : `
      <div class="member-group-block">
        <div class="member-group-label tabular">登记为执行中 / 待命 · ${activeWorkers.length}</div>
        <div class="member-list-card" ${activeWorkers.length > 0 ? 'role="list"' : ''}>
          ${
            activeWorkers.length > 0
              ? activeWorkers.map(renderMemberRow).join('')
              : '<div class="empty-state">当前无正在执行或待命的活跃成员。</div>'
          }
        </div>
      </div>
    `);

    if (retiredWorkers.length > 0) {
      blocks.push(`
        <div class="member-group-block">
          <div class="member-group-label tabular">登记为暂停 / 终止 · ${retiredWorkers.length}</div>
          <div class="member-list-card is-retired" role="list">
            ${retiredWorkers.map(renderMemberRow).join('')}
          </div>
        </div>
      `);
    }

    const unknownWorkers = workers.filter((w) => !['waiting', 'working', 'stopped', 'killed'].includes(w.status));
    if (unknownWorkers.length) blocks.push(`<div class="member-group-block"><div class="member-group-label">其他 / 未记录状态</div><div class="member-list-card" role="list">${unknownWorkers.map(renderMemberRow).join('')}</div></div>`);
    if (state.sessionSubagents.length > 0) blocks.push(renderSessionSubagentsSection());
    el.workersList.innerHTML = blocks.join('');
    if (focusedWorker) {
      const row = el.workersList.querySelector(`[data-worker-id="${CSS.escape(focusedWorker)}"]`);
      if (row) row.focus();
      else el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'members').focus();
    }
  }

  function tickHeartbeats() {
    const nodes = el.workersList.querySelectorAll('.heartbeat-age');
    for (const node of nodes) {
      const rawTs = node.getAttribute('data-heartbeat');
      const threshold = Number(node.getAttribute('data-threshold') || 300);
      const status = node.getAttribute('data-status');
      const age = getHeartbeatAgeSec(rawTs);
      node.textContent = formatAge(age);

      const overdue = state.run?.status === 'active' && status === 'working' && age !== null && age > threshold;
      node.classList.toggle('tint-danger', overdue);
      node.classList.toggle('tint-muted', !overdue);
      const row = node.closest('.member-row');
      if (row) {
        row.classList.toggle('stalled', overdue);
      }
    }
  }

  // ---------- 页签 1：消息板 ----------

  function getOrderedChannels() {
    const dynamic = Array.from(state.channels).filter((c) => !BASE_CHANNELS.includes(c));
    dynamic.sort((a, b) => a.localeCompare(b));
    return [...BASE_CHANNELS, ...dynamic];
  }

  function renderChannelTabsOnly() {
    const focusedChannel = el.channelTabs.contains(document.activeElement) ? document.activeElement.getAttribute('data-channel') : null;
    const ordered = getOrderedChannels();
    if (!ordered.includes(state.activeChannel)) {
      state.activeChannel = 'all';
    }

    const counts = new Map();
    counts.set('all', state.messages.length);
    for (const ch of ordered) {
      if (ch !== 'all') counts.set(ch, 0);
    }
    for (const m of state.messages) {
      const ch = normalizeChannel(m.channel);
      counts.set(ch, (counts.get(ch) || 0) + 1);
    }

    el.channelTabs.innerHTML = ordered
      .map((ch) => {
        const active = state.activeChannel === ch;
        const count = counts.get(ch) || 0;
        const displayName = labelChannel(ch);
        const isCustom = !BASE_CHANNELS.includes(ch);
        return `
          <button
            type="button"
            class="ch-pill ${active ? 'active' : ''} ${isCustom ? 'mono' : ''}"
            data-channel="${escapeHtml(ch)}"
            aria-pressed="${active ? 'true' : 'false'}"
          >
            <span>${escapeHtml(displayName)}</span>
            <span class="ch-pill-count tabular">${count}</span>
          </button>
        `;
      })
      .join('');
    if (focusedChannel) {
      const channel = ordered.includes(focusedChannel) ? focusedChannel : state.activeChannel;
      el.channelTabs.querySelector(`[data-channel="${CSS.escape(channel)}"]`).focus();
    }
  }

  function renderChannelControls() {
    renderChannelTabsOnly();

    const currentSendChannel = el.humanChannelSelect.value;
    const writableChannels = [
      'human',
      'main',
      ...Array.from(state.channels).filter((c) => c !== 'human' && c !== 'main').sort(),
    ];
    el.humanChannelSelect.innerHTML =
      writableChannels
        .map((c) => `<option value="${escapeHtml(c)}">频道：${escapeHtml(labelChannel(c))}</option>`)
        .join('') + '<option value="__custom__">+ 自定义频道...</option>';

    if (currentSendChannel && (writableChannels.includes(currentSendChannel) || currentSendChannel === '__custom__')) {
      el.humanChannelSelect.value = currentSendChannel;
    } else {
      el.humanChannelSelect.value = 'human';
    }
  }

  function renderMentionFilterOptions() {
    const names = new Set();
    for (const w of state.workers) {
      if (w.name) names.add(normalizeHandle(w.name));
    }
    for (const m of state.messages) {
      for (const mention of normalizeMentions(m)) {
        names.add(mention);
      }
    }

    const sortedNames = Array.from(names).sort((a, b) => a.localeCompare(b));

    const prevFilter = el.mentionFilterSelect.value || state.mentionFilter;
    el.mentionFilterSelect.innerHTML =
      '<option value="">@提及：全部</option>' +
      sortedNames.map((n) => `<option value="${escapeHtml(n)}">@${escapeHtml(n)}</option>`).join('');
    if (prevFilter && sortedNames.includes(prevFilter)) {
      el.mentionFilterSelect.value = prevFilter;
    }

    const prevHumanTag = el.humanMentionSelect.value;
    el.humanMentionSelect.innerHTML =
      '<option value="">@提醒：可选</option>' +
      '<option value="all">@all（全体）</option>' +
      sortedNames
        .filter((n) => n !== 'all')
        .map((n) => `<option value="${escapeHtml(n)}">@${escapeHtml(n)}</option>`)
        .join('');
    if (prevHumanTag && (prevHumanTag === 'all' || sortedNames.includes(prevHumanTag))) {
      el.humanMentionSelect.value = prevHumanTag;
    }
  }

  function getFilteredMessages() {
    const chFilter = state.activeChannel;
    const mentionFilter = state.mentionFilter.trim().toLowerCase();
    const q = state.searchQuery.trim().toLowerCase();

    return state.messages.filter((msg) => {
      if (chFilter !== 'all' && normalizeChannel(msg.channel) !== chFilter) {
        return false;
      }

      const mentions = normalizeMentions(msg);
      if (mentionFilter) {
        const hasMention =
          mentions.some((m) => m.toLowerCase() === mentionFilter) ||
          String(msg.body_md || '').toLowerCase().includes(`@${mentionFilter}`);
        if (!hasMention) return false;
      }

      if (q) {
        const haystack = [
          `#${msg.seq}`,
          msg.sender,
          msg.sender_role,
          labelRole(msg.sender_role),
          msg.channel,
          labelChannel(msg.channel),
          msg.msg_type,
          labelMsgType(msg.msg_type),
          msg.summary,
          msg.body_md,
          mentions.join(' '),
        ]
          .filter(Boolean)
          .join('\n')
          .toLowerCase();
        if (!haystack.includes(q)) return false;
      }

      return true;
    });
  }

  function isFeedNearBottom() {
    const feed = el.boardFeed;
    return feed.scrollHeight - feed.scrollTop - feed.clientHeight < 64;
  }

  function scrollFeedToBottom() {
    el.boardFeed.scrollTop = el.boardFeed.scrollHeight;
    el.jumpLatestBtn.classList.add('hidden');
  }

  function roleResponsibility(role) {
    // These descriptions follow plugin/agents/*.toml; handles are not roles.
    const descriptions = {
      interviewer: '澄清需求，冻结可验收的标准；不修改代码。',
      investigator: '追踪调用链与故障根因，收集证据；不修改代码。',
      planner: '拆分实现任务，明确文件所有权并编写任务包。',
      coder: '在分配范围内实现代码并编写单元测试。',
      verifier: '独立检查规格与代码质量，运行验证；不修改代码。',
      swarm_worker: '在隔离工作区实现分配任务，通过消息板交付证据。',
      system: '监控运行心跳与异常停滞，发布系统看门狗告警。',
      workflow: '驱动结构化门禁流转与验收回执归档。',
    };
    return descriptions[role] || '职责说明未记录';
  }

  function messageSummary(msg) {
    const text = String(msg.summary || msg.body_md || '').replace(/\s+/g, ' ').trim();
    return text ? (text.length > 160 ? text.slice(0, 160) + '…' : text) : '未填写摘要或正文';
  }

  function labelWorkflowState(value) {
    const labels = {
      planned: '待实施', dispatched: '已分派', implementing: '实施中',
      candidate_review: '候选验收', ready_to_merge: '候选通过，待合入',
      integrating: '合入中', integrated_review: '集成验收', rework: '待原作者返工',
      needs_decision: '待用户决策', reconciliation_required: '需要核对',
      handoff: '等待交接确认', done: '已完成',
    };
    return labels[value] || `未识别阶段：${value}`;
  }

  function renderWorkflowStep(step) {
    const attention = ['needs_decision', 'reconciliation_required', 'rework', 'handoff'].includes(step.state);
    const stateBadge = `<span class="pill-badge ${attention ? 'tint-warning' : step.state === 'done' ? 'tint-success' : 'tint-muted'}">${escapeHtml(labelWorkflowState(step.state))}</span>`;
    return `<li class="workflow-step"><span class="workflow-step-name" title="${escapeHtml(step.step_key)}">${escapeHtml(step.step_key)}</span>${stateBadge}<span class="muted-caption tabular">返工 ${escapeHtml(step.attempt)} / 3</span></li>`;
  }

  function renderProgressStatus() {
    if (![4, 5].includes(state.run.workflow_version)) return '';
    const progress = state.progressStatus;
    const heading = '<div class="overview-section-heading"><h2>当前推进</h2></div>';
    if (progress === null) return `<section class="overview-section">${heading}<p class="muted-caption">推进状态未加载，请同步后查看。</p></section>`;
    const labels = {ready: '有可推进事项', completed: '步骤已完成', inactive: '任务非活动', normal_wait: '正常等待', dependency_wait: '等待前序步骤', user_decision: '等待用户决策', needs_reconciliation: '需要核对', host_unknown: '需要观察宿主状态', no_progress: '无可执行推进'};
    const toneMap = {ready: 'tint-success', completed: 'tint-primary', inactive: 'tint-muted', normal_wait: 'tint-cyan', dependency_wait: 'tint-violet', user_decision: 'tint-warning', needs_reconciliation: 'tint-danger', host_unknown: 'tint-warning', no_progress: 'tint-muted'};
    const label = labels[progress.classification] || `未识别推进状态：${progress.classification}`;
    const tone = toneMap[progress.classification] || 'tint-muted';
    const blockers = progress.blockers.map((item) => `<li>${escapeHtml(item.reason)}</li>`).join('');
    return `<section class="overview-section" aria-label="当前推进与协调待办"><div class="overview-section-heading"><h2>当前推进</h2><span class="pill-badge ${tone}">${escapeHtml(label)}${progress.coordinator_required ? ' · 等待协调者处理' : ''}</span></div><p class="overview-footnote">依据登记事实判断，不代表宿主实时状态；心跳过期只要求观察，不会自动唤醒成员。</p>${blockers ? `<details class="workflow-blockers" data-overview-detail="progress-blockers" ${state.overviewExpanded.has('progress-blockers') ? 'open' : ''}><summary>查看 ${progress.blockers.length} 项阻塞依据</summary><ul>${blockers}</ul></details>` : ''}</section>`;
  }

  function renderResumeContext() {
    if (![4, 5].includes(state.run.workflow_version)) return '';
    const context = state.resumeContext;
    const plan = state.planReadiness;
    const heading = '<div class="overview-section-heading"><h2>计划与交接</h2></div>';
    if (context === null || plan === null) return `<section class="overview-section">${heading}<p class="muted-caption">交接投影未加载，请同步后查看。</p></section>`;
    const handoffs = context.handoffs.map((item) => `<li class="workflow-step"><span class="workflow-step-name" title="${escapeHtml(item.digest)}">${escapeHtml(item.digest)}</span><span class="pill-badge ${item.current ? 'tint-primary' : 'tint-warning'}">${item.current ? (item.acknowledged ? '交接包已确认' : '交接包待确认') : '交接包已过期'}</span><span class="muted-caption">${escapeHtml(item.recipient_agent_id)}</span></li>`).join('');
    const references = [...context.artifact_refs, ...context.verification_refs].map((item) => `<li>${escapeHtml(item.id)}</li>`).join('');
    return `<section class="overview-section" aria-label="计划准备度和交接包">${heading}<div class="workflow-delivery tabular"><span class="metric-chip ${plan.uncovered_criteria.length > 0 ? 'is-warn' : ''}">未覆盖验收项 ${plan.uncovered_criteria.length}</span><span class="metric-chip ${plan.ownership_conflicts.length > 0 ? 'is-danger' : ''}">范围冲突 ${plan.ownership_conflicts.length}</span><span class="metric-chip ${context.unresolved.inbox.length > 0 ? 'is-warn' : ''}">未处置业务消息 ${context.unresolved.inbox.length}</span><span class="metric-chip ${context.unresolved.controls.length > 0 ? 'is-active' : ''}">待处理控制 ${context.unresolved.controls.length}</span><span class="metric-chip ${context.unresolved.native_actions.length > 0 ? 'is-warn' : ''}">未决转交 ${context.unresolved.native_actions.length}</span></div><p class="overview-footnote">准备度提示不阻止创建合法草案；原协调者仍掌握旧子代理生命周期，接手不等于继承原生身份。</p><details class="workflow-more" data-overview-detail="resume-context" ${state.overviewExpanded.has('resume-context') ? 'open' : ''}><summary>交接包、证据引用与不得执行的操作</summary><p class="muted-caption">冻结任务包 ${escapeHtml(context.frozen_packet_id)} · 当前事实摘要 ${escapeHtml(context.facts_digest)}</p>${handoffs ? `<ul class="workflow-steps">${handoffs}</ul>` : '<p class="muted-caption">尚未建立交接包。</p>'}<ul>${plan.uncovered_criteria.map((item) => `<li>未覆盖：${escapeHtml(item)}</li>`).join('')}${plan.ownership_conflicts.map((item) => `<li>范围冲突：${escapeHtml(item.step_id)} / ${escapeHtml(item.other_step_id)} · ${escapeHtml(item.paths.join(' / '))}</li>`).join('')}${references}${context.forbidden_actions.map((item) => `<li>${escapeHtml(item)}</li>`).join('')}</ul></details></section>`;
  }

  function renderLocalReceipts() {
    if (![3, 4, 5].includes(state.run.workflow_version)) return '';
    const artifacts = state.workflow.artifacts.filter((item) => item.evidence_level === 'local_collector_v1');
    const rows = artifacts.slice(0, 3).map((artifact) => {
      const records = state.workflow.verifications.filter((record) => record.artifact_id === artifact.id);
      const evidenceCount = records.reduce((total, record) => total + record.evidence_manifest.length, 0);
      return `<li class="workflow-step"><span class="workflow-step-name" title="${escapeHtml(artifact.id)}">${escapeHtml(artifact.id)}</span><span class="pill-badge tint-cyan">${escapeHtml(artifact.scope)} · ${escapeHtml(artifact.verification_command_count)} 条冻结命令</span><span class="muted-caption">${records.length} 次验收登记 · 登记证据文件 ${evidenceCount}</span></li>`;
    }).join('');
    return `<p class="overview-footnote">本地采集 · local_collector_v1：不是宿主身份认证；冻结清单不表示采集已完成，登记证据也不表示当前有效。门禁使用时重新核对。</p>${artifacts.length ? `<details class="workflow-more" data-overview-detail="local-receipts" ${state.overviewExpanded.has('local-receipts') ? 'open' : ''}><summary>已冻结 ${artifacts.length} 份采集清单（展开查看登记摘要）</summary><ul class="workflow-steps">${rows}</ul>${artifacts.length > 3 ? `<p class="muted-caption">另有 ${artifacts.length - 3} 份清单；概况仅展示前 3 份，不加载原始日志。</p>` : ''}</details>` : '<p class="muted-caption">尚未登记本地采集清单。</p>'}`;
  }

  function renderReviewDimensions() {
    if (![4, 5].includes(state.run.workflow_version)) return '';
    const reviews = state.workflow.steps.flatMap((step) => Object.entries(step.checkpoint?.review_dimensions || {}).map(([id, dimensions]) => ({id, dimensions})));
    const rows = reviews.map(({id, dimensions}) => `<li>${escapeHtml(id)} · 规格检查：${escapeHtml(dimensions.specification)} · 代码正确性：${escapeHtml(dimensions.code)} · 压力与反例：${escapeHtml(dimensions.stress)} · 证据检查：${escapeHtml(dimensions.evidence)}</li>`).join('');
    return `<p class="overview-footnote">分项审查由原验收者记录；项目目标达成仍需最终集成门禁，不等于多角色独立审查。</p>${reviews.length ? `<details class="workflow-more" data-overview-detail="review-dimensions" ${state.overviewExpanded.has('review-dimensions') ? 'open' : ''}><summary>规格、代码、反例与证据检查（${reviews.length} 份）</summary><ul>${rows}</ul></details>` : '<p class="muted-caption">尚未记录分项审查。</p>'}`;
  }

  const STAGE_LABELS = {dispatch: '派发', author: '作者实现', candidate_review: '候选验收', rework: '返工等待', merge: '合入', integrated_review: '集成验收', handoff: '交接', decision: '等待决策'};

  function formatStageSeconds(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    if (total < 60) return `${total}秒`;
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const sec = total % 60;
    if (h > 0) return m > 0 ? `${h}小时${m}分` : `${h}小时`;
    return sec > 0 ? `${m}分${sec}秒` : `${m}分`;
  }

  function renderStageTimings() {
    const timings = state.workflow?.stage_timings;
    if (!timings || !Array.isArray(timings.stage_order)) return '';
    const totals = timings.totals_sec || {};
    const chips = timings.stage_order.filter((stage) => totals[stage] != null).map((stage) => `<span class="metric-chip">${escapeHtml(STAGE_LABELS[stage] || stage)} ${escapeHtml(formatStageSeconds(totals[stage]))}</span>`).join('');
    if (!chips && !timings.steps?.some((step) => step.current_stage || step.done_at != null)) return '<p class="muted-caption">阶段耗时：尚无已结束的阶段。</p>';
    const rows = (timings.steps || []).map((step) => {
      const parts = timings.stage_order.filter((stage) => step.stages_sec?.[stage] != null).map((stage) => `${STAGE_LABELS[stage] || stage} ${formatStageSeconds(step.stages_sec[stage])}`);
      const current = step.current_stage ? ` · 当前：${STAGE_LABELS[step.current_stage] || step.current_stage}（自 ${formatLocalTime(step.current_since)}）` : '';
      return `<li>${escapeHtml(step.step_key)}：${escapeHtml(parts.join(' / ') || '无已结束阶段')}${escapeHtml(current)}${step.done_at != null ? ` · 已完成：${escapeHtml(formatLocalTime(step.done_at))}` : ''}</li>`;
    }).join('');
    return `<p class="overview-footnote">阶段耗时 · 记录跨度 ${escapeHtml(formatStageSeconds(timings.logged_span_sec))}（按流程转换日志统计，仅供定位慢点，不参与门禁）</p><div class="workflow-delivery tabular">${chips}</div><details class="workflow-more" data-overview-detail="stage-timings" ${state.overviewExpanded.has('stage-timings') ? 'open' : ''}><summary>按步骤查看阶段耗时</summary><ul>${rows}</ul></details>`;
  }

  function renderWorkflowSummary() {
    const version = state.run.workflow_version;
    const versionLabel = version === 0 ? '旧流程，未启用结构化门禁' : [1, 2, 3, 4, 5].includes(version) ? `结构化门禁 · v${version}` : '流程版本未记录';
    const heading = `<div class="overview-section-heading"><h2>流程与验收</h2><span class="pill-badge ${[1, 2, 3, 4, 5].includes(version) ? 'tint-primary' : 'tint-muted'}">${versionLabel}</span></div>`;
    if (![1, 2, 3, 4, 5].includes(version)) return `<section class="overview-section workflow-overview">${heading}</section>`;
    if (state.workflow === null) return `<section class="overview-section workflow-overview">${heading}<p class="workflow-warning" role="status">结构化流程数据未加载，请同步后查看门禁状态。</p></section>`;
    const { steps, verifications, blockers } = state.workflow;
    // Keep urgent/current steps ahead of completed history without hiding any step.
    const ordered = [...steps].sort((a, b) => Number(a.state === 'done') - Number(b.state === 'done'));
    const counts = state.inbox?.counts;
    const delivery = counts ? `<div class="workflow-delivery tabular"><span class="metric-chip ${counts.pending > 0 ? 'is-warn' : ''}">待接收 ${escapeHtml(counts.pending)}</span><span class="metric-chip ${counts.accepted > 0 ? 'is-active' : ''}">已接收待处置 ${escapeHtml(counts.accepted)}</span><span class="metric-chip ${counts.completed > 0 ? 'is-ok' : ''}">执行完成回执 ${escapeHtml(counts.completed)}</span><span class="metric-chip ${state.inbox.blocking_count > 0 ? 'is-danger' : ''}">未处置任务 ${escapeHtml(state.inbox.blocking_count)}</span></div>` : '<p class="muted-caption">收件箱摘要未加载。</p>';
    const more = ordered.length > 3 ? `<details class="workflow-more" data-overview-detail="workflow-more" ${state.overviewExpanded.has('workflow-more') ? 'open' : ''}><summary>其余 ${ordered.length - 3} 个步骤</summary><ul class="workflow-steps">${ordered.slice(3).map(renderWorkflowStep).join('')}</ul></details>` : '';
    const blockerLabels = blockers.map((blocker) => {
      const stepKey = steps.find((step) => step.id === blocker.step_id)?.step_key || blocker.step_key || blocker.step_id || '未知步骤';
      return `${stepKey}：${labelWorkflowState(blocker.state)}`;
    });
    const blocking = blockerLabels.length ? `<details class="workflow-blockers" data-overview-detail="workflow-blockers" ${state.overviewExpanded.has('workflow-blockers') ? 'open' : ''}><summary class="workflow-warning">${escapeHtml(blockerLabels[0])}${blockers.length > 1 ? `（共 ${blockers.length} 项阻塞，展开查看）` : '（展开查看）'}</summary><ul>${blockerLabels.map((reason) => `<li>${escapeHtml(reason)}</li>`).join('')}</ul></details>` : '<p class="overview-footnote">流程记录暂无阻塞；最终完成仍由后端核对当前产物与验收证据。</p>';
    return `<section class="overview-section workflow-overview" aria-label="结构化流程与收件状态">${heading}${delivery}<p class="overview-footnote">回执不等于独立验收 · 已记录 ${verifications.length} 次验收，是否有效由当前门禁核对。</p>${renderLocalReceipts()}${renderReviewDimensions()}${renderStageTimings()}${blocking}${ordered.length ? `<ul class="workflow-steps">${ordered.slice(0, 3).map(renderWorkflowStep).join('')}</ul>${more}` : '<p class="muted-caption">尚未建立工作步骤，不能据此认定任务已验收。</p>'}</section>`;
  }

  function hostObservation(worker) {
    if (!worker.agent_id || state.workflow === null) return null;
    const observations = state.workflow.steps.map((step) => step.checkpoint?.native_observation)
      .filter((observation) => observation?.agent_id === worker.agent_id);
    observations.sort((a, b) => parseTimestampMs(b.observed_at) - parseTimestampMs(a.observed_at));
    return observations[0] || null;
  }

  function renderHostObservationContents(worker) {
    const observation = hostObservation(worker);
    if (!observation) return '宿主：未观察';
    const timestamp = parseTimestampMs(observation.observed_at);
    if (timestamp === null || timestamp > Date.now()) return '宿主：观察时间异常';
    const labels = { running: '执行中', active: '执行中', idle: '空闲', completed: '本轮结束', interrupted: '已中断', stopped: '已暂停', killed: '已终止', errored: '错误' };
    const stale = Date.now() - timestamp > 30000;
    const iso = new Date(timestamp).toISOString();
    // 任务结束后旧观察只是历史快照，不能当作宿主仍在执行。
    return `最近观察：${escapeHtml(labels[observation.state] || observation.state)}${stale ? ' · 已过期' : ''}${isRunEnded() ? ' · 任务已结束' : ''}<time datetime="${escapeHtml(iso)}">${escapeHtml(new Date(timestamp).toLocaleString('zh-CN', { hour12: false }))}</time>`;
  }

  function renderHostObservation(worker) {
    const observation = hostObservation(worker);
    return `<span class="host-observation" data-host-worker="${escapeHtml(worker.id)}" data-observed-at="${escapeHtml(observation?.observed_at ?? '')}">${renderHostObservationContents(worker)}</span>`;
  }

  function tickHostObservations() {
    for (const node of document.querySelectorAll('.host-observation')) {
      const worker = state.workers.find((item) => String(item.id) === node.dataset.hostWorker);
      if (worker) node.innerHTML = renderHostObservationContents(worker);
    }
  }

  function renderOverviewMember(w) {
    const modelBadge = renderModelBadge(w.model, w.reasoning_effort, {
      source: w.model_source || (w.model ? 'snapshot' : null),
      provider: w.model_provider,
      threadId: w.codex_thread_id,
      compact: true,
    });
    const subTree = Array.isArray(w.subagents) && w.subagents.length > 0
      ? renderSubagentTree(w.subagents, true)
      : '';
    const btn = `          <button type="button" class="overview-member" data-worker-id="${escapeHtml(w.id)}">
            <span class="overview-member-role">${renderRoleBadge(w.role, false)}<span>${escapeHtml(labelRole(w.role))}<small>@${escapeHtml(w.name)}</small></span></span>
            <span class="overview-member-work"><span>${escapeHtml(roleResponsibility(w.role))}</span><span class="overview-current-task">最近登记工作：${escapeHtml(w.current_task || '尚未记录')}</span></span>
            <span class="overview-member-state">${modelBadge}${renderEffortPlanChip(w)}${renderMemberStatusPill(w.status, isWorkerStalled(w))}${renderHostObservation(w)}</span>
          </button>`;
    return subTree ? `<div class="overview-member-wrap">${btn}${subTree}</div>` : btn;
  }

  function renderReconciliationGuide(projection) {
    const pending = Number(projection?.needs_reconciliation_count || 0);
    if (pending <= 0) return '';
    const runActive = state.run?.status === 'active';
    const steps = [
      '先观察宿主真实状态：spawn_agent 调用 list_agents(path_prefix="/root/<task_name>")，其他动作查看子代理当前状态；派单响应丢失时先用 inbox_get(run_id, sender, message_key) 查回原记录。',
      '把观察结果交给 native_action_update(action="reconcile") 或 native_action_record_call(..., reconcile=True)：看到 /root/<task_name> 就以 outcome="confirmed" 绑定真实 agent_id；只有 list_agents 证明不存在（或宿主同步明确拒绝）才可用 outcome="not_called"|"rejected"、cancel=True 释放后重新派发。',
      '证据不足时保持 unknown，不要重放、换 key 重派或手工改库；对应工作区保持保留。',
    ];
    const tail = runActive
      ? ''
      : '<p class="overview-footnote">此 run 已结束：若原会话已无法观察，保持未决只作记录；它只会阻止作废该收件人的工作区，不影响其他 run。</p>';
    return `<div class="workflow-warning" role="alert"><strong>有 ${escapeHtml(pending)} 项原生动作需要对账</strong>：结果未知的动作已被隔离，不会自动重放。<ol>${steps.map((step) => `<li>${escapeHtml(step)}</li>`).join('')}</ol></div>${tail}`;
  }

  function renderNativeActions() {
    const projection = state.nativeActions;
    const heading = '<h2>原生转交</h2>';
    if (projection === null) return `<section class="overview-section workflow-overview">${heading}<p class="muted-caption">转交投影未加载，请同步后查看。</p></section>`;
    const { counts, next_actions, needs_reconciliation, needs_clarification } = projection;
    const lowerBound = projection.counts_complete ? '' : '≥';
    const rows = [
      ...next_actions.map((item) => ({ item, label: '等待转交' })),
      ...needs_reconciliation.map((item) => ({ item, label: '需核对' })),
      ...needs_clarification.map((item) => ({ item, label: '待澄清' })),
    ];
    const ledger = rows.map(({ item, label }) => {
      const description = item.reason || item.source?.summary || item.action_type || item.status || '';
      const identity = `${item.source_type} · ${item.source_id}${item.action_id ? ` · ${item.action_id}` : ''}${item.seq != null ? ` · #${item.seq}` : ''}`;
      return `<li class="workflow-step"><span class="workflow-step-name" title="${escapeHtml(description)}">${escapeHtml(item.recipient || '收件人待澄清')} · ${escapeHtml(description)}</span><span class="pill-badge ${label === '等待转交' ? 'tint-primary' : 'tint-warning'}">${label}</span><span class="muted-caption">${escapeHtml(identity)}</span></li>`;
    }).join('');
    return `<section class="overview-section workflow-overview" aria-label="原生转交登记与待核对项">
      <div class="overview-section-heading">${heading}</div>
      <div class="workflow-delivery tabular"><span class="metric-chip ${projection.next_actions_count > 0 ? 'is-active' : ''}">等待转交 ${lowerBound}${escapeHtml(projection.next_actions_count)}</span><span class="metric-chip ${counts.confirmed > 0 ? 'is-ok' : ''}">已转交 ${escapeHtml(counts.confirmed)}</span><span class="metric-chip ${projection.needs_reconciliation_count > 0 ? 'is-warn' : ''}">需核对 ${lowerBound}${escapeHtml(projection.needs_reconciliation_count)}</span><span class="metric-chip ${projection.needs_clarification_count > 0 ? 'is-danger' : ''}">待澄清 ${lowerBound}${escapeHtml(projection.needs_clarification_count)}</span></div>
      <p class="overview-footnote">领取中 ${escapeHtml(counts.claimed)} · 调用中 ${escapeHtml(counts.invoking)} · 转交失败 ${escapeHtml(counts.failed)} · 已取消 ${escapeHtml(counts.cancelled)}</p>
      <p class="overview-footnote">转交登记不代表宿主实时状态；已转交不等于业务完成或独立验收。需核对项不会自动重放。</p>
      ${renderReconciliationGuide(projection)}
      <details class="workflow-more" data-overview-detail="native-ledger" ${state.overviewExpanded.has('native-ledger') ? 'open' : ''}><summary>转交账本与待办明细（本次 ${rows.length} 项${projection.native_actions_has_more ? '，有更多记录' : ''}）</summary><p class="muted-caption">每类最多 ${escapeHtml(projection.limit)} 项；${projection.counts_complete ? '待办计数完整。' : '待办计数为当前查询下界，不代表完整总数。'}转交状态计数来自账本。</p>${rows.length ? `<ul class="workflow-steps">${ledger}</ul>` : '<p class="muted-caption">当前没有等待转交、需核对或待澄清项。</p>'}</details>
    </section>`;
  }

  function renderOverviewKpiStrip(run, current, retired, leftover = []) {
    const workflowBlockers = state.workflow?.blockers?.length || 0;
    const progressBlockers = state.progressStatus?.blockers?.length || 0;
    const inboxBlocking = state.inbox?.blocking_count || 0;
    const totalAttention = workflowBlockers + progressBlockers + inboxBlocking;
    const stalledCount = state.workers.filter(isWorkerStalled).length;
    const workingCount = current.filter((w) => w.status === 'working').length;
    const waitingCount = current.filter((w) => w.status === 'waiting').length;
    const verificationsCount = state.workflow?.verifications?.length || 0;
    const stepCount = state.workflow?.steps?.length || 0;
    const doneStepCount = (state.workflow?.steps || []).filter((s) => s.state === 'done').length;

    const attentionCardClass = stalledCount > 0 || totalAttention > 2 ? 'is-danger' : totalAttention > 0 ? 'is-alert' : 'is-healthy';
    return `
      <div class="overview-kpi-strip tabular">
        <div class="kpi-card">
          <div class="kpi-label"><span>运行模式与状态</span><span class="chip-tag ${getModeTone(run.mode)}">${escapeHtml(labelMode(run.mode))}</span></div>
          <div class="kpi-value">${escapeHtml(labelRunStatus(run.status))}</div>
          <div class="kpi-sub">${stepCount > 0 ? `步骤 ${doneStepCount} / ${stepCount} 完成` : ([1, 2, 3, 4, 5].includes(run.workflow_version) ? '尚未建立步骤' : '未启用结构化门禁')}</div>
        </div>
        <div class="kpi-card ${attentionCardClass}">
          <div class="kpi-label"><span>阻塞与待处理</span><span class="chip-tag ${totalAttention > 0 ? 'tint-warning' : 'tint-success'}">${totalAttention > 0 ? '需关注' : '畅通'}</span></div>
          <div class="kpi-value">${totalAttention} 项</div>
          <div class="kpi-sub">门禁阻塞 ${workflowBlockers} · 未处置任务 ${inboxBlocking}</div>
        </div>
        <div class="kpi-card ${stalledCount > 0 ? 'is-danger' : ''}">
          <div class="kpi-label"><span>活跃代理 / 成员</span>${leftover.length > 0 ? `<span class="chip-tag tint-warning">${leftover.length} 名登记未收尾</span>` : `<span class="chip-tag ${stalledCount > 0 ? 'tint-danger' : 'tint-primary'}">${stalledCount > 0 ? `${stalledCount} 停滞` : '心跳正常'}</span>`}</div>
          <div class="kpi-value">${workingCount} 执行 · ${waitingCount} 待命</div>
          <div class="kpi-sub">共 ${state.workers.length} 名登记（已暂停/终止 ${retired.length}${leftover.length > 0 ? ` · 任务已结束、登记未收尾 ${leftover.length}` : ''}）</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label"><span>协作消息与验收</span><span class="chip-tag tint-cyan">实时板</span></div>
          <div class="kpi-value">${state.messages.length} 条动态</div>
          <div class="kpi-sub">已记录验收 ${verificationsCount} 次</div>
        </div>
      </div>`;
  }

  function renderOverview() {
    const focused = el.overviewContent.contains(document.activeElement) ? document.activeElement : null;
    const focusKey = ['id', 'data-action', 'data-view', 'data-open-seq', 'data-worker-id'].find((key) => focused?.getAttribute(key) != null);
    const detail = focused?.tagName === 'SUMMARY' ? focused.closest('[data-overview-detail]') : null;
    const focusSelector = focusKey ? `[${focusKey}="${CSS.escape(focused.getAttribute(focusKey))}"]`
      : detail ? `[data-overview-detail="${CSS.escape(detail.getAttribute('data-overview-detail'))}"] > summary` : null;
    if (state.loadState !== 'ready') {
      let emptyMsg;
      if (state.loadState === 'loading') {
        emptyMsg = '正在加载任务概况…';
      } else if (state.loadState === 'error') {
        emptyMsg = '任务数据未加载，请查看上方错误并重试。';
      } else {
        const foundThread = state.codexCatalogAvailable && state.selectedSessionId
          ? findCodexThread(state.selectedSessionId)
          : null;
        emptyMsg = foundThread
          ? `Codex 对话「${foundThread.thread.title}」在 ${MODE_NAMES[PAGE_MODE] || ''} 下暂无编排任务，可点击左侧「全部模式」或在该对话中发起编排。`
          : `当前项目暂无 ${MODE_NAMES[PAGE_MODE]} 任务，可切换项目或点击「立即同步」。`;
      }
      el.overviewContent.innerHTML = `<div class="empty-state">${escapeHtml(emptyMsg)}</div>`;
      if (focused) el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'overview').focus();
      return;
    }
    const run = state.run;
    const projectRoot = projectFor(canonicalRunProject(run))?.root_path;
    const pathKey = (path) => /^[A-Z]:[\\/]|^\\\\/i.test(path) ? path.replaceAll('\\', '/').toLowerCase() : path;
    const executionRoot = run.execution_root && pathKey(run.execution_root) !== pathKey(projectRoot || '') ? run.execution_root : '';
    const recent = state.messages.slice(-6).reverse();
    const retired = state.workers.filter((w) => ['stopped', 'killed'].includes(w.status));
    // 已结束任务里仍登记为执行中/待命的成员单列为残留，不计入执行/待命。
    const leftover = state.workers.filter(isLeftoverWorker);
    const current = state.workers.filter((w) => !['stopped', 'killed'].includes(w.status) && !leftover.includes(w));
    const rm = resolveRunModels(run);
    const hasSessionOverview = Boolean(
      run.session_id || run.trigger_prompt || executionRoot ||
      rm.primaryModel || rm.liveModel || state.modelSummary.length > 0
    );
    const liveModelHtml = rm.liveModel
      ? renderModelBadge(rm.liveModel, rm.liveEffort, {
          source: 'live',
          provider: run.codex_model_provider,
          threadId: run.session_id,
          switched: rm.switched,
        })
      : (rm.primaryModel ? renderModelBadge(null, null, { showEmpty: true, emptyText: '实时未知' }) : '');
    const triggerModelHtml = (rm.switched || (!rm.liveModel && rm.primaryModel))
      ? ` <strong style="margin-left:8px;">触发时模型</strong> ${renderModelBadge(rm.primaryModel, rm.primaryEffort, {
          source: 'trigger_snapshot',
          threadId: run.session_id,
        })}`
      : '';
    const modelSummaryHtml = state.modelSummary.length > 0
      ? `<div class="session-model-summary" aria-label="模型分布汇总">
          <strong>模型分布</strong>
          ${state.modelSummary.map((entry) => {
            const roles = Array.isArray(entry.roles) && entry.roles.length
              ? `（${entry.roles.map((r) => labelSubagentRole(r)).join(' / ')}）`
              : '';
            return `<span class="metric-chip tabular">${renderModelBadge(entry.model, entry.reasoning_effort, { compact: true })} <span>×${escapeHtml(entry.count)}${escapeHtml(roles)}</span></span>`;
          }).join('')}
        </div>`
      : '';
    const counts = new Map();
    for (const worker of state.workers) {
      const label = isLeftoverWorker(worker) ? '登记未收尾' : labelWorkerStatus(worker.status);
      counts.set(label, (counts.get(label) || 0) + 1);
    }
    el.overviewContent.innerHTML = `
      ${run.concurrent_local_write_risk ? `<p class="banner banner-warning concurrent-write-warning" role="status"><strong>并发写冲突风险</strong> · 同一工作区有 ${escapeHtml(run.concurrent_project_active_count)} 个活跃任务，至少一个任务可能直接写入项目目录。</p>` : ''}
      ${hasSessionOverview ? `<div class="session-overview">
        ${run.session_id ? `<strong>Codex 会话：${escapeHtml(sessionName(run))}</strong>
        <span class="mono" title="${escapeHtml(run.session_id)}">${escapeHtml(run.session_id)}</span>
        ${run.session_seq ? `<span class="chip-tag tint-primary tabular">#${escapeHtml(run.session_seq)}</span>` : ''}` : ''}
        ${rm.liveModel || rm.primaryModel ? `<p class="session-overview-detail"><strong>主对话模型</strong> ${liveModelHtml}${triggerModelHtml}</p>` : ''}
        ${modelSummaryHtml}
        ${run.trigger_prompt ? `<p class="session-overview-detail"><strong>触发原话</strong> ${escapeHtml(run.trigger_prompt)}</p>` : ''}
        ${executionRoot ? `<p class="session-overview-detail"><strong>执行目录</strong> <span class="mono">${escapeHtml(executionRoot)}</span></p>` : ''}
      </div>` : ''}
      ${renderOverviewKpiStrip(run, current, retired, leftover)}
      <section class="overview-section overview-task">
        <h2>任务概况 <span class="pill-badge ${getModeTone(run.mode)}">${escapeHtml(labelMode(run.mode))}</span> <span class="pill-badge ${getRunStatusTone(run.status)}">${escapeHtml(labelRunStatus(run.status))}</span></h2>
        <details class="overview-goal-details" data-overview-detail="goal" ${state.overviewExpanded.has('goal') ? 'open' : ''}>
          <summary><span class="overview-goal-preview">${escapeHtml(state.taskPacket?.goal || '任务包尚未记录核心目标。')}</span><span class="goal-expand-label">展开 / 收起完整目标</span></summary>
          <p class="overview-goal">${escapeHtml(state.taskPacket?.goal || '任务包尚未记录核心目标。')}</p>
        </details>
        <p class="overview-meta">${escapeHtml(labelMode(run.mode))} · ${state.workers.length} 名已登记成员 · ${escapeHtml(Array.from(counts, ([label, n]) => `${n} 名${label}`).join('，') || '尚无成员状态')}</p>
        <p class="overview-footnote">状态与工作内容来自登记记录；不代表代理当前在线或执行进度。</p>
      </section>
      ${renderWorkflowSummary()}
      ${renderProgressStatus()}
      ${renderResumeContext()}
      ${renderNativeActions()}
      <div class="overview-columns">
      <section class="overview-section">
        <div class="overview-section-heading"><h2>成员分工</h2><button type="button" class="btn btn-accent btn-xs" data-view="members">查看任务包与全部成员</button></div>
        <div class="overview-members">${current.length ? current.map(renderOverviewMember).join('') : leftover.length ? '' : '<p class="muted-caption">没有登记为执行中或待命的成员。</p>'}</div>
        ${leftover.length ? `<div class="leftover-members" role="group" aria-label="任务已结束、登记未收尾的成员"><p class="member-group-label tabular">任务已结束 · 登记未收尾 ${leftover.length}</p><p class="leftover-note">这些成员只是登记残留，不代表宿主仍在运行；核实后可在成员检查器中「标记已停止」（仅更新登记）。</p>${leftover.map(renderOverviewMember).join('')}</div>` : ''}
        ${retired.length ? `<details class="retired-members" data-overview-detail="retired" ${state.overviewExpanded.has('retired') ? 'open' : ''}><summary>已暂停 / 终止成员（${retired.length}）</summary>${retired.map(renderOverviewMember).join('')}</details>` : ''}
        ${state.sessionSubagents.length ? `<details class="retired-members unregistered-subagents-wrap" data-overview-detail="session-subagents" ${state.overviewExpanded.has('session-subagents') ? 'open' : ''}><summary>主会话未登记原生子代理（${state.sessionSubagents.length}）</summary>${renderSubagentTree(state.sessionSubagents, true)}</details>` : ''}
      </section>
      <section class="overview-section">
        <div class="overview-section-heading"><h2>最近动态</h2><button type="button" class="btn btn-accent btn-xs" data-view="board">查看全部 ${state.messages.length} 条日志</button></div>
        <p class="overview-footnote">最近 ${recent.length} 条公告，按发布时间倒序。点击查看全文。</p>
        <div class="overview-updates">${recent.length ? recent.map((msg) => `<button type="button" class="overview-update" data-open-seq="${escapeHtml(msg.seq)}"><span>${escapeHtml(messageSummary(msg))}</span><small>${escapeHtml(labelRole(inferSenderRole(msg)))} · @${escapeHtml(msg.sender)} · #${escapeHtml(msg.seq)} · ${escapeHtml(formatLocalTime(msg.created_at))}</small></button>`).join('') : '<p class="muted-caption">尚无协作动态。</p>'}</div>
      </section>
      </div>`;
    if (focused) {
      const target = focusSelector ? el.overviewContent.querySelector(focusSelector) : null;
      let closedDetails = target?.closest('details:not([open])');
      while (closedDetails && closedDetails.querySelector(':scope > summary') === target) {
        closedDetails = closedDetails.parentElement.closest('details:not([open])');
      }
      if (target && !closedDetails && target.getClientRects().length > 0) target.focus();
      else el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'overview').focus();
    }
  }


  function renderBoardFeed(opts = {}) {
    const wasNearBottom = isFeedNearBottom();
    const filtered = getFilteredMessages();

    if (filtered.length !== state.messages.length) {
      el.boardStatsSubtitle.textContent = `显示 ${filtered.length} / ${state.messages.length} 条`;
      el.boardStatsSubtitle.classList.remove('hidden');
    } else {
      el.boardStatsSubtitle.classList.add('hidden');
    }

    const turns = state.sessionTurns.map((turn) => ({ turn, time: parseTimestampMs(turn.created_at) }))
      .filter(({ time }) => time !== null)
      .sort((a, b) => a.time - b.time);
    const renderTurn = ({ turn }, index) => `<div class="board-turn-divider">
      <strong>对话轮次 ${index + 1}</strong>
      <span class="mono" title="${escapeHtml(turn.turn_id)}">${escapeHtml(formatLocalTime(turn.created_at))}</span>
      ${turn.model ? renderModelBadge(turn.model, turn.reasoning_effort, { source: 'trigger_snapshot', compact: true }) : ''}
      ${turn.prompt_preview ? `<span class="board-turn-prompt" title="${escapeHtml(turn.prompt_preview)}">${escapeHtml(turn.prompt_preview)}</span>` : ''}
    </div>`;
    if (filtered.length === 0) {
      el.boardFeed.innerHTML =
        state.messages.length === 0
          ? turns.map(renderTurn).join('') + '<div class="empty-state empty-board">暂无消息，等待运行任务产生协作动态...</div>'
          : '<div class="empty-state empty-board">没有匹配当前频道、@提及或关键词筛选条件的消息。</div>';
      return;
    }

    let nextTurn = 0;
    el.boardFeed.innerHTML = filtered
      .map((msg) => {
        const messageTime = parseTimestampMs(msg.created_at);
        let dividers = '';
        while (messageTime !== null && nextTurn < turns.length && turns[nextTurn].time <= messageTime) {
          dividers += renderTurn(turns[nextTurn], nextTurn);
          nextTurn += 1;
        }
        const msgType = String(msg.msg_type || 'info').toLowerCase();
        const role = inferSenderRole(msg);
        const channel = normalizeChannel(msg.channel);
        const mentions = normalizeMentions(msg);
        const rowClass =
          msgType === 'alert' ? 'msg-alert' : msgType === 'human' || msg.sender === 'human' ? 'msg-human' : '';
        const summaryText = messageSummary(msg);
        const bodyMd = msg.body_md ? String(msg.body_md) : '';
        const expanded = state.expandedMessages.has(String(msg.seq));
        const senderHandle = normalizeHandle(msg.sender || 'unknown');
        const senderModel = resolveSenderModel(msg);
        const senderModelHtml = senderModel
          ? renderModelBadge(senderModel.model, senderModel.reasoning_effort, {
              source: senderModel.model_source,
              provider: senderModel.model_provider,
              threadId: senderModel.codex_thread_id,
              compact: true,
            })
          : '';
        const showChannelChip = channel !== 'main';
        const showTypeChip = msgType !== 'info';

        return `${dividers}
          <article class="feed-row ${rowClass}" data-seq="${escapeHtml(msg.seq)}">
            <div class="feed-row-head">
              <div class="feed-row-identity">
                ${renderRoleBadge(role, false)}
                <div class="feed-meta-line">
                  <span class="feed-sender">@${escapeHtml(senderHandle)}</span>
                  <span class="feed-role-name">${escapeHtml(labelRole(role))}</span>
                  ${senderModelHtml}
                  ${
                    mentions.length > 0
                      ? `<span class="feed-arrow" aria-hidden="true">→</span>
                         <span class="feed-recipients">${mentions.map((m) => `<span>@${escapeHtml(m)}</span>`).join(' ')}</span>`
                      : ''
                  }
                  ${
                    showChannelChip
                      ? `<span class="chip-tag tint-muted ${channel !== 'human' ? 'mono' : ''}">${escapeHtml(labelChannel(channel))}</span>`
                      : ''
                  }
                  ${
                    showTypeChip
                      ? `<span class="chip-tag ${getMsgTypeTone(msgType)}">${escapeHtml(labelMsgType(msgType))}</span>`
                      : ''
                  }
                </div>
              </div>
              <span class="feed-seq-time mono tabular" title="${escapeHtml(msg.created_at || '')}">#${escapeHtml(msg.seq)} · ${escapeHtml(formatLocalTime(msg.created_at))}</span>
            </div>
            <div class="feed-body-wrap">
              <details class="message-details" data-message-seq="${escapeHtml(msg.seq)}" ${expanded ? 'open' : ''}>
                <summary><span>${escapeHtml(summaryText)}</span><span class="message-expand-label">全文</span></summary>
                <div class="md-body">${expanded ? renderMarkdown(bodyMd || msg.summary || '（正文为空）') : ''}</div>
              </details>
            </div>
          </article>
        `;
      })
      .join('') + turns.slice(nextTurn).map((turn, offset) => renderTurn(turn, nextTurn + offset)).join('');

    if (state.autoScroll && (wasNearBottom || !opts.isLiveAppend)) {
      scrollFeedToBottom();
    } else if (opts.isLiveAppend && !wasNearBottom) {
      el.jumpLatestBtn.classList.remove('hidden');
    }
  }

  function jumpToSeqRow(seq) {
    const targetSeq = String(seq);
    switchTab('board');
    state.expandedMessages.add(targetSeq);
    renderBoardFeed();
    let row = el.boardFeed.querySelector(`[data-seq="${CSS.escape(targetSeq)}"]`);
    if (!row) {
      state.activeChannel = 'all';
      state.mentionFilter = '';
      state.searchQuery = '';
      el.mentionFilterSelect.value = '';
      el.boardSearchInput.value = '';
      renderChannelTabsOnly();
      renderBoardFeed();
      row = el.boardFeed.querySelector(`[data-seq="${CSS.escape(targetSeq)}"]`);
    }
    if (row) {
      const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      row.setAttribute('tabindex', '-1');
      row.focus({ preventScroll: true });
      row.scrollIntoView({ behavior: reducedMotion ? 'auto' : 'smooth', block: 'center' });
      row.classList.remove('msg-highlight');
      if (!reducedMotion) {
        void row.offsetWidth;
        row.classList.add('msg-highlight');
      }
    }
  }

  // ---------- 页签 3：实时协作图与时间轴回放 ----------

  function stopGraphReplay() {
    if (state.graphPlayTimer) {
      clearInterval(state.graphPlayTimer);
      state.graphPlayTimer = null;
    }
    state.graphPlaying = false;
    el.graphPlayIcon.classList.remove('hidden');
    el.graphPauseIcon.classList.add('hidden');
    el.graphPlayBtn.title = '回放协作流';
    el.graphPlayBtn.setAttribute('aria-label', '回放协作流');
  }

  function startGraphReplay() {
    const total = state.messages.length;
    if (total === 0) return;

    stopGraphReplay();
    state.graphPlaying = true;
    el.graphPlayIcon.classList.add('hidden');
    el.graphPauseIcon.classList.remove('hidden');
    el.graphPlayBtn.title = '暂停回放';
    el.graphPlayBtn.setAttribute('aria-label', '暂停回放');

    if (state.graphStep === null || state.graphStep >= total) {
      state.graphStep = 1;
    }
    renderGraph();

    state.graphPlayTimer = setInterval(() => {
      if (state.graphStep === null || state.graphStep >= state.messages.length) {
        state.graphStep = null;
        stopGraphReplay();
        renderGraph();
        return;
      }
      state.graphStep += 1;
      if (state.graphStep >= state.messages.length) {
        state.graphStep = null;
        stopGraphReplay();
      }
      renderGraph();
    }, GRAPH_PLAY_INTERVAL_MS);
  }

  function buildGraphModel(stepLimit) {
    const slice = state.messages.slice(0, stepLimit);
    const nodesMap = new Map();

    function ensureNode(handle, defaults = {}) {
      const clean = normalizeHandle(handle);
      if (!clean || clean.toLowerCase() === 'all') return null;
      const existing = nodesMap.get(clean);
      if (existing) {
        if (defaults.role && existing.role === 'unknown') existing.role = defaults.role;
        if (defaults.status) existing.status = defaults.status;
        if (defaults.stalled !== undefined) existing.stalled = defaults.stalled;
        if (defaults.worker) existing.worker = defaults.worker;
        if (defaults.model && !existing.model) existing.model = defaults.model;
        if (defaults.reasoning_effort && !existing.reasoning_effort) existing.reasoning_effort = defaults.reasoning_effort;
        if (defaults.model_provider && !existing.model_provider) existing.model_provider = defaults.model_provider;
        if (defaults.codex_thread_id && !existing.codex_thread_id) existing.codex_thread_id = defaults.codex_thread_id;
        if (defaults.model_source && !existing.model_source) existing.model_source = defaults.model_source;
        if (defaults.isHelper !== undefined) existing.isHelper = defaults.isHelper;
        if (defaults.isUnregistered !== undefined) existing.isUnregistered = defaults.isUnregistered;
        if (defaults.helper) existing.helper = defaults.helper;
        if (defaults.depth !== undefined) existing.depth = defaults.depth;
        return existing;
      }
      const role = defaults.role || 'unknown';
      const node = {
        id: clean,
        role,
        status: defaults.status || 'active',
        stalled: Boolean(defaults.stalled),
        worker: defaults.worker || null,
        model: defaults.model || null,
        reasoning_effort: defaults.reasoning_effort || null,
        model_provider: defaults.model_provider || null,
        codex_thread_id: defaults.codex_thread_id || null,
        model_source: defaults.model_source || null,
        isHelper: Boolean(defaults.isHelper),
        isUnregistered: Boolean(defaults.isUnregistered),
        helper: defaults.helper || null,
        depth: defaults.depth ?? null,
        sentCount: 0,
        recvCount: 0,
        broadcastCount: 0,
        lastSeq: 0,
      };
      nodesMap.set(clean, node);
      return node;
    }

    const workerNodeIdByThread = new Map();
    for (const w of state.workers) {
      if (!w.name) continue;
      const wNode = ensureNode(w.name, {
        role: String(w.role || 'unknown').toLowerCase(),
        status: String(w.status || 'unknown').toLowerCase(),
        stalled: isWorkerStalled(w),
        worker: w,
        model: w.model || null,
        reasoning_effort: w.reasoning_effort || null,
        model_provider: w.model_provider || null,
        codex_thread_id: w.codex_thread_id || null,
        model_source: w.model_source || (w.model ? 'snapshot' : null),
      });
      if (wNode && w.codex_thread_id) {
        workerNodeIdByThread.set(w.codex_thread_id, wNode.id);
      }
    }

    for (const m of slice) {
      const sender = normalizeHandle(m.sender || 'unknown');
      const role = inferSenderRole(m);
      const sNode = ensureNode(sender, { role });
      if (sNode) {
        sNode.sentCount += 1;
        sNode.lastSeq = Math.max(sNode.lastSeq, Number(m.seq || 0));
      }
      for (const ment of normalizeMentions(m)) {
        if (ment.toLowerCase() === 'all') continue;
        const rNode = ensureNode(ment);
        if (rNode) {
          rNode.recvCount += 1;
          rNode.lastSeq = Math.max(rNode.lastSeq, Number(m.seq || 0));
        }
      }
    }

    const rm = resolveRunModels(state.run);
    const coordModel = rm.liveModel || rm.primaryModel || null;
    const coordEffort = rm.liveModel ? rm.liveEffort : rm.primaryEffort;
    const coordSource = rm.liveModel ? 'live' : rm.primarySource;
    const coordProvider = state.run?.codex_model_provider || null;
    const coordThreadId = state.run?.session_id || null;

    for (const node of nodesMap.values()) {
      if ((node.id === 'coordinator' || node.role === 'coordinator') && !node.model && coordModel) {
        node.model = coordModel;
        node.reasoning_effort = coordEffort;
        node.model_provider = coordProvider;
        node.codex_thread_id = coordThreadId;
        node.model_source = coordSource;
      }
    }

    const edgeMap = new Map();
    const lastSliceMsg = slice.length > 0 ? slice[slice.length - 1] : null;
    const allIds = Array.from(nodesMap.keys());

    function addEdge(from, to, isBroadcast, seq) {
      if (!from || !to || from === to) return;
      const key = `${from}:::${to}:::${isBroadcast ? 'all' : 'direct'}`;
      const prev = edgeMap.get(key);
      if (prev) {
        prev.count += 1;
        prev.lastSeq = Math.max(prev.lastSeq, seq);
      } else {
        edgeMap.set(key, {
          from,
          to,
          isBroadcast,
          isSpawn: false,
          count: 1,
          lastSeq: seq,
        });
      }
    }

    function addSpawnEdge(from, to) {
      if (!from || !to || from === to) return;
      const key = `${from}:::${to}:::spawn`;
      if (!edgeMap.has(key)) {
        edgeMap.set(key, {
          from,
          to,
          isBroadcast: false,
          isSpawn: true,
          count: 1,
          lastSeq: 0,
        });
      }
    }

    for (const m of slice) {
      const sender = normalizeHandle(m.sender || 'unknown');
      const seq = Number(m.seq || 0);
      const mentions = normalizeMentions(m);
      const hasAll = mentions.some((x) => x.toLowerCase() === 'all');

      if (hasAll) {
        const sNode = nodesMap.get(sender);
        if (sNode) sNode.broadcastCount += 1;
        if (state.graphExpandAll) {
          for (const targetId of allIds) {
            if (targetId !== sender) {
              addEdge(sender, targetId, true, seq);
            }
          }
        }
      }

      for (const ment of mentions) {
        if (ment.toLowerCase() === 'all') continue;
        addEdge(sender, ment, false, seq);
      }
    }

    if (state.graphShowHelpers) {
      const helperNodeIdByThread = new Map();
      const registerHelperNode = (sub, isUnregistered) => {
        const base = normalizeHandle(sub.agent_path || sub.agent_nickname || shortId(sub.thread_id) || 'helper');
        let nodeId = base || shortId(sub.thread_id) || 'helper';
        if (nodesMap.has(nodeId) && nodesMap.get(nodeId).codex_thread_id !== sub.thread_id) {
          nodeId = `${nodeId}#${shortId(sub.thread_id || Math.random().toString(36).slice(2, 8))}`;
        }
        const node = ensureNode(nodeId, {
          role: String(sub.agent_role || (isUnregistered ? 'investigator' : 'swarm_worker')).toLowerCase(),
          status: String(sub.edge_status || sub.status || 'active').toLowerCase(),
          isHelper: true,
          isUnregistered,
          helper: sub,
          depth: Number(sub.depth || (isUnregistered ? 1 : 2)),
          model: sub.model || null,
          reasoning_effort: sub.reasoning_effort || null,
          model_provider: sub.model_provider || null,
          codex_thread_id: sub.thread_id || null,
          model_source: sub.model_source || (sub.model ? 'live' : null),
        });
        if (node && sub.thread_id) {
          helperNodeIdByThread.set(sub.thread_id, node.id);
        }
        return node;
      };

      const registeredHelperEntries = state.helperSubagents.map((sub) => ({
        sub,
        isUnregistered: false,
        node: registerHelperNode(sub, false),
      }));
      const sessionHelperEntries = state.sessionSubagents.map((sub) => ({
        sub,
        isUnregistered: true,
        node: registerHelperNode(sub, true),
      }));

      const ensureCoordinatorNode = () => ensureNode('coordinator', {
        role: 'coordinator',
        status: 'active',
        model: coordModel,
        reasoning_effort: coordEffort,
        model_provider: coordProvider,
        codex_thread_id: coordThreadId,
        model_source: coordSource,
      });

      for (const { sub, isUnregistered, node } of [...registeredHelperEntries, ...sessionHelperEntries]) {
        if (!node) continue;
        let parentId = null;
        if (sub.parent_thread_id && helperNodeIdByThread.has(sub.parent_thread_id)) {
          parentId = helperNodeIdByThread.get(sub.parent_thread_id);
        } else if (sub.parent_thread_id && workerNodeIdByThread.has(sub.parent_thread_id)) {
          parentId = workerNodeIdByThread.get(sub.parent_thread_id);
        } else {
          const parentName = normalizeHandle(sub.parent_worker_name || '');
          if (parentName && parentName !== 'coordinator' && nodesMap.has(parentName)) {
            parentId = parentName;
          } else if (parentName && parentName !== 'coordinator' && !isUnregistered) {
            parentId = ensureNode(parentName)?.id || null;
          } else {
            parentId = ensureCoordinatorNode()?.id || null;
          }
        }
        if (parentId) {
          addSpawnEdge(parentId, node.id);
        }
      }
    }

    let nodes = Array.from(nodesMap.values());
    let edges = Array.from(edgeMap.values());

    if (state.graphHideInactive) {
      const connectedIds = new Set();
      for (const e of edges) {
        connectedIds.add(e.from);
        connectedIds.add(e.to);
      }
      nodes = nodes.filter((n) => {
        if (n.isHelper) {
          return n.status !== 'stopped' && n.status !== 'killed';
        }
        if (n.role === 'coordinator' || n.role === 'human') {
          return connectedIds.has(n.id) || n.sentCount > 0 || n.recvCount > 0;
        }
        const isEnded = n.status === 'stopped' || n.status === 'killed';
        if (isEnded && !connectedIds.has(n.id)) return false;
        if (!n.worker && !connectedIds.has(n.id)) return false;
        return !isEnded || connectedIds.has(n.id);
      });
      const visibleIds = new Set(nodes.map((n) => n.id));
      edges = edges.filter((e) => visibleIds.has(e.from) && visibleIds.has(e.to));
    }

    return { nodes, edges, slice, lastSliceMsg };
  }

  function layoutGraphNodes(nodes) {
    const topNodes = [];
    const midNodes = [];
    const helperNodes = [];
    const bottomNodes = [];

    for (const n of nodes) {
      if (n.isHelper) {
        helperNodes.push(n);
      } else if (n.role === 'coordinator' || n.role === 'human' || n.role === 'watchdog') {
        topNodes.push(n);
      } else if (n.role === 'verifier') {
        bottomNodes.push(n);
      } else {
        midNodes.push(n);
      }
    }

    const pos = new Map();
    const boxW = 156;
    const boxH = 62;
    const maxRowLen = Math.max(topNodes.length, Math.min(4, midNodes.length), Math.min(4, helperNodes.length), bottomNodes.length, 1);
    const width = Math.max(760, maxRowLen * (boxW + 26) + 80);

    function placeRow(list, y) {
      if (list.length === 0) return;
      const padX = 94;
      const span = width - padX * 2;
      if (list.length === 1) {
        pos.set(list[0].id, { x: width / 2, y, w: boxW, h: boxH });
        return;
      }
      const step = span / (list.length - 1);
      list.forEach((item, idx) => {
        pos.set(item.id, { x: padX + step * idx, y, w: boxW, h: boxH });
      });
    }

    const useCircularFallback = (topNodes.length === 0 && bottomNodes.length === 0 && helperNodes.length === 0) && nodes.length > 1;
    let totalHeight = 380;

    if (useCircularFallback) {
      const cx = width / 2;
      const cy = 190;
      const rx = Math.min(260, 110 + nodes.length * 22);
      const ry = 120;
      nodes.forEach((n, idx) => {
        const angle = (Math.PI * 2 * idx) / nodes.length - Math.PI / 2;
        pos.set(n.id, {
          x: cx + rx * Math.cos(angle),
          y: cy + ry * Math.sin(angle),
          w: boxW,
          h: boxH,
        });
      });
      totalHeight = 380;
    } else if (helperNodes.length === 0) {
      placeRow(topNodes, 58);
      if (midNodes.length <= 4) {
        placeRow(midNodes, topNodes.length > 0 ? 188 : 80);
        const bottomY = midNodes.length > 0 ? 318 : 210;
        placeRow(bottomNodes, bottomY);
        totalHeight = bottomNodes.length > 0 ? 390 : (midNodes.length > 0 ? 265 : 140);
      } else {
        const splitIdx = Math.ceil(midNodes.length / 2);
        const rowA = midNodes.slice(0, splitIdx);
        const rowB = midNodes.slice(splitIdx);
        placeRow(rowA, 160);
        placeRow(rowB, 260);
        placeRow(bottomNodes, 368);
        totalHeight = bottomNodes.length > 0 ? 430 : 340;
      }
    } else {
      const rows = [];
      if (topNodes.length > 0) rows.push(topNodes);
      for (let i = 0; i < midNodes.length; i += 4) {
        rows.push(midNodes.slice(i, i + 4));
      }
      helperNodes.sort((a, b) => (a.depth || 2) - (b.depth || 2) || String(a.id).localeCompare(String(b.id)));
      for (let i = 0; i < helperNodes.length; i += 4) {
        rows.push(helperNodes.slice(i, i + 4));
      }
      if (bottomNodes.length > 0) rows.push(bottomNodes);
      const rowStep = 104;
      let y = 58;
      for (const row of rows) {
        placeRow(row, y);
        y += rowStep;
      }
      totalHeight = Math.max(265, y - rowStep + 68);
    }

    return { pos, width, height: totalHeight };
  }

  function computeEdgeGeometry(fromBox, toBox, pairHasReverse, isBroadcast) {
    const dx = toBox.x - fromBox.x;
    const dy = toBox.y - fromBox.y;
    const dist = Math.hypot(dx, dy) || 1;
    const ux = dx / dist;
    const uy = dy / dist;

    // 算出矩形边界交点，避免箭头被节点遮挡
    const rxFrom = fromBox.w / 2 + 4;
    const ryFrom = fromBox.h / 2 + 4;
    const scaleFrom = 1 / Math.max(Math.abs(ux) / rxFrom, Math.abs(uy) / ryFrom);
    const sx = fromBox.x + ux * scaleFrom;
    const sy = fromBox.y + uy * scaleFrom;

    const rxTo = toBox.w / 2 + 6;
    const ryTo = toBox.h / 2 + 6;
    const scaleTo = 1 / Math.max(Math.abs(ux) / rxTo, Math.abs(uy) / ryTo);
    const ex = toBox.x - ux * scaleTo;
    const ey = toBox.y - uy * scaleTo;

    const nx = -uy;
    const ny = ux;
    const curveOffset = pairHasReverse ? (isBroadcast ? 34 : 22) : (isBroadcast ? 24 : 12);

    const cx = (sx + ex) / 2 + nx * curveOffset;
    const cy = (sy + ey) / 2 + ny * curveOffset;

    const lx = 0.25 * sx + 0.5 * cx + 0.25 * ex;
    const ly = 0.25 * sy + 0.5 * cy + 0.25 * ey;

    return {
      d: `M ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${cx.toFixed(1)} ${cy.toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`,
      lx: lx.toFixed(1),
      ly: ly.toFixed(1),
    };
  }

  function getGraphNodeStrokeColor(node) {
    if (node.stalled) return 'var(--danger-dot)';
    if (node.role === 'coordinator' || node.role === 'human') return 'var(--primary)';
    if (node.role === 'verifier') return 'var(--success-dot)';
    if (node.status === 'working') return 'var(--warning-dot)';
    if (node.status === 'killed') return 'var(--danger-dot)';
    if (node.status === 'stopped') return 'var(--border-strong)';
    return 'var(--border-strong)';
  }

  function renderGraphDetail(model, stepLimit) {
    const focused = el.graphDetailBar.contains(document.activeElement) ? document.activeElement : null;
    const action = focused?.getAttribute('data-graph-action');
    const targetKey = focused?.getAttribute('data-node-id') !== null ? 'data-node-id' : 'data-worker-id';
    const focusSelector = action ? `[data-graph-action="${CSS.escape(action)}"][${targetKey}="${CSS.escape(focused.getAttribute(targetKey))}"]` : null;
    const focusId = state.graphHoverNode || state.graphSelectedNode;
    if (focusId) {
      const node = model.nodes.find((n) => n.id === focusId);
      if (node) {
        const displayName = node.id === 'coordinator'
          ? '主协调者'
          : (node.isHelper ? subagentDisplayLabel(node.helper) : `@${node.id}`);
        const statusStr = node.isHelper
          ? (node.helper?.edge_status || node.status ? ` · ${node.helper?.edge_status || node.status}` : '')
          : (node.worker ? ` · ${labelMemberStatus(node.status)}` : '');
        const roleLabel = node.isHelper
          ? `L${node.depth || 2} 辅助 · ${labelSubagentRole(node.helper?.agent_role || node.role)}`
          : labelRole(node.role);
        const broadcastStr = node.broadcastCount > 0 ? ` · @all 广播 ${node.broadcastCount} 次` : '';
        const nodeModelBadge = renderModelBadge(node.model, node.reasoning_effort, {
          source: node.model_source || (node.model ? 'live' : null),
          provider: node.model_provider,
          threadId: node.codex_thread_id,
          compact: true,
          showEmpty: true,
        });
        const metaParts = [
          node.model_provider ? `Provider: ${node.model_provider}` : '',
          node.codex_thread_id ? `线程: ${node.codex_thread_id}` : '',
          node.helper?.agent_nickname ? `昵称: ${node.helper.agent_nickname}` : '',
        ].filter(Boolean).join(' · ');
        el.graphDetailBar.classList.remove('hidden');
        el.graphDetailBar.innerHTML = `
          <div class="graph-detail-main">
            <span class="mono" style="font-weight:600;">${escapeHtml(displayName)}</span>
            <span class="pill-badge tint-muted">${escapeHtml(roleLabel)}${escapeHtml(statusStr)}</span>
            ${nodeModelBadge}
            ${metaParts ? `<span class="muted-caption mono">${escapeHtml(metaParts)}</span>` : ''}
            ${node.isHelper ? '' : `<span class="muted-caption tabular">发出 ${node.sentCount} 条 · 被 @提及 ${node.recvCount} 次${escapeHtml(broadcastStr)}</span>`}
          </div>
          <div class="graph-detail-actions">
            ${node.isHelper ? '' : `<button type="button" class="btn btn-xs" data-graph-action="filter-board" data-node-id="${escapeHtml(node.id)}">在消息板筛选</button>`}
            ${
              node.worker && !node.isHelper
                ? `<button type="button" class="btn btn-xs btn-accent" data-graph-action="inspect-worker" data-worker-id="${escapeHtml(node.worker.id)}">打开工作区检查器</button>`
                : ''
            }
          </div>
        `;
        if (focused) {
          const target = focusSelector ? el.graphDetailBar.querySelector(focusSelector) : null;
          if (target) target.focus();
          else el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'graph').focus();
        }
        return;
      }
    }

    if (model.lastSliceMsg) {
      const m = model.lastSliceMsg;
      const senderName = normalizeHandle(m.sender || 'unknown');
      const mentions = normalizeMentions(m);
      const targetStr = mentions.length > 0 ? ` → ${mentions.map((x) => `@${x}`).join(' ')}` : '';
      const summary = m.summary || m.body_md || '';
      el.graphDetailBar.classList.remove('hidden');
      el.graphDetailBar.innerHTML = `
        <div class="graph-detail-main">
          <span class="pill-badge tint-primary mono tabular">#${escapeHtml(m.seq)}</span>
          <span class="mono" style="font-weight:600;">@${escapeHtml(senderName)}</span>
          ${targetStr ? `<span class="mono" style="color:var(--link);">${escapeHtml(targetStr)}</span>` : ''}
          <span class="muted-caption">${escapeHtml(summary.slice(0, 90))}${summary.length > 90 ? '...' : ''}</span>
        </div>
        <div class="graph-detail-actions">
          <span class="muted-caption tabular">时间点 ${stepLimit} / ${state.messages.length}</span>
        </div>
      `;
    } else {
      el.graphDetailBar.classList.add('hidden');
      el.graphDetailBar.innerHTML = '';
    }
    if (focused) el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'graph').focus();
  }

  function renderGraph() {
    const focusedNode = el.graphCanvasHost.contains(document.activeElement) ? document.activeElement.closest('.graph-node') : null;
    const focusedId = focusedNode?.getAttribute('data-node-id');
    const total = state.messages.length;
    const stepLimit = total === 0
      ? 0
      : (state.graphStep === null ? total : Math.max(1, Math.min(total, state.graphStep)));

    el.graphSlider.min = total > 0 ? '1' : '0';
    el.graphSlider.max = String(total);
    el.graphSlider.value = String(stepLimit);
    el.graphSlider.disabled = total === 0;
    el.graphPlayBtn.disabled = total === 0;
    el.graphReadout.textContent = `${stepLimit} / ${total} 条消息`;

    const model = buildGraphModel(stepLimit);
    if (model.nodes.length === 0) {
      el.graphCanvasHost.innerHTML =
        '<div class="empty-state">暂无协作消息，收到 #seq 消息或注册成员后将实时生成拓扑图。</div>';
      const detailHadFocus = el.graphDetailBar.contains(document.activeElement);
      el.graphDetailBar.classList.add('hidden');
      if (focusedNode || detailHadFocus) el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'graph').focus();
      return;
    }

    const { pos, width, height } = layoutGraphNodes(model.nodes);
    const activeFocus = state.graphHoverNode || state.graphSelectedNode;
    const latestSeq = model.lastSliceMsg ? Number(model.lastSliceMsg.seq) : -1;

    const edgeSetLookup = new Set(model.edges.map((e) => `${e.from}:::${e.to}`));

    const edgesSvg = model.edges
      .map((edge) => {
        const fromBox = pos.get(edge.from);
        const toBox = pos.get(edge.to);
        if (!fromBox || !toBox) return '';

        const hasReverse = edgeSetLookup.has(`${edge.to}:::${edge.from}`);
        const geom = computeEdgeGeometry(fromBox, toBox, hasReverse, edge.isBroadcast);
        const isConnectedToFocus = activeFocus && (edge.from === activeFocus || edge.to === activeFocus);
        const isLatest = edge.lastSeq === latestSeq && state.graphPlaying;
        const dimmed = activeFocus && !isConnectedToFocus;

        const strokeColor = isLatest || isConnectedToFocus ? 'var(--primary)' : (edge.isSpawn ? 'var(--cyan)' : 'var(--text-muted)');
        const markerId = isLatest || isConnectedToFocus ? 'url(#graphArrowActive)' : 'url(#graphArrow)';
        const strokeWidth = (1.5 + Math.min(2.8, (edge.count - 1) * 0.55)).toFixed(2);
        const opacity = dimmed ? '0.16' : (isConnectedToFocus || isLatest ? '0.95' : (edge.isBroadcast ? '0.48' : (edge.isSpawn ? '0.75' : '0.68')));
        const dash = edge.isSpawn ? 'stroke-dasharray="4 3"' : (edge.isBroadcast ? 'stroke-dasharray="5 4"' : '');
        const edgeLabel = edge.isSpawn ? '派生' : String(edge.count);
        const labelW = edge.isSpawn ? 32 : Math.max(20, edgeLabel.length * 7 + 10);

        return `
          <g class="graph-edge" data-from="${escapeHtml(edge.from)}" data-to="${escapeHtml(edge.to)}" data-broadcast="${edge.isBroadcast ? '1' : '0'}" data-spawn="${edge.isSpawn ? '1' : '0'}" data-latest="${isLatest ? '1' : '0'}">
            <path d="${geom.d}" stroke="${strokeColor}" stroke-width="${strokeWidth}" ${dash} fill="none" marker-end="${markerId}" style="opacity:${opacity}"></path>
            <rect class="graph-edge-label-bg" x="${Number(geom.lx) - labelW / 2}" y="${Number(geom.ly) - 9}" width="${labelW}" height="17" rx="8"></rect>
            <text x="${geom.lx}" y="${Number(geom.ly) + 3.5}" text-anchor="middle" font-size="10.5" font-weight="600" class="mono" fill="${isConnectedToFocus ? 'var(--link)' : 'var(--text-secondary)'}">${edgeLabel}</text>
          </g>
        `;
      })
      .join('');

    const connectedToFocus = new Set();
    if (activeFocus) {
      connectedToFocus.add(activeFocus);
      for (const e of model.edges) {
        if (e.from === activeFocus) connectedToFocus.add(e.to);
        if (e.to === activeFocus) connectedToFocus.add(e.from);
      }
    }

    const nodesSvg = model.nodes
      .map((node) => {
        const box = pos.get(node.id);
        if (!box) return '';
        const x = (box.x - box.w / 2).toFixed(1);
        const y = (box.y - box.h / 2).toFixed(1);
        const strokeColor = node.isHelper && !node.stalled ? 'var(--cyan)' : getGraphNodeStrokeColor(node);
        const isSelected = activeFocus === node.id;
        const dimmed = activeFocus && !connectedToFocus.has(node.id);
        const displayTitle = node.isHelper ? subagentDisplayLabel(node.helper) : `@${node.id}`;
        const truncatedTitle = displayTitle.length > 18
          ? (displayTitle.startsWith('/') ? `…${displayTitle.slice(-17)}` : `${displayTitle.slice(0, 17)}…`)
          : displayTitle;
        const subText = node.isHelper
          ? `L${node.depth || 2} 辅助 · ${labelSubagentRole(node.helper?.agent_role || node.role)}`
          : (node.worker ? `${labelRole(node.role)} · ${labelMemberStatus(node.status)}` : labelRole(node.role));
        const compactSubText = node.isHelper
          ? subText
          : (node.worker ? `${labelRole(node.role)} · ${labelGraphMemberStatus(node.status)}` : labelRole(node.role));
        const displaySubText = truncateVisual(compactSubText, 25);
        const modelLine = formatModelText(node.model, node.reasoning_effort);
        const truncModel = modelLine.length > 21 ? `${modelLine.slice(0, 20)}…` : modelLine;
        const ariaLabel = modelLine ? `${displayTitle} ${subText} ${modelLine}` : `${displayTitle} ${subText}`;
        const titleTip = [
          displayTitle,
          subText,
          modelLine ? `模型：${modelLine}` : '模型未观测',
          node.model_provider ? `Provider：${node.model_provider}` : '',
          node.codex_thread_id ? `线程：${node.codex_thread_id}` : '',
        ].filter(Boolean).join(' | ');

        return `
          <g class="graph-node" data-node-id="${escapeHtml(node.id)}" data-default-stroke="${escapeHtml(strokeColor)}" tabindex="0" role="button" aria-label="${escapeHtml(ariaLabel)}" aria-pressed="${state.graphSelectedNode === node.id ? 'true' : 'false'}">
            <title>${escapeHtml(titleTip)}</title>
            <rect
              style="opacity:${dimmed ? '0.28' : '1'}"
              x="${x}"
              y="${y}"
              width="${box.w}"
              height="${box.h}"
              rx="12"
              fill="${isSelected ? 'var(--bg-subtle)' : 'var(--bg-card)'}"
              stroke="${isSelected ? 'var(--primary)' : strokeColor}"
              stroke-width="${isSelected ? '2.2' : '1.5'}"
            ></rect>
            <text x="${box.x.toFixed(1)}" y="${(box.y - 11).toFixed(1)}" text-anchor="middle" font-size="11.5" font-weight="600" fill="var(--text-primary)" class="${node.id === 'coordinator' ? '' : 'mono'}">${escapeHtml(truncatedTitle)}</text>
            <text x="${box.x.toFixed(1)}" y="${(box.y + 5).toFixed(1)}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${escapeHtml(displaySubText)}</text>
            <text x="${box.x.toFixed(1)}" y="${(box.y + 20).toFixed(1)}" text-anchor="middle" font-size="9.5" fill="${modelLine ? 'var(--link)' : 'var(--text-muted)'}" class="mono">${escapeHtml(truncModel || '模型未观测')}</text>
          </g>
        `;
      })
      .join('');

    el.graphCanvasHost.innerHTML = `
      <svg class="graph-svg" viewBox="0 0 ${width} ${height}" role="group" aria-label="成员消息协作拓扑图">
        <defs>
          <marker id="graphArrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--text-muted)"></path>
          </marker>
          <marker id="graphArrowActive" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--primary)"></path>
          </marker>
        </defs>
        <g>${edgesSvg}</g>
        <g>${nodesSvg}</g>
      </svg>
    `;

    renderGraphDetail(model, stepLimit);
    if (focusedNode) {
      const target = el.graphCanvasHost.querySelector(`.graph-node[data-node-id="${CSS.escape(focusedId)}"]`);
      if (target) target.focus();
      else el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'graph').focus();
    }
  }

  function applyGraphHighlightInPlace() {
    const svg = el.graphCanvasHost.querySelector('.graph-svg');
    if (!svg) return;
    const total = state.messages.length;
    const stepLimit = total === 0
      ? 0
      : (state.graphStep === null ? total : Math.max(1, Math.min(total, state.graphStep)));
    const model = buildGraphModel(stepLimit);
    const activeFocus = state.graphHoverNode || state.graphSelectedNode;

    const connectedToFocus = new Set();
    if (activeFocus) {
      connectedToFocus.add(activeFocus);
      for (const e of model.edges) {
        if (e.from === activeFocus) connectedToFocus.add(e.to);
        if (e.to === activeFocus) connectedToFocus.add(e.from);
      }
    }

    for (const edgeEl of svg.querySelectorAll('.graph-edge')) {
      const from = edgeEl.getAttribute('data-from');
      const to = edgeEl.getAttribute('data-to');
      const isBroadcast = edgeEl.getAttribute('data-broadcast') === '1';
      const isSpawn = edgeEl.getAttribute('data-spawn') === '1';
      const isLatest = edgeEl.getAttribute('data-latest') === '1';
      const isConnected = Boolean(activeFocus && (from === activeFocus || to === activeFocus));
      const dimmed = Boolean(activeFocus && !isConnected);

      const pathEl = edgeEl.querySelector('path');
      const textEl = edgeEl.querySelector('text');
      if (pathEl) {
        pathEl.style.opacity = dimmed ? '0.16' : (isConnected || isLatest ? '0.95' : (isBroadcast ? '0.48' : (isSpawn ? '0.75' : '0.68')));
        const active = isConnected || isLatest;
        pathEl.setAttribute('stroke', active ? 'var(--primary)' : (isSpawn ? 'var(--cyan)' : 'var(--text-muted)'));
        pathEl.setAttribute('marker-end', active ? 'url(#graphArrowActive)' : 'url(#graphArrow)');
      }
      if (textEl) {
        textEl.setAttribute('fill', isConnected ? 'var(--link)' : 'var(--text-secondary)');
      }
    }

    for (const nodeEl of svg.querySelectorAll('.graph-node')) {
      const nodeId = nodeEl.getAttribute('data-node-id');
      nodeEl.setAttribute('aria-pressed', state.graphSelectedNode === nodeId ? 'true' : 'false');
      const defaultStroke = nodeEl.getAttribute('data-default-stroke') || 'var(--border-strong)';
      const isSelected = activeFocus === nodeId;
      const dimmed = Boolean(activeFocus && !connectedToFocus.has(nodeId));
      const rectEl = nodeEl.querySelector('rect');
      if (rectEl) {
        rectEl.style.opacity = dimmed ? '0.28' : '1';
        rectEl.setAttribute('fill', isSelected ? 'var(--bg-subtle)' : 'var(--bg-card)');
        rectEl.setAttribute('stroke', isSelected ? 'var(--primary)' : defaultStroke);
        rectEl.setAttribute('stroke-width', isSelected ? '2.2' : '1.5');
      }
    }

    renderGraphDetail(model, stepLimit);
  }

  // ---------- 侧滑工作区检查器与安全操作 ----------

  async function loadWorkspaceDiff(workspaceId, opts = {}) {
    if (!workspaceId) return;
    const version = state.contextVersion;
    const request = {};
    state.diffRequests.set(workspaceId, request);
    state.diffErrors.delete(workspaceId);
    if (!opts.silent) {
      renderInspector();
    }
    let payload;
    try {
      payload = await apiRequest(`/api/workspaces/${encodeURIComponent(workspaceId)}/diff`);
    } catch (err) {
      if (version !== state.contextVersion || state.diffRequests.get(workspaceId) !== request) return;
      state.diffByWorkspace.delete(workspaceId);
      state.diffErrors.set(workspaceId, err.message);
      state.diffRequests.delete(workspaceId);
      if (!opts.silent) {
        showToast('加载工作区差异失败', err.message, 'error');
      }
      renderInspector();
      return;
    }
    if (version !== state.contextVersion || state.diffRequests.get(workspaceId) !== request) return;
    state.diffByWorkspace.set(workspaceId, payload);
    state.diffRequests.delete(workspaceId);
    renderWorkers();
    renderInspector();
  }

  function summarizeDiffLines(diffText) {
    let added = 0;
    let deleted = 0;
    const lines = String(diffText || '').replace(/\r\n?/g, '\n').split('\n');
    for (const line of lines) {
      if (line.startsWith('+++') || line.startsWith('---')) continue;
      if (line.startsWith('+')) added += 1;
      else if (line.startsWith('-')) deleted += 1;
    }
    return { added, deleted };
  }

  function renderUnifiedDiff(diffText) {
    const text = String(diffText || '');
    if (!text.trim()) {
      return '<div class="empty-state">暂无未提交或未合入的代码变更。</div>';
    }

    const lines = text.replace(/\r\n?/g, '\n').split('\n');
    const htmlLines = lines.map((line, idx) => {
      let cls = 'diff-line-ctx';
      if (
        line.startsWith('diff --git ') ||
        line.startsWith('index ') ||
        line.startsWith('--- ') ||
        line.startsWith('+++ ') ||
        line.startsWith('new file mode') ||
        line.startsWith('deleted file mode')
      ) {
        cls = 'diff-line-header';
      } else if (line.startsWith('@@')) {
        cls = 'diff-line-hunk';
      } else if (line.startsWith('+')) {
        cls = 'diff-line-add';
      } else if (line.startsWith('-')) {
        cls = 'diff-line-del';
      }

      return `<div class="diff-line ${cls}"><span class="diff-line-num tabular">${idx + 1}</span><span class="diff-line-text">${escapeHtml(line)}</span></div>`;
    });

    return `<div class="diff-container ${state.diffWrap ? 'diff-wrap' : ''}">${htmlLines.join('')}</div>`;
  }

  function renderMergePreviewBanner(preview) {
    if (!preview) return '';
    const p = preview.preview || preview.result || preview;
    const hasConflicts = Boolean(p.has_conflicts || (Array.isArray(p.conflict_files) && p.conflict_files.length > 0));
    const conflictFiles = Array.isArray(p.conflict_files) ? p.conflict_files : [];
    const filesChanged = Array.isArray(p.files_changed) ? p.files_changed : [];
    const summary = p.summary || (hasConflicts ? '干跑合并预检发现文件冲突，请先人工核对。' : '干跑合并预检通过，无冲突。');

    return `
      <div class="banner ${hasConflicts ? 'banner-danger' : 'banner-success'}">
        <div class="banner-header">
          <span>${hasConflicts ? '合并冲突预检：发现冲突' : '合并冲突预检：无冲突'}</span>
          <span class="pill-badge ${hasConflicts ? 'tint-danger' : 'tint-success'} tabular">${hasConflicts ? `${conflictFiles.length} 个冲突` : '可合入'}</span>
        </div>
        <div>${escapeHtml(summary)}</div>
        ${
          conflictFiles.length > 0
            ? `<div class="ownership-paths">${conflictFiles.map((f) => `<span class="path-chip">${escapeHtml(f)}</span>`).join('')}</div>`
            : ''
        }
        ${
          filesChanged.length > 0
            ? `<div class="muted-caption">涉及变更文件（${filesChanged.length}）：${escapeHtml(filesChanged.join(', '))}</div>`
            : ''
        }
      </div>
    `;
  }

  function upsertControlRequest(request) {
    const index = state.controlRequests.findIndex((item) => item.id === request.id);
    if (index < 0) state.controlRequests.push(request);
    else state.controlRequests[index] = request;
    renderInspector();
  }

  function acceptControlResponse(response, workerId, requestedStatus) {
    const request = response?.control_request;
    if (response?.ok !== true || response.workspace_preserved !== true || !request?.id ||
        String(request.worker_id) !== String(workerId) || request.requested_status !== requestedStatus ||
        request.status !== 'pending') {
      throw new Error('控制请求响应格式错误：未确认请求已进入待处理状态');
    }
    upsertControlRequest(request);
  }

  function renderWorkerControl(worker) {
    const labels = {
      pending: '待处理（等待协调者原生中断回执）',
      applied: '已执行',
      failed: '执行失败',
    };
    const requests = state.controlRequests.filter((item) => String(item.worker_id) === String(worker.id));
    return `<div class="inspector-section"><div class="kv-key">原生代理绑定</div>
      <div class="kv-val mono">${escapeHtml(worker.agent_id || '未绑定（不可控制）')}</div>
      <div class="actions-note">请求结束任务：协调者中断代理并停止分配任务，不终止操作系统进程；工作区文件保留。</div>
      ${requests.map((item) => `<div class="actions-note">${escapeHtml(item.requested_status === 'stopped' ? '请求暂停' : '请求结束任务')} · ${escapeHtml(labels[item.status])}<div>${escapeHtml(item.result || '')}</div></div>`).join('')}</div>`;
  }

  // 已结束任务的残留成员：无协调者可回执控制请求，只能由人工核实后把登记改为已停止。
  function renderLeftoverControl(worker) {
    if (!needsEndedStopConfirm(worker)) return '';
    const postClose = !isLeftoverWorker(worker);
    const situation = postClose
      ? `任务${escapeHtml(labelRunStatus(state.run?.status))}后，该成员的派生（spawn）才被确认，宿主子代理可能仍在其工作区内运行；在人工确认其已停止前，该工作区的清理/作废会被安全守卫拒绝。`
      : `任务${escapeHtml(labelRunStatus(state.run?.status))}，该成员仍登记为「${escapeHtml(labelWorkerStatus(worker.status))}」，宿主子代理可能早已结束。`;
    return `<div class="inspector-section leftover-control">
      <div class="inspector-section-head">
        <span class="inspector-section-title">${postClose ? '任务已结束 · 结束后派生待确认' : '任务已结束 · 登记未收尾'}</span>
        ${renderMemberStatusPill(worker.status, false)}
      </div>
      <div class="actions-note">${situation}核实宿主确已结束后可标记为已停止：只更新登记记录并在消息板留痕，不会中断或终止任何宿主进程；工作区文件保留，清理仍受安全守卫保护。</div>
      <div class="actions-grid">
        <button type="button" class="btn btn-warning" data-action="mark-ended-stopped" data-worker-id="${escapeHtml(worker.id)}" ${state.actionBusy ? 'disabled' : ''}>标记已停止</button>
      </div>
    </div>`;
  }

  function describeEndedStopError(err) {
    const raw = String(err?.message || '');
    if (/nothing to clear/i.test(raw)) return `该成员登记已是最终状态，无需再标记；页面已刷新。（${raw}）`;
    if (/changed since it was reviewed/i.test(raw)) return `成员登记在你查看后已变化；页面已刷新，请核对后重新确认。（${raw}）`;
    if (/still active/i.test(raw)) return `任务仍在进行中，请改用「请求暂停」走协调者控制通道。（${raw}）`;
    if (/pending control/i.test(raw)) return `该成员有待处理的控制请求，请先处理。（${raw}）`;
    return raw || '服务端拒绝了该操作。';
  }

  async function markEndedRunWorkerStopped(workerId) {
    const version = state.contextVersion;
    const worker = state.workers.find((w) => String(w.id) === String(workerId));
    if (!worker || !needsEndedStopConfirm(worker) || state.actionBusy) return;
    const age = getHeartbeatAgeSec(worker.last_heartbeat_at);
    const situation = isLeftoverWorker(worker)
      ? `任务${labelRunStatus(state.run?.status)}，该成员仍登记为「${labelWorkerStatus(worker.status)}」（最近心跳：${formatAge(age)}）。`
      : `任务${labelRunStatus(state.run?.status)}后才确认了该成员的派生（spawn），其工作区在确认停止前不可清理（最近心跳：${formatAge(age)}）。`;
    const ok = window.confirm(`确认将 @${normalizeHandle(worker.name)} 标记为已停止？

${situation}
此操作只更新编排登记记录并在消息板留痕，不会中断或终止任何宿主进程或子代理；工作区文件全部保留。
请先确认宿主子代理确已结束。`);
    if (!ok) return;
    state.actionBusy = true;
    renderInspector();
    try {
      const resp = await apiRequest(`/api/workers/${encodeURIComponent(workerId)}/status`, {
        method: 'POST',
        body: JSON.stringify({
          status: 'stopped',
          confirm: true,
          expected_updated_at: worker.updated_at ?? null,
          reason: '控制台人工确认：任务已结束，宿主子代理已不在运行',
        }),
      });
      if (version !== state.contextVersion) return;
      if (resp?.ok !== true || resp.record_only !== true || String(resp.worker?.id) !== String(workerId) || resp.worker.status !== 'stopped') {
        throw new Error('响应格式错误：未确认成员登记已改为已停止');
      }
      upsertWorker({ ...resp.worker, post_close_spawn_unconfirmed: false });
      showToast('已标记为已停止', '仅更新了登记记录；宿主进程未受影响，工作区文件保留。', 'success', 4000);
    } catch (err) {
      if (version !== state.contextVersion) return;
      const conflict = err.status === 409;
      showToast(conflict ? '标记被拒绝：登记已变化' : '标记已停止失败', describeEndedStopError(err), conflict ? 'warning' : 'error', 6000);
      if ((conflict || err.status === 400) && state.selectedRunId) void refreshSnapshot(state.selectedRunId, { silent: true });
    } finally {
      if (version === state.contextVersion) {
        state.actionBusy = false;
        renderWorkers();
        renderInspector();
      }
    }
  }

  function restoreInspectorFocus(selector) {
    if (!selector) return;
    const target = el.inspectorDrawer.querySelector(selector);
    if (target && !target.disabled && !target.closest('.hidden')) target.focus();
    else el.inspectorTitle.focus();
  }

  function renderInspectorModelRows(worker) {
    const modelSource = worker.model_source || (worker.model ? 'snapshot' : null);
    const modelBadge = renderModelBadge(worker.model, worker.reasoning_effort, {
      source: modelSource,
      provider: worker.model_provider,
      threadId: worker.codex_thread_id,
      showEmpty: true,
    });
    const sourceCaption = worker.model
      ? `<span class="muted-caption">${escapeHtml(modelSourceLabel(modelSource))}</span>`
      : '';
    const threadParts = [
      worker.codex_thread_id ? worker.codex_thread_id : '',
      worker.agent_nickname ? `昵称 ${worker.agent_nickname}` : '',
      worker.model_provider ? `Provider ${worker.model_provider}` : '',
    ].filter(Boolean);
    return `
      <div class="kv-key">使用模型</div>
      <div class="kv-val">${modelBadge}${sourceCaption}</div>
      <div class="kv-key">推理档</div>
      <div class="kv-val">${describeEffortPlan(worker) ? `${renderEffortPlanChip(worker)}${worker.effort_plan?.selection_reason ? `<span class="muted-caption">选择理由：${escapeHtml(worker.effort_plan.selection_reason)}</span>` : ''}${worker.effort_observation?.evidence_ref ? `<span class="muted-caption mono">证据：${escapeHtml(worker.effort_observation.evidence_ref)}</span>` : ''}` : '<span class="muted-caption">未登记计划档或实际档</span>'}</div>
      <div class="kv-key">Codex 线程</div>
      <div class="kv-val mono">${threadParts.length ? escapeHtml(threadParts.join(' · ')) : '—'}</div>
    `;
  }

  function renderInspectorSubagentsSection(worker) {
    if (!Array.isArray(worker?.subagents) || worker.subagents.length === 0) return '';
    return `
      <div class="inspector-section">
        <div class="inspector-section-head">
          <span class="inspector-section-title">下属辅助子代理（L2+）</span>
          <span class="pill-badge tint-cyan tabular">${worker.subagents.length} 个</span>
        </div>
        ${renderSubagentTree(worker.subagents, false)}
      </div>
    `;
  }

  function renderInspector() {
    const focused = el.inspectorDrawer.contains(document.activeElement) ? document.activeElement : null;
    const focusedId = focused?.getAttribute('id');
    const focusedAction = focused?.getAttribute('data-action');
    const focusedSelector = focusedId ? `#${CSS.escape(focusedId)}` : focusedAction ? `[data-action="${CSS.escape(focusedAction)}"]` : null;
    const worker = state.workers.find((w) => String(w.id) === String(state.selectedWorkerId));
    if (!worker) {
      el.inspectorTitle.textContent = '工作区检查器';
      el.inspectorSubtitle.textContent = '请选择成员以检查工作区';
      el.refreshDiffBtn.classList.add('hidden');
      el.inspectorBody.innerHTML =
        '<div class="empty-state">在“成员”页签点击任意成员行，即可在右侧检查其隔离工作区、变更文件状态、代码差异与安全操作。</div>';
      restoreInspectorFocus(focusedSelector);
      return;
    }

    const ws = getWorkerWorkspace(worker);
    const workerStatus = String(worker.status || 'waiting').toLowerCase();
    const workerHandle = `@${normalizeHandle(worker.name)}`;
    const roleLabel = labelRole(worker.role);
    const controlDisabled = state.actionBusy || !worker.agent_id || state.run?.status !== 'active' ||
      !['working', 'waiting'].includes(workerStatus) ||
      state.controlRequests.some((item) => String(item.worker_id) === String(worker.id) && item.status === 'pending');
    const statusPill = isLeftoverWorker(worker)
      ? renderMemberStatusPill(workerStatus, false)
      : `<span class="pill-badge ${getWorkerStatusTone(workerStatus, isWorkerStalled(worker))}">${escapeHtml(labelWorkerStatus(workerStatus))}</span>`;

    el.inspectorTitle.innerHTML = `工作区检查器 · <span class="mono">${escapeHtml(workerHandle)}</span>`;

    if (!ws) {
      el.inspectorSubtitle.textContent = `${roleLabel} · 未绑定工作区`;
      el.refreshDiffBtn.classList.add('hidden');
      el.inspectorBody.innerHTML = `
        ${renderWorkerControl(worker)}
        ${renderLeftoverControl(worker)}
        <div class="inspector-section">
          <div class="inspector-kv-list">
            <div class="kv-key">成员名称</div>
            <div class="kv-val mono">${escapeHtml(workerHandle)} ${statusPill}</div>
            <div class="kv-key">成员职责</div>
            <div class="kv-val">${escapeHtml(roleLabel)}</div>
            <div class="kv-key">当前任务</div>
            <div class="kv-val">${escapeHtml(worker.current_task || '—')}</div>
            ${renderInspectorModelRows(worker)}
          </div>
        </div>
        ${renderInspectorSubagentsSection(worker)}
        <div class="inspector-section">
          <div class="inspector-section-head">
            <span class="inspector-section-title">安全状态控制（保文件）</span>
          </div>
          <div class="actions-grid">
            <button type="button" class="btn btn-warning" data-action="status-stopped" data-worker-id="${escapeHtml(worker.id)}" ${controlDisabled ? 'disabled' : ''}>
              请求暂停
            </button>
            <button type="button" class="btn btn-danger-outline" data-action="status-killed" data-worker-id="${escapeHtml(worker.id)}" ${controlDisabled ? 'disabled' : ''}>
              请求结束任务
            </button>
          </div>
          <div class="actions-note">该成员未绑定隔离工作区；控制请求须等待协调者执行并回执。</div>
        </div>
      `;
      restoreInspectorFocus(focusedSelector);
      return;
    }

    const portText = ws.assigned_port ? ` · 端口 ${ws.assigned_port}` : '';
    el.inspectorSubtitle.textContent = `${ws.branch_name || '目录快照'}${portText}`;
    el.refreshDiffBtn.classList.remove('hidden');

    const diffPayload = state.diffByWorkspace.get(ws.id);
    const isLoadingDiff = state.diffRequests.has(ws.id);
    const statusFiles = extractStatusFiles(diffPayload || ws);
    const diffText = extractDiffText(diffPayload);
    const diffStats = summarizeDiffLines(diffText);
    const aheadCommits = diffPayload?.commits_ahead ?? diffPayload?.ahead_commits ?? null;
    const wsStatus = String(ws.status || 'active').toLowerCase();
    const wsMode = String(ws.mode || 'git_clone').toLowerCase();
    const isCleaned = wsStatus === 'cleaned';
    const preview = state.mergePreviewByWorkspace.get(ws.id);
    const banner = state.inspectorBannerByWorkspace.get(ws.id);

    el.inspectorBody.innerHTML = `
      ${renderWorkerControl(worker)}
      ${renderLeftoverControl(worker)}
      <!-- 工作区元数据 -->
      <div class="inspector-section">
        <div class="inspector-kv-list">
          <div class="kv-key">成员状态</div>
          <div class="kv-val">
            <span class="mono">${escapeHtml(workerHandle)}</span>
            ${statusPill}
          </div>
          ${renderInspectorModelRows(worker)}
          <div class="kv-key">工作区</div>
          <div class="kv-val">
            <span class="pill-badge tint-primary">${escapeHtml(labelWsMode(wsMode))}</span>
            <span class="pill-badge ${getWsStatusTone(wsStatus)}">${escapeHtml(labelWsStatus(wsStatus))}</span>
          </div>
          <div class="kv-key">本地路径</div>
          <div class="kv-val mono">
            <span>${escapeHtml(ws.path || '—')}</span>
            ${ws.path ? `<button type="button" class="btn btn-ghost btn-xs" data-action="copy-path" data-path="${escapeHtml(ws.path)}">复制</button>` : ''}
          </div>
          <div class="kv-key">Git 分支</div>
          <div class="kv-val mono">${escapeHtml(ws.branch_name || '（目录快照）')}</div>
          <div class="kv-key">验证端口</div>
          <div class="kv-val mono tabular">${ws.assigned_port ? escapeHtml(ws.assigned_port) : '—'}</div>
          <div class="kv-key">基线提交</div>
          <div class="kv-val mono">${escapeHtml(ws.base_commit ? shortId(ws.base_commit) : '—')}</div>
        </div>
      </div>
      ${renderInspectorSubagentsSection(worker)}

      <!-- 仅保留 4 类安全操作 -->
      <div class="inspector-section">
        <div class="inspector-section-head">
          <span class="inspector-section-title">安全操作</span>
          <span class="pill-badge tint-muted">只读 / 受守卫保护</span>
        </div>
        <div class="actions-grid">
          <button type="button" class="btn btn-accent" data-action="merge-preview" data-workspace-id="${escapeHtml(ws.id)}" ${state.actionBusy || isCleaned ? 'disabled' : ''}>
            合并冲突预检
          </button>
          <button type="button" class="btn btn-secondary" data-action="open-explorer" data-workspace-id="${escapeHtml(ws.id)}" ${state.actionBusy || isCleaned ? 'disabled' : ''}>
            打开本地目录
          </button>
          <button type="button" class="btn btn-warning" data-action="status-stopped" data-worker-id="${escapeHtml(worker.id)}" ${controlDisabled ? 'disabled' : ''}>
            请求暂停
          </button>
          <button type="button" class="btn btn-danger-outline" data-action="status-killed" data-worker-id="${escapeHtml(worker.id)}" ${controlDisabled ? 'disabled' : ''}>
            请求结束任务
          </button>
        </div>
        <button
          type="button"
          class="btn ${wsStatus === 'merged' ? 'btn-success-outline' : 'btn-danger-outline'}"
          data-action="cleanup-workspace"
          data-workspace-id="${escapeHtml(ws.id)}"
          ${state.actionBusy || isCleaned ? 'disabled' : ''}
          title="受服务端安全守卫保护：仅在工作区状态为已合入且目录干净时允许清理"
        >
          ${isCleaned ? '工作区已清理' : (wsStatus === 'merged' ? '清理已合入工作区' : '清理已合入工作区（安全守卫：需先合入）')}
        </button>
        <div class="actions-note">
          手动状态标记仅更新调度状态并完整保留磁盘文件；工作区清理受服务端守卫保护，未合入或仍有未提交改动时将返回 HTTP 409 拦截。
        </div>
      </div>

      ${
        banner
          ? `<div class="banner banner-${escapeHtml(banner.variant || 'danger')}">
               <div class="banner-header">
                 <span>${escapeHtml(banner.title)}</span>
                 <button type="button" class="btn btn-ghost btn-xs" data-action="dismiss-banner" data-workspace-id="${escapeHtml(ws.id)}">关闭</button>
               </div>
               <div>${escapeHtml(banner.message)}</div>
             </div>`
          : ''
      }

      ${renderMergePreviewBanner(preview)}

      <!-- 变更文件列表 -->
      <div class="inspector-section">
        <div class="inspector-section-head">
          <span class="inspector-section-title">变更文件状态</span>
          <div class="tp-meta">
            ${aheadCommits !== null ? `<span class="pill-badge tint-muted tabular">领先 ${escapeHtml(aheadCommits)} 个提交</span>` : ''}
            <span class="pill-badge ${statusFiles.length > 0 ? 'tint-warning' : 'tint-muted'} tabular">${diffPayload ? `${statusFiles.length} 个文件` : '尚未检查'}</span>
          </div>
        </div>
        ${
          isLoadingDiff && !diffPayload
            ? '<div class="empty-state">正在加载工作区文件状态...</div>'
            : !diffPayload
              ? `<div class="empty-state">${escapeHtml(state.diffErrors.get(ws.id) ? `检查失败：${state.diffErrors.get(ws.id)}。请重新加载。` : '尚未检查工作区变更。')}</div>`
            : statusFiles.length === 0
              ? '<div class="empty-state">工作树干净（无已修改或未跟踪文件）。</div>'
              : `<div class="status-files-list">
                  ${statusFiles
                    .map((f) => {
                      const code = f.code || 'M';
                      const codeCls = code === '??' ? 'git-code-untracked' : `git-code-${escapeHtml(code[0])}`;
                      return `
                        <div class="status-file-row">
                          <span class="git-code ${codeCls}">${escapeHtml(code)}</span>
                          <span>${escapeHtml(f.path)}</span>
                        </div>
                      `;
                    })
                    .join('')}
                </div>`
        }
      </div>

      <!-- 代码变更差异（Diff） -->
      <div class="inspector-section">
        <div class="inspector-section-head">
          <span class="inspector-section-title">代码变更差异（Diff）</span>
          <div class="tp-meta">
            ${diffText.trim() ? `<span class="muted-caption mono tabular">+${diffStats.added} / -${diffStats.deleted}</span>` : ''}
            <button type="button" class="btn btn-ghost btn-xs" data-action="toggle-diff-wrap">
              ${state.diffWrap ? '取消换行' : '自动换行'}
            </button>
            <button type="button" class="btn btn-ghost btn-xs" data-action="reload-diff" data-workspace-id="${escapeHtml(ws.id)}">
              重新加载
            </button>
          </div>
        </div>
        <div class="diff-box">
          ${
            isLoadingDiff && !diffPayload
              ? '<div class="empty-state">正在加载 Diff...</div>'
              : !diffPayload ? '<div class="empty-state">尚未取得 Diff。</div>' : renderUnifiedDiff(diffText)
          }
        </div>
      </div>
    `;
    restoreInspectorFocus(focusedSelector);
  }

  function renderAll() {
    updateTopRunControls();
    renderTabCounts();
    renderTaskPacket();
    renderOverview();
    renderWorkers();
    renderChannelControls();
    renderMentionFilterOptions();
    renderBoardFeed();
    renderGraph();
    renderInspector();
  }

  // ---------- 交互处理 ----------

  function openExportMenu(last = false) {
    el.exportMenu.classList.remove('hidden');
    el.exportMenuBtn.setAttribute('aria-expanded', 'true');
    const items = Array.from(el.exportMenu.querySelectorAll('[role="menuitem"]:not(:disabled)'));
    items[last ? items.length - 1 : 0].focus();
  }

  function closeExportMenu(returnFocus = false) {
    el.exportMenu.classList.add('hidden');
    el.exportMenuBtn.setAttribute('aria-expanded', 'false');
    if (returnFocus) el.exportMenuBtn.focus();
  }

  async function handleHumanSubmit(evt) {
    evt.preventDefault();
    if (!state.selectedRunId || state.loadState !== 'ready' || state.sending) return;
    const version = state.contextVersion;
    const runId = state.selectedRunId;
    const draft = el.humanMessageInput.value;
    const mentionDraft = el.humanMentionCustom.value;

    const rawChannel =
      el.humanChannelSelect.value === '__custom__'
        ? el.humanChannelCustom.value.trim()
        : el.humanChannelSelect.value;
    const channel = normalizeChannel(rawChannel || 'human');
    let bodyMd = el.humanMessageInput.value.trim();
    if (!bodyMd) {
      showToast('内容为空', '请先输入需要发送的人工干预指令或消息。', 'warning', 3000);
      return;
    }

    const mentions = [];
    const selectMention = normalizeHandle(el.humanMentionSelect.value);
    const customMention = normalizeHandle(el.humanMentionCustom.value);
    if (selectMention) mentions.push(selectMention);
    if (customMention && !mentions.includes(customMention)) mentions.push(customMention);

    for (const m of mentions) {
      const token = `@${m}`;
      if (!bodyMd.includes(token)) {
        bodyMd = `${token} ${bodyMd}`;
      }
    }

    state.sending = true;
    el.humanSendBtn.disabled = true;
    try {
      const resp = await apiRequest(`/api/runs/${encodeURIComponent(runId)}/human-message`, {
        method: 'POST',
        body: JSON.stringify({
          channel,
          body_md: bodyMd,
          mentions,
        }),
      });
      if (version !== state.contextVersion) return;
      if (el.humanMessageInput.value === draft) el.humanMessageInput.value = '';
      if (el.humanMentionCustom.value === mentionDraft) el.humanMentionCustom.value = '';
      const postedMsg = resp?.message || (resp?.seq ? resp : null);
      if (postedMsg && postedMsg.seq !== undefined) {
        upsertBoardMessage(postedMsg);
      } else {
        await refreshSnapshot(state.selectedRunId, { silent: true });
      }
      if (version !== state.contextVersion) return;
      showToast('人工消息已发送', `已投递至「${labelChannel(channel)}」频道`, 'success', 2500);
    } catch (err) {
      if (version === state.contextVersion) showToast('发送人工消息失败', err.message, 'error');
    } finally {
      if (version === state.contextVersion) { state.sending = false; updateTopRunControls(); }
    }
  }

  async function handleExport(format) {
    if (!state.selectedRunId) return;
    closeExportMenu(true);
    const url = `/api/runs/${encodeURIComponent(state.selectedRunId)}/export?format=${encodeURIComponent(format)}`;
    try {
      const res = await fetch(url);
      if (!res.ok) {
        const text = await res.text().catch(() => res.statusText);
        throw new Error(text || `HTTP ${res.status}`);
      }
      const blob = await res.blob();
      const cd = res.headers.get('content-disposition') || '';
      const filenameMatch = cd.match(/filename="?([^"]+)"?/i);
      const ext = format === 'json' ? 'json' : 'md';
      const filename = filenameMatch ? filenameMatch[1] : `tri-orchestrator-run-${shortId(state.selectedRunId)}.${ext}`;

      const objectUrl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = objectUrl;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(objectUrl);

      showToast('报告导出成功', filename, 'success', 3000);
    } catch (err) {
      showToast(`导出 ${extLabel(format)} 报告失败`, err.message, 'error');
    }
  }

  function extLabel(fmt) {
    return fmt === 'json' ? 'JSON' : 'Markdown';
  }

  async function runInspectorAction(action, targetEl) {
    const version = state.contextVersion;
    const workspaceId = targetEl.getAttribute('data-workspace-id');
    const workerId = targetEl.getAttribute('data-worker-id');

    if (action === 'copy-path') {
      const p = targetEl.getAttribute('data-path') || '';
      try {
        await navigator.clipboard.writeText(p);
        showToast('路径已复制', p, 'success', 2000);
      } catch {
        showToast('复制失败', p, 'warning', 3000);
      }
      return;
    }

    if (action === 'toggle-diff-wrap') {
      state.diffWrap = !state.diffWrap;
      renderInspector();
      return;
    }

    if (action === 'reload-diff' && workspaceId) {
      await loadWorkspaceDiff(workspaceId);
      return;
    }

    if (action === 'dismiss-banner' && workspaceId) {
      state.inspectorBannerByWorkspace.delete(workspaceId);
      renderInspector();
      return;
    }

    if (action === 'mark-ended-stopped' && workerId) {
      await markEndedRunWorkerStopped(workerId);
      return;
    }

    state.actionBusy = true;
    renderInspector();

    try {
      if (action === 'merge-preview' && workspaceId) {
        const preview = await apiRequest(`/api/workspaces/${encodeURIComponent(workspaceId)}/merge-preview`, {
          method: 'POST',
          body: JSON.stringify({}),
        });
        if (version !== state.contextVersion) return;
        state.mergePreviewByWorkspace.set(workspaceId, preview);
        state.inspectorBannerByWorkspace.delete(workspaceId);
        const p = preview.preview || preview.result || preview;
        const hasConflicts = Boolean(p.has_conflicts || (Array.isArray(p.conflict_files) && p.conflict_files.length > 0));
        showToast(
          hasConflicts ? '合并预检发现冲突' : '合并预检无冲突',
          hasConflicts ? '请在右侧工作区检查器查看冲突文件列表。' : '当前分支可安全合入目标分支。',
          hasConflicts ? 'warning' : 'success'
        );
      } else if ((action === 'status-stopped' || action === 'status-killed') && workerId) {
        const nextStatus = action === 'status-stopped' ? 'stopped' : 'killed';
        const resp = await apiRequest(`/api/workers/${encodeURIComponent(workerId)}/status`, {
          method: 'POST',
          body: JSON.stringify({ status: nextStatus }),
        });
        if (version !== state.contextVersion) return;
        acceptControlResponse(resp, workerId, nextStatus);
        showToast('控制请求待处理', '等待协调者调用原生中断工具并返回执行回执；成员状态尚未改变。', 'warning');
      } else if (action === 'cleanup-workspace' && workspaceId) {
        try {
          const resp = await apiRequest(`/api/workspaces/${encodeURIComponent(workspaceId)}/cleanup`, {
            method: 'POST',
            body: JSON.stringify({}),
          });
          if (version !== state.contextVersion) return;
          state.inspectorBannerByWorkspace.set(workspaceId, {
            variant: 'success',
            title: '工作区已清理',
            message: resp?.message || '已安全清理合入且干净的隔离工作区目录。',
          });
          if (resp?.workspace) {
            upsertWorkspace(resp.workspace);
          } else {
            const ws = state.workspaces.find((item) => String(item.id) === String(workspaceId));
            if (ws) upsertWorkspace({ ...ws, status: 'cleaned' });
          }
          showToast('工作区清理成功', '已安全移除已合入且无残留修改的工作区目录。', 'success');
        } catch (err) {
          const isConflict = err.status === 409;
          if (version !== state.contextVersion) return;
          state.inspectorBannerByWorkspace.set(workspaceId, {
            variant: isConflict ? 'warning' : 'danger',
            title: isConflict ? '清理被安全守卫拦截（HTTP 409）' : `清理失败（HTTP ${err.status || '错误'}）`,
            message: err.message || '服务端拒绝清理该工作区。',
          });
          showToast(
            isConflict ? '安全守卫拦截清理（HTTP 409）' : '清理工作区失败',
            err.message,
            isConflict ? 'warning' : 'error',
            7000
          );
        }
      } else if (action === 'open-explorer' && workspaceId) {
        const resp = await apiRequest(`/api/workspaces/${encodeURIComponent(workspaceId)}/open-explorer`, {
          method: 'POST',
          body: JSON.stringify({}),
        });
        if (version !== state.contextVersion) return;
        if (resp.status === 'accepted') {
          showToast('已提交打开请求', resp.path, 'success', 3000);
        } else if (resp.status === 'pending') {
          showToast('尚未确认目录打开结果', '本地文件管理器尚未返回结果，请在桌面查看。', 'info');
        } else {
          throw new Error('服务端未返回打开请求的处理状态。');
        }
      }
    } catch (err) {
      if (version !== state.contextVersion) return;
      showToast('操作执行失败', err.message, 'error');
      // A refused stop/kill usually means this view is stale (e.g. the run already ended): resync it.
      if ((action === 'status-stopped' || action === 'status-killed') &&
          (err.status === 400 || err.status === 409) && state.selectedRunId) {
        void refreshSnapshot(state.selectedRunId, { silent: true });
      }
    } finally {
      if (version !== state.contextVersion) return;
      state.actionBusy = false;
      renderWorkers();
      renderInspector();
    }
  }

  async function selectWorkerAndOpenInspector(workerId) {
    if (!workerId) return;
    state.selectedWorkerId = workerId;
    setInspectorOpen(true);
    renderWorkers();
    renderInspector();
    el.inspectorTitle.focus();

    const worker = state.workers.find((w) => String(w.id) === String(workerId));
    const ws = getWorkerWorkspace(worker);
    if (ws && ws.status !== 'cleaned') {
      await loadWorkspaceDiff(ws.id);
    }
  }

  // ---------- 存储与清理管理面板 ----------

  function renderStorageBadge() {
    if (!el.storageManageBtn || !el.storageManageBadge) return;
    const report = state.storageReport;
    if (!report || typeof report !== 'object') {
      el.storageManageBadge.textContent = '';
      el.storageManageBadge.classList.add('hidden');
      el.storageManageBtn.classList.remove('has-cleanable', 'has-dirty', 'is-highlighted');
      el.storageManageBtn.title = '查看运行时存储占用并清理安全缓存与已合入工作区';
      return;
    }

    const totalBytes = Number(report.total_bytes ?? 0);
    const ws = report.workspaces || {};
    const cleanableBytes = Number(ws.cleanable_bytes ?? 0);
    const cleanableCount = Number(ws.cleanable_count ?? 0);
    const dirtyCount = Number(ws.dirty_review_count ?? 0);
    const hasCleanable = cleanableBytes > 0 || cleanableCount > 0;
    const hasDirty = dirtyCount > 0;
    const highlighted = hasCleanable || hasDirty;

    el.storageManageBtn.classList.toggle('has-cleanable', hasCleanable && !hasDirty);
    el.storageManageBtn.classList.toggle('has-dirty', hasDirty);
    el.storageManageBtn.classList.toggle('is-highlighted', highlighted);

    let badgeText = formatBytes(totalBytes);
    if (hasDirty && hasCleanable) {
      badgeText = `${formatBytes(cleanableBytes)} · ${dirtyCount} 待核查`;
    } else if (hasDirty) {
      badgeText = `${formatBytes(totalBytes)} · ${dirtyCount} 待核查`;
    } else if (hasCleanable) {
      badgeText = `可清 ${formatBytes(cleanableBytes)}`;
    }

    el.storageManageBadge.textContent = badgeText;
    el.storageManageBadge.className = `storage-btn-badge tabular${hasDirty ? ' is-dirty' : hasCleanable ? ' is-cleanable' : ''}`;
    el.storageManageBadge.classList.remove('hidden');

    const titleParts = [
      `总占用 ${formatBytes(totalBytes)}`,
      hasCleanable ? `可安全清理 ${formatBytes(cleanableBytes)}（${cleanableCount} 个工作区）` : '暂无可清理工作区',
      hasDirty ? `含未合入变更待核查 ${dirtyCount} 个` : '',
    ].filter(Boolean);
    el.storageManageBtn.title = titleParts.join(' · ');
  }

  function describePrunedUpgradeBackups(pruned) {
    const count = Array.isArray(pruned) ? pruned.length : 0;
    if (count === 0) return '';
    return `已删除过期的升级备份 ${count} 个（升级前的数据库副本；此后回退只能用 upgrade.py downgrade）`;
  }

  function renderStorageModal() {
    renderStorageBadge();
    if (!el.storageModalBody) return;

    const report = state.storageReport;
    if (el.storageTotalPill) {
      if (report && typeof report === 'object') {
        el.storageTotalPill.textContent = `总占用 ${formatBytes(report.total_bytes ?? 0)}`;
        el.storageTotalPill.classList.remove('hidden');
      } else {
        el.storageTotalPill.textContent = '';
        el.storageTotalPill.classList.add('hidden');
      }
    }

    if (el.storageRefreshBtn) {
      el.storageRefreshBtn.disabled = state.storageLoading || state.storageGcBusy;
      el.storageRefreshBtn.textContent = state.storageLoading ? '刷新中...' : '刷新';
    }

    if (el.storageGcBtn) {
      el.storageGcBtn.disabled = state.storageLoading || state.storageGcBusy || !report;
      el.storageGcBtn.textContent = state.storageGcBusy ? '清理中...' : '立即清理安全缓存与已合入工作区';
    }

    if (state.storageLoading && !report) {
      el.storageModalBody.innerHTML = '<div class="empty-state">正在扫描运行时数据目录与隔离工作区占用…</div>';
      return;
    }

    const banners = [];
    if (state.storageLoadError) {
      banners.push(`
        <div class="banner banner-danger" role="alert">
          <div class="banner-header"><span>获取存储占用失败</span></div>
          <div>${escapeHtml(state.storageLoadError)}</div>
        </div>
      `);
    }
    if (state.storageGcError) {
      banners.push(`
        <div class="banner banner-danger" role="alert">
          <div class="banner-header"><span>执行安全清理失败</span></div>
          <div>${escapeHtml(state.storageGcError)}</div>
        </div>
      `);
    }
    if (state.storageGcResult) {
      const res = state.storageGcResult;
      const freed = Number(res.freed_bytes ?? 0);
      const cleanedResults = Array.isArray(res.cleaned_results) ? res.cleaned_results.length : 0;
      const cleanedWs = Array.isArray(res.cleaned_workspaces) ? res.cleaned_workspaces.length : 0;
      const skippedDirty = Array.isArray(res.skipped_dirty_workspaces) ? res.skipped_dirty_workspaces : [];
      const variant = skippedDirty.length > 0 ? 'warning' : 'success';
      const summaryParts = [
        `已清理结果缓存 ${cleanedResults} 项`,
        `已清理安全工作区 ${cleanedWs} 个`,
        skippedDirty.length > 0 ? `已跳过待核查工作区 ${skippedDirty.length} 个（保留磁盘文件待核查）` : '',
        describePrunedUpgradeBackups(res.pruned_upgrade_backups),
      ].filter(Boolean);
      banners.push(`
        <div class="banner banner-${variant}" role="status">
          <div class="banner-header">
            <span>本次清理已释放 ${escapeHtml(formatBytesDetailed(freed))}</span>
            <button type="button" class="btn btn-ghost btn-xs" data-storage-action="dismiss-gc-banner">关闭</button>
          </div>
          <div>${escapeHtml(summaryParts.join(' · '))}</div>
        </div>
      `);
    }

    if (!report || typeof report !== 'object') {
      el.storageModalBody.innerHTML = banners.join('') || '<div class="empty-state">暂未获取到存储占用报告，请点击“刷新”重试。</div>';
      return;
    }

    const runtime = report.runtime || {};
    const wsSummary = report.workspaces || {};
    const rawItems = Array.isArray(wsSummary.items) ? wsSummary.items : [];
    const items = [...rawItems].sort((a, b) => {
      const oa = getStorageCategoryMeta(a.category).order;
      const ob = getStorageCategoryMeta(b.category).order;
      if (oa !== ob) return oa - ob;
      return Number(b.bytes ?? 0) - Number(a.bytes ?? 0);
    });

    const dataDir = report.data_dir || '';
    const runtimeHtml = `
      <section class="storage-section" aria-label="运行时数据目录占用">
        <div class="storage-section-head">
          <div class="storage-section-title-group">
            <h3 class="storage-section-title">运行时数据目录（data_dir）</h3>
            ${dataDir ? `<code class="storage-path-inline mono" title="${escapeHtml(dataDir)}">${escapeHtml(dataDir)}</code>` : ''}
            ${dataDir ? `<button type="button" class="btn btn-ghost btn-xs" data-storage-action="copy-path" data-path="${escapeHtml(dataDir)}">复制</button>` : ''}
          </div>
          <span class="pill-badge tint-muted tabular">总计 ${escapeHtml(formatBytes(runtime.total_bytes ?? 0))}</span>
        </div>
        <div class="storage-metrics-grid">
          <div class="storage-metric-card">
            <div class="storage-metric-label">SQLite 状态库（state.db）</div>
            <div class="storage-metric-value mono tabular">${escapeHtml(formatBytes(runtime.state_db_bytes ?? 0))}</div>
            <div class="storage-metric-sub">任务、成员与消息板元数据</div>
          </div>
          <div class="storage-metric-card">
            <div class="storage-metric-label">大结果缓存（results/）</div>
            <div class="storage-metric-value mono tabular">${escapeHtml(formatBytes(runtime.results_bytes ?? 0))}</div>
            <div class="storage-metric-sub tabular">${escapeHtml(String(runtime.results_count ?? 0))} 个缓存文件</div>
          </div>
          <div class="storage-metric-card">
            <div class="storage-metric-label">运行日志（logs/）</div>
            <div class="storage-metric-value mono tabular">${escapeHtml(formatBytes(runtime.logs_bytes ?? 0))}</div>
            <div class="storage-metric-sub">守护进程与子任务日志</div>
          </div>
          <div class="storage-metric-card">
            <div class="storage-metric-label">验收回执（receipts/）</div>
            <div class="storage-metric-value mono tabular">${escapeHtml(formatBytes(runtime.receipts_bytes ?? 0))}</div>
            <div class="storage-metric-sub">工作流验收与归档记录</div>
          </div>
          ${runtime.upgrade_backups_bytes != null ? `
          <div class="storage-metric-card">
            <div class="storage-metric-label">升级备份（backups/）</div>
            <div class="storage-metric-value mono tabular">${escapeHtml(formatBytes(runtime.upgrade_backups_bytes ?? 0))}</div>
            <div class="storage-metric-sub">数据库升级前的完整副本，可用于回退；保留期满后由清理自动删除</div>
          </div>` : ''}
          <div class="storage-metric-card">
            <div class="storage-metric-label">其他顶层文件和目录（只读盘点）</div>
            <div class="storage-metric-value mono tabular">${escapeHtml(formatBytes(runtime.unaccounted_bytes ?? 0))}</div>
            <details><summary>查看明细</summary><ul>${(runtime.unaccounted_items || []).map(i => `<li>${escapeHtml(i.name)} · ${escapeHtml(formatBytes(i.bytes))}</li>`).join('')}</ul></details>
          </div>
        </div>
      </section>
    `;

    const wsItemsHtml = items.length === 0
      ? '<div class="empty-state">当前无磁盘残留的隔离工作区目录。</div>'
      : `<div class="storage-ws-list" role="list">
          ${items.map((item) => {
            const cat = String(item.category || '').toLowerCase();
            const catMeta = getStorageCategoryMeta(cat);
            const added = Number(item.added_count ?? 0);
            const modified = Number(item.modified_count ?? 0);
            const exists = item.exists !== false;
            const workerLabel = item.worker_name ? `@${normalizeHandle(item.worker_name)}` : '未命名成员';
            const modeLabel = labelWsMode(item.mode);
            const wsStatusLabel = labelWsStatus(item.status);
            const runStatusLabel = labelRunStatus(item.run_status);
            const isDirty = cat === 'dirty_review';
            const changeBadges = (added > 0 || modified > 0)
              ? `<span class="chip-tag ${isDirty ? 'tint-warning' : 'tint-muted'} mono tabular">新增 ${escapeHtml(String(added))} · 修改 ${escapeHtml(String(modified))}</span>`
              : '';

            return `
              <article class="storage-ws-item ${isDirty ? 'is-dirty-review' : ''}" role="listitem" data-workspace-id="${escapeHtml(item.workspace_id || '')}" data-category="${escapeHtml(cat)}">
                <div class="storage-ws-row-top">
                  <div class="storage-ws-badges">
                    <span class="pill-badge ${catMeta.tone}">${escapeHtml(isDirty && (added || modified) ? '含未合入变更待核查' : catMeta.label)}</span>
                    <span class="storage-ws-worker mono">${escapeHtml(workerLabel)}</span>
                    <span class="chip-tag tint-muted">${escapeHtml(modeLabel)}</span>
                    <span class="chip-tag ${getWsStatusTone(item.status)}">${escapeHtml(wsStatusLabel)}</span>
                    ${changeBadges}
                    ${!exists ? '<span class="chip-tag tint-muted">目录已不存在</span>' : ''}
                  </div>
                  <div class="storage-ws-size mono tabular">${escapeHtml(formatBytes(item.bytes ?? 0))}</div>
                </div>
                <div class="storage-ws-path-row">
                  <span class="storage-ws-path mono" title="${escapeHtml(item.path || '')}">${escapeHtml(item.path || '—')}</span>
                  ${item.path ? `<button type="button" class="btn btn-ghost btn-xs" data-storage-action="copy-path" data-path="${escapeHtml(item.path)}">复制路径</button>` : ''}
                </div>
                <div class="storage-ws-meta">
                  <span class="mono">run ${escapeHtml(shortId(item.run_id || ''))}（${escapeHtml(runStatusLabel)}）</span>
                  ${item.reason ? `<span>${escapeHtml(item.reason)}</span>` : ''}
                  ${isDirty ? '<span class="storage-dirty-note">不自动删除，请先核查上述原因</span>' : ''}
                  ${cat === 'discardable' ? `<span>从未合入且与基线完全一致；作废前会再次核对。</span><button type="button" class="btn btn-ghost btn-xs" data-storage-action="discard-workspace" data-workspace-id="${escapeHtml(item.workspace_id || '')}" ${state.storageDiscardBusy ? 'disabled' : ''}>作废</button>` : ''}
                </div>
              </article>
            `;
          }).join('')}
        </div>`;

    const workspacesHtml = `
      <section class="storage-section" aria-label="隔离工作区占用">
        <div class="storage-section-head">
          <div class="storage-section-title-group">
            <h3 class="storage-section-title">隔离工作区（.swarm-workspaces）</h3>
            <span class="pill-badge tint-success tabular">可安全清理 ${escapeHtml(String(wsSummary.cleanable_count ?? 0))}（${escapeHtml(formatBytes(wsSummary.cleanable_bytes ?? 0))}）</span>
            <span class="pill-badge ${Number(wsSummary.dirty_review_count ?? 0) > 0 ? 'tint-warning' : 'tint-muted'} tabular">待核查 ${escapeHtml(String(wsSummary.dirty_review_count ?? 0))}</span>
            <span class="pill-badge ${Number(wsSummary.discardable_count ?? 0) > 0 ? 'tint-cyan' : 'tint-muted'} tabular">可作废 ${escapeHtml(String(wsSummary.discardable_count ?? 0))}（${escapeHtml(formatBytes(wsSummary.discardable_bytes ?? 0))}）</span>
            <span class="pill-badge tint-primary tabular">进行中 ${escapeHtml(String(wsSummary.active_count ?? 0))}</span>
          </div>
          <span class="pill-badge tint-muted tabular">总计 ${escapeHtml(formatBytes(wsSummary.total_bytes ?? 0))}</span>
        </div>
        ${wsItemsHtml}
      </section>
    `;

    el.storageModalBody.innerHTML = `${banners.join('')}${runtimeHtml}${workspacesHtml}`;
  }

  async function loadStorageReport(opts = {}) {
    if (state.storageLoading) {
      state.storageRefreshQueued = true;
      return state.storageReport;
    }
    const reqVersion = ++state.storageRequestVersion;
    state.storageLoading = true;
    if (!opts.silent) {
      state.storageLoadError = '';
    }
    if (state.storageModalOpen) {
      renderStorageModal();
    }
    try {
      const data = await apiRequest('/api/storage');
      if (reqVersion !== state.storageRequestVersion) return null;
      if (data && typeof data === 'object') {
        state.storageReport = data;
        state.storageLoadError = '';
      }
      return data;
    } catch (err) {
      if (reqVersion !== state.storageRequestVersion) return null;
      if (!opts.silent || state.storageModalOpen) {
        state.storageLoadError = err.message;
      }
      return null;
    } finally {
      state.storageLoading = false;
      renderStorageBadge();
      if (state.storageModalOpen) {
        renderStorageModal();
      }
      if (state.storageRefreshQueued) {
        state.storageRefreshQueued = false;
        void loadStorageReport({ silent: true });
      }
    }
  }

  async function runStorageGc() {
    if (state.storageGcBusy || state.storageLoading) return null;
    state.storageGcBusy = true;
    state.storageGcError = '';
    if (state.storageModalOpen) {
      renderStorageModal();
    }
    try {
      const resp = await apiRequest('/api/storage/gc', {
        method: 'POST',
        body: JSON.stringify({
          clean_results: true,
          clean_workspaces: true,
          include_all_completed: true,
          dry_run: false,
        }),
      });
      state.storageGcResult = resp;
      if (resp && resp.report_after && typeof resp.report_after === 'object') {
        state.storageReport = resp.report_after;
        state.storageLoadError = '';
      } else {
        await loadStorageReport({ silent: false });
      }
      const freed = Number(resp?.freed_bytes ?? 0);
      const prunedNote = describePrunedUpgradeBackups(resp?.pruned_upgrade_backups);
      showToast('存储清理完成', `本次已释放 ${formatBytesDetailed(freed)}${prunedNote ? ` · ${prunedNote}` : ''}`, 'success', prunedNote ? 8000 : 4500);
      return resp;
    } catch (err) {
      state.storageGcError = err.message;
      showToast('存储清理失败', err.message, 'error', 6000);
      return null;
    } finally {
      state.storageGcBusy = false;
      renderStorageBadge();
      if (state.storageModalOpen) {
        renderStorageModal();
      }
    }
  }

  async function discardStorageWorkspace(workspaceId) {
    if (!workspaceId || state.storageDiscardBusy) return null;
    const ok = window.confirm(`确认作废工作区 ${workspaceId}？

仅当它从未合入、与基线完全一致、相关原生动作已对账且作者不在工作时才会删除目录；服务端会再次核对，任何改动都会被拒绝。此操作不可撤销。`);
    if (!ok) return null;
    state.storageDiscardBusy = true;
    if (state.storageModalOpen) renderStorageModal();
    try {
      const resp = await apiRequest(`/api/workspaces/${encodeURIComponent(workspaceId)}/discard`, {
        method: 'POST',
        body: JSON.stringify({ confirm: true, reason: '控制台存储面板人工确认作废' }),
      });
      if (resp?.workspace) upsertWorkspace(resp.workspace);
      showToast('工作区已作废', resp?.reason || '已删除从未合入且无改动的工作区目录。', 'success', 4000);
      return resp;
    } catch (err) {
      showToast(err.status === 409 ? '作废被安全守卫拦截' : '作废失败', err.message, err.status === 409 ? 'warning' : 'error', 6000);
      return null;
    } finally {
      state.storageDiscardBusy = false;
      await loadStorageReport({ silent: false });
    }
  }

  function openStorageModal() {
    setProjectPopoverOpen(false);
    closeExportMenu(false);
    if (state.cmdPaletteOpen) closeCommandPalette(false);
    if (!state.storageModalOpen) {
      state.storageReturnFocus = document.activeElement;
    }
    state.storageModalOpen = true;
    state.storageLoadError = '';
    el.storageManageBtn?.setAttribute('aria-expanded', 'true');
    el.storageManageBtn?.classList.add('active');
    el.storageModalBackdrop?.setAttribute('aria-hidden', 'false');
    el.storageModalBackdrop?.classList.remove('hidden');
    renderStorageModal();
    el.storageModalTitle?.focus();
    void loadStorageReport();
  }

  function closeStorageModal(returnFocus = true) {
    if (!state.storageModalOpen) return;
    state.storageModalOpen = false;
    el.storageManageBtn?.setAttribute('aria-expanded', 'false');
    el.storageManageBtn?.classList.remove('active');
    el.storageModalBackdrop?.setAttribute('aria-hidden', 'true');
    el.storageModalBackdrop?.classList.add('hidden');
    if (returnFocus) {
      const target = state.storageReturnFocus?.isConnected ? state.storageReturnFocus : el.storageManageBtn;
      target?.focus();
    }
    state.storageReturnFocus = null;
  }

  // ---------- 活跃任务归档 / 结束确认弹窗 ----------

  function renderRunStatusModal() {
    if (!el.runStatusModalBody) return;
    const snap = state.runStatusSnapshot || {};
    const run = snap.run || findKnownRunById(state.runStatusTargetRunId) || { id: state.runStatusTargetRunId, status: 'active' };
    const nextStatus = state.runStatusNextStatus === 'failed' ? 'failed' : 'archived';
    const nextLabel = nextStatus === 'failed' ? '已失败' : '已归档';

    if (el.runStatusModalTitle) {
      el.runStatusModalTitle.textContent = nextStatus === 'failed' ? '标记任务为失败' : '归档 / 结束活跃任务';
    }
    if (el.runStatusConfirmBtn) {
      el.runStatusConfirmBtn.textContent = state.runStatusSubmitting
        ? '提交中...'
        : nextStatus === 'failed'
          ? '确认标记为失败'
          : '确认归档任务';
      el.runStatusConfirmBtn.className = `btn ${nextStatus === 'failed' ? 'btn-danger-outline' : 'btn-warning'}`;
      el.runStatusConfirmBtn.disabled = Boolean(
        state.runStatusLoading ||
        state.runStatusLoadError ||
        state.runStatusSubmitting ||
        !state.runStatusDoubleConfirm ||
        !state.runStatusTargetRunId
      );
    }
    if (el.runStatusCancelBtn) {
      el.runStatusCancelBtn.disabled = Boolean(state.runStatusSubmitting);
    }

    if (state.runStatusLoading) {
      el.runStatusModalBody.innerHTML = '<div class="empty-state">正在加载该任务的残留工作区、活跃成员与待处理控制请求…</div>';
      return;
    }

    if (state.runStatusLoadError) {
      el.runStatusModalBody.innerHTML = `<div role="alert">任务详情未知，请关闭后重新打开核对：${escapeHtml(state.runStatusLoadError)}</div>`;
      return;
    }
    const banners = [];
    if (state.runStatusSubmitError) {
      banners.push(`
        <div class="banner banner-danger" role="alert">
          <div class="banner-header"><span>结束任务失败</span></div>
          <div>${escapeHtml(state.runStatusSubmitError)}</div>
        </div>
      `);
    }

    const workers = Array.isArray(snap.workers) ? snap.workers : [];
    const workingWorkers = workers.filter((w) => String(w.status || '').toLowerCase() === 'working');
    const waitingWorkers = workers.filter((w) => String(w.status || '').toLowerCase() === 'waiting');
    const workspaces = Array.isArray(snap.workspaces) ? snap.workspaces : [];
    const residualWorkspaces = workspaces.filter((ws) => String(ws.status || '').toLowerCase() !== 'cleaned');
    const controls = Array.isArray(snap.control_requests) ? snap.control_requests : [];
    const pendingControls = controls.filter((c) => String(c.status || '').toLowerCase() === 'pending');
    const showForceControls =
      pendingControls.length > 0 ||
      state.runStatusForceResolveControls ||
      /control|控制/i.test(state.runStatusSubmitError || '');

    const summaryHtml = `
      <div class="run-status-summary">
        <div class="run-status-summary-top">
          <strong>${escapeHtml(runTitle(run))}</strong>
          <span class="chip-tag ${getModeTone(run.mode)}">${escapeHtml(labelMode(run.mode))}</span>
          <span class="chip-tag ${getRunStatusTone(run.status)}">${escapeHtml(labelRunStatus(run.status))}</span>
          ${run.session_seq ? `<span class="chip-tag tint-muted mono tabular">#${escapeHtml(run.session_seq)}</span>` : ''}
        </div>
        <div class="muted-caption mono">Run ID: ${escapeHtml(run.id || state.runStatusTargetRunId || '')}${run.session_id ? ` · Session: ${escapeHtml(run.session_id)}` : ''}</div>
      </div>
    `;

    const choiceHtml = `
      <section class="storage-section" aria-label="选择目标终态">
        <h3 class="storage-section-title">目标状态</h3>
        <div class="run-status-choice-group" role="radiogroup" aria-label="目标结束状态">
          <button type="button" class="run-status-choice ${nextStatus === 'archived' ? 'is-selected' : ''}" data-run-status-choice="archived" role="radio" aria-checked="${nextStatus === 'archived'}">
            <span class="run-status-choice-title">归档任务（archived）</span>
            <span class="run-status-choice-desc">解除主会话绑定并收尾待命成员，保留全部历史与未合入工作区。</span>
          </button>
          <button type="button" class="run-status-choice ${nextStatus === 'failed' ? 'is-selected' : ''}" data-run-status-choice="failed" role="radio" aria-checked="${nextStatus === 'failed'}">
            <span class="run-status-choice-title">标记失败（failed）</span>
            <span class="run-status-choice-desc">记录任务失败终止，解除主会话绑定并保留未合入工作区待复盘。</span>
          </button>
        </div>
      </section>
    `;

    const workersHtml = `
      <section class="storage-section" aria-label="仍在执行中的成员">
        <div class="storage-section-head">
          <h3 class="storage-section-title">仍在执行中的成员（working）</h3>
          <span class="pill-badge ${workingWorkers.length > 0 ? 'tint-warning' : 'tint-muted'} tabular">${workingWorkers.length} 名执行中 · ${waitingWorkers.length} 名待命</span>
        </div>
        ${
          workingWorkers.length > 0
            ? `<ul class="run-status-list">
                ${workingWorkers.map((w) => `
                  <li class="run-status-list-item">
                    <div class="run-status-list-item-head">
                      <span class="mono"><strong>@${escapeHtml(normalizeHandle(w.name))}</strong></span>
                      <span class="chip-tag tint-muted">${escapeHtml(labelRole(w.role))}</span>
                      <span class="chip-tag tint-warning">执行中</span>
                      ${w.workspace_id ? `<span class="chip-tag tint-muted mono">${escapeHtml(shortId(w.workspace_id))}</span>` : ''}
                    </div>
                    <div class="muted-caption">${escapeHtml(w.current_task || '未登记当前任务')} · 心跳 ${escapeHtml(formatAge(getHeartbeatAgeSec(w.last_heartbeat_at)))}</div>
                  </li>
                `).join('')}
              </ul>
              <label class="run-status-checkbox is-warning">
                <input type="checkbox" id="runStatusConfirmWorkersStopped" ${state.runStatusConfirmWorkersStopped ? 'checked' : ''} ${state.runStatusSubmitting ? 'disabled' : ''}>
                <span><strong>confirm_workers_stopped</strong>：我已确认宿主中的上述子代理线程已全部停止，允许将其状态一并置为「已暂停（stopped）」。不勾选则保留其 working 状态以防止误删工作区。</span>
              </label>`
            : '<p class="muted-caption">当前无执行中成员；所有待命（waiting）成员将自动置为已暂停（stopped）。</p>'
        }
      </section>
    `;

    const controlsHtml = showForceControls
      ? `
        <section class="storage-section" aria-label="待处理控制请求">
          <div class="storage-section-head">
            <h3 class="storage-section-title">悬空的待处理控制请求（pending worker_controls）</h3>
            <span class="pill-badge tint-warning tabular">${pendingControls.length} 项待处理</span>
          </div>
          ${
            pendingControls.length > 0
              ? `<ul class="run-status-list">
                  ${pendingControls.map((c) => `
                    <li class="run-status-list-item">
                      <div class="run-status-list-item-head">
                        <span class="mono">${escapeHtml(c.id || '')}</span>
                        <span class="chip-tag tint-warning">请求：${escapeHtml(labelWorkerStatus(c.requested_status))}</span>
                        <span class="muted-caption mono">worker ${escapeHtml(c.worker_id || '')}</span>
                      </div>
                    </li>
                  `).join('')}
                </ul>`
              : ''
          }
          <label class="run-status-checkbox is-warning">
            <input type="checkbox" id="runStatusForceResolveControls" ${state.runStatusForceResolveControls ? 'checked' : ''} ${state.runStatusSubmitting ? 'disabled' : ''}>
            <span><strong>force_resolve_controls</strong>：强制将上述待处理控制请求标记为失败并记录审计说明，解除归档/标记失败的阻塞。</span>
          </label>
        </section>
      `
      : '';

    const workspacesHtml = `
      <section class="storage-section" aria-label="残留隔离工作区">
        <div class="storage-section-head">
          <h3 class="storage-section-title">残留隔离工作区</h3>
          <span class="pill-badge ${residualWorkspaces.length > 0 ? 'tint-warning' : 'tint-muted'} tabular">${residualWorkspaces.length} 个未清理</span>
        </div>
        ${
          residualWorkspaces.length > 0
            ? `<ul class="run-status-list">
                ${residualWorkspaces.map((ws) => `
                  <li class="run-status-list-item">
                    <div class="run-status-list-item-head">
                      <span class="mono"><strong>@${escapeHtml(normalizeHandle(ws.worker_name || ''))}</strong></span>
                      <span class="chip-tag tint-muted">${escapeHtml(labelWsMode(ws.mode))}</span>
                      <span class="chip-tag ${getWsStatusTone(ws.status)}">${escapeHtml(labelWsStatus(ws.status))}</span>
                      <span class="muted-caption mono">${escapeHtml(ws.id || '')}</span>
                    </div>
                    <div class="storage-ws-path mono">${escapeHtml(ws.path || '')}</div>
                  </li>
                `).join('')}
              </ul>
              <p class="muted-caption">安全承诺：归档或标记失败绝不会自动删除任何未合入的工作区目录；结束任务后可在「存储与清理」面板中人工核查或安全清理。</p>`
            : '<p class="muted-caption">当前无残留隔离工作区。</p>'
        }
      </section>
    `;

    const reasonAndConfirmHtml = `
      <section class="storage-section" aria-label="结束原因与二次确认">
        <label class="storage-section-title" for="runStatusReasonInput">结束原因（可选）</label>
        <textarea id="runStatusReasonInput" class="run-status-reason" rows="2" placeholder="可选：说明为何归档或终止该任务（如：已另开新轮次 / 仅局部未完成）" ${state.runStatusSubmitting ? 'disabled' : ''}>${escapeHtml(state.runStatusReason)}</textarea>
        <label class="run-status-checkbox is-confirm">
          <input type="checkbox" id="runStatusDoubleConfirm" ${state.runStatusDoubleConfirm ? 'checked' : ''} ${state.runStatusSubmitting ? 'disabled' : ''}>
          <span>我已核对上述残留工作区与成员状态，二次确认将任务「${escapeHtml(runTitle(run))}」设为「${escapeHtml(nextLabel)}」。</span>
        </label>
      </section>
    `;

    el.runStatusModalBody.innerHTML = `${banners.join('')}${summaryHtml}${choiceHtml}${workersHtml}${controlsHtml}${workspacesHtml}${reasonAndConfirmHtml}`;
  }

  async function openRunStatusModal(runId, refresh = false) {
    if (!runId) return;
    setProjectPopoverOpen(false);
    closeExportMenu(false);
    if (state.cmdPaletteOpen) closeCommandPalette(false);
    if (state.storageModalOpen) closeStorageModal(false);

    if (!state.runStatusModalOpen) {
      state.runStatusReturnFocus = document.activeElement;
    }
    const reqVersion = ++state.runStatusRequestVersion;
    state.runStatusModalOpen = true;
    state.runStatusTargetRunId = String(runId);
    state.runStatusNextStatus = 'archived';
    state.runStatusReason = '';
    state.runStatusForceResolveControls = false;
    state.runStatusConfirmWorkersStopped = false;
    state.runStatusDoubleConfirm = false;
    state.runStatusLoadError = '';
    state.runStatusSubmitError = '';
    state.runStatusSubmitting = false;

    el.runArchiveBtn?.setAttribute('aria-expanded', 'true');
    el.runStatusModalBackdrop?.setAttribute('aria-hidden', 'false');
    el.runStatusModalBackdrop?.classList.remove('hidden');

    const sameCurrentRun =
      state.run &&
      String(state.run.id) === String(runId) &&
      state.loadState === 'ready';

    if (sameCurrentRun && !refresh) {
      state.runStatusLoading = false;
      state.runStatusSnapshot = {
        run: state.run,
        workers: state.workers.map((w) => ({ ...w })),
        workspaces: state.workspaces.map((ws) => ({ ...ws })),
        control_requests: state.controlRequests.map((c) => ({ ...c })),
        native_actions: state.nativeActions,
        workflow: state.workflow,
      };
      renderRunStatusModal();
      el.runStatusModalTitle?.focus();
      return;
    }

    state.runStatusLoading = true;
    state.runStatusSnapshot = {
      run: findKnownRunById(runId) || { id: String(runId), status: 'active' },
      workers: [],
      workspaces: [],
      control_requests: [],
    };
    renderRunStatusModal();
    el.runStatusModalTitle?.focus();

    try {
      const snap = await apiRequest(`/api/runs/${encodeURIComponent(runId)}/snapshot`);
      if (reqVersion !== state.runStatusRequestVersion || !state.runStatusModalOpen) return;
      state.runStatusSnapshot = snap;
      state.runStatusLoadError = '';
    } catch (err) {
      if (reqVersion !== state.runStatusRequestVersion || !state.runStatusModalOpen) return;
      state.runStatusLoadError = err.message || '无法加载任务快照';
    } finally {
      if (reqVersion === state.runStatusRequestVersion && state.runStatusModalOpen) {
        state.runStatusLoading = false;
        renderRunStatusModal();
      }
    }
  }

  function closeRunStatusModal(returnFocus = true) {
    if (!state.runStatusModalOpen) return;
    state.runStatusModalOpen = false;
    state.runStatusSubmitting = false;
    state.runStatusRequestVersion += 1;
    el.runArchiveBtn?.setAttribute('aria-expanded', 'false');
    el.runStatusModalBackdrop?.setAttribute('aria-hidden', 'true');
    el.runStatusModalBackdrop?.classList.add('hidden');
    if (returnFocus) {
      const target = state.runStatusReturnFocus?.isConnected ? state.runStatusReturnFocus : el.runArchiveBtn;
      if (target && !target.classList?.contains('hidden')) target.focus();
    }
    state.runStatusReturnFocus = null;
  }

  // 任务已离开 active（本次关闭成功，或提交时发现已被结束）：同步各列表并关闭弹窗。
  function applyEndedRunAndCloseModal(runId, updatedRun) {
    const idx = state.runs.findIndex((r) => String(r.id) === String(runId));
    if (idx >= 0) {
      state.runs[idx] = { ...state.runs[idx], ...updatedRun };
    }
    state.globalActiveRuns = state.globalActiveRuns.filter((r) => String(r.id) !== String(runId));
    if (String(state.selectedRunId) === String(runId) && state.run) {
      applyRunUpdate(updatedRun);
      void refreshSnapshot(runId, { silent: true });
    } else {
      renderRunSelector();
      updateTopRunControls();
    }
    void refreshGlobalSessions();
    closeRunStatusModal(false);
  }

  async function submitRunStatusChange() {
    const runId = state.runStatusTargetRunId;
    if (!runId || state.runStatusSubmitting || state.runStatusLoading || state.runStatusLoadError || !state.runStatusDoubleConfirm) return;
    state.runStatusSubmitting = true;
    state.runStatusSubmitError = '';
    renderRunStatusModal();
    updateTopRunControls();

    const targetStatus = state.runStatusNextStatus === 'failed' ? 'failed' : 'archived';
    const body = {
      status: targetStatus,
      confirm: true,
      force_resolve_controls: Boolean(state.runStatusForceResolveControls),
      confirm_workers_stopped: Boolean(state.runStatusConfirmWorkersStopped),
    };
    const snapshot = state.runStatusSnapshot;
    if (body.confirm_workers_stopped) {
      body.expected_working_workers = Object.fromEntries(snapshot.workers
        .filter((w) => w.status === 'working').map((w) => [w.id, w.updated_at]));
    }
    if (body.force_resolve_controls) {
      body.expected_pending_control_ids = snapshot.control_requests.filter((c) => c.status === 'pending').map((c) => c.id);
    }
    const trimmedReason = String(state.runStatusReason || '').trim();
    if (trimmedReason) {
      body.reason = trimmedReason;
    }

    try {
      const resp = await apiRequest(`/api/runs/${encodeURIComponent(runId)}/status`, {
        method: 'POST',
        body: JSON.stringify(body),
      });
      const updatedRun = resp?.run || { id: runId, status: targetStatus };
      applyEndedRunAndCloseModal(runId, updatedRun);

      const residuals = resp?.residuals || {};
      const wsCount = Array.isArray(residuals.workspaces) ? residuals.workspaces.length : 0;
      const workingCount = Array.isArray(residuals.working_workers) ? residuals.working_workers.length : 0;
      const summaryParts = [
        `任务已更新为「${labelRunStatus(updatedRun.status || targetStatus)}」`,
        wsCount > 0 ? `保留 ${wsCount} 个残留工作区` : '',
        workingCount > 0 ? `仍有 ${workingCount} 名成员保持 working 状态（核实宿主已结束后可在成员检查器中「标记已停止」）` : '',
      ].filter(Boolean);
      showToast('任务状态已更新', summaryParts.join(' · '), workingCount > 0 ? 'warning' : 'success', 5500);
    } catch (err) {
      if (!state.runStatusModalOpen || state.runStatusTargetRunId !== runId) return;
      if (err.status === 409) {
        await openRunStatusModal(runId, true);
        if (!state.runStatusModalOpen || state.runStatusTargetRunId !== runId) return;
        const freshRun = state.runStatusSnapshot?.run;
        if (!state.runStatusLoadError && freshRun && String(freshRun.status || '').toLowerCase() !== 'active') {
          // 任务已在别处结束：展示其真实状态，而不是留下一个无法再提交的弹窗。
          applyEndedRunAndCloseModal(runId, freshRun);
          showToast('任务已结束', err.message || `当前状态：${labelRunStatus(freshRun.status)}`, 'warning', 6500);
          return;
        }
        state.runStatusNextStatus = targetStatus;
        state.runStatusReason = trimmedReason;
      }
      state.runStatusSubmitting = false;
      state.runStatusSubmitError = err.message || '提交失败';
      renderRunStatusModal();
      updateTopRunControls();
      showToast('结束任务失败', state.runStatusSubmitError, err.status === 409 ? 'warning' : 'error', 6500);
    }
  }

  // ---------- 事件绑定 ----------

  function bindEvents() {
    renderRunModeToggle();
    el.overviewContent.addEventListener('toggle', (evt) => {
      const detail = evt.target;
      if (!detail.dataset.overviewDetail || !detail.isConnected) return;
      if (detail.open) state.overviewExpanded.add(detail.dataset.overviewDetail);
      else state.overviewExpanded.delete(detail.dataset.overviewDetail);
    }, true);
    el.overviewContent.addEventListener('click', (evt) => {
      const target = evt.target.closest('button');
      if (!target) return;
      if (target.dataset.view) switchTab(target.dataset.view);
      else if (target.dataset.openSeq) jumpToSeqRow(target.dataset.openSeq);
      else if (target.dataset.workerId) selectWorkerAndOpenInspector(target.dataset.workerId);
    });
    el.boardFeed.addEventListener('toggle', (evt) => {
      const details = evt.target;
      if (!details.matches('.message-details') || !details.isConnected) return;
      const seq = details.dataset.messageSeq;
      if (details.open) {
        state.expandedMessages.add(seq);
        const msg = state.messages.find((m) => String(m.seq) === seq);
        details.querySelector('.md-body').innerHTML = renderMarkdown(msg.body_md || msg.summary || '（正文为空）');
      } else {
        state.expandedMessages.delete(seq);
        details.querySelector('.md-body').innerHTML = '';
      }
    }, true);
    el.themeToggleBtn.addEventListener('click', () => {
      applyTheme(state.theme === 'dark' ? 'light' : 'dark');
    });

    el.toggleInspectorBtn.addEventListener('click', () => {
      const nextOpen = !state.inspectorOpen;
      setInspectorOpen(nextOpen);
      if (nextOpen) {
        renderInspector();
        const worker = state.workers.find((w) => String(w.id) === String(state.selectedWorkerId));
        const ws = getWorkerWorkspace(worker);
        if (ws && ws.status !== 'cleaned' && !state.diffByWorkspace.has(ws.id)) {
          loadWorkspaceDiff(ws.id, { silent: true });
        }
      }
    });

    el.closeDrawerBtn.addEventListener('click', () => setInspectorOpen(false));
    el.drawerBackdrop.addEventListener('click', () => setInspectorOpen(false));

    el.tabButtons.forEach((btn) => {
      btn.addEventListener('click', () => {
        const tab = btn.getAttribute('data-tab');
        if (tab) switchTab(tab);
      });
      btn.addEventListener('keydown', (evt) => {
        const index = el.tabButtons.indexOf(btn);
        const next = { ArrowRight: (index + 1) % el.tabButtons.length, ArrowLeft: (index + el.tabButtons.length - 1) % el.tabButtons.length, Home: 0, End: el.tabButtons.length - 1 }[evt.key];
        if (next === undefined) return;
        evt.preventDefault();
        switchTab(el.tabButtons[next].getAttribute('data-tab'));
      });
    });

    el.projectSelect.addEventListener('change', async () => {
      state.selectedSessionId = null;
      await loadRuns(el.projectSelect.value || null);
    });

    el.runSelect.addEventListener('change', async () => {
      const nextRunId = el.runSelect.value || null;
      if (nextRunId) {
        await selectRun(nextRunId);
      } else {
        state.selectedRunId = null;
        clearRunState();
      }
    });

    el.toggleSidebarBtn.addEventListener('click', () => {
      setSidebarOpen(!state.sidebarOpen);
    });

    el.sidebarBackdrop.addEventListener('click', () => {
      setSidebarOpen(false);
    });

    el.projectSwitcherBtn.addEventListener('click', (evt) => {
      evt.stopPropagation();
      setProjectPopoverOpen(!state.projectPopoverOpen);
    });

    el.projectSearchInput.addEventListener('input', () => {
      state.projectSearchQuery = el.projectSearchInput.value || '';
      renderProjectPopover();
    });

    el.projectPopoverList.addEventListener('click', async (evt) => {
      const fixtures = evt.target.closest('summary')?.closest('[data-fixture-group]');
      if (fixtures) state.projectFixturesOpen = !fixtures.open;
      const item = evt.target.closest('[data-select-project]');
      if (!item) return;
      const projectId = item.getAttribute('data-select-project');
      setProjectPopoverOpen(false);
      state.selectedSessionId = null;
      await loadRuns(projectId || null);
    });

    el.runSearchInput.addEventListener('input', () => {
      state.runSearchQuery = el.runSearchInput.value || '';
      renderRunSidebar();
    });

    const applyRunModeFilter = async (nextAllModes) => {
      const normalized = Boolean(nextAllModes);
      if (normalized === state.allModes) return;
      state.allModes = normalized;
      const selected = state.run || state.runs.find((r) => r.id === state.selectedRunId);
      const keepSelected = selected && (state.allModes || selected.mode === PAGE_MODE);
      await loadRuns(state.selectedProjectId, keepSelected ? selected.id : null, keepSelected ? selected : null);
    };
    el.runModeCurrentBtn?.addEventListener('click', () => applyRunModeFilter(false));
    el.runModeAllBtn?.addEventListener('click', () => applyRunModeFilter(true));

    el.runSourceToggle.addEventListener('click', (evt) => {
      const pill = evt.target.closest('[data-run-source]');
      if (!pill || pill.dataset.runSource === state.runSource) return;
      state.runSource = pill.dataset.runSource;
      syncUrlParams();
      renderProjectSelector();
      renderRunSidebar();
      if (state.cmdPaletteOpen) renderCommandPalette();
    });

    for (const pill of el.runFilterPills) {
      pill.addEventListener('click', () => {
        state.runStatusFilter = pill.getAttribute('data-run-filter') || 'all';
        for (const p of el.runFilterPills) {
          const active = p === pill;
          p.classList.toggle('active', active);
          p.setAttribute('aria-pressed', active ? 'true' : 'false');
        }
        renderRunSidebar();
      });
    }

    el.runSidebarList.addEventListener('click', async (evt) => {
      const closeBtn = evt.target.closest('[data-close-run]');
      if (closeBtn) {
        evt.stopPropagation();
        const closeRunId = closeBtn.getAttribute('data-close-run');
        if (closeRunId) await openRunStatusModal(closeRunId);
        return;
      }
      const codexGroup = evt.target.closest('summary')?.closest('[data-codex-project]');
      if (codexGroup) state.codexProjectOpenOverrides.set(codexGroup.dataset.codexProject, !codexGroup.open);
      const group = evt.target.closest('summary')?.closest('[data-session-group]');
      if (group) state.sessionOpenOverrides.set(group.dataset.sessionGroup, !group.open);
      const threadBtn = evt.target.closest('[data-select-thread]');
      if (threadBtn) {
        if (window.innerWidth <= 1080) setSidebarOpen(false);
        await selectCodexThread(
          threadBtn.getAttribute('data-thread-project'),
          threadBtn.getAttribute('data-select-thread')
        );
        return;
      }
      const item = evt.target.closest('[data-select-run]');
      if (!item) return;
      const nextRunId = item.getAttribute('data-select-run');
      if (window.innerWidth <= 1080) setSidebarOpen(false);
      if (nextRunId) await selectRun(nextRunId);
    });

    el.runArchiveBtn?.addEventListener('click', async () => {
      const targetId = el.runArchiveBtn.getAttribute('data-close-run') || state.selectedRunId || state.run?.id;
      if (targetId) await openRunStatusModal(targetId);
    });

    el.runAlertsBanner?.addEventListener('click', async (evt) => {
      const closeBtn = evt.target.closest('[data-close-run]');
      if (closeBtn) {
        const closeRunId = closeBtn.getAttribute('data-close-run');
        if (closeRunId) await openRunStatusModal(closeRunId);
        return;
      }
      const selectBtn = evt.target.closest('[data-select-run]');
      if (selectBtn) {
        const nextRunId = selectBtn.getAttribute('data-select-run');
        if (nextRunId) await executeCommandEntry('run', nextRunId);
      }
    });

    el.runStatusCloseBtn?.addEventListener('click', () => closeRunStatusModal(true));
    el.runStatusCancelBtn?.addEventListener('click', () => closeRunStatusModal(true));
    el.runStatusModalBackdrop?.addEventListener('click', (evt) => {
      if (evt.target === el.runStatusModalBackdrop) closeRunStatusModal(true);
    });
    el.runStatusConfirmBtn?.addEventListener('click', async () => {
      await submitRunStatusChange();
    });
    el.runStatusModalBody?.addEventListener('click', (evt) => {
      const choiceBtn = evt.target.closest('[data-run-status-choice]');
      if (!choiceBtn || state.runStatusSubmitting) return;
      const choice = choiceBtn.getAttribute('data-run-status-choice');
      if (choice === 'archived' || choice === 'failed') {
        state.runStatusNextStatus = choice;
        renderRunStatusModal();
      }
    });
    el.runStatusModalBody?.addEventListener('input', (evt) => {
      if (evt.target?.id === 'runStatusReasonInput') {
        state.runStatusReason = evt.target.value || '';
      }
    });
    el.runStatusModalBody?.addEventListener('change', (evt) => {
      const targetId = evt.target?.id;
      if (targetId === 'runStatusConfirmWorkersStopped') {
        state.runStatusConfirmWorkersStopped = Boolean(evt.target.checked);
      } else if (targetId === 'runStatusForceResolveControls') {
        state.runStatusForceResolveControls = Boolean(evt.target.checked);
      } else if (targetId === 'runStatusDoubleConfirm') {
        state.runStatusDoubleConfirm = Boolean(evt.target.checked);
        if (el.runStatusConfirmBtn) {
          el.runStatusConfirmBtn.disabled = Boolean(
            state.runStatusLoading ||
            state.runStatusLoadError ||
            state.runStatusSubmitting ||
            !state.runStatusDoubleConfirm ||
            !state.runStatusTargetRunId
          );
        }
      }
    });

    el.cmdPaletteTrigger.addEventListener('click', () => {
      openCommandPalette();
    });
    el.globalActiveBadge.addEventListener('click', () => openCommandPalette(true));

    el.cmdPaletteBackdrop.addEventListener('click', (evt) => {
      if (evt.target === el.cmdPaletteBackdrop) closeCommandPalette(true);
    });

    el.cmdPaletteInput.addEventListener('input', () => {
      state.cmdPaletteQuery = el.cmdPaletteInput.value || '';
      state.cmdPaletteIndex = 0;
      state.cmdPaletteKeys = [];
      renderCommandPalette();
    });

    el.cmdPaletteInput.addEventListener('keydown', async (evt) => {
      const entries = getCommandPaletteEntries();
      if (evt.key === 'ArrowDown' && entries.length > 0) {
        evt.preventDefault();
        state.cmdPaletteIndex = (state.cmdPaletteIndex + 1) % entries.length;
        renderCommandPalette();
      } else if (evt.key === 'ArrowUp' && entries.length > 0) {
        evt.preventDefault();
        state.cmdPaletteIndex = (state.cmdPaletteIndex - 1 + entries.length) % entries.length;
        renderCommandPalette();
      } else if (evt.key === 'Enter' && entries.length > 0) {
        evt.preventDefault();
        const chosen = entries[state.cmdPaletteIndex] || entries[0];
        if (chosen) await executeCommandEntry(chosen.kind, chosen.id);
      }
    });

    el.cmdPaletteResults.addEventListener('click', async (evt) => {
      const btn = evt.target.closest('[data-cmd-kind]');
      if (!btn) return;
      await executeCommandEntry(btn.getAttribute('data-cmd-kind'), btn.getAttribute('data-cmd-id'));
    });

    el.refreshSnapshotBtn.addEventListener('click', async () => {
      checkHealth();
      void loadStorageReport({ silent: true });
      await loadProjects();
    });

    el.storageManageBtn?.addEventListener('click', () => {
      if (state.storageModalOpen) closeStorageModal(true);
      else openStorageModal();
    });
    el.storageCloseBtn?.addEventListener('click', () => closeStorageModal(true));
    el.storageModalBackdrop?.addEventListener('click', (evt) => {
      if (evt.target === el.storageModalBackdrop) closeStorageModal(true);
    });
    el.storageRefreshBtn?.addEventListener('click', async () => {
      await loadStorageReport();
    });
    el.storageGcBtn?.addEventListener('click', async () => {
      await runStorageGc();
    });
    el.storageModalBody?.addEventListener('click', async (evt) => {
      const btn = evt.target.closest('[data-storage-action]');
      if (!btn) return;
      const action = btn.getAttribute('data-storage-action');
      if (action === 'copy-path') {
        const p = btn.getAttribute('data-path') || '';
        try {
          await navigator.clipboard.writeText(p);
          showToast('路径已复制', p, 'success', 2000);
        } catch {
          showToast('复制失败', p, 'warning', 3000);
        }
      } else if (action === 'dismiss-gc-banner') {
        state.storageGcResult = null;
        state.storageGcError = '';
        renderStorageModal();
      } else if (action === 'discard-workspace') {
        await discardStorageWorkspace(btn.getAttribute('data-workspace-id') || '');
      }
    });

    el.exportMenuBtn.addEventListener('click', (evt) => {
      evt.stopPropagation();
      if (el.exportMenu.classList.contains('hidden')) openExportMenu();
      else closeExportMenu(true);
    });
    el.exportMenuBtn.addEventListener('keydown', (evt) => {
      if (!['Enter', ' ', 'ArrowDown', 'ArrowUp'].includes(evt.key)) return;
      evt.preventDefault();
      openExportMenu(evt.key === 'ArrowUp');
    });
    el.exportMenu.addEventListener('keydown', (evt) => {
      if (evt.key === 'Tab') {
        closeExportMenu(true);
        return;
      }
      const items = Array.from(el.exportMenu.querySelectorAll('[role="menuitem"]:not(:disabled)'));
      const index = items.indexOf(document.activeElement);
      const next = { ArrowDown: (index + 1) % items.length, ArrowUp: (index + items.length - 1) % items.length, Home: 0, End: items.length - 1 }[evt.key];
      if (next === undefined) return;
      evt.preventDefault();
      items[next].focus();
    });

    el.exportMdBtn.addEventListener('click', () => handleExport('md'));
    el.exportJsonBtn.addEventListener('click', () => handleExport('json'));

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && state.codexCatalogAvailable) {
        void refreshGlobalSessions();
      }
    });

    document.addEventListener('click', (evt) => {
      if (!el.exportDropdown.contains(evt.target)) {
        closeExportMenu();
      }
      if (state.projectPopoverOpen && !el.projectPopover.contains(evt.target) && !el.projectSwitcherBtn.contains(evt.target)) {
        setProjectPopoverOpen(false);
      }
    });

    document.addEventListener('keydown', (evt) => {
      if ((evt.ctrlKey || evt.metaKey) && String(evt.key || '').toLowerCase() === 'k') {
        evt.preventDefault();
        if (state.cmdPaletteOpen) closeCommandPalette(true);
        else openCommandPalette();
        return;
      }
      if (evt.key === 'Escape') {
        if (state.cmdPaletteOpen) {
          evt.preventDefault();
          closeCommandPalette(true);
        } else if (state.runStatusModalOpen) {
          evt.preventDefault();
          closeRunStatusModal(true);
        } else if (state.storageModalOpen) {
          evt.preventDefault();
          closeStorageModal(true);
        } else if (state.projectPopoverOpen) {
          evt.preventDefault();
          setProjectPopoverOpen(false);
          el.projectSwitcherBtn.focus();
        } else if (!el.exportMenu.classList.contains('hidden')) {
          evt.preventDefault();
          closeExportMenu(true);
        } else if (state.inspectorOpen) {
          evt.preventDefault();
          setInspectorOpen(false);
        }
      } else if (evt.key === 'Tab' && state.runStatusModalOpen && el.runStatusModalDialog) {
        const items = Array.from(el.runStatusModalDialog.querySelectorAll('button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'))
          .filter((item) => !item.closest('.hidden') && item.getClientRects().length > 0);
        if (items.length > 0) {
          const index = items.indexOf(document.activeElement);
          evt.preventDefault();
          items[index < 0 ? (evt.shiftKey ? items.length - 1 : 0) : (index + (evt.shiftKey ? -1 : 1) + items.length) % items.length].focus();
        }
      } else if (evt.key === 'Tab' && state.storageModalOpen && el.storageModalDialog) {
        const items = Array.from(el.storageModalDialog.querySelectorAll('button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'))
          .filter((item) => !item.closest('.hidden') && item.getClientRects().length > 0);
        if (items.length > 0) {
          const index = items.indexOf(document.activeElement);
          evt.preventDefault();
          items[index < 0 ? (evt.shiftKey ? items.length - 1 : 0) : (index + (evt.shiftKey ? -1 : 1) + items.length) % items.length].focus();
        }
      } else if (evt.key === 'Tab' && state.inspectorOpen && window.innerWidth <= 1080) {
        const items = Array.from(el.inspectorDrawer.querySelectorAll('button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'))
          .filter((item) => !item.closest('.hidden') && item.getClientRects().length > 0);
        const index = items.indexOf(document.activeElement);
        evt.preventDefault();
        items[index < 0 ? (evt.shiftKey ? items.length - 1 : 0) : (index + (evt.shiftKey ? -1 : 1) + items.length) % items.length].focus();
      }
    });
    window.addEventListener('resize', () => {
      syncInspectorMode();
      if (window.innerWidth > 1080) {
        el.sidebarBackdrop.classList.add('hidden');
      }
    });

    el.workersList.addEventListener('click', async (evt) => {
      const row = evt.target.closest('.member-row');
      if (!row) return;
      const workerId = row.getAttribute('data-worker-id');
      if (workerId) {
        await selectWorkerAndOpenInspector(workerId);
      }
    });

    el.channelTabs.addEventListener('click', (evt) => {
      const tab = evt.target.closest('.ch-pill');
      if (!tab) return;
      state.activeChannel = tab.getAttribute('data-channel') || 'all';
      renderChannelTabsOnly();
      renderBoardFeed();
    });

    el.mentionFilterSelect.addEventListener('change', () => {
      state.mentionFilter = el.mentionFilterSelect.value || '';
      renderBoardFeed();
    });

    el.boardSearchInput.addEventListener('input', () => {
      state.searchQuery = el.boardSearchInput.value || '';
      renderBoardFeed();
    });

    el.autoScrollToggle.addEventListener('change', () => {
      state.autoScroll = el.autoScrollToggle.checked;
      if (state.autoScroll) {
        scrollFeedToBottom();
      }
    });

    el.jumpLatestBtn.addEventListener('click', () => {
      scrollFeedToBottom();
    });

    el.boardFeed.addEventListener('scroll', () => {
      if (isFeedNearBottom()) {
        el.jumpLatestBtn.classList.add('hidden');
      }
    });

    el.boardFeed.addEventListener('click', (evt) => {
      const seqRef = evt.target.closest('[data-jump-seq]');
      if (!seqRef) return;
      const seq = seqRef.getAttribute('data-jump-seq');
      if (seq) jumpToSeqRow(seq);
    });

    el.humanChannelSelect.addEventListener('change', () => {
      const isCustom = el.humanChannelSelect.value === '__custom__';
      el.humanChannelCustom.classList.toggle('hidden', !isCustom);
      if (isCustom) {
        el.humanChannelCustom.focus();
      }
    });

    el.humanMessageInput.addEventListener('keydown', (evt) => {
      if ((evt.ctrlKey || evt.metaKey) && evt.key === 'Enter') {
        evt.preventDefault();
        el.humanMessageForm.requestSubmit();
      }
    });

    el.humanMessageForm.addEventListener('submit', handleHumanSubmit);

    el.refreshDiffBtn.addEventListener('click', async () => {
      const worker = state.workers.find((w) => String(w.id) === String(state.selectedWorkerId));
      const ws = getWorkerWorkspace(worker);
      if (ws) {
        await loadWorkspaceDiff(ws.id);
      }
    });

    el.inspectorBody.addEventListener('click', (evt) => {
      const btn = evt.target.closest('[data-action]');
      if (!btn || btn.disabled) return;
      const action = btn.getAttribute('data-action');
      runInspectorAction(action, btn);
    });

    el.graphPlayBtn.addEventListener('click', () => {
      if (state.graphPlaying) {
        stopGraphReplay();
      } else {
        startGraphReplay();
      }
    });

    el.graphSlider.addEventListener('input', () => {
      stopGraphReplay();
      const val = Number(el.graphSlider.value);
      state.graphStep = val >= state.messages.length ? null : val;
      renderGraph();
    });

    el.graphHideInactiveToggle.addEventListener('change', () => {
      state.graphHideInactive = el.graphHideInactiveToggle.checked;
      renderGraph();
    });

    el.graphExpandAllToggle.addEventListener('change', () => {
      state.graphExpandAll = el.graphExpandAllToggle.checked;
      renderGraph();
    });

    el.graphShowHelpersToggle?.addEventListener('change', () => {
      state.graphShowHelpers = Boolean(el.graphShowHelpersToggle.checked);
      renderGraph();
    });

    const selectGraphNode = (evt) => {
      const nodeEl = evt.target.closest('.graph-node');
      if (!nodeEl) {
        if (state.graphSelectedNode !== null) {
          state.graphSelectedNode = null;
          applyGraphHighlightInPlace();
        }
        return;
      }
      const nodeId = nodeEl.getAttribute('data-node-id');
      state.graphSelectedNode = state.graphSelectedNode === nodeId ? null : nodeId;
      applyGraphHighlightInPlace();
    };
    el.graphCanvasHost.addEventListener('click', selectGraphNode);
    el.graphCanvasHost.addEventListener('keydown', (evt) => {
      if ((evt.key === 'Enter' || evt.key === ' ') && evt.target.closest('.graph-node')) {
        evt.preventDefault();
        evt.stopPropagation();
        selectGraphNode(evt);
      }
    });

    el.graphCanvasHost.addEventListener('mouseover', (evt) => {
      const nodeEl = evt.target.closest('.graph-node');
      const nextHover = nodeEl ? nodeEl.getAttribute('data-node-id') : null;
      if (nextHover !== state.graphHoverNode) {
        state.graphHoverNode = nextHover;
        applyGraphHighlightInPlace();
      }
    });

    el.graphCanvasHost.addEventListener('mouseleave', () => {
      if (state.graphHoverNode !== null) {
        state.graphHoverNode = null;
        applyGraphHighlightInPlace();
      }
    });

    el.graphDetailBar.addEventListener('click', async (evt) => {
      const btn = evt.target.closest('[data-graph-action]');
      if (!btn) return;
      const action = btn.getAttribute('data-graph-action');
      if (action === 'filter-board') {
        const nodeId = btn.getAttribute('data-node-id') || '';
        state.mentionFilter = nodeId;
        el.mentionFilterSelect.value = nodeId;
        switchTab('board');
        renderBoardFeed();
      } else if (action === 'inspect-worker') {
        const workerId = btn.getAttribute('data-worker-id');
        if (workerId) {
          await selectWorkerAndOpenInspector(workerId);
        }
      }
    });

    window.addEventListener('beforeunload', () => {
      closeEventSource();
      state.globalEventSource?.close();
      stopGraphReplay();
    });
  }

  // ---------- 启动入口 ----------

  async function init() {
    initTheme();
    renderModeLinks();
    el.modeChooser.classList.toggle('hidden', Boolean(PAGE_MODE));
    el.dashboardShell.classList.toggle('hidden', !PAGE_MODE);
    if (!PAGE_MODE) {
      const params = new URLSearchParams(window.location.search);
      const runId = params.get('run_id');
      if (!runId) return;
      el.modeChooserStatus.textContent = '正在打开任务所属的模式入口…';
      try {
        const run = await resolveRun(runId, params.get('project_id'), null);
        if (!run) return;
        params.set('project_id', params.get('project_id') || canonicalRunProject(run));
        params.set('run_id', run.id);
        window.location.replace(`/${run.mode}?${params}`);
      } catch (err) {
        el.modeChooserStatus.textContent = `打开失败：${err.message}。请检查链接，或选择下方入口。`;
        el.modeChooserStatus.classList.add('is-error');
      }
      return;
    }
    document.title = `${MODE_NAMES[PAGE_MODE]} — 三重编排器`;
    if (el.dashboardShell?.setAttribute) {
      el.dashboardShell.setAttribute('data-mode', PAGE_MODE);
    }
    el.modeDescription.textContent = MODE_DESCRIPTIONS[PAGE_MODE];
    setSidebarOpen(window.innerWidth > 1080);
    bindEvents();
    checkHealth();
    try {
      await loadProjects();
    } catch (err) {
      showToast('加载项目列表失败', err.message, 'error');
    }
    connectGlobalEvents();
    void loadStorageReport({ silent: true });

    setInterval(checkHealth, HEALTH_POLL_MS);
    setInterval(renderRunAlertsBanner, HEALTH_POLL_MS);
    setInterval(tickHeartbeats, HEARTBEAT_TICK_MS);
    setInterval(tickHostObservations, HEARTBEAT_TICK_MS);
  }

  init();
})();
