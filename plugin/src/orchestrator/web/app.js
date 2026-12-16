(() => {
  'use strict';

  const HEALTH_POLL_MS = 15000;
  const HEARTBEAT_TICK_MS = 1000;
  const GRAPH_PLAY_INTERVAL_MS = 700;
  const EMPTY_ACTIVE_RUN_WARN_SEC = 300;
  const THEME_STORAGE_KEY = 'tri-orch-theme';
  const SWARM_DISPLAY_KEY = 'tri-orch-swarm-display';
  const SWARM_PINS_KEY = 'tri-orch-swarm-pins';
  const AVATAR_STYLE_KEY = 'orch.avatarStyle';
  const SWARM_EDGE_HIDE_MS = 10000;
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
  const MODE_UI_PROFILE = {
    boost: {
      mascotVariant: 'worker-3',
      stepsHeading: '执行步骤',
      activeUnit: '个步骤进行中',
      expandTitle: '展开步骤详情',
      collapseTitle: '收起步骤详情',
      hiveAriaLabel: 'Boost 执行视图',
    },
    teamwork: {
      mascotVariant: 'worker-0',
      stepsHeading: '分工步骤',
      activeUnit: '个步骤进行中',
      expandTitle: '展开步骤详情',
      collapseTitle: '收起步骤详情',
      hiveAriaLabel: 'Teamwork 协作视图',
    },
    swarm: {
      mascotVariant: 'coordinator',
      stepsHeading: '工作线程',
      activeUnit: '个线程进行中',
      expandTitle: '展开线程详情',
      collapseTitle: '收起线程详情',
      hiveAriaLabel: '蜂巢任务视图',
    },
  };
  const PAGE_MODE = window.location.pathname.replace(/^\/|\/$/g, '') || null;

  function getModeUiProfile(mode) {
    const key = String(mode || PAGE_MODE || 'swarm').toLowerCase();
    return MODE_UI_PROFILE[key] || MODE_UI_PROFILE.swarm;
  }

  function modeMascotVariant(mode) {
    return getModeUiProfile(mode).mascotVariant;
  }

  function syncModeChromeMascot(mode) {
    const mv = modeMascotVariant(mode);
    const icons = document.querySelectorAll?.('.swarm-tab-icon, .sidebar-swarm-icon') || [];
    for (const icon of icons) {
      icon?.setAttribute?.('data-mv', mv);
    }
  }

  function effectiveRunMode(runObj = state.run) {
    return String(runObj?.mode || PAGE_MODE || 'swarm').toLowerCase();
  }

  function defaultGraphViewForMode(mode) {
    const key = String(mode || PAGE_MODE || 'swarm').toLowerCase();
    if (key === 'teamwork' || key === 'boost') return 'tasks';
    return 'hive';
  }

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
    frozen: '已冻结',
    draft_review: '待确认（规划门）',
    archived: '已归档',
    superseded: '已更新',
    draft: '草稿',
  };

  const CODEX_SOURCE_LABELS = { desktop: '桌面', cli: 'CLI' };

  const state = {
    theme: 'light',
    avatarStyle: 'mascot',
    activeTab: 'overview',
    inspectorOpen: false,
    inspectorReturnFocus: null,
    sidebarOpen: typeof window !== 'undefined' ? window.innerWidth > 1080 : true,
    swarmDisplayMounted: false,
    swarmMoreOpen: false,
    swarmSidebarScroll: 0,
    swarmTopbarOpen: true,
    swarmTopbarPinned: false,
    swarmSidebarPinned: false,
    swarmBottomOpen: false,
    swarmBottomPinned: false,
    swarmInspectorPinned: false,
    swarmBoardFiltersOpen: false,
    swarmMemberSearchQuery: '',
    swarmHiveSelectedId: null,
    swarmLegacySidebar: null,
    swarmFrontLayer: 'sidebar',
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
    snapshotFlight: null,
    runListVersion: 0,
    loadState: 'idle',
    loadError: '',
    expandedMessages: new Set(),
    overviewExpanded: new Set(),
    diffErrors: new Map(),
    sending: false,
    humanMessageStates: {},
    humanDrafts: new Map(),
    humanDraftRunId: null,
    humanTargetMode: 'coordinator',
    humanAdvancedOpen: false,
    projects: [],
    selectedProjectId: null,
    runs: [],
    selectedRunId: null,
    run: null,
    taskPacket: null,
    boostEvidence: null,
    packetContracts: null,
    waveHandoffs: null,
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
    boardConfirmedSeq: null,
    boardBeforeSeq: null,
    boardTotal: null,
    boardFrame: null,
    boardLoadingOlder: false,
    boardJumpVersion: 0,
    boardSnapshotHasTail: false,
    boardNewCount: 0,
    snapshotSyncError: '',
    sessionTurns: [],
    channels: new Set(['main', 'human']),

    activeChannel: 'all',
    mentionFilter: '',
    searchQuery: '',
    boardShowWorkflow: false,
    autoScroll: true,

    selectedWorkerId: null,
    selectedWorkspaceId: null,
    diffByWorkspace: new Map(),
    diffRequests: new Map(),
    diffOpenFilesByWorkspace: new Map(),
    inspectorDetailsOpen: new Set(),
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
    graphPlayPace: 'even',
    graphPlaySpeed: 1,
    graphHideInactive: false,
    graphExpandAll: !(PAGE_MODE === 'boost' || PAGE_MODE === 'teamwork' || PAGE_MODE === 'swarm'),
    graphShowHelpers: !(PAGE_MODE === 'boost' || PAGE_MODE === 'teamwork' || PAGE_MODE === 'swarm'),
    graphSelectedNode: null,
    graphHoverNode: null,
    swarmGraphView: defaultGraphViewForMode(PAGE_MODE),
    swarmGraphViewUserSet: false,
    swarmStepId: null,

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
    swarmMoreBtn: document.getElementById('swarmMoreBtn'),
    swarmMorePanel: document.getElementById('swarmMorePanel'),
    avatarStyleToggle: document.getElementById('avatarStyleToggle'),
    dashboardTopbar: document.getElementById('dashboardTopbar'),
    swarmTopEdge: document.getElementById('swarmTopEdge'),
    swarmLeftEdge: document.getElementById('swarmLeftEdge'),
    swarmRightEdge: document.getElementById('swarmRightEdge'),
    swarmBottomEdge: document.getElementById('swarmBottomEdge'),
    swarmRunSignals: document.getElementById('swarmRunSignals'),
    taskPacketSection: document.getElementById('taskPacketSection'),
    projectWriteRisk: document.getElementById('projectWriteRisk'),
    swarmPinTopBtn: document.getElementById('swarmPinTopBtn'),
    swarmPinSidebarBtn: document.getElementById('swarmPinSidebarBtn'),
    swarmPinBottomBtn: document.getElementById('swarmPinBottomBtn'),
    swarmPinRightBtn: document.getElementById('swarmPinRightBtn'),
    swarmPortText: document.getElementById('swarmPortText'),
    swarmRunRisk: document.getElementById('swarmRunRisk'),
    swarmStorageRisk: document.getElementById('swarmStorageRisk'),
    swarmWorkspaceRisk: document.getElementById('swarmWorkspaceRisk'),
    swarmSidebarFilters: document.getElementById('swarmSidebarFilters'),
    swarmFilterCount: document.getElementById('swarmFilterCount'),
    swarmBoardFilterBtn: document.getElementById('swarmBoardFilterBtn'),
    swarmBoardFilterDot: document.getElementById('swarmBoardFilterDot'),
    swarmMemberToolbar: document.getElementById('swarmMemberToolbar'),
    swarmMemberSearchInput: document.getElementById('swarmMemberSearchInput'),
    swarmPacketToggleBtn: document.getElementById('swarmPacketToggleBtn'),
    humanComposerDock: document.getElementById('humanComposerDock'),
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
    boardNotice: document.getElementById('boardNotice'),
    mentionFilterSelect: document.getElementById('mentionFilterSelect'),
    boardSearchInput: document.getElementById('boardSearchInput'),
    boardOlderBtn: document.getElementById('boardOlderBtn'),
    jumpLatestBtn: document.getElementById('jumpLatestBtn'),
    autoScrollToggle: document.getElementById('autoScrollToggle'),
    boardShowWorkflowLabel: document.getElementById('boardShowWorkflowLabel'),
    boardShowWorkflowToggle: document.getElementById('boardShowWorkflowToggle'),
    boardFeed: document.getElementById('boardFeed'),
    boardReadonlyNotice: document.getElementById('boardReadonlyNotice'),

    humanMessageForm: document.getElementById('humanMessageForm'),
    humanMessageInput: document.getElementById('humanMessageInput'),
    humanTargetGroup: document.getElementById('humanTargetGroup'),
    humanTargetCoordinatorBtn: document.getElementById('humanTargetCoordinatorBtn'),
    humanTargetMemberBtn: document.getElementById('humanTargetMemberBtn'),
    humanMemberField: document.getElementById('humanMemberField'),
    humanAdvancedToggleBtn: document.getElementById('humanAdvancedToggleBtn'),
    humanAdvancedChannelPanel: document.getElementById('humanAdvancedChannelPanel'),
    humanChannelSelect: document.getElementById('humanChannelSelect'),
    humanChannelCustom: document.getElementById('humanChannelCustom'),
    humanMentionSelect: document.getElementById('humanMentionSelect'),
    humanTargetHint: document.getElementById('humanTargetHint'),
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
    graphFirstBtn: document.getElementById('graphFirstBtn'),
    graphPrevBtn: document.getElementById('graphPrevBtn'),
    graphNextBtn: document.getElementById('graphNextBtn'),
    graphLatestBtn: document.getElementById('graphLatestBtn'),
    graphReadout: document.getElementById('graphReadout'),
    graphOptions: document.getElementById('graphOptions'),
    graphHideInactiveToggle: document.getElementById('graphHideInactiveToggle'),
    graphExpandAllToggle: document.getElementById('graphExpandAllToggle'),
    graphShowHelpersToggle: document.getElementById('graphShowHelpersToggle'),
    swarmGraphPaceControls: document.getElementById('swarmGraphPaceControls'),
    graphPaceSelect: document.getElementById('graphPaceSelect'),
    graphSpeedSelect: document.getElementById('graphSpeedSelect'),
    swarmGraphSubbar: document.getElementById('swarmGraphSubbar'),
    swarmGraphExportBtn: document.getElementById('swarmGraphExportBtn'),
    graphCanvasHost: document.getElementById('graphCanvasHost'),
    graphDetailBar: document.getElementById('graphDetailBar'),
    swarmGraphViews: document.getElementById('swarmGraphViews'),
    swarmGraphHiveBtn: document.getElementById('swarmGraphHiveBtn'),
    swarmHiveGraph: document.getElementById('swarmHiveGraph'),
    swarmGraphTasksBtn: document.getElementById('swarmGraphTasksBtn'),
    swarmGraphMentionsBtn: document.getElementById('swarmGraphMentionsBtn'),
    swarmTaskGraph: document.getElementById('swarmTaskGraph'),
    graphMentionsToolbar: document.getElementById('graphMentionsToolbar'),
    graphMentionsStage: document.getElementById('graphMentionsStage'),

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

  const swarmIdle = {
    top: { timer: null, duration: SWARM_EDGE_HIDE_MS, panel: el.dashboardTopbar, trigger: el.swarmTopEdge },
    sidebar: { timer: null, duration: SWARM_EDGE_HIDE_MS, panel: el.contextSidebar, trigger: el.swarmLeftEdge },
    bottom: { timer: null, duration: SWARM_EDGE_HIDE_MS, panel: el.humanComposerDock, trigger: el.swarmBottomEdge },
    right: { timer: null, duration: SWARM_EDGE_HIDE_MS, panel: el.inspectorDrawer, trigger: el.swarmRightEdge },
  };
  const swarmInput = { hover: null, pointer: null, x: NaN, y: NaN, insideWindow: true, touch: false, down: new Set(), dragging: false, composing: false };
  const swarmPlacements = [];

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

  function canSendHumanMessage() {
    return state.loadState === 'ready' && String(state.run?.status || '').toLowerCase() === 'active';
  }

  function getRelayableHumanWorkers() {
    const seen = new Set();
    const list = [];
    for (const w of state.workers) {
      if (!w || !w.name) continue;
      const agentId = String(w.agent_id || '').trim();
      const status = String(w.status || '').toLowerCase();
      if (!agentId || status === 'stopped' || status === 'killed') continue;
      const handle = normalizeHandle(w.name);
      if (!handle || seen.has(handle)) continue;
      seen.add(handle);
      list.push({ worker: w, handle });
    }
    return list.sort((a, b) => a.handle.localeCompare(b.handle));
  }

  function saveHumanDraft(runId = state.humanDraftRunId || state.selectedRunId) {
    if (!runId || !el.humanMessageInput) return;
    const key = String(runId);
    const val = el.humanMessageInput.value || '';
    if (val) state.humanDrafts.set(key, val);
    else state.humanDrafts.delete(key);
  }

  function syncHumanDraftForRun(nextRunId, explicitPrevRunId = null) {
    const prevKey = state.humanDraftRunId
      ? String(state.humanDraftRunId)
      : (explicitPrevRunId ? String(explicitPrevRunId) : '');
    const nextKey = nextRunId ? String(nextRunId) : '';
    if (prevKey === nextKey) {
      if (nextKey) state.humanDraftRunId = nextKey;
      return;
    }
    if (prevKey && el.humanMessageInput) {
      const currentVal = el.humanMessageInput.value || '';
      if (currentVal) state.humanDrafts.set(prevKey, currentVal);
      else state.humanDrafts.delete(prevKey);
    }
    state.humanDraftRunId = nextKey || null;
    if (el.humanMessageInput) {
      el.humanMessageInput.value = nextKey ? (state.humanDrafts.get(nextKey) || '') : '';
    }
  }

  function syncHumanSendButtonState() {
    if (!el.humanSendBtn) return;
    const allowed = canSendHumanMessage();
    const memberBlocked = state.humanTargetMode === 'member' && !normalizeHandle(el.humanMentionSelect?.value);
    el.humanSendBtn.disabled = !allowed || state.sending || memberBlocked;
  }

  function syncHumanComposerControls() {
    const isMember = state.humanTargetMode === 'member';
    if (el.humanTargetCoordinatorBtn) {
      el.humanTargetCoordinatorBtn.classList.toggle('active', !isMember);
      el.humanTargetCoordinatorBtn.setAttribute('aria-checked', String(!isMember));
    }
    if (el.humanTargetMemberBtn) {
      el.humanTargetMemberBtn.classList.toggle('active', isMember);
      el.humanTargetMemberBtn.setAttribute('aria-checked', String(isMember));
    }
    if (el.humanMemberField) {
      el.humanMemberField.classList.toggle('hidden', !isMember);
    }
    if (el.humanAdvancedToggleBtn) {
      const rawCh = el.humanChannelSelect?.value === '__custom__'
        ? String(el.humanChannelCustom?.value || '').trim()
        : String(el.humanChannelSelect?.value || 'human');
      const activeCh = normalizeChannel(rawCh || 'human');
      el.humanAdvancedToggleBtn.setAttribute('aria-expanded', String(state.humanAdvancedOpen));
      el.humanAdvancedToggleBtn.textContent = activeCh && activeCh !== 'human' ? `高级 · #${activeCh}` : '高级';
    }
    if (el.humanAdvancedChannelPanel) {
      el.humanAdvancedChannelPanel.classList.toggle('hidden', !state.humanAdvancedOpen);
    }
    if (el.humanTargetHint) {
      if (!isMember) {
        el.humanTargetHint.textContent = '由协调者读取后统筹决策，不会直接发给单个子代理';
        el.humanTargetHint.classList.remove('is-warning');
      } else {
        const selected = normalizeHandle(el.humanMentionSelect?.value);
        if (selected) {
          el.humanTargetHint.textContent = `将由协调者按序转达给 @${selected}（下次轮询生效）`;
          el.humanTargetHint.classList.remove('is-warning');
        } else {
          el.humanTargetHint.textContent = '当前没有可转达的活跃绑定成员，请先切换为「发给协调者」';
          el.humanTargetHint.classList.add('is-warning');
        }
      }
    }
    syncHumanSendButtonState();
  }

  function setHumanTargetMode(mode) {
    state.humanTargetMode = mode === 'member' ? 'member' : 'coordinator';
    syncHumanComposerControls();
  }

  function setHumanAdvancedOpen(open) {
    state.humanAdvancedOpen = Boolean(open);
    syncHumanComposerControls();
  }

  function syncHumanComposerVisibility(opts = {}) {
    const allowed = canSendHumanMessage();
    const endedReady = state.loadState === 'ready' && isRunEnded();
    if (el.boardReadonlyNotice) {
      el.boardReadonlyNotice.classList.toggle('hidden', !endedReady);
    }
    if (!el.humanComposerDock) return;
    if (!allowed) {
      const hadFocus = el.humanComposerDock.contains(document.activeElement);
      clearSwarmIdleTimer(swarmIdle.bottom);
      state.swarmBottomOpen = false;
      el.humanComposerDock.open = false;
      el.humanComposerDock.inert = true;
      el.humanComposerDock.classList.add('hidden');
      el.dashboardShell?.classList.remove('is-bottom-open', 'is-bottom-pinned');
      el.swarmBottomEdge?.classList.add('hidden');
      el.swarmBottomEdge?.setAttribute('aria-expanded', 'false');
      setPinButtonState(el.swarmPinBottomBtn, state.swarmBottomPinned, false);
      if (hadFocus && !swarmDialogOpen()) {
        document.activeElement?.blur?.();
      }
      syncHumanSendButtonState();
      return;
    }
    const wasHidden = el.humanComposerDock.classList.contains('hidden');
    el.humanComposerDock.classList.remove('hidden');
    if (state.swarmDisplayMounted) {
      const auto = Boolean(swarmAutoChrome());
      el.swarmBottomEdge?.classList.toggle('hidden', !auto);
      el.dashboardShell?.classList.toggle('is-bottom-pinned', auto && state.swarmBottomPinned);
      setPinButtonState(el.swarmPinBottomBtn, state.swarmBottomPinned, auto);
      if (wasHidden || opts.forceResetOpen) {
        setSwarmBottomOpen(!auto || state.swarmBottomPinned, false);
      } else {
        const effectiveOpen = Boolean(state.swarmBottomOpen || !auto || state.swarmBottomPinned);
        state.swarmBottomOpen = effectiveOpen;
        el.dashboardShell?.classList.toggle('is-bottom-open', effectiveOpen);
        el.humanComposerDock.inert = Boolean(auto && !effectiveOpen);
        el.swarmBottomEdge?.setAttribute('aria-expanded', String(effectiveOpen));
      }
    } else {
      el.humanComposerDock.inert = false;
      el.swarmBottomEdge?.classList.add('hidden');
      el.dashboardShell?.classList.remove('is-bottom-open', 'is-bottom-pinned');
      setPinButtonState(el.swarmPinBottomBtn, state.swarmBottomPinned, false);
    }
    syncHumanComposerControls();
  }

  function isSwarmDashboard() {
    return PAGE_MODE === 'boost' || PAGE_MODE === 'teamwork' || PAGE_MODE === 'swarm';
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

  function formatDateTimeMinute(raw) {
    const ms = parseTimestampMs(raw);
    if (ms === null) return '';
    const d = new Date(ms);
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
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
      source.file_statuses ??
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
    if (state.swarmDisplayMounted) {
      el.swarmPortText.textContent = state.healthPort ? `守护进程端口 · ${state.healthPort}` : '守护进程端口未报告';
    }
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
        <span class="status-text tabular">${escapeHtml(`${prefix}${state.swarmDisplayMounted ? '' : portPart}${state.roleDrift.length ? ' · 角色需同步' : ''}`)}</span>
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
    if (state.selectedRunId !== null) resetSwarmIdleTimers();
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
    if (projectId !== state.selectedProjectId || preferredRunId !== state.selectedRunId) resetSwarmIdleTimers();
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
    state.snapshotFlight = null;
    state.loadState = 'idle';
    state.loadError = '';
    state.sending = false;
    state.actionBusy = false;
    state.diffRequests.clear();
    state.diffByWorkspace.clear();
    state.diffErrors.clear();
    state.diffOpenFilesByWorkspace.clear();
    state.inspectorDetailsOpen.clear();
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
    state.boostEvidence = null;
    state.packetContracts = null;
    state.waveHandoffs = null;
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
    state.humanMessageStates = {};
    if (!state.selectedRunId) {
      syncHumanDraftForRun(null);
    }
    state.boardConfirmedSeq = null;
    state.boardBeforeSeq = null;
    state.boardTotal = null;
    state.boardFrame = null;
    state.boardLoadingOlder = false;
    state.boardJumpVersion += 1;
    el.boardNotice.textContent = '';
    state.boardSnapshotHasTail = false;
    state.boardNewCount = 0;
    state.snapshotSyncError = '';
    state.sessionTurns = [];
    state.channels = new Set(['main', 'human']);
    state.selectedWorkerId = null;
    state.selectedWorkspaceId = null;
    state.graphStep = null;
    state.graphSelectedNode = null;
    state.swarmGraphView = defaultGraphViewForMode(PAGE_MODE);
    state.swarmGraphViewUserSet = false;
    state.swarmStepId = null;
    if (isSwarmDashboard()) {
      state.activeChannel = 'all';
      state.mentionFilter = '';
      state.searchQuery = '';
      el.boardSearchInput.value = '';
    }
    updateTopRunControls();
    renderAll();
  }

  async function selectRun(runId) {
    const prevRunId = state.selectedRunId;
    if (String(prevRunId) !== String(runId)) {
      syncHumanDraftForRun(runId, prevRunId);
      state.humanTargetMode = 'coordinator';
      state.humanAdvancedOpen = false;
      if (el.humanChannelSelect) el.humanChannelSelect.value = 'human';
      if (el.humanChannelCustom) {
        el.humanChannelCustom.value = '';
        el.humanChannelCustom.classList.add('hidden');
      }
      resetSwarmIdleTimers();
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


  function refreshSnapshot(runId) {
    if (!runId || runId !== state.selectedRunId) return Promise.resolve(false);
    if (state.snapshotFlight) {
      state.snapshotFlight.pending = true;
      return state.snapshotFlight.promise;
    }
    const flight = { pending: false };
    state.snapshotFlight = flight;
    flight.promise = (async () => {
      try {
        let ok;
        do {
          flight.pending = false;
          ok = await loadSnapshot(runId, state.contextVersion);
        } while (state.snapshotFlight === flight && flight.pending);
        return ok;
      } finally {
        if (state.snapshotFlight === flight) state.snapshotFlight = null;
      }
    })();
    return flight.promise;
  }

  function checkMessagePage(result, runId, direction, after, through) {
    const { messages, message_page: page } = result;
    if ((result.run_id ?? result.run?.id) !== runId || !Array.isArray(messages) || messages.length > 100 ||
        page?.direction !== direction || typeof page.has_more !== 'boolean' || (page.has_more && !messages.length) ||
        page.first_seq !== (messages[0]?.seq ?? null) || page.last_seq !== (messages.at(-1)?.seq ?? null)) {
      throw new Error('消息页范围或运行标识不一致');
    }
    for (const msg of messages) {
      if (msg.run_id !== runId || !Number.isSafeInteger(msg.seq) || msg.seq <= after || msg.seq > through) {
        throw new Error('消息顺序、范围或所属运行不一致');
      }
      after = msg.seq;
    }
    return after;
  }

  async function loadSnapshot(runId, version) {
    const base = `/api/runs/${encodeURIComponent(runId)}`;
    let snap;
    try {
      const since = state.boardConfirmedSeq;
      snap = await apiRequest(base + '/snapshot' + (since === null ? '' : `?since_seq=${since}`));
      if (version !== state.contextVersion) return false;
      const mode = state.run?.mode || (state.allModes ? state.runs.find((r) => r.id === runId)?.mode || null : PAGE_MODE);
      validateRunContext(snap.run, runId, state.selectedProjectId, mode);
      if (snap.message_page || since !== null) {
        // Only a complete HTTP range advances the cursor. SSE can arrive ahead of a missing page.
        const upper = snap.latest_seq;
        if (!Number.isSafeInteger(upper) || upper < (since ?? 0)) throw new Error('消息上界无效或已回退');
        let last = checkMessagePage(snap, runId, since === null ? 'older' : 'newer', since ?? 0, upper);
        let page = snap;
        while (since !== null && page.message_page.has_more) {
          page = await apiRequest(`${base}/messages?since_seq=${last}&through_seq=${upper}`);
          if (version !== state.contextVersion) return false;
          last = checkMessagePage(page, runId, 'newer', last, upper);
          snap.messages.push(...page.messages);
        }
        if (last !== upper) throw new Error(`消息补读不完整：已取得 #${last}，预期至 #${upper}`);
      }
    } catch (err) {
      if (version !== state.contextVersion) return false;
      if (state.loadState === 'ready') {
        state.snapshotSyncError = err.message;
        updateTopRunControls();
        return false;
      }
      clearRunState();
      state.loadState = 'error';
      state.loadError = err.message;
      renderRunSelector();
      renderAll();
      return false;
    }
    applySnapshot(snap);
    state.loadState = 'ready';
    state.loadError = '';
    state.snapshotSyncError = '';
    renderAll();
    return true;
  }

  function mergeBoardMessages(messages, runId, keepExisting = true) {
    const bySeq = new Map(keepExisting ? state.messages.map((msg) => [Number(msg.seq), msg]) : []);
    const previous = bySeq.size;
    for (const msg of messages) {
      if (!msg || (msg.run_id != null && msg.run_id !== runId)) continue;
      const seq = Number(msg.seq);
      if (Number.isSafeInteger(seq) && seq > 0) bySeq.set(seq, msg);
    }
    state.messages = Array.from(bySeq.values()).sort((a, b) => Number(a.seq) - Number(b.seq));
    return bySeq.size - previous;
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
    const wasReady = state.loadState === 'ready';
    const prevMode = state.run?.mode;
    state.run = run;
    if (run?.id && state.humanDraftRunId === null) {
      state.humanDraftRunId = String(run.id);
    }
    if (isSwarmDashboard() && !wasReady) state.graphExpandAll = false;
    const prevBaseMode = String(prevMode || PAGE_MODE || 'swarm').toLowerCase();
    if (
      run?.mode &&
      !state.swarmGraphViewUserSet &&
      state.swarmGraphView === defaultGraphViewForMode(prevBaseMode)
    ) {
      state.swarmGraphView = defaultGraphViewForMode(run.mode);
    }
    if (String(run?.mode || PAGE_MODE || '').toLowerCase() === 'boost') {
      state.activeChannel = 'all';
    }
    if (run?.session_id) {
      state.selectedSessionId = run.session_id;
    }
    state.sessionTurns = snap.session_turns ?? [];
    state.workflow = snap.workflow ?? null;
    state.boostEvidence = snap.boost_evidence && typeof snap.boost_evidence === 'object' ? snap.boost_evidence : null;
    state.packetContracts = snap.packet_contracts && typeof snap.packet_contracts === 'object' ? snap.packet_contracts : null;
    state.waveHandoffs = snap.wave_handoffs && typeof snap.wave_handoffs === 'object' ? snap.wave_handoffs : null;
    state.inbox = snap.inbox ?? null;
    state.nativeActions = snap.native_actions ?? null;
    state.humanMessageStates = snap.human_message_states && typeof snap.human_message_states === 'object'
      ? { ...snap.human_message_states }
      : {};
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
    const sameBoard = state.loadState === 'ready' && state.selectedRunId === run.id;
    // The global stream can deliver messages before a newly selected run finishes its first fetch.
    const added = mergeBoardMessages(rawMessages, run.id, state.selectedRunId === run.id);
    if (sameBoard && isSwarmDashboard()) state.boardNewCount += added;
    if (snap.message_page) {
      if (snap.message_page.direction === 'older') {
        state.boardBeforeSeq = snap.message_page.has_more ? snap.message_page.first_seq : null;
      }
      state.boardConfirmedSeq = snap.latest_seq;
      state.boardTotal = snap.message_count + state.messages.filter(m => m.seq > snap.latest_seq).length;
      state.boardSnapshotHasTail = state.boardBeforeSeq !== null;
    } else {
      // Snapshots predating pagination can identify a truncated response but cannot certify a cursor.
      state.boardSnapshotHasTail = Number(snap.latest_seq) > Number(rawMessages.at(-1)?.seq ?? 0);
    }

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
      // Initial subscription also has a gap between the HTTP snapshot and the open socket.
      if (wasReconnect || state.boardConfirmedSeq !== null) {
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
      const payload = safeJsonParse(rawData, null);
      if (!payload || typeof payload !== 'object') return;
      const data = payload.data && typeof payload.data === 'object' ? payload.data : payload;
      const runId = currentRunId();
      // A global subscription may lose this run's event while receiving an unrelated event.
      if (data.resync_required && runId) void refreshSnapshot(runId);
      if (refreshCatalog && (data.resync_required || ['run_updated', 'session_updated', 'workspace_updated', 'codex_catalog_updated'].includes(eventType))) {
        void refreshCatalog();
      }
      if (eventType === 'storage_updated') {
        const storageData = data;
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
      if (!runId) return;
      const eventRunId = data.run_id || data.run?.id;
      if ((refreshCatalog || eventRunId) && String(eventRunId) !== String(runId)) return;
      if (state.snapshotFlight && ['worker_updated', 'worker_control_updated', 'workspace_updated',
          'run_updated', 'task_packet_updated'].includes(eventType)) {
        state.snapshotFlight.pending = true;
      }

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
          renderRelationshipTab();
          break;
        case 'workflow_updated':
        case 'inbox_updated':
        case 'native_action_updated':
        case 'session_updated':
          if (!data.resync_required) void refreshSnapshot(runId);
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
    if (!Number.isSafeInteger(seqNum) || seqNum < 1) return;
    if (msg.run_id != null && String(msg.run_id) !== String(state.selectedRunId ?? state.run?.id)) return;
    const tail = seqNum > Number(state.messages.at(-1)?.seq ?? 0);
    const idx = tail ? -1 : state.messages.findIndex((m) => Number(m.seq) === seqNum);
    if (idx >= 0) {
      state.messages[idx] = msg;
    } else {
      state.messages.push(msg);
      if (!tail) state.messages.sort((a, b) => Number(a.seq) - Number(b.seq));
      if (state.boardTotal !== null && seqNum > state.boardConfirmedSeq) state.boardTotal += 1;
      if (isSwarmDashboard()) state.boardNewCount += 1;
    }

    // SSE bursts may fill the subscription queue in one paint interval.
    const frame = state.boardFrame ?? { append: 0, changedChannels: false, added: false };
    const ch = normalizeChannel(msg.channel);
    if (!state.channels.has(ch)) {
      state.channels.add(ch);
      frame.changedChannels = true;
    }
    if (idx < 0) frame.added = true;
    frame.append = tail && frame.append !== null ? frame.append + 1 : null;
    if (state.boardFrame) return;
    state.boardFrame = frame;
    requestAnimationFrame(() => {
      if (state.boardFrame !== frame) return;
      state.boardFrame = null;
      if (frame.changedChannels) renderChannelControls();
      else renderChannelTabsOnly();
      renderMentionFilterOptions();
      renderBoardFeed({ isLiveAppend: frame.added, appendCount: frame.append });
      renderTabCounts();
      renderOverview();
      if (isSwarmDashboard() && state.activeTab === 'members') renderWorkers();
      renderRelationshipTab();
    });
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
    if (incoming.codex_thread_id && incoming.codex_thread_id !== existing.codex_thread_id) {
      for (const field of WORKER_MODEL_PRESERVED_FIELDS) merged[field] = incoming[field];
      return merged;
    }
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
    renderRelationshipTab();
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
      if (state.inspectorOpen) {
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
      renderRelationshipTab();
      renderInspector();
      if (prevStatus === 'active' && isRunEnded() && state.selectedRunId && Object.keys(state.humanMessageStates || {}).length > 0) {
        void refreshSnapshot(state.selectedRunId, { silent: true });
      }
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

  function initSwarmDisplay() {
    for (const [destination, nodes, prepend] of [
      [el.swarmRunSignals, [el.runMetaPill, el.projectWriteRisk, el.swarmRunRisk, el.swarmStorageRisk, el.swarmWorkspaceRisk, el.healthBadge], false],
      [document.getElementById('swarmMoreStatus'), [el.runModelBadge, el.globalActiveBadge], false],
      [document.getElementById('swarmMoreActions'), [el.toggleInspectorBtn, el.storageManageBtn, el.themeToggleBtn, el.refreshSnapshotBtn, el.exportDropdown], false],
      [el.swarmSidebarFilters, [document.getElementById('runFilterPills'), el.runModeToggle, el.runSourceToggle], false],
      [el.taskPacketSection.parentElement, [el.taskPacketSection], false],
      [el.graphOptions, [el.graphReadout], true],
    ]) {
      if (!destination) continue;
      for (const node of nodes) {
        if (!node || !node.parentElement) continue;
        swarmPlacements.push({ node, destination, parent: node.parentElement, next: node.nextElementSibling, prepend });
      }
    }
    setSwarmDisplayMounted(true);
    el.swarmMoreBtn.addEventListener('click', () => setSwarmMoreOpen(!state.swarmMoreOpen));
    el.swarmRunRisk.addEventListener('click', () => {
      switchTab('overview');
      const heading = el.overviewContent.querySelector('.swarm-callout > h2');
      if (heading) {
        heading.setAttribute('tabindex', '-1');
        heading.focus();
      }
    });
    el.swarmStorageRisk.addEventListener('click', openStorageModal);
    el.swarmWorkspaceRisk.addEventListener('click', () => {
      const worker = swarmConflictWorker();
      if (worker) void selectWorkerAndOpenInspector(worker.id);
    });
    el.swarmBoardFilterBtn?.addEventListener('click', () => {
      state.swarmBoardFiltersOpen = !state.swarmBoardFiltersOpen;
      syncSwarmBoardFiltersUI();
    });
    el.swarmMemberSearchInput?.addEventListener('input', () => {
      state.swarmMemberSearchQuery = el.swarmMemberSearchInput.value || '';
      renderWorkers();
    });
    el.swarmPacketToggleBtn?.addEventListener('click', () => {
      el.taskPacketSection.open = !el.taskPacketSection.open;
      el.swarmPacketToggleBtn.setAttribute('aria-expanded', String(el.taskPacketSection.open));
      if (el.taskPacketSection.open) {
        const reduced = Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches);
        el.taskPacketSection.scrollIntoView?.({ block: 'nearest', behavior: reduced ? 'auto' : 'smooth' });
      }
    });
    el.taskPacketSection?.addEventListener('toggle', () => {
      el.swarmPacketToggleBtn?.setAttribute('aria-expanded', String(el.taskPacketSection.open));
    });
    el.graphPaceSelect?.addEventListener('change', () => {
      state.graphPlayPace = el.graphPaceSelect.value === 'timed' ? 'timed' : 'even';
      if (state.graphPlaying) startGraphReplay();
    });
    el.graphSpeedSelect?.addEventListener('change', () => {
      const val = Number(el.graphSpeedSelect.value);
      state.graphPlaySpeed = Number.isFinite(val) && val > 0 ? val : 1;
      if (state.graphPlaying) startGraphReplay();
    });
  }

  function syncSwarmBoardFiltersUI() {
    const hasFilter = state.activeChannel !== 'all' || Boolean(state.mentionFilter) || state.boardShowWorkflow;
    const open = state.swarmBoardFiltersOpen || hasFilter;
    el.dashboardShell.classList.toggle('is-board-filters-open', open);
    el.swarmBoardFilterBtn?.setAttribute('aria-expanded', String(open));
    el.swarmBoardFilterDot?.classList.toggle('hidden', !hasFilter);
  }

  function swarmConflictWorker() {
    return state.workers.find((worker) => getWorkerWorkspace(worker)?.status === 'conflict');
  }

  function setSwarmDisplayMounted(mounted) {
    if (state.swarmDisplayMounted === mounted) return;
    if (mounted) {
      state.swarmLegacySidebar = state.sidebarOpen;
      for (const { node, destination, prepend } of swarmPlacements) {
        if (prepend && typeof destination.insertBefore === 'function') destination.insertBefore(node, destination.firstChild);
        else destination.append?.(node);
      }
    } else {
      setSwarmMoreOpen(false, false);
      resetSwarmIdleTimers(false);
      // Restore the original order so each recorded next sibling is already back in its parent.
      for (const { node, parent, next } of [...swarmPlacements].reverse()) parent.insertBefore(node, next);
    }
    state.swarmDisplayMounted = mounted;
    el.dashboardShell.classList.toggle('swarm-display', mounted);
    el.taskPacketSection.open = !mounted;
    el.swarmPacketToggleBtn?.setAttribute('aria-expanded', String(el.taskPacketSection.open));
    for (const control of [
      el.swarmMoreBtn, el.swarmSidebarFilters, el.swarmBoardFilterBtn,
      el.boardShowWorkflowLabel, el.swarmMemberToolbar, el.swarmGraphPaceControls,
      el.swarmGraphSubbar,
    ]) {
      control?.classList.toggle('hidden', !mounted);
    }
    if (mounted) {
      el.toggleSidebarBtn.setAttribute('aria-label', '项目与会话');
      syncSwarmBoardFiltersUI();
      syncSwarmDisplay();
      renderStorageBadge();
    } else {
      el.toggleSidebarBtn.removeAttribute('aria-label');
      el.contextSidebar.inert = false;
      el.dashboardShell.classList.remove(
        'swarm-auto-chrome', 'is-topbar-pinned', 'is-sidebar-pinned',
        'is-bottom-pinned', 'is-bottom-open', 'is-inspector-pinned', 'is-inspector-open', 'is-sidebar-open',
        'is-board-filters-open', 'is-graph-hive', 'is-graph-mentions', 'is-graph-tasks'
      );
      for (const edge of [el.swarmTopEdge, el.swarmLeftEdge, el.swarmRightEdge, el.swarmBottomEdge]) {
        edge?.classList.add('hidden');
      }
      for (const btn of [el.swarmPinTopBtn, el.swarmPinSidebarBtn, el.swarmPinBottomBtn, el.swarmPinRightBtn]) {
        btn?.classList.add('hidden');
      }
      setSwarmTopbarOpen(true, false);
      setSidebarOpen(state.swarmLegacySidebar);
      syncHumanComposerVisibility();
      el.swarmStorageRisk.classList.add('hidden');
      el.swarmWorkspaceRisk.classList.add('hidden');
    }
    renderHealthPill();
  }

  function swarmSidebarOverlay() {
    return window.innerWidth <= 1080 || (swarmAutoChrome() && !state.swarmSidebarPinned);
  }

  function swarmAutoChrome() {
    return state.swarmDisplayMounted && swarmInput.hover?.matches;
  }

  function swarmLayerContains(layer, target) {
    if (!target) return false;
    return Boolean(layer.panel?.contains(target) || layer.trigger?.contains(target));
  }

  function isPointerInSwarmLayer(layer) {
    if (!swarmInput.insideWindow) return false;
    if (swarmLayerContains(layer, swarmInput.pointer)) return true;
    if (typeof layer.panel?.matches === 'function') {
      try { if (layer.panel.matches(':hover')) return true; } catch {}
    }
    if (typeof layer.trigger?.matches === 'function') {
      try { if (layer.trigger.matches(':hover')) return true; } catch {}
    }
    if (Number.isFinite(swarmInput.x) && Number.isFinite(swarmInput.y) && typeof layer.panel?.getBoundingClientRect === 'function') {
      const rect = layer.panel.getBoundingClientRect();
      if (Number.isFinite(rect.left) && Number.isFinite(rect.top) && rect.width > 0 && rect.height > 0) {
        if (swarmInput.x >= rect.left && swarmInput.x <= rect.right && swarmInput.y >= rect.top && swarmInput.y <= rect.bottom) {
          return true;
        }
      }
    }
    return false;
  }

  function isSwarmLayerActiveInput(layer, focused) {
    if (!focused || !swarmLayerContains(layer, focused)) return false;
    if (focused.matches?.('input:not([type="button"]), textarea, select, [contenteditable="true"]')) return true;
    return Boolean(focused.matches?.(':focus-visible'));
  }

  function swarmDialogOpen() {
    return state.cmdPaletteOpen || state.storageModalOpen || state.runStatusModalOpen;
  }

  function swarmIdleEligible(name, layer, focused) {
    if (!swarmAutoChrome() || swarmInput.touch ||
        document.hidden || swarmDialogOpen() ||
        swarmInput.down.size || swarmInput.dragging || swarmInput.composing) return false;
    if (name === 'top' && (!state.swarmTopbarOpen || state.swarmTopbarPinned || !el.exportMenu.classList.contains('hidden'))) return false;
    if (name === 'sidebar' && (!state.sidebarOpen || state.swarmSidebarPinned || state.projectPopoverOpen)) return false;
    if (name === 'bottom' && (!canSendHumanMessage() || !state.swarmBottomOpen || state.swarmBottomPinned)) return false;
    if (name === 'right' && (!state.inspectorOpen || state.swarmInspectorPinned)) return false;
    return !isPointerInSwarmLayer(layer) && !isSwarmLayerActiveInput(layer, focused);
  }

  function clearSwarmIdleTimer(layer) {
    if (layer.timer !== null) clearTimeout(layer.timer);
    layer.timer = null;
  }

  function syncSwarmIdleTimers(focused = document.activeElement) {
    if (!state.swarmDisplayMounted) return;
    for (const [name, layer] of Object.entries(swarmIdle)) {
      if (!swarmIdleEligible(name, layer, focused)) clearSwarmIdleTimer(layer);
      else if (layer.timer === null) {
        layer.timer = setTimeout(() => {
          layer.timer = null;
          if (!swarmIdleEligible(name, layer, document.activeElement)) return;
          if (name === 'top') setSwarmTopbarOpen(false);
          else if (name === 'sidebar') setSidebarOpen(false);
          else if (name === 'bottom') setSwarmBottomOpen(false);
          else if (name === 'right') setInspectorOpen(false);
        }, layer.duration);
      }
    }
  }

  function resetSwarmIdleTimers(reschedule = true) {
    if (!state.swarmDisplayMounted) return;
    for (const layer of Object.values(swarmIdle)) clearSwarmIdleTimer(layer);
    if (reschedule) syncSwarmIdleTimers();
  }

  function saveSwarmDisplay() {
    try {
      const pins = {
        top: Boolean(state.swarmTopbarPinned),
        left: Boolean(state.swarmSidebarPinned),
        bottom: Boolean(state.swarmBottomPinned),
        right: Boolean(state.swarmInspectorPinned),
      };
      localStorage.setItem(SWARM_PINS_KEY, JSON.stringify(pins));
      localStorage.setItem(SWARM_DISPLAY_KEY, state.swarmSidebarPinned ? 'pinned' : 'loose');
    } catch (err) {
      showToast('显示偏好未保存', err.message, 'warning');
    }
  }

  function loadSwarmDisplayPins() {
    let pins = null;
    try {
      const raw = localStorage.getItem(SWARM_PINS_KEY);
      if (raw) pins = JSON.parse(raw);
    } catch {
      pins = null;
    }
    if (pins && typeof pins === 'object') {
      state.swarmTopbarPinned = Boolean(pins.top);
      state.swarmSidebarPinned = Boolean(pins.left);
      state.swarmBottomPinned = Boolean(pins.bottom);
      state.swarmInspectorPinned = Boolean(pins.right);
      return;
    }
    let saved = '';
    try {
      saved = localStorage.getItem(SWARM_DISPLAY_KEY) || '';
    } catch (err) {
      showToast('显示偏好未读取', err.message, 'warning');
    }
    state.swarmSidebarPinned = saved.split(':').at(-1) === 'pinned';
  }

  function setPinButtonState(btn, pinned, visible) {
    if (!btn) return;
    btn.classList.toggle('hidden', !visible);
    btn.setAttribute('aria-pressed', String(pinned));
    const label = btn.querySelector?.('span');
    if (label) label.textContent = pinned ? '已固定' : '固定';
    else btn.textContent = pinned ? '已固定' : '固定';
  }

  function syncSwarmTopbarHeight() {
    if (!state.swarmDisplayMounted || typeof el.dashboardTopbar?.getBoundingClientRect !== 'function') return;
    const h = Math.round(el.dashboardTopbar.getBoundingClientRect().height || 0);
    if (h >= 36 && el.dashboardShell?.style?.setProperty) {
      el.dashboardShell.style.setProperty('--swarm-topbar-h', `${h}px`);
    }
  }

  function syncAvatarStylePreference() {
    const isInitials = state.avatarStyle === 'initials';
    const hasSprites = Boolean(typeof window !== 'undefined' && window.ORCH_MASCOT?.sheets && window.ORCH_MASCOT?.crops);
    if (typeof document !== 'undefined' && document.documentElement) {
      document.documentElement.setAttribute?.('data-avatar-style', isInitials ? 'initials' : 'mascot');
      document.documentElement.classList?.toggle?.('has-mascot', hasSprites);
    }
    const buttons = el.avatarStyleToggle?.querySelectorAll?.('[data-avatar-style]') || [];
    for (const btn of buttons) {
      const val = btn.getAttribute('data-avatar-style');
      const active = (isInitials ? 'initials' : 'mascot') === val;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', String(active));
    }
  }

  function setAvatarStyle(style) {
    state.avatarStyle = style === 'initials' ? 'initials' : 'mascot';
    try {
      localStorage.setItem(AVATAR_STYLE_KEY, state.avatarStyle);
    } catch {
      // ignore storage errors
    }
    syncAvatarStylePreference();
    if (state.loadState === 'ready') {
      renderAll();
    } else {
      renderOverview();
      renderWorkers();
      renderBoardFeed();
      renderRelationshipTab();
      renderInspector();
    }
    renderRunSidebar();
  }

  function renderSwarmDisplayPreference() {
    const auto = Boolean(swarmAutoChrome());
    const allowBottom = canSendHumanMessage();
    el.dashboardShell.classList.toggle('is-topbar-pinned', auto && state.swarmTopbarPinned);
    el.dashboardShell.classList.toggle('is-sidebar-pinned', auto && state.swarmSidebarPinned);
    el.dashboardShell.classList.toggle('is-bottom-pinned', auto && state.swarmBottomPinned && allowBottom);
    el.dashboardShell.classList.toggle('is-inspector-pinned', auto && state.swarmInspectorPinned);
    setPinButtonState(el.swarmPinTopBtn, state.swarmTopbarPinned, auto);
    setPinButtonState(el.swarmPinSidebarBtn, state.swarmSidebarPinned, auto);
    setPinButtonState(el.swarmPinBottomBtn, state.swarmBottomPinned, auto && allowBottom);
    setPinButtonState(el.swarmPinRightBtn, state.swarmInspectorPinned, auto);
    syncAvatarStylePreference();
  }

  function syncSwarmDisplay() {
    resetSwarmIdleTimers(false);
    const auto = Boolean(swarmAutoChrome());
    el.dashboardShell.classList.toggle('swarm-auto-chrome', auto);
    for (const edge of [el.swarmTopEdge, el.swarmLeftEdge, el.swarmRightEdge]) {
      edge?.classList.toggle('hidden', !auto);
    }
    renderSwarmDisplayPreference();
    setSwarmTopbarOpen(!auto || state.swarmTopbarPinned, false);
    setSidebarOpen(auto ? state.swarmSidebarPinned : window.innerWidth > 1080, false);
    syncHumanComposerVisibility({ forceResetOpen: true });
    if (auto && state.swarmInspectorPinned && !state.inspectorOpen) {
      setInspectorOpen(true);
    }
    syncSwarmTopbarHeight();
  }

  function setSwarmTopbarOpen(open, returnFocus = true) {
    const effectiveOpen = Boolean(open || (swarmAutoChrome() && state.swarmTopbarPinned));
    const hadFocus = el.dashboardTopbar.contains(document.activeElement);
    state.swarmTopbarOpen = effectiveOpen;
    if (!effectiveOpen) setSwarmMoreOpen(false, false);
    el.dashboardShell.classList.toggle('is-topbar-open', effectiveOpen);
    el.dashboardTopbar.inert = !effectiveOpen || (state.inspectorOpen && window.innerWidth <= 1080);
    el.swarmTopEdge?.setAttribute('aria-expanded', String(effectiveOpen));
    if (effectiveOpen) syncSwarmTopbarHeight();
    if (!effectiveOpen && hadFocus && returnFocus && !swarmDialogOpen()) el.swarmTopEdge?.focus();
    syncSwarmIdleTimers();
  }

  function setSwarmBottomOpen(open, returnFocus = true) {
    if (!canSendHumanMessage()) {
      clearSwarmIdleTimer(swarmIdle.bottom);
      state.swarmBottomOpen = false;
      el.dashboardShell?.classList.remove('is-bottom-open', 'is-bottom-pinned');
      if (el.humanComposerDock) {
        el.humanComposerDock.open = false;
        el.humanComposerDock.inert = true;
        el.humanComposerDock.classList.add('hidden');
      }
      el.swarmBottomEdge?.classList.add('hidden');
      el.swarmBottomEdge?.setAttribute('aria-expanded', 'false');
      return;
    }
    const effectiveOpen = Boolean(open || (swarmAutoChrome() && state.swarmBottomPinned));
    const hadFocus = el.humanComposerDock.contains(document.activeElement);
    state.swarmBottomOpen = effectiveOpen;
    el.dashboardShell.classList.toggle('is-bottom-open', effectiveOpen);
    el.humanComposerDock.inert = Boolean(swarmAutoChrome() && !effectiveOpen);
    el.swarmBottomEdge?.setAttribute('aria-expanded', String(effectiveOpen));
    if (!effectiveOpen && hadFocus && returnFocus && !swarmDialogOpen()) el.swarmBottomEdge?.focus();
    syncSwarmIdleTimers();
  }

  function toggleSwarmPin(edge) {
    if (edge === 'top') {
      clearSwarmIdleTimer(swarmIdle.top);
      state.swarmTopbarPinned = !state.swarmTopbarPinned;
      renderSwarmDisplayPreference();
      setSwarmTopbarOpen(true, false);
    } else if (edge === 'sidebar') {
      clearSwarmIdleTimer(swarmIdle.sidebar);
      state.swarmSidebarPinned = !state.swarmSidebarPinned;
      renderSwarmDisplayPreference();
      setSidebarOpen(true, false);
    } else if (edge === 'bottom') {
      if (!canSendHumanMessage()) return;
      clearSwarmIdleTimer(swarmIdle.bottom);
      state.swarmBottomPinned = !state.swarmBottomPinned;
      renderSwarmDisplayPreference();
      setSwarmBottomOpen(true, false);
    } else if (edge === 'right') {
      clearSwarmIdleTimer(swarmIdle.right);
      state.swarmInspectorPinned = !state.swarmInspectorPinned;
      renderSwarmDisplayPreference();
      if (state.swarmInspectorPinned && !state.inspectorOpen) setInspectorOpen(true);
    }
    saveSwarmDisplay();
    syncSwarmTopbarHeight();
    syncSwarmIdleTimers();
  }

  function bindSwarmEdgeDisplay() {
    swarmInput.hover = window.matchMedia('(hover: hover) and (pointer: fine)');
    swarmInput.hover.addEventListener?.('change', () => {
      if (state.swarmDisplayMounted) syncSwarmDisplay();
    });
    loadSwarmDisplayPins();
    if (state.swarmDisplayMounted) syncSwarmDisplay();
    const swarmBottomHoverSuppress = { until: 0 };
    for (const [trigger, reveal, entry] of [
      [el.swarmTopEdge, () => setSwarmTopbarOpen(true), el.cmdPaletteTrigger],
      [el.swarmLeftEdge, () => setSidebarOpen(true), el.runSearchInput],
      [el.swarmBottomEdge, () => setSwarmBottomOpen(true), el.humanMessageInput],
      [el.swarmRightEdge, () => { setInspectorOpen(true); renderInspector(); }, el.inspectorTitle],
    ]) {
      if (!trigger) continue;
      trigger.addEventListener('pointerenter', (evt) => {
        if (!swarmAutoChrome() || evt.pointerType === 'touch' || swarmDialogOpen()) return;
        if (trigger === el.swarmBottomEdge && (!canSendHumanMessage() || Date.now() < swarmBottomHoverSuppress.until)) return;
        swarmInput.insideWindow = true;
        swarmInput.pointer = trigger;
        swarmInput.touch = false;
        if (Number.isFinite(evt.clientX)) { swarmInput.x = evt.clientX; swarmInput.y = evt.clientY; }
        reveal();
      });
      trigger.addEventListener('click', (evt) => {
        if (!swarmAutoChrome() || swarmDialogOpen()) return;
        if (trigger === el.swarmBottomEdge) {
          if (!canSendHumanMessage()) return;
          swarmBottomHoverSuppress.until = 0;
        }
        reveal();
        if (trigger === el.swarmBottomEdge) {
          if (el.humanComposerDock) el.humanComposerDock.open = true;
          entry?.focus();
        } else if (evt?.detail === 0 || trigger === el.swarmTopEdge) {
          entry?.focus();
        }
      });
    }
    el.humanComposerDock?.addEventListener('swarm:suppress-bottom-hover', () => {
      swarmBottomHoverSuppress.until = Date.now() + 500;
    });
    el.humanComposerDock?.addEventListener('toggle', () => {
      if (!canSendHumanMessage()) {
        el.humanComposerDock.open = false;
        return;
      }
      if (!state.swarmDisplayMounted || !el.humanComposerDock.open) return;
      if (state.swarmBottomOpen) el.humanMessageInput?.focus();
    });
    el.swarmPinTopBtn?.addEventListener('click', (evt) => { evt.stopPropagation(); toggleSwarmPin('top'); });
    el.swarmPinSidebarBtn?.addEventListener('click', (evt) => { evt.stopPropagation(); toggleSwarmPin('sidebar'); });
    el.swarmPinBottomBtn?.addEventListener('click', (evt) => { evt.preventDefault(); evt.stopPropagation(); toggleSwarmPin('bottom'); });
    el.swarmPinRightBtn?.addEventListener('click', (evt) => { evt.stopPropagation(); toggleSwarmPin('right'); });
    el.swarmSidebarFilters?.addEventListener('toggle', () => syncSwarmIdleTimers());

    // Keep pointer state synchronized across hover, move, and leaving the browser viewport.
    const trackPointer = (evt) => {
      swarmInput.touch = evt.pointerType === 'touch';
      swarmInput.insideWindow = true;
      if (Number.isFinite(evt.clientX) && Number.isFinite(evt.clientY)) {
        swarmInput.x = evt.clientX;
        swarmInput.y = evt.clientY;
      }
      swarmInput.pointer = evt.type === 'pointerout' ? evt.relatedTarget : evt.target;
      if (evt.type === 'pointerout' && !evt.relatedTarget) {
        swarmInput.insideWindow = false;
        swarmInput.x = NaN;
        swarmInput.y = NaN;
      }
      syncSwarmIdleTimers();
    };
    document.addEventListener('pointerover', trackPointer);
    document.addEventListener('pointerout', trackPointer);
    document.addEventListener('pointermove', (evt) => {
      if (evt.pointerType === 'touch') return;
      swarmInput.touch = false;
      swarmInput.insideWindow = true;
      if (Number.isFinite(evt.clientX) && Number.isFinite(evt.clientY)) {
        swarmInput.x = evt.clientX;
        swarmInput.y = evt.clientY;
      }
      swarmInput.pointer = evt.target;
      syncSwarmIdleTimers();
    }, { passive: true });
    document.documentElement?.addEventListener('mouseleave', () => {
      swarmInput.insideWindow = false;
      swarmInput.pointer = null;
      swarmInput.x = NaN;
      swarmInput.y = NaN;
      syncSwarmIdleTimers();
    });
    document.addEventListener('pointerdown', (evt) => {
      swarmInput.down.add(evt.pointerId);
      trackPointer(evt);
    }, true);
    const endPointer = (evt) => {
      swarmInput.down.delete(evt.pointerId);
      syncSwarmIdleTimers();
    };
    window.addEventListener('pointerup', endPointer, true);
    window.addEventListener('pointercancel', endPointer, true);
    for (const [event, dragging] of [['dragstart', true], ['dragend', false], ['drop', false]]) {
      document.addEventListener(event, () => {
        swarmInput.dragging = dragging;
        syncSwarmIdleTimers();
      });
    }
    for (const [event, composing] of [['compositionstart', true], ['compositionend', false]]) {
      document.addEventListener(event, () => {
        swarmInput.composing = composing;
        syncSwarmIdleTimers();
      });
    }
    document.addEventListener('focusin', (evt) => syncSwarmIdleTimers(evt.target));
    document.addEventListener('focusout', (evt) => syncSwarmIdleTimers(evt.relatedTarget));
    window.addEventListener('blur', () => {
      swarmInput.down.clear();
      swarmInput.dragging = swarmInput.composing = false;
      swarmInput.insideWindow = false;
      swarmInput.pointer = null;
      swarmInput.x = NaN;
      swarmInput.y = NaN;
      syncSwarmIdleTimers();
    });
    window.addEventListener('focus', () => syncSwarmIdleTimers());
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        resetSwarmIdleTimers(false);
        swarmInput.down.clear();
        swarmInput.dragging = swarmInput.composing = false;
      } else {
        syncSwarmIdleTimers();
      }
    });
  }

  function setSwarmMoreOpen(open, returnFocus = true) {
    if (state.swarmMoreOpen === open) return;
    const hadFocus = el.swarmMorePanel.contains(document.activeElement);
    if (!open) closeExportMenu();
    state.swarmMoreOpen = open;
    if (open) state.swarmFrontLayer = 'more';
    el.swarmMorePanel.classList.toggle('hidden', !open);
    el.swarmMorePanel.inert = !open;
    el.swarmMoreBtn.setAttribute('aria-expanded', String(open));
    if (!open && returnFocus && hadFocus && !swarmDialogOpen()) el.swarmMoreBtn.focus();
    syncSwarmIdleTimers();
  }

  function setSidebarOpen(open, returnFocus = true) {
    const effectiveOpen = Boolean(open || (swarmAutoChrome() && state.swarmSidebarPinned));
    const changed = state.sidebarOpen !== effectiveOpen;
    const hadFocus = state.swarmDisplayMounted && el.contextSidebar.contains(document.activeElement);
    if (state.swarmDisplayMounted && changed && !effectiveOpen) {
      state.swarmSidebarScroll = el.runSidebarList.scrollTop;
      if (state.projectPopoverOpen) setProjectPopoverOpen(false);
    }
    state.sidebarOpen = effectiveOpen;
    const overlay = swarmSidebarOverlay();
    el.contextSidebar.classList.toggle('is-collapsed', !state.sidebarOpen);
    el.dashboardShell.classList.toggle('is-sidebar-open', state.sidebarOpen);
    el.toggleSidebarBtn.setAttribute('aria-expanded', state.sidebarOpen ? 'true' : 'false');
    el.sidebarBackdrop.classList.toggle('hidden', !(state.sidebarOpen && overlay && !swarmAutoChrome()));
    if (state.swarmDisplayMounted) {
      el.swarmLeftEdge?.setAttribute('aria-expanded', String(state.sidebarOpen));
      el.contextSidebar.inert = !state.sidebarOpen;
      if (changed && effectiveOpen) {
        state.swarmFrontLayer = 'sidebar';
        el.runSidebarList.scrollTop = state.swarmSidebarScroll;
      }
      if (!effectiveOpen && returnFocus && hadFocus && !swarmDialogOpen()) (state.swarmTopbarOpen ? el.toggleSidebarBtn : el.swarmLeftEdge)?.focus();
      if (changed) syncSwarmIdleTimers();
    }
  }

  function setProjectPopoverOpen(open) {
    const changed = state.projectPopoverOpen !== Boolean(open);
    if (open && state.swarmDisplayMounted) closeExportMenu();
    state.projectPopoverOpen = Boolean(open);
    el.projectPopover.classList.toggle('hidden', !state.projectPopoverOpen);
    el.projectSwitcherBtn.setAttribute('aria-expanded', state.projectPopoverOpen ? 'true' : 'false');
    if (state.projectPopoverOpen) {
      state.projectSearchQuery = '';
      el.projectSearchInput.value = '';
      renderProjectPopover();
      el.projectSearchInput.focus();
    }
    if (changed) syncSwarmIdleTimers();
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
          ${withSession && r.mode ? `<span class="chip-tag ${getModeTone(r.mode)}"><span class="mascot-mini-icon" data-mv="${escapeHtml(modeMascotVariant(r.mode))}" data-mc="head" aria-hidden="true"></span>${escapeHtml(MODE_BADGES[r.mode])}</span>` : ''}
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
    if (state.swarmDisplayMounted) {
      const count = Number(filter !== 'all') + Number(state.allModes) + Number(state.runSource !== 'all');
      el.swarmFilterCount.textContent = count ? ` · ${count} 项生效` : '';
    }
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
    syncSwarmIdleTimers();
  }

  function closeCommandPalette(returnFocus = true) {
    if (!state.cmdPaletteOpen) return;
    state.cmdPaletteOpen = false;
    el.cmdPaletteBackdrop.setAttribute('aria-hidden', 'true');
    el.cmdPaletteBackdrop.classList.add('hidden');
    if (returnFocus) {
      const target = state.cmdActiveOnly ? el.globalActiveBadge : el.cmdPaletteTrigger;
      (target.closest('.hidden, [inert]') && swarmAutoChrome() ? el.swarmTopEdge : target).focus();
    }
    syncSwarmIdleTimers();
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
    const warning = el.projectWriteRisk;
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
    if (swarmPlacements.length && (run || !state.selectedRunId)) setSwarmDisplayMounted(isSwarmDashboard());
    const effectiveMode = String(run?.mode || PAGE_MODE || '').toLowerCase();
    if (effectiveMode && el.dashboardShell?.setAttribute) {
      el.dashboardShell.setAttribute('data-mode', effectiveMode);
    }
    syncModeChromeMascot(effectiveMode);
    el.dashboardShell.classList.toggle('swarm-dashboard', isSwarmDashboard());
    el.contextStatus.textContent = state.snapshotSyncError ? `同步失败，当前显示上次成功加载的快照：${state.snapshotSyncError}` :
      state.loadState === 'error' ? `加载失败：${state.loadError}。可切换项目或入口，也可点击「立即同步」重试。` : state.loadState === 'loading' ? '正在加载所选任务…' : '';
    el.contextStatus.classList.toggle('hidden', !el.contextStatus.textContent);
    el.contextStatus.classList.toggle('is-error', state.loadState === 'error' || Boolean(state.snapshotSyncError));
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
      syncHumanComposerVisibility();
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
    syncHumanComposerVisibility();
  }

  function renderTabCounts() {
    el.tabBoardCount.textContent = String(state.boardTotal ?? state.messages.length);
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
    if (tabName === 'board' && state.autoScroll && (!isSwarmDashboard() || !state.boardNewCount)) {
      scrollFeedToBottom();
    } else if (tabName === 'members') {
      renderWorkers();
    } else if (tabName === 'graph') {
      renderRelationshipTab();
    }
    el.tabButtons.find((btn) => btn.getAttribute('data-tab') === tabName)?.focus();
  }

  function syncInspectorMode() {
    const modal = state.inspectorOpen && window.innerWidth <= 1080;
    for (const background of el.inspectorBackground) background.inert = modal || (background === el.dashboardTopbar && !state.swarmTopbarOpen);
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
    if (!open && swarmAutoChrome() && state.swarmInspectorPinned) {
      state.swarmInspectorPinned = false;
      renderSwarmDisplayPreference();
      saveSwarmDisplay();
    }
    if (open && !wasOpen) {
      const trigger = document.activeElement;
      state.inspectorReturnFocus = { trigger, workerId: trigger?.closest('[data-worker-id]')?.getAttribute('data-worker-id') };
    }
    state.inspectorOpen = Boolean(open);
    el.inspectorDrawer.classList.toggle('hidden', !state.inspectorOpen);
    el.dashboardShell.classList.toggle('is-inspector-open', state.inspectorOpen);
    el.swarmRightEdge?.setAttribute('aria-expanded', String(state.inspectorOpen));
    el.toggleInspectorBtn.classList.toggle('active', state.inspectorOpen);
    el.toggleInspectorBtn.setAttribute('aria-expanded', state.inspectorOpen ? 'true' : 'false');
    syncInspectorMode();
    if (open && !wasOpen && !(swarmAutoChrome() && swarmInput.pointer === el.swarmRightEdge)) el.inspectorTitle.focus();
    if (!open && wasOpen) {
      const { trigger, workerId } = state.inspectorReturnFocus || {};
      const hadFocus = el.inspectorDrawer.contains(document.activeElement);
      if (hadFocus || !swarmAutoChrome()) {
        let target = trigger?.isConnected ? trigger : workerId ? el.workersList.querySelector(`[data-worker-id="${CSS.escape(workerId)}"]`) : null;
        if (!target || target.closest('.hidden, [inert]')) {
          target = !state.swarmTopbarOpen ? (el.swarmRightEdge || el.swarmTopEdge) : state.swarmDisplayMounted && !state.swarmMoreOpen ? el.swarmMoreBtn : el.toggleInspectorBtn;
        }
        target?.focus();
      }
      state.inspectorReturnFocus = null;
    }
    if (wasOpen !== state.inspectorOpen) syncSwarmIdleTimers();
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
      el.taskPacketBody.innerHTML = renderMascotEmptyState('当前运行任务尚未冻结任务包，选择已有任务包或等待主协调者下发。');
      return;
    }

    const version = tp.version ? `v${tp.version}` : 'v1';
    const status = String(tp.status || 'active').toLowerCase();
    const statusTone = (status === 'active' || status === 'frozen')
      ? 'tint-success'
      : status === 'draft_review'
        ? 'tint-warning'
        : 'tint-muted';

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
    const tpContractsHtml = renderTaskPacketStructuredContracts(tp);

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
      ${tpContractsHtml}
    `;
  }

  function normalizeStringList(raw) {
    const parsed = safeJsonParse(raw, raw);
    if (!parsed) return [];
    if (Array.isArray(parsed)) {
      return parsed
        .map((item) => {
          if (typeof item === 'string') return item.trim();
          if (item && typeof item === 'object') {
            return String(item.text || item.decision || item.title || item.path || item.summary || JSON.stringify(item)).trim();
          }
          return String(item || '').trim();
        })
        .filter(Boolean);
    }
    if (typeof parsed === 'string') {
      const s = parsed.trim();
      return s ? [s] : [];
    }
    return [];
  }

  function normalizeInterfaceContractsList(raw) {
    const parsed = safeJsonParse(raw, raw);
    const items = [];
    if (Array.isArray(parsed)) {
      parsed.forEach((entry, idx) => {
        if (typeof entry === 'string' && entry.trim()) {
          items.push({
            name: `contract_${idx + 1}`,
            signature: entry.trim(),
            producerStep: '',
            consumerSteps: [],
            contractPaths: [],
            upstreamMergeReady: false,
            contractDigests: [],
          });
        } else if (entry && typeof entry === 'object') {
          const producer = String(
            entry.producer_step_key || entry.producer_step || entry.provider_step || entry.from_step || entry.owner_step || entry.producer || entry.provider || ''
          ).trim();
          const consumersRaw = entry.consumer_step_keys ?? entry.consumer_steps ?? entry.consumers ?? entry.to_steps ?? entry.target_steps ?? entry.consumer_step_key ?? entry.consumer_step ?? entry.consumer;
          const consumerSteps = Array.isArray(consumersRaw)
            ? consumersRaw.map((c) => String(c || '').trim()).filter(Boolean)
            : (typeof consumersRaw === 'string' && consumersRaw.trim() ? [consumersRaw.trim()] : []);
          const pathsRaw = entry.contract_files ?? entry.contract_paths ?? entry.paths ?? entry.files ?? entry.contract_file ?? entry.path ?? entry.file;
          const contractPaths = Array.isArray(pathsRaw)
            ? pathsRaw.map((p) => String(p || '').trim()).filter(Boolean)
            : (typeof pathsRaw === 'string' && pathsRaw.trim() ? [pathsRaw.trim()] : []);
          let digests = [];
          if (Array.isArray(entry.contract_digests) && entry.contract_digests.length > 0) {
            digests = entry.contract_digests;
          } else if (entry.contract_file_digests && typeof entry.contract_file_digests === 'object') {
            digests = Object.entries(entry.contract_file_digests).map(([p, s]) => ({ path: String(p), sha256: String(s || '') }));
          } else if (entry.sha256 || entry.digest) {
            digests = [{ path: contractPaths[0] || '', sha256: String(entry.sha256 || entry.digest) }];
          }
          const explicitMergeReady = typeof entry.upstream_merged_ready === 'boolean'
            ? entry.upstream_merged_ready
            : (typeof entry.upstream_merge_ready === 'boolean'
                ? entry.upstream_merge_ready
                : (typeof entry.merge_ready === 'boolean' ? entry.merge_ready : null));
          items.push({
            name: String(entry.title || entry.name || entry.interface || entry.id || entry.contract_id || entry.symbol || `contract_${idx + 1}`).trim(),
            signature: String(entry.signature || entry.schema || entry.spec || entry.summary || entry.description || entry.title || entry.name || '').trim(),
            producerStep: producer,
            consumerSteps,
            contractPaths,
            upstreamMergeReady: explicitMergeReady,
            upstreamStepState: String(entry.producer_state || entry.upstream_step_state || ''),
            contractDigests: digests,
          });
        }
      });
    } else if (parsed && typeof parsed === 'object') {
      for (const [k, val] of Object.entries(parsed)) {
        if (typeof val === 'string') {
          items.push({
            name: String(k),
            signature: val.trim(),
            producerStep: '',
            consumerSteps: [],
            contractPaths: [],
            upstreamMergeReady: false,
            contractDigests: [],
          });
        } else if (val && typeof val === 'object') {
          items.push(...normalizeInterfaceContractsList([{ name: k, ...val }]));
        }
      }
    }
    return items;
  }

  function renderTaskPacketStructuredContracts(tp) {
    if (!tp) return '';
    const verKey = tp.version != null ? String(tp.version) : '';
    const snapEntry = (verKey && state.packetContracts?.by_version?.[verKey]) || state.packetContracts || null;
    const runMeta = safeJsonParse(state.run?.metadata ?? state.run?.metadata_json, {}) || {};
    const rawMetaContracts = runMeta.packet_contracts && typeof runMeta.packet_contracts === 'object'
      ? (verKey && runMeta.packet_contracts.by_version?.[verKey] ? runMeta.packet_contracts.by_version[verKey] : runMeta.packet_contracts)
      : null;

    const lockedDecisions = normalizeStringList(
      snapEntry?.locked_decisions ?? tp.locked_decisions ?? tp.locked_decisions_json ?? rawMetaContracts?.locked_decisions
    );
    const nonGoals = normalizeStringList(
      snapEntry?.non_goals ?? tp.non_goals ?? tp.non_goals_json ?? rawMetaContracts?.non_goals
    );
    const sharedReadonlyPaths = normalizeStringList(
      snapEntry?.shared_readonly_paths ?? tp.shared_readonly_paths ?? tp.shared_readonly_paths_json ?? rawMetaContracts?.shared_readonly_paths
    );
    const interfaceContracts = normalizeInterfaceContractsList(
      snapEntry?.interface_contracts ?? tp.interface_contracts ?? tp.interface_contracts_json ?? rawMetaContracts?.interface_contracts
    );

    if (!lockedDecisions.length && !nonGoals.length && !sharedReadonlyPaths.length && !interfaceContracts.length) {
      return '';
    }

    const violations = Array.isArray(snapEntry?.readonly_violations) ? snapEntry.readonly_violations : [];
    const roBadge = sharedReadonlyPaths.length
      ? (violations.length > 0
          ? `<span class="pill-badge tint-danger tabular">只读越界 ${violations.length}</span>`
          : '<span class="pill-badge tint-success">零越界保护中</span>')
      : '';

    return `
      <div class="tp-structured-contracts">
        ${(lockedDecisions.length || nonGoals.length) ? `
          <div class="tp-two-col">
            <div>
              <div class="tp-field-label">锁定架构决策（locked_decisions）</div>
              ${lockedDecisions.length
                ? `<ul class="criteria-list">${lockedDecisions.map((d) => `<li class="criteria-item"><span class="criteria-mark">✓</span><span>${escapeHtml(d)}</span></li>`).join('')}</ul>`
                : '<div class="muted-caption">未登记锁定决策。</div>'}
            </div>
            <div>
              <div class="tp-field-label">明确不做边界（non_goals）</div>
              ${nonGoals.length
                ? `<ul class="criteria-list">${nonGoals.map((n) => `<li class="criteria-item"><span class="criteria-mark criteria-mark-pending">⊘</span><span>${escapeHtml(n)}</span></li>`).join('')}</ul>`
                : '<div class="muted-caption">未登记排除项。</div>'}
            </div>
          </div>
        ` : ''}
        ${sharedReadonlyPaths.length ? `
          <div>
            <div class="tp-field-label">共享只读保护路径（shared_readonly_paths） ${roBadge}</div>
            <div class="ownership-paths">
              ${sharedReadonlyPaths.map((p) => `<span class="path-chip">${escapeHtml(p)}</span>`).join('')}
            </div>
          </div>
        ` : ''}
        ${interfaceContracts.length ? `
          <div>
            <div class="tp-field-label">跨模块接口契约（interface_contracts · ${interfaceContracts.length}）</div>
            <div class="ag-table-scroll">
              <table class="ag-focal-table">
                <thead>
                  <tr>
                    <th>接口 / 契约签名</th>
                    <th>提供方 → 消费方</th>
                    <th>契约路径</th>
                  </tr>
                </thead>
                <tbody>
                  ${interfaceContracts.map((ic) => {
                    const route = [
                      ic.producerStep || '上游',
                      '→',
                      ic.consumerSteps.length ? ic.consumerSteps.join(', ') : '下游消费方',
                    ].join(' ');
                    return `<tr>
                      <td><strong class="mono">${escapeHtml(ic.name)}</strong>${ic.signature && ic.signature !== ic.name ? `<div class="muted-caption mono">${escapeHtml(ic.signature)}</div>` : ''}</td>
                      <td class="mono">${escapeHtml(route)}</td>
                      <td>${ic.contractPaths.length ? `<div class="ownership-paths">${ic.contractPaths.map((p) => `<span class="path-chip">${escapeHtml(p)}</span>`).join('')}</div>` : '<span class="muted-caption">—</span>'}</td>
                    </tr>`;
                  }).join('')}
                </tbody>
              </table>
            </div>
          </div>
        ` : ''}
      </div>
    `;
  }

  function parseFileOwnershipRows(ownership) {
    const rows = [];
    if (!ownership || typeof ownership === 'string') return rows;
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
    return rows;
  }

  function getMemberOwnedPaths(name) {
    const target = normalizeHandle(name || '').toLowerCase();
    if (!target || !state.taskPacket) return [];
    const ownershipRaw = state.taskPacket.file_ownership !== undefined
      ? state.taskPacket.file_ownership
      : state.taskPacket.file_ownership_json;
    const ownership = safeJsonParse(ownershipRaw, null);
    const rows = parseFileOwnershipRows(ownership);
    const paths = [];
    const seen = new Set();
    for (const row of rows) {
      const ownerKey = normalizeHandle(row.owner).toLowerCase();
      if (ownerKey !== target) continue;
      for (const f of row.files || []) {
        const text = typeof f === 'object' ? JSON.stringify(f) : String(f || '').trim();
        if (text && !seen.has(text)) {
          seen.add(text);
          paths.push(text);
        }
      }
    }
    return paths;
  }

  function getOwnershipSummary() {
    if (!state.taskPacket) return { ownerCount: 0, pathCount: 0 };
    const ownershipRaw = state.taskPacket.file_ownership !== undefined
      ? state.taskPacket.file_ownership
      : state.taskPacket.file_ownership_json;
    const ownership = safeJsonParse(ownershipRaw, null);
    const rows = parseFileOwnershipRows(ownership);
    const owners = new Set();
    let pathCount = 0;
    for (const row of rows) {
      const clean = normalizeHandle(row.owner).toLowerCase();
      if (clean && !['shared', 'unassigned'].includes(clean)) owners.add(clean);
      pathCount += (row.files || []).filter(Boolean).length;
    }
    return { ownerCount: owners.size, pathCount };
  }

  function renderFileOwnershipMatrix(ownership) {
    if (!ownership) {
      return '<div class="muted-caption">暂未登记文件所有权矩阵。</div>';
    }

    if (typeof ownership === 'string') {
      return `<p class="tp-goal-text">${escapeHtml(ownership)}</p>`;
    }

    const rows = parseFileOwnershipRows(ownership);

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
                const lowerOwner = cleanOwner.toLowerCase();
                const isNamedOwner = Boolean(cleanOwner && !['shared', 'unassigned'].includes(lowerOwner));
                const ownerDisplay = isNamedOwner
                  ? `@${cleanOwner}`
                  : (lowerOwner === 'shared' ? '共享' : '未分配');
                const ownerWorker = isNamedOwner ? findSwarmOverviewWorker(cleanOwner) : null;
                const ownerRole = ownerWorker?.role || (lowerOwner === 'coordinator' ? 'coordinator' : 'unknown');
                const ownerCellHtml = isNamedOwner
                  ? `<span class="ag-member-chip" title="@${escapeHtml(cleanOwner)}">${renderSwarmAvatar(cleanOwner, ownerRole, 'xs', null)}<span class="ag-member-chip-name mono">@${escapeHtml(cleanOwner)}</span></span>`
                  : escapeHtml(ownerDisplay);
                return `
                  <tr>
                    <td class="ownership-col-member mono">${ownerCellHtml}</td>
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
    if (isSwarmDashboard()) {
      const detailKey = 'members-session-subagents';
      return `
        <details class="ag-retired-group unregistered-subagents-wrap" data-overview-detail="${detailKey}" ${state.overviewExpanded.has(detailKey) ? 'open' : ''}>
          <summary><span class="tabular">主会话未登记原生子代理 · ${state.sessionSubagents.length}</span>${AG_CHEVRON_DOWN_SVG}</summary>
          ${renderSubagentTree(state.sessionSubagents, false)}
        </details>
      `;
    }
    return `
      <div class="member-group-block unregistered-subagents-wrap">
        <div class="member-group-label tabular">主会话未登记原生子代理 · ${state.sessionSubagents.length}</div>
        ${renderSubagentTree(state.sessionSubagents, false)}
      </div>
    `;
  }

  let mascotStylesInjected = false;

  function loadAvatarStyle() {
    try {
      const saved = localStorage.getItem(AVATAR_STYLE_KEY);
      state.avatarStyle = saved === 'initials' ? 'initials' : 'mascot';
    } catch {
      state.avatarStyle = 'mascot';
    }
    syncAvatarStylePreference();
  }

  function isMascotEnabled() {
    if (state.avatarStyle === 'initials') return false;
    const m = typeof window !== 'undefined' ? window.ORCH_MASCOT : null;
    return Boolean(m && m.sheets && m.crops);
  }

  function injectMascotStyles() {
    if (mascotStylesInjected || typeof document === 'undefined') return;
    const m = typeof window !== 'undefined' ? window.ORCH_MASCOT : null;
    if (!m || !m.sheets || !m.crops) return;
    const headSize = Number(m.crops.head?.size) || 24;
    const headFrames = Array.isArray(m.crops.head?.frames) ? m.crops.head.frames.length : 3;
    const fullSize = Number(m.crops.full?.size) || 48;
    const fullFrames = Array.isArray(m.crops.full?.frames) ? m.crops.full.frames.length : 6;
    const rules = [
      `:root { --mascot-head-size: ${headSize}px; --mascot-head-frames: ${headFrames}; --mascot-full-size: ${fullSize}px; --mascot-full-frames: ${fullFrames}; }`,
    ];
    for (const [variant, crops] of Object.entries(m.sheets)) {
      if (!/^[a-z0-9_-]+$/i.test(variant) || !crops || typeof crops !== 'object') continue;
      if (typeof crops.head === 'string' && crops.head.startsWith('data:image/')) {
        rules.push(`[data-mv="${variant}"][data-mc="head"] { background-image: url("${crops.head}"); }`);
      }
      if (typeof crops.full === 'string' && crops.full.startsWith('data:image/')) {
        rules.push(`[data-mv="${variant}"][data-mc="full"] { background-image: url("${crops.full}"); }`);
      }
    }
    if (typeof m.overlays?.z === 'string' && m.overlays.z.startsWith('data:image/')) {
      rules.push(`.mascot-ov-z { background-image: url("${m.overlays.z}"); }`);
    }
    if (typeof m.overlays?.alert === 'string' && m.overlays.alert.startsWith('data:image/')) {
      rules.push(`.mascot-ov-alert { background-image: url("${m.overlays.alert}"); }`);
    }
    const existing = typeof document.getElementById === 'function' ? document.getElementById('mascot-sheets') : null;
    const styleEl = (existing && existing.tagName === 'STYLE') ? existing : document.createElement?.('style');
    if (!styleEl) return;
    styleEl.id = 'mascot-sheets';
    styleEl.textContent = rules.join('\n');
    if (!existing || existing !== styleEl) {
      (document.head || document.documentElement)?.appendChild?.(styleEl);
    }
    document.documentElement?.classList?.add?.('has-mascot');
    mascotStylesInjected = true;
  }

  function renderMascotEmptyState(message, extraClass = '') {
    const cls = extraClass ? `empty-state empty-mascot ${extraClass}` : 'empty-state empty-mascot';
    return `<div class="${cls}">${renderSwarmAvatar('coordinator', 'coordinator', 'full2', 'waiting')}<p class="empty-mascot-text">${escapeHtml(message)}</p></div>`;
  }

  function swarmAvatarTone(name) {
    const text = String(name || '');
    let hash = 0;
    for (let i = 0; i < text.length; i += 1) hash = (hash * 31 + text.charCodeAt(i)) >>> 0;
    return hash % 6;
  }

  function mascotVariant(name, role = 'unknown') {
    const clean = normalizeHandle(name || '');
    const lower = clean.toLowerCase();
    const normRole = String(role || '').toLowerCase();
    if (lower === 'coordinator' || normRole === 'coordinator') return 'coordinator';
    if (lower === 'human' || normRole === 'human') return 'human';
    return `worker-${swarmAvatarTone(clean || normRole)}`;
  }

  function mascotStateOf(workerOrHandle) {
    const ended = isRunEnded();
    const isObj = Boolean(workerOrHandle && typeof workerOrHandle === 'object');
    const rawName = isObj ? (workerOrHandle.name || '') : String(workerOrHandle || '');
    const clean = normalizeHandle(rawName);
    const lower = clean.toLowerCase();
    const roleLower = isObj ? String(workerOrHandle.role || '').toLowerCase() : '';

    if (lower === 'coordinator' || roleLower === 'coordinator') {
      if (ended) return 'done';
      const msgs = Array.isArray(state.messages) ? state.messages : [];
      let latestCoord = null;
      for (let i = msgs.length - 1; i >= 0; i -= 1) {
        if (normalizeHandle(msgs[i]?.sender || '').toLowerCase() === 'coordinator') {
          latestCoord = msgs[i];
          break;
        }
      }
      if (latestCoord) {
        const ts = parseTimestampMs(latestCoord.created_at);
        if (ts !== null && Date.now() - ts <= 90000) return 'working';
      }
      return 'waiting';
    }

    let worker = isObj ? workerOrHandle : null;
    if (!worker && clean) {
      const workers = Array.isArray(state.workers) ? state.workers : [];
      worker = workers.find((item) => normalizeHandle(item?.name || '').toLowerCase() === lower) || null;
    }
    if (!worker) return ended ? 'done' : 'waiting';

    if (isLeftoverWorker(worker)) return 'stopped';
    const st = String(worker.status || '').toLowerCase();
    if (st === 'stopped' || st === 'killed') return 'stopped';
    if (ended) return 'done';
    if (isWorkerStalled(worker)) return 'stalled';
    if (st === 'working') return 'working';
    if (st === 'waiting') return 'waiting';
    return 'waiting';
  }

  function renderSwarmAvatar(name, role = 'unknown', size = 'md', avatarState = null) {
    const clean = normalizeHandle(name || '');
    const normRole = String(role || '').toLowerCase();
    const variant = mascotVariant(clean, normRole);
    const validSize = ['xs', 'sm', 'md', 'lg', 'xl', 'full', 'full2'].includes(size) ? size : 'md';
    const validState = ['working', 'waiting', 'stalled', 'stopped', 'done'].includes(avatarState) ? avatarState : null;
    const stateCls = validState ? ` is-state-${validState}` : '';
    const dotHtml = validState === 'working' ? '<span class="mascot-dot"></span>' : '';

    if (variant === 'human') {
      return `<span class="ag-avatar ag-avatar-${validSize} ag-avatar-human${stateCls}" aria-hidden="true">人${dotHtml}</span>`;
    }

    if (isMascotEnabled()) {
      injectMascotStyles();
      const crop = (validSize === 'full' || validSize === 'full2') ? 'full' : 'head';
      const sheet = window.ORCH_MASCOT?.sheets?.[variant]?.[crop];
      if (typeof sheet === 'string' && sheet.startsWith('data:image/')) {
        const mascotStateCls = validState ? ` mascot-state-${validState}` : ' mascot-state-static';
        const overlayHtml = validState === 'waiting'
          ? '<span class="mascot-ov mascot-ov-z"></span>'
          : validState === 'stalled'
            ? '<span class="mascot-ov mascot-ov-alert"></span>'
            : '';
        return `<span class="ag-avatar ag-avatar-${validSize} mascot-avatar mascot-size-${validSize} mascot-crop-${crop} mascot-var-${variant}${mascotStateCls}" aria-hidden="true"><span class="mascot-sprite" data-mv="${variant}" data-mc="${crop}"></span>${dotHtml}${overlayHtml}</span>`;
      }
    }

    if (variant === 'coordinator') {
      const iconSizes = { xs: 13, sm: 14, md: 18, lg: 24, xl: 34, full: 24, full2: 40 };
      const iconSize = iconSizes[validSize] || 18;
      return `<span class="ag-avatar ag-avatar-${validSize} ag-avatar-coord${stateCls}" aria-hidden="true"><svg viewBox="0 0 24 24" width="${iconSize}" height="${iconSize}" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 20.5 7 20.5 17 12 22 3.5 17 3.5 7 12 2"></polygon><circle cx="12" cy="12" r="2.6" fill="currentColor" stroke="none"></circle></svg>${dotHtml}</span>`;
    }

    const initials = (clean.replace(/[^a-zA-Z0-9\u4e00-\u9fa5]/g, '').slice(0, 2) || clean.slice(0, 2) || '?').toUpperCase();
    const tone = swarmAvatarTone(clean || normRole);
    return `<span class="ag-avatar ag-avatar-${validSize} ag-avatar-tone-${tone}${stateCls}" aria-hidden="true">${escapeHtml(initials)}${dotHtml}</span>`;
  }

  function renderMemberChip(name, role = 'unknown', avatarState = null) {
    const clean = normalizeHandle(name || '');
    if (!clean) return '';
    let resolvedRole = role;
    if (!resolvedRole || resolvedRole === 'unknown') {
      const lower = clean.toLowerCase();
      if (lower === 'coordinator') resolvedRole = 'coordinator';
      else if (lower === 'human') resolvedRole = 'human';
      else {
        const workers = Array.isArray(state.workers) ? state.workers : [];
        const matched = workers.find((item) => normalizeHandle(item?.name || '').toLowerCase() === lower);
        if (matched?.role) resolvedRole = matched.role;
      }
    }
    return `<span class="ag-member-chip" title="@${escapeHtml(clean)}">${renderSwarmAvatar(clean, resolvedRole, 'xs', avatarState)}<span class="ag-member-chip-name">${escapeHtml(clean)}</span></span>`;
  }

  function mascotSvgImage(variant, crop = 'head', x = 0, y = 0, px = 24, avatarState = null) {
    if (!isMascotEnabled() || !variant || variant === 'human') return '';
    const m = window.ORCH_MASCOT;
    const cropKey = crop === 'full' ? 'full' : 'head';
    const sheetUri = m?.sheets?.[variant]?.[cropKey];
    if (typeof sheetUri !== 'string' || !sheetUri.startsWith('data:image/')) return '';
    const cropMeta = m.crops?.[cropKey] || {};
    const frameSize = Number(cropMeta.size) || (cropKey === 'full' ? 48 : 24);
    const frameCount = Array.isArray(cropMeta.frames) ? cropMeta.frames.length : (cropKey === 'full' ? 6 : 3);
    const validState = ['working', 'waiting', 'stalled', 'stopped', 'done'].includes(avatarState) ? avatarState : null;
    const stripWidth = frameSize * frameCount;
    const xNum = Number(x) || 0;
    const yNum = Number(y) || 0;
    const pxNum = Number(px) || frameSize;
    const cls = [
      'mascot-svg',
      `mascot-svg-${cropKey}`,
      validState ? `mascot-svg-state-${validState}` : 'mascot-svg-state-static',
    ].join(' ');
    return `<svg class="${cls}" x="${xNum}" y="${yNum}" width="${pxNum}" height="${pxNum}" viewBox="0 0 ${frameSize} ${frameSize}" overflow="hidden" aria-hidden="true"><image class="mascot-svg-strip" href="${sheetUri}" x="0" y="0" width="${stripWidth}" height="${frameSize}" preserveAspectRatio="none" image-rendering="pixelated"></image></svg>`;
  }

  function formatShortBoardTime(raw) {
    const ms = parseTimestampMs(raw);
    if (ms === null) return formatLocalTime(raw);
    const d = new Date(ms);
    const month = d.getMonth() + 1;
    const day = d.getDate();
    const hours = d.getHours();
    const mins = String(d.getMinutes()).padStart(2, '0');
    return `${month}月${day}日 ${hours}:${mins}`;
  }

  function formatDurationChinese(messages) {
    if (!Array.isArray(messages) || messages.length < 2) return '';
    const first = parseTimestampMs(messages[0]?.created_at);
    const last = parseTimestampMs(messages[messages.length - 1]?.created_at);
    if (first === null || last === null || last <= first) return '';
    const sec = Math.max(1, Math.round((last - first) / 1000));
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    if (h > 0) return `共耗时 ${h} 小时 ${m} 分钟`;
    if (m > 0) return `共耗时 ${m} 分钟 ${s} 秒`;
    return `共耗时 ${s} 秒`;
  }

  function swarmWorkerModelBadge(name) {
    if (!name) return '';
    const clean = normalizeHandle(name);
    if (clean.toLowerCase() === 'coordinator') {
      const rm = resolveRunModels(state.run);
      const model = rm.liveModel || rm.primaryModel;
      const effort = rm.liveModel ? rm.liveEffort : rm.primaryEffort;
      return model ? renderModelBadge(model, effort, { source: rm.liveModel ? 'live' : rm.primarySource, provider: state.run?.codex_model_provider, threadId: state.run?.session_id, compact: true }) : '';
    }
    const worker = state.workers.find((item) => item.name === name || normalizeHandle(item.name) === clean);
    if (!worker || !worker.model) return '';
    return renderModelBadge(worker.model, worker.reasoning_effort, {
      source: worker.model_source || 'snapshot',
      provider: worker.model_provider,
      threadId: worker.codex_thread_id,
      compact: true,
    });
  }

  const AG_CHEVRON_DOWN_SVG = '<svg class="ag-chevron" viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m4 6 4 4 4-4"></path></svg>';
  const AG_CHEVRON_RIGHT_SVG = '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 4 4 4-4 4"></path></svg>';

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
    const swarm = isSwarmDashboard();
    const assignedSteps = swarm ? state.workflow?.steps.filter((step) => step.owner === w.name || step.verifier === w.name) : null;
    const latest = swarm ? state.messages.findLast((msg) => normalizeHandle(msg.sender) === normalizeHandle(w.name)) : null;
    const subTree = Array.isArray(w.subagents) && w.subagents.length > 0
      ? renderSubagentTree(w.subagents, false)
      : '';

    if (swarm) {
      const handle = normalizeHandle(w.name);
      const taskLine = String(w.current_task || '').trim();
      const latestSummary = latest ? messageSummary(latest) : '';
      const summaryLine = latestSummary || taskLine || '尚未记录工作内容';
      const showTaskThirdLine = Boolean(taskLine && latestSummary && taskLine !== latestSummary);
      const endedOrRetired = isRunEnded() || status === 'stopped' || status === 'killed';
      const showHeartbeat = (!isRunEnded() && (status === 'working' || status === 'waiting')) || stalled;
      const hasHostObs = Boolean(hostObservation(w));
      const hostObs = (!endedOrRetired || hasHostObs) ? renderHostObservation(w) : '';
      const effortChip = renderEffortPlanChip(w);
      const ownedPaths = getMemberOwnedPaths(handle);
      const wsInfo = ws && (unmergedCount > 0 || (!endedOrRetired && unmergedCount !== null))
        ? `<span>${unmergedCount > 0 ? `${unmergedCount} 处变更` : '无未合入变更'}</span>`
        : (!endedOrRetired && ws ? '<span>工作区未检查</span>' : '');
      const extraBits = [
        assignedSteps?.length ? `<span>步骤：${assignedSteps.map(swarmStepButton).join(' ')}</span>` : '',
        ownedPaths.length ? `<span class="ag-owned-paths-pill" title="${escapeHtml(ownedPaths.join('\n'))}">负责 ${ownedPaths.length} 处路径</span>` : '',
        port ? `<span class="mono">:${escapeHtml(port)}</span>` : '',
        wsInfo,
        hostObs ? `<span>${hostObs}</span>` : '',
      ].filter(Boolean);
      const rightMetaParts = [
        modelBadge,
        showHeartbeat ? `<span
          class="pill-badge heartbeat-age ${stalled ? 'tint-warning' : 'tint-muted'}"
          data-heartbeat="${escapeHtml(w.last_heartbeat_at || '')}"
          data-threshold="${escapeHtml(w.stall_threshold_sec || 300)}"
          data-status="${escapeHtml(status)}"
          data-alerted="${w.stalled_alerted ? '1' : '0'}"
        >${escapeHtml(formatAge(ageSec))}</span>` : '',
        latest ? `<span class="mono">#${escapeHtml(latest.seq)}</span>` : '',
      ].filter(Boolean);
      return `
        <div class="member-list-item" role="listitem">
          <button
            type="button"
            class="member-row ${isSelected ? 'selected' : ''}"
            data-worker-id="${escapeHtml(w.id)}"
          >
            ${renderSwarmAvatar(handle, role, 'md', mascotStateOf(w))}
            <div class="ag-member-body">
              <div class="ag-member-top">
                <div class="ag-member-id-wrap">
                  <span class="ag-member-handle">@${escapeHtml(handle)}</span>
                  <span class="ag-member-role-desc">${escapeHtml(labelRole(role))}</span>
                  ${effortChip}
                  ${renderMemberStatusPill(status, false)}
                  ${stalled ? '<span class="pill-badge tint-warning">心跳过期 · 待观察</span>' : ''}
                  ${isPostCloseSpawnUnconfirmed(w) && !isLeftoverWorker(w) ? '<span class="pill-badge tint-warning">归档后确认派发 · 待收尾</span>' : ''}
                </div>
                <div class="ag-member-right-meta tabular">
                  ${rightMetaParts.join('<span aria-hidden="true">·</span>')}
                </div>
              </div>
              <p class="ag-member-summary">${escapeHtml(summaryLine)}</p>
              ${showTaskThirdLine ? `<p class="ag-member-task" title="${escapeHtml(taskLine)}"><span class="ag-member-task-k">当前任务</span>${escapeHtml(taskLine)}</p>` : ''}
            </div>
          </button>
          ${extraBits.length || latest ? `<div class="ag-member-extra">
            ${extraBits.join('<span aria-hidden="true">·</span>')}
            ${latest ? `<button type="button" class="ag-member-seq-btn" data-open-seq="${escapeHtml(latest.seq)}">查看 #${escapeHtml(latest.seq)}</button>` : ''}
          </div>` : ''}
          ${subTree}
        </div>
      `;
    }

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

  function renderSwarmCoordinatorMemberRow(registeredCoord = null) {
    const run = state.run;
    if (!run) return '';
    const latest = state.messages.findLast((msg) => normalizeHandle(msg.sender).toLowerCase() === 'coordinator');
    const rm = resolveRunModels(run);
    const coordModel = registeredCoord?.model || rm.liveModel || rm.primaryModel;
    const coordEffort = registeredCoord?.model
      ? registeredCoord.reasoning_effort
      : (rm.liveModel ? rm.liveEffort : rm.primaryEffort);
    const modelBadge = coordModel ? renderModelBadge(coordModel, coordEffort, {
      source: registeredCoord?.model ? (registeredCoord.model_source || 'snapshot') : (rm.liveModel ? 'live' : rm.primarySource),
      provider: registeredCoord?.model_provider || run.codex_model_provider,
      threadId: registeredCoord?.codex_thread_id || run.session_id,
      compact: true,
    }) : '';
    const ownedPaths = getMemberOwnedPaths('coordinator');
    if (registeredCoord) {
      const isSelected = String(registeredCoord.id) === String(state.selectedWorkerId);
      const stalled = isWorkerStalled(registeredCoord);
      const ws = getWorkerWorkspace(registeredCoord);
      const port = registeredCoord.assigned_port ?? ws?.assigned_port ?? null;
      const ageSec = getHeartbeatAgeSec(registeredCoord.last_heartbeat_at);
      const unmergedCount = getWorkspaceUnmergedCount(ws, registeredCoord);
      const status = String(registeredCoord.status || 'waiting').toLowerCase();
      const taskLine = String(registeredCoord.current_task || '').trim();
      const latestSummary = latest ? messageSummary(latest) : '';
      const summaryLine = latestSummary || taskLine || state.taskPacket?.goal || run.trigger_prompt || '主协调者负责编排、验收门禁与集成收尾。';
      const showTaskThirdLine = Boolean(taskLine && latestSummary && taskLine !== latestSummary);
      const showHeartbeat = (!isRunEnded() && (status === 'working' || status === 'waiting')) || stalled;
      const hostObs = renderHostObservation(registeredCoord);
      const assignedSteps = state.workflow?.steps.filter((step) => step.owner === registeredCoord.name || step.verifier === registeredCoord.name) || [];
      const wsInfo = ws && unmergedCount !== null
        ? `<span>${unmergedCount > 0 ? `${unmergedCount} 处变更` : '无未合入变更'}</span>`
        : (ws ? '<span>工作区未检查</span>' : '');
      const extraBits = [
        assignedSteps.length ? `<span>步骤：${assignedSteps.map(swarmStepButton).join(' ')}</span>` : '',
        ownedPaths.length ? `<span class="ag-owned-paths-pill" title="${escapeHtml(ownedPaths.join('\n'))}">负责 ${ownedPaths.length} 处路径</span>` : '',
        port ? `<span class="mono">:${escapeHtml(port)}</span>` : '',
        wsInfo,
        hostObs ? `<span>${hostObs}</span>` : '',
      ].filter(Boolean);
      const rightMetaParts = [
        modelBadge,
        showHeartbeat ? `<span
          class="pill-badge heartbeat-age ${stalled ? 'tint-warning' : 'tint-muted'}"
          data-heartbeat="${escapeHtml(registeredCoord.last_heartbeat_at || '')}"
          data-threshold="${escapeHtml(registeredCoord.stall_threshold_sec || 300)}"
          data-status="${escapeHtml(status)}"
          data-alerted="${registeredCoord.stalled_alerted ? '1' : '0'}"
        >${escapeHtml(formatAge(ageSec))}</span>` : '',
        latest ? `<span class="mono">#${escapeHtml(latest.seq)}</span>` : '',
      ].filter(Boolean);
      const subTree = Array.isArray(registeredCoord.subagents) && registeredCoord.subagents.length > 0
        ? renderSubagentTree(registeredCoord.subagents, false)
        : '';
      return `
        <div class="member-list-item" role="listitem">
          <button
            type="button"
            class="member-row ${isSelected ? 'selected' : ''}"
            data-worker-id="${escapeHtml(registeredCoord.id)}"
          >
            ${renderSwarmAvatar('coordinator', 'coordinator', 'md', mascotStateOf(registeredCoord))}
            <div class="ag-member-body">
              <div class="ag-member-top">
                <div class="ag-member-id-wrap">
                  <span class="ag-member-handle">@coordinator</span>
                  <span class="ag-member-role-desc">协调者</span>
                  ${renderEffortPlanChip(registeredCoord)}
                  ${renderMemberStatusPill(status, false)}
                  ${stalled ? '<span class="pill-badge tint-warning">心跳过期 · 待观察</span>' : ''}
                </div>
                <div class="ag-member-right-meta tabular">
                  ${rightMetaParts.join('<span aria-hidden="true">·</span>')}
                </div>
              </div>
              <p class="ag-member-summary">${escapeHtml(summaryLine)}</p>
              ${showTaskThirdLine ? `<p class="ag-member-task" title="${escapeHtml(taskLine)}"><span class="ag-member-task-k">当前任务</span>${escapeHtml(taskLine)}</p>` : ''}
            </div>
          </button>
          ${extraBits.length || latest ? `<div class="ag-member-extra">
            ${extraBits.join('<span aria-hidden="true">·</span>')}
            ${latest ? `<button type="button" class="ag-member-seq-btn" data-open-seq="${escapeHtml(latest.seq)}">查看 #${escapeHtml(latest.seq)}</button>` : ''}
          </div>` : ''}
          ${subTree}
        </div>
      `;
    }
    const summary = latest ? messageSummary(latest) : (state.taskPacket?.goal || run.trigger_prompt || '主协调者负责编排、验收门禁与集成收尾。');
    const goalLine = String(state.taskPacket?.goal || '').trim();
    const showCoordTask = Boolean(latest && goalLine && goalLine !== summary);
    return `
      <div class="member-list-item" role="listitem">
        <div class="member-row" style="cursor:default;">
          ${renderSwarmAvatar('coordinator', 'coordinator', 'md', mascotStateOf('coordinator'))}
          <div class="ag-member-body">
            <div class="ag-member-top">
              <div class="ag-member-id-wrap">
                <span class="ag-member-handle">@coordinator</span>
                <span class="ag-member-role-desc">协调者</span>
                ${ownedPaths.length ? `<span class="ag-owned-paths-pill" title="${escapeHtml(ownedPaths.join('\n'))}">负责 ${ownedPaths.length} 处路径</span>` : ''}
              </div>
              <div class="ag-member-right-meta tabular">
                ${modelBadge}
                ${latest ? `<button type="button" class="ag-member-seq-btn" data-open-seq="${escapeHtml(latest.seq)}">· #${escapeHtml(latest.seq)}</button>` : ''}
              </div>
            </div>
            <p class="ag-member-summary">${escapeHtml(summary)}</p>
            ${showCoordTask ? `<p class="ag-member-task" title="${escapeHtml(goalLine)}"><span class="ag-member-task-k">核心目标</span>${escapeHtml(goalLine)}</p>` : ''}
          </div>
        </div>
      </div>
    `;
  }

  function renderWorkers() {
    if (state.swarmDisplayMounted) el.swarmWorkspaceRisk.classList.toggle('hidden', !swarmConflictWorker());
    const focused = el.workersList.contains(document.activeElement) ? document.activeElement : null;
    const focusKey = ['data-worker-id', 'data-swarm-step', 'data-open-seq'].find((key) => focused?.getAttribute(key) != null);
    const focusSelector = focusKey ? `[${focusKey}="${CSS.escape(focused.getAttribute(focusKey))}"]` : null;
    const swarm = isSwarmDashboard();
    const query = swarm ? state.swarmMemberSearchQuery.trim().toLowerCase() : '';
    const allWorkers = state.workers;
    const workers = query
      ? allWorkers.filter((w) => [w.name, w.role, labelRole(w.role), w.current_task, w.model, w.reasoning_effort].filter(Boolean).join(' ').toLowerCase().includes(query))
      : allWorkers;
    const stalledCount = allWorkers.filter(isWorkerStalled).length;
    const totalHelpers = state.helperSubagents.length + state.sessionSubagents.length;
    el.workersSummaryMeta.innerHTML = `
      <span class="pill-badge tint-muted tabular">共 ${allWorkers.length} 名</span>
      ${totalHelpers > 0 ? `<span class="pill-badge tint-cyan tabular">辅助子代理 ${totalHelpers} 名</span>` : ''}
      ${stalledCount > 0 ? `<span class="pill-badge tabular ${swarm ? 'tint-warning' : 'tint-danger'}">${stalledCount} 名${swarm ? '心跳过期 · 待观察' : '心跳异常'}</span>` : ''}
    `;

    if (allWorkers.length === 0 && !swarm) {
      el.workersList.innerHTML = renderMascotEmptyState('当前运行任务尚未注册成员。') + renderSessionSubagentsSection();
      if (focused) el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'members').focus();
      return;
    }

    const activeWorkers = workers.filter((w) => ['waiting', 'working'].includes(String(w.status || 'unknown').toLowerCase()));
    const retiredWorkers = workers.filter((w) => ['stopped', 'killed'].includes(String(w.status || '').toLowerCase()));
    const unknownWorkers = workers.filter((w) => !['waiting', 'working', 'stopped', 'killed'].includes(String(w.status || '').toLowerCase()));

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
    if (swarm) {
      const mergedCoord = !isRunEnded()
        ? activeWorkers.find((w) => normalizeHandle(w.name).toLowerCase() === 'coordinator') || null
        : null;
      const showCoord = !query || 'coordinator 协调者 主协调者'.includes(query) ||
        String(resolveRunModels(state.run).liveModel || resolveRunModels(state.run).primaryModel || '').toLowerCase().includes(query) ||
        Boolean(mergedCoord);
      const coordRow = showCoord ? renderSwarmCoordinatorMemberRow(mergedCoord) : '';
      if (coordRow) {
        blocks.push(`<div class="member-list-card ag-coord-pin-card" role="list">${coordRow}</div>`);
      }
      if (isRunEnded() && activeWorkers.length > 0) {
        blocks.push(renderLeftoverMembersBlock(activeWorkers));
      } else {
        const listableActive = mergedCoord ? activeWorkers.filter((w) => w !== mergedCoord) : activeWorkers;
        const workingWorkers = listableActive.filter((w) => String(w.status || '').toLowerCase() === 'working');
        const waitingWorkers = listableActive.filter((w) => String(w.status || '').toLowerCase() === 'waiting');
        if (workingWorkers.length > 0) {
          blocks.push(`
            <div class="member-group-block ag-member-group">
              <div class="member-group-label ag-member-group-label tabular">活跃中 ${workingWorkers.length}</div>
              <div class="member-list-card" role="list">${workingWorkers.map(renderMemberRow).join('')}</div>
            </div>
          `);
        }
        if (waitingWorkers.length > 0) {
          blocks.push(`
            <div class="member-group-block ag-member-group">
              <div class="member-group-label ag-member-group-label tabular">待命 ${waitingWorkers.length}</div>
              <div class="member-list-card" role="list">${waitingWorkers.map(renderMemberRow).join('')}</div>
            </div>
          `);
        }
      }
      if (retiredWorkers.length > 0) {
        blocks.push(`
          <details class="ag-retired-group" open>
            <summary><span>已退役 ${retiredWorkers.length}</span>${AG_CHEVRON_DOWN_SVG}</summary>
            <div class="member-list-card is-retired" role="list">
              ${retiredWorkers.map(renderMemberRow).join('')}
            </div>
          </details>
        `);
      }
      if (unknownWorkers.length > 0) {
        blocks.push(`<div class="member-group-block"><div class="member-group-label">其他 / 未记录状态</div><div class="member-list-card" role="list">${unknownWorkers.map(renderMemberRow).join('')}</div></div>`);
      }
      if (!blocks.length || (workers.length === 0 && !query)) {
        blocks.push(renderMascotEmptyState(query ? '没有匹配当前关键词的成员。' : '当前运行任务尚未注册成员。'));
      }
      if (state.sessionSubagents.length > 0) blocks.push(renderSessionSubagentsSection());
    } else {
      blocks.push(isRunEnded() && activeWorkers.length > 0 ? renderLeftoverMembersBlock(activeWorkers) : `
        <div class="member-group-block">
          <div class="member-group-label tabular">登记为执行中 / 待命 · ${activeWorkers.length}</div>
          <div class="member-list-card" ${activeWorkers.length > 0 ? 'role="list"' : ''}>
            ${
              activeWorkers.length > 0
                ? activeWorkers.map(renderMemberRow).join('')
                : renderMascotEmptyState('当前无正在执行或待命的活跃成员。')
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
      if (unknownWorkers.length) blocks.push(`<div class="member-group-block"><div class="member-group-label">其他 / 未记录状态</div><div class="member-list-card" role="list">${unknownWorkers.map(renderMemberRow).join('')}</div></div>`);
      if (state.sessionSubagents.length > 0) blocks.push(renderSessionSubagentsSection());
    }

    el.workersList.innerHTML = blocks.join('');
    if (focused) {
      (focusSelector && el.workersList.querySelector(focusSelector) ||
        el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'members')).focus({ preventScroll: true });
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
      const swarm = isSwarmDashboard();
      node.classList.toggle('tint-danger', overdue && !swarm);
      if (swarm) node.classList.toggle('tint-warning', overdue);
      node.classList.toggle('tint-muted', !overdue);
      const row = node.closest('.member-row');
      if (row) {
        row.classList.toggle('stalled', overdue && !swarm);
      }
    }
    const pendingControlNodes = el.inspectorBody?.querySelectorAll?.('.control-wait-elapsed[data-control-created]');
    if (pendingControlNodes) {
      for (const node of pendingControlNodes) {
        const rawCreated = node.getAttribute('data-control-created');
        if (!rawCreated) continue;
        const age = getHeartbeatAgeSec(rawCreated);
        if (age !== null) {
          node.textContent = `${age}s`;
        }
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
    const isBoost = effectiveRunMode() === 'boost';
    if (isBoost) {
      state.activeChannel = 'all';
    }
    el.channelTabs?.classList?.toggle?.('hidden', isBoost);
    const focusedChannel = !isBoost && el.channelTabs.contains(document.activeElement) ? document.activeElement.getAttribute('data-channel') : null;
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
    syncHumanComposerControls();
  }

  function renderHumanTargetWorkers() {
    if (!el.humanMentionSelect) return;
    const relayable = getRelayableHumanWorkers();
    const prevTarget = normalizeHandle(el.humanMentionSelect.value);
    if (relayable.length === 0) {
      el.humanMentionSelect.innerHTML = '<option value="">暂无可转达的活跃绑定成员</option>';
      el.humanMentionSelect.value = '';
      el.humanMentionSelect.disabled = true;
    } else {
      el.humanMentionSelect.innerHTML = relayable
        .map(({ worker, handle }) => `<option value="${escapeHtml(handle)}">@${escapeHtml(handle)}（${escapeHtml(labelRole(worker.role))} · ${escapeHtml(labelWorkerStatus(worker.status))}）</option>`)
        .join('');
      el.humanMentionSelect.disabled = false;
      const keepPrev = prevTarget && relayable.some((item) => item.handle === prevTarget);
      el.humanMentionSelect.value = keepPrev ? prevTarget : relayable[0].handle;
    }
    syncHumanComposerControls();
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

    renderHumanTargetWorkers();
  }

  function isWorkflowSystemMessage(msg) {
    if (!msg) return false;
    return normalizeChannel(msg.channel) === 'workflow' || normalizeHandle(msg.sender).toLowerCase() === 'workflow';
  }

  function getFilteredMessages() {
    const chFilter = state.activeChannel;
    const mentionFilter = state.mentionFilter.trim().toLowerCase();
    const q = state.searchQuery.trim().toLowerCase();
    const hideWorkflow = isSwarmDashboard() && !state.boardShowWorkflow && chFilter !== 'workflow';

    return state.messages.filter((msg) => {
      if (hideWorkflow && isWorkflowSystemMessage(msg)) {
        return false;
      }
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
    if (isSwarmDashboard()) state.boardNewCount = 0;
    el.jumpLatestBtn.classList.add('hidden');
  }

  function renderBoardNewCount() {
    if (!isSwarmDashboard()) return;
    el.jumpLatestBtn.textContent = state.boardNewCount ? `本页新到 ${state.boardNewCount} 条 · 跳至最新` : '跳至最新';
    el.jumpLatestBtn.classList.toggle('hidden', state.boardNewCount === 0);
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
      handoff: '等待交接确认', superseded: '已择优淘汰', done: '已完成',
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
    const rework = progress.incomplete && !isRunEnded()
      ? progress.potential_candidates.filter((item) => item.kind === 'workflow_gate_required' && item.state === 'rework')
      : [];
    const waitingForRework = progress.classification === 'normal_wait' && rework.length > 0;
    const label = waitingForRework ? '待协调者派发返工' : labels[progress.classification] || `未识别推进状态：${progress.classification}`;
    const tone = waitingForRework ? 'tint-warning' : toneMap[progress.classification] || 'tint-muted';
    const blockers = progress.blockers.map((item) => {
      const identity = item.kind === 'native_failure' ? `@${item.recipient} · ${item.action_id} · ` : '';
      return `<li>${escapeHtml(identity + item.reason)}</li>`;
    }).join('');
    const reworkRows = rework.map((step) => {
      const next = step.execution_kind === 'coordinator_local' ? '由协调者处理本地返工' : '先核对原作者的宿主状态，再派发返工';
      return `<li><strong>${escapeHtml(step.step_key)} · @${escapeHtml(step.owner)}</strong>：${next}</li>`;
    }).join('');
    return `<section class="overview-section" aria-label="当前推进与协调待办"><div class="overview-section-heading"><h2>当前推进</h2><span class="pill-badge ${tone}">${escapeHtml(label)}${progress.coordinator_required && !waitingForRework ? ' · 等待协调者处理' : ''}</span></div><p class="overview-footnote">依据登记事实判断，不代表宿主实时状态；心跳过期只要求观察，不会自动唤醒成员。</p>${reworkRows ? `<ul>${reworkRows}</ul>` : ''}${blockers ? `<details class="workflow-blockers" data-overview-detail="progress-blockers" ${state.overviewExpanded.has('progress-blockers') ? 'open' : ''}><summary>查看 ${progress.blockers.length} 项阻塞依据</summary><ul>${blockers}</ul></details>` : ''}</section>`;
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
    const observations = state.workflow.steps.map((step) =>
      step.checkpoint?.native_observations?.[worker.agent_id] ?? step.checkpoint?.native_observation)
      .filter((observation) => observation?.agent_id === worker.agent_id);
    observations.sort((a, b) => parseTimestampMs(b.observed_at) - parseTimestampMs(a.observed_at));
    return observations[0] || null;
  }

  function renderHostObservationContents(worker) {
    const observation = hostObservation(worker);
    if (!observation) return '宿主：未观察';
    const timestamp = parseTimestampMs(observation.observed_at);
    if (timestamp === null || timestamp > Date.now()) return '宿主：观察时间异常';
    const labels = { running: '执行中', active: '执行中', idle: '空闲', completed: '本轮结束', ended: '已结束', interrupted: '已中断', stopped: '已暂停', killed: '已终止', errored: '错误' };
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
            <span class="overview-member-state">${modelBadge}${renderEffortPlanChip(w)}${renderMemberStatusPill(w.status, !isSwarmDashboard() && isWorkerStalled(w))}${renderHostObservation(w)}</span>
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

    const swarm = isSwarmDashboard();
    const attentionCardClass = !swarm && (stalledCount > 0 || totalAttention > 2) ? 'is-danger' : totalAttention > 0 ? 'is-alert' : 'is-healthy';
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
        <div class="kpi-card ${stalledCount > 0 && !swarm ? 'is-danger' : ''}">
          <div class="kpi-label"><span>活跃代理 / 成员</span>${leftover.length > 0 ? `<span class="chip-tag tint-warning">${leftover.length} 名登记未收尾</span>` : `<span class="chip-tag ${stalledCount > 0 ? (swarm ? 'tint-warning' : 'tint-danger') : 'tint-primary'}">${stalledCount > 0 ? `${stalledCount} ${swarm ? '心跳过期 · 待观察' : '停滞'}` : swarm ? '无过期心跳告警' : '心跳正常'}</span>`}</div>
          <div class="kpi-value">${workingCount} 执行 · ${waitingCount} 待命</div>
          <div class="kpi-sub">共 ${state.workers.length} 名登记（已暂停/终止 ${retired.length}${leftover.length > 0 ? ` · 任务已结束、登记未收尾 ${leftover.length}` : ''}）</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label"><span>协作消息与验收</span><span class="chip-tag tint-cyan">实时板</span></div>
          <div class="kpi-value">${state.boardTotal ?? state.messages.length} 条动态</div>
          <div class="kpi-sub">已记录验收 ${verificationsCount} 次</div>
        </div>
      </div>`;
  }

  function swarmStepButton(step) {
    return `<button type="button" class="swarm-link" data-swarm-step="${escapeHtml(step.id)}">${escapeHtml(step.step_key)}</button>`;
  }

  function swarmWorkerLink(name) {
    if (!name) return '未登记';
    const worker = state.workers.find((item) => item.name === name);
    return worker ? `<button type="button" class="swarm-link" data-worker-id="${escapeHtml(worker.id)}">@${escapeHtml(name)}</button>` : `@${escapeHtml(name)}`;
  }

  function renderSwarmPeople(step) {
    return `${step.kind === 'integration' ? '' : `原作者 ${swarmWorkerLink(step.owner)} · `}验收者 ${swarmWorkerLink(step.verifier)}`;
  }

  function swarmStepStatus(step) {
    const blockers = (state.progressStatus?.blockers ?? []).filter((item) => item.step_id === step.id);
    const waits = state.progressStatus?.dependency_waits.find((item) => item.step_id === step.id)?.dependencies ?? [];
    const rework = state.progressStatus?.potential_candidates.find((item) =>
      item.step_id === step.id && item.kind === 'workflow_gate_required' && item.state === 'rework');
    const authorStopped = state.workers.some((worker) => worker.name === step.owner && ['stopped', 'killed'].includes(worker.status));
    const endedBinding = state.resumeContext?.binding_issues?.some((item) =>
      item.step_id === step.id && item.role === 'owner' && item.decision_required);
    if (step.state === 'needs_decision' || blockers.some((item) => item.kind === 'user_decision') ||
        (step.state === 'rework' && (authorStopped || endedBinding))) {
      return { label: '等待决策', tone: 'tint-warning', next: '原协调者核实后等待明确决定，不自动唤回' };
    }
    if (blockers.some((item) => ['binding_changed', 'reconcile_step'].includes(item.kind)) || step.state === 'reconciliation_required') {
      return { label: '需要核对', tone: 'tint-warning', next: '由协调者检查已登记的门禁或绑定' };
    }
    if (waits.length) return { label: '等待前序步骤', tone: 'tint-violet', waits };
    if (blockers.some((item) => item.kind === 'observe_host')) {
      return { label: '宿主待观察', tone: 'tint-warning', next: '心跳过期；由协调者核实宿主，不据此判定停止' };
    }
    if (blockers.some((item) => item.kind === 'idle_incomplete')) {
      return { label: '已观察到未推进', tone: 'tint-warning', next: '查看已记录的宿主观察' };
    }
    if (step.state === 'rework') {
      const next = !rework ? '查看已登记的退回原因' : rework.execution_kind === 'coordinator_local'
        ? '由协调者处理本地返工' : '先核对原作者的宿主状态，再由协调者派发';
      return { label: rework ? '待派发返工' : '待原作者返工', tone: 'tint-warning', next };
    }
    const next = {
      planned: '等待协调者派发', dispatched: '等待原作者开始', implementing: '等待原作者提交',
      candidate_review: '由验收者核对候选产物', ready_to_merge: '等待协调者合入', integrating: '等待合入',
      integrated_review: '候选通过不等于集成通过；等待集成门禁完成',
      handoff: '等待交接确认', superseded: '竞速落选，已归档代码差异', done: '已记录完成',
    };
    return { label: labelWorkflowState(step.state), tone: step.state === 'done' ? 'tint-success' : 'tint-muted', next: next[step.state] };
  }

  function renderSwarmStepEvidence(step, history = false, surface = 'tasks') {
    const records = state.workflow.verifications.filter((item) => item.step_id === step.id);
    if (!records.length) return '<span class="muted-caption">暂无验收记录</span>';
    const artifacts = new Map(state.workflow.artifacts.map((item) => [item.id, item]));
    const current = records.filter((record) => {
      const artifact = artifacts.get(record.artifact_id);
      return artifact && record.packet_version === step.packet_version && record.attempt === step.attempt &&
        record.verifier === step.verifier && artifact.contract_revision === step.contract_revision &&
        (artifact.scope !== 'integrated' ||
          (artifact.integrated_generation ?? null) === (step.checkpoint?.integrated_generation ?? null));
    });
    const past = history ? records.filter((record) => !current.includes(record)).reverse() : [];
    const render = (record) => {
      const artifact = artifacts.get(record.artifact_id);
      const scope = artifact?.scope === 'integrated' ? '集成验收' : '候选验收';
      return `<li><strong>${scope} · ${escapeHtml(record.verdict)}</strong> · ${swarmWorkerLink(record.verifier)}
        <p class="muted-caption">尝试 ${Number(record.attempt) + 1} · ${escapeHtml(formatLocalTime(record.created_at))} · <code>${escapeHtml(record.id)}</code></p>
        <ul>${record.criteria_results.map((item) => `<li>${escapeHtml(item.criterion)}：${escapeHtml(item.status)}</li>`).join('')}
          ${record.evidence_manifest.map((item) => `<li><code>${escapeHtml(item.path)}</code></li>`).join('')}</ul></li>`;
    };
    const key = `step-evidence-${history ? 'graph' : surface}-${step.id}`;
    const label = current.length ? `本次尝试 · ${current.at(-1).verdict} · 查看证据` : '本次尝试暂无验收记录';
    if (!current.length && !past.length) return `<span class="muted-caption">${label}</span>`;
    return `<details class="swarm-evidence" data-overview-detail="${escapeHtml(key)}" ${state.overviewExpanded.has(key) ? 'open' : ''}>
      <summary>${escapeHtml(current.length ? label : `查看历史验收（${past.length}）`)}</summary>
      <p class="muted-caption">以下为登记记录，证据有效性由门禁重新核对。</p>
      ${current.length ? `<ul>${[...current].reverse().map(render).join('')}</ul>` : `<p class="muted-caption">${label}</p>`}
      ${past.length ? `<details><summary>历史尝试或已更换的证据（${past.length}）</summary><ul>${past.map(render).join('')}</ul></details>` : ''}
    </details>`;
  }

  function renderSwarmNext(status, byId) {
    if (isRunEnded()) return '';
    if (!status.waits) return status.next ? escapeHtml(status.next) : '';
    return `等待 ${status.waits.map((id) => byId.has(id) ? swarmStepButton(byId.get(id)) : escapeHtml(id)).join('、')}`;
  }

  function renderSwarmAttentionWorkerChip(name, prefix = '') {
    if (!name) return `${prefix ? escapeHtml(prefix) : ''}未登记`;
    const clean = normalizeHandle(name);
    const worker = findSwarmOverviewWorker(name);
    const role = resolveSwarmOverviewRole(name, 'unknown');
    const chip = `<span class="ag-member-chip" title="@${escapeHtml(clean)}">${renderSwarmAvatar(clean, role, 'xs', mascotStateOf(worker || clean))}<span class="ag-member-chip-name">${escapeHtml(prefix)}@${escapeHtml(clean)}</span></span>`;
    return worker ? `<button type="button" class="ag-chip-btn" data-worker-id="${escapeHtml(worker.id)}">${chip}</button>` : chip;
  }

  function renderSwarmAttentionPeople(step) {
    return `${step.kind === 'integration' ? '' : `${renderSwarmAttentionWorkerChip(step.owner, '原作者 ')} `}${renderSwarmAttentionWorkerChip(step.verifier, '验收者 ')}`;
  }

  function renderSwarmAttention(steps, leftover, effectiveMode = 'swarm') {
    const labels = {
      native_failure: ['coordinator', '原生动作失败待处置', '先核对宿主，再由原协调者登记处置'],
      reconcile_native: ['coordinator', '调用结果需核对', '先核对原调用，不自动重放'],
      reconcile_step: ['coordinator', '步骤需要核对', '查看已登记门禁'],
      binding_changed: ['coordinator', '绑定需要核对', '原绑定不可用，不自动更换'],
      clarify_source: ['decision', '收件目标待澄清', '核对消息的接收对象'],
      reconcile_inbox: ['coordinator', '回执需要核对', '检查已接收但未处置的业务回执'],
      user_decision: ['decision', '等待明确决定', '由原协调者核实后等待明确决定'],
      observe_host: ['observe', '心跳过期', '仅提示观察，不代表宿主已停止'],
      idle_incomplete: ['observe', '已观察到未推进', '对照已记录的宿主状态'],
    };
    const ended = isRunEnded();
    const byId = new Map(steps.map((step) => [step.id, step]));
    const blockers = state.progressStatus?.blockers ?? [];
    const groups = { decision: [], coordinator: [], observe: [], leftover: [] };
    for (const item of blockers) {
      if (!Object.hasOwn(labels, item.kind)) continue;
      if (ended && !['native_failure', 'reconcile_native', 'reconcile_inbox'].includes(item.kind)) continue;
      const [group, label, next] = labels[item.kind];
      const step = byId.get(item.step_id);
      const person = item.recipient || item.worker;
      const detailKey = `blocker-${item.kind}-${item.action_id ?? item.step_id ?? item.source_id ?? item.message_id ?? ''}`;
      const identity = [item.action_type, item.action_id, item.source_type, item.source_id, item.message_id].filter(Boolean).join(' · ');
      const failure = item.kind === 'native_failure';
      groups[ended ? 'leftover' : group].push(`<li><strong${failure ? ' class="swarm-action-failure"' : ''}>${ended && failure ? '原生动作失败（未处置）' : label}</strong>${step ? ' · ' + swarmStepButton(step) : ''}
        ${person || step ? `<div class="swarm-step-person">${person ? renderSwarmAttentionWorkerChip(person) : renderSwarmAttentionPeople(step)}</div>` : ''}
        <p class="swarm-step-next">${ended && failure ? '核实宿主并保留证据；结束后不再登记失败处置。' : next}</p>
        <details class="swarm-evidence" data-overview-detail="${escapeHtml(detailKey)}" ${state.overviewExpanded.has(detailKey) ? 'open' : ''}>
          <summary>查看阻塞证据</summary>
          ${identity ? `<p><code>${escapeHtml(identity)}</code></p>` : ''}<p>${escapeHtml(item.reason)}</p>
          ${item.source_type === 'human' && item.source_id ? `<button type="button" class="swarm-link" data-open-seq="${escapeHtml(item.source_id)}">原始消息 #${escapeHtml(item.source_id)}</button>` : ''}
        </details></li>`);
    }
    if (!ended) {
      for (const step of steps) {
        const status = swarmStepStatus(step);
        const decision = status.label === '等待决策';
        if (decision
          ? blockers.some((item) => item.step_id === step.id && item.kind === 'user_decision')
          : status.label !== '待派发返工') continue;
        groups[decision ? 'decision' : 'coordinator'].push(`<li><strong>${status.label}</strong> · ${swarmStepButton(step)}
          <div class="swarm-step-person">${renderSwarmAttentionPeople(step)}</div>
          <p class="swarm-step-next">${escapeHtml(status.next)}</p>${renderSwarmStepEvidence(step, false, 'attention')}</li>`);
      }
      if (effectiveMode === 'teamwork') {
        const seenHandoffSteps = new Set();
        const handoffList = Array.isArray(state.resumeContext?.handoffs) ? state.resumeContext.handoffs : [];
        const handoffByStep = new Map(handoffList.map((h) => [String(h.step_id), h]));
        for (const step of steps) {
          if (step.state !== 'handoff') continue;
          seenHandoffSteps.add(String(step.id));
          const h = handoffByStep.get(String(step.id));
          const nextCopy = h
            ? (h.current ? (h.acknowledged ? '交接包已确认，可推进下一里程碑' : '交接包待接收方确认') : '交接包已过期，需重新生成并确认')
            : '等待交接包发送与接收协调者确认';
          groups.coordinator.push(`<li><strong>等待交接确认</strong> · ${swarmStepButton(step)}
            <div class="swarm-step-person">${renderSwarmAttentionPeople(step)}</div>
            <p class="swarm-step-next">${escapeHtml(nextCopy)}</p></li>`);
        }
        for (const h of handoffList) {
          if (h.current && h.acknowledged) continue;
          if (seenHandoffSteps.has(String(h.step_id))) continue;
          const step = byId.get(h.step_id);
          const nextCopy = !h.current ? '交接包已过期，需重新确认事实摘要' : '交接包待接收方确认';
          groups.coordinator.push(`<li><strong>等待交接确认</strong>${step ? ' · ' + swarmStepButton(step) : ` · <code>${escapeHtml(h.digest)}</code>`}
            ${h.recipient_agent_id ? `<div class="swarm-step-person">${renderSwarmAttentionWorkerChip(h.recipient_agent_id, '接收方 ')}</div>` : ''}
            <p class="swarm-step-next">${escapeHtml(nextCopy)}</p></li>`);
        }
        const conflicts = state.planReadiness?.ownership_conflicts || [];
        if (conflicts.length > 0) {
          groups.coordinator.push(`<li><strong>文件归属冲突</strong> · ${conflicts.length} 处
            <p class="swarm-step-next">任务包文件所有权存在重叠，请在派发前调整所有权范围。</p></li>`);
        }
        const mismatches = Array.isArray(state.planReadiness?.contract_mismatches) ? state.planReadiness.contract_mismatches : [];
        const roMismatches = mismatches.filter((m) => String(m?.reason || '').includes('readonly'));
        if (roMismatches.length > 0) {
          groups.coordinator.push(`<li><strong>只读公共路径冲突</strong> · ${roMismatches.length} 处
            <p class="swarm-step-next">作者归属路径与 shared_readonly_paths 存在重叠，请移除越界写入归属后再派发。</p></li>`);
        }
        const depMismatches = mismatches.filter((m) => m?.reason === 'unmet_interface_producer_dependency');
        if (depMismatches.length > 0) {
          groups.coordinator.push(`<li><strong>接口契约依赖未闭合</strong> · ${depMismatches.length} 处
            <p class="swarm-step-next">消费方步骤未声明对接口提供方步骤的拓扑依赖，请补齐 dependencies 防止跨波次踩踏。</p></li>`);
        }
        if (String(state.taskPacket?.status || '').toLowerCase() === 'draft_review') {
          groups.decision.push(`<li><strong>规划确认门待拍板（draft_review）</strong>
            <p class="swarm-step-next">请审阅架构契约与文件归属矩阵，确认后由协调者冻结任务包（status="frozen"）放行波次派发。</p></li>`);
        }
      }
    }
    if (ended && leftover.length > 2) {
      const postCloseCount = leftover.filter(isPostCloseSpawnUnconfirmed).length;
      const regCount = leftover.length - postCloseCount;
      const summaryParts = [
        regCount ? `${regCount} 名登记残留` : '',
        postCloseCount ? `${postCloseCount} 名结束后派生待确认` : '',
      ].filter(Boolean);
      const detailKey = 'leftover-workers';
      groups.leftover.push(`<li><details class="ag-residual-details" data-overview-detail="${detailKey}" ${state.overviewExpanded.has(detailKey) ? 'open' : ''}>
        <summary>
          <span class="ag-residual-summary-main">
            <strong>${leftover.length} 名登记未收尾成员</strong>
            <span class="ag-residual-meta">${escapeHtml(summaryParts.join(' · '))}（点击核对）</span>
          </span>
          ${AG_CHEVRON_DOWN_SVG}
        </summary>
        <p class="ag-residual-note">仅为登记残留，不代表宿主子代理仍在运行；先核实宿主是否已停止，再点击成员名在检查器中确认收尾。</p>
        <ul class="ag-residual-compact-list">
          ${leftover.map((worker) => {
            const postClose = isPostCloseSpawnUnconfirmed(worker);
            return `<li class="ag-residual-compact-row">
              <strong>${renderSwarmAttentionWorkerChip(worker.name)}</strong>
              <span class="ag-residual-tag">${postClose ? '结束后派生待确认' : escapeHtml(labelMemberStatus(worker.status))}</span>
              ${worker.current_task ? `<span class="ag-residual-task" title="${escapeHtml(worker.current_task)}">${escapeHtml(worker.current_task)}</span>` : ''}
            </li>`;
          }).join('')}
        </ul>
      </details></li>`);
    } else {
      for (const worker of leftover) {
        const postClose = isPostCloseSpawnUnconfirmed(worker);
        groups.leftover.push(`<li><strong>${renderSwarmAttentionWorkerChip(worker.name)}</strong> · ${postClose ? '结束后派生待确认' : escapeHtml(labelMemberStatus(worker.status))}
          <p class="swarm-step-next">${postClose ? '运行结束后才确认派生；核实宿主是否已停止。' : '仅为登记残留；先核实宿主，再到成员详情确认。'}</p></li>`);
      }
    }
    const list = (rows) => `<ul class="swarm-attention">${rows.join('')}</ul>`;
    if (ended) return groups.leftover.length ? `<section class="swarm-callout"><h2>收尾残留</h2>${list(groups.leftover)}</section>` : '';
    const actions = groups.decision.length || groups.coordinator.length ? `<section class="swarm-callout"><h2>现在该处理</h2>
      ${groups.decision.length ? `<h3>需用户决策</h3>${list(groups.decision)}` : ''}
      ${groups.coordinator.length ? `<h3>需协调者处理</h3>${list(groups.coordinator)}` : ''}</section>` : '';
    return actions + (groups.observe.length ? `<section><h2>宿主待观察</h2>${list(groups.observe)}</section>` : '');
  }

  function swarmIntegrationLabel(run, business, gate) {
    if (gate) return gate.state === 'done' ? '已通过' : labelWorkflowState(gate.state);
    if (run.workflow_version === 5 && run.metadata?.integration_gate === 'run_final') {
      if (!business.length) return '未建立计划';
      if (
        String(run.mode || '').toLowerCase() === 'boost' &&
        business.length === 1 &&
        business[0]?.workspace_id &&
        business[0]?.checkpoint?.merge_equivalence?.single_workspace_equivalence_proof === true
      ) {
        return '单仓等树免终验';
      }
      return business.length >= 2 || business.some((step) => step.workspace_id) ? '未启动' : '沿用单步门禁';
    }
    return run.workflow_version > 0 ? '按步骤验收（无独立最终集成）' : '未启用结构化门禁';
  }

  const SWARM_ACTIVE_STEP_STATES = new Set([
    'implementing', 'dispatched', 'candidate_review', 'ready_to_merge', 'integrating', 'integrated_review', 'handoff',
  ]);
  const SWARM_SPINNER_SVG = '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" aria-hidden="true"><circle cx="8" cy="8" r="5.5" opacity="0.24"></circle><path d="M8 2.5a5.5 5.5 0 0 1 5.5 5.5"></path></svg>';
  const SWARM_CHECK_CIRCLE_SVG = '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="8" r="6.2"></circle><polyline points="5.3 8.1 7.2 10 10.9 6.2"></polyline></svg>';
  const SWARM_DASHED_CIRCLE_SVG = '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-dasharray="2.4 2.2" aria-hidden="true"><circle cx="8" cy="8" r="6"></circle></svg>';

  function findSwarmOverviewWorker(name) {
    if (!name) return null;
    const clean = normalizeHandle(name);
    const lower = clean.toLowerCase();
    return state.workers.find((item) => item.name === name || normalizeHandle(item.name).toLowerCase() === lower) || null;
  }

  function resolveSwarmOverviewRole(name, fallback = 'unknown') {
    const clean = normalizeHandle(name || '');
    const lower = clean.toLowerCase();
    if (lower === 'coordinator') return 'coordinator';
    if (lower === 'human') return 'human';
    return findSwarmOverviewWorker(name)?.role || fallback;
  }

  function renderSwarmOverviewChip(name, fallbackRole = 'unknown') {
    if (!name) return '';
    const worker = findSwarmOverviewWorker(name);
    const role = resolveSwarmOverviewRole(name, fallbackRole);
    return renderMemberChip(name, role, mascotStateOf(worker || name));
  }

  function renderSwarmOverviewRoleChip(label, name) {
    if (!name) {
      return `<span class="ag-thread-person-pair"><span class="ag-thread-person-label">${escapeHtml(label)}</span><span class="muted-caption">未登记</span></span>`;
    }
    const worker = findSwarmOverviewWorker(name);
    const chip = renderSwarmOverviewChip(name, 'unknown');
    const control = worker
      ? `<button type="button" class="ag-chip-btn" data-worker-id="${escapeHtml(worker.id)}">${chip}</button>`
      : chip;
    return `<span class="ag-thread-person-pair"><span class="ag-thread-person-label">${escapeHtml(label)}</span>${control}</span>`;
  }

  function swarmOverviewNextTextHtml(status, byId) {
    const raw = renderSwarmNext(status, byId);
    return raw ? raw.replace(/<[^>]+>/g, '') : '';
  }

  function renderSwarmProgressRing(done, total, toneCls) {
    const pct = total > 0 ? Math.max(0, Math.min(1, done / total)) : (toneCls === 'is-done' ? 1 : 0);
    const r = 8;
    const circ = 2 * Math.PI * r;
    const offset = circ * (1 - pct);
    const center = toneCls === 'is-done'
      ? '<polyline points="6.6 10.2 8.9 12.4 13.6 7.5" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"></polyline>'
      : toneCls === 'is-warn'
        ? '<line x1="10" y1="6.4" x2="10" y2="10.4" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"></line><circle cx="10" cy="13.2" r="0.95" fill="currentColor"></circle>'
        : '<circle cx="10" cy="10" r="2.1" fill="currentColor"></circle>';
    return `<span class="ag-progress-ring ${toneCls}" aria-hidden="true"><svg viewBox="0 0 20 20" width="20" height="20"><circle class="ag-ring-track" cx="10" cy="10" r="${r}" fill="none" stroke-width="2.2"></circle><circle class="ag-ring-fill" cx="10" cy="10" r="${r}" fill="none" stroke-width="2.2" stroke-linecap="round" stroke-dasharray="${circ.toFixed(2)}" stroke-dashoffset="${offset.toFixed(2)}" transform="rotate(-90 10 10)"></circle>${center}</svg></span>`;
  }

  function buildSwarmStepCriteria(step) {
    const rawCriteria = Array.isArray(step.criteria) ? step.criteria : [];
    const records = (state.workflow?.verifications ?? []).filter((v) => v.step_id === step.id && v.attempt === step.attempt);
    const latest = records.at(-1);
    const latestResults = Array.isArray(latest?.criteria_results) ? latest.criteria_results : [];
    const resultMap = new Map();
    for (const item of latestResults) {
      const key = String(item?.criterion || '').trim();
      if (key) resultMap.set(key, String(item?.status || '').toUpperCase());
    }
    const rows = [];
    const seen = new Set();
    for (const entry of rawCriteria) {
      const text = typeof entry === 'string'
        ? entry.trim()
        : String(entry?.criterion || entry?.description || entry?.text || entry?.title || '').trim();
      if (!text) continue;
      seen.add(text);
      const status = resultMap.get(text) || (step.state === 'done' ? 'PASS' : '');
      rows.push({ text, status });
    }
    for (const item of latestResults) {
      const text = String(item?.criterion || '').trim();
      if (!text || seen.has(text)) continue;
      seen.add(text);
      rows.push({ text, status: String(item?.status || '').toUpperCase() });
    }
    return rows;
  }

  function resolveSwarmTeamSelection(run, activeTeamWorkers) {
    if (state.swarmTeamSelectedRunId != null && state.swarmTeamSelectedRunId !== run.id) {
      state.swarmTeamSelected = null;
    }
    state.swarmTeamSelectedRunId = run.id;
    if (state.swarmTeamSelected === undefined) {
      state.swarmTeamSelected = null;
    }
    if (!state.swarmTeamSelected) return null;
    const matched = activeTeamWorkers.find((w) => String(w.id) === String(state.swarmTeamSelected));
    if (!matched) {
      state.swarmTeamSelected = null;
      return null;
    }
    return matched;
  }

  function renderStepModeMeta(step, effectiveMode) {
    const pills = [];
    const isLocal = (step.checkpoint?.execution_kind || step.execution_kind) === 'coordinator_local';
    const revCount = Array.isArray(step.checkpoint?.local_revision_boundaries)
      ? step.checkpoint.local_revision_boundaries.length
      : (step.checkpoint?.local_revision_boundary ? 1 : 0);
    if (isLocal && revCount > 0) {
      pills.push(`<span class="ag-solo-badge tabular">本地修订边界 ${revCount}</span>`);
    }
    if (effectiveMode === 'boost' && step.kind !== 'integration') {
      const hasFanoutFindings = Array.isArray(step.checkpoint?.findings) &&
        step.checkpoint.findings.some((f) => f && f.source === 'challenge_fanout_v1');
      const hasChallenge = Boolean(step.checkpoint?.challenge) || hasFanoutFindings;
      const showPending = !hasChallenge && ['implementing', 'candidate_review', 'rework'].includes(step.state);
      if (hasChallenge) {
        pills.push('<span class="ag-challenge-pill is-pass">独立质询 · 已记录</span>');
      } else if (showPending) {
        pills.push('<span class="ag-challenge-pill is-pending">独立质询 · 待质询</span>');
      }
    }
    const timings = state.workflow?.stage_timings;
    if (timings && Array.isArray(timings.stage_order)) {
      const stepTiming = (timings.steps || []).find(
        (t) => String(t.step_id) === String(step.id) || (step.step_key && t.step_key === step.step_key)
      );
      if (stepTiming) {
        const parts = timings.stage_order
          .filter((stage) => stepTiming.stages_sec?.[stage] != null)
          .map((stage) => `${STAGE_LABELS[stage] || stage} ${formatStageSeconds(stepTiming.stages_sec[stage])}`);
        if (parts.length > 0) {
          pills.push(`<span class="ag-timing-pill tabular" title="按流程转换日志统计，仅供参考">${escapeHtml(parts.join(' · '))}</span>`);
        }
      }
    }
    const reviewEntries = Object.entries(step.checkpoint?.review_dimensions || {});
    let reviewDimsHtml = '';
    if (reviewEntries.length > 0) {
      const latestDims = reviewEntries[reviewEntries.length - 1][1] || {};
      const dimSpecs = [
        ['规格', latestDims.specification],
        ['代码', latestDims.code],
        ['反例', latestDims.stress],
        ['证据', latestDims.evidence],
      ];
      reviewDimsHtml = `<div class="ag-review-dims" aria-label="分项审查">${dimSpecs.map(([label, val]) => {
        const norm = String(val || '').toUpperCase();
        const cls = norm === 'PASS' ? 'is-pass' : norm === 'FAIL' ? 'is-fail' : 'is-pending';
        return `<span class="ag-review-dim-chip ${cls}">${escapeHtml(label)}：${escapeHtml(norm || '未记录')}</span>`;
      }).join('')}</div>`;
    }
    const handoffRec = (state.resumeContext?.handoffs || []).find((h) => String(h.step_id) === String(step.id)) || null;
    let handoffHtml = '';
    if (handoffRec) {
      const hLabel = !handoffRec.current ? '交接包已过期' : handoffRec.acknowledged ? '交接包已确认' : '交接包待确认';
      const hTone = handoffRec.current && handoffRec.acknowledged ? 'tint-success' : handoffRec.current ? 'tint-primary' : 'tint-warning';
      const recip = handoffRec.recipient_agent_id ? normalizeHandle(handoffRec.recipient_agent_id) : '';
      handoffHtml = `<div class="ag-handoff-row">
        <span class="pill-badge ${hTone}">${escapeHtml(hLabel)}</span>
        <code class="mono">${escapeHtml(handoffRec.digest)}</code>
        ${recip ? renderSwarmOverviewChip(recip, 'coordinator') : ''}
      </div>`;
    }
    if (!pills.length && !reviewDimsHtml && !handoffHtml) return '';
    return `<div class="ag-step-mode-meta">
      ${pills.length ? `<div class="ag-step-mode-meta-row">${pills.join('')}</div>` : ''}
      ${reviewDimsHtml}
      ${handoffHtml}
    </div>`;
  }

  function formatDurationMs(rawMs) {
    if (rawMs === null || rawMs === undefined || rawMs === '') return '—';
    const ms = Number(rawMs);
    if (!Number.isFinite(ms) || ms < 0) return '—';
    if (ms < 1000) return `${Math.round(ms)} ms`;
    const sec = ms / 1000;
    if (sec < 60) return `${sec.toFixed(sec < 10 ? 2 : 1)} s`;
    const mins = Math.floor(sec / 60);
    const rem = Math.round(sec % 60);
    return `${mins}m ${rem}s`;
  }

  function resolveBoostEvidenceModel(run, steps) {
    const snap = state.boostEvidence && typeof state.boostEvidence === 'object' ? state.boostEvidence : null;
    const verifications = Array.isArray(state.workflow?.verifications) ? state.workflow.verifications : [];
    const stepList = Array.isArray(steps) ? steps : [];

    let reproBaselines = Array.isArray(snap?.repro_baselines)
      ? snap.repro_baselines.map((item) => ({
          ...item,
          red_command_id: item.red_command_id || item.command_id || '',
          red_receipt_ref: item.red_receipt_ref || item.red_receipt_file || item.red_sha256 || '',
          green_passed: item.green_passed !== undefined ? Boolean(item.green_passed) : (item.status === 'green' || item.green_exit_code === 0),
          green_verification_id: item.green_verification_id || item.green_receipt_file || '',
        }))
      : null;
    const snapFindingsRaw = Array.isArray(snap?.findings)
      ? snap.findings
      : (Array.isArray(snap?.challenge_findings) ? snap.challenge_findings : null);
    let findings = snapFindingsRaw
      ? snapFindingsRaw.map((f) => ({
          ...f,
          slice: String(f.slice || f.slice_id || f.category || ''),
          dismiss_reason: String(f.dismiss_reason || f.dismissal_reason || ''),
        }))
      : null;
    let mergeEquivalence = Array.isArray(snap?.merge_equivalence)
      ? snap.merge_equivalence
      : (snap?.merge_equivalence && typeof snap.merge_equivalence === 'object' ? [snap.merge_equivalence] : null);

    if (!reproBaselines) {
      reproBaselines = [];
      for (const step of stepList) {
        const repro = step.checkpoint?.repro_baseline;
        if (!repro || typeof repro !== 'object') continue;
        const stepVers = verifications.filter((v) => String(v.step_id) === String(step.id));
        const greenVer = [...stepVers].reverse().find((v) => Boolean(v.passed)) || stepVers.at(-1) || null;
        const redExit = repro.red_exit_code ?? repro.exit_code ?? repro.before_exit_code ?? null;
        const greenExit = repro.green_exit_code ?? repro.after_exit_code ?? (greenVer?.passed ? 0 : null);
        reproBaselines.push({
          step_id: step.id,
          step_key: step.step_key || step.id,
          step_state: step.state,
          command: repro.command || repro.cmd || '',
          red_command_id: repro.command_id || repro.red_command_id || '',
          red_exit_code: redExit,
          red_summary: repro.summary || repro.failure_summary || repro.red_summary || repro.stderr_excerpt || '',
          red_receipt_ref: repro.receipt_ref || repro.red_receipt_ref || repro.verification_id || '',
          green_passed: repro.green_passed !== undefined ? Boolean(repro.green_passed) : (Boolean(greenVer?.passed) || (greenExit === 0 && step.state === 'done')),
          green_exit_code: greenExit,
          green_command_id: repro.green_command_id || greenVer?.command_id || '',
          green_verification_id: repro.green_verification_id || repro.green_receipt_ref || greenVer?.id || '',
          green_summary: repro.green_summary || greenVer?.summary || '',
        });
      }
    }

    if (!findings) {
      findings = [];
      const sevRank = { critical: 0, high: 1, medium: 2, low: 3, info: 4 };
      for (const step of stepList) {
        const rawFindings = Array.isArray(step.checkpoint?.findings) ? step.checkpoint.findings : [];
        const hasFanoutMeta = Boolean(
          step.checkpoint?.challenge_fanout ||
          step.checkpoint?.challenge?.source === 'challenge_fanout_v1' ||
          rawFindings.some((f) => f && typeof f === 'object' && f.source === 'challenge_fanout_v1')
        );
        if (!hasFanoutMeta) continue;
        rawFindings.forEach((f, idx) => {
          if (!f || typeof f !== 'object') return;
          const sev = String(f.severity || f.level || 'info').toLowerCase();
          const normSev = Object.prototype.hasOwnProperty.call(sevRank, sev) ? sev : 'info';
          let st = String(f.status || f.resolution_status || '').toLowerCase();
          if (['resolved', 'fixed', 'closed'].includes(st) || f.resolved === true) st = 'resolved';
          else if (['dismissed', 'rejected', 'wontfix', 'false_positive'].includes(st) || f.dismissed === true) st = 'dismissed';
          else st = 'open';
          findings.push({
            id: String(f.id || f.finding_id || `${step.id}-f${idx + 1}`),
            step_id: step.id,
            step_key: step.step_key || step.id,
            source: String(f.source || 'challenge_fanout_v1'),
            slice: String(f.slice || f.category || f.dimension || ''),
            severity: normSev,
            status: st,
            file: String(f.file || f.path || f.file_path || ''),
            line: f.line ?? f.line_number ?? f.line_start ?? null,
            line_end: f.line_end ?? null,
            title: String(f.title || f.summary || f.message || f.description || ''),
            counterexample: String(f.counterexample || f.counterexample_input || f.repro_input || f.input || ''),
            dismiss_reason: String(f.dismiss_reason || f.resolution_note || f.note || ''),
          });
        });
      }
      findings.sort((a, b) => (sevRank[a.severity] ?? 9) - (sevRank[b.severity] ?? 9));
    }

    if (!mergeEquivalence) {
      mergeEquivalence = [];
      for (const step of stepList) {
        const eq = step.checkpoint?.merge_equivalence;
        if (!eq || typeof eq !== 'object') continue;
        const verified = eq.single_workspace_equivalence_proof !== undefined
          ? Boolean(eq.single_workspace_equivalence_proof)
          : (eq.eligible !== undefined ? Boolean(eq.eligible) : (eq.verified !== undefined ? Boolean(eq.verified) : true));
        mergeEquivalence.push({
          ...eq,
          step_id: step.id,
          step_key: step.step_key || step.id,
          proof_kind: String(eq.kind || eq.proof_kind || eq.mode || 'single_workspace_equivalence_proof'),
          verified,
          single_workspace_equivalence_proof: verified,
          baseline_sha: String(eq.baseline_sha || eq.base_commit || ''),
          head_sha: String(eq.head_sha || eq.target_commit || eq.final_sha || eq.head_commit || ''),
          tree_sha: String(eq.tree_sha || eq.merged_tree_sha256 || eq.merged_tree_sha || ''),
          clean_worktree: eq.clean_worktree !== undefined ? Boolean(eq.clean_worktree) : true,
          summary: String(eq.summary || eq.basis || eq.reason || ''),
        });
      }
    }

    let bakeoff = snap?.bakeoff && typeof snap.bakeoff === 'object'
      ? {
          ...snap.bakeoff,
          candidates: (Array.isArray(snap.bakeoff.candidates) ? snap.bakeoff.candidates : []).map((c, idx) => ({
            ...c,
            label: String(c.label || c.variant || c.owner || `候选 ${idx === 0 ? 'A' : 'B'}`),
            worker_name: String(c.worker_name || c.owner || ''),
            step_state: String(c.step_state || c.state || ''),
            is_winner: Boolean(c.is_winner ?? (c.outcome === 'winner')),
            open_high_findings: Number(c.open_high_findings ?? c.high_findings_count ?? 0),
            all_criteria_passed: Boolean(c.all_criteria_passed ?? (Number(c.total_criteria || 0) > 0 && Number(c.passed_criteria || 0) >= Number(c.total_criteria || 0))),
            archive_source: String(c.archive_source || c.diff_archive?.source || ''),
            diff_stats: c.diff_stats || (c.diff_archive ? {
              total_files: c.diff_archive.total_files,
              added_lines: c.diff_archive.added_lines,
              deleted_lines: c.diff_archive.deleted_lines,
            } : null),
          })),
        }
      : null;
    if (!bakeoff) {
      const runMeta = safeJsonParse(run?.metadata ?? run?.metadata_json, {}) || {};
      const rawBo = runMeta.boost_bakeoff && typeof runMeta.boost_bakeoff === 'object' ? runMeta.boost_bakeoff : null;
      const runnerUpWs = state.workspaces.filter((ws) => {
        const manifest = safeJsonParse(ws.snapshot_manifest ?? ws.snapshot_manifest_json, {});
        const src = String(ws.diff_archive_source || manifest?.diff_archive?.source || '').toLowerCase();
        return src === 'bakeoff_runner_up';
      });
      if (rawBo || runnerUpWs.length > 0) {
        const rawCandidates = Array.isArray(rawBo?.candidates)
          ? rawBo.candidates
          : (rawBo?.candidates && typeof rawBo.candidates === 'object' ? Object.values(rawBo.candidates) : []);
        const winnerStepId = String(rawBo?.winner_step_id || '');
        const winnerCandidateId = String(rawBo?.winner_candidate_id || rawBo?.winner || '');
        const winnerWsId = String(rawBo?.winner_workspace_id || '');
        const candidates = rawCandidates.map((cand, idx) => {
          const cObj = cand && typeof cand === 'object' ? cand : { label: String(cand) };
          const cId = String(cObj.candidate_id || cObj.id || cObj.slot || `candidate_${idx === 0 ? 'a' : 'b'}`);
          const cStepId = String(cObj.step_id || '');
          const matchedStep = stepList.find((s) => String(s.id) === cStepId || (cObj.step_key && s.step_key === cObj.step_key)) || null;
          const wsId = String(cObj.workspace_id || '');
          const matchedWs = state.workspaces.find((w) => String(w.id) === wsId) || null;
          const isWinner = Boolean(
            cObj.winner === true ||
            cObj.selected === true ||
            (winnerCandidateId && cId === winnerCandidateId) ||
            (winnerStepId && cStepId && cStepId === winnerStepId) ||
            (winnerWsId && wsId && wsId === winnerWsId)
          );
          const stepVers = matchedStep ? verifications.filter((v) => String(v.step_id) === String(matchedStep.id)) : [];
          const latestVer = stepVers.at(-1) || null;
          const cResults = Array.isArray(latestVer?.criteria_results) ? latestVer.criteria_results : [];
          const passedCrit = cObj.passed_criteria ?? (cResults.length ? cResults.filter((r) => String(r.status || '').toUpperCase() === 'PASS').length : (matchedStep?.state === 'done' ? (matchedStep.criteria?.length || 1) : 0));
          const totalCrit = cObj.total_criteria ?? (cResults.length || matchedStep?.criteria?.length || 0);
          return {
            candidate_id: cId,
            label: String(cObj.label || cObj.title || `候选 ${idx === 0 ? 'A' : 'B'}`),
            step_id: cStepId || matchedStep?.id || '',
            step_key: String(cObj.step_key || matchedStep?.step_key || ''),
            step_state: String(cObj.step_state || matchedStep?.state || ''),
            worker_name: String(cObj.worker_name || cObj.owner || matchedStep?.owner || ''),
            worker_id: String(cObj.worker_id || ''),
            workspace_id: wsId,
            passed_criteria: Number(passedCrit || 0),
            total_criteria: Number(totalCrit || 0),
            all_criteria_passed: Boolean(cObj.all_criteria_passed ?? (totalCrit > 0 && passedCrit >= totalCrit)),
            open_high_findings: Number(cObj.open_high_findings ?? 0),
            duration_ms: cObj.duration_ms ?? cObj.verify_duration_ms ?? null,
            is_winner: isWinner,
            merged: Boolean(cObj.merged || isWinner || matchedWs?.status === 'merged'),
            has_archived_diff: Boolean(cObj.has_archived_diff || wsId),
            archive_source: String(cObj.archive_source || (!isWinner ? 'bakeoff_runner_up' : '')),
            diff_stats: cObj.diff_stats || null,
          };
        });
        if (!candidates.length && runnerUpWs.length > 0) {
          runnerUpWs.forEach((ws, idx) => {
            candidates.push({
              candidate_id: `runner_up_${idx + 1}`,
              label: `落选候选 #${idx + 1}`,
              step_id: '',
              step_key: ws.branch_name || ws.id,
              step_state: 'superseded',
              worker_name: '',
              worker_id: String(ws.worker_id || ''),
              workspace_id: String(ws.id),
              passed_criteria: 0,
              total_criteria: 0,
              all_criteria_passed: false,
              open_high_findings: 0,
              duration_ms: null,
              is_winner: false,
              merged: false,
              has_archived_diff: true,
              archive_source: 'bakeoff_runner_up',
              diff_stats: null,
            });
          });
        }
        bakeoff = {
          enabled: Boolean(rawBo?.enabled ?? true),
          status: String(rawBo?.status || (winnerCandidateId || winnerStepId ? 'decided' : 'running')),
          tie_break_reason: String(rawBo?.tie_break_reason || rawBo?.decision_reason || ''),
          candidates,
        };
      } else {
        bakeoff = { enabled: false, status: 'disabled', candidates: [] };
      }
    }

    const findingCounts = snap?.finding_counts || (() => {
      const counts = { critical: 0, high: 0, medium: 0, low: 0, info: 0, open: 0, resolved: 0, dismissed: 0, total: findings.length };
      for (const f of findings) {
        if (counts[f.severity] !== undefined) counts[f.severity] += 1;
        if (counts[f.status] !== undefined) counts[f.status] += 1;
      }
      return counts;
    })();

    const hasEvidence = Boolean(
      snap?.has_evidence ||
      reproBaselines.length > 0 ||
      findings.length > 0 ||
      mergeEquivalence.length > 0 ||
      (bakeoff?.enabled && Array.isArray(bakeoff.candidates) && bakeoff.candidates.length > 0)
    );

    return {
      hasEvidence,
      reproBaselines,
      findings,
      findingCounts,
      mergeEquivalence,
      bakeoff: bakeoff || { enabled: false, candidates: [] },
    };
  }

  function renderBoostEvidenceCard(run, steps) {
    const model = resolveBoostEvidenceModel(run, steps);
    if (!model.hasEvidence) return '';

    const eq = model.mergeEquivalence[0] || null;
    const eqVerified = eq
      ? (eq.single_workspace_equivalence_proof !== undefined
          ? Boolean(eq.single_workspace_equivalence_proof)
          : (eq.eligible !== undefined ? Boolean(eq.eligible) : eq.verified !== false))
      : false;
    const eqBaseSha = eq?.baseline_sha || eq?.base_commit || '';
    const eqHeadSha = eq?.head_sha || eq?.target_commit || eq?.merged_tree_sha256 || eq?.merged_tree_sha || '';
    const eqTitle = eq
      ? [
          eq.proof_kind || eq.mode || 'single_workspace_equivalence_proof',
          eqBaseSha ? `基线 ${shortId(eqBaseSha)}` : '',
          eqHeadSha ? `终态 ${shortId(eqHeadSha)}` : '',
          eq.summary || eq.basis || '',
        ].filter(Boolean).join(' · ')
      : '';
    const eqBadgeHtml = eq
      ? `<span class="pill-badge ${eqVerified ? 'tint-success' : 'tint-warning'} mono" title="${escapeHtml(eqTitle)}">${eqVerified ? '单仓等树证明 · 已核验' : '单仓等树证明 · 已回退整树终验'}</span>`
      : '';

    const fc = model.findingCounts;
    const findingHeadBadge = fc.total > 0
      ? `<span class="pill-badge ${fc.open > 0 ? 'tint-warning' : 'tint-success'} tabular">反例 ${fc.total}（已修复 ${fc.resolved} · 已驳回 ${fc.dismissed}${fc.open > 0 ? ` · 待消项 ${fc.open}` : ''}）</span>`
      : '';

    const reproHtml = model.reproBaselines.length > 0
      ? `<div class="ag-focal-subsection" data-boost-section="repro">
          <div class="ag-focal-subhead">
            <span class="ag-focal-subtitle">Red → Green 复现对照</span>
            <span class="muted-caption">先失败复现锁定根因，再以客观回执确认修复闭环</span>
          </div>
          <div class="ag-repro-list">
            ${model.reproBaselines.map((item) => {
              const redCode = item.red_exit_code !== null && item.red_exit_code !== undefined ? `exit ${item.red_exit_code}` : '失败基线';
              const greenOk = Boolean(item.green_passed);
              const greenCode = item.green_exit_code !== null && item.green_exit_code !== undefined
                ? `exit ${item.green_exit_code}`
                : (greenOk ? 'exit 0' : '待复测');
              const receiptRef = item.green_verification_id || item.red_receipt_ref || '';
              return `<div class="ag-repro-row">
                <div class="ag-repro-step mono">${escapeHtml(item.step_key || item.step_id || 'Step')}</div>
                <div class="ag-repro-stage is-red">
                  <span class="ag-repro-tag is-red">RED 复现</span>
                  <code class="mono tabular">${escapeHtml(redCode)}</code>
                  ${item.red_command_id ? `<span class="muted-caption mono">#${escapeHtml(shortId(item.red_command_id))}</span>` : ''}
                  ${item.red_summary ? `<span class="ag-repro-summary" title="${escapeHtml(item.red_summary)}">${escapeHtml(item.red_summary)}</span>` : ''}
                </div>
                <span class="ag-repro-arrow" aria-hidden="true">→</span>
                <div class="ag-repro-stage ${greenOk ? 'is-green' : 'is-pending'}">
                  <span class="ag-repro-tag ${greenOk ? 'is-green' : 'is-pending'}">${greenOk ? 'GREEN 通过' : 'GREEN 待核验'}</span>
                  <code class="mono tabular">${escapeHtml(greenCode)}</code>
                  ${receiptRef ? `<span class="ag-receipt-chip mono" title="验证回执 ${escapeHtml(receiptRef)}">回执 ${escapeHtml(shortId(receiptRef))}</span>` : ''}
                  ${item.green_summary ? `<span class="ag-repro-summary" title="${escapeHtml(item.green_summary)}">${escapeHtml(item.green_summary)}</span>` : ''}
                </div>
              </div>`;
            }).join('')}
          </div>
        </div>`
      : '';

    const sliceLabels = {
      spec_and_edge_cases: '规格与边界反例',
      regression_and_resource_safety: '回归与资源安全',
      boundary_null: '边界与空值',
      concurrency_state: '并发与状态序',
      caller_regression: '调用方回归',
      security_resource: '安全与资源释放',
    };
    const statusSpecs = {
      resolved: { label: '已修复', tone: 'tint-success' },
      dismissed: { label: '已驳回', tone: 'tint-muted' },
      open: { label: '待消项', tone: 'tint-warning' },
    };
    const findingsHtml = model.findings.length > 0
      ? `<div class="ag-focal-subsection" data-boost-section="findings">
          <div class="ag-focal-subhead">
            <span class="ag-focal-subtitle">Challenge Findings 多切片反例面板</span>
            <div class="ag-focal-badges">
              ${fc.critical > 0 ? `<span class="ag-sev-pill is-critical tabular">CRITICAL ${fc.critical}</span>` : ''}
              ${fc.high > 0 ? `<span class="ag-sev-pill is-high tabular">HIGH ${fc.high}</span>` : ''}
              ${fc.medium > 0 ? `<span class="ag-sev-pill is-medium tabular">MEDIUM ${fc.medium}</span>` : ''}
              ${(fc.low + fc.info) > 0 ? `<span class="ag-sev-pill is-low tabular">LOW/INFO ${fc.low + fc.info}</span>` : ''}
            </div>
          </div>
          <div class="ag-findings-list" role="list">
            ${model.findings.map((f) => {
              const sev = String(f.severity || 'info').toLowerCase();
              const stSpec = statusSpecs[f.status] || statusSpecs.open;
              const openDanger = f.status === 'open' && (sev === 'critical' || sev === 'high');
              const badgeTone = openDanger ? 'tint-danger' : stSpec.tone;
              const loc = f.file
                ? `${f.file}${f.line !== null && f.line !== undefined && f.line !== '' ? `:${f.line}${f.line_end && f.line_end !== f.line ? `-${f.line_end}` : ''}` : ''}`
                : '';
              const sliceText = f.slice ? (sliceLabels[f.slice] || f.slice) : '';
              return `<div class="ag-finding-item is-${escapeHtml(sev)}" role="listitem" data-finding-severity="${escapeHtml(sev)}" data-finding-status="${escapeHtml(f.status)}">
                <div class="ag-finding-top">
                  <span class="ag-sev-pill is-${escapeHtml(sev)} mono">${escapeHtml(sev.toUpperCase())}</span>
                  ${sliceText ? `<span class="chip-tag tint-muted">${escapeHtml(sliceText)}</span>` : ''}
                  ${loc ? `<code class="ag-finding-loc mono" title="${escapeHtml(loc)}">${escapeHtml(loc)}</code>` : ''}
                  <span class="pill-badge ${badgeTone} ag-finding-status"${f.dismiss_reason ? ` title="${escapeHtml(f.dismiss_reason)}"` : ''}>${escapeHtml(stSpec.label)}</span>
                </div>
                ${f.title ? `<div class="ag-finding-title">${escapeHtml(f.title)}</div>` : ''}
                ${f.counterexample ? `<div class="ag-finding-ce"><span class="ag-finding-ce-k">反例输入</span><code class="mono">${escapeHtml(f.counterexample)}</code></div>` : ''}
                ${f.status === 'dismissed' && f.dismiss_reason ? `<div class="muted-caption">驳回依据：${escapeHtml(f.dismiss_reason)}</div>` : ''}
              </div>`;
            }).join('')}
          </div>
        </div>`
      : '';

    const bakeoff = model.bakeoff;
    const bakeoffHtml = (bakeoff?.enabled && Array.isArray(bakeoff.candidates) && bakeoff.candidates.length > 0)
      ? `<div class="ag-focal-subsection" data-boost-section="bakeoff">
          <div class="ag-focal-subhead">
            <span class="ag-focal-subtitle">A/B 双候选竞速评测（Bake-off）</span>
            <span class="muted-caption">${escapeHtml(bakeoff.tie_break_reason || '裁决序：验收全通过 → 零未决高危反例 → 核心验证耗时更短')}</span>
          </div>
          <div class="ag-table-scroll">
            <table class="ag-focal-table ag-bakeoff-table" aria-label="Bake-off 双候选对比表">
              <thead>
                <tr>
                  <th>候选方案</th>
                  <th>通过验收项</th>
                  <th>实测耗时</th>
                  <th>裁决状态与归档 Diff</th>
                </tr>
              </thead>
              <tbody>
                ${bakeoff.candidates.map((cand, idx) => {
                  const label = cand.label || `候选 ${idx === 0 ? 'A' : 'B'}`;
                  const critText = cand.total_criteria > 0
                    ? `${cand.passed_criteria} / ${cand.total_criteria} 通过`
                    : (cand.all_criteria_passed ? '全部通过' : '评测中');
                  const highNote = cand.open_high_findings > 0 ? ` · 未决高危 ${cand.open_high_findings}` : '';
                  const diffStats = cand.diff_stats;
                  const statText = diffStats && (diffStats.added_lines != null || diffStats.deleted_lines != null)
                    ? ` (+${diffStats.added_lines ?? 0}/-${diffStats.deleted_lines ?? 0})`
                    : '';
                  let actionHtml = '';
                  if (cand.is_winner) {
                    actionHtml = `<span class="pill-badge tint-success">胜出已合入</span>${
                      cand.workspace_id
                        ? ` <button type="button" class="btn btn-ghost btn-xs" data-bakeoff-diff-ws="${escapeHtml(cand.workspace_id)}" data-bakeoff-worker="${escapeHtml(cand.worker_id || '')}">查看合入 Diff</button>`
                        : ''
                    }`;
                  } else {
                    const statusBadge = cand.step_state === 'superseded' || bakeoff.status === 'decided' || cand.archive_source === 'bakeoff_runner_up'
                      ? '<span class="pill-badge tint-muted">落选已归档</span>'
                      : '<span class="pill-badge tint-warning">候选评测中</span>';
                    const diffBtn = cand.workspace_id
                      ? ` <button type="button" class="btn btn-secondary btn-xs" data-bakeoff-diff-ws="${escapeHtml(cand.workspace_id)}" data-bakeoff-worker="${escapeHtml(cand.worker_id || '')}">查看落选归档 Diff${escapeHtml(statText)}</button>`
                      : (cand.worker_id ? ` <button type="button" class="btn btn-secondary btn-xs" data-worker-id="${escapeHtml(cand.worker_id)}">打开候选工作区</button>` : '');
                    actionHtml = `${statusBadge}${diffBtn}`;
                  }
                  return `<tr class="${cand.is_winner ? 'is-winner-row' : 'is-runnerup-row'}">
                    <td>
                      <div class="ag-bakeoff-cand-cell">
                        <strong>${escapeHtml(label)}</strong>
                        ${cand.step_key ? `<span class="mono muted-caption">${escapeHtml(cand.step_key)}</span>` : ''}
                        ${cand.worker_name ? renderSwarmOverviewChip(cand.worker_name, 'coder') : ''}
                      </div>
                    </td>
                    <td class="tabular"><span class="${cand.all_criteria_passed ? 'ag-text-ok' : ''}">${escapeHtml(critText)}</span>${highNote ? `<span class="ag-text-warn">${escapeHtml(highNote)}</span>` : ''}</td>
                    <td class="mono tabular">${escapeHtml(formatDurationMs(cand.duration_ms))}</td>
                    <td><div class="ag-bakeoff-actions">${actionHtml}</div></td>
                  </tr>`;
                }).join('')}
              </tbody>
            </table>
          </div>
        </div>`
      : '';

    return `<section class="ag-card ag-mode-focal-card ag-boost-evidence-card" aria-label="攻坚与反证证据卡" data-overview-region="boost-evidence">
      <div class="ag-focal-head">
        <div class="ag-focal-title-wrap">
          <span class="ag-focal-kicker tint-boost">BOOST EVIDENCE</span>
          <h2 class="ag-focal-title">攻坚与反证证据卡</h2>
        </div>
        <div class="ag-focal-badges">
          ${findingHeadBadge}
          ${eqBadgeHtml}
        </div>
      </div>
      ${reproHtml}
      ${findingsHtml}
      ${bakeoffHtml}
    </section>`;
  }

  function computeFallbackWaves(steps, interfaceContracts) {
    const stepList = Array.isArray(steps) ? steps : [];
    const business = stepList.filter((s) => s.kind !== 'integration' && s.state !== 'superseded');
    const integration = stepList.find((s) => s.kind === 'integration') || null;
    if (!business.length && !integration) {
      return { waves: [], integrationGate: null, handoffPacks: {}, blockingStepIds: new Set(), hasMultiWave: false };
    }
    const byId = new Map(business.map((s) => [String(s.id), s]));
    const byKey = new Map(business.map((s) => [String(s.step_key || s.id), s]));
    const outgoing = new Map(business.map((s) => [String(s.id), []]));
    const indegree = new Map(business.map((s) => [String(s.id), 0]));

    for (const s of business) {
      const sid = String(s.id);
      const deps = Array.isArray(s.dependencies) ? s.dependencies : [];
      for (const rawDep of deps) {
        const depStep = byId.get(String(rawDep)) || byKey.get(String(rawDep));
        if (!depStep || String(depStep.id) === sid) continue;
        outgoing.get(String(depStep.id)).push(sid);
        indegree.set(sid, (indegree.get(sid) || 0) + 1);
      }
    }

    const queue = business.filter((s) => (indegree.get(String(s.id)) || 0) === 0).map((s) => String(s.id));
    const levelMap = new Map(queue.map((id) => [id, 0]));
    const pending = new Map(indegree);
    for (let i = 0; i < queue.length; i += 1) {
      const cur = queue[i];
      const curLvl = levelMap.get(cur) || 0;
      for (const nxt of outgoing.get(cur) || []) {
        const rem = (pending.get(nxt) || 0) - 1;
        pending.set(nxt, rem);
        levelMap.set(nxt, Math.max(levelMap.get(nxt) || 0, curLvl + 1));
        if (rem === 0) queue.push(nxt);
      }
    }
    for (const s of business) {
      const sid = String(s.id);
      if (!levelMap.has(sid)) levelMap.set(sid, 0);
    }

    const maxLvl = Math.max(0, ...Array.from(levelMap.values()));
    const waves = [];
    for (let lvl = 0; lvl <= maxLvl; lvl += 1) {
      const wSteps = business.filter((s) => (levelMap.get(String(s.id)) || 0) === lvl);
      if (!wSteps.length) continue;
      const doneCnt = wSteps.filter((s) => s.state === 'done').length;
      const activeCnt = wSteps.filter((s) => SWARM_ACTIVE_STEP_STATES.has(s.state)).length;
      const st = doneCnt === wSteps.length ? 'done' : (activeCnt > 0 || doneCnt > 0 ? 'active' : 'pending');
      waves.push({
        wave_index: waves.length + 1,
        label: `Wave ${waves.length + 1}`,
        status: st,
        done_count: doneCnt,
        total_count: wSteps.length,
        steps: wSteps.map((s) => ({
          step_id: s.id,
          step_key: s.step_key || s.id,
          state: s.state,
          owner: s.owner || '',
        })),
      });
    }

    const handoffPacks = {};
    for (const s of stepList) {
      const pack = s.checkpoint?.wave_handoff_pack;
      if (!pack || typeof pack !== 'object') continue;
      const digests = [];
      const rawFiles = pack.contract_files ?? pack.contracts ?? pack.file_digests ?? pack.digests;
      if (Array.isArray(rawFiles)) {
        for (const item of rawFiles) {
          if (item && typeof item === 'object') {
            digests.push({
              path: String(item.path || item.file || ''),
              sha256: String(item.sha256 || item.digest || item.hash || ''),
            });
          }
        }
      } else if (rawFiles && typeof rawFiles === 'object') {
        for (const [p, d] of Object.entries(rawFiles)) {
          digests.push({ path: String(p), sha256: String(typeof d === 'object' ? (d?.sha256 || d?.digest || '') : d) });
        }
      } else if (pack.digest || pack.sha256) {
        digests.push({ path: '', sha256: String(pack.digest || pack.sha256) });
      }
      const mergeReady = typeof pack.merge_ready === 'boolean'
        ? pack.merge_ready
        : (typeof pack.merged_ready === 'boolean'
            ? pack.merged_ready
            : String(s.state || '') === 'done');
      const entry = {
        step_id: s.id,
        step_key: s.step_key || s.id,
        merge_ready: mergeReady,
        merged_commit: String(pack.merged_commit || pack.commit_sha || ''),
        contract_digests: digests,
      };
      handoffPacks[String(s.id)] = entry;
      if (s.step_key) handoffPacks[String(s.step_key)] = entry;
    }

    const blockingStepIds = new Set();
    for (const s of business) {
      const sid = String(s.id);
      const downIds = outgoing.get(sid) || [];
      if (downIds.length > 0 && s.state !== 'done') {
        blockingStepIds.add(sid);
      }
    }
    for (const ic of Array.isArray(interfaceContracts) ? interfaceContracts : []) {
      if (!ic.producerStep) continue;
      const prod = byId.get(ic.producerStep) || byKey.get(ic.producerStep);
      if (prod && prod.state !== 'done') {
        blockingStepIds.add(String(prod.id));
      }
    }

    const integrationGate = integration
      ? {
          step_id: integration.id,
          step_key: integration.step_key || '整树终验',
          label: '整树终验',
          state: integration.state,
          done: integration.state === 'done',
        }
      : {
          step_id: null,
          step_key: '整树终验',
          label: '整树终验',
          state: business.length > 0 && business.every((s) => s.state === 'done') && runStatusIsDone(state.run) ? 'done' : 'pending',
          done: business.length > 0 && business.every((s) => s.state === 'done') && runStatusIsDone(state.run),
        };

    return {
      waves,
      integrationGate,
      handoffPacks,
      blockingStepIds,
      hasMultiWave: waves.length >= 2 || Object.keys(handoffPacks).length > 0,
    };
  }

  function runStatusIsDone(run) {
    return String(run?.status || '').toLowerCase() === 'completed';
  }

  function resolveTeamworkContractsModel(run, steps) {
    const tp = state.taskPacket;
    const pc = state.packetContracts && typeof state.packetContracts === 'object' ? state.packetContracts : null;
    const wh = state.waveHandoffs && typeof state.waveHandoffs === 'object' ? state.waveHandoffs : null;
    const runMeta = safeJsonParse(run?.metadata ?? run?.metadata_json, {}) || {};
    const rawMetaPc = runMeta.packet_contracts && typeof runMeta.packet_contracts === 'object' ? runMeta.packet_contracts : null;

    const status = String(pc?.status || tp?.status || rawMetaPc?.status || '').toLowerCase();
    const version = pc?.version ?? tp?.version ?? rawMetaPc?.version ?? null;
    const planGate = pc?.plan_gate && typeof pc.plan_gate === 'object'
      ? pc.plan_gate
      : {
          status: status === 'draft_review' ? 'awaiting_confirmation' : (['active', 'frozen'].includes(status) ? 'confirmed' : (status || 'none')),
          required: status === 'draft_review' || Boolean(rawMetaPc?.plan_gate_required),
        };

    const lockedDecisions = normalizeStringList(
      pc?.locked_decisions ?? tp?.locked_decisions ?? tp?.locked_decisions_json ?? rawMetaPc?.locked_decisions
    );
    const nonGoals = normalizeStringList(
      pc?.non_goals ?? tp?.non_goals ?? tp?.non_goals_json ?? rawMetaPc?.non_goals
    );
    const sharedReadonlyPaths = normalizeStringList(
      pc?.shared_readonly_paths ?? tp?.shared_readonly_paths ?? tp?.shared_readonly_paths_json ?? rawMetaPc?.shared_readonly_paths
    );
    const interfaceContracts = normalizeInterfaceContractsList(
      pc?.interface_contracts ?? tp?.interface_contracts ?? tp?.interface_contracts_json ?? rawMetaPc?.interface_contracts
    );

    const readonlyViolations = Array.isArray(pc?.readonly_violations)
      ? pc.readonly_violations
      : (() => {
          const list = [];
          for (const v of Array.isArray(rawMetaPc?.readonly_violations) ? rawMetaPc.readonly_violations : []) {
            list.push(typeof v === 'object' ? v : { path: String(v) });
          }
          for (const ws of state.workspaces) {
            const manifest = safeJsonParse(ws.snapshot_manifest ?? ws.snapshot_manifest_json, {});
            for (const rv of Array.isArray(manifest?.readonly_violations) ? manifest.readonly_violations : []) {
              list.push(typeof rv === 'object' ? rv : { workspace_id: ws.id, path: String(rv) });
            }
          }
          return list;
        })();

    const fallbackWaveData = computeFallbackWaves(steps, interfaceContracts);
    const waves = Array.isArray(wh?.waves) && wh.waves.length > 0
      ? wh.waves.map((w, idx) => ({ ...w, wave_index: w.wave_index ?? w.wave ?? (idx + 1) }))
      : fallbackWaveData.waves;
    const packsFromList = {};
    if (Array.isArray(wh?.packs)) {
      for (const pk of wh.packs) {
        if (!pk || typeof pk !== 'object') continue;
        const cDigests = Array.isArray(pk.contract_digests)
          ? pk.contract_digests
          : (pk.contract_file_digests && typeof pk.contract_file_digests === 'object'
              ? Object.entries(pk.contract_file_digests).map(([p, s]) => ({ path: String(p), sha256: String(s || '') }))
              : []);
        const normPk = {
          ...pk,
          merge_ready: Boolean(pk.merge_ready ?? pk.merged_ready),
          contract_digests: cDigests,
        };
        if (pk.step_id) packsFromList[String(pk.step_id)] = normPk;
        if (pk.step_key) packsFromList[String(pk.step_key)] = normPk;
      }
    }
    const handoffPacks = {
      ...fallbackWaveData.handoffPacks,
      ...packsFromList,
      ...(wh?.handoff_packs && typeof wh.handoff_packs === 'object' ? wh.handoff_packs : {}),
    };
    const pipelineFinal = Array.isArray(wh?.pipeline) ? wh.pipeline.find((item) => item?.kind === 'final_verify') : null;
    const integrationGate = (wh?.integration_gate && typeof wh.integration_gate === 'object')
      ? wh.integration_gate
      : (pipelineFinal || fallbackWaveData.integrationGate);

    const blockingStepIds = new Set(fallbackWaveData.blockingStepIds);
    for (const rawList of [wh?.blocking_contract_nodes, wh?.blocking_contract_step_ids]) {
      if (Array.isArray(rawList)) {
        for (const item of rawList) {
          const id = typeof item === 'object' ? (item?.step_id || item?.id) : item;
          if (id) blockingStepIds.add(String(id));
        }
      }
    }

    const stepList = Array.isArray(steps) ? steps : [];
    const stepByKeyOrId = new Map();
    for (const s of stepList) {
      stepByKeyOrId.set(String(s.id), s);
      if (s.step_key) stepByKeyOrId.set(String(s.step_key), s);
    }

    const stepMergedReadyFallback = (stepObj) => {
      if (!stepObj || String(stepObj.state || '') !== 'done') return false;
      if (stepObj.checkpoint?.wave_handoff_pack || stepObj.checkpoint?.merge) return true;
      const wsId = stepObj.workspace_id;
      if (!wsId) return true;
      const ws = state.workspaces.find((w) => String(w.id) === String(wsId));
      if (!ws) return true;
      return ['merged', 'cleaned'].includes(String(ws.status || '').toLowerCase()) || Boolean(ws.merged_commit);
    };

    const enrichedContracts = interfaceContracts.map((ic) => {
      const prodIsFrozenPacket = !ic.producerStep || ic.producerStep === 'frozen_packet';
      const prodStep = !prodIsFrozenPacket ? stepByKeyOrId.get(ic.producerStep) : null;
      const pack = (prodStep && (handoffPacks[String(prodStep.id)] || handoffPacks[String(prodStep.step_key)])) ||
        (ic.producerStep ? handoffPacks[ic.producerStep] : null) || null;
      const mergeReady = typeof ic.upstreamMergeReady === 'boolean'
        ? ic.upstreamMergeReady
        : (prodIsFrozenPacket
            ? status !== 'draft_review'
            : Boolean(pack?.merge_ready ?? stepMergedReadyFallback(prodStep)));
      let digests = Array.isArray(ic.contractDigests) && ic.contractDigests.length > 0 ? ic.contractDigests : [];
      if (!digests.length && Array.isArray(pack?.contract_digests) && pack.contract_digests.length > 0) {
        if (ic.contractPaths.length > 0) {
          const matched = pack.contract_digests.filter((d) => ic.contractPaths.some((cp) => d.path === cp || String(d.path || '').endsWith(cp)));
          digests = matched.length > 0 ? matched : pack.contract_digests;
        } else {
          digests = pack.contract_digests;
        }
      }
      return {
        ...ic,
        producerStepObj: prodStep || null,
        upstreamMergeReady: mergeReady,
        upstreamStepState: ic.upstreamStepState || prodStep?.state || '',
        contractDigests: digests,
      };
    });

    const hasStructuredContracts = Boolean(
      status === 'draft_review' ||
      planGate?.required ||
      lockedDecisions.length > 0 ||
      nonGoals.length > 0 ||
      sharedReadonlyPaths.length > 0 ||
      enrichedContracts.length > 0 ||
      readonlyViolations.length > 0
    );
    const hasWaveMetadata = Boolean(
      Object.keys(handoffPacks).length > 0 ||
      (Array.isArray(wh?.waves) && wh.waves.length >= 2) ||
      fallbackWaveData.hasMultiWave
    );

    return {
      status,
      version,
      planGate,
      lockedDecisions,
      nonGoals,
      sharedReadonlyPaths,
      readonlyViolations,
      readonlyClean: readonlyViolations.length === 0,
      interfaceContracts: enrichedContracts,
      waves,
      integrationGate,
      handoffPacks,
      blockingStepIds,
      hasStructuredContracts,
      hasWaveMetadata,
      hasFocalData: hasStructuredContracts || hasWaveMetadata,
    };
  }

  function renderTeamworkPlanGateBanner(run, twModel) {
    const isDraftReview = twModel.status === 'draft_review' || Boolean(twModel.planGate?.required && twModel.planGate?.status === 'awaiting_confirmation');
    if (!isDraftReview) return '';
    const ownSummary = getOwnershipSummary();
    const verLabel = twModel.version ? `v${twModel.version}` : 'v1';
    const ownershipRaw = state.taskPacket?.file_ownership ?? state.taskPacket?.file_ownership_json;
    const ownershipRows = parseFileOwnershipRows(safeJsonParse(ownershipRaw, null));
    const previewRows = ownershipRows.slice(0, 4);

    return `<section class="ag-card ag-plan-gate-card" role="region" aria-label="待确认架构契约与文件归属矩阵" data-overview-region="plan-gate">
      <div class="ag-plan-gate-head">
        <div class="ag-plan-gate-title-wrap">
          <span class="pill-badge tint-warning mono">PLAN GATE · ${escapeHtml(verLabel)}</span>
          <h2 class="ag-plan-gate-title">待确认架构契约与文件归属矩阵</h2>
        </div>
        <button type="button" class="btn btn-accent btn-xs" data-view="members" data-packet>核对完整任务包与归属矩阵 ›</button>
      </div>
      <p class="ag-plan-gate-desc">当前任务包处于 <code>draft_review</code> 待确认门禁：需确认架构边界、跨模块接口契约与独占文件归属并冻结为 <code>frozen</code> 后，方可派发 Wave 1 并行实现。</p>
      <div class="ag-plan-gate-metrics">
        <span class="ag-readiness-pill is-warn tabular">独占归属 ${ownSummary.ownerCount} 人 · ${ownSummary.pathCount} 处路径</span>
        <span class="pill-badge tint-teamwork tabular">接口契约 ${twModel.interfaceContracts.length} 项</span>
        <span class="pill-badge tint-muted tabular">只读保护路径 ${twModel.sharedReadonlyPaths.length} 处</span>
        <span class="pill-badge tint-muted tabular">锁定决策 ${twModel.lockedDecisions.length} 项 · 排除项 ${twModel.nonGoals.length} 项</span>
      </div>
      ${previewRows.length > 0 ? `
        <div class="ag-plan-gate-matrix">
          ${previewRows.map((row) => {
            const cleanOwner = normalizeHandle(row.owner);
            const files = (row.files || []).filter(Boolean);
            return `<div class="ag-plan-gate-owner-row">
              <span class="mono ag-plan-gate-owner">@${escapeHtml(cleanOwner || 'unassigned')}</span>
              <div class="ownership-paths">
                ${files.slice(0, 4).map((f) => `<span class="path-chip">${escapeHtml(typeof f === 'object' ? JSON.stringify(f) : f)}</span>`).join('')}
                ${files.length > 4 ? `<span class="muted-caption">+${files.length - 4}</span>` : ''}
              </div>
            </div>`;
          }).join('')}
        </div>
      ` : ''}
    </section>`;
  }

  function renderTeamworkContractsCard(run, twModel) {
    if (!twModel.hasFocalData) return '';

    const decisionsDetailKey = 'tw-locked-decisions';
    const decisionsOpen = state.overviewExpanded.has(decisionsDetailKey);
    const hasDecisionsOrNonGoals = twModel.lockedDecisions.length > 0 || twModel.nonGoals.length > 0;
    const firstDecisionPreview = twModel.lockedDecisions[0] || twModel.nonGoals[0] || '';

    const decisionsHtml = hasDecisionsOrNonGoals
      ? `<details class="ag-tw-decisions-strip" data-overview-detail="${decisionsDetailKey}" ${decisionsOpen ? 'open' : ''}>
          <summary class="ag-tw-decisions-summary">
            <span class="ag-tw-decisions-left">
              <span class="pill-badge tint-teamwork tabular">锁定决策 ${twModel.lockedDecisions.length}</span>
              <span class="pill-badge tint-muted tabular">Non-goals ${twModel.nonGoals.length}</span>
              ${firstDecisionPreview ? `<span class="ag-tw-decisions-preview">${escapeHtml(firstDecisionPreview)}</span>` : ''}
            </span>
            <span class="ag-tw-decisions-toggle">展开契约边界 ${AG_CHEVRON_DOWN_SVG}</span>
          </summary>
          <div class="ag-tw-decisions-grid">
            <div>
              <div class="ag-focal-mini-label">锁定架构决策（locked_decisions）</div>
              ${twModel.lockedDecisions.length
                ? `<ul class="ag-tw-bullet-list">${twModel.lockedDecisions.map((d) => `<li><span class="ag-tw-bullet is-lock" aria-hidden="true">◆</span><span>${escapeHtml(d)}</span></li>`).join('')}</ul>`
                : '<p class="muted-caption" style="margin:0;">未登记锁定决策</p>'}
            </div>
            <div>
              <div class="ag-focal-mini-label">非目标排除边界（non_goals）</div>
              ${twModel.nonGoals.length
                ? `<ul class="ag-tw-bullet-list">${twModel.nonGoals.map((n) => `<li><span class="ag-tw-bullet is-nongoal" aria-hidden="true">⊘</span><span>${escapeHtml(n)}</span></li>`).join('')}</ul>`
                : '<p class="muted-caption" style="margin:0;">未登记排除边界</p>'}
            </div>
          </div>
        </details>`
      : '';

    const packRowsFallback = !twModel.interfaceContracts.length
      ? Object.values(twModel.handoffPacks).filter((p, idx, arr) => p?.step_id && arr.findIndex((x) => x?.step_id === p.step_id) === idx)
      : [];

    const contractsTableHtml = twModel.interfaceContracts.length > 0
      ? `<div class="ag-focal-subsection" data-teamwork-section="interface-contracts">
          <div class="ag-focal-subhead">
            <span class="ag-focal-subtitle">跨模块接口契约表</span>
            <span class="muted-caption tabular">共 ${twModel.interfaceContracts.length} 项契约映射</span>
          </div>
          <div class="ag-table-scroll">
            <table class="ag-focal-table ag-contracts-table" aria-label="跨模块接口契约表">
              <thead>
                <tr>
                  <th>接口签名 / 契约项</th>
                  <th>提供方步骤 → 消费方步骤</th>
                  <th>契约文件 SHA-256 指纹</th>
                  <th>上游合入状态</th>
                </tr>
              </thead>
              <tbody>
                ${twModel.interfaceContracts.map((ic) => {
                  const prodLabel = ic.producerStepObj?.step_key || ic.producerStep || '上游步骤';
                  const consLabel = ic.consumerSteps.length ? ic.consumerSteps.join(', ') : '下游消费方';
                  const prodBtn = ic.producerStepObj
                    ? `<button type="button" class="swarm-link mono" data-swarm-step="${escapeHtml(ic.producerStepObj.id)}">${escapeHtml(prodLabel)}</button>`
                    : `<span class="mono">${escapeHtml(prodLabel)}</span>`;
                  const digestChips = Array.isArray(ic.contractDigests) && ic.contractDigests.length > 0
                    ? ic.contractDigests.map((d) => {
                        const sha = String(d.sha256 || d.digest || '');
                        const shortSha = sha ? sha.slice(0, 12) : '待生成';
                        const label = d.path ? `${d.path.split('/').pop()}:${shortSha}` : shortSha;
                        return `<code class="ag-digest-chip mono" title="${escapeHtml([d.path, sha].filter(Boolean).join(' · '))}">${escapeHtml(label)}</code>`;
                      }).join(' ')
                    : (ic.contractPaths.length > 0
                        ? ic.contractPaths.map((p) => `<span class="path-chip" title="${escapeHtml(p)}">${escapeHtml(p)} · 指纹待采集</span>`).join(' ')
                        : '<span class="muted-caption">待上游提交采集</span>');
                  const readyBadge = ic.upstreamMergeReady
                    ? '<span class="pill-badge tint-success">上游合入就绪</span>'
                    : '<span class="pill-badge tint-warning">等待上游合入</span>';
                  return `<tr>
                    <td>
                      <strong class="mono">${escapeHtml(ic.name)}</strong>
                      ${ic.signature && ic.signature !== ic.name ? `<div class="muted-caption mono ag-contract-sig">${escapeHtml(ic.signature)}</div>` : ''}
                    </td>
                    <td>
                      <div class="ag-contract-route">${prodBtn} <span class="ag-repro-arrow" aria-hidden="true">→</span> <span class="mono">${escapeHtml(consLabel)}</span></div>
                    </td>
                    <td><div class="ag-digest-list">${digestChips}</div></td>
                    <td>${readyBadge}</td>
                  </tr>`;
                }).join('')}
              </tbody>
            </table>
          </div>
        </div>`
      : (packRowsFallback.length > 0
          ? `<div class="ag-focal-subsection" data-teamwork-section="handoff-packs">
              <div class="ag-focal-subhead">
                <span class="ag-focal-subtitle">上游波次交接指纹包（Wave Handoff Packs）</span>
              </div>
              <div class="ag-table-scroll">
                <table class="ag-focal-table ag-contracts-table">
                  <thead>
                    <tr>
                      <th>上游步骤</th>
                      <th>契约文件 SHA-256 指纹</th>
                      <th>上游合入状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${packRowsFallback.map((pack) => {
                      const digests = Array.isArray(pack.contract_digests) && pack.contract_digests.length > 0
                        ? pack.contract_digests.map((d) => `<code class="ag-digest-chip mono" title="${escapeHtml([d.path, d.sha256].filter(Boolean).join(' · '))}">${escapeHtml((d.path ? `${d.path.split('/').pop()}:` : '') + String(d.sha256 || '').slice(0, 12))}</code>`).join(' ')
                        : '<span class="muted-caption">—</span>';
                      return `<tr>
                        <td class="mono"><button type="button" class="swarm-link mono" data-swarm-step="${escapeHtml(pack.step_id)}">${escapeHtml(pack.step_key || pack.step_id)}</button></td>
                        <td><div class="ag-digest-list">${digests}</div></td>
                        <td>${pack.merge_ready ? '<span class="pill-badge tint-success">上游合入就绪</span>' : '<span class="pill-badge tint-warning">等待上游合入</span>'}</td>
                      </tr>`;
                    }).join('')}
                  </tbody>
                </table>
              </div>
            </div>`
          : '');

    const roViolationsCount = twModel.readonlyViolations.length;
    const readonlyBadgeHtml = roViolationsCount > 0
      ? `<span class="pill-badge tint-danger tabular" title="${escapeHtml(twModel.readonlyViolations.map((v) => v.path || JSON.stringify(v)).join(', '))}">只读保护越界 ${roViolationsCount} 处</span>`
      : `<span class="pill-badge tint-success tabular">shared_readonly_paths · 零越界（${twModel.sharedReadonlyPaths.length} 处受保护）</span>`;

    const displayWaves = twModel.waves.length >= 2
      ? twModel.waves
      : (twModel.waves.length === 1
          ? [
              twModel.waves[0],
              { wave_index: 2, label: 'Wave 2', status: 'pending', done_count: 0, total_count: 0, steps: [], placeholder: true },
            ]
          : [
              { wave_index: 1, label: 'Wave 1', status: 'pending', done_count: 0, total_count: 0, steps: [], placeholder: true },
              { wave_index: 2, label: 'Wave 2', status: 'pending', done_count: 0, total_count: 0, steps: [], placeholder: true },
            ]);
    const gateDone = Boolean(twModel.integrationGate?.done || twModel.integrationGate?.state === 'done');
    const gateActive = !gateDone && twModel.integrationGate?.state && !['pending', 'queued', 'draft'].includes(String(twModel.integrationGate.state));

    const waveNodesHtml = displayWaves.map((w) => {
      const st = String(w.status || 'pending').toLowerCase();
      const cls = st === 'done' ? 'is-done' : st === 'active' ? 'is-active' : 'is-pending';
      const countTxt = w.total_count > 0 ? `${w.done_count ?? 0}/${w.total_count}` : (w.placeholder ? '按需派发' : '0/0');
      const stepNames = Array.isArray(w.steps) && w.steps.length > 0
        ? w.steps.map((s) => s.step_key || s.step_id).slice(0, 3).join(' · ') + (w.steps.length > 3 ? ` +${w.steps.length - 3}` : '')
        : (w.placeholder ? '无下游依赖波次' : '待拆解');
      return `<div class="ag-wave-stage ${cls}" data-wave-index="${escapeHtml(w.wave_index)}">
        <div class="ag-wave-stage-top">
          <span class="ag-wave-stage-name">${escapeHtml(w.label || `Wave ${w.wave_index}`)}</span>
          <span class="ag-wave-stage-ratio mono tabular">${escapeHtml(countTxt)}</span>
        </div>
        <div class="ag-wave-stage-sub" title="${escapeHtml(stepNames)}">${escapeHtml(stepNames)}</div>
      </div>`;
    }).join('<span class="ag-wave-arrow" aria-hidden="true">→</span>');

    const finalStageCls = gateDone ? 'is-done' : gateActive ? 'is-active' : 'is-pending';
    const finalStageSub = gateDone ? '整树集成已通过' : (gateActive ? '整树终验进行中' : '等待前序波次收口');
    const finalStageInner = `
      <div class="ag-wave-stage-top">
        <span class="ag-wave-stage-name">整树终验</span>
        <span class="ag-wave-stage-ratio mono">${gateDone ? 'PASS' : (gateActive ? 'RUNNING' : 'GATE')}</span>
      </div>
      <div class="ag-wave-stage-sub">${escapeHtml(finalStageSub)}</div>
    `;
    const finalStageHtml = twModel.integrationGate?.step_id
      ? `<button type="button" class="ag-wave-stage ag-wave-stage-btn ${finalStageCls}" data-swarm-step="${escapeHtml(twModel.integrationGate.step_id)}">${finalStageInner}</button>`
      : `<div class="ag-wave-stage ${finalStageCls}">${finalStageInner}</div>`;

    const statusBadge = twModel.status === 'frozen' || twModel.status === 'active'
      ? '<span class="pill-badge tint-success">契约已冻结</span>'
      : (twModel.status === 'draft_review'
          ? '<span class="pill-badge tint-warning">待确认规划门</span>'
          : '');

    return `<section class="ag-card ag-mode-focal-card ag-teamwork-contracts-card" aria-label="架构契约与波次门禁卡" data-overview-region="teamwork-contracts">
      <div class="ag-focal-head">
        <div class="ag-focal-title-wrap">
          <span class="ag-focal-kicker tint-teamwork">ARCHITECTURE &amp; WAVE GATES</span>
          <h2 class="ag-focal-title">架构契约与波次门禁卡</h2>
        </div>
        <div class="ag-focal-badges">
          ${statusBadge}
          ${readonlyBadgeHtml}
        </div>
      </div>
      ${decisionsHtml}
      ${contractsTableHtml}
      <div class="ag-focal-subsection" data-teamwork-section="wave-ribbon">
        <div class="ag-focal-subhead">
          <span class="ag-focal-subtitle">波次推进与只读边界门禁</span>
          ${twModel.sharedReadonlyPaths.length > 0
            ? `<div class="ownership-paths">${twModel.sharedReadonlyPaths.slice(0, 4).map((p) => `<span class="path-chip">${escapeHtml(p)}</span>`).join('')}${twModel.sharedReadonlyPaths.length > 4 ? `<span class="muted-caption">+${twModel.sharedReadonlyPaths.length - 4}</span>` : ''}</div>`
            : '<span class="muted-caption">上游波次合入主线并校验契约指纹后解锁下游波次</span>'}
        </div>
        <div class="ag-wave-ribbon" role="group" aria-label="Wave 1 到 Wave 2 到 整树终验 波次进度带">
          ${waveNodesHtml}
          <span class="ag-wave-arrow" aria-hidden="true">→</span>
          ${finalStageHtml}
        </div>
      </div>
    </section>`;
  }

  function renderSwarmOverview(run, recent, advanced) {
    const effectiveMode = String(run.mode || PAGE_MODE || 'swarm').toLowerCase();
    const profile = getModeUiProfile(effectiveMode);
    const steps = [...new Map((state.workflow?.steps ?? []).map((step) => [step.id, step])).values()];
    const byId = new Map(steps.map((step) => [step.id, step]));
    const business = steps.filter((step) => step.kind !== 'integration' && step.state !== 'superseded');
    const allBusiness = steps.filter((step) => step.kind !== 'integration');
    const done = business.filter((step) => step.state === 'done').length;
    const gate = steps.find((step) => step.kind === 'integration');
    const gateLabel = swarmIntegrationLabel(run, business, gate);
    const ended = isRunEnded();
    const closed = run.status === 'completed' ? '已关单' : ended ? labelRunStatus(run.status) + '（未通过关单）' : '尚未关单';
    const integration = gate?.state === 'done' ? '集成通过' : `本轮集成：${gateLabel}`;
    const goal = state.taskPacket?.goal || '';
    const goalTitle = state.taskPacket?.title || run.title || '运行目标';
    const packetStatus = state.taskPacket?.status || state.packetContracts?.status;
    const goalNote = packetStatus === 'draft' ? '目标未冻结' :
      packetStatus === 'draft_review' ? '待确认架构契约（规划门）' :
      packetStatus && !['active', 'frozen'].includes(packetStatus) ? `任务包：${labelTaskPacketStatus(packetStatus)}` : '';
    const stepSortRank = (s) => (s.state === 'superseded' ? 2 : s.state === 'done' ? 1 : 0);
    const ordered = [...allBusiness].sort((a, b) => stepSortRank(a) - stepSortRank(b));
    const activeSteps = steps.filter((step) => SWARM_ACTIVE_STEP_STATES.has(step.state));
    const doneSteps = steps.filter((step) => step.state === 'done');
    const upcomingSteps = steps.filter((step) => step.state !== 'done' && step.state !== 'superseded');
    const goalKey = 'swarm-goal';
    const goalExpanded = state.overviewExpanded.has(goalKey);
    const attention = renderSwarmAttention(steps, state.workers.filter(needsEndedStopConfirm), effectiveMode);
    const normalWait = !ended && state.progressStatus?.classification === 'normal_wait' && !attention;
    const rm = resolveRunModels(run);
    const mainModelBadge = (rm.liveModel || rm.primaryModel)
      ? renderModelBadge(rm.liveModel || rm.primaryModel, rm.liveModel ? rm.liveEffort : rm.primaryEffort, {
          source: rm.liveModel ? 'live' : rm.primarySource,
          provider: run.codex_model_provider,
          threadId: run.session_id,
          switched: rm.switched,
          compact: true,
        })
      : '';
    const modelDistHtml = state.modelSummary.length > 0
      ? state.modelSummary.map((entry) => {
          const roles = Array.isArray(entry.roles) && entry.roles.length
            ? `（${entry.roles.map((r) => labelSubagentRole(r)).join(' / ')}）` : '';
          return `<span class="metric-chip tabular">${renderModelBadge(entry.model, entry.reasoning_effort, { compact: true })} <span>×${escapeHtml(entry.count)}${escapeHtml(roles)}</span></span>`;
        }).join('')
      : '';

    const progressIconClass = attention ? 'is-warn' : (run.status === 'completed' || (business.length > 0 && done === business.length)) ? 'is-done' : 'is-active';

    const activeCardHtml = activeSteps.length > 0
      ? `<section class="ag-card ag-active-card" aria-label="进行中任务" data-overview-region="active">
          <div class="ag-active-header">
            <span class="ag-spinner-icon is-header" aria-hidden="true">${SWARM_SPINNER_SVG}</span>
            <span class="ag-active-heading">进行中</span>
            <span class="ag-active-count tabular">${activeSteps.length}</span>
          </div>
          <div class="ag-active-list">
            ${activeSteps.map((step) => {
              const stepTitle = step.kind === 'integration' ? (step.step_key || '最终集成') : (step.step_key || step.id);
              const status = swarmStepStatus(step);
              const ownerName = step.owner || (step.kind === 'integration' ? (step.verifier || 'coordinator') : '');
              const ownerWorker = findSwarmOverviewWorker(ownerName);
              const ownerRole = resolveSwarmOverviewRole(ownerName, 'unknown');
              const ownerChip = ownerName ? renderMemberChip(ownerName, ownerRole, mascotStateOf(ownerWorker || ownerName)) : '';
              const nextTextHtml = swarmOverviewNextTextHtml(status, byId);
              const actionHtml = ownerWorker?.current_task
                ? escapeHtml(ownerWorker.current_task)
                : (nextTextHtml || escapeHtml(status.label));
              return `<button type="button" class="ag-active-row" data-swarm-step="${escapeHtml(step.id)}">
                <span class="ag-spinner-icon is-row" aria-hidden="true">${SWARM_SPINNER_SVG}</span>
                <span class="ag-active-row-main">
                  <span class="ag-active-row-title" title="${escapeHtml(stepTitle)}">${escapeHtml(stepTitle)}${step.kind === 'milestone' ? ' <span class="ag-milestone-badge">里程碑</span>' : ''}</span>
                  ${actionHtml ? `<span class="ag-active-row-action">${actionHtml}</span>` : ''}
                </span>
                ${ownerChip ? `<span class="ag-active-row-chip">${ownerChip}</span>` : ''}
              </button>`;
            }).join('')}
          </div>
        </section>`
      : '';

    const stepCriteriaProgress = (step) => {
      const criteria = Array.isArray(step.criteria) ? step.criteria : [];
      const total = Math.max(1, criteria.length || 1);
      if (step.state === 'done' || step.state === 'superseded') return { done: total, total, pct: 100 };
      const records = (state.workflow?.verifications ?? []).filter((v) => v.step_id === step.id && v.attempt === step.attempt);
      const latest = records.at(-1);
      if (latest && Array.isArray(latest.criteria_results) && latest.criteria_results.length > 0) {
        const passed = latest.criteria_results.filter((c) => String(c.status || '').toUpperCase() === 'PASS').length;
        const t = latest.criteria_results.length;
        return { done: passed, total: t, pct: Math.round((passed / t) * 100) };
      }
      const pct = ['implementing', 'candidate_review', 'ready_to_merge', 'integrating', 'integrated_review', 'handoff'].includes(step.state) ? 55 : 0;
      return { done: 0, total, pct };
    };

    const threadCards = ordered.map((step) => {
      const status = swarmStepStatus(step);
      const next = step.state === 'done' ? '' : renderSwarmNext(status, byId);
      const urgent = status.tone === 'tint-warning' && !['宿主待观察', '已观察到未推进'].includes(status.label);
      const dotCls = step.state === 'done' ? 'is-done' : urgent ? 'is-warn' : SWARM_ACTIVE_STEP_STATES.has(step.state) ? 'is-active' : '';
      const fillCls = step.state === 'done' ? '' : urgent ? 'is-warn' : 'is-active';
      const ratio = stepCriteriaProgress(step);
      const ownerWorker = findSwarmOverviewWorker(step.owner);
      const ownerModel = swarmWorkerModelBadge(step.owner);
      const currentTask = ownerWorker?.current_task ? String(ownerWorker.current_task).trim() : '';
      const threadKey = `thread-${step.id}`;
      const threadExpanded = state.overviewExpanded.has(threadKey);
      const criteriaItems = buildSwarmStepCriteria(step);
      const evidenceHtml = renderSwarmStepEvidence(step);
      const isLocalStep = (step.checkpoint?.execution_kind || step.execution_kind) === 'coordinator_local';
      const attemptNum = Number(step.attempt || 0);
      const modeMetaHtml = renderStepModeMeta(step, effectiveMode);
      const criteriaHtml = criteriaItems.length > 0
        ? `<ul class="ag-thread-criteria">${criteriaItems.map((item) => {
            const st = item.status;
            const cls = st === 'PASS' ? 'is-pass' : st === 'FAIL' ? 'is-fail' : 'is-pending';
            const badge = st === 'PASS' ? 'PASS' : st === 'FAIL' ? 'FAIL' : (st || '待验收');
            const mark = st === 'PASS' ? '✓' : st === 'FAIL' ? '✕' : '○';
            return `<li class="ag-thread-criterion ${cls}">
              <span class="ag-criterion-mark" aria-hidden="true">${mark}</span>
              <span class="ag-criterion-text">${escapeHtml(item.text)}</span>
              <span class="ag-criterion-badge">${escapeHtml(badge)}</span>
            </li>`;
          }).join('')}</ul>`
        : '<p class="ag-thread-criteria-empty">暂无逐条验收标准登记</p>';
      return `<div class="ag-thread-card${threadExpanded ? ' is-expanded' : ''}" data-overview-region="task-${escapeHtml(step.id)}">
        <div class="ag-thread-main">
          <div class="ag-thread-left">
            <div class="ag-thread-title-row">
              <span class="ag-status-dot ${dotCls}" aria-hidden="true"></span>
              <button type="button" class="ag-thread-name" data-swarm-step="${escapeHtml(step.id)}">${escapeHtml(step.step_key)}</button>
              ${step.kind === 'milestone' ? '<span class="ag-milestone-badge">里程碑</span>' : ''}
              ${isLocalStep ? '<span class="ag-solo-badge">本地执行</span>' : ''}
              ${attemptNum > 0 ? `<span class="ag-rework-badge tabular">返工 ${escapeHtml(attemptNum)}/3</span>` : ''}
              <span class="ag-thread-status${urgent ? ' is-actionable' : ''}">${escapeHtml(status.label)}</span>
              ${ownerModel}
            </div>
            ${currentTask ? `<p class="ag-thread-current"><span class="ag-thread-current-tag">当前</span><span class="ag-thread-current-text" title="${escapeHtml(currentTask)}">${escapeHtml(currentTask)}</span></p>` : ''}
            ${next ? `<p class="ag-thread-desc">${next}</p>` : ''}
          </div>
          <div class="ag-thread-right">
            <span class="ag-mini-bar" aria-hidden="true"><span class="ag-mini-bar-fill ${fillCls}" style="width:${ratio.pct}%"></span></span>
            <span class="ag-thread-ratio tabular">${ratio.done}/${ratio.total}</span>
            <button type="button" id="ag-thread-toggle-${escapeHtml(step.id)}" class="ag-thread-chevron${threadExpanded ? ' is-expanded' : ''}" data-toggle-thread="${escapeHtml(step.id)}" aria-expanded="${threadExpanded ? 'true' : 'false'}" title="${escapeHtml(threadExpanded ? profile.collapseTitle : profile.expandTitle)}" aria-label="${threadExpanded ? '收起' : '展开'} ${escapeHtml(step.step_key)} 详情">${AG_CHEVRON_RIGHT_SVG}</button>
          </div>
        </div>
        <div class="ag-thread-expand"${threadExpanded ? '' : ' hidden'}>
          <div class="ag-thread-expand-section">
            <div class="ag-thread-expand-label">验收标准</div>
            ${criteriaHtml}
          </div>
          ${modeMetaHtml}
          <div class="ag-thread-meta-row">
            <div class="ag-thread-people">
              ${step.kind === 'integration' ? '' : renderSwarmOverviewRoleChip('作者', step.owner)}
              ${renderSwarmOverviewRoleChip('验收', step.verifier)}
            </div>
            ${evidenceHtml}
          </div>
          <div class="ag-thread-expand-foot">
            <button type="button" class="ag-thread-detail-btn" data-swarm-step="${escapeHtml(step.id)}">查看详情 ›</button>
          </div>
        </div>
      </div>`;
    }).join('');

    const coordLatest = state.messages.findLast((msg) => normalizeHandle(msg.sender).toLowerCase() === 'coordinator');
    const activeTeamWorkers = state.workers.filter((w) => !['stopped', 'killed'].includes(String(w.status || '').toLowerCase()) && !isLeftoverWorker(w));
    const registeredCoordWorker = activeTeamWorkers.find((w) => normalizeHandle(w.name).toLowerCase() === 'coordinator') || null;
    const stripTeamWorkers = activeTeamWorkers.filter((w) => normalizeHandle(w.name).toLowerCase() !== 'coordinator');
    const coordSub = coordLatest
      ? messageSummary(coordLatest)
      : (registeredCoordWorker?.current_task || goal || run.trigger_prompt || '负责任务拆解、门禁核对与最终集成。');
    const retiredCount = state.workers.filter((w) => ['stopped', 'killed'].includes(String(w.status || '').toLowerCase())).length;
    const selectedTeamWorker = resolveSwarmTeamSelection(run, stripTeamWorkers);

    const teamHeroHtml = selectedTeamWorker
      ? (() => {
          const w = selectedTeamWorker;
          const wLatest = state.messages.findLast((msg) => normalizeHandle(msg.sender) === normalizeHandle(w.name));
          const wModel = renderModelBadge(w.model, w.reasoning_effort, { source: w.model_source || (w.model ? 'snapshot' : null), provider: w.model_provider, threadId: w.codex_thread_id, compact: true });
          const wSub = wLatest ? messageSummary(wLatest) : (w.current_task || roleResponsibility(w.role));
          const ownedPaths = getMemberOwnedPaths(w.name);
          const subTree = Array.isArray(w.subagents) && w.subagents.length > 0 ? renderSubagentTree(w.subagents, true) : '';
          return `<div class="ag-team-hero-wrap">
            <button type="button" class="ag-team-card ag-team-hero-card is-member" data-worker-id="${escapeHtml(w.id)}">
              ${renderSwarmAvatar(w.name, w.role, 'lg', mascotStateOf(w))}
              <div class="ag-team-card-body">
                <div class="ag-team-card-top">
                  <span class="ag-team-card-name">@${escapeHtml(normalizeHandle(w.name))}</span>
                  <span class="ag-team-card-role">${escapeHtml(labelRole(w.role))}</span>
                  ${wModel}${renderEffortPlanChip(w)}${renderMemberStatusPill(w.status, isWorkerStalled(w))}
                  ${ownedPaths.length ? `<span class="ag-owned-paths-pill" title="${escapeHtml(ownedPaths.join('\n'))}">负责 ${ownedPaths.length} 处路径</span>` : ''}
                </div>
                <p class="ag-team-card-sub">${escapeHtml(wSub)}</p>
                ${w.current_task && wLatest ? `<p class="ag-team-card-task" title="${escapeHtml(w.current_task)}">当前：${escapeHtml(w.current_task)}</p>` : ''}
              </div>
            </button>
            ${subTree}
          </div>`;
        })()
      : (() => {
          const coordOwnedPaths = getMemberOwnedPaths('coordinator');
          const coordSubTree = Array.isArray(registeredCoordWorker?.subagents) && registeredCoordWorker.subagents.length > 0
            ? renderSubagentTree(registeredCoordWorker.subagents, true)
            : '';
          const coordActionAttr = registeredCoordWorker
            ? `data-worker-id="${escapeHtml(registeredCoordWorker.id)}"`
            : (coordLatest ? `data-open-seq="${escapeHtml(coordLatest.seq)}"` : 'data-view="members"');
          const coordAvatarState = registeredCoordWorker ? mascotStateOf(registeredCoordWorker) : mascotStateOf('coordinator');
          const coordCard = `<button type="button" class="ag-team-card ag-team-hero-card is-coord" ${coordActionAttr}>
            ${renderSwarmAvatar('coordinator', 'coordinator', 'xl', coordAvatarState)}
            <div class="ag-team-card-body">
              <div class="ag-team-card-top">
                <span class="ag-team-card-name">协调者</span>
                <span class="ag-team-card-role">主协调者</span>
                ${mainModelBadge}
                ${registeredCoordWorker ? `${renderEffortPlanChip(registeredCoordWorker)}${renderMemberStatusPill(registeredCoordWorker.status, isWorkerStalled(registeredCoordWorker))}` : ''}
                ${stripTeamWorkers.length > 0 ? `<span class="ag-team-count-pill tabular">${stripTeamWorkers.length} 名活跃</span>` : ''}
                ${coordOwnedPaths.length ? `<span class="ag-owned-paths-pill" title="${escapeHtml(coordOwnedPaths.join('\n'))}">负责 ${coordOwnedPaths.length} 处路径</span>` : ''}
              </div>
              <p class="ag-team-card-sub">${escapeHtml(coordSub)}</p>
              ${registeredCoordWorker?.current_task && coordLatest ? `<p class="ag-team-card-task" title="${escapeHtml(registeredCoordWorker.current_task)}">当前：${escapeHtml(registeredCoordWorker.current_task)}</p>` : ''}
            </div>
          </button>`;
          return coordSubTree ? `<div class="ag-team-hero-wrap">${coordCard}${coordSubTree}</div>` : coordCard;
        })();

    const stackPool = [
      { name: 'coordinator', role: 'coordinator' },
      ...stripTeamWorkers.slice(0, 2).map((w) => ({ name: w.name, role: w.role })),
    ];
    if (stackPool.length < 3) {
      for (const w of state.workers) {
        if (stackPool.length >= 3) break;
        const lower = normalizeHandle(w.name).toLowerCase();
        if (!stackPool.some((item) => normalizeHandle(item.name).toLowerCase() === lower)) {
          stackPool.push({ name: w.name, role: w.role });
        }
      }
    }

    const teamStripHtml = stripTeamWorkers.length > 0
      ? `<div class="ag-team-strip" role="group" aria-label="切换团队成员详情">
          <button type="button" id="ag-team-tile-all" class="ag-team-tile ag-team-tile-all${selectedTeamWorker === null ? ' is-selected' : ''}" data-team-select="all" aria-pressed="${selectedTeamWorker === null ? 'true' : 'false'}" title="查看协调者与全队概况">
            <span class="ag-team-all-box ag-team-stack-${stackPool.length}" aria-hidden="true">
              ${stackPool.map((item, idx) => `<span class="ag-team-stack-item is-slot-${idx}">${renderSwarmAvatar(item.name, item.role, 'xs', null)}</span>`).join('')}
            </span>
            <span class="ag-team-tile-label">全部</span>
          </button>
          ${stripTeamWorkers.map((w) => {
            const handle = normalizeHandle(w.name);
            const isSelected = Boolean(selectedTeamWorker && String(selectedTeamWorker.id) === String(w.id));
            return `<button type="button" id="ag-team-tile-${escapeHtml(w.id)}" class="ag-team-tile${isSelected ? ' is-selected' : ''}" data-team-select="${escapeHtml(w.id)}" aria-pressed="${isSelected ? 'true' : 'false'}" title="@${escapeHtml(handle)} · ${escapeHtml(labelRole(w.role))} · ${escapeHtml(labelMemberStatus(w.status))}">
              ${renderSwarmAvatar(w.name, w.role, 'lg', mascotStateOf(w))}
              <span class="ag-team-tile-label">@${escapeHtml(handle)}</span>
            </button>`;
          }).join('')}
        </div>`
      : '';

    const teamCards = `
      ${teamHeroHtml}
      ${teamStripHtml}
      ${retiredCount > 0 ? `<button type="button" class="ag-section-link" data-view="members" style="align-self:flex-start;padding:2px 4px;">已退役 ${retiredCount} 名成员 · 在「成员」页查看全部 ›</button>` : ''}
      ${state.sessionSubagents.length ? `<details class="retired-members unregistered-subagents-wrap" data-overview-detail="session-subagents" ${state.overviewExpanded.has('session-subagents') ? 'open' : ''}><summary>主会话未登记原生子代理（${state.sessionSubagents.length}）</summary>${renderSubagentTree(state.sessionSubagents, true)}</details>` : ''}
    `;

    const hasGoalMeta = Boolean(mainModelBadge || modelDistHtml || run.session_id);
    const goalIsLong = goal.length > 140 || goal.includes('\n');
    const modeTag = labelMode(effectiveMode);
    const hasSoloStep = effectiveMode === 'boost' && steps.some((s) => (s.checkpoint?.execution_kind || s.execution_kind) === 'coordinator_local');
    const hasDelegatedBoost = effectiveMode === 'boost' && !hasSoloStep && state.workers.some((w) => normalizeHandle(w.name).toLowerCase() !== 'coordinator');
    const boostExecPillHtml = hasSoloStep
      ? '<span class="ag-mode-exec-pill">本地执行 · Solo</span>'
      : hasDelegatedBoost
        ? '<span class="ag-mode-exec-pill">委派执行</span>'
        : '';
    let contractBarHtml = '';
    if (effectiveMode === 'teamwork' && (state.taskPacket || state.planReadiness)) {
      const ownSummary = getOwnershipSummary();
      const versionText = state.taskPacket?.version ? `v${state.taskPacket.version}` : (state.taskPacket ? 'v1' : '');
      const uncovered = state.planReadiness?.uncovered_criteria?.length || 0;
      const conflicts = state.planReadiness?.ownership_conflicts?.length || 0;
      const readyOk = Boolean(state.planReadiness && uncovered === 0 && conflicts === 0);
      const barParts = [
        versionText ? `<span class="pill-badge tint-teamwork mono">任务包 ${escapeHtml(versionText)}</span>` : '',
        ownSummary.pathCount > 0 ? `<button type="button" data-view="members" data-packet>文件归属 ${ownSummary.ownerCount} 人 · ${ownSummary.pathCount} 处路径 ›</button>` : '',
        uncovered > 0 ? `<span class="ag-readiness-pill is-warn tabular">未覆盖验收项 ${uncovered}</span>` : '',
        conflicts > 0 ? `<span class="ag-readiness-pill is-warn tabular">范围冲突 ${conflicts}</span>` : '',
        readyOk ? '<span class="ag-readiness-pill is-ok">计划就绪</span>' : '',
      ].filter(Boolean);
      if (barParts.length > 0) {
        contractBarHtml = `<div class="ag-contract-bar">${barParts.join('')}</div>`;
      }
    }
    const tpCriteriaRaw = state.taskPacket?.acceptance_criteria ?? state.taskPacket?.acceptance_criteria_json;
    const tpCriteria = safeJsonParse(tpCriteriaRaw, []);
    const hasTpCriteria = Array.isArray(tpCriteria) ? tpCriteria.length > 0 : Boolean(tpCriteria);

    const renderProgressStepRow = (s, isDone) => {
      const st = swarmStepStatus(s);
      const stepLabel = s.kind === 'integration' ? '最终集成' : s.step_key;
      const actor = s.owner || (s.kind === 'integration' ? s.verifier : '') || s.verifier || '';
      const chip = actor ? renderSwarmOverviewChip(actor, 'unknown') : '';
      return `<li class="ag-progress-step-item ${isDone ? 'is-done' : 'is-upcoming'}">
        <span class="ag-progress-step-icon ${isDone ? 'is-done' : 'is-upcoming'}" aria-hidden="true">${isDone ? SWARM_CHECK_CIRCLE_SVG : SWARM_DASHED_CIRCLE_SVG}</span>
        <button type="button" class="swarm-link ag-progress-step-link" data-swarm-step="${escapeHtml(s.id)}">${escapeHtml(stepLabel)}</button>
        ${!isDone ? `<span class="ag-progress-step-state">${escapeHtml(st.label)}</span>` : ''}
        ${chip ? `<span class="ag-progress-step-owner">${chip}</span>` : ''}
      </li>`;
    };

    const boostFocalHtml = effectiveMode === 'boost' ? renderBoostEvidenceCard(run, steps) : '';
    const twModel = effectiveMode === 'teamwork' ? resolveTeamworkContractsModel(run, steps) : null;
    const planGateBannerHtml = twModel ? renderTeamworkPlanGateBanner(run, twModel) : '';
    const teamworkFocalHtml = twModel ? renderTeamworkContractsCard(run, twModel) : '';

    return `<div class="ag-overview swarm-overview">
      ${planGateBannerHtml}
      <section class="ag-card ag-goal-card" aria-label="目标" data-overview-region="goal">
        <div class="ag-card-kicker">
          <span>目标</span>
          <span class="ag-goal-mode-pill chip-tag ${getModeTone(effectiveMode)}">${escapeHtml(modeTag)}</span>
          ${boostExecPillHtml}
          ${goalNote ? `<span class="pill-badge tint-warning">${escapeHtml(goalNote)}</span>` : ''}
          ${run.session_seq ? `<span class="mono" style="margin-inline-start:auto;">#${escapeHtml(run.session_seq)}</span>` : ''}
        </div>
        <h2 class="ag-goal-title">${escapeHtml(goalTitle)}</h2>
        ${goal ? `<p class="ag-goal-desc${goalIsLong && !goalExpanded ? ' is-clamped' : ''}">${escapeHtml(goal)}</p>
          ${goalIsLong ? `<button type="button" class="ag-goal-expand-btn" data-toggle-goal>${goalExpanded ? '收起完整目标' : '展开完整目标'}</button>` : ''}`
          : '<p class="ag-goal-desc muted-caption">任务包尚未记录目标。</p>'}
        ${contractBarHtml}
        ${hasGoalMeta ? `<div class="ag-goal-meta-bar">
          ${mainModelBadge ? `<span class="ag-goal-meta-label">主模型</span>${mainModelBadge}` : ''}
          ${modelDistHtml ? `<span class="ag-goal-meta-label">模型分布</span>${modelDistHtml}` : ''}
        </div>` : ''}
      </section>

      ${boostFocalHtml}
      ${teamworkFocalHtml}
      ${activeCardHtml}

      <section class="ag-card ag-progress-card" aria-label="运行进度" data-overview-region="progress">
        <details class="ag-progress-details" data-overview-detail="swarm-progress" ${state.overviewExpanded.has('swarm-progress') ? 'open' : ''}>
          <summary>
            <div class="ag-progress-left">
              ${renderSwarmProgressRing(done, business.length, progressIconClass)}
              ${business.length
                ? `<span><strong class="ag-progress-count tabular">${done} / ${business.length}</strong> 项任务已完成</span>`
                : `<span><strong>${escapeHtml(labelRunStatus(run.status))}</strong> · ${state.workers.length} 名成员 · ${state.boardTotal ?? state.messages.length} 条消息</span>`}
            </div>
            <div class="ag-progress-right">
              ${(business.length || activeSteps.length)
                ? `<span class="ag-progress-threads-pill${activeSteps.length > 0 ? ' is-active' : ''} tabular">${activeSteps.length} ${escapeHtml(profile.activeUnit)}</span>`
                : ''}
              ${AG_CHEVRON_DOWN_SVG}
            </div>
          </summary>
          <div class="ag-progress-body">
            <div class="ag-progress-meta-row">
              <span class="ag-progress-closeout">关单状态：<strong>${escapeHtml(closed)}</strong></span>
              ${gate
                ? `<button type="button" class="ag-progress-gate-btn${gate.state === 'done' ? ' is-pass' : ''}" data-swarm-step="${escapeHtml(gate.id)}">${escapeHtml(integration)}</button>`
                : (business.length || run.workflow_version > 0 ? `<span class="ag-progress-gate-btn">${escapeHtml(integration)}</span>` : '')}
            </div>
            ${steps.length
              ? `<div class="ag-progress-groups">
                  <div class="ag-progress-group">
                    <div class="ag-progress-group-head tabular">已完成 · ${doneSteps.length}</div>
                    ${doneSteps.length
                      ? `<ul class="ag-progress-steps">${doneSteps.map((s) => renderProgressStepRow(s, true)).join('')}</ul>`
                      : '<p class="ag-progress-empty">暂未完成任何任务。</p>'}
                  </div>
                  ${upcomingSteps.length
                    ? `<div class="ag-progress-group">
                        <div class="ag-progress-group-head tabular">接下来 · ${upcomingSteps.length}</div>
                        <ul class="ag-progress-steps">${upcomingSteps.map((s) => renderProgressStepRow(s, false)).join('')}</ul>
                      </div>`
                    : ''}
                </div>`
              : '<p class="ag-progress-empty">暂未完成任何任务。</p><p class="muted-caption" style="margin:0;">当前运行未拆分子步骤，可展开下方「运行详情与高级诊断」查看完整记录。</p>'}
          </div>
        </details>
        ${run.status === 'completed'
          ? `<div class="ag-progress-complete">
              <div class="ag-progress-complete-mascot">${renderSwarmAvatar('coordinator', 'coordinator', 'full', 'done')}</div>
              <div class="ag-progress-complete-copy">
                <strong class="ag-progress-complete-title">本次运行已完成</strong>
                <span class="ag-progress-complete-sub">${escapeHtml(business.length ? `全部 ${done} / ${business.length} 项任务已收口 · ${integration}` : `共 ${state.workers.length} 名成员参与 · ${state.boardTotal ?? state.messages.length} 条消息`)}</span>
              </div>
            </div>`
          : ''}
      </section>

      ${attention ? `<div class="ag-attention-panel swarm-attention-panel" data-overview-region="attention">${attention}</div>` : ''}

      ${(ordered.length || normalWait || hasTpCriteria) ? `<section class="ag-section" data-overview-region="tasks">
        <div class="ag-section-head">
          <h2 class="ag-section-title">${ordered.length ? escapeHtml(profile.stepsHeading) : '验收标准'}</h2>
          <button type="button" class="ag-section-link" data-view="members" data-packet>成员与任务包 ›</button>
        </div>
        ${normalWait ? '<p class="muted-caption" style="margin:0;">正常等待，当前没有登记为需处置的事项。</p>' : ''}
        ${ordered.length
          ? `<div class="ag-threads-list">${threadCards}</div>`
          : hasTpCriteria ? `<div class="ag-card" style="padding:14px 18px;">${renderAcceptanceCriteria(tpCriteria)}</div>` : ''}
      </section>` : ''}

      <section class="ag-section" data-overview-region="team">
        <div class="ag-section-head">
          <h2 class="ag-section-title">团队成员</h2>
          <button type="button" class="ag-section-link" data-view="members">查看全部成员 ›</button>
        </div>
        <div class="ag-team-list">${teamCards}</div>
      </section>

      ${recent.length ? `<section class="ag-section" data-overview-region="updates">
        <div class="ag-section-head">
          <h2 class="ag-section-title">最近动态</h2>
          <button type="button" class="ag-section-link" data-view="board">查看已加载消息 ›</button>
        </div>
        <div class="ag-card ag-updates-card">
          ${recent.map((msg) => `<button type="button" class="ag-update-row" data-open-seq="${escapeHtml(msg.seq)}">
            ${renderSwarmAvatar(msg.sender, inferSenderRole(msg), 'sm')}
            <div class="ag-update-main">
              <span class="ag-update-text">${escapeHtml(messageSummary(msg))}</span>
              <span class="ag-update-meta">@${escapeHtml(normalizeHandle(msg.sender))} · #${escapeHtml(msg.seq)} · ${escapeHtml(formatShortBoardTime(msg.created_at))}</span>
            </div>
          </button>`).join('')}
        </div>
      </section>` : ''}

      <details class="swarm-diagnostics" data-overview-region="diagnostics" data-overview-detail="swarm-advanced" ${state.overviewExpanded.has('swarm-advanced') ? 'open' : ''}>
        <summary><span>运行详情与高级诊断</span>${AG_CHEVRON_DOWN_SVG}</summary>
        <div class="ag-progress-body">${advanced}</div>
      </details>
    </div>`;
  }

  function renderOverview() {
    const focused = el.overviewContent.contains(document.activeElement) ? document.activeElement : null;
    const focusKey = ['id', 'data-action', 'data-view', 'data-open-seq', 'data-worker-id', 'data-swarm-step'].find((key) => focused?.getAttribute(key) != null);
    const region = focused?.closest('[data-overview-region]');
    const detail = region || focused?.tagName === 'SUMMARY' ? focused.closest('[data-overview-detail]') : null;
    const scope = detail ? `[data-overview-detail="${CSS.escape(detail.getAttribute('data-overview-detail'))}"] `
      : region ? `[data-overview-region="${CSS.escape(region.getAttribute('data-overview-region'))}"] ` : '';
    const focusSelector = focusKey ? `${scope}[${focusKey}="${CSS.escape(focused.getAttribute(focusKey))}"]`
      : detail && focused.tagName === 'SUMMARY' ? `${scope}> summary` : null;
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
      el.overviewContent.innerHTML = state.loadState === 'loading'
        ? `<div class="empty-state">${escapeHtml(emptyMsg)}</div>`
        : renderMascotEmptyState(emptyMsg);
      if (focused) el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'overview').focus();
      return;
    }
    const run = state.run;
    const projectRoot = projectFor(canonicalRunProject(run))?.root_path;
    const pathKey = (path) => /^[A-Z]:[\\/]|^\\\\/i.test(path) ? path.replaceAll('\\', '/').toLowerCase() : path;
    const executionRoot = run.execution_root && pathKey(run.execution_root) !== pathKey(projectRoot || '') ? run.execution_root : '';
    const recent = (isSwarmDashboard() ? state.messages.filter((msg) => msg.channel !== 'workflow').slice(-3)
      : state.messages.slice(-6)).reverse();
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
    const sessionOverview = `
      ${hasSessionOverview ? `<div class="session-overview">
        ${run.session_id ? `<strong>Codex 会话：${escapeHtml(sessionName(run))}</strong>
        <span class="mono" title="${escapeHtml(run.session_id)}">${escapeHtml(run.session_id)}</span>
        ${run.session_seq ? `<span class="chip-tag tint-primary tabular">#${escapeHtml(run.session_seq)}</span>` : ''}` : ''}
        ${rm.liveModel || rm.primaryModel ? `<p class="session-overview-detail"><strong>主对话模型</strong> ${liveModelHtml}${triggerModelHtml}</p>` : ''}
        ${modelSummaryHtml}
        ${run.trigger_prompt ? `<p class="session-overview-detail"><strong>触发原话</strong> ${escapeHtml(run.trigger_prompt)}</p>` : ''}
        ${executionRoot ? `<p class="session-overview-detail"><strong>执行目录</strong> <span class="mono">${escapeHtml(executionRoot)}</span></p>` : ''}
      </div>` : ''}`;
    const writeRisk = run.concurrent_local_write_risk ? `<p class="banner banner-warning concurrent-write-warning" role="status"><strong>并发写冲突风险</strong> · 同一工作区有 ${escapeHtml(run.concurrent_project_active_count)} 个活跃任务，至少一个任务可能直接写入项目目录。</p>` : '';
    const legacy = `
      ${sessionOverview}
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
        <div class="overview-section-heading"><h2>最近动态</h2><button type="button" class="btn btn-accent btn-xs" data-view="board">查看全部 ${state.boardTotal ?? state.messages.length} 条日志</button></div>
        <p class="overview-footnote">最近 ${recent.length} 条公告，按发布时间倒序。点击查看全文。</p>
        <div class="overview-updates">${recent.length ? recent.map((msg) => `<button type="button" class="overview-update" data-open-seq="${escapeHtml(msg.seq)}"><span>${escapeHtml(messageSummary(msg))}</span><small>${escapeHtml(labelRole(inferSenderRole(msg)))} · @${escapeHtml(msg.sender)} · #${escapeHtml(msg.seq)} · ${escapeHtml(formatLocalTime(msg.created_at))}</small></button>`).join('') : '<p class="muted-caption">尚无协作动态。</p>'}</div>
      </section>
      </div>`;
    el.overviewContent.innerHTML = writeRisk + (isSwarmDashboard()
      ? renderSwarmOverview(run, recent, legacy)
      : legacy);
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


  async function loadOlderMessages() {
    const before = state.boardBeforeSeq;
    if (before === null || state.boardLoadingOlder) return;
    const version = state.contextVersion;
    const runId = state.selectedRunId;
    state.boardLoadingOlder = true;
    el.boardOlderBtn.disabled = true;
    try {
      const page = await apiRequest(`/api/runs/${encodeURIComponent(runId)}/messages?before_seq=${before}`);
      if (version !== state.contextVersion) return;
      checkMessagePage(page, runId, 'older', 0, before - 1);
      // The notice and filter controls can wrap; the feed's height delta is not a stable anchor.
      const top = el.boardFeed.getBoundingClientRect().top;
      const anchor = Array.from(el.boardFeed.querySelectorAll('article[data-seq]'))
        .find(row => row.getBoundingClientRect().bottom > top);
      const anchorTop = anchor?.getBoundingClientRect().top;
      const added = mergeBoardMessages(page.messages, runId);
      state.boardBeforeSeq = page.message_page.has_more ? page.message_page.first_seq : null;
      state.boardSnapshotHasTail = state.boardBeforeSeq !== null;
      renderChannelTabsOnly();
      renderMentionFilterOptions();
      renderBoardFeed({ preserveScroll: true });
      renderRelationshipTab();
      el.boardNotice.textContent = `已加载 ${added} 条更早消息${state.boardSnapshotHasTail ? '' : '，已到最早一条'}。`;
      if (anchor) {
        const row = el.boardFeed.querySelector(`article[data-seq="${anchor.dataset.seq}"]`);
        el.boardFeed.scrollTop += row.getBoundingClientRect().top - anchorTop;
      } else {
        el.boardFeed.scrollTop = 0;
      }
    } catch (err) {
      if (version === state.contextVersion) el.boardNotice.textContent = `历史加载失败：${err.message}`;
    } finally {
      if (version === state.contextVersion) {
        state.boardLoadingOlder = false;
        el.boardOlderBtn.disabled = false;
      }
    }
  }

  function renderHumanMessageStateBadge(msg) {
    if (!msg) return '';
    const msgType = String(msg.msg_type || '').toLowerCase();
    const sender = normalizeHandle(msg.sender || '').toLowerCase();
    if (msgType !== 'human' || sender !== 'human') return '';
    const entry = state.humanMessageStates?.[String(msg.seq)];
    if (!entry || typeof entry !== 'object' || !entry.state) return '';

    const st = String(entry.state);
    const target = entry.target ? normalizeHandle(entry.target) : '';
    const detail = String(entry.detail || '').trim();
    const error = String(entry.error || '').trim();
    const acked = Boolean(entry.acked);

    let label = '';
    let toneClass = 'tint-muted';
    let stateClass = '';
    let fallbackTooltip = '';

    switch (st) {
      case 'pending_relay':
        label = target ? `待转达 @${target}` : '待转达';
        toneClass = 'tint-warning';
        stateClass = 'is-pending-relay';
        fallbackTooltip = target
          ? `已进入转达队列，等待协调者下次轮询转达给 @${target}`
          : '已进入转达队列，等待协调者下次轮询转达';
        break;
      case 'pending_coordinator':
        label = '待协调者处理';
        toneClass = 'tint-warning';
        stateClass = 'is-pending-coordinator';
        fallbackTooltip = '等待协调者读取并统筹处理';
        break;
      case 'in_flight':
        label = target ? `转达中 @${target}` : '转达中';
        toneClass = 'tint-primary';
        stateClass = 'is-in-flight';
        fallbackTooltip = target
          ? `协调者正在向 @${target} 转达此消息`
          : '协调者正在转达此消息';
        break;
      case 'needs_reconciliation':
        label = '转达待核对';
        toneClass = 'tint-reconcile';
        stateClass = 'is-needs-reconciliation';
        fallbackTooltip = target
          ? `向 @${target} 转达的调用结果待核对或租约已过期`
          : '原生转达调用结果待核对或租约已过期';
        break;
      case 'delivered':
        label = target ? `已转达 @${target}` : '已转达';
        toneClass = 'tint-success';
        stateClass = 'is-delivered';
        fallbackTooltip = target
          ? `已确认转达给 @${target}`
          : '已确认转达给目标成员';
        break;
      case 'handled':
        label = '协调者已处理';
        toneClass = 'tint-handled';
        stateClass = 'is-handled';
        fallbackTooltip = '协调者已读取并完成处理';
        break;
      case 'failed':
        label = '转达失败';
        toneClass = 'tint-danger';
        stateClass = 'is-failed';
        fallbackTooltip = acked ? '转达失败（协调者已确认）' : '转达失败（待核对）';
        break;
      case 'unhandled_ended':
        label = '任务结束前未处理';
        toneClass = 'tint-muted';
        stateClass = 'is-unhandled-ended';
        fallbackTooltip = '任务结束前未产生协调者处理或转达记录';
        break;
      default:
        return '';
    }

    const tooltipParts = [];
    if (target && (st === 'failed' || st === 'needs_reconciliation')) {
      tooltipParts.push(`目标：@${target}`);
    }
    if (st === 'failed') {
      tooltipParts.push(acked ? '状态：已确认失败' : '状态：未确认失败');
    }
    if (detail) {
      tooltipParts.push(detail);
    }
    if (error && !detail.includes(error)) {
      tooltipParts.push(`原因：${error}`);
    }
    const tooltip = tooltipParts.join(' · ') || fallbackTooltip;
    const ackAttr = st === 'failed' ? ` data-acked="${acked ? 'true' : 'false'}"` : '';
    return `<span class="chip-tag human-state-badge ${toneClass} ${stateClass}" data-human-state="${escapeHtml(st)}"${ackAttr} title="${escapeHtml(tooltip)}">${escapeHtml(label)}</span>`;
  }

  function renderBoardFeed(opts = {}) {
    el.boardOlderBtn.classList.toggle('hidden', state.boardBeforeSeq === null);
    el.boardOlderBtn.disabled = state.boardLoadingOlder;
    const swarm = isSwarmDashboard();
    if (swarm) {
      if (el.boardShowWorkflowToggle) el.boardShowWorkflowToggle.checked = state.boardShowWorkflow;
      syncSwarmBoardFiltersUI();
    }
    const wasNearBottom = isFeedNearBottom();
    const scrollTop = el.boardFeed.scrollTop;
    const focused = swarm && el.boardFeed.contains(document.activeElement) ? document.activeElement : null;
    const sequence = focused?.closest('[data-seq]')?.getAttribute('data-seq');
    const jumpRef = focused?.getAttribute('data-jump-seq');
    const filtered = getFilteredMessages();
    const hiddenWorkflowCount = swarm && !state.boardShowWorkflow && state.activeChannel !== 'workflow'
      ? state.messages.filter(isWorkflowSystemMessage).length
      : 0;

    if (swarm || state.boardSnapshotHasTail || filtered.length !== state.messages.length) {
      const total = state.boardTotal === null ? '' : ` / 共 ${state.boardTotal} 条`;
      el.boardStatsSubtitle.textContent = `显示 ${filtered.length} / 已加载 ${state.messages.length} 条${total}` +
        (hiddenWorkflowCount ? `（已隐藏 ${hiddenWorkflowCount} 条系统日志）` : '') +
        (state.boardSnapshotHasTail ? ' · 另有未加载历史' : '');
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
          ? turns.map(renderTurn).join('') + renderMascotEmptyState('暂无消息，等待运行任务产生协作动态...', 'empty-board')
          : (hiddenWorkflowCount > 0 && hiddenWorkflowCount === state.messages.length
            ? renderMascotEmptyState('当前已加载消息均为 @workflow 系统日志，点击右上角筛选按钮可勾选「显示系统日志」。', 'empty-board')
            : renderMascotEmptyState(`${swarm ? '已加载消息中' : ''}没有匹配当前频道、@提及或关键词筛选条件的消息。`, 'empty-board'));
      if (focused) el.boardSearchInput.focus({ preventScroll: true });
      renderBoardNewCount();
      return;
    }

    let nextTurn = 0;
    const existing = el.boardFeed.childElementCount;
    const append = opts.appendCount > 0 && !turns.length && existing > 0 &&
      existing + opts.appendCount === filtered.length &&
      el.boardFeed.lastElementChild.dataset.seq === String(filtered[existing - 1].seq);
    const html = (append ? filtered.slice(existing) : filtered)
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
        const humanStateBadgeHtml = renderHumanMessageStateBadge(msg);

        if (swarm) {
          const fullText = bodyMd || msg.summary || '（正文为空）';
          const isLong = fullText.length > 220 || fullText.split('\n').length > 4;
          const highlighted = (senderHandle.toLowerCase() === 'coordinator' && mentions.length > 0) || expanded;
          return `${dividers}
            <article class="feed-row ag-msg-row ${rowClass} ${msgType === 'handoff' ? 'is-handoff' : ''} ${highlighted ? 'is-highlighted' : ''}" data-seq="${escapeHtml(msg.seq)}">
              ${renderSwarmAvatar(senderHandle, role, 'md')}
              <div class="ag-msg-main">
                <div class="ag-msg-head">
                  <div class="ag-msg-identity">
                    <span class="ag-msg-sender">@${escapeHtml(senderHandle)}</span>
                    <span class="ag-msg-role-tag">${escapeHtml(labelRole(role))}</span>
                    ${mentions.length > 0
                      ? `<span class="ag-msg-arrow" aria-hidden="true">→</span>
                         <span class="ag-msg-recipients">${mentions.map((m) => `@${escapeHtml(m)}`).join(' ')}</span>`
                      : ''}
                    ${senderModelHtml}
                    ${showChannelChip ? `<span class="chip-tag tint-muted ${channel !== 'human' ? 'mono' : ''}">${escapeHtml(labelChannel(channel))}</span>` : ''}
                    ${showTypeChip ? `<span class="chip-tag ${getMsgTypeTone(msgType)}">${escapeHtml(labelMsgType(msgType))}</span>` : ''}
                    ${humanStateBadgeHtml}
                  </div>
                  <span class="ag-msg-seq-time mono tabular" title="${escapeHtml(msg.created_at || '')}">#${escapeHtml(msg.seq)} · ${escapeHtml(formatShortBoardTime(msg.created_at))}</span>
                </div>
                <div class="ag-msg-body${isLong && !expanded ? ' is-clamped' : ''}" data-toggle-msg="${escapeHtml(msg.seq)}">
                  <div class="md-body">${renderMarkdown(fullText)}</div>
                </div>
                ${isLong ? `<button type="button" class="ag-msg-expand-btn" data-toggle-msg="${escapeHtml(msg.seq)}">${expanded ? '收起全文' : '展开全文'}</button>` : ''}
              </div>
            </article>
          `;
        }

        return `${dividers}
          <article class="feed-row ${rowClass}" data-seq="${escapeHtml(msg.seq)}">
            <div class="feed-row-head">
              <div class="feed-row-identity">
                ${renderSwarmAvatar(senderHandle, role, 'md')}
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
                  ${humanStateBadgeHtml}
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
    if (append) el.boardFeed.insertAdjacentHTML('beforeend', html);
    else el.boardFeed.innerHTML = html;

    if (swarm) {
      const row = sequence ? el.boardFeed.querySelector(`[data-seq="${CSS.escape(sequence)}"]`) : null;
      if (row) {
        if (focused === focused.closest('[data-seq]')) {
          row.setAttribute('tabindex', '-1');
          row.focus({ preventScroll: true });
        } else {
          const target = jumpRef ? row.querySelector(`[data-jump-seq="${CSS.escape(jumpRef)}"]`) : row.querySelector('summary, [data-toggle-msg]');
          (target || row).focus({ preventScroll: true });
        }
      } else if (focused) {
        el.boardSearchInput.focus({ preventScroll: true });
      }
      if (state.activeTab === 'board') {
        if (state.autoScroll && wasNearBottom && !focused && !opts.preserveScroll) scrollFeedToBottom();
        else el.boardFeed.scrollTop = scrollTop;
      }
      renderBoardNewCount();
    } else if (opts.preserveScroll) {
      el.boardFeed.scrollTop = scrollTop;
    } else if (state.autoScroll && (wasNearBottom || !opts.isLiveAppend)) {
      scrollFeedToBottom();
    } else if (opts.isLiveAppend && !wasNearBottom) {
      el.jumpLatestBtn.classList.remove('hidden');
    }
  }

  async function jumpToSeqRow(seq) {
    const request = ++state.boardJumpVersion;
    const target = Number(seq);
    if (!Number.isSafeInteger(target) || target < 1) {
      el.boardNotice.textContent = '请输入有效的正整数消息序号。';
      return;
    }
    const targetSeq = String(target);
    const swarm = isSwarmDashboard();
    let message = state.messages.find((item) => Number(item.seq) === target);
    switchTab('board');
    if (!message && state.boardConfirmedSeq !== null) {
      const runId = state.selectedRunId;
      try {
        const result = await apiRequest(`/api/runs/${encodeURIComponent(runId)}/messages?since_seq=${target - 1}&through_seq=${target}`);
        if (request !== state.boardJumpVersion) return;
        checkMessagePage(result, runId, 'newer', target - 1, target);
        message = result.messages[0];
        if (message) {
          // A point lookup cannot move the contiguous history or reconnect boundary.
          mergeBoardMessages(result.messages, runId);
          renderChannelTabsOnly();
          renderMentionFilterOptions();
          renderRelationshipTab();
        }
      } catch (err) {
        if (request === state.boardJumpVersion) el.boardNotice.textContent = `定位 #${targetSeq} 失败：${err.message}`;
        return;
      }
    }
    if (!message) {
      el.boardNotice.textContent = `当前运行中找不到 #${targetSeq}；不会打开其他运行的消息。`;
      return;
    }
    el.boardNotice.textContent = '';
    if (swarm && isWorkflowSystemMessage(message) && !state.boardShowWorkflow) {
      state.boardShowWorkflow = true;
      if (el.boardShowWorkflowToggle) el.boardShowWorkflowToggle.checked = true;
    }
    state.expandedMessages.add(targetSeq);
    renderBoardFeed({ preserveScroll: true });
    let row = el.boardFeed.querySelector(`[data-seq="${CSS.escape(targetSeq)}"]`);
    if (!row) {
      state.activeChannel = 'all';
      state.mentionFilter = '';
      state.searchQuery = '';
      el.mentionFilterSelect.value = '';
      el.boardSearchInput.value = '';
      renderChannelTabsOnly();
      renderBoardFeed({ preserveScroll: true });
      el.boardNotice.textContent = `已清除频道、@提及和关键词筛选，以定位 #${targetSeq}。`;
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

    const anchored = isSwarmDashboard();
    if (anchored && state.graphStep !== null && graphStepLimit() >= total) return;
    stopGraphReplay();
    state.graphPlaying = true;
    el.graphPlayIcon.classList.add('hidden');
    el.graphPauseIcon.classList.remove('hidden');
    el.graphPlayBtn.title = '暂停回放';
    el.graphPlayBtn.setAttribute('aria-label', '暂停回放');

    const renderFrame = () => {
      if (anchored && state.swarmGraphView === 'hive') renderRelationshipTab();
      else renderGraph();
    };

    if (anchored) {
      if (state.graphStep === null) state.graphStep = Number(state.messages[0].seq);
      if (graphStepLimit() >= total) {
        stopGraphReplay();
        renderFrame();
        return;
      }
    } else if (state.graphStep === null || state.graphStep >= total) {
      state.graphStep = 1;
    }
    renderFrame();

    const speed = Math.max(0.25, Number(state.graphPlaySpeed) || 1);
    const intervalMs = Math.max(120, Math.round(GRAPH_PLAY_INTERVAL_MS / speed));
    state.graphPlayTimer = setInterval(() => {
      if (anchored) {
        const next = state.messages[graphStepLimit()];
        if (next) state.graphStep = Number(next.seq);
        if (graphStepLimit() >= state.messages.length) stopGraphReplay();
        renderFrame();
        return;
      }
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
    }, intervalMs);
  }

  function graphStepLimit() {
    const total = state.messages.length;
    if (total === 0 || state.graphStep === null) return total;
    if (!isSwarmDashboard()) return Math.max(1, Math.min(total, state.graphStep));
    const next = state.messages.findIndex((m) => Number(m.seq) > state.graphStep);
    return next === -1 ? total : next;
  }

  function buildGraphModel(stepLimit) {
    const historical = isSwarmDashboard() && state.graphStep !== null;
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
    for (const w of historical ? [] : state.workers) {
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

    const skipIsolatedWorkflow = isSwarmDashboard() && !state.boardShowWorkflow;
    for (const m of slice) {
      const mentions = normalizeMentions(m);
      if (skipIsolatedWorkflow && isWorkflowSystemMessage(m) && mentions.length === 0) continue;
      const sender = normalizeHandle(m.sender || 'unknown');
      const role = historical ? String(m.sender_role || 'unknown').toLowerCase() : inferSenderRole(m);
      const sNode = ensureNode(sender, { role });
      if (sNode) {
        sNode.sentCount += 1;
        sNode.lastSeq = Math.max(sNode.lastSeq, Number(m.seq || 0));
      }
      for (const ment of mentions) {
        if (ment.toLowerCase() === 'all') continue;
        const rNode = ensureNode(ment);
        if (rNode) {
          rNode.recvCount += 1;
          rNode.lastSeq = Math.max(rNode.lastSeq, Number(m.seq || 0));
        }
      }
    }

    const rm = resolveRunModels(historical ? null : state.run);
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
    const broadcasts = [];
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
        broadcasts.push({sender, seq});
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

    if (state.graphShowHelpers && !historical) {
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

    if (state.graphHideInactive && !historical) {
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

    return { nodes, edges, slice, lastSliceMsg, broadcasts, historical };
  }

  function layoutGraphNodes(nodes) {
    // shortcut: larger sets retain the row layout until a radial view can group nodes without overlaps.
    if (isSwarmDashboard() && nodes.length <= 12) {
      const width = 780;
      const height = 400;
      const calcPillWidth = (node) => {
        const raw = node.isHelper ? subagentDisplayLabel(node.helper) : String(node.id || '');
        const clipped = raw.length > 16 ? raw.slice(0, 16) : raw;
        let units = 0;
        for (const ch of clipped) units += ch.charCodeAt(0) > 127 ? 1.65 : 1;
        return Math.max(114, Math.min(172, Math.round(units * 7.4 + 48)));
      };
      const ordered = [...nodes].sort((a, b) => Number(b.role === 'coordinator') - Number(a.role === 'coordinator'));
      const pos = new Map(ordered.map((node, index) => {
        const angle = index * 2 * Math.PI / ordered.length - Math.PI / 2;
        const w = calcPillWidth(node);
        const rawX = 390 + (ordered.length > 1 ? 286 * Math.cos(angle) : 0);
        const x = Math.max(w / 2 + 12, Math.min(width - w / 2 - 12, rawX));
        return [node.id, {
          x,
          y: 195 + (ordered.length > 1 ? 145 * Math.sin(angle) : 0),
          w,
          h: 38,
        }];
      }));
      return { pos, width, height };
    }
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

    const useCircularFallback = (topNodes.length === 0 && bottomNodes.length === 0 && helperNodes.length === 0) && nodes.length > 1 && (!isSwarmDashboard() || nodes.length <= 4);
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
        const perRow = isSwarmDashboard() ? 4 : Math.ceil(midNodes.length / 2);
        let y = 160;
        for (let i = 0; i < midNodes.length; i += perRow, y += 100) {
          placeRow(midNodes.slice(i, i + perRow), y);
        }
        placeRow(bottomNodes, y + 8);
        totalHeight = bottomNodes.length > 0 ? y + 70 : y - 20;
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
    if (node.stalled) return isSwarmDashboard() ? 'var(--warning-dot)' : 'var(--danger-dot)';
    if (node.role === 'coordinator' || node.role === 'human') return 'var(--primary)';
    if (node.role === 'verifier') return 'var(--success-dot)';
    if (node.status === 'working') return 'var(--warning-dot)';
    if (node.status === 'killed') return 'var(--danger-dot)';
    if (node.status === 'stopped') return 'var(--border-strong)';
    return 'var(--border-strong)';
  }

  function graphFocusedNode() {
    return isSwarmDashboard()
      ? state.graphSelectedNode || state.graphHoverNode
      : state.graphHoverNode || state.graphSelectedNode;
  }

  function graphSeqButton(seq, label, key) {
    return `<button type="button" class="btn btn-xs" data-graph-action="jump-seq" data-jump-key="${escapeHtml(key)}" data-seq="${escapeHtml(seq)}">${escapeHtml(label)} #${escapeHtml(seq)}</button>`;
  }

  function renderGraphDetail(model, stepLimit) {
    const focused = el.graphDetailBar.contains(document.activeElement) ? document.activeElement : null;
    const action = focused?.getAttribute('data-graph-action');
    const targetKey = {'jump-seq': 'data-jump-key', 'filter-board': 'data-node-id', 'inspect-worker': 'data-worker-id'}[action];
    const focusSelector = targetKey ? `[data-graph-action="${CSS.escape(action)}"][${targetKey}="${CSS.escape(focused.getAttribute(targetKey))}"]` : null;
    const restoreFocus = () => {
      if (!focused) return;
      const target = focusSelector ? el.graphDetailBar.querySelector(focusSelector) : null;
      (target || el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'graph')).focus();
    };
    const focusId = graphFocusedNode();
    const swarm = isSwarmDashboard();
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
        const nodeModelBadge = model.historical ? '' : renderModelBadge(node.model, node.reasoning_effort, {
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
        const related = swarm ? model.edges
          .filter((edge) => !edge.isSpawn && (edge.from === node.id || edge.to === node.id))
          .sort((a, b) => b.lastSeq - a.lastSeq)
          .slice(0, 4)
          .map((edge) => graphSeqButton(edge.lastSeq, `${edge.isBroadcast ? '@all 映射' : '直接 @'} · @${edge.from} → @${edge.to} ×${edge.count}`, JSON.stringify([edge.from, edge.to, edge.isBroadcast])))
          .join('') : '';
        const lastBroadcast = swarm ? model.broadcasts.findLast((m) => m.sender === node.id) : null;
        el.graphDetailBar.classList.remove('hidden');
        el.graphDetailBar.innerHTML = `
          <div class="graph-detail-main">
            <span class="graph-detail-avatar">${renderSwarmAvatar(node.id, node.role, 'xs', model.historical ? null : mascotStateOf(node.worker || node.id))}</span>
            <span class="mono" style="font-weight:600;">${escapeHtml(displayName)}</span>
            <span class="pill-badge tint-muted">${escapeHtml(roleLabel)}${escapeHtml(statusStr)}</span>
            ${nodeModelBadge}
            ${swarm ? '<span class="muted-caption">' + (model.historical ? '仅此时点已加载消息' : '身份、状态及派生为当前登记；连线不代表已读或通过') + '</span>' : ''}
            ${metaParts ? `<span class="muted-caption mono">${escapeHtml(metaParts)}</span>` : ''}
            ${node.isHelper ? '' : `<span class="muted-caption tabular">发出 ${node.sentCount} 条 · 被 @提及 ${node.recvCount} 次${escapeHtml(broadcastStr)}</span>`}
          </div>
          <div class="graph-detail-actions">
            ${related}
            ${lastBroadcast ? graphSeqButton(lastBroadcast.seq, '最近广播', 'node-broadcast') : ''}
            ${swarm && node.lastSeq && !related && !lastBroadcast ? graphSeqButton(node.lastSeq, '最近消息', 'node-message') : ''}
            ${node.isHelper ? '' : `<button type="button" class="btn btn-xs" data-graph-action="filter-board" data-node-id="${escapeHtml(node.id)}">在消息板筛选</button>`}
            ${
              node.worker && !node.isHelper
                ? `<button type="button" class="btn btn-xs btn-accent" data-graph-action="inspect-worker" data-worker-id="${escapeHtml(node.worker.id)}">打开工作区检查器</button>`
                : ''
            }
          </div>
        `;
        restoreFocus();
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
          ${swarm ? graphSeqButton(m.seq, '原消息', 'frame-message') : `<span class="pill-badge tint-primary mono tabular">#${escapeHtml(m.seq)}</span>`}
          <span class="graph-detail-avatar">${renderSwarmAvatar(senderName, inferSenderRole(m), 'xs', null)}</span>
          <span class="mono" style="font-weight:600;">@${escapeHtml(senderName)}</span>
          ${targetStr ? `<span class="mono" style="color:var(--link);">${escapeHtml(targetStr)}</span>` : ''}
          <span class="muted-caption">${escapeHtml(summary.slice(0, 90))}${summary.length > 90 ? '...' : ''}</span>
        </div>
        <div class="graph-detail-actions">
          ${swarm ? '<span class="muted-caption">直接 @、广播和派生不是已读或已答复</span>' : `<span class="muted-caption tabular">时间点 ${stepLimit} / ${state.messages.length}</span>`}
          ${swarm && model.broadcasts.length ? graphSeqButton(model.broadcasts.at(-1).seq, `已加载广播 ${model.broadcasts.length} 条 · 最近`, 'frame-broadcast') : ''}
        </div>
      `;
    } else {
      el.graphDetailBar.classList.add('hidden');
      el.graphDetailBar.innerHTML = '';
    }
    restoreFocus();
  }

  function syncGraphToolbar(stepLimit) {
    const total = state.messages.length;
    const swarm = isSwarmDashboard();

    el.graphSlider.min = total > 0 ? '1' : '0';
    el.graphSlider.max = String(total);
    el.graphSlider.value = String(stepLimit);
    el.graphSlider.disabled = total === 0;
    const scrubPct = total <= 1 ? (total === 1 ? 100 : 0) : Math.max(0, Math.min(100, Math.round(((stepLimit - 1) / (total - 1)) * 100)));
    el.graphSlider?.style?.setProperty?.('--scrub-pct', `${scrubPct}%`);
    el.graphPlayBtn.disabled = total === 0;

    if (swarm) {
      const live = state.graphStep === null;
      const missing = !live && Number(state.messages[stepLimit - 1]?.seq) !== state.graphStep;
      const duration = formatDurationChinese(state.messages);
      const positionLabel = live ? '最新 · 当前登记' : `正在看 #${state.graphStep}${missing ? '（原消息未加载）' : ''}`;
      if (live) {
        el.graphReadout.innerHTML = `<strong>${total} 条消息</strong>${duration ? ` ${escapeHtml(duration)}` : ''}`;
        el.graphReadout.title = `${positionLabel} / 已加载 ${total} 条`;
      } else {
        el.graphReadout.textContent = `${positionLabel} / 已加载 ${total} 条`;
        el.graphReadout.title = el.graphReadout.textContent;
      }
      el.graphSlider.setAttribute('aria-valuetext', positionLabel);
      el.graphPlayBtn.disabled = total === 0 || (!live && !state.graphPlaying && stepLimit >= total);
      el.graphHideInactiveToggle.disabled = !live;
      el.graphExpandAllToggle.checked = state.graphExpandAll;
      if (el.graphShowHelpersToggle) {
        el.graphShowHelpersToggle.disabled = !live;
        el.graphShowHelpersToggle.checked = state.graphShowHelpers;
      }
      if (el.graphLatestBtn) {
        el.graphLatestBtn.classList.toggle('is-historical', !live);
        const span = el.graphLatestBtn.querySelector?.('span:last-child');
        if (span) span.textContent = live ? '实时' : '回到实时';
      }
      const prevIndex = stepLimit - (missing ? 1 : 2);
      for (const [button, disabled] of [
        [el.graphFirstBtn, !total || (!live && !missing && stepLimit === 1)],
        [el.graphPrevBtn, prevIndex < 0],
        [el.graphNextBtn, live || stepLimit >= total],
        [el.graphLatestBtn, live],
      ]) {
        if (!button) continue;
        button.classList.remove('hidden');
        button.disabled = disabled;
      }
    } else {
      el.graphReadout.textContent = `${stepLimit} / ${total} 条消息`;
      el.graphSlider.removeAttribute('aria-valuetext');
      el.graphHideInactiveToggle.disabled = false;
      el.graphExpandAllToggle.checked = state.graphExpandAll;
      if (el.graphShowHelpersToggle) el.graphShowHelpersToggle.disabled = false;
      for (const button of [el.graphFirstBtn, el.graphPrevBtn, el.graphNextBtn, el.graphLatestBtn]) {
        button?.classList.add('hidden');
      }
    }
  }

  function renderGraph() {
    const focused = el.graphCanvasHost.contains(document.activeElement) ? document.activeElement : null;
    const focusedNode = focused?.closest('.graph-node');
    const focusedEdge = focusedNode ? null : focused?.closest('[data-edge-key]');
    const focusedId = focusedNode?.getAttribute('data-node-id');
    const stepLimit = graphStepLimit();
    const swarm = isSwarmDashboard();

    syncGraphToolbar(stepLimit);

    const model = buildGraphModel(stepLimit);
    if (model.nodes.length === 0) {
      el.graphCanvasHost.innerHTML = renderMascotEmptyState('暂无协作消息，收到 #seq 消息或注册成员后将实时生成拓扑图。');
      const detailHadFocus = el.graphDetailBar.contains(document.activeElement);
      el.graphDetailBar.classList.add('hidden');
      if (focusedNode || focusedEdge || detailHadFocus) el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'graph').focus();
      return;
    }

    const { pos, width, height } = layoutGraphNodes(model.nodes);
    const activeFocus = graphFocusedNode();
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

        const strokeColor = isLatest || isConnectedToFocus
          ? (swarm ? 'var(--link)' : 'var(--primary)')
          : (edge.isSpawn ? 'var(--cyan)' : (swarm ? 'var(--ag-edge-stroke)' : 'var(--text-muted)'));
        const markerId = isLatest || isConnectedToFocus ? 'url(#graphArrowActive)' : 'url(#graphArrow)';
        const strokeWidth = (1.35 + Math.min(2.6, (edge.count - 1) * 0.55)).toFixed(2);
        const opacity = dimmed ? '0.16' : (isConnectedToFocus || isLatest ? '0.96' : (edge.isBroadcast ? '0.52' : (edge.isSpawn ? '0.75' : '0.72')));
        const dash = edge.isSpawn ? 'stroke-dasharray="4 3"' : (edge.isBroadcast ? 'stroke-dasharray="4 4"' : '');
        const edgeLabel = edge.isSpawn ? '派生' : String(edge.count);
        const labelW = edge.isSpawn ? 32 : Math.max(20, edgeLabel.length * 7 + 10);
        const edgeKey = JSON.stringify([edge.from, edge.to, edge.isBroadcast, edge.isSpawn]);
        const edgeText = `@${edge.from} → @${edge.to}：${edge.isSpawn ? '宿主派生（当前登记）' : `${edge.isBroadcast ? '@all 当前可见名单映射' : '直接 @'} ${edge.count} 次；打开 #${edge.lastSeq}`}`;

        return `
          <g class="graph-edge" data-from="${escapeHtml(edge.from)}" data-to="${escapeHtml(edge.to)}" data-broadcast="${edge.isBroadcast ? '1' : '0'}" data-spawn="${edge.isSpawn ? '1' : '0'}" data-latest="${isLatest ? '1' : '0'}"${swarm ? ` data-edge-key="${escapeHtml(edgeKey)}" data-seq="${edge.isSpawn ? '' : edge.lastSeq}" role="button" tabindex="0" aria-label="${escapeHtml(edgeText)}"` : ''}>
            ${swarm ? `<title>${escapeHtml(edgeText)}</title>` : ''}
            <path d="${geom.d}" stroke="${strokeColor}" stroke-width="${strokeWidth}" ${dash} fill="none" marker-end="${markerId}" style="opacity:${opacity}"></path>
            ${swarm
              ? `<text x="${geom.lx}" y="${Number(geom.ly) + 3}" text-anchor="middle" font-size="10.5" font-weight="600" fill="${isConnectedToFocus ? 'var(--link)' : 'var(--text-muted)'}" stroke="var(--bg-canvas)" stroke-width="3" paint-order="stroke">${edgeLabel}</text>`
              : `<rect class="graph-edge-label-bg" x="${Number(geom.lx) - labelW / 2}" y="${Number(geom.ly) - 9}" width="${labelW}" height="17" rx="8"></rect>
                 <text x="${geom.lx}" y="${Number(geom.ly) + 3.5}" text-anchor="middle" font-size="10.5" font-weight="600" class="mono" fill="${isConnectedToFocus ? 'var(--link)' : 'var(--text-secondary)'}">${edgeLabel}</text>`}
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

    const avatarColors = ['#7c3aed', '#15803d', '#0369a1', '#c2410c', '#be185d', '#b45309'];
    const avatarBgs = ['#f3e8ff', '#dcfce7', '#e0f2fe', '#ffedd5', '#fce7f3', '#fef3c7'];

    const nodesSvg = model.nodes
      .map((node) => {
        const box = pos.get(node.id);
        if (!box) return '';
        const x = (box.x - box.w / 2).toFixed(1);
        const y = (box.y - box.h / 2).toFixed(1);
        const strokeColor = node.isHelper && !node.stalled ? 'var(--cyan)' : getGraphNodeStrokeColor(node);
        const isSelected = activeFocus === node.id;
        const dimmed = activeFocus && !connectedToFocus.has(node.id);
        const displayTitle = node.isHelper ? subagentDisplayLabel(node.helper) : (swarm ? node.id : `@${node.id}`);
        const truncatedTitle = displayTitle.length > 16
          ? (displayTitle.startsWith('/') ? `…${displayTitle.slice(-15)}` : `${displayTitle.slice(0, 15)}…`)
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
        const ariaLabel = modelLine ? `${node.isHelper ? displayTitle : '@' + node.id} ${subText} ${modelLine}` : `${node.isHelper ? displayTitle : '@' + node.id} ${subText}`;
        const titleTip = [
          node.isHelper ? displayTitle : `@${node.id}`,
          subText,
          modelLine ? `模型：${modelLine}` : '模型未观测',
          node.model_provider ? `Provider：${node.model_provider}` : '',
          node.codex_thread_id ? `线程：${node.codex_thread_id}` : '',
        ].filter(Boolean).join(' | ');
        const compact = swarm && model.nodes.length <= 12;

        const nodeState = model.historical ? null : mascotStateOf(node.worker || node.id);
        const nodeDotColor = nodeState === 'working'
          ? '#22c55e'
          : nodeState === 'stalled'
            ? '#f59e0b'
            : nodeState === 'waiting'
              ? '#60a5fa'
              : null;

        if (compact) {
          const isCoord = node.role === 'coordinator' || node.id === 'coordinator';
          const tone = swarmAvatarTone(node.id);
          const dotFill = isCoord ? '#18181b' : avatarBgs[tone];
          const dotInk = isCoord ? '#f59e0b' : avatarColors[tone];
          const initTxt = isCoord ? '★' : (String(node.id).replace(/[^a-zA-Z0-9\u4e00-\u9fa5]/g, '').slice(0, 1) || '?').toUpperCase();
          const pillStroke = isSelected ? 'var(--text-primary)' : (node.stalled ? 'var(--ag-amber)' : 'var(--border-strong)');
          const pillDash = isSelected ? '' : 'stroke-dasharray="3 3"';
          const modelY = box.y < height * 0.42 ? (box.y - box.h / 2 - 8) : (box.y + box.h / 2 + 13);
          const spriteSvg = mascotSvgImage(mascotVariant(node.id, node.role), 'head', (Number(x) + 7).toFixed(1), (box.y - 12).toFixed(1), 24, nodeState);
          const statusDotSvg = nodeDotColor
            ? `<circle cx="${(Number(x) + 29).toFixed(1)}" cy="${(box.y - 9).toFixed(1)}" r="3.5" fill="${nodeDotColor}" stroke="var(--bg-card)" stroke-width="1.4"></circle>`
            : '';
          const avatarSvg = spriteSvg
            ? `<g style="opacity:${dimmed ? '0.42' : '1'}">${spriteSvg}${statusDotSvg}</g>`
            : `<g style="opacity:${dimmed ? '0.42' : '1'}"><circle cx="${(Number(x) + 19).toFixed(1)}" cy="${box.y.toFixed(1)}" r="10" fill="${dotFill}"></circle><text x="${(Number(x) + 19).toFixed(1)}" y="${(box.y + 3.5).toFixed(1)}" text-anchor="middle" font-size="9.5" font-weight="700" fill="${dotInk}">${escapeHtml(initTxt)}</text>${statusDotSvg}</g>`;
          return `
            <g class="graph-node" data-node-id="${escapeHtml(node.id)}" data-default-stroke="${escapeHtml(pillStroke)}" tabindex="0" role="button" aria-label="${escapeHtml(ariaLabel)}" aria-pressed="${state.graphSelectedNode === node.id ? 'true' : 'false'}">
              <title>${escapeHtml(titleTip)}</title>
              <rect
                style="opacity:${dimmed ? '0.28' : '1'}"
                x="${x}"
                y="${y}"
                width="${box.w}"
                height="${box.h}"
                rx="19"
                fill="${isSelected ? 'var(--bg-subtle)' : 'var(--bg-card)'}"
                stroke="${pillStroke}"
                stroke-width="${isSelected ? '1.8' : '1.2'}"
                ${pillDash}
              ></rect>
              ${avatarSvg}
              <text x="${(Number(x) + 36).toFixed(1)}" y="${(box.y + 4).toFixed(1)}" text-anchor="start" font-size="12" font-weight="600" fill="var(--text-primary)">${escapeHtml(truncatedTitle)}</text>
              ${!model.historical && modelLine ? `<text x="${box.x.toFixed(1)}" y="${modelY.toFixed(1)}" text-anchor="middle" font-size="9.5" fill="var(--text-muted)" stroke="var(--bg-canvas)" stroke-width="3" paint-order="stroke" class="mono">${escapeHtml(truncModel)}</text>` : ''}
            </g>
          `;
        }

        const cardSpriteSvg = mascotSvgImage(mascotVariant(node.id, node.role), 'head', (Number(x) + 8).toFixed(1), (box.y - 12).toFixed(1), 24, nodeState);
        const cardDotSvg = cardSpriteSvg && nodeDotColor
          ? `<circle cx="${(Number(x) + 30).toFixed(1)}" cy="${(box.y - 9).toFixed(1)}" r="3.5" fill="${nodeDotColor}" stroke="var(--bg-card)" stroke-width="1.4"></circle>`
          : '';
        const textX = cardSpriteSvg ? (Number(x) + 38).toFixed(1) : box.x.toFixed(1);
        const textAnchor = cardSpriteSvg ? 'start' : 'middle';
        const cardTitle = cardSpriteSvg && truncatedTitle.length > 12 ? `${truncatedTitle.slice(0, 11)}…` : truncatedTitle;
        const cardSub = cardSpriteSvg ? truncateVisual(compactSubText, 18) : displaySubText;
        const cardModel = cardSpriteSvg && truncModel.length > 15 ? `${truncModel.slice(0, 14)}…` : truncModel;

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
            ${cardSpriteSvg ? `<g style="opacity:${dimmed ? '0.42' : '1'}">${cardSpriteSvg}${cardDotSvg}</g>` : ''}
            <text x="${textX}" y="${(box.y - 11).toFixed(1)}" text-anchor="${textAnchor}" font-size="11.5" font-weight="600" fill="var(--text-primary)" class="${node.id === 'coordinator' ? '' : 'mono'}">${escapeHtml(cardTitle)}</text>
            <text x="${textX}" y="${(box.y + 5).toFixed(1)}" text-anchor="${textAnchor}" font-size="10" fill="var(--text-muted)">${escapeHtml(cardSub)}</text>
            ${model.historical ? '' : `<text x="${textX}" y="${(box.y + 20).toFixed(1)}" text-anchor="${textAnchor}" font-size="9.5" fill="${modelLine ? 'var(--link)' : 'var(--text-muted)'}" class="mono">${escapeHtml(cardModel || '模型未观测')}</text>`}
          </g>
        `;
      })
      .join('');

    const mentionsLegend = swarm ? `
      <div class="ag-graph-legend">
        <span class="ag-legend-item">→ @提及，线宽 = 次数</span>
        <span class="ag-legend-item">⇢ 通过 @all</span>
        <span class="ag-legend-item"><span class="ag-legend-pill">虚线</span> 已发言但未提及他人</span>
        ${model.broadcasts.length ? `<span class="ag-legend-item"><span class="ag-legend-all-tag">@all ${model.broadcasts.length}</span> @all 消息，启用"展开 @all"时绘制</span>` : ''}
      </div>
    ` : '';

    el.graphCanvasHost.innerHTML = `
      <svg class="graph-svg" viewBox="0 0 ${width} ${height}" role="group" aria-label="成员消息协作拓扑图">
        <defs>
          <marker id="graphArrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="${swarm ? 'var(--ag-edge-stroke)' : 'var(--text-muted)'}"></path>
          </marker>
          <marker id="graphArrowActive" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="${swarm ? 'var(--link)' : 'var(--primary)'}"></path>
          </marker>
        </defs>
        <g>${edgesSvg}</g>
        <g>${nodesSvg}</g>
      </svg>
      ${mentionsLegend}
    `;

    renderGraphDetail(model, stepLimit);
    if (focusedNode || focusedEdge) {
      const selector = focusedNode
        ? `.graph-node[data-node-id="${CSS.escape(focusedId)}"]`
        : `[data-edge-key="${CSS.escape(focusedEdge.getAttribute('data-edge-key'))}"]`;
      const target = el.graphCanvasHost.querySelector(selector);
      if (target) target.focus();
      else el.tabButtons.find((btn) => btn.getAttribute('data-tab') === 'graph').focus();
    }
  }

  function applyGraphHighlightInPlace() {
    const svg = el.graphCanvasHost.querySelector('.graph-svg');
    if (!svg) return;
    const stepLimit = graphStepLimit();
    const model = buildGraphModel(stepLimit);
    const activeFocus = graphFocusedNode();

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
        const swarm = isSwarmDashboard();
        pathEl.setAttribute('stroke', active ? (swarm ? 'var(--link)' : 'var(--primary)') : (isSpawn ? 'var(--cyan)' : (swarm ? 'var(--ag-edge-stroke)' : 'var(--text-muted)')));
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

  function normalizeDiffPath(rawPath) {
    let p = String(rawPath || '').trim();
    if (!p) return '';
    const tabIdx = p.indexOf('\t');
    if (tabIdx >= 0) p = p.slice(0, tabIdx).trim();
    if (p.length >= 2 && p.startsWith('"') && p.endsWith('"')) {
      p = p.slice(1, -1).replace(/\\"/g, '"').replace(/\\\\/g, '\\');
    }
    p = p.replace(/\\/g, '/');
    if (p === '/dev/null' || p === 'dev/null') return '';
    if (p.startsWith('a/') || p.startsWith('b/')) p = p.slice(2);
    if (p.startsWith('./')) p = p.slice(2);
    return p;
  }

  function parseGitDiffHeaderPath(line) {
    const rest = String(line || '').slice('diff --git '.length).trim();
    const quoted = rest.match(/^"a\/(.+?)"\s+"b\/(.+?)"$/);
    if (quoted) return normalizeDiffPath(quoted[2] || quoted[1]);
    const bIdx = rest.lastIndexOf(' b/');
    if (bIdx > 0) return normalizeDiffPath(rest.slice(bIdx + 1));
    const parts = rest.split(/\s+/);
    return normalizeDiffPath(parts[parts.length - 1] || parts[0] || '');
  }

  function parseUnifiedDiffFiles(diffText, statusFiles = []) {
    const text = String(diffText || '').replace(/\r\n?/g, '\n');
    if (!text.trim()) return [];
    const lines = text.split('\n');
    const statusByPath = new Map();
    for (const entry of Array.isArray(statusFiles) ? statusFiles : []) {
      const entryCode = String(entry.code || entry.status || '').trim();
      const full = normalizeDiffPath(entry.path);
      if (full && entryCode) statusByPath.set(full, entryCode);
      if (String(entry.path || '').includes(' -> ')) {
        const after = normalizeDiffPath(String(entry.path).split(' -> ').pop());
        if (after) statusByPath.set(after, entryCode || 'R');
      }
    }

    const sections = [];
    let current = null;
    let oldRem = 0;
    let newRem = 0;

    const pushCurrent = () => {
      if (!current) return;
      while (current.lines.length > 0 && current.lines[current.lines.length - 1] === '') {
        current.lines.pop();
      }
      if (current.lines.length === 0) return;
      const path = current.path || current.oldPath || `文件 #${sections.length + 1}`;
      const normPath = normalizeDiffPath(path) || path;
      const code = statusByPath.get(normPath) || current.inferredCode || 'M';
      sections.push({
        index: sections.length,
        path,
        normPath,
        code,
        added: current.added,
        deleted: current.deleted,
        lines: current.lines,
      });
    };

    const startSection = (path, hasGitHeader) => {
      pushCurrent();
      current = {
        path: path || '',
        oldPath: '',
        inferredCode: '',
        hasGitHeader: Boolean(hasGitHeader),
        seenHeaderPair: false,
        added: 0,
        deleted: 0,
        lines: [],
      };
      oldRem = 0;
      newRem = 0;
    };

    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i];
      if (line.startsWith('diff --git ')) {
        startSection(parseGitDiffHeaderPath(line), true);
        current.lines.push(line);
        continue;
      }

      const inHunk = oldRem > 0 || newRem > 0;
      if (!inHunk && line.startsWith('--- ') && i + 1 < lines.length && lines[i + 1].startsWith('+++ ')) {
        const oldP = normalizeDiffPath(line.slice(4));
        const newP = normalizeDiffPath(lines[i + 1].slice(4));
        const nextPath = newP || oldP;
        if (!current || !current.hasGitHeader || current.seenHeaderPair) {
          startSection(nextPath, false);
        }
        current.seenHeaderPair = true;
        if (oldP) current.oldPath = oldP;
        if (nextPath) current.path = nextPath;
        if (!oldP && newP) current.inferredCode = 'A';
        else if (oldP && !newP) current.inferredCode = 'D';
        current.lines.push(line);
        current.lines.push(lines[i + 1]);
        i += 1;
        continue;
      }

      if (!current) {
        if (!line.trim()) continue;
        const fallbackPath = Array.isArray(statusFiles) && statusFiles.length === 1
          ? (normalizeDiffPath(statusFiles[0].path) || statusFiles[0].path)
          : '全部变更';
        startSection(fallbackPath, false);
      }

      current.lines.push(line);
      if (line.startsWith('rename to ')) {
        const renamed = normalizeDiffPath(line.slice('rename to '.length));
        if (renamed) current.path = renamed;
        current.inferredCode = 'R';
      } else if (line.startsWith('new file mode')) {
        current.inferredCode = 'A';
      } else if (line.startsWith('deleted file mode')) {
        current.inferredCode = 'D';
      } else if (line.startsWith('@@')) {
        const hm = line.match(/^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@/);
        if (hm) {
          oldRem = hm[2] !== undefined ? Number(hm[2]) : 1;
          newRem = hm[4] !== undefined ? Number(hm[4]) : 1;
        }
      } else if (inHunk) {
        if (line.startsWith('+')) {
          current.added += 1;
          newRem = Math.max(0, newRem - 1);
        } else if (line.startsWith('-')) {
          current.deleted += 1;
          oldRem = Math.max(0, oldRem - 1);
        } else if (line.startsWith(' ')) {
          oldRem = Math.max(0, oldRem - 1);
          newRem = Math.max(0, newRem - 1);
        } else if (!line.startsWith('\\')) {
          oldRem = 0;
          newRem = 0;
        }
      } else if (line.startsWith('+') && !line.startsWith('+++')) {
        current.added += 1;
      } else if (line.startsWith('-') && !line.startsWith('---')) {
        current.deleted += 1;
      }
    }

    pushCurrent();
    return sections;
  }

  function renderDiffLinesHtml(lines) {
    return lines.map((line, idx) => {
      let cls = 'diff-line-ctx';
      if (
        line.startsWith('diff --git ') ||
        line.startsWith('index ') ||
        line.startsWith('--- ') ||
        line.startsWith('+++ ') ||
        line.startsWith('new file mode') ||
        line.startsWith('deleted file mode') ||
        line.startsWith('rename from ') ||
        line.startsWith('rename to ') ||
        line.startsWith('similarity index ')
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
    }).join('');
  }

  function renderUnifiedDiff(diffText, opts = {}) {
    const text = String(diffText || '');
    if (!text.trim()) {
      return `<div class="empty-state">${escapeHtml(opts.emptyText || '暂无未提交或未合入的代码变更。')}</div>`;
    }

    const sections = parseUnifiedDiffFiles(text, opts.statusFiles || []);
    if (sections.length === 0) {
      return `<div class="empty-state">${escapeHtml(opts.emptyText || '暂无未提交或未合入的代码变更。')}</div>`;
    }

    const openMap = opts.openMap instanceof Map ? opts.openMap : null;
    const defaultAllOpen = sections.length <= 3;

    const blocks = sections.map((sec, idx) => {
      const fileKey = sec.normPath || String(idx);
      const isOpen = openMap && openMap.has(fileKey)
        ? Boolean(openMap.get(fileKey))
        : (defaultAllOpen || idx === 0);
      const code = sec.code || 'M';
      const codeCls = code === '??' ? 'git-code-untracked' : `git-code-${escapeHtml(code[0])}`;
      return `
        <details class="diff-file-block" data-diff-file="${escapeHtml(sec.normPath)}" data-diff-index="${idx}" ${isOpen ? 'open' : ''}>
          <summary class="diff-file-summary">
            <span class="diff-file-summary-left">
              <span class="diff-file-chevron" aria-hidden="true"></span>
              <span class="git-code ${codeCls}">${escapeHtml(code)}</span>
              <span class="diff-file-path mono" title="${escapeHtml(sec.path)}">${escapeHtml(sec.path)}</span>
            </span>
            <span class="diff-file-stats mono tabular">
              <span class="diff-stat-add">+${sec.added}</span>
              <span class="diff-stat-del">-${sec.deleted}</span>
            </span>
          </summary>
          <div class="diff-container ${state.diffWrap ? 'diff-wrap' : ''}">${renderDiffLinesHtml(sec.lines)}</div>
        </details>
      `;
    });

    return `<div class="diff-files-list" data-diff-file-count="${sections.length}">${blocks.join('')}</div>`;
  }

  function renderMergePreviewBanner(preview) {
    if (!preview) return '';
    const p = preview.preview || preview.result || preview;
    const hasConflicts = Boolean(p.has_conflicts || (Array.isArray(p.conflict_files) && p.conflict_files.length > 0));
    const conflictFiles = Array.isArray(p.conflict_files) ? p.conflict_files : [];
    const roViolations = Array.isArray(p.readonly_violations) ? p.readonly_violations : [];
    const dirtyMain = Boolean(p.dirty_main_repo);
    const blockedNoConflict = !hasConflicts && (p.can_merge === false || dirtyMain || roViolations.length > 0);
    const filesChanged = Array.isArray(p.files_changed) ? p.files_changed : [];
    const defaultSummary = hasConflicts
      ? '干跑合并预检发现文件冲突，请先人工核对。'
      : blockedNoConflict
        ? (dirtyMain
            ? '工作区与目标分支无文件冲突，但主仓存在未提交脏改动，暂不可直接合入。'
            : roViolations.length > 0
              ? '发现修改了任务包锁定的只读保护路径（shared_readonly_paths），暂不可合入。'
              : '无文件冲突，但当前前置门禁未满足，暂不可合入。')
        : '干跑合并预检通过，无冲突。';
    const summary = p.summary || defaultSummary;
    const bannerClass = hasConflicts ? 'banner-danger' : blockedNoConflict ? 'banner-warning' : 'banner-success';
    const badgeTone = hasConflicts ? 'tint-danger' : blockedNoConflict ? 'tint-warning' : 'tint-success';
    const badgeLabel = hasConflicts
      ? `${conflictFiles.length} 个冲突`
      : blockedNoConflict
        ? '无文件冲突 · 暂不可合入'
        : '可合入';
    const titleLabel = hasConflicts
      ? '合并冲突预检：发现冲突'
      : blockedNoConflict
        ? '合并冲突预检：无文件冲突'
        : '合并冲突预检：无冲突';

    return `
      <div class="banner ${bannerClass}">
        <div class="banner-header">
          <span>${titleLabel}</span>
          <span class="pill-badge ${badgeTone} tabular">${badgeLabel}</span>
        </div>
        <div>${escapeHtml(summary)}</div>
        ${
          conflictFiles.length > 0
            ? `<div class="ownership-paths">${conflictFiles.map((f) => `<span class="path-chip">${escapeHtml(f)}</span>`).join('')}</div>`
            : ''
        }
        ${
          roViolations.length > 0
            ? `<div class="ownership-paths">${roViolations.map((f) => `<span class="path-chip">${escapeHtml(typeof f === 'object' ? (f.path || JSON.stringify(f)) : f)}</span>`).join('')}</div>`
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
    const requests = (state.controlRequests || [])
      .filter((item) => String(item.worker_id) === String(worker?.id));
    if (requests.length === 0) return '';

    const toMs = (raw) => {
      if (raw === null || raw === undefined || raw === '') return null;
      if (typeof raw === 'number' && Number.isFinite(raw)) return raw < 1e12 ? raw * 1000 : raw;
      const str = String(raw).trim();
      if (!str) return null;
      if (/^\d+(\.\d+)?$/.test(str)) {
        const n = Number(str);
        return n < 1e12 ? n * 1000 : n;
      }
      const parsed = Date.parse(str);
      return Number.isNaN(parsed) ? null : parsed;
    };
    const fmtClock = (raw) => {
      const ms = toMs(raw);
      if (ms === null) return '';
      const d = new Date(ms);
      const p = (v) => String(v).padStart(2, '0');
      return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
    };

    const ordered = [...requests].sort((a, b) => {
      const aPending = a.status === 'pending' ? 0 : 1;
      const bPending = b.status === 'pending' ? 0 : 1;
      if (aPending !== bPending) return aPending - bPending;
      return (toMs(b.resolved_at ?? b.created_at) ?? 0) - (toMs(a.resolved_at ?? a.created_at) ?? 0);
    });

    const cards = ordered.map((item) => {
      const isStop = item.requested_status === 'stopped';
      const actionLabel = isStop ? '请求暂停' : '请求结束任务';
      const actionVerb = isStop ? '暂停' : '结束任务';
      if (item.status === 'pending') {
        const createdMs = toMs(item.created_at);
        const elapsed = createdMs !== null ? Math.max(0, Math.floor((Date.now() - createdMs) / 1000)) : 0;
        const recovery = isStop
          ? '工作区文件保留；暂停生效后需在 Codex 终端指示恢复或重派'
          : '工作区文件保留；结束任务生效后需在 Codex 终端指示恢复或重派';
        return `<div class="control-status-bar is-pending" role="status" data-control-status="pending" data-control-id="${escapeHtml(item.id || '')}">
          <div class="control-status-main">
            <span class="control-status-dot" aria-hidden="true"></span>
            <span>已提交${escapeHtml(actionVerb)}请求 · 等待协调者下一次轮询执行原生中断（通常 ≤30 秒，已等待 <strong class="control-wait-elapsed mono tabular" data-control-created="${escapeHtml(item.created_at ?? '')}">${elapsed}s</strong>）</span>
          </div>
          <div class="control-status-recovery">${escapeHtml(recovery)}</div>
        </div>`;
      }
      const timeStr = fmtClock(item.resolved_at ?? item.created_at);
      if (item.status === 'failed') {
        return `<div class="control-receipt is-failed" role="alert" data-control-status="failed" data-control-id="${escapeHtml(item.id || '')}">
          <div class="control-receipt-row">
            <span class="pill-badge tint-danger">执行失败</span>
            <span class="control-receipt-action">${escapeHtml(actionLabel)}</span>
            ${timeStr ? `<span class="control-receipt-time mono tabular">${escapeHtml(timeStr)}</span>` : ''}
          </div>
          ${item.result ? `<div class="control-receipt-detail">${escapeHtml(item.result)}</div>` : ''}
          <div class="control-receipt-hint">请在 Codex 终端核对原生子代理状态，确认是否仍需人工干预。</div>
        </div>`;
      }
      return `<div class="control-receipt is-applied" data-control-status="applied" data-control-id="${escapeHtml(item.id || '')}">
        <div class="control-receipt-row">
          <span class="pill-badge tint-success">已执行</span>
          <span class="control-receipt-action">${escapeHtml(actionLabel)}</span>
          ${item.result ? `<span class="control-receipt-inline-detail" title="${escapeHtml(item.result)}">${escapeHtml(item.result)}</span>` : ''}
          ${timeStr ? `<span class="control-receipt-time mono tabular">${escapeHtml(timeStr)}</span>` : ''}
        </div>
      </div>`;
    });

    return `<div class="inspector-control-receipts" data-inspector-region="control-status">${cards.join('')}</div>`;
  }

  function canControlWorker(worker) {
    if (!worker || worker._synthetic) return false;
    const workerStatus = String(worker.status || '').toLowerCase();
    return state.run?.status === 'active' &&
      Boolean(worker.agent_id) &&
      ['working', 'waiting'].includes(workerStatus);
  }

  function renderWorkerControlSection(worker) {
    if (!canControlWorker(worker)) return '';
    const hasPending = state.controlRequests.some(
      (item) => String(item.worker_id) === String(worker.id) && item.status === 'pending'
    );
    const controlDisabled = state.actionBusy || hasPending;
    const detailKey = `${worker.id}:controls`;
    const isOpen = state.inspectorDetailsOpen.has(detailKey);
    return `
      <details class="inspector-details inspector-control-details" data-inspector-detail="${escapeHtml(detailKey)}" data-inspector-region="worker-controls" ${isOpen ? 'open' : ''}>
        <summary class="inspector-details-summary">
          <span class="inspector-details-summary-left">
            <span class="diff-file-chevron" aria-hidden="true"></span>
            <span class="inspector-details-title">成员控制（紧急干预）</span>
          </span>
          <span class="pill-badge ${hasPending ? 'tint-warning' : 'tint-muted'}">${hasPending ? '等待回执' : '暂停 / 结束'}</span>
        </summary>
        <div class="inspector-details-body">
          <div class="actions-grid">
            <button type="button" class="btn btn-warning" data-action="status-stopped" data-worker-id="${escapeHtml(worker.id)}" ${controlDisabled ? 'disabled' : ''}>
              请求暂停
            </button>
            <button type="button" class="btn btn-danger-outline" data-action="status-killed" data-worker-id="${escapeHtml(worker.id)}" ${controlDisabled ? 'disabled' : ''}>
              请求结束任务
            </button>
          </div>
          <div class="actions-note">
            通过协调者下一次轮询执行原生中断，不终止操作系统进程；工作区文件保留。暂停生效后需在 Codex 终端指示恢复或重派。
          </div>
        </div>
      </details>
    `;
  }

  // 已结束任务的残留成员：无协调者可回执控制请求，只能由人工核实后把登记改为已停止。
  function renderLeftoverControl(worker) {
    if (worker?._synthetic || !needsEndedStopConfirm(worker)) return '';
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

  function resolveInspectedContext() {
    if (state.selectedWorkspaceId) {
      const wsId = String(state.selectedWorkspaceId);
      const ws = state.workspaces.find((item) => String(item.id) === wsId) || {
        id: wsId,
        mode: 'git_clone',
        status: 'cleaned',
        branch_name: 'bakeoff-runner-up',
      };
      const matchedWorker = state.workers.find(
        (w) => String(w.workspace_id || '') === wsId || (ws.worker_id && String(w.id) === String(ws.worker_id))
      );
      const worker = matchedWorker || {
        id: ws.worker_id || `ws:${wsId}`,
        name: ws.worker_name || ws.owner || 'bakeoff-candidate',
        role: 'coder',
        status: 'stopped',
        workspace_id: wsId,
        current_task: 'Bake-off 落选候选归档快照',
        _synthetic: true,
      };
      return { worker, ws };
    }
    const worker = state.workers.find((w) => String(w.id) === String(state.selectedWorkerId)) || null;
    const ws = worker ? getWorkerWorkspace(worker) : null;
    return { worker, ws };
  }

  function renderInspector() {
    const focused = el.inspectorDrawer.contains(document.activeElement) ? document.activeElement : null;
    const focusedId = focused?.getAttribute('id');
    const focusedAction = focused?.getAttribute('data-action');
    const focusedSelector = focusedId ? `#${CSS.escape(focusedId)}` : focusedAction ? `[data-action="${CSS.escape(focusedAction)}"]` : null;
    const { worker, ws } = resolveInspectedContext();
    if (!worker) {
      el.inspectorTitle.textContent = '工作区检查器';
      el.inspectorSubtitle.textContent = '请选择成员以检查工作区';
      el.refreshDiffBtn.classList.add('hidden');
      el.inspectorBody.innerHTML = renderMascotEmptyState(
        '在“成员”页签点击任意成员行，即可在右侧检查其变更文件、分文件代码差异与工作区操作。'
      );
      restoreInspectorFocus(focusedSelector);
      return;
    }

    const workerStatus = String(worker.status || 'waiting').toLowerCase();
    const workerHandle = `@${normalizeHandle(worker.name)}`;
    const roleLabel = labelRole(worker.role);
    const statusPill = isLeftoverWorker(worker)
      ? renderMemberStatusPill(workerStatus, false)
      : `<span class="pill-badge ${getWorkerStatusTone(workerStatus, isWorkerStalled(worker))}">${escapeHtml(labelWorkerStatus(workerStatus))}</span>`;

    el.inspectorTitle.innerHTML = `工作区检查器 · <span class="mono">${escapeHtml(workerHandle)}</span>`;

    const leftoverHtml = renderLeftoverControl(worker);
    const controlStatusHtml = renderWorkerControl(worker);
    const controlPanelHtml = renderWorkerControlSection(worker);

    const inspectorAvatarHtml = `<span class="inspector-summary-avatar">${renderSwarmAvatar(worker.name, worker.role, 'sm', mascotStateOf(worker))}</span>`;

    if (!ws) {
      el.inspectorSubtitle.textContent = `${roleLabel} · 未绑定工作区`;
      el.refreshDiffBtn.classList.add('hidden');
      const unboundAlerts = [leftoverHtml, controlStatusHtml].filter(Boolean).join('');
      el.inspectorBody.innerHTML = `
        ${unboundAlerts ? `<div class="inspector-alerts-stack" data-inspector-region="alerts">${unboundAlerts}</div>` : ''}
        <div class="inspector-section inspector-unbound-overview" data-inspector-region="unbound-overview">
          <div class="inspector-kv-list">
            <div class="kv-key">成员名称</div>
            <div class="kv-val mono">${inspectorAvatarHtml}${escapeHtml(workerHandle)} ${statusPill}</div>
            <div class="kv-key">成员职责</div>
            <div class="kv-val">${escapeHtml(roleLabel)}</div>
            <div class="kv-key">当前任务</div>
            <div class="kv-val">${escapeHtml(worker.current_task || '—')}</div>
            ${worker.agent_id ? `<div class="kv-key">原生绑定</div><div class="kv-val mono">${escapeHtml(worker.agent_id)}</div>` : ''}
            ${renderInspectorModelRows(worker)}
          </div>
        </div>
        ${renderInspectorSubagentsSection(worker)}
        ${controlPanelHtml}
      `;
      restoreInspectorFocus(focusedSelector);
      return;
    }

    const portText = ws.assigned_port ? ` · 端口 ${ws.assigned_port}` : '';
    el.inspectorSubtitle.textContent = `${ws.branch_name || '目录快照'}${portText}`;

    const diffPayload = state.diffByWorkspace.get(ws.id);
    const isLoadingDiff = state.diffRequests.has(ws.id);
    const diffError = state.diffErrors.get(ws.id);
    const statusFiles = extractStatusFiles(diffPayload || ws);
    const totalFilesCount = typeof diffPayload?.total_files === 'number' ? diffPayload.total_files : statusFiles.length;
    const diffText = extractDiffText(diffPayload);
    const parsedSections = diffText.trim() ? parseUnifiedDiffFiles(diffText, statusFiles) : [];
    const hasAuthoritativeStats =
      typeof diffPayload?.added_lines === 'number' &&
      Number.isFinite(diffPayload.added_lines) &&
      typeof diffPayload?.deleted_lines === 'number' &&
      Number.isFinite(diffPayload.deleted_lines);
    const diffStats = hasAuthoritativeStats
      ? { added: diffPayload.added_lines, deleted: diffPayload.deleted_lines }
      : summarizeDiffLines(diffText);
    const aheadCommitsRaw = diffPayload?.commits_ahead ?? diffPayload?.ahead_commits ?? ws.commits_ahead ?? null;
    const aheadCommits = aheadCommitsRaw !== null && aheadCommitsRaw !== undefined ? Number(aheadCommitsRaw) : null;
    const wsStatus = String(ws.status || 'active').toLowerCase();
    const wsMode = String(ws.mode || 'git_clone').toLowerCase();
    const isCleaned = wsStatus === 'cleaned';
    const isArchived = Boolean(diffPayload?.archived);
    const isArchiveMissing = Boolean(diffPayload?.archive_missing);
    const isTruncated = Boolean(diffPayload?.truncated);
    const fileStatusesTruncated = Boolean(diffPayload?.file_statuses_truncated);
    const dirAvailable = !isCleaned && !isArchived && !isArchiveMissing;
    const showCleanupBtn = wsStatus === 'merged' && !isCleaned;
    const preview = state.mergePreviewByWorkspace.get(ws.id);
    const banner = state.inspectorBannerByWorkspace.get(ws.id);

    el.refreshDiffBtn.classList.toggle('hidden', !dirAvailable);

    const bannerHtml = banner
      ? `<div class="banner banner-${escapeHtml(banner.variant || 'danger')}">
           <div class="banner-header">
             <span>${escapeHtml(banner.title)}</span>
             <button type="button" class="btn btn-ghost btn-xs" data-action="dismiss-banner" data-workspace-id="${escapeHtml(ws.id)}">关闭</button>
           </div>
           <div>${escapeHtml(banner.message)}</div>
         </div>`
      : '';
    const previewHtml = renderMergePreviewBanner(preview);
    const block0Parts = [leftoverHtml, controlStatusHtml, bannerHtml, previewHtml].filter(Boolean);
    const block0Html = block0Parts.length > 0
      ? `<div class="inspector-alerts-stack" data-inspector-region="alerts">${block0Parts.join('')}</div>`
      : '';

    const summaryStatsParts = [];
    if (isLoadingDiff && !diffPayload) {
      summaryStatsParts.push('<span class="muted-caption">正在加载变更统计…</span>');
    } else if (isArchiveMissing) {
      summaryStatsParts.push('<span class="muted-caption">未保留历史差异归档</span>');
    } else if (diffPayload) {
      summaryStatsParts.push(`<span class="inspector-stat-chip mono tabular">${escapeHtml(String(totalFilesCount))} 个文件</span>`);
      if (diffStats.added > 0 || diffStats.deleted > 0 || diffText.trim()) {
        summaryStatsParts.push(`<span class="inspector-stat-chip mono tabular"><span class="diff-stat-add">+${diffStats.added}</span> / <span class="diff-stat-del">-${diffStats.deleted}</span></span>`);
      }
      if (aheadCommits !== null && Number.isFinite(aheadCommits) && aheadCommits > 0) {
        summaryStatsParts.push(`<span class="inspector-stat-chip tint-cyan mono tabular">领先 ${escapeHtml(String(aheadCommits))} 个提交</span>`);
      }
      if (isArchived) {
        const archSrc = String(diffPayload.archive_source || diffPayload.source || '').toLowerCase();
        if (archSrc === 'bakeoff_runner_up') {
          summaryStatsParts.push('<span class="pill-badge tint-boost">落选方案归档</span>');
        } else {
          summaryStatsParts.push('<span class="pill-badge tint-muted">归档快照</span>');
        }
      }
    } else if (diffError) {
      summaryStatsParts.push('<span class="muted-caption">变更检查失败</span>');
    } else {
      summaryStatsParts.push('<span class="muted-caption">尚未检查变更</span>');
    }

    const quickActionBtns = [];
    if (dirAvailable) {
      quickActionBtns.push(`
        <button type="button" class="btn btn-secondary btn-xs" data-action="open-explorer" data-workspace-id="${escapeHtml(ws.id)}" ${state.actionBusy ? 'disabled' : ''}>
          打开本地目录
        </button>
        <button type="button" class="btn btn-accent btn-xs" data-action="merge-preview" data-workspace-id="${escapeHtml(ws.id)}" ${state.actionBusy ? 'disabled' : ''}>
          合并冲突预检
        </button>
        ${ws.path ? `<button type="button" class="btn btn-ghost btn-xs" data-action="copy-path" data-path="${escapeHtml(ws.path)}">复制路径</button>` : ''}
        <button type="button" class="btn btn-ghost btn-xs" data-action="reload-diff" data-workspace-id="${escapeHtml(ws.id)}" ${state.actionBusy ? 'disabled' : ''}>
          刷新 Diff
        </button>
      `);
    }
    if (showCleanupBtn) {
      quickActionBtns.push(`
        <button type="button" class="btn btn-success-outline btn-xs" data-action="cleanup-workspace" data-workspace-id="${escapeHtml(ws.id)}" ${state.actionBusy ? 'disabled' : ''} title="受服务端安全守卫保护：仅在工作区状态为已合入且目录干净时允许清理">
          清理已合入工作区
        </button>
      `);
    }

    const block1Html = `
      <div class="inspector-section inspector-summary-card" data-inspector-region="summary">
        <div class="inspector-summary-line">
          ${inspectorAvatarHtml}
          <span class="inspector-summary-handle mono">${escapeHtml(workerHandle)}</span>
          ${statusPill}
          <span class="pill-badge tint-primary">${escapeHtml(labelWsMode(wsMode))}</span>
          <span class="pill-badge ${getWsStatusTone(wsStatus)}">${escapeHtml(labelWsStatus(wsStatus))}</span>
        </div>
        <div class="inspector-summary-stats">${summaryStatsParts.join('')}</div>
        ${quickActionBtns.length > 0 ? `<div class="inspector-quick-actions" role="group" aria-label="工作区快捷操作">${quickActionBtns.join('')}</div>` : ''}
      </div>
    `;

    let block2Html = '';
    if (diffPayload && isArchiveMissing) {
      block2Html = `
        <div class="inspector-changes-stack" data-inspector-region="changes">
          <div class="inspector-section inspector-archive-missing-card" data-archive-missing="true">
            <div class="inspector-section-head">
              <span class="inspector-section-title">代码变更与差异归档</span>
              <span class="pill-badge tint-muted">无历史归档</span>
            </div>
            <div class="empty-state inspector-archive-missing">该工作区在历史版本中已清理，未保留差异归档。</div>
          </div>
        </div>
      `;
    } else {
      let filesBodyHtml = '';
      if (isLoadingDiff && !diffPayload) {
        filesBodyHtml = '<div class="empty-state">正在加载工作区文件状态...</div>';
      } else if (!diffPayload) {
        filesBodyHtml = `<div class="empty-state">${escapeHtml(diffError ? `检查失败：${diffError}。请重新加载。` : '尚未检查工作区变更。')}${diffError ? ` <button type="button" class="btn btn-ghost btn-xs" data-action="reload-diff" data-workspace-id="${escapeHtml(ws.id)}">重试</button>` : ''}</div>`;
      } else if (statusFiles.length === 0) {
        filesBodyHtml = isArchived
          ? '<div class="empty-state">归档快照无变更文件。</div>'
          : '<div class="empty-state">工作树干净（无已修改或未跟踪文件）。</div>';
      } else {
        filesBodyHtml = `<div class="status-files-list" role="list">
          ${statusFiles.map((f) => {
            const code = f.code || 'M';
            const codeCls = code === '??' ? 'git-code-untracked' : `git-code-${escapeHtml(code[0])}`;
            const targetPath = String(f.path || '').includes(' -> ')
              ? normalizeDiffPath(String(f.path).split(' -> ').pop())
              : (normalizeDiffPath(f.path) || f.path);
            return `
              <button type="button" class="status-file-row status-file-btn" role="listitem" data-action="focus-diff-file" data-file-path="${escapeHtml(targetPath)}" title="定位并展开 ${escapeHtml(f.path)}">
                <span class="git-code ${codeCls}">${escapeHtml(code)}</span>
                <span class="status-file-path">${escapeHtml(f.path)}</span>
              </button>
            `;
          }).join('')}
        </div>`;
      }

      let archiveBannerHtml = '';
      if (isArchived) {
        const capturedText = formatDateTimeMinute(diffPayload.captured_at);
        const archiveSource = String(diffPayload.archive_source || diffPayload.source || 'merge').toLowerCase();
        let archiveLabel = '';
        if (archiveSource === 'bakeoff_runner_up') {
          archiveLabel = `已归档的 Bake-off 落选方案变更快照（${capturedText ? `采集于 ${capturedText}，` : ''}工作区目录已清理）`;
        } else if (archiveSource === 'discarded_clean') {
          archiveLabel = `已归档的干净作废快照（${capturedText ? `采集于 ${capturedText}，` : ''}工作区目录已清理）`;
        } else if (archiveSource === 'pre_cleanup') {
          archiveLabel = `已归档的清理前变更快照（${capturedText ? `采集于 ${capturedText}，` : ''}工作区目录已清理）`;
        } else {
          archiveLabel = `已归档的合入变更快照（${capturedText ? `采集于 ${capturedText}，` : ''}工作区目录已清理）`;
        }
        archiveBannerHtml = `
          <div class="inspector-archive-banner" role="status" data-diff-archived="true">
            <span>${escapeHtml(archiveLabel)}</span>
            ${diffPayload.capture_error ? `<span class="muted-caption">（采集备注：${escapeHtml(diffPayload.capture_error)}）</span>` : ''}
          </div>
        `;
      }

      let diffBodyHtml = '';
      if (isLoadingDiff && !diffPayload) {
        diffBodyHtml = '<div class="empty-state">正在加载 Diff...</div>';
      } else if (!diffPayload) {
        diffBodyHtml = '<div class="empty-state">尚未取得 Diff。</div>';
      } else if (!diffText.trim() && isTruncated) {
        diffBodyHtml = '<div class="empty-state">该归档未保留 Diff 正文，完整文件列表与增删统计见上方清单。</div>';
      } else {
        diffBodyHtml = renderUnifiedDiff(diffText, {
          workspaceId: ws.id,
          statusFiles,
          openMap: state.diffOpenFilesByWorkspace.get(ws.id),
          emptyText: statusFiles.length > 0
            ? '当前变更文件暂无文本差异（可能为二进制或空文件）。'
            : (isArchived ? '归档快照无代码差异。' : '暂无未提交或未合入的代码变更。'),
        });
      }

      const truncationBannerHtml = isTruncated
        ? '<div class="inspector-truncation-banner" role="status" data-diff-truncated="true">差异已按上限截断，完整文件列表见上方清单。</div>'
        : '';

      block2Html = `
        <div class="inspector-changes-stack" data-inspector-region="changes">
          <div class="inspector-section inspector-files-section">
            <div class="inspector-section-head">
              <span class="inspector-section-title">变更文件清单</span>
              <div class="tp-meta">
                ${fileStatusesTruncated ? `<span class="muted-caption">仅列前 ${statusFiles.length} 条</span>` : ''}
                <span class="pill-badge ${totalFilesCount > 0 ? 'tint-warning' : 'tint-muted'} tabular">${diffPayload ? `${totalFilesCount} 个文件` : '尚未检查'}</span>
              </div>
            </div>
            ${filesBodyHtml}
          </div>

          <div class="inspector-section inspector-diff-section">
            <div class="inspector-section-head">
              <span class="inspector-section-title">代码变更差异（Diff）</span>
              <div class="inspector-diff-tools">
                ${(diffStats.added > 0 || diffStats.deleted > 0 || diffText.trim()) ? `<span class="muted-caption mono tabular">+${diffStats.added} / -${diffStats.deleted}</span>` : ''}
                ${parsedSections.length > 1 ? `
                  <button type="button" class="btn btn-ghost btn-xs" data-action="expand-all-diffs" data-workspace-id="${escapeHtml(ws.id)}">全部展开</button>
                  <button type="button" class="btn btn-ghost btn-xs" data-action="collapse-all-diffs" data-workspace-id="${escapeHtml(ws.id)}">全部收起</button>
                ` : ''}
                ${diffText.trim() ? `
                  <button type="button" class="btn btn-ghost btn-xs" data-action="toggle-diff-wrap">
                    ${state.diffWrap ? '取消换行' : '自动换行'}
                  </button>
                ` : ''}
              </div>
            </div>
            ${archiveBannerHtml}
            <div class="diff-box">${diffBodyHtml}</div>
            ${truncationBannerHtml}
          </div>
        </div>
      `;
    }

    const baseCommit = ws.base_commit || diffPayload?.base_commit || null;
    const mergedCommit = ws.merged_commit || diffPayload?.merged_commit || null;
    const mergedTargetCommit = diffPayload?.merged_target_commit || null;
    const mergedCommitParts = [
      mergedCommit ? shortId(mergedCommit) : '',
      mergedTargetCommit && mergedTargetCommit !== mergedCommit ? `目标 ${shortId(mergedTargetCommit)}` : '',
    ].filter(Boolean);
    const techDetailKey = `${worker.id}:tech`;
    const techDetailsOpen = state.inspectorDetailsOpen.has(techDetailKey);

    const block3Html = `
      <details class="inspector-details inspector-tech-details" data-inspector-detail="${escapeHtml(techDetailKey)}" data-inspector-region="tech-details" ${techDetailsOpen ? 'open' : ''}>
        <summary class="inspector-details-summary">
          <span class="inspector-details-summary-left">
            <span class="diff-file-chevron" aria-hidden="true"></span>
            <span class="inspector-details-title">技术详情与环境</span>
          </span>
          <span class="muted-caption">绑定 · 模型 · 路径 · 提交</span>
        </summary>
        <div class="inspector-details-body">
          <div class="inspector-kv-list">
            <div class="kv-key">原生代理绑定</div>
            <div class="kv-val mono">${escapeHtml(worker.agent_id || '未绑定')}</div>
            ${renderInspectorModelRows(worker)}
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
            <div class="kv-val mono">${escapeHtml(baseCommit ? shortId(baseCommit) : '—')}</div>
            ${mergedCommitParts.length > 0 ? `<div class="kv-key">合入提交</div><div class="kv-val mono">${escapeHtml(mergedCommitParts.join(' · '))}</div>` : ''}
          </div>
          ${renderInspectorSubagentsSection(worker)}
        </div>
      </details>
    `;

    el.inspectorBody.innerHTML = `${block0Html}${block1Html}${block2Html}${block3Html}${controlPanelHtml}`;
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
    renderRelationshipTab();
    renderInspector();
  }

  function buildTaskGraphModel(steps, dependencyWaits) {
    const ordered = [...steps].sort((a, b) => (a.id > b.id) - (a.id < b.id));
    const byId = new Map(ordered.map((step) => [step.id, step]));
    const business = ordered.filter((step) => step.kind !== 'integration');
    const integration = ordered.find((step) => step.kind === 'integration');
    const outgoing = new Map(ordered.map((step) => [step.id, []]));
    const incoming = new Map(ordered.map((step) => [step.id, []]));
    const waits = new Map(dependencyWaits.map((item) => [item.step_id, new Set(item.dependencies)]));
    const edges = [];
    const missing = [];
    for (const next of ordered) {
      for (const parentId of next.dependencies) {
        const previous = byId.get(parentId);
        if (!previous) {
          missing.push({ step: next, parentId });
          continue;
        }
        const edge = { previous, next, blocked: waits.get(next.id)?.has(parentId) === true };
        edges.push(edge);
        outgoing.get(parentId).push(edge);
        incoming.get(next.id).push(edge);
      }
    }

    const pending = new Map(business.map((step) => [step.id, incoming.get(step.id).length]));
    const ready = business.filter((step) => pending.get(step.id) === 0);
    const levels = new Map(ready.map((step) => [step.id, 0]));
    for (let i = 0; i < ready.length; i++) {
      const step = ready[i];
      for (const { next } of outgoing.get(step.id)) {
        if (next.kind === 'integration') continue;
        const remaining = pending.get(next.id) - 1;
        pending.set(next.id, remaining);
        levels.set(next.id, Math.max(levels.get(next.id) ?? 0, levels.get(step.id) + 1));
        if (remaining === 0) ready.push(next);
      }
    }
    const layers = [];
    const unordered = [];
    for (const step of business) {
      if (pending.get(step.id) !== 0) {
        unordered.push(step);
        continue;
      }
      (layers[levels.get(step.id)] ??= []).push(step);
    }
    return { ordered, byId, business, integration, edges, outgoing, incoming, layers, missing, unordered };
  }

  function renderSwarmTaskGraph() {
    const effectiveMode = effectiveRunMode();
    const graphHeading = effectiveMode === 'teamwork'
      ? '依赖与波次图（Dependency DAG）'
      : effectiveMode === 'boost'
        ? '执行与反证链路'
        : '任务依赖';
    const root = `<div class="overview-section-heading"><h2>${escapeHtml(graphHeading)}</h2><button type="button" class="btn btn-ghost btn-xs" data-swarm-overview>主协调者 · 运行概览</button></div>`;
    const steps = state.workflow?.steps ?? [];
    if (!steps.length) {
      return `<section class="swarm-task-map">${root}${renderMascotEmptyState('当前没有结构化步骤，暂无任务图。可切到「Mentions」查看已加载消息。')}</section>`;
    }
    const model = buildTaskGraphModel(steps, state.progressStatus?.dependency_waits ?? []);
    const { ordered, byId, business, integration, edges, outgoing, incoming, layers, missing, unordered } = model;
    const twModel = effectiveMode === 'teamwork' ? resolveTeamworkContractsModel(state.run, steps) : null;
    const boostModel = effectiveMode === 'boost' ? resolveBoostEvidenceModel(state.run, steps) : null;
    const blockingUpstreamIds = new Set();
    if (effectiveMode === 'teamwork') {
      for (const edge of edges) {
        if (edge.blocked && edge.previous.kind !== 'integration') {
          blockingUpstreamIds.add(String(edge.previous.id));
        }
      }
      for (const step of business) {
        const downEdges = (outgoing.get(step.id) || []).filter((e) => e.next.kind !== 'integration');
        if (downEdges.length > 0 && step.state !== 'done' && step.state !== 'superseded') {
          blockingUpstreamIds.add(String(step.id));
        }
      }
      if (twModel?.blockingStepIds) {
        for (const bid of twModel.blockingStepIds) {
          const stObj = byId.get(bid) || ordered.find((s) => String(s.id) === String(bid));
          if (stObj && stObj.state !== 'done' && stObj.state !== 'superseded') {
            blockingUpstreamIds.add(String(stObj.id));
          }
        }
      }
    }

    const selected = byId.get(state.swarmStepId)
      ?? (effectiveMode === 'teamwork' ? ordered.find((s) => blockingUpstreamIds.has(String(s.id))) : null)
      ?? edges.find((edge) => edge.blocked)?.next
      ?? ordered.find((step) => step.state !== 'done')
      ?? ordered[0];
    const statuses = new Map(ordered.map((step) => [step.id, swarmStepStatus(step)]));
    const status = (step) => {
      const {tone, label} = statuses.get(step.id);
      return `<span class="pill-badge ${escapeHtml(tone)}">${escapeHtml(label)}</span>`;
    };
    const selectedChain = new Set();
    for (const [adjacent, direction] of [[incoming, 'previous'], [outgoing, 'next']]) {
      const visited = new Set([selected.id]);
      const pending = [selected.id];
      for (let i = 0; i < pending.length; i++) {
        for (const edge of adjacent.get(pending[i])) {
          if (!edge.blocked) continue;
          selectedChain.add(edge);
          const next = edge[direction].id;
          if (visited.has(next)) continue;
          visited.add(next);
          pending.push(next);
        }
      }
    }
    const button = (step) => `<button type="button" class="btn btn-ghost btn-xs" data-swarm-step="${escapeHtml(step.id)}" title="${escapeHtml(step.step_key)}">${escapeHtml(step.step_key)}</button>`;
    const related = (step, adjacent, direction) => {
      const items = adjacent.get(step.id).map((edge) => {
        const wait = edge.blocked ? '<span class="pill-badge tint-warning">等待</span>' : '';
        return `<span class="swarm-task-link">${button(edge[direction])}${wait}</span>`;
      });
      if (direction === 'previous') {
        for (const item of missing) {
          if (item.step === step) items.push(`<span class="workflow-warning">前序未加载：${escapeHtml(item.parentId)}</span>`);
        }
      }
      return items.join('') || '<span class="muted-caption">无登记</span>';
    };

    const nodeWidth = 184, nodeHeight = 84, xGap = 44, yGap = 14, padding = 12;
    const plotLayers = integration ? [...layers, [integration]] : layers;
    const plotColumns = new Map(plotLayers.flatMap((column, x) => column.map((step) => [step.id, x])));
    const plotEdges = edges.filter(({ previous, next }) => plotColumns.has(previous.id) && plotColumns.has(next.id));
    const plotted = new Set(plotEdges);
    const portY = (box, adjacent, edge) => {
      const ports = adjacent.filter((item) => plotted.has(item));
      return box.top + nodeHeight * (0.25 + 0.5 * (ports.indexOf(edge) + 1) / (ports.length + 1));
    };
    const anyBlocked = plotEdges.some((edge) => edge.blocked) || blockingUpstreamIds.size > 0;
    const longEdges = plotEdges.filter(({ previous, next }) => plotColumns.get(next.id) - plotColumns.get(previous.id) > 1);
    const longLanes = new Map(longEdges.map((edge, index) => [edge, index]));
    const width = 2 * padding + plotLayers.length * nodeWidth + Math.max(0, plotLayers.length - 1) * xGap;
    const lanePadding = longEdges.length ? (Math.min(longEdges.length, 8) * 8 + padding) : 0;
    const maxRows = Math.max(1, ...plotLayers.map((column) => column.length));
    const height = lanePadding + 2 * padding + maxRows * nodeHeight + (maxRows - 1) * yGap;
    const positions = new Map();
    const nodes = plotLayers.flatMap((column, x) => column.map((step, y) => {
      const left = padding + x * (nodeWidth + xGap);
      const top = lanePadding + padding + (maxRows - column.length) * (nodeHeight + yGap) / 2 + y * (nodeHeight + yGap);
      positions.set(step.id, {left, top});
      const label = escapeHtml(step.step_key);
      const isBlocker = blockingUpstreamIds.has(String(step.id));
      const waveHint = effectiveMode === 'teamwork'
        ? (step.kind === 'integration' ? ' · 整树终验' : ` · Wave ${x + 1}`)
        : '';
      const blockerHint = isBlocker ? ' · 当前阻塞下游开工的上游契约节点' : '';
      const ownerChip = step.owner ? renderSwarmOverviewChip(step.owner) : '<span class="swarm-task-owner">未登记</span>';
      return `<button type="button" class="swarm-task-node${isBlocker ? ' is-contract-blocker' : ''}" data-swarm-step="${escapeHtml(step.id)}"${isBlocker ? ' data-contract-blocker="true"' : ''} aria-pressed="${step === selected}" title="${label}${escapeHtml(waveHint + blockerHint)}" style="left:${left}px;top:${top}px;width:${nodeWidth}px;height:${nodeHeight}px"><strong>${label}${isBlocker ? ' <span class="ag-dag-blocker-tag">阻塞下游</span>' : ''}</strong><span class="swarm-task-node-meta">${status(step)}${ownerChip}</span></button>`;
    })).join('');
    const paths = plotEdges.map((edge) => {
      const {previous, next} = edge;
      const from = positions.get(previous.id), to = positions.get(next.id);
      const x1 = from.left + nodeWidth, x2 = to.left - 2;
      const y1 = portY(from, outgoing.get(previous.id), edge), y2 = portY(to, incoming.get(next.id), edge);
      const midX = (x1 + x2) / 2;
      const lane = longLanes.get(edge);
      let path = `M${x1} ${y1} C${midX} ${y1} ${midX} ${y2} ${x2} ${y2}`;
      if (lane !== undefined) {
        // shortcut: long links share eight lanes; add collision routing only when dense plans need it.
        const laneY = padding + (lane % 8) * 8;
        path = `M${x1} ${y1} C${x1 + 15} ${y1} ${x1 + 20} ${laneY} ${x1 + 28} ${laneY} H${x2 - 28} C${x2 - 20} ${laneY} ${x2 - 15} ${y2} ${x2} ${y2}`;
      }
      const blockerEdge = effectiveMode === 'teamwork' && blockingUpstreamIds.has(String(previous.id)) && next.kind !== 'integration';
      const emphasized = selectedChain.size ? selectedChain.has(edge) : (edge.blocked || blockerEdge);
      const muted = anyBlocked && !emphasized;
      const waitSuffix = effectiveMode === 'teamwork' ? '（等待上游契约）' : '（等待）';
      const label = `${previous.step_key} → ${next.step_key}${edge.blocked || blockerEdge ? waitSuffix : ''}`;
      return `<g class="swarm-task-connection" role="button" tabindex="0" data-swarm-step="${escapeHtml(next.id)}" data-swarm-edge-from="${escapeHtml(previous.id)}" aria-label="${escapeHtml(label)}"><title>${escapeHtml(label)}</title><path class="swarm-task-edge-hit" d="${path}" fill="none" stroke="transparent" stroke-width="15" pointer-events="stroke"></path><path class="swarm-task-edge ${emphasized ? 'is-blocking' : muted ? 'is-muted' : ''}" d="${path}" fill="none" marker-end="url(#swarmTaskArrow${emphasized ? 'Blocking' : ''})"></path></g>`;
    }).join('');
    const plot = nodes ? `<div class="swarm-task-viewport"><div class="swarm-task-stage" style="min-width:${width}px;height:${height}px"><svg class="swarm-task-edges" width="${width}" height="${height}" aria-label="步骤方向：前序指向后续"><defs><marker id="swarmTaskArrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path class="swarm-task-arrow" d="M0 0L10 5L0 10z"></path></marker><marker id="swarmTaskArrowBlocking" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path class="swarm-task-arrow is-blocking" d="M0 0L10 5L0 10z"></path></marker></defs>${paths}</svg>${nodes}</div></div>` : '';

    let modeGraphBannerHtml = '';
    if (effectiveMode === 'teamwork') {
      const blockingSteps = ordered.filter((s) => blockingUpstreamIds.has(String(s.id)));
      const waveLabels = plotLayers.map((col, idx) => {
        const isInt = col.length === 1 && col[0].kind === 'integration';
        const doneC = col.filter((s) => s.state === 'done').length;
        return `<span class="pill-badge ${doneC === col.length ? 'tint-success' : 'tint-teamwork'} tabular">${isInt ? '整树终验' : `Wave ${idx + 1} (${doneC}/${col.length})`}</span>`;
      }).join(' <span class="muted-caption" aria-hidden="true">→</span> ');
      modeGraphBannerHtml = `<div class="ag-dag-mode-banner is-teamwork" role="status">
        <div class="ag-dag-mode-waves">${waveLabels}</div>
        ${blockingSteps.length > 0
          ? `<div class="ag-dag-blocker-strip"><span class="pill-badge tint-warning">当前阻塞下游契约节点 · ${blockingSteps.length}</span>${blockingSteps.map((s) => button(s)).join(' ')}</div>`
          : '<span class="pill-badge tint-success">上游契约节点均已畅通</span>'}
      </div>`;
    } else if (effectiveMode === 'boost' && boostModel) {
      const hasRepro = boostModel.reproBaselines.length > 0;
      const allGreen = hasRepro && boostModel.reproBaselines.every((r) => r.green_passed);
      const activeBiz = business.filter((s) => s.state !== 'superseded');
      const bizDone = activeBiz.length > 0 && activeBiz.every((s) => s.state === 'done');
      const hasChallenge = boostModel.findings.length > 0 || steps.some((s) => Boolean(s.checkpoint?.challenge));
      const openHigh = (boostModel.findingCounts?.critical || 0) + (boostModel.findingCounts?.high || 0);
      const eqDone = boostModel.mergeEquivalence.length > 0 || integration?.state === 'done' || state.run?.status === 'completed';
      const stages = [
        { label: '① Red 失败复现', sub: hasRepro ? `${boostModel.reproBaselines.length} 项基线已锁定` : '按需复现基线', cls: hasRepro ? 'is-done' : 'is-pending' },
        { label: boostModel.bakeoff?.enabled ? '② A/B 候选修复' : '② 单主线修复', sub: bizDone ? '实现已收口' : '修复推进中', cls: bizDone ? 'is-done' : 'is-active' },
        { label: '③ Challenge 反证', sub: hasChallenge ? (openHigh > 0 ? `未决高危 ${openHigh}` : `已审计 (${boostModel.findings.length} 条反例)`) : '待独立质询', cls: openHigh > 0 ? 'is-warn' : (hasChallenge ? 'is-done' : 'is-pending') },
        { label: '④ Green 终验等树', sub: eqDone || allGreen ? '通过验证收口' : '等待终验', cls: eqDone || allGreen ? 'is-done' : 'is-pending' },
      ];
      modeGraphBannerHtml = `<div class="ag-boost-chain" role="group" aria-label="执行与反证链路">
        ${stages.map((st) => `<div class="ag-boost-chain-node ${st.cls}"><strong>${escapeHtml(st.label)}</strong><span>${escapeHtml(st.sub)}</span></div>`).join('<span class="ag-wave-arrow" aria-hidden="true">→</span>')}
      </div>`;
    }

    const rows = [...plotLayers.flat(), ...unordered].map((step) => `<li class="swarm-task-list-row"><div class="swarm-task-list-title">${button(step)}${status(step)}${step.owner ? renderSwarmOverviewChip(step.owner) : '<span class="swarm-task-owner">未登记</span>'}</div><div class="swarm-task-links">前序 ${related(step, incoming, 'previous')}</div><div class="swarm-task-links">后续 ${related(step, outgoing, 'next')}</div></li>`).join('');
    const list = rows ? `<ul class="swarm-task-list${unordered.length ? ' is-invalid' : ''}" aria-label="任务依赖列表">${rows}</ul>` : '';
    const invalid = unordered.length ? '<p class="workflow-warning" role="status">部分步骤无法按依赖排序，具体关系仍可在列表核对。</p>' : '';
    const absent = missing.length ? `<p class="workflow-warning" role="status">${missing.length} 条前序记录未加载；只绘制已登记且可定位的连接。</p>` : '';
    const gate = `<div class="swarm-task-gate"><h3>最终集成</h3><div class="swarm-task-links">${integration ? button(integration) : ''}<span class="muted-caption">${escapeHtml(swarmIntegrationLabel(state.run, business, integration))}</span></div></div>`;
    const next = renderSwarmNext(statuses.get(selected.id), byId);
    const detailPeople = `${selected.kind === 'integration' ? '' : renderSwarmOverviewRoleChip('原作者', selected.owner)}${renderSwarmOverviewRoleChip('验收者', selected.verifier)}`;
    const detail = `<section class="swarm-task-detail" aria-labelledby="swarmTaskDetailHeading"><div class="overview-section-heading"><h3 id="swarmTaskDetailHeading" tabindex="-1">${escapeHtml(selected.step_key)}</h3>${status(selected)}</div><div class="swarm-task-links">${detailPeople}</div>${next ? `<p class="muted-caption">下一步：${next}</p>` : ''}<div class="swarm-task-links">前序 ${related(selected, incoming, 'previous')}</div><div class="swarm-task-links">后续 ${related(selected, outgoing, 'next')}</div><div class="swarm-task-links">证据 ${renderSwarmStepEvidence(selected, true)}</div></section>`;
    const legend = anyBlocked
      ? (effectiveMode === 'teamwork'
          ? '箭头：前序 → 后续；强调线：登记为等待或阻塞下游契约的连接。'
          : '箭头：前序 → 后续；强调线：登记为等待的连接。')
      : '箭头：前序 → 后续。';
    return `<section class="swarm-task-map">${root}${modeGraphBannerHtml}<p class="muted-caption">${legend}仅显示当前登记，不回放历史任务状态。</p>${invalid}${absent}<div class="swarm-task-layout"><div>${plot}${list}${gate}</div>${detail}</div></section>`;
  }

  function hexPolygonPoints(cx, cy, r) {
    const pts = [];
    for (let k = 0; k < 6; k += 1) {
      const a = (Math.PI / 3) * k;
      pts.push(`${(cx + r * Math.cos(a)).toFixed(1)},${(cy + r * Math.sin(a)).toFixed(1)}`);
    }
    return pts.join(' ');
  }

  function wrapSvgLabel(text, maxChars = 15, maxLines = 2) {
    const str = String(text || '').trim();
    if (!str) return [''];
    if (str.length <= maxChars) return [str];
    const lines = [];
    let rest = str;
    while (rest.length > 0 && lines.length < maxLines) {
      if (rest.length <= maxChars || lines.length === maxLines - 1) {
        lines.push(rest.length > maxChars ? `${rest.slice(0, maxChars - 1)}…` : rest);
        break;
      }
      let cut = rest.lastIndexOf(' ', maxChars);
      if (cut < Math.floor(maxChars * 0.45)) cut = maxChars;
      lines.push(rest.slice(0, cut).trim());
      rest = rest.slice(cut).trim();
    }
    return lines;
  }

  function renderSwarmHive() {
    const steps = state.workflow?.steps ?? [];
    const business = steps.filter((step) => step.kind !== 'integration');
    const done = business.filter((step) => step.state === 'done').length;
    const ordered = [...steps].sort((a, b) => Number(a.kind === 'integration') - Number(b.kind === 'integration') || Number(a.state === 'done') - Number(b.state === 'done'));
    const useWorkerCells = ordered.length === 0 && state.workers.length > 0;
    const cells = useWorkerCells ? state.workers.slice(0, 12) : ordered.slice(0, 12);

    const stepLimit = graphStepLimit();
    const activeMsg = state.graphStep !== null && stepLimit > 0 ? state.messages[stepLimit - 1] : null;
    const activeActors = new Set();
    if (activeMsg) {
      activeActors.add(normalizeHandle(activeMsg.sender).toLowerCase());
      for (const m of normalizeMentions(activeMsg)) activeActors.add(normalizeHandle(m).toLowerCase());
    }

    const R = 86;
    const D = R * Math.sqrt(3) + 14;
    const s3 = Math.sqrt(3) / 2;
    const ring1Triad = [
      [0, -D],
      [D * s3, D * 0.5],
      [-D * s3, D * 0.5],
      [D * s3, -D * 0.5],
      [0, D],
      [-D * s3, -D * 0.5],
    ];
    const ring2 = [
      [0, -2 * D],
      [D * s3, -1.5 * D],
      [2 * D * s3, -D],
      [2 * D * s3, 0],
      [D * s3, 1.5 * D],
      [-D * s3, 1.5 * D],
    ];
    const slots = [...ring1Triad, ...ring2];

    const coords = new Map();
    let minX = -R - 20, maxX = R + 20, minY = -R - 20, maxY = R + 20;
    const positioned = cells.map((item, i) => {
      const [cx, cy] = slots[i] || [0, (i + 1) * D];
      coords.set(item.id, { cx, cy });
      minX = Math.min(minX, cx - R - 20);
      maxX = Math.max(maxX, cx + R + 20);
      minY = Math.min(minY, cy - R - 20);
      maxY = Math.max(maxY, cy + R + 20);
      return { item, cx, cy };
    });

    const avatarColors = ['#7c3aed', '#15803d', '#0369a1', '#c2410c', '#be185d', '#b45309'];
    const avatarBgs = ['#f3e8ff', '#dcfce7', '#e0f2fe', '#ffedd5', '#fce7f3', '#fef3c7'];

    const allDone = useWorkerCells ? isRunEnded() : (business.length > 0 && done === business.length);
    const coordHot = activeActors.has('coordinator');
    const coordStroke = coordHot ? 'var(--ag-blue)' : allDone ? 'var(--ag-green-border)' : 'var(--border-strong)';
    const coordFill = coordHot ? 'var(--ag-blue-bg)' : allDone ? 'var(--ag-green-bg)' : 'var(--bg-surface)';
    const rm = resolveRunModels(state.run);
    const coordModelTxt = formatModelText(rm.liveModel || rm.primaryModel, rm.liveModel ? rm.liveEffort : rm.primaryEffort);
    const centerSub = useWorkerCells
      ? `${state.workers.length} 名成员 · ${labelRunStatus(state.run?.status)}`
      : `${done}/${business.length} 步已完成`;

    const hiveProfile = getModeUiProfile(state.run?.mode || PAGE_MODE);
    const isReplaying = state.graphStep !== null;
    const coordState = isReplaying ? (coordHot ? 'working' : null) : mascotStateOf('coordinator');
    const coordSprite = mascotSvgImage('coordinator', 'full', -26, -58, 52, coordState);
    const coordDotColor = coordState === 'working' ? '#22c55e' : coordState === 'stalled' ? '#f59e0b' : coordState === 'waiting' ? '#60a5fa' : null;
    const coordVisual = coordSprite
      ? `${coordSprite}${coordDotColor ? `<circle cx="22" cy="-52" r="4" fill="${coordDotColor}" stroke="var(--bg-card)" stroke-width="1.4"></circle>` : ''}`
      : `<rect x="-15" y="-42" width="30" height="30" rx="8" fill="#18181b"></rect>
         <polygon points="0,-36 7,-32 7,-22 0,-18 -7,-22 -7,-32" fill="none" stroke="#f59e0b" stroke-width="1.6"></polygon>
         <circle cx="0" cy="-27" r="2.2" fill="#f59e0b"></circle>${coordDotColor ? `<circle cx="14" cy="-40" r="4" fill="${coordDotColor}" stroke="var(--bg-card)" stroke-width="1.4"></circle>` : ''}`;

    const centerHex = `
      <g class="ag-hex-group" data-hive-center tabindex="0" role="button" aria-label="Coordinator ${escapeHtml(centerSub)}">
        <polygon class="ag-hex-poly" points="${hexPolygonPoints(0, 0, R)}" fill="${coordFill}" stroke="${coordStroke}" stroke-width="${coordHot ? '2.2' : '1.6'}"></polygon>
        ${coordVisual}
        <text x="0" y="13" text-anchor="middle" font-size="12.5" font-weight="700" fill="var(--text-primary)">协调者 · Coordinator</text>
        <text x="0" y="29" text-anchor="middle" font-size="11" fill="var(--text-muted)">${escapeHtml(centerSub)}</text>
        ${coordModelTxt ? `<text x="0" y="45" text-anchor="middle" font-size="9.5" fill="var(--text-muted)" class="mono">${escapeHtml(coordModelTxt.length > 20 ? coordModelTxt.slice(0, 19) + '…' : coordModelTxt)}</text>` : ''}
      </g>
    `;

    const hiveWorkerMap = new Map();
    for (const w of state.workers) {
      const key = normalizeHandle(w?.name || '').toLowerCase();
      if (key && !hiveWorkerMap.has(key)) hiveWorkerMap.set(key, w);
    }

    const hexesSvg = positioned.map(({ item, cx, cy }) => {
      if (useWorkerCells) {
        const w = item;
        const handle = normalizeHandle(w.name);
        const roleLabel = labelRole(w.role);
        const statusLabel = labelMemberStatus(w.status);
        const isHot = activeActors.has(handle.toLowerCase());
        const isDone = isRunEnded() || ['stopped', 'killed'].includes(String(w.status || '').toLowerCase());
        const isWarn = isWorkerStalled(w);
        const stroke = isHot ? 'var(--ag-blue)' : isWarn ? 'var(--ag-amber)' : isDone ? 'var(--ag-green-border)' : 'var(--border-strong)';
        const fill = isHot ? 'var(--ag-blue-bg)' : isWarn ? 'var(--ag-amber-bg)' : isDone ? 'var(--ag-green-bg)' : 'var(--bg-surface)';
        const t = swarmAvatarTone(handle);
        const init = (handle.replace(/[^a-zA-Z0-9\u4e00-\u9fa5]/g, '').slice(0, 2) || '?').toUpperCase();
        const modelTxt = formatModelText(w.model, w.reasoning_effort);
        const shortM = modelTxt.length > 18 ? `${modelTxt.slice(0, 17)}…` : modelTxt;
        const actorState = isReplaying ? (isHot ? 'working' : null) : mascotStateOf(w);
        const spriteSvg = mascotSvgImage(mascotVariant(handle, w.role), 'head', (cx - 18).toFixed(1), (cy - 4).toFixed(1), 36, actorState);
        const dotColor = actorState === 'working' ? '#22c55e' : actorState === 'stalled' ? '#f59e0b' : actorState === 'waiting' ? '#60a5fa' : null;
        const workerVisual = spriteSvg
          ? `${spriteSvg}${dotColor ? `<circle cx="${(cx + 15).toFixed(1)}" cy="${(cy - 1).toFixed(1)}" r="3.6" fill="${dotColor}" stroke="var(--bg-card)" stroke-width="1.3"></circle>` : ''}`
          : `<circle cx="${cx.toFixed(1)}" cy="${(cy + 15).toFixed(1)}" r="14" fill="${avatarBgs[t]}" stroke="var(--bg-card)" stroke-width="1.5"></circle>
             <text x="${cx.toFixed(1)}" y="${(cy + 19).toFixed(1)}" text-anchor="middle" font-size="10" font-weight="700" fill="${avatarColors[t]}">${escapeHtml(init)}</text>${dotColor ? `<circle cx="${(cx + 11).toFixed(1)}" cy="${(cy + 4).toFixed(1)}" r="3.6" fill="${dotColor}" stroke="var(--bg-card)" stroke-width="1.3"></circle>` : ''}`;
        return `
          <g class="ag-hex-group" data-worker-id="${escapeHtml(w.id)}" tabindex="0" role="button" aria-label="@${escapeHtml(handle)} ${escapeHtml(roleLabel)} ${escapeHtml(statusLabel)}">
            <title>@${escapeHtml(handle)} · ${escapeHtml(roleLabel)} · ${escapeHtml(statusLabel)}${modelTxt ? ` · ${escapeHtml(modelTxt)}` : ''}</title>
            <polygon class="ag-hex-poly" points="${hexPolygonPoints(cx, cy, R)}" fill="${fill}" stroke="${stroke}" stroke-width="${isHot ? '2.2' : '1.6'}"></polygon>
            <text x="${cx.toFixed(1)}" y="${(cy - 34).toFixed(1)}" text-anchor="middle" font-size="12" font-weight="650" fill="var(--text-primary)">${escapeHtml(handle.length > 14 ? handle.slice(0, 13) + '…' : handle)}</text>
            <text x="${cx.toFixed(1)}" y="${(cy - 17).toFixed(1)}" text-anchor="middle" font-size="10.5" fill="var(--text-muted)">${escapeHtml(roleLabel)} · ${escapeHtml(statusLabel)}</text>
            ${workerVisual}
            ${shortM ? `<text x="${cx.toFixed(1)}" y="${(cy + 45).toFixed(1)}" text-anchor="middle" font-size="9" fill="var(--text-muted)" class="mono">${escapeHtml(shortM)}</text>` : ''}
          </g>
        `;
      }
      const step = item;
      const { label, tone } = swarmStepStatus(step);
      const shortName = step.kind === 'integration' ? '最终集成' : step.step_key;
      const lines = wrapSvgLabel(shortName, 16, 2);
      const people = [];
      const addPerson = (raw) => {
        const h = normalizeHandle(raw || '');
        if (!h || people.some((p) => p.toLowerCase() === h.toLowerCase())) return;
        people.push(h);
      };
      if (step.owner && (step.kind !== 'integration' || normalizeHandle(step.owner).toLowerCase() !== 'coordinator')) {
        addPerson(step.owner);
      }
      if (step.verifier) addPerson(step.verifier);
      for (const extra of [...(Array.isArray(step.participants) ? step.participants : []), ...(Array.isArray(step.collaborators) ? step.collaborators : []), ...(Array.isArray(step.reviewers) ? step.reviewers : [])]) {
        addPerson(extra);
      }
      if (people.length < 3) {
        for (const w of state.workers) {
          if (people.length >= 3) break;
          if (w.step_id && String(w.step_id) === String(step.id)) addPerson(w.name);
        }
      }
      const shownPeople = people.slice(0, 3);
      const isHot = shownPeople.some((p) => activeActors.has(p.toLowerCase()));
      const isSelected = String(state.swarmHiveSelectedId) === String(step.id);
      const isDone = step.state === 'done';
      const isWarn = tone === 'tint-warning';
      const stroke = isSelected ? 'var(--text-primary)' : isHot ? 'var(--ag-blue)' : isDone ? 'var(--ag-green-border)' : isWarn ? 'var(--ag-amber)' : 'var(--border-strong)';
      const fill = isHot ? 'var(--ag-blue-bg)' : isDone ? 'var(--ag-green-bg)' : isWarn ? 'var(--ag-amber-bg)' : 'var(--bg-surface)';
      const criteria = Array.isArray(step.criteria) ? step.criteria : [];
      const totalC = Math.max(1, criteria.length || 1);
      const ratioText = isDone ? `${totalC}/${totalC}` : label;

      const peopleLayout = shownPeople.length === 1
        ? { offsets: [0], sz: 32, maxName: 10 }
        : shownPeople.length === 2
          ? { offsets: [-28, 28], sz: 28, maxName: 9 }
          : { offsets: [-40, 0, 40], sz: 24, maxName: 7 };

      const peopleSvg = shownPeople.map((handle, idx) => {
        const px = cx + (peopleLayout.offsets[idx] || 0);
        const py = cy + 18;
        const sz = peopleLayout.sz;
        const matchedW = hiveWorkerMap.get(handle.toLowerCase()) || null;
        const actorRole = matchedW?.role || (handle.toLowerCase() === 'coordinator' ? 'coordinator' : 'unknown');
        const actorState = isReplaying ? (activeActors.has(handle.toLowerCase()) ? 'working' : null) : mascotStateOf(matchedW || handle);
        const spriteSvg = mascotSvgImage(mascotVariant(handle, actorRole), 'head', (px - sz / 2).toFixed(1), (py - sz / 2).toFixed(1), sz, actorState);
        const dotColor = actorState === 'working' ? '#22c55e' : actorState === 'stalled' ? '#f59e0b' : actorState === 'waiting' ? '#60a5fa' : null;
        const t = swarmAvatarTone(handle);
        const init = (handle.replace(/[^a-zA-Z0-9\u4e00-\u9fa5]/g, '').slice(0, 2) || '?').toUpperCase();
        const shortH = handle.length > peopleLayout.maxName ? `${handle.slice(0, peopleLayout.maxName - 1)}…` : handle;
        const avatarMarkup = spriteSvg
          ? `${spriteSvg}${dotColor ? `<circle cx="${(px + sz / 2 - 2).toFixed(1)}" cy="${(py - sz / 2 + 2).toFixed(1)}" r="3.2" fill="${dotColor}" stroke="var(--bg-card)" stroke-width="1.2"></circle>` : ''}`
          : `<circle cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="13" fill="${avatarBgs[t]}" stroke="var(--bg-card)" stroke-width="1.5"></circle>
             <text x="${px.toFixed(1)}" y="${(py + 3.5).toFixed(1)}" text-anchor="middle" font-size="9.5" font-weight="700" fill="${avatarColors[t]}">${escapeHtml(init)}</text>${dotColor ? `<circle cx="${(px + 10).toFixed(1)}" cy="${(py - 9).toFixed(1)}" r="3.2" fill="${dotColor}" stroke="var(--bg-card)" stroke-width="1.2"></circle>` : ''}`;
        return `
          ${avatarMarkup}
          <text x="${px.toFixed(1)}" y="${(py + sz / 2 + 12).toFixed(1)}" text-anchor="middle" font-size="9.5" fill="var(--text-muted)">${escapeHtml(shortH)}</text>
        `;
      }).join('');

      return `
        <g class="ag-hex-group" data-hive-step="${escapeHtml(step.id)}" tabindex="0" role="button" aria-pressed="${isSelected}" aria-label="${escapeHtml(shortName)} ${escapeHtml(label)}">
          <title>${escapeHtml(shortName)} · ${escapeHtml(label)}${step.owner ? ` · @${escapeHtml(step.owner)}` : ''}</title>
          <polygon class="ag-hex-poly" points="${hexPolygonPoints(cx, cy, R)}" fill="${fill}" stroke="${stroke}" stroke-width="${isSelected || isHot ? '2.2' : '1.6'}"></polygon>
          ${lines.length === 1
            ? `<text x="${cx.toFixed(1)}" y="${(cy - 34).toFixed(1)}" text-anchor="middle" font-size="12" font-weight="650" fill="var(--text-primary)">${escapeHtml(lines[0])}</text>
               <text x="${cx.toFixed(1)}" y="${(cy - 17).toFixed(1)}" text-anchor="middle" font-size="10.5" fill="var(--text-muted)">${escapeHtml(ratioText)}</text>`
            : `<text x="${cx.toFixed(1)}" y="${(cy - 40).toFixed(1)}" text-anchor="middle" font-size="11.5" font-weight="650" fill="var(--text-primary)">${escapeHtml(lines[0])}</text>
               <text x="${cx.toFixed(1)}" y="${(cy - 26).toFixed(1)}" text-anchor="middle" font-size="11.5" font-weight="650" fill="var(--text-primary)">${escapeHtml(lines[1])}</text>
               <text x="${cx.toFixed(1)}" y="${(cy - 11).toFixed(1)}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${escapeHtml(ratioText)}</text>`}
          ${peopleSvg}
        </g>
      `;
    }).join('');

    const waitsSvg = useWorkerCells ? '' : (state.progressStatus?.dependency_waits ?? []).flatMap((w) => {
      const to = coords.get(w.step_id);
      if (!to) return [];
      return (w.dependencies ?? []).map((depId) => {
        const from = coords.get(depId);
        if (!from) return '';
        const dx = to.cx - from.cx, dy = to.cy - from.cy, dist = Math.hypot(dx, dy) || 1;
        const ux = dx / dist, uy = dy / dist;
        const x1 = from.cx + ux * (R * 0.85), y1 = from.cy + uy * (R * 0.85);
        const x2 = to.cx - ux * (R * 0.92), y2 = to.cy - uy * (R * 0.92);
        return `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="var(--ag-amber)" stroke-width="1.8" stroke-dasharray="4 3" marker-end="url(#hiveWaitArrow)"></line>`;
      });
    }).join('');

    let sentArrowsSvg = '';
    let frameBarHtml = '';
    if (activeMsg && cells.length) {
      const actorPrimary = new Map();
      const actorFallback = new Map();
      actorPrimary.set('coordinator', { cx: 0, cy: 0 });
      for (const { item, cx, cy } of positioned) {
        if (useWorkerCells) {
          const h = normalizeHandle(item.name).toLowerCase();
          if (h && !actorPrimary.has(h)) actorPrimary.set(h, { cx, cy });
        } else {
          const ownerH = item.owner ? normalizeHandle(item.owner).toLowerCase() : '';
          const verH = item.verifier ? normalizeHandle(item.verifier).toLowerCase() : '';
          if (ownerH && item.kind !== 'integration' && !actorPrimary.has(ownerH)) actorPrimary.set(ownerH, { cx, cy });
          if (verH && !actorFallback.has(verH)) actorFallback.set(verH, { cx, cy });
          if (item.kind === 'integration' && verH && !actorPrimary.has(verH)) actorPrimary.set(verH, { cx, cy });
        }
      }
      const lookupActor = (handle) => {
        const key = normalizeHandle(handle).toLowerCase();
        return actorPrimary.get(key) || actorFallback.get(key) || null;
      };
      const senderHandle = normalizeHandle(activeMsg.sender || 'unknown');
      const mentions = normalizeMentions(activeMsg);
      const fromCoord = lookupActor(senderHandle);
      const targetCoords = [];
      const seenTargets = new Set();
      if (mentions.some((m) => m.toLowerCase() === 'all')) {
        for (const { cx, cy } of positioned) {
          const k = `${cx.toFixed(1)},${cy.toFixed(1)}`;
          if (!seenTargets.has(k)) { seenTargets.add(k); targetCoords.push({ cx, cy }); }
        }
      } else {
        for (const m of mentions) {
          const tc = lookupActor(m);
          if (!tc) continue;
          const k = `${tc.cx.toFixed(1)},${tc.cy.toFixed(1)}`;
          if (!seenTargets.has(k)) { seenTargets.add(k); targetCoords.push(tc); }
        }
      }
      if (fromCoord && targetCoords.length) {
        sentArrowsSvg = targetCoords.map((toCoord) => {
          const dx = toCoord.cx - fromCoord.cx;
          const dy = toCoord.cy - fromCoord.cy;
          const dist = Math.hypot(dx, dy);
          if (dist < 16) return '';
          const ux = dx / dist, uy = dy / dist;
          const nx = -uy, ny = ux;
          const x1 = fromCoord.cx + ux * (R * 0.56);
          const y1 = fromCoord.cy + uy * (R * 0.56);
          const x2 = toCoord.cx - ux * (R * 0.72);
          const y2 = toCoord.cy - uy * (R * 0.72);
          const ctrlX = (x1 + x2) / 2 + nx * 18;
          const ctrlY = (y1 + y2) / 2 + ny * 18;
          return `<path class="ag-hive-sent-arrow" d="M ${x1.toFixed(1)} ${y1.toFixed(1)} Q ${ctrlX.toFixed(1)} ${ctrlY.toFixed(1)} ${x2.toFixed(1)} ${y2.toFixed(1)}" fill="none" stroke="var(--ag-blue)" stroke-width="2.2" marker-end="url(#hiveSentArrow)"></path>`;
        }).join('');
      }
      frameBarHtml = `<button type="button" class="ag-hive-frame-bar" data-open-seq="${escapeHtml(activeMsg.seq)}" title="点击在消息板中查看原消息">
        <span class="ag-hive-frame-seq tabular">#${escapeHtml(activeMsg.seq)}</span>
        <span class="ag-hive-frame-route">@${escapeHtml(senderHandle)}${mentions.length ? ` → ${mentions.map((m) => `@${m}`).join(' ')}` : ''}</span>
        <span class="ag-hive-frame-text">${escapeHtml(messageSummary(activeMsg))}</span>
      </button>`;
    }

    const selectedStep = useWorkerCells ? null : cells.find((s) => String(s.id) === String(state.swarmHiveSelectedId));
    const detailHtml = selectedStep ? (() => {
      const st = swarmStepStatus(selectedStep);
      const ownerModel = swarmWorkerModelBadge(selectedStep.owner);
      return `<div class="ag-hive-detail">
        <div class="ag-section-head">
          <div class="ag-thread-title-row">
            <strong>${escapeHtml(selectedStep.kind === 'integration' ? '最终集成' : selectedStep.step_key)}</strong>
            <span class="pill-badge ${escapeHtml(st.tone)}">${escapeHtml(st.label)}</span>
            ${ownerModel}
          </div>
          <button type="button" class="ag-section-link" data-swarm-step="${escapeHtml(selectedStep.id)}">查看任务依赖 ›</button>
        </div>
        <div class="swarm-task-links">${selectedStep.kind === 'integration' ? '' : renderSwarmOverviewRoleChip('原作者', selectedStep.owner)}${renderSwarmOverviewRoleChip('验收者', selectedStep.verifier)}</div>
        ${renderSwarmStepEvidence(selectedStep, true)}
      </div>`;
    })() : '';

    const vbW = Math.max(420, Math.round(maxX - minX));
    const vbH = Math.max(260, Math.round(maxY - minY));

    return `<section class="ag-hive-wrap">
      ${cells.length
        ? `<svg class="ag-hive-svg" viewBox="${Math.round(minX)} ${Math.round(minY)} ${vbW} ${vbH}" role="group" aria-label="${escapeHtml(hiveProfile.hiveAriaLabel)}">
            <defs>
              <marker id="hiveWaitArrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
                <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--ag-amber)"></path>
              </marker>
              <marker id="hiveSentArrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
                <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--ag-blue)"></path>
              </marker>
            </defs>
            ${centerHex}
            ${hexesSvg}
            ${waitsSvg}
            ${sentArrowsSvg}
          </svg>`
        : renderMascotEmptyState('尚无已登记任务；可切到「Mentions」查看已加载消息。')}
      <div class="ag-graph-legend">
        <span class="ag-legend-item"><span class="ag-legend-swatch is-done"></span>已完成</span>
        <span class="ag-legend-item"><span class="ag-legend-swatch is-sent"></span>刚刚发送</span>
        <span class="ag-legend-item"><span class="ag-legend-swatch is-wait"></span>等待前序</span>
        ${ordered.length > cells.length ? `<button type="button" class="ag-section-link" data-swarm-dependencies style="margin-inline-start:auto;">其余 ${ordered.length - cells.length} 个步骤 · 查看完整依赖 ›</button>` : ''}
      </div>
      ${frameBarHtml}
      ${detailHtml}
    </section>`;
  }

  function exportCurrentSwarmGraph() {
    const view = state.swarmGraphView === 'hive' ? 'hive' : state.swarmGraphView === 'tasks' ? 'tasks' : 'mentions';
    const host = view === 'hive' ? el.swarmHiveGraph : view === 'tasks' ? el.swarmTaskGraph : el.graphCanvasHost;
    const svgEl = host?.querySelector?.('svg');
    if (!svgEl) {
      showToast('暂无可导出图形', '当前视图没有可导出的关系图 SVG。', 'warning');
      return;
    }
    const styles = typeof getComputedStyle === 'function' ? getComputedStyle(el.dashboardShell) : null;
    const resolveVars = (text) => text.replace(/var\((--[a-zA-Z0-9_-]+)(?:,\s*([^)]+))?\)/g, (_m, name, fb) => {
      const val = styles?.getPropertyValue?.(name)?.trim();
      return val || (fb ? fb.trim() : '#71717a');
    });
    const bgColor = styles?.getPropertyValue?.('--bg-canvas')?.trim() || '#ffffff';
    const vb = (svgEl.getAttribute('viewBox') || '0 0 780 400').trim().split(/\s+/).map(Number);
    const [vx, vy, vw, vh] = vb.length === 4 && vb.every(Number.isFinite) ? vb : [0, 0, 780, 400];
    const pad = 24;
    const expW = Math.max(480, Math.round(vw + pad * 2));
    const expH = Math.max(300, Math.round(vh + pad * 2));
    const clone = svgEl.cloneNode(true);
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    clone.setAttribute('viewBox', `${vx - pad} ${vy - pad} ${vw + pad * 2} ${vh + pad * 2}`);
    clone.setAttribute('width', String(expW));
    clone.setAttribute('height', String(expH));
    let svgText = new XMLSerializer().serializeToString(clone);
    svgText = resolveVars(svgText).replace(
      /(<svg\b[^>]*>)/,
      `$1<rect x="${vx - pad}" y="${vy - pad}" width="${vw + pad * 2}" height="${vh + pad * 2}" fill="${bgColor}"/>`
    );
    const baseName = `tri-${PAGE_MODE || 'graph'}-${view}-${shortId(state.selectedRunId || 'view')}`;
    const triggerDownload = (blob, filename) => {
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    };
    const svgBlob = new Blob([svgText], { type: 'image/svg+xml;charset=utf-8' });
    const imgUrl = URL.createObjectURL(svgBlob);
    const img = new Image();
    img.onload = () => {
      try {
        const scale = 2;
        const canvas = document.createElement('canvas');
        canvas.width = expW * scale;
        canvas.height = expH * scale;
        const ctx = canvas.getContext('2d');
        ctx.scale(scale, scale);
        ctx.fillStyle = bgColor;
        ctx.fillRect(0, 0, expW, expH);
        ctx.drawImage(img, 0, 0, expW, expH);
        canvas.toBlob((pngBlob) => {
          URL.revokeObjectURL(imgUrl);
          if (pngBlob) {
            triggerDownload(pngBlob, `${baseName}.png`);
            showToast('关系图已导出', `已保存 ${baseName}.png`, 'success');
          } else {
            triggerDownload(svgBlob, `${baseName}.svg`);
          }
        }, 'image/png');
      } catch {
        URL.revokeObjectURL(imgUrl);
        triggerDownload(svgBlob, `${baseName}.svg`);
      }
    };
    img.onerror = () => {
      URL.revokeObjectURL(imgUrl);
      triggerDownload(svgBlob, `${baseName}.svg`);
    };
    img.src = imgUrl;
  }

  function renderRelationshipTab() {
    const swarm = isSwarmDashboard();
    const effMode = effectiveRunMode();
    if (el.swarmGraphTasksBtn) {
      el.swarmGraphTasksBtn.textContent = effMode === 'teamwork'
        ? '依赖与波次'
        : effMode === 'boost'
          ? '执行与反证链'
          : '依赖';
    }
    const tasks = swarm && state.swarmGraphView === 'tasks';
    const hive = swarm && state.swarmGraphView === 'hive';
    const mentions = !tasks && !hive;
    el.swarmGraphViews.classList.toggle('hidden', !swarm);
    el.swarmTaskGraph.classList.toggle('hidden', !tasks);
    el.swarmHiveGraph.classList.toggle('hidden', !hive);
    el.graphMentionsToolbar.classList.toggle('hidden', false);
    el.graphMentionsStage.classList.toggle('hidden', tasks || hive);
    el.dashboardShell.classList.toggle('is-graph-hive', hive);
    el.dashboardShell.classList.toggle('is-graph-mentions', swarm && mentions);
    el.dashboardShell.classList.toggle('is-graph-tasks', tasks);
    el.swarmGraphHiveBtn.setAttribute('aria-pressed', String(hive));
    el.swarmGraphTasksBtn.setAttribute('aria-pressed', String(tasks));
    el.swarmGraphMentionsBtn.setAttribute('aria-pressed', String(mentions));
    if (swarm) syncGraphToolbar(graphStepLimit());
    if (!swarm || (mentions && state.activeTab === 'graph')) renderGraph();
    if (hive && state.activeTab === 'graph') {
      const focused = document.activeElement?.closest('#swarmHiveGraph [data-hive-step]');
      const html = renderSwarmHive();
      if (el.swarmHiveGraph.swarmRendered !== html) {
        el.swarmHiveGraph.swarmRendered = html;
        el.swarmHiveGraph.innerHTML = html;
        if (focused) (el.swarmHiveGraph.querySelector(`[data-hive-step="${CSS.escape(focused.dataset.hiveStep)}"]`) || el.swarmGraphHiveBtn).focus({ preventScroll: true });
      }
    }
    if (!tasks || state.activeTab !== 'graph') return;
    const panel = el.swarmTaskGraph;
    const focused = panel.contains(document.activeElement) ? document.activeElement : null;
    const keys = ['id', 'data-swarm-edge-from', 'data-swarm-step', 'data-worker-id', 'data-open-seq'];
    const selectors = keys.flatMap((key) => {
      const value = focused?.getAttribute(key);
      return value ? [`[${key}="${CSS.escape(value)}"]`] : [];
    });
    const summary = focused?.tagName === 'SUMMARY' ? focused.closest('[data-overview-detail]') : null;
    const left = panel.querySelector('.swarm-task-viewport')?.scrollLeft;
    const html = renderSwarmTaskGraph();
    if (panel.swarmRendered === html) return;
    panel.swarmRendered = html;
    panel.innerHTML = html;
    const viewport = panel.querySelector('.swarm-task-viewport');
    if (left !== undefined && viewport) viewport.scrollLeft = left;
    if (!focused) return;
    const selector = summary ? `[data-overview-detail="${CSS.escape(summary.dataset.overviewDetail)}"] > summary` : selectors.join('');
    const replacement = selector ? Array.from(panel.querySelectorAll(selector)).find((node) => node.getClientRects().length) : null;
    (replacement || el.swarmGraphTasksBtn).focus({ preventScroll: true });
  }

  function showSwarmStep(stepId) {
    state.swarmGraphView = 'tasks';
    state.swarmStepId = String(stepId);
    if (state.activeTab === 'graph') {
      stopGraphReplay();
      renderRelationshipTab();
    } else {
      switchTab('graph');
    }
    el.swarmTaskGraph.querySelector('#swarmTaskDetailHeading')?.focus();
  }

  function trackOverviewDetails(evt) {
    const detail = evt.target;
    if (!detail.dataset.overviewDetail || !detail.isConnected) return;
    if (detail.open) state.overviewExpanded.add(detail.dataset.overviewDetail);
    else state.overviewExpanded.delete(detail.dataset.overviewDetail);
  }

  // ---------- 交互处理 ----------

  function openExportMenu(last = false) {
    if (state.swarmDisplayMounted && state.projectPopoverOpen) setProjectPopoverOpen(false);
    el.exportMenu.classList.remove('hidden');
    el.exportMenuBtn.setAttribute('aria-expanded', 'true');
    const items = Array.from(el.exportMenu.querySelectorAll('[role="menuitem"]:not(:disabled)'));
    items[last ? items.length - 1 : 0].focus();
    syncSwarmIdleTimers();
  }

  function closeExportMenu(returnFocus = false) {
    const wasOpen = !el.exportMenu.classList.contains('hidden');
    el.exportMenu.classList.add('hidden');
    el.exportMenuBtn.setAttribute('aria-expanded', 'false');
    if (returnFocus) el.exportMenuBtn.focus();
    if (wasOpen) syncSwarmIdleTimers();
  }

  async function handleHumanSubmit(evt) {
    evt.preventDefault();
    if (!state.selectedRunId || !canSendHumanMessage() || state.sending) return;
    const version = state.contextVersion;
    const runId = state.selectedRunId;
    const draft = el.humanMessageInput.value;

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
    if (state.humanTargetMode === 'member') {
      const relayable = getRelayableHumanWorkers();
      const selectedMention = normalizeHandle(el.humanMentionSelect.value);
      const validMember = relayable.find((item) => item.handle === selectedMention);
      if (!validMember) {
        showToast('无有效转达成员', '当前没有可转达的活跃绑定成员，请切换为「发给协调者」。', 'warning', 3500);
        return;
      }
      mentions.push(validMember.handle);
    }

    for (const m of mentions) {
      const token = `@${m}`;
      if (!bodyMd.includes(token)) {
        bodyMd = `${token} ${bodyMd}`;
      }
    }

    state.sending = true;
    syncHumanSendButtonState();
    try {
      const resp = await apiRequest(`/api/runs/${encodeURIComponent(runId)}/human-message`, {
        method: 'POST',
        body: JSON.stringify({
          channel,
          body_md: bodyMd,
          mentions,
        }),
      });
      if (state.humanDrafts.get(String(runId)) === draft) {
        state.humanDrafts.delete(String(runId));
      }
      if (version !== state.contextVersion) return;
      if (el.humanMessageInput.value === draft) {
        el.humanMessageInput.value = '';
        state.humanDrafts.delete(String(runId));
      }
      const postedMsg = resp?.message || (resp?.seq ? resp : null);
      const seq = postedMsg?.seq ?? resp?.seq;
      if (seq !== undefined && seq !== null) {
        const targetWorker = mentions.length === 1 ? mentions[0] : null;
        state.humanMessageStates[String(seq)] = targetWorker
          ? {
              state: 'pending_relay',
              target: targetWorker,
              detail: `已发送，等待协调者下一次轮询转达给 @${targetWorker}`,
              acked: false,
              error: null,
              action_id: null,
              action_status: null,
              updated_at: Date.now() / 1000,
            }
          : {
              state: 'pending_coordinator',
              target: null,
              detail: '已发送，等待协调者读取并统筹处理',
              acked: false,
              error: null,
              action_id: null,
              action_status: null,
              updated_at: Date.now() / 1000,
            };
      }
      if (postedMsg && postedMsg.seq !== undefined) {
        upsertBoardMessage({
          msg_type: 'human',
          sender: 'human',
          sender_role: 'human',
          channel,
          mentions,
          ...postedMsg,
        });
        void refreshSnapshot(runId, { silent: true });
      } else {
        await refreshSnapshot(runId, { silent: true });
      }
      if (version !== state.contextVersion) return;
      const targetDesc = mentions.length === 1
        ? `已提交转达给 @${mentions[0]}（频道：${labelChannel(channel)}）`
        : `已投递给协调者（频道：${labelChannel(channel)}）`;
      showToast('人工消息已发送', targetDesc, 'success', 2500);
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

    if (action === 'expand-all-diffs' || action === 'collapse-all-diffs') {
      const nextOpen = action === 'expand-all-diffs';
      const blocks = Array.from(el.inspectorBody.querySelectorAll('.diff-file-block'));
      const openMap = workspaceId ? (state.diffOpenFilesByWorkspace.get(workspaceId) || new Map()) : null;
      blocks.forEach((block, idx) => {
        block.open = nextOpen;
        if (openMap) {
          const key = block.getAttribute('data-diff-file') || String(idx);
          openMap.set(key, nextOpen);
        }
      });
      if (workspaceId && openMap) state.diffOpenFilesByWorkspace.set(workspaceId, openMap);
      return;
    }

    if (action === 'focus-diff-file') {
      const rawTarget = targetEl.getAttribute('data-file-path') || '';
      const targetNorm = normalizeDiffPath(rawTarget) || rawTarget;
      const blocks = Array.from(el.inspectorBody.querySelectorAll('.diff-file-block'));
      let matched = blocks.find((b) => (b.getAttribute('data-diff-file') || '') === targetNorm);
      if (!matched && targetNorm) {
        matched = blocks.find((b) => {
          const fileAttr = b.getAttribute('data-diff-file') || '';
          return fileAttr.endsWith(`/${targetNorm}`) || targetNorm.endsWith(`/${fileAttr}`);
        });
      }
      if (matched) {
        matched.open = true;
        const { ws } = resolveInspectedContext();
        if (ws) {
          const openMap = state.diffOpenFilesByWorkspace.get(ws.id) || new Map();
          const key = matched.getAttribute('data-diff-file') || matched.getAttribute('data-diff-index') || '0';
          openMap.set(key, true);
          state.diffOpenFilesByWorkspace.set(ws.id, openMap);
        }
        const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches === true;
        matched.scrollIntoView?.({ behavior: reduced ? 'auto' : 'smooth', block: 'start' });
        if (!reduced) {
          matched.classList.remove('diff-file-highlight');
          matched.classList.add('diff-file-highlight');
          setTimeout(() => matched.classList.remove('diff-file-highlight'), 1400);
        }
      } else {
        const truncNotice = el.inspectorBody.querySelector('.inspector-truncation-banner');
        if (truncNotice) {
          const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches === true;
          truncNotice.scrollIntoView?.({ behavior: reduced ? 'auto' : 'smooth', block: 'nearest' });
        }
        showToast('未在当前 Diff 正文中定位到该文件', `${rawTarget} 可能因截断、二进制或未纳入补丁正文。`, 'info', 3500);
      }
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
        const roViolations = Array.isArray(p.readonly_violations) ? p.readonly_violations : [];
        const blockedNoConflict = !hasConflicts && (p.can_merge === false || Boolean(p.dirty_main_repo) || roViolations.length > 0);
        showToast(
          hasConflicts ? '合并预检发现冲突' : blockedNoConflict ? '无文件冲突 · 暂不可合入' : '合并预检无冲突',
          hasConflicts
            ? '请在右侧工作区检查器查看冲突文件列表。'
            : blockedNoConflict
              ? (p.summary || '存在未提交主仓改动或只读路径越界，请在检查器查看详情。')
              : '当前分支可安全合入目标分支。',
          hasConflicts || blockedNoConflict ? 'warning' : 'success'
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
    state.selectedWorkspaceId = null;
    state.selectedWorkerId = workerId;
    setInspectorOpen(true);
    renderWorkers();
    renderInspector();
    el.inspectorTitle.focus();

    const worker = state.workers.find((w) => String(w.id) === String(workerId));
    const ws = getWorkerWorkspace(worker);
    if (ws) {
      await loadWorkspaceDiff(ws.id);
    }
  }

  async function selectWorkspaceForDiff(workspaceId, workerId = '') {
    if (!workspaceId) return;
    state.selectedWorkspaceId = String(workspaceId);
    const matchedWorker = workerId
      ? state.workers.find((w) => String(w.id) === String(workerId))
      : state.workers.find((w) => String(w.workspace_id || '') === String(workspaceId));
    if (matchedWorker) {
      state.selectedWorkerId = matchedWorker.id;
    }
    setInspectorOpen(true);
    renderWorkers();
    renderInspector();
    el.inspectorTitle.focus();
    await loadWorkspaceDiff(String(workspaceId));
  }

  // ---------- 存储与清理管理面板 ----------

  function renderStorageBadge() {
    if (!el.storageManageBtn || !el.storageManageBadge) return;
    const report = state.storageReport;
    if (!report || typeof report !== 'object') {
      if (state.swarmDisplayMounted) el.swarmStorageRisk.classList.add('hidden');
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
    if (state.swarmDisplayMounted) el.swarmStorageRisk.classList.toggle('hidden', !hasDirty);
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
    syncSwarmIdleTimers();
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
      let target = state.storageReturnFocus?.isConnected ? state.storageReturnFocus : el.storageManageBtn;
      if (state.swarmDisplayMounted && target?.closest('.hidden, [inert]')) {
        target = !state.swarmTopbarOpen ? el.swarmTopEdge : state.swarmMoreOpen ? el.storageManageBtn : el.swarmMoreBtn;
      }
      target?.focus();
    }
    state.storageReturnFocus = null;
    syncSwarmIdleTimers();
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
    syncSwarmIdleTimers();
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
    syncSwarmIdleTimers();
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
    el.overviewContent.addEventListener('toggle', trackOverviewDetails, true);
    el.overviewContent.addEventListener('click', (evt) => {
      const target = evt.target.closest('button');
      if (!target) return;
      if (target.hasAttribute('data-toggle-goal')) {
        if (state.overviewExpanded.has('swarm-goal')) state.overviewExpanded.delete('swarm-goal');
        else state.overviewExpanded.add('swarm-goal');
        renderOverview();
      } else if (target.dataset.toggleThread) {
        const key = `thread-${target.dataset.toggleThread}`;
        if (state.overviewExpanded.has(key)) state.overviewExpanded.delete(key);
        else state.overviewExpanded.add(key);
        renderOverview();
      } else if (target.dataset.teamSelect) {
        state.swarmTeamSelected = target.dataset.teamSelect === 'all' ? null : target.dataset.teamSelect;
        renderOverview();
      } else if (target.dataset.view) {
        switchTab(target.dataset.view);
        if (target.hasAttribute('data-packet')) {
          el.taskPacketSection.open = true;
          el.swarmPacketToggleBtn?.setAttribute('aria-expanded', 'true');
          el.taskPacketSection.querySelector('summary')?.focus();
        }
      }
      else if (target.dataset.openSeq) jumpToSeqRow(target.dataset.openSeq);
      else if (target.dataset.swarmStep) showSwarmStep(target.dataset.swarmStep);
      else if (target.dataset.bakeoffDiffWs) selectWorkspaceForDiff(target.dataset.bakeoffDiffWs, target.dataset.bakeoffWorker || '');
      else if (target.dataset.workerId) selectWorkerAndOpenInspector(target.dataset.workerId);
    });
    el.swarmTaskGraph.addEventListener('toggle', trackOverviewDetails, true);
    const handleHiveSelect = (evt) => {
      const target = evt.target.closest('[data-hive-step], [data-hive-center], [data-swarm-overview], [data-swarm-dependencies], [data-swarm-step], [data-worker-id], [data-open-seq]');
      if (!target) return;
      if (target.hasAttribute('data-hive-step')) {
        const sid = target.getAttribute('data-hive-step');
        state.swarmHiveSelectedId = String(state.swarmHiveSelectedId) === String(sid) ? null : sid;
        renderRelationshipTab();
      } else if (target.hasAttribute('data-hive-center') || target.hasAttribute('data-swarm-overview')) {
        state.swarmHiveSelectedId = null;
        switchTab('overview');
      } else if (target.hasAttribute('data-swarm-dependencies')) {
        el.swarmGraphTasksBtn.click();
      } else if (target.dataset.swarmStep) {
        showSwarmStep(target.dataset.swarmStep);
      } else if (target.dataset.workerId) {
        selectWorkerAndOpenInspector(target.dataset.workerId);
      } else if (target.dataset.openSeq) {
        jumpToSeqRow(target.dataset.openSeq);
      }
    };
    el.swarmHiveGraph.addEventListener('click', handleHiveSelect);
    el.swarmHiveGraph.addEventListener('keydown', (evt) => {
      if (evt.key !== 'Enter' && evt.key !== ' ') return;
      const target = evt.target.closest('[data-hive-step], [data-hive-center], [data-worker-id]');
      if (!target) return;
      evt.preventDefault();
      handleHiveSelect(evt);
    });
    el.swarmHiveGraph.addEventListener('toggle', trackOverviewDetails, true);
    el.swarmGraphHiveBtn.addEventListener('click', () => {
      state.swarmGraphViewUserSet = true;
      state.swarmGraphView = 'hive';
      stopGraphReplay();
      renderRelationshipTab();
    });
    el.swarmTaskGraph.addEventListener('click', (evt) => {
      const target = evt.target.closest('[data-swarm-step], [data-swarm-overview], [data-swarm-mentions], [data-open-seq], [data-worker-id]');
      if (!target) return;
      if (target.hasAttribute('data-swarm-overview')) switchTab('overview');
      else if (target.hasAttribute('data-swarm-mentions')) el.swarmGraphMentionsBtn.click();
      else if (target.dataset.swarmStep) showSwarmStep(target.dataset.swarmStep);
      else if (target.dataset.openSeq) jumpToSeqRow(target.dataset.openSeq);
      else if (target.dataset.workerId) selectWorkerAndOpenInspector(target.dataset.workerId);
    });
    el.swarmTaskGraph.addEventListener('keydown', (evt) => {
      if (evt.key !== 'Enter' && evt.key !== ' ') return;
      const step = evt.target.closest('g[data-swarm-step]');
      if (step) {
        evt.preventDefault();
        showSwarmStep(step.dataset.swarmStep);
      }
    });
    el.swarmGraphTasksBtn.addEventListener('click', () => {
      state.swarmGraphViewUserSet = true;
      state.swarmGraphView = 'tasks';
      stopGraphReplay();
      renderRelationshipTab();
    });
    el.swarmGraphMentionsBtn.addEventListener('click', () => {
      state.swarmGraphViewUserSet = true;
      state.swarmGraphView = 'mentions';
      renderRelationshipTab();
      el.swarmGraphMentionsBtn.focus();
    });
    el.swarmGraphExportBtn?.addEventListener('click', exportCurrentSwarmGraph);
    el.workersList.addEventListener('toggle', trackOverviewDetails, true);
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

    el.avatarStyleToggle?.addEventListener('click', (evt) => {
      const btn = evt.target?.closest?.('[data-avatar-style]');
      if (!btn) return;
      setAvatarStyle(btn.getAttribute('data-avatar-style'));
    });

    el.toggleInspectorBtn.addEventListener('click', () => {
      const nextOpen = !state.inspectorOpen;
      setInspectorOpen(nextOpen);
      if (nextOpen) {
        renderInspector();
        const { ws } = resolveInspectedContext();
        if (ws && !state.diffByWorkspace.has(ws.id)) {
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
        if (state.selectedRunId !== null) resetSwarmIdleTimers();
        state.selectedRunId = null;
        clearRunState();
      }
    });

    el.toggleSidebarBtn.addEventListener('click', () => {
      if (state.swarmDisplayMounted && state.swarmSidebarPinned && state.sidebarOpen && !swarmSidebarOverlay()) el.runSearchInput.focus();
      else setSidebarOpen(!state.sidebarOpen);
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
        } else if (state.swarmDisplayMounted) {
          const focused = document.activeElement;
          const sidebar = state.sidebarOpen && swarmSidebarOverlay();
          const closeSidebar = sidebar && (!state.swarmMoreOpen || swarmLayerContains(swarmIdle.sidebar, focused) ||
            (!swarmLayerContains(swarmIdle.top, focused) && state.swarmFrontLayer === 'sidebar'));
          const filters = state.sidebarOpen && el.swarmSidebarFilters.open;
          const inFilters = filters && el.swarmSidebarFilters.contains(focused);
          const closeBottom = canSendHumanMessage() && swarmAutoChrome() && state.swarmBottomOpen && !state.swarmBottomPinned;
          const closeTop = swarmAutoChrome() && state.swarmTopbarOpen && !state.swarmTopbarPinned;
          if (filters && (inFilters || closeSidebar)) {
            evt.preventDefault();
            el.swarmSidebarFilters.open = false;
            if (inFilters) el.swarmSidebarFilters.querySelector('summary').focus();
          } else if (closeSidebar || state.swarmMoreOpen || closeBottom || closeTop) {
            evt.preventDefault();
            if (closeBottom && el.humanComposerDock.contains(focused)) {
              el.humanComposerDock.dispatchEvent?.(new CustomEvent('swarm:suppress-bottom-hover'));
              el.humanComposerDock.open = false;
              setSwarmBottomOpen(false, false);
            } else if (closeSidebar) setSidebarOpen(false);
            else if (state.swarmMoreOpen) setSwarmMoreOpen(false);
            else if (closeBottom) {
              el.humanComposerDock.dispatchEvent?.(new CustomEvent('swarm:suppress-bottom-hover'));
              el.humanComposerDock.open = false;
              setSwarmBottomOpen(false, false);
            } else setSwarmTopbarOpen(false);
          }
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
      if (state.swarmDisplayMounted) {
        setSidebarOpen(state.sidebarOpen);
        syncSwarmTopbarHeight();
      } else if (window.innerWidth > 1080) {
        el.sidebarBackdrop.classList.add('hidden');
      }
    });

    el.workersList.addEventListener('click', async (evt) => {
      const jump = evt.target.closest('[data-open-seq]');
      if (jump) return jumpToSeqRow(jump.dataset.openSeq);
      const step = evt.target.closest('[data-swarm-step]');
      if (step) return showSwarmStep(step.dataset.swarmStep);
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

    el.boardOlderBtn.addEventListener('click', loadOlderMessages);
    el.boardSearchInput.addEventListener('keydown', (event) => {
      const match = /^#(\d+)$/.exec(el.boardSearchInput.value.trim());
      if (event.key === 'Enter' && !event.isComposing && match) {
        event.preventDefault();
        void jumpToSeqRow(match[1]);
      }
    });

    el.autoScrollToggle.addEventListener('change', () => {
      state.autoScroll = el.autoScrollToggle.checked;
      if (state.autoScroll) {
        scrollFeedToBottom();
      }
    });

    el.boardShowWorkflowToggle?.addEventListener('change', () => {
      state.boardShowWorkflow = Boolean(el.boardShowWorkflowToggle.checked);
      renderBoardFeed();
      renderRelationshipTab();
    });

    el.jumpLatestBtn.addEventListener('click', () => {
      scrollFeedToBottom();
    });

    el.boardFeed.addEventListener('scroll', () => {
      if (isFeedNearBottom()) {
        if (isSwarmDashboard() && state.activeTab === 'board') state.boardNewCount = 0;
        el.jumpLatestBtn.classList.add('hidden');
      }
    });

    el.boardFeed.addEventListener('click', (evt) => {
      const seqRef = evt.target.closest('[data-jump-seq]');
      if (seqRef) {
        const seq = seqRef.getAttribute('data-jump-seq');
        if (seq) jumpToSeqRow(seq);
        return;
      }
      const toggleEl = evt.target.closest('[data-toggle-msg]');
      if (toggleEl && (toggleEl.tagName === 'BUTTON' || toggleEl.classList.contains('is-clamped'))) {
        const seq = toggleEl.getAttribute('data-toggle-msg');
        if (!seq) return;
        if (state.expandedMessages.has(seq)) state.expandedMessages.delete(seq);
        else state.expandedMessages.add(seq);
        renderBoardFeed({ preserveScroll: true });
      }
    });

    el.humanTargetGroup?.addEventListener('click', (evt) => {
      const btn = evt.target.closest?.('[data-human-target]');
      if (!btn) return;
      setHumanTargetMode(btn.getAttribute('data-human-target'));
    });

    el.humanTargetGroup?.addEventListener('keydown', (evt) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(evt.key)) return;
      evt.preventDefault();
      const nextMode = evt.key === 'Home'
        ? 'coordinator'
        : evt.key === 'End'
          ? 'member'
          : (state.humanTargetMode === 'coordinator' ? 'member' : 'coordinator');
      setHumanTargetMode(nextMode);
      (nextMode === 'member' ? el.humanTargetMemberBtn : el.humanTargetCoordinatorBtn)?.focus();
    });

    el.humanMentionSelect?.addEventListener('change', () => {
      syncHumanComposerControls();
    });

    el.humanAdvancedToggleBtn?.addEventListener('click', () => {
      setHumanAdvancedOpen(!state.humanAdvancedOpen);
    });

    el.humanChannelSelect.addEventListener('change', () => {
      const isCustom = el.humanChannelSelect.value === '__custom__';
      el.humanChannelCustom.classList.toggle('hidden', !isCustom);
      syncHumanComposerControls();
      if (isCustom) {
        el.humanChannelCustom.focus();
      }
    });

    el.humanChannelCustom?.addEventListener('input', () => {
      syncHumanComposerControls();
    });

    el.humanMessageInput.addEventListener('input', () => {
      const key = state.selectedRunId ? String(state.selectedRunId) : '';
      if (!key) return;
      state.humanDraftRunId = key;
      saveHumanDraft(key);
    });

    el.humanMessageInput.addEventListener('keydown', (evt) => {
      if ((evt.ctrlKey || evt.metaKey) && evt.key === 'Enter') {
        evt.preventDefault();
        el.humanMessageForm.requestSubmit();
      }
    });

    el.humanMessageForm.addEventListener('submit', handleHumanSubmit);

    el.refreshDiffBtn.addEventListener('click', async () => {
      const { ws } = resolveInspectedContext();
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

    el.inspectorBody.addEventListener('toggle', (evt) => {
      const detail = evt.target;
      if (!detail || !detail.isConnected) return;
      if (detail.classList?.contains('diff-file-block')) {
        const { ws } = resolveInspectedContext();
        if (ws) {
          const openMap = state.diffOpenFilesByWorkspace.get(ws.id) || new Map();
          const key = detail.getAttribute('data-diff-file') || detail.getAttribute('data-diff-index') || '0';
          openMap.set(key, Boolean(detail.open));
          state.diffOpenFilesByWorkspace.set(ws.id, openMap);
        }
        return;
      }
      const inspectorKey = detail.getAttribute?.('data-inspector-detail');
      if (inspectorKey) {
        if (detail.open) state.inspectorDetailsOpen.add(inspectorKey);
        else state.inspectorDetailsOpen.delete(inspectorKey);
      }
    }, true);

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
      if (isSwarmDashboard()) {
        const message = state.messages[val - 1];
        if (message) state.graphStep = Number(message.seq);
        renderRelationshipTab();
      } else {
        state.graphStep = val >= state.messages.length ? null : val;
        renderGraph();
      }
    });

    for (const [button, direction] of [
      [el.graphFirstBtn, 'first'], [el.graphPrevBtn, 'prev'],
      [el.graphNextBtn, 'next'], [el.graphLatestBtn, 'latest'],
    ]) {
      button?.addEventListener('click', () => {
        if (button.disabled) return;
        stopGraphReplay();
        if (direction === 'latest') state.graphStep = null;
        else {
          const end = graphStepLimit();
          const missing = state.graphStep !== null && Number(state.messages[end - 1]?.seq) !== state.graphStep;
          const index = direction === 'first' ? 0 : (direction === 'next' ? end : end - (missing ? 1 : 2));
          const message = state.messages[index];
          if (message) state.graphStep = Number(message.seq);
        }
        if (isSwarmDashboard()) renderRelationshipTab();
        else renderGraph();
      });
    }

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
      const edge = evt.target.closest('[data-edge-key]');
      if (edge) {
        const seq = edge.getAttribute('data-seq');
        if (seq) jumpToSeqRow(seq);
        else {
          state.graphSelectedNode = edge.getAttribute('data-to');
          applyGraphHighlightInPlace();
          el.graphCanvasHost.querySelector(`.graph-node[data-node-id="${CSS.escape(state.graphSelectedNode)}"]`)?.focus();
        }
        return;
      }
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
      if ((evt.key === 'Enter' || evt.key === ' ') && (evt.target.closest('.graph-node') || evt.target.closest('[data-edge-key]'))) {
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
      if (action === 'jump-seq') {
        jumpToSeqRow(btn.getAttribute('data-seq'));
      } else if (action === 'filter-board') {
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
    loadAvatarStyle();
    injectMascotStyles();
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
    syncModeChromeMascot(PAGE_MODE);
    el.modeDescription.textContent = MODE_DESCRIPTIONS[PAGE_MODE];
    if (isSwarmDashboard()) initSwarmDisplay();
    setSidebarOpen(window.innerWidth > 1080);
    bindEvents();
    if (isSwarmDashboard()) bindSwarmEdgeDisplay();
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
